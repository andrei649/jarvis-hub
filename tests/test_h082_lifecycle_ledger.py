"""H082 — the hub records why each run ended, and stops a repeated crash cycle.

The shipped service units restart the hub on failure (systemd ``Restart=on-failure`` with
``RestartSec=5``, NSSM, launchd ``KeepAlive``), and ``RestartSec=5`` keeps systemd's own
start limit from ever tripping: a hub that failed every start was started again every few
seconds, for ever, and nothing recorded how each run had ended. These checks pin:

* every run leaves one record in ``<data root>/lifecycle.json`` — how it ended (a stop and
  its signal, a self-restart and its reason, a refusal, a startup failure, an exit status,
  an exception's type), and a run killed without reaching any exit path is named by the
  next start (killed while running, killed while stopping, gone with the machine);
* after five runs in a row that each ended abnormally within ten minutes of starting, the
  next start records that it stopped a restart loop and leaves with 0 before the server, the
  channels or any job start. NSSM (``AppExit 0 Exit``) and launchd (``SuccessfulExit:
  false``) do not restart that. systemd's ``Type=notify`` unit restarts an exit before
  ``READY=1`` whatever its status, so the stop first sends ``READY=1`` and then ``STOPPING=1``
  (two datagrams): ``Restart=on-failure`` does not restart an exit 0 after that. The start
  after it (the owner's) gets a fresh budget;
* a real lifespan startup failure, which uvicorn leaves with its own ``sys.exit(3)``, is
  recorded as ``startup_failed``;
* a slow cycle, a clean stop or a reboot breaks the chain; a broken ledger never keeps a
  hub from starting.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import backup, hub_restart, install_identity, lifecycle_ledger, sd_notify

REPO = Path(__file__).resolve().parents[1]
BOOT = "11111111-2222-3333-4444-555555555555"
# sd_notify is a Unix datagram protocol (a no-op where there is no AF_UNIX): only the tests that
# need its socket are skipped there, as in tests/test_h283_host_notify_and_hint.py.
needs_unix = pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="sd_notify is a Unix protocol")


class _Clock:
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def _ledger(path: Path, clock: _Clock, pid: int, boot: str = BOOT) -> lifecycle_ledger.Ledger:
    return lifecycle_ledger.Ledger(path, pid=pid, clock=clock, boot_id=boot)


def _lives(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["lives"]


@pytest.fixture(autouse=True)
def _no_ledger_in_this_process(monkeypatch):
    """Only ``serve.main`` opens the process's ledger; a test that opens one leaves none."""
    monkeypatch.setattr(lifecycle_ledger, "_current", None)


# ── why a run ended ──────────────────────────────────────────────────────────────

def test_each_start_says_how_the_previous_run_ended(tmp_path):
    path, clock = tmp_path / "lifecycle.json", _Clock()
    first = _ledger(path, clock, pid=101)
    assert first.begin().previous is None
    assert _lives(path)[-1]["phase"] == "running"
    clock.now += 3600
    first.stopping("SIGTERM")
    assert _lives(path)[-1]["phase"] == "stopping"
    first.end("stopped", detail="SIGTERM", status=0)
    assert first.end("crashed", detail="late") is False        # the first ending is the one kept

    clock.now += 5
    verdict = _ledger(path, clock, pid=102).begin()
    assert verdict.previous["how"] == "stopped" and verdict.previous["detail"] == "SIGTERM"
    assert verdict.loop == [] and verdict.abnormal is False
    assert "pid 101" in verdict.report() and "stopped (SIGTERM)" in verdict.report()


def test_a_run_killed_without_a_record_is_named_with_the_memory_it_last_saw(tmp_path):
    path, clock = tmp_path / "lifecycle.json", _Clock()
    _ledger(path, clock, pid=201).begin()          # then SIGKILL: no exit path is reached
    # H161's memory watch saw memory critical in that run, which never stopped cleanly.
    (tmp_path / "resource_pressure.json").write_text(json.dumps(
        {"boot_id": BOOT, "clean_shutdown": False, "memory_level": 2, "pid": 201}), encoding="utf-8")
    clock.now += 30
    verdict = _ledger(path, clock, pid=202).begin()
    assert verdict.previous["how"] == "unrecorded" and verdict.abnormal is True
    report = verdict.report()
    assert "without a record" in report and "out-of-memory" in report and "critical" in report
    assert _lives(path)[-2]["how"] == "unrecorded" and _lives(path)[-1]["pid"] == 202


def test_a_run_killed_while_stopping_and_one_gone_with_the_machine_are_not_crashes(tmp_path):
    path, clock = tmp_path / "lifecycle.json", _Clock()
    first = _ledger(path, clock, pid=301)
    first.begin()
    first.stopping("SIGTERM")                      # then the stop timeout's SIGKILL
    clock.now += 30
    verdict = _ledger(path, clock, pid=302).begin()
    assert verdict.previous["how"] == "stop_unfinished" and verdict.abnormal is False
    assert "while it was stopping" in verdict.report()

    clock.now += 30                                # 302 runs; the machine loses power
    verdict = _ledger(path, clock, pid=303, boot="another-kernel-boot").begin()
    assert verdict.previous["how"] == "machine_restarted" and verdict.abnormal is False


def test_recording_names_the_way_out_of_the_entry_point(tmp_path, monkeypatch):
    path, clock = tmp_path / "lifecycle.json", _Clock()
    cases = [
        (lambda: None, ("stopped", 0)),
        (lambda: sys.exit(130), ("interrupted", 130)),
        (lambda: sys.exit(1), ("failed", 1)),
        (lambda: sys.exit("Nerva is already running on this data root"), ("failed", 1)),
        (_boom, ("crashed", 1)),
    ]
    for pid, (body, (how, status)) in enumerate(cases, start=400):
        ledger = _ledger(path, clock, pid=pid)
        ledger.begin()
        monkeypatch.setattr(lifecycle_ledger, "_current", ledger)
        expected = pytest.raises(BaseException) if how != "stopped" else contextlib.nullcontext()
        with expected, lifecycle_ledger.recording():
            body()
        last = _lives(path)[-1]
        assert (last["pid"], last["how"], last["status"]) == (pid, how, status)
        clock.now += 3600
    assert _lives(path)[-1]["detail"] == "RuntimeError"           # the type, never the message


def _boom():
    raise RuntimeError("boom: a message that may hold anything")


def test_nothing_is_written_unless_this_process_opened_the_ledger():
    real = lifecycle_ledger.ledger_path()
    before = real.exists()
    lifecycle_ledger.stopping("SIGTERM")
    assert lifecycle_ledger.end("stopped") is False
    with lifecycle_ledger.recording():
        pass
    assert real.exists() is before


# ── a repeated crash cycle is stopped ────────────────────────────────────────────

def _crash_cycle(path: Path, clock: _Clock, *, runs: int = 5, gap: float = 40.0, first_pid: int = 500) -> None:
    """``runs`` runs that each end abnormally, ``gap`` seconds apart (start to start)."""
    endings = [("startup_failed", 3), ("unrecorded", None), ("crashed", 1), ("failed", 1),
               ("unrecorded", None), ("startup_failed", 3)]
    for index in range(runs):
        ledger = _ledger(path, clock, pid=first_pid + index)
        ledger.begin()
        how, status = endings[index % len(endings)]
        clock.now += gap - 1
        if how != "unrecorded":                    # an unrecorded run just stops writing
            ledger.end(how, detail="RuntimeError" if how == "crashed" else "", status=status)
        clock.now += 1


def test_five_quick_abnormal_ends_stop_the_next_start_and_the_owner_start_after_it_runs(tmp_path):
    path, clock = tmp_path / "lifecycle.json", _Clock()
    _crash_cycle(path, clock)
    verdict = _ledger(path, clock, pid=600).begin()
    assert verdict.stop is True and len(verdict.loop) == lifecycle_ledger.LOOP_ENDS == 5
    assert [life["pid"] for life in verdict.loop] == [500, 501, 502, 503, 504]
    report = verdict.report()
    assert "stopped a restart loop" in report and "did not start" in report
    assert "without a record" in report and "leaves with status 0" in report
    assert "python serve.py --safe-mode" in report and "nerva logs -n 100" in report
    stopped = _lives(path)[-1]
    assert (stopped["pid"], stopped["how"], stopped["phase"], stopped["status"]) == (600, "loop_stopped", "ended", 0)

    clock.now += 120                               # the owner fixed the cause and starts it
    verdict = _ledger(path, clock, pid=601).begin()
    assert verdict.stop is False and verdict.previous["how"] == "loop_stopped"
    assert _lives(path)[-1]["phase"] == "running"


def test_a_slow_cycle_a_clean_stop_or_four_failures_do_not_stop_the_start(tmp_path):
    slow, clock = tmp_path / "slow.json", _Clock()
    _crash_cycle(slow, clock, gap=lifecycle_ledger.CHAIN_S + 60)     # each served > 10 minutes
    assert _ledger(slow, clock, pid=700).begin().stop is False

    four, clock = tmp_path / "four.json", _Clock()
    _crash_cycle(four, clock, runs=4)
    assert _ledger(four, clock, pid=710).begin().stop is False

    broken, clock = tmp_path / "broken.json", _Clock()
    _crash_cycle(broken, clock, runs=3)
    clean = _ledger(broken, clock, pid=720)
    clean.begin()
    clock.now += 20
    clean.end("stopped", detail="SIGTERM", status=0)
    clock.now += 20
    _crash_cycle(broken, clock, runs=4, first_pid=730)
    assert _ledger(broken, clock, pid=740).begin().stop is False    # 3 + clean + 4: no chain of 5

    rebooted, clock = tmp_path / "rebooted.json", _Clock()
    _crash_cycle(rebooted, clock, runs=4)
    _ledger(rebooted, clock, pid=750).begin()      # killed by the power loss below
    clock.now += 40
    _ledger(rebooted, clock, pid=751, boot="after-the-power-loss").begin()
    clock.now += 40
    assert _ledger(rebooted, clock, pid=752, boot="after-the-power-loss").begin().stop is False


def test_a_broken_ledger_never_keeps_the_hub_from_starting(tmp_path):
    path, clock = tmp_path / "lifecycle.json", _Clock()
    path.write_text("{not json", encoding="utf-8")
    verdict = _ledger(path, clock, pid=800).begin()
    assert verdict.stop is False and verdict.previous is None
    assert "set aside" in verdict.report()
    assert (tmp_path / "lifecycle.json.unreadable").read_text(encoding="utf-8") == "{not json"
    assert _lives(path)[-1]["pid"] == 800

    path.write_bytes(b"[" + b" " * (lifecycle_ledger.MAX_BYTES + 10) + b"]")
    assert _ledger(path, clock, pid=801).begin().stop is False
    assert len(_lives(path)) == 1

    rows = [{"pid": n, "started_at": clock.now - 50 + 10 * n, "how": "crashed", "phase": "ended"}
            for n in range(5)]
    path.write_text(json.dumps({"version": 1, "lives": ["junk", 7, *rows]}), encoding="utf-8")
    assert _ledger(path, clock, pid=802).begin().stop is True      # rows that are not records are dropped
    rows[2]["started_at"] = True                                   # not a time: the chain breaks there
    path.write_text(json.dumps({"version": 1, "lives": rows}), encoding="utf-8")
    assert _ledger(path, clock, pid=803).begin().stop is False

    # A record whose fields are not what this module writes is dropped, not trusted or fatal.
    path.write_text(json.dumps({"version": 1, "lives": [
        {"pid": 1, "how": ["crashed"], "phase": "ended"}, {"pid": 2, "how": "crashed", "phase": {}},
        {"pid": 3, "how": "stopped", "phase": "ended", "started_at": clock.now - 5}]}), encoding="utf-8")
    verdict = _ledger(path, clock, pid=804).begin()
    assert verdict.previous["pid"] == 3 and verdict.stop is False and verdict.abnormal is False
    nested = "[" * 30000 + "]" * 30000                             # within the size cap, too deep to parse
    path.write_text(nested, encoding="utf-8")
    assert _ledger(path, clock, pid=805).begin().stop is False


def test_a_ledger_that_cannot_be_opened_is_said_and_the_start_goes_on(tmp_path, monkeypatch):
    def broken(self):
        raise RuntimeError("a bug in the ledger")

    monkeypatch.setattr(lifecycle_ledger.Ledger, "begin", broken)
    verdict = lifecycle_ledger.begin(tmp_path / "lifecycle.json")
    assert verdict.stop is False and "could not be opened (RuntimeError)" in verdict.report()
    assert lifecycle_ledger._current is None and lifecycle_ledger.end("stopped") is False


def test_the_ledger_keeps_the_last_runs_only(tmp_path):
    path, clock = tmp_path / "lifecycle.json", _Clock()
    for pid in range(lifecycle_ledger.MAX_LIVES + 7):
        ledger = _ledger(path, clock, pid=pid)
        ledger.begin()
        clock.now += 3600
        ledger.end("stopped", status=0)
    lives = _lives(path)
    assert len(lives) == lifecycle_ledger.MAX_LIVES and lives[-1]["pid"] == lifecycle_ledger.MAX_LIVES + 6


def test_a_backup_never_carries_the_ledger_and_a_restore_keeps_the_live_one(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    assert backup._is_process_mark(root / lifecycle_ledger.LEDGER_NAME, root)


# ── the hub's own exit paths ─────────────────────────────────────────────────────

@pytest.fixture
def opened(tmp_path, monkeypatch):
    ledger = _ledger(tmp_path / "lifecycle.json", _Clock(), pid=900)
    ledger.begin()
    monkeypatch.setattr(lifecycle_ledger, "_current", ledger)
    yield tmp_path / "lifecycle.json"
    hub_restart.reset()


def _quiet_server(monkeypatch):
    import uvicorn

    async def _drained(self, sockets=None):
        return None

    monkeypatch.setattr(uvicorn.Server, "shutdown", _drained)   # no live sockets to drain here
    monkeypatch.setattr(sd_notify, "enabled", lambda: False)
    return sd_notify.NotifyingServer(uvicorn.Config(app=lambda *a: None), lambda: {"ready": True})


def test_a_graceful_stop_records_the_signal_that_asked_for_it(opened, monkeypatch):
    server = _quiet_server(monkeypatch)
    server.handle_exit(signal.SIGTERM, None)       # uvicorn's handler; nothing re-raises it here
    assert server.should_exit is True
    asyncio.run(server.shutdown())
    last = _lives(opened)[-1]
    assert (last["how"], last["detail"], last["phase"]) == ("stopped", "SIGTERM", "ended")


def test_a_self_restart_records_its_reason(opened, monkeypatch):
    server = _quiet_server(monkeypatch)
    hub_restart.install(lambda: None)
    hub_restart.request("backup.restore")
    asyncio.run(server.shutdown())
    last = _lives(opened)[-1]
    assert (last["how"], last["detail"]) == ("restarting", "backup.restore")


def test_a_startup_failure_and_a_refusal_are_recorded_by_run_server(opened, monkeypatch):
    import serve
    from agents.core import boot_guards, boot_refusal
    from agents.core.env_alias import ConfigurationRefused

    monkeypatch.setattr(serve, "_restart_path", lambda environ=None: None)
    monkeypatch.setattr(boot_refusal, "_marker", lambda path: opened.parent / "m.json")
    monkeypatch.delenv("NERVA_SERVICE_WRAPPER", raising=False)
    boot_guards._LAST_REFUSAL.clear()
    with pytest.raises(SystemExit) as stopped:
        serve.run_server(SimpleNamespace(started=False, run=lambda: None))
    assert stopped.value.code == serve.STARTUP_FAILED_EXIT
    assert (_lives(opened)[-1]["how"], _lives(opened)[-1]["status"]) == ("startup_failed", 3)

    second = _ledger(opened, _Clock(1_900_000_000.0), pid=901)
    second.begin()
    monkeypatch.setattr(lifecycle_ledger, "_current", second)
    with pytest.raises(SystemExit) as stopped:
        serve._leave_refused(ConfigurationRefused("Refusing to start: test", permanent=True))
    last = _lives(opened)[-1]
    assert (last["pid"], last["how"], last["status"]) == (901, "refused", stopped.value.code)
    assert "Refusing" not in json.dumps(last)       # the refusal's text is never stored


def _main_after_a_crash_cycle(tmp_path, monkeypatch) -> tuple[Path, list[str]]:
    """``serve.main`` on a data root whose last five runs each crashed within a minute: the
    guards, the lock and the server are doubles; the ledger is the real one."""
    import serve
    from agents.core import env_provenance

    path, clock = tmp_path / "lifecycle.json", _Clock(time.time() - 400)
    _crash_cycle(path, clock)
    monkeypatch.setattr(lifecycle_ledger, "ledger_path", lambda: path)
    monkeypatch.setattr(lifecycle_ledger, "current_boot_id", lambda: BOOT)
    monkeypatch.setattr(env_provenance, "load_hub_env", lambda: None)
    monkeypatch.setattr(serve, "server_config", lambda: SimpleNamespace(host="127.0.0.1", port=0))
    for guard in ("assert_parseable_posture_flags", "assert_safe_bind", "assert_hardened_posture", "probe_bind"):
        monkeypatch.setattr(serve, guard, lambda *a, **k: None)
    order: list[str] = []
    monkeypatch.setattr(install_identity, "acquire_hub_lock", lambda: order.append("lock"))
    monkeypatch.setattr(serve, "run_server", lambda server: order.append("server"))
    return path, order


def test_serve_opens_the_ledger_after_the_lock_and_stops_a_loop_before_the_server(tmp_path, monkeypatch, capsys):
    import serve

    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)             # no service manager listening
    path, order = _main_after_a_crash_cycle(tmp_path, monkeypatch)
    with pytest.raises(SystemExit) as stopped:
        serve.main()
    assert stopped.value.code == 0 and order == ["lock"]          # no server, no lifespan
    assert "stopped a restart loop" in capsys.readouterr().err
    assert _lives(path)[-1]["how"] == "loop_stopped"


@pytest.fixture
def systemd(monkeypatch):
    """systemd's end of sd_notify: a datagram socket at NOTIFY_SOCKET (tests/test_h283's harness)."""
    # AF_UNIX addresses have a small limit; pytest temp roots can exceed it on macOS.
    with tempfile.TemporaryDirectory(prefix="h082-", dir="/tmp" if os.name != "nt" else None) as temporary, socket.socket(
        socket.AF_UNIX, socket.SOCK_DGRAM
    ) as sock:
        path = Path(temporary) / "notify.sock"
        sock.bind(str(path))
        sock.setblocking(False)
        monkeypatch.setenv("NOTIFY_SOCKET", str(path))
        monkeypatch.delenv("WATCHDOG_USEC", raising=False)
        monkeypatch.delenv("WATCHDOG_PID", raising=False)

        def drain() -> list[str]:
            out = []
            while True:
                try:
                    out.append(sock.recv(4096).decode())
                except BlockingIOError:
                    return out

        yield SimpleNamespace(drain=drain)


@needs_unix
def test_under_systemd_the_loop_stop_is_announced_ready_so_its_exit_0_is_not_restarted(tmp_path, monkeypatch,
                                                                                         systemd):
    """The shipped units are Type=notify with Restart=on-failure: systemd restarts a main process
    that exits before READY=1 whatever its status (a failed start), and does not restart an exit
    with status 0 after READY=1. STOPPING=1 in the READY datagram would win over READY=1."""
    import serve

    path, order = _main_after_a_crash_cycle(tmp_path, monkeypatch)
    with pytest.raises(SystemExit) as stopped:
        serve.main()
    assert stopped.value.code == 0 and order == ["lock"]
    # two datagrams, READY=1 first, both queued for systemd before the exit 0 left main()
    assert systemd.drain() == [
        "READY=1\nSTATUS=stopped a restart loop; the log says why",
        "STOPPING=1\nSTATUS=stopped a restart loop; the log says why",
    ]
    assert _lives(path)[-1]["how"] == "loop_stopped"


def test_without_a_service_manager_nothing_is_announced(monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert sd_notify.ready_then_stopping("stopped a restart loop") is False


def test_a_real_lifespan_startup_failure_is_recorded_as_startup_failed(opened, monkeypatch):
    """uvicorn leaves a failed lifespan startup itself: server.run() raises SystemExit(3) before
    run_server's own check is reached. The record still says the run did not start."""
    from contextlib import asynccontextmanager

    import uvicorn
    from fastapi import FastAPI

    import serve

    @asynccontextmanager
    async def lifespan(_app):
        raise RuntimeError("a boot dependency is missing")
        yield  # the lifespan never gets here

    monkeypatch.setattr(serve, "_restart_path", lambda environ=None: None)
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    config = uvicorn.Config(FastAPI(lifespan=lifespan), host="127.0.0.1", port=0, lifespan="on", log_config=None)
    server = sd_notify.NotifyingServer(config, lambda: {"ready": True})
    with pytest.raises(SystemExit) as stopped:
        serve.run_server(server)
    assert stopped.value.code == serve.STARTUP_FAILED_EXIT and server.started is False
    last = _lives(opened)[-1]
    assert (last["how"], last["status"], last["phase"]) == ("startup_failed", serve.STARTUP_FAILED_EXIT, "ended")
    assert lifecycle_ledger.describe(last) == "did not start, exit status 3"


def test_the_entry_point_records_every_way_out():
    text = (REPO / "serve.py").read_text(encoding="utf-8")
    main_block = text.split('if __name__ == "__main__":')[-1]
    assert "with lifecycle_ledger.recording():" in main_block
    main = text[text.index("def main():"):text.index("def run_server(")]
    assert main.index("install_identity.acquire_hub_lock()") < main.index("lifecycle_ledger.begin()")
    assert main.index("lifecycle_ledger.begin()") < main.index("run_server(NotifyingServer(")
    run = text[text.index("def run_server("):]
    assert run.index('lifecycle_ledger.end("restarting"') < run.index("os.execv(")


def _real_serve_after_a_crash_cycle(data_root: Path, **extra_env: str) -> subprocess.CompletedProcess:
    """serve.py itself, in a fresh process on a data root whose last five runs crashed."""
    now = time.time()
    lives = [{"pid": 10 + n, "started_at": now - 50 + 10 * n, "boot": "x", "phase": "ended",
              "how": how, "status": status, "detail": "", "ended_at": now - 45 + 10 * n}
             for n, (how, status) in enumerate([("startup_failed", 3), ("crashed", 1), ("startup_failed", 3),
                                                ("failed", 1), ("startup_failed", 3)])]
    lives[1]["phase"], lives[1]["how"] = "running", "running"   # killed: it never wrote how it ended
    (data_root / "lifecycle.json").write_text(json.dumps({"version": 1, "lives": lives}), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NERVA_HOME", "NERVA_PORT", "NERVA_PROFILE"))}
    for name in ("JARVIS_PROFILE", "NOTIFY_SOCKET", "WATCHDOG_USEC", "WATCHDOG_PID"):
        env.pop(name, None)
    env.update({"JARVIS_HOME": str(data_root), "JARVIS_PORT": "0", **extra_env})
    return subprocess.run([sys.executable, str(REPO / "serve.py")], capture_output=True, text=True,
                          cwd=str(REPO), env=env, timeout=170)


@pytest.mark.timeout(180)
def test_a_real_hub_start_stops_the_loop_before_serving(tmp_path):
    out = _real_serve_after_a_crash_cycle(tmp_path)
    assert out.returncode == 0, out.stderr[-2000:]
    assert "stopped a restart loop" in out.stderr and "Nerva starting at" not in out.stdout
    recorded = _lives(tmp_path / "lifecycle.json")
    assert recorded[1]["how"] == "unrecorded"                  # named by the start that found it
    assert recorded[-1]["how"] == "loop_stopped" and recorded[-1]["pid"] not in {10, 11, 12, 13, 14}


@needs_unix
@pytest.mark.timeout(180)
def test_a_real_hub_start_under_systemd_says_ready_then_stopping_before_its_exit_0(tmp_path, systemd):
    """The same real start with a service manager listening at NOTIFY_SOCKET, as systemd runs
    the shipped Type=notify units: READY=1 and STOPPING=1 reach it in two datagrams, and the
    process then leaves with 0, which Restart=on-failure does not restart after READY=1."""
    out = _real_serve_after_a_crash_cycle(tmp_path, NOTIFY_SOCKET=os.environ["NOTIFY_SOCKET"])
    assert out.returncode == 0, out.stderr[-2000:]
    assert "stopped a restart loop" in out.stderr and "Nerva starting at" not in out.stdout
    assert systemd.drain() == [
        "READY=1\nSTATUS=stopped a restart loop; the log says why",
        "STOPPING=1\nSTATUS=stopped a restart loop; the log says why",
    ]
    assert _lives(tmp_path / "lifecycle.json")[-1]["how"] == "loop_stopped"
