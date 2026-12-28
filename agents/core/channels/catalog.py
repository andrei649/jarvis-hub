"""catalog.py — the channels Nerva ships, and what each one declares (H090).

The one list of channels a message can leave on. ``manager`` derives from it which channel takes a
message under which governed kind and which option names a chat, ``outbound`` derives which channels
take a message without a conversation, and each adapter uses its entry as its own descriptor. A
channel that is not here is refused, whatever adapter is registered under its name.
"""

from __future__ import annotations

from .descriptor import (
    DIALECT_MARKDOWN,
    DIALECT_TELEGRAM_HTML,
    INBOUND_RULES,
    REPLY_KIND,
    SEND_KIND,
    ChannelDescriptor,
)
from .inbound_media import READABLE_KINDS, RECOGNISED_KINDS

SHIPPED: dict[str, ChannelDescriptor] = {
    "telegram": ChannelDescriptor(
        dialect=DIALECT_TELEGRAM_HTML,
        max_message_length=4096,
        supports_edit=True,
        supports_media=True,
        supports_threads=True,
        supports_typing=True,
        supports_reactions=True,
        supports_delete=True,
        recognises_media=RECOGNISED_KINDS,
        reads_media=tuple(sorted(READABLE_KINDS)),
        send_kinds=(SEND_KIND, REPLY_KIND),
        target_keys=("chat_id",),
        inbound_rules=INBOUND_RULES,
    ),
    # Its reader is a page of the hub, which renders Markdown and shows a turn as it runs.
    "web": ChannelDescriptor(dialect=DIALECT_MARKDOWN, permanent_messages=False,
                             send_kinds=(SEND_KIND, REPLY_KIND), target_keys=("client_id",),
                             inbound_rules=("schedule",)),
    "voice": ChannelDescriptor(speaks=True, send_kinds=(SEND_KIND,), inbound_rules=("schedule",)),
}


def sending(kind: str) -> tuple[str, ...]:
    """The shipped channels that send under *kind*, in their order."""
    return tuple(name for name, descriptor in SHIPPED.items() if kind in descriptor.send_kinds)


__all__ = ["SHIPPED", "sending"]
