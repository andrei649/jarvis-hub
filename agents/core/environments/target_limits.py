"""target_limits.py: what one command may use on its execution target, and who holds it to that (H280).

The owner sets the limits of a target on its page (``target_config.py``). Who enforces them:

* A container: the Docker daemon, by the options it was started with (``sandbox.py``, ``docker_session.py``).
* This computer: the kernel, for the processors, the memory one process may ask for and the size of one file
  (``limit_launch.py``), and :class:`Watch` for what all processes of the command use together. It looks five
  times a second and ends the command with all it started once a limit is passed. A program that wants to
  get around that can; one that runs away cannot. What must hold against a hostile program runs in a container.
* Another machine: only the time: of a command by the hub, of a program that stays there by what watches over it
  (``remote_jobs.py``). The hub holds nothing else there.

A limit that a target cannot hold is refused when the owner sets it, and again when a command comes
(:func:`unsupported`): it is never passed over.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import signal
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.execution_targets")

MB = 1024 * 1024
#: The least and the most of each limit.
RANGES: dict[str, tuple[int, int]] = {
    "timeout_s": (1, 600), "lifetime_minutes": (1, 24 * 60), "cpus": (1, 64), "memory_mb": (16, 1024 * 1024),
    "processes": (2, 4096), "storage_mb": (1, 1024 * 1024),
}
#: How long a container session lasts when the owner sets no lifetime.
SESSION_MINUTES = 8 * 60
#: Files looked at in one folder to know its size; one with more is not measured.
MOST_FILES = 500_000
LOOK_SECONDS = 0.2
#: Why a command was ended, for a program and for a person.
SAID = {
    "memory_limit": "It used more memory than the {memory_mb} MB of its target, so it was ended with all it started.",
    "processes_limit": "It had more than the {processes} processes of its target, so it was ended with all it started.",
    "storage_limit": "It wrote more than the {storage_mb} MB of its target, so it was ended with all it started.",
    "storage_late": "It wrote more than the {storage_mb} MB of its target. It was over before that was seen, so the files are "
                    "still there.",
    "storage_unmeasured": "The folder of this command cannot be measured, so it cannot be held to the {storage_mb} MB of its "
                          "target. Nothing ran.",
    "limit_unwatched": "What it used could not be measured any more, so it was ended with all it started.",
}


@dataclass(frozen=True)
class TargetLimits:
    """The limits of one target; None is none of the owner's, so what the target has by itself holds."""

    timeout_s: int | None = None
    lifetime_minutes: int | None = None
    cpus: int | None = None
    memory_mb: int | None = None
    processes: int | None = None
    storage_mb: int | None = None
    #: For a container: one that stays between commands, with a folder of its own (``docker_session.py``).
    session: bool = False

    def __post_init__(self) -> None:
        if (why := problem(self.shown())) is not None:
            raise ValueError(why)

    def shown(self) -> dict[str, Any]:
        """Those that are set."""
        return {field.name: value for field in fields(self) if (value := getattr(self, field.name)) not in (None, False)}

    @property
    def watched(self) -> bool:
        """Whether a command on this computer needs a :class:`Watch`: also for its time alone, so that what it
        started ends with it. Windows is held to its times by the hub as it was before."""
        return os.name == "posix" and any(value is not None for value in (
            self.timeout_s, self.cpus, self.memory_mb, self.processes, self.storage_mb))

    def seconds(self, asked: int | None) -> int | None:
        """The time of a command that asks for *asked*: at most the limit, and the limit when it asks for none. A
        transport that has a time of its own puts that in place of None first."""
        if self.timeout_s is None or asked is not None and type(asked) is not int:
            return asked
        return self.timeout_s if asked is None else min(asked, self.timeout_s)

    def minutes(self, asked: int | None) -> int | None:
        if asked is None or self.lifetime_minutes is None or type(asked) is not int:
            return asked
        return min(asked, self.lifetime_minutes)


def problem(limits: Mapping[str, Any]) -> str | None:
    """Why *limits* are none, or None. Says nothing of whether a target can hold them."""
    for name, value in limits.items():
        if name == "session":
            if type(value) is not bool:
                return "session is true or false"
        elif name not in RANGES:
            return f"there is no limit named {str(name)[:40]!r}"
        elif type(value) is not int or not RANGES[name][0] <= value <= RANGES[name][1]:
            low, high = RANGES[name]
            return f"{name} is a whole number from {low} to {high}"
    return None


def _psutil() -> Any:
    try:
        import psutil

        return psutil
    except ImportError:
        return None


def supported(backend: str, *, session: bool = False) -> tuple[str, ...]:
    """The limits a target of *backend* can hold, here and now."""
    if backend == "docker":
        kept = ("storage_mb", "lifetime_minutes") if session else ()
        return ("timeout_s", "cpus", "memory_mb", "processes", *kept, "session")
    if backend == "ssh":
        return ("timeout_s", "lifetime_minutes")
    found = ["timeout_s", "lifetime_minutes"]
    if os.name == "posix" and (os.path.isdir("/proc/self") or _psutil() is not None):
        found += ["memory_mb", "processes", "storage_mb"]
        if hasattr(os, "sched_setaffinity"):
            found.append("cpus")
    return tuple(found)


def unsupported(backend: str, limits: TargetLimits) -> str:
    """A limit of *limits* that a target of *backend* cannot hold, in a sentence, or ""."""
    can = supported(backend, session=limits.session)
    wrong = [name for name in limits.shown() if name not in can]
    if not wrong:
        return ""
    if backend != "docker" and limits.session:
        return "Only a container keeps a session."
    if backend == "docker":
        return (f"{', '.join(wrong)} needs a container that stays between commands. One that ends with its command keeps "
                "no files and lives as long as its time limit.")
    where = "Another machine" if backend == "ssh" else "This computer"
    return f"{where} cannot be held to {', '.join(wrong)}. A container can."


# ── a folder ─────────────────────────────────────────────────────────────────

def folder_size(folder: str | Path) -> tuple[int, int] | None:
    """``(bytes on the disk, size of its largest file)`` of all below *folder*, no link followed; None when it
    has more than :data:`MOST_FILES` entries or a part that cannot be read. Blocking."""
    total = largest = count = 0
    todo, seen = [str(folder)], set()
    while todo:
        try:
            entries = os.scandir(todo.pop())
        except FileNotFoundError:                    # gone since
            continue
        except OSError:                              # what cannot be looked into is not measured
            return None
        with entries:
            for entry in entries:
                count += 1
                if count > MOST_FILES:
                    return None
                with contextlib.suppress(OSError):
                    info = entry.stat(follow_symlinks=False)
                    if entry.is_dir(follow_symlinks=False):
                        todo.append(entry.path)
                    elif info.st_nlink > 1:            # one file under two names is there once
                        if (info.st_dev, info.st_ino) in seen:
                            continue
                        seen.add((info.st_dev, info.st_ino))
                    total += info.st_blocks * 512 if hasattr(info, "st_blocks") else info.st_size
                    largest = max(largest, info.st_size)
    return total, largest


# ── the processes of one command ─────────────────────────────────────────────

def _table() -> dict[int, tuple[int, int, str]]:
    """``{pid: (its parent, its session, its start)}`` of what runs on this computer (POSIX)."""
    found: dict[int, tuple[int, int, str]] = {}
    if os.path.isdir("/proc/self"):
        for name in os.listdir("/proc"):
            if name.isdigit():
                with contextlib.suppress(OSError, IndexError, ValueError):
                    words = Path(f"/proc/{name}/stat").read_text(encoding="ascii", errors="replace").rpartition(")")[2].split()
                    if words[0] not in "ZX":
                        found[int(name)] = int(words[1]), int(words[3]), words[19]
        return found
    psutil = _psutil()
    for proc in psutil.process_iter() if psutil is not None else ():
        with contextlib.suppress(Exception):
            if proc.status() != psutil.STATUS_ZOMBIE:
                found[proc.pid] = proc.ppid(), os.getsid(proc.pid), str(proc.create_time())
    return found


def _memory(pids: Iterable[int]) -> int:
    """What *pids* hold together; memory they share is counted once."""
    alone = shared = 0
    page = os.sysconf("SC_PAGE_SIZE")
    for pid in pids:
        try:
            words = Path(f"/proc/{pid}/statm").read_text(encoding="ascii").split()
            alone, shared = alone + (int(words[1]) - int(words[2])) * page, max(shared, int(words[2]) * page)
        except (OSError, IndexError, ValueError):
            if (psutil := _psutil()) is not None and not os.path.isdir("/proc/self"):
                with contextlib.suppress(Exception):
                    alone += psutil.Process(pid).memory_info().rss
    return alone + shared


def _written(pids: Iterable[int]) -> int:
    """What *pids*, and the children they waited for, wrote to the disk and did not take back (Linux)."""
    total = 0
    for pid in pids:
        with contextlib.suppress(OSError, ValueError):
            rows = dict(line.split(": ") for line in Path(f"/proc/{pid}/io").read_text(encoding="ascii").splitlines())
            total += int(rows["write_bytes"]) - int(rows["cancelled_write_bytes"])
    return total


class Watch:
    """One command on this computer, and what it uses. Everything here blocks; call it from a thread.

    Its processes are those of the session it began, and what they start, also where that leaves the session."""

    def __init__(self, limits: TargetLimits, folder: str | Path) -> None:
        self.limits, self._folder = limits, folder
        self._size = folder_size(folder) if limits.storage_mb is not None else None
        self._grown, self._measure_at = 0, 0.0
        self._known: dict[int, str] = {}
        self._others: dict[int, tuple[str, int]] = {}      # those that are not its own: start, how often asked
        self._leader, self._mark = 0, ""

    @property
    def blind(self) -> bool:
        """Whether nothing can tell what the command writes: its folder is not measurable, and the system does not say."""
        return self.limits.storage_mb is not None and self._size is None and not os.path.exists("/proc/self/io")

    def launch(self, argv: list[str]) -> list[str]:
        """The command line that becomes *argv* with the limits the kernel holds."""
        limits, data, file = self.limits, 0, 0
        if limits.memory_mb is not None:
            # What a process reserves is more than what it uses. This stops one that takes much at once,
            # before it is looked at.
            data = (limits.memory_mb * 2 + 512) * MB
        if limits.storage_mb is not None and self._size is not None:
            file = limits.storage_mb * MB + self._size[1]                 # one that is there may be added to
        return [sys.executable, "-I", "-S", str(Path(__file__).with_name("limit_launch.py")),
                str(limits.cpus or 0), str(data), str(file), *argv]

    def began(self, pid: int, mark: str) -> None:
        self._leader, self._mark = pid, mark

    def _members(self) -> set[int]:
        if not self._leader:
            return set()
        table = _table()
        mine = {pid for pid, (_, session, start) in table.items() if session == self._leader or self._known.get(pid) == start}
        while more := {pid for pid, (parent, _, _) in table.items() if parent in mine and pid not in mine}:
            mine |= more
        # One that left the session and whose parent ended between two looks is known by its mark alone. Asked
        # twice: a program that is just being started has no environment to read yet.
        from .processes import _has_mark

        others: dict[int, tuple[str, int]] = {}
        for pid in table.keys() - mine:
            start, asked = table[pid][2], self._others.get(pid, ("", 0))
            times = asked[1] if asked[0] == start else 0
            if times < 2 and _has_mark(pid, self._mark):
                mine.add(pid)
            else:
                others[pid] = start, min(times + 1, 2)
        self._others = others
        self._known = {pid: table[pid][2] for pid in mine}
        return mine

    def over(self) -> str:
        """Why the command has to end (a key of :data:`SAID`), or ""."""
        try:
            return self._over()
        except Exception:
            logger.warning("a command of a limited target could not be measured and is ended", exc_info=True)
            return "limit_unwatched"

    def _over(self) -> str:
        limits, mine = self.limits, self._members()
        if limits.processes is not None and len(mine) > limits.processes:
            return "processes_limit"
        if limits.memory_mb is not None and _memory(mine) > limits.memory_mb * MB:
            return "memory_limit"
        if limits.storage_mb is not None:
            began = time.monotonic()
            if self._size and began >= self._measure_at:
                self._grown = size[0] - self._size[0] if (size := folder_size(self._folder)) else 0
                self._measure_at = time.monotonic() + 10 * (time.monotonic() - began)      # a large folder less often
            if max(_written(mine), self._grown) > limits.storage_mb * MB:
                return "storage_limit"
        return ""

    def overgrown(self) -> bool:
        """Whether its folder grew past the storage, asked once more when it is over: it may have been quicker
        than a look."""
        if not self._size or (size := folder_size(self._folder)) is None:
            return False
        return size[0] - self._size[0] > self.limits.storage_mb * MB

    def end(self) -> None:
        """Kill all of it, and what went on without it (its mark in the environment tells that)."""
        from .processes import _has_mark

        left = self._members() | {pid for pid in _table() if _has_mark(pid, self._mark)}
        for _ in range(20):                          # again for one that began meanwhile
            with contextlib.suppress(OSError):
                os.killpg(self._leader, signal.SIGKILL)
            for pid in left:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)
            if not (left := self._members()):
                return

    def said(self, reason: str) -> str:
        return SAID[reason].format(**self.limits.shown())


def end_program(pid: int, mark: str, *, running: bool) -> None:
    """Kill the program *pid* and all it started, also what moved into a group or a session of its own (POSIX;
    blocks). *running*: the program itself has not been waited for, so its number is still its own."""
    watch = Watch(TargetLimits(), "")
    watch.began(pid, mark)
    if running and (row := _table().get(pid)) is not None:
        watch._known = {pid: row[2]}
    watch.end()


def program_problem(argv: list[str], folder: Path, env: Mapping[str, str]) -> str:
    """Why *argv* cannot be started, as a direct start would say it: the launcher starts always."""
    if shutil.which(argv[0] if os.sep not in argv[0] else str(folder / argv[0]), path=env.get("PATH")) is not None:
        return ""
    there = os.sep in argv[0] and (folder / argv[0]).is_file()
    return "executable_not_permitted" if there else "executable_not_found"


__all__ = ["LOOK_SECONDS", "MB", "RANGES", "SAID", "SESSION_MINUTES", "TargetLimits", "Watch", "folder_size", "problem", "program_problem",
           "supported", "unsupported"]
