"""Shared configured, catalog, and resident truth for local LLM providers.

Catalog availability and runtime residency are separate facts.  This module
probes both dimensions for LM Studio and Ollama, caches only those raw probe
results, and rebuilds routing/configuration and lifecycle controls on every
call so operator settings cannot be hidden by the short probe cache.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any

import httpx

from agents.core.app_state import get_orch
from agents.core.outbound import client_options
from agents.model_details import clean_details

from .effective_window import declare_loaded, forget_loaded
from .howard_model import cloud_name, embedding_only
from .local_keys import authorize
from .reasoning_effort import declare_lmstudio_options

_CACHE_TTL_SECONDS = 8.0
_DEFAULT_LM_STUDIO_URL = "http://localhost:1234"
_DEFAULT_OLLAMA_URL = "http://localhost:11434"
_CONVERSATIONAL_LM_STUDIO_TYPES = {"llm", "vlm"}

_raw_cache: dict[str, Any] = {"key": None, "at": 0.0, "providers": None}
_invalidation_generation = 0
_refresh_sequence = 0
_latest_refresh_epoch = 0
_cache_state_lock = threading.Lock()
_inflight_refreshes: dict[
    tuple[asyncio.AbstractEventLoop, tuple[str, str], int],
    asyncio.Task[dict[str, dict[str, Any]]],
] = {}


def _trim_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _url(router: Any, attribute: str, default: str) -> str:
    value = getattr(router, attribute, None) if router is not None else None
    if not isinstance(value, str) or not value.strip():
        value = default
    return value.strip().rstrip("/")


def _object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


async def _probe(client: httpx.AsyncClient, url: str, field: str) -> list[dict] | None:
    try:
        response = await client.get(url)
        items = _object(response.json()).get(field) if response.is_success else None
        if isinstance(items, list):
            return [item for item in items if isinstance(item, dict)]
    except Exception:
        # Probe errors can contain private endpoint details.
        return None
    return None


def _index(items: list[dict], key: str, fallback: str = "") -> dict[str, dict]:
    """Preserve membership but withhold details when a name is ambiguous."""
    rows: dict[str, dict] = {}
    for item in items:
        name = _trim_id(item.get(key) or (item.get(fallback) if fallback else None))
        if name:
            rows[name] = {} if name in rows else item
    return rows


def _lm_details(runtime: list[dict] | None, catalog: list[dict], residents: set[str]) -> dict[str, dict]:
    # The native catalog uses model keys and distinct loaded instance IDs. A
    # context setting belongs only to the exact instance reporting it.
    records = []
    for model in catalog:
        if model.get("type") != "llm":
            continue
        caps = _object(model.get("capabilities"))
        common = {
            "max_context_tokens": model.get("max_context_length"),
            "size_bytes": model.get("size_bytes"),
            "parameters": model.get("params_string"),
            "quantization": _object(model.get("quantization")).get("name"),
            "vision": caps.get("vision"),
            "tool_use": caps.get("trained_for_tool_use"),
        }
        key = _trim_id(model.get("key"))
        instances = model.get("loaded_instances")
        matched_key = False
        for instance in instances if isinstance(instances, list) else ():
            name = _trim_id(_object(instance).get("id"))
            if not name:
                continue
            matched_key = matched_key or name == key
            context = _object(instance.get("config")).get("context_length")
            if runtime is not None and name not in residents:
                context = None
            records.append(dict(common, id=name, context_tokens=context))
        if key and not matched_key:
            records.append(dict(common, id=key))
    details = {name: clean_details(row) for name, row in _index(records, "id").items()}
    for name, row in _index(runtime or [], "id").items():
        legacy = clean_details({
            "max_context_tokens": row.get("max_context_length"),
            "quantization": row.get("quantization"),
            "context_tokens": row.get("loaded_context_length") if name in residents else None,
        })
        details[name] = legacy | details.get(name, {})
    return details


def _ollama_details(catalog: dict[str, dict], running: dict[str, dict]) -> dict[str, dict]:
    result = {}
    for name in catalog.keys() | running.keys():
        item, live = catalog.get(name, {}), running.get(name, {})
        if item.get("digest") and live.get("digest") and item["digest"] != live["digest"]:
            live = {}
        labels = _object(item.get("details")) or _object(live.get("details"))
        result[name] = clean_details({
            "size_bytes": item.get("size"),
            "parameters": labels.get("parameter_size"),
            "quantization": labels.get("quantization_level"),
            "context_tokens": live.get("context_length"),
            "vram_bytes": live.get("size_vram"),
        })
    return result


def _residents(runtime: list[dict] | None) -> set[str]:
    return {name for item in runtime or [] if (name := _trim_id(item.get("id")))
            and isinstance(item.get("state"), str) and item["state"].lower() == "loaded"}


def _lm_keys(native: list[dict] | None) -> dict[str, str]:
    """The model behind each loaded name (H515): ``lms load`` takes the model, ``lms unload`` the name."""
    return {name: key for row in native or [] if (key := _trim_id(row.get("key")))
            for instance in (row.get("loaded_instances") if isinstance(row.get("loaded_instances"), list) else ())
            if (name := _trim_id(_object(instance).get("id")))}


def _loaded_contexts(details: dict[str, dict]) -> dict[str, int]:
    """The context size each model is loaded with; what a model could take is not one."""
    return {name: row["context_tokens"] for name, row in details.items() if row.get("context_tokens")}


def loaded_sizes(path: str, answer: Any) -> dict[str, int]:
    """:func:`_loaded_contexts` of one list a model server answered (H673)."""
    rows = _object(answer).get("data" if path == "/api/v0/models" else "models")
    rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    if path == "/api/ps":
        return _loaded_contexts(_ollama_details({}, _index(rows, "name", "model")))
    if path == "/api/v0/models":
        return _loaded_contexts(_lm_details(rows, [], _residents(rows)))
    return _loaded_contexts(_lm_details(None, rows, set()))


async def _probe_providers(lm_url: str, ollama_url: str) -> dict[str, dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=5.0, event_hooks={"request": [authorize]}, **client_options()) as client:
            lm, runtime, native, tags, running = await asyncio.gather(
                _probe(client, f"{lm_url}/v1/models", "data"),
                _probe(client, f"{lm_url}/api/v0/models", "data"),
                _probe(client, f"{lm_url}/api/v1/models", "models"),
                _probe(client, f"{ollama_url}/api/tags", "models"),
                _probe(client, f"{ollama_url}/api/ps", "models"),
            )
    except Exception:
        lm = runtime = native = tags = running = None

    if native is not None:
        declare_lmstudio_options(lm_url, native)      # H415: the reasoning levels each model takes

    # Native details never grant availability, residency or lifecycle controls.
    residents: set[str] = set()
    excluded: set[str] = set()
    for item in runtime or []:
        name = _trim_id(item.get("id"))
        if not name:
            continue
        kind = item.get("type")
        if isinstance(kind, str) and kind.strip() and kind.strip().lower() not in _CONVERSATIONAL_LM_STUDIO_TYPES:
            excluded.add(name)
        elif isinstance(item.get("state"), str) and item["state"].lower() == "loaded":
            residents.add(name)
    installed = _index(tags or [], "name")
    loaded = _index(running or [], "name", "model")
    lm_details, ollama_details = _lm_details(runtime, native or [], residents), _ollama_details(installed, loaded)
    if runtime is not None or native is not None:
        declare_loaded(lm_url, _loaded_contexts(lm_details))
    if running is not None:
        declare_loaded(ollama_url, _loaded_contexts(ollama_details))
    return {
        "lm-studio": {
            "catalog_ok": lm is not None,
            "catalog_ids": set(_index(lm or [], "id")) - excluded,
            "residency_ok": runtime is not None,
            "resident_ids": residents,
            "loaded_from": _lm_keys(native),
            "details": lm_details,
        },
        "ollama": {
            "catalog_ok": tags is not None,
            "catalog_ids": set(installed),
            "cloud_ids": {name for name, row in installed.items()
                          if row.get("remote_host") or row.get("remote_model") or cloud_name(name)},
            "embedding_ids": {name for name, row in installed.items() if embedding_only({"name": name, **row})},
            "residency_ok": running is not None,
            "resident_ids": set(loaded),
            "loaded_bytes": {name: row["size"] for name, row in loaded.items()
                             if type(row.get("size")) is int and row["size"] > 0},
            "expires": {name: row["expires_at"] for name, row in loaded.items() if isinstance(row.get("expires_at"), str)},
            "details": ollama_details,
            "digests": {name: row["digest"] for name, row in installed.items()
                        if isinstance(row.get("digest"), str) and len(row["digest"]) <= 128},
        },
    }


def _raw_cache_is_fresh_locked(cache_key: tuple[str, str]) -> bool:
    return bool(
        _raw_cache["providers"] is not None
        and _raw_cache["key"] == cache_key
        and time.monotonic() - float(_raw_cache["at"]) < _CACHE_TTL_SECONDS
    )


def _fresh_raw_provider_cache(
    cache_key: tuple[str, str],
) -> dict[str, dict[str, Any]] | None:
    with _cache_state_lock:
        if not _raw_cache_is_fresh_locked(cache_key):
            return None
        return _raw_cache["providers"]


async def _refresh_raw_provider_cache(
    *,
    lm_url: str,
    ollama_url: str,
    cache_key: tuple[str, str],
    generation: int,
    refresh_epoch: int,
) -> dict[str, dict[str, Any]]:
    raw_by_provider = await _probe_providers(lm_url, ollama_url)
    with _cache_state_lock:
        if generation == _invalidation_generation and refresh_epoch == _latest_refresh_epoch:
            _raw_cache.update(
                key=cache_key,
                at=time.monotonic(),
                providers=raw_by_provider,
            )
    return raw_by_provider


def _clear_inflight_refresh(
    flight_key: tuple[asyncio.AbstractEventLoop, tuple[str, str], int],
    finished: asyncio.Task[dict[str, dict[str, Any]]],
) -> None:
    with _cache_state_lock:
        if _inflight_refreshes.get(flight_key) is finished:
            _inflight_refreshes.pop(flight_key, None)


async def _raw_provider_snapshot(
    *,
    lm_url: str,
    ollama_url: str,
    force_refresh: bool,
) -> dict[str, dict[str, Any]]:
    global _latest_refresh_epoch, _refresh_sequence
    cache_key = (lm_url, ollama_url)
    if not force_refresh:
        cached = _fresh_raw_provider_cache(cache_key)
        if cached is not None:
            return cached

    loop = asyncio.get_running_loop()
    with _cache_state_lock:
        generation = _invalidation_generation
        flight_key = (loop, cache_key, generation)
        refresh = _inflight_refreshes.get(flight_key)
        create_refresh = refresh is None or refresh.done()
        if create_refresh:
            # A different event loop may have refreshed the shared cache
            # since the first check. Explicit refreshes bypass a completed
            # value, but still join an in-progress same-loop probe.
            if not force_refresh and _raw_cache_is_fresh_locked(cache_key):
                return _raw_cache["providers"]
            _refresh_sequence += 1
            refresh_epoch = _refresh_sequence
            _latest_refresh_epoch = refresh_epoch

    if create_refresh:
        refresh = loop.create_task(
            _refresh_raw_provider_cache(
                lm_url=lm_url,
                ollama_url=ollama_url,
                cache_key=cache_key,
                generation=generation,
                refresh_epoch=refresh_epoch,
            )
        )
        with _cache_state_lock:
            _inflight_refreshes[flight_key] = refresh
        refresh.add_done_callback(
            lambda finished, key=flight_key: _clear_inflight_refresh(key, finished)
        )

    # A cancelled caller must not cancel the shared provider probe for peers.
    return await asyncio.shield(refresh)


def _provider_projection(name: str, raw: dict[str, Any]) -> dict[str, Any]:
    catalog_ok = bool(raw["catalog_ok"])
    residency_ok = bool(raw["residency_ok"])
    online = catalog_ok or residency_ok
    return {
        "name": name,
        "online": online,
        "catalog_state": "known" if catalog_ok else ("unknown" if residency_ok else "offline"),
        "residency_state": ("known" if residency_ok else ("unknown" if catalog_ok else "offline")),
    }


def _configured_pair(
    configured_id: str | None,
    backend: str,
    raw_by_provider: dict[str, dict[str, Any]],
) -> tuple[str, str] | None:
    if configured_id is None:
        return None
    if backend in raw_by_provider:
        return backend, configured_id
    matches = [
        name
        for name, raw in raw_by_provider.items()
        if configured_id in raw["catalog_ids"] or configured_id in raw["resident_ids"]
    ]
    if len(matches) == 1:
        return matches[0], configured_id
    return "unknown", configured_id


def _controls(
    *,
    provider: str,
    available: bool | None,
    resident: bool | None,
    controller_enabled: bool,
) -> dict[str, bool]:
    return {
        "can_configure": available is True,
        "can_load": bool(
            provider == "lm-studio"
            and controller_enabled
            and available is True
            and resident is False
        ),
        "can_unload": bool(provider == "lm-studio" and controller_enabled and resident is True),
    }


def hub_server_urls() -> dict[str, str]:
    """The addresses of the hub's own two servers: its router's, or the saved ones where no hub
    runs (the terminal). No caller hands in an address."""
    source = getattr(get_orch(), "llm_router", None)
    if source is None:
        from agents.core import settings_db
        from agents.core.env_config import env_str

        source = SimpleNamespace(
            lm_studio_url=env_str("JARVIS_LM_STUDIO_URL") or settings_db.get_value("llm", "lm_studio_url", ""),
            ollama_url=env_str("JARVIS_OLLAMA_URL") or settings_db.get_value("llm", "ollama_url", ""))
    return {"lm-studio": _url(source, "lm_studio_url", _DEFAULT_LM_STUDIO_URL),
            "ollama": _url(source, "ollama_url", _DEFAULT_OLLAMA_URL)}


async def hub_server_facts(*, force_refresh: bool = False) -> dict[str, dict[str, Any]]:
    """What the hub's own two servers report, before routing or controls (H634). Read only."""
    urls = hub_server_urls()
    return await _raw_provider_snapshot(lm_url=urls["lm-studio"], ollama_url=urls["ollama"],
                                        force_refresh=force_refresh)


async def get_local_model_inventory(
    *,
    router: Any = None,
    controller: Any = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Return shared local-model truth with stable provider/model identity."""
    orch = get_orch()
    if router is None:
        router = getattr(orch, "llm_router", None) if orch is not None else None
    if controller is None:
        controller = getattr(orch, "lmstudio", None) if orch is not None else None

    lm_url = _url(router, "lm_studio_url", _DEFAULT_LM_STUDIO_URL)
    ollama_url = _url(router, "ollama_url", _DEFAULT_OLLAMA_URL)
    raw_by_provider = await _raw_provider_snapshot(
        lm_url=lm_url,
        ollama_url=ollama_url,
        force_refresh=force_refresh,
    )

    providers = [
        _provider_projection(name, raw_by_provider[name]) for name in sorted(raw_by_provider)
    ]
    aggregate_residency = (
        "offline"
        if not any(provider["online"] for provider in providers)
        else "unknown"
        if any(
            provider["online"] and provider["residency_state"] == "unknown"
            for provider in providers
        )
        else "known"
    )

    configured_id = _trim_id(getattr(router, "active_model", None)) if router else None
    backend_value = getattr(router, "_backend_name", None) if router else None
    backend = (
        backend_value.strip()
        if isinstance(backend_value, str) and backend_value.strip()
        else "none"
    )
    configured_pair = _configured_pair(configured_id, backend, raw_by_provider)
    controller_enabled = bool(getattr(controller, "enabled", False))

    rows: list[dict[str, Any]] = []
    resident_models: list[dict[str, str]] = []
    for provider in sorted(raw_by_provider):
        raw = raw_by_provider[provider]
        catalog_known = bool(raw["catalog_ok"])
        residency_known = bool(raw["residency_ok"])
        model_ids = set(raw["catalog_ids"]) | set(raw["resident_ids"])
        if configured_pair and configured_pair[0] == provider:
            model_ids.add(configured_pair[1])
        for model_id in sorted(model_ids):
            available = model_id in raw["catalog_ids"] if catalog_known else None
            resident = model_id in raw["resident_ids"] if residency_known else None
            configured = configured_pair == (provider, model_id)
            rows.append(
                {
                    "id": model_id,
                    "provider": provider,
                    "available": available,
                    "configured": configured,
                    "active": configured,
                    "resident": resident,
                    "controls": _controls(
                        provider=provider,
                        available=available,
                        resident=resident,
                        controller_enabled=controller_enabled,
                    ),
                }
            )
            # Said only of the models it is true for: what cannot answer a message on this machine.
            for flag in ("cloud", "embedding"):
                if model_id in raw.get(f"{flag}_ids", ()):
                    rows[-1][flag] = True
            details = raw.get("details", {}).get(model_id)
            if details:
                rows[-1]["details"] = dict(details)
            if resident is True:
                resident_models.append({"provider": provider, "id": model_id})

    if configured_pair and configured_pair[0] == "unknown":
        rows.append(
            {
                "id": configured_pair[1],
                "provider": "unknown",
                "available": None,
                "configured": True,
                "active": True,
                "resident": None,
                "controls": _controls(
                    provider="unknown",
                    available=None,
                    resident=None,
                    controller_enabled=controller_enabled,
                ),
            }
        )

    rows.sort(key=lambda row: (row["provider"], row["id"]))
    resident_models.sort(key=lambda row: (row["provider"], row["id"]))
    return {
        "active": configured_id,
        "configured_model": configured_id,
        "resident_models": resident_models,
        "residency_state": aggregate_residency,
        "backend": backend,
        "providers": providers,
        "models": rows,
    }


def project_llm_status(inventory: dict[str, Any]) -> dict[str, Any]:
    """Project the shared inventory into the legacy HUD status vocabulary."""
    resident_models = list(inventory.get("resident_models") or [])
    residency_state = inventory.get("residency_state") or "offline"
    providers = inventory.get("providers") or []
    if resident_models:
        model_state = "ready"
    elif residency_state == "unknown":
        model_state = "unknown"
    elif any(provider.get("online") for provider in providers):
        model_state = "no_model"
    else:
        model_state = "offline"

    resident_pairs = {
        (row.get("provider"), row.get("id")) for row in resident_models if isinstance(row, dict)
    }
    configured_resident = next(
        (
            row.get("id")
            for row in (inventory.get("models") or [])
            if isinstance(row, dict)
            and row.get("configured") is True
            and (row.get("provider"), row.get("id")) in resident_pairs
        ),
        None,
    )
    # Of what is in memory: the configured model, else one of the server that answers here, else one of the
    # other server. ``loaded_on`` says whose it is, so that nobody reads it as the main server's.
    backend = inventory.get("backend")
    loaded_model, loaded_on = configured_resident, backend if configured_resident else None
    if loaded_model is None and resident_models:
        first = min(resident_models, key=lambda row: row.get("provider") != backend)
        loaded_model, loaded_on = first.get("id"), first.get("provider")

    return {
        "model_state": model_state,
        "model_loaded": bool(resident_models),
        "loaded_model": loaded_model,
        "loaded_on": loaded_on,
        "resident_models": resident_models,
        "residency_state": residency_state,
        # Compatibility aliases consumed by web._llm_ready().
        "state": model_state,
        "model": loaded_model,
    }


def invalidate_local_model_inventory_cache() -> None:
    """Discard cached raw provider probes after a lifecycle mutation."""
    global _invalidation_generation
    with _cache_state_lock:
        _invalidation_generation += 1
        _raw_cache.update(key=None, at=0.0, providers=None)
    forget_loaded()
