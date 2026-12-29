"""H082 — why each run of the hub ended, and stopping a crash cycle.

"Why did it die?" is the first question an always-on hub gets asked, and the answer used
to be whatever the terminal still showed. ``serve.py`` now keeps one small file per run in
``<data root>/lifecycle/`` (the last :data:`KEEP_RUNS`), written from its first lines:

* a run that can still speak writes its own ending: the signal that stopped it, the
  restart it asked for, the exit status, a refused configuration, or the exception's type
  and place (never its text, which may quote private data);
* a run that could not (SIGKILL, the kernel's OOM killer, a native crash, the service
  manager's watchdog) is closed by the next start (:func:`begin`), from what is left: the
  fault file Python's ``faulthandler`` wrote on a fatal signal, the kernel's count of OOM
  kills (``/proc/vmstat``), a machine reboot (the boot id), a stop that was asked for but
  did not finish. When nothing says more, the record says exactly that.

**The crash cycle.** A service manager restarts a hub that crashes, for ever, every few
seconds. After two such endings in a row a start first waits, longer each time
(:data:`CYCLE_WAITS_S`, five minutes in all), so a cause that passes by itself has time to
pass. When the last :data:`CYCLE_LIMIT` runs a service manager started all ended abnormally,
each within :data:`CYCLE_GAP_S` of the next start, this start does not go on: it names the
last causes and leaves with 78, which the shipped units do not respawn on (0 under launchd,
as ``boot_refusal``). A container's restart policy respawns on every status, so there the
process stays, serving nothing and unhealthy, until it is stopped. Nothing is deleted.

Four rules keep the guard from holding back a healthy hub:

* only runs a service manager started count, and only such a start waits or is stopped. A
  terminal or the desktop app may end the hub without a word (a closed window,
  ``TerminateProcess``), and a person starting it again is not a cycle;
* a start that could not get its port, its address or its data root (:data:`BLOCKED`) is
  not a crash: another program holds it, or the network is not up yet. The manager keeps
  trying, for as long as it takes, as it always did;
* a stop, a restart or a run that lasted ends the streak. A start that is told to stop and
  is still not ready after :data:`SLOW_START_S` is none of these: it hung;
* it stops once. The next start is a deliberate one and is let through with a fresh count.

While an update waits to be verified the limit doubles and nothing waits: the update's own
guard (``hub_update_apply.boot_guard``) rolls it back first. Standard library only: this runs
before the dependency check, so a missing dependency is recorded too. Nothing here raises,
and without :func:`begin` (tests, a raw ``uvicorn agents.web:app``) every call is a no-op.
"""
from __future__ import annotations

import contextlib
import errno
import faulthandler
import json
import os
import signal
import socket
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

DIR_NAME = "lifecycle"
KEEP_RUNS = 20
MAX_RECORD_BYTES = 16 * 1024
CYCLE_LIMIT = 5
CYCLE_GAP_S = 600.0
#: How long a start waits before it goes on, by the number of abnormal endings right before it.
CYCLE_WAITS_S = (0.0, 0.0, 30.0, 90.0, 180.0)
#: A stop before the hub was ready is an owner's stop, unless the start had already taken
#: this long: then it hung, and the stop is the manager's start timeout (TimeoutStartSec=300).
SLOW_START_S = 240.0
#: The units' TimeoutStartSec: what a start that waited is given again, for the boot itself.
START_TIMEOUT_S = 300
BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
VMSTAT_PATH = Path("/proc/vmstat")

# How a run ended. The ones in ABNORMAL count toward a crash cycle.
SIGNAL, STOPPED, RESTART, REFUSED, HELD = "signal", "stopped", "restart", "refused", "cycle_stopped"
EXIT, EXCEPTION, FAULT, OOM, VANISHED = "exit", "exception", "fault", "oom_suspected", "vanished"
START_TIMEOUT, CUT_SHORT, REBOOT = "start_timeout", "stop_cut_short", "machine_restarted"
BLOCKED = "blocked"   # its port, its address or its data root was not to be had
ABNORMAL = frozenset({EXIT, EXCEPTION, FAULT, OOM, VANISHED, START_TIMEOUT})
#: Managers that start the hub again whatever status it left with. A refused configuration
#: (78) ends the matter under the others; here it comes round again, so it counts too.
RESPAWNS_ALWAYS = frozenset({"container", "s6"})
#: H042: ``<run id>.stop`` beside a run's record asks that run, and no later one, to end.
ASKED = ".stop"
ASKED_WORDS = "stopped by `nerva`"

_FAULT_WORDS = {
    "Aborted": "aborted (SIGABRT); with systemd's watchdog armed, that is the watchdog stopping a "
               "hub whose event loop hung",
    "Segmentation fault": "crashed in native code (segmentation fault)",
    "Bus error": "crashed in native code (bus error)",
    "Illegal instruction": "crashed in native code (illegal instruction)",
    "Floating point exception": "crashed in native code (floating point exception)",
}


@dataclass(frozen=True)
class Start:
    """What :func:`begin` found: how the last run ended, and whether to stop here."""

    previous: str | None = None
    cycle: tuple[str, ...] = ()
    manager: str = ""
    wait_s: float = 0.0

    @property
    def refused(self) -> bool:
        return bool(self.cycle)

    @property
    def holds(self) -> bool:
        """Whether leaving would only be answered by another start."""
        return self.manager in RESPAWNS_ALWAYS


@dataclass
class _Run:
    folder: Path
    record: dict
    lock: threading.RLock = field(default_factory=threading.RLock)
    saving: bool = False
    dirty: bool = False
    fault: object = None
    began: float = field(default_factory=time.monotonic)   # as systemd counts it: a clock set at boot is no wait

    @property
    def path(self) -> Path:
        return self.folder / f"{self.record['id']}.json"

    @property
    def fault_path(self) -> Path:
        return self.folder / f"{self.record['id']}.fault"

    def save(self) -> None:
        with self.lock:
            # A signal handler runs on this same thread and may land inside a write: it only
            # marks the record dirty, and the write it interrupted goes round again.
            self.dirty = True
            if self.saving:
                return
            self.saving = True
            try:
                while self.dirty:
                    self.dirty = False
                    _write(self.path, self.record)
            finally:
                self.saving = False


_current: _Run | None = None


# ── small readings ───────────────────────────────────────────────────────────────


def _boot_id() -> str:
    try:
        return BOOT_ID_PATH.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def _stat(pid: int) -> list[str]:
    """What Linux says about *pid*: its state first, when it started twentieth."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        return text.rpartition(")")[2].split()
    except OSError:
        return []


def _zombie(pid: int) -> bool:
    """Whether *pid* has ended and only waits for its parent to read how: it runs nothing."""
    if sys.platform.startswith("linux"):
        return _stat(pid)[:1] == ["Z"]
    try:
        import psutil
    except ImportError:
        return False
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.ZombieProcess:
        return True
    except (psutil.Error, OSError):
        return False


def _process_start(pid: int) -> str:
    """When *pid* started, as the kernel counts it: a pid alone is reused (a container's
    hub is always the same one). Empty where it cannot be read."""
    if not sys.platform.startswith("linux"):     # macOS and Windows have no /proc
        try:
            import psutil

            return f"{psutil.Process(pid).create_time():.2f}"
        except Exception:                        # no psutil, or no such process
            return ""
    found = _stat(pid)
    return found[19] if len(found) > 19 else ""


def _oom_kills() -> int | None:
    """How many processes this kernel has killed for lack of memory since it booted."""
    try:
        for line in VMSTAT_PATH.read_text(encoding="ascii").splitlines():
            name, _, value = line.partition(" ")
            if name == "oom_kill":
                return int(value)
    except (OSError, ValueError):
        pass
    return None


def manager(env: Mapping[str, str] | None = None, *, pid: int | None = None,
            ppid: int | None = None) -> str:
    """The service manager that started this process and starts it again when it dies:
    ``systemd``, ``launchd``, ``nssm``, ``task-scheduler`` (its keeper,
    ``scripts/service_keeper.py``), ``s6``, ``container``, or empty. Only a signal that
    names this very process counts: ``INVOCATION_ID`` alone also reaches every shell in a
    desktop terminal."""
    env = os.environ if env is None else env
    pid = os.getpid() if pid is None else pid
    ppid = os.getppid() if ppid is None else ppid
    wrapper = (env.get("NERVA_SERVICE_WRAPPER") or "").strip().lower()
    if wrapper in ("nssm", "launchd", "task-scheduler"):
        return wrapper
    if str(pid) in ((env.get("SYSTEMD_EXEC_PID") or "").strip(), (env.get("WATCHDOG_PID") or "").strip()):
        return "systemd"
    from . import host_identity

    if host_identity.notify_address(env.get("NOTIFY_SOCKET")) is not None:
        return "systemd"
    if env.get("S6_VERSION") or env.get("S6_CMD_ARG0"):
        return "s6"
    if 1 in (pid, ppid) and host_identity.detect_container(env)[0] not in ("", "kubernetes"):
        return "container"   # Kubernetes backs off a crash loop on its own
    return ""


# ── the files ────────────────────────────────────────────────────────────────────


def folder() -> Path | None:
    try:
        from .paths import data_path

        return data_path(DIR_NAME)
    except Exception:   # a refused profile name: there is no data root to keep it in
        return None


def _write(path: Path, record: dict) -> None:
    tmp = None
    try:
        # Not parents=True: a profile deleted or renamed under this start (H250) stays gone.
        path.parent.mkdir(exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".run-", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        os.replace(tmp, path)
    except OSError:
        if tmp is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def _read(path: Path) -> dict | None:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read(MAX_RECORD_BYTES + 1)
        record = json.loads(raw) if len(raw) <= MAX_RECORD_BYTES else None
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("id") != path.stem:
        return None
    if type(record.get("started_at")) not in (int, float) or type(record.get("pid")) is not int:
        return None
    ended = record.get("ended")
    if ended is not None and not (isinstance(ended, dict) and isinstance(ended.get("kind"), str)):
        return None
    return record


def _records(base: Path) -> list[dict]:
    """Every readable run, newest first."""
    try:
        names = [entry for entry in base.iterdir() if entry.suffix == ".json"]
    except OSError:
        return []
    found = [record for record in (_read(path) for path in names) if record is not None]
    return sorted(found, key=lambda record: record["started_at"], reverse=True)


def _prune(base: Path, records: list[dict]) -> None:
    keep = {record["id"] for record in records[:KEEP_RUNS]}
    over = {record["id"] for record in records if record.get("ended")}
    with contextlib.suppress(OSError):
        for entry in base.iterdir():
            done = entry.stem in over and (entry.suffix == ASKED or (entry.suffix == ".fault" and entry.stat().st_size == 0))
            if done or (entry.suffix in (".json", ".fault", ASKED) and entry.stem not in keep):
                with contextlib.suppress(OSError):
                    entry.unlink()


# ── closing the run that could not speak ─────────────────────────────────────────


def _alive(record: dict, boot: str) -> bool:
    from .install_identity import _pid_alive

    pid = record["pid"]
    if record.get("boot_id") != boot or pid == os.getpid() or not _pid_alive(pid):
        return False
    known, now = record.get("proc_start"), _process_start(pid)
    return not (known and now and known != now) and not _zombie(pid)


def is_running(record: dict) -> bool | None:
    """Whether the process of *record* runs now: None when the pid is in use and nothing tells
    whether it is still this run. Whoever signals a pid needs a plain True."""
    if not _alive(record, _boot_id()):
        return False
    return True if record.get("proc_start") and record["proc_start"] == _process_start(record["pid"]) else None


def _fault(base: Path, record: dict) -> tuple[str, str] | None:
    """The signal and the place ``faulthandler`` wrote as the run died, if it did."""
    try:
        with open(base / f"{record['id']}.fault", encoding="utf-8", errors="replace") as handle:
            lines = handle.read(MAX_RECORD_BYTES).splitlines()
    except OSError:
        return None
    head = next((line for line in lines if line.startswith("Fatal Python error: ")), None)
    if head is None:
        return None
    word = head.removeprefix("Fatal Python error: ").strip()[:80]
    # The thread the signal hit is headed "Current thread"; the others only stood by.
    after = [line for line in lines if line.startswith("Current thread")]
    frame = lines[lines.index(after[0]) + 1].strip() if after and lines[-1] != after[0] else ""
    return _FAULT_WORDS.get(word, word), frame[:300]


def _post_mortem(base: Path, record: dict, boot: str) -> dict:
    """The ending of a run that left none, from what it left behind."""
    if record.get("boot_id") != boot:
        return {"kind": REBOOT, "detail": "the machine restarted while it ran"}
    if record["pid"] == os.getpid() and record.get("proc_start") == _process_start(os.getpid()) != "":
        return {"kind": RESTART, "detail": "it started again in the same process"}
    fault = _fault(base, record)
    if fault is not None:
        return {"kind": FAULT, "detail": fault[0], "where": fault[1]}
    if isinstance(record.get("stopping"), dict):
        return {"kind": START_TIMEOUT if record["stopping"].get("kind") == START_TIMEOUT else CUT_SHORT,
                "detail": f"{record['stopping'].get('detail')}; it was killed before it finished stopping"}
    if (base / f"{record['id']}{ASKED}").exists():
        return {"kind": CUT_SHORT, "detail": f"{ASKED_WORDS}; it did not end by itself and was killed"}
    before, now = record.get("oom_kills"), _oom_kills()
    if type(before) is int and now is not None and now > before:
        return {"kind": OOM, "detail": "suspected out of memory: it vanished while the kernel was killing "
                                       "processes for lack of memory"}
    return {"kind": VANISHED, "detail": "no reason left behind: killed from outside (SIGKILL, a closed window "
                                        "or the desktop app), or lost"}


def _reconcile(base: Path, *, write: bool) -> list[dict]:
    """The runs, newest first, each dead one with its ending (kept when *write*)."""
    boot, out = _boot_id(), []
    for record in _records(base):
        mine = _current is not None and record["id"] == _current.record["id"]
        if record.get("ended") is None and not mine and not _alive(record, boot):
            record["ended"] = {**_post_mortem(base, record, boot), "found_at": time.time()}
            if write:
                _write(base / f"{record['id']}.json", record)
        out.append(record)
    return out


# ── the cycle ────────────────────────────────────────────────────────────────────


def _update_in_flight() -> bool:
    try:
        from .paths import data_root

        receipt = json.loads((data_root() / "update" / "current.json").read_text(encoding="utf-8"))
    except Exception:   # no receipt, or no data root
        return False
    return (isinstance(receipt, dict) and receipt.get("kind") == "update"
            and receipt.get("phase") in ("restarting", "verifying"))


def _held(record: dict) -> float:
    """How long that start waited before it went on (:data:`CYCLE_WAITS_S`)."""
    held = record.get("held_s")
    return float(held) if type(held) in (int, float) else 0.0


def _fold_blocked(earlier: list[dict], base: Path) -> list[dict]:
    """A port that stays taken is tried again every few seconds: one record says so, with a
    count, or it would push every other ending out of the :data:`KEEP_RUNS` kept."""
    if len(earlier) < 2:
        return earlier
    last, before = earlier[:2]
    if any((run.get("ended") or {}).get("kind") != BLOCKED for run in (last, before)) or (
            last["ended"].get("detail"), last.get("manager")) != (before["ended"].get("detail"), before.get("manager")):
        return earlier
    times = before.get("times")
    last["times"] = (times if type(times) is int else 1) + 1
    last["first_at"] = before.get("first_at") or before["started_at"]
    _write(base / f"{last['id']}.json", last)
    return [last, *earlier[2:]]


def _streak(records: list[dict], now: float) -> list[dict]:
    """The unbroken run of abnormal endings right before *now*, newest first."""
    streak, after = [], now
    for record in records:
        if not record.get("manager"):
            continue
        kind = (record.get("ended") or {}).get("kind")
        if kind == BLOCKED:
            continue   # neither a crash nor the end of a streak: a crash may leave its port held
        again = kind in ABNORMAL or (kind == REFUSED and record["manager"] in RESPAWNS_ALWAYS)
        if not again or not 0 <= after - record["started_at"] <= CYCLE_GAP_S + _held(record):
            break
        streak.append(record)
        after = record["started_at"]
    return streak


def begin(*, base: Path | None = None, started_by: str | None = None, now: float | None = None,
          limit: int = CYCLE_LIMIT) -> Start:
    """Open this process's record, close those of the dead, and say whether this start is
    one more turn of a crash cycle."""
    global _current
    base = folder() if base is None else base
    if base is None:
        return Start()
    try:
        started_by = manager() if started_by is None else started_by
        now = time.time() if now is None else now
        _current = None
        earlier = _fold_blocked(_reconcile(base, write=True), base)
        streak = _streak(earlier, now) if started_by else []
        updating = _update_in_flight()
        limit = limit * 2 if updating else limit
        refused = len(streak) >= limit
        wait = 0.0 if updating or refused else CYCLE_WAITS_S[min(len(streak), len(CYCLE_WAITS_S) - 1)]
        with contextlib.suppress(OSError):
            base.mkdir(parents=True, exist_ok=True)
        _current = _Run(base, {
            "id": uuid.uuid4().hex, "pid": os.getpid(), "boot_id": _boot_id(),
            "proc_start": _process_start(os.getpid()), "started_at": now, "served_at": None, "ready": False,
            "manager": started_by, "held_s": wait, "oom_kills": _oom_kills(), "stopping": None, "ended": None,
        })
        _current.save()
        _prune(base, [_current.record, *earlier])
        last = next((record for record in earlier if record.get("ended")), None)
        return Start(previous=describe(last) if last else None, manager=started_by, wait_s=wait,
                     cycle=tuple(describe(record) for record in streak) if refused else ())
    except Exception as exc:   # a record that cannot be kept never stops the hub
        print(f"Nerva: the run record is unavailable ({type(exc).__name__})", file=sys.stderr)
        return Start()


# ── what the running hub says about itself ───────────────────────────────────────


def _place(exc: BaseException) -> str:
    frame = exc.__traceback__
    while frame is not None and frame.tb_next is not None:
        frame = frame.tb_next
    return "" if frame is None else f"{Path(frame.tb_frame.f_code.co_filename).name}:{frame.tb_lineno}"


def listens(host: str, port: int) -> None:
    """H042: the address this run is about to serve, for whoever asks from outside it."""
    if _current is not None:
        _current.record["address"] = {"host": str(host), "port": int(port)}
        _current.save()


def ask_to_stop(base: Path, record: dict) -> None:
    """Ask the run of *record* to end in order. It is a file the run looks for, so it works on
    every system, needs no key and no port, and only who can write in the data root can ask."""
    fd = os.open(base / f"{record['id']}{ASKED}",
                 os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.close(fd)


def asked_to_stop() -> bool:
    """Whether somebody asked this run to end (:func:`ask_to_stop`)."""
    run = _current
    return run is not None and (run.folder / f"{run.record['id']}{ASKED}").exists()


def served(*, ready: bool = True) -> None:
    """The port is bound and requests are answered. Not *ready*: the service manager waits
    to be told so and was not (no agent loaded), so its start timeout still runs."""
    if _current is not None and _current.record["served_at"] is None:
        _current.record.update(served_at=time.time(), ready=ready)
        _current.save()


def stopping(kind: str = STOPPED, detail: str = "stopped") -> None:
    """The hub was asked to stop: written before the drain, which may be cut short."""
    if _current is not None and _current.record["stopping"] is None:
        _current.record["stopping"] = {"kind": kind, "detail": detail}
        _current.save()


def ended(kind: str, detail: str = "", **more) -> None:
    """How this run ends. The first word stands."""
    run = _current
    if run is None or run.record["ended"] is not None:
        return
    run.record["ended"] = {"kind": kind, "detail": detail, "at": time.time(), **more}
    run.save()


def _signalled(signum: int) -> tuple[str, str]:
    """What a stop by *signum* is: a stop, or the end of a start that hung."""
    said, run = f"stopped by {signal.Signals(signum).name}", _current
    if run is not None and not run.record["ready"]:
        took = time.monotonic() - run.began - _held(run.record)
        if took >= SLOW_START_S:
            return START_TIMEOUT, f"its start timed out: {said}, not ready after {int(took)} s"
    return SIGNAL, said


def stopping_by_signal(signum: int) -> None:
    """The server was told to stop. It drains first, or is still in the application's start."""
    stopping(*_signalled(signum))


def ended_by_signal(signum: int) -> None:
    ended(*_signalled(signum))


def ended_by_exception(exc: BaseException) -> None:
    """The type and the place, never the message."""
    if isinstance(exc, KeyboardInterrupt):
        ended_by_signal(signal.SIGINT)
        return
    ended(EXCEPTION, _named(exc), where=_place(exc))


def _named(exc: BaseException) -> str:
    """An exception's type, with the module it missed or the system's name for the error."""
    name = getattr(exc, "name", None) if isinstance(exc, ImportError) else None
    if isinstance(exc, OSError):
        name = errno.errorcode.get(exc.errno or 0)
    return type(exc).__name__ + (f" ({name})" if isinstance(name, str) else "")


def ended_while_starting(exc: BaseException, status: int) -> None:
    """The application raised while it started: uvicorn logs that and leaves with *status*."""
    ended(EXCEPTION, f"the application failed to start: {_named(exc)}", where=_place(exc), status=status)


def ended_unbound(exc: OSError, status: int) -> None:
    """The application started, and its address or port could not be had."""
    if type(exc) is OSError and exc.errno is None:   # asyncio drops this errno, and only this one
        exc = OSError(errno.EADDRNOTAVAIL, "")
    ended(BLOCKED, f"it could not listen on its address: {_named(exc)}", status=status)


def wait_before_going_on(seconds: float) -> None:
    """The pause between two turns of a crash cycle. A stop ends it (:func:`install_hooks`)."""
    from . import host_identity

    while seconds > 0:
        if asked_to_stop():
            ended(STOPPED, ASKED_WORDS)
            raise SystemExit(0)
        time.sleep(min(seconds, 1.0))
        seconds -= 1.0
    address = host_identity.notify_address(os.environ.get("NOTIFY_SOCKET"))
    if address is None or not hasattr(socket, "AF_UNIX"):
        return
    with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)   # systemd counted the pause as part of the boot: start its clock again
        sock.sendto(f"EXTEND_TIMEOUT_USEC={START_TIMEOUT_S * 1_000_000}".encode(), address)


def finished_stopping() -> None:
    """The drain is done: what was asked for is what happened."""
    if _current is not None:
        ended(**(_current.record["stopping"] or {"kind": STOPPED, "detail": "stopped"}))


def watch_faults() -> None:
    """A fatal signal (a native crash, the watchdog's SIGABRT) writes the stack to this
    run's fault file, which the next start reads. No signal handler of Python's could."""
    run = _current
    if run is None or run.fault is not None:
        return
    try:
        run.fault = open(run.fault_path, "w", encoding="utf-8")   # noqa: SIM115 - open until the process dies
        faulthandler.enable(file=run.fault)
    except (OSError, RuntimeError, ValueError):
        run.fault = None


def install_hooks(previous_hook: Callable | None = None) -> None:
    """From here to the end of the process: an uncaught exception, a SIGTERM or SIGHUP
    before the server has its own handlers, and an exit nobody explained are recorded."""
    if _current is None:
        return
    import atexit

    shown = previous_hook or sys.excepthook

    def record_and_show(kind, exc, trace) -> None:
        ended_by_exception(exc)
        shown(kind, exc, trace)

    def leave(signum, _frame) -> None:
        drained = _current is not None and _current.record["ended"] is not None
        ended_by_signal(signum)
        if os.getpid() == 1:   # a container's first process: the kernel drops the signals it sends itself
            if drained:
                return   # uvicorn sends the signal again once it has stopped: leave as it does, with 0
            os._exit(128 + signum)
        signal.signal(signum, signal.SIG_DFL)
        signal.raise_signal(signum)

    sys.excepthook = record_and_show
    for name in ("SIGTERM", "SIGHUP"):
        signum = getattr(signal, name, None)
        if signum is not None and signal.getsignal(signum) is signal.SIG_DFL:   # nohup ignores SIGHUP
            with contextlib.suppress(OSError, ValueError):
                signal.signal(signum, leave)
    atexit.register(_at_exit)


def _at_exit() -> None:
    run = _current
    if run is None:
        return
    if run.record["ended"] is None:
        if run.record["served_at"] is None:
            ended(EXIT, "left before it served")
        else:
            finished_stopping()
    if run.fault is not None:
        faulthandler.disable()
        run.fault.close()
        with contextlib.suppress(OSError):
            run.fault_path.unlink()


# ── what the owner reads ─────────────────────────────────────────────────────────


def shown_time(value) -> str:
    try:
        from agents.core import owner_clock

        return owner_clock.shown(value, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"
    except Exception:  # noqa: BLE001 - read before the hub can open its settings: this computer's clock
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(value)))


def _plain(text: object, limit: int = 300) -> str:
    return "".join(ch if ch.isprintable() else " " for ch in str(text))[:limit]


def describe(record: dict) -> str:
    """One run in one line: when it started, whether it served, how it ended."""
    head = f"started {shown_time(record['started_at'])}"
    end = record.get("ended")
    if end is None:
        return f"{head}, still running (pid {record['pid']})"
    where = f" at {_plain(end['where'])}" if end.get("where") else ""
    status = f" (exit status {end['status']})" if type(end.get("status")) is int else ""
    when = f" {shown_time(end['at'])}" if end.get("at") else ""
    times = record.get("times")
    again = f" ({times} starts in a row since {shown_time(record.get('first_at'))})" if type(times) is int else ""
    return (f"{head}, {'served' if record.get('served_at') else 'never served'}, ended{when}: "
            f"{_plain(end.get('detail') or end['kind'])}{where}{status}{again}")


def history(limit: int = KEEP_RUNS, *, base: Path | None = None) -> list[dict]:
    """The runs on record, newest first, read without changing anything."""
    base = folder() if base is None else base
    return [] if base is None else _reconcile(base, write=False)[:limit]


def loop(records: list[dict], *, now: float | None = None) -> dict:
    """H016: whether the service manager keeps starting a hub that keeps ending. ``state``:

    * ``stopped``: the last start refused to go on after :data:`CYCLE_LIMIT` crashes;
    * ``crashing``: at least two crashes in a row, and the run after them has not lasted;
    * ``waiting``: its port, address or data root is not to be had, and it keeps trying;
    * ``none``.

    ``endings`` holds the runs that make the loop, newest first (:func:`describe`), and
    ``count`` how many starts they stand for."""
    now = time.time() if now is None else now
    rows = [record for record in records if record.get("manager")]
    if not rows:
        return {"state": "none", "count": 0, "endings": []}
    trying = rows[0].get("ended") is None and not rows[0].get("served_at") and len(rows) > 1
    if trying and (rows[1].get("ended") or {}).get("kind") == BLOCKED:
        rows = rows[1:]                          # the next try of the same
    kind = (rows[0].get("ended") or {}).get("kind")
    if kind == HELD:
        found, state = _streak(rows[1:], rows[0]["started_at"]), "stopped"
    elif kind == BLOCKED:
        return {"state": "waiting", "count": rows[0].get("times") or 1, "endings": [describe(rows[0])]}
    else:
        running = rows[0].get("ended") is None
        lasted = running and now - rows[0]["started_at"] > CYCLE_GAP_S + _held(rows[0])
        found = [] if lasted else _streak(rows[1:], rows[0]["started_at"]) if running else _streak(rows, now)
        state = "crashing" if len(found) >= 2 else "none"
    return {"state": state, "count": 0 if state == "none" else len(found),
            "endings": [] if state == "none" else [describe(record) for record in found]}


__all__ = ["ASKED_WORDS", "BLOCKED", "CYCLE_GAP_S", "CYCLE_LIMIT", "CYCLE_WAITS_S", "DIR_NAME", "EXIT", "HELD", "REFUSED", "RESTART", "SIGNAL", "STOPPED", "Start", "ask_to_stop", "asked_to_stop", "begin", "describe", "ended",
           "ended_by_exception", "ended_by_signal", "ended_unbound", "ended_while_starting", "finished_stopping", "history", "install_hooks",
           "is_running", "listens", "loop", "manager", "served", "shown_time", "stopping", "stopping_by_signal", "wait_before_going_on", "watch_faults"]
