"""provider_models.py — the models one cloud provider says it has, read when the owner asks (H377).

The Integrations page and ``nerva model`` show what this hub knows of a provider's models offline
(:mod:`model_facts`). This asks the provider itself: one ``GET`` of its model list, on the network
path and with the destination pin of its chat adapter, so that a mistyped model is found when it
is chosen and not at the first message, and so that a provider which publishes its prices
(OpenRouter) is shown with them. No prompt is sent and nothing is generated.

OpenRouter's list is public and is read without the key. A list that could not be read whole says
nothing about a model that is not in it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

logger = logging.getLogger("jarvis.llm.provider_models")

TTL_SECONDS = 300.0
TIMEOUT_SECONDS = 15.0
MAX_BYTES = 8 * 1024 * 1024
MAX_MODELS = 2000
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,255}")
#: OpenRouter's request-time variants: they route a listed model and are not in the list.
_ROUTING = frozenset({"nitro", "floor", "online", "exacto"})

_lock = threading.Lock()
_held: dict[tuple[str, str, str], Listing] = {}


@dataclass(frozen=True)
class Listing:
    """``rows``: model ID → what the provider itself says of it. ``problem`` is why there are none."""

    rows: dict[str, dict] = field(default_factory=dict)
    complete: bool = False
    problem: str = ""
    at: float = 0.0


def _words(problem: int | None) -> str:
    if problem in (401, 403):
        return "the provider refused this key"
    if problem == 429:
        return "the provider is limiting requests; try again in a minute"
    return f"the provider answered with an error (HTTP {problem})" if problem else "it answered with something else than a model list"


def _per_million(value: object) -> float | None:
    """OpenRouter's USD per token, as text. A negative one means "it depends"."""
    try:
        amount = float(str(value)) * 1_000_000
    except ValueError:
        return None
    return round(amount, 6) if math.isfinite(amount) and 0 <= amount <= 100_000 else None


def _said(provider: str, row: dict) -> dict | None:
    """The facts in one row of a provider's list, or None for a row that is not a chat model."""
    out: dict[str, Any] = {}
    if provider == "gemini":
        methods = row.get("supportedGenerationMethods")
        if isinstance(methods, list) and "generateContent" not in methods:
            return None
        out["context_tokens"] = row.get("inputTokenLimit")
    elif provider == "openrouter":
        shape = row.get("architecture") if isinstance(row.get("architecture"), dict) else {}
        reads, writes = shape.get("input_modalities"), shape.get("output_modalities")
        if isinstance(writes, list) and "text" not in writes:
            return None
        if isinstance(reads, list):
            out["vision"] = "image" in reads
        if isinstance(row.get("supported_parameters"), list):
            out["tools"] = "tools" in row["supported_parameters"]
        cost = row.get("pricing") if isinstance(row.get("pricing"), dict) else {}
        prices = _per_million(cost.get("prompt")), _per_million(cost.get("completion"))
        if None not in prices:
            out.update(input_usd=prices[0], output_usd=prices[1], price_checked="", price_from="provider")
        out["context_tokens"] = row.get("context_length")
    if type(out.get("context_tokens")) is not int or not 0 < out["context_tokens"] < 10**9:
        out.pop("context_tokens", None)
    return out


def read(provider: str, body: object) -> Listing | None:
    """A model list's JSON as a :class:`Listing`, or None when it is something else."""
    rows = body if isinstance(body, list) else next(
        (body[name] for name in ("data", "models") if isinstance(body.get(name), list)), None) if isinstance(body, dict) else None
    if rows is None:
        return None
    found: dict[str, dict] = {}
    for row in rows[:MAX_MODELS]:
        named = (row.get("id") or row.get("name")) if isinstance(row, dict) else None
        if not isinstance(named, str):
            continue
        model = named.removeprefix("models/") if provider == "gemini" else named
        said = _said(provider, row) if _MODEL_ID.fullmatch(model) else None
        if said is not None:
            found.setdefault(model, said)
    more = isinstance(body, dict) and (body.get("has_more") is True or bool(body.get("nextPageToken")))
    return Listing(found, complete=not more and len(rows) <= MAX_MODELS, at=time.time())


def _request(profile, key: str) -> tuple[str, dict]:
    from .provider_probe import ANTHROPIC_MODELS_URL, ANTHROPIC_VERSION, GEMINI_MODELS_URL

    if profile.backend_kind == "anthropic":
        return f"{ANTHROPIC_MODELS_URL}?limit=1000", {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    if profile.backend_kind == "gemini":
        return f"{GEMINI_MODELS_URL}?pageSize=1000", {"x-goog-api-key": key}
    base = str(profile.resolve_base_url() or "").rstrip("/")
    return f"{base}/models", {} if profile.id == "openrouter" else {"Authorization": f"Bearer {key}"}


async def _ask(profile, key: str, client_factory) -> Listing:
    from .hermes_profiles import (
        AdoptedKeyRefused,
        check_adopted_key,
        is_adopted_profile,
        pin_hooks,
        require_adopted_client,
    )
    from .host_protocol import HostProtocolRefused
    from .provider_probe import NO_ENV_TRUST
    from .quota import ProviderRateLimited

    url, headers = _request(profile, key)
    options: dict[str, Any] = {"trust_env": False} if profile.id in NO_ENV_TRUST else {}
    adopted = is_adopted_profile(profile)
    if adopted:                          # the destination pin of its chat adapter
        options["event_hooks"] = pin_hooks(profile)
    try:
        if adopted:
            check_adopted_key(profile, key)
        async with asyncio.timeout(TIMEOUT_SECONDS), client_factory(
                profile.id, timeout=TIMEOUT_SECONDS, follow_redirects=False, **options) as client:
            if adopted:
                require_adopted_client(client, profile)
            async with client.stream("GET", url, headers=headers) as response:
                if response.status_code != 200:
                    return Listing(problem=_words(response.status_code), at=time.time())
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        return Listing(problem="its model list is too large to read", at=time.time())
        listing = await asyncio.to_thread(lambda: read(profile.id, json.loads(body)))
    except (HostProtocolRefused, AdoptedKeyRefused):
        return Listing(problem="Nerva refused to send this key there", at=time.time())
    except ProviderRateLimited:
        return Listing(problem=_words(429), at=time.time())
    except (httpx.TransportError, TimeoutError):
        return Listing(problem="the provider could not be reached", at=time.time())
    except ValueError:                   # not JSON, or a client without the pin
        listing = None
    except Exception as exc:  # noqa: BLE001 — httpx can group transport failures; a failed read is its result
        logger.warning("the model list of %s was not read (type=%s)", profile.id, type(exc).__name__)
        return Listing(problem="the provider could not be reached", at=time.time())
    return listing or Listing(problem=_words(None), at=time.time())


async def listing(provider: str, *, client_factory: Callable[..., Any] | None = None) -> Listing:
    """The provider's list, at most :data:`TTL_SECONDS` old. A failed read is not kept."""
    from .egress import llm_async_client
    from .key_checks import sendable
    from .provider_probe import _fingerprint, configured_key, is_cloud
    from .providers import get_profile

    profile = get_profile(provider)
    key = "" if profile.id == "openrouter" else configured_key(profile).strip()
    if not is_cloud(profile) or profile.auth_type == "oauth":
        return Listing(problem="it has no model list that Nerva reads")
    if profile.id != "openrouter" and not (key and sendable(key)):
        return Listing(problem="no usable key is set")
    slot = profile.id, _fingerprint(key), _request(profile, key)[0]
    with _lock:
        held = _held.get(slot)
    if held is not None and 0 <= time.time() - held.at < TTL_SECONDS:
        return held
    got = await _ask(profile, key, client_factory or llm_async_client)
    if not got.problem:
        with _lock:
            for old in [s for s in _held if s[0] == profile.id]:
                del _held[old]
            _held[slot] = got
    return got


def spelled(model: str) -> str:
    """One spelling for the names people use: ``claude-sonnet-4.6`` is ``claude-sonnet-4-6``."""
    return re.sub(r"[^a-z0-9]+", "-", model.lower()).strip("-")


def lists(got: Listing, model: str) -> bool | None:
    """Whether the provider has *model*; None when its list does not settle it."""
    if got.problem:
        return None
    base, _, variant = model.partition(":")
    dated = re.compile(re.escape(model) + r"-\d{8}")            # Anthropic lists the dated ID of an alias
    if model in got.rows or (variant in _ROUTING and base in got.rows) or any(map(dated.fullmatch, got.rows)):
        return True
    return False if got.complete else None


def closest(got: Listing, model: str, limit: int = 3) -> list[str]:
    """Listed models whose name is the one typed under another spelling, or holds it. They are
    named to the owner and never put in the place of what was typed."""
    asked = spelled(model.rsplit("/", 1)[-1])
    if not asked:
        return []
    same = [m for m in got.rows if spelled(m.rsplit("/", 1)[-1]) == asked]
    return (same or [m for m in got.rows if asked in spelled(m)])[:limit]


def reset() -> None:
    with _lock:
        _held.clear()


__all__ = ["Listing", "closest", "listing", "lists", "read", "reset", "spelled"]
