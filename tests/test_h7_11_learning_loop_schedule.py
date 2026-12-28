"""Tests for H7.11 — Learning-loop activation (scheduled promotions → inbox)."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))

from agents.core.learning.loop import LearningLoop
from agents.core.learning.scheduler import propose_promotions, PROMOTION_KIND
from agents.core.autonomy.queue import TaskQueue, TaskStatus
from agents.core.autonomy.task_approval_judge import TaskApprovalJudge
from agents.core.kernel import Verdict
from tests.test_self_evolution_wiring import _mediated_queue, _worker


def _loop_with_traffic(tmp_path, count=3):
    loop = LearningLoop(db_path=str(tmp_path / "learn/"))
    loop.set_promotion_rules({"bench1": {"source": "gecko", "threshold": 2, "window_days": 30}})
    for _ in range(count):
        loop.record("gecko", "task", "resp", success=True, latency=0.1)
    return loop


def _queue(tmp_path):
    q = TaskQueue(db_path=str(tmp_path / "q.db"))
    q.initialize()
    return q


# ── proposal enqueueing ──────────────────────────────────────────────────────

def test_proposes_promotion_into_queue(tmp_path):
    loop = _loop_with_traffic(tmp_path)
    q = _queue(tmp_path)
    enqueued = propose_promotions(loop, q, active_ids=[])
    assert len(enqueued) == 1
    p = enqueued[0]
    assert p["bench_agent"] == "bench1" and p["source_agent"] == "gecko"
    # task landed in the decision inbox, gated + reversible
    tasks = q.list(status="proposed")
    task = [t for t in tasks if t.kind == PROMOTION_KIND][0]
    assert task.autonomy_level == "ask" and task.origin == "generated"
    assert task.payload["bench_agent"] == "bench1"
    assert task.attention_mode == "interrupt"


@pytest.mark.asyncio
async def test_scheduled_promotion_uses_signed_private_review_only_intake(tmp_path, monkeypatch):
    from agents.core.orchestrator import Orchestrator
    from agents.core.scheduler_service import SchedulerService

    monkeypatch.setenv("JARVIS_TESTING", "1")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    q, signer = _mediated_queue(tmp_path)
    try:
        worker, calls = _worker(q, signer, Verdict.GRANT)
        worker._schedule_push = lambda _task: pytest.fail("promotion scheduled an interrupt")
        judged = []
        judge = TaskApprovalJudge(q)
        judge._judge = SimpleNamespace(status=lambda: SimpleNamespace(configured=True))
        judge._schedule_judge = judged.append
        worker.approval_judge = judge
        jobs = {}
        scheduler = SimpleNamespace(add_job=lambda fn, _trigger, **kw: jobs.update({kw["id"]: fn}))
        orch = Orchestrator.__new__(Orchestrator)
        orch.learning = _loop_with_traffic(tmp_path)
        orch.agents = {}
        orch.autonomy_queue = q
        orch.autonomy = worker
        orch.heartbeat_scheduler = SimpleNamespace(scheduler=scheduler)
        orch.config = {"autonomy": {"learning_loop_interval_hours": 168}}
        service = SchedulerService(orch)
        monkeypatch.setattr(service, "_deferred_on_battery", lambda: _false())
        service.schedule_learning_loop()

        out = await jobs["learning-loop-promotions"]()
        assert len(out) == 1
        task = q.get(out[0]["task_id"])
        assert task.status == TaskStatus.BLOCKED.value
        assert task.autonomy_level == "ask" and task.attention_mode == "digest"
        assert task.mediation_receipt["verdict"] == "grant"
        assert len(calls) == 1 and calls[0].kind == PROMOTION_KIND
        assert "promote" in task.payload["expected"].lower()
        assert judged == [] and judge._snapshot(task) is None
        judge.resume_pending()
        assert judged == []
        assert await jobs["learning-loop-promotions"]() == []
        q.transition(task.id, TaskStatus.APPROVED, decided_by="owner", decision="accept")
        assert await jobs["learning-loop-promotions"]() == []
        from agents.core.autonomy.executor import TaskExecutor
        from agents.core.autonomy_coordinator import ack_learning_proposal

        executor = TaskExecutor(execution_guard=worker.execution_allowed).register(
            PROMOTION_KIND, ack_learning_proposal
        )
        worker.executor = executor.execute
        assert (await worker.tick())["done"] == 1
        completed = q.get(task.id)
        assert completed.status == TaskStatus.DONE.value
        assert completed.result["activated"] is False
        assert orch.agents == {}
    finally:
        q.close()


async def _false():
    return False


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,verdict", [
    ("enforce", Verdict.DENY), ("enforce", None), ("hold", Verdict.GRANT),
])
async def test_scheduled_promotion_refuses_without_authority(tmp_path, monkeypatch, mode, verdict):
    from agents.core.orchestrator import Orchestrator

    monkeypatch.setenv("JARVIS_TESTING", "1")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    q, signer = _mediated_queue(tmp_path, mode)
    try:
        worker, calls = _worker(q, signer, verdict)
        orch = Orchestrator.__new__(Orchestrator)
        orch.learning = _loop_with_traffic(tmp_path)
        orch.agents = {}
        orch.autonomy_queue = q
        orch.autonomy = worker
        assert await orch._run_learning_loop() == []
        assert q.list(kind=PROMOTION_KIND) == []
        assert len(calls) == (1 if mode == "enforce" and verdict is not None else 0)
    finally:
        q.close()


@pytest.mark.asyncio
async def test_off_mode_scheduled_promotion_keeps_existing_attention(tmp_path, action_kernel_off):
    from agents.core.orchestrator import Orchestrator

    q = _queue(tmp_path)
    try:
        orch = Orchestrator.__new__(Orchestrator)
        orch.learning = _loop_with_traffic(tmp_path)
        orch.agents = {}
        orch.autonomy_queue = q
        out = await orch._run_learning_loop()
        assert len(out) == 1
        task = q.get(out[0]["task_id"])
        assert task.status == TaskStatus.PROPOSED.value
        assert task.attention_mode == "interrupt"
    finally:
        q.close()


def test_idempotent_no_duplicate_proposal(tmp_path):
    loop = _loop_with_traffic(tmp_path)
    q = _queue(tmp_path)
    propose_promotions(loop, q, active_ids=[])
    again = propose_promotions(loop, q, active_ids=[])      # already an open proposal
    assert again == []
    assert len([t for t in q.list(status="proposed") if t.kind == PROMOTION_KIND]) == 1


def test_below_threshold_no_proposal(tmp_path):
    loop = _loop_with_traffic(tmp_path, count=1)             # 1 < threshold 2
    q = _queue(tmp_path)
    assert propose_promotions(loop, q, active_ids=[]) == []


def test_already_active_skipped(tmp_path):
    loop = _loop_with_traffic(tmp_path)
    q = _queue(tmp_path)
    assert propose_promotions(loop, q, active_ids=["bench1"]) == []   # already active


def test_handles_missing_components():
    assert propose_promotions(None, None, []) == []


# ── endpoint ─────────────────────────────────────────────────────────────────

def test_learning_propose_endpoint():
    from agents import web
    old = web.ADMIN_TOKEN
    web.ADMIN_TOKEN = "test-secret"
    try:
        with TestClient(web.app) as c:
            assert c.post("/api/learning/propose").status_code == 401   # admin-guarded
            r = c.post("/api/learning/propose", headers={"X-Admin-Token": "test-secret"})
            assert r.status_code == 200 and "proposed" in r.json()
    finally:
        web.ADMIN_TOKEN = old
