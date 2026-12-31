"""processes.py: programs that keep running after the command that started them (H302, H464, H023, H588).

``terminal_run`` with ``background_minutes`` starts one on this computer, or on a declared SSH machine
(``remote_jobs.py`` says what is different there: it goes on without the hub). The start crosses the rail
every command crosses: the hardline floor, the target's policy, a card a person accepts, the contract
and the kernel. A standing rule, a reviewing model or a grant never covers it, so each start is asked
for. What is here begins once the program runs:

* It has a session of its own (on Windows a job object), and everything it started ends with it: at its
  time limit, on a stop, on the emergency stop, when the program itself ends and when the hub stops. On
  POSIX a program that moves itself into another session is not followed.
* Its output is masked like any stored text and kept in two pieces of :data:`LOG_BYTES`, the newest.
* Its record says which task approved it, which chat asked and how it ended. A hub that starts again
  after an unclean end looks for what was left running, ends that and says so. It knows the program by
  its pid *and* its start time. When the program itself has ended, it knows what that started by the
  session, whose number no other process gets while one is in it, *and* by :data:`MARK`. A pid or a
  session that belongs to another program by now is left alone.

Reading, waiting and stopping need no card: they only look at, or end, what was approved. Starting the
same program again is a new command, and asks again.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import os
import re
import secrets
import signal
import sqlite3
import time
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

from agents.core.persistence.shared_file import one_writer
from agents.core.security.store_seal import SealedConnection

from . import remote_jobs
from .target_limits import LOOK_SECONDS

logger = logging.getLogger("jarvis.processes")

MAX_MINUTES = 24 * 60
MAX_RUNNING = 8
#: Records of programs that ended, newest first; an older one goes with its output.
MAX_RECORDS = 200
LOG_BYTES = 1_000_000
READ_BYTES = 16_000
WAIT_SECONDS = 60
#: How long a program may take to end by itself after it is asked to (SIGTERM), before it is killed.
GRACE_SECONDS = 5.0
_POLL_SECONDS = 1.0
_DRAIN_SECONDS = 2.0
#: How often one signal looks for groups that began since: a program may start one for each that ends.
_LOOKS = 5

RUNNING, EXITED, STOPPED, LOST = "running", "exited", "stopped", "lost"
#: In the environment of each program, and so of all it starts: a value no other program has.
MARK = "NERVA_BACKGROUND_PROGRAM"
#: Why one ended that did not end by itself.
WHY = {
    "owner": "you stopped it",
    "agent": "the agent stopped it",
    "run": "the work it belonged to ended",
    "time_limit": "its time limit was reached",
    "estop": "the emergency stop ended it",
    "kill_switch": '"Stop all agents" ended it',
    "hub_stop": "the hub stopped",
    "hub_lost": "the hub had ended without stopping it",
    "memory_limit": "it used more memory than its target allows",
    "processes_limit": "it had more processes than its target allows",
    "storage_limit": "it wrote more to the disk than its target allows",
    "limit_unwatched": "what it used could not be measured any more",
    "output_limit": "it printed more than its request allows",
}
_ID = re.compile(r"proc_[0-9a-f]{4,12}")
_READY_PATH = re.compile(r"/[!-~]{0,200}")
_COLUMNS = ("id", "task_id", "agent", "origin", "target", "command", "cwd", "minutes", "ready_port", "ready_path", "pid",
            "start", "ns", "boot", "started_at", "ends_at", "status", "why", "exit_code", "ended_at", "ready_at",
            "dropped", "told", "project", "mark", "output_mb", "remote")
#: Why a program is ``lost`` whose session went on without it, and what is said of that.
REST_ENDED, REST_LEFT = "hub_lost_rest_ended", "hub_lost_rest_left"
#: Why a program elsewhere is ``lost`` (H588).
ELSEWHERE_LOST = {
    "never_began": "It did not begin: the connection to {target} was lost while it was being started.",
    "watch_gone": "It is gone from {target}, and how it ended is not known. {target} was started again, or something there "
                  "ended what watched over it.",
    "not_heard": "Its time limit is over and {target} has not answered for a day, so how it ended is not known.",
}
#: This computer under its two names: some servers listen on the second one only.
LOOPBACK = ("127.0.0.1", "::1")


class ProcessRefused(RuntimeError):
    """``reason`` is one word for a program, the text a sentence for a person."""

    def __init__(self, reason: str, text: str) -> None:
        super().__init__(text)
        self.reason = reason


def session_of(record: Mapping) -> str:
    """The conversation *record* was asked for in; "" when it was asked for outside any."""
    return str((record["origin"] or {}).get("session") or "")


def _pids() -> list[int]:
    """Every process of this computer that can be seen from here; none when it cannot be asked."""
    with contextlib.suppress(OSError):
        if found := [int(name) for name in os.listdir("/proc") if name.isdigit()]:
            return found
    try:
        import psutil  # where there is no /proc: macOS

        return psutil.pids()
    except Exception:
        return []


def _session(leader: int) -> dict[int, int]:
    """``{pid: its group}`` of what still runs in the session that *leader* began (POSIX). Where the
    processes cannot be listed, *leader* stands for its group."""
    from agents.core.autonomy.run_barriers import _proc_state

    found: dict[int, int] = {}
    if not (pids := _pids()):
        with contextlib.suppress(OSError):
            os.killpg(leader, 0)
            found[leader] = leader
    for pid in pids:
        with contextlib.suppress(OSError):          # it ended meanwhile
            if os.getsid(pid) == leader and _proc_state(pid) not in {"Z", "X"}:
                found[pid] = os.getpgid(pid)
    return found


def _signal(leader: int, number: int) -> bool:
    """Send *number* to all of the session *leader* began; whether there was somebody. 0 only asks. ``timeout``
    and a shell with job control put what they start into groups of their own, so one group is not all."""
    if not number:
        return bool(_session(leader))
    reached, seen = False, set()
    for _ in range(_LOOKS):                         # again for one that began meanwhile
        for group in (groups := {leader, *_session(leader).values()} - seen):
            with contextlib.suppress(OSError):
                os.killpg(group, number)
                reached = True
        if not groups:
            break
        seen |= groups
    return reached


def _has_mark(pid: int, mark: str) -> bool:
    """Whether *pid* was started with *mark*. False when its environment cannot be read."""
    if not mark:
        return False
    try:
        return f"{MARK}={mark}".encode() in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        pass
    try:
        import psutil

        return psutil.Process(pid).environ().get(MARK) == mark
    except Exception:
        return False


async def answers(port: int, path: str = "/", *, timeout: float = 2.0) -> bool:
    """Whether a server on this computer's *port* is ready: it answers ``GET /`` with anything but a server
    error, or the *path* its project names for this with a success or a redirect."""
    if _READY_PATH.fullmatch(path) is None:
        return False
    return any(await asyncio.gather(*(_answers(host, port, path, timeout) for host in LOOPBACK)))


async def _answers(host: str, port: int, path: str, timeout: float) -> bool:
    writer = None
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_connection(host, port)
            writer.write(f"GET {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode("ascii"))
            await writer.drain()
            line = await reader.readline()
    except (OSError, TimeoutError, ValueError):
        return False
    finally:
        if writer is not None:
            writer.close()
    match = re.match(rb"HTTP/1\.[01] ([1-5]\d\d)\b", line)
    return match is not None and int(match.group(1)) < (500 if path == "/" else 400)


async def port_taken(port: int) -> bool:
    return any(await asyncio.gather(*(_listens(host, port) for host in LOOPBACK)))


async def _listens(host: str, port: int) -> bool:
    try:
        async with asyncio.timeout(1.0):
            _, writer = await asyncio.open_connection(host, port)
    except (OSError, TimeoutError):
        return False
    writer.close()
    return True


class _Log:
    """The newest output of one program, masked, in two files of at most :data:`LOG_BYTES`. A place in
    it is counted from the first byte that was ever written, so a reader can go on where it stopped."""

    def __init__(self, folder: Path, name: str, dropped: int = 0) -> None:
        self.now, self.before = folder / f"{name}.log", folder / f"{name}.0.log"
        self.dropped = dropped
        self._pending = b""
        #: Told what was kept, masked, and what still waits for the end of its line, not masked (H138). In the
        #: thread that writes.
        self.sink: Callable[[str, bytes], None] | None = None

    def write(self, chunk: bytes, *, last: bool = False) -> bool:
        """Keep *chunk*; whether an older piece was dropped. A line that is not whole yet waits, so that a
        credential which comes in two parts is masked whole."""
        from agents.core.security.store_scrub import scrub_stored_text
        from agents.core.tool_result_store import whole_lines

        self._pending += chunk
        upto = len(self._pending) if last else whole_lines(self._pending, least=1)
        raw, self._pending = self._pending[:upto], self._pending[upto:]
        text = scrub_stored_text(raw.decode("utf-8", "replace"))
        if self.sink is not None:
            self.sink(text, self._pending)
        if not upto:
            return False
        kept = text.encode("utf-8")
        turned = False
        if self._size(self.now) + len(kept) > LOG_BYTES and self._size(self.now):
            self.dropped += self._size(self.before)
            os.replace(self.now, self.before)
            turned = True
        with open(self.now, "ab") as handle:
            handle.write(kept)
        return turned

    @staticmethod
    def _size(path: Path) -> int:
        try:
            return path.stat().st_size
        except OSError:
            return 0

    def read(self, after: int | None, limit: int) -> dict[str, Any]:
        """``{"text", "from", "next", "end", "missed"}``: what follows place *after*, or the end of it."""
        parts = []
        for path in (self.before, self.now):
            with contextlib.suppress(OSError):
                parts.append(path.read_bytes())
        body = b"".join(parts)
        end = self.dropped + len(body)
        begin = max(self.dropped, end - limit) if after is None else min(max(after, self.dropped), end)
        piece = body[begin - self.dropped:begin - self.dropped + limit]
        if after is None and begin > self.dropped and b"\n" in piece:         # from a whole line on
            cut = piece.index(b"\n") + 1
            begin, piece = begin + cut, piece[cut:]
        return {"text": piece.decode("utf-8", "replace"), "from": begin, "next": begin + len(piece), "end": end,
                "missed": max(0, begin - after) if after is not None else begin}

    def remove(self) -> None:
        for path in (self.now, self.before):
            path.unlink(missing_ok=True)


class _Live:
    """One program this hub holds."""

    def __init__(self, ident: str, proc: Any, log: _Log, network: Any) -> None:
        self.id, self.proc, self.log, self.network = ident, proc, log, network
        self.asked, self.grace = "", GRACE_SECONDS  # why it is to end, and how long it may take
        self.wake, self.ended = asyncio.Event(), asyncio.Event()
        self.task: asyncio.Task | None = None
        self.listeners: list[Callable[[dict], Any]] = []
        self.watch: Any = None                      # what holds it to the limits of its target (H280)
        self.most: int | None = None                # bytes it may print


class Processes:
    """What ``terminal_run`` left running, and what became of it. One object for one hub."""

    def __init__(self, folder: str | Path | None = None, *, estop: Callable[[], bool] | None = None,
                 clock: Callable[[], float] = time.time, identity: Callable[[int], Mapping | None] | None = None,
                 probe: Callable[[Mapping], str] | None = None) -> None:
        if folder is None:
            from agents.core.paths import data_path

            folder = data_path("processes")
        from agents.core.autonomy.run_barriers import default_pid_probe, default_proc_identity

        self.folder = Path(folder)
        self._estop, self._clock = estop, clock
        try:
            params = list(inspect.signature(estop).parameters.values()) if estop is not None else []
            self._estop_takes_row = any(
                p.kind in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.VAR_POSITIONAL,
                )
                for p in params
            )
        except (TypeError, ValueError):
            self._estop_takes_row = False
        self._identity, self._probe = identity or default_proc_identity, probe or default_pid_probe
        self._live: dict[str, _Live | remote_jobs.Away] = {}
        self._ports: dict[str, int] = {}            # the port each of them was started for, from before it listens
        #: Held from the look for a start that waits until a new one is asked for.
        self.asking = asyncio.Lock()
        self._born, self._ready = clock(), False
        #: Called with the record, in the hub's loop: after a start, once a server answers, after an end.
        self.on_start: list[Callable[[dict], Any]] = []
        self.on_ready: list[Callable[[dict], Any]] = []
        self.on_end: list[Callable[[dict], Any]] = []
        #: Whether what a program was started for still goes on (a run of a goal, H464). None: always.
        self.wanted: Callable[[Mapping], bool] | None = None
        #: The owner's terminals, whose lines are such programs (:func:`.terminal_sessions.of`).
        self.terminals: Any = None
        #: The containers that stay between commands (:func:`.docker_session.of`).
        self.containers: Any = None

    # ── the records ──────────────────────────────────────────────────────

    def _connect(self) -> sqlite3.Connection:
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self.folder / "processes.db"
        known = self._ready and path.exists()              # "forget me" removes it while the hub runs
        conn = sqlite3.connect(path, timeout=10, isolation_level=None, factory=SealedConnection)
        conn.row_factory = sqlite3.Row
        if not known:
            conn.execute(f"CREATE TABLE IF NOT EXISTS processes ({_COLUMNS[0]} TEXT PRIMARY KEY, {', '.join(_COLUMNS[1:])})")
            conn.execute("CREATE TABLE IF NOT EXISTS asked (task_id INTEGER PRIMARY KEY, origin TEXT, at REAL, project TEXT)")
            # written before a program knew its project, or had a mark
            for table, column in (("processes", "project"), ("asked", "project"), ("processes", "mark"),
                                  ("processes", "output_mb"), ("processes", "remote")):
                with one_writer(conn):
                    if column not in {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column}")       # no type, as above: a number stays one
            self._ready = True
        return conn

    def asked_in(self, task_id: int, origin: Mapping | None, project: str = "") -> None:
        """Remember, until a start is approved, the chat it was asked for in, which hears of the end, and the
        root of the *project* whose app it is. Its recipe may name another command by the time it runs."""
        if not origin and not project:
            return
        with contextlib.closing(self._connect()) as conn:
            conn.execute("INSERT OR REPLACE INTO asked (task_id, origin, at, project) VALUES (?,?,?,?)",
                         (task_id, json.dumps(dict(origin)) if origin else "", self._clock(), project))
            conn.execute("DELETE FROM asked WHERE at<?", (self._clock() - 30 * 86_400,))

    def asked_for(self, task_id: int, project: str) -> None:
        """The start asked for as *task_id* is the app of *project*, whatever its recipe says today."""
        with contextlib.closing(self._connect()) as conn:
            conn.execute("INSERT INTO asked (task_id, origin, at, project) VALUES (?,'',?,?) "
                         "ON CONFLICT(task_id) DO UPDATE SET project=excluded.project", (task_id, self._clock(), project))

    def asked_again(self, task_id: int, record: Mapping) -> None:
        """The start asked for as *task_id* is *record* once more: it belongs to the same conversation, wherever
        it was asked for, and is still that project's app."""
        if record["project"]:
            self.asked_for(task_id, record["project"])
        origin = json.dumps(dict(record["origin"])) if record["origin"] else ""
        with contextlib.closing(self._connect()) as conn:
            conn.execute("INSERT INTO asked (task_id, origin, at, project) VALUES (?,?,?,'') "
                         "ON CONFLICT(task_id) DO UPDATE SET origin=excluded.origin", (task_id, origin, self._clock()))

    def asked(self) -> list[dict]:
        """The starts of a project's app that did not run yet, newest first: ``task_id`` and ``project``.
        One that was refused is among them; its task says so."""
        with contextlib.closing(self._connect()) as conn:
            return [dict(row) for row in conn.execute("SELECT task_id, project FROM asked WHERE project!='' ORDER BY task_id DESC")]

    def _asked(self, task_id: int | None) -> tuple[str, str]:
        with contextlib.closing(self._connect()) as conn:
            row = conn.execute("DELETE FROM asked WHERE task_id=? RETURNING origin, project", (task_id,)).fetchone()
        return (row["origin"] or "", row["project"] or "") if row else ("", "")

    def _rows(self, where: str = "1", values: tuple = (), limit: int = MAX_RECORDS + MAX_RUNNING) -> list[dict]:
        with contextlib.closing(self._connect()) as conn:
            return [dict(row) for row in conn.execute(
                f"SELECT * FROM processes WHERE {where} ORDER BY started_at DESC, rowid DESC LIMIT ?",  # nosec B608 - fixed text
                (*values, limit))]

    def _set(self, ident: str, **values: Any) -> None:
        with contextlib.closing(self._connect()) as conn:
            conn.execute(f"UPDATE processes SET {', '.join(f'{key}=?' for key in values)} WHERE id=?",  # nosec B608 - our own names
                         (*values.values(), ident))

    def get(self, ident: object) -> dict:
        """The record of the program named by *ident*, or by a start of it that only one has."""
        text = str(ident or "").strip().lower()
        text = text if text.startswith("proc_") else f"proc_{text}"
        rows = self._rows("id LIKE ? ESCAPE '\\'", (text.replace("_", "\\_") + "%",), 2) if _ID.fullmatch(text) else []
        rows = [row for row in rows if row["id"] == text] or rows
        if len(rows) != 1:
            raise ProcessRefused("process_unknown" if not rows else "process_ambiguous",
                                 "There is no background program with that id." if not rows
                                 else "More than one background program starts with that id. Write more of it.")
        return self.view(rows[0])

    def list(self, *, running: bool = False, limit: int = 50, sessions: Collection[str] | None = None) -> list[dict]:
        """The newest programs. *sessions* leaves those that were asked for in one of these conversations."""
        where = "status='running'" if running else "1"
        if sessions is None:
            return [self.view(row) for row in self._rows(where, limit=limit)]
        # Where one was asked for is inside a text that may be sealed, so SQL cannot look for it. There are few rows.
        return [row for row in map(self.view, self._rows(where)) if session_of(row) in sessions][:limit]

    def moved(self, old: str, new: str, *, channel: str | None = None) -> int:
        """The conversation *old* goes on as *new*, and with it what it runs and the starts it still waits for.
        With *channel*, only what was asked for from that one. How many."""
        count = 0
        with contextlib.closing(self._connect()) as conn, one_writer(conn):
            for table, key in (("processes", "id"), ("asked", "task_id")):
                for row in conn.execute(f"SELECT {key}, origin FROM {table} WHERE origin!=''").fetchall():  # nosec B608 - fixed names
                    origin = json.loads(row["origin"])
                    if origin.get("session") != old or (channel is not None and origin.get("channel") != channel):
                        continue
                    origin = {**{name: value for name, value in origin.items() if name != "instance"}, "session": new}
                    conn.execute(f"UPDATE {table} SET origin=? WHERE {key}=?", (json.dumps(origin), row[key]))  # nosec B608
                    count += 1
        return count

    def of_task(self, task_id: int) -> dict | None:
        rows = self._rows("task_id=?", (task_id,), 1)
        return self.view(rows[0]) if rows else None

    def untold(self, since: float) -> list[dict]:
        """Those that ended after *since* and whose chat has not heard of it. One on another machine may have ended
        long before the hub learned of it, and then that is what counts."""
        return [self.view(row) for row in self._rows(
            "status!='running' AND told=0 AND origin!='' AND MAX(ended_at, COALESCE(json_extract(NULLIF(remote,''),'$.heard'),0))>=?",
            (since,))]

    def told(self, ident: str) -> bool:
        """Mark it told; whether it was not before. Two hubs or two sweeps cannot both tell it."""
        with contextlib.closing(self._connect()) as conn:
            return conn.execute("UPDATE processes SET told=1 WHERE id=? AND told=0", (ident,)).rowcount == 1

    def view(self, row: Mapping) -> dict:
        shown = {key: row[key] for key in _COLUMNS if key not in ("start", "ns", "boot", "told", "dropped", "origin", "mark", "remote")}
        away = json.loads(row["remote"]) if row["remote"] else None
        shown["elsewhere"] = away is not None
        # A machine that does not answer: since when, why, and whether the program is to end once it does.
        shown["unreachable"] = ({"since": away["since"], "code": away["code"], "why": away["problem"], "stopping": WHY.get(away["asked"], "")}
                                if away and away["since"] is not None and row["status"] == RUNNING else None)
        shown["left"] = away["left"] if away else 0
        shown["project"] = shown["project"] or ""
        shown["origin"] = json.loads(row["origin"]) if row["origin"] else None
        shown["said"] = said(shown, self._clock())
        return shown

    def log(self, record: Mapping) -> _Log:
        live = self._live.get(record["id"])
        if live is not None:
            return live.log
        dropped = self._rows("id=?", (record["id"],), 1)
        return _Log(self.folder, record["id"], (dropped[0]["dropped"] or 0) if dropped else 0)

    def holds(self, pid: object) -> bool:
        """Whether *pid* is a program of this hub that still runs."""
        return any(live.proc is not None and live.proc.pid == pid and live.proc.returncode is None
                   for live in tuple(self._live.values()))

    # ── one starts ───────────────────────────────────────────────────────

    def room(self, port: int | None = None) -> None:
        """Refuse one more program than may run, and a second one for the same *port*: the first may not listen
        on it yet, and the one that comes second would end and look like a project that does not start."""
        if len(self._live) >= MAX_RUNNING:
            raise ProcessRefused("process_limit", f"{MAX_RUNNING} background programs are running already. Stop one first.")
        holder = next((ident for ident, held in self._ports.items() if port is not None and held == port), "")
        if holder:
            raise ProcessRefused("port_in_use", f"The background program {holder} was started for port {port} already. "
                                                "Stop that one first. This one does not run.")

    async def adopt(self, proc: Any, *, command: str, cwd: str, target: str, minutes: int, task_id: int | None = None,
                    agent: str = "", ready_port: int | None = None, ready_path: str | None = None,
                    network: Any = None, mark: str = "", sink: Callable[[str, bytes], None] | None = None,
                    watch: Any = None, output_mb: int | None = None) -> dict:
        """Keep *proc*, just started in a session of its own with one pipe for all its output and *mark* as
        its :data:`MARK`. *sink* hears its output as it comes (:attr:`_Log.sink`). *watch* holds it to the limits
        of its target (:class:`.target_limits.Watch`).
        One that cannot be recorded is ended and refused: nothing runs that nobody can find."""
        ident, now = f"proc_{secrets.token_hex(4)}", self._clock()
        try:
            self.room(ready_port)                    # two starts may have been approved at once
            _hold(proc)
        except ProcessRefused:
            await _end_group(proc, 0)
            raise
        identity = self._identity(proc.pid) or {}
        row = self._new(ident, now, task_id=task_id, agent=agent, target=target, command=command, cwd=cwd, minutes=minutes,
                        ready_port=ready_port, ready_path=ready_path or "/", pid=proc.pid, start=identity.get("start") or "",
                        ns=identity.get("ns") or "", boot=identity.get("boot") or "", mark=mark, output_mb=output_mb)
        if ready_port is not None:
            self._ports[ident] = ready_port         # nothing was awaited since `room` looked
        try:
            await asyncio.to_thread(self._record, row)
        except BaseException as exc:
            self._ports.pop(ident, None)
            await _end_group(proc, 0)
            if not isinstance(exc, Exception):
                raise
            logger.warning("a background program could not be recorded and was ended", exc_info=True)
            raise ProcessRefused("process_not_recorded", "The hub could not record the program, so it ended it.") from exc
        live = self._live[ident] = _Live(ident, proc, _Log(self.folder, ident), network)
        live.log.sink, live.watch, live.most = sink, watch, output_mb and output_mb * remote_jobs.MB
        live.task = asyncio.create_task(self._follow(live, dict(row)), name=f"background program {ident}")
        shown = self.view(row)
        self._tell(self.on_start, shown)
        return shown

    @staticmethod
    def _new(ident: str, now: float, *, minutes: int, **more: Any) -> dict[str, Any]:
        return {**dict.fromkeys(_COLUMNS), "id": ident, "origin": "", "project": "", "minutes": minutes, "started_at": now,
                "ends_at": now + minutes * 60, "status": RUNNING, "why": "", "dropped": 0, "told": 0, **more}

    def _record(self, row: dict[str, Any]) -> None:
        row["origin"], row["project"] = self._asked(row["task_id"])      # what `asked_in` kept
        with contextlib.closing(self._connect()) as conn:
            conn.execute(f"INSERT INTO processes ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",  # nosec B608 - our own names
                         tuple(row.values()))

    # ── one starts on another machine (H588) ─────────────────────────────

    async def start_elsewhere(self, transport: Any, argv: list[str], folder: str, *, command: str, target: str, minutes: int,
                              task_id: int | None = None, agent: str = "", output_mb: int | None = None) -> dict:
        """Start *argv* on the machine *target* by the *transport* that crossed the gates, and follow it from here.
        It is recorded first, so one whose answer is lost is looked for and never started twice."""
        self.room()
        ident, now, name = f"proc_{secrets.token_hex(4)}", self._clock(), secrets.token_hex(16)
        state = remote_jobs.new_state(transport.host_for(target), output_mb)
        job = remote_jobs.Job(name, target, state["host"])
        row = self._new(ident, now, task_id=task_id, agent=agent, target=target, command=command, cwd=folder, minutes=minutes,
                        ready_path="/", mark=name, output_mb=output_mb or remote_jobs.OUTPUT_MB, remote=json.dumps(state))
        live = self._live[ident] = remote_jobs.Away(ident, job, _Log(self.folder, ident), state)    # its place is taken now
        try:
            await asyncio.to_thread(self._record, row)
        except BaseException as exc:
            if not isinstance(exc, Exception):        # whoever asked is gone; the name is taken, so it cannot begin later
                live.asked = "run"
                self._follow_elsewhere(live, row)
                raise
            self._live.pop(ident, None)
            logger.warning("a background program could not be recorded and was not started", exc_info=True)
            raise ProcessRefused("process_not_recorded", "The hub could not record the program, so it did not start it.") from exc
        try:
            state["began"] = await job.start(transport, argv, folder, seconds=minutes * 60, most=state["most"])
        except (remote_jobs.StartRefused, remote_jobs.Unreachable) as refused:
            self._live.pop(ident, None)
            await asyncio.to_thread(self._forget, ident)
            said = str(refused) if isinstance(refused, remote_jobs.StartRefused) else f"{target}: {refused.said}. Nothing ran."
            raise ProcessRefused(refused.reason, said) from refused
        except BaseException:                          # whoever asked is gone; it may have begun
            live.asked = "run"
            self._follow_elsewhere(live, row)
            raise
        self._follow_elsewhere(live, row)
        shown = self.view({**row, "remote": json.dumps(state)})
        self._tell(self.on_start, shown)
        if not state["began"]:
            shown["said"] = (f"The connection to {target} was lost while the program was being started. The hub looks there until it "
                             "knows whether it began, and does not start it a second time.")
        return {**shown, "began": state["began"]}

    def _to_end(self, ident: str, why: str) -> None:
        with contextlib.closing(self._connect()) as conn:
            conn.execute("UPDATE processes SET remote=json_set(remote,'$.asked',?) WHERE id=? AND status='running'", (why, ident))

    def _forget(self, ident: str) -> None:
        with contextlib.closing(self._connect()) as conn:
            conn.execute("DELETE FROM processes WHERE id=?", (ident,))

    def _follow_elsewhere(self, live: remote_jobs.Away, row: dict[str, Any]) -> None:
        live.task = asyncio.create_task(remote_jobs.follow(self, live, dict(row)), name=f"background program {live.id}")

    async def resume(self) -> int:
        """Follow again what an earlier hub started on other machines; how many. Their output goes on where it stopped."""
        rows = [row for row in await asyncio.to_thread(self._rows, "status='running' AND remote!=''") if row["id"] not in self._live]
        for row in rows:
            state = json.loads(row["remote"])
            log = _Log(self.folder, row["id"], row["dropped"] or 0)
            await asyncio.to_thread(remote_jobs.keep_from, log, state)
            live = self._live[row["id"]] = remote_jobs.Away(
                row["id"], remote_jobs.Job(row["mark"], row["target"], state["host"]), log, state)
            self._follow_elsewhere(live, row)
        return len(rows)

    def _settle_away(self, live: remote_jobs.Away, row: dict, status: str, why: str, code: int | None, ended_at: float) -> None:
        """Record how a program on another machine ended. Its listeners are told in the hub's loop, by its task."""
        live.log.write(b"", last=True)
        live.state["heard"] = self._clock()
        row.update(status=status, why=why, exit_code=code, ended_at=ended_at, remote=json.dumps(live.state))
        self._set(live.id, **{key: row[key] for key in ("status", "why", "exit_code", "ended_at", "remote")}, dropped=live.log.dropped)
        self._prune()

    def _over_elsewhere(self, live: remote_jobs.Away, row: dict) -> None:
        self._live.pop(live.id, None)
        live.ended.set()
        self._tell([*live.listeners, *self.on_end], self.view(row))

    def when_ended(self, ident: str, listener: Callable[[dict], Any]) -> None:
        """Call *listener* with the record once this program ended; now, when it has."""
        live = self._live.get(ident)
        if live is not None:
            live.listeners.append(listener)
        else:
            self._tell([listener], self.get(ident))

    @staticmethod
    def _tell(listeners: list[Callable[[dict], Any]], record: dict) -> None:
        for listener in tuple(listeners):
            try:
                listener(record)
            except Exception:
                logger.warning("a listener of background programs failed", exc_info=True)

    # ── while it runs ────────────────────────────────────────────────────

    async def _pump(self, live: _Live) -> None:
        printed = 0
        while chunk := await live.proc.stdout.read(65_536):
            printed += len(chunk)
            if live.most is not None and printed > live.most and not live.asked:
                live.asked = "output_limit"
                live.wake.set()
            if await asyncio.to_thread(live.log.write, chunk):
                await asyncio.to_thread(self._set, live.id, dropped=live.log.dropped)

    def wake_all(self) -> None:
        """Wake every live follower at once so an engaged stop ends programs without waiting."""
        for live in tuple(self._live.values()):
            wake = getattr(live, "wake", None)
            if wake is not None:
                wake.set()

    def _why(self, row: Mapping) -> str:
        try:
            if self._estop is not None:
                stopped = self._estop(row) if self._estop_takes_row else self._estop()
                if stopped:
                    return stopped if isinstance(stopped, str) else "estop"
        except Exception:
            return "estop"                          # a stop switch that cannot be read is on
        if self._clock() >= row["ends_at"]:
            return "time_limit"
        try:
            return "" if self.wanted is None or self.wanted(row) else "run"
        except Exception:
            logger.warning("what a background program belongs to could not be read; it goes on", exc_info=True)
            return ""

    async def _follow(self, live: _Live, row: dict) -> None:
        """Until it ends: its output, its limit, the stop switch, its port. Then what is left of its group."""
        proc = live.proc
        pump = asyncio.create_task(self._pump(live))
        over = asyncio.create_task(_exited(proc))
        ask_at = 0.0
        try:
            while not over.done():
                asked = asyncio.create_task(live.wake.wait())
                await asyncio.wait({over, asked}, timeout=_POLL_SECONDS if live.watch is None else LOOK_SECONDS, return_when=asyncio.FIRST_COMPLETED)
                asked.cancel()
                if over.done():
                    break
                why = ""
                if not live.asked and time.monotonic() >= ask_at:     # what it uses is looked at more often than this
                    why, ask_at = await asyncio.to_thread(self._why, row), time.monotonic() + _POLL_SECONDS * 0.9
                if not why and not live.asked and live.watch is not None:
                    why = await asyncio.to_thread(live.watch.over)
                live.asked = live.asked or why      # read again: a stop may have been asked for meanwhile
                if live.asked:
                    await _end_group(proc, live.grace)
                    break
                if row["ready_port"] and row["ready_at"] is None and await answers(row["ready_port"], row["ready_path"]):
                    row["ready_at"] = self._clock()
                    await asyncio.to_thread(self._set, live.id, ready_at=row["ready_at"])
                    self._tell(self.on_ready, self.view(row))
            await over
            await _end_group(proc, 0)                # what it started and left
            if live.watch is not None:
                await asyncio.to_thread(live.watch.end)
                if not live.asked and await asyncio.to_thread(live.watch.overgrown):
                    live.asked = "storage_limit"
            done, _ = await asyncio.wait({pump}, timeout=_DRAIN_SECONDS)
            if done and pump.exception() is not None:
                logger.warning("the output of a background program was lost in part", exc_info=pump.exception())
        except asyncio.CancelledError:
            _kill_now(proc)
            live.asked = live.asked or "hub_stop"
            raise
        finally:
            pump.cancel()
            over.cancel()
            self._settle(live, row)

    def _settle(self, live: _Live, row: dict) -> None:
        self._live.pop(live.id, None)
        self._ports.pop(live.id, None)
        code = live.proc.returncode
        row.update(status=STOPPED if live.asked else EXITED, why=live.asked, ended_at=self._clock(),
                   exit_code=code if isinstance(code, int) else None)
        try:
            live.log.write(b"", last=True)
            self._set(live.id, **{key: row[key] for key in ("status", "why", "ended_at", "exit_code", "ready_at")},
                      dropped=live.log.dropped)
            self._prune()
        except Exception:
            logger.warning("the end of a background program could not be recorded", exc_info=True)
        live.ended.set()
        self._tell([*live.listeners, *self.on_end], self.view(row))

    def _prune(self) -> None:
        for row in self._rows("status!='running'", limit=10_000)[MAX_RECORDS:]:
            _Log(self.folder, row["id"]).remove()
            with contextlib.closing(self._connect()) as conn:
                conn.execute("DELETE FROM processes WHERE id=?", (row["id"],))

    # ── what a person or an agent asks ───────────────────────────────────

    async def read(self, ident: object, after: int | None = None, limit: int = READ_BYTES) -> dict:
        record = await asyncio.to_thread(self.get, ident)
        if isinstance(live := self._live.get(record["id"]), remote_jobs.Away):
            await self._look_now(live, 3.0)
            record = await asyncio.to_thread(self.get, record["id"])
        return {**record, "output": await asyncio.to_thread(self.log(record).read, after, max(1, min(limit, READ_BYTES)))}

    @staticmethod
    async def _look_now(live: remote_jobs.Away, seconds: float) -> None:
        """Have the machine asked now, and wait for its answer at most *seconds*."""
        looked = live.looked
        live.come_near(15)
        waits = [asyncio.create_task(event.wait()) for event in (looked, live.ended)]
        await asyncio.wait(waits, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        for wait in waits:
            wait.cancel()

    async def wait(self, ident: object, seconds: float) -> dict:
        """The record once it ended, answered on its port for the first time, or after *seconds*."""
        record = await asyncio.to_thread(self.get, ident)
        until = time.monotonic() + max(0.0, min(float(seconds), WAIT_SECONDS))
        live = self._live.get(record["id"])
        if isinstance(live, remote_jobs.Away):
            live.come_near(float(seconds))
        while live is not None and time.monotonic() < until:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(min(0.5, max(0.01, until - time.monotonic()))):
                    await live.ended.wait()
            fresh = await asyncio.to_thread(self.get, record["id"])
            if fresh["status"] != RUNNING or fresh["ready_at"] != record["ready_at"]:
                return fresh
        return await asyncio.to_thread(self.get, record["id"])

    async def stop(self, ident: object, *, by: str = "owner") -> dict:
        """End it and all it started. One that ended already is answered as it is, and so is one on a machine that
        does not answer: it is asked to end as soon as the machine does."""
        record = await asyncio.to_thread(self.get, ident)
        live = self._live.get(record["id"])
        if live is not None:
            live.asked = live.asked or by
            live.wake.set()
            if live.proc is None:                      # noted now: the hub may go before the machine answers
                with contextlib.suppress(sqlite3.Error, OSError):         # then its follower notes it
                    await asyncio.to_thread(self._to_end, live.id, live.asked)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(GRACE_SECONDS + (15 if live.proc is not None else 25)):
                    await live.ended.wait()
        return await asyncio.to_thread(self.get, record["id"])

    async def shutdown(self, grace: float = 1.5) -> int:
        """End all of them with the hub; how many ran. *grace* fits what a closing hub has for one step. Those on
        other machines go on, and the next start of the hub follows them again."""
        away = [live for live in self._live.values() if live.proc is None]
        for live in away:
            self._live.pop(live.id, None)
            if live.task is not None:
                live.task.cancel()
        if away:
            await asyncio.wait({live.task for live in away if live.task is not None}, timeout=grace)
        lives = tuple(self._live.values())
        for live in lives:
            live.asked, live.grace = live.asked or "hub_stop", grace
            live.wake.set()
        if lives:
            await asyncio.wait({live.task for live in lives if live.task is not None}, timeout=grace + 5)
        if self.containers is not None:
            await self.containers.shutdown()
        return len(lives)

    # ── after an unclean end of the hub ──────────────────────────────────

    def recover(self) -> int:
        """End what an earlier hub left running, and record what became of it. How many there were."""
        from . import docker_session

        if (self.folder.parent / docker_session.FOLDER).is_dir():
            docker_session.of(self).recover()
        left = self._rows("status='running' AND started_at<? AND COALESCE(remote,'')=''", (self._born,))
        for row in left:
            # Its pid with the same start time is that program; another program may have the number now.
            found = self._probe({"target": row["pid"], **{key: row[key] for key in ("start", "ns", "boot")}})
            alive, why = found == "alive", "hub_lost"
            if os.name == "posix":                    # on Windows the job ended all of it with the hub
                # A number is not given again while a process is in its session: where another program has it
                # ("reused"), or in another boot or namespace ("ns"), nothing of this one is left.
                rest = _session(row["pid"]) if found in ("dead", "unknown") else {}
                ours = any(_has_mark(pid, row["mark"]) for pid in rest)
                alive = alive or ours and row["pid"] in rest           # its start time was not recorded, or not readable
                if alive or ours:
                    self._end_left(row["pid"])
                if rest and not alive:
                    why = REST_ENDED if ours else REST_LEFT
            self._set(row["id"], status=STOPPED if alive else LOST, why=why, ended_at=self._clock())
            logger.info("background program %s was left by an earlier hub: %s", row["id"], {
                REST_ENDED: "it had ended, and what it had started was ended now",
                REST_LEFT: "it had ended, and what still runs in its session may be of another program and was left alone",
            }.get(why, "ended now" if alive else "no longer running"))
        return len(left)

    @staticmethod
    def _end_left(leader: int) -> None:
        _signal(leader, signal.SIGTERM)
        until = time.monotonic() + GRACE_SECONDS
        while _signal(leader, 0) and time.monotonic() < until:
            time.sleep(0.05)
        _signal(leader, signal.SIGKILL)


async def _exited(proc: Any) -> None:
    """Until the program itself ended. ``proc.wait()`` also waits for what it started, which holds its output."""
    while proc.returncode is None:
        await asyncio.sleep(0.1)


def _hold(proc: Any) -> None:
    """Windows: put the program into a job of its own, which ends all of it: when it is told to, and when the
    hub is gone, whatever ended the hub. A program that cannot be held does not run. POSIX: its group does it."""
    if os.name != "nt":
        return
    from agents.core.sandbox import Sandbox

    Sandbox._bind_windows_job(proc)
    if getattr(proc, "_nerva_win_job", None) is None:
        raise ProcessRefused("process_not_held", "This computer does not let the hub end the program with all it starts, "
                                                 "so it was ended at once.")


def _kill_now(proc: Any) -> None:
    if os.name == "posix":
        _signal(proc.pid, signal.SIGKILL)
    else:
        from agents.core.sandbox import Sandbox

        Sandbox._release_windows_job(proc, terminate=True)
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()


async def _end_group(proc: Any, grace: float) -> None:
    """Ask the group to end, give it *grace* seconds, then kill what is left of it. Windows has no such
    question for a program without a window, so there it is ended at once."""
    from .local_transport import LocalHostTransport

    if os.name == "posix" and grace:
        _signal(proc.pid, signal.SIGTERM)
        until = time.monotonic() + grace
        while time.monotonic() < until and (proc.returncode is None or _signal(proc.pid, 0)):
            await asyncio.sleep(0.05)
    if proc.returncode is None:
        _kill_now(proc)
        await LocalHostTransport._kill(proc, group=True)
    elif os.name == "posix":
        _signal(proc.pid, signal.SIGKILL)
    else:
        _kill_now(proc)


def _span(seconds: float) -> str:
    minutes = round(seconds / 60)
    return f"{round(seconds)} s" if seconds < 90 else f"{minutes} min" if minutes < 120 else f"{minutes // 60} h {minutes % 60} min"


def said(record: Mapping, now: float) -> str:
    """How it is with one program, in a sentence without its command."""
    from agents.core import owner_clock

    status, where = record["status"], f" on {record['target']}" if record.get("elsewhere") else ""
    if status == RUNNING and (away := record.get("unreachable")):
        ask = (f"It is ended as soon as {record['target']} answers ({away['stopping']})." if away["stopping"] else
               "The hub goes on asking.")
        return (f"Not known since {owner_clock.shown(away['since'])}: {away['why']}. If it still runs{where}, it ends there at "
                f"{owner_clock.shown(record['ends_at'])} at the latest. {ask}")
    if status == RUNNING:
        port = record["ready_port"]
        ready = "" if not port else (f", answers on port {port}" if record["ready_at"] else f", does not answer on port {port} yet")
        return f"Running{where} for {_span(max(0, now - record['started_at']))}{ready}; ends at {owner_clock.shown(record['ends_at'])} at the latest."
    lasted = f" after {_span(max(0, (record['ended_at'] or now) - record['started_at']))}"
    more = "" if not record.get("left") else f" {record['left']} of its processes could not be ended and still run{where}."
    if status == LOST and record["why"] in ELSEWHERE_LOST:
        return ELSEWHERE_LOST[record["why"]].format(target=record["target"]) + more
    if status == LOST:
        rest = {REST_ENDED: " What it had started still ran and was ended when the hub came back.",
                REST_LEFT: f" Programs in its session {record['pid']} still run. The hub cannot tell whether it started them, "
                           "so it left them alone."}
        return "It ended while the hub was not running, so its exit code is not known." + rest.get(record["why"], "")
    if status == STOPPED:
        return f"Ended{lasted}: {WHY.get(record['why'], record['why'])}.{more}"
    code = record["exit_code"]
    if isinstance(code, int) and code < 0:
        return f"Ended{lasted} by signal {-code}."
    return (f"Ended{lasted} with exit code {code}." if code is not None else f"Ended{lasted}.") + more


__all__ = ["EXITED", "LOST", "MAX_MINUTES", "MAX_RUNNING", "READ_BYTES", "RUNNING", "STOPPED", "WAIT_SECONDS", "ProcessRefused",
           "Processes", "answers", "port_taken", "said", "session_of"]
