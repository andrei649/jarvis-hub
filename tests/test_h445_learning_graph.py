"""H445 — the memory map is drawn from one payload: what it learned, in order, by exact id.

``GET /api/learning/graph`` joins the knowledge graph, the facts the assistant keeps, the
skills it learned and the other installed skills. Driven here through the real app over the
journey's own fixture (real rings, fact store, skill loader and usage record, all in a
temporary folder), beside a real graph and timeline. The order and the ids must be the ones
``nerva journey list`` prints, and those ids must be what the edit and the delete take.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from agents.core.memory.bitemporal import BiTemporalKG
from agents.core.memory.graph import InMemoryGraph
from agents.core.memory.incremental import IncrementalKGUpdater
from agents.core.routers import dashboard, learning
from tests.test_h046_journey import ADMIN, ENTRY, _cli, _learn_skill, _remember, _seed, hub  # noqa: F401

GRAPH = "/api/learning/graph"
SHIPPED = "unit-converter"


@pytest.fixture
def brain(hub, tmp_path):  # noqa: F811
    """The journey's hub with a knowledge graph, a timeline and one skill it did not learn."""
    graph = InMemoryGraph()
    bt = BiTemporalKG(tmp_path / "bt.json")
    hub.orch.memory = SimpleNamespace(graph=graph)
    hub.orch.bitemporal = bt
    folder = hub.skills_root / SHIPPED
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        f"---\nname: {SHIPPED}\ndescription: Converts units.\nmetadata:\n  hermes:\n    category: tools\n---\nSteps.\n",
        encoding="utf-8")
    hub.loader.discover()
    hub.graph, hub.bt, hub.updater = graph, bt, IncrementalKGUpdater(graph, bt)
    return hub


def _graph(hub, **query):  # noqa: F811
    reply = hub.client.get(GRAPH, params=query)
    assert reply.status_code == 200, reply.text
    return reply.json()


def _by_id(body):
    return {n["id"]: n for n in body["nodes"]}


def _teach(hub):  # noqa: F811
    """One of everything: an old entity, a note, a profile fact, a stored fact, a skill."""
    hub.bt.add_fact("Boromir", "works_at", "Gondor", valid_from=1000, ingested_at=1000)
    hub.graph.add_entity("Boromir", "person", {"rank": "captain, not for the map"})
    hub.graph.add_relation("Boromir", "works_at", "Gondor")
    hub.graph.add_entity("Starter", "thing")                       # written directly: no date
    _remember(hub, {"action": "add", "target": "memory", "text": "the repo uses uv"},
              {"action": "add", "target": "user", "text": "lives in Osgiliath"})
    row = _seed(hub.store, "preference", "tone", "concise")
    return SimpleNamespace(skill=_learn_skill(hub), row=row)


def _journey_ids(hub):  # noqa: F811
    code, out, err, _ = _cli(["journey", "--json", "list"], hub)
    assert code == 0, err
    return [it["entry_id"] for it in json.loads(out)["entries"]]


def test_one_read_carries_entities_notes_and_dated_skills_oldest_first(brain):
    taught = _teach(brain)
    body = _graph(brain)
    nodes = _by_id(body)
    texts = {n["text"]: n for n in body["nodes"] if n["kind"] == "memory"}
    assert set(texts) == {"the repo uses uv", "lives in Osgiliath", "concise"}
    assert texts["lives in Osgiliath"]["type"] == "user" and texts["concise"]["id"] == f"learning:{taught.row['id']}"
    skill = nodes[f"skill:{taught.skill}"]
    assert skill["learned"] is True and skill["epoch"] > 0 and skill["learned_epoch"] > 0
    assert nodes["entity:Boromir"]["epoch"] == 1000 and nodes["entity:Boromir"]["type"] == "person"
    # What was never dated says so and is not given a made-up place among the dated ones.
    assert nodes["entity:Starter"]["epoch"] is None
    assert nodes[f"skill:{SHIPPED}"]["learned"] is False and nodes[f"skill:{SHIPPED}"]["epoch"] is None
    assert nodes[f"skill:{SHIPPED}"]["type"] == "tools"
    dated = [n["epoch"] for n in body["nodes"] if n["epoch"] is not None]
    assert dated == sorted(dated) and len(dated) == 6
    assert [n["epoch"] is None for n in body["nodes"]] == [True, True] + [False] * 6
    assert body["edges"] == [{"source": "entity:Boromir", "relation": "works_at", "target": "entity:Gondor"}]
    assert "not for the map" not in json.dumps(body)               # structure of the graph, never its values


def test_the_map_and_journey_list_show_the_same_entries_in_the_same_order(brain):
    _teach(brain)
    listed = _journey_ids(brain)
    drawn = [n["id"] for n in _graph(brain)["nodes"] if n["kind"] == "memory" or n.get("learned")]
    assert drawn == listed and len(listed) == 4
    # Using the skill moves it in both, never in one of them.
    skill = next(i for i in listed if i.startswith("skill:"))
    brain.usage.bump(skill.removeprefix("skill:"), "use")
    _remember(brain, {"action": "add", "target": "memory", "text": "tests run with pytest"})
    drawn = [n["id"] for n in _graph(brain)["nodes"] if n["kind"] == "memory" or n.get("learned")]
    assert drawn == _journey_ids(brain) and len(drawn) == 5


def test_every_learned_node_id_is_what_the_edit_and_the_delete_take(brain):
    _teach(brain)
    edits = {"the repo uses uv": "the repo uses poetry", "lives in Osgiliath": "lives in Minas Tirith",
             "concise": "very concise"}
    for node in [n for n in _graph(brain)["nodes"] if n["kind"] == "memory"]:
        reply = brain.client.patch(ENTRY + node["id"], json={"value": edits[node["text"]]}, headers=ADMIN)
        assert reply.status_code == 200 and reply.json()["changed"] is True, reply.text
    after = [n for n in _graph(brain)["nodes"] if n["kind"] == "memory"]
    assert {n["text"] for n in after} == set(edits.values())
    victim = next(n for n in after if n["text"] == "lives in Minas Tirith")
    assert brain.client.delete(ENTRY + victim["id"], headers=ADMIN).status_code == 200
    left = [n["text"] for n in _graph(brain)["nodes"] if n["kind"] == "memory"]
    assert sorted(left) == ["the repo uses poetry", "very concise"]
    assert brain.living.user_core.list() == []                     # that one, from its own store, and no other


def test_archiving_a_skill_by_its_node_id_keeps_its_folder_and_a_pinned_one_stays(brain):
    taught = _teach(brain)
    node = f"skill:{taught.skill}"
    path = ENTRY + quote(node, safe=":")
    brain.usage.pin(taught.skill, True)
    assert _by_id(_graph(brain))[node]["pinned"] is True
    refused = brain.client.delete(path, headers=ADMIN)
    assert refused.status_code == 409 and refused.json()["reason"] == "skill_pinned"
    assert node in _by_id(_graph(brain))
    brain.usage.pin(taught.skill, False)
    archived = brain.client.delete(path, headers=ADMIN)
    assert archived.status_code == 200, archived.text
    assert node not in _by_id(_graph(brain)) and f"skill:{SHIPPED}" in _by_id(_graph(brain))
    kept = list((brain.tmp / "skill-archive").rglob("SKILL.md"))
    assert len(kept) == 1


def test_the_read_is_user_tier_and_the_change_by_id_is_admin(brain, monkeypatch):
    _teach(brain)
    route = next(r for r in learning.router.routes if getattr(r, "path", "") == GRAPH)
    assert learning.user_guard in [d.dependency for d in route.dependencies]
    node = next(n for n in _graph(brain)["nodes"] if n["kind"] == "memory")
    assert brain.client.delete(ENTRY + node["id"]).status_code in (401, 403)
    assert node["id"] in _by_id(_graph(brain))


def test_a_store_that_cannot_be_read_is_named_and_the_rest_is_still_drawn(brain, monkeypatch):
    _teach(brain)

    async def broken():
        raise OSError("disk I/O error")

    monkeypatch.setattr(dashboard, "_memory_store", broken)
    body = _graph(brain)
    assert body["missing"] == ["facts"]
    assert {n["text"] for n in body["nodes"] if n["kind"] == "memory"} == {"the repo uses uv", "lives in Osgiliath"}
    monkeypatch.setattr(learning, "skill_switch_view", lambda orch: (_ for _ in ()).throw(OSError("switches")))
    body = _graph(brain)
    assert body["missing"] == ["facts", "skills"]
    # Whether a skill is switched off is not known then, so none is drawn as if it were on.
    assert not [n for n in body["nodes"] if n["kind"] == "skill"]
    brain.orch.memory = None
    body = _graph(brain)
    assert body["missing"] == ["graph", "facts", "skills"]
    assert {n["kind"] for n in body["nodes"]} == {"memory"}


def test_journey_list_names_the_same_store_it_could_not_read(brain, monkeypatch):
    async def broken():
        raise OSError("disk I/O error")

    monkeypatch.setattr(dashboard, "_memory_store", broken)
    code, out, err, _ = _cli(["journey", "list"], brain)
    said = out + err
    assert code == 0 and "could not be read, so not listed: facts" in said
    assert "No learning yet" not in said                           # unread is not the same as empty


def test_journey_list_does_not_call_notes_it_cannot_read_back_no_learning(brain):
    (brain.tmp / "core.json").write_text("{damaged", encoding="utf-8")
    code, out, err, _ = _cli(["journey", "list"], brain)
    assert code == 0 and "core.json" in out + err
    assert "No learning yet" not in out + err
    assert _graph(brain)["drift"]


def test_a_graph_that_does_not_answer_is_named_not_drawn_as_empty(brain, monkeypatch):
    _teach(brain)
    monkeypatch.setattr(brain.graph, "list_entities", lambda limit=100: [])
    monkeypatch.setattr(brain.graph, "last_error", lambda: "unreachable")
    body = _graph(brain)
    assert body["missing"] == ["graph"] and any(n["kind"] == "memory" for n in body["nodes"])


def test_a_long_history_keeps_the_newest_and_says_it_was_cut(brain):
    for n in range(7):
        _seed(brain.store, "fact", f"k{n}", f"v{n}")
        brain.graph.add_entity(f"E{n}", "thing")
    body = _graph(brain, limit=3)
    assert [n["text"] for n in body["nodes"] if n["kind"] == "memory"] == ["v4", "v5", "v6"]
    assert body["clipped"] == {"entity": True, "relation": False, "memory": True, "skill": False}
    assert body["totals"]["memory"] == 7
    assert brain.client.get(GRAPH, params={"limit": 0}).status_code == 422
    assert brain.client.get(GRAPH, params={"limit": 1001}).status_code == 422


def test_a_long_fact_is_shown_cut_and_says_so(brain):
    whole = "a long story " * 100
    row = _seed(brain.store, "fact", "story", whole)
    node = _by_id(_graph(brain))[f"learning:{row['id']}"]
    assert node["text_cut"] is True and len(node["text"]) == 400 and whole.startswith(node["text"])
    entry = brain.client.get(ENTRY + node["id"]).json()["entry"]
    assert entry["value"].strip() == whole.strip()                 # the edit starts from the whole of it


def test_a_stored_time_no_calendar_holds_leaves_the_rest_readable(brain):
    for name, when in (("Far", 1e12), ("Never", float("inf"))):
        brain.graph.add_entity(name, "thing")
        fact = brain.bt.add_fact(name, "is_a", "thing", valid_from=1, ingested_at=1)
        next(f for f in brain.bt._facts if f["id"] == fact["id"])["ingested_at"] = when
    nodes = _by_id(_graph(brain))
    assert nodes["entity:Far"]["epoch"] == 1e12 and nodes["entity:Far"]["ts"] is None
    assert nodes["entity:Never"]["epoch"] is None


def test_no_hub_is_503(brain, monkeypatch):
    import agents.web as web

    monkeypatch.setattr(web, "orch", None)
    assert brain.client.get(GRAPH).status_code == 503
