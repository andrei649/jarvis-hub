"""H302: the programs themselves, without a hub: one runs in a group of its own, its output is kept masked, and
when it ends, for whatever reason, nothing it started goes on.

``.github/workflows/h302-processes-native.yml`` runs this on Windows, macOS and Linux: a process group, a job
object and a start time are each system's own.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from agents.core import exec_cache
from agents.core.autonomy.run_barriers import _proc_state, default_pid_probe
from agents.core.environments import processes
from agents.core.environments.local_transport import LocalHostTransport
from agents.core.environments.processes import Processes, ProcessRefused
from agents.core.security.store_scrub import scrub_stored_text

KEY = "sk-ant-" + "Zq9Walker7" * 4

#: Says the pid of the child it starts, then a line for each word; sleeps, waits for a file, prints without an end
#: and ends when told to, and else goes on. With ``own-group`` the child leads a group of its own, as one started by
#: ``timeout`` or by a shell with job control does.
PROGRAM = '''\
import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"],
                         process_group=0 if "own-group" in sys.argv else None)
print("child", child.pid, flush=True)
for word in sys.argv[1:]:
    if word.startswith("exit="):
        sys.exit(int(word[5:]))
    if word.startswith("sleep="):
        time.sleep(float(word[6:]))
    elif word.startswith("until="):
        while not os.path.exists(word[6:]):
            time.sleep(0.02)
    elif word == "ticks":
        while True:
            print("tick", flush=True)
            time.sleep(0.05)
    else:
        print(word, flush=True)
time.sleep(600)
'''


def alive(pid: int) -> bool:
    return bool(exec_cache._start_token(pid)) and exec_cache._pid_alive(pid) and _proc_state(pid) not in {"Z", "X"}


def until(check, seconds: float = 20.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := check():
            return found
        time.sleep(0.05)
    raise AssertionError("it did not happen in time")


async def start(held: Processes, folder, *words, program=PROGRAM, minutes=5) -> tuple[dict, int]:
    """The record of a real program started as the terminal starts one, and the pid of its child."""
    (folder / "program.py").write_text(program, encoding="utf-8")

    async def keep(proc, **more):
        return await held.adopt(proc, command="program.py", target="local-host", minutes=minutes, **more)

    record = await LocalHostTransport([str(folder)]).run([sys.executable, "program.py", *words], background=keep)
    while not (text := (await held.read(record["id"]))["output"]["text"]).startswith(("child", "up")):
        await asyncio.sleep(0.05)
    return record, int(text.split()[1]) if text.startswith("child") else 0


async def test_what_it_started_ends_with_it_when_it_ends_by_itself(tmp_path):
    held = Processes(tmp_path / "held")
    record, child = await start(held, tmp_path, "own-group", "sleep=3", "exit=3")
    assert alive(record["pid"]) and alive(child) and held.holds(record["pid"])
    ended = await held.wait(record["id"], 30)
    assert (ended["status"], ended["exit_code"]) == ("exited", 3) and ended["said"].endswith("with exit code 3.")
    await asyncio.to_thread(until, lambda: not alive(child))
    assert not alive(record["pid"]) and not held.holds(record["pid"])


async def test_a_stop_ends_all_of_it_and_a_closing_hub_too(tmp_path):
    held = Processes(tmp_path / "held")
    for end, why in ((lambda ident: held.stop(ident, by="agent"), "the agent stopped it."), (lambda _ident: held.shutdown(), "the hub stopped.")):
        record, child = await start(held, tmp_path, "own-group")
        await end(record["id"])
        ended = held.get(record["id"])
        assert (ended["status"], ended["said"].rpartition(": ")[2]) == ("stopped", why)
        await asyncio.to_thread(until, lambda child=child: not alive(child))
        assert not alive(record["pid"])


#: Starts a child in a group of its own and, through a program that ends at once, one that has no parent left to
#: find it by; writes their pids and sleeps.
FOREGROUND = '''\
import subprocess, sys, time
sleeper = [sys.executable, "-c", "import time; time.sleep(600)"]
pids = [subprocess.Popen(sleeper, process_group=0 if sys.platform != "win32" else None).pid]
if sys.platform != "win32":
    code = f"import subprocess; print(subprocess.Popen({sleeper!r}, start_new_session=True, stdout=2).pid)"
    pids.append(int(subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE).stdout))
open("pids.new", "w").write(" ".join(map(str, pids)))
__import__("os").replace("pids.new", "pids")
time.sleep(600)
'''


@pytest.mark.parametrize("group", [False, True], ids=["terminal", "hook"])
@pytest.mark.parametrize("cut", ["time", "stop"])
async def test_a_command_in_the_foreground_that_is_cut_off_ends_all_it_started(tmp_path, cut, group):
    """Its time ran out, or the turn was stopped. A program beside it, which another command started, goes on."""
    beside = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    transport, written = LocalHostTransport([tmp_path]), tmp_path / "pids"
    running = asyncio.create_task(transport.run([sys.executable, "-c", FOREGROUND], cwd=str(tmp_path),
                                                timeout=6 if cut == "time" else 60, process_group=group))
    pids: list[int] = []
    try:
        await asyncio.to_thread(until, written.exists)
        pids = [int(pid) for pid in written.read_text(encoding="utf-8").split()]
        assert all(map(alive, pids))
        if cut == "stop":
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        else:
            assert (await running)["reason"] == "timeout"
        await asyncio.to_thread(until, lambda: not any(map(alive, pids)), 5)
        assert beside.poll() is None
    finally:
        beside.kill()
        beside.wait()
        for pid in filter(alive, pids):
            os.kill(pid, signal.SIGTERM)


async def test_a_stop_does_not_wait_for_the_other_work_of_the_hub(tmp_path):
    """Every thread that the hub shares among its work is taken, and the turn is stopped twice (once on
    Windows, where another program ends the tree)."""
    loop, free, written = asyncio.get_running_loop(), threading.Event(), tmp_path / "pids"
    loop.set_default_executor(ThreadPoolExecutor(1))
    running = asyncio.create_task(LocalHostTransport([tmp_path]).run([sys.executable, "-c", FOREGROUND],
                                                                     cwd=str(tmp_path), timeout=60))
    pids: list[int] = []
    try:
        while not written.exists():
            await asyncio.sleep(0.05)
        pids = [int(pid) for pid in written.read_text(encoding="utf-8").split()]
        loop.run_in_executor(None, free.wait, 60)
        for _ in range(1 if sys.platform == "win32" else 2):
            running.cancel()
            await asyncio.sleep(0.02)
        for _ in range(100):
            if not any(map(alive, pids)):
                break
            await asyncio.sleep(0.05)
        assert not any(map(alive, pids))
        with pytest.raises(asyncio.CancelledError):
            await running
    finally:
        free.set()
        for pid in filter(alive, pids):
            os.kill(pid, signal.SIGTERM)


async def test_a_stop_asked_for_while_the_hub_looks_whether_it_may_go_on_counts(tmp_path):
    """Once a second the hub reads the stop switch and the run it belongs to; a stop comes at any time."""
    held, looking, loop = Processes(tmp_path / "held"), asyncio.Event(), asyncio.get_running_loop()

    def wanted(_record) -> bool:
        loop.call_soon_threadsafe(looking.set)
        time.sleep(0.3)
        return True

    held.wanted = wanted
    record, child = await start(held, tmp_path)
    try:
        looking.clear()
        await looking.wait()
        async with asyncio.timeout(12):
            ended = await held.stop(record["id"])
        assert (ended["status"], ended["said"].rpartition(": ")[2]) == ("stopped", "you stopped it.")
        await asyncio.to_thread(until, lambda: not alive(record["pid"]) and not alive(child))
    finally:
        held.wanted = None
        await held.shutdown()


def test_a_program_that_starts_a_new_group_for_each_that_ends_does_not_hold_the_hub(monkeypatch):
    """A shell that starts ``timeout`` again whenever it ends has a new group at every look."""
    groups = iter(range(1000, 1100))
    monkeypatch.setattr(processes, "_session", lambda _leader: {(group := next(groups)): group})
    monkeypatch.setattr(os, "killpg", lambda _group, _number: None, raising=False)       # Windows has none
    assert processes._signal(999, signal.SIGTERM)
    assert next(groups) < 1050


async def test_a_program_that_does_not_end_when_asked_is_killed(tmp_path, monkeypatch):
    monkeypatch.setattr(processes, "GRACE_SECONDS", 0.5)
    held = Processes(tmp_path / "held")
    deaf = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint('up', flush=True)\ntime.sleep(600)\n"
    record, _ = await start(held, tmp_path, program=deaf)
    ended = await held.stop(record["id"])
    assert ended["status"] == "stopped" and not alive(record["pid"])


async def test_a_program_that_cannot_be_recorded_does_not_run_on(tmp_path, monkeypatch):
    held, pids = Processes(tmp_path / "held"), []

    def no_disk():
        raise OSError(28, "No space left on device")

    async def keep(proc, **more):
        pids.append(proc.pid)
        monkeypatch.setattr(held, "_connect", no_disk)
        return await held.adopt(proc, command="x", target="local-host", minutes=5, **more)

    (tmp_path / "program.py").write_text(PROGRAM, encoding="utf-8")
    with pytest.raises(ProcessRefused, match="could not record the program, so it ended it"):
        await LocalHostTransport([str(tmp_path)]).run([sys.executable, "program.py"], background=keep)
    await asyncio.to_thread(until, lambda: not alive(pids[0]))


@contextlib.contextmanager
def left_by_a_hub_that_died(held_in, folder, programs: dict[str, list[str]]):
    """``{name: (record, pid of its child)}`` of real programs, each started with its words by a hub that was then
    killed. The hub is a program of its own here. What is still there afterwards is ended."""
    first = subprocess.Popen([sys.executable, "-c", f'''
import asyncio, json, sys
sys.path[:0] = {sys.path!r}
from pathlib import Path
from agents.core.environments.processes import Processes
from tests.test_h302_process_tree import start

async def main():
    held, made = Processes({str(held_in)!r}), {{}}
    for name, words in {programs!r}.items():
        record, child = await start(held, Path({str(folder)!r}), *words)
        made[name] = (record, child)
    print("made", json.dumps(made), flush=True)
    await asyncio.sleep(600)

asyncio.run(main())
'''], stdout=subprocess.PIPE, env={**os.environ, "JARVIS_HOME": str(folder / "home")})
    made = {}
    try:
        while not (line := first.stdout.readline()).startswith(b"made "):
            assert line or first.poll() is None, "the first hub ended early"
        made = {name: tuple(each) for name, each in json.loads(line[5:]).items()}
        assert all(alive(record["pid"]) and alive(child) for record, child in made.values())
        first.kill()
        first.wait()
        yield made
    finally:
        first.kill()
        first.wait()
        first.stdout.close()
        for record, child in made.values():
            for pid in (record["pid"], child):
                if alive(pid):
                    os.kill(pid, signal.SIGTERM)


REST_ENDED = "What it had started still ran and was ended when the hub came back."
UNKNOWN_CODE = "It ended while the hub was not running, so its exit code is not known."


def test_what_an_unclean_end_of_the_hub_left_is_ended_by_the_next_one(tmp_path):
    """Also what a program started that ended itself before the next hub came: by itself, or because nobody read its
    output any more."""
    go = tmp_path / "go"
    with left_by_a_hub_that_died(tmp_path / "held", tmp_path, {
            "goes on": ["own-group"], "ends": [f"until={go}", "exit=0"], "breaks": [f"until={go}", "ticks"],
            "ends, apart": ["own-group", f"until={go}", "exit=0"]}) as left:
        go.touch()
        until(lambda: not any(alive(left[name][0]["pid"]) for name in left if name != "goes on"))
        if os.name == "posix":                              # on Windows the job has ended them with the hub
            assert all(alive(child) for _, child in left.values()) and alive(left["goes on"][0]["pid"])
        held = Processes(tmp_path / "held")
        assert {row["status"] for row in held.list()} == {"running"}
        assert held.recover() == len(left)
        until(lambda: not any(alive(child) for _, child in left.values()))
        assert not alive(left["goes on"][0]["pid"])
        said = {name: held.get(record["id"])["said"] for name, (record, _) in left.items()}
        if os.name == "posix":
            assert said.pop("goes on").endswith(": the hub had ended without stopping it.")
            assert set(said.values()) == {f"{UNKNOWN_CODE} {REST_ENDED}"}
        else:
            assert set(said.values()) == {UNKNOWN_CODE}
        assert held.recover() == 0


def test_programs_that_cannot_be_shown_to_be_its_own_are_left_alone_and_named(tmp_path):
    """The number of a program that ended can be the session of a later one that ended too."""
    later = subprocess.run([sys.executable, "-c", """
import os, subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], stdout=subprocess.DEVNULL)
print(os.getpid(), child.pid)
"""], stdout=subprocess.PIPE, start_new_session=True, check=True, env={**os.environ, processes.MARK: "of another one"})
    pid, child = map(int, later.stdout.split())
    try:
        held = Processes(tmp_path)
        for number, mark in enumerate(("its own", "")):         # and one recorded before programs had a mark
            with contextlib.closing(held._connect()) as conn:
                row = {"id": f"proc_0000000{number}", "origin": "", "pid": pid, "start": "1", "ns": exec_cache._pid_ns(),
                       "boot": exec_cache._boot_id(), "command": "x", "started_at": 1.0, "ends_at": 2.0, "status": "running",
                       "minutes": 1, "dropped": 0, "told": 0, "mark": mark}
                conn.execute(f"INSERT INTO processes ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
        assert held.recover() == 2 and alive(child)
        rest = f" Programs in its session {pid} still run. The hub cannot tell whether it started them, so it left them alone."
        assert {row["said"] for row in held.list()} == {UNKNOWN_CODE + (rest if os.name == "posix" else "")}   # Windows: no session
    finally:
        os.kill(child, signal.SIGTERM)


def test_a_pid_that_belongs_to_another_program_now_is_left_alone(tmp_path, monkeypatch):
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    try:
        held = Processes(tmp_path, identity=lambda _pid: {"start": "1", "ns": "", "boot": ""})   # it had another start
        with held._connect() as conn:
            row = {"id": "proc_00000001", "task_id": None, "origin": "", "pid": other.pid, "start": "1", "ns": "", "boot": "",
                   "command": "x", "started_at": 1.0, "ends_at": 2.0, "status": "running", "minutes": 1, "dropped": 0, "told": 0}
            conn.execute(f"INSERT INTO processes ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
        conn.close()
        monkeypatch.setattr(processes, "_signal", lambda *_a: pytest.fail("a signal was sent to another program"))
        assert held.recover() == 1
        assert other.poll() is None and held.list()[0]["said"] == "It ended while the hub was not running, so its exit code is not known."
    finally:
        other.kill()
        other.wait()


def test_a_process_is_told_from_a_later_one_with_its_number():
    """What ``recover`` and a run's wait rest on, on this very system."""
    program = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    try:
        token = exec_cache._start_token(program.pid)
        assert token and token == exec_cache._start_token(program.pid) != exec_cache._start_token(os.getpid())
        mark = {"target": program.pid, "start": token, "ns": exec_cache._pid_ns(), "boot": exec_cache._boot_id()}
        assert default_pid_probe(mark) == "alive" and default_pid_probe({**mark, "start": "1"}) == "reused"
    finally:
        program.kill()
        program.wait()
    assert default_pid_probe(mark) in {"dead", "unknown"}


def test_only_the_newest_output_is_kept_and_a_reader_is_told_what_it_missed(tmp_path, monkeypatch):
    monkeypatch.setattr(processes, "LOG_BYTES", 1000)
    log = processes._Log(tmp_path, "proc_1234")
    lines = [f"line {n:03d} of it\n" for n in range(300)]
    for line in lines:
        log.write(line.encode())
    log.write(b"SERVICE_PASSWORD=" + KEY[:12].encode())      # a credential in two parts, the second one last
    log.write(KEY[12:].encode() + b"\nno end of line")
    log.write(b"", last=True)
    everything = "".join(lines) + scrub_stored_text(f"SERVICE_PASSWORD={KEY}\n") + "no end of line"
    found = log.read(0, 16_000)
    assert 1000 < len(found["text"]) <= 2100 and everything.endswith(found["text"]) and KEY not in found["text"]
    assert found["missed"] == found["from"] == len(everything) - len(found["text"]) and found["next"] == found["end"] == len(everything)
    assert log.read(found["next"], 100)["text"] == "" and log.read(found["next"] - 4, 100)["text"] == "line"
    tail = log.read(None, 60)["text"]
    assert everything.endswith(tail) and tail.startswith(("SERVICE_PASSWORD", "line", "no end"))


def test_records_written_before_a_program_knew_its_project_are_still_read(tmp_path):
    columns = [name for name in processes._COLUMNS if name != "project"]
    with sqlite3.connect(tmp_path / "processes.db") as old:
        old.execute(f"CREATE TABLE processes (id TEXT PRIMARY KEY, {', '.join(columns[1:])})")
        old.execute("CREATE TABLE asked (task_id INTEGER PRIMARY KEY, origin TEXT, at REAL)")
        old.execute("INSERT INTO processes (id, task_id, status, why, started_at, ended_at, exit_code) VALUES ('proc_12345678', 4, 'exited', '', 1, 2, 0)")
        old.execute("INSERT INTO asked VALUES (5, '{\"kind\": \"chat\"}', 1)")
    old.close()
    held = Processes(tmp_path, clock=lambda: 10.0)
    assert (held.get("proc_12345678")["exit_code"], held.get("proc_12345678")["project"], held.asked()) == (0, "", [])
    held.asked_for(5, "/shop")
    assert held.asked() == [{"task_id": 5, "project": "/shop"}] and held._asked(5) == ('{"kind": "chat"}', "/shop")


def test_a_readiness_path_is_only_a_path():
    for wrong in ("up", "/a b", "/a\r\nHost: x", "http://x/", "/" + "a" * 300):
        assert asyncio.run(processes.answers(1, wrong)) is False
