"""Governed replies for live channel inbox threads."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable

from .automation_contracts import (
    ContractTemplate,
    contract_denial,
    field_present,
    one_of,
    predicate,
)
from .autonomy.dry_run import preview_task
from .channel_inbox import SUPPORTED_INBOX_CHANNELS, ChannelInboxStore
from .channels.ephemeral import EphemeralReply, ephemeral_ttl
from .channels.outbound_safety import is_silence
from .channels.session_mirror import NERVA_TEXT, mirror_delivery

logger = logging.getLogger("jarvis.channel_reply")

CHANNEL_REPLY_CONTRACT_KIND = "channel_reply"
CHANNEL_REPLY_TASK_KIND = "channel.reply"
_RISK_TIER = 2
_TEXT_CAP = 4_000


def _contract_template() -> ContractTemplate:
    def supported_channel(view, now):
        return view.get("channel") in SUPPORTED_INBOX_CHANNELS

    def reply_target_present(view, now):
        reply = view.get("reply")
        if not isinstance(reply, dict) or not reply:
            return False
        channel = view.get("channel")
        if channel == "telegram":
            return "chat_id" in reply
        if channel == "web":
            return "client_id" in reply
        return False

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
    delivery: a reply that already went out is sent again.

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

    def _request(self, thread: dict, text: str, *, agent: str | None, source: str) -> dict:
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

        title = f"Reply via {thread['channel']}: {thread.get('from') or thread['thread_id']}"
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
                    return {"ok": False, "reason": verdict.reason, "kind": CHANNEL_REPLY_TASK_KIND}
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
        except Exception:
            logger.warning("channel reply enqueue failed", exc_info=True)
            return {"ok": False, "reason": "enqueue_failed", "kind": CHANNEL_REPLY_TASK_KIND}
        self._record("channel_reply.request", thread["channel"], thread_id=thread_id)
        return {"ok": True, "queued": True, "task_id": task_id,
                "kind": CHANNEL_REPLY_TASK_KIND, "title": title, "preview": preview}

    async def execute(self, task) -> dict:
        payload = getattr(task, "payload", None) or {}
        channel = (payload.get("channel") or "").strip().lower()
        text = str(payload.get("text") or "")[:_TEXT_CAP]
        reply = payload.get("reply") if isinstance(payload.get("reply"), dict) else {}
        thread_id = payload.get("thread_id") or ""
        message_id = payload.get("message_id") or ""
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
        if not callable(send_reply):
            return {"status": "failed", "reason": "reply_transport_unavailable",
                    "channel": channel}
        # H081: a queue task's reply is keyed to the task, so the ledger recognises it
        # when the worker runs the task again. A keyed send is withheld when its
        # delivery cannot be recorded first.
        key = reply_delivery_key(task)
        keyed = {"delivery_key": key} if key is not None else {}
        try:
            sent = await send_reply(channel, text, **reply, **keyed)
        except Exception:
            logger.warning("channel reply send failed", exc_info=True)
            return {"status": "failed", "reason": "send_failed", "channel": channel}
        if not sent:
            return {"status": "failed", "reason": "send_failed", "channel": channel}
        # The worker may run a task again after its reply went out; the inbox already holds
        # it then, and so does the conversation.
        repeated = key is not None and self._inbox.get_message(_inbox_message_id(key)) is not None
        self._inbox.record_outbound(
            channel,
            text,
            thread_id=thread_id,
            reply_to=message_id,
            metadata=reply,
            **({"message_id": _inbox_message_id(key)} if key is not None else {}),
        )
        self._record("channel_reply.execute", channel, thread_id=thread_id)
        if self._mirror is not None and not repeated and not isinstance(text, EphemeralReply) \
                and not is_silence(text):
            self._mirror(channel, reply, text)
        return {"status": "ok", "channel": channel, "thread_id": thread_id}

    def _record(self, action: str, why: str, **meta) -> None:
        if self._audit is None:
            return
        try:
            self._audit.record(action, "channel_reply", why, **meta)
        except Exception:
            logger.debug("channel reply audit failed", exc_info=True)
