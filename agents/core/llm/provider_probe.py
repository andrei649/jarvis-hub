"""H380 — prove that a configured cloud provider actually works.

A provider counted as "configured" when its key variable was non-empty, and a cloud
route counted as ready when the router had a key to use: a wrong or revoked key was
found out by the first real turn that failed. This module asks the provider itself,
once, with the key the hub would use: one authenticated ``GET`` (Anthropic
``/v1/models``, Gemini ``/v1beta/models``, OpenRouter ``<base>/key`` — its model list
answers without any key — and the OpenAI-shaped ``<base>/models``; a provider whose
model list opens to a wrong key has its own free request in ``key_checks``), through
``llm_async_client`` with the backend's own proxy setting, so the request is in the
egress ledger and the host-protocol mandate and the shared 429 guard apply to it. No
prompt is sent and nothing is generated.

The verdict is one of:

- ``ok``: the key was accepted (``models`` is the list's length when there is one);
- ``no_listing``: nothing at that URL (404/405, or a web page: a wrong base URL, or a gateway
  without a model list), so the key was never evaluated and is not proven to work; ``models``
  counts the profile's ``fallback_models`` instead;
- ``not_proven``: the provider answered, but nothing shows that it looked at the key (a base
  URL the owner set that did not plainly refuse the same read without one), or its answer
  is about something else (a ``key_checks`` read this key may not make), so the key is not
  proven to work;
- ``listing_denied``: the provider knows the key and says that it may not make this read (an
  OpenAI key without "Models: Read"); such a key may well answer messages;
- ``malformed_key``: the key holds a character no request header can carry (a pasted
  ellipsis or smart quote), so nothing was sent;
- ``auth_failed`` (401, or a 400 that names a bad key), ``forbidden`` (403),
  ``rate_limited`` (429), ``error`` (any other status, which is named): the provider
  answered and did not accept it;
- ``rate_limited`` too when the shared 429 guard (H373) holds the key: nothing was sent;
- ``unreachable``: no answer (DNS, connection, timeout, TLS);
- ``refused``: the hub refused to send it (the host mandates another protocol, or the key
  belongs to another endpoint of the same vendor);
- ``not_configured``: no key is set, so nothing was sent;
- ``not_cloud``: a local provider, which this does not probe.

Neither the key nor the response body is ever in a result or a log line. A result
is cached for :data:`TTL_SECONDS` per provider, key and URL (a changed key or base URL
is probed afresh), a transient one (:data:`TRANSIENT`) for
:data:`TRANSIENT_TTL_SECONDS` only; concurrent callers share one request, and a forced
re-probe of the same key is refused for :data:`MIN_INTERVAL_SECONDS`, so a page that
asks cannot turn into a stream of requests. The admin route
``POST /api/admin/llm/providers/probe``, the HUD's model panel and the command-center
model block (read by ``nerva doctor``) use it.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx

from agents.core import credential_states

from .key_checks import MODEL_CHECKS, needs_a_key, sendable, status_verdict, verdict_of
from .providers import ProviderProfile, get_profile, list_profiles

logger = logging.getLogger("jarvis.llm.provider_probe")

TTL_SECONDS = 300.0
#: A verdict that says nothing lasting about the key is asked again this soon.
TRANSIENT_TTL_SECONDS = 30.0
MIN_INTERVAL_SECONDS = 30.0
TIMEOUT_SECONDS = 10.0
#: The second read, with no key, of an address the owner set.
KEYLESS_WAIT_SECONDS = 4.0
VERDICTS = ("ok", "no_listing", "not_proven", "listing_denied", "malformed_key", "auth_failed", "forbidden",
            "rate_limited", "error", "unreachable", "refused", "not_configured", "not_cloud")
#: The verdict that means the provider accepted this key.
WORKING = frozenset({"ok"})
TRANSIENT = frozenset({"rate_limited", "error", "unreachable"})
#: The profiles whose router reads a rotation pool, ``<VAR>S`` before ``<VAR>``
#: (``HybridRouter.detect``): since H372 every provider that is asked with an API key.
POOLED = frozenset(p.id for p in list_profiles() if p.auth_env and p.auth_type in ("api-key", "bearer"))
#: The profiles whose backend never takes the environment's proxy or CA (``trust_env``).
NO_ENV_TRUST = frozenset({"xai", "openai-responses"})
ANTHROPIC_VERSION = "2023-06-01"
GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models"

_lock = threading.Lock()
_cache: dict[tuple[str, str, str], dict] = {}
_inflight: dict[tuple[str, str, str], asyncio.Task] = {}


def is_cloud(profile: ProviderProfile) -> bool:
    return profile.auth_type != "none"


def cloud_profiles() -> list[ProviderProfile]:
    return [p for p in list_profiles() if is_cloud(p)]


def configured_keys(profile: ProviderProfile, environ: Mapping[str, str] | None = None) -> tuple[str, list[str]]:
    """``(variable name, keys)`` the hub would use for ``profile``: for a pooled provider every
    key of its pool (:mod:`key_pools`; of a caller's *environ*, ``<VAR>S`` split as the pool
    splits it); else the one in ``<VAR>``; ``("", [])`` when none is set."""
    from agents.core.env_config import env_str
    from agents.core.security.secret_sources.leases import LEASES

    from .auth_rotation import _split_keys

    if not profile.auth_env:
        return "", []
    if environ is None and profile.id in POOLED:
        # H372: with the keys the owner added, without the ones the owner removed.
        from . import key_pools

        return key_pools.names_and_keys(profile.id)
    names = profile.env_vars or (profile.auth_env,)
    if environ is None:                  # H254: an externally bound key has no stand-in
        names = LEASES.homes(names)
    read = env_str if environ is None else (lambda name: str(environ.get(name, "")))
    pool = _split_keys(read(f"{profile.auth_env}S")) if (
        profile.id in POOLED and not (environ is None and LEASES.bound(profile.auth_env))) else []
    if pool:
        return f"{profile.auth_env}S", list(dict.fromkeys(pool))
    # Every key name the provider reads, in its order (an adopted profile may list several).
    return next(((name, [value]) for name, value in (
        (name, str(read(name) or "").strip()) for name in names)
        if value), ("", []))


def configured_key(profile: ProviderProfile, environ: Mapping[str, str] | None = None) -> str:
    """The key a turn starts with (of a pool: the first that does not rest), or ``""``."""
    if environ is None and profile.id in POOLED:
        from . import key_pools

        return key_pools.pool_for(profile.id).current_key() or ""
    return next(iter(configured_keys(profile, environ)[1]), "")


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def request_for(profile: ProviderProfile, key: str, environ: Mapping[str, str] | None = None) -> tuple[str, dict]:
    """The URL and headers of the probe for ``profile`` (the key never in the URL)."""
    if profile.id in MODEL_CHECKS:
        check = MODEL_CHECKS[profile.id]
        return check.url, check.request(key)[1]["headers"]
    if profile.backend_kind == "anthropic":
        return ANTHROPIC_MODELS_URL, {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    if profile.backend_kind == "gemini":
        return GEMINI_MODELS_URL, {"x-goog-api-key": key}
    base = str(profile.status(environ=environ).get("base_url") or profile.default_base_url or "").rstrip("/")
    # OpenRouter's model list answers anyone; ``/key`` answers only for a key it knows.
    path = "key" if profile.id == "openrouter" else "models"
    return f"{base}/{path}", {"Authorization": f"Bearer {key}"}


def _slot(profile: ProviderProfile, key: str, environ: Mapping[str, str] | None) -> tuple[str, str, str]:
    return profile.id, _fingerprint(key), request_for(profile, key, environ)[0]


def _count(response: httpx.Response) -> int | None:
    try:
        body = response.json()
    except Exception:
        return None
    for field in ("data", "models"):
        if isinstance(body, dict) and isinstance(body.get(field), list):
            return len(body[field])
    return len(body) if isinstance(body, list) else None


def _result(profile: ProviderProfile, verdict: str, *, status: int | None = None,
            models: int | None = None, now: float | None = None) -> dict:
    if verdict == "no_listing":
        models = len(profile.fallback_models)
    return {
        "provider": profile.id, "display_name": profile.display_name, "verdict": verdict,
        "working": verdict in WORKING, "status_code": status, "models": models,
        "checked_at": time.time() if now is None else now, "cached": False, "throttled": False,
    }


def _held_for(backend: str, refusal: Exception) -> float:
    """How much longer the shared 429 guard holds this key, at most the transient TTL."""
    from .quota import get_store, key_fingerprint

    try:
        until = get_store().blocked_until(backend, key_fingerprint(refusal.request))
    except Exception:
        until = None
    return min(TRANSIENT_TTL_SECONDS, max(0.0, (until or 0.0) - time.time()))


def _owner_set_host(profile: ProviderProfile, url: str) -> bool:
    """True when the owner pointed this provider at a host that is not its own."""
    from .host_protocol import hostname_of

    return bool(profile.base_url_env) and hostname_of(url) != hostname_of(profile.default_base_url or "")


async def _read_list(client, url: str, headers: dict, owner_set: bool) -> tuple[httpx.Response, str, bool]:
    """``(answer, verdict, lasting)`` of a model list read with a key. At an address the
    owner set, 200 is proof only when the same read without the key is turned down."""
    response = await client.get(url, headers=headers)
    verdict = status_verdict(response)
    if verdict != "ok" or not owner_set:
        return response, verdict, True
    proven = await _checks_keys(client, url)
    return response, "ok" if proven else "not_proven", proven is not None


async def _checks_keys(client, url: str) -> bool | None:
    """Does *url* turn down the same read with no key? None when its answer (a 429, a 5xx, a
    redirect) or its silence leaves that open."""
    try:
        response = await asyncio.wait_for(client.get(url), KEYLESS_WAIT_SECONDS)
    except Exception as exc:  # noqa: BLE001 — the read with the key already answered
        logger.info("Provider probe: the read without a key did not answer (type=%s)", type(exc).__name__)
        return None
    return False if response.is_success else needs_a_key(response) or None


async def _send(profile: ProviderProfile, key: str, environ, client_factory) -> dict:
    from .hermes_profiles import (
        AdoptedKeyRefused,
        check_adopted_key,
        is_adopted_profile,
        pin_hooks,
        require_adopted_client,
    )
    from .host_protocol import HostProtocolRefused
    from .quota import ProviderRateLimited

    url, headers = request_for(profile, key, environ)
    check, lasting = MODEL_CHECKS.get(profile.id), True
    # A key check has its own limits (an account read allows a few a minute), so its 429
    # must not hold the key's real turns in the shared guard, nor their 429 this check.
    backend = f"{profile.id}-key-check" if check else profile.id
    # The backend's own network path: xAI and OpenAI Responses never take the env's proxy.
    options = {"trust_env": False} if profile.id in NO_ENV_TRUST else {}
    adopted = is_adopted_profile(profile)
    if adopted:
        # Adopt lane: the probe takes the same destination pin as the backend.
        options["event_hooks"] = pin_hooks(profile, check.url if check else None)
        try:
            check_adopted_key(profile, key)        # as its backend does, before anything is sent
        except AdoptedKeyRefused:
            return _result(profile, "refused")
    try:
        async with client_factory(backend, timeout=TIMEOUT_SECONDS, follow_redirects=False,
                                  **options) as client:
            if adopted:
                try:
                    require_adopted_client(client, profile)
                except ValueError:
                    return _result(profile, "refused")
            if check:
                method, sent = check.request(key)
                response = await client.request(method, url, **sent)
                verdict = verdict_of(check, response)
            else:
                response, verdict, lasting = await _read_list(client, url, headers, _owner_set_host(profile, url))
    except HostProtocolRefused:
        return _result(profile, "refused")
    except ProviderRateLimited as exc:
        # Held by the shared 429 guard: nothing was sent, and the verdict lasts no longer
        # than the hold.
        return {**_result(profile, "rate_limited"), "_ttl": _held_for(backend, exc)}
    except httpx.TransportError:
        return _result(profile, "unreachable")
    except Exception:
        logger.warning("provider probe for %s failed", profile.id, exc_info=False)
        return _result(profile, "error")
    if check is None and verdict == "ok" and not _owner_set_host(profile, url):
        # H680: the account's own models (and what they take), read here and nowhere else.
        await _keep_list(profile, key, response)
    # H290: what is known about the key from now on.
    await asyncio.to_thread(credential_states.record, profile.id, key, verdict, response.text)
    counted = _count(response) if check is None and verdict in ("ok", "not_proven") else None
    result = _result(profile, verdict, status=response.status_code, models=counted)
    # A gateway too busy to answer the read without a key may answer it next time.
    return result if lasting else {**result, "_ttl": TRANSIENT_TTL_SECONDS}


async def _keep_list(profile: ProviderProfile, key: str, response: httpx.Response) -> None:
    from . import live_models

    try:
        await asyncio.to_thread(live_models.keep_listing, profile.id, key, response.json())
    except (ValueError, RecursionError):
        logger.info("the model list of %s is not JSON", profile.id)


def _list_beside(provider: str, request_url: str) -> str:
    """The model list beside the address a model request goes to, or ``""``."""
    if provider == "gemini":
        return request_url.rpartition("/models/")[0] + "/models" if "/models/" in request_url else ""
    base = request_url.removesuffix("/chat/completions")
    return "" if base == request_url else f"{base}/{'key' if provider == 'openrouter' else 'models'}"


async def probe_at(provider: str, request_url: str, key: str, *, force: bool = False,
                   client_factory: Callable[..., Any] | None = None) -> dict:
    """The verdict about a key that belongs to one address, *request_url* (a model role's):
    :func:`probe`'s own when that is the provider's address, else that address's model list,
    under the rule for one the owner set. Not cached."""
    from .egress import llm_async_client
    from .host_protocol import HostProtocolRefused
    from .quota import ProviderRateLimited

    profile, key = get_profile(provider), key.strip()
    if not key:
        return _result(profile, "not_configured")
    if not sendable(key):
        return _result(profile, "malformed_key")
    if is_cloud(profile):
        home = httpx.URL(request_for(profile, key, {})[0])
        target = httpx.URL(request_url)
        if home.host and (home.scheme, home.host, home.port) == (target.scheme, target.host, target.port):
            return await probe(provider, key=key, force=force, environ={}, client_factory=client_factory)
    url = _list_beside(provider, request_url)
    if not url:
        return _result(profile, "no_listing")
    headers = {"x-goog-api-key": key} if provider == "gemini" else {"Authorization": f"Bearer {key}"}
    try:
        async with (client_factory or llm_async_client)(
                provider, timeout=TIMEOUT_SECONDS, follow_redirects=False, trust_env=False) as client:
            response, verdict, _lasting = await _read_list(client, url, headers, True)
    except HostProtocolRefused:
        return _result(profile, "refused")
    except ProviderRateLimited:
        return _result(profile, "rate_limited")
    except httpx.TransportError:
        return _result(profile, "unreachable")
    return _result(profile, verdict, status=response.status_code,
                   models=_count(response) if verdict in ("ok", "not_proven") else None)


async def _fresh(slot: tuple[str, str, str], profile: ProviderProfile, key: str, environ,
                 client_factory, now: float) -> dict:
    """One request, cached; every caller that asks meanwhile awaits this one."""
    try:
        result = await _send(profile, key, environ, client_factory)
        hold = result.pop("_ttl", None)
        ttl = hold if hold is not None else (
            TRANSIENT_TTL_SECONDS if result["verdict"] in TRANSIENT else TTL_SECONDS)
        with _lock:
            _cache[slot] = {**result, "_at": now, "_ttl": ttl}
        logger.info("Provider probe %s: %s", profile.id, result["verdict"])
        return result
    finally:
        with _lock:
            if _inflight.get(slot) is asyncio.current_task():
                del _inflight[slot]


async def probe(provider_id: str, *, key: str | None = None, force: bool = False,
                environ: Mapping[str, str] | None = None,
                client_factory: Callable[..., Any] | None = None,
                clock: Callable[[], float] = time.monotonic) -> dict:
    """The verdict for one provider, from the cache when it is fresh (see the module)."""
    from .egress import llm_async_client

    profile = get_profile(provider_id)
    if not is_cloud(profile):
        return _result(profile, "not_cloud")
    key = (configured_key(profile, environ) if key is None else str(key)).strip()
    if not key:
        return _result(profile, "not_configured")
    if not sendable(key):
        return _result(profile, "malformed_key")
    slot = _slot(profile, key, environ)
    now = clock()
    loop = asyncio.get_running_loop()
    with _lock:
        cached, running = _cache.get(slot), _inflight.get(slot)
        if running is not None and running.get_loop() is not loop:
            running = None                      # another loop's request cannot be awaited here
        if running is None and cached is not None:
            age = now - cached["_at"]
            if age < cached["_ttl"] and not force:
                return {**_public(cached), "cached": True}
            if force and age < MIN_INTERVAL_SECONDS:
                return {**_public(cached), "cached": True, "throttled": True}
        joined = running is not None
        if not joined:
            running = loop.create_task(
                _fresh(slot, profile, key, environ, client_factory or llm_async_client, now))
            _inflight[slot] = running
    # Shielded: a caller that stops waiting leaves the request to finish and be cached.
    result = await asyncio.shield(running)
    return {**result, "cached": True, "throttled": force} if joined else result


def _public(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if not k.startswith("_")}


def last(provider_id: str, *, key: str | None = None, environ: Mapping[str, str] | None = None,
         clock: Callable[[], float] = time.monotonic) -> dict | None:
    """The cached verdict for this provider and key while it is fresh, or None. No request."""
    profile = get_profile(provider_id)
    key = (configured_key(profile, environ) if key is None else str(key)).strip()
    if not key or not sendable(key):
        return None
    with _lock:
        cached = _cache.get(_slot(profile, key, environ))
    if cached is None or clock() - cached["_at"] >= cached["_ttl"]:
        return None
    return {**_public(cached), "cached": True}


def _selected_compatible() -> str:
    """The owner's ``llm.compatible_provider`` (``""`` when unset or unreadable)."""
    try:
        from agents.core.settings_db import get_value

        return str(get_value("llm", "compatible_provider", "") or "").strip().lower()
    except Exception:
        return ""


def _key_for_elsewhere(profile: ProviderProfile, environ: Mapping[str, str] | None, selected: str) -> bool:
    """True when ``profile`` shares its key variable with a profile whose base URL is on
    another host: an ``OPENAI_API_KEY`` beside an ``OPENAI_BASE_URL`` on a gateway is that
    gateway's key, sent to api.openai.com only when the owner selected OpenAI Responses."""
    from .hermes_profiles import is_adopted_profile
    from .host_protocol import hostname_of

    if profile.id == selected:
        return False
    if is_adopted_profile(profile):
        # An adopted provider's key names are shared across hosts (DASHSCOPE_API_KEY serves
        # the international and the mainland endpoint; HF_TOKEN and Kimi keys have other
        # uses): only the provider the owner selected is probed with them.
        return True
    if not profile.auth_env or profile.base_url_env:
        return False
    home = hostname_of(profile.default_base_url)
    return any(other.auth_env == profile.auth_env and other.base_url_env
               and hostname_of(other.status(environ=environ)["base_url"]) != home
               for other in cloud_profiles())


async def probe_all(*, force: bool = False, environ: Mapping[str, str] | None = None,
                    client_factory: Callable[..., Any] | None = None) -> list[dict]:
    """Every cloud provider, concurrently (a provider with no key sends nothing, and a key
    that belongs to another host is not sent to this one: :func:`_key_for_elsewhere`)."""
    selected = _selected_compatible()
    return list(await asyncio.gather(*(
        probe(p.id, force=force, environ=environ, client_factory=client_factory)
        for p in cloud_profiles() if not _key_for_elsewhere(p, environ, selected))))


def reset() -> None:
    """Forget every cached verdict (tests; a key rotation the owner wants re-checked)."""
    with _lock:
        _cache.clear()
        _inflight.clear()


__all__ = [
    "MIN_INTERVAL_SECONDS", "TRANSIENT", "TRANSIENT_TTL_SECONDS", "TTL_SECONDS", "VERDICTS", "WORKING",
    "cloud_profiles", "configured_key", "configured_keys", "is_cloud", "last", "probe",
    "probe_all", "probe_at", "request_for", "reset",
]
