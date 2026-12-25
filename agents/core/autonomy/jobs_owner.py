"""Which process owns a profile's scheduler, proved by an OS lock and a process identity.

The lock answers *whether* a live process owns the scheduler: the system frees it when
that process ends, however it ends. The record next to it answers *which* one. A PID alone
is no proof, because a later process can get the same number, so the record also keeps the
process start marker. Nothing here ever breaks another process's lock.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import sys
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path

from agents.core import exec_cache, owner_clock
from agents.core.persistence.json_store import atomic_write_json
from agents.core.vault import VaultError, _file_lock_os

from .run_barriers import default_pid_probe

logger = logging.getLogger(__name__)

STALE_S = 45
_MAX_RECORD = 4096
# Tells this process from an earlier one where the system gives no start marker.
_INSTANCE = uuid.uuid4().hex
# Shared, so that two readers in one process never mistake each other for another owner.
_MUTEX = threading.Lock()
_BUSY = {errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES, errno.EDEADLK}


def _started_at(start: str) -> str | None:
    """The start marker as a UTC time, or None where the system does not give one."""
    try:
        if os.name == "nt":
            seconds = int(start) / 10_000_000 - 11_644_473_600
        elif sys.platform == "darwin":
            seconds = float(start)              # the time itself (exec_cache)
        else:
            lines = Path("/proc/stat").read_text(encoding="ascii", errors="replace").splitlines()
            boot = next(int(line.split()[1]) for line in lines if line.startswith("btime "))
            seconds = boot + int(start) / os.sysconf("SC_CLK_TCK")
        return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds")
    except (OSError, ValueError, IndexError, StopIteration, OverflowError):
        return None


def _role() -> str:
    """``hub``, ``coordinator`` (scripts/coordinator.py) or "" for any other process.

    The shipped Docker and systemd installs run the first two on one profile. A second hub
    cannot start there (install_identity.acquire_hub_lock)."""
    from agents.core import backup, install_identity

    if install_identity.holds_hub_lock():
        return "hub"
    return "coordinator" if backup.holds_runtime_mark() else ""


def process_identity() -> dict:
    pid = os.getpid()
    start = exec_cache._start_token(pid)
    return {"pid": pid, "start": start, "boot": exec_cache._boot_id(), "ns": exec_cache._pid_ns(),
            "instance": _INSTANCE, "role": _role(), "process_started_at": _started_at(start)}


def _time(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else None


def parse_record(text: str | None) -> dict | None:
    """A saved identity with every field checked, or None when it cannot be trusted."""
    try:
        raw = json.loads(text or "")
    except (ValueError, RecursionError):
        return None
    if not isinstance(raw, dict) or type(raw.get("pid")) is not int or not 0 < raw["pid"] < 2**31:
        return None
    record = {"pid": raw["pid"]}
    for name in ("start", "boot", "ns", "instance"):
        value = raw.get(name, "")
        if not isinstance(value, str) or len(value) > 100:
            return None
        record[name] = value
    record["role"] = raw["role"] if raw.get("role") in ("hub", "coordinator") else ""
    for name in ("process_started_at", "claimed_at", "beat_at", "released_at"):
        moment = _time(raw.get(name))
        record[name] = moment.isoformat() if moment else None
    return record


def process_state(record: dict | None, *, locked: bool = False) -> str:
    """``verified``, ``gone``, ``reused`` or ``unverified``: never "gone" without proof."""
    if record is None:
        return "unverified"
    if record["instance"] == _INSTANCE and record["pid"] == os.getpid():
        return "verified"
    found = default_pid_probe({**record, "target": record["pid"]})
    if found == "ns":
        # Another boot ended that process, unless the lock shows that it runs elsewhere.
        boot = exec_cache._boot_id()
        return "gone" if not locked and boot and record["boot"] not in {"", boot} else "unverified"
    return {"alive": "verified", "dead": "gone", "reused": "reused"}.get(found, "unverified")


def interrupted_by(saved: str | None) -> str:
    """The process that claimed an interrupted run, for its history entry."""
    record = parse_record(saved)
    if record is None:
        return "The process that claimed it was not recorded"
    started = record["process_started_at"]
    name = {"hub": "a hub, ", "coordinator": "the runtime coordinator, "}.get(record["role"], "")
    who = f"It was claimed by {name}PID {record['pid']}" + (f", started {started}" if started else "")
    return f"{who}. " + {
        "gone": "That process has ended",
        "reused": "That process has ended and its PID now belongs to another one",
        "verified": "That process still runs but no longer holds this job",
    }.get(process_state(record), "Whether that process ended could not be verified")


_OTHER = {"hub": "the hub", "coordinator": "the runtime coordinator"}


def _expected(owner: dict) -> bool:
    """A hub and the runtime coordinator share a profile on purpose, whichever owns it."""
    pair = owner["role"] == "coordinator" or (owner["role"] == "hub" and _role() == "coordinator")
    return owner["state"] == "other_process" and pair and not owner["stale"]


def _advice(owner: dict) -> str | None:
    """What to do about another owner, or None when there is nothing to do."""
    if owner["state"] != "other_process" or owner["expected"]:
        return None
    if owner["role"] == "coordinator":
        # Its supervisor starts it again, so stopping the PID would change nothing.
        seen = f"since {owner_clock.stamp(owner['beat_at'])}" if owner["beat_at"] else "yet"
        return (f"It has sent no heartbeat {seen}. Restart its service: jarvis-runtime, or runtime-coordinator "
                "in Docker. To run without it, set JARVIS_RUNTIME_COORDINATOR=0 before that restart")
    target = f"PID {owner['pid']}" if owner["pid"] is not None else "the other process that uses this data folder"
    return (f"Stop {target} if you did not start it. Until then each scheduled time still runs once, "
            "in whichever process reaches it first")


def _summary(owner: dict) -> str:
    """One plain line for the terminal, the chat command and the doctor."""
    pid = owner["pid"]
    who = f"PID {pid}" if pid is not None else "a process without a readable record"
    if pid is not None and owner["process_started_at"]:
        who += f", started {owner_clock.stamp(owner['process_started_at'])}"
    note = {"gone": "that process has ended", "reused": "that PID now belongs to another process",
            "unverified": "its identity could not be verified"}.get(owner["process"] or "")
    who += f" ({note})" if note else ""
    return {"this_process": f"this hub owns the scheduler: {who}",
            "other_process": f"{_OTHER.get(owner['role'], 'another process')} owns this profile's scheduler: {who}",
            "unowned": "no process owns the scheduler" + (f"; last owner {who}" if pid is not None else ""),
            }.get(owner["state"], "scheduler ownership could not be verified on this disk")


def _report(state: str, record: dict | None, process: str | None) -> dict:
    fields = ("pid", "role", "process_started_at", "claimed_at", "released_at", "beat_at")
    report = {"state": state, "process": process, **{name: (record or {}).get(name) for name in fields},
              "age_s": None, "stale": True, "recorded": False, "expected": False, "advice": None}
    return {**report, "summary": _summary(report)}


def unverified_report() -> dict:
    return _report("unverified", None, None)


class SchedulerOwner:
    """One per scheduler. Holds the profile's lock from claim to release."""

    def __init__(self, store_path: str | Path) -> None:
        path = Path(store_path)
        self._lock_path = path.with_name(path.name + ".scheduler-owner")
        self._record_path = path.with_name(path.name + ".scheduler-owner.json")
        self._held = None
        self._record: dict = {}
        self._recorded = False
        self._active = False

    def _acquire(self):
        """``(lock, "held")``, ``(None, "busy")`` or ``(None, "unsupported")``."""
        lock = _file_lock_os(self._lock_path, timeout=0)
        try:
            lock.__enter__()
        except VaultError as exc:
            busy = getattr(exc.__cause__, "errno", None) in _BUSY and "timed out" in str(exc)
            return None, "busy" if busy else "unsupported"
        except OSError:
            return None, "unsupported"
        return lock, "held"

    def _save(self, **changes) -> None:
        self._record.update(changes)
        try:
            atomic_write_json(self._record_path, self._record)
            self._recorded = True
        except Exception:
            # The lock still proves ownership. Diagnostics report the missing record.
            if self._recorded:
                logger.warning("Scheduler owner record could not be saved")
            self._recorded = False

    def claim(self) -> bool:
        """Take ownership now if no other process has it, and keep asking on every beat."""
        self._active = True
        return self.beat()

    def beat(self) -> bool:
        """Refresh the heartbeat. True only when this call took the ownership."""
        with _MUTEX:
            if not self._active:
                return False
            taken = False
            if self._held is None:
                self._held, _ = self._acquire()
                if self._held is None:
                    return False
                taken = True
                self._record = {**process_identity(), "claimed_at": datetime.now(UTC).isoformat()}
            self._save(beat_at=datetime.now(UTC).isoformat())
            return taken

    @property
    def held(self) -> bool:
        return self._held is not None

    def release(self) -> None:
        with _MUTEX:
            self._active = False
            if self._held is None:
                return
            self._save(released_at=datetime.now(UTC).isoformat())
            lock, self._held = self._held, None
            try:
                lock.__exit__(None, None, None)
            except OSError:
                logger.warning("Scheduler owner lock could not be released cleanly")

    def _probe(self) -> str:
        """Who holds the lock right now, without keeping it or creating its file."""
        if not os.path.lexists(self._lock_path):
            return "free"
        lock, found = self._acquire()
        if lock is not None:
            lock.__exit__(None, None, None)
            return "free"
        return found

    def read(self) -> dict:
        with _MUTEX:
            held, recorded, record = self._held is not None, self._recorded, dict(self._record)
            found = "held" if held else self._probe()
        if held:
            # Shown from memory, so a damaged file cannot misname the process that answers.
            record = parse_record(json.dumps(record))
        else:
            try:
                with self._record_path.open("rb") as handle:
                    record = parse_record(handle.read(_MAX_RECORD).decode("utf-8", errors="replace"))
            except OSError:
                record = None
        locked = found in {"held", "busy"}
        process = process_state(record, locked=locked)
        if locked and record is not None and record["released_at"]:
            process = "unverified"      # a new owner has the lock but has not signed in yet
        mine = process == "verified" and record["pid"] == os.getpid()
        state = {"free": "unowned", "unsupported": "unverified"}.get(
            found, "this_process" if held or mine else "other_process")
        beat = _time(record["beat_at"]) if record else None
        age = (datetime.now(UTC) - beat).total_seconds() if beat else None
        report = _report(state, record, process if record else None)
        report.update(age_s=int(age) if age is not None and age >= 0 else None,
                      stale=age is None or not 0 <= age < STALE_S,
                      recorded=recorded if held else record is not None)
        report["expected"] = _expected(report)
        report["advice"] = _advice(report)
        return report
