"""Owner-only local Workshop snapshot download and untrusted import."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from agents.core.routers._deps import admin_guard
from agents.core.web_helpers import nocache_json
from agents.core.workshop_handoff import (
    MAX_PACKAGE_BYTES,
    import_package,
    inspect_package,
    make_package,
    snapshot_cache,
)
from agents.core.workshop_studio import WorkshopStudioError, get_workshop_store

router = APIRouter(tags=["workshop"], dependencies=[Depends(admin_guard)])


def _error(exc: WorkshopStudioError) -> JSONResponse:
    return JSONResponse({"ok": False, "error": exc.reason}, status_code=exc.status_code)


async def _body(request: Request) -> bytes:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise WorkshopStudioError("portable_json_required", 415)
    chunks = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_PACKAGE_BYTES:
            raise WorkshopStudioError("portable_snapshot_too_large", 413)
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/api/workshop/boards/{board_id}/handoff/preview")
async def preview_workshop_handoff(board_id: str):
    try:
        board = await asyncio.to_thread(get_workshop_store().get_board, board_id)
        data, preview = await asyncio.to_thread(make_package, board)
        snapshot_id = snapshot_cache.add(data, preview)
    except WorkshopStudioError as exc:
        return _error(exc)
    return nocache_json({"ok": True, "snapshot_id": snapshot_id, "preview": preview, "expires_in_seconds": 600})


@router.get("/api/workshop/handoff/download/{snapshot_id}")
async def download_workshop_handoff(snapshot_id: str):
    try:
        data, preview = snapshot_cache.get(snapshot_id)
    except WorkshopStudioError as exc:
        return _error(exc)
    return Response(content=data, media_type="application/json", headers={
        "Content-Disposition": f"attachment; filename=workshop-{preview['sha256'][:12]}.json",
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })


@router.post("/api/workshop/handoff/inspect")
async def inspect_workshop_handoff(request: Request):
    try:
        data = await _body(request)
        _, preview = await asyncio.to_thread(inspect_package, data)
    except WorkshopStudioError as exc:
        return _error(exc)
    return nocache_json({"ok": True, "preview": preview})


@router.post("/api/workshop/handoff/import")
async def import_workshop_handoff(request: Request, expected_sha256: str = Query(..., min_length=64, max_length=64)):
    try:
        data = await _body(request)
        board = await asyncio.to_thread(import_package, get_workshop_store(), data, expected_sha256)
    except WorkshopStudioError as exc:
        return _error(exc)
    return nocache_json({"ok": True, "board": board, "origin_verified": False}, status_code=201)
