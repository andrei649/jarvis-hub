"""H019 — is this hub running under a service manager, and since when.

The service block of ``GET /status`` and ``nerva status`` (Hermes ``hermes status`` →
"Gateway Service"): which service manager runs this hub, the unit it runs as, whether
the unit Nerva ships is installed on this host and active, and the hub's pid and uptime.

- **manager** — :func:`host_identity.identity`'s supervisor (``systemd``, ``launchd``,
  ``s6``), or ``nssm`` on Windows when the installer's marker is set
  (``NERVA_SERVICE_WRAPPER=nssm``, ``deploy/windows/install-service.ps1``; serve.py's
  self-restart reads the same marker); ``none`` when nothing says a manager runs it;
  ``unknown`` when the detector failed. ``confirmed`` is the detector's strong signal
  (``NOTIFY_SOCKET``, the journal on this stderr, the ``S6_*`` variables, a launchd job,
  the NSSM marker).
- **unit** — what this hub runs as when a manager runs it (systemd: the ``.service`` this
  process's cgroup sits in; launchd: the job label), else the unit Nerva ships for this
  platform (``jarvis-hub.service`` from ``deploy/systemd``, the ``JarvisHub`` Windows
  service); ``None`` when no name can be read.
- **installed / active / managing** — that unit is present on this host, is active, and
  runs this hub process. A hub a confirmed manager runs is all three. Otherwise the
  shipped unit is looked for (systemd's unit directories when systemd is the init, the
  Windows service registry) and, when it is installed, its state is asked once
  (``systemctl is-active`` / ``sc query``, read-only, bounded by ``QUERY_TIMEOUT_S``).
  Neither binary is looked up on ``PATH`` or in the current directory (on Windows
  ``shutil.which`` searches the current directory first, so a planted ``sc.bat`` in the
  folder ``nerva status`` runs from would run): ``systemctl`` is taken only from
  :data:`POSIX_SYSTEM_BIN_DIRS` and ``sc.exe`` only from ``%SystemRoot%\\System32``
  (``C:\\Windows`` when that is unset or not an absolute drive path); each must exist.
- **state** — one of :data:`STATES`: ``managed``, ``unconfirmed`` (a weak signal names a
  manager), ``installed_not_managing``, ``installed_stopped`` (Hermes keeps these two
  apart: they need different fixes), ``not_installed``, ``unsupported`` (no unit is
  shipped for this platform or systemd is not the init), ``unknown``.

Every value is from a closed vocabulary, a bounded name, a boolean, an integer or
``None``. ``None`` is "could not tell" and renders unknown; it is never read as no or
ok. The manager half is cached for ``PROBE_TTL_S``; pid and uptime are read on each
call. Nothing here starts, stops or changes a unit, and nothing raises.
"""
from __future__ import annotations

import logging
import math
import ntpath
import os
import posixpath
import re
import subprocess  # nosec B404 - fixed argv (systemctl/sc from a fixed system folder, a constant unit), read-only
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from . import host_identity

logger = logging.getLogger("jarvis.service_status")

#: The unit ``deploy/systemd/jarvis-hub.service`` installs.
SYSTEMD_UNIT = "jarvis-hub.service"
#: ``deploy/windows/install-service.ps1``'s default ``-ServiceName``.
WINDOWS_SERVICE = "JarvisHub"
#: Set by the NSSM installer; serve.py's ``SERVICE_WRAPPER_ENV``.
SERVICE_WRAPPER_ENV = "NERVA_SERVICE_WRAPPER"
#: sd_booted(3): systemd is the init when this directory exists.
SD_BOOTED = "/run/systemd/system"
SYSTEM_UNIT_DIRS = ("/etc/systemd/system", "/run/systemd/system", "/usr/local/lib/systemd/system",
                    "/usr/lib/systemd/system", "/lib/systemd/system")
USER_UNIT_DIRS = ("~/.config/systemd/user", "/etc/systemd/user", "/usr/lib/systemd/user")
PROC_CGROUP = "/proc/self/cgroup"
WINDOWS_SERVICES_KEY = "SYSTEM\\CurrentControlSet\\Services"
#: The only folders ``systemctl`` is taken from: never ``PATH``, never the current directory.
POSIX_SYSTEM_BIN_DIRS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
#: ``%SystemRoot%`` when the environment does not name an absolute drive path.
WINDOWS_ROOT_FALLBACK = "C:\\Windows"

#: Set by the desktop app on the hub it starts, to the app's own pid (``desktop/src-tauri/src/hub.rs``).
DESKTOP_SHELL_ENV = "NERVA_DESKTOP_SHELL_PID"

MANAGERS = ("systemd", "launchd", "s6", "nssm", "none", "unknown")
#: D13 — who started this hub, as :func:`started_by` answers it.
STARTERS = ("desktop", "service", "container", "terminal", "unknown")
STATES = ("managed", "unconfirmed", "installed_not_managing", "installed_stopped", "not_installed",
          "unsupported", "unknown")
PROBE_TTL_S = 30.0
QUERY_TIMEOUT_S = 2.0
MAX_QUERY_OUTPUT = 4096

_UNIT_NAME = re.compile(r"[A-Za-z0-9:_.@\-]{1,92}\.service")
_LAUNCHD_LABEL = re.compile(r"[A-Za-z0-9._\-]{1,128}")
#: ``systemctl is-active``'s words: running or on its way up / on its way down or not running.
_SYSTEMD_ACTIVE = {"active": True, "reloading": True, "refreshing": True, "activating": True,
                   "inactive": False, "failed": False, "deactivating": False}
#: ``sc query``'s STATE codes: 4 RUNNING, 2 START_PENDING, 5-7 continue/pause pending, paused
#: (the process runs); 1 STOPPED, 3 STOP_PENDING.
_SC_STATES = {1: False, 2: True, 3: False, 4: True, 5: True, 6: True, 7: True}
_SC_STATE_LINE = re.compile(r"^\s*STATE\s*:\s*(\d+)\b", re.MULTILINE)
_WINDOWS_DRIVE = re.compile(r"[A-Za-z]:")


# ── the parts ────────────────────────────────────────────────────────────────


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read(8192)


def _present(stat: Callable[[str], Any], path: str) -> bool | None:
    """True when *path* exists, False when it does not, None when it could not be read."""
    try:
        stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError):
        return None
    return True


def _run(argv: list[str]) -> str | None:
    """*argv*'s stdout, or None when it could not run or did not finish in time."""
    try:
        done = subprocess.run(  # nosec B603 - argv is a resolved binary, a fixed verb and a constant unit
            argv, capture_output=True, text=True, timeout=QUERY_TIMEOUT_S, check=False,
            stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return (done.stdout or "")[:MAX_QUERY_OUTPUT]


def _windows_service_present(name: str) -> bool | None:
    """Whether the Windows service *name* is registered (its Services key exists)."""
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"{WINDOWS_SERVICES_KEY}\\{name}"):
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return None


def _first_file(candidates: list[str], isfile: Callable[[str], bool]) -> str | None:
    for candidate in candidates:
        try:
            if isfile(candidate):
                return candidate
        except (OSError, ValueError):
            continue
    return None


def systemctl_path(*, isfile: Callable[[str], bool] = os.path.isfile) -> str | None:
    """``systemctl`` from the first of :data:`POSIX_SYSTEM_BIN_DIRS` that holds it, or None.
    ``PATH`` is never searched: a relative or user-writable entry in it would decide what
    the hub's ``/status`` probe and ``nerva status`` run."""
    return _first_file([posixpath.join(folder, "systemctl") for folder in POSIX_SYSTEM_BIN_DIRS], isfile)


def sc_path(env: Mapping[str, str] | None = None, *,
            isfile: Callable[[str], bool] = os.path.isfile) -> str | None:
    """``%SystemRoot%\\System32\\sc.exe``, else ``C:\\Windows\\System32\\sc.exe``, when it
    exists; None otherwise. Never ``shutil.which``: on Windows it searches the current
    directory before ``PATH``. A ``SystemRoot`` that is not an absolute drive path (``.``,
    ``Windows``, a UNC share) is skipped, so the lookup cannot be pointed at the current
    directory or the network."""
    env = os.environ if env is None else env
    root = str(env.get("SystemRoot") or env.get("SYSTEMROOT") or "").strip()
    roots = [root] if _WINDOWS_DRIVE.fullmatch(ntpath.splitdrive(root)[0]) and ntpath.isabs(root) else []
    if WINDOWS_ROOT_FALLBACK not in roots:
        roots.append(WINDOWS_ROOT_FALLBACK)
    return _first_file([ntpath.join(folder, "System32", "sc.exe") for folder in roots], isfile)


def cgroup_unit(text: str) -> str | None:
    """The ``.service`` this process sits in, from ``/proc/self/cgroup`` text: the leaf of
    the unified (``0::``) or the ``name=systemd`` hierarchy. A scope (a terminal's
    session) or a name outside systemd's characters is None."""
    for line in (text or "").splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        hierarchy, controllers, path = parts
        if (hierarchy == "0" and controllers == "") or controllers == "name=systemd":
            leaf = path.strip().rstrip("/").rsplit("/", 1)[-1]
            return leaf if _UNIT_NAME.fullmatch(leaf) else None
    return None


def systemd_state(output: str | None) -> bool | None:
    """``systemctl is-active``'s answer as active (True), not (False) or unknown (None)."""
    word = (output or "").strip().split("\n", 1)[0].strip()
    return _SYSTEMD_ACTIVE.get(word)


def windows_state(output: str | None) -> bool | None:
    """``sc query``'s STATE as running (True), stopped (False) or unknown (None)."""
    match = _SC_STATE_LINE.search(output or "")
    return _SC_STATES.get(int(match.group(1))) if match else None


def _own_unit(manager: str, env: Mapping[str, str], read_text: Callable[[str], str]) -> str | None:
    if manager == "systemd":
        try:
            return cgroup_unit(read_text(PROC_CGROUP))
        except (OSError, UnicodeError, ValueError):
            return None
    if manager == "launchd":
        label = (env.get("XPC_SERVICE_NAME") or "").strip()
        return label if _LAUNCHD_LABEL.fullmatch(label) else None
    return None


def _manager(ident: Any, env: Mapping[str, str], platform: str) -> tuple[str, bool]:
    if platform == "win32" and (env.get(SERVICE_WRAPPER_ENV) or "").strip().lower() == "nssm":
        return "nssm", True
    if not getattr(ident, "detected", False):
        return "unknown", False
    supervisor = getattr(ident, "supervisor", "none")
    if supervisor not in MANAGERS:
        return "unknown", False
    return supervisor, bool(getattr(ident, "supervisor_confirmed", False))


def shipped_unit(*, platform: str = sys.platform, env: Mapping[str, str] | None = None,
                 stat: Callable[[str], Any] = os.stat,
                 isfile: Callable[[str], bool] = os.path.isfile,
                 run: Callable[[list[str]], str | None] = _run,
                 registry: Callable[[str], bool | None] = _windows_service_present,
                 expanduser: Callable[[str], str] = os.path.expanduser) -> dict:
    """The unit Nerva ships for this platform, on this host: ``applicable`` (a unit is
    shipped and its manager is here), ``unit``, ``installed`` and ``active`` (tri-state).
    ``nerva status`` also reads it on the box when no hub answers. The manager's binary
    comes from :func:`systemctl_path` / :func:`sc_path` (fixed system folders, each
    candidate checked with *isfile*); when it is not there nothing runs and ``active``
    is unknown."""
    if platform.startswith("linux"):
        booted = _present(stat, SD_BOOTED)
        if booted is False:
            return {"applicable": False, "unit": SYSTEMD_UNIT, "installed": None, "active": None}
        if booted is None:
            return {"applicable": True, "unit": SYSTEMD_UNIT, "installed": None, "active": None}
        scope, unreadable = None, False
        for name, dirs in (("system", SYSTEM_UNIT_DIRS), ("user", USER_UNIT_DIRS)):
            for folder in dirs:
                found = _present(stat, posixpath.join(expanduser(folder), SYSTEMD_UNIT))
                if found:
                    scope = name
                    break
                unreadable = unreadable or found is None
            if scope:
                break
        if scope is None:
            return {"applicable": True, "unit": SYSTEMD_UNIT, "installed": None if unreadable else False,
                    "active": None if unreadable else False}
        binary = systemctl_path(isfile=isfile)
        argv = [binary, *(["--user"] if scope == "user" else []), "is-active", SYSTEMD_UNIT] if binary else None
        return {"applicable": True, "unit": SYSTEMD_UNIT, "installed": True,
                "active": systemd_state(run(argv)) if argv else None}
    if platform == "win32":
        installed = registry(WINDOWS_SERVICE)
        active: bool | None = False if installed is False else None
        if installed:
            binary = sc_path(env, isfile=isfile)
            active = windows_state(run([binary, "query", WINDOWS_SERVICE])) if binary else None
        return {"applicable": True, "unit": WINDOWS_SERVICE, "installed": installed, "active": active}
    # macOS (launchd) and the rest: Nerva ships no unit there, so there is nothing to look for.
    return {"applicable": False, "unit": None, "installed": None, "active": None}


def _row(manager: str, confirmed: bool, unit: str | None, installed: bool | None,
         active: bool | None, managing: bool | None, state: str) -> dict:
    return {"manager": manager, "confirmed": confirmed, "unit": unit, "installed": installed,
            "active": active, "managing": managing, "state": state}


def probe(env: Mapping[str, str] | None = None, *, identity: Any = None, platform: str = sys.platform,
          read_text: Callable[[str], str] = _read_text, **unit_probes: Any) -> dict:
    """The manager half of the block (no pid or uptime); ``unit_probes`` go to
    :func:`shipped_unit` (``stat``, ``isfile``, ``run``, ``registry``, ``expanduser``)."""
    env = os.environ if env is None else env
    ident = host_identity.identity() if identity is None else identity
    manager, confirmed = _manager(ident, env, platform)
    if manager == "unknown":
        return _row("unknown", False, None, None, None, None, "unknown")
    if manager != "none":
        unit = _own_unit(manager, env, read_text)
        if confirmed:
            return _row(manager, True, unit, True, True, True, "managed")
        return _row(manager, False, unit, None, None, None, "unconfirmed")
    shipped = shipped_unit(platform=platform, env=env, **unit_probes)
    installed, active = shipped["installed"], shipped["active"]
    if not shipped["applicable"]:
        state = "unsupported"
    elif installed is None:
        state = "unknown"
    elif installed is False:
        state = "not_installed"
    elif active is False:
        state = "installed_stopped"
    else:
        state = "installed_not_managing"
    unit = shipped["unit"] if shipped["applicable"] else None
    return _row("none", False, unit, installed, active, False, state)


# ── who started it (D13) ──────────────────────────────────────────────────────


def _starter_pids(platform: str = sys.platform) -> tuple[int, ...]:
    """The process that started this one. In a venv on Windows also the one before it: the
    venv's ``python.exe`` is a launcher that starts the real interpreter. Without a venv that
    process started the parent, so its mark is not about this program."""
    parent = os.getppid()
    if platform != "win32" or sys.prefix == sys.base_prefix:
        return (parent,)
    try:
        import psutil

        return (parent, int(psutil.Process(parent).ppid()))
    except Exception:  # no psutil, or the parent is gone: only what the system told us
        return (parent,)


def _on_a_terminal(streams: Iterable[Any]) -> bool:
    for stream in streams:
        try:
            if stream is not None and stream.isatty():
                return True
        except (AttributeError, OSError, ValueError):
            continue
    return False


def launched_by(env: Mapping[str, str] | None = None, *, starters: Callable[[], tuple[int, ...]] = _starter_pids,
                streams: Iterable[Any] | None = None) -> str:
    """What this process itself shows about its start: ``desktop``, ``container``,
    ``terminal`` or ``unknown``. Read once at startup, since the app that started the hub may
    quit before it. The desktop app's mark counts only while the app is this process's own
    parent: a program the hub starts inherits the mark, and is not the app's hub."""
    env = os.environ if env is None else env
    shell = (env.get(DESKTOP_SHELL_ENV) or "").strip()
    try:
        if shell.isascii() and shell.isdecimal() and int(shell[:20]) in starters():
            return "desktop"
        from . import lifecycle_ledger

        if lifecycle_ledger.manager(env) == "container":
            return "container"
    except Exception as exc:  # the report must never keep a hub from starting
        logger.warning("who started this hub could not be read (%s)", type(exc).__name__)
    return "terminal" if _on_a_terminal(
        (sys.stdin, sys.stdout, sys.stderr) if streams is None else streams) else "unknown"


def started_by(launched: str, block: Mapping[str, Any]) -> tuple[str, str | None]:
    """``(starter, service manager)`` from :func:`launched_by` and the service block. Only a
    confirmed manager is named; the desktop app's own child is not a service even when the app
    itself was started by one."""
    if launched != "desktop" and block.get("state") == "managed":
        return "service", block.get("manager")
    return (launched if launched in STARTERS else "unknown"), None


# ── the block ────────────────────────────────────────────────────────────────

_cache_lock = threading.Lock()
_cache: tuple[float, dict] | None = None


def reset_cache() -> None:
    global _cache
    with _cache_lock:
        _cache = None


def cached_probe(*, clock: Callable[[], float] = time.monotonic) -> dict:
    """:func:`probe`, at most once per ``PROBE_TTL_S`` (the HUD polls ``/status``)."""
    global _cache
    # One lock around the read and the probe: a burst of requests when the entry expires
    # asks the service manager once, and the rest read what it answered.
    with _cache_lock:
        now = clock()
        if _cache is not None and now - _cache[0] < PROBE_TTL_S:
            return dict(_cache[1])
        try:
            row = probe()
        except Exception as exc:  # a detector bug must never take /status down, nor read as "none"
            logger.warning("service status could not be read (%s)", type(exc).__name__)
            row = _row("unknown", False, None, None, None, None, "unknown")
        _cache = (now, row)
    return dict(row)


def snapshot(*, started_at: float | None, now: Callable[[], float] = time.time,
             pid: Callable[[], int] = os.getpid, rows: Callable[[], dict] = cached_probe) -> dict:
    """The whole block: :func:`cached_probe` plus this process's ``pid``, ``started_at``
    (ISO 8601, UTC) and ``uptime_s`` — None for a start time that is not a past instant."""
    block = rows()
    block["pid"] = pid()
    current = now()
    known = (isinstance(started_at, (int, float)) and not isinstance(started_at, bool)
             and math.isfinite(started_at) and 0 < started_at <= current)
    block["started_at"] = (datetime.fromtimestamp(started_at, UTC).isoformat(timespec="seconds")
                           .replace("+00:00", "Z")
                           if known else None)
    block["uptime_s"] = int(current - started_at) if known else None
    return block


__all__ = ["DESKTOP_SHELL_ENV", "MANAGERS", "POSIX_SYSTEM_BIN_DIRS", "STARTERS", "STATES", "SYSTEMD_UNIT", "WINDOWS_ROOT_FALLBACK",
           "WINDOWS_SERVICE", "cached_probe", "cgroup_unit", "launched_by", "probe", "reset_cache", "sc_path",
           "shipped_unit", "snapshot", "started_by", "systemctl_path", "systemd_state", "windows_state"]
