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
from agents.core.foreign_history import ForeignHistoryRefused, status_locked
from agents.core.session_continuation import MAX_SEED_BYTES, MAX_TURNS
from agents.core.session_import import (
    _canonical,
    _metadata_digest,
    import_turns,
    undo_untouched_import,
)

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


def _token(destination: Path, digest: str, scope: str, project: str = "") -> str:
    # Older page reviews never offered split chats. Require a fresh review before
    # their previously unsupported IDs can authorize any writes.
    if project:
        scope += "\0project\0" + project
    return hashlib.sha256(("parts-v1\0" + str(destination) + "\0" + digest + "\0" + scope).encode()).hexdigest()


def _projects(destination: Path, *, include_hidden: bool = False,
              require_absent: str | None = None) -> dict[str, tuple[str, str]]:
    """Return display names and reviewed identities from this profile only."""
    from agents.core.workshop_studio import MAX_BOARDS, WorkshopStudioStore
    from scripts.nerva_import import _plain_kind, _preview_bytes

    folder = destination / "workshop_studio"
    if _plain_kind(folder) == "missing":
        return {}
    if _plain_kind(folder) != "dir":
        raise ValueError("unsupported Workshop directory")
    kind = _plain_kind(folder / "boards.json")
    if kind == "missing":
        return {}
    if kind != "file":
        raise ValueError("unsupported Workshop project file")
    try:
        boards = json.loads(_preview_bytes(destination, "workshop_studio/boards.json", _SOURCE_LIMIT))["boards"]
        if not isinstance(boards, list) or len(boards) > MAX_BOARDS:
            raise ValueError
        result = {}
        for board in boards:
            if not include_hidden and WorkshopStudioStore._is_pristine_starter(board):
                continue
            ident, title = board["id"], board["title"]
            if not _ID.fullmatch(ident) or ident in result or not isinstance(title, str) or not title.strip():
                raise ValueError
            # Editing a card does not redirect an import. Renaming or replacing
            # the selected board does require a new review, even for long titles.
            identity = json.dumps([ident, title, board.get("created_at")], allow_nan=False)
            result[ident] = (_safe_title(title) or "Workshop project", identity)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise ValueError("cannot read destination Workshop projects") from exc
    if require_absent is not None and any(b["id"] == require_absent for b in boards):
        raise ValueError("original project still exists")
    return result


def _project_choices(destination, digest, scope, projects):
    return [{"id": ident, "title": title, "review_sha256": _token(destination, digest, scope, identity)}
            for ident, (title, identity) in projects.items()]


def _project_identity(destination: Path, project_id: str | None) -> str:
    if project_id is None:
        return ""
    if not isinstance(project_id, str) or not _ID.fullmatch(project_id):
        raise ValueError("invalid project ID")
    selected = _projects(destination).get(project_id)
    if selected is None:
        raise ValueError("destination project unavailable; review again")
    return selected[1]


def _stored_project(raw: str) -> str | None:
    try:
        project = json.loads(raw).get("project_id")
        if project is None or _ID.fullmatch(project):
            return project
    except (AttributeError, TypeError, ValueError, RecursionError):
        pass
    raise ValueError("invalid destination conversation metadata")


def _selected_scope(external_ids: list[str]) -> str:
    return "selected:" + ",".join(sorted(external_ids))


def _page_ids(db: sqlite3.Connection, page: int) -> list[tuple]:
    return _fetch(db, "SELECT id,started_at,title FROM sessions WHERE hidden=0 "
                  "ORDER BY started_at DESC,id DESC LIMIT ? OFFSET ?",
                  (_PAGE_SIZE, (page - 1) * _PAGE_SIZE))


def _checkpoint_path(destination: Path) -> Path:
    from scripts.nerva_import import _plain_kind

    path = destination / "checkpoints" / "checkpoints.db"
    if (_plain_kind(destination / "checkpoints") not in {"missing", "dir"} or
            _plain_kind(path) not in {"missing", "file"}):
        raise ValueError("destination checkpoint path is unsupported")
    if any(_plain_kind(Path(str(path) + suffix)) not in {"missing", "file"}
           for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("destination checkpoint journal path is unsupported")
    return path


def _import_rows(destination: Path, query: str, values: tuple = ()) -> list[tuple]:
    path = _checkpoint_path(destination)
    if not path.exists():
        return []
    try:
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            # Review and receipt recovery must also work on pre-upgrade copies
            # without migrating or writing the destination.
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hermes_import_parts'").fetchone():
                query = ("WITH hermes_import_parts(session_id,group_sha256,part,parts) AS "
                         "(SELECT NULL,NULL,NULL,NULL WHERE 0) " + query)
            return db.execute(query, values).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table: session_imports" in str(exc):
            return []
        raise ValueError("destination import records unavailable") from exc
    except sqlite3.Error as exc:
        raise ValueError("destination import records unavailable") from exc


def receipts(destination: Path, *, page: int = 1, with_projects: bool = False) -> dict:
    """Recover committed imports without opening the source or reading chat text."""
    from scripts.nerva_import import _preview_root

    if type(page) is not int or not 1 <= page <= 100000:
        raise ValueError("choose a valid receipt page")
    destination = _preview_root(destination)
    projects = _projects(destination, include_hidden=True) if with_projects else None
    rows = _import_rows(
        destination,
        "SELECT i.external_id,i.session_id,i.content_sha256,p.part,p.parts,s.metadata FROM session_imports i "
        "JOIN sessions s ON s.id=i.session_id AND s.instance_id=i.instance_id "
        "LEFT JOIN hermes_import_parts p ON p.session_id=i.session_id "
        "WHERE i.source='hermes' AND i.kind='imported' "
        "ORDER BY i.created_at DESC,i.session_id LIMIT ? OFFSET ?",
        (_PAGE_SIZE + 1, (page - 1) * _PAGE_SIZE),
    )
    items = []
    for external, sid, digest, part, parts, metadata in rows[:_PAGE_SIZE]:
        if (not all(isinstance(v, str) for v in (external, sid, digest))
                or not _ID.fullmatch(external) or not re.fullmatch(r"session_[0-9a-f]{32}", sid)
                or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ValueError("invalid stored Hermes receipt")
        items.append({"external_id": external, "session_id": sid, "content_sha256": digest})
        if project := _stored_project(metadata):
            items[-1]["project_id"] = project
            if projects is not None:
                items[-1]["project_missing"] = project not in projects
        if parts and parts > 1:
            items[-1].update(part=part, parts=parts)
    return {"mode": "receipts", "page": page, "sessions": items, "truncated": len(rows) > _PAGE_SIZE}


_PRIOR = (
    "SELECT i.content_sha256,p.group_sha256,coalesce(p.part,1),coalesce(p.parts,1),s.metadata FROM session_imports i "
    "LEFT JOIN sessions s ON s.id=i.session_id AND s.instance_id=i.instance_id "
    "LEFT JOIN hermes_import_parts p ON p.session_id=i.session_id "
    "WHERE i.source='hermes' AND i.kind='imported' AND i.external_id=?"
)


def _parts(turns: list[dict]) -> tuple[list[list[dict]], list[tuple]]:
    """Partition on complete messages, measuring the actual UTF-8 native seed.

    Each unit includes both array brackets. Appending another unit
    replaces those two bytes with one comma. Keep the final native validation.
    """
    chunks: list[list[dict]] = [[]]
    size = 2
    try:
        index = 0
        while index < len(turns):
            # Keep a question with its answer across count and byte boundaries.
            pair = (turns[index]["role"] == "user" and index + 1 < len(turns)
                    and turns[index + 1]["role"] == "assistant")
            unit = turns[index:index + (2 if pair else 1)]
            index += len(unit)
            length = len(_canonical("hermes", unit).encode()) - 2
            separator = int(bool(chunks[-1]))
            if len(chunks[-1]) + len(unit) > MAX_TURNS or size + length + separator > MAX_SEED_BYTES:
                chunks.append([])
                size = 2
                separator = 0
            size += length + separator
            chunks[-1].extend(unit)
        hashes = [hashlib.sha256(_canonical("hermes", chunk).encode()).hexdigest() for chunk in chunks]
    except ForeignHistoryRefused as exc:
        raise ValueError("invalid_text_turn") from exc
    if len(chunks) == 1:
        return chunks, [(hashes[0], None, 1, 1)]
    group = hashlib.sha256(json.dumps(hashes).encode()).hexdigest()
    return chunks, [(digest, group, i, len(chunks)) for i, digest in enumerate(hashes, 1)]


def _existing(rows: list[tuple], expected: list[tuple]) -> tuple[str | None, int, str | None]:
    found = {row[:-1] for row in rows}
    if len(found) != len(rows) or not found.issubset(expected):
        return "changed_source_conflict", 0, None
    projects = {_stored_project(row[-1]) for row in rows}
    if len(projects) > 1:
        return "project_conflict", len(found), None
    return ("already_imported" if len(found) == len(expected) else None), len(found), next(iter(projects), None)


def _safe_title(title) -> str | None:
    from agents.core.security.scanner import SecretScanner

    return (re.sub(r"[\x00-\x1f\x7f]", " ", SecretScanner().redact(title))[:100]
            if isinstance(title, str) and len(title) <= 1000 else None)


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
           external_ids: list[str] | None = None, with_projects: bool = False) -> dict:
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
        for external_id, started, title in rows:
            if not isinstance(external_id, str) or not _ID.fullmatch(external_id):
                items.append({"status": "unsupported", "reason": "invalid_session_id"})
                continue
            try:
                turns, detail = _turns(db, external_id)
                safe_title = _safe_title(title)
                _, expected = _parts(turns)
                conflict, imported, project = _existing(_import_rows(destination, _PRIOR, (external_id,)), expected)
                started_at = (datetime.fromtimestamp(started, UTC).isoformat()
                              if isinstance(started, (int, float)) and 0 <= started <= 253402300799 else None)
                items.append({"id": external_id, "status": "conflict" if conflict in {"changed_source_conflict", "project_conflict"}
                              else "selectable", "title": safe_title, "started_at": started_at,
                              "conflict": conflict, "text_turns": len(turns),
                              "parts": len(expected), "imported_parts": imported, **detail})
                if imported:
                    items[-1]["existing_project_id"] = project
            except sqlite3.Error:
                items.append({"id": external_id, "status": "unsupported", "reason": "source_query_failed"})
            except ValueError as exc:
                items.append({"id": external_id, "status": "unsupported", "reason": str(exc)})
    counts = {name: sum(item["status"] == name for item in items)
              for name in ("selectable", "unsupported", "conflict")}
    counts["already_imported"] = sum(item.get("conflict") == "already_imported" for item in items)
    report = {"mode": "review", "review_sha256": _token(destination, digest, scope),
            "scope": "selected" if external_ids else "page", "page": None if external_ids else page,
            "page_size": _PAGE_SIZE, "total_sessions": total, "total_pages": (total + _PAGE_SIZE - 1) // _PAGE_SIZE,
            "shown": len(items), "counts": counts, "sessions": items,
            "truncated": not external_ids and total > page * _PAGE_SIZE,
            "credentials_transferred": 0, "grants_transferred": 0, "jobs_transferred": 0}
    if with_projects:
        report["projects"] = _project_choices(destination, digest, scope, _projects(destination))
    return report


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
          *, page: int = 1, project_id: str | None = None) -> dict:
    from agents.core.session_titles import MAX_HUMAN_TITLE_CHARS, human_title, with_suffix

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
        project = _project_identity(destination, project_id)
        page_review = (confirm_sha256 == _token(destination, digest, f"page:{page}", project)
                       and set(external_ids) <= page_ids)
        selected_review = confirm_sha256 == _token(destination, digest, _selected_scope(external_ids), project)
        if not (page_review or selected_review):
            raise ValueError("review changed, selected IDs were not reviewed, or destination differs")
        prepared = []
        for external_id in external_ids:
            try:
                found = _fetch(db, "SELECT title FROM sessions WHERE hidden=0 AND id=?", (external_id,))
            except sqlite3.Error as exc:
                raise ValueError("Hermes conversation query unavailable") from exc
            if not found:
                raise ValueError("selected Hermes session is absent")
            try:
                turns, detail = _turns(db, external_id)
            except sqlite3.Error as exc:
                raise ValueError("Hermes conversation query unavailable") from exc
            title = _safe_title(found[0][0])
            chunks, expected = _parts(turns)
            prepared.append((external_id, chunks, expected, title, detail))
    results = []
    with _destination(destination) as cp:
        with cp._lock:
            for external_id, _, expected, _, _detail in prepared:
                prior = cp._conn.execute(_PRIOR, (external_id,)).fetchall()
                conflict, imported, existing_project = _existing(prior, expected)
                if conflict in {"changed_source_conflict", "project_conflict"}:
                    raise ValueError(conflict)
                if imported and existing_project != project_id:
                    raise ValueError("project_conflict: existing parts must stay in the same project")
        for external_id, chunks, expected, title, detail in prepared:
            for turns, (_, group, part, total) in zip(chunks, expected, strict=True):
                identity = f"hermes:{external_id}:{digest}"
                part_info = None
                if group:
                    identity = f"hermes:{external_id}:{group}:{part}"
                if group or human_title(title):
                    prefix = f"Hermes {part}/{total}" if group else "Hermes"
                    name = with_suffix(f"{prefix} · {human_title(title) or 'Conversation'}",
                                       "", MAX_HUMAN_TITLE_CHARS)
                    part_info = (group, part, total, name)
                try:
                    if _project_identity(destination, project_id) != project:
                        raise ValueError("destination project changed; review again")
                    receipt = import_turns(cp, source="hermes", external_id=external_id, turns=turns,
                                           request_id=str(uuid.uuid5(uuid.NAMESPACE_URL, identity)),
                                           source_sha256=digest, hermes_part=part_info, hermes_project=project_id)
                except ForeignHistoryRefused as exc:
                    raise ValueError(f"import refused: {exc.reason}") from exc
                if group:
                    receipt.update(part=part, parts=total)
                # Omission and redaction counts describe the whole source conversation.
                if part == 1:
                    receipt.update(detail)
                results.append(receipt)
    return {"mode": "applied", "sessions": results, "source_sha256": digest}


def _repair_plan(db: sqlite3.Connection, destination: Path, external: str):
    # Include derived sessions, even older continuations created without a project.
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    rows = cursor.execute(
        "SELECT i.session_id,i.instance_id,i.kind,i.content_sha256,s.metadata,"
        "p.group_sha256,p.part,p.parts,p.metadata_sha256,c.root_id,c.root_instance_id,"
        "c.parent_id,c.parent_instance_id,i.parent_id AS origin_parent FROM session_imports i "
        "LEFT JOIN sessions s ON s.id=i.session_id AND s.instance_id=i.instance_id "
        "LEFT JOIN hermes_import_parts p ON p.session_id=i.session_id "
        "LEFT JOIN session_continuations c ON c.session_id=i.session_id AND c.instance_id=i.instance_id "
        "WHERE i.source='hermes' AND i.external_id=? ORDER BY p.part IS NULL,p.part,i.session_id LIMIT 4001",
        (external,),
    ).fetchall()
    if not rows or len(rows) > 4000:
        raise ValueError("choose one imported Hermes conversation within the repair limit")
    missing = _stored_project(rows[0]["metadata"])
    if not missing:
        raise ValueError("conversation has no project to repair")
    projects = _projects(destination, require_absent=missing)
    roots = []
    children = []
    members = {row["session_id"]: row for row in rows}
    parts = set()
    for row in rows:
        sid, root, parent = row["session_id"], row["root_id"], row["parent_id"]
        if not _ID.fullmatch(sid) or status_locked(db, sid).source != "hermes":
            raise ValueError("invalid imported conversation")
        project = _stored_project(row["metadata"])
        if row["kind"] == "imported":
            if (not re.fullmatch(r"session_[0-9a-f]{32}", sid) or root is not None or not row["metadata_sha256"]
                    or row["group_sha256"] != rows[0]["group_sha256"] or row["parts"] != rows[0]["parts"]
                    or row["part"] in parts or project != missing):
                raise ValueError("inconsistent imported parts or projects")
            parts.add(row["part"])
            roots.append(sid)
        else:
            if (root not in members or members[root]["kind"] != "imported"
                    or members[root]["instance_id"] != row["root_instance_id"]
                    or parent != row["origin_parent"] or parent not in members
                    or members[parent]["instance_id"] != row["parent_instance_id"]
                    or project not in (None, missing)):
                raise ValueError("inconsistent continuation or project")
            children.append(sid)
    for child in children:
        seen = set()
        current = child
        root = members[child]["root_id"]
        while current != root:
            if current in seen or members[current]["root_id"] != root:
                raise ValueError("inconsistent continuation ancestry")
            seen.add(current)
            current = members[current]["parent_id"]
    if not roots or len(roots) > 2000 or len(children) > 2000:
        raise ValueError("unsupported repair group size")
    linked = db.execute(
        "SELECT c.session_id FROM session_continuations c JOIN session_imports i ON i.session_id=c.root_id "
        "WHERE i.source='hermes' AND i.kind='imported' AND i.external_id=? LIMIT 2001", (external,)
    )
    if {r[0] for r in linked} != set(children):
        raise ValueError("incomplete conversation lineage")
    digest = hashlib.sha256(json.dumps([tuple(row) for row in rows]).encode()).hexdigest()
    scope = "repair:" + external
    report = {"mode": "repair_review", "external_id": external, "missing_project_id": missing,
              "session_ids": roots, "continuation_ids": children,
              "review_sha256": _token(destination, digest, scope),
              "projects": _project_choices(destination, digest, scope, projects)}
    return report, rows, projects


def repair_project(destination: Path, external: str, confirm: str | None = None, *,
                   project_id: str | None = None, detach: bool = False) -> dict:
    """Review or repair a missing board without reopening the source or replacing history."""
    from scripts.nerva_import import _preview_root

    destination = _preview_root(destination)
    if not _ID.fullmatch(external):
        raise ValueError("choose one original Hermes ID")
    if confirm is None:
        if detach or project_id is not None:
            raise ValueError("review first without --project or --detach")
    elif detach == (project_id is not None):
        raise ValueError("confirm exactly one of --project or --detach")
    path = _checkpoint_path(destination)
    if not path.is_file():
        raise ValueError("no imported conversations in this profile")
    try:
        if confirm is None:
            with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("BEGIN")
                return _repair_plan(db, destination, external)[0]
        with _destination(destination) as cp, cp._lock, cp._conn as db:
            db.execute("BEGIN IMMEDIATE")
            report, rows, projects = _repair_plan(db, destination, external)
            expected = report["review_sha256"] if detach else next(
                (p["review_sha256"] for p in report["projects"] if p["id"] == project_id), None)
            if not expected or confirm != expected:
                raise ValueError("repair changed or destination differs; review again")
            identity = projects[project_id][1] if project_id else ""
            for row in rows:
                sid = row["session_id"]
                meta = json.loads(row["metadata"])
                unchanged = row["metadata_sha256"] == _metadata_digest(meta)
                if detach:
                    meta.pop("project_id", None)
                else:
                    meta["project_id"] = project_id
                if db.execute("UPDATE sessions SET metadata=? WHERE id=?", (json.dumps(meta), sid)).rowcount != 1:
                    raise ValueError("conversation update failed")
                # Never turn an edited conversation into an undoable fresh import.
                if unchanged:
                    updated = db.execute("UPDATE hermes_import_parts SET metadata_sha256=? WHERE session_id=?",
                                         (_metadata_digest(meta), sid))
                    if updated.rowcount != 1:
                        raise ValueError("import receipt update failed")
            current = _projects(destination, require_absent=report["missing_project_id"])
            if project_id and (project_id not in current or current[project_id][1] != identity):
                raise ValueError("project changed during repair; review again")
            return {"mode": "repaired", "external_id": external, "project_id": project_id,
                    "session_ids": report["session_ids"], "continuation_ids": report["continuation_ids"]}
    except (sqlite3.Error, ForeignHistoryRefused, TypeError, RecursionError) as exc:
        raise ValueError("destination repair unavailable; check the imported conversation") from exc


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
