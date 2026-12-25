"""What of a conversation is still in front of the model (H646).

"The agent feels dumber" after a long conversation has one common cause: a detail it was told is
in none of the text it reads any more. This module finds such details and checks them, without a
model and without keeping text:

* :func:`details` — the parts of a message that can be checked word for word: links, files,
  identifiers, dates, numbers and names. An opinion or a plan holds no such part and is not counted.
* :class:`View` — the words of one request, as keyed marks. The key is made when the hub starts and
  leaves it nowhere, so a view cannot be read back and says nothing outside this process.
* :func:`retention` — how many details of some messages a text or a view still has. Counts only.
* :func:`fact_lines` — the sentences the fixed digest of a compaction keeps for such details.

A detail counts as kept when its words stand next to each other in what the model reads. That is a
check of words, not of meaning: a summary that says "two" where the message said "2" lost it here.
"""

from __future__ import annotations

import hashlib
import os
import re
from array import array
from bisect import bisect_left
from collections.abc import Iterable, Mapping
from typing import Any

#: The kinds of detail, the most telling first: each part of a text counts once, for the first that takes it.
KINDS = ("links", "files", "dates", "identifiers", "numbers", "names")
_WEIGHT = {"links": 3, "files": 3, "identifiers": 3, "dates": 2, "numbers": 2, "names": 1}

#: Bounds for one look, so an enormous message costs what a long one does.
MAX_TEXT_CHARS = 1_000_000
MAX_MESSAGE_CHARS = 60_000
MAX_DETAILS = 5_000
MAX_WORDS = 200_000

_MONTHS = ("jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|ian|mai|iun|iul|noi|"
           "january|february|march|april|june|july|august|september|october|november|december|"
           "ianuarie|februarie|martie|aprilie|iunie|iulie|septembrie|octombrie|noiembrie|decembrie")
_UNIT = (r"(?:\s?(?:%|€|\$|£|°C?|km|kg|cm|mm|ml|kWh|MB|GB|TB|kB|ms|min|h|eur|euro|ron|lei|usd|gbp|"
         r"hours?|days?|weeks?|months?|years?|ore|zile))?")
_PATTERNS = (
    ("links", re.compile(r"\bhttps?://[^\s<>\"'\])]+", re.I)),
    ("files", re.compile(r"(?<![\w/\\])(?:[A-Za-z]:\\|~?/|\.{1,2}/)[\w.\-]++(?:[/\\][\w.\-]++)*+"
                         r"|(?<![\w.\-/])\w[\w\-]{0,80}(?:/[\w\-]{1,80}){0,12}\.(?:[a-z]{2,4}\d?|[ch]|7z)\b(?!\.\w)")),
    ("dates", re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[:.]\d{2}\s?(?:am|pm)\b|\b\d{1,2}:\d{2}\b"
                         rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s(?:{_MONTHS})\b|\b(?:{_MONTHS})\s\d{{1,2}}\b"
                         r"|\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b", re.I)),
    ("identifiers", re.compile(r"(?<![\w\-])[A-Za-z0-9]++(?:[_\-][A-Za-z0-9]++)*+")),
    ("numbers", re.compile(rf"(?<![\w.,])[+\-]?(?:€|\$|£)?\d+(?:[.,]\d+)*{_UNIT}(?!\w)", re.I)),
)
_WORD = re.compile(r"[^\W\d_][\w'’\-]*")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_MASKED = re.compile(r"\[REDACTED[^\]\n]{0,80}\]")
_EDGE = " \t\r\n.,;:!?()[]{}<>\"'`“”„‘’«»*_|\\"

_KEY = os.urandom(16)


def _mark(text: str) -> int:
    return int.from_bytes(hashlib.blake2b(text.encode("utf-8", "replace"), digest_size=8, key=_KEY).digest(), "big")


def _pieces(text: str) -> list[str]:
    """The words of *text* in one spelling: no case, no punctuation at the edges."""
    return [word for raw in text.split() if (word := raw.strip(_EDGE).casefold())]


def _names(text: str) -> Iterable[str]:
    """Words with a capital letter that is not there because a sentence starts, and runs of them."""
    run: list[str] = []
    opens = True            # whether the next word starts a sentence
    first = False           # whether the run's first word did
    at = 0
    for match in _WORD.finditer(text):
        gap = text[at:match.start()]
        at = match.end()
        if any(mark in gap for mark in ".!?:\n\"“„•#") or not run and gap.strip(" ,;'’-"):
            opens = opens or any(mark in gap for mark in ".!?:\n\"“„•#")
        word = match.group()
        joined = gap == " "
        if run and not (joined and word[0].isupper()):
            if len(run) > 1 or not first:
                yield " ".join(run)
            run = []
        if word[0].isupper() and len(word) > 1:
            if not run:
                first = opens
            run.append(word)
        opens = False
    if run and (len(run) > 1 or not first):
        yield " ".join(run)


def details(text: Any) -> dict[str, str]:
    """``{detail in one spelling: kind}`` of *text*, in the order of :data:`KINDS`."""
    rest = _MASKED.sub(" ", str(text or "")[:MAX_MESSAGE_CHARS])
    found: dict[str, str] = {}

    def keep(kind: str, value: str) -> None:
        key = " ".join(_pieces(value))
        # A digit alone is the number of a list as often as a fact.
        if len(key) > 1 and len(found) < MAX_DETAILS:
            found.setdefault(key, kind)

    for kind, pattern in _PATTERNS:
        def take(match, kind=kind):
            value = match.group()
            if kind == "identifiers" and not (any(map(str.isdigit, value)) and any(map(str.isalpha, value))):
                return value            # a plain word, or a number for the next pattern
            keep(kind, value)
            return " ·" + value[len(value.rstrip(_EDGE)):] + " "
        rest = pattern.sub(take, rest)
    for name in _names(rest):
        keep("names", name)
    return found


class View:
    """The words of what a model was given, as marks: enough to ask whether a detail is there."""

    __slots__ = ("_marks", "whole")

    def __init__(self, text: str) -> None:
        text = str(text or "")
        words = _pieces(text[:MAX_TEXT_CHARS])
        #: False when the text was longer than what is looked at: a missing detail may be in the rest.
        self.whole = len(text) <= MAX_TEXT_CHARS and len(words) <= MAX_WORDS
        words = words[:MAX_WORDS]
        marks = {_mark(word) for word in words}
        marks.update(_mark(f"{one} {two}") for one, two in zip(words, words[1:], strict=False))
        self._marks = array("Q", sorted(marks))

    def __repr__(self) -> str:
        return f"<View of {len(self._marks)} marks>"

    def _has(self, text: str) -> bool:
        mark = _mark(text)
        at = bisect_left(self._marks, mark)
        return at < len(self._marks) and self._marks[at] == mark

    def holds(self, detail: str) -> bool:
        words = detail.split(" ")
        if len(words) == 1:
            return self._has(detail)
        return all(self._has(f"{one} {two}") for one, two in zip(words, words[1:], strict=False))


def _count(found: Mapping[str, str], view: View) -> dict:
    kinds: dict[str, list[int]] = {}
    for detail, kind in found.items():
        row = kinds.setdefault(kind, [0, 0])
        row[0] += 1
        row[1] += view.holds(detail)
    return {"details": sum(row[0] for row in kinds.values()), "kept": sum(row[1] for row in kinds.values()),
            "kinds": {kind: {"details": kinds[kind][0], "kept": kinds[kind][1]} for kind in KINDS if kind in kinds}}


def retention(rows: Iterable[Mapping[str, Any]], view: View | str) -> dict:
    """How many details of the messages *rows* the *view* still has, in all and in the replies that
    used a tool (their text is what is left of a tool's result in a saved conversation)."""
    if not isinstance(view, View):
        view = View(view)
    everything: dict[str, str] = {}
    from_tools: dict[str, str] = {}
    for row in rows:
        found = details(row.get("content"))
        for detail, kind in found.items():
            if len(everything) < MAX_DETAILS:
                everything.setdefault(detail, kind)
                if row.get("tools"):
                    from_tools.setdefault(detail, kind)
    counted = _count(everything, view)
    tools = _count(from_tools, view)
    return {**counted, "tool_details": tools["details"], "tool_kept": tools["kept"]}


def fact_lines(rows: Iterable[Mapping[str, Any]], shown: str, room: int, line_chars: int) -> list[str]:
    """Sentences of *rows* for the details *shown* does not have, in the order they were said,
    within *room* bytes. The ones that hold the most details for their length come first."""
    have = View(shown)
    offers = []
    for at, row in enumerate(rows):
        text = str(row.get("content") or "")
        tools = [str(name) for name in row.get("tools") or ()][:3]
        who = str(row.get("agent_id") or row.get("role") or "")
        label = "" if row.get("synthetic_summary") else f"{who}{f' (used {', '.join(tools)})' if tools else ''}: "
        for part, sentence in enumerate(_SENTENCE.split(text)):
            sentence = sentence.strip()
            missing = {detail: kind for detail, kind in details(sentence).items() if not have.holds(detail)}
            if not missing:
                continue
            clean = sentence[2:] if not label and sentence.startswith("- ") else sentence
            line = f"- {label}{_around(clean, missing, line_chars)}"
            worth = sum(_WEIGHT[kind] for kind in missing.values()) / (len(line) + 40)
            offers.append((worth, (at, part), line, missing))
    offers.sort(key=lambda offer: (-offer[0], offer[1]))
    said: set[str] = set()
    kept = []
    for _worth, place, line, missing in offers:
        cost = len(line.encode("utf-8")) + 1
        fresh = [detail for detail in missing if detail not in said]
        if not fresh or cost > room:
            continue
        there = View(line)
        got = [detail for detail in fresh if there.holds(detail)]
        if got:
            room -= cost
            said.update(got)
            kept.append((place, line))
    return [line for _place, line in sorted(kept)]


def _around(sentence: str, missing: Mapping[str, str], limit: int) -> str:
    """*sentence*, or the *limit* characters of it around its first detail, cut between words."""
    if len(sentence) <= limit:
        return sentence
    low = sentence.casefold()
    places = [place for detail in missing if (place := low.find(detail.split(" ")[0])) >= 0]
    start = max(0, min(places, default=0) - limit // 4)
    start = sentence.find(" ", start) + 1 if start else 0
    piece = sentence[start:start + limit]
    if start + limit < len(sentence) and " " in piece:
        piece = piece.rsplit(" ", 1)[0]
    return f"{'… ' if start else ''}{piece}{' …' if start + len(piece) < len(sentence) else ''}"


# ── the report of one conversation ───────────────────────────────────────────────

NO_REQUEST = ("Nothing was sent to a model in this conversation since Nerva started, so there is nothing to compare "
              "yet. Write a message here and look again.")


def report(sid: str, turns: list[dict], *, window: int, compressing: bool, engine: str, older: str) -> dict:
    """:func:`_report` with ``lines``, the same in the words ``/context`` and the meter page show."""
    found = _report(sid, turns, window=window, compressing=compressing, engine=engine, older=older)
    return {**found, "lines": _lines(found)}


def _report(sid: str, turns: list[dict], *, window: int, compressing: bool, engine: str, older: str) -> dict:
    """What the last request of this conversation still had of it, how much of that request began
    like the one before, and what to do when something is missing. Numbers and the hub's own
    sentences; no text of the conversation, and no name of a detail."""
    from . import prompt_prefix

    request = prompt_prefix.last_request(sid)
    side = prompt_prefix.last_side(sid)
    if request is None or request.view is None:
        return {"compared": None, "request": None, "tool_results": None, "side_question": side or None,
                "says": NO_REQUEST}
    sent = [row for row in turns if _said_before(row, request.at)]
    rows = [row for row in sent if row.get("agent_id") != "commands"]
    counted = retention(rows, request.view)
    compared = {**counted, "messages": len(rows), "whole_request": request.view.whole}
    folds = prompt_prefix.last_folds(sid)
    return {"compared": compared,
            "request": {**request.result, "provider_tokens": request.prompt_tokens, "cached_tokens": request.cached},
            "tool_results": folds or None, "side_question": side or None,
            "says": _says(compared, older_messages=len(sent) - window, as_built=request.parts[-1][0] != "text",
                          window=window, compressing=compressing, engine=engine, older=older)}


def _said_before(row: Mapping[str, Any], at: float) -> bool:
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(row.get("timestamp"))).timestamp() <= at
    except ValueError:
        return True


def _says(compared: Mapping[str, Any], *, older_messages: int, as_built: bool, window: int, compressing: bool,
          engine: str, older: str) -> str:
    gone = compared["details"] - compared["kept"]
    if not compared["details"]:
        return "No name, number, date, file or link was said here, so there is nothing to check word for word."
    if gone <= 0:
        return "Every name, number, date, file and link said here was in the last request."
    if not compared["whole_request"]:
        return "The last request was too long to check whole, so some of what is missing may have been in it."
    if not as_built:
        return ("The last request did not hold the conversation as a local model gets it: a cloud model gets your "
                "message, and earlier ones only where you choose to send them along.")
    parts = []
    if older_messages > 0 and engine != "matching":
        parts.append(f"The latest {window} messages go with a request and {older_messages} older "
                     f"{'one does' if older_messages == 1 else 'ones do'} not: raise Context window (turns) in Settings, "
                     "Memory")
    if compressing:
        parts.append(f"{'when' if parts else 'When'} what goes is over the Context compression budget (tokens) in "
                     f"Settings, Memory, older messages {older}: a larger budget keeps more of them word for word")
    if not parts:
        parts.append("They were masked, or changed on their way to the model")
    return "; ".join(parts) + ". The saved conversation has everything: name a detail in your message to bring it back."


def _lines(quality: Mapping[str, Any]) -> list[str]:
    compared, request = quality.get("compared"), quality.get("request")
    side = [side_line(quality["side_question"])] if quality.get("side_question") else []
    if not compared or not request:
        return [f"Earlier details: {quality['says']}", *side]
    tools = (f", {compared['tool_kept']} of {compared['tool_details']} of those from replies that used a tool"
             if compared["tool_details"] else "")
    count = f"{compared['kept']} of {compared['details']} names, numbers, dates, files and links said here were in the " \
            f"last request{tools}."
    said = [*([count] if compared["details"] else []),
            *([quality["says"]] if compared["kept"] < compared["details"] or not compared["details"] else [])]
    out = [f"Earlier details: {' '.join(said)}",
           f"Prompt reuse: about {request['same_tokens']:,} of {request['prompt_tokens']:,} tokens began like the "
           f"request before. {request['says']}"]
    if request.get("provider_tokens"):
        cached = request.get("cached_tokens")
        said = "did not say what it had in its cache" if cached is None else f"had {cached:,} of them in its cache"
        out.append(f"The model's server counted {request['provider_tokens']:,} tokens and {said}.")
    if folds := quality.get("tool_results"):
        out.append(f"Tool results: {folds['folded']} shortened while the last message was worked on, "
                   f"{folds['readable']} of them with the way to read the whole one again.")
    return [*out, *side]


def side_line(side: Mapping[str, Any]) -> str:
    """What the last ``/btw`` shared with the conversation's own request."""
    how = "as a continuation" if side["mode"] == "continued" else "as a transcript"
    line = (f"Last side question: asked {how} ({side['says']}); about {side['same_tokens']:,} of its "
            f"{side['prompt_tokens']:,} tokens began like the last request")
    if other := side.get("as_transcript"):
        line += f", against {other['same_tokens']:,} of {other['prompt_tokens']:,} as a transcript"
    if side.get("cached_tokens") is not None:
        line += f"; the model's server had {side['cached_tokens']:,} in its cache"
    return line + "."
