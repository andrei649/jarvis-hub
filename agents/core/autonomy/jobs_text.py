"""One receipt per scheduled text destination. Only proven non-delivery permits retry."""

import asyncio
import hashlib
import json
import logging
import sqlite3

from .. import estop, safe_mode
from ..channels import delivery_ledger, directory
from ..channels.outbound import _owner_chat_id
from ..channels.session_mirror import NERVA_TEXT, OUTSIDE_TEXT, OWNER_TEXT, mirror_delivery
from . import jobs_monitor
from .jobs_delivery import DeliveryCapacity
from .jobs_dispatch import identity

logger = logging.getLogger(__name__)


def text_targets(options, channel):
    return options.get("deliver", [(channel or "telegram").strip().lower()])


def is_name(target):
    """Whether *target* is a declared channel name (``#dev``) rather than a channel id."""
    return target.startswith("#")


def transport(target):
    """The channel a target is delivered on: names stand for Telegram chats (H062)."""
    return "telegram" if is_name(target) else target


def _author(job):
    """Who wrote the words a job delivers. A script's or a monitored page's output is not Nerva's."""
    if any(job.options.get(key) for key in ("script", "monitor_script", "monitor_url")):
        return OUTSIDE_TEXT
    return {"remind": OWNER_TEXT, "ask": NERVA_TEXT}.get(job.action.get("type"), OUTSIDE_TEXT)


class ScheduledText:
    def __init__(self, runner):
        self.runner = runner
        self.store = runner.store
        self.receipts = self.store.deliveries

    def destination(self, target):
        """``(adapter, address)``: the address is a Telegram chat, with its topic when it has
        one (``directory.parse_address``), or "" for a channel that addresses itself and for
        a name or home that does not resolve (:meth:`destination_problem` says why)."""
        orch = self.runner._orch
        adapter = (getattr(orch, "channels", None) or {}).get(transport(target))
        getter = getattr(orch, "get_setting", None)
        try:
            if is_name(target):
                return adapter, directory.resolve(getter, target).address
            if target != "telegram":
                return adapter, ""
            home = directory.home(getter)
        except directory.DirectoryError as exc:
            return adapter, f"!{exc}"
        return adapter, home.address if home is not None else _owner_chat_id(orch)

    def _binding(self, job, target, destination):
        adapter, owner = destination
        with self.store._lock:
            generation = jobs_monitor.generation(self.store._conn, job.id)
        # Bind the original job, recipient and configured Telegram account without
        # displaying any of their private settings in the delivery history.
        parts = [job.created_at, identity(job), generation, target, owner]
        if transport(target) == "telegram":
            parts.extend([str(getattr(adapter, "token", "")), str(getattr(adapter, "api_base", ""))])
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()

    def _live(self, row, *, recovery=False):
        job = self.store.get(row["job_id"])
        if job is None or safe_mode.enabled() or estop.check_paused("job-text-delivery", logger):
            raise ValueError("Job delivery is unavailable or stopped")
        if recovery and (job.paused_reason or not job.enabled or self.runner.quiet_hours()):
            raise ValueError("Delivery is paused or within quiet hours")
        target = row["target"]
        destination = self.destination(target)
        if self._binding(job, target, destination) != row["binding"]:
            raise ValueError("Job or delivery destination changed")
        problem = self.destination_problem(target, destination)
        if problem:
            raise ValueError(problem)
        return destination

    @staticmethod
    def destination_problem(target, destination):
        adapter, owner = destination
        if not callable(getattr(adapter, "send", None)):
            return f"channel {target!r} is not connected"
        if transport(target) == "telegram":
            if not owner:
                return "no owner chat is configured (autonomy.owner_chat_id)"
            if owner.startswith("!"):
                return owner[1:]
            try:
                directory.parse_address(owner)
            except ValueError:
                return "Invalid owner chat configuration"
        return None

    def targets(self):
        """The destinations a job can name, for the picker and ``nerva jobs --deliver``.

        Telegram is always listed: it is where a job without a delivery list sends. The
        owner's names (``#dev``, H062) follow the channels. A
        reason states a condition only, never the owner's chat or a channel's settings.
        """
        rows, orch = [], self.runner._orch
        try:
            named = [f"#{name}" for name in directory.names(getattr(orch, "get_setting", None))]
        except Exception:  # an unreadable store; the Telegram row below says so
            named = []
        for name in [*sorted({"telegram", *(getattr(orch, "channels", None) or {})}), *named]:
            try:
                adapter, owner = self.destination(name)
                reason = self.destination_problem(name, (adapter, owner))
                ready = reason is None
                state = getattr(adapter, "delivery_state", None)
                if ready and callable(state):
                    ready, reason = state()
            except Exception:
                ready, reason = False, "Could not read this channel's settings."
            rows.append({"id": name, "label": name.replace("_", " ").capitalize(),
                         "ready": ready, "reason": reason})
        return rows

    def _mirror(self, row, destination):
        channel, address = transport(row["target"]), destination[1]
        try:
            kwargs = directory.parse_address(address) if channel == "telegram" else {}
        except ValueError:      # it was sent there, so this cannot happen; the receipt stays "sent"
            return
        self.mirror(row["job_id"], channel, kwargs, row["text"])

    def mirror(self, job_id, channel, kwargs, text):
        """H062: add what this job delivered to the conversation of the chat it reached.
        The message is out by now, so nothing here may change what its receipt says."""
        from ..llm.hybrid_router import LOCAL_ONLY_AGENTS

        try:
            job = self.store.get(job_id)
            if job is None:
                return
            mirror_delivery(
                self.runner._orch, channel, kwargs, text, source=f"job:{job.id}", author=_author(job),
                private=job.action.get("type") == "ask" and job.action.get("agent") in LOCAL_ONLY_AGENTS)
        except Exception as exc:  # noqa: BLE001 — see above
            logger.warning("a job's message was not added to its conversation: %s", type(exc).__name__)

    def public(self, row):
        result = {k: row[k] for k in ("id", "job_id", "run_id", "target", "revision",
                                       "status", "created_at", "attempts")}
        if result["status"] == "sending":
            # A crash can leave this state indefinitely. Never infer that nothing was sent.
            result["status"] = "unknown"
        result["can_acknowledge"] = result["status"] in ("unknown", "unsent", "held")
        result["can_retry"] = False
        if result["status"] == "unsent":
            try:
                self._live(row, recovery=True)
            except ValueError:
                return result
            result["can_retry"] = True
        return result

    async def review(self, receipt_id, revision, action):
        row = self.receipts.get(receipt_id)
        if not row or row["revision"] != revision or action not in ("retry", "acknowledge"):
            raise ValueError("Delivery changed or unavailable. Refresh before deciding.")

        async def apply():
            with self.store.dispatch.gate(row["job_id"], delivery=True) as acquired:
                if not acquired:
                    raise ValueError("Delivery is busy. Refresh before deciding.")
                current = self.receipts.get(receipt_id)
                if not current or current["revision"] != revision:
                    raise ValueError("Delivery changed. Refresh before deciding.")
                if action == "acknowledge":
                    return self.public(self.receipts.acknowledge(receipt_id, revision))
                if row["status"] != "unsent":
                    raise ValueError("Only confirmed non-delivery can be retried")
                destination = self._live(row, recovery=True)
                try:
                    await self._attempt(row, destination)
                except Exception:
                    # Report the durable outcome even if transport raised after dispatch.
                    logger.warning("Scheduled text retry did not confirm delivery")
                self._latest(row["job_id"], row["run_id"])
                current = self.receipts.get(receipt_id)
                if not current or current["revision"] == revision:
                    raise ValueError("Delivery changed or unavailable. Refresh before deciding.")
                return self.public(current)

        result = await self.runner._restart_counted("job", apply, refused=None)
        if result is None:
            raise ValueError("Hub is restarting")
        return result

    async def _attempt(self, row, destination):
        claimed = self.receipts.claim(row["id"], row["revision"])
        # Written before the send: a hub that is killed now leaves "unknown", not an earlier run's "ok".
        try:
            self._latest(claimed["job_id"], claimed["run_id"])
        except sqlite3.Error as exc:   # one word of the job; the message is claimed and still goes out
            logger.warning("a job's delivery status was not written: %s", type(exc).__name__)
        outcome, token = delivery_ledger.begin_outcome()
        status = "unknown"
        try:
            fragment = await self.runner._send_tracked(
                claimed["text"], claimed["target"], claimed["job_id"], destination=destination)
            if outcome.partial or outcome.ambiguous:
                raise RuntimeError("Delivery was incomplete or unconfirmed")
            status = "sent"
            self._mirror(claimed, destination)
            return fragment
        except TimeoutError:
            raise
        except Exception:
            if not outcome.partial and not outcome.ambiguous and outcome.kind in {
                "not_connected", "rate_limited", "unauthorized", "forbidden", "not_found",
                "chat_not_found", "thread_not_found", "http_400",
            }:
                status = "unsent"
            raise
        finally:
            delivery_ledger.end_outcome(token)
            self.receipts.settle(claimed["id"], claimed["revision"], status)

    async def direct(self, job, text, channel, urgent):
        targets = text_targets(job.options, channel)
        if not targets:
            return "kept in run history (delivery disabled)"
        quiet = self.runner.quiet_hours()
        held = quiet and not (urgent and self.runner._spend_interrupt(job))
        run_id = job._delivery_run
        if run_id is None:
            # Standalone output has no scheduler reservation. Record its origin once.
            from .jobs import utc_now
            now = utc_now()
            run_id = self.store.record_run(job.id, started_at=now, finished_at=now,
                                           status="ok", summary="Text prepared for delivery").id
        result = await self.batch(job, run_id, text, targets, held=held)
        if held:
            return "held until quiet hours end" + (" (interrupt budget spent)" if urgent else "")
        return result + (" (urgent, during quiet hours)" if quiet else "")

    async def batch(self, job, run_id, text, targets, *, held=False, script=False, check=None):
        bindings = {t: self._binding(job, t, self.destination(t)) for t in targets}
        try:
            rows = self.receipts.prepare(job, run_id, text, bindings, held=held)
        except DeliveryCapacity:
            raise RuntimeError("Delivery storage full. Review pending deliveries in Jobs before resuming.") from None
        if held:
            self._latest(job.id, run_id)
            return ""
        while True:
            with self.store.dispatch.gate(job.id, delivery=True) as acquired:
                if acquired:
                    try:
                        return await self._send_batch(rows, script, check)
                    finally:
                        self._latest(job.id, run_id)
            await asyncio.sleep(0.05)

    async def _send_batch(self, rows, script, check):
        if not script:
            # Preserve all-target preflight before sending a direct job to anyone.
            for row in rows:
                self._live(row)
        results, first_failure = [], None
        for row in rows:
            if check:
                check()
            try:
                attempt = self._attempt(row, self._live(row))
                results.append(await asyncio.wait_for(attempt, 30) if script else await attempt)
            except Exception as exc:
                first_failure = first_failure or exc
            if check:
                check()
        if first_failure:
            raise first_failure
        return "; ".join(results)

    def _latest(self, job_id, run_id):
        # A retry for an older run must not clear a newer failure.
        with self.store._lock, self.store._conn:
            conn = self.store._conn
            conn.execute("BEGIN IMMEDIATE")
            last = conn.execute("SELECT run_id FROM job_deliveries WHERE job_id=? ORDER BY id DESC LIMIT 1",
                                (job_id,)).fetchone()
            if last is None or last[0] != run_id:
                return
            states = {r[0] for r in conn.execute(
                "SELECT status FROM job_deliveries WHERE job_id=? AND run_id=?", (job_id, run_id))}
            status = ("unknown" if "sending" in states else "ok" if states == {"sent"}
                      else "held" if states <= {"sent", "held"} else "failed")
            conn.execute("UPDATE jobs SET last_delivery_status=? WHERE id=?", (status, job_id))

    async def flush_one(self, item):
        with self.store.dispatch.gate(item["job_id"], delivery=True) as acquired:
            if not acquired:
                return None
            row = self.receipts.by_hold(item["id"])
            if not row or row["status"] != "held":
                return None
            try:
                destination = self._live(row, recovery=True)
            except ValueError:
                return None
            try:
                return await self._attempt(row, destination)
            finally:
                self._latest(row["job_id"], row["run_id"])
