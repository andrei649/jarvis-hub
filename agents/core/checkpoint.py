"""
checkpoint.py — Agent execution checkpointing with SQLite.
Saves agent execution state for crash recovery and resume.
Also tracks agent stats for promotion/demotion and structured sessions.
"""

import contextlib
import json
import logging
import re
import sqlite3
import threading
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Optional

from agents.core.paths import data_path
from agents.core.persistence.shared_file import one_writer, reading, use_wal
from agents.core.security.store_seal import SealedConnection, seal_earlier
from agents.core.session_access import PUBLIC_ROWS_SQL, unplaced

logger = logging.getLogger("jarvis.checkpoint")

CHECKPOINT_DIR = data_path("checkpoints")


class CheckpointManager:
    #: H218 — a session's archived stamp, read from its metadata only when the JSON is valid.
    _ARCHIVED_SQL = "(CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.archived_at') END)"
    #: H262 — its pin, the same way.
    _PINNED_SQL = "(CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.pinned_at') END)"
    #: H262 review — when an owner last kept it (an unarchive, a resume), the same way.
    _KEPT_SQL = "(CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.kept_at') END)"
    #: H262 review — a session's last activity: its last turn (``ended_at``, else
    #: ``started_at``), or the owner's later keep. The archiver and retention measure idle
    #: time from it, so an unarchived or resumed chat is idle again only from then.
    _ACTIVITY_SQL = ("MAX(COALESCE(ended_at, started_at), "
                     f"COALESCE({_KEPT_SQL}, COALESCE(ended_at, started_at)))")
    #: H440 review — a continued chat is one conversation, so the lifecycle statements
    #: test the row's whole lineage (its root, found through ``session_continuations``, and
    #: every session continued from that root — branches included):
    #: - stale (the archiver): no member is pinned or was active at or after the cutoff, so
    #:   an idle root whose continuation is in use stays, and a pin on any member protects all;
    #: - expired (retention): also no member that is back in the list (unarchived). Children
    #:   come before the sessions they continue, whatever their activity or the clock said
    #:   when they were made, so a batch always makes progress (a parent's delete is refused
    #:   while a child exists).
    #: Third review: each list is two passes over ``sessions`` — the rows that qualify on
    #: their own, each with its conversation's root, and the roots a member rules out
    #: (``_STALE_BLOCKED_SQL``, ``_EXPIRED_BLOCKED_SQL``) — joined in Python, so the cost is
    #: per row however large one conversation is (it was per row times its conversation's
    #: size). The single-row checks a delete repeats (``_IS_EXPIRED_SQL``,
    #: ``_DELETE_EXPIRED_SQL``) still probe the row's own lineage through the indexes.
    #: Every statement is fixed text built from the stamp expressions above; nothing a
    #: caller passes is interpolated.
    _ROOT_SQL = "COALESCE(c.root_id, sessions.id)"
    _MEMBERS_FROM_SQL = "FROM sessions LEFT JOIN session_continuations AS c ON c.session_id = sessions.id"
    _STALE_SQL = (
        f"SELECT sessions.id, {_ROOT_SQL} {_MEMBERS_FROM_SQL} WHERE {_ARCHIVED_SQL} IS NULL"
        f" AND {_PINNED_SQL} IS NULL AND {_ACTIVITY_SQL} IS NOT NULL AND {_ACTIVITY_SQL} < ?"
        f" ORDER BY {_ACTIVITY_SQL}"
    )
    _STALE_BLOCKED_SQL = (
        f"SELECT DISTINCT {_ROOT_SQL} {_MEMBERS_FROM_SQL} WHERE {_PINNED_SQL} IS NOT NULL"
        f" OR {_ACTIVITY_SQL} >= ?"
    )
    _EXPIRED_SQL = (
        f"SELECT sessions.id, {_ROOT_SQL}, COALESCE(c.created_at, ''), {_ACTIVITY_SQL} {_MEMBERS_FROM_SQL}"
        f" WHERE {_ARCHIVED_SQL} IS NOT NULL AND {_PINNED_SQL} IS NULL AND {_ARCHIVED_SQL} <= ?"
        f" AND {_ACTIVITY_SQL} IS NOT NULL AND {_ACTIVITY_SQL} < ?"
    )
    _EXPIRED_BLOCKED_SQL = (
        f"SELECT DISTINCT {_ROOT_SQL} {_MEMBERS_FROM_SQL} WHERE {_PINNED_SQL} IS NOT NULL"
        f" OR {_ARCHIVED_SQL} IS NULL OR {_ACTIVITY_SQL} >= ?"
    )
    #: H440 third review — what the pickers list: a session nobody continued, or one that
    #: was continued and then used again (a turn after its newest continuation was made).
    #: ``/sessions/continue`` does not move the chat that is open, so the session it was
    #: asked to continue can go on receiving turns; hiding it would leave them unreachable.
    _LISTED_SQL = (
        "(NOT EXISTS (SELECT 1 FROM session_continuations AS c WHERE c.parent_id = sessions.id)"
        " OR COALESCE(ended_at, started_at) > (SELECT MAX(c.created_at) FROM session_continuations"
        " AS c WHERE c.parent_id = sessions.id))"
    )
    _HISTORY_SQL = (
        "(COALESCE(turn_count, 0) > 0 OR "
        "COALESCE(CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.startup_placeholder') END, 0) != 1 OR "
        "COALESCE(CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.title') END, '') != '')"
    )
    #: D45 — a chat known to hold a person's Telegram message: one was recorded in it
    #: (``note_telegram``), or its id is one ``channels.session.build_session_key`` makes for a
    #: Telegram chat, which also covers chats from before that was recorded. Everything else
    #: is unknown, not "never on Telegram": an older shared or continued chat says nothing of
    #: it. Where a chat was imported from is a separate fact (``session_imports``).
    TELEGRAM_SQL = (
        "(COALESCE(CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.delivery_channel') END, '')"
        " = 'telegram' OR " + " OR ".join(
            f"id GLOB 'ch_telegram_{kind}_{'[0-9a-f]' * 20}*'" for kind in ("thread", "sender", "client")) + ")"
    )
    _IS_EXPIRED_SQL = (
        "SELECT 1 FROM sessions WHERE id = ? AND (CASE WHEN json_valid(metadata) THEN "
        "json_extract(metadata, '$.archived_at') END) IS NOT NULL AND (CASE WHEN json_valid(metadata) "
        "THEN json_extract(metadata, '$.pinned_at') END) IS NULL AND (CASE WHEN json_valid(metadata) THEN "
        "json_extract(metadata, '$.archived_at') END) <= ? AND MAX(COALESCE(ended_at, started_at), "
        "COALESCE((CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.kept_at') END), "
        "COALESCE(ended_at, started_at))) IS NOT NULL AND MAX(COALESCE(ended_at, started_at), "
        "COALESCE((CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.kept_at') END), "
        "COALESCE(ended_at, started_at))) < ? AND NOT EXISTS (SELECT 1 FROM sessions AS m WHERE m.id = "
        "COALESCE((SELECT c.root_id FROM session_continuations AS c WHERE c.session_id = sessions.id), "
        "sessions.id) AND ((CASE WHEN json_valid(m.metadata) THEN json_extract(m.metadata, '$.pinned_at') "
        "END) IS NOT NULL OR (CASE WHEN json_valid(m.metadata) THEN json_extract(m.metadata, "
        "'$.archived_at') END) IS NULL OR MAX(COALESCE(m.ended_at, m.started_at), COALESCE((CASE WHEN "
        "json_valid(m.metadata) THEN json_extract(m.metadata, '$.kept_at') END), COALESCE(m.ended_at, "
        "m.started_at))) >= ?)) AND NOT EXISTS (SELECT 1 FROM session_continuations AS c2 JOIN sessions "
        "AS m ON m.id = c2.session_id WHERE c2.root_id = COALESCE((SELECT c.root_id FROM "
        "session_continuations AS c WHERE c.session_id = sessions.id), sessions.id) AND ((CASE WHEN "
        "json_valid(m.metadata) THEN json_extract(m.metadata, '$.pinned_at') END) IS NOT NULL OR (CASE "
        "WHEN json_valid(m.metadata) THEN json_extract(m.metadata, '$.archived_at') END) IS NULL OR "
        "MAX(COALESCE(m.ended_at, m.started_at), COALESCE((CASE WHEN json_valid(m.metadata) THEN "
        "json_extract(m.metadata, '$.kept_at') END), COALESCE(m.ended_at, m.started_at))) >= ?))"
    )
    _DELETE_EXPIRED_SQL = (
        "DELETE FROM sessions WHERE id = ? AND (CASE WHEN json_valid(metadata) THEN "
        "json_extract(metadata, '$.archived_at') END) IS NOT NULL AND (CASE WHEN json_valid(metadata) "
        "THEN json_extract(metadata, '$.pinned_at') END) IS NULL AND (CASE WHEN json_valid(metadata) THEN "
        "json_extract(metadata, '$.archived_at') END) <= ? AND MAX(COALESCE(ended_at, started_at), "
        "COALESCE((CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.kept_at') END), "
        "COALESCE(ended_at, started_at))) IS NOT NULL AND MAX(COALESCE(ended_at, started_at), "
        "COALESCE((CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.kept_at') END), "
        "COALESCE(ended_at, started_at))) < ? AND NOT EXISTS (SELECT 1 FROM sessions AS m WHERE m.id = "
        "COALESCE((SELECT c.root_id FROM session_continuations AS c WHERE c.session_id = sessions.id), "
        "sessions.id) AND ((CASE WHEN json_valid(m.metadata) THEN json_extract(m.metadata, '$.pinned_at') "
        "END) IS NOT NULL OR (CASE WHEN json_valid(m.metadata) THEN json_extract(m.metadata, "
        "'$.archived_at') END) IS NULL OR MAX(COALESCE(m.ended_at, m.started_at), COALESCE((CASE WHEN "
        "json_valid(m.metadata) THEN json_extract(m.metadata, '$.kept_at') END), COALESCE(m.ended_at, "
        "m.started_at))) >= ?)) AND NOT EXISTS (SELECT 1 FROM session_continuations AS c2 JOIN sessions "
        "AS m ON m.id = c2.session_id WHERE c2.root_id = COALESCE((SELECT c.root_id FROM "
        "session_continuations AS c WHERE c.session_id = sessions.id), sessions.id) AND ((CASE WHEN "
        "json_valid(m.metadata) THEN json_extract(m.metadata, '$.pinned_at') END) IS NOT NULL OR (CASE "
        "WHEN json_valid(m.metadata) THEN json_extract(m.metadata, '$.archived_at') END) IS NULL OR "
        "MAX(COALESCE(m.ended_at, m.started_at), COALESCE((CASE WHEN json_valid(m.metadata) THEN "
        "json_extract(m.metadata, '$.kept_at') END), COALESCE(m.ended_at, m.started_at))) >= ?))"
    )
    #: H262 review — how long another process waits for the database's write lock (a
    #: VACUUM holds it for its whole run) before a write fails.
    BUSY_TIMEOUT_S = 30
    CLOSE_WAIT_S = 5

    def __init__(self, db_path: str = None):
        if db_path is None:
            CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
            db_path = str(CHECKPOINT_DIR / "checkpoints.db")
        self.db_path = db_path
        self._conn: Optional[sqlite3.Connection] = None
        # Guard concurrent access when called via asyncio.to_thread (H7.2)
        self._lock = threading.Lock()
        #: H426 — a second connection that only reads (``reading``), and the one it belongs to.
        self._read_lock = threading.Lock()
        self._reader: tuple[sqlite3.Connection, sqlite3.Connection | None] | None = None

    def initialize(self):
        # check_same_thread=False: save/load run via asyncio.to_thread (H7.2),
        # so the connection is touched from pool worker threads; a threading.Lock
        # serializes access. WAL + synchronous=NORMAL keeps the per-turn commit
        # cheap (~36x faster in-bench) without losing durability.
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=self.BUSY_TIMEOUT_S,
                                     factory=SealedConnection)
        # H262 review: the hub and the coordinator share this file; a write from the one
        # that is not vacuuming waits for the VACUUM instead of being dropped after 5 s.
        self._conn.execute(f"PRAGMA busy_timeout={int(self.BUSY_TIMEOUT_S * 1000)}")
        try:
            use_wal(self._conn, self.BUSY_TIMEOUT_S)
            self._conn.execute("PRAGMA synchronous=NORMAL")
            with one_writer(self._conn):
                self._create_tables()
        except BaseException:
            self._conn.close()
            self._conn = None
            raise
        seal_earlier(self._conn, "checkpoints.db")
        logger.info(f"Checkpoint DB initialized: {self.db_path}")

    def _create_tables(self):
        """Create or upgrade every table; ``initialize`` holds the write lock."""
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS checkpoints (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                state TEXT NOT NULL,
                data TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(agent_id, session_id)
            )
        """)
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS agent_stats (
                agent_id TEXT PRIMARY KEY,
                total_calls INTEGER DEFAULT 0,
                success_calls INTEGER DEFAULT 0,
                failure_calls INTEGER DEFAULT 0,
                avg_latency REAL DEFAULT 0.0,
                last_status TEXT DEFAULT 'unknown',
                last_error TEXT,
                demoted INTEGER DEFAULT 0,
                promoted_from TEXT,
                created_at TEXT,
                updated_at TEXT
            )
        """)
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                agent_id TEXT,
                started_at TEXT,
                ended_at TEXT,
                turn_count INTEGER DEFAULT 0,
                summary TEXT,
                metadata TEXT DEFAULT '{}'
            )
        """)
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS session_clock (
                session_id TEXT PRIMARY KEY,
                birth_at TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 0,
                rebuilt_at TEXT NOT NULL,
                compaction_sha256 TEXT NOT NULL DEFAULT ''
            )
        """)
        self._conn.execute("""CREATE TABLE IF NOT EXISTS session_heartbeats (
            session_id TEXT PRIMARY KEY, instance_id TEXT NOT NULL, state TEXT NOT NULL
        )""")
        self._conn.execute("""CREATE TABLE IF NOT EXISTS session_micro_views (
            session_id TEXT PRIMARY KEY,
            instance_id TEXT NOT NULL,
            clock_revision INTEGER NOT NULL,
            view_sha256 TEXT NOT NULL,
            payload TEXT NOT NULL
        )""")
        self._conn.execute("""CREATE TRIGGER IF NOT EXISTS session_micro_view_on_delete
            AFTER DELETE ON sessions BEGIN
            DELETE FROM session_micro_views WHERE session_id=OLD.id;
        END""")
        # H262 — one row per maintenance job: when it last claimed a run (a compare-and-set
        # both processes on this data root share) and what it keeps between runs.
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS maintenance_state (
                name TEXT PRIMARY KEY,
                last_run_at REAL,
                value TEXT DEFAULT '{}'
            )
        """)
        from .foreign_history import initialize as initialize_foreign_history
        initialize_foreign_history(self._conn)
        from .session_continuation import initialize
        initialize(self._conn)
        from .memory.interrupted import initialize as initialize_fragments
        initialize_fragments(self._conn)
        from .turn_events import initialize as initialize_turn_events
        initialize_turn_events(self._conn)
        from .held_input import initialize as initialize_held_input
        initialize_held_input(self._conn)
        from .http_runs import initialize as initialize_http_runs
        initialize_http_runs(self._conn)
        from .own_messages import initialize as initialize_own_messages
        initialize_own_messages(self._conn)
        from .session_checkouts import initialize as initialize_checkouts
        initialize_checkouts(self._conn)
        from .session_access import initialize as initialize_access
        initialize_access(self._conn)
        from .session_titles import initialize_title_index
        initialize_title_index(self._conn)
        from .owner_events import initialize_conversations
        initialize_conversations(self._conn)
        # list_sessions() orders by started_at and the table grows one row per
        # session; index started_at so the ordered scan stays cheap as history
        # accumulates.
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at)"
        )

    def save(self, orchestrator, session_id: str | None = None) -> bool:
        """*session_id*: the conversation that ends, when the hub may be on the next one already."""
        if not self._conn:
            return False
        try:
            # H435: the conversation the hub is on, never the one of the turn that happened to
            # trigger the save: a restart would put the owner's HUD on a visitor's.
            sid = session_id or getattr(orchestrator, "_session_id_default", None)
            sid = sid if isinstance(sid, str) and sid else orchestrator.session_id
            state = {
                "session_id": sid,
                "agent_ids": list(orchestrator.agents.keys()),
                "channel_ids": list(orchestrator.channels.keys()),
                "llm_backend": orchestrator.llm_router.name,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            with self._lock:
                self._conn.execute(
                    "INSERT OR REPLACE INTO checkpoints (agent_id, session_id, state, data, created_at) VALUES (?, ?, ?, ?, ?)",
                    ("orchestrator", sid, "running",
                     json.dumps(state, ensure_ascii=False), state["timestamp"]),
                )
                self._conn.commit()
            return True
        except Exception as e:
            logger.warning(f"Checkpoint save failed: {e}")
            return False

    def load(self, agent_id: str, session_id: str) -> Optional[dict]:
        if not self._conn:
            return None
        try:
            with reading(self) as conn:
                cursor = conn.execute(
                    "SELECT state, data FROM checkpoints WHERE agent_id=? AND session_id=?",
                    (agent_id, session_id),
                )
                row = cursor.fetchone()
            if row:
                return {"state": row[0], **json.loads(row[1])}
        except Exception as e:
            logger.warning(f"Checkpoint load failed: {e}")
        return None

    def restore(self, orchestrator) -> bool:
        if not self._conn:
            return False
        try:
            with reading(self) as conn:
                cursor = conn.execute(
                    "SELECT data FROM checkpoints WHERE agent_id='orchestrator' ORDER BY rowid DESC LIMIT 1"
                )
                row = cursor.fetchone()
            if row:
                state = json.loads(row[0])
                orchestrator.session_id = state.get("session_id", orchestrator.session_id)
                logger.info(f"Restored from checkpoint: session={orchestrator.session_id}")
                return True
        except Exception as e:
            logger.warning(f"Checkpoint restore failed: {e}")
        return False

    def save_agent_execution(self, agent_id: str, session_id: str, prompt: str):
        if not self._conn:
            return
        try:
            data = json.dumps({"prompt": prompt, "timestamp": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False)
            with self._lock:
                self._conn.execute(
                    "INSERT OR REPLACE INTO checkpoints (agent_id, session_id, state, data, created_at) VALUES (?, ?, ?, ?, ?)",
                    (agent_id, session_id, "executing", data, datetime.now(timezone.utc).isoformat()),
                )
                self._conn.commit()
        except Exception as e:
            logger.warning(f"Agent checkpoint save failed: {e}")

    def clear_agent_checkpoint(self, agent_id: str, session_id: str):
        if not self._conn:
            return
        try:
            with self._lock:
                self._conn.execute(
                    "DELETE FROM checkpoints WHERE agent_id=? AND session_id=?",
                    (agent_id, session_id),
                )
                self._conn.commit()
        except Exception as e:
            logger.warning(f"Checkpoint clear failed: {e}")

    def record_call(self, agent_id: str, success: bool, latency: float = 0.0, error: str = None):
        if not self._conn:
            return
        try:
            now = datetime.now(timezone.utc).isoformat()
            succ = 1 if success else 0
            fail = 0 if success else 1
            status = "success" if success else "failure"
            with self._lock:
                self._conn.execute("""
                    INSERT INTO agent_stats (agent_id, total_calls, success_calls, failure_calls,
                        avg_latency, last_status, last_error, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(agent_id) DO UPDATE SET
                        total_calls = total_calls + 1,
                        success_calls = success_calls + ?,
                        failure_calls = failure_calls + ?,
                        avg_latency = (avg_latency * total_calls + ?) / (total_calls + 1),
                        last_status = ?,
                        last_error = ?,
                        updated_at = ?
                """, (agent_id, 1, succ, fail, latency, status, error, now, now,
                      succ, fail, latency, status, error, now))
                self._conn.commit()
        except Exception as e:
            logger.warning(f"Failed to record call for {agent_id}: {e}")

    def get_agent_stats(self, agent_id: str) -> dict:
        if not self._conn:
            return {}
        try:
            with reading(self) as conn:
                cursor = conn.execute(
                    "SELECT * FROM agent_stats WHERE agent_id=?", (agent_id,)
                )
                columns = [d[0] for d in cursor.description]
                row = cursor.fetchone()
            if row:
                return dict(zip(columns, row))
        except Exception as e:
            logger.warning(f"Failed to get stats for {agent_id}: {e}")
        return {}

    def get_all_agent_stats(self) -> dict[str, dict]:
        if not self._conn:
            return {}
        try:
            with reading(self) as conn:
                cursor = conn.execute("SELECT * FROM agent_stats")
                columns = [d[0] for d in cursor.description]
                rows = cursor.fetchall()
            return {row[0]: dict(zip(columns, row)) for row in rows}
        except Exception as e:
            logger.warning(f"Failed to get all agent stats: {e}")
        return {}

    def create_session_record(self, session_id: str, agent_id: str = None, metadata: dict = None):
        if not self._conn:
            return
        try:
            with reading(self) as conn:         # asked for on every turn, needed on the first
                if conn.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone():
                    return
            with self._lock:
                self._conn.execute("""
                    INSERT OR IGNORE INTO sessions (id, agent_id, started_at, turn_count, metadata)
                    VALUES (?, ?, ?, 0, ?)
                """, (session_id, agent_id, datetime.now(timezone.utc).isoformat(),
                      json.dumps(metadata or {}, ensure_ascii=False)))
                self._seed_clock_locked(session_id)
                self._conn.commit()
        except Exception as e:
            logger.warning(f"Failed to create session record: {e}")

    def session_title(self, session_id: str) -> dict:
        """H413 — ``{"title", "source"}`` from the session row's metadata (empty strings
        when there is none, the row is missing or its metadata is unreadable)."""
        empty = {"title": "", "source": ""}
        if not self._conn:
            return empty
        try:
            with reading(self) as conn:
                row = conn.execute("SELECT metadata FROM sessions WHERE id=?", (session_id,)).fetchone()
            meta = json.loads(row[0] or "{}") if row else {}
        except Exception:
            return empty
        if not isinstance(meta, dict) or not isinstance(meta.get("title"), str):
            return empty
        return {"title": meta["title"], "source": str(meta.get("title_source") or "")}

    def set_session_title(self, session_id: str, title: str, source: str, *,
                          replace: tuple[str, ...] = ()) -> bool:
        """H413 — write the title when the session has none, or its current title came
        from one of ``replace`` (compare-and-set: a newer title is never overwritten).
        Whether it was written. A first title creates a missing row; a replacing write
        (the model's upgrade, after the reply) never does, so a session deleted in
        between stays deleted."""
        if not self._conn or not isinstance(title, str) or not title:
            return False
        from .security.store_scrub import scrub_stored_text

        title = scrub_stored_text(title)        # H495: a title is shown in every list
        from .session_titles import (
            FIRST_WORDS,
            MAX_MODEL_TITLE_CHARS,
            MAX_TITLE_CHARS,
            OPEN_TITLE,
            sync_title_keys,
        )

        automatic = source in ("first_words", "model")
        try:
            # H440 review: read, compare and write in one immediate transaction, so two
            # processes naming chats with the same words cannot both keep the bare name.
            with self._lock, self._conn:
                if not self._conn.in_transaction:
                    self._conn.execute("BEGIN IMMEDIATE")
                sync_title_keys(self._conn)
                if automatic and self._reserved_title_locked(title):
                    return False        # "latest", "@…", a session id: never a name to resume by
                row = self._conn.execute("SELECT metadata FROM sessions WHERE id=?", (session_id,)).fetchone()
                if row is None:
                    if replace:
                        return False
                    self._conn.execute(
                        "INSERT OR IGNORE INTO sessions (id, started_at, turn_count, metadata) VALUES (?, ?, 0, '{}')",
                        (session_id, datetime.now(timezone.utc).isoformat()))
                    meta = {}
                else:
                    try:
                        meta = json.loads(row[0] or "{}")
                    except ValueError:
                        meta = {}
                    if not isinstance(meta, dict):
                        meta = {}
                previous = meta["title"] if isinstance(meta.get("title"), str) else ""
                if previous and str(meta.get("title_source") or "") not in replace:
                    return False
                if replace and not previous:
                    return False        # H064: the message it was named after has been undone
                if not previous:
                    meta.pop(OPEN_TITLE, None)      # said again once this question is answered
                if automatic:
                    # Two chats opened with the same words would share a name and neither
                    # could be resumed by it: the later one is "<words> (2)". Never "#2" —
                    # that is a conversation's part number (``next_lineage_title``). The
                    # suffix never takes the title past its stage's own bound.
                    title = self._distinct_locked(
                        session_id, title, MAX_TITLE_CHARS if source == FIRST_WORDS else MAX_MODEL_TITLE_CHARS)
                meta.update({"title": title, "title_source": source})
                self._write_title_locked(session_id, meta)
                if automatic and previous and replace:
                    # Third review: the parts continued before this upgrade were numbered
                    # off the title it replaces; they follow it (a human title never moves).
                    self._retitle_parts_locked(session_id, previous, title)
            return True
        except Exception as e:
            logger.warning(f"Failed to set session title: {e}")
            return False

    def open_session_title(self, session_id: str) -> None:
        """Record that the question this session's title was made from is open
        (``memory.local_hold``). Best effort: without the record the title stays held."""
        from .session_titles import FIRST_WORDS, MODEL, OPEN_TITLE

        if not self._conn:
            return
        try:
            with self._lock, self._conn:
                self._conn.execute(
                    "UPDATE sessions SET metadata=json_set(metadata, ?, json('true')) "
                    "WHERE id=? AND json_valid(metadata) AND json_extract(metadata, '$.title') IS NOT NULL "
                    "AND json_extract(metadata, '$.title_source') IN (?, ?)",     # not a name typed meanwhile
                    (f"$.{OPEN_TITLE}", session_id, FIRST_WORDS, MODEL))
        except Exception as e:
            logger.warning(f"Failed to record an open session title: {e}")

    def set_import_title_locked(self, session_id: str, meta: dict, title: str) -> None:
        """Name a new imported row inside its receipt transaction. Never rename an existing chat."""
        from .session_titles import MAX_HUMAN_TITLE_CHARS, sync_title_keys, with_suffix

        sync_title_keys(self._conn)
        candidate = title
        number = 1
        while self._title_refusal_locked(session_id, candidate):
            number += 1
            candidate = with_suffix(title, f" ({number})", MAX_HUMAN_TITLE_CHARS)
        meta.update(title=candidate, title_source="imported")
        self._write_title_locked(session_id, meta)

    def _write_title_locked(self, session_id: str, meta: dict) -> None:
        """Store a session's metadata and the lookup key of the title in it. Two
        statements: the trigger on ``metadata`` marks a changed title's key as unknown
        (so a writer that does not know the key column never leaves a wrong one), then the
        key is written. Lock held, inside the caller's transaction."""
        from .session_titles import title_key

        self._conn.execute("UPDATE sessions SET metadata=? WHERE id=?",
                           (json.dumps(meta, ensure_ascii=False), session_id))
        self._conn.execute("UPDATE sessions SET title_key=? WHERE id=?", (title_key(meta.get("title")), session_id))

    def _reserved_title_locked(self, title: str) -> bool:
        """A name resume-by-name could never mean a chat by: the selector word ``latest``,
        a foreign ``@`` selector, some session's id — or anything shaped like a generated
        session id, whether or not one exists (third review: the answer must not tell a
        caller that an imported session's unguessable id is real). Lock held."""
        from .session_titles import id_shaped, reserved_title

        return (reserved_title(title) or id_shaped(title) or self._conn.execute(
            "SELECT 1 FROM sessions WHERE id=?", (title,)).fetchone() is not None)

    def _foreign_locked(self, session_id: str) -> bool:
        return self._conn.execute("SELECT 1 FROM session_imports WHERE session_id=?",
                                  (session_id,)).fetchone() is not None

    def _bearers_locked(self, session_id: str, key: str, *, numbered: bool = False) -> list[tuple[str, str, str]]:
        """``(id, title, title_source)`` of every other session ``session_id``'s own title is
        compared with and whose title folds to ``key`` — or, ``numbered``, reads ``<key>
        #N``. An index lookup on ``title_key`` (third review: this read every session's
        metadata inside the write transaction). For a native session imported and derived
        ones are left out: their titles are the owner's alone, and a "(2)" or a refused
        rename must not tell anyone else they exist. Lock held, keys synced."""
        from .session_titles import title_rows

        if not key:
            return []
        native = not self._foreign_locked(session_id)
        return [(sid, title, source) for sid, title, source in title_rows(self._conn, key, numbered=numbered)
                if sid != session_id and not (native and self._foreign_locked(sid))]

    def _distinct_locked(self, session_id: str, title: str, limit: int) -> str:
        """``title``, or ``title (2)``, ``title (3)``… when another chat already goes by it
        (``session_titles.distinct_title``, asked of the index); with the suffix the title
        is still at most ``limit`` characters — the words give way, not the bound."""
        from .session_titles import _fold, with_suffix

        if not self._bearers_locked(session_id, _fold(title)):
            return title
        base, n = " ".join(title.split()), 2
        while self._bearers_locked(session_id, _fold(with_suffix(base, f" ({n})", limit))):
            n += 1
        return with_suffix(base, f" ({n})", limit)

    def _retitle_parts_locked(self, session_id: str, old: str, new: str) -> None:
        """Third review — ``session_id``'s automatic title went from ``old`` to ``new``: the
        parts of its conversation still named ``old #N`` by the continuation store
        (``title_source: lineage``; never a renamed one) become ``new #N``. A part whose new
        name another chat already carries keeps the one it has."""
        from .session_titles import _NUMBERED_RE, MAX_HUMAN_TITLE_CHARS, _fold, with_suffix

        was = _fold(old)
        for member in self._lineage_locked(session_id):
            if member == session_id:
                continue
            row = self._conn.execute("SELECT metadata FROM sessions WHERE id=?", (member,)).fetchone()
            try:
                meta = json.loads((row[0] if row else None) or "{}")
            except ValueError:
                continue
            if not isinstance(meta, dict) or meta.get("title_source") != "lineage" or not isinstance(meta.get("title"), str):
                continue
            match = _NUMBERED_RE.match(" ".join(meta["title"].split()))
            if not match or _fold(match.group("base")) != was:
                continue
            renamed = with_suffix(new, f" #{match.group('n')}", MAX_HUMAN_TITLE_CHARS)
            if self._bearers_locked(member, _fold(renamed)):
                continue
            meta["title"] = renamed
            self._write_title_locked(member, meta)

    def _lineage_locked(self, session_id: str, conn=None) -> list[str]:
        """The conversation ``session_id`` belongs to: its lineage's root, then every
        continuation, each after the session it continues (oldest first where that leaves
        a choice). ``[]`` for a session with no row. Lock held, or *conn* a reading's own.

        Third review: the order follows the parent links, not ``created_at`` alone — a
        clock that stepped back between a chat and its continuation must not put the
        child first (a whole-conversation delete walks this list backwards and a parent's
        delete is refused while a child exists)."""
        conn = conn or self._conn
        if conn.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone() is None:
            return []
        row = conn.execute("SELECT root_id FROM session_continuations WHERE session_id=?",
                                 (session_id,)).fetchone()
        root = row[0] if row else session_id
        links = conn.execute(
            "SELECT session_id, parent_id FROM session_continuations WHERE root_id=? ORDER BY created_at, rowid",
            (root,)).fetchall()
        known = {member for member, _parent in links}
        placed: set[str] = set()
        waiting: dict[str, list[str]] = {}
        members: list[str] = []
        for member, parent in links:
            if parent in known and parent not in placed:
                waiting.setdefault(parent, []).append(member)
                continue
            stack = [member]
            while stack:
                current = stack.pop()
                if current in placed:
                    continue
                placed.add(current)
                members.append(current)
                stack.extend(reversed(waiting.pop(current, [])))
        members.extend(m for late in waiting.values() for m in late if m not in placed)   # a loop: never written here
        if session_id != root and session_id not in known:
            members.append(session_id)
        has_root = conn.execute("SELECT 1 FROM sessions WHERE id=?", (root,)).fetchone() is not None
        return ([root] if has_root else []) + members

    def lineage_members(self, session_id: str) -> list[str]:
        """H440 review — every session of the conversation ``session_id`` is part of (root
        first, then its continuations, each after the session it continues);
        ``[session_id]`` for a chat nobody continued; ``[]`` when there is no such session
        or the store cannot answer."""
        if not self._conn or not isinstance(session_id, str):
            return []
        try:
            with reading(self) as conn:
                return self._lineage_locked(session_id, conn)
        except Exception as e:
            logger.warning(f"Failed to read session lineage: {e}")
            return []

    def _lineage_size_locked(self, session_id: str, conn=None) -> int:
        """How many sessions ``_lineage_locked`` would name, by two index counts."""
        conn = conn or self._conn
        if conn.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone() is None:
            return 0
        row = conn.execute("SELECT root_id FROM session_continuations WHERE session_id=?",
                                 (session_id,)).fetchone()
        root = row[0] if row else session_id
        size = conn.execute("SELECT COUNT(*) FROM session_continuations WHERE root_id=?", (root,)).fetchone()[0]
        return size + (conn.execute("SELECT 1 FROM sessions WHERE id=?", (root,)).fetchone() is not None)

    def lineage_others(self, session_ids) -> dict[str, int]:
        """H440 review — for each of ``session_ids`` that belongs to a continued
        conversation: how many *other* sessions that conversation has (earlier parts and
        other branches). A chat nobody continued and that continues nobody is not in the
        answer."""
        ids = [sid for sid in session_ids if isinstance(sid, str)]
        if not self._conn or not ids:
            return {}
        try:
            with reading(self) as conn:
                sizes = {sid: self._lineage_size_locked(sid, conn) - 1 for sid in ids}
        except Exception as e:
            logger.warning(f"Failed to read session lineage: {e}")
            return {}
        return {sid: others for sid, others in sizes.items() if others > 0}

    def earlier_parts(self, session_ids) -> dict[str, list[str]]:
        """For each of ``session_ids`` that continues another chat: the ids of the chats it goes on from, the
        nearest first. A copy starts with at most the newest messages that fit, and its source is mostly in
        no list (``_LISTED_SQL``), so this names where the older messages are."""
        ids = [sid for sid in session_ids if isinstance(sid, str)]
        if not self._conn or not ids:
            return {}
        found: dict[str, list[str]] = {}
        try:
            with reading(self) as conn:
                for sid in ids:
                    parts, at = [], sid
                    while row := conn.execute("SELECT parent_id FROM session_continuations WHERE session_id=?",
                                              (at,)).fetchone():
                        at = row[0]
                        if at == sid or at in parts or conn.execute(
                                "SELECT 1 FROM sessions WHERE id=?", (at,)).fetchone() is None:
                            break
                        parts.append(at)
                    if parts:
                        found[sid] = parts
        except Exception as e:
            logger.warning(f"Failed to read session lineage: {e}")
            return {}
        return found

    def continued_sessions(self, session_ids) -> set[str]:
        """H440 third review — which of ``session_ids`` somebody continued. A listed row
        that is one of them is an earlier part of its conversation that is still in use
        (``_LISTED_SQL``): the lists say so beside its own title."""
        ids = [sid for sid in session_ids if isinstance(sid, str)]
        if not self._conn or not ids:
            return set()
        try:
            with reading(self) as conn:
                return {sid for sid in ids if conn.execute(
                    "SELECT 1 FROM session_continuations WHERE parent_id=? LIMIT 1", (sid,)).fetchone()}
        except Exception as e:
            logger.warning(f"Failed to read session lineage: {e}")
            return set()

    def _title_refusal_locked(self, session_id: str, title: str) -> str:
        """H440 review — why ``title`` cannot be this session's human title: ``""``,
        ``title_reserved`` (``_reserved_title_locked``) or ``title_taken``: a session of
        another conversation carries exactly it, or it reads as a part number of another
        conversation (``<that conversation's name> #N``), which that conversation's own
        numbering could produce. A number after a name nobody else goes by (``Fix issue
        #12``) is free. Third review: the session's own conversation never takes a name
        from it — its only listed row may go by the name its hidden first part has (a name
        shared inside one conversation still opens one session: the one last used)."""
        from .session_titles import lineage_base

        def fold(text: str) -> str:
            return " ".join(text.split()).casefold()

        if self._reserved_title_locked(title):
            return "title_reserved"
        own = set(self._lineage_locked(session_id))
        wanted, base = fold(title), fold(lineage_base(title))
        if any(sid not in own for sid, _other, _source in self._bearers_locked(session_id, wanted)):
            return "title_taken"
        if base != wanted:
            if any(sid not in own for sid, _other, _source in self._bearers_locked(session_id, base)):
                return "title_taken"
            if any(sid not in own and source == "lineage" and fold(lineage_base(other)) == base
                   for sid, other, source in self._bearers_locked(session_id, base, numbered=True)):
                return "title_taken"
        return ""

    def rename_session(self, session_id: str, title: str) -> bool | None:
        """H440 — the owner's own title (``title_source: "human"``): it replaces whatever
        title the session has, and neither automatic stage replaces it (their writes are
        the compare-and-set above). False for a missing session (never created here) or a
        title that is not one clean line of 1 to ``MAX_HUMAN_TITLE_CHARS`` characters
        (``session_titles.human_title``, applied here so no caller can store more); ``None``
        when the store is unavailable. Raises :class:`session_titles.TitleRefused` for a
        reserved or already used name (``_title_refusal_locked``)."""
        from .session_titles import (
            OPEN_TITLE,
            TITLE_ORIGIN,
            TitleRefused,
            human_title,
            sync_title_keys,
        )

        if not self._conn:
            return None
        title = human_title(title)
        if not title:
            return False
        try:
            with self._lock, self._conn:
                if not self._conn.in_transaction:
                    self._conn.execute("BEGIN IMMEDIATE")      # compare and write as one (review, m2)
                sync_title_keys(self._conn)
                row = self._conn.execute("SELECT metadata FROM sessions WHERE id=?", (session_id,)).fetchone()
                if row is None:
                    return False
                refusal = self._title_refusal_locked(session_id, title)
                if refusal:
                    raise TitleRefused(refusal)
                try:
                    meta = json.loads(row[0] or "{}")
                except ValueError:
                    meta = {}
                if not isinstance(meta, dict):
                    meta = {}
                meta.update({"title": title, "title_source": "human"})
                for key in (OPEN_TITLE, TITLE_ORIGIN):      # they spoke of the name this one replaces
                    meta.pop(key, None)
                self._write_title_locked(session_id, meta)
            return True
        except TitleRefused:
            raise
        except Exception as e:
            logger.warning(f"Failed to rename session: {e}")
            return None

    def session_row(self, session_id: str) -> dict | None:
        """H218 — one session's row, or None."""
        if not self._conn:
            return None
        with reading(self) as conn:
            cursor = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,))
            columns = [d[0] for d in cursor.description]
            row = cursor.fetchone()
        return dict(zip(columns, row)) if row else None

    def _set_stamp(self, session_id: str, key: str, on: bool, at: str | None) -> bool | None:
        """Stamp (or clear) one ISO timestamp ``key`` in a session's metadata. Whether the
        session exists; a session is never created by stamping it. None when the store
        could not answer (no connection, a database error): that is not a missing session."""
        return self._set_stamps(session_id, {key: (at or datetime.now(timezone.utc).isoformat()) if on else None})

    def _set_stamps(self, session_id: str, stamps: dict) -> bool | None:
        """Set (a value) or clear (None) several metadata stamps in one write; see ``_set_stamp``.

        H440 review: a stamp is the conversation's. The archive, keep and pin stamps are
        written to every member of the session's lineage in the one transaction, so a
        continued chat is archived, brought back and pinned whole, whichever member the
        caller named (the pickers list the root; a chat is open on the newest)."""
        if not self._conn:
            return None
        try:
            with self._lock, self._conn:
                members = self._lineage_locked(session_id)
                if not members:
                    return False
                for member in members:
                    row = self._conn.execute("SELECT metadata FROM sessions WHERE id=?", (member,)).fetchone()
                    if row is None:
                        continue
                    try:
                        meta = json.loads(row[0] or "{}")
                    except ValueError:
                        meta = {}
                    if not isinstance(meta, dict):
                        meta = {}
                    for key, value in stamps.items():
                        if value is None:
                            meta.pop(key, None)
                        else:
                            meta[key] = value
                    self._conn.execute("UPDATE sessions SET metadata=? WHERE id=?",
                                       (json.dumps(meta, ensure_ascii=False), member))
                    if stamps.get("archived_at"):
                        from .session_background_store import archive_queued

                        # Reopening an archived chat must not reactivate unattended work.
                        archive_queued(self._conn, member)
                        self._conn.execute("""
                            UPDATE session_heartbeats SET state=json_set(state,
                                '$.status','paused', '$.next_at',NULL, '$.reason','Conversation archived',
                                '$.revision',lower(hex(randomblob(16))))
                            WHERE session_id=? AND json_extract(state,'$.status') IN ('active','running')
                        """, (member,))
            return True
        except Exception as e:
            logger.warning(f"Failed to stamp session {sorted(stamps)}: {e}")
            return None

    ARCHIVE_REASONS = ("manual", "auto_idle", "imported")
    _PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

    def set_archived(
        self,
        session_id: str,
        archived: bool,
        *,
        at: str | None = None,
        reason: str | None = None,
    ) -> bool | None:
        """H218 — stamp (or clear) ``archived_at`` and optional ``archived_reason`` in metadata."""
        if reason is not None and reason not in self.ARCHIVE_REASONS:
            raise ValueError("invalid_archive_reason")
        if not archived:
            return self._set_stamps(session_id, {"archived_at": None, "archived_reason": None})
        stamps: dict[str, str | None] = {"archived_at": at or datetime.now(timezone.utc).isoformat()}
        if reason is not None:
            stamps["archived_reason"] = reason
        return self._set_stamps(session_id, stamps)

    def unarchive(self, session_id: str, *, at: str | None = None) -> bool | None:
        """H262 review — the owner keeps a chat (the unarchive and resume routes): clear
        ``archived_at`` / ``archived_reason`` and stamp ``kept_at`` in one write, so the
        archiver measures its idle time from now and does not archive it again for another
        ``auto_archive_days``."""
        return self._set_stamps(session_id, {
            "archived_at": None,
            "archived_reason": None,
            "kept_at": at or datetime.now(timezone.utc).isoformat(),
        })

    def reopen_idle(self, session_id: str) -> bool | None:
        """H435 — somebody writes again in a conversation that was archived for lying idle: it
        is back in its list. One the owner archived by hand stays where the owner put it."""
        if not self._conn:
            return None
        with reading(self) as conn:
            row = conn.execute(
                "SELECT 1 FROM sessions WHERE id=? AND json_valid(metadata) "
                "AND json_extract(metadata, '$.archived_reason')='auto_idle'", (session_id,)).fetchone()
        return self.unarchive(session_id) if row else False

    def set_session_project(self, session_id: str, project_id: str | None) -> bool | None:
        """Attach a conversation lineage to a local project/board id, or detach with None."""
        if project_id is not None and (
            not isinstance(project_id, str) or self._PROJECT_ID_RE.fullmatch(project_id) is None
        ):
            raise ValueError("invalid_project_id")
        return self._set_stamps(session_id, {"project_id": project_id})

    def set_pinned(self, session_id: str, pinned: bool, *, at: str | None = None) -> bool | None:
        """H262 — stamp (or clear) ``pinned_at``: a pinned chat is never auto-archived and
        never deleted by retention. Archiving and resuming leave the pin as it is."""
        return self._set_stamp(session_id, "pinned_at", pinned, at)

    def stale_sessions(self, before: str, *, limit: int = 500) -> list[str]:
        """H218 — unarchived, unpinned (H262) sessions whose last activity (``ended_at``,
        else ``started_at``; H262 review: or a later ``kept_at``) is older than the ISO
        timestamp ``before``, oldest first. H440 review: idle and unpinned as a
        conversation — no member of its lineage is pinned or was active since ``before``."""
        if not self._conn:
            return []
        with reading(self) as conn:
            rows = conn.execute(self._STALE_SQL, (before,)).fetchall()
            blocked = {r[0] for r in conn.execute(self._STALE_BLOCKED_SQL, (before,)).fetchall()}
        return [sid for sid, root in rows if root not in blocked][:max(0, limit)]

    def active_session_count(self, since: str) -> int | None:
        """H133 — unarchived sessions whose last activity (a turn, or a keep) is at or after
        the ISO timestamp ``since``: the "active sessions" figure of the HUD status strip.
        H440 third review: counted as the lists show them — the hidden earlier parts of a
        continued chat are not sessions of their own. ``None`` when the store is
        unavailable, so the chrome never shows a guessed zero."""
        if not self._conn:
            return None
        try:
            with reading(self) as conn:
                row = conn.execute(
                    f"SELECT COUNT(*) FROM sessions WHERE {self._ARCHIVED_SQL} IS NULL"  # nosec B608 - fixed SQL fragments
                    f" AND {self._ACTIVITY_SQL} >= ? AND {self._LISTED_SQL} AND NOT {PUBLIC_ROWS_SQL}",
                    (since,)).fetchone()
            return int(row[0])
        except Exception as e:
            logger.warning(f"Failed to count active sessions: {e}")
            return None

    #: H262 — what retention may delete (``_EXPIRED_SQL`` and its two siblings above):
    #: archived, unpinned, archived at or before the first ``?`` (H262 review: the grace — a
    #: chat stays in the Archived view at least ``retention.DELETE_GRACE_DAYS``, so one
    #: archived in this sweep never qualifies) and idle since before the second ``?``.
    #: H440 review: … and no member of its conversation is pinned, back in the list or
    #: active since that same instant (the third and fourth ``?``).

    @staticmethod
    def _grace_cutoff(archived_before: str | None) -> str:
        """The latest archive stamp retention may delete: the one given, else now less
        ``retention.DELETE_GRACE_DAYS``."""
        if archived_before is not None:
            return archived_before
        from datetime import timedelta

        from .retention import DELETE_GRACE_DAYS
        return (datetime.now(timezone.utc) - timedelta(days=DELETE_GRACE_DAYS)).isoformat()

    def expired_sessions(self, before: str, *, archived_before: str | None = None, limit: int = 500) -> list[str]:
        """H262 — archived, unpinned sessions idle since before the ISO timestamp ``before``
        and archived at or before ``archived_before`` (default: the grace before now),
        newest first. H440 review: a continued chat comes before the one it continues
        (whose delete it would otherwise refuse) — third review: by the parent links
        themselves, deepest first, so a clock that stepped back between a chat and its
        continuation does not put the parent first."""
        if not self._conn:
            return []
        with reading(self) as conn:
            rows = conn.execute(self._EXPIRED_SQL, (self._grace_cutoff(archived_before), before)).fetchall()
            if not rows:
                return []
            blocked = {r[0] for r in conn.execute(self._EXPIRED_BLOCKED_SQL, (before,)).fetchall()}
            rows = [row for row in rows if row[1] not in blocked]
            parents = (dict(conn.execute("SELECT session_id, parent_id FROM session_continuations").fetchall())
                       if any(row[2] for row in rows) else {})
        depths: dict[str, int] = {}

        def depth(sid: str) -> int:
            chain = []
            while sid in parents and sid not in depths and len(chain) <= len(parents):
                chain.append(sid)
                sid = parents[sid]
            base = depths.get(sid, 0)
            for member in reversed(chain):
                base += 1
                depths[member] = base
            return base

        # deepest first; then as before: the newest continuation, the latest activity
        rows.sort(key=lambda row: (row[3] or ""), reverse=True)
        rows.sort(key=lambda row: row[2], reverse=True)
        rows.sort(key=lambda row: depth(row[0]), reverse=True)
        return [row[0] for row in rows[:max(0, limit)]]

    def is_expired(self, session_id: str, before: str, *, archived_before: str | None = None) -> bool:
        """H262 — whether one session is still what ``expired_sessions`` found: the check a
        delete repeats while it holds the turn lease (a turn, an unarchive or a pin in
        between keeps the chat). The row delete repeats it once more, in SQL
        (``delete_session_rows(expired=…)``)."""
        if not self._conn:
            return False
        with reading(self) as conn:
            row = conn.execute(
                self._IS_EXPIRED_SQL,
                (session_id, self._grace_cutoff(archived_before), before, before, before)).fetchone()
        return row is not None


    def session_ids(self) -> set[str]:
        """H262 — every session id this store has a row for."""
        if not self._conn:
            return set()
        with reading(self) as conn:
            return {r[0] for r in conn.execute("SELECT id FROM sessions").fetchall()}

    # ── H262 — the maintenance state rows ────────────────────────
    def claim_sweep(self, name: str, now: float, min_interval_s: float) -> bool | None:
        """Claim the maintenance job ``name`` when its last claim is at least
        ``min_interval_s`` old (or none, or one more than ``min_interval_s`` in the future:
        the clock went back). One statement, so of two processes sharing this database
        exactly one claims it — H262 review: a claim only slightly ahead of ``now`` is the
        other process's, whose clock read came later but committed first, never a skew.
        True when claimed, False when not due, None when the store could not answer."""
        if not self._conn:
            return None
        try:
            with self._lock:
                cursor = self._conn.execute(
                    "INSERT INTO maintenance_state (name, last_run_at, value) VALUES (?, ?, '{}') "
                    "ON CONFLICT(name) DO UPDATE SET last_run_at=excluded.last_run_at "
                    "WHERE maintenance_state.last_run_at IS NULL OR maintenance_state.last_run_at <= ? "
                    "OR maintenance_state.last_run_at > ?",
                    (name, now, now - min_interval_s, now + min_interval_s))
                self._conn.commit()
            return cursor.rowcount == 1
        except sqlite3.Error as e:
            logger.warning(f"Failed to claim the {name} run: {e}")
            return None

    def get_state(self, name: str) -> dict | None:
        """``{"last_run_at", "value"}`` of one maintenance row; None when there is none or
        the store could not answer. A value that does not parse reads as ``{}``."""
        if not self._conn:
            return None
        try:
            with reading(self) as conn:
                row = conn.execute("SELECT last_run_at, value FROM maintenance_state WHERE name=?",
                                         (name,)).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        try:
            value = json.loads(row[1] or "{}")
        except ValueError:
            value = {}
        return {"last_run_at": row[0], "value": value if isinstance(value, dict) else {}}

    def put_state(self, name: str, value: dict) -> bool | None:
        """Write one maintenance row's value (its claim is kept); None when the store
        could not answer."""
        if not self._conn:
            return None
        try:
            with self._lock:
                self._conn.execute(
                    "INSERT INTO maintenance_state (name, last_run_at, value) VALUES (?, NULL, ?) "
                    "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                    (name, json.dumps(value, ensure_ascii=False, default=str)))
                self._conn.commit()
            return True
        except sqlite3.Error as e:
            logger.warning(f"Failed to write the {name} state: {e}")
            return None

    def vacuum(self) -> bool:
        """H262 — give the pages a prune freed back to the disk, then empty the write-ahead
        log. Whether it ran; another connection busy past the timeout is a False.

        VACUUM holds the write lock for its whole run. Only the process that runs the
        lifecycle sweep calls this (the hub, or a coordinator with no hub running: see
        ``lifecycle_sweep``), and every CheckpointManager connection waits up to
        ``BUSY_TIMEOUT_S`` (30 s) for the lock. The residual: a VACUUM longer than 30 s (a
        database of several GB, a slow disk) still makes the other process's write fail,
        and its writers log that and drop the write."""
        if not self._conn:
            return False
        try:
            with self._lock:
                if self._conn.in_transaction:
                    self._conn.commit()
                self._conn.execute("VACUUM")
                with contextlib.suppress(sqlite3.Error):
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return True
        except sqlite3.Error as e:
            logger.warning(f"checkpoints.db VACUUM failed: {e}")
            return False

    # H218 — every table that keeps a row under a session's id: its name in a backup,
    # the key column, and whether there can be several. The continuation seed holds the
    # carried turns; the history binding would refuse a later session with the same id.
    _SESSION_TABLES = (("checkpoints", "checkpoints", "session_id", True),
                       ("session_clock", "clock", "session_id", False),
                       ("session_continuations", "continuation", "session_id", False),
                       ("session_history_instances", "history_instance", "session_id", False),
                       ("session_history_rewinds", "rewind", "session_id", False),
                       ("session_imports", "import", "session_id", False),
                       ("session_heartbeats", "heartbeat", "session_id", False),
                       ("session_speakers", "speakers", "session_id", True),
                       ("sessions", "session", "id", False))

    def session_rows_for_backup(self, session_id: str) -> dict:
        """H218 — everything this store keeps about one session, for the backup a
        permanent delete takes first, and the chats continued from it (``continued_by``)."""
        with self._lock:
            return self._session_rows_locked(session_id)

    def _session_rows_locked(self, session_id: str) -> dict:
        out: dict = {name: [] if many else None for _table, name, _key, many in self._SESSION_TABLES}
        out["continued_by"] = []
        if not self._conn:
            return out
        for table, name, key, many in self._SESSION_TABLES:
            cursor = self._conn.execute(f"SELECT * FROM {table} WHERE {key}=?", (session_id,))  # nosec B608 - fixed table names
            columns = [d[0] for d in cursor.description]
            rows = [dict(zip(columns, r)) for r in cursor.fetchall()]
            out[name] = rows if many else (rows[0] if rows else None)
        out["continued_by"] = [r[0] for r in self._conn.execute(
            "SELECT session_id FROM session_continuations WHERE parent_id=?", (session_id,)).fetchall()]
        return out

    # H141 — rows the delete of a session removes through triggers. Copied beside the rows
    # above so an undo brings them back (which words were the owner's, a cut-off reply, what
    # tools were started). The micro view is left out: it is rebuilt from the transcript.
    _SESSION_EXTRAS = ("session_own_messages", "session_reply_fragments", "session_tool_attempts",
                       "session_turn_events", "hermes_import_parts", "session_checkouts", "held_inputs", "held_pauses")

    def session_extras_for_backup(self, session_id: str) -> dict:
        """H141 — the rows of ``_SESSION_EXTRAS`` for one session, by table name."""
        if not self._conn:
            return {}
        with self._lock:
            return self._session_extras_locked(session_id)

    def _session_extras_locked(self, session_id: str) -> dict:
        return {table: self._rows_locked(table, session_id) for table in self._existing_extras_locked()}

    def _existing_extras_locked(self) -> list[str]:
        have = {row[0] for row in self._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return [table for table in self._SESSION_EXTRAS if table in have]

    def _rows_locked(self, table: str, session_id: str) -> list[dict]:
        cursor = self._conn.execute(f"SELECT * FROM {table} WHERE session_id=?", (session_id,))  # nosec B608 - fixed table names
        columns = [d[0] for d in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def _insert_row_locked(self, table: str, row: dict) -> None:
        """Insert a backed-up row, with the columns this version of the table has."""
        known = [r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")]  # nosec B608 - fixed table names
        columns = [name for name in known if name in row]
        self._conn.execute(
            f"INSERT INTO {table}({','.join(columns)}) VALUES({','.join('?' * len(columns))})",  # nosec B608 - names from the schema
            [row[name] for name in columns])

    def restore_session_rows(self, records: list[dict], *, at: str) -> dict[str, dict]:
        """H141 — put one deleted conversation's rows back from its backups (the session
        others continue first), all in one transaction: ``{id: {title, existing}}``.

        A session that is already back is left as it is. Raises ``ValueError`` with the
        reason, and writes nothing, when an id now names another chat (``id_in_use``), when
        the same import was made again (``imported_again``), or when the chat this one
        continues is gone (``parent_missing``). ``at`` is stamped as ``kept_at``, so neither
        retention nor an old confirmation deletes the chat again; the record's ``copy`` is added to
        ``restored_copies``. Unattended work does not
        start by itself: a schedule comes back paused and a running task is left out."""
        if not self._conn:
            raise sqlite3.OperationalError("no connection")
        from .session_titles import MAX_HUMAN_TITLE_CHARS, sync_title_keys, title_fields

        out: dict[str, dict] = {}
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            for record in records:
                sid, session = record["session_id"], record.get("session")
                if not isinstance(session, dict) or session.get("id") != sid:
                    raise ValueError("copy_unreadable")
                row = self._conn.execute("SELECT instance_id FROM sessions WHERE id=?", (sid,)).fetchone()
                if row is not None:
                    if row[0] != session.get("instance_id"):
                        raise ValueError("id_in_use")
                    out[sid] = {"existing": True}
                    continue
                self._restore_one_locked(sid, record, at)
                out[sid] = {"existing": False}
            sync_title_keys(self._conn)
            for sid, state in out.items():
                raw = self._conn.execute("SELECT metadata FROM sessions WHERE id=?", (sid,)).fetchone()[0]
                title = title_fields(raw)["title"]
                if title and not state["existing"]:
                    distinct = self._distinct_locked(sid, title, MAX_HUMAN_TITLE_CHARS)
                    if distinct != title:
                        title = distinct
                        self._write_title_locked(sid, {**json.loads(raw), "title": title})
                state["title"] = title
        return out

    def _restore_one_locked(self, sid: str, record: dict, at: str) -> None:
        import secrets

        def taken(table: str, column: str, value) -> bool:
            return value is not None and self._conn.execute(
                f"SELECT 1 FROM {table} WHERE {column}=?", (value,)).fetchone() is not None  # nosec B608 - fixed names

        for table, name, key, many in self._SESSION_TABLES:
            if name != "session" and not many and taken(table, key, sid):
                raise ValueError("id_in_use")
        imported, continued = record.get("import"), record.get("continuation")
        if imported and (taken("session_imports", "request_id", imported.get("request_id"))):
            raise ValueError("imported_again")
        if continued:
            parent = self._conn.execute("SELECT instance_id FROM sessions WHERE id=?",
                                        (continued.get("parent_id"),)).fetchone()
            if parent is None or parent[0] != continued.get("parent_instance_id"):
                raise ValueError("parent_missing")
            if taken("session_continuations", "request_id", continued.get("request_id")):
                raise ValueError("id_in_use")
        binding = record.get("history_instance")
        if binding:                              # before the session: its insert trigger makes a blank one
            task = json.loads(binding.get("background_task") or "null")
            if isinstance(task, dict) and task.get("status") in ("queued", "running"):
                binding = {**binding, "background_task": None}
            self._insert_row_locked("session_history_instances", binding)
        session = dict(record["session"])
        try:
            meta = json.loads(session.get("metadata") or "{}")
        except ValueError:
            meta = {}
        meta = {**meta, "kept_at": at} if isinstance(meta, dict) else {"kept_at": at}
        if record.get("copy"):                   # which copies this chat has come back from
            before = meta.get("restored_copies")
            meta["restored_copies"] = [*(before if isinstance(before, list) else []), record["copy"]][-100:]
        self._insert_row_locked("sessions", {**session, "metadata": json.dumps(meta, ensure_ascii=False),
                                             "title_key": None})
        for table, name, _key, many in self._SESSION_TABLES:
            if name in ("session", "history_instance"):
                continue
            for row in (record.get(name) or []) if many else filter(None, [record.get(name)]):
                row = {column: value for column, value in row.items() if not (many and column == "id")}
                if name == "heartbeat":
                    state = json.loads(row["state"])
                    if state.get("status") in ("active", "running"):
                        state.update(status="paused", next_at=None, reason="Conversation was deleted and restored")
                    state["revision"] = secrets.token_hex(16)
                    row["state"] = json.dumps(state)
                self._insert_row_locked(table, row)
        extras = record.get("extras") or {}
        for table in self._existing_extras_locked():
            for row in extras.get(table) or []:
                if row.get("session_id") == sid:
                    self._insert_row_locked(table, row)

    def delete_session_rows(self, session_id: str, *, expired: tuple[str, str] | None = None,
                            unchanged: Callable[[dict], bool] | None = None) -> dict | None:
        """H218 — remove one session's rows (see ``_SESSION_TABLES``). The freed pages are
        zeroed and the write-ahead log emptied, so the rows are not left readable in the
        database files — the same erasure ``data_purge._purge_db`` does for a forget.

        H262 review — ``expired`` (``(before, archived_before)``, retention's delete): the
        session row goes first, and only while it is still expired (``_DELETE_EXPIRED_SQL``), in
        the same transaction as the rest. A pin, an unarchive or a resume that landed since
        any earlier check matches nothing: everything is rolled back and None returned.

        H141 — ``unchanged`` is asked about the rows as they are inside that transaction (the
        shape of :meth:`session_rows_for_backup`, plus ``extras``): when it says no, nothing is
        deleted and None is returned. No other thread or process can write them between its
        answer and the delete. It must not call this store: the lock is held."""
        with self._lock:
            return self._delete_session_rows_locked(session_id, expired=expired, unchanged=unchanged)

    def _delete_session_rows_locked(self, session_id: str, *, expired: tuple[str, str] | None = None,
                                    unchanged: Callable[[dict], bool] | None = None) -> dict | None:
        """Caller holds the checkpoint lock. Commit the deletion and clean the local database files."""
        counts = {table: 0 for table, _name, _key, _many in self._SESSION_TABLES}
        if not self._conn:
            return counts if expired is None else None
        secure = self._conn.execute("PRAGMA secure_delete").fetchone()[0]
        self._conn.execute("PRAGMA secure_delete = ON")
        try:
            tables, now = self._SESSION_TABLES, None
            if unchanged is not None:
                if not self._conn.in_transaction:
                    self._conn.execute("BEGIN IMMEDIATE")        # what is read now is what goes
                now = {**self._session_rows_locked(session_id), "extras": self._session_extras_locked(session_id)}
            if expired is not None:
                before, archived_before = expired
                counts["sessions"] = self._conn.execute(
                    self._DELETE_EXPIRED_SQL, (session_id, archived_before, before, before, before)).rowcount
                if counts["sessions"] != 1:
                    self._conn.rollback()
                    return None
                tables = tuple(t for t in tables if t[0] != "sessions")
            if now is not None and not unchanged(now):
                self._conn.rollback()
                return None
            for table, _name, key, _many in tables:
                counts[table] = self._conn.execute(f"DELETE FROM {table} WHERE {key}=?", (session_id,)).rowcount  # nosec B608 - fixed table names
            self._conn.commit()
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                logger.warning("session rows deleted, but the write-ahead log could not be emptied", exc_info=True)
        except BaseException:
            self._conn.rollback()                                # a stop in the middle deletes nothing
            raise
        finally:
            if not secure:
                self._conn.execute("PRAGMA secure_delete = OFF")
        return counts

    def session_started_at(self, session_id: str) -> str | None:
        """Read the durable birth date; old/missing rows remain unknown."""
        if not self._conn:
            return None
        with reading(self) as conn:
            row = conn.execute(
                "SELECT started_at FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
        return row[0] if row else None

    def clock_snapshot(self, session_id: str, *, seed: bool = True):
        """Read/seed an immutable clock from an existing durable session birth. Without *seed*
        nothing is written: a conversation that has none answers None (H227)."""
        if not self._conn:
            return None
        try:
            with reading(self) as conn:         # H426: seeded with its session, so only read here
                seeded, snapshot = self._clock_of(conn, session_id)
            if seeded or not seed:
                return snapshot
            with self._lock, self._conn:
                self._seed_clock_locked(session_id)
                return self._clock_of(self._conn, session_id)[1]
        except Exception:
            logger.warning("session clock unavailable", exc_info=True)
            return None

    @staticmethod
    def _clock_of(conn, session_id: str) -> tuple:
        """``(whether nothing has to be seeded, the snapshot or None)``."""
        from .conversation_clock import ClockSnapshot, parse_started_at
        from .session_continuation import identity

        current = identity(conn, session_id)
        if current is None:
            return True, None
        birth, instance = current
        row = conn.execute("SELECT revision, rebuilt_at, birth_at, instance_id FROM session_clock WHERE session_id=?",
                           (session_id,)).fetchone()
        if row is None or row[2:] != (birth.isoformat(), instance):
            return False, None
        revision, rebuilt = row[0], parse_started_at(row[1])
        if rebuilt is None or type(revision) is not int or revision < 0:
            return True, None
        return True, ClockSnapshot(session_id, birth, rebuilt, revision, instance)

    def _seed_clock_locked(self, session_id: str) -> None:
        from .session_continuation import identity

        current = identity(self._conn, session_id)
        if current is None:
            return
        birth, instance = current
        self._conn.execute(
            "INSERT INTO session_clock(session_id, birth_at, rebuilt_at, instance_id) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET birth_at=excluded.birth_at, "
            "rebuilt_at=excluded.rebuilt_at, revision=0, compaction_sha256='', instance_id=excluded.instance_id "
            "WHERE session_clock.birth_at != excluded.birth_at OR session_clock.instance_id != excluded.instance_id",
            (session_id, birth.isoformat(), birth.isoformat(), instance),
        )

    def commit_clock(self, snapshot, compaction: str, *, now=None):
        """CAS accepted compaction identity and clock together; no async publication gap."""
        import hashlib

        from .conversation_clock import ClockSnapshot
        if not self._conn or not isinstance(snapshot, ClockSnapshot):
            return None

        moment = now or datetime.now(timezone.utc)
        # A wall-clock correction must not move an accepted rebuild backwards.
        if moment.astimezone() < snapshot.rebuilt_at.astimezone():
            moment = snapshot.rebuilt_at
        try:
            with self._lock, self._conn:
                from .session_continuation import identity
                current = identity(self._conn, snapshot.session_id)
                if current != (snapshot.started_at, snapshot.instance_id):
                    return None
                cursor = self._conn.execute(
                    "UPDATE session_clock SET revision=revision+1, rebuilt_at=?, compaction_sha256=? "
                    "WHERE session_id=? AND revision=? AND rebuilt_at=? "
                    "AND instance_id=? AND EXISTS (SELECT 1 FROM sessions WHERE id=? AND instance_id=?)",
                    (moment.isoformat(), hashlib.sha256(compaction.encode()).hexdigest(),
                     snapshot.session_id, snapshot.revision, snapshot.rebuilt_at.isoformat(),
                     snapshot.instance_id, snapshot.session_id, snapshot.instance_id),
                )
                if cursor.rowcount != 1:
                    return None
                return ClockSnapshot(snapshot.session_id, snapshot.started_at, moment, snapshot.revision + 1, snapshot.instance_id)
        except Exception:
            logger.warning("compaction clock commit refused", exc_info=True)
            return None

    def holds_compaction(self, snapshot, sha256: str) -> bool:
        """Whether the store has the compaction *sha256* as the one *snapshot* was accepted with. A
        later one was accepted on top of it, so then the revision alone answers."""
        if not self._conn or snapshot is None:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT revision, compaction_sha256 FROM session_clock WHERE session_id=? AND instance_id=?",
                (snapshot.session_id, snapshot.instance_id)).fetchone()
        return row is not None and (row[0] > snapshot.revision or tuple(row) == (snapshot.revision, sha256))

    def compaction_identity(self, session_id: str) -> tuple[int | None, str]:
        """The revision and hash of the last compaction the store accepted for *session_id*."""
        if not self._conn:
            return None, ""
        with self._lock:
            row = self._conn.execute("SELECT revision, compaction_sha256 FROM session_clock WHERE session_id=?",
                                     (session_id,)).fetchone()
        return (row[0], row[1]) if row is not None else (None, "")

    def commit_micro_view(self, snapshot, *, history_revision: int,
                          history_digest: str, covered_count: int, summary: str,
                          protected_count: int = 0, lifetime=None,
                          tier: str = "local-digest",
                          append_revision: int | None = None,
                          fallback: str = "", prior_summary: str = "") -> bool:
        from .memory.compaction_state import commit

        return commit(self, snapshot, history_revision=history_revision,
                      history_digest=history_digest, covered_count=covered_count,
                      summary=summary, protected_count=protected_count,
                      lifetime=lifetime, tier=tier, append_revision=append_revision,
                      fallback=fallback, prior_summary=prior_summary)

    def load_micro_view(self, session_id: str) -> dict | None:
        from .memory.compaction_state import load

        return load(self, session_id)

    def update_session(self, session_id: str, turn_count: int = None, summary: str = None):
        if not self._conn:
            return
        try:
            updates = ["ended_at=?"]
            params = [datetime.now(timezone.utc).isoformat()]
            if turn_count is not None:
                updates.append("turn_count=?")
                params.append(turn_count)
            if summary is not None:
                updates.append("summary=?")
                params.append(summary)
            params.append(session_id)
            with self._lock:
                self._conn.execute(f"UPDATE sessions SET {', '.join(updates)} WHERE id=?", params)  # nosec B608 - fixed columns
                self._conn.commit()
        except Exception as e:
            logger.warning(f"Failed to update session: {e}")


    def note_telegram(self, session_id: str) -> None:
        """D45 — remember that a Telegram message was recorded in this chat. Written once."""
        if not self._conn:
            return
        try:
            with self._lock, self._conn:
                self._conn.execute(
                    "UPDATE sessions SET metadata=json_set(CASE WHEN json_valid(metadata) AND "  # nosec B608 - fixed SQL
                    "json_type(metadata)='object' THEN metadata ELSE '{}' END, '$.delivery_channel', 'telegram') "
                    f"WHERE id=? AND NOT {self.TELEGRAM_SQL}", (session_id,))
        except Exception as e:
            logger.warning(f"Failed to note the channel of a session: {e}")

    def _sessions_sql(self, *, archived: bool | None, native_only: bool, hide_continuations: bool,
                      guest_only: bool = False, visitors: bool = False) -> str:
        """The list statement for one view: fixed clauses joined, one ``?`` (the limit)."""
        clauses = []
        if hide_continuations:
            clauses.extend((self._LISTED_SQL, self._HISTORY_SQL, self._door_sql(visitors)))
        if archived is True:
            clauses.append(f"{self._ARCHIVED_SQL} IS NOT NULL")
        elif archived is False:
            clauses.append(f"{self._ARCHIVED_SQL} IS NULL")
        if native_only:
            clauses.append("id NOT IN (SELECT session_id FROM session_imports)")
        if guest_only:
            from .session_access import GUEST_ROWS_SQL
            clauses.append(GUEST_ROWS_SQL)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return f"SELECT * FROM sessions{where} ORDER BY started_at DESC LIMIT ?"  # nosec B608 - fixed SQL fragments

    @staticmethod
    def _door_sql(visitors: bool) -> str:
        """H435 — the public doors' conversations, or everything but them: any number of
        strangers can start one, so they never share a list, or its limit, with the owner's."""
        return PUBLIC_ROWS_SQL if visitors else f"NOT {PUBLIC_ROWS_SQL}"

    def get_sessions(self, limit: int = 20, *, archived: bool | None = None,
                     native_only: bool = False, hide_continuations: bool = False,
                     guest_only: bool = False, visitors: bool = False) -> list[dict]:
        """The newest sessions; ``archived`` True lists only archived ones, False only
        the others, None (the default, for existing callers) all of them. ``native_only``
        drops rows with a foreign-lineage receipt before the limit, so a window of
        newer imported/derived rows never empties a guest's list. ``guest_only`` (H435)
        keeps only the conversations a person on the user token may read, before the limit.

        H440: ``hide_continuations`` is the pickers' view — one row per place a
        conversation can be picked up. A session that was continued and not used since is
        left out (before the limit); what is listed is every session nobody continued yet
        — the newest part of a continued chat, each branch of one continued more than
        once, every plain chat — and (third review) a continued session that got a turn
        after its newest continuation was made: its later turns are in no continuation,
        so it stays a row of its own (``continued_sessions`` tells which rows those are).
        No session is unreachable: a hidden one always has a listed descendant that
        carries everything it held. That view leaves the public doors' conversations out;
        ``visitors`` lists those instead (H435)."""
        if not self._conn:
            return []
        try:
            with reading(self) as conn:
                cursor = conn.execute(self._sessions_sql(
                    archived=archived, native_only=native_only, hide_continuations=hide_continuations,
                    guest_only=guest_only, visitors=visitors), (limit,))
                columns = [d[0] for d in cursor.description]
                rows = cursor.fetchall()
            # H435: a session whose speaker could not be recorded is the owner's until proven otherwise
            held = unplaced(self) if guest_only else ()
            # ``title_key`` is the store's own lookup column, never part of a row's shape
            return [{name: value for name, value in zip(columns, row) if name != "title_key"} for row in rows
                    if row[0] not in held]
        except Exception as e:
            logger.warning(f"Failed to get sessions: {e}")
        return []

    def get_sessions_page(self, limit: int = 20, *, archived: bool = False,
                          before: tuple[str | None, str] | None = None,
                          project_id: str | None = None, telegram: str | None = None,
                          visitors: bool = False) -> tuple[list[dict], bool]:
        """Return one bounded, deterministic page of listed sessions for owner UI.

        This deliberately leaves ``get_sessions`` and its callers unchanged. The
        cursor boundary is ``(started_at, id)`` in descending order; null timestamps
        follow dated rows and are ordered by id descending. Existing archive and
        continuation predicates run before the page limit.

        D45: each row says ``delivery_channel``, ``"telegram"`` or ``"unknown"``
        (``TELEGRAM_SQL``); ``telegram`` ``"only"`` or ``"hide"`` keeps or drops the first
        kind, also before the limit.

        Unlike the compatibility list helper, failures are raised so an API caller
        cannot mistake an unavailable page for the end of history.
        """
        if not self._conn:
            raise RuntimeError("checkpoint store unavailable")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("invalid session page limit")
        if before is not None:
            if (not isinstance(before, tuple) or len(before) != 2
                    or (before[0] is not None and not isinstance(before[0], str))
                    or not isinstance(before[1], str)):
                raise ValueError("invalid session page boundary")
            started_at, session_id = before
            if len(session_id) > 128 or not session_id or len(started_at or "") > 128:
                raise ValueError("invalid session page boundary")

        clauses = [self._LISTED_SQL, self._HISTORY_SQL, self._door_sql(visitors)]
        clauses.append(f"{self._ARCHIVED_SQL} IS NOT NULL" if archived
                       else f"{self._ARCHIVED_SQL} IS NULL")
        params: list[object] = []
        if project_id is not None:
            if not isinstance(project_id, str) or not self._PROJECT_ID_RE.fullmatch(project_id):
                raise ValueError("invalid project ID")
            clauses.append("(CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.project_id') END) = ?")
            params.append(project_id)
        if telegram is not None:
            if telegram not in ("only", "hide"):
                raise ValueError("invalid telegram filter")
            clauses.append(self.TELEGRAM_SQL if telegram == "only" else f"NOT {self.TELEGRAM_SQL}")
        if before is not None:
            started_at, session_id = before
            if started_at is None:
                clauses.append("(started_at IS NULL AND id < ?)")
                params.append(session_id)
            else:
                clauses.append("(started_at IS NULL OR started_at < ? OR (started_at = ? AND id < ?))")
                params.extend((started_at, started_at, session_id))
        sql = (f"SELECT *, CASE WHEN {self.TELEGRAM_SQL} THEN 'telegram' ELSE 'unknown' END AS delivery_channel "
               f"FROM sessions WHERE {' AND '.join(clauses)} "
               "ORDER BY started_at DESC, id DESC LIMIT ?")  # nosec B608 - fixed clauses only; values are bound
        params.append(limit + 1)
        with reading(self) as conn:
            cursor = conn.execute(sql, params)
            columns = [d[0] for d in cursor.description]
            rows = cursor.fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        records = [{name: value for name, value in zip(columns, row) if name != "title_key"}
                   for row in rows]
        return records, has_more

    def info(self) -> dict:
        if not self._conn:
            return {"status": "unavailable"}
        try:
            with reading(self) as conn:
                cp_count = conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0]
                agent_count = conn.execute("SELECT COUNT(*) FROM agent_stats").fetchone()[0]
                session_count = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            return {
                "status": "active",
                "checkpoints": cp_count,
                "agents_tracked": agent_count,
                "sessions_recorded": session_count,
            }
        except Exception:
            return {"status": "error"}

    @contextmanager
    def _reading(self):
        if self._lock.acquire(blocking=False):
            try:
                if getattr(self._conn, "in_transaction", False):    # begun here and not committed yet: ours to see
                    yield self._conn
                    return
            finally:
                self._lock.release()
        with self._read_lock:
            conn = self._read_only()
            if conn is not None:
                conn.execute("BEGIN")           # one state of the file for all the body asks
                try:
                    yield conn
                finally:
                    conn.rollback()
                return
        with self._lock:                        # the file is not in WAL mode: a read waits its turn
            yield self._conn

    def _read_only(self) -> sqlite3.Connection | None:
        """The reading connection beside today's ``_conn``, or None when there can be none."""
        if self._reader is not None and self._reader[0] is self._conn:
            return self._reader[1]
        self._close_reader()
        if type(self._conn) is not SealedConnection:
            return None
        conn = None
        try:
            conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=self.BUSY_TIMEOUT_S,
                                   factory=SealedConnection)
            conn.execute("PRAGMA query_only=ON")
            if conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
                self._reader = (self._conn, conn)
                return conn
        except sqlite3.Error:
            logger.warning("the checkpoint store has no second reader; reads wait for its writes", exc_info=True)
        if conn is not None:
            conn.close()
        self._reader = (self._conn, None)
        return None

    def _close_reader(self) -> None:
        reader, self._reader = self._reader, None
        if reader is not None and reader[1] is not None:
            reader[1].close()

    def close(self):
        """Closing a connection that another thread is executing on ends the process, and the save
        lane (H426) may still be at it. One that a disk holds longer than this stays open: it is
        the process's end that closes it."""
        with self._read_lock:
            self._close_reader()
        if not self._lock.acquire(timeout=self.CLOSE_WAIT_S):
            logger.warning("the session database was still being written when it was to be closed")
            return
        try:
            if self._conn:
                self._conn.close()
                self._conn = None
        finally:
            self._lock.release()
