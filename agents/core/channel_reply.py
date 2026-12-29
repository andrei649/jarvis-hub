"""Governed replies for live channel inbox threads."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from .automation_contracts import (
    ContractTemplate,
    contract_denial,
    field_present,
    one_of,
    predicate,
)
from .autonomy.dry_run import preview_task
from .channel_inbox import ChannelInboxStore, takes_replies
from .channels import media_delivery
from .channels.catalog import packaged
from .channels.ephemeral import EphemeralReply, ephemeral_ttl
from .channels.outbound_safety import is_silence
from .channels.session_mirror import NERVA_TEXT, mirror_delivery

logger = logging.getLogger("jarvis.channel_reply")

CHANNEL_REPLY_CONTRACT_KIND = "channel_reply"
CHANNEL_REPLY_TASK_KIND = "channel.reply"
_RISK_TIER = 2
_TEXT_CAP = 4_000


def _attachment_ok(view) -> bool:
    file = view["attachment"]
    return (view.get("channel") == "telegram" and isinstance(file, dict)
            and all(isinstance(file.get(name), str) and file[name] for name in ("folder", "name", "mime"))
            and type(file.get("bytes")) is int and file["bytes"] > 0 and isinstance(file.get("sha256"), str)
            and re.fullmatch(r"[a-f0-9]{8}( [a-f0-9]{8}){7}", file["sha256"]) is not None)


def _contract_template() -> ContractTemplate:
    def supported_channel(view, now):
        return takes_replies(view.get("channel"))

    def reply_target_present(view, now):
        reply = view.get("reply")
        if not isinstance(reply, dict) or not reply:
            return False
        channel = view.get("channel")
        if channel == "telegram":
            return "chat_id" in reply
        if channel == "web":
            return "client_id" in reply
        return packaged(channel) is not None and "chat_id" in reply

    return ContractTemplate(kind=CHANNEL_REPLY_CONTRACT_KIND, constraints=(
        one_of("kind", {CHANNEL_REPLY_TASK_KIND}),
        field_present("thread_id", "text"),
        predicate("supported_channel", supported_channel, reason="unsupported_channel"),
        predicate("reply_target_present", reply_target_present, reason="missing_reply_target"),
        # H081: the delivery key is the broker's, derived from the queue task. One the
        # payload chose could mark this reply, or another delivery, as already sent.
        predicate("reply_target_valid", lambda view, _now: isinstance(view.get("reply"), dict)
                  and "delivery_key" not in view["reply"], reason="invalid_reply_target"),
        # A task that carries a native prompt was written for a channel that no longer
        # exists; it is refused, never sent as plain text.
        predicate("no_native_prompt", lambda view, _now: "native_prompt" not in view,
                  reason="invalid_native_prompt"),
        # H107: a file is bound by its folder, size and digest, so what was approved is what leaves.
        predicate("attachment_valid", lambda view, _now: "attachment" not in view or _attachment_ok(view),
                  reason="invalid_attachment"),
        predicate("ephemeral_ttl_valid", lambda view, _now: "ephemeral_ttl" not in view or
                  (type(view["ephemeral_ttl"]) is int and 0 <= view["ephemeral_ttl"] <= 86400),
                  reason="invalid_ephemeral_ttl"),
    ), description="Admissibility for governed replies to live channel inbox threads.")


CHANNEL_REPLY_CONTRACT = _contract_template()


def _text_or_none(value) -> str | None:
    return value if isinstance(value, str) else None


def reply_delivery_key(task) -> str | None:
    """H081 — the delivery-ledger key of the reply an approved queue task carries.

    One key per approved version of one task: its number, when it was queued, and the
    approval it runs under (who decided, what, and the id of the owner's decision record).
    Never the payload, so the ledger keeps nothing derived from the reply. The worker runs
    the same task again after its handler raised or its DONE could not be written, also
    after a restart; under the same key the ledger answers "already sent", or withholds a
    reply that may have arrived, instead of sending it twice, while a reply that provably
    did not leave may go again (at most ``delivery_ledger.MAX_ATTEMPTS`` tries). The
    ledger matches a key only within ``delivery_ledger.IDEMPOTENCY_WINDOW_S`` (24 h) of
    its first send. The owner approving again a task that went back to the decision
    inbox, edited or not, makes a new version (a new decision record), so a new
    delivery: a reply that already went out is sent again. (A reply that was being
    delivered when the hub died is not matched that way: :func:`recover_interrupted`.)

    None for an object that is not a queue row (no positive integer id or no creation
    time): direct callers keep the unkeyed send.
    """
    task_id = getattr(task, "id", None)
    created_at = _text_or_none(getattr(task, "created_at", None))
    if type(task_id) is not int or task_id <= 0 or not created_at:
        return None
    human = getattr(task, "human_decision", None)
    approval = {
        "task": task_id,
        "created_at": created_at,
        "decided_by": _text_or_none(getattr(task, "decided_by", None)),
        "decision": _text_or_none(getattr(task, "decision", None)),
        "human_decision": _text_or_none(human.get("id")) if isinstance(human, dict) else None,
    }
    digest = hashlib.sha256(json.dumps(approval, sort_keys=True).encode("utf-8")).hexdigest()
    return f"{CHANNEL_REPLY_TASK_KIND}:{task_id}:{digest[:32]}"


#: H089: False in a process that opens no channel (the headless coordinator).
_DELIVERS_HERE = True
_LOADED_AT = datetime.now(UTC)


@contextmanager
def replies_left_to_the_hub() -> Iterator[None]:
    """H089: this process shares the hub's queue but has none of its channels. Run here, an
    approved reply went nowhere and its task was marked done; it stays approved for the hub
    instead, also while the hub is restarting after a crash."""
    global _DELIVERS_HERE
    before, _DELIVERS_HERE = _DELIVERS_HERE, False
    try:
        yield
    finally:
        _DELIVERS_HERE = before


def held_here(task=None) -> str | None:
    """Why this process's worker leaves an approved reply queued (``irreversible.held_here``)."""
    return None if _DELIVERS_HERE else "hub_delivers_replies"


def left_for_the_hub_to_settle(task) -> bool:
    """H089: whether a ``running`` task is an approved reply that :func:`recover_interrupted`
    judges, so the worker's reaper must not fail it first: any in a process that delivers
    none, and in the hub the ones a dead hub had claimed."""
    return task.kind == CHANNEL_REPLY_TASK_KIND and (
        held_here() is not None or datetime.fromisoformat(task.updated_at) < _LOADED_AT)


def _receipt(task) -> str:
    """What the delivery ledger knows of *task*'s reply: ``sent``; ``unknown`` (it may have
    arrived, or a part did); ``not_sent`` (every try provably failed, or none was made); or
    ``no_receipt`` when its receipt could be gone, or cannot be read."""
    from .channels import delivery_ledger as ledger

    try:
        store, key = ledger.store(), reply_delivery_key(task)
        if store is None or key is None:
            return "no_receipt"
        states = store.key_states(key)
        if ledger.STATE_SENT in states:
            return "sent"
        if any(state != ledger.STATE_FAILED for state in states):
            return "unknown"
        # A row tried more than once was stamped anew by each try: the first can be any age.
        first_try = task.created_at if task.attempts > 1 else task.updated_at
        if states or store.remembers_since(datetime.fromisoformat(first_try).timestamp()):
            return "not_sent"
    except Exception:
        logger.warning("the receipt of channel reply #%s cannot be read", task.id, exc_info=True)
    return "no_receipt"


def recover_interrupted(queue, inbox=None,
                        mirror: Callable[[str, dict, str], None] | None = None) -> dict[str, int]:
    """H089: at the hub's start, settle the replies the dead hub was delivering when it died.

    A task stays ``running`` when its process dies, and nothing picked it up again: an
    approved reply waited an hour and was then failed. The delivery ledger's receipt decides,
    now and whatever the time since: a retry would be matched against it only for 24 hours.

    * sent: the task is done, and the inbox thread shows the reply. One the thread did not
      show yet also goes to *mirror*, for the chat's conversation (H062);
    * provably not sent: it goes back to approved, for the next tick. Not when its
      authorization was for one execution only (an enforced mediation receipt, a one-time
      owner or consent decision) or its attempts are used up;
    * otherwise, and when it may have arrived or its receipt is gone, it is failed. The result
      says which (``delivery``), and nothing is sent.

    A reply that was tried but went back to approved (its bookkeeping failed after the send,
    then the hub died) is settled the same way. Only the hub calls this, as it starts: it
    holds the data root's lock and it alone runs this kind, so a row claimed before this
    process began belongs to one that is gone.
    """
    from .autonomy.queue import MAX_ATTEMPTS, TaskQueueError, TaskStatus

    counts = {"requeued": 0, "failed": 0, "delivered": 0}
    if held_here() or queue.mediation_mode == "hold":
        return counts
    rows = [task for status in (TaskStatus.RUNNING, TaskStatus.APPROVED)
            for task in queue.list(status=status.value, kind=CHANNEL_REPLY_TASK_KIND, limit=500)]
    for task in rows:
        if datetime.fromisoformat(task.updated_at) >= _LOADED_AT:
            continue   # this hub's own worker is already on it
        waiting = task.status == TaskStatus.APPROVED.value
        if waiting and task.attempts == 0:
            continue   # never started
        single_use = (task.mediation_execution_id is not None or task.decided_by in ("owner_once", "consent")
                      or queue.consent_task_marker(task.id))
        receipt = _receipt(task)
        if waiting and (receipt == "not_sent" or single_use):
            continue   # the next tick runs it, as it would have
        try:
            if waiting:
                queue.transition(task.id, TaskStatus.RUNNING, expected_status=TaskStatus.APPROVED)
            if receipt == "sent" and _settle_delivered(queue, task, inbox, mirror):
                counts["delivered"] += 1
            elif receipt == "not_sent" and not single_use and task.attempts < MAX_ATTEMPTS:
                queue.transition(task.id, TaskStatus.APPROVED, expected_status=TaskStatus.RUNNING)
                counts["requeued"] += 1
            else:
                queue.transition(task.id, TaskStatus.FAILED, expected_status=TaskStatus.RUNNING,
                                 result={"error": "interrupted_by_hub_exit", "delivery": receipt,
                                         "attempts": task.attempts, "single_use": bool(single_use)})
                counts["failed"] += 1
        except TaskQueueError:
            logger.warning("interrupted channel reply #%s not recovered", task.id, exc_info=True)
    if any(counts.values()):
        logger.warning("channel replies the last hub left unfinished: %d queued again, %d had been delivered, "
                       "%d failed", counts["requeued"], counts["delivered"], counts["failed"])
    return counts


def _settle_delivered(queue, task, inbox, mirror=None) -> bool:
    """The reply went out and the hub died before it wrote that down. False when the queue
    does not take that word for it (a consent task closes only through its own claim)."""
    from .autonomy.queue import TaskQueueError, TaskStatus

    payload = task.payload or {}
    channel, thread_id = str(payload.get("channel") or "").strip().lower(), payload.get("thread_id") or ""
    if inbox is not None:
        try:
            if _show_in_thread(inbox, payload, channel, reply_delivery_key(task)):
                _mirror_reply(mirror, payload, channel)
        except Exception:   # the thread's copy; the reply itself is where it belongs
            logger.warning("delivered channel reply #%s not shown in its thread", task.id, exc_info=True)
    try:
        queue.transition(task.id, TaskStatus.DONE, expected_status=TaskStatus.RUNNING,
                         result={"status": "ok", "channel": channel, "thread_id": thread_id})
    except TaskQueueError:
        return False
    return True


def _show_in_thread(inbox, payload: dict, channel: str, key: str | None) -> bool:
    """False when the thread held it already. The worker may run a task again after its reply
    went out; the inbox already holds it then, and so does the conversation."""
    fresh = key is None or inbox.get_message(_inbox_message_id(key)) is None
    reply = payload.get("reply")
    inbox.record_outbound(
        channel, str(payload.get("text") or "")[:_TEXT_CAP],
        thread_id=payload.get("thread_id") or "", reply_to=payload.get("message_id") or "",
        metadata=reply if isinstance(reply, dict) else {},
        **({"message_id": _inbox_message_id(key)} if key is not None else {}))
    return fresh


def _mirror_reply(mirror: Callable[[str, dict, str], None] | None, payload: dict, channel: str) -> None:
    """H062: add a sent reply to the conversation of the chat it went to."""
    text, reply = str(payload.get("text") or "")[:_TEXT_CAP], payload.get("reply")
    if mirror is not None and "ephemeral_ttl" not in payload and not is_silence(text):
        mirror(channel, reply if isinstance(reply, dict) else {}, text)


def _inbox_message_id(key: str) -> str:
    """The inbox id of a keyed reply: the same task records its reply in the thread once."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def reply_mirror(orch) -> Callable[[str, dict, str], None]:
    """H062: the *mirror* a broker takes, over *orch*'s conversations."""
    def mirror(channel: str, kwargs: dict, text: str) -> None:
        mirror_delivery(orch, channel, kwargs, text, source="approved-reply", author=NERVA_TEXT)

    return mirror


class ChannelReplyBroker:
    """Reply draft -> approval queue -> live channel send."""

    def __init__(self, *, inbox: ChannelInboxStore | None = None,
                 enqueue: Callable | None = None, channel_manager=None,
                 agent: str = "veronica", audit=None, kernel=None,
                 mirror: Callable[[str, dict, str], None] | None = None) -> None:
        self._inbox = inbox or ChannelInboxStore()
        self._enqueue = enqueue
        self._channel_manager = channel_manager
        self.agent = agent
        self._audit = audit
        self._kernel = kernel
        #: H062: adds a sent reply to the conversation of the chat it went to.
        self._mirror = mirror

    def request(self, thread_id: str, text: str, *, agent: str | None = None,
                source: str = "") -> dict:
        thread = self._inbox.thread(thread_id)
        if thread is None:
            return {"ok": False, "reason": "unknown_thread"}
        return self._request(thread, text, agent=agent, source=source)

    def request_file(self, channel: str, target, item, *, path: str, topic: int | None = None) -> dict:
        """H107: ask the owner before *item* (a file that passed ``media_delivery``) goes to the
        chat *target*. The approved task sends the file only while it is still these bytes."""
        thread = self._inbox.thread_of_chat(channel, str(target))
        if thread is None:
            return {"ok": False, "reason": "unknown_thread"}
        reply = {key: value for key, value in (thread.get("reply") or {}).items() if key != "message_thread_id"}
        if topic is not None:
            reply["message_thread_id"] = topic
        attachment = media_delivery.described(item, path)
        return self._request({**thread, "reply": reply},
                             f"File: {attachment['name']} ({item.mime}, {len(item.data):,} bytes)", agent=None,
                             source="attachment", attachment=attachment)

    def _request(self, thread: dict, text: str, *, agent: str | None, source: str,
                 attachment: dict | None = None) -> dict:
        from .action_origin import current_action_origin
        from .security.taint import mark_if_untrusted

        origin = current_action_origin()
        thread_id = thread["thread_id"]
        clean_text = str(text or "").strip()[:_TEXT_CAP]
        if not clean_text:
            return {"ok": False, "reason": "missing_text"}
        payload = {
            "thread_id": thread["thread_id"],
            "message_id": thread.get("last_message_id", ""),
            "channel": thread["channel"],
            "text": clean_text,
            "reply": dict(thread.get("reply") or {}),
            "source": source,
        }
        if attachment is not None:
            payload["attachment"] = attachment
        if isinstance(text, EphemeralReply):
            from .settings_db import get_value

            default = get_value("display", "ephemeral_system_ttl", 0) if text.ttl_seconds is None else 0
            # Bound transport-owned timers; zero retains the notice.
            payload["ephemeral_ttl"] = min(ephemeral_ttl(text, default=default), 86400)
        payload = mark_if_untrusted(payload, origin)
        contract_payload = {
            **payload,
            "kind": CHANNEL_REPLY_TASK_KIND,
            "agent": agent or self.agent,
            "risk_tier": _RISK_TIER,
        }
        try:
            decision = CHANNEL_REPLY_CONTRACT.evaluate(contract_payload, now=time.time())
        except Exception:
            logger.warning("channel reply contract evaluation failed", exc_info=True)
            return {"ok": False, "reason": "contract_error", "kind": CHANNEL_REPLY_TASK_KIND}
        denial = contract_denial(decision)
        if denial:
            self._record("channel_reply.deny", denial, thread_id=thread_id)
            return {"ok": False, "reason": denial, "kind": CHANNEL_REPLY_TASK_KIND}

        title = (f"Send a file via {thread['channel']}: {attachment['name']}" if attachment is not None
                 else f"Reply via {thread['channel']}: {thread.get('from') or thread['thread_id']}")
        preview = preview_task({
            "kind": CHANNEL_REPLY_TASK_KIND,
            "title": title,
            "payload": payload,
            "risk_tier": _RISK_TIER,
        })
        autonomy_level = "ask"
        if self._kernel is not None:
            from .kernel import Action, Verdict, kernel_enabled
            if kernel_enabled():
                verdict = self._kernel(Action(
                    kind=CHANNEL_REPLY_TASK_KIND,
                    agent=agent or self.agent,
                    title=title,
                    payload=payload,
                    origin=origin,
                ))
                if verdict.verdict is Verdict.DENY:
                    from .autonomy.queue import kernel_refusal

                    return {"ok": False, **kernel_refusal(verdict.reason), "kind": CHANNEL_REPLY_TASK_KIND}
                if verdict.verdict is Verdict.GRANT:
                    autonomy_level = "act"
        if self._enqueue is None:
            return {"ok": True, "queued": False, "kind": CHANNEL_REPLY_TASK_KIND,
                    "title": title, "payload": payload, "preview": preview}
        try:
            task_id = self._enqueue(
                agent or self.agent,
                CHANNEL_REPLY_TASK_KIND,
                title,
                payload=payload,
                risk_tier=_RISK_TIER,
                autonomy_level=autonomy_level,
                origin=origin,
            )
        except Exception as exc:
            from .autonomy.queue import broker_refusal

            logger.warning("channel reply enqueue failed", exc_info=True)
            return {"ok": False, **broker_refusal(exc), "kind": CHANNEL_REPLY_TASK_KIND}
        self._record("channel_reply.request", thread["channel"], thread_id=thread_id)
        return {"ok": True, "queued": True, "task_id": task_id,
                "kind": CHANNEL_REPLY_TASK_KIND, "title": title, "preview": preview}

    async def execute(self, task) -> dict:
        payload = getattr(task, "payload", None) or {}
        channel = (payload.get("channel") or "").strip().lower()
        text = str(payload.get("text") or "")[:_TEXT_CAP]
        reply = payload.get("reply") if isinstance(payload.get("reply"), dict) else {}
        thread_id = payload.get("thread_id") or ""
        decision = CHANNEL_REPLY_CONTRACT.evaluate({
            **payload,
            "kind": CHANNEL_REPLY_TASK_KIND,
            "channel": channel,
            "text": text,
            "reply": reply,
        }, now=time.time())
        denial = contract_denial(decision)
        if denial:
            return {"status": "blocked", "reason": denial, "channel": channel}
        if "ephemeral_ttl" in payload:
            text = EphemeralReply(text, payload["ephemeral_ttl"])
        if self._channel_manager is None:
            return {"status": "failed", "reason": "channel_manager_unavailable",
                    "channel": channel}
        send_reply = getattr(self._channel_manager, "send_channel_reply", None)
        content = text
        if "attachment" in payload:
            content = await asyncio.to_thread(media_delivery.find_described, payload["attachment"])
            if content is None:
                await self._say_not_sent(channel, reply)
                return {"status": "blocked", "reason": "file_changed_or_gone", "channel": channel}
            send_reply = getattr(self._channel_manager, "send_channel_file", None)
        if not callable(send_reply):
            return {"status": "failed", "reason": "reply_transport_unavailable",
                    "channel": channel}
        # H081: a queue task's reply is keyed to the task, so the ledger recognises it
        # when the worker runs the task again. A keyed send is withheld when its
        # delivery cannot be recorded first.
        key = reply_delivery_key(task)
        keyed = {"delivery_key": key} if key is not None else {}
        try:
            sent = await send_reply(channel, content, **reply, **keyed)
        except Exception:
            logger.warning("channel reply send failed", exc_info=True)
            return {"status": "failed", "reason": "send_failed", "channel": channel}
        if not sent:
            return {"status": "failed", "reason": "send_failed", "channel": channel}
        fresh = _show_in_thread(self._inbox, payload, channel, key)
        self._record("channel_reply.execute", channel, thread_id=thread_id)
        if fresh:
            _mirror_reply(self._mirror, payload, channel)
        return {"status": "ok", "channel": channel, "thread_id": thread_id}

    async def _say_not_sent(self, channel: str, reply: dict) -> None:
        """The owner said yes and nothing left: the chat hears that, not only the task's result."""
        try:
            await self._channel_manager.send_channel_reply(
                channel, "The file you approved was not sent: it has changed or is gone since you were asked.",
                **reply, plain=True, voice=False)
        except Exception:
            logger.warning("the chat was not told that an approved file did not leave", exc_info=True)

    def _record(self, action: str, why: str, **meta) -> None:
        if self._audit is None:
            return
        try:
            self._audit.record(action, "channel_reply", why, **meta)
        except Exception:
            logger.debug("channel reply audit failed", exc_info=True)
