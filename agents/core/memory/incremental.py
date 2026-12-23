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
from typing import Optional

logger = logging.getLogger("jarvis.memory.incremental")

_PN = r"[A-Z][\w-]+(?:\s+[A-Z][\w-]+)?"   # a proper noun (1–2 capitalized words)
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
_WORD = re.compile(r"\w+")
_SENTENCE_END = re.compile(r"[.!?\n]")


def _maybe_past(m: re.Match) -> bool:
    if " moved to " not in " ".join(m.group(0).split()):
        return False
    text = m.string
    start = max(text.rfind(mark, 0, m.start()) for mark in ".!?\n") + 1
    mark = _SENTENCE_END.search(text, m.end())
    end = mark.start() if mark else len(text)
    return bool(mark and mark.group() == "?") or any(
        word.casefold() not in _RECENT for word in _WORD.findall(text[start:m.start()] + " " + text[m.end():end]))


def _clean(tok: str) -> str:
    # Collapse any run of whitespace (the proper-noun pattern spans \s+, so a line
    # break inside "Berlin\nParis" would otherwise become part of the stored name).
    return " ".join(tok.split()).strip(".,;:!?'\"")


def extract_triples(text: str) -> list[tuple[str, str, str]]:
    """Extract conservative (subject, predicate, object) triples from *text*."""
    return list(_statements(text))


def _statements(text: str) -> dict[tuple[str, str, str], bool]:
    """Each triple of *text*, and whether it may be about the past."""
    out: dict[tuple[str, str, str], bool] = {}
    if not text:
        return out
    for pattern, fixed_pred in _PATTERNS:
        for m in pattern.finditer(text):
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
            triple = (subj, pred, obj)
            past = _maybe_past(m)
            out[triple] = out.get(triple, True) and past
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

    def sync(self, facts: list[dict]) -> None:
        """Draw what is true now for the subject and relation of each of *facts*, and take
        down those of *facts* that are not. One change at a time: each reads the timeline
        after its own change, so the last one draws the latest state."""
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
                drawn = {s: {(r["relation"], r["target"]) for r in self._graph.get_relations(s, "outgoing")}
                         for s in {line[0] for line in true}}
                for (s, p, o), f in true.items():
                    if (p, o) not in drawn[s]:      # once: the in-memory graph keeps duplicates
                        self.link(s, p, o, f.get("source") or "timeline")

    def link(self, subj: str, pred: str, obj: str, source: str) -> None:
        """Draw one line on the live graph."""
        if self._graph is None:
            return
        # ensure, not add: a re-typed / edited entity keeps its edits (H206)
        ensure = getattr(self._graph, "ensure_entity", None) or self._graph.add_entity
        ensure(subj, "unknown")
        ensure(obj, "unknown")
        self._graph.add_relation(subj, pred, obj, {"source": source})

    def unlink(self, fact: dict) -> bool:
        """Take one fact off the live graph; its entities stay."""
        return bool(self._graph is not None and self._graph.delete_relation(
            fact["subject"], fact["predicate"], fact["object"]))
