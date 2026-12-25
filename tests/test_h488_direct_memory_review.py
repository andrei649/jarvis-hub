"""H488 — a direct memory change waits for the owner, who accepts or rejects it on a screen.

With ``memory.write_approval`` on, every ``/api/kg/*`` write and an applied consolidation
plan answer 202 and change nothing until the owner decides. The decision is made here over
the routes the Long-Term Memory panel uses, by ``/memory`` in chat and by ``nerva memory``.
Built on the real Orchestrator, ledger, approval queue, graph and app of
tests/test_h443_untrusted_proposals_review.py.
"""

from __future__ import annotations

import io
import json
import sys
import time
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.cli.client import HubError  # noqa: E402
from agents.cli.nerva import EXIT_FAILED, EXIT_OK, Context, main  # noqa: E402
from tests.test_h443_review_loop import ADMIN, OWNER_WEB, _gate, hub  # noqa: E402,F401
from tests.test_h443_untrusted_proposals_review import _decide, _restart, graph_hub  # noqa: E402,F401


@pytest.fixture
def kg(graph_hub, monkeypatch):  # noqa: F811
    from agents.core.memory.consolidation import ConsolidationEngine

    graph_hub.orch.consolidation = ConsolidationEngine()
    graph_hub.graph.add_entity("Ana Test", "person", {"city": "Cluj"})
    graph_hub.graph.add_relation("Ana Test", "KNOWS", "Mara Test")
    graph_hub.orch.bitemporal.add_fact("Ana Test", "works_at", "Old Shop")
    return graph_hub


def _state(kg):
    g, bt = kg.graph, kg.orch.bitemporal
    return json.dumps([sorted(json.dumps(e, sort_keys=True) for e in g.list_entities()),
                       sorted(json.dumps(r, sort_keys=True) for r in g.get_relations("Ana Test")),
                       [[f["subject"], f["predicate"], f["object"]] for f in bt.current()]])


def _pending(kg):
    return kg.client.get("/api/memory/proposals", headers=ADMIN).json()["pending"]


CALLS = {
    "save a name": ("POST", "/api/kg/entities", {"name": "Ana Test", "type": "friend", "properties": {"city": "Iasi"}},
                    "save Ana Test (friend)", lambda kg: kg.graph.get_entity("Ana Test")["properties"] == {"city": "Iasi"}),
    "delete a name": ("DELETE", "/api/kg/entities/Ana%20Test", None,
                      "delete Ana Test with its relations and close its timeline facts",
                      lambda kg: kg.graph.get_entity("Ana Test") is None and kg.orch.bitemporal.current("Ana Test") == []),
    "add a relation": ("POST", "/api/kg/relations", {"source": "Ana Test", "relation": "LIKES", "target": "Tea"},
                       "add Ana Test LIKES Tea",
                       lambda kg: {r["target"] for r in kg.graph.get_relations("Ana Test")} == {"Mara Test", "Tea"}),
    "delete a relation": ("DELETE", "/api/kg/relations?source=Ana%20Test&relation=KNOWS&target=Mara%20Test", None,
                          "delete Ana Test KNOWS Mara Test", lambda kg: kg.graph.get_relations("Ana Test") == []),
    "add a dated fact": ("POST", "/api/kg/facts", {"subject": "Ana Test", "predicate": "works_at", "object": "New Shop"},
                         "Ana Test works_at New Shop",
                         lambda kg: [f["object"] for f in kg.orch.bitemporal.current("Ana Test")] == ["New Shop"]),
    "add text": ("POST", "/api/kg/ingest", {"text": "Radu Test lives in Cluj."}, "Radu Test lives in Cluj.",
                 lambda kg: kg.graph.get_relations("Radu Test")[0]["target"] == "Cluj"),
}


@pytest.mark.parametrize("name", CALLS)
def test_a_graph_change_waits_and_lands_once_when_the_owner_accepts_it(kg, name):
    method, path, body, line, landed = CALLS[name]
    _gate(kg, True)
    before = _state(kg)
    reply = kg.client.request(method, path, json=body)
    assert reply.status_code == 202, reply.text
    told = reply.json()
    assert told["pending"] is True and told["applied"] is False and _state(kg) == before

    _restart(kg)
    (record,) = _pending(kg)
    assert record["id"] == told["proposal_id"] and record["origin"] == "kg_api"
    (op,) = record["operations"]
    assert op["target"] == "graph" and op["text"] == line
    if name == "save a name":
        assert op["properties"] == {"city": "Iasi"}
    (card,) = kg.queue.list("pending")
    assert "Ana" not in json.dumps(card) and "Radu" not in json.dumps(card)

    decided = _decide(kg, record["id"]).json()
    assert decided["applied"] is True and decided["proposal"]["operations"][0]["outcome"] == "changed"
    assert landed(kg)
    after = _state(kg)
    assert _decide(kg, record["id"]).status_code == 409 and _state(kg) == after


@pytest.mark.parametrize("name", CALLS)
def test_a_rejected_graph_change_changes_nothing(kg, name):
    method, path, body, _line, _landed = CALLS[name]
    _gate(kg, True)
    before = _state(kg)
    pid = kg.client.request(method, path, json=body).json()["proposal_id"]
    assert _decide(kg, pid, False).json()["status"] == "rejected"
    _restart(kg)
    assert _state(kg) == before and _pending(kg) == []


@pytest.mark.parametrize("name", CALLS)
def test_with_write_approval_off_a_graph_change_is_immediate(kg, name):
    method, path, body, _line, landed = CALLS[name]
    reply = kg.client.request(method, path, json=body)
    assert reply.status_code == 200 and reply.json()["ok"] is True and "pending" not in reply.json()
    assert landed(kg) and kg.store.list() == []


#: What lands while a request waits, and what an approval given afterwards must not undo.
_MEANWHILE = {
    "save a name": lambda kg: kg.graph.replace_entity("Ana Test", "person", {"city": "Sibiu"}),
    "delete a name": lambda kg: kg.graph.replace_entity("Ana Test", "person", {"city": "Sibiu"}),
    "add a dated fact": lambda kg: kg.orch.bitemporal.add_fact("Ana Test", "works_at", "Another Shop"),
    # Only the timeline moved: the delete would close a fact the owner never read.
    "delete a name whose facts changed": lambda kg: kg.orch.bitemporal.add_fact("Ana Test", "lives_in", "Iasi"),
    "delete a name somebody else now points at": lambda kg: kg.orch.bitemporal.add_fact("Radu Test", "knows", "Ana Test"),
    "add text over a newer fact": lambda kg: kg.orch.bitemporal.add_fact("Radu Test", "lives_in", "Iasi"),
    "add text over a fact dated ahead": lambda kg: kg.orch.bitemporal.add_fact(
        "Radu Test", "lives_in", "Iasi", valid_from=time.time() + 86400),
    "add a dated fact over one dated ahead": lambda kg: kg.orch.bitemporal.add_fact(
        "Ana Test", "works_at", "Next Shop", valid_from=time.time() + 86400, multi=True),
    "add a relation somebody described": lambda kg: kg.graph.add_relation("Ana Test", "LIKES", "Tea", {"since": "May"}),
    "delete a relation somebody described": lambda kg: (
        kg.graph.delete_relation("Ana Test", "KNOWS", "Mara Test"),
        kg.graph.add_relation("Ana Test", "KNOWS", "Mara Test", {"since": "May"})),
}


@pytest.mark.parametrize("name", _MEANWHILE)
def test_an_approval_for_an_entry_that_changed_meanwhile_is_stale(kg, name):
    call = next(key for key in sorted(CALLS, key=len, reverse=True) if name.startswith(key))
    method, path, body, _line, _landed = CALLS[call]
    _gate(kg, True)
    pid = kg.client.request(method, path, json=body).json()["proposal_id"]
    _MEANWHILE[name](kg)
    before, facts = _state(kg), kg.orch.bitemporal.as_of(time.time() + 2 * 86400)
    reply = _decide(kg, pid).json()
    assert reply["applied"] is False and reply["proposal"]["operations"][0]["outcome"] == "stale"
    assert _state(kg) == before and kg.orch.bitemporal.as_of(time.time() + 2 * 86400) == facts


def test_a_fact_another_user_asked_for_counts_as_the_owners_once_approved(kg, monkeypatch):
    """H447 keeps the owner's word above everybody else's: an approval is that word."""
    from agents import web

    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    timeline = kg.orch.bitemporal
    timeline.state_fact("Ana Test", "lives_in", "Cluj", time.time() - 9, time.time(), source="owner")
    body = {"subject": "ana test", "predicate": "lives_in", "object": "Iasi", "multi": True}
    _gate(kg, True)
    pid = kg.client.post("/api/kg/facts", json=body).json()["proposal_id"]
    assert [f["object"] for f in timeline.current("Ana Test", "lives_in")] == ["Cluj"]
    assert _decide(kg, pid).json()["applied"] is True
    (now,) = timeline.current("Ana Test", "lives_in")
    assert (now["object"], now["source"], now["subject"]) == ("Iasi", "approved", "Ana Test")
    assert timeline.proposals() == []                                      # asked once, not in both lists


def test_approved_text_that_contradicts_a_confirmed_fact_says_only_part_was_applied(kg):
    timeline = kg.orch.bitemporal
    timeline.state_fact("Radu Test", "lives_in", "Cluj", time.time() - 9, time.time(), source="owner")
    _gate(kg, True)
    text = "Radu Test lives in Iasi. Mara Test lives in Arad."
    pid = kg.client.post("/api/kg/ingest", json={"text": text}).json()["proposal_id"]
    reply = _decide(kg, pid).json()
    assert reply["proposal"]["operations"][0]["outcome"] == "partial"
    assert [f["object"] for f in timeline.current("Radu Test")] == ["Cluj"]
    assert [f["object"] for f in timeline.current("Mara Test")] == ["Arad"]
    assert [p["object"] for p in timeline.proposals()] == ["Iasi"]


def test_a_change_that_cannot_be_held_is_refused_and_never_written(kg):
    _gate(kg, True)
    kg.orch.memory_proposals = None
    before = _state(kg)
    for method, path, body, _line, _landed in CALLS.values():
        reply = kg.client.request(method, path, json=body)
        assert reply.status_code == 503 and reply.json()["ok"] is False
    assert _state(kg) == before


def test_the_graph_policy_is_asked_first_and_again_when_the_owner_accepts(kg, monkeypatch):
    from agents.core.routers import memory_kg

    _gate(kg, True)
    path = "/api/kg/relations"
    body = {"source": "Ana Test", "relation": "LIKES", "target": "Tea"}
    pid = kg.client.post(path, json=body, headers={"x-capability-token": "caller-capability"}).json()["proposal_id"]
    assert "caller-capability" not in kg.ledger.read_text(encoding="utf-8")
    monkeypatch.setattr(memory_kg, "_kg_kernel_denial", lambda *a, **k: "halted")
    assert kg.client.post(path, json=body).status_code == 403
    before = _state(kg)
    reply = _decide(kg, pid).json()
    assert reply["applied"] is False and reply["proposal"]["operations"][0]["outcome"] == "blocked"
    assert _state(kg) == before and len(kg.store.list()) == 1


# ── consolidation ───────────────────────────────────────────────────────────

async def _facts(kg):
    keep = await kg.orch.memory.remember("the office closes at five", metadata={})
    drop = await kg.orch.memory.remember("the old printer is broken", metadata={})
    existing = [{"id": keep, "text": "the office closes at five", "persistable": True},
                {"id": drop, "text": "the old printer is broken", "persistable": True}]
    plan = [{"op": "UPDATE", "target_id": keep, "text": "the office closes at six"},
            {"op": "DELETE", "target_id": drop}, {"op": "ADD", "text": "the new printer is upstairs"}]
    return keep, drop, {"plan": plan, "existing": existing}


async def test_a_consolidation_plan_waits_whole_and_lands_whole(kg):
    keep, drop, body = await _facts(kg)
    vectors = kg.orch.memory.vectors
    _gate(kg, True)
    dry = kg.client.post("/api/memory/consolidate/apply", json={**body, "dry_run": True})
    assert dry.status_code == 200 and kg.store.list() == []
    reply = kg.client.post("/api/memory/consolidate/apply", json=body)
    assert reply.status_code == 202 and reply.json()["pending"] is True
    assert vectors.get(keep).metadata["text"] == "the office closes at five" and vectors.get(drop) is not None
    _restart(kg)
    (record,) = _pending(kg)
    assert record["operations"][0]["text"].splitlines() == [
        f"change {keep}: the office closes at five → the office closes at six",
        f"delete {drop}: the old printer is broken", "add: the new printer is upstairs"]
    assert _decide(kg, record["id"]).json()["applied"] is True
    assert vectors.get(keep).metadata["text"] == "the office closes at six" and vectors.get(drop) is None


async def test_a_consolidation_plan_is_rejected_or_goes_stale_without_a_change(kg):
    keep, drop, body = await _facts(kg)
    vectors = kg.orch.memory.vectors
    _gate(kg, True)
    first = kg.client.post("/api/memory/consolidate/apply", json=body).json()["proposal_id"]
    assert _decide(kg, first, False).json()["status"] == "rejected"
    second = kg.client.post("/api/memory/consolidate/apply", json=body).json()["proposal_id"]
    await kg.orch.memory.remember("the office closes at noon", record_id=keep, metadata={})
    reply = _decide(kg, second).json()
    assert reply["applied"] is False and reply["proposal"]["operations"][0]["outcome"] == "stale"
    assert vectors.get(keep).metadata["text"] == "the office closes at noon" and vectors.get(drop) is not None


# ── the owner's other surfaces: the terminal and chat ───────────────────────

class _Hub:
    """The CLI's client, answered by the running app."""

    def __init__(self, kg, headers=ADMIN):
        self._client, self._headers = kg.client, headers

    def _answer(self, reply):
        if reply.status_code >= 400:
            raise HubError(reply.status_code, str(reply.json().get("reason") or reply.json().get("detail")))
        return reply.json()

    def get(self, path):
        return self._answer(self._client.get(path, headers=self._headers))

    def post(self, path, body=None, **_kwargs):
        return self._answer(self._client.post(path, json=body, headers=self._headers))


def _nerva(kg, *argv, hub=None):  # noqa: F811
    out, err = io.StringIO(), io.StringIO()
    code = main(["memory", *argv], context=Context(environ={}, out=out, err=err, inp=io.StringIO(),
                                                   client_factory=lambda _env: hub or _Hub(kg)))
    return code, out.getvalue(), err.getvalue()


def test_the_terminal_says_how_many_outside_turns_recall_left_out(kg):
    line = "turn(s) from outside, or in a conversation that is not clean, left out"
    assert line not in _nerva(kg, "status")[1]
    kg.orch.memory.turn_embeddings_untrusted = 3
    assert f"turn indexing: 3 {line} since the hub started" in _nerva(kg, "status")[1]


def test_the_terminal_shows_accepts_and_rejects_a_held_change(kg):
    code, out, _err = _nerva(kg, "approval", "on")
    assert code == EXIT_OK and "now on" in out
    accepted = kg.client.post("/api/kg/entities", json=CALLS["save a name"][2]).json()["proposal_id"]
    refused = kg.client.delete("/api/kg/entities/Mara%20Test").json()["proposal_id"]
    code, out, _err = _nerva(kg, "pending")
    assert code == EXIT_OK and accepted in out and refused in out
    assert "save Ana Test (friend)" in out and '"city": "Iasi"' in out and "delete Mara Test" in out
    assert {p["id"] for p in json.loads(_nerva(kg, "pending", "--json")[1])["pending"]} == {accepted, refused}

    assert _nerva(kg, "approve", accepted)[:2] == (EXIT_OK, f"{accepted}: approved (changed)\n")
    assert kg.graph.get_entity("Ana Test")["properties"] == {"city": "Iasi"}
    assert _nerva(kg, "reject", refused)[:2] == (EXIT_OK, f"{refused}: rejected; nothing was written\n")
    assert kg.graph.get_entity("Mara Test") is not None
    assert _nerva(kg, "approve", accepted)[0] != EXIT_OK                    # decided already
    assert "no memory writes are waiting" in _nerva(kg, "pending")[1]


def test_the_terminal_says_when_an_approved_change_did_not_land(kg):
    _gate(kg, True)
    pid = kg.client.delete("/api/kg/entities/Ana%20Test").json()["proposal_id"]
    kg.graph.replace_entity("Ana Test", "person", {"city": "Sibiu"})
    code, out, err = _nerva(kg, "approve", pid)
    assert code == EXIT_FAILED and out == "" and "stale" in err
    assert kg.graph.get_entity("Ana Test") is not None


def test_somebody_who_is_not_the_owner_cannot_read_or_decide(kg):
    _gate(kg, True)
    pid = kg.client.delete("/api/kg/entities/Ana%20Test").json()["proposal_id"]
    guest = _Hub(kg, headers={})
    assert _nerva(kg, "pending", hub=guest)[0] != EXIT_OK
    assert _nerva(kg, "approve", pid, hub=guest)[0] != EXIT_OK
    assert _nerva(kg, "approval", "off", hub=guest)[0] != EXIT_OK
    assert kg.graph.get_entity("Ana Test") is not None and len(_pending(kg)) == 1


async def test_the_owner_reads_and_decides_a_held_change_in_chat(kg):
    from agents.core.commands import build_default_registry

    _gate(kg, True)
    pid = kg.client.post("/api/kg/entities", json=CALLS["save a name"][2]).json()["proposal_id"]
    registry = build_default_registry()

    async def say(text):
        reply = await registry.dispatch(text, orch=kg.orch, principal=OWNER_WEB)
        return reply.reply

    shown = await say("/memory pending")
    assert pid in shown and "save Ana Test (friend)" in shown
    assert "approved" in await say(f"/memory approve {pid}")
    assert kg.graph.get_entity("Ana Test")["properties"] == {"city": "Iasi"}
