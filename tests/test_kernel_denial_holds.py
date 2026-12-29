"""What the Action Kernel denies is no task, and whoever asked hears why.

The setting of the dogfood weeks: ``JARVIS_ACTION_KERNEL=1`` and task mediation off. The
kernel is the one the hub binds, with its emergency stop and loop breaker; queue, policy and
worker are the hub's own. ``test_action_auth_matrix`` proves the denial for every kernel kind;
these tests follow it to the producers and to the words a person reads.
"""

from __future__ import annotations

import hashlib
import hmac
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core.autonomy import goal_contract, irreversible
from agents.core.autonomy.mediation import DetachedHMACSigner
from agents.core.autonomy.observer import ProactiveObserver, Signal
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import KernelRefused, TaskQueue
from agents.core.autonomy.watchers import EventWatcher
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.kernel.binding import make_action_kernel
from agents.core.kernel.budget import LoopDetector
from agents.core.kernel.metrics import KERNEL_METRICS
from agents.core.permission_ledger import PermissionLedger, PermissionRequestError
from agents.core.security.capability import KillSwitch
from agents.core.tool_rpc import ToolRPCServer
from tests.test_h676_unattended_approvals import _runner, store  # noqa: F401 — fixture

pytestmark = pytest.mark.asyncio
ADMIN = {"X-Admin-Token": "adm-denials"}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    from agents import web

    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.delenv("JARVIS_TASK_MEDIATION", raising=False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    KERNEL_METRICS.reset()
    ran = []

    async def execute(task):
        ran.append(task.title)
        return {"status": "ok"}

    queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()
    stop, breaker = KillSwitch(path=tmp_path / "kill.json"), LoopDetector()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(mode="auto"), executor=execute, kill_switch=stop)
    orch = SimpleNamespace(autonomy=worker, autonomy_queue=queue, kill_switch=stop, loop_detector=breaker,
                           audit=None, get_setting=lambda _key, default=None: default)
    worker.bind_mediation(make_action_kernel(orch, loop_detector=breaker), DetachedHMACSigner(
        lambda data: hmac.new(b"k" * 32, data, hashlib.sha256).hexdigest()))
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    monkeypatch.setattr(web, "orch", orch)
    yield SimpleNamespace(orch=orch, worker=worker, queue=queue, stop=stop, breaker=breaker, ran=ran,
                          client=TestClient(web.app))
    KERNEL_METRICS.reset()
    queue.close()


def _delete(hub, name):
    return irreversible.enqueue(hub.orch, "files.delete", title=f"Delete {name}",
                                payload={"path": name}, preview={"action": "delete"})


async def test_after_the_breaker_opens_no_later_request_runs_and_a_reset_lets_the_next_through(hub):
    answers = [_delete(hub, f"{n}.txt") for n in range(11)]
    assert ["pending" in answer for answer in answers] == [True] * 10 + [False]
    assert answers[-1]["refused"] == "approval_queue_refused"
    assert "loop circuit breaker tripped" in answers[-1]["detail"] and "Trust, Loop Breaker" in answers[-1]["detail"]

    note = {"agent": "jarvis", "kind": "note", "title": "A later note", "payload": {"text": "x"}, "origin": "manual"}
    refused = hub.client.post("/autonomy/tasks", headers=ADMIN, json=note)
    assert refused.status_code == 403 and "Trust, Loop Breaker" in refused.json()["error"], refused.text

    for task in hub.queue.list(status="blocked"):
        await hub.worker.apply_decision(task.id, "accept", decided_by="admin")
    await hub.worker.tick(limit=50)
    assert sorted(hub.ran) == sorted(f"Delete {n}.txt" for n in range(10))
    assert KERNEL_METRICS.snapshot()["ungoverned_by_kind"] == {}

    # The way out the refusal names.
    assert hub.client.post("/api/security/loop-breaker/reset", headers=ADMIN).json()["was_tripped"] is True
    assert hub.client.post("/autonomy/tasks", headers=ADMIN, json=note).status_code == 200


async def test_a_scheduled_job_whose_task_is_denied_fails_and_says_why(hub, store):  # noqa: F811
    runner = _runner(store)
    runner.bind_task_intake(submit=hub.worker.govern_enqueue)
    job = runner.create(name="nightly", schedule_text="every day at 23",
                        action={"type": "task", "kind": "note", "title": "t", "payload": {}, "risk_tier": 0})
    hub.stop.engage("global", reason="check")
    run = await runner.fire(job.id)
    assert run.status == "failed" and "kill-switch engaged" in run.summary and "Trust, Emergency stop" in run.summary
    assert hub.queue.list() == []


async def test_a_denied_scheduled_script_ends_its_attempt_so_the_next_run_starts_afresh(
        hub, store, tmp_path, monkeypatch):  # noqa: F811
    from agents.core.autonomy_coordinator import AutonomyCoordinator

    for flag in ("JARVIS_TERMINAL_TARGETS", "JARVIS_TERMINAL_LOCAL_HOST"):
        monkeypatch.setenv(flag, "1")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "watch.py").write_text("print('ready')\n", encoding="utf-8")
    runner = _runner(store)
    runner.bind_scripts(submit=AutonomyCoordinator(hub.orch)._submit_job_script, get=hub.queue.get,
                        find=lambda origin: hub.queue.list(origin=origin, limit=2))
    script = runner.create(name="script", schedule_text="every day at 23",
                           options={"script": "watch.py", "no_agent": True},
                           action={"type": "ask", "prompt": "", "deliver": False})
    hub.stop.engage("global", reason="check")
    run = await runner.fire(script.id)
    assert run.status == "failed" and "kill-switch engaged" in run.summary, run
    hub.stop.disengage("global")
    again = await runner.fire(script.id)
    assert again.status != "failed" and [task.kind for task in hub.queue.list()] == ["toolrpc.terminal_run"], again


@pytest.mark.parametrize("stopped", [True, False])
async def test_the_learning_jobs_ask_the_kernel_and_a_whole_roster_is_one_request(hub, tmp_path, stopped):
    """``agent_promotion`` and ``prompt_optimization`` from the two jobs that make them."""
    from agents.core.learning.loop import LearningLoop
    from agents.core.orchestrator import Orchestrator

    names = [f"agent{n:02d}" for n in range(12)]
    learning = LearningLoop(db_path=str(tmp_path / "learn/"))
    for name in names:
        for n in range(3):
            learning.record(name, f"task {n}", f"answer {n}", success=True, latency=1.0)
    learning.suggest_promotions = lambda active_ids: [
        {"bench_agent": f"bench-{name}", "source_agent": "jarvis", "count": 60, "threshold": 50} for name in names]
    orch = Orchestrator.__new__(Orchestrator)
    orch.learning, orch.autonomy, orch.autonomy_queue = learning, hub.worker, hub.queue
    orch.agents = {name: SimpleNamespace(soul={"content": "base prompt"}) for name in names}
    if stopped:
        hub.stop.engage("global", reason="check")

    made = [*await orch._run_learning_loop(), *await orch._run_prompt_evolution()]

    cards = hub.queue.list(limit=100)
    assert len(made) == len(cards) == (0 if stopped else 24)
    assert {card.status for card in cards} <= {"blocked"} and hub.breaker.tripped is False
    counted = KERNEL_METRICS.snapshot()["by_kind"]
    for kind in ("agent_promotion", "prompt_optimization"):
        assert counted[kind]["deny"] == (12 if stopped else 0) and sum(counted[kind].values()) == 12


async def test_one_sample_that_finds_many_problems_does_not_open_the_loop_breaker(hub):
    signals = [Signal(f"service.{n}", healthy=False, detail=f"service {n} is down") for n in range(14)]

    async def events():
        return [Signal(f"event.{n}", healthy=False, detail=f"event {n}") for n in range(14)]

    assert (await ProactiveObserver(hub.worker, [lambda: signals]).observe())["submitted"] == 14
    assert (await EventWatcher(hub.worker, [events]).observe())["submitted"] == 14
    assert hub.breaker.tripped is False
    # The breaker still counts samples: a producer that never stops is refused.
    for _ in range(11):
        last = await ProactiveObserver(hub.worker, [lambda: signals]).observe()
    assert hub.breaker.tripped is True and last["submitted"] == 0


async def _broken(*_args, **_kwargs):
    raise AssertionError("a denied tool ran")


def _image_tool(server, runtime):
    from agents.core.image_tool_dispatcher import ImageToolDispatcher

    made = ImageToolDispatcher(SimpleNamespace(), cloud_runtime=lambda: runtime, approved_task=lambda: None)
    server.register_tool("probe", _broken, gated=True, gated_intake=made.intake, trusted_execution=True)
    return {"cloud": True, "prompt": "a boat"}


def _video_tool(server, runtime):
    from agents.core.creative.video_generation import VideoToolDispatcher

    made = VideoToolDispatcher(lambda: runtime, approved_task=lambda: None)
    server.register_tool("probe", _broken, gated=True, gated_intake=made.intake, trusted_execution=True)
    return {"prompt": "a boat"}


def _plain_tool(server, _runtime):
    server.register_tool("probe", _broken, gated=True)
    return {}


@pytest.mark.parametrize("register", [_plain_tool, _image_tool, _video_tool])
async def test_a_denied_tool_call_answers_with_the_kernels_reason(hub, register):
    runtime = SimpleNamespace(submit=lambda *_a, actor, **_k: hub.worker.govern_enqueue(
        actor, "plugin.egress", "Paid picture", {"plugin": "x"}, risk_tier=3))
    server = ToolRPCServer(enqueue=hub.worker.govern_enqueue)
    args = register(server, runtime)
    hub.stop.engage("global", reason="check")
    answer = await server.handle({"tool": "probe", "args": args})
    assert answer["reason"] == "kernel_denied" and "kill-switch engaged" in answer["detail"], answer
    assert hub.queue.list() == []


async def test_a_denied_picture_asked_for_on_the_page_answers_with_the_kernels_reason(hub, monkeypatch):
    from agents import web

    monkeypatch.setattr(web, "USER_TOKEN", "usr-denials")
    hub.orch.cloud_images = SimpleNamespace(submit=lambda *_a: hub.worker.govern_enqueue(
        "jarvis", "plugin.egress", "Paid picture", {"plugin": "x"}, risk_tier=3))
    hub.stop.engage("global", reason="check")
    answer = hub.client.post("/api/media/generate", headers=ADMIN,
                             json={"kind": "image", "prompt": "a boat", "cloud": True})
    assert answer.status_code == 422 and "kill-switch engaged" in answer.json()["detail"], answer.text


async def test_a_goal_and_a_permission_refused_only_by_the_loop_breaker_keep_their_named_error(hub, tmp_path):
    """Their own kernel check does not hold the breaker; the intake's does."""
    for _ in range(12):
        hub.breaker.record("runaway")
    draft = goal_contract.GoalDraft(
        title="Prepare the brief", scope_kinds=("research",), budget=goal_contract.Budget(max_steps=5),
        deadline_at=1e12, stop_conditions=("the source goes stale",),
        checks=(goal_contract.SuccessCheck(id="brief", describe="the brief exists"),))
    with pytest.raises(goal_contract.GoalContractError, match="kernel_denied:loop circuit breaker"):
        goal_contract.propose(draft, hub.worker.govern_enqueue, authorizer=make_action_kernel(hub.orch), now=0.0)
    ledger = PermissionLedger(tmp_path / "permissions.db", enabled=True, secret_store=SimpleNamespace())
    try:
        with pytest.raises(PermissionRequestError, match="kernel_denied:loop circuit breaker"):
            ledger.request("site", "example.com", "once", "browser", hub.worker.govern_enqueue)
    finally:
        ledger.close()
    assert hub.queue.list() == []


async def test_a_denied_memory_removal_names_the_stop_and_the_way_out(hub):
    from agents.core.memory import removal
    from agents.core.memory.decay import DecayMemory

    hub.orch.decay = DecayMemory(path=None)
    hub.orch.decay.add("old")
    _, plan = await removal.request(hub.orch, "old", None)
    for _ in range(12):
        hub.breaker.record("runaway")
    code, answer = await removal.request(hub.orch, "old", plan["review"])     # only the intake holds the breaker
    assert code == 503 and "loop circuit breaker" in answer["error"] and "Trust, Loop Breaker" in answer["error"]
    hub.stop.engage("global", reason="check")
    code, answer = await removal.request(hub.orch, "old", plan["review"])
    assert code == 403 and "kill-switch engaged" in answer["error"] and "Trust, Emergency stop" in answer["error"]
    assert hub.queue.list() == [] and hub.orch.decay.ranking()


async def test_a_kernel_that_fails_to_answer_stores_nothing(hub):
    def failing(_action):
        raise RuntimeError("no answer")

    hub.worker.bind_mediation(failing, None)
    with pytest.raises(KernelRefused, match="could not decide"):
        hub.worker.govern_enqueue("jarvis", "note", "A note", {})
    with pytest.raises(KernelRefused, match="could not decide"):
        await hub.worker.submit("jarvis", "note", "A note", {})
    assert hub.queue.list() == []


async def test_an_overnight_run_that_is_denied_stops_and_its_record_says_why(hub, tmp_path):
    from agents.core.autonomy.company_supervisor import CompanySupervisor
    from agents.core.autonomy.work_runs import WorkRunLedger
    from tests import test_company_supervisor as company

    ledger = WorkRunLedger(str(tmp_path / "runs.db"), clock=company._Clock())
    run = ledger.open_run(company._goal())
    hub.stop.engage("global", reason="check")
    supervisor = CompanySupervisor(ledger, enqueue=hub.worker.govern_enqueue,
                                   plan_next=lambda _context: company._action(), config=company.ON)
    results = [await supervisor.tick(run.id) for _ in range(3)]
    assert results[-1].outcome == "stopped" and "kill-switch engaged" in results[-1].detail
    assert hub.queue.list() == []
    ledger.close()


async def test_with_the_kernel_off_nothing_changes(hub, monkeypatch):
    monkeypatch.delenv("JARVIS_ACTION_KERNEL")
    for n in range(12):
        assert "pending" in _delete(hub, f"{n}.txt")
    assert (await hub.worker.submit("jarvis", "note", "A note", {})).status in {"approved", "blocked"}
    assert KERNEL_METRICS.snapshot()["total"] == 0
