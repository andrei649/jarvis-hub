"""E5.0 — scheduled continuity: what makes a run keep going without being asked.

This is the "24/7" half, and waking is not a licence, so the tests are about
restraint:

  · a terminal or budget-spent run is never ticked; a stopping run is settled
    by the supervisor without dispatching more work;
  · a blocked run is not poked: it waits on the owner, and a tick changes nothing;
  · a run that ticked recently is not due again;
  · concurrency is bounded, so enabling company mode with ten open goals does not
    mean ten simultaneous agents;
  · night hours are quiet hours for ATTENTION, not for work — steps continue, only
    interruptions wait;
  · a failed tick is reported, never retried here, because the scheduler having
    its own retry loop would multiply the supervisor's failure budget behind it.

Hermetic: a real in-memory ledger, an injected clock and hour, and a fake tick.
"""

import types

import pytest

from agents.core.autonomy.schedule_runtime import (
    ScheduleConfig,
    ScheduleRuntime,
    is_night,
    next_due_at,
    sweep_summary,
)
from agents.core.autonomy.work_runs import Budget, WorkRunLedger

pytestmark = pytest.mark.asyncio

ON = ScheduleConfig(enabled=True, interval_seconds=300.0)


class _Clock:
    def __init__(self, now: float = 1_000.0) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


class _Tick:
    """Stands in for CompanySupervisor.tick."""

    def __init__(self, *, raises: Exception | None = None, outcome: str = "stepped") -> None:
        self.calls: list[str] = []
        self._raises = raises
        self._outcome = outcome

    async def __call__(self, run_id: str):
        self.calls.append(run_id)
        if self._raises is not None:
            raise self._raises
        return types.SimpleNamespace(outcome=self._outcome)


def _goal(goal_id: str = "g-1"):
    return types.SimpleNamespace(
        goal_id=goal_id, title="Prepare the quarterly brief",
        approved_by="receipt:1", deadline_at=1_000_000.0,
    )


@pytest.fixture
def clock():
    return _Clock()


@pytest.fixture
def ledger(clock):
    led = WorkRunLedger(":memory:", clock=clock)
    yield led
    led.close()


def _runtime(ledger, tick, clock, *, config=ON, hour: int = 12):
    return ScheduleRuntime(
        ledger, tick=tick, config=config, clock=clock, local_hour=lambda: hour
    )


# ── default-off ──────────────────────────────────────────────────────────────

async def test_a_scheduler_built_by_accident_sweeps_nothing(ledger, clock):
    ledger.open_run(_goal())
    tick = _Tick()
    result = await _runtime(ledger, tick, clock, config=ScheduleConfig()).sweep()
    assert result.entries == ()
    assert tick.calls == []


# ── who gets woken ───────────────────────────────────────────────────────────

async def test_an_open_run_is_ticked(ledger, clock):
    run = ledger.open_run(_goal())
    tick = _Tick()
    result = await _runtime(ledger, tick, clock).sweep()
    assert tick.calls == [run.id]
    assert result.ticked == (run.id,)
    assert result.entries[0].outcome == "stepped"


async def test_a_finished_run_is_never_woken(ledger, clock):
    """It is a record, not a resource. Waking it would burn the supervisor's
    failure streak against a wall."""
    run = ledger.open_run(_goal())
    ledger.request_stop(run.id)
    ledger.settle_stop(run.id)
    tick = _Tick()
    result = await _runtime(ledger, tick, clock).sweep()
    # list_runs(active_only=True) already excludes it, so it is not even a skip
    assert tick.calls == []
    assert result.entries == ()


@pytest.mark.parametrize("state", ["ordinary", "blocked", "parked", "spent"])
async def test_a_scheduled_owner_stop_settles_without_dispatch(ledger, clock, state):
    from agents.core.autonomy.company_supervisor import CompanySupervisor, SupervisorConfig

    run = ledger.open_run(_goal(), budget=Budget(max_steps=1) if state == "spent" else None)
    if state == "blocked":
        ledger.record_step(run.id, kind="ask", summary="waiting", outcome="queued", task_id=1)
    elif state == "parked":
        _parked(ledger, clock).request(
            run.id, {"kind": "deadline", "target": clock.now + 600}, source="planner"
        )
    elif state == "spent":
        ledger.record_step(run.id, kind="research", summary="done", outcome="ok", task_id=1)
    ledger.request_stop(run.id, reason="owner")
    assert ledger.get(run.id).status == "stopping"

    def no_dispatch(*_args, **_kwargs):
        raise AssertionError("stop dispatched new work")

    supervisor = CompanySupervisor(
        ledger, enqueue=no_dispatch, plan_next=no_dispatch,
        config=SupervisorConfig(enabled=True),
    )
    result = await _runtime(ledger, supervisor.tick, clock).sweep()
    assert result.skipped == {run.id: "stopping"}
    assert result.entries[0].outcome == "stopped"
    assert ledger.get(run.id).status == "stopped"
    assert ledger.get(run.id).steps_used == (1 if state in {"blocked", "spent"} else 0)
    assert (await _runtime(ledger, supervisor.tick, clock).sweep()).entries == ()


@pytest.mark.parametrize("disabled", ["scheduler", "supervisor"])
async def test_a_disabled_component_does_not_settle_a_stop(ledger, clock, disabled):
    from agents.core.autonomy.company_supervisor import CompanySupervisor, SupervisorConfig

    run = ledger.open_run(_goal())
    ledger.request_stop(run.id)
    supervisor = CompanySupervisor(
        ledger, enqueue=lambda **_kw: None, plan_next=lambda _ctx: None,
        config=SupervisorConfig(enabled=disabled != "supervisor"),
    )
    config = ON if disabled == "supervisor" else ScheduleConfig(enabled=False)
    result = await _runtime(ledger, supervisor.tick, clock, config=config).sweep()
    assert ledger.get(run.id).status == "stopping"
    if disabled == "scheduler":
        assert result.entries == ()
    else:
        assert result.skipped == {run.id: "stopping"}
        assert result.entries[0].outcome == "disabled"


async def test_stop_settlement_does_not_use_work_capacity(ledger, clock):
    from agents.core.autonomy.company_supervisor import CompanySupervisor, SupervisorConfig

    working = ledger.open_run(_goal("working"))
    stopping = ledger.open_run(_goal("stopping"))
    ledger.request_stop(stopping.id)
    supervisor = CompanySupervisor(
        ledger, enqueue=lambda **_kw: None, plan_next=lambda _ctx: None,
        config=SupervisorConfig(enabled=True),
    )

    async def tick(run_id):
        if run_id == stopping.id:
            return await supervisor.tick(run_id)
        return types.SimpleNamespace(outcome="stepped")

    result = await _runtime(ledger, tick, clock).sweep()
    assert result.ticked == (working.id,)
    assert result.skipped == {stopping.id: "stopping"}
    assert ledger.get(stopping.id).status == "stopped"


async def test_a_blocked_run_whose_last_step_is_spent_waits_for_the_answer_and_then_ends(ledger, clock):
    """H073: the owner may still answer the last step; once that is done nothing can resume the run."""
    run = ledger.open_run(_goal(), budget=Budget(max_steps=1))
    step = ledger.record_step(run.id, kind="ask", summary="needs approval", outcome="queued", task_id=5)
    runtime = _runtime(ledger, _Tick(), clock)
    assert runtime.due(ledger.get(run.id), now=clock.now) == "blocked"
    ledger.resolve_step(run.id, step.seq, outcome="ok")
    assert runtime.due(ledger.get(run.id), now=clock.now) == "budget_spent"


async def test_a_blocked_run_is_not_poked(ledger, clock):
    """It is waiting on the owner's decision; a tick changes nothing and adds noise."""
    run = ledger.open_run(_goal())
    ledger.record_step(run.id, kind="ask", summary="needs approval",
                       outcome="queued", task_id=5)
    tick = _Tick()
    result = await _runtime(ledger, tick, clock).sweep()
    assert tick.calls == []
    assert result.skipped == {run.id: "blocked"}


async def test_a_run_whose_budget_is_spent_is_not_woken(ledger, clock):
    run = ledger.open_run(_goal(), budget=Budget(max_steps=1))
    ledger.record_step(run.id, kind="a", summary="one", outcome="ok", task_id=1)
    tick = _Tick()
    result = await _runtime(ledger, tick, clock).sweep()
    assert tick.calls == []
    assert result.skipped == {run.id: "budget_spent"}


async def test_a_ledger_that_cannot_answer_is_treated_as_spent_not_as_ready(
    ledger, clock, monkeypatch
):
    """Fail closed: an unreadable budget must not mean "go ahead"."""
    run = ledger.open_run(_goal())

    def _boom(_run_id, **_kw):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(ledger, "budget_state", _boom)
    tick = _Tick()
    result = await _runtime(ledger, tick, clock).sweep()
    assert tick.calls == []
    assert result.skipped == {run.id: "budget_spent"}


# ── how often ────────────────────────────────────────────────────────────────

async def test_a_run_ticked_a_moment_ago_is_not_due_again(ledger, clock):
    run = ledger.open_run(_goal())
    tick = _Tick()
    runtime = _runtime(ledger, tick, clock)
    await runtime.sweep()
    clock.advance(60)
    result = await runtime.sweep()
    assert tick.calls == [run.id]
    assert result.skipped == {run.id: "not_due"}


async def test_a_run_becomes_due_again_after_the_interval(ledger, clock):
    run = ledger.open_run(_goal())
    tick = _Tick()
    runtime = _runtime(ledger, tick, clock)
    await runtime.sweep()
    clock.advance(301)
    await runtime.sweep()
    assert tick.calls == [run.id, run.id]


async def test_a_fresh_scheduler_treats_every_run_as_due(ledger, clock):
    """After a restart the safe direction is a possible extra tick, not a missed
    one: the ledger's budget already bounds what an extra tick can spend."""
    run = ledger.open_run(_goal())
    first = _Tick()
    await _runtime(ledger, first, clock).sweep()
    second = _Tick()
    await _runtime(ledger, second, clock).sweep()
    assert second.calls == [run.id]


def test_next_due_at_is_immediate_for_a_run_never_ticked():
    assert next_due_at(None, interval=300.0, now=1_000.0) == 1_000.0
    assert next_due_at(1_000.0, interval=300.0, now=1_000.0) == 1_300.0


# ── how many at once ─────────────────────────────────────────────────────────

async def test_concurrency_is_bounded_and_the_rest_are_reported(ledger, clock):
    """Ten open goals must not mean ten simultaneous agents."""
    runs = [ledger.open_run(_goal(goal_id=f"g-{i}")) for i in range(4)]
    tick = _Tick()
    result = await _runtime(ledger, tick, clock).sweep()
    assert len(tick.calls) == 1
    at_capacity = [rid for rid, reason in result.skipped.items() if reason == "at_capacity"]
    assert len(at_capacity) == 3
    assert set(at_capacity) | set(tick.calls) == {r.id for r in runs}


async def test_max_concurrent_lets_more_through_when_asked(ledger, clock):
    for i in range(4):
        ledger.open_run(_goal(goal_id=f"g-{i}"))
    tick = _Tick()
    runtime = _runtime(
        ledger, tick, clock,
        config=ScheduleConfig(enabled=True, interval_seconds=300.0, max_concurrent=3),
    )
    await runtime.sweep()
    assert len(tick.calls) == 3


# ── night is quiet for attention, not for work ───────────────────────────────

def test_the_night_window_wraps_past_midnight():
    assert is_night(23, start=23, end=6) is True
    assert is_night(3, start=23, end=6) is True
    assert is_night(6, start=23, end=6) is False
    assert is_night(12, start=23, end=6) is False
    # a daytime window does not wrap
    assert is_night(10, start=9, end=17) is True
    assert is_night(20, start=9, end=17) is False
    # an empty window is never night
    assert is_night(5, start=5, end=5) is False


async def test_work_continues_at_night_and_only_interruptions_wait(ledger, clock):
    run = ledger.open_run(_goal())
    tick = _Tick()
    runtime = _runtime(ledger, tick, clock, hour=3)
    result = await runtime.sweep()
    assert tick.calls == [run.id]           # the work happened
    assert runtime.quiet_hours() is True
    assert runtime.interruptions_allowed() is False
    assert result.ticked == (run.id,)


async def test_daytime_allows_interruptions(ledger, clock):
    ledger.open_run(_goal())
    runtime = _runtime(ledger, _Tick(), clock, hour=12)
    assert runtime.quiet_hours() is False
    assert runtime.interruptions_allowed() is True


# ── failures are reported, never retried here ────────────────────────────────

async def test_a_failed_tick_is_recorded_and_not_retried(ledger, clock):
    """A scheduler with its own retry loop would multiply the supervisor's
    failure budget behind its back."""
    run = ledger.open_run(_goal())
    tick = _Tick(raises=RuntimeError("supervisor blew up"))
    runtime = _runtime(ledger, tick, clock)
    result = await runtime.sweep()
    assert tick.calls == [run.id]
    assert result.entries[0].reason == "tick_failed"
    assert result.entries[0].outcome == "RuntimeError"
    # and it is not due again until the interval elapses, exactly like a success
    clock.advance(60)
    await runtime.sweep()
    assert tick.calls == [run.id]


async def test_a_ledger_that_cannot_list_runs_sweeps_nothing_rather_than_raising(
    ledger, clock, monkeypatch
):
    monkeypatch.setattr(ledger, "list_runs", lambda **_kw: (_ for _ in ()).throw(OSError()))
    result = await _runtime(ledger, _Tick(), clock).sweep()
    assert result.entries == ()


# ── observability ────────────────────────────────────────────────────────────

async def test_the_snapshot_says_what_is_due_and_what_is_waiting_and_why(ledger, clock):
    due = ledger.open_run(_goal(goal_id="due"))
    blocked = ledger.open_run(_goal(goal_id="blocked"))
    ledger.record_step(blocked.id, kind="ask", summary="waiting",
                       outcome="queued", task_id=1)
    snap = _runtime(ledger, _Tick(), clock, hour=3).snapshot()
    assert snap["enabled"] is True
    assert snap["open_runs"] == 2
    assert snap["due"] == [due.id]
    assert snap["waiting"] == {blocked.id: "blocked"}
    assert snap["quiet_hours"] is True
    assert snap["night_window"] == [23, 6]


def test_sweep_summary_rolls_several_sweeps_into_counts():
    from agents.core.autonomy.schedule_runtime import SweepEntry, SweepResult

    a = SweepResult((SweepEntry("r1", True), SweepEntry("r2", False, "blocked")), 1.0)
    b = SweepResult((SweepEntry("r1", False, "not_due"), SweepEntry("r2", False, "blocked")), 2.0)
    assert sweep_summary([a, b]) == {
        "sweeps": 2, "ticked": 1, "skipped": {"blocked": 2, "not_due": 1},
    }


# ── construction ─────────────────────────────────────────────────────────────

def test_a_nonsense_config_is_refused_at_construction():
    for kwargs in (
        {"interval_seconds": 0},
        {"max_concurrent": 0},
        {"night_start": 24},
        {"night_end": -1},
    ):
        with pytest.raises(ValueError):
            ScheduleConfig(enabled=True, **kwargs)


# ── with the whole chain ─────────────────────────────────────────────────────

async def test_the_scheduler_drives_a_real_supervisor_to_a_blocked_run(ledger, clock):
    """End to end: the scheduler wakes the run, the supervisor queues one step for
    approval, and the next sweep leaves the now-blocked run alone."""
    from agents.core.autonomy.company_planner import ChecklistPlanner, PlanStep
    from agents.core.autonomy.company_supervisor import (
        CompanySupervisor,
        SupervisorConfig,
    )

    run = ledger.open_run(_goal())
    planner = ChecklistPlanner(
        [PlanStep(kind="research", summary="read the numbers", task={"agent": "jarvis"})],
        scope_kinds=frozenset({"research"}), ledger=ledger,
    )
    sup = CompanySupervisor(
        ledger, enqueue=lambda **_kw: 101, plan_next=planner,
        config=SupervisorConfig(enabled=True),
    )
    runtime = ScheduleRuntime(
        ledger, tick=sup.tick, config=ON, clock=clock, local_hour=lambda: 12
    )

    first = await runtime.sweep()
    assert first.entries[0].outcome == "stepped"
    assert ledger.get(run.id).status == "blocked"

    clock.advance(301)
    second = await runtime.sweep()
    assert second.skipped == {run.id: "blocked"}


# ── reading the answers before deciding what to wake ─────────────────────────

async def test_the_sweep_reconciles_before_it_lists_the_runs():
    """A run whose ask was answered overnight must be eligible in THIS pass, not
    a whole interval later: reconciling after the listing would mean every
    approval costs an extra interval of dead time."""
    order: list[str] = []

    class _Ledger:
        def list_runs(self, **_kw):
            order.append("list")
            return []

    runtime = ScheduleRuntime(
        _Ledger(),
        tick=lambda _rid: None,
        reconcile=lambda: order.append("reconcile"),
        config=ScheduleConfig(enabled=True),
    )
    await runtime.sweep()
    assert order == ["reconcile", "list"]


async def test_a_failing_reconciler_does_not_cost_the_sweep():
    """The runs it could not unblock stay blocked — which is where they were."""
    ticked: list[str] = []

    class _Run:
        id = "r1"
        status = "working"

    class _Ledger:
        def list_runs(self, **_kw):
            return [_Run()]

        def budget_state(self, _rid):
            return {"exceeded": ""}

    def _boom():
        raise RuntimeError("queue is down")

    runtime = ScheduleRuntime(
        _Ledger(),
        tick=lambda rid: ticked.append(rid),
        reconcile=_boom,
        config=ScheduleConfig(enabled=True),
    )
    result = await runtime.sweep()
    assert ticked == ["r1"]
    assert result.ticked == ("r1",)


async def test_a_disabled_scheduler_does_not_even_reconcile():
    """Default-off means off. Reading a queue is cheap, but a component that is
    switched off doing anything at all is how "default-off" stops being true."""
    calls: list[str] = []

    class _Ledger:
        def list_runs(self, **_kw):
            return []

    runtime = ScheduleRuntime(
        _Ledger(),
        tick=lambda _rid: None,
        reconcile=lambda: calls.append("reconcile"),
        config=ScheduleConfig(enabled=False),
    )
    await runtime.sweep()
    assert calls == []


async def test_a_scheduler_with_no_reconciler_behaves_exactly_as_before():
    ticked: list[str] = []

    class _Run:
        id = "r1"
        status = "working"

    class _Ledger:
        def list_runs(self, **_kw):
            return [_Run()]

        def budget_state(self, _rid):
            return {"exceeded": ""}

    runtime = ScheduleRuntime(
        _Ledger(), tick=lambda rid: ticked.append(rid),
        config=ScheduleConfig(enabled=True),
    )
    await runtime.sweep()
    assert ticked == ["r1"]


# ── H464: a run parked on real async work is not poked ───────────────────────

def _parked(ledger, clock, *, probe=None):
    from agents.core.autonomy.run_barriers import RunBarriers

    return RunBarriers(
        ledger, clock=clock, pid_probe=probe or (lambda _b: "alive"),
        proc_identity=lambda _pid: {"start": "1", "ns": "n", "boot": "b"},
    )


def _barrier_runtime(ledger, tick, clock, barriers):
    return ScheduleRuntime(
        ledger, tick=tick, config=ON, clock=clock, local_hour=lambda: 12,
        barrier_active=barriers.active,
    )


async def test_a_run_behind_a_deadline_barrier_is_waiting_and_not_ticked(ledger, clock):
    """The plan's first red: the run is waiting on a clock, so a tick is waste."""
    run = ledger.open_run(_goal())
    barriers = _parked(ledger, clock)
    barriers.request(run.id, {"kind": "deadline", "target": clock.now + 600}, source="planner")
    tick = _Tick()
    result = await _barrier_runtime(ledger, tick, clock, barriers).sweep()
    assert result.skipped == {run.id: "waiting"}
    assert tick.calls == []
    assert ledger.get(run.id).steps_used == 0


async def test_an_elapsed_deadline_barrier_clears_and_the_run_is_ticked(ledger, clock):
    run = ledger.open_run(_goal())
    barriers = _parked(ledger, clock)
    barriers.request(run.id, {"kind": "deadline", "target": clock.now + 600}, source="planner")
    tick = _Tick()
    runtime = _barrier_runtime(ledger, tick, clock, barriers)
    await runtime.sweep()
    clock.advance(601)
    result = await runtime.sweep()
    assert result.ticked == (run.id,)
    assert ledger.get(run.id).barrier is None
    cleared = [e for e in ledger.events(run.id) if e["kind"] == "barrier.cleared"]
    assert cleared and cleared[0]["detail"]["why"] == "elapsed"


async def test_a_dead_pid_clears_on_the_next_sweep(ledger, clock):
    run = ledger.open_run(_goal())
    answer = {"now": "alive"}
    barriers = _parked(ledger, clock, probe=lambda _b: answer["now"])
    barriers.register_process(run.id, 4242, label="npm run build")
    barriers.request(run.id, {"kind": "pid", "target": 4242}, source="hub")
    tick = _Tick()
    runtime = _barrier_runtime(ledger, tick, clock, barriers)
    assert (await runtime.sweep()).skipped == {run.id: "waiting"}
    answer["now"] = "dead"
    assert (await runtime.sweep()).ticked == (run.id,)
    assert ledger.events(run.id)[0]["detail"]["why"] == "exited"


async def test_a_barrier_check_that_raises_does_not_wedge_the_run(ledger, clock):
    run = ledger.open_run(_goal())

    def _boom(_run_id):
        raise RuntimeError("probe exploded")

    tick = _Tick()
    runtime = ScheduleRuntime(ledger, tick=tick, config=ON, clock=clock,
                              local_hour=lambda: 12, barrier_active=_boom)
    result = await runtime.sweep()
    assert result.ticked == (run.id,)


async def test_a_wall_clock_budget_spent_behind_a_barrier_reads_budget_spent(ledger, clock):
    """Every barrier is capped by the run's own wall-clock budget, so once that is
    spent the honest reason comes back — and the scheduler, which never ticks a
    spent run, clears the barrier itself (round 2, N3). (That the budget is checked
    FIRST is pinned by the steps-budget test below: the cap cannot cover a steps
    budget.)"""
    run = ledger.open_run(_goal(), budget=Budget(max_seconds=900))
    barriers = _parked(ledger, clock)
    barriers.request(run.id, {"kind": "deadline", "target": clock.now + 86_400},
                     source="planner")
    runtime = _barrier_runtime(ledger, _Tick(), clock, barriers)
    assert runtime.due(ledger.get(run.id), now=clock.now) == "waiting"
    clock.advance(900)
    assert runtime.due(ledger.get(run.id), now=clock.now) == "budget_spent"
    assert ledger.get(run.id).barrier is not None           # a status read writes nothing
    runtime.snapshot()
    assert ledger.get(run.id).barrier is not None           # nor does the HUD's snapshot
    await runtime.sweep()
    assert ledger.get(run.id).barrier is None               # the sweep's skip clears it
    assert ledger.events(run.id)[0]["detail"] == {
        "id": ledger.events(run.id)[1]["detail"]["id"], "why": "budget_spent",
        "by": "scheduler"}


async def test_waiting_is_a_named_skip_reason_and_the_order_is_pinned():
    from agents.core.autonomy.schedule_runtime import SKIP_REASONS

    assert SKIP_REASONS.index("blocked") < SKIP_REASONS.index("waiting")
    assert SKIP_REASONS.index("budget_spent") < SKIP_REASONS.index("waiting")


async def test_a_blocked_run_reads_blocked_even_with_a_barrier_check_wired(ledger, clock):
    run = ledger.open_run(_goal())
    ledger.record_step(run.id, kind="ask", summary="waiting", outcome="queued", task_id=1)
    asked: list[str] = []
    runtime = ScheduleRuntime(ledger, tick=_Tick(), config=ON, clock=clock,
                              local_hour=lambda: 12,
                              barrier_active=lambda rid: asked.append(rid) or True)
    assert runtime.due(ledger.get(run.id), now=clock.now) == "blocked"
    assert asked == []


async def test_a_spent_steps_budget_is_budget_spent_even_behind_a_barrier(ledger, clock):
    """H464 review F9: the barrier's cap only covers the wall-clock budget. A steps
    budget spent while the run is parked on a far-off clock must read
    ``budget_spent``, never ``waiting`` — so the budget is checked first."""
    run = ledger.open_run(_goal(), budget=Budget(max_steps=1))
    barriers = _parked(ledger, clock)
    barriers.request(run.id, {"kind": "deadline", "target": clock.now + 3_600},
                     source="planner")
    ledger.record_step(run.id, kind="research", summary="landed", outcome="ok", task_id=5)
    assert barriers.active(run.id) is True
    runtime = _barrier_runtime(ledger, _Tick(), clock, barriers)
    assert runtime.due(ledger.get(run.id), now=clock.now) == "budget_spent"


async def test_a_budget_spent_skip_clears_the_barrier_it_carries(ledger, clock):
    """H464 review round 2, N3: a spent run is never ticked, so the barrier check never
    runs on it. The scheduler clears the barrier itself (compare-and-clear), so the
    record stops saying "waiting" and the audit says why and who."""
    run = ledger.open_run(_goal(), budget=Budget(max_steps=1))
    barriers = _parked(ledger, clock)
    barriers.request(run.id, {"kind": "deadline", "target": clock.now + 3_600},
                     source="planner")
    barrier_id = ledger.get(run.id).barrier["id"]
    ledger.record_step(run.id, kind="research", summary="landed", outcome="ok", task_id=5)
    tick = _Tick()
    result = await _barrier_runtime(ledger, tick, clock, barriers).sweep()
    assert result.skipped == {run.id: "budget_spent"} and tick.calls == []
    assert ledger.get(run.id).barrier is None
    latest = ledger.events(run.id)[0]
    assert (latest["kind"], latest["detail"]) == (
        "barrier.cleared", {"id": barrier_id, "why": "budget_spent", "by": "scheduler"})


async def test_a_budget_spent_skip_leaves_a_newer_barrier_alone(ledger, clock):
    """N3: compare-and-clear — the scheduler clears the barrier it read, never one set
    after it (``run`` is the listed snapshot)."""
    run = ledger.open_run(_goal(), budget=Budget(max_steps=1))
    barriers = _parked(ledger, clock)
    barriers.request(run.id, {"kind": "deadline", "target": clock.now + 3_600},
                     source="planner")
    stale = ledger.get(run.id)
    barriers.clear(run.id)
    barriers.request(run.id, {"kind": "deadline", "target": clock.now + 1_800}, source="hub")
    newer = ledger.get(run.id).barrier["id"]
    ledger.record_step(run.id, kind="research", summary="landed", outcome="ok", task_id=5)
    runtime = _barrier_runtime(ledger, _Tick(), clock, barriers)
    assert runtime.due(stale, now=clock.now) == "budget_spent"
    assert ledger.get(run.id).barrier["id"] == newer
