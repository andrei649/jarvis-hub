"""Strict, owner-attested foreign conversation seed in one SQLite transaction."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import UTC, datetime

from .foreign_history import MARKER, SOURCES, ForeignHistoryRefused, status
from .session_continuation import seed_json


def _canonical(source: str, turns: list[dict]) -> str:
    if source not in SOURCES or not isinstance(turns, list) or not 0 < len(turns) <= 100:
        raise ForeignHistoryRefused("invalid_import", 422)
    prepared = []
    for value in turns:
        if not isinstance(value, dict) or value.get("role") not in {"user", "assistant"}:
            raise ForeignHistoryRefused("invalid_import", 422)
        content, timestamp = value.get("content"), value.get("timestamp")
        if not isinstance(content, str) or not 0 < len(content) <= 32768 or not isinstance(timestamp, str):
            raise ForeignHistoryRefused("invalid_import", 422)
        try:
            if datetime.fromisoformat(timestamp).tzinfo is None:
                raise ValueError
        except ValueError as exc:
            raise ForeignHistoryRefused("invalid_import", 422) from exc
        names = value.get("tools", [])
        if (not isinstance(names, list) or len(names) > 20
                or any(not isinstance(name, str) or not 0 < len(name) <= 64 for name in names)):
            raise ForeignHistoryRefused("invalid_import", 422)
        turn = {"role": value["role"], "content": content,
                "agent_id": None, "timestamp": timestamp, "token_count": len(content) // 4,
                "foreign_origin": source}
        if names:
            turn["tools"] = names
        prepared.append(turn)
    try:
        return seed_json(prepared)
    except Exception as exc:
        raise ForeignHistoryRefused("invalid_import", 422) from exc


def import_turns(checkpoints, *, source: str, external_id: str, turns: list[dict],
                 request_id: str, source_sha256: str | None = None,
                 hermes_part: tuple[str | None, int, int, str] | None = None,
                 hermes_project: str | None = None) -> dict:
    if source == "nerva":
        raise ForeignHistoryRefused("preview_required", 422)
    if hermes_project is not None:
        from .session_document import PROJECT_ID_RE

        if not isinstance(hermes_project, str) or not PROJECT_ID_RE.fullmatch(hermes_project):
            raise ForeignHistoryRefused("invalid_import", 422)
    if (hermes_part or hermes_project) and source != "hermes":
        raise ForeignHistoryRefused("invalid_import", 422)
    return _commit(checkpoints, source=source, external_id=external_id, request_id=request_id,
                   source_sha256=source_sha256, value=_canonical(source, turns), count=len(turns),
                   hermes_part=hermes_part, hermes_project=hermes_project)


def _metadata_digest(meta: dict) -> str:
    return hashlib.sha256(json.dumps(meta, sort_keys=True).encode()).hexdigest()


def undo_untouched_import(checkpoints, session_id: str, source: str, content_sha256: str,
                          destination_root) -> bool:
    """Remove only an unchanged seed; a resumed or edited conversation stays intact."""
    from pathlib import Path

    from .foreign_history import status_locked

    if source != "hermes" or (Path(destination_root) / f"{session_id}.json").exists():
        raise ForeignHistoryRefused("import_changed", 409)
    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        raise ForeignHistoryRefused()
    try:
        with checkpoints._lock, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT s.metadata,s.turn_count,s.ended_at,i.instance_id,i.content_sha256,i.seed_json,"
                "c.revision,c.compaction_sha256,c.birth_at,c.rebuilt_at "
                "FROM session_imports i JOIN sessions s ON s.id=i.session_id AND s.instance_id=i.instance_id "
                "JOIN session_clock c ON c.session_id=s.id AND c.instance_id=s.instance_id "
                "WHERE i.session_id=? AND i.source=?", (session_id, source),
            ).fetchone()
            if row is None:
                return False
            meta, count, ended, instance, digest, seed, revision, compacted, birth, rebuilt = row
            expected_meta = {MARKER: {"kind": "imported", "source": source, "instance_id": instance}}
            part = conn.execute("SELECT metadata_sha256 FROM hermes_import_parts WHERE session_id=?",
                                (session_id,)).fetchone()
            unchanged = (_metadata_digest(json.loads(meta)) == part[0] if part
                         else json.loads(meta) == expected_meta)
            if (digest != content_sha256 or not unchanged
                    or count != len(json.loads(seed)) or ended is not None
                    or revision != 0 or compacted or rebuilt != birth
                    or status_locked(conn, session_id).source != source
                    or any(conn.execute(query, (session_id,)).fetchone() for query in (
                        "SELECT 1 FROM checkpoints WHERE session_id=?",
                        "SELECT 1 FROM session_continuations WHERE session_id=?",
                        "SELECT 1 FROM session_continuations WHERE parent_id=?",
                        "SELECT 1 FROM session_continuations WHERE root_id=?",
                        "SELECT 1 FROM session_history_rewinds WHERE session_id=?",
                        "SELECT 1 FROM session_micro_views WHERE session_id=?",
                    ))):
                raise ForeignHistoryRefused("import_changed", 409)
            # Keep validation and deletion in the same write transaction. The native
            # delete commits it, zeros freed pages and requests WAL truncation.
            checkpoints._delete_session_rows_locked(session_id)
        return True
    except (sqlite3.Error, ValueError, TypeError) as exc:
        raise ForeignHistoryRefused("import_changed", 409) from exc


def _commit(checkpoints, *, source, external_id, request_id, source_sha256, value, count, placement=None,
            hermes_part=None, hermes_project=None, reviewed_branch_locked=None):
    """Commit record, identity, clock and immutable seed together. Replay after lost replies."""
    try:
        if (not isinstance(external_id, str) or not 0 < len(external_id) <= 128
                or str(uuid.UUID(request_id)) != request_id):
            raise ValueError
    except (ValueError, TypeError, AttributeError) as exc:
        raise ForeignHistoryRefused("invalid_import", 422) from exc
    digest = hashlib.sha256(value.encode()).hexdigest()
    if source_sha256 is not None and (not isinstance(source_sha256, str)
                                      or len(source_sha256) != 64
                                      or any(char not in "0123456789abcdef" for char in source_sha256)):
        raise ForeignHistoryRefused("invalid_import", 422)
    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        raise ForeignHistoryRefused()
    try:
        with checkpoints._lock, conn:
            conn.execute("BEGIN IMMEDIATE")
            branch = reviewed_branch_locked() if reviewed_branch_locked else None
            existing = conn.execute(
                "SELECT session_id,source,external_id,content_sha256 FROM session_imports WHERE request_id=?",
                (request_id,),
            ).fetchone()
            # Two parts can have byte-identical turns. Only their position-specific
            # request IDs can distinguish them on retry.
            if existing is None and not (hermes_part and hermes_part[0]):
                existing = conn.execute(
                    "SELECT session_id,source,external_id,content_sha256 FROM session_imports "
                    "WHERE source=? AND external_id=? AND content_sha256=? "
                    "AND session_id NOT IN (SELECT session_id FROM hermes_import_parts WHERE parts > 1)",
                    (source, external_id, digest),
                ).fetchone()
            if existing is not None:
                if existing[1:] != (source, external_id, digest):
                    raise ForeignHistoryRefused("request_id_conflict", 409)
                sid = existing[0]
                if source == "hermes":
                    row = conn.execute("SELECT metadata FROM sessions WHERE id=?", (sid,)).fetchone()
                    if not row or placement_fields(json.loads(row[0])).get("project_id") != hermes_project:
                        raise ForeignHistoryRefused("project_conflict", 409)
            else:
                sid, instance, now = ("session_" + uuid.uuid4().hex,
                                      uuid.uuid4().hex, datetime.now(UTC).isoformat())
                meta = {MARKER: {"kind": "imported", "source": source, "instance_id": instance}}
                if branch:
                    meta["branch_from"] = branch
                if hermes_project:
                    meta["project_id"] = hermes_project
                if placement:
                    for key in ("archived", "pinned"):
                        if placement[key]:
                            meta[key + "_at"] = now
                    if placement["archived"] and placement.get("archive_origin") in ("manual", "auto_idle", "imported"):
                        meta["archived_reason"] = placement["archive_origin"]
                    project_id = placement.get("project_id")
                    if isinstance(project_id, str) and project_id:
                        meta["project_id"] = project_id
                metadata = json.dumps(meta, separators=(",", ":"))
                conn.execute(
                    "INSERT INTO sessions(id,started_at,turn_count,metadata,instance_id) VALUES(?,?,?,?,?)",
                    (sid, now, count, metadata, instance),
                )
                conn.execute(
                    "INSERT INTO session_clock(session_id,birth_at,revision,rebuilt_at,instance_id) "
                    "VALUES(?,?,0,?,?)", (sid, now, now, instance),
                )
                conn.execute(
                    "INSERT INTO session_imports(session_id,instance_id,kind,source,external_id,content_sha256,"
                    "source_sha256,request_id,seed_json,seed_sha256,parent_id,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, instance, "imported", source, external_id, digest,
                     source_sha256 or digest, request_id, value, digest, None, now),
                )
                changed = conn.execute(
                    "UPDATE session_history_instances SET foreign_lineage=1 "
                    "WHERE session_id=? AND instance_id=?", (sid, instance),
                )
                if changed.rowcount != 1:
                    raise ForeignHistoryRefused("import_identity_changed")
                if placement and placement["title"]:
                    checkpoints.set_import_title_locked(sid, meta, placement["title"])
                if hermes_part or hermes_project:
                    group, part, total, title = hermes_part or (None, 1, 1, None)
                    if title:
                        checkpoints.set_import_title_locked(sid, meta, title)
                    conn.execute("INSERT INTO hermes_import_parts VALUES (?,?,?,?,?)",
                                 (sid, group, part, total, _metadata_digest(meta)))
            if placement:
                row = conn.execute("SELECT metadata FROM sessions WHERE id=?", (sid,)).fetchone()
                if row is None:
                    raise ForeignHistoryRefused()
                saved = json.loads(row[0])
                actual = placement_fields(saved)
                if branch and (saved.get("branch_from") != branch
                               or actual.get("project_id") != placement.get("project_id")):
                    raise ForeignHistoryRefused("branch_changed", 409)
        origin = status(checkpoints, sid)
        if origin.kind != "imported":
            raise ForeignHistoryRefused()
        if placement:
            receipt = {"session_id": sid, "turn_count": count, "existing": existing is not None, **actual}
            if placement.get("requested_project_id"):
                current_proj = actual.get("project_id")
                receipt["project_id"] = current_proj
                receipt["requested_project_id"] = placement["requested_project_id"]
                receipt["project_status"] = "attached" if current_proj else "absent"
            return receipt
        return {"session_id": sid, "source": source, "external_id": external_id,
                **({"project_id": hermes_project} if hermes_project else {}),
                "content_sha256": digest, "turn_count": count}
    except sqlite3.Error as exc:
        raise ForeignHistoryRefused() from exc


def placement_fields(meta: dict) -> dict:
    from .session_document import ARCHIVE_ORIGINS, PROJECT_ID_RE

    archived = meta.get("archived_at") is not None
    out: dict = {
        "title": meta.get("title") or None,
        "archived": archived,
        "pinned": meta.get("pinned_at") is not None,
    }
    if archived and meta.get("archived_reason") in ARCHIVE_ORIGINS:
        out["archive_origin"] = meta["archived_reason"]
    project_id = meta.get("project_id")
    if isinstance(project_id, str) and PROJECT_ID_RE.fullmatch(project_id) is not None:
        out["project_id"] = project_id
    return out


def _resolve_destination_project(requested_project_id: str | None, known_projects=None) -> dict:
    if not requested_project_id:
        return {}
    if known_projects is not None:
        available = set(known_projects)
    else:
        try:
            from .workshop_studio import get_workshop_store

            available = {b["id"] for b in get_workshop_store().list_boards() if isinstance(b.get("id"), str)}
        except Exception:
            available = set()
    if requested_project_id in available:
        return {
            "project_id": requested_project_id,
            "requested_project_id": requested_project_id,
            "project_status": "attached",
        }
    return {
        "project_id": None,
        "requested_project_id": requested_project_id,
        "project_status": "absent",
    }


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def prepare_transfer(raw: str) -> tuple[dict, str]:
    """Validate the same bounded text for preview, export and commit. Never adopt arbitrary metadata."""
    from .security.scanner import SecretScanner
    from .session_document import MAX_TRANSCRIPT_BYTES, project_transcript
    from .session_titles import human_title, reserved_title

    try:
        data = raw.encode("utf-8")
        if len(data) > MAX_TRANSCRIPT_BYTES:
            raise ForeignHistoryRefused("transcript_too_large", 413)
        obj = json.loads(raw, object_pairs_hook=_unique_fields)
        if not isinstance(obj, dict):
            raise ValueError
        sid = obj["session_id"]
        transfer = obj["schema_version"] == 2
        doc = project_transcript(obj, sid, transfer=transfer)
        if set(doc) != set(obj) or any(set(row) - {"turn", "role", "content", "timestamp", "agent_id"}
                                      for row in obj["turns"]):
            raise ValueError
        if transfer:
            placement = {k: v for k, v in doc["placement"].items()
                         if k in {"title", "archived", "pinned"} or v is not None}
        else:
            placement = {"title": None, "archived": True, "pinned": False, "archive_origin": "imported"}
        scanner = SecretScanner()
        if placement["title"] is not None:
            title = human_title(scanner.redact(placement["title"]))
            if not title or reserved_title(title):
                raise ValueError
            placement["title"] = title
        turns = doc["turns"]
        for turn in turns:
            turn["content"] = scanner.redact(turn["content"])
        value = _canonical("nerva", turns)
        return {"preview_sha256": hashlib.sha256(data).hexdigest(), "source_session_id": sid,
                "turn_count": len(turns), "legacy": not transfer, **placement}, value
    except (KeyError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ForeignHistoryRefused("invalid_import", 422) from exc


def restore_transcript(checkpoints, raw: str, confirm_sha256: str | None, *, known_projects=None) -> dict:
    preview, value = prepare_transfer(raw)
    requested_project = preview.get("project_id")
    preview.update(_resolve_destination_project(requested_project, known_projects))
    if confirm_sha256 is None:
        # A replay must describe the destination as it is now. A user may have
        # renamed, unpinned or unarchived the first copy since the export.
        digest = hashlib.sha256(value.encode()).hexdigest()
        try:
            with checkpoints._lock:
                conn = checkpoints._conn
                if conn is None:
                    raise ForeignHistoryRefused()
                row = conn.execute(
                    "SELECT s.metadata FROM session_imports i JOIN sessions s ON s.id=i.session_id "
                    "AND s.instance_id=i.instance_id WHERE i.source='nerva' AND i.external_id=? "
                    "AND i.content_sha256=?", (preview["source_session_id"], digest),
                ).fetchone()
                if row:
                    current = placement_fields(json.loads(row[0]))
                    preview.pop("archive_origin", None)
                    preview.update(current)
                    if requested_project:
                        current_proj = current.get("project_id")
                        preview["project_id"] = current_proj
                        preview["requested_project_id"] = requested_project
                        preview["project_status"] = "attached" if current_proj else "absent"
                return {**preview, "existing": row is not None}
        except (sqlite3.Error, ValueError, TypeError) as exc:
            raise ForeignHistoryRefused() from exc
    if confirm_sha256 != preview["preview_sha256"]:
        raise ForeignHistoryRefused("preview_changed", 409)
    sid = preview["source_session_id"]
    request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "nerva:restore:" + confirm_sha256))
    return _commit(checkpoints, source="nerva", external_id=sid, request_id=request_id,
                   source_sha256=confirm_sha256, value=value, count=preview["turn_count"], placement=preview)
