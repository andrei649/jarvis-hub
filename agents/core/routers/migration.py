"""Move in from another assistant, in the desktop (H642): the plan, the import, its undo.

``GET /api/admin/migration/sources`` says which assistants are installed here. ``POST …/plan``
reads them and answers with every line of the plan; it writes nothing. ``POST …/apply`` brings
over the chosen lines of exactly that plan. ``GET …/runs`` lists the imports made so far and
``POST …/runs/{id}/undo`` takes one back. ``core/migration_plan.py`` decides all of it. This is
only its door, for the administrator, and the few things of the running hub it needs.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictStr

from agents.core import migration_plan
from agents.core.app_state import get_orch
from agents.core.routers import mcp as mcp_routes
from agents.core.routers._component import component_unavailable
from agents.core.routers._deps import _web, admin_guard
from agents.core.web_helpers import nocache_json

logger = logging.getLogger("jarvis.migration")
router = APIRouter(tags=["migration"])

_WRITE = [Depends(admin_guard), Depends(mcp_routes._same_origin)]


class ApplyBody(BaseModel):
    model_config = {"extra": "forbid"}

    #: ``plan`` as the plan's own answer named it: exactly what the owner read.
    plan: StrictStr = Field(..., pattern=r"^[0-9a-f]{64}$")
    ids: list[Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{24}$")]] = Field(..., min_length=1, max_length=5000)


def _message(answer: Any) -> str:
    """Why an MCP route refused, or "" when it did what it was asked to."""
    if isinstance(answer, JSONResponse):
        answer = {"ok": False, **json.loads(bytes(answer.body))}
    return "" if answer.get("ok") else str(answer.get("message") or answer.get("error") or "refused")


def _mcp_rows(orch: Any) -> list[dict]:
    """Every server the hub knows: the live ones, those kept for one chat, and those the load set
    switched off."""
    rows = orch.mcp.to_config()
    named = {row["name"] for row in rows}
    held = [dict(row) for row in getattr(_web(), "_MCP_HELD", [])]
    return [*rows, *held, *({"name": name} for name in orch.mcp.servers if name not in named)]


async def _mcp_refusal() -> str:
    refused = mcp_routes._safe_mode_refusal() or await mcp_routes._managed_refusal()
    return _message(refused) if refused is not None else ""


async def _mcp_add(orch: Any, row: dict) -> str:
    from agents.core.mcp.catalog import staging
    from agents.core.mcp.client import MCPManager

    name = row["name"]
    if any(known.get("name") == name for known in _mcp_rows(orch)) or staging(name) is not None:
        return "Nerva has a server of this name already"
    read = MCPManager()
    read.load_from_config([row])
    srv = read.servers[name]
    if findings := srv.config_findings():
        return f"its command has a shape that Nerva refuses to start: {findings[0]}"
    orch.mcp.register(srv)
    srv.new_grant()                              # H150: a name used before starts clean
    if mcp_routes._save_config():
        return ""
    orch.mcp.servers.pop(name, None)             # it never ran, so there is nothing to stop
    return "the server list could not be saved, so it was not added"


#: The running hub's side of an import. One for the hub, so that two imports never run at once.
_held: migration_plan.Hub | None = None


def _hub() -> migration_plan.Hub | None:
    global _held
    orch = get_orch()
    if orch is None or getattr(orch, "mcp", None) is None or getattr(orch, "skill_importer", None) is None:
        return None
    if _held is None or _held.orch is not orch:
        async def rediscover() -> None:
            from agents.core.routers.skills import _rediscover

            await _rediscover(orch)

        async def remove(name: str) -> str:
            return _message(await mcp_routes.admin_mcp_remove(name))

        _held = migration_plan.Hub(
            orch, mcp_rows=lambda: _mcp_rows(orch), mcp_refusal=_mcp_refusal,
            mcp_add=lambda row: _mcp_add(orch, row), mcp_remove=remove, rediscover=rediscover,
            audit=lambda action, why, about: _audit(orch, action, why, about))
    return _held


def _audit(orch: Any, action: str, why: str, about: dict) -> None:
    log = getattr(orch, "intent_log", None)
    if not callable(getattr(log, "record", None)):
        return
    try:
        log.record(actor="owner", action=action, why=why, cause="migration", metadata=about)
    except Exception:
        logger.warning("%s could not be written to the audit log", action, exc_info=True)


def _refused(exc: migration_plan.Refused) -> JSONResponse:
    return nocache_json({"error": exc.code, "message": exc.message}, status_code=exc.status)


def _unavailable() -> JSONResponse:
    return component_unavailable("the hub is still starting")


@router.get("/api/admin/migration/sources", dependencies=[Depends(admin_guard)])
async def migration_sources():
    """The assistants installed in this account's home folder. Nothing in them is read."""
    return nocache_json(await asyncio.to_thread(migration_plan.sources))


@router.post("/api/admin/migration/plan", dependencies=_WRITE)
async def migration_read_plan():
    """What could come over from them, line by line. Writes nothing."""
    hub = _hub()
    if hub is None:
        return _unavailable()
    plan = await asyncio.to_thread(migration_plan.build, hub)
    return nocache_json(await asyncio.to_thread(plan.public))


@router.post("/api/admin/migration/apply", dependencies=_WRITE)
async def migration_apply(body: ApplyBody):
    """Bring over the chosen lines of the plan the owner read. 409 when it says something else now."""
    hub = _hub()
    if hub is None:
        return _unavailable()
    try:
        return nocache_json(await migration_plan.apply(hub, body.plan, body.ids))
    except migration_plan.Refused as exc:
        return _refused(exc)


@router.get("/api/admin/migration/runs", dependencies=[Depends(admin_guard)])
async def migration_runs():
    """The imports made so far and how each thing in them stands now."""
    hub = _hub()
    if hub is None:
        return _unavailable()
    return nocache_json(await asyncio.to_thread(migration_plan.runs, hub))


@router.post("/api/admin/migration/runs/{run_id}/undo", dependencies=_WRITE)
async def migration_undo(run_id: Annotated[str, PathParam(pattern=r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$")]):
    """Take one import back, as far as it is still what was brought over."""
    hub = _hub()
    if hub is None:
        return _unavailable()
    try:
        return nocache_json(await migration_plan.undo(hub, run_id))
    except migration_plan.Refused as exc:
        return _refused(exc)
