"""jobs_wake.py: something outside the hub starts it when a job is due (H459).

While the hub runs, its own scheduler fires the jobs. Once it has stopped, nothing does: what came due waits until
somebody starts it. With the setting ``jobs.wake`` the hub tells a trigger when its next job is due, each time that
changes and once more as it stops. A trigger lives outside the process. It runs ``nerva jobs wake`` a little before
that time, which starts the hub for its jobs alone (``serve.py --until-idle``, ``agents.core.hub_idle``); the hub's
own scheduler then fires them as always, with every gate it has, and the hub ends when nothing is left to do.

* ``computer``: the timer of the operating system (a systemd user timer, a launchd agent, a Windows task), which
  survives a crash and a restart of the computer.
* ``file``: ``<data>/jobs/wake.json`` says when and what to run. Another scheduler reads it: a cron, or a home
  automation that first wakes the machine itself.
* :func:`register` adds one of a plugin's own, which the owner can then choose in the settings like the others.

The file is written for every trigger: ``nerva jobs wake`` reads from it when the next job is due and which data
folder to use, so what the operating system keeps is one path. A wake that comes too early, or while a hub runs on
that folder, does nothing.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import plistlib
import subprocess  # nosec B404 - fixed argv: the operating system's timer service from its system folder, no shell
import sys
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger("jarvis.jobs.wake")

SETTING = "jobs.wake"
OFF = "off"
RECORD = "wake.json"
FORMAT = 1
#: A hub needs this long to start, so its own scheduler can fire the job on time.
LEAD = timedelta(seconds=90)
#: The soonest a trigger is set to, for a job that is due while the hub stops.
SOONEST = timedelta(seconds=15)
_COMMAND_SECONDS = 20
_MARKER = "Nerva starts for its scheduled jobs"


class WakeRefused(Exception):
    """The trigger could not be set, with what the owner can do about it."""


class Trigger(Protocol):
    """What starts the hub from outside. Each call replaces what the one before it asked for."""

    def arm(self, at: datetime, command: Sequence[str]) -> None:
        """Run *command* at *at* (UTC), once, also after a restart of the computer. Raise when it cannot."""

    def disarm(self) -> None:
        """Forget the time."""


# ── the record ───────────────────────────────────────────────────────────────

def record_path(root: Path) -> Path:
    return Path(root) / "jobs" / RECORD


def read_record(path: Path) -> dict[str, Any]:
    """What the hub wrote at *path*. Raises ``ValueError`` when that is not such a file."""
    try:
        with open(path, "rb") as handle:
            found = json.loads(handle.read(16_384))
        at = datetime.fromisoformat(found["at"]).astimezone(UTC)
        env, data = found["env"], found["data"]
        if found["format"] != FORMAT or not isinstance(env, dict) or not isinstance(data, str) or not os.path.isabs(data):
            raise ValueError("another format")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"{path} does not say when a job is due ({type(exc).__name__})") from exc
    from agents.cli.service_install import LOCATION_VARS
    from agents.core.env_config import resolve_spellings

    given = {str(key): str(value) for key, value in env.items()}
    known = {spelled or name for name in LOCATION_VARS for _value, spelled in [resolve_spellings(given, name)]}
    port = found.get("port")
    return {"at": at, "data": data, "env": {key: value for key, value in given.items() if key in known},
            "profile": found.get("profile") is True, "port": port if type(port) is int and 0 < port < 65536 else None}


def _command(path: Path) -> list[str]:
    return [sys.executable, "-m", "agents.cli.nerva", "jobs", "wake", "--file", str(path)]


def _repo() -> Path:
    return Path(__file__).resolve().parents[3]


# ── the operating system's timer ─────────────────────────────────────────────

def _run(argv: Sequence[str], *, may_fail: bool = False) -> None:
    try:
        done = subprocess.run(list(argv), capture_output=True, text=True, timeout=_COMMAND_SECONDS, check=False,  # nosec B603
                              errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        if may_fail:
            return
        raise WakeRefused(f"{Path(argv[0]).name} did not run ({type(exc).__name__})") from exc
    if done.returncode and not may_fail:
        said = " ".join((done.stderr or done.stdout or "").split())[:300]
        raise WakeRefused(f"{Path(argv[0]).name} answered {done.returncode}: {said}")


def _answers(argv: Sequence[str]) -> bool:
    """Whether the command ran and ended well."""
    try:
        return subprocess.run(list(argv), capture_output=True, timeout=_COMMAND_SECONDS, check=False).returncode == 0  # nosec B603
    except (OSError, subprocess.TimeoutExpired):
        return False


def _printed(argv: Sequence[str]) -> str:
    """What the command wrote, or nothing when it did not run."""
    try:
        return subprocess.run(list(argv), capture_output=True, text=True, timeout=_COMMAND_SECONDS, check=False,  # nosec B603
                              errors="replace").stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


class _Files:
    """The files of one timer, named after the data folder, so that two hubs keep apart."""

    def __init__(self, root: Path) -> None:
        self.name = "nerva-wake-" + hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()[:8]
        self.root = Path(root)

    @staticmethod
    def write(path: Path, data: bytes) -> None:
        from agents.cli.service_install import ServiceError, _write_atomic

        try:
            if path.is_symlink():
                raise WakeRefused(f"{path} is a link; remove it yourself first")
            _write_atomic(path, data)
        except (ServiceError, OSError) as exc:
            raise WakeRefused(f"{path} could not be written: {exc}") from exc

    @staticmethod
    def remove(*paths: Path) -> None:
        for path in paths:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)


class SystemdTimer(_Files):
    """A user timer. It is caught up at the next start of the computer when it came due while that was off. A user's
    units run while the user is logged in, or always with ``loginctl enable-linger``."""

    def _paths(self) -> tuple[Path, Path]:
        folder = Path(os.path.expanduser("~/.config/systemd/user"))
        return folder / f"{self.name}.service", folder / f"{self.name}.timer"

    @staticmethod
    def _systemctl() -> list[str]:
        from agents.core.service_status import systemctl_path

        binary = systemctl_path()
        if binary is None:
            raise WakeRefused("this computer has no systemd. Choose `file` and let another scheduler read it")
        return [binary, "--user"]

    def arm(self, at: datetime, command: Sequence[str]) -> None:
        from agents.cli.service_install import _systemd_path, _systemd_quote

        systemctl = self._systemctl()
        service, timer = self._paths()
        self.write(service, "\n".join([
            f"# {_MARKER}. Remove with the setting {SETTING} = off.",
            "[Unit]", f"Description={_MARKER}", "",
            "[Service]", "Type=oneshot", f"WorkingDirectory={_systemd_path(str(_repo()))}",
            "ExecStart=" + " ".join(_systemd_quote(word) for word in command), "KillSignal=SIGTERM", "TimeoutStopSec=20",
            "NoNewPrivileges=yes", ""]).encode())
        self.write(timer, "\n".join([
            f"# {_MARKER}. Written again each time the next job changes.",
            "[Unit]", f"Description={_MARKER}", "",
            "[Timer]", f"OnCalendar={at.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC", "Persistent=true", "AccuracySec=1s", "",
            "[Install]", "WantedBy=timers.target", ""]).encode())
        _run([*systemctl, "daemon-reload"])
        _run([*systemctl, "enable", timer.name])
        _run([*systemctl, "restart", timer.name])

    def disarm(self) -> None:
        service, timer = self._paths()
        if timer.exists():
            _run([*self._systemctl(), "disable", "--now", timer.name], may_fail=True)
        self.remove(service, timer)
        with contextlib.suppress(WakeRefused):
            _run([*self._systemctl(), "daemon-reload"], may_fail=True)


class LaunchdTimer(_Files):
    """A launch agent. launchd starts it late when the Mac slept, and at the next login when it was off.

    The agent that starts the hub becomes the hub, and an agent that is taken out of launchd is ended. So a hub that a
    timer started sets the next time with an agent of another name, and leaves its own where it is."""

    #: launchd kills a program that has not ended 20 seconds after it was asked to.
    OUT_SECONDS = 25.0

    def _paths(self) -> tuple[Path, Path]:
        folder = Path(os.path.expanduser("~/Library/LaunchAgents"))
        return folder / f"ai.nerva.{self.name}.plist", folder / f"ai.nerva.{self.name}-2.plist"

    @staticmethod
    def _own() -> str:
        """The label of the agent this process runs as, when launchd started it."""
        from agents.core.env_config import env_str

        return env_str("XPC_SERVICE_NAME", "").strip()

    def _mine(self, path: Path) -> bool:
        """Whether this process runs as that agent. launchd names the agent in ``XPC_SERVICE_NAME``, but that did
        not reach a hub that a wake started, so the process number launchd has for the agent is asked too."""
        from agents.cli.service_install import LAUNCHCTL

        if path.stem == self._own():
            return True
        said = _printed([LAUNCHCTL, "print", f"{self._domain()}/{path.stem}"])
        return any(line.strip() == f"pid = {os.getpid()}" for line in said.splitlines())

    def _drop(self, path: Path) -> None:
        from agents.cli.service_install import LAUNCHCTL

        if not self._mine(path):
            _run([LAUNCHCTL, "bootout", f"{self._domain()}/{path.stem}"], may_fail=True)
        self.remove(path)

    def _domain(self) -> str:
        return f"gui/{os.getuid()}" if hasattr(os, "getuid") else "gui/0"

    def _known(self, path: Path) -> bool:
        from agents.cli.service_install import LAUNCHCTL

        return _answers([LAUNCHCTL, "print", f"{self._domain()}/{path.stem}"])

    def _take_out(self, path: Path) -> None:
        """Take an agent out of launchd and wait until it is out: ``bootout`` answers while the program still ends, and
        an agent that is set under the same name before that goes away with the old one."""
        from agents.cli.service_install import LAUNCHCTL

        _run([LAUNCHCTL, "bootout", f"{self._domain()}/{path.stem}"], may_fail=True)
        limit = time.monotonic() + self.OUT_SECONDS
        while self._known(path):
            if time.monotonic() > limit:
                raise WakeRefused(f"launchd is still ending {path.stem}")
            time.sleep(0.2)

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    def arm(self, at: datetime, command: Sequence[str]) -> None:
        from agents.cli.service_install import LAUNCHCTL

        path = next(one for one in self._paths() if not self._mine(one))
        local = at.astimezone()                                  # launchd counts in the computer's own time
        if local.replace(second=0, microsecond=0) <= self._now().astimezone():
            local += timedelta(minutes=1)                        # and in full minutes: one that has begun comes back next year
        # launchd keeps no output of an agent by itself: without this a wake that failed leaves nothing to read.
        # The folder is the record's own, so it is there; launchd does not make one.
        said = str(record_path(self.root).with_suffix(".log"))
        record_path(self.root).parent.mkdir(parents=True, exist_ok=True)
        self.write(path, plistlib.dumps({
            "StandardOutPath": said, "StandardErrorPath": said,
            "Label": path.stem, "Comment": _MARKER, "ProgramArguments": list(command), "WorkingDirectory": str(_repo()),
            "RunAtLoad": True,          # no ProcessType: a "Background" one is slowed down, and the job has a time
            "StartCalendarInterval": {"Month": local.month, "Day": local.day, "Hour": local.hour, "Minute": local.minute},
        }, sort_keys=False))
        self._take_out(path)
        _run([LAUNCHCTL, "bootstrap", self._domain(), str(path)])
        if not self._known(path):
            raise WakeRefused(f"launchd took {path.stem} and does not have it")
        for other in self._paths():
            if other != path:
                self._drop(other)

    def disarm(self) -> None:
        for path in self._paths():
            self._drop(path)


class WindowsTask(_Files):
    """A task of the Task Scheduler. It wakes the computer from sleep, runs late when it was off, and needs the user
    to be logged in."""

    @staticmethod
    def _schtasks() -> str:
        from agents.core.service_status import schtasks_path

        found = schtasks_path()
        if found is None:
            raise WakeRefused("this computer has no Task Scheduler. Choose `file` and let another scheduler read it")
        return found

    def arm(self, at: datetime, command: Sequence[str]) -> None:
        from agents.core.paths import data_path

        words = subprocess.list2cmdline(list(command[1:]))
        task = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{escape(_MARKER)}</Description></RegistrationInfo>
  <Triggers><TimeTrigger><StartBoundary>{at.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}</StartBoundary></TimeTrigger></Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <WakeToRun>true</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author"><Exec><Command>{escape(command[0])}</Command><Arguments>{escape(words)}</Arguments><WorkingDirectory>{escape(str(_repo()))}</WorkingDirectory></Exec></Actions>
</Task>
"""
        schtasks, path = self._schtasks(), data_path("jobs", f"{self.name}.xml")
        self.write(path, task.encode("utf-16"))
        try:
            _run([schtasks, "/Create", "/TN", self.name, "/XML", str(path), "/F"])
        finally:
            self.remove(path)

    def disarm(self) -> None:
        _run([self._schtasks(), "/Delete", "/TN", self.name, "/F"], may_fail=True)


class FileOnly:
    """Nothing is asked of this computer: another scheduler reads the record."""

    def __init__(self, _root: Path) -> None:
        pass

    def arm(self, at: datetime, command: Sequence[str]) -> None:
        pass

    def disarm(self) -> None:
        pass


def _computer(root: Path) -> Trigger:
    return (WindowsTask if os.name == "nt" else LaunchdTimer if sys.platform == "darwin" else SystemdTimer)(root)


_TRIGGERS: dict[str, Callable[[Path], Trigger]] = {"computer": _computer, "file": FileOnly}


def register(name: str, make: Callable[[Path], Trigger]) -> None:
    """Let ``jobs.wake`` name a trigger of a plugin. *make* gets the data folder."""
    if not name.isidentifier() or name == OFF or name in ("computer", "file"):
        raise ValueError(f"{name!r} cannot be the name of a trigger")
    _TRIGGERS[name] = make


def choices() -> list[str]:
    """What the setting may say: the triggers there are now."""
    return [OFF, *_TRIGGERS]


def recorded(root: Path) -> str:
    """The trigger that was set last for this data folder, also by a hub before this one; "" for none."""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        name = json.loads(record_path(root).read_text(encoding="utf-8")).get("trigger")
        return name if name in _TRIGGERS else ""
    return ""


# ── the hub's side ───────────────────────────────────────────────────────────

class JobsWake:
    """Keeps the chosen trigger set to the hub's next job."""

    def __init__(self, runner: Any, *, chosen: Callable[[], str], root: Path,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._runner, self._chosen, self._root, self._clock = runner, chosen, Path(root), clock
        self._lock = threading.Lock()
        self._set: tuple[str, datetime | None] | None = None
        #: Why the trigger is not set, in words; "" when it is, or when none was asked for.
        self.problem = ""

    def next_due(self) -> datetime | None:
        """When the next job is due, UTC."""
        from .jobs import schedule_trigger

        zone, now = self._runner.scheduler_timezone(), self._clock()
        due = (schedule_trigger(job.cron, zone).get_next_fire_time(None, now.astimezone(zone))
               for job in self._runner.store.list() if job.runnable)
        return min((at.astimezone(UTC) for at in due if at is not None), default=None)

    def _name(self) -> str:
        return str(self._chosen() or OFF).strip()

    def settle(self, *, stopping: bool = False) -> None:
        """Set the trigger to the next job, or take it away. Does nothing when it is set to that already. Never raises:
        a trigger that cannot be set is a problem to show, not a reason for the hub or a job to fail."""
        with self._lock:
            if self._runner._held():          # safe mode runs no job, and leaves what was set as it is
                return
            name, due = self._name(), None
            try:
                due = self.next_due() if name != OFF else None
                wanted = (name, due)
                if wanted == self._set and not (stopping and self.problem):
                    return
                before = self._recorded()
                if before and before != name:
                    self._take_away(before)
                    record_path(self._root).unlink(missing_ok=True)
                if name != OFF and name not in _TRIGGERS:        # its plugin is gone, or registers it later
                    raise WakeRefused(f"there is no trigger named {name!r}. The setting {SETTING} takes one of: {', '.join(choices())}")
                if name == OFF or due is None:
                    if name != OFF:
                        self._take_away(name)
                    record_path(self._root).unlink(missing_ok=True)
                else:
                    self._put(name, max(due - LEAD, self._clock() + SOONEST))
                self._set, self.problem = wanted, ""
            except Exception as exc:  # noqa: BLE001 - see above
                self._set, said = None, self.problem
                self.problem = str(exc) if isinstance(exc, WakeRefused) else f"{type(exc).__name__}: {exc}"
                if self.problem != said:                         # it is tried again every few seconds
                    logger.warning("nothing outside the hub will start it for its next job: %s", self.problem)

    def _recorded(self) -> str:
        return recorded(self._root)

    def _put(self, name: str, at: datetime) -> None:
        from agents.cli.service_install import location_env
        from agents.core.env_config import env_int
        from agents.core.paths import profile_name
        from agents.core.persistence.json_store import atomic_write_json

        path = record_path(self._root)
        path.parent.mkdir(parents=True, exist_ok=True)
        command = _command(path)
        # What another scheduler needs, and what `nerva jobs wake` reads. No secret is in it.
        atomic_write_json(path, {"format": FORMAT, "trigger": name, "at": at.isoformat(timespec="seconds"), "command": command,
                                 "folder": str(_repo()), "data": str(self._root), "env": location_env(os.environ),
                                 "profile": bool(profile_name(os.environ)), "port": env_int("JARVIS_PORT", 8080)})
        _TRIGGERS[name](self._root).arm(at, command)

    def _take_away(self, name: str) -> None:
        _TRIGGERS[name](self._root).disarm()

    def status(self) -> dict[str, Any]:
        name, at, now = self._name(), None, self._set
        if name != OFF:
            with contextlib.suppress(ValueError):
                at = read_record(record_path(self._root))["at"].isoformat(timespec="seconds")
        # ``set``: this hub has told the trigger that time. The record is written a moment before.
        return {"trigger": name, "at": at, "set": now is not None and now[0] == name and now[1] is not None, "problem": self.problem}


__all__ = ["FileOnly", "JobsWake", "LEAD", "OFF", "SETTING", "Trigger", "WakeRefused", "choices", "read_record", "record_path", "recorded", "register"]
