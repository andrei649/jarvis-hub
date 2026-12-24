"""H605 — what the assistant was told is found again with its source, corrected and deleted, and each
step holds after the hub starts again: in the local store, in Qdrant and in curated memory.

The routes are the hub's own over real stores. Qdrant is a stand-in on this machine that answers the
REST calls Nerva makes; the embedding is the built-in one, which needs no model."""

import asyncio
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.ingestion.embedder import clear_process_cache  # noqa: E402
from agents.core.memory.manager import MemoryManager  # noqa: E402
from tests.support.fake_qdrant import FakeQdrant  # noqa: E402
from tests.test_h443_review_loop import ADMIN, hub  # noqa: E402,F401

OLD, NEW = "The boiler service is due in March", "The boiler service is due in October"


class World:
    """A hub over one store that outlives it."""

    def __init__(self, hub, backend, qdrant):  # noqa: F811
        self.hub, self.backend, self.qdrant, self.client = hub, backend, qdrant, hub.client
        self.start()

    def start(self):
        """The hub starts: nothing is left of the run before but what the store kept."""
        clear_process_cache()
        self.hub.orch.memory = MemoryManager(graph_backend="memory", vector_backend=self.backend)
        self.hub.orch.memory.conversation = self.hub.conv

    def remember(self, text, source="the rental contract"):
        reply = self.client.post("/api/memory/remember", json={"text": text, "metadata": {"source": source}})
        assert reply.status_code == 200, reply.text
        return reply.json()

    def recalled(self, query):
        hits = self.client.get("/api/memory/search", params={"q": query}).json()["results"]
        return [hit["payload"]["metadata"] for hit in hits if "vector" in hit["sources"]]

    def shown(self, query=""):
        reply = self.client.get("/api/memory/consolidate/preview", params={"q": query}).json()
        assert reply["vector_backend"] == self.backend
        return [row for row in reply["existing"] if row["persistable"]]

    def apply(self, op, row, text=None, headers=ADMIN):
        return self.client.post("/api/memory/consolidate/apply", headers=headers, json={
            "plan": [{"op": op, "target_id": row["id"], "text": text}], "existing": [row], "dry_run": False})


@pytest.fixture
def qdrant(monkeypatch):
    with FakeQdrant() as server:
        monkeypatch.setenv("QDRANT_URL", server.url)
        yield server


@pytest.fixture
def world(request, hub, qdrant, monkeypatch):  # noqa: F811
    from agents.core.memory.consolidation import ConsolidationEngine

    monkeypatch.setenv("NERVA_PUBLIC_PROFILE", "1")
    monkeypatch.setenv("EMBED_BACKEND", "hash")
    monkeypatch.setenv("EMBED_CACHE_DIR", str(hub.tmp / "embeddings"))
    monkeypatch.delenv("VECTOR_DIMENSION", raising=False)
    hub.orch.consolidation = ConsolidationEngine()
    yield World(hub, getattr(request, "param", "qdrant"), qdrant)
    clear_process_cache()


@pytest.mark.parametrize("world", ["sqlite", "qdrant"], indirect=True)
def test_a_fact_outlives_the_hub_and_so_do_its_correction_and_its_deletion(world):
    saved = world.remember(OLD)
    assert saved["verified"] is True
    other = world.remember("The bike is in the cellar", source="a chat")["id"]

    world.start()
    [found] = [row for row in world.recalled(OLD) if row["text"] == OLD]
    assert found["source"] == "the rental contract" and found["created_at"] > 0      # where it came from
    [row] = [row for row in world.shown(OLD) if row["id"] == saved["id"]]
    assert (row["origin"], row["created_at"]) == ("the rental contract", found["created_at"])

    assert world.apply("UPDATE", row, NEW).json()["persisted"]["UPDATE"] == 1
    world.start()
    [found] = [row for row in world.recalled(NEW) if row["text"] == NEW]
    assert found["source"] == "the rental contract" and found["corrected_at"] > found["created_at"]
    assert OLD not in [row["text"] for row in world.recalled(OLD)]

    latest = world.shown()                                          # without a question: the last written first
    assert [row["id"] for row in latest] == [saved["id"], other]
    assert world.apply("DELETE", latest[0]).json()["persisted"]["DELETE"] == 1
    world.start()
    assert [row["text"] for row in world.recalled(NEW)] == ["The bike is in the cellar"]


@pytest.mark.parametrize("call,op", [("POST /points/delete", "DELETE"), ("PUT /points", "UPDATE")])
def test_a_change_the_service_refused_is_not_reported_as_made(world, call, op):
    world.remember(OLD)
    [row] = world.shown()
    world.qdrant.refuse.add(call)
    reply = world.apply(op, row, NEW).json()
    assert reply["persisted"][op] == 0
    assert reply["skipped"][0]["reason"] == ("deleted_later" if op == "DELETE" else "store_error")
    assert [found["text"] for found in world.recalled(OLD)] == ([] if op == "DELETE" else [OLD])
    assert len(world.qdrant.records()) == 1
    world.qdrant.refuse.clear()
    world.start()
    # A refused correction left the text whole. A refused deletion is done as soon as it can be (H600).
    assert [found["text"] for found in world.recalled(OLD)] == ([] if op == "DELETE" else [OLD])
    assert len(world.qdrant.records()) == (0 if op == "DELETE" else 1)


def test_a_new_record_the_service_did_not_keep_is_kept_here_until_it_does(world):
    world.remember(OLD)
    [row] = world.shown()
    world.qdrant.refuse.add("PUT /points")
    assert world.apply("ADD", row, "The spare key is with Ana").json()["persisted"]["ADD"] == 1
    assert len(world.qdrant.records()) == 1
    assert world.recalled("The spare key is with Ana")[0]["text"] == "The spare key is with Ana"
    world.qdrant.refuse.clear()
    world.start()                                                          # and it arrives after a restart
    assert world.recalled(OLD) and len(world.qdrant.records()) == 2


def test_a_record_that_changed_since_it_was_shown_is_left_alone(world):
    world.remember(OLD)
    [seen] = world.shown()
    assert world.apply("UPDATE", seen, NEW).json()["persisted"]["UPDATE"] == 1
    for op in ("UPDATE", "DELETE"):
        reply = world.apply(op, seen, "The boiler was replaced").json()
        assert reply["persisted"][op] == 0 and reply["skipped"][0]["reason"] == "stale"
    assert [found["text"] for found in world.recalled(NEW)] == [NEW]


def test_only_the_owner_changes_what_qdrant_keeps_and_not_in_safe_mode(world, monkeypatch):
    from agents.core import safe_mode

    world.remember(OLD)
    [row] = world.shown()
    assert world.apply("DELETE", row, headers={}).status_code in (401, 403)
    monkeypatch.setattr(safe_mode, "enabled", lambda: True)
    assert world.apply("DELETE", row).status_code == 409
    assert len(world.qdrant.records()) == 1


def test_a_write_that_a_purge_overtook_is_taken_out_or_named(world, caplog):
    """The record of a write that landed after "forget everything" is removed; a refusal is an error in the log."""
    memory = world.hub.orch.memory
    real = memory.vectors.add

    def overtaken(*args):
        real(*args)
        memory._embed_generation += 1

    memory.vectors.add = overtaken
    assert asyncio.run(memory.remember(OLD)) is None and world.qdrant.records() == {}
    world.qdrant.refuse.add("POST /points/delete")
    assert asyncio.run(memory.remember(OLD)) is None
    assert "could not be removed" in caplog.text


def test_a_curated_fact_outlives_the_hub_and_so_do_its_correction_and_its_deletion(hub):  # noqa: F811
    from agents.core.cognition.memory import LivingMemory
    from agents.core.learning.core_block import render_core_block
    from agents.core.memory_tool import UndoStore, owner_add, owner_change

    def start():
        return LivingMemory(core_path=hub.tmp / "core.json", tiers_path=hub.tmp / "tiers.json",
                            user_path=hub.tmp / "user.json")

    undo, audit = UndoStore(hub.tmp / "undo.json"), hub.orch.intent_log
    source = {"session_id": "web-1", "turn": 3, "revision": "a" * 64, "role": "user"}
    owner_add(start(), "user", OLD, audit=audit, store=undo, source=source)
    owner_add(start(), "user", "Has a bike in the cellar", audit=audit, store=undo)
    living = start()
    assert OLD in render_core_block(living) and living.user_core.source_for(OLD) == source
    owner_change(living, "user", OLD, NEW, audit=audit, store=undo)
    living = start()
    assert NEW in render_core_block(living) and OLD not in render_core_block(living)
    owner_change(living, "user", NEW, audit=audit, store=undo)
    block = render_core_block(start())
    assert NEW not in block and OLD not in block and "Has a bike in the cellar" in block
