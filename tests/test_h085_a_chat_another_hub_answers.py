"""H085: a message in a chat of one hub is answered by another hub, once, as a guest of the hub that answers.

Two hubs of ``test_h245_one_room_two_hubs``: the laptop has the chat, home answers. ``test_h245_two_real_hubs.py`` does
it with a Telegram bot and two running installations.
"""
from __future__ import annotations

import asyncio
import hashlib
from types import SimpleNamespace

import pytest

from agents.core import room_relay
from agents.core.action_origin import current_action_origin
from agents.core.orchestrator import current_principal
from agents.core.room_peers import RoomPeerError
from agents.core.room_relay import RoomRelay
from tests.test_h245_one_room_two_hubs import hubs, join, said  # noqa: F401

ANA = {"channel": "telegram", "chat": "1000"}


@pytest.fixture
async def door(hubs, tmp_path, monkeypatch):  # noqa: F811
    """The laptop's chat with Ana is given to a room at home; ``ask`` is Ana writing."""
    monkeypatch.setattr(room_relay, "RETRY_SECONDS", 0.0)
    monkeypatch.setattr("agents.core.agent_overrides.refusal_here", lambda *_a: "")
    home, asked = hubs.home, []
    home.gate = asyncio.Event()
    home.gate.set()

    async def handle_input(prompt, *, channel, agent_override=None, session_id=None):
        asked.append(SimpleNamespace(text=prompt, session=session_id, principal=current_principal(), origin=current_action_origin()))
        await home.gate.wait()
        if "break" in prompt:
            raise RuntimeError("secret path /home/ana")
        return f"answer {len(asked)}"

    home.orch.handle_input, home.orch.agents = handle_input, {"jarvis": object()}
    for name in ("home", "laptop"):
        hub = getattr(hubs, name)
        hub.relay = RoomRelay(lambda hub=hub: hub.orch, hub.svc, path=tmp_path / f"{name}_relay.json", clock=hubs.clock)
    room, link = await join(hubs, ["message"])
    hubs.laptop.relay.give(link, [ANA])

    async def ask(text, number="1", chat="telegram:1000"):
        return await hubs.laptop.relay.answer(hubs.laptop.relay.link_for("telegram", 1000), text, message_id=number, chat=chat)

    return SimpleNamespace(hubs=hubs, home=home, laptop=hubs.laptop, room=room, link=link, asked=asked, ask=ask, tmp=tmp_path)


async def test_a_message_goes_there_and_its_answer_comes_back_once(door):
    assert await door.ask("When do we fly?") == "answer 1"
    assert said(door.home, door.room) == ["When do we fly?", "answer 1"]
    assert [row["agent"] for row in door.home.store.history(door.room)] == ["laptop", "jarvis"]
    # The platform delivers the message again, or the first answer got lost: the same one comes, and nobody is asked twice.
    assert await door.ask("When do we fly?") == "answer 1" and len(door.asked) == 1
    assert await door.ask("And back?", "2") == "answer 2"
    # Each chat goes on with a conversation of its own, and neither is the owner's.
    await door.ask("Hello", "3", chat="telegram:7")
    assert door.asked[0].session == door.asked[1].session != door.asked[2].session and door.asked[0].session.startswith("peer-")


async def test_whoever_writes_is_a_guest_from_outside_at_the_hub_that_answers(door):
    await door.ask("Who am I?")
    (turn,) = door.asked
    assert (turn.principal.admin, turn.principal.channel, turn.origin) == (False, "room_peer", "inbound")
    assert turn.principal.sender.startswith(f"roommember:{door.room}:laptop@")


async def test_an_answer_takes_its_time_and_can_be_stopped_from_the_chat(door):
    door.home.gate.clear()
    waiting = asyncio.create_task(door.ask("Think"))
    while not door.asked:
        await asyncio.sleep(0.01)
    door.hubs.wire.down = True                                       # the line breaks while home still thinks
    await asyncio.sleep(0.05)
    door.hubs.wire.down = False
    door.home.gate.set()
    assert await waiting == "answer 1" and len(door.asked) == 1

    door.home.gate.clear()
    waiting = asyncio.create_task(door.ask("Think again", "2"))
    while len(door.asked) < 2:
        await asyncio.sleep(0.01)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    while door.home.relay._answering:
        await asyncio.sleep(0.01)
    assert said(door.home, door.room)[-1] == "[stopped before an answer]"


async def test_a_hub_that_cannot_be_reached_is_said_and_nobody_else_answers(door):
    door.hubs.wire.down = True
    assert await door.ask("Hello?") == room_relay.NOT_DELIVERED and door.asked == []
    door.hubs.wire.down = False
    assert await door.ask("Hello?") == "answer 1"                    # it was not taken before, so it is asked now


async def test_a_hub_that_ends_while_it_answers_does_not_answer_the_same_message_again(door):
    door.home.gate.clear()
    waiting = asyncio.create_task(door.ask("Think"))
    while not door.asked:
        await asyncio.sleep(0.01)
    # Home is started again: what it was answering is over, and it says so when it is asked for that message.
    RoomRelay(lambda: door.home.orch, door.home.svc, path=door.tmp / "home_relay.json", clock=door.hubs.clock)
    assert await waiting == room_relay.LOST
    number = hashlib.sha256(b"1").hexdigest()[:40]
    again = await door.laptop.svc.ask(door.link, "message", {"id": number, "text": "Think", "chat": "x" * 12})
    assert again["message"] == {"state": "failed", "reason": "hub_ended", "seq": 1} and len(door.asked) == 1


async def test_what_cannot_be_answered_is_said_without_the_hubs_own_words(door):
    assert await door.ask("break it") == room_relay.FAILED
    assert "secret path" not in str(door.home.svc.status()) + str(door.home.audit.rows)
    assert (await door.ask("x" * 16_001, "2")).startswith("That message is longer than 16000")
    door.home.kill.engage(f"room:{door.room}", reason="stop")
    assert await door.ask("Hello", "3") == room_relay.REFUSED["kill_switch_engaged"]
    door.home.kill.disengage(f"room:{door.room}")
    door.hubs.laptop.store.replicate(door.room, door.home.store.export_log_page(door.room, limit=0))
    door.home.store.demote(door.room, proof=door.hubs.laptop.store.promote(door.room, confirm=True)["fencing_proof"])
    assert await door.ask("Hello", "4") == room_relay.REFUSED["room_fenced"]
    (member,) = door.home.svc.status()["members"]
    door.home.svc.revoke_member(member["id"])
    assert await door.ask("Hello", "5") == room_relay.BROKEN and await door.ask("Hello", "6") == room_relay.BROKEN
    assert len(door.asked) == 1


async def test_a_membership_taken_back_while_the_answer_is_written_keeps_the_answer_at_home(door):
    door.home.gate.clear()
    waiting = asyncio.create_task(door.ask("Think"))
    while not door.asked:
        await asyncio.sleep(0.01)
    door.home.svc.revoke_member(door.home.svc.status()["members"][0]["id"])
    door.home.gate.set()
    assert await waiting == room_relay.BROKEN
    while door.home.relay._answering:
        await asyncio.sleep(0.01)
    (rows,) = door.home.relay._taken.data.values()
    assert [row["state"] for row in rows.values()] == ["failed"] and "answer 1" not in str(rows)


async def test_a_chat_belongs_to_one_hub_and_only_where_the_invitation_allows_it(door):
    other = (await join(door.hubs, ["follow"]))[1]
    with pytest.raises(RoomPeerError, match="permission_denied"):
        door.laptop.relay.give(other, [{"channel": "telegram", "chat": "7"}])
    third = (await join(door.hubs, ["message"]))[1]
    with pytest.raises(RoomPeerError, match="chat_already_given"):
        door.laptop.relay.give(third, [ANA])
    for wrong in ({"channel": "Tele gram", "chat": "1"}, {"channel": "telegram", "chat": "a b"}, {"channel": "", "chat": ""}):
        with pytest.raises(RoomPeerError, match="bad_chat"):
            door.laptop.relay.give(door.link, [wrong])
    assert door.laptop.relay.link_for("telegram", "1000")["id"] == door.link and door.laptop.relay.link_for("telegram", 7) is None
    door.laptop.relay.give(door.link, [])
    assert door.laptop.relay.link_for("telegram", 1000) is None
    door.laptop.relay.give(third, [ANA])
    assert door.laptop.relay.link_for("telegram", 1000)["id"] == third
    # A member that may only follow a room cannot write in it.
    refused = await door.laptop.svc.ask(other, "message", {"id": "a" * 12, "text": "hi", "chat": "b" * 12})
    assert refused["reason"] == "permission_denied"


async def test_the_hub_that_answers_counts_each_message_and_its_owner_may_refuse_them(door):
    for number in range(60):
        assert (await door.ask("Hello", f"n{number}")).startswith("answer")
    assert await door.ask("Hello", "one more") == room_relay.REFUSED["call_budget_exhausted"]
    door.hubs.clock.t += 3_700
    door.home.kill.engage("global", reason="stop")
    assert await door.ask("Hello", "later") == room_relay.REFUSED["kill_switch_engaged"]


async def test_a_message_that_is_none_is_refused(door):
    good = {"id": "a" * 12, "text": "hi", "chat": "b" * 12}
    for wrong in ({"id": "short"}, {"id": 7}, {"chat": "../x" * 4}, {"text": " "}, {"text": 5}, {"text": "x" * 16_001}):
        answer = await door.laptop.svc.ask(door.link, "message", good | wrong)
        assert answer["reason"] in ("bad_message", "bad_text"), wrong
    assert (await door.laptop.svc.ask(door.link, "message_state", {"id": "a" * 12}))["reason"] == "unknown_message"
    assert door.asked == [] and said(door.home, door.room) == []
