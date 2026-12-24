"""H620 — scheduled work in the two nights when the clock is changed: a reminder is sent once and to each
destination once, also when the hub was down, was started again, or the job was paused around the hour
that comes twice or not at all.

A real job store, two real destinations of a job, the fallback ticker driven minute by minute, the
timer that the live scheduler uses, and a real APScheduler for the registration.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from agents.core.autonomy import jobs as jobs_module
from agents.core.autonomy import nl_schedule
from agents.core.autonomy.jobs import schedule_trigger
from tests.test_jobs_text_delivery import rig  # noqa: F401

BUCHAREST = ZoneInfo("Europe/Bucharest")
BACK = datetime(2026, 10, 25, tzinfo=UTC)       # 04:00 becomes 03:00 at 01:00Z: 03:30 is 00:30Z, then 01:30Z
FORWARD = datetime(2026, 3, 29, tzinfo=UTC)     # 03:00 becomes 04:00 at 01:00Z: 03:30 does not come
FIRST, SECOND = BACK + timedelta(minutes=30), BACK + timedelta(minutes=90)


def _fires(cron: str, start: datetime, hours: float, zone=BUCHAREST) -> list[str]:
    """When the live scheduler would run *cron*: it asks the trigger for the time after the last one."""
    trigger, end = schedule_trigger(cron, zone), start + timedelta(hours=hours)
    due, out = trigger.get_next_fire_time(None, start), []
    while due is not None and due.astimezone(UTC) < end:
        out.append(due.astimezone(UTC).strftime("%H:%MZ"))
        assert due.utcoffset() == due.astimezone(UTC).astimezone(zone).utcoffset(), "a time the clock really shows"
        due = trigger.get_next_fire_time(due, due.astimezone(UTC) + timedelta(seconds=1))
    return out


@pytest.fixture
def night(rig):  # noqa: F811
    """A daily 03:30 reminder with two destinations, created two days before the clock goes back."""
    start, channels = rig

    def open_hub():
        runner = start()
        runner._pinned_timezone = BUCHAREST
        return runner

    runner = open_hub()
    job = runner.create(name="pills", schedule_text="30 3 * * *", action={"type": "remind", "message": "pills"},
                        options={"deliver": ["first", "telegram"]})
    _as_of(runner, job.id, BACK - timedelta(days=2))
    return open_hub, runner, job.id, channels


def _as_of(runner, job_id: str, at: datetime) -> None:
    """The row as if it had last been touched *at*."""
    with runner.store._lock:
        runner.store._conn.execute("UPDATE jobs SET created_at=?, updated_at=? WHERE id=?",
                                   (at.isoformat(), at.isoformat(), job_id))
        runner.store._conn.commit()


async def _minutes(runner, start: datetime, end: datetime) -> int:
    ran = 0
    while start < end:
        ran += len(await runner.tick(now=start))
        start += timedelta(minutes=1)
    return ran


# ── what a schedule means in those nights ───────────────────────────────────────────

@pytest.mark.parametrize("cron, back, forward", [
    ("30 3 * * *", ["00:30Z"], ["01:30Z"]),                              # once; the skipped one an hour later
    ("*/15 3 * * *", ["00:00Z", "00:15Z", "00:30Z", "00:45Z"], ["01:00Z", "01:15Z", "01:30Z", "01:45Z"]),
    ("30 2,3,4 * * *", ["00:30Z", "02:30Z"], ["00:30Z", "01:30Z"]),      # 02:30 of the first night is before midnight UTC
    ("0 */3 * * *", ["00:00Z"], ["01:00Z"]),
    ("0 * * * *", ["00:00Z", "01:00Z", "02:00Z"], ["00:00Z", "01:00Z", "02:00Z"]),       # every hour is every hour
    ("*/30 0-23 * * *", ["00:00Z", "00:30Z", "01:00Z", "01:30Z", "02:00Z", "02:30Z"],
     ["00:00Z", "00:30Z", "01:00Z", "01:30Z", "02:00Z", "02:30Z"]),
])
def test_a_named_hour_comes_once_and_every_hour_follows_real_time(cron, back, forward):
    assert _fires(cron, BACK, 3) == back
    assert _fires(cron, FORWARD, 3) == forward


def test_the_days_around_and_a_zone_without_changes_are_as_before():
    assert _fires("30 3 * * *", BACK - timedelta(days=1), 72) == ["00:30Z", "00:30Z", "01:30Z"]
    assert _fires("30 3 * * *", FORWARD - timedelta(days=1), 72) == ["01:30Z", "01:30Z", "00:30Z"]
    assert _fires("30 3 * * *", BACK, 48, zone=ZoneInfo("UTC")) == ["03:30Z", "03:30Z"]
    half = ZoneInfo("Australia/Lord_Howe")                       # half an hour back, on 2026-04-05
    assert _fires("45 1 * * *", datetime(2026, 4, 4, 12, tzinfo=UTC), 24, zone=half) == ["14:45Z"]


@pytest.mark.parametrize("cron, start, days, zone, times", [
    ("0 0 * * *", "2026-03-28T12:00Z", 3, "Europe/Bucharest", ["22:00Z", "21:00Z", "21:00Z"]),
    ("30 0 1 * *", "2026-03-02T00:00Z", 31, "Europe/Bucharest", ["21:30Z"]),     # April 1, not a month later
    ("0 * 1 4 *", "2026-03-28T12:00Z", 3.5, "Europe/Bucharest", ["21:00Z", "22:00Z", "23:00Z"]),
    ("0 0 * * *", "2026-04-23T12:00Z", 2, "Africa/Cairo", ["22:00Z", "21:00Z"]),  # there midnight itself is skipped
])
def test_the_first_hour_of_a_day_after_the_clock_went_forward_is_not_left_out(cron, start, days, zone, times):
    start, zone = datetime.fromisoformat(start), ZoneInfo(zone)
    assert _fires(cron, start, days * 24, zone=zone) == times
    owed, _cadence = jobs_module.last_missed_slot(
        SimpleNamespace(cron=cron), start + timedelta(days=days, minutes=-1), zone, start)
    assert owed.strftime("%H:%MZ") == times[-1], "a hub that was off then finds it missed"


async def test_the_live_scheduler_gets_the_same_times(night, monkeypatch):
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    _open, runner, job_id, _channels = night
    scheduler = AsyncIOScheduler(timezone=UTC)
    monkeypatch.setattr(runner, "_scheduler", lambda: scheduler)
    scheduler.start(paused=True)
    try:
        runner.register(runner.store.get(job_id))
        timer = scheduler.get_job(f"job-{job_id}")
        assert timer.trigger.get_next_fire_time(None, FIRST).astimezone(UTC) == FIRST
        assert timer.trigger.get_next_fire_time(FIRST, FIRST + timedelta(seconds=1)).astimezone(UTC) == (
            FIRST + timedelta(days=1, hours=1)), "03:30 the next day, with the new clock"
    finally:
        scheduler.shutdown(wait=False)


# ── one reminder ────────────────────────────────────────────────────────────────────

async def test_a_daily_reminder_is_sent_once_when_the_clock_goes_back(night):
    _open, runner, job_id, channels = night
    assert await _minutes(runner, BACK, BACK + timedelta(hours=2)) == 1
    assert channels["first"].sent == channels["telegram"].sent == ["pills"]
    assert len(runner.store.runs(job_id)) == 1


async def test_a_restart_between_the_two_times_sends_nothing_again(night):
    open_hub, runner, job_id, channels = night
    assert await _minutes(runner, BACK, BACK + timedelta(minutes=45)) == 1
    runner.store.close()
    again = open_hub()
    assert again.fire_overdue_jobs(now=BACK + timedelta(minutes=50)) == []
    assert await _minutes(again, BACK + timedelta(minutes=50), BACK + timedelta(hours=2)) == 0
    assert channels["first"].sent == ["pills"] and len(again.store.runs(job_id)) == 1


async def test_a_refused_destination_is_sent_after_the_change_and_the_other_is_left_alone(night):
    open_hub, runner, job_id, channels = night
    channels["telegram"].result = "refused"
    assert await _minutes(runner, BACK, BACK + timedelta(minutes=40)) == 1
    runner.store.close()
    again = open_hub()
    channels["telegram"].result = "ok"
    [failed] = again.store.deliveries.list(job_id=job_id, open_only=True)
    done = await again.text_delivery.review(failed["id"], failed["revision"], "retry")
    assert (done["status"], done["attempts"]) == ("sent", 2)
    assert await _minutes(again, BACK + timedelta(minutes=80), BACK + timedelta(hours=2)) == 0
    assert channels["first"].sent == ["pills"] and channels["telegram"].sent == ["pills"] * 2
    assert len(again.store.runs(job_id)) == 1, "the retry sent the saved text and ran nothing"


@pytest.mark.parametrize("resumed", [None, BACK + timedelta(minutes=50), SECOND + timedelta(minutes=5)])
async def test_a_paused_job_sends_nothing_and_owes_nothing_when_it_goes_on(night, resumed):
    _open, runner, job_id, channels = night
    runner.store.pause(job_id, "owner paused")
    assert await _minutes(runner, BACK, resumed or BACK + timedelta(hours=2)) == 0
    if resumed:
        runner.store.resume(job_id)
        _as_of(runner, job_id, resumed)
        assert runner.fire_overdue_jobs(now=resumed + timedelta(minutes=1)) == []
        assert await _minutes(runner, resumed, BACK + timedelta(hours=2)) == 0
    assert channels["first"].sent == [] and runner.store.runs(job_id) == []


@pytest.mark.parametrize("down, up, action", [
    (0, 100, "missed"),          # the only 03:30 is 70 minutes old when the hub is back at the second 03:40
    (0, 40, "queued"),           # back ten minutes after it, in the first pass
    (45, 100, None),             # it had run before the hub went down
])
async def test_a_hub_that_was_down_around_the_change_owes_one_run_at_most(night, monkeypatch, down, up, action):
    open_hub, runner, job_id, channels = night
    monkeypatch.setattr(jobs_module, "CATCH_UP_GRACE_MAX_S", 1800)
    ran = await _minutes(runner, BACK, BACK + timedelta(minutes=down))
    runner.store.close()
    again = open_hub()
    outcomes = again.fire_overdue_jobs(now=BACK + timedelta(minutes=up))
    assert [(row["slot"], row["action"]) for row in outcomes] == ([(FIRST.isoformat(), action)] if action else [])
    assert again.fire_overdue_jobs(now=BACK + timedelta(minutes=up)) == [], "a second start owes nothing more"
    await again.drain_manual()
    assert await _minutes(again, BACK + timedelta(minutes=up), BACK + timedelta(hours=3)) == 0
    sent = ran + (action == "queued")
    assert channels["first"].sent == ["pills"] * sent and channels["telegram"].sent == ["pills"] * sent


async def test_a_time_that_does_not_come_in_spring_is_one_reminder_an_hour_later(night):
    _open, runner, job_id, channels = night
    _as_of(runner, job_id, FORWARD - timedelta(days=2))
    assert await _minutes(runner, FORWARD, FORWARD + timedelta(minutes=90)) == 0
    assert await _minutes(runner, FORWARD + timedelta(minutes=90), FORWARD + timedelta(hours=4)) == 1
    assert channels["first"].sent == channels["telegram"].sent == ["pills"]
    [run] = runner.store.runs(job_id)
    assert run.status == "ok"


@pytest.mark.parametrize("asked, minute", [
    ("2026-10-25T03:30+03:00", 30), ("2026-10-25T03:30+02:00", 90),      # the two times the editor offers
    ("2026-10-25T02:30+03:00", -30), ("2026-10-25T04:30+02:00", 150),
])
async def test_a_one_time_reminder_runs_at_the_one_of_the_two_times_that_was_chosen(rig, monkeypatch, asked, minute):  # noqa: F811
    start, channels = rig
    runner = start()
    runner._pinned_timezone = BUCHAREST
    monkeypatch.setattr(nl_schedule, "datetime", _Clock)                 # it is chosen the day before
    monkeypatch.setattr(_Clock, "at", BACK - timedelta(days=1))
    job = runner.create(name="once", schedule_text=asked, action={"type": "remind", "message": "once"},
                        options={"deliver": ["first"]})
    due = BACK + timedelta(minutes=minute)
    assert jobs_module.run_at(job.cron) == due
    assert await _minutes(runner, BACK - timedelta(hours=1), due) == 0
    assert await _minutes(runner, due, due + timedelta(minutes=1)) == 1
    assert await _minutes(runner, due + timedelta(minutes=1), BACK + timedelta(hours=3)) == 0
    assert channels["first"].sent == ["once"]


@pytest.mark.parametrize("failure, again_after_resume", [("refused", True), ("lost", False)])
async def test_a_job_paused_with_an_open_delivery_sends_nothing_over_the_change(night, failure, again_after_resume):
    """One destination got the first 03:30, the other did not or nobody knows. While the job is paused nothing goes
    out. Afterwards the open one can be sent again only when it is known that nothing arrived."""
    open_hub, runner, job_id, channels = night
    channels["telegram"].result = failure
    assert await _minutes(runner, BACK, BACK + timedelta(minutes=40)) == 1
    runner.store.pause(job_id, "owner paused")
    runner.store.close()
    again = open_hub()
    channels["telegram"].result = "ok"
    [row] = again.store.deliveries.list(job_id=job_id, open_only=True)

    async def refused():
        assert again.text_delivery.public(row)["can_retry"] is False
        with pytest.raises(ValueError):
            await again.text_delivery.review(row["id"], row["revision"], "retry")

    assert again.fire_overdue_jobs(now=BACK + timedelta(minutes=80)) == []
    await refused()
    assert await _minutes(again, BACK + timedelta(minutes=80), SECOND + timedelta(minutes=5)) == 0
    assert again.store.get(job_id).paused_reason == "owner paused"
    again.store.resume(job_id)
    if again_after_resume:
        await again.text_delivery.review(row["id"], row["revision"], "retry")
    else:
        await refused()
        await again.text_delivery.review(row["id"], row["revision"], "acknowledge")
    assert again.store.deliveries.list(job_id=job_id, open_only=True) == []
    assert await _minutes(again, SECOND + timedelta(minutes=5), BACK + timedelta(hours=3)) == 0
    assert channels["first"].sent == ["pills"] and channels["telegram"].sent == ["pills"] * (1 + again_after_resume)
    assert len(again.store.runs(job_id)) == 1


# ── a timer and a clock that is set back ────────────────────────────────────────────

class _Clock(datetime):
    at = FIRST

    @classmethod
    def now(cls, tz=None):
        return cls.at.astimezone(tz) if tz else cls.at.replace(tzinfo=None)


async def test_one_scheduled_time_runs_once_also_when_its_timer_fires_twice(night, monkeypatch):
    """Two processes have the timer, or the computer's clock is set back a few minutes and passes the time again."""
    _open, runner, job_id, channels = night
    monkeypatch.setattr(jobs_module, "datetime", _Clock)
    first = await runner.fire_scheduled(job_id, "30 3 * * *")
    _Clock.at = FIRST + timedelta(seconds=20)
    again = await runner.fire_scheduled(job_id, "30 3 * * *")
    _Clock.at = SECOND                                    # an old timer, set before this rule, at the second 03:30
    late = await runner.fire_scheduled(job_id, "30 3 * * *")
    _Clock.at = FIRST
    assert [run.status for run in (first, again, late)] == ["ok", "skipped", "skipped"]
    assert channels["first"].sent == ["pills"] and len(runner.store.runs(job_id)) == 1


async def test_an_hourly_job_runs_in_both_hours(rig):  # noqa: F811
    start, channels = rig
    runner = start()
    runner._pinned_timezone = BUCHAREST
    job = runner.create(name="air", schedule_text="0 * * * *", action={"type": "remind", "message": "air"},
                        options={"deliver": ["first"]})
    _as_of(runner, job.id, BACK - timedelta(minutes=30))
    assert await _minutes(runner, BACK, BACK + timedelta(hours=2, minutes=5)) == 3
    assert channels["first"].sent == ["air"] * 3
