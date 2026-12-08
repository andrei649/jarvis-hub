"""One HTTP turn, two readers, no resubmission. All identities and tools are synthetic."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from starlette.requests import Request

import agents.web as web
from agents.core import chat_reconnect as relay
from agents.core.checkpoint import CheckpointManager
from agents.core.routers import chat_pending

HEADERS = {"X-Nerva-Turn-Id": "a" * 32, "X-Nerva-Reconnect": "b" * 64}
RESUME = "/chat/stream/resume"
DISCARD = "/chat/stream/discard"
_REAL_ACTOR = chat_pending.http_actor


@pytest.fixture
async def hub(monkeypatch, tmp_path):
    from agents.core.memory import conversation, persistence
    from agents.core.memory.manager import MemoryManager

    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path / "memory")
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path / "memory")
    orch = MagicMock(session_id="test_session", agents={}, observer=None)
    orch.checkpoints = CheckpointManager(":memory:")
    orch.checkpoints.initialize()
    orch.memory = MemoryManager(graph_backend="memory")
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    await orch.memory.new_session(orch.session_id, startup_placeholder=True)
    orch.memory.conversation._save_snapshot(orch.session_id)
    monkeypatch.setattr(web, "orch", orch)
    state = SimpleNamespace(valid=True, calls=0, started=asyncio.Event(), finish=asyncio.Event(),
                            stopped=asyncio.Event())

    async def stream(message, channel, on_token, agent_override=None, session_id=None):
        state.session = session_id
        state.calls += 1
        try:
            await on_token("first ")
            state.started.set()
            await state.finish.wait()
            await on_token("second")
            return "first second"
        finally:
            state.stopped.set()

    orch.handle_input_stream = stream
    monkeypatch.setattr(chat_pending, "http_actor", lambda req: (
        req.headers.get("x-test-actor", "original") if state.valid else None))
    transport = httpx.ASGITransport(app=web.app, client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        try:
            yield client, state
        finally:
            await relay.cancel()
            orch.checkpoints.close()


def request():
    return Request({"type": "http", "method": "POST", "scheme": "http", "path": "/chat/stream",
                    "client": ("127.0.0.1", 1), "server": ("localhost", 80), "query_string": b"",
                    "headers": [(k.lower().encode(), v.encode()) for k, v in HEADERS.items()]})


def events(text):
    rows = []
    for frame in text.split("\n\n"):
        if not frame or frame.startswith(":"):
            continue
        seq, data = frame.splitlines()
        assert seq.startswith("id: ") and data.startswith("data: ")
        rows.append((int(seq[4:]), json.loads(data[6:])))
    return rows


async def drop_after_start(state):
    response = await web.chat_stream(web.ChatRequest(message="once"), request())
    assert response.status_code == 200, response.body
    assert response.headers["X-Nerva-Reconnect"] == "1"
    seen = []

    async def send(message):
        if message["type"] == "http.response.body":
            seen.extend(events(message["body"].decode()))
            await state.started.wait()
            raise OSError("reader disconnected")

    with pytest.raises(OSError):
        await response.stream_response(send)
    assert seen[0][1]["type"] == "start"
    return seen


async def resume(client, cursor=0, **changes):
    return await client.post(RESUME, headers={**HEADERS, "Last-Event-ID": str(cursor), **changes})


@pytest.mark.asyncio
async def test_drop_mid_turn_then_resume_once_in_order(hub):
    client, state = hub
    seen = await asyncio.wait_for(drop_after_start(state), 4)
    assert not state.stopped.is_set()
    state.finish.set()
    response = await asyncio.wait_for(resume(client, seen[-1][0]), 4)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    seen += events(response.text)
    assert [n for n, _ in seen] == list(range(1, len(seen) + 1))
    assert seen[-1][1]["type"] == "end" and seen[-1][1]["text"] == "first second"
    assert state.calls == 1
    assert state.session == "test_session"
    assert events((await resume(client)).text) == seen
    assert (await client.post(DISCARD, headers=HEADERS)).is_success
    assert (await resume(client)).status_code == 404


@pytest.mark.asyncio
async def test_asgi_disconnect_cancels_the_reader_but_preserves_the_original_producer(hub):
    client, state = hub
    response = await web.chat_stream(web.ChatRequest(message="once"), request())
    sending = asyncio.Event()

    async def send(message):
        if message["type"] == "http.response.body":
            sending.set()
            await asyncio.Event().wait()  # cancelled by Starlette's disconnect listener

    async def receive():
        await sending.wait()
        await state.started.wait()
        return {"type": "http.disconnect"}

    await asyncio.wait_for(response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send), 4)
    assert not state.stopped.is_set()
    state.finish.set()
    rows = events((await asyncio.wait_for(resume(client), 4)).text)
    assert rows[0][0] == 1 and rows[-1][1]["text"] == "first second"
    assert state.calls == 1


@pytest.mark.asyncio
async def test_no_cross_actor_turn_or_key_and_no_future_cursor(hub):
    client, state = hub
    state.finish.set()
    first = await client.post("/chat/stream", headers=HEADERS, json={"message": "once"})
    assert first.status_code == 200, first.text
    assert events(first.text)[-1][1]["type"] == "end"
    for other in ({"X-Test-Actor": "other"}, {"X-Nerva-Turn-Id": "c" * 32}, {"X-Nerva-Reconnect": "c" * 64}):
        denied = await resume(client, **other)
        assert denied.status_code == 404 and "second" not in denied.text
        assert (await client.post(DISCARD, headers={**HEADERS, **other})).status_code == 404
    assert (await resume(client, 9999)).status_code == 409
    assert (await resume(client, -1)).status_code == 400
    assert (await client.post("/chat/stream", headers=HEADERS, json={"message": "duplicate"})).status_code == 409
    assert state.calls == 1
    state.valid = False
    assert (await resume(client)).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["expire", "discard", "remove", "shutdown", "revoke", "clear"])
async def test_detached_work_is_cancelled_and_forgotten(hub, monkeypatch, reason):
    from agents.core.session_archive import _publish_removal

    client, state = hub
    if reason == "expire":
        monkeypatch.setattr(relay, "GRACE", 0)
    await asyncio.wait_for(drop_after_start(state), 4)
    if reason == "discard":
        assert (await client.post(DISCARD, headers=HEADERS)).is_success
    elif reason == "remove":
        await asyncio.to_thread(_publish_removal, "test_session")
    elif reason == "shutdown":
        await relay.cancel()
    elif reason == "revoke":
        state.valid = False
    elif reason == "clear":
        await web.orch.memory.clear(session_id="test_session")
        assert state.stopped.is_set()
    await asyncio.wait_for(state.stopped.wait(), 4)
    assert (await resume(client)).status_code == 404
    assert state.calls == 1


@pytest.mark.asyncio
async def test_shutdown_cancellation_after_stop_is_never_absorbed_twice():
    from agents.core import turn_interrupts

    draining = asyncio.Event()

    async def run():
        with turn_interrupts.track("owner", "session") as turn:
            assert turn_interrupts.interrupt("owner", "session") == 1
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                assert turn_interrupts.absorb(turn)
            draining.set()
            try:
                await asyncio.Event().wait()  # a stopped reply waiting for buffer space
            except asyncio.CancelledError:
                if not turn_interrupts.absorb(turn):
                    raise

    task = asyncio.create_task(run())
    await asyncio.wait_for(draining.wait(), 4)
    assert turn_interrupts.interrupt("owner", "session") == 0
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_stop_while_detached_is_terminal_and_does_not_restart_the_turn(hub):
    client, state = hub
    seen = await asyncio.wait_for(drop_after_start(state), 4)
    stop = await client.post("/chat/interrupt", json={"turn_id": HEADERS["X-Nerva-Turn-Id"]})
    assert stop.json()["interrupted"] == 1
    await asyncio.wait_for(state.stopped.wait(), 4)
    reply = await asyncio.wait_for(resume(client, seen[-1][0]), 4)
    tail = events(reply.text)
    assert tail[-1][1]["type"] == "end"
    assert any(n["code"] == "turn_interrupted" for n in tail[-1][1]["notices"])
    assert state.calls == 1


@pytest.mark.asyncio
async def test_evicted_cursor_refuses_partial_replay_and_clear_forgets_tail(hub, monkeypatch):
    client, state = hub
    monkeypatch.setattr(relay, "_MAX_FRAMES", 1)
    state.finish.set()
    original = await client.post("/chat/stream", headers=HEADERS, json={"message": "once"})
    seq, end = events(original.text)[-1]
    assert end["type"] == "end"
    assert (await resume(client, 0)).status_code == 409
    assert events((await resume(client, seq - 1)).text) == [(seq, end)]
    await web.orch.memory.clear(session_id="test_session")
    assert (await resume(client, seq - 1)).status_code == 404
    assert state.calls == 1


@pytest.mark.asyncio
async def test_replaced_instance_cannot_replay_or_inherit_the_original_request(hub):
    client, state = hub
    state.finish.set()
    original = await client.post("/chat/stream", headers=HEADERS, json={"message": "once"})
    assert events(original.text)[-1][1]["type"] == "end"
    cp = web.orch.checkpoints
    with cp._lock, cp._conn:
        cp._conn.execute("UPDATE sessions SET instance_id = 'replacement' WHERE id = 'test_session'")
    assert (await resume(client)).status_code == 404
    assert state.calls == 1


@pytest.mark.asyncio
async def test_replacement_during_replay_stops_before_next_frame(hub):
    client, state = hub
    state.finish.set()
    original = await client.post("/chat/stream", headers=HEADERS, json={"message": "once"})
    assert len(events(original.text)) > 1
    req = request()
    req.scope["headers"].append((b"last-event-id", b"0"))
    response = await relay.reconnect(req)
    seen = []

    async def send(message):
        if message.get("body"):
            seen.extend(events(message["body"].decode()))
            cp = web.orch.checkpoints
            with cp._lock, cp._conn:
                cp._conn.execute("UPDATE sessions SET instance_id = 'replacement' WHERE id = 'test_session'")

    await response.stream_response(send)
    assert seen == events(original.text)[:1]
    assert (await resume(client)).status_code == 404
    assert state.calls == 1


@pytest.mark.asyncio
async def test_lost_final_frame_recovers_without_repeating_a_committed_effect(hub, tmp_path):
    client, state = hub
    receipt = tmp_path / "effect"

    async def once(message, channel, on_token, **kwargs):
        with receipt.open("a", encoding="utf-8") as file:
            file.write("done")
        await on_token("received")
        return "received"

    web.orch.handle_input_stream = once
    response = await web.chat_stream(web.ChatRequest(message="once"), request())
    web.orch.session_id = "another_selection"
    seen = []

    async def send(message):
        if message["type"] == "http.response.body":
            for entry in events(message["body"].decode()):
                if entry[1]["type"] == "end":
                    raise OSError("lost final frame")
                seen.append(entry)

    with pytest.raises(OSError):
        await response.stream_response(send)
    tail = events((await resume(client, seen[-1][0])).text)
    assert len(tail) == 1 and tail[0][1]["type"] == "end"
    assert tail[0][1]["text"] == "received"
    assert tail[0][1]["session_id"] == "test_session"
    assert receipt.read_text() == "done"


@pytest.mark.asyncio
async def test_confirmed_new_moves_the_reply_and_erasing_either_end_revokes_it(hub):
    from agents.core.session_transition import record_new_session

    client, _state = hub

    async def create(message, channel, on_token, session_id=None, **kwargs):
        web.orch.session_id = await web.orch.memory.new_session("fresh")
        record_new_session(session_id, "fresh")
        return "started"

    web.orch.handle_input_stream = create
    initial = await client.post("/chat/stream", headers=HEADERS, json={"message": "/new"})
    end = events(initial.text)[-1][1]
    assert end["session_id"] == end["session_transition"]["session_id"] == "fresh"
    assert events((await resume(client)).text)[-1][1] == end
    await web.orch.memory.clear("fresh")
    assert (await resume(client)).status_code == 404


@pytest.mark.asyncio
async def test_fast_sender_is_backpressured_while_detached(hub):
    client, state = hub
    produced = 0

    async def fast(message, channel, on_token, **kwargs):
        nonlocal produced
        try:
            state.started.set()
            for _ in range(5000):
                await on_token("some more output " * 20)
                produced += 1
        finally:
            state.stopped.set()

    web.orch.handle_input_stream = fast
    await asyncio.wait_for(drop_after_start(state), 4)
    assert produced < 5000
    assert (await client.post(DISCARD, headers=HEADERS)).is_success
    await asyncio.wait_for(state.stopped.wait(), 4)


@pytest.mark.asyncio
async def test_real_http_credentials_are_required_even_with_both_private_headers(hub, monkeypatch):
    client, state = hub
    # Undo the suite's permissive defaults for both the original and resume routes.
    monkeypatch.delitem(web.app.dependency_overrides, web._user_guard)
    monkeypatch.delitem(web.app.dependency_overrides, chat_pending.user_guard)
    monkeypatch.setattr(chat_pending, "http_actor", _REAL_ACTOR)
    monkeypatch.setattr(web, "USER_TOKEN", "test-user")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "test-admin")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "test-user")
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "test-admin")
    monkeypatch.setattr(web, "get_token_store", lambda: SimpleNamespace(
        verify=lambda _value: None, env_revoked=lambda _tier: False))
    owner = {"X-Admin-Token": "test-admin"}
    guest = {"X-User-Token": "test-user"}
    state.finish.set()
    initial = await client.post("/chat/stream", headers={**HEADERS, **owner}, json={"message": "once"})
    assert initial.status_code == 200 and HEADERS["X-Nerva-Reconnect"] not in initial.text
    assert (await resume(client)).status_code in {401, 403}
    assert (await resume(client, **guest)).status_code == 404
    assert (await client.post(DISCARD, headers={**HEADERS, **guest})).status_code == 404
    assert events((await resume(client, **owner)).text) == events(initial.text)
    assert state.calls == 1
