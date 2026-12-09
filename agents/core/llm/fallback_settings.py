"""Bounded, opt-in local model fallback choices for the selected profile."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

from .model_roles import public_local_origin


def wire_model(provider: str, model: str) -> str:
    from .physical_local import ollama_local_selector

    return ollama_local_selector(model) if provider == "ollama" else model


def fallback_problem(value: object) -> str | None:
    """One schema for stored, managed and CLI fallback rows."""
    from ..turn_usage import validated_model_calls

    problem = ("local_fallbacks: expected up to 4 distinct ordered rows with provider "
               "lm-studio or ollama, canonical loopback HTTP(S) origin and local model ID")
    if type(value) is not list or len(value) > 4:
        return problem
    seen: set[tuple[str, str, str]] = set()
    for item in value:
        if type(item) is not dict or set(item) != {"provider", "origin", "model"}:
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
