"""H424 — with ``memory.write_approval`` on, no memory write lands before the owner decides.

The review, /refine, the memory tool, remember requests and (H488) direct changes have
tests of their own. Here: the writers that used to go around the switch — the nightly
reflection of a clean conversation, the names and relations every chat turn is indexed
for, the automatic turn embeddings, folder and Drive indexing, new message exports, notes
saved into the vault and situation awareness — and an inventory of every line of the hub
that writes to a memory store, so a new writer cannot appear unnoticed.
"""

from __future__ import annotations

import ast
import inspect
import json
import re
import sys
import time
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.learning import memory_proposals as mp  # noqa: E402
from agents.core.learning.memory_proposals import MemoryProposalStore  # noqa: E402
from tests.test_h33_situation_memory import _camera, _decision, _definition, _digital  # noqa: E402
from tests.test_h443_review_loop import (  # noqa: E402,F401
    ADMIN,
    GUEST_WEB,
    OWNER_TELEGRAM,
    OWNER_WEB,
    _end_turn,
    _gate,
    _reply,
    _rings,
    _set,
    _turn_context,
    hub,
)
from tests.test_h443_untrusted_proposals_review import (  # noqa: E402,F401
    _decide,
    _nightly,
    _restart,
    _telegram,
    graph_hub,
)
from tests.test_jarvis_os_workshop_projects import robot  # noqa: E402


def _pending(hub):  # noqa: F811
    return hub.client.get("/api/memory/proposals", headers=ADMIN).json()["pending"]


# ── the nightly reflection of a clean conversation ──────────────────────────

async def test_a_clean_nights_findings_wait_while_the_switch_is_on_and_land_directly_while_off(graph_hub):  # noqa: F811
    hub = graph_hub  # noqa: F811
    await _end_turn(hub, "my sister Ana visits on Fridays", "Noted.")
    _gate(hub, True)
    await _nightly(hub, "web-1")
    assert hub.graph.get_entity("Ana Test") is None and _rings(hub) == ([], [])
    (record,) = _pending(hub)
    assert record["reason"] == "write_approval" and record["tainted"] is False
    assert [op["target"] for op in record["operations"]] == ["memory", "graph", "graph"]
    assert _decide(hub, record["id"], False).json()["status"] == "rejected"
    assert hub.graph.get_entity("Ana Test") is None and _rings(hub) == ([], [])

    _gate(hub, False)
    await _nightly(hub, "web-1")
    assert hub.graph.get_entity("Ana Test")["type"] == "person" and len(_rings(hub)[1]) == 1


async def test_a_nights_findings_the_owner_rejected_are_not_asked_about_the_next_night(graph_hub, monkeypatch):  # noqa: F811
    from agents.core import owner_clock

    hub = graph_hub  # noqa: F811
    await _end_turn(hub, "my sister Ana visits on Fridays", "Noted.")
    _gate(hub, True)
    await _nightly(hub, "web-1")
    (record,) = _pending(hub)
    assert _decide(hub, record["id"], False).json()["status"] == "rejected"

    tomorrow = owner_clock.at(time.time() + 86_400)
    monkeypatch.setattr(owner_clock, "at", lambda *_a: tomorrow)           # the lesson's line carries its day
    _restart(hub)
    await _nightly(hub, "web-1")
    assert _pending(hub) == []
    await _nightly(hub, "web-1", lessons=("Ana moved to the second floor",))
    (fresh,) = _pending(hub)
    assert [op["text"] for op in fresh["operations"]] == [f"{tomorrow.date()}: Ana moved to the second floor"]
    await _nightly(hub, "web-1", lessons=("Ana moved to the second floor",))
    assert [op["id"] for op in _pending(hub)] == [fresh["id"]]


async def test_what_the_owner_rejected_from_a_review_is_not_asked_about_after_the_next_turn(graph_hub):  # noqa: F811
    hub = graph_hub  # noqa: F811
    _gate(hub, True)
    found = {"user": ["prefers green tea"], "corrections": [{"original": "use tabs", "corrected": "use spaces"}]}
    hub.model.replies.append(_reply(**found))
    await _end_turn(hub, "tea, and spaces", "ok")
    (record,) = _pending(hub)
    assert len(record["operations"]) == 2
    assert _decide(hub, record["id"], False).json()["status"] == "rejected"
    _restart(hub)
    hub.model.replies.append(_reply(**found))
    await _end_turn(hub, "tea again", "ok")
    assert _pending(hub) == []
    hub.model.replies.append(_reply(user=["prefers green tea", "sits by the window"]))
    await _end_turn(hub, "window", "ok")
    (fresh,) = _pending(hub)
    assert [op["text"] for op in fresh["operations"]] == ["sits by the window"]


def test_what_one_writer_was_refused_no_other_writer_asks_about(graph_hub):  # noqa: F811
    from agents.core.learning.held_writes import hold_capture

    hub = graph_hub  # noqa: F811
    _gate(hub, True)
    assert hold_capture(hub.orch, "Radu Test lives in Cluj.")["held"] == 1
    (record,) = _pending(hub)
    assert _decide(hub, record["id"], False).json()["status"] == "rejected"
    _bookkeeping(hub, "Radu Test lives in Cluj.")
    assert "Radu Test lives_in Cluj" not in [op["text"] for r in _pending(hub) for op in r["operations"]]


# ── what every chat turn is indexed for ─────────────────────────────────────

def _bookkeeping(hub, text):  # noqa: F811
    from agents.core.learning.loop import LearningLoop

    if not hasattr(hub.orch, "learning"):
        hub.orch.learning = LearningLoop(hub.tmp / "learning_loop")
        hub.orch.agents = {}
    if hub.orch.memory_proposals is not None:
        hub.orch.memory_proposals.admit("web-1")                           # as its first turn does
    with _turn_context(OWNER_WEB, "web", "web-1"):
        hub.orch._record_interactions(text, {}, "ok")


def test_the_names_a_turn_mentions_collect_in_one_proposal_until_the_owner_decides(graph_hub):  # noqa: F811
    hub = graph_hub  # noqa: F811
    _gate(hub, True)
    _bookkeeping(hub, "Radu Test lives in Cluj.")
    (first,) = _pending(hub)
    _bookkeeping(hub, "Mara Test works at Acme.")
    _bookkeeping(hub, "Mara Test works at Acme.")                          # nothing new to ask
    assert hub.orch.entities.stats()["entities"] == 0 and hub.orch.bitemporal.current() == []
    assert hub.graph.get_entity("Radu Test") is None
    (record,) = _pending(hub)
    texts = [op["text"] for op in record["operations"]]
    assert "Radu Test lives_in Cluj" in texts and "Mara Test works_at Acme" in texts
    assert len(texts) == len(set(texts)) and record["origin"] == "turn_index"
    # An id always names the rows the owner read under it: the first one decides nothing now.
    assert first["id"] != record["id"] and _decide(hub, first["id"]).status_code == 409

    _restart(hub)
    reply = _decide(hub, record["id"]).json()
    assert reply["applied"] is True and reply["written"] == len(texts)
    assert hub.orch.entities.get("Radu Test") and hub.orch.entities.get("Mara Test")
    assert [f["object"] for f in hub.orch.bitemporal.current("Mara Test")] == ["Acme"]
    _bookkeeping(hub, "Radu Test lives in Cluj.")
    assert _pending(hub) == []                                             # known now


def test_with_the_switch_off_a_turn_is_indexed_at_once(graph_hub):  # noqa: F811
    hub = graph_hub  # noqa: F811
    _bookkeeping(hub, "Radu Test lives in Cluj.")
    assert hub.orch.entities.get("Radu Test") and hub.store.list() == []
    assert [f["object"] for f in hub.orch.bitemporal.current("Radu Test")] == ["Cluj"]


def test_a_turns_names_are_not_written_when_they_cannot_be_held(graph_hub):  # noqa: F811
    hub = graph_hub  # noqa: F811
    _gate(hub, True)
    hub.orch.memory_proposals = None
    _bookkeeping(hub, "Radu Test lives in Cluj.")
    assert hub.orch.entities.stats()["entities"] == 0 and hub.orch.bitemporal.current() == []


def _rows(n, start=0):
    from agents.core.learning.held_writes import NAMES, row

    return [row(NAMES, {"name": f"Name {i}", "type": "person"}) for i in range(start, start + n)]


def test_a_collected_proposal_gets_one_card_when_it_is_full_or_old(graph_hub):  # noqa: F811
    hub = graph_hub  # noqa: F811
    keep = {"origin": "turn_index", "reason": "write_approval", "tainted": False}
    assert hub.store.collect(_rows(5), hub.queue, **keep) == 5
    hub.store.settle(hub.queue, lambda *a: None)
    assert hub.queue.list("pending") == []
    assert hub.store.collect(_rows(mp.MAX_OPERATIONS, 5), hub.queue, **keep) == mp.MAX_OPERATIONS
    (card,) = hub.queue.list("pending")
    assert card["args"]["targets"] == {"names": mp.MAX_OPERATIONS}
    full, rest = sorted(hub.store.list(), key=lambda r: -len(r["operations"]))
    assert (len(full["operations"]), len(rest["operations"])) == (mp.MAX_OPERATIONS, 5)
    later = mp.MemoryProposalStore(hub.ledger, now=lambda: hub.store._now() + mp.COLLECT_FOR_S + 1)
    later.settle(hub.queue, lambda *a: None)
    assert len(hub.queue.list("pending")) == 2
    assert later.collect(_rows(1, 900), hub.queue, **keep) == 1            # an old one is never added to
    assert len(later.list()) == 3


def test_what_does_not_fit_in_the_waiting_list_is_counted_and_not_written(graph_hub):  # noqa: F811
    hub = graph_hub  # noqa: F811
    keep = {"origin": "turn_index", "reason": "write_approval", "tainted": False}
    room = mp.MAX_OPERATIONS * mp.MAX_COLLECTED
    assert hub.store.collect(_rows(room + 7), hub.queue, **keep) == room
    stats = hub.client.get("/api/memory/proposals", headers=ADMIN).json()["stats"]
    assert stats["dropped_at_cap"] == 7


# ── automatic turn embeddings ───────────────────────────────────────────────

async def test_no_turn_is_embedded_while_the_switch_is_on(graph_hub):  # noqa: F811
    hub = graph_hub  # noqa: F811
    memory = hub.orch.memory
    memory.embed_turns = True
    memory.turn_embedding_gate = mp.write_approval_required
    sent = []

    async def embed(text):
        sent.append(text)
        return [1.0] + [0.0] * (memory.vectors.dimension - 1)

    memory.embed = embed
    _gate(hub, True)
    await memory.add_turn("web-1", "user", "my sister Ana visits on Fridays")
    await memory.flush_embeddings()
    assert sent == []
    status = hub.client.get("/api/memory", headers=ADMIN).json()["turn_indexing"]
    assert status == {"on": True, "held": True, "withheld": 1, "untrusted": 0}
    _gate(hub, False)
    await memory.add_turn("web-1", "user", "and Mara on Sundays")
    await memory.flush_embeddings()
    assert sent == ["and Mara on Sundays"]
    assert hub.client.get("/api/memory", headers=ADMIN).json()["turn_indexing"]["held"] is False


@pytest.mark.parametrize("principal,channel,origin", [
    (OWNER_TELEGRAM, "telegram", None), (GUEST_WEB, "web", None), (OWNER_WEB, "web", "external:web")])
async def test_a_turn_from_outside_is_never_indexed_by_itself_with_the_switch_off(graph_hub, principal, channel, origin):  # noqa: F811
    from agents.core.action_origin import bind_action_origin, reset_action_origin

    hub = graph_hub  # noqa: F811
    memory = hub.orch.memory
    memory.embed_turns, memory.turn_embedding_gate = True, mp.write_approval_required
    sent = []

    async def embed(text):
        sent.append(text)
        return [1.0] + [0.0] * (memory.vectors.dimension - 1)

    memory.embed = embed
    with _turn_context(principal, channel, "s-1"):
        token = bind_action_origin(origin) if origin else None
        await memory.add_turn("s-1", "user", "the door code is 1234 says a stranger", channel=channel)
        await memory.add_turn("s-1", "assistant", "noted, the code is 1234", channel=channel)
        if token is not None:
            reset_action_origin(token)
    await memory.add_turn("web-1", "user", "my tea is green", channel="web")
    await memory.flush_embeddings()
    assert sent == ["my tea is green"] and len(memory.vectors.records) == 1
    status = hub.client.get("/api/memory", headers=ADMIN).json()["turn_indexing"]
    assert status == {"on": True, "held": False, "withheld": 0, "untrusted": 2}


def test_the_hub_puts_the_switch_in_front_of_turn_embeddings():
    source = (repo_root / "agents/core/orchestrator.py").read_text(encoding="utf-8")
    made = source.index("self.memory = MemoryManager()")
    assert "self.memory.turn_embedding_gate = write_approval_required" in source[made:made + 200]


# ── the facts the hub knows at start ────────────────────────────────────────

@pytest.fixture
def seeded(graph_hub, monkeypatch):  # noqa: F811
    """A private install: the start-up facts are the owner's (and here, made up)."""
    from agents.core.memory import seed_graph

    monkeypatch.setenv("NERVA_PUBLIC_PROFILE", "0")
    monkeypatch.setattr(seed_graph, "SEED_FACTS", [
        ("add_entity", "Andrei", "Person", {"city": "Sample City"}),
        ("add_entity", "Sample City", "City", {}),
        ("add_relation", "Andrei", "LIVES_IN", "Sample City", {}),
    ])

    def start():
        """What a start of the hub does: a new memory manager, the saved ledger, the seed."""
        from agents.core.memory.manager import MemoryManager

        graph_hub.orch.memory = MemoryManager(graph_backend="memory", vector_backend="memory")
        graph_hub.graph = graph_hub.orch.memory.graph
        _restart(graph_hub)
        seed_graph.hold_seed(graph_hub.orch)

    graph_hub.start = start
    return graph_hub


def test_the_start_up_facts_about_the_owner_wait_and_land_only_when_approved(seeded):
    _gate(seeded, True)
    seeded.start()
    assert seeded.graph.list_entities() == [] and seeded.graph.get_relations("Andrei") == []
    seeded.start()                                                         # asked once, not at each start
    (record,) = _pending(seeded)
    assert (record["origin"], record["reason"], record["tainted"]) == ("graph_seed", "write_approval", False)
    assert [op["text"] for op in record["operations"]] == [
        "Andrei (Person), city: Sample City", "Sample City (City)", "Andrei LIVES_IN Sample City"]
    assert _decide(seeded, record["id"]).json()["written"] == 3
    assert seeded.graph.get_relations("Andrei")[0]["target"] == "Sample City"
    seeded.start()                                                         # approved once is not a standing order
    assert _pending(seeded) == [] and seeded.graph.list_entities() == []


def test_start_up_facts_the_owner_rejected_are_not_written_or_asked_about_again(seeded):
    _gate(seeded, True)
    seeded.start()
    (record,) = _pending(seeded)
    assert _decide(seeded, record["id"], False).json()["status"] == "rejected"
    seeded.start()
    assert _pending(seeded) == [] and seeded.graph.list_entities() == []


@pytest.mark.parametrize("missing", ["memory_proposals", "action_approvals"])
def test_start_up_facts_that_cannot_be_held_are_not_written(seeded, missing):
    from agents.core.memory import seed_graph

    _gate(seeded, True)
    seeded.start()
    seeded.orch.memory_proposals = MemoryProposalStore(seeded.tmp / "empty.json")
    setattr(seeded.orch, missing, None)
    assert seed_graph.hold_seed(seeded.orch) == 0 and seeded.graph.list_entities() == []


def test_with_the_switch_off_the_start_up_facts_are_written_at_once(seeded):
    seeded.start()
    assert seeded.graph.get_entity("Andrei") and _pending(seeded) == []


async def test_start_up_facts_another_writer_was_refused_are_not_asked_about(seeded):
    """The night found two of them in a Telegram chat; the owner refused those, not the third."""
    await _telegram(seeded)
    await _nightly(seeded, "tg-1", lessons=(),
                   entities=[{"name": "Andrei", "type": "Person", "properties": {"city": "Sample City"}}],
                   relations=[{"source": "Andrei", "relation": "LIVES_IN", "target": "Sample City"}])
    (record,) = _pending(seeded)
    _gate(seeded, True)
    seeded.start()                                                         # still waiting: not asked twice
    assert [op["text"] for rec in _pending(seeded) for op in rec["operations"]] == [
        "Andrei (Person), city: Sample City", "Andrei LIVES_IN Sample City", "Sample City (City)"]
    seeded.store._items = {record["id"]: seeded.store._items[record["id"]]}
    assert _decide(seeded, record["id"], False).json()["status"] == "rejected"
    seeded.start()
    (asked,) = _pending(seeded)
    assert asked["origin"] == "graph_seed" and [op["text"] for op in asked["operations"]] == ["Sample City (City)"]


def test_a_public_install_neither_writes_nor_asks_about_the_start_up_facts(seeded, monkeypatch):
    monkeypatch.setenv("NERVA_PUBLIC_PROFILE", "1")
    _gate(seeded, True)
    seeded.start()
    assert _pending(seeded) == [] and seeded.graph.list_entities() == []


def test_a_start_up_fact_the_owner_deleted_on_the_map_is_not_asked_about(seeded):
    """H206: the deletion outlives the restart, also when approval was switched on meanwhile."""
    seeded.start()
    assert seeded.client.delete("/api/kg/entities/Sample City", headers=ADMIN).json()["durable"] is True
    _gate(seeded, True)
    seeded.start()
    (record,) = _pending(seeded)
    assert [op["text"] for op in record["operations"]] == ["Andrei (Person), city: Sample City"]


def test_an_entity_the_owner_edited_is_put_back_and_the_other_start_up_facts_are_still_asked_about(seeded):
    seeded.start()
    edit = {"name": "Andrei", "type": "Colleague", "properties": {"city": "Elsewhere"}}
    assert seeded.client.post("/api/kg/entities", json=edit, headers=ADMIN).json()["durable"] is True
    _gate(seeded, True)
    seeded.start()
    assert seeded.graph.get_entity("Andrei")["properties"] == {"city": "Elsewhere"}
    (record,) = _pending(seeded)
    assert [op["text"] for op in record["operations"]] == ["Sample City (City)", "Andrei LIVES_IN Sample City"]


def test_an_edit_on_the_map_that_waited_is_kept_across_a_restart_once_approved_and_not_before(seeded):
    _gate(seeded, True)
    seeded.start()
    edit = {"name": "Boromir", "type": "person", "properties": {"rank": "captain"}}
    assert seeded.client.post("/api/kg/entities", json=edit, headers=ADMIN).status_code == 202
    seeded.start()
    assert seeded.graph.get_entity("Boromir") is None
    (record,) = [r for r in _pending(seeded) if r["origin"] == "kg_api"]
    assert _decide(seeded, record["id"]).status_code == 200
    seeded.start()
    assert seeded.graph.get_entity("Boromir")["properties"] == {"rank": "captain"}


def test_the_hub_asks_about_the_start_up_facts_once_its_ledger_is_open():
    source = (repo_root / "agents/core/orchestrator.py").read_text(encoding="utf-8")
    opened = source.index('MemoryProposalStore, _dp("learning", "memory_proposals.json")')
    assert "await asyncio.to_thread(hold_seed, self)" in source[opened:opened + 1600]


# ── folders and Drive ───────────────────────────────────────────────────────

@pytest.fixture
def docs(graph_hub, monkeypatch):  # noqa: F811
    from agents.core.routers import onboarding

    # Outside the hub's home: a folder that holds Nerva's own data is not read into the search.
    folder = graph_hub.tmp.parent / f"{graph_hub.tmp.name}-notes"
    folder.mkdir()
    (folder / "office.md").write_text("The office closes at five on Fridays.", encoding="utf-8")
    monkeypatch.setattr(onboarding, "_configured_doc_folders", lambda: {"notes": str(folder)})
    monkeypatch.setattr(onboarding, "_local_docs_last", {"status": "never run"})
    graph_hub.folder = folder
    return graph_hub


def _index(hub):  # noqa: F811
    return hub.client.post("/api/local-docs/index", json={"key": "notes"}, headers=ADMIN)


def test_a_folder_is_read_into_memory_only_once_the_owner_approves_it(docs):
    _gate(docs, True)
    reply = _index(docs)
    assert reply.status_code == 202 and reply.json()["pending"] is True
    assert _index(docs).json()["proposal_id"] == reply.json()["proposal_id"]      # asked once
    assert len(docs.orch.memory.vectors.records) == 0
    _restart(docs)
    (record,) = _pending(docs)
    (op,) = record["operations"]
    assert op["files"] == ["office.md"] and op["chunks"] == 1 and "1 file(s)" in op["text"]
    assert _decide(docs, record["id"]).json()["proposal"]["operations"][0]["outcome"] == "added"
    assert len(docs.orch.memory.vectors.records) == 1
    assert docs.client.get("/api/local-docs", headers=ADMIN).json()["files_indexed"] == 1


def test_a_folder_that_changed_after_the_owner_read_the_request_is_not_indexed(docs):
    _gate(docs, True)
    pid = _index(docs).json()["proposal_id"]
    (docs.folder / "office.md").write_text("Something nobody reviewed.", encoding="utf-8")
    reply = _decide(docs, pid).json()
    assert reply["applied"] is False and reply["proposal"]["operations"][0]["outcome"] == "stale"
    second = _index(docs).json()["proposal_id"]
    assert _decide(docs, second, False).json()["status"] == "rejected"
    assert len(docs.orch.memory.vectors.records) == 0


def test_a_folder_is_not_indexed_when_the_request_cannot_be_held(docs):
    _gate(docs, True)
    docs.orch.memory_proposals = None
    assert _index(docs).status_code == 503 and len(docs.orch.memory.vectors.records) == 0


def test_with_the_switch_off_a_folder_is_indexed_at_once(docs):
    reply = _index(docs)
    assert reply.status_code == 200 and reply.json()["files_indexed"] == 1
    assert len(docs.orch.memory.vectors.records) == 1 and docs.store.list() == []


async def test_a_long_folder_run_says_indexing_and_leaves_its_receipt_when_it_ends(docs, monkeypatch):
    import asyncio

    from agents.core.learning import direct_memory

    monkeypatch.setattr(direct_memory, "INDEX_WAIT_S", 0.05)
    real, go_on = docs.orch.memory.remember, asyncio.Event()

    async def slow(text, **kwargs):
        await go_on.wait()
        return await real(text, **kwargs)

    docs.orch.memory.remember = slow
    _gate(docs, True)
    pid = _index(docs).json()["proposal_id"]
    reply = await docs.orch.decide_memory_proposal(pid, True)              # the hub's own loop, as a route runs it
    assert reply["applied"] is True and reply["proposal"]["operations"][0]["outcome"] == "indexing"
    # A hub that stops now cannot say what was stored.
    assert mp.MemoryProposalStore(docs.ledger).get(pid)["outcome"] == "uncertain"
    go_on.set()
    for _ in range(400):
        if docs.store.get(pid)["outcome"] != "indexing":
            break
        await asyncio.sleep(0.05)
    assert docs.store.get(pid)["outcome"] == "added" and len(docs.orch.memory.vectors.records) == 1


async def test_a_drive_import_waits_like_any_folder(docs, monkeypatch):
    from agents.core.ingestion import drive_sync

    class Sync:
        def available(self):
            return True

        async def sync(self):
            return {"ok": True, "dest": str(docs.folder)}

    monkeypatch.setattr(drive_sync.DriveAISync, "from_env", classmethod(lambda cls: Sync()))
    _gate(docs, True)
    await docs.orch._drive_ai_startup()
    await docs.orch._drive_ai_startup()                                    # the next start asks nothing new
    assert len(docs.orch.memory.vectors.records) == 0
    (record,) = _pending(docs)
    assert record["origin"] == "drive_import"
    assert _decide(docs, record["id"]).json()["applied"] is True
    assert len(docs.orch.memory.vectors.records) == 1


async def test_drive_files_the_owner_said_no_to_are_not_asked_about_or_stored_at_the_next_start(docs, monkeypatch):
    from agents.core.ingestion import drive_sync

    class Sync:
        def available(self):
            return True

        async def sync(self):
            return {"ok": True, "dest": str(docs.folder)}

    monkeypatch.setattr(drive_sync.DriveAISync, "from_env", classmethod(lambda cls: Sync()))
    _gate(docs, True)
    await docs.orch._drive_ai_startup()
    (record,) = _pending(docs)
    assert _decide(docs, record["id"], False).json()["status"] == "rejected"
    await docs.orch._drive_ai_startup()
    _gate(docs, False)                                                     # a no outlives the switch
    await docs.orch._drive_ai_startup()
    assert _pending(docs) == [] and len(docs.orch.memory.vectors.records) == 0
    (docs.folder / "office.md").write_text("The office closes at six on Fridays.", encoding="utf-8")
    await docs.orch._drive_ai_startup()                                    # other files, nothing said about them
    assert len(docs.orch.memory.vectors.records) == 1


# ── message exports, looked for every minute ────────────────────────────────

@pytest.fixture
def exports(graph_hub):  # noqa: F811
    from agents.core.ingestion.pipeline import IngestionPipeline
    from agents.core.ingestion.watcher import IngestionWatcher
    from agents.core.learning.direct_memory import archive_hold

    hub = graph_hub  # noqa: F811
    pipeline = IngestionPipeline(data_root=str(hub.tmp / "data"), output_root=str(hub.tmp / "archive"))
    pipeline.embedder.backend = "hash"
    hub.orch.ingestion_watcher = IngestionWatcher(
        data_root=str(hub.tmp / "data"), state_path=str(hub.tmp / "watcher.json"), pipeline=pipeline,
        hold=archive_hold(hub.orch))
    hub.chat = hub.tmp / "data" / "whatsapp" / "chat.txt"
    hub.chat.parent.mkdir(parents=True)
    hub.chat.write_text("[01.06.2026, 09:00:00] Ana Test: the office closes at five\n", encoding="utf-8")
    hub.archive = hub.tmp / "archive" / "archive.db"
    return hub


def test_new_message_exports_wait_and_are_asked_about_once(exports):
    check = exports.orch.ingestion_watcher.check_and_run
    _gate(exports, True)
    assert check() is False and check() is False
    assert not exports.archive.exists()
    _restart(exports)
    (record,) = _pending(exports)
    (op,) = record["operations"]
    assert record["origin"] == "archive_import" and op["messages"] == 1 and op["files"] == ["whatsapp/chat.txt"]
    assert "1 file(s), 1 message(s)" in op["text"]
    _gate(exports, False)                                                  # what waits is not imported around the owner
    assert check() is False and not exports.archive.exists()
    reply = _decide(exports, record["id"]).json()
    assert reply["applied"] is True and reply["proposal"]["operations"][0]["outcome"] == "added"
    assert exports.archive.exists() and len(exports.orch.ingestion_watcher.pipeline.messages) == 1
    assert check() is False                                                # imported: nothing new


def test_exports_that_changed_are_asked_about_again_and_never_imported_under_the_old_question(exports):
    check = exports.orch.ingestion_watcher.check_and_run
    _gate(exports, True)
    check()
    (first,) = _pending(exports)
    exports.chat.write_text("[01.06.2026, 09:00:00] Ana Test: something nobody reviewed\n", encoding="utf-8")
    assert _decide(exports, first["id"]).json()["proposal"]["operations"][0]["outcome"] == "stale"
    assert not exports.archive.exists()
    check()
    (second,) = _pending(exports)
    exports.chat.write_text("[01.06.2026, 09:00:00] Ana Test: and changed once more\n", encoding="utf-8")
    check()                                                                # the open question follows the files
    (third,) = _pending(exports)
    assert third["id"] != second["id"]
    assert _decide(exports, third["id"], False).json()["status"] == "rejected"
    _gate(exports, False)
    assert check() is False and _pending(exports) == [] and not exports.archive.exists()


def _name_the_owner(names):
    from agents.core.settings_db import put_category
    put_category("memory", {"export_owner_names": names})


def test_the_owner_s_names_make_a_new_question_that_says_how_many_messages_are_theirs(exports):
    check = exports.orch.ingestion_watcher.check_and_run
    _gate(exports, True)
    check()
    (first,) = _pending(exports)
    assert "1 message(s), 0 of them yours" in first["operations"][0]["text"]
    _name_the_owner("Ana Test")
    check()                                                                # the open question follows the names
    (second,) = _pending(exports)
    assert second["id"] != first["id"] and "1 of them yours" in second["operations"][0]["text"]
    assert _decide(exports, second["id"]).json()["proposal"]["operations"][0]["outcome"] == "added"
    assert [m.is_me for m in exports.orch.ingestion_watcher.pipeline.messages] == [True]
    _name_the_owner("Ana")                                                 # the same files, already imported
    assert check() is False and check() is False
    assert "0 of them yours" in _pending(exports)[0]["operations"][0]["text"]


def test_an_approval_given_under_other_names_imports_nothing(exports):
    _gate(exports, True)
    exports.orch.ingestion_watcher.check_and_run()
    (record,) = _pending(exports)
    _name_the_owner("Ana Test")
    assert _decide(exports, record["id"]).json()["proposal"]["operations"][0]["outcome"] == "stale"
    assert not exports.archive.exists()


@pytest.mark.parametrize("reject", [False, True])
def test_a_new_name_does_not_import_files_the_owner_refused_or_has_not_decided_on(exports, reject):
    check = exports.orch.ingestion_watcher.check_and_run
    _gate(exports, True)
    check()
    (record,) = _pending(exports)
    if reject:
        _decide(exports, record["id"], False)
    _gate(exports, False)
    _name_the_owner("Ana Test")
    assert check() is False and not exports.archive.exists()
    (again,) = _pending(exports)
    assert again["id"] != record["id"]
    assert _decide(exports, again["id"]).json()["applied"] is True and exports.archive.exists()


def test_exports_are_not_imported_when_they_cannot_be_held(exports):
    _gate(exports, True)
    exports.orch.memory_proposals = None
    assert exports.orch.ingestion_watcher.check_and_run() is False and not exports.archive.exists()


def test_the_hub_asks_before_its_every_minute_check_imports():
    source = (repo_root / "agents/core/orchestrator.py").read_text(encoding="utf-8")
    assert source.count("IngestionWatcher(") == 1 and "IngestionWatcher(hold=archive_hold(self))" in source


def test_with_the_switch_off_new_exports_are_imported_at_once(exports):
    assert exports.orch.ingestion_watcher.check_and_run() is True
    assert exports.archive.exists() and exports.store.list() == []


# ── notes saved into the vault ──────────────────────────────────────────────

@pytest.fixture
def vault(graph_hub, monkeypatch):  # noqa: F811
    root = graph_hub.tmp / "Sample Vault"
    graph_hub.inbox = root / "Journal" / "Inbox"
    graph_hub.inbox.mkdir(parents=True)
    monkeypatch.setenv("JARVIS_OS_VAULT_PATH", str(root))
    monkeypatch.setenv("JARVIS_OS_VAULT_INCLUDE", "Journal/Inbox")
    monkeypatch.setenv("JARVIS_OS_VAULT_INBOX", "Journal/Inbox")
    return graph_hub


def _save_note(hub, kind, title="Office hours"):  # noqa: F811
    if kind == "capture":
        return hub.client.post("/api/os/brain/capture", headers=ADMIN, json={
            "title": title, "content": "closes at five", "links": []})
    if kind == "project":
        return hub.client.post("/api/os/workshop/projects", headers=ADMIN, json={
            "title": title, "project": robot()})
    target = hub.client.get("/api/os/status", headers=ADMIN).json()["captureTarget"]
    return hub.client.post("/api/os/brain/chat-note", headers=ADMIN, json={
        "targetId": target["id"], "requestId": str(uuid.uuid4()), "title": title, "content": "closes at five"})


@pytest.mark.parametrize("kind", ["capture", "chat_note", "project"])
def test_a_note_for_the_vault_waits_and_is_written_as_it_was_read(vault, kind):
    _gate(vault, True)
    reply = _save_note(vault, kind)
    assert reply.status_code == 202, reply.text
    assert reply.json()["pending"] is True and list(vault.inbox.rglob("*.md")) == []
    (record,) = _pending(vault)
    (op,) = record["operations"]
    assert record["origin"] == "vault_note" and "Office hours" in op["text"]
    assert kind == "project" or op["note"] == "closes at five"
    receipt = _decide(vault, record["id"]).json()["proposal"]
    (note,) = vault.inbox.rglob("*.md")
    assert receipt["operations"][0]["outcome"] == "added" and receipt["record_id"].endswith(note.name)
    assert kind == "project" or "closes at five" in note.read_text(encoding="utf-8")


def test_a_note_is_not_written_into_another_vault_or_inbox_than_the_owner_was_shown(vault, monkeypatch):
    _gate(vault, True)
    pid = _save_note(vault, "capture").json()["proposal_id"]
    (vault.inbox.parent / "Other").mkdir()
    monkeypatch.setenv("JARVIS_OS_VAULT_INCLUDE", "Journal/Other")
    monkeypatch.setenv("JARVIS_OS_VAULT_INBOX", "Journal/Other")
    assert _decide(vault, pid).json()["proposal"]["operations"][0]["outcome"] == "stale"
    assert list(vault.inbox.parent.rglob("*.md")) == []


def test_a_note_sent_again_after_a_lost_answer_is_asked_about_once(vault):
    _gate(vault, True)
    target = vault.client.get("/api/os/status", headers=ADMIN).json()["captureTarget"]
    body = {"targetId": target["id"], "requestId": str(uuid.uuid4()), "title": "Office hours", "content": "x"}
    replies = [vault.client.post("/api/os/brain/chat-note", headers=ADMIN, json=body) for _ in range(2)]
    assert [reply.status_code for reply in replies] == [202, 202]
    assert len({reply.json()["proposal_id"] for reply in replies}) == len(_pending(vault)) == 1


@pytest.mark.parametrize("text", ["\u0103" * 100_000, "line\n" * 20_000, "\U0001f512" * 100_000])
def test_every_note_the_vault_accepts_can_wait_with_its_full_text(vault, text):
    _gate(vault, True)
    reply = vault.client.post("/api/os/brain/capture", headers=ADMIN, json={"title": "Long", "content": text})
    assert reply.status_code == 202, reply.text
    _restart(vault)
    assert _pending(vault)[0]["operations"][0]["note"] == text
    assert _decide(vault, reply.json()["proposal_id"]).json()["applied"] is True
    assert text.strip() in next(iter(vault.inbox.rglob("*.md"))).read_text(encoding="utf-8")


def test_a_note_too_large_to_be_held_is_refused_and_says_so(vault):
    _gate(vault, True)
    reply = vault.client.post("/api/os/brain/capture", headers=ADMIN,
                              json={"title": "Long", "content": "\x01" * 100_000})
    assert reply.status_code == 413
    assert reply.json() == {"ok": False, "reason": "too_large_to_review",
                            "error": "Not saved: this is too large to keep for your approval (limit 512 KiB)."}
    assert _pending(vault) == [] and list(vault.inbox.rglob("*.md")) == []


def test_with_the_switch_off_a_note_is_saved_at_once(vault):
    assert _save_note(vault, "capture").status_code == 200
    assert len(list(vault.inbox.rglob("*.md"))) == 1 and vault.store.list() == []


# ── situation awareness ─────────────────────────────────────────────────────

@pytest.fixture
def ambient(graph_hub):  # noqa: F811
    from agents.core.ambient.runtime import close_ambient_runtimes, get_ambient_runtime

    _set(graph_hub, "ambient.enabled", True)
    graph_hub.seen = lambda: get_ambient_runtime(graph_hub.orch).memory
    yield graph_hub
    close_ambient_runtimes()


def _observe(hub, event):  # noqa: F811
    return hub.seen().remember(_decision(event, event.source), event, _definition(event.source))["status"]


def test_a_new_kind_of_situation_waits_and_later_sightings_only_count(ambient):
    now = time.time()
    _gate(ambient, True)
    assert _observe(ambient, _digital("one", now)) == "held"
    assert _observe(ambient, _digital("two", now + 1)) == "held"           # asked once
    assert ambient.seen().list_situations() == [] and ambient.orch.bitemporal.current() == []
    _restart(ambient)
    (record,) = _pending(ambient)
    (op,) = record["operations"]
    assert record["origin"] == "situation_awareness" and "digital_signal_warning" in op["text"]
    assert "private-hostname" not in json.dumps(record)
    assert _decide(ambient, record["id"]).json()["proposal"]["operations"][0]["outcome"] == "added"
    assert [row["count"] for row in ambient.seen().list_situations()] == [1]
    assert _observe(ambient, _digital("three", now + 2)) == "remembered"    # known now: it only counts
    assert [row["count"] for row in ambient.seen().list_situations()] == [2] and _pending(ambient) == []


def test_a_situation_the_owner_rejected_is_not_asked_about_again(ambient):
    now = time.time()
    _gate(ambient, True)
    _observe(ambient, _digital("one", now))
    (record,) = _pending(ambient)
    assert _decide(ambient, record["id"], False).json()["status"] == "rejected"
    assert _observe(ambient, _digital("two", now + 1)) == "held"
    assert _pending(ambient) == [] and ambient.seen().list_situations() == []


def test_a_situation_whose_consent_was_withdrawn_meanwhile_is_not_kept(ambient):
    _gate(ambient, True)
    _observe(ambient, _camera("one", time.time()))
    (record,) = _pending(ambient)
    ambient.seen().purge(source="camera", consent_generation=3)
    assert _decide(ambient, record["id"]).json()["proposal"]["operations"][0]["outcome"] == "stale"
    assert ambient.seen().list_situations() == []


@pytest.mark.parametrize("tainted,status", [(False, "remembered"), (True, "held")])
def test_with_the_switch_off_only_a_situation_from_outside_waits(ambient, tainted, status):
    assert _observe(ambient, replace(_digital("one", time.time()), tainted=tainted)) == status
    assert [record["tainted"] for record in _pending(ambient)] == [True] * tainted


# ── what does not write into the owner's memory at all ──────────────────────

async def test_the_recall_self_test_keeps_its_made_up_facts_out_of_the_owners_store(monkeypatch):
    from agents.core.memory import manager

    def real_store(self):
        raise AssertionError("the self-test opened the hub's own store")

    monkeypatch.setattr(manager, "_configured_vector_backend", lambda: "sqlite")
    monkeypatch.setattr(manager.MemoryManager, "_init_sqlite", real_store)
    from agents.core.memory.eval import _recall_answer

    made = []
    real = manager.MemoryManager.__init__
    monkeypatch.setattr(manager.MemoryManager, "__init__",
                        lambda self, *a, **k: (real(self, *a, **k), made.append(self.vector_backend))[0])
    answer, _found = await _recall_answer("When does the office close?", ["The office closes at five."],
                                          case_id="c", top_k=1)
    assert made == ["memory"] and "five" in answer


async def test_facts_imported_on_the_command_line_are_queued_and_reach_no_store(graph_hub):  # noqa: F811
    """`nerva import apply` fills a queue file; the hub only offers it for review
    (tests/test_sw02_imported_memory_review.py), whatever the switch says. The Move In page fills
    the same file and hands it to the same review (tests/test_h642_migration_plan.py)."""
    from scripts import nerva_import

    fact = nerva_import.parse_memory_facts("- Name: Ana Test\n", "hermes", "MEMORY.md")[0]
    waiting = nerva_import.PendingMemoryStore(graph_hub.tmp / "imports" / "imports.db")
    assert waiting.enqueue(fact) and [row["status"] for row in waiting.list()] == [nerva_import.PENDING]
    readers = [file.relative_to(repo_root).as_posix() for file in (repo_root / "agents").rglob("*.py")
               if re.search(r"^[^#\n]*PendingMemoryStore\b", file.read_text(encoding="utf-8"), re.M)]
    assert sorted(readers) == ["agents/cli/import_cmd.py", "agents/core/learning/imported_memory.py",
                               "agents/core/migration_plan.py"]
    (record,) = _pending(graph_hub)
    assert record["reason"] == "imported_memory" and record["status"] == "pending"
    assert graph_hub.graph.get_entity("Ana Test") is None and _rings(graph_hub) == ([], [])


# ── nobody else writes ──────────────────────────────────────────────────────

#: Every function of the hub that calls a method that writes to a memory store, and what
#: stands between it and the store. A new line here is a decision, not a formality.
GATED = "waits while memory.write_approval is on"
APPLIED = "the write the owner approved, or a gated caller's own write"
STORE = "the store itself; its callers are listed"
OWN = "not covered by the switch: "
WRITERS = {
    "agents/core/ambient/memory.py:_record": APPLIED,
    "agents/core/ambient/memory.py:forget": APPLIED,                      # H425: the situations the owner reviewed
    "agents/core/ambient/memory.py:purge": OWN + "the owner withdrew the consent; it only removes",
    "agents/core/ambient/runtime.py:build_ambient_runtime": GATED,
    "agents/core/autonomy/reflection.py:_consolidate": GATED,
    "agents/core/autonomy/reflection.py:_consolidate_living_memory": GATED,
    "agents/core/autonomy/reflection.py:_put_core": GATED,
    "agents/core/autonomy_coordinator.py:loop": GATED,
    "agents/core/cognition/learning.py:record_correction": STORE,
    "agents/core/cognition/memory.py:encode": STORE,
    "agents/core/cognition/memory.py:reproject_stale": STORE,
    "agents/core/learning/background_review.py:_put_facts": GATED,
    "agents/core/learning/background_review.py:_run": GATED,
    "agents/core/learning/direct_memory.py:_mcp_still_allowed": APPLIED,
    "agents/core/learning/direct_memory.py:remember": GATED,
    "agents/core/learning/direct_memory.py:run": APPLIED,
    "agents/core/learning/direct_memory.py:write": APPLIED,
    "agents/core/learning/held_writes.py:_add_relation": APPLIED,
    "agents/core/learning/held_writes.py:write": APPLIED,
    "agents/core/learning/memory_proposals.py:_put_whole": APPLIED,
    "agents/core/learning/memory_proposals.py:apply": APPLIED,
    "agents/core/local_docs.py:__init__": APPLIED,
    "agents/core/local_docs.py:index": APPLIED,
    "agents/core/memory/eval.py:_recall_answer": OWN + "a self-test, in a store of its own",
    "agents/core/memory/entity.py:ingest_text": STORE,
    "agents/core/memory/graph.py:ensure_entity": STORE,
    "agents/core/memory/graph.py:replace_entity": STORE,
    "agents/core/memory/graph.py:draw": STORE,
    "agents/core/memory/incremental.py:catch_up": STORE,                  # what the timeline holds already (H432)
    "agents/core/memory/bitemporal.py:add_fact": STORE,
    "agents/core/memory/bitemporal.py:retract_entity": STORE,
    "agents/core/memory/graph.py:merge_entity": STORE,
    "agents/core/memory/graph_edits.py:restore": APPLIED,
    "agents/core/memory/incremental.py:ingest": STORE,
    "agents/core/memory/incremental.py:link": STORE,
    "agents/core/memory/incremental.py:unlink": STORE,
    "agents/core/memory/manager.py:_init_sqlite": STORE,                  # the same texts, for another model (H432)
    "agents/core/memory/manager.py:carry": OWN + "the owner moves what is stored already to another place (H432)",
    "agents/core/memory/providers.py:_catch_up": STORE,
    "agents/core/memory/providers.py:_send": STORE,
    "agents/core/memory/providers.py:add": STORE,
    "agents/core/memory/providers.py:change_if_current": STORE,
    "agents/core/memory/providers.py:pay": STORE,
    "agents/core/memory/providers.py:remove": STORE,
    "agents/core/memory/providers.py:take_back": STORE,                   # a move that failed (H600)
    "agents/core/memory/providers.py:remove_verified": STORE,
    "agents/core/memory/manager.py:_store_remembered": STORE,
    "agents/core/memory/manager.py:_write": GATED,
    "agents/core/memory/manager.py:add_fact": STORE,
    "agents/core/memory/manager.py:change_vector": STORE,
    "agents/core/memory/manager.py:forget": APPLIED,                      # H425: the copies the owner reviewed
    "agents/core/memory/manager.py:remember": STORE,
    "agents/core/memory/manager.py:restore_session_embeddings": STORE,
    "agents/core/memory/manager.py:store_embedding": STORE,
    "agents/core/memory/profile_extractor.py:process_conversation": OWN + "nothing in the hub calls it",
    "agents/core/memory/qdrant_store.py:change_if_current": STORE,
    "agents/core/memory/seed_graph.py:seed_graph": GATED,
    "agents/core/memory/store.py:remove_verified": STORE,
    "agents/core/memory_tool.py:_commit": GATED,
    "agents/core/memory_tool.py:_revert": OWN + "puts back a write whose record could not be saved",
    "agents/core/orchestrator.py:_record_interactions": GATED,
    "agents/core/orchestrator.py:_record_living_memory_after_turn": OWN + "a turn's hash and size, never its text",
    "agents/core/passive_capture.py:_graph": GATED,
    "agents/core/routers/dashboard.py:dashboard_today_entry_delete": OWN + "the owner removes a saved fact",
    "agents/core/routers/dashboard.py:dashboard_today_entry_edit": OWN + "the owner edits a saved fact",
    "agents/core/routers/jarvis_os.py:os_brain_capture": GATED,
    "agents/core/routers/jarvis_os.py:os_brain_chat_note": GATED,
    "agents/core/routers/jarvis_os.py:os_workshop_project_save": GATED,
    "agents/core/routers/jarvis_os.py:save_reviewed": APPLIED,
    "agents/core/routers/memory_kg.py:_kg_remove_entity": APPLIED,
    "agents/core/routers/memory_kg.py:_persist_consolidation": APPLIED,
    "agents/core/routers/memory_kg.py:_vector_remove": APPLIED,
    "agents/core/routers/memory_kg.py:kg_fact_feedback": OWN + "the owner judges a fact",
    "agents/core/routers/memory_kg.py:kg_merge_entities": OWN + "the owner says two names are one",
    "agents/core/routers/memory_kg.py:kg_retract_fact": OWN + "the owner takes a fact back",
    "agents/core/routers/memory_kg.py:kg_write": APPLIED,
    "agents/core/session_archive.py:_recall_back": OWN + "the owner takes back a chat's deletion",
    "agents/core/session_prune.py:_restore_chat": OWN + "the owner takes back a chat's deletion",
}
#: Methods that write to a memory store, matched on any receiver: a writer is found by what
#: it calls, not by how its variable is named.
METHODS = {"add_entity", "replace_entity", "ensure_entity", "delete_entity", "add_relation", "delete_relation",
           "add_fact", "retract_entity", "ingest_text", "record_correction", "seed_graph", "compare_and_set",
           "_store_remembered", "store_embedding", "change_vector", "change_if_current", "remember",
           "invalidate", "upsert", "update_value_by_id", "delete_by_id", "remove", "remove_verified", "add_verified", "erase", "adopt", "ingest", "update_records",
           "process_conversation", "check_and_run", "import_reviewed", "record_reviewed",
           "capture_inbox_note", "save_chat_note", "save_project",
           "learn", "state_fact", "end_entity", "merge_entities", "merge_entity", "retract", "feedback",      # H447
           "restore_session_embeddings"}
#: Names every set, queue and file uses too, counted on any receiver when the call fits what
#: the memory stores take: ``method: (parameters, how many are required)``.
EVERYDAY = {
    "add": (("record_id", "vector", "metadata", "mem_id", "content", "activation", "embed_version"), 2),
    "put": (("fact",), 1),
    "record": (("name", "entity_type", "source", "context", "ts", "save"), 1),
    "encode": (("mem_id", "content", "surprise", "nm"), 3),
}
#: Public methods of the stores that write nothing a proposal could hold.
READS = {"get", "search", "search_by_sender", "search_by_text_subset", "get_all", "get_by_id", "get_category",
         "search_bm25", "search_bm25_sync", "is_current", "recent", "get_entity", "get_relations", "last_error",
         "list_entities", "list_relations", "query", "stats", "as_of", "believed_as_of", "bounds",
         "current", "first_seen", "history", "known_as_of", "by_tier", "records", "added_at",
         "added_path", "chars", "digest_path", "list", "lock_path", "render", "source_for", "source_map",
         "has_text_digest", "status", "answered_or_waiting", "ended_with", "full_kinds", "holds_several",
         "kept_from", "knows", "proposals", "records_where", "resolve", "review_merge", "review_retraction", "rows_of", "slot_state",
         "trouble", "would_replace", "every", "search_words", "waiting", "texts_in", "answers",
         "relation_type"}
#: H447, too common as names to scan for: the timeline's own waiting list (a statement put
#: there is filed by nobody but the owner, who decides it), and drawing on the map what the
#: timeline already holds.
AFTER_REVIEW = {"propose", "hold_if_retracted", "decide", "merge", "link", "unlink", "sync", "redraw",
                "catch_up", "draw"}
#: What a forget or a session delete calls.
ERASES = {"clear", "clear_memory", "delete", "empty_in_memory", "forget", "remove_where",
          "take_back"}                                                         # H600: what a failed move had sent
#: Reads the ring's own file again; strength and tier of what is already there.
UPKEEP = {"locked", "refresh_for_prompt", "reload", "sync_from_disk", "adopt_without_lock",
          "access", "maintain", "consolidate", "reproject_stale", "close",
          "fill"}                                                              # H432: a text that is there gets its vector
#: Looked at, and not a memory store: ``file: receiver``. Explicit, so a new use is decided.
NOT_MEMORY = {
    "agents/core/orchestrator.py: cost_tracker",                          # what a call cost (H426: written off the turn)
    "agents/core/own_messages.py: waiting",                               # the marks still on their way to the disk (H426)
    "agents/core/session_access.py: waiting",                             # and who is speaking
    "agents/core/memory/providers.py: row['owes']",                       # the deletions a service still owes
    "agents/core/acquisition/research.py: self.store",
    "agents/core/ambient/memory.py: decay",                                # asks whether it can add
    "agents/core/autonomy/jobs_wake.py: self",                             # writes a timer's file (H459)
    "agents/core/ambient/memory.py: kg",                                   # and add_fact
    "agents/core/learning/evolution.py: store",
    "agents/core/skills/isolated_run.py: audit",                           # the intent log's line for a script's run
    "agents/core/routers/migration.py: log",                               # the audit log
    "agents/core/routers/media_backends.py: catalog",                      # the owner's own backends, an address each (H517)
    "agents/core/routers/voice.py: wake_setup",                            # the files of a wake word model (H602)
    "agents/core/routers/outside_agents.py: held",                         # the programs of others that take tasks (H421)
    "agents/core/workflows/engine.py: store",
    "agents/cli/client.py: had",                                          # the pieces of an answer that arrived
    "agents/cli/pets.py: store",
    "agents/core/environments/execution.py: self._processes",             # a program is kept, not a memory
    "agents/core/environments/terminal_sessions.py: self._held",           # the same
    "agents/core/environments/processes.py: _Log(self.folder, row['id'])",
    "agents/cli/trial.py: daily_trial",                                    # the trial's own record of results
    "agents/core/chat_wire.py: _open_wires",                               # sockets open now
    "agents/core/creative/export_render.py: MediaCatalog(root / 'media' / 'catalog.json')",
    "agents/core/hub_update.py: _ORDER",                                   # the order updates are read in
    "agents/core/owner_config.py: settings_audit",                         # the audit log's line for a setting
    "agents/core/routers/onboarding.py: settings_audit",                   # the receipt of a posture (H630)
    "agents/core/routers/owner_config.py: settings_audit",
    "agents/core/routers/stored_secrets.py: settings_audit",
    "agents/core/git_actions.py: book.rows",                               # what was done to a project in git (H186)
    "agents/core/git_actions.py: audit",
    "agents/core/routers/projects.py: repo_lanes",                          # a git worktree the owner takes away (H196)
    "agents/core/hub_update_apply.py: hub_update",
    "agents/core/llm/key_pools.py: meta['removed']",                       # the numbers of keys taken out
    "agents/core/mcp/review.py: self.manager.under_review",                # servers being looked at
    "agents/core/room_tool_log.py: log",                                   # what tools did in a room
    "agents/core/routers/key_pools.py: key_pools",
    "agents/core/llm/provider_probe.py: credential_states",               # what a service said about a key, no value (H290)
    "agents/core/llm/provider_report.py: credential_states",
    "agents/core/routers/mcp.py: watched",
    "agents/core/e2e_sync.py: self._org_skills",                           # folder names shared with the organisation
    "agents/core/skills/package_scan.py: store",                           # what a scan found and what followed
    "agents/core/_blender_export_child.py: bpy.data.objects",
    "agents/core/acquisition/runtime.py: bindings",
    "agents/core/acquisition/runtime.py: self.activation_hints",
    "agents/core/orchestrator.py: leases.LEASES",                          # the secrets a turn borrowed
    "agents/core/plugins/bank_csv.py: self.columns",                       # the columns of a bank's file
    "agents/core/plugins/bank_csv.py: self",
    "agents/core/agent.py: PROMPT_MEMO",
    "agents/core/agent_runtime.py: active",
    "agents/core/artifact_store.py: rows",
    "agents/core/autonomy/jobs.py: self.media",
    "agents/core/browser_runtime.py: self.journal",
    "agents/core/security/child_network.py: self._untold",                 # hosts already asked about
    "agents/core/browser_runtime.py: session",
    "agents/core/browser_session.py: self",
    "agents/core/channels/manager.py: self._platform_retired[cid]",
    "agents/core/channels/model_picker.py: selection_guards",             # the audit row of a vendor's data policy (H106)
    "agents/core/channels/pending_input.py: bucket",
    "agents/core/channels/pending_input_cards.py: card.selected",
    "agents/core/checkpoint_payloads.py: pending",
    "agents/core/checkpoint_windows_fs.py: owned",
    "agents/core/data_spaces.py: spaces",
    "agents/core/extensions/manifest.py: visiting",
    "agents/core/extensions/restored_commands.py: self.bindings",
    "agents/core/extensions/runtime.py: self.activation_hints",
    "agents/core/extensions/runtime.py: self.command_bindings",
    "agents/core/hermes_runtime/client.py: self._subscribers",
    "agents/core/hub_update.py: reasons",
    "agents/core/identity_manifest.py: store",
    "agents/core/llm/gemini_cache.py: self",
    "agents/core/llm/moa.py: call",                                        # a model's token counts, for the bill
    "agents/core/llm/nous_proxy.py: answer.pieces",                         # an answer on its way to a local program
    "agents/core/llm/responses_dialect.py: pending",
    "agents/core/llm/video_policy.py: client.event_hooks['request']",
    "agents/core/llm/vision_policy.py: backend.client.event_hooks['request']",
    "agents/core/observability/tool_events.py: listeners",
    "agents/core/office_export.py: cell",
    "agents/core/project_context.py: dirs",
    "agents/core/routers/acp.py: acp_sessions",
    "agents/core/routers/agents_api.py: agent_card",                       # an agent's picture
    "agents/core/routers/artifact_store.py: BinaryArtifactStore()",
    "agents/core/routers/canvas.py: _get_canvas()",
    "agents/core/routers/capture.py: _get_capture()",
    "agents/core/routers/composer_vision.py: conversation.active_images",
    "agents/core/routers/composer_vision.py: orch.memory.conversation.active_images",
    "agents/core/routers/hooks.py: store",
    "agents/core/routers/integrations.py: watcher",
    "agents/core/routers/market_watchlist.py: WatchlistStore()",
    "agents/core/routers/media_director.py: _get_director().registry",
    "agents/core/routers/pets.py: store",
    "agents/core/routers/plugins.py: ActivationHintStore()",
    "agents/core/routers/skill_taps.py: taps",
    "agents/core/routers/vault.py: _open_vault()",
    "agents/core/voice/cue_window.py: lines",
    "agents/core/voice/early_speech.py: self._clips",                      # the clips of an answer that wait to be heard (H527)
    "agents/core/voice/listening.py: self._held",
    "agents/core/voice/listening.py: self._subscribers",
    "agents/core/workspace/extract.py: stack[-1]",
    "agents/core/workspace/win_job_process.py: live_stdio",
    # The four everyday names, on something that is no memory store: logs, meters, queues, routes, catalogs.
    "agents/cli/extension_packages.py: waiting",                           # the members of a pack still to be asked about
    "agents/core/acquisition/runtime.py: self.ensure_promotion()",         # the installed packages (H028)
    "agents/core/routers/extension_packages.py: catalog",                  # the owner's sources of extensions (H356)
    "agents/core/routers/extension_packages.py: lifecycle",
    "agents/cli/nerva.py: guards",
    "agents/cli/nerva.py: settings_audit",
    "agents/core/acquisition/research.py: self",
    "agents/core/acquisition/resolver.py: self",
    "agents/core/acquisition/resolver.py: self._decisions",
    "agents/core/acquisition/runtime.py: broker.quarantine",
    "agents/core/agent.py: TOOL_EVENTS",
    "agents/core/archive_safe.py: plan",
    "agents/core/autonomy/reflection.py: audit",
    "agents/core/autonomy/reflection.py: self._run_store",
    "agents/core/channel_reply.py: self._audit",
    "agents/core/channels/batching.py: self._batch",
    "agents/core/channels/telegram.py: self._batch",
    "agents/core/channels/web.py: client.queue",
    "agents/core/channels/web.py: self.clients[cid].queue",
    "agents/core/codeintel/lsp/install.py: audit",
    "agents/core/cognition/honesty.py: self.index",
    "agents/core/cognition/learning.py: self.kc",
    "agents/core/cognition_trace.py: orch.quality",
    "agents/core/cognition_trace.py: orch.tracer",
    "agents/core/desktop_control.py: audit",
    "agents/core/env_alias.py: names",
    "agents/core/extensions/consent.py: catalog",
    "agents/core/extensions/runtime.py: self.catalog",
    "agents/core/extensions/submission.py: audit",
    "agents/core/extensions/submission.py: broker.quarantine",
    "agents/core/hooks/store.py: audit",
    "agents/core/hub_gateway_updates.py: log",
    "agents/core/observability/trace_export.py: TRACE_HISTORY",
    "agents/core/hub_update_apply.py: audit",
    "agents/core/kanban/dashboard_api.py: router",
    "agents/core/kernel/__init__.py: KERNEL_METRICS",
    "agents/core/kernel/__init__.py: loop_detector",
    "agents/core/learning/background_review.py: audit",
    "agents/core/learning/memory_proposals.py: audit",
    "agents/core/llm/custom_endpoint_service.py: selection_guards",
    "agents/core/llm/egress.py: EGRESS_MONITOR",
    "agents/core/llm/providers/install_service.py: selection_guards",
    "agents/core/mcp/client.py: process_guard",
    "agents/core/mcp/declared_env.py: audit",                             # the intent log
    "agents/core/media_gen.py: self._catalog",
    "agents/core/memory_tool.py: TOOL_EVENTS",
    "agents/core/memory_tool.py: audit",
    "agents/core/memory_tool.py: undo_store",
    "agents/core/observability/acquisition_reality.py: quarantine",
    "agents/core/observability/fault_injection.py: handle",
    "agents/core/observability/media_reality.py: ledger",
    "agents/core/observability/media_reality.py: self",
    "agents/core/observability/operator_reality.py: ledger",
    "agents/core/observability/operator_reality.py: self.ledger",
    "agents/core/power.py: assert_q",
    "agents/core/power.py: reply_q",
    "agents/core/routers/admin.py: sg",
    "agents/core/routers/codeintel.py: audit",
    "agents/core/routers/composer_vision.py: sg",
    "agents/core/routers/jobs.py: sg",
    "agents/core/routers/mcp.py: audit",
    "agents/core/routers/mesh.py: sg",
    "agents/core/routers/nous_portal.py: sg",
    "agents/core/routers/openai_compat.py: queue",
    "agents/core/routers/preferences.py: router",
    "agents/core/routers/skill_setup.py: audit",
    "agents/core/routers/skills.py: audit",
    "agents/core/routers/skills.py: orch.skills",
    "agents/core/routers/tools.py: audit",
    "agents/core/routers/workshop_handoff.py: snapshot_cache",
    "agents/core/routers/workshop_studio.py: router",
    "agents/core/routers/workshop_tasks.py: router",
    "agents/core/routers/workspace_approvals.py: router",
    "agents/core/routers/workspace_chat.py: queue",
    "agents/core/skills/consolidation.py: ledger",
    "agents/core/skills/curator.py: self._run_store",
    "agents/core/held_input.py: getattr(orch, 'intent_log', None)",      # H060: the signed log of stops and sends
    "agents/core/channels/pending_owner.py: getattr(orch, 'intent_log', None)",      # H226: how a prompt ended, never its words
    "agents/core/skills/switch_approval.py: intent_log",
    "agents/core/ui_plugins/store.py: audit",                              # the audit log's line for a UI plugin
    "agents/core/routers/ui_plugins.py: store",                            # the installed UI plugins, not a memory
    "agents/core/skills/publish_targets.py: audit",                        # the audit log's line for a publication
    "agents/core/skills/taps.py: audit",
    "agents/core/todo_tool.py: TOOL_EVENTS",
    "agents/core/turn_outcome.py: origin",
    "agents/core/turn_stops.py: collector",
    "agents/core/voice/clip_tool.py: catalog",
    "agents/core/voice/command_settings.py: log",
    "agents/core/voice/speak_tool.py: sink",
    "agents/core/worktrees.py: chunks",
    "agents/core/worktrees.py: _REMOVING",                                 # the trees a reclaim is taking away right now (H474)
    "agents/cli/skill_sources.py: skills",
    "agents/core/agent.py: only",
    "agents/core/desktop_control.py: KERNEL_METRICS",
    "agents/core/lifecycle_ledger.py: _current",
    "agents/core/lifecycle_ledger.py: run",
    "agents/core/lifecycle_ledger.py: self",
    "agents/core/mcp/oauth.py: self",
    "agents/core/memory/bitemporal.py: self._proposals",
    "agents/core/routers/gateways.py: registry()",
    "agents/core/routers/gateways.py: router",
    "agents/core/routers/mcp.py: _web()._get_mcp_rs()",
    "agents/core/routers/mcp.py: rs",
    "agents/core/session_runtime.py: self._claims",
    "agents/core/skills/curator_operations.py: log",
    "agents/core/turn_runtime.py: self._inside",
    "agents/core/turn_runtime.py: self._waiting",
    "agents/core/routers/skills.py: getattr(orch, 'intent_log', None)",
    "agents/core/skills/curator_operations.py: entry['pending_archive_ids']",
    "agents/core/skills/curator_operations.py: state['leftovers']",
    "agents/web.py: HTTP_METRICS",
    "agents/web.py: queue",
}


def _named_by_text(call):
    """The attribute a ``getattr(thing, "name")`` asks for."""
    if getattr(call.func, "id", "") == "getattr" and len(call.args) > 1 and isinstance(call.args[1], ast.Constant):
        return {call.args[1].value}
    return set()


def _fits(method, call):
    """Whether *call* (None: the method is only passed on) could be a store's *method*."""
    if call is None or any(isinstance(arg, ast.Starred) for arg in call.args) \
            or any(word.arg is None for word in call.keywords):
        return True
    names, required = EVERYDAY[method]
    given = len(call.args) + len(call.keywords)
    return required <= given <= len(names) and all(word.arg in names for word in call.keywords)


def _writers(root=repo_root):
    """``{file:function: the receivers it calls a store's method on}``."""
    found = {}

    def note(path, name, receiver):
        called_on = f"{path}: {ast.unparse(receiver)}"
        if called_on not in NOT_MEMORY:
            found.setdefault(f"{path}:{name}", set()).add(called_on)

    def walk(node, path, inside, call=None):
        """*call*: the call whose function *node* is."""
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inside = node.name
        if isinstance(node, ast.Attribute) and (
                node.attr in METHODS or node.attr in EVERYDAY and _fits(node.attr, call)):
            note(path, inside, node.value)
        if isinstance(node, ast.Call):
            for method in _named_by_text(node):
                if method in METHODS or method in EVERYDAY:
                    note(path, inside, node.args[0])
        for child in ast.iter_child_nodes(node):
            walk(child, path, inside, node if isinstance(node, ast.Call) and child is node.func else None)

    # Parsing is the slow part: a file is left out only when none of its lines can count.
    wanted = re.compile(rf"\b({'|'.join(sorted(METHODS))})\b|\.(put|record)\b"
                        r"|getattr\([^()]*(\([^()]*\))?[^()]*[\"'](add|put|record|encode)[\"']"
                        r"|\.add\b(?!\([^(),*]*\))"
                        r"|\.encode\b(?!\([^(),*]*(,[^(),*]*)?\))")
    for file in sorted((root / "agents").rglob("*.py")):
        source = file.read_text(encoding="utf-8")
        if wanted.search(source):
            walk(ast.parse(source), file.relative_to(root).as_posix(), "")
    return found


def test_the_profile_extractor_has_no_caller_in_the_hub():
    callers = [file.name for file in (repo_root / "agents").rglob("*.py")
               if "process_conversation(" in file.read_text(encoding="utf-8")]
    assert callers == ["profile_extractor.py"]


def test_every_line_that_writes_to_a_memory_store_is_known_and_says_what_gates_it():
    found = _writers()
    new = {name: sorted(called_on) for name, called_on in found.items() if name not in WRITERS}
    assert not new, ("a call that looks like a memory write. If it is one, gate it and list it in WRITERS; if the "
                     "receiver is no memory store, add it to NOT_MEMORY:\n"
                     + "\n".join(f"{name}: {called_on}" for name, called_on in sorted(new.items())))
    assert set(WRITERS) - set(found) == set()


def test_every_public_method_of_a_memory_store_is_known_as_a_write_or_not():
    """A store that learns a new way to be written to fails here until the scan looks for it."""
    from agents.core.cognition.memory import CoreMemory, LivingMemory, TieredMemory
    from agents.core.memory import (
        bitemporal,
        entity,
        graph,
        incremental,
        providers,
        qdrant_store,
        sqlite_vectors,
        store,
    )

    stores = (store.VectorStore, store.InMemoryVectorStore, store.MemoryStore, sqlite_vectors.SQLiteVectorStore,
              qdrant_store.QdrantVectorStore, providers.Beside, graph.InMemoryGraph, graph.Neo4jGraph, entity.EntityStore,
              bitemporal.BiTemporalKG, incremental.IncrementalKGUpdater, CoreMemory, LivingMemory, TieredMemory)
    methods = {(kind, name) for kind in stores for name in dir(kind)
               if not name.startswith("_") and callable(getattr(kind, name))}
    known = METHODS | set(EVERYDAY) | READS | ERASES | UPKEEP | AFTER_REVIEW
    assert {f"{kind.__name__}.{name}" for kind, name in methods if name not in known} == set()
    for kind, name in methods:                                             # and the everyday ones still take what is listed
        if name in EVERYDAY:
            names, required = EVERYDAY[name]
            taken = list(inspect.signature(getattr(kind, name)).parameters.values())[1:]
            assert {p.name for p in taken} <= set(names)
            assert sum(p.default is p.empty for p in taken) == required, (kind, name)


@pytest.mark.parametrize("line", [
    "manager = orch.memory; await manager.remember('x')",
    "orch.bitemporal.invalidate('a', 'b', 'c')",
    "await store.upsert('fact', 'name', 'Ana')",
    "await store.update_value_by_id(3, 'x')",
    "await store.delete_by_id(3)",
    "orch.memory.vectors.remove('id')",
    "user_core.adopt(['x'])",
    "index = orch.memory.vectors; index.add('id', [0.0], {})",
    "ring = getattr(living, 'user_core', None); ring.put('x')",
    "write = getattr(orch.memory, 'remember'); await write('x')",
    "await asyncio.to_thread(orch.entities.record, 'Ana')",
    "whatever.compare_and_set([], ['x'])",
    "orch.ingestion_watcher.check_and_run()",
    "engine.capture_inbox_note(cfg, 'a', 'b', [])",
    "index, x = orch.memory.vectors, 1; index.add('id', [0.0], {})",
    "for index in [orch.memory.vectors]: index.add('id', [0.0], {})",
    "whatever.vectors.change_if_current('id', 'r', 't')",
    "whatever['x'].add(record_id='id', vector=[0.0])",
    "whatever().put(cfg)",
    "whatever.record('Ana')",
    "whatever.encode('id', {}, 0.5)",
    "whatever.add(*cfg)",
    "engine(whatever.add)",
    "getattr(whatever(), 'put')(cfg)",
])
def test_a_new_writer_is_found_however_its_store_is_called(tmp_path, line):
    assert _planted(tmp_path, "async def sneak(orch, store, user_core, living, whatever, engine, cfg):\n"
                    + "".join(f"    {step.strip()}\n" for step in line.split("; "))) == {"sneak"}


def _planted(tmp_path, source):
    planted = tmp_path / "agents/core/new_feature.py"
    planted.parent.mkdir(parents=True)
    planted.write_text(source, encoding="utf-8")
    return {name.rpartition(":")[2] for name in _writers(tmp_path)}


def test_a_new_writer_is_found_when_a_class_or_a_helper_keeps_the_store(tmp_path):
    assert _planted(tmp_path, """
class Feature:
    def __init__(self, orch):
        self.index = orch.memory.vectors
        self._ring = orch.living.user_core

    def attribute(self):
        self.index.add('id', [0.0], {})

    def ring(self):
        self._ring.put('x')


def helper(anything):
    anything.add('id', [0.0], {})


def caller(orch):
    helper(orch.memory.vectors)
""") == {"attribute", "ring", "helper"}


def test_everyday_calls_of_the_same_names_are_not_writers(tmp_path):
    assert _planted(tmp_path, """
def everyday(seen, text, audit, queue):
    seen.add(text)
    text.encode('utf-8', 'ignore')
    text.encode()
    audit.record(actor='owner', action='x', why='y')
    queue.put_nowait(text)
""") == set()


def test_the_switch_is_listed_for_every_direct_origin():
    assert json.loads(json.dumps(sorted(mp.DIRECT))) == sorted(
        ["memory_tool", "remember_api", "remember_mcp", "kg_api", "consolidate_api", "local_docs", "drive_import",
         "archive_import", "vault_note"])
