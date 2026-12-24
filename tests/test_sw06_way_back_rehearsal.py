"""SW-06: going back to the earlier installation loses nothing and never leaves two jobs live.

Two profiles, each with its own hub as a person runs it, stand in for the two installations. Both
have the same job and send its message to one chat, whose file is the sink. The commands are read
from the numbered checklist in ``docs/WORKSHOP_ROADMAP.md`` (``#way-back``) and run as they stand
there, first in that order and then with the old job started first.
"""

from __future__ import annotations

import io
import json
import re
import shlex
import subprocess  # nosec B404 - this interpreter with a fixed program
import sys
import time
import urllib.error
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agents.cli import nerva
from agents.cli.client import HubClient
from agents.cli.nerva import EXIT_FAILED, EXIT_NO_HUB, EXIT_OK, Context
from agents.core import profile_endpoint
from agents.core.install_identity import HUB_LOCK_FILE, _pid_alive, hub_lock_taken
from tests.support.rehearsal_hub import REPO, free_port, rehearsal
from tests.support.telegram_sink import Chat, TelegramSink

MINUTE = timedelta(minutes=1)
RIGHT, WRONG = [1, 2, 3, 4, 5, 6, 7, 8], [7, 1, 2, 3, 4, 5, 6, 8]


def checklist() -> dict[int, list[str]]:
    """The commands of each numbered step of the roadmap's way back."""
    text = (REPO / "docs/WORKSHOP_ROADMAP.md").read_text(encoding="utf-8").split('<a id="way-back"></a>', 1)[1]
    steps: dict[int, list[str]] = {}
    for line in text.splitlines():
        if found := re.match(r"(\d+)\. ", line):
            steps[int(found[1])] = re.findall(r"`nerva ([^`]+)`", line)
        elif steps:
            break
    return steps


class Sink(Chat):
    """The one destination. Each line has the minute in which the message came."""

    def take(self, text: str) -> str:
        return super().take(f"{datetime.now(UTC):%H:%M} {text}")


def sent_at(lines: list[str]) -> dict[str, list[str]]:
    """The sink check: for each due time, the installations that sent a message for it."""
    found: dict[str, list[str]] = {}
    for line in lines:
        _answer, minute, text = line.split(" ", 2)
        found.setdefault(minute, []).append(text.removeprefix("report from "))
    return {minute: sorted(names) for minute, names in found.items()}


def two_owners(lines: list[str]) -> list[str]:
    return [minute for minute, names in sent_at(lines).items() if len(set(names)) > 1]


def run_cli(environ: dict, *words: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = nerva.main(list(words), context=Context(environ=environ, out=out, err=err, inp=io.StringIO()))
    return code, out.getvalue(), err.getvalue()


@pytest.fixture(scope="module", autouse=True)
def one_parser():
    """The real parser, built once: it takes longer than a command."""
    parser = nerva.build_parser()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(nerva, "build_parser", lambda: parser)
        yield


class WayBack:
    def __init__(self, hub, sink: TelegramSink, folder: Path) -> None:
        self.new, self.old = hub, hub.beside("old")
        self.folder = folder
        self.sink = sink.chats[1001] = Sink(folder / "sink.txt", "accept")
        sink.chat(1000)                     # the owner's own chat, where a hub puts cards of its own
        for number, one in enumerate((self.new, self.old), 1):
            with (one.data / ".env").open("a", encoding="utf-8") as env:   # a bot of its own for each
                env.write(sink.settings(token=f"{number}:rehearsal")
                          + "AUTONOMY_OWNER_CHAT_ID=1000\nTELEGRAM_ALLOWED_USER_IDS=1000\n")
        self.environ = {"JARVIS_HOME": str(hub.folder / "data"), "JARVIS_ADMIN_TOKEN": hub._token}
        self.steps = checklist()
        self.jobs: dict[str, str] = {}
        self.ran: list[int] = []

    def cli(self, *words: str, code: int = EXIT_OK) -> str:
        done = run_cli(self.environ, *words)
        assert done[0] == code, (words, done)
        return done[1]

    def job(self, name: str) -> dict:
        reply = json.loads(self.cli("-p", name, "jobs", "list", "--json"))
        return next(job for job in reply["jobs"] if job["id"] == self.jobs[name])

    def do(self, number: int, code: int = EXIT_OK, **values: str) -> list[str]:
        """The commands of one step, exactly as the checklist has them, with its capitals filled in."""
        said = []
        for command in self.steps[number]:
            words = [values.get(word, {"NEW": "new", "OLD": "old"}.get(word, word)) for word in shlex.split(command)]
            if "JOB_ID" in words:
                words[words.index("JOB_ID")] = self.jobs[words[1]]
            assert not [word for word in words if re.fullmatch(r"[A-Z_]{3,}", word)], command
            said.append(self.cli(*words, code=code))
        self.ran.append(number)
        return said

    # ── the two installations ──
    def prepare(self, hub, minutes: str) -> None:
        """The same job in each installation, to the same chat. Equal hours are no quiet hours."""
        hub.json("PUT", "/api/admin/settings/ambient", {"values": {"quiet_hours_start": 0, "quiet_hours_end": 0}})
        hub.json("PUT", "/api/admin/settings/channels",
                 {"values": {"directory": {"sink": {"channel": "telegram", "chat_id": 1001}}}})
        name = hub.profile
        made = json.loads(self.cli(
            "-p", name, "jobs", "create", "--name", "report", "--when", f"{minutes} * * * *", "--no-first-run",
            "--action", json.dumps({"type": "remind", "message": f"report from {name}"}), "--deliver", "#sink", "--json"))
        self.jobs[name] = made["job"]["id"]
        self.cli("-p", name, "jobs", "pause", self.jobs[name], "--reason", "not here yet")

    def work(self, hub, words: str) -> tuple[str, str]:
        """One conversation and one Workshop card, made as the owner makes them."""
        session = json.loads(self.cli("-p", hub.profile, "chat", "--json", words))["session_id"]
        status, answer = hub.request("POST", "/api/workshop/boards", {"title": f"Board: {words}"})
        assert status == 201, answer
        board = json.loads(answer)["board"]["id"]
        status, answer = hub.request("POST", f"/api/workshop/boards/{board}/cards",
                                     {"title": "Notes", "content": f"card: {words}"})
        assert status == 201, answer
        return session, board

    def many_more_conversations(self) -> None:
        """As after a few days of use: the short list, which shows the newest 20, no longer has the first one."""
        for number in range(20):
            turns = [{"role": "user", "content": f"later {number}", "timestamp": datetime.now(UTC).isoformat()}]
            status, answer = self.new.request("POST", "/sessions/import", {
                "source": "claude", "external_id": f"later-{number}", "turns": turns,
                "request_id": str(uuid.uuid4())})
            assert status == 201, answer

    def lose_a_delivery(self) -> None:
        """The new job, still paused, is run once by hand, and the chat takes the message without answering."""
        self.sink.answer = "drop"
        self.cli("-p", "new", "jobs", "run", self.jobs["new"])
        _until(lambda: self.open_deliveries() and "unknown" in self.open_deliveries()[0])
        self.sink.answer = "accept"

    def open_deliveries(self) -> list[list[str]]:
        rows = self.cli("-p", "new", "jobs", "deliveries", "list").splitlines()
        return [re.split(r"  +", row) for row in rows if row.startswith("#")]

    def kept(self, session: str, board: str, run: int) -> dict:
        """What the old installation had before, as it answers now."""
        transcript = json.loads(self.cli("-p", "old", "sessions", "transcript", session, "--all"))
        for changes_on_reading in ("exported_at", "generated_at"):
            transcript.pop(changes_on_reading, None)
        runs = json.loads(self.cli("-p", "old", "jobs", "runs", self.jobs["old"], "--json"))["runs"]
        return {"conversation": transcript, "board": self.old.json("GET", f"/api/workshop/boards/{board}")["board"],
                "run": next(row for row in runs if row["id"] == run)}

    # ── the steps ──
    def walk(self, numbers: list[int], **given) -> None:
        for number in numbers:
            getattr(self, f"step_{number}")(**given)

    def step_1(self, session: str, **_) -> None:
        sessions, archived, new_jobs, old_jobs = self.do(1)
        assert session in sessions and session not in archived and self.jobs["new"] in new_jobs and self.jobs["old"] in old_jobs
        state = "paused" if self.ran == [1] else "on"
        assert re.search(rf"^{self.jobs['old']}  {state} ", old_jobs, re.MULTILINE), old_jobs

    def step_2(self, session: str, board: str, files: str, **_) -> None:
        chat, card = self.folder / f"chat-{files}.json", self.folder / f"board-{files}.json"
        self.do(2, SESSION_ID=session, CHAT_FILE=str(chat))
        # What the desktop's Preview copy and Choose destination and save do.
        ready = self.new.json("POST", f"/api/workshop/boards/{board}/handoff/preview")
        status, data = self.new.request("GET", f"/api/workshop/handoff/download/{ready['snapshot_id']}")
        assert status == 200
        card.write_bytes(data)

    def step_3(self, **_) -> None:
        assert self.jobs["new"] in self.do(3)[1]
        assert self.job("new")["paused_reason"] == "way back"
        _until(lambda: "pending" not in self.cli("-p", "new", "jobs", "runs", self.jobs["new"]))

    def step_4(self, **_) -> None:
        [row] = self.open_deliveries()
        assert row[4] == "unknown" and row[-1] == "acknowledge", "it cannot be sent a second time"
        before = self.sink.lines()
        self.do(4, DELIVERY_ID=row[0].removeprefix("#"), REVISION=row[6].removeprefix("revision "))
        assert self.open_deliveries() == []
        assert [line for line in self.sink.lines() if line.endswith("new")] == [
            line for line in before if line.endswith("new")], "settling sends nothing"

    def step_5(self, **_) -> None:
        assert self.steps[5] == []                       # Ctrl+C, no command
        self.pid = int((self.new.data / HUB_LOCK_FILE).read_text(encoding="ascii"))
        assert _pid_alive(self.pid) and hub_lock_taken(self.new.data)
        self.new.stop()
        self.ran.append(5)

    def step_6(self, **_) -> None:
        [said] = self.do(6, code=EXIT_FAILED)
        assert re.search(rf"^  scheduler: +no process owns the scheduler; last owner PID {self.pid}, started \S+ "
                         r"\(that process has ended\)$", said, re.MULTILINE), said
        assert "No usable local profile endpoint" in run_cli(self.environ, "-p", "new", "status")[2]
        assert not _pid_alive(self.pid) and not hub_lock_taken(self.new.data)

    def step_7(self, **_) -> None:
        if datetime.now(UTC).second > 50:                # no due time while the command runs
            time.sleep(61 - datetime.now(UTC).second)
        self.do(7)
        assert self.job("old")["runnable"]

    def step_8(self, due: list[datetime], **_) -> None:
        """Wait until something came for the last of *due*."""
        _until(lambda: f"{due[-1]:%H:%M}" in sent_at(self.sink.lines()), 60.0 * len(due) + 60)
        [self.runs] = self.do(8)


def _until(done, seconds: float = 60.0):
    limit = time.monotonic() + seconds
    while not (value := done()):
        assert time.monotonic() < limit, "it did not happen in time"
        time.sleep(0.3)
    return value


def _next_minutes(count: int) -> list[datetime]:
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    return [now + MINUTE * step for step in range(1, count + 1)]


@pytest.mark.timeout(560)   # three starts of a real hub and the wait for four real due times
def test_the_checklist_brings_the_work_back_with_one_message_per_due_time_and_the_wrong_order_shows_two(tmp_path):
    with TelegramSink(tmp_path) as sink, rehearsal(tmp_path, profile="new", seconds=520) as hub:
        place = WayBack(hub, sink, tmp_path)
        new, old = place.new, place.old
        assert sorted(place.steps) == RIGHT
        old.start()
        new.start()
        # Due every minute while this test runs. The product takes no more than twelve due times an hour.
        minutes = ",".join(str(moment.minute) for moment in sorted(_next_minutes(12), key=lambda m: m.minute))
        for one in (old, new):
            place.prepare(one, minutes)

        # What the old installation has from before: a conversation, a card and a delivered result.
        earlier = place.work(old, "what the old one knows")
        place.cli("-p", "old", "jobs", "run", place.jobs["old"])
        run = _until(lambda: (rows := json.loads(place.cli("-p", "old", "jobs", "runs", place.jobs["old"], "--json"))["runs"])
                     and rows[0]["status"] == "ok" and rows[0]["id"])
        before = place.kept(*earlier, run)
        assert "what the old one knows" in json.dumps(before["conversation"])

        # ── the checklist, in its order ──
        session, board = place.work(new, "what only the new one knows")
        place.many_more_conversations()
        place.lose_a_delivery()
        place.cli("-p", "new", "jobs", "resume", place.jobs["new"])
        place.walk(RIGHT[:4], session=session, board=board, files="first")
        _a_hub_that_runs_is_not_called_gone(place)
        place.walk(RIGHT[4:6])
        assert place.job("old")["paused_reason"] and "old" not in str(sent_at(place.sink.lines()[1:]))
        moved = len(place.sink.lines())
        place.step_7()
        due = _next_minutes(3)
        place.walk(RIGHT[7:], due=due)
        assert place.ran == RIGHT

        back = place.sink.lines()[moved:]
        assert sent_at(back) == {f"{moment:%H:%M}": ["old"] for moment in due}, place.runs
        assert two_owners(back) == []
        assert len(place.runs.splitlines()) == 1 + 3, "the earlier run and one for each due time, none made up"
        # Nothing is lost: the files are readable with the new installation stopped, the old one has what it had.
        assert "what only the new one knows" in json.dumps(json.loads((tmp_path / "chat-first.json").read_text("utf-8")))
        [card] = json.loads((tmp_path / "board-first.json").read_text("utf-8"))["payload"]["board"]["cards"]
        assert card["versions"][-1]["content"] == "card: what only the new one knows"
        assert place.kept(*earlier, run) == before

        # ── the same steps with the old job started first ──
        place.cli("-p", "old", "jobs", "pause", place.jobs["old"], "--reason", "trying the new one again")
        new.start()
        assert place.job("new")["paused_reason"] == "way back", "a restart does not start the job"
        session, board = place.work(new, "a second try")
        place.lose_a_delivery()
        place.cli("-p", "new", "jobs", "resume", place.jobs["new"])
        place.ran, again = [], len(place.sink.lines())
        place.step_7()
        [wrong] = _next_minutes(1)
        _until(lambda: len(sent_at(place.sink.lines()[again:]).get(f"{wrong:%H:%M}", ())) > 1, 120)
        place.walk(WRONG[1:], session=session, board=board, files="second", due=[wrong])
        assert place.ran == WRONG
        old.stop()                                       # whatever still ran has ended before the last look
        assert sent_at(place.sink.lines()[again:])[f"{wrong:%H:%M}"] == ["new", "old"]
        assert f"{wrong:%H:%M}" in two_owners(place.sink.lines()[again:])
        assert sink.strays == []
        assert {row["host"] for row in new.outgoing()} <= {"openaipublic.blob.core.windows.net"}


def _a_hub_that_runs_is_not_called_gone(place: WayBack) -> None:
    """Without its address record the hub cannot be reached, and it still runs the jobs."""
    record = place.new.data / profile_endpoint.FILE
    aside = record.with_suffix(".aside")
    record.rename(aside)
    try:
        said = place.cli("-p", "new", "status", code=EXIT_FAILED)
    finally:
        aside.rename(record)
    pid = (place.new.data / HUB_LOCK_FILE).read_text(encoding="ascii").strip()
    assert re.search(rf"^  scheduler: +the hub owns this profile's scheduler: PID {pid}, ", said, re.MULTILINE), said
    assert "still running" in said and "no process owns" not in said


_OWNS_THE_SCHEDULER = """
import sys
from agents.core.autonomy.jobs_owner import SchedulerOwner
owner = SchedulerOwner(sys.argv[1])
assert owner.claim()
print("ready", flush=True)
sys.stdin.read()
"""


def test_status_without_a_hub_says_whether_the_process_that_ran_the_jobs_has_ended(tmp_path):
    """Here for the default profile, with an address that nothing answers."""
    environ = {"JARVIS_HOME": str(tmp_path), "NERVA_HUB_URL": f"http://127.0.0.1:{free_port()}"}

    def scheduler() -> str:
        code, out, _err = run_cli(environ, "status")
        assert code == EXIT_NO_HUB
        return "".join(line for line in out.splitlines() if line.startswith("  scheduler:"))

    assert scheduler() == "", "no scheduler ever ran here"
    assert not list(tmp_path.iterdir()), "asking leaves nothing behind"
    store = tmp_path / "autonomy" / "jobs.db"
    store.parent.mkdir()
    with subprocess.Popen([sys.executable, "-c", _OWNS_THE_SCHEDULER, str(store)], cwd=REPO,  # nosec B603
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as other:
        assert other.stdout.readline() == "ready\n"
        said = scheduler()
        assert f"PID {other.pid}" in said and "still running" in said
        other.stdin.close()
        other.wait(30)
    said = scheduler()
    assert f"no process owns the scheduler; last owner PID {other.pid}" in said and "has ended" in said

    # Another computer's hub: this computer's folder says nothing about it.
    def unreachable(*_args, **_kwargs):
        raise urllib.error.URLError("refused")

    out = io.StringIO()
    away = Context(environ=environ, out=out, err=out,
                   client_factory=lambda _environ: HubClient("http://192.0.2.1:8080", opener=unreachable))
    assert nerva.main(["status"], context=away) == EXIT_NO_HUB
    assert "scheduler" not in out.getvalue()
