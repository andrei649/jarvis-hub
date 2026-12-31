"""Mixture-of-Agents (MoA) committee presets & resilient execution routes (H032)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agents.core.app_state import get_orch
from agents.core.llm.data_handling import DataHandlingRefused
from agents.core.llm.hybrid_router import LocalBackendUnavailableError, ModelNotApprovedError
from agents.core.llm.moa import (
    PRESET_NAME_RE,
    MoAConfigError,
    delete_preset,
    get_active_preset_name,
    get_preset,
    list_presets,
    recent_runs,
    save_preset,
    set_active_preset,
    validate_preset,
)
from agents.core.llm.selection_guards import UnsafeLocalModel, choices_from_moa, refuse_unsafe_local
from agents.core.managed_scope import check_llm_write
from agents.core.routers._component import require_component
from agents.core.routers._deps import admin_guard
from agents.core.security.log_redaction import scrub_record
from agents.core.security.store_seal import MaskedEdit, restore_edit
from agents.core.web_helpers import nocache_json, shown_json

router = APIRouter(tags=["models"])


class MoAPresetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposers: list[str] = Field(..., min_length=2, max_length=6)
    aggregator: str = Field(..., min_length=1, max_length=256)
    description: str = Field(default="", max_length=240)
    min_quorum: int | None = Field(default=None, ge=1, le=6)
    timeout_s: float = Field(default=45.0, ge=2.0, le=180.0)
    temperature: float = Field(default=0.6, ge=0.0, le=1.5)
    local_only: bool = False
    proposer_max_tokens: int = Field(default=0, ge=0, le=16384)
    redact_proposals: bool = False
    #: What all members share for one answer (H419). Not named: the default budget; 0: no such limit.
    max_seconds: float | None = Field(default=None, ge=0.0, le=3600.0)
    max_output_tokens: int | None = Field(default=None, ge=0, le=1_000_000)
    max_cost_usd: float = Field(default=0.0, ge=0.0, le=1000.0)


class MoAActiveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=64)


class MoARunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset: str = Field(..., min_length=1, max_length=64)
    prompt: str = Field(..., min_length=1, max_length=32000)
    agent: str = Field(default="jarvis", min_length=1, max_length=64)
    system: str = Field(default="", max_length=8000)
    max_tokens: int = Field(default=1024, ge=1, le=16384)


def _invalidate_router_cache() -> None:
    orch = get_orch()
    llm_router = getattr(orch, "llm_router", None) if orch is not None else None
    cache = getattr(llm_router, "_moa_backend_cache", None)
    if isinstance(cache, dict):
        cache.clear()


@router.get("/api/llm/moa/presets", dependencies=[Depends(admin_guard)])
async def moa_list_presets():
    """List saved MoA committee presets, active preset name, and metadata-only run telemetry."""
    presets, active = await asyncio.to_thread(
        lambda: ([p.to_dict() for p in list_presets()], get_active_preset_name())
    )
    return nocache_json(
        {
            "presets": scrub_record(presets),      # H495
            "active": active,
            "recent_runs": recent_runs()[:20],
        }
    )


@router.put("/api/llm/moa/presets/{name}", dependencies=[Depends(admin_guard)])
async def moa_put_preset(name: str, body: MoAPresetBody):
    """Create or update a named MoA committee preset."""
    try:
        kept = await asyncio.to_thread(lambda: next((p.description for p in list_presets() if p.name == name), ""))
        body.description = restore_edit(kept, body.description)
        preset = validate_preset(
            name,
            proposers=body.proposers,
            aggregator=body.aggregator,
            description=body.description,
            min_quorum=body.min_quorum,
            timeout_s=body.timeout_s,
            temperature=body.temperature,
            local_only=body.local_only,
            proposer_max_tokens=body.proposer_max_tokens,
            redact_proposals=body.redact_proposals,
            max_seconds=body.max_seconds,
            max_output_tokens=body.max_output_tokens,
            max_cost_usd=body.max_cost_usd,
        )
        await asyncio.to_thread(lambda: refuse_unsafe_local(choices_from_moa(preset, get_preset(preset.name))))
        saved = await asyncio.to_thread(save_preset, preset)
    except UnsafeLocalModel as exc:
        return nocache_json(exc.payload(), status_code=409)
    except (MoAConfigError, MaskedEdit) as exc:
        return nocache_json({"error": "invalid_moa_preset", "detail": str(exc)}, status_code=422)
    _invalidate_router_cache()
    return shown_json({"ok": True, "preset": saved.to_dict()})


@router.delete("/api/llm/moa/presets/{name}", dependencies=[Depends(admin_guard)])
async def moa_delete_preset(name: str):
    """Delete a named MoA committee preset (clears active if it was active)."""
    clean = (name or "").strip()
    if not PRESET_NAME_RE.fullmatch(clean):
        return nocache_json({"error": "invalid_moa_preset", "detail": "invalid preset name"}, status_code=422)
    was_active = await asyncio.to_thread(get_active_preset_name) == clean
    check_llm_write(selection=was_active)
    deleted = await asyncio.to_thread(delete_preset, clean)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"unknown MoA preset '{clean}'")
    _invalidate_router_cache()
    active = await asyncio.to_thread(get_active_preset_name)
    return nocache_json({"ok": True, "deleted": clean, "active": active})


@router.post("/api/llm/moa/active", dependencies=[Depends(admin_guard)])
async def moa_set_active(body: MoAActiveBody):
    """Activate a saved MoA committee preset globally, or clear active preset when name is null/blank."""
    check_llm_write(selection=True)
    chosen = await asyncio.to_thread(get_preset, body.name or "")
    try:
        if chosen is not None:
            await asyncio.to_thread(lambda: refuse_unsafe_local(choices_from_moa(chosen)))
        selected = await asyncio.to_thread(set_active_preset, body.name)
    except UnsafeLocalModel as exc:
        return nocache_json(exc.payload(), status_code=409)
    except MoAConfigError as exc:
        return nocache_json({"error": "unknown_moa_preset", "detail": str(exc)}, status_code=404)
    _invalidate_router_cache()
    return nocache_json(
        {
            "ok": True,
            "active": selected.name if selected is not None else None,
            "preset": selected.to_dict() if selected is not None else None,
        }
    )


@router.post("/api/llm/moa/run", dependencies=[Depends(admin_guard)])
async def moa_run_preset(body: MoARunBody):
    """Ask one preset once, outside any conversation: the answer, what each model did and cost, what
    each advisor said and where the answer says they differ."""
    orch, llm_router, unavailable = require_component("llm_router", "router_unavailable")
    if unavailable is not None or not hasattr(llm_router, "resolve_moa_preset"):
        return nocache_json({"error": "router_unavailable", "detail": "LLM router is not initialized"}, status_code=503)
    try:
        from agents.core.orchestrator import Orchestrator

        backend, model_id, route = llm_router.resolve_moa_preset(body.agent, body.preset)
        own_bill = getattr(orch, "_own_bill", None)          # its models' cost rows, as a turn writes them
        bill_ctx = own_bill(body.prompt, "moa") if callable(own_bill) else Orchestrator._own_bill(orch, body.prompt, "moa")
        async with bill_ctx:
            answer, run = await backend.convene(body.prompt, body.system, body.max_tokens)
    except MoAConfigError as exc:
        return nocache_json({"error": "invalid_moa_preset", "detail": str(exc)}, status_code=422)
    except (ModelNotApprovedError, DataHandlingRefused) as exc:
        return nocache_json({"error": "moa_policy_refused", "detail": str(exc)}, status_code=409)
    except LocalBackendUnavailableError as exc:
        return nocache_json({"error": "moa_backend_unavailable", "detail": str(exc)}, status_code=503)
    except RuntimeError as exc:
        return nocache_json({"error": "moa_quorum_failed", "detail": str(exc)}, status_code=502)
    return nocache_json(
        {
            "ok": True,
            "model": model_id,
            "route": route,
            "answer": answer,
            "telemetry": run.entry,
            "said": (detail := backend.detail(run))["said"],
            "differences": detail["differences"],
        }
    )
