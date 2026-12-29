"""Onboarding / local-docs endpoints (H12.2) — extracted from web.py (CLN-3).

"Drop a folder → private chat with your docs": index an owner-configured local
folder (selected by key, never a raw request path) into memory, offline.
"""

import asyncio
import time
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from agents.core.routers._deps import admin_guard, edited_profile, user_guard
from pydantic import BaseModel, ConfigDict, Field

from agents.core import first_run
from agents.core.autonomy import first_yes
from agents.core.autonomy.jobs_suggestions import SuggestionConflict
from agents.core.llm.local_model_inventory import get_local_model_inventory
from agents.core.onboarding_steps import DONE_EVENTS, WIZARD_STEPS
from agents.core.web_helpers import nocache_json, shown_json
from agents.core.app_state import get_orch


router = APIRouter(tags=["onboarding"])

_local_docs_last = {"status": "never run"}


class LocalDocsIndexBody(BaseModel):
    # Select a pre-configured folder by key — NOT a raw path. The actual folder
    # path comes from owner configuration (`local_docs.folders`), so no
    # request-supplied value ever reaches a filesystem path expression.
    key: str = Field(..., max_length=128)


def _configured_doc_folders() -> dict:
    """Owner-configured ``{key: folder_path}`` map of indexable folders."""
    orch = get_orch()
    folders = orch.get_setting("local_docs.folders", {}) if orch else {}
    return folders if isinstance(folders, dict) else {}


@router.get("/api/local-docs", dependencies=[Depends(user_guard)])
async def local_docs_status():
    """Last indexing summary + the configured folder keys (H12.2)."""
    return nocache_json({**_local_docs_last, "available": sorted(_configured_doc_folders())})


@router.post("/api/local-docs/index", dependencies=[Depends(user_guard)])
async def local_docs_index(body: LocalDocsIndexBody):
    """Index a pre-configured local folder (by key) into memory (offline)."""
    global _local_docs_last
    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)

    folders = _configured_doc_folders()
    folder = folders.get(body.key)
    if not folder:
        return nocache_json(
            {"error": f"unknown folder key '{body.key}'", "available": sorted(folders)},
            status_code=404,
        )

    from agents.core.learning.direct_memory import index_folder
    from agents.core.local_docs import folder_problem

    if problem := await asyncio.to_thread(folder_problem, folder):
        return nocache_json({"error": problem}, status_code=400)
    # H424: with memory.write_approval on this answers 202 and waits for the owner.
    status, summary = await index_folder(orch, folder, origin="local_docs", key=body.key)
    if status == 200:
        _local_docs_last = summary
    return nocache_json(summary, status_code=status)


def note_indexed(summary: dict) -> None:
    """The last indexing summary after the owner approved a held run."""
    global _local_docs_last
    _local_docs_last = summary


# ── H23.20 first-run wizard + activation funnel ───────────────────────────────
_WIZARD_STEPS = WIZARD_STEPS
_STEP_KEYS = {s["key"] for s in _WIZARD_STEPS}
_CHAT_ROUTING_PROBE = "Hello Jarvis — first-run check."
_CLOUD_ROUTE_PROVIDERS = {
    "claude": "claude",
    "cloud": "gemini",
    "cloud-fallback": "gemini",
    "cloud-flash": "gemini",
    "cloud-pro": "gemini",
}
_LOCAL_ROUTES = {"local", "local-deep", "local-fallback"}
#: ``HybridRouter.select_backend`` rewrites every ``cloud*`` route to this one when the
#: owner configured ``llm.compatible_provider`` (xai / openai-responses / openrouter /
#: openai-compatible) — a Jarvis turn then runs on ``router._compatible_backend``.
_COMPATIBLE_ROUTE = "cloud-compatible"


def _clean_string(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _clean_model_id(value) -> str | None:
    model_id = _clean_string(value)
    return None if model_id is None or model_id.lower() == "none" else model_id


def _canonical_provider(value) -> str | None:
    provider = _clean_string(value)
    if provider is None:
        return None
    aliases = {
        "lmstudio": "lm-studio",
        "lm_studio": "lm-studio",
        "ollama-howard": "ollama",
    }
    return aliases.get(provider.lower(), provider.lower())


def _fallback_backend(llm_router) -> str:
    backend = _canonical_provider(getattr(llm_router, "_backend_name", None))
    if backend and backend != "none":
        return backend
    name = _clean_string(getattr(llm_router, "name", None))
    return name or "none"


def _selected_provider(llm_router, selected_backend, route: str) -> str | None:
    if route in _CLOUD_ROUTE_PROVIDERS:
        attr = "_claude_backend" if route == "claude" else "_gemini_backend"
        expected = getattr(llm_router, attr, None)
        return (
            _CLOUD_ROUTE_PROVIDERS[route]
            if expected is not None and expected is selected_backend
            else None
        )
    if route in _LOCAL_ROUTES:
        expected = getattr(llm_router, "_backend", None)
        if expected is not None and expected is selected_backend:
            return _canonical_provider(getattr(llm_router, "_backend_name", None))
        return None
    if route == "ollama-howard":
        expected = getattr(llm_router, "_ollama_backend", None)
        return "ollama" if expected is not None and expected is selected_backend else None
    if route == _COMPATIBLE_ROUTE:
        expected = getattr(llm_router, "_compatible_backend", None)
        if expected is None or expected is not selected_backend:
            return None
        # The adapter's own provider id (the one job_selection matches a pin against).
        return _canonical_provider(getattr(getattr(expected, "profile", None), "id", None)) or (
            _COMPATIBLE_ROUTE
        )
    return None


def _resident_truth(inventory: dict) -> tuple[list[dict[str, str]], set[tuple[str, str]]]:
    residents: list[dict[str, str]] = []
    pairs: set[tuple[str, str]] = set()
    raw = inventory.get("resident_models")
    if not isinstance(raw, list):
        return residents, pairs
    for row in raw:
        if not isinstance(row, dict):
            continue
        provider = _canonical_provider(row.get("provider"))
        model_id = _clean_model_id(row.get("id"))
        if provider is None or model_id is None:
            continue
        residents.append({"provider": provider, "id": model_id})
        pairs.add((provider, model_id))
    return residents, pairs


def _provider_residency_state(inventory: dict, provider: str | None) -> str:
    for row in inventory.get("providers") or []:
        if not isinstance(row, dict):
            continue
        if _canonical_provider(row.get("name")) != provider:
            continue
        state = _clean_string(row.get("residency_state"))
        if state in {"known", "unknown", "offline"}:
            return state
    aggregate = _clean_string(inventory.get("residency_state"))
    return aggregate if aggregate in {"known", "unknown", "offline"} else "unknown"


#: Why ``_model_snapshot`` reached its verdict — one named reason per outcome, so a
#: terminal check (``scripts/doctor.py`` ``runtime_resolves``, ``nerva status``'s
#: ``runnable:`` line) reports the same cause the HUD acts on, without re-deriving it.
#: ready=True: ``resident`` (local pair proven resident) · ``cloud_selected`` (the
#: router chose a cloud route — Gemini, Claude or the owner's ``cloud-compatible``
#: adapter — handed back the very backend that route names, and its provider accepted
#: the key) · ``cloud_rate_limited`` (the provider answered 429: a turn waits, the key
#: stands) · ``cloud_not_proven`` (the provider answered, but its answer does not show that
#: the key is good: the first turn tests it) · ``cloud_listing_denied`` (the provider knows
#: the key, which may not list models: the same).
#: ready=False: ``route_unselected`` · ``provider_unresolved`` (the router handed back
#: a backend that is not the one its route names, or a route this check does not know —
#: an indirect fallback) · ``provider_offline`` · ``configured_not_resident`` · a key
#: the route cannot use: ``cloud_auth_failed`` · ``cloud_malformed_key`` · ``cloud_forbidden``
#: · ``cloud_refused`` · ``cloud_not_configured``.
#: ready=None: ``router_unavailable`` · ``inventory_unavailable`` · ``residency_unknown``
#: · a provider that said nothing about the key: ``cloud_unreachable`` · ``cloud_error``
#: · ``cloud_no_listing``.
#: H380 — a selected cloud route whose provider did not simply accept its key.
CLOUD_PROBE_REASONS = frozenset({
    "cloud_auth_failed", "cloud_forbidden", "cloud_rate_limited", "cloud_error",
    "cloud_unreachable", "cloud_refused", "cloud_not_configured", "cloud_no_listing",
    "cloud_not_proven", "cloud_listing_denied", "cloud_malformed_key",
})
#: The probe verdicts that do not make a selected cloud route unrunnable (see above).
_CLOUD_READY = {"rate_limited": True, "not_proven": True, "listing_denied": True, "unreachable": None,
                "error": None, "no_listing": None}
MODEL_READINESS_REASONS = frozenset({
    "resident", "cloud_selected", *CLOUD_PROBE_REASONS,
    "route_unselected", "provider_unresolved", "provider_offline", "configured_not_resident",
    "router_unavailable", "inventory_unavailable", "residency_unknown",
})


#: The route's provider name (``_selected_provider``) → the provider profile it uses.
_PROBE_PROFILES = {"claude": "anthropic", "gemini": "gemini"}
#: How long the command center waits for a provider's verdict: well inside the 10 s
#: ``nerva doctor`` gives the whole read. A slower probe finishes, and is cached, behind it.
CLOUD_PROBE_WAIT_SECONDS = 4.0


async def _cloud_probe(llm_router, provider: str) -> dict | None:
    """H380: the provider's own verdict on the key this route would use (cached and
    rate-limited in ``provider_probe``), or None when no profile names it. The key is the
    one the route's backend holds: its pool's current key, the compatible adapter's own
    when it has no pool. No answer within ``CLOUD_PROBE_WAIT_SECONDS``
    reads ``unreachable``."""
    from agents.core.llm import provider_probe

    profile_id = _PROBE_PROFILES.get(provider, provider)
    # H372: any provider's pool, not only the two the router names.
    pool = (getattr(llm_router, "_key_pools", None) or {}).get(
        profile_id, getattr(llm_router, f"_{profile_id}_pool", None))
    key = None
    try:
        if pool is not None:
            key = pool.current_key()
        else:
            key = getattr(getattr(llm_router, "_compatible_backend", None), "api_key", None)
    except Exception:
        key = None
    try:
        return await asyncio.wait_for(provider_probe.probe(profile_id, key=key or None),
                                      CLOUD_PROBE_WAIT_SECONDS)
    except KeyError:
        return None
    except TimeoutError:
        return {"provider": profile_id, "verdict": "unreachable", "status_code": None,
                "checked_at": time.time(), "cached": False}


async def _model_snapshot() -> dict:
    """Return the model truth for the exact route used by a short Jarvis chat.

    Catalog residency is observability, not routing: a model resident on some
    other provider must never unlock ``Say hello``.  Selection is performed
    without generation; a local route is ready only when that provider/model
    pair is proven resident, while a selected cloud route the router chose is
    ready when its provider accepts the key the route would use (H380).

    This is Nerva's ``setup.runtime_check`` (Hermes, H242): the same
    ``select_backend`` call a Jarvis turn makes, not "some runtime answers" or
    "some credential exists".  ``reason`` names the verdict (see
    ``MODEL_READINESS_REASONS``); ``selected_provider``/``selected_model`` name
    what the route asked for even when it is not runnable, while
    ``active_provider``/``active_model`` stay None unless it is.  Nothing is
    generated, but a selected cloud route sends its key to its provider in one
    request when no verdict is cached (``provider_probe``: an egress-ledger row,
    cached, shared by concurrent readers); the key and the reply are never returned.
    """
    orch = get_orch()
    llm_router = getattr(orch, "llm_router", None) if orch else None
    if llm_router is None:
        return {
            "backend": "none",
            "active_model": None,
            "configured_model": None,
            "resident_models": [],
            "residency_state": "offline",
            "active_provider": None,
            "route": None,
            "ready": None,
            "reason": "router_unavailable",
            "selected_provider": None,
            "selected_model": None,
            "cloud_configured": False,
            "cloud_probe": None,
            "loads_on_use": False,
        }

    cloud_configured = bool(
        getattr(llm_router, "_claude_backend", None)
        or getattr(llm_router, "_gemini_backend", None)
        or getattr(llm_router, "_compatible_backend", None)
    )
    try:
        selected_backend, selected_model, route = llm_router.select_backend(
            "jarvis", _CHAT_ROUTING_PROBE
        )
        selected_model = _clean_model_id(selected_model)
        route = _clean_string(route)
        route_selected = selected_model is not None and route is not None
    except Exception:
        selected_model = None
        route = None
        route_selected = False

    try:
        inventory = await get_local_model_inventory(router=llm_router)
        inventory_available = True
    except Exception:
        inventory = {
            "backend": _fallback_backend(llm_router),
            "configured_model": getattr(llm_router, "active_model", None),
            "resident_models": [],
            "residency_state": "unknown",
            "providers": [],
        }
        inventory_available = False

    residents, resident_pairs = _resident_truth(inventory)
    configured_model = _clean_model_id(inventory.get("configured_model"))
    provider = _selected_provider(llm_router, selected_backend, route) if route_selected else None
    residency_state = _provider_residency_state(inventory, provider)
    backend = (
        provider or _canonical_provider(inventory.get("backend")) or _fallback_backend(llm_router)
    )

    ready: bool | None
    probe = None
    if not route_selected:
        ready, reason = False, "route_unselected"
    elif provider is None:
        ready, reason = False, "provider_unresolved"
    elif route in _CLOUD_ROUTE_PROVIDERS or route == _COMPATIBLE_ROUTE:
        # The router itself chose this cloud backend (policy, spend cap and fallback
        # mode already applied) and handed back the very object its route names. H380:
        # it is not runnable when the provider refuses the key it would use, and unknown
        # when the provider said nothing about it (``_CLOUD_READY``).
        probe = await _cloud_probe(llm_router, provider)
        verdict = (probe or {}).get("verdict")
        if probe is None or verdict == "ok":
            ready, reason = True, "cloud_selected"
        else:
            ready, reason = _CLOUD_READY.get(verdict, False), f"cloud_{verdict}"
    elif not inventory_available:
        ready, reason = None, "inventory_unavailable"
    elif (provider, selected_model) in resident_pairs:
        ready, reason = True, "resident"
    elif residency_state == "unknown":
        ready, reason = None, "residency_unknown"
    elif residency_state == "offline":
        ready, reason = False, "provider_offline"
    else:
        ready, reason = False, "configured_not_resident"

    return {
        "backend": backend,
        "active_model": selected_model if ready is True else None,
        "active_provider": provider if ready is True else None,
        "configured_model": configured_model,
        "resident_models": residents,
        "residency_state": residency_state,
        "route": route,
        "ready": ready,
        "reason": reason,
        "selected_provider": provider,
        "selected_model": selected_model if route_selected else None,
        # H630: not proven runnable only because no message has asked for it yet, or because its
        # server (llama.cpp's, an older LM Studio) lists its models and not what is loaded.
        "loads_on_use": reason in ("configured_not_resident", "residency_unknown")
                        and first_run.loads_on_use(inventory, provider, selected_model),
        "cloud_configured": cloud_configured,
        # H380: what the provider said about the key (no key, no body).
        "cloud_probe": None if probe is None else {
            k: probe.get(k) for k in ("provider", "verdict", "status_code", "checked_at", "cached")},
    }


#: H380 — the hint for a selected cloud route its provider did not simply accept: it
#: names the provider and what it said, never a local model to load.
_CLOUD_HINTS = {
    "cloud_auth_failed": "{name} rejected the API key{status} — update it in Admin → settings.",
    "cloud_forbidden": "{name} does not allow this API key{status} — check its access, or replace it "
                       "in Admin → settings.",
    "cloud_refused": "The hub will not send {name}'s key to this base URL (its host speaks another "
                     "protocol) — fix the base URL in Admin → settings.",
    "cloud_not_configured": "No API key is set for {name} — add one in Admin → settings.",
    "cloud_unreachable": "{name} did not answer — check the network, then refresh.",
    "cloud_error": "{name} answered with an error{status} — refresh in a moment.",
    "cloud_no_listing": "{name} has nothing at the configured base URL{status}, so the key could not "
                        "be checked — check the base URL in Admin → settings.",
}


def _model_hint(model: dict) -> str | None:
    """The first-run hint for a model block (None when the route is runnable)."""
    if model.get("ready") is True:
        return None
    template = _CLOUD_HINTS.get(model.get("reason"))
    if template:
        from agents.core.llm.providers import get_profile

        probe = model.get("cloud_probe") or {}
        provider = probe.get("provider") or model.get("selected_provider")
        try:
            name = get_profile(_PROBE_PROFILES.get(provider, provider)).display_name
        except KeyError:
            name = "the cloud provider"
        status = probe.get("status_code")
        hint = template.format(name=name, status=f" (HTTP {status})" if status else "")
        return hint[:1].upper() + hint[1:]
    if model.get("loads_on_use") and model.get("ready") is None:
        return f"{model['selected_model']} can be asked: its server does not say whether it is loaded."
    if model.get("loads_on_use"):
        return f"{model['selected_model']} is on this computer and not loaded: it loads with the first message."
    if model.get("ready") is False:
        return (
            "No conversational model is loaded — load one in LM Studio or Ollama, "
            "or add a cloud API key in Admin → settings."
        )
    return "Model readiness could not be verified — check the model server and refresh."


def _completed_steps() -> list[str]:
    """Steps finished, derived from recorded funnel events — so onboarding resumes across
    reloads without a wizard-specific store."""
    from agents.core import analytics_store

    counts = analytics_store.event_counts(days=3650)
    return [s["key"] for s in _WIZARD_STEPS if counts.get(f"funnel.{s['key']}.complete")]


def _starter_outcomes(
    *, model_ready: bool | None, model_route: str | None, folders: list[str], records: list | None = None
) -> list[dict]:
    """Project runtime truth into three bounded, consumer-facing first outcomes.

    A manifest only proves that a plugin exists.  ``live`` requires the canonical
    capability registry's runtime honesty verdict, so an unloaded or unconfigured
    plugin is always shown as ``needs_setup``.  No credential values are read or
    returned here.
    """
    from agents.core.observability.capability_registry import build_records

    if records is None:
        records = build_records(get_orch())
    plugin_live = {
        record.id.removeprefix("plugin:"): (
            record.detail.get("honesty", {}).get("status") == "live"
            and not record.detail.get("degraded", False)
        )
        for record in records
        if record.kind == "plugin"
    }

    def outcome(
        key: str,
        title: str,
        *,
        ready: bool,
        setup: str,
        privacy: str,
        changes: str,
    ) -> dict:
        return {
            "key": key,
            "title": title,
            "status": "live" if ready else "needs_setup",
            "reason": "Ready to use." if ready else setup,
            "setup": None if ready else setup,
            "privacy": privacy,
            "changes": changes,
        }

    model_setup = (
        "Start a local model, connect an API account, or sign in with a ChatGPT Plus or Pro plan. "
        "Anthropic does not let other apps use a Claude plan: Claude needs an API key."
    )
    google_ready = plugin_live.get("gmail", False) and plugin_live.get(
        "google-calendar", False
    )
    plan_setup = model_setup if model_ready is not True else "Connect Google in Settings."
    docs_setup = model_setup if model_ready is not True else "Choose a local folder in Settings."
    research_setup = model_setup if model_ready is not True else "Enable web research in Settings."
    documents_privacy = (
        "local_only" if model_route in _LOCAL_ROUTES else "local_storage_cloud_model"
    )
    connected_account_privacy = (
        "third_party_account"
        if model_route in _LOCAL_ROUTES
        else "third_party_account_cloud_model"
    )

    return [
        outcome(
            "plan_my_day",
            "Plan my day",
            ready=model_ready is True and google_ready,
            setup=plan_setup,
            privacy=connected_account_privacy,
            changes="none",
        ),
        outcome(
            "private_documents",
            "Use my private documents",
            ready=model_ready is True and bool(folders),
            setup=docs_setup,
            privacy=documents_privacy,
            changes="none",
        ),
        outcome(
            "research_web",
            "Research the web",
            ready=model_ready is True and plugin_live.get("websearch", False),
            setup=research_setup,
            privacy="public_web",
            changes="none",
        ),
    ]


@router.get("/api/onboarding/wizard", dependencies=[Depends(user_guard)])
async def onboarding_wizard():
    """First-run wizard state (H23.20): ordered steps + which are complete + cold-start
    guidance. Completion derives from the activation funnel, so the HUD can resume."""
    done = _completed_steps()
    model = await _model_snapshot()
    ready = model["ready"]
    hint = _model_hint(model)
    from agents.core import product_posture

    orch = get_orch()
    posture = product_posture.snapshot(getattr(orch, "_runtime_settings", {}) if orch else {})
    return nocache_json(
        {
            "steps": _WIZARD_STEPS,
            "completed": done,
            "complete": len(done) >= len(_WIZARD_STEPS),
            "model_ready": ready,
            "hint": hint,
            "product_posture": posture,
        }
    )


def _telegram_state() -> tuple[bool, str | None]:
    """H118 — whether the bot is connected now, and what is left to do when it is not. Optional:
    it is no wizard step, so an install that never wants a bot still finishes its onboarding."""
    from agents.core import channel_config
    from agents.core.env_config import env_str

    orch = get_orch()
    adapter = (getattr(orch, "channels", None) or {}).get("telegram") if orch else None
    state = adapter.health_snapshot().get("state") if callable(getattr(adapter, "health_snapshot", None)) else None
    if state == "healthy":
        return True, None
    if not env_str("TELEGRAM_BOT_TOKEN"):
        return False, "no bot yet: set one up in Channels"
    if not channel_config.switched_on("telegram"):
        return False, "turned off in Channels"
    return False, "not connected: see Channels"


@router.get("/api/onboarding/command-center", dependencies=[Depends(user_guard)])
async def command_center():
    """0.19 First-Run Command Center — install health + model + first actions, one read.

    The unified first-run screen's single fetch: the /readyz verdict (shared
    ``readiness_snapshot``), the model backend truth, the H23.20 wizard state,
    honest FIRST ACTIONS whose ``ready`` flags derive from live state, and three
    bounded consumer outcomes with setup/privacy/effect truth — a
    chat action is never presented ready without a model, the one harmless action to
    say yes to (GAP-0) is read and answered at ``/api/onboarding/first-yes``, and the local-docs
    action stays not-ready (with the reason) until the owner configures a
    folder. The actions point at existing governed endpoints and the outcome
    projection never reads or returns credential values; the model block, though,
    proves a selected cloud route with one credentialed provider request when no
    verdict is cached (see ``_model_snapshot``).
    """
    from agents import __version__
    from agents.core.routers.ops import readiness_snapshot

    install = {**readiness_snapshot(), "version": __version__}

    model = await _model_snapshot()
    model_ready = model["ready"]

    done = _completed_steps()
    hint = _model_hint(model)
    wizard = {
        "steps": _WIZARD_STEPS,
        "completed": done,
        "complete": len(done) >= len(_WIZARD_STEPS),
        "hint": hint,
    }

    chat_ready = bool(install["ready"] and model_ready)
    if chat_ready:
        chat_reason = None
    elif not install["ready"]:
        chat_reason = "still starting"
    elif model_ready is None:
        chat_reason = "model readiness unknown"
    elif model["reason"] in CLOUD_PROBE_REASONS:
        chat_reason = "cloud key not usable"
    else:
        chat_reason = "model not loaded"
    folders = sorted(_configured_doc_folders())
    phone_ready, phone_reason = await asyncio.to_thread(_telegram_state)
    # The task's own message loads a model that is only waiting to be used.
    task_ready = chat_ready or bool(install["ready"] and model["loads_on_use"])
    first_actions = [
        first_run.first_task(ready=task_ready, reason=None if task_ready else chat_reason),
        first_yes.first_action(get_orch(), "/api/onboarding/first-yes", started=bool(install["ready"])),
        {
            "key": "say_hello",
            "title": "Say hello",
            "kind": "chat",
            "path": "/chat",
            "ready": chat_ready,
            "reason": chat_reason,
        },
        {
            "key": "morning_brief",
            "title": "Get your morning brief",
            "kind": "get",
            "path": "/autonomy/brief",
            "admin": True,
            "ready": bool(install["ready"]),
            "reason": None if install["ready"] else "still starting",
        },
        {
            "key": "index_docs",
            "title": "Chat with a folder of your docs",
            "kind": "post",
            "path": "/api/local-docs/index",
            "ready": bool(folders),
            "folders": folders,
            "reason": None
            if folders
            else "no folder configured: add one on Memory → Local documents",
        },
        {
            "key": "connect_telegram",
            "title": "Talk to Nerva from your phone (Telegram)",
            "kind": "page",
            "path": "/v2/console/channels-config",
            "ready": phone_ready,
            "reason": phone_reason,
        },
    ]
    from agents.core.observability.capability_registry import build_records

    records = build_records(get_orch())
    starter_outcomes = _starter_outcomes(
        model_ready=model_ready or model["loads_on_use"],      # nothing is left to set up for it
        model_route=model.get("route"),
        folders=folders,
        records=records,
    )
    return nocache_json(
        {
            "install": install,
            "model": model,
            "wizard": wizard,
            "first_actions": first_actions,
            "starter_outcomes": starter_outcomes,
            "optional_integrations": first_run.optional_integrations(
                records, telegram=(phone_ready, phone_reason), cloud_model=model["cloud_configured"]),
        }
    )


class FirstYesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["accept", "dismiss"]
    #: The ``revision`` of the offer on screen; required to accept it.
    revision: str | None = Field(default=None, max_length=64)


@router.get("/api/onboarding/first-yes", dependencies=[Depends(admin_guard)])
async def first_yes_read():
    """GAP-0: the one harmless action offered to a new person, or what came of the answer."""
    view = await first_yes.view(get_orch())
    return shown_json(view, status_code=503 if view["state"] == "unavailable" else 200)


@router.post("/api/onboarding/first-yes", dependencies=[Depends(admin_guard)])
async def first_yes_decide(body: FirstYesBody):
    """Accept it (scheduled, run once now, its result in the answer) or refuse it for good.
    A repeated answer gets the same view and does nothing again."""
    orch = get_orch()
    if not first_yes.available(orch):
        return nocache_json({"error": "owner jobs are not available on this hub"}, status_code=503)
    if body.decision == "accept" and not body.revision:
        return nocache_json({"error": "send the revision of the offer you read"}, status_code=422)
    try:
        if body.decision == "accept":
            await first_yes.accept(orch, body.revision)
        else:
            first_yes.dismiss(orch)
    except KeyError:
        return nocache_json({"error": "nothing is offered on this hub"}, status_code=404)
    except SuggestionConflict as exc:
        return nocache_json({"error": str(exc)}, status_code=409)
    except ValueError as exc:
        return nocache_json({"error": str(exc)}, status_code=422)
    return shown_json(await first_yes.view(orch))


class FunnelBody(BaseModel):
    step: str = Field(..., max_length=64)
    event: str = Field("complete", max_length=32)  # "start" | "complete" | …
    #: ``test_chat`` is complete only with the conversation that holds the reply.
    session_id: str | None = Field(None, max_length=128)


async def _model_replied(session_id: str | None, request: Request) -> bool:
    from agents.core.foreign_history import http_owner_guard
    from agents.core.validation import is_valid_session_id

    orch = get_orch()
    session = session_id or getattr(orch, "session_id", None)
    if orch is None or not session or not is_valid_session_id(session):
        return False
    await http_owner_guard(getattr(orch, "checkpoints", None), session, request)
    return await first_run.model_replied(orch, session)


@router.post("/api/onboarding/funnel", dependencies=[Depends(user_guard)])
async def onboarding_funnel(body: FunnelBody, request: Request):
    """Record one activation-funnel event (`funnel.<step>.<event>`) — first-party, local
    (H23.20). The first-run screens send `start` when a step is opened and `complete` when
    it is done; the partner export reads both (`onboarding_steps.progress`). Unknown steps are rejected so the funnel namespace stays bounded.

    H630: the first task is not taken on the caller's word. `test_chat` is complete when the
    conversation it names (without one, the hub's current one) holds a reply that a model wrote."""
    if body.step not in _STEP_KEYS:
        return nocache_json(
            {"error": f"unknown step '{body.step}'", "steps": sorted(_STEP_KEYS)},
            status_code=400,
        )
    if body.step == "test_chat" and body.event in DONE_EVENTS and not await _model_replied(body.session_id, request):
        return nocache_json({"error": "No model has answered in that conversation yet. "
                             "Choose a model, then run the first task.", "reason": "no_model_reply"}, status_code=409)
    from agents.core import analytics_store

    name = f"funnel.{body.step}.{body.event}"
    analytics_store.record_event(name, props={"step": body.step, "event": body.event})
    return nocache_json({"ok": True, "recorded": name})


class PostureBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    posture: Literal["off", "companion_wave1", "design_partner"]


@router.post("/api/onboarding/posture", dependencies=[Depends(admin_guard), Depends(edited_profile)])
async def onboarding_posture(body: PostureBody):
    """H630: choose how much of Nerva is on, and get the receipt: every setting the choice can
    change, before and now, and what decides it. The write is the settings page's own, with its
    checks; the receipt goes into the audit log too."""
    from agents.core import settings_audit
    from agents.core.settings_db import managed_setting_names

    from . import admin

    orch = get_orch()
    if orch is None:
        return nocache_json({"error": "not initialized"}, status_code=503)
    before = dict(getattr(orch, "_runtime_settings", {}) or {})
    wrote = await admin.admin_put_category("product", admin.AdminPutBody(values={"posture": body.posture}))
    if isinstance(wrote, JSONResponse):
        return wrote
    if wrote.get("skipped"):
        return nocache_json({"error": "the choice was not stored"}, status_code=409)
    orch.load_runtime_settings()
    after = dict(getattr(orch, "_runtime_settings", {}) or {})
    name = after.get("product.posture", body.posture)       # safe mode keeps the cautious one in force
    rows = first_run.receipt(before, after, name, await asyncio.to_thread(managed_setting_names))
    audited = await asyncio.to_thread(settings_audit.record, getattr(orch, "audit", None),
                                      first_run.receipt_line(name, rows), "product_posture_receipt")
    return nocache_json({"ok": True, "posture": name, "saved": body.posture, "settings": rows, "audited": audited})
