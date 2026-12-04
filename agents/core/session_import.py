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
                 request_id: str, source_sha256: str | None = None) -> dict:
    if source == "nerva":
        raise ForeignHistoryRefused("preview_required", 422)
    return _commit(checkpoints, source=source, external_id=external_id, request_id=request_id,
                   source_sha256=source_sha256, value=_canonical(source, turns), count=len(turns))


def _commit(checkpoints, *, source, external_id, request_id, source_sha256, value, count, placement=None):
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
            existing = conn.execute(
                "SELECT session_id,source,external_id,content_sha256 FROM session_imports WHERE request_id=?",
                (request_id,),
            ).fetchone()
            if existing is None:
                existing = conn.execute(
                    "SELECT session_id,source,external_id,content_sha256 FROM session_imports "
                    "WHERE source=? AND external_id=? AND content_sha256=?",
                    (source, external_id, digest),
                ).fetchone()
            if existing is not None:
                if existing[1:] != (source, external_id, digest):
                    raise ForeignHistoryRefused("request_id_conflict", 409)
                sid = existing[0]
            else:
                sid, instance, now = ("session_" + uuid.uuid4().hex,
                                      uuid.uuid4().hex, datetime.now(UTC).isoformat())
                meta = {MARKER: {"kind": "imported", "source": source, "instance_id": instance}}
                if placement:
                    for key in ("archived", "pinned"):
                        if placement[key]:
                            meta[key + "_at"] = now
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
            if placement:
                row = conn.execute("SELECT metadata FROM sessions WHERE id=?", (sid,)).fetchone()
                if row is None:
                    raise ForeignHistoryRefused()
                actual = placement_fields(json.loads(row[0]))
        origin = status(checkpoints, sid)
        if origin.kind != "imported":
            raise ForeignHistoryRefused()
        if placement:
            return {"session_id": sid, "turn_count": count, "existing": existing is not None, **actual}
        return {"session_id": sid, "source": source, "external_id": external_id,
                "content_sha256": digest, "turn_count": count}
    except sqlite3.Error as exc:
        raise ForeignHistoryRefused() from exc


def placement_fields(meta: dict) -> dict:
    return {"title": meta.get("title") or None, "archived": meta.get("archived_at") is not None,
            "pinned": meta.get("pinned_at") is not None}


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
        placement = doc.get("placement", {"title": None, "archived": True, "pinned": False})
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


def restore_transcript(checkpoints, raw: str, confirm_sha256: str | None) -> dict:
    preview, value = prepare_transfer(raw)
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
                    preview.update(placement_fields(json.loads(row[0])))
                return {**preview, "existing": row is not None}
        except (sqlite3.Error, ValueError, TypeError) as exc:
            raise ForeignHistoryRefused() from exc
    if confirm_sha256 != preview["preview_sha256"]:
        raise ForeignHistoryRefused("preview_changed", 409)
    sid = preview["source_session_id"]
    request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "nerva:restore:" + confirm_sha256))
    return _commit(checkpoints, source="nerva", external_id=sid, request_id=request_id,
                   source_sha256=confirm_sha256, value=value, count=preview["turn_count"], placement=preview)
