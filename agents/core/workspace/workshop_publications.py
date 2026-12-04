"""Named, immutable Workshop copies in Workspace; never ordinary document ACLs."""

from __future__ import annotations

import json
import sqlite3

from agents.core.workspace import audit, db, notifications
from agents.core.workspace.effects_api import EffectSpec, ValidatedRequest, register_effect
from agents.core.workspace.errors import WorkspaceError
from agents.core.workspace.http import offload
from agents.core.workspace.identity import WorkspaceUser

ACTIVATE_KIND = "workshop.publication.activate"
MAX_RECIPIENTS = 20
MAX_REVISIONS = 25


def _missing() -> WorkspaceError:
    return WorkspaceError("publication_not_found", "publication not found", 404)


def _owned(conn: sqlite3.Connection, user: WorkspaceUser, publication_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM workshop_publications WHERE id = ? AND owner_id = ?",
                       (publication_id, user.id)).fetchone()
    if row is None:
        raise _missing()
    return row


def _revision(conn: sqlite3.Connection, publication_id: int, revision_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM workshop_publication_revisions "
                       "WHERE id = ? AND publication_id = ?", (revision_id, publication_id)).fetchone()
    if row is None:
        raise _missing()
    return row


def _active_recipients(conn: sqlite3.Connection, recipient_ids: list[int], owner_id: int) -> list[int]:
    if (not recipient_ids or len(recipient_ids) > MAX_RECIPIENTS
            or any(not isinstance(value, int) or isinstance(value, bool) or value <= 0
                   for value in recipient_ids) or len(set(recipient_ids)) != len(recipient_ids)
            or owner_id in recipient_ids):
        raise WorkspaceError("invalid_recipients", "select 1 to 20 other active users", 422)
    rows = conn.execute("SELECT id FROM users WHERE status = 'active' AND id IN "
                        "(SELECT value FROM json_each(?))", (json.dumps(recipient_ids),)).fetchall()
    if len(rows) != len(recipient_ids):
        raise WorkspaceError("invalid_recipients", "some recipients are not active", 422)
    return recipient_ids


def create_draft(conn: sqlite3.Connection, user: WorkspaceUser, *, data: bytes, preview: dict,
                 board_id: str, recipient_ids: list[int], publication_id: int | None = None) -> dict:
    """Copy a server-frozen snapshot into private durable state; no recipient sees drafts."""
    from agents.core.workshop_handoff import inspect_package

    _, checked = inspect_package(data)
    if checked["sha256"] != preview.get("sha256"):
        raise WorkspaceError("snapshot_changed", "snapshot digest changed", 409)
    stamp = db.now()
    expected_current_revision_id = None
    expected_generation = 0
    with db.tx(conn):
        if publication_id is None:
            _active_recipients(conn, recipient_ids, user.id)
            count = conn.execute("SELECT COUNT(*) FROM workshop_publications WHERE owner_id = ?",
                                 (user.id,)).fetchone()[0]
            if count >= 30:
                raise WorkspaceError("publication_limit", "too many publications", 409)
            publication_id = int(conn.execute(
                "INSERT INTO workshop_publications (owner_id, board_id, title, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (user.id, board_id, checked["title"], stamp, stamp),
            ).lastrowid)
            conn.executemany("INSERT INTO workshop_publication_grants "
                             "(publication_id, recipient_id, granted_at) VALUES (?, ?, ?)",
                             [(publication_id, rid, stamp) for rid in recipient_ids])
        else:
            publication = _owned(conn, user, publication_id)
            expected_current_revision_id = publication["current_revision_id"]
            expected_generation = publication["generation"]
            if publication["board_id"] != board_id:
                raise WorkspaceError("wrong_board", "revision is from another board", 409)
            if recipient_ids:
                raise WorkspaceError("recipients_locked", "recipients are fixed after creation", 409)
            count = conn.execute("SELECT COUNT(*) FROM workshop_publication_revisions "
                                 "WHERE publication_id = ?", (publication_id,)).fetchone()[0]
            if count >= MAX_REVISIONS:
                raise WorkspaceError("revision_limit", "too many revisions", 409)
        revision_id = int(conn.execute(
            "INSERT INTO workshop_publication_revisions "
            "(publication_id, sha256, package, preview_json, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (publication_id, checked["sha256"], data, json.dumps(checked, ensure_ascii=False), user.id, stamp),
        ).lastrowid)
        audit.record(conn, actor=user, action="workshop.publication.draft",
                     target_type="workshop_publication", target_id=publication_id,
                     details={"revision_id": revision_id, "sha256": checked["sha256"]})
    return {"publication_id": publication_id, "revision_id": revision_id,
            "sha256": checked["sha256"], "preview": checked,
            "expected_current_revision_id": expected_current_revision_id,
            "expected_generation": expected_generation}


def validate_activate(conn: sqlite3.Connection, requester: WorkspaceUser, payload: dict) -> ValidatedRequest:
    publication_id = payload.get("publication_id")
    revision_id = payload.get("revision_id")
    sha256 = payload.get("sha256")
    expected = payload.get("expected_current_revision_id")
    expected_generation = payload.get("expected_generation")
    if (not isinstance(publication_id, int) or isinstance(publication_id, bool)
            or not isinstance(revision_id, int) or isinstance(revision_id, bool)
            or not isinstance(sha256, str) or len(sha256) != 64
            or (expected is not None and (not isinstance(expected, int) or isinstance(expected, bool)))
            or not isinstance(expected_generation, int) or isinstance(expected_generation, bool)
            or expected_generation < 0):
        raise WorkspaceError("invalid_request", "invalid publication revision", 422)
    pub = _owned(conn, requester, publication_id)
    rev = _revision(conn, publication_id, revision_id)
    if rev["sha256"] != sha256:
        raise WorkspaceError("snapshot_changed", "snapshot digest changed", 409)
    if pub["current_revision_id"] != expected or pub["generation"] != expected_generation:
        raise WorkspaceError("stale_publication", "active revision changed", 409)
    if pub["current_revision_id"] == revision_id:
        raise WorkspaceError("already_current", "revision is already current", 409)
    if rev["approved_at"] is None and rev["created_by"] != requester.id:
        raise WorkspaceError("forbidden", "draft belongs to another user", 403)
    grants = conn.execute("SELECT u.id, u.name, u.email FROM workshop_publication_grants g "
                          "JOIN users u ON u.id = g.recipient_id WHERE g.publication_id = ? "
                          "AND g.revoked_at IS NULL AND u.status = 'active' ORDER BY u.id",
                          (publication_id,)).fetchall()
    recipient_ids = [int(row["id"]) for row in grants]
    if "active_recipient_ids" in payload and payload["active_recipient_ids"] != recipient_ids:
        raise WorkspaceError("stale_recipients", "named recipients changed", 409)
    clean = {"publication_id": publication_id, "revision_id": revision_id,
             "sha256": sha256, "expected_current_revision_id": expected,
             "expected_generation": expected_generation,
             "active_recipient_ids": recipient_ids,
             "recipients": [{"id": row["id"], "name": row["name"], "email": row["email"]}
                            for row in grants],
             "review_preview": json.loads(rev["preview_json"])}
    return ValidatedRequest(department_id=None,
                            summary=f"Workshop named publication: {pub['title']} · {len(grants)} named recipients · {sha256[:12]}",
                            payload=clean)


async def execute_activate(approval: dict, requester: WorkspaceUser, decider: WorkspaceUser) -> dict:
    payload = approval["payload"]

    def activate() -> dict:
        conn = db.connect()
        try:
            with db.tx(conn):
                validate_activate(conn, requester, payload)
                pub_id = payload["publication_id"]
                rev_id = payload["revision_id"]
                stamp = db.now()
                conn.execute("UPDATE workshop_publication_revisions SET approved_at = COALESCE(approved_at, ?), "
                             "approved_by = COALESCE(approved_by, ?) WHERE id = ?",
                             (stamp, decider.id, rev_id))
                cursor = conn.execute("UPDATE workshop_publications SET current_revision_id = ?, "
                                      "generation = generation + 1, updated_at = ? "
                                      "WHERE id = ? AND current_revision_id IS ? AND generation = ?",
                                      (rev_id, stamp, pub_id, payload["expected_current_revision_id"],
                                       payload["expected_generation"]))
                if cursor.rowcount != 1:
                    raise WorkspaceError("stale_publication", "active revision changed", 409)
                audit.record(conn, actor=decider, action="workshop.publication.activated",
                             target_type="workshop_publication", target_id=pub_id,
                             details={"revision_id": rev_id, "sha256": payload["sha256"],
                                      "approval_id": approval["id"], "requester_id": requester.id})
                recipients = conn.execute("SELECT recipient_id FROM workshop_publication_grants "
                                          "WHERE publication_id = ? AND revoked_at IS NULL", (pub_id,)).fetchall()
                notifications.notify(conn, [int(row[0]) for row in recipients],
                                     kind="workshop.publication.activated", title="Workshop publication",
                                     body=f"{payload['sha256'][:12]} · {pub_id}",
                                     link="/workspace/workshop-publications")
                return {"publication_id": pub_id, "revision_id": rev_id, "sha256": payload["sha256"]}
        finally:
            conn.close()

    return await offload(activate)


register_effect(EffectSpec(kind=ACTIVATE_KIND, validate=validate_activate,
                           execute=execute_activate, decider_rule="admin"))


def revoke(conn: sqlite3.Connection, user: WorkspaceUser, publication_id: int,
           recipient_id: int) -> dict:
    _owned(conn, user, publication_id)
    with db.tx(conn):
        changed = conn.execute("UPDATE workshop_publication_grants SET revoked_at = ? "
                               "WHERE publication_id = ? AND recipient_id = ? AND revoked_at IS NULL",
                               (db.now(), publication_id, recipient_id))
        if changed.rowcount != 1:
            raise _missing()
        audit.record(conn, actor=user, action="workshop.publication.revoked",
                     target_type="workshop_publication", target_id=publication_id,
                     details={"recipient_id": recipient_id})
    return {"publication_id": publication_id, "recipient_id": recipient_id, "revoked": True}


def list_visible(conn: sqlite3.Connection, user: WorkspaceUser) -> list[dict]:
    rows = conn.execute(
        "SELECT p.id, p.owner_id, p.board_id, p.title, p.current_revision_id, p.generation, p.updated_at, "
        "r.sha256, r.preview_json, g.revoked_at FROM workshop_publications p "
        "LEFT JOIN workshop_publication_revisions r ON r.id = p.current_revision_id "
        "LEFT JOIN workshop_publication_grants g ON g.publication_id = p.id AND g.recipient_id = ? "
        "WHERE p.owner_id = ? OR (g.recipient_id IS NOT NULL AND g.revoked_at IS NULL "
        "AND p.current_revision_id IS NOT NULL) ORDER BY p.updated_at DESC LIMIT 100",
        (user.id, user.id),
    ).fetchall()
    return [{"id": row["id"], "owner_id": row["owner_id"], "board_id": row["board_id"], "title": row["title"],
             "current_revision_id": row["current_revision_id"], "generation": row["generation"],
             "sha256": row["sha256"],
             "preview": json.loads(row["preview_json"]) if row["preview_json"] else None,
             "updated_at": row["updated_at"], "revoked_at": row["revoked_at"]}
            for row in rows]


def detail(conn: sqlite3.Connection, user: WorkspaceUser, publication_id: int) -> dict:
    pub = conn.execute("SELECT * FROM workshop_publications WHERE id = ?", (publication_id,)).fetchone()
    if pub is None:
        raise _missing()
    owner = pub["owner_id"] == user.id
    granted = conn.execute("SELECT 1 FROM workshop_publication_grants WHERE publication_id = ? "
                           "AND recipient_id = ? AND revoked_at IS NULL", (publication_id, user.id)).fetchone()
    if not owner and (not granted or pub["current_revision_id"] is None):
        raise _missing()
    revisions = conn.execute("SELECT id, sha256, preview_json, created_at, approved_at FROM "
                             "workshop_publication_revisions WHERE publication_id = ? "
                             "ORDER BY id DESC", (publication_id,)).fetchall() if owner else []
    grants = conn.execute("SELECT u.id, u.name, u.email, g.revoked_at FROM "
                          "workshop_publication_grants g JOIN users u ON u.id = g.recipient_id "
                          "WHERE g.publication_id = ? ORDER BY u.name", (publication_id,)).fetchall() if owner else []
    return {"id": pub["id"], "owner_id": pub["owner_id"], "board_id": pub["board_id"], "title": pub["title"],
            "current_revision_id": pub["current_revision_id"], "generation": pub["generation"],
            "revisions": [{"id": r["id"], "sha256": r["sha256"], "preview": json.loads(r["preview_json"]),
                           "created_at": r["created_at"], "approved_at": r["approved_at"]} for r in revisions],
            "grants": [dict(g) for g in grants]}


def download(conn: sqlite3.Connection, user: WorkspaceUser, publication_id: int) -> tuple[bytes, str]:
    conn.execute("BEGIN")
    try:
        pub = detail(conn, user, publication_id)
        current = pub["current_revision_id"]
        if current is None:
            raise _missing()
        row = _revision(conn, publication_id, current)
        if row["approved_at"] is None:
            raise _missing()
        return bytes(row["package"]), str(row["sha256"])
    finally:
        conn.execute("ROLLBACK")
