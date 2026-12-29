"""
incremental.py — H12.6 Incremental KG updates (per-turn, not just nightly).

Lightweight, offline triple extraction so facts stated in a conversation land in
the knowledge graph *within the same session*, instead of waiting for the nightly
consolidation pass (H5.15). Extracted (subject, predicate, object) triples are
written to the live KnowledgeGraph (entities + relations) and, when available,
to the bi-temporal store (H14.1) so contradictions invalidate cleanly.

Extraction is deliberately conservative (a handful of high-precision patterns) —
the nightly LLM pass remains the high-recall path.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable, Iterator
from typing import Optional

logger = logging.getLogger("jarvis.memory.incremental")

# a proper noun (1–2 capitalized words, "St. Gallen" included)
_PN = r"(?:(?:St|Mt|Ft)\. )?[A-Z][\w-]+(?:\s+[A-Z][\w-]+)?"
_ART = r"(?:a |an |the )?"

# (compiled pattern, predicate or None→use group2 as predicate, object group index)
_PATTERNS: list[tuple[re.Pattern, Optional[str]]] = [
    # "Andrei's daughter is Cosmina" → (Andrei, daughter, Cosmina)
    # Present tense only: "Dana's boss was Radu" says nothing about now, nor when it ended.
    (re.compile(rf"({_PN})'s (\w+) (?:is|are) {_ART}({_PN})"), None),
    # "Andrei lives in Cluj" / "moved to Cluj"
    (re.compile(rf"({_PN}) (?:lives? in|moved to) {_ART}({_PN})"), "lives_in"),
    (re.compile(rf"({_PN}) works? (?:at|for) {_ART}({_PN})"), "works_at"),
    (re.compile(rf"({_PN}) (?:drives?|owns?|uses?|likes?|knows?) {_ART}({_PN})"), "related_to"),
    # copula: "Hephaestus is a server" → (Hephaestus, is_a, server)
    (re.compile(rf"({_PN}) is {_ART}(\w+)"), "is_a"),
]

# Words that should never be treated as a subject/object on their own.
_STOP = {"I", "He", "She", "It", "We", "They", "The", "This", "That", "There",
         "But", "And", "If", "When", "What", "Who"}


# "Dana is not…", "Dana is from…": the word after the copula is no kind of thing.
_NOT_A_KIND = {"not", "no", "never", "in", "at", "on", "from", "to", "with", "going", "also",
               "now", "very", "really", "just", "still", "already", "about", "here", "there"}


# "Moved to" tells of the past. It says where someone lives now only when the rest of the
# sentence is made of these words. There is no end to the ways of saying "long ago" ("in May
# 1999", "when she was six", "before Cluj"), so anything else leaves the time unclear.
_RECENT_WORDS = """
just now recently finally already today yesterday tonight this last week weekend month on
monday tuesday wednesday thursday friday saturday sunday has have
yes no ok okay so well hi hello hey please note remember fyi btw by the way actually as i said told you that
for work a new job with her his their family
"""
_RECENT = frozenset(_RECENT_WORDS.split())
_WORD = re.compile(r"\w+(?:['’]\w+)*")

# A question, a condition or a guess states nothing: "did Dana live in Iasi", "if Dana lives in
# Iasi", "I don't think Dana lives in Iasi". One of these words before the name, in the same
# clause, tells.
_NOT_STATED = frozenset({
    "do", "does", "did", "dont", "doesnt", "didnt", "not", "never", "if", "whether", "unless", "maybe",
    "perhaps", "possibly", "suppose", "supposing", "imagine", "assume", "assuming", "pretend", "wish",
    "hope", "guess", "doubt"})
# So does one of these before a bare verb ("when will Radu work for Oracle")...
_MODAL = frozenset({"can", "could", "may", "might", "must", "shall", "should", "will", "would"})
_BARE = frozenset({"live", "work", "drive", "own", "use", "like", "know"})
# ...and one of these right before the name ("has Dana moved to Iasi").
_HAVE = frozenset({"have", "has", "had"})
_CLAUSE = re.compile(r"[,;:()–—]|\s-\s")

_STOP_MARK = re.compile(r"(?<![.!?])[.!?]+[\"'”’)\]]*(?=\s|$)|\n\s*\n")
_NEXT_WORD = re.compile(r"\s*[\"'“‘(\[]*(\w|$)")
_SHORT_FORM = re.compile(r"\b(?:st|mt|ft|dr|mr|mrs|ms|prof|vs)$", re.IGNORECASE)
_NEAR = 400                    # characters of a sentence read on each side of a statement


def _goes_on(mark: re.Match) -> bool:
    """Whether the sentence goes on after *mark*: an ellipsis, or the full stop of "St. Gallen"."""
    dots = mark.group().rstrip("\"'”’)]")
    return (len(dots) > 1 and not dots.strip(".")) or (
        dots == "." and _SHORT_FORM.search(mark.string[max(0, mark.start() - 8):mark.start()]) is not None)


def _sentences(text: str) -> Iterator[tuple[int, int]]:
    """Where the sentences of *text* start and end, as a reader counts them: at a ".", "!" or
    "?" before a capital letter, or at a blank line. A single line break ends none."""
    start = 0
    for mark in _STOP_MARK.finditer(text):
        if mark.group()[0] != "\n":
            after = _NEXT_WORD.match(text, mark.end())
            if after is None or (after[1] and not after[1].isupper()) or _goes_on(mark):
                continue
        yield start, mark.end()
        start = mark.end()
    yield start, len(text)


def _words(text: str) -> list[str]:
    return [word.casefold().replace("’", "'") for word in _WORD.findall(text)]


def _stated(m: re.Match, start: int, end: int) -> bool:
    """Whether the sentence *start*..*end* says *m*, and does not ask, suppose or deny it."""
    line = m.string.find("\n", m.end(), end)
    stops = _STOP_MARK.finditer(m.string, m.end(), end if line < 0 else line)
    stop = next((mark for mark in stops if not _goes_on(mark)), None)
    if stop is not None and "?" in stop.group():
        return False
    before, name = _words(_CLAUSE.split(m.string[start:m.start()])[-1]), _words(m.group(1))
    bare = _words(m.string[m.end(1):m.end()])[0] in _BARE
    # At the start of a sentence such a word looks like a first name: "Did Dana live in Iasi".
    # "Do Nguyen lives in Iasi" and "Will Pop lives in Iasi" are names.
    first = [word for word in name[:-1] if bare or word != "do"]
    if any(word in _NOT_STATED or word.endswith("n't") for word in before + first):
        return False
    return _HAVE.isdisjoint(before[-1:] + first) and not (bare and _MODAL.intersection(before + first))


def _maybe_past(m: re.Match, start: int, end: int) -> bool:
    """Whether the sentence *start*..*end* can put the move *m* in the past."""
    return " moved to " in " ".join(m.group(0).split()) and any(
        word not in _RECENT for word in _words(m.string[start:m.start()] + " " + m.string[m.end():end]))


def _clean(tok: str) -> str:
    # Collapse any run of whitespace (the proper-noun pattern spans \s+, so a line
    # break inside "Berlin\nParis" would otherwise become part of the stored name).
    return " ".join(tok.split()).strip(".,;:!?'\"")


def extract_triples(text: str) -> list[tuple[str, str, str]]:
    """Extract conservative (subject, predicate, object) triples from *text*."""
    return list(_statements(text))


def _statements(text: str) -> dict[tuple[str, str, str], bool]:
    """Each triple *text* states, and whether it may be about the past."""
    out: dict[tuple[str, str, str], bool] = {}
    for start, end in _sentences(text or ""):
        for pattern, fixed_pred in _PATTERNS:
            for m in pattern.finditer(text, start, end):
                subj = _clean(m.group(1))
                if fixed_pred is None:
                    pred = _clean(m.group(2)).lower()
                    obj = _clean(m.group(3))
                else:
                    pred = fixed_pred
                    obj = _clean(m.group(2))
                if not subj or not obj or subj in _STOP or obj in _STOP:
                    continue
                if subj.lower() == obj.lower() or (pred == "is_a" and obj.lower() in _NOT_A_KIND):
                    continue
                around = max(start, m.start() - _NEAR), min(end, m.end() + _NEAR)
                if _stated(m, *around):
                    triple = (subj, pred, obj)
                    out[triple] = out.get(triple, True) and _maybe_past(m, *around)
    return out


class IncrementalKGUpdater:
    """Write per-turn triples into the live graph (+ optional bi-temporal store).

    H447: the bi-temporal store decides first. A statement that would replace a fact the
    owner confirmed, repeat one the owner retracted, or take over from another while it may
    be about the past, is held there for the owner and never reaches the graph. After any other
    one the graph draws what the timeline holds true (``sync``).
    """

    def __init__(self, graph, bitemporal=None) -> None:
        self._graph = graph
        self._bt = bitemporal
        self._drawing = threading.Lock()
        #: H432: told after each line whether the graph took it (``GraphEdits.followed``).
        self.followed: Optional[Callable[[bool], None]] = None
        self.last_added: list[dict] = []
        self.last_held: list[dict] = []

    def ingest(self, text: str, ts: Optional[float] = None, source: str = "conversation") -> int:
        """Extract + write triples. Returns the count written."""
        added, held = [], []
        for (subj, pred, obj), maybe_past in _statements(text).items():
            try:
                if self._bt is None:
                    self.link(subj, pred, obj, source)
                else:
                    learned = self._bt.learn(subj, pred, obj, valid_from=ts, source=source, unclear_time=maybe_past)
                    if learned["fact"] is None:
                        held.append({"subject": subj, "predicate": pred, "object": obj,
                                     "outcome": learned["outcome"]})
                        continue
                    # The name the entity is already known by, not the way this turn wrote it.
                    subj, obj = learned["fact"]["subject"], learned["fact"]["object"]
                    self.sync([learned["fact"], *learned["closed"]])
                added.append({"subject": subj, "predicate": pred, "object": obj})
            except Exception:
                logger.debug("one extracted fact was not written", exc_info=True)
        self.last_added, self.last_held = added, held
        return len(added)

    def sync(self, facts: list[dict], *, draw: bool = True) -> None:
        """Draw what is true now for the subject and relation of each of *facts*, and take
        down those of *facts* that are not. One change at a time: each reads the timeline
        after its own change, so the last one draws the latest state. After a deletion
        (*draw* off) lines are only taken down: what stays true was wanted off the map."""
        if self._graph is None or self._bt is None:
            return
        with self._drawing:
            for subject, predicate in dict.fromkeys((f["subject"], f["predicate"]) for f in facts):
                true = {(f["subject"], f["predicate"], f["object"]): f
                        for f in self._bt.current(subject, predicate)}
                for f in facts:
                    line = (f["subject"], f["predicate"], f["object"])
                    if line[:2] == (subject, predicate) and line not in true:
                        self.unlink(f)
                if not draw:
                    continue
                drawn = {s: {(r["relation"], r["target"]) for r in self._graph.get_relations(s, "outgoing")}
                         for s in {line[0] for line in true}}
                for (s, p, o), f in true.items():
                    if (self._spelled(p), o) not in drawn[s]:      # once: the in-memory graph keeps duplicates
                        self.link(s, p, o, f.get("source") or "timeline")

    def redraw(self) -> int:
        """H432 — draw all that is true now on a graph that starts empty; how many facts. The
        timeline is on disk and the default graph is not, so without this the map lost at every
        restart what recall still knew."""
        true = self._bt.current() if self._bt is not None else []
        self.sync([f for f in true if not str(f["subject"]).startswith("ambient:")])
        return len(true)

    def _spelled(self, predicate: str) -> str:
        spell = getattr(self._graph, "relation_type", None)
        return spell(predicate) if callable(spell) else predicate

    def catch_up(self) -> bool:
        """H432 — bring a graph that keeps its own data in line with the timeline after it was not in
        use: draw what is true now and missing there, and take down what stopped being true. A name
        that only such a line had put there goes with it. ``False`` when it did not take all of it.

        Blocking; one listing, then only what differs."""
        if self._graph is None or self._bt is None:
            return False
        with self._drawing:
            rows = [f for f in self._bt.history("") if not str(f["subject"]).startswith("ambient:")]
            true = {(f["subject"], self._spelled(f["predicate"]), f["object"]): f
                    for f in self._bt.current() if not str(f["subject"]).startswith("ambient:")}
            # Under the name it was said with too: that one may have been merged into another since.
            ended = {(s, self._spelled(f["predicate"]), o) for f in rows
                     for s, o in ((f["subject"], f["object"]),
                                  (f.get("subject_said", f["subject"]), f.get("object_said", f["object"])))} - true.keys()
            names = {end for s, _p, o in [*true, *ended] for end in (s, o)}
            there = {(r["source"], r["relation"], r["target"])
                     for r in self._graph.list_relations(1_000_000, sorted(names))}
            if self._graph.last_error():
                return False
            gone = ended & there
            for line in gone:
                self._graph.delete_relation(*line)
                if self._graph.last_error():
                    return False
            for name in {end for s, _p, o in gone for end in (s, o)} - {end for s, _p, o in true for end in (s, o)}:
                entity = self._graph.get_entity(name)
                if (entity and entity["type"] == "unknown" and not entity["properties"]
                        and not self._graph.get_relations(name) and not self._graph.last_error()):
                    self._graph.delete_entity(name)
            return self._graph.draw([(s, f["predicate"], o, {"source": f.get("source") or "timeline"})
                                     for (s, p, o), f in true.items() if (s, p, o) not in there])

    def _tell(self) -> None:
        if self.followed is not None:
            self.followed(not self._graph.last_error())

    def link(self, subj: str, pred: str, obj: str, source: str) -> None:
        """Draw one line on the live graph."""
        if self._graph is None:
            return
        # ensure, not add: a re-typed / edited entity keeps its edits (H206)
        ensure = getattr(self._graph, "ensure_entity", None) or self._graph.add_entity
        ensure(subj, "unknown")
        ensure(obj, "unknown")
        self._graph.add_relation(subj, pred, obj, {"source": source})
        self._tell()

    def unlink(self, fact: dict) -> bool:
        """Take one fact off the live graph; its entities stay."""
        if self._graph is None:
            return False
        off = bool(self._graph.delete_relation(fact["subject"], fact["predicate"], fact["object"]))
        self._tell()
        return off
