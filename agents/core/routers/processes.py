"""The owner's view of programs that run in the background (H302): list, read, stop, ask again.

  GET  /api/processes                  the newest programs, running and ended; with ``session_id`` one conversation's
  GET  /api/processes/{id}/output      what one printed (``after`` = the ``next`` of the last answer)
  POST /api/processes/{id}/stop        end it and everything it started; with ``session_id`` only if it is that conversation's
  POST /api/processes/{id}/restart     end it, and file its command for approval again

None of them starts a program: ``restart`` answers with the approval task the new start waits for.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Query

from agents.core import session_processes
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


#: One conversation instead of the whole hub.
OfSession = Query(None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


@router.get("/api/processes")
async def list_processes(limit: int = Query(50, ge=1, le=200), session_id: str | None = OfSession, running: bool = False):
    try:
        held = _held()
        rows = await (asyncio.to_thread(held.list, running=running, limit=limit) if session_id is None
                      else session_processes.owned(get_orch(), held, session_id, running=running, limit=limit))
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
async def stop_process(process_id: str, session_id: str | None = OfSession):
    try:
        held = _held()
        if session_id is not None:              # H241: a window ends its own conversation's work, not another's
            process_id = (await session_processes.find(get_orch(), held, session_id, process_id))["id"]
        return nocache_json({"ok": True, **brief(await held.stop(process_id, by="owner"))})
    except ProcessRefused as refused:
        return _refusal(refused)


@router.post("/api/processes/{process_id}/restart")
async def restart_process(process_id: str):
    try:
        held = _held()
        return nocache_json({"ok": True, **await start_again(get_orch(), await asyncio.to_thread(held.get, process_id))})
    except ProcessRefused as refused:
        return _refusal(refused)
