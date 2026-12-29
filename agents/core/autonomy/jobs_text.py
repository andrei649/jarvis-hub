"""One receipt per scheduled text destination. Only proven non-delivery permits retry."""

import asyncio
import hashlib
import json
import logging
import sqlite3

from .. import estop, reply_attachments, safe_mode
from ..channels import delivery_ledger, directory, media_delivery, outbound_files
from ..channels.outbound import _audit, _owner_chat_id
from ..channels.session_mirror import NERVA_TEXT, OUTSIDE_TEXT, OWNER_TEXT, mirror_delivery
from . import jobs_monitor, jobs_routes
from .jobs_conversation import Conversation, NotStored, is_conversation
from .jobs_delivery import DeliveryCapacity
from .jobs_dispatch import identity

logger = logging.getLogger(__name__)


def text_targets(options, channel):
    return options.get("deliver", [(channel or "telegram").strip().lower()])


def is_name(target):
    """Whether *target* is a declared channel name (``#dev``) rather than a channel id."""
    return target.startswith("#")


def transport(target):
    """The channel a target is delivered on: names (H062) and ``origin`` (H455) stand for
    Telegram chats."""
    return "telegram" if is_name(target) or target == jobs_routes.ORIGIN else target


def in_words(target):
    """*target* in a reason the owner reads: ``origin`` is a choice, the channel is Telegram."""
    return "telegram" if target == jobs_routes.ORIGIN else target


_COPY_GONE = "its copy is no longer kept"
#: Refusals that say the place itself is gone, so nothing sent there can arrive.
_PLACE_GONE = {"chat_not_found", "thread_not_found", "forbidden"}


#: H115: say in the message which job and run sent it. Off: the job's name then leaves with the text.
NAME_SETTING = "jobs.name_in_messages"
#: What a name could format or link with, on a channel that reads markup.
_MARKUP = str.maketrans(dict.fromkeys("[]()<>`*_~|\\", " "))


class _OriginGone(RuntimeError):
    """The chat a job came from is gone; nothing arrived there. *why* is said in the receipt."""

    def __init__(self, message, why):
        super().__init__(message)
        self.why = why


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
        destination = jobs_routes.place(self, job, target, row["resolved_from"])
        if self._binding(job, target, destination) != row["binding"]:
            raise ValueError("Job or delivery destination changed")
        problem = self.destination_problem(target, destination)
        if problem:
            raise ValueError(problem)
        return destination

    @staticmethod
    def destination_problem(target, destination):
        adapter, owner = destination
        if isinstance(adapter, Conversation):
            return None if is_conversation(owner) else owner[1:]
        if not callable(getattr(adapter, "send", None)):
            return f"channel {in_words(target)!r} is not connected"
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
            ready, reason = self._state(name)
            rows.append({"id": name, "label": name.replace("_", " ").capitalize(),
                         "ready": ready, "reason": reason})
        return rows

    def _state(self, name):
        try:
            destination = self.destination(name)
            reason = self.destination_problem(name, destination)
            ready = reason is None
            state = getattr(destination[0], "delivery_state", None)
            if ready and callable(state):
                ready, reason = state()
            return ready, reason
        except Exception:
            return False, "Could not read this channel's settings."

    def reachable(self):
        """``(channels that can receive now, connected ones that cannot)``: what ``all`` means."""
        channels = getattr(self.runner._orch, "channels", None) or {}
        ready = []
        for name in sorted(channels):
            listening = getattr(channels[name], "reaches_someone", None)
            if self._state(name)[0] and (not callable(listening) or listening()):
                ready.append(name)
        return ready, [name for name in sorted(channels) if name not in ready]

    def routes(self, job, names=None):
        """Where *job*'s text goes now: ``(routes, channels "all" left out)``, see jobs_routes."""
        named = "deliver" in job.options or bool(job.action.get("type") == "remind" and job.action.get("channel"))
        names = text_targets(job.options, job.action.get("channel")) if names is None else names
        return jobs_routes.resolve(self, job, names, default=not named)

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
        # H455: what the job asked for, why this place was chosen and which place it is.
        # A receipt from before those were kept says so instead of guessing.
        result.update(requested=row["requested"], resolved_from=row["resolved_from"] or "unknown",
                      route=row["route"])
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
                    closed = self.public(self.receipts.acknowledge(receipt_id, revision))
                    try:
                        self._latest(row["job_id"], row["run_id"])
                    except sqlite3.Error as exc:       # one word of the job; the message is closed
                        logger.warning("a job's delivery status was not written: %s", type(exc).__name__)
                    return closed
                if row["status"] != "unsent":
                    raise ValueError("Only confirmed non-delivery can be retried")
                destination = self._live(row, recovery=True)
                try:
                    await self._attempt_or_home(row, destination, recovery=True)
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
            text = self._signed(claimed)
            if is_conversation(destination[1]):
                # It waits for the answer being written there, longer than a channel's send may take.
                await destination[0].deliver(destination[1], text, check=lambda: self._live(claimed))
                fragment = ""
            else:
                fragment = await self.runner._send_tracked(
                    text, claimed["target"], claimed["job_id"], destination=destination)
            if outcome.partial or outcome.ambiguous:
                raise RuntimeError("Delivery was incomplete or unconfirmed")
            status = "sent"
            self._mirror(claimed, destination)
            sent = f"delivered to {claimed['route']}" if claimed["target"] == jobs_routes.ORIGIN else fragment
        except TimeoutError:
            raise
        except NotStored as exc:
            status = "unsent"
            if exc.gone:
                raise _OriginGone(str(exc), str(exc)) from exc
            raise
        except Exception as exc:
            if not outcome.partial and not outcome.ambiguous and outcome.kind in {
                "not_connected", "rate_limited", "unauthorized", "forbidden", "not_found",
                "chat_not_found", "thread_not_found", "http_400",
            }:
                status = "unsent"
                if outcome.kind in _PLACE_GONE and claimed["resolved_from"] == jobs_routes.ORIGIN:
                    raise _OriginGone(str(exc), "Telegram refused the chat that asked") from exc
            raise
        finally:
            delivery_ledger.end_outcome(token)
            try:
                recorded = self._record(claimed, destination, status)
            finally:
                self.receipts.settle(claimed["id"], claimed["revision"], status)
        if not recorded:
            sent += " (not in the audit log)"
        await self._send_files(claimed, destination)
        return sent

    def _signed(self, row):
        """The text of *row*, with the job and run it comes from when the owner wants them named."""
        getter = getattr(self.runner._orch, "get_setting", None)
        job = self.store.get(row["job_id"])
        if job is None or row["target"] == "voice" or not callable(getter) or getter(NAME_SETTING, False) is not True:
            return row["text"]
        name = " ".join(job.name.translate(_MARKUP).split())
        return f"{row['text']}\n\nScheduled: {name}, run {row['run_id']}"

    def _record(self, row, destination, status):
        """H115: one row of the audit log for one attempt: which job and run sent what where, and how
        it ended. False when there is a log and it did not take it. The place is named as in the
        receipt, never by the chat's number, and the words are not repeated."""
        orch = self.runner._orch
        if getattr(orch, "action_audit", None) is None:
            return True
        job = self.store.get(row["job_id"])
        source = f"job:{row['job_id']}"
        return _audit(orch, {
            "channel": "web" if is_conversation(destination[1]) else transport(row["target"]), "chars": len(row["text"]),
            "source": source, "kind": source, "job_id": row["job_id"], "job": job.name if job else "",
            "run_id": row["run_id"], "delivery_id": row["id"], "requested": row["requested"],
            "resolved_from": row["resolved_from"], "route": row["route"], "state": status, "delivered": status == "sent"})

    async def _send_files(self, row, destination):
        """H580: the files this run handed over, after its words. The words are out, so whatever
        becomes of a file changes nothing about their receipt: it is said in a line of its own."""
        target = row["target"]
        try:
            source = reply_attachments.run_source(row["job_id"], row["run_id"])
            kept = await asyncio.to_thread(reply_attachments.Store().of_sources, [source])
            files = kept.get(source, {}).get("files", [])
            if not files or transport(target) != "telegram" or is_conversation(destination[1]):
                return
            problems = await self._files_to_chat(row, destination, files)
            if problems:
                lines = [line[:1].upper() + line[1:] + "." for line in problems]
                if not all(line.endswith(_COPY_GONE + ".") for line in lines):
                    lines.append("Nerva keeps what was attached with this run, on the Jobs page.")
                await self.runner._send_tracked(
                    "\n".join(lines),
                    target, row["job_id"], destination=destination)
        except Exception as exc:  # noqa: BLE001 — see above
            logger.warning("the files of a job's run were not all sent: %s", type(exc).__name__)

    async def _files_to_chat(self, row, destination, files):
        """Send each file through the gates of a script's own (``channels.outbound_files``): the
        owner's private chat only, then the Action Kernel. A sentence for each that did not go."""
        adapter, address = destination
        kwargs = directory.parse_address(address)
        manager = getattr(self.runner._orch, "channel_manager", None)
        why = outbound_files.recipient_problem(adapter, "telegram", kwargs, "this chat")
        if not why and manager is None:
            why = "this hub has no channel manager to send files with"
        if why:
            return [f"the attached files were not sent here: {why}"]
        problems = []
        for index, file in enumerate(files, start=1):
            what = f"attachment {index}"
            found = await asyncio.to_thread(reply_attachments.Store().read, file["id"])
            if found is None:
                problems.append(f"{what} was not sent: {_COPY_GONE}")
                continue
            row_of_file, data = found
            item = media_delivery.DeliverableFile(file["name"], data, file["mime"], row_of_file["sha256"])
            verdict, denied = adapter.file_verdict(kwargs["chat_id"], item, kind="channel_send",
                                                   title=f"Send {item.name} of a scheduled job to the owner's Telegram chat")
            if verdict == "queue":
                waiting = outbound_files.Files(asks=[(index, item, row_of_file["path"])])
                denied = outbound_files.ask(adapter, waiting, kwargs)
                problems.append(denied or f"{what} waits for your approval. /approve {waiting.waiting[0]} shows the request")
            elif verdict != "grant":
                problems.append(f"{what} was not sent: {denied}")
            else:
                # One delivery of this run to this place, however often its words are tried.
                problem = await manager.send_file(
                    "telegram", item, what, chat_id=kwargs["chat_id"],
                    message_thread_id=kwargs.get("message_thread_id"),
                    delivery_key=f"job-file:{row['run_id']}:{row['target']}:{file['id']}")
                if problem:
                    problems.append(problem)
        return problems

    async def _attempt_or_home(self, row, destination, *, recovery=False):
        """One attempt, and the home channel when the chat that asked turns out to be gone.
        Only that refusal moves a message: anything less certain stays with the owner."""
        try:
            return await self._attempt(row, destination)
        except _OriginGone as exc:
            moved = self._to_home(row, destination, exc.why)
            if moved is None:
                raise RuntimeError(str(exc)) from exc      # the owner reads the error's type too
        return await self._attempt(moved, self._live(moved, recovery=recovery))

    def _to_home(self, row, origin, why):
        """The receipt re-addressed to the home channel, or None when that is no other place,
        cannot be used, or gets this run's text by a receipt of its own."""
        job, current = self.store.get(row["job_id"]), self.receipts.get(row["id"])
        if job is None or current is None or current["status"] != "unsent":
            return None
        home = jobs_routes.fallback(self, job, why)
        if home.destination[1] == origin[1] or self.destination_problem(home.target, home.destination):
            return None
        for other in self.receipts.of_run(row["run_id"]):
            if (other["id"] != row["id"] and transport(other["target"]) == "telegram"
                    and jobs_routes.place(self, job, other["target"], other["resolved_from"])[1]
                    == home.destination[1]):
                return None
        return self.receipts.reroute(
            current["id"], current["revision"], binding=self._binding(job, home.target, home.destination),
            resolved_from=home.resolved_from, route=home.label)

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
        routes, left_out = self.routes(job, targets)
        routes.sort(key=lambda r: is_conversation(r.destination[1]))     # a busy chat holds back no channel
        bindings = {r.target: self._binding(job, r.target, r.destination) for r in routes}
        try:
            rows = self.receipts.prepare(
                job, run_id, text, bindings, held=held,
                routes={r.target: (r.requested, r.resolved_from, r.label) for r in routes})
        except DeliveryCapacity:
            raise RuntimeError("Delivery storage full. Review pending deliveries in Jobs before resuming.") from None
        if held:
            self._latest(job.id, run_id)
            return ""
        while True:
            with self.store.dispatch.gate(job.id, delivery=True) as acquired:
                if acquired:
                    try:
                        sent = await self._send_batch(rows, script, check)
                        return sent + (f"; not ready: {', '.join(left_out)}" if left_out else "")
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
                attempt = self._attempt_or_home(row, self._live(row))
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
            # "settled": the owner closed what was never confirmed, so it is neither "ok" nor still a problem.
            status = ("unknown" if "sending" in states else "ok" if states == {"sent"}
                      else "settled" if states <= {"sent", "acknowledged"}
                      else "held" if states <= {"sent", "held", "acknowledged"} else "failed")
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
                return await self._attempt_or_home(row, destination, recovery=True)
            finally:
                self._latest(row["job_id"], row["run_id"])
