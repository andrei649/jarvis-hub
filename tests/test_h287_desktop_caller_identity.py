"""H287 — who asked is carried through an approved desktop or terminal action.

A gated action is proposed by one agent in one turn and run later by the autonomy
worker, in another task and another context. The row the owner approved is what says
who asked: its agent, and the action origin of the turn it was asked in. These tests
follow that identity from the proposal to the Action Kernel decision of each physical
step — through a sub-agent's request as well — and check that a run whose in-flight
identity is not the approved row's is refused before anything is touched.

Real components: the coordinator's own tool wiring, the ToolRPC server, the autonomy
queue and worker, the desktop runtime, the sub-agent manager and the Action Kernel's
own decision. The stand-ins are the desktop driver and the sandbox.
"""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from types import SimpleNamespace

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import pytest  # noqa: E402

from agents.core.action_origin import bind_action_origin, reset_action_origin  # noqa: E402
from agents.core.approval_outcomes import (  # noqa: E402
    bind_approval_turn,
    close_approval_turn,
    open_approval_turn,
)
from agents.core.autonomy.executor import TaskExecutor  # noqa: E402
from agents.core.autonomy.policy import AutonomyPolicy  # noqa: E402
from agents.core.autonomy.queue import TaskQueue  # noqa: E402
from agents.core.autonomy.worker import AutonomyWorker  # noqa: E402
from agents.core.autonomy_coordinator import AutonomyCoordinator  # noqa: E402
from agents.core.capability_actions import PerformContext  # noqa: E402
from agents.core.commands import Principal  # noqa: E402
from agents.core.desktop_drivers import DriverChoice  # noqa: E402
from agents.core.desktop_operator import DesktopActionExecutor  # noqa: E402
from agents.core.kernel import Decision, Verdict, authorize  # noqa: E402
from agents.core.subagents import SubAgentManager  # noqa: E402
from tests.test_cloud_image import cloud  # noqa: E402,F401
from tests.test_cloud_image_tool import tool as image_hub  # noqa: E402,F401
from tests.test_h277_smart_terminal_integration import runtime, use_real_kernel  # noqa: E402,F401
from tests.test_image_mediation_composition import composed as local_image  # noqa: E402,F401

STEPS = [
    {"action": "click", "args": {"name": "Save"}},
    {"action": "type", "args": {"name": "Title", "text": "Ready"}},
]
RAN = [("observe", {}), ("click", {"name": "Save"}), ("type", {"name": "Title", "text": "Ready"})]
DESKTOP_FLAGS = ("JARVIS_DESKTOP_HOST", "JARVIS_DESKTOP_ISOLATED",
                 "JARVIS_UNIFIED_ACTION_API", "JARVIS_ACTION_KERNEL")


class _Driver:
    """A desktop that needs a kernel decision for every step, and records each one."""

    requires_kernel = True

    def __init__(self):
        self.calls = []

    async def perform(self, action, args):
        self.calls.append((action, args))
        if action == "observe":
            return {"ok": True, "source": "accessibility",
                    "elements": [{"name": "Save", "role": "Button", "text": "safe"}]}
        return {"ok": True, "action": action, "element": args.get("name", "")}

    async def close(self):
        return None


class _Audit:
    """An audit sink: what the kernel records about each decision it makes."""

    def __init__(self):
        self.records = []

    def record(self, actor, action, why, metadata=None):
        self.records.append((actor, action, why, metadata or {}))

    def decided_for(self, kind):
        return [meta.get("agent") for actor, action, _why, meta in self.records
                if actor == "kernel" and action == f"authorize:{kind}"]


class _Kernel:
    """The Action Kernel's own decision under the default policy, keeping every action
    it was asked about beside the verdict it gave, and what it wrote to the audit log."""

    def __init__(self):
        self.policy = AutonomyPolicy()
        self.audit = _Audit()
        self.asked = []

    def __call__(self, action, capability=None):
        decision = authorize(action, capability, policy=self.policy, audit=self.audit)
        self.asked.append((action, decision))
        return decision

    def steps(self):
        return [action for action, _ in self.asked if action.kind == "desktop.step"]


@pytest.fixture
def rail(tmp_path, monkeypatch):
    from agents.core.routers import multimodal

    for flag in DESKTOP_FLAGS:
        monkeypatch.setenv(flag, "1")
    driver, kernel = _Driver(), _Kernel()
    # The seam that picks a driver per platform: these tests are about who asked, not
    # about which OS is underneath.
    monkeypatch.setattr(multimodal, "driver_for_host",
                        lambda *a, **k: DriverChoice(True, "test", driver=driver))
    queue = TaskQueue(db_path=str(tmp_path / "autonomy.db")).initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy())
    orch = SimpleNamespace(agents={}, autonomy=worker, autonomy_queue=queue,
                           secret_broker=None, intent_log=None)
    coordinator = AutonomyCoordinator(orch)
    coordinator._wire_agent_tool_runtime(action_kernel=kernel)
    worker.executor = TaskExecutor().register(
        "toolrpc.desktop_run", coordinator._approved_desktop_tool_rpc_execute).execute
    yield SimpleNamespace(queue=queue, worker=worker, orch=orch, coordinator=coordinator,
                          driver=driver, kernel=kernel)
    queue.close()


async def _propose(rail, *, actor, origin=None):
    """One gated ``desktop_run`` proposal, as *actor*, in a turn of the given origin."""
    token = bind_action_origin(origin) if origin else None
    try:
        answer = await rail.orch.tool_rpc.handle(
            {"tool": "desktop_run", "args": {"steps": STEPS}}, actor=actor)
    finally:
        if token is not None:
            reset_action_origin(token)
    assert answer["reason"] == "approval_required", answer
    return answer["task_id"]


async def _approve_and_run(rail, task_id):
    await rail.worker.apply_decision(task_id, "accept", decided_by="owner")
    rail.kernel.asked.clear()
    rail.kernel.audit.records.clear()
    await rail.worker.tick()
    return rail.queue.get(task_id)


# ── the trace: proposal → approved row → each physical step ─────────────────────

async def test_each_step_of_an_approved_desktop_action_is_decided_for_the_agent_that_asked(rail):
    task_id = await _propose(rail, actor="friday")
    assert rail.queue.get(task_id).agent == "friday"

    done = await _approve_and_run(rail, task_id)

    assert done.status == "done" and done.result["status"] == "ok", done.result
    steps = rail.kernel.steps()
    assert [step.payload["action"] for step in steps] == ["observe", "click", "type"]
    # The kernel's audit entry for each step names the agent that asked…
    assert rail.kernel.audit.decided_for("desktop.step") == ["friday"] * 3
    # …as does every action the kernel was asked about: the approved call's own
    # re-check and each step name one and the same agent.
    assert [step.agent for step in steps] == ["friday"] * 3
    assert {action.agent for action, _ in rail.kernel.asked} == {"friday"}
    assert rail.driver.calls == RAN


async def test_the_origin_of_the_asking_turn_reaches_each_desktop_step(rail):
    """A request made in a turn that read untrusted content keeps that provenance when
    it runs later, in the worker's own clean context."""
    task_id = await _propose(rail, actor="friday", origin="external")
    assert rail.queue.get(task_id).origin == "external"

    done = await _approve_and_run(rail, task_id)

    steps = [(action, decision) for action, decision in rail.kernel.asked
             if action.kind == "desktop.step"]
    assert [action.origin for action, _ in steps] == ["external"] * 3
    # The kernel is told the truth, so it holds even the read-only look for the owner…
    look, verdict = steps[0]
    assert look.payload["action"] == "observe" and verdict.verdict is Verdict.QUEUE
    assert "untrusted origin 'external'" in verdict.reason
    # …and the owner approved these exact steps, so they still run.
    assert done.status == "done" and done.result["status"] == "ok", done.result
    assert rail.driver.calls == RAN


async def test_a_sub_agents_desktop_request_is_traced_from_the_card_to_each_step(rail, tmp_path):
    asked = {}

    async def child(task, session_id, agent):
        asked["answer"] = await rail.orch.tool_rpc.handle(
            {"tool": "desktop_run", "args": {"steps": STEPS}}, actor=agent)
        return {"output": "asked"}

    manager = SubAgentManager(
        runner=child, cost_probe=dict, persist=False, halt_probe=lambda: None,
        pause_path=tmp_path / "SPAWN_PAUSED", state_dir=tmp_path / "subagents")
    # The parent's turn came in on an outside channel; its child inherits that.
    token = bind_action_origin("inbound")
    try:
        spawned = await manager.spawn("Save the open document", agent="friday", parent="friday")
    finally:
        reset_action_origin(token)
    assert spawned["ok"] is True, spawned
    task_id = asked["answer"]["task_id"]

    card = rail.queue.get(task_id)
    who = rail.queue.ask_context(task_id)["delegated"]
    assert who["spawn_id"] == spawned["id"] and who["parent"] == "friday"
    assert (card.agent, card.origin) == ("friday", "inbound")
    assert card.title.endswith(f"asked by sub-agent {spawned['id']} of friday: Save the open document")

    done = await _approve_and_run(rail, task_id)

    assert done.status == "done" and done.result["status"] == "ok", done.result
    assert [(step.agent, step.origin) for step in rail.kernel.steps()] == [("friday", "inbound")] * 3


async def test_a_desktop_executor_acts_only_for_the_requester_it_was_built_for(monkeypatch):
    for flag in DESKTOP_FLAGS:
        monkeypatch.setenv(flag, "1")
    decided = []

    def authorizer(action, capability=None):
        decided.append((action.agent, action.origin))
        return Decision(Verdict.GRANT, reason="allowed", tier=1)

    look = {"action": "observe", "args": {}}
    driver = _Driver()
    bound = DesktopActionExecutor(driver, authorizer=authorizer,
                                  context=PerformContext(agent="friday", origin="inbound"))
    assert (await bound.perform(look)).status == "completed"
    # The same requester named explicitly, with a title of its own, is still that requester.
    same = PerformContext(agent="friday", origin="inbound", title="look first")
    assert (await bound.perform(look, same)).status == "completed"
    # Another agent, or the same agent claiming a cleaner origin, is refused before the
    # kernel is asked and before the desktop is touched.
    for other in (PerformContext(agent="pepper", origin="inbound"), PerformContext(agent="friday")):
        refused = await bound.perform(look, other)
        assert (refused.status, refused.reason, refused.stage) == (
            "refused", "desktop_identity_mismatch", "gate")
    assert driver.calls == [("observe", {})] * 2
    # No requester named: the default identity, as before (the read-only route), and an
    # explicit context is taken as given.
    unbound = DesktopActionExecutor(_Driver(), authorizer=authorizer)
    await unbound.perform(look)
    await unbound.perform(look, PerformContext(agent="pepper"))

    assert decided == [("friday", "inbound")] * 2 + [("jarvis", "generated"), ("pepper", "generated")]


# ── the refusal: an in-flight identity that is not the approved row's ───────────

@pytest.mark.parametrize("claimed", [{"agent": "ultron"}, {"origin": "generated"}],
                         ids=["another-agent", "a-cleaner-origin"])
async def test_an_approved_desktop_action_run_under_another_identity_is_refused(rail, claimed):
    task_id = await _propose(rail, actor="friday", origin="external")
    execute = rail.coordinator._approved_desktop_tool_rpc_execute

    async def under_another_identity(task):
        return await execute(dataclasses.replace(task, **claimed))

    rail.worker.executor = TaskExecutor().register(
        "toolrpc.desktop_run", under_another_identity).execute

    refused = await _approve_and_run(rail, task_id)

    assert refused.result.get("reason") == "desktop_identity_mismatch", refused.result
    assert refused.result["status"] == "failed"
    # Refused before the desktop was observed, and before any step asked the kernel.
    assert rail.driver.calls == []
    assert rail.kernel.steps() == []
    # The row itself still says who asked.
    assert (refused.agent, refused.origin) == ("friday", "external")


# ── a delegated request, on every rail that takes its own kernel decision ───────

async def _delegated(tmp_path, ask, *, agent="pepper", parent="friday", origin="inbound"):
    """What *ask* answers inside a real sub-agent *parent* started in a turn of *origin*."""
    answers = {}

    async def child(task, session_id, agent):
        answers["it"] = await ask(agent)
        return {"output": "asked"}

    manager = SubAgentManager(
        runner=child, cost_probe=dict, persist=False, halt_probe=lambda: None,
        pause_path=tmp_path / "SPAWN_PAUSED", state_dir=tmp_path / "subagents")
    token = bind_action_origin(origin)
    try:
        spawned = await manager.spawn("Tidy the notes", agent=agent, parent=parent)
    finally:
        reset_action_origin(token)
    assert spawned["ok"] is True, spawned
    return spawned["id"], answers["it"]


async def _delegated_terminal(runtime, tmp_path, *, origin="generated"):  # noqa: F811
    """A command a sub-agent asked for, in the owner's chat, on the real kernel."""
    queue, _worker, orch, _sandbox, _seen = runtime
    orch.intent_log = _Audit()
    use_real_kernel(runtime)
    turn = open_approval_turn(session_id="s", session_instance="i", principal=Principal(channel="web", admin=True),
                              session_is_live=lambda *_: True)
    token = bind_approval_turn(turn)
    try:
        spawn, answer = await _delegated(tmp_path, lambda agent: orch.tool_rpc.handle(
            {"tool": "terminal_run", "args": {"target": "isolated-sandbox", "command": "printf hello"}}, actor=agent), origin=origin)
    finally:
        close_approval_turn(turn, token)
    assert answer["reason"] == "approval_required", answer
    return spawn, queue.get(answer["task_id"])


async def test_a_sub_agents_command_is_traced_from_the_owners_chat_to_the_process(runtime, tmp_path):  # noqa: F811
    queue, worker, orch, sandbox, _seen = runtime
    spawn, card = await _delegated_terminal(runtime, tmp_path)
    # The card names the child that asked and the agent it works for.
    assert (card.agent, card.origin) == ("pepper", "generated")
    assert card.title.endswith(f"asked by sub-agent {spawn} of friday: Tidy the notes")
    who = queue.ask_context(card.id)["delegated"]
    assert (who["spawn_id"], who["parent"]) == (spawn, "friday")
    # It belongs to the conversation and the person the parent's turn was opened for.
    asked_in = queue._conn.execute(
        "SELECT o.session_id, o.session_instance, o.principal_key FROM chat_approval_tasks t"
        " JOIN chat_approval_origins o ON o.origin_id=t.origin_id WHERE t.task_id=?", (card.id,)).fetchone()
    assert tuple(asked_in) == ("s", "i", '["web-owner"]')

    await worker.apply_decision(card.id, "accept", "user")
    orch.intent_log.records.clear()
    await worker.tick()

    done = queue.get(card.id)
    assert done.result["status"] == "ok", done.result
    assert sandbox.commands == ["printf hello"]
    assert orch.intent_log.decided_for("terminal.exec") == ["pepper"]


async def test_a_sub_agent_does_not_launder_where_the_turn_came_from(runtime, tmp_path):  # noqa: F811
    """A child of a turn that came from outside asks as that turn. The kernel does not take the
    owner's approval of a terminal command from outside as leave to run it, asked directly or
    through a child, and the child does not change that."""
    queue, worker, orch, sandbox, _seen = runtime
    _spawn, card = await _delegated_terminal(runtime, tmp_path, origin="inbound")
    assert (card.agent, card.origin, card.payload["tainted"]) == ("pepper", "inbound", True)
    await worker.apply_decision(card.id, "accept", "user")
    await worker.tick()
    assert queue.get(card.id).result["reason"] == "kernel_queued" and sandbox.commands == []


@pytest.mark.parametrize("claimed", [{"agent": "friday"}, {"agent": "jarvis"}, {"origin": "external"},
                                     {"title": "Tool 'terminal_run' via RPC"}],
                         ids=["its-parent", "another-agent", "another-origin", "no-longer-delegated"])
async def test_a_delegated_command_run_under_another_identity_is_refused(runtime, tmp_path, claimed):  # noqa: F811
    queue, worker, orch, sandbox, _seen = runtime
    _spawn, card = await _delegated_terminal(runtime, tmp_path)
    execute = orch._test_coordinator._approved_desktop_tool_rpc_execute

    async def under_another_identity(task):
        return await execute(dataclasses.replace(task, **claimed))

    worker.executor = TaskExecutor().register("toolrpc.terminal_run", under_another_identity).execute
    await worker.apply_decision(card.id, "accept", "user")
    orch.intent_log.records.clear()
    await worker.tick()

    refused = queue.get(card.id)
    assert refused.result.get("reason") == "terminal_request_changed", refused.result
    assert sandbox.commands == [] and orch.intent_log.decided_for("terminal.exec") == []
    assert (refused.agent, refused.title) == (card.agent, card.title)


@pytest.mark.parametrize("claimed", [{"agent": "friday"}, {"origin": "generated"}], ids=["its-parent", "a-cleaner-origin"])
async def test_a_delegated_desktop_run_under_another_identity_is_refused(rail, tmp_path, claimed):
    _spawn, answer = await _delegated(tmp_path, lambda agent: rail.orch.tool_rpc.handle(
        {"tool": "desktop_run", "args": {"steps": STEPS}}, actor=agent))
    execute = rail.coordinator._approved_desktop_tool_rpc_execute

    async def under_another_identity(task):
        return await execute(dataclasses.replace(task, **claimed))

    rail.worker.executor = TaskExecutor().register("toolrpc.desktop_run", under_another_identity).execute
    refused = await _approve_and_run(rail, answer["task_id"])
    assert refused.result.get("reason") == "desktop_identity_mismatch", refused.result
    assert rail.driver.calls == [] and rail.kernel.steps() == []


async def test_a_sentence_a_sub_agent_wants_said_reaches_the_owner_with_its_name(runtime, tmp_path, monkeypatch):  # noqa: F811
    from agents.core.media_director import DeviceRegistry, MediaDevice, MediaDirector, SessionBoard
    from agents.core.routers import media_director
    from agents.core.voice import speak_tool

    for name in ("MEDIA_DIRECTOR", "UNIFIED_ACTION_API"):
        monkeypatch.setenv(f"JARVIS_{name}", "1")
    monkeypatch.setattr(speak_tool, "tts_installed", lambda: True)
    devices = DeviceRegistry(path=None)
    devices.register(MediaDevice(id="speaker-kitchen", name="Kitchen", kind="speaker", room="kitchen",
                                 supports=("announce", "play"), room_default=True))
    monkeypatch.setattr(media_director, "_director", MediaDirector(
        registry=devices, sessions=SessionBoard(path=None), drivers={"speaker": object()},
        local_roots=(tmp_path,), presence=lambda: None, presence_room="kitchen"))
    queue, _worker, orch, _sandbox, _seen = runtime
    use_real_kernel(runtime)
    spawn, answer = await _delegated(tmp_path, lambda agent: orch.tool_rpc.handle(
        {"tool": "speak", "args": {"text": "Dinner is ready", "target": "kitchen"}}, actor=agent))
    assert answer["reason"] == "approval_required", answer
    card = queue.get(answer["task_id"])
    assert card.agent == "pepper" and "say aloud on speaker-kitchen" in card.title
    assert card.title.count(f"asked by sub-agent {spawn} of friday: Tidy the notes") == 1


@pytest.mark.parametrize(("tool", "args"), [
    ("file_write", {"path": "notes/a.md", "content": "synthetic"}),
    ("image_generate", {"cloud": True, "prompt": "blue square", "backend": "openai", "quality": "low"}),
])
async def test_the_other_tools_a_sub_agent_asks_for_reach_the_owner_with_its_name(
        cloud, tmp_path, monkeypatch, request, tool, args):  # noqa: F811
    monkeypatch.setenv("JARVIS_FILE_TOOLS", "1")
    for name in ("JARVIS_FILE_ROOTS", "JARVIS_FILE_WRITE_ROOTS"):
        monkeypatch.setenv(name, str(tmp_path))
    image_hub = request.getfixturevalue("image_hub")  # noqa: F811 — built once the file tools are on
    (tmp_path / "notes").mkdir()
    if "path" in args:
        args = {**args, "path": str(tmp_path / args["path"])}
    spawn, answer = await _delegated(tmp_path, lambda agent: image_hub.server.handle(
        {"tool": tool, "args": args}, actor=agent))
    assert answer["reason"] == "approval_required", answer
    card = cloud.queue.get(answer["task_id"])
    assert card.agent == "pepper"
    assert card.title.count(f"asked by sub-agent {spawn} of friday: Tidy the notes") == 1


async def test_a_local_image_a_sub_agent_asks_for_reaches_the_owner_with_its_name(local_image, tmp_path):  # noqa: F811
    spawn, answer = await _delegated(tmp_path, lambda agent: local_image.orch.tool_rpc.handle(
        {"tool": "image_generate", "args": {"prompt": "blue boat"}}, actor=agent))
    assert answer["reason"] == "approval_required", answer
    card = local_image.queue.get(answer["task_id"])
    assert card.agent == "pepper"
    assert card.title.count(f"asked by sub-agent {spawn} of friday: Tidy the notes") == 1


# ── the terminal rail already holds both; these pin it on the real kernel ───────

async def _approved_terminal(runtime, *, claimed=None):  # noqa: F811
    """A terminal command asked by ``friday`` and accepted by the owner, on the real
    kernel; ``claimed`` hands the worker's task to the executor under another identity."""
    queue, worker, orch, sandbox, _seen = runtime
    orch.intent_log = audit = _Audit()
    use_real_kernel(runtime)
    answer = await orch.tool_rpc.handle({"tool": "terminal_run", "args": {
        "target": "isolated-sandbox", "command": "printf hello",
    }}, actor="friday")
    task_id = answer["task_id"]
    asked = queue.get(task_id)
    assert (asked.agent, asked.origin) == ("friday", "generated")
    if claimed is not None:
        execute = orch._test_coordinator._approved_desktop_tool_rpc_execute

        async def under_another_identity(task):
            return await execute(dataclasses.replace(task, **claimed))

        worker.executor = TaskExecutor().register(
            "toolrpc.terminal_run", under_another_identity).execute
    await worker.apply_decision(task_id, "accept", "user")
    audit.records.clear()
    await worker.tick()
    return queue.get(task_id), sandbox, audit


async def test_an_approved_terminal_action_is_decided_for_the_agent_that_asked(runtime):  # noqa: F811
    done, sandbox, audit = await _approved_terminal(runtime)

    assert done.result["status"] == "ok", done.result
    assert sandbox.commands == ["printf hello"]
    assert audit.decided_for("terminal.exec") == ["friday"]


@pytest.mark.parametrize("claimed", [{"agent": "jarvis"}, {"origin": "external"}],
                         ids=["another-agent", "another-origin"])
async def test_an_approved_terminal_action_run_under_another_identity_is_refused(
        runtime, claimed):  # noqa: F811
    refused, sandbox, audit = await _approved_terminal(runtime, claimed=claimed)

    assert refused.result.get("reason") == "terminal_request_changed", refused.result
    assert sandbox.commands == []
    assert audit.decided_for("terminal.exec") == []
    assert (refused.agent, refused.origin) == ("friday", "generated")
