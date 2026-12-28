"""The hub's half of what only HUD v1 could do: the inbox names the requests that are one request
asked again, and what it names is what the route that denies them together takes.

The pages are in ``frontend/src/test/old-page-routes.test.tsx``; that no route is left without a
place is held by ``tests/test_hud_v2_parity.py``."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.core.autonomy.action_approvals import ActionApprovalQueue
from agents.core.autonomy.approval_grouping import OwnerRegistrationContext

ASKED = {"tool": "mail.send", "agent": "friday", "args": {"to": "dana@example.com"}, "summary": "Send the offer"}


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    """The two routers with their own code; only who is let in and the rest of the hub are stand-ins."""
    from agents.core import app_state
    from agents.core.routers import _component, actions, autonomy
    from agents.core.routers._deps import admin_guard

    cards = ActionApprovalQueue(tmp_path / "cards.json")
    orch = SimpleNamespace(action_approvals=cards, get_setting=lambda _key, default=None: default,
                           autonomy_queue=SimpleNamespace(pending_decisions=lambda **_: []))
    app = FastAPI()
    app.include_router(actions.router)
    app.include_router(autonomy.router)
    app.dependency_overrides[admin_guard] = lambda: None
    for module in (actions, autonomy, app_state, _component):
        monkeypatch.setattr(module, "get_orch", lambda: orch)
    return SimpleNamespace(client=TestClient(app), cards=cards)


def _ask(cards, **more):
    return cards.request({**ASKED, **more}, grouping_context=OwnerRegistrationContext())["id"]


def _read(inbox) -> dict:
    reply = inbox.client.get("/autonomy/approvals")
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_the_inbox_names_the_same_request_asked_again_and_denies_exactly_those(inbox):
    first, second, other = _ask(inbox.cards), _ask(inbox.cards), _ask(inbox.cards, args={"to": "radu@example.com"})
    seen = _read(inbox)
    assert {card["ref"] for card in seen["tool_cards"]} == {first, second, other}
    [group] = seen["tool_card_groups"]
    assert (group["leader_id"], group["member_ids"]) == (first, [first, second])

    denied = inbox.client.post(f"/api/actions/groups/{group['id']}/reject", json={
        "snapshot": group["snapshot"], "member_ids": group["member_ids"], "reason": "asked twice"})
    assert denied.status_code == 200, denied.text
    assert [(card["id"], card["status"]) for card in denied.json()["actions"]] == [(first, "rejected"), (second, "rejected")]
    after = _read(inbox)
    assert [card["ref"] for card in after["tool_cards"]] == [other]
    assert after["tool_card_groups"] == []


def test_one_more_that_came_meanwhile_is_not_denied_unseen(inbox):
    _ask(inbox.cards), _ask(inbox.cards)
    [group] = _read(inbox)["tool_card_groups"]
    _ask(inbox.cards)
    refused = inbox.client.post(f"/api/actions/groups/{group['id']}/reject",
                                json={"snapshot": group["snapshot"], "member_ids": group["member_ids"]})
    assert refused.status_code == 409
    assert len(_read(inbox)["tool_cards"]) == 3


def test_a_request_asked_once_is_in_no_group(inbox):
    _ask(inbox.cards)
    assert _read(inbox)["tool_card_groups"] == []
