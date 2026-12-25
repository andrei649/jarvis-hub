"""H459: a job fires on time although no hub runs, once, and the hub that was started for it ends again.

The hub is the one a person runs (``tests/support/rehearsal_hub.py``), killed as in a crash. The scheduler outside
it is a disposable one: it reads ``jobs/wake.json``, waits until the time in it and runs the command in it.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from agents.core.install_identity import hub_lock_taken
from tests.support.rehearsal_hub import rehearsal

pytestmark = pytest.mark.timeout(330)


def until(done, seconds: float = 60.0):
    limit = time.monotonic() + seconds
    while not (value := done()):
        assert time.monotonic() < limit, "it did not happen in time"
        time.sleep(0.2)
    return value


def choose(hub, trigger: str) -> None:
    status, answer = hub.request("PUT", "/api/admin/settings/jobs", {"values": {"wake": trigger}})
    assert status == 200, answer


def in_two_minutes(hub) -> tuple[str, datetime]:
    """A reminder for a full minute, more than one and less than two from now, and when it is due."""
    zone = ZoneInfo(hub.json("GET", "/api/jobs")["scheduler"]["timezone"])
    due = (datetime.now(zone) + timedelta(seconds=125)).replace(second=0, microsecond=0)
    status, answer = hub.request("POST", "/api/jobs", {
        "name": "plants", "schedule_text": f"{due.minute} {due.hour} * * *", "first_run": False,
        "action": {"type": "remind", "message": "Water the plants"}, "options": {"deliver": []}})
    assert status == 201, answer
    return json.loads(answer)["job"]["id"], due


def runs(hub) -> list[tuple[str, datetime]]:
    db = sqlite3.connect(hub.data / "autonomy" / "jobs.db", timeout=20)
    rows = db.execute("SELECT status, started_at FROM job_runs ORDER BY id").fetchall()
    db.close()
    return [(status, datetime.fromisoformat(at)) for status, at in rows]


def record(hub) -> dict | None:
    path = hub.data / "jobs" / "wake.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def test_a_job_fires_once_and_on_time_though_the_hub_was_killed(tmp_path):
    with rehearsal(tmp_path, seconds=300) as hub:
        hub.start()
        choose(hub, "file")
        _job, due = in_two_minutes(hub)
        told = until(lambda: (found := record(hub)) and datetime.fromisoformat(found["at"]) < due and found, 40)
        assert hub.json("GET", "/api/jobs")["scheduler"]["wake"]["trigger"] == "file"
        hub.kill()
        assert not hub_lock_taken(hub.data) and runs(hub) == []

        # Another program from here on. It knows nothing of Nerva but this file.
        time.sleep(max(0.0, datetime.fromisoformat(told["at"]).timestamp() - time.time()))
        env = {key: value for key, value in hub._environment().items() if not key.startswith("JARVIS_")}
        with (tmp_path / "woken.log").open("wb") as log:
            woken = subprocess.Popen(told["command"], cwd=told["folder"], env=env, stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=subprocess.STDOUT, start_new_session=os.name != "nt")
        try:
            until(lambda: hub_lock_taken(hub.data), 60)
            second = subprocess.run(told["command"], cwd=told["folder"], env=env, capture_output=True, text=True,
                                    timeout=60, check=False)
            assert (second.returncode, second.stdout) == (0, "a hub runs on this data folder, and fires its jobs itself\n")
            try:
                woken.wait(200)                                             # it ends by itself
            except subprocess.TimeoutExpired:
                pytest.fail("the woken hub went on\n" + (tmp_path / "woken.log").read_text(encoding="utf-8", errors="replace")[-6000:])
        finally:
            woken.kill()
            woken.wait(30)
        said = (tmp_path / "woken.log").read_text(encoding="utf-8", errors="replace")
        ((status, at),) = runs(hub)
        assert status == "ok" and timedelta(0) <= at - due < timedelta(seconds=20), (at, due, said[-3000:])
        assert "the scheduled jobs are done, so this hub ends" in said and not hub_lock_taken(hub.data)
        # Before it ended it said when the next one is due. Too early, a wake starts nothing.
        assert datetime.fromisoformat(record(hub)["at"]) > due + timedelta(hours=20)
        early = subprocess.run(told["command"], cwd=told["folder"], env=env, capture_output=True, text=True, timeout=60,
                               check=False)
        assert early.returncode == 0 and early.stdout.startswith("no job is due before ")
        assert {row["host"] for row in hub.outgoing()} <= {"openaipublic.blob.core.windows.net"}      # the tokenizer's words

        hub.start()                                                         # the owner's own hub finds nothing to catch up
        assert len(runs(hub)) == 1
        choose(hub, "off")
        until(lambda: record(hub) is None, 40)
