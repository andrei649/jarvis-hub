"""Workspace-authenticated named publication of frozen Workshop snapshots."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from agents.core.routers._deps import admin_guard
from agents.core.web_helpers import MaskedRoute
from agents.core.workshop_handoff import make_package, snapshot_cache
from agents.core.workshop_studio import WorkshopStudioError, get_workshop_store
from agents.core.workspace import approvals, auth
from agents.core.workspace import workshop_publications as publications
from agents.core.workspace.auth import WsUser
from agents.core.workspace.db import Db
from agents.core.workspace.errors import WorkspaceError
from agents.core.workspace.http import offload, read_json, ws_json

router = APIRouter(prefix="/api/workspace/workshop-publications", tags=["workspace"], route_class=MaskedRoute)      # H495


async def _frozen_board(snapshot_id: str, sha256: str, board_id: str):
    if not isinstance(snapshot_id, str) or len(snapshot_id) != 32 or not isinstance(sha256, str):
        raise WorkspaceError("invalid_request", "snapshot and digest required", 422)
    if not isinstance(board_id, str) or not board_id or len(board_id) > 80:
        raise WorkspaceError("invalid_request", "board ID required", 422)
    try:
        data, preview = snapshot_cache.get(snapshot_id)
        board = await offload(get_workshop_store().get_board, board_id)
        _, current = await offload(make_package, board)
    except WorkshopStudioError as exc:
        raise WorkspaceError(exc.reason, "snapshot or board unavailable", exc.status_code) from exc
    if preview["sha256"] != sha256 or current["sha256"] != sha256:
        raise WorkspaceError("snapshot_changed", "board changed after preview", 409)
    return data, preview


@router.get("/recipients")
async def recipients(user: WsUser, conn: Db, _owner: None = Depends(admin_guard)):
    def read():
        rows = conn.execute("SELECT id, name, email FROM users WHERE status = 'active' AND id != ? "
                            "ORDER BY name, id LIMIT 100", (user.id,)).fetchall()
        return [dict(row) for row in rows]

    return ws_json({"users": await offload(read)})


@router.get("")
async def list_publications(user: WsUser, conn: Db):
    return ws_json({"items": await offload(publications.list_visible, conn, user)})


@router.post("")
async def create_publication(request: Request, user: WsUser, conn: Db,
                             _owner: None = Depends(admin_guard)):
    body = await read_json(request, max_bytes=4096)
    snapshot_id, sha256, board_id = body.get("snapshot_id"), body.get("expected_sha256"), body.get("board_id")
    recipient_ids = body.get("recipient_ids")
    if not isinstance(recipient_ids, list):
        raise WorkspaceError("invalid_recipients", "select named recipients", 422)
    data, preview = await _frozen_board(snapshot_id, sha256, board_id)
    item = await offload(publications.create_draft, conn, user, data=data, preview=preview,
                         board_id=board_id, recipient_ids=recipient_ids)
    return ws_json(item, 201)


@router.post("/{publication_id}/revisions")
async def add_revision(publication_id: int, request: Request, user: WsUser, conn: Db,
                       _owner: None = Depends(admin_guard)):
    body = await read_json(request, max_bytes=4096)
    snapshot_id, sha256, board_id = body.get("snapshot_id"), body.get("expected_sha256"), body.get("board_id")
    data, preview = await _frozen_board(snapshot_id, sha256, board_id)
    item = await offload(publications.create_draft, conn, user, data=data, preview=preview,
                         board_id=board_id, recipient_ids=[], publication_id=publication_id)
    return ws_json(item, 201)


@router.get("/{publication_id}")
async def get_publication(publication_id: int, user: WsUser, conn: Db):
    return ws_json(await offload(publications.detail, conn, user, publication_id))


@router.post("/{publication_id}/activate")
async def request_activation(publication_id: int, request: Request, user: WsUser, conn: Db):
    body = await read_json(request, max_bytes=4096)
    payload = {"publication_id": publication_id, "revision_id": body.get("revision_id"),
               "sha256": body.get("sha256"),
               "expected_current_revision_id": body.get("expected_current_revision_id"),
               "expected_generation": body.get("expected_generation")}
    item = await approvals.request(conn, user, publications.ACTIVATE_KIND, payload,
                                   ip=auth.client_ip(request))
    return ws_json(item, 201)


@router.post("/{publication_id}/recipients/{recipient_id}/revoke")
async def revoke_recipient(publication_id: int, recipient_id: int, user: WsUser, conn: Db):
    return ws_json(await offload(publications.revoke, conn, user, publication_id, recipient_id))


@router.get("/{publication_id}/download")
async def download(publication_id: int, user: WsUser, conn: Db):
    data, sha256 = await offload(publications.download, conn, user, publication_id)
    return Response(data, media_type="application/json", headers={
        "Content-Disposition": f"attachment; filename=workshop-{sha256[:12]}.json",
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })
