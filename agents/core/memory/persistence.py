"""
persistence.py — Memory persistence: saves/loads conversation history across restarts.
"""

import hashlib
import json
import logging
import os
import secrets
import threading
from contextlib import contextmanager, nullcontext
from pathlib import Path

from agents.core.paths import data_root
from agents.core.persistence import atomic_write_json
from agents.core.persistence.private_file import replace_file
from agents.core.security.log_redaction import scrub_record
from agents.core.security.store_scrub import scrub_stored_text
from agents.core.session_files import is_session_stem, looks_like_session_snapshot
from agents.core.validation import is_valid_session_id

from ..turn_notices import record_history_save_failure
from .persist_lane import LANE

# Resolved LAZILY, not at import. `MEMORY_DIR = data_root()` bound the repo's
# memory_logs/ before a caller could redirect JARVIS_HOME, so scripts/install_smoke.py
# — which DOES set JARVIS_HOME to a temp dir — still wrote its fixture session into the
# live store, and every later boot restored "install_smoke" as the owner's session
# (2026-07-27 QA finding). Same class, and same fix, as the autonomy.db leak in #723.
# `MEMORY_DIR = None` means "ask data_root() each time". It stays a module attribute
# because tests pin it directly (monkeypatch.setattr(persistence, "MEMORY_DIR", tmp)),
# and that seam is worth keeping — it is how the traversal tests get a sandbox.
MEMORY_DIR: Path | None = None


def memory_dir() -> Path:
    """Where session state lives, resolved NOW — honors an explicit MEMORY_DIR override
    first, then the current JARVIS_HOME. Public because callers legitimately need the
    path (tests, the KG writing beside a snapshot); read it through this, never through
    a value captured at import."""
    return MEMORY_DIR if MEMORY_DIR is not None else data_root()


_memory_dir = memory_dir   # internal alias, kept so use sites read tersely

logger = logging.getLogger("jarvis.persistence")


def _reindex(session_id: str) -> None:
    """H574 — bring the session-search index in step with *session_id*'s snapshot, which
    was just written or removed. Best effort: the snapshot is the record, and the index's
    own sync on the next search repairs anything this misses.

    Callers run it *after* releasing the snapshot and checkpoint locks: the index update
    is incremental (an append segments only the new turns) and skips a busy index after
    ``session_index.HOOK_TIMEOUT``, but it is never paid while other sessions' saves wait
    on ``checkpoint_mgr._lock``."""
    try:
        from agents.core.memory import session_index

        session_index.index_session(_memory_dir(), session_id)
    except Exception:   # noqa: BLE001 - an index miss must never fail a save
        logger.warning("session index update failed for one session", exc_info=True)


#: Beside a conversation's files while they are written as a copy of another one.
COPYING = ".copying"

#: Public name for the rewind path (``manager``), which reindexes once its commit landed.
reindex_session = _reindex


class RewindPersistenceError(RuntimeError):
    """A rewound session's JSON and durable head could not advance together."""

    def __init__(self, message: str, *, inconsistent: bool = False):
        super().__init__(message)
        self.inconsistent = inconsistent


class SnapshotRevisionConflict(RewindPersistenceError):
    """A stale writer must not replace a committed rewind head."""


@contextmanager
def session_snapshot_lock(session_id: str):
    """Serialize snapshot writers across processes, including strict rewinds."""
    if not is_valid_session_id(session_id):
        raise ValueError("invalid session identifier")
    _memory_dir().mkdir(parents=True, exist_ok=True)
    path = _memory_dir() / f"{session_id}.json.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"0")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if os.name == "nt":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def snapshot_digest(document: dict) -> str:
    return hashlib.sha256(json.dumps(document, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def lane_key(session_id: str) -> str:
    """The conversation's name on the save lane (H426): its snapshot file, resolved now."""
    return str(_memory_dir() / f"{session_id}.json")


def _on_its_way(session_id: str) -> dict | None:
    """H426: a copy of the snapshot that is queued but not on disk yet, or None."""
    document = LANE.document(lane_key(session_id))
    return None if document is None else json.loads(json.dumps(document, ensure_ascii=False))


def snapshot_document(turns: list[dict], session_id: str, instance_id: str | None, revision: int | None) -> dict:
    return {"session_id": session_id, "turns": turns,
            **({"instance_id": instance_id} if instance_id else {}),
            **({"revision": revision} if revision is not None else {})}


def read_snapshot_for_rewind(session_id: str) -> tuple[dict, str]:
    """Read an existing valid snapshot; caller supplies higher-level instance checks."""
    waiting = _on_its_way(session_id)
    if waiting is not None:
        return waiting, snapshot_digest(waiting)
    with session_snapshot_lock(session_id):
        path = _memory_dir() / f"{session_id}.json"
        with path.open("r", encoding="utf-8") as stream:
            document = json.load(stream)
        if (type(document) is not dict or document.get("session_id") != session_id
                or type(document.get("turns")) is not list
                or type(document.get("revision", 0)) is not int
                or document.get("revision", 0) < 0):
            raise ValueError("conversation snapshot is unavailable")
        return document, snapshot_digest(document)


def replace_memory_if_current(session_id: str, *, instance_id: str, revision: int,
                              digest: str, turns: list[dict],
                              already_locked: bool = False,
                              expected_missing: bool = False,
                              foreign_origin=None) -> tuple[dict | None, str]:
    """Strict durable compare-and-replace; errors never become a successful undo."""
    with nullcontext() if already_locked else session_snapshot_lock(session_id):
        path = _memory_dir() / f"{session_id}.json"
        if expected_missing:
            if path.exists():
                raise ValueError("conversation snapshot changed")
            current = None
        else:
            with path.open("r", encoding="utf-8") as stream:
                current = json.load(stream)
            if (type(current) is not dict or current.get("session_id") != session_id
                    or current.get("instance_id") != instance_id
                    or current.get("revision", 0) != revision
                    or snapshot_digest(current) != digest):
                raise ValueError("conversation snapshot changed")
        updated = {"session_id": session_id, "turns": turns,
                   "instance_id": instance_id, "revision": revision + 1,
                   "rewound": True}
        if foreign_origin is not None:
            marker = {"kind": foreign_origin.kind, "source": foreign_origin.source,
                      "instance_id": foreign_origin.instance_id}
            if current is not None and current.get("foreign_history") != marker:
                raise ValueError("foreign lineage changed")
            updated["foreign_history"] = marker
        atomic_write_json(path, updated)
        # Not reindexed here: this runs under the rewind's locks and its SQLite half may
        # still roll back. The rewind reindexes once it committed (manager.py).
        return current, snapshot_digest(updated)


def restore_memory_if_current(session_id: str, *, digest: str, previous: dict | None,
                              already_locked: bool = False) -> bool:
    """Best-effort rollback if the SQLite half of a rewind failed after JSON replace."""
    try:
        with nullcontext() if already_locked else session_snapshot_lock(session_id):
            path = _memory_dir() / f"{session_id}.json"
            with path.open("r", encoding="utf-8") as stream:
                current = json.load(stream)
            if snapshot_digest(current) != digest:
                return False
            if previous is None:
                path.unlink()
            else:
                atomic_write_json(path, previous)
            return True
    except Exception:
        return False


@contextmanager
def _staged(path: Path, payload: dict):
    """*payload* written and flushed beside *path*; yields the function that puts it in place."""
    stage = path.with_name(f".{path.stem}.{secrets.token_hex(8)}{path.suffix}")
    try:
        atomic_write_json(stage, payload)
        with stage.open("rb+") as stream:
            os.fsync(stream.fileno())
        yield lambda: replace_file(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def _publish_snapshot(path: Path, payload: dict, publish, session_id: str, *, instance_id: str | None,
                      revision: int | None, checkpoint_mgr, foreign_origin, after: int | None = None) -> bool:
    """Put a written snapshot in place, when nothing newer or undone is there: under the locks,
    and nothing slower than the checks. False, with nothing changed, when the conversation was
    rewound and *payload* does not say so. *after*: the revision a rewound conversation's file is
    known to be at, when the saves since then were refused (else the one before *revision*)."""
    rewound = payload.get("rewound") is True
    with (checkpoint_mgr._lock if checkpoint_mgr is not None else nullcontext()), session_snapshot_lock(session_id):
        conn = getattr(checkpoint_mgr, "_conn", None)
        if foreign_origin is not None:
            from ..foreign_history import status_locked
            if conn is None or status_locked(conn, session_id) != foreign_origin:
                raise ValueError("foreign lineage changed")
            # Mark the immutable seed non-recoverable before attempting a
            # newer snapshot. A crash can conservatively refuse this session;
            # it must never resurrect a seed that omits an acknowledged reply.
            changed = conn.execute(
                "UPDATE session_imports SET snapshot_required=1 "
                "WHERE session_id=? AND instance_id=?", (session_id, foreign_origin.instance_id),
            )
            if changed.rowcount != 1:
                raise ValueError("foreign receipt changed")
            conn.commit()
        try:
            head = (conn.execute(
                "SELECT instance_id,revision,snapshot_sha256 FROM session_history_rewinds "
                "WHERE session_id=?", (session_id,),
            ).fetchone() if conn is not None else None)
        except Exception as exc:
            if rewound:
                raise RewindPersistenceError("conversation rewind head unavailable") from exc
            raise
        current = None
        if path.exists():
            try:
                with path.open("r", encoding="utf-8") as stream:
                    current = json.load(stream)
            except (OSError, ValueError, TypeError) as exc:
                if head is not None or rewound:
                    raise RewindPersistenceError("conversation rewind snapshot unavailable") from exc
                raise
        if rewound or head is not None or (isinstance(current, dict) and current.get("rewound") is True):
            if conn is None or head is None:
                raise RewindPersistenceError("conversation rewind head unavailable")
            if not rewound:
                return False
            try:
                current_digest = snapshot_digest(current) if type(current) is dict else None
            except (ValueError, TypeError) as exc:
                raise RewindPersistenceError("conversation rewind snapshot unavailable") from exc
            if (type(current) is not dict or current.get("session_id") != session_id
                    or current.get("rewound") is not True
                    or type(revision) is not int or type(current.get("revision")) is not int
                    or instance_id != head[0] or current.get("instance_id") != instance_id
                    or current["revision"] != head[1]
                    or current_digest != head[2]):
                raise SnapshotRevisionConflict("conversation changed after rewind")
            new_digest = snapshot_digest(payload)
            # Synchronous callers may re-save the exact durable head. This
            # is idempotent, never a way to replace history at the same revision.
            if revision == current["revision"] and new_digest == current_digest:
                return True
            if current["revision"] != (revision - 1 if after is None else after):
                raise SnapshotRevisionConflict("conversation changed after rewind")
            wrote = False
            try:
                conn.execute("BEGIN IMMEDIATE")
                publish()
                wrote = True
                changed = conn.execute(
                    "UPDATE session_history_rewinds SET revision=?,snapshot_sha256=? "
                    "WHERE session_id=? AND instance_id=? AND revision=? AND snapshot_sha256=?",
                    (revision, new_digest, session_id, instance_id, head[1], head[2]),
                )
                if changed.rowcount != 1:
                    raise SnapshotRevisionConflict("conversation rewind head changed")
                conn.commit()
            except Exception as exc:
                rollback_failed = False
                try:
                    conn.rollback()
                except Exception:
                    rollback_failed = True
                restored = not wrote or restore_memory_if_current(
                    session_id, digest=new_digest, previous=current, already_locked=True
                )
                if rollback_failed or not restored:
                    raise RewindPersistenceError(
                        "conversation rewind needs recovery", inconsistent=True
                    ) from exc
                if isinstance(exc, RewindPersistenceError):
                    raise
                raise RewindPersistenceError("conversation rewind not persisted") from exc
        else:
            publish()
    return True


def save_memory(session_id: str, turns: list[dict], *, instance_id: str | None = None,
                revision: int | None = None, checkpoint_mgr=None,
                require_rewind: bool = False, foreign_origin=None, after: int | None = None) -> bool:
    """Return true only when the full snapshot was saved; strict failures still raise."""
    # AUD-5: never let an id that isn't an inert identifier reach the path — a
    # second line of defense behind the router validation, so any internal caller
    # is protected too.
    if not is_valid_session_id(session_id):
        if foreign_origin is not None:
            raise ValueError("invalid foreign session identifier")
        logger.warning("refusing to save memory for invalid session_id")
        return False
    try:
        _memory_dir().mkdir(parents=True, exist_ok=True)
        path = _memory_dir() / f"{session_id}.json"
        payload = snapshot_document(turns, session_id, instance_id, revision)
        if foreign_origin is not None:
            payload["foreign_history"] = {"kind": foreign_origin.kind, "source": foreign_origin.source,
                                          "instance_id": foreign_origin.instance_id}
        # tmp+replace, not open(path, "w"): the truncate-then-stream form left a
        # half-written snapshot on disk whenever the dump raised (or the process
        # died) mid-turn, and load_memory() reads that as an empty conversation.
        # H426: the text goes to the disk before any lock is taken. The checkpoint store's
        # lock is one every conversation needs, so a slow disk must not be waited for under it.
        rewound = require_rewind
        while True:
            if rewound:
                payload["rewound"] = True
            with _staged(path, payload) as publish:
                if _publish_snapshot(path, payload, publish, session_id, instance_id=instance_id, revision=revision,
                                     checkpoint_mgr=checkpoint_mgr, foreign_origin=foreign_origin, after=after):
                    break
            rewound = True      # another process undid something here since: the file must say so
        # H574: after the locks are released, never under them.
        _reindex(session_id)
        logger.info(f"Memory saved: {path} ({len(turns)} turns)")
        return True
    except RewindPersistenceError as e:
        record_history_save_failure(e)
        raise
    except Exception as e:
        if require_rewind or foreign_origin is not None:
            record_history_save_failure(e)
            raise RewindPersistenceError("conversation rewind not persisted") from e
        logger.warning(f"Failed to save memory: {e}")
        record_history_save_failure(e)
        return False


def load_memory_snapshot(session_id: str, *, as_written: bool = False) -> dict:
    """*as_written*: only to compare with what was just saved. Masking a long chat takes a second."""
    if not is_valid_session_id(session_id):
        logger.warning("refusing to load memory for invalid session_id")
        return {}
    if not as_written and (waiting := _on_its_way(session_id)) is not None:
        return scrub_record(waiting)
    path = _memory_dir() / f"{session_id}.json"
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        logger.info(f"Memory loaded: {path} ({len(data.get('turns', []))} turns)")
        # H495: a conversation saved before its credentials were masked on the way in is masked on
        # the way out, so no screen and no model reads them. The journal beside it keeps its lines.
        if not isinstance(data, dict):
            return {}
        return data if as_written else scrub_record(data)
    except Exception as e:
        logger.warning(f"Failed to load memory: {e}")
        return {}


# ── a chat from before its credentials were masked (H495) ─────────────────────

#: Held while a line is added to a chat's append log, and while that log is put in place masked.
LOG_LOCK = threading.Lock()


def mask_earlier_chat(session_id: str, checkpoint_mgr=None) -> bool:
    """Write the files of one chat as they are read since: with each credential in them masked. Its
    snapshot, the messages it no longer keeps there, and its append log; then the search index follows.
    Whether one of them held any. A chat that is written to meanwhile is read again."""
    from agents.core.memory import earlier_turns

    if not is_valid_session_id(session_id):
        return False
    root = _memory_dir()
    found = any([_mask_lines(root / f"{session_id}.jsonl", LOG_LOCK),
                 _mask_lines(earlier_turns.path_for(root, session_id), session_snapshot_lock(session_id)),
                 _mask_snapshot(session_id, checkpoint_mgr)])
    if found:
        _reindex(session_id)
    return found


def _masked_line(line: str) -> str:
    try:
        value = json.loads(line)
    except ValueError:                  # cut short by a crash
        return scrub_stored_text(line)
    masked = scrub_record(value)
    return line if masked == value else json.dumps(masked, ensure_ascii=False)


def _mask_lines(path: Path, held) -> bool:
    from agents.core.security.earlier_text import rewrite

    if path.is_symlink() or not path.is_file():
        return False
    data = path.read_bytes()
    text = data.decode("utf-8", "replace")
    masked = "\n".join(_masked_line(line) if line.strip() else line for line in text.split("\n"))
    if masked == text:
        return False
    with held:
        before, now = path.stat(), path.read_bytes()
        if not now.startswith(data):
            return _changed_meanwhile()
        rewrite(path, masked + now[len(data):].decode("utf-8", "replace"), before=before)      # and what was added since
    return True


def _changed_meanwhile() -> bool:
    raise RuntimeError("the chat was written meanwhile")       # the next start looks at it again


def _mask_snapshot(session_id: str, checkpoint_mgr) -> bool:
    from agents.core.security.earlier_text import rewrite

    path = _memory_dir() / f"{session_id}.json"
    if path.is_symlink() or not path.is_file():
        return False
    data = path.read_bytes()
    document = json.loads(data)
    masked = scrub_record(document) if isinstance(document, dict) else document
    if masked == document:
        return False
    with (checkpoint_mgr._lock if checkpoint_mgr is not None else nullcontext()), session_snapshot_lock(session_id):
        before = path.stat()
        if path.read_bytes() != data:
            return _changed_meanwhile()
        conn = getattr(checkpoint_mgr, "_conn", None)
        digest, new = snapshot_digest(document), snapshot_digest(masked)
        head = conn is not None and conn.execute(
            "SELECT 1 FROM session_history_rewinds WHERE session_id=? AND snapshot_sha256=?", (session_id, digest)).fetchone()
        if document.get("rewound") is True and not head:
            return _changed_meanwhile()         # the file and its durable head do not agree: not for this to settle
        text = json.dumps(masked, ensure_ascii=False, indent=2)
        if not head:
            rewrite(path, text, before=before)
            return True
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE session_history_rewinds SET snapshot_sha256=? WHERE session_id=? AND snapshot_sha256=?",
                         (new, session_id, digest))
            rewrite(path, text, before=before)
            conn.commit()
        except Exception:
            conn.rollback()
            if path.read_bytes() != data:
                rewrite(path, data.decode("utf-8"), before=before)
            raise
    return True


def load_memory(session_id: str) -> list[dict]:
    return load_memory_snapshot(session_id).get("turns", [])


def list_sessions() -> list[str]:
    """Most-recent conversation sessions in the data root, newest first (max 5).

    The data root is shared with runtime state (`entities.json`, `decay.json`,
    `bitemporal_kg.json`, …), so a bare `*.json` glob does not identify sessions:
    `entities.json` is rewritten on any turn mentioning a proper noun and is
    therefore usually the newest `*.json` in the directory. Ranking it first made
    `ConversationMemory._load_latest_session()` "restore" a session that does not
    exist, silently dropping history across restarts on a default install — no
    flag involved. Candidates are now filtered by name and confirmed by payload
    shape (`agents.core.session_files`).
    """
    _memory_dir().mkdir(parents=True, exist_ok=True)
    sessions = []
    # Sort by nanosecond mtime (finer than float-seconds st_mtime) with the stem as
    # a deterministic tiebreak: when two sessions are written within one filesystem
    # mtime tick — common on Windows — a plain st_mtime sort ties them and the stable
    # sort keeps alphabetical (glob) order, restoring the OLDER session on restart.
    # On a tie, alphabetically-last wins, which matches "most recent" for both the
    # timestamp session names and sequentially-named ones.
    for f in sorted(
        _memory_dir().glob("*.json"),
        key=lambda p: (p.stat().st_mtime_ns, p.stem),
        reverse=True,
    ):
        sid = f.stem
        if sid in sessions or not is_session_stem(sid):
            continue
        if (f.parent / f"{sid}{COPYING}").exists():
            continue        # a copy that was never finished (``session_copy``): not a conversation yet
        # Confirm the payload before treating it as a session. Only reached for
        # name-plausible candidates, and the loop stops at 5, so this reads a
        # handful of small files at boot at most.
        if not looks_like_session_snapshot(f):
            continue
        sessions.append(sid)
        if len(sessions) == 5:
            break
    return sessions


def delete_memory(session_id: str):
    if not is_valid_session_id(session_id):
        logger.warning("refusing to delete memory for invalid session_id")
        return
    LANE.forget(lane_key(session_id))       # H426: a save still queued would bring it back
    path = _memory_dir() / f"{session_id}.json"
    if path.exists():
        path.unlink()
        logger.info(f"Memory deleted: {path}")
    from agents.core.memory import earlier_turns

    earlier_turns.path_for(_memory_dir(), session_id).unlink(missing_ok=True)   # H640
    _reindex(session_id)   # H574: its turns leave the search index with the snapshot
