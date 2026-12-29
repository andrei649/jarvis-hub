"""H206 — what the owner edits or deletes on the memory map is still so after a restart.

The default graph lives in memory and is rebuilt from the starter entities at every start,
so an edit used to be undone and a deleted starter entity used to come back. These tests
write through the real routes over a real ``MemoryManager`` in a temporary profile, start a
second ``MemoryManager`` on the same profile (the restart) and read it through the same
routes.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import agents.web as web
from agents.core import data_purge
from agents.core.memory import graph as graph_mod
from agents.core.memory.bitemporal import BiTemporalKG
from agents.core.memory.incremental import IncrementalKGUpdater
from agents.core.memory.manager import MemoryManager
from agents.core.memory.seed_graph import SEED_FACTS

# The starter names come from the product, never spelled here.
STARTERS = [fact[1] for fact in SEED_FACTS if fact[0] == "add_entity"]
FIRST, OTHER = STARTERS[0], STARTERS[3]


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("NERVA_HOME", str(tmp_path))
    for name in ("NERVA_PUBLIC_PROFILE", "JARVIS_PUBLIC_PROFILE"):
        monkeypatch.setenv(name, "0")
    monkeypatch.setenv("KNOWLEDGE_GRAPH_BACKEND", "memory")

    def start():
        memory = MemoryManager(vector_backend="off")
        bt = BiTemporalKG(tmp_path / "bitemporal_kg.json")
        orch = SimpleNamespace(memory=memory, bitemporal=bt, kg_updater=IncrementalKGUpdater(memory.graph, bt))
        monkeypatch.setattr(web, "orch", orch)
        return orch

    return SimpleNamespace(start=start, orch=start(), client=TestClient(web.app), home=tmp_path)


def _names(hub):
    return {e["name"] for e in hub.client.get("/api/kg/entities", params={"limit": 500}).json()["entities"]}


def _edit(hub, name, kind, properties=None):
    return hub.client.post("/api/kg/entities", json={"name": name, "type": kind, "properties": properties or {}})


def test_an_edit_on_the_map_is_kept_across_a_restart(hub):
    reply = _edit(hub, OTHER, "Bank", {"note": "edited here"}).json()
    assert reply["ok"] is True and reply["durable"] is True
    hub.start()
    entity = hub.client.get(f"/api/kg/entities/{OTHER}").json()["entity"]
    assert entity["type"] == "Bank" and entity["properties"] == {"note": "edited here"}


def test_a_deleted_starter_entity_does_not_come_back_at_the_next_start_or_the_one_after(hub):
    reply = hub.client.delete(f"/api/kg/entities/{FIRST}").json()
    assert reply["graph_deleted"] is True and reply["durable"] is True
    for _ in range(2):
        hub.start()
        assert FIRST not in _names(hub)
        rels = hub.client.get("/api/kg/map").json()["relations"]
        assert rels and not [r for r in rels if FIRST in (r["source"], r["target"])]
    assert set(STARTERS) - {FIRST} <= _names(hub)          # and nothing else went with it


def test_an_entity_deleted_and_then_made_again_comes_back_as_the_owner_made_it(hub):
    hub.client.delete(f"/api/kg/entities/{FIRST}")
    _edit(hub, FIRST, "Colleague", {"team": "blue"})
    hub.start()
    body = hub.client.get(f"/api/kg/entities/{FIRST}").json()
    assert body["entity"]["type"] == "Colleague" and body["entity"]["properties"] == {"team": "blue"}
    assert body["relations"] == []                          # the deleted one's relations stay deleted
    hub.client.delete(f"/api/kg/entities/{FIRST}")
    hub.start()
    assert FIRST not in _names(hub)


def test_the_name_of_a_deleted_memory_is_not_written_down(hub):
    hub.orch.kg_updater.ingest("Boromir works at Gondor.")
    _edit(hub, "Boromir", "person", {"rank": "captain"})
    kept = hub.home / "cognition" / "graph_edits.json"
    assert "Boromir" in kept.read_text(encoding="utf-8")
    hub.client.delete("/api/kg/entities/Boromir")
    assert "Boromir" not in kept.read_text(encoding="utf-8")
    hub.start()
    assert "Boromir" not in _names(hub)


def test_an_edited_entity_merged_into_another_does_not_come_back_beside_it(hub, monkeypatch):
    monkeypatch.setattr(web, "ADMIN_TOKEN", "t")
    _edit(hub, "Boro", "person", {"rank": "captain"})
    _edit(hub, "Boromir", "person", {"rank": "heir"})
    reply = hub.client.post("/api/kg/entities/merge", json={"name": "Boro", "into": "Boromir"},
                            headers={"X-Admin-Token": "t"})
    assert reply.status_code == 200 and reply.json()["map_updated"] is True, reply.text
    hub.start()
    assert "Boro" not in _names(hub)
    assert hub.client.get("/api/kg/entities/Boromir").json()["entity"]["properties"] == {"rank": "heir"}


def test_an_edit_that_cannot_be_written_down_says_so(hub, monkeypatch):
    from agents.core.memory import graph_edits

    def full(*_a, **_k):
        raise OSError("No space left on device")

    monkeypatch.setattr(graph_edits.GraphEdits, "_save", full)
    reply = _edit(hub, OTHER, "Bank")
    assert reply.status_code == 200
    assert reply.json()["ok"] is True and reply.json()["durable"] is False      # applied now, gone at restart
    gone = hub.client.delete(f"/api/kg/entities/{FIRST}").json()
    assert gone["graph_deleted"] is True and gone["durable"] is False


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"entities": [1], "deleted": "x"}',
                                  '{"entities": {"A": 3, "B": {"type": 4}}, "deleted": [1, {}]}'])
def test_a_damaged_record_never_stops_the_hub_from_starting(hub, text):
    path = hub.home / "cognition" / "graph_edits.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    hub.start()
    assert set(STARTERS) <= _names(hub)


def test_a_forget_erases_the_kept_edits_live_and_at_rest(hub):
    import asyncio

    _edit(hub, "Boromir", "person", {"rank": "captain"})
    asyncio.run(data_purge.clear_live_memory(hub.orch))
    data_purge.purge_data(str(hub.home), backup_first=False, memory=True)
    assert not (hub.home / "cognition" / "graph_edits.json").exists()
    _edit(hub, "Faramir", "person")                         # a write after the forget
    text = (hub.home / "cognition" / "graph_edits.json").read_text(encoding="utf-8")
    assert "Faramir" in text and "Boromir" not in text


def test_a_public_box_gets_no_starter_entities_and_still_keeps_an_edit(hub, monkeypatch):
    monkeypatch.setenv("NERVA_PUBLIC_PROFILE", "1")
    monkeypatch.setenv("JARVIS_PUBLIC_PROFILE", "1")
    _edit(hub, "Boromir", "person")
    hub.start()
    assert _names(hub) == {"Boromir"}


class _Neo4j(graph_mod.InMemoryGraph):
    """A graph that keeps its own data across starts, as a Neo4j server does."""


def test_a_graph_with_its_own_storage_is_not_given_back_a_deleted_starter(hub, monkeypatch):
    store = _Neo4j()
    monkeypatch.setattr(graph_mod.Neo4jGraph, "_check_connection", lambda self: True)
    monkeypatch.setattr("agents.core.memory.manager.create_graph", lambda backend=None: store)
    monkeypatch.setattr("agents.core.memory.manager.keeps_its_own_data", lambda graph: True)
    hub.start()
    assert _edit(hub, OTHER, "Bank").json()["durable"] is True
    hub.client.delete(f"/api/kg/entities/{FIRST}")
    hub.start()                                             # FIRST is what tells the seed "already done"
    assert FIRST not in _names(hub)
    saved = json.loads((hub.home / "cognition" / "graph_edits.json").read_text(encoding="utf-8"))
    assert saved["entities"] == {}                          # the server holds the edit, not a second copy


def test_an_edit_made_while_neo4j_is_unreachable_is_not_called_kept(hub, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_GRAPH_BACKEND", "neo4j")
    monkeypatch.setattr(graph_mod.Neo4jGraph, "_check_connection", lambda self: False)
    hub.start()
    assert _edit(hub, OTHER, "Bank").json()["durable"] is False


def test_an_edit_made_while_the_deletion_is_still_running_is_kept_as_the_map_shows_it(hub, monkeypatch):
    _edit(hub, "Boromir", "person", {"rank": "captain"})
    ending, again = hub.orch.bitemporal.end_entity, []

    def end_entity(name, **kw):
        again.append(_edit(hub, name, "person", {"rank": "heir"}).json())      # another window, in the middle
        return ending(name, **kw)

    monkeypatch.setattr(hub.orch.bitemporal, "end_entity", end_entity)
    hub.client.delete("/api/kg/entities/Boromir")
    assert again[0]["durable"] is True
    hub.start()
    assert hub.client.get("/api/kg/entities/Boromir").json()["entity"]["properties"] == {"rank": "heir"}


def test_of_two_edits_at_once_the_one_on_the_map_is_the_one_kept(hub, monkeypatch):
    from agents.core.memory import graph_edits

    record, later = graph_edits.GraphEdits.record_edit, []

    def overtaken(self, *args):
        if not later:
            later.append(True)
            _edit(hub, "Boromir", "person", {"rank": "heir"})      # written and recorded before the first is
        return record(self, *args)

    monkeypatch.setattr(graph_edits.GraphEdits, "record_edit", overtaken)
    _edit(hub, "Boromir", "person", {"rank": "captain"})
    live = hub.client.get("/api/kg/entities/Boromir").json()["entity"]["properties"]
    hub.start()
    assert hub.client.get("/api/kg/entities/Boromir").json()["entity"]["properties"] == live == {"rank": "heir"}


def test_one_text_no_file_encoding_holds_does_not_cost_the_edits_after_it(hub):
    half = TestClient(web.app, raise_server_exceptions=False)
    half.post("/api/kg/entities", content=b'{"name": "Half", "type": "thing", "properties": {"note": "\\ud83d"}}',
              headers={"Content-Type": "application/json"})
    assert _edit(hub, "Boromir", "person").json()["durable"] is True
    hub.start()
    assert "Boromir" in _names(hub)


@pytest.mark.parametrize("value", ["NaN", "1e999", '{"deep": [-Infinity]}'])
def test_a_number_no_reply_can_carry_does_not_break_the_list_of_entities_after_a_restart(hub, value):
    raw = TestClient(web.app, raise_server_exceptions=False)
    raw.post("/api/kg/entities", content='{"name": "Odd", "type": "thing", "properties": {"n": ' + value + "}}",
             headers={"Content-Type": "application/json"})
    hub.start()
    assert raw.get("/api/kg/entities", params={"limit": 500}).status_code == 200
