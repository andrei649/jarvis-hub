"""H224 — the line editor of the terminal chat: every key and mouse action of ``nerva chat -i``.

GNU readline has no menu, no mouse and no way to do something beside the draft, macOS's libedit
has less, and Windows has nothing. This editor is the standard library's (``termios``, or the
console functions of Windows), so it is the same on all three.

Three parts, from the terminal inwards:

* :class:`Decoder` turns bytes into events, whatever pieces they come in. What is no key, no paste
  and no mouse report is dropped whole, also when a slow line tore it in two: its late rest is known
  by its shape (:data:`_LATE`, :data:`_LATE_ANSWER`) and never becomes text.
* :class:`Draft` is the text, its cursor, a selection, undo and what was cut.
* :class:`LineEditor` reads events, changes the draft and draws it. Output that comes while a
  person types goes above the draft (:meth:`LineEditor.above`).

**No input is lost.** A key never throws the draft away without a way back: what is cleared or cut
is there again with Ctrl+Y, an action of the chat (the editor, a menu, a picture) runs beside the
draft, and what is typed while no prompt is open waits for the next one.

**The terminal gets its own settings back** when the prompt closes, for each action, and when the
program is suspended or told to end. Mouse reporting is off until ``/mouse on``: a program that is
killed cannot give it back.
"""
from __future__ import annotations

import collections
import contextlib
import functools
import os
import re
import signal
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, NamedTuple

#: How long a lone ESC may wait for the rest of a sequence before it is the Esc key.
ESC_WAIT = 0.1
#: A terminal sequence longer than this is none.
SEQUENCE_LIMIT = 64
UNDO_LIMIT = 100
KILL_LIMIT = 20
MENU_ROWS = 8
#: Wheel steps that come closer together than this move three rows at a time (never with a modifier).
WHEEL_FAST = 0.04

PASTE_ON, PASTE_OFF = "\x1b[?2004h", "\x1b[?2004l"
#: Press, release, wheel and movement with a button down, as SGR reports.
MOUSE_ON, MOUSE_OFF = "\x1b[?1002h\x1b[?1006h", "\x1b[?1002l\x1b[?1006l"
WHERE = "\x1b[6n"


# ── events ───────────────────────────────────────────────────────────────────

class Text(NamedTuple):
    text: str


class Key(NamedTuple):
    name: str


class Paste(NamedTuple):
    text: str


class Mouse(NamedTuple):
    kind: str                           # press, drag, release, wheel-up, wheel-down
    row: int                            # both from 0
    col: int
    modified: bool = False


class Cursor(NamedTuple):
    row: int
    col: int


Event = Text | Key | Paste | Mouse | Cursor

_FINALS = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end",
           "P": "f1", "Q": "f2", "S": "f4"}
_TILDES = {1: "home", 2: "insert", 3: "delete", 4: "end", 5: "pageup", 6: "pagedown", 7: "home", 8: "end"}
_NAMED = {9: "tab", 13: "enter", 27: "esc", 127: "backspace", 8: "backspace", 57414: "enter"}
_CONTROLS = {0x00: "ctrl+space", 0x08: "backspace", 0x09: "tab", 0x0A: "enter", 0x0D: "enter",
             0x1C: "ctrl+\\", 0x1D: "ctrl+]", 0x1E: "ctrl+^", 0x1F: "ctrl+_", 0x7F: "backspace"}
_PASTE_START, _PASTE_END = b"\x1b[200~", b"\x1b[201~"


def key_name(base: str, modifiers: int) -> str:
    """*modifiers* as terminals send them, less one: shift 1, alt 2, ctrl 4, super 8."""
    names = [name for bit, name in ((8, "cmd"), (4, "ctrl"), (2, "alt"), (1, "shift")) if modifiers & bit]
    return "+".join([*names, base])


class Decoder:
    """Bytes of a terminal to events. :meth:`feed` takes them in pieces of any size;
    :meth:`flush` says that nothing more came for a moment."""

    def __init__(self) -> None:
        self._buffer = b""
        self._paste: bytearray | None = None
        self._scanned = 0
        self._cut = b""                                # a sequence that time has ended; its rest may be late
        self._answer = False                           # inside an answer of the terminal, dropped to its end

    @property
    def waiting(self) -> bool:
        """Whether a sequence has begun that only time can end."""
        return (bool(self._buffer) or self._answer) and self._paste is None

    def feed(self, data: bytes) -> list[Event]:
        if self._paste is not None and data == b"\x03" and not self._buffer:
            return self._end_paste()            # a paste that never ends: Ctrl+C keeps what came
        cut, self._cut = self._cut, b""
        whole = cut + data
        if cut and (_LATE.match(whole) if len(cut) > 1 or data[:2] == b"[<" or data[:5] == b"[200~"
                    else _LATE.fullmatch(whole)):
            data = whole                               # what comes next is typed, unless it fits what was torn
        elif cut[1:2] in (b"]", b"P", b"_") and _LATE_ANSWER.match(data):
            self._answer = True
        self._buffer += data
        return list(self._events())

    def flush(self) -> list[Event]:
        if not self.waiting:
            return []
        left, self._buffer = self._buffer, b""
        if self._answer:
            self._answer, self._cut = False, b"\x1b]"
            return []
        self._cut = left if left[:1] == b"\x1b" else b""
        if left == b"\x1b":
            return [Key("esc")]
        if left == b"\x1b\x1b":
            return [Key("esc"), Key("esc")]
        if left[:1] == b"\x1b":
            return [Key("alt+" + chr(left[1]))] if len(left) == 2 else []
        return [Text(_clean(left.decode("utf-8", "replace")))]       # a letter that was cut in half

    def _end_paste(self) -> list[Event]:
        raw, self._paste = bytes(self._paste or b""), None
        text = raw.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        return [Paste(_clean(_SEQUENCES.sub("", text)))]

    def _events(self) -> Iterator[Event]:
        while self._buffer:
            if self._paste is not None:
                self._paste += self._buffer
                self._buffer = b""
                end = self._paste.find(_PASTE_END, max(0, self._scanned))
                if end < 0:
                    self._scanned = len(self._paste) - len(_PASTE_END)
                    return
                self._buffer = bytes(self._paste[end + len(_PASTE_END):])
                del self._paste[end:]
                yield from self._end_paste()
                continue
            if self._answer:
                rest = self._buffer[re.match(rb"[^\x00-\x1f\x7f]*", self._buffer).end():]     # type: ignore[union-attr]
                self._buffer = rest
                if rest in (b"", b"\x1b"):
                    return
                self._answer = False                   # any other control key ends it too, and keeps its meaning
                self._buffer = rest[1:] if rest[:1] == b"\x07" else rest[2:] if rest[:2] == b"\x1b\\" else rest
                continue
            first = self._buffer[0]
            if first == 0x1B:
                step = self._escape()
                if step is None:
                    return
                yield from step
            elif first in _CONTROLS or first < 0x20:
                self._buffer = self._buffer[1:]
                yield Key(_CONTROLS.get(first) or f"ctrl+{chr(first + 0x60)}")
            else:
                run = re.match(rb"[^\x00-\x1f\x7f]+", self._buffer).group()      # type: ignore[union-attr]
                whole = len(run) - _unfinished(run)
                if not whole:
                    if len(run) == len(self._buffer):
                        return                         # the rest of the letter is still to come
                    whole = len(run)
                self._buffer = self._buffer[whole:]
                text = _clean(run[:whole].decode("utf-8", "replace"))
                if text:
                    yield Text(text)

    def _take(self, count: int) -> bytes:
        taken, self._buffer = self._buffer[:count], self._buffer[count:]
        return taken

    def _escape(self) -> list[Event] | None:
        """The events of the sequence at the start of the buffer; None when it is not whole yet."""
        buffer = self._buffer
        if len(buffer) == 1:
            return None
        second = buffer[1:2]
        if second == b"\x1b":
            if len(buffer) == 2:
                return None
            if buffer[2:3] not in (b"[", b"O"):
                self._take(2)
                return [Key("esc"), Key("esc")]
            rest = Decoder()                           # Alt and an arrow, as some terminals say it
            rest._buffer = buffer[1:]
            found = rest._escape()
            if found is None:
                return None
            self._buffer = rest._buffer
            return [Key("alt+" + e.name) if isinstance(e, Key) and "alt+" not in e.name else e for e in found]
        if second == b"[":
            return self._csi()
        if second == b"O":
            match = re.match(rb"\x1bO([0-9]*)([A-Za-z])", buffer)
            if match is None:
                if len(buffer) < 4 and re.fullmatch(rb"\x1bO[0-9]*", buffer):
                    return None
                self._take(2)
                return []
            self._take(match.end())
            name = _FINALS.get(match[2].decode())
            return [Key(key_name(name, max(int(match[1] or 1) - 1, 0) & 15))] if name else (
                [Key("enter")] if match[2] == b"M" else [])
        if begun := _ANSWER.match(buffer):             # an answer about colours or the like, that nobody here asked for
            self._take(begun.end())
            self._answer = True
            return []
        if re.fullmatch(rb"\x1b(?:\][0-9]*|P[0-9;]*|_)", buffer):
            return self._drop_if_long()
        code = buffer[1]
        if code in (0x0D, 0x0A, 0x7F, 0x08, 0x09):
            self._take(2)
            return [Key("alt+" + _CONTROLS[code])]
        if code < 0x20:
            self._take(1)
            return [Key("esc")]                        # and the control key keeps its meaning
        size = 1 if code < 0x80 else 2 if code < 0xE0 else 3 if code < 0xF0 else 4
        if len(buffer) < 1 + size:
            return None
        return [Key("alt+" + self._take(1 + size)[1:].decode("utf-8", "replace"))]

    def _drop_if_long(self) -> list[Event] | None:
        if len(self._buffer) <= SEQUENCE_LIMIT:
            return None
        self._buffer = b""
        return []

    def _csi(self) -> list[Event] | None:
        buffer = self._buffer
        if buffer[2:3] == b"M":                        # the oldest mouse report: three bytes follow
            if len(buffer) < 6:
                return None
            raw = self._take(6)
            return self._mouse(raw[3] - 32, raw[4] - 33, raw[5] - 33, released=(raw[3] - 32) & 3 == 3)
        if buffer[2:3] == b"[":                        # F1 to F5 of the Linux console
            if len(buffer) < 4:
                return None
            self._take(4)
            return []
        match = re.match(rb"\x1b\[([0-?]*)[ -/]*([@-~])", buffer)
        if match is None:
            begun = re.match(rb"\x1b\[[0-?]*[ -/]*", buffer)
            length = begun.end() if begun else 2
            if length == len(buffer):
                return self._drop_if_long()
            self._take(length)                         # cut off in the middle; what follows is its own
            return []
        self._take(match.end())
        parameters, final = match[1].decode(), match[2].decode()
        if parameters == "200" and final == "~":
            self._paste, self._scanned = bytearray(), 0
            return []
        if parameters.startswith("<"):
            numbers = _numbers(parameters[1:])
            if final in "mM" and len(numbers) == 3:
                return self._mouse(numbers[0], numbers[1] - 1, numbers[2] - 1, released=final == "m")
            return []
        if parameters[:1] in ("?", ">", "="):
            return []
        numbers = _numbers(parameters)
        if final == "M":
            return (self._mouse(numbers[0] - 32, numbers[1] - 1, numbers[2] - 1, released=(numbers[0] - 32) & 3 == 3)
                    if len(numbers) == 3 else [])
        if final == "R":
            return [Cursor(numbers[0] - 1, numbers[1] - 1)] if len(numbers) == 2 else []
        if final == "u":
            return self._coded(parameters)
        if final == "Z":
            return [Key("shift+tab")]
        if final == "~":
            if len(numbers) == 3 and numbers[0] == 27:
                return self._coded(f"{numbers[2]};{numbers[1]}")
            name = _TILDES.get(numbers[0] if numbers else 0)
        else:
            name = _FINALS.get(final)
        if name is None:
            return []
        held = numbers[1] - 1 if len(numbers) > 1 else 0
        return [Key(key_name(name, held & 15 if held > 0 else 0))]

    @staticmethod
    def _coded(parameters: str) -> list[Event]:
        """A key sent as its number and what was held down (kitty's and xterm's ways)."""
        fields = parameters.split(";")
        held = _numbers(fields[1].replace(":", ";")) if len(fields) > 1 else []
        if len(held) > 1 and held[1] == 3:
            return []                                  # it was let go
        code, *shifted = _numbers(fields[0].replace(":", ";")) or [0]
        modifiers = max((held[0] if held else 1) - 1, 0) & 15
        if code in _NAMED:
            return [Key(key_name(_NAMED[code], modifiers))]
        if not 32 <= code < 57344:
            return []
        letter = chr(code)
        if modifiers & ~1:
            return [Key(key_name(letter.lower(), modifiers & ~1))]
        if modifiers & 1:
            letter = chr(shifted[0]) if shifted and shifted[0] else letter.upper()
        return [Text(_clean(letter))]

    @staticmethod
    def _mouse(button: int, col: int, row: int, *, released: bool) -> list[Event]:
        if row < 0 or col < 0 or button < 0:
            return []
        modified, moved, button = bool(button & 28), bool(button & 32), button & ~(28 | 32)
        if button in (64, 65):
            return [Mouse("wheel-up" if button == 64 else "wheel-down", row, col, modified)]
        if released:
            return [Mouse("release", row, col, modified)]
        return [Mouse("drag" if moved else "press", row, col, modified)] if button == 0 else []


#: A key or a mouse report, whole: what the two halves of a torn one must make.
_LATE = re.compile(rb"\x1b\[(?:<\d+;\d+;\d+[Mm]|M[ -\xff]{3}|[0-9;:]+M|[0-9;:]*[A-DFHPQRSZu~])")
_ANSWER = re.compile(rb"\x1b(?:\][0-9]+(?=[;\x07\x1b])|P[0-9;]*[+$!>|]|_G)")
_LATE_ANSWER = re.compile(rb"[^\x00-\x1f\x7f]+\x07|[^\x00-\x1f\x7f]*\x1b\\")
_SEQUENCES = re.compile(r"\x1b[\]P_^X][^\x07\x1b\n]{0,4096}(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _clean(text: str) -> str:
    """*text* without control characters."""
    return _CONTROL.sub("", text)


def _numbers(text: str) -> list[int]:
    return [int(part) if part.isdigit() and len(part) < 8 else 0 for part in text.split(";")] if text else []


def _unfinished(run: bytes) -> int:
    """How many bytes at the end of *run* are the start of one letter."""
    for back in range(1, min(3, len(run)) + 1):
        byte = run[-back]
        if byte >= 0xC0:
            size = 2 if byte < 0xE0 else 3 if byte < 0xF0 else 4
            return back if back < size else 0
        if byte < 0x80:
            return 0
    return 0


# ── the draft ────────────────────────────────────────────────────────────────

def _joins(text: str, at: int) -> bool:
    """Whether the character at *at* is drawn with the one before it."""
    return 0 < at < len(text) and (_width(text[at]) == 0 and text[at] != "\n" or text[at - 1] == "\u200d")


class Draft:
    """The text that is being written. Every change goes through :meth:`change`: it can be undone, and
    no control character gets in, whoever wrote it (a paste, the editor, the hub's speech engine)."""

    def __init__(self) -> None:
        self.text, self.at = "", 0
        self.anchor: int | None = None                 # the other end of the selection
        self.cut: collections.deque[str] = collections.deque(maxlen=KILL_LIMIT)
        self._undo: collections.deque[tuple[str, int]] = collections.deque(maxlen=UNDO_LIMIT)
        self._last = ""                                # what the change before this one was
        self._yanked: tuple[int, int] | None = None

    # moving ------------------------------------------------------------------
    def move(self, at: int, *, select: bool = False) -> None:
        self.anchor = (self.at if self.anchor is None else self.anchor) if select else None
        self.at = max(0, min(at, len(self.text)))
        self._last = ""

    def left(self) -> int:
        at = max(self.at - 1, 0)
        while _joins(self.text, at):
            at -= 1
        return at

    def right(self) -> int:
        at = min(self.at + 1, len(self.text))
        while _joins(self.text, at):
            at += 1
        return at

    def line_start(self) -> int:
        return self.text.rfind("\n", 0, self.at) + 1

    def line_end(self) -> int:
        end = self.text.find("\n", self.at)
        return len(self.text) if end < 0 else end

    def word_left(self, blank: bool = False) -> int:
        part = (lambda c: not c.isspace()) if blank else str.isalnum
        at = self.at
        while at and not part(self.text[at - 1]):
            at -= 1
        while at and part(self.text[at - 1]):
            at -= 1
        return at

    def word_right(self) -> int:
        at, end = self.at, len(self.text)
        while at < end and not self.text[at].isalnum():
            at += 1
        while at < end and self.text[at].isalnum():
            at += 1
        return at

    @property
    def selection(self) -> tuple[int, int] | None:
        if self.anchor is None or self.anchor == self.at:
            return None
        return min(self.anchor, self.at), max(self.anchor, self.at)

    # changing ----------------------------------------------------------------
    def change(self, start: int, end: int, new: str, kind: str = "") -> None:
        if kind != "type" or self._last != "type":
            self._undo.append((self.text, self.at))
        new = _clean(new)
        self.text = self.text[:start] + new + self.text[end:]
        self.at, self.anchor, self._last = start + len(new), None, kind

    def insert(self, text: str, kind: str = "type") -> None:
        start, end = self.selection or (self.at, self.at)
        if start != end:
            self.cut.append(self.text[start:end])
        self.change(start, end, text, kind if start == end else "")

    def kill(self, start: int, end: int, *, before: bool = False) -> None:
        """Cut text[start:end]; cuts in a row are one piece, as in readline."""
        if start == end:
            return
        piece = self.text[start:end]
        if self._last == "kill" and self.cut:
            piece = piece + self.cut.pop() if before else self.cut.pop() + piece
        self.cut.append(piece)
        self.change(start, end, "", "kill")

    def rub_out(self, start: int, end: int) -> None:
        """Backspace and Delete: a selection is cut, a letter is only gone (undo has it)."""
        if self.selection:
            self.kill(*self.selection)
        elif start != end:
            self.change(start, end, "")

    def yank(self, *, older: bool = False) -> None:
        if not self.cut:
            return
        if older:
            if self._last != "yank" or self._yanked is None:
                return
            self.cut.rotate(1)
            start, end = self._yanked
        else:
            start, end = self.selection or (self.at, self.at)
        self.change(start, end, self.cut[-1], "yank")
        self._yanked = start, self.at

    def undo(self) -> None:
        if self._undo:
            (self.text, self.at), self.anchor, self._last = self._undo.pop(), None, ""

    def replace(self, text: str) -> None:
        self.change(0, len(self.text), text)

    def clear(self) -> None:
        self.text, self.at, self.anchor, self._last = "", 0, None, ""
        self._undo.clear()


# ── drawing ──────────────────────────────────────────────────────────────────

@functools.lru_cache(maxsize=4096)
def _width(char: str) -> int:
    if char == "\t":
        return 4
    if unicodedata.combining(char) or unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


_ANSI_SGR_RE = re.compile(r"\x1b\[[0-9;]*m")


def width(text: str) -> int:
    if "\x1b[" in text:
        text = _ANSI_SGR_RE.sub("", text)
    return len(text) if text.isascii() and "\t" not in text else sum(map(_width, text))


def shown(text: str) -> str:
    """*text* as it may be written to a terminal: marks that turn or hide text are left out."""
    if text.isascii():
        return text.replace("\t", "    ")
    return "".join("    " if c == "\t" else "" if unicodedata.category(c) == "Cf" else c for c in text)


def fitted(text: str, columns: int) -> str:
    text = shown(_clean(text.replace("\n", "⏎")))
    if width(text) <= columns:
        return text
    kept = ""
    for char in text:
        if width(kept) + _width(char) > columns - 1:
            break
        kept += char
    return kept + "…"


@functools.lru_cache(maxsize=512)
def _breaks(line: str, first: int, columns: int) -> tuple[int, ...]:
    """Where each screen row of *line* begins; its first row starts at column *first*."""
    if line.isascii() and "\t" not in line:
        room = max(columns - first, 0)
        return (0, *range(room, len(line), columns)) if len(line) > room else (0,)
    starts, used = [0], first
    for at, char in enumerate(line):
        wide = _width(char)
        if used + wide > columns:
            starts.append(at)
            used = 0
        used += wide
    return tuple(starts)


class Row(NamedTuple):
    start: int                          # which part of the draft it shows
    end: int
    first: int                          # the column its text begins at


def rows(text: str, first: int, columns: int) -> list[Row]:
    """The screen rows of a draft whose prompt takes *first* columns."""
    found, at = [], 0
    for number, line in enumerate(text.split("\n")):
        begin = first if number == 0 else 0
        starts = _breaks(line, begin, columns)
        for index, start in enumerate(starts):
            end = starts[index + 1] if index + 1 < len(starts) else len(line)
            found.append(Row(at + start, at + end, begin if index == 0 else 0))
        at += len(line) + 1
    return found


def row_of(layout: list[Row], at: int) -> int:
    for number in range(len(layout) - 1, -1, -1):
        if layout[number].start <= at:
            return number
    return 0


@dataclass
class Menu:
    """A list under the draft. ``word`` is set for completions: the part of the draft they stand in."""

    items: list[str]
    chosen: int = 0
    title: str = ""
    word: tuple[int, int] | None = None
    before: tuple[str, int] = ("", 0)                  # the draft as it was, for Esc
    pick: Callable[[int], None] | None = None

    def window(self) -> range:
        top = max(0, min(self.chosen - MENU_ROWS // 2, len(self.items) - MENU_ROWS))
        return range(top, min(top + MENU_ROWS, len(self.items)))


# ── the editor ───────────────────────────────────────────────────────────────

class LineEditor:
    """One prompt after another. The main thread calls :meth:`read`; any thread may write above the
    draft (:meth:`above`) or put text into it (:meth:`later`)."""

    def __init__(self, terminal: Any, lock: Any, *,
                 complete: Callable[[str, str, int], list[str]] = lambda word, line, begin: [],
                 actions: dict[str, Callable[[], None]] | None = None,
                 queued: Callable[[int, str], str | None | bool] = lambda step, text: None,
                 status: Callable[[], str] = lambda: "",
                 keep: Callable[[str], bool] = lambda text: True,
                 cancel: Callable[[], bool] = lambda: False,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.terminal, self._lock, self._clock = terminal, lock, clock
        self._complete, self._actions, self._queued, self._status = complete, actions or {}, queued, status
        #: Whether a discarded draft may be found with Up; what Ctrl+C ends before it touches the draft.
        self._keep, self._cancel = keep, cancel
        self.draft = Draft()
        self.history: list[str] = []
        self.mouse = False
        self.reading = False
        #: What Ctrl+C took away, for the chat's three meanings of it.
        self.dropped = ""
        self.copied = ""                               # what Alt+W took, for the chat's clipboard
        self._decoder = Decoder()
        self._events: collections.deque[Event] = collections.deque()
        self._later: collections.deque[str] = collections.deque()
        self._waiting: list[str] = []                  # drafts put aside for another text
        self._prompt: str | Callable[[], str] = ""
        self._menu: Menu | None = None
        self._search: dict[str, Any] | None = None
        self._prefix = False
        self._note = ""
        self._escaped = False
        self._at = 0                                   # the history entry shown; len(history) is the draft
        self._edited: dict[int, str] = {}
        self._in_queue = False                         # the text is a message that waits, not the draft
        self._put_waiting = False                      # and so is the one put in for the next prompt
        self._drawn: list[int] = []                    # the width of each row on the screen
        self._row = 0                                  # the row of it the cursor is in
        self._top = 0                                  # the first row of the draft that is shown
        self._last: tuple[Any, ...] | None = None
        self._clicks: list[Mouse] = []
        self._asked_row: int | None = None
        self._origin: int | None = None
        self._wheel = -1.0
        self._goal: int | None = None                  # the column Up and Down keep to

    # what the chat asks for ----------------------------------------------------
    def prefill(self, text: str, *, waiting: bool = False) -> None:
        """*text* becomes the draft of the next prompt; a draft that is there comes back after it.
        *waiting* says that it is a message of the queue, which is never left behind as a draft."""
        with self._lock:
            if self.draft.text:
                self._waiting.append(self.draft.text)
            self.draft.clear()
            self.draft.insert(text, "put")
            self._put_waiting = waiting

    def later(self, text: str) -> None:
        """Put *text* at the cursor, from another thread."""
        self._later.append(text)
        self.terminal.wake()

    def note_sent(self, text: str) -> None:
        if not self.history or self.history[-1] != text:
            self.history.append(text)

    def offer(self, title: str, items: list[str], pick: Callable[[int], None], chosen: int = 0) -> None:
        """Show a menu under the draft; *pick* runs beside the draft with the number chosen."""
        self._menu = Menu(items, chosen, title, pick=pick)

    @contextlib.contextmanager
    def above(self) -> Iterator[None]:
        """What is written in this block stands above the prompt, which is drawn again after it."""
        with self._lock:
            if not self.reading:
                yield
                return
            self._erase()
            try:
                yield
            finally:
                self.draw()

    def rest(self) -> None:
        """Give the terminal its settings back, from any thread (the program ends)."""
        self.terminal.write(PASTE_OFF + MOUSE_OFF)
        self.terminal.leave()

    def refresh(self) -> None:
        """The prompt or the line under the draft may have changed."""
        with self._lock:
            if self.reading:
                self.draw()

    # reading -------------------------------------------------------------------
    def read(self, prompt: str | Callable[[], str]) -> str:
        """The next message. ``EOFError`` at its end, ``KeyboardInterrupt`` for Ctrl+C."""
        self._prompt, self.dropped = prompt, ""
        self._menu, self._search, self._prefix, self._note, self._escaped = None, None, False, "", False
        self._at, self._edited = len(self.history), {}
        self._in_queue, self._put_waiting = self._put_waiting, False
        if self._in_queue:                             # what comes back when the message is left
            self._edited[self._at] = self._waiting.pop() if self._waiting else ""
        if not self.draft.text and self._waiting:
            self.draft.insert(self._waiting.pop(), "put")
        try:
            self._open()
            while True:
                while self._events:
                    line = self._step(self._events.popleft())
                    if line is not None:
                        return line
                with self._lock:
                    while self._later:
                        self._insert(self._later.popleft())
                    self.draw()
                data = self._more()
                if data == b"":
                    raise EOFError
                self._events.extend(self._decoder.feed(data) if data else self._decoder.flush())
        except EOFError:
            with self._lock:
                self._leave_on_screen()
            raise
        except KeyboardInterrupt:
            with self._lock:
                self.dropped = self.draft.text
                aside = self._edited.pop(len(self.history), "")
                if aside and self._in_queue:
                    self._waiting.append(aside)        # Ctrl+C left the waiting message, not the draft
                self.draft.cut.extend(text for text in (aside if not self._in_queue else "", self.dropped) if text)
                self.draft.clear()
                self._erase()
            raise
        finally:
            self._close()

    def _more(self) -> bytes | None:
        """What is typed next. None when only something else changed, or when a sequence that has
        begun got nothing more for a moment."""
        if not self._decoder.waiting:
            return self.terminal.read(None)
        until = self._clock() + ESC_WAIT
        while (left := until - self._clock()) > 0:
            data = self.terminal.read(left)
            if data is not None:
                return data
        return None

    def _open(self) -> None:
        with self._lock:
            self.terminal.enter(self.mouse)
            self.terminal.write(PASTE_ON + (MOUSE_ON if self.mouse else ""))
            self._drawn, self._row, self._last, self.reading = [], 0, None, True

    def _close(self) -> None:
        with self._lock:
            self.reading = False
            self.terminal.write((MOUSE_OFF if self.mouse else "") + PASTE_OFF)
            self.terminal.leave()

    def _beside(self, action: Callable[[], None]) -> None:
        """Run an action of the chat with the terminal as it was, then go on with the same draft."""
        with self._lock:
            self._erase()
        self._close()
        try:
            action()
        except KeyboardInterrupt:
            self._note = "(stopped; your draft is as it was)"
        finally:
            self._open()

    def _step(self, event: Event) -> str | None:
        """Do what *event* says; the message when it was sent."""
        after: Callable[[], None] | None = None
        with self._lock:
            if not ((isinstance(event, Key) and event.name in ("up", "down", "ctrl+p", "ctrl+n"))
                    or (isinstance(event, Mouse) and event.kind.startswith("wheel"))):
                self._goal = None
            if isinstance(event, Key):
                after = self._key(event.name)
            elif isinstance(event, Text):
                self._typed(event.text)
            elif isinstance(event, Paste):
                if event.text:
                    self._insert(event.text)
                else:                                  # some terminals say so of a picture
                    after = self._actions.get("picture")
            elif isinstance(event, Cursor):
                after = self._located(event)
            else:
                after = self._moused(event)
            if after == self._enter:
                return self._enter()
        if after is not None:
            after()
        return None

    def _act(self, name: str) -> Callable[[], None] | None:
        action = self._actions.get(name)
        return None if action is None else functools.partial(self._beside, action)

    # typing --------------------------------------------------------------------
    def _typed(self, text: str) -> None:
        self._prefix = self._escaped = False
        if self._search is not None:
            self._search["query"] += text
            self._find(self._search)
            return
        self._insert(text, "type")

    def _insert(self, text: str, kind: str = "put") -> None:
        self._menu, self._note = None, ""
        if self._search is not None:
            self._found(self._search)
        self.draft.insert(text, kind)

    def _enter(self) -> str | None:
        """Send the draft, or go on in a new line after a backslash at its end."""
        draft = self.draft
        text = draft.text
        if draft.at == len(text) and text.endswith("\\") and not text.endswith("\\\\"):
            draft.change(len(text) - 1, len(text), "\n")
            return None
        self._menu, self._note = None, ""
        aside = self._edited.pop(len(self.history), "")
        if aside:                                      # another text was sent in its place
            self._waiting.append(aside)
        self._leave_on_screen()
        draft.clear()
        return text

    # keys ----------------------------------------------------------------------
    def _key(self, name: str) -> Callable[[], None] | None:
        twice, self._escaped = self._escaped, False
        prefix, self._prefix = self._prefix, False
        self._note = ""
        if self._search is not None:
            done = self._search_key(self._search, name)
            if done:
                return None
        elif self._menu is not None:
            done, after = self._menu_key(self._menu, name)
            if done:
                return after
        if prefix:
            return self._prefixed(name)
        if name == "esc":
            if self.draft.selection:
                self.draft.anchor = None
            elif twice:
                self._discard()
            else:
                self._escaped = True
            return None
        draft = self.draft
        plain = _KEYS.get(name)
        if plain is not None:
            plain(draft)
        elif name == "enter":
            return self._enter                         # type: ignore[return-value]
        elif name in ("alt+enter", "shift+enter", "ctrl+enter", "alt+shift+enter"):
            draft.insert("\n", "")
        elif name == "ctrl+c":
            if not self._cancel():
                raise KeyboardInterrupt
        elif name == "ctrl+d" or (name == "ctrl+z" and os.name == "nt"):
            if not draft.text:
                raise EOFError
            draft.rub_out(draft.at, draft.right())
        elif name == "ctrl+z":
            return self._suspend
        elif name in ("up", "ctrl+p"):
            self._vertical(-1)
        elif name in ("down", "ctrl+n"):
            self._vertical(1)
        elif name == "tab":
            return self._tab
        elif name == "ctrl+x":
            if draft.selection:
                draft.kill(*draft.selection)
            else:
                self._prefix = True
        elif name == "ctrl+r":
            self._search = {"query": "", "at": len(self.history), "before": (draft.text, draft.at)}
        elif name == "ctrl+l":
            self.terminal.write("\x1b[H\x1b[2J")
            self._drawn, self._row, self._last = [], 0, None
        elif name == "alt+w" and draft.selection:
            start, end = draft.selection
            draft.cut.append(draft.text[start:end])
            self.copied = draft.text[start:end]
            return self._act("copy")
        elif name in ("ctrl+g", "cmd+g"):
            return self._act("editor")
        elif name == "ctrl+o":
            return self._act("model")
        elif name in ("ctrl+v", "cmd+v"):
            return self._act("picture")
        elif name == "cmd+k":
            return self._act("send one")
        return None

    def _prefixed(self, name: str) -> Callable[[], None] | None:
        action = {"ctrl+e": "editor", "ctrl+s": "sessions", "ctrl+d": "drop", "ctrl+n": "send one",
                  "ctrl+a": "answer", "ctrl+b": "talk"}.get(name)
        if action is not None:
            return self._act(action)
        if name == "ctrl+u":
            self.draft.undo()
        elif name == "ctrl+c":
            raise KeyboardInterrupt
        return None

    def _discard(self) -> None:
        """Esc Esc: the draft goes, and is there again with Ctrl+Y or Up."""
        text = self.draft.text
        if text:
            self.draft.kill(0, len(text))
            if self._keep(text):
                aside = self._edited.pop(len(self.history), "")      # the draft that this text stood in for
                self.note_sent(text)
                self._at = len(self.history)
                if self._in_queue:
                    self._edited[self._at] = aside
                elif aside:
                    self._waiting.append(aside)
            self._note = "(discarded; Ctrl+Y or Up brings it back)"

    def _vertical(self, step: int, *, queue: bool = True) -> None:
        """A row up or down in the draft; past its edge, what waits and then the history."""
        layout = self._layout()
        at = row_of(layout, self.draft.at)
        if 0 <= at + step < len(layout):
            here = layout[at]
            if self._goal is None:
                self._goal = here.first + width(self.draft.text[here.start:self.draft.at])
            self.draft.move(self._index(layout[at + step], self._goal))
            return
        self._through(step, queue=queue)

    def _through(self, step: int, *, queue: bool = True) -> None:
        end, draft = len(self.history), self.draft
        if queue and (self._at == end or (step > 0 and self._at == end - 1)):
            entering = self._at < end                  # from the newest message sent to what waits
            found = self._queued(0 if entering else step, draft.text)
            if found is False:                         # its words were changed: Enter or Ctrl+C first
                return
            if isinstance(found, str):
                self._edited.setdefault(end, draft.text)
                if entering:
                    self._edited[self._at] = draft.text
                self._at, self._in_queue = end, True
                draft.replace(found)
                return
            if self._in_queue:                         # past the first or the last that waits
                self._in_queue = False
                if step > 0 or not end:
                    draft.replace(self._edited.pop(end, ""))
                    return
        goal = self._at + step
        if not 0 <= goal <= end:
            return
        if self._at == end:
            self._edited.setdefault(end, draft.text)
        else:
            self._edited[self._at] = draft.text
        self._at = goal
        draft.replace(self._edited.pop(end, "") if goal == end else self._edited.get(goal, self.history[goal]))

    def leave_waiting(self) -> None:
        """The waiting message in the draft is gone; the draft it stood in for is there again."""
        with self._lock:
            self.draft.replace(self._edited.pop(len(self.history), "") if self._in_queue else "")
            self._in_queue = False

    def _suspend(self) -> None:
        """Ctrl+Z: stop like any program of a shell; ``fg`` brings the draft back."""
        with self._lock:
            self._leave_on_screen()
        self._close()
        with contextlib.suppress(OSError):
            os.killpg(os.getpgrp(), signal.SIGTSTP)
        self._open()

    # completion ----------------------------------------------------------------
    _DELIMITERS = " \t\n\"'"

    def _tab(self) -> None:
        draft = self.draft
        begin = draft.at
        while begin and draft.text[begin - 1] not in self._DELIMITERS:
            begin -= 1
        word = draft.text[begin:draft.at]
        try:
            found = list(dict.fromkeys(self._complete(word, draft.text, begin)))
        except Exception:  # noqa: BLE001 - no completion is a reason to lose the draft
            found = []
        with self._lock:
            if not found:
                return
            before = (draft.text, draft.at)
            draft.change(begin, draft.at, found[0])
            if len(found) > 1:
                self._menu = Menu(found, word=(begin, draft.at), before=before)

    def _menu_key(self, menu: Menu, name: str) -> tuple[bool, Callable[[], None] | None]:
        step = {"up": -1, "ctrl+p": -1, "shift+tab": -1, "down": 1, "ctrl+n": 1, "tab": 1,
                "pageup": -MENU_ROWS, "pagedown": MENU_ROWS}.get(name)
        if step is not None:
            self._choose(menu, step)
            return True, None
        if name in ("esc", "ctrl+c", "ctrl+g"):
            self._menu = None
            if menu.word is not None:
                self.draft.undo()                      # the word as it was typed
                self.draft.text, self.draft.at = menu.before
            return True, None
        if name == "enter":
            return True, self._picked()
        self._menu = None
        return False, None

    def _choose(self, menu: Menu, step: int) -> None:
        size = len(menu.items)
        menu.chosen = (menu.chosen + step) % size if abs(step) == 1 else max(0, min(menu.chosen + step, size - 1))
        self._use_choice()

    def _use_choice(self) -> None:
        menu, draft = self._menu, self.draft
        if menu is not None and menu.word is not None:
            begin, end = menu.word
            item = menu.items[menu.chosen]
            draft.text = draft.text[:begin] + item + draft.text[end:]
            draft.at = begin + len(item)
            menu.word = begin, draft.at

    def _picked(self) -> Callable[[], None] | None:
        menu, self._menu = self._menu, None
        if menu is None or menu.pick is None:
            return None
        pick, chosen = menu.pick, menu.chosen
        return functools.partial(self._beside, lambda: pick(chosen))

    # searching the history -----------------------------------------------------
    def _search_key(self, search: dict[str, Any], name: str) -> bool:
        if name == "ctrl+r":
            self._find(search, older=True)
        elif name == "backspace":
            search["query"] = search["query"][:-1]
            search["at"] = len(self.history)
            self._find(search)
        elif name in ("esc", "ctrl+g", "ctrl+c"):
            self._search = None
            self.draft.text, self.draft.at = search["before"]
        else:
            self._found(search)
            return name == "enter"                     # it comes into the draft; the next Enter sends it
        return True

    def _found(self, search: dict[str, Any]) -> None:
        """End the search with what it found; the draft that was there is one Ctrl+Y away."""
        self._search, before = None, search["before"][0]
        if before and before != self.draft.text:
            self.draft.cut.append(before)

    def _find(self, search: dict[str, Any], *, older: bool = False) -> None:
        query = search["query"].lower()
        if not query:
            return
        start = min(search["at"] - (1 if older else 0), len(self.history) - 1)
        for at in range(start, -1, -1):
            if query in self.history[at].lower():
                search["at"] = at
                self.draft.replace(self.history[at])
                return

    # the mouse -----------------------------------------------------------------
    def _moused(self, event: Mouse) -> Callable[[], None] | None:
        if not self.mouse:
            return None                                # left on by another program: dropped, never typed
        if event.kind.startswith("wheel"):
            now = self._clock()
            fast = now - self._wheel < WHEEL_FAST and not event.modified
            self._wheel = now
            step = -1 if event.kind == "wheel-up" else 1
            if self._menu is not None:
                goal = self._menu.chosen + step * (3 if fast else 1)
                self._menu.chosen = max(0, min(goal, len(self._menu.items) - 1))
                self._use_choice()
            elif len(self._layout()) > 1:
                for _ in range(3 if fast else 1):
                    at = row_of(self._layout(), self.draft.at)
                    if 0 <= at + step < len(self._layout()):
                        self._vertical(step)
            else:
                self._through(step, queue=False)
            return None
        if event.kind == "press":
            self._clicks, self._origin, self._asked_row = [event], None, self._row
            self.draw()
            self._asked_row = self._row
            self.terminal.write(WHERE)
            return None
        if self._origin is not None:
            return self._clicked(event, self._origin)
        if self._clicks:
            self._clicks.append(event)
        return None

    def _located(self, cursor: Cursor) -> Callable[[], None] | None:
        """The terminal said where the cursor is, so where the draft stands on the screen."""
        if self._asked_row is None:
            return None
        self._origin, self._asked_row = cursor.row - self._asked_row, None
        clicks, self._clicks = self._clicks, []
        after = None
        for event in clicks:
            if self._origin is not None:               # else the button went down beside the draft
                after = self._clicked(event, self._origin) or after
        return after

    def _clicked(self, event: Mouse, origin: int) -> Callable[[], None] | None:
        layout, row = self._layout(), event.row - origin
        window = self._window(layout)
        menu = self._menu
        if menu is not None and event.kind == "press":
            line = row - len(window) - (1 if menu.title else 0)
            listed = menu.window()
            if 0 <= line < len(listed):
                menu.chosen = listed[line]
                self._use_choice()
                return self._picked()
            self._menu = None
        if event.kind == "press" and not 0 <= row < len(window):
            self._origin = None                        # beside the draft: nothing is moved
            return None
        at = self._index(layout[window[max(0, min(row, len(window) - 1))]], event.col)
        if event.kind == "press":
            self.draft.move(at)
        elif at != self.draft.at or self.draft.anchor is not None:
            self.draft.move(at, select=True)
        if event.kind == "release":
            self._origin = None
        return None

    def _index(self, row: Row, col: int) -> int:
        """The place in the draft that column *col* of *row* shows."""
        used, text = row.first, self.draft.text
        for at in range(row.start, row.end):
            wide = _width(text[at])
            if used + wide > col and not _joins(text, at):
                return at
            used += wide
        # A row that goes on below ends before its last letter, else the cursor would stand under it.
        goes_on = row.end < len(text) and text[row.end] != "\n"
        return max(row.start, row.end - 1) if goes_on else row.end

    # drawing -------------------------------------------------------------------
    def _columns(self) -> int:
        return max(self.terminal.size()[0] - 1, 4)

    def _head(self) -> str:
        if self._search is not None:
            return fitted(f"(find '{self._search['query']}')> ", self._columns() // 2)
        return self._prompt if isinstance(self._prompt, str) else self._prompt()

    def _layout(self) -> list[Row]:
        columns = self._columns()
        return rows(self.draft.text, min(width(self._head()), columns - 1), columns)

    def _below(self) -> list[str]:
        """The rows under the draft: a menu, or one line that says what a key does now."""
        columns = self._columns()
        if self._menu is not None:
            menu, lines = self._menu, []
            if menu.title:
                lines.append(fitted(menu.title, columns))
            for number in menu.window():
                item = fitted(f"{'›' if number == menu.chosen else ' '} {menu.items[number]}", columns)
                lines.append(f"\x1b[7m{item}\x1b[27m" if number == menu.chosen else item)
            return lines
        note = "Ctrl+X …" if self._prefix else self._note or self._status()
        return [fitted(note, columns)] if note else []

    def _window(self, layout: list[Row], below: int | None = None) -> range:
        """The rows of a long draft that fit on the screen, with the cursor's among them."""
        below = len(self._below()) if below is None else below
        room = max(self.terminal.size()[1] - below - 1, 1)
        at = row_of(layout, self.draft.at)
        self._top = max(min(self._top, at, len(layout) - 1), at - room + 1, 0)
        self._top = min(self._top, max(len(layout) - room, 0))
        return range(self._top, min(self._top + room, len(layout)))

    def _row_text(self, row: Row, first: bool) -> str:
        text = self.draft.text
        head = self._head() if first else ""
        chosen = self.draft.selection
        if chosen is None or chosen[1] <= row.start or chosen[0] >= row.end:
            return head + shown(text[row.start:row.end])
        start, end = max(chosen[0], row.start), min(chosen[1], row.end)
        return (head + shown(text[row.start:start]) + "\x1b[7m" + shown(text[start:end]) + "\x1b[27m"
                + shown(text[end:row.end]))

    def draw(self) -> None:
        """Bring the screen to what the draft is now (under the lock)."""
        draft, below = self.draft, self._below()
        size = self.terminal.size()
        state = (draft.text, draft.at, self._head(), tuple(below), draft.selection, size)
        if state == self._last:
            return
        layout = self._layout()
        window = self._window(layout, len(below))
        at = row_of(layout, draft.at)
        col = layout[at].first + width(draft.text[layout[at].start:draft.at])
        if self._appended(state, layout, window):
            new = draft.text[len(self._last[0]):]      # type: ignore[index]
            self.terminal.write(shown(new))
            self._drawn[-1] += width(new)
        else:
            lines = [self._row_text(layout[number], number == 0) for number in window]
            clear = (
                "\x1b[K"
                if len(lines) == 1 and not below and len(self._drawn) <= 1
                and (self._last is None or self._last[5][0] == size[0])
                else "\x1b[J"
            )
            self._drawn = [layout[number].first + width(draft.text[layout[number].start:layout[number].end])
                           for number in window] + [size[0] - 1] * len(below)
            up = len(lines) + len(below) - 1 - (at - window[0])
            self.terminal.write(self._to_top(size[0]) + clear + "\r\n".join([*lines, *below])
                                + (f"\x1b[{up}A" if up else "") + "\r" + (f"\x1b[{col}C" if col else ""))
            self._row = at - window[0]
        self._last = state

    def _appended(self, state: tuple[Any, ...], layout: list[Row], window: range) -> bool:
        """Whether only letters came at the end of the last row, so that writing them is enough."""
        last = self._last
        if last is None or not self._drawn or last[2:] != state[2:] or state[3] or state[4] is not None:
            return False
        old, new = last[0], state[0]
        return (state[1] == len(new) and last[1] == len(old) and new.startswith(old) and len(new) > len(old)
                and "\n" not in new[len(old):] and _width(new[len(old)]) > 0 and len(window) == len(self._drawn)
                and window[-1] == len(layout) - 1 and layout[-1].start <= len(old) and self._row == len(window) - 1)

    def _to_top(self, columns: int) -> str:
        """From the cursor to the first row that was drawn. A window made narrower has folded them."""
        up = self._row
        if self._last is not None and self._last[5][0] != columns:
            up += sum((wide - 1) // columns for wide in self._drawn[:self._row] if wide > columns)
            up += min(self._last_col(), self._drawn[self._row] if self._drawn else 0) // columns
        return (f"\x1b[{up}A" if up else "") + "\r"

    def _last_col(self) -> int:
        text, at = self._last[0], self._last[1]        # type: ignore[index]
        layout = rows(text, min(width(self._last[2]), self._last[5][0] - 2), max(self._last[5][0] - 1, 4))  # type: ignore[index]
        row = layout[row_of(layout, at)]
        return row.first + width(text[row.start:at])

    def _erase(self) -> None:
        if self._last is not None:
            cols = self.terminal.size()[0]
            clear = "\x1b[K" if len(self._drawn) <= 1 and self._last[5][0] == cols else "\x1b[J"
            self.terminal.write(self._to_top(cols) + clear)
        self._drawn, self._row, self._last = [], 0, None
        self._clicks, self._asked_row, self._origin = [], None, None

    def _leave_on_screen(self) -> None:
        """The draft as it stays above the next prompt: whole, without a menu or a note."""
        self._erase()
        self.draft.anchor = None
        self.terminal.write("\r\n".join(self._row_text(row, number == 0)
                                        for number, row in enumerate(self._layout())) + "\r\n")
        self._last = None


_KEYS: dict[str, Callable[[Draft], None]] = {
    "left": lambda d: d.move(d.left()), "ctrl+b": lambda d: d.move(d.left()),
    "right": lambda d: d.move(d.right()), "ctrl+f": lambda d: d.move(d.right()),
    "shift+left": lambda d: d.move(d.left(), select=True), "shift+right": lambda d: d.move(d.right(), select=True),
    "home": lambda d: d.move(d.line_start()), "ctrl+a": lambda d: d.move(d.line_start()),
    "end": lambda d: d.move(d.line_end()), "ctrl+e": lambda d: d.move(d.line_end()),
    "ctrl+home": lambda d: d.move(0), "alt+<": lambda d: d.move(0),
    "ctrl+end": lambda d: d.move(len(d.text)), "alt+>": lambda d: d.move(len(d.text)),
    "alt+b": lambda d: d.move(d.word_left()), "ctrl+left": lambda d: d.move(d.word_left()),
    "alt+left": lambda d: d.move(d.word_left()), "alt+right": lambda d: d.move(d.word_right()),
    "alt+f": lambda d: d.move(d.word_right()), "ctrl+right": lambda d: d.move(d.word_right()),
    "backspace": lambda d: d.rub_out(d.left(), d.at), "shift+backspace": lambda d: d.rub_out(d.left(), d.at),
    "delete": lambda d: d.rub_out(d.at, d.right()),
    "ctrl+w": lambda d: d.kill(*d.selection) if d.selection else d.kill(d.word_left(blank=True), d.at, before=True),
    "alt+backspace": lambda d: d.kill(d.word_left(), d.at, before=True),
    "alt+d": lambda d: d.kill(d.at, d.word_right()),
    "ctrl+u": lambda d: d.kill(d.line_start(), d.at, before=True),
    "ctrl+k": lambda d: d.kill(d.at, d.line_end() if d.at < d.line_end() else min(d.at + 1, len(d.text))),
    "ctrl+y": lambda d: d.yank(), "alt+y": lambda d: d.yank(older=True),
    "ctrl+_": lambda d: d.undo(),
    "ctrl+t": lambda d: _swap(d),
    "alt+u": lambda d: _recase(d, str.upper), "alt+l": lambda d: _recase(d, str.lower),
    "alt+c": lambda d: _recase(d, str.capitalize),
}


def _swap(draft: Draft) -> None:
    at = min(draft.at, len(draft.text) - 1)
    if at > 0:
        draft.change(at - 1, at + 1, draft.text[at] + draft.text[at - 1])


def _recase(draft: Draft, change: Callable[[str], str]) -> None:
    end = draft.word_right()
    piece = draft.text[draft.at:end]
    letters = piece.lstrip("".join({c for c in piece if not c.isalnum()}))
    draft.change(draft.at, end, piece[:len(piece) - len(letters)] + change(letters))


# ── terminals ────────────────────────────────────────────────────────────────

class PosixTerminal:
    """The terminal of Linux and macOS, key by key while a prompt is open."""

    def __init__(self, inp: Any, out: Any) -> None:
        import termios

        self._termios, self._out = termios, out
        self._fd = inp.fileno()
        self._before: Any = None
        self._handlers: dict[int, Any] = {}
        termios.tcgetattr(self._fd)                    # raises where there is no terminal
        self._woken, self._wake = os.pipe()
        for fd in (self._woken, self._wake):
            os.set_blocking(fd, False)

    def enter(self, mouse: bool = False) -> None:
        t = self._termios
        with contextlib.suppress(OSError, t.error):
            if self._before is None:
                self._before = t.tcgetattr(self._fd)
            self._raw()
        if threading.current_thread() is threading.main_thread() and not self._handlers:
            for number, handler in ((signal.SIGWINCH, self._resized), (signal.SIGCONT, self._continued)):
                self._handlers[number] = signal.signal(number, handler)

    def _raw(self) -> None:
        t = self._termios
        mode = [*self._before[:6], list(self._before[6])]
        mode[0] &= ~(t.ICRNL | t.INLCR | t.IGNCR | t.IXON)
        mode[3] &= ~(t.ICANON | t.ECHO | t.ISIG | t.IEXTEN)
        mode[6][t.VMIN], mode[6][t.VTIME] = 1, 0
        t.tcsetattr(self._fd, t.TCSANOW, mode)         # what was typed already stays

    def leave(self) -> None:
        if self._before is not None:
            with contextlib.suppress(OSError, self._termios.error):
                self._termios.tcsetattr(self._fd, self._termios.TCSADRAIN, self._before)
            self._before = None                        # only now: a signal in between leaves it to the next call
        if threading.current_thread() is threading.main_thread():
            handlers, self._handlers = self._handlers, {}
            for number, handler in handlers.items():
                signal.signal(number, handler)

    def _resized(self, signum: int, frame: Any) -> None:
        self.wake()

    def _continued(self, signum: int, frame: Any) -> None:
        if self._before is not None:                   # stopped from outside: the shell had its own settings
            with contextlib.suppress(OSError, self._termios.error):
                self._raw()
        self.wake()

    def read(self, timeout: float | None) -> bytes | None:
        """What was typed; None when woken or after *timeout*, ``b""`` when the terminal is gone."""
        import select

        try:
            ready, _, _ = select.select([self._fd, self._woken], [], [], timeout)
            if self._woken in ready:
                with contextlib.suppress(OSError):
                    os.read(self._woken, 4096)
            return os.read(self._fd, 65536) if self._fd in ready else None
        except OSError:
            return b""

    def wake(self) -> None:
        with contextlib.suppress(OSError):
            os.write(self._wake, b"!")

    def write(self, text: str) -> None:
        with contextlib.suppress(OSError, ValueError):
            self._out.write(text)
            self._out.flush()

    def size(self) -> tuple[int, int]:
        try:
            size = os.get_terminal_size(self._fd)
        except OSError:
            return 80, 24
        return (size.columns or 80), (size.lines or 24)


class WindowsTerminal:
    """The console of Windows 10 1809 and later, which speaks the same sequences when asked to."""

    def __init__(self, inp: Any, out: Any) -> None:
        import ctypes
        from ctypes import wintypes

        class KeyEvent(ctypes.Structure):
            _fields_ = [("down", wintypes.BOOL), ("repeat", wintypes.WORD), ("code", wintypes.WORD),
                        ("scan", wintypes.WORD), ("char", wintypes.WCHAR), ("held", wintypes.DWORD)]

        class Event(ctypes.Union):
            _fields_ = [("key", KeyEvent), ("room", ctypes.c_byte * 16)]

        class Record(ctypes.Structure):
            _fields_ = [("kind", wintypes.WORD), ("event", Event)]

        self._ctypes, self._record, self._dword = ctypes, Record, wintypes.DWORD
        k = self._k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        handle, dword = ctypes.c_void_p, wintypes.DWORD
        for name, returns, *takes in (
                ("GetStdHandle", handle, dword), ("GetConsoleMode", wintypes.BOOL, handle, ctypes.POINTER(dword)),
                ("SetConsoleMode", wintypes.BOOL, handle, dword),
                ("CreateEventW", handle, handle, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR),
                ("SetEvent", wintypes.BOOL, handle),
                ("WaitForMultipleObjects", dword, dword, ctypes.POINTER(handle), wintypes.BOOL, dword),
                ("GetNumberOfConsoleInputEvents", wintypes.BOOL, handle, ctypes.POINTER(dword)),
                ("ReadConsoleInputW", wintypes.BOOL, handle, ctypes.POINTER(Record), dword, ctypes.POINTER(dword))):
            getattr(k, name).restype, getattr(k, name).argtypes = returns, tuple(takes)
        self._out = out
        self._in = k.GetStdHandle(-10 & 0xFFFFFFFF)
        self._before: int | None = None
        self._half = ""
        self._woken = k.CreateEventW(None, False, False, None)
        mode = dword()
        if inp.fileno() != 0 or not k.GetConsoleMode(self._in, ctypes.byref(mode)):
            raise OSError("the input is no console")
        # Whether this console knows terminal sequences for its input; an older one says no.
        if not k.SetConsoleMode(self._in, mode.value | 0x0200):
            raise OSError("this console has no terminal sequences")
        k.SetConsoleMode(self._in, mode.value)

    def enter(self, mouse: bool = False) -> None:
        mode = self._dword()
        if self._before is None and self._k.GetConsoleMode(self._in, self._ctypes.byref(mode)):
            self._before = mode.value
            # Terminal sequences and window changes; no lines, no echo. The console's own selecting
            # with the mouse stays until this editor is asked to take the mouse.
            without = 0x0001 | 0x0002 | 0x0004 | (0x0040 if mouse else 0)
            self._k.SetConsoleMode(self._in, (mode.value & ~without) | 0x0200 | 0x0008 | 0x0080)

    def leave(self) -> None:
        before, self._before = self._before, None
        if before is not None:
            self._k.SetConsoleMode(self._in, before)

    def read(self, timeout: float | None) -> bytes | None:
        ctypes, k = self._ctypes, self._k
        handles = (ctypes.c_void_p * 2)(self._in, self._woken)
        got = k.WaitForMultipleObjects(2, handles, False, 0xFFFFFFFF if timeout is None else int(timeout * 1000))
        if got in (1, 0x102):                          # woken; time is up
            return None
        if got != 0:
            return b""
        count = self._dword()
        if not k.GetNumberOfConsoleInputEvents(self._in, ctypes.byref(count)):
            return b""
        size = min(max(count.value, 1), 4096)
        records = (self._record * size)()
        if not k.ReadConsoleInputW(self._in, records, size, ctypes.byref(count)):
            return b""
        text = self._half
        for record in records[:count.value]:
            key = record.event.key
            # A letter from the clipboard or the Alt key and numbers comes when Alt (code 18) is let go.
            if record.kind == 1 and key.char != "\0" and (key.down or key.code == 18):
                text += key.char * max(key.repeat, 1)
        self._half = text[-1:] if text and "\ud800" <= text[-1] <= "\udbff" else ""     # half of a picture letter
        text = text[:len(text) - len(self._half)]
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace").encode("utf-8") or None

    def wake(self) -> None:
        self._k.SetEvent(self._woken)

    write = PosixTerminal.write

    def size(self) -> tuple[int, int]:
        try:
            size = os.get_terminal_size(self._out.fileno())
        except (OSError, ValueError, AttributeError):
            return 80, 24
        return size.columns or 80, size.lines or 24


def open_terminal(inp: Any, out: Any, *, term: str = "") -> PosixTerminal | WindowsTerminal | None:
    """The terminal *inp* and *out* are, or None where this editor cannot draw: no terminal, a
    ``dumb`` one, an old console of Windows."""
    if term == "dumb":
        return None
    try:
        return WindowsTerminal(inp, out) if os.name == "nt" else PosixTerminal(inp, out)
    except Exception:  # noqa: BLE001 - whatever this system lacks, the plain input still works
        return None
