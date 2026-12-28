"""H658: a member at another hub takes part in one room of this one: writes in it, reads it in its order from the moment
of joining, and nothing else; and the owner can end that at any moment.

The two hubs of ``test_h245_one_room_two_hubs`` with the member's HTTP routes. ``test_h245_two_real_hubs.py`` does the main
story with two running installations.
"""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from agents.core import room_relay
from agents.core.room_peers import RoomPeerError
from agents.core.room_relay import RoomRelay
from agents.core.routers import room_peers as peers_router
from agents.core.routers._deps import admin_guard
from tests.test_h245_one_room_two_hubs import TARGET_URL, hubs, join, say_much  # noqa: F401
from tests.test_h658_remote_members import _approve_invite

BOTH = ["message", "read"]


def words(page: dict) -> list[tuple]:
    return [(row["from"]["kind"], row["text"]) for row in page["said"]]


@pytest.fixture
async def room(hubs, tmp_path, monkeypatch):  # noqa: F811
    """A room at home with a past, and the laptop's owner at the routes of the laptop."""
    monkeypatch.setattr("agents.core.agent_overrides.refusal_here", lambda *_a: "")
    home, laptop, gate, asked = hubs.home, hubs.laptop, asyncio.Event(), []
    gate.set()

    async def handle_input(prompt, *, channel, agent_override=None, session_id=None):
        asked.append(prompt)
        await gate.wait()
        return f"answer to {prompt.splitlines()[-1]}"

    home.orch.handle_input, home.orch.agents = handle_input, {"jarvis": object()}
    for name, hub in (("home", home), ("laptop", laptop)):
        hub.relay = hub.orch.room_relay = RoomRelay(lambda hub=hub: hub.orch, hub.svc, path=tmp_path / f"{name}_relay.json", clock=hubs.clock)
    ident = home.store.create("Trip", description="SECRET PLAN", agents=["jarvis"])["id"]
    home.store.add_message(ident, "user", "before the laptop came")
    out = home.svc.invite(ident, "laptop", [], target_url=TARGET_URL, permissions=BOTH)
    await _approve_invite(home, out)
    link = (await laptop.svc.join(home.svc.issue_bundle(out["invitation"]["id"])["bundle"]))["id"]
    monkeypatch.setattr(peers_router, "get_orch", lambda: laptop.orch)
    laptop.app.dependency_overrides = {admin_guard: lambda: None}
    web = httpx.AsyncClient(transport=httpx.ASGITransport(app=laptop.app), base_url="http://hub")
    path = f"/api/room-peers/links/{link}/messages"

    async def say(text, event="event-0001"):
        answer = await web.post(path, json={"text": text, "client_event_id": event})
        return answer.status_code, answer.json()

    async def read(after=0, wait=0):
        answer = await web.get(f"{path}?after={after}&wait={wait}")
        return answer.status_code, answer.json()

    async def quiet():
        while home.relay._answering:
            await asyncio.sleep(0.005)

    return SimpleNamespace(hubs=hubs, home=home, laptop=laptop, id=ident, link=link, web=web, say=say, read=read, quiet=quiet,
                           gate=gate, asked=asked, member=lambda: home.svc.status()["members"][-1])


async def test_the_card_says_what_the_member_will_read(room):
    title = room.home.queue.get(1).title
    assert "write in this room and get an agent's answer, read what is said in this room from then on" in title


async def test_a_member_reads_what_was_said_since_it_joined_and_nothing_of_how_or_before(room):
    store, ident = room.home.store, room.id
    store.add_message(ident, "user", "who comes along?")
    store.add_tool_result(ident, agent="jarvis", child="", tool="mail_search", outcome="ok", summary="TOOL TRACE")
    store.start_discussion(ident, topic="where to?", agents=["jarvis", "friday"], max_turns=2, max_seconds=60, by="owner")
    store.add_message(ident, "assistant", "I do; the key is sk-ant-api03-" + "a" * 90 + "AA", agent="jarvis")
    status, page = await room.read()
    assert status == 200 and words(page)[:2] == [("person", "who comes along?"), ("person", "where to?")]
    whole = json.dumps(page)
    for never in ("before the laptop came", "TOOL TRACE", "mail_search", "SECRET PLAN", "max_turns", "a" * 90):
        assert never not in whole, never
    assert [set(row) for row in page["said"]] == [{"seq", "prev", "at", "from", "text"}] * 3
    assert room.member()["joined_seq"] == 1 and page["said"][0]["prev"] == 1
    # The numbers have holes where the member may not look; each message names the one before it.
    assert page["said"][1]["prev"] == page["said"][0]["seq"] and page["said"][2]["seq"] > page["said"][1]["seq"] + 1
    assert (await room.read(page["last"]))[1]["said"] == []


async def test_each_message_is_answered_in_turn_and_names_what_it_answers(room):
    room.gate.clear()
    first, second = (await room.say("one"))[1]["message"], (await room.say("two", "event-0002"))[1]["message"]
    assert (first["state"], second["seq"]) == ("working", first["seq"] + 1)
    assert (await room.say("one"))[1]["message"] == first                            # the answer got lost, and it is sent again
    room.home.store.add_message(room.id, "user", "somebody at home meanwhile")
    waiting = asyncio.create_task(room.read(second["seq"] + 1, wait=5))
    await asyncio.sleep(0.02)
    assert not waiting.done() and len(room.asked) == 1                              # the second waits for the first
    room.gate.set()
    assert [row["answers"] for row in (await waiting)[1]["said"]][:1] == [first["seq"]]
    await room.quiet()
    page = (await room.read())[1]
    assert words(page) == [("member", "one"), ("member", "two"), ("person", "somebody at home meanwhile"),
                           ("agent", "answer to one"), ("agent", "answer to two")]
    assert [row.get("answers") for row in page["said"]] == [None, None, None, first["seq"], second["seq"]]
    assert "before the laptop came" not in "".join(room.asked)
    # The grant is renewed on the way, and reading goes on where it was.
    room.hubs.clock.t += 2 * 3600
    assert words((await room.read(second["seq"]))[1])[0] == ("person", "somebody at home meanwhile")


async def test_nothing_leaves_after_the_membership_is_taken_back(room):
    room.gate.clear()
    assert (await room.say("one"))[0] == 200 and (await room.say("two", "event-0002"))[0] == 200
    while not room.asked:
        await asyncio.sleep(0.005)
    waiting = asyncio.create_task(room.read((await room.read())[1]["last"], wait=10))
    await asyncio.sleep(0.05)
    room.home.svc.revoke_member(room.member()["id"])
    began = time.monotonic()
    status, answer = await waiting
    assert (status, answer["reason"]) == (403, "membership_revoked") and time.monotonic() - began < 3
    room.gate.set()
    await room.quiet()
    assert len(room.asked) == 1                                                    # nobody was asked the second question any more
    kept = [(row["role"], row["text"]) for row in room.home.store.history(room.id)][1:]
    assert kept[:2] == [("user", "one"), ("user", "two")] and [text for _role, text in kept[2:]] == ["[stopped before an answer]"] * 2
    for step in (room.read(), room.say("three", "event-0003")):
        assert (await step)[1]["reason"] == "link_revoked"
    assert len(room.home.store.history(room.id)) == 5


async def test_an_answer_that_left_the_room_in_time_does_not_leave_the_hub_after_the_revocation(room, monkeypatch):
    """Taken back between looking the messages up and sending them."""
    assert (await room.say("one"))[0] == 200
    await room.quiet()
    look = room.home.store.said_since

    def and_then_revoked(*asked):
        page = look(*asked)
        room.home.svc.revoke_member(room.member()["id"])
        return page

    monkeypatch.setattr(room.home.store, "said_since", and_then_revoked)
    status, answer = await room.read()
    assert (status, answer) == (403, {"ok": False, "reason": "membership_revoked"})


async def test_each_right_is_asked_for_and_neither_brings_the_other(room):
    ask = room.laptop.svc.ask
    for permissions, may, may_not in ((["message"], "message", "room_said"), (["read"], "room_said", "message")):
        link = (await join(room.hubs, permissions))[1]
        good = {"message": {"id": "a" * 12, "text": "hi", "chat": "b" * 12}, "room_said": {"after": 0}}
        assert (await ask(link, may, good[may]))["ok"] is True
        assert (await ask(link, may_not, good[may_not]))["reason"] == "permission_denied"
        assert (await ask(link, "room_page", {"after_seq": 0}))["reason"] == "permission_denied"
        step = room.laptop.relay.read(link) if permissions == ["message"] else room.laptop.relay.say(link, "x", event_id="event-0001")
        with pytest.raises(RoomPeerError, match="permission_denied"):
            await step
    await room.quiet()


async def test_a_cursor_or_a_message_that_is_none_is_refused(room):
    ask = room.laptop.svc.ask
    for wrong in ({"after": -1}, {"after": "0"}, {"after": True}, {"limit": 0}, {"limit": 10**6}, {"wait": "long"}, {"after": 1.5}):
        assert (await ask(room.link, "room_said", wrong))["reason"] == "bad_cursor", wrong
    for body in ({"text": " ", "client_event_id": "event-0001"}, {"text": "x"}, {"text": "x", "client_event_id": "short"},
                 {"text": "x" * 16_001, "client_event_id": "event-0001"}, {"text": "x", "client_event_id": "../../x-y"}):
        assert (await room.web.post(f"/api/room-peers/links/{room.link}/messages", json=body)).status_code == 422, body
    assert len(room.home.store.history(room.id)) == 1


@pytest.mark.parametrize(("page", "reason"), [
    ({"said": [{"seq": 5, "prev": 4}], "last": 5}, "out_of_order"),                 # one between is missing
    ({"said": [{"seq": 4, "prev": 3}, {"seq": 6, "prev": 5}], "last": 6}, "out_of_order"),
    ({"said": [{"seq": 5, "prev": 3}, {"seq": 4, "prev": 3}], "last": 5}, "out_of_order"),
    ({"said": [{"seq": 3, "prev": 2}], "last": 3}, "out_of_order"),                 # already read
    ({"said": [{"seq": 4, "prev": 3}], "last": 3}, "out_of_order"),
    ({"said": ["x"], "last": 9}, "out_of_order"), ({"said": None, "last": 9}, "bad_answer"), ({"said": []}, "bad_answer"),
    ({"said": [], "last": 2}, "room_went_back")])
async def test_what_comes_out_of_its_order_is_refused_and_not_shown(room, monkeypatch, page, reason):
    async def answers(*_asked, **_how):
        return {"ok": True, **page}

    monkeypatch.setattr(room.laptop.svc, "ask", answers)
    status, answer = await room.read(3)
    assert answer["reason"] == reason and status in (409, 502)


async def test_a_reader_who_was_away_for_longer_than_the_room_remembers_is_told(room):
    assert (await room.read())[1]["missed"] is False
    say_much(room.home, room.id)
    page = (await room.read(1))[1]
    assert page["missed"] is True and page["said"][-1]["seq"] < page["last"]        # and the rest comes with the next page
    rest = (await room.read(page["said"][-1]["seq"]))[1]
    assert rest["missed"] is False and rest["said"][-1]["text"] == "804"


async def test_reading_along_has_a_budget_of_its_own_and_a_long_message_says_that_it_is_cut(room, monkeypatch):
    monkeypatch.setattr("agents.core.room_peers.READS_PER_HOUR", 5)
    monkeypatch.setattr(room_relay, "MAX_ROW_CHARS", 10)
    monkeypatch.setattr(room_relay, "MAX_PAGE_CHARS", 15)
    for text in ("0123456789", "0123456789 and more"):
        room.home.store.add_message(room.id, "user", text)
    first = (await room.read())[1]
    assert [row.get("cut") for row in first["said"]] == [None] and first["last"] == 3           # a page has room for one
    assert (await room.read(2))[1]["said"][0] | {"at": 0} == {
        "seq": 3, "prev": 2, "at": 0, "from": {"kind": "person", "name": ""}, "text": "0123456789", "cut": True}
    for _ in range(3):
        await room.read()
    status, answer = await room.read()
    assert (status, answer["reason"]) == (429, "ops_budget_exhausted")
    assert (await room.say("still possible"))[0] == 200                              # looking on does not use up speaking
    await room.quiet()


async def test_the_answers_in_a_room_that_somebody_elsewhere_reads_use_nothing_private(room):
    assert room.home.svc.shares(room.id) is True                                   # H278: such a turn runs as in a group
    room.home.svc.revoke_member(room.member()["id"])
    assert room.home.svc.shares(room.id) is False


def test_the_terminal_reads_and_writes_in_the_room():
    from tests.test_h658_remote_members import _nerva

    path = "/api/room-peers/links/l1/messages"
    assert _nerva(["rooms", "say", "l1", "hello", "--id", "event-0001"])[1] == [
        ("POST", path, {"text": "hello", "client_event_id": "event-0001"})]
    made = _nerva(["rooms", "say", "l1", "hello"])[1][0][2]["client_event_id"]
    assert len(made) == 32 and made != _nerva(["rooms", "say", "l1", "hello"])[1][0][2]["client_event_id"]
    assert _nerva(["rooms", "read", "l1", "--after", "7", "--wait", "99"])[1] == [("GET", f"{path}?after=7&wait=15.0", None)]
    invited = _nerva(["rooms", "invite", "r1", "ana", "--allow", "message", "--allow", "read", "--url", TARGET_URL])[1]
    assert invited[0][2]["permissions"] == ["message", "read"]
