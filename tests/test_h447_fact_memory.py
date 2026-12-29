"""H447 — the fact timeline: temporal merge, trust that follows the owner's feedback, and
facts only the owner retracts.

Driven through what a person and a turn really use: the per-turn bookkeeping of a real
``Orchestrator`` (``_record_interactions``), the ``/api/kg/*`` and ``/api/memory/*`` routes
of the real app with its real guards, the ``search_memory`` tool the model calls, and the
long-term block recall puts in a prompt. A restart is a second store on the same file.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import random
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))

from agents import web  # noqa: E402
from agents.core.action_origin import bind_turn_action_origin, reset_action_origin  # noqa: E402
from agents.core.commands import Principal  # noqa: E402
from agents.core.memory.bitemporal import BiTemporalKG  # noqa: E402
from agents.core.memory.incremental import IncrementalKGUpdater  # noqa: E402
from agents.core.memory.manager import MemoryManager  # noqa: E402
from agents.core.orchestrator import Orchestrator, bind_turn_principal, reset_turn_principal  # noqa: E402

OWNER = {"X-Admin-Token": "t"}
OWNER_WEB = Principal(channel="web", admin=True)
GUEST_WEB = Principal(channel="web", admin=False)


class _Learning:
    def __getattr__(self, _name):
        return lambda *a, **k: None


def _hub(tmp_path):
    """The memory half of a hub, wired as ``Orchestrator.__init__`` wires it."""
    orch = Orchestrator.__new__(Orchestrator)
    orch._runtime_settings = {"memory.recall_enabled": True}
    orch._session_id_default = "web-1"
    orch.agents = {}
    orch.learning = _Learning()
    orch.memory = MemoryManager(graph_backend="memory", vector_backend="off")
    orch.bitemporal = BiTemporalKG(tmp_path / "bitemporal_kg.json")
    orch.kg_updater = IncrementalKGUpdater(orch.memory.graph, bitemporal=orch.bitemporal)
    orch.entities = None
    orch.memory_proposals = SimpleNamespace(is_clean=lambda sid: sid == "web-1")   # H443: a clean conversation
    orch.checkpoints = None
    orch.audit = SimpleNamespace(events=[], log=lambda event: orch.audit.events.append(event))
    orch._wire_fact_memory()
    return orch


@pytest.fixture
def hub(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("NERVA_PUBLIC_PROFILE", "1")          # no built-in starter entities
    monkeypatch.setattr(web, "ADMIN_TOKEN", "t")
    orch = _hub(tmp_path)
    monkeypatch.setattr(web, "orch", orch)
    client = TestClient(web.app)

    def restart():
        fresh = _hub(tmp_path)
        monkeypatch.setattr(web, "orch", fresh)
        box.orch = fresh
        return fresh

    box = SimpleNamespace(orch=orch, client=client, restart=restart, tmp=tmp_path)
    return box


@contextlib.contextmanager
def _as(principal, channel="web"):
    token = bind_turn_principal(principal)
    origin = bind_turn_action_origin(channel)
    try:
        yield
    finally:
        reset_action_origin(origin)
        reset_turn_principal(token)


def _say(hub, text, principal=OWNER_WEB):
    with _as(principal):
        hub.orch._record_interactions(text, {}, "ok")


def _facts(hub, **params):
    reply = hub.client.get("/api/kg/facts/as-of", params=params)
    assert reply.status_code == 200, reply.text
    return reply.json()["facts"]


def _objects(hub, subject, predicate="lives_in", **params):
    return [f["object"] for f in _facts(hub, subject=subject, predicate=predicate, **params)]


def _one(hub, subject, predicate="lives_in"):
    rows = _facts(hub, subject=subject, predicate=predicate)
    assert len(rows) == 1, rows
    return rows[0]


def _add(hub, subject, predicate, obj, headers=OWNER, **extra):
    return hub.client.post("/api/kg/facts", headers=headers,
                           json={"subject": subject, "predicate": predicate, "object": obj, **extra})


def _verdict(hub, fact_id, helpful, headers=OWNER):
    return hub.client.post(f"/api/kg/facts/{fact_id}/feedback", json={"helpful": helpful}, headers=headers)


def _review(hub, fact_id):
    reply = hub.client.get(f"/api/kg/facts/{fact_id}/affected", headers=OWNER)
    assert reply.status_code == 200, reply.text
    return reply.json()


def _retract(hub, fact_id, headers=OWNER, **body):
    body.setdefault("review", _review(hub, fact_id)["review"])
    return hub.client.post(f"/api/kg/facts/{fact_id}/retract", json=body, headers=headers)


def _found(hub, q):
    reply = hub.client.get("/api/memory/search", params={"q": q, "top_k": 20})
    assert reply.status_code == 200, reply.text
    return [r for r in reply.json()["results"] if str(r["id"]).startswith("fact:")]


def _texts(hub, q):
    return [r["payload"]["text"] for r in _found(hub, q)]


def _map(hub, subject):
    """The lines the live memory graph draws from one entity: (relation, target)."""
    reply = hub.client.get(f"/api/kg/entities/{subject}")
    rels = reply.json()["relations"] if reply.status_code == 200 else []
    return sorted((r["relation"], r["target"]) for r in rels if r["source"] == subject)


def _merge(hub, name, into, **body):
    return hub.client.post("/api/kg/entities/merge", json={"name": name, "into": into, **body}, headers=OWNER)


def _proposals(hub, status="pending"):
    reply = hub.client.get("/api/kg/facts/proposals", params={"status": status}, headers=OWNER)
    assert reply.status_code == 200, reply.text
    return reply.json()["proposals"]


# ── temporal merge ────────────────────────────────────────────────────────────

def test_a_fact_heard_twice_stays_one_fact(hub):
    _say(hub, "Dana lives in Cluj.")
    _say(hub, "As I said, Dana lives in Cluj.")
    assert _one(hub, "Dana")["seen"] == 2
    assert len(hub.orch.bitemporal.history("Dana")) == 1
    rels = hub.client.get("/api/kg/entities/Dana").json()["relations"]
    assert len(rels) == 1


def test_a_newer_fact_closes_the_older_one_and_the_map_follows(hub):
    _say(hub, "Dana lives in Cluj.")
    _say(hub, "Dana moved to Oradea.")
    assert _objects(hub, "Dana") == ["Oradea"]
    assert [f["object"] for f in hub.orch.bitemporal.history("Dana")] == ["Cluj", "Oradea"]
    rels = hub.client.get("/api/kg/entities/Dana").json()["relations"]
    assert [r["target"] for r in rels] == ["Oradea"]


def test_a_fact_about_the_past_learned_late_does_not_replace_the_present(hub):
    _add(hub, "Dana", "lives_in", "Cluj", valid_from=2000, ingested_at=2000)
    _add(hub, "Dana", "lives_in", "Iasi", valid_from=1000, ingested_at=3000)
    assert _objects(hub, "Dana") == ["Cluj"]
    assert _objects(hub, "Dana", at=1500) == ["Iasi"]
    # And one that falls inside the older stretch splits it, whatever the arrival order.
    _add(hub, "Dana", "lives_in", "Brasov", valid_from=1600, ingested_at=4000)
    assert [_objects(hub, "Dana", at=t) for t in (1500, 1700, 2500)] == [["Iasi"], ["Brasov"], ["Cluj"]]


def test_a_capture_about_the_past_is_not_drawn_on_the_map_of_the_present(hub):
    _say(hub, "Dana lives in Cluj.")
    hub.orch.kg_updater.ingest("Dana lives in Iasi.", ts=1000, source="capture:files")
    assert _objects(hub, "Dana", at=1500) == ["Iasi"] and _objects(hub, "Dana") == ["Cluj"]
    rels = hub.client.get("/api/kg/entities/Dana").json()["relations"]
    assert [r["target"] for r in rels] == ["Cluj"]


def test_two_likes_or_two_daughters_do_not_contradict_each_other(hub):
    _say(hub, "Dana likes Chopin. Dana likes Bach.")
    _say(hub, "Dana's daughter is Irina.")
    _say(hub, "Dana's daughter is Sanda.")
    assert sorted(_objects(hub, "Dana", "related_to")) == ["Bach", "Chopin"]
    assert sorted(_objects(hub, "Dana", "daughter")) == ["Irina", "Sanda"]


def test_the_same_statement_from_many_threads_is_one_fact(hub):
    kg = hub.orch.bitemporal
    threads = [threading.Thread(target=lambda: kg.learn("Dana", "lives_in", "Cluj", source="conversation"))
               for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert _one(hub, "Dana")["seen"] == 8
    assert len(BiTemporalKG(kg.path).history("Dana")) == 1


@pytest.mark.parametrize("spelling", ["Cluj", "cluj"])
def test_a_fact_said_to_have_begun_earlier_stays_one_fact(hub, spelling):
    _say(hub, "Dana lives in Cluj.")
    heard = _one(hub, "Dana")
    assert _add(hub, "Dana", "lives_in", spelling, valid_from=1000).status_code == 200
    row, = hub.orch.bitemporal.history("Dana")
    assert (row["object"], row["valid_from"], row["valid_to"], row["seen"]) == ("Cluj", 1000, None, 2)
    assert _objects(hub, "Dana", at=1500) == ["Cluj"]
    # What was believed before this was learned still reads as it was believed.
    then, = _facts(hub, subject="Dana", at=heard["ingested_at"], axis="known")
    assert then["valid_from"] == heard["valid_from"]
    assert _retract(hub, row["id"]).json()["restored"] is None
    for _ in range(2):
        assert _objects(hub, "Dana") == [] == _objects(hub, "Dana", at=1500)
        hub.restart()


def test_an_earlier_start_shortens_the_fact_before_it(hub):
    _add(hub, "Dana", "lives_in", "Iasi", valid_from=1000)
    _add(hub, "Dana", "lives_in", "Cluj", valid_from=3000)
    _add(hub, "Dana", "lives_in", "Cluj", valid_from=2000)
    assert [(f["object"], f["valid_from"], f["valid_to"]) for f in hub.orch.bitemporal.history("Dana")] == [
        ("Iasi", 1000, 2000), ("Cluj", 2000, None)]
    assert _retract(hub, _one(hub, "Dana")["id"]).json()["restored"]["object"] == "Iasi"
    assert _objects(hub, "Dana", at=2500) == ["Iasi"] == _objects(hub, "Dana")


def test_one_of_several_values_said_again_with_another_date_is_not_doubled(hub):
    _say(hub, "Dana's daughter is Irina.")
    _add(hub, "Dana", "daughter", "Irina", valid_from=1000, multi=True)
    _add(hub, "Dana", "daughter", "Sanda", valid_from=2000)          # needs no flag: the relation is known
    assert sorted(_objects(hub, "Dana", "daughter")) == ["Irina", "Sanda"]
    assert len(hub.orch.bitemporal.history("Dana", "daughter")) == 2


def test_somebody_elses_word_does_not_move_the_date_of_the_owners_fact(hub):
    _add(hub, "Dana", "lives_in", "Cluj", valid_from=2000)
    assert _add(hub, "Dana", "lives_in", "Cluj", valid_from=1000, headers={}).status_code == 200
    row, = hub.orch.bitemporal.history("Dana")
    assert (row["valid_from"], row["seen"], row["trust"]) == (2000, 2, 0.9)


@pytest.mark.parametrize("now, then, predicate", [
    ("Dana's wife is Elena.", "Dana's wife was Maria.", "wife"),
    ("Dana's boss is Ioana Pop.", "Years ago Dana's boss was Radu Ilie.", "boss"),
    ("Dana lives in Cluj.", "Years ago Dana moved to Iasi.", "lives_in"),
    ("Dana lives in Cluj.", "Dana moved to Iasi in 2010, as a student.", "lives_in")])
def test_a_sentence_about_the_past_does_not_replace_the_present(hub, now, then, predicate):
    _say(hub, now)
    present, drawn = _objects(hub, "Dana", predicate), _map(hub, "Dana")
    _say(hub, then)
    hub.orch.kg_updater.ingest(then, source="capture:files")
    for _ in range(2):
        assert _objects(hub, "Dana", predicate) == present
        hub.restart()
    _say(hub, f"{now} {then}")                                       # both in one message
    assert _objects(hub, "Dana", predicate) == present and _map(hub, "Dana") == drawn


def test_a_past_tense_sentence_alone_is_not_filed_and_a_move_is(hub):
    _say(hub, "Dana's wife was Maria.")
    assert _facts(hub, subject="Dana") == [] == _proposals(hub)
    _say(hub, "Dana lives in Cluj. Last month Dana moved to Oradea.")
    assert _objects(hub, "Dana") == ["Oradea"]
    _say(hub, "Dana moved to Arad three years ago.")                 # which of the two is later?
    held, = _proposals(hub)
    assert (held["object"], held["reason"]) == ("Arad", "unclear_time") and _objects(hub, "Dana") == ["Oradea"]


# ── entity resolution ─────────────────────────────────────────────────────────

def test_one_person_spelled_two_ways_is_one_entity(hub):
    _add(hub, "Dana  Pop", "lives_in", "Cluj", valid_from=1000)
    _add(hub, "dana pop", "lives_in", "Oradea", valid_from=2000)
    assert _objects(hub, "DANA POP") == ["Oradea"]
    assert {f["subject"] for f in hub.orch.bitemporal.history("dana pop")} == {"Dana  Pop"}


def test_merging_two_names_joins_their_timelines_and_keeps_joining_them(hub):
    _add(hub, "Dana Pop", "lives_in", "Cluj", valid_from=1000)
    _say(hub, "Dana works at Contoso.")
    _add(hub, "Dana", "lives_in", "Oradea", valid_from=2000)
    assert _objects(hub, "Dana Pop") == ["Cluj"]           # two people until the owner says otherwise

    refused = hub.client.post("/api/kg/entities/merge", json={"name": "Dana", "into": "Dana Pop"})
    assert refused.status_code == 401
    done = hub.client.post("/api/kg/entities/merge", json={"name": "Dana", "into": "Dana Pop"}, headers=OWNER)
    assert done.status_code == 200, done.text
    assert done.json()["facts_moved"] == 2 and done.json()["facts_closed"] == 1

    for _ in range(2):                                      # now, and after a restart
        assert _objects(hub, "Dana Pop") == ["Oradea"]
        assert _objects(hub, "Dana Pop", at=1500) == ["Cluj"]
        assert _objects(hub, "Dana", "works_at") == ["Contoso"]
        hub.restart()
    _say(hub, "Dana works at Fabrikam.")                    # the old name still lands on the person
    assert _objects(hub, "Dana Pop", "works_at") == ["Fabrikam"]
    assert _one(hub, "Dana Pop", "works_at")["subject"] == "Dana Pop"


def test_a_merge_moves_the_map_too_and_refuses_nonsense(hub):
    _say(hub, "Dana works at Contoso.")
    _say(hub, "Radu knows Dana.")
    _add(hub, "Dana Pop", "lives_in", "Cluj")
    merge = lambda **body: hub.client.post("/api/kg/entities/merge", json=body, headers=OWNER)  # noqa: E731
    assert merge(name="Dana", into="dana").status_code == 400
    assert merge(name="Dana", into="").status_code == 400
    assert merge(name="Nobody", into="Dana").status_code == 404
    assert merge(name="Dana", into="Dana Pop").status_code == 200
    assert hub.client.get("/api/kg/entities/Dana").status_code == 404
    rels = hub.client.get("/api/kg/entities/Dana Pop").json()["relations"]
    assert {(r["source"], r["relation"], r["target"]) for r in rels} == {
        ("Dana Pop", "works_at", "Contoso"), ("Dana Pop", "lives_in", "Cluj"), ("Radu", "related_to", "Dana Pop")}


@pytest.mark.parametrize("name, into", [("Dana Pop", "Dana"), ("Dana", "Dana Pop")])
def test_a_merge_does_not_let_a_capture_replace_what_the_owner_confirmed(hub, name, into):
    _add(hub, "Dana", "lives_in", "Cluj", valid_from=1000)
    hub.orch.kg_updater.ingest("Dana Pop lives in Oradea.", source="capture:files")
    review = _merge(hub, name, into, preview=True).json()
    assert [(p["object"], p["reason"]) for p in review["held"]] == [("Oradea", "contradicts_confirmed")]
    assert _objects(hub, "Dana Pop") == ["Oradea"] and _proposals(hub) == []      # a preview changes nothing
    done = _merge(hub, name, into, review=review["review"])
    assert done.status_code == 200, done.text
    for _ in range(2):
        assert _objects(hub, "Dana") == ["Cluj"] == _objects(hub, "Dana Pop")
        held, = _proposals(hub)
        assert (held["object"], held["contradicts"][0]["object"]) == ("Oradea", "Cluj")
        hub.restart()
    hub.client.post(f"/api/kg/facts/proposals/{held['id']}/decide", json={"approve": True}, headers=OWNER)
    assert _objects(hub, "Dana") == ["Oradea"]


def test_a_merge_does_not_let_a_capture_replace_the_owners_words_but_the_owner_may(hub):
    _say(hub, "Dana lives in Cluj.")
    hub.orch.kg_updater.ingest("Dana Pop lives in Oradea.", source="capture:files")
    _add(hub, "Dana P", "lives_in", "Arad")
    assert [p["reason"] for p in _merge(hub, "Dana Pop", "Dana").json()["held"]] == ["contradicts_own_words"]
    done = _merge(hub, "Dana P", "Dana").json()
    assert done["held"] == [] and [f["object"] for f in done["closed"]] == ["Cluj"]
    assert _objects(hub, "Dana") == ["Arad"]
    assert _map(hub, "Dana") == [("lives_in", "Arad")]               # the map follows what the merge closed


@pytest.mark.parametrize("name, into", [("Dana Pop", "Dana"), ("Dana", "Dana Pop")])
@pytest.mark.parametrize("sentence, predicate", [("lives in Cluj", "lives_in"), ("likes Bach", "related_to")])
def test_a_merge_does_not_bring_back_what_the_owner_retracted(hub, name, into, sentence, predicate):
    _say(hub, f"Dana {sentence}.")
    _retract(hub, _one(hub, "Dana", predicate)["id"])
    hub.orch.kg_updater.ingest(f"Dana Pop {sentence}.", source="capture:files")
    done = _merge(hub, name, into).json()
    assert [p["reason"] for p in done["held"]] == ["retracted_before"]
    for _ in range(2):
        assert _objects(hub, "Dana", predicate) == [] == _map(hub, into)
        assert len(_proposals(hub)) == 1
        hub.restart()


def test_a_merge_that_drops_a_retracted_fact_gives_its_time_back(hub):
    _say(hub, "Dana lives in Oradea.")
    _retract(hub, _one(hub, "Dana")["id"])
    hub.orch.kg_updater.ingest("Dana Pop lives in Cluj.", source="capture:files")
    hub.orch.kg_updater.ingest("Dana Pop moved to Oradea.", source="capture:files")
    done = _merge(hub, "Dana Pop", "Dana").json()
    assert [f["object"] for f in done["restored"]] == ["Cluj"] and _objects(hub, "Dana") == ["Cluj"]
    assert _map(hub, "Dana") == [("lives_in", "Cluj")]


def test_after_such_a_merge_a_home_is_still_one_at_a_time(hub):
    _say(hub, "Dana lives in Oradea.")
    _retract(hub, _one(hub, "Dana")["id"])
    _say(hub, "Dana lives in Arad.")
    hub.orch.kg_updater.ingest("Dana Pop lives in Cluj. Dana Pop moved to Oradea.", source="capture:files")
    assert {p["object"] for p in _merge(hub, "Dana Pop", "Dana").json()["held"]} == {"Oradea", "Cluj"}
    assert _objects(hub, "Dana") == ["Arad"]
    _say(hub, "Dana moved to Iasi.")
    assert _objects(hub, "Dana") == ["Iasi"]


def test_a_merge_is_refused_when_its_facts_changed_since_the_review(hub):
    _add(hub, "Dana", "lives_in", "Cluj", valid_from=1000)
    _add(hub, "Dana Pop", "lives_in", "Oradea", valid_from=2000)
    review = _merge(hub, "Dana Pop", "Dana", preview=True).json()
    assert [f["object"] for f in review["closed"]] == ["Cluj"]
    _add(hub, "Radu", "lives_in", "Iasi")                            # somebody else: still what was reviewed
    assert _merge(hub, "Dana Pop", "Dana", preview=True).json()["review"] == review["review"]
    _add(hub, "Dana", "lives_in", "Arad", valid_from=1500)
    assert _merge(hub, "Dana Pop", "Dana", review=review["review"]).status_code == 409
    assert _objects(hub, "Dana") == ["Arad"] and _objects(hub, "Dana Pop") == ["Oradea"]
    assert hub.client.post("/api/kg/entities/merge", json={"name": "Dana Pop", "into": "Dana", "preview": True}
                           ).status_code == 401


# ── recall reads the timeline ─────────────────────────────────────────────────

def test_recall_finds_what_is_true_now_and_still_does_after_a_restart(hub):
    _say(hub, "Dana lives in Cluj.")
    _say(hub, "Dana moved to Oradea.")
    for _ in range(2):
        assert _texts(hub, "where does dana live?") == ["Dana lives in Oradea"]
        hub.restart()                                        # the default graph starts empty
    assert _found(hub, "what is the weather") == []


async def test_the_model_reads_facts_through_its_search_tool_and_the_recall_block(hub):
    from agents.core.memory.rag_tool import register_search_memory

    _say(hub, "Dana lives in Cluj.")
    tools = {}
    server = SimpleNamespace(register_tool=lambda name, handler, **kw: tools.update({name: handler}))
    register_search_memory(server, lambda: hub.orch.memory.recall, trust=lambda _sid: "clean")
    result = await tools["search_memory"]({"query": "where does Dana live", "top_k": 5})
    assert [h["text"] for h in result["hits"]] == ["Dana lives in Cluj"]
    assert result["tainted"] is False
    with _as(OWNER_WEB):
        assert "Cluj" in await hub.orch._recall_block("where does Dana live?")


def test_a_fact_the_owner_did_not_say_is_recalled_as_untrusted(hub):
    hub.orch.kg_updater.ingest("Dana lives in Cluj", source="capture:files")
    row = _found(hub, "where does dana live")[0]
    assert row["tainted"] is True
    _verdict(hub, _one(hub, "Dana")["id"], True)             # the owner vouches for it
    assert _found(hub, "where does dana live")[0]["tainted"] is False


# ── trust follows the owner's feedback ────────────────────────────────────────

def test_feedback_moves_trust_reorders_recall_and_silences_a_distrusted_fact(hub):
    _say(hub, "Dana likes Chopin. Dana likes Bach.")
    chopin, bach = (next(f for f in _facts(hub, subject="Dana") if f["object"] == o) for o in ("Chopin", "Bach"))
    assert chopin["trust"] == bach["trust"]
    up = _verdict(hub, bach["id"], True)
    assert up.status_code == 200 and up.json()["fact"]["trust"] > bach["trust"]
    assert _texts(hub, "dana")[0] == "Dana related to Bach"
    for _ in range(2):
        down = _verdict(hub, chopin["id"], False)
    assert down.json()["recalled"] is False

    for _ in range(2):                                      # and the verdict survives a restart
        assert _texts(hub, "dana") == ["Dana related to Bach"]
        # Withheld from recall is not deleted: the owner still sees it and can bring it back.
        assert sorted(_objects(hub, "Dana", "related_to")) == ["Bach", "Chopin"]
        hub.restart()
    for _ in range(3):
        _verdict(hub, chopin["id"], True)
    assert len(_texts(hub, "dana")) == 2


def test_trust_stays_within_bounds_and_only_the_owner_moves_it(hub):
    _say(hub, "Dana lives in Cluj.")
    fact = _one(hub, "Dana")
    assert _verdict(hub, fact["id"], True, headers={}).status_code == 401
    assert _verdict(hub, fact["id"], "yes").status_code == 422
    assert _verdict(hub, 9999, True).status_code == 404
    for _ in range(15):
        high = _verdict(hub, fact["id"], True).json()["fact"]["trust"]
    for _ in range(15):
        low = _verdict(hub, fact["id"], False).json()["fact"]["trust"]
    assert (low, high) == (0.0, 1.0)


def test_hearing_it_again_does_not_raise_trust(hub):
    _say(hub, "Dana lives in Cluj.")
    before = _one(hub, "Dana")["trust"]
    for _ in range(5):
        _say(hub, "Dana lives in Cluj.")
    assert _one(hub, "Dana")["trust"] == before


# ── governed extraction ───────────────────────────────────────────────────────

def test_a_turn_cannot_overwrite_what_the_owner_confirmed(hub):
    _add(hub, "Dana", "lives_in", "Cluj")
    _say(hub, "Dana moved to Oradea.")
    assert _objects(hub, "Dana") == ["Cluj"]
    assert hub.client.get("/api/kg/entities/Oradea").status_code == 404
    held, = _proposals(hub)
    assert (held["object"], held["contradicts"][0]["object"]) == ("Oradea", "Cluj")

    decide = f"/api/kg/facts/proposals/{held['id']}/decide"
    assert hub.client.post(decide, json={"approve": True}).status_code == 401
    hub.restart()                                            # a held change waits across a restart
    done = hub.client.post(decide, json={"approve": True}, headers=OWNER)
    assert done.status_code == 200, done.text
    assert _objects(hub, "Dana") == ["Oradea"] and _proposals(hub) == []
    assert hub.client.post(decide, json={"approve": True}, headers=OWNER).status_code == 409


def test_text_from_outside_cannot_replace_what_the_owner_said_in_chat(hub):
    _say(hub, "Dana lives in Cluj.")
    hub.orch.kg_updater.ingest("Dana lives in Oradea.", source="capture:files")
    pasted = hub.client.post("/api/kg/ingest", json={"text": "Dana lives in Arad."}).json()
    assert pasted["added"] == 0 and pasted["held"][0]["object"] == "Arad"
    assert _objects(hub, "Dana") == ["Cluj"]
    assert {p["reason"] for p in _proposals(hub)} == {"contradicts_own_words"}
    _say(hub, "Dana moved to Oradea.")                       # the owner's own words still do
    assert _objects(hub, "Dana") == ["Oradea"]


def test_a_declined_change_is_not_proposed_again(hub):
    _add(hub, "Dana", "lives_in", "Cluj")
    _say(hub, "Dana moved to Oradea.")
    pid = _proposals(hub)[0]["id"]
    assert hub.client.post(f"/api/kg/facts/proposals/{pid}/decide", json={"approve": False},
                           headers=OWNER).status_code == 200
    hub.restart()
    _say(hub, "Dana moved to Oradea.")
    assert _proposals(hub) == [] and _objects(hub, "Dana") == ["Cluj"]


def test_a_user_token_is_not_the_owner_even_on_the_open_write_route(hub):
    _add(hub, "Dana", "lives_in", "Cluj")
    reply = _add(hub, "Dana", "lives_in", "Oradea", headers={})
    assert reply.status_code == 202 and reply.json()["fact"] is None
    assert _objects(hub, "Dana") == ["Cluj"]
    fresh = _add(hub, "Radu", "lives_in", "Iasi", headers={})
    assert fresh.status_code == 200
    assert _found(hub, "where does radu live")[0]["tainted"] is True


def test_a_user_cannot_say_a_relation_holds_several_values(hub):
    _add(hub, "Dana", "lives_in", "Cluj")
    assert _add(hub, "Dana", "lives_in", "Oradea", headers={}, multi=True).status_code == 202
    assert _objects(hub, "Dana") == ["Cluj"] and len(_proposals(hub)) == 1
    _add(hub, "Radu", "lives_in", "Iasi", headers={}, multi=True)    # nor for later: a move still closes it
    _say(hub, "Radu moved to Arad.")
    assert _objects(hub, "Radu") == ["Arad"]
    _add(hub, "Dana", "drives", "Dacia", multi=True)                 # the owner may, and it holds for all
    assert _add(hub, "Dana", "drives", "Ford", headers={}).status_code == 200
    assert sorted(_objects(hub, "Dana", "drives")) == ["Dacia", "Ford"]


def test_a_flood_of_changes_from_outside_leaves_room_for_the_owners_own(hub, monkeypatch):
    monkeypatch.setattr("agents.core.memory.bitemporal.MAX_PENDING", 3)
    _add(hub, "Radu", "lives_in", "Iasi")
    _say(hub, "Dana lives in Cluj.")
    replies = [_add(hub, "Dana", "lives_in", f"Town{i}", headers={}) for i in range(5)]
    assert [r.status_code for r in replies] == [202, 202, 202, 429, 429]
    hub.orch.kg_updater.ingest("Dana lives in Arad.", source="capture:files")      # another kind of source
    _say(hub, "Radu moved to Oradea.")
    waiting = _proposals(hub)
    assert (waiting[0]["subject"], waiting[0]["object"]) == ("Radu", "Oradea")     # the owner's own first
    assert "Arad" in [p["object"] for p in waiting] and len(waiting) == 5
    listed = hub.client.get("/api/kg/facts/proposals", headers=OWNER).json()
    assert listed["full"] == ["user"]
    hub.client.post(f"/api/kg/facts/proposals/{waiting[-1]['id']}/decide", json={"approve": False}, headers=OWNER)


def test_an_owners_new_fact_takes_the_old_line_off_the_map(hub):
    _say(hub, "Dana lives in Cluj.")
    _add(hub, "Dana", "lives_in", "Oradea")
    assert _map(hub, "Dana") == [("lives_in", "Oradea")]


def test_a_guest_turn_teaches_nothing(hub):
    _say(hub, "Dana lives in Cluj.", principal=GUEST_WEB)
    assert hub.orch.bitemporal.bounds()["count"] == 0 and _proposals(hub) == []


# ── the owner retracts ────────────────────────────────────────────────────────

def test_the_owner_sees_what_a_retraction_touches_and_the_older_fact_returns(hub):
    _say(hub, "Dana lives in Cluj.")
    _say(hub, "Dana moved to Oradea.")
    wrong = _one(hub, "Dana")
    before = wrong["ingested_at"]
    review = _review(hub, wrong["id"])
    assert review["fact"]["object"] == "Oradea" and review["restores"]["object"] == "Cluj"
    assert review["relation_on_map"] is True
    assert "Chats" in review["stays"]

    done = _retract(hub, wrong["id"])
    assert done.status_code == 200, done.text
    assert done.json()["restored"]["object"] == "Cluj"
    for _ in range(2):
        assert _objects(hub, "Dana") == ["Cluj"]
        assert _texts(hub, "where does dana live") == ["Dana lives in Cluj"]
        # Never true in the world, but the timeline still says what was believed back then.
        assert "Oradea" not in _objects(hub, "Dana", at=before)
        assert _objects(hub, "Dana", at=before, axis="known") == ["Oradea"]
        assert _objects(hub, "Dana", axis="known") == ["Cluj"]
        hub.restart()


@pytest.mark.parametrize("homes", [["Cluj", "Oradea"], ["Cluj", "Oradea", "Arad"], ["Cluj", "Oradea", "Cluj"],
                                   ["Cluj", "Oradea", "Cluj", "Oradea", "Arad"]])
def test_a_fact_brought_back_can_be_retracted_too(hub, homes):
    """Each retraction is final: the next different fact returns, and in the end nothing does."""
    for home in homes:
        _say(hub, f"Dana moved to {home}.")
    left = list(homes)
    while left:
        wrong = left[-1]
        left = [home for home in left if home != wrong]
        review = _review(hub, _one(hub, "Dana")["id"])
        assert review["fact"]["object"] == wrong
        assert (review["restores"] or {}).get("object") == (left[-1] if left else None)
        assert _retract(hub, review["fact"]["id"]).status_code == 200
        for _ in range(2):
            assert _objects(hub, "Dana") == left[-1:]
            assert _texts(hub, "where does dana live") == [f"Dana lives in {home}" for home in left[-1:]]
            assert wrong not in [f["object"] for f in hub.orch.bitemporal.history("Dana")
                                 if f.get("retracted_at") is None]
            hub.restart()
    _say(hub, f"Dana lives in {homes[0]}.")
    assert _objects(hub, "Dana") == [] and [p["reason"] for p in _proposals(hub)] == ["retracted_before"]


def test_a_retraction_covers_every_time_the_fact_was_held_true(hub):
    for at, home in ((1000, "Cluj"), (2000, "Oradea"), (3000, "Cluj")):
        _add(hub, "Dana", "lives_in", home, valid_from=at)
    review = _review(hub, _one(hub, "Dana")["id"])
    assert [(f["valid_from"], f["valid_to"]) for f in review["also"]] == [(1000, 2000)]
    _retract(hub, review["fact"]["id"])
    assert [_objects(hub, "Dana", at=t) for t in (1500, 2500, 3500)] == [[], ["Oradea"], ["Oradea"]]


def test_correcting_one_of_several_values_to_one_already_held_leaves_it_once(hub):
    _say(hub, "Dana likes Chopin. Dana likes Bach.")
    chopin = next(f for f in _facts(hub, subject="Dana") if f["object"] == "Chopin")
    done = _retract(hub, chopin["id"], replacement="Bach")
    assert done.status_code == 200 and done.json()["corrected"]["object"] == "Bach"
    bach = _one(hub, "Dana", "related_to")
    assert (bach["object"], bach["trust"]) == ("Bach", 0.9)
    assert _map(hub, "Dana") == [("related_to", "Bach")]
    _retract(hub, bach["id"])
    assert _objects(hub, "Dana", "related_to") == []


def test_a_correction_to_the_fact_that_follows_or_to_itself_makes_no_second_one(hub):
    _add(hub, "Dana", "lives_in", "Iasi", valid_from=1000)
    _add(hub, "Dana", "lives_in", "Cluj", valid_from=2000)
    iasi = hub.orch.bitemporal.history("Dana")[0]
    assert _retract(hub, iasi["id"], replacement="iasi").status_code == 400
    assert _retract(hub, iasi["id"], replacement="Cluj").status_code == 200
    assert _objects(hub, "Dana", at=1500) == ["Cluj"] and _one(hub, "Dana")["valid_from"] == 1000


def test_a_corrected_fact_can_be_retracted_and_what_was_corrected_stays_away(hub):
    _say(hub, "Dana lives in Kluj.")
    _retract(hub, _one(hub, "Dana")["id"], replacement="Cluj")
    assert _retract(hub, _one(hub, "Dana")["id"]).json()["restored"] is None
    assert _objects(hub, "Dana") == []


def test_another_user_cannot_draw_a_retracted_fact_on_the_map(hub):
    _say(hub, "Dana lives in Cluj.")
    _retract(hub, _one(hub, "Dana")["id"])
    body = {"source": "dana", "relation": "LIVES_IN", "target": "Cluj"}
    reply = hub.client.post("/api/kg/relations", json=body)
    assert reply.status_code == 202 and reply.json()["proposal"]["reason"] == "retracted_before"
    assert _map(hub, "Dana") == [] == _map(hub, "dana") and len(_proposals(hub)) == 1
    other = {"source": "Dana", "relation": "likes", "target": "Bach"}
    assert hub.client.post("/api/kg/relations", json=other).json() == {"ok": True}
    assert hub.client.post("/api/kg/relations", json=body, headers=OWNER).status_code == 200


def test_a_retraction_updates_the_live_map(hub):
    _say(hub, "Dana lives in Cluj.")
    _say(hub, "Dana moved to Oradea.")
    _retract(hub, _one(hub, "Dana")["id"])
    rels = hub.client.get("/api/kg/entities/Dana").json()["relations"]
    assert [r["target"] for r in rels] == ["Cluj"]


def test_a_correction_replaces_the_fact_over_the_same_stretch_of_time(hub):
    _add(hub, "Dana", "lives_in", "Kluj", valid_from=1000)
    done = _retract(hub, _one(hub, "Dana")["id"], replacement="Cluj")
    assert done.status_code == 200, done.text
    assert _objects(hub, "Dana") == ["Cluj"] == _objects(hub, "Dana", at=1500)
    assert _one(hub, "Dana")["valid_from"] == 1000


def test_only_the_owner_retracts_and_only_what_was_reviewed(hub):
    _say(hub, "Dana lives in Cluj.")
    fact = _one(hub, "Dana")
    url = f"/api/kg/facts/{fact['id']}/retract"
    review = _review(hub, fact["id"])["review"]
    assert hub.client.get(f"/api/kg/facts/{fact['id']}/affected").status_code == 401
    assert hub.client.post(url, json={"review": review}).status_code == 401
    assert hub.client.post(url, json={}, headers=OWNER).status_code == 422
    _verdict(hub, fact["id"], True)                          # it changed since the review
    assert hub.client.post(url, json={"review": review}, headers=OWNER).status_code == 409
    assert _objects(hub, "Dana") == ["Cluj"]
    assert _retract(hub, fact["id"]).status_code == 200
    assert hub.client.post(url, json={"review": review}, headers=OWNER).status_code == 409
    assert hub.client.get("/api/kg/facts/9999/affected", headers=OWNER).status_code == 404


def test_a_retracted_fact_is_not_learned_again_behind_the_owners_back(hub):
    _say(hub, "Dana lives in Cluj.")
    assert _retract(hub, _one(hub, "Dana")["id"]).status_code == 200
    hub.restart()
    _say(hub, "Dana lives in Cluj.")
    assert _objects(hub, "Dana") == [] and _found(hub, "where does dana live") == []
    assert [p["reason"] for p in _proposals(hub)] == ["retracted_before"]
    assert _add(hub, "Dana", "lives_in", "Cluj").status_code == 200      # the owner may say so
    assert _objects(hub, "Dana") == ["Cluj"]
    assert _proposals(hub) == []                             # which answers the question that waited
    _add(hub, "Dana", "lives_in", "Arad")
    _say(hub, "Dana moved to Cluj.")
    assert [p["reason"] for p in _proposals(hub)] == ["contradicts_confirmed"]


def test_a_retracted_fact_leaves_the_atlas_projection_and_a_cached_recall(hub):
    from agents.core.memory.atlas_snapshot import LegacyBiTemporalAdapter

    _say(hub, "Dana lives in Cluj.")
    state = hub.orch._recall_runtime()
    generation = state.generation
    _retract(hub, _one(hub, "Dana")["id"])
    assert state.generation > generation
    kg = hub.orch.bitemporal
    rows = kg.as_of(None, "Dana") + kg.known_as_of(9e9, "Dana")
    assert [LegacyBiTemporalAdapter().project(r) for r in rows] == []


def test_a_retraction_is_audited_by_id_only(hub):
    _say(hub, "Dana lives in Cluj.")
    fact = _one(hub, "Dana")
    done = _retract(hub, fact["id"])
    assert done.json()["audited"] is True
    said = [event.content_preview for event in hub.orch.audit.events if '"fact_id"' in event.content_preview]
    assert json.loads(said[-1])["fact_id"] == fact["id"] and "Dana" not in "".join(said)


def test_a_halted_kernel_refuses_every_owner_write(hub, monkeypatch):
    from agents.core.routers import memory_kg

    _add(hub, "Dana", "lives_in", "Cluj")
    fact = _one(hub, "Dana")
    review = _review(hub, fact["id"])["review"]
    monkeypatch.setattr(memory_kg, "_kg_kernel_denial", lambda *a, **k: "halted")
    post = lambda path, body: hub.client.post(path, json=body, headers=OWNER).status_code  # noqa: E731
    assert post(f"/api/kg/facts/{fact['id']}/feedback", {"helpful": False}) == 403
    assert post(f"/api/kg/facts/{fact['id']}/retract", {"review": review}) == 403
    assert post("/api/kg/entities/merge", {"name": "Dana", "into": "Radu"}) == 403
    assert post("/api/kg/facts/proposals/1/decide", {"approve": True}) == 403
    assert _one(hub, "Dana") == fact


def test_a_failed_save_leaves_the_fact_as_it_was(hub, monkeypatch):
    _say(hub, "Dana lives in Cluj.")
    fact, kg = _one(hub, "Dana"), hub.orch.bitemporal
    review = _review(hub, fact["id"])["review"]

    def full_disk():
        raise OSError("disk full")

    monkeypatch.setattr(kg, "_save", full_disk)
    url = f"/api/kg/facts/{fact['id']}"
    assert hub.client.post(f"{url}/retract", json={"review": review}, headers=OWNER).status_code == 503
    assert _verdict(hub, fact["id"], False).status_code == 503
    assert _one(hub, "Dana") == fact


def test_facts_written_before_this_version_still_read_and_retract(hub):
    path = hub.orch.bitemporal.path
    old = {"id": 1, "subject": "Dana", "predicate": "lives_in", "object": "Cluj", "valid_from": 10.0,
           "valid_to": None, "ingested_at": 10.0, "invalidated_at": None}
    path.write_text(json.dumps({"facts": [old], "seq": 1}), encoding="utf-8")
    hub.restart()
    row = _found(hub, "where does dana live")[0]
    assert row["tainted"] is True                            # nobody recorded who said it
    assert _retract(hub, 1).status_code == 200
    assert _objects(hub, "Dana") == []


def test_retracting_an_older_versions_fact_still_brings_back_the_one_it_replaced(hub):
    rows = [{"id": 1, "subject": "Dana", "predicate": "lives_in", "object": "Cluj", "valid_from": 10.0,
             "valid_to": 20.0, "ingested_at": 10.0, "invalidated_at": 20.0},
            {"id": 2, "subject": "Dana", "predicate": "lives_in", "object": "Oradea", "valid_from": 20.0,
             "valid_to": None, "ingested_at": 20.0, "invalidated_at": None}]
    hub.orch.bitemporal.path.write_text(json.dumps({"facts": rows, "seq": 2}), encoding="utf-8")
    hub.restart()
    assert _retract(hub, 2).json()["restored"]["object"] == "Cluj"
    assert _objects(hub, "Dana") == ["Cluj"]


def test_forgetting_everything_takes_aliases_and_held_changes_too(hub):
    _add(hub, "Dana Pop", "lives_in", "Cluj")
    _add(hub, "Dana", "drives", "Dacia")
    hub.client.post("/api/kg/entities/merge", json={"name": "Dana", "into": "Dana Pop"}, headers=OWNER)
    _say(hub, "Dana moved to Oradea.")
    assert _proposals(hub)
    hub.orch.bitemporal.clear()
    raw = hub.orch.bitemporal.path.read_text(encoding="utf-8")
    assert "Dana" not in raw and "Oradea" not in raw


# ── only the owner ends or replaces what the owner said or confirmed ──────────

def _drop(hub, name, headers=OWNER):
    return hub.client.delete(f"/api/kg/entities/{name}", headers=headers)


@pytest.mark.parametrize("name", ["Dana", "dana", "Cluj"])
@pytest.mark.parametrize("known", ["stated", "in chat", "marked right"])
def test_another_user_cannot_end_the_owners_fact_by_deleting_a_name_in_it(hub, name, known):
    if known == "stated":
        _add(hub, "Dana", "lives_in", "Cluj")
    elif known == "in chat":
        _say(hub, "Dana lives in Cluj.")
    else:
        hub.orch.kg_updater.ingest("Dana lives in Cluj.", source="capture:files")
        _verdict(hub, _one(hub, "Dana")["id"], True)
    _add(hub, "Dana", "lives_in", "Oradea", headers={})
    fact, waiting = _one(hub, "Dana"), _proposals(hub)
    assert [p["object"] for p in waiting] == ["Oradea"]

    gone = _drop(hub, name, headers={})
    if name in ("Dana", "Cluj"):                             # it was on the map: that is all it leaves
        assert gone.status_code == 200, gone.text
        assert (gone.json()["facts_retracted"], gone.json()["facts_kept"]) == (0, 1)
        assert hub.client.get(f"/api/kg/entities/{name}").status_code == 404
    again = _drop(hub, name, headers={})                     # nothing left there, and the facts are not theirs
    assert again.status_code == 403 and "owner" in again.json()["error"]
    _drop(hub, "Oradea", headers={})                         # nor does the held change go
    for _ in range(2):
        assert _one(hub, "Dana") == fact and _proposals(hub) == waiting
        assert _texts(hub, "where does dana live") == ["Dana lives in Cluj"]
        assert _add(hub, "Dana", "lives_in", "Iasi", headers={}).status_code == 202
        hub.client.post(f"/api/kg/facts/proposals/{_proposals(hub)[-1]['id']}/decide", json={"approve": False},
                        headers=OWNER)
        hub.restart()

    assert _drop(hub, "Dana").json()["facts_retracted"] == 1      # the owner does all of it
    assert _objects(hub, "Dana") == [] == _proposals(hub)


@pytest.mark.parametrize("headers", [OWNER, {}])
@pytest.mark.parametrize("name", ["dana", "DANA"])
def test_deleting_another_spelling_takes_down_the_lines_of_the_facts_it_ends(hub, headers, name):
    hub.orch.kg_updater.ingest("Dana lives in Cluj.", source="capture:files")
    if name == "dana":                                       # on the map beside "Dana", added by hand
        assert hub.client.post("/api/kg/entities", json={"name": "dana", "type": "person"}).status_code == 200
    gone = _drop(hub, name, headers=headers).json()
    assert (gone["graph_deleted"], gone["facts_retracted"]) == (name == "dana", 1)
    assert _objects(hub, "Dana") == [] and _map(hub, "Dana") == []


@pytest.mark.parametrize("restarted", [False, True])
def test_deleting_a_name_does_not_draw_back_what_the_owner_said_about_it(hub, restarted):
    _add(hub, "Dana", "friend", "Radu")
    hub.orch.kg_updater.ingest("Dana's friend is Ion.", source="capture:files")
    assert _map(hub, "Dana") == [("friend", "Ion"), ("friend", "Radu")]
    if restarted:
        hub.restart()
    gone = _drop(hub, "Dana", headers={}).json()
    assert (gone["facts_retracted"], gone["facts_kept"]) == (1, 1)
    assert _objects(hub, "Dana", "friend") == ["Radu"] and _map(hub, "Dana") == []


def test_another_user_may_still_delete_what_the_owner_never_vouched_for(hub):
    _add(hub, "Radu", "lives_in", "Iasi", headers={})
    _add(hub, "Radu", "drives", "Dacia")
    gone = _drop(hub, "Radu", headers={}).json()
    assert (gone["facts_retracted"], gone["facts_kept"]) == (1, 1)
    assert [f["object"] for f in _facts(hub, subject="Radu")] == ["Dacia"]
    assert _drop(hub, "Nobody", headers={}).status_code == 404


@pytest.mark.parametrize("headers", [OWNER, {}])
def test_deleting_by_another_spelling_takes_the_lines_down_too(hub, headers):
    hub.orch.kg_updater.ingest("Dana lives in Cluj.", source="capture:files")
    assert _drop(hub, "cluj", headers=headers).json()["facts_retracted"] == 1
    assert _objects(hub, "Dana") == [] == _map(hub, "Dana")


def test_deleting_an_entity_also_ends_a_fact_that_was_to_end_later(hub):
    _add(hub, "Dana", "lives_in", "Cluj")
    _add(hub, "Dana", "lives_in", "Arad", valid_from=time.time() + 3600)
    assert _objects(hub, "Dana") == ["Cluj"]
    _drop(hub, "Dana")
    assert _objects(hub, "Dana") == [] == _objects(hub, "Dana", at=time.time() + 7200)


@pytest.mark.parametrize("ahead", [0.3, 30, 1e9])
@pytest.mark.parametrize("how", ["stated", "chat, marked right"])
def test_another_user_cannot_plant_a_fact_that_takes_over_later(hub, ahead, how):
    planted = _add(hub, "Dana", "lives_in", "Oradea", headers={}, valid_from=time.time() + ahead)
    if ahead > 60:
        assert planted.status_code == 400 and "future" in planted.json()["error"]
    else:                                                    # a clock a little ahead: read as now
        assert planted.status_code == 200 and planted.json()["fact"]["valid_from"] <= time.time()
    if how == "stated":
        assert _add(hub, "Dana", "lives_in", "Cluj").status_code == 200
    else:
        _say(hub, "Dana lives in Cluj.")
        _verdict(hub, _one(hub, "Dana")["id"], True)
    row = _one(hub, "Dana")
    assert (row["object"], row["valid_to"]) == ("Cluj", None)
    assert _map(hub, "Dana") == [("lives_in", "Cluj")]
    assert _objects(hub, "Dana", at=time.time() + 2e9) == ["Cluj"]


def test_a_capture_dated_in_the_future_begins_now(hub):
    hub.orch.kg_updater.ingest("Dana lives in Oradea.", ts=time.time() + 1e6, source="capture:files")
    assert _objects(hub, "Dana") == ["Oradea"]


def _write_rows(hub, *rows):
    """A timeline file as an earlier version left it."""
    facts = [{"id": i, "subject": "Dana", "predicate": "lives_in", "object": obj, "valid_from": start,
              "valid_to": end, "ingested_at": 10.0, "invalidated_at": end, **more}
             for i, (obj, start, end, more) in enumerate(rows, 1)]
    hub.orch.bitemporal.path.write_text(json.dumps({"facts": facts, "seq": len(facts)}), encoding="utf-8")
    hub.restart()


@pytest.mark.parametrize("how", ["stated", "chat"])
def test_a_future_fact_already_on_file_does_not_end_what_the_owner_says_now(hub, how):
    later = time.time() + 1000
    _write_rows(hub, ("Oradea", later, None, {}))
    if how == "stated":
        assert [f["object"] for f in _add(hub, "Dana", "lives_in", "Cluj").json()["closed"]] == ["Oradea"]
    else:
        _say(hub, "Dana lives in Cluj.")
    for _ in range(2):
        assert _one(hub, "Dana")["valid_to"] is None and _objects(hub, "Dana", at=later + 1) == ["Cluj"]
        held, = _proposals(hub)
        assert held["object"] == "Oradea" and held["valid_from"] <= time.time()
        hub.restart()


def test_right_keeps_a_fact_from_being_ended_by_somebody_elses_later_one(hub):
    later = time.time() + 1000
    _write_rows(hub, ("Cluj", 10.0, later, {"superseded_by": 2}), ("Oradea", later, None, {}))
    _verdict(hub, 1, True)
    assert _objects(hub, "Dana", at=later + 1) == ["Cluj"] and [p["object"] for p in _proposals(hub)] == ["Oradea"]


def test_the_owners_word_is_not_ended_by_what_another_user_said_first(hub):
    """The same outcome as in the other order, where the other user's statement waits."""
    _add(hub, "Dana", "lives_in", "Oradea", headers={})
    reply = _add(hub, "Dana", "lives_in", "Cluj", valid_from=1000).json()
    assert reply["fact"]["valid_to"] is None and [f["object"] for f in reply["closed"]] == ["Oradea"]
    for _ in range(2):
        assert _objects(hub, "Dana") == ["Cluj"] and [p["object"] for p in _proposals(hub)] == ["Oradea"]
        hub.restart()
    _say(hub, "Radu lives in Iasi.")                         # the owner's own later words do end it
    _add(hub, "Radu", "lives_in", "Arad", valid_from=1000)
    assert _objects(hub, "Radu") == ["Iasi"]


def test_the_owner_may_state_a_move_ahead_of_time(hub):
    _add(hub, "Dana", "lives_in", "Cluj")
    soon = time.time() + 0.4
    _add(hub, "Dana", "lives_in", "Arad", valid_from=soon)
    assert _objects(hub, "Dana") == ["Cluj"] and _map(hub, "Dana") == [("lives_in", "Cluj")]
    _add(hub, "Dana", "lives_in", "Iasi", headers={})
    assert _objects(hub, "Dana") == ["Cluj"] and len(_proposals(hub)) == 1
    time.sleep(max(0.0, soon - time.time()) + 0.01)
    assert _objects(hub, "Dana") == ["Arad"]


@pytest.mark.parametrize("source", ["conversation", "capture:files", "user"])
@pytest.mark.parametrize("wrongs", [0, 2])
def test_one_right_is_enough_to_keep_a_fact(hub, source, wrongs):
    if source == "conversation":
        _say(hub, "Dana lives in Cluj.")
    elif source == "user":
        _add(hub, "Dana", "lives_in", "Cluj", headers={})
    else:
        hub.orch.kg_updater.ingest("Dana lives in Cluj.", source=source)
    fact_id = _one(hub, "Dana")["id"]
    for _ in range(wrongs):
        _verdict(hub, fact_id, False)
    _verdict(hub, fact_id, True)
    _say(hub, "Dana moved to Oradea.")
    _say(hub, "Dana lives in Arad.")
    hub.orch.kg_updater.ingest("Dana moved to Iasi.", ts=1000, source="conversation")
    for _ in range(2):
        assert _objects(hub, "Dana") == ["Cluj"]
        assert {p["object"]: p["reason"] for p in _proposals(hub)} == {
            "Oradea": "contradicts_confirmed", "Arad": "contradicts_confirmed"}
        hub.restart()
    _verdict(hub, fact_id, False)                            # taken back: a chat may replace it again
    _say(hub, "Dana moved to Brasov.")
    assert _objects(hub, "Dana") == ["Brasov"]


def test_a_merge_does_not_replace_a_fact_marked_right_once(hub):
    _say(hub, "Dana lives in Cluj.")
    _verdict(hub, _one(hub, "Dana")["id"], True)
    _say(hub, "Dana Pop lives in Oradea.")
    assert [p["object"] for p in _merge(hub, "Dana Pop", "Dana").json()["held"]] == ["Oradea"]
    assert _objects(hub, "Dana") == ["Cluj"]


@pytest.mark.parametrize("then", [
    "Dana moved to Iasi in May 1999.", "Dana moved to Iasi on 3 March 2001.", "Dana moved to Iasi when she was six.",
    "Last century Dana moved to Iasi.", "After college Dana moved to Iasi.", "Dana moved to Iasi before Cluj.",
    "Dana moved to Iasi and then to Cluj.", "In the nineties Dana moved to Iasi.", "Dana moved to Iasi aged 6.",
    "On 3.3.2001 Dana moved to Iasi.", "Dana moved to Iasi during the war.",
    "Dana moved to Iasi, stayed a year and came back.",
    # one sentence to a reader: the date after an ellipsis, a line break or a closing quote
    "Dana moved to Iasi... in 1999.", "Dana moved to Iasi... In 1999.", "Dana moved to Iasi\nin 1999",
    "In 1999\nDana moved to Iasi", "Dana moved to Iasi. in 1999, that is", "Dana moved to Iasi. 20 years ago."])
def test_a_move_of_unclear_date_waits_instead_of_replacing_a_known_home(hub, then):
    _say(hub, "Dana lives in Cluj.")
    _say(hub, then)
    assert _objects(hub, "Dana") == ["Cluj"] and _map(hub, "Dana") == [("lives_in", "Cluj")]
    assert [(p["object"], p["reason"]) for p in _proposals(hub)] == [("Iasi", "unclear_time")]


def test_a_place_with_a_short_form_in_its_name_is_one_name(hub):
    _say(hub, "Dana lives in Cluj.")
    _say(hub, "Dana moved to St. Gallen in 1999.")
    assert _objects(hub, "Dana") == ["Cluj"]
    assert [(p["object"], p["reason"]) for p in _proposals(hub)] == [("St. Gallen", "unclear_time")]
    _say(hub, "Dana moved to Mt. Kisco last week. Dr. Pop knows why.")
    assert _objects(hub, "Dana") == ["Mt. Kisco"]


@pytest.mark.parametrize("now", [
    "Dana moved to Iasi.", "By the way, Dana moved to Iasi last week!", "Dana moved to Iasi yesterday, for work.",
    "As I said, Dana moved to Iasi on Monday.", "Dana moved to Iasi. In 1999 Radu was six.",
    "In 1999 Radu was six. Dana moved to Iasi!! Where is the file?", "In 1999 Radu was six\n\nDana moved to Iasi",
    "Dana moved to Iasi. \u0218tefan was six in 1999."])
def test_a_plain_move_still_replaces_a_home_heard_in_chat(hub, now):
    _say(hub, "Dana lives in Cluj.")
    _say(hub, now)
    assert _objects(hub, "Dana") == ["Iasi"] and _proposals(hub) == []


_ASKED = [
    "When did Dana live in Iasi?", "hey, did Dana live in Iasi?", "does Dana live in Iasi?", "when did Dana live in Iasi",
    "Did Dana live in Iasi", "Is it true Dana lives in Iasi?", "Do you think Dana lives in Iasi", "Dana lives in Iasi?",
    "Dana lives in Iasi, right?", "Remind me: will Dana live in Iasi", "since when would Dana live in Iasi",
    "So has Dana moved to Iasi?", "so has Dana moved to Iasi", "Has Dana moved to Iasi",
    "I wonder whether Dana lives in Iasi", "Tell me if Dana lives in Iasi.", "If Dana lives in Iasi, call me.",
    "She is home unless Dana moved to Iasi.", "I don't think Dana lives in Iasi.", "I don\u2019t think Dana lives in Iasi.",
    "It is not true that Dana lives in Iasi.", "I doubt Dana lives in Iasi.", "Maybe Dana lives in Iasi.",
    "well, perhaps Dana moved to Iasi", "Suppose Dana lives in Iasi.", "didn't Dana live in Iasi"]


@pytest.mark.parametrize("asked", _ASKED)
def test_a_question_a_condition_or_a_guess_files_nothing(hub, asked):
    _say(hub, asked)
    hub.orch.kg_updater.ingest(asked, source="capture:files")
    assert _facts(hub) == [] == _proposals(hub) and _map(hub, "Dana") == []          # with nothing known
    _say(hub, "Dana lives in Cluj.")
    _say(hub, asked)
    hub.orch.kg_updater.ingest(asked, source="capture:files")
    assert _objects(hub, "Dana") == ["Cluj"] and _map(hub, "Dana") == [("lives_in", "Cluj")]
    assert _proposals(hub) == [] and len(_facts(hub)) == 1


def test_a_question_about_a_past_employer_does_not_replace_the_present_one(hub):
    _say(hub, "When did Radu work for Oracle?")
    assert _facts(hub) == []
    _say(hub, "Radu works at Google.")
    _say(hub, "When did Radu work for Oracle?")
    _say(hub, "did Radu work at Oracle before")
    assert _objects(hub, "Radu", "works_at") == ["Google"] and _proposals(hub) == []


@pytest.mark.parametrize("said, subject", [
    ("Will Pop lives in Iasi.", "Will Pop"), ("May Pop lives in Iasi.", "May Pop"), ("Don Pop lives in Iasi.", "Don Pop"),
    ("Do Nguyen lives in Iasi.", "Do Nguyen"), ("Dana and Radu live in Iasi.", "Radu"),
    ("If you ask me, Radu lives in Iasi.", "Radu"), ("Dana doesn't live in Arad, Dana lives in Iasi.", "Dana"),
    ("Do you have a minute? Radu lives in Iasi.", "Radu"), ("Radu lives in Iasi. Do you know the street?", "Radu"),
    ("radu asked again. Radu lives in Iasi. where is the file?", "Radu"), ("Radu lives in Iasi\nwhere is the file?", "Radu"),
    ("I can say Radu lives in Iasi.", "Radu"), ("Not Arad, Radu lives in Iasi.", "Radu")])
def test_a_statement_beside_a_question_or_with_a_name_like_a_verb_is_still_filed(hub, said, subject):
    _say(hub, said)
    assert _objects(hub, subject) == ["Iasi"], _facts(hub)


def test_an_approved_change_is_true_now_even_if_something_was_learned_while_it_waited(hub):
    _say(hub, "Dana lives in Cluj.")
    _say(hub, "Dana moved to Arad years ago.")
    _say(hub, "Dana moved to Iasi.")
    held, = _proposals(hub)
    assert [f["object"] for f in held["contradicts"]] == ["Iasi"]        # what approving it replaces
    done = hub.client.post(f"/api/kg/facts/proposals/{held['id']}/decide", json={"approve": True}, headers=OWNER)
    assert [f["object"] for f in done.json()["closed"]] == ["Iasi"]
    assert _objects(hub, "Dana") == ["Arad"] and _map(hub, "Dana") == [("lives_in", "Arad")]


def test_a_held_statement_about_the_past_says_since_when(hub):
    _add(hub, "Dana", "lives_in", "Cluj", valid_from=1000)
    _add(hub, "Dana", "lives_in", "Arad", valid_from=3000)
    _add(hub, "Dana", "lives_in", "Iasi", headers={}, valid_from=2000)
    held, = _proposals(hub)
    assert (held["starts"], held["contradicts"][0]["object"]) == (2000, "Cluj")
    hub.client.post(f"/api/kg/facts/proposals/{held['id']}/decide", json={"approve": True}, headers=OWNER)
    assert _objects(hub, "Dana") == ["Arad"] and _objects(hub, "Dana", at=2500) == ["Iasi"]
    assert _map(hub, "Dana") == [("lives_in", "Arad")]


# ── the live map draws what is true now ───────────────────────────────────────

def test_a_fact_that_is_still_true_keeps_its_line(hub):
    _add(hub, "Dana", "lives_in", "Arad", valid_from=1000)
    _add(hub, "Dana", "lives_in", "Oradea")
    _retract(hub, _one(hub, "Dana")["id"])
    assert _map(hub, "Dana") == [("lives_in", "Arad")]
    _add(hub, "Dana", "lives_in", "Cluj", valid_from=2000)   # splits the same statement in two
    assert _map(hub, "Dana") == [("lives_in", home) for home in _objects(hub, "Dana")]


def test_what_another_user_says_is_drawn_when_it_is_what_is_true_now(hub):
    hub.orch.kg_updater.ingest("Dana lives in Cluj.", source="capture:files")
    _add(hub, "Dana", "lives_in", "Oradea", headers={})
    assert _objects(hub, "Dana") == ["Oradea"] and _map(hub, "Dana") == [("lives_in", "Oradea")]
    _add(hub, "Dana", "lives_in", "Iasi", headers={}, valid_from=1000)       # history is not
    assert _map(hub, "Dana") == [("lives_in", "Oradea")]


def test_after_any_run_of_changes_the_map_shows_what_is_true_and_the_owners_fact_stands(hub):
    """Every caller, in random order: the drawn lines are the facts true now, and a fact the
    owner stated or confirmed only ever goes by the owner's own act."""
    rng, homes = random.Random(447), ["Cluj", "Oradea", "Arad", "Iasi"]
    for _run in range(8):
        hub.orch.bitemporal.clear()
        hub.orch.memory.graph.clear()
        for _step in range(9):
            before = [f for f in _facts(hub, subject="Dana") if f["trust"] >= 0.8 or f.get("confirmed_at")]
            home, act = rng.choice(homes), rng.randrange(9)
            at = {"valid_from": rng.choice([1000, 2000, 3000])} if rng.random() < .5 else {}
            now = _facts(hub, subject="Dana")
            if act == 0:
                _add(hub, "Dana", "lives_in", home, **at)
            elif act == 1:
                _add(hub, "Dana", "lives_in", home, headers={}, **at)
            elif act in (2, 3):
                _say(hub, f"Dana {rng.choice(['lives in', 'moved to'])} {home}.")
            elif act == 4:
                hub.orch.kg_updater.ingest(f"Dana lives in {home}.", ts=at.get("valid_from"), source="capture:files")
            elif act == 5 and now:
                _verdict(hub, now[0]["id"], rng.random() < .7)
            elif act == 6 and now:
                _retract(hub, now[0]["id"])
            elif act == 7 and (held := _proposals(hub)):
                hub.client.post(f"/api/kg/facts/proposals/{rng.choice(held)['id']}/decide",
                                json={"approve": rng.random() < .5}, headers=OWNER)
            true = [("lives_in", f["object"]) for f in _facts(hub, subject="Dana")]
            assert len(true) <= 1 and _map(hub, "Dana") == true, act
            if act in (1, 2, 3, 4):
                assert [f["object"] for f in before] == [o for _, o in true][:len(before)]


# ── the running hub ───────────────────────────────────────────────────────────

@pytest.fixture
def environment_put_back():
    """A hub boot writes the process environment outside monkeypatch."""
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


def test_a_booted_hub_recalls_the_facts_it_learns(environment_put_back):
    from fastapi.testclient import TestClient

    with TestClient(web.app) as client:
        orch = web.orch
        orch.bitemporal.clear()
        try:
            with _as(OWNER_WEB):
                asyncio.run(asyncio.to_thread(lambda: orch.kg_updater.ingest("Dana lives in Cluj.")))
            hits = client.get("/api/memory/search", params={"q": "where does dana live"}).json()["results"]
            assert "Dana lives in Cluj" in [h["payload"].get("text") for h in hits]
        finally:
            orch.bitemporal.clear()
