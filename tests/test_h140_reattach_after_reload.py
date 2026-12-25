"""H140 — a chat reply survives a dropped page and is picked up again without a missing word.

Every test drives the real routes: ``POST /chat/stream``, ``GET /chat/stream/live``,
``POST /chat/stream/attach`` and ``GET /sessions/{id}/view``. The model is a stand-in; the
commands at the end run on a real orchestrator.
"""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import Request

import agents.web as web
from agents.core import chat_reconnect as relay
from agents.core import settings_db
from agents.core.checkpoint import CheckpointManager
from agents.core.routers import chat_pending
from tests.test_h064_lifecycle_commands import Web, rig  # noqa: F401 - rig is a fixture

TURN = "a" * 32
FIRST_KEY, NEXT_KEY = "b" * 64, "c" * 64
WORDS = [f"word{n} " for n in range(12)]
SID, SID_REAL = "test_session", "s"


class Orch:
    """The parts of the orchestrator these routes use, with real memory and checkpoints."""

    def __init__(self, checkpoints, memory):
        self.checkpoints, self.memory = checkpoints, memory
        self.session_id, self.agents, self.observer = SID, {}, None
        self.settings: dict = {}
        self.lease = asyncio.Lock()

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def turn_lease(self, session_id=None, **_):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def held():
            async with self.lease:
                yield True
        return held()


@pytest.fixture
async def hub(monkeypatch, tmp_path):
    from agents.core.memory import conversation, persistence
    from agents.core.memory.manager import MemoryManager

    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path / "memory")
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path / "memory")
    checkpoints = CheckpointManager(":memory:")
    checkpoints.initialize()
    memory = MemoryManager(graph_backend="memory")
    memory.set_checkpoint_manager(checkpoints)
    orch = Orch(checkpoints, memory)
    await memory.new_session(SID, startup_placeholder=True)
    memory.conversation._save_snapshot(SID)
    monkeypatch.setattr(web, "orch", orch)
    state = SimpleNamespace(orch=orch, calls=0, finish=asyncio.Event(), started=asyncio.Event(),
                            stopped=asyncio.Event(), valid=True, words=WORDS)

    async def model(message, channel, on_token, agent_override=None, session_id=None):
        state.calls += 1
        try:
            await memory.add_turn(session_id, "user", message)
            await on_token(state.words[0])
            state.started.set()
            await state.finish.wait()
            for word in state.words[1:]:
                await on_token(word)
            text = "".join(state.words)
            await memory.add_turn(session_id, "assistant", text, agent_id="jarvis")
            return text
        finally:
            state.stopped.set()

    orch.handle_input_stream = model
    monkeypatch.setattr(chat_pending, "http_actor", lambda req: (
        req.headers.get("x-test-actor", "owner") if state.valid else None))
    transport = httpx.ASGITransport(app=web.app, client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        state.client = client
        try:
            yield state
        finally:
            state.finish.set()
            await relay.cancel()
            checkpoints.close()


def events(text):
    rows = []
    for frame in text.split("\n\n"):
        if frame and not frame.startswith(":"):
            number, data = frame.splitlines()
            rows.append((int(number.removeprefix("id: ")), json.loads(data.removeprefix("data: "))))
    return rows


def flat(rows):
    """What a page draws: the folded start of the reply, then its frames."""
    out = []
    for _, event in rows:
        out += event["events"] if event["type"] == "replay" else [event]
    return out


def shown(rows):
    return "".join(event["text"] for event in flat(rows) if event["type"] == "token")


async def send_then_lose_the_page(hub, *, turn=TURN, key=FIRST_KEY, message="once", frames=2,
                                  session=None, **headers):
    """POST the question over a socket that dies after *frames* events."""
    request = Request({"type": "http", "method": "POST", "scheme": "http", "path": "/chat/stream",
                       "client": ("127.0.0.1", 1), "server": ("localhost", 80), "query_string": b"",
                       "headers": [(b"x-nerva-turn-id", turn.encode()), (b"x-nerva-reconnect", key.encode()),
                                   *((name.lower().encode(), value.encode()) for name, value in headers.items())]})
    response = await web.chat_stream(web.ChatRequest(message=message, session_id=session), request)
    assert response.status_code == 200, response.body
    got = []

    async def send(part):
        if part["type"] == "http.response.body":
            if len(got) >= frames:
                raise OSError("socket closed")
            got.extend(events(part["body"].decode()))

    with pytest.raises(OSError):
        await asyncio.wait_for(response.stream_response(send), 4)
    return got


async def live(hub, session=SID, **headers):
    return await hub.client.get("/chat/stream/live", params={"session_id": session}, headers=headers)


def instance_of(hub, session):
    return hub.orch.checkpoints._conn.execute("SELECT instance_id FROM sessions WHERE id=?", (session,)).fetchone()[0]


async def attach(hub, *, turn=TURN, key=NEXT_KEY, take=False, session=SID, instance=None, **headers):
    instance = instance or instance_of(hub, session)
    return await asyncio.wait_for(hub.client.post(
        "/chat/stream/attach", headers={"X-Nerva-Turn-Id": turn, "X-Nerva-Reconnect": key, **headers},
        json={"session_id": session, "expected_session_instance": instance, "take": take}), 4)


async def resume(hub, key=FIRST_KEY, cursor=0, path="/chat/stream/resume"):
    return await hub.client.post(path, headers={
        "X-Nerva-Turn-Id": TURN, "X-Nerva-Reconnect": key, "Last-Event-ID": str(cursor)})


async def settled(turn=TURN):
    """The detached turn has ended by itself, with nobody reading."""
    row = next(item for key, item in relay._live.items() if key[2] == turn)
    await asyncio.wait_for(asyncio.shield(row.task), 4)
    return row


@pytest.mark.asyncio
async def test_a_turn_dropped_mid_reply_is_reattached_by_a_new_page_with_every_frame(hub):
    first = await send_then_lose_the_page(hub)
    listed = (await live(hub)).json()["turns"]
    assert [(row["turn_id"], row["question"], row["done"], row["attached"]) for row in listed] == [
        (TURN, "once", False, False)]
    assert listed[0]["kept_seconds"] == relay.grace() > 0
    hub.finish.set()
    # The new page knows only its credential and conversation, not the first page's key.
    reply = await attach(hub)
    assert reply.status_code == 200, reply.text
    rows = events(reply.text)
    assert rows[0][1]["type"] == "replay" and rows[0][1]["shortened"] is False
    assert [number for number, _ in rows] == list(range(rows[0][0], rows[-1][0] + 1))
    assert rows[1][1] == first[0][1]
    assert shown(rows) == "".join(WORDS)
    assert rows[-1][1]["type"] == "end" and rows[-1][1]["text"] == "".join(WORDS)
    assert hub.calls == 1
    history = await hub.orch.memory.get_history(SID)
    assert [row["content"] for row in history if row["role"] == "user"] == ["once"]


@pytest.mark.asyncio
async def test_a_reply_nobody_reads_finishes_and_is_saved(hub):
    await send_then_lose_the_page(hub)
    hub.finish.set()
    await settled()
    history = await hub.orch.memory.get_history(SID)
    assert history[-1]["content"] == "".join(WORDS)
    assert (await live(hub)).json()["turns"][0]["done"] is True
    assert shown(events((await attach(hub)).text)) == "".join(WORDS)


@pytest.mark.asyncio
async def test_a_question_is_run_once_even_when_the_page_is_gone_before_the_first_byte(hub):
    await send_then_lose_the_page(hub, frames=0)
    await asyncio.wait_for(hub.started.wait(), 4)
    hub.finish.set()
    assert shown(events((await attach(hub)).text)) == "".join(WORDS)
    assert hub.calls == 1


@pytest.mark.asyncio
async def test_a_long_reply_written_while_away_keeps_its_first_words(hub, monkeypatch):
    monkeypatch.setattr(relay, "_MAX_FRAMES", 3)
    hub.words = [f"w{n} " for n in range(400)]
    await send_then_lose_the_page(hub)
    hub.finish.set()
    turn = await settled()
    assert len(turn.frames) == 3
    rows = events((await attach(hub)).text)
    assert rows[0][0] > 300
    assert shown(rows) == "".join(hub.words)
    assert flat(rows)[0]["type"] == "start" and rows[-1][1]["type"] == "end"


@pytest.mark.asyncio
async def test_unread_text_beyond_the_memory_limit_waits_instead_of_being_dropped(hub, monkeypatch):
    monkeypatch.setattr(relay, "_MAX_BYTES", 70_000)
    hub.words = [f"{n:04d} " * 100 for n in range(120)]
    await send_then_lose_the_page(hub)
    hub.finish.set()
    await asyncio.sleep(0.2)
    turn = next(iter(relay._live.values()))
    assert not turn.done and turn.size + turn.head.size <= 105_000
    instance = turn.still_bound.sessions[SID][1]
    # A reader frees the space, and what it saw plus the final event is the whole reply.
    rows = events((await attach(hub, instance=instance)).text)
    assert rows[0][1]["shortened"] is False
    assert shown(rows) == "".join(hub.words)


@pytest.mark.asyncio
async def test_the_earlier_page_cannot_read_or_stop_a_reply_another_window_took(hub, monkeypatch):
    from agents.core.routers import _deps

    recorded = []
    monkeypatch.setattr(_deps, "audit_door", lambda request, surface, **row: recorded.append((surface, row["ok"])))
    await send_then_lose_the_page(hub)
    taking = asyncio.create_task(attach(hub))
    await asyncio.wait_for(hub.started.wait(), 4)
    while relay._live and next(iter(relay._live.values())).connected is None:
        await asyncio.sleep(0)
    for path in ("/chat/stream/resume", "/chat/stream/discard"):
        refused = await resume(hub, path=path)
        assert refused.status_code == 409 and refused.json()["error"] == "stream_moved"
    assert recorded == []  # its key was right until the other window took over
    assert (await resume(hub, key="d" * 64)).status_code == 404
    assert recorded == [("chat", False)]  # H512: a key this reply never had
    # A third window must say so to take a reply that is being read.
    assert (await attach(hub, key="e" * 64)).json()["error"] == "stream_attached"
    hub.finish.set()
    assert shown(events((await taking).text)) == "".join(WORDS)
    assert hub.calls == 1


@pytest.mark.asyncio
async def test_taking_over_ends_the_other_reader_and_leaves_one_owner(hub):
    await send_then_lose_the_page(hub)
    first = asyncio.create_task(attach(hub, key="e" * 64))
    while next(iter(relay._live.values())).connected is None:
        await asyncio.sleep(0)
    second = asyncio.create_task(attach(hub, key="f" * 64, take=True))
    old = events((await asyncio.wait_for(first, 4)).text)
    assert old[-1][1]["type"] != "end"
    hub.finish.set()
    assert shown(events((await second).text)) == "".join(WORDS)
    assert hub.calls == 1


@pytest.mark.asyncio
async def test_another_credential_neither_sees_nor_attaches_the_reply(hub):
    await send_then_lose_the_page(hub)
    other = {"X-Test-Actor": "guest"}
    assert (await live(hub, **other)).json()["turns"] == []
    assert (await attach(hub, **other)).status_code == 404
    assert (await attach(hub, session="another", instance=instance_of(hub, SID))).status_code == 404
    replaced = await attach(hub, instance="replacement")
    assert replaced.status_code == 409 and replaced.json()["error"] == "session_replaced"
    hub.valid = False
    assert (await live(hub)).json()["turns"] == []
    assert (await attach(hub)).status_code == 400


@pytest.mark.asyncio
async def test_deleting_or_replacing_the_conversation_ends_the_detached_reply(hub):
    await send_then_lose_the_page(hub)
    checkpoints = hub.orch.checkpoints
    with checkpoints._lock, checkpoints._conn:
        checkpoints._conn.execute("UPDATE sessions SET instance_id='replacement' WHERE id=?", (SID,))
    assert (await live(hub)).json()["turns"] == []
    await asyncio.wait_for(hub.stopped.wait(), 4)
    assert relay._live == {}


@pytest.mark.asyncio
async def test_stop_works_from_the_page_that_reattached(hub):
    await send_then_lose_the_page(hub)
    taking = asyncio.create_task(attach(hub))
    while next(iter(relay._live.values())).connected is None:
        await asyncio.sleep(0)
    stop = await hub.client.post("/chat/interrupt", json={"turn_id": TURN})
    assert stop.json()["interrupted"] == 1
    end = events((await taking).text)[-1][1]
    assert end["type"] == "end" and any(n["code"] == "turn_interrupted" for n in end["notices"])


@pytest.mark.asyncio
async def test_the_saved_history_opens_while_its_reply_is_being_written(hub):
    await send_then_lose_the_page(hub)
    view = await asyncio.wait_for(hub.client.get(f"/sessions/{SID}/view"), 4)
    assert view.status_code == 200, view.text
    assert [row["content"] for row in view.json()["turns"]] == ["once"]
    began = (await live(hub)).json()["turns"][0]["began_at"]
    from datetime import datetime
    assert datetime.fromisoformat(view.json()["turns"][0]["timestamp"]).timestamp() >= began


@pytest.mark.asyncio
async def test_a_question_nobody_received_is_not_taken_as_asked(hub):
    asked = []

    async def source():
        yield 'data: {"type": "start"}\n\n'
        yield 'data: {"type": "clarify", "id": "q1", "question": "Which one?"}\n\n'
        asked.append("delivered")
        yield 'data: {"type": "end", "text": "done"}\n\n'

    turn = relay._Turn(((asyncio.get_running_loop(), "x", TURN), b"", True, True), source(), None)
    turn.task = asyncio.create_task(turn.produce())
    for _ in range(20):
        await asyncio.sleep(0)
    assert turn.last == 2 and asked == []
    turn.acknowledge(2)
    await asyncio.wait_for(turn.task, 4)
    assert asked == ["delivered"]
    # Answered or withdrawn since: a page opened later is not shown it again.
    assert b"clarify_closed" in turn._frame(2, True) and b"Which one" in turn._frame(2, False)


@pytest.mark.asyncio
async def test_the_detached_time_is_a_setting_and_zero_stops_at_once(hub):
    assert settings_db.validate_category("channels", {"web_detached_seconds": 0}) == []
    for bad in (-1, 3601, 1.5, True):
        assert settings_db.validate_category("channels", {"web_detached_seconds": bad})
    seeded = next(row for row in settings_db.DEFAULTS if row["key"] == "web_detached_seconds")
    assert relay.grace() == seeded["value"] == relay.GRACE
    hub.orch.settings[relay.GRACE_SETTING] = 0
    # The setting is about a page that left: a page that stays gets its whole reply.
    hub.finish.set()
    stayed = await hub.client.post("/chat/stream", json={"message": "stay"}, headers={
        "X-Nerva-Turn-Id": "9" * 32, "X-Nerva-Reconnect": "9" * 64})
    assert shown(events(stayed.text)) == "".join(WORDS)
    assert stayed.headers["X-Nerva-Reconnect-Window"] == "0"
    hub.finish.clear()
    hub.stopped.clear()
    hub.calls = 0
    await send_then_lose_the_page(hub)
    await asyncio.wait_for(hub.stopped.wait(), 4)
    assert (await live(hub)).json()["turns"] == []
    assert hub.calls == 1


@pytest.mark.asyncio
async def test_a_full_registry_gives_up_a_finished_reply_and_otherwise_streams_plainly(hub, monkeypatch):
    monkeypatch.setattr(relay, "_MAX_STREAMS", 1)
    hub.finish.set()
    await send_then_lose_the_page(hub)
    await settled()
    second = await hub.client.post("/chat/stream", json={"message": "second"}, headers={
        "X-Nerva-Turn-Id": "1" * 32, "X-Nerva-Reconnect": "1" * 64})
    assert second.headers["X-Nerva-Reconnect"] == "1"
    await relay.cancel()
    hub.finish.clear()
    hub.started.clear()
    await send_then_lose_the_page(hub, turn="2" * 32)
    hub.finish.set()
    monkeypatch.setattr(relay, "make_room", lambda: False)
    plain = await hub.client.post("/chat/stream", json={"message": "third"}, headers={
        "X-Nerva-Turn-Id": "3" * 32, "X-Nerva-Reconnect": "3" * 64})
    assert plain.status_code == 200 and "X-Nerva-Reconnect" not in plain.headers
    assert json.loads(plain.text.split("data: ")[-1])["text"] == "".join(WORDS)


@pytest.mark.asyncio
async def test_a_page_can_tell_a_restarted_hub_from_an_expired_reply(hub, monkeypatch):
    hub.finish.set()
    reply = await hub.client.post("/chat/stream", json={"message": "once"}, headers={
        "X-Nerva-Turn-Id": TURN, "X-Nerva-Reconnect": FIRST_KEY})
    run = reply.headers["X-Nerva-Hub-Run"]
    assert int(reply.headers["X-Nerva-Reconnect-Window"]) == relay.GRACE
    await relay.cancel()
    gone = await resume(hub)
    assert gone.status_code == 404 and gone.json()["run"] == run
    monkeypatch.setattr(relay, "RUN", "another process")
    assert (await resume(hub)).json()["run"] != run


# ---- commands that move the conversation, with the real orchestrator -----------------------------

OWNER = {"X-Admin-Token": "owner-secret"}
FIRST, SECOND = "First question" + " about the harbour" * 60, "Second question"


@pytest.fixture
async def talk(rig):
    """A saved conversation of two exchanges on a real orchestrator."""
    door = Web(rig)
    await door.say(FIRST)
    await door.say(SECOND)
    assert door.session == SID_REAL
    await door.close()
    transport = httpx.ASGITransport(app=web.app, client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        try:
            yield SimpleNamespace(orch=rig.orch, client=client, asked=len(rig.seen.sent), seen=rig.seen)
        finally:
            await relay.cancel()


async def after_losing_the_page(talk, command):
    """What a new page reads of *command* when the first one vanished at the first event."""
    await send_then_lose_the_page(talk, message=command, frames=1, session=SID_REAL, **OWNER)
    await settled()
    assert [row["question"] for row in (await live(talk, SID_REAL, **OWNER)).json()["turns"]] == [command]
    reply = await attach(talk, session=SID_REAL, **OWNER)
    assert reply.status_code == 200, reply.text
    return flat(events(reply.text))[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("command,left", [
    ("/retry", [FIRST, SECOND]), ("/undo", [FIRST]),
    ("/compress --keep 1", [SECOND]), ("/reset", []), ("/topic new Trip", []), ("/new", [])])
async def test_a_command_that_moves_the_chat_is_picked_up_in_the_conversation_it_moved_to(talk, command, left):
    end = await after_losing_the_page(talk, command)
    assert end["type"] == "end" and end["session_id"] != SID_REAL
    assert end["session_instance"] == instance_of(talk, end["session_id"])
    history = await talk.orch.memory.get_history(end["session_id"])
    assert [turn["content"] for turn in history if turn["role"] == "user" and turn["content"] != command] == left
    if command == "/retry":
        assert end["text"].endswith("answer") and len(talk.seen.sent) == talk.asked + 1   # asked again once
    # Either conversation gone: nothing of the reply is left to read.
    await talk.orch.memory.clear(end["session_id"])
    assert (await attach(talk, session=SID_REAL, take=True, key="d" * 64, **OWNER)).status_code == 404


@pytest.mark.asyncio
async def test_a_retry_that_failed_while_away_still_names_the_conversation_it_moved_to(talk, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("no model")

    monkeypatch.setattr(talk.orch, "_run_retry", broken)
    end = await after_losing_the_page(talk, "/retry")
    assert end["outcome"] is None
    assert end["session_id"] not in (None, SID_REAL) and end["session_instance"]
