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

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agents.core.app_state import get_orch
from agents.core.env_config import env_flag, truthy as _env_truthy
from agents.core.routers._deps import admin_guard, audit_door, user_guard
from agents.core.web_helpers import nocache_json

# The plugin manager's own copy of the module (H273): it re-reads the client ids after the
# .env files are loaded, so the ids in .env reach these routes (a `core.` import was a
# second module object, initialised once at import, before any load).
from agents.core.plugins.oauth import (
    init_from_env, get_google_auth_url, get_spotify_auth_url,
    exchange_google_code, exchange_spotify_code,
    refresh_google_token, refresh_spotify_token, load_token,
    verify_state,
)

init_from_env()

__all__ = ["_env_truthy"]

OAUTH_SERVICES = {
    "gmail": {"label": "Gmail", "url": lambda: get_google_auth_url("gmail")},
    "calendar": {"label": "Google Calendar", "url": lambda: get_google_auth_url("calendar")},
    "spotify": {"label": "Spotify", "url": get_spotify_auth_url},
}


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
        token = load_token("google" if sid != "spotify" else "spotify")
        connected = token is not None and bool(token.get("access_token"))
        if connected:
            auth_url = None
        else:
            auth_url = _cached_auth_urls.get(sid)
            if auth_url is None:
                auth_url = info["url"]()
                _cached_auth_urls[sid] = auth_url
        result[sid] = {
            "connected": connected,
            "label": info["label"],
            "auth_url": auth_url,
        }
    return result


class OAuthCodeBody(BaseModel):
    code: str
    state: str = ""


async def _complete(request: Request, code: str, state: str):
    """Exchange a provider's authorization code; (ok, service or error, has_refresh)."""
    service_id = verify_state(state)
    if service_id is None:
        audit_door(request, "oauth", ok=False, supplied=bool(state))   # H512
        return False, "Invalid or expired state", False
    if service_id.startswith("google:"):
        service = service_id.split(":")[1]
        result = await exchange_google_code(code, state)
    elif service_id == "spotify":
        service = "spotify"
        result = await exchange_spotify_code(code, state)
    else:
        return False, f"Unknown service: {service_id}", False
    if not result:
        return False, "Token exchange failed", False
    # Flow completed — drop the cached auth URL so the next status poll
    # mints a fresh state if the service ever disconnects again.
    _cached_auth_urls.pop(service, None)
    return True, service, "refresh_token" in result


@router.post("/api/oauth/callback")
async def oauth_callback(body: OAuthCodeBody, request: Request):
    ok, detail, has_refresh = await _complete(request, body.code, body.state)
    if ok:
        return {"ok": True, "service": detail, "has_refresh": has_refresh}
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
    ok, detail, _ = await _complete(request, code, state)
    if ok:
        return HTMLResponse(_CALLBACK_PAGE.format(f"{html.escape(detail)} is connected. You can close this tab."))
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
    return {"url": info["url"]()}


@router.post("/api/oauth/refresh", dependencies=[Depends(admin_guard)])
async def oauth_refresh(service: str = ""):
    if service == "spotify":
        token = await refresh_spotify_token()
    elif service in ("gmail", "calendar"):
        token = await refresh_google_token()
    else:
        return JSONResponse({"error": f"Unknown service: {service}"}, status_code=404)
    return {"ok": token is not None, "service": service}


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
            "client_id_required": "Set JARVIS_NOUS_CLIENT_ID on the hub before signing in",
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
