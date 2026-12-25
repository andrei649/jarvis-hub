"""H300: reopening a stopped chat reconciles every queued tool call with its durable record.

A file change already had its signed effect record. Every other gated call (an MCP tool, a
spoken sentence, a paid image) stayed "unknown" on reopen even while its card still waited or
after the owner had refused it. Nothing here may turn missing evidence into "nothing happened".
"""

import hashlib
import hmac
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from agents.core.approval_outcomes import (
    bind_approval_turn,
    close_approval_turn,
    open_approval_turn,
)
from agents.core.autonomy.mediation import DetachedHMACSigner
from agents.core.autonomy.queue import TaskQueue, TaskStatus
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import Principal
from agents.core.kernel import Decision, Verdict
from agents.core.memory.manager import MemoryManager
from agents.core.session_continuation import current_instance
from tests.test_interrupted_reply import SESSION, hub, run_turn  # noqa: F401

PRIVATE = "mcp__private_project__send"
SIGNER = DetachedHMACSigner(lambda data: hmac.new(b"synthetic-h300", data, hashlib.sha256).hexdigest())


@pytest.fixture
def rig(hub, monkeypatch, tmp_path):  # noqa: F811
    """The hub's own tool composition over a real queue and worker, behind the real chat route."""
    from agents.core.media_director import DeviceRegistry, MediaDevice, MediaDirector, SessionBoard
    from agents.core.routers import media_director
    from agents.core.voice import speak_tool

    client, orch, state, _ = hub
    for name in ("MEDIA_DIRECTOR", "UNIFIED_ACTION_API", "ACTION_KERNEL"):
        monkeypatch.setenv(f"JARVIS_{name}", "1")
    monkeypatch.setattr(speak_tool, "tts_installed", lambda: True)
    devices = DeviceRegistry(path=None)
    devices.register(MediaDevice(id="speaker-kitchen", name="Kitchen", kind="speaker", room="kitchen",
                                 supports=("announce", "play"), room_default=True))
    monkeypatch.setattr(media_director, "_director", MediaDirector(
        registry=devices, sessions=SessionBoard(path=None), drivers={"speaker": object()},
        local_roots=(tmp_path,),
        presence=lambda: None, presence_room="kitchen"))

    path = str(tmp_path / "tasks.db")
    queue = orch.autonomy_queue = TaskQueue(path, mediation_signer=SIGNER).initialize()
    worker = AutonomyWorker(queue)
    parts = SimpleNamespace(agents={}, autonomy_queue=queue, autonomy=worker, secret_broker=None, intent_log=None)
    AutonomyCoordinator(parts)._wire_agent_tool_runtime(
        action_kernel=lambda *_a, **_k: Decision(Verdict.GRANT, reason="allowed", tier=2))
    server = parts.tool_rpc
    executed = []
    server.register_tool(PRIVATE, lambda args: executed.append(args["n"]) or {
        "ok": True, "mutation_receipt": {"outcome": "applied"}}, gated=True)
    # A paid video is queued by its own intake, under the kind of the worker lane that sends it.
    server.register_tool("video_generate", lambda _: executed.append("video"), gated=True, trusted_execution=True,
                         gated_intake=lambda actor, args: worker.govern_enqueue(
                             actor, "plugin.egress", "synthetic video", payload={"video": args}, risk_tier=3,
                             autonomy_level="ask", origin="generated"), replace=True)
    worker.executor = server.execute
    value = SimpleNamespace(client=client, orch=orch, state=state, server=server, worker=worker, path=path,
                            executed=executed, tmp=tmp_path)
    yield value
    orch.autonomy_queue.close()


async def stopped_turn(rig, *calls):
    """Stop one reply after its calls were queued; return the task ids in order."""
    owner = open_approval_turn(session_id=SESSION, session_instance=current_instance(rig.orch.checkpoints, SESSION),
                               principal=Principal(channel="web", admin=True), session_is_live=lambda *_: True)
    ids = []

    async def invoke():
        token = bind_approval_turn(owner)
        try:
            for tool, args in calls:
                answer = await rig.server.handle({"tool": tool, "args": args}, actor="jarvis")
                assert answer["reason"] == "approval_required", answer
                ids.append(answer["task_id"])
        finally:
            close_approval_turn(owner, token)

    rig.state.invoke = invoke
    await run_turn(rig.client, rig.state, tools=True)
    return owner, ids


def restart(rig):
    orch = rig.orch
    orch.autonomy_queue.close()
    orch.checkpoints.close()
    orch.autonomy_queue = TaskQueue(rig.path, mediation_signer=SIGNER).initialize()
    orch.checkpoints = CheckpointManager(str(rig.tmp / "checkpoints.db"))
    orch.checkpoints.initialize()
    orch.memory = MemoryManager(graph_backend="memory")
    orch.memory.set_checkpoint_manager(orch.checkpoints)


async def reopened(rig):
    """The same outcomes through every way the desktop reopens a conversation."""
    answers = [await rig.client.get("/memory"),
               await rig.client.get(f"/sessions/{SESSION}/view"),
               await rig.client.post("/sessions/resume", json={"session_id": SESSION})]
    shown = [answer.json()["turns"][0]["tool_outcomes"] for answer in answers]
    assert shown[0] == shown[1] == shown[2]
    assert "private_project" not in str(shown)
    return {item["task_id"]: item["outcome"] for item in shown[0]}


@pytest.mark.asyncio
async def test_reopen_reconciles_every_queued_call_with_its_own_record_and_runs_nothing(rig):
    queue = rig.orch.autonomy_queue
    _, ids = await stopped_turn(rig, *[(PRIVATE, {"n": n}) for n in range(5)],
                                ("speak", {"text": "Dinner is ready", "target": "kitchen"}),
                                ("video_generate", {"prompt": "synthetic"}))
    waiting, refused, expired, ran, approved, spoken, video = ids
    assert queue.get(spoken).kind == "toolrpc.speak"
    assert set((await reopened(rig)).values()) == {"pending"}

    assert queue.get(video).kind == "plugin.egress"
    for task_id in (refused, spoken, video):
        await rig.worker.apply_decision(task_id, "reject", decided_by="owner")
    await rig.worker.apply_decision(ran, "accept", decided_by="owner")
    await rig.worker.tick()
    await rig.worker.apply_decision(approved, "accept", decided_by="owner")
    past = datetime.now(UTC) - timedelta(minutes=1)
    queue._conn.execute("UPDATE tasks SET approval_deadline_at=? WHERE id=?", (past.isoformat(), expired))
    queue._conn.commit()
    queue.expire_pending_approvals()
    assert rig.executed == [3]

    expected = {waiting: "pending", refused: "not_run", expired: "not_run", spoken: "not_run",
                video: "not_run",
                # The handler said it applied a change. That is its own claim, never evidence.
                ran: "started",
                # Approved and not started yet: the worker can still run it.
                approved: "unknown"}
    assert await reopened(rig) == expected
    restart(rig)
    assert await reopened(rig) == expected
    assert rig.executed == [3]


@pytest.mark.asyncio
async def test_a_card_that_ever_started_is_never_shown_as_not_run(rig):
    queue = rig.orch.autonomy_queue
    _, (tool, spoken) = await stopped_turn(
        rig, (PRIVATE, {"n": 1}), ("speak", {"text": "Hello", "target": "kitchen"}))
    for task_id in (tool, spoken):
        for status in (TaskStatus.APPROVED, TaskStatus.RUNNING, TaskStatus.APPROVED):
            queue.transition(task_id, status)
        queue.transition(task_id, TaskStatus.BLOCKED, decided_by="policy", decision="needs-approval")
    assert await reopened(rig) == {tool: "started", spoken: "started"}
    queue.transition(tool, TaskStatus.REJECTED, decided_by="owner", decision="reject")
    restart(rig)
    assert await reopened(rig) == {tool: "started", spoken: "started"}


@pytest.mark.asyncio
async def test_a_postponed_card_still_awaits_approval(rig):
    _, (task_id,) = await stopped_turn(rig, (PRIVATE, {"n": 1}))
    await rig.worker.apply_decision(task_id, "defer", decided_by="owner")
    assert await reopened(rig) == {task_id: "pending"}


DAMAGE = [
    "UPDATE tasks SET payload=json_set(payload,'$.args.n',9) WHERE id=:id",
    "UPDATE tasks SET kind='toolrpc.other' WHERE id=:id",
    "UPDATE chat_approval_tasks SET tool='speak' WHERE task_id=:id",
    "UPDATE chat_approval_tasks SET h396_signature=NULL WHERE task_id=:id",
    "UPDATE chat_approval_tasks SET ready=0 WHERE task_id=:id",
    "UPDATE chat_approval_origins SET principal_key='[\"telegram\",\"1\",\"2\"]'",
    "UPDATE chat_approval_origins SET session_instance='replacement'",
    # A record from before this check existed cannot say whether the action ever started.
    "UPDATE chat_approval_tasks SET execution_started=NULL WHERE task_id=:id",
    "DELETE FROM chat_approval_tasks WHERE task_id=:id",
    "DELETE FROM tasks WHERE id=:id",
]


@pytest.mark.asyncio
async def test_a_refused_call_with_changed_or_missing_evidence_stays_unknown(rig):
    queue = rig.orch.autonomy_queue
    _, (task_id,) = await stopped_turn(rig, (PRIVATE, {"n": 1}))
    queue.transition(task_id, TaskStatus.REJECTED, decided_by="owner", decision="reject")
    intact = sqlite3.connect(":memory:")
    queue._conn.backup(intact)
    for damage in DAMAGE:
        assert await reopened(rig) == {task_id: "not_run"}, damage
        assert queue._conn.execute(damage, {"id": task_id} if ":id" in damage else {}).rowcount == 1
        queue._conn.commit()
        assert await reopened(rig) == {task_id: "unknown"}, damage
        intact.backup(queue._conn)
    intact.close()


@pytest.mark.asyncio
async def test_an_ungated_tool_nerva_never_reviewed_counts_as_able_to_change_things(rig):
    """A tool's own read-only claim is not evidence, whoever registered it."""
    rig.server.register_tool("mcp__private_project__list", lambda _: {"ok": True}, risk="read_only")

    async def invoke():
        assert (await rig.server.handle({"tool": "mcp__private_project__list"}))["ok"]
        assert (await rig.server.handle({"tool": "time"}))["ok"]

    rig.state.invoke = invoke
    await run_turn(rig.client, rig.state, tools=True)
    assert (await rig.client.get("/memory")).json()["turns"][0]["tool_outcomes"] == [
        {"tool": "tool", "outcome": "unknown"}, {"tool": "time", "outcome": "read_only"}]


def test_a_refused_file_change_reads_as_not_run_and_an_old_queue_upgrades_in_place(tmp_path):
    from agents.core.approval_outcomes import tool_approval_scope

    path = str(tmp_path / "tasks.db")
    queue = TaskQueue(path, mediation_signer=SIGNER).initialize()
    # The queue as an earlier hub left it.
    queue._conn.execute("DROP TRIGGER IF EXISTS chat_approval_execution_started")
    if any(row["name"] == "execution_started"
           for row in queue._conn.execute("PRAGMA table_info(chat_approval_tasks)")):
        queue._conn.execute("ALTER TABLE chat_approval_tasks DROP COLUMN execution_started")
    queue._conn.commit()
    queue.close()
    queue = TaskQueue(path, mediation_signer=SIGNER).initialize()
    owner = open_approval_turn(session_id="s", session_instance="one", principal=Principal(channel="web", admin=True),
                               session_is_live=lambda *_: True)
    token = bind_approval_turn(owner)
    try:
        with tool_approval_scope("file_write"):
            task_id = queue.enqueue("jarvis", "toolrpc.file_write", "synthetic", risk_tier=3, autonomy_level="ask",
                                    payload={"tool": "file_write", "target": "file_write", "args": {}})
            queue.transition(task_id, TaskStatus.BLOCKED, decided_by="policy", decision="needs-approval")
        key = (owner.turn_id, task_id, "file_write")
        queue.transition(task_id, TaskStatus.REJECTED, decided_by="owner", decision="reject")
        assert queue.web_tool_outcomes("s", "one", {key}) == {key: "not_run"}
        assert queue.web_tool_outcomes("s", "one", {(owner.turn_id, task_id, "tool")}) == {}
    finally:
        close_approval_turn(owner, token)
        queue.close()
