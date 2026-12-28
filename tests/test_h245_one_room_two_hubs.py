"""H245: a room lives on one of two hubs at a time, the other keeps a copy, and nobody writes with an old claim.

The two hubs of ``test_h658_remote_members`` talk through the real peer routes and their signatures; here each has
its real room store. ``test_h245_two_real_hubs.py`` does the main story with two running installations.
"""
from __future__ import annotations

import asyncio
import copy
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core import room_follow
from agents.core.autonomy import mode as approval_mode
from agents.core.room_follow import RoomFollow
from agents.core.room_peers import RoomPeerError
from agents.core.rooms import RoomAuthorityError, RoomStore, _compute_event_digest
from agents.core.routers import rooms as rooms_router
from tests.test_h658_remote_members import (
    HUB_M,
    HUB_T,
    TARGET_URL,
    AsgiTransport,
    Clock,
    _approve_invite,
    _hub,
)

BOTH = ["follow", "stand_in"]


class Wire(AsgiTransport):
    """The network between the hubs. ``down`` is a hub that does not answer."""

    down = False

    async def post(self, url, headers, body):
        if self.down:
            raise ConnectionError("no route")
        return await super().post(url, headers, body)


@pytest.fixture
def hubs(tmp_path, monkeypatch):
    clock, apps = Clock(), {}
    wire = Wire(apps)
    floors = {"home": {}, "laptop": {}}
    out = SimpleNamespace(clock=clock, wire=wire, floors=floors)
    for name, hub_id in (("home", HUB_T), ("laptop", HUB_M)):
        hub = _hub(tmp_path, name, hub_id, clock, wire)
        hub.store = RoomStore(tmp_path / f"{name}_rooms.json", host_id=name, signing_secret="")
        hub.svc._rooms = lambda hub=hub: hub.store
        hub.orch = SimpleNamespace(rooms=hub.store, name=name)
        hub.follow = RoomFollow(lambda hub=hub: hub.orch, hub.svc, clock=clock)
        setattr(out, name, hub)
    apps[TARGET_URL] = out.home.app
    # Each hub has its own settings; the store of one process stands in for neither.
    monkeypatch.setattr(approval_mode, "room_mode", lambda orch, room: floors[orch.name].get(room, "auto"))

    def set_room_mode(orch, room, requested, **_kw):
        if approval_mode._RANK[requested] > approval_mode._RANK[floors[orch.name].get(room, "auto")]:
            floors[orch.name][room] = requested

    monkeypatch.setattr(approval_mode, "set_room_mode", set_room_mode)
    return out


async def join(hubs, permissions=BOTH, tools=()) -> tuple[str, str]:
    """A room at home, and the laptop invited to it: ``(the room, the laptop's link)``."""
    room = hubs.home.store.create("Trip", description="Where to go", agents=["jarvis"])["id"]
    out = hubs.home.svc.invite(room, "laptop", list(tools), target_url=TARGET_URL, permissions=permissions)
    await _approve_invite(hubs.home, out)
    link = await hubs.laptop.svc.join(hubs.home.svc.issue_bundle(out["invitation"]["id"])["bundle"])
    return room, link["id"]


def said(hub, room) -> list[str]:
    return [row["text"] for row in hub.store.history(room, 200)]


def role(hub, room) -> tuple[str, int]:
    state = hub.store.replica_state(room)
    return state["authority_role"], state["authority_epoch"]


async def test_the_copy_takes_the_room_over_and_gives_it_back_and_nothing_said_is_lost(hubs):
    room, link = await join(hubs)
    hubs.home.store.add_message(room, "user", "Lisbon?")
    copied = await hubs.laptop.follow.follow(link, True)
    assert copied["copy"] | {"at": 0} == {"role": "replica", "epoch": 1, "host": "home", "last_seq": 1, "problem": "", "at": 0}
    assert said(hubs.laptop, room) == ["Lisbon?"] and hubs.laptop.store.get(room)["name"] == "Trip"
    with pytest.raises(RoomAuthorityError, match="promote replica before writing"):
        hubs.laptop.store.add_message(room, "user", "a copy is not written in")

    # Home says something more and is gone before it was copied.
    hubs.home.store.add_message(room, "user", "Or Porto")
    hubs.wire.down = True
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == "transport_failed"
    hubs.laptop.store.promote(room, confirm=True, expected_epoch=1)
    hubs.laptop.store.add_message(room, "user", "Lisbon it is")
    assert role(hubs.laptop, room) == ("owner", 2)

    # Home comes back. It writes until it hears of the claim, and not after.
    hubs.wire.down = False
    hubs.home.store.add_message(room, "user", "I am back")
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == ""
    assert role(hubs.home, room) == ("replica", 2) and hubs.home.store.replica_state(room)["authority_host"] == "laptop"
    with pytest.raises(RoomAuthorityError):
        hubs.home.store.add_message(room, "user", "too late")
    assert said(hubs.home, room) == said(hubs.laptop, room) == ["Lisbon?", "Lisbon it is"]
    (aside,) = [r for r in hubs.home.store.list() if r["id"] != room]
    assert aside["name"] == "Trip (only here)" and said(hubs.home, aside["id"]) == ["Or Porto", "I am back"]
    assert hubs.home.store.add_message(aside["id"], "user", "it goes on")["seq"] == 3

    # The way back is the same step at home. The laptop hears of it at its next round, before it writes again.
    hubs.laptop.store.add_message(room, "user", "Flights are booked")
    await hubs.laptop.follow.sync(link)
    hubs.home.store.promote(room, confirm=True)
    hubs.home.store.add_message(room, "user", "Hotel too")
    await hubs.laptop.follow.sync(link)
    assert (role(hubs.home, room), role(hubs.laptop, room)) == (("owner", 3), ("replica", 3))
    assert said(hubs.laptop, room) == ["Lisbon?", "Lisbon it is", "Flights are booked", "Hotel too"] == said(hubs.home, room)
    assert [r["id"] for r in hubs.laptop.store.list()] == [room]               # it had said nothing that home did not have


async def test_an_old_claim_an_old_page_and_a_promotion_from_an_old_look_are_refused(hubs):
    room, link = await join(hubs)
    hubs.home.store.add_message(room, "user", "one")
    await hubs.laptop.follow.follow(link, True)
    first = hubs.laptop.store.promote(room, confirm=True)["fencing_proof"]
    await hubs.laptop.follow.sync(link)
    old_page = room_follow.page_of(hubs.laptop.orch, hubs.laptop.store, room, 0)
    hubs.home.store.promote(room, confirm=True, expected_epoch=2)               # home has it again, at epoch 3
    before = hubs.home.store.replica_state(room)

    ask = hubs.laptop.svc.ask
    assert (await ask(link, "room_claimed", {"claim": first}))["reason"] == "not_newer_epoch"
    assert (await ask(link, "room_push", {"page": old_page}))["reason"] == "room_is_owner"
    # A claim that was changed on the way, or made up without the room's log, is no claim.
    for forged in ({**first, "epoch": 9}, {**first, "epoch": 9, "lineage_event": {**first["lineage_event"], "epoch": 9}},
                   {"room_id": room, "epoch": 9, "claimed_by": "laptop"}, "claim", None):
        assert (await ask(link, "room_claimed", {"claim": forged}))["reason"] == "invalid_proof"
    with pytest.raises(RoomAuthorityError) as stale:
        hubs.home.store.promote(room, confirm=True, expected_epoch=2)
    assert stale.value.reason == "stale_epoch"
    assert hubs.home.store.replica_state(room) == before

    # The laptop's own copy refuses a page of an earlier epoch in the same way.
    await hubs.laptop.follow.sync(link)
    with pytest.raises(RoomAuthorityError) as earlier:
        await room_follow.take_page(hubs.laptop.orch, hubs.laptop.store, room, old_page)
    assert earlier.value.reason == "epoch_regression" and role(hubs.laptop, room) == ("replica", 3)


async def test_a_claim_that_arrives_twice_or_whose_answer_is_lost_does_no_more(hubs):
    room, link = await join(hubs)
    hubs.home.store.add_message(room, "user", "one")
    await hubs.laptop.follow.follow(link, True)
    claim = hubs.laptop.store.promote(room, confirm=True)["fencing_proof"]
    hubs.home.store.add_message(room, "user", "only at home")
    assert (await hubs.laptop.svc.ask(link, "room_claimed", {"claim": claim}))["set_aside"]["entries"] == 1
    assert (await hubs.laptop.svc.ask(link, "room_claimed", {"claim": claim}))["reason"] == "not_newer_epoch"
    hubs.laptop.store.add_message(room, "user", "two")
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == ""
    assert said(hubs.home, room) == ["one", "two"] and len(hubs.home.store.list()) == 2


async def test_what_the_invitation_did_not_allow_is_refused(hubs):
    room, link = await join(hubs, ["follow"])
    hubs.home.store.add_message(room, "user", "one")
    await hubs.laptop.follow.follow(link, True)
    assert hubs.laptop.follow.may_stand_in(room) is False
    claim = hubs.laptop.store.promote(room, confirm=True)["fencing_proof"]
    ask = hubs.laptop.svc.ask
    assert (await ask(link, "room_claimed", {"claim": claim}))["reason"] == "permission_denied"
    page = room_follow.page_of(hubs.laptop.orch, hubs.laptop.store, room, 0)
    assert (await ask(link, "room_push", {"page": page}))["reason"] == "permission_denied"
    assert role(hubs.home, room) == ("owner", 1) and (await hubs.laptop.follow.sync(link))["copy"]["problem"] == "permission_denied"

    other = await join(hubs, ["dispatch", "status"], ["room_read"])               # a member with tools reads no room
    assert (await ask(other[1], "room_page", {"after_seq": 0}))["reason"] == "permission_denied"
    with pytest.raises(RoomPeerError, match="permission_denied"):
        await hubs.laptop.follow.follow(other[1], True)
    for wrong in (["stand_in"], ["follow", "everything"]):
        with pytest.raises(RoomPeerError, match="bad_permissions"):
            hubs.home.svc.invite(room, "x", [], target_url=TARGET_URL, permissions=wrong)
    with pytest.raises(RoomPeerError, match="tools_without_dispatch"):
        hubs.home.svc.invite(room, "x", ["room_read"], target_url=TARGET_URL, permissions=["follow"])


async def test_the_card_says_what_the_other_hub_may_do(hubs):
    room = hubs.home.store.create("Trip")["id"]
    out = hubs.home.svc.invite(room, "laptop", [], target_url=TARGET_URL, permissions=BOTH)
    title = hubs.home.queue.get(out["task_id"]).title
    assert "tools: none; may keep a copy of this room, take the room over when this hub is gone" in title


async def test_two_hubs_that_both_took_the_room_say_so_until_one_more_promotion_decides(hubs):
    room, link = await join(hubs)
    hubs.home.store.add_message(room, "user", "one")
    await hubs.laptop.follow.follow(link, True)
    hubs.laptop.store.promote(room, confirm=True)
    hubs.home.store.promote(room, confirm=True)                                  # neither knew of the other
    hubs.laptop.store.add_message(room, "user", "at the laptop")
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == "both_hold_it"
    assert (role(hubs.home, room), role(hubs.laptop, room)) == (("owner", 2), ("owner", 2))
    hubs.home.store.promote(room, confirm=True)
    hubs.home.store.add_message(room, "user", "at home")
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == ""
    assert role(hubs.laptop, room) == ("replica", 3) and said(hubs.laptop, room) == ["one", "at home"]
    (aside,) = [r["id"] for r in hubs.laptop.store.list() if r["id"] != room]
    assert said(hubs.laptop, aside) == ["at the laptop"]


async def test_the_other_way_round_the_hub_that_lost_keeps_its_words_too(hubs):
    room, link = await join(hubs)
    hubs.home.store.add_message(room, "user", "one")
    await hubs.laptop.follow.follow(link, True)
    for hub in (hubs.laptop, hubs.home):
        hub.store.promote(room, confirm=True)
        hub.store.add_message(room, "user", f"at the {hub.orch.name}")
    hubs.laptop.store.promote(room, confirm=True)
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == ""
    assert role(hubs.home, room) == ("replica", 3) and said(hubs.home, room) == ["one", "at the laptop"]
    (aside,) = [r["id"] for r in hubs.home.store.list() if r["id"] != room]
    assert said(hubs.home, aside) == ["at the home"] and hubs.home.store.get(aside)["name"] == "Trip (only here)"


async def test_a_revoked_hub_a_stopped_room_and_an_old_grant(hubs):
    room, link = await join(hubs)
    hubs.home.store.add_message(room, "user", "one")
    await hubs.laptop.follow.follow(link, True)
    hubs.clock.t += 2 * 3600                                                      # the grant lasts an hour, and is renewed
    hubs.home.store.add_message(room, "user", "two")
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == "" and said(hubs.laptop, room) == ["one", "two"]
    hubs.home.kill.engage(f"room:{room}", reason="stop")
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == "kill_switch_engaged"
    hubs.home.kill.disengage(f"room:{room}")
    (member,) = hubs.home.svc.status()["members"]
    assert member["copy"]["last_seq"] == 1
    hubs.home.svc.revoke_member(member["id"])
    hubs.home.store.add_message(room, "user", "three")
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == "membership_revoked"
    assert hubs.laptop.svc.link(link)["status"] == "revoked" and said(hubs.laptop, room) == ["one", "two"]


async def test_a_long_room_is_copied_in_pages_and_an_entry_no_message_can_hold_is_named(hubs, monkeypatch):
    room, link = await join(hubs)
    monkeypatch.setattr(room_follow, "PAGE_BYTES", 60_000)
    monkeypatch.setattr(room_follow.page_of, "__kwdefaults__", {**room_follow.page_of.__kwdefaults__, "most_bytes": 60_000})
    texts = [f"{n} " + "ț" * 9_000 for n in range(12)]
    for text in texts:
        hubs.home.store.add_message(room, "user", text)
    await hubs.laptop.follow.follow(link, True)
    assert said(hubs.laptop, room) == texts and len(hubs.wire.sent) > 4
    # Back again in pages: each fits into a request.
    hubs.laptop.store.promote(room, confirm=True)
    for text in texts:
        hubs.laptop.store.add_message(room, "assistant", text)
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == "" and said(hubs.home, room) == texts * 2
    hubs.laptop.store.add_message(room, "user", "x" * 70_000)
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == "entry_too_large"


async def test_a_room_older_than_its_log_is_copied_from_where_the_log_begins_and_goes_back(hubs):
    """The log of a room keeps its newest entries. A hub that is invited later starts at the first one that is left."""
    room, link = await join(hubs)
    say_much(hubs.home, room)
    left = hubs.home.store.export_log_page(room, limit=1)["entries"][0]["seq"]
    assert left > 1
    assert (await hubs.laptop.follow.follow(link, True))["copy"] | {"at": 0} == {
        "role": "replica", "epoch": 1, "host": "home", "last_seq": 805, "problem": "", "at": 0}
    assert said(hubs.laptop, room) == said(hubs.home, room) and said(hubs.laptop, room)[-1] == "804"
    again = RoomStore(hubs.laptop.store.path, host_id="laptop", signing_secret="")   # after a restart too
    assert again.export_log_page(room, limit=1)["entries"][0]["seq"] == left

    hubs.laptop.store.promote(room, confirm=True)
    hubs.laptop.store.add_message(room, "user", "from here")
    hubs.home.store.add_message(room, "user", "only at home")
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == "" and role(hubs.home, room) == ("replica", 2)
    assert said(hubs.home, room)[-1] == "from here" and len(hubs.home.store.list()) == 2

    # A page from the middle is still a gap, and one that says where the log begins has to be right about it.
    page = hubs.home.store.export_log_page(room)
    for wrong, reason in (({**page, "entries": page["entries"][1:]}, "sequence_gap"), ({**page, "base_seq": 0}, "sequence_gap"),
                          ({**page, "base_digest": "0" * 64}, "log_divergence"), ({**page, "base_seq": "5"}, "invalid_page"),
                          ({**page, "base_seq": -1}, "invalid_page"), ({**page, "base_digest": None}, "invalid_page")):
        with pytest.raises(RoomAuthorityError) as refused:
            RoomStore(None, host_id="tablet", signing_secret="").replicate(room, wrong)
        assert refused.value.reason == reason, reason


def say_much(hub, room) -> None:
    """More than the log of a room keeps, without writing the file 805 times."""
    hub.store._save = lambda: None
    for n in range(805):
        hub.store.add_message(room, "user", str(n))
    del hub.store._save


async def test_a_copy_that_missed_more_than_the_log_keeps_goes_on_where_the_log_begins(hubs):
    room, link = await join(hubs)
    hubs.home.store.add_message(room, "user", "first")
    await hubs.laptop.follow.follow(link, True)
    say_much(hubs.home, room)
    # A page somebody carries by hand is not taken over a gap.
    with pytest.raises(RoomAuthorityError) as gap:
        hubs.laptop.store.replicate(room, hubs.home.store.export_log_page(room))
    assert gap.value.reason == "sequence_gap" and said(hubs.laptop, room) == ["first"]
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == ""
    ends = [hub.store.export_log_page(room, limit=0) for hub in (hubs.home, hubs.laptop)]
    assert [entry["digest"] for entry in ends[0]["entries"]] == [entry["digest"] for entry in ends[1]["entries"]]
    assert said(hubs.laptop, room) == said(hubs.home, room)


async def test_a_hub_that_was_away_for_more_than_the_log_keeps_becomes_a_copy_and_keeps_its_own_words(hubs):
    room, link = await join(hubs)
    hubs.home.store.add_message(room, "user", "first")
    await hubs.laptop.follow.follow(link, True)
    hubs.laptop.store.promote(room, confirm=True)
    hubs.home.store.add_message(room, "user", "only at home")
    say_much(hubs.laptop, room)
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == ""
    assert role(hubs.home, room) == ("replica", 2) and said(hubs.home, room) == said(hubs.laptop, room)
    (aside,) = [r["id"] for r in hubs.home.store.list() if r["id"] != room]
    assert said(hubs.home, aside) == ["only at home"]
    # And back: the claim at home goes on from the same end.
    hubs.home.store.promote(room, confirm=True, expected_epoch=2)
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == "" and role(hubs.laptop, room) == ("replica", 3)


@pytest.mark.parametrize("story", ["held twice", "said more at home", "both promoted, more at home", "both said much"])
async def test_a_hub_whose_log_has_nothing_in_common_with_the_holders_any_more_keeps_it_apart_and_copies_anew(hubs, story):
    """The entry a claim is chained to is no longer in one of the two logs, or never was in the hub that lost the room."""
    room, link = await join(hubs)
    hubs.home.store.add_message(room, "user", "first")
    await hubs.laptop.follow.follow(link, True)
    hubs.laptop.store.promote(room, confirm=True)
    if story == "both promoted, more at home":
        hubs.home.store.promote(room, confirm=True)
    hubs.home.store.add_message(room, "user", "only at home")
    if "said" in story:
        say_much(hubs.home, room)
    if story in ("held twice", "both said much"):
        say_much(hubs.laptop, room)
    if story in ("held twice", "both promoted, more at home"):
        hubs.laptop.store.promote(room, confirm=True)
    if story == "both promoted, more at home":
        for word in ("two", "three"):
            hubs.home.store.add_message(room, "user", word)
    only = said(hubs.home, room)
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == ""
    epoch = hubs.laptop.store.replica_state(room)["authority_epoch"]
    assert role(hubs.home, room) == ("replica", epoch) and said(hubs.home, room) == said(hubs.laptop, room)
    (aside,) = [r["id"] for r in hubs.home.store.list() if r["id"] != room]
    assert said(hubs.home, aside) == [word for word in only if word != "first" or story == "held twice"]
    await hubs.laptop.follow.sync(link)
    assert len(hubs.home.store.list()) == 2                                       # and that is the end of it
    # The same from the other side: the hub that asks is the one that lost the room.
    hubs.home.store.promote(room, confirm=True)
    say_much(hubs.home, room)
    hubs.home.store.promote(room, confirm=True)
    hubs.laptop.store.add_message(room, "user", "only on the laptop")
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == ""
    assert role(hubs.laptop, room) == ("replica", epoch + 2) and said(hubs.laptop, room) == said(hubs.home, room)
    (aside,) = [r["id"] for r in hubs.laptop.store.list() if r["id"] != room]
    assert said(hubs.laptop, aside)[-1] == "only on the laptop"


@pytest.mark.parametrize("asks", ["the holder", "the hub that lost"])
async def test_the_longer_log_of_the_hub_that_lost_is_cut_where_the_two_part_also_when_the_logs_begin_apart(hubs, asks):
    """It has more entries than the holder, so there is nothing new for it, and that is not the same as being up to date."""
    room, link = await join(hubs)
    say_much(hubs.home, room)
    await hubs.laptop.follow.follow(link, True)
    for hub in (hubs.home, hubs.laptop):
        hub.store.promote(room, confirm=True)
    holds, lost = (hubs.laptop, hubs.home) if asks == "the holder" else (hubs.home, hubs.laptop)
    own = [f"own {n}" for n in range(9)]
    for word in own:
        lost.store.add_message(room, "user", word)
    holds.store.promote(room, confirm=True)
    begins = [hub.store.export_log_page(room, limit=1)["entries"][0]["seq"] for hub in (lost, holds)]
    assert begins[0] > begins[1]
    assert (await hubs.laptop.follow.sync(link))["copy"]["problem"] == ""
    assert role(lost, room) == ("replica", 3) and said(lost, room)[-1] == said(holds, room)[-1] == "804"
    ends = [hub.store.replica_state(room)["last_digest"] for hub in (lost, holds)]
    assert ends[0] == ends[1]
    (aside,) = [r["id"] for r in lost.store.list() if r["id"] != room]
    assert said(lost, aside) == own


async def test_a_page_that_goes_back_before_a_takeover_may_come_twice_and_may_come_without_its_wrapper(desk):
    """The console exports a room from its first entry on, so the second page repeats what was said under the old claim."""
    desk.store.add_message(desk.room, "user", "one")
    desk.store.promote(desk.room, confirm=True)
    page = desk.store.export_log_page(desk.room)
    desk.store.add_message(desk.room, "user", "two")
    more = desk.store.export_log_page(desk.room)
    say_much(desk, desk.room)
    late = desk.store.export_log_page(desk.room)
    assert late["base_seq"] > 0
    desk.store.delete(desk.room)
    got = [(await send(desk, {"page": one})).json() for one in (page, page, more)]
    assert [(g.get("applied"), g.get("skipped_duplicates")) for g in got] == [(2, 0), (0, 2), (1, 2)]
    (first, claim) = page["entries"]
    old = signed(desk.room, first, seq=4, epoch=1, prev_digest=more["last_digest"])      # new words under the old claim
    assert (await send(desk, {"page": {**more, "entries": [old]}})).json()["error"] == "epoch_regression"
    desk.store.delete(desk.room)
    assert (await send(desk, late)).json().get("applied") == 100


async def test_a_new_name_and_a_stricter_floor_reach_the_copy(hubs):
    room, link = await join(hubs)
    hubs.home.store.add_message(room, "user", "one")
    await hubs.laptop.follow.follow(link, True)
    hubs.home.store.rename(room, name="Trip to Lisbon", description="In May")
    hubs.floors["home"][room] = "ask"
    await hubs.laptop.follow.sync(link)
    there = hubs.laptop.store.get(room)
    assert (there["name"], there["description"], hubs.floors["laptop"]) == ("Trip to Lisbon", "In May", {room: "ask"})
    with pytest.raises(RoomAuthorityError):
        hubs.laptop.store.rename(room, name="Mine")
    # Looking at a room nobody changed writes nothing.
    stamp = hubs.laptop.store.path.stat().st_mtime_ns
    await hubs.laptop.follow.sync(link)
    assert hubs.laptop.store.path.stat().st_mtime_ns == stamp


async def test_the_audit_log_says_who_holds_the_room_and_no_store_shows_the_proof(hubs):
    room, link = await join(hubs)
    hubs.home.store.add_message(room, "user", "one")
    await hubs.laptop.follow.follow(link, True)
    hubs.laptop.store.promote(room, confirm=True)
    await hubs.laptop.follow.sync(link)
    (row,) = [r for r in hubs.home.audit.rows if r["action"] == "roomfollow.yielded"]
    assert "is held by laptop since epoch 2" in row["why"] and row["metadata"]["by"].startswith("roommember:")
    assert "claim" not in hubs.laptop.store.get(room) and hubs.laptop.store.claim(room)["epoch"] == 2
    assert hubs.home.store.claim(room) is None
    again = RoomStore(hubs.laptop.store.path, host_id="laptop", signing_secret="")   # after a restart too
    assert copy.deepcopy(again.claim(room)) == hubs.laptop.store.claim(room)


# ── what the owner does with a room, over HTTP ──────────────────────────────────────────


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """The room routes over a real store, with an agent that answers when the test lets it."""
    store = RoomStore(tmp_path / "rooms.json", host_id="home", signing_secret="")
    orch = SimpleNamespace(rooms=store, agents={"jarvis": object()}, room_follow=None, asked=[], gate=asyncio.Event())

    async def handle_input(prompt, *, channel, agent_override=None):
        orch.asked.append(prompt)
        await orch.gate.wait()
        return f"answer {len(orch.asked)}"

    orch.handle_input = handle_input
    orch.gate.set()
    monkeypatch.setattr(rooms_router, "get_orch", lambda: orch)
    monkeypatch.setattr("agents.core.routers._component.get_orch", lambda: orch)
    monkeypatch.setattr("agents.core.agent_overrides.refusal_here", lambda *_a: "")
    app = FastAPI()
    app.include_router(rooms_router.router)
    app.dependency_overrides = {rooms_router.user_guard: lambda: None, rooms_router.admin_guard: lambda: None}
    return SimpleNamespace(orch=orch, store=store, room=store.create("Trip")["id"],
                           web=httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub"))


async def test_the_owner_stops_an_answer_asks_again_and_renames(desk):
    path = f"/api/rooms/{desk.room}"
    assert (await desk.web.post(f"{path}/retry")).json() == {"error": "nothing_to_retry"}
    assert (await desk.web.post(f"{path}/stop")).json()["stopped"] == 0
    desk.orch.gate.clear()
    asking = asyncio.create_task(desk.web.post(f"{path}/message", json={"message": "When?"}))
    while not desk.orch.asked:
        await asyncio.sleep(0.01)
    assert (await desk.web.post(f"{path}/stop")).json()["stopped"] == 1
    assert (await asking).json()["reply"] == "[stopped before an answer]"
    desk.orch.gate.set()
    assert (await desk.web.post(f"{path}/retry")).json()["reply"] == "answer 2"
    assert desk.orch.asked == ["When?", "When?"]
    assert [row["text"] for row in desk.store.history(desk.room)] == ["When?", "[stopped before an answer]", "answer 2"]
    assert (await desk.web.patch(path, json={"name": " "})).status_code == 422
    assert (await desk.web.patch(path, json={"name": "Trip to Lisbon"})).json()["room"]["name"] == "Trip to Lisbon"
    assert (await desk.web.patch("/api/rooms/none", json={"name": "x"})).status_code == 404


async def test_a_copy_is_taken_over_only_when_it_may_be_and_is_not_behind_or_at_a_second_word(desk):
    path = f"/api/rooms/{desk.room}"
    desk.store.add_message(desk.room, "user", "one")
    other = RoomStore(None, host_id="laptop", signing_secret="")
    other.replicate(desk.room, desk.store.export_log_page(desk.room))
    desk.store.demote(desk.room, proof=other.promote(desk.room, confirm=True)["fencing_proof"])
    behind = await desk.web.post(f"{path}/promote", json={"confirm": True})
    assert (behind.status_code, behind.json()["error"]) == (409, "copy_behind")
    for step in ("message", "retry"):
        held = await desk.web.post(f"{path}/{step}", json={"message": "x"})
        assert (held.status_code, held.json()["error"]) == (409, "room_fenced")
    assert desk.orch.asked == [] and (await desk.web.patch(path, json={"name": "x"})).status_code == 409

    told = []
    peers = SimpleNamespace(links=lambda: [], offer=lambda *_a: None, stand_in_of=lambda _room: None)
    desk.orch.room_follow = RoomFollow(lambda: desk.orch, peers)
    desk.orch.room_follow.may_stand_in, desk.orch.room_follow.soon = (lambda _room: False), (lambda: told.append(1))
    desk.store.replicate(desk.room, other.export_log_page(desk.room, after_seq=1))
    assert desk.store.rejoin(desk.room) is True
    copy_only = await desk.web.post(f"{path}/promote", json={"confirm": True})
    assert (copy_only.status_code, copy_only.json()["error"]) == (409, "copy_only") and told == []
    assert (await desk.web.post(f"{path}/promote", json={"confirm": True, "expected_epoch": 1, "force": True})).json()["error"] == "stale_epoch"
    taken = await desk.web.post(f"{path}/promote", json={"confirm": True, "expected_epoch": 2, "force": True, "holder_off": True})
    assert taken.json()["authority_epoch"] == 3 and told == [1]


# ── a page that proves no newer claim ───────────────────────────────────────────────────


@pytest.fixture
def floor_set(monkeypatch):
    """The approval floors a page got as far as storing."""
    kept = []
    monkeypatch.setattr(approval_mode, "set_room_mode", lambda _orch, _room, mode, **_kw: kept.append(mode))
    return kept


def both_promoted(desk) -> tuple[RoomStore, dict, dict]:
    """The desk holds its room at epoch 2 and so does a hub that copied it before: ``(that hub, its whole
    page now, the page the desk itself gave out at epoch 1)``."""
    desk.store.add_message(desk.room, "user", "one")
    old = desk.store.export_log_page(desk.room)
    other = RoomStore(None, host_id="laptop", signing_secret="")
    other.replicate(desk.room, old)
    for store in (desk.store, other):
        store.promote(desk.room, confirm=True)
    return other, other.export_log_page(desk.room), old


async def send(desk, body):
    """As the console and the terminal do it. ``json`` of the client refuses numbers a hostile page may hold."""
    return await desk.web.post(f"/api/rooms/{desk.room}/replicate", content=json.dumps(body),
                               headers={"content-type": "application/json"})


def signed(room: str, entry: dict, **changed) -> dict:
    """The entry with something changed, and a digest that fits."""
    new = {**entry, **changed}
    return {**new, "digest": _compute_event_digest(room, new)}


async def test_a_page_with_no_newer_epoch_leaves_the_room_with_the_hub_that_holds_it(desk, floor_set):
    other, theirs, old = both_promoted(desk)
    before, on_disk = desk.store.replica_state(desk.room), desk.store.path.read_bytes()
    meta = {**theirs["room_meta"], "name": "Theirs", "approval_mode": "ask"}
    none_new = {**other.export_log_page(desk.room, after_seq=theirs["last_seq"]), "room_meta": meta}
    assert none_new["entries"] == [] and none_new["authority_epoch"] == 2
    unstamped = {key: value for key, value in none_new.items() if key != "authority_epoch"}
    cases = [
        ({}, 400, "invalid_page"), ({"page": {}}, 400, "invalid_page"), ({"page": unstamped}, 400, "invalid_page"),
        ({"page": {**unstamped, "entries": theirs["entries"]}}, 400, "invalid_page"),
        ({"page": none_new}, 409, "room_is_owner"), (none_new, 409, "room_is_owner"),
        ({"page": theirs}, 409, "room_is_owner"),
        ({"page": {**none_new, "entries": None}}, 409, "room_is_owner"),
        ({"page": {**old, "room_meta": meta}}, 409, "epoch_regression"),
        ({"page": {**old, "room_meta": meta, "entries": []}}, 409, "epoch_regression"),
        *(({"page": {**none_new, "authority_epoch": wrong}}, 400, "invalid_page")
          for wrong in (0, -1, None, "", "abc", "9", 9.0, 1e999, True, [9], {"epoch": 9})),
    ]
    for body, status, reason in cases:
        answer = await send(desk, body)
        assert (answer.status_code, answer.json()["error"]) == (status, reason), body
        assert desk.store.replica_state(desk.room) == before and desk.store.path.read_bytes() == on_disk, body
    assert floor_set == []
    after_restart = RoomStore(desk.store.path, host_id="home", signing_secret="")
    assert after_restart.add_message(desk.room, "user", "still mine")["epoch"] == 2

    desk.store.promote(desk.room, confirm=True)                                # now the same page is of an old epoch
    assert (await send(desk, {"page": none_new})).json()["error"] == "epoch_regression"


async def test_a_page_that_is_not_one_is_refused_whole_and_makes_no_copy(desk, floor_set):
    desk.store.add_message(desk.room, "user", "one")
    good = desk.store.export_log_page(desk.room)
    good["room_meta"]["approval_mode"] = "ask"
    desk.store.delete(desk.room)
    (entry,) = good["entries"]

    wrong = [
        {**good, "authority_epoch": 0}, {**good, "authority_host": ""}, {**good, "authority_host": None},
        {**good, "authority_host": ["laptop"]}, {**good, "entries": {}}, {**good, "entries": ["one"]},
        {**good, "entries": [{**entry, "seq": 1e999}]}, {**good, "entries": [{**entry, "epoch": None}]},
        {**good, "entries": [{**entry, "ts": "abc"}]}, {**good, "entries": [{**entry, "ts": [1]}]},
        {**good, "entries": [{**entry, "ts": 10**400}]},
        {**good, "entries": [{**entry, "text": "\ud800"}]},
        {**good, "entries": [signed(desk.room, entry, epoch=7)]},                                   # newer than the claim it is under
        *({**good, "room_meta": {**good["room_meta"], **meta}} for meta in (
            {"created_at": "abc"}, {"created_at": 10**400}, {"created_at": float("nan")}, {"agents": 5}, {"agents": "jarvis"}, {"agents": [5]},
            {"name": {"a": 1}}, {"name": "\ud800"}, {"description": 5}, {"default_agent": 5})),
    ]
    for page in wrong:
        answer = await send(desk, {"page": page})
        assert (answer.status_code, answer.json()["error"]) == (400, "invalid_page"), page
        assert desk.store.get(desk.room) is None, page
    assert floor_set == []
    assert (await send(desk, {"page": good})).json()["applied"] == 1 and floor_set == ["ask"]


async def test_a_copy_keeps_its_holder_and_its_name_until_a_newer_claim(hubs):
    room, link = await join(hubs)
    hubs.home.store.add_message(room, "user", "one")
    await hubs.laptop.follow.follow(link, True)
    hubs.laptop.store.promote(room, confirm=True)
    await hubs.laptop.follow.sync(link)
    before, name = hubs.home.store.replica_state(room), hubs.home.store.get(room)["name"]
    assert (before["authority_role"], before["authority_epoch"], before["authority_host"]) == ("replica", 2, "laptop")
    page = room_follow.page_of(hubs.laptop.orch, hubs.laptop.store, room, before["last_seq"])
    page["room_meta"] |= {"name": "HIJACK", "approval_mode": "ask"}
    unstamped = {key: value for key, value in page.items() if key != "authority_epoch"}
    for wrong, reason in [
            ({"room_meta": {"name": "HIJACK"}, "authority_host": "old"}, "invalid_page"), (unstamped, "invalid_page"),
            ({**page, "authority_epoch": 0}, "invalid_page"), ({**page, "authority_epoch": "abc"}, "invalid_page"),
            ({**page, "authority_epoch": 1}, "epoch_regression"), ({**page, "authority_host": ""}, "invalid_page"),
            ({**page, "authority_host": "old"}, "both_hold_it")]:
        assert (await hubs.laptop.svc.ask(link, "room_push", {"page": wrong}))["reason"] == reason, wrong
        assert hubs.home.store.replica_state(room) == before and hubs.home.store.get(room)["name"] == name, wrong
        assert hubs.floors["home"] == {}, wrong
    # The holder itself may rename the room and make its floor stricter, at the same epoch and with nothing new said.
    assert (await hubs.laptop.svc.ask(link, "room_push", {"page": page}))["ok"] is True
    assert hubs.home.store.get(room)["name"] == "HIJACK" and hubs.floors["home"] == {room: "ask"}


async def test_a_room_taken_over_while_a_page_is_on_its_way_in_stays_with_this_hub(desk, monkeypatch):
    """The owner promotes the copy after the page was looked at and before it is taken."""
    desk.store.add_message(desk.room, "user", "one")
    page = desk.store.export_log_page(desk.room) | {"authority_host": "laptop"}
    desk.store.delete(desk.room)
    assert (await send(desk, {"page": page})).status_code == 200
    monkeypatch.setattr(approval_mode, "set_room_mode", lambda *_a, **_kw: desk.store.promote(desk.room, confirm=True))
    late = await send(desk, {"page": {**page, "entries": [], "room_meta": {**page["room_meta"], "approval_mode": "ask"}}})
    assert (late.status_code, late.json()["error"]) == (409, "epoch_regression")
    assert desk.store.replica_state(desk.room)["authority_role"] == "owner"


async def test_a_page_the_log_refuses_leaves_the_approval_floor_as_it_was(desk, floor_set):
    desk.store.add_message(desk.room, "user", "one")
    first = desk.store.export_log_page(desk.room)
    desk.store.delete(desk.room)
    assert (await send(desk, {"page": first})).status_code == 200
    stricter = {**first["room_meta"], "approval_mode": "ask"}
    (entry,) = first["entries"]
    for entries, reason in (([{**entry, "text": "forged"}], "log_divergence"), ([signed(desk.room, entry, seq=9)], "sequence_gap")):
        refused = await send(desk, {"page": {**first, "room_meta": stricter, "entries": entries}})
        assert (refused.status_code, refused.json()["error"]) == (409, reason) and floor_set == []
    assert (await send(desk, {"page": {**first, "room_meta": stricter}})).status_code == 200 and floor_set == ["ask"]


async def test_a_claim_with_numbers_that_are_none_is_refused_and_not_an_error_of_the_hub(tmp_path, desk):
    keyed = RoomStore(tmp_path / "keyed.json", host_id="home", signing_secret="k")
    desk.orch.rooms = keyed
    keyed.create("Trip", room_id=desk.room)
    other = RoomStore(None, host_id="laptop", signing_secret="k")
    other.replicate(desk.room, keyed.export_log_page(desk.room))
    proof = other.promote(desk.room, confirm=True)["fencing_proof"]
    event = proof["lineage_event"]
    for wrong in ({"prev_epoch": "abc"}, {"prev_epoch": None}, {"ts": "abc"}, {"ts": [1]}, {"epoch": 1e999},
                  {"lineage_event": {**event, "seq": 1e999}}, {"lineage_event": {**event, "text": "\ud800"}}):
        answer = await desk.web.post(f"/api/rooms/{desk.room}/demote", content=json.dumps({"proof": {**proof, **wrong}}),
                                     headers={"content-type": "application/json"})
        assert (answer.status_code, answer.json()["error"]) == (400, "invalid_proof"), wrong
        assert keyed.replica_state(desk.room)["authority_role"] == "owner"
    assert (await desk.web.post(f"/api/rooms/{desk.room}/demote", json={"proof": proof})).json()["authority_epoch"] == 2
