"""H280: each execution target holds a command to its time, storage and resources, and a session that was ended goes on.

One booted hub serves the file, with the real approval path and real programs on this computer; the container is
the stand-in ``docker`` of ``fake_docker``, which keeps what it was started with.
``tests/test_h280_live_container.py`` asks a real Docker daemon to hold the same limits.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, estop, settings_db
from agents.core.environments import (
    docker_session,
    local_transport,
    processes,
    target_config,
    target_limits,
)
from agents.core.memory import session_index
from tests.fake_docker import FakeDocker, words_after
from tests.platform_marks import fake_docker_posix
from tests.test_h066_chat_edit_permission import Model
from tests.test_h219_saved_target import HERE, OWNER, SANDBOX, USER
from tests.test_h219_saved_target import Hub as TargetHub
from tests.test_h302_process_tree import alive, until

pytestmark = fake_docker_posix

# What a program that runs away does. It says who it started, so a test can look for them afterwards.
PROGRAM = '''import os, subprocess, sys, time
what = sys.argv[1]
def child(**more):
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], **more).pid
def note(*pids):
    with open("pids", "a") as out:
        out.write("".join(f"{pid}\\n" for pid in pids))
note(os.getpid(), child(), child(start_new_session=True))
if what == "memory":
    held = []
    while True:
        held.append(b"x" * 4_000_000)
        time.sleep(0.02)
if what == "processes":
    while True:
        note(child())
        time.sleep(0.02)
if what == "files":
    for number in range(10_000):
        with open(f"piece{number}", "wb") as out:
            out.write(b"x" * 500_000)
        time.sleep(0.02)
if what == "processors":
    print(len(os.sched_getaffinity(0)))
if what == "sleep":
    time.sleep(60)
'''


class Hub(TargetHub):
    def limit(self, name: str, **limits):
        return self.client.put(f"/api/environments/targets/{name}", headers=OWNER, json={"limits": limits})

    def asked(self, command: str, **args) -> int:
        """The card of *command*, asked for at the tools' own door. A chat turn does the same (H219), and costs more."""
        self.orch.loop_detector.reset()
        answer = self.client.portal.call(lambda: self.orch.tool_rpc.handle(
            {"tool": "terminal_run", "args": {"command": command, **args}}, actor="jarvis"))
        assert answer["reason"] == "approval_required", answer
        return answer["task_id"]

    def command(self, command: str, **args) -> dict:
        """Ask for *command*, say yes, and answer with what is read of it."""
        card = self.asked(command, **args)
        self.card = self.task(card).payload["args"]
        return self.ran(card)

    def program(self, what: str, **args) -> dict:
        (self.root / "pids").unlink(missing_ok=True)
        return self.command(f"{sys.executable} program.py {what}", **args)

    def started(self) -> list[int]:
        said = self.root / "pids"
        return [int(line) for line in said.read_text(encoding="utf-8").split()] if said.exists() else []

    @property
    def containers(self) -> docker_session.DockerSessions:
        return docker_session.of(self.orch.processes)

    def end_session(self, **body):
        return self.client.post(f"/api/environments/targets/{SANDBOX}/session/end", headers=OWNER, json=body)


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    from agents import web

    before, home = dict(os.environ), tmp_path_factory.mktemp("h280")
    root = (home / "files").resolve()
    root.mkdir()
    (root / "program.py").write_text(PROGRAM, encoding="utf-8")
    docker, model = FakeDocker(home), Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "PATH": docker.path, "JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"],
            "JARVIS_USER_TOKEN": USER["X-User-Token"], "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0",
            "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "", "JARVIS_ACTION_KERNEL": "1", "JARVIS_TERMINAL_TARGETS": "1",
            "JARVIS_TERMINAL_LOCAL_HOST": "1", "JARVIS_TERMINAL_LOCAL_ROOTS": str(root), "JARVIS_KEY_DIR": str(home / "keys"),
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        patch.setattr(docker_session, "_BETWEEN_SECONDS", 0.1)
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        with TestClient(web.app) as client:
            hub = Hub(client, web.orch, root, model)
            hub.docker = docker
            yield hub
    docker.end_all()
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture(autouse=True)
def as_shipped(hub):
    yield
    estop.disengage()
    settings_db.put_category("terminal", {"default_target": "", "targets": {}})
    hub.client.portal.call(hub.orch.processes.shutdown)
    for path in hub.root.glob("piece*"):
        path.unlink()


@pytest.fixture
def session(hub):
    """Commands go into a container that stays, for ten minutes, with 5 MB of files."""
    assert hub.choose(SANDBOX).status_code == 200
    assert hub.limit(SANDBOX, session=True, lifetime_minutes=10, storage_mb=5, memory_mb=64, processes=20).status_code == 200
    yield hub
    hub.client.portal.call(lambda: hub.containers.end(SANDBOX, files=True))


# ── this computer ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("what, limits, reason, words", [
    ("memory", {"memory_mb": 80}, "memory_limit", "more memory than the 80 MB"),
    ("processes", {"processes": 8}, "processes_limit", "more than the 8 processes"),
    ("files", {"storage_mb": 5}, "storage_limit", "more than the 5 MB"),
    ("sleep", {"timeout_s": 1, "processes": 50}, "timeout", ""),
])
def test_a_command_that_passes_a_limit_is_ended_with_all_it_started_and_says_which(hub, what, limits, reason, words):
    assert hub.limit(HERE, **limits).status_code == 200
    began = time.monotonic()
    result = hub.program(what)
    assert (result["ok"], result["reason"], result["target"]) == (False, reason, HERE), result
    assert words in result.get("detail", "") and time.monotonic() - began < 20
    started = hub.started()
    assert len(started) >= 3 and not [pid for pid in started if alive(pid)]


def test_one_file_cannot_grow_past_the_storage_between_two_looks(hub):
    hub.limit(HERE, storage_mb=5)
    (hub.root / "piece-old").write_bytes(b"x" * 8_000_000)             # one that was there may be added to
    result = hub.command("dd if=/dev/zero of=piece-new bs=1M count=200")
    assert result["reason"] == "storage_limit" and (hub.root / "piece-new").stat().st_size <= 13 * 1024 * 1024 + 8_000_000
    assert hub.command("dd if=/dev/zero of=piece-old bs=1k count=10 conv=notrunc oflag=append")["ok"] is True


@pytest.mark.parametrize("more", [{}, {"background_minutes": 5}])
def test_a_command_that_is_over_before_it_is_looked_at_still_says_that_it_wrote_too_much(hub, monkeypatch, more):
    monkeypatch.setattr(local_transport, "LOOK_SECONDS", 30)
    monkeypatch.setattr(processes, "LOOK_SECONDS", 30)
    hub.limit(HERE, storage_mb=5)
    (hub.root / "burst.py").write_text("for n in range(8):\n    open(f'piece{n}', 'wb').write(b'x' * 4_000_000)\n", encoding="utf-8")
    result = hub.command(f"{sys.executable} burst.py", **more)
    if more:
        ended = until(lambda: (now := hub.orch.processes.get(result["process_id"]))["status"] != "running" and now)
        assert ended["why"] == "storage_limit"
    else:
        assert (result["ok"], result["reason"], result["exit_code"]) == (False, "storage_limit", 0)
        assert "more than the 5 MB" in result["detail"] and "still there" in result["detail"]


def test_a_program_that_left_its_parent_and_its_session_is_measured_too(hub):
    hub.limit(HERE, memory_mb=80, timeout_s=20)
    hog = "import os, time; open('pids', 'a').write(f'{os.getpid()}\\n'); held = []\nwhile True: held.append(b'x' * 4_000_000); time.sleep(0.02)"
    (hub.root / "daemon.py").write_text(
        "import subprocess, sys, time\nstart = 'import subprocess, sys; subprocess.Popen([sys.executable, \"-c\", sys.argv[1]], start_new_session=True)'\n"
        f"subprocess.run([sys.executable, '-c', start, {hog!r}])\ntime.sleep(15)\n", encoding="utf-8")
    (hub.root / "pids").unlink(missing_ok=True)
    assert hub.command(f"{sys.executable} daemon.py")["reason"] == "memory_limit"
    assert hub.started() and not [pid for pid in hub.started() if alive(pid)]


def test_a_longest_time_gives_no_command_more_time_than_it_had(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_TERMINAL_TIMEOUT_S", "1")
    hub.limit(HERE, timeout_s=300)
    result = hub.program("sleep")
    assert (result["reason"], result["timeout"]) == ("timeout", 1)


def test_a_command_within_its_limits_ends_as_before_and_leaves_nothing_running(hub):
    hub.limit(HERE, cpus=1, memory_mb=500, processes=50, storage_mb=50)
    result = hub.program("processors")
    assert result["ok"] is True and result["stdout"].strip() == "1"
    assert not [pid for pid in hub.started() if alive(pid)]
    assert hub.command("no-such-program-here")["reason"] == "executable_not_found"


def test_a_time_that_is_asked_for_is_cut_to_the_limit_before_the_card_is_shown(hub):
    hub.limit(HERE, timeout_s=20, lifetime_minutes=2)
    assert hub.command("hostname", timeout=300)["ok"] is True and hub.card["timeout"] == 20
    started = hub.command(f"{sys.executable} program.py sleep", background_minutes=60)
    record = hub.orch.processes.get(started["process_id"])
    assert hub.card["background_minutes"] == 2 and round(record["ends_at"] - record["started_at"]) == 120


def test_a_program_in_the_background_is_held_to_the_limits_and_to_its_lifetime(hub, monkeypatch):
    hub.limit(HERE, memory_mb=80, lifetime_minutes=1)
    hog = hub.program("memory", background_minutes=30)
    ended = until(lambda: (now := hub.orch.processes.get(hog["process_id"]))["status"] != "running" and now)
    assert ended["why"] == "memory_limit" and "it used more memory than its target allows" in ended["said"]
    assert not [pid for pid in hub.started() if alive(pid)]
    started = hub.program("sleep", background_minutes=30)
    until(lambda: len(hub.started()) == 3)
    monkeypatch.setattr(hub.orch.processes, "_clock", lambda: time.time() + 61)
    ended = until(lambda: (now := hub.orch.processes.get(started["process_id"]))["status"] != "running" and now)
    assert ended["why"] == "time_limit" and not [pid for pid in hub.started() if alive(pid)]


def test_what_cannot_be_measured_any_more_is_ended(hub, monkeypatch):
    hub.limit(HERE, processes=50)

    def broken():
        raise OSError("no more files")

    real = target_limits._table
    calls = []
    monkeypatch.setattr(target_limits, "_table", lambda: broken() if calls.append(1) is None and len(calls) == 1 else real())
    result = hub.program("sleep")
    assert result["reason"] == "limit_unwatched" and not [pid for pid in hub.started() if alive(pid)]


def test_the_owners_terminal_is_held_to_them_too(hub):
    hub.limit(HERE, memory_mb=80, lifetime_minutes=3)
    at = "/api/terminal/sessions"
    session = hub.client.post(at, headers=OWNER, json={"cwd": str(hub.root)}).json()
    (hub.root / "pids").unlink(missing_ok=True)
    line = hub.client.post(f"{at}/{session['id']}/lines", headers=OWNER, json={"line": f"{sys.executable} program.py memory"}).json()["line"]
    hub.accept(line["task_id"])
    record = hub.orch.processes.of_task(line["task_id"])
    ended = until(lambda: (now := hub.orch.processes.get(record["id"]))["status"] != "running" and now)
    assert (ended["minutes"], ended["why"]) == (3, "memory_limit") and not [pid for pid in hub.started() if alive(pid)]
    hub.client.delete(f"{at}/{session['id']}", headers=OWNER)


def test_a_folder_that_cannot_be_measured_is_no_way_around_the_storage(hub, monkeypatch):
    hub.limit(HERE, storage_mb=5)
    monkeypatch.setattr(target_limits, "folder_size", lambda _folder: None)
    assert hub.program("files")["reason"] == "storage_limit"                     # the system says what it wrote
    monkeypatch.setattr(target_limits.Watch, "blind", True)
    result = hub.program("files")
    assert result["reason"] == "storage_unmeasured" and not hub.started()


# ── what the owner may set ───────────────────────────────────────────────────

@pytest.mark.parametrize("name, limits, status, words", [
    (HERE, {"memory_mb": 1}, 422, "memory_mb is a whole number from 16"),
    (HERE, {"timeout_s": 601}, 422, "timeout_s is a whole number from 1 to 600"),
    (HERE, {"cpus": 64}, 422, "processors"),
    (HERE, {"session": True}, 409, "Only a container keeps a session."),
    (SANDBOX, {"storage_mb": 5}, 409, "needs a container that stays between commands"),
    ("pi-house", {"memory_mb": 64}, 409, "Another machine cannot be held to memory_mb. A container can."),
    (HERE, {"network": 1}, 422, None), (HERE, {"memory_mb": "64"}, 422, None),
])
def test_a_limit_a_target_cannot_hold_is_refused_when_it_is_set(hub, monkeypatch, name, limits, status, words):
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    answer = hub.limit(name, **limits)
    assert answer.status_code == status and (words is None or words in answer.json()["detail"])
    assert hub.row(name)["limits"] == {}


def test_a_saved_limit_that_this_computer_cannot_hold_stops_the_command_instead_of_being_passed_over(hub, monkeypatch):
    hub.limit(HERE, memory_mb=64)
    monkeypatch.setattr(target_limits, "supported", lambda backend, session=False: ("timeout_s", "lifetime_minutes"))
    result = hub.command("hostname")
    assert result["reason"] == "limit_unsupported" and "memory_mb" in result["detail"]
    assert hub.row(HERE)["cannot"].startswith("This computer cannot be held to memory_mb")


def test_a_limit_set_while_a_card_waits_holds_for_that_card(hub):
    card = hub.asked(f"{sys.executable} program.py sleep", timeout=30)
    hub.limit(HERE, timeout_s=1)
    assert hub.ran(card)["reason"] == "timeout"
    assert not [pid for pid in hub.started() if alive(pid)]


def test_a_change_of_the_limits_is_in_the_audit_log(hub):
    hub.limit(HERE, memory_mb=64, timeout_s=9)
    assert any(f"execution target {HERE}: limits timeout_s=9, memory_mb=64" in event.content_preview
               for event in hub.orch.audit.query(limit=10))
    assert hub.limit(HERE).status_code == 200 and hub.row(HERE)["limits"] == {}


# ── a container for one command ──────────────────────────────────────────────

def test_a_container_is_started_with_the_limits_of_its_target(hub):
    hub.choose(SANDBOX)
    assert hub.command("echo as shipped")["ok"] is True
    words = hub.docker.calls("run")[-1]
    assert [words_after(words, option) for option in ("--memory", "--cpus", "--pids-limit")] == [["256m"], ["1"], ["50"]]
    hub.limit(SANDBOX, memory_mb=128, cpus=1, processes=9, timeout_s=1)
    assert hub.command("echo limited")["ok"] is True
    words = hub.docker.calls("run")[-1]
    assert [words_after(words, option) for option in ("--memory", "--memory-swap", "--cpus", "--pids-limit")] == [
        ["128m"], ["128m"], ["1"], ["9"]]
    result = hub.command("exec sleep 30")
    assert (result["reason"], result["timeout"]) == ("timeout", 1)


# ── a container that stays ───────────────────────────────────────────────────

def test_a_session_that_was_ended_goes_on_with_its_files(session):
    hub = session
    first = hub.command("echo kept > note; echo $HOME")
    assert first["ok"] is True and first["session"]["container"] == 1 and first["session"]["recovered"] is False
    (name,) = hub.docker.containers()
    words = next(words for words in hub.docker.calls("run") if name in words)
    assert [words_after(words, option) for option in ("--network", "--memory", "--memory-swap", "--pids-limit", "--cap-drop", "--ulimit")] == [
        ["none"], ["64m"], ["64m"], ["20"], ["ALL"], [f"fsize={5 * 1024 * 1024}"]]
    assert "--read-only" in words and words_after(words, "--user") == [f"{os.getuid()}:{os.getgid()}"]
    assert words[-2] == "sleep" and 590 <= int(words[-1]) <= 600                     # its lifetime, without the hub
    assert hub.command("cat note")["stdout"] == "kept\n" and hub.docker.containers() == [name]

    hub.docker.kill(name)
    after = hub.command("cat note")
    assert after["ok"] is True and after["stdout"] == "kept\n"
    assert (after["session"]["container"], after["session"]["recovered"]) == (2, True)
    assert after["session"]["ends_at"] == first["session"]["ends_at"]                # the lifetime does not begin again
    assert "programs that ran in the old one and what they held in memory are gone" in after["detail"]
    assert "detail" not in hub.command("true")
    shown = hub.row(SANDBOX)["session"]
    assert (shown["state"], shown["containers"]) == ("running", 2) and shown["bytes"] > 0


def test_a_container_that_ends_under_a_command_is_said_and_the_command_is_not_run_again(session):
    hub = session
    hub.command("true")
    with ThreadPoolExecutor(1) as pool:
        card = hub.asked("echo once >> runs; touch started; sleep 20")
        running = pool.submit(hub.ran, card)
        until(lambda: (hub.containers.files(SANDBOX) / "started").exists())
        hub.docker.kill(hub.docker.containers()[-1])
        hub.docker.kill_commands(hub.docker.containers()[-1])
        result = running.result(timeout=20)
    assert result["reason"] == "session_terminated" and "not run again by itself" in result["detail"]
    assert hub.command("cat runs")["stdout"] == "once\n"


def test_a_session_ends_with_its_lifetime_and_the_next_command_begins_a_new_one(session, monkeypatch):
    hub = session
    first = hub.command("echo kept > note")
    (name,) = hub.docker.containers()
    monkeypatch.setattr(hub.containers, "_clock", lambda: time.time() + 601)
    until(lambda: hub.docker.containers() == [])                     # nobody asked for anything
    after = hub.command("cat note")
    assert (after["session"]["container"], after["session"]["recovered"]) == (1, False)
    assert after["session"]["ends_at"] >= first["session"]["ends_at"] + 600
    assert "reached its lifetime" in after["detail"] and after["stdout"] == "kept\n"
    assert name not in hub.docker.containers()


def test_a_command_past_its_time_ends_the_container_and_the_session_goes_on(session):
    hub = session
    hub.limit(SANDBOX, session=True, lifetime_minutes=10, timeout_s=1)
    result = hub.command("echo kept > note; sleep 30")
    assert result["reason"] == "timeout" and hub.docker.containers() == []
    assert hub.command("cat note")["stdout"] == "kept\n"


def test_files_past_the_storage_end_the_container_and_can_be_removed_afterwards(session):
    hub = session
    result = hub.command("for n in 1 2 3 4 5 6 7 8; do head -c 1000000 /dev/zero > part$n; done; sleep 20")
    assert result["reason"] == "storage_limit" and "5 MB" in result["detail"] and hub.docker.containers() == []
    assert len(hub.command("ls; rm part*")["stdout"].split()) == 8
    assert hub.command("echo again > note")["ok"] is True
    # What a command left running is held to it as well.
    assert hub.command("(sleep 0.3; for n in 1 2 3 4 5 6 7 8; do head -c 1000000 /dev/zero > part$n; done; sleep 20) "
                       ">/dev/null 2>&1 &")["ok"] is True
    until(lambda: hub.docker.containers() == [])


def test_files_that_cannot_be_measured_end_the_container_and_say_so(session, monkeypatch):
    hub = session
    with monkeypatch.context() as closed:
        closed.setattr(docker_session, "folder_size", lambda _folder: None)        # as with a folder of mode 000
        result = hub.command("echo kept > note")
        assert result["reason"] == "storage_unmeasured" and "cannot be measured" in result["detail"] and hub.docker.containers() == []
    assert hub.command("cat note")["stdout"] == "kept\n"


@pytest.mark.parametrize("how", ["emergency stop", "switched off", "no session any more"])
def test_an_idle_container_ends_when_the_owner_says_stop_or_changes_the_target(session, how):
    hub = session
    hub.command("true")
    assert len(hub.docker.containers()) == 1
    if how == "emergency stop":
        estop.engage("test")
    elif how == "switched off":
        hub.switch(SANDBOX, False)
    else:
        hub.limit(SANDBOX)
    until(lambda: hub.docker.containers() == [])


def test_new_limits_replace_the_container_and_keep_the_files(session):
    hub = session
    hub.command("echo kept > note")
    (before,) = hub.docker.containers()
    hub.limit(SANDBOX, session=True, lifetime_minutes=10, memory_mb=32)
    after = hub.command("cat note")
    assert after["stdout"] == "kept\n" and "The owner changed the target" in after["detail"]
    (now,) = hub.docker.containers()
    assert now != before and "32m" in next(words for words in hub.docker.calls("run") if now in words)


def test_a_hub_that_comes_back_ends_what_was_left_and_the_session_goes_on(session):
    hub = session
    hub.command("echo kept > note")
    assert len(hub.docker.containers()) == 1
    hub.containers._known[SANDBOX].guard.cancel()
    hub.orch.processes.containers = None                              # the hub was killed: it ended nothing
    hub.client.portal.call(lambda: asyncio.to_thread(hub.orch.processes.recover))
    assert hub.docker.containers() == []
    after = hub.command("cat note")
    assert after["stdout"] == "kept\n" and after["session"]["recovered"] is True


def test_two_commands_at_once_go_one_after_the_other(session):
    hub = session
    run = hub.containers.run
    limits = next(row.limits for row in target_config.effective_targets() if row.name == SANDBOX)

    async def both():
        return await asyncio.gather(*(run(hub.orch.sandbox, target=SANDBOX, limits=limits, seconds=20,
                                          command=f"echo {n} >> order; sleep 0.3; echo {n} >> order") for n in (1, 2)))

    assert all(row["ok"] for row in hub.client.portal.call(both))
    assert hub.command("cat order")["stdout"].split() in (["1", "1", "2", "2"], ["2", "2", "1", "1"])
    assert len(hub.docker.containers()) == 1


def test_the_owner_ends_a_session_and_removes_its_files(session):
    hub = session
    assert hub.end_session().status_code == 404
    hub.command("echo kept > note")
    assert hub.client.post(f"/api/environments/targets/{SANDBOX}/session/end", headers=USER, json={}).status_code in (401, 403)
    assert hub.end_session().status_code == 200 and hub.docker.containers() == []
    assert hub.row(SANDBOX)["session"]["state"] == "ended" and hub.command("cat note")["stdout"] == "kept\n"
    assert hub.end_session(files=True).status_code == 200 and hub.row(SANDBOX)["session"] is None
    assert hub.command("cat note")["ok"] is False


def test_forget_me_ends_the_container_and_removes_its_files(session):
    from agents.core import data_purge

    hub = session
    hub.command("echo private > note")
    _, failed = hub.client.portal.call(data_purge.clear_live_memory, hub.orch)
    assert not failed and hub.docker.containers() == [] and not hub.containers.files(SANDBOX).exists()


def test_a_container_that_cannot_be_started_says_so_and_nothing_runs_on_this_computer(session, monkeypatch):
    hub = session

    async def no_docker(*_words, **_more):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(docker_session.DockerSessions, "_docker", staticmethod(no_docker))
    result = hub.command("echo here > escaped")
    assert result["reason"] == "session_unavailable" and "Nothing ran." in result["detail"]
    assert not (hub.root / "escaped").exists()
