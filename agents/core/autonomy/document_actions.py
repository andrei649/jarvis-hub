"""Suggest the tasks a document sets, each with the sentence it comes from.

The document counterpart of :func:`transcript_watcher.preview_meeting`: a policy memo is
written in paragraphs, so its text is cut into sentences and an obligation counts wherever
it stands in one ("By 5 March all team leads must ...", "angajații trebuie să ..."). It only
suggests, for a person to review: nothing here reaches the task queue, and the automatic
meeting ingestion keeps its own, stricter rules.

Input is untrusted. Every pattern below is linear on it.
"""

from __future__ import annotations

import re
import unicodedata

from .transcript_watcher import _MAX_ITEMS

# A line that starts a block of its own: a bullet, a numbered clause, a heading, a table row
# or a memo header field. What `marker` matched is not part of the sentence.
_BLOCK_START = re.compile(
    r"[ \t]*(?:"
    r"(?P<marker>[-*•▪◦–—][ \t]+(?:\[[ xX]?\][ \t]*)?|#{1,6}[ \t]+|\|[ \t]*"
    r"|\(?(?:\d{1,3}(?:\.\d{1,3}){0,4}|[A-Za-z]|[ivxIVX]{1,5})[.)][ \t]+|\d{1,3}(?:\.\d{1,3}){1,4}[ \t]+)"
    r"|(?=(?:To|From|Cc|Date|Subject|Re|Ref|Către|Catre|De la|Data|Subiect)[ \t]*:))"
)
# One look per run of end marks, whatever its length.
_SENTENCE_END = re.compile(r"""(?<![.!?…])[.!?…]++["'”’»)\]]*+(?=\s)""")
_LAST_WORD = re.compile(r"(?:(\w[\w.-]{0,20}) )?\(?(\w[\w.]{0,12})$")
_ABBREVIATED = {"mr", "mrs", "ms", "dr", "prof", "st", "dl", "dna", "ing", "av", "e.g", "i.e", "cf", "vs", "approx", "ex"}
_ABBREVIATED_BEFORE_NUMBER = {"no", "nr", "ext", "tel", "art", "alin", "lit", "pct", "fig", "sec", "cap", "p", "pag", "pp", "par"}
_LETTER_IS_A_NAME = {"group", "plan", "category", "class", "appendix", "annex", "schedule", "section", "type", "level",
                     "grade", "part", "option", "site", "building", "grupa", "planul", "categoria", "clasa", "anexa",
                     "tipul", "nivelul", "partea", "opțiunea", "varianta", "secțiunea"}

_ADVERBS = r"(?:(?!not\b|no\b|never\b)\w+ ){0,2}"
_OBLIGATION = re.compile(
    r"""(?<!\ba )(?<![-"'“”‘„])\bmust\b(?!["'”’-])(?! have been\b)"""
    r"""|(?<![-"'“”‘„])\bshall\b(?!["'”’-])(?! (?:be deemed to )?(?:mean|have the meaning)\b)"""
    # "nu trebuie" stays in: a policy says it for "must not" more often than for "need not".
    r"|(?<!\bcum )\btrebuie\b|\b(?:va|vor) trebui\b"
    r"|(?<!\bnu )\b(?:este|e|sunt) (?:\w+ )?obliga(?:t|tă|ta|ți|ţi|ti|te) s[ăa]\b"
    r"|(?<!\bnu )(?<!\bn-)\b(?:are|au) (?:\w+ )?obliga[țţt]ia\b"
    r"|(?<!\bnu )\beste obligatoriu(?: ca)? ",
    re.IGNORECASE,
)
_REQUIRED = re.compile(rf"\b(?:is|are|be) {_ADVERBS}required (?:to|that)\b", re.IGNORECASE)
_NOBODY = re.compile(r"(?:^|[,;:] )(?:no|none|nobody|neither)\b[^,;:]*$", re.IGNORECASE)
_ASKS = re.compile(r"(?:what|who|whom|why|how|cine|ce|cum|de ce)\b", re.IGNORECASE)


def _sets_a_task(sentence: str) -> bool:
    if sentence.endswith("?") or (_ASKS.match(sentence) and sentence[-1] not in ".!;:"):
        return False                                    # a question, or the heading above the rules
    if _OBLIGATION.search(sentence):
        return True
    required = _REQUIRED.search(sentence)
    # "No visitor is required to ..." relieves people of it.
    return bool(required) and not _NOBODY.search(sentence[max(0, required.start() - 200):required.start()])


def _lines(text: str):
    """``(start, end, line number, page)`` of each line; a form feed ends a page, not a line."""
    number = page = 1
    for match in re.finditer(r"([^\r\n\f]*)(\r\n|\r|\n|\f|\Z)", text):
        yield match.start(1), match.end(1), number, page
        if match[2] == "\f":
            page += 1
        elif match[2]:
            number += 1


def _marker_kind(opening: re.Match | None) -> str:
    """What sort of list mark opened the block ("1.", "a)", "-"), or "" for running text."""
    mark = (opening["marker"] or "").split() if opening else []
    return re.sub(r"[A-Za-z]+", "a", re.sub(r"\d+", "1", mark[0])) if mark else ""


def _blocks(text: str):
    """Runs of lines that belong together: ``(start, end, line number, page, list mark)``."""
    lines = [line for line in _lines(text) if text[line[0]:line[1]].strip()]
    # How long a full line is here; text with one line per paragraph says nothing about it.
    longest = max((end - start for start, end, *_ in lines), default=0)
    width = max(60, min(100, longest))
    first = last = None                                 # first and last line of the block being read
    title = False                                       # whether `last` could be a title
    mark = ""
    for start, end, number, page in lines:
        line = text[start:end]
        opening = _BLOCK_START.match(line)
        before = text[last[0]:last[1]].rstrip() if last else ""
        runs_on = len(before) > 0.6 * width and before[-1] not in ".!?:;"      # as a wrapped line does
        if opening and runs_on and not mark and line.lstrip()[0].isdigit() and number == last[2] + 1:
            opening = None                              # "... as set out in section / 3.2 of the handbook"
        start += opening.end() if opening else len(line) - len(line.lstrip())
        if start >= end:                                # a bullet with nothing after it
            continue
        here = (start, end, number, page)
        if last:
            if number - last[2] > 1 or page != last[3]:  # a sentence may run on over a page break
                new = before[-1] in ".!?:;" or not (text[start].islower() or (page != last[3] and runs_on))
            else:
                word = text[start:min(end, start + 40)].split(None, 1)[0]
                new = title and text[start].isupper() and before[-1] not in ".!?:;,…" \
                    and len(before) + 1 + len(word) <= 0.6 * width \
                    and (not _sets_a_task(_flat(before)) or _sets_a_task(_flat(text[start:end])))   # a cut rule
                if mark and before[-1] in ".!?;" and text[start].isupper():     # the text after a list
                    new = not _abbreviated(text, last[0], last[0] + len(before) - 1, text[start])
            if new or opening:
                yield first[0], last[1], first[2], first[3], mark
                first = None
            title = first is None or before[-1] in ".!?"
        else:
            title = True
        if first is None:
            first, mark = here, _marker_kind(opening)
        last = here
    if first:
        yield first[0], last[1], first[2], first[3], mark


def _abbreviated(text: str, start: int, dot: int, follows: str) -> bool:
    """Whether the full stop at *dot* belongs to "Dr.", "art. 5" or an initial, before *follows*."""
    word = _LAST_WORD.search(re.sub(r"\s", " ", text[max(start, dot - 40):dot]))
    if word is None:
        return False
    last = word[2].casefold()
    if last in _ABBREVIATED or (last in _ABBREVIATED_BEFORE_NUMBER and follows.isdigit()):
        return True
    return len(last) == 1 and word[2].isupper() and (word[1] or "").casefold() not in _LETTER_IS_A_NAME


def _ends_here(text: str, start: int, mark: re.Match, end: int) -> bool:
    follows = mark.end()
    while follows < end and text[follows].isspace():
        follows += 1
    if follows >= end:
        return True
    return not text[follows].islower() and not (
        mark[0] == "." and _abbreviated(text, start, mark.start(), text[follows]))


def _sentences(text: str):
    """``(start, end, line number, page)`` of each sentence, as it stands in *text*."""
    stem, stem_mark, list_mark = None, "", ""           # "Managers must:" and the list under it
    for start, end, line, page, mark in _blocks(text):
        if stem:
            if mark and mark != stem_mark and mark == (list_mark or mark) and not _sets_a_task(_flat(text[start:end])):
                stem, list_mark = (stem[0], end, *stem[2:]), mark
                continue
            yield stem
            stem, list_mark = None, ""
        at = start
        stops = [found.end() for found in _SENTENCE_END.finditer(text, start, end)
                 if _ends_here(text, start, found, end)]
        for stop in [*stops, end]:
            begin = at
            while begin < stop and text[begin].isspace():
                begin += 1
            line, page = line + _line_breaks(text, at, begin), page + text.count("\f", at, begin)
            quote = text[begin:stop].rstrip()
            if quote:
                found = (begin, begin + len(quote), line, page)
                if stop == end and quote.endswith(":") and _sets_a_task(_flat(quote)):
                    stem, stem_mark = found, mark
                else:
                    yield found
            line, page, at = line + _line_breaks(text, begin, stop), page + text.count("\f", begin, stop), stop
    if stem:
        yield stem


def _line_breaks(text: str, start: int, end: int) -> int:
    part = text[start:end]
    return part.count("\n") + part.count("\r") - part.count("\r\n")


def _flat(quote: str) -> str:
    return unicodedata.normalize("NFC", re.sub(r"\s+", " ", quote)).strip()


def preview_document(text: str) -> dict:
    """Tasks a document's text sets, in the shape of ``preview_meeting``.

    ``quote`` is the sentence exactly as it stands in *text*, line breaks included. ``text``
    is the same sentence on one line: who, by when and under what condition can stand anywhere
    in it, so nothing is cut and no owner is guessed. ``page`` counts form feeds, the page mark
    of text extracted from a PDF, and is None for a text without them.
    """
    from ..security.quarantine import detect_injection_normalized

    paged = "\f" in text
    items: list[dict] = []
    seen: set[str] = set()
    truncated = False
    for start, end, line, page in _sentences(text):
        quote = text[start:end]
        task = _flat(quote)
        if task.casefold() in seen or not _sets_a_task(task):
            continue
        if len(items) == _MAX_ITEMS:
            truncated = True
            break
        seen.add(task.casefold())
        items.append({"kind": "action", "text": task, "assignee": "", "line": line,
                      "page": page if paged else None, "quote": quote})
    return {"ok": True, "items": items, "truncated": truncated,
            "suspicious": bool(detect_injection_normalized(text))}
