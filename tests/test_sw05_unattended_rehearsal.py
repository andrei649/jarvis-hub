"""SW-05: unattended work runs once per due time, or says that it is not sure.

One hub, as a person runs it, with a model, a bot and three chats on loopback. A job comes due and
sends its result to a chat that accepts it, one that refuses it and one that writes it down and never
answers. The hub is killed during that third send and started again after the next due time.

``frontend/src/test/fixtures/job-deliveries-after-crash.json`` is what this hub answers afterwards;
``frontend/src/panels/jobs.test.tsx`` shows those rows in the desktop. Two profiles, one clean stop
and the retry in the wrong profile are in ``tests/test_h146_job_lifecycle.py``.
"""

from __future__ import annotations

import io
import json
import re
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agents.cli.nerva import EXIT_FAILED, EXIT_OK, Context
from agents.cli.nerva import main as cli
from agents.core.install_identity import hub_lock_taken
from tests.support.fake_openai_server import FakeOpenAIServer
from tests.support.rehearsal_hub import rehearsal
from tests.support.telegram_sink import TelegramSink

pytestmark = pytest.mark.timeout(290)   # two starts of a real hub and the wait for a real minute

DESKTOP = Path(__file__).resolve().parents[1] / "frontend/src/test/fixtures/job-deliveries-after-crash.json"
PROMPT, PAUSED_PROMPT = "Report the harvest.", "Report the frost."
RECEIPTS = "/api/jobs/deliveries?limit=50&open_only=false"
HOUR = timedelta(hours=1)


class Model(FakeOpenAIServer):
    """Every answer is a text of its own, so a second call for one due time cannot hide."""

    def calls(self, prompt: str) -> int:
        return sum(prompt in json.dumps(row["body"]) for row in list(self.requests))

    def reply(self, system: str, prompt: str) -> str:
        return f"harvest {self.calls(PROMPT)}"


class Rehearsal:
    def __init__(self, hub, model, sink):
        self.hub, self.model, self.sink = hub, model, sink
        self.owner = sink.chat(1000)   # the owner's own chat, where the hub also puts cards of its own
        self.accepts = sink.chat(1001)
        self.refuses = sink.chat(1002, answer="refuse")
        self.drops = sink.chat(1003, answer="drop")
        with (hub.data / ".env").open("a", encoding="utf-8") as env:
            env.write(sink.settings(token="1:rehearsal")
                      + "AUTONOMY_OWNER_CHAT_ID=1000\nTELEGRAM_ALLOWED_USER_IDS=1000\n")

    def sinks(self) -> list[list[str]]:
        """The file of each chat, as it is on disk now."""
        return [chat.lines() for chat in (self.accepts, self.refuses, self.drops)]

    def ask_job(self, name: str, prompt: str, minute: int) -> str:
        job = self.hub.request("POST", "/api/jobs", {
            "name": name, "schedule_text": f"{minute} * * * *", "first_run": False,
            "action": {"type": "ask", "prompt": prompt},
            "options": {"deliver": ["#accepts", "#refuses", "#drops"]}})
        assert job[0] == 201, job
        return json.loads(job[1])["job"]["id"]

    def job(self, job_id: str) -> dict:
        return next(job for job in self.hub.json("GET", "/api/jobs")["jobs"] if job["id"] == job_id)

    def receipts(self) -> list[dict]:
        return self.hub.json("GET", RECEIPTS)["deliveries"]

    def runs(self, job_id: str) -> list[dict]:
        return self.hub.json("GET", f"/api/jobs/{job_id}/runs")["runs"]

    def sql(self, statement: str, *values) -> list:
        with sqlite3.connect(self.hub.data / "autonomy" / "jobs.db", timeout=20) as db:
            rows = db.execute(statement, values).fetchall()
        db.close()
        return rows

    def nerva(self, *args: str) -> tuple[int, str]:
        """``nerva jobs deliveries …`` against the running hub."""
        out = io.StringIO()
        saved = dict(line.split("=", 1) for line in (self.hub.data / ".env").read_text(encoding="utf-8").splitlines())
        environ = {"NERVA_HUB_URL": f"http://127.0.0.1:{self.hub.port}",
                   "JARVIS_ADMIN_TOKEN": saved["JARVIS_ADMIN_TOKEN"]}
        code = cli(["jobs", "deliveries", *args], context=Context(environ=environ, out=out, err=out))
        return code, out.getvalue()


@pytest.fixture
def place(tmp_path):
    with (Model() as model, TelegramSink(tmp_path) as sink,
          rehearsal(tmp_path, model=model, seconds=260) as hub):
        yield Rehearsal(hub, model, sink)


def _until(done, seconds: float = 60.0):
    limit = time.monotonic() + seconds
    while not (value := done()):
        assert time.monotonic() < limit, "it did not happen in time"
        time.sleep(0.3)
    return value


def _an_hour_passes(place: Rehearsal) -> None:
    """The jobs are due once an hour. Instead of waiting for it, what is saved gets an hour older."""
    for table, key, column in (("jobs", "id", "updated_at"), ("job_ticks", "job_id", "slot"),
                               ("job_runs", "id", "started_at")):
        for row, stamp in place.sql(f"SELECT {key},{column} FROM {table} WHERE {column} != ''"):  # nosec B608
            place.sql(f"UPDATE {table} SET {column}=? WHERE {key}=?",  # nosec B608
                      (datetime.fromisoformat(stamp) - HOUR).isoformat(), row)


def _for_the_desktop(rows: list[dict]) -> list[dict]:
    """The hub's answer without what differs in each rehearsal."""
    return [{**row, "job_id": "harvest", "revision": f"revision-{row['id']}",
             "created_at": f"2026-12-24T{9 + row['run_id']:02}:00:00+00:00"} for row in rows]


def test_a_job_whose_hub_is_killed_during_a_send_runs_once_per_due_time_and_keeps_what_is_uncertain(place):
    hub, model = place.hub, place.model
    hub.start()
    # Equal hours: no quiet hours. The default, 22 to 7, holds the messages of a test at night.
    hub.json("PUT", "/api/admin/settings/ambient", {"values": {"quiet_hours_start": 0, "quiet_hours_end": 0}})
    hub.json("PUT", "/api/admin/settings/channels", {"values": {"directory": {
        name: {"channel": "telegram", "chat_id": chat}
        for name, chat in (("accepts", 1001), ("refuses", 1002), ("drops", 1003))}}})

    place.drops.hold = True
    minute = (datetime.now(UTC) + timedelta(seconds=70)).minute   # ten seconds or more from now
    paused = place.ask_job("frost", PAUSED_PROMPT, minute)
    hub.json("POST", f"/api/jobs/{paused}/pause", {"reason": "winter"})
    harvest = place.ask_job("harvest", PROMPT, minute)
    # Both are two hours old: the pause, not their age, is what keeps one of them from a missed time.
    place.sql("UPDATE jobs SET created_at=?,updated_at=?", *[(datetime.now(UTC) - 2 * HOUR).isoformat()] * 2)
    assert place.sinks() == [[], [], []]

    assert place.drops.wait(90), hub.last_lines()
    assert place.job(harvest)["last_delivery_status"] == "unknown", "it is being sent"
    hub.kill()
    place.drops.release()
    place.drops.hold = False
    first = [["accept harvest 1"], ["refuse harvest 1"], ["drop harvest 1"]]
    assert place.sinks() == first
    assert not hub_lock_taken(hub.data)

    _an_hour_passes(place)
    hub.start()
    runs = _until(lambda: (found := place.runs(harvest))[1:] and found[0]["status"] != "pending" and found)

    # One model call and one message to each chat for each of the two due times.
    assert [run["status"] for run in runs] == ["failed", "unknown"]
    assert "not replayed" in runs[1]["summary"]
    assert model.calls(PROMPT) == 2
    both = [["accept harvest 1", "accept harvest 2"], ["refuse harvest 1", "refuse harvest 2"],
            ["drop harvest 1", "drop harvest 2"]]
    assert place.sinks() == both and place.sink.strays == []
    assert [row["action"] for row in hub.json("GET", "/api/jobs")["scheduler"]["recovery"]["recent"]] == ["queued"]

    # Execution apart from delivery: what the desktop gets, and the same in the terminal.
    rows = place.receipts()
    assert _for_the_desktop(rows) == json.loads(DESKTOP.read_text(encoding="utf-8"))
    expected = {("#accepts", "sent"): "no action", ("#refuses", "unsent"): "retry, acknowledge",
                ("#drops", "unknown"): "acknowledge"}
    code, listed = place.nerva("list", "--all")
    assert code == EXIT_OK
    shown = [re.fullmatch(r"#(\d)  job (\w+)  run #(\d)  (\S+) -> Telegram, \S+  (\w+)  attempts 1  revision (\w+)  (.+)", line).groups()
             for line in listed.splitlines()]
    assert shown == [(str(row["id"]), harvest, str(row["run_id"]), row["target"], row["status"], row["revision"],
                      expected[row["target"], row["status"]]) for row in rows]
    assert "  sent  " not in place.nerva("list")[1], "nothing to decide about a message that was accepted"

    # The paused job missed both times and stays as it was.
    still = place.job(paused)
    assert (still["paused_reason"], still["attempts"], still["last_run_at"]) == ("winter", 0, None)
    assert place.runs(paused) == [] and model.calls(PAUSED_PROMPT) == 0

    # A second hub on the same data is refused, and sends nothing.
    second = hub.start_beside()
    assert second.returncode == 1 and "Nerva is already running on this data root" in second.stderr

    # The refused message can be sent again, once: the saved text, without another run.
    refused, uncertain = (next(row for row in rows if (row["run_id"], row["target"]) == (1, target))
                          for target in ("#refuses", "#drops"))
    place.refuses.answer = "accept"
    code, said = place.nerva("retry", str(refused["id"]), "--revision", refused["revision"])
    assert code == EXIT_OK and "sent" in said
    sent = [both[0], [*both[1], "accept harvest 1"], both[2]]
    assert place.sinks() == sent
    current = {row["id"]: row for row in place.receipts()}
    for revision in (refused["revision"], current[refused["id"]]["revision"]):
        assert place.nerva("retry", str(refused["id"]), "--revision", revision)[0] == EXIT_FAILED

    # The uncertain one cannot, from the kill or from the lost connection. Only the owner closes it.
    for row in (row for row in rows if row["target"] == "#drops"):
        assert place.nerva("retry", str(row["id"]), "--revision", row["revision"])[0] == EXIT_FAILED
    assert place.nerva("show", str(uncertain["id"])) == (EXIT_OK, "harvest 1\n")
    code, said = place.nerva("acknowledge", str(uncertain["id"]), "--revision", uncertain["revision"])
    assert code == EXIT_OK and "closed without sending" in said
    assert {row["id"]: row["status"] for row in place.receipts()} == {
        6: "unknown", 5: "unsent", 4: "sent", 3: "acknowledged", 2: "sent", 1: "sent"}

    hub.stop()   # whatever still ran has ended before the last look at the files
    assert place.sinks() == sent and place.sink.strays == []
    assert not re.search(r"harvest \d", "\n".join(place.owner.lines())), "no result goes to a chat the job does not name"
    assert model.calls(PROMPT) == 2
    assert {row["host"] for row in hub.outgoing()} <= {"openaipublic.blob.core.windows.net"}
