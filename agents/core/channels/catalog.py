"""catalog.py — the channels Nerva ships, and what each one declares (H090).

The one list of channels a message can leave on. ``manager`` derives from it which channel takes a
message under which governed kind and which option names a chat, ``outbound`` derives which channels
take a message without a conversation, and each adapter uses its entry as its own descriptor. A
channel that is not here is refused, whatever adapter is registered under its name.

H091: one more kind of channel is known, the one a package adds. :mod:`.packages` admits it while
the owner has it turned on, under the ``ext-`` prefix that no shipped channel has, and takes it out
again. It is not in :data:`SHIPPED`: what Nerva sends on its own goes to the shipped channels only.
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
        max_upload_bytes=50 * 1024 * 1024,      # what a bot may send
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


PACKAGED_PREFIX = "ext-"
#: The channels of packages that are turned on now.
_PACKAGED: dict[str, ChannelDescriptor] = {}


def admit(channel: str, descriptor: ChannelDescriptor) -> None:
    if not channel.startswith(PACKAGED_PREFIX) or not descriptor.send_kinds:
        raise ValueError("a packaged channel has the ext- prefix and names its send kinds")
    _PACKAGED[channel] = descriptor


def retire(channel: str) -> None:
    _PACKAGED.pop(channel, None)


def packaged(channel: object) -> ChannelDescriptor | None:
    """What a package declared for *channel*, while the owner has it on."""
    return _PACKAGED.get(channel) if isinstance(channel, str) else None


def declared(channel: object) -> ChannelDescriptor | None:
    """The declaration a message on *channel* is judged by, or None for a channel nobody knows."""
    return SHIPPED.get(channel) or packaged(channel) if isinstance(channel, str) else None


def sending(kind: str) -> tuple[str, ...]:
    """The shipped channels that send under *kind*, in their order."""
    return tuple(name for name, descriptor in SHIPPED.items() if kind in descriptor.send_kinds)


__all__ = ["PACKAGED_PREFIX", "SHIPPED", "admit", "declared", "packaged", "retire", "sending"]
