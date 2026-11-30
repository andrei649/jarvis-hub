#!/usr/bin/env python3
"""runtime_supervisor.py — the single supervisor entrypoint.

Spawns ``scripts/coordinator.py`` (coordinator + heartbeat + night shift,
wired for real — see that module's docstring) as a child process and
respawns it immediately if it dies for any reason, including ``SIGKILL``: a
process cannot recover itself from ``kill -9``, so a killed coordinator's
recovery is this parent's job. Every respawn is appended to the same
run-log the coordinator writes to (``logs/runtime.jsonl`` by default), so a
crash-and-recover is visible in the run-log the morning brief reads, not just in
stderr — apart from a path only a named-pipe .env names, which this process never
reads: its own events then stay in the default file (H273's Known limits).

A coordinator that exits with ``RESTORE_YIELD_EXIT`` (75) left so that a staged restore
can run (H010): it is respawned at once, without backoff (see the constant).

A coordinator that exits with ``SERVICE_DISABLED_EXIT`` (125) is switched off
(``JARVIS_RUNTIME_COORDINATOR=0``, H573). It is never respawned: the supervisor writes one
``disabled`` event to the run-log and one line to stderr, then either **holds** — stays up
doing nothing until it is stopped, so a container's restart policy has nothing to restart
and the service reads as down in the run-log, as an s6-supervised Hermes service does —
or, with ``--exit-when-disabled`` (what the systemd unit passes), exits 125 itself, which
the unit treats as a clean stop (``SuccessExitStatus=125``) and never restarts
(``RestartPreventExitStatus``). The run-log summary the morning brief reads
(``agents.core.observability.runtime_log``) then reports ``disabled: true`` and ``stale: true``.
To turn it back on, set ``JARVIS_RUNTIME_COORDINATOR=1`` (or remove the line) and restart
the service or container: ``systemctl restart jarvis-runtime`` /
``docker compose restart runtime-coordinator``.

This is what ``deploy/systemd/jarvis-runtime.service`` and the
``runtime-coordinator`` docker-compose service both run. Layering systemd/
docker's own ``restart`` policy on top of this respawn loop is intentional
defense in depth: if the supervisor itself dies, the OS-level restart is the
backstop.

Usage:
    python scripts/runtime_supervisor.py [--safe-mode] [--exit-when-disabled]
    (SIGTERM/SIGINT stop it — and the current child — cleanly; ``--safe-mode`` sets
    JARVIS_SAFE_MODE=1, which the coordinator inherits — H275)

Env (forwarded to the child; also read directly):
  JARVIS_RUNTIME_LOG            run-log path (default logs/runtime.jsonl)
  JARVIS_RUNTIME_RESPAWN_DELAY  starting respawn delay in seconds (default 1.0).
                                 A child that keeps exiting immediately doubles
                                 this delay each time, up to MAX_BACKOFF_SECONDS,
                                 instead of respawning at a constant fast interval
                                 forever; a child that stays up at least
                                 BACKOFF_RESET_SECONDS resets the delay back to
                                 this starting value on its next crash.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess  # noqa: S404  # nosec B404  (fixed-argv commands, never a shell)
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_COORDINATOR = str(_REPO_ROOT / "scripts" / "coordinator.py")

MAX_BACKOFF_SECONDS = 60.0
# A child that stayed up at least this long resets the respawn delay back to
# JARVIS_RUNTIME_RESPAWN_DELAY on its next crash — distinguishes a genuine crash
# loop (delay keeps growing) from an operator's one-off `kill -9` during an
# otherwise long, healthy run.
BACKOFF_RESET_SECONDS = 30.0
# H010 review r3: the exit status of a coordinator that stopped so a staged restore can
# run (scripts/coordinator.py RESTORE_YIELD_EXIT, inlined like the run-log default). Its
# process had an orchestrator whose stores keep SQLite handles open, so it leaves rather
# than rebuilding in place; the fresh one is spawned at once, without backoff, and waits
# for the restore without opening a store. A child that exits with it faster than
# YIELD_MIN_UPTIME_SECONDS (it never ran an orchestrator) gets the ordinary backoff, so
# no exit status can make this loop spin.
RESTORE_YIELD_EXIT = 75
YIELD_MIN_UPTIME_SECONDS = 1.0


SAFE_MODE_SWITCH = "--safe-mode"
EXIT_WHEN_DISABLED_SWITCH = "--exit-when-disabled"
#: H573: a switched-off coordinator's exit status (scripts/coordinator.py
#: SERVICE_DISABLED_EXIT, inlined like RESTORE_YIELD_EXIT; a test pins the two equal).
SERVICE_DISABLED_EXIT = 125


def apply_safe_mode_switch(argv=None) -> bool:
    """H275: ``--safe-mode``, as on ``serve.py``, sets ``JARVIS_SAFE_MODE=1`` here; the
    coordinator inherits it with the rest of this environment, so the heartbeats, owner
    jobs and agents it runs on the hub's data root leave the owner's customizations out
    too (review-H275 F3). Inlined like the run-log default: this process starts even
    when the app package cannot be imported."""
    if SAFE_MODE_SWITCH in (sys.argv[1:] if argv is None else argv):
        os.environ.update({"JARVIS_SAFE_MODE": "1"})   # a write, not a read of the environment
        os.environ.pop("NERVA_SAFE_MODE", None)        # RB-2: the switch wins over either spelling
        return True
    return False


def _log_path() -> Path:
    # Deliberately inlined rather than imported from
    # agents.core.observability.runtime_log.default_log_path(): this supervisor
    # is a bare process babysitter that must start even when the app package
    # cannot be imported. Keep the default in sync with DEFAULT_LOG_PATH there.
    # The coordinator loads the .env files before it reads the path, so a path set only
    # in one of them is read here too, without loading (a loaded key would reach the
    # child as the process environment's): one run-log for both (review-H273f m3).
    value = os.environ.get("JARVIS_RUNTIME_LOG")
    if value is None:
        value = _file_run_log()
    return Path(value or "logs/runtime.jsonl")


def _file_run_log() -> str | None:
    """The run-log path a regular .env file names, read the way the hub reads it; None
    when none does, or the app package cannot be imported (keep the default)."""
    try:
        if str(_REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(_REPO_ROOT))
        from agents.core.env_provenance import hub_value

        return hub_value("JARVIS_RUNTIME_LOG") or None
    except Exception:  # noqa: BLE001  (the app package may not import: nothing to hand down)
        return None


def _append_supervisor_event(event: str, **fields) -> None:
    path = _log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"supervisor_event": event, "at": time.time(), **fields}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n")
    except OSError:
        pass  # the run-log is observability, never a reason to fail the supervisor


def _child_env() -> dict[str, str]:
    """The child's environment: this process's, with the run-log path this supervisor
    found in a regular .env file (the coordinator loads the .env files without
    overriding the process, so both write that one run-log: review-H273g m4). A path this
    process found nowhere is not handed down: the child then reads it where it can, a
    named-pipe .env included, and writes where the hub reads the cycles; only the
    supervisor's own respawn events stay in the default file (review-H273h m1)."""
    env = dict(os.environ)
    found = os.environ.get("JARVIS_RUNTIME_LOG") or _file_run_log()
    if found:
        env["JARVIS_RUNTIME_LOG"] = found
    try:        # RB-2: the coordinator keeps this process's note of which names were spelled NERVA_
        from agents.core.env_alias import hand_over

        hand_over(env)
    except Exception:  # noqa: BLE001  # nosec B110 - display-only; the app package may not import
        pass
    return env


def _spawn() -> subprocess.Popen:
    # Fixed argv (this interpreter + a repo-relative script path) — no shell,
    # no untrusted input; matches the repo's other internal subprocess seams.
    kwargs: dict = {"env": _child_env()}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen([sys.executable, _COORDINATOR], **kwargs)  # noqa: S603  # nosec B603


def _stop_child(proc: subprocess.Popen, signum: int | None = None) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        if signum == getattr(signal, "SIGBREAK", None):
            with contextlib.suppress(OSError):
                proc.send_signal(signal.CTRL_BREAK_EVENT)
                return
        subprocess.run(  # noqa: S603, S607  # nosec B603, B607
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    elif signum is not None:
        proc.send_signal(signum)
    else:
        proc.terminate()


#: The coordinator's exit status for a configuration it refuses (sysexits' EX_CONFIG;
#: ``agents.core.env_alias.CONFIG_REFUSED_EXIT``, inlined so this file stays importable
#: without the app package — a test pins the two equal).
CONFIG_REFUSED_EXIT = 78


def _accept_nerva_spellings() -> None:
    """RB-2: ``NERVA_<X>`` is the preferred spelling of ``JARVIS_<X>``. Importing the hub's
    core package folds it into this environment, which the coordinator inherits. When
    the app package cannot be imported this supervisor still runs, on the ``JARVIS_``
    names only (the coordinator it starts will not import either)."""
    try:
        if str(_REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(_REPO_ROOT))
        import agents.core  # noqa: F401
    except Exception:  # noqa: BLE001  # nosec B110 - documented fallback, nothing to report
        pass


def main() -> int:
    apply_safe_mode_switch()
    _accept_nerva_spellings()
    starting_delay = float(os.environ.get("JARVIS_RUNTIME_RESPAWN_DELAY", "1.0"))
    backoff = starting_delay
    stopping = False

    def _request_stop(signum, _frame) -> None:
        nonlocal stopping
        stopping = True
        _stop_child(child, signum)

    child = _spawn()
    started_at = time.monotonic()
    _append_supervisor_event("spawned", pid=child.pid)
    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _request_stop)

    try:
        while True:
            exit_code = child.wait()
            if stopping:
                _append_supervisor_event("stopped", pid=child.pid, exit_code=exit_code)
                return 0
            uptime = time.monotonic() - started_at
            if exit_code == SERVICE_DISABLED_EXIT:
                # H573: switched off is not a crash. Record "down" once and never respawn.
                _append_supervisor_event("disabled", pid=child.pid, exit_code=exit_code)
                print("runtime supervisor: the coordinator is switched off "
                      "(JARVIS_RUNTIME_COORDINATOR=0); it reads as down and is not respawned.",
                      file=sys.stderr)
                if EXIT_WHEN_DISABLED_SWITCH in sys.argv[1:]:
                    return SERVICE_DISABLED_EXIT
                while not stopping:
                    time.sleep(0.5)
                _append_supervisor_event("stopped", pid=child.pid, exit_code=exit_code)
                return 0
            if exit_code == CONFIG_REFUSED_EXIT:
                # RB-2: the coordinator refused its configuration (one variable set under
                # both spellings in the process environment) and said why on stderr.
                # That is not a crash: respawning repeats the refusal forever. Stop, once,
                # with the same status, so the service manager does not restart it either.
                _append_supervisor_event("config_refused", pid=child.pid, exit_code=exit_code)
                print("runtime supervisor: the coordinator refused its configuration (see its message "
                      "above); not respawning. Fix the configuration and start the service again.",
                      file=sys.stderr)
                return CONFIG_REFUSED_EXIT
            if exit_code == RESTORE_YIELD_EXIT and uptime >= YIELD_MIN_UPTIME_SECONDS:
                _append_supervisor_event("child_exited", pid=child.pid, exit_code=exit_code,
                                         restore_yield=True)
                backoff = starting_delay
            else:
                _append_supervisor_event("child_exited", pid=child.pid, exit_code=exit_code)
                if uptime >= BACKOFF_RESET_SECONDS:
                    backoff = starting_delay
                time.sleep(backoff)
                backoff = min(MAX_BACKOFF_SECONDS, backoff * 2)
            child = _spawn()
            started_at = time.monotonic()
            _append_supervisor_event("respawned", pid=child.pid)
    finally:
        _stop_child(child)


if __name__ == "__main__":
    raise SystemExit(main())
