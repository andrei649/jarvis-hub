"""DRA-41 — self_evolution.py gets a production caller.

`agents/core/self_evolution.py` (H20.4) shipped a TrajectoryStore + a gated
`propose_optimization`, but nothing in the running hub ever built a store, ever
called it, and no scheduler job ever fired it — so "self-evolution" existed only
in the unit tests. These tests pin the missing seam: trajectories captured from
the data the hub ALREADY records (the learning loop), a proposal that lands in
the real decision inbox, idempotency, and the unattended scheduler job that runs
it with no owner action.

Honesty boundary asserted below: approving the task does NOT hot-swap a live
prompt (agents load SOUL from disk), so the payload must carry the real apply
step. The executor acknowledges acceptance without applying a prompt.
"""
import hashlib
import hmac
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))

from agents.core.autonomy.mediation import DetachedHMACSigner, MonotonicHeadAnchor
from agents.core.autonomy.mediation_head_store import FileMediationHeadStore
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import (
    LEARNING_PROPOSAL_KINDS,
    TaskQueue,
    TaskQueueError,
    TaskStatus,
)
from agents.core.autonomy.task_approval_judge import TaskApprovalJudge
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.kernel import Decision, Verdict
from agents.core.kernel.binding import MediationKernelBridge
from agents.core.learning.evolution import (
    PROMPT_OPTIMIZATION_KIND,
    capture_trajectories,
    propose_prompt_optimizations,
)
from agents.core.learning.loop import LearningLoop


class _Agent:
    def __init__(self, content: str):
        self.soul = {"content": content}


def _loop(tmp_path, ok=3, fail=0):
    loop = LearningLoop(db_path=str(tmp_path / "learn/"))
    for i in range(ok):
        loop.record("ana", f"task {i}", f"answer {i}", success=True, latency=1.0)
    for i in range(fail):
        loop.record("ana", f"bad {i}", "boom", success=False, latency=9.0)
    return loop


def _queue(tmp_path):
    q = TaskQueue(db_path=str(tmp_path / "q.db"))
    q.initialize()
    return q


def _mediated_queue(tmp_path, mode="enforce"):
    signer = DetachedHMACSigner(lambda body: hmac.new(
        b"prompt-evolution-test-key-with-enough-bytes", body, hashlib.sha256
    ).hexdigest())
    head = FileMediationHeadStore(tmp_path / f"{mode}.head.json")
    q = TaskQueue(
        db_path=str(tmp_path / f"{mode}.db"), mediation_mode=mode,
        mediation_signer=signer,
        mediation_head_anchor=MonotonicHeadAnchor(head.read, head.compare_and_swap),
        mediation_scope="global",
    ).initialize()
    return q, signer


def _worker(queue, signer, verdict):
    calls = []

    def authorize(action):
        calls.append(action)
        return Decision(verdict, reason="synthetic decision", tier=0)

    worker = AutonomyWorker(
        queue, policy=AutonomyPolicy(mode="auto"),
        kernel=MediationKernelBridge(authorize) if verdict is not None else None,
        mediation_signer=signer,
    )
    return worker, calls


def test_capture_trajectories_scores_only_successes(tmp_path):
    loop = _loop(tmp_path, ok=3, fail=1)
    store = capture_trajectories(loop, "ana")
    assert store.count("ana") == 3          # the failed turn is not a demo
    assert all(t["score"] > 0 for t in store.best("ana", k=10))


@pytest.mark.asyncio
async def test_prompt_optimization_reaches_decision_inbox(tmp_path):
    loop = _loop(tmp_path, ok=3)
    q = _queue(tmp_path)
    out = await propose_prompt_optimizations(loop, {"ana": _Agent("base prompt")}, q)
    assert len(out) == 1
    tasks = [t for t in q.list(status="proposed") if t.kind == PROMPT_OPTIMIZATION_KIND]
    assert len(tasks) == 1
    task = tasks[0]
    assert task.autonomy_level == "ask" and task.origin == "generated"
    assert task.payload["agent"] == "ana"
    assert "answer 0" in task.payload["proposed_prompt"]
    assert task.payload["requires_approval"] is True
    # the apply step is named honestly — approval alone changes no live prompt
    assert "/api/admin/prompts/ana/commit" in task.payload["expected"]
    # verbatim conversation text must not raise an interrupt
    assert task.attention_mode == "digest"
    # and it is really in the inbox the rest of the product reads
    assert any(t.id == task.id for t in q.pending_decisions())


@pytest.mark.asyncio
async def test_prompt_optimization_is_idempotent(tmp_path):
    loop = _loop(tmp_path, ok=3)
    q = _queue(tmp_path)
    agents = {"ana": _Agent("base prompt")}
    assert len(await propose_prompt_optimizations(loop, agents, q)) == 1
    assert await propose_prompt_optimizations(loop, agents, q) == []
    assert len([t for t in q.list(status="proposed") if t.kind == PROMPT_OPTIMIZATION_KIND]) == 1


@pytest.mark.asyncio
async def test_prompt_proposal_is_complete_or_skipped(tmp_path):
    q = _queue(tmp_path)
    try:
        full = "x" * 4500
        out = await propose_prompt_optimizations(_loop(tmp_path), {"ana": _Agent(full)}, q)
        assert len(out) == 1
        assert q.get(out[0]["task_id"]).payload["proposed_prompt"].startswith(full)

        (tmp_path / "oversized").mkdir()
        oversized = _queue(tmp_path / "oversized")
        try:
            assert await propose_prompt_optimizations(
                _loop(tmp_path / "oversized"), {"ana": _Agent("x" * 70_000)}, oversized
            ) == []
            assert oversized.list(kind=PROMPT_OPTIMIZATION_KIND) == []
        finally:
            oversized.close()
    finally:
        q.close()


@pytest.mark.asyncio
async def test_unreadable_open_proposals_fail_closed(tmp_path, monkeypatch):
    q = _queue(tmp_path)
    try:
        def unreadable(_kind, _agent):
            raise RuntimeError("synthetic queue read failure")

        monkeypatch.setattr(q, "has_open_task", unreadable)
        assert await propose_prompt_optimizations(
            _loop(tmp_path), {"ana": _Agent("base prompt")}, q
        ) == []
        assert q.list(kind=PROMPT_OPTIMIZATION_KIND) == []
    finally:
        q.close()


@pytest.mark.asyncio
async def test_scheduled_off_mode_and_missing_intake(tmp_path, action_kernel_off):
    from agents.core.orchestrator import Orchestrator

    orch = Orchestrator.__new__(Orchestrator)
    orch.learning = _loop(tmp_path)
    orch.agents = {"ana": _Agent("base prompt")}
    assert await orch._run_prompt_evolution() == []
    q, _signer = _mediated_queue(tmp_path, "enforce")
    try:
        orch.autonomy_queue = q
        assert await orch._run_prompt_evolution() == []
        assert q.list(kind=PROMPT_OPTIMIZATION_KIND) == []
    finally:
        q.close()
    (tmp_path / "off").mkdir()
    off = _queue(tmp_path / "off")
    try:
        orch.autonomy_queue = off
        out = await orch._run_prompt_evolution()
        assert len(out) == 1
        assert off.get(out[0]["task_id"]).status == TaskStatus.PROPOSED.value
    finally:
        off.close()


@pytest.mark.parametrize("kind", LEARNING_PROPOSAL_KINDS)
def test_concurrent_learning_proposals_have_one_pending_row(tmp_path, kind):
    q1 = _queue(tmp_path)
    q2 = TaskQueue(db_path=str(tmp_path / "q.db")).initialize()
    barrier = Barrier(2)

    def submit(queue):
        barrier.wait()
        try:
            return queue.enqueue("ana", kind, "Learning proposal", {"agent": "ana"})
        except TaskQueueError:
            return None

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, (q1, q2)))
        assert sum(task_id is not None for task_id in results) == 1
        assert q1.has_open_task(kind, "ana")
        assert len(q1.list(kind=kind)) == 1
    finally:
        q1.close()
        q2.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", [Verdict.GRANT, Verdict.QUEUE])
async def test_scheduled_prompt_evolution_is_governed_and_private(
    tmp_path, monkeypatch, verdict
):
    from agents.core.autonomy.digest import build_morning_brief
    from agents.core.orchestrator import Orchestrator
    from agents.core.scheduler_service import SchedulerService

    monkeypatch.setenv("JARVIS_TESTING", "1")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    q, signer = _mediated_queue(tmp_path)
    try:
        worker, calls = _worker(q, signer, verdict)
        worker._schedule_push = lambda _task: pytest.fail("private proposal scheduled an interrupt")
        judged = []
        judge = TaskApprovalJudge(q)
        judge._judge = SimpleNamespace(status=lambda: SimpleNamespace(configured=True))
        judge._schedule_judge = judged.append
        worker.approval_judge = judge
        jobs = {}
        scheduler = SimpleNamespace(add_job=lambda fn, _trigger, **kw: jobs.update({kw["id"]: fn}))
        orch = Orchestrator.__new__(Orchestrator)
        orch.learning = _loop(tmp_path)
        orch.agents = {"ana": _Agent("base prompt")}
        orch.autonomy_queue = q
        orch.autonomy = worker
        orch.heartbeat_scheduler = SimpleNamespace(scheduler=scheduler)
        orch.config = {"autonomy": {"learning_loop_interval_hours": 168}}
        service = SchedulerService(orch)
        monkeypatch.setattr(service, "_deferred_on_battery", lambda: _false())
        service.schedule_learning_loop()

        out = await jobs["learning-loop-prompt-evolution"]()
        assert len(out) == 1
        task = q.get(out[0]["task_id"])
        assert task.status == TaskStatus.BLOCKED.value
        assert task.attention_mode == "digest"
        assert task.autonomy_level == "ask"
        assert task.mediation_receipt["verdict"] == verdict.value
        assert q.verified_mediation_stats()["authorized_enqueue"] == 1
        assert len(calls) == 1 and calls[0].kind == PROMPT_OPTIMIZATION_KIND
        assert "answer 0" in task.payload["proposed_prompt"]
        assert "answer 0" not in build_morning_brief(q)
        assert judged == []
        assert judge._snapshot(task) is None
        judge.resume_pending()
        assert judged == []
        assert await jobs["learning-loop-prompt-evolution"]() == []
        assert len(q.list(kind=PROMPT_OPTIMIZATION_KIND)) == 1
        q.transition(task.id, TaskStatus.DEFERRED, decided_by="owner", decision="defer")
        assert await jobs["learning-loop-prompt-evolution"]() == []
        q.transition(task.id, TaskStatus.BLOCKED, decided_by="policy", decision="needs-approval")
        assert await jobs["learning-loop-prompt-evolution"]() == []
        q.transition(task.id, TaskStatus.APPROVED, decided_by="owner", decision="accept")
        assert await jobs["learning-loop-prompt-evolution"]() == []
    finally:
        q.close()


async def _false():
    return False


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,verdict", [
    ("enforce", Verdict.DENY), ("enforce", None), ("hold", Verdict.GRANT),
])
async def test_scheduled_prompt_evolution_refuses_without_authority(
    tmp_path, monkeypatch, mode, verdict
):
    from agents.core.orchestrator import Orchestrator

    monkeypatch.setenv("JARVIS_TESTING", "1")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    q, signer = _mediated_queue(tmp_path, mode)
    try:
        worker, calls = _worker(q, signer, verdict)
        orch = Orchestrator.__new__(Orchestrator)
        orch.learning = _loop(tmp_path)
        orch.agents = {"ana": _Agent("base prompt")}
        orch.autonomy_queue = q
        orch.autonomy = worker
        assert await orch._run_prompt_evolution() == []
        assert q.list(kind=PROMPT_OPTIMIZATION_KIND) == []
        assert len(calls) == (1 if mode == "enforce" and verdict is not None else 0)
    finally:
        q.close()


@pytest.mark.asyncio
async def test_approved_learning_proposals_only_acknowledge_manual_action(tmp_path, monkeypatch):
    from agents.core.autonomy_coordinator import AutonomyCoordinator

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    q = _queue(tmp_path)
    try:
        worker = AutonomyWorker(q, policy=AutonomyPolicy(mode="auto"))
        orch = SimpleNamespace(
            autonomy=worker, autonomy_queue=q, agents={}, config={}, plugins={},
            permission_gate=None, get_setting=lambda _key, default=None: default,
            process=lambda *_a, **_kw: pytest.fail("proposal reached the model"),
        )
        executor = AutonomyCoordinator(orch).build_executor()
        worker.executor = executor.execute
        for kind in LEARNING_PROPOSAL_KINDS:
            task_id = q.enqueue("ana", kind, "Learning proposal", {})
            await worker.apply_decision(task_id, "accept", decided_by="owner")
            assert (await worker.tick(task_id=task_id))["done"] == 1
            task = q.get(task_id)
            assert task.status == TaskStatus.DONE.value
            assert task.result["status"] == "noop" and task.result["applied"] is False
            if kind == PROMPT_OPTIMIZATION_KIND:
                assert "commit" in task.result["note"].lower()
            else:
                assert task.result["activated"] is False
            extra = SimpleNamespace(kind=f"{kind}.extra")
            assert (await executor.resolve(extra.kind)(extra))["status"] == "refused"
    finally:
        q.close()


@pytest.mark.asyncio
async def test_skips_agents_without_a_soul_or_enough_trajectories(tmp_path):
    q = _queue(tmp_path)
    thin = _loop(tmp_path, ok=1)
    assert await propose_prompt_optimizations(thin, {"ana": _Agent("base prompt")}, q) == []
    assert await propose_prompt_optimizations(_loop(tmp_path, ok=3), {"ana": _Agent("")}, q) == []
    assert await propose_prompt_optimizations(None, {}, None) == []


def test_orchestrator_and_scheduler_have_a_production_caller():
    """The assertion that actually red-proofs 'no production caller'."""
    from agents.core.orchestrator import Orchestrator
    from agents.core.scheduler_service import SchedulerService

    assert hasattr(Orchestrator, "_run_prompt_evolution")

    class _Sched:
        def __init__(self):
            self.ids = []

        def add_job(self, *a, **kw):
            self.ids.append(kw.get("id"))

    class _Orch:
        heartbeat_scheduler = type("H", (), {"scheduler": _Sched()})()
        config = {"autonomy": {"learning_loop_interval_hours": 168}}

        async def _run_learning_loop(self):
            return []

        async def _run_prompt_evolution(self):
            return []

    orch = _Orch()
    SchedulerService(orch).schedule_learning_loop()
    ids = orch.heartbeat_scheduler.scheduler.ids
    assert "learning-loop-promotions" in ids
    assert "learning-loop-prompt-evolution" in ids


def test_learning_evolve_endpoint():
    from agents import web
    old = web.ADMIN_TOKEN
    web.ADMIN_TOKEN = "test-secret"
    try:
        with TestClient(web.app) as c:
            assert c.post("/api/learning/evolve").status_code == 401   # admin-guarded
            r = c.post("/api/learning/evolve", headers={"X-Admin-Token": "test-secret"})
            assert r.status_code == 200
            body = r.json()
            assert body["ok"] is True and "count" in body and isinstance(body["proposed"], list)
    finally:
        web.ADMIN_TOKEN = old
