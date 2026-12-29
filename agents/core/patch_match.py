"""Where an edit belongs in a file, and what it writes there (H304).

``apply_edits`` finds the text of each edit, strictest reading first: exactly, then with the
differences a model makes when it repeats a file from memory (space at the end of a line,
indentation, runs of spaces, typographic characters, a left-out blank line, an extra backslash).
The first reading that finds anything decides. When it finds more than one place the edit is
refused; no reading picks one, and none accepts text that is only similar. All edits are placed
before the caller writes, so a refused one leaves the file as it is.

Only the lines an edit changes are written: a line it shows and keeps stays as the file has it.
"""
from __future__ import annotations

import difflib
import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

#: The looser readings compare line by line; a longer text has to be exact.
MAX_LOOSE_LINES = 2_000
_MAX_MERGE_CHARS = 2_000
#: Repeated text is counted this far; the edit is refused at the second place.
MAX_COUNTED = 1_000
_BOM = "\ufeff"

#: What each reading left out of account, in the words of a refusal and of the approval card.
STRATEGIES = {
    "exact": "",
    "trailing_space": "apart from space at the end of lines",
    "indentation": "apart from the indentation",
    "trimmed_lines": "apart from the indentation, which differs from line to line",
    "inner_space": "apart from the number of spaces",
    "typography": "apart from typographic characters",
    "outer_blank_lines": "apart from blank lines around it",
    "blank_lines": "apart from blank lines that the file has in between",
    "fragment": "apart from spaces, a line break or typographic characters",
    "escapes": "after removing an extra backslash",
}


class PatchRefused(ValueError):
    """An edit that is not made (H406): the code, and a sentence the model can act on."""

    def __init__(self, reason: str, detail: str):
        super().__init__(reason)
        self.detail = detail


@dataclass(frozen=True)
class Edit:
    old: str
    new: str
    replace_all: bool = False
    #: A V4A hunk is made of whole lines; ``old_text`` may be a part of one.
    whole_lines: bool = False
    #: V4A ``@@ text`` lines above the hunk, outermost first.
    anchors: tuple[str, ...] = ()
    #: V4A ``*** End of File``: of several places, the one at the end is meant.
    at_end: bool = False

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> Edit:
        old, new = raw.get("old_text"), raw.get("new_text")
        if not isinstance(old, str) or not old or not isinstance(new, str):
            raise ValueError("bad_patch")
        return cls(old, new, raw.get("replace_all") is True, bool(raw.get("whole_lines")),
                   tuple(raw.get("anchors") or ()), bool(raw.get("at_end")))


@dataclass
class Applied:
    text: str
    replacements: int = 0
    strategies: list[str] = field(default_factory=list)
    #: First and last line of each place, counted when its edit was made.
    lines: list[tuple[int, int]] = field(default_factory=list)
    #: Lines found word for word whose indentation the new lines below them were given.
    deepened: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class _Place:
    start: int
    end: int
    #: ``(start, end, text)`` parts to write, inside the place.
    splices: Callable[[], list[tuple[int, int, str]]]


# ── text helpers ─────────────────────────────────────────────────────────────

def split_lines(text: str) -> list[str]:
    """Lines as an editor counts them. ``str.splitlines`` also breaks at a form feed or U+2028."""
    return text.replace("\r\n", "\n").split("\n")


def _indent(line: str) -> str:
    return line[:len(line) - len(line.lstrip())]


_FOLDS = {
    **dict.fromkeys("\u2018\u2019\u201a\u201b", "'"), **dict.fromkeys("\u201c\u201d\u201e\u201f", '"'),
    **dict.fromkeys("\u2010\u2011\u2012\u2013\u2212", "-"), **dict.fromkeys("\u2014\u2015", "--"), "\u2026": "...",
    **dict.fromkeys("\u00a0\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000", " "),
}
_SPACES = re.compile(r"[ \t]+")
_FOLD_TABLE = str.maketrans(_FOLDS)
_FOLDED = re.compile("[" + "".join(_FOLDS) + "]")


def _fold(text: str) -> str:
    return text if text.isascii() else text.translate(_FOLD_TABLE)


class _FoldedText:
    """The folded text, and the way back to positions in the real one."""

    def __init__(self, text: str):
        self.text = _fold(text)
        self._ends: list[int] = []
        self._sites: list[tuple[int, int, int]] = []   # folded start, folded end, real end
        grown = 0
        for m in () if text.isascii() else _FOLDED.finditer(text):
            start = m.start() + grown
            grown += len(_FOLDS[m[0]]) - 1
            self._ends.append(m.end() + grown)
            self._sites.append((start, m.end() + grown, m.end()))

    def real(self, at: int) -> int | None:
        """None for a position inside a character that folds to several."""
        i = bisect_left(self._ends, at + 1)            # sites that end at or before `at`
        if i < len(self._sites) and self._sites[i][0] < at:
            return None
        return at if i == 0 else self._sites[i - 1][2] + at - self._sites[i - 1][1]


def _keep_typography(old: str, new: str, real: str) -> str:
    """*new* with the characters of *real* where the edit left the text alone."""
    pieces = [(_FOLDS.get(c, c), c) for c in real]
    folded = _fold(old)
    if real.isascii() or max(len(old), len(new)) > _MAX_MERGE_CHARS or "".join(p for p, _ in pieces) != folded:
        return new
    out, done, at, piece = [], 0, 0, 0
    for i, j, size in difflib.SequenceMatcher(None, folded, new, autojunk=False).get_matching_blocks():
        while piece < len(pieces) and at < i:
            at += len(pieces[piece][0])
            piece += 1
        while piece < len(pieces) and at + len(pieces[piece][0]) <= i + size:
            text, char = pieces[piece]
            if char != text:
                here = j + at - i
                out.append(new[done:here] + char)
                done = here + len(text)
            at += len(text)
            piece += 1
    return "".join(out) + new[done:]


class _Lines:
    """A text with ``\\n`` line ends, by line."""

    def __init__(self, text: str):
        self.text = text
        self.lines = text.split("\n")
        self.starts = [0]
        for line in self.lines:
            self.starts.append(self.starts[-1] + len(line) + 1)
        if self.lines[-1] == "":        # what follows the last line end is not a line
            self.lines.pop()

    def start(self, i: int) -> int:
        return min(self.starts[i], len(self.text))

    def number(self, at: int) -> int:
        """The line, from 1, that position *at* is on."""
        return max(1, bisect_left(self.starts, at + 1))


# ── from a matched block to what is written ──────────────────────────────────

def _reindenter(pairs: Sequence[tuple[str, str]]) -> Callable[[str], str]:
    """How the indentation of *old* becomes the file's, learned from its matched lines."""
    known = [(_indent(o), _indent(f)) for o, f in pairs if o.strip()]
    added = {f[:len(f) - len(o)] if f.endswith(o) else None for o, f in known}
    removed = {o[:len(o) - len(f)] if o.endswith(f) else None for o, f in known}
    unclear = PatchRefused("patch_unclear", "The indentation of the text to find differs from the file's, and it does not say "
                           "how deep the new lines go. Copy the lines from the file with their indentation.")
    if len(added) == 1 and None not in added:
        more = added.pop() or ""
        return lambda line: more + line
    if len(removed) == 1 and None not in removed:
        less = removed.pop() or ""

        def cut(line: str) -> str:
            if not line.startswith(less):
                raise unclear
            return line[len(less):]
        return cut
    table: dict[str, set[str]] = {}
    for o, f in known:
        table.setdefault(o, set()).add(f)
    # Tabs in one and spaces in the other, always so many for one.
    wide = {(len(o), len(f)) for o, f in known if o or f}
    chars = {("".join(sorted(set(o))), "".join(sorted(set(f)))) for o, f in known if o or f}

    def convert(line: str) -> str:
        own = _indent(line)
        if len(table.get(own, ())) == 1:
            return next(iter(table[own])) + line[len(own):]
        if len(chars) == 1 and chars <= {(" ", "\t"), ("\t", " ")} and own.strip(next(iter(chars))[0]) == "":
            here, there = next(iter(wide))
            if all(o * there == f * here for o, f in wide) and len(own) * there % here == 0:
                return next(iter(chars))[1] * (len(own) * there // here) + line[len(own):]
        raise unclear
    return convert


def _moves(first: str, more: Sequence[str], depth: str) -> bool:
    """Whether the new lines below *first*, which stands for one line given without its
    indentation *depth*, lack it too. Lines that can be read both ways are refused."""
    full = [line for line in more if line.strip()]
    opened = first.rstrip().endswith((":", "{", "(", "["))
    if opened and full and _indent(full[0]) == depth:
        return True
    if all(line.startswith(depth) for line in full):
        return False
    apart = any(line.strip() and not line.startswith(depth) and not above.strip() for above, line in zip(more, more[1:], strict=False))
    if full[0].startswith(depth) or apart and not opened:
        raise PatchRefused("patch_unclear", "The text to find is one line without its indentation, and the new lines below it can "
                           "be meant at two depths. Send the old and the new text with the indentation of the file.")
    return True


def _block_splices(doc: _Lines, at: Sequence[int], old: Sequence[str], new: Sequence[str],
                   typography: bool) -> list[tuple[int, int, str]]:
    """The parts of file lines *at* (one for each line of *old*) that change into *new*."""
    real = [doc.lines[i] for i in at]
    lines, base = list(new), list(old)
    drifted = [(o, f) for o, f in zip(old, real, strict=True) if o != f and o.strip()]
    offered = set(new)
    shared = [_indent(f) for f in real if f.strip()]
    depth = min(shared, key=len) if shared else ""
    if (any(f in offered for _, f in drifted) and not any(o in offered for o, _ in drifted)
            and all(line.startswith(depth) for line in new if line.strip())):
        base = real                     # the new text already has the file's own spelling
    ops = [op for op in difflib.SequenceMatcher(None, base, lines, autojunk=False).get_opcodes() if op[0] != "equal"]
    reindent = _reindenter(list(zip(old, real, strict=True))) if base is not real else (lambda line: line)
    # The text was copied from the middle of its first line: every other line has its own depth.
    others = [_indent(o) == _indent(f) for o, f in list(zip(old, real, strict=True))[1:] if o.strip()]
    first_only = base is not real and all(others) and _indent(old[0]) != _indent(real[0])
    if first_only and not others and lines and old[0].strip():
        first_only = not _indent(old[0]) and not _moves(lines[0], lines[1:], _indent(real[0]))
    out = []
    for _tag, a, b, c, d in ops:
        gaps = [j for j in range(max(a, 1), min(b + 1, len(at))) if at[j] - at[j - 1] > 1]
        if any(a < j < b for j in gaps) or gaps and d - c > b - a:
            raise PatchRefused("patch_unclear", "The file has blank lines where the edit changes or adds lines, and the text to "
                               "find leaves them out. Copy the lines from the file with its blank lines.")
        text = [reindent(line) if line.strip() and not (first_only and j) else line for j, line in enumerate(lines[c:d], c)]
        if typography and d - c == b - a:
            text = [_indent(n) + _keep_typography(old[a + k].strip(), n.strip(), real[a + k].strip()) if n.strip() else n
                    for k, n in enumerate(text)]
        first = at[a] if a < len(at) else at[-1] + 1
        start, end = doc.start(first), doc.start(at[b - 1] + 1) if b > a else doc.start(first)
        body = "".join(line + "\n" for line in text)
        if end == len(doc.text) and not doc.text.endswith("\n"):        # the file ends without a line end
            body = ("\n" if start == end else "") + body[:-1]
        out.append((start, end, body))
    return out


def _exact_splices(doc: _Lines, start: int, end: int, old: str, new: str) -> list[tuple[int, int, str]]:
    """One exact place. A single line given without (all of) its indentation takes the lines
    that replace it to the same depth, unless they already have it."""
    line_start = doc.text.rfind("\n", 0, start) + 1
    before, body = doc.text[line_start:start], old.removesuffix("\n")
    ends = old.endswith("\n") or doc.text[end:end + 1] in ("", "\n")
    first, *more = new.split("\n")
    if (before and not before.strip() and ends and body.strip() and "\n" not in body and any(line.strip() for line in more)
            and _moves(first, more, before + _indent(body))):
        new = "\n".join([first, *(before + line if line.strip() else line for line in more)])
    return [(start, end, new)]


# ── the readings ─────────────────────────────────────────────────────────────

def _find_exact(doc: _Lines, edit: Edit) -> list[tuple[int, int]]:
    """Every occurrence, also overlapping ones: ``aa`` stands twice in ``aaa``."""
    found, at = [], doc.text.find(edit.old)
    while at >= 0 and (edit.replace_all or len(found) < MAX_COUNTED):
        found.append((at, at + len(edit.old)))
        at = doc.text.find(edit.old, at + (len(edit.old) if edit.replace_all else 1))
    return found


def _inside_word(text: str, start: int, end: int) -> bool:
    return bool(re.match(r"\w\w", text[max(start - 1, 0):start + 1]) and start
                or end and re.match(r"\w\w", text[end - 1:end + 1]))


def _windows(keys: Sequence[str], wanted: Sequence[str], edit: Edit) -> list[list[int]]:
    """Where *wanted* stands in *keys*. In a long file of like lines that is nearly everywhere, so
    an edit of every place takes them side by side, and one that needs a single place, with
    nothing that could still choose among them, stops counting."""
    k, found, at = len(wanted), [], -1
    enough = MAX_COUNTED if not (edit.replace_all or edit.anchors or edit.at_end) else len(keys)
    if not any(wanted):
        return []
    while True:
        try:
            at = keys.index(wanted[0], at + 1, len(keys) - k + 1) if len(keys) >= k else -1
        except ValueError:
            return found
        if at < 0 or len(found) >= enough:
            return found
        if keys[at:at + k] == wanted:
            found.append(list(range(at, at + k)))
            at += k - 1 if edit.replace_all else 0


def _windows_over_blanks(keys: Sequence[str], wanted: Sequence[str], edit: Edit) -> list[list[int]]:
    """Windows in which the file has blank lines between two lines that *wanted* shows together."""
    if not wanted[0]:
        return []
    full = [i for i, key in enumerate(keys) if key]
    found = []
    # Without any blank line first: that comparison is quick in a long file of like lines.
    for window in _windows([keys[i] for i in full], [want for want in wanted if want], edit):
        at, here = [], full[window[0]]
        for want in wanted:
            while want and here < len(keys) and not keys[here]:
                here += 1
            if here >= len(keys) or keys[here] != want:
                break
            at.append(here)
            here += 1
        else:
            found.append(at)
    return found


def _as_lines(text: str, *, whole: bool) -> list[str]:
    lines = text.split("\n")
    return lines[:-1] if whole else lines


def _blank_edges(lines: Sequence[str]) -> tuple[int, int]:
    """How many blank lines stand before and after the others."""
    full = [i for i, line in enumerate(lines) if line.strip()]
    return (full[0], len(lines) - 1 - full[-1]) if full else (0, 0)


_LEADING_TAB = re.compile(r"(?m)^(?:[ \t]|\\t)*\\t")


def _without_backslashes(edit: Edit) -> Edit | None:
    """The edit as it was before its quotes, its leading tabs or a line's CR were escaped once too
    often. None when nothing says so, or when *new* has an escape that *old* does not vouch for.
    A line break sent as ``\\n`` is not repaired: in the new text it may be meant."""
    def kinds(text: str) -> set[str]:
        rest = _LEADING_TAB.sub("", text)
        return ({"\\t"} if rest != text else set()) | {k for k in ("\\'", '\\"') if k in text} | (
            {"\\r\n"} if "\\r\n" in text else set())

    seen = kinds(edit.old)
    if not seen or kinds(edit.new) - seen or "\\n" in edit.old:
        return None

    def undo(text: str) -> str:
        if "\\t" in seen:
            text = _LEADING_TAB.sub(lambda m: m[0].replace("\\t", "\t"), text)
        return text.replace("\\'", "'").replace('\\"', '"').replace("\\r\n", "\n")

    return Edit(undo(edit.old), undo(edit.new), edit.replace_all, edit.whole_lines, edit.anchors, edit.at_end)


def _readings(doc: _Lines, edit: Edit, *, exact_only: bool = False) -> Iterator[tuple[str, list[_Place]]]:
    """Each reading and the places it finds, strictest first."""
    whole = edit.old.endswith("\n")
    old = _as_lines(edit.old, whole=whole)
    # `old` with its line end and `new` without one: the next line is not pulled up.
    new = [] if whole and not edit.new else _as_lines(edit.new, whole=whole and edit.new.endswith("\n"))

    def blocks(windows: list[list[int]], old: list[str], new: list[str], typography: bool = False) -> list[_Place]:
        return [_Place(doc.start(at[0]), doc.start(at[-1] + 1),
                       lambda at=at: _block_splices(doc, at, old, new, typography)) for at in windows]

    late: list[_Place] = []
    if edit.whole_lines:
        exact = blocks(_windows(doc.lines, old, edit), old, new)
        if exact_only:          # which of the lines change is slow to say, and nothing is written now
            text = "".join(line + "\n" for line in new)
            exact = [_Place(p.start, p.end, lambda p=p: [(p.start, p.end, text)]) for p in exact]
        yield "exact", exact
    else:
        exact = [_Place(s, e, lambda s=s, e=e: _exact_splices(doc, s, e, edit.old, edit.new)) for s, e in _find_exact(doc, edit)]
        if len(old) > 1 and exact and all(_inside_word(doc.text, p.start, p.end) for p in exact):
            late = exact            # `total = 1⏎…` inside `subtotal = 1⏎…`: only when nothing else is meant
        else:
            yield "exact", exact
    if exact_only:
        return
    if max(len(old), len(new)) <= MAX_LOOSE_LINES and edit.old.strip():
        yield "trailing_space", blocks(_windows([x.rstrip() for x in doc.lines], [x.rstrip() for x in old], edit), old, new)
        trimmed = _windows([x.strip() for x in doc.lines], [x.strip() for x in old], edit)
        even = [at for at in trimmed if _evenly_shifted(old, [doc.lines[i] for i in at])]
        if even and len(trimmed) >= MAX_COUNTED and not edit.replace_all:
            even = trimmed              # counting may have stopped before a second one
        yield "indentation", blocks(even, old, new)
        yield "trimmed_lines", blocks(trimmed, old, new)
        yield "inner_space", blocks(_windows([_SPACES.sub(" ", x.strip()) for x in doc.lines],
                                             [_SPACES.sub(" ", x.strip()) for x in old], edit), old, new)
        loose, wanted = [" ".join(_fold(x).split()) for x in doc.lines], [" ".join(_fold(x).split()) for x in old]
        yield "typography", blocks(_windows(loose, wanted, edit), old, new, True)
        head, tail = _blank_edges(old)
        if (head or tail) and _blank_edges(new) == (head, tail):
            yield "outer_blank_lines", blocks(_windows(loose, wanted[head:len(old) - tail], edit),
                                              old[head:len(old) - tail], new[head:len(new) - tail], True)
        yield "blank_lines", blocks(_windows_over_blanks(loose, wanted, edit), old, new, True)
        if len(old) == 1 and not whole and not edit.whole_lines:
            yield "fragment", _fragments(doc, edit)
        repaired = _without_backslashes(edit)
        if repaired is not None:
            for _name, places in _readings(doc, repaired):
                yield "escapes", places
    yield "exact", late


def _evenly_shifted(old: Sequence[str], real: Sequence[str]) -> bool:
    pairs = [(_indent(o), _indent(f)) for o, f in zip(old, real, strict=True) if o.strip()]
    return (len({f[:len(f) - len(o)] if f.endswith(o) else None for o, f in pairs} - {None}) == 1 and all(f.endswith(o) for o, f in pairs)
            or len({o[:len(o) - len(f)] if o.endswith(f) else None for o, f in pairs} - {None}) == 1 and all(o.endswith(f) for o, f in pairs))


def _fragments(doc: _Lines, edit: Edit) -> list[_Place]:
    """A part of a line, or a sentence that the file wraps. A blank line is never inside it."""
    head, tail = _indent(edit.old), edit.old[len(edit.old.rstrip()):]
    if not edit.new.startswith(head) or not edit.new.endswith(tail) or len(edit.new) < len(head) + len(tail):
        return []
    old, new = edit.old.strip(), edit.new[len(head):len(edit.new) - len(tail)]
    folded, words = _FoldedText(doc.text), _fold(old).split()
    pattern = r"(?:[ \t]+|[ \t]*\n[ \t]*)".join(re.escape(word) for word in words)
    pattern = (r"(?<!\w)" if re.match(r"\w", words[0]) else "") + pattern + (r"(?!\w)" if re.search(r"\w\Z", words[-1]) else "")
    found = []
    for m in re.finditer(pattern, folded.text):
        start, end = folded.real(m.start()), folded.real(m.end())
        if start is not None and end is not None:
            text = _keep_typography(old, new, doc.text[start:end])
            found.append(_Place(start, end, lambda start=start, end=end, text=text: [(start, end, text)]))
    return found


# ── choosing the place ───────────────────────────────────────────────────────

def _regions(doc: _Lines, anchors: Sequence[str]) -> list[tuple[int, int]]:
    """Where to look, nearest first, below the ``@@`` lines: in the block the last one opens,
    then in the rest of the file."""
    low, high = 0, len(doc.lines)
    regions = [(low, high)]
    for depth_of, anchor in enumerate(anchors, 1):
        want = " ".join(_fold(anchor).split())
        keys = [" ".join(_fold(line).split()) for line in doc.lines[low:high]]
        found = [i for i, key in enumerate(keys) if key == want] or [
            i for i, key in enumerate(keys) if key.startswith(want) and not re.match(r"\w\w", key[len(want) - 1:])]
        if not found:
            shown = "".join(c for c in anchor if c.isprintable())[:120]
            raise PatchRefused("patch_not_found", f"No line {shown!r} is there, so the change below that @@ line has no place. "
                                                  "Copy the line from the file, or send @@ alone.")
        if len(found) > 1:          # which one is meant shows only when the change fits below one of them
            regions = [(low + found[0], high)]
            low += found[0]
            continue
        low += found[0]
        depth = len(_indent(doc.lines[low]))
        # A block goes on while its lines are deeper than the one that opens it.
        end = next((i for i in range(low + 1, high) if doc.lines[i].strip() and len(_indent(doc.lines[i])) <= depth), high)
        regions = [(low, end), (low, high)]
        if end > low + 1 and depth_of < len(anchors):
            high = end
    return regions


def _numbers(lines: Sequence[int]) -> str:
    shown = [str(n) for n in lines[:8]]
    if len(lines) > 8:
        return ", ".join(shown) + f" and {len(lines) - 8} more"
    return " and ".join([", ".join(shown[:-1]), shown[-1]]) if len(shown) > 1 else shown[0]


def _closest(doc: _Lines, edit: Edit) -> str:
    """Where most lines of *old* stand, for the model to read again. Positions only: no text of
    the file goes into a refusal."""
    wanted = [" ".join(_fold(x).split()) for x in edit.old.split("\n")]
    keys = [" ".join(_fold(x).split()) for x in doc.lines]
    places: dict[str, list[int]] = {}
    for i, key in enumerate(keys):
        places.setdefault(key, []).append(i)
    votes: Counter[int] = Counter()
    for j, want in enumerate(wanted[:MAX_LOOSE_LINES]):
        if want and len(places.get(want, ())) <= 50:
            votes.update(i - j for i in places.get(want, ()))
    if not votes:
        return ""
    at, hits = votes.most_common(1)[0]
    if hits * 2 < sum(1 for want in wanted if want):
        return ""
    differs = next((i for i, want in enumerate(wanted) if want and not (0 <= at + i < len(keys) and keys[at + i] == want)), None)
    return f" The closest text begins at line {max(at, 0) + 1}" + (
        f" and differs from line {at + differs + 1} on." if differs is not None and 0 <= at + differs < len(keys) else ".")


def _choose(doc: _Lines, edit: Edit, *, exact_only: bool) -> tuple[str, list[_Place]]:
    regions = _regions(doc, edit.anchors)
    readings = [(name, places) for name, places in _readings(doc, edit, exact_only=exact_only) if places] if len(regions) > 1 else None
    for low, high in regions:
        first, last = doc.start(low), doc.start(high)
        for name, places in readings if readings is not None else _readings(doc, edit, exact_only=exact_only):
            here = [p for p in places if first <= p.start and p.end <= last]
            if not here:
                continue
            if edit.replace_all:
                apart: list[_Place] = []
                for place in here:
                    if not apart or place.start >= apart[-1].end:
                        apart.append(place)
                return name, apart
            if len(here) > 1 and edit.at_end and here[-1].end == len(doc.text):
                here = here[-1:]
            if len(here) > 1:
                loosely = f" {STRATEGIES[name]}" if STRATEGIES[name] else ""
                way = ("Add unchanged lines around it, or an @@ line that names the function or section above it." if edit.whole_lines
                       else "Add the lines around it to old_text, or set replace_all to change every one.")
                raise PatchRefused("ambiguous_patch", f"The text to change stands in {len(here)}{' or more' if len(here) >= MAX_COUNTED else ''} places{loosely}: "
                                                      f"lines {_numbers([doc.number(p.start) for p in here])}. {way}")
            return name, here
    if exact_only:
        raise PatchRefused("patch_not_found", "")
    if "\\n" in edit.old and "\n" not in edit.old.strip():
        raise PatchRefused("patch_not_found", "The text to change is not in the file. It has \\n written as a backslash and an n; "
                                              "send real line breaks, in the new text too.")
    raise PatchRefused("patch_not_found", "The text to change is not in the file." + _closest(doc, edit)
                       + " Read the file again and copy the text from it.")


def _apply_one(current: str, edit: Edit, *, exact_only: bool = False) -> tuple[str, str, list[tuple[int, int]], list[int]]:
    if edit.old == edit.new:
        raise PatchRefused("patch_changes_nothing", "The new text is the same as the old one.")
    if not edit.old.strip():
        raise PatchRefused("bad_patch", "The text to change is only blank space, which does not say where. Add text beside it.")
    if "\r\n" in edit.old and not edit.whole_lines and edit.old in current:
        # Windows line ends in both: the text is taken as it stands, line ends included.
        doc, breaks = _Lines(current), []
        plain = edit
    else:
        # Compared with \n line ends; what is written gets the line ends of its surroundings.
        plain = Edit(edit.old.replace("\r\n", "\n"), edit.new.replace("\r\n", "\n"), edit.replace_all, edit.whole_lines,
                     edit.anchors, edit.at_end)
        breaks = [m.start() - i for i, m in enumerate(re.finditer("\r\n", current))]
        doc = _Lines(current.replace("\r\n", "\n"))
    name, places = _choose(doc, plain, exact_only=exact_only)

    def real(at: int) -> int:
        return at + bisect_left(breaks, at)

    def line_end(at: int) -> str:
        if not breaks:
            return "\n"
        nearest = doc.text.find("\n", at)
        if nearest < 0:
            nearest = doc.text.rfind("\n")
        i = bisect_left(breaks, nearest)
        return "\r\n" if i < len(breaks) and breaks[i] == nearest else "\n"

    out, done, deepened = [], 0, []
    for place in places:
        for start, end, text in place.splices():
            if name == "exact" and not plain.whole_lines and text != plain.new:
                deepened.append(doc.number(start))
            was = doc.text[start:end]
            head = next((i for i, (a, b) in enumerate(zip(was, text, strict=False)) if a != b), min(len(was), len(text)))
            was, text, start = was[head:], text[head:], start + head
            tail = next((i for i, (a, b) in enumerate(zip(reversed(was), reversed(text), strict=False)) if a != b), min(len(was), len(text)))
            end, text = end - tail, text[:len(text) - tail]
            out += [current[done:real(start)], text.replace("\n", line_end(start)) if breaks else text]
            done = real(end)
    lines = [(doc.number(p.start), doc.number(max(p.start, p.end - 1))) for p in places]
    return "".join(out) + current[done:], name, lines, deepened


def apply_edits(original: str, edits: Sequence[Edit]) -> Applied:
    """*original* with every edit made, one after the other, or :class:`PatchRefused`."""
    mark = _BOM if original.startswith(_BOM) else ""
    result = Applied(original[len(mark):])
    for i, edit in enumerate(edits, 1):
        try:
            result.text, name, lines, deepened = _apply_one(result.text, edit)
        except PatchRefused as exc:
            if len(edits) == 1:
                raise
            raise PatchRefused(str(exc), f"Change {i} of {len(edits)}: {exc.detail} None of the changes was made.") from None
        result.replacements += len(lines)
        result.strategies.append(name)
        result.lines += lines
        result.deepened += deepened
    result.text = mark + result.text
    if result.text == original:
        raise PatchRefused("patch_changes_nothing", "The file already reads as the edit would leave it.")
    return result


def depth_note(applied: Applied) -> str:
    """What an exact edit does not show by itself, or ``""``."""
    at = applied.deepened
    return f"The new lines below the first one take the indentation of line {_numbers(at)}." if at else ""


#: Characters of the file times lines of the edit: more than this is not looked through early.
_MAX_EARLY_WORK = 500_000_000


def refuse_repeated(original: str, edits: Sequence[Edit]) -> None:
    """Raise ``ambiguous_patch`` when the exact text of an edit stands in several places. The cheap
    part of :func:`apply_edits`, for a look before anyone is asked: any other doubt waits for it,
    and so does an edit that is slow to look for."""
    if len(original) * sum(20 + edit.old.count("\n") for edit in edits) > _MAX_EARLY_WORK:
        return
    current = original.removeprefix(_BOM)
    for i, edit in enumerate(edits, 1):
        if edit.replace_all or edit.anchors:
            return
        try:
            current = _apply_one(current, edit, exact_only=True)[0]
        except PatchRefused as exc:
            if str(exc) != "ambiguous_patch":
                return
            raise PatchRefused(str(exc), (f"Change {i} of {len(edits)}: " if len(edits) > 1 else "") + exc.detail) from None


__all__ = ["Applied", "Edit", "PatchRefused", "STRATEGIES", "apply_edits", "depth_note", "refuse_repeated", "split_lines"]
