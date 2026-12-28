"""One reply written in place, on every channel that can edit a message (H068), or said while it is
written on a channel that speaks (H527).

A channel says so with ``ChannelDescriptor.supports_edit`` and supplies ``begin_stream``: a draft
with ``push`` (the text so far), ``refresh`` (a status line under it, "" for none) and ``finish`` (the final
text, rendered as ``send`` renders it). Both kinds of reply use that one draft:

* the answer of a turn (:func:`open_draft`). The ``channel.send`` contract is judged once, when
  the draft is opened, and covers every frame of it;
* an approved ``channel.reply`` (:func:`write`). ``ChannelManager.send_channel_reply`` has judged
  its contract and holds its one receipt. Only the approved text is shown, from its beginning.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from typing import Any

from ..automation_contracts import contract_denial
from . import delivery_ledger
from .base import ChannelAdapter
from .ephemeral import EphemeralReply
from .outbound_safety import is_silence

logger = logging.getLogger("jarvis.channels.reply_stream")

#: An approved text at most this long is one message at once: there is nothing to watch grow.
SHORT_CHARS = 400
#: How many partial frames an approved text gets at most before its final one.
MAX_FRAMES = 3
#: What a send may name and still be written in place. Anything else changes how it is sent.
_PLACE = frozenset({"chat_id", "client_id", "message_thread_id"})


def can_edit(adapter: Any) -> bool:
    """Whether *adapter* says it can edit a message and brings the draft that does it. One that
    only says so is sent whole replies."""
    draft = getattr(type(adapter), "begin_stream", None)
    return (getattr(getattr(adapter, "descriptor", None), "supports_edit", False) is True
            and callable(draft) and draft is not ChannelAdapter.begin_stream)


def speaks(adapter: Any) -> bool:
    """Whether *adapter* says a reply aloud and brings the draft that does it as it is written."""
    draft = getattr(type(adapter), "begin_stream", None)
    return (getattr(getattr(adapter, "descriptor", None), "speaks", False) is True
            and callable(draft) and draft is not ChannelAdapter.begin_stream)


def open_draft(channels: Mapping[str, Any], channel: str, options: dict) -> Any:
    """The draft of a turn's answer to *options*' chat, or None when it must be sent whole: the
    channel can neither edit nor speak, or the contract every message of a turn passes refuses this one."""
    from .manager import CHANNEL_SEND_CONTRACT, CHANNEL_SEND_CONTRACT_KIND, ChannelManager

    adapter = channels.get(channel)
    if not can_edit(adapter) and not speaks(adapter):
        return None
    judged = CHANNEL_SEND_CONTRACT.evaluate(
        ChannelManager._contract_payload_for(CHANNEL_SEND_CONTRACT_KIND, channel, "", options), now=time.time())
    if contract_denial(judged) is not None:
        return None
    return adapter.begin_stream(chat_id=options.get("chat_id"))


def _frames(text: str) -> list[str]:
    """*text* in up to ``MAX_FRAMES + 1`` parts of whole words; joined they are *text*."""
    size = max(SHORT_CHARS, len(text) // (MAX_FRAMES + 1) + 1)
    parts, at = [], 0
    while len(text) - at > size:
        cut = max(text.rfind(" ", at, at + size), text.rfind("\n", at, at + size)) + 1
        if cut <= at:
            break               # one unbroken run of characters: the rest arrives with the final text
        parts.append(text[at:cut])
        at = cut
    return [*parts, text[at:]]


def written_in_place(adapter: Any, text: Any, options: dict) -> bool:
    """Whether an approved *text* is long enough, and of the plain kind, to be written in place."""
    topic = options.get("message_thread_id")
    if topic is not None and (type(topic) is not int or topic <= 0):
        return False            # ``send`` refuses it
    return (can_edit(adapter) and isinstance(text, str) and not isinstance(text, EphemeralReply)
            and not set(options) - _PLACE and len(text) > SHORT_CHARS and not is_silence(text))


async def write(adapter: Any, text: str, options: dict) -> Any:
    """Write the approved *text* in place. The caller holds the receipt (``ChannelManager``)."""
    draft = adapter.begin_stream(**options, receipted=True)
    if draft is None:
        return await adapter.send(text, **options)
    for part in _frames(text)[:-1]:
        # A frame that failed says nothing of the reply: the final text below decides that.
        failure, token = delivery_ledger.begin_outcome()
        try:
            await draft.push(part)
        finally:
            delivery_ledger.end_outcome(token)
        if failure.kind is not None:
            break
        if draft.started:
            await asyncio.sleep(draft.interval)
    return await draft.finish(text)


__all__ = ["MAX_FRAMES", "SHORT_CHARS", "can_edit", "open_draft", "write", "written_in_place"]
