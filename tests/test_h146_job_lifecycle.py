"""H146, H199, H449: one scheduled job from its template to the retry of one lost message.

Two profiles run as separate hub processes at the same time. Each step goes through the
routes the desktop and ``nerva jobs`` use.
"""

import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from agents.cli.client import HubError
from agents.cli.nerva import EXIT_OK, EXIT_USAGE, Context
from agents.cli.nerva import main as cli
from tests.h146_profile_hub import MARK
from tests.platform_marks import scheduled_scripts_posix

ROOT = Path(__file__).resolve().parents[1]
OWNER_CHAT = "8917001"


class Hub:
    """One hub process on one profile's own data root."""

    def __init__(self, home: Path, profile: str, *, telegram: int = 200, extra: dict | None = None):
        self.root = home.parent / f"{home.name}-profiles" / profile
        self.root.mkdir(parents=True, exist_ok=True)
        keep = {k: v for k, v in os.environ.items() if not k.startswith(("JARVIS_", "NERVA_"))}
        self.log = self.root.parent / f"{profile}.log"
        env = {**keep, "JARVIS_HOME": str(home), "JARVIS_PROFILE": profile, "JARVIS_TESTING": "1",
               "PYTHON_DOTENV_DISABLED": "1", "TELEGRAM_BOT_TOKEN": "1:fixture", "TZ": "UTC",
               "JARVIS_ADMIN_TOKEN": "fixture-admin", "AUTONOMY_OWNER_CHAT_ID": OWNER_CHAT, **(extra or {})}
        with self.log.open("ab") as log:
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "tests.h146_profile_hub", str(telegram)], cwd=ROOT, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True, encoding="utf-8")
        # A hub that hangs ends the read below with a clear failure, not a stuck suite.
        self.watchdog = threading.Timer(240, self.proc.kill)
        self.watchdog.start()

    def _read(self) -> dict:
        for line in self.proc.stdout:
            if line.startswith(MARK):
                return json.loads(line[len(MARK):])
        raise AssertionError(f"the hub ended: {self.log.read_text(encoding='utf-8')[-3000:]}")

    def ready(self) -> "Hub":
        assert self._read() == {"ready": True}
        return self

    def tell(self, **message) -> dict:
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()
        return self._read()

    def call(self, method: str, path: str, body: dict | None = None, *, status: int = 200) -> dict:
        reply = self.tell(method=method, path=path, body=body)
        assert reply["status"] == status, reply
        return reply["body"]

    def until(self, path: str, done, seconds: float = 40) -> dict:
        limit = time.monotonic() + seconds
        while True:
            body = self.call("GET", path)
            if done(body):
                return body
            assert time.monotonic() < limit, body
            time.sleep(0.1)

    def end(self, *, crash: bool = False) -> None:
        if crash:
            self.proc.kill()
        elif self.proc.poll() is None:
            self.proc.stdin.close()
        self.proc.wait(timeout=60)
        self.watchdog.cancel()
        self.proc.stdout.close()

    def sql(self, statement: str, *values) -> None:
        with sqlite3.connect(self.root / "autonomy" / "jobs.db") as db:
            db.execute(statement, values)
        db.close()


@pytest.fixture
def start(tmp_path):
    hubs = []

    def _start(profile: str, **kwargs) -> Hub:
        hubs.append(Hub(tmp_path / "home", profile, **kwargs))
        return hubs[-1]

    yield _start
    for hub in hubs:
        if hub.proc.poll() is None:
            hub.end(crash=True)


def _no_quiet_hours(hub: Hub) -> None:
    hub.call("PUT", "/api/admin/settings/ambient",
             {"values": {"quiet_hours_start": 0, "quiet_hours_end": 0}})


@pytest.mark.timeout(300)  # five hub starts
def test_two_profiles_restart_across_a_missed_run_and_retry_one_target_once(start):
    work, home = start("work"), start("family")
    for hub in (work, home):
        _no_quiet_hours(hub.ready())
    report = work.call("GET", "/api/jobs/doctor")
    assert [row["id"] for row in report["delivery_targets"] if row["ready"]] == ["telegram", "web"]

    # The host clock is UTC; both surfaces name the zone the jobs really fire in.
    assert report["scheduler"]["timezone"] == work.call("GET", "/api/jobs")["scheduler"]["timezone"] != "UTC"

    # The same template, name and schedule in both profiles.
    slot = datetime.now(ZoneInfo(report["scheduler"]["timezone"])) - timedelta(minutes=30)
    jobs = {}
    for hub, text in ((work, "from work"), (home, "from family")):
        job = hub.call("POST", "/api/jobs", {
            "blueprint": "reminder", "name": "stand up", "params": {"message": text}, "first_run": False,
            "options": {"deliver": ["telegram", "web"]}}, status=201)["job"]
        path = f"/api/jobs/{job['id']}"
        edited = hub.call("PATCH", path, {"schedule_text": f"{slot.minute} {slot.hour} * * *"})["job"]
        assert edited["cron"] == f"{slot.minute} {slot.hour} * * *" and edited["action"]["message"] == text
        assert hub.call("POST", f"{path}/pause", {"reason": "holiday"})["job"]["runnable"] is False
        jobs[hub] = job["id"]
    work_id = jobs[work]
    resumed = work.call("POST", f"/api/jobs/{work_id}/resume", {})["job"]
    assert resumed["runnable"] and work_id in work.call("GET", "/api/jobs/doctor")["scheduler"]["registered"]
    assert work_id not in [job["id"] for job in home.call("GET", "/api/jobs")["jobs"]]

    # One hub is killed, the other stops cleanly. While both are down the slot passes. From
    # here the two jobs even share an ID.
    work.end(crash=True)
    home.end()
    home.sql("UPDATE jobs SET id=?", work_id)
    past = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    for hub in (work, home):
        hub.sql("UPDATE jobs SET created_at=?, updated_at=?", past, past)

    work, home = start("work", telegram=429), start("family")
    work.ready(), home.ready()
    runs = f"/api/jobs/{work_id}/runs"
    [run] = work.until(runs, lambda body: body["runs"] and body["runs"][0]["status"] != "pending")["runs"]
    assert run["status"] == "failed"
    recovery = work.call("GET", "/api/jobs")["scheduler"]["recovery"]
    assert [row["action"] for row in recovery["recent"]] == ["queued"]
    assert work.tell() == {"telegram": ["from work"], "web": ["from work"]}
    listing = "/api/jobs/deliveries?open_only=false"
    rows = {row["target"]: row for row in work.call("GET", listing)["deliveries"]}
    assert {target: row["status"] for target, row in rows.items()} == {"telegram": "unsent", "web": "sent"}

    # The other profile keeps its own pause: nothing ran, was sent or is owed there, and it
    # cannot retry the first profile's message.
    lost = rows["telegram"]
    review = f"/api/jobs/deliveries/{lost['id']}"
    retry = {"action": "retry", "revision": lost["revision"]}
    home.call("POST", review, retry, status=409)
    [other] = home.call("GET", "/api/jobs")["jobs"]
    assert (other["id"], other["paused_reason"], other["attempts"]) == (work_id, "holiday", 0)
    assert home.call("GET", runs)["runs"] == [] and home.call("GET", listing)["deliveries"] == []

    # One retry sends the saved text to the refused target only, and does not run the job.
    assert work.call("GET", review)["text"] == "from work"
    work.tell(telegram_status=200)
    assert work.call("POST", review, retry)["delivery"]["status"] == "sent"
    work.call("POST", review, retry, status=409)
    assert work.tell() == {"telegram": ["from work"] * 2, "web": ["from work"]}
    assert len(work.call("GET", runs)["runs"]) == 1
    assert home.tell() == {"telegram": [], "web": []}

    # A second restart owes nothing: the slot is spent and both messages are settled.
    work.end()
    work = start("work").ready()
    assert work.call("GET", "/api/jobs/deliveries")["deliveries"] == []
    assert len(work.call("GET", runs)["runs"]) == 1 and work.tell() == {"telegram": [], "web": []}


@scheduled_scripts_posix
@pytest.mark.timeout(300)
def test_an_edited_working_directory_is_where_the_approved_script_runs(start, tmp_path):
    folders = {}
    for name in ("north", "south", "family"):
        folders[name] = tmp_path / "files" / name
        folders[name].mkdir(parents=True)
        (folders[name] / "note.txt").write_text(f"written in {name}", encoding="utf-8")
    terminal = {"JARVIS_TERMINAL_TARGETS": "1", "JARVIS_TERMINAL_LOCAL_HOST": "1", "JARVIS_ACTION_KERNEL": "1"}
    work = start("work", extra={**terminal, "JARVIS_TERMINAL_LOCAL_ROOTS": f"{folders['north']},{folders['south']}"})
    home = start("family", extra={**terminal, "JARVIS_TERMINAL_LOCAL_ROOTS": str(folders["family"])})
    for hub in (work, home):
        _no_quiet_hours(hub.ready())
    scripts = work.root / "scripts"
    scripts.mkdir(exist_ok=True)
    (scripts / "note.py").write_text("print(open('note.txt', encoding='utf-8').read())", encoding="utf-8")

    def body(folder):
        return {"script": "note.py", "no_agent": True, "deliver": ["web"], "workdir": str(folders[folder])}

    ask = {"name": "note", "schedule_text": "every day at 9", "first_run": False,
           "action": {"type": "ask", "prompt": "Read the note"}}
    job = work.call("POST", "/api/jobs", {**ask, "options": body("north")}, status=201)["job"]
    path = f"/api/jobs/{job['id']}"
    assert work.call("PATCH", path, {"options": body("south")})["job"]["options"]["workdir"] == str(folders["south"])
    # The other profile has neither this script nor this folder, and each hub keeps its own.
    assert "script" in home.call("POST", "/api/jobs", {**ask, "options": body("family")}, status=422)["error"]
    (home.root / "scripts").mkdir(exist_ok=True)
    (home.root / "scripts" / "note.py").write_text("print('other')", encoding="utf-8")
    assert "workdir" in home.call("POST", "/api/jobs", {**ask, "options": body("south")}, status=422)["error"]
    assert "workdir" in work.call("PATCH", path, {"options": body("family")}, status=422)["error"]

    work.call("POST", f"{path}/run", {}, status=202)
    [task] = work.until("/autonomy/tasks?status=blocked", lambda reply: reply["tasks"])["tasks"]
    assert work.tell()["web"] == []                      # nothing runs before the owner accepts
    work.call("POST", f"/autonomy/tasks/{task['id']}/decision", {"action": "accept"})
    assert work.tell(periodic=True)["web"] == ["written in south\n"]
    assert work.call("GET", f"{path}/runs")["runs"][0]["status"] == "ok"
    assert home.call("GET", "/api/jobs")["jobs"] == [] and home.tell()["web"] == []


@pytest.fixture
def client(tmp_path, monkeypatch):
    """The real routes over a runner with one refused, one silent and one working channel."""
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.autonomy.jobs import JobRunner, JobStore

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_OWNER_CHAT_ID", OWNER_CHAT)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "fixture-admin")
    telegram = web.TelegramChannel(token="1:fixture")
    browser = web.WebChannel()
    channels = {"telegram": telegram, "voice": web.VoiceChannel(), "web": browser}
    store = JobStore(tmp_path / "jobs.db")
    runner = JobRunner(store, orch=SimpleNamespace(channels=channels), scheduler=lambda: None, quiet=lambda: False)
    routes = TestClient(web.app)
    monkeypatch.setattr(web, "orch", SimpleNamespace(jobs=runner, channels=channels))
    yield routes, runner, channels
    store.close()


ADMIN = {"x-admin-token": "fixture-admin"}


def test_the_doctor_lists_targets_to_the_owner_only_and_names_no_account(client, monkeypatch):
    routes, _runner, channels = client
    assert routes.get("/api/jobs/doctor").status_code == 401
    rows = {row["id"]: row for row in routes.get("/api/jobs/doctor", headers=ADMIN).json()["delivery_targets"]}
    assert {name: row["ready"] for name, row in rows.items()} == {"telegram": True, "voice": False, "web": True}
    assert rows["telegram"] == {"id": "telegram", "label": "Telegram", "ready": True, "reason": None}
    assert "browser windows open" in rows["web"]["reason"] and "Speech output" in rows["voice"]["reason"]
    # A channel that stopped for good, one with no owner, and one that is gone.
    channels["telegram"].health.failed_fatally("unauthorized")
    assert "stopped" in _target(routes, "telegram")["reason"]
    channels["telegram"].health.ok()
    monkeypatch.setenv("AUTONOMY_OWNER_CHAT_ID", OWNER_CHAT + "x")
    broken = _target(routes, "telegram")
    assert broken["ready"] is False and OWNER_CHAT not in json.dumps(broken) and "1:fixture" not in json.dumps(broken)
    channels.pop("telegram")
    assert _target(routes, "telegram")["ready"] is False


def _target(routes, name):
    report = routes.get("/api/jobs/doctor", headers=ADMIN).json()
    return next(row for row in report["delivery_targets"] if row["id"] == name)


class RouteHub:
    """The hub client ``nerva`` uses, over the app's own routes."""

    def __init__(self, routes):
        self.routes = routes

    def request(self, method, path, body=None):
        reply = self.routes.request(method, path, json=body, headers=ADMIN)
        if reply.status_code >= 400:
            raise HubError(reply.status_code, str(reply.json()))
        return reply.json()

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body=None):
        return self.request("POST", path, body)


def nerva(hub, *args):
    out, err = io.StringIO(), io.StringIO()
    code = cli(["jobs", *args], context=Context(environ={}, out=out, err=err, client_factory=lambda _env: hub))
    return code, out.getvalue(), err.getvalue()


def test_cli_warns_about_an_unready_target_but_saves_it(client):
    routes, runner, _channels = client
    hub = RouteHub(routes)
    code, out, err = nerva(hub, "create", "--blueprint", "reminder", "--param", "message=water",
                           "--deliver", "telegram,voice,pager", "--no-first-run", "--json")
    assert code == EXIT_OK and "Telegram" not in err and "telegram" not in err
    assert "voice cannot receive results now: Speech output is not running" in err
    assert "pager cannot receive results now: no channel with this name is connected" in err
    job_id = json.loads(out)["job"]["id"]
    assert runner.store.get(job_id).options["deliver"] == ["telegram", "voice", "pager"]

    # The whole owner path in the shell; a new destination keeps every other option.
    code, _out, err = nerva(hub, "edit", job_id, "--when", "every day at 11", "--options", '{"repeat": 4}',
                            "--deliver", "web")
    assert code == EXIT_OK and err == ""
    assert nerva(hub, "edit", job_id, "--deliver", "telegram", "--no-continuity")[0] == EXIT_OK
    job = runner.store.get(job_id)
    assert job.cron == "0 11 * * *"
    assert job.options == {"repeat": 4, "deliver": ["telegram"], "continuity": False}
    assert nerva(hub, "edit", job_id, "--deliver", "none")[2] == ""
    assert runner.store.get(job_id).options["deliver"] == []
    assert nerva(hub, "edit", job_id, "--deliver", "default")[0] == EXIT_OK
    assert runner.store.get(job_id).options == {"repeat": 4, "continuity": False}
    assert nerva(hub, "pause", job_id, "--reason", "holiday")[0] == EXIT_OK
    assert runner.store.get(job_id).paused_reason == "holiday"
    assert nerva(hub, "resume", job_id)[0] == EXIT_OK and runner.store.get(job_id).runnable
    code, out, _err = nerva(hub, "run", job_id)
    assert code == EXIT_OK and "accepted" in out and len(runner.store.dispatch.outstanding()) == 1
    assert nerva(hub, "remove", job_id)[0] == EXIT_OK and runner.store.list() == []


def test_cli_warns_when_the_default_channel_is_not_ready(client):
    """``--deliver default`` stands for Telegram, or for the channel the job's reminder names."""
    routes, runner, channels = client
    hub = RouteHub(routes)
    channels.pop("telegram")
    lost = "telegram cannot receive results now: channel 'telegram' is not connected"

    def create(action, *more):
        code, out, err = nerva(hub, "create", "--name", "n", "--when", "every day at 9", "--no-first-run",
                               "--action", json.dumps(action), "--deliver", "default", "--json", *more)
        assert code == EXIT_OK
        return json.loads(out)["job"]["id"], err

    plain, err = create({"type": "remind", "message": "m"})
    assert lost in err and "deliver" not in runner.store.get(plain).options
    on_web, err = create({"type": "remind", "message": "m", "channel": "web"})
    assert err == ""
    assert create({"type": "ask", "prompt": "p", "deliver": False})[1] == ""     # sends no result
    for more in ((), ("--options", '{"repeat": 4}')):                            # an edit reads the saved action
        assert lost in nerva(hub, "edit", plain, "--deliver", "default", *more)[2]
        assert nerva(hub, "edit", on_web, "--deliver", "default", *more)[2] == ""
    spoken = json.dumps({"type": "remind", "message": "m", "channel": "voice"})  # and a new action when it brings one
    code, _out, err = nerva(hub, "edit", on_web, "--deliver", "default", "--action", spoken)
    assert code == EXIT_OK and "voice cannot receive results now: Speech output is not running" in err
    assert nerva(hub, "edit", plain, "--name", "renamed")[2] == ""               # nothing about delivery was asked


@pytest.mark.parametrize("choice", ["", "telegram,", "none,web", "default,web"])
def test_cli_refuses_an_unclear_target_choice_before_calling_the_hub(choice):
    class Closed:
        def __getattr__(self, name):
            pytest.fail("the hub was called")

    for args in (("create", "--blueprint", "reminder"), ("edit", "abc")):
        code, _out, err = nerva(Closed(), *args, "--deliver", choice)
        assert code == EXIT_USAGE and "--deliver" in err
