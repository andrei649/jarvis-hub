"""Interrupted desktop text is durable display data, never conversation history."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from starlette.requests import Request

from agents import web
from agents.core import session_archive
from agents.core.channels.outbound_stream import OutboundStream
from agents.core.checkpoint import CheckpointManager
from agents.core.memory.manager import MemoryManager

SESSION = "partial_test_session"
PREFIX = "Visible prefix " * 12
SAVE = {"X-Nerva-Save-Partial": "1"}


@pytest.fixture
async def hub(monkeypatch, tmp_path):
    from agents.core.memory import conversation, persistence

    memory_dir = tmp_path / "memory"
    monkeypatch.setattr(persistence, "MEMORY_DIR", memory_dir)
    monkeypatch.setattr(conversation, "MEMORY_DIR", memory_dir)
    orch = MagicMock(session_id=SESSION, agents={}, observer=None)
    orch.notes = None
    orch.checkpoints = CheckpointManager(str(tmp_path / "checkpoints.db"))
    orch.checkpoints.initialize()
    orch.memory = MemoryManager(graph_backend="memory")
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    await orch.memory.new_session(SESSION, startup_placeholder=True)
    orch.memory.conversation._save_snapshot(SESSION)
    monkeypatch.setattr(web, "orch", orch)
    state = SimpleNamespace(started=asyncio.Event(), finish=asyncio.Event())

    async def stream(message, channel, on_token, agent_override=None, session_id=None):
        sid = session_id or orch.session_id
        await orch.memory.add_turn(sid, "user", message, channel=channel)
        await on_token(PREFIX)
        state.started.set()
        await state.finish.wait()
        await orch.memory.add_turn(sid, "assistant", PREFIX + "done", agent_id="jarvis", channel=channel)
        return PREFIX + "done"

    orch.handle_input_stream = stream
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app, client=("127.0.0.1", 1)),
                                 base_url="http://localhost") as client:
        try:
            yield client, orch, state, tmp_path
        finally:
            state.finish.set()
            orch.checkpoints.close()


async def run_turn(client, state, *, save=True, finish=False, turn_id="a" * 32, held=False):
    visible = OutboundStream().push(PREFIX)
    assert bool(visible) != held and visible != PREFIX  # the gate can hold the entire draft
    if finish:
        state.finish.set()
    headers = {"X-Nerva-Turn-Id": turn_id, **(SAVE if save else {})}
    request = Request({"type": "http", "method": "POST", "scheme": "http", "path": "/chat/stream",
                       "client": ("127.0.0.1", 1), "server": ("localhost", 80), "query_string": b"",
                       "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()]})
    response = await web.chat_stream(web.ChatRequest(message="Synthetic question", session_id=SESSION), request)
    assert response.status_code == 200
    received = []
    token_sent = asyncio.Event()

    async def send(message):
        if message["type"] != "http.response.body" or not message.get("body"):
            return
        chunk = message["body"].decode()
        received.extend(json.loads(line[6:]) for line in chunk.splitlines() if line.startswith("data: "))
        if any(event["type"] == "token" and event["text"] == visible for event in received):
            token_sent.set()

    turn = asyncio.create_task(response.stream_response(send))
    await asyncio.wait_for(state.started.wait(), 5)
    if not finish:
        if not held:
            await asyncio.wait_for(token_sent.wait(), 5)
        stopped = await client.post("/chat/interrupt", json={"turn_id": turn_id})
        assert stopped.status_code == 200 and stopped.json()["interrupted"] == 1
    await asyncio.wait_for(turn, 5)
    return received, visible


def partials(turns):
    return [turn["interrupted_reply"] for turn in turns if "interrupted_reply" in turn]


@pytest.mark.asyncio
async def test_stopped_prefix_reopens_after_memory_manager_restart(hub):
    client, orch, state, tmp_path = hub
    events, visible = await run_turn(client, state)
    assert any(event["type"] == "token" and event["text"] == visible for event in events)
    assert any(event["type"] == "end" and any(n["code"] == "turn_interrupted"
               for n in event.get("notices", [])) for event in events)
    assert [turn["role"] for turn in await orch.memory.get_history(SESSION)] == ["user"]
    assert visible not in await orch.memory.get_context(SESSION)

    orch.checkpoints.close()
    orch.checkpoints = CheckpointManager(str(tmp_path / "checkpoints.db"))
    orch.checkpoints.initialize()
    orch.memory = MemoryManager(graph_backend="memory")
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    reopened = await client.post("/sessions/resume", json={"session_id": SESSION})
    assert reopened.status_code == 200
    assert partials(reopened.json()["turns"]) == [{"text": visible, "truncated": False}]
    current = await client.get("/memory")
    assert current.status_code == 200
    assert partials(current.json()["turns"]) == [{"text": visible, "truncated": False}]
    assert not partials(await orch.memory.get_history(SESSION))
    assert visible not in await orch.memory.get_context(SESSION)


@pytest.mark.asyncio
async def test_stop_explains_when_no_visible_prefix_could_be_saved(hub, monkeypatch):
    client, orch, state, _ = hub
    monkeypatch.setitem(globals(), "PREFIX", "[unconfirmed output held for the final check]")
    events, visible = await run_turn(client, state, held=True)
    assert not visible
    assert any(n["code"] == "reply_fragment_not_confirmed" for n in events[-1]["notices"])
    assert not partials((await client.get("/memory")).json()["turns"])
    assert not orch.checkpoints._conn.execute("SELECT 1 FROM session_reply_fragments WHERE body != ''").fetchone()


@pytest.mark.asyncio
async def test_completed_turn_has_one_assistant_and_no_partial(hub):
    client, orch, state, _ = hub
    events, _ = await run_turn(client, state, finish=True)
    assert events[-1]["type"] == "end" and events[-1]["text"] == PREFIX + "done"
    history = await orch.memory.get_history(SESSION)
    assert [turn["role"] for turn in history] == ["user", "assistant"]
    assert not partials((await client.get("/memory")).json()["turns"])
    assert not partials((await client.post("/sessions/resume", json={"session_id": SESSION})).json()["turns"])


@pytest.mark.asyncio
async def test_save_partial_is_opt_in(hub):
    client, orch, state, _ = hub
    await run_turn(client, state, save=False)
    assert [turn["role"] for turn in await orch.memory.get_history(SESSION)] == ["user"]
    assert not partials((await client.get("/memory")).json()["turns"])
    assert not partials((await client.post("/sessions/resume", json={"session_id": SESSION})).json()["turns"])


@pytest.mark.asyncio
async def test_partial_is_owner_only(hub, monkeypatch):
    client, _, state, _ = hub
    await run_turn(client, state)
    monkeypatch.setattr(web, "USER_TOKEN", "synthetic-user")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "synthetic-admin")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "synthetic-user")
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "synthetic-admin")
    monkeypatch.setattr(web, "get_token_store", lambda: SimpleNamespace(
        verify=lambda _value: None, env_revoked=lambda _tier: False))
    guest = {"X-User-Token": "synthetic-user"}
    owner = {"X-Admin-Token": "synthetic-admin"}
    assert not partials((await client.get("/memory", headers=guest)).json()["turns"])
    assert not partials((await client.post("/sessions/resume", json={"session_id": SESSION},
                                           headers=guest)).json()["turns"])
    assert partials((await client.get("/memory", headers=owner)).json()["turns"])


@pytest.mark.asyncio
async def test_partial_does_not_cross_replaced_or_deleted_session(hub):
    client, orch, state, tmp_path = hub
    await run_turn(client, state)
    assert partials((await client.get("/memory")).json()["turns"])
    with orch.checkpoints._lock, orch.checkpoints._conn:
        orch.checkpoints._conn.execute("UPDATE sessions SET instance_id='replacement' WHERE id=?", (SESSION,))
        orch.checkpoints._conn.execute(
            "UPDATE session_history_instances SET instance_id='replacement' WHERE session_id=?", (SESSION,))
    assert not partials((await client.get("/memory")).json()["turns"])

    # Restore the original identity so the ordinary permanent-delete path can back up
    # this synthetic session and erase all of its traces.
    with orch.checkpoints._lock, orch.checkpoints._conn:
        orch.checkpoints._conn.execute("UPDATE sessions SET instance_id=(SELECT instance_id FROM session_clock "
                                       "WHERE session_id=?) WHERE id=?", (SESSION, SESSION))
        orch.checkpoints._conn.execute("UPDATE session_history_instances SET instance_id=(SELECT instance_id "
                                       "FROM session_clock WHERE session_id=?) WHERE session_id=?", (SESSION, SESSION))
    result = await session_archive.delete_session(
        SESSION, checkpoints=orch.checkpoints, memory=orch.memory, active=None,
        backup_root=tmp_path / "backups")
    assert result["ok"] is True
    await orch.memory.new_session(SESSION, startup_placeholder=True)
    orch.memory.conversation._save_snapshot(SESSION)
    assert not partials((await client.get("/memory")).json()["turns"])
