"""H082: the hub records why each run ended, and a crash cycle is stopped without holding
back a healthy hub.

The runs are real processes of this checkout's ``serve.py`` where the ending is about the
launcher or the service manager (``tests/service_manager_rig.py``), and a real
``NotifyingServer`` around a one-line app where it is about the server.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess  # nosec B404 - this interpreter on this checkout's launcher
import sys
import time
from pathlib import Path

import pytest

from agents.core import lifecycle_ledger as ledger

REPO = Path(__file__).resolve().parents[1]
_POSIX = pytest.mark.skipif(
    os.name != "posix",
    reason="windows-lane os-posix-api: ends processes with POSIX signals under a POSIX service manager",
)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(ledger, "_current", None)
    return tmp_path / "data"


def _env(root: Path, **more) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("SYSTEMD_", "WATCHDOG_", "NOTIFY_", "NERVA_", "JARVIS_"))}
    return {**env, "JARVIS_HOME": str(root), "JARVIS_TESTING": "1", "JARVIS_CONTAINER": "none", **more}


def _last(root: Path) -> str:
    return ledger.describe(ledger.history()[0])


# ── the crash cycle, under a service manager ─────────────────────────────────────


@_POSIX
@pytest.mark.timeout(300)   # seven real starts, one of them all the way up
@pytest.mark.parametrize("kind", ["unit-rules", "systemd"])
def test_a_crash_cycle_stops_names_its_cause_and_the_repaired_hub_starts(tmp_path, monkeypatch, kind):
    from tests import service_manager_rig as rigs

    try:
        rig = rigs.Rig(tmp_path, {"systemd": rigs.LiveSystemd, "unit-rules": rigs.UnitRules}[kind], monkeypatch)
    except rigs.NoLiveSystemd as exc:
        pytest.skip(f"no private systemd user manager here: {exc}")
    try:
        (tmp_path / "broken-release").touch()
        rig.root.mkdir()
        kept = rig.root / "owner-note.txt"
        kept.write_text("still here")
        rig.nerva_service("install", "--now")
        rig.wait(lambda: rig.manager.show()["ActiveState"] == "failed", "the cycle to stop", 150)
        assert rig.starts() == ledger.CYCLE_LIMIT + 1       # five crashes, then one that refused to go on
        assert rig.manager.show()["ExecMainStatus"] == "78"
        time.sleep(0.5)
        assert rig.starts() == ledger.CYCLE_LIMIT + 1       # and nothing starts it again

        said = rig.manager.journal()
        assert "the last 5 starts all ended abnormally, so this one stops here" in said
        assert said.count("so this one waits") == 3         # the third start, the fourth and the fifth
        assert "RuntimeError at sitecustomize.py:" in said
        _, shown = rig.nerva_service("show")
        assert "did not start: the 5 runs before it all ended abnormally" in shown
        assert "never served, ended" in shown and "RuntimeError" in shown
        records = "".join(p.read_text() for p in (rig.root / "lifecycle").glob("*.json"))
        assert "hunter2" not in records                     # the type and the place, never the text
        assert kept.read_text() == "still here"

        (tmp_path / "broken-release").unlink()              # the owner repairs it and starts it once
        rig.manager.run(["systemctl", "--user", "start", "jarvis-hub.service"])
        rig.wait(rig.ready, "the repaired hub")
        assert rig.starts() == ledger.CYCLE_LIMIT + 2
    finally:
        rig.close()


_AT_ONCE = "from agents.core import lifecycle_ledger\nlifecycle_ledger.CYCLE_WAITS_S = (0.0,)\n"
_BROKEN = """
class Broken:
    def find_spec(self, name, path=None, target=None):
        if name == 'agents.web': raise RuntimeError('broken release')
sys.meta_path.insert(0, Broken())
"""
#: Stands in for the hub's application, whose start does {start}.
_APP = """
import agents, contextlib, types
from fastapi import FastAPI
@contextlib.asynccontextmanager
async def lifespan(app):
    {start}
    yield
sys.modules['agents.web'] = types.ModuleType('agents.web')
sys.modules['agents.web'].app = FastAPI(lifespan=lifespan)
"""


def _program(code: str) -> list[str]:
    serve = str(REPO / "serve.py")
    return [sys.executable, "-c", f"import runpy, sys\nsys.path.insert(0, {str(REPO)!r})\n{code}\n"
                                  f"sys.argv = [{serve!r}]\nrunpy.run_path({serve!r}, run_name='__main__')\n"]


def _start(root: Path, code: str = _AT_ONCE, app: str = _BROKEN, **env) -> subprocess.CompletedProcess:
    """One run of serve.py, whose application does not import unless *app* says otherwise."""
    return subprocess.run(_program(code + app), env=_env(root, **env), cwd=REPO,  # nosec B603
                          capture_output=True, text=True, timeout=60)


def _crashed_before(root: Path, times: int, manager: str) -> None:
    for i in range(times):
        _run_that(root, time.time() - 20 * (times - i), manager=manager)


def test_a_person_starting_it_again_and_again_is_never_refused(root):
    for _ in range(ledger.CYCLE_LIMIT + 1):
        done = _start(root)
        assert done.returncode == 1 and "stops here" not in done.stderr
    assert "the previous run started" in done.stderr and "RuntimeError" in done.stderr


def test_under_launchd_the_cycle_ends_with_the_one_status_it_does_not_respawn(root):
    _crashed_before(root, ledger.CYCLE_LIMIT - 1, "launchd")
    assert _start(root, NERVA_SERVICE_WRAPPER="launchd").returncode == 1
    assert _start(root, NERVA_SERVICE_WRAPPER="launchd").returncode == 0
    assert _start(root, NERVA_SERVICE_WRAPPER="launchd").returncode == 1   # the next one is let through


@_POSIX
def test_in_a_container_the_cycle_ends_by_staying_stopped(root):
    in_container = _AT_ONCE + "lifecycle_ledger.manager = lambda *a, **k: 'container'"
    _crashed_before(root, ledger.CYCLE_LIMIT - 1, "container")
    assert _start(root, in_container).returncode == 1
    # A stop that lands while the main thread holds a threading lock: a handler that takes the
    # same lock never returns, and only SIGKILL ended the container.
    at_a_bad_moment = """
import signal, threading
real_wait = threading.Condition.wait
def wait(self, timeout=None):
    if threading.current_thread() is threading.main_thread():
        signal.raise_signal(signal.SIGTERM)
    return real_wait(self, timeout)
threading.Condition.wait = wait
"""
    held = subprocess.Popen(  # nosec B603
        _program(in_container + at_a_bad_moment), env=_env(root), cwd=REPO, stderr=subprocess.PIPE, text=True)
    try:
        for line in held.stderr:
            if "Staying stopped: restart the container" in line:
                break
        else:
            pytest.fail("it left, and the container would start it again")
        assert held.poll() is None
        held.send_signal(signal.SIGTERM)
        assert held.wait(30) == 0
    finally:
        held.kill()
        held.wait(10)
        held.stderr.close()


def _first_process(kind: str) -> tuple[str, list[str]]:
    """The hub as process 1, which the kernel spares the signals it sends itself: *kind* says
    whether it only takes itself for it, or is it (in a PID namespace of its own)."""
    if kind == "says so":
        return "import os\nos.getpid = lambda: 1\n", []
    alone = ["unshare", *(["--map-root-user"] if os.geteuid() else []), "--pid", "--fork", "--mount-proc"]
    if not shutil.which("unshare") or subprocess.run([*alone, "true"], capture_output=True).returncode:  # nosec B603
        pytest.skip("this machine gives no PID namespace to this user")
    return "", alone


@_POSIX
@pytest.mark.parametrize("kind", ["says so", "is it"])
def test_a_stop_ends_the_wait_of_a_hub_that_is_the_first_process_of_its_container(root, kind):
    """A `docker stop` was answered by sleeping on, going on and crashing."""
    code, alone = _first_process(kind)
    _crashed_before(root, 3, "nssm")
    waiting = subprocess.Popen(  # nosec B603
        [*alone, *_program(code + "from agents.core import lifecycle_ledger\n"
                                  "lifecycle_ledger.CYCLE_WAITS_S = (5.0,)\n" + _BROKEN)],
        env=_env(root, NERVA_SERVICE_WRAPPER="nssm"), cwd=REPO, stderr=subprocess.PIPE, text=True)
    try:
        assert any("so this one waits 5 s" in line for line in waiting.stderr)
        hub = waiting.pid
        if alone:
            hub = int(Path(f"/proc/{hub}/task/{hub}/children").read_text().split()[0])
        os.kill(hub, signal.SIGTERM)
        assert waiting.wait(20) == 128 + signal.SIGTERM
        assert "RuntimeError" not in waiting.stderr.read()
    finally:
        waiting.kill()
        waiting.wait(10)
        waiting.stderr.close()
    assert "stopped by SIGTERM" in _last(root)


@_POSIX
@pytest.mark.parametrize("how,status", [("SIGTERM", -signal.SIGTERM), ("`nerva`", 0)])
def test_a_start_waits_before_it_goes_on_and_a_stop_ends_the_wait(root, how, status):
    said_as_it_sleeps = ("import time\nreal = time.sleep\n"
                         "time.sleep = lambda s: (print(f'asleep for {s:g} s', file=sys.stderr, flush=True), real(s))\n")
    _crashed_before(root, 3, "nssm")
    waiting = subprocess.Popen(  # nosec B603
        _program(said_as_it_sleeps + _BROKEN), env=_env(root, NERVA_SERVICE_WRAPPER="nssm"), cwd=REPO, stderr=subprocess.PIPE, text=True)
    try:
        assert any("so this one waits 90 s before it goes on" in line for line in waiting.stderr)
        assert waiting.stderr.readline() == "asleep for 1 s\n"          # in steps, to hear `nerva hub stop` (H042)
        if how == "SIGTERM":
            waiting.send_signal(signal.SIGTERM)
        else:
            ledger.ask_to_stop(root / ledger.DIR_NAME, ledger.history()[0])
        assert waiting.wait(10) == status
    finally:
        waiting.kill()
        waiting.wait(10)
        waiting.stderr.close()
    assert f"stopped by {how}" in _last(root)
    assert _next(time.time()).wait_s == 0


# ── a start that hangs until the manager gives up on it ──────────────────────────

_HANGS = """
print('starting', flush=True)
    while {still}: await asyncio.sleep(0.01)
"""
_HANGS_AT_IMPORT = _BROKEN.replace("raise RuntimeError('broken release')",
                                   "print('starting', flush=True); __import__('time').sleep(60)")


def _given_up(root: Path, app: str, *, slow: float = 0.0, then_killed=False, **env) -> int:
    """One start, told to stop while it still starts, and killed when it does not finish stopping:
    what systemd does after TimeoutStartSec and TimeoutStopSec. *slow* scales the four minutes
    down after which that is no owner's stop."""
    code = _AT_ONCE + f"import asyncio\nlifecycle_ledger.SLOW_START_S = {slow}\n"
    process = subprocess.Popen(  # nosec B603
        _program(code + app), env=_env(root, JARVIS_PORT="0", **env), cwd=REPO, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True)
    try:
        assert any(line == "starting\n" for line in process.stdout)
        process.send_signal(signal.SIGTERM)
        if then_killed:
            deadline = time.monotonic() + 20
            while ledger.history()[0].get("stopping") is None:
                assert time.monotonic() < deadline, "the stop did not reach the record"
                time.sleep(0.02)
            process.kill()
        return process.wait(30)
    finally:
        process.kill()
        process.wait(10)
        process.stdout.close()


_FOR_EVER = _APP.format(start=_HANGS.format(still="True").strip())
_UNTIL_TOLD = _APP.format(start=_HANGS.format(still="lifecycle_ledger._current.record['stopping'] is None").strip())


@_POSIX
def test_a_hub_that_hangs_while_it_starts_is_a_crash_cycle_named_after_the_start_timeout(root):
    """In the application's start (cut short, or let go by the stop) and in its imports."""
    under = {"NERVA_SERVICE_WRAPPER": "nssm"}
    _crashed_before(root, 2, "nssm")
    for app, killed in ((_FOR_EVER, True), (_UNTIL_TOLD, False), (_HANGS_AT_IMPORT, False)):
        assert _given_up(root, app, then_killed=killed, **under) == -(signal.SIGKILL if killed else signal.SIGTERM)
        said = _last(root)
        assert "never served, ended" in said and "its start timed out: stopped by SIGTERM" in said
        assert ("it was killed before it finished stopping" in said) == killed
    refused = _start(root, app=_FOR_EVER, **under)
    assert refused.returncode == 78 and refused.stderr.count("its start timed out") >= 3


@_POSIX
@pytest.mark.parametrize("app,killed", [(_FOR_EVER, True), (_UNTIL_TOLD, False)])
def test_an_owners_stop_while_it_starts_is_no_start_timeout_and_ends_the_streak(root, app, killed):
    _crashed_before(root, 4, "nssm")
    _given_up(root, app, slow=240.0, then_killed=killed, NERVA_SERVICE_WRAPPER="nssm")
    assert "never served, ended" in _last(root) and "timed out" not in _last(root)
    start = _next(time.time())
    assert not start.refused and start.wait_s == 0


@pytest.mark.parametrize("seconds,kind", [(400, "signal"), (430, "start_timeout")])
def test_the_pause_of_a_crash_cycle_is_no_part_of_how_long_the_start_took(root, seconds, kind):
    for i in range(4):
        _run_that(root, 1000 + i * 60)
    assert _next(1240).wait_s == 180
    ledger._current.began -= seconds
    ledger.ended_by_signal(signal.SIGTERM)
    assert ledger.history()[0]["ended"]["kind"] == kind


# ── a start that something outside held back is not a crash ──────────────────────


def _over_and_over(root: Path, times: int = 30) -> ledger.Start:
    """What the last real run left, ending the same way every eight seconds; then one more start."""
    folder = root / "lifecycle"
    record = ledger.history()[0]
    for path in folder.iterdir():
        path.unlink()
    first = time.time() - times * 8
    for i in range(times):
        (folder / f"again{i}.json").write_text(json.dumps({**record, "id": f"again{i}", "started_at": first + i * 8}))
    return _next(time.time())


@pytest.mark.parametrize("held,status,said", [
    ("port", 12, "its port was already in use (exit status 12)"),
    ("address", 3, "it could not listen on its address: OSError (EADDRNOTAVAIL) (exit status 3)"),
    ("data root", 1, "another hub already runs on this data root (exit status 1)"),
])
def test_what_another_program_or_the_network_holds_is_tried_again_for_as_long_as_it_takes(root, held, status, said):
    from agents.core import install_identity

    app, env = _APP.format(start="pass"), {"NERVA_SERVICE_WRAPPER": "nssm", "JARVIS_PORT": "0"}
    with socket.socket() as taken:
        if held == "port":
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            env["JARVIS_PORT"] = str(taken.getsockname()[1])
        elif held == "address":   # TEST-NET-1: on no machine
            env.update(JARVIS_HOST="192.0.2.7", JARVIS_PORT="18999", JARVIS_ADMIN_TOKEN="t" * 40)
        else:
            root.mkdir()
            install_identity.acquire_hub_lock()
        try:
            done = _start(root, app=app, **env)
        finally:
            install_identity.release_hub_lock()
    assert done.returncode == status, done.stderr[-2000:]
    assert _last(root).endswith(said)
    start = _over_and_over(root)
    assert not start.refused and start.wait_s == 0


def test_a_port_that_stays_taken_does_not_push_the_other_endings_off_the_record(root):
    _run_that(root, 1000)
    for i in range(40):
        assert not _next(1010 + i * 8).refused
        ledger.ended(ledger.BLOCKED, "its port was already in use", status=12)
    lines = [ledger.describe(record) for record in ledger.history()]
    assert len(lines) <= 3 and "no reason left behind" in lines[-1]
    _next(1400)
    assert "(40 starts in a row since " in ledger.describe(ledger.history()[1])


def test_crashes_that_leave_the_port_held_for_a_moment_are_still_a_cycle(root):
    for i in range(5):
        _run_that(root, 1000 + i * 60)
        _run_that(root, 1010 + i * 60, ended={"kind": "blocked", "detail": "its port was already in use"})
    assert _next(1300).refused


# ── which endings make a cycle ───────────────────────────────────────────────────


def _run_that(root: Path, now: float, *, manager="systemd", served=False, stopping=None, ended=None,
              held_s=0.0):
    """A finished run on record, of a process that is gone."""
    folder = root / "lifecycle"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"run{int(now)}"
    (folder / f"{name}.json").write_text(json.dumps({
        "id": name, "pid": 2 ** 22 + 1, "boot_id": ledger._boot_id(), "proc_start": "1", "started_at": now,
        "served_at": now + 1 if served else None, "manager": manager, "oom_kills": None,
        "stopping": stopping, "ended": ended, "held_s": held_s}))


def _next(now: float, manager="systemd") -> ledger.Start:
    return ledger.begin(started_by=manager, now=now)


def test_a_hub_that_serves_and_then_dies_each_time_is_a_cycle_under_a_manager(root):
    for i in range(5):
        _run_that(root, 1000 + i * 60, served=True)
    assert _next(1300).refused


def test_five_quits_that_could_not_leave_a_record_do_not_hold_back_the_desktop_hub(root):
    """TerminateProcess from the desktop app, a closed terminal window: no record, no cycle."""
    for i in range(8):
        _run_that(root, 1000 + i * 60, served=True, manager="")
    start = _next(1500, manager="")
    assert not start.refused and start.wait_s == 0


def test_nor_do_they_hold_back_the_service_started_after_them(root):
    for i in range(8):
        _run_that(root, 1000 + i * 60, served=True, manager="")
    start = _next(1500)
    assert not start.refused and start.wait_s == 0


def test_a_cause_that_passes_by_itself_has_five_minutes_to_pass(root):
    """A locked database, a disk that is not mounted yet, an install still running."""
    now, waited = 1000.0, []
    for _ in range(ledger.CYCLE_LIMIT):
        start = _next(now)
        assert not start.refused
        waited.append(start.wait_s)
        ledger.ended(ledger.EXCEPTION, "OperationalError")
        now += start.wait_s + 10
    assert waited[:2] == [0, 0] and waited == sorted(waited) and sum(waited) >= 300
    assert _next(now).refused


def test_the_wait_does_not_count_as_a_run_that_lasted(root):
    for i in range(5):
        _run_that(root, 1000 + i * 700, held_s=180)
    assert _next(1000 + 5 * 700).refused


@_POSIX
def test_the_manager_is_asked_for_a_whole_start_timeout_after_the_wait(root, monkeypatch, tmp_path):
    address = tmp_path / "n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
        notify.bind(str(address))
        notify.settimeout(5)
        monkeypatch.setenv("NOTIFY_SOCKET", str(address))
        ledger.wait_before_going_on(0)
        assert notify.recv(100) == b"EXTEND_TIMEOUT_USEC=300000000"


@pytest.mark.parametrize("between", [
    {"ended": {"kind": "signal", "detail": "stopped by SIGTERM"}, "served": True},
    {"ended": {"kind": "restart", "detail": "restarted itself"}, "served": True},
    {"stopping": {"kind": "signal", "detail": "stopped by SIGTERM"}, "served": True},
])
def test_a_stop_or_a_restart_in_between_ends_the_streak(root, between):
    for i in range(4):
        _run_that(root, 1000 + i * 60)
    _run_that(root, 1240, **between)
    _run_that(root, 1300)
    assert not _next(1360).refused


def test_a_run_that_lasted_ends_the_streak(root):
    for i in range(4):
        _run_that(root, 1000 + i * 60)
    _run_that(root, 1240, served=True)                      # died after serving for an hour
    assert not _next(1240 + 3600).refused


def test_an_update_waiting_to_be_verified_is_rolled_back_by_its_own_guard_first(root):
    (root / "update").mkdir(parents=True)
    (root / "update" / "current.json").write_text(json.dumps({"kind": "update", "phase": "verifying"}))
    for i in range(9):
        _run_that(root, 1000 + i * 30)
    start = _next(1300)
    assert not start.refused and start.wait_s == 0
    assert _next(1330).previous                             # that start is itself on record


@pytest.mark.skipif(not ledger.VMSTAT_PATH.exists(), reason="Linux only: the kernel's count of OOM kills")
def test_a_run_killed_while_the_kernel_ran_out_of_memory_says_so(root, monkeypatch, tmp_path):
    vmstat = tmp_path / "vmstat"
    monkeypatch.setattr(ledger, "VMSTAT_PATH", vmstat)
    vmstat.write_text("nr_free_pages 1\noom_kill 3\n")
    _next(1000.0)
    path = ledger._current.path
    record = {**json.loads(path.read_text()), "pid": 2 ** 22 + 1}   # that process is gone
    path.write_text(json.dumps(record))
    vmstat.write_text("nr_free_pages 1\noom_kill 4\n")
    assert "suspected out of memory" in _next(1060.0).previous


def test_a_reboot_is_not_a_crash_of_the_hub(root, monkeypatch, tmp_path):
    boot = tmp_path / "boot_id"
    monkeypatch.setattr(ledger, "BOOT_ID_PATH", boot)
    boot.write_text("one")
    for i in range(6):
        _run_that(root, 1000 + i * 30)
    boot.write_text("two")
    start = _next(1200)
    assert not start.refused and "the machine restarted while it ran" in start.previous


@pytest.mark.parametrize("env,pid,ppid,expected", [
    ({"SYSTEMD_EXEC_PID": "50"}, 50, 1, "systemd"),
    ({"SYSTEMD_EXEC_PID": "50", "INVOCATION_ID": "x"}, 51, 50, ""),   # a shell inside a user service
    ({"NERVA_SERVICE_WRAPPER": "nssm"}, 50, 4, "nssm"),
    ({"JARVIS_CONTAINER": "docker"}, 50, 1, "container"),             # tini is its parent
    ({"JARVIS_CONTAINER": "docker"}, 50, 0, ""),                      # `docker exec … python serve.py`
    ({"JARVIS_CONTAINER": "none"}, 50, 1, ""),
])
def test_only_a_manager_that_starts_this_very_process_again_counts(env, pid, ppid, expected):
    assert ledger.manager(env, pid=pid, ppid=ppid) == expected


def test_an_unwritable_or_corrupt_record_never_stops_the_hub(root):
    (root / "lifecycle").mkdir(parents=True)
    (root / "lifecycle" / "bad.json").write_text("{")
    (root / "lifecycle" / "odd.json").write_text('{"id": "odd", "started_at": 1, "pid": 5, "ended": "?"}')
    assert _next(10.0) == ledger.Start(manager="systemd")
    blocked = root / "file"
    blocked.write_text("")
    assert not ledger.begin(base=blocked / "x", started_by="systemd").refused
    ledger.served()


def test_a_profile_deleted_while_its_start_waits_is_not_made_again_by_the_record(root):
    """H250: the name stays closed, and nothing of the old profile comes back under it."""
    profile = root.parent / "data-profiles" / "demo"
    _run_that(profile, time.time() - 20)
    away = f"""
import pathlib
def deleted_meanwhile(_seconds):
    root = pathlib.Path({str(profile)!r})
    (root.parent / '.retired.demo.json').write_text('{{"state": "deleted"}}')
    root.rename(root.with_name('.trash.demo'))
lifecycle_ledger.CYCLE_WAITS_S = (1.0,)
lifecycle_ledger.wait_before_going_on = deleted_meanwhile
"""
    done = _start(root, _AT_ONCE + away, JARVIS_PROFILE="demo")
    assert done.returncode == 78 and "profile 'demo' was deleted" in done.stderr
    assert (profile.parent / ".trash.demo" / "lifecycle").is_dir() and not profile.exists()


def test_a_backup_does_not_carry_the_run_records_to_another_machine(root):
    import tarfile

    from agents.core import backup

    _next(10.0)
    (root / "note.txt").write_text("data")
    made = backup.create_backup(source_root=str(root), encrypt=False)
    with tarfile.open(made["archive"]) as archive:
        names = archive.getnames()
    assert "note.txt" in names and not [name for name in names if name.startswith("lifecycle")]


# ── what a running server records about itself ───────────────────────────────────

_SERVER = """
import asyncio, os, sys, uvicorn
sys.path.insert(0, {repo!r})
from agents.core import lifecycle_ledger, hub_restart
from agents.core.sd_notify import NotifyingServer
lifecycle_ledger.begin()
lifecycle_ledger.install_hooks()
lifecycle_ledger.watch_faults()

async def app(scope, receive, send):
    while True:
        message = await receive()
        if message["type"] == "lifespan.shutdown" and "slow" in sys.argv:
            print("draining", flush=True)
            await asyncio.sleep(60)
        await send({{"type": message["type"] + ".complete"}})
        if message["type"] == "lifespan.shutdown":
            return

if "first" in sys.argv:
    os.getpid = lambda: 1
if "at once" in sys.argv:
    lifecycle_ledger.SLOW_START_S = 0
server = NotifyingServer(uvicorn.Config(app, port=0, log_level="error"), lambda: {{"ready": "unready" not in sys.argv}})
real = server.startup
async def startup(sockets=None):
    await real(sockets=sockets)
    print("serving", flush=True)
    if "quit" in sys.argv:
        server.should_exit = True
    if "restart" in sys.argv:
        hub_restart.install(lambda: setattr(server, "should_exit", True))
        hub_restart.request("backup.restore")
    if "raise" in sys.argv:
        raise ValueError("private text")
server.startup = startup
server.run()
"""


def _server(root: Path, *args: str, **env) -> subprocess.Popen:
    process = subprocess.Popen(  # nosec B603
        [sys.executable, "-c", _SERVER.format(repo=str(REPO)), *args], env=_env(root, **env), cwd=REPO,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    assert process.stdout.readline().strip() == "serving"
    return process


def _finish(process: subprocess.Popen) -> None:
    try:
        process.wait(30)
    finally:
        process.kill()
        process.wait(10)
        process.stdout.close()


@_POSIX
@pytest.mark.parametrize("name", ["SIGTERM", "SIGINT", "SIGHUP"])
def test_a_signal_stops_the_server_and_is_named(root, name):
    process = _server(root)
    process.send_signal(getattr(signal, name))
    _finish(process)
    assert ", served, ended" in _last(root) and f"stopped by {name}" in _last(root)


@_POSIX
@pytest.mark.parametrize("readiness,timed_out", [("ready", False), ("unready", True)])
def test_a_hub_that_never_told_systemd_it_was_ready_timed_out_though_its_port_was_open(
        root, tmp_path, readiness, timed_out):
    """Its agents did not load: /readyz says so, and READY=1 is never sent."""
    address = tmp_path / "n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
        notify.bind(str(address))
        process = _server(root, "at once", readiness, NOTIFY_SOCKET=str(address))
        process.send_signal(signal.SIGTERM)
        _finish(process)
    assert ("its start timed out" in _last(root)) is timed_out and "stopped by SIGTERM" in _last(root)
    assert (ledger.history()[0]["ended"]["kind"] in ledger.ABNORMAL) is timed_out


@_POSIX
def test_the_first_process_of_a_container_leaves_cleanly_after_a_drain(root):
    process = _server(root, "first")
    process.send_signal(signal.SIGTERM)
    _finish(process)
    assert process.returncode == 0 and _last(root).endswith(": stopped by SIGTERM")


@_POSIX
@pytest.mark.parametrize("args,sent,expected", [
    ((), signal.SIGTERM, "stopped by SIGTERM; it was killed before it finished stopping"),
    (("quit",), None, "stopped; it was killed before it finished stopping"),
    (("restart",), None, "restarted itself (backup.restore); it was killed before it finished stopping"),
])
def test_a_stop_cut_short_during_the_drain_still_says_what_was_asked(root, args, sent, expected):
    process = _server(root, "slow", *args)
    if sent is not None:
        process.send_signal(sent)
    assert process.stdout.readline().strip() == "draining"
    process.kill()
    _finish(process)
    assert expected in _last(root)


@_POSIX
@pytest.mark.parametrize("args,sent,expected", [
    (("quit",), None, "ended {when}: stopped"),
    (("restart",), None, "restarted itself (backup.restore)"),
    (("raise",), None, "ValueError at <string>:"),
    ((), signal.SIGSEGV, "crashed in native code (segmentation fault)"),
    ((), signal.SIGABRT, "watchdog stopping a hub whose event loop hung"),
    ((), signal.SIGKILL, "no reason left behind: killed from outside"),
])
def test_every_other_ending_is_named_too(root, args, sent, expected):
    process = _server(root, *args)
    if sent is not None:
        process.send_signal(sent)
    _finish(process)
    said = _last(root)
    assert expected.removeprefix("ended {when}: ") in said and "private text" not in said
    if sent is None and args == ("quit",):
        assert said.endswith(": stopped")


# ── what the launcher itself refuses ─────────────────────────────────────────────


def test_a_missing_dependency_is_on_record(root):
    code = ("import importlib.util as u\nreal = u.find_spec\n"
            "u.find_spec = lambda name, *a: None if name == 'fastapi' else real(name, *a)")
    assert _start(root, _AT_ONCE + code).returncode == 1
    assert "missing dependencies: fastapi (exit status 1)" in _last(root)


@pytest.mark.parametrize("start,env", [
    ("pass", {"JARVIS_HARDENED": "maybe"}),                       # the launcher's own guard
    ("from agents.core.boot_guards import enforce_boot_posture; enforce_boot_posture()",
     {"JARVIS_TRUSTED_PROXIES": "not-an-address"}),               # the application's
])
def test_a_refused_configuration_is_on_record_and_leaves_with_78(root, start, env):
    done = _start(root, app=_APP.format(start=start), JARVIS_PORT="0", **env)
    assert done.returncode == 78, done.stderr[-2000:]
    said = _last(root)
    assert "never served, ended" in said and "the configuration was refused; the log says why (exit status 78)" in said


def test_an_application_that_fails_to_start_names_the_exception_not_its_text(root):
    start = "import sqlite3; raise sqlite3.OperationalError('private text')"
    assert _start(root, app=_APP.format(start=start), JARVIS_PORT="0").returncode == 3
    said = _last(root)
    assert "the application failed to start: OperationalError at <string>:" in said and "(exit status 3)" in said
    assert "private text" not in said


def test_nerva_status_says_why_the_last_run_ended_when_no_hub_answers(root, monkeypatch, capsys):
    from agents.cli import nerva

    _start(root)
    monkeypatch.setenv("NERVA_HUB_URL", "http://127.0.0.1:9")
    assert nerva.main(["status"]) == nerva.EXIT_NO_HUB
    said = capsys.readouterr().out
    assert "last run:" in said and "RuntimeError" in said
