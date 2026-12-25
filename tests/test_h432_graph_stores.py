"""H432 — the stores of the memory map: a default whose facts outlast a restart, the same answers from
Neo4j, and nothing lost or brought back when the owner goes from one to the other.

Sentences are filed as a turn files them, read through the hub's routes and recall, and a restart is a
new hub on the same profile. Neo4j is ``tests/support/fake_neo4j.py``."""

import asyncio
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agents"))

import agents.web as web  # noqa: E402
from agents.core import data_purge, paths, settings_db  # noqa: E402
from agents.core.memory import graph as graph_mod  # noqa: E402
from agents.core.memory.bitemporal import BiTemporalKG  # noqa: E402
from agents.core.memory.incremental import IncrementalKGUpdater  # noqa: E402
from agents.core.memory.manager import MemoryManager  # noqa: E402
from agents.core.orchestrator import Orchestrator  # noqa: E402
from tests.support.fake_neo4j import FakeNeo4j  # noqa: E402

SAID = ["Boromir works at Gondor. Boromir lives in Osgiliath.", "Faramir lives in Ithilien.", "Eowyn works at Rohan."]
LINES = {("Boromir", "works_at", "Gondor"), ("Boromir", "lives_in", "Osgiliath"),
         ("Faramir", "lives_in", "Ithilien"), ("Eowyn", "works_at", "Rohan")}
OWNER = {"X-Admin-Token": "t"}


class Hub:
    def __init__(self, root, neo4j, monkeypatch):
        self.root, self.neo4j, self.patch = root, neo4j, monkeypatch
        self.client = TestClient(web.app, headers=OWNER)

    def start(self, store="memory"):
        """The memory half of a hub, wired by the hub's own code."""
        self.patch.setenv("KNOWLEDGE_GRAPH_BACKEND", store)
        orch = Orchestrator.__new__(Orchestrator)
        orch._runtime_settings, orch.agents, orch.entities, orch.checkpoints = {}, {}, None, None
        orch.memory = MemoryManager(vector_backend="off")
        orch.bitemporal = BiTemporalKG(self.root / "bitemporal_kg.json")
        orch.kg_updater = IncrementalKGUpdater(orch.memory.graph, bitemporal=orch.bitemporal)
        orch._wire_fact_memory()
        self.patch.setattr(web, "orch", orch)
        self.orch = orch
        return self

    def say(self, *sentences):
        for text in sentences:
            self.orch.kg_updater.ingest(text)
        return self

    def forget(self):
        """Forget everything, files too; what it says is left."""
        reply = self.client.post("/api/admin/forget", json={"confirm": "FORGET"}).json()
        assert reply["ok"] is not bool(reply["not_erased"]), reply
        return reply["not_erased"]

    def names(self):
        return {e["name"] for e in self.client.get("/api/kg/entities", params={"limit": 500}).json()["entities"]}

    def lines(self):
        """Every line on the map, as its entities show them."""
        found = set()
        for name in self.names():
            for r in self.orch.memory.graph.get_relations(name, "outgoing"):
                found.add((name, r["relation"].lower(), r["target"]))         # Neo4j spells them in capitals
        return found

    def recall(self, question):
        hits = asyncio.run(self.orch.memory.hybrid_search(keyword=question, top_k=5))
        return [(hit.id, sorted(hit.sources)) for hit in hits]


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_root", lambda environ=None: tmp_path)
    monkeypatch.setattr(data_purge, "data_root", lambda environ=None: tmp_path)
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db", raising=False)
    monkeypatch.setenv("NERVA_PUBLIC_PROFILE", "1")                    # no built-in starter entities
    monkeypatch.setattr(web, "ADMIN_TOKEN", "t")
    with FakeNeo4j() as neo4j:
        monkeypatch.setattr(graph_mod, "NEO4J_URL", neo4j.url)
        yield Hub(tmp_path, neo4j, monkeypatch)


ASKED = ["Boromir", "Ithilien", "who works at Rohan", "where does Faramir live"]


@pytest.mark.parametrize("store", ["memory", "neo4j"])
def test_each_store_draws_and_recalls_the_same_now_and_after_a_restart(hub, store):
    told = hub.start(store).say(*SAID)
    assert told.lines() == LINES
    answers = [told.recall(q) for q in ASKED]
    assert answers[0][0][0] == "Boromir" or answers[0][1][0] == "Boromir"
    assert all(answers)
    again = hub.start(store)
    assert again.lines() == LINES and [again.recall(q) for q in ASKED] == answers
    # And after the owner moves to the other one.
    other = "neo4j" if store == "memory" else "memory"
    assert hub.start(other).lines() == LINES and [hub.recall(q) for q in ASKED] == answers


def test_what_was_learned_on_the_default_is_on_neo4j_when_the_owner_moves_there_and_back(hub):
    hub.start().say(*SAID[:2])
    assert hub.client.post("/api/kg/entities", json={"name": "Boromir", "type": "Person",
                                                     "properties": {"rank": "captain"}}).json()["ok"]
    assert hub.start("neo4j").lines() == {line for line in LINES if line[0] != "Eowyn"}
    assert hub.neo4j.nodes["Boromir"]["labels"] == ["Person"] and hub.neo4j.nodes["Boromir"]["props"]["rank"] == "captain"
    hub.say(SAID[2])
    assert hub.start("memory").lines() == LINES and hub.start("neo4j").lines() == LINES


def test_the_whole_hub_brings_neo4j_in_line_when_it_boots(hub, monkeypatch):
    from agents.core.config import JarvisConfig

    hub.start().say(*SAID)
    monkeypatch.setenv("KNOWLEDGE_GRAPH_BACKEND", "neo4j")
    monkeypatch.setattr("agents.core.memory.bitemporal.BiTemporalKG.__init__.__defaults__",
                        (hub.root / "bitemporal_kg.json",))
    orch = Orchestrator(JarvisConfig())
    assert len(orch.bitemporal.current()) == len(LINES)
    assert {(s, p.lower(), o) for s, p, o in hub.neo4j.lines} == LINES


def test_a_start_with_nothing_new_writes_nothing_to_neo4j(hub):
    hub.start().say(*SAID)
    hub.start("neo4j")
    written = hub.neo4j.written
    hub.start("neo4j")
    hub.start("neo4j")
    assert hub.neo4j.written == written


def test_a_line_the_owner_took_off_neo4j_stays_off_at_the_next_start(hub):
    hub.start("neo4j").say(*SAID)
    assert hub.client.delete("/api/kg/relations", params={
        "source": "Eowyn", "relation": "works_at", "target": "Rohan"}).status_code == 200
    assert ("Eowyn", "works_at", "Rohan") not in hub.start("neo4j").lines()


def test_what_the_owner_ended_elsewhere_is_not_on_neo4j_when_it_is_used_again(hub):
    hub.start("neo4j").say(*SAID)
    hub.start("memory").say("Faramir lives in Rivendell.")                  # moved house meanwhile
    assert hub.client.delete("/api/kg/entities/Eowyn").status_code == 200
    lines = hub.start("neo4j").lines()
    assert ("Faramir", "lives_in", "Rivendell") in lines and ("Faramir", "lives_in", "Ithilien") not in lines
    assert not [line for line in lines if line[0] == "Eowyn"] and "Boromir" in hub.names()


def test_what_was_said_while_neo4j_did_not_answer_reaches_it_later(hub):
    hub.start("neo4j").say(SAID[0])
    hub.neo4j.off = True
    hub.say(SAID[1])                                                       # it stopped while the hub ran
    assert hub.start("neo4j").say(SAID[2]).lines() == LINES                # a start on the stand-in
    hub.neo4j.off = False
    assert hub.start("neo4j").lines() == LINES


def test_a_catch_up_that_fails_half_way_is_done_at_the_next_start(hub, monkeypatch):
    hub.start().say(*SAID)
    with monkeypatch.context() as patch:
        patch.setattr(graph_mod, "DRAWN_AT_ONCE", 1)
        run = hub.neo4j.run

        def refuse(said, p):
            if p.get("source") == "Faramir":
                raise ValueError("no room")
            return run(said, p)

        patch.setattr(hub.neo4j, "run", refuse)
        assert ("Faramir", "lives_in", "Ithilien") not in hub.start("neo4j").lines()       # and the hub is up
    assert hub.start("neo4j").lines() == LINES


def test_a_forget_reaches_the_neo4j_the_owner_left_or_says_that_it_did_not(hub):
    hub.start("neo4j").say(*SAID)
    hub.start("memory")
    hub.neo4j.off = True
    _cleared, failed = asyncio.run(data_purge.clear_live_memory(hub.orch))
    assert any("Neo4j" in line and "still holds" in line for line in failed)
    _cleared, failed = asyncio.run(data_purge.clear_live_memory(hub.orch))       # asked again: still not done
    assert any("still holds" in line for line in failed)
    hub.neo4j.off = False
    _cleared, failed = asyncio.run(data_purge.clear_live_memory(hub.orch))
    assert not [line for line in failed if "Neo4j" in line] and hub.neo4j.nodes == {} == hub.neo4j.lines


def test_a_forget_never_empties_a_neo4j_at_another_address_than_the_one_used(hub, monkeypatch):
    hub.start("neo4j").say(*SAID)
    hub.start("memory")
    with FakeNeo4j() as somebody_else:
        monkeypatch.setattr(graph_mod, "NEO4J_URL", somebody_else.url)
        _cleared, failed = asyncio.run(data_purge.clear_live_memory(hub.orch))
        assert any("still holds" in line and "names another address" in line for line in failed)
        assert somebody_else.requests == 0 and hub.neo4j.lines


@pytest.mark.parametrize("used", ["memory", "neo4j"])
def test_a_forget_that_could_not_reach_neo4j_is_still_known_after_a_restart(hub, used):
    hub.start("neo4j").say(*SAID)
    hub.start(used)
    hub.neo4j.off = True
    assert any("Neo4j" in line or "knowledge-graph" in line for line in hub.forget())
    assert any("still holds" in line for line in hub.start("memory").forget())
    hub.neo4j.off = False
    assert hub.start("memory").forget() == [] and hub.neo4j.nodes == {} == hub.neo4j.lines


def test_what_is_said_after_a_forget_that_missed_neo4j_reaches_it_later(hub):
    hub.start("neo4j").say(*SAID)
    hub.neo4j.off = True
    assert hub.start("neo4j").forget()                                     # on the stand-in
    hub.say("Gimli lives in Moria.")
    hub.neo4j.off = False
    assert ("Gimli", "lives_in", "Moria") in hub.start("neo4j").lines()


def test_a_neo4j_this_profile_has_no_record_of_gets_the_facts_even_when_it_holds_something(hub):
    hub.start("neo4j").say(SAID[0])
    hub.start("memory").say(*SAID[1:])
    (hub.root / "cognition" / "graph_edits.json").unlink()                  # as a version before the record left it
    assert hub.start("neo4j").lines() == LINES


def test_a_line_drawn_after_a_forget_is_reached_by_the_next_one(hub):
    hub.start("neo4j").say(*SAID)
    assert hub.forget() == []
    assert hub.client.post("/api/kg/relations", json={"source": "Sam", "relation": "KNOWS", "target": "Frodo"}).json()["ok"]
    assert hub.start("memory").forget() == [] and hub.neo4j.lines == {}


def test_a_sentence_said_during_a_forget_does_not_draw_the_forgotten_ones_again(hub, monkeypatch):
    hub.start("neo4j").say("Sam's friend is Frodo.")
    hub.start("memory")
    empty = hub.orch.memory.graph_edits.forget_where_left
    monkeypatch.setattr(hub.orch.memory.graph_edits, "forget_where_left",
                        lambda: (hub.say("Sam's friend is Merry."), empty())[1])
    assert hub.forget() == [] and {line[2] for line in hub.lines()} == {"Merry"}


def test_what_is_said_after_a_forget_is_still_known_to_be_on_neo4j(hub):
    hub.start("neo4j").say(*SAID)
    assert hub.forget() == []
    hub.say(SAID[1])
    hub.start("memory").say("Faramir lives in Rivendell.")
    assert hub.start("neo4j").lines() == {("Faramir", "lives_in", "Rivendell")}
    assert hub.names() == {"Faramir", "Rivendell"}


def test_names_merged_on_the_default_are_one_on_neo4j_too(hub):
    hub.start("neo4j").say(*SAID, "Strider lives in Bree.")
    hub.start("memory").orch.bitemporal.merge_entities("Strider", "Aragorn", known=True)
    lines = hub.start("neo4j").lines()
    assert ("Aragorn", "lives_in", "Bree") in lines and "Strider" not in hub.names()


@pytest.mark.parametrize("store", ["memory", "neo4j"])
def test_after_a_forget_the_running_hub_recalls_nothing_and_writes_nothing_back(hub, store):
    hub.start(store).say(*SAID)
    reply = hub.client.post("/api/admin/forget", json={"confirm": "FORGET"}).json()
    assert reply["ok"] and "facts" in reply["live_stores_cleared"], reply
    assert not [hits for hits in map(hub.recall, ASKED) if hits] and hub.lines() == set()
    hub.say("Gimli lives in Moria.")
    assert hub.lines() == {("Gimli", "lives_in", "Moria")} == hub.start(store).lines()


def test_a_forget_touches_no_neo4j_that_nerva_never_wrote_to(hub):
    hub.neo4j._node("somebody else's")
    hub.start().say(*SAID)
    asyncio.run(data_purge.clear_live_memory(hub.orch))
    assert hub.neo4j.requests == 0 and list(hub.neo4j.nodes) == ["somebody else's"]
