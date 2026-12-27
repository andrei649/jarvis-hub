"""Owner display evidence for web turns that keep a copy (interrupted.copy_mode). Never replay a tool from this record."""
import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from weakref import WeakValueDictionary

from .persistence.shared_file import reading
from .turn_notices import record_turn_notice

active_capture = ContextVar("interrupted_reply", default=None)
_log = logging.getLogger(__name__)
# Dynamic tool names can contain private server or project labels.
_LABELS = frozenset({"file_read", "file_list", "file_search", "file_write", "file_patch",
                     "file_delete", "memory", "echo", "time", "terminal_run", "browser_run", "speak",
                     "image_generate", "video_generate", "video_analyze",
                     "vision_analyze", "vision_analyze_cloud"})
_reads = WeakValueDictionary()


def reviewed_read(handler):
    """Pin the actual built-in callable. A replacement's name or risk claim is insufficient."""
    _reads[id(handler)] = handler
    return handler


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS session_tool_attempts (
        attempt TEXT PRIMARY KEY, session_id TEXT NOT NULL, instance TEXT NOT NULL,
        question TEXT NOT NULL, tool TEXT NOT NULL, read_only INTEGER NOT NULL DEFAULT 0,
        origin TEXT, task_id INTEGER)""")
    db.execute("""CREATE INDEX IF NOT EXISTS tool_attempt_question
        ON session_tool_attempts(session_id, instance, question)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS tool_attempt_delete
        AFTER DELETE ON sessions BEGIN
        DELETE FROM session_tool_attempts WHERE session_id=OLD.id;
        END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS tool_attempt_replace
        AFTER UPDATE OF instance_id ON sessions WHEN OLD.instance_id IS NOT NEW.instance_id BEGIN
        DELETE FROM session_tool_attempts WHERE session_id=OLD.id;
        END""")


def _unavailable():
    record_turn_notice("tool_outcomes_unavailable",
                       "Some tool results may be missing. Check activity before repeating any action.")


class _Attempt:
    def __init__(self, draft, name):
        self.draft = draft
        self.id = uuid.uuid4().hex
        self.tool = name if name in _LABELS else "tool"
        self.dispatched = self.read_only = False
        self.task_id = self.origin = None

    def reserve(self):
        # Commit uncertainty before admission. A crash or cancelled waiter cannot prove no effect.
        draft = self.draft
        key = (draft.sid, draft.instance, draft.question)
        with draft.cp._lock, draft.cp._conn as db:
            db.execute("BEGIN IMMEDIATE")
            if draft.closed or not db.execute("""SELECT 1 FROM session_reply_fragments
                    WHERE session_id=? AND instance=? AND question=? AND part=0""", key).fetchone():
                return False
            count = db.execute("""SELECT count(*) FROM session_tool_attempts
                WHERE session_id=? AND instance=? AND question=?""", key).fetchone()[0]
            # One extra permanent unknown marker makes overflow visible on reopen.
            if count <= 32:
                db.execute("""INSERT INTO session_tool_attempts(attempt,session_id,instance,question,tool)
                    VALUES (?,?,?,?,?)""", (self.id, *key, self.tool if count < 32 else "tool"))
                db.execute("""DELETE FROM session_tool_attempts WHERE session_id=? AND question NOT IN
                    (SELECT question FROM session_tool_attempts WHERE session_id=?
                     GROUP BY question ORDER BY max(rowid) DESC LIMIT 8)""", (draft.sid, draft.sid))
            return count < 32

    def dispatch(self, handler=None):
        from .approval_outcomes import current_approval_turn

        self.dispatched = self.draft.attempted = True
        self.read_only = handler is not None and _reads.get(id(handler)) is handler
        context = current_approval_turn()
        if context and (context.session_id, context.session_instance) == (self.draft.sid, self.draft.instance):
            self.origin = context.turn_id

    async def save(self):
        try:
            await asyncio.to_thread(self.finish)
        except Exception:
            _unavailable()

    def finish(self):
        with self.draft.cp._lock, self.draft.cp._conn as db:
            if not self.dispatched:
                db.execute("DELETE FROM session_tool_attempts WHERE attempt=?", (self.id,))
                return
            task = self.task_id
            if type(task) is not int or not 0 < task <= 2**53 - 1:
                task = None
            db.execute("""UPDATE session_tool_attempts SET read_only=?,origin=?,task_id=?
                WHERE attempt=?""", (self.read_only, self.origin, task, self.id))


@asynccontextmanager
async def track(draft, name):
    attempt = _Attempt(draft, name)
    try:
        saved = await asyncio.to_thread(attempt.reserve)
    except Exception:
        saved = False
    if not saved and (draft.asked or (draft.question and not draft.closed)):
        _unavailable()
    try:
        yield attempt
    finally:
        if saved:
            await attempt.save()


def for_questions(cp, sid, instance, questions, queue):
    """Resolve late approvals on each read. Never nest the checkpoint and queue locks."""
    def read():
        from .session_continuation import history_identity

        with reading(cp) as conn:
            if history_identity(conn, sid)[0] != instance:
                return []
            return [tuple(row) for row in conn.execute(
                """SELECT question,tool,read_only,origin,task_id,attempt FROM session_tool_attempts
                   WHERE session_id=? AND instance=? ORDER BY rowid""", (sid, instance))
                    if row[0] in questions]

    rows = read()
    requests = {(origin, task, tool) for _, tool, _, origin, task, _ in rows if origin and task}
    outcomes = {}
    if requests and queue is not None:
        try:
            outcomes = queue.web_tool_outcomes(sid, instance, requests)
        except Exception:
            _log.warning("Tool receipts unavailable on reopen")
        # Erasure or a late update during the queue read must not revive stale evidence.
        rows = read()
    result = {}
    for question, tool, read_only, origin, task, _ in rows:
        items = result.setdefault(question, [])
        if len(items) == 32:
            items[-1] = {"tool": "tool", "outcome": "unknown"}
            continue
        outcome = outcomes.get((origin, task, tool)) if isinstance(outcomes, dict) else None
        if outcome not in ("applied", "refused", "pending", "not_run", "started"):
            outcome = "read_only" if read_only == 1 else "unknown"
        item = {"tool": tool if tool in _LABELS else "tool", "outcome": outcome}
        if type(task) is int and 0 < task <= 2**53 - 1:
            item["task_id"] = task
        items.append(item)
    return result
