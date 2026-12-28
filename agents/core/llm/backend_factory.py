"""Construct real adapters from trusted provider declarations, without dispatch.

This map is a map of wire implementations, not a provider allowlist. A new
compatible provider needs a profile declaration only. An unsupported dialect
still needs a reviewed adapter. No policy, auth, install or readiness is inferred
from successful construction; the router governs actual selection and dispatch.
"""
from dataclasses import replace
from urllib.parse import urlsplit


class BackendUnavailable(ValueError):
    """The declared route cannot be constructed under its native wire contract."""


class NotConfigured(BackendUnavailable):
    """The declaration is fine; its key, or its sign-in, is not here."""


def _setting(settings, name, default=None):
    if settings is None:
        return default
    return settings(name, default) if callable(settings) else settings.get(name, default)


def _at_home(name, base):
    """A dialect whose adapter dials one address refuses a declaration of another one: its key
    would go to a vendor it does not belong to."""
    from .provider_request import ProfileRequestRefused, require_profile_base
    from .providers import get_profile
    from .providers.selected_runtime import current_construction

    if current_construction() is None:
        try:
            require_profile_base(get_profile(name), base)
        except ProfileRequestRefused as exc:
            raise BackendUnavailable(f"{name} requires its fixed authority") from exc


def _compatible(profile, key, base, model, settings, pool):
    from .hermes_profiles import build_backend, is_adopted_profile
    from .openrouter import OpenRouterBackend
    from .provider_routing import provider_routing_now, stored_provider_routing
    caps = set(profile.capabilities)
    if _setting(settings, "compatible_reasoning_enabled", False):
        caps.add("reasoning-effort")
    if _setting(settings, "compatible_prompt_cache_key", False):
        caps.add("prompt-cache-key")
    from .providers.admitted_profiles import AdmittedProviderProfile
    if is_adopted_profile(profile):         # its own client, pinned to the declared host
        if base != str(profile.default_base_url or "").rstrip("/"):
            raise BackendUnavailable("adopted provider requires its fixed authority")
        return build_backend(profile.id, settings=lambda name, default: _setting(settings, name, default),
                             auth_pool=pool, api_key=key)
    if not isinstance(profile, AdmittedProviderProfile):
        profile = replace(profile, capabilities=frozenset(caps))
    # Read again before every request, so a changed ``llm.openrouter_*`` row governs the next one.
    live = getattr(settings, "live", settings)
    return OpenRouterBackend(
        key, base_url=base, profile=profile, auth_pool=pool,
        reasoning_effort=_setting(settings, "reasoning_effort", ""),
        effort_declarations=_setting(settings, "compatible_effort_declarations", ""),
        # H583: without a settings source the owner's stored rows still govern.
        provider_routing=stored_provider_routing if live is None else lambda: provider_routing_now(
            live if callable(live) else lambda name, default: _setting(live, name, default)),
        **({'model': model} if isinstance(profile, AdmittedProviderProfile) else {}),
    )


def _deepinfra(profile, key, base, model, settings, pool):
    from .deepinfra import DeepInfraBackend, validated_main_base
    from .providers.admitted_profiles import AdmittedProviderProfile
    from .providers.selected_runtime import current_construction
    return DeepInfraBackend(key, base_url=base if current_construction() is not None else validated_main_base(base),
                           auth_pool=pool,
                           reasoning_effort=_setting(settings, "reasoning_effort", ""),
                           effort_declarations=_setting(settings, "compatible_effort_declarations", ""),
                           **({'profile': profile, 'model': model}
                              if isinstance(profile, AdmittedProviderProfile) else {}))


def _responses(profile, key, base, model, settings, pool):
    from .providers.admitted_profiles import AdmittedProviderProfile
    from .responses import ResponsesBackend
    _at_home("openai-responses", base)
    return ResponsesBackend(key, auth_pool=pool,
                            retention=_setting(settings, "responses_cache_retention", "in_memory"),
                            **({'profile': profile, 'model': model}
                               if isinstance(profile, AdmittedProviderProfile) else {}))


def _xai(profile, key, base, model, settings, pool):
    from .providers.admitted_profiles import AdmittedProviderProfile
    from .xai import XAIBackend
    _at_home("xai", base)
    return XAIBackend(key, auth_pool=pool, reasoning_effort=_setting(settings, "reasoning_effort", ""),
                      effort_declarations=_setting(settings, "compatible_effort_declarations", ""),
                      **({'profile': profile, 'model': model}
                         if isinstance(profile, AdmittedProviderProfile) else {}))


def _ramp_router(profile, key, base, model, settings, pool):
    from .ramp_router import RampRouterBackend
    _at_home("router", base)
    return RampRouterBackend(key, auth_pool=pool, profile=profile,
                             reasoning_effort=_setting(settings, "reasoning_effort", ""),
                             effort_declarations=_setting(settings, "compatible_effort_declarations", ""))


def _anthropic_compatible(profile, key, base, model, settings, pool):
    from .anthropic_compatible import AnthropicCompatibleBackend
    _at_home(profile.id, base)
    return AnthropicCompatibleBackend(key, profile=profile, model=model, auth_pool=pool,
                                      reasoning_effort=_setting(settings, "reasoning_effort", ""),
                                      effort_overrides=_setting(settings, "reasoning_effort_overrides", ""))


def _gemini(profile, key, base, model, settings, pool):
    from .gemini import GeminiBackend
    from .providers.admitted_profiles import AdmittedProviderProfile
    _at_home("gemini", base)
    return GeminiBackend(key, model=model or profile.fallback_models[0], auth_pool=pool,
                         reasoning_effort=_setting(settings, "reasoning_effort", ""),
                         effort_declarations=_setting(settings, "gemini_effort_declarations", ""),
                         **({'profile': profile} if isinstance(profile, AdmittedProviderProfile) else {}))


def _anthropic(profile, key, base, model, settings, pool):
    from .anthropic import ClaudeBackend
    from .providers.admitted_profiles import AdmittedProviderProfile
    _at_home("anthropic", base)
    return ClaudeBackend(key, model=model or profile.fallback_models[0], auth_pool=pool,
                         reasoning_effort=_setting(settings, "reasoning_effort", ""),
                         effort_overrides=_setting(settings, "reasoning_effort_overrides", ""),
                         **({'profile': profile} if isinstance(profile, AdmittedProviderProfile) else {}))


def _local_chat(profile, key, base, model, settings, pool):
    from .base import LMStudioBackend
    return LMStudioBackend(base_url=base, reasoning_effort=_setting(settings, "reasoning_effort", ""))


def _ollama(profile, key, base, model, settings, pool):
    from .base import OllamaBackend
    return OllamaBackend(base_url=base, num_ctx=_setting(settings, "ollama_num_ctx", 0))


def _chatgpt_plan(profile, key, base, model, settings, pool):
    from agents.core import chatgpt_connection

    from .chatgpt_plan import ChatGPTPlanBackend

    generation = chatgpt_connection.selected_chat_generation(model)
    if not generation:
        raise NotConfigured("the ChatGPT sign-in does not cover this model")
    return ChatGPTPlanBackend(model, generation)


_KINDS = {
    "openai-compatible": ("chat_completions", _compatible),
    "deepinfra-chat": ("chat_completions", _deepinfra),
    "openai-responses": ("responses", _responses),
    "xai-responses": ("responses", _xai),
    "ramp-router": ("responses", _ramp_router),
    "anthropic-compatible": ("anthropic_messages", _anthropic_compatible),
    "gemini": ("gemini_generate_content", _gemini),
    "anthropic": ("anthropic_messages", _anthropic),
    "openai-compatible-local": ("chat_completions", _local_chat),
    "ollama": ("chat_completions", _ollama),
    "chatgpt-plan": ("responses", _chatgpt_plan),
}
ADMITTED_BACKEND_KINDS = frozenset({
    "openai-compatible", "deepinfra-chat", "openai-responses", "xai-responses",
    "gemini", "anthropic",
})


def supports_chat_profile(profile):
    kind = _KINDS.get(profile.backend_kind)
    return (kind is not None and profile.api_mode == kind[0] and "chat" in profile.capabilities
            and not ({"local", "cloud"} <= profile.capabilities))


def package_problem(profile) -> str:
    """Why ``construct_backend`` could never build a client for a packaged provider that declares
    this, or an empty string. Kinds no package can be chosen with are not judged here."""
    if profile.backend_kind not in ADMITTED_BACKEND_KINDS or (
            supports_chat_profile(profile) and "cloud" in profile.capabilities):
        return ""
    return (f"a provider that speaks {profile.backend_kind} answers only with api_mode "
            f"{_KINDS[profile.backend_kind][0]} and the capabilities chat and cloud, without local")


def construct_backend(provider_id, *, model="", api_key=None, base_url=None, settings=None,
                      auth_pool=None, registry=None):
    """Construct one registered declaration. No auth or HTTP request is made."""
    from . import providers
    from .host_protocol import protocol_refusal
    from .provider_routing import at_openrouter

    if str(provider_id).startswith('custom:'):
        raise BackendUnavailable('custom endpoint requires current owner runtime')

    registry = providers.DEFAULT_REGISTRY if registry is None else registry
    from .providers.selected_runtime import current_construction
    selected = current_construction()
    if selected is not None and provider_id == selected.binding.provider_id:
        profile = selected.profile
    else:
        try:
            profile = registry.get(provider_id)
        except KeyError as exc:
            raise BackendUnavailable("provider declaration is unknown") from exc
    from .providers.admitted_profiles import AdmittedProviderProfile
    if isinstance(profile, AdmittedProviderProfile):
        from .providers.admitted_registry import AdmittedProviderRegistry
        if (selected is None or selected.profile is not profile
                or selected.binding.provider_id != profile.id):
            raise BackendUnavailable('admitted provider requires owner selected capability')
        if ((profile.backend_kind != 'openai-compatible'
                and type(registry) is not AdmittedProviderRegistry)
                or profile.backend_kind not in ADMITTED_BACKEND_KINDS
                or 'cloud' not in profile.capabilities
                or 'local' in profile.capabilities):
            raise BackendUnavailable('admitted native dialect has no async hook bridge')
    kind = _KINDS.get(profile.backend_kind)
    if not supports_chat_profile(profile):
        raise BackendUnavailable("provider has no compatible chat implementation")
    # Current main declares DeepInfra as OpenAI-compatible metadata, while its
    # reviewed physical client has stricter native destination and egress guards.
    if profile is next((item for item in providers.BUILTIN_PROFILES if item.id == "deepinfra"), None):
        kind = ("chat_completions", _deepinfra)
    base = profile.resolve_base_url() if base_url is None else base_url
    base = str(base or "").rstrip("/")
    if (isinstance(profile, AdmittedProviderProfile)
            and base != str(profile.default_base_url or '').rstrip('/')):
        raise BackendUnavailable('admitted provider destination differs from signed declaration')
    if isinstance(profile, AdmittedProviderProfile):
        try:
            destination = urlsplit(base)
            if (destination.scheme != "https" or not destination.hostname
                    or destination.username or destination.password
                    or destination.query or destination.fragment):
                raise BackendUnavailable("admitted provider requires a fixed HTTPS authority")
        except ValueError as exc:
            raise BackendUnavailable("admitted provider destination is invalid") from exc
    if isinstance(profile, AdmittedProviderProfile):
        from .providers.native_transport import native_protocol_backend
        protocol_backend = native_protocol_backend(profile)
    else:
        protocol_backend = profile.id
    refusal = protocol_refusal(protocol_backend, base) if base else ""
    if refusal:
        raise BackendUnavailable(refusal)
    if kind[1] is not _compatible and at_openrouter(base):
        # H583: only this adapter carries the owner's routing constraints to OpenRouter.
        raise BackendUnavailable("OpenRouter is reached through its chat completions only")
    if isinstance(profile, AdmittedProviderProfile):
        # Signed metadata may name arbitrary environment variables. Admission
        # never grants a package the right to select a host credential.
        if auth_pool is not None:
            raise BackendUnavailable("admitted provider requires an explicit host credential")
        if not profile.fallback_models or (model and model not in profile.fallback_models):
            raise BackendUnavailable("admitted provider model is not signed")
        model = model or profile.fallback_models[0]
        if profile.auth_type == "none":
            if api_key not in (None, ""):
                raise BackendUnavailable("credential supplied to a no-auth provider")
            key = ""
        elif type(api_key) is str and api_key.strip():
            key = api_key
        else:
            raise BackendUnavailable("admitted provider requires an explicit host credential")
    else:
        # H372 — a pool decides which keys there are: one the owner removed is not read again.
        key = (api_key if api_key is not None else
               auth_pool.current_key() if auth_pool is not None else profile.auth_key())
        if not getattr(auth_pool, "size", 0):
            auth_pool = None          # nothing to rotate: a caller's own key is sent as it is
    if profile.auth_type not in {"none", "subscription", "oauth"} and not key and not getattr(auth_pool, "size", 0):
        raise NotConfigured("provider credential is not configured")
    try:
        return kind[1](profile, key or "", base, model, settings, auth_pool)
    except BackendUnavailable:
        raise                               # it already says what is wrong
    except (ValueError, IndexError) as exc:
        from .provider_routing import ProviderRoutingInvalid
        if isinstance(exc, ProviderRoutingInvalid):
            raise BackendUnavailable("provider routing configuration refused") from exc
        raise BackendUnavailable("provider native construction refused") from exc


def construct_selected_backend(runtime, *, settings=None):
    """Only a fresh service-owned selected runtime can construct marker-only clients."""
    from .providers.selected_runtime import AUTH_MARKER, SelectedProviderRuntime, construction_scope

    if type(runtime) is not SelectedProviderRuntime:
        raise BackendUnavailable('selected runtime authority unavailable')
    runtime.check()
    with construction_scope(runtime):
        backend = construct_backend(
            runtime.binding.provider_id, model=runtime.binding.model,
            api_key='' if runtime.binding.auth_type == 'none' else AUTH_MARKER,
            registry=runtime.registry, settings=settings)
    backend._selected_provider_runtime = runtime
    return backend


def construct_custom_backend(runtime):
    """Build a keyless compatible adapter around the current custom wire gate."""
    from .openrouter import OpenRouterBackend
    from .provider_routing import stored_provider_routing
    from .providers.custom_runtime import CustomEndpointRuntime, custom_client

    if type(runtime) is not CustomEndpointRuntime:
        raise BackendUnavailable('custom runtime authority unavailable')
    runtime.check()
    client = custom_client(runtime)
    backend = OpenRouterBackend('', base_url=runtime.endpoint.base_url,
                                client=client, profile=runtime.profile,
                                provider_routing=stored_provider_routing)
    backend._custom_endpoint_runtime = runtime
    return backend
