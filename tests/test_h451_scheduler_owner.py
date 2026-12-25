"""H451: who owns a profile's scheduler, whether it is alive, and what an ended owner left open.

The shipped runtime coordinator (scripts/coordinator.py) runs a job on the same profile while
a hub starts, as in the Docker and systemd installs. It is then killed. The other tests cover
a second process that is not the owner, job times that two processes share, backups, and
identities that cannot be trusted.
"""

import asyncio
import contextlib
import io
import json
import os
import subprocess
import sys
import tarfile
import textwrap
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from agents.core import backup, data_purge, exec_cache, scheduler_health
from agents.core.autonomy import jobs, jobs_owner
from agents.core.autonomy.jobs import JobRunner, JobStore
from agents.core.heartbeat import HeartbeatScheduler
from agents.core.vault import _file_lock_os

REPO = Path(__file__).resolve().parent.parent
ADMIN = {"x-admin-token": "secret"}
REMINDER = {"type": "remind", "message": "private message"}

# The real coordinator. Only the job's effect is replaced, by one that never ends.
COORDINATOR = textwrap.dedent("""
    import asyncio
    from agents.core.autonomy.jobs import JobRunner, JobStore
    from scripts import coordinator

    async def never_returns(self, job, **kwargs):
        print("RUNNING " + job.id, flush=True)
        await asyncio.sleep(600)

    store = JobStore()
    job = store.create(name="stuck", schedule_text="0 0 1 1 *",
                       action={"type": "remind", "message": "private message"}, options={"deliver": []})
    store.dispatch.enqueue(job.id)
    store.close()
    JobRunner._execute = never_returns
    coordinator.main()
""")

# A light process with a scheduler of its own, which is neither the hub nor the coordinator.
OTHER = textwrap.dedent("""
    import asyncio, sys
    from types import SimpleNamespace
    from agents.core.autonomy.jobs import JobRunner, JobStore
    from agents.core.heartbeat import HeartbeatScheduler

    async def main():
        async def never_returns(*args, **kwargs):
            print("RUNNING " + job.id, flush=True)
            await asyncio.sleep(600)
        orch = SimpleNamespace(channels={"telegram": SimpleNamespace(send=never_returns)},
                               get_setting=lambda key, default=None: "5" if "chat_id" in key else default)
        heartbeat = HeartbeatScheduler(sys.argv[1])
        orch.jobs = JobRunner(JobStore(), orch=orch, scheduler=lambda: heartbeat.scheduler,
                              quiet=lambda: False)
        job = orch.jobs.store.create(name="stuck", schedule_text="0 0 1 1 *",
                                     action={"type": "remind", "message": "private message"})
        heartbeat.start(orch)
        await orch.jobs.fire(job.id)

    asyncio.run(main())
""")


def start_process(code, home, logs, *args):
    env = {**os.environ, "PYTHONPATH": str(REPO), "JARVIS_HOME": str(home), "JARVIS_RUNTIME_FAKE_LLM": "1",
           "JARVIS_RUNTIME_LOG": str(logs / "runtime.jsonl"), "JARVIS_RUNTIME_STATE": str(logs / "state.json")}
    process = subprocess.Popen([sys.executable, "-c", code, *args], cwd=REPO, text=True, env=env,
                               stdout=subprocess.PIPE)
    for line in process.stdout:
        if line.startswith("RUNNING "):
            return process, line.split()[1]
    raise AssertionError("the other process did not start its job")


def stop_process(process):
    process.kill()
    process.wait(timeout=10)
    process.stdout.close()


def codes(report):
    return {problem["code"] for problem in report["problems"]}


@pytest.fixture(scope="module")
def story(tmp_path_factory):
    """One hub, one other process: what each owner surface says before and after its death."""
    from fastapi.testclient import TestClient

    from agents import web
    from agents.cli.nerva import Context, main
    from agents.core.commands import Principal, build_default_registry

    home, logs = tmp_path_factory.mktemp("home"), tmp_path_factory.mktemp("logs")
    environ = dict(os.environ)
    patch = pytest.MonkeyPatch()
    patch.setenv("JARVIS_HOME", str(home))
    patch.setattr(web, "ADMIN_TOKEN", "secret")
    patch.setattr(scheduler_health, "_INTERVAL", 1)
    other = None
    try:
        other, job_id = start_process(COORDINATOR, home, logs)
        seen = SimpleNamespace(pid=other.pid, job_id=job_id, start=exec_cache._start_token(other.pid))
        with TestClient(web.app) as client:
            def get(path):
                reply = client.get(path, headers=ADMIN)
                assert reply.status_code == 200, reply.text
                return reply.json()

            def cli(*args):
                out = io.StringIO()
                code = main(["jobs", *args], context=Context(
                    environ={}, out=out, err=out, client_factory=lambda _env: SimpleNamespace(get=get)))
                return code, out.getvalue()

            def runs():
                return get(f"/api/jobs/{seen.job_id}/runs")["runs"]

            seen.guest = client.get("/api/jobs/doctor").status_code
            seen.shared, seen.listed = get("/api/jobs/doctor"), get("/api/jobs")
            seen.cli, seen.cli_doctor = cli("list"), cli("doctor")
            seen.chat = client.portal.call(lambda: build_default_registry().dispatch(
                "/jobs", orch=web.orch, principal=Principal(channel="telegram", sender="5", admin=True))).reply
            seen.runs_shared = runs()
            seen.record = json.loads((home / "autonomy" / "jobs.db.scheduler-owner.json").read_text("utf-8"))
            seen.archived = archived(home)
            stop_process(other)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                seen.after = get("/api/jobs/doctor")
                seen.runs_after = runs()
                if (seen.after["scheduler"]["owner"]["state"] == "this_process"
                        and seen.runs_after[0]["status"] != "pending"):
                    break
                time.sleep(0.1)
            seen.cli_after = cli("list")
        seen.stopped = jobs_owner.SchedulerOwner(home / "autonomy" / "jobs.db").read()
        yield seen
    finally:
        if other is not None:
            stop_process(other)
        patch.undo()
        os.environ.clear()
        os.environ.update(environ)


def test_the_runtime_coordinator_beside_a_hub_is_named_as_the_owner_and_is_no_problem(story):
    owner = story.shared["scheduler"]["owner"]
    assert (owner["state"], owner["process"], owner["pid"]) == ("other_process", "verified", story.pid)
    assert (owner["role"], owner["expected"], owner["advice"]) == ("coordinator", True, None)
    assert story.record["pid"] == story.pid and story.record["start"] == story.start != ""
    started = datetime.fromisoformat(owner["process_started_at"])
    assert timedelta(seconds=-5) < datetime.now(UTC) - started < timedelta(minutes=5)
    assert owner["beat_at"] and owner["stale"] is False
    # The shipped Docker and systemd installs run this pair all the time: the doctor stays green.
    assert story.shared["problems"] == [] and story.shared["ok"] is True
    # This hub's own heartbeat and recovery scan are shown beside the other owner.
    assert story.shared["scheduler"]["pulse"]["pid"] == os.getpid()
    assert story.shared["scheduler"]["recovery"]["scan"] == "complete"
    assert story.listed["scheduler"]["owner"]["pid"] == story.pid
    assert story.guest == 401


def test_the_terminal_names_the_coordinator_and_nobody_is_told_to_stop_it(story):
    code, listed = story.cli
    assert code == 0 and f"the runtime coordinator owns this profile's scheduler: PID {story.pid}" in listed
    assert story.cli_doctor[0] == 0
    for text in (listed, story.cli_doctor[1], story.chat):
        assert "stop" not in text.lower() and "warning" not in text.lower()
    assert str(story.pid) not in story.chat


def test_an_attempt_of_a_live_process_stays_pending_and_one_of_a_killed_process_becomes_unknown(story):
    assert [run["status"] for run in story.runs_shared] == ["pending"]
    # Closed by the takeover while this hub kept running, and never replayed.
    assert [run["status"] for run in story.runs_after] == ["unknown"]
    summary = story.runs_after[0]["summary"]
    assert "not replayed" in summary
    assert f"claimed by the runtime coordinator, PID {story.pid}, started 2" in summary
    assert "That process has ended" in summary


def test_the_hub_takes_over_after_the_owner_is_killed_and_signs_out_when_it_stops(story):
    owner = story.after["scheduler"]["owner"]
    assert (owner["state"], owner["process"], owner["pid"]) == ("this_process", "verified", os.getpid())
    assert owner["role"] == "hub"
    assert not {"scheduler_owned_elsewhere", "scheduler_owner_unverified"} & codes(story.after)
    assert f"this hub owns the scheduler: PID {os.getpid()}" in story.cli_after[1]
    assert story.stopped["state"] == "unowned" and story.stopped["released_at"]


def archived(root):
    made = backup.create_backup(source_root=str(root), out_dir=str(root / "backups"), encrypt=False)
    with tarfile.open(made["archive"], "r:gz") as tar:
        return tar.getnames()


def test_a_backup_of_a_running_install_leaves_the_scheduler_locks_and_owner_record_out(story):
    """On Windows the held lock byte cannot be read, so archiving the file would end the backup."""
    assert "autonomy/jobs.db" in story.archived
    assert not [name for name in story.archived if name.startswith("autonomy/jobs.db.")]


# ── one process, identities that cannot be trusted ───────────────────────────


@pytest.fixture
async def hub(tmp_path):
    """A real scheduler on a disposable profile, without the rest of the hub."""
    opened = []

    def start(name="profile", *, run=True):
        store = JobStore(tmp_path / name / "jobs.db")
        orch = SimpleNamespace(channels={}, get_setting=lambda key, default=None: default)
        heartbeat = HeartbeatScheduler(str(tmp_path / "no-agents"))
        runner = orch.jobs = JobRunner(store, orch=orch, scheduler=lambda: heartbeat.scheduler,
                                       quiet=lambda: False)
        opened.append((heartbeat, store))
        if run:
            heartbeat.start(orch)
        return SimpleNamespace(store=store, runner=runner, heartbeat=heartbeat, orch=orch,
                               lock=store._path.with_name("jobs.db.scheduler-owner"),
                               record=store._path.with_name("jobs.db.scheduler-owner.json"))

    yield start
    for heartbeat, store in opened:
        heartbeat.stop()
        store.close()


def owner_of(one):
    return one.runner.doctor()["scheduler"]["owner"]


async def beat_once(one):
    """Let the real scheduler dispatch its heartbeat."""
    for _ in range(200):
        if one.runner.snapshot()["pulse"]["state"] == "fresh":
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the scheduler never dispatched its heartbeat")


async def test_stop_frees_the_scheduler_and_a_restart_on_the_same_profile_owns_it_again(hub):
    first = hub()
    assert owner_of(first)["state"] == "this_process"
    first.heartbeat.stop()
    assert owner_of(first)["state"] == "unowned" and owner_of(first)["released_at"]
    first.heartbeat._owner.beat()       # a late heartbeat cannot take it back
    assert owner_of(first)["state"] == "unowned"
    again = hub()
    assert owner_of(again)["state"] == "this_process" and owner_of(again)["released_at"] is None


async def test_reading_the_status_neither_claims_the_scheduler_nor_writes_anything(hub):
    idle = hub(run=False)
    before = sorted(path.name for path in idle.record.parent.iterdir())
    assert owner_of(idle)["state"] == "unowned" and idle.runner.snapshot()["owner"]["pid"] is None
    assert sorted(path.name for path in idle.record.parent.iterdir()) == before


async def test_another_profile_keeps_its_own_owner(hub):
    here, there = hub("one"), hub("two", run=False)
    assert owner_of(here)["state"] == "this_process"
    assert owner_of(there)["state"] == "unowned" and owner_of(there)["pid"] is None


@pytest.mark.parametrize("change,process,words", [
    ({"start": "1"}, "reused", "its PID now belongs to another one"),
    ({"pid": 2**31 - 1}, "gone", "That process has ended"),
    ({"start": ""}, "unverified", "could not be verified"),
    ({"ns": "another-container"}, "unverified", "could not be verified"),
])
async def test_a_pid_alone_never_proves_the_process(hub, change, process, words):
    """The same PID with another start marker is another process. Without a marker nothing is claimed."""
    one = hub(run=False)
    former = {**jobs_owner.process_identity(), "instance": "earlier", **change}
    one.record.write_text(json.dumps(former), encoding="utf-8")
    assert (owner_of(one)["state"], owner_of(one)["process"]) == ("unowned", process)
    # The history entry of a run that process left open says the same.
    job = one.store.create(name="left open", schedule_text="0 9 * * *", action=REMINDER)
    run = one.store.start_direct_run(job.id, "2026-09-15T09:00:00+00:00")
    with one.store._lock, one.store._conn:
        one.store._conn.execute("UPDATE job_direct_attempts SET owner=? WHERE run_id=?",
                                (json.dumps(former), run.id))
    one.runner.register_all()
    saved = one.store.runs(job_id=job.id)[0]
    assert saved.status == "unknown" and words in saved.summary
    assert one.store.get(job.id).attempts == 1      # closed, not run again


async def test_a_run_saved_before_owners_were_recorded_still_closes_as_unknown(tmp_path):
    import sqlite3

    store = JobStore(tmp_path / "old.db")
    job = store.create(name="old", schedule_text="0 9 * * *", action=REMINDER)
    store.start_direct_run(job.id, "2026-09-15T09:00:00+00:00")
    store.close()
    with sqlite3.connect(tmp_path / "old.db") as conn:
        conn.execute("ALTER TABLE job_direct_attempts DROP COLUMN owner")
    conn.close()
    store = JobStore(tmp_path / "old.db")
    try:
        store.recover_interrupted_direct()
        run = store.runs(job_id=job.id)[0]
        assert run.status == "unknown" and "was not recorded" in run.summary
    finally:
        store.close()


@pytest.mark.parametrize("text", ["", "[]", "{", '{"pid": true}', '{"pid": -1}', '{"pid": 7, "start": 5}',
                                  '{"pid": 7, "start": "' + "9" * 5000 + '"}', "[" * 4000])
async def test_an_unreadable_record_leaves_a_held_scheduler_with_an_unknown_owner(hub, text):
    one = hub(run=False)
    one.record.write_text(text, encoding="utf-8")
    with _file_lock_os(one.lock, timeout=0):
        report = one.runner.doctor()
    owner = report["scheduler"]["owner"]
    assert (owner["state"], owner["pid"], owner["process"]) == ("other_process", None, None)
    assert "scheduler_owned_elsewhere" in codes(report)


async def test_a_record_that_cannot_be_written_is_a_problem_but_the_jobs_keep_firing(hub, monkeypatch):
    def full_disk(*args, **kwargs):
        raise OSError("private disk detail")
    monkeypatch.setattr(jobs_owner, "atomic_write_json", full_disk)
    one = hub()
    fired = asyncio.Event()
    one.heartbeat.scheduler.add_job(fired.set, "date")
    await asyncio.wait_for(fired.wait(), timeout=10)
    await beat_once(one)
    report = one.runner.doctor()
    owner = report["scheduler"]["owner"]
    assert (owner["state"], owner["recorded"]) == ("this_process", False)
    assert "scheduler_owner_unverified" in codes(report) and "private disk" not in json.dumps(report)


async def test_a_disk_without_locks_is_reported_as_unverified_and_never_as_owned(hub, monkeypatch):
    from agents.core.vault import VaultError

    def no_locks(path, timeout):
        raise VaultError("timed out waiting for vault lock") from OSError(38, "not implemented")
    one = hub(run=False)
    one.lock.write_bytes(b"0")
    monkeypatch.setattr(jobs_owner, "_file_lock_os", no_locks)
    report = one.runner.doctor()
    assert report["scheduler"]["owner"]["state"] == "unverified"
    assert "scheduler_owner_unverified" in codes(report)


async def test_a_failed_ownership_lookup_keeps_the_job_list_readable(hub, monkeypatch):
    one = hub()
    monkeypatch.setattr(one.heartbeat._owner, "read", lambda: 1 / 0)
    assert one.runner.snapshot()["owner"]["state"] == "unverified"
    assert "scheduler_owner_unverified" in codes(one.runner.doctor())


# ── two schedulers on one profile ────────────────────────────────────────────


async def until(check, what, seconds=20):
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, what
        await asyncio.sleep(0.02)


async def test_a_run_left_open_by_a_process_that_never_owned_the_scheduler_is_closed_too(
        hub, tmp_path, monkeypatch):
    """The owner keeps looking, so a yearly job does not stay pending until the hub restarts."""
    monkeypatch.setattr(scheduler_health, "_INTERVAL", 1)
    one = hub("autonomy")
    other, job_id = await asyncio.to_thread(start_process, OTHER, tmp_path, tmp_path, str(tmp_path / "no-agents"))
    try:
        await asyncio.sleep(1.2)            # at least one more heartbeat of the owner
        assert owner_of(one)["state"] == "this_process"
        assert [run.status for run in one.store.runs(job_id)] == ["pending"]
    finally:
        await asyncio.to_thread(stop_process, other)
    await until(lambda: one.store.runs(job_id)[0].status != "pending", "the run stayed pending")
    run = one.store.runs(job_id)[0]
    assert run.status == "unknown" and f"claimed by PID {other.pid}" in run.summary


async def test_a_recovery_that_failed_is_tried_again_at_the_next_heartbeat(hub, monkeypatch):
    monkeypatch.setattr(scheduler_health, "_INTERVAL", 1)
    one = hub()
    job = one.store.create(name="left open", schedule_text="0 0 1 1 *", action=REMINDER)
    real, tries = one.store.pending_direct_jobs, []

    def busy_twice():
        tries.append(1)
        if len(tries) < 3:
            raise RuntimeError("database is locked")
        return real()
    monkeypatch.setattr(one.store, "pending_direct_jobs", busy_twice)
    one.store.start_direct_run(job.id, "2026-09-15T09:00:00+00:00")
    await until(lambda: one.store.runs(job.id)[0].status == "unknown", "the run stayed pending")
    assert owner_of(one)["recorded"] is True


def reminders(one, sent):
    async def send(text, *args, **kwargs):
        sent.append(text)
        return True
    one.orch.channels["telegram"] = SimpleNamespace(send=send)
    one.orch.get_setting = lambda key, default=None: "5" if "chat_id" in key else default


def due_now(one, job):
    one.heartbeat.scheduler.modify_job(f"job-{job.id}", next_run_time=datetime.now(UTC))


async def test_two_processes_that_schedule_the_same_job_run_each_of_its_times_once(hub):
    one, two = hub(), hub()
    sent = []
    job = one.store.create(name="shared", schedule_text="*/15 * * * *", action=REMINDER)
    for each in (one, two):
        reminders(each, sent)
        each.runner.register(job)
    for each in (one, two):
        due_now(each, job)
    await until(lambda: all(each.heartbeat.scheduler.get_job(f"job-{job.id}").next_run_time
                            > datetime.now(UTC) for each in (one, two)), "a timer never fired")
    await until(lambda: one.store.runs(job.id) and one.store.runs(job.id)[0].status != "pending", "no run")
    await asyncio.sleep(0.3)
    assert [run.status for run in one.store.runs(job.id)] == ["ok"] and len(sent) == 1
    # Run now is the owner's own request, not a scheduled time.
    await two.runner.fire(job.id, force=True)
    assert len(one.store.runs(job.id)) == 2


def still_timer(one, job):
    """The timer as the scheduler keeps it. The scheduler itself waits, so only the test fires it."""
    one.heartbeat.scheduler.pause()
    one.runner.register(job)
    return one.heartbeat.scheduler.get_job(f"job-{job.id}")


def daily(moment, zone):
    local = moment.astimezone(zone)
    return f"{local.minute} {local.hour} * * *"


# An hour that has just passed hides the edit from a check of recent times alone.
@pytest.mark.parametrize("moved_by", [timedelta(minutes=-5), timedelta(hours=-2), timedelta(hours=5)])
async def test_a_timer_kept_by_the_other_process_does_not_run_a_job_at_its_old_time(hub, moved_by):
    one, two = hub(), hub()
    sent, zone = [], one.runner.scheduler_timezone()
    old = datetime.now(UTC)
    job = one.store.create(name="moved", schedule_text=daily(old, zone), action=REMINDER)
    reminders(two, sent)
    for each in (one, two):
        each.runner.register(job)
    one.runner.edit(job.id, schedule_text=daily(old + moved_by, zone))
    timer = one.heartbeat.scheduler.get_job(f"job-{job.id}")
    due_now(two, job)
    await until(lambda: two.heartbeat.scheduler.get_job(f"job-{job.id}").args == timer.args,
                "the old timer was kept")
    await asyncio.sleep(0.3)
    assert one.store.runs(job.id) == [] and sent == []
    assert two.heartbeat.scheduler.get_job(f"job-{job.id}").next_run_time == timer.next_run_time


async def test_a_time_that_the_old_and_the_new_schedule_share_still_runs(hub):
    """The hub that saved the edit may be gone, so the other process must not drop this time."""
    one, two = hub(), hub()
    sent = []
    job = one.store.create(name="more often", schedule_text="0 * * * *", action=REMINDER)
    reminders(two, sent)
    stale = still_timer(two, job)
    one.runner.edit(job.id, schedule_text="*/30 * * * *")
    one.heartbeat.stop()
    at = stale.next_run_time.astimezone(UTC) + timedelta(milliseconds=5)
    with clock(at):
        assert (await stale.func(*stale.args)).status == "ok"
    assert len(sent) == 1


@contextlib.contextmanager
def clock(moment):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(jobs, "datetime", Clock)
        yield


@pytest.mark.parametrize("zone,cron,day", [
    ("Europe/Bucharest", "30 3 * * *", (2027, 3, 27)),
    ("America/New_York", "30 2 * * *", (2027, 3, 13)),
    ("Europe/London", "30 1 * * *", (2027, 3, 27)),
    ("Australia/Lord_Howe", "15 2 * * *", (2027, 10, 2)),
    ("Europe/Bucharest", "30 3 * * *", (2027, 10, 30)),     # the hour that comes twice
    ("Europe/Bucharest", "*/30 * * * *", (2027, 10, 30)),
])
@pytest.mark.parametrize("late", [0, 90], ids=["together", "second timer 90 s late"])
async def test_every_time_the_timer_fires_around_a_clock_change_runs_the_job_once(hub, monkeypatch, zone, cron, day, late):
    zone = ZoneInfo(zone)
    monkeypatch.setattr(jobs, "app_schedule_timezone", lambda: zone)
    one, two = hub(), hub()
    sent = []
    job = one.store.create(name="night", schedule_text=cron, action=REMINDER)
    timers = []
    for each in (one, two):
        reminders(each, sent)
        timers.append(still_timer(each, job))
    # The times the installed scheduler itself gives this timer, from the day before.
    due = timers[0].trigger.get_next_fire_time(None, datetime(*day, tzinfo=zone))
    end, fired = datetime(*day, tzinfo=UTC) + timedelta(hours=54), 0
    while due.astimezone(UTC) < end:
        fired += 1
        now = due.astimezone(UTC) + timedelta(milliseconds=5)
        with clock(now):
            first = await timers[0].func(*timers[0].args)
        with clock(now + timedelta(seconds=late)):
            second = await timers[1].func(*timers[1].args)
        assert (first.status, second.status, len(sent)) == ("ok", "skipped", fired), due
        due = timers[0].trigger.get_next_fire_time(due, now)
    assert fired >= 2 and len(one.store.runs(job.id, limit=200)) == fired


@pytest.mark.parametrize("how", ["one-shot", "last repeat"])
async def test_the_process_that_comes_too_late_adds_nothing_to_the_history(hub, how):
    one, two = hub(), hub()
    sent = []
    soon = datetime.now(UTC) + timedelta(hours=1)
    text = soon.astimezone(one.runner.scheduler_timezone()).isoformat()
    job = one.store.create(name="once", action=REMINDER, options={} if how == "one-shot" else {"repeat": 1},
                           schedule_text=text if how == "one-shot" else "*/15 * * * *")
    timers = []
    for each in (one, two):
        reminders(each, sent)
        timers.append(still_timer(each, job))
    with clock(soon + timedelta(seconds=1)):
        assert [(await timer.func(*timer.args)).status for timer in timers] == ["ok", "skipped"]
    assert [run.status for run in one.store.runs(job.id)] == ["ok"] and len(sent) == 1


async def test_a_job_paused_in_one_process_is_silent_in_the_other_until_it_is_resumed(hub):
    one, two = hub(), hub()
    sent = []
    job = one.store.create(name="paused", schedule_text="*/15 * * * *", action=REMINDER)
    for each in (one, two):
        reminders(each, sent)
        timer = still_timer(each, job)
    one.runner.pause(job.id, "asked")
    assert (await timer.func(*timer.args)).status == "skipped"
    assert one.store.runs(job.id) == [] and sent == []
    one.runner.resume(job.id)
    assert (await timer.func(*timer.args)).status == "ok"
    one.runner.delete(job.id)
    assert (await timer.func(*timer.args)).status == "skipped"
    assert two.heartbeat.scheduler.get_job(f"job-{job.id}") is None


async def test_a_hub_that_starts_while_the_other_process_begins_a_run_does_not_run_that_time_again(hub):
    one = hub()
    one.heartbeat.scheduler.pause()
    sent = []
    reminders(one, sent)
    job = one.store.create(name="daily", schedule_text="0 9 * * *", action=REMINDER)
    with one.store._lock, one.store._conn:
        one.store._conn.execute("UPDATE jobs SET created_at='2026-01-01T00:00:00+00:00', "
                                "updated_at='2026-01-01T00:00:00+00:00'")
    zone = one.runner.scheduler_timezone()
    nine = datetime(2026, 9, 15, 9, tzinfo=zone).astimezone(UTC)
    assert one.store.claim_tick(job.id, nine.isoformat())       # the other process, before its history entry
    assert one.runner.fire_overdue_jobs(nine + timedelta(seconds=1)) == []
    # The other way round: a time the starting hub took is not run by a timer that comes late.
    queued = one.runner.fire_overdue_jobs(nine + timedelta(days=1, minutes=1))
    assert [item["action"] for item in queued] == ["queued"]
    timer = still_timer(one, job)
    with clock(nine + timedelta(days=1, minutes=1)):
        assert (await timer.func(*timer.args)).status == "skipped"
    assert sent == []


async def test_a_time_claimed_while_the_clock_was_wrong_does_not_hold_the_job_back(hub):
    one = hub()
    sent = []
    reminders(one, sent)
    job = one.store.create(name="clock", schedule_text="*/15 * * * *", action=REMINDER)
    one.runner.register(job)
    assert one.store.claim_tick(job.id, "2099-01-01T00:00:00+00:00")
    due_now(one, job)
    await until(lambda: one.store.runs(job.id), "the job never ran again")


async def test_an_unknown_second_process_is_a_problem_with_advice_that_names_it(hub):
    one = hub(run=False)
    now = datetime.now(UTC).isoformat()
    one.record.write_text(json.dumps({**jobs_owner.process_identity(), "pid": os.getppid(),
                                      "start": exec_cache._start_token(os.getppid()),
                                      "instance": "other", "beat_at": now}), encoding="utf-8")
    with _file_lock_os(one.lock, timeout=0):
        report = one.runner.doctor()
    problem = next(item for item in report["problems"] if item["code"] == "scheduler_owned_elsewhere")
    assert f"another process owns this profile's scheduler: PID {os.getppid()}" in problem["reason"]
    assert f"Stop PID {os.getppid()} if you did not start it" in problem["reason"]


async def test_a_coordinator_without_a_heartbeat_is_a_problem_with_a_way_out_that_works(hub):
    one = hub(run=False)
    old = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    one.record.write_text(json.dumps({**jobs_owner.process_identity(), "pid": os.getppid(),
                                      "start": exec_cache._start_token(os.getppid()),
                                      "instance": "other", "role": "coordinator", "beat_at": old}),
                          encoding="utf-8")
    with _file_lock_os(one.lock, timeout=0):
        report = one.runner.doctor()
    reason = next(item["reason"] for item in report["problems"] if item["code"] == "scheduler_owned_elsewhere")
    # The supervisor starts the coordinator again, so stopping the PID is no way out.
    assert "no heartbeat" in reason and "Stop PID" not in reason
    assert "jarvis-runtime" in reason and "JARVIS_RUNTIME_COORDINATOR=0" in reason


# ── files the scheduler keeps beside the job store ───────────────────────────


async def test_a_restore_drops_the_scheduler_files_an_archive_carries(hub, tmp_path, monkeypatch):
    one = hub("autonomy")
    with one.store.dispatch.gate("any"):
        assert not [name for name in archived(tmp_path) if name.startswith("autonomy/jobs.db.")]
        monkeypatch.setattr(backup, "_is_process_mark", lambda *_: False)
        made = backup.create_backup(source_root=str(tmp_path), out_dir=str(tmp_path / "backups"), encrypt=False)
    monkeypatch.undo()
    target = tmp_path / "restored"
    assert backup.restore_backup(made["archive"], str(target))["ok"] is True
    assert (target / "autonomy" / "jobs.db").exists()
    assert [path.name for path in (target / "autonomy").iterdir() if path.name.startswith("jobs.db.")] == []


async def test_a_file_of_the_owner_with_a_similar_name_is_still_archived(tmp_path):
    for name in ("jobs.db.scheduler-owner", "autonomy/jobs.db.notes", "autonomy/old/jobs.db.gate-1"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("owner data", encoding="utf-8")
        assert name in archived(tmp_path)


async def test_forgetting_everything_keeps_the_lock_that_says_who_owns_the_scheduler(hub, tmp_path):
    """Unlinked, a second process would lock a new file and both would own the scheduler."""
    one = hub("autonomy")
    inode = one.lock.stat().st_ino
    report = data_purge._purge_everything_but_keep(tmp_path)
    assert one.lock.stat().st_ino == inode and not report.get("failed")
    assert json.loads(one.record.read_text("utf-8"))["pid"] == os.getpid()


def test_a_start_time_that_macos_gives_is_read_as_a_time(monkeypatch):
    """There the marker is the time itself (``exec_cache._mac_start``), not a count since the start of the computer."""
    monkeypatch.setattr(jobs_owner.sys, "platform", "darwin")
    monkeypatch.setattr(jobs_owner.os, "name", "posix")
    assert jobs_owner._started_at("1798130718.907372") == "2026-12-24T16:45:18+00:00"
    assert jobs_owner._started_at("") is None
