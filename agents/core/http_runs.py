"""H476: one long agent run over HTTP, under one id: start, poll, watch, steer, stop, approve.

A run is an ordinary owner turn of ``POST /chat/stream``: the same checks, tools, memory, Action
Kernel and approval queue. What differs is who holds it. The hub does, not the request that
started it, so a run goes on with nobody watching and any number of readers may come and go.

- The row (:func:`initialize`) lives in the checkpoint database beside its conversation. It
  holds the state, the final reply and which approvals the turn asked for, never the question.
  Deleting, replacing or forgetting the conversation empties it (state ``erased``); the id and
  the digest of its ``Idempotency-Key`` stay, so a retry never starts the run again.
- The events are in memory only, numbered from 1. The oldest are folded into one ``replay``
  event (``chat_reconnect._Head``) when a run says more than :data:`MAX_BYTES`. After a restart,
  or once a later run needs the place, a reader gets the state instead of the events.
- A run that was working when the hub stopped reads as ``interrupted``. It is never run again.
- The run ends when the credential that started it is revoked.

Nothing here approves anything: ``/approval`` is the decision route of the inbox, for the cards
this run asked for, and a steer is guidance that can never lift a gate (``turn_steer``).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
import threading
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator
from contextlib import aclosing, suppress
from typing import Any

from . import chat_reconnect, turn_interrupts
from .persistence.shared_file import reading

logger = logging.getLogger("nerva.runs")

QUEUED, RUNNING, WAITING_INPUT, WAITING_APPROVAL = "queued", "running", "waiting_input", "waiting_approval"
COMPLETED, FAILED, STOPPED, INTERRUPTED, ERASED = "completed", "failed", "stopped", "interrupted", "erased"
#: Nothing more happens in a run that reads as one of these.
ENDED = frozenset({COMPLETED, FAILED, STOPPED, INTERRUPTED, ERASED})

MAX_RUNNING = 8
#: Runs whose events are kept: those at work, then the newest that ended.
MAX_KEPT = 24
MAX_FRAMES = 8192
MAX_BYTES = 2 * 1024 * 1024
MAX_READERS = 16
MAX_RESULT_CHARS = 256 * 1024
KEPT_SECONDS = 3600
ROW_DAYS = 30
MAX_ROWS = 1000
POLL_SECONDS = 1.0

_lock = threading.Lock()         # a conversation can be erased from a storage thread
_live: dict[str, Run] = {}

_FIELDS = ("id", "session_id", "agent", "state", "hub", "created_at", "started_at", "ended_at", "result",
           "result_cut", "error", "approvals", "usage", "last_event")
_SELECT = f"SELECT {','.join(_FIELDS)} FROM http_runs"    # nosec B608 - fixed column names


# ── the rows ─────────────────────────────────────────────────────────────────


def initialize(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS http_runs (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, agent TEXT NOT NULL, state TEXT NOT NULL, hub TEXT NOT NULL,
        created_at REAL NOT NULL, started_at REAL, ended_at REAL, result TEXT, result_cut INTEGER NOT NULL DEFAULT 0,
        error TEXT, approvals TEXT NOT NULL DEFAULT '[]', usage TEXT, last_event INTEGER NOT NULL DEFAULT 0,
        idem TEXT UNIQUE, fingerprint TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS http_runs_created ON http_runs(created_at)")
    for name, when in (("delete", "AFTER DELETE ON sessions"),
                       ("replace", "AFTER UPDATE OF instance_id ON sessions"
                                   " WHEN OLD.instance_id IS NOT NEW.instance_id")):
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS http_runs_{name} {when} BEGIN"
                     f" {_ERASE} WHERE session_id=OLD.id; END")     # nosec B608 - fixed text


_ERASE = ("UPDATE http_runs SET state='erased', session_id='', agent='', result=NULL, result_cut=0, error=NULL,"
          " approvals='[]', usage=NULL")


def clear(cp: Any, session: str | None) -> None:
    """Forget what the runs of one conversation said, or every run, when its history is forgotten."""
    with cp._lock, cp._conn as db:
        db.execute(f"{_ERASE} WHERE ? IS NULL OR session_id=?", (session, session))     # nosec B608 - fixed text


def store(orch: Any):
    """The checkpoint store, or None for a hub without one: it can then run nothing by id."""
    from .checkpoint import CheckpointManager

    cp = getattr(orch, "checkpoints", None)
    return cp if isinstance(cp, CheckpointManager) and cp._conn is not None else None


def _key(value: str) -> str:
    return hashlib.sha256(f"runs\0{value}".encode()).hexdigest()


def by_key(cp: Any, key: str) -> tuple[str, str] | None:
    """``(run id, fingerprint)`` of the request that used this ``Idempotency-Key``."""
    with reading(cp) as conn:
        row = conn.execute("SELECT id,fingerprint FROM http_runs WHERE idem=?", (_key(key),)).fetchone()
    return (row[0], row[1]) if row else None


def _insert(cp: Any, run: Run, key: str | None, fingerprint: str | None) -> None:
    now = time.time()
    with cp._lock, cp._conn as db:
        db.execute("DELETE FROM http_runs WHERE created_at<?", (now - ROW_DAYS * 86400,))
        # A key answers a retry for a day at least, however many runs there were.
        db.execute("DELETE FROM http_runs WHERE created_at<? AND id NOT IN"
                   " (SELECT id FROM http_runs ORDER BY created_at DESC LIMIT ?)", (now - 86400, MAX_ROWS))
        db.execute("INSERT INTO http_runs(id,session_id,agent,state,hub,created_at,idem,fingerprint)"
                   " VALUES(?,?,?,?,?,?,?,?)",
                   (run.id, run.session_id, run.agent, RUNNING, run.hub, run.created_at,
                    _key(key) if key else None, fingerprint))


def _finish(cp: Any, run: Run, end: dict) -> None:
    """Write how the run ended. A row that was emptied meanwhile stays empty."""
    with cp._lock, cp._conn as db:
        db.execute("UPDATE http_runs SET session_id=?,state=?,started_at=?,ended_at=?,result=?,result_cut=?,error=?,"
                   "approvals=?,usage=?,last_event=? WHERE id=? AND state=?",
                   (end["session_id"], end["state"], run.started_at, end["ended_at"], end["result"],
                    int(end["result_cut"]), json.dumps(end["error"]) if end["error"] else None,
                    json.dumps(end["approvals"]), json.dumps(end["usage"]) if end["usage"] else None,
                    run.seq + 1, run.id, RUNNING))          # + 1: the state event that follows


def _from_row(row: tuple) -> Run:
    data = dict(zip(_FIELDS, row, strict=True))
    run = Run(data["id"], data["session_id"], data["agent"], hub=data["hub"], created_at=data["created_at"])
    run.state = INTERRUPTED if data["state"] == RUNNING else data["state"]
    run.started_at, run.ended_at = data["started_at"], data["ended_at"]
    run.result, run.result_cut = data["result"], bool(data["result_cut"])
    run.error = json.loads(data["error"]) if data["error"] else None
    if run.state == INTERRUPTED and run.error is None:
        run.error = _INTERRUPTED
    run.approvals = json.loads(data["approvals"])
    run.usage = json.loads(data["usage"]) if data["usage"] else None
    run.seq, run.done = data["last_event"], True
    return run


def find(orch: Any, run_id: str) -> Run | None:
    """The run at work or kept in memory, else what its row says."""
    with _lock:
        run = _live.get(run_id)
    if run is not None:
        return run
    cp = store(orch)
    if cp is None:
        return None
    with reading(cp) as conn:
        row = conn.execute(f"{_SELECT} WHERE id=?", (run_id,)).fetchone()
    return _from_row(row) if row else None


def recent(orch: Any, limit: int) -> list[Run]:
    cp = store(orch)
    if cp is None:
        return []
    with reading(cp) as conn:
        rows = conn.execute(f"{_SELECT} ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)).fetchall()
    with _lock:
        live = dict(_live)
    return [live.get(row[0]) or _from_row(row) for row in rows]


# ── one run ──────────────────────────────────────────────────────────────────

_INTERRUPTED = {"code": "interrupted", "message": (
    "The hub stopped this run before it ended. It is not started again. Check its conversation and the "
    "approval inbox before you repeat it: a step may have been done.")}
_REVOKED = {"code": "credential_revoked", "message": (
    "The sign-in that started this run no longer opens the hub, so the run was stopped. What it asked "
    "approval for stays in the approval inbox.")}


class _Head(chat_reconnect._Head):
    """The folded start of a run. Of the run's own states only the last one matters."""

    def __init__(self):
        super().__init__()
        self.state = None

    def add(self, frame):
        event = chat_reconnect._event(frame.decode())
        if event.get("type") == "run":
            self.state = event
        else:
            super().add(frame)

    def replay(self):
        event = super().replay()
        if self.state:
            event["events"].append(self.state)
        return event


class Run:
    def __init__(self, ident: str, session_id: str, agent: str, *, hub: str = chat_reconnect.RUN,
                 created_at: float | None = None):
        self.id, self.session_id, self.agent, self.hub = ident, session_id, agent, hub
        self.created_at = time.time() if created_at is None else created_at
        self.started_at = self.ended_at = self.result = self.error = self.usage = None
        self.result_cut = False
        self.state = QUEUED
        self.approvals: list[int] = []
        self.questions: list[dict] = []
        self.frames: deque[bytes] = deque()
        self.head, self.size, self.seq = _Head(), 0, 0
        self.readers = 0
        self.told: tuple | None = None
        self.changed = asyncio.Event()
        self.done = self.settling = self.stop_wanted = False
        self.actor: str | None = None
        self.binding: _Binding | None = None
        self.loop = self.task = self.halted = None

    @property
    def dropped(self) -> int:
        return self.seq - len(self.frames)

    def publish(self, data: str) -> None:
        """Add one event for every reader. A reader that fell behind gets the folded start: the
        run never waits for one."""
        self.seq += 1
        frame = f"id: {self.seq}\n{data}".encode()
        self.frames.append(frame)
        self.size += len(frame)
        while len(self.frames) > MAX_FRAMES or (self.size > MAX_BYTES and len(self.frames) > 1):
            oldest = self.frames.popleft()
            self.size -= len(oldest)
            if self.head.size + len(oldest) > MAX_BYTES // 2:
                self.head.drop()
            self.head.add(oldest.split(b"\n", 1)[1])
        self.wake()

    def wake(self) -> None:
        seen, self.changed = self.changed, asyncio.Event()
        seen.set()

    def tell(self, orch: Any) -> str:
        """Publish the run's state when it is not the one last told; the state."""
        state, cards = standing(orch, self)
        said = (state, tuple((card["task_id"], card["status"]) for card in cards))
        if said != self.told:
            self.told = said
            self.publish(_state_event(self, state, cards))
        return state

    def began(self) -> None:
        if self.state == QUEUED:
            self.state, self.started_at = RUNNING, time.time()
            self.tell(self.binding.orch)

    def halt(self, state: str, error: dict | None) -> None:
        """End the work from outside; the driver writes the row. Work that has ended already is
        left to write it: a task cancelled there would never be done."""
        if self.halted is None and not (self.done or self.settling):
            self.halted = (state, error)
            if self.task is not None and self.task is not asyncio.current_task():
                self.task.cancel()

    def emptied(self) -> None:
        self.halt(ERASED, None)
        self.state, self.session_id, self.agent = ERASED, "", ""
        self.result = self.error = self.usage = None
        self.approvals, self.questions = [], []
        self.frames.clear()
        self.head, self.size = _Head(), 0
        self.wake()


def _state_event(run: Run, state: str, cards: list[dict]) -> str:
    event = {"type": "run", "run_id": run.id, "state": state, "approvals": cards}
    if state in ENDED and run.error:
        event["error"] = run.error
    return f"data: {json.dumps(event)}\n\n"


class _Binding(chat_reconnect.Binding):
    """The conversation a run works in stays the one it started in; no reader is part of it."""

    def __init__(self, orch, session, request, run: Run):
        super().__init__(orch, session, request, agent=run.agent)
        self.run = run

    def signed_in(self) -> bool:
        from .routers.chat_pending import http_actor

        return http_actor(self.request) == self.run.actor

    def begin(self):
        super().begin()
        self.run.began()

    def __call__(self):
        from .app_state import get_orch

        return get_orch() is self.orch and all(
            original is not None and self.instance(sid) == original for sid, original in self.sessions.items())


def cards(orch: Any, run: Run) -> list[tuple[int, Any]]:
    """What this turn asked the owner for: ``(task id, the queue's card or None)``."""
    queue = getattr(orch, "autonomy_queue", None)
    return [(ident, queue.get(ident) if queue is not None else None) for ident in run.approvals]


def _status(card: Any) -> str:
    return str(getattr(card.status, "value", card.status)) if card is not None else "gone"


def standing(orch: Any, run: Run) -> tuple[str, list[dict]]:
    """``(state, approvals)`` as they are now. A turn that ended with a card that waits is
    ``waiting_approval``, and ``running`` again while the approved action runs."""
    from .autonomy.queue import TERMINAL

    found = [{"task_id": ident, "status": _status(card)} for ident, card in cards(orch, run)]
    if run.state == RUNNING and open_questions(orch, run):
        return WAITING_INPUT, found
    if run.state != COMPLETED:
        return run.state, found
    left = {card["status"] for card in found} - {status.value for status in TERMINAL} - {"gone"}
    if left - {"approved", "running"}:
        return WAITING_APPROVAL, found
    return (RUNNING if left else COMPLETED), found


def open_questions(orch: Any, run: Run) -> list[dict]:
    runtime = getattr(orch, "__dict__", {}).get("_pending_inputs")
    return [question for question in run.questions
            if runtime is not None and runtime.http_waiting(question.get("id")) is True]


def public(orch: Any, run: Run, *, full: bool = False) -> dict:
    """What a client polls. *full* adds the reply, the open questions and each card."""
    from .channels.outbound_stream import final_text

    state, approvals = standing(orch, run)
    out = {"object": "nerva.run", "run_id": run.id, "state": state, "ended": state in ENDED,
           "turn_ended": run.done, "session_id": run.session_id or None, "agent": run.agent or None,
           "created_at": run.created_at, "started_at": run.started_at, "turn_ended_at": run.ended_at,
           "error": run.error, "approvals": approvals, "last_event_id": run.seq}
    if full:
        # A credential registered after the reply was written is masked here.
        said = run.result if state != ERASED else None
        out |= {"result": final_text(said) if said is not None else None,
                "result_truncated": run.result_cut, "usage": run.usage,
                "questions": open_questions(orch, run), "events": f"/v1/runs/{run.id}/events"}
    return out


# ── starting and driving ─────────────────────────────────────────────────────


class Refused(RuntimeError):
    def __init__(self, status: int, error: str, detail: str):
        super().__init__(detail)
        self.status, self.error, self.detail = status, error, detail


def admission() -> None:
    """Refuse a new run while the hub takes none."""
    from . import estop

    if estop.is_engaged():
        raise Refused(409, "emergency_stop", "The emergency stop is on, so no run starts. Resume the hub first.")
    with _lock:
        working = sum(not run.done for run in _live.values())
    if working >= MAX_RUNNING:
        raise Refused(429, "too_many_runs", f"{MAX_RUNNING} runs are working already. Wait for one to end, or stop one.")


def prepare(orch: Any, request: Any, session: str, agent: str) -> Run:
    """A run that is not started yet, with the binding its turn is made under."""
    from .routers.chat_pending import http_actor

    run = Run(uuid.uuid4().hex, session, agent)
    run.actor = http_actor(request)
    run.binding = _Binding(orch, session, request, run)
    if run.actor is None or not run.binding.bound():
        raise Refused(503, "runs_unavailable", "The hub cannot keep this conversation, so it cannot keep a run in it.")
    return run


async def start(orch: Any, run: Run, source: AsyncIterator[str], key: str | None, fingerprint: str | None) -> None:
    """Write the row, then let the hub run *source* to its end."""
    cp = store(orch)
    await asyncio.to_thread(_insert, cp, run, key, fingerprint)
    _make_room()
    run.loop = asyncio.get_running_loop()
    with _lock:
        _live[run.id] = run
    run.tell(orch)
    run.task = run.loop.create_task(_drive(orch, cp, run, source), name=f"http-run-{run.id[:8]}")


def _make_room() -> None:
    now = time.time()
    with _lock:
        ended = sorted((run for run in _live.values() if run.done), key=lambda run: run.ended_at or 0)
        spare = len(_live) + 1 - MAX_KEPT
        for number, run in enumerate(ended):
            if number < spare or now - (run.ended_at or 0) > KEPT_SECONDS:
                del _live[run.id]


async def _drive(orch: Any, cp: Any, run: Run, source: AsyncIterator[str]) -> None:
    ended = None
    try:
        async with aclosing(source):
            async for data in source:
                if run.stop_wanted:
                    turn_interrupts.interrupt(run.actor, None, run.id)
                if not run.binding.signed_in():
                    run.halted = run.halted or (STOPPED, _REVOKED)
                    break
                if data.startswith(":"):        # readers have a keepalive of their own
                    continue
                event = chat_reconnect._event(data)
                if event.get("type") == "clarify":
                    run.questions.append(event)
                elif event.get("type") in {"end", "session_replaced"}:
                    ended = event
                run.publish(data)
                run.tell(orch)
    except asyncio.CancelledError:
        if run.halted is None:
            run.halted = (INTERRUPTED, _INTERRUPTED)
    except Exception as exc:
        # The reason can quote the prompt, so only its kind is logged.
        logger.warning("a run ended with %s", type(exc).__name__)
    run.settling = True
    await _settle(orch, cp, run, ended)


async def _settle(orch: Any, cp: Any, run: Run, ended: dict | None) -> None:
    end = {"session_id": run.session_id, "result": None, "result_cut": False, "approvals": [], "usage": None,
           "ended_at": time.time()}
    if run.halted is not None:
        end["state"], end["error"] = run.halted
    elif ended is None:
        end["state"], end["error"] = FAILED, {"code": "incomplete", "message": "The turn ended without an answer."}
    elif ended["type"] == "session_replaced":
        end["state"], end["error"] = FAILED, {"code": "session_replaced",
                                              "message": "The conversation of this run was replaced."}
    else:
        text = str(ended.get("text") or "")
        end["approvals"] = [ident for ident in ended.get("pending_approvals") or [] if isinstance(ident, int)]
        end["usage"] = ended.get("usage")
        end["session_id"] = ended.get("session_id") or run.session_id
        end["state"], end["error"] = _verdict(ended, text)
        if end["state"] == COMPLETED:
            end["result"], end["result_cut"] = text[:MAX_RESULT_CHARS], len(text) > MAX_RESULT_CHARS
    if ERASED not in (run.state, end["state"]):
        try:
            await asyncio.to_thread(_finish, cp, run, end)
        except Exception:
            logger.warning("the end of a run could not be saved; after a restart it reads as interrupted", exc_info=True)
    # In one step, so that nobody polls an end whose last event is still to come.
    run.done, run.questions = True, []
    if ERASED not in (run.state, end["state"]):
        vars(run).update(end)
        run.tell(orch)
    run.wake()


def _verdict(ended: dict, text: str) -> tuple[str, dict | None]:
    """How a turn that gave its end event ended: the hub's own refusals are no result."""
    from . import turn_runtime
    from .llm.base import is_backend_failure_reply
    from .orchestrator import NO_MODEL_REPLY, TURN_BUSY_REPLY

    codes = {str(notice.get("code")) for notice in ended.get("notices") or [] if isinstance(notice, dict)}
    if turn_interrupts.NOTICE_CODE in codes:
        return STOPPED, {"code": "stopped", "message": turn_interrupts.NOTICE_TEXT}
    if ended.get("held"):
        return FAILED, {"code": "held", "message": text}
    completion = (ended.get("outcome") or {}).get("completion") or {}
    known = {TURN_BUSY_REPLY: "conversation_busy", turn_runtime.TURN_CAPACITY_REPLY: "hub_busy",
             turn_runtime.TURN_STALLED_REPLY: "stalled", NO_MODEL_REPLY: "no_model", FAILED_TEXT: "internal_error"}
    code = known.get(text)
    if code is None and (turn_runtime.nothing_sent(text) or is_backend_failure_reply(text)):
        code = "model_unavailable"
    if code is None and turn_runtime.not_answered(text):
        code = "no_answer"
    if code is None and completion.get("kind") in {"failed", "timeout", "unavailable"}:
        code = completion["kind"]
    return (FAILED, {"code": code, "message": text}) if code else (COMPLETED, None)


#: What ``/chat/stream`` ends with when the turn raised.
FAILED_TEXT = "Eroare internă."


# ── acting on a run ──────────────────────────────────────────────────────────


def stop(run: Run) -> bool:
    """Stop the turn at its next safe point; False when it has ended already."""
    if run.done:
        return False
    run.stop_wanted = True              # also for a turn that has not registered yet
    turn_interrupts.interrupt(run.actor, None, run.id)
    return True


def steer(run: Run, message: str) -> tuple[str, int]:
    from .turn_steer import steer_http

    status, pending = steer_http(run.actor, message, turn_id=run.id)
    if status == "queued":
        run.publish(f"data: {json.dumps({'type': 'steer', 'status': 'queued', 'pending': pending})}\n\n")
    return status, pending


def answer(orch: Any, run: Run, prompt: str, value: Any, *, other: bool, cancel: bool) -> str:
    runtime = getattr(orch, "__dict__", {}).get("_pending_inputs")
    if runtime is None or not any(question.get("id") == prompt for question in run.questions):
        return "unavailable"
    return runtime.answer_http(prompt, run.actor, value, other=other, cancel=cancel, owner=True)


async def watch(orch: Any, run_id: str, cursor: int | None, allowed) -> AsyncIterator[bytes]:
    """The run's events after *cursor*, then as they come, until nothing more can happen in it.

    Leaving stops nothing. *allowed* is asked before every event: a revoked reader reads no more."""
    said = None
    while allowed():
        with _lock:
            run = _live.get(run_id)
        if run is None:                 # after a restart, or once a later run took the place
            run = await asyncio.to_thread(find, orch, run_id)
            if run is None:
                return
            state, approvals = standing(orch, run)
            now = (state, tuple((card["task_id"], card["status"]) for card in approvals))
            if now != said:
                said = now
                yield f"id: {run.seq}\n{_state_event(run, state, approvals)}".encode()
            if state in ENDED:
                return
            await asyncio.sleep(POLL_SECONDS)
            yield b": ping\n\n"
            continue
        changed = run.changed
        state = run.state if run.state == ERASED else run.tell(orch)
        if state == ERASED:
            yield _state_event(run, state, []).encode()
            return
        if cursor is None or not run.dropped <= cursor <= run.seq:
            cursor = run.dropped
            if cursor:
                yield f"id: {cursor}\ndata: {json.dumps(run.head.replay())}\n\n".encode()
                continue
        if cursor < run.seq:
            cursor += 1
            yield run.frames[cursor - run.dropped - 1]
            continue
        if run.done and state in ENDED:
            return
        with suppress(TimeoutError):
            await asyncio.wait_for(changed.wait(), POLL_SECONDS if run.done else chat_reconnect.HEARTBEAT_SECONDS)
            continue
        yield b": ping\n\n"


# ── forgetting ───────────────────────────────────────────────────────────────


def _of(session: str | None) -> list[Run]:
    with _lock:
        return [run for run in _live.values() if session is None or run.session_id == session
                or (run.binding is not None and session in run.binding.sessions)]


def forget(session: str | None = None) -> None:
    """The conversation is being erased, on whatever thread: its runs say nothing more."""
    for run in _of(session):
        run.state = ERASED              # before this returns: a reader or the end of the turn sees it
        with suppress(RuntimeError):    # its loop is closed
            run.loop.call_soon_threadsafe(run.emptied)


async def cancel(session: str | None = None) -> None:
    """End the work before its conversation is erased or the hub closes its stores."""
    loop = asyncio.get_running_loop()
    runs = [run for run in _of(session) if run.loop is loop and run.task is not None and not run.done]
    for run in runs:
        run.halt(INTERRUPTED, _INTERRUPTED)
    await asyncio.gather(*(run.task for run in runs), return_exceptions=True)
