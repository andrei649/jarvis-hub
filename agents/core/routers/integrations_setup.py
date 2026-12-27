"""The HUD's Integrations panel: one list, keys set in the HUD, a test, and a consented choice.

Owner/admin only (``admin_guard``) on every route, reads included: the list says which
keys are set. A key goes in once and never comes back out: the answers carry "set",
where it was set (``env`` / ``hub``) and at most its last four characters
(``integration_keys``). Validation errors are answered without the rejected input, so a
malformed request cannot echo a key either.

* ``GET  /api/admin/integrations`` — the list (``integrations_catalog.listing``).
* ``PUT  /api/admin/integrations/{entry_id}/key`` — store a key (encrypted secret store)
  and put it in effect now; the LLM router re-detects when the key is one it holds.
* ``DELETE /api/admin/integrations/{entry_id}/key`` — remove it, in effect now.
  A key set in ``.env`` is refused on both (409 ``env_managed``): ``.env`` wins. A key
  name on the shared denylist for persistent environment writes (H499,
  ``code_env.persistent_write_refusal``) is refused before any consent is recorded (409
  ``env_write_refused``, naming the variable, audited).
* ``POST /api/admin/integrations/{entry_id}/test`` — a model provider: ``provider_probe``
  for that provider only (an adopted one through its pinned client); a search backend:
  one search through the ``websearch`` egress client, that backend only, no rescue.
* ``POST /api/admin/integrations/{entry_id}/use`` — choose it. A model provider goes
  through the same selection guards as the settings write (``admin._guard_selection``:
  ``acknowledge_training`` / ``confirm_expensive``, the consent row written to the audit
  log before the choice is stored); an adopted search backend asks the same two
  acknowledgements and its consent row must land before the choice is stored.
* ``POST /api/admin/integrations/{entry_id}/try`` — H360: a model provider before it is
  chosen: whose chats would use it, where and with which key; with ``send`` one real call
  through it. Nothing is stored and the running router keeps its choice.
* ``DELETE /api/admin/integrations/search-choice`` — back to ``auto``.
* G19: a **video** provider (adopted from Hermes) is chosen the same way: ``use`` asks the
  data-policy and cost acknowledgements, writes a required ``video_provider_consent`` audit
  row, then stores ``JARVIS_VIDEO_PROVIDER``; ``DELETE /api/admin/integrations/video-choice``
  turns video generation off again. Its test needs no request: a video costs money, so it
  only checks that the key is set (each video is its own approval card with its cost).
* H158: the **image** and **voice** rows (Krea, ElevenLabs, Fish Audio) take a key and are
  tested like the provider doctor tests them; there is no choice to make for them here.
* ``PUT/DELETE /api/admin/integrations/apps/{service}`` — H158: the owner's own app at Google,
  Spotify or Nous (client id, and secret where there is one), without which a sign-in cannot
  start: stored and removed like a key, in effect at once.
* ``PUT  /api/admin/integrations/local`` — H208: where LM Studio and Ollama listen, this
  machine or the local network only, saved as the ``llm`` settings and in effect at once.
  H382: and the key such a server asks for (``""`` takes it out), which is stored like any
  other key, is sent to that address only (``llm.local_keys``) and never comes back.
* ``POST /api/admin/integrations/proof`` — H208: send one fixed message through a route
  chats use now and say whether the saved key or address left with it
  (``llm.selection_proof``; the list carries these routes as ``in_use``). With ``cache`` (H363)
  one long text goes twice, and the provider's counters are set against the cost meter.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictStr

from agents.core.app_state import get_orch
from agents.core.managed_scope import ManagedRefused
from agents.core.web_helpers import nocache_json

from ._deps import admin_guard, owner_web_principal

logger = logging.getLogger("jarvis.routers.integrations_setup")

ENTRY_PATTERN = r"^(search|model|video|image|voice)\.[a-z0-9][a-z0-9._-]{0,127}$"
TEST_QUERY = "Nerva connection test"


class _QuietRoute(APIRoute):
    """A validation error is answered without FastAPI's detail, which repeats the input."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def guarded(request):
            try:
                return await handler(request)
            except RequestValidationError:
                return nocache_json({"error": "invalid_integration_request"}, status_code=422)

        return guarded


router = APIRouter(route_class=_QuietRoute, tags=["integrations"])


async def same_origin_write(request: Request) -> None:
    """A panel write must come from this origin (H157's rule for settings writes). On a
    default install the admin guard trusts loopback, so a page the owner visits could post
    a body that needs no browser pre-check: a POST must be JSON (which forces the pre-check
    the CORS allow-list decides), and any write a browser marks cross-site is refused."""
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        raise HTTPException(status_code=403, detail="an integrations change must come from this origin")
    if request.method == "POST":
        kind = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if kind != "application/json":
            raise HTTPException(status_code=415, detail="expected application/json")


WRITE_GUARDS = [Depends(admin_guard), Depends(same_origin_write)]


class KeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    value: SecretStr = Field(min_length=1, max_length=4096)
    #: The owner confirmed this is the same key for the other entries that read its name.
    same_key: StrictBool = False
    #: For a provider used as soon as its key is set (Gemini): its data-policy consent.
    acknowledge_training: StrictBool = False


class UseBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: StrictStr = Field("", max_length=256)
    confirm_expensive: StrictBool = False
    acknowledge_training: StrictBool = False


def _entry(entry_id: str):
    from agents.core import integrations_catalog

    return integrations_catalog.find(entry_id)


def _not_found() -> JSONResponse:
    return nocache_json({"error": "unknown_integration"}, status_code=404)


def _env_managed(name: str) -> JSONResponse:
    from agents.core import integration_keys

    if integration_keys.externally_bound(name):
        return nocache_json({"error": "external_source", "name": name,
                             "detail": f"{name} comes from an external secret source; change it there, or "
                                       "take it off the source with nerva secrets"}, status_code=409)
    return nocache_json({"error": "env_managed", "name": name,
                         "detail": f"{name} is set in .env (or the hub's environment); change it there"},
                        status_code=409)


async def _managed_env(*names: str) -> JSONResponse | None:
    """G1 — 409 naming the managed file when the administrator pinned one of *names* (or no
    configuration write may happen now), audited; None when the write may go on."""
    from agents.core.managed_scope import ManagedRefused, check_env_write

    try:
        for name in names:
            check_env_write(name)
    except ManagedRefused as exc:
        await _audit(f"integrations: write refused: {exc.names} {exc}", "settings_managed_refused")
        return nocache_json(exc.payload(), status_code=409)
    return None


async def _managed_refused(exc: Exception) -> JSONResponse:
    await _audit(f"integrations: write refused: {getattr(exc, 'names', [])} {exc}", "settings_managed_refused")
    return nocache_json(exc.payload(), status_code=409)


async def _denied_env(name: str) -> JSONResponse | None:
    """H499 — 409 naming the variable when *name* is on the shared denylist for persistent
    environment writes (``code_env.persistent_write_refusal``), audited; None when the write
    may go on. The rows come from provider profiles and catalog data, so the panel's own
    list of key names is not what keeps such a name out of the hub's environment."""
    from agents.core.code_env import EnvWriteRefused, check_persistent_write

    try:
        check_persistent_write(name)
    except EnvWriteRefused as exc:
        await _audit(f"integrations: write refused: {exc}", "settings_env_write_refused")
        return nocache_json(exc.payload(), status_code=409)
    return None


async def _audit(preview: str, action: str, *, required: bool = False) -> None:
    from agents.core.security.types import SecurityEvent, SecurityEventType

    orch = get_orch()
    audit = getattr(orch, "audit", None) if orch else None
    try:
        if audit is None:
            raise RuntimeError("no audit log")
        await asyncio.to_thread(audit.log, SecurityEvent(
            event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
            content_preview=preview, action_taken=action))
    except Exception:
        if required:
            raise
        logger.warning("could not audit an integrations change (%s)", action)


async def _redetect_router(when=None) -> bool:
    """:func:`redetect_router` for the running hub."""
    return await redetect_router(get_orch(), when)


async def redetect_router(orch, when=None) -> bool:
    """Rebuild the LLM router's backends from the keys and settings now in effect; with
    *when* (a question to the router), only if it says so once no other switch is running."""
    from agents.core.env_config import env_str

    llm = getattr(orch, "llm_router", None) if orch else None
    if llm is None or not callable(getattr(llm, "detect", None)):
        return False
    from .models_llm import _model_switch_lock

    async with _model_switch_lock:
        if when is not None and not when(llm):
            return False
        if hasattr(llm, "gemini_api_key"):
            llm.gemini_api_key = env_str("GEMINI_API_KEY")
        if hasattr(llm, "anthropic_api_key"):
            llm.anthropic_api_key = env_str("ANTHROPIC_API_KEY")
        await llm.detect()
    return True


async def apply_model_settings(written=()) -> str | None:
    """Put the stored ``llm`` settings in use in the running hub (H208): ``now``, ``next use``
    when the router could not reload, None when it already uses them all. It is asked what it
    holds, so it does not matter which way in changed them; *written* are the ones the owner
    has just saved, which count when they are saved again too."""
    orch = get_orch()
    moved = getattr(getattr(orch, "llm_router", None), "settings_moved", None)
    if not callable(moved):
        return None
    try:
        if not written and not moved():     # the settings watcher: it never waits for a model load for nothing
            return None
        return "now" if await _redetect_router(lambda llm: llm.settings_moved(written)) else None
    except Exception:  # noqa: BLE001 — the settings are stored; the settings watcher tries again
        logger.warning("the model settings are saved but the router did not reload", exc_info=False)
        return "next use"


async def _apply_live(entry) -> str:
    """Bring the running hub to the key now in effect: ``now`` or ``next use``."""
    from agents.core import integrations_catalog
    from agents.core.env_config import env_str

    if entry.kind == integrations_catalog.KIND_SEARCH:
        if entry.name == "tavily":
            orch = get_orch()
            plugin = (getattr(orch, "plugins", {}) or {}).get("websearch") if orch else None
            if plugin is not None:
                plugin.tavily_api_key = env_str("TAVILY_API_KEY")
        return "now"           # the adopted providers read their key on every call
    # By key name, not by row: every provider that reads one of the entry's names (OpenAI's two
    # share one), and the chosen one, which may read a key that was saved in another row (one
    # vendor's two endpoints, a video provider) and must not keep the old one.
    from agents.core.llm.key_pools import pooled_profiles
    from agents.core.llm.selection_proof import key_names

    names, selected = set(entry.keys), integrations_catalog._selected_compatible()
    affected = [p.id for p in pooled_profiles() if names & {p.auth_env, *p.env_vars}]
    if names.intersection(key_names(selected)):
        affected.append(selected)
    if affected and await bring_key_pools_live(affected) == "restart":
        return "next use"
    return "now"


async def bring_key_pools_live(providers) -> str:
    """Bring the running router to the keys now in effect for *providers* (H372). ``now``: one
    of them answers through the router, which was rebuilt; ``when used``: none does, and
    whatever uses one of them next reads its keys then; ``restart``: the router could not be
    rebuilt (or is not running), so it takes the change when it starts."""
    from agents.core import integrations_catalog

    llm = getattr(get_orch(), "llm_router", None)
    in_use = {"gemini", "anthropic", integrations_catalog._selected_compatible(),
              getattr(llm, "_compatible_provider_id", "")}
    if not in_use & set(providers):
        # A pool the router keeps for a fallback model: rebuilt, nothing re-detected.
        kept = [p for p in dict.fromkeys(providers) if p in (getattr(llm, "_key_pools", None) or {})]
        for provider in kept:
            llm.key_pool(provider, rebuild=True)
        return "now" if kept else "when used"
    try:
        rebuilt = await _redetect_router()
    except Exception:      # noqa: BLE001 — the key is stored; the router keeps its last state
        logger.warning("router re-detect after a key change failed", exc_info=False)
        rebuilt = False
    if not rebuilt:
        return "restart"
    return "now" if set(providers) & set(getattr(llm, "_key_pools", None) or {}) else "when used"


def _row(entry_id: str) -> dict | None:
    from agents.core import integrations_catalog

    listing = integrations_catalog.listing()
    return next((r for r in listing["integrations"] if r["id"] == entry_id), None)


def _account_app(service: str):
    from agents.core import integrations_catalog

    return next(app for app in integrations_catalog.ACCOUNT_APPS if app.id == service)


def _apply_app(app) -> None:
    """The running hub signs in with the app now in effect."""
    from agents.core.env_config import env_str
    from agents.core.plugins import oauth

    oauth.init_from_env()
    oauth.drop_flows(app.id)       # a sign-in under way was made for the app it had before
    if app.id == "spotify":
        orch = get_orch()
        plugin = (getattr(orch, "plugins", {}) or {}).get("spotify") if orch else None
        if plugin is not None:
            plugin.client_id, plugin.client_secret = env_str(app.client_id), env_str(app.client_secret)


class AppBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    client_id: SecretStr | None = Field(default=None, max_length=4096)
    client_secret: SecretStr | None = Field(default=None, max_length=4096)


APP_PATTERN = r"^(google|spotify|nous)$"


@router.put("/api/admin/integrations/apps/{service}", dependencies=WRITE_GUARDS)
async def account_app_put(request: Request, body: AppBody, service: str = Path(pattern=APP_PATTERN)):
    from agents.core import integration_keys, integrations_catalog

    app = _account_app(service)
    given = {name: value.get_secret_value().strip() for name, value in
             ((app.client_id, body.client_id), (app.client_secret, body.client_secret))
             if name and value is not None and value.get_secret_value().strip()}
    if not given or (body.client_secret is not None and not app.client_secret):
        return nocache_json({"error": "nothing_to_save", "detail": "give the client id"
                             + (" and the client secret" if app.client_secret else " (this provider has no secret)")},
                            status_code=422)
    for refused in (await _managed_env(*given), *[await _denied_env(name) for name in given]):
        if refused is not None:
            return refused
    owned = next((name for name in given if integration_keys.env_owned(name)), None)
    if owned:
        return _env_managed(owned)
    missing = [name for name in integrations_catalog.app_names(app)
               if name not in given and not integration_keys.status(name)["set"]]
    if missing:
        return nocache_json({"error": "incomplete_app", "detail": f"{app.display} needs {' and '.join(missing)} "
                             "too; nothing was saved"}, status_code=422)
    try:
        for value in given.values():
            integration_keys.clean_key(value)             # both are good, or neither is stored
        for name, value in given.items():
            await asyncio.to_thread(integration_keys.set_key, name, value,
                                    allowed=integrations_catalog.managed_keys(), owner=f"app.{app.id}")
    except integration_keys.EnvManaged as exc:
        return _env_managed(str(exc))
    except ManagedRefused as exc:
        return await _managed_refused(exc)
    except integration_keys.InvalidKey as exc:
        return nocache_json({"error": "invalid_key", "detail": str(exc)}, status_code=422)
    _apply_app(app)
    await _audit(f"integrations: the {app.display} app was set ({', '.join(given)}; stored encrypted; "
                 "values not logged)", "account_app_set")
    return nocache_json({"ok": True, "applied": "now", "app": integrations_catalog.account_apps(_return_address(request))[app.id]})


@router.delete("/api/admin/integrations/apps/{service}", dependencies=WRITE_GUARDS)
async def account_app_delete(request: Request, service: str = Path(pattern=APP_PATTERN)):
    """Remove the app values saved here; one set in ``.env`` stays and is named."""
    from agents.core import integration_keys, integrations_catalog

    app = _account_app(service)
    names = integrations_catalog.app_names(app)
    refused = await _managed_env(*names)
    if refused is not None:
        return refused
    removed = []
    for name in names:
        if integration_keys.stored_copy(name):
            await asyncio.to_thread(integration_keys.release_key, name, f"app.{app.id}",
                                    allowed=integrations_catalog.managed_keys())
            removed.append(name)
    _apply_app(app)
    if removed:
        await _audit(f"integrations: the {app.display} app was removed ({', '.join(removed)})", "account_app_removed")
    return nocache_json({"ok": True, "removed": removed,
                         "env_still_set": [n for n in names if integration_keys.env_owned(n)],
                         "app": integrations_catalog.account_apps(_return_address(request))[app.id]})


def _live_router():
    orch = get_orch()
    return getattr(orch, "llm_router", None) if orch else None


#: The local model servers: setting key, the variable that wins over it, name, its default.
LOCAL_SERVERS = (
    ("lm_studio_url", "JARVIS_LM_STUDIO_URL", "LM Studio", "http://localhost:1234", "lm-studio"),
    ("ollama_url", "JARVIS_OLLAMA_URL", "Ollama", "http://localhost:11434", "ollama"),
)


def _local_servers(router_) -> list[dict]:
    """Where the local model servers are looked for, whether one answered last time, and the
    key it gets (never its value)."""
    from agents.core.env_config import env_str
    from agents.core.llm import local_keys
    from agents.core.settings_db import get_value, managed_setting_names

    pinned = set(managed_setting_names("llm"))
    rows = []
    for key, variable, name, default, provider in LOCAL_SERVERS:
        env = env_str(variable, "").strip()
        answers = getattr(router_, "_backend_name", "") == provider and bool(getattr(router_, "_local_available", False))
        if provider == "ollama":
            answers = answers or bool(getattr(router_, "_ollama_available", False))
        url = env or str(get_value("llm", key, default) or default)
        # Saved by another way in (a command, an import, the settings file) and not yet used:
        # whether a server answers there is not known, and must not be said.
        asked = str(getattr(router_, key, "") or "")
        pending = bool(asked) and asked.rstrip("/") != url.rstrip("/")
        rows.append({"key": key, "name": name, "url": url, "pending": pending, "asked": asked if pending else "",
                     "default": default, "variable": variable,
                     "source": "env" if env else "managed" if f"llm.{key}" in pinned else "setting",
                     "answers": answers and not pending, "access": local_keys.state(provider),
                     "asks_for_key": not pending and local_keys.origin_of(url) in getattr(router_, "key_refused", ())})
    return rows


def _return_address(request: Request) -> str:
    from .oauth import return_address

    return return_address(request)[0]


def _listing(redirect_uri: str = "") -> dict:
    from agents.core import integrations_catalog
    from agents.core.llm import selection_proof

    router_ = _live_router()
    return {**integrations_catalog.listing(redirect_uri), "in_use": selection_proof.in_use(router_, get_orch()),
            "fallbacks": selection_proof.fallbacks(router_), "local": _local_servers(router_)}


@router.get("/api/admin/integrations", dependencies=[Depends(admin_guard)])
async def integrations_list(request: Request):
    return nocache_json(await asyncio.to_thread(_listing, _return_address(request)))


@router.get("/api/admin/credentials", dependencies=[Depends(admin_guard)])
async def tool_credentials():
    """H290: the key or sign-in each tool needs, and what it is worth now: missing, set, working,
    expired, revoked or refused. Names only; no service is asked."""
    from agents.core import credential_states

    return nocache_json(await asyncio.to_thread(credential_states.listing))


class LocalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lm_studio_url: StrictStr | None = Field(default=None, max_length=2048)
    ollama_url: StrictStr | None = Field(default=None, max_length=2048)
    lm_studio_key: SecretStr | None = Field(default=None, max_length=4096)
    ollama_key: SecretStr | None = Field(default=None, max_length=4096)


def _local_address(value: str, default: str, variable: str) -> str:
    """The server's address without a trailing ``/v1``; "" is the default. ``ValueError``
    says what is wrong with it, without repeating it (an address can hold a password)."""
    from urllib.parse import urlsplit

    from agents.core.llm.custom_endpoints import CustomEndpointInvalid, classify_url

    address = value.strip().rstrip("/").removesuffix("/v1").rstrip("/") or default
    try:
        kind = classify_url(address + "/v1")
    except CustomEndpointInvalid:
        try:
            # The same address on an accepted host: when that is fine, only the host is the reason.
            parts = urlsplit(address)
            host = parts.netloc[1:].partition("]")[0] if parts.netloc.startswith("[") else parts.netloc.partition(":")[0]
            port = f":{parts.port}" if parts.port is not None else ""
            if (parts.netloc not in (host + port, f"[{host}]{port}") or host.endswith(".")
                    or not re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", host)):
                raise ValueError
            classify_url(address.replace(parts.netloc, "localhost" + port, 1) + "/v1")
        except (ValueError, CustomEndpointInvalid):
            raise ValueError("write the address like http://localhost:1234, with no user name "
                             "or password") from None
        raise ValueError(
            f"Nerva does not recognise {host} as this machine or your own network (it knows localhost, addresses "
            "like 192.168.1.20, one-word names, and names that end in .local or .lan). If it is yours, set "
            f"{variable} on the hub and restart it") from None
    if kind not in ("loopback", "lan"):
        raise ValueError("a local model server is on this machine or on your own network; add a server on "
                         "the internet as your own endpoint, below")
    return address


async def _local_keys_refused(keys: dict[str, str]) -> JSONResponse | None:
    """Why the keys of the local model servers cannot be saved or taken out, or None."""
    from agents.core import integration_keys
    from agents.core.llm import local_keys

    for provider, value in keys.items():
        name = local_keys.KEYS[provider]
        if (refused := await _managed_env(name)) is not None:       # G1: pinned by the administrator
            return refused
        if integration_keys.externally_bound(name) or integration_keys.env_owned(name):
            return _env_managed(name)
        if value.strip():
            try:
                integration_keys.clean_key(value)
            except integration_keys.InvalidKey as exc:
                return nocache_json({"error": "invalid_key", "field": provider, "detail": str(exc)}, status_code=422)
    return None


async def _save_local_keys(keys: dict[str, str]) -> JSONResponse | None:
    from agents.core import integration_keys, integrations_catalog
    from agents.core.llm import local_keys

    allowed = integrations_catalog.managed_keys()
    for provider, value in keys.items():
        name = local_keys.KEYS[provider]
        try:
            if value.strip():
                await asyncio.to_thread(integration_keys.set_key, name, value, allowed=allowed, owner=f"local.{provider}")
                await _audit(f"integrations: key {name} set for {integration_keys.given_for(name)} (stored encrypted; "
                             "value not logged)", "integration_key_set")
            else:
                await asyncio.to_thread(integration_keys.clear_key, name, allowed=allowed)
                await _audit(f"integrations: key {name} removed", "integration_key_removed")
        except integration_keys.EnvManaged:
            return _env_managed(name)
        except ManagedRefused as exc:
            return await _managed_refused(exc)
        except integration_keys.InvalidKey as exc:                  # its sentence holds no part of the key
            return nocache_json({"error": "invalid_key", "field": provider, "detail": str(exc)}, status_code=422)
    return None


@router.put("/api/admin/integrations/local", dependencies=WRITE_GUARDS)
async def local_servers_put(body: LocalBody):
    from agents.core import integration_keys

    from . import admin

    values = {}
    for key, variable, _name, default, _provider in LOCAL_SERVERS:
        value = getattr(body, key)
        if value is None:
            continue
        if integration_keys.env_owned(variable):
            return _env_managed(variable)
        try:
            values[key] = _local_address(value, default, variable)
        except ValueError as exc:
            return nocache_json({"error": "invalid_address", "field": key, "detail": str(exc)}, status_code=422)
    keys = {provider: given.get_secret_value() for provider, given in
            (("lm-studio", body.lm_studio_key), ("ollama", body.ollama_key)) if given is not None}
    if not values and not keys:
        return nocache_json({"error": "nothing_to_save", "detail": "no address and no key was given"}, status_code=422)
    if refused := await _local_keys_refused(keys):          # before the address is saved: all of it or nothing
        return refused
    applied = None
    if values:
        # The guarded, audited settings write; an administrator's pin is refused there.
        saved = await admin.admin_put_category("llm", admin.AdminPutBody(values=values))
        if isinstance(saved, JSONResponse):
            return saved
        if saved.get("skipped"):
            return nocache_json({"error": "not_stored", "skipped": saved["skipped"]}, status_code=409)
        applied = saved.get("applied")      # a changed address was put in use by that write
    if keys:                                # after the address: a key belongs to the one in effect now
        if refused := await _save_local_keys(keys):
            return refused
        applied = None
    if applied is None:                     # the same address again: the server may have started since
        try:
            applied = "now" if await _redetect_router() else "next use"
        except Exception:  # noqa: BLE001 — the address is stored; the router keeps its last state
            logger.warning("router re-detect after a local address change failed", exc_info=False)
            applied = "next use"
    listing = await asyncio.to_thread(_listing)
    return nocache_json({"ok": True, "applied": applied, "local": listing["local"], "in_use": listing["in_use"]})


class TryBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: StrictStr = Field(min_length=1, max_length=256)
    send: StrictBool = False


@router.post("/api/admin/integrations/{entry_id}/try", dependencies=WRITE_GUARDS)
async def integration_try(body: TryBody, principal: Annotated[Any, Depends(owner_web_principal)],
                          entry_id: str = Path(pattern=ENTRY_PATTERN)):
    """What choosing this provider and model would do, without choosing it; with ``send``, one
    real, billed call through it (``selection_proof.try_choice``). Nothing is stored."""
    from agents.core import integrations_catalog
    from agents.core.llm import selection_proof
    from agents.core.managed_scope import check_setting_write
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
    from agents.core.settings_db import validate_category

    from . import admin

    entry = _entry(entry_id)
    if entry is None or entry.kind != integrations_catalog.KIND_MODEL:
        return _not_found()
    model = body.model.strip()
    if not model:
        return nocache_json({"error": "model_required", "detail": "name the model to try"}, status_code=422)
    model, refused = admin._exact_model(entry.name, model)
    if refused is not None:
        return refused
    values = admin._builtin_values(entry.name, model)
    try:                                          # G1: what a pin forbids to choose is not tried either
        for key, value in values.items():
            check_setting_write("llm", key, value)
    except ManagedRefused as exc:
        return await _managed_refused(exc)
    if problems := validate_category("llm", values):
        return nocache_json({"error": "model_refused", "detail": f"This cannot be chosen. {problems[0]}"},
                            status_code=422)
    if body.send:
        key = integrations_catalog._key_state(entry)
        if key["set"] and not _may_probe(entry, key):
            return nocache_json({"error": "shared_key", "detail": f"the key in effect ({key['name']}) was not given for "
                                 f"{entry.display_name}, so it is not sent there"}, status_code=409)
    token = bind_turn_principal(principal)
    try:
        result = await selection_proof.try_choice(_live_router(), entry.name, model, get_orch(), send=body.send)
    except selection_proof.ProofRefused as exc:
        return nocache_json({"error": exc.reason, "detail": exc.detail}, status_code=409)
    finally:
        reset_turn_principal(token)
    if result["proof"] is not None:
        await _audit(f"integrations: {entry.name} tried before choosing it ({result['host']}): "
                     f"{result['proof']['verdict']}", "model_connection_check")
    return nocache_json({"trial": result})


class ProofBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    route: StrictStr = Field(pattern=r"^(local|cloud|gemini|anthropic)$")
    #: H363: send a long text twice instead, and check the discount on what the provider kept of it.
    cache: StrictBool = False


@router.post("/api/admin/integrations/proof", dependencies=WRITE_GUARDS)
async def selected_model_proof(body: ProofBody, principal: Annotated[Any, Depends(owner_web_principal)]):
    """One real, billed call through a route chats use now (``selection_proof.prove``), or two of
    them that check the provider's discount on repeated context (``selection_proof.prove_cache``)."""
    from agents.core.llm import selection_proof
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal

    token = bind_turn_principal(principal)
    try:
        check = selection_proof.prove_cache if body.cache else selection_proof.prove
        result = await check(_live_router(), body.route, get_orch())
    except selection_proof.ProofRefused as exc:
        return nocache_json({"error": exc.reason, "detail": exc.detail}, status_code=409)
    finally:
        reset_turn_principal(token)
    await _audit(f"integrations: {'cache' if body.cache else 'connection'} check of {result['provider']} ({result['host']}): "
                 f"{result['verdict']}", "model_connection_check")
    return nocache_json({"proof": result, "in_use": await asyncio.to_thread(selection_proof.in_use, _live_router(), get_orch())})


@router.put("/api/admin/integrations/{entry_id}/key", dependencies=WRITE_GUARDS)
async def integration_key_put(body: KeyBody, entry_id: str = Path(pattern=ENTRY_PATTERN)):
    from agents.core import integration_keys, integrations_catalog

    entry = _entry(entry_id)
    if entry is None or not entry.keys:
        return _not_found()
    # Always the entry's OWN primary name: never a sibling's name that happens to be set.
    name = entry.keys[0]
    refused = await _managed_env(name)            # G1: pinned by the administrator
    if refused is not None:
        return refused
    refused = await _denied_env(name)             # H499: never stored, whatever the row says
    if refused is not None:
        return refused
    if integration_keys.externally_bound(name) or integration_keys.env_owned(name):
        return _env_managed(name)
    if entry.id == "image.codex":
        from agents.core.media_backends import codex_image

        if wrong := codex_image.problem(body.value.get_secret_value().strip()):
            return nocache_json({"error": "invalid_key", "detail": wrong}, status_code=422)
    all_entries = integrations_catalog.entries()
    shared = [e for e in all_entries if e.id != entry.id and name in e.keys]
    if shared and not body.same_key:
        names = ", ".join(e.display_name for e in shared)
        return nocache_json({
            "error": "shared_key", "name": name, "shared_with": [e.id for e in shared],
            "detail": f"{name} is also read by {names}. Saving it here gives them the same key "
                      "(each still needs its own consent to be used). Confirm it is the same key "
                      "for all of them."}, status_code=409)
    consent = integrations_catalog.key_consent(entry)
    if consent and not body.acknowledge_training:
        return nocache_json({"error": "selection_guard", "detail": consent["message"],
                             "needs": ["acknowledge_training"], "guards": [consent]}, status_code=409)
    if consent:
        try:
            await _audit(f"consent (integrations): {entry.display_name} ({entry.host}) is used as soon as its "
                         f"key is set, knowing {consent['message']}", "model_training_consent", required=True)
        except Exception:
            return nocache_json({"error": "consent_not_recorded",
                                 "detail": "the acknowledgement could not be written to the audit log; "
                                           "nothing was changed"}, status_code=503)
    try:
        await asyncio.to_thread(integration_keys.set_key, name, body.value.get_secret_value(),
                                allowed=integrations_catalog.managed_keys(), owner=entry.id,
                                keep_owners=body.same_key)
    except integration_keys.EnvManaged:
        return _env_managed(name)
    except ManagedRefused as exc:                 # G1: the managed layer changed under this write
        return await _managed_refused(exc)
    except integration_keys.InvalidKey as exc:    # its sentence holds no part of the key
        return nocache_json({"error": "invalid_key", "detail": str(exc)}, status_code=422)
    except ValueError:
        return nocache_json({"error": "invalid_key"}, status_code=422)
    from agents.core.llm import key_pools

    # H372: typing a key here again takes it back into the key pools it was removed from.
    await asyncio.to_thread(key_pools.readmit, [name], body.value.get_secret_value())
    for e in [entry, *shared]:
        integrations_catalog.LAST_TEST.pop(e.id, None)
    applied = await _apply_live(entry)
    pool = integrations_catalog.pool_of(entry)
    if pool:                    # stored, and chats go on with the environment's own keys
        applied = "not used"
    await _audit(f"integrations: key {name} set for {entry_id}"
                 + (f" (also read by {', '.join(e.id for e in shared)})" if shared else "")
                 + " (stored encrypted; value not logged)", "integration_key_set")
    return nocache_json({"ok": True, "applied": applied, "pool": pool, "integration": _row(entry_id)})


@router.delete("/api/admin/integrations/{entry_id}/key", dependencies=WRITE_GUARDS)
async def integration_key_delete(entry_id: str = Path(pattern=ENTRY_PATTERN)):
    """Remove what THIS entry set: its claim on each stored key. A key another entry also
    vouched for stays for that one; a ``.env`` key stays in effect (an older stored copy
    of it is purged, so it cannot come back when the ``.env`` line goes)."""
    from agents.core import integration_keys, integrations_catalog

    entry = _entry(entry_id)
    if entry is None or not entry.keys:
        return _not_found()
    refused = await _managed_env(*entry.keys)     # G1: pinned by the administrator
    if refused is not None:
        return refused
    mine = [n for n in entry.keys if entry.id in integration_keys.owners(n)]
    if not mine:
        env = next((n for n in entry.keys if integration_keys.env_owned(n)), None)
        if env:
            return _env_managed(env)
        return nocache_json({"ok": True, "removed": [], "kept_for": [], "env_still_set": [],
                             "integration": _row(entry_id)})
    removed, kept, env_set = [], [], []
    for name in mine:
        try:
            out = await asyncio.to_thread(integration_keys.release_key, name, entry.id,
                                          allowed=integrations_catalog.managed_keys())
        except ManagedRefused as exc:             # G1
            return await _managed_refused(exc)
        (removed if out["removed"] else kept).append(name)
        if out["env"]:
            env_set.append(name)
    integrations_catalog.LAST_TEST.pop(entry_id, None)
    applied = await _apply_live(entry)
    if pool := integrations_catalog.pool_of(entry):
        env_set.append(pool["name"])
    await _audit(f"integrations: key removed for {entry_id} (removed {removed}, kept for others {kept})",
                 "integration_key_removed")
    return nocache_json({"ok": True, "applied": applied, "removed": removed, "kept_for": kept,
                         "env_still_set": env_set, "integration": _row(entry_id)})


# ── test ─────────────────────────────────────────────────────────────────────────

_MODEL_SAYS = {
    "ok": "The provider accepted the key.",
    "no_listing": "The provider answered, but has no model list there, so the key was not checked.",
    "not_proven": "The provider answered, but nothing in its answer shows that it accepted the key, so the key "
                  "is not proven. The first message sent through it is the test.",
    "listing_denied": "The provider knows the key, but the key may not list models, so it is not proven. The first "
                      "message sent through it is the test.",
    "malformed_key": "The saved key contains a character that no key has (a pasted ellipsis, a curly quote or a "
                     "line break), so it was not sent. Copy the key again and save it.",
    "auth_failed": "The provider rejected the key. Check that it was copied whole and is still valid.",
    "forbidden": "The provider refused this key access (403). The account may lack a plan or permission.",
    "rate_limited": "The provider is limiting requests right now. Try again in a minute.",
    "error": "The provider answered with an error.",
    "unreachable": "Nerva could not reach the provider (network, DNS or TLS).",
    "refused": "Nerva refused to send the key there (wrong host or protocol).",
    "not_configured": "No key is set yet.",
    "not_cloud": "This provider runs locally and needs no key.",
}

_SEARCH_SAYS = {
    "policy_blocked": "Nerva's egress rules refused the request; nothing was sent.",
    "busy": "Too many searches are running; try again shortly.",
    "timeout": "The search service did not answer in time.",
}


async def _model_listed(entry, model: str) -> dict:
    """H377: whether the provider has *model*, by its own list. Nothing is generated."""
    from agents.core.llm import provider_models

    got = await provider_models.listing(entry.name)
    has = provider_models.lists(got, model)
    near = [name for name in provider_models.closest(got, model) if name != model] if has is False else []
    said = (f"It lists {model}." if has else
            f"It does not list {model}, so a message to that model would most likely fail."
            + (f" Closest in its list: {', '.join(near)}." if near else "") if has is False else
            f"Whether it has {model} is not known: "
            f"{got.problem or 'its list is longer than what was read'}.")
    return {"model": model, "model_listed": has, "closest": near, "model_message": said}


async def _test_model(entry, model: str = "") -> dict:
    from agents.core import integrations_catalog
    from agents.core.llm import provider_probe

    key = integrations_catalog._key_state(entry)
    if not key["set"]:
        return {"ok": False, "verdict": "not_configured", "message": _MODEL_SAYS["not_configured"]}
    if not _may_probe(entry, key):
        others = ", ".join(key["shared_with"]) or "another use"
        return {"ok": False, "verdict": "not_sent",
                "message": f"Not tested: the key in effect ({key['name']}) was not given for {entry.display_name} "
                           f"(it is shared with {others}), so Nerva will not send it to {entry.host or 'this host'}. "
                           "Save a key for this provider here, or choose it with your consent first."}
    # One provider, the one being tested (never probe_all); an adopted provider's probe
    # takes the same destination pin as its backend (provider_probe._send).
    result = await provider_probe.probe(entry.name, force=True)
    verdict = str(result.get("verdict") or "error")
    ok = verdict in provider_probe.WORKING
    message = _MODEL_SAYS.get(verdict, "The provider answered with an error.")
    if verdict == "ok" and result.get("models") is not None:
        message = f"{message} It lists {result['models']} model(s)."
    if result.get("throttled"):
        message = f"{message} (Checked moments ago; showing that result.)"
    tested = {"ok": ok, "verdict": verdict, "message": message, "status_code": result.get("status_code")}
    if model and verdict in ("ok", "no_listing", "not_proven", "listing_denied"):
        tested.update(await _model_listed(entry, model))
        tested["message"] = f"{message} {tested['model_message']}"
    return tested


def _may_probe(entry, key: dict) -> bool:
    """``provider_probe``'s rule (a key that belongs to another host is not sent here),
    for one provider: the key in effect was given for this entry (typed for it, or set in
    ``.env`` under a name no other entry reads), or the owner selected this provider, and
    no other profile's base URL claims the key (``_key_for_elsewhere`` for a native one)."""
    from agents.core.llm import provider_probe
    from agents.core.llm.hermes_profiles import is_adopted_profile
    from agents.core.llm.providers import get_profile

    profile = get_profile(entry.name)
    selected = provider_probe._selected_compatible()
    if not key["own"] and selected != entry.name:
        return False
    if is_adopted_profile(profile):
        return True     # its own key (above); the adopted half of the rule is that sharing
    return not provider_probe._key_for_elsewhere(profile, None, selected)


async def _test_search(entry) -> dict:
    from agents.core.plugins import web_providers
    from agents.core.plugins.websearch import WebSearchPlugin

    provider = web_providers.get_search_provider(entry.name)
    if provider is None:
        return {"ok": False, "verdict": "unavailable", "message": "This search service is not loaded in this hub."}
    orch = get_orch()
    plugin = (getattr(orch, "plugins", {}) or {}).get("websearch") if orch else None
    if not isinstance(plugin, WebSearchPlugin):
        from agents.core.env_config import env_str

        plugin = WebSearchPlugin(tavily_api_key=env_str("TAVILY_API_KEY"), backend=entry.name, rescue=False)
    if not web_providers._configured(provider, plugin._view()):
        return {"ok": False, "verdict": "not_configured", "message": "No key is set yet."}
    try:
        # That backend only, through the plugin's ``websearch`` egress client (manifest
        # allowlist, SSRF pinning, kernel egress hook, ledger); no rescue to another.
        rows = await plugin._ask(provider, TEST_QUERY, 1)
    except web_providers.PolicyBlock:
        return {"ok": False, "verdict": "policy_blocked", "message": _SEARCH_SAYS["policy_blocked"]}
    except web_providers.ProviderFailure as exc:
        reason = str(exc) or "provider_failed"
        if reason in ("http_401", "http_403"):
            message = "The search service rejected the key. Check that it was copied whole and is still valid."
        elif reason == "http_429":
            message = "The search service is limiting requests right now. Try again in a minute."
        elif reason == "dns_failed":
            message = "Nerva could not reach the search service (DNS)."
        else:
            message = _SEARCH_SAYS.get(reason, "The search service failed to answer.")
        return {"ok": False, "verdict": "provider_failed", "message": message}
    if not rows:
        return {"ok": True, "verdict": "empty", "message": "The service answered, with no results for the test query."}
    return {"ok": True, "verdict": "ok", "message": f"The search service answered ({len(rows)} result)."}


async def _test_video(entry) -> dict:
    """No request: any video request is billed, so only the key's presence is checked."""
    from agents.core import integrations_catalog

    key = integrations_catalog._key_state(entry)
    if not key["set"]:
        return {"ok": False, "verdict": "not_configured", "message": "No key is set yet."}
    return {"ok": True, "verdict": "not_probed",
            "message": "The key is set. Nerva sends nothing to test it: every video request is billed, "
                       "so the first video's approval card is the test."}


async def _test_key_only(entry) -> dict:
    """An image or voice service: the provider doctor's own request, which bills nothing."""
    from agents.core import integrations_catalog
    from agents.core.llm import provider_report

    if not integrations_catalog._key_state(entry)["set"]:
        return {"ok": False, "verdict": "not_configured", "message": "No key is set yet."}
    row = await (provider_report._codex_row() if entry.name == "codex" else
                 provider_report._service_row(entry.kind, entry.name, entry.display_name, entry.keys[0]))
    said = row["message"][:1].upper() + row["message"][1:]
    return {"ok": bool(row["working"]), "verdict": row["verdict"], "status_code": row["status_code"],
            "message": f"{said}." + (f" Next: {row['action']}." if row["action"] else "")}


class TestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    #: H377: also look for this model in the provider's own list.
    model: StrictStr = Field("", max_length=256)


@router.post("/api/admin/integrations/{entry_id}/models", dependencies=WRITE_GUARDS)
async def integration_models(entry_id: str = Path(pattern=ENTRY_PATTERN)):
    """H377: the models this provider says it has now, each with its price and capabilities. The
    owner asks for it: it is one free read, with the key given for this provider."""
    from agents.core import integrations_catalog
    from agents.core.llm import model_facts, provider_models

    entry = _entry(entry_id)
    if entry is None or entry.kind != integrations_catalog.KIND_MODEL:
        return _not_found()
    key = integrations_catalog._key_state(entry)
    if key["set"] and entry.name != "openrouter" and not _may_probe(entry, key):
        return nocache_json({"error": "shared_key", "detail": f"the key in effect ({key['name']}) was not given for "
                             f"{entry.display_name}, so it is not sent there"}, status_code=409)
    got = await provider_models.listing(entry.name)
    if got.problem:
        return nocache_json({"error": "models_unavailable", "detail": f"{entry.display_name}'s list was not read: "
                             f"{got.problem}"}, status_code=409)
    # Only what can be chosen is offered: some adapters send a fixed set of models.
    fixed = None if model_facts.takes_any(entry.name) else set(model_facts.offered(entry.name))
    names = [name for name in got.rows if fixed is None or name in fixed]
    return nocache_json({"models": await asyncio.to_thread(model_facts.rows, entry.name, names, got.rows),
                         "complete": got.complete, "read_at": got.at})


@router.post("/api/admin/integrations/{entry_id}/test", dependencies=WRITE_GUARDS)
async def integration_test(body: TestBody | None = None, entry_id: str = Path(pattern=ENTRY_PATTERN)):
    from agents.core import integrations_catalog

    entry = _entry(entry_id)
    if entry is None:
        return _not_found()
    try:
        result = await (_test_model(entry, body.model.strip() if body else "") if entry.kind == integrations_catalog.KIND_MODEL
                        else _test_video(entry) if entry.kind == integrations_catalog.KIND_VIDEO
                        else _test_key_only(entry) if entry.kind in (integrations_catalog.KIND_IMAGE,
                                                                     integrations_catalog.KIND_VOICE)
                        else _test_search(entry))
    except Exception as exc:  # noqa: BLE001 — a test failure is a result, never a 500
        logger.warning("integration test for %s failed (type=%s)", entry_id, type(exc).__name__)
        result = {"ok": False, "verdict": "error", "message": "The test could not run."}
    result["at"] = time.time()
    if result.get("verdict") != "not_configured":
        integrations_catalog.LAST_TEST[entry_id] = dict(result)
    return nocache_json({"test": result, "integration": _row(entry_id)})


# ── choose it ────────────────────────────────────────────────────────────────────

async def _use_search(entry, body: UseBody):
    from agents.core import integration_keys, integrations_catalog

    refused = await _managed_env(integrations_catalog.WEB_BACKEND)     # G1
    if refused is not None:
        return refused
    if integration_keys.env_owned(integrations_catalog.WEB_BACKEND):
        return _env_managed(integrations_catalog.WEB_BACKEND)
    if not integrations_catalog._key_state(entry)["set"]:
        return nocache_json({"error": "no_key", "detail": f"set a key for {entry.display_name} first"},
                            status_code=409)
    guards = integrations_catalog.search_guards(entry)
    given = {"acknowledge_training": body.acknowledge_training is True,
             "confirm_expensive": body.confirm_expensive is True}
    missing = sorted({g["needs"] for g in guards if not given[g["needs"]]})
    if missing:
        return nocache_json({"error": "selection_guard", "detail": "; ".join(g["message"] for g in guards),
                             "needs": missing, "guards": guards}, status_code=409)
    if guards:
        try:
            await _audit(f"consent (integrations): {integrations_catalog.WEB_BACKEND} → {entry.name}, knowing "
                         f"the service's data handling is unverified and it has no known price ({entry.host})",
                         "search_backend_consent", required=True)
        except Exception:
            return nocache_json({"error": "consent_not_recorded",
                                 "detail": "the acknowledgement could not be written to the audit log; "
                                           "nothing was changed"}, status_code=503)
    try:
        await asyncio.to_thread(integration_keys.set_choice, integrations_catalog.WEB_BACKEND, entry.name)
    except integration_keys.EnvManaged:
        return _env_managed(integrations_catalog.WEB_BACKEND)
    except ManagedRefused as exc:                 # G1
        return await _managed_refused(exc)
    if not guards:
        await _audit(f"integrations: {integrations_catalog.WEB_BACKEND} → {entry.name}", "search_backend_chosen")
    return nocache_json({"ok": True, "applied": "now", "integration": _row(entry.id)})


async def _use_model(entry, body: UseBody):
    from . import admin

    model = body.model.strip() or entry.extra["default_model"]
    if not model:
        return nocache_json({"error": "model_required", "detail": "name the model to use"}, status_code=422)
    refused = admin._other_name(entry.name, model)
    if refused is not None:
        return refused
    # Gemini and Anthropic answer as soon as their key is set: here only their model is chosen (H377).
    values = admin._builtin_values(entry.name, model)
    from agents.core.settings_db import validate_category

    if problems := validate_category("llm", values):
        return nocache_json({"error": "model_refused", "detail": f"This cannot be chosen. {problems[0]}"},
                            status_code=422)
    changes = {"llm": values}
    from agents.core.managed_scope import ManagedRefused, check_setting_write

    try:                                          # G1: a pinned provider/model is refused first
        for key, value in values.items():
            check_setting_write("llm", key, value)
    except ManagedRefused as exc:
        return await _managed_refused(exc)
    try:
        pair_state = await admin._pair_snapshot(changes)
    except Exception as exc:
        return admin._selection_write_refusal(exc)
    # The same guards, consent rows and refusals as the settings write: this card only
    # collects the acknowledgements; the hub decides.
    guarded = await admin._guard_selection(changes, confirm_expensive=body.confirm_expensive,
                                           acknowledge_training=body.acknowledge_training,
                                           surface="integrations", pair_state=pair_state)
    if isinstance(guarded, JSONResponse):
        return guarded
    from agents.core.settings_db import put_category

    try:
        updated, skipped = await admin._drain_settings_write(
            put_category, "llm", values, expected_pair_revision=pair_state[0] if pair_state else None)
    except Exception as exc:
        if admin._is_managed_refusal(exc):
            return await _managed_refused(exc)
        return admin._selection_write_refusal(exc)
    from agents.core.settings_db import managed_setting_names

    pinned = set(managed_setting_names("llm"))      # G1: the pinned values themselves are in force
    skipped = [key for key in skipped if f"llm.{key}" not in pinned]
    if skipped:
        return nocache_json({"error": "not_stored", "skipped": skipped}, status_code=409)
    await admin._audit_settings_change("llm", list(values), values)
    applied = "now"
    try:
        await _redetect_router()
    except Exception:  # noqa: BLE001
        logger.warning("router re-detect after choosing a provider failed", exc_info=False)
        applied = "next use"
    return nocache_json({"ok": True, "applied": applied, "model": model,
                         "guards": [f.as_dict() for f in guarded], "integration": _row(entry.id)})


@router.post("/api/admin/integrations/{entry_id}/use", dependencies=WRITE_GUARDS)
async def integration_use(body: UseBody, entry_id: str = Path(pattern=ENTRY_PATTERN)):
    from agents.core import integrations_catalog

    entry = _entry(entry_id)
    if entry is None:
        return _not_found()
    if entry.kind == integrations_catalog.KIND_SEARCH:
        return await _use_search(entry, body)
    if entry.kind == integrations_catalog.KIND_VIDEO:
        return await _use_video(entry, body)
    if entry.kind in (integrations_catalog.KIND_IMAGE, integrations_catalog.KIND_VOICE):
        return nocache_json({"error": "not_selectable", "detail": entry.extra["used"]}, status_code=409)
    return await _use_model(entry, body)


async def _use_video(entry, body: UseBody):
    from agents.core import integration_keys, integrations_catalog

    refused = await _managed_env(integrations_catalog.VIDEO_CHOICE)     # G1
    if refused is not None:
        return refused
    if integration_keys.env_owned(integrations_catalog.VIDEO_CHOICE):
        return _env_managed(integrations_catalog.VIDEO_CHOICE)
    if not integrations_catalog._key_state(entry)["set"]:
        return nocache_json({"error": "no_key", "detail": f"set a key for {entry.display_name} first"},
                            status_code=409)
    guards = integrations_catalog.video_guards(entry)
    given = {"acknowledge_training": body.acknowledge_training is True,
             "confirm_expensive": body.confirm_expensive is True}
    missing = sorted({g["needs"] for g in guards if not given[g["needs"]]})
    if missing:
        return nocache_json({"error": "selection_guard", "detail": "; ".join(g["message"] for g in guards),
                             "needs": missing, "guards": guards}, status_code=409)
    try:
        await _audit(f"consent (integrations): {integrations_catalog.VIDEO_CHOICE} → {entry.name}, knowing the "
                     f"provider's data handling is unverified and each video is billed ({entry.host})",
                     "video_provider_consent", required=True)
    except Exception:
        return nocache_json({"error": "consent_not_recorded",
                             "detail": "the acknowledgement could not be written to the audit log; "
                                       "nothing was changed"}, status_code=503)
    try:
        await asyncio.to_thread(integration_keys.set_choice, integrations_catalog.VIDEO_CHOICE, entry.name)
    except integration_keys.EnvManaged:
        return _env_managed(integrations_catalog.VIDEO_CHOICE)
    except ManagedRefused as exc:                 # G1
        return await _managed_refused(exc)
    return nocache_json({"ok": True, "applied": "now", "integration": _row(entry.id)})


@router.delete("/api/admin/integrations/video-choice", dependencies=WRITE_GUARDS)
async def integration_video_off():
    """Turn video generation off: no provider is chosen any more."""
    from agents.core import integration_keys, integrations_catalog

    refused = await _managed_env(integrations_catalog.VIDEO_CHOICE)     # G1
    if refused is not None:
        return refused
    try:
        await asyncio.to_thread(integration_keys.set_choice, integrations_catalog.VIDEO_CHOICE, "")
    except integration_keys.EnvManaged:
        return _env_managed(integrations_catalog.VIDEO_CHOICE)
    except ManagedRefused as exc:                 # G1
        return await _managed_refused(exc)
    await _audit(f"integrations: {integrations_catalog.VIDEO_CHOICE} → off", "video_provider_chosen")
    return nocache_json({"ok": True, "applied": "now"})


@router.delete("/api/admin/integrations/search-choice", dependencies=WRITE_GUARDS)
async def integration_search_auto():
    from agents.core import integration_keys, integrations_catalog

    refused = await _managed_env(integrations_catalog.WEB_BACKEND)     # G1
    if refused is not None:
        return refused
    try:
        await asyncio.to_thread(integration_keys.set_choice, integrations_catalog.WEB_BACKEND, "")
    except integration_keys.EnvManaged:
        return _env_managed(integrations_catalog.WEB_BACKEND)
    except ManagedRefused as exc:                 # G1
        return await _managed_refused(exc)
    await _audit(f"integrations: {integrations_catalog.WEB_BACKEND} → auto", "search_backend_chosen")
    return nocache_json({"ok": True, "applied": "now"})
