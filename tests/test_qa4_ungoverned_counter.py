"""QA4 observational detection of tasks without authenticated intake evidence."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from types import SimpleNamespace

import pytest

from agents.core.autonomy import irreversible
from agents.core.autonomy.mediation import (
    MAX_INTAKE_EVIDENCE_AGE_MS,
    DetachedHMACSigner,
    issue_intake_evidence,
    verify_intake_evidence,
)
from agents.core.autonomy.observer import ProactiveObserver, Signal
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import KernelRefused, KernelRefusedDecision, TaskQueue
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.kernel import Decision, LoopDetector, Verdict
from agents.core.kernel.binding import MediationKernelBridge, make_action_kernel
from agents.core.kernel.dogfood import KernelEvidence
from agents.core.kernel.metrics import KERNEL_METRICS
from agents.core.security.capability import KillSwitch

_KEY = b"qa4-stable-owner-held-test-key"
_NOW_MS = 1_786_662_000_000


class _ActPolicy:
    def decide(self, _action):
        return type("Decision", (), {"outcome": "act", "tier": 1, "reason": "ok"})()


def test_truthy_legacy_kernel_mediation_marker_cannot_suppress_qa4_breach(tmp_path):
    observed = []

    async def execute(task):
        observed.append(task.id)
        return {"status": "ok"}

    KERNEL_METRICS.reset()
    queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()
    worker = AutonomyWorker(queue, policy=_ActPolicy(), executor=execute)

    task = asyncio.run(
        worker.submit(
            "jarvis",
            "draft_email",
            "Draft update",
            payload={"body": "hello", "kernel_mediation": True},
        )
    )

    summary = asyncio.run(worker.tick())

    assert summary["done"] == 1
    assert observed == [task.id]
    assert KERNEL_METRICS.snapshot()["ungoverned_by_kind"] == {"draft_email": 1}


def test_editing_live_task_fields_invalidates_intake_evidence_without_blocking_dispatch(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    mutations = {
        "payload": json.dumps({"body": "edited"}),
        "title": "Edited update",
        "kind": "draft_sms",
        "agent": "attacker",
        "origin": "manual",
    }

    for field, value in mutations.items():
        observed = []

        async def execute(task, observed=observed):
            observed.append(task.id)
            return {"status": "ok"}

        def signer(data):
            return hmac.new(_KEY, data, hashlib.sha256).hexdigest()
        queue = TaskQueue(str(tmp_path / f"{field}.db")).initialize()
        worker = AutonomyWorker(
            queue,
            policy=_ActPolicy(),
            executor=execute,
            kernel=MediationKernelBridge(
                lambda _action: Decision(Verdict.GRANT, reason="accepted", tier=1)
            ),
            mediation_signer=DetachedHMACSigner(signer),
            mediation_clock_ms=lambda: _NOW_MS,
        )
        task = asyncio.run(
            worker.submit("jarvis", "draft_email", "Draft update", payload={"body": "hello"})
        )
        assert task.kernel_intake_evidence is not None

        queue._conn.execute(f"UPDATE tasks SET {field}=? WHERE id=?", (value, task.id))
        queue._conn.commit()
        KERNEL_METRICS.reset()

        summary = asyncio.run(worker.tick())

        assert summary["done"] == 1
        assert observed == [task.id]
        expected_kind = str(value) if field == "kind" else "draft_email"
        assert KERNEL_METRICS.snapshot()["ungoverned_by_kind"] == {expected_kind: 1}


def test_one_bridge_decision_cannot_bless_two_qa4_tasks(tmp_path, monkeypatch):
    """The second task gets its own answer from the kernel; that one is no, so it is no task."""
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    calls = []

    def kernel(_action):
        calls.append(1)
        verdict = Verdict.GRANT if len(calls) == 1 else Verdict.DENY
        return Decision(verdict, reason="kernel", tier=1)

    signer = DetachedHMACSigner(
        lambda data: hmac.new(_KEY, data, hashlib.sha256).hexdigest()
    )
    queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()
    bridge = MediationKernelBridge(kernel)
    worker = AutonomyWorker(
        queue,
        policy=_ActPolicy(),
        kernel=bridge,
        mediation_signer=signer,
        mediation_clock_ms=lambda: _NOW_MS,
    )

    bridge(worker._kernel_action("jarvis", "draft_email", "Draft one", {"body": "one"}, "generated"))
    first_id = worker.govern_enqueue("jarvis", "draft_email", "Draft one", {"body": "one"})
    with pytest.raises(KernelRefused, match="the Action Kernel refused it: kernel"):
        worker.govern_enqueue("jarvis", "draft_email", "Draft two", {"body": "two"})

    assert queue.get(first_id).kernel_intake_evidence is not None
    assert [task.id for task in queue.list()] == [first_id]
    assert calls == [1, 1]


@pytest.mark.parametrize("stopped", [False, True], ids=["running", "emergency stop"])
def test_a_notice_denied_under_the_emergency_stop_does_not_run_after_the_release(
    tmp_path, monkeypatch, stopped
):
    """The hub's own alert, from the observer that makes it, through the kernel the hub binds."""
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.delenv("JARVIS_TASK_MEDIATION", raising=False)
    ran = []

    async def execute(task):
        ran.append(task.kind)
        return {"status": "ok"}

    queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()
    stop = KillSwitch(path=tmp_path / "kill.json")
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(mode="auto"), executor=execute, kill_switch=stop)
    orch = SimpleNamespace(autonomy=worker, kill_switch=stop)
    worker.bind_mediation(
        make_action_kernel(orch),
        DetachedHMACSigner(lambda data: hmac.new(_KEY, data, hashlib.sha256).hexdigest()),
    )
    observer = ProactiveObserver(worker, [lambda: [Signal("disk", healthy=False, detail="Disk is full")]])
    KERNEL_METRICS.reset()

    if stopped:
        stop.engage("global", reason="check")
    seen = asyncio.run(observer.observe())
    assert seen["submitted"] == (0 if stopped else 1) and seen["unhealthy"] == ["disk"]
    assert len(queue.list()) == seen["submitted"]
    asyncio.run(worker.tick())
    stop.disengage("global")
    asyncio.run(worker.tick())

    assert ran == ([] if stopped else ["monitor.alert"])
    counted = KERNEL_METRICS.snapshot()
    assert counted["by_verdict"] == {"grant": int(not stopped), "deny": int(stopped), "queue": 0}
    assert (counted["ungoverned_actions"], counted["ungoverned_by_kind"]) == (0, {})
    queue.close()


def test_valid_qa4_evidence_survives_restart_with_a_stable_signer(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    path = tmp_path / "tasks.db"
    signer = DetachedHMACSigner(
        lambda data: hmac.new(_KEY, data, hashlib.sha256).hexdigest()
    )
    queue = TaskQueue(str(path)).initialize()
    worker = AutonomyWorker(
        queue,
        policy=_ActPolicy(),
        kernel=MediationKernelBridge(
            lambda _action: Decision(Verdict.GRANT, reason="accepted", tier=1)
        ),
        mediation_signer=signer,
        mediation_clock_ms=lambda: _NOW_MS,
    )
    task = asyncio.run(
        worker.submit("jarvis", "draft_email", "Draft update", payload={"body": "hello"})
    )
    queue.close()

    observed = []

    async def execute(reloaded_task):
        observed.append(reloaded_task.id)
        return {"status": "ok"}

    KERNEL_METRICS.reset()
    reopened = TaskQueue(str(path)).initialize()
    restarted = AutonomyWorker(
        reopened,
        policy=_ActPolicy(),
        executor=execute,
        mediation_signer=signer,
        mediation_clock_ms=lambda: _NOW_MS,
    )

    summary = asyncio.run(restarted.tick())

    assert summary["done"] == 1
    assert observed == [task.id]
    assert KERNEL_METRICS.snapshot()["ungoverned_by_kind"] == {}


def test_malformed_forged_and_stale_evidence_count_without_blocking_dispatch(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    signer = DetachedHMACSigner(
        lambda data: hmac.new(_KEY, data, hashlib.sha256).hexdigest()
    )

    for case in ("malformed", "forged", "stale"):
        observed = []

        async def execute(task, observed=observed):
            observed.append(task.id)
            return {"status": "ok"}

        queue = TaskQueue(str(tmp_path / f"{case}.db")).initialize()
        worker = AutonomyWorker(
            queue,
            policy=_ActPolicy(),
            executor=execute,
            kernel=MediationKernelBridge(
                lambda _action: Decision(Verdict.GRANT, reason="accepted", tier=1)
            ),
            mediation_signer=signer,
            mediation_clock_ms=lambda: _NOW_MS,
        )
        task = asyncio.run(
            worker.submit("jarvis", "draft_email", "Draft update", payload={"body": "hello"})
        )
        if case == "malformed":
            evidence = "{"
        elif case == "forged":
            forged = dict(task.kernel_intake_evidence)
            forged["signature"] = "0" * 64
            evidence = json.dumps(forged)
        else:
            stale = issue_intake_evidence(
                signer,
                intake_id="d68257bc-7ec5-4fd4-9128-4db7d5597469",
                agent=task.agent,
                kind=task.kind,
                title=task.title,
                origin=task.origin,
                payload=task.payload,
                verdict="grant",
                tier=task.risk_tier,
                task_tier=task.risk_tier,
                issued_at_ms=_NOW_MS - MAX_INTAKE_EVIDENCE_AGE_MS - 1,
                task_id=task.id,
            )
            assert stale is not None
            evidence = json.dumps(stale.to_dict())
        queue._conn.execute(
            "UPDATE tasks SET kernel_intake_evidence=? WHERE id=?", (evidence, task.id)
        )
        queue._conn.commit()
        KERNEL_METRICS.reset()

        summary = asyncio.run(worker.tick())

        assert summary["done"] == 1
        assert observed == [task.id]
        assert KERNEL_METRICS.snapshot()["ungoverned_by_kind"] == {"draft_email": 1}


def test_worker_uses_the_bridge_intake_take_after_direct_authorization(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")

    class _RecordingBridge(MediationKernelBridge):
        def __init__(self):
            super().__init__(lambda _action: Decision(Verdict.GRANT, reason="accepted", tier=1))
            self.intake_takes = 0

        def take_intake_evidence(self, **kwargs):
            self.intake_takes += 1
            return super().take_intake_evidence(**kwargs)

    bridge = _RecordingBridge()
    queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()
    worker = AutonomyWorker(
        queue,
        policy=_ActPolicy(),
        kernel=bridge,
        mediation_signer=DetachedHMACSigner(
            lambda data: hmac.new(_KEY, data, hashlib.sha256).hexdigest()
        ),
        mediation_clock_ms=lambda: _NOW_MS,
    )

    task = asyncio.run(
        worker.submit("jarvis", "draft_email", "Draft update", payload={"body": "hello"})
    )

    assert task.kernel_intake_evidence is not None
    assert bridge.intake_takes == 2


def test_intake_evidence_binds_kernel_tier_not_policy_task_tier(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    signer = DetachedHMACSigner(
        lambda data: hmac.new(_KEY, data, hashlib.sha256).hexdigest()
    )
    queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()
    worker = AutonomyWorker(
        queue,
        policy=_ActPolicy(),
        kernel=MediationKernelBridge(
            lambda _action: Decision(Verdict.GRANT, reason="kernel tier", tier=3)
        ),
        mediation_signer=signer,
        mediation_clock_ms=lambda: _NOW_MS,
    )

    task = asyncio.run(
        worker.submit("jarvis", "draft_email", "Draft update", payload={"body": "hello"})
    )
    evidence = task.kernel_intake_evidence

    assert task.risk_tier == 1
    assert evidence["tier"] == 3
    assert not verify_intake_evidence(
        signer,
        evidence,
        agent=task.agent,
        kind=task.kind,
        title=task.title,
        origin=task.origin,
        payload=task.payload,
        tier=task.risk_tier,
        now_ms=_NOW_MS,
        task_id=task.id,
    )


def test_forged_b7_shaped_fields_do_not_exempt_qa4_observation(tmp_path):
    observed = []

    async def execute(task):
        observed.append(task.id)
        return {"status": "ok"}

    queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()
    task_id = queue.enqueue("jarvis", "draft_email", "Draft update", {"body": "hello"})
    queue.transition(task_id, "approved")
    queue._conn.execute(
        """UPDATE tasks
              SET mediation_enqueue_id=?, mediation_receipt=?
            WHERE id=?""",
        (
            "f65c2e0d-d339-4e3d-8039-f2dd752d1c7e",
            json.dumps({"receipt_id": "forged", "signature": "0" * 64}),
            task_id,
        ),
    )
    queue._conn.commit()
    worker = AutonomyWorker(queue, executor=execute)
    KERNEL_METRICS.reset()

    summary = asyncio.run(worker.tick())

    assert summary["done"] == 1
    assert observed == [task_id]
    assert KERNEL_METRICS.snapshot()["ungoverned_by_kind"] == {"draft_email": 1}


def test_copied_evidence_with_a_cleared_intake_id_cannot_bless_a_second_task(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    signer = DetachedHMACSigner(
        lambda data: hmac.new(_KEY, data, hashlib.sha256).hexdigest()
    )
    observed = []

    async def execute(task):
        observed.append(task.id)
        return {"status": "ok"}

    queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()
    worker = AutonomyWorker(
        queue,
        policy=_ActPolicy(),
        executor=execute,
        kernel=MediationKernelBridge(
            lambda _action: Decision(Verdict.GRANT, reason="accepted", tier=1)
        ),
        mediation_signer=signer,
        mediation_clock_ms=lambda: _NOW_MS,
    )
    first = asyncio.run(
        worker.submit("jarvis", "draft_email", "Draft update", payload={"body": "hello"})
    )
    queue.transition(first.id, "blocked")
    second_id = queue.enqueue("jarvis", "draft_email", "Draft update", {"body": "hello"})
    queue.transition(second_id, "approved")
    queue._conn.execute("UPDATE tasks SET kernel_intake_id=NULL WHERE id=?", (first.id,))
    queue._conn.execute(
        "UPDATE tasks SET kernel_intake_evidence=? WHERE id=?",
        (json.dumps(first.kernel_intake_evidence), second_id),
    )
    queue._conn.commit()
    KERNEL_METRICS.reset()

    summary = asyncio.run(worker.tick())

    assert summary["done"] == 1
    assert observed == [second_id]
    assert KERNEL_METRICS.snapshot()["ungoverned_by_kind"] == {"draft_email": 1}


def test_direct_queue_enqueue_strips_the_legacy_kernel_mediation_marker(tmp_path):
    queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()

    task_id = queue.enqueue(
        "jarvis",
        "draft_email",
        "Draft update",
        {"body": "hello", "kernel_mediation": True},
    )

    assert queue.get(task_id).payload == {"body": "hello"}


def test_final_task_tier_mutation_invalidates_qa4_evidence_without_blocking(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    observed = []

    class _TierThreePolicy:
        def decide(self, _action):
            return type("Decision", (), {"outcome": "act", "tier": 3, "reason": "high"})()

    async def execute(task):
        observed.append(task.id)
        return {"status": "ok"}

    queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()
    worker = AutonomyWorker(
        queue,
        policy=_TierThreePolicy(),
        executor=execute,
        kernel=MediationKernelBridge(
            lambda _action: Decision(Verdict.GRANT, reason="kernel", tier=1)
        ),
        mediation_signer=DetachedHMACSigner(
            lambda data: hmac.new(_KEY, data, hashlib.sha256).hexdigest()
        ),
        mediation_clock_ms=lambda: _NOW_MS,
    )
    task = asyncio.run(
        worker.submit("jarvis", "draft_email", "Draft update", payload={"body": "hello"})
    )

    assert task.kernel_intake_evidence["tier"] == 1
    assert task.kernel_intake_evidence["task_tier"] == 3
    queue._conn.execute("UPDATE tasks SET risk_tier=1 WHERE id=?", (task.id,))
    queue._conn.commit()
    KERNEL_METRICS.reset()

    summary = asyncio.run(worker.tick())

    assert summary["done"] == 1
    assert observed == [task.id]
    assert KERNEL_METRICS.snapshot()["ungoverned_by_kind"] == {"draft_email": 1}


def test_tampered_persisted_kernel_tier_invalidates_qa4_evidence_without_blocking(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    observed = []

    async def execute(task):
        observed.append(task.id)
        return {"status": "ok"}

    signer = DetachedHMACSigner(
        lambda data: hmac.new(_KEY, data, hashlib.sha256).hexdigest()
    )
    queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()
    worker = AutonomyWorker(
        queue,
        policy=_ActPolicy(),
        executor=execute,
        kernel=MediationKernelBridge(
            lambda _action: Decision(Verdict.GRANT, reason="kernel tier", tier=3)
        ),
        mediation_signer=signer,
        mediation_clock_ms=lambda: _NOW_MS,
    )
    task = asyncio.run(
        worker.submit("jarvis", "draft_email", "Draft update", payload={"body": "hello"})
    )
    persisted_evidence = queue.get(task.id).kernel_intake_evidence

    assert persisted_evidence is not None
    assert persisted_evidence["tier"] == 3
    assert verify_intake_evidence(
        signer,
        persisted_evidence,
        agent=task.agent,
        kind=task.kind,
        title=task.title,
        origin=task.origin,
        payload=task.payload,
        tier=3,
        task_tier=task.risk_tier,
        now_ms=_NOW_MS,
        task_id=task.id,
    )

    tampered = dict(persisted_evidence)
    tampered["tier"] = 0
    queue._conn.execute(
        "UPDATE tasks SET kernel_intake_evidence=? WHERE id=?",
        (json.dumps(tampered), task.id),
    )
    queue._conn.commit()

    assert not verify_intake_evidence(
        signer,
        tampered,
        agent=task.agent,
        kind=task.kind,
        title=task.title,
        origin=task.origin,
        payload=task.payload,
        tier=3,
        task_tier=task.risk_tier,
        now_ms=_NOW_MS,
        task_id=task.id,
    )
    KERNEL_METRICS.reset()

    summary = asyncio.run(worker.tick())

    assert summary["done"] == 1
    assert observed == [task.id]
    assert KERNEL_METRICS.snapshot()["ungoverned_by_kind"] == {"draft_email": 1}


# ── the kernel is asked again when the owner says yes ─────────────────────────────

_HOUR = 3_600_000


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """The hub's own default policy, queue, worker, kernel and day record, both switches on, and a
    clock the test moves. ``start()`` again is a restart on the same data."""
    for switch in ("JARVIS_ACTION_KERNEL", "JARVIS_UNIFIED_ACTION_API"):
        monkeypatch.setenv(switch, "1")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_TASK_MEDIATION", "off")
    KERNEL_METRICS.reset()
    monkeypatch.setattr(KERNEL_METRICS, "evidence", KernelEvidence(tmp_path / "evidence.db"))
    box = SimpleNamespace(now=_NOW_MS, ran=[], stop=KillSwitch(path=tmp_path / "kill.json"),
                          breaker=LoopDetector(), queue=None)

    async def execute(task):
        box.ran.append((task.kind, task.payload.get("text")))
        return {"status": "ok"}

    def start():
        if box.queue is not None:
            box.queue.close()
        box.queue = TaskQueue(str(tmp_path / "tasks.db")).initialize()
        box.worker = AutonomyWorker(box.queue, policy=AutonomyPolicy(), executor=execute, kill_switch=box.stop,
                                    mediation_clock_ms=lambda: box.now, running_ttl_seconds=0)
        box.orch = SimpleNamespace(autonomy=box.worker, autonomy_queue=box.queue, kill_switch=box.stop)
        box.worker.bind_mediation(
            make_action_kernel(box.orch, loop_detector=box.breaker),
            DetachedHMACSigner(lambda data: hmac.new(_KEY, data, hashlib.sha256).hexdigest()))

    def delete():
        return irreversible.enqueue(box.orch, "files.delete", title="Delete a.txt",
                                    payload={"path": "a.txt"}, preview={"action": "delete"})["pending"]

    def post(text="hello", title="Post a text"):
        task = asyncio.run(box.worker.submit("jarvis", "social.x.post", title, payload={"text": text},
                                             risk_tier=3))
        assert task.status == "blocked"
        return task.id

    box.start, box.delete, box.post = start, delete, post
    box.decide = lambda task, action="accept", **more: asyncio.run(
        box.worker.apply_decision(task, action, decided_by="admin", **more))
    box.tick = lambda: asyncio.run(box.worker.tick())
    box.later = lambda hours: setattr(box, "now", box.now + int(hours * _HOUR))

    def counted():
        """``(actions around the kernel, whether this day counts)``."""
        (day,) = KERNEL_METRICS.evidence.report()["days"]
        around = KERNEL_METRICS.snapshot()["ungoverned_actions"]
        assert day["ungoverned"] == around
        return around, day["ungoverned"] == 0 and day["switches"] == "on" and not any(
            row["mark"] == "wrong" for row in KERNEL_METRICS.evidence.report()["denials"])

    box.counted = counted
    start()
    yield box
    box.queue.close()
    KERNEL_METRICS.evidence.close()
    KERNEL_METRICS.reset()


def _accepted_after_25_hours(box):
    task = box.delete()
    box.later(25)
    box.decide(task)


def _accepted_after_20_hours_and_started_at_hour_26(box):
    task = box.delete()
    box.later(20)
    box.decide(task)
    box.later(6)


def _accepted_in_time_and_held_for_two_days(box):
    task = box.delete()
    box.later(1)
    box.decide(task)
    box.stop.engage("global", reason="check")
    box.later(48)
    box.tick()
    assert box.ran == []
    box.stop.disengage("global")


def _accepted_during_the_emergency_stop_a_day_later(box):
    task = box.delete()
    box.stop.engage("global", reason="check")
    box.later(30)
    box.decide(task)
    box.stop.disengage("global")


def _postponed_and_accepted_two_days_later(box):
    task = box.delete()
    box.decide(task, "defer")
    box.later(48)
    box.decide(task)


def _edited(box):
    task = box.post()
    box.decide(task, "edit", payload={"text": "hello there"})
    assert box.queue.get(task).status == "blocked"
    box.later(30)
    box.decide(task)


def _edited_twice_with_a_restart_between(box):
    task = box.post()
    box.decide(task, "edit", payload={"text": "first"})
    box.start()
    box.decide(task, "edit", payload={"text": "second"})
    box.start()
    box.decide(task)
    box.start()


def _with_17000_characters(box):
    box.decide(box.post("x" * 17_000))


def _with_17000_characters_edited_and_late(box):
    task = box.post("x" * 17_000)
    box.decide(task, "edit", payload={"text": "y" * 18_000})
    box.later(30)
    box.decide(task)


def _with_a_line_break_in_the_title(box):
    box.decide(box.post(title="Post\na text"))


def _with_a_title_of_600_characters(box):
    box.decide(box.post(title="t" * 600))


def _nested_seven_levels_deep(box):
    nested = {"a": {"b": {"c": {"d": {"e": {"f": {"g": 1}}}}}}}
    task = asyncio.run(box.worker.submit("jarvis", "social.x.post", "Post", payload=nested, risk_tier=3))
    box.decide(task.id)


@pytest.mark.parametrize("ordinary", [
    _accepted_after_25_hours, _accepted_after_20_hours_and_started_at_hour_26,
    _accepted_in_time_and_held_for_two_days, _accepted_during_the_emergency_stop_a_day_later,
    _postponed_and_accepted_two_days_later, _edited, _edited_twice_with_a_restart_between,
    _with_17000_characters, _with_17000_characters_edited_and_late,
    _with_a_line_break_in_the_title, _with_a_title_of_600_characters, _nested_seven_levels_deep,
], ids=lambda case: case.__name__.strip("_"))
def test_an_approval_that_comes_late_or_is_edited_is_still_one_the_kernel_decided(hub, ordinary):
    ordinary(hub)
    hub.tick()
    assert len(hub.ran) == 1
    assert hub.counted() == (0, True)


def test_a_card_that_waited_before_the_switches_were_on_is_put_to_the_kernel_at_the_yes(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    task = hub.delete()
    assert hub.queue.get(task).kernel_intake_evidence is None
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    hub.start()
    hub.decide(task)
    hub.tick()
    assert len(hub.ran) == 1 and hub.counted() == (0, True)


@pytest.mark.parametrize("when", ["before the yes", "after the yes", "after an edit", "after a late yes"])
@pytest.mark.parametrize("field, value", [
    ("payload", json.dumps({"text": "something else"})), ("title", "Post another text"), ("risk_tier", 1)])
def test_a_row_changed_outside_a_decision_still_counts(hub, when, field, value):
    task = hub.post()

    def change():
        hub.queue._conn.execute(f"UPDATE tasks SET {field}=? WHERE id=?", (value, task))
        hub.queue._conn.commit()

    if when == "after an edit":
        hub.decide(task, "edit", payload={"text": "hello there"})
    if when in {"before the yes", "after an edit"}:
        change()
    hub.later(30 if when == "after a late yes" else 0)
    hub.decide(task)
    if when in {"after the yes", "after a late yes"}:
        change()
        hub.later(30)          # too old as well: that does not have it asked about again
    hub.tick()
    assert len(hub.ran) == 1 and hub.counted() == (1, False)


def test_a_large_row_changed_outside_a_decision_still_counts(hub):
    task = hub.post("x" * 17_000)
    hub.decide(task)
    hub.queue._conn.execute("UPDATE tasks SET payload=? WHERE id=?",
                            (json.dumps({"text": "x" * 16_999 + "y"}), task))
    hub.queue._conn.commit()
    hub.tick()
    assert hub.counted() == (1, False)


def test_a_task_put_into_the_queue_beside_the_worker_still_counts(hub):
    hub.queue.transition(hub.queue.enqueue("jarvis", "note", "Write a note", {"text": "hello"}), "approved")
    hub.tick()
    assert hub.counted() == (1, False)


def test_the_kernels_no_at_the_yes_leaves_the_card_waiting_and_says_what_lifts_it(hub):
    task = hub.delete()
    hub.later(25)
    for _ in range(11):
        hub.breaker.record("something.else")
    assert hub.breaker.tripped
    for action, more in (("accept", {}), ("edit", {"payload": {"path": "b.txt"}})):
        with pytest.raises(KernelRefusedDecision, match="still waits.*Loop Breaker"):
            hub.decide(task, action, **more)
    assert hub.queue.get(task).status == "blocked" and hub.queue.get(task).payload["path"] == "a.txt"
    hub.breaker.reset()
    hub.decide(task)
    hub.tick()
    assert len(hub.ran) == 1 and hub.counted()[0] == 0


@pytest.mark.parametrize(("lang", "heard"), [
    ("en", "Not approved: the Action Kernel refused it.*still waits.*Loop Breaker"),
    ("ro", "Nu a fost aprobată: nucleul de acțiuni a refuzat-o.*așteaptă în continuare.*Întrerupător de bucle"),
])
def test_a_yes_from_telegram_hears_the_kernels_reason_too(hub, monkeypatch, lang, heard):
    from agents.core import owner_language
    from agents.core.autonomy import approval_contract as contract
    from agents.core.autonomy.decision_reasons import Responder

    monkeypatch.setattr(owner_language, "of_the_pages", lambda: lang)
    ref = contract.view(hub.orch, str(hub.post()))["ref"]
    hub.later(25)
    for _ in range(11):
        hub.breaker.record("something.else")
    with pytest.raises(contract.ContractError, match=heard):
        asyncio.run(contract.respond(hub.orch, ref, True, responder=Responder.telegram(1, 1), by="telegram",
                                     code=contract.scope_code(hub.orch, ref)))
    assert contract.view(hub.orch, ref)["waiting"]


def test_a_stop_that_came_after_the_kernels_answer_does_not_hold_the_yes(hub):
    task = hub.delete()
    hub.later(2)
    for _ in range(11):
        hub.breaker.record("something.else")
    hub.decide(task)
    hub.tick()
    assert len(hub.ran) == 1 and hub.counted() == (0, True)
    assert KERNEL_METRICS.snapshot()["by_verdict"]["deny"] == 0


def test_a_request_the_kernel_denies_when_it_starts_late_does_not_run(hub):
    task = hub.delete()
    hub.decide(task)
    hub.later(30)
    for _ in range(11):
        hub.breaker.record("something.else")
    hub.tick()
    hub.tick()
    ended = hub.queue.get(task)
    assert hub.ran == [] and ended.status == "failed"
    assert "loop circuit breaker" in ended.result["error"] and "again" in ended.result["error"]
    assert KERNEL_METRICS.snapshot()["by_verdict"]["deny"] == 1 and hub.counted()[0] == 0


def test_twenty_yeses_in_a_minute_are_no_runaway_loop(hub, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr("agents.core.kernel.budget.time", SimpleNamespace(time=lambda: clock[0]))
    tasks = []
    for _ in range(20):
        clock[0] += 60.0
        tasks.append(hub.delete())
    for task in tasks:
        hub.decide(task)
    assert not hub.breaker.tripped
    hub.tick()
    hub.tick()
    assert len(hub.ran) == 20 and hub.counted() == (0, True)


def test_a_yes_given_from_a_chat_in_plan_mode_is_about_the_card_and_not_about_the_chat(hub, monkeypatch):
    from agents.core.kernel import plan_mode
    from agents.core.llm.request_context import session_scope

    monkeypatch.setattr(plan_mode, "_DEFAULT", SimpleNamespace(is_active=lambda session: session == "planning"))
    task = hub.delete()
    with session_scope("planning"):
        hub.decide(task)
    hub.tick()
    assert len(hub.ran) == 1 and hub.counted() == (0, True)


def test_the_answer_at_the_yes_keeps_what_the_request_came_in_with(hub):
    """Chat bindings and approval receipts are bound to the first answer, so it is never replaced."""
    task = hub.post()
    before = hub.queue.get(task)
    hub.later(25)
    hub.decide(task)
    after = hub.queue.get(task)
    assert (after.kernel_intake_id, after.kernel_intake_evidence) == (
        before.kernel_intake_id, before.kernel_intake_evidence)
