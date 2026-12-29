"""Models / LLM-control endpoints — extracted from web.py (CLN-3).

Covers two address spaces that together form the LLM-control surface:

* `/api/llm/*` — GBNF grammar generation (H13.2), the OpenRouter `/model`
  hot-swap parser (H20.2), the MoE thinking-routing preview (H13.4), the
  cloud key pools (``routers/key_pools``, H12.20/H033/H372), and the LM Studio lifecycle controls
  (start server / load / unload).
* `/api/models/*` — local-model browse + switch (H12.9): list models from the
  live local backends (LM Studio + Ollama) and activate one on the router.

Orchestrator-only state is read at request time via `get_orch()`. One web.py
helper is kept in `web.py` because the local-models test suite monkeypatches it
on the module (`monkeypatch.setattr(web, "_list_local_models", ...)`). The helper
delegates to the shared local-model inventory and is reached at request time through
`sys.modules.get("agents.web")._list_local_models` so the monkeypatch is observed
and there is no static import edge back into web. `put_category` is imported here
directly from its leaf module (`core.settings_db`); the local-models suite patches
it in this module's namespace. The LM Studio lifecycle helpers `_lmstudio_or_503`
/ `_llm_status_code` were used only by this domain and are moved here verbatim.
"""

import asyncio
import sys
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool

from core.settings_db import defer_model_epoch_invalidation, get_value, put_category

from agents.core.app_state import get_orch
from agents.core.env_config import env_flag
from agents.core.llm import local_fitness
from agents.core.llm.local_model_inventory import invalidate_local_model_inventory_cache
from agents.core.routers import key_pools
from agents.core.routers._deps import admin_guard, user_guard
from agents.core.web_helpers import logger, nocache_json

router = APIRouter(tags=["models"])
router.include_router(key_pools.router)     # the key pools and their management (H12.20, H033, H372)
_model_switch_lock = asyncio.Lock()


@router.get("/api/llm/roles", dependencies=[Depends(user_guard)])
async def llm_roles():
    """Inspect configured model roles without probing providers or exposing keys."""
    from agents.core.llm.model_roles import describe

    # Even a loopback URL can carry userinfo or a secret query parameter. The
    # role view needs identity/locality, not connection addresses.
    roles = [{key: value for key, value in row.items() if key != "base_url"}
             for row in describe()]
    return nocache_json({"roles": roles, "reachable": None})


def _web():
    # Always present at request time (the app is running). Not an import edge.
    # `_list_local_models` is monkeypatched on `agents.web` by the local-models
    # test suite, so it must be resolved here on each call.
    return sys.modules.get("agents.web")


@router.get("/api/llm/catalog", dependencies=[Depends(admin_guard)])
async def llm_catalog(find: str = Query("", max_length=200), provider: str = Query("", max_length=128),
                      name: str = Query("", max_length=256)):
    """The model list on this hub (H359): its date; with ``find``, the models with that name and
    the providers that serve each; with ``provider`` and ``name``, the exact model they mean.
    No provider and no public list is contacted."""
    view = await asyncio.to_thread(_catalog_view, find)
    if provider:
        view["means"] = await asyncio.to_thread(_catalog_name, provider, name)
    return nocache_json(view)


def _catalog_name(provider: str, name: str) -> dict:
    """What a provider's and a model's name stand for; empty ``provider`` when no provider has it."""
    from agents.core.llm import catalog_identity, model_catalog

    exact = catalog_identity.provider_id(provider)
    out: dict = {"provider": exact or "", "model": name.strip(), "candidates": [], "about": None}
    if exact and out["model"]:
        try:
            out["model"] = model_catalog.choice(exact, out["model"])
        except model_catalog.AmbiguousModel as exc:
            out["candidates"] = list(exc.candidates)
        else:
            out["about"] = model_catalog.about(exact, out["model"])
    return out


def _catalog_view(find: str) -> dict:
    from agents.core.llm import model_catalog
    from agents.core.llm.catalog_identity import group_of
    from agents.core.llm.fallback_settings import cloud_fallback_providers
    from agents.core.llm.providers import get_profile, provider_catalog

    keyed = [row["id"] for row in provider_catalog() if row["configured"] and row["id"] in cloud_fallback_providers()]
    found = model_catalog.find(find, keyed=keyed) if find.strip() else {"models": [], "more": 0, "provider": None}
    for model in found["models"]:
        for offer in model["offers"]:
            offer.update(provider_name=get_profile(offer["provider"]).display_name, group=group_of(offer["provider"]))
    return {**model_catalog.summary(), "find": found}


@router.post("/api/llm/catalog/refresh", dependencies=[Depends(admin_guard)])
async def llm_catalog_refresh():
    """Read https://models.dev once, because the owner asked. The request holds nothing of the
    hub or its owner; when it fails, the list in use stays."""
    from agents.core.llm import model_catalog

    done = await model_catalog.refresh()
    return nocache_json({**done, **await asyncio.to_thread(model_catalog.summary)},
                        status_code=200 if done["ok"] else 502)


@router.post("/api/llm/grammar", dependencies=[Depends(user_guard)])
async def llm_grammar(req: Request):
    """Generate a GBNF grammar from a JSON schema or tool spec (constrained decoding)."""
    from agents.core.llm.grammar import json_schema_to_gbnf, tool_to_gbnf
    try:
        body = await req.json()
    except Exception:
        body = {}
    if (body or {}).get("tool"):
        return nocache_json({"gbnf": tool_to_gbnf(body["tool"])})
    if (body or {}).get("schema"):
        return nocache_json({"gbnf": json_schema_to_gbnf(body["schema"])})
    return JSONResponse({"error": "schema or tool required"}, status_code=400)


class ModelSwapBody(BaseModel):
    command: str = Field(..., max_length=200)


@router.post("/api/llm/openrouter", dependencies=[Depends(admin_guard)])
async def llm_openrouter_swap(body: ModelSwapBody):
    """H20.2 — parse a `/model` hot-swap command; report OpenRouter availability."""
    from agents.core.llm.key_pools import pool_for
    from agents.core.llm.openrouter import parse_model_command, OPENROUTER_BASE
    parsed = parse_model_command(body.command)
    if parsed is None:
        return nocache_json({"ok": False, "reason": "not_a_model_command"}, status_code=422)
    return nocache_json({"ok": True, "parsed": parsed, "base": OPENROUTER_BASE,
                         "configured": pool_for("openrouter").size > 0})


class MoERouteBody(BaseModel):
    prompt: str = Field(..., max_length=8000)
    model: str = Field("gpt-oss-20b", max_length=80)


@router.post("/api/llm/moe/route", dependencies=[Depends(admin_guard)])
async def llm_moe_route(body: MoERouteBody):
    """H13.4 — preview the MoE thinking/non-thinking routing decision."""
    from agents.core.llm.moe_routing import route_moe
    return nocache_json(route_moe(body.prompt, model=body.model))


# ── Local model management (browse / switch) — H12.9 ─────────────
#
# Surfaces models available in the live local backends (LM Studio + Ollama,
# the same providers the HybridRouter talks to) so the HUD can browse them,
# see which is active, and switch with a single click — Jan.ai style.
#
# `_list_local_models` stays in web.py as a compatibility seam because the test
# suite monkeypatches it on that module. It delegates to the shared inventory and
# is read here via `_web()._list_local_models()` so those patches are observed.


@router.get("/api/models/local", dependencies=[Depends(admin_guard)])
async def models_local_list():
    """List local models from LM Studio / Ollama and mark the active one."""
    catalog = await _web()._list_local_models()
    # H23.2 (opt-in): teach the model-info registry the fingerprints of whatever the
    # local backends currently report, so traces can be stamped with {id, version,
    # quant, sha256}. Best-effort; a no-op when JARVIS_MODEL_INFO is unset (registry
    # is None) and never fatal to the listing.
    orch = get_orch()
    reg = getattr(orch, "model_info", None) if orch else None
    if reg is not None:
        try:
            reg.ingest_listing(catalog)
        except Exception:
            logger.debug("model_info ingest_listing failed", exc_info=True)
    try:
        await local_fitness.annotate(catalog)       # H634: each model with what was measured of it
    except Exception:
        logger.warning("the local model measurements could not be read", exc_info=True)
    try:
        from agents.core.llm.local_capacity import read_memory

        catalog["memory"] = (await asyncio.to_thread(read_memory)).public()     # H382: what is free now
    except Exception:
        logger.warning("the free memory could not be measured", exc_info=True)
    return nocache_json(catalog)


class LocalModelMeasure(BaseModel):
    model: str = Field(..., min_length=1, max_length=256)
    provider: Literal["lm-studio", "ollama"]


@router.get("/api/models/local/measure", dependencies=[Depends(admin_guard)])
async def models_local_measure_state():
    """H634: the measurement that runs now or ran last on this hub; null before the first."""
    return nocache_json({"run": local_fitness.MEASURER.state,
                         "minimum_tokens": await asyncio.to_thread(local_fitness.floor_tokens)})


@router.post("/api/models/local/measure", dependencies=[Depends(admin_guard)])
async def models_local_measure(body: LocalModelMeasure):
    """H634: measure one installed local model on this computer: the context that really works,
    the memory it takes and its speed. It sends made-up text to that model only, loads the model
    (which can unload another) and keeps the computer busy for minutes. One at a time."""
    if getattr(get_orch(), "llm_router", None) is None:
        return nocache_json({"error": "not initialized"}, status_code=503)
    if not local_fitness.MEASURER.start(body.provider, body.model):
        return nocache_json({"error": "measurement_running", "detail": "Another model is being measured. "
                             "Wait for it or stop it."}, status_code=409)
    return nocache_json({"run": local_fitness.MEASURER.state}, status_code=202)


@router.delete("/api/models/local/measure", dependencies=[Depends(admin_guard)])
async def models_local_measure_stop():
    """H634: stop the running measurement. Nothing is saved from it."""
    stopped = await local_fitness.MEASURER.cancel()
    return nocache_json({"stopped": stopped, "run": local_fitness.MEASURER.state})


@router.get("/api/models/info", dependencies=[Depends(admin_guard)])
async def models_info():
    """H23.2 read surface: recorded model fingerprints ``{id, version, quant, sha256}``
    for reproducibility — which exact model build produced each run.

    A pure read of the in-memory registry (populated as a side effect of listing local
    models / running traced requests). Reports ``enabled: false`` with empty data when
    JARVIS_MODEL_INFO is unset."""
    orch = get_orch()
    reg = getattr(orch, "model_info", None) if orch else None
    if reg is None:
        return nocache_json({"enabled": False, "models": [],
                             "stats": {"total": 0, "with_sha256": 0, "with_quant": 0}})
    return nocache_json({"enabled": True, "models": reg.all(), "stats": reg.stats()})


@router.get("/api/models/pace", dependencies=[Depends(admin_guard)])
async def models_pace():
    """H414: how long each model took to begin and how fast it wrote, over its newest answers in the chats.
    Measured by the ``reply-pace`` plugin; empty while that is switched off."""
    orch = get_orch()
    plugin = orch.plugins.get("reply-pace") if orch is not None else None
    return nocache_json({"enabled": plugin is not None, "models": plugin.summary() if plugin is not None else []})


class LocalModelSwitch(BaseModel):
    model: str = Field(..., min_length=1)
    provider: Literal["lm-studio", "ollama"] | None = None


def _local_provider_name(router_) -> str:
    value = getattr(router_, "_backend_name", None)
    return value.strip() if isinstance(value, str) and value.strip() else "none"


async def _restore_local_provider(
    router_,
    *,
    provider: str,
    backend_type,
    default_model,
    runtime_model: str | None,
) -> dict[str, bool]:
    """Attempt and verify persisted plus live cross-provider rollback."""
    settings_write_ok = False
    # G1 — a setting the administrator pinned was never changed and stays the pin: the
    # rollback restores only the others, and does not count the pinned one as lost.
    try:
        from agents.core.settings_db import managed_setting_names

        pinned = set(managed_setting_names("llm"))
    except Exception:  # noqa: BLE001
        pinned = set()
    restore = {key: value for key, value in
               (("backend_type", backend_type), ("default_model", default_model))
               if f"llm.{key}" not in pinned}
    try:
        if restore:
            updated, skipped = put_category("llm", restore)
            settings_write_ok = updated == len(restore) and not skipped
        else:
            settings_write_ok = True
    except Exception:
        logger.warning("model rollback settings write failed")

    settings_readback_ok = False
    try:
        read_back = {key: get_value("llm", key, None) for key in restore}      # every key read
        settings_readback_ok = all(read_back[key] == value for key, value in restore.items())
    except Exception:
        logger.warning("model rollback settings readback failed")

    provider_restored = False
    try:
        router_.backend_type = backend_type
        await router_.detect()
        provider_restored = _local_provider_name(router_) == provider
    except Exception:
        logger.warning("model rollback provider restore failed")

    runtime_model_restored = False
    if provider_restored:
        try:
            if getattr(router_, "active_model", None) != runtime_model:
                router_.set_active_model(runtime_model)
            runtime_model_restored = getattr(router_, "active_model", None) == runtime_model
        except Exception:
            logger.warning("model rollback active model restore failed")

    result = {
        "settings_write": settings_write_ok,
        "settings_readback": settings_readback_ok,
        "provider": provider_restored,
        "runtime_model": runtime_model_restored,
    }
    result["ok"] = all(result.values())
    return result


async def _finish_local_provider_restore(
    router_, **restore_kwargs
) -> tuple[dict[str, bool], bool]:
    """Finish rollback before propagating cancellation to the switch caller."""
    restore = asyncio.create_task(_restore_local_provider(router_, **restore_kwargs))
    cancelled_during_restore = False
    while not restore.done():
        try:
            await asyncio.shield(restore)
        except asyncio.CancelledError:
            # Keep the shared switch lock held until the live and persisted
            # pair is restored, even if the client cancels more than once.
            cancelled_during_restore = True
    return restore.result(), cancelled_during_restore


async def _adopt_local_provider(router_, *, provider: str, model: str) -> dict[str, bool]:
    """Persist and adopt one exact local provider, rolling back on failure."""
    old_provider = _local_provider_name(router_)
    old_runtime_model = getattr(router_, "active_model", None)
    old_backend_type = get_value("llm", "backend_type", "auto")
    old_default_model = get_value("llm", "default_model", "")

    try:
        with defer_model_epoch_invalidation():
            updated, skipped = put_category(
                "llm", {"backend_type": provider, "default_model": model}
            )
        if updated != 2 or skipped:
            raise RuntimeError("provider selection was not fully persisted")
        # Base LLMRouter instances honor this directly; HybridRouter.detect()
        # deliberately reloads the same value from the setting persisted above.
        router_.backend_type = provider
        await router_.detect()
        if _local_provider_name(router_) != provider:
            raise RuntimeError("provider adoption did not take effect")
        router_.set_active_model(model)
    except asyncio.CancelledError:
        with defer_model_epoch_invalidation():
            rollback, _ = await _finish_local_provider_restore(
                router_,
                provider=old_provider,
                backend_type=old_backend_type,
                default_model=old_default_model,
                runtime_model=old_runtime_model,
            )
        if not rollback["ok"]:
            logger.critical(
                "local provider rollback incomplete after cancelled adoption to %s",
                provider,
            )
        raise
    except Exception:
        with defer_model_epoch_invalidation():
            rollback, cancelled_during_restore = await _finish_local_provider_restore(
                router_,
                provider=old_provider,
                backend_type=old_backend_type,
                default_model=old_default_model,
                runtime_model=old_runtime_model,
            )
        if cancelled_during_restore:
            if not rollback["ok"]:
                logger.critical(
                    "local provider rollback incomplete after cancelled adoption to %s",
                    provider,
                )
            raise asyncio.CancelledError from None
        return {"adopted": False, "rollback_complete": rollback["ok"]}

    invalidate_local_model_inventory_cache()
    return {"adopted": True, "rollback_complete": True}


async def _switch_local_model_locked(
    router_, model_id: str, provider: Literal["lm-studio", "ollama"] | None = None
):
    """Resolve and apply a switch while the caller holds `_model_switch_lock`."""
    catalog = await _web()._list_local_models()
    matches = [
        model
        for model in catalog["models"]
        if model.get("id") == model_id
        and model.get("available") is True
        and (provider is None or model.get("provider") == provider)
    ]
    available = sorted(
        {
            model["id"]
            for model in catalog["models"]
            if model.get("available") is True
            and (provider is None or model.get("provider") == provider)
        }
    )
    if not matches:
        if provider is not None:
            return nocache_json(
                {
                    "error": "requested model/provider pair is not available locally",
                    "provider": provider,
                },
                status_code=404,
            )
        return nocache_json(
            {"error": f"model '{model_id}' not available locally", "available": available},
            status_code=404,
        )
    providers = sorted({model.get("provider") for model in matches if model.get("provider")})
    if len(providers) != 1:
        return nocache_json(
            {"error": "model id is ambiguous across local providers", "providers": providers},
            status_code=409,
        )

    target_provider = provider or providers[0]
    current_provider = _local_provider_name(router_)
    previous_model = getattr(router_, "active_model", None)
    # G1 — a pinned model (or provider) is refused before the live router is touched.
    from agents.core.managed_scope import ManagedRefused, check_setting_write

    try:
        check_setting_write("llm", "default_model", model_id)
        if target_provider != current_provider:
            check_setting_write("llm", "backend_type", target_provider)
    except ManagedRefused as exc:
        from . import admin

        return await admin._managed_refusal(exc, "llm")
    # H634: the model in use now is not refused, only a change to an unsafe one.
    if (target_provider, model_id) != (current_provider, previous_model):
        unsafe = await local_fitness.refusal(target_provider, model_id)
        if unsafe is not None:
            return nocache_json({"error": "local_model_unsafe", "detail": local_fitness.refusal_text(model_id, unsafe),
                                 "reason": unsafe["code"], "remedy": unsafe["remedy"], "model": model_id,
                                 "provider": target_provider}, status_code=409)
    if target_provider != current_provider:
        if target_provider not in {"lm-studio", "ollama"}:
            return nocache_json(
                {
                    "error": "local provider could not be adopted",
                    "provider": target_provider,
                },
                status_code=409,
            )
        adoption = await _adopt_local_provider(
            router_, provider=target_provider, model=model_id
        )
        if not adoption["adopted"]:
            if not adoption["rollback_complete"]:
                logger.error(
                    "local provider adoption rollback incomplete for %s",
                    target_provider,
                )
                return nocache_json(
                    {
                        "error": "local provider adoption rollback incomplete",
                        "provider": target_provider,
                    },
                    status_code=500,
                )
            return nocache_json(
                {
                    "error": "local provider could not be adopted",
                    "provider": target_provider,
                },
                status_code=409,
            )
        from agents.core.status_cache_epoch import EPOCHS

        EPOCHS.invalidate_selection()
        return nocache_json(
            {"ok": True, "active": model_id, "provider": target_provider}
        )

    router_.set_active_model(model_id)
    if previous_model != model_id:
        from agents.core.status_cache_epoch import EPOCHS

        EPOCHS.invalidate_selection()
    try:
        put_category("llm", {"default_model": model_id})
        if callable(settled := getattr(router_, "settings_moved", None)):
            settled()                   # H208: the router notes that it holds this choice
    except Exception:
        # Persistence is best-effort; the live switch already took effect.
        logger.warning("active model switched but settings persistence failed")

    return nocache_json({"ok": True, "active": model_id, "provider": target_provider})


@router.post("/api/models/local/switch", dependencies=[Depends(admin_guard)])
async def models_local_switch(body: LocalModelSwitch):
    """Set the active local model on the live router and persist the choice.

    The model must be present in one of the local backends. The selection is
    written to `llm.default_model` (settings_db) so it survives a restart, and
    applied immediately to the running HybridRouter. Switches are serialized
    across their authoritative catalog decision and complete live/persisted
    mutation so one request cannot roll back another.
    """
    orch = get_orch()
    if not orch or getattr(orch, "llm_router", None) is None:
        return nocache_json({"error": "not initialized"}, status_code=503)

    async with _model_switch_lock:
        return await _switch_local_model_locked(
            orch.llm_router, body.model, provider=body.provider
        )


# ── LM Studio lifecycle control (start server / load / unload) ───
# Jarvis connects to a running LM Studio and auto-detects the model; these let
# the operator (or Jarvis) actually start the server and load/unload a model via
# the `lms` CLI. Admin-guarded, like the model-switch endpoint above.

class LMLoad(BaseModel):
    model: str = Field(..., min_length=1, max_length=200)
    #: H382: unload loaded models for it when it does not fit beside them, as few as it takes.
    make_room: StrictBool = False


class LMUnload(BaseModel):
    model: str | None = Field(default=None, max_length=200)


def _lmstudio_or_503():
    orch = get_orch()
    if not orch or getattr(orch, "lmstudio", None) is None:
        return None, nocache_json({"error": "not initialized"}, status_code=503)
    return orch.lmstudio, None


def _llm_status_code(result: dict) -> int:
    """Map a controller result status to an HTTP code (disabled/blocked → 403)."""
    return {"ok": 200, "disabled": 403, "blocked": 403, "rejected": 400,
            "ambiguous": 409, "no_room": 409}.get(result.get("status"), 502)


def _restore_lifecycle_router_pair(
    router_, *, provider: str, runtime_model: str | None
) -> bool:
    """Keep LM Studio lifecycle independent from the configured routing pair."""
    if _local_provider_name(router_) != provider:
        return False
    if getattr(router_, "active_model", None) == runtime_model:
        return True
    try:
        router_.set_active_model(runtime_model)
    except Exception:
        return False
    return (
        _local_provider_name(router_) == provider
        and getattr(router_, "active_model", None) == runtime_model
    )


@router.get("/api/llm/daily-spend", dependencies=[Depends(admin_guard)])
async def daily_spend(day: str | None = None):
    """Local estimates for one UTC day and the limit in effect today."""
    from agents.core.llm.cloud_spend import effective_cap
    from agents.core.llm.spend_report import spend_day

    if day is not None:
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except ValueError:
            return nocache_json({"ok": False, "reason": "invalid_utc_day"}, status_code=422)
    try:
        report = await asyncio.to_thread(spend_day, day)
        cap = await asyncio.to_thread(effective_cap, getattr(get_orch(), "llm_router", None))
        return nocache_json({"ok": True, **report, "cap_usd": cap,
                             "cap_reached": bool(cap and report["today_usd"] >= cap)})
    except Exception:
        return nocache_json({"ok": False, "reason": "cost_meter_unavailable"}, status_code=503)


@router.post("/api/llm/daily-spend/check", dependencies=[Depends(admin_guard)])
async def check_daily_spend():
    """H370 — ask OpenRouter what it charged this key today and set it against the hub's own total."""
    from agents.core.llm.spend_report import check_openrouter

    try:
        return nocache_json(await check_openrouter(getattr(get_orch(), "llm_router", None)))
    except Exception:
        logger.warning("the day's cloud cost could not be checked", exc_info=True)
        return nocache_json({"ok": False, "reason": "cost_meter_unavailable",
                             "message": "Nerva's own record of today could not be read."}, status_code=503)


@router.get("/api/llm/quota", dependencies=[Depends(admin_guard)])
async def llm_quota():
    """H373 — each cloud backend's quota as its own responses report it (requests and tokens
    left, when they reset) and any shared 429 block, from every process on this hub."""
    import asyncio

    from agents.core.llm import quota

    try:
        rows = await asyncio.to_thread(quota.usage)
        return nocache_json({"ok": True, "providers": rows})   # built here: a row JSON cannot carry is a 503 too
    except Exception:
        return nocache_json({"ok": False, "reason": "quota_unavailable", "providers": []}, status_code=503)


@router.get("/api/llm/status", dependencies=[Depends(admin_guard)])
async def llm_status():
    """Live LM Studio controller state for the admin UI.

    Returns ``{online, enabled, server_url, active_model}`` from
    ``LMStudioController.status()``. Degrades gracefully when the controller is
    not wired yet (orchestrator still booting) so the status card can render an
    honest "unavailable" instead of erroring."""
    ctrl, err = _lmstudio_or_503()
    if err:
        return err
    try:
        return nocache_json(await ctrl.status())
    except Exception:
        # status() never raises by design, but never let host control crash the
        # endpoint — degrade to an offline/unavailable shape the UI can render.
        return nocache_json(
            {"online": False, "enabled": getattr(ctrl, "enabled", False),
             "server_url": getattr(ctrl, "server_url", ""), "active_model": None},
            status_code=200,
        )


@router.post("/api/llm/server/start", dependencies=[Depends(admin_guard)])
async def llm_server_start():
    ctrl, err = _lmstudio_or_503()
    if err:
        return err
    result = await ctrl.start_server(agent="jarvis")
    return nocache_json(result, status_code=_llm_status_code(result))


@router.post("/api/llm/load", dependencies=[Depends(admin_guard)])
async def llm_load(body: LMLoad):
    ctrl, err = _lmstudio_or_503()
    if err:
        return err
    async with _model_switch_lock:
        orch = get_orch()
        live_router = getattr(orch, "llm_router", None) if orch else None
        previous_provider = _local_provider_name(live_router)
        previous_model = getattr(live_router, "active_model", None)
        result = await ctrl.load_model(body.model, agent="jarvis", **({"make_room": True} if body.make_room else {}))
        # After a refusal too: models may have been unloaded for a load that then failed (H382).
        coherent = _restore_lifecycle_router_pair(
            live_router,
            provider=previous_provider,
            runtime_model=previous_model,
        )
        invalidate_local_model_inventory_cache()
        if result.get("status") == "ok":
            if not coherent:
                logger.error("local model load left router state incoherent")
                return nocache_json(
                    {"error": "local model lifecycle router state incoherent"},
                    status_code=500,
                )
            return nocache_json(result)
        return nocache_json(result, status_code=_llm_status_code(result))


@router.post("/api/llm/unload", dependencies=[Depends(admin_guard)])
async def llm_unload(body: LMUnload):
    ctrl, err = _lmstudio_or_503()
    if err:
        return err
    async with _model_switch_lock:
        orch = get_orch()
        live_router = getattr(orch, "llm_router", None) if orch else None
        previous_provider = _local_provider_name(live_router)
        previous_model = getattr(live_router, "active_model", None)
        result = await ctrl.unload_model(body.model, agent="jarvis")
        if result.get("status") == "ok":
            coherent = _restore_lifecycle_router_pair(
                live_router,
                provider=previous_provider,
                runtime_model=previous_model,
            )
            invalidate_local_model_inventory_cache()
            if not coherent:
                logger.error("local model unload left router state incoherent")
                return nocache_json(
                    {"error": "local model lifecycle router state incoherent"},
                    status_code=500,
                )
        return nocache_json(result, status_code=_llm_status_code(result))


# Owner package installation is inert: none of these routes selects a model.
class ProviderPackageStage(BaseModel):
    model_config = {"extra": "forbid"}
    candidate: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    source: Literal["user", "legacy", "bundled", "pip"] = "user"
    profile: dict = Field(max_length=64)
    hooks: list[str] = Field(min_length=1, max_length=16)
    replacement_target: str | None = Field(default=None, max_length=128)


class ProviderPackageDecision(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    artifact_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    package_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    approved: bool
    permanent: Literal[True]


def _provider_install_context(request: Request):
    from agents.core.autonomy.consent_types import OwnerConsentActor
    from agents.core.llm.providers.install_service import get_install_service
    from agents.core.routers.autonomy import _consent_admin_current

    orch = get_orch()
    service = get_install_service(orch)
    if service is None:
        raise HTTPException(status_code=409, detail="provider_install_unavailable")
    actor = OwnerConsentActor("owner", "admin", lambda: _consent_admin_current(request, orch))
    return service, actor


def _provider_install_sync(request: Request, method: str, args: tuple, kwargs: dict):
    # The owner predicate is evaluated by the service inside this worker, at
    # the actual file-lock/signature/decision boundary.
    service, actor = _provider_install_context(request)
    return getattr(service, method)(*args, actor=actor, **kwargs)


async def _provider_install_worker(fn, *args):
    """Drain a started install operation even if its HTTP caller disconnects."""
    worker = asyncio.create_task(asyncio.to_thread(fn, *args))
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(worker)
            break
        except asyncio.CancelledError:
            cancelled = True
            if worker.done():
                result = worker.result()
                break
    if cancelled:
        raise asyncio.CancelledError
    return result


#: Provider-package steps that change what the hub can run (G1: refused in managed mode).
_PACKAGE_MUTATIONS = frozenset({"stage", "propose", "decide", "discard", "create_signing_key"})


def _provider_install_refusal(exc: Exception, code: str = "provider_install_refused", *, field: str = "detail"):
    """The refusal with its reason. Only the package code's own fixed sentences are repeated:
    another exception can quote a path or a value of the request."""
    from agents.core.llm.providers.packages import ProviderPackageError

    said = {"message": str(exc)} if type(exc) is ProviderPackageError else {}
    return nocache_json({field: code, **said}, status_code=409)


def _refuse_package_change_when_managed() -> None:
    from agents.core.managed_scope import check_llm_write

    check_llm_write(selection=False)


async def _provider_install_call(request: Request, method: str, *args, **kwargs):
    from agents.core.llm.providers.packages import ProviderPackageError

    if method in _PACKAGE_MUTATIONS:
        _refuse_package_change_when_managed()       # G1: ManagedRefused → 409, audited

    try:
        result = await _provider_install_worker(_provider_install_sync,
                                                request, method, args, kwargs)
        return nocache_json(result)
    except HTTPException:
        raise
    except (ProviderPackageError, ValueError, TypeError, KeyError, OSError) as exc:
        return _provider_install_refusal(exc)


@router.get("/api/llm/provider-packages/status", dependencies=[Depends(admin_guard)])
async def provider_packages_status():
    enabled = env_flag("JARVIS_PROVIDER_PLUGINS")
    return nocache_json({"enabled": enabled, "runtime_present": get_orch() is not None,
                         "selects_model": False})


@router.get("/api/llm/provider-packages", dependencies=[Depends(admin_guard)])
async def provider_packages_overview(request: Request):
    """What is ready, what waits for the owner and what is installed. With the switch off it
    names the switch and creates nothing."""
    from agents.core.llm.providers import install_service
    from agents.core.llm.providers.packages import ProviderPackageError

    listed: dict = {"drop_directories": {}, "candidates": [], "packages": []}
    try:
        checks = await _provider_install_worker(install_service.readiness, get_orch())
        if checks[0]["ok"]:
            listed = await _provider_install_worker(_provider_install_sync, request, "overview", (), {})
        return nocache_json({"checks": checks, "ready": all(row["ok"] for row in checks), **listed})
    except (ProviderPackageError, ValueError, TypeError, KeyError, OSError) as exc:
        return _provider_install_refusal(exc)


@router.post("/api/llm/provider-packages/signing-key", dependencies=[Depends(admin_guard)])
async def provider_packages_signing_key(request: Request):
    """Create this hub's first package-signing key; it stays in the hub, and one that exists is
    never replaced."""
    return await _provider_install_call(request, "create_signing_key")


@router.post("/api/llm/provider-packages/stage", dependencies=[Depends(admin_guard)])
async def provider_packages_stage(body: ProviderPackageStage, request: Request):
    from agents.core.llm.providers import ProviderProfile

    try:
        # A package is always the owner's own provider, never one of Nerva's.
        profile = ProviderProfile(**{"is_user_defined": True, **body.profile})
    except ValueError as exc:
        return nocache_json({"detail": "invalid_provider_profile", "message": str(exc)[:300]}, status_code=422)
    except (TypeError, KeyError):
        raise HTTPException(status_code=422, detail="invalid_provider_profile") from None
    return await _provider_install_call(request, "stage", body.candidate, profile=profile,
                                        hooks=body.hooks, source=body.source,
                                        replacement_target=body.replacement_target)


@router.get("/api/llm/provider-packages/{artifact_id}", dependencies=[Depends(admin_guard)])
async def provider_packages_inspect(artifact_id: str, request: Request):
    return await _provider_install_call(request, "inspect", artifact_id)


@router.delete("/api/llm/provider-packages/{artifact_id}", dependencies=[Depends(admin_guard)])
async def provider_packages_discard(artifact_id: str, request: Request):
    """Forget a signed copy that is not active, with the key saved for it."""
    return await _provider_install_call(request, "discard", artifact_id)


@router.post("/api/llm/provider-packages/{artifact_id}/propose", dependencies=[Depends(admin_guard)])
async def provider_packages_propose(artifact_id: str, request: Request):
    return await _provider_install_call(request, "propose", artifact_id)


@router.post("/api/llm/provider-packages/proposals/{proposal_id}/decision",
             dependencies=[Depends(admin_guard)])
async def provider_packages_decision(proposal_id: str, body: ProviderPackageDecision,
                                     request: Request):
    return await _provider_install_call(request, "decide", proposal_id,
                                        artifact_id=body.artifact_id,
                                        package_hash=body.package_hash,
                                        approved=body.approved, permanent=body.permanent)


@router.post("/api/llm/provider-packages/proposals/{proposal_id}/promote",
             dependencies=[Depends(admin_guard)])
async def provider_packages_promote(proposal_id: str, request: Request):
    from agents.core.llm.providers import lifecycle_gates
    from agents.core.llm.providers.packages import ProviderPackageError

    _refuse_package_change_when_managed()           # G1

    try:
        service, actor = await _provider_install_worker(_provider_install_context, request)
        provider = await _provider_install_worker(
            lambda: service.promotion_target(proposal_id, actor=actor))
        store = await _provider_install_worker(lambda: service._store(actor=actor))
        await lifecycle_gates.quiesce(service.root, provider, store)
        result = await _provider_install_worker(lambda: service.promote(proposal_id, actor=actor))
        return nocache_json(result)
    except HTTPException:
        raise
    except (ProviderPackageError, ValueError, TypeError, KeyError, OSError) as exc:
        return _provider_install_refusal(exc)


@router.post("/api/llm/provider-packages/{provider_id}/revoke",
             dependencies=[Depends(admin_guard)])
async def provider_packages_revoke(provider_id: str, request: Request):
    from agents.core.llm.providers.packages import ProviderPackageError

    _refuse_package_change_when_managed()           # G1

    try:
        service, actor = await _provider_install_worker(_provider_install_context, request)
        result = await service.revoke_async(provider_id, actor=actor)
        return nocache_json(result)
    except HTTPException:
        raise
    except (ProviderPackageError, ValueError, TypeError, KeyError, OSError) as exc:
        return _provider_install_refusal(exc)
