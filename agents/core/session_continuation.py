"""Explicit continuation: immutable seed and lineage share the checkpoint commit."""

import asyncio
import contextlib
import hashlib
import json
import sqlite3
import uuid
from datetime import UTC, datetime

from .conversation_clock import ClockSnapshot, parse_started_at
from .memory.conversation import (
    _tool_names,
    validated_board_sources,
    validated_history_source,
    validated_workshop_source,
)
from .memory.local_hold import exchange_of, validated_contributors
from .memory.session_index import MAX_INDEX_SNAPSHOT_BYTES
from .persistence.shared_file import reading
from .session_document import PROJECT_ID_RE
from .validation import is_valid_session_id

MAX_SEED_BYTES = 512 * 1024
MAX_TURNS = 100
#: What a reader that pages may load: the largest snapshot the search index reads.
MAX_PAGED_BYTES = MAX_INDEX_SNAPSHOT_BYTES
MAX_DEPTH = 128


class ContinuationRefused(RuntimeError):
    def __init__(self, reason="continuation_unavailable", status=409):
        self.reason, self.status = reason, status
        super().__init__(reason)


def initialize(conn):
    for table in ("sessions", "session_clock"):
        if "instance_id" not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN instance_id TEXT NOT NULL DEFAULT ''")
    conn.execute("UPDATE sessions SET instance_id=lower(hex(randomblob(16))) WHERE instance_id=''")
    conn.execute(
        "UPDATE session_clock SET instance_id=COALESCE((SELECT instance_id FROM sessions WHERE id=session_id), '') WHERE instance_id=''"
    )
    conn.execute("""CREATE TABLE IF NOT EXISTS session_history_instances (
        session_id TEXT PRIMARY KEY, instance_id TEXT NOT NULL, allow_legacy INTEGER NOT NULL DEFAULT 0,
        foreign_lineage INTEGER NOT NULL DEFAULT 0, read_marker TEXT,
        background_task TEXT, background_notice TEXT
    )""")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(session_history_instances)")}
    if "read_marker" not in columns:
        conn.execute("ALTER TABLE session_history_instances ADD COLUMN read_marker TEXT")
    if "background_task" not in columns:
        conn.execute("ALTER TABLE session_history_instances ADD COLUMN background_task TEXT")
    if "background_notice" not in columns:
        conn.execute("ALTER TABLE session_history_instances ADD COLUMN background_notice TEXT")
    if "foreign_lineage" not in columns:
        conn.execute("ALTER TABLE session_history_instances ADD COLUMN foreign_lineage INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE session_history_instances SET foreign_lineage=1 "
                     "WHERE session_id IN (SELECT session_id FROM session_imports)")
    conn.execute(
        "INSERT OR IGNORE INTO session_history_instances(session_id,instance_id,allow_legacy) "
        "SELECT id, instance_id, 1 FROM sessions"
    )
    conn.execute("DROP TRIGGER IF EXISTS session_instance_on_insert")
    conn.execute("""CREATE TRIGGER session_instance_on_insert AFTER INSERT ON sessions
        BEGIN UPDATE sessions SET instance_id=lower(hex(randomblob(16))) WHERE id=NEW.id AND instance_id='';
        INSERT OR IGNORE INTO session_history_instances(session_id,instance_id,allow_legacy)
        SELECT id,instance_id,0 FROM sessions WHERE id=NEW.id; END""")
    conn.execute("""CREATE TABLE IF NOT EXISTS session_continuations (
        session_id TEXT PRIMARY KEY, instance_id TEXT NOT NULL, request_id TEXT NOT NULL UNIQUE,
        parent_id TEXT NOT NULL, parent_instance_id TEXT NOT NULL,
        root_id TEXT NOT NULL, root_instance_id TEXT NOT NULL, root_birth_at TEXT NOT NULL,
        seed_json TEXT NOT NULL, seed_sha256 TEXT NOT NULL, created_at TEXT NOT NULL
    )""")
    # H440 review: the lists, the archiver and retention look a session's lineage up for
    # every row; without these each lookup scanned the whole table.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_session_continuations_root"
                 " ON session_continuations(root_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_session_continuations_parent"
                 " ON session_continuations(parent_id)")
    conn.execute("""CREATE TABLE IF NOT EXISTS session_history_rewinds (
        session_id TEXT PRIMARY KEY, instance_id TEXT NOT NULL,
        revision INTEGER NOT NULL, snapshot_sha256 TEXT NOT NULL
    )""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS session_rewind_on_delete
        AFTER DELETE ON sessions BEGIN
        DELETE FROM session_history_rewinds WHERE session_id=OLD.id;
    END""")


def identity(conn, sid):
    row = conn.execute("SELECT started_at, instance_id FROM sessions WHERE id=?", (sid,)).fetchone()
    if not row:
        return None
    lineage = conn.execute(
        "SELECT instance_id, root_birth_at FROM session_continuations WHERE session_id=?", (sid,)
    ).fetchone()
    if lineage and lineage[0] != row[1]:
        return None
    birth = parse_started_at(lineage[1] if lineage else row[0])
    return (birth, row[1]) if birth else None


def current_instance(checkpoints, sid):
    """Read the durable instance without creating a clock or changing selection."""
    if checkpoints is None or getattr(checkpoints, "_conn", None) is None or not sid:
        return None
    with reading(checkpoints) as conn:
        current = identity(conn, sid)
    return current[1] if current else None


def history_identity(conn, sid):
    current = identity(conn, sid)
    binding = conn.execute(
        "SELECT instance_id,allow_legacy FROM session_history_instances WHERE session_id=?", (sid,)
    ).fetchone()
    if current is None or binding is None or binding[0] != current[1]:
        raise ContinuationRefused("history_identity_changed")
    return binding


def rewind_head(conn, sid):
    return conn.execute(
        "SELECT instance_id,revision,snapshot_sha256 FROM session_history_rewinds WHERE session_id=?",
        (sid,),
    ).fetchone()


def validate_seed(row):
    try:
        if not isinstance(row[8], str):
            raise ValueError
        raw = row[8].encode("utf-8")
        if len(raw) > MAX_SEED_BYTES or hashlib.sha256(raw).hexdigest() != row[9]:
            raise ValueError
        turns = json.loads(raw)
        if seed_json(turns) != row[8]:
            raise ValueError
        return turns
    except (ValueError, TypeError, UnicodeError, RecursionError, ContinuationRefused):
        raise ContinuationRefused("invalid_history") from None


def seed_json(turns, *, paged=False):
    """The checked canonical JSON of *turns*. A copy is bounded by MAX_TURNS and MAX_SEED_BYTES; a
    history that stays where it is (*paged*: read page by page, opened or continued in place) has
    the owner's own length, ``memory.max_turns``."""
    from .memory.conversation import validated_media

    if not isinstance(turns, list) or not turns or (len(turns) > MAX_TURNS and not paged):
        raise ContinuationRefused("invalid_or_oversized_history")
    result = []
    for turn in turns:
        if not isinstance(turn, dict) or turn.get("role") not in {"user", "assistant", "system"}:
            raise ContinuationRefused("invalid_history")
        content = turn.get("content")
        agent = turn.get("agent_id")
        timestamp = turn.get("timestamp")
        count = turn.get("token_count", 0)
        if (
            not isinstance(content, str)
            or (agent is not None and not isinstance(agent, str))
            or parse_started_at(timestamp) is None
            or type(count) is not int
            or count < 0
        ):
            raise ContinuationRefused("invalid_history")
        carried = {
            "role": turn["role"],
            "content": content,
            "agent_id": agent,
            "timestamp": timestamp,
            "token_count": count,
        }
        foreign_origin = turn.get("foreign_origin")
        if foreign_origin is not None:
            from .foreign_history import SOURCES
            if foreign_origin not in SOURCES:
                raise ContinuationRefused("invalid_history")
            carried["foreign_origin"] = foreign_origin
        if foreign_origin is None and turn["role"] == "user" and "history_source" in turn:
            source = validated_history_source(turn["history_source"])
            if source is None:
                raise ContinuationRefused("invalid_history")
            carried["history_source"] = source
        if foreign_origin is None and turn["role"] == "user" and "board_sources" in turn:
            sources = validated_board_sources(turn["board_sources"])
            if sources is None:
                raise ContinuationRefused("invalid_history")
            carried["board_sources"] = sources
        if foreign_origin is None and turn["role"] == "user" and "workshop_source" in turn:
            source = validated_workshop_source(turn["workshop_source"])
            if source is None:
                raise ContinuationRefused("invalid_history")
            carried["workshop_source"] = source
        tools = _tool_names(turn.get("tools"))   # H441: names only, absent when none
        if tools:
            carried["tools"] = tools
        contributors = validated_contributors(turn.get("contributors"), turn["role"])
        if contributors is not None and foreign_origin is None:   # else not known: the text is held
            carried["contributors"] = contributors
        exchange = exchange_of(turn)
        if exchange is not None:
            carried["exchange"] = exchange
        raw_media = turn.get("media")
        if raw_media is not None:
            # Snapshot loading may drop corrupted optional metadata; a new
            # continuation must reject it instead of certifying edited seed.
            try:
                carried["media"] = validated_media(raw_media)
            except ValueError:
                raise ContinuationRefused("invalid_history") from None
        result.append(carried)
    try:
        value = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(value.encode("utf-8")) > (MAX_PAGED_BYTES if paged else MAX_SEED_BYTES):
            raise ContinuationRefused("invalid_or_oversized_history")
    except (TypeError, ValueError, UnicodeError):
        raise ContinuationRefused("invalid_history") from None
    return value


def _lineage_title(conn, source, root):
    """H440 — the continuation's name: the source's title (else the lineage root's) with
    the next free ``#N``. A source that is itself a numbered part (``title_source:
    lineage``) continues its conversation's count; any other title is taken whole, its
    own trailing number included (``Fix issue #12`` → ``Fix issue #12 #2``). Numbers are
    counted over every session's title, so two chats never share one name. ``""`` when
    neither has a title. Third review: the titles that count are found through the title
    index (``session_titles.title_rows``), not by reading every session; and the name is
    never longer than a rename accepts."""
    from .session_titles import (
        _stored_title,
        lineage_stem,
        next_lineage_title,
        sync_title_keys,
        title_key,
        title_rows,
    )

    sync_title_keys(conn)
    base, source_kind = "", ""
    for sid in (source, root):
        row = conn.execute("SELECT metadata FROM sessions WHERE id=?", (sid,)).fetchone()
        base, source_kind = _stored_title(row[0] if row else None)
        if base.strip():
            break
    if not base.strip():
        return ""
    numbered = source_kind == "lineage"
    stem = title_key(lineage_stem(base, numbered=numbered))
    return next_lineage_title(base, [title for _sid, title, _kind in title_rows(conn, stem, numbered=True)],
                              numbered=numbered)


def _automatic_root(conn, source, root) -> dict:
    """``{"title_root": …}`` when the name that :func:`_lineage_title` counts on was made by the hub
    from the first words, so that a copy emptied by ``/undo`` can take a new one."""
    from .session_copy import _automatic

    for sid in (source, root):
        row = conn.execute("SELECT metadata FROM sessions WHERE id=?", (sid,)).fetchone()
        try:
            meta = json.loads((row[0] if row else None) or "{}")
        except (ValueError, TypeError):
            continue
        if isinstance(meta, dict) and str(meta.get("title") or "").strip():
            made = _automatic(meta)
            return {"title_root": made} if made else {}
    return {}


def _title_standing(conn, source, root):
    """What decides whether a model elsewhere may see the continuation's name: the same as for
    the name it was made from (``history_search._title_held``)."""
    from .session_titles import LINEAGE, OPEN_TITLE, TITLE_ORIGIN, TYPED_TITLES, _stored_title

    for sid in (source, root):
        row = conn.execute("SELECT metadata FROM sessions WHERE id=?", (sid,)).fetchone()
        title, kind = _stored_title(row[0] if row else None)
        if title.strip():
            meta = json.loads(row[0])
            origin = meta.get(TITLE_ORIGIN) if kind == LINEAGE else kind
            if origin in TYPED_TITLES:
                return {TITLE_ORIGIN: origin}
            return {OPEN_TITLE: True} if meta.get(OPEN_TITLE) is True else {}
    return {}


def _lineage_stamps(conn, source):
    """Keep the conversation’s pin, archive status, project and Telegram mark when continuing it."""
    from .checkpoint import CheckpointManager

    row = conn.execute(f"SELECT metadata, {CheckpointManager.TELEGRAM_SQL} FROM sessions WHERE id=?",  # nosec B608 - fixed SQL
                       (source,)).fetchone()
    try:
        meta = json.loads((row[0] if row else None) or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(meta, dict):
        return {}
    stamps = {key: meta[key] for key in ("pinned_at", "archived_at") if isinstance(meta.get(key), str)}
    project = meta.get("project_id")
    if isinstance(project, str) and PROJECT_ID_RE.fullmatch(project):
        stamps["project_id"] = project
    if row and row[1]:      # D45: the list shows the new part in its place
        stamps["delivery_channel"] = "telegram"
    return stamps


class ContinuationStore:
    def __init__(self, checkpoints):
        self.cp = checkpoints
        if checkpoints._conn is None:
            raise ContinuationRefused("continuation_unavailable", 503)

    def _receipt(self, row):
        # Never return seed bytes through the creation/status receipt.
        (
            sid,
            instance,
            request,
            parent,
            parent_instance,
            root,
            root_instance,
            birth,
            seed,
            digest,
            created,
        ) = row
        current = identity(self.cp._conn, sid)
        if current is None or current[1] != instance:
            raise ContinuationRefused("continuation_identity_changed")
        return {
            "session_id": sid,
            "parent_session_id": parent,
            "root_session_id": root,
            "request_id": request,
            "started_at": created,
            "conversation_started_at": birth,
            "carried_turns": len(validate_seed(row)),
        }

    def _replay(self, source, request):
        row = self.cp._conn.execute(
            "SELECT * FROM session_continuations WHERE request_id=?", (request,)
        ).fetchone()
        if row:
            parent = identity(self.cp._conn, source)
            if row[3] != source or parent is None or row[4] != parent[1]:
                raise ContinuationRefused("request_id_conflict")
            return self._receipt(row)
        return None

    def replay(self, source, request):
        with self.cp._lock:
            return self._replay(source, request)

    def seed(self, sid):
        with self.cp._lock:
            row = self.cp._conn.execute(
                "SELECT * FROM session_continuations WHERE session_id=?", (sid,)
            ).fetchone()
            if row is None:
                return None
            self._receipt(row)
            return validate_seed(row)

    def create(self, source, request, turns, clock, child_id=None):
        """*child_id* names the continuation (an editor's fork, H542, takes an ``acp_`` id so
        it stays an editor conversation); otherwise a ``session_`` id is made here."""
        try:
            if not is_valid_session_id(source) or str(uuid.UUID(request)) != request:
                raise ValueError
            if child_id is not None and (not is_valid_session_id(child_id) or child_id == source):
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ContinuationRefused("invalid_identifier", 422) from None
        value = seed_json(turns)
        if not isinstance(clock, ClockSnapshot) or clock.session_id != source:
            raise ContinuationRefused("source_clock_unavailable")
        conn = self.cp._conn
        if conn is None:
            raise ContinuationRefused("continuation_unavailable", 503)
        try:
            with self.cp._lock, conn:
                conn.execute("BEGIN IMMEDIATE")
                replay = self._replay(source, request)
                if replay:
                    return replay
                history_identity(conn, source)
                from .foreign_history import MARKER, status_locked
                source_origin = status_locked(conn, source)
                parent = identity(conn, source)
                if parent != (clock.started_at, clock.instance_id):
                    raise ContinuationRefused("source_identity_changed")
                current = conn.execute(
                    "SELECT revision, rebuilt_at FROM session_clock WHERE session_id=? AND instance_id=?",
                    (source, clock.instance_id),
                ).fetchone()
                if current != (clock.revision, clock.rebuilt_at.isoformat()):
                    raise ContinuationRefused("source_clock_changed")
                seen, cursor, root, root_instance = set(), source, source, parent[1]
                for _ in range(MAX_DEPTH):
                    if cursor in seen:
                        raise ContinuationRefused("invalid_ancestry")
                    seen.add(cursor)
                    current_identity = identity(conn, cursor)
                    if current_identity is None:
                        raise ContinuationRefused("invalid_ancestry")
                    ancestor = conn.execute(
                        "SELECT * FROM session_continuations WHERE session_id=?", (cursor,)
                    ).fetchone()
                    if not ancestor:
                        if current_identity[0] != clock.started_at:
                            raise ContinuationRefused("invalid_ancestry")
                        root, root_instance = cursor, current_identity[1]
                        break
                    upstream = identity(conn, ancestor[3])
                    if (
                        upstream is None
                        or upstream[1] != ancestor[4]
                        or current_identity[0] != clock.started_at
                    ):
                        raise ContinuationRefused("invalid_ancestry")
                    cursor = ancestor[3]
                else:
                    raise ContinuationRefused("invalid_ancestry")
                for previous in seen:
                    ancestor = conn.execute(
                        "SELECT root_id, root_instance_id FROM session_continuations WHERE session_id=?",
                        (previous,),
                    ).fetchone()
                    if ancestor and ancestor != (root, root_instance):
                        raise ContinuationRefused("invalid_ancestry")
                sid, instance = child_id or "session_" + uuid.uuid4().hex, uuid.uuid4().hex
                if child_id is not None and identity(conn, sid) is not None:
                    raise ContinuationRefused("session_exists")
                now = datetime.now(UTC).isoformat()
                metadata = ({MARKER: {"kind": "derived", "source": source_origin.source,
                                     "instance_id": instance}} if source_origin.tainted else {})
                title = _lineage_title(conn, source, root)
                if title:   # H440: "base #2", "base #3"… — never replaced by the model's upgrade
                    metadata.update({"title": title, "title_source": "lineage", **_title_standing(conn, source, root),
                                     **_automatic_root(conn, source, root)})
                metadata.update(_lineage_stamps(conn, source))
                conn.execute(
                    "INSERT INTO sessions(id, started_at, turn_count, instance_id, metadata) VALUES(?,?,?,?,?)",
                    (sid, now, len(turns), instance, json.dumps(metadata, separators=(",", ":"))),
                )
                conn.execute(
                    "INSERT INTO session_continuations VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        sid,
                        instance,
                        request,
                        source,
                        parent[1],
                        root,
                        root_instance,
                        clock.started_at.isoformat(),
                        value,
                        hashlib.sha256(value.encode()).hexdigest(),
                        now,
                    ),
                )
                conn.execute(
                    "INSERT INTO session_clock(session_id,birth_at,revision,rebuilt_at,instance_id) VALUES(?,?,0,?,?)",
                    (sid, clock.started_at.isoformat(), clock.rebuilt_at.isoformat(), instance),
                )
                if source_origin.tainted:
                    external, source_digest = conn.execute(
                        "SELECT external_id,source_sha256 FROM session_imports WHERE session_id=?",
                        (source,),
                    ).fetchone()
                    digest = hashlib.sha256(value.encode()).hexdigest()
                    conn.execute("INSERT INTO session_imports(session_id,instance_id,kind,source,external_id,"
                                 "content_sha256,source_sha256,request_id,seed_json,seed_sha256,parent_id,created_at) "
                                 "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (sid, instance, "derived", source_origin.source, external, digest,
                                  source_digest, request, value, digest, source, now))
                    changed = conn.execute(
                        "UPDATE session_history_instances SET foreign_lineage=1 "
                        "WHERE session_id=? AND instance_id=?", (sid, instance))
                    if changed.rowcount != 1:
                        raise ContinuationRefused("history_identity_changed")
                result = self._replay(source, request)
            return result
        except sqlite3.Error:
            # Commit may have succeeded before the caller learned its outcome.
            with self.cp._lock:
                replay = self._replay(source, request)
            if replay:
                return replay
            raise ContinuationRefused("continuation_unavailable", 503) from None


#: G11 — the refusal an editor conversation gets once the hub no longer holds it.
EDITOR_SESSION_CLOSED = "editor_session_closed"
#: H542 review — an editor conversation continued anywhere but into another editor one.
EDITOR_SESSION_SOURCE = "editor_session_source"


def editor_session_closed(sid) -> bool:
    """G11 — *sid* names an editor conversation (``acp_…``; an editor's fork has one too,
    H542) with no live binding."""
    from .acp import sessions as acp_sessions

    return acp_sessions.is_editor_conversation(sid) and acp_sessions.get(sid) is None


def _fresh_editor_session(sid) -> bool:
    """G11 — *sid* is an editor conversation this process opened and still holds open."""
    from .acp import sessions as acp_sessions

    return acp_sessions.get(sid) is not None


def _load_locked(orch, sid, *, saved_only=False):
    """Normal callers hold both memory locks. Saved-only reads never touch live memory.
    A chat is loaded at the owner's own length (``memory.max_turns``): the limits of a copy
    bound only what a continuation is seeded with (:func:`_carried`)."""
    from .foreign_history import seed as foreign_seed
    from .foreign_history import status_locked, validate_turn_lineage
    from .memory import persistence
    from .memory.conversation import Turn, restored_media

    conversation = None if saved_only else orch.memory.conversation
    if conversation is not None and sid in getattr(conversation, "pending_rewinds", ()):
        # An undone chat after a restart: only the check of its durable head lifts the hold
        # its history is under. Loading it past that would leave it unreadable (H640).
        from .memory.manager import RewindRefused

        try:
            orch.memory._ensure_rewind_ready(sid, activate=False)
        except RewindRefused as exc:
            raise ContinuationRefused("invalid_history") from exc
    with reading(orch.checkpoints) as conn:
        instance, legacy = history_identity(conn, sid)
        head = rewind_head(conn, sid)
        origin = status_locked(conn, sid)
        # H443: whether this history came from elsewhere (an import), as opposed to the
        # conversation's own snapshot reloaded after a restart or a continuation (which
        # carries its source's standing from create_continuation on).
        lineage = conn.execute(
            "SELECT 1 FROM session_imports WHERE session_id=?", (sid,)).fetchone() is not None
    if head is not None and head[0] != instance:
        raise ContinuationRefused("history_identity_changed")

    def fresh_native_empty(document):
        if (head is not None or origin.tainted or lineage or type(document) is not dict
                or type(document.get("revision")) is not int or document != {
                    "session_id": sid, "turns": [], "instance_id": instance, "revision": 0,
                }):
            return False
        with reading(orch.checkpoints) as conn:
            row = conn.execute(
                "SELECT turn_count FROM sessions WHERE id=? AND instance_id=? AND NOT EXISTS "
                "(SELECT 1 FROM session_continuations WHERE session_id=?)", (sid, instance, sid)
            ).fetchone()
        return row == (0,)

    if conversation is not None and sid in conversation.sessions:
        if origin.tainted and conversation.foreign_origins.get(sid) != origin:
            raise ContinuationRefused("invalid_history")
        known = conversation.instances.get(sid)
        if known != instance and not (known is None and legacy):
            raise ContinuationRefused("history_identity_changed")
        turns = [turn.to_dict() for turn in conversation.sessions[sid]]
        if origin.tainted:
            validate_turn_lineage(orch.checkpoints, sid, turns)
        saving = getattr(conversation, "saving", None)
        if head is not None and not (callable(saving) and saving(sid)):     # H426: its saves compare the head
            try:
                document, digest = persistence.read_snapshot_for_rewind(sid)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                raise ContinuationRefused("invalid_history") from None
            behind = getattr(conversation, "_rewound_at", {}).get(sid)      # H426: a refused save
            if (document.get("instance_id") != instance
                    or document.get("rewound") is not True
                    or document.get("revision", 0) != (conversation.revisions.get(sid, 0) if behind is None else behind)
                    or (behind is None and document["turns"] != turns)
                    or document.get("revision", 0) != head[1]
                    or digest != head[2]):
                raise ContinuationRefused("invalid_history")
        if not turns:
            if head is None and _fresh_editor_session(sid):
                # G11: the empty conversation this hub opened for an editor (POST
                # /api/acp/sessions) before its first turn; nothing to seed or verify.
                return turns
            if head is None and conversation.revisions.get(sid) == 0:
                try:
                    with (persistence.memory_dir() / f"{sid}.json").open("rb") as stream:
                        raw = stream.read(MAX_SEED_BYTES + 4097)
                    if len(raw) <= MAX_SEED_BYTES + 4096 and fresh_native_empty(json.loads(raw)):
                        return turns
                except (OSError, ValueError, TypeError, UnicodeError, RecursionError):
                    pass
            if head is None or conversation.revisions.get(sid) != head[1]:
                raise ContinuationRefused("invalid_history")
        else:
            seed_json(turns, paged=True)
        return turns
    path = persistence.memory_dir() / f"{sid}.json"
    if saved_only and (path.is_symlink() or path.is_junction()):
        raise ContinuationRefused("invalid_history")
    loaded_revision = 0
    if path.exists():
        # Never silently fall back to an old seed when a newer snapshot is corrupt.
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_PAGED_BYTES + 1)
            if len(raw) > MAX_PAGED_BYTES:
                raise ValueError
            document = json.loads(raw)
            if not isinstance(document, dict) or document.get("session_id") != sid:
                raise ValueError
            known = document.get("instance_id")
            if origin.tainted and document.get("foreign_history") != {
                    "kind": origin.kind, "source": origin.source, "instance_id": origin.instance_id}:
                raise ContinuationRefused("invalid_history")
            if not origin.tainted and document.get("foreign_history") is not None:
                raise ContinuationRefused("invalid_history")
            if known != instance and not (known is None and legacy):
                raise ContinuationRefused("history_identity_changed")
            turns = document.get("turns")
            revision = document.get("revision", 0)
            loaded_revision = revision
            if head is not None:
                if (document.get("rewound") is not True
                        or type(revision) is not int or revision != head[1]
                        or persistence.snapshot_digest(document) != head[2]):
                    raise ContinuationRefused("invalid_history")
            elif document.get("rewound") is True:
                # JSON landed but its SQLite transaction never committed.
                raise ContinuationRefused("invalid_history")
            if turns == []:
                if not fresh_native_empty(document) and (head is None or document.get("rewound") is not True
                        or known != instance):
                    raise ContinuationRefused("invalid_history")
            else:
                seed_json(turns, paged=True)
                if origin.tainted:
                    validate_turn_lineage(orch.checkpoints, sid, turns)
        except (OSError, ValueError, TypeError):
            raise ContinuationRefused("invalid_history") from None
    else:
        if head is not None:
            # A missing rewound snapshot must never resurrect the immutable seed.
            raise ContinuationRefused("invalid_history")
        turns = foreign_seed(orch.checkpoints, sid, recovery=True) if origin.tainted else ContinuationStore(orch.checkpoints).seed(sid)
        if turns is None:
            raise ContinuationRefused("session_not_found", 404)
    if origin.tainted:
        validate_turn_lineage(orch.checkpoints, sid, turns)
    if saved_only:
        return turns
    restored = []
    for value in turns:
        turn = Turn(
            value["role"], value["content"], value.get("agent_id"), value.get("token_count", 0),
            tools=value.get("tools"), media=restored_media(value.get("media")),
            foreign_origin=value.get("foreign_origin"), contributors=value.get("contributors"),
            exchange=value.get("exchange"),
            history_source=value.get("history_source") if not origin.tainted else None,
            board_sources=value.get("board_sources") if not origin.tainted and not legacy else None,
            workshop_source=value.get("workshop_source") if not origin.tainted and not legacy else None,
            model_calls=value.get("model_calls") if not origin.tainted and not lineage else None,
            reply_usage=value.get("reply_usage") if not origin.tainted and not lineage else None,
            tool_activity=value.get("tool_activity") if not origin.tainted and not lineage else None,
        )
        turn.timestamp = value["timestamp"]
        restored.append(turn)
    conversation.invalidate_active_images(sid)
    guard = getattr(conversation, "load_guard", None)
    if callable(guard) and (origin.tainted or lineage):
        # H443: a history loaded whole from elsewhere was not watched turn by turn.
        guard(sid)
    conversation.sessions[sid] = restored
    conversation.instances[sid] = instance
    conversation.revisions[sid] = loaded_revision
    if origin.tainted:
        conversation.foreign_origins[sid] = origin
    if head is not None:
        conversation.rewound_sessions.add(sid)
    return turns


def saved_activity(orch, sid, instance, *, read_state=False):
    """Count recorded calls in the saved history, including repeated tool names."""
    from .foreign_history import ForeignHistoryRefused, status

    unknown = {"source": "unknown", "tool_calls": None}
    if read_state:
        unknown["read_state"] = "unknown"
    if not instance or not is_valid_session_id(sid):
        return unknown
    cp = orch.checkpoints
    try:
        if current_instance(cp, sid) != instance:
            return unknown
        origin = status(cp, sid)
        state = "unknown"
        try:
            turns = _load_locked(orch, sid, saved_only=True)
            if read_state:
                from .session_read_state import read_state_locked

                try:
                    with cp._lock:
                        state = read_state_locked(cp._conn, sid, instance, turns)["read_state"]
                except (ContinuationRefused, KeyError, TypeError, ValueError, RecursionError):
                    state = "unknown"
            count = 0
            for turn in turns:
                if turn["role"] != "assistant":
                    continue
                names = turn.get("tools", [])
                if not isinstance(names, list) or len(_tool_names(names)) != len(names):
                    count = None
                    break
                count += len(names)
        except (ContinuationRefused, ForeignHistoryRefused, OSError, ValueError, RecursionError):
            count = None
        if current_instance(cp, sid) != instance:
            return unknown
        return {"source": origin.source or "native", "tool_calls": count,
                **({"read_state": state} if read_state else {})}
    except (ForeignHistoryRefused, sqlite3.Error, RecursionError):
        return unknown


def _check_addressable(orch, sid):
    if not is_valid_session_id(sid):
        raise ContinuationRefused("invalid_identifier", 422)
    if editor_session_closed(sid):
        # G11 review M3: an editor conversation the hub no longer holds (a restart, an
        # expired lease) has no folder binding: it is refused, never run unconfined.
        raise ContinuationRefused(EDITOR_SESSION_CLOSED, 410)
    if orch.checkpoints._conn is None:
        raise ContinuationRefused("continuation_unavailable", 503)
    with reading(orch.checkpoints) as conn:
        if identity(conn, sid) is None:
            raise ContinuationRefused("session_not_found", 404)


async def prepare_session(orch, sid):
    """Load an explicitly addressed existing session without resuming the default."""
    from .foreign_history import ForeignHistoryRefused

    _check_addressable(orch, sid)
    async with orch.memory._lock, orch.memory.conversation._lock:
        try:
            _load_locked(orch, sid)
        except ForeignHistoryRefused as exc:
            raise ContinuationRefused(exc.reason, exc.status) from exc


async def load_for_paging(orch, sid):
    """The current turns of an addressed session for a reader that holds its turn lease and
    only shows pages of them. A conversation that is not open is read from its snapshot or
    seed, off the event loop, and stays out of live memory."""
    from .foreign_history import ForeignHistoryRefused

    _check_addressable(orch, sid)
    try:
        if sid in orch.memory.conversation.sessions:
            async with orch.memory._lock, orch.memory.conversation._lock:
                return _load_locked(orch, sid)
        return await asyncio.to_thread(_load_locked, orch, sid, saved_only=True)
    except ForeignHistoryRefused as exc:
        raise ContinuationRefused(exc.reason, exc.status) from exc


def _carried(turns):
    """The newest messages of *turns* that fit a continuation, from a question on. The chat
    they come from keeps all of them, and the new chat's lineage names it."""
    try:
        seed_json(turns)
        return turns
    except ContinuationRefused as exc:
        if exc.reason != "invalid_or_oversized_history":
            raise
        oversized = exc
    kept, size = [], 2
    for turn in reversed(turns):
        size += len(json.dumps(turn, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")) + 1
        if len(kept) == MAX_TURNS or size > MAX_SEED_BYTES:
            break
        kept.append(turn)
    if not kept:
        raise oversized         # its last message alone is more than a copy may hold
    kept.reverse()
    question = next((index for index, turn in enumerate(kept) if turn["role"] == "user"), 0)
    return kept[question:]


async def create_continuation(orch, source, request, *, child_id=None):
    """Continue *source* in a new conversation. H542 review: an editor conversation
    (``acp_…``, bound to a folder) is continued only into another editor conversation
    (*child_id* ``acp_…``, which the editor routes bind and index); a HUD continuation of it
    would carry the editor's history into the HUD's wider file scope, so it is refused.
    A chat longer than a copy may be is continued from its newest messages (:func:`_carried`)."""
    from .acp import sessions as acp_sessions
    from .foreign_history import ForeignHistoryRefused

    editors_copy = child_id is not None
    try:
        if not is_valid_session_id(source) or str(uuid.UUID(request)) != request:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ContinuationRefused("invalid_identifier", 422) from None
    if acp_sessions.is_editor_conversation(source) and not acp_sessions.is_editor_conversation(child_id):
        raise ContinuationRefused(EDITOR_SESSION_SOURCE, 409)
    store = ContinuationStore(orch.checkpoints)
    replay = store.replay(source, request)
    if replay:
        # H443: idempotent; a hub that stopped before the first call is caught up here.
        await _inherit_standing(orch, source, replay)
        return replay
    async with orch.turn_lease(source) as acquired:
        if not acquired:
            raise ContinuationRefused("source_busy")
        from .after_turn import settled

        await settled(orch, source)         # H426: the copy starts from what is on disk
        # H443: the copy's standing is recorded before the copy exists, so a hub that stops
        # in between never leaves an unclean conversation's copy reading as unproven. A
        # reason for a copy that was then refused names no conversation.
        child_id = child_id or "session_" + uuid.uuid4().hex
        planning = False
        if is_valid_session_id(child_id) and child_id != source and not _session_exists(orch, child_id):
            await _inherit_standing(orch, source, {"session_id": child_id})
            planning = await _stay_read_only(source, child_id)
        created = None
        try:
            async with orch.memory._lock, orch.memory.conversation._lock:
                clock = orch.checkpoints.clock_snapshot(source)
                if clock is None:
                    raise ContinuationRefused("source_clock_unavailable")
                try:
                    turns = _load_locked(orch, source)
                    carried = _carried(turns)
                    # No await from captured history through the one SQLite activation
                    # commit. Cancellation/response loss after commit resolves by request ID.
                    created = store.create(source, request, carried, clock, child_id=child_id)
                except ForeignHistoryRefused as exc:
                    raise ContinuationRefused(exc.reason, exc.status) from exc
        finally:
            if planning and (created is None or created.get("session_id") != child_id):
                from .kernel import plan_mode

                with contextlib.suppress(OSError):              # it names no conversation
                    plan_mode.default_store().exit(child_id, owner=True, by="continuation")
        from .session_transcript import whole_history

        # H640: what stays behind, the messages the source no longer loads included.
        whole, _first = await asyncio.to_thread(whole_history, orch, source, clock.instance_id, turns)
    if len(carried) < len(whole):
        created = {**created, "earlier_turns": len(whole) - len(carried)}
    await _inherit_standing(orch, source, created)
    if isinstance(created, dict) and created.get("session_id"):
        from .session_runtime import carry_choices

        carry_choices(source, created["session_id"], keep=True, once=False)   # H076
        from .worktrees import move_session_tree, note_saved

        # H474: the work goes on there. An editor's copy has a folder of its own, and the original stays in use.
        if not editors_copy and await asyncio.to_thread(move_session_tree, source, created["session_id"]):
            await asyncio.to_thread(note_saved, orch.checkpoints, created["session_id"])
    return created


async def _stay_read_only(source, child_id):
    """H543: a copy is no way out of plan mode. Written before the copy exists, as its standing
    is; True when the copy is read-only because its source is."""
    from .kernel import plan_mode

    try:
        return await asyncio.to_thread(plan_mode.default_store().carry, source, child_id)
    except OSError:
        raise ContinuationRefused("plan_mode_unavailable", 503) from None


def _session_exists(orch, sid):
    """Whether *sid* already names a conversation (then the create below refuses it, and
    its own standing must not change)."""
    conn = getattr(orch.checkpoints, "_conn", None)
    if conn is None:
        return False
    with reading(orch.checkpoints) as conn:
        return identity(conn, sid) is not None


async def _inherit_standing(orch, source, created):
    """H443: the continuation stands as its source does (a known-unclean source's reason
    is recorded for it) before its seed is ever loaded or searchable."""
    inherit = getattr(orch, "inherit_conversation_standing", None)
    child = created.get("session_id") if isinstance(created, dict) else None
    if callable(inherit) and child:
        await inherit(source, child)


CONTINUATION_REFUSED_REPLY = (
    "I stopped this turn because this continued conversation could not be safely restored."
)


async def prepare_continuation_turn(orch, sid):
    """Guard continued sessions at the common entry, including restored defaults."""
    manager = getattr(orch, "checkpoints", None)
    if manager is None or getattr(manager, "_conn", None) is None:
        return
    from .foreign_history import status_locked

    with reading(manager) as conn:
        continued = conn.execute(
            "SELECT 1 FROM session_continuations WHERE session_id=?", (sid,)
        ).fetchone()
        foreign = status_locked(conn, sid).tainted
    if continued is not None or foreign:
        await prepare_session(orch, sid)
