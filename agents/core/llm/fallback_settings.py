"""Bounded, opt-in fallback model choices for the selected profile.

The ``llm.local_fallbacks`` setting holds one ordered list of at most four rows (H374):

* ``{"provider", "origin", "model"}``: a model on a loopback LM Studio or Ollama server;
* ``{"provider", "model", "host"}``: a cloud model. ``host`` is the destination the owner
  accepted when the row was saved. A provider that now answers from another host is not used.

The setting keeps its first name, so a list saved before cloud rows existed still works.

``llm.auxiliary_fallbacks`` holds the lists of the background tasks (H635), ``{task: rows}`` with
the same rows. They are separate from the conversation's list: neither one is read for the
other. A task that stays on this machine (``auxiliary_routes.LOCAL_ONLY``) cannot have a cloud
row: the schema has no way to say it.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

from .model_roles import public_local_origin


def wire_model(provider: str, model: str) -> str:
    from .physical_local import ollama_local_selector

    return ollama_local_selector(model) if provider == "ollama" else model


def displayable_model_id(value: object) -> bool:
    """A model ID the desktop views may echo: no path, URL, reference or credential shape.

    New task and fallback choices must pass it wherever the owner writes them (route, CLI,
    import); a managed pin or a saved value only reads, and the views withhold it."""
    from agents.core import settings_db

    return (isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable()
            and not value.startswith(("/", "~", ".")) and "\\" not in value
            and ":/" not in value and "${" not in value and not settings_db._looks_like_credential(value))


_LOCAL_KEYS = {"provider", "origin", "model"}
_CLOUD_KEYS = {"provider", "model", "host"}
_HOST = re.compile(r"(?=.{1,253}(?::|$))[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[1-9][0-9]{0,4})?")


def is_cloud_row(row: dict) -> bool:
    return "host" in row


def cloud_fallback_providers() -> tuple[str, ...]:
    """Declared cloud chat providers a fallback row may name, in declaration order.

    A provider reached by signing in (the ChatGPT plan) is left out: its connection is bound to
    the one model it was set up for.
    """
    from .providers import list_profiles

    return tuple(profile.id for profile in list_profiles()
                 if profile.answers_chats and profile.auth_type != "oauth")


def fixed_models(provider: str) -> tuple[str, ...] | None:
    """The only models a provider's adapter sends, or None when it takes any ID."""
    from .providers import get_profile

    try:
        return get_profile(provider).closed_models or None
    except KeyError:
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
    from . import nous_portal
    from .providers import get_profile

    if provider == nous_portal.PROVIDER:            # H385: the account's own address, while it may be used
        row = nous_portal.chosen()
        try:
            return endpoint_host(nous_portal.binding(row["id"])[1]) if row else ""
        except nous_portal.PortalError:
            return ""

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
    # The Nous Portal account (H385) is in no list of providers to choose; its own page adds its row.
    return (provider in (*cloud_fallback_providers(), "nous-portal") and _HOST.fullmatch(host) is not None
            and bool(model) and not model.lower().startswith(("moa:", "custom:"))
            # The Gemini adapter sends its default model for an ID with a slash.
            and not (provider == "gemini" and "/" in model))


def fallback_problem(value: object, *, stored: bool = False) -> str | None:
    """One schema for stored, managed and CLI fallback rows.

    ``stored`` reads a saved order: a row saved before the display rule existed still
    reads (the view withholds it) instead of disabling every fallback."""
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
                    or (not stored and not displayable_model_id(item["model"]))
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
                or (not stored and not displayable_model_id(model))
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


def task_list_problem(task: object, rows: object, *, stored: bool = False) -> str | None:
    """Why *rows* is not a list background task *task* may have, or None."""
    from .auxiliary_routes import CLOUD_TASKS, LOCAL_ONLY, provider_allowed

    if task not in CLOUD_TASKS and task not in LOCAL_ONLY:
        return "auxiliary_fallbacks: expected {task: rows} with known task names"
    if problem := fallback_problem(rows, stored=stored):
        return problem.replace("local_fallbacks", f"auxiliary_fallbacks.{task}", 1)
    for row in rows:
        if is_cloud_row(row) and not provider_allowed(task, row["provider"]):
            why = LOCAL_ONLY.get(task) or f"{row['provider']} cannot do background work."
            return f"auxiliary_fallbacks.{task}: {why}"
    return None


def auxiliary_fallbacks_problem(value: object, *, stored: bool = False) -> str | None:
    """One schema for the stored, managed and CLI lists of the background tasks."""
    if type(value) is not dict:
        return "auxiliary_fallbacks: expected {task: rows}"
    return next((problem for task, rows in value.items()
                 if (problem := task_list_problem(task, rows, stored=stored))), None)


def read_local_fallbacks(*, current=None) -> list[dict[str, str]]:
    """The conversation's list in the selected profile, without creating a settings store."""
    return [dict(item) for item in _read("local_fallbacks", fallback_problem, list, current)]


def read_auxiliary_fallbacks(*, current=None) -> dict[str, list[dict[str, str]]]:
    """The lists of the background tasks, likewise."""
    lists = _read("auxiliary_fallbacks", auxiliary_fallbacks_problem, dict, current)
    return {task: [dict(row) for row in rows] for task, rows in lists.items()}


def task_pinned(key: str, task: str, *, current=None) -> bool:
    """Whether a managed policy fixes this task's entry of ``llm.<key>``."""
    from agents.core import managed_scope

    pin = managed_scope.setting_pin("llm", key, current)
    return pin is not None and (not isinstance(pin[0], dict) or task in pin[0])


def task_model_pinned(task: str, *, current=None) -> bool:
    """Whether a policy names the one model or provider of this task and leaves its list open:
    the owner's list then does not replace that choice."""
    return (any(task_pinned(key, task, current=current) for key in ("auxiliary_models", "auxiliary_routes"))
            and not task_pinned("auxiliary_fallbacks", task, current=current))


def task_fallbacks(task: str) -> list[dict[str, str]]:
    """Runtime view of one task's list: anything unreadable means no list."""
    try:
        rows = read_auxiliary_fallbacks().get(task, [])
        return [] if rows and task_model_pinned(task) else rows
    except Exception:  # Fail closed, as for the conversation's list.
        return []


def _read(key, problem_of, empty, current):
    from agents.core import managed_scope, settings_db

    if current is None:
        current = managed_scope.scope()
    if current.problems:
        raise ValueError("managed fallback settings unavailable")
    pin = managed_scope.setting_pin("llm", key, current)
    if pin is not None and problem_of(pin[0], stored=True):
        raise ValueError("invalid managed fallback settings")
    if Path(settings_db.DB_PATH).exists():
        try:
            found, saved = settings_db.read_raw_setting("llm", key, readonly=True)
        except settings_db.SettingsUnreadable as exc:
            raise ValueError("fallback settings unavailable") from exc
        if not found:
            saved = empty()
    else:
        saved = empty()
    if problem_of(saved, stored=True):
        raise ValueError("invalid profile fallback settings")
    effective = managed_scope.overlay(saved, pin[0]) if pin is not None else saved
    if problem_of(effective, stored=True):
        raise ValueError("invalid effective fallback settings")
    return effective


def local_fallbacks() -> list[dict[str, str]]:
    """Runtime view: invalid or unavailable configuration disables fallback."""
    try:
        return read_local_fallbacks()
    except Exception:  # Fail closed when the managed layer or profile cannot be read.
        return []
