"""H459 — slots the hub was down for are caught up once at boot, within a grace window
that scales with the job's cadence; older slots are recorded as missed, never replayed
in a burst, and a slot is never run twice."""
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from agents.core.autonomy.jobs import (
    CATCH_UP_GRACE_MAX_S,
    CATCH_UP_GRACE_MIN_S,
    JobRunner,
    JobStore,
    catch_up_grace,
)

DAY0 = datetime(2026, 11, 10, tzinfo=UTC)


@pytest.fixture
def env(tmp_path, monkeypatch):
    from agents.core import settings_db

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    settings_db.init_db(force=True)
    store = JobStore(tmp_path / "jobs.db")
    prompts = []

    async def detailed(prompt, **kwargs):
        prompts.append(prompt)
        return "done", None

    runner = JobRunner(store, orch=SimpleNamespace(process_detailed=detailed), scheduler=lambda: None,
                       quiet=lambda: False)
    runner._pinned_timezone = ZoneInfo("UTC")
    yield store, runner, prompts
    store.close()


def _job(store, cron, *, at, prompt="report"):
    job = store.create(name="j", schedule_text=cron, action={"type": "ask", "prompt": prompt, "deliver": False})
    stamp = at.isoformat()
    with store._lock:
        store._conn.execute("UPDATE jobs SET created_at=?, updated_at=? WHERE id=?", (stamp, stamp, job.id))
        store._conn.commit()
    return store.get(job.id)


def test_grace_scales_with_cadence():
    assert catch_up_grace(None) == CATCH_UP_GRACE_MAX_S
    assert catch_up_grace(3600) == 1800
    assert catch_up_grace(60) == CATCH_UP_GRACE_MIN_S
    assert catch_up_grace(7 * 86400) == CATCH_UP_GRACE_MAX_S


@pytest.mark.asyncio
async def test_a_recent_missed_slot_runs_once(env):
    store, runner, prompts = env
    job = _job(store, "0 9 * * *", at=DAY0 + timedelta(hours=8))
    now = DAY0 + timedelta(hours=10)                     # the 09:00 slot passed while down
    outcomes = runner.fire_overdue_jobs(now=now)
    assert [(o["job_id"], o["action"], o["slot"]) for o in outcomes] == [
        (job.id, "queued", (DAY0 + timedelta(hours=9)).isoformat())]
    assert outcomes[0]["request"]["status"] == "queued"
    await runner.drain_manual()
    assert len(prompts) == 1, store.runs(job.id, limit=3)
    # A second boot (or a second process) does not run the same slot again.
    assert runner.fire_overdue_jobs(now=now) == []
    await runner.drain_manual()
    assert len(prompts) == 1


def test_a_slot_older_than_its_window_is_recorded_as_missed(env):
    store, runner, _prompts = env
    job = _job(store, "0 9 * * *", at=DAY0 + timedelta(hours=8))
    now = DAY0 + timedelta(hours=9 + 7)                  # 7 h late; daily window is 6 h
    outcomes = runner.fire_overdue_jobs(now=now)
    assert [o["action"] for o in outcomes] == ["missed"]
    run = store.runs(job.id, limit=1)[0]
    assert run.status == "skipped" and "missed while the hub was down" in run.summary
    assert store.dispatch.outstanding() == []
    assert runner.fire_overdue_jobs(now=now) == []       # recorded once


def test_only_the_newest_slot_is_owed_never_a_burst(env):
    store, runner, _prompts = env
    _job(store, "0 */2 * * *", at=DAY0)                   # every two hours
    now = DAY0 + timedelta(days=3, minutes=20)            # down three days
    outcomes = runner.fire_overdue_jobs(now=now)
    assert len(outcomes) == 1 and outcomes[0]["action"] == "queued"
    assert outcomes[0]["slot"] == (DAY0 + timedelta(days=3)).isoformat()


@pytest.mark.parametrize("late_minutes, action", [(20, "queued"), (45, "missed")])
def test_hourly_window_is_half_the_cadence(env, late_minutes, action):
    store, runner, _prompts = env
    _job(store, "0 * * * *", at=DAY0)
    outcomes = runner.fire_overdue_jobs(now=DAY0 + timedelta(hours=5, minutes=late_minutes))
    assert [o["action"] for o in outcomes] == [action]


def test_frequent_paused_held_and_already_active_jobs_are_not_caught_up(env, monkeypatch):
    store, runner, _prompts = env
    _job(store, "*/5 * * * *", at=DAY0)                   # next slot is minutes away anyway
    paused = _job(store, "0 9 * * *", at=DAY0)
    store.pause(paused.id, "owner")
    ran = _job(store, "0 9 * * *", at=DAY0)
    stamp = (DAY0 + timedelta(hours=9, minutes=1)).isoformat()
    store.record_run(ran.id, started_at=stamp, finished_at=stamp, status="skipped", summary="emergency stop")
    edited = _job(store, "0 9 * * *", at=DAY0)
    with store._lock:                                     # edited after the slot: nothing owed
        store._conn.execute("UPDATE jobs SET updated_at=? WHERE id=?",
                            ((DAY0 + timedelta(hours=9, minutes=30)).isoformat(), edited.id))
        store._conn.commit()
    now = DAY0 + timedelta(hours=10)
    assert runner.fire_overdue_jobs(now=now) == []
    fresh = _job(store, "0 9 * * *", at=DAY0)
    monkeypatch.setattr(runner, "_held", lambda: True)    # safe mode catches nothing up
    assert runner.fire_overdue_jobs(now=now) == []
    monkeypatch.setattr(runner, "_held", lambda: False)
    assert [o["job_id"] for o in runner.fire_overdue_jobs(now=now)] == [fresh.id]


def _one_shot(store, when, *, created):
    job = _job(store, "0 9 * * *", at=created)
    with store._lock:
        store._conn.execute("UPDATE jobs SET cron=? WHERE id=?", ("@at " + when.isoformat(), job.id))
        store._conn.commit()
    return store.get(job.id)


class _Running:
    running = True

    def add_job(self, *args, **kwargs):
        pass

    def get_jobs(self):
        return []

    def remove_job(self, *args):
        pass


@pytest.mark.parametrize("late, action, live", [
    (timedelta(minutes=2), None, True),        # the running scheduler's misfire window runs it
    (timedelta(minutes=3), "queued", False),   # review r6(c): no scheduler, nothing else would
    (timedelta(hours=1), "queued", True),
    (timedelta(hours=7), "missed", True)])
def test_one_shot_missed_while_down(env, late, action, live):
    store, runner, _prompts = env
    if live:
        runner._scheduler = lambda: _Running()
    when = DAY0 + timedelta(hours=9)
    job = _one_shot(store, when, created=DAY0)
    outcomes = runner.fire_overdue_jobs(now=when + late)
    assert [o["action"] for o in outcomes] == ([] if action is None else [action])
    if action:
        assert outcomes[0]["job_id"] == job.id


# Review repro r6(a): a forward clock at boot must not raise the fallback ticker's
# high-water mark and so starve the real slots.
@pytest.mark.asyncio
async def test_forward_clock_at_boot_does_not_block_real_slots(env):
    store, runner, prompts = env
    job = _job(store, "0 9 * * *", at=DAY0 + timedelta(hours=8))
    runner.fire_overdue_jobs(now=DAY0 + timedelta(days=30, hours=10))   # RTC/NTP glitch
    await runner.drain_manual()
    before = len(prompts)
    await runner.tick(now=DAY0 + timedelta(days=1, hours=9))           # real 09:00 next day
    assert len(prompts) == before + 1, store.runs(job.id, limit=5)


def test_a_clock_ahead_of_the_wall_clock_catches_nothing_up(env):
    store, runner, _prompts = env
    _job(store, "0 9 * * *", at=DAY0)
    future = datetime.now(UTC) + timedelta(days=2)
    assert runner.fire_overdue_jobs(now=future) == []
    assert store.dispatch.outstanding() == []


# Review repro r6(b): an enqueue refusal must not consume the slot.
@pytest.mark.parametrize(("hour", "expected"), [(10, "queued"), (16, "missed")])
def test_interrupted_catch_up_can_finish_once_after_reopen(env, monkeypatch, hour, expected):
    store, runner, _ = env
    job = _job(store, "0 9 * * *", at=DAY0 + timedelta(hours=8))
    now = DAY0 + timedelta(hours=hour)
    if expected == "queued":
        def interrupted(*args):
            raise RuntimeError("interrupted before queue commit")

        monkeypatch.setattr(store.dispatch, "_get_unlocked", interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            runner.fire_overdue_jobs(now=now)
    else:
        store._conn.execute("""CREATE TEMP TRIGGER fail_history BEFORE INSERT ON job_runs
            BEGIN SELECT RAISE(ABORT, 'interrupted before history commit'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
            runner.fire_overdue_jobs(now=now)

    reopened = JobStore(store._path)
    try:
        retry = JobRunner(reopened, orch=SimpleNamespace(), scheduler=lambda: None, quiet=lambda: False)
        retry._pinned_timezone = ZoneInfo("UTC")
        assert [o["action"] for o in retry.fire_overdue_jobs(now=now)] == [expected]
        assert retry.fire_overdue_jobs(now=now) == []
        assert len(reopened.dispatch.outstanding()) == int(expected == "queued")
        assert len(reopened.runs(job.id, limit=3)) == int(expected == "missed")
    finally:
        reopened.close()


@pytest.mark.parametrize(("hour", "minute", "slot_hour", "late_minutes", "action"), [
    (0, 40, 0, 10, "queued"),
    (1, 15, 0, 45, "queued"),
    (1, 40, 0, 70, "queued"),       # H620: 03:30 comes twice and counts once, the first time
    (7, 0, 0, 390, "missed"),
])
def test_bucharest_restart_uses_elapsed_time_across_the_repeated_hour(
    env, hour, minute, slot_hour, late_minutes, action,
):
    store, runner, _ = env
    runner._pinned_timezone = ZoneInfo("Europe/Bucharest")
    day = datetime(2026, 10, 25, tzinfo=UTC)
    _job(store, "30 3 * * *", at=day - timedelta(hours=12))
    result = runner.fire_overdue_jobs(now=day + timedelta(hours=hour, minutes=minute))
    assert [(r["slot"], r["late_s"], r["action"]) for r in result] == [
        ((day + timedelta(hours=slot_hour, minutes=30)).isoformat(), late_minutes * 60, action)
    ]


def test_time_until_first_and_second_bucharest_slots_counts_real_seconds(env):
    store, runner, _ = env
    runner._pinned_timezone = ZoneInfo("Europe/Bucharest")
    day = datetime(2026, 10, 25, tzinfo=UTC)
    job = _job(store, "30 3 * * *", at=day - timedelta(hours=12))
    assert runner.slot_timing(job, now=day) == (1800, 90000)                 # H620: the next one is tomorrow's,
    assert runner.slot_timing(job, now=day + timedelta(minutes=45)) == (89100, 86400)   # 25 hours after the first


def test_enqueue_refusal_does_not_consume_the_slot(env, monkeypatch):
    store, runner, _ = env
    _job(store, "0 9 * * *", at=DAY0 + timedelta(hours=8))
    now = DAY0 + timedelta(hours=10)
    real = store.dispatch.enqueue

    def full(*a, **k):
        raise ValueError("manual request capacity reached; wait for queued work")

    monkeypatch.setattr(store.dispatch, "enqueue", full)
    assert runner.fire_overdue_jobs(now=now) == []
    monkeypatch.setattr(store.dispatch, "enqueue", real)
    assert [o["action"] for o in runner.fire_overdue_jobs(now=now)] == ["queued"]


def test_catch_up_is_capped_per_boot(env, monkeypatch):
    from agents.core.autonomy import jobs as jobs_module

    store, runner, _ = env
    monkeypatch.setattr(jobs_module, "CATCH_UP_MAX_PER_BOOT", 2)
    for _ in range(3):
        _job(store, "0 9 * * *", at=DAY0 + timedelta(hours=8))
    actions = sorted(o["action"] for o in runner.fire_overdue_jobs(now=DAY0 + timedelta(hours=10)))
    assert actions == ["missed", "queued", "queued"]


def test_window_follows_the_crons_own_period_not_the_weekend_gap(env):
    store, runner, _ = env
    friday = datetime(2026, 11, 13, tzinfo=UTC)
    _job(store, "0 9 * * 1-5", at=friday)                # weekdays at 09:00
    # Friday 09:00 missed, now Friday 17:00: 8 h late. The daily period gives a 6 h window
    # (the 3-day gap to Monday would have allowed it).
    outcomes = runner.fire_overdue_jobs(now=friday + timedelta(hours=17))
    assert [o["action"] for o in outcomes] == ["missed"]


@pytest.mark.asyncio
async def test_a_catch_up_obeys_pause_and_the_guards_when_it_drains(env):
    store, runner, prompts = env
    job = _job(store, "0 9 * * *", at=DAY0)
    runner.fire_overdue_jobs(now=DAY0 + timedelta(hours=10))
    store.pause(job.id, "owner paused before the drain")
    await runner.drain_manual()
    assert prompts == []
    assert store.runs(job.id, limit=1)[0].summary.startswith("paused")


def test_register_all_catches_up_and_a_failure_never_blocks_scheduling(env, monkeypatch):
    store, runner, _prompts = env
    added = []

    class Sched:
        running = True

        def add_job(self, func, trigger, **kwargs):
            added.append(kwargs.get("id"))

        def get_jobs(self):
            return []

    runner._scheduler = lambda: Sched()
    _job(store, "0 9 * * *", at=DAY0)
    called = []
    monkeypatch.setattr(runner, "fire_overdue_jobs", lambda now=None: called.append(1) or [])
    assert runner.register_all() == 1 and called == [1]

    def broken(now=None):
        raise RuntimeError("clock unreadable")

    monkeypatch.setattr(runner, "fire_overdue_jobs", broken)
    assert runner.register_all() == 1
