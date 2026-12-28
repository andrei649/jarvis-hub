"""diff.py — which diagnostics an edit introduced (H564/H597).

Given the file's text and diagnostics before the edit and after it:

1. **Re-anchor** — the baseline's line numbers are carried across the edit with a
   line-level diff (:class:`difflib.SequenceMatcher`): a baseline diagnostic on an
   unchanged line moves with that line; one on a changed or deleted line has no
   anchor and cannot match anything.
2. **Subtract** — a post-edit diagnostic is pre-existing when a baseline one with the
   same severity, code, source and message sits on its re-anchored line (exactly, as
   a multiset), or — outside the edited lines only — anywhere in the file (a shift the
   line map cannot see, such as a column move). Everything else is new.
3. **Attribute** — each new diagnostic says whether it lies on a line the edit
   changed (``in_edit``), and the edited line ranges are reported. What appeared after the
   last report and before this edit (another file's change, a rollback, an edit whose check
   timed out) is reported too, marked ``earlier``.
4. **Bound** — errors and warnings only, deduplicated, at most :data:`MAX_REPORTED`,
   each message cut to :data:`MAX_MESSAGE_CHARS` with control characters removed and
   scanned for injected instructions (the server is third-party; what it says is data).
5. **Locate** — ``location`` is ``path:line:column-…`` with the path from the workspace
   root, which Nerva supplies and never takes from the server. Lines and columns start at 1
   and both ends belong to the range. A column counts characters: the protocol counts
   UTF-16 units, which differ after an emoji.
"""

from __future__ import annotations

import difflib
import json
import re
from collections import Counter
from collections.abc import Sequence

MAX_REPORTED = 20
MAX_MESSAGE_CHARS = 300
MAX_DIFF_LINES = 20000
SEVERITY = {1: "error", 2: "warning", 3: "information", 4: "hint"}
REPORTED_SEVERITIES = frozenset({1, 2})
_CONTROL = re.compile("[" + "\\x00-\\x08\\x0b-\\x1f\\x7f" + "\\u200b-\\u200f\\u202a-\\u202e\\u2066-\\u2069" + "\\U000e0000-\\U000e007f" + "]")
_SPACE = re.compile(r"\s+")
#: What ends a line for a language server. ``str.splitlines`` also breaks at a form feed and others.
_LINE_END = re.compile(r"\r\n|\n|\r")


def text_lines(text: str) -> list[str]:
    lines = _LINE_END.split(text)
    if not lines[-1]:
        lines.pop()
    return lines


def line_map(old: str, new: str) -> tuple[dict[int, int], list[tuple[int, int]]]:
    """``(old line → new line for unchanged lines, edited new-line ranges [start, end))``."""
    a, b = text_lines(old), text_lines(new)
    if len(a) > MAX_DIFF_LINES or len(b) > MAX_DIFF_LINES:
        return {}, [(0, max(len(b), 1))]
    mapping: dict[int, int] = {}
    edited: list[tuple[int, int]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                mapping[i1 + k] = j1 + k
        else:
            edited.append((j1, max(j2, j1 + 1)))   # a pure deletion marks the line it closed up on
    return mapping, edited


def _line(diag: dict) -> int:
    try:
        line = diag["range"]["start"]["line"]
        return line if isinstance(line, int) and not isinstance(line, bool) else -1
    except (KeyError, TypeError):
        return -1


def _severity(diag: dict) -> int:
    value = diag.get("severity")
    return value if value in SEVERITY else 1   # LSP: a missing severity is the client's call — treat as error


def _identity(diag: dict) -> tuple:
    code = diag.get("code")
    return (_severity(diag), str(code) if code is not None else "", str(diag.get("source") or ""),
            str(diag.get("message") or ""))


def clean(text: object, limit: int = MAX_MESSAGE_CHARS) -> str:
    out = _SPACE.sub(" ", _CONTROL.sub("", str(text or ""))).strip()
    return out if len(out) <= limit else out[: limit - 1] + "…"


def _guard(text: str) -> str:
    """A message that reads like instructions to the model is withheld, by rule name."""
    try:
        from agents.core.security.quarantine import detect_injection_normalized

        hits = detect_injection_normalized(text)
    except Exception:  # noqa: BLE001 — the scanner is a guard, not a dependency
        hits = []
    return f"[BLOCKED diagnostic text: it matched {len(hits)} injection rule(s)]" if hits else text


def _in_edit(line: int, edited: Sequence[tuple[int, int]]) -> bool:
    return any(start <= line < end for start, end in edited)


def _split(before: Sequence[dict], after: Sequence[dict], mapping: dict[int, int],
           edited: Sequence[tuple[int, int]]) -> tuple[list[dict], int]:
    """``(diagnostics of after that before does not hold, how many of before survived)``."""
    anchored: Counter = Counter()
    floating: Counter = Counter()
    for diag in before:
        if not isinstance(diag, dict):
            continue
        ident = _identity(diag)
        floating[ident] += 1
        new_line = mapping.get(_line(diag))
        if new_line is not None:
            anchored[(ident, new_line)] += 1
    fresh: list[dict] = []
    survived = 0
    for diag in after:
        if not isinstance(diag, dict):
            continue
        ident, line = _identity(diag), _line(diag)
        if anchored[(ident, line)] > 0:
            anchored[(ident, line)] -= 1
            floating[ident] -= 1
            survived += 1
            continue
        if not _in_edit(line, edited) and floating[ident] > 0:
            floating[ident] -= 1
            survived += 1
            continue
        fresh.append(diag)
    return fresh, survived


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _characters(line: str, units: int) -> int:
    """How many characters of *line* its first *units* UTF-16 units are."""
    if line.isascii():
        return min(units, len(line))
    return len(line.encode("utf-16-le")[: 2 * units].decode("utf-16-le", "ignore"))


def utf16_units(line: str, characters: int) -> int:
    """How many UTF-16 units the first *characters* of *line* are: a column as the protocol counts it."""
    return len(line[:characters].encode("utf-16-le")) // 2


def place(diag: dict, lines: Sequence[str], path: str) -> dict:
    """A range of the protocol as Nerva shows it: the file, both ends from 1, and all of it in one text."""
    line, column, end_line, end_column = _range(diag, lines)
    return {"location": _location(path, line, column, end_line, end_column), "path": path,
            "line": line, "column": column, "end_line": end_line, "end_column": end_column}


def _range(diag: dict, lines: Sequence[str]) -> tuple[int, int, int, int]:
    """``(line, column, end line, end column)``, from 1 and with both ends in the range."""
    span = diag.get("range")
    span = span if isinstance(span, dict) else {}
    start = span.get("start")
    end = span.get("end")
    start = start if isinstance(start, dict) else {}
    end = end if isinstance(end, dict) else {}

    def text(line: int) -> str:
        return lines[line] if line < len(lines) else ""

    # A server that names a line the file does not have means its end.
    top = min(_count(start.get("line")), max(len(lines) - 1, 0))
    bottom = min(_count(end.get("line")), max(len(lines) - 1, 0))
    column = _characters(text(top), _count(start.get("character")))
    last = _characters(text(bottom), _count(end.get("character")))   # the protocol's end is just past the range
    if last == 0 and bottom > top:
        bottom -= 1
        last = len(text(bottom))
    if bottom < top:
        bottom, last = top, column
    if bottom == top:
        last = max(last, column + 1)
    return top + 1, column + 1, bottom + 1, max(last, 1)


def _location(path: str, line: int, column: int, end_line: int, end_column: int) -> str:
    end = f"{end_line}:{end_column}" if end_line != line else str(end_column)
    return f"{path}:{line}:{column}" + (f"-{end}" if (end_line, end_column) != (line, column) else "")


def _items(diags: Sequence[dict], lines: Sequence[str], path: str, edited: Sequence[tuple[int, int]],
           earlier: frozenset[int] = frozenset()) -> list[dict]:
    """The reported form of *diags*: errors and warnings, deduplicated, in reading order."""
    reported: list[dict] = []
    seen: set[tuple] = set()
    for diag in diags:
        severity = _severity(diag)
        if severity not in REPORTED_SEVERITIES:
            continue
        message = _guard(clean(diag.get("message")))
        key = (_line(diag), severity, message)
        if key in seen:
            continue
        seen.add(key)
        line, column, end_line, end_column = _range(diag, lines)
        item = {"location": _location(path, line, column, end_line, end_column),
                "line": line, "column": column, "end_line": end_line, "end_column": end_column,
                "severity": SEVERITY[severity], "message": message, "in_edit": _in_edit(_line(diag), edited)}
        if id(diag) in earlier:
            item["earlier"] = True
        code = diag.get("code")
        if code is not None:
            item["code"] = _guard(clean(code, 60))
        source = diag.get("source")
        if source:
            item["source"] = _guard(clean(source, 40))
        reported.append(item)
    reported.sort(key=lambda d: (not d["in_edit"], "earlier" in d, d["severity"] != "error", d["line"], d["column"]))
    return reported


def introduced(old_text: str, before: Sequence[dict], new_text: str, after: Sequence[dict], *,
               path: str = "", told: tuple[str, Sequence[dict]] | None = None) -> dict:
    """The report: new diagnostics (bounded), counts, edited ranges.

    *told* is the text and the diagnostics of the last report about this file: what is in
    neither *before*'s nor the edit's share, yet was never told, is added as ``earlier``."""
    mapping, edited = line_map(old_text, new_text)
    fresh, survived = _split(before, after, mapping, edited)
    earlier: list[dict] = []
    if told is not None:
        mine = {id(diag) for diag in fresh}
        untold, _ = _split(told[1], after, *line_map(told[0], new_text))
        earlier = [diag for diag in untold if id(diag) not in mine]
    reported = _items([*fresh, *earlier], text_lines(new_text), path, edited,
                      frozenset(id(diag) for diag in earlier))
    return {
        "path": path,
        "new": reported[:MAX_REPORTED],
        "new_count": len(reported),
        "truncated": len(reported) > MAX_REPORTED,
        "resolved_count": max(0, sum(1 for d in before if isinstance(d, dict)) - survived),
        "edited_lines": [[start + 1, end] for start, end in edited[:20]],
    }


def untold(path: str, told: tuple[str, Sequence[dict]], text: str, now: Sequence[dict]) -> list[dict]:
    """The diagnostics of a file that this edit did not touch which no report has named yet."""
    fresh, _ = _split(told[1], now, *line_map(told[0], text))
    return _items(fresh, text_lines(text), path, ())


def problems(report: object, *, limit: int = 5, max_bytes: int = 1600) -> list[dict]:
    """The new problems of a finished report for a place with little room, such as the next turn's
    observation: ``{"at", "severity", "message"}``, those of the edited file first. At least one is
    there when there is any: a long path loses its beginning, never the line."""
    if not isinstance(report, dict) or report.get("status") != "ok":
        return []
    rows = list(report.get("new") or [])
    for other in report.get("other_files") or []:
        rows.extend(other.get("new") or [])
    found: list[dict] = []
    for row in rows[:limit]:
        at = clean(row.get("location"), 1000)
        found.append({"at": at if len(at) <= 120 else "…" + at[-119:], "severity": row.get("severity"),
                      "message": clean(row.get("message"), 120)})
        if len(json.dumps(found).replace("<", "\\u003c").replace(">", "\\u003e")) > max_bytes and len(found) > 1:
            found.pop()
            break
    return found


__all__ = ["MAX_REPORTED", "clean", "introduced", "line_map", "place", "problems", "text_lines", "untold",
           "utf16_units"]
