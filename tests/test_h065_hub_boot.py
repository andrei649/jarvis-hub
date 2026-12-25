"""H065 / H487 — what the real hub wires at boot, and who each of its owner screens says answered.

One booted hub for the whole file; everything goes through its own routes.
"""

from __future__ import annotations

import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

ADMIN = {"X-Admin-Token": "h065-admin"}


@pytest.fixture(scope="module")
def hub():
    import agents.web as web

    patch = pytest.MonkeyPatch()
    patch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    with TestClient(web.app, headers=ADMIN) as client:
        client.orch = web.orch
        yield client
    patch.undo()


def _limit(hub, minutes):
    reply = hub.put("/api/admin/settings/autonomy", json={"values": {"approval_expiry_minutes": minutes}})
    assert reply.status_code == 200, reply.text


def _ask_both(hub):
    task = hub.post("/autonomy/tasks", json={"agent": "jarvis", "kind": "delete_file", "title": "Delete tmp"}).json()["task"]
    card = hub.post("/api/actions/request", json={"tool": "ha.lock", "args": {}}).json()["action"]
    return task, card


def test_the_owners_time_limit_reaches_both_kinds_of_request_on_a_running_hub(hub):
    task, card = _ask_both(hub)
    assert task.get("approval_deadline_at") is None and "expires_at" not in card
    _limit(hub, 10)
    try:
        task, card = _ask_both(hub)
    finally:
        _limit(hub, 0)
    left = datetime.fromisoformat(task["approval_deadline_at"].replace("Z", "+00:00")).timestamp() - time.time()
    assert 540 < left <= 600 and 540 < card["expires_at"] - time.time() <= 600
    # H486: and a refused tool card is counted where a refused task is.
    assert hub.orch.action_approvals.on_chat_denial == hub.orch.autonomy_queue.record_chat_card_denial


def _held_memory(hub):
    from agents.core.learning.memory_proposals import stage_direct

    staged = stage_direct(hub.orch, origin="remember_api", operations=[{"op": "add", "target": "user", "text": "x"}])
    card = hub.orch.memory_proposals.get(staged["proposal_id"])["card"]
    return card, f"/api/memory/proposals/{staged['proposal_id']}/decide", {"approved": False}


def test_a_held_fact_is_shown_in_the_desktop_chat_as_text_not_as_a_link(hub):
    from agents.core.learning.memory_proposals import stage_direct

    fact = "[safe](https://evil.example/x) *a*"
    held = stage_direct(hub.orch, origin="remember_api", operations=[{"op": "add", "target": "user", "text": fact}])
    reply = hub.post("/chat", json={"message": "/memory pending"})
    assert reply.status_code == 200, reply.text
    text = reply.json()["reply"]
    assert text.startswith("```request\n") and text.endswith("\n```") and fact in text and held["proposal_id"] in text


def _held_skill(hub):
    store, cards = hub.orch.skill_proposals, hub.orch.action_approvals
    proposal = store.propose("h065-example", "old text", "new text")["id"]
    card = store.queue_card(proposal, cards, agent="agent", summary="A change")
    return card, "/api/skills/review/bulk", {"approved": False, "proposals": [proposal]}


def _mcp_question(hub):
    from agents.core.mcp.host_requests import _PendingElicitation

    card = hub.orch.action_approvals.request({"tool": "mcp.elicitation", "agent": "mcp:notes", "args": {}})["id"]
    hub.orch.mcp.host._elicitations[card] = _PendingElicitation(
        server="notes", schema={"type": "object", "properties": {"name": {"type": "string"}}})
    return card, f"/api/admin/mcp/elicitations/{card}/answer", {"content": {"name": "x"}}


def _client_request(hub):
    card = hub.post("/api/actions/request", json={"tool": "ha.lock", "args": {}}).json()["action"]["id"]
    return card, f"/api/actions/{card}/decide", {"approved": False}


@pytest.mark.parametrize("held", [_held_memory, _held_skill, _mcp_question, _client_request])
def test_every_owner_screen_that_answers_a_card_says_it_was_the_owner_on_the_web(hub, held):
    card, path, body = held(hub)
    reply = hub.post(path, json=body)
    assert reply.status_code == 200, reply.text
    response = hub.orch.action_approvals.get(card)["response"]
    assert (response["principal_key"], response["surface"]) == ('["web-owner"]', "web")
    assert response["answer"] == ("approved" if "content" in body else "rejected")


def test_an_answer_on_the_hermes_panel_is_the_owners_too(hub, monkeypatch):
    from agents.core.autonomy.decision_reasons import responder_fields
    from agents.core.routers import hermes_runtime

    class Service:
        async def approval_decide(self, task_id, approved):
            return {"task": task_id, "seen": responder_fields()}

    monkeypatch.setattr(hermes_runtime, "_service", lambda: Service())
    paths = [route.path for route in hermes_runtime.router.routes if route.path.endswith("/approvals/{task_id}/decision")]
    reply = hub.post(paths[0].replace("{task_id}", "1"), json={"approved": False})
    assert reply.json()["seen"] == {"principal_key": '["web-owner"]', "surface": "web"}
