"""agent_readiness.py — D12: can this agent answer now, and if not, what fixes it.

``GET /api/agents`` gives each row one ``readiness``: a state, a fixed reason code, a
sentence and the hub page that fixes it. It is read from what the hub already holds: the
router's own route preview, the last check of the local servers (at start, on a change of
settings and every five minutes), the model list that check returned, the rests of the key
pool and the agent's last recorded turn. No server or provider is asked here.

A cloud route is ``ready`` when it has a key that no request saw refused; nothing here
proves that the provider would accept it. What cannot be told is ``unknown``, never
``ready``. The answer names servers, models and the variables a key is read from; it holds
no key, no provider text and nothing of what was said in the turn that failed.
"""
from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger("jarvis.agents")

READY = "ready"
MACHINE = "machine_unreachable"        # a model server on another machine does not answer
CREDENTIAL = "credential_missing"
ENGINE = "engine_missing"              # no model server runs on this computer, or it lacks the model
LAST_TURN = "last_turn_failed"
BLOCKED = "blocked"                    # a setting of the owner's stops it
UNKNOWN = "unknown"
STATES = (READY, MACHINE, CREDENTIAL, ENGINE, LAST_TURN, BLOCKED, UNKNOWN)

#: The pages a remedy may point at: (address in the desktop, its name).
PAGES = {
    "integrations": ("/v2/console/integrations", "Integrations"),
    "auth-profiles": ("/v2/console/auth-profiles", "Auth profiles"),
    "model-setup": ("/v2/console/model-setup", "Model setup"),
    "lm-studio": ("/v2/console/lm-studio", "Local models"),
    "llm-routing": ("/v2/console/llm-routing", "Model routing"),
    "custom-endpoints": ("/v2/console/custom-endpoints", "Custom endpoints"),
    "provider-packages": ("/v2/console/provider-packages", "Provider packages"),
    "settings": ("/v2/console/settings", "All settings"),
    "logs": ("/v2/console/logs", "Logs"),
}

#: The agent's settings can differ per channel; the desktop shows what its own chat gets.
SURFACE = "web"
_KEY_REFUSED = frozenset({"rejected", "billing", "forbidden"})
#: What a provider is called that is none of the known ones: an endpoint of the owner's own.
_UNNAMED = "The chosen provider"


def _is(state: str, reason: str, detail: str, page: str = "") -> dict[str, Any]:
    path, label = PAGES[page] if page else (None, None)
    return {"state": state, "reason": reason, "detail": detail,
            "fix": {"path": path, "label": label} if path else None}


def readiness(orch: Any, agent_id: str, *, enabled: bool = True) -> dict[str, Any]:
    """The one state of *agent_id*. Never raises; a fact that cannot be read is ``unknown``."""
    try:
        router = getattr(orch, "llm_router", None)
        if router is None or not callable(getattr(router, "preview_backend", None)):
            return _is(UNKNOWN, "no_router", "The hub has no model router yet.", "logs")
        found = _route_state(router, agent_id, enabled)
        return found if found["state"] != READY else _last_turn(orch, router, agent_id) or found
    except Exception:
        logger.debug("agent readiness unavailable", exc_info=True)
        return _is(UNKNOWN, "not_readable", "The hub could not tell whether this agent can answer.", "logs")


def answers(orch: Any, agent_id: str) -> dict[str, Any] | None:
    """The model that a new conversation with *agent_id* on the desktop would run on now, as the line under
    an answer names it: ``{"provider", "model", "local"}``. None when no model can take it, or it is not known."""
    from agents.core import session_runtime
    from agents.core.llm.hybrid_router import quiet_preview

    router = getattr(orch, "llm_router", None)
    if router is None or not callable(getattr(router, "preview_backend", None)):
        return None
    try:
        with (quiet_preview(), session_runtime.surface_scope(SURFACE),
              session_runtime.peek(orch, channel=SURFACE, session=None)):
            backend, model, route = router.preview_backend(agent_id, "")
    except Exception:  # noqa: BLE001 — a refused route is no model; the readiness beside it says why
        return None
    if backend is None or not model:
        return None
    if route in ("local-moa", "hybrid-moa"):
        return {"provider": "moa", "model": model, "local": route == "local-moa"}
    if route.startswith(("local", "ollama")):
        on_ollama = backend is router._ollama_backend or router._backend_name == "ollama"
        return {"provider": "ollama" if on_ollama else "lm-studio", "model": model, "local": True}
    return {"provider": _provider_of(router, backend), "model": model, "local": False}


def _route_state(router: Any, agent_id: str, enabled: bool) -> dict[str, Any]:
    from agents.core import agent_overrides
    from agents.core.llm.hybrid_router import quiet_preview
    from agents.core.session_runtime import surface_scope

    on, source = agent_overrides.switch(router, agent_id, SURFACE)
    if source == "invalid":
        return _is(BLOCKED, "settings_damaged", f"The saved agent settings ({agent_overrides.SETTING}) cannot be "
                   "read.", "settings")
    if not (enabled and on):
        return _is(BLOCKED, "turned_off", "Turned off. Turn it on in this agent's Settings.")
    if router.probe_age_seconds() is None:
        return _is(UNKNOWN, "not_checked", "The hub has not checked its model servers yet.", "lm-studio")
    try:
        with quiet_preview(), surface_scope(SURFACE):
            backend, model, route = router.preview_backend(agent_id, "")
    except Exception as exc:  # noqa: BLE001 — a refused route is the answer, told below
        return _refused(router, agent_id, exc)
    if backend is None:
        return _refused(router, agent_id, None)
    if route in ("local-moa", "hybrid-moa"):
        return _is(UNKNOWN, "several_models", "Several models answer together for this agent; "
                   "whether each one can is not checked here.", "llm-routing")
    if route.startswith(("local", "ollama")):
        return _local_model(router, backend, model)
    return _cloud_key(router, backend)


# ── the route the router gives ───────────────────────────────────────────────


def _local_model(router: Any, backend: Any, model: str) -> dict[str, Any]:
    from agents.core.llm.howard_model import tagged

    on_ollama = backend is router._ollama_backend
    name = "Ollama" if on_ollama or router._backend_name == "ollama" else "LM Studio"
    if on_ollama:
        listed = router._ollama_installed
        known, has = listed is not None, listed is not None and listed.holds(model)
    else:
        known, served = router._served_models_known, router._served_models
        has = (model in served or model == router._activated_model
               or (name == "Ollama" and tagged(model) in {tagged(item) for item in served})
               # The router matches the deep model looser than by an equal name. One the owner
               # pinned is routed to unlisted as well, so only the list counts here.
               or (model == router._configured_deep_model() and router._deep_model_listed()))
    if not model:
        return _is(ENGINE, "model_missing", f"{name} has no model in use.", "model-setup")
    if not known:
        return _is(UNKNOWN, "models_not_listed", f"{name} answers, but its list of models could not be read.",
                   "lm-studio")
    if not has:
        return _is(ENGINE, "model_missing", f"{name} does not have the model {model}.", "model-setup")
    return _is(READY, "local_model", f"{model} on {name}.")


def _cloud_key(router: Any, backend: Any) -> dict[str, Any]:
    provider = _provider_of(router, backend)
    label, _variable = _provider_words(provider)
    pool = getattr(backend, "auth_pool", None)
    status = pool.status() if callable(getattr(pool, "status", None)) else {}
    if status.get("exhausted"):
        page = "auth-profiles" if label != _UNNAMED else "custom-endpoints"      # the key of an endpoint is kept with it
        if all(row.get("reason") in _KEY_REFUSED for row in status["profiles"]):
            return _is(CREDENTIAL, "key_refused", f"{label} refused every key the hub has for it.", page)
        return _is(LAST_TURN, "provider_limited", f"{label} is limiting or failing requests; its keys rest for now.", page)
    return _is(READY, "cloud_key", f"{label} with a key the hub has.")


def _provider_of(router: Any, backend: Any) -> str:
    if backend is getattr(router, "_claude_backend", None):
        return "anthropic"
    if backend is getattr(router, "_gemini_backend", None):
        return "gemini"
    return getattr(router, "_compatible_provider_id", "") or ""


def _provider_words(provider: str) -> tuple[str, str]:
    """``(name, the variable its key is read from)`` of a provider."""
    from agents.core.llm.providers import DEFAULT_REGISTRY

    try:
        profile = DEFAULT_REGISTRY.get(provider)
        return str(profile.display_name), str(profile.auth_env or "")
    except KeyError:
        return _UNNAMED, ""


# ── the route the router refuses ─────────────────────────────────────────────


def _refused(router: Any, agent_id: str, exc: Exception | None) -> dict[str, Any]:
    """Why no backend was given, in the order the router's own policy asks."""
    from agents.core import session_runtime
    from agents.core.env_config import env_flag
    from agents.core.llm import cloud_spend
    from agents.core.llm.hybrid_router import (
        CLOUD_ONLY_AGENTS,
        POLICY_AUTO,
        POLICY_CLAUDE,
        POLICY_CLOUD,
        POLICY_LOCAL,
        ModelNotApprovedError,
        ProviderRoutingRefused,
        RuntimeChoiceRefused,
    )

    if isinstance(exc, ModelNotApprovedError):
        return _is(BLOCKED, "model_not_approved", "The model in use is not on this agent's approved list.",
                   "llm-routing")
    if isinstance(exc, ProviderRoutingRefused):
        return _is(BLOCKED, "routing_refused", f"{exc.why[:1].upper()}{exc.why[1:]}.", "settings")
    if isinstance(exc, RuntimeChoiceRefused):
        with session_runtime.surface_scope(SURFACE):
            return _chosen_refused(router, session_runtime.choice_for(router, agent_id))
    strict = env_flag("JARVIS_STRICT_LOCAL", False)
    policy = POLICY_LOCAL if strict else router.get_agent_policy(agent_id)
    if agent_id in CLOUD_ONLY_AGENTS and strict:
        return _is(BLOCKED, "strict_local", "This agent answers only through a cloud model, and this hub is "
                   "strictly local (JARVIS_STRICT_LOCAL).", "settings")
    if policy == POLICY_LOCAL or agent_id == "howard":
        if agent_id == "howard" and router._ollama_available:
            return _is(ENGINE, "model_missing", "Ollama has no model that can answer for this agent.", "model-setup")
        if not router._local_available:
            return _local_down(router, both=agent_id == "howard")
    if getattr(router, "_custom_endpoint_required", False):
        return _is(BLOCKED, "endpoint_unavailable", "The endpoint chosen for this hub cannot be used now.",
                   "custom-endpoints")
    if getattr(router, "_selected_provider_required", False):
        return _is(BLOCKED, "provider_unavailable", "The provider package chosen for this hub cannot be used now.",
                   "provider-packages")
    compatible = getattr(router, "_compatible_provider_id", "") or ""
    if compatible and router._compatible_backend is None and (policy != POLICY_AUTO or router._local_available):
        return _no_key(compatible)
    if policy in (POLICY_CLOUD, POLICY_CLAUDE):
        if policy == POLICY_CLAUDE and not router._claude_available:
            return _no_key("anthropic")
        if policy == POLICY_CLOUD and not router._cloud_available:
            return _no_key("gemini")
        if cloud_spend.blocked(router):
            return _is(BLOCKED, "spend_limit", "The daily cloud limit holds this agent's requests.", "settings")
    if not router._local_available:
        return _local_down(router)
    return _is(BLOCKED, "route_refused", "The hub's model routing gives this agent no model.", "llm-routing")


def _chosen_refused(router: Any, frame: Any) -> dict[str, Any]:
    """The model set for this agent alone, when it cannot answer; no other one stands in."""
    if frame is not None and frame.local and frame.provider != "moa":
        up = router._ollama_available if frame.provider == "ollama" else router._local_available
        if not up:
            return _local_down(router, only=frame.provider)
    elif frame is not None:
        missing = {"anthropic": not router._claude_available,
                   "gemini": router._gemini_backend is None and not router._compatible_provider_id}
        if missing.get(frame.provider):
            return _no_key(frame.provider)
    return _is(BLOCKED, "chosen_model_refused", "The model set for this agent cannot be used now. "
               "Change it in this agent's Settings.")


def _no_key(provider: str) -> dict[str, Any]:
    label, variable = _provider_words(provider)
    how = f"no key ({variable})" if variable else "no connected account"
    return _is(CREDENTIAL, "no_key", f"{label} has {how} on this hub.", "integrations")


def _local_down(router: Any, *, both: bool = False, only: str = "") -> dict[str, Any]:
    """Which model server did not answer: one on another machine, or none on this computer."""
    from agents.core.llm.model_setup import is_loopback_url

    servers = {"lm-studio": ("LM Studio", router.lm_studio_url), "ollama": ("Ollama", router.ollama_url)}
    pinned = only or ("" if both else router.backend_type)
    asked = [servers[pinned]] if pinned in servers else list(servers.values())
    from agents.core.llm.local_keys import origin_of

    refused = getattr(router, "key_refused", ())
    if locked := [(name, url) for name, url in asked if origin_of(url) in refused]:          # H382
        where = " and ".join(f"{name} at {_host(url)}" for name, url in locked)
        return _is(CREDENTIAL, "local_key_needed", f"{where} did not accept the last check: it asks for a key. Enter "
                   "its key beside its address.", "integrations")
    away = [(name, url) for name, url in asked if not is_loopback_url(url)]
    where = " or ".join(f"{name} at {_host(url)}" for name, url in away or asked)
    if away:
        return _is(MACHINE, "server_unreachable", f"{where} did not answer the last check.", "integrations")
    return _is(ENGINE, "engine_not_running", f"{where} did not answer the last check. Start it on this computer.",
               "model-setup")


def _host(url: str) -> str:
    """``host:port`` alone: an address can carry a user name or a key."""
    try:
        parts = urlsplit(str(url))
        host = parts.hostname or ""
        host = f"[{host}]" if ":" in host else host
        return f"{host}:{parts.port}" if host and parts.port else host or "its address"
    except ValueError:
        return "its address"


# ── the last turn ────────────────────────────────────────────────────────────


def _last_turn(orch: Any, router: Any, agent_id: str) -> dict[str, Any] | None:
    """The failure of the last recorded turn, or None. The route itself is usable now."""
    history = getattr(orch, "run_history", None)
    runs = history.list(agent_id, 1) if history is not None else []
    if not runs or runs[0].get("ok") is not False:
        return None
    reply = str(runs[0].get("output_preview") or "")
    # A run counts any reply that opens with "[" as failed; a list or "[1]" is an answer.
    if reply.startswith("[") and not _failure_marker(reply, agent_id):
        return None
    reason, detail, page = _failure(reply, agent_id)
    # The servers were found again after that turn: what it says about them is over.
    if reason == "server_unreachable" and (router._probed_at or 0) > float(runs[0].get("ts") or 0):
        return None
    return _is(LAST_TURN, reason, detail, page)


def _failure_marker(reply: str, agent_id: str) -> bool:
    from agents.core.llm.base import is_backend_failure_reply
    from agents.core.llm.data_handling import DailyLimitRefused

    return (reply.startswith((f"[{agent_id} timeout", f"[{agent_id} error", "[data handling error:", DailyLimitRefused.PREFIX))
            or is_backend_failure_reply(reply))


def _failure(reply: str, agent_id: str) -> tuple[str, str, str]:
    """``(code, sentence, page)`` for the hub's own failure reply; its text is not repeated."""
    from agents.core.llm.base import (
        ENDPOINT_FAILURE_PREFIX,
        LOCAL_SELECTION_UNAVAILABLE_REPLY,
        NOTHING_SENT_PREFIX,
        is_backend_failure_reply,
    )

    if reply.startswith(f"[{agent_id} timeout"):
        return "timed_out", "Its last turn ran out of time.", "lm-studio"
    if (reply.startswith(("⚠️ I can't reach the local ", LOCAL_SELECTION_UNAVAILABLE_REPLY))
            or reply.endswith(" no LLM backend]")):
        return "server_unreachable", "Its last turn could not reach the local model server.", "integrations"
    if reply.startswith(NOTHING_SENT_PREFIX):
        return "nothing_sent", "Its last turn was refused before a model was asked.", "llm-routing"
    if reply.startswith(ENDPOINT_FAILURE_PREFIX):
        return "provider_error", "The endpoint failed its last turn.", "custom-endpoints"
    if reply.startswith("[") and is_backend_failure_reply(reply):
        return "provider_error", "The provider failed its last turn.", "auth-profiles"
    return "turn_failed", "Its last turn failed.", "logs"
