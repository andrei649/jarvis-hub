"""unbegun.py — what a person wrote that Nerva took from Telegram but had not begun to answer (H116).

Telegram hands an update over once: when the bot asks for the next one, the earlier ones are gone
there. A message may then still wait here: behind the answer its chat is getting, in the short window
in which a burst is collected, or in a backlog that is being read. A hub that stopped in that moment
lost it without a word.

So the update is kept in the reliability store from the write that moves the read position until its
turn begins, and the next start reads what is left as part of the backlog: under the same bounds, the
same gates and the same refusal of commands (:mod:`.backfill`). It is deleted **before** the turn
begins, so nothing that ran, even in part, is ever run again.
A reply to a question Nerva asked is not kept: an old one answers nothing.

Only a message Nerva would answer is kept: not a stranger's, and not one of a room that is not meant
for the bot. The copy is encrypted with the hub's at-rest key; without that key nothing is kept. Of a
command only its name is kept, because it is never run from here and a link's code may stand behind it.
The copies are left out of a backup.
"""

from __future__ import annotations

import json
import logging

from ..security.store_seal import open_whole, seal_whole

logger = logging.getLogger("jarvis.channels.unbegun")

#: No older than the longest window a backlog may have, and not more than this many.
KEEP_S = 24 * 3600
KEEP_MAX = 500
#: A message that never gets as far as its turn (reading its file ends the process) is dropped after
#: this many starts, so that it cannot keep the hub from running.
MAX_STARTS = 3


def sealed(update: dict) -> bytes | None:
    """The copy of *update* to keep, or None when it cannot be encrypted."""
    try:
        return seal_whole(json.dumps(update).encode())
    except Exception as exc:  # noqa: BLE001 — the message is answered all the same, only its copy is missing
        logger.warning("a waiting message could not be kept for a restart (%s)", type(exc).__name__)
        return None


def opened(rows: list[tuple[int, bytes]]) -> list[dict]:
    """The updates of *rows*, in order; one that cannot be read here is left out."""
    updates, unread = [], 0
    for number, body in rows:
        try:
            raw = open_whole(body)
            update = json.loads(raw) if raw is not None else None
        except Exception:  # noqa: BLE001 — counted and said below
            update = None
        if isinstance(update, dict) and update.get("update_id") == number:
            updates.append(update)
        else:
            unread += 1
    if unread:
        logger.warning("%d message(s) that waited at the last stop could not be read back", unread)
    return updates


__all__ = ["KEEP_MAX", "KEEP_S", "MAX_STARTS", "opened", "sealed"]
