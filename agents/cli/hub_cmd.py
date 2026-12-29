"""``nerva hub start | status | stop | restart``: the hub of the selected profile, on this computer (H042).

``python serve.py`` runs the hub in a terminal and Ctrl-C ends it. These run it in the
background, say what it is doing and end it in order, from any terminal:

* **start** runs this checkout's ``serve.py`` in a session of its own, its output in the data
  root's ``logs/hub.out.log``, and waits until it is ready. When it is not to be, the reason has a
  name (:data:`REASONS`; ``--json`` prints it for a program). It takes no address: the hub's own
  bind guard decides, as always.
* **status** reads the run record and the lock on the data root (``agents.core.hub_process``), so
  a hub that is still starting, is stopping or hangs is told from none. 0 ready, 3 none, 1 there is
  one and it is not ready, 5 it could not be told.
* **stop** asks the run to end: it finishes what it is answering, stops its channels, closes its
  stores and leaves with 0, on Linux, macOS and Windows alike. One that does not answer gets SIGTERM
  where there is such a thing. Only ``--force`` ends it without warning, and only when the process is
  certainly still that run.

A hub a service manager runs is started again by it: ``nerva service`` is for that one.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import subprocess  # nosec B404 - this interpreter and this checkout's serve.py, no shell
import sys
import time
from pathlib import Path

from agents.cli.profiles import valid_port
from agents.cli.service_install import typed
from agents.core import hub_process as hubs
from agents.core import lifecycle_ledger

EXIT_OK, EXIT_FAILED, EXIT_NO_HUB, EXIT_UNAVAILABLE = 0, 1, 3, 5
#: Why a start did not come up, by the status ``serve.py`` left with.
REASONS = {12: "port_in_use", 13: "port_denied", 78: "configuration_refused", 3: "startup_failed"}
START_SECONDS, STOP_SECONDS = 180.0, 45.0
#: A run that has not taken note of the request by then is told with a signal (POSIX).
UNHEARD_SECONDS = 3.0
LOG_NAME, LOG_BYTES = "hub.out.log", 5 * 1024 * 1024
#: Marks of whatever started this shell. They are about that process, not the hub started here.
_NOT_OURS = ("NERVA_SERVICE_WRAPPER", "NERVA_DESKTOP_SHELL_PID", "NOTIFY_SOCKET", "WATCHDOG_USEC", "WATCHDOG_PID",
             "SYSTEMD_EXEC_PID", "INVOCATION_ID", "JOURNAL_STREAM")
#: The results of a stop that leave no hub running.
GONE = ("stopped", "killed", "not_running")
_WORDS = {
    hubs.NOT_RUNNING: "no hub runs on this data folder", hubs.STARTING: "starting", hubs.READY: "ready",
    hubs.NOT_READY: "running, not ready yet", hubs.STOPPING: "stopping", hubs.NOT_ANSWERING: "running, but it does not answer",
    hubs.UNKNOWN: "a hub runs, and more could not be told",
}


def _root(ctx) -> Path:
    from agents.core.paths import data_root

    return data_root(ctx.environ)


def _repo() -> Path:
    return Path(__file__).resolve().parents[2]


def _typed(ctx, command: str) -> str:
    from agents.core.paths import profile_name

    return typed(profile_name(ctx.environ) or "", command)


def _plain(text: object, limit: int = 400) -> str:
    return "".join(ch if ch.isprintable() else " " for ch in str(text))[:limit]


def _tell(ns: argparse.Namespace, ctx, result: str, words: str, *, ok: bool = False, **more) -> int:
    """One answer: a sentence, or one JSON object with *result* as the word a program reads."""
    if ns.json:
        ctx.dump({"result": result, "reason": words, **more})
    elif ok:
        ctx.say(words)
    else:
        ctx.err.write(words + "\n")
    return EXIT_OK if ok else EXIT_FAILED


# ── status ────────────────────────────────────────────────────────────────────


def running_line(ctx) -> str | None:
    """The hub of this data folder in one line, or None when none runs (``nerva status``)."""
    hub = hubs.look(_root(ctx))
    if not hub.running:
        return None
    return (_WORDS[hub.state] + (f" at {hub.url}" if hub.url else "") + (f" (pid {hub.pid})" if hub.pid else "")
            + (f": {_plain(hub.detail)}" if hub.detail else "") + f". {_typed(ctx, 'hub stop')} ends it")


def _status(ns: argparse.Namespace, ctx) -> int:
    root = _root(ctx)
    hub = hubs.look(root)
    code = {hubs.READY: EXIT_OK, hubs.NOT_RUNNING: EXIT_NO_HUB, hubs.UNKNOWN: EXIT_UNAVAILABLE}.get(hub.state, EXIT_FAILED)
    if ns.json:
        ctx.dump({**hub.public(), "data_root": str(root)})
        return code
    ctx.say(f"hub: {_WORDS[hub.state]}" + (f" at {hub.url}" if hub.url else "") + (f" (pid {hub.pid})" if hub.pid else ""))
    if hub.detail:
        ctx.say(f"  {_plain(hub.detail)}")
    if hub.running and hub.since:
        ctx.say(f"  since:     {lifecycle_ledger.shown_time(hub.since)}")
    if hub.manager:
        ctx.say(f"  run by:    {hub.manager} ({_typed(ctx, 'service status')})")
    ctx.say(f"  data:      {root}")
    return code


# ── start ─────────────────────────────────────────────────────────────────────


def _environment(ctx, root: Path, port: int | None) -> dict[str, str]:
    from agents.core.env_alias import preferred_name
    from agents.core.paths import profile_name

    if profile_name(ctx.environ):      # a named profile's keys and settings come from its own .env
        from scripts.start_profile import profile_environment

        env = profile_environment(root)
    else:
        env = {key: value for key, value in ctx.environ.items() if key not in _NOT_OURS}
    if port is not None:
        env.pop(preferred_name("JARVIS_PORT") or "", None)
        env["JARVIS_PORT"] = str(port)
    return env


def _open_log(root: Path):
    """The console output of the hubs started here: appended to, the one before kept once."""
    folder = root / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / LOG_NAME
    if path.is_symlink():
        raise OSError(f"{path} is a link; remove it yourself first")
    with contextlib.suppress(OSError):
        if path.stat().st_size > LOG_BYTES:
            os.replace(path, path.with_suffix(".log.1"))
    return path, os.fdopen(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "ab")


def _spawn(argv: list[str], env: dict[str, str], log) -> subprocess.Popen:
    apart: dict = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
                   if os.name == "nt" else {"start_new_session": True})   # a closed terminal does not end it
    return subprocess.Popen(argv, cwd=_repo(), env=env, stdin=subprocess.DEVNULL, stdout=log,  # nosec B603
                            stderr=subprocess.STDOUT, close_fds=True, **apart)


def _tail(path: Path, start: int, lines: int = 8) -> list[str]:
    try:
        with open(path, "rb") as handle:
            handle.seek(max(start, path.stat().st_size - 8192))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    return [_plain(line, 300) for line in text.splitlines() if line.strip()][-lines:]


def _why(root: Path, began: float, code: int) -> str:
    """The name of a start that ended with *code*."""
    ended = next((run.get("ended") or {} for run in hubs.runs(root) if run["started_at"] >= began), {})
    if code == 1 and ended.get("kind") == lifecycle_ledger.BLOCKED:
        return "data_folder_in_use"
    return REASONS.get(code, "stopped" if code == 0 else "failed")


def start(ns: argparse.Namespace, ctx) -> int:
    from agents.core.paths import profile_name

    root = _root(ctx)
    hub = hubs.look(root)

    def answer(result: str, words: str, **more) -> int:
        return _tell(ns, ctx, result, words, data_root=str(root), **more)

    if hub.running:
        settled = hub.state in (hubs.READY, hubs.STARTING, hubs.NOT_READY)
        where = (f" at {hub.url}" if hub.url else "") + (f", pid {hub.pid}" if hub.pid else "")
        return answer("already_running", f"a hub runs on this data folder already ({_WORDS[hub.state]}{where}); nothing was started",
                      ok=settled, hub=hub.public())
    if not (_repo() / "serve.py").is_file():
        return answer("failed", f"{_repo()} has no serve.py; run nerva from the checkout you want to serve")
    if profile_name(ctx.environ) and not root.is_dir():      # its log's folder would make it exist
        name = root.name
        return answer("no_such_profile", f"the profile {name} does not exist; `nerva profile create {name}` makes it")
    env = _environment(ctx, root, ns.port)
    path, log = _open_log(root)
    with log:
        offset, began = path.stat().st_size, time.time()
        child = _spawn([sys.executable, str(_repo() / "serve.py"), *(["--safe-mode"] if ns.safe_mode else [])],
                       env, log)
    until = time.monotonic() + ns.timeout
    while time.monotonic() < until:
        code = child.poll()
        if code is not None:
            why = _why(root, began, code)
            said = _tail(path, offset)
            if not ns.json:
                for line in said:
                    ctx.err.write(f"  {line}\n")
            return answer(why, f"the hub did not start: {why.replace('_', ' ')} (exit status {code}). Its output is in {path}",
                          status=code, log=str(path), output=said)
        hub = hubs.look(root)
        if hub.state == hubs.READY and (hub.since or 0) >= began - 1:
            return answer("ready", f"the hub is ready at {hub.url} (pid {hub.pid}). {_typed(ctx, 'hub stop')} ends it; its output is in {path}",
                          ok=True, hub=hub.public(), log=str(path))
        time.sleep(0.2)
    return answer("starting", f"the hub is not ready after {ns.timeout:g} s ({_WORDS[hub.state]}: {_plain(hub.detail)}) and goes on. "
                  f"{_typed(ctx, 'hub status')} says when it is ready; its output is in {path}", hub=hub.public(), log=str(path))


# ── stop ──────────────────────────────────────────────────────────────────────


def _stop(root: Path, ctx, *, timeout: float, force: bool) -> tuple[str, str]:
    """End the hub of *root*: ``(result, words)``, where only ``stopped`` and ``not_running``
    say that none is left."""
    hub = hubs.look(root)
    if not hub.running:
        return "not_running", "no hub runs on this data folder; nothing to stop"
    if hub.run is None:
        return "unknown", f"{hub.detail}. Stop it the way it was started"
    if hub.manager in lifecycle_ledger.RESPAWNS_ALWAYS:
        return "managed", (f"this hub is run by its {hub.manager}, which starts it again however it ends. "
                           "Stop the container instead (docker compose stop)")
    if force and hub.manager:
        return "managed", (f"this hub is run by {hub.manager}, which starts it again when it is killed. "
                           f"Use {_typed(ctx, 'service stop')}")
    mine = hub.run["id"]
    if hub.state != hubs.STOPPING:
        hubs.ask_to_stop(root, hub)
    began, signalled = time.monotonic(), hub.state == hubs.STOPPING

    def gone() -> bool:
        nonlocal hub
        hub = hubs.look(root)
        # A process that ends lets go of its lock a moment after it is gone: then no run is found yet.
        return not hub.running or (hub.run is not None and hub.run["id"] != mine)

    def over(result: str, words: str) -> tuple[str, str]:
        if hub.running:
            return "started_again", f"{words}. Another hub runs on this data folder now (pid {hub.pid}): it was started again meanwhile"
        return result, words

    while time.monotonic() - began < timeout:
        if gone():
            return over("stopped", f"the hub (pid {_pid(root, mine)}) has stopped: {_ending(root, mine)}")
        # A manager may take a signal for a crash, and starts the hub again: it is only asked.
        if not signalled and not hub.manager and hub.state != hubs.STOPPING and time.monotonic() - began >= UNHEARD_SECONDS:
            signalled = True
            hubs.signal_run(hub)
        time.sleep(0.2)
    if not force:
        manager = f" {_typed(ctx, 'service stop')} ends it through its service manager." if hub.manager else (
            f" {_typed(ctx, 'hub stop --force')} ends it without waiting; what it is doing right now is cut off.")
        return "still_running", f"the hub (pid {hub.pid}) is still {_WORDS[hub.state]} after {timeout:g} s.{manager}"
    if not hubs.signal_run(hub, kill=True):
        return "still_running", (f"pid {hub.pid} was not killed: it is not certain that it is still the hub, or it belongs to "
                                 "another user. End it yourself")
    began = time.monotonic()
    while time.monotonic() - began < 10:
        if gone():
            return over("killed", f"the hub (pid {_pid(root, mine)}) did not stop in {timeout:g} s and was killed")
        time.sleep(0.1)
    return "still_running", f"pid {hub.pid} was killed and is still there"


def _run(root: Path, run_id: str) -> dict:
    return next((run for run in hubs.runs(root) if run["id"] == run_id), {})


def _pid(root: Path, run_id: str) -> object:
    return _run(root, run_id).get("pid", "?")


def _ending(root: Path, run_id: str) -> str:
    return _plain((_run(root, run_id).get("ended") or {}).get("detail") or "it left no reason", 200)


def _stopped(root: Path, ns: argparse.Namespace, ctx, timeout: float) -> tuple[str, str]:
    try:
        return _stop(root, ctx, timeout=timeout, force=ns.force)
    except PermissionError:
        return "not_allowed", ("this hub belongs to another user of this computer; stop it as that user, or "
                               "through its service manager (sudo systemctl stop jarvis-hub)")


def stop(ns: argparse.Namespace, ctx) -> int:
    root = _root(ctx)
    before = hubs.look(root)
    result, words = _stopped(root, ns, ctx, ns.timeout)
    if result == "stopped" and before.manager:
        words += f". {before.manager} runs it again when the service is started ({_typed(ctx, 'service start')})"
    return _tell(ns, ctx, result, words, ok=result in GONE, pid=before.pid, data_root=str(root))


def _restart(ns: argparse.Namespace, ctx) -> int:
    """Stop, then start on the port it ran on. One a service manager runs is left to it."""
    root = _root(ctx)
    hub = hubs.look(root)
    if hub.manager:
        return _tell(ns, ctx, "managed", f"this hub is run by {hub.manager}: {_typed(ctx, 'service restart')} restarts it there")
    if hub.running:
        result, words = _stopped(root, ns, ctx, STOP_SECONDS)
        if result not in GONE:
            return _tell(ns, ctx, result, f"{words} No other hub was started.")
        if not ns.json:
            ctx.say(words)
    ns.port = ns.port if ns.port is not None else hub.port
    return start(ns, ctx)


# ── the verb ──────────────────────────────────────────────────────────────────


def _seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        seconds = 0.0
    if not 1 <= seconds <= 3600:
        raise argparse.ArgumentTypeError("a number of seconds from 1 to 3600")
    return seconds


def register(verbs) -> None:
    hub = verbs.add_parser("hub", help="start, check and stop the hub on this computer, in the background (offline)")
    actions = hub.add_subparsers(dest="action", required=True)
    begin = actions.add_parser("start", help="run the hub in the background and wait until it is ready")
    status = actions.add_parser("status", help="starting, ready, stopping, hanging or not running (0 ready, 3 none)")
    end = actions.add_parser("stop", help="let the hub finish what it is answering, then end it")
    again = actions.add_parser("restart", help="stop it, then start it on the port it ran on")
    for parser in (begin, status, end, again):
        parser.add_argument("--json", action="store_true", help="one JSON object, for a program")
    for parser in (begin, again):
        parser.add_argument("--port", type=valid_port, help="listen on this port (default: JARVIS_PORT, else 8080)")
        parser.add_argument("--safe-mode", action="store_true", help="start without your customizations")
        parser.add_argument("--timeout", type=_seconds, default=START_SECONDS, metavar="SECONDS",
                            help=f"how long to wait until it is ready (default {START_SECONDS:g})")
    end.add_argument("--timeout", type=_seconds, default=STOP_SECONDS, metavar="SECONDS",
                     help=f"how long to wait for its end (default {STOP_SECONDS:g})")
    for parser in (end, again):
        parser.add_argument("--force", action="store_true", help="kill it when it has not stopped by then")


def run(ns: argparse.Namespace, ctx) -> int:
    try:
        return {"start": start, "status": _status, "stop": stop, "restart": _restart}[ns.action](ns, ctx)
    except (OSError, RuntimeError, ValueError) as exc:
        ctx.err.write(f"nerva hub: {_plain(exc)}\n")
        return EXIT_FAILED


__all__ = ["register", "run", "start", "stop"]
