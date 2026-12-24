"""What is left of a reply that was cut off (H678). Never append a draft to model history.

Every chat turn marks its question when it is stored (:func:`turn`) and takes the mark back when
it ends, answered or refused. A Stop, a lost client, an error or the hub going down leaves the
mark, and the owner's windows read it as an incomplete reply (:func:`for_display`). A streamed
web turn also keeps the words the person could already read, unless the hub or the request says
not to (:func:`copy_mode`). Neither ever reaches the conversation, a summary, recall or a model.
"""
import asyncio
import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from .. import tool_recovery
from ..security.store_scrub import scrub_stored_text
from ..session_continuation import history_identity
from ..turn_notices import record_turn_notice
from . import persistence

_active = tool_recovery.active_capture
SETTING = "channels.keep_interrupted_replies"
_LIMIT = 64 * 1024
#: The newest cut-off replies of one conversation that keep their words, and their mark.
_KEEP_TEXT, _KEEP_MARKS = 8, 64
#: Words are written at once, then together at most this often: a write per token would slow a fast model.
_WRITE_EVERY = 0.25
#: ``(session, instance, question)`` this process is still answering.
_open: set[tuple[str, str, str]] = set()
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


def copy_mode(orch, asked, owner):
    """Whether a streamed web turn keeps its words: ``"asked"`` when the request says so
    (``X-Nerva-Save-Partial: 1``), ``"auto"`` for the owner by default or for a page that asks for the
    default, else ``"off"``. ``0`` declines for one request, the owner's setting for the whole hub."""
    try:
        if asked == "0" or orch.get_setting(SETTING, True) is False:
            return "off"
    except Exception:
        _log.debug("the setting of interrupted replies could not be read; its default applies", exc_info=True)
    return "asked" if asked == "1" else "auto" if asked == "auto" or owner else "off"


@contextmanager
def turn(orch, session, channel) -> Iterator["Capture"]:
    """Around one chat turn, whichever door it came through. The caller says :meth:`Capture.ended`
    when the turn is over; anything that raises through here leaves the question marked."""
    from ..checkpoint import CheckpointManager
    from ..session_continuation import current_instance

    cp, session, instance = getattr(orch, "checkpoints", None), str(session or ""), None
    known = isinstance(cp, CheckpointManager) and cp._conn is not None and bool(session)
    if known:
        try:
            instance = current_instance(cp, session)    # None until a new conversation's first message: writer_for
        except Exception:
            known = False
            _log.warning("Could not read the conversation of this turn; it is not marked")
    draft = _active.get()
    if known and draft is not None and draft.question is None and not draft.closed:
        # The door opened it to keep the words. A /retry goes on in another conversation.
        draft.sid, draft.instance, draft.channel = session, instance, channel
        yield draft
        return
    draft = Capture(cp, session, instance, text=False, asked=False)
    if not known:
        yield draft
        return
    draft.channel = channel
    with draft:
        yield draft


def writer_for(sid, instance, role, channel):
    draft = _active.get()
    if draft is not None and draft.instance is None and sid == draft.sid and role == "user":
        draft.instance = instance           # the message that opens a conversation gives it its record
    if draft is None or draft.closed or (sid, instance) != (draft.sid, draft.instance):
        return None
    if role == "user" and channel == draft.channel and draft.writer is None:
        draft.writer = asyncio.current_task()
        return draft
    if role == "assistant" and draft.question and draft.writer is asyncio.current_task():
        return draft
    return None


class Capture:
    """The question one turn answers, and with *text* the words shown so far. *asked* is False when
    nobody asked for it: then it says nothing about itself, and an answered question keeps only the
    tool outcomes that a task of the approval queue stands for."""

    def __init__(self, cp, sid, instance, *, tools=False, text=True, asked=True):
        self.tools, self.text, self.asked = tools, text, asked
        self.attempted = False
        self.cp, self.sid, self.instance = cp, sid, instance
        self.channel = "web"
        self.question = self.writer = None
        self.answer = ""                    # "expected" while it is being saved, then "saved" or "failed"
        self.size = 0
        self.held = ""
        self.next_write = 0.0
        self.later: asyncio.Task | None = None
        self.closed = self.failed = self.clipped = False
        self.lock = asyncio.Lock()
        self.io = threading.RLock()         # a write goes on in its thread after a Stop cancelled the turn

    def __enter__(self):
        self.token = _active.set(self)
        return self

    def __exit__(self, *_):
        if self.later is not None:
            self.later.cancel()
        with self.io:
            self._keep_rest()
            self.closed = True
        self.writer = None
        _open.discard((self.sid, self.instance, self.question))
        _active.reset(self.token)

    async def ended(self):
        """The turn is over and its reply was given. One that is kept nowhere (private notes, no
        model to ask) was still not interrupted."""
        self.closed = True
        if not self.question or self.answer in ("expected", "saved") or (self.answer == "failed" and self.size):
            return
        try:
            await asyncio.to_thread(self._forget)
        except Exception:
            _log.warning("Could not take back the mark of a finished turn")

    def _forget(self):
        with self.cp._lock, self.cp._conn as db:
            self._retire(db)

    def _retire(self, db):
        key = (self.sid, self.instance, self.question)
        db.execute("DELETE FROM session_reply_fragments WHERE session_id=? AND instance=? AND question=?", key)
        if not self.asked:
            db.execute("DELETE FROM session_tool_attempts WHERE session_id=? AND instance=? AND question=? "
                       "AND task_id IS NULL", key)

    def before_save(self, row):
        if _answered(row):
            self.answer = "expected"
            try:
                self.expect(row)
            except Exception:
                _log.warning("Could not mark the expected answer")

    def after_save(self, row):
        try:
            if row["role"] == "user":
                self.start(row)
            elif _answered(row):
                self.closed = True
                self.finish(row)
            else:
                self.answer = "failed"
                with self.io:
                    self._keep_rest()
                    self.closed = True
                    self._without(row["content"])
        except Exception:
            self.failed = True
            _log.warning("Could not update the local reply fragment")

    def _without(self, line):
        """A model server that failed streams its fixed *line* too. The conversation has that as the
        reply, so only the words before it are left of an answer."""
        key = (self.sid, self.instance, self.question)
        with self.cp._lock, self.cp._conn as db:
            kept = "".join(part[0] for part in db.execute(
                "SELECT body FROM session_reply_fragments WHERE session_id=? AND instance=? AND question=? ORDER BY part", key))
            start = next((at for at in range(len(kept)) if kept[at] == line[:1] and line.startswith(kept[at:].rstrip())), -1)
            if start < 0:
                return
            db.execute("DELETE FROM session_reply_fragments WHERE part>0 AND session_id=? AND instance=? AND question=?", key)
            db.execute("UPDATE session_reply_fragments SET body=? WHERE session_id=? AND instance=? AND question=?",
                       (kept[:start].rstrip(), *key))
        self.size = len(kept[:start].strip())

    def _durable(self, row):
        # A normal snapshot write is best effort. Verify it before binding or retiring text.
        snapshot = persistence.load_memory_snapshot(self.sid, as_written=True)
        turns = snapshot.get("turns")
        return (snapshot.get("session_id") == self.sid and snapshot.get("instance_id") == self.instance
                and turns and turns[-1] == row)

    def start(self, row):
        key = _key(row)
        with self.cp._lock, self.cp._conn as db:
            db.execute("BEGIN IMMEDIATE")
            if (self.closed or not self.instance or history_identity(db, self.sid)[0] != self.instance
                    or not self._durable(row)):
                return
            db.execute("INSERT INTO session_reply_fragments VALUES (?,?,?,0,'',0,NULL)",
                       (self.sid, self.instance, key))
            older = """session_id=? AND question NOT IN (SELECT question FROM session_reply_fragments
                WHERE session_id=? AND part=0 ORDER BY rowid DESC LIMIT ?)"""
            db.execute(f"DELETE FROM session_reply_fragments WHERE part>0 AND {older}",  # nosec B608 - fixed text
                       (self.sid, self.sid, _KEEP_TEXT))
            db.execute(f"UPDATE session_reply_fragments SET body='', clipped=0 WHERE {older}",  # nosec B608 - fixed text
                       (self.sid, self.sid, _KEEP_TEXT))
            db.execute(f"DELETE FROM session_reply_fragments WHERE {older}",  # nosec B608 - fixed text
                       (self.sid, self.sid, _KEEP_MARKS))
        with self.io:
            self.question = key
            if not self.closed:
                _open.add((self.sid, self.instance, key))

    def expect(self, row):
        # If the hub exits between snapshot publication and cleanup, only this exact answer wins.
        with self.cp._lock, self.cp._conn as db:
            db.execute("UPDATE session_reply_fragments SET answer=? "
                       "WHERE session_id=? AND instance=? AND question=? AND part=0",
                       (_key(row), self.sid, self.instance, self.question))

    def finish(self, row):
        with self.cp._lock, self.cp._conn as db:
            if self._durable(row):
                self._retire(db)
                self.answer = "saved"

    def _checked(self):
        """H495: what of the reply may be kept now, its credentials masked. The text arrives in
        pieces, so a word that may be the start of a credential waits for the rest of it: the
        fragment of a reply cut off there ends before that word."""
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

    def _append(self):
        with self.io:
            text = "" if self.closed else self._checked()
            if text:
                self._write(text)

    def _stop_here(self):
        """The words that follow may hold what is kept nowhere: the copy ends before them."""
        with self.io:
            self._keep_rest()
            self.clipped = True
            with self.cp._lock, self.cp._conn as db:
                db.execute("UPDATE session_reply_fragments SET clipped=1 "
                           "WHERE session_id=? AND instance=? AND question=? AND part=0 AND body<>''",
                           (self.sid, self.instance, self.question))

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
            if not self.text or self.closed or self.clipped:
                return
            if self.question and not self.failed:
                try:
                    if _kept_nowhere():
                        await asyncio.to_thread(self._stop_here)
                        return
                    with self.io:
                        self.held += text
                    if time.monotonic() >= self.next_write or len(self.held) >= 4096:
                        self.next_write = time.monotonic() + _WRITE_EVERY
                        await asyncio.to_thread(self._append)
                    elif self.later is None:        # also when the model says nothing more for a while
                        self.later = asyncio.create_task(self._write_later())
                except Exception:
                    self.failed = True
            if self.failed or not self.question:
                self.failed = True
                if self.asked:
                    record_turn_notice("reply_fragment_unavailable",
                                       "The local copy of this reply may be missing or incomplete.")

    async def _write_later(self):
        await asyncio.sleep(_WRITE_EVERY)
        self.later = None
        try:
            await asyncio.to_thread(self._append)
        except Exception:
            self.failed = True


def _kept_nowhere():
    """Whether this turn read what the conversation does not keep either: the owner's private
    notes, or bank figures (``Orchestrator._complete_llm_turn``)."""
    from ..llm.local_turn import held
    from .second_brain import private_context_active

    return held() or private_context_active()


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
            writing = (sid, instance, key) in _open
            if fragment and not fragment["text"].strip():
                fragment = None if writing else {"text": "", "truncated": False}
            if fragment:
                shown[i] = {**shown[i], "interrupted_reply": {**fragment, **({"live": True} if writing else {})}}
        return shown
    except Exception:
        _log.warning("Could not read local reply fragments")
        return rows


def carry(cp, source, rows, target, copies):
    """A conversation that goes on as a copy (``/undo``, ``/branch``, ``/compress``) takes along what
    is left of the cut-off replies to the questions it keeps. *copies* are the rows as the copy
    stored them: the same questions in the same order, under times of their own."""
    from ..session_continuation import current_instance

    asked, kept = ([row for row in given if row.get("role") == "user"] for given in (rows, copies))
    old, new = current_instance(cp, source), current_instance(cp, target)
    if not old or not new or source == target:
        return
    pairs = [(_key(b), _key(a)) for a, b in zip(reversed(asked), reversed(kept), strict=False)]
    answers = {_key(row) for row in rows if row.get("role") == "assistant"}
    with cp._lock, cp._conn as db:
        for ours, theirs in reversed(pairs):
            mark = db.execute("SELECT answer FROM session_reply_fragments WHERE session_id=? AND instance=? "
                              "AND question=? AND part=0", (source, old, theirs)).fetchone()
            if mark is None or mark[0] in answers:
                continue
            db.execute("""INSERT OR IGNORE INTO session_reply_fragments
                SELECT ?,?,?,part,body,clipped,NULL FROM session_reply_fragments
                WHERE session_id=? AND instance=? AND question=? ORDER BY part""",
                (target, new, ours, source, old, theirs))
            # The approval stays with the conversation it was asked in: here its outcome is unknown.
            db.execute("""INSERT INTO session_tool_attempts(attempt,session_id,instance,question,tool,read_only,task_id)
                SELECT lower(hex(randomblob(16))),?,?,?,tool,read_only,task_id FROM session_tool_attempts
                WHERE session_id=? AND instance=? AND question=? ORDER BY rowid""",
                (target, new, ours, source, old, theirs))
