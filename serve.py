"""
serve.py — Launch Cabinet Beta web UI with full feature stack.
Detects dependencies and starts the FastAPI server.
"""

import errno
import os
import socket
import sys
import warnings
from pathlib import Path

# A frozen sys.executable is this launcher, not a Python interpreter. Dispatch
# resource-contained parsing before dependency probes, stores, restores or the hub.
if __name__ == "__main__" and sys.argv[1:2] == ["--nerva-workspace-extract-worker"]:
    from agents.core.workspace.extract_process import _worker

    _worker(sys.argv[2:])
    raise SystemExit(0)

if __name__ == "__main__" and sys.argv[1:2] == ["--nerva-profile-import-worker"]:
    from agents.core.profile_bundle_import import worker_main

    raise SystemExit(worker_main())

# H332: the same for the process that scores a skill package.
if __name__ == "__main__" and sys.argv[1:2] == ["--nerva-skill-scan-worker"]:
    from agents.core.skills.package_scan import _worker as _score_skill_package

    _score_skill_package()
    raise SystemExit(0)

# H055: the same for the process that holds a language server in a container on Windows.
if __name__ == "__main__" and sys.argv[1:2] == ["--nerva-windows-box"]:
    from agents.core.codeintel.lsp.windows_box import main as _in_a_box

    os._exit(_in_a_box("".join(sys.argv[2:3])))

# H222: the same for the small window that says a microphone is open.
if __name__ == "__main__" and sys.argv[1:2] == ["--nerva-mic-cue"]:
    from agents.core.voice.cue_window import main as _show_mic_cue

    os._exit(_show_mic_cue(told="".join(sys.argv[2:3])))

sys.path.insert(0, str(Path(__file__).parent / "agents"))

SAFE_MODE_SWITCH = "--safe-mode"
#: H695: the way out of a damaged install, which works while the hub cannot start.
REPAIR_HINT = ("Run UPDATE.bat, or: python scripts\\update_repair.py" if os.name == "nt" else
               "Run: python3 scripts/update_repair.py")


def _first_party_import_name(exc: ImportError) -> str | None:
    """Return the missing first-party module, never a transitive third-party name."""
    name = getattr(exc, "name", None)
    if isinstance(name, str) and (name == "agents" or name.startswith("agents.")):
        return name
    return None


def _report_first_party_import(exc: ImportError) -> None:
    """Add context without hiding the original exception or claiming a definite cause."""
    module = _first_party_import_name(exc)
    if module is None:
        return
    print(
        f"Nerva: first-party startup import failed: {module}: {exc}. This may indicate "
        "a mismatched or incomplete install, or a code defect. Check that the checkout "
        f"and Python environment match; `nerva doctor` checks the environment and locks. {REPAIR_HINT} --files "
        "puts back files that are cut short or missing. "
        "The traceback below contains the original error.",
        file=sys.stderr,
    )


def _name_damaged_file(shown):
    """H695: a file git or a crash cut short does not parse. Say which one and what puts it back,
    before the traceback; an error in anything else is shown as it is."""
    def show(kind, exc, trace) -> None:
        name = getattr(exc, "filename", None) if isinstance(exc, SyntaxError) else None
        try:
            ours = bool(name) and Path(name).resolve().is_relative_to(Path(__file__).resolve().parent)
        except (OSError, ValueError):
            ours = False
        if ours:
            print(f"Nerva: {name} cannot be read as code (line {exc.lineno}). If you did not edit it, an update "
                  f"was cut off there. {REPAIR_HINT} --files puts back files that are cut short or missing.",
                  file=sys.stderr)
        shown(kind, exc, trace)
    return show


if __name__ == "__main__":
    sys.excepthook = _name_damaged_file(sys.excepthook)


def apply_safe_mode_switch(argv=None) -> bool:
    """H275: ``python serve.py --safe-mode`` boots with every owner customization left
    out (agents/core/safe_mode.py). It sets ``JARVIS_SAFE_MODE=1`` here, before the
    hub is imported, so every loader sees it; the variable itself works the same way."""
    if SAFE_MODE_SWITCH in (sys.argv[1:] if argv is None else argv):
        os.environ.update({"JARVIS_SAFE_MODE": "1"})   # a write, not a read of the environment
        os.environ.pop("NERVA_SAFE_MODE", None)        # RB-2: the switch wins over either spelling
        return True
    return False


apply_safe_mode_switch()


def keep_run_record():
    """H082: open this run's record, say how the last one ended, and stop here when this
    start is one more turn of a crash cycle (``agents.core.lifecycle_ledger``). It comes
    before the dependency check and every import that can fail, so those endings are kept
    too. Returns the ledger, or None when the install is too broken to import it: the next
    import names what is missing."""
    try:
        from agents.core import lifecycle_ledger as ledger
    except ImportError:
        return None
    found = ledger.begin()
    if found.previous:
        print(f"Nerva: the previous run {found.previous}", file=sys.stderr)
    if not found.refused:
        ledger.install_hooks()
        if found.wait_s:
            print(f"Nerva: the last starts ended abnormally, so this one waits {found.wait_s:g} s before it "
                  "goes on", file=sys.stderr, flush=True)
            ledger.wait_before_going_on(found.wait_s)
        return ledger
    print(f"Nerva: the last {len(found.cycle)} starts all ended abnormally, so this one stops here "
          "instead of crashing again:", file=sys.stderr)
    for line in found.cycle:
        print(f"  - {line}", file=sys.stderr)
    print("Nothing was deleted, and approved work that had not started waits in its queue. `nerva doctor` checks the install "
          "and `python serve.py --safe-mode` starts without your customizations. The next start is let "
          "through.", file=sys.stderr, flush=True)
    ledger.ended(ledger.HELD, f"did not start: the {len(found.cycle)} runs before it all ended abnormally")
    if found.holds:
        _hold()
    # 78: the systemd and NSSM units do not start the hub again on it. launchd only has "0".
    raise SystemExit(0 if found.manager == "launchd" else 78)


def _hold() -> None:
    """In a container every exit is answered by another start: stay, serving nothing (its
    health check fails), until the container is stopped or restarted."""
    import signal
    import time

    for signum in (signal.SIGTERM, signal.SIGINT):   # no Event: a handler that sets one can deadlock
        signal.signal(signum, lambda *_args: sys.exit(0))
    print("Staying stopped: restart the container to try again.", file=sys.stderr, flush=True)
    while True:
        time.sleep(3600)


LEDGER = keep_run_record() if __name__ == "__main__" else None

import importlib.util

# Dependency availability probes (find_spec checks without importing the module).
missing = [pkg for mod, pkg in (
    ("yaml", "pyyaml"), ("httpx", "httpx"), ("fastapi", "fastapi"),
    ("uvicorn", "uvicorn"),
    # cryptography.fernet is hard-imported at boot via agents/core/plugins/oauth.py;
    # probe it here so a missing dep gives the friendly hint, not an opaque crash.
    ("cryptography", "cryptography"),
) if importlib.util.find_spec(mod) is None]

if importlib.util.find_spec("numpy") is None:
    warnings.warn("numpy not installed — vector store will be slower")

# H010 review r2: an image a self-restart exec'd is still in systemd's reload state with the
# watchdog armed; keep it fed from here (before the app's slow imports) until READY=1.
if not missing:   # it needs uvicorn, and a start without its packages ends below (H695)
    try:
        from agents.core.sd_notify import continue_restart_keepalive  # noqa: E402
    except ImportError as exc:
        _report_first_party_import(exc)
        raise

    continue_restart_keepalive()

# H689: a refused JARVIS_PROFILE stops the start here, named, before the hub is imported
# (its stores open under the data root at import, and data_root() refuses the name).
try:
    from agents.core.paths import data_root as _data_root  # noqa: E402
    from agents.core.paths import profile_error  # noqa: E402
except ImportError as exc:
    _report_first_party_import(exc)
    raise

_profile_refusal = profile_error()
if not _profile_refusal:
    try:
        _data_root()
    except RuntimeError as exc:   # a deleted, renamed or linked profile (H250)
        _profile_refusal = str(exc)

if _profile_refusal:
    # H089: a refused profile name is a permanent configuration failure (78): the service
    # units do not restart on it — no restart can rename the profile.
    try:
        from agents.core.boot_refusal import exit_status as _refusal_status  # noqa: E402
        from agents.core.env_alias import ConfigurationRefused  # noqa: E402
    except ImportError as exc:
        _report_first_party_import(exc)
        raise

    print(_profile_refusal, file=sys.stderr)
    # H082: no record of this one: a refused or retired profile has no data root to keep it in.
    sys.exit(_refusal_status(ConfigurationRefused(_profile_refusal, permanent=True)))


#: H010 (Windows): the env var a hub sets for the successor it spawns — its own pid. The
#: successor waits for that pid to be gone before it applies a staged restore: until the
#: predecessor exits it still holds the stores' SQLite files (and hub.lock names its pid).
RESTART_PREDECESSOR_ENV = "NERVA_RESTART_PREDECESSOR"
PREDECESSOR_WAIT_DEFAULT = 60.0


def wait_for_predecessor(environ=None, *, alive=None, timeout=None, poll=0.2, sleep=None) -> bool:
    """Block until the hub that spawned this one (``RESTART_PREDECESSOR_ENV``) has exited,
    at most ``JARVIS_RESTART_PREDECESSOR_WAIT_SECONDS`` (default 60). The variable is
    removed so a later restart of this hub does not inherit it. True when there is no
    predecessor or it is gone; False when it outlived the wait (the apply then defers,
    recorded, because hub.lock still names a live pid)."""
    import time

    env = os.environ if environ is None else environ
    raw = env.pop(RESTART_PREDECESSOR_ENV, "")
    if not raw.isdigit() or int(raw) <= 0 or int(raw) == os.getpid():
        return True
    if alive is None:
        from agents.core.install_identity import _pid_alive as alive
    if timeout is None:
        try:
            timeout = max(0.0, float(env.get("JARVIS_RESTART_PREDECESSOR_WAIT_SECONDS", "")
                                     or PREDECESSOR_WAIT_DEFAULT))
        except ValueError:
            timeout = PREDECESSOR_WAIT_DEFAULT
    sleep = sleep or time.sleep
    pid, waited = int(raw), 0.0
    while alive(pid):
        if waited >= timeout:
            print(f"The hub this one replaces (pid {pid}) is still running after {timeout:g}s",
                  file=sys.stderr)
            return False
        sleep(poll)
        waited += poll
    return True


try:
    wait_for_predecessor()
except ImportError as exc:
    _report_first_party_import(exc)
    raise


def apply_staged_restore():
    """H010: apply an in-place restore staged by an approved ``backup.restore`` (or left
    by an offline ``nerva backup restore`` another process deferred), before ``agents.web``
    is imported and its lifespan builds the orchestrator — the hub's stores would hold the
    DBs open, and a restore under them would be written over. It waits for the
    jarvis-runtime coordinator to release the root (it does once it sees the stage), defers
    while another hub holds it, discards an expired stage, and reports a restore an earlier
    boot was killed in the middle of. Under systemd the watchdog and the timeout are fed
    while it runs. Nothing staged: a no-op that loads nothing. Returns the outcome."""
    from agents.core import backup

    if not backup.boot_restore_due():
        return None
    from agents.core.env_provenance import load_hub_env
    from agents.core.sd_notify import keepalive

    try:
        load_hub_env()   # an encrypted archive's key may live in .env (main() loads it anyway)
    except SystemExit as stopped:    # a refused configuration: the same way out as main()'s load
        if not hasattr(stopped, "exit_status"):
            raise
        _leave_refused(stopped)
    with keepalive("applying a staged restore"):
        result = backup.apply_pending_restore()
    if result is None:
        return None
    if result["status"] == "restored":
        print(f"Restored backup {result['name']} in place"
              + ("" if result.get("ok") else f" — the drill found a problem: {result.get('problem')}")
              + f" (rollback point: {result.get('rollback')})")
        for note in (backup.left_out_note(result), backup.made_since_note(result, sys.stdout)):
            if note:
                print(f"  {note}")
    elif result["status"] == "deferred":
        print(f"Staged restore of {result['name']} deferred: {result['reason']} "
              f"(recorded in backups/last-restore.json)")
    elif result["status"] == "cancelled":
        print(f"Staged restore of {result['name']} was cancelled before it was applied")
    elif result["status"] == "interrupted":
        print(f"Staged restore of {result['name']} was INTERRUPTED partway at an earlier boot: "
              f"the data root may be half-restored. Rollback point: {result.get('rollback')} "
              f"(details in backups/last-restore.json)", file=sys.stderr)
    else:
        print(f"Staged restore of {result['name']} FAILED ({result.get('reason')}); details in "
              f"backups/last-restore.json"
              + (f", rollback point: {result['rollback']}" if result.get("rollback") else ""),
              file=sys.stderr)
    return result


def _leave_refused(refused) -> None:
    """RB-2/H089: a refused configuration ends the start with 78 when it is permanent — a
    boot guard's refusal, one variable under both spellings in the process environment —
    so the service units do not restart on it. A refusal that comes from a .env file is
    retried once (the file may have been caught mid-save) and is permanent when the next
    start is refused the same way (``agents.core.boot_refusal``)."""
    from agents.core.boot_refusal import exit_status

    print(refused, file=sys.stderr)
    status = exit_status(refused)
    if LEDGER:   # the reason stays in the log: a refusal quotes the owner's settings
        LEDGER.ended(LEDGER.REFUSED, "the configuration was refused; the log says why", status=status)
    raise SystemExit(status) from None


def update_boot_guard() -> bool:
    """H624: count the boots of an update that has not been verified yet; when the new code
    has failed to start too many times, move the checkout back to the previous commit (and
    stage the pre-update backup when a migration may have run) before anything else loads.
    POSIX re-executes so only the previous code runs; elsewhere the next start does.

    The guard is code of the release being checked: when its module does not even import,
    :func:`_update_guard_fallback` still counts the boots with the standard library and moves
    the checkout back with plain git (see AUTO_ROLLBACK_LIMITS in hub_update_apply)."""
    try:
        from agents.core import hub_update_apply

        with _kept_alive("putting an update right"):
            moved = hub_update_apply.boot_guard(tuple(missing))
    except SystemExit:           # another process moves these files: no crash of this hub, so no crash cycle
        if LEDGER:
            LEDGER.ended(LEDGER.BLOCKED, "another process was updating this install", status=1)
        raise
    except Exception as exc:  # noqa: BLE001 — the new code is broken: fall back, never crash here
        moved = _update_guard_fallback(exc)
    if not moved:
        return False
    print("Nerva: the update did not go through; rolled back to the previous commit", file=sys.stderr)
    if LEDGER:
        LEDGER.ended(LEDGER.RESTART, "rolled the update back to the previous commit")
    if os.name != "nt":
        os.execv(sys.executable, list(sys.orig_argv))  # nosec B606 - this process's own argv
    # H695: this process has loaded part of the code that is gone. Windows has no exec that keeps
    # the process its console or service waits for, so this one stays and passes the end on.
    raise SystemExit(_run_previous_code())


def _kept_alive(what: str):
    """systemd's start timeout and watchdog are fed while packages are installed again. Without
    the module (a damaged release, a missing package) the work goes on unfed: what a timeout cuts
    off, the next start takes up."""
    import contextlib

    try:
        from agents.core.sd_notify import keepalive

        return keepalive(what)
    except Exception:  # noqa: BLE001
        return contextlib.nullcontext()


def _run_previous_code() -> int:
    import subprocess  # nosec B404 - this process's own command line, nothing from a request

    child = subprocess.Popen([sys.executable, *list(sys.orig_argv)[1:]])  # nosec B603
    while True:
        try:
            return child.wait()
        except KeyboardInterrupt:      # Ctrl-C reaches the child too, and it ends in order
            continue


def _mend_cut_off_update() -> bool:
    """H695: an update cut off while git wrote the files leaves modules that do not import, and
    the ones that would put it right are among them. ``scripts/update_repair.py`` loads alone and
    puts the files back; the code that is back then finishes the rest. At most three times, and
    not while a stop is engaged (H084)."""
    import json

    try:
        spec = importlib.util.spec_from_file_location(
            "_nerva_update_repair", Path(__file__).resolve().parent / "scripts" / "update_repair.py")
        repair = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(repair)
        path = repair.record_path()
        record = json.loads(path.read_text(encoding="utf-8"))
        tries = int(record.get("mended") or 0)
        if record.get("phase") not in repair.CUT_OFF.get(str(record.get("kind")), ()) or tries >= 3 or _fallback_stop():
            return False
        record["mended"] = tries + 1
        tmp = path.with_name(f".{path.name}.tries")
        tmp.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)          # the record is the only way back: never half written
        said = repair.mend_checkout(path=path, say=lambda line: print(
            f"Nerva: an update was cut off. {line}", file=sys.stderr))
    except FileNotFoundError:
        return False
    except Exception as exc:  # noqa: BLE001 — the start goes on, and its own error says what is wrong
        print(f"Nerva: an update that was cut off could not be put right ({type(exc).__name__}). "
              f"{REPAIR_HINT}", file=sys.stderr)
        return False
    if said:
        print(f"Nerva: an update was {said}", file=sys.stderr)
    return said is not None


def _report_missing() -> None:
    """Name the damaged step and what puts it right, and leave (H695)."""
    print(f"Missing dependencies: {', '.join(missing)}")
    print("Damaged step: the packages of this Python environment "
          f"({sys.prefix if sys.prefix != sys.base_prefix else 'not the .venv of this install'}).")
    print(f"{REPAIR_HINT} It installs the pinned packages again; your data is not touched.")
    if LEDGER:
        LEDGER.ended(LEDGER.EXIT, f"missing dependencies: {', '.join(missing)}", status=1)
    sys.exit(1)


def _fallback_stop() -> "str | None":
    """H084: which stop holds the fallback's rollback, or None. The rule of
    ``hub_update.restart_halt``, with the standard library and ``agents.core.paths`` only
    (the modules of the release that does not start are not trusted to load): a stop that
    cannot be read counts as engaged."""
    import json

    from agents.core import paths

    try:
        root = paths.install_root()
        profiles = paths.profiles_root(root)
        homes = [root, *(profiles.iterdir() if profiles.is_dir() else ())]
        if any((home / "ESTOP").exists() for home in homes):
            return "estop_engaged"
    except Exception:  # noqa: BLE001 — a stop that cannot be read counts as engaged
        return "estop_engaged"
    try:
        halts = json.loads((paths.data_root() / "kill_switch.json").read_bytes().decode("utf-8"))
    except FileNotFoundError:
        return None
    except Exception:  # noqa: BLE001 — as above
        return "kill_switch_engaged"
    return "kill_switch_engaged" if not isinstance(halts, dict) or "global" in halts or "owner" in halts else None


def _update_guard_fallback(exc: BaseException) -> bool:
    """The update's boot guard could not load: count this boot in the receipt with the
    standard library only, and past JARVIS_UPDATE_MAX_BOOTS (default 3) run ``git reset
    --keep <from>`` (fixed argv, hooks and fsmonitor off). No data restore and no dependency
    reinstall happen here; the receipt says so and names what to run. While a stop is engaged
    (:func:`_fallback_stop`) the checkout is not moved; the first start after it is lifted does."""
    import json
    import re
    import subprocess  # nosec B404 - fixed argv, no shell

    if _mend_cut_off_update():
        return True
    try:
        from agents.core.paths import data_root

        path = data_root() / "update" / "current.json"
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — no receipt (or no paths module): nothing to guard
        return False
    if not isinstance(receipt, dict) or receipt.get("kind") != "update" \
            or receipt.get("phase") not in ("restarting", "verifying"):
        return False
    receipt["boots"] = int(receipt.get("boots") or 0) + 1
    log = receipt.setdefault("log", [])
    log.append(f"boot guard unavailable ({type(exc).__name__}): boot {receipt['boots']} counted by serve.py")
    try:
        # Standard library only (this runs when the guard module cannot import). A NERVA_
        # spelling is already moved onto JARVIS_ when the agents package loads (RB-2).
        env = os.environ
        limit = max(1, int(env.get("JARVIS_UPDATE_MAX_BOOTS") or 3))
    except ValueError:
        limit = 3
    moved = False
    src = str(receipt.get("from") or "")
    due = receipt["boots"] > limit and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", src) is not None
    held = _fallback_stop() if due else None
    if held:
        if receipt.get("rollback_held") != held:
            log.append(f"automatic rollback held ({held})")
        receipt["rollback_held"] = held
    elif due:
        receipt.pop("rollback_held", None)
        done = subprocess.run(  # nosec B603 B607 - fixed argv
            ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "reset", "--keep", src],
            cwd=str(Path(__file__).resolve().parent), capture_output=True, text=True, timeout=120, check=False,
            env={"PATH": env.get("PATH", os.defpath), "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
        moved = done.returncode == 0
        log.append(f"git reset --keep {src[:12]}: {'ok' if moved else done.stderr.strip()[-200:]}")
        if moved:
            receipt["phase"] = "rolled_back_restarting"
            receipt["rollback_reason"] = "the updated hub could not load its update guard"
            receipt["dependencies_restored"] = False if receipt.get("dependencies_changed") else None
            if receipt.get("migrations"):
                receipt["data_restored"] = False
            receipt["action_needed"] = ("rolled back by serve.py without the update module: reinstall "
                                        "requirements-beta.lock if it changed and restore the pre-update "
                                        f"backup {receipt.get('backup')} if a migration ran")
    tmp = path.with_name(f".{path.name}.fallback")
    tmp.write_text(json.dumps(receipt, indent=2, sort_keys=True, default=str), encoding="utf-8")
    os.replace(tmp, path)
    print(f"Nerva: the update guard did not load ({exc!r}); boot {receipt['boots']} of an unverified "
          "update" + (f" — its rollback is held ({held}: the emergency stop or the kill switch)" if held else "")
          + (" — moved back to the previous commit" if moved else
                      f"; if Nerva keeps failing, stop it and run `git reset --keep {src}` in the checkout"),
          file=sys.stderr)
    return moved


update_boot_guard()
if missing:   # H695: after the guard, which may put back the packages an update took away
    _report_missing()
try:
    apply_staged_restore()
except ImportError as exc:
    _report_first_party_import(exc)
    raise
if LEDGER:   # after the restore, which must not find a file open under the data root
    LEDGER.watch_faults()

# O26-P0.6 (F6): the boot guards moved to agents/core/boot_guards.py so the
# raw-uvicorn entry (`python -m uvicorn agents.web:app`) enforces the same
# posture via the app lifespan. Re-exported here — serve.py stays the
# canonical entry and existing imports keep working.
try:
    from agents.core.boot_guards import (  # noqa: E402,F401
        assert_hardened_posture,
        assert_parseable_posture_flags,
        assert_safe_bind,
    )
    from agents.core.env_config import env_int, env_str  # noqa: E402  (O26-P2.1: was a local _env_int)
    from agents.web import app
except ImportError as exc:
    _report_first_party_import(exc)
    raise


def server_config():
    """Build the uvicorn config from the environment (H23.11).

    Factored out of ``main()`` so it is unit-testable without binding a socket.
    Defaults match the historical ``uvicorn.run(host=127.0.0.1, port=8080)`` call,
    so behaviour is unchanged unless an env var is set:

      JARVIS_HOST              bind host          (default 127.0.0.1 — loopback)
      JARVIS_PORT              bind port          (default 8080)
      JARVIS_LOG_LEVEL         uvicorn log level  (default info)
      JARVIS_SHUTDOWN_TIMEOUT  graceful-drain seconds for in-flight requests on
                               SIGTERM/SIGINT before they're cancelled (default 10)

    A bounded ``timeout_graceful_shutdown`` is the productionization win: uvicorn
    already installs SIGINT/SIGTERM handlers and runs the FastAPI lifespan teardown
    (channels stopped, pooled clients closed) — here we cap how long a slow in-flight
    request may delay that shutdown so a `systemctl stop` / container SIGTERM can't
    hang indefinitely.

    ``proxy_headers=False`` (H691): uvicorn's own proxy-header layer would rewrite the
    client address and scheme from ``X-Forwarded-For`` / ``X-Forwarded-Proto`` for
    every peer in its ``forwarded_allow_ips`` (loopback by default, anything via
    ``FORWARDED_ALLOW_IPS``) before the app consults ``JARVIS_TRUSTED_PROXIES`` — a
    second trust set nobody validates or logs. Off, the app sees the real socket
    peer and ``agents/core/proxy_trust.py`` is the one place that decides whose
    forwarding headers count. The choice is noted so the boot announce can say it.
    """
    import uvicorn

    from agents.core.proxy_trust import note_server_proxy_layer

    config = uvicorn.Config(
        app,
        host=env_str("JARVIS_HOST", "127.0.0.1"),
        port=env_int("JARVIS_PORT", 8080),
        log_level=env_str("JARVIS_LOG_LEVEL", "info"),
        timeout_graceful_shutdown=env_int("JARVIS_SHUTDOWN_TIMEOUT", 10),
        proxy_headers=False,
    )
    note_server_proxy_layer(
        proxy_headers=config.proxy_headers, forwarded_allow_ips=config.forwarded_allow_ips,
    )
    return config


#: Exit codes for the pre-bind port probe (H042). Deliberately distinct from
#: uvicorn's own ``STARTUP_FAILURE`` (3), which it uses for *every* startup
#: failure — so today "the port is taken" and "the lifespan blew up" are the
#: same exit code to a supervisor or a script.
EXIT_PORT_IN_USE = 12
EXIT_PORT_DENIED = 13


def probe_bind(host: str, port: int) -> None:
    """Name the cause when the configured port cannot be bound (H042).

    A **diagnostic, not a lock**. It binds and immediately closes a socket on the
    address uvicorn is about to bind, purely so the owner gets a sentence instead
    of uvicorn's bare ``[Errno 98] address already in use`` followed by exit 3.
    Nothing is reserved between this probe and the real bind, so the race is real
    and deliberate: if something grabs the port in that window, uvicorn fails
    exactly as it does today. The probe only ever *adds* an explanation — it must
    never turn a boot that would have worked into a refusal.

    That guarantee is why the socket mirrors asyncio's own flags instead of
    stricter ones. ``uvicorn.Server.startup`` binds through
    ``loop.create_server(host=..., port=...)``, and asyncio sets **two** flags
    there. Both are mirrored, because either one missing makes the probe stricter
    than the bind it is predicting:

    * ``SO_REUSEADDR`` on POSIX only (``reuse_address = os.name == "posix"``).
      Without it a port still holding a TIME_WAIT connection from the instance the
      owner just Ctrl-C'd refuses a plain bind but accepts uvicorn's, so the probe
      would block a restart that actually works. On Windows asyncio sets no reuse
      flag and neither do we — there ``SO_REUSEADDR`` means "bind over whoever
      holds it", which would make the probe report a busy port as free.
    * ``IPV6_V6ONLY`` on every AF_INET6 socket (``base_events.py``: guarded by
      ``_HAS_IPv6 and af == AF_INET6 and hasattr(socket, "IPPROTO_IPV6")``, which
      is the guard reproduced below). This one was missing and adversarial review
      caught it. On Linux with the default ``net.ipv6.bindv6only=0`` a probe
      without it is a *dual-stack* bind: with anything IPv4-only already holding
      ``0.0.0.0:<port>``, ``JARVIS_HOST=::`` made the probe see EADDRINUSE and exit
      12, while uvicorn — which sets the flag — binds ``[::]:<port>`` beside the
      IPv4 listener and serves. Exactly the "turn a boot that would have worked
      into a refusal" this docstring forbids, and EADDRINUSE is the one arm that
      exits rather than being swallowed, so the safety net below did not cover it.

    (Read against uvicorn 0.52.4 + CPython 3.12. The POSIX reuse half is *executed*
    here — `test_probe_bind_does_not_block_a_restart_over_time_wait` reproduces the
    TIME_WAIT state and watches the probe stay silent. The Windows half is read off
    asyncio's ``reuse_address = os.name == "posix"`` line and has never been run:
    this is Linux, and that test skips off POSIX. The V6ONLY half is pinned by
    asserting the flag is set on the socket, which runs everywhere; the dual-stack
    *conflict* it prevents needs a working IPv6 stack and skips without one — it
    has not been executed on this box, which has none.)

    ``EACCES`` is the one arm that names a *cause* rather than a symptom, so it is
    the one arm that can be wrong about it. ``bind()`` returns EACCES for plenty of
    reasons that are not the sub-1024 privilege rule — a Hyper-V/WSL/winnat
    excluded port range on Windows (``WSAEACCES``, and those blocks routinely cover
    8080, our default), an SELinux ``name_bind`` denial on Linux. Blaming the 1024
    floor for a port that is already above it hands the owner a false diagnosis and
    an impossible remedy, which is worse than uvicorn's cause-free "permission
    denied". So the privileged-port sentence is only printed below 1024; at or
    above it we name the symptom and the plausible remedies instead.

    Any ``OSError`` we do not recognise is swallowed for the same reason: an
    unexpected probe failure must not become a boot failure — uvicorn's own bind
    stays the authority on those. **The constructor is inside the guarded region
    too**, not just the bind: ``JARVIS_HOST=::1`` on a box with no IPv6 stack
    raises ``EAFNOSUPPORT`` from ``socket.socket()`` itself, and letting that
    escape would replace uvicorn's clean one-line error + exit 3 with a traceback
    pointing at this helper + exit 1 — the exact ergonomics failure H042 exists to
    remove, inflicted by the fix for it.
    """
    if port == 0:
        return  # "pick any free port" — there is nothing to conflict with
    # An IPv6 literal carries a colon; everything else is probed as AF_INET. That
    # is *one* family, while uvicorn binds every address getaddrinfo returns for
    # the host — so a dual-stack name like "localhost" is probed on v4 only and can
    # miss a conflict held on the v6 address. That miss is in the silent direction
    # (uvicorn then reports it exactly as it does today), which is the only
    # direction this probe is allowed to be wrong in.
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = None
    try:
        sock = socket.socket(family, socket.SOCK_STREAM)
        if os.name == "posix":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # asyncio's own guard, character for character — see the docstring. Without
        # it an AF_INET6 probe is dual-stack where uvicorn's bind is not, and an
        # IPv4 listener on the same port turns a working boot into exit 12.
        if (socket.has_ipv6 and family == socket.AF_INET6
                and hasattr(socket, "IPPROTO_IPV6")):
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, True)
        sock.bind((host, port))
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            print(
                f"Port unavailable: something is already listening on {host}:{port} — "
                f"if that is Nerva, `nerva status` will say so; otherwise set JARVIS_PORT "
                f"to another port and start again.",
                file=sys.stderr,
            )
            raise SystemExit(EXIT_PORT_IN_USE) from None
        if exc.errno == errno.EACCES:
            if port < 1024:
                print(
                    f"Port refused: not allowed to bind {host}:{port} — ports below 1024 need "
                    f"root or CAP_NET_BIND_SERVICE; set JARVIS_PORT to a port above 1024.",
                    file=sys.stderr,
                )
            else:
                print(
                    f"Port refused: the OS denied permission to bind {host}:{port} — that port "
                    f"is above 1024, so this is not the privileged-port rule and running as "
                    f"root/Administrator will not help. Something on this box is reserving or "
                    f"blocking it (Windows: `netsh interface ipv4 show excludedportrange tcp`; "
                    f"Linux: a local policy such as SELinux). Set JARVIS_PORT to another port "
                    f"and start again.",
                    file=sys.stderr,
                )
            raise SystemExit(EXIT_PORT_DENIED) from None
        # Anything else (a host that is not local to this box, an exotic family)
        # is not a diagnosis we can stand behind — let uvicorn's bind report it.
    finally:
        if sock is not None:      # the constructor itself may have raised
            sock.close()


def main():
    try:
        from agents.core.env_provenance import load_hub_env
        from agents.core.host_programs import hide_child_windows

        hide_child_windows()   # H217: on Windows, a hub without a window opens none for each program it starts
        # H273: the .env files come first, so the server, the posture guards and the bind
        # guard see a value there (a token in .env is one); the lifespan's load is then a no-op.
        load_hub_env()
        config = server_config()
        assert_parseable_posture_flags()  # fail-closed on a mistyped posture flag (H23.30)
        assert_safe_bind(config.host)   # fail-closed on an unauthenticated external bind
        assert_hardened_posture()       # fail-closed on a mis-configured hardened profile (CDX-12)
        # Posture guards run first (they must fail-closed even on a taken port); only
        # then do we tell the owner *why* the bind is about to fail (H042).
        probe_bind(config.host, config.port)
        # H689: one hub per data root (per profile); a second one is told who holds it.
        from agents.core import install_identity
        from agents.core.paths import data_root

        try:
            install_identity.acquire_hub_lock()
        except install_identity.ProfileRetired as exc:
            if LEDGER:
                LEDGER.ended(LEDGER.BLOCKED, "its profile was deleted or renamed", status=1)
            raise SystemExit(f"Nerva did not start: {exc}") from None
        except install_identity.HubAlreadyRunning as exc:
            if LEDGER:
                LEDGER.ended(LEDGER.BLOCKED, "another hub already runs on this data root", status=1)
            raise SystemExit(f"Nerva is already running on this data root: {exc}") from None
        if LEDGER:
            LEDGER.listens(config.host, config.port)   # H042: for `nerva hub status`
        from agents.core import boot_refusal

        boot_refusal.clear()   # H089: the configuration was accepted; an earlier refusal is over
        print(f"Data root: {data_root()}  (install {install_identity.install_id() or 'id unavailable'})")
        # Packaged installs: create + announce the owner's data folder up front so
        # first-run users know exactly where their memory/config/skills live.
        from agents.core.env_provenance import profile_env_file
        from agents.core.paths import ensure_user_home
        profile_env = profile_env_file()   # H689b: a profile's config is its own .env
        if profile_env is not None:
            print(f"Profile config: {profile_env}  (a profile reads only its own .env)")
        home = ensure_user_home()
        if home is not None:
            print(f"Your data lives in: {home}" + (f"  (config: {home / '.env'})" if profile_env is None and (home / ".env").is_file() else ""))
        print(f"Nerva starting at http://{config.host}:{config.port}")
        print("Features: multi-agent cabinet, skills system, memory store, cost analytics, CI/CD")
        # uvicorn.Server installs SIGINT/SIGTERM handlers and triggers the lifespan
        # shutdown (graceful channel stop + pooled-client close), bounded by
        # timeout_graceful_shutdown above. H283: this subclass tells systemd READY once the
        # port is bound and /readyz would say ready, and STOPPING before the drain.
        from agents.core.routers.ops import readiness_snapshot
        from agents.core.sd_notify import NotifyingServer
    except ImportError as exc:
        _report_first_party_import(exc)
        raise

    run_server(NotifyingServer(config, readiness_snapshot))


#: H010: how this hub restarts itself to apply an approved, staged restore at boot.
#:
#: * ``exec`` — POSIX: os.execv replaces the process image in place (same pid), so
#:   systemd / docker / a terminal keep the same process.
#: * ``service`` — Windows under the NSSM service (``deploy/windows/install-service.ps1``
#:   sets ``NERVA_SERVICE_WRAPPER=nssm``): exit with ``RESTART_EXIT_CODE``; NSSM
#:   (``AppExit Default Restart``) starts the hub again once this process is gone. The same
#:   under the task `nerva service install` makes (``scripts/service_keeper.py``).
#: * ``spawn`` — Windows, an interactive session (the packaged nerva.exe from the Start
#:   Menu, or ``python serve.py`` in a terminal): start a successor in a new console
#:   and exit; the successor waits for this pid to be gone before it applies.
#: * None — no self-restart (a Windows service without the NSSM marker, where a spawned
#:   successor would run outside the service and race the wrapper's own relaunch): an
#:   approved restore answers restart="manual" and says to restart the hub/service.
RESTART_EXIT_CODE = 75
#: H089: the app did not start for a reason that is not a configuration refusal (uvicorn's
#: own STARTUP_FAILURE). A ``server.run()`` that returns before startup used to leave 0.
STARTUP_FAILED_EXIT = 3
SERVICE_WRAPPER_ENV = "NERVA_SERVICE_WRAPPER"
#: H082: what a run record says about this launcher's own exit statuses.
_EXIT_WORDS = {
    EXIT_PORT_IN_USE: "its port was already in use",
    EXIT_PORT_DENIED: "the system refused it its port",
    STARTUP_FAILED_EXIT: "the application failed to start; the log says why",
}
_OS_NAME = os.name


def _windows_session_id():
    """The Windows session of this process (0 = services), or None when unknown."""
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32   # type: ignore[attr-defined]
        session = ctypes.c_ulong()
        if kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(session)):
            return int(session.value)
    except (AttributeError, OSError, ImportError):
        return None
    return None


def _restart_path(environ=None):
    """``exec`` | ``service`` | ``spawn`` | None — see ``RESTART_EXIT_CODE`` above."""
    if _OS_NAME != "nt":
        return "exec"
    env = os.environ if environ is None else environ
    if env.get(SERVICE_WRAPPER_ENV, "").strip().lower() in ("nssm", "task-scheduler"):
        return "service"
    session = _windows_session_id()
    if session is not None and session != 0:
        return "spawn"
    return None


def _successor_argv() -> list:
    """The command that starts this hub again: the packaged app's own exe and arguments,
    else this interpreter with the options and script it was started with."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *sys.argv[1:]]
    return [sys.executable, *list(sys.orig_argv)[1:]]


def _hand_over_spellings(env) -> None:
    """RB-2: the next hub is this hub — it keeps the note of which variables were spelled
    NERVA_<X> (names only; ``env_alias.hand_over``), so a restart does not forget it."""
    from agents.core.env_alias import hand_over

    hand_over(env)


def _spawn_successor():
    """Start the next hub in its own console and process group (it outlives this one)."""
    import subprocess  # nosec B404 - this process's own command line, nothing from a request

    from agents.core.host_programs import has_window

    # A hub that nobody sees (the desktop app's, the one of a sign-in task) gets a successor that nobody sees.
    flags = ((getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010) if has_window()
              else getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
             | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
    from agents.core.env_provenance import successor_environ

    # G1 review A4: the next hub gets the process environment, not what this one loaded
    env = {**successor_environ(os.environ), RESTART_PREDECESSOR_ENV: str(os.getpid())}
    _hand_over_spellings(env)
    return subprocess.Popen(_successor_argv(), env=env, cwd=os.getcwd(),  # nosec B603
                            close_fds=True, creationflags=flags)


def _close_on_exec_all() -> list[int]:
    """Mark every descriptor above stdio close-on-exec before the self-restart re-exec, and
    return the ones that were inheritable. Nothing the new image needs crosses the exec:
    uvicorn has closed its listening socket, the hub lock was released, and systemd's notify
    socket is a path in the environment. A handle that did cross it — a SQLite DB under the
    data root opened without O_CLOEXEC — would keep pointing at the inode the staged restore
    then replaces (H010 review r4); the apply also refuses to run while it holds one."""
    for fd_dir in ("/proc/self/fd", "/dev/fd"):
        try:
            fds = [int(entry) for entry in os.listdir(fd_dir) if entry.isdigit()]
        except OSError:
            continue
        flipped = []
        for fd in fds:
            if fd <= 2:
                continue
            try:
                if os.get_inheritable(fd):
                    os.set_inheritable(fd, False)
                    flipped.append(fd)
            except OSError:
                continue                       # the listdir's own fd, closed meanwhile
        return flipped
    return []


def run_server(server) -> None:
    """Run *server*; when the hub asked to restart itself (H010: an approved restore was
    staged), start again once it has drained, so the staged restore is applied at boot
    before any store opens. How depends on ``_restart_path()``: a same-pid re-exec on
    POSIX (under systemd the shutdown says RELOADING=1, not STOPPING=1 —
    ``agents.core.sd_notify`` — so the unit is not stopped under the re-exec); on Windows
    an exit with ``RESTART_EXIT_CODE`` the NSSM service relaunches, or a spawned successor.
    Without a path no stopper is installed and an approved restore answers "manual".
    An uninstall approved in the app stops the hub for good and leaves the rest to its last
    act (``agents.core.uninstall_app.hand_over``)."""
    from agents.core import hub_restart, install_identity

    path = _restart_path()
    if path is not None:
        hub_restart.install(lambda: setattr(server, "should_exit", True))
    from agents.core import hub_idle

    if hub_idle.SWITCH in sys.argv[1:]:       # H459: started for the scheduled jobs, by `nerva jobs wake`
        hub_idle.install(lambda: setattr(server, "should_exit", True))
    try:
        server.run()
    except SystemExit:   # uvicorn leaves by itself, with its own status, when a start fails
        if getattr(server, "started", True):
            raise
    if getattr(server, "started", True) is False:
        # H089: the app refused to start. A boot guard in the lifespan refused the
        # configuration (uvicorn caught it): leave with that refusal's status. Any other
        # startup failure is uvicorn's own status 3, which a supervisor retries.
        from agents.core.boot_guards import last_refusal

        refused = last_refusal()
        if refused is not None:
            _leave_refused(refused)
        raise SystemExit(STARTUP_FAILED_EXIT)
    reason, last_act = hub_restart.requested(), hub_restart.last_act()
    hub_restart.reset()
    if last_act is not None:   # H174: an approved uninstall; it wins over a restart
        install_identity.release_hub_lock()
        _close_on_exec_all()
        raise SystemExit(last_act())
    if reason is None or path is None:
        return
    print(f"Nerva restarting ({reason})…", flush=True)
    install_identity.release_hub_lock()   # the next hub takes it again in main()
    if path == "service":
        raise SystemExit(RESTART_EXIT_CODE)  # NSSM: AppExit Default Restart; the task's keeper too
    if path == "spawn":
        try:
            _spawn_successor()
        except OSError as exc:
            print(f"Could not start the next hub ({exc}): start Nerva again yourself — the "
                  f"staged restore is applied at that start", file=sys.stderr)
        return                                # this process exits; the successor waits for it
    # The new image keeps systemd's watchdog fed from its first lines (sd_notify).
    from agents.core.env_provenance import successor_environ
    from agents.core.sd_notify import RESTART_ENV

    # G1 review A4: the new image gets the process environment, not the .env values, managed
    # pins and panel keys this one loaded (it loads them again, each in its own layer)
    keep = successor_environ(os.environ)
    for name in [name for name in os.environ if name not in keep]:
        os.environ.pop(name, None)
    # H266 — with keep's values too: a name a managed pin overwrote goes back to the value
    # the process environment gave it, so the new image resolves it as a cold start does
    os.environ.update(keep)
    os.environ.update({RESTART_ENV: "1"})
    _hand_over_spellings(os.environ)
    _close_on_exec_all()
    # The interpreter and argv this process was started with; nothing from a request.
    os.execv(sys.executable, list(sys.orig_argv))  # nosec B606 - this process's own argv


if __name__ == "__main__":
    from agents.core.env_alias import ConfigurationRefused

    try:
        main()
    except ConfigurationRefused as refused:
        _leave_refused(refused)
    except KeyboardInterrupt as stopped:
        if LEDGER:
            LEDGER.ended_by_exception(stopped)
        print("Nerva interrupted.", file=sys.stderr)
        raise SystemExit(130) from None
    except SystemExit as leaving:
        if LEDGER:
            status = leaving.code if type(leaving.code) is int else 1 if leaving.code else 0
            held = status in (EXIT_PORT_IN_USE, EXIT_PORT_DENIED)
            LEDGER.ended(LEDGER.BLOCKED if held else LEDGER.EXIT, _EXIT_WORDS.get(status, "left; the log says why"), status=status)
        raise
