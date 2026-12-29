"""Independent copies through a selected message, and reviewed Workshop placement.

A copy keeps every stored field of every message up to the selected one, also of those the
chat no longer loads (H195). It is as trusted as its source: a chat that holds imported
history gives a copy with the same origin and limits, and what the trust ledger knows of the
source is recorded for the copy before it can be read. Approvals, grants, folders and jobs
belong to a session's id and are never copied.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import sqlite3
import uuid
from datetime import UTC, datetime

from . import session_copy, workshop_studio
from .acp import sessions as acp_sessions
from .foreign_history import MARKER, SOURCES, status_locked
from .security.scanner import SecretScanner
from .session_continuation import (
    EDITOR_SESSION_SOURCE,
    ContinuationRefused,
    identity,
    load_for_paging,
    seed_json,
)
from .session_document import PROJECT_ID_RE
from .session_runtime import carry_choices
from .session_transcript import read_whole, reviewed_transcript
from .validation import is_valid_session_id

logger = logging.getLogger("jarvis.session_branch")

# A review expires on hub restart. Never expose a guessable digest of unredacted text.
_REVIEW_KEY = secrets.token_bytes(32)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _members(cp, sid):
    # A continuation can belong to any one part of a long Hermes import.
    roots = cp._conn.execute(
        "SELECT sibling.session_id FROM hermes_import_parts p "
        "JOIN session_imports i ON i.session_id=p.session_id "
        "JOIN hermes_import_parts sibling ON sibling.group_sha256=p.group_sha256 "
        "JOIN session_imports j ON j.session_id=sibling.session_id "
        "WHERE p.session_id=coalesce((SELECT root_id FROM session_continuations WHERE session_id=?),?) "
        "AND i.source='hermes' AND j.source=i.source AND i.external_id=j.external_id",
        (sid, sid),
    ).fetchall()
    ids = sorted({member for (root,) in roots or [(sid,)] for member in cp._lineage_locked(root)})
    if sid not in ids or len(ids) > 100 or any(not is_valid_session_id(m) for m in ids):
        raise ContinuationRefused("invalid_session_group")
    if any(acp_sessions.is_editor_conversation(m) for m in ids):
        raise ContinuationRefused(EDITOR_SESSION_SOURCE)
    return ids


def _origin(meta):
    record = meta.get("branch_from")
    if record is None:
        return None
    if (
        not isinstance(record, dict)
        or not is_valid_session_id(record.get("session_id"))
        or record.get("source") not in (*SOURCES, "native")
        or type(record.get("through_turn")) is not int
        or record["through_turn"] < 0
    ):
        raise ContinuationRefused("invalid_branch")
    return {key: record[key] for key in ("session_id", "source", "through_turn")}


def _review_locked(cp, sid, expected, seen, boards, body):
    db = cp._conn
    if identity(db, sid) != expected:
        raise ContinuationRefused("history_identity_changed")
    scanner = SecretScanner()
    projects = [{"id": key, "title": scanner.redact(title)} for key, title, _ in boards]
    keys = {p["id"] for p in projects}
    if len(keys) != len(projects) or any(not PROJECT_ID_RE.fullmatch(key) for key in keys):
        raise ContinuationRefused("invalid_projects")
    metadata, identities, members = {}, [], []
    for member in _members(cp, sid):
        origin = status_locked(db, member)
        row = db.execute(
            "SELECT instance_id,metadata FROM sessions WHERE id=?", (member,)
        ).fetchone()
        if not row:
            raise ContinuationRefused("session_group_changed")
        meta = metadata[member] = json.loads(row[1] or "{}")
        project = meta.get("project_id")
        if project is not None and not PROJECT_ID_RE.fullmatch(project):
            raise ContinuationRefused("invalid_project")
        identities.append((row[0], origin.kind, origin.source))
        members.append({"session_id": member, "project_id": project})
    source = status_locked(db, sid).source or "native"
    view = {
        "session_id": sid,
        "source": source,
        "project_id": metadata[sid].get("project_id"),
        "projects": projects,
        "members": members,
        "branch_from": _origin(metadata[sid]),
    }
    # The same for every page of one chat: it covers all of its messages, shown or not.
    material = json.dumps([view, expected[0].isoformat(), identities, boards, seen], sort_keys=True, allow_nan=False)
    view["revision"] = hmac.digest(_REVIEW_KEY, material.encode("utf-8", "replace"), "sha256").hex()
    if body is not None:
        if not hmac.compare_digest(body.revision, view["revision"]):
            raise ContinuationRefused("review_changed")
        if body.project_id is not None and body.project_id not in keys:
            raise ContinuationRefused("project_missing")
    return view, metadata


def _saved_copy_locked(cp, sid, body, external_id, *, existing=True):
    # Recover the original placement receipt even if the source or board has since disappeared.
    db = cp._conn
    row = db.execute(
        "SELECT id,json_extract(metadata,'$.branch_from.request'),metadata,instance_id FROM sessions "
        "WHERE json_valid(metadata) AND json_extract(metadata,'$.branch_from.request_id')=?",
        (body.request_id,),
    ).fetchone() or db.execute(
        # A copy made as a text import by an earlier version, or somebody else's import.
        "SELECT i.session_id,i.external_id,s.metadata,i.instance_id FROM session_imports i "
        "LEFT JOIN sessions s ON s.id=i.session_id AND s.instance_id=i.instance_id WHERE i.request_id=?",
        (body.request_id,),
    ).fetchone()
    if row is None:
        return None
    child, key, raw, instance = row
    if key != external_id or not raw:
        raise ContinuationRefused("request_id_conflict")
    status_locked(db, child)
    meta = json.loads(raw)
    origin = _origin(meta)
    if not origin or origin["session_id"] != sid or origin["through_turn"] != body.through_turn:
        raise ContinuationRefused("branch_changed")
    count = meta["branch_from"]["copied_turns"]
    if type(count) is not int or not 1 <= count <= body.through_turn + 1:
        raise ContinuationRefused("branch_changed")
    return {
        "session_id": child,
        "session_instance": instance,
        "source_session_id": sid,
        "through_turn": body.through_turn,
        "project_id": body.project_id,
        "turn_count": count,
        "existing": existing,
    }


def _saved_copy(cp, sid, body, external_id):
    with cp._lock, cp._conn as db:
        db.execute("BEGIN")
        return _saved_copy_locked(cp, sid, body, external_id)


def _insert_copy_locked(cp, sid, body, child, *, instance, view, foreign, rows, loaded, external_id):
    """The copy's rows, all in the caller's transaction: when it commits, the copy exists."""
    db, now = cp._conn, datetime.now(UTC).isoformat()
    said = [row for row in rows if row["role"] in ("user", "assistant")]
    reply = next((row for row in reversed(rows) if row["role"] == "assistant"), None)
    copied = {"branch_from": {
        "session_id": sid, "source": view["source"], "through_turn": body.through_turn,
        "copied_turns": len(said), "request_id": body.request_id, "request": external_id,
        **({"carried_reply": session_copy.reply_digest(reply)} if reply else {})}}
    if foreign:
        copied[MARKER] = foreign
    if body.project_id is not None:
        copied["project_id"] = body.project_id
    if db.execute(f"SELECT 1 FROM sessions WHERE id=? AND {cp.TELEGRAM_SQL}", (sid,)).fetchone():  # nosec B608 - fixed SQL
        copied["delivery_channel"] = "telegram"      # D45: the copy holds those messages too
    db.execute("INSERT INTO sessions(id,started_at,turn_count,metadata,instance_id) VALUES(?,?,?,?,?)",
               (child, now, loaded, json.dumps(copied, separators=(",", ":")), instance))
    db.execute("INSERT INTO session_clock(session_id,birth_at,revision,rebuilt_at,instance_id) VALUES(?,?,0,?,?)",
               (child, now, now, instance))
    # H435: the owner made this copy, so nobody else reads it, whoever spoke in the original.
    db.execute("INSERT INTO session_speakers(session_id,surface,speaker,messages,first_at,last_at) "
               "VALUES(?,?,?,?,?,?)", (child, "web", "owner", len(said), now, now))
    if foreign:
        # Which messages came from elsewhere. Not a history to start from: that is the snapshot.
        value = seed_json([row for row in rows if row.get("foreign_origin")] or rows[:1])
        digest, source_digest = hashlib.sha256(value.encode()).hexdigest(), db.execute(
            "SELECT source_sha256 FROM session_imports WHERE session_id=?", (sid,)).fetchone()[0]
        db.execute("INSERT INTO session_imports(session_id,instance_id,kind,source,external_id,content_sha256,"
                   "source_sha256,request_id,seed_json,seed_sha256,parent_id,created_at,snapshot_required) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1)",
                   (child, instance, foreign["kind"], foreign["source"], external_id, digest, source_digest,
                    body.request_id, value, digest, sid, now))
        if db.execute("UPDATE session_history_instances SET foreign_lineage=1 WHERE session_id=? AND instance_id=?",
                      (child, instance)).rowcount != 1:
            raise ContinuationRefused("history_identity_changed")
    cp.set_import_title_locked(child, copied, f"Branch through message {body.through_turn}")


def _whole(orch, sid, instance, window):
    """``(rows, complete, digest)`` of everything the chat holds, shown or not. Blocking."""
    rows, _first, complete = read_whole(orch, sid, instance, window)
    return rows, complete, _digest(rows)


def _checked_origin(cp, sid, body, *, expected, seen):
    """Refuse a stale review or a missing project before anything is written."""
    with workshop_studio.get_workshop_store().project_choices() as boards, cp._lock:
        _review_locked(cp, sid, expected, seen, boards, body)
        return status_locked(cp._conn, sid)


def _make_copy(orch, sid, body, child, *, expected, seen, origin, rows, complete, external_id):
    """Write the files, then the rows. A stop at any point leaves a whole copy or none."""
    from .memory import persistence

    cp, instance = orch.checkpoints, uuid.uuid4().hex
    conversation, choices = orch.memory.conversation, workshop_studio.get_workshop_store().project_choices
    foreign = {"kind": "derived", "source": origin.source, "instance_id": instance} if origin.tainted else None
    try:
        session_copy.begin_copy(child)
        loaded = session_copy.write_rows(child, instance, rows, max_turns=conversation.max_turns,
                                         complete=complete, foreign=foreign)
        session_copy.age(child, sid, conversation.current_session_id)
        with choices() as boards, cp._lock, cp._conn as db:
            db.execute("BEGIN IMMEDIATE")
            view, _ = _review_locked(cp, sid, expected, seen, boards, body)
            saved = _saved_copy_locked(cp, sid, body, external_id)
            if saved is not None:
                return saved
            _insert_copy_locked(cp, sid, body, child, instance=instance, view=view, foreign=foreign,
                                rows=rows, loaded=loaded, external_id=external_id)
        with cp._lock:
            saved = _saved_copy_locked(cp, sid, body, external_id, existing=False)
    except sqlite3.IntegrityError as exc:
        raise ContinuationRefused("request_id_conflict") from exc
    finally:
        made = session_copy.end_copy(cp, child)
    if made:
        persistence.reindex_session(child)
        _carry_events(cp, sid, rows, child)
    return saved


def _carry_events(cp, sid, rows, child):
    """H194: what each copied turn did. The copy is whole without it."""
    from .turn_events import carry

    try:
        carry(cp, sid, rows, child)
    except sqlite3.Error:
        logger.warning("the steps of the turns of %s could not be copied to %s", sid, child, exc_info=True)


async def _copy(orch, sid, body, *, expected, external_id):
    from .kernel import plan_mode

    cp = orch.checkpoints
    whole, complete, seen = await asyncio.to_thread(_whole, orch, sid, expected[1], await load_for_paging(orch, sid))
    origin = await asyncio.to_thread(_checked_origin, cp, sid, body, expected=expected, seen=seen)
    if not (body.through_turn < len(whole) and whole[body.through_turn]["role"] in ("user", "assistant")):
        raise ContinuationRefused("invalid_turn", 422)
    rows, child = await asyncio.to_thread(session_copy.masked, whole[:body.through_turn + 1]), "session_" + uuid.uuid4().hex
    await asyncio.to_thread(session_copy.sweep_copies, cp)
    # Before the copy exists: a hub that stops in between leaves no copy that reads as clean.
    await session_copy.carry_standing(orch, sid, child, rows)
    plans = plan_mode.default_store()
    planning = plans.is_active(sid)
    try:
        if planning:            # a copy must not be a way out of it
            plans.enter(child, owner=True, by="branch")
        saved = await asyncio.to_thread(_make_copy, orch, sid, body, child, expected=expected, seen=seen,
                                        origin=origin, rows=rows, complete=complete, external_id=external_id)
    except Exception:
        if planning:
            plans.exit(child, owner=True, by="branch")
        raise
    if not saved["existing"]:   # H076: the copy holds the same messages
        carry_choices(sid, saved["session_id"], keep=True, once=False)
    return saved


async def session_branch(orch, sid, body=None, *, expected_session_instance=None, from_turn=None):
    if acp_sessions.is_editor_conversation(sid):
        raise ContinuationRefused(EDITOR_SESSION_SOURCE)
    cp = orch.checkpoints
    copying = body is not None and hasattr(body, "through_turn")
    if copying:
        external_id = "branch-" + _digest([sid, body.model_dump()])
        saved = _saved_copy(cp, sid, body, external_id)
        if saved is not None:
            return saved
    async with reviewed_transcript(orch, sid, page=True, from_turn=from_turn) as (raw, expected, _):
        if expected_session_instance is not None and expected_session_instance != expected[1]:
            raise ContinuationRefused("session_replaced")
        if copying:
            return await _copy(orch, sid, body, expected=expected, external_id=external_id)
        page = json.loads(raw)
        window = await load_for_paging(orch, sid)
        whole, complete, seen = await asyncio.to_thread(_whole, orch, sid, expected[1], window)
        with workshop_studio.get_workshop_store().project_choices() as boards, cp._lock, cp._conn as db:
            db.execute("BEGIN" if body is None else "BEGIN IMMEDIATE")
            view, metadata = _review_locked(cp, sid, expected, seen, boards, body)
            if body is None:
                return {**view, **_shown(page, whole, complete)}
            for member, meta in metadata.items():
                if body.project_id is None:
                    meta.pop("project_id", None)
                else:
                    meta["project_id"] = body.project_id
                if (
                    db.execute(
                        "UPDATE sessions SET metadata=? WHERE id=?",
                        (json.dumps(meta, separators=(",", ":")), member),
                    ).rowcount
                    != 1
                ):
                    raise ContinuationRefused("session_group_changed")
            return {"session_id": sid, "project_id": body.project_id, "moved": len(metadata)}


def _shown(page, whole, complete):
    """The page of redacted messages to choose from, what each carries beside its text, and
    where the other pages are."""
    for row in page["turns"]:
        stored = whole[row["turn"]]
        if stored.get("media"):
            row["images"] = stored["media"]["count"]
        if stored.get("tools"):
            row["tools"] = len(stored["tools"])
    out = {"turns": page["turns"], **{key: page[key] for key in ("earlier_turns", "next_turn") if key in page}}
    if not complete:
        out["incomplete"] = True        # older messages of this chat are known to be lost
    return out
