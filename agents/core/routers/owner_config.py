"""H268/H632 — change one configuration value by name, and the map of where they all live.

Owner/admin only (``admin_guard``) on every route, reads included; a write also needs this
origin (``integrations_setup.same_origin_write``), and a malformed body is answered without
its content (``_QuietRoute``), so it cannot echo a key. The rules live in
``agents/core/owner_config.py`` (the same ones ``nerva config set|unset`` uses) and
``agents/core/config_map.py``:

* ``GET  /api/admin/config/names`` — every variable this path sets: whether it is set, where,
  what it takes, when a change applies; and what still waits for a restart.
* ``PUT  /api/admin/config/value`` — ``{"name", "value"}`` for a setting (``category.key``) or
  a variable; the acknowledgements a provider asks for are flags beside them.
* ``POST /api/admin/config/unset`` — ``{"name"}``: back to its declared value, or out of the
  file and store that hold it.
* ``POST /api/admin/config/reload`` — bring the running hub to what the files and stores hold
  now, for those names: what changed, what went, what needs a restart.
* ``GET  /api/admin/config/map`` — the source map (H632) and this profile's effective view;
  locations by name, secrets as set or not set.

A setting is written by the settings route's own handler, so its validation, pins, selection
guards, retention approval and audit row are the same.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from agents.core import owner_config as core
from agents.core.app_state import get_orch
from agents.core.managed_scope import ManagedRefused
from agents.core.routers._deps import admin_guard
from agents.core.routers.integrations_setup import _QuietRoute, same_origin_write
from agents.core.web_helpers import nocache_json

logger = logging.getLogger("jarvis.routers.owner_config")

router = APIRouter(route_class=_QuietRoute, tags=["config"])

WRITE_GUARDS = [Depends(admin_guard), Depends(same_origin_write)]
NEXT_USE = "saved; the hub uses it the next time it looks for its models"
QUEUED = "not changed yet: it waits for your approval in Approvals"
_KIND_TAKES = {"toggle": "on or off", "number": "a number", "slider": "a number", "json": "a JSON value"}


class ValueBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr = Field(min_length=1, max_length=256)
    value: Any
    same_key: StrictBool = False
    acknowledge_training: StrictBool = False
    confirm_expensive: StrictBool = False


class NameBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: StrictStr = Field(min_length=1, max_length=256)
    acknowledge_training: StrictBool = False
    confirm_expensive: StrictBool = False


class ReloadBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def _audit_log():
    orch = get_orch()
    return getattr(orch, "audit", None) if orch is not None else None


async def _refused(exc: Exception, name: str) -> JSONResponse:
    """The refusal as an answer, on the audit log by name (never the value)."""
    from agents.core import settings_audit

    action = "config_value_refused"
    if isinstance(exc, ManagedRefused):
        body, status, code, action = exc.payload(), 409, "managed", "settings_managed_refused"
    else:
        body, status, code = exc.payload(), exc.status, exc.code
    await asyncio.to_thread(settings_audit.record, _audit_log(),
                            f"config: write of {core._plain(name)} refused ({code})", action)
    return nocache_json(body, status_code=status)


async def _apply_live(name: str) -> str | None:
    """Rebuild what holds a value in memory: a provider key's (the model router, the web
    search plugin), an account app's (the sign-in links, the Spotify plugin). None when
    nothing did; ``next use`` when the router could not be rebuilt."""
    from agents.core import integrations_catalog as catalog
    from agents.core.routers import integrations_setup

    if (app := core.app_of(name)) is not None:
        integrations_setup._apply_app(app)
        return "now"

    answers = [await integrations_setup._apply_live(entry) for entry in await asyncio.to_thread(catalog.entries)
               if name in entry.keys]
    return "next use" if "next use" in answers else (answers[0] if answers else None)


async def _put_setting(target: core.Target, value: Any, body) -> JSONResponse:
    from agents.core.routers import admin

    if target.path:
        whole = f"{target.category}.{target.key}"
        return nocache_json({"error": "whole_setting", "name": whole,
                             "detail": f"send the whole value of {whole} here; `nerva config set` changes one "
                                       "entry inside it"}, status_code=422)
    answer = await admin.admin_put_category(target.category, admin.AdminPutBody(
        values={target.key: value}, confirm_expensive=body.confirm_expensive,
        acknowledge_training=body.acknowledge_training))
    status, reply = 200, answer
    if isinstance(answer, JSONResponse):
        status, reply = answer.status_code, json.loads(bytes(answer.body))
    if status == 200:
        changed = not (reply.get("skipped") or reply.get("unchanged") or reply.get("managed"))
        counts = ((reply.get("applies") or {}).get(f"{target.category}.{target.key}") or {
            "when": target.applies, "text": core.APPLIES_TEXT[target.applies]})
        applies = {"now": core.APPLIES_TEXT[core.NOW], "next use": NEXT_USE}.get(
            reply.get("applied"), counts["text"])
        reply = {**reply, "ok": True, "name": target.name, "lane": target.lane, "changed": changed,
                 "secret": target.secret, "stored_in": core.STORED_IN[core.SETTING],
                 "restart_required": counts["when"] == core.RESTART,
                 "applies": applies}
        winner = await asyncio.to_thread(
            lambda: core.outranked_by(target.category, target.key, core.live_environ()))
        if winner:
            reply["outranked_by"] = winner
    elif status == 202:         # H262: a retention that deletes deeper is a card, not a write
        reply = {**reply, "ok": True, "name": target.name, "lane": target.lane, "changed": False,
                 "restart_required": False, "applies": QUEUED}
    return nocache_json(reply, status_code=status)


def _typed(target: core.Target, value: Any) -> Any:
    """A text read by the setting's kind, as the terminal reads it; any other JSON value as sent."""
    from agents.core import settings_db

    kind = str(settings_db._SPEC[(target.category, target.key)].get("kind", "text"))
    try:
        return core.typed(value, kind) if isinstance(value, str) else value
    except (ValueError, RecursionError):
        raise core.Refused("invalid_value", f"{target.name}: it takes {_KIND_TAKES.get(kind, kind)}",
                           name=target.name) from None


@router.get("/api/admin/config/names", dependencies=[Depends(admin_guard)])
async def config_names():
    rows = await asyncio.to_thread(lambda: core.listing(core.live_environ()))
    return nocache_json({"names": rows, "pending_restart": core.pending_restart()})


@router.get("/api/admin/config/map", dependencies=[Depends(admin_guard)])
async def config_map_view():
    from agents.core import config_map

    view = await asyncio.to_thread(lambda: config_map.effective(core.live_environ()))
    return nocache_json({"map": config_map.the_map(), "effective": view})


@router.put("/api/admin/config/value", dependencies=WRITE_GUARDS)
async def config_value_put(body: ValueBody):
    try:
        target = await asyncio.to_thread(core.resolve, body.name)
        if target.lane == core.SETTING:
            return await _put_setting(target, _typed(target, body.value), body)
        out = await asyncio.to_thread(
            lambda: core.set_value(target, body.value, environ=core.live_environ(), audit=_audit_log(), live=True,
                                   surface="hud", acknowledge_training=body.acknowledge_training,
                                   confirm_expensive=body.confirm_expensive, same_key=body.same_key))
    except (core.Refused, ManagedRefused) as exc:
        return await _refused(exc, body.name)
    if await _apply_live(target.name) == "next use":
        out["applies"] = NEXT_USE
    return nocache_json({"ok": True, **out})


@router.post("/api/admin/config/unset", dependencies=WRITE_GUARDS)
async def config_value_unset(body: NameBody):
    from agents.core import settings_db

    try:
        target = await asyncio.to_thread(core.resolve, body.name)
        if target.lane == core.SETTING:
            declared = copy.deepcopy(settings_db._SPEC[(target.category, target.key)].get("value"))
            return await _put_setting(target, declared, body)
        out = await asyncio.to_thread(lambda: core.unset_value(target, environ=core.live_environ(),
                                                               audit=_audit_log(), live=True, surface="hud"))
    except (core.Refused, ManagedRefused) as exc:
        return await _refused(exc, body.name)
    await _apply_live(target.name)
    return nocache_json({"ok": True, **out})


@router.post("/api/admin/config/reload", dependencies=WRITE_GUARDS)
async def config_reload(_body: ReloadBody):
    from agents.core import settings_audit
    from agents.core.settings_lock import SettingsLockBusy

    try:
        out = await asyncio.to_thread(core.reload)
    except SettingsLockBusy as exc:
        return nocache_json({"error": "busy", "detail": f"nothing was reloaded: {exc}"}, status_code=409)
    for name in [*out["changed"], *out["removed"]]:
        await _apply_live(core.resolve(name).name)
    if out["count"]:
        await asyncio.to_thread(settings_audit.record, _audit_log(),
                                f"config: reloaded {out['changed']}, removed {out['removed']}", "config_reloaded")
    return nocache_json({"ok": True, **out})
