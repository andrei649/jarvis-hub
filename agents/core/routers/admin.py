"""Admin endpoints — extracted from web.py (CLN-3).

Covers the admin-guarded `/api/admin/*` control surface, EXCEPT the two
sub-domains that live elsewhere: `/api/admin/mcp*` (MCP domain, still inline in
web.py) and `/api/admin/widgets*` (the `secrets.py` router). What's here:

* settings read/write/reseed (`/api/admin/settings*`),
* env inspection (`/api/admin/env`, secret-masked),
* the security audit-log page (`/api/admin/audit`),
* session-memory clear (`/api/admin/memory/clear`),
* agent stats + APM + admin charts (`/api/admin/agents/stats`, `/apm`, `/stats`),
* prompt version control (`/api/admin/prompts/*`, H10.22),
* the per-agent override write (`PUT /api/admin/agents/{id}`),
* the local-backend connectivity probe (`/api/admin/llm/test`).

Every route keeps its original `dependencies=[Depends(admin_guard)]` guard.

State handling (established CLN-3 unblock policy):
* The settings-DB functions `get_all`/`get_category`/`put_category`/`init_db`
  are leaf imports from `core.settings_db` (no web edge).
* `_svs` (the SOUL version store accessor) and `_SECRET_HINTS` were used only by
  this domain in web.py (grep-confirmed), so they move here verbatim — `_svs`
  now resolves the orchestrator through `get_orch()`.
* One agent's own model and switch are the setting `llm.agent_overrides` (H260,
  `core.agent_overrides`); `admin_agents_put` writes it like any other setting.
* `apm_summary`, `get_metrics`/`_circuit_breakers` are leaf
  imports (cost/resilience modules), unchanged from web.py.
"""

import asyncio
import hmac
import json
import logging
import os
import secrets
import sqlite3
import statistics
import time
from collections import defaultdict
from functools import partial
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, ValidationError

from agents.core import owner_clock
from agents.core import secret_refs
from agents.core.app_state import get_orch
from agents.core.env_provenance import SECRET_HINTS, masked
from agents.core.log_safe import log_safe
from agents.core.paths import data_path
from agents.core.routers._deps import admin_guard, edited_profile
from agents.core.security.log_redaction import scrub_record
from agents.core.web_helpers import mask_secret, nocache_json, read_bounded_body, safe_reflect

logger = logging.getLogger("jarvis.web")

# Settings-DB functions are leaf imports (no edge back into web.py).
from agents.core.settings_db import (
    get_all,
    get_category,
    get_value,
    put_category,
    route_only_problems,
    validate_category,
)
from agents.core.security.types import SecurityEvent, SecurityEventType
from agents.core.security.token_store import SCOPES, get_token_store

router = APIRouter(tags=["admin"])


# Substrings that mark an env var as sensitive — its value is masked in
# /api/admin/env so keys/tokens/secrets are never returned in clear text. One list,
# in env_provenance: the settings plane uses it too (H255: which variables a setting
# may name).
_SECRET_HINTS = SECRET_HINTS


@router.get("/api/admin/settings", dependencies=[Depends(admin_guard)])
async def admin_get_all():
    # H253 — a set credential setting reads as the mask here, never its value.
    from agents.core import settings_db

    return settings_db.view_groups(get_all())


@router.get("/api/admin/settings/export", dependencies=[Depends(admin_guard)])
async def admin_export_settings():
    """H157 — the declared settings as JSON for another box. Secrets, values that look
    like credentials and settings that hold credentials by design are left out and
    named in ``excluded``. Registered before ``/{category}`` so it is never read as one."""
    from agents.core import settings_db

    doc = await asyncio.to_thread(settings_db.export_settings)
    resp = nocache_json(doc)
    resp.headers["Content-Disposition"] = 'attachment; filename="nerva-settings.json"'
    return resp


@router.get("/api/admin/settings/resets", dependencies=[Depends(admin_guard)])
async def admin_settings_resets():
    """H259 — the recorded resets, newest first: when, which scope, which settings (never
    their values) and whether each was undone. Registered before ``/{category}``."""
    from agents.core import settings_db

    return nocache_json({"resets": await asyncio.to_thread(settings_db.list_resets)})


@router.get("/api/admin/settings/{category}", dependencies=[Depends(admin_guard)])
async def admin_get_category(category: str):
    from agents.core import settings_db

    items = get_category(category)
    if not items:
        return JSONResponse({"error": f"unknown category: {safe_reflect(category)}"}, status_code=404)
    return {category: settings_db.view_rows(category, items)}       # H253: a credential as the mask


class AdminPutBody(BaseModel):
    values: dict
    # H378 — a model choice a selection guard asks about is stored only with the owner's
    # explicit clearance (a literal true), never kept for the next choice.
    confirm_expensive: StrictBool = False
    acknowledge_training: StrictBool = False


def _audited_values(category: str, values: dict) -> str:
    """AUD-8 — ``key=value`` for the choice-kind keys (``settings_audit.audited_values``,
    the wording the offline CLI writes too)."""
    from agents.core import settings_audit

    return settings_audit.audited_values(category, values)


async def _audit_row(preview: str, action: str, category: str) -> None:
    orch = get_orch()
    audit = getattr(orch, "audit", None) if orch else None
    if audit is None:
        return
    try:
        await asyncio.to_thread(audit.log, SecurityEvent(
            event_type=SecurityEventType.SETTINGS_CHANGE,
            timestamp=time.time(),
            content_preview=preview,
            action_taken=action,
        ))
    except Exception:
        # log_safe (not safe_reflect) is the recognized py/log-injection sanitizer:
        # it strips CR/LF so a hostile category can't forge log lines.
        logger.warning("failed to audit settings change for %s", log_safe(category))


async def _audit_settings_change(category: str, keys: list, values: dict | None = None) -> None:
    """AUD-8: record a settings write in the audit log — the changed KEY NAMES, and the
    new value only for a key whose kind is a choice (a switch, a list pick, a number),
    never a secret or free text, so the row can't leak a secret that was just set."""
    from agents.core import settings_audit

    await _audit_row(settings_audit.change_preview(category, keys, values), settings_audit.ACTION, category)


async def _managed_refusal(exc: Exception, category: str) -> JSONResponse:
    """G1 — a write the managed layer refused: 409 naming the settings and the file that
    pins them (or why no write may happen at all), audited by name."""
    payload = exc.payload()
    await _audit_row(f"settings.{category} write refused: {payload['managed']} {payload['detail']}",
                     "settings_managed_refused", category)
    return nocache_json(payload, status_code=409)


def _is_managed_refusal(exc: Exception) -> bool:
    from agents.core.managed_scope import ManagedRefused

    return isinstance(exc, ManagedRefused)


def _selection_write_refusal(exc: Exception) -> JSONResponse:
    from agents.core.llm.provider_selection import SelectionConflict
    from agents.core.llm.providers.selection_gates import SelectionBusy, SelectionUnavailable

    if isinstance(exc, SelectionConflict):
        return nocache_json({'error': 'selection_stale', 'detail': 'retry the changed provider/model choice'},
                            status_code=409)
    if isinstance(exc, SelectionBusy):
        return nocache_json({'error': 'selection_busy'}, status_code=409)
    if isinstance(exc, SelectionUnavailable):
        return nocache_json({'error': 'selection_unavailable'}, status_code=503)
    if (isinstance(exc, sqlite3.OperationalError)
            and getattr(exc, 'sqlite_errorcode', None) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}):
        return nocache_json({'error': 'settings_busy'}, status_code=409)
    from agents.core.settings_lock import SettingsLockBusy

    if isinstance(exc, SettingsLockBusy):      # another process (the CLI) holds the write lock
        return nocache_json({'error': 'settings_busy'}, status_code=409)
    raise exc


async def _drain_settings_write(fn, *args, **kwargs):
    """A cancelled request waits for its already-started durable write outcome.

    H484: every settings write (a category PUT, an import, a reset, a reseed, an undo)
    runs under the approval-mode lock and brings the live policy to what the store then
    holds before the lock is released (``autonomy.mode.locked_settings_write``)."""
    from agents.core.autonomy.mode import locked_settings_write

    task = asyncio.create_task(asyncio.to_thread(locked_settings_write, get_orch(), fn, *args, **kwargs))
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


class TaskModelEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    task: str = Field(min_length=1, max_length=64)
    model: str | None = Field(max_length=256)
    # H261: the local server of the task; left out, it follows the one that serves the chat.
    provider: Literal["lm-studio", "ollama"] | None = None


# A tab from a previous hub must review the new profile even on the same port.
_TASK_VIEW_KEY = secrets.token_bytes(32)


def _displayable_model(value):
    from agents.core.llm.fallback_settings import displayable_model_id

    return displayable_model_id(value)


def _model_label(value):
    """The file name of a withheld ID (a server that names its model by path), or None."""
    name = value.replace("\\", "/").rstrip("/").rpartition("/")[2] if isinstance(value, str) else ""
    return name if _displayable_model(name) else None


def _task_view(identity):
    from agents.core import settings_db
    from agents.core.llm.auxiliary_text import TASK_SERVERS, AuxiliaryConfigError, auxiliary_settings, server_url
    from agents.core.llm.base import LMStudioBackend, OllamaBackend
    from agents.core.llm.model_roles import public_local_origin

    profile, scope = identity
    if not profile or scope not in {"named", "custom", "default"}:
        raise AuxiliaryConfigError("unknown running profile")
    saved, tasks = auxiliary_settings()
    router_ = getattr(get_orch(), "llm_router", None)
    active = getattr(router_, "active_model", None) or None
    try:
        backend = getattr(router_, "local_backend", None)
    except RuntimeError:
        backend = None
    provider = {LMStudioBackend: "lm-studio", OllamaBackend: "ollama"}.get(type(backend))
    origin = public_local_origin(backend.base_url) if provider else None
    # H261: only a server on this machine may be named for a task. Nothing is contacted.
    servers = {name: public_local_origin(server_url(router_, name)) or None for name in TASK_SERVERS}
    for row in tasks:
        row["origin"] = servers[row["provider"]] if row["provider"] else origin or None
    # One ID the view may not echo is withheld on its own; the rest stays reviewable and
    # a withheld override stays clearable (the revision still covers the real values).
    actual = [active, [row["model"] for row in tasks]]
    for row in tasks:
        if row["model"] is not None and not _displayable_model(row["model"]):
            row.update(model=None, withheld=True, label=_model_label(row["model"]))
    view = {"profile": profile, "scope": scope, "active_model": active, "tasks": tasks,
            "provider": provider, "origin": origin or None,
            "servers": [{"provider": name, "origin": place} for name, place in servers.items()]}
    if active is not None and not _displayable_model(active):
        view.update(active_model=None, active_model_withheld=True, active_model_label=_model_label(active))
    payload = json.dumps([str(settings_db.DB_PATH), saved, view, actual], sort_keys=True).encode()
    view["revision"] = hmac.digest(_TASK_VIEW_KEY, payload, "sha256").hex()
    return view, saved


def _edit_task_model(identity, edit):
    # Called inside the same cross-process lock as CLI settings edits. Compare
    # before merging one leaf, so a stale tab cannot replace another task.
    view, saved = _task_view(identity)
    row = next((r for r in view["tasks"] if r["task"] == edit.task), None)
    if row is None:
        return nocache_json({"error": "invalid_task_model"}, status_code=422)
    if edit.revision != view["revision"] or row["source"] in {"managed setting", "environment"}:
        return nocache_json({"error": "review_task_models"}, status_code=409)
    if edit.model is None and edit.provider is None:
        saved.pop(edit.task, None)
    elif _displayable_model(edit.model):
        if edit.provider and not any(s["provider"] == edit.provider and s["origin"] for s in view["servers"]):
            return nocache_json({"error": "server_not_local", "detail": (
                "The hub's address for this server is not on this machine, so no background task can be sent to it by "
                "name. Set its address under Settings; nothing was saved.")}, status_code=422)
        saved[edit.task] = {"provider": edit.provider, "model": edit.model} if edit.provider else edit.model
    else:
        return nocache_json({"error": "invalid_task_model"}, status_code=422)
    values = {"auxiliary_models": saved}
    if edit.model is None and edit.provider is None:
        # A removal keeps part of what was read: another older choice that the write rule
        # refuses must not keep this one from being cleared.
        from agents.core.llm.auxiliary_text import auxiliary_models_problem

        invalid = auxiliary_models_problem(saved, stored=True)
    else:
        invalid = validate_category("llm", values)
    if invalid or route_only_problems("llm", values):
        return nocache_json({"error": "invalid_task_model"}, status_code=422)
    if edit.model is not None or edit.provider is not None:
        refused = _confirm_choices(values, confirm_expensive=False, acknowledge_training=False, surface="task models",
                                   current=lambda key: get_value("llm", key))
        if refused is not None:
            return refused
    if put_category("llm", values) != (1, []):
        return nocache_json({"error": "review_task_models"}, status_code=409)
    return None


@router.get("/api/admin/task-models", dependencies=[Depends(admin_guard)])
async def admin_task_models(request: Request):
    """Show local task choices in the running profile without contacting a model."""
    identity = getattr(request.app.state, "runtime_profile", (None, None))
    try:
        view, _ = await asyncio.to_thread(_task_view, identity)
    except (ValueError, RuntimeError, OSError, sqlite3.Error):
        return nocache_json({"error": "task_models_unavailable"}, status_code=503)
    from agents.core.llm.auxiliary_routes import last_failures

    for row in view["tasks"]:       # outside the revision: what happened never makes a tab stale
        row["failures"] = last_failures(row["task"])
    return nocache_json(view)


@router.put("/api/admin/task-models", dependencies=[Depends(admin_guard), Depends(edited_profile)], openapi_extra={
    "requestBody": {"required": True, "content": {"application/json": {"schema": TaskModelEdit.model_json_schema()}}},
})
async def admin_edit_task_model(request: Request):
    """Update one reviewed override. A null model restores normal resolution."""
    return await _reviewed_model_write(request, TaskModelEdit, _edit_task_model, admin_task_models,
                                       "auxiliary_models", "task_models", "invalid_task_model")


async def _reviewed_model_write(request, schema, apply, read, key, section, invalid):
    from agents.core.managed_scope import ManagedRefused
    from agents.core.settings_lock import SettingsLockBusy

    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        return nocache_json({"error": "json_required"}, status_code=415)
    raw = await read_bounded_body(request, 4096)
    if raw is None:
        return nocache_json({"error": "request_too_large"}, status_code=413)
    try:
        edit = schema.model_validate_json(raw)
    except ValidationError:
        return nocache_json({"error": invalid}, status_code=422)
    identity = getattr(request.app.state, "runtime_profile", (None, None))
    try:
        refused = await _drain_settings_write(apply, identity, edit)
    except SettingsLockBusy:
        return nocache_json({"error": "settings_busy"}, status_code=409)
    except (ValueError, RuntimeError, OSError, sqlite3.Error):
        return nocache_json({"error": f"{section}_unavailable"}, status_code=503)
    except ManagedRefused:
        await _audit_row(f"Managed {section} edit refused", "settings_managed_refused", "llm")
        return nocache_json({"error": f"review_{section}"}, status_code=409)
    if refused is not None:
        return refused
    await _audit_settings_change("llm", key(edit) if callable(key) else [key])
    return await read(request)


def _confirm_choices(values, *, confirm_expensive, acknowledge_training, surface, current):
    """Run the model-selection guards (H378) for a reviewed write: None, or the refusal."""
    from agents.core.llm import local_fitness
    from agents.core.llm import selection_guards as sg

    choices = sg.choices_from_settings("llm", values, current)
    local_fitness.prepare_sync(choices)
    try:
        findings = sg.enforce(choices,
                              confirm_expensive=confirm_expensive, acknowledge_training=acknowledge_training)
        sg.record(findings, surface)
    except sg.SelectionRefused as refused:
        return nocache_json(refused.payload(), status_code=409)
    except sg.ConsentNotRecorded as exc:
        return nocache_json({"error": "consent_not_recorded", "detail": str(exc)}, status_code=503)
    return None


class AuxiliaryRouteEdit(BaseModel):
    """H379 - one task's provider pin. ``provider: null`` brings the task back to this machine;
    an empty ``model`` takes the provider's own cheap (or image-reading) default."""

    model_config = ConfigDict(extra="forbid", strict=True)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    task: str = Field(min_length=1, max_length=64)
    provider: str | None = Field(max_length=64)
    model: str = Field(default="", max_length=256)
    acknowledge_egress: bool = False
    confirm_expensive: bool = False
    acknowledge_training: bool = False


def _auxiliary_usage(agents: dict, task: str) -> dict | None:
    """What the ledger holds for one task, whatever row its caller charges."""
    from agents.core.llm.auxiliary_routes import ledger_name

    names = {"review": ("background_review",), "oneshot": (ledger_name(task), "btw")}.get(task, (ledger_name(task),))
    rows = [agents[name] for name in names if name in agents]
    if not rows:
        return None
    return {"calls": sum(int(r.get("calls", 0)) for r in rows),
            "unmeasured_calls": sum(int(r.get("unmeasured_calls", 0)) for r in rows),
            "unpriced_calls": sum(int(r.get("unpriced_calls", 0)) for r in rows),
            "input_tokens": sum(int(r.get("input_tokens", 0)) for r in rows),
            "output_tokens": sum(int(r.get("output_tokens", 0)) for r in rows),
            "cost_usd": round(sum(float(r.get("cost_usd", 0.0)) for r in rows), 6),
            "ledger": list(names)}


def _auxiliary_view(identity):
    from agents.core import cost_tracker, settings_db
    from agents.core.llm import auxiliary_routes as routes

    local, _ = _task_view(identity)
    saved, pinned = routes.saved_routes()
    if any(row["model"] and not _displayable_model(row["model"]) for row in saved.values()):
        raise ValueError("unavailable background model")
    providers = routes.provider_choices()
    by_id = {row["id"]: row for row in providers}
    tasks = []
    for task in (*(row["task"] for row in local["tasks"]), routes.VISION):
        own = next((row for row in local["tasks"] if row["task"] == task), None)
        # The environment's vision settings win over a saved choice, so they are what is shown.
        by_environment = task == routes.VISION and routes.vision_from_environment()
        route = None if by_environment else saved.get(task)
        row = {"task": task, "cloud_allowed": task not in routes.LOCAL_ONLY,
               "local_only_reason": routes.LOCAL_ONLY.get(task, ""), "sends": routes.SENDS.get(task, ""),
               "managed": task in pinned, "local": own, "by_environment": by_environment,
               "saved": task in saved}
        if route is not None:
            provider = by_id.get(route["provider"], {})
            model = route["model"] or routes.default_model(task, route["provider"]) or None
            row.update(provider=route["provider"], model=model, base_url=provider.get("base_url", ""),
                       auto=False, egress=True, provider_default=not route["model"],
                       source="managed setting" if task in pinned else "profile")
        elif own is not None:
            row.update(provider=own["provider"] or local["provider"], model=own["model"], base_url=own["origin"] or "",
                       auto=own["model"] is None and not own.get("withheld"), egress=False, provider_default=False,
                       source=own["source"])
        else:
            row.update(_vision_row())
        tasks.append(row)
    view = {"profile": local["profile"], "scope": local["scope"], "active_model": local["active_model"],
            "local_provider": local["provider"], "tasks": tasks, "providers": providers}
    payload = json.dumps([str(settings_db.DB_PATH), local["revision"], saved, view], sort_keys=True).encode()
    view["revision"] = hmac.digest(_TASK_VIEW_KEY, payload, "sha256").hex()
    # Below the revision: what already happened never makes a tab stale.
    agents = cost_tracker.get_summary()["agents"]
    orch = get_orch()
    router_, setting = getattr(orch, "llm_router", None), getattr(orch, "get_setting", None)
    for row in tasks:
        off = routes.features_off(row["task"], setting) if callable(setting) else ()
        row["hold"] = (routes.standing_hold(router_, row["task"], row["provider"], row["model"] or "", off=off)
                       if row["task"] in saved else None)
        row["hold_text"] = routes.hold_text(row["hold"], off)
        row["usage"] = _auxiliary_usage(agents, row["task"])
        row["failures"] = routes.last_failures(row["task"])
        last = routes.last_outcome(row["task"])
        row["last"] = None if last is None else {
            "route": last["route"], "reason": last["reason"], "at": last["at"],
            "text": routes.HOLDS.get(last["reason"], "")}
    return view, saved


def _vision_row() -> dict:
    """The vision role as the environment sets it (nothing is saved for it)."""
    from agents.core.llm import model_roles
    from agents.core.llm.auxiliary_routes import public_origin

    row = model_roles.describe(only="vision")[0]
    model = row.get("model") or None
    if model is not None and not _displayable_model(model):
        model = None
    on = bool(row.get("configured"))
    return {"provider": row.get("provider") or None, "model": model,
            "base_url": public_origin(row.get("base_url")), "auto": not on,
            "egress": on and row.get("local") is False, "provider_default": False,
            "source": "environment" if on else "off"}


def _edit_auxiliary_route(identity, edit):
    """Under the settings lock: compare, check, record the consent, then store one leaf."""
    from agents.core.llm import selection_guards as sg

    view, saved = _auxiliary_view(identity)
    row = next((r for r in view["tasks"] if r["task"] == edit.task), None)
    invalid = nocache_json({"error": "invalid_auxiliary_route"}, status_code=422)
    if row is None:
        return invalid
    if edit.revision != view["revision"] or row["managed"]:
        return nocache_json({"error": "review_auxiliary_routes"}, status_code=409)
    if row["by_environment"] and not (edit.provider is None and row["saved"]):
        return nocache_json({"error": "environment_decides", "detail": (
            "The JARVIS_ROLE_VISION_* or JARVIS_VLM_* variables in the environment decide who reads images. "
            "Change them there and restart; nothing was saved.")}, status_code=409)
    if edit.provider is None:
        saved.pop(edit.task, None)
    else:
        if not row["cloud_allowed"]:
            return nocache_json({"error": "local_only_task", "detail": row["local_only_reason"]}, status_code=422)
        if edit.model and not _displayable_model(edit.model):
            return invalid
        saved[edit.task] = {"provider": edit.provider, "model": edit.model}
    # Not route_only_problems: this is the route those rows are changed in.
    problems = validate_category("llm", {"auxiliary_routes": saved})
    if problems:
        return nocache_json({"error": "invalid_auxiliary_route", "detail": problems[0]}, status_code=422)
    if edit.provider is not None:
        if not edit.acknowledge_egress:
            return nocache_json({"error": "acknowledge_egress", "detail": row["sends"]}, status_code=409)
        orch = get_orch()
        choices = sg.choices_from_settings(
            "llm", {"auxiliary_routes": {edit.task: saved[edit.task]}}, lambda key: None)
        try:
            findings = sg.enforce(choices, confirm_expensive=edit.confirm_expensive,
                                  acknowledge_training=edit.acknowledge_training)
            sg.record(findings, "background route", getattr(orch, "audit", None) if orch else None)
        except sg.SelectionRefused as refused:
            return nocache_json(refused.payload(), status_code=409)
        except sg.ConsentNotRecorded as exc:
            return nocache_json({"error": "consent_not_recorded", "detail": str(exc)}, status_code=503)
    if put_category("llm", {"auxiliary_routes": saved}) != (1, []):
        return nocache_json({"error": "review_auxiliary_routes"}, status_code=409)
    logger.info("background route set: task=%s provider=%s", edit.task, edit.provider or "local")
    return None


@router.get("/api/model/auxiliary", dependencies=[Depends(admin_guard)])
async def model_auxiliary(request: Request):
    """H379 - every background task with its provider, model and address (or auto), why it
    may stay local, and what it has used. No model is contacted and no key is returned."""
    identity = getattr(request.app.state, "runtime_profile", (None, None))
    try:
        view, _ = await asyncio.to_thread(_auxiliary_view, identity)
    except (ValueError, RuntimeError, OSError, sqlite3.Error):
        return nocache_json({"error": "auxiliary_routes_unavailable"}, status_code=503)
    return nocache_json(view)


@router.put("/api/model/auxiliary", dependencies=[Depends(admin_guard)], openapi_extra={
    "requestBody": {"required": True,
                    "content": {"application/json": {"schema": AuxiliaryRouteEdit.model_json_schema()}}},
})
async def model_auxiliary_edit(request: Request):
    """H379 - give one background task a cloud provider, or bring it back to this machine.
    409 names what the owner has not yet acknowledged; nothing is stored until then."""
    return await _reviewed_model_write(request, AuxiliaryRouteEdit, _edit_auxiliary_route, model_auxiliary,
                                       "auxiliary_routes", "auxiliary_routes", "invalid_auxiliary_route")


class FallbackEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    rows: list[dict[str, str]] = Field(max_length=4)
    acknowledge_context: bool
    # H374: needed when a cloud model is added to the list.
    acknowledge_cloud: bool = False
    confirm_expensive: bool = False
    acknowledge_training: bool = False


def _fallback_view(identity, task=None):
    """The conversation's list, or with *task* that background task's own one (H635)."""
    from agents.core import managed_scope, settings_db
    from agents.core.llm.auxiliary_text import server_url, task_provider
    from agents.core.llm.base import LMStudioBackend, OllamaBackend
    from agents.core.llm.fallback_settings import (
        fallback_problem,
        read_auxiliary_fallbacks,
        read_local_fallbacks,
        task_model_pinned,
        task_pinned,
        wire_model,
    )
    from agents.core.llm.model_roles import public_local_origin

    profile, scope = identity
    if not profile or scope not in {"named", "custom", "default"}:
        raise ValueError("unknown running profile")
    policy = managed_scope.scope()
    if task is None:
        rows = read_local_fallbacks(current=policy)
        managed = managed_scope.setting_pin("llm", "local_fallbacks", policy) is not None
    else:
        rows = read_auxiliary_fallbacks(current=policy).get(task, [])
        managed = task_pinned("auxiliary_fallbacks", task, current=policy)
    router_ = getattr(get_orch(), "llm_router", None)
    try:
        native = getattr(router_, "local_backend", None)
    except RuntimeError:
        native = None
    provider = {LMStudioBackend: "lm-studio", OllamaBackend: "ollama"}.get(type(native))
    endpoint = native.base_url if provider else ""
    if task is not None and (named := task_provider(task)) is not None:       # H261
        provider, endpoint = named, server_url(router_, named)
    origin = public_local_origin(endpoint) or None
    # Match the primary used by local_fallback._choices, even if discovery
    # has a different display name. Never include a private endpoint path.
    primary = (getattr(router_, "_local_model", None) if task is None else _task_primary(router_, task)) or None
    # A saved row the view may not echo is withheld and counted; the next save drops it.
    saved_rows, rows = rows, [row for row in rows if _displayable_model(row["model"])]
    hidden_primary = primary if primary is not None and not _displayable_model(primary) else None
    if hidden_primary is not None:
        primary = None
    manager = getattr(router_, "model_manager", None)
    blocked = None
    if not origin or not primary or fallback_problem([{"provider": provider, "origin": origin, "model": primary}]):
        blocked = "no_local_route"
    elif task is None and manager is not None and getattr(manager, "enabled", True):
        blocked = "residency_manager"
    elif (managed_scope.setting_pin("llm", "default_model", policy) is not None if task is None
          else task_model_pinned(task, current=policy)):
        blocked = "pinned_primary"
    view = {"profile": profile, "scope": scope, "provider": provider, "origin": origin,
            "primary": primary, "managed": managed, "blocked": blocked, "rows": rows}
    if task is not None:
        view.update(_task_fallback_terms(task))
    if blocked != "no_local_route":
        view["primary_row"] = _saved_selectors(view).get(wire_model(provider, primary))
    if hidden_primary is not None:
        view.update(primary_withheld=True, primary_label=_model_label(hidden_primary))
    if len(rows) != len(saved_rows):
        view["withheld_rows"] = len(saved_rows) - len(rows)
    payload = json.dumps([str(settings_db.DB_PATH), endpoint, view, saved_rows, hidden_primary],
                         sort_keys=True).encode()
    view["revision"] = hmac.digest(_TASK_VIEW_KEY, payload, "sha256").hex()
    # Below the revision, as in _auxiliary_view: what happened never makes a tab stale.
    from agents.core.llm.auxiliary_routes import last_outcome
    from agents.core.llm.model_rests import Rests

    view["resting"] = Rests().listed()
    view["notes"] = [_row_note(router_, task, row) for row in rows]
    if task is not None:
        view["last"] = last_outcome(task)
    return view


def _task_primary(router_, task):
    from agents.core.llm.auxiliary_text import resolve_auxiliary_model

    return resolve_auxiliary_model(task, None if task == "session_title" else getattr(router_, "active_model", None))


def _task_fallback_terms(task):
    """What a cloud row of this task's list would be sent, or why it cannot have one."""
    from agents.core.llm import auxiliary_routes as routes

    chosen = routes.configured_route(task) if task in routes.CLOUD_TASKS else None
    return {"task": task, "local_only_reason": routes.LOCAL_ONLY.get(task, ""), "sends": routes.SENDS.get(task, ""),
            "chosen": None if chosen is None else {"provider": chosen.provider, "model": chosen.model}}


def _row_note(router_, task, row):
    """Why a row would not be used now whoever is talking, or an empty text."""
    from agents.core.llm import auxiliary_routes as routes
    from agents.core.llm.auxiliary_text import server_url, task_provider
    from agents.core.llm.local_fallback import local_slot
    from agents.core.llm.model_roles import public_local_origin

    if "host" not in row:
        connected = local_slot(router_, row["provider"], row["origin"]) is not None or (
            task is not None and task_provider(task) == row["provider"]
            and public_local_origin(server_url(router_, row["provider"])) == row["origin"])
        return "" if connected else "The hub is not connected to this local server."
    if task is None:
        return ""
    setting = getattr(get_orch(), "get_setting", None)
    off = routes.features_off(task, setting) if callable(setting) else ()
    return routes.hold_text(routes.standing_hold(router_, task, row["provider"], row["model"], off=off), off)


def _saved_selectors(view):
    from agents.core.llm.fallback_settings import wire_model

    return {wire_model(row["provider"], row["model"]): row["model"] for row in view["rows"]
            if "origin" in row and row["provider"] == view["provider"] and row["origin"] == view["origin"]}


async def _fallback_catalog(view):
    from agents.core.llm.fallback_settings import fallback_problem, wire_model
    from agents.core.llm.local_model_inventory import get_local_model_inventory

    if view["blocked"] or view["managed"]:
        return []
    provider = view["provider"]
    saved = _saved_selectors(view)
    active = wire_model(provider, view["primary"])
    choices = {}
    for item in (await get_local_model_inventory())["models"]:
        model = item.get("id")
        if item.get("provider") != provider or item.get("available") is not True or not _displayable_model(model):
            continue
        if fallback_problem([{"provider": provider, "origin": view["origin"], "model": model}]):
            continue
        selector = wire_model(provider, model)
        if selector != active:
            choices.setdefault(selector, saved.get(selector, model))
    return list(choices.values())


def _cloud_fallback_catalog(task=None):
    """Cloud providers with a key on this hub, for a fallback row. No provider is contacted."""
    from agents.core.llm.auxiliary_routes import provider_allowed
    from agents.core.llm.fallback_settings import cloud_fallback_providers, provider_host
    from agents.core.llm.providers import provider_catalog

    known = cloud_fallback_providers()
    rows = []
    for item in provider_catalog():
        usable = item["configured"] and item["id"] in known and (task is None or provider_allowed(task, item["id"]))
        host = provider_host(item["id"]) if usable else ""
        if host:
            models = [m for m in dict.fromkeys(_known_models(item)) if m]
            rows.append({"provider": item["id"], "name": item["display_name"], "host": host, "models": models})
    return rows


def _known_models(item):
    """The provider's declared models and the one already chosen for it, offline."""
    setting = _own_model_setting(item["id"])
    chosen = get_value("llm", setting) if setting else (
        get_value("llm", "compatible_model") if get_value("llm", "compatible_provider") == item["id"] else "")
    from agents.core.llm.fallback_settings import fixed_models
    from agents.core.llm.model_catalog import offered as listed

    offered = fixed_models(item["id"])
    models = (chosen, *(listed(item["id"]) if offered is None else offered))
    return [m for m in models if _displayable_model(m) and (offered is None or m in offered)]


def _edit_fallbacks(identity, edit, task=None):
    from agents.core.llm.fallback_settings import (
        fallback_problem,
        is_cloud_row,
        provider_host,
        read_auxiliary_fallbacks,
        task_list_problem,
        wire_model,
    )

    view = _fallback_view(identity, task)
    if view["managed"] or edit.revision != view["revision"]:
        return nocache_json({"error": "review_local_fallbacks"}, status_code=409)
    rows = edit.rows
    invalid = nocache_json({"error": "invalid_local_fallbacks"}, status_code=422)
    problem = fallback_problem(rows) if task is None else task_list_problem(task, rows)
    if (rows and not edit.acknowledge_context) or problem:
        return invalid
    for row in rows:
        # Keep or remove entries for inactive routes without authorizing new ones there.
        if row in view["rows"]:
            continue
        provider = row["provider"]
        if is_cloud_row(row):
            # The owner accepts one destination; the hub must still send there.
            if (not edit.acknowledge_cloud or not _displayable_model(row["model"])
                    or row["host"] != provider_host(provider)):
                return invalid
            continue
        if (view["blocked"] or provider != view["provider"] or row["origin"] != view["origin"]
                or not _displayable_model(row["model"])
                or wire_model(provider, row["model"]) == wire_model(provider, view["primary"])):
            return invalid
    if task is None:
        before, values = view["rows"], {"local_fallbacks": rows}
        if route_only_problems("llm", values):
            return invalid
    else:       # one task's list changes; the others stay as they are
        before = read_auxiliary_fallbacks()
        values = {"auxiliary_fallbacks": {**{name: kept for name, kept in before.items() if name != task},
                                          **({task: rows} if rows else {})}}
    if validate_category("llm", values):
        return invalid
    refused = _confirm_choices(values, confirm_expensive=edit.confirm_expensive,
                               acknowledge_training=edit.acknowledge_training, surface="fallbacks",
                               current=lambda key: before)
    if refused is not None:
        return refused
    if put_category("llm", values) != (1, []):
        return nocache_json({"error": "review_local_fallbacks"}, status_code=409)
    return None


def _known_task(task):
    """The background task a request names, None for the conversation, or 404."""
    from agents.core.llm.auxiliary_text import _TASKS

    if task and task not in _TASKS:
        raise HTTPException(404, "unknown task")
    return task or None


@router.get("/api/admin/local-fallbacks", dependencies=[Depends(admin_guard)])
async def admin_local_fallbacks(request: Request, include_models: bool = False, task: str = ""):
    """Review the saved order: the conversation's, or with ``task`` that background task's own
    (H635). It also names the models that rest after a failure (H606). Only an explicit catalog
    request lists local models and the cloud providers that have a key."""
    task = _known_task(task)
    identity = getattr(request.app.state, "runtime_profile", (None, None))
    try:
        view = await asyncio.to_thread(_fallback_view, identity, task)
        if include_models:
            view["models"] = await _fallback_catalog(view)
            view["cloud"] = [] if view["managed"] else await asyncio.to_thread(_cloud_fallback_catalog, task)
    except (ValueError, RuntimeError, OSError, sqlite3.Error):
        return nocache_json({"error": "local_fallbacks_unavailable"}, status_code=503)
    return nocache_json(view)


@router.put("/api/admin/local-fallbacks", dependencies=[Depends(admin_guard), Depends(edited_profile)], openapi_extra={
    "requestBody": {"required": True, "content": {"application/json": {"schema": FallbackEdit.model_json_schema()}}},
})
async def admin_edit_local_fallbacks(request: Request, task: str = ""):
    """Replace one reviewed order under the same settings lock as terminal edits."""
    task = _known_task(task)
    key = "local_fallbacks" if task is None else "auxiliary_fallbacks"
    return await _reviewed_model_write(request, FallbackEdit, partial(_edit_fallbacks, task=task),
                                       partial(admin_local_fallbacks, task=task or ""),
                                       key, "local_fallbacks", "invalid_local_fallbacks")


@router.delete("/api/admin/local-fallbacks/rests", dependencies=[Depends(admin_guard), Depends(edited_profile)])
async def admin_end_model_rests(request: Request, task: str = ""):
    """H606: ask every model again from the next message on, those resting after a failure too."""
    from agents.core.llm import model_rests

    task = _known_task(task)
    if not await asyncio.to_thread(model_rests.end):
        return nocache_json({"error": "local_fallbacks_unavailable"}, status_code=503)
    return await admin_local_fallbacks(request, task=task or "")


# ── built-in cloud models (H031) ─────────────────────────────────────────────────

def _own_model_setting(provider):
    """The model setting of a provider that has its own; None for one chosen in the shared
    provider/model pair."""
    from agents.core.llm.providers import COMPATIBLE_MODEL, get_profile

    own = get_profile(provider).model_setting
    return None if own == COMPATIBLE_MODEL else own


class BuiltinModelEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    provider: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=256)
    confirm_expensive: bool = False
    acknowledge_training: bool = False


def _exact_model(provider: str, typed: str):
    """``(exact model ID, refusal)`` for a name typed for *provider* (H359): one of them None."""
    from agents.core.llm.model_catalog import AmbiguousModel, choice

    try:
        return choice(provider, typed), None
    except AmbiguousModel as exc:
        return None, nocache_json({"error": "model_ambiguous", "detail": f"{exc}.",
                                   "candidates": list(exc.candidates)}, status_code=409)


def _other_name(provider: str, model: str):
    """The answer to choosing *model* by another name than its ID, or None. The owner agrees to
    one exact model, so a name is answered with the ID it means and nothing is chosen."""
    exact, refused = _exact_model(provider, model)
    if refused is not None or exact == model:
        return refused
    return nocache_json({"error": "model_alias", "model": exact, "detail":
                         f"{model} is another name for {exact}. Choose {exact} to use it."}, status_code=409)


def _builtin_values(provider, model):
    own = _own_model_setting(provider)
    return {own: model} if own else {"compatible_provider": provider, "compatible_model": model}


def _builtin_view(identity):
    """The built-in cloud providers, their known models and the current choices, offline."""
    from agents.core import managed_scope, settings_db
    from agents.core.llm.fallback_settings import (
        cloud_fallback_providers,
        fixed_models,
        provider_host,
    )
    from agents.core.llm.catalog_identity import group_of
    from agents.core.llm.model_facts import facts
    from agents.core.llm.providers import get_profile, provider_catalog

    profile, scope = identity
    if not profile or scope not in {"named", "custom", "default"}:
        raise ValueError("unknown running profile")
    policy = managed_scope.scope()
    pair = settings_db.compatible_pair_state()
    choosable = cloud_fallback_providers()
    chosen = {key: get_value("llm", key) for key in map(_own_model_setting, choosable) if key}
    rows = []
    for item in provider_catalog():
        # The ChatGPT plan is chosen with its own account connection, not here.
        if item["id"] not in choosable:
            continue
        provider, own = item["id"], _own_model_setting(item["id"])
        host = provider_host(provider)
        active = chosen[own] if own else (pair[2] if pair[1] == provider else "")
        models = [m for m in dict.fromkeys(_known_models(item)) if m]
        if provider == "gemini":
            options = next(row["opts"] for row in settings_db.DEFAULTS
                           if (row["category"], row["key"]) == ("llm", "gemini_model"))
            models = [m for m in dict.fromkeys([active, *options]) if _displayable_model(m)]
        declared = get_profile(provider)
        rows.append({
            "provider": provider, "name": item["display_name"], "host": host,
            "configured": item["configured"] is True and bool(host),
            "active_model": active if _displayable_model(active) else None,
            # The others take any model ID.
            "any_model": provider != "gemini" and fixed_models(provider) is None,
            "managed": any(managed_scope.setting_pin("llm", key, policy) is not None
                           for key in _builtin_values(provider, "")),
            "models": [{"model": m, "data_policy": declared.data_policy_for(m)[0], "about": facts(provider, m)}
                       for m in models],
            "group": group_of(provider),
            "data_policy": item["data_policy"]["policy"],
        })
    # What answers on the compatible route now: it goes before Gemini.
    router_ = getattr(get_orch(), "llm_router", None)
    live = (getattr(router_, "_compatible_provider_id", ""), getattr(router_, "_compatible_model", ""))
    if getattr(router_, "_compatible_backend", None) is None:
        live = pair[1:]
    compatible = {"provider": live[0], "model": live[1]} if live[0] and _displayable_model(live[1]) else None
    view = {"profile": profile, "scope": scope, "providers": rows, "compatible": compatible}
    payload = json.dumps([str(settings_db.DB_PATH), pair, chosen, view], sort_keys=True).encode()
    view["revision"] = hmac.digest(_TASK_VIEW_KEY, payload, "sha256").hex()
    return view


def _edit_builtin(identity, edit):
    from agents.core import settings_db
    from agents.core.llm.provider_selection import SelectionConflict
    from agents.core.llm.providers.selection_gates import SelectionBusy, SelectionUnavailable

    stale = nocache_json({"error": "review_builtin_models"}, status_code=409)
    invalid = nocache_json({"error": "invalid_builtin_model"}, status_code=422)
    view = _builtin_view(identity)
    row = next((r for r in view["providers"] if r["provider"] == edit.provider), None)
    if (row is None or not _displayable_model(edit.model) or edit.model != edit.model.strip()
            or not row["any_model"] and edit.model not in [m["model"] for m in row["models"]]):
        return invalid
    if edit.revision != view["revision"] or row["managed"]:
        return stale
    if not row["configured"]:
        return nocache_json({"error": "provider_not_configured"}, status_code=409)
    refused = _other_name(edit.provider, edit.model)
    if refused is not None:
        return refused
    values = _builtin_values(edit.provider, edit.model)
    if validate_category("llm", values) or route_only_problems("llm", values):
        return invalid
    refused = _confirm_choices(values, confirm_expensive=edit.confirm_expensive,
                               acknowledge_training=edit.acknowledge_training, surface="model picker",
                               current=lambda key: get_value("llm", key))
    if refused is not None:
        return refused
    try:
        pair = settings_db.compatible_pair_state() if "compatible_model" in values else None
        written = put_category("llm", values, expected_pair_revision=pair[0] if pair else None)
    except (SelectionConflict, SelectionBusy, SelectionUnavailable):
        return stale
    return None if written == (len(values), []) else stale


@router.get("/api/admin/llm/builtin-models", dependencies=[Depends(admin_guard)])
async def admin_builtin_models(request: Request):
    """The built-in cloud providers and models an owner may choose. No provider is contacted."""
    identity = getattr(request.app.state, "runtime_profile", (None, None))
    try:
        view = await asyncio.to_thread(_builtin_view, identity)
    except (ValueError, RuntimeError, OSError, sqlite3.Error):
        return nocache_json({"error": "builtin_models_unavailable"}, status_code=503)
    return nocache_json(view)


@router.put("/api/admin/llm/builtin-models", dependencies=[Depends(admin_guard)], openapi_extra={
    "requestBody": {"required": True, "content": {"application/json": {"schema": BuiltinModelEdit.model_json_schema()}}},
})
async def admin_choose_builtin_model(request: Request):
    """Choose one reviewed built-in provider and model, then use it from the next turn."""
    answer = await _reviewed_model_write(
        request, BuiltinModelEdit, _edit_builtin, admin_builtin_models,
        lambda edit: list(_builtin_values(edit.provider, edit.model)), "builtin_models", "invalid_builtin_model")
    if answer.status_code == 200:
        from .integrations_setup import _redetect_router

        try:
            await _redetect_router()
        except Exception:  # noqa: BLE001 - the choice is stored; the next detect applies it
            logger.warning("the model choice is saved but the router did not reload", exc_info=True)
    return answer


async def _pair_snapshot(changes: dict):
    from agents.core import settings_db

    return (await asyncio.to_thread(settings_db.compatible_pair_state)
            if settings_db._touches_selection(changes) else None)


async def _guard_selection(changes: dict, *, confirm_expensive: bool,
                           acknowledge_training: bool, surface: str, pair_state=None):
    """H378 — run the model-selection guards over the choices a settings write makes
    (*changes*: ``{category: values}``). Returns the cleared findings (their confirmation
    and consent rows already written), or the response to send instead: 409 naming what
    is not cleared, 503 when a required consent row could not be written."""
    from agents.core import settings_db
    from agents.core.llm import local_fitness
    from agents.core.llm import selection_guards as sg

    def current(category, key):
        if pair_state is not None and category == 'llm':
            if key == 'compatible_provider':
                return pair_state[1]
            if key == 'compatible_model':
                return pair_state[2]
        return settings_db.get_value(category, key)

    choices = sg.choices_from_changes(changes, current)
    if not choices:
        return []
    await local_fitness.prepare(choices)
    try:
        findings = sg.enforce(choices, confirm_expensive=confirm_expensive, acknowledge_training=acknowledge_training)
    except sg.SelectionRefused as refused:
        return nocache_json(refused.payload(), status_code=409)
    orch = get_orch()
    try:
        await asyncio.to_thread(sg.record, findings, surface, getattr(orch, "audit", None) if orch else None)
    except sg.ConsentNotRecorded as exc:
        return nocache_json({"error": "consent_not_recorded", "detail": str(exc)}, status_code=503)
    return findings


@router.put("/api/admin/settings/{category}", dependencies=[Depends(admin_guard), Depends(edited_profile)])
async def admin_put_category(category: str, body: AdminPutBody):
    # H253 — the views show a set credential setting as the mask; a save that sends the
    # mask back leaves that credential as stored (named in ``unchanged``), never writes it.
    from agents.core import settings_db

    unchanged = settings_db.masked_echo(category, body.values)
    if unchanged:
        body.values = {k: v for k, v in body.values.items() if k not in unchanged}
    # AUD-8: reject a malformed write (wrong type / off the select allow-list) with
    # 422 before it can corrupt a setting the rest of the system reads back + trusts.
    # review-H329 F1: a row only its own route writes (the skill switches) is refused here.
    errors = validate_category(category, body.values) + route_only_problems(category, body.values)
    # A name that is no setting is refused like a wrong value: answered 200, a mistyped one read as saved.
    try:
        errors += [f"{safe_reflect(key)}: unknown setting"
                   for key in await asyncio.to_thread(settings_db.unknown_keys, category, list(body.values))
                   if not any(line.startswith(f"{key}:") for line in errors)]
    except Exception as exc:
        return _selection_write_refusal(exc)
    if errors:
        return JSONResponse({"error": "invalid settings", "details": errors}, status_code=422)
    # G1 — a setting an administrator pinned is refused before any guard or approval sees
    # it; one sent with its pinned value is left out and named (``managed``).
    from agents.core import managed_scope

    try:
        body.values, managed = await asyncio.to_thread(managed_scope.split_setting_write, category, body.values)
    except managed_scope.ManagedRefused as exc:
        return await _managed_refusal(exc, category)
    try:
        pair_state = await _pair_snapshot({category: body.values})
    except Exception as exc:
        return _selection_write_refusal(exc)
    guarded = await _guard_selection({category: body.values}, confirm_expensive=body.confirm_expensive,
                                     acknowledge_training=body.acknowledge_training, surface="settings",
                                     pair_state=pair_state)
    if isinstance(guarded, JSONResponse):
        return guarded
    # H262 — a write that makes retention delete deeper than approved goes to the approval
    # queue (202); the rest of it is written. A queue that cannot take it: 503, nothing written.
    # H262 review round 2 — the write is judged against the stored values and the approval
    # only, never a waiting card's values; a card whose horizons a later write moved is
    # refused on accept (``retention.apply_approved``). The HUD saves ``retention`` before
    # ``memory`` so its own two-category save leaves the card acceptable. An identical card
    # already waiting is answered with its id, not queued twice.
    from agents.core import retention

    values, pending = body.values, None
    gated, stored, approved = await _retention_gate({category: body.values}, confirm=True)
    if gated:
        pending = await _request_retention_approval({category: body.values}, stored, approved)
        if "refused" in pending:
            return nocache_json({"error": "retention_needs_approval", "reason": pending["refused"],
                                 **({"detail": pending["detail"]} if pending.get("detail") else {}),
                                 "gated": gated}, status_code=503)
        if not pending.get("existing"):
            await _audit_row(f"settings.{category} retention change sent to approval (task {pending['pending']}): "
                             f"{gated}", "settings_retention_requested", category)
        values = {k: v for k, v in body.values.items() if f"{category}.{k}" not in gated}
    applied: dict = {}
    try:
        updated, skipped = (await _drain_settings_write(
            put_category, category, values,
            expected_pair_revision=pair_state[0] if pair_state else None)
                            if values else (0, []))
    except Exception as exc:
        if _is_managed_refusal(exc):
            return await _managed_refusal(exc, category)
        return _selection_write_refusal(exc)
    changed = [k for k in values if k not in skipped]
    if changed:
        await _audit_settings_change(category, changed, values)
        applied = await _put_in_effect({category: {k: values[k] for k in changed}})
        if retention.retention_part({category: {k: values[k] for k in changed}}):
            await _lower_approval()
    resp = {"updated": updated, "category": category, **applied}
    skipped = [k for k in skipped if k not in managed]
    if skipped:
        resp["skipped"] = skipped
    if managed:
        resp["managed"] = managed
    if unchanged:
        resp["unchanged"] = unchanged
    if guarded:
        resp["guards"] = [f.as_dict() for f in guarded]
    if pending is not None:
        return JSONResponse({**resp, "pending": pending["pending"], "gated": gated}, status_code=202)
    return resp


async def _put_in_effect(changes: dict) -> dict:
    """What the settings just written ({category: {key: value}}) still need. ``applies`` says for
    each when it counts (H672: ``when``, a key of ``owner_config.APPLIES_TEXT``, and ``text``);
    ``restart_required`` names the ones only the next start reads (H268); ``applied`` is there when
    they moved a model address, provider or model of the running router (H208). {} for no change."""
    from agents.core import live_changes, owner_config

    from .integrations_setup import apply_model_settings

    names = {f"{cat}.{key}": (cat, key, value) for cat, values in changes.items() for key, value in values.items()}
    if not names:
        return {}
    orch = get_orch()

    def in_use() -> bool:
        seen = getattr(orch, "_settings_seen", None)
        return seen is not None and seen[0] == live_changes.settings_state()

    # The write itself brought the hub up to the store (``locked_settings_write``); "now" is said
    # only when that is so (H672).
    reload, loaded = getattr(orch, "load_runtime_settings", None), in_use()
    if callable(reload) and not loaded and changes.get("llm"):
        try:                       # the cloud mode, the size limits and the spending limit
            reload()
            loaded = in_use()
        except Exception:  # noqa: BLE001 — the settings are stored; the settings watcher reads them
            logger.warning("the runtime settings did not reload after a settings write", exc_info=False)
    when = {}
    for name, (cat, key, value) in names.items():
        code = owner_config.setting_applies(cat, key, value=value)
        switched_off = cat == "plugins" and value is False and live_changes.plugin_is_off(orch, key)
        when[name] = owner_config.NOW if switched_off or (code == owner_config.SOON and loaded) else code
    waiting = sorted(name for name, code in when.items() if code == owner_config.RESTART)
    owner_config.note_restart(waiting, now={name: value for name, (_cat, _key, value) in names.items()})
    still = set(owner_config.pending_restart())         # one put back as this hub uses it waits no longer
    when.update(dict.fromkeys(set(waiting) - still, owner_config.NOW))
    waiting = [name for name in waiting if name in still]
    out = {"applies": {name: {"when": when[name], "text": owner_config.APPLIES_TEXT[when[name]]}
                       for name in sorted(when)}}
    if waiting:
        out["restart_required"] = waiting
    if not changes.get("llm"):
        return out
    applied = await apply_model_settings(changes["llm"])
    return {**out, "applied": applied} if applied else out


async def _retention_gate(changes: dict, *, confirm: bool = False) -> tuple[list, dict, dict | None]:
    """H262 — ``(the retention keys of *changes* a human must approve, the stored retention
    settings, the approved horizons)``. Nothing approved, or no store to say: every
    deletion counts as deeper (fail closed)."""
    from agents.core import retention

    orch = get_orch()
    stored = await asyncio.to_thread(retention.stored_values)
    approved = await asyncio.to_thread(retention.approved_horizons, getattr(orch, "checkpoints", None) if orch else None)
    return retention.needs_approval(changes, stored, approved, confirm=confirm), stored, approved


async def _lower_approval() -> None:
    """H262 review — a direct write of retention settings lowers the approved snapshot to
    what they now hold (``retention.lower_approval``), never raises it."""
    from agents.core import retention

    orch = get_orch()
    try:
        await asyncio.to_thread(retention.lower_approval, getattr(orch, "checkpoints", None) if orch else None)
    except Exception:  # noqa: BLE001 — the write happened; the sweep's clamp still holds the old approval
        logger.warning("could not lower the approved retention snapshot", exc_info=True)


async def _request_retention_approval(changes: dict, stored: dict, approved: dict | None) -> dict:
    """Queue the retention part of *changes* at the irreversible tier, with the card's
    preview: ``{"pending": id}`` or ``{"refused": reason}``. A card with the same values
    already waiting is answered instead: ``{"pending": its id, "existing": True}``."""
    from agents.core import retention
    from agents.core.autonomy import irreversible

    orch = get_orch()
    request = await asyncio.to_thread(retention.approval_request, changes, stored, approved,
                                      getattr(orch, "checkpoints", None) if orch else None,
                                      getattr(orch, "audit", None) if orch else None)
    for task in await asyncio.to_thread(irreversible.pending, orch, retention.APPROVAL_KIND):
        # The same values asked from the same stored state: that card is still current. One
        # asked before a later change would be refused on accept, so a fresh card is queued.
        waiting = getattr(task, "payload", None) or {}
        if (waiting.get("values") == request["payload"]["values"]
                and waiting.get("before") == request["payload"]["before"]):
            return {"pending": int(task.id), "existing": True}
    return irreversible.enqueue(orch, retention.APPROVAL_KIND, **request)


def _retention_refusal(settings: list) -> JSONResponse:
    return nocache_json({"error": "retention_needs_approval", "settings": settings,
                         "reason": f"needs approval in Settings → Retention: {', '.join(settings)}",
                         "detail": "these settings would make retention delete deeper than approved: "
                                   "change them in Settings → Retention, which asks for approval"},
                        status_code=409)


_IMPORT_MAX_BYTES = 1_000_000


def _refuse_cross_site_write(request: Request) -> JSONResponse | None:
    """H157 review M1 — a settings write must be a JSON request from this origin. On a
    default install the admin guard trusts loopback, so a page the owner visits could
    otherwise post a plain-text body that needs no browser pre-check. JSON forces that
    pre-check (and the CORS allow-list decides it); a browser that says the request is
    cross-site is refused outright."""
    kind = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if kind != "application/json":
        return nocache_json({"error": "expected application/json"}, status_code=415)
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        return nocache_json({"error": "a settings write must come from this origin"}, status_code=403)
    return None


@router.post("/api/admin/settings/import", dependencies=[Depends(admin_guard), Depends(edited_profile)])
async def admin_import_settings(request: Request):
    """H157 — import a settings document (an export, or any ``{"settings": {category:
    {key: value}}}``). Every key must be declared and passes the same validation a single
    write does; one refusal and nothing is written (422 with every reason). The write is
    one transaction with one audit row. ``"dry_run": true`` answers what would change.
    H378 — a model choice in it passes the selection guards like a single write:
    ``confirm_expensive`` / ``acknowledge_training`` (literal true) clear them, and a dry run
    lists what they would ask."""
    from agents.core import settings_db
    from agents.core.llm import local_fitness
    from agents.core.llm import selection_guards as sg

    refused = _refuse_cross_site_write(request)
    if refused is not None:
        return refused
    raw = await read_bounded_body(request, _IMPORT_MAX_BYTES)
    if raw is None:
        return nocache_json({"error": "invalid settings", "details": ["the document is over 1 MB"]},
                            status_code=413)
    try:
        doc = json.loads(raw or b"{}")
    except (ValueError, RecursionError):
        return nocache_json({"error": "invalid settings", "details": ["the document is not JSON"]},
                            status_code=422)
    dry_run = doc.pop("dry_run", False) is True if isinstance(doc, dict) else False
    confirm_expensive = doc.pop("confirm_expensive", False) is True if isinstance(doc, dict) else False
    acknowledge_training = doc.pop("acknowledge_training", False) is True if isinstance(doc, dict) else False
    # H253 review — a credential setting sent as the views' mask is left out of the plan
    # (``plan_import``): the stored credential stays as it is, named in ``unchanged``.
    unchanged = settings_db.import_masked_echo(doc)
    kept = {"unchanged": unchanged} if unchanged else {}
    changes, errors = await asyncio.to_thread(settings_db.plan_import, doc)
    if errors:
        return nocache_json({"error": "invalid settings", "details": errors}, status_code=422)
    # G1 — a bulk write leaves every pinned setting out and names it (Hermes save_config)
    from agents.core import managed_scope

    try:
        changes, managed = await asyncio.to_thread(managed_scope.strip_settings, changes)
    except managed_scope.ManagedRefused as exc:
        return await _managed_refusal(exc, "import")
    preview = await asyncio.to_thread(settings_db.describe_changes, changes)
    # H262 — a document that makes retention delete deeper than approved is refused whole.
    gated = (await _retention_gate(changes))[0]
    if dry_run:
        choices = sg.choices_from_changes(changes, settings_db.get_value)
        await local_fitness.prepare(choices)
        return nocache_json({"dry_run": True, "count": len(preview), "changes": preview,
                             "guards": [f.as_dict() for f in sg.evaluate(choices)],
                             "retention_needs_approval": gated, "managed": managed, **kept})
    if gated:
        return _retention_refusal(gated)
    try:
        pair_state = await _pair_snapshot(changes)
    except Exception as exc:
        return _selection_write_refusal(exc)
    guarded = await _guard_selection(changes, confirm_expensive=confirm_expensive,
                                     acknowledge_training=acknowledge_training, surface="settings import",
                                     pair_state=pair_state)
    if isinstance(guarded, JSONResponse):
        return guarded
    try:
        written = (await _drain_settings_write(
            settings_db.apply_import, changes,
            expected_pair_revision=pair_state[0] if pair_state else None) if changes else 0)
    except Exception as exc:
        if _is_managed_refusal(exc):
            return await _managed_refusal(exc, "import")
        return _selection_write_refusal(exc)
    if written:
        await _lower_approval()
        names = [f"{cat}.{key}" for cat in sorted(changes) for key in sorted(changes[cat])]
        shown = " ".join(filter(None, (_audited_values(cat, changes[cat]) for cat in sorted(changes))))
        await _audit_row(f"settings imported: {written} setting(s): {names}" + (f" · {shown}" if shown else ""),
                         "settings_import", "import")
    applied = await _put_in_effect(changes) if written else {}
    return nocache_json({"ok": True, "updated": written, "changes": preview, "managed": managed, **kept, **applied})


async def _dry_run_asked(request: Request) -> bool | JSONResponse:
    """H259 — whether a reset's JSON body is ``{"dry_run": true}`` (only a JSON ``true``)."""
    raw = await read_bounded_body(request, 4096)
    if raw is None:
        return nocache_json({"error": "the request is over 4 KB"}, status_code=413)
    try:
        doc = json.loads(raw or b"{}")
    except (ValueError, RecursionError):
        return nocache_json({"error": "the request is not JSON"}, status_code=422)
    return isinstance(doc, dict) and doc.get("dry_run") is True


@router.post("/api/admin/settings/{category}/reset", dependencies=[Depends(admin_guard), Depends(edited_profile)])
async def admin_reset_category(category: str, request: Request):
    """H157 — put one category back to its declared values (the global reseed was the only
    reset). Its secrets are kept (``kept``); a setting the selected product posture forces
    stays in effect (``overridden``). Audited, naming the keys that moved. A JSON request
    from this origin only (review-H157 M1). H259 — ``{"dry_run": true}`` answers what it
    would change and writes nothing; a reset that moved something is recorded, and
    ``undo`` names the record ``POST /api/admin/settings/undo`` puts back."""
    from agents.core import settings_db

    refused = _refuse_cross_site_write(request)
    if refused is not None:
        return refused
    dry_run = await _dry_run_asked(request)
    if isinstance(dry_run, JSONResponse):
        return dry_run
    plan = await asyncio.to_thread(settings_db.plan_reset, category)
    if plan is None:
        return nocache_json({"error": f"unknown category: {safe_reflect(category)}"}, status_code=404)
    # H262 — a retention setting whose default would delete deeper than approved stays as it is.
    held = frozenset((await _retention_gate(plan))[0])
    if dry_run:
        plan = await asyncio.to_thread(settings_db.plan_reset, category, held)
        return nocache_json({"dry_run": True, "category": category,
                             "changes": await asyncio.to_thread(settings_db.describe_changes, plan),
                             "kept": settings_db.reset_kept(category), "retention_kept": sorted(held),
                             "overridden": settings_db.posture_overridden(category),
                             "managed": settings_db.managed_setting_names(category)})
    try:
        done = await _drain_settings_write(settings_db.reset_settings, category, held)
    except Exception as exc:
        if _is_managed_refusal(exc):
            return await _managed_refusal(exc, category)
        return _selection_write_refusal(exc)
    if done is None:
        return nocache_json({"error": f"unknown category: {safe_reflect(category)}"}, status_code=404)
    moved = sorted(done[0].get(category, {}))
    if moved:
        await _lower_approval()
        await _audit_row(f"settings.{category} reset to defaults: {moved}", "settings_reset", category)
    applied = await _put_in_effect({category: done[0].get(category, {})})
    return nocache_json({"ok": True, "category": category, "reset": moved, "undo": done[1], **applied,
                         "kept": settings_db.reset_kept(category), "retention_kept": sorted(held),
                         "overridden": settings_db.posture_overridden(category),
                         "managed": settings_db.managed_setting_names(category)})


@router.post("/api/admin/settings/reseed", dependencies=[Depends(admin_guard), Depends(edited_profile)])
async def admin_reseed(request: Request):
    """Every category back to its declared values. H259 — this used to delete the whole
    store (secrets included) with no preview and no way back; it is now the per-category
    reset over every category: the secrets are kept (``kept``), ``{"dry_run": true}``
    answers what it would change, and what it replaced is recorded for ``undo``. A JSON
    request from this origin only; audited (H153 review), naming how many moved."""
    from agents.core import settings_db

    refused = _refuse_cross_site_write(request)
    if refused is not None:
        return refused
    dry_run = await _dry_run_asked(request)
    if isinstance(dry_run, JSONResponse):
        return dry_run
    kept, forced = settings_db.reset_kept_all(), settings_db.posture_overridden_all()
    held = frozenset((await _retention_gate(await asyncio.to_thread(settings_db.plan_reset, None)))[0])
    if dry_run:
        plan = await asyncio.to_thread(settings_db.plan_reset, None, held)
        return nocache_json({"dry_run": True, "changes": await asyncio.to_thread(settings_db.describe_changes, plan),
                             "kept": kept, "retention_kept": sorted(held), "overridden": forced,
                             "managed": settings_db.managed_setting_names()})
    try:
        moved, snap = await _drain_settings_write(settings_db.reset_settings, None, held)
    except Exception as exc:
        if _is_managed_refusal(exc):
            return await _managed_refusal(exc, "all")
        return _selection_write_refusal(exc)
    names = [f"{cat}.{key}" for cat in sorted(moved) for key in sorted(moved[cat])]
    if names:
        await _lower_approval()
        await _audit_row(f"settings reset to defaults in every category: {len(names)} setting(s): {names}",
                         "settings_reseed", "all")
    applied = await _put_in_effect(moved)
    return nocache_json({"ok": True, "message": "Settings reseeded from defaults", "reset": names, **applied,
                         "undo": snap, "kept": kept, "retention_kept": sorted(held), "overridden": forced,
                         "managed": settings_db.managed_setting_names()})


@router.post("/api/admin/settings/undo", dependencies=[Depends(admin_guard), Depends(edited_profile)])
async def admin_undo_reset(request: Request):
    """H259 — put back what the latest reset replaced. A setting changed since that reset
    is left as it is, and so is a value its declaration no longer accepts; both are named
    in ``skipped``. 404 when there is nothing to undo. A JSON request from this origin
    only; audited. H262 — an undo that would make retention delete deeper than approved
    restores nothing (409 ``retention_needs_approval``)."""
    from agents.core import retention, settings_db

    refused = _refuse_cross_site_write(request)
    if refused is not None:
        return refused
    _gated, stored, approved = await _retention_gate({})
    try:
        undone = await _drain_settings_write(
            settings_db.undo_last_reset,
            lambda restore: retention.needs_approval(restore, stored, approved))
    except Exception as exc:
        if _is_managed_refusal(exc):
            return await _managed_refusal(exc, "undo")
        return _selection_write_refusal(exc)
    if undone is None:
        return nocache_json({"error": "nothing to undo"}, status_code=404)
    if undone.get("refused"):
        return _retention_refusal(undone["refused"])
    skipped = [s["setting"] for s in undone["skipped"]]
    if undone.get("restored"):
        await _lower_approval()
    await _audit_row(f"settings reset undone ({undone['scope']}): restored {undone['restored']}"
                     + (f" · left {skipped}" if skipped else ""), "settings_reset_undo", undone["scope"])
    restored: dict[str, dict] = {}
    for name in undone["restored"]:
        cat, key = name.split(".", 1)
        restored.setdefault(cat, {})[key] = await asyncio.to_thread(settings_db.get_value, cat, key)
    applied = await _put_in_effect(restored)
    return nocache_json({"ok": True, **undone, **applied})


@router.get("/api/admin/retention", dependencies=[Depends(admin_guard)])
async def admin_retention_state():
    """H262 — the data lifecycle, read-only: the retention settings as stored, the approved
    snapshot the sweep clamps to (``approved``; None: nothing approved, so retention deletes
    nothing — ``awaiting_approval`` when it is on), the horizons in days (None: kept
    forever) and the last sweep's state (claim time, last VACUUM, pending VACUUMs, report).
    H262 review: ``awaiting_approval`` only when some horizon in force is finite (all kept
    forever: there is nothing to confirm), and ``pending_task`` names a ``settings.retention``
    card already waiting (the HUD then points at Approvals instead of offering Confirm)."""
    from agents.core import lifecycle_sweep, retention
    from agents.core.autonomy import irreversible

    orch = get_orch()
    checkpoints = getattr(orch, "checkpoints", None) if orch else None
    reader = getattr(checkpoints, "get_state", None)
    current = await asyncio.to_thread(retention.stored_values)
    approved_row = await asyncio.to_thread(reader, retention.APPROVED_STATE) if callable(reader) else None
    sweep_row = await asyncio.to_thread(reader, lifecycle_sweep.SWEEP_STATE) if callable(reader) else None
    approved = await asyncio.to_thread(retention.approved_horizons, checkpoints)
    in_force = retention.horizons(current)
    effective = retention.effective_horizons(in_force, approved)

    def shown(found):
        return None if found is None else retention.days_shown(found)

    sweep = (sweep_row or {}).get("value") or {}
    waiting = await asyncio.to_thread(irreversible.pending, orch, retention.APPROVAL_KIND)
    return nocache_json({
        "current": current,
        "approved": (approved_row or {}).get("value") if approved is not None else None,
        "awaiting_approval": (current.get("retention.enabled") is True and approved is None
                              and bool(retention.widening(in_force, None))),
        "pending_task": int(waiting[-1].id) if waiting else None,
        "horizons": {"current": shown(in_force), "approved": shown(approved), "effective": shown(effective)},
        "sweep": {"last_run_at": (sweep_row or {}).get("last_run_at"), "last_vacuum_at": sweep.get("last_vacuum_at"),
                  "vacuum_pending": sweep.get("vacuum_pending", []), "last_report": sweep.get("last_report")},
    })


class RotateTokensBody(BaseModel):
    scope: str = "admin"
    ttl_days: float | None = None


@router.post("/api/admin/rotate-tokens", dependencies=[Depends(admin_guard)])
async def admin_rotate_tokens(body: RotateTokensBody):
    """AUD-6: mint a fresh issued token (TTL, hashed at rest), revoking the prior
    issued tokens of that scope **and** superseding the static env token for that
    scope (full-replace: the env token stops working after the first rotation). The
    raw token is returned **once** — only its hash is stored. The caller is already
    admin (admin-guarded); old/expired/env tokens are rejected afterwards. Audited
    (never the token value)."""
    scope = body.scope if body.scope in SCOPES else "admin"
    ttl = body.ttl_days if (body.ttl_days and body.ttl_days > 0) else None
    token = await asyncio.to_thread(
        get_token_store().rotate, scope, ttl, "rotated via /api/admin/rotate-tokens"
    )
    return {"scope": scope, "ttl_days": ttl, "token": token,
            "note": "store this token now — it is shown only once"}


@router.get("/api/admin/env", dependencies=[Depends(admin_guard)])
async def admin_get_env():
    # Mask anything that looks like a credential so secrets are never
    # returned in clear text, even to an authorized admin.
    out = {}
    for key, val in sorted(os.environ.items()):
        if key.startswith("_"):
            continue
        if masked(key):
            out[key] = val if secret_refs.is_reference(val) else mask_secret(val)   # H272: a name, not a value
        else:
            out[key] = val
    return out


@router.get("/api/admin/env/sources", dependencies=[Depends(admin_guard)])
async def admin_env_sources():
    """H273: where each environment key came from — the process environment, the
    repo .env or the data-home .env, and which lower layers it overrides.

    Names and layers only, at the same boundary as /api/admin/env: no value is
    returned, and ``masked`` says whether /api/admin/env masks the key's value.

    RB-2: a hub variable has two spellings, ``NERVA_<X>`` (preferred) and ``JARVIS_<X>``
    (deprecated). Its row is keyed by the ``JARVIS_`` name the hub reads and says which
    spelling supplied the value (``spelling``), the one to use (``preferred``) and
    whether the deprecated one was used (``deprecated``). ``masked`` holds for the
    variable under either spelling.
    """
    from pathlib import Path

    from agents.core import env_provenance
    from agents.core.paths import user_home

    rows = []
    for key, row in sorted(env_provenance.provenance().items()):
        if key.startswith("_"):
            continue
        item = {"key": key, "layer": row["layer"], "label": env_provenance.LABELS[row["layer"]],
                "shadowed": row["shadowed"], "masked": masked(key)}
        note = env_provenance.note_for(key, row["layer"])
        if reference := secret_refs.reference_in_env(key):      # H272
            item["stored_secrets"] = secret_refs.names(reference)
            note = secret_refs.problem(key, reference) or note
        if note:
            item["note"] = note
        spelled = env_provenance.spelling(key)
        if spelled:
            item.update(spelled)
            item["masked"] = item["masked"] or masked(spelled["preferred"])
        rows.append(item)
    # What the load did with each file (read, absent, the same file as the repo .env,
    # or skipped because python-dotenv was switched off); with no load in this process,
    # the files it would read now.
    loaded = env_provenance.files()
    if loaded:
        files = {layer: {"path": info["path"], "present": info["present"], "kind": info["kind"],
                         "read": info["read"]}
                 for layer, info in loaded.items()}
    else:
        repo_env = Path(__file__).resolve().parents[3] / ".env"
        home = user_home()
        home_env = home / ".env" if home is not None else None
        files = {
            "repo_env": {"path": str(repo_env), "present": env_provenance.is_file_or_fifo(repo_env),
                         "read": False},
            "user_env": {"path": str(home_env) if home_env else None,
                         "present": bool(home_env and env_provenance.is_file_or_fifo(home_env)), "read": False},
        }
    # G1 — the administrator's managed layer: where, which files, the pinned names (never a
    # value) and whether writes are refused.
    from agents.core import managed_scope

    try:
        managed = managed_scope.describe()
    except Exception:  # noqa: BLE001 — a view: say it could not be read
        managed = {"active": False, "problems": ["the managed configuration could not be described"]}
    return nocache_json({"sources": rows, "files": files, "managed": managed})


def _redact_audit_details(details: object) -> object:
    """AUD-12: mask any raw ``matched_text`` in a findings JSON blob at the read
    boundary. New rows are already redacted at write time (audit.py); this also
    covers rows written before that fix so the admin page never exposes a secret."""
    if not isinstance(details, str) or '"matched_text"' not in details:
        return details
    try:
        findings = json.loads(details)
    except (ValueError, TypeError):
        return details
    if not isinstance(findings, list):
        return details
    changed = False
    for f in findings:
        if isinstance(f, dict) and "matched_text" in f:
            mt = f.get("matched_text")
            if isinstance(mt, str) and not mt.startswith("[REDACTED:"):
                f["matched_text"] = f"[REDACTED:{f.get('pattern_name', 'secret')}]"
                changed = True
    return json.dumps(findings) if changed else details


@router.get("/api/admin/tool-events", dependencies=[Depends(admin_guard)])
async def admin_tool_events(limit: int = Query(100, ge=1, le=500)):
    """The tool loop's recent trail: what each agent asked for, what came back, and
    every time a result was fenced as untrusted data.

    Admin-only and read-only. The rows carry tool names, call ids, statuses, machine
    reasons and counts — never a tool's arguments and never its result, which is what
    lets this be read casually. ``counts`` is monotonic since boot, so "did the fence
    ever fire" is answerable even after the ring buffer has turned over.
    """
    from agents.core.observability.tool_events import TOOL_EVENTS

    return nocache_json({"events": TOOL_EVENTS.snapshot(limit), "counts": TOOL_EVENTS.counts()})


@router.get("/api/admin/logs", dependencies=[Depends(admin_guard)])
async def admin_logs(file: str = Query("", max_length=128), level: str = Query("", max_length=16),
                     component: str = Query("", max_length=200), lines: int = Query(200)):
    """H145 — the hub's own log, from the UI: the newest records of the log file or one of
    its rotations, read backwards within a byte budget (at most 500 records), filtered by
    file, minimum level and component, and redacted again as they are read. Admin-only and
    read-only; when file logging is off the answer says so (``enabled``, ``note``)."""
    from agents.core import log_tail

    try:
        out = await asyncio.to_thread(log_tail.read_log, file=file or None, level=level,
                                      component=component, lines=lines)
    except log_tail.LogRequestError as exc:
        return nocache_json({"error": "bad_request", "reason": str(exc)}, status_code=400)
    return nocache_json(out)


@router.get("/api/admin/audit", dependencies=[Depends(admin_guard)])
async def admin_get_audit(page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=200)):
    db = data_path("security/audit.db")
    if not db.exists():
        return {"page": page, "limit": limit, "total": 0, "rows": []}

    # A full-table COUNT + page scan is blocking sqlite I/O; offload it so the audit
    # page (fastest-growing table) can't stall the event loop under load (audit A4).
    def _read() -> tuple[int, list[dict]]:
        import sqlite3
        conn = sqlite3.connect(str(db))
        try:
            conn.row_factory = sqlite3.Row
            has_audit = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='audit_events'").fetchone()
            table = "audit_events" if has_audit else "security_events"
            _QUERIES = {
                "audit_events": ("SELECT COUNT(*) FROM audit_events", "SELECT timestamp, event_type, content_preview AS summary, findings_json AS details FROM audit_events ORDER BY rowid DESC LIMIT ? OFFSET ?"),
                "security_events": ("SELECT COUNT(*) FROM security_events", "SELECT timestamp, event_type, content_preview AS summary, findings_json AS details FROM security_events ORDER BY rowid DESC LIMIT ? OFFSET ?"),
            }
            count_q, select_q = _QUERIES[table]
            total = conn.execute(count_q).fetchone()[0]
            offset = (page - 1) * limit
            rows = conn.execute(select_q, (limit, offset)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                if "details" in d:
                    d["details"] = _redact_audit_details(d["details"])
                out.append(d)
            return total, out
        finally:
            conn.close()

    total, rows = await asyncio.to_thread(lambda: scrub_record(_read()))     # H495: older rows too
    return {"page": page, "limit": limit, "total": total, "rows": rows}


@router.post("/api/admin/memory/clear", dependencies=[Depends(admin_guard)])
async def admin_memory_clear(request: Request):
    """Close every conversation the hub holds open (``MemoryManager.close_conversations``). The
    saved ones stay and load again; what waits to be sent, unfinished answers and the steps
    under replies go for good. ``left_open`` counts those that stay in memory: with pictures,
    imported, taken back to an earlier message, or not on the disk whole."""
    from agents.core.data_purge import purge_contract_denial
    from agents.core.routers._maintenance import refused_by_kernel
    from agents.core.routers.integrations_setup import _audit

    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    refused = refused_by_kernel(request, "memory_clear")
    if refused is not None:
        return refused
    held = len(getattr(getattr(orch.memory, "conversation", None), "sessions", None) or {})
    denied = purge_contract_denial(source="api.admin.memory.clear", backup_first=False, memory=True,
                                   session_count=held)
    if denied is not None:
        return nocache_json({"error": f"contract denied: {denied}"}, status_code=403)
    try:
        await _audit(f"session memory clear: {held} conversation(s) open", "session_memory_clear", required=True)
    except Exception:  # noqa: BLE001 — what nobody can trace is not cleared
        return nocache_json({"error": "the clear could not be written to the audit log; nothing was cleared",
                             "reason": "audit_unavailable"}, status_code=503)
    result = await orch.memory.close_conversations()
    from agents.core.skills.tools import LEDGER

    LEDGER.clear()                              # H326: no session carries its skill loads on
    return {"ok": True, "message": "Session memory cleared", **result}


@router.get("/api/admin/agents/stats", dependencies=[Depends(admin_guard)])
async def admin_agents_stats():
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    return {
        aid: {
            "status": agent.status if hasattr(agent, "status") else "unknown",
            "model": agent.model if hasattr(agent, "model") else "",
            "tier": agent.tier if hasattr(agent, "tier") else "",
            "latency_ms": round(getattr(agent, "_last_latency", 0) * 1000, 1),
        }
        for aid, agent in orch.agents.items()
    }


@router.get("/api/admin/apm", dependencies=[Depends(admin_guard)])
async def admin_apm():
    """H10.16 — org APM: total tokens + $ cost + runs, per agent and per model."""
    from agents.core.cost_tracker import apm_summary
    orch = get_orch()
    apm = apm_summary()
    # Fold in live latency/throughput from the bench system when available.
    if orch and getattr(orch, "bench", None) is not None:
        try:
            apm["latency"] = orch.bench.get_summary()
        except Exception:
            apm["latency"] = {}
    return nocache_json(apm)


@router.get("/api/admin/network/calls", dependencies=[Depends(admin_guard)])
async def admin_network_calls(plugin: str = Query(None), limit: int = Query(100)):
    """H23.16 — network monitor: the egress ledger from the http_client choke point.

    Returns per-plugin tallies (total/allowed/blocked/external) plus the most recent
    attempts, and `local_only_violations` — the proof that local-only plugins made zero
    outbound calls. Optional `plugin` filters to one; `limit` caps the recent list.

    DRA-23 — no longer plugin-only, and this docstring said otherwise for a release.
    Model traffic is recorded too, under `llm:<provider>` rows, and its share of the
    external total is `model_egress_total`. That share can never appear in
    `local_only_violations`: LLM backends have no manifest gate, so those rows record
    what left and never a block that did not happen. A caller reading `clean` alone is
    therefore reading a claim about PLUGIN policy, not about whether anything left the
    machine — which is why the HUD's headline takes `model_egress_total` as its own term.
    Still not instrumented at all (recorded so this docstring does not overclaim in the
    other direction): cloud TTS in `voice/tts.py`, `skills/importer.py`
    and `channels/telegram.py`.

    H381 — the ledger survives a restart. Tallies and `recent` are read back from the
    owner-only, bounded `egress_ledger.db` under the data root, so rows recorded before
    this process started (or by another process on the same root, e.g. a CLI turn) are
    served with this process's live ones; each row's `origin` is `live`, `restored` or
    `unsaved` (its write failed and it is held in memory), and `ledger` reports
    `persistent`, `since`, the stored/restored/live/queued/unsaved counts and any store
    error. No prompt content is stored: time, row name, host, method, flags, a
    URL-redacted reason. Events are written by a background thread (`queued` ones are
    already served as `live`), and the file is read in a worker thread, so neither a
    request hook nor this route waits for SQLite on the event loop.
    """
    from agents.core.observability.egress_monitor import EGRESS_MONITOR
    snapshot = await asyncio.to_thread(EGRESS_MONITOR.snapshot, plugin=plugin, limit=limit)
    # H035/H493 — next to what left: which keys are exchanged at the hub's boundary, and
    # which a local process still holds itself. Names and addresses, never a value.
    orch = get_orch()
    boundary = getattr(orch, "credential_boundary", None)
    if boundary is not None:
        servers = list(getattr(getattr(orch, "mcp", None), "servers", {}).values())
        snapshot = {**snapshot, "credential_boundary": await asyncio.to_thread(
            boundary.status, servers=servers)}
    # H645 — whether the programs the hub starts are held to the owner's network lists.
    from agents.core import outbound
    from agents.core.security import child_network

    # H281 — ``way_out``: the declared proxy (no user name, no password), what goes straight past
    # it, and whether it was seen to open the encrypted traffic.
    snapshot = {**snapshot, "child_network": await asyncio.to_thread(child_network.status),
                "way_out": await asyncio.to_thread(outbound.status)}
    return nocache_json(snapshot)


# ── H10.22 Prompt Version Control (SOUL.md history / diff / rollback / A/B) ──

def _svs():
    """Return the SOUL version store, or None."""
    orch = get_orch()
    return getattr(orch, "soul_versions", None) if orch else None


@router.get("/api/admin/prompts/{agent_id}/history", dependencies=[Depends(admin_guard)])
async def admin_prompt_history(agent_id: str):
    svs = _svs()
    if svs is None:
        return JSONResponse({"error": "prompt VC not available"}, status_code=503)
    from agents.core import soul_edit

    history = await asyncio.to_thread(soul_edit.version_history, get_orch(), agent_id)
    return nocache_json({"agent_id": agent_id, "history": history})


@router.get("/api/admin/prompts/{agent_id}/version/{version}", dependencies=[Depends(admin_guard)])
async def admin_prompt_version(agent_id: str, version: int):
    svs = _svs()
    if svs is None:
        return JSONResponse({"error": "prompt VC not available"}, status_code=503)
    v = svs.get(agent_id, version)
    if v is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return nocache_json(v)


@router.post("/api/admin/prompts/{agent_id}/commit", dependencies=[Depends(admin_guard)])
async def admin_prompt_commit(agent_id: str, req: Request):
    svs = _svs()
    if svs is None:
        return JSONResponse({"error": "prompt VC not available"}, status_code=503)
    try:
        body = await req.json()
    except Exception:
        body = {}
    content = (body or {}).get("content")
    if content is None:
        return JSONResponse({"error": "content required"}, status_code=400)
    entry = svs.commit(agent_id, content, message=body.get("message", ""), author=body.get("author", ""))
    from agents.core import soul_edit

    # H156: a saved version is a persona edit for the audit log, live or not.
    await asyncio.to_thread(soul_edit.record_version, get_orch(), agent_id, entry, "commit")
    return nocache_json({"ok": True, "version": entry})


@router.get("/api/admin/prompts/{agent_id}/diff", dependencies=[Depends(admin_guard)])
async def admin_prompt_diff(agent_id: str, a: int, b: int):
    svs = _svs()
    if svs is None:
        return JSONResponse({"error": "prompt VC not available"}, status_code=503)
    d = svs.diff(agent_id, a, b)
    if d is None:
        return JSONResponse({"error": "version not found"}, status_code=404)
    return nocache_json({"agent_id": safe_reflect(agent_id), "a": a, "b": b, "diff": d})


@router.post("/api/admin/prompts/{agent_id}/rollback", dependencies=[Depends(admin_guard)])
async def admin_prompt_rollback(agent_id: str, req: Request):
    svs = _svs()
    if svs is None:
        return JSONResponse({"error": "prompt VC not available"}, status_code=503)
    try:
        body = await req.json()
    except Exception:
        body = {}
    version = (body or {}).get("version")
    if version is None:
        return JSONResponse({"error": "version required"}, status_code=400)
    try:
        version = int(version)
    except (TypeError, ValueError):
        return JSONResponse({"error": "version must be an integer"}, status_code=400)
    author = str((body or {}).get("author", "") or "")[:64]
    # H156: an agent's persona rolls back through the one apply path, so the rollback is
    # what the model reads next turn, not only a new line in this history. The shared
    # contract (`_identity`, served from IDENTITY.local.md) and keys that are no loaded
    # agent keep the history-only rollback.
    from agents.core import soul_edit
    from agents.core.agent import IDENTITY_KEY

    orch = get_orch()
    folder = soul_edit.agent_folder(agent_id)
    if agent_id != IDENTITY_KEY and folder is not None and folder in (getattr(orch, "agents", None) or {}):
        target = svs.get(folder, version)
        if target is None:
            return JSONResponse({"error": "version not found"}, status_code=404)
        try:
            result = await asyncio.to_thread(soul_edit.apply_soul, orch, folder, target["content"],
                                             message=f"rollback to v{version}", author=author,
                                             action="rollback")
        except soul_edit.SoulEditError as exc:
            return JSONResponse(exc.body(), status_code=exc.status)
        return nocache_json({"ok": True, **result})
    entry = svs.rollback(agent_id, version, author=author)
    if entry is None:
        return JSONResponse({"error": "version not found"}, status_code=404)
    await asyncio.to_thread(soul_edit.record_version, orch, agent_id, entry, "rollback_history")
    return nocache_json({"ok": True, "version": entry})


@router.post("/api/admin/prompts/{agent_id}/ab", dependencies=[Depends(admin_guard)])
async def admin_prompt_ab_set(agent_id: str, req: Request):
    svs = _svs()
    if svs is None:
        return JSONResponse({"error": "prompt VC not available"}, status_code=503)
    try:
        body = await req.json()
    except Exception:
        body = {}
    try:
        ab = svs.set_experiment(agent_id, int(body["a"]), int(body["b"]), float(body.get("split", 0.5)))
    except KeyError:
        return JSONResponse({"error": "a and b must be existing versions"}, status_code=400)
    except (TypeError, ValueError):
        # KeyError alone covered a MISSING field but not a malformed one, so a
        # non-numeric version id or split fell through int()/float() as a 500.
        return JSONResponse(
            {"error": "a and b must be integer version ids and split a number"},
            status_code=400)
    return nocache_json({"ok": True, "experiment": ab})


@router.get("/api/admin/prompts/{agent_id}/ab", dependencies=[Depends(admin_guard)])
async def admin_prompt_ab_summary(agent_id: str):
    svs = _svs()
    if svs is None:
        return JSONResponse({"error": "prompt VC not available"}, status_code=503)
    return nocache_json({"agent_id": agent_id, "ab": svs.ab_summary(agent_id)})


@router.post("/api/admin/prompts/{agent_id}/preview", dependencies=[Depends(admin_guard)])
async def admin_prompt_preview(agent_id: str, req: Request):
    """H10.28 — preview a proposed SOUL/prompt change (diff + validation).

    Body: {"proposed": "...", "current": "..."?}. If `current` is omitted it's
    taken from the agent's latest committed version (H10.22).
    """
    from agents.core.config_preview import preview_change
    try:
        body = await req.json()
    except Exception:
        body = {}
    proposed = (body or {}).get("proposed")
    if proposed is None:
        return JSONResponse({"error": "proposed required"}, status_code=400)
    current = (body or {}).get("current")
    if current is None:
        svs = _svs()
        cur = svs.current(agent_id) if svs else None
        current = cur["content"] if cur else ""
    return nocache_json({"agent_id": agent_id, **preview_change(current, proposed)})


class AgentUpdateRequest(BaseModel):
    """``updates``: ``model`` (``"<provider>:<model>"``), ``enabled``, ``role``, ``tier``; null
    takes the agent's own value away, so the wider one is inherited again. ``channel``: one
    surface only (``telegram``, ``job``, …); "" is every surface."""
    model_config = ConfigDict(extra="forbid")

    updates: dict[str, StrictBool | StrictStr | None] = Field(min_length=1, max_length=8)
    channel: str = Field("", max_length=32)


_AGENT_FIELDS = ("model", "enabled", "role", "tier")
_NOT_HERE = {"name": "A name is changed with Rename (POST /api/admin/agents/{id}/rename), which keeps it.",
             "status": "The hub reports an agent's status; it is not a setting. Use enabled to turn one off.",
             "approved_models": "The approved models are in agents.yaml; a setting cannot widen them."}


def _agent_change_refused(exc: Exception) -> JSONResponse:
    code = getattr(exc, "code", "model_unavailable")
    return nocache_json({"error": code, "detail": str(exc), **getattr(exc, "detail", {})},
                        status_code=409 if code in ("protected", "settings_damaged") else 422)


async def _agent_changes(orch, agent_id: str, updates: dict) -> dict:
    """*updates* as the store takes them; raises for one that cannot be used."""
    from agents.core import agent_overrides as overrides
    from agents.core.runtime_commands import choose_model
    from agents.core.session_runtime import PROVIDER_ALIASES

    for name in updates:
        if name not in _AGENT_FIELDS:
            raise overrides.AgentOverrideError(
                _NOT_HERE.get(name, f"{safe_reflect(name)} is not a setting of an agent: "
                                    f"{', '.join(_AGENT_FIELDS)}."), "unknown_field")
    changes = dict(updates)
    target = changes.get("model")
    if target is None:
        return changes
    if not isinstance(target, str) or not target.strip():
        raise overrides.AgentOverrideError("model is \"<provider>:<model>\", or null to inherit")
    target = target.strip()
    prefix, _, rest = target.partition(":")
    provider = PROVIDER_ALIASES.get(prefix.lower())
    # What the agent may never have is said first: it does not depend on what runs now.
    if provider and (exc := overrides.refusal(agent_id, {"model": {"provider": provider, "model": rest}})):
        raise exc
    choice = await choose_model(orch, target, "agent", command="")
    if exc := overrides.refusal(agent_id, {"model": choice}):
        raise exc
    return {**changes, "model": choice}


@router.get("/api/admin/agents/{agent_id}/config", dependencies=[Depends(admin_guard)])
async def admin_agent_config(agent_id: str):
    """H260 — what this agent runs with on every surface: whether it is on and its model, who
    set each value, and whether the surface has its own or inherits it."""
    from agents.core import agent_overrides

    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if agent_id not in orch.agents:
        return JSONResponse({"error": f"agent {safe_reflect(agent_id)} not found"}, status_code=404)
    return nocache_json(agent_overrides.view(orch, agent_id))


@router.put("/api/admin/agents/{agent_id}", dependencies=[Depends(admin_guard)])
async def admin_agents_put(agent_id: str, req: AgentUpdateRequest, request: Request):
    """H260 — save this agent's own model or on/off switch (every surface, or one), and the
    role and tier it is listed with. All of *updates* is saved or none of it, it survives a
    restart, and the next turn uses it. A model outside the agent's approved ones is a 422
    ``model_not_approved``; one this hub cannot use now is a 422 ``model_unavailable``."""
    from agents.core import agent_overrides
    from agents.core.routers.agents_api import _roster_kernel_denial
    from agents.core.session_runtime import RuntimeChoiceError

    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if agent_id not in orch.agents:
        return JSONResponse({"error": f"agent {safe_reflect(agent_id)} not found"}, status_code=404)
    denied = _roster_kernel_denial(orch, "override", agent_id, request)
    if denied is not None:
        return JSONResponse({"error": "kernel_denied", "detail": f"kernel denied: {denied}"}, status_code=403)
    try:
        changes = await _agent_changes(orch, agent_id, req.updates)
        await _drain_settings_write(agent_overrides.save, agent_id, req.channel, changes)
    except (agent_overrides.AgentOverrideError, RuntimeChoiceError) as exc:
        return _agent_change_refused(exc)
    except Exception as exc:
        if _is_managed_refusal(exc):
            return await _managed_refusal(exc, agent_overrides.CATEGORY)
        return _selection_write_refusal(exc)
    await _audit_row(f"{agent_id} on {req.channel or 'every surface'}: {', '.join(changes)}",
                     "agent_settings", agent_overrides.CATEGORY)
    return nocache_json({"saved": True, "agent": agent_id, "channel": req.channel, "applied": list(changes),
                         "settings": agent_overrides.view(orch, agent_id)})


@router.post("/api/admin/llm/test", dependencies=[Depends(admin_guard)])
async def admin_llm_test():
    import httpx

    from agents.core.llm.local_keys import authorize
    from agents.core.llm.local_model_inventory import hub_server_urls
    from agents.core.outbound import client_options

    urls = hub_server_urls()
    configs = [
        ("LM Studio", f"{urls['lm-studio']}/v1/models"),
        ("Ollama", f"{urls['ollama']}/api/tags"),
    ]
    results = []
    for name, url in configs:
        try:
            async with httpx.AsyncClient(timeout=5, event_hooks={"request": [authorize]},
                                         **client_options(base_url=url)) as client:
                r = await client.get(url)
                results.append({"name": name, "url": url, "ok": r.is_success, "status": r.status_code})
        except Exception as e:
            # CWE-209: log the full detail server-side, expose only a static
            # reason to the client (the raw exception can carry internal paths).
            logger.warning("admin llm/test probe failed for %s (%s): %s", name, url, e)
            results.append({"name": name, "url": url, "ok": False, "error": "connection failed"})
    return {"results": results}


class ProviderProbeRequest(BaseModel):
    provider: str | None = None
    force: bool = False
    #: H008: a row for every credential Nerva knows, checked or named with why it was not.
    report: bool = False


@router.post("/api/admin/llm/providers/probe", dependencies=[Depends(admin_guard)])
async def admin_llm_providers_probe(req: ProviderProbeRequest, request: Request):
    """H380 — prove each configured cloud provider accepts its key: one authenticated
    read of its model list (cached, rate-limited; the key and the body never returned).
    ``provider`` probes one; ``force`` re-probes a verdict older than the minimum
    interval. ``report`` (H008, ``nerva doctor --providers``) answers one row per key of
    every provider instead, each with what happened and what to do about it."""
    from agents.core.llm import provider_probe

    if req.report:
        return await _provider_report(req, request)
    if req.provider:
        try:
            result = await provider_probe.probe(req.provider.strip().lower(), force=req.force)
        except KeyError:
            return JSONResponse({"error": f"unknown provider {safe_reflect(req.provider)}"}, status_code=404)
        return nocache_json({"providers": [result]})
    return nocache_json({"providers": await provider_probe.probe_all(force=req.force)})


async def _provider_report(req: ProviderProbeRequest, request: Request):
    from agents.core.env_config import env_flag
    from agents.core.llm import provider_report

    from .custom_endpoints import _context as custom_context
    from .models_llm import _provider_install_context as package_context

    name = req.provider.strip().lower() if req.provider else None
    try:
        rows = await provider_report.report(
            name, force=req.force, custom=lambda: custom_context(request),
            packages=(lambda: package_context(request)) if env_flag("JARVIS_PROVIDER_PLUGINS") else None)
    except KeyError:
        return JSONResponse({"error": f"unknown provider {safe_reflect(req.provider)}"}, status_code=404)
    return nocache_json({"providers": rows})


# ── Admin Charts endpoint ──────────────────────────────────────

@router.get("/api/admin/stats", dependencies=[Depends(admin_guard)])
async def admin_stats():
    """Aggregated stats for admin charts: latency, usage, success rate."""
    # Import via the top-level `core.*` path (as the original web.py route did):
    # the resilience metrics + circuit-breaker registry are in-memory singletons,
    # and web.py runs with `agents/` on sys.path so `core.resilience` and
    # `agents.core.resilience` are *distinct* module objects with *distinct*
    # singletons. The resilience tests populate `core.resilience`, so this route
    # must read the same module to observe them.
    from core.resilience import _circuit_breakers, get_metrics
    from agents.core.cost_tracker import apm_summary
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    interactions = getattr(orch.learning, 'interactions', [])
    samples = getattr(orch.bench, 'samples', [])

    total = len(interactions)
    successes = sum(1 for r in interactions if r.success)
    success_rate = successes / total if total else 0.0
    latencies = [r.latency for r in interactions if r.success and r.latency > 0]
    avg_latency = statistics.mean(latencies) if latencies else 0.0

    unique_agents = set(s.agent_id for s in samples) | set(r.agent_id for r in interactions)

    agents_list = []
    for aid in sorted(unique_agents):
        results = orch.bench.get_results(aid, last_n=100) if hasattr(orch.bench, 'get_results') else []
        if results:
            r = results[0]
            agents_list.append({
                "agent_id": aid,
                "samples": r.samples,
                "success_rate": round(r.success_rate, 3),
                "p50_latency": round(r.median_latency, 2),
                "p95_latency": round(r.p95_latency, 2),
                "avg_latency": round(r.mean_latency, 2),
                "model": r.model,
            })
        else:
            agent_records = [x for x in interactions if x.agent_id == aid]
            if agent_records:
                agent_lat = [x.latency for x in agent_records if x.success and x.latency > 0]
                agents_list.append({
                    "agent_id": aid,
                    "samples": len(agent_records),
                    "success_rate": round(sum(1 for x in agent_records if x.success) / len(agent_records), 3),
                    "p50_latency": round(statistics.median(agent_lat), 2) if len(agent_lat) > 1 else round(agent_lat[0], 2) if agent_lat else 0,
                    "p95_latency": 0,
                    "avg_latency": round(statistics.mean(agent_lat), 2) if agent_lat else 0,
                    "model": "",
                })

    daily_map = defaultdict(lambda: {"total": 0, "successful": 0, "failed": 0, "latencies": []})
    zone = owner_clock.zone()
    for r in interactions:
        d = owner_clock.at(r.timestamp, zone).date().isoformat()
        daily_map[d]["total"] += 1
        if r.success:
            daily_map[d]["successful"] += 1
            if r.latency > 0:
                daily_map[d]["latencies"].append(r.latency)
        else:
            daily_map[d]["failed"] += 1
    daily = []
    for d in sorted(daily_map.keys()):
        entry = daily_map[d]
        daily.append({
            "date": d,
            "total": entry["total"],
            "successful": entry["successful"],
            "failed": entry["failed"],
            "avg_latency": round(statistics.mean(entry["latencies"]), 2) if entry["latencies"] else 0,
        })

    channels = defaultdict(int)
    for r in interactions:
        ch = (r.metadata or {}).get("channel", "unknown")
        channels[ch] += 1

    error_types = {}
    if hasattr(orch.learning, 'get_failure_patterns'):
        for aid in unique_agents:
            patterns = orch.learning.get_failure_patterns(aid)
            for err, count in patterns:
                error_types[err] = error_types.get(err, 0) + count
    error_types_list = sorted(error_types.items(), key=lambda x: -x[1])[:10]

    # Route usage
    route_usage = orch.learning.get_route_counts() if hasattr(orch.learning, 'get_route_counts') else {}

    # Cost: the meter's own totals. It keeps no figure for what caching saved.
    apm = await asyncio.to_thread(apm_summary)
    cost_estimates = {
        "total": apm["totals"]["cost_usd"],
        "total_savings": None,
        "total_interactions": apm["totals"]["runs"],
        "unpriced_calls": apm["totals"]["unpriced_calls"],
        "per_model": {row["model"]: {"calls": row["runs"], "total": row["cost_usd"],
                                     "unpriced_calls": row["unpriced_calls"]} for row in apm["by_model"]},
    }

    # Resilience metrics
    resilience_metrics = get_metrics().get_stats()
    circuit_breaker_states = {
        key: {
            "state": cb.state,
            "failure_count": cb.failure_count,
            "last_failure_time": cb.last_failure_time,
        }
        for key, cb in _circuit_breakers.items()
    }

    return nocache_json({
        "overview": {
            "total_interactions": total,
            "success_rate": round(success_rate, 3),
            "avg_latency": round(avg_latency, 2),
            "agents_tracked": len(unique_agents),
        },
        "agents": agents_list,
        "daily": daily[-30:],
        "channels": dict(channels),
        "error_types": [[k, v] for k, v in error_types_list],
        "route_usage": route_usage,
        "cost_estimates": cost_estimates,
        "resilience": resilience_metrics,
        "circuit_breakers": circuit_breaker_states,
    })
