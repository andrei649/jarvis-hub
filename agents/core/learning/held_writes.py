"""Held memory writes that are not a line for a curated ring (H443, H424).

The proposal ledger (``memory_proposals``) first held facts for the two rings only. A
learning loop also finds names and relations for the knowledge graph, names for the
names list and corrections, and each of those waits for the owner in the same ledger:

==============  =============================================================  ==========
target          op                                                             lands in
==============  =============================================================  ==========
``graph``       ``{kind: entity, name, type, properties}``                     the graph
``graph``       ``{kind: relation, source, relation, target}``                 the graph
``graph``       ``{kind: triple, source, relation, target, replaces}``         the graph and
                                                                               the timeline
``names``       ``{name, type}``                                               the names list
``correction``  ``{original, corrected}``                                      the learning
                                                                               module
``situation``   ``{source, scope, kind, monitor, ...}``                        situation
                                                                               awareness
==============  =============================================================  ==========

A row is ``{target, text, op}``: *text* is always :func:`describe` of *op*, so what the
owner reads is what would be written, and a row where the two differ is damaged
(:func:`row_ok`) and closes its proposal. Approved rows add what is missing: they never
replace an entity the owner may have edited since, and applying one twice changes nothing
more (a relation or a timeline fact already there is a ``duplicate``). The one row that
does replace something is a triple whose relation takes one value: *replaces* names the
values it would close, the owner reads them, and an approval given after they changed is
``stale`` and closes nothing.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from typing import Any

from ..validation import coerce_kg_rel_type, is_safe_kg_label, is_safe_property_key

logger = logging.getLogger("jarvis.learning.held_writes")

GRAPH, NAMES, CORRECTION, SITUATION = "graph", "names", "correction", "situation"
LABELS: dict[str, str] = {GRAPH: "knowledge graph", NAMES: "names list", CORRECTION: "correction",
                          SITUATION: "situation awareness"}
TURN_ORIGIN, CAPTURE_ORIGIN, SITUATION_ORIGIN = "turn_index", "passive_capture", "situation_awareness"
SEED_ORIGIN = "graph_seed"                          # the facts of memory/seed_graph.py

MAX_NAME_CHARS = 200
MAX_CORRECTION_CHARS = 1000
MAX_PROPERTIES = 10


def _line(value: Any, limit: int) -> str:
    """One bounded line of text, or "" for anything else (never a cut-off value)."""
    if not isinstance(value, str) or len(value) > limit * 4:
        return ""
    text = " ".join(value.split())
    return text if len(text) <= limit else ""


def _properties(value: Any) -> dict:
    out: dict[str, Any] = {}
    for key, item in value.items() if isinstance(value, dict) else ():
        if not isinstance(key, str) or not is_safe_property_key(key) or key in ("source", "date", "proposal"):
            continue
        if isinstance(item, str):
            item = _line(item, MAX_NAME_CHARS)
        elif type(item) not in (int, float, bool) or item != item or item in (float("inf"), float("-inf")):
            continue
        if item == "":
            continue
        out[key] = item
        if len(out) >= MAX_PROPERTIES:
            break
    return out


def _clean(target: str, op: Any) -> dict | None:
    if not isinstance(op, dict):
        return None
    kind = op.get("kind")
    if target == NAMES or (target == GRAPH and kind == "entity"):
        name = _line(op.get("name"), MAX_NAME_CHARS)
        etype = op.get("type")
        etype = etype if isinstance(etype, str) and is_safe_kg_label(etype) else "concept"
        if not name:
            return None
        if target == NAMES:
            return {"name": name, "type": etype}
        return {"kind": "entity", "name": name, "type": etype, "properties": _properties(op.get("properties"))}
    if target == GRAPH and kind in ("relation", "triple"):
        fields = {key: _line(op.get(key), MAX_NAME_CHARS) for key in ("source", "relation", "target")}
        replaces = op.get("replaces")
        if replaces and kind == "triple":
            if not isinstance(replaces, list) or not all(isinstance(old, str) and old for old in replaces):
                return None
            fields["replaces"] = list(replaces)
        return {"kind": kind, **fields} if all(fields.values()) else None
    if target == CORRECTION:
        fields = {key: _line(op.get(key), MAX_CORRECTION_CHARS) for key in ("original", "corrected")}
        return fields if all(fields.values()) else None
    if target == SITUATION:
        from ..ambient.memory import clean_situation

        return clean_situation(op)
    return None


def describe(target: str, op: dict) -> str:
    """The one line the owner reads for *op* (already cleaned)."""
    if target == CORRECTION:
        return f"{op['original']} \u2192 {op['corrected']}"
    if target == SITUATION:
        return f"keep count of {op['kind']} seen by {op['monitor']} ({op['source']}, place {op['scope'][:8]})"
    if target == GRAPH and op["kind"] != "entity":
        old = f" (replaces {', '.join(op['replaces'])})" if op.get("replaces") else ""
        return f"{op['source']} {op['relation']} {op['target']}{old}"
    extra = "".join(f", {key}: {value}" for key, value in (op.get("properties") or {}).items())
    return f"{op['name']} ({op['type']}){extra}"


def row(target: str, op: Any) -> dict | None:
    """*op* as the ledger keeps it, or None when it is not something that can be written."""
    clean = _clean(target, op)
    return {"target": target, "text": describe(target, clean), "op": clean} if clean else None


def row_ok(item: Any) -> bool:
    """Whether a stored row is exactly what :func:`row` made (an outcome aside)."""
    if not isinstance(item, dict) or item.get("target") not in LABELS:
        return False
    made = row(item["target"], item.get("op"))
    return made is not None and made["text"] == item.get("text") and made["op"] == item.get("op")


def graph_rows(extracted: Any) -> list[dict]:
    """The rows for a reflection's ``entities`` and ``relations``; what cannot be written
    (no name, not text, too long) is left out."""
    found: list[dict | None] = []
    extracted = extracted if isinstance(extracted, dict) else {}
    for key, kind in (("entities", "entity"), ("relations", "relation")):
        items = extracted.get(key)
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict):
                found.append(row(GRAPH, {**item, "kind": kind}))
    return [item for item in found if item is not None]


def _answered(ok: Any) -> None:
    if not ok:
        # Neo4j says False when it could not be asked. The row stays approved and untried.
        raise RuntimeError("the store did not take the write")


def graph_entity(graph: Any, name: str) -> dict | None:
    """The entry *name*, or None when the graph has none; raises when it did not answer."""
    found = graph.get_entity(name)
    if found is None and callable(getattr(graph, "last_error", None)) and graph.last_error():
        raise RuntimeError("the knowledge graph did not answer")
    return found


def _add_relation(graph: Any, op: dict, provenance: dict) -> bool:
    """Add the relation unless it is there; whether it was added."""
    wanted = {op["relation"], coerce_kg_rel_type(op["relation"])}
    for rel in graph.get_relations(op["source"], "outgoing"):
        if rel.get("target") == op["target"] and rel.get("relation") in wanted:
            return False
    for name in (op["source"], op["target"]):
        _answered(graph.ensure_entity(name, "unknown"))
    _answered(graph.add_relation(op["source"], op["relation"], op["target"], provenance))
    return True


def _timeline_knows(timeline: Any, op: dict) -> bool:
    return timeline.knows(op["source"], op["relation"], op["target"])


def _asked_there(timeline: Any, op: dict) -> bool:
    """The same statement waits in the timeline's own list, or was declined there (H447)."""
    return timeline.answered_or_waiting(op["source"], op["relation"], op["target"])


def _replaced(timeline: Any, op: dict) -> list[str]:
    """The values the triple *op* would close in the timeline, as the owner reads them."""
    if timeline is None:
        return []
    return sorted({" ".join(str(fact["object"]).split())[:MAX_NAME_CHARS] or "?"
                   for fact in timeline.would_replace(op["source"], op["relation"], op["target"])})


def _still_replaces(timeline: Any, op: dict, rec: dict) -> bool:
    """Whether *op* would close what the owner read, or what an earlier row of the same
    approved proposal has just put there (the rows land in the order they were found)."""
    expected = op.get("replaces") or []
    for other in rec.get("operations") or []:
        earlier = other.get("op") or {}
        if earlier is op:
            break
        # ``duplicate``: it landed before, and only its receipt was lost.
        if (other.get("outcome") in ("added", "duplicate") and earlier.get("kind") == "triple"
                and (earlier["source"], earlier["relation"]) == (op["source"], op["relation"])):
            expected = [earlier["target"]]
    return _replaced(timeline, op) == expected


def _take_down(orch: Any, closed: list[dict]) -> None:
    """The live map stops drawing what the approved fact replaced. The timeline is the
    record: a map that does not answer is behind, the approval stands."""
    updater = getattr(orch, "kg_updater", None)
    if updater is None or not closed:
        return
    try:
        updater.sync(closed, draw=False)
    except Exception:
        logger.warning("the live map did not take a replaced fact down", exc_info=True)


def writer(orch: Any):
    """``(row, proposal) -> outcome`` for an approved row: ``added``, ``duplicate``,
    ``stale`` (it would now replace something the owner was not shown) or ``refused``
    (this hub has no such store). A store that does not answer raises, and the row is
    retried later. Blocking: the ledger settles off the event loop."""

    def write(item: dict, rec: dict) -> str:
        from .. import safe_mode

        if safe_mode.enabled():
            raise RuntimeError("safe mode suspends memory writes")
        target, op = item["target"], item["op"]
        origin = str(rec.get("origin") or "")
        if target == CORRECTION:
            cognition = getattr(orch, "cognition", None)
            learning = cognition.module("learning") if cognition is not None else None
            if learning is None:
                return "refused"
            # A receipt that could not be saved brings the row back: record it once.
            if any(entry.get("original") == op["original"] and entry.get("corrected") == op["corrected"]
                   for entry in learning.corrections.entries(limit=learning.corrections.count())):
                return "duplicate"
            learning.record_correction(op["original"], op["corrected"])
            return "added"
        if target == SITUATION:
            from ..ambient.runtime import get_ambient_runtime

            situations = get_ambient_runtime(orch).memory
            return situations.record_reviewed(op) if situations is not None else "refused"
        if target == NAMES:
            names = getattr(orch, "entities", None)
            if names is None:
                return "refused"
            if names.get(op["name"]):
                return "duplicate"
            names.record(op["name"], op["type"], source=origin)
            return "added"
        graph = getattr(getattr(orch, "memory", None), "graph", None)
        if graph is None:
            return "refused"
        provenance = {"source": origin, "proposal": str(rec.get("id") or "")}
        if op["kind"] == "entity":
            if graph_entity(graph, op["name"]) is not None:
                return "duplicate"
            _answered(graph.add_entity(op["name"], op["type"], {**op["properties"], **provenance}))
            return "added"
        timeline = getattr(orch, "bitemporal", None)
        dated = op["kind"] == "triple" and timeline is not None and not _timeline_knows(timeline, op)
        if dated and not _still_replaces(timeline, op, rec):
            return "stale"
        if timeline is not None:
            # The names these entities are known by: the owner may have merged one since (H447).
            op = {**op, "source": timeline.resolve(op["source"]), "target": timeline.resolve(op["target"])}
        added = _add_relation(graph, op, provenance)
        if dated:
            now = time.time()
            stated = timeline.state_fact(op["source"], op["relation"], op["target"], now, now,
                                         timeline.holds_several(op["source"], op["relation"]), "approved")
            _take_down(orch, stated["closed"])
            added = True
        return "added" if added else "duplicate"

    return write


# ── high-frequency writers: many small finds, one proposal ───────────────────

def collect(orch: Any, rows: Iterable[dict | None], *, origin: str, reason: str, tainted: bool,
            session_id: str = "") -> dict:
    """Hold *rows* in the open proposal of *origin* (``MemoryProposalStore.collect``)
    instead of one proposal per turn. A row that waits already, or that the owner rejected,
    is not asked about. ``{held, not_kept, blocked}``; never raises, and whatever could not
    be held is not written either. Blocking (ledger saves)."""
    from ..security.quarantine import detect_injection

    fresh: dict[tuple[str, str], dict] = {}
    blocked = 0
    store, queue = getattr(orch, "memory_proposals", None), getattr(orch, "action_approvals", None)
    try:
        waiting = store.pending_texts() | store.rejected_texts() if store is not None else set()
        for item in rows:
            key = (item["target"], item["text"]) if item is not None else None
            if key is None or key in waiting or key in fresh:
                continue
            if detect_injection(item["text"]):
                blocked += 1
                continue
            fresh[key] = item
        held = (store.collect(list(fresh.values()), queue, origin=origin, reason=reason, tainted=tainted, session_id=session_id)
                if fresh and store is not None and queue is not None else 0)
    except Exception:
        logger.warning("%s: what it found could not be held; nothing was written", origin, exc_info=True)
        held = 0
    lost = len(fresh) - held
    if lost:
        logger.warning("%s: %d memory write(s) need the owner's approval and could not be held; "
                       "they were not kept", origin, lost)
    return {"held": held, "not_kept": lost, "blocked": blocked}


def hold_turn_index(orch: Any, text: str, session_id: str = "", *, tainted: bool = False) -> bool:
    """With ``memory.write_approval`` on, the names and relations a turn mentions wait for
    the owner instead of being indexed. *tainted*: the turn is not the owner's own word (a
    channel, a guest, a turn that read the web); it waits whatever the switch says. Whether
    the turn was held (True even when nothing new was in it). Only what the stores do not
    hold already is asked about. Never raises. Blocking: a turn's bookkeeping runs in a
    worker thread."""
    from .memory_proposals import write_approval_required

    if not tainted and not write_approval_required():
        return False
    rows: list[dict | None] = []
    try:
        names, timeline = getattr(orch, "entities", None), getattr(orch, "bitemporal", None)
        if names is not None:
            from ..memory.entity import extract_entities

            rows += [row(NAMES, {"name": name, "type": etype}) for name, etype in extract_entities(text)
                     if not names.get(name)]
        if getattr(orch, "kg_updater", None) is not None:
            rows += [item for item in triple_rows(text, timeline)
                     if timeline is None or not (_timeline_knows(timeline, item["op"])
                                                 or _asked_there(timeline, item["op"]))]
    except Exception:
        logger.warning("the turn's names and relations could not be read; nothing was indexed", exc_info=True)
    collect(orch, rows, origin=TURN_ORIGIN, reason="untrusted_content" if tainted else "write_approval",
            tainted=tainted, session_id=session_id)
    return True


def triple_rows(text: str, timeline: Any = None) -> list[dict]:
    """The relations *text* states, each with the values in *timeline* it would replace."""
    from ..memory.incremental import extract_triples

    ops = ({"kind": "triple", "source": s, "relation": p, "target": o} for s, p, o in extract_triples(text))
    rows = (row(GRAPH, {**op, "replaces": _replaced(timeline, op)}) for op in ops)
    return [item for item in rows if item is not None]


def hold_capture(orch: Any, text: str) -> dict:
    """What captured text (a clipboard, a page, a file, a meeting) says about people and
    places. It is never known to be the owner's own word, so it waits whatever
    ``memory.write_approval`` says."""
    return collect(orch, triple_rows(text, getattr(orch, "bitemporal", None)), origin=CAPTURE_ORIGIN,
                   reason="captured_text", tainted=True)


def situation_hold(orch: Any):
    """``(op, tainted) -> held?`` for situation awareness: with ``memory.write_approval`` on,
    a kind of observation it has not kept before waits for the owner; one marked untrusted
    always does. One decision per kind and place: repeated sightings are not asked about
    while it waits or after a no."""
    def hold(op: dict, tainted: bool) -> bool:
        from .memory_proposals import write_approval_required

        if not tainted and not write_approval_required():
            return False
        collect(orch, [row(SITUATION, op)], origin=SITUATION_ORIGIN, tainted=tainted,
                reason="untrusted_content" if tainted else "write_approval")
        return True

    return hold


__all__ = ["CAPTURE_ORIGIN", "CORRECTION", "GRAPH", "LABELS", "NAMES", "SEED_ORIGIN", "SITUATION",
           "SITUATION_ORIGIN", "TURN_ORIGIN", "collect", "describe", "graph_entity", "graph_rows", "hold_capture",
           "hold_turn_index", "row", "row_ok", "situation_hold", "triple_rows", "writer"]
