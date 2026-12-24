"""Send to a destination the owner configured, with no inbound thread first.

The gap H018 and H480 both record: `nerva send` could only propose a reply into a
thread Nerva had already *received*. Hermes' `send` needs no prior conversation — it
addresses a configured platform directly, and its own rebuild note calls that "the
single most useful automation primitive an agent framework can ship".

The resolution itself was not missing. ``JobRunner._send`` has resolved "where does a
message to this channel go" since wave 2 — telegram needs the owner chat id, the others
address themselves. What was missing is that the resolution lived inside the scheduler,
reachable only by a firing job. This module is that same decision, extracted so a route
and a shell can reach it, and wrapped in the two guarantees the capability's governance
note demands.

**Reversible, but never silent.** A bare outbound message to the owner's own configured
channel is the reversible tier: it does not queue for approval. That makes the audit
record the only trace it happened, so a send that cannot be recorded is still sent — the
message is the owner's, and losing it to a logging failure would be worse — but the
failure to record is returned in the result rather than swallowed. A reply *into a live
conversation* is a different action (`channel.reply`, KERNEL) and does not come through
here.

**A channel outside** :data:`DIRECT_SEND_CHANNELS` **is refused**, exactly as it is by
``ChannelManager.send``: a name this module does not list never reaches a transport.

**A subject is one line.** Every channel gets Hermes' shape — the subject, a blank line,
the message — so a script's ``-s "[CI]"`` reads the same wherever it lands. The outer
length bound applies to what is actually delivered, subject included.

**The caller is told how it ended.** A send that reached the channel manager answers with a
``receipt`` (:func:`_receipt`): its state, the platform's own ids of the messages it confirmed,
and the end of the chat's number. A message that may have arrived is ``unknown``, never "refused":
a script that sends again after that sends twice. With a *key* it may try again safely, because
the same key is not sent twice while an earlier try arrived or may have (``delivery_ledger``).
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from typing import Any

from . import delivery_ledger, directory, turn_key
from .catalog import sending
from .descriptor import SEND_KIND
from .send_result import PARTIAL, SENT, SendResult, explain

logger = logging.getLogger("jarvis.channels.outbound")

#: Channels that can accept a message addressed to the owner with no prior thread.
#: The channels ``ChannelManager.send`` takes, from the same declarations.
DIRECT_SEND_CHANNELS = sending(SEND_KIND)

#: Longest message this seam will carry. The per-channel cap in the descriptor is
#: usually smaller and the adapter chunks to it; this is only the outer bound that
#: keeps a script from handing the transport an unbounded string.
MAX_TEXT_CHARS = 4_000

#: A subject is a line, not a paragraph.
MAX_SUBJECT_CHARS = 200

#: What a caller may name one delivery with: a build number, a date, a job's id.
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,99}")
KEY_RULE = "a key is 1 to 100 letters, digits or . _ : / @ + -, and starts with a letter or a digit"

OWNER_CHAT_SETTING = "autonomy.owner_chat_id"
OWNER_CHAT_ENV = "AUTONOMY_OWNER_CHAT_ID"
_UNSET_OWNER_CHAT = object()


def _owner_chat_id(orch: Any, *, configured_owner: Any = _UNSET_OWNER_CHAT) -> str:
    """The owner's Telegram chat, from the environment or the settings store.

    Same precedence as ``JobRunner._send``: the environment wins, so a host can
    address a different chat without editing stored settings.
    """
    from agents.core.env_config import env_str

    from_env = env_str(OWNER_CHAT_ENV)
    if from_env.strip():
        return from_env.strip()
    if configured_owner is not _UNSET_OWNER_CHAT:
        return str(configured_owner or "").strip()
    get_setting = getattr(orch, "get_setting", None)
    if not callable(get_setting):
        return ""
    return str(get_setting(OWNER_CHAT_SETTING, "") or "").strip()


@dataclass(frozen=True)
class Target:
    """A resolved destination: the channel, its send kwargs, and ``#name`` when addressed by one."""

    channel: str
    kwargs: dict[str, Any]
    name: str = ""


def resolve_target(orch: Any, address: str) -> tuple[Target | None, str]:
    """H062 — ``(target, "")`` for a channel id or a declared name, ``(None, reason)`` otherwise.

    A channel's own id always means the channel (a name cannot be one), so ``telegram`` keeps
    its meaning. A name works with or without its ``#``; one nobody declared is refused with
    the names that exist.
    """
    wanted = str(address or "").strip().lower()
    get_setting = getattr(orch, "get_setting", None)
    declared = directory.normalize_name(wanted) in directory.names(get_setting)
    if wanted in DIRECT_SEND_CHANNELS or not (declared or wanted.startswith("#")):
        kwargs, reason = resolve_destination(orch, wanted)
        return (None, reason) if kwargs is None else (Target(wanted, kwargs), "")
    try:
        found = directory.resolve(get_setting, wanted)
    except directory.DirectoryError as exc:
        return None, str(exc)
    if (getattr(orch, "channels", None) or {}).get(found.channel) is None:
        return None, f"{found.channel} is not connected on this hub"
    return Target(found.channel, dict(found.kwargs), f"#{directory.normalize_name(wanted)}"), ""


def configured_names(orch: Any) -> list[dict[str, Any]]:
    """Every name the owner declared, whether it can be sent to, and why not when it cannot."""
    rows = []
    for name in directory.names(getattr(orch, "get_setting", None)):
        target, reason = resolve_target(orch, f"#{name}")
        rows.append({"name": f"#{name}", "channel": target.channel if target else None,
                     "ready": target is not None, "reason": reason})
    return rows


def resolve_destination(orch: Any, channel: str) -> tuple[dict[str, Any] | None, str]:
    """``(send kwargs, "")`` when *channel* can be addressed, ``(None, reason)`` when not.

    The reason is the owner's diagnosis and names the missing piece — "no owner chat is
    configured (autonomy.owner_chat_id)" is actionable; "unavailable" is not.
    """
    name = str(channel or "").strip().lower()
    if name not in DIRECT_SEND_CHANNELS:
        return None, f"{name or '(none)'} is not a direct-send channel"
    adapter = (getattr(orch, "channels", None) or {}).get(name)
    if adapter is None:
        return None, f"{name} is not connected on this hub"
    if name == "web" and not getattr(adapter, "clients", None):
        # The web channel reaches only a client connected to it, and the HUD does not
        # connect one: a send would reach nobody, so it is not ready.
        return None, "web has no connected client: nothing would receive it"
    if name != "telegram":
        return {}, ""
    try:
        # H062: what Nerva sends on its own goes to the home channel when the owner set one.
        home = directory.home(getattr(orch, "get_setting", None))
    except directory.DirectoryError as exc:
        return None, str(exc)
    if home is not None:
        return dict(home.kwargs), ""
    owner = _owner_chat_id(orch)
    if not owner:
        return None, f"no owner chat is configured ({OWNER_CHAT_SETTING})"
    try:
        return {"chat_id": int(owner)}, ""
    except (TypeError, ValueError):
        return None, f"{OWNER_CHAT_SETTING} is not a chat id: {owner!r}"


def configured_targets(orch: Any) -> list[dict[str, Any]]:
    """Every direct-send channel, whether it is ready, and why not when it is not.

    Unready channels are listed rather than hidden: "telegram is connected but no owner
    chat is configured" is the answer the owner needs, and an empty list would read as
    "this hub cannot send at all".
    """
    rows: list[dict[str, Any]] = []
    channels = getattr(orch, "channels", None) or {}
    for name in DIRECT_SEND_CHANNELS:
        adapter = channels.get(name)
        kwargs, reason = resolve_destination(orch, name)
        descriptor = getattr(type(adapter), "descriptor", None) if adapter else None
        rows.append({
            "channel": name,
            "connected": adapter is not None,
            "ready": kwargs is not None,
            "reason": reason,
            "max_message_length": getattr(descriptor, "max_message_length", None),
            "dialect": getattr(descriptor, "dialect", None),
        })
    return rows


def _audit(orch: Any, fields: dict[str, Any]) -> bool:
    """Record the send in the IntentLog. True when it landed."""
    sink = getattr(orch, "action_audit", None)
    if sink is None:
        return False
    try:
        return sink.log("channel.send", fields) is not None
    except Exception:  # pragma: no cover — the sink already swallows its own failures
        logger.warning("channel.send audit record failed", exc_info=True)
        return False


def subject_problem(channel: str, subject: str) -> str:
    """Why *subject* cannot be carried to *channel*, or "" when it can.

    One line means one *printable* line: ``str.isprintable`` refuses every control
    character and every Unicode line or paragraph separator, not just LF and CR.
    """
    if not subject:
        return ""
    if len(subject) > MAX_SUBJECT_CHARS or not subject.isprintable():
        return f"the subject must be one printable line of at most {MAX_SUBJECT_CHARS} characters"
    return ""


def carried_length(channel: str, body: str, subject: str) -> int:
    """How many characters *channel* would actually be handed — the bound is on this."""
    return len(_with_subject(str(channel or "").strip().lower(), body, subject, {})[0])


def _with_subject(name: str, body: str, subject: str, kwargs: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """``(body, send kwargs)`` with *subject* carried the way *name* can carry it."""
    if not subject:
        return body, kwargs
    return f"{subject}\n\n{body}", kwargs


def valid_key(key: Any) -> bool:
    return isinstance(key, str) and _KEY.fullmatch(key) is not None


def ending(chat: Any) -> str:
    """The end of a chat's number, enough for its owner to know it by."""
    digits = str(chat).lstrip("-")
    return "..." + (digits[-4:] if len(digits) > 6 else digits[-2:])


def _ledger_key(target: Target, key: str) -> str:
    """*key* in the delivery ledger: the caller's own, for this one destination."""
    where = hashlib.sha256(repr((target.channel, sorted(target.kwargs.items()))).encode()).hexdigest()[:16]
    return f"outbound:{where}:{key}"


def _receipt(result: SendResult, kwargs: dict[str, Any]) -> dict[str, Any]:
    """How a send ended, for the person or the script that asked for it. ``state`` is the send's
    status, or ``already_sent`` (the same key was delivered before), ``held`` (Nerva did not hand
    it over) or ``silent`` (the text is an agent's word for saying nothing)."""
    state = {(SENT, "duplicate"): "already_sent", (SENT, "silence"): "silent"}.get(
        (result.status, result.reason), "held" if result.kind == "refused" else result.status)
    chat = kwargs.get("chat_id")
    return {"state": state, "message_ids": list(result.message_ids), "chat": "" if chat is None else ending(chat)}


async def send_to_target(orch: Any, channel: str, text: str, *, subject: str = "",
                         source: str = "api", plain: bool = False, mirror: bool = True,
                         key: str = "") -> dict:
    """Send *text* to a channel id or a declared ``#name``. Never raises; every outcome is a dict.

    ``{"ok": True, "channel": …, "audited": bool}`` or
    ``{"ok": False, "reason": …}``. ``audited`` is reported rather than assumed: an
    unaudited send is a real (small) governance gap and the caller should be able to see
    it, not discover it later from an empty log. *subject* is optional and one line.
    A send addressed by name also returns ``"name": "#…"``, and one that reached the channel
    manager its ``receipt``, delivered or not (the module's text). *key* names the delivery:
    given again within 24 hours for the same destination, it is sent only when every earlier try
    surely failed, at most three times.

    The message is also added to the conversation of the chat it reached (H062), in the
    background; *mirror* False is for a notice about the hub that no conversation needs.

    *plain* marks a notice whose text came from outside (a webhook's sender, or a turn
    it steered): Telegram shows it as it is, with no markup rendered and nothing
    rewritten (no link preview and no voice note, which would also take
    the chat's pending voice turn). Voice speaks the words without the markup, because
    a symbol read aloud is noise; the text is bounded here, so that render is cheap.
    """
    from agents.core import safe_mode

    if safe_mode.enabled():
        # H490: no proactive send to the owner's configured destinations in safe mode.
        safe_mode.note("outbound_webhooks")
        return {"ok": False, "reason": "outbound sends are off in safe mode"}
    body = str(text or "").strip()
    if not body:
        return {"ok": False, "reason": "the message is empty"}
    title = str(subject or "").strip()
    problem = subject_problem(str(channel or "").strip().lower(), title)
    if problem:
        return {"ok": False, "reason": problem}
    if key and not valid_key(key):
        return {"ok": False, "reason": KEY_RULE}
    target, reason = resolve_target(orch, channel)
    if target is None:
        return {"ok": False, "reason": reason}
    name, kwargs = target.channel, target.kwargs
    addressed = {"name": target.name} if target.name else {}
    if plain and name == "voice" and len(body) <= MAX_TEXT_CHARS:
        from agents.core.channels.render import to_plain

        body = to_plain(body)
    body, kwargs = _with_subject(name, body, title, kwargs)
    if plain and name == "telegram":
        kwargs = {**kwargs, "plain": True, "voice": False}
    if len(body) > MAX_TEXT_CHARS:
        return {"ok": False, "reason": f"the message is longer than {MAX_TEXT_CHARS} characters"}

    from agents.core.channels.outbound_safety import is_silence
    from agents.core.channels.send_rate_limit import allow_send
    if not allow_send(name):
        return {"ok": False, "reason": f"{name} is over its configured send rate"}

    manager = getattr(orch, "channel_manager", None)
    if key and manager is None:
        return {"ok": False, "reason": "this hub keeps no delivery receipts, so a key cannot be held to"}
    claim = {"delivery_key": _ledger_key(target, key)} if key else {}
    try:
        # H081: the caller is told how this ended and decides about a retry, so it is no reply
        # of the turn it may run in, and nothing sends it again after a restart.
        with turn_key.outside():
            if manager is not None:
                result = await manager.send(name, body, **kwargs, **claim)
            else:
                adapter = (getattr(orch, "channels", None) or {})[name]
                result = await adapter.send(body, **kwargs)
    except Exception as exc:
        logger.warning("channel.send failed on %s (type=%s)", name, type(exc).__name__)
        return {"ok": False, "reason": f"{name} raised {type(exc).__name__}"}

    receipt = {"receipt": _receipt(result, kwargs)} if isinstance(result, SendResult) else {}
    seen = {} if not receipt else {"state": receipt["receipt"]["state"],
                                   "message_ids": receipt["receipt"]["message_ids"]}
    if not result:
        # A refusal is still an attempt the owner made; record it or the log implies
        # nothing was tried.
        _audit(orch, {"channel": name, "chars": len(body), "source": source, "delivered": False,
                      **addressed, **seen})
        return {"ok": False, "reason": _why(name, result, claim), **receipt}

    audited = _audit(orch, {
        "channel": name, "chars": len(body), "source": source, "delivered": True, **addressed, **seen,
    })
    if mirror and not is_silence(body) and seen.get("state") != "already_sent":
        # A silent body reports delivered with nothing sent, so there is nothing to copy.
        from .session_mirror import mirror_delivery

        mirror_delivery(orch, name, kwargs, body, source=source)
    return {"ok": True, "channel": name, "audited": audited, **addressed, **receipt}


def _why(name: str, result: Any, claim: dict[str, str]) -> str:
    if not isinstance(result, SendResult):
        return explain(name, result)
    if result.reason == "already_tried" and claim:
        # The ledger holds the key's earlier tries; which rule held this one back decides what helps.
        store = delivery_ledger.store()
        states = set(store.key_states(claim["delivery_key"])) if store is not None else set()
        if states & {delivery_ledger.STATE_PENDING, delivery_ledger.STATE_ATTEMPTING}:
            return "a send with this key is still on its way"
        if states <= {delivery_ledger.STATE_FAILED, delivery_ledger.STATE_SKIPPED}:
            return "every try with this key failed, and three is the most. Use a new key to try again"
        return ("an earlier try with this key may have arrived. "
                "Look in the chat, and use a new key if it is not there")
    if result.status == PARTIAL and result.message_ids:
        numbers = ", ".join(str(n) for n in result.message_ids)
        return f"{explain(name, result)}: message {numbers} arrived, the rest did not"
    return explain(name, result)


__all__ = [
    "DIRECT_SEND_CHANNELS", "KEY_RULE", "MAX_SUBJECT_CHARS", "MAX_TEXT_CHARS", "OWNER_CHAT_SETTING",
    "Target", "carried_length", "configured_names", "configured_targets", "ending", "resolve_destination",
    "resolve_target", "send_to_target", "subject_problem", "valid_key",
]
