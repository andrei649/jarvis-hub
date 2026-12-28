"""Where terminal commands run and what they may use there: the owner's execution targets (H219, H280).

  GET  /api/environments/targets          every target, whether a command can run there and what keeps it from it
  PUT  /api/environments/chosen           the target of a command that names none
  PUT  /api/environments/targets/{name}   what the owner sets for one target: on or off, and its limits
  POST /api/environments/targets/{name}/session/end   end the container that stays between its commands
  POST /api/environments/try              ask for ``hostname`` on the chosen target, a card like any other command

A change moves where approved commands land, so each one crosses the Action Kernel
(``admin.execution_target``) and is in the audit log before it is saved, or it is not made. None of
these routes runs a command: ``try`` answers with the request that waits for a yes. What is saved never
switches on a target whose flag is off in the hub's environment (``environments/target_config.py``).
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from agents.core.app_state import get_orch
from agents.core.environments import docker_session, target_config
from agents.core.environments.target_config import TargetConfigError
from agents.core.managed_scope import ManagedRefused
from agents.core.settings_db import SettingsUnreadable
from agents.core.web_helpers import logger, nocache_json

from ._deps import admin_guard, presented_capability
from .integrations_setup import WRITE_GUARDS, _audit, _managed_refused

KIND = "admin.execution_target"
router = APIRouter(prefix="/api/environments", tags=["environments"])

Name = Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_STATUS = {"target_missing": 404, "target_config_invalid": 503, "limit_invalid": 422}


class ChosenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: StrictStr = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class LimitsBody(BaseModel):
    """All limits of one target; one that is left out or null is not set."""

    model_config = ConfigDict(extra="forbid")
    timeout_s: StrictInt | None = None
    lifetime_minutes: StrictInt | None = None
    cpus: StrictInt | None = None
    memory_mb: StrictInt | None = None
    processes: StrictInt | None = None
    storage_mb: StrictInt | None = None
    session: StrictBool = False


class TargetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool | None = None
    limits: LimitsBody | None = None


class EndSessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Whether the files it kept go too.
    files: StrictBool = False


def _refusal(refused: TargetConfigError):
    return nocache_json({"ok": False, "reason": refused.reason, "detail": str(refused)},
                        status_code=_STATUS.get(refused.reason, 409))


def _unreadable():
    return nocache_json({"ok": False, "reason": "settings_unreadable",
                         "detail": "The settings could not be read, so no command runs."}, status_code=503)


def _last_used(orch: Any) -> dict[str, str]:
    """When a command last went to each target, from the targets' own record."""
    registry = getattr(getattr(orch, "_autonomy", None), "_targets", None)
    entries = registry.audit.entries if registry is not None else []
    return {row["target"]: row["timestamp"] for row in entries if row["outcome"] != "deny"}


def _shown(orch: Any) -> dict[str, Any]:
    return target_config.view(getattr(orch, "sandbox", None), _last_used(orch), docker_session.of(getattr(orch, "processes", None)))


@router.get("/targets", dependencies=[Depends(admin_guard)])
async def list_targets():
    try:
        return nocache_json(await asyncio.to_thread(_shown, get_orch()))
    except TargetConfigError as refused:
        return _refusal(refused)
    except SettingsUnreadable:
        return _unreadable()


async def _admitted(req: Request, op: str, name: str, said: str):
    """None once the kernel lets the change through and it is in the audit log; else the answer that says why not."""
    from .security import _admin_kernel_denial

    denied = _admin_kernel_denial(get_orch(), KIND, "admin:execution_target", {"op": op, "target": name}, presented_capability(req))
    if denied is not None:
        return nocache_json({"ok": False, "reason": "kernel_denied", "detail": f"The action kernel refused it: {denied}"},
                            status_code=403)
    try:
        await _audit(said, "execution_target_change", required=True)
    except Exception:
        return nocache_json({"ok": False, "reason": "audit_unavailable",
                             "detail": "The change could not be written to the audit log, so it was not made."}, status_code=503)
    return None


async def _change(req: Request, op: str, name: str, plan: Callable[[], dict], said: str):
    """Save one change that can be made and is admitted, and answer with all targets."""
    from agents.core.autonomy.mode import locked_settings_write
    from agents.core.settings_db import put_category
    from agents.core.settings_lock import SettingsLockBusy

    orch = get_orch()
    try:
        await asyncio.to_thread(plan)
        if (refused := await _admitted(req, op, name, said)) is not None:
            return refused
        await asyncio.to_thread(locked_settings_write, orch, lambda: put_category(target_config.CATEGORY, plan()))
        return nocache_json({"ok": True, **await asyncio.to_thread(_shown, orch)})
    except TargetConfigError as refused:
        return _refusal(refused)
    except ManagedRefused as exc:
        return await _managed_refused(exc)
    except SettingsUnreadable:
        return _unreadable()
    except SettingsLockBusy:
        return nocache_json({"ok": False, "reason": "settings_busy",
                             "detail": "Another change of the settings is being written. Try again."}, status_code=409)


@router.put("/chosen", dependencies=WRITE_GUARDS)
async def choose_target(req: Request, body: ChosenBody):
    orch = get_orch()

    def plan() -> dict:
        return target_config.plan(body.target, choose=True, sandbox=getattr(orch, "sandbox", None))

    before = await _chosen_before()
    return await _change(req, "choose", body.target, plan, f"execution target: {before} -> {body.target}")


async def _chosen_before() -> str:
    try:
        return await asyncio.to_thread(target_config.chosen_target)
    except Exception:
        return "unreadable"


@router.put("/targets/{name}", dependencies=WRITE_GUARDS)
async def set_target(req: Request, body: TargetBody, name: str = Name):
    limits = None if body.limits is None else body.limits.model_dump()
    said = ([] if body.enabled is None else [f"enabled={str(body.enabled).lower()}"]) + (
        [] if limits is None else ["limits " + (", ".join(f"{key}={value}" for key, value in limits.items() if value) or "none")])
    if not said:
        return nocache_json({"ok": False, "reason": "nothing_to_change", "detail": "Send enabled, limits or both."}, status_code=422)
    return await _change(req, "limits" if body.enabled is None else "switch", name,
                         lambda: target_config.plan(name, enabled=body.enabled, limits=limits),
                         f"execution target {name}: {'; '.join(said)}")


@router.post("/targets/{name}/session/end", dependencies=WRITE_GUARDS)
async def end_session(req: Request, body: EndSessionBody, name: str = Name):
    orch = get_orch()
    held = docker_session.of(getattr(orch, "processes", None))
    if held is None or await asyncio.to_thread(held.stored, name) is None:
        return nocache_json({"ok": False, "reason": "session_missing", "detail": f"{name} has no session."}, status_code=404)
    refused = await _admitted(req, "end_session", name, f"execution target {name}: session ended" + (", its files removed" if body.files else ""))
    if refused is not None:
        return refused
    try:
        await held.end(name, files=body.files)
    except (OSError, TimeoutError):
        return nocache_json({"ok": False, "reason": "docker_unavailable",
                             "detail": "Docker did not end the container, so nothing was changed."}, status_code=503)
    return nocache_json({"ok": True, **await asyncio.to_thread(_shown, orch)})


@router.post("/try", dependencies=WRITE_GUARDS)
async def try_target():
    """202 with the request that waits: once it is approved, its result names the computer it ran on."""
    from agents.core.approval_outcomes import owners_own_request

    server = getattr(get_orch(), "tool_rpc", None)
    if not callable(getattr(server, "handle", None)):
        return nocache_json({"ok": False, "reason": "terminal_unavailable",
                             "detail": "The terminal is not available on this hub."}, status_code=503)
    with owners_own_request():
        answer = await server.handle({"tool": "terminal_run", "args": {"command": "hostname"}}, actor="jarvis")
    if answer.get("reason") == "approval_required" and type(answer.get("task_id")) is int:
        return nocache_json({"ok": True, "task_id": answer["task_id"]}, status_code=202)
    reason = str(answer.get("reason") or "refused")
    logger.info("a try of the chosen execution target was refused (%s)", reason)
    return nocache_json({"ok": False, "reason": reason,
                         "detail": str(answer.get("detail") or f"The hub refused it ({reason}).")}, status_code=409)
