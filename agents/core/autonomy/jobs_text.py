"""One receipt per scheduled text destination. Only proven non-delivery permits retry."""

import asyncio
import hashlib
import json
import logging
import os

from .. import estop, safe_mode
from ..channels import delivery_ledger
from . import jobs_monitor
from .jobs_delivery import DeliveryCapacity
from .jobs_dispatch import identity

logger = logging.getLogger(__name__)


def text_targets(options, channel):
    return options.get("deliver", [(channel or "telegram").strip().lower()])


class ScheduledText:
    def __init__(self, runner):
        self.runner = runner
        self.store = runner.store
        self.receipts = self.store.deliveries

    def destination(self, target):
        orch = self.runner._orch
        adapter = (getattr(orch, "channels", None) or {}).get(target)
        owner = ""
        if target == "telegram":
            getter = getattr(orch, "get_setting", None)
            owner = os.environ.get("AUTONOMY_OWNER_CHAT_ID", "") or str(
                (getter("autonomy.owner_chat_id", "") if callable(getter) else "") or "")
        return adapter, owner.strip()

    def _binding(self, job, target, destination):
        adapter, owner = destination
        with self.store._lock:
            generation = jobs_monitor.generation(self.store._conn, job.id)
        # Bind the original job, recipient and configured Telegram account without
        # displaying any of their private settings in the delivery history.
        parts = [job.created_at, identity(job), generation, target, owner]
        if target == "telegram":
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
        if target == "telegram":
            if not owner:
                return "no owner chat is configured (autonomy.owner_chat_id)"
            if not owner.lstrip("-").isdecimal() or owner.count("-") > 1 or len(owner) > 20 or not int(owner):
                return "Invalid owner chat configuration"
        return None

    def targets(self):
        """The destinations a job can name, for the picker and ``nerva jobs --deliver``.

        Telegram is always listed: it is where a job without a delivery list sends. A
        reason states a condition only, never the owner's chat or a channel's settings.
        """
        rows = []
        for name in sorted({"telegram", *(getattr(self.runner._orch, "channels", None) or {})}):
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
        outcome, token = delivery_ledger.begin_outcome()
        status = "unknown"
        try:
            fragment = await self.runner._send_tracked(
                claimed["text"], claimed["target"], claimed["job_id"], destination=destination)
            if outcome.partial or outcome.ambiguous:
                raise RuntimeError("Delivery was incomplete or unconfirmed")
            status = "sent"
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
            status = "ok" if states == {"sent"} else "held" if states <= {"sent", "held"} else "failed"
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
