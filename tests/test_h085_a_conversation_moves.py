"""H085: a conversation goes on at another hub and comes back, and at any time only one hub takes a message in it.

Two hubs of ``test_h245_one_room_two_hubs``, each with a real conversation store. ``test_h245_two_real_hubs.py`` does it
with two running installations.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agents.core import session_moves
from agents.core.checkpoint import CheckpointManager
from agents.core.foreign_history import status as history_status
from agents.core.memory import conversation, persistence
from agents.core.memory.manager import MemoryManager
from agents.core.orchestrator import Orchestrator
from agents.core.room_peers import RoomPeerError
from agents.core.session_moves import SessionMoves
from tests.test_h245_one_room_two_hubs import hubs, join  # noqa: F401


@pytest.fixture
async def pair(hubs, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    stores = []
    for name in ("home", "laptop"):
        hub = getattr(hubs, name)
        checkpoints = CheckpointManager(str(tmp_path / f"{name}_cp.db"))
        checkpoints.initialize()
        stores.append(checkpoints)
        memory = MemoryManager()
        memory.set_checkpoint_manager(checkpoints)
        orch = Orchestrator.__new__(Orchestrator)
        orch.checkpoints, orch.memory, orch.rooms, orch.name = checkpoints, memory, hub.store, name
        orch._session_id_default, orch._turn_lease_max_wait = "the-default", .01
        hub.orch = orch
        hub.moves = SessionMoves(lambda hub=hub: hub.orch, hub.svc, path=tmp_path / f"{name}_moves.json", clock=hubs.clock)
        orch.session_moves = hub.moves
    room, link = await join(hubs, ["sessions"])
    yield SimpleNamespace(hubs=hubs, home=hubs.home, laptop=hubs.laptop, link=link, room=room, tmp=tmp_path)
    for checkpoints in stores:
        checkpoints.close()


def meta(hub, sid) -> dict | None:
    row = hub.orch.checkpoints._conn.execute("SELECT metadata FROM sessions WHERE id=?", (sid,)).fetchone()
    return None if row is None else json.loads(row[0] or "{}")


async def talk(hub, sid, *texts):
    if meta(hub, sid) is None:
        hub.orch.checkpoints.create_session_record(sid)
        await hub.orch.memory.new_session(sid)
    for text in texts:
        await hub.orch.memory.add_turn(sid, "user", text)
        await hub.orch.memory.add_turn(sid, "assistant", f"I heard: {text}", agent_id="jarvis")


async def asked(hub, sid) -> list[str]:
    from agents.core.session_transcript import read_transcript

    return [row["content"] for row in json.loads(await read_transcript(hub.orch, sid))["turns"] if row["role"] == "user"]


async def turn(hub, sid, text="May I?") -> str:
    """What a chat turn in the conversation answers, up to the model."""
    async def model():
        return "the model answered"

    out = SimpleNamespace(finish=lambda said: asyncio.sleep(0, said))
    try:
        return await Orchestrator._run_turn(hub.orch, text, "web", sid, (), out, model, None)
    except AttributeError as exc:                 # past the check: this stand-in has no settings to run a turn with
        return f"it runs ({type(exc).__name__})"


async def test_it_goes_there_goes_on_there_and_comes_back_with_what_was_said(pair):
    await talk(pair.laptop, "trip", "Lisbon?", "In May")
    given = await pair.laptop.moves.hand_over("trip", pair.link)
    assert (given["state"], given["epoch"], given["peer"]) == ("away", 1, "Trip")
    (taken,) = pair.home.moves.status()
    assert (taken["state"], taken["direction"], taken["peer"]) == ("here", "taken", "laptop")
    there = taken["session_id"]
    assert await asked(pair.home, there) == ["Lisbon?", "In May"]
    # It came from outside, and the hub keeps saying so.
    assert history_status(pair.home.orch.checkpoints, there).tainted is True

    assert "is at Trip now" in await turn(pair.laptop, "trip") and "it runs" in await turn(pair.home, there)
    with pytest.raises(RoomPeerError, match="already_away"):
        await pair.laptop.moves.hand_over("trip", pair.link)
    await talk(pair.home, there, "Booked the flight")

    back = await pair.laptop.moves.take_back("trip")
    assert (back["state"], back["epoch"]) == ("back", 2)
    here = back["came_back_as"]
    assert here != "trip" and await asked(pair.laptop, here) == ["Lisbon?", "In May", "Booked the flight"]
    assert "it runs" in await turn(pair.laptop, here) and "it runs" in await turn(pair.laptop, "trip")
    assert meta(pair.laptop, "trip")["archived_at"]
    assert "went back to the hub it came from" in await turn(pair.home, there)
    with pytest.raises(RoomPeerError, match="not_away"):
        await pair.laptop.moves.take_back("trip")


async def test_an_older_epoch_is_refused_and_the_same_step_twice_is_one(pair):
    await talk(pair.laptop, "trip", "Lisbon?")
    await pair.laptop.moves.hand_over("trip", pair.link)
    row = pair.laptop.moves._moves.data["away"]["trip"]
    ask, which = pair.laptop.svc.ask, {"move": row["move"]}
    (kept,) = pair.home.moves._moves.data["kept"].values()
    assert (await ask(pair.link, "session_back", {**which, "epoch": 1}))["reason"] == "stale_epoch" and kept["state"] == "here"
    given = {**which, "part": 0, "parts": 1, "sha256": "0" * 64, "text": "{}"}
    assert (await ask(pair.link, "session_give", {**given, "epoch": 2}))["reason"] == "stale_epoch"
    assert (await ask(pair.link, "session_give", {**given, "epoch": 1}))["session"] == kept["session"]    # the answer was lost
    first = await ask(pair.link, "session_back", {**which, "epoch": 2})
    assert first["ok"] and await ask(pair.link, "session_back", {**which, "epoch": 2}) == first
    assert (await ask(pair.link, "session_give", {**given, "epoch": 1}))["reason"] == "stale_epoch"
    assert (await ask(pair.link, "session_back", {**which, "epoch": 1}))["reason"] == "stale_epoch"
    for wrong in ({"move": "x", "epoch": 1}, {**which, "epoch": 0}, {**which, "epoch": True}, {**which, "epoch": "2"}):
        assert (await ask(pair.link, "session_back", wrong))["reason"] == "bad_move"
    assert (await ask(pair.link, "session_part", {**which, "epoch": 2, "part": 9}))["reason"] == "unknown_part"


async def test_an_answer_that_gets_lost_leaves_it_closed_and_the_same_step_finishes_it(pair):
    await talk(pair.laptop, "trip", "Lisbon?")
    real = pair.hubs.wire.post
    lost = []

    async def loses(url, headers, body):
        answer = await real(url, headers, body)
        if b"session_give" in body and not lost:
            lost.append(1)
            raise ConnectionError("the answer never came")
        return answer

    pair.hubs.wire.post = loses
    with pytest.raises(RoomPeerError, match="transport_failed"):
        await pair.laptop.moves.hand_over("trip", pair.link)
    assert "on its way to" in await turn(pair.laptop, "trip")                    # it may be there: nobody writes in it here
    again = SessionMoves(lambda: pair.laptop.orch, pair.laptop.svc, path=pair.tmp / "laptop_moves.json", clock=pair.hubs.clock)
    assert "on its way to" in again.refusal("trip")                              # nor after a restart
    assert (await pair.laptop.moves.hand_over("trip", pair.link))["state"] == "away"
    assert len(pair.home.moves.status()) == 1

    # A hub that says no leaves it open here.
    await talk(pair.laptop, "other", "Porto?")
    pair.home.kill.engage(f"room:{pair.room}", reason="stop")
    with pytest.raises(RoomPeerError, match="kill_switch_engaged"):
        await pair.laptop.moves.hand_over("other", pair.link)
    assert "it runs" in await turn(pair.laptop, "other")


async def test_a_hub_that_is_gone_does_not_keep_it_and_is_told_when_it_is_back(pair):
    await talk(pair.laptop, "trip", "Lisbon?")
    await pair.laptop.moves.hand_over("trip", pair.link)
    there = pair.home.moves.status()[0]["session_id"]
    await talk(pair.home, there, "Only home knows this")
    pair.hubs.wire.down = True
    with pytest.raises(RoomPeerError, match="transport_failed"):
        await pair.laptop.moves.take_back("trip")
    assert "is at Trip now" in await turn(pair.laptop, "trip")
    alone = await pair.laptop.moves.take_back("trip", alone=True)
    assert (alone["state"], alone["owed"], alone["epoch"]) == ("back", True, 2) and "it runs" in await turn(pair.laptop, "trip")
    await talk(pair.laptop, "trip", "I went on alone")
    with pytest.raises(RoomPeerError, match="still_owed"):
        await pair.laptop.moves.hand_over("trip", pair.link)
    await pair.laptop.moves.settle()                                             # still not there: nothing changes
    assert pair.laptop.moves.status()[0]["owed"] is True

    pair.hubs.wire.down = False
    await pair.laptop.moves.settle()
    (row,) = pair.laptop.moves.status()
    assert (row["owed"], row["state"]) == (False, "back")
    assert await asked(pair.laptop, "trip") == ["Lisbon?", "I went on alone"]
    assert await asked(pair.laptop, row["came_back_as"]) == ["Lisbon?", "Only home knows this"]
    assert not meta(pair.laptop, "trip").get("archived_at")
    assert "went back" in await turn(pair.home, there)


async def test_a_conversation_that_never_arrived_or_was_deleted_there_is_opened_again(pair):
    await talk(pair.laptop, "trip", "Lisbon?")
    pair.hubs.wire.down = True
    with pytest.raises(RoomPeerError):
        await pair.laptop.moves.hand_over("trip", pair.link)
    pair.hubs.wire.down = False
    assert (await pair.laptop.moves.take_back("trip"))["came_back_as"] is None
    assert "it runs" in await turn(pair.laptop, "trip")

    await pair.laptop.moves.hand_over("trip", pair.link)
    there = pair.home.moves.status()[0]["session_id"]
    with pair.home.orch.checkpoints._lock:
        pair.home.orch.checkpoints._conn.execute("DELETE FROM sessions WHERE id=?", (there,))
        pair.home.orch.checkpoints._conn.commit()
    back = await pair.laptop.moves.take_back("trip")
    assert (back["state"], back["came_back_as"]) == ("back", None) and "it runs" in await turn(pair.laptop, "trip")


async def test_a_long_conversation_goes_in_parts_and_a_part_that_was_changed_is_refused(pair, monkeypatch):
    monkeypatch.setattr(session_moves, "PART_CHARS", 1_000)
    await talk(pair.laptop, "trip", *[f"{n} " + "ș" * 300 for n in range(12)])
    await pair.laptop.moves.hand_over("trip", pair.link)
    there = pair.home.moves.status()[0]["session_id"]
    assert await asked(pair.home, there) == [f"{n} " + "ș" * 300 for n in range(12)]
    await talk(pair.home, there, "one more")
    back = await pair.laptop.moves.take_back("trip")
    assert (await asked(pair.laptop, back["came_back_as"]))[-1] == "one more"

    ask = pair.laptop.svc.ask
    part = {"move": "a" * 16, "epoch": 1, "parts": 2, "sha256": "0" * 64}
    assert (await ask(pair.link, "session_give", {**part, "part": 0, "text": "{"}))["received"] == 1
    assert (await ask(pair.link, "session_give", {**part, "part": 1, "text": "}"}))["reason"] == "parts_do_not_fit"
    for wrong in ({"part": 2, "text": ""}, {"part": 0, "parts": 41, "text": ""}, {"part": 0, "text": 5}, {"part": 0, "text": "x" * 1_001}):
        assert (await ask(pair.link, "session_give", {**part, **wrong}))["reason"] == "bad_part"
    assert len(pair.home.moves.status()) == 1


async def test_only_an_invitation_that_allows_it_moves_a_conversation(pair):
    await talk(pair.laptop, "trip", "Lisbon?")
    other = (await join(pair.hubs, ["follow"]))[1]
    with pytest.raises(RoomPeerError, match="permission_denied"):
        await pair.laptop.moves.hand_over("trip", other)
    refused = await pair.laptop.svc.ask(other, "session_give", {"move": "a" * 16, "epoch": 1})
    assert refused["reason"] == "permission_denied"
    with pytest.raises(RoomPeerError, match="session_not_found"):
        await pair.laptop.moves.hand_over("none", pair.link)
    # One member cannot ask for what another one handed over.
    await pair.laptop.moves.hand_over("trip", pair.link)
    move = pair.laptop.moves._moves.data["away"]["trip"]["move"]
    third = (await join(pair.hubs, ["sessions"]))[1]
    assert (await pair.laptop.svc.ask(third, "session_back", {"move": move, "epoch": 2}))["reason"] == "unknown_move"
    assert "it runs" in await turn(pair.home, pair.home.moves.status()[0]["session_id"])


async def test_no_credential_travels_and_a_command_still_works_where_it_was(pair):
    key = "sk-ant-api03-" + "a1B2" * 20
    await talk(pair.laptop, "trip", f"my key is {key}")
    await pair.laptop.moves.hand_over("trip", pair.link)
    assert not any(key.encode() in sent["body"] for sent in pair.hubs.wire.sent)
    assert key not in " ".join(await asked(pair.home, pair.home.moves.status()[0]["session_id"]))
    from agents.core.commands import build_default_registry

    pair.laptop.orch.commands = build_default_registry()
    assert "it runs" in await turn(pair.laptop, "trip", "/status") and "is at Trip now" in await turn(pair.laptop, "trip", "status")
