"""
parser_whatsapp.py — Parses WhatsApp exported .txt files.

A phone writes its export in its own language settings. Android and iPhone each have a layout:

  12/05/2026, 14:32 - Ana: Salut, ce faci?
  [12.05.2026, 14:32:21] Ana: Salut, ce faci?

and the date inside it varies: ``/``, ``.`` or ``-``; day, month or year first; two or four year
digits; with or without seconds and AM/PM. Direction marks (U+200E) may start a line or a text.
What is read here:

  - One export is written by one phone, so every message line has the layout of the first one. A
    line of another layout is text somebody pasted, and stays with the message it is in. (A
    pasted line of the *same* layout cannot be told from a message: the file does not say.)
  - A message continues over the following lines until the next message line.
  - Whether ``12/05`` is 12 May or December 5 is settled once for the file (``_day_first``).
  - WhatsApp's own notes (who joined, the encryption notice) are not messages. On Android they
    have no "Name:"; on an iPhone they follow a direction mark. Words alone ("added", "removed")
    never make a line such a note, because people write those words too.
"""

import logging
import re
from collections.abc import Iterable, Iterator
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from typing import Generator, Optional

from agents.core.security import taint

from .normalizer import NormalizedMessage
from .owner_names import INVISIBLE, name_key, split_names

logger = logging.getLogger("jarvis.ingestion.whatsapp")

_LRM = "\u200e"
_OTHER_MARKS = {mark: None for mark in INVISIBLE if mark != ord(_LRM)}
_STAMP = (r"(?P<a>\d{4}|\d{1,2})(?P<sep>[./-])\s?(?P<b>\d{1,2})(?P=sep)\s?(?P<c>\d{4}|\d{1,2})(?:\.|\sг\.)?(?P<comma>,)?\s+"
          r"(?:(?:à|at|klo|kl\.?)\s+)?(?P<hour>\d{1,2})[:.](?P<minute>\d{2})(?:[:.](?P<second>\d{2}))?"
          r"(?:\s?(?P<half>[AaPp])\.?\s?[Mm]\.?)?")
_MESSAGE_LINE = (
    re.compile(rf"\[{_STAMP}\]\s(?P<rest>.*)"),      # iPhone
    re.compile(rf"{_STAMP}\s[-–]\s(?P<rest>.*)"),     # Android
)
# ": " ends the sender, so a name such as "Ana :)" stays whole.
_SENDER_AND_TEXT = re.compile(rf"(?P<sender>.+?):(?:\s|(?={_LRM})|$)\s*(?P<text>.*)")
_QUOTED = re.compile(r'"[^"]*"|“[^“”]*”|„[^„”“]*[”“]|«[^«»]*»')
_OPEN_QUOTE = re.compile(r'["“„«]')
_CLOSE_QUOTE = re.compile(r'["”“»]')
# What an iPhone calls a file somebody sent, next to the "_chat.txt" of an unpacked export.
_IPHONE_ATTACHMENT = re.compile(r"\d{8}-")

_NOTICE = re.compile(
    r"(?:messages (?:and calls|(?:you send )?to this (?:chat|group)(?: and calls)?) are (?:now )?"
    r"(?:end-to-end encrypted|secured with end-to-end encryption)"
    r"|mesajele și apelurile sunt criptate integral)(?:\.|$)", re.IGNORECASE)
# Only asked of a text WhatsApp marked as its own (it starts with a direction mark), which a
# person can still have typed or pasted: hence no "<attached: ...>", no "I added", and no
# file name ("list added.pdf (file attached)"), which has the sender's own words after it.
_MARKED_NOTE = re.compile(
    r"(?!<|(?:i|we|he|she|it|they)\b|.*\.\w{2,5}(?:\s[(•]|$)).*?(?:end-to-end|criptat|chiffr|verschlüssel|cifrad|crittograf|versleuteld|szyfrowan"
    r"|\b(?:joined|left|added|removed|created|changed)\b"
    r"|\b(?:s-a alăturat|te-ai alăturat|a ieșit|a adăugat|a eliminat|a creat|a schimbat|s-a schimbat)\b)", re.IGNORECASE)


def _layout(match: re.Match) -> tuple:
    """What stays the same on every message line of one export."""
    return (match.string.startswith("["), match["sep"], match["comma"], len(match["a"]) == 4,
            len(match["c"]) == 4, match["second"] is None, match["half"] is None)


def _when(match: re.Match, day_first: bool) -> Optional[datetime]:
    """The line's local date and time, or None when there is no such moment (or none this
    computer can store: a pasted year 1 must not stop the whole import)."""
    if len(match["a"]) == 4:
        year, month, day = match["a"], match["b"], match["c"]
    elif day_first:
        day, month, year = match["a"], match["b"], match["c"]
    else:
        month, day, year = match["a"], match["b"], match["c"]
    if len(year) not in (2, 4):
        return None
    hour = int(match["hour"])
    if match["half"]:
        afternoon = match["half"].lower() == "p"
        if afternoon and hour < 12:
            hour += 12
        elif not afternoon and hour == 12:
            hour = 0
    try:
        when = datetime(int(year) + (2000 if len(year) == 2 else 0), int(month), int(day),
                        hour, int(match["minute"]), int(match["second"] or 0))
        when.timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return when


def _lines(text: str) -> Iterator[tuple[str, Optional[re.Match]]]:
    """Each line, with a match when it starts a message of this export."""
    layout = None
    # "\n" only: str.splitlines also cuts at characters a message may hold (U+2028).
    for raw in text.split("\n"):
        line = raw.translate(_OTHER_MARKS).lstrip(_LRM)
        match = next((m for m in (p.match(line) for p in _MESSAGE_LINE) if m), None)
        if match and (_when(match, True) or _when(match, False)):
            layout = layout or _layout(match)
            if _layout(match) == layout:
                yield line, match
                continue
        yield line, None


def _day_first(matches: list[re.Match]) -> bool:
    """Whether this file writes the day before the month.

    Only ``/`` is used both ways. A number above 12 settles it; else the reading that keeps the
    messages in time order, as an export is; else the United States style (no leading zero, a
    short year, AM/PM) means month first, and anything else day first.
    """
    if not matches or matches[0]["sep"] != "/":
        return True
    first_over = sum(int(m["a"]) > 12 for m in matches)
    second_over = sum(int(m["b"]) > 12 for m in matches)
    if first_over != second_over:
        return first_over > second_over

    def steps_back(day_first: bool) -> int:
        days = [when.date() for when in (_when(m, day_first) for m in matches) if when]
        return sum(later < earlier for earlier, later in pairwise(days))

    back_day_first, back_month_first = steps_back(True), steps_back(False)
    if back_day_first != back_month_first:
        return back_day_first < back_month_first
    return not all(m["half"] and m["half"].isupper() and len(m["c"]) == 2
                   and not m["a"].startswith("0") and not m["b"].startswith("0") for m in matches)


def _sender_and_text(rest: str) -> Optional[tuple[str, str]]:
    """Who wrote the message and its first line; None for WhatsApp's own note."""
    match = _SENDER_AND_TEXT.match(rest)
    if match is None:
        return None
    sender = match["sender"].replace(_LRM, "").strip()
    # 'Ana created group "Plan: Roma"': that colon is in a quoted name, not after a sender.
    if not sender or (_OPEN_QUOTE.search(_QUOTED.sub("", sender)) and _CLOSE_QUOTE.search(match["text"])):
        return None
    text = match["text"].replace(_LRM, "").strip()
    if _NOTICE.match(text) or (match["text"].startswith(_LRM) and _MARKED_NOTE.match(text)):
        return None
    return sender, text


def _messages(text: str) -> Iterator[tuple[str, str, float]]:
    """``(sender, text, timestamp)`` of every message in one export, in file order."""
    lines = list(_lines(text))
    day_first = _day_first([match for _, match in lines if match])
    current: Optional[tuple[str, datetime, list[str]]] = None

    def finished() -> Iterator[tuple[str, str, float]]:
        if current is not None:
            body = "\n".join(current[2]).strip()
            if body:
                yield current[0], body, current[1].timestamp()

    for line, match in lines:
        when = _when(match, day_first) if match else None
        if when is None:
            if current is not None:
                current[2].append(line.replace(_LRM, "").rstrip())
            continue
        yield from finished()
        parts = _sender_and_text(match["rest"])
        current = (parts[0], when, [parts[1]]) if parts else None
    yield from finished()


class WhatsAppParser:
    def __init__(self, my_name: str | Iterable[str] = ()):
        self.set_owner_names(my_name)
        #: Files of the last ``parse_directory`` that held no message this parser can read.
        self.unread: list[str] = []

    def set_owner_names(self, owner_names: str | Iterable[str]) -> None:
        self._owner_keys = {name_key(name) for name in split_names(owner_names)}

    def _is_me(self, sender: str) -> bool:
        return name_key(sender) in self._owner_keys

    def parse_file(self, path: Path) -> list[NormalizedMessage]:
        messages = []
        if not path.exists():
            logger.warning(f"WA file not found: {path}")
            return messages

        try:
            text = path.read_text(encoding="utf-8")
        except Exception as e:
            logger.warning(f"Failed to read {path}: {e}")
            return messages

        # An iPhone names every export "_chat.txt": the folder it was unpacked to tells them apart.
        conversation_id = path.parent.name if path.stem == "_chat" else path.stem

        for sender, msg_text, ts in _messages(text):
            is_me = self._is_me(sender)
            # TASK-3/H23.6: another person's message from an external chat export —
            # mark it so any action later built from it escalates through the
            # kernel instead of auto-executing. The owner's own messages stay
            # untainted.
            metadata = taint.mark({}, source="whatsapp") if not is_me else {}
            messages.append(
                NormalizedMessage(
                    source="whatsapp",
                    conversation_id=conversation_id,
                    sender=sender,
                    is_me=is_me,
                    text=msg_text,
                    timestamp=ts,
                    metadata=metadata,
                )
            )

        logger.info(f"WA: {len(messages)} messages from '{conversation_id}'")
        return messages

    def parse_directory(self, directory: Path) -> Generator[NormalizedMessage, None, None]:
        self.unread = []
        if not directory.exists():
            logger.warning(f"WA directory not found: {directory}")
            return

        for f in sorted(directory.rglob("*.txt")):
            # Its text is the person's who sent it, whatever names it holds.
            if _IPHONE_ATTACHMENT.match(f.name) and (f.parent / "_chat.txt").is_file():
                continue
            messages = self.parse_file(f)
            if not messages:
                self.unread.append(f.relative_to(directory).as_posix())
            yield from messages
