"""Reviewed, offline text-conversation transfer from a Hermes database copy."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from agents.core.checkpoint import CheckpointManager
from agents.core.foreign_history import ForeignHistoryRefused
from agents.core.session_import import import_turns, undo_untouched_import

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_SOURCE_LIMIT = 128 * 1024 * 1024
_PAGE_SIZE = 50
_REQUIRED = {
    "sessions": {"id", "started_at", "title", "hidden"},
    "messages": {"id", "session_id", "role", "content", "timestamp", "active", "tool_calls", "tool_call_id",
                 "display_kind", "display_metadata", "_compressed_summary"},
}


def _roots(source: Path, destination: Path) -> tuple[Path, Path]:
    from scripts.nerva_import import _preview_root

    source, destination = _preview_root(source), _preview_root(destination)
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError("source and destination must be separate local directories")
    return source, destination


def _database(source: Path) -> tuple[sqlite3.Connection, str]:
    from scripts.nerva_import import _plain_file, _plain_kind, _preview_bytes

    if _plain_file(source, "state.db", max_bytes=_SOURCE_LIMIT) != "file":
        raise ValueError("offline Hermes state.db is missing or unsupported")
    if any(_plain_kind(source / f"state.db{suffix}") != "missing"
           for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("offline Hermes database has a journal; use a complete SQLite backup")
    raw = _preview_bytes(source, "state.db", _SOURCE_LIMIT)
    digest = hashlib.sha256(raw).hexdigest()
    if raw.startswith(b"SQLite format 3\0") and raw[18:20] == b"\x02\x02":
        raw[18:20] = b"\x01\x01"
    db = sqlite3.connect(":memory:")
    try:
        db.deserialize(raw)
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        for table, columns in _REQUIRED.items():
            row = _fetch(db, "SELECT type FROM sqlite_master WHERE name=?", (table,))
            if row != [("table",)] or not columns <= {r[1] for r in _fetch(db, f"PRAGMA table_info({table})")}:
                raise ValueError("unsupported Hermes conversation schema")
        return db, digest
    except (sqlite3.Error, ValueError):
        db.close()
        raise ValueError("unsupported Hermes conversation database") from None


def _fetch(db: sqlite3.Connection, query: str, values: tuple = ()) -> list[tuple]:
    deadline = time.monotonic() + 10
    db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 10000)
    try:
        return db.execute(query, values).fetchall()
    finally:
        db.set_progress_handler(None, 0)


def _token(destination: Path, digest: str, scope: str) -> str:
    return hashlib.sha256((str(destination) + "\0" + digest + "\0" + scope).encode("utf-8")).hexdigest()


def _selected_scope(external_ids: list[str]) -> str:
    return "selected:" + ",".join(sorted(external_ids))


def _page_ids(db: sqlite3.Connection, page: int) -> list[tuple]:
    return _fetch(db, "SELECT id,started_at,title FROM sessions WHERE hidden=0 "
                  "ORDER BY started_at DESC,id DESC LIMIT ? OFFSET ?",
                  (_PAGE_SIZE, (page - 1) * _PAGE_SIZE))


def _import_rows(destination: Path, query: str, values: tuple = ()) -> list[tuple]:
    from scripts.nerva_import import _plain_kind

    path = destination / "checkpoints" / "checkpoints.db"
    if _plain_kind(destination / "checkpoints") == "missing":
        return []
    if (_plain_kind(destination / "checkpoints") != "dir" or
            _plain_kind(path) not in {"missing", "file"}):
        raise ValueError("destination checkpoint path is unsupported")
    if any(_plain_kind(Path(str(path) + suffix)) not in {"missing", "file"}
           for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("destination checkpoint journal path is unsupported")
    if not path.exists():
        return []
    try:
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            return db.execute(query, values).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table: session_imports" in str(exc):
            return []
        raise ValueError("destination import records unavailable") from exc
    except sqlite3.Error as exc:
        raise ValueError("destination import records unavailable") from exc


def receipts(destination: Path, *, page: int = 1) -> dict:
    """Recover committed imports without opening the source or reading chat text."""
    from scripts.nerva_import import _preview_root

    if type(page) is not int or not 1 <= page <= 100000:
        raise ValueError("choose a valid receipt page")
    rows = _import_rows(
        _preview_root(destination),
        "SELECT i.external_id,i.session_id,i.content_sha256 FROM session_imports i "
        "JOIN sessions s ON s.id=i.session_id AND s.instance_id=i.instance_id "
        "WHERE i.source='hermes' AND i.kind='imported' "
        "ORDER BY i.created_at DESC,i.session_id LIMIT ? OFFSET ?",
        (_PAGE_SIZE + 1, (page - 1) * _PAGE_SIZE),
    )
    items = []
    for external, sid, digest in rows[:_PAGE_SIZE]:
        if (not all(isinstance(v, str) for v in (external, sid, digest))
                or not _ID.fullmatch(external) or not re.fullmatch(r"session_[0-9a-f]{32}", sid)
                or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ValueError("invalid stored Hermes receipt")
        items.append({"external_id": external, "session_id": sid, "content_sha256": digest})
    return {"mode": "receipts", "page": page, "sessions": items, "truncated": len(rows) > _PAGE_SIZE}


def _existing(destination: Path, external_id: str, turns: list[dict]) -> str | None:
    from agents.core.session_import import _canonical

    digest = hashlib.sha256(_canonical("hermes", turns).encode()).hexdigest()
    rows = _import_rows(destination, "SELECT content_sha256 FROM session_imports "
                        "WHERE source='hermes' AND external_id=?", (external_id,))
    if not rows:
        return None
    return "already_imported" if any(row[0] == digest for row in rows) else "changed_source_conflict"


def _visible_text(content: str, metadata: str | None) -> bool:
    # Summary carriers can mix user text and private model context. Omit the entire row.
    if any(marker in content for marker in (
        "\x00", "[CONTEXT COMPACTION", "[CONTEXT SUMMARY]", "[END OF PRIOR CONTEXT",
        "--- END OF CONTEXT SUMMARY",
    )):
        return False
    if metadata is None:
        return True
    try:
        flags = json.loads(metadata)
    except (ValueError, TypeError, RecursionError):
        return False
    return isinstance(flags, dict) and not flags.get("model_only")


def _turns(db: sqlite3.Connection, external_id: str) -> tuple[list[dict], dict]:
    from agents.core.security.scanner import SecretScanner

    scanner = SecretScanner()
    turns: list[dict] = []
    omitted = redacted = stripped = 0
    rows = _fetch(db,
        "SELECT role,content,timestamp,tool_calls,tool_call_id,display_kind,display_metadata,"
        "_compressed_summary FROM messages "
        "WHERE session_id=? AND active=1 ORDER BY id LIMIT 2001", (external_id,)
    )
    if len(rows) > 2000:
        raise ValueError("over_2000_source_rows")
    for role, content, stamp, calls, call_id, kind, metadata, summary in rows:
        if (role not in {"user", "assistant"} or not isinstance(content, str)
                or kind not in (None, "") or summary != 0
                or not content.strip() or not _visible_text(content, metadata)
                or not isinstance(stamp, (int, float)) or not 0 <= stamp <= 253402300799):
            omitted += 1
            continue
        if len(turns) >= 100:
            raise ValueError("over_100_text_turns")
        cleaned = scanner.redact(content)
        redacted += cleaned != content
        if len(cleaned) > 32768:
            raise ValueError("oversized_text_turn")
        turns.append({"role": role, "content": cleaned,
                      "timestamp": datetime.fromtimestamp(stamp, UTC).isoformat()})
        stripped += bool(call_id or calls not in (None, "", "[]", "null"))
    if not turns:
        raise ValueError("no_text_turns")
    return turns, {"omitted_rows": omitted, "rows_with_tool_metadata_removed": stripped,
                   "redacted_turns": redacted}


def review(source: Path, destination: Path, *, page: int = 1,
           external_ids: list[str] | None = None) -> dict:
    from agents.core.security.scanner import SecretScanner

    source, destination = _roots(source, destination)
    external_ids = external_ids or []
    if (type(page) is not int or page < 1 or page > 100000 or len(external_ids) > _PAGE_SIZE
            or len(external_ids) != len(set(external_ids))
            or any(not _ID.fullmatch(sid) for sid in external_ids)
            or (external_ids and page != 1)):
        raise ValueError("choose a valid page or up to 50 distinct session IDs")
    db, digest = _database(source)
    with contextlib.closing(db):
        try:
            total = _fetch(db, "SELECT COUNT(*) FROM sessions WHERE hidden=0")[0][0]
            if not external_ids and total and page > (total + _PAGE_SIZE - 1) // _PAGE_SIZE:
                raise ValueError("review page is outside available conversations")
            if external_ids:
                rows = [_fetch(db, "SELECT id,started_at,title FROM sessions WHERE hidden=0 AND id=?", (sid,))
                        for sid in external_ids]
                if any(not found for found in rows):
                    raise ValueError("selected Hermes session is absent")
                rows = [found[0] for found in rows]
                scope = _selected_scope(external_ids)
            else:
                rows = _page_ids(db, page)
                scope = f"page:{page}"
        except sqlite3.Error as exc:
            raise ValueError("Hermes conversation query unavailable") from exc
        items = []
        scanner = SecretScanner()
        for external_id, started, title in rows:
            if not isinstance(external_id, str) or not _ID.fullmatch(external_id):
                items.append({"status": "unsupported", "reason": "invalid_session_id"})
                continue
            try:
                turns, detail = _turns(db, external_id)
                conflict = _existing(destination, external_id, turns)
                safe_title = (re.sub(r"[\x00-\x1f\x7f]", " ", scanner.redact(title))[:100]
                              if isinstance(title, str) and len(title) <= 1000 else None)
                started_at = (datetime.fromtimestamp(started, UTC).isoformat()
                              if isinstance(started, (int, float)) and 0 <= started <= 253402300799 else None)
                items.append({"id": external_id, "status": "conflict" if conflict == "changed_source_conflict"
                              else "selectable", "title": safe_title, "started_at": started_at,
                              "conflict": conflict, "text_turns": len(turns), **detail})
            except sqlite3.Error:
                items.append({"id": external_id, "status": "unsupported", "reason": "source_query_failed"})
            except ValueError as exc:
                items.append({"id": external_id, "status": "unsupported", "reason": str(exc)})
    counts = {name: sum(item["status"] == name for item in items)
              for name in ("selectable", "unsupported", "conflict")}
    counts["already_imported"] = sum(item.get("conflict") == "already_imported" for item in items)
    return {"mode": "review", "review_sha256": _token(destination, digest, scope),
            "scope": "selected" if external_ids else "page", "page": None if external_ids else page,
            "page_size": _PAGE_SIZE, "total_sessions": total, "total_pages": (total + _PAGE_SIZE - 1) // _PAGE_SIZE,
            "shown": len(items), "counts": counts, "sessions": items,
            "truncated": not external_ids and total > page * _PAGE_SIZE,
            "credentials_transferred": 0, "grants_transferred": 0, "jobs_transferred": 0}


@contextlib.contextmanager
def _destination(destination: Path):
    from agents.core import backup, install_identity
    from scripts.nerva_import import _plain_kind

    for relative in ("hub.lock", "checkpoints", "checkpoints/checkpoints.db",
                     "checkpoints/checkpoints.db-wal", "checkpoints/checkpoints.db-shm",
                     "checkpoints/checkpoints.db-journal"):
        kind = _plain_kind(destination / relative)
        if kind not in {"missing", "file" if "." in Path(relative).name else "dir"}:
            raise ValueError("destination contains linked or unsupported checkpoint paths")
    if install_identity.holds_hub_lock() or backup.runtime_running_elsewhere(destination):
        raise ValueError("destination profile is active")
    try:
        install_identity.acquire_hub_lock(destination)
        if backup.runtime_running_elsewhere(destination):
            raise ValueError("destination profile is active")
        (destination / "checkpoints").mkdir(exist_ok=True)
        cp = CheckpointManager(str(destination / "checkpoints" / "checkpoints.db"))
        cp.initialize()
        try:
            yield cp
        finally:
            cp.close()
    except install_identity.HubAlreadyRunning as exc:
        raise ValueError("destination profile is active") from exc
    finally:
        install_identity.release_hub_lock()


def apply(source: Path, destination: Path, external_ids: list[str], confirm_sha256: str,
          *, page: int = 1) -> dict:
    source, destination = _roots(source, destination)
    if (not external_ids or len(external_ids) > _PAGE_SIZE or len(set(external_ids)) != len(external_ids)
            or any(not _ID.fullmatch(sid) for sid in external_ids)
            or type(page) is not int or not 1 <= page <= 100000):
        raise ValueError("choose distinct reviewed session IDs")
    db, digest = _database(source)
    with contextlib.closing(db):
        try:
            page_ids = {row[0] for row in _page_ids(db, page)}
        except sqlite3.Error as exc:
            raise ValueError("Hermes conversation query unavailable") from exc
        page_review = (confirm_sha256 == _token(destination, digest, f"page:{page}")
                       and set(external_ids) <= page_ids)
        selected_review = confirm_sha256 == _token(destination, digest, _selected_scope(external_ids))
        if not (page_review or selected_review):
            raise ValueError("review changed, selected IDs were not reviewed, or destination differs")
        prepared = []
        for external_id in external_ids:
            try:
                found = _fetch(db, "SELECT 1 FROM sessions WHERE hidden=0 AND id=?", (external_id,))
            except sqlite3.Error as exc:
                raise ValueError("Hermes conversation query unavailable") from exc
            if not found:
                raise ValueError("selected Hermes session is absent")
            try:
                turns, detail = _turns(db, external_id)
            except sqlite3.Error as exc:
                raise ValueError("Hermes conversation query unavailable") from exc
            prepared.append((external_id, turns, detail))
    results = []
    with _destination(destination) as cp:
        with cp._lock:
            for external_id, turns, _ in prepared:
                from agents.core.session_import import _canonical

                content_digest = hashlib.sha256(_canonical("hermes", turns).encode()).hexdigest()
                prior = cp._conn.execute("SELECT content_sha256 FROM session_imports "
                                         "WHERE source='hermes' AND external_id=?", (external_id,)).fetchall()
                if prior and not any(row[0] == content_digest for row in prior):
                    raise ValueError("changed_source_conflict")
        for external_id, turns, detail in prepared:
            request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"hermes:{external_id}:{digest}"))
            try:
                receipt = import_turns(cp, source="hermes", external_id=external_id,
                                       turns=turns, request_id=request_id, source_sha256=digest)
            except ForeignHistoryRefused as exc:
                raise ValueError(f"import refused: {exc.reason}") from exc
            results.append({**receipt, **detail})
    return {"mode": "applied", "sessions": results, "source_sha256": digest}


def undo(destination: Path, session_id: str, content_sha256: str) -> dict:
    from scripts.nerva_import import _preview_root

    destination = _preview_root(destination)
    if not re.fullmatch(r"session_[0-9a-f]{32}", session_id) or not re.fullmatch(r"[0-9a-f]{64}", content_sha256):
        raise ValueError("choose an imported session ID and its content SHA-256")
    with _destination(destination) as cp:
        try:
            undone = undo_untouched_import(cp, session_id, "hermes", content_sha256, destination)
        except ForeignHistoryRefused as exc:
            raise ValueError(f"undo refused: {exc.reason}") from exc
    return {"mode": "undone", "session_id": session_id, "undone": undone}
