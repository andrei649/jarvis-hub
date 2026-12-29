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
        if getattr(state, "invoke", None):
            await state.invoke()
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


async def run_turn(client, state, *, save=True, finish=False, turn_id="a" * 32, held=False, tools=False, auth=None):
    visible = OutboundStream().push(PREFIX)
    assert bool(visible) != held and visible != PREFIX  # the gate can hold the entire draft
    if finish:
        state.finish.set()
    headers = {"X-Nerva-Turn-Id": turn_id, **(auth or {}), **(SAVE if save else {})}
    if tools:
        headers["X-Nerva-Save-Tool-Outcomes"] = "1"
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
        stopped = await client.post("/chat/interrupt", json={"turn_id": turn_id}, headers=auth)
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
    # H678: the question still says that its reply was cut off.
    assert partials((await client.get("/memory")).json()["turns"]) == [{"text": "", "truncated": False}]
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
async def test_the_owner_has_the_copy_by_default_and_a_request_can_decline_it(hub):
    client, orch, state, _ = hub
    _, visible = await run_turn(client, state, save=False)
    assert [turn["role"] for turn in await orch.memory.get_history(SESSION)] == ["user"]
    expected = [{"text": visible, "truncated": False}]
    assert partials((await client.get("/memory")).json()["turns"]) == expected
    await run_turn(client, state, save=False, turn_id="b" * 32, auth={"X-Nerva-Save-Partial": "0"})
    assert partials((await client.get("/memory")).json()["turns"]) == expected
    assert partials((await client.post("/sessions/resume", json={"session_id": SESSION})).json()["turns"]) == expected


@pytest.mark.asyncio
async def test_partial_is_owner_only(hub, monkeypatch):
    from agents.core.tool_rpc import ToolRPCServer

    client, orch, state, _ = hub
    # H435's household view: the guest reads the owner's chat, and still never the unsaved reply.
    orch.get_setting = lambda key, default=None: "shared" if key == "memory.guest_conversations" else default
    server = ToolRPCServer()
    server.register_tool("example", lambda _: {"ok": True})
    state.invoke = lambda: server.handle({"tool": "example"})
    monkeypatch.setattr(web, "USER_TOKEN", "synthetic-user")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "synthetic-admin")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "synthetic-user")
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "synthetic-admin")
    monkeypatch.setattr(web, "get_token_store", lambda: SimpleNamespace(
        verify=lambda _value: None, env_revoked=lambda _tier: False))
    guest = {"X-User-Token": "synthetic-user"}
    owner = {"X-Admin-Token": "synthetic-admin"}
    # Ordinary desktop text requests keep their user credential even when recovery is enabled.
    await run_turn(client, state, tools=True, auth=guest)
    assert "tool_outcomes" not in (await client.get("/memory", headers=guest)).json()["turns"][0]
    assert "tool_outcomes" not in (await client.post("/sessions/resume", json={"session_id": SESSION},
                                                      headers=guest)).json()["turns"][0]
    assert (await client.get("/memory", headers=owner)).json()["turns"][0]["tool_outcomes"] == [
        {"tool": "tool", "outcome": "unknown"}]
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


@pytest.mark.asyncio
async def test_tool_recovery_requires_both_options_and_never_trusts_a_handler_claim(hub):
    from agents.core.tool_rpc import ToolRPCServer

    client, orch, state, _ = hub
    server = ToolRPCServer()
    server.register_tool("file_read", lambda _: {"ok": True, "mutation_receipt": {"outcome": "applied"}},
                         risk="read_only")

    async def invoke():
        assert (await server.handle({"tool": "file_read"}))["ok"]

    state.invoke = invoke
    for i, (save, tools) in enumerate(((True, False), (False, True), (True, True)), 1):
        await run_turn(client, state, save=save, tools=tools, finish=True, turn_id=str(i) * 32)
    rows = (await client.get("/memory")).json()["turns"]
    assert [r["tool_outcomes"] for r in rows if "tool_outcomes" in r] == [
        [{"tool": "file_read", "outcome": "unknown"}]]
    assert all("tool_outcomes" not in r for r in await orch.memory.get_history(SESSION))


@pytest.mark.asyncio
async def test_by_default_a_whole_answer_leaves_only_what_waits_for_approval_and_a_stopped_one_every_tool(hub):
    from agents.core.tool_rpc import ToolRPCServer

    client, orch, state, _ = hub
    server = ToolRPCServer()
    server.register_tool("file_write", lambda _: {"ok": True})

    async def invoke():
        assert (await server.handle({"tool": "file_write"}))["ok"]

    async def shown():
        return [row["tool_outcomes"] for row in (await client.get("/memory")).json()["turns"] if "tool_outcomes" in row]

    state.invoke = invoke
    events, _ = await run_turn(client, state, save=False, finish=True)
    assert await shown() == [] and events[-1]["notices"] == []
    state.finish.clear()
    state.started.clear()
    events, _ = await run_turn(client, state, save=False, turn_id="b" * 32)
    assert await shown() == [[{"tool": "file_write", "outcome": "unknown"}]]
    assert [n["code"] for n in events[-1]["notices"]] == ["turn_interrupted", "tool_effects_review"]


@pytest.mark.asyncio
async def test_stopped_sync_tool_can_finish_later_and_stays_unknown_after_restart(hub):
    import threading

    from agents.core.tool_rpc import ToolRPCServer

    client, orch, state, tmp = hub
    server = ToolRPCServer()
    release, finished = threading.Event(), threading.Event()
    marker = tmp / "effect.txt"
    loop = asyncio.get_running_loop()

    def work(_):
        loop.call_soon_threadsafe(state.started.set)
        if release.wait(15):
            marker.write_text("changed", encoding="utf-8")
        finished.set()
        return {"ok": True}

    server.register_tool("private_plugin_name", work)
    state.invoke = lambda: server.handle({"tool": "private_plugin_name"})
    # No token is emitted before this handler blocks.
    from unittest.mock import patch

    try:
        with patch.dict(globals(), PREFIX="x"):
            events, _ = await run_turn(client, state, tools=True, held=True)
        assert any(n["code"] == "tool_effects_review" for n in events[-1]["notices"])
        assert not marker.exists()
    finally:
        release.set()
        assert await asyncio.to_thread(finished.wait, 15)
    assert marker.read_text(encoding="utf-8") == "changed"
    orch.checkpoints.close()
    orch.checkpoints = CheckpointManager(str(tmp / "checkpoints.db"))
    orch.checkpoints.initialize()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    expected = [{"tool": "tool", "outcome": "unknown"}]
    assert (await client.get("/memory")).json()["turns"][0]["tool_outcomes"] == expected
    assert (await client.post("/sessions/resume", json={"session_id": SESSION})).json()["turns"][0]["tool_outcomes"] == expected
    await orch.memory.clear(SESSION)
    assert not orch.checkpoints._conn.execute("SELECT 1 FROM session_tool_attempts").fetchall()


@pytest.mark.asyncio
async def test_reopen_reconciles_real_approved_edit_after_stop(hub):
    import hashlib
    import hmac

    from agents.core import turn_outcome
    from agents.core.approval_outcomes import (
        bind_approval_turn,
        close_approval_turn,
        open_approval_turn,
        tool_approval_scope,
    )
    from agents.core.autonomy.mediation import DetachedHMACSigner
    from agents.core.autonomy.queue import TaskQueue, TaskStatus
    from agents.core.commands import Principal
    from agents.core.file_tools import FileScope, FileTools, SnapshotStore, register_file_tools
    from agents.core.session_continuation import current_instance
    from agents.core.tool_rpc import ToolRPCServer

    client, orch, state, tmp = hub
    root = tmp / "workspace"
    root.mkdir()
    target = root / "example.txt"
    target.write_bytes(b"before")
    signer = DetachedHMACSigner(lambda data: hmac.new(b"synthetic-test", data, hashlib.sha256).hexdigest())
    queue = orch.autonomy_queue = TaskQueue(str(tmp / "tasks.db"), mediation_signer=signer).initialize()
    gate = object()
    owner = open_approval_turn(session_id=SESSION, session_instance=current_instance(orch.checkpoints, SESSION),
                               principal=Principal(channel="web", admin=True), session_is_live=lambda *_: True)

    def intake(actor, name, args, labels):
        with tool_approval_scope(name):
            task_id = queue.enqueue(actor, f"toolrpc.{name}", "synthetic",
                                    payload={"tool": name, "target": name, "args": dict(args), **dict(labels or {})},
                                    risk_tier=3, autonomy_level="ask")
            queue.transition(task_id, TaskStatus.BLOCKED, decided_by="policy", decision="needs-approval")
            return task_id

    def lookup(task):
        origin = queue.file_execution_origin(task)
        return turn_outcome.FileExecutionOrigin(origin, lambda *args: queue.record_file_mutation_outcome(
            task, origin, *args)) if origin else None

    server = ToolRPCServer(execution_context_check=lambda context, task: context is gate, file_origin_lookup=lookup)
    register_file_tools(server, FileTools(FileScope([root]), snapshots=SnapshotStore(tmp / "snaps")),
                        enabled=True, mutation_intake=intake)

    async def invoke():
        token = bind_approval_turn(owner)
        try:
            assert (await server.handle({"tool": "file_read", "args": {"path": target.name}}, actor="jarvis"))["ok"]
            result = await server.handle({"tool": "file_write", "args": {"path": target.name, "content": "after"}},
                                         actor="jarvis")
            state.task = result["task_id"]
        finally:
            close_approval_turn(owner, token)

    state.invoke = invoke
    try:
        await run_turn(client, state, tools=True)
        expected = [{"tool": "file_read", "outcome": "read_only"},
                    {"tool": "file_write", "outcome": "pending", "task_id": state.task}]
        assert (await client.get("/memory")).json()["turns"][0]["tool_outcomes"] == expected
        queue.transition(state.task, TaskStatus.APPROVED, decided_by="owner", decision="accept")
        queue.transition(state.task, TaskStatus.RUNNING)
        assert (await server.execute(queue.get(state.task), execution_context=gate))["status"] == "ok"
        assert target.read_bytes() == b"after"
        queue.transition(state.task, TaskStatus.DONE)
        queue.close()
        orch.checkpoints.close()
        queue = orch.autonomy_queue = TaskQueue(str(tmp / "tasks.db"), mediation_signer=signer).initialize()
        orch.checkpoints = CheckpointManager(str(tmp / "checkpoints.db"))
        orch.checkpoints.initialize()
        orch.memory = MemoryManager(graph_backend="memory")
        orch.memory.set_checkpoint_manager(orch.checkpoints)
        expected[-1]["outcome"] = "applied"
        reopened = await client.post("/sessions/resume", json={"session_id": SESSION})
        assert reopened.json()["turns"][0]["tool_outcomes"] == expected
        orch.autonomy_queue = None
        expected[-1]["outcome"] = "unknown"
        assert (await client.get("/memory")).json()["turns"][0]["tool_outcomes"] == expected
        assert "example.txt" not in str([tuple(row) for row in orch.checkpoints._conn.execute(
            "SELECT * FROM session_tool_attempts")])
    finally:
        queue.close()
