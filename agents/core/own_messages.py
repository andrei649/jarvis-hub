"""H064: which stored messages of a conversation the owner sent.

``/retry`` runs a stored message again as the owner's turn. A stored row says ``user``
whoever wrote it: a guest with the user token, a group member and an import all write
``user`` rows, and the trust ledger's one reason per conversation cannot tell them apart.
So each owner turn leaves a digest of its text here when it is stored, and only a message
with one is sent again. A turn from anyone else leaves one mark for the whole conversation
(:data:`OTHERS`), so a chat does not switch to it. A turn the hub runs itself (a workflow
step, a notes rewrite the owner asked for) is neither. The rows live beside the session's other
rows in the checkpoint database and go when the session is deleted.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import time
from collections.abc import Callable
from contextvars import ContextVar

from .persistence.shared_file import reading

logger = logging.getLogger("jarvis.own_messages")

#: Per conversation: more than ``/undo`` can take back at once.
KEEP = 60
#: In place of a digest: someone other than the owner has written in this conversation.
OTHERS = "others"

#: Whether the owner sent the HTTP request being answered; None outside one. A route that
#: runs an internal turn (``/api/notes/rewrite``, ``/api/workflows/run``) binds no
#: principal, and a user token may call it: ``routers._deps.user_guard`` sets this.
request_by_owner: ContextVar[Callable[[], bool] | None] = ContextVar("h064_request_by_owner", default=None)


def requested_by_another() -> bool:
    """Whether this turn answers an HTTP request the owner did not send. Unknown is yes."""
    by_owner = request_by_owner.get()
    if by_owner is None:
        return False
    try:
        return by_owner() is not True
    except Exception:
        logger.warning("who sent a request could not be read; treated as someone else", exc_info=True)
        return True


def initialize(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS session_own_messages (session_id TEXT NOT NULL, digest TEXT NOT NULL, "
                 "sent_at REAL NOT NULL, PRIMARY KEY(session_id, digest))")
    conn.execute("CREATE TRIGGER IF NOT EXISTS session_own_messages_delete AFTER DELETE ON sessions BEGIN "
                 "DELETE FROM session_own_messages WHERE session_id=OLD.id; END")


def _digest(session_id: str, text: str) -> str:
    from .security.store_scrub import scrub_stored_text

    # H495: ``/retry`` asks about the message as the conversation kept it.
    kept = scrub_stored_text(text)
    return hashlib.sha256(f"{session_id}\0{kept}".encode("utf-8", "surrogatepass")).hexdigest()


def _on_the_way(checkpoints) -> list[tuple[str, frozenset]]:
    return checkpoints.__dict__.setdefault("_own_on_the_way", [])


def _later(checkpoints, session_id: str, digests, write) -> None:
    """H426: *write* behind the message it is about, on the thread that saves it, so the turn does
    not wait for the disk. Until it has run, :func:`holds` and :func:`others` answer from here."""
    from .memory.persist_lane import LANE
    from .memory.persistence import lane_key

    waiting, entry = _on_the_way(checkpoints), (session_id, frozenset(digests))
    waiting.append(entry)
    save = LANE.submit(lane_key(session_id), lambda _newest: write(), message=False)
    save.future.add_done_callback(lambda _done: waiting.remove(entry))


def _awaited(checkpoints, session_id: str, digest: str) -> bool:
    return any(sid == session_id and digest in digests for sid, digests in tuple(_on_the_way(checkpoints)))


def note_later(checkpoints, session_id: str, *texts: str) -> None:
    """:func:`note` for the message of a turn in flight."""
    if getattr(checkpoints, "_conn", None) is not None and texts:
        _later(checkpoints, session_id, [_digest(session_id, text) for text in texts],
               lambda: note(checkpoints, session_id, *texts))


def note_others_later(checkpoints, session_id: str) -> None:
    """:func:`note_others` for the message of a turn in flight."""
    if getattr(checkpoints, "_conn", None) is not None:
        _later(checkpoints, session_id, [OTHERS], lambda: note_others(checkpoints, session_id))


def note(checkpoints, session_id: str, *texts: str) -> None:
    """Record *texts* as the owner's. Best effort: one that is not recorded is not retried."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None or not texts:
        return
    try:
        with checkpoints._lock, conn:
            conn.executemany("INSERT INTO session_own_messages VALUES(?,?,?) ON CONFLICT(session_id,digest) "
                             "DO UPDATE SET sent_at=excluded.sent_at",
                             [(session_id, _digest(session_id, text), time.time()) for text in texts])
            conn.execute("DELETE FROM session_own_messages WHERE session_id=? AND digest<>? AND rowid NOT IN "
                         "(SELECT rowid FROM session_own_messages WHERE session_id=? AND digest<>? "
                         "ORDER BY sent_at DESC, rowid DESC LIMIT ?)", (session_id, OTHERS, session_id, OTHERS, KEEP))
    except Exception:
        logger.warning("an owner message was not recorded", exc_info=True)


def holds(checkpoints, session_id: str, text: str) -> bool:
    """Whether the owner sent exactly *text* in this conversation. Unknown is no."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        return False
    try:
        digest = _digest(session_id, text)
        if _awaited(checkpoints, session_id, digest):
            return True
        with reading(checkpoints) as conn:
            return conn.execute("SELECT 1 FROM session_own_messages WHERE session_id=? AND digest=?",
                                (session_id, digest)).fetchone() is not None
    except Exception:
        logger.warning("the owner's messages could not be read", exc_info=True)
        return False


def carry(checkpoints, source: str, target: str, texts: list[str]) -> None:
    """Record in *target* those of *texts* that were the owner's in *source*."""
    note(checkpoints, target, *[text for text in texts if holds(checkpoints, source, text)])


def note_others(checkpoints, session_id: str) -> None:
    """Record that someone other than the owner has written in this conversation."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        return
    try:
        with checkpoints._lock, conn:
            conn.execute("INSERT INTO session_own_messages VALUES(?,?,?) ON CONFLICT(session_id,digest) DO NOTHING",
                         (session_id, OTHERS, time.time()))
    except Exception:
        logger.warning("another person's message was not recorded", exc_info=True)


def others(checkpoints, session_id: str) -> bool:
    """Whether someone other than the owner has written here. Unknown is yes."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        return True
    try:
        if _awaited(checkpoints, session_id, OTHERS):
            return True
        with reading(checkpoints) as conn:
            return conn.execute("SELECT 1 FROM session_own_messages WHERE session_id=? AND digest=?",
                                (session_id, OTHERS)).fetchone() is not None
    except Exception:
        logger.warning("who wrote in a conversation could not be read", exc_info=True)
        return True


def carry_others(checkpoints, source: str, target: str) -> None:
    """A copy of a conversation others wrote in is one too."""
    if others(checkpoints, source):
        note_others(checkpoints, target)
