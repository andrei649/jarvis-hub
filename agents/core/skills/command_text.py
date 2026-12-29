"""command_text.py — the commands in a file's lines, as the shell would put them together (H147).

The scan of a source's skill hands every one of these texts to the approval queue's classifier
(``source_preview``). No reader here depends on another, and the first two do not depend
on where a Markdown block begins or ends:

- ``whole_commands``: each line with the ones it goes on with (a continuation, an open pipe);
- ``folded``: what several lines hold as one value (YAML, a list with an argument a line);
- ``open_commands``: a line at whose end a quote or a group is open, up to where that closes;
- ``blocks``: a script, a fenced or indented block or a paragraph as it stands, because the
  classifier also knows what is dangerous only as a whole (a loop whose output goes to a shell).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Container, Iterator

#: The longest command that is read, all its lines together; a longer one is named as not scanned.
COMMAND_CHARS = 16_000
#: How many lines one folded value or list is followed over.
FOLDED_LINES = 50
#: What can stand before a command on its line: quote and list markers (1), a prompt (2), a key.
#: A prompt is ``$``, or that after a user and host, a folder in brackets, a drive or a shell's name.
_LEAD = re.compile(r"(\s*(?:(?:>|(?:[-*+]|\d{1,9}[.)])(?=\s))\s*)*)"
                   r"((?:PS [^>\n]{0,200}>|[A-Za-z]:\\(?:[^>\n]{0,200}[^>\s])?>|(?:\([\w.-]{1,64}\)\s)?(?:[$#%\u276f\u279c]"
                   r"|[\w.-]{1,64}@[\w.-]{1,64}[^$#%>\n]{0,200}[$#%>]|\[[^]\n]{1,200}\][$#%]|(?:ba|z|k|da)?sh(?:-[\d.]+)?[$#%]))\s+)?"
                   r"(?:[\w.-]{1,64}\s*[:=]\s+)?")
#: A command that goes on: a line continuation (POSIX, PowerShell, cmd) or an open pipe or list,
#: a comment after it included; or the next line opens with the pipe or list.
_CONTINUED = re.compile(r"(?:[\\^]|(?<=\s)`)$")
_OPEN = re.compile(r"(\||&&)\s*(?:#.*)?$")
_LEADS_ON = re.compile(r"\|(?!.*\|$)|&&")
_TABLE_ROW = re.compile(r"\|.*\|$")
_SECOND_PROMPT = re.compile(r">>?(?:\s|$)")
#: What opens a quote or a group, and what closes it.
_CLOSES = {"'": "'", '"': '"', "`": "`", "(": ")", "{": "}"}
_QUOTES = frozenset("'\"")
#: The words that open and end a loop or a condition, where a command can start; and an end that
#: hands on what the whole thing wrote.
_COMPOUND_STARTS = re.compile(r"(?:^|[;|&(){}]|\b(?:do|then|else|run:))\s*(?:for|while|until|select|if|case)\s")
_COMPOUND_ENDS = re.compile(r"(?:^|[;&(){}])\s*(?:done|fi|esac)\b")
_COMPOUND_END = re.compile(r"(?:^|[\s;])(?:done|fi|esac)\b[\s)}]*(?:\||&&|[\d&]*>)")
_COMMENT = re.compile(r"#(?!!)")
#: YAML that folds several lines into one value, and a line that starts a new key or item.
_FOLDS = re.compile(r"(\s*)(?:(?:-\s+)*[\w.\"'-]{1,64}\s*:\s+|(?:-\s+)+)(?:>[-+\d]{0,2}\s*(?:#.*)?$|[^\s|&#>])")
#: The start of a list with an item a line: an open bracket (a brace over quoted keys, as a
#: program over its arguments), or a YAML key over its items.
_BRACKET = re.compile(r"[\[(]\s*$")
_OBJECT = re.compile(r"\{\s*$")
_QUOTED_KEY = re.compile(r"\s*[\"'][^\"']{1,64}[\"']\s*:")
_BRACKET_ENDS = re.compile(r"\s*[\])}]")
_LIST_KEY = re.compile(r"\w[\"']?:\s*$")
_ITEM = re.compile(r"\s*-\s+")
_NEW_ENTRY = re.compile(r"\s*(?:-\s|[\w.\"'-]{1,64}\s*:(?:\s|$)|#)")
_MARKERS = re.compile(r"[\s>]*(?:(?:[-*+]|\d{1,9}[.)])[\s>]+)*")
_FENCE = re.compile(r"(?:`{3,}(?=[^`]*$)|~{3,})\s*\{?\s*\.?([^\s`{},]*)")
_FENCE_MARK = re.compile(r"`+|~+")

#: ``(first line, last line, text)``, the lines counted from 1.
Command = tuple[int, int, str]


def fence(line: str) -> re.Match | None:
    """The fence a line opens or closes, in whatever list or quote; group 1 names what it holds."""
    return _FENCE.match(line, _MARKERS.match(line).end())


def _in_place(lines: list[str], at: int) -> tuple[str, str, Callable[[int], str]]:
    """``(what stands before the command, the command, how a later line reads)``: a later line
    loses the block's quote marks and indentation and a console's second prompt, and no more."""
    found = _LEAD.match(lines[at])
    lead, markers, prompt = found[0], found[1], found[2]
    quote = re.compile(rf"(?:\s*>){{0,{markers.count('>')}}}")
    indent = len(markers.rpartition(">")[2])

    def later(number: int) -> str:
        line = quote.sub("", lines[number], count=1).rstrip()
        line = line[min(indent, _depth(line)):]
        return _SECOND_PROMPT.sub("", line, count=1) if prompt else line

    return f"{lead}\n" if lead else "", lines[at][len(lead):].rstrip(), later


def _depth(line: str) -> int:
    return len(line) - len(line.lstrip())


def whole_commands(lines: list[str]) -> Iterator[Command]:
    """Each line together with the ones it goes on with. What stands before the command is kept,
    on a line of its own, so that the command starts one.

    A shell takes a backslash and its line end away and puts nothing there: ``s\\`` and ``h`` are
    ``sh``. So does a double-quoted value, which drops the next line's indentation too. The third
    reading puts a space, for PowerShell and for text whose indentation was lost."""
    at = 0
    while at < len(lines):
        first, last = at, lines[at].strip()
        lead, command, later = _in_place(lines, at)
        shell = value = spaced = command
        table = bool(_TABLE_ROW.match(last))
        on, opened = _CONTINUED.search(last), _OPEN.search(last)
        while at + 1 < len(lines) and len(shell) <= COMMAND_CHARS and not table:
            line = later(at + 1)
            following = line.lstrip()
            if opened and not on and (not following or _COMMENT.match(following)):
                # The shell reads on past blank lines and comments; a comment is still read itself.
                at += 1
                if following:
                    yield at + 1, at + 1, following
                continue
            if on and (on[0] != "\\" or lines[at][-1:].isspace()):
                # In a POSIX shell this line end is one (a blank after the backslash, ^, `): what
                # follows is then a command of its own.
                yield at + 2, at + 2, following
            if on:
                shell, value, spaced = shell[:-1], value[:-1], spaced[:-1]
            elif opened:
                shell, value, spaced = (f"{text[:len(text) - len(opened[0])]}{opened[1]}"
                                        for text in (shell, value, spaced))
            elif not _LEADS_ON.match(following):
                break
            nothing = on and on[0] != "`"
            shell += line if nothing else f" {following}"
            value += following if nothing else f" {following}"
            spaced += f" {following}"
            last = following
            on, opened = _CONTINUED.search(last), _OPEN.search(last)
            at += 1
        at += 1
        readings = (shell, value, spaced) if '"' in command else (shell, spaced)
        for text in {" ".join(text.split()): text for text in readings}.values():
            yield first + 1, at, f"{lead}{text}"


def open_commands(lines: list[str], deadline: float) -> Iterator[Command]:
    """A command that is not over at the line end because a quote or a group is open, or whose loop
    or condition ends into a pipe or a file. It is looked for from every line, so that a quote mark
    further up cannot hide it. A group counts when something follows its end (``) | sh``); what it
    holds is read line by line already. It ends at a fence: ``blocks`` reads those whole."""
    for at in range(len(lines)):
        if time.monotonic() > deadline:
            return
        if _COMPOUND_END.search(lines[at]):
            yield from _compound(lines, at)
        lead, text, later = _in_place(lines, at)
        closers, _after = _still_open(text, [])
        if not closers or lead.strip().endswith("#") or fence(lines[at]) \
                or (at + 1 < len(lines) and _QUOTED_KEY.match(lines[at + 1])):
            continue  # nothing is open, or it is a comment, a fence or a JSON object
        end, counts = at + 1, False
        while end < len(lines) and len(text) <= COMMAND_CHARS and not fence(lines[end]):
            line, was_open = later(end), bool(closers)
            counts = counts or not _QUOTES.isdisjoint(closers)
            closers, after = _still_open(line, closers)
            counts = counts or bool(after if was_open else line)
            text, end = f"{text}\n{line}", end + 1
            if not closers and not _CONTINUED.search(line) and not _OPEN.search(line) \
                    and not (end < len(lines) and _LEADS_ON.match(later(end).strip())):
                break
        if len(text) > COMMAND_CHARS or (counts and not closers):
            yield at + 1, end, f"{lead}{text}"


def _compound(lines: list[str], end: int) -> Iterator[Command]:
    """The loop or condition that ends on line ``end``, back to the word that opens it."""
    depth = size = 0
    for at in range(end, -1, -1):
        size += len(lines[at]) + 1
        depth += len(_COMPOUND_ENDS.findall(lines[at])) - len(_COMPOUND_STARTS.findall(lines[at]))
        if depth <= 0 or size > COMMAND_CHARS:
            later = _in_place(lines, at)[2]
            if at < end:
                yield at + 1, end + 1, "\n".join(later(number) for number in range(at, end + 1))
            return


def _still_open(line: str, closers: list[str]) -> tuple[list[str], str]:
    """``(what must still come to close the quotes and groups, the text after the last end)``. An
    apostrophe inside a word ("don't") opens nothing here, as prose is full of them."""
    stack, after, at = list(closers), None, 0
    while at < len(line):
        char, inside = line[at], stack[-1] if stack else ""
        if char == "\\" and inside != "'":
            at += 1
        elif char == inside:
            stack.pop()
            after = at + 1
        elif inside not in _QUOTES:
            if char == "#" and (not at or line[at - 1].isspace()):
                line = line[:at]
            elif char in _CLOSES and not (char == "'" and at and line[at - 1].isalnum() and line[at + 1:at + 2].isalnum()):
                stack.append(_CLOSES[char])
        elif inside == '"' and line.startswith("$(", at):
            stack.append(")")
            at += 1
        at += 1
    return stack, "" if after is None else line[after:].strip(" ;,")


def blocks(lines: list[str], script: bool, shells: Container[str]) -> Iterator[Command]:
    """Every block as it stands: a whole script; else what a fence holds, the lines indented
    deeper than the one before them, and each paragraph. A fenced block that names one of the
    ``shells`` (or nothing) is not taken apart again."""
    if script:
        yield from _pieces(lines, 0)
        return
    opened, start, named, whole = "", 0, "", set()
    for at, line in enumerate([*lines, None]):
        if line is None:
            line = opened  # an open block goes to the end of the file
        found = fence(line)
        mark = _FENCE_MARK.match(found[0])[0] if found else ""
        if opened and mark.startswith(opened) and not found[1]:
            yield from _pieces(_plain(lines, start, at), start)
            whole.update(range(start, at) if named in shells else ())
            opened = ""
        elif found and not opened:
            opened, start, named = mark, at + 1, found[1].lower()
    above, blank = 0, True
    for at, line in enumerate(lines):
        if not line.strip() or at in whole:
            above, blank = 0 if line.strip() else above, True
            continue
        depth, end = _depth(line), at + 1
        if depth > above:
            while end < len(lines) and (not lines[end].strip() or _depth(lines[end]) >= depth):
                end += 1
            yield from _pieces(_plain(lines, at, end), at)
        elif blank:
            while end < len(lines) and lines[end].strip():
                end += 1
            yield from _pieces(_plain(lines, at, end), at)
        above, blank = depth, False


def _plain(lines: list[str], start: int, end: int) -> list[str]:
    """``lines[start:end]`` without the block's own quote marks and indentation."""
    later = _in_place(lines, start)[2] if end - start > 1 else None
    return [later(number) for number in range(start, end)] if later else []


def _pieces(body: list[str], start: int) -> Iterator[Command]:
    """A block whose first line follows line ``start``. One that is too long for one command comes in
    pieces that share half: a command of half the limit is whole in one."""
    if len(body) < 2:
        return
    first = 0
    while True:
        stop, size, half = first, 0, first + 1
        while stop < len(body) and (size + len(body[stop]) < COMMAND_CHARS or stop == first):
            size += len(body[stop]) + 1
            stop += 1
            if size <= COMMAND_CHARS // 2:
                half = stop
        yield start + first + 1, start + stop, "\n".join(body[first:stop])
        if stop == len(body):
            return
        first = half


def folded(lines: list[str]) -> Iterator[Command]:
    """What several lines hold as one value: YAML's folded text, a list with an argument a line
    (JSON, YAML, a call), a code span that crosses a line end."""
    for at, line in enumerate(lines):
        end = at + 1
        if _BRACKET.search(line) or (_OBJECT.search(line) and end < len(lines) and _QUOTED_KEY.match(lines[end])):
            while end < len(lines) and end - at < FOLDED_LINES and not _BRACKET_ENDS.match(lines[end]):
                end += 1
        elif _LIST_KEY.search(line):
            while end < len(lines) and end - at < FOLDED_LINES and _ITEM.match(lines[end]):
                end += 1
        elif start := _FOLDS.match(line):
            while end < len(lines) and end - at < FOLDED_LINES and lines[end].strip() \
                    and not _NEW_ENTRY.match(lines[end]) and len(lines[end]) - len(lines[end].lstrip()) > len(start[1]):
                end += 1
        if end == at + 1 and line.count("`") % 2:
            while end < len(lines) and end - at < 5 and lines[end].strip():
                end += 1
                if lines[end - 1].count("`") % 2:
                    break
        if end > at + 1:
            yield at + 1, end, " ".join([line.strip(), *(_ITEM.sub("", part).strip() for part in lines[at + 1:end])])
