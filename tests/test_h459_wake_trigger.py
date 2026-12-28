"""H459: a trigger outside the hub is told when the next job is due, and starts the hub for it.

Here are the parts: what each trigger is asked for, when it is asked, and when a woken hub ends.
``test_h459_off_process_firing.py`` puts them together with real processes, and
``.github/workflows/h459-timer-native.yml`` with the real timers of three operating systems.
"""
from __future__ import annotations

import io
import json
import os
import plistlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from agents.cli.nerva import Context, main
from agents.core import hub_idle
from agents.core.autonomy import jobs_wake
from agents.core.autonomy.jobs import JobRunner, JobStore
from agents.core.autonomy.jobs_wake import LEAD, JobsWake, WakeRefused, read_record, record_path
from agents.core.observability.http_metrics import HTTP_METRICS

NOW = datetime(2099, 12, 24, 17, 0, tzinfo=UTC)          # the command that wakes a hub reads the real clock
AT = datetime(2026, 12, 28, 6, 58, 30, tzinfo=UTC)
REMIND = {"type": "remind", "message": "Water the plants"}


class Asked:
    """A trigger of a plugin that writes down what it is asked for."""

    calls: list = []
    refuses = ""

    def __init__(self, root):
        self.root = root

    def arm(self, at, command):
        if Asked.refuses:
            raise WakeRefused(Asked.refuses)
        Asked.calls.append((at, list(command)))

    def disarm(self):
        Asked.calls.append("gone")


@pytest.fixture
def wake(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs_wake, "_TRIGGERS", dict(jobs_wake._TRIGGERS))
    jobs_wake.register("asked", Asked)
    Asked.calls, Asked.refuses = [], ""
    settings = {"jobs.wake": "asked", "autonomy.timezone": "UTC"}
    orch = SimpleNamespace(get_setting=lambda key, default=None: settings.get(key, default))
    runner = JobRunner(JobStore(tmp_path / "jobs.db"), scheduler=lambda: None, orch=orch)
    runner.scheduler_timezone = lambda: UTC
    made = JobsWake(runner, chosen=lambda: settings["jobs.wake"], root=tmp_path / "data", clock=lambda: NOW)
    yield SimpleNamespace(wake=made, runner=runner, settings=settings, root=tmp_path / "data")
    runner.store.close()


def job(runner, at="30 18 * * *", name="plants"):
    return runner.store.create(name=name, schedule_text=at, action=REMIND)


def test_the_trigger_follows_the_next_job_and_is_asked_only_when_that_changes(wake):
    first = job(wake.runner)
    wake.wake.settle()
    wake.wake.settle()
    ((at, command),) = Asked.calls
    assert at == NOW + timedelta(hours=1, minutes=30) - LEAD
    assert command == [sys.executable, "-m", "agents.cli.nerva", "jobs", "wake", "--file", str(record_path(wake.root))]
    assert read_record(record_path(wake.root))["at"] == at and wake.wake.status() == {
        "trigger": "asked", "at": at.isoformat(timespec="seconds"), "set": True, "problem": ""}
    job(wake.runner, "0 18 * * *", "earlier")
    wake.wake.settle()
    assert Asked.calls[-1][0] == NOW + timedelta(hours=1) - LEAD
    job(wake.runner, "1 17 * * *", "in a minute")           # sooner than a hub could start: as soon as can be
    wake.wake.settle()
    assert Asked.calls[-1][0] == NOW + jobs_wake.SOONEST
    for one in wake.runner.store.list():
        wake.runner.store.pause(one.id, "winter")
    wake.wake.settle()
    assert Asked.calls[-1] == "gone" and not record_path(wake.root).exists() and wake.wake.status()["at"] is None
    wake.runner.store.resume(first.id)
    wake.wake.settle()
    wake.settings["jobs.wake"] = "file"                     # the one before is told, not only forgotten
    wake.wake.settle()
    assert Asked.calls[-1] == "gone" and json.loads(record_path(wake.root).read_text())["trigger"] == "file"
    wake.settings["jobs.wake"] = "off"
    wake.wake.settle()
    assert not record_path(wake.root).exists() and wake.wake.status() == {"trigger": "off", "at": None, "set": False, "problem": ""}


def test_a_hub_that_starts_later_takes_away_what_the_one_before_had_set(wake):
    job(wake.runner)
    wake.wake.settle()
    later = JobsWake(wake.runner, chosen=lambda: "off", root=wake.root, clock=lambda: NOW)
    later.settle()
    assert Asked.calls[-1] == "gone" and not record_path(wake.root).exists()


def test_a_trigger_that_cannot_be_set_is_a_problem_the_owner_reads_and_is_tried_again(wake):
    from agents.core.autonomy.jobs_health import inspect_jobs

    job(wake.runner)
    Asked.refuses = "the timer service said no"
    wake.runner.wake = wake.wake
    wake.wake.settle()
    assert wake.wake.status()["problem"] == "the timer service said no"
    (found,) = [p for p in inspect_jobs(wake.runner)["problems"] if p["code"] == "wake_not_set"]
    assert found["reason"] == "Nothing outside the hub will start it for its next job: the timer service said no"
    Asked.refuses = ""
    wake.wake.settle()
    assert Asked.calls and wake.wake.status()["problem"] == ""


def test_safe_mode_leaves_what_was_set_as_it_is(wake, monkeypatch):
    job(wake.runner)
    wake.wake.settle()
    monkeypatch.setattr(wake.runner, "_held", lambda: True)
    wake.settings["jobs.wake"] = "off"
    wake.wake.settle()
    assert len(Asked.calls) == 1 and record_path(wake.root).exists()


def test_the_owner_can_choose_a_plugins_trigger_in_the_settings_and_it_is_set(wake, monkeypatch):
    from fastapi.testclient import TestClient

    import agents.web as web
    from agents.core import settings_db

    monkeypatch.setattr(web, "ADMIN_TOKEN", "wake-test")
    client, who = TestClient(web.app), {"X-Admin-Token": "wake-test"}

    def choose(name):
        return client.put("/api/admin/settings/jobs", headers=who, json={"values": {"wake": name}})

    def offered(path):
        rows = client.get(path, headers=who).json()["jobs"]
        return next(row["opts"] for row in rows if row["key"] == "wake")

    before = settings_db.get_value("jobs", "wake", "off")
    wake.wake._chosen = lambda: settings_db.get_value("jobs", "wake", "off")
    try:
        # What the owner may pick is what the page offers, and a name nobody registered is neither.
        for path in ("/api/admin/settings", "/api/admin/settings/jobs"):
            assert offered(path) == ["off", "computer", "file", "asked"]
        refused = choose("nobody")
        assert refused.status_code == 422 and "choose it on the Settings page" in refused.text
        answer = choose("asked")
        assert answer.status_code == 200, answer.text
        job(wake.runner)
        wake.wake.settle()
        assert len(Asked.calls) == 1 and wake.wake.status()["trigger"] == "asked" and wake.wake.status()["set"]
    finally:
        choose(before)


def test_a_chosen_trigger_whose_plugin_is_missing_is_a_problem_and_not_off(wake, caplog):
    job(wake.runner)
    wake.wake.settle()
    kept = record_path(wake.root).read_bytes()
    del jobs_wake._TRIGGERS["asked"]                        # the next start does not load the plugin, or not yet
    later = JobsWake(wake.runner, chosen=lambda: "asked", root=wake.root, clock=lambda: NOW)
    for _ in range(3):
        later.settle()
    told = later.status()
    assert (told["trigger"], told["set"]) == ("asked", False) and "no trigger named 'asked'" in told["problem"]
    assert record_path(wake.root).read_bytes() == kept      # what the plugin's scheduler still reads
    assert len([row for row in caplog.records if row.name == "jarvis.jobs.wake"]) == 1      # not one line at each look
    jobs_wake.register("asked", Asked)
    later.settle()
    assert later.status()["set"] and later.status()["problem"] == ""


def test_the_timer_that_was_set_goes_when_the_owner_moves_to_a_trigger_that_is_missing(wake):
    job(wake.runner)
    wake.wake.settle()
    wake.settings["jobs.wake"] = "gone_plugin"
    wake.wake.settle()
    assert Asked.calls[-1] == "gone" and not record_path(wake.root).exists() and wake.wake.status()["problem"]


# ── each operating system's timer ────────────────────────────────────────────

@pytest.fixture
def ran(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(jobs_wake, "_run", lambda argv, may_fail=False: calls.append(list(argv)))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    return calls


def test_systemd_gets_a_timer_that_is_caught_up_after_a_restart(ran, tmp_path, monkeypatch):
    monkeypatch.setattr("agents.core.service_status.systemctl_path", lambda **_kw: "/usr/bin/systemctl")
    monkeypatch.setattr(jobs_wake, "_repo", lambda: PurePosixPath("/srv/nerva"))       # a unit has the paths of Linux
    timer = jobs_wake.SystemdTimer(tmp_path / "data")
    timer.arm(AT, ["/py thon", "-m", "agents.cli.nerva", "jobs", "wake", "--file", "/data/50% $x/wake.json"])
    folder = tmp_path / "home/.config/systemd/user"
    unit, clock = ((folder / f"{timer.name}.{kind}").read_text(encoding="utf-8") for kind in ("service", "timer"))
    assert "OnCalendar=2026-12-28 06:58:30 UTC" in clock and "Persistent=true" in clock and "WantedBy=timers.target" in clock
    assert 'ExecStart="/py thon" "-m" "agents.cli.nerva" "jobs" "wake" "--file" "/data/50%% $$x/wake.json"' in unit
    assert [argv[2:] for argv in ran] == [["daemon-reload"], ["enable", f"{timer.name}.timer"], ["restart", f"{timer.name}.timer"]]
    assert timer.name != jobs_wake.SystemdTimer(tmp_path / "other").name          # two data folders keep apart
    timer.disarm()
    assert ran[3][2:] == ["disable", "--now", f"{timer.name}.timer"] and list(folder.iterdir()) == []
    monkeypatch.setattr("agents.core.service_status.systemctl_path", lambda **_kw: None)
    with pytest.raises(WakeRefused, match="no systemd. Choose `file`"):
        timer.arm(AT, ["x"])


class Launchd:
    """launchd as far as an agent's name goes: ``bootout`` answers at once, and the agent is out a few questions later;
    one that was set under the same name in between goes out with it."""

    def __init__(self, asked=3):
        self.calls, self.agents, self.ending, self.asked = [], {}, {}, asked

    def _later(self):
        for name in [name for name, left in self.ending.items() if left <= 0]:
            del self.ending[name], self.agents[name]
        self.ending = {name: left - 1 for name, left in self.ending.items()}

    def run(self, argv, may_fail=False):
        self.calls.append(list(argv))
        self._later()
        name = Path(argv[-1]).name.removesuffix(".plist")
        if argv[1] == "bootstrap":
            self.agents[name] = plistlib.loads(Path(argv[-1]).read_bytes())
        elif name in self.agents:
            self.ending.setdefault(name, self.asked)

    def answers(self, argv):
        self._later()
        return Path(argv[-1]).name in self.agents


@pytest.fixture
def launchd(ran, monkeypatch):
    service = Launchd()
    monkeypatch.setattr(jobs_wake, "_run", service.run)
    monkeypatch.setattr(jobs_wake, "_answers", service.answers)
    monkeypatch.setattr(jobs_wake.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(jobs_wake.LaunchdTimer, "_now", staticmethod(lambda: AT - timedelta(days=1)))
    return service


def test_another_time_is_kept_although_launchd_still_ends_the_agent_of_the_first(launchd, tmp_path):
    timer = jobs_wake.LaunchdTimer(tmp_path / "data")
    timer.arm(AT, ["/python", "jobs"])
    timer.arm(AT + timedelta(minutes=5), ["/python", "jobs"])
    for _question in range(20):                              # what was being ended has ended
        launchd.answers(["launchctl", "print", "gui/501/x"])
    ((_name, agent),) = launchd.agents.items()
    assert agent["StartCalendarInterval"]["Minute"] == (AT + timedelta(minutes=5)).astimezone().minute


def test_an_agent_that_launchd_does_not_end_or_does_not_keep_is_a_problem_with_a_name(launchd, tmp_path, monkeypatch):
    timer = jobs_wake.LaunchdTimer(tmp_path / "data")
    timer.arm(AT, ["/python", "jobs"])
    launchd.asked = 10**9
    monkeypatch.setattr(jobs_wake.LaunchdTimer, "OUT_SECONDS", 0.0)
    with pytest.raises(WakeRefused, match="still ending ai.nerva.nerva-wake-"):
        timer.arm(AT, ["/python", "jobs"])
    monkeypatch.setattr(jobs_wake, "_answers", lambda argv: False)
    with pytest.raises(WakeRefused, match="does not have it"):
        timer.arm(AT, ["/python", "jobs"])


def test_launchd_gets_an_agent_in_the_computers_own_time(ran, tmp_path, monkeypatch):
    known = iter([False, True] * 9)                          # out before it is set, and there after
    monkeypatch.setattr(jobs_wake, "_answers", lambda argv: next(known))
    monkeypatch.setattr(jobs_wake.LaunchdTimer, "_now", staticmethod(lambda: AT - timedelta(days=1)))
    timer = jobs_wake.LaunchdTimer(tmp_path / "data")
    timer.arm(AT, ["/python", "jobs"])
    (path,) = (tmp_path / "home/Library/LaunchAgents").iterdir()
    agent, local = plistlib.loads(path.read_bytes()), AT.astimezone()
    assert agent["Label"] == path.stem and agent["ProgramArguments"] == ["/python", "jobs"] and agent["RunAtLoad"] is True
    assert agent["StartCalendarInterval"] == {"Month": local.month, "Day": local.day, "Hour": local.hour, "Minute": local.minute}
    assert [(argv[1], Path(argv[-1]).name) for argv in ran] == [
        ("bootout", path.stem), ("bootstrap", path.name), ("bootout", f"{path.stem}-2")]
    # It counts in full minutes: the one that has begun would come back only next year.
    monkeypatch.setattr(jobs_wake.LaunchdTimer, "_now", staticmethod(lambda: AT - timedelta(seconds=20)))
    timer.arm(AT, ["/python", "jobs"])
    assert plistlib.loads(path.read_bytes())["StartCalendarInterval"]["Minute"] == (local + timedelta(minutes=1)).minute
    timer.disarm()
    assert not path.exists() and ran[-1][1] == "bootout"


def test_a_hub_that_launchd_started_never_takes_its_own_agent_out_which_would_end_it(ran, tmp_path, monkeypatch):
    known = iter([False, True] * 9)
    monkeypatch.setattr(jobs_wake, "_answers", lambda argv: next(known))
    monkeypatch.setattr(jobs_wake.LaunchdTimer, "_now", staticmethod(lambda: AT - timedelta(days=1)))
    timer, folder = jobs_wake.LaunchdTimer(tmp_path / "data"), tmp_path / "home/Library/LaunchAgents"
    timer.arm(AT, ["/python", "jobs"])
    for _day in range(3):                                   # each day the agent of the day before is the hub
        (path,) = folder.iterdir()
        own = path.stem
        monkeypatch.setenv("XPC_SERVICE_NAME", own)
        ran.clear()
        timer.arm(AT, ["/python", "jobs"])
        timer.arm(AT, ["/python", "jobs"])                  # and it sets another time while it runs
        (path,) = folder.iterdir()                          # one agent is left for the next login
        assert path.stem != own and plistlib.loads(path.read_bytes())["Label"] == path.stem
        assert {Path(argv[-1]).name.removesuffix(".plist") for argv in ran} == {path.stem}
    ran.clear()
    timer.disarm()
    assert list(folder.iterdir()) == [] and [Path(argv[-1]).name for argv in ran] == [path.stem]


def test_a_woken_hub_knows_its_agent_by_its_process_number_when_the_name_did_not_reach_it(ran, tmp_path, monkeypatch):
    known = iter([False, True] * 2)
    monkeypatch.setattr(jobs_wake, "_answers", lambda argv: next(known))
    monkeypatch.setattr(jobs_wake.LaunchdTimer, "_now", staticmethod(lambda: AT - timedelta(days=1)))
    monkeypatch.delenv("XPC_SERVICE_NAME", raising=False)
    timer, folder = jobs_wake.LaunchdTimer(tmp_path / "data"), tmp_path / "home/Library/LaunchAgents"
    timer.arm(AT, ["/python", "jobs"])
    (path,) = folder.iterdir()
    own = path.stem                                         # launchd started this very process as it
    monkeypatch.setattr(jobs_wake, "_printed",
                        lambda argv: f"{{\n\tpid = {os.getpid()}\n}}" if argv[-1].endswith(f"/{own}") else "")
    ran.clear()
    timer.arm(AT, ["/python", "jobs"])
    (path,) = folder.iterdir()
    assert path.stem != own                                 # the next time is set with the other name
    assert {Path(argv[-1]).name.removesuffix(".plist") for argv in ran} == {path.stem}    # nothing ends its own


def test_windows_gets_a_task_that_wakes_the_computer_and_runs_late(ran, tmp_path, monkeypatch):
    monkeypatch.setattr(jobs_wake.WindowsTask, "_schtasks", staticmethod(lambda: "schtasks.exe"))
    seen = []
    monkeypatch.setattr(jobs_wake, "_run", lambda argv, may_fail=False: seen.append(
        (argv, Path(argv[5]).read_bytes().decode("utf-16") if "/XML" in argv else "")))
    timer = jobs_wake.WindowsTask(tmp_path / "data")
    timer.arm(AT, [r"C:\Program Files\py.exe", "-m", "agents.cli.nerva", "--file", r"C:\a & b\wake.json"])
    (argv, xml), = seen
    task = ElementTree.fromstring(xml.partition("?>")[2])          # nosec B314 - written a moment ago, above
    text = {node.tag.rpartition("}")[2]: node.text for node in task.iter()}
    assert text["StartBoundary"] == "2026-12-28T06:58:30Z" and text["Command"] == r"C:\Program Files\py.exe"
    assert text["Arguments"] == r'-m agents.cli.nerva --file "C:\a & b\wake.json"'
    assert (text["StartWhenAvailable"], text["WakeToRun"], text["RunLevel"]) == ("true", "true", "LeastPrivilege")
    assert argv[1:4] == ["/Create", "/TN", timer.name] and not Path(argv[5]).exists()
    timer.disarm()
    assert seen[-1][0][1:] == ["/Delete", "/TN", timer.name, "/F"]


# ── nerva jobs wake ──────────────────────────────────────────────────────────

def nerva(*words):
    out, err = io.StringIO(), io.StringIO()
    code = main(["jobs", "wake", *words], context=Context(environ={"PATH": "/bin"}, out=out, err=err))
    return code, out.getvalue() + err.getvalue()


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr("os.chdir", lambda folder: None)
    monkeypatch.setattr("os.execve", lambda program, argv, env: calls.append((argv, env)))
    monkeypatch.setattr("subprocess.call", lambda argv, env: calls.append((argv, env)) or 0)
    return calls


def test_a_wake_starts_a_hub_only_when_a_job_is_due_and_none_runs(wake, started, monkeypatch, tmp_path):
    job(wake.runner)
    wake.settings["jobs.wake"] = "file"
    wake.wake.settle()
    path = record_path(wake.root)
    assert nerva("--file", str(path))[1].startswith("no job is due before 2099-12-24") and started == []
    due = json.loads(path.read_text(encoding="utf-8"))
    due.update(at=datetime.now(UTC).isoformat(), env={"JARVIS_HOME": str(wake.root), "PYTHONPATH": "/elsewhere"})
    path.write_text(json.dumps(due), encoding="utf-8")
    assert nerva("--file", str(path))[0] in (0, None)
    ((argv, env),) = started
    assert argv[1].endswith("serve.py") and argv[2:] == ["--until-idle"]
    assert env == {"PATH": "/bin", "JARVIS_HOME": str(wake.root)}               # nothing else from a file in the data folder
    path.write_text(json.dumps({**due, "profile": True, "port": 8099}), encoding="utf-8")
    nerva("--file", str(path))
    assert started[-1][0][1].endswith("start_profile.py") and started[-1][0][2:] == [str(wake.root), "--until-idle", "--port", "8099"]
    monkeypatch.setattr("agents.core.install_identity.hub_lock_taken", lambda root: root == wake.root)
    assert nerva("--file", str(path)) == (0, "a hub runs on this data folder, and fires its jobs itself\n") and len(started) == 2


@pytest.mark.parametrize("text", ["", "[]", '{"format": 2, "at": "2026-12-24T18:00:00+00:00", "data": "/x", "env": {}}',
                                  '{"format": 1, "at": "soon", "data": "/x", "env": {}}',
                                  '{"format": 1, "at": "2026-12-24T18:00:00+00:00", "data": "x", "env": {}}'])
def test_a_wake_without_a_usable_record_starts_nothing(started, tmp_path, text):
    (tmp_path / "wake.json").write_text(text, encoding="utf-8")
    code, said = nerva("--file", str(tmp_path / "wake.json"))
    assert code == 1 and "does not say when a job is due" in said and "jobs.wake" in said and started == []


# ── the hub that was woken ───────────────────────────────────────────────────

@pytest.fixture
def idle(monkeypatch):
    HTTP_METRICS.reset()
    ended = []
    hub_idle.install(lambda: ended.append(True))
    yield ended
    hub_idle.reset()
    HTTP_METRICS.reset()


def hub(**more):
    due = more.pop("due", None)
    waiting = more.pop("waiting", [])
    jobs = SimpleNamespace(wake=SimpleNamespace(next_due=lambda: due), store=SimpleNamespace(
        dispatch=SimpleNamespace(outstanding=lambda: waiting)))
    return SimpleNamespace(jobs=jobs, **more)


@pytest.mark.parametrize("more, doing", [
    ({}, ""), ({"waiting": [1]}, "a job is waiting to run"),
    ({"due": datetime.now(UTC) + timedelta(minutes=5)}, "a job is due soon"), ({"due": datetime.now(UTC) + timedelta(hours=5)}, ""),
    ({"autonomy_queue": SimpleNamespace(stats=lambda **_: {"approved": 1})}, "an approved task is waiting to run"),
    ({"autonomy_queue": SimpleNamespace(stats=lambda **_: {"blocked": 3, "done": 2})}, ""),
    ({"processes": SimpleNamespace(list=lambda: [{"status": "running"}])}, "a background program is running"),
])
def test_what_a_woken_hub_waits_for(more, doing):
    assert hub_idle.busy(hub(**more)) == doing


def test_the_hubs_own_notices_do_not_keep_a_woken_hub_up(tmp_path):
    """Its health monitor files one at every look while the processor is busy, so there is always another."""
    from agents.core.autonomy.queue import TaskQueue, TaskStatus

    queue = TaskQueue(tmp_path / "tasks.db").initialize()

    def approved(kind):
        queue.transition(queue.enqueue("steve", kind, "CPU at 100.0%", risk_tier=0), TaskStatus.APPROVED, decided_by="policy")

    try:
        for kind in ("monitor.alert", "monitor.recovery", "tech_scout.finding"):
            approved(kind)
        assert queue.stats() == {"approved": 3} and hub_idle.busy(hub(autonomy_queue=queue)) == ""
        approved("research")
        assert hub_idle.busy(hub(autonomy_queue=queue)) == "an approved task is waiting to run"
    finally:
        queue.close()


@pytest.mark.parametrize("status, barrier, doing", [
    ("working", None, "a goal is being worked"), ("blocked", None, ""), ("working", {"kind": "deadline"}, "")])
def test_a_goal_is_worked_until_it_waits(status, barrier, doing):
    runs = SimpleNamespace(list_runs=lambda **_kw: [SimpleNamespace(status=status, barrier=barrier)])
    assert hub_idle.busy(hub(work_runs=runs, company_runtime=object())) == doing


async def test_it_ends_when_it_has_been_idle_for_a_while_and_not_while_it_works(idle):
    from agents.core.restart_runtime import runtime_for

    orch = hub()
    runtime_for(orch).acquire("worker")                              # its own rounds are no work
    lease = runtime_for(orch).acquire("job")
    import asyncio

    watching = asyncio.create_task(hub_idle.watch(orch, quiet=0.2, every=0.02))
    await asyncio.sleep(0.4)
    assert idle == [] and not watching.done()
    lease.release()
    assert await asyncio.wait_for(watching, 5) == "idle" and idle == [True]


async def test_it_stays_once_somebody_uses_it(idle):
    HTTP_METRICS.record("GET", "/readyz", 200, 0.01)                  # a monitor is nobody
    HTTP_METRICS.record("GET", "/api/jobs", 200, 0.01)
    assert await hub_idle.watch(hub(), quiet=0.05, every=0.01) == "in use" and idle == []
