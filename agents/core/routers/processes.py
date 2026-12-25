"""The owner's view of programs that run in the background (H302): list, read, stop, ask again.

  GET  /api/processes                  the newest programs, running and ended
  GET  /api/processes/{id}/output      what one printed (``after`` = the ``next`` of the last answer)
  POST /api/processes/{id}/stop        end it and everything it started
  POST /api/processes/{id}/restart     end it, and file its command for approval again

None of them starts a program: ``restart`` answers with the approval task the new start waits for.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Query

from agents.core.app_state import get_orch
from agents.core.environments.processes import MAX_RUNNING, READ_BYTES, Processes, ProcessRefused
from agents.core.process_commands import brief, start_again
from agents.core.routers._deps import admin_guard
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["processes"], dependencies=[Depends(admin_guard)])


def _held() -> Processes:
    held = getattr(get_orch(), "processes", None)
    if held is None:
        raise ProcessRefused("process_unavailable", "Background programs are not available on this hub.")
    return held


def _refusal(refused: ProcessRefused):
    status = {"process_unknown": 404, "process_unavailable": 503, "terminal_unavailable": 503}.get(refused.reason, 409)
    return nocache_json({"ok": False, "reason": refused.reason, "detail": str(refused)}, status_code=status)


@router.get("/api/processes")
async def list_processes(limit: int = Query(50, ge=1, le=200)):
    try:
        rows = await asyncio.to_thread(_held().list, limit=limit)
    except ProcessRefused as refused:
        return _refusal(refused)
    return nocache_json({"processes": [brief(row) for row in rows], "most_at_once": MAX_RUNNING})


@router.get("/api/processes/{process_id}/output")
async def read_process(process_id: str, after: int | None = Query(None, ge=0), limit: int = Query(READ_BYTES, ge=1, le=READ_BYTES)):
    from agents.core.security.log_redaction import SecretRedactionFilter

    try:
        found = await _held().read(process_id, after, limit)
    except ProcessRefused as refused:
        return _refusal(refused)
    output = found["output"]
    return nocache_json({**brief(found), "output": {**output, "text": SecretRedactionFilter().redact_text(output["text"])}})


@router.post("/api/processes/{process_id}/stop")
async def stop_process(process_id: str):
    try:
        return nocache_json({"ok": True, **brief(await _held().stop(process_id, by="owner"))})
    except ProcessRefused as refused:
        return _refusal(refused)


@router.post("/api/processes/{process_id}/restart")
async def restart_process(process_id: str):
    try:
        held = _held()
        return nocache_json({"ok": True, **await start_again(get_orch(), await asyncio.to_thread(held.get, process_id))})
    except ProcessRefused as refused:
        return _refusal(refused)
