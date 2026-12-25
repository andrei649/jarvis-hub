"""H033 / H372 — the owner's view of every provider's key pool, and the changes to one.

Owner/admin only (``admin_guard``), reads included: the list says which accounts are set and
which are exhausted. A key goes in once and never comes back out: a row carries its first four
characters at most, a one-way id to manage it by, where it comes from and why it rests.

* ``GET    /api/llm/auth-profiles`` — every pool: strategy, keys, rests, remedies.
* ``POST   /api/llm/auth-profiles/{provider}/keys`` — add one key (encrypted at rest).
* ``DELETE /api/llm/auth-profiles/{provider}/keys/{key_id}`` — remove one key for good.
* ``DELETE /api/llm/auth-profiles/{provider}`` — log the provider out: remove every key.
* ``POST   /api/llm/auth-profiles/{provider}/reset`` — ask a resting key again now.
* ``PUT    /api/llm/auth-profiles/{provider}/strategy`` — how the pool picks the next key.

Each change is a privileged effect: it crosses the Action Kernel
(``admin.provider_key_pool``, the operation, provider and key id only) and is written to the
hash-chained audit log *before* anything is stored, or it does not happen. A write must come
from this origin, a provider the administrator pinned is refused, and a rejected request is
answered without its input. Served from ``routers/models_llm`` (which includes this router).
"""
from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictStr

from agents.core.app_state import get_orch
from agents.core.managed_scope import ManagedRefused
from agents.core.web_helpers import logger, nocache_json

from ._deps import admin_guard, presented_capability
from .integrations_setup import (
    WRITE_GUARDS,
    _audit,
    _entry,
    _managed_refused,
    _QuietRoute,
    bring_key_pools_live,
)

KIND = "admin.provider_key_pool"
router = APIRouter(route_class=_QuietRoute, tags=["models"])

Provider = Path(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
KeyId = Path(pattern=r"^[0-9a-f]{10}$")
_STATUS = {"unknown_provider": 404, "unknown_key": 404, "pool_full": 409, "external_source": 409, "pool_unreadable": 503}


class PoolKeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    value: SecretStr = Field(min_length=1, max_length=4096)
    label: StrictStr = Field("", max_length=64)
    #: For a provider that answers as soon as it has a key (Gemini): its data-policy consent.
    acknowledge_training: StrictBool = False


class PoolResetBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key_id: StrictStr | None = Field(None, pattern=r"^[0-9a-f]{10}$")


class PoolStrategyBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    strategy: Literal["fill_first", "round_robin", "least_used", "random"]


def _refused(exc) -> object:
    return nocache_json({"error": exc.code, "detail": str(exc)}, status_code=_STATUS.get(exc.code, 422))


async def _change(req: Request, op: str, provider: str, change, *, key_id: str = "", live: bool = True):
    """Admit one change (provider, kernel, audit), make it, bring the router to it and answer
    with the pool as it is now."""
    from agents.core.llm import key_pools

    from .security import _admin_kernel_denial

    try:
        key_pools.pooled_profile(provider)
    except key_pools.PoolError as exc:
        return _refused(exc)
    denied = _admin_kernel_denial(get_orch(), KIND, "admin:provider_key_pool",
                                  {"op": op, "target": provider, "key_id": key_id},
                                  presented_capability(req))
    if denied is not None:
        return nocache_json({"error": "kernel_denied", "detail": f"kernel denied: {denied}"}, status_code=403)
    what = f"provider key pool: {op} {provider}" + (f" key {key_id}" if key_id else "")
    try:
        await _audit(what, f"key_pool_{op}", required=True)
    except Exception:  # noqa: BLE001 — a change nobody can trace is not made
        return nocache_json({"error": "audit_unavailable",
                             "detail": "the change could not be written to the audit log; nothing was changed"},
                            status_code=503)
    try:
        result = await asyncio.to_thread(change)
    except key_pools.PoolError as exc:
        await _audit(f"{what} was refused ({exc.code}); nothing was changed", f"key_pool_{op}_refused")
        return _refused(exc)
    except ManagedRefused as exc:                 # G1: the administrator decides which account is used
        return await _managed_refused(exc)
    except Exception as exc:  # noqa: BLE001 — a store that cannot be written; never its words (a path, a value)
        logger.error("a key pool change failed (type=%s)", type(exc).__name__)
        await _audit(f"{what} failed", f"key_pool_{op}_refused")
        return nocache_json({"error": "store_unavailable",
                             "detail": "the hub's encrypted store could not be written"}, status_code=503)
    # Every pooled provider, whether or not the Integrations catalog lists it.
    applied = await bring_key_pools_live([provider]) if live else "now"
    pools = await asyncio.to_thread(key_pools.overview, key_pools.live_pools(), provider)
    return nocache_json({"ok": True, "applied": applied, **result, "pool": pools[provider]})


@router.get("/api/llm/auth-profiles", dependencies=[Depends(admin_guard)])
async def llm_auth_profiles():
    """H12.20 / H033 — masked health of every provider's key pool (rotation/failover)."""
    from agents.core.llm import key_pools
    from agents.core.llm.auth_rotation import STRATEGIES

    return nocache_json({"pools": await asyncio.to_thread(key_pools.overview, key_pools.live_pools()),
                         "strategies": list(STRATEGIES)})


@router.post("/api/llm/auth-profiles/{provider}/keys", dependencies=WRITE_GUARDS)
async def llm_pool_key_add(req: Request, body: PoolKeyBody, provider: str = Provider):
    from agents.core import integrations_catalog
    from agents.core.llm import key_pools

    entry = _entry(f"model.{provider}")
    consent = integrations_catalog.key_consent(entry) if entry is not None else None
    if consent and not body.acknowledge_training:
        return nocache_json({"error": "selection_guard", "detail": consent["message"],
                             "needs": ["acknowledge_training"], "guards": [consent]}, status_code=409)
    if consent:
        try:
            await _audit(f"consent (key pool): {entry.display_name} ({entry.host}) is used as soon as it has a "
                         f"key, knowing {consent['message']}", "model_training_consent", required=True)
        except Exception:  # noqa: BLE001
            return nocache_json({"error": "consent_not_recorded",
                                 "detail": "the acknowledgement could not be written to the audit log; "
                                           "nothing was changed"}, status_code=503)
    return await _change(req, "add", provider,
                         lambda: key_pools.add(provider, body.value.get_secret_value(), body.label))


@router.delete("/api/llm/auth-profiles/{provider}/keys/{key_id}", dependencies=WRITE_GUARDS)
async def llm_pool_key_remove(req: Request, provider: str = Provider, key_id: str = KeyId):
    from agents.core.llm import key_pools

    return await _change(req, "remove", provider, key_id=key_id,
                         change=lambda: {"removed": key_pools.remove(provider, key_id)})


@router.delete("/api/llm/auth-profiles/{provider}", dependencies=WRITE_GUARDS)
async def llm_pool_logout(req: Request, provider: str = Provider):
    from agents.core.llm import key_pools

    return await _change(req, "logout", provider, lambda: {"removed": key_pools.remove(provider, None)})


@router.post("/api/llm/auth-profiles/{provider}/reset", dependencies=WRITE_GUARDS)
async def llm_pool_reset(req: Request, body: PoolResetBody, provider: str = Provider):
    from agents.core.llm import key_pools

    return await _change(req, "reset", provider, key_id=body.key_id or "", live=False,
                         change=lambda: {"cleared": key_pools.reset(provider, body.key_id,
                                                                    key_pools.live_pools().get(provider))})


@router.put("/api/llm/auth-profiles/{provider}/strategy", dependencies=WRITE_GUARDS)
async def llm_pool_strategy(req: Request, body: PoolStrategyBody, provider: str = Provider):
    from agents.core.llm import key_pools

    def change():
        key_pools.set_strategy(provider, body.strategy)
        pool = key_pools.live_pools().get(provider)
        if pool is not None:
            pool.strategy = body.strategy          # the running router follows without a re-detect
        return {}

    return await _change(req, "strategy", provider, change, live=False)
