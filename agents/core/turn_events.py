"""H194: what a turn did, in the order it happened: its tool calls, the model's thinking and the
approvals it asked for, kept beside the reply for the owner to read.

One :class:`TurnLog` per chat turn, whichever door it came through. The ContextVar holds the
object itself, so a tool call in a child task or a worker thread, which runs with a *copy* of
the context, still reaches the turn that waits for it (``turn_approvals`` does the same).

A display record and nothing more. A row holds a tool's name and state, never its arguments or
its result (``tool_events``), an approval's number, or the thinking a model gave, without
credentials (H495). None of it is part of the conversation: no prompt, summary, search, title or
memory reads this table, and nothing here can approve or run anything.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from .persistence.shared_file import reading
from .security.store_scrub import scrub_stored_text

logger = logging.getLogger("jarvis.turn_events")

SETTING = "channels.keep_model_thinking"
MAX_ROWS = 200
#: Characters of thinking one turn keeps. What is left out is named in the row.
MAX_THOUGHTS = 32 * 1024
#: The newest turns of one conversation that keep their events.
MAX_TURNS = 200
_EXCHANGE = re.compile(r"[0-9a-f]{16}\Z")
_ENDED = frozenset({"done", "failed", "waiting", "stopped"})
_STOPPED = frozenset({"tool_loop_repeated", "tool_loop_failing", "tool_cap_reached"})


def initialize(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS session_turn_events (
        session_id TEXT NOT NULL, instance TEXT NOT NULL, exchange TEXT NOT NULL, events TEXT NOT NULL,
        PRIMARY KEY(session_id, instance, exchange))""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS turn_events_delete
        AFTER DELETE ON sessions BEGIN
        DELETE FROM session_turn_events WHERE session_id=OLD.id;
        END""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS turn_events_replace
        AFTER UPDATE OF instance_id ON sessions WHEN OLD.instance_id IS NOT NEW.instance_id BEGIN
        DELETE FROM session_turn_events WHERE session_id=OLD.id;
        END""")


def clear(cp, sid: str | None) -> None:
    with cp._lock, cp._conn as db:
        db.execute("DELETE FROM session_turn_events WHERE ? IS NULL OR session_id=?", (sid, sid))


# ── while the turn runs ──────────────────────────────────────────────────────


def _kept_nowhere() -> bool:
    """The turn read what no store may keep: the owner's private notes, or bank figures."""
    from .memory.interrupted import _kept_nowhere as kept_nowhere

    return kept_nowhere()


def _of_a_sub_agent() -> bool:
    from .turn_approvals import _child_approvals

    return bool(_child_approvals.get())


class TurnLog:
    """The rows of one turn. *listen* hears each row as it changes, from whichever thread."""

    def __init__(self, listen: Callable[[dict], None] | None = None) -> None:
        self.rows: list[dict] = []
        self.left_out = 0
        self.session = self.exchange = None
        self.closed = self.private = False
        self._listen = listen
        self._calls: dict[str, dict] = {}
        self._thoughts = 0
        self._lock = threading.Lock()

    def _say(self, row: dict) -> None:
        listen = self._listen
        if listen is None:
            return
        try:
            listen(dict(row))
        except Exception:       # a page that cannot be told must not end the turn
            self._listen = None
            logger.debug("a turn's listener failed; dropped", exc_info=True)

    def _add(self, kind: str, **fields: Any) -> dict | None:
        """The caller holds the lock."""
        if self.closed:
            return None
        if _kept_nowhere():
            self.private = True
        if len(self.rows) >= MAX_ROWS:
            self.left_out += 1
            return None
        row = {"seq": len(self.rows) + 1, "at": datetime.now(UTC).isoformat(), "kind": kind, **fields,
               **({"sub_agent": True} if _of_a_sub_agent() else {})}
        self.rows.append(row)
        return row

    def tool(self, event: dict) -> None:
        """A row of the tool trail (``tool_events``): the call it belongs to starts or moves on."""
        name, what, status = (event.get(key) for key in ("tool", "event", "status"))
        if not isinstance(name, str) or not name or not isinstance(what, str):
            return
        state = ("waiting" if what == "tool_failed" and status == "approval_required"
                 else "failed" if what == "tool_failed"
                 else "done" if what == "tool_result"
                 else "stopped" if what in _STOPPED
                 else "requested" if what == "tool_requested"
                 else "running" if what in ("tool_started", "tool_heartbeat") else None)
        if state is None:
            return
        key = str(event.get("call_id") or name)
        with self._lock:
            row = self._calls.get(key)
            ended = row is not None and row["state"] in _ENDED
            if ended and what == "tool_heartbeat":
                return
            if row is None or (ended and what in ("tool_requested", "tool_started")):
                row = self._add("tool", tool=name[:128], state=state)
                if row is None:
                    return
                self._calls[key] = row
            elif ended or row["state"] == state:
                return
            row["state"] = state
            if state == "failed" and isinstance(status, str):
                row["reason"] = status[:128]
            self._say(row)

    def thought(self, text: str) -> None:
        """What the model said it thought before this step. A sub-agent's stays its own."""
        text = scrub_stored_text(text.strip())
        if not text or _of_a_sub_agent():
            return
        with self._lock:
            room = max(0, MAX_THOUGHTS - self._thoughts)
            kept = text[:room]
            row = self._add("thought", text=kept, **({"cut": True} if len(kept) < len(text) else {}))
            if row is not None:
                self._thoughts += len(kept)
                self._say(row)

    def approval(self, task_id: int) -> None:
        with self._lock:
            row = self._add("approval", task_id=task_id)
            if row is not None:
                self._say(row)


_log: ContextVar[TurnLog | None] = ContextVar("nerva_turn_events", default=None)


@contextmanager
def listening(listen: Callable[[dict], None] | None) -> Iterator[None]:
    """The next turn started in this context tells *listen* about each of its events."""
    token = _log.set(TurnLog(listen))
    try:
        yield
    finally:
        _log.reset(token)


def begin() -> object:
    """Open the log of one turn, or take the one its door opened. A turn inside a turn (a step
    of a workflow) answers a question of its own and keeps its own."""
    outer = _log.get()
    fresh = outer is None or outer.closed or outer.exchange is not None
    return _log.set(TurnLog() if fresh else outer)


def asked(session: object, exchange: object) -> None:
    """The question this turn answers was stored in *session* under *exchange*."""
    log = _log.get()
    if log is not None and log.exchange is None and isinstance(exchange, str):
        log.session, log.exchange = str(session or ""), exchange


def note_tool(event: dict) -> None:
    if (log := _log.get()) is not None:
        log.tool(event)


def note_thought(text: object) -> None:
    if (log := _log.get()) is not None and isinstance(text, str):
        log.thought(text)


def note_approval(task_id: int) -> None:
    if (log := _log.get()) is not None:
        log.approval(task_id)


def keep_private() -> None:
    """This turn's reply is kept nowhere, so its thinking is not either."""
    if (log := _log.get()) is not None:
        log.private = True


def exchange() -> str | None:
    """The mark of the question the turn in flight answers, for the page that shows it."""
    log = _log.get()
    return log.exchange if log is not None else None


async def end(orch, token) -> None:
    """The turn is over, however it ended: what it did is saved behind its messages (H426)."""
    log = _log.get()
    _log.reset(token)
    if log is None:
        return
    with log._lock:
        log.closed = True
        rows, private = [dict(row) for row in log.rows], log.private or _kept_nowhere()
    try:
        conversation = getattr(getattr(orch, "memory", None), "conversation", None)
        cp = getattr(orch, "checkpoints", None)
        instance = getattr(conversation, "instances", {}).get(log.session)
        if (not rows or not log.exchange or not instance or getattr(cp, "_conn", None) is None
                or getattr(conversation, "persist", False) is not True):
            return
        if private or orch.get_setting(SETTING, True) is False:
            rows = [row for row in rows if row["kind"] != "thought"]
        if not rows:
            return
        from .memory import persist_lane, persistence

        queue = getattr(orch, "autonomy_queue", None)
        save = persist_lane.LANE.submit(
            persistence.lane_key(log.session),
            lambda _newest: _write(cp, log.session, instance, log.exchange, rows, log.left_out, queue),
            skippable=False, message=False)
        await persist_lane.LANE.ended(save, persist_lane.SAVE_GRACE)
    except Exception:
        logger.warning("the steps of a turn could not be saved", exc_info=True)


def _write(cp, session: str, instance: str, exchange: str, rows: list[dict], left_out: int, queue) -> None:
    for row in rows:
        if row["kind"] == "approval":
            task = _task(queue, row["task_id"])
            if task is not None:        # a queue that starts over gives its numbers out again
                row["born"] = str(task.created_at)
                row.update(_card(task))
    body = json.dumps({"rows": rows, **({"left_out": left_out} if left_out else {})}, ensure_ascii=False)
    with cp._lock, cp._conn as db:
        db.execute("""INSERT OR REPLACE INTO session_turn_events(session_id,instance,exchange,events)
            SELECT id,instance_id,?,? FROM sessions WHERE id=? AND instance_id=?""",
                   (exchange, body, session, instance))
        db.execute("""DELETE FROM session_turn_events WHERE session_id=? AND rowid NOT IN
            (SELECT rowid FROM session_turn_events WHERE session_id=? ORDER BY rowid DESC LIMIT ?)""",
                   (session, session, MAX_TURNS))


# ── when the owner reads it ──────────────────────────────────────────────────


def _task(queue, task_id: int):
    try:
        return queue.get(task_id) if queue is not None else None
    except Exception:
        logger.warning("an approval of a turn could not be read", exc_info=True)
        return None


def _card(task) -> dict:
    """What the transcript says about a request besides its state."""
    from .autonomy.policy import RiskTier

    return {"action": str(task.kind)[:128], "title": scrub_stored_text(str(task.title))[:300],
            "reversible": int(task.risk_tier) <= int(RiskTier.REVERSIBLE)}


def _as_shown(body: str, queue) -> dict:
    """``events`` and ``events_left_out`` of one turn, each approval as it stands now."""
    from .image_cancel import stopped

    kept = json.loads(body)
    shown = []
    for row in kept["rows"]:
        row = dict(row)
        born = row.pop("born", None)
        if row["kind"] == "approval":
            task = _task(queue, row["task_id"])
            same = task is not None and born is not None and str(task.created_at) == born
            row["status"] = "unknown" if not same else "cancelled" if stopped(task.result) else str(task.status)
        shown.append(row)
    return {"events": shown, **({"events_left_out": kept["left_out"]} if kept.get("left_out") else {})}


def _read(cp, session: str, instance: str, marks: set[str]) -> dict[str, str]:
    from .session_continuation import history_identity

    with reading(cp) as conn:
        if history_identity(conn, session)[0] != instance:
            return {}
        kept = ((mark, conn.execute("SELECT events FROM session_turn_events WHERE session_id=? AND instance=? "
                                    "AND exchange=?", (session, instance, mark)).fetchone()) for mark in marks)
        return {mark: row[0] for mark, row in kept if row is not None}


async def of_turn(cp, session: str, instance: str, exchange: str, *, queue=None) -> dict | None:
    """The events of one turn, None when none are kept. For the owner only."""
    if not _EXCHANGE.match(exchange):
        return None

    def read() -> dict | None:
        body = _read(cp, session, instance, {exchange}).get(exchange)
        return _as_shown(body, queue) if body is not None else None

    await _settled(session)
    return await asyncio.to_thread(read)


async def _settled(session: str) -> None:
    from .memory import persist_lane, persistence

    await persist_lane.LANE.settled(persistence.lane_key(session), 2.0)


async def for_display(cp, session: str, instance: str | None, rows: list[dict], *, queue=None) -> list[dict]:
    """*rows* with each turn's events on its reply, or on its question when no reply was kept.
    For the owner only. The rows themselves are left as they are."""
    places: dict[str, int] = {}
    for at, row in enumerate(rows):
        mark = row.get("exchange")
        if isinstance(mark, str) and not row.get("foreign_origin"):
            places[mark] = at
    if not instance or not places or getattr(cp, "_conn", None) is None:
        return rows

    def read() -> dict[str, dict]:
        # The queue is read after the checkpoint store is let go: their locks never nest.
        return {mark: _as_shown(body, queue) for mark, body in _read(cp, session, instance, set(places)).items()}

    try:
        await _settled(session)
        kept = await asyncio.to_thread(read)
    except Exception:
        logger.warning("the steps of these turns could not be read", exc_info=True)
        return rows
    if not kept:
        return rows
    shown = list(rows)
    for mark, events in kept.items():
        shown[places[mark]] = {**rows[places[mark]], **events}
    return shown


def carry(cp, source: str, rows: list[dict], target: str) -> None:
    """A copy of a conversation keeps the events of the turns it keeps. Blocking."""
    # In the order of the turns: a full record lets go of what was written first (_write).
    marks = list(dict.fromkeys(mark for row in rows if isinstance(mark := row.get("exchange"), str)))
    if source == target or not marks:
        return
    with cp._lock, cp._conn as db:
        db.executemany("""INSERT OR IGNORE INTO session_turn_events(session_id,instance,exchange,events)
            SELECT new.id,new.instance_id,e.exchange,e.events
            FROM session_turn_events e JOIN sessions old ON old.id=e.session_id AND old.instance_id=e.instance
            JOIN sessions new ON new.id=? WHERE e.session_id=? AND e.exchange=? AND new.instance_id IS NOT NULL""",
                       [(target, source, mark) for mark in marks])
