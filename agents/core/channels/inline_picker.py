"""H682: what Telegram's inline mode offers for what a person has typed after the bot's name.

Nothing here talks to Telegram or runs anything. A result is only text: tapped, it is sent as the
person's own message and goes through the gateway like any other.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from ..command_discovery import Entry, search
from .native_metadata import name_allowed

#: The most results Telegram takes in one answer.
PAGE = 50
#: The longest text a message may have.
MAX_TEXT = 4096
_TITLE = 100
_OFFSET = re.compile(r"[0-9]{1,6}\Z")


def _split(query: str) -> tuple[str, str]:
    """The first word, and everything after it exactly as it was typed."""
    query = query.lstrip()
    head = query.split(maxsplit=1)[0] if query else ""
    tail = query[len(head):]
    return head, tail if tail.strip() else ""


def _title(text: str) -> str:
    return text if len(text) <= _TITLE else text[:_TITLE - 1] + "…"


def pick(entries: Iterable[Entry], query: object, offset: object) -> tuple[list[dict], str]:
    """One page of results for *query*, and the offset of the next page ("" when there is none).

    The first word chooses; the rest goes unchanged behind the name of each result. An *offset*
    that is not one of ours is the first page."""
    head, tail = _split(query if isinstance(query, str) else "")
    start = int(offset) if isinstance(offset, str) and _OFFSET.fullmatch(offset) else 0
    offers = [(entry, entry.command + tail) for entry in search(entries, head)
              if name_allowed(entry.command, entry.command) and len(entry.command + tail) <= MAX_TEXT]
    rows = [{"type": "article", "id": str(number), "title": _title(text),
             "description": entry.about or entry.line,
             "input_message_content": {"message_text": text}}
            for number, (entry, text) in enumerate(offers[start:start + PAGE], start=start)]
    following = start + PAGE
    return rows, str(following) if following < len(offers) else ""
