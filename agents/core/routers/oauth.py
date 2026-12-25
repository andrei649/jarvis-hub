"""OAuth / Oracle-bridge / trust-indicator endpoints — extracted from web.py (CLN-3).

One router for three small, related governance-edge surfaces:

* `/api/oauth/*` — third-party OAuth connect/callback/refresh for Gmail, Google
  Calendar and Spotify (PKCE + encrypted token at rest live in
  `agents.core.plugins.oauth`).
* `/api/oracle/*` — the Oracle bridge: Claude-session status, sync, and
  conflict detection/resolution (read off `orch.oracle_bridge`).
* `/api/trust/status` — the H12.10 trust indicator (mic state + strict-local).

`OAUTH_SERVICES` + the `agents.core.plugins.oauth` symbols are used only by the OAuth
routes, so they move here verbatim (and `init_from_env()` runs at this module's
import, exactly as it did in web.py's body). The `_trust_status` / `_env_truthy`
helpers were used only by the trust route in web.py (grep-confirmed), so they
move here too; `tests/test_trust_api.py` is repointed to import them from this
router. The Oracle handlers reach state only through `get_orch()`, so no web-owned
singleton remains.
"""

import asyncio
import html
import logging

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agents.core.app_state import get_orch
from agents.core.env_config import env_flag, env_str, truthy as _env_truthy
from agents.core.routers._deps import admin_guard, audit_door, user_guard
from agents.core.routers.integrations_setup import WRITE_GUARDS, _audit
from agents.core.web_helpers import nocache_json

# The plugin manager's own copy of the module (H273): it re-reads the client ids after the
# .env files are loaded, so the ids in .env reach these routes (a `core.` import was a
# second module object, initialised once at import, before any load).
from agents.core.plugins.oauth import (
    init_from_env, get_google_auth_url, get_spotify_auth_url,
    exchange_google_code, exchange_spotify_code,
    refresh_google_token, refresh_spotify_token, load_token,
    verify_state, clear_not_authenticated, forget_token, google_grants, has_token, revoke_google,
)

init_from_env()

logger = logging.getLogger("jarvis.oauth")

__all__ = ["_env_truthy"]

OAUTH_SERVICES = {
    "gmail": {"label": "Gmail", "url": lambda: get_google_auth_url("gmail")},
    "calendar": {"label": "Google Calendar", "url": lambda: get_google_auth_url("calendar")},
    "spotify": {"label": "Spotify", "url": get_spotify_auth_url},
}

def forget_auth_urls() -> None:
    """The owner's app changed (H158): an address made for the old one is not offered again."""
    _cached_auth_urls.clear()


_CLIENT_IDS = {"google": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
               "spotify": ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET")}


def _needs(sid: str) -> list[str]:
    """The settings of the owner's own app that a sign-in to *sid* still waits for."""
    return [name for name in _CLIENT_IDS["spotify" if sid == "spotify" else "google"] if not env_str(name)]


def _set_first(needs: list[str]) -> str:
    return f"Set {' and '.join(needs)} on the hub first"


router = APIRouter(tags=["oauth"])

# Cache the minted auth URL per unconnected service so polling /api/oauth/status
# doesn't mint a fresh PKCE state+verifier (into never-pruned module dicts) on
# every request. The callback pops the entry once the flow completes.
_cached_auth_urls: dict[str, str] = {}


@router.get("/api/oauth/status")
async def oauth_status():
    result = {}
    for sid, info in OAUTH_SERVICES.items():
        # Google tokens (gmail/calendar) are persisted under the "google"
        # service name; the old ternary was a no-op that looked them up under
        # gmail/calendar, so status was always "connected: false".
        stored = "google" if sid != "spotify" else "spotify"
        token = load_token(stored)
        signed_in = token is not None and bool(token.get("access_token")) and not token.get("_unreadable")
        # One Google sign-in is stored for both services; each is connected only with its own
        # permission (H158: one stored before, or with a box left unticked, may lack it).
        connected = signed_in and (stored != "google" or google_grants(token, sid))
        needs = _needs(sid)
        if connected or needs:         # without the owner's app the provider's page only shows an error
            auth_url = None
        else:
            auth_url = _cached_auth_urls.get(sid)
            if auth_url is None:
                auth_url = info["url"]()
                _cached_auth_urls[sid] = auth_url
        result[sid] = {
            "connected": connected,
            "configured": not needs,       # H158: the owner's own app at the provider
            "needs": needs,
            # A sign-in is stored and cannot be read (a damaged file, a changed key).
            "damaged": not signed_in and has_token(stored),
            "missing_permission": signed_in and not connected,
            "label": info["label"],
            "auth_url": auth_url,
        }
    return result


class OAuthCodeBody(BaseModel):
    code: str
    state: str = ""


def _adopt(service: str, data: dict) -> dict:
    """The running plugins use the new sign-in now, each as far as its permission goes;
    ``{"connected": [...], "missing": [...]}`` in the owner's words."""
    stored = "spotify" if service == "spotify" else "google"
    covers, plugins, _variables = _SIGN_INS[stored]
    live, said = getattr(get_orch(), "plugins", None) or {}, {"connected": [], "missing": []}
    for name, plugin_name in zip(covers, plugins, strict=True):
        granted = stored != "google" or google_grants(data, name)
        said["connected" if granted else "missing"].append(OAUTH_SERVICES[name]["label"])
        # An address made for the sign-in that just ended is not offered again.
        _cached_auth_urls.pop(name, None)
        if granted:
            clear_not_authenticated(OAUTH_SERVICES[name]["label"])
        plugin = live.get(plugin_name)
        for attr in ("access_token", "refresh_token"):
            if hasattr(plugin, attr):
                setattr(plugin, attr, data.get(attr, "") if granted else "")
    return said


async def _complete(request: Request, code: str, state: str):
    """Exchange a provider's authorization code; (ok, service or error, has_refresh, granted)."""
    service_id = verify_state(state)
    if service_id is None:
        audit_door(request, "oauth", ok=False, supplied=bool(state))   # H512
        return False, "Invalid or expired state", False, {}
    # The address holds a state that is spent now, whatever the exchange says: the next
    # status poll makes a new one, so a failed sign-in can be tried again.
    _cached_auth_urls.pop(service_id.removeprefix("google:"), None)
    try:
        if service_id.startswith("google:"):
            service = service_id.split(":")[1]
            result = await exchange_google_code(code, state)
        elif service_id == "spotify":
            service = "spotify"
            result = await exchange_spotify_code(code, state)
        else:
            return False, f"Unknown service: {service_id}", False, {}
    except Exception as exc:  # noqa: BLE001 - a provider that cannot be asked is a failed sign-in, not a fault
        logger.warning("%s could not be asked to finish the sign-in (type=%s)", service, type(exc).__name__)
        result = None
    if not result:
        return False, "Token exchange failed", False, {}
    # What was stored, not what the exchange returned: saving encrypts that one in place.
    stored = await asyncio.to_thread(load_token, "spotify" if service == "spotify" else "google")
    return True, service, "refresh_token" in result, _adopt(service, stored or {})


@router.post("/api/oauth/callback")
async def oauth_callback(body: OAuthCodeBody, request: Request):
    ok, detail, has_refresh, granted = await _complete(request, body.code, body.state)
    if ok:
        return {"ok": True, "service": detail, "has_refresh": has_refresh, **granted}
    return JSONResponse({"ok": False, "error": detail}, status_code=400)


_CALLBACK_PAGE = ("<!doctype html><meta charset=\"utf-8\"><title>Nerva</title>"
                  "<body style=\"font-family:sans-serif;padding:2rem\"><p>{}</p></body>")


@router.get("/api/oauth/callback", response_class=HTMLResponse)
async def oauth_callback_redirect(request: Request, code: str = "", state: str = "", error: str = ""):
    """The provider's redirect lands here as a GET (REDIRECT_URI): the same
    state-gated exchange as the POST, answered with a page the owner can close."""
    if error or not code:
        return HTMLResponse(_CALLBACK_PAGE.format("Sign-in was not completed. You can close this tab."),
                            status_code=400)
    ok, detail, _, granted = await _complete(request, code, state)
    if ok:
        on, off = (" and ".join(granted[part]) for part in ("connected", "missing"))
        said = f"{on} {'are' if len(granted['connected']) > 1 else 'is'} connected." if on else ""
        if off:
            said = (f"{said} Google gave no permission for {off}: to use it, connect again in Nerva and "
                    "leave every box ticked.").strip()
        return HTMLResponse(_CALLBACK_PAGE.format(f"{html.escape(said)} You can close this tab."))
    return HTMLResponse(_CALLBACK_PAGE.format(f"Sign-in failed: {html.escape(detail)}."), status_code=400)


@router.get("/api/oauth/mcp/callback", response_class=HTMLResponse)
async def mcp_oauth_callback(request: Request, code: str = "", state: str = "", error: str = "",
                             iss: str | None = None):
    """G9 / H550, H692 — where the browser returns after signing in to an MCP server.

    No admin token rides a browser redirect, so the owner is recognised by the binding the
    start set as an HttpOnly cookie on this path (``SameSite=Lax``: sent on this top-level
    return, not on a cross-site sub-request). State and binding are checked in constant time,
    once, before anything is redeemed. The page never redirects: it says what happened."""
    from agents.core.mcp import oauth_client
    from agents.core.routers.mcp import _cookie_name, audit_state_refusal, signed_in

    state = (state or "")[:200]
    cookie = _cookie_name(state) if state else ""
    binding = request.cookies.get(cookie, "") if cookie else ""
    if not state:
        return HTMLResponse(_CALLBACK_PAGE.format("Sign-in was not completed. You can close this tab."),
                            status_code=400)
    try:
        result = await oauth_client.complete(state, (code or "")[:4096], binding, error=error or None,
                                             iss=iss[:2048] if iss is not None else None)
    except oauth_client.OAuthError as exc:
        audit_state_refusal(request, exc)
        page = {
            "binding_mismatch": "This sign-in was not started from this browser. Finish it from the "
                                "Nerva window that started it (paste the address there), or start again.",
            "authorization_denied": "Sign-in was not approved. You can close this tab.",
        }.get(exc.reason, f"Sign-in failed: {exc.message}.")
        response = HTMLResponse(_CALLBACK_PAGE.format(html.escape(page)), status_code=exc.status)
    else:
        signed_in(get_orch(), result, via="hub")
        # FP: the only dynamic value (the server name) is html.escape()d; the rule does not
        # recognise the stdlib escaper as a sanitizer (it expects Django's).
        # nosemgrep: python.django.security.injection.raw-html-format.raw-html-format
        response = HTMLResponse(_CALLBACK_PAGE.format(
            f"Signed in to {html.escape(result['server'])}. Return to Nerva and press connect. "
            "You can close this tab."))
    if cookie:
        response.delete_cookie(cookie, path=oauth_client.HUB_CALLBACK_PATH)
    return response


@router.get("/api/oauth/auth-url")
async def oauth_auth_url(service: str = ""):
    info = OAUTH_SERVICES.get(service)
    if not info:
        return JSONResponse({"error": f"Unknown service: {service}"}, status_code=404)
    needs = _needs(service)
    if needs:
        return JSONResponse({"error": _set_first(needs), "needs": needs}, status_code=409)
    return {"url": info["url"]()}


@router.post("/api/oauth/refresh", dependencies=[Depends(admin_guard)])
async def oauth_refresh(service: str = ""):
    if service not in OAUTH_SERVICES:
        return JSONResponse({"error": f"Unknown service: {service}"}, status_code=404)
    needs = _needs(service)
    if needs:
        return {"ok": False, "service": service, "error": _set_first(needs)}
    renew, provider = (refresh_spotify_token, "Spotify") if service == "spotify" else (refresh_google_token, "Google")
    try:
        token = await renew()
    except Exception as exc:  # noqa: BLE001 - said to the owner; the stored sign-in is as it was
        logger.warning("%s could not be asked to renew the sign-in (type=%s)", provider, type(exc).__name__)
        return {"ok": False, "service": service, "error": f"{provider} could not be asked; try again in a moment"}
    if token is None:           # refused, or the provider is busy: a good sign-in is not thrown away for that
        return {"ok": False, "service": service,
                "error": f"{provider} did not renew the sign-in. Try again in a moment; if it stays so, "
                         "disconnect, then connect again"}
    return {"ok": True, "service": service}


#: What a disconnect ends, per stored sign-in: the services it covers, the live plugins that
#: hold a copy, and the variables a sign-in can also come from (they win again at a restart).
_SIGN_INS = {
    "google": (("gmail", "calendar"), ("gmail", "google-calendar"), ("GMAIL_ACCESS_TOKEN", "GOOGLE_CALENDAR_TOKEN")),
    "spotify": (("spotify",), ("spotify",), ("SPOTIFY_ACCESS_TOKEN", "SPOTIFY_REFRESH_TOKEN")),
}


@router.post("/api/oauth/{service}/disconnect", dependencies=WRITE_GUARDS)
async def oauth_disconnect(service: str = Path(pattern=r"^(gmail|calendar|spotify)$")):
    """H158 — sign out of an account: the stored sign-in (a damaged one too) and the copies the
    running plugins hold are dropped first, then Google is asked to end it on its side (Spotify has no such
    request; the owner removes the app on Spotify's own page). Gmail and Google Calendar are
    one Google sign-in, so ending one ends both, and the answer names them."""
    stored = "spotify" if service == "spotify" else "google"
    covers, plugins, variables = _SIGN_INS[stored]
    data = await asyncio.to_thread(load_token, stored)
    had = await asyncio.to_thread(forget_token, stored)
    live = getattr(get_orch(), "plugins", None) or {}
    for name in plugins:
        plugin = live.get(name)
        for attr in ("access_token", "refresh_token"):
            if getattr(plugin, attr, None):
                setattr(plugin, attr, "")
    for name in covers:
        _cached_auth_urls.pop(name, None)
        clear_not_authenticated(OAUTH_SERVICES[name]["label"])      # the name the plugins report
    readable = bool(data) and not data.get("_unreadable")
    revoked = await revoke_google(data) if had and readable and stored == "google" else False
    await _audit(f"account sign-in removed: {', '.join(covers)} (ended at the provider: {revoked})",
                 "account_disconnected")
    return nocache_json({"ok": True, "was_connected": had, "services": list(covers),
                         "ended_at_provider": revoked,
                         "env_still_set": [name for name in variables if env_str(name)]})


# Nous accounts are owned by Nerva; provider credentials never cross these APIs.
_NOUS_PROFILE = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"


class NousProfileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: str = Field(default="default", strict=True, pattern=_NOUS_PROFILE)


class NousPollBody(NousProfileBody):
    login_id: str = Field(strict=True, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


def _nous_service():
    from agents.core.llm.nous_auth import NousAuthService
    return NousAuthService()


async def _nous_call(method, *args):
    try:
        result = await asyncio.to_thread(lambda: getattr(_nous_service(), method)(*args))
        return nocache_json(result)
    except Exception as exc:
        from agents.core.llm.nous_auth import NousAuthError
        reason = exc.reason if isinstance(exc, NousAuthError) else "nous_auth_unavailable"
        message = {
            "client_id_required": "Set JARVIS_NOUS_CLIENT_ID on the hub, or enter the client id on the "
                                  "Integrations page, before signing in",
            "reauth_required": "Sign in to Nous again",
            "authorization_denied": "Nous authorization was denied",
            "login_not_found": "This Nous login is no longer active; start login again",
        }.get(reason, "Nous account operation unavailable")
        return nocache_json({"ok": False, "error": message, "reason": reason}, status_code=503)


@router.get("/api/oauth/nous/status", dependencies=[Depends(admin_guard)])
async def nous_status(profile: str = Query(default="default", pattern=_NOUS_PROFILE)):
    return await _nous_call("status", profile)


@router.post("/api/oauth/nous/login", dependencies=[Depends(admin_guard)])
async def nous_login(body: NousProfileBody):
    return await _nous_call("start_login", body.profile)


@router.post("/api/oauth/nous/poll", dependencies=[Depends(admin_guard)])
async def nous_poll(body: NousPollBody):
    return await _nous_call("poll_login", body.profile, body.login_id)


@router.post("/api/oauth/nous/logout", dependencies=[Depends(admin_guard)])
async def nous_logout(body: NousProfileBody):
    from agents.core import portal_uses
    from agents.core.llm import nous_portal

    try:
        for_chat = body.profile == nous_portal.ACCOUNT and (await asyncio.to_thread(nous_portal.status))["allowed"]
    except nous_portal.PortalError:
        for_chat = False
    if for_chat:                    # H385: the same sign-in answers chats, so signing out withdraws all of it
        try:
            ended = await portal_uses.withdraw(get_orch())
        except nous_portal.PortalError as exc:
            return nocache_json({"ok": False, "error": str(exc), "reason": exc.reason}, status_code=exc.status)
        return nocache_json({"profile": body.profile, "authenticated": False, "usable": False,
                             "has_refresh_token": False, "withdrawn": ended})  # nosec B105 - a flag, not a credential
    return await _nous_call("logout", body.profile)


# ── Oracle Bridge endpoints ──────────────────────────────────────
# These expose Claude session tracking, conflict detection, and
# OpenCode integration via the Oracle agent.


@router.get("/api/oracle/status", dependencies=[Depends(user_guard)])
async def oracle_status():
    orch = get_orch()
    bridge = getattr(orch, "oracle_bridge", None)
    if not bridge:
        return JSONResponse({"ok": False, "error": "Oracle bridge not available"}, status_code=503)
    return nocache_json(bridge.status())


@router.post("/api/oracle/sync", dependencies=[Depends(admin_guard)])
async def oracle_sync():
    orch = get_orch()
    bridge = getattr(orch, "oracle_bridge", None)
    if not bridge:
        return JSONResponse({"ok": False, "error": "Oracle bridge not available"}, status_code=503)
    result = await bridge.sync_now()
    return nocache_json(result)


@router.get("/api/oracle/conflicts", dependencies=[Depends(user_guard)])
async def oracle_conflicts():
    orch = get_orch()
    bridge = getattr(orch, "oracle_bridge", None)
    if not bridge:
        return JSONResponse({"ok": False, "error": "Oracle bridge not available"}, status_code=503)
    conflicts = await bridge.check_conflicts()
    return nocache_json({"conflicts": conflicts})


@router.post("/api/oracle/conflicts/resolve", dependencies=[Depends(admin_guard)])
async def oracle_resolve_conflicts():
    orch = get_orch()
    bridge = getattr(orch, "oracle_bridge", None)
    if not bridge:
        return JSONResponse({"ok": False, "error": "Oracle bridge not available"}, status_code=503)
    # PNL-119: "clear resolved" keeps the UNRESOLVED conflicts. The filter used
    # to be inverted — it discarded every open conflict and kept the resolved.
    bridge.conflicts = [c for c in bridge.conflicts if not c.resolved]
    return nocache_json({"ok": True})


# ── Trust indicator (H12.10): hardware-mute / strict-local ───────


def _trust_status() -> dict:
    """Compute the two visible, auditable trust states for the HUD.

    - ``mic``: "off" when the (software/hardware) mic is muted, else "on".
      Driven by ``JARVIS_MIC_MUTED`` so a physical mute switch / kiosk wrapper
      can flip it without touching code (inspired by Voice PE's physical mute).
    - ``strict_local``: True when no cloud backend is reachable AND no agent can
      escape to the cloud — i.e. nothing leaves the machine. Derived from the
      live router (``_cloud_available`` / ``_claude_available``) so the signal
      reflects reality, with an explicit ``JARVIS_STRICT_LOCAL`` override that
      can only *tighten* (never loosen) the guarantee.
    """
    orch = get_orch()
    mic_muted = env_flag("JARVIS_MIC_MUTED")

    cloud_available = False
    claude_available = False
    router_ = getattr(orch, "llm_router", None) if orch else None
    if router_ is not None:
        cloud_available = bool(getattr(router_, "_cloud_available", False))
        claude_available = bool(getattr(router_, "_claude_available", False))

    # Strict-local when no cloud path exists at all; env flag can force it on.
    # Single unconditional assignment (De Morgan of `not (cloud or claude)`)
    # so the value is provably initialized before use.
    strict_local = (not cloud_available and not claude_available) or env_flag("JARVIS_STRICT_LOCAL")

    return {
        "mic": "off" if mic_muted else "on",
        "strict_local": strict_local,
        # Auditable detail: why strict_local is (or isn't) set.
        "cloud_available": cloud_available,
        "claude_available": claude_available,
    }


@router.get("/api/trust/status")
async def trust_status():
    """Visible, auditable trust signal for the HUD: mic state + strict-local."""
    return nocache_json(_trust_status())
