"""H588: a long program on another machine is started with a yes, goes on when the connection or the hub is gone,
and is then read from where the reading stopped and ended, within the time and the output its request names.

One booted hub serves the file, with a scripted model on loopback and the real approval path. ``ssh`` is a
stand-in that runs the string it is given with ``/bin/sh`` under a home folder of its own, so the real transport,
the real scripts and real programs are used; only the wire is missing.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shlex
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agents.cli.client import HubClient
from agents.core import checkpoint, estop, settings_db
from agents.core.autonomy.run_barriers import _proc_state
from agents.core.environments import processes, remote_jobs
from agents.core.environments.processes import Processes
from agents.core.environments.ssh_transport import SshTransport
from agents.core.memory import session_index
from tests import h176_ssh
from tests.platform_marks import ssh_forward_posix
from tests.test_h066_chat_edit_permission import Model
from tests.test_h302_background_processes import KEY, OWNER, USER
from tests.test_h302_background_processes import Hub as ProgramHub

pytestmark = ssh_forward_posix

SSH = """#!/bin/sh
for said; do :; done
echo call >>"{ctl}/log"
[ -e "{ctl}/down" ] && {{ echo "ssh: connect to host far.test port 22: No route to host" >&2; exit 255; }}
[ -e "{ctl}/silent" ] && exec sleep 20
[ -e "{ctl}/cut-before" ] && {{ rm "{ctl}/cut-before"; echo "client_loop: send disconnect" >&2; exit 255; }}
echo "Welcome to this machine"
if [ -e "{ctl}/cut-after" ]; then
  rm "{ctl}/cut-after"; env -i HOME="{home}" PATH="$PATH" /bin/sh -c "$said" >/dev/null; touch "{ctl}/down"
  echo "client_loop: send disconnect" >&2; exit 255
fi
exec env -i HOME="{home}" PATH="$PATH" /bin/sh -c "$said"
"""

#: Counts, a line for each tick of a file that the test adds to; starts a child, and one that leaves for a session of its own.
PROGRAM = """
import os, subprocess, sys, time
nap = [sys.executable, "-c", "import time; time.sleep(300)"]
print("pids", os.getpid(), subprocess.Popen(nap).pid, subprocess.Popen(nap, start_new_session=True).pid, flush=True)
said = 0
while True:
    want = open("ticks").read().split("\\n")[:-1]
    for line in want[said:]:
        if line.startswith("exit="):
            sys.exit(int(line[5:]))
        print(line, flush=True)
    said = len(want)
    time.sleep(0.02)
"""


def alive(pid: int) -> bool:
    with contextlib.suppress(OSError):
        os.kill(pid, 0)
        return _proc_state(pid) not in {"Z", "X"}
    return False


def until(check, seconds: float = 25.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := check():
            return found
        time.sleep(0.15)
    raise AssertionError("it did not happen in time")


class Hub(ProgramHub):
    def ask(self, session, *calls):
        """Without the hub's own alerts, which come when a service of this computer is down."""
        return [card for card in super().ask(session, *calls) if self.orch.autonomy_queue.get(card).kind == "toolrpc.terminal_run"]

    def ask_for(self, command=None, chat="h588", minutes=5, **more) -> int:
        cards = self.ask(chat, ("terminal_run", {"target": "pi", "command": command or shlex.join([sys.executable, "program.py"]),
                                                 "cwd": str(self.work), "background_minutes": minutes, **more}))
        assert len(cards) == 1, self.model.requests[-1]["messages"][-1]
        return cards[0]

    def begin(self, command=None, **more) -> dict:
        """What the approved start answered."""
        (self.work / "ticks").write_text("")
        card = self.ask_for(command, **more)
        self.accept(card)
        return self.orch.autonomy_queue.get(card).result["result"]

    def tick(self, *lines):
        with open(self.work / "ticks", "a", encoding="utf-8") as ticks:
            ticks.write("".join(f"{line}\n" for line in lines))

    def pids(self, ident) -> list[int]:
        return [int(pid) for pid in until(lambda: self.text(ident)["text"].partition("\n")[0].split()[1:])]

    def ended(self, ident) -> dict:
        def look():
            self.text(ident)
            return next((row for row in [self.record(ident)] if row["status"] != "running"), None)
        return until(look)

    def dies_and_starts_again(self, between=lambda: None):
        """The hub is gone without a word (its followers stop where they are), and another one comes up on its data."""
        async def gone():
            held = self.orch.processes
            tasks = [live.task for live in held._live.values()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        self.client.portal.call(gone)
        between()
        old = self.orch.processes
        self.orch.processes = Processes(estop=estop.is_engaged)
        self.orch.processes.on_end = old.on_end
        self.client.portal.call(asyncio.to_thread, self.orch.processes.recover)       # as `web.py` does at boot
        return self.client.portal.call(self.orch.processes.resume)

    def machine(self, **changes):
        row = {"user": "pi", "hostname": "far.test", "roots": [str(self.work)], **changes}
        os.environ["JARVIS_TERMINAL_SSH_HOSTS"] = json.dumps({"pi": row})

    def calls(self) -> int:
        with contextlib.suppress(OSError):
            return (self.ctl / "log").read_text().count("call")
        return 0


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    from agents import web

    before, home = dict(os.environ), tmp_path_factory.mktemp("h588").resolve()
    files, work, ctl, far = (home / name for name in ("files", "work", "ctl", "far"))
    for folder in (files, work, ctl, far):
        folder.mkdir()
    (work / "program.py").write_text(PROGRAM, encoding="utf-8")
    (home / "known_hosts").write_text("far.test ssh-ed25519 AAAAfirst\n")
    program = home / "ssh"
    program.write_text(SSH.format(ctl=ctl, home=far))
    program.chmod(0o755)
    model = Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(files),
            "JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"], "JARVIS_USER_TOKEN": USER["X-User-Token"],
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "JARVIS_ACTION_KERNEL": "1", "JARVIS_TERMINAL_TARGETS": "1", "JARVIS_TERMINAL_SSH_HOST": "1",
            "JARVIS_TERMINAL_SSH_HOSTS": "{}", "JARVIS_TERMINAL_SSH_KNOWN_HOSTS": str(home / "known_hosts"),
            "JARVIS_KEY_DIR": str(home / "keys"),
        }.items():
            patch.setenv(name, value)
        patch.setattr(SshTransport.__init__, "__kwdefaults__",
                      {**SshTransport.__init__.__kwdefaults__, "ssh_path": str(program)})
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        patch.setattr(remote_jobs, "NEAR", 0.5)
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True, "project_dir": str(files)})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        row = {"user": "pi", "hostname": "far.test", "roots": [str(work)]}
        patch.setenv("JARVIS_TERMINAL_SSH_HOSTS", json.dumps({"pi": row}))

        async def an_earlier_hub():
            return await Processes(home / "data" / "processes").start_elsewhere(
                SshTransport.from_env(), ["sh", "-c", "echo before; exec sleep 300"], str(work), command="long", target="pi", minutes=5)

        left = asyncio.run(an_earlier_hub())
        with TestClient(web.app) as client:
            hub = Hub(client, web.orch, files, model)
            hub.work, hub.ctl, hub.far, hub.left = work, ctl, far, left
            hub.new_chat("h588")
            yield hub
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture(autouse=True)
def nothing_left(hub):
    hub.machine()
    yield
    estop.disengage()
    for name in ("down", "silent", "cut-before", "cut-after"):
        (hub.ctl / name).unlink(missing_ok=True)
    hub.machine()
    os.environ["JARVIS_TERMINAL_SSH_HOST"] = "1"
    for row in hub.get("/api/processes")["processes"]:
        if row["status"] == "running":
            hub.post(f"/api/processes/{row['id']}/stop")


def test_a_hub_that_starts_goes_on_with_what_the_one_before_it_left(hub):
    until(lambda: hub.text(hub.left["id"])["text"] == "before\n")
    assert hub.record(hub.left["id"])["status"] == "running"
    assert hub.post(f"/api/processes/{hub.left['id']}/stop").json()["why"] == "owner"


def test_a_remote_job_survives_a_disconnect_resumes_and_stops_in_budget(hub):
    began = time.monotonic()
    job = hub.begin(minutes=7)
    assert job["ok"] is True and job["status"] == "running", job
    assert time.monotonic() - began < 20 and job["target"] == "pi"
    ident = job["process_id"]
    pids = hub.pids(ident)
    assert len(pids) == 3 and all(map(alive, pids))
    hub.tick("one", "two ă")
    first = until(lambda: next((o for o in [hub.text(ident)] if "two" in o["text"]), None))

    # The line breaks and the hub dies; the program goes on.
    (hub.ctl / "down").touch()
    unseen = until(lambda: next((row for row in [hub.record(ident)] if hub.text(ident) and row["unreachable"]), None))
    assert unseen["status"] == "running" and unseen["said"].startswith("Not known since "), unseen["said"]
    assert "exit code" not in unseen["said"] and "the machine does not answer" in unseen["said"]
    hub.tick("three")
    assert hub.dies_and_starts_again(lambda: hub.tick("four")) == 1
    assert all(map(alive, pids))
    kept = hub.text(ident)
    assert kept["text"] == first["text"] and kept["next"] == first["next"]          # what came before is still here

    # It is back: only what is new comes, whole and once.
    (hub.ctl / "down").unlink()
    hub.tick("five")
    new = until(lambda: next((o for o in [hub.text(ident, after=first["next"])] if "five" in o["text"]), None))
    assert new["text"] == "three\nfour\nfive\n" and new["missed"] == 0
    assert hub.record(ident)["unreachable"] is None

    # The agent reads on from there too, and the owner ends it with all it started.
    hub.tick("six")
    answer = until(lambda: next((a for a in [hub.tool(session="h588", action="read", id=ident, after=new["next"])] if a["output"]["text"]), None))
    assert answer["output"]["text"] == "six\n" and answer["target"] == "pi"
    stopped = hub.post(f"/api/processes/{ident}/stop").json()
    assert (stopped["status"], stopped["why"], stopped["left"]) == ("stopped", "owner", 0), stopped
    assert not any(map(alive, pids))
    assert round(stopped["ends_at"] - stopped["started_at"]) == 7 * 60 and stopped["ended_at"] < stopped["ends_at"]
    until(lambda: not list(hub.far.glob(".nerva-jobs/*")))                 # nothing of it stays on the machine
    audit = Path(os.environ["JARVIS_HOME"], "environments", "target-audit.jsonl").read_text(encoding="utf-8")
    assert '"pi"' in audit.splitlines()[-1] and "terminal.exec" in audit.splitlines()[-1]


def test_the_card_names_the_machine_the_command_and_both_limits(hub):
    card = hub.ask_for("sleep 60", minutes=90, background_output_mb=3)
    preview = hub.get(f"/api/autonomy/tasks/{card}/preview")
    shown = {row["field"]: row["value"] for row in preview["effects"]}
    assert (shown["target"], shown["command"], shown["background_minutes"], shown["background_output_mb"]) == ("pi", "sleep 60", 90, 3)
    assert ("for up to 90 minutes on that machine, also while this hub is off or not connected. It is ended once it printed more "
            "than 3 MB.") in preview["summary"]
    before = hub.calls()
    assert hub.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": "reject"}).status_code == 200
    hub.client.portal.call(hub.orch.autonomy.tick)
    assert hub.calls() == before                                           # a refused card reaches no machine


def test_a_limit_ends_it_on_the_machine_also_while_the_hub_is_not_there(hub, monkeypatch):
    real = remote_jobs.Job.start

    async def short(self, *args, **kwargs):
        return await real(self, *args, **{**kwargs, "seconds": 2})

    monkeypatch.setattr(remote_jobs.Job, "start", short)
    job = hub.begin()
    pids = hub.pids(job["process_id"])

    def while_away():
        (hub.ctl / "down").touch()
        until(lambda: not any(map(alive, pids)))                           # nobody asked it to
        (hub.ctl / "down").unlink()

    hub.dies_and_starts_again(while_away)
    record = hub.ended(job["process_id"])
    # The chat that asked still hears of it, however long ago it ended on the machine.
    hub.orch.processes._set(record["id"], told=0, ended_at=record["ended_at"] - 600)       # and the hub's round may have been quicker
    assert record["id"] in [row["id"] for row in hub.orch.processes.untold(record["ended_at"] - 300)]
    assert (record["status"], record["why"]) == ("stopped", "time_limit") and "time limit was reached" in record["said"]


def test_one_that_prints_more_than_its_request_allows_is_ended_and_no_more_of_it_is_kept(hub):
    job = hub.begin("yes", background_output_mb=1)
    record = hub.ended(job["process_id"])
    assert (record["status"], record["why"], record["output_mb"]) == ("stopped", "output_limit", 1)
    assert "it printed more than its request allows" in record["said"]
    assert hub.text(record["id"])["end"] == remote_jobs.MB


def test_a_program_on_this_computer_is_held_to_the_output_of_its_request_too(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "1")
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_ROOTS", str(hub.work))
    job = hub.begin("yes", target="local-host", background_output_mb=1)
    record = hub.ended(job["process_id"])
    assert (record["status"], record["why"], record["elsewhere"]) == ("stopped", "output_limit", False)


def test_no_more_than_the_limit_is_brought_here_also_before_the_machine_ends_it(hub, monkeypatch):
    assert remote_jobs._WATCH.count("\n  sleep 1\n") == 1                  # a machine that looks late
    monkeypatch.setattr(remote_jobs, "_WATCH", remote_jobs._WATCH.replace("\n  sleep 1\n", "\n  sleep 5\n"))
    job = hub.begin(f"sh -c 'yes {'a' * 90} | head -c 4000000; exec sleep 60'", background_output_mb=1)
    record = hub.ended(job["process_id"])
    assert record["why"] == "output_limit" and hub.text(record["id"])["end"] <= remote_jobs.MB


def test_after_much_output_the_machine_is_not_asked_without_a_pause(hub):
    job = hub.begin(f"sh -c 'yes {'a' * 90} | head -c 2500000; echo; echo done; exec sleep 60'")
    until(lambda: hub.text(job["process_id"])["text"].endswith("done\n"))
    hub.orch.processes._live[job["process_id"]].near = 0.0                 # nobody reads any more
    time.sleep(0.5)
    before = hub.calls()
    time.sleep(2)
    assert hub.calls() - before <= 4


def test_a_program_that_is_to_end_while_its_watcher_is_only_starting_does_not_go_on(tmp_path):
    """The start was given up in the middle, and the question that ends it comes before the watcher wrote who it is."""
    name, begins = "b" * 32, 'mkdir "$d/began" 2>/dev/null || exit 0\n'
    assert remote_jobs._WATCH.count(begins) == 1
    slow = remote_jobs._WATCH.replace(begins, f"{begins}sleep 0.4\n")
    here, folder = {**os.environ, "HOME": str(tmp_path)}, tmp_path / ".nerva-jobs" / name
    start = subprocess.Popen(["sh", "-c", remote_jobs.START, "nerva-job", name, "60", str(remote_jobs.MB), str(tmp_path), slow, "sleep", "55"],
                             env=here, stdout=subprocess.PIPE)
    until(lambda: (folder / "began").exists())
    said = subprocess.run(["sh", "-c", remote_jobs.LOOK, "nerva-job", name, "0", "100", "run", "claim"], env=here, capture_output=True).stdout
    start.communicate(timeout=20)
    pid = int((folder / "job").read_text().split()[0])
    try:
        assert not alive(pid) and b" ended run " in said, said
    finally:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


def test_a_start_whose_answer_is_lost_is_found_again_and_never_made_twice(hub):
    (hub.ctl / "cut-after").touch()
    job = hub.begin()
    assert job["ok"] is False and job["reason"] == "start_unconfirmed" and "does not start it a second time" in job["detail"]
    (hub.ctl / "down").unlink()
    hub.dies_and_starts_again()
    pids = hub.pids(job["process_id"])
    assert len(list(hub.far.glob(".nerva-jobs/*"))) == 1 and all(map(alive, pids))
    hub.tick("exit=4")
    assert (hub.ended(job["process_id"])["exit_code"], hub.record(job["process_id"])["status"]) == (4, "exited")
    assert not any(map(alive, pids))                                       # what it started ends with it

    (hub.ctl / "cut-before").touch()                                       # this one never got there
    job = hub.begin()
    record = hub.ended(job["process_id"])
    assert (record["status"], record["why"]) == ("lost", "never_began") and record["said"].startswith("It did not begin")


def test_a_stop_that_does_not_reach_the_machine_says_so_and_is_carried_out_once_it_answers(hub, monkeypatch):
    job = hub.begin()
    pids = hub.pids(job["process_id"])
    (hub.ctl / "down").touch()
    with monkeypatch.context() as patch:
        patch.setattr(processes, "GRACE_SECONDS", -23.0)                   # how long the answer waits for the machine
        answer = hub.post(f"/api/processes/{job['process_id']}/stop").json()
        again = hub.post(f"/api/processes/{job['process_id']}/restart")
    assert answer["status"] == "running" and "ended as soon as pi answers (you stopped it)" in answer["said"], answer
    assert again.status_code == 409 and "cannot be started again before it ended" in again.json()["detail"]
    hub.dies_and_starts_again()                                            # the stop is not forgotten
    assert all(map(alive, pids))
    (hub.ctl / "down").unlink()
    record = hub.ended(job["process_id"])
    assert (record["status"], record["why"]) == ("stopped", "owner") and not any(map(alive, pids))


def test_a_stop_is_not_forgotten_when_the_hub_goes_while_the_machine_is_silent(hub, monkeypatch):
    job = hub.begin()
    pids = hub.pids(job["process_id"])
    (hub.ctl / "silent").touch()
    seen = hub.calls()
    hub.text(job["process_id"])
    until(lambda: hub.calls() > seen)                                      # this question gets no answer
    with monkeypatch.context() as patch:
        patch.setattr(processes, "GRACE_SECONDS", -24.8)
        hub.post(f"/api/processes/{job['process_id']}/stop")
    hub.dies_and_starts_again(lambda: (hub.ctl / "silent").unlink())
    assert hub.ended(job["process_id"])["why"] == "owner" and not any(map(alive, pids))


def test_a_disk_that_is_full_for_a_moment_loses_neither_the_program_nor_its_output(hub, monkeypatch):
    job = hub.begin()
    pids, real, full = hub.pids(job["process_id"]), processes._Log.write, [1, 2]

    def write(self, chunk, **more):
        if chunk and full:
            full.pop()
            raise OSError(28, "No space left on device")
        return real(self, chunk, **more)

    monkeypatch.setattr(processes._Log, "write", write)
    hub.tick("one", "two")
    until(lambda: hub.text(job["process_id"])["text"].endswith("two\n"))
    assert not full and hub.text(job["process_id"])["text"].count("one\n") == 1
    assert hub.post(f"/api/processes/{job['process_id']}/stop").json()["status"] == "stopped" and not any(map(alive, pids))


def test_the_emergency_stop_ends_it_and_a_closing_hub_does_not(hub):
    job = hub.begin()
    pids = hub.pids(job["process_id"])
    hub.client.portal.call(hub.orch.processes.shutdown)
    assert all(map(alive, pids)) and hub.record(job["process_id"])["status"] == "running"
    assert hub.dies_and_starts_again() == 1
    estop.engage("h588")
    until(lambda: not any(map(alive, pids)))
    assert until(lambda: hub.record(job["process_id"])["why"]) == "estop"


def test_a_program_whose_watcher_is_killed_is_ended_and_said_to_be_gone(hub):
    job = hub.begin()
    pids = hub.pids(job["process_id"])
    (watch,) = hub.far.glob(".nerva-jobs/*/watch")
    os.kill(int(watch.read_text().split()[0]), signal.SIGKILL)
    record = hub.ended(job["process_id"])
    assert (record["status"], record["why"], record["exit_code"]) == ("lost", "watch_gone", None) and not any(map(alive, pids))


def test_a_machine_without_proc_and_setsid_holds_it_too(hub, monkeypatch):
    """What macOS lacks, taken away here: the other branch of each script, with ``ps`` and ``perl``."""
    for name in ("START", "LOOK", "_WATCH"):
        monkeypatch.setattr(remote_jobs, name, getattr(remote_jobs, name).replace("/proc/", "/none/").replace(
            "command -v setsid", "command -v no-setsid"))
    job = hub.begin()
    pids = hub.pids(job["process_id"])
    hub.tick("seen")
    until(lambda: hub.text(job["process_id"])["text"].endswith("seen\n"))
    stopped = hub.post(f"/api/processes/{job['process_id']}/stop").json()
    assert (stopped["status"], stopped["left"]) == ("stopped", 0) and not any(map(alive, pids))


@pytest.mark.parametrize("taken_back", ["switch", "undeclared", "another machine"])
def test_a_machine_the_owner_takes_back_is_asked_nothing_more(hub, taken_back, monkeypatch):
    job = hub.begin()
    pids = hub.pids(job["process_id"])
    if taken_back == "switch":
        os.environ["JARVIS_TERMINAL_SSH_HOST"] = "0"
    elif taken_back == "undeclared":
        os.environ["JARVIS_TERMINAL_SSH_HOSTS"] = "{}"
    else:
        hub.machine(hostname="other.test")
    record = until(lambda: next((row for row in [hub.record(job["process_id"])] if hub.text(row["id"]) and row["unreachable"]), None))
    assert record["unreachable"]["code"] == {"switch": "switched_off", "undeclared": "ssh_target_not_declared"}.get(taken_back, "other_machine")
    before = hub.calls()
    hub.text(record["id"])
    assert hub.calls() == before
    if taken_back == "undeclared":                                         # and one day it is given up, without a guess
        monkeypatch.setattr(remote_jobs, "GIVE_UP_SECONDS", -7 * 86_400)
        record = hub.ended(record["id"])
        assert (record["status"], record["why"], record["exit_code"]) == ("lost", "not_heard", None) and "not known" in record["said"]
        os.kill(pids[0], signal.SIGKILL)
        until(lambda: not any(map(alive, pids)))


def test_what_it_prints_has_no_credential_also_when_that_comes_in_two_parts(hub):
    job = hub.begin(shlex.join([sys.executable, "-c",
                                "import sys, time\nfor part in sys.argv[1:]:\n    print(part, end='', flush=True); time.sleep(1)",
                                f"key {KEY[:20]}", f"{KEY[20:]}\n"]))
    hub.ended(job["process_id"])
    kept = hub.text(job["process_id"])["text"]
    assert kept.startswith("key ") and KEY[20:] not in kept and KEY[:20] not in kept


@pytest.mark.parametrize("more, why", [
    ({"command": "rm -rf /"}, "hardline_denied"),
    ({"target": "elsewhere"}, "target_missing"),
    ({"ready_port": 8000}, "ready_port is a port of this computer"),
    ({"timeout": 5}, "Leave timeout out"),
    ({"background_minutes": None, "background_output_mb": 5}, "background_output_mb goes with background_minutes"),
])
def test_what_cannot_be_kept_there_is_refused_before_a_card_and_before_the_machine(hub, more, why):
    before = hub.calls()
    args = {"target": "pi", "command": "sleep 5", "cwd": str(hub.work), "background_minutes": 5, **more}
    assert hub.ask("h588", ("terminal_run", {key: value for key, value in args.items() if value is not None})) == []
    assert why in json.dumps(hub.model.requests[-1]["messages"][-1]) and hub.calls() == before


@pytest.mark.parametrize("state, command, more, reason", [
    ("down", "sleep 5", {}, "ssh_error"), ("", "no-such-program-h588", {}, "executable_not_found"),
    ("", "sleep 5", {"cwd": "missing"}, "cwd_missing"), ("off", "sleep 5", {}, "target_missing"),
])
def test_a_start_the_machine_did_not_take_leaves_no_program_behind(hub, state, command, more, reason):
    listed = len(hub.get("/api/processes")["processes"])
    if more:
        more = {"cwd": str(hub.work / more["cwd"])}
    card = hub.ask_for(command, **more)
    if state == "down":
        (hub.ctl / "down").touch()
    elif state == "off":
        os.environ["JARVIS_TERMINAL_SSH_HOST"] = "0"
    hub.accept(card)
    answer = hub.orch.autonomy_queue.get(card).result
    assert reason in json.dumps(answer) and answer.get("result", answer).get("ok") is not True, answer
    assert len(hub.get("/api/processes")["processes"]) == listed


@pytest.mark.skipif(bool(h176_ssh.missing()), reason=h176_ssh.missing() or "-")
def test_over_a_real_ssh_connection_it_outlives_the_session_and_the_server(hub, tmp_path, monkeypatch):
    server = h176_ssh.Sshd(tmp_path / "ssh", SetEnv=f"HOME={hub.far}").start()
    known = tmp_path / "known"
    known.write_text(f"[127.0.0.1]:{server.port} {server.host_key}\n")
    monkeypatch.setenv("JARVIS_TERMINAL_SSH_KNOWN_HOSTS", str(known))
    monkeypatch.setattr(SshTransport.__init__, "__kwdefaults__", {**SshTransport.__init__.__kwdefaults__, "ssh_path": "ssh"})
    hub.machine(hostname="127.0.0.1", port=server.port, user=server.user, identity_file=str(server.key))
    try:
        job = hub.begin()
        assert job["ok"] is True, (job, server.log()[-2000:])
        ident, pids = job["process_id"], hub.pids(job["process_id"])
        server.stop()
        unseen = until(lambda: next((row for row in [hub.record(ident)] if hub.text(ident) and row["unreachable"]), None))
        assert unseen["unreachable"]["code"] == "ssh_error" and all(map(alive, pids))
        hub.tick("while nobody listened")
        # What answers there now is not the machine whose key is pinned: it is told nothing and believed nothing.
        known.write_text(f"[127.0.0.1]:{server.port} {h176_ssh.make_key(tmp_path / 'other')}\n")
        server.start()
        until(lambda: hub.text(ident) and (hub.record(ident)["unreachable"] or {}).get("code") == "host_key_refused")
        known.write_text(f"[127.0.0.1]:{server.port} {server.host_key}\n")
        until(lambda: hub.text(ident)["text"].endswith("while nobody listened\n"))
        assert hub.post(f"/api/processes/{ident}/stop").json()["status"] == "stopped" and not any(map(alive, pids))
    finally:
        server.stop()


def test_a_guest_and_a_user_token_neither_read_nor_stop_it(hub):
    job = hub.begin()
    pids = hub.pids(job["process_id"])
    base = f"/api/processes/{job['process_id']}"
    for headers in ({}, USER):
        assert hub.client.get(f"{base}/output", headers=headers).status_code in (401, 403)
        assert hub.client.post(f"{base}/stop", headers=headers).status_code in (401, 403)
    assert all(map(alive, pids))


def test_the_lifetime_the_owner_set_for_the_machine_shortens_it(hub, monkeypatch):
    reply = hub.client.put("/api/environments/targets/pi", headers=OWNER, json={"limits": {"lifetime_minutes": 2}})
    assert reply.status_code == 200, reply.text
    try:
        job = hub.begin(minutes=60)
        record = hub.record(job["process_id"])
        assert round(record["ends_at"] - record["started_at"]) == 120 and record["minutes"] == 2
        code, out, _err = hub.nerva("processes", "list")
        assert code == 0 and f"pi:{hub.work}" in out and "Running on pi for" in out
        waits, post = [], HubClient.post
        monkeypatch.setattr(HubClient, "post", lambda self, *args, **more: waits.append(more.get("timeout")) or post(self, *args, **more))
        assert hub.nerva("processes", "stop", job["process_id"])[0] == 0
        assert waits[0] > processes.GRACE_SECONDS + 25                      # the hub's answer about a silent machine is waited for
        assert hub.record(job["process_id"])["status"] == "stopped"
    finally:
        hub.client.put("/api/environments/targets/pi", headers=OWNER, json={"limits": {}})


def test_what_a_dying_hub_wrote_but_did_not_note_is_not_there_twice(tmp_path):
    log = processes._Log(tmp_path, "proc_00000001")
    log.write(b"one\n")
    noted = {"log": [log.dropped, log._size(log.before), log._size(log.now)]}
    log.write(b"two\n")                                                   # and here it died
    after = processes._Log(tmp_path, "proc_00000001")
    remote_jobs.keep_from(after, noted)
    after.write(b"two\n")
    assert after.read(0, 100)["text"] == "one\ntwo\n"


def test_records_from_before_keep_the_output_limit_as_a_number(tmp_path):
    """"Start again" puts it into a request, which takes no text there."""
    before = [name for name in processes._COLUMNS if name not in ("output_mb", "remote")]
    with contextlib.closing(sqlite3.connect(tmp_path / "processes.db")) as conn:
        conn.execute(f"CREATE TABLE processes ({before[0]} TEXT PRIMARY KEY, {', '.join(before[1:])})")
    held = Processes(tmp_path)
    held._record(held._new("proc_00000001", time.time(), minutes=5, target="pi", command="x", cwd="/", output_mb=64))
    assert held.get("proc_00000001")["output_mb"] == 64


def test_the_scripts_are_plain_shell():
    for script in (remote_jobs.START, remote_jobs.LOOK, remote_jobs.CLEAR, remote_jobs._WATCH):
        assert subprocess.run(["/bin/sh", "-n", "-c", script], capture_output=True).stderr == b""
        assert script.isascii()
    assert Path("/bin/sh").exists()
