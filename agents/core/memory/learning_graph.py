"""learning_graph.py — the one payload the memory map is drawn from (H445).

The map used to be put together in the browser from three reads: the knowledge graph, the
timeline facts and the list of installed skills. Skills had no date there and the facts the
assistant keeps about its owner were not on the map at all, while ``nerva journey list``
showed both, in order. This builder joins them on the server:

* ``entity``  — a knowledge-graph entity, id ``entity:<name>``, dated by the first timeline
  fact naming it (none: it was written directly, e.g. a starter entity);
* ``memory``  — one learned fact, with exactly the id, date and text ``journey list`` shows
  (``memory:<ring>:<digest>`` or ``learning:<row>``);
* ``skill``   — an installed skill, id ``skill:<name>``. One it learned carries the journey
  entry's dates (``learned: true``); one that merely ships with Nerva has none.

The nodes come oldest first in the order ``journey list`` uses (``timeline._order``), an
undated node before every dated one. ``id`` is what the owner's edit and delete take: a
``memory`` or learned ``skill`` id goes to ``/api/dashboard/today/entries/{id}``, an entity's
name to ``/api/kg/entities/{name}``. This module only shapes data; it reads no store.
"""

from __future__ import annotations

import math

from .timeline import _iso, _order

#: The largest |epoch seconds| the browser's calendar can show (``routers/memory_kg._KG_TIME_MAX``).
_TIME_MAX = 8.64e12
#: The most of a fact's text a node carries; its own entry route serves the whole of it.
TEXT_MAX = 400
#: What a learned entry carries into its node, when it has it.
_SKILL_FIELDS = ("learned_ts", "learned_epoch", "origin", "use_count", "pinned", "state", "pending_review")


def entity_node(entity: dict, first_seen) -> dict:
    name = entity["name"]
    dated = (isinstance(first_seen, (int, float)) and not isinstance(first_seen, bool)
             and math.isfinite(first_seen) and abs(first_seen) <= _TIME_MAX)
    try:
        ts = _iso(first_seen) if dated else None
    except (OverflowError, ValueError, OSError):
        ts = None                      # past year 9999: Python has no date for it, the browser does
    return {
        "id": f"entity:{name}", "kind": "entity", "label": name, "type": entity.get("type") or "unknown",
        "ts": ts, "epoch": float(first_seen) if dated else None,
    }


def memory_node(entry: dict) -> dict:
    text = str(entry.get("value") or "")
    return {
        "id": entry["entry_id"], "kind": "memory", "label": entry.get("label") or "", "type": entry["store"],
        "text": text[:TEXT_MAX], "text_cut": len(text) > TEXT_MAX,
        "ts": entry.get("ts"), "epoch": entry.get("epoch"),
        "order": entry.get("order") or 0,
    }


def skill_node(name: str, installed: dict | None, entry: dict | None) -> dict:
    """An installed skill and, when it was learned, its journey entry."""
    installed, learned = installed or {}, entry is not None
    entry = entry or {}
    node = {
        "id": f"skill:{name}", "kind": "skill", "label": name,
        "type": installed.get("category") or "skill", "learned": learned,
        "disabled": bool(installed.get("disabled")), "essential": bool(installed.get("essential")),
        "ts": entry.get("ts"), "epoch": entry.get("epoch"),
    }
    if learned:
        node["text"] = str(entry.get("value") or "")[:TEXT_MAX]
        node.update({key: entry[key] for key in _SKILL_FIELDS if key in entry})
    return node


def build_learning_graph(entities, relations, entries, installed_skills, *, limit: int) -> dict:
    """``{nodes, edges, totals, clipped}``.

    *entries* are ``journey_entries()``'s, *installed_skills* maps a skill's name to its
    ``category`` / ``disabled`` / ``essential``. *entities* carry ``first_seen`` and arrive
    bounded. *limit* bounds the memories and the skills, each on its own, keeping the newest
    (as ``journey list`` does).
    """
    learned_skills = {it["label"]: it for it in entries if it["store"] == "skill"}
    memories = [it for it in entries if it["store"] != "skill" and it.get("entry_id")]
    # Learned ones in the journey's order, so entries of one instant keep one order in both.
    names = [*learned_skills, *sorted(set(installed_skills) - set(learned_skills))]
    skills = [skill_node(name, installed_skills.get(name), learned_skills.get(name)) for name in names]
    skills.sort(key=_order)
    nodes = [entity_node(e, e.get("first_seen")) for e in sorted(entities, key=lambda e: e["name"])]
    nodes += [memory_node(it) for it in memories[-limit:]]
    nodes += skills[-limit:]
    nodes.sort(key=_order)
    return {
        "nodes": nodes,
        "edges": [{"source": f"entity:{r['source']}", "relation": r["relation"], "target": f"entity:{r['target']}"}
                  for r in relations],
        "totals": {"memory": len(memories), "skill": len(skills), "learned_skill": len(learned_skills)},
        "clipped": {"memory": len(memories) > limit, "skill": len(skills) > limit},
    }
