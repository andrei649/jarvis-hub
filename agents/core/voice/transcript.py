"""transcript.py — what an engine heard: the words, when each was said and by whom (H529).

Every speech-to-text engine answers in one shape, :class:`Heard`. ``text`` is what a caller that only wants the
words uses. ``words`` and ``segments`` carry times in seconds from the start of the recording; a segment may name
its speaker. What an engine does not give stays None, so that nobody takes "one speaker" or "no times" for an answer
of an engine that was never able to tell.

:func:`read` takes the JSON that transcription programs and servers answer: OpenAI's ``verbose_json`` and
``diarized_json``, and WhisperX. The JSON comes from a program or a server, so it is data and is checked: times are
finite, not negative, in order and inside the recording, or none of them is used and ``problems`` says so. A speaker's
name is replaced by a number, by the order of who speaks first: a label is not a place for a server to write a line
into a prompt.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

SILENCE = "[silence]"
MAX_WORDS, MAX_SEGMENTS = 20_000, 5_000
MAX_CHARS = 400_000
#: A word this long takes no further piece: an engine whose rows never start a word would grow one without end.
MAX_WORD_CHARS = 200
MAX_SECONDS = 24 * 3600.0
#: How far a time may lie past the end of the recording, or before the time ahead of it: engines round.
SLACK_S = 0.5
WORDS_REFUSED = "word_times_unusable"
SEGMENTS_REFUSED = "segment_times_unusable"

_CONTROL = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]+")
#: What whisper.cpp writes before each part when it is asked for speakers, and after a part when the speaker
#: changes; nobody said it.
_WHO = re.compile(r"^[ \t]*\(speaker ([01?])\)", re.MULTILINE)
_TURN = re.compile(r"\[SPEAKER_TURN\][ \t]*$", re.MULTILINE)
#: Labels that say "cannot tell": they are no person.
_NOBODY = frozenset({"", "?", "unknown"})
#: Letters of scripts that put no space between words, so that a missing space says nothing about them.
_UNSPACED = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")
#: The same and their full-width stops: a letter after one of these starts a word.
_UNSPACED_END = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uff0f\uff1a-\uff20]")


@dataclass(frozen=True)
class Word:
    start: float | None         # None: the engine wrote the word and could not place it
    end: float | None
    text: str


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str
    #: 1 for who speaks first, 2 for the next; None when the engine did not say.
    speaker: int | None = None


@dataclass(frozen=True)
class Heard:
    text: str
    engine: str = ""
    language: str = ""
    #: The recording's length, when the engine says it.
    duration: float | None = None
    words: tuple[Word, ...] | None = None
    segments: tuple[Segment, ...] | None = None
    #: What the engine gave and could not be used (:data:`WORDS_REFUSED`, :data:`SEGMENTS_REFUSED`).
    problems: tuple[str, ...] = ()

    @property
    def speakers(self) -> int | None:
        """How many people the engine told apart; None when it did not try."""
        named = {segment.speaker for segment in self.segments or () if segment.speaker is not None}
        return len(named) or None

    def dialogue(self) -> str:
        """The words with who said them, a line for each turn, when two or more people speak; else ``text``."""
        if (self.speakers or 0) < 2:
            return self.text
        lines: list[tuple[int | None, list[str]]] = []
        for segment in self.segments or ():
            if not lines or lines[-1][0] != segment.speaker:
                lines.append((segment.speaker, []))
            lines[-1][1].append(segment.text)
        return "\n".join(f"{'Somebody' if who is None else f'Speaker {who}'}: {' '.join(said)}" for who, said in lines)

    def details(self) -> dict[str, Any]:
        """The fields ``POST /api/voice/stt?detail=1`` adds; null is what this engine does not give."""
        return {
            "engine": self.engine,
            "duration": self.duration,
            "words": None if self.words is None else [
                {"start": word.start, "end": word.end, "text": word.text} for word in self.words],
            "segments": None if self.segments is None else [
                {"start": part.start, "end": part.end, "text": part.text, "speaker": part.speaker}
                for part in self.segments],
            "speakers": self.speakers,
            "problems": list(self.problems),
        }


def line(value: Any) -> str:
    """One line of plain text."""
    return " ".join(_CONTROL.sub(" ", value).split()) if isinstance(value, str) else ""


def unmarked(text: str) -> str:
    """*text* without whisper.cpp's marks of who speaks."""
    return _TURN.sub("", _WHO.sub("", text))


def _seconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        seconds = float(value)
    except OverflowError:
        return None
    return round(seconds, 3) if math.isfinite(seconds) and 0 <= seconds <= MAX_SECONDS else None


def _length(value: Any) -> float | None:
    """The recording's length; OpenAI writes it as text."""
    if isinstance(value, str) and re.fullmatch(r"\d{1,6}(\.\d{1,12})?", value):
        value = float(value)
    return _seconds(value) or None


class _Unusable(ValueError):
    pass


def _starts(parts: list[list[Any]]) -> list[bool]:
    """For each row of *parts*, whether a word starts there. Whisper's rows are pieces of words, and the space in
    front of one says that a word starts; without any such space every row is a word."""
    texts = [[row.get("word", row.get("text")) if isinstance(row, Mapping) else None for row in part] for part in parts]
    if not any(isinstance(text, str) and text[:1] == " " for part in texts for text in part):
        return [True for part in texts for _text in part]
    starts = []
    for part in texts:
        before = " "
        for text in part:
            text = text if isinstance(text, str) and text else before[-1]       # an empty row changes nothing
            starts.append(text[0].isspace() or before[-1].isspace() or text[0].isalnum() and bool(
                _UNSPACED.match(text) or _UNSPACED_END.match(before[-1])))
            before = text
    return starts


def _placed(rows: Any, name: str, most: int, length: float | None, *, may_miss: bool,
            starts: list[bool] | None = None) -> list[tuple[Any, Any, str, Mapping]]:
    """``(start, end, text, row)`` of each row that has a text, or :class:`_Unusable`. A row that *starts* no word
    belongs to the word before it; its own time is checked all the same."""
    if not isinstance(rows, list) or len(rows) > most:
        raise _Unusable
    found, before = [], 0.0
    for at, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise _Unusable
        text = line(row.get(name, row.get("text")))
        if not text:
            continue
        start, end = _seconds(row.get("start")), _seconds(row.get("end"))
        if not (may_miss and row.get("start") is None and row.get("end") is None):
            if (start is None or end is None or end < start or start < before - SLACK_S
                    or (length is not None and end > length + SLACK_S)):
                raise _Unusable
            before = start
        if starts and found and not starts[at] and len(found[-1][2]) < MAX_WORD_CHARS:
            since, until, piece, row = found.pop()
            start = since if start is None or since is not None and since < start else start
            end = until if end is None or until is not None and until > end else end
            text = piece + text
        found.append((start, end, text, row))
    return found


def read(payload: Any, *, engine: str = "", language: str = "", length: float | None = None) -> Heard | None:
    """*payload* as :class:`Heard`, or None when it is no transcript. *length*: the recording's, when it is known."""
    if not isinstance(payload, Mapping) or not any(
            isinstance(payload.get(key), kind) for key, kind in (("text", str), ("segments", list), ("words", list))):
        return None
    length = length or _length(payload.get("duration"))
    problems: list[str] = []
    segments = words = None
    rows = payload.get("segments")
    if rows is not None:
        try:
            placed = _placed(rows, "text", MAX_SEGMENTS, length, may_miss=False)
            numbers: dict[str, int] = {}
            segments = tuple(Segment(start, end, text, _number(row.get("speaker"), numbers))
                             for start, end, text, row in placed)
        except _Unusable:
            problems.append(SEGMENTS_REFUSED)
    parts = [payload.get("words", payload.get("word_segments"))]
    if parts == [None] and isinstance(rows, list) and any(isinstance(row, Mapping) and row.get("words") for row in rows):
        parts = [row.get("words") or [] for row in rows if isinstance(row, Mapping)]
    if parts != [None]:
        try:
            if not all(isinstance(part, list) for part in parts):
                raise _Unusable
            words = tuple(Word(start, end, text) for start, end, text, _row in
                          _placed([row for part in parts for row in part], "word", MAX_WORDS, length, may_miss=True,
                                  starts=_starts(parts)))
        except _Unusable:
            problems.append(WORDS_REFUSED)
    text = payload.get("text")
    text = line(unmarked(text) if isinstance(text, str) else text)
    if not text and isinstance(rows, list):
        text = " ".join(filter(None, (line(row.get("text")) for row in rows if isinstance(row, Mapping))))
    if not text and words:
        text = " ".join(word.text for word in words)
    return Heard(text[:MAX_CHARS], engine, language or line(payload.get("language"))[:20],
                 length, words, segments, tuple(problems))


def _number(label: Any, numbers: dict[str, int]) -> int | None:
    name = line(label) if isinstance(label, str) else str(label) if type(label) is int else ""
    return None if name.lower() in _NOBODY else numbers.setdefault(name, len(numbers) + 1)


def from_whisper(segments: Iterable[Any], info: Any, *, words: bool) -> Heard:
    """What faster-whisper heard. The work happens while *segments* is walked."""
    rows, text = [], []
    for part in segments:
        text.append(part.text)
        rows.append({"start": getattr(part, "start", None), "end": getattr(part, "end", None), "text": part.text,
                     "words": [{"word": w.word, "start": w.start, "end": w.end} for w in getattr(part, "words", None) or ()]
                     if words else None})
    said = " ".join(text).strip()
    length = _seconds(getattr(info, "duration", None))
    heard = read({"segments": rows}, engine="faster-whisper", length=length)
    return replace(heard, text=said, duration=length) if heard is not None else Heard(said, "faster-whisper", duration=length)


#: whisper.cpp's line, ``[00:00:00.000 --> 00:00:02.500]  text`` (what it prints without ``-nt``).
_STAMPED = re.compile(r"\s*\[\s*(\d{1,2}(?::\d{2}){1,2}(?:[.,]\d{1,3})?)\s*-->\s*(\d{1,2}(?::\d{2}){1,2}(?:[.,]\d{1,3})?)\s*\](.*)")


_BLANK = re.compile(r"\s*\[\s*BLANK_AUDIO\s*\]\s*", re.IGNORECASE)


def stamped(output: str, *, engine: str = "") -> tuple[Segment, ...] | None:
    """The timed lines of a program that prints them, or None when a line has no time."""
    rows = []
    for text in filter(str.strip, output.splitlines()):
        found = _STAMPED.fullmatch(text)
        if found is None:
            return None
        who, said = _WHO.match(found[3]), unmarked(found[3])
        if not _BLANK.fullmatch(said):
            rows.append({"start": _clock(found[1]), "end": _clock(found[2]), "text": said, "speaker": who and who[1]})
    heard = read({"segments": rows}, engine=engine) if rows else None
    return heard.segments if heard is not None else None


def _clock(text: str) -> float:
    seconds = 0.0
    for part in text.replace(",", ".").split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


__all__ = ["MAX_SEGMENTS", "MAX_WORDS", "SEGMENTS_REFUSED", "SILENCE", "WORDS_REFUSED", "Heard", "Segment", "Word",
           "from_whisper", "line", "read", "stamped", "unmarked"]
