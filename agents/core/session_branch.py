"""Independent text copies and reviewed Workshop placement for saved conversations."""

import hashlib
import json

from . import workshop_studio
from .acp import sessions as acp_sessions
from .foreign_history import SOURCES, ForeignHistoryRefused, status_locked
from .security.scanner import SecretScanner
from .session_continuation import EDITOR_SESSION_SOURCE, ContinuationRefused, identity
from .session_document import PROJECT_ID_RE
from .session_import import _canonical, _commit
from .session_runtime import carry_choices
from .session_transcript import reviewed_transcript
from .validation import is_valid_session_id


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


def _review_locked(cp, sid, expected, turns, boards, body):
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
        "turns": turns,
        "branch_from": _origin(metadata[sid]),
    }
    view["revision"] = _digest([view, expected[0].isoformat(), identities, boards])
    if body is not None:
        if body.revision != view["revision"]:
            raise ContinuationRefused("review_changed")
        if body.project_id is not None and body.project_id not in keys:
            raise ContinuationRefused("project_missing")
    return view, metadata


def _saved_copy(cp, sid, body, external_id, *, existing=True):
    # Recover the original placement receipt even if the source or board has since disappeared.
    with cp._lock, cp._conn as db:
        db.execute("BEGIN")
        row = db.execute(
            "SELECT i.session_id,i.external_id,s.metadata,i.instance_id FROM session_imports i "
            "LEFT JOIN sessions s ON s.id=i.session_id AND s.instance_id=i.instance_id WHERE i.request_id=?",
            (body.request_id,),
        ).fetchone()
        if row is None:
            return None
        child, key, raw, instance = row
        if key != external_id or not raw or status_locked(db, child).source != "nerva":
            raise ContinuationRefused("request_id_conflict")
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


async def session_branch(orch, sid, body=None, *, expected_session_instance=None):
    if acp_sessions.is_editor_conversation(sid):
        raise ContinuationRefused(EDITOR_SESSION_SOURCE)
    cp = orch.checkpoints
    copying = body is not None and hasattr(body, "through_turn")
    if copying:
        external_id = "branch-" + _digest([sid, body.model_dump()])
        saved = _saved_copy(cp, sid, body, external_id)
        if saved is not None:
            return saved
    async with reviewed_transcript(orch, sid, page=True) as (raw, expected, _):
        if expected_session_instance is not None and expected_session_instance != expected[1]:
            raise ContinuationRefused("session_replaced")
        turns = json.loads(raw)["turns"]
        with workshop_studio.get_workshop_store().project_choices() as boards:

            def review():
                return _review_locked(cp, sid, expected, turns, boards, body)

            if copying:
                prefix = [row for row in turns if row["turn"] <= body.through_turn]
                if not prefix or prefix[-1]["turn"] != body.through_turn:
                    raise ContinuationRefused("invalid_turn", 422)
                try:
                    value = _canonical("nerva", prefix)
                except ForeignHistoryRefused as exc:
                    raise ContinuationRefused("prefix_not_transferable", 422) from exc

                def checked_origin():
                    view, _ = review()
                    return {
                        "session_id": sid,
                        "source": view["source"],
                        "through_turn": body.through_turn,
                        "copied_turns": len(prefix),
                    }

                # Reuse portable import isolation. Text cannot convey tool permissions or memory authority.
                receipt = _commit(
                    cp,
                    source="nerva",
                    external_id=external_id,
                    request_id=body.request_id,
                    source_sha256=None,
                    value=value,
                    count=len(prefix),
                    reviewed_branch_locked=checked_origin,
                    placement={
                        "archived": False,
                        "pinned": False,
                        "title": f"Branch through message {body.through_turn}",
                        "project_id": body.project_id,
                    },
                )
                saved = _saved_copy(cp, sid, body, external_id, existing=receipt["existing"])
                if not saved or saved["session_id"] != receipt["session_id"]:
                    raise ContinuationRefused("branch_changed")
                if not receipt["existing"]:   # H076: the copy holds the same messages
                    carry_choices(sid, saved["session_id"], keep=True, once=False)
                return saved

            with cp._lock, cp._conn as db:
                db.execute("BEGIN" if body is None else "BEGIN IMMEDIATE")
                view, metadata = review()
                if body is None:
                    return view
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
