"""H082 — why each run of the hub ended, and a stop for a restart loop.

Hermes keeps a lifecycle ledger: a record that says ``running`` while the gateway lives and
is rewritten at every exit path, so a start that finds ``running`` knows the previous run
died without reaching any of them. Nerva's service units restart the hub on failure
(systemd ``Restart=on-failure``, NSSM, launchd ``KeepAlive``), and ``RestartSec=5`` keeps
systemd's own start limit (five starts in ten seconds) from ever tripping: a hub that
failed every start was started again every few seconds, for ever, and nothing said how
each run had ended. This module is the ledger and the guard, in ``<data root>/lifecycle.json``
(the last :data:`MAX_LIVES` runs; a backup never carries it and a restore keeps the live one):

- **One record per run.** ``serve.main`` opens it with :func:`begin` once it holds
  ``hub.lock``, so only the one hub of a data root writes it. The record says ``running``,
  ``stopping`` once a graceful stop begins, then how the run ended: ``stopped`` (and the
  signal), ``restarting`` (the hub restarted itself, and why), ``interrupted`` (Ctrl-C),
  ``refused`` (the configuration; its text is never stored), ``startup_failed``, ``failed``
  (another exit status) or ``crashed`` (the exception's type only; the traceback is in the
  log). A run that reaches none of these leaves ``running`` or ``stopping`` behind, and the
  next start names it: ``unrecorded`` (killed — SIGKILL, the out-of-memory killer, the
  service manager's watchdog — or a native crash; the memory the H161 watch last saw in
  that run is quoted), ``stop_unfinished`` (killed while it stopped: the stop timeout), or
  ``machine_restarted`` (a later kernel boot: a power loss or a hard reset).
- **A restart loop is stopped.** When the last :data:`LOOP_ENDS` runs all ended abnormally
  (:data:`ABNORMAL`), each within :data:`CHAIN_S` seconds of its own start, the next start
  records ``loop_stopped`` and leaves with status 0 before the server, the channels or any
  job start. NSSM (``AppExit 0 Exit``) and launchd (``SuccessfulExit: false``) do not start a
  hub that exited 0. The shipped systemd units (``Type=notify``, ``Restart=on-failure``)
  count an exit before ``READY=1`` as a failed start and restart it whatever its status, so
  ``serve.py`` first tells systemd ``READY=1``, then ``STOPPING=1``
  (:func:`agents.core.sd_notify.ready_then_stopping`): the exit 0 is then a success, which
  is not restarted. Status 78 stays reserved for a refused configuration (H089). The start
  after the stop — the owner's, or a reboot's — finds ``loop_stopped`` last and gets a fresh
  budget. Docker's ``restart: unless-stopped`` restarts any exit: there the stop interrupts
  the cycle only.
- **A broken ledger is evidence of nothing.** An unreadable, oversized or linked file is set
  aside as ``lifecycle.json.unreadable`` and a new one begun; a record that is not a run is
  dropped; a write that fails is logged. The guard stops a start only on a readable record
  of a loop: a broken diagnostic never keeps a healthy hub from starting.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.lifecycle_ledger")

LEDGER_NAME = "lifecycle.json"
UNREADABLE_SUFFIX = ".unreadable"
MAX_LIVES = 20
MAX_BYTES = 64 * 1024
#: A restart loop: this many runs in a row ended abnormally ...
LOOP_ENDS = 5
#: ... each within this many seconds of its own start (the next run's start).
CHAIN_S = 600.0
DETAIL_CHARS = 160
ABNORMAL = frozenset({"startup_failed", "failed", "crashed", "unrecorded"})
_UNFINISHED = ("running", "stopping")

_WORDS = {
    "running": "was still running",
    "stopping": "was stopping",
    "stopped": "stopped",
    "restarting": "restarted itself",
    "interrupted": "was interrupted (Ctrl-C)",
    "refused": "refused its configuration",
    "startup_failed": "did not start",
    "failed": "exited with an error",
    "crashed": "crashed",
    "unrecorded": ("ended without a record: killed (SIGKILL, the out-of-memory killer or the "
                   "service manager's watchdog) or a native crash"),
    "stop_unfinished": "was killed while it was stopping (the stop did not finish in time)",
    "machine_restarted": "ended with the machine (a power loss or a restart without a clean stop)",
    "loop_stopped": "stopped a restart loop",
}


def current_boot_id() -> str:
    """The kernel's boot id (H161's reading): a run left on an earlier boot went with it."""
    from .resource_pressure import current_boot_id as boot_id

    return boot_id()


def ledger_path() -> Path:
    from .paths import data_path

    return data_path(LEDGER_NAME)


def _clip(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text[:DETAIL_CHARS]


def _when(stamp: Any) -> str:
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        return "at an unknown time"
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp))
    except (OverflowError, OSError, ValueError):
        return "at an unknown time"


def _is_record(life: Any) -> bool:
    """A run's record as this module writes it: anything else is dropped, never trusted."""
    return (isinstance(life, dict) and isinstance(life.get("how", ""), str)
            and isinstance(life.get("phase", ""), str))


def _time(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def describe(life: dict) -> str:
    """One run's ending in words: ``did not start (exit status 3)``."""
    how = str(life.get("how") or "")
    words = _WORDS.get(how, f"ended ({_clip(how) or 'unknown'})")
    detail = _clip(life.get("detail"))
    if detail:
        words += f" ({detail})"
    status = life.get("status")
    if type(status) is int and status != 0 and how not in ("restarting", "interrupted"):
        words += f", exit status {status}"
    return words


def _loop(lives: list[dict], now: float) -> list[dict]:
    """The last :data:`LOOP_ENDS` runs, oldest first, when they form a restart loop."""
    streak: list[dict] = []
    later = now
    for life in reversed(lives):
        started = _time(life.get("started_at"))
        if life.get("how") not in ABNORMAL or started is None or not 0 <= later - started <= CHAIN_S:
            return []
        streak.append(life)
        if len(streak) >= LOOP_ENDS:
            return list(reversed(streak))
        later = started
    return []


@dataclass(frozen=True)
class Verdict:
    """What :meth:`Ledger.begin` found: how the previous run ended, and a loop to stop."""

    previous: dict | None
    loop: list[dict] = field(default_factory=list)
    note: str = ""

    @property
    def stop(self) -> bool:
        return bool(self.loop)

    @property
    def abnormal(self) -> bool:
        return self.previous is not None and self.previous.get("how") in ABNORMAL

    def report(self) -> str:
        lines = [f"Nerva: {self.note}"] if self.note else []
        if self.previous is not None:
            lines.append(f"Nerva: the previous run (pid {self.previous.get('pid')}, started "
                         f"{_when(self.previous.get('started_at'))}) {describe(self.previous)}.")
        if self.loop:
            lines.append(f"Nerva stopped a restart loop: its last {len(self.loop)} runs each ended "
                         f"abnormally within {int(CHAIN_S // 60)} minutes of starting:")
            lines.extend(f"  {_when(life.get('started_at'))}  pid {life.get('pid')}  {describe(life)}"
                         for life in self.loop)
            lines.append("It leaves with status 0 (systemd is told it started first), which the service "
                         "managers Nerva installs (systemd, NSSM, launchd) do not restart; Docker's "
                         "`restart: unless-stopped` does. "
                         "Find the cause in the log of those runs (`nerva logs -n 100`), fix it, then "
                         "start Nerva again: that start is allowed. `python serve.py --safe-mode` starts "
                         "it without your customizations.")
        return "\n".join(lines)


class Ledger:
    """The ledger of one data root, as one run (``pid``) sees it."""

    def __init__(self, path: Path | str, *, pid: int | None = None,
                 clock: Callable[[], float] = time.time, boot_id: str | None = None) -> None:
        self.path = Path(path)
        self.pid = os.getpid() if pid is None else pid
        self.clock = clock
        self.boot_id = boot_id
        self.started_at: float | None = None
        self._phase = ""                          # "" until begin(), then running/stopping/ended
        self._lock = threading.Lock()

    # ── the file ─────────────────────────────────────────────────────────────

    def _set_aside(self, why: str) -> str:
        aside = self.path.with_name(self.path.name + UNREADABLE_SUFFIX)
        try:
            os.replace(self.path, aside)
        except OSError:
            return f"the lifecycle record {self.path.name} is {why}; a new one is begun"
        return f"the lifecycle record was {why}; it was set aside as {aside.name} and a new one begun"

    def _load(self) -> tuple[list[dict], str]:
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        except FileNotFoundError:
            return [], ""
        except OSError:
            return [], self._set_aside("unreadable")
        try:
            with os.fdopen(fd, "rb") as handle:
                raw = handle.read(MAX_BYTES + 1)
        except OSError:
            return [], self._set_aside("unreadable")
        data = None
        if len(raw) <= MAX_BYTES:
            with contextlib.suppress(UnicodeDecodeError, ValueError, RecursionError):
                data = json.loads(raw.decode("utf-8"))
        lives = data.get("lives") if isinstance(data, dict) else None
        if not isinstance(lives, list):
            return [], self._set_aside("unreadable" if len(raw) <= MAX_BYTES else "too large")
        return [life for life in lives if _is_record(life)][-MAX_LIVES:], ""

    def _store(self, lives: list[dict]) -> bool:
        payload = json.dumps({"version": 1, "lives": lives[-MAX_LIVES:]}, sort_keys=True)
        tmp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".lifecycle-", suffix=".tmp", dir=str(self.path.parent))
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
            return True
        except OSError as exc:
            logger.warning("the lifecycle ledger %s could not be written (%s)", self.path, type(exc).__name__)
            if tmp is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
            return False

    # ── a run ────────────────────────────────────────────────────────────────

    def _settle(self, lives: list[dict], boot: str) -> None:
        """Name every earlier run that never wrote how it ended."""
        for index, life in enumerate(lives):
            if life.get("phase") not in _UNFINISHED:
                continue
            after = lives[index + 1].get("boot") if index + 1 < len(lives) else boot
            before = life.get("boot")
            if life.get("phase") == "stopping":
                how, detail = "stop_unfinished", _clip(life.get("detail"))
            elif all(isinstance(b, str) and b and b != "unknown" for b in (before, after)) and before != after:
                how, detail = "machine_restarted", ""
            else:
                how, detail = "unrecorded", self._memory_hint(life)
            life.update(phase="ended", how=how, detail=detail, status=None, ended_at=None)

    def _memory_hint(self, life: dict) -> str:
        """What H161's memory watch last saw in that run, when it never stopped cleanly."""
        try:
            from .resource_pressure import LEVEL_NAMES, STATE_FILE

            raw = (self.path.parent / STATE_FILE).read_bytes()[:MAX_BYTES + 1]
            state = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_BYTES else None
        except (OSError, ValueError, RecursionError, ImportError):
            return ""
        if not isinstance(state, dict) or state.get("pid") != life.get("pid") or state.get("clean_shutdown") is not False:
            return ""
        level = LEVEL_NAMES.get(state.get("memory_level")) if type(state.get("memory_level")) is int else None
        if level is None:
            return ""
        return f"memory was {level} when last sampled: likely the out-of-memory killer"

    def begin(self) -> Verdict:
        """Open this run's record; say how the previous run ended and whether to stop."""
        with self._lock:
            now = self.clock()
            boot = self.boot_id if self.boot_id is not None else current_boot_id()
            self.boot_id = boot
            lives, note = self._load()
            self._settle(lives, boot)
            previous = dict(lives[-1]) if lives else None
            loop = [dict(life) for life in _loop(lives, now)]
            life = {"pid": self.pid, "started_at": now, "boot": boot, "phase": "running", "how": "running",
                    "detail": "", "status": None, "ended_at": None}
            if loop:
                life.update(phase="ended", how="loop_stopped", status=0, ended_at=now,
                            detail=f"the last {len(loop)} runs ended abnormally")
            lives.append(life)
            self._store(lives)
            self.started_at = now
            self._phase = "ended" if loop else "running"
            return Verdict(previous=previous, loop=loop, note=note)

    def _update(self, fields: dict) -> bool:
        lives, _ = self._load()
        for life in reversed(lives):
            if life.get("pid") == self.pid and life.get("started_at") == self.started_at:
                life.update(fields)
                break
        else:   # the file was removed or set aside meanwhile: this run's record starts again
            lives.append({"pid": self.pid, "started_at": self.started_at, "boot": self.boot_id, **fields})
        return self._store(lives)

    def stopping(self, cause: str = "") -> bool:
        """A graceful stop has begun: a run killed from here on is named ``stop_unfinished``."""
        with self._lock:
            if self._phase != "running":
                return False
            self._phase = "stopping"
            return self._update({"phase": "stopping", "how": "stopping", "detail": _clip(cause)})

    def end(self, how: str, *, detail: str = "", status: int | None = None) -> bool:
        """How this run ended; the first ending is the one kept."""
        with self._lock:
            if self._phase not in ("running", "stopping"):
                return False
            self._phase = "ended"
            return self._update({"phase": "ended", "how": how, "detail": _clip(detail),
                                 "status": status, "ended_at": self.clock()})


#: The ledger this process opened (``serve.main``); None in every other process.
_current: Ledger | None = None


def begin(path: Path | str | None = None) -> Verdict:
    """Open the hub's ledger (``serve.main``, holding ``hub.lock``). Never raises: a ledger
    that cannot be opened is said, and the start goes on unchecked and unrecorded."""
    global _current
    try:
        ledger = Ledger(ledger_path() if path is None else path)
        verdict = ledger.begin()
    except Exception as exc:  # noqa: BLE001 - a diagnostic must never keep the hub from starting
        logger.warning("the lifecycle ledger could not be opened", exc_info=True)
        return Verdict(previous=None, note=f"the lifecycle record could not be opened ({type(exc).__name__}); "
                                           "this run is not recorded or checked for a restart loop")
    _current = ledger
    return verdict


def stopping(cause: str = "") -> bool:
    ledger = _current
    if ledger is None:
        return False
    try:
        return ledger.stopping(cause)
    except Exception:  # noqa: BLE001 - advisory: a stop is never held up by its record
        logger.warning("the lifecycle ledger could not record a stop", exc_info=True)
        return False


def end(how: str, *, detail: str = "", status: int | None = None) -> bool:
    """Record how this run ended; a no-op unless this process opened the ledger."""
    ledger = _current
    if ledger is None:
        return False
    try:
        return ledger.end(how, detail=detail, status=status)
    except Exception:  # noqa: BLE001 - advisory: the exit is never held up by its record
        logger.warning("the lifecycle ledger could not record how this run ended", exc_info=True)
        return False


def _exit_ending(code: Any) -> tuple[str, int]:
    if code is None or code == 0:
        return "stopped", 0
    if type(code) is int:
        return ("interrupted" if code == 130 else "failed"), code
    return "failed", 1          # SystemExit("message"): Python prints it and leaves with 1


@contextlib.contextmanager
def recording() -> Iterator[None]:
    """Around the entry point: the way out that no earlier record named."""
    try:
        yield
    except SystemExit as stop:
        how, status = _exit_ending(stop.code)
        end(how, status=status)
        raise
    except BaseException as exc:
        end("crashed", detail=type(exc).__name__, status=1)   # the type only; the log has the rest
        raise
    else:
        end("stopped", status=0)


__all__ = [
    "ABNORMAL", "CHAIN_S", "LEDGER_NAME", "LOOP_ENDS", "MAX_LIVES", "Ledger", "Verdict", "begin",
    "current_boot_id", "describe", "end", "ledger_path", "recording", "stopping",
]
