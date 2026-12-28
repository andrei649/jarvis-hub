"""H232: one small list in the terminal to choose from with the keyboard.

``nerva chat -i`` opens it for ``/switch``, ``/model`` and ``/skills``. The arrow keys, Page Up, Page
Down, Home and End move, letters narrow the list, Enter chooses, Esc or Ctrl+C leaves it. It is drawn
under the prompt and wiped when it closes. Standard library only: ``termios`` where there is one, the
console's own key reader on Windows. Where neither can be used (:func:`usable`) the caller prints its
numbered list, as it always did.

The rows' words come from the hub: the caller makes them safe to draw before they get here.
"""

from __future__ import annotations

import contextlib
import os
import shutil
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

MAX_ROWS = 10
#: How long a lone Esc is waited on: an arrow key is an Esc with more behind it.
ESCAPE_SECONDS = 0.05


@dataclass(frozen=True)
class Row:
    value: str
    label: str
    about: str = ""
    current: bool = False


_SEQUENCES = {"[A": "up", "OA": "up", "[B": "down", "OB": "down", "[5~": "page up", "[6~": "page down",
              "[H": "home", "OH": "home", "[1~": "home", "[F": "end", "OF": "end", "[4~": "end"}
_WINDOWS = {"H": "up", "P": "down", "I": "page up", "Q": "page down", "G": "home", "O": "end"}
_CONTROL = {"\r": "enter", "\n": "enter", "\x03": "cancel", "\x04": "cancel", "\x7f": "erase", "\x08": "erase",
            "\x15": "clear", "\x10": "up", "\x0e": "down", "\t": "down"}


def usable(inp: Any, out: Any, environ: Mapping[str, str]) -> bool:
    """Whether a person can be asked here: a terminal on both sides that can move its cursor."""
    try:
        if not (inp.isatty() and out.isatty()):
            return False
        inp.fileno()
    except (AttributeError, OSError, ValueError):
        return False
    if os.name == "nt":
        return _windows_terminal(out)
    return environ.get("TERM", "") not in ("", "dumb")


def _windows_terminal(out: Any) -> bool:
    """Turn on cursor movement in the Windows console; False on one that is too old for it."""
    try:
        import ctypes
        import msvcrt

        kernel = ctypes.windll.kernel32                                    # type: ignore[attr-defined]
        handle, mode = msvcrt.get_osfhandle(out.fileno()), ctypes.c_ulong()    # type: ignore[attr-defined]
        return bool(kernel.GetConsoleMode(handle, ctypes.byref(mode))
                    and kernel.SetConsoleMode(handle, mode.value | 0x0004))
    except (ImportError, AttributeError, OSError, ValueError):
        return False


def _windows_keys() -> Iterator[str]:
    import msvcrt

    while True:
        char = msvcrt.getwch()                                             # type: ignore[attr-defined]
        if char in ("\x00", "\xe0"):
            yield _WINDOWS.get(msvcrt.getwch(), "")                        # type: ignore[attr-defined]
        elif char == "\x1b":
            yield "cancel"
        else:
            yield _CONTROL.get(char, char if char.isprintable() else "")


def _posix_keys(fd: int) -> Iterator[str]:
    import codecs
    import select

    decode = codecs.getincrementaldecoder("utf-8")("ignore").decode

    def more() -> str:
        return decode(os.read(fd, 1)) if select.select([fd], [], [], ESCAPE_SECONDS)[0] else ""

    while True:
        data = os.read(fd, 1)
        if not data:                                # the terminal is gone
            yield "cancel"
            return
        char = decode(data)
        if char == "\x1b":
            rest = more()
            if rest not in ("[", "O"):
                yield "cancel" if not rest else ""  # Alt and a letter is no key of the list
                continue
            while (last := more()):
                rest += last
                if last.isalpha() or last == "~":
                    break
            yield _SEQUENCES.get(rest, "")
        elif char:
            yield _CONTROL.get(char, char if char.isprintable() else "")


@contextlib.contextmanager
def _keys(inp: Any) -> Iterator[Iterator[str]]:
    """The keys pressed, one by one; the terminal is put back as it was however this ends."""
    if os.name == "nt":
        yield _windows_keys()
        return
    import termios

    fd = inp.fileno()
    before = termios.tcgetattr(fd)
    raw = termios.tcgetattr(fd)
    raw[0] &= ~(termios.ICRNL | termios.IXON)
    raw[3] &= ~(termios.ICANON | termios.ECHO | termios.ISIG | termios.IEXTEN)
    raw[6][termios.VMIN], raw[6][termios.VTIME] = 1, 0
    try:
        termios.tcsetattr(fd, termios.TCSADRAIN, raw)
        yield _posix_keys(fd)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, before)


def matching(rows: Sequence[Row], typed: str) -> list[Row]:
    """The rows that hold every word of *typed*, in their order."""
    words = typed.casefold().split()
    return [row for row in rows if all(word in f"{row.label} {row.about} {row.value}".casefold() for word in words)]


def _fit(text: str, width: int) -> str:
    from .repl import display_width

    if display_width(text) <= width:
        return text
    while text and display_width(text) > width - 1:
        text = text[:-1]
    return text + "…"


def _lines(title: str, typed: str, found: Sequence[Row], at: int, width: int) -> list[str]:
    top = min(max(0, at - MAX_ROWS + 1), max(0, len(found) - MAX_ROWS)) if at >= MAX_ROWS else 0
    lines = [_fit(f"{title}: {typed}", width)]
    for index, row in enumerate(found[top:top + MAX_ROWS], top):
        text = _fit(f"{'>' if index == at else ' '}{'*' if row.current else ' '} {row.label}"
                    + (f"  {row.about}" if row.about else ""), width)
        lines.append(f"\x1b[7m{text}\x1b[0m" if index == at else text)
    if not found:
        lines.append("  nothing matches")
    where = f"{at + 1} of {len(found)} · " if found else ""
    lines.append(_fit(f"{where}arrows move · type to narrow · Enter chooses · Esc leaves", width))
    return lines


def choose(rows: Sequence[Row], title: str, *, inp: Any, out: Any,
           keys: Callable[[Any], Any] = _keys) -> str | None:
    """The value of the row the person chose, or None. Starts on the current one."""
    typed, drawn = "", 0
    at = next((index for index, row in enumerate(rows) if row.current), 0)

    def draw(lines: Sequence[str]) -> None:
        nonlocal drawn
        out.write((f"\x1b[{drawn - 1}A" if drawn > 1 else "") + "\r\x1b[J" + "\r\n".join(lines))
        out.flush()
        drawn = len(lines)

    with keys(inp) as pressed:
        try:
            while True:
                found = matching(rows, typed)
                at = min(at, max(0, len(found) - 1))
                draw(_lines(title, typed, found, at, max(20, shutil.get_terminal_size().columns - 1)))
                key = next(pressed)
                if key == "cancel":
                    return None
                if key == "enter":
                    if found:
                        return found[at].value
                elif key in ("up", "down"):
                    at = (at + (1 if key == "down" else -1)) % max(1, len(found))
                elif key in ("page up", "page down"):
                    at = max(0, min(len(found) - 1, at + (MAX_ROWS if key == "page down" else -MAX_ROWS)))
                elif key in ("home", "end"):
                    at = 0 if key == "home" else max(0, len(found) - 1)
                elif key in ("erase", "clear") or len(key) == 1:
                    typed = "" if key == "clear" else typed[:-1] if key == "erase" else typed + key
                    at = 0
        finally:
            draw([""])
