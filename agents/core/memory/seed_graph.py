"""Seed the knowledge graph with known facts about the user.

Called once on startup if the graph is empty.

`SEED_FACTS` is the *owner's* private install: real people, a real employer, a
real village. A public deployment (H23.30 — the digitaholic.ro demo box) must
never plant it, or a stranger starts talking to a Nerva that already knows the
owner's family. `NERVA_PUBLIC_PROFILE=1` skips the seed entirely.

The gate lives here rather than at the `MemoryManager.__init__` call site so
that no present or future caller of `seed_graph()` can re-open the exposure.

While `memory.write_approval` is on (H424) `seed_graph()` writes nothing either:
`hold_seed()` asks the owner about these facts once the proposal ledger is open.

Spec: docs/decisions/2026-08-24-public-web-demo-digitaholic.md
"""

import logging

from ..env_config import env_flag

logger = logging.getLogger("jarvis.memory.seed_graph")

SEED_FACTS = [
    # People
    ("add_entity", "Andrei", "Person", {"works_at": "Raiffeisen", "role": "Software Engineer", "city": "Bucharest"}),
    ("add_entity", "Alexandra", "Person", {"relation": "wife"}),
    ("add_entity", "Max", "Person", {"relation": "son"}),
    # Organizations
    ("add_entity", "Raiffeisen", "Organization", {"industry": "Banking"}),
    ("add_entity", "Digitaholic", "Organization", {"industry": "Software Development"}),
    # Places
    ("add_entity", "Bucharest", "City", {"country": "Romania"}),
    ("add_entity", "Cosmina de Sus", "Village", {"country": "Romania", "note": "house build"}),
    # Projects / Objects
    ("add_entity", "BMW E93", "Project", {"type": "car restoration"}),
    # Relations
    ("add_relation", "Andrei", "WORKS_AT", "Raiffeisen", {}),
    ("add_relation", "Andrei", "RUNS", "Digitaholic", {}),
    ("add_relation", "Andrei", "MARRIED_TO", "Alexandra", {}),
    ("add_relation", "Andrei", "PARENT_OF", "Max", {}),
    ("add_relation", "Alexandra", "PARENT_OF", "Max", {}),
    ("add_relation", "Andrei", "LIVES_IN", "Bucharest", {}),
    ("add_relation", "Andrei", "BUILDING_HOUSE_AT", "Cosmina de Sus", {}),
    ("add_relation", "Andrei", "OWNS", "BMW E93", {}),
    ("add_relation", "Raiffeisen", "LOCATED_IN", "Bucharest", {}),
    ("add_relation", "Digitaholic", "LOCATED_IN", "Bucharest", {}),
]


def starter_names() -> frozenset[str]:
    """The entities the seed creates."""
    return frozenset(fact[1] for fact in SEED_FACTS if fact[0] == "add_entity")


def seed_graph(graph, skip: frozenset[str] = frozenset()) -> int:
    """Populate graph with known facts. Returns count of items seeded.

    *skip* names the starter entities the owner deleted (``graph_edits``): neither they
    nor the relations that touch them are created.
    Returns 0 without touching the graph when `NERVA_PUBLIC_PROFILE` is on, or while
    the owner approves memory writes (`hold_seed`).
    """
    from ..learning.memory_proposals import write_approval_required

    if env_flag("NERVA_PUBLIC_PROFILE"):
        logger.info("Public profile — skipping the owner's personal graph seed")
        return 0
    if write_approval_required():
        logger.info("Memory write approval is on — the personal graph seed waits for the owner")
        return 0

    existing = graph.get_entity("Andrei")
    if existing:
        logger.info("Graph already seeded — skipping")
        return 0

    count = 0
    for fact in SEED_FACTS:
        action = fact[0]
        if skip.intersection((fact[1],) if action == "add_entity" else (fact[1], fact[3])):
            continue
        try:
            if action == "add_entity":
                _, name, entity_type, props = fact
                # An entity the owner already typed or edited is theirs now: only
                # create what is missing (a restart must not undo an explorer edit).
                if graph.get_entity(name) is None:
                    graph.add_entity(name, entity_type, props)
            elif action == "add_relation":
                _, source, relation, target, props = fact
                graph.add_relation(source, relation, target, props)
            count += 1
        except Exception as e:
            logger.warning(f"Failed to seed {fact}: {e}")

    logger.info(f"Knowledge graph seeded with {count} facts")
    return count


def hold_seed(orch) -> int:
    """H424 — with `memory.write_approval` on, ask the owner about the facts
    :func:`seed_graph` did not write: one proposal, and how many facts it holds. Asked
    once: while that proposal is kept, whatever the answer was, no later start asks or
    writes again, and a fact another writer already asked about, waiting or refused, is
    left out. Never raises; what cannot be held is not written. Blocking."""
    from ..learning import held_writes
    from ..learning import memory_proposals as proposals

    try:
        if env_flag("NERVA_PUBLIC_PROFILE") or not proposals.write_approval_required():
            return 0
        store, queue = getattr(orch, "memory_proposals", None), getattr(orch, "action_approvals", None)
        if store is None or queue is None:
            return 0
        if any(rec.get("origin") == held_writes.SEED_ORIGIN and rec.get("status") not in
               (proposals.STATUS_EXPIRED, proposals.STATUS_FAILED) for rec in store.list()):
            return 0
        graph = orch.memory.graph
        # H206: an entity the owner edited is put back at every start, so it does not tell
        # that the graph was seeded; one they deleted is not asked about again.
        edits = getattr(orch.memory, "graph_edits", None)
        edited, deleted = (edits.edited, edits.deleted) if edits is not None else (frozenset(), frozenset())
        first = SEED_FACTS[0][1]
        if first not in edited and held_writes.graph_entity(graph, first) is not None:
            return 0
        known = store.pending_texts() | store.rejected_texts()
        rows = []
        for action, *fact in SEED_FACTS:
            if deleted.intersection((fact[0], fact[2]) if action == "add_relation" else (fact[0],)):
                continue
            if action == "add_relation":
                op = {"kind": "relation", "source": fact[0], "relation": fact[1], "target": fact[2]}
            elif held_writes.graph_entity(graph, fact[0]) is None:
                op = {"kind": "entity", "name": fact[0], "type": fact[1], "properties": fact[2]}
            else:
                continue
            item = held_writes.row(held_writes.GRAPH, op)
            if item and (item["target"], item["text"]) not in known:
                rows.append(item)
        records, lost = store.propose_all(rows, queue, origin=held_writes.SEED_ORIGIN, session_id="",
                                          reason="write_approval")
        if lost:
            logger.warning("%d start-up fact(s) need the owner's approval and could not be held; "
                           "they were not written", lost)
        return sum(len(record["operations"]) for record in records)
    except Exception:
        logger.warning("the start-up facts could not be held for approval; they were not written", exc_info=True)
        return 0
