"""Bounded, opt-in fallback model choices for the selected profile.

The ``llm.local_fallbacks`` setting holds one ordered list of at most four rows (H374):

* ``{"provider", "origin", "model"}``: a model on a loopback LM Studio or Ollama server;
* ``{"provider", "model", "host"}``: a cloud model. ``host`` is the destination the owner
  accepted when the row was saved. A provider that now answers from another host is not used.

The setting keeps its first name, so a list saved before cloud rows existed still works.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

from .model_roles import public_local_origin


def wire_model(provider: str, model: str) -> str:
    from .physical_local import ollama_local_selector

    return ollama_local_selector(model) if provider == "ollama" else model


_LOCAL_KEYS = {"provider", "origin", "model"}
_CLOUD_KEYS = {"provider", "model", "host"}
_HOST = re.compile(r"(?=.{1,253}(?::|$))[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[1-9][0-9]{0,4})?")
#: Built-in adapters whose address is fixed in code, not in the provider declaration.
_FIXED_BASE = {"anthropic": "https://api.anthropic.com/v1",
               "gemini": "https://generativelanguage.googleapis.com/v1beta"}


def is_cloud_row(row: dict) -> bool:
    return "host" in row


def cloud_fallback_providers() -> tuple[str, ...]:
    """Declared cloud chat providers a fallback row may name, in declaration order.

    The ChatGPT plan is left out: its connection is bound to the one model it was set up for.
    """
    from .providers import list_profiles

    return tuple(profile.id for profile in list_profiles()
                 if {"chat", "cloud"} <= set(profile.capabilities) and profile.id != "chatgpt-plan")


def fixed_models(provider: str) -> tuple[str, ...] | None:
    """The only models a provider's adapter sends, or None when it takes any ID."""
    if provider == "openai-responses":
        from .responses import MODELS

        return tuple(sorted(MODELS))
    if provider == "xai":
        from .providers import get_profile

        return get_profile(provider).fallback_models
    return None


def endpoint_host(url: object) -> str:
    """``host`` or ``host:port`` (non-default port) of an HTTP(S) address, else empty."""
    from .model_roles import _DEFAULT_PORTS, _origin

    origin = _origin(str(url or ""))
    if origin is None or origin[0] not in _DEFAULT_PORTS:
        return ""
    scheme, host, port = origin
    return host if port == _DEFAULT_PORTS[scheme] else f"{host}:{port}"


def provider_host(provider: str) -> str:
    """Where a built-in cloud provider's requests go under the current configuration."""
    from .providers import get_profile

    if provider in _FIXED_BASE:
        return endpoint_host(_FIXED_BASE[provider])
    if provider not in cloud_fallback_providers():
        return ""
    return endpoint_host(get_profile(provider).resolve_base_url())


def cloud_row(provider: str, model: str) -> dict[str, str]:
    """A cloud row bound to the provider's current destination host."""
    return {"provider": provider, "model": model, "host": provider_host(provider)}


def _cloud_row_ok(row: dict) -> bool:
    provider, model, host = row["provider"], row["model"], row["host"]
    if any(not isinstance(value, str) for value in (provider, model, host)):
        return False
    return (provider in cloud_fallback_providers() and _HOST.fullmatch(host) is not None
            and bool(model) and not model.lower().startswith(("moa:", "custom:"))
            # The Gemini adapter sends its default model for an ID with a slash.
            and not (provider == "gemini" and "/" in model))


def fallback_problem(value: object) -> str | None:
    """One schema for stored, managed and CLI fallback rows."""
    from ..turn_usage import validated_model_calls

    problem = ("local_fallbacks: expected up to 4 distinct ordered rows. A local row has provider "
               "lm-studio or ollama, a canonical loopback HTTP(S) origin and a local model ID. "
               "A cloud row has a cloud provider ID, a model ID and the accepted host")
    if type(value) is not list or len(value) > 4:
        return problem
    seen: set[tuple[str, str, str]] = set()
    for item in value:
        if type(item) is dict and set(item) == _CLOUD_KEYS:
            if (not _cloud_row_ok(item)
                    or not validated_model_calls([{"provider": item["provider"], "model": item["model"]}])
                    or (item["provider"], "", item["model"]) in seen):
                return problem
            seen.add((item["provider"], "", item["model"]))
            continue
        if type(item) is not dict or set(item) != _LOCAL_KEYS:
            return problem
        provider, origin, model = item["provider"], item["origin"], item["model"]
        if provider not in ("lm-studio", "ollama") or not isinstance(origin, str) or not isinstance(model, str):
            return problem
        try:
            parts = urlsplit(origin)
            safe_origin = (bool(origin) and origin == public_local_origin(origin) and not any(
                (parts.username, parts.password, parts.path, parts.query, parts.fragment)))
        except ValueError:
            safe_origin = False
        if (not safe_origin or not model or len(model) > 113
                or re.search(r"(?:^|[:/-])cloud(?=[:/]|$)", model, re.I)
                or model.lower().startswith((
                    "openrouter:", "openai:", "anthropic:", "gemini:", "claude:", "xai:",
                    "openrouter/", "openai/", "anthropic/", "gemini/", "claude/", "xai/"))):
            return problem
        wire = wire_model(provider, model)
        if not validated_model_calls([{"provider": provider, "model": wire}]):
            return problem
        identity = provider, origin, wire
        if identity in seen:
            return problem
        seen.add(identity)
    return None


def read_local_fallbacks(*, current=None) -> list[dict[str, str]]:
    """Read the selected profile and managed choice without creating a settings store."""
    from agents.core import managed_scope, settings_db

    if current is None:
        current = managed_scope.scope()
    if current.problems:
        raise ValueError("managed fallback settings unavailable")
    pin = managed_scope.setting_pin("llm", "local_fallbacks", current)
    if pin is not None and fallback_problem(pin[0]):
        raise ValueError("invalid managed fallback settings")
    if Path(settings_db.DB_PATH).exists():
        try:
            found, saved = settings_db.read_raw_setting("llm", "local_fallbacks", readonly=True)
        except settings_db.SettingsUnreadable as exc:
            raise ValueError("fallback settings unavailable") from exc
        if not found:
            saved = []
    else:
        saved = []
    if fallback_problem(saved):
        raise ValueError("invalid profile fallback settings")
    effective = managed_scope.overlay(saved, pin[0]) if pin is not None else saved
    if fallback_problem(effective):
        raise ValueError("invalid effective fallback settings")
    return [dict(item) for item in effective]


def local_fallbacks() -> list[dict[str, str]]:
    """Runtime view: invalid or unavailable configuration disables fallback."""
    try:
        return read_local_fallbacks()
    except Exception:  # Fail closed when the managed layer or profile cannot be read.
        return []
