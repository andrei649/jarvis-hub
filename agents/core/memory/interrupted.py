"""Opt-in desktop display fragments. Never append a draft to model history."""
import asyncio
import hashlib
import json
import logging
import re

from .. import tool_recovery
from ..security.store_scrub import scrub_stored_text
from ..session_continuation import history_identity
from ..turn_notices import record_turn_notice
from . import persistence

_active = tool_recovery.active_capture
_LIMIT = 64 * 1024
_log = logging.getLogger(__name__)
_LONGEST = 16 * 1024
#: A word that names a credential: the next ones may be the value.
_NAMES_IT = re.compile(r"(?:key|token|secret|pass(?:word|wd|phrase)?|pwd|parola|credentials?|authorization|cookie|bearer)\b"
                       r"|[a-z]+://", re.I)
#: A last word that does not read as an ordinary one: a credential may be arriving.
_HALF_WORD = re.compile(r"(?:(?<=\s)|^)(?:(?=\S*[\d_@:=/+-])\S+|\S{25,}|\W*(?:sk|gh|xox|pk|rk|hf|AI|ey|AK)[A-Za-z]{0,3})$")


def initialize(conn):
    tool_recovery.initialize(conn)
    conn.execute("""CREATE TABLE IF NOT EXISTS session_reply_fragments (
        session_id TEXT NOT NULL, instance TEXT NOT NULL, question TEXT NOT NULL,
        part INTEGER NOT NULL, body TEXT NOT NULL, clipped INTEGER NOT NULL, answer TEXT,
        PRIMARY KEY(session_id, instance, question, part))""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS reply_fragment_delete
        AFTER DELETE ON sessions BEGIN
        DELETE FROM session_reply_fragments WHERE session_id=OLD.id;
        END""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS reply_fragment_replace
        AFTER UPDATE OF instance_id ON sessions WHEN OLD.instance_id IS NOT NEW.instance_id BEGIN
        DELETE FROM session_reply_fragments WHERE session_id=OLD.id;
        END""")


def clear(cp, sid):
    with cp._lock, cp._conn as db:
        db.execute("DELETE FROM session_reply_fragments WHERE ? IS NULL OR session_id=?", (sid, sid))
        db.execute("DELETE FROM session_tool_attempts WHERE ? IS NULL OR session_id=?", (sid, sid))


def _key(row):
    # A repeated prompt in the same conversation is still a different question.
    value = json.dumps([row.get("timestamp"), row.get("content")]).encode()
    return hashlib.sha256(value).hexdigest()


def _answered(row):
    from ..llm.base import is_backend_failure_reply

    text = row.get("content")
    return (row.get("role") == "assistant" and isinstance(text, str) and bool(text.strip())
            and not is_backend_failure_reply(text))


def writer_for(sid, instance, role, channel):
    draft = _active.get()
    if draft is None or draft.closed or (sid, instance) != (draft.sid, draft.instance):
        return None
    if role == "user" and channel == "web" and draft.writer is None:
        draft.writer = asyncio.current_task()
        return draft
    if role == "assistant" and draft.question and draft.writer is asyncio.current_task():
        return draft
    return None


class Capture:
    def __init__(self, cp, sid, instance, *, tools=False):
        self.tools = tools
        self.attempted = False
        self.cp, self.sid, self.instance = cp, sid, instance
        self.question = self.writer = None
        self.size = 0
        self.held = ""
        self.closed = self.failed = self.clipped = False
        self.lock = asyncio.Lock()

    def __enter__(self):
        self.token = _active.set(self)
        return self

    def __exit__(self, *_):
        self._keep_rest()
        self.closed = True
        self.writer = None
        _active.reset(self.token)

    def before_save(self, row):
        if _answered(row):
            try:
                self.expect(row)
            except Exception:
                _log.warning("Could not mark the expected answer")

    def after_save(self, row):
        try:
            if row["role"] == "user":
                self.start(row)
            else:
                self.closed = True
                if _answered(row):
                    self.finish(row)
        except Exception:
            self.failed = True
            _log.warning("Could not update the local reply fragment")

    def _durable(self, row):
        # A normal snapshot write is best effort. Verify it before binding or retiring text.
        snapshot = persistence.load_memory_snapshot(self.sid, as_written=True)
        turns = snapshot.get("turns")
        return (snapshot.get("session_id") == self.sid and snapshot.get("instance_id") == self.instance
                and not snapshot.get("foreign_history") and turns and turns[-1] == row)

    def start(self, row):
        key = _key(row)
        with self.cp._lock, self.cp._conn as db:
            db.execute("BEGIN IMMEDIATE")
            if (self.closed or not self.instance or history_identity(db, self.sid)[0] != self.instance
                    or not self._durable(row)):
                return
            db.execute("INSERT INTO session_reply_fragments VALUES (?,?,?,0,'',0,NULL)",
                       (self.sid, self.instance, key))
            db.execute("""DELETE FROM session_reply_fragments WHERE session_id=? AND question NOT IN
                (SELECT question FROM session_reply_fragments WHERE session_id=? AND part=0
                 ORDER BY rowid DESC LIMIT 8)""", (self.sid, self.sid))
        self.question = key

    def expect(self, row):
        # If the hub exits between snapshot publication and cleanup, only this exact answer wins.
        with self.cp._lock, self.cp._conn as db:
            db.execute("UPDATE session_reply_fragments SET answer=? "
                       "WHERE session_id=? AND instance=? AND question=? AND part=0",
                       (_key(row), self.sid, self.instance, self.question))

    def finish(self, row):
        with self.cp._lock, self.cp._conn as db:
            if self._durable(row):
                db.execute("DELETE FROM session_reply_fragments WHERE session_id=? AND instance=? AND question=?",
                           (self.sid, self.instance, self.question))

    def _checked(self, text):
        """H495: what of the reply may be kept now, its credentials masked. The text arrives in
        pieces, so a word that may be the start of a credential waits for the rest of it: the
        fragment of a reply cut off there ends before that word."""
        self.held += text
        cut = len(self.held)
        word = _HALF_WORD.search(self.held)
        if word:
            cut = word.start()
        for name in _NAMES_IT.finditer(self.held):
            rest = self.held[name.start():]
            if len(rest.split()) <= 4 or rest.count('"') % 2:
                cut = min(cut, name.start())
                break
        block = self.held.rfind("-----BEGIN ")
        if block >= 0 and "-----END " not in self.held[block:]:
            cut = min(cut, block)
        if len(self.held) > _LONGEST:           # nothing this long is still about to become one
            cut = len(self.held)
        ready, self.held = self.held[:cut], self.held[cut:]
        return scrub_stored_text(ready)

    def _keep_rest(self):
        """The reply stopped here: what was waiting is kept too, but for a last word that may be
        the first half of a credential."""
        if not self.held or not self.question or self.closed or self.failed or self.clipped:
            return
        rest, self.held = self.held, ""
        word = _HALF_WORD.search(rest)
        try:
            self._write(scrub_stored_text(rest[:word.start()] if word and len(word.group()) >= 8 else rest))
        except Exception:
            _log.warning("Could not keep the end of an interrupted reply")

    def _append(self, text):
        text = self._checked(text)
        if text:
            self._write(text)

    def _write(self, text):
        raw = text.encode("utf-8")
        remaining = _LIMIT - self.size
        clipped = len(raw) > remaining
        piece = raw[:remaining].decode("utf-8", errors="ignore")
        # Grow small pieces instead of rewriting a long answer on every token.
        # Removing the first piece revokes even a writer already waiting for SQLite.
        key = (self.sid, self.instance, self.question)
        with self.cp._lock, self.cp._conn as db:
            changed = db.execute("""INSERT INTO session_reply_fragments
                SELECT session_id,instance,question,?,?,?,NULL FROM session_reply_fragments
                WHERE session_id=? AND instance=? AND question=? AND part=0
                AND EXISTS (SELECT 1 FROM sessions WHERE id=session_id AND instance_id=instance)
                ON CONFLICT(session_id,instance,question,part) DO UPDATE SET
                    body=body || excluded.body, clipped=excluded.clipped""",
                (self.size // 2048, piece, int(clipped), *key))
            if not changed.rowcount:
                self.failed = True
        self.size += len(raw)
        self.clipped = clipped

    async def push(self, text):
        async with self.lock:
            if self.closed or self.clipped:
                return
            if self.question and not self.failed:
                try:
                    await asyncio.to_thread(self._append, text)
                except Exception:
                    self.failed = True
            if self.failed or not self.question:
                self.failed = True
                record_turn_notice("reply_fragment_unavailable",
                                   "The local copy of this reply may be missing or incomplete.")


def not_an_answer():
    """What this turn says next is the hub's own finished reply: there is no answer to keep a
    copy of, and none to call interrupted when the conversation is opened again."""
    capture = _active.get()
    if capture is not None:
        capture.closed = True


async def for_display(cp, sid, instance, rows, *, queue=None):
    """Owner HTTP projection only. Leave the original rows intact for recap and recall."""
    if not instance or not rows:
        return rows

    def read():
        questions = {_key(row) for row in rows if row.get("role") == "user" and not row.get("foreign_origin")}
        try:
            outcomes = tool_recovery.for_questions(cp, sid, instance, questions, queue)
        except Exception:
            _log.warning("Could not read local tool outcomes")
            outcomes = {}
        # Read fragments after any wait on the approval queue. The owner can erase either copy.
        with cp._lock:
            if history_identity(cp._conn, sid)[0] != instance:
                return [], {}
            saved = cp._conn.execute(
                "SELECT question,body,clipped,answer FROM session_reply_fragments "
                "WHERE session_id=? AND instance=? ORDER BY part", (sid, instance)).fetchall()
            return saved, outcomes

    try:
        saved_rows, outcomes = await asyncio.to_thread(read)
        if not saved_rows and not outcomes:
            return rows
        fragments = {}
        answered = {_key(row) for row in rows if row.get("role") == "assistant"}
        completed = set()
        for key, text, clipped, answer in saved_rows:
            if answer in answered:
                completed.add(key)
            item = fragments.setdefault(key, {"text": "", "truncated": False})
            item["text"] += text
            item["truncated"] |= bool(clipped)
        shown = list(rows)
        for i, row in enumerate(rows):
            if row.get("role") != "user" or row.get("foreign_origin"):
                continue
            key = _key(row)
            if key in outcomes:
                shown[i] = {**row, "tool_outcomes": outcomes[key]}
            fragment = None if key in completed else fragments.get(key)
            if fragment and fragment["text"].strip():
                shown[i] = {**shown[i], "interrupted_reply": fragment}
        return shown
    except Exception:
        _log.warning("Could not read local reply fragments")
        return rows
