"""H475: a room outlives the hub that held it, and at no moment do two hubs take messages in it.

The two hubs of ``test_h245_one_room_two_hubs`` with the room routes a person uses on each of them; the messages
between them go through the real peer routes and signatures. ``test_h245_two_real_hubs.py`` does the story with two
running installations and a kill.
"""
from __future__ import annotations

import asyncio
import contextvars
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core import room_follow
from agents.core.room_follow import RoomFollow
from agents.core.room_peers import RoomPeerError
from agents.core.rooms import RoomStore
from agents.core.routers import rooms as rooms_router
from tests.test_h245_one_room_two_hubs import BOTH, TARGET_URL, hubs, join, role, said  # noqa: F401
from tests.test_h658_remote_members import _approve_invite, _hub

DAY = 86_400
_here: contextvars.ContextVar = contextvars.ContextVar("hub")


class Two(SimpleNamespace):
    """A room at home, a copy at the laptop that may stand in, and the owner at the console of either."""

    async def ask(self, hub, method: str, path: str = "", **body):
        token = _here.set(hub.orch)
        try:
            answer = await hub.web.request(method, f"/api/rooms/{self.room}{path}", json=body or None)
            return answer.status_code, answer.json()
        finally:
            _here.reset(token)

    async def say(self, hub, text: str) -> str:
        """"" when the hub took the message, else why it did not."""
        status, answer = await self.ask(hub, "POST", "/message", message=text)
        return "" if status == 200 else answer["error"]

    async def promote(self, hub, **more):
        return await self.ask(hub, "POST", "/promote", confirm=True, **more)

    async def sync(self) -> str:
        return (await self.laptop.follow.sync(self.link))["copy"]["problem"]

    def restart(self, name: str):
        """The hub's process ends and starts again: what it had only in memory is gone."""
        hub = getattr(self, name)
        hub.store = RoomStore(hub.store.path, host_id=name, signing_secret="", lease_clock=self.time)
        hub.orch.rooms = hub.store
        hub.follow = hub.orch.room_follow = RoomFollow(lambda: hub.orch, hub.svc, clock=self.clock)


@pytest.fixture
async def two(hubs, monkeypatch):  # noqa: F811
    monkeypatch.setattr("agents.core.routers.rooms.get_orch", lambda: _here.get())
    monkeypatch.setattr("agents.core.routers._component.get_orch", lambda: _here.get())
    monkeypatch.setattr("agents.core.agent_overrides.refusal_here", lambda *_a: "")
    monkeypatch.setattr(room_follow, "HAND_BACK_SECONDS", 0.2, raising=False)
    app = FastAPI()
    app.include_router(rooms_router.router)
    app.dependency_overrides = {rooms_router.user_guard: lambda: None, rooms_router.admin_guard: lambda: None}
    out = Two(hubs=hubs, clock=hubs.clock, wire=hubs.wire, home=hubs.home, laptop=hubs.laptop, time=lambda: (hubs.clock(), hubs.clock()))

    async def handle_input(prompt, *, channel, agent_override=None, session_id=None):
        return f"answer to {prompt.splitlines()[-1]}"

    for hub in (hubs.home, hubs.laptop):
        hub.orch.handle_input, hub.orch.agents, hub.orch.room_follow = handle_input, {"jarvis": object()}, hub.follow
        hub.web = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub")
        if hasattr(hub.store, "lease"):
            hub.store.lease.clock = out.time
    out.room, out.link = await join(hubs)
    assert await out.say(hubs.home, "Lisbon?") == ""
    assert (await hubs.laptop.follow.follow(out.link, True))["copy"]["problem"] == ""
    return out


async def test_a_cut_line_never_leaves_two_hubs_that_take_messages(two):
    """Home and the laptop both run and cannot reach each other. The owner tries on both, all the time."""
    two.wire.down = True
    took = []
    for hour in range(0, 40):
        await two.sync()
        if role(two.laptop, two.room)[0] != "owner":
            await two.promote(two.laptop, expected_epoch=1)
        if role(two.home, two.room)[0] != "owner" or await two.say(two.home, "still mine?") != "":
            await two.promote(two.home)
        writers = [name for name in ("home", "laptop") if await two.say(getattr(two, name), f"{name} at {hour}") == ""]
        assert len(writers) <= 1, (hour, writers)
        took += [(hour, name) for name in writers]
        two.clock.t += 3600
    assert took[0] == (0, "home") and took[-1] == (39, "laptop")              # and the room did not die with the line
    assert role(two.home, two.room) == ("owner", 1) and role(two.laptop, two.room) == ("owner", 2)

    # The line is back. Home takes no message before it heard of the takeover, and not after.
    two.wire.down = False
    assert await two.say(two.home, "I am back") == "holder_unconfirmed"
    assert await two.sync() == "" and await two.say(two.home, "I am back") == "room_not_authority"
    assert role(two.home, two.room) == ("replica", 2) and said(two.home, two.room) == said(two.laptop, two.room)
    (aside,) = [r["id"] for r in two.home.store.list() if r["id"] != two.room]
    assert "home at 0" in said(two.home, aside)                             # what only home had is kept there


async def test_a_hub_that_is_off_is_replaced_at_once_on_the_owners_word_and_asks_before_it_writes_again(two):
    two.wire.down = True                                                        # home is dead
    status, refused = await two.promote(two.laptop, expected_epoch=1)
    assert (status, refused["error"]) == (409, "holder_may_write")
    assert "may take the room over in 24 hours" in refused["detail"] and "switched off" in refused["detail"]
    assert await two.say(two.laptop, "too early") == "room_not_authority"
    assert (await two.promote(two.laptop, expected_epoch=1, holder_off=True))[1]["authority_epoch"] == 2
    assert await two.say(two.laptop, "I booked it") == ""

    # Home starts again, the line still cut: its first message is refused, whoever sends it and however.
    two.restart("home")
    before = said(two.home, two.room)
    for path in ("/message", "/retry"):
        status, refused = await two.ask(two.home, "POST", path, message="I am back")
        assert (status, refused["error"]) == (409, "holder_unconfirmed") and "laptop may have taken this room over" in refused["detail"]
    assert (await two.ask(two.home, "PATCH", name="Mine"))[1]["error"] == "holder_unconfirmed"
    status, refused = await two.promote(two.home)                               # nor does it take a new number by itself
    assert (status, refused["error"]) == (409, "holder_may_write")
    assert said(two.home, two.room) == before and role(two.home, two.room) == ("owner", 1)
    state = (await two.ask(two.home, "GET", "/replica-state"))[1]["standing"]
    assert state["writable"] is False and state["stands_in"] == "laptop"

    two.wire.down = False
    assert await two.sync() == "" and role(two.home, two.room) == ("replica", 2)
    assert said(two.home, two.room) == said(two.laptop, two.room)


async def test_a_hub_that_was_only_started_again_writes_after_the_next_round(two):
    two.restart("home")
    assert await two.say(two.home, "Porto?") == "holder_unconfirmed"
    assert await two.sync() == "" and await two.say(two.home, "Porto?") == ""


async def test_the_room_goes_over_and_back_while_both_run_and_nothing_said_is_lost(two):
    assert await two.say(two.home, "not copied yet") == ""
    status, taken = await two.promote(two.laptop, expected_epoch=1)
    assert (status, taken["authority_epoch"]) == (200, 2)
    assert await two.say(two.home, "and now?") == "handed_over"                 # home stopped first
    assert "not copied yet" in said(two.laptop, two.room) and len(two.home.store.list()) == 1
    assert await two.say(two.laptop, "at the laptop") == "" and await two.sync() == ""

    # Home cannot call the laptop: it waits for its next round, and the laptop stops before home begins.
    asked = asyncio.create_task(two.promote(two.home, expected_epoch=2))
    await asyncio.sleep(0.02)
    assert await two.say(two.laptop, "one more") == "" and await two.say(two.home, "not yet") == "room_not_authority"
    assert await two.sync() == ""
    status, back = await asked
    assert (status, back["authority_epoch"]) == (200, 3)
    assert await two.say(two.laptop, "too late") == "room_not_authority" and await two.say(two.home, "home again") == ""
    assert await two.sync() == "" and said(two.laptop, two.room) == said(two.home, two.room)
    assert {"at the laptop", "one more", "home again"} <= set(said(two.home, two.room))
    assert len(two.home.store.list()) == len(two.laptop.store.list()) == 1      # nothing had to be set aside


async def test_the_holder_at_the_laptop_stops_as_well_when_home_does_not_hear_it(two):
    assert (await two.promote(two.laptop))[0] == 200 and await two.sync() == ""
    two.wire.down = True
    assert (await two.promote(two.home))[1]["error"] == "holder_may_write"
    two.clock.t += DAY + 1
    assert await two.say(two.laptop, "x") == "holder_unconfirmed"
    assert (await two.promote(two.home))[1]["error"] == "holder_may_write"      # its own wait is the longer one
    two.clock.t += DAY // 50
    assert (await two.promote(two.home))[1]["authority_epoch"] == 3
    assert await two.say(two.home, "on we go") == "" and await two.say(two.laptop, "x") == "holder_unconfirmed"


async def test_a_promise_whose_answer_is_lost_or_that_comes_late_or_twice_makes_no_second_writer(two, monkeypatch):
    # The answer that says "I keep to your promise" never arrives: the laptop has no right yet, however long it waits.
    fresh, link = await join(two.hubs)
    two.room, two.link = fresh, link
    send, lost = two.wire.post, []

    async def loses_answers(url, headers, body):
        answer = await send(url, headers, body)
        if b'"promise"' in body:
            lost.append((url, headers, body))
            raise ConnectionError("cut")
        return answer

    monkeypatch.setattr(two.wire, "post", loses_answers)
    await two.laptop.follow.follow(link, True)
    assert lost and two.home.store.lease.armed(fresh) and two.laptop.store.lease.wait_left(fresh) is None
    monkeypatch.setattr(two.wire, "post", send)
    two.wire.down = True
    two.clock.t += 3 * DAY
    assert (await two.promote(two.laptop))[1]["error"] == "holder_may_write"

    # Sent again, or on the way for a day, an old promise gives the holder no new time.
    two.wire.down = False
    assert await two.sync() == "" and await two.say(two.home, "one") == ""
    ticket = two.home.store.lease.ticket(fresh)
    two.clock.t += DAY - 10
    late = {"ticket": ticket, "seconds": DAY}
    member = two.home.svc.stand_in_of(fresh)["id"]
    assert two.home.store.lease.promised(fresh, member, late) is True and await two.say(two.home, "two") == ""
    assert two.home.store.lease.promised(fresh, member, late) is False
    two.clock.t += 11
    assert await two.say(two.home, "three") == "holder_unconfirmed"
    for wrong in (None, {}, {"ticket": "x", "seconds": DAY}, {"seconds": DAY}, {"ticket": two.home.store.lease.ticket(fresh), "seconds": 10**9},
                  {"ticket": two.home.store.lease.ticket(fresh), "seconds": "9"}):
        assert two.home.store.lease.promised(fresh, member, wrong) is False


async def test_the_wait_goes_on_over_a_restart_and_is_never_shorter(two):
    two.wire.down = True
    two.clock.t += DAY // 2
    assert await two.sync() == "transport_failed"
    two.restart("laptop")
    two.clock.t += DAY // 4
    assert (await two.promote(two.laptop))[1]["error"] == "holder_may_write"
    two.clock.t += DAY // 4 + DAY // 50
    assert await two.say(two.home, "x") == "holder_unconfirmed"
    assert (await two.promote(two.laptop))[1]["authority_epoch"] == 2


async def test_a_computer_that_slept_does_not_count_the_night_as_a_minute(two):
    """Some systems stop the clock of a sleeping computer. The time of day tells the holder; the other hub just waits longer."""
    day = two.clock.t
    for hub in (two.home, two.laptop):
        hub.store.lease.clock = lambda: (day + 60, two.clock.t)
    two.wire.down = True
    two.clock.t += 2 * DAY
    assert await two.say(two.home, "good morning") == "holder_unconfirmed"
    assert (await two.promote(two.laptop))[1]["error"] == "holder_may_write"


@pytest.mark.parametrize("end", ["revoke", "stop copying", "leave", "fewer rights"])
async def test_a_hub_that_no_longer_stands_in_is_not_waited_for(two, end):
    peers = two.home.svc
    (member,) = peers.status()["members"]
    if end == "revoke":
        peers.revoke_member(member["id"])
    elif end == "fewer rights":
        peers.set_policy(member["id"], [], ["follow"])
    elif end == "stop copying":
        await two.laptop.follow.follow(two.link, False)
    else:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=two.laptop.app), base_url="http://hub") as web:
            from agents.core.routers._deps import admin_guard
            two.laptop.app.dependency_overrides = {admin_guard: lambda: None}
            assert (await web.delete(f"/api/room-peers/links/{two.link}")).json()["ok"] is True
    if end in ("revoke", "fewer rights"):
        assert two.home.store.lease.armed(two.room)                             # it may still act on the old word …
        assert await two.sync() in ("membership_revoked", "room_reauthorization_required")
    assert not two.home.store.lease.armed(two.room)                             # … until it has heard, and says so
    two.clock.t += 40 * DAY
    assert await two.say(two.home, "alone") == ""
    assert (await two.promote(two.laptop))[1]["error"] == "holder_may_write"


async def test_only_one_hub_at_a_time_may_stand_in_for_a_room(two):
    with pytest.raises(RoomPeerError, match="stand_in_taken"):
        two.home.svc.invite(two.room, "tablet", [], target_url=TARGET_URL, permissions=BOTH)
    copy = two.home.svc.invite(two.room, "tablet", [], target_url=TARGET_URL, permissions=["follow"])
    assert copy["task_id"]


@pytest.mark.parametrize("end", ["revoke", "stop copying"])
async def test_a_hub_that_took_the_room_over_does_not_give_it_back_by_ending_the_link(two, end):
    """Home was dead and is started again. The link ends before home has heard that the laptop goes on with the room."""
    two.wire.down = True
    assert (await two.promote(two.laptop, holder_off=True))[1]["authority_epoch"] == 2
    two.restart("home")
    two.wire.down = False
    if end == "revoke":
        two.home.svc.revoke_member(two.home.svc.stand_in_of(two.room)["id"])
        assert await two.sync() == "membership_revoked"
    else:
        await two.laptop.follow.follow(two.link, False)
    assert await two.say(two.laptop, "I hold it") == "" and await two.say(two.home, "so do I") == "holder_unconfirmed"


async def _tablet_instead(two, tmp_path):
    """The owner takes the right away from the laptop, which does not hear of it, and gives it to a tablet: ``(tablet, link)``."""
    two.home.svc.revoke_member(two.home.svc.stand_in_of(two.room)["id"])
    tablet = _hub(tmp_path, "tablet", "c" * 32, two.clock, two.wire)
    tablet.store = RoomStore(tmp_path / "tablet_rooms.json", host_id="tablet", signing_secret="", lease_clock=two.time)
    tablet.svc._rooms = lambda: tablet.store
    tablet.orch = SimpleNamespace(rooms=tablet.store, name="tablet", agents={"jarvis": object()}, handle_input=two.home.orch.handle_input)
    tablet.follow = tablet.orch.room_follow = RoomFollow(lambda: tablet.orch, tablet.svc, clock=two.clock)
    tablet.web, two.hubs.floors["tablet"] = two.home.web, {}
    out = two.home.svc.invite(two.room, "tablet", [], target_url=TARGET_URL, permissions=BOTH)
    await _approve_invite(two.home, out)
    link = (await tablet.svc.join(two.home.svc.issue_bundle(out["invitation"]["id"])["bundle"]))["id"]
    assert (await tablet.follow.follow(link, True, wait_seconds=600))["copy"]["problem"] == ""
    return tablet, link


async def _writers(two, *hubs) -> list[str]:  # noqa: F811
    return [hub.orch.name for hub in hubs if await two.say(hub, f"{hub.orch.name}?") == ""]


@pytest.mark.parametrize("cut", [True, False])
async def test_a_new_hub_that_stands_in_does_not_count_on_what_was_promised_to_the_one_before(two, tmp_path, cut):
    """The laptop is out of reach and may still take the room over in a day. The tablet stands in from the time that is settled."""
    tablet, link = await _tablet_instead(two, tmp_path)
    two.wire.down = cut
    two.clock.t += 700                                                          # the tablet's own ten minutes are through
    refused = (await two.promote(tablet))[1]
    assert refused["error"] == ("holder_may_write" if cut else "stand_in_taken") and await _writers(two, two.home, tablet) == ["home"]
    two.wire.down = True
    two.clock.t += DAY * 1.02
    assert (await two.promote(two.laptop))[1]["authority_epoch"] == 2          # it heard nothing, and its wait is over
    assert (await two.promote(tablet))[1]["error"] == "holder_may_write"
    assert await _writers(two, two.home, tablet, two.laptop) == ["laptop"]


async def test_the_new_hub_stands_in_once_the_owner_has_said_that_the_old_one_is_off(two, tmp_path):
    tablet, link = await _tablet_instead(two, tmp_path)
    assert (await two.promote(two.home, holder_off=True))[1]["authority_epoch"] == 2
    assert (await tablet.follow.sync(link))["copy"]["problem"] == "" and await _writers(two, two.home, tablet) == ["home"]
    two.wire.down = True
    two.clock.t += 700
    assert (await two.promote(tablet))[1]["authority_epoch"] == 3 and await _writers(two, two.home, tablet) == ["tablet"]


async def test_two_copies_do_not_take_the_room_from_the_third_hub_that_holds_it(two, tmp_path):
    assert (await two.promote(two.laptop))[0] == 200 and await two.sync() == ""
    tablet, link = await _tablet_instead(two, tmp_path)                         # home and the tablet have copies, the laptop writes
    assert (await two.promote(tablet))[1]["error"] == "holder_may_write"
    asked = asyncio.create_task(two.promote(two.home))
    await asyncio.sleep(0.02)
    assert (await tablet.follow.sync(link))["copy"]["problem"] == ""
    assert (await asked)[1]["error"] == "holder_may_write"
    assert await _writers(two, two.home, tablet, two.laptop) == ["laptop"]


async def test_two_hubs_that_were_both_told_the_other_is_off_stop_as_soon_as_they_meet(two):
    two.wire.down = True
    for hub in (two.home, two.laptop):
        assert (await two.promote(hub, holder_off=True))[1]["authority_epoch"] == 2
        assert await two.say(hub, f"at the {hub.orch.name}") == ""
    two.wire.down = False
    assert await two.sync() == "both_hold_it"
    assert await two.say(two.home, "x") == await two.say(two.laptop, "x") == "both_hold_it"
    assert (await two.promote(two.laptop, expected_epoch=2))[1]["authority_epoch"] == 3
    assert await two.say(two.laptop, "so be it") == "" and await two.sync() == ""
    assert role(two.home, two.room) == ("replica", 3) and said(two.home, two.room) == said(two.laptop, two.room)
    (aside,) = [r["id"] for r in two.home.store.list() if r["id"] != two.room]
    assert "at the home" in said(two.home, aside)


async def test_a_takeover_that_breaks_off_half_way_leaves_the_room_with_its_holder(two, monkeypatch):
    send = two.wire.post

    async def loses_the_word(url, headers, body):
        answer = await send(url, headers, body)
        if b'"room_yield"' in body:
            raise ConnectionError("cut")
        return answer

    monkeypatch.setattr(two.wire, "post", loses_the_word)
    assert (await two.promote(two.laptop))[1]["error"] == "holder_may_write"
    assert await two.say(two.home, "x") == "handed_over" and role(two.laptop, two.room) == ("replica", 1)
    monkeypatch.setattr(two.wire, "post", send)
    assert await two.sync() == "" and await two.say(two.home, "it stays here") == ""


async def test_a_copy_that_was_carried_by_hand_is_taken_over_only_on_the_owners_word(two):
    page = two.home.store.export_log_page(two.room)
    by_hand = SimpleNamespace(store=RoomStore(None, host_id="tablet", signing_secret=""), web=two.home.web)
    by_hand.store.replicate(two.room, page)
    by_hand.orch = SimpleNamespace(rooms=by_hand.store, room_follow=None)
    status, refused = await two.promote(by_hand)
    assert (status, refused["error"]) == (409, "holder_may_write") and "cannot tell" in refused["detail"]
    assert (await two.promote(by_hand, holder_off=True))[1]["authority_epoch"] == 2


async def test_the_owner_chooses_how_long_the_silence_has_to_be(two):
    from agents.core.routers._deps import admin_guard
    two.laptop.app.dependency_overrides = {admin_guard: lambda: None}
    from agents.core.routers import room_peers as peers_router
    token = _here.set(two.laptop.orch)
    was = peers_router.get_orch
    peers_router.get_orch = lambda: _here.get()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=two.laptop.app), base_url="http://hub") as web:
            path = f"/api/room-peers/links/{two.link}/follow"
            assert (await web.put(path, json={"on": True, "wait_seconds": 60})).status_code == 422
            assert (await web.put(path, json={"on": True, "wait_seconds": 600})).json()["link"]["wait_seconds"] == 600
    finally:
        peers_router.get_orch = was
        _here.reset(token)
    two.wire.down = True
    two.clock.t += 601
    assert await two.say(two.home, "x") == "holder_unconfirmed"
    assert (await two.promote(two.laptop))[1]["error"] == "holder_may_write"     # the longer promise from before still stands
    two.clock.t += DAY * 1.02
    assert (await two.promote(two.laptop))[1]["authority_epoch"] == 2
