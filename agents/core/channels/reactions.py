"""H080: an emoji that somebody put on a message, or took away, as one event of every messenger.

An adapter hands over what its platform said; :func:`changed` tells the hooks and the extensions the
same few facts whichever platform it was. The people, the chat and the message are named by references
that mean nothing outside this hub and end when it stops: a watcher can tell that two reactions were
on one message or came from one person, and nothing else. A reaction starts no turn, answers no question
and approves nothing.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Any

EVENT = "reaction.changed"
MAX_EMOJIS = 12
_KEY = secrets.token_bytes(32)


def reference(kind: str, *parts: object) -> str:
    """The name of a chat, a person or a message for as long as this hub runs."""
    return hmac.new(_KEY, "\x1f".join((kind, *map(str, parts))).encode("utf-8", "replace"), hashlib.sha256).hexdigest()[:16]


def telegram_names(reactions: Any) -> list[str]:
    """The names of a Telegram list of reactions: an emoji as it is, an emoji of a pack by its number."""
    names = []
    for item in reactions[:MAX_EMOJIS] if isinstance(reactions, list) else []:
        kind = item.get("type") if isinstance(item, dict) else None
        emoji, pack = (item.get("emoji"), item.get("custom_emoji_id")) if kind else (None, None)
        if kind == "emoji" and isinstance(emoji, str) and 0 < len(emoji) <= 16 and not any(c.isspace() for c in emoji):
            names.append(emoji)
        elif kind == "custom_emoji" and isinstance(pack, str) and pack.isascii() and pack.isdigit() and len(pack) <= 32:
            names.append(f"custom:{pack}")
        elif kind == "paid":
            names.append("paid")
    return names


def changed(channel: str, *, chat: object, message: object, sender: object, in_room: bool, before: list[str],
            after: list[str]) -> bool:
    """Tell what changed on one message; False when nothing did."""
    from ..extensions.events import tell

    added = [name for name in after if name not in before]
    removed = [name for name in before if name not in after]
    if not added and not removed:
        return False
    tell(EVENT, channel=channel, chat_kind="room" if in_room else "direct", chat_ref=reference("chat", channel, chat),
         message_ref=reference("message", channel, chat, message), sender_ref=reference("sender", channel, sender),
         added=" ".join(added), removed=" ".join(removed))
    return True


__all__ = ["EVENT", "changed", "reference", "telegram_names"]
