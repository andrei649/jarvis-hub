"""Where terminal commands run: the owner's choice of an execution target (H219).

  GET  /api/environments/targets          every target, whether a command can run there and what keeps it from it
  PUT  /api/environments/chosen           the target of a command that names none
  PUT  /api/environments/targets/{name}   what the owner sets for one target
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
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from agents.core.app_state import get_orch
from agents.core.environments import target_config
from agents.core.environments.target_config import TargetConfigError
from agents.core.managed_scope import ManagedRefused
from agents.core.settings_db import SettingsUnreadable
from agents.core.web_helpers import logger, nocache_json

from ._deps import admin_guard, presented_capability
from .integrations_setup import WRITE_GUARDS, _audit, _managed_refused

KIND = "admin.execution_target"
router = APIRouter(prefix="/api/environments", tags=["environments"])

Name = Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_STATUS = {"target_missing": 404, "target_config_invalid": 503}


class ChosenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: StrictStr = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class TargetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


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
    return target_config.view(getattr(orch, "sandbox", None), _last_used(orch))


@router.get("/targets", dependencies=[Depends(admin_guard)])
async def list_targets():
    try:
        return nocache_json(await asyncio.to_thread(_shown, get_orch()))
    except TargetConfigError as refused:
        return _refusal(refused)
    except SettingsUnreadable:
        return _unreadable()


async def _change(req: Request, op: str, name: str, plan: Callable[[], dict], said: str):
    """Admit one change (the target as it is, the kernel, the audit log), save it, and answer with all targets."""
    from agents.core.autonomy.mode import locked_settings_write
    from agents.core.settings_db import put_category
    from agents.core.settings_lock import SettingsLockBusy

    from .security import _admin_kernel_denial

    orch = get_orch()
    try:
        await asyncio.to_thread(plan)
        denied = _admin_kernel_denial(orch, KIND, "admin:execution_target", {"op": op, "target": name},
                                      presented_capability(req))
        if denied is not None:
            return nocache_json({"ok": False, "reason": "kernel_denied",
                                 "detail": f"The action kernel refused it: {denied}"}, status_code=403)
        try:
            await _audit(said, "execution_target_change", required=True)
        except Exception:
            return nocache_json({"ok": False, "reason": "audit_unavailable",
                                 "detail": "The change could not be written to the audit log, so it was not made."}, status_code=503)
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
    return await _change(req, "switch", name, lambda: target_config.plan(name, enabled=body.enabled),
                         f"execution target {name}: enabled={str(body.enabled).lower()}")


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
