"""H085: a conversation that went to another hub takes no message here, whichever way the message comes in.

One hub, through its HTTP door (the harness of ``test_h060_hold_after_stop.py``). The hub at the other end is a stand-in
that takes the conversation; ``test_h085_a_conversation_moves.py`` has both ends.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from agents.core import held_input, quick_commands
from agents.core.llm import vlm
from agents.core.llm.egress import llm_async_client
from agents.core.session_moves import SessionMoves
from tests.test_h060_hold_after_stop import (  # noqa: F401 - fixtures
    GUEST,
    OWNER,
    SID,
    hub,
    image_question,
    rig,
    texts,
    users,
)
from tests.test_h277_selected_composer import _bind_native_store
from tests.test_h277_vision_auto_consumer import route  # noqa: F401 - a fixture
from tests.test_h277_xai_image import _answer, _body, _preview, _selected

LINK = {"id": "l1", "label": "Home", "permissions": ["sessions"], "status": "active"}


class OtherHub:
    """The peer service of this hub, with a hub behind its one link that takes whatever it is given."""

    async def ask(self, _link, op, _fields, *, quiet):
        assert op == "session_give"
        return {"ok": True, "session": "there"}

    def link(self, _link):
        return LINK

    def offer(self, *_a):
        pass

    def record(self, *_a, **_kw):
        pass


@pytest.fixture
async def away(hub):  # noqa: F811
    """A conversation of this hub, and the owner's step that hands it over."""
    hub.orch.session_moves = SessionMoves(lambda: hub.orch, OtherHub(), path=hub.tmp / "moves.json")
    assert (await hub.say("Lisbon?"))["reply"].endswith("answer")

    async def hand_over():
        answer = await hub.post("/api/room-peers/conversations", {"session_id": SID, "link_id": "l1"})
        assert answer.status_code == 200 and answer.json()["conversation"]["state"] == "away", answer.text

    return SimpleNamespace(hub=hub, hand_over=hand_over)


@pytest.mark.parametrize("path,more", [("chat-prepared", {"selected_turn": True}), ("selected-chat", {})])
@pytest.mark.parametrize("kept", [False, True])
async def test_an_image_question_is_refused_where_the_conversation_is_not(away, path, more, kept):
    await away.hand_over()
    headers = {**OWNER, **({"X-Nerva-Turn-Id": "2" * 32, "X-Nerva-Reconnect": "c" * 64} if kept else {})}
    answer = await away.hub.post(f"/api/vlm/composer/{path}", image_question(**more), who=headers)
    assert "This conversation is at Home now" in answer.text, answer.text
    assert kept or (answer.status_code, answer.json()["reason"]) == (409, "conversation_elsewhere")


def test_an_image_question_reviewed_before_the_conversation_went_is_not_sent_to_the_model(route, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    orch, backend, sid = _selected(monkeypatch)
    _bind_native_store(orch, monkeypatch, tmp_path, sid)

    def respond(request):
        route.requests.append(request)
        return httpx.Response(200, json=_answer("A blue square."))

    monkeypatch.setattr(vlm, "llm_async_client", lambda provider, **kwargs:
                        llm_async_client(provider, transport=httpx.MockTransport(respond), **kwargs))
    moves = SessionMoves(lambda: orch, OtherHub(), path=tmp_path / "moves.json")
    monkeypatch.setattr(orch, "session_moves", moves, raising=False)
    try:
        reviewed = _preview(route, sid)
        moves._moves.data["away"][sid] = {"state": "away", "peer": "Home"}
        refused = route.client.post("/api/vlm/composer/chat-prepared", json=_body(reviewed, sid))
        assert (refused.status_code, route.requests) == (409, []) and "is at Home now" in refused.json()["error"], refused.text
        assert asyncio.run(orch.memory.get_history(sid)) == []
        # It is back: the same review still stands.
        moves._moves.data["away"][sid]["state"] = "back"
        assert route.client.post("/api/vlm/composer/chat-prepared", json=_body(reviewed, sid)).json()["committed"] is True
    finally:
        asyncio.run(backend.aclose())


async def test_a_guest_is_not_told_where_the_owners_conversation_went(away):
    await away.hand_over()
    for path in ("chat-prepared", "selected-chat"):
        answer = await away.hub.post(f"/api/vlm/composer/{path}", image_question(), who=GUEST)
        assert answer.status_code in (401, 403, 422) and "Home" not in answer.text, (path, answer.text)


async def test_an_image_question_that_waits_for_a_reply_is_refused_when_the_conversation_goes_meanwhile(away):
    running = await away.hub.begin()
    going = asyncio.create_task(away.hand_over())
    await asyncio.sleep(0.05)
    behind = asyncio.create_task(away.hub.post("/api/vlm/composer/selected-chat", image_question(), who=OWNER))
    await asyncio.sleep(0.05)
    away.hub.finish.set()
    await running
    await going
    answer = (await behind).json()       # it is on its way there, or there already
    assert answer["reason"] == "conversation_elsewhere" and "Home" in answer["error"]


@pytest.mark.parametrize("door", ["/chat", "/chat/stream"])
async def test_a_command_that_is_a_message_to_the_model_is_refused_and_any_other_command_works(away, door, monkeypatch):
    await away.hand_over()
    asked = len(away.hub.asked)
    monkeypatch.setattr(quick_commands, "configured", lambda: {
        "p": {"type": "alias", "target": "/plan"}, "act": {"type": "alias", "target": "/plan off"}})
    # These hand the model a message; /plan alone plans what was talked about.
    for text in ("/plan the trip", "/plan", "/p", "/moa where to?"):
        answer = await away.hub.post(door, {"message": text, "session_id": SID})
        assert "This conversation is at Home now" in answer.text, (text, answer.text)
    assert len(away.hub.asked) == asked
    for text in ("/status", "/plan status", "/plan off"):
        assert "is at Home now" not in (await away.hub.post(door, {"message": text, "session_id": SID})).text, text
    assert held_input.waits(away.hub.orch, "/p") and not held_input.waits(away.hub.orch, "/act")


@pytest.mark.parametrize("named", [True, False])
async def test_a_message_that_waited_here_is_not_lost_when_it_is_sent_after_the_conversation_went(away, named):
    hub = away.hub  # noqa: F811
    await hub.paused()
    ident = (await hub.say("and Porto?"))["held"]["id"]
    await away.hand_over()
    asked = len(hub.asked)
    said = await (hub.say("and Porto?", held_id=ident) if named else hub.say("/queue send 1"))
    assert "This conversation is at Home now" in said["reply"] and "still waits" in said["reply"]
    assert texts(await hub.held()) == [(1, "and Porto?", "held")] and len(hub.asked) == asked
    hub.orch.session_moves._moves.data["away"][SID]["state"] = "back"
    assert (await hub.say("/queue send 1"))["reply"].endswith("answer")
    assert "already sent" in (await hub.say("and Porto?", held_id=ident))["reply"]
