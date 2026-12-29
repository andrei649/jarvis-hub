"""Send again the reply a restart or an outage cut off (H081).

``delivery_ledger`` keeps the text of each reply, encrypted, until the platform confirms it.
This module makes that copy (:func:`kept`) and, while the hub runs, sends what still waits:

* after a restart, every reply of the last 24 hours that the dead process did not get through.
  One that provably never left goes out as it was. One that may have arrived goes out under
  :data:`MAY_BE_A_DUPLICATE`;
* after an outage without a restart, only a reply whose failure is in
  ``delivery_ledger.TRANSIENT``: proof that nothing arrived. A reply that may have arrived waits
  for the restart rule.

It sends stored words and nothing else: no turn, tool or model runs again, a file the reply
named is not attached again, and no voice note is made. A reply is tried three times in all. It
is dropped when its chat is gone or its sender may no longer write to the bot, and it waits while
the emergency stop is on, in safe mode, and while its channel is paused or not connected.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from . import delivery_ledger, turn_key, turn_progress, turn_sign
from .ephemeral import EphemeralReply
from .media_delivery import extract_directives
from .outbound_safety import sanitize_outbound
from .session import SessionSource, build_session_key

logger = logging.getLogger("jarvis.channels.redelivery")

#: The channel whose chats outlive a restart. A browser window or a spoken answer does not.
CHANNELS = ("telegram",)
#: Seconds between two looks at what waits.
INTERVAL_S = 5.0
MAY_BE_A_DUPLICATE = ("Recovered reply. Its delivery was not confirmed before Nerva restarted, "
                      "so this may be a duplicate:")
_FOLDERS = re.compile(r".*[\\/]")


def kept(channel: str, target: str, message: Any, options: dict) -> delivery_ledger.KeptReply | None:
    """The copy of *message* to store beside its receipt, or None when it is not a reply that is
    sent again: not of a turn of this chat, a passing system notice, or no key to encrypt with."""
    turn = turn_key.of_chat(channel, target)
    if channel not in CHANNELS or turn is None or isinstance(message, EphemeralReply):
        return None
    try:
        text, plain = str(sanitize_outbound(str(message or ""))), options.get("plain") is True
        if not plain and "MEDIA:" in text:
            # The copy goes out after the turn, when nothing may attach a file or show its path.
            text, paths = extract_directives(text)
            text = "\n".join([text, *(f"[file of this reply, not attached to this copy: {_FOLDERS.sub('', path)}]"
                                      for path in paths)]).strip()
        if not text.strip():
            return None
        topic = options.get("message_thread_id") or turn.topic
        from ..security.store_seal import seal_whole

        body = seal_whole(json.dumps({"text": text, "chat": options.get("chat_id", target), "topic": topic,
                                      "plain": plain, "sender": turn.sender}).encode())
    except Exception as exc:  # noqa: BLE001 — the reply goes out all the same, only its copy is missing
        logger.warning("a reply's text could not be kept for a restart (%s)", type(exc).__name__)
        return None
    return delivery_ledger.KeptReply(body, turn.session or route(channel, target, topic))


def route(channel: str, chat: Any, topic: Any = None) -> str:
    """The session a chat (and topic) starts with, for a reply whose turn named none."""
    return build_session_key(SessionSource(channel=channel, thread_id=f"{chat}:topic:{topic}" if topic else str(chat)))


def _opened(body: bytes) -> dict | None:
    from ..security.store_seal import open_whole

    try:
        raw = open_whole(body)
        reply = json.loads(raw) if raw is not None else None
    except ValueError:
        return None
    return reply if isinstance(reply, dict) and isinstance(reply.get("text"), str) else None


def _held() -> bool:
    """Whether nothing may be sent now. A state that cannot be read holds."""
    from .. import estop, safe_mode

    try:
        return safe_mode.enabled() or estop.check_paused("reply-redelivery", logger)
    except Exception:
        return True


async def sweep(manager: Any, ready) -> int:
    """Send what waits on each channel that is *ready*; how many arrived. A try that fails ends
    the pass for its channel: the next one would meet the same outage."""
    store = delivery_ledger.store()
    if store is None:
        return 0
    store.recover()      # also what startup had to leave: the dead hub's pid looked alive then
    arrived = 0
    for channel in CHANNELS:
        while store.waiting(channel) and ready(channel) and not _held():
            waiting = store.claim_waiting(channel)
            if waiting is None:
                break
            if not await _send(manager, store, channel, waiting):
                break
            arrived += 1
    if arrived:
        logger.info("%d interrupted reply(ies) sent again", arrived)
    return arrived


async def _send(manager: Any, store: Any, channel: str, waiting: delivery_ledger.WaitingReply) -> bool:
    """One more try of *waiting*, as the same receipt. True also for one that is given up: it
    says nothing about the next."""
    note = "recovered_maybe_duplicate" if waiting.uncertain else "recovered"
    adapter, reply = manager.get(channel), _opened(waiting.body)
    delivery = delivery_ledger.Delivery(store, waiting.id, send=True, sent_note=note,
                                        asker=(reply or {}).get("sender"))
    refusal = ("copy_unreadable" if reply is None
               else "dead_target" if store.is_dead(channel, waiting.target)
               else None if _may_receive(adapter, reply) else "recipient_not_allowed")
    if refusal is not None:
        delivery.give_up(refusal)
        return True
    text = f"{MAY_BE_A_DUPLICATE}\n\n{reply['text']}" if waiting.uncertain else reply["text"]
    options = {"chat_id": reply["chat"], "plain": reply["plain"], "voice": False}
    if reply["topic"]:
        options["message_thread_id"] = reply["topic"]
    with turn_key.outside():
        return await manager.send_again(channel, text, delivery, **options)


def _may_receive(adapter: Any, reply: dict) -> bool:
    """The gate a message of this person passes now: who may write to the bot can change."""
    allowed = getattr(adapter, "may_receive", None)
    try:
        return callable(allowed) and allowed(reply["chat"], reply["sender"], reply["topic"]) is True
    except Exception:
        logger.warning("could not check who may receive an interrupted reply", exc_info=True)
        return False


async def run(manager: Any, ready, going) -> None:
    """Look every :data:`INTERVAL_S` seconds while *going* says so."""
    while going():
        await asyncio.sleep(INTERVAL_S)
        if not going():
            return
        try:
            await turn_progress.clear_left(manager, ready, _held)       # H068: "Still working", says a dead hub
            await turn_sign.clear_left(manager, ready, _held)           # H105: so does its sign on a message
            await sweep(manager, ready)
        except Exception:
            logger.warning("Interrupted replies could not be sent again", exc_info=True)


__all__ = ["CHANNELS", "INTERVAL_S", "MAY_BE_A_DUPLICATE", "kept", "route", "run", "sweep"]
