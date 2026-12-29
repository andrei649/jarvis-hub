"""H425 — a removal takes everything made from the record, exactly as it was reviewed, and none of it
is found again after the hub starts anew.

The routes, the approval queue and every store are the hub's own; the stores are opened again from
disk for each start. Qdrant is a stand-in on this machine."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from agents.core.ambient.memory import AmbientSituationMemory
from agents.core.ambient.runtime import situation_memory
from agents.core.autonomy import irreversible
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.cognition.memory import TieredMemory
from agents.core.ingestion.embedder import clear_process_cache
from agents.core.memory.bitemporal import BiTemporalKG
from agents.core.memory.decay import DecayMemory
from agents.core.memory.manager import TURN_MARK, MemoryManager
from tests.support.fake_qdrant import FakeQdrant
from tests.test_h33_situation_memory import _camera, _decision, _definition, _digital

ADMIN = {"X-Admin-Token": "owner-secret"}
CONSENT = "ambient-consent-camera-3"
SAID = "My locker code is in the blue notebook"


class World:
    """One profile. ``start()`` is the hub starting: only what is on disk is left."""

    def __init__(self, home, backend, queue):
        self.home, self.backend = home, backend
        self.orch = SimpleNamespace(audit=Mock(), checkpoints=None, _recall_purged=Mock(), get_setting=lambda _k, d=None: d,
                                    autonomy=AutonomyWorker(queue, policy=AutonomyPolicy(cap_per_action=50, daily_ceiling=200)))
        self.start()

    def start(self):
        clear_process_cache()
        self.orch.decay = DecayMemory(self.home / "decay.json")
        self.orch.bitemporal = BiTemporalKG(self.home / "bitemporal_kg.json")
        self.tiers = TieredMemory(path=self.home / "cognition" / "living_tiers.json")
        self.orch.cognition = SimpleNamespace(module=lambda _name: SimpleNamespace(tiers=self.tiers))
        self.orch.memory = MemoryManager(graph_backend="memory", vector_backend=self.backend)
        self.orch.memory.embed_turns = True

    def see(self, *events):
        """Ambient sensing notes these events, then is switched off."""
        memory = AmbientSituationMemory(self.home / "ambient" / "situations.db", decay=self.orch.decay, kg=self.orch.bitemporal)
        for event in events:
            memory.remember(_decision(event, event.source), event, _definition(event.source))
        memory.close()

    async def turn(self, mark, question, reply, chat="web-1"):
        """What a finished turn leaves behind; its tracking ID."""
        token = TURN_MARK.set(mark)
        try:
            await self.orch.memory.add_turn(chat, "user", question)
            await self.orch.memory.add_turn(chat, "assistant", reply)
        finally:
            TURN_MARK.reset(token)
        await self.orch.memory.flush_embeddings()
        item = f"turn:{chat}:{int(time.time() * 1000)}:{mark}"
        self.tiers.add(item, {"turn_ref": item, "text_sha256": "0" * 64})
        self.orch.decay.add(item, label="a turn")
        return item

    def post(self, body):
        return self.http.post("/api/memory/decay/forget", headers=ADMIN, json=body)

    def preview(self, item):
        reply = self.post({"id": item, "preview": True})
        assert reply.status_code == 200, reply.text
        assert SAID not in reply.text
        return reply.json()

    def ask(self, item):
        reply = self.post({"id": item, "confirm": True, "review": self.preview(item)["review"]})
        assert reply.status_code == 202, reply.text
        return int(reply.json()["pending"])

    def decide(self, task, decision):
        decided = asyncio.run(self.orch.autonomy.apply_decision(task, decision, decided_by="admin"))
        return asyncio.run(irreversible.execute(decided, orch=self.orch))

    def found(self, words):
        """What search memory finds, as the recall route answers."""
        hits = self.http.get("/api/memory/search", params={"q": words}).json()["results"]
        return sorted(hit["payload"]["metadata"]["text"] for hit in hits if "vector" in hit["sources"])

    def seen(self, at):
        """What the timeline says was true at that moment."""
        facts = self.http.get("/api/kg/facts/as-of", params={"at": at, "axis": "valid"}).json()["facts"]
        return sorted(fact["object"] for fact in facts if fact["predicate"] == "situation")

    def bytes(self):
        """The memory files as they are on disk."""
        names = {"decay.json", "living_tiers.json", "bitemporal_kg.json", "situations.db", "vectors.db"}
        return {path.name: path.read_bytes() for path in self.home.rglob("*") if path.name in names}


@pytest.fixture
def world(request, tmp_path, monkeypatch):
    from agents import web
    from agents.core.memory import conversation

    home = tmp_path / "home"
    (home / "ambient").mkdir(parents=True)
    monkeypatch.setenv("JARVIS_HOME", str(home))
    monkeypatch.setenv("NERVA_PUBLIC_PROFILE", "1")
    monkeypatch.setenv("EMBED_BACKEND", "hash")
    monkeypatch.setenv("EMBED_CACHE_DIR", str(tmp_path / "embeddings"))
    monkeypatch.delenv("VECTOR_DIMENSION", raising=False)
    monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
    monkeypatch.delenv("JARVIS_TASK_MEDIATION", raising=False)
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path / "chats")
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    queue = TaskQueue(str(tmp_path / "queue.db")).initialize()
    with FakeQdrant() as qdrant:
        monkeypatch.setenv("QDRANT_URL", qdrant.url)
        made = World(home, getattr(request, "param", "sqlite"), queue)
        made.qdrant = qdrant
        monkeypatch.setattr(web, "orch", made.orch)
        made.http = TestClient(web.app, client=("192.0.2.10", 4000))
        yield made
    queue.close()
    clear_process_cache()


@pytest.mark.parametrize("world", ["sqlite", "qdrant"], indirect=True)
def test_a_turn_goes_with_its_search_copies_and_is_not_found_after_a_restart(world):
    mine = asyncio.run(world.turn("a" * 16, SAID, "Noted, the blue notebook."))
    asyncio.run(world.turn("b" * 16, "The bins go out on Monday", "I will remind you."))
    assert SAID in world.found(SAID)
    before = world.bytes()
    plan = world.preview(mine)
    assert len(plan["search_copies"]) == 2 and {row["store"] for row in plan["search_copies"]} == {world.backend}

    rejected = world.decide(world.ask(mine), "reject")
    assert rejected["status"] == "refused" and world.bytes() == before
    assert SAID in world.found(SAID)

    done = world.decide(world.ask(mine), "accept")
    assert done["status"] == "ok" and done["audited"] is True
    assert done["removed"] == [mine] == done["removed_tiers"]
    assert done["removed_copies"] == [row["id"] for row in plan["search_copies"]]
    for _start in range(2):
        assert world.found(SAID) == ["I will remind you.", "The bins go out on Monday"]
        assert mine not in [row["id"] for row in world.orch.decay.ranking()] + [row["id"] for row in world.tiers.records()]
        world.start()


def test_a_consent_goes_with_its_situations_and_their_place_in_the_timeline(world):
    person, signal = _camera("event-one", 1_000), _digital("event-two", 1_020)
    world.see(person, _camera("event-three", 1_010), signal)
    kept = world.orch.bitemporal.add_fact("Ana", "lives_in", "Cluj", valid_from=900)
    assert world.seen(1_030) == ["anonymous_person_observation", "digital_signal_warning"]
    plan = world.preview(CONSENT)
    [situation] = plan["situations"]
    assert situation["kind"] == "anonymous_person_observation" and situation["count"] == 2 and len(situation["facts"]) == 1
    assert [row["id"] for row in plan["items"]] == [CONSENT, situation["id"]]

    before = world.bytes()
    world.decide(world.ask(CONSENT), "reject")
    assert world.bytes() == before

    done = world.decide(world.ask(CONSENT), "accept")
    assert (done["removed_situations"], done["removed_facts"]) == ([situation["id"]], situation["facts"])
    for _start in range(2):
        assert world.seen(1_030) == ["digital_signal_warning"]
        assert [fact["id"] for fact in world.orch.bitemporal.current(subject="Ana")] == [kept["id"]]
        with situation_memory(world.orch) as memory:
            assert [row["kind"] for row in memory.list_situations(include_contradicted=True)] == ["digital_signal_warning"]
            # The same event, delivered again, does not bring it back.
            assert memory.remember(_decision(person), person, _definition())["reason"] == "consent_replay_tombstone"
        world.start()


def test_a_fact_that_the_removed_situation_had_ended_stays_ended(world):
    world.see(_digital("one", 1_000, "info"), _digital("two", 1_020, "critical"))
    with situation_memory(world.orch) as memory:
        [latest] = [row["situation_id"] for row in memory.list_situations()]
    assert world.decide(world.ask(latest), "accept")["status"] == "ok"
    world.start()
    assert world.seen(1_010) == ["digital_signal_info"] and world.seen(1_030) == []


def test_anything_new_since_the_review_asks_for_another_one(world):
    world.see(_camera("one", 1_000))
    asked = world.ask(CONSENT)
    world.see(_camera("two", 1_010))
    assert world.decide(asked, "accept") == {"status": "refused", "reason": "review_changed"}
    turn = asyncio.run(world.turn("c" * 16, SAID, "Noted."))
    asked = world.ask(turn)
    asyncio.run(world.orch.memory.store_embedding("late", [0.5] * 768, {"text": "a late copy", "turn_ref": "c" * 16}))
    assert world.decide(asked, "accept")["reason"] == "review_changed"
    assert world.seen(1_030) and SAID in world.found(SAID)


@pytest.mark.parametrize("world", ["qdrant"], indirect=True)
def test_a_search_store_that_refuses_keeps_the_record_reviewable(world):
    turn = asyncio.run(world.turn("d" * 16, SAID, "Noted."))
    asked = world.ask(turn)
    world.qdrant.refuse.add("POST /points/delete")
    assert world.decide(asked, "accept") == {"status": "failed", "reason": "search_memory_not_cleared_review_again"}
    assert [row["id"] for row in world.preview(turn)["items"]] == [turn]      # still there to review again
    world.qdrant.refuse.add("POST /points/scroll")
    assert world.post({"id": turn, "preview": True}).status_code == 503       # an unknown set is not shown as exact
    world.qdrant.refuse.clear()
    assert world.decide(world.ask(turn), "accept")["status"] == "ok" and world.qdrant.records() == {}


def test_copies_in_the_profile_file_go_while_another_store_is_in_use(world):
    turn = asyncio.run(world.turn("e" * 16, SAID, "Noted."))
    world.backend = "memory"
    world.start()
    assert len(world.preview(turn)["search_copies"]) == 2
    assert world.decide(world.ask(turn), "accept")["status"] == "ok"
    world.backend = "sqlite"
    world.start()
    assert world.found(SAID) == []


@pytest.mark.parametrize("world", ["qdrant"], indirect=True)
def test_copies_in_a_qdrant_the_owner_left_are_named_and_go_too(world):
    """The choice of a store does not move what the one before it keeps (``nerva memory move`` does)."""
    turn = asyncio.run(world.turn("8" * 16, SAID, "Noted."))
    world.backend = "sqlite"
    world.start()
    copies = world.preview(turn)["search_copies"]
    left = f"qdrant at 127.0.0.1:{world.qdrant.port}/jarvis_memory"
    assert sorted((row["id"], row["store"]) for row in copies) == sorted((mem, left) for mem in world.qdrant.records())
    before = world.qdrant.records()
    world.decide(world.ask(turn), "reject")
    assert world.qdrant.records() == before
    done = world.decide(world.ask(turn), "accept")
    assert done["status"] == "ok" and sorted(done["removed_copies"]) == sorted(before) and done["deleted_later"] == []
    world.backend = "qdrant"
    world.start()
    assert world.qdrant.records() == {} and world.found(SAID) == []


@pytest.mark.parametrize("world", ["qdrant"], indirect=True)
def test_a_left_qdrant_that_does_not_answer_is_named_and_deletes_them_when_it_does(world):
    turn = asyncio.run(world.turn("9" * 16, SAID, "Noted."))
    world.backend = "sqlite"
    world.start()
    left = f"127.0.0.1:{world.qdrant.port}/jarvis_memory"
    away = {"POST /points/scroll", "POST /points/delete"}
    world.qdrant.refuse |= away
    plan = world.preview(turn)
    assert plan["search_copies"] == [] and plan["unread_places"] == [left]
    asked = world.ask(turn)
    assert world.orch.autonomy.queue.get(asked).payload["preview"]["deleted_when_they_answer"] == [left]
    world.qdrant.refuse.clear()
    assert world.decide(asked, "accept")["reason"] == "review_changed"       # it answers now: its copies can be named
    world.qdrant.refuse |= away
    done = world.decide(world.ask(turn), "accept")
    assert done["status"] == "ok" and done["deleted_later"] == [left] and len(world.qdrant.records()) == 2
    world.qdrant.refuse.clear()
    world.backend = "qdrant"
    world.start()
    assert world.found(SAID) == [] and world.qdrant.records() == {}


@pytest.mark.parametrize("world", ["qdrant"], indirect=True)
def test_copies_that_wait_on_this_computer_for_qdrant_are_named_once_and_go(world):
    """Also after the owner chose another store: they would be sent when Qdrant is chosen again."""
    world.qdrant.refuse.add("PUT /points")
    marks = ["6" * 16, "5" * 16]
    turns = [asyncio.run(world.turn(mark, SAID, "Noted.")) for mark in marks]
    for turn in turns:
        assert [row["store"] for row in world.preview(turn)["search_copies"]] == ["waiting for qdrant"] * 2
        assert world.decide(world.ask(turn), "accept")["status"] == "ok"
        world.backend = "sqlite"
        world.start()
    world.qdrant.refuse.clear()
    world.backend = "qdrant"
    world.start()
    assert world.found(SAID) == [] and world.qdrant.records() == {}


@pytest.mark.parametrize("world", ["qdrant"], indirect=True)
def test_a_copy_that_reaches_qdrant_after_the_review_is_still_the_copy_that_was_reviewed(world):
    """What waited is sent as soon as Qdrant takes it, also by the review itself."""
    turns = []
    for mark in ("3" * 16, "2" * 16):
        world.qdrant.refuse.add("PUT /points")
        turns.append(asyncio.run(world.turn(mark, SAID, "Noted.")))
        asked = world.ask(turns[-1])
        world.qdrant.refuse.clear()
        assert world.decide(asked, "accept")["status"] == "ok"
    assert world.found(SAID) == [] and world.qdrant.records() == {}
    world.qdrant.refuse.add("PUT /points")
    turn = asyncio.run(world.turn("1" * 16, SAID, "Noted."))
    world.qdrant.refuse.clear()
    plan = world.preview(turn)                                                # sends them, and shows where they are now
    assert [row["store"] for row in plan["search_copies"]] == ["qdrant"] * 2
    assert world.post({"id": turn, "confirm": True, "review": plan["review"]}).status_code == 202


def test_a_damaged_file_of_waiting_copies_stops_the_removal_and_says_so(world):
    turn = asyncio.run(world.turn("0" * 16, SAID, "Noted."))
    waiting = world.orch.memory._waiting_path()
    waiting.write_bytes(b"")                                                  # made, and nothing written in it yet
    asked = world.ask(turn)
    waiting.write_bytes(b"not a database" * 100)
    assert world.post({"id": turn, "preview": True}).status_code == 503
    assert world.decide(asked, "accept") == {"status": "failed", "reason": "search_memory_not_cleared_review_again"}
    waiting.unlink()
    assert SAID in world.found(SAID) and world.decide(world.ask(turn), "accept")["status"] == "ok"


@pytest.mark.parametrize("world", ["qdrant"], indirect=True)
def test_a_deleted_chat_leaves_nothing_that_waits_for_a_store_the_owner_left(world):
    world.qdrant.refuse.add("PUT /points")
    asyncio.run(world.turn("4" * 16, SAID, "Noted."))
    world.backend = "sqlite"
    world.start()
    asyncio.run(world.orch.memory.forget_session_embeddings("web-1"))
    world.qdrant.refuse.clear()
    world.backend = "qdrant"
    world.start()
    assert world.found(SAID) == [] and world.qdrant.records() == {}


@pytest.mark.parametrize("world", ["qdrant"], indirect=True)
def test_one_copy_kept_in_two_places_is_one_id_on_the_card(world):
    """The approval page refuses a card that names an ID twice."""
    turn = asyncio.run(world.turn("7" * 16, SAID, "Noted."))
    from agents.core.memory.sqlite_vectors import SQLiteVectorStore

    file = SQLiteVectorStore(world.orch.memory._vector_path, "other-model", 768)
    for copy in asyncio.run(world.orch.memory.turn_copies(["7" * 16]))[0][:1]:
        file.add(copy["id"], [0.5] * 768, copy["metadata"])
    plan = world.preview(turn)
    assert len(plan["search_copies"]) == 3
    ids = world.orch.autonomy.queue.get(asked := world.ask(turn)).payload["copy_ids"]
    assert len(ids) == len(set(ids)) == 2 and set(ids) == {row["id"] for row in plan["search_copies"]}
    assert world.decide(asked, "accept")["status"] == "ok"
    assert world.found(SAID) == [] and world.qdrant.records() == {}


def test_a_copy_that_was_still_waiting_to_be_made_is_never_made(world, monkeypatch):
    memory = world.orch.memory

    async def run():
        ready, embed = asyncio.Event(), memory.embed

        async def slow(text):
            await ready.wait()
            return await embed(text)

        monkeypatch.setattr(memory, "embed", slow)
        token = TURN_MARK.set("f" * 16)
        await memory.add_turn("web-1", "user", SAID)
        TURN_MARK.reset(token)
        await memory.forget_turns(["f" * 16])
        ready.set()
        await memory.flush_embeddings()

    asyncio.run(run())
    assert world.found(SAID) == []


def test_copies_from_before_the_mark_are_counted_not_guessed(world):
    asyncio.run(world.orch.memory.store_embedding("old", [0.5] * 768, {"text": SAID, "session": "web-1"}))
    old = "turn:web-1:1700000000000:0a1b2c3d"
    world.orch.decay.add(old, label="a turn")
    plan = world.preview(old)
    assert plan["search_copies"] == [] and plan["unmarked_copies"] == 1
    assert world.decide(world.ask(old), "accept")["removed_copies"] == []
    assert len(asyncio.run(world.orch.memory.session_embeddings("web-1"))) == 1


async def test_a_real_turn_marks_its_tracking_record_and_its_search_copies_alike(monkeypatch, tmp_path):
    from tests.golden_harness import make_golden_orchestrator

    monkeypatch.setenv("EMBED_BACKEND", "hash")
    monkeypatch.setenv("EMBED_CACHE_DIR", str(tmp_path / "embeddings"))
    monkeypatch.delenv("VECTOR_DIMENSION", raising=False)
    orch, _fake = await make_golden_orchestrator(monkeypatch, tmp_path)
    orch.memory.embed_turns = True
    monkeypatch.setattr(orch.cognition, "sub_enabled", lambda _name: True)
    monkeypatch.setattr(orch.memory, "_conversation_clean", lambda _sid: True)
    marks = []
    for question in ("Where did I leave the ladder", "And the drill"):
        await orch.handle_input(question)
        await orch.memory.flush_embeddings()
        mark = orch.last_living_memory_record["id"].rsplit(":", 1)[-1]
        marks.append(mark)
        copies, _unread = await orch.memory.turn_copies([mark])
        assert [copy["metadata"]["role"] for copy in copies] == ["user", "assistant"]
        assert copies[0]["metadata"]["text"] == question
    assert len(set(marks)) == 2 and TURN_MARK.get() is None
    assert json.dumps(orch.decay.ranking()).count(marks[0]) == 1
