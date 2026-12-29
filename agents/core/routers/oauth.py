"""OAuth / Oracle-bridge / trust-indicator endpoints — extracted from web.py (CLN-3).

One router for three small, related governance-edge surfaces:

* `/api/oauth/*` — third-party OAuth connect/callback/refresh/disconnect for Gmail,
  Google Calendar and Spotify (PKCE + encrypted token at rest live in
  `agents.core.plugins.oauth`). Only the owner begins a sign-in (H188). The browser that
  opens its address gets an HttpOnly cookie, and only that browser can finish it; a client
  that cannot be sent back here (`nerva accounts connect` on another computer, a pasted
  address) finishes it with the `binding` the start gave it.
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
import hashlib
import hmac
import html
import ipaddress
import logging

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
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
    CALLBACK_PATH, FLOW_TTL, START_PATH, Flow, SignInRefused, begin, connection_state, ended_flow, flow_to_open,
    init_from_env, exchange_google_code, exchange_spotify_code, record, redeem, sign_in_progress, stored_as,
    refresh_google_token, refresh_spotify_token, load_token,
    clear_not_authenticated, forget_token, google_grants, revoke_google,
)

init_from_env()

logger = logging.getLogger("jarvis.oauth")

__all__ = ["_env_truthy"]

OAUTH_SERVICES = {
    "gmail": {"label": "Gmail"},
    "calendar": {"label": "Google Calendar"},
    "spotify": {"label": "Spotify"},
}


_CLIENT_IDS = {"google": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
               "spotify": ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET")}


def _needs(sid: str) -> list[str]:
    """The settings of the owner's own app that a sign-in to *sid* still waits for."""
    return [name for name in _CLIENT_IDS["spotify" if sid == "spotify" else "google"] if not env_str(name)]


def _set_first(needs: list[str]) -> str:
    return f"Set {' and '.join(needs)} on the hub first"


router = APIRouter(tags=["oauth"])


@router.get("/api/oauth/status")
async def oauth_status(request: Request):
    result = {}
    redirect_uri, _here = return_address(request)
    for sid, info in OAUTH_SERVICES.items():
        # Gmail and Google Calendar are one stored sign-in; each is connected only with its own
        # permission (H158: one stored before, or with a box left unticked, may lack it).
        state = connection_state(sid)
        granted = sid == "spotify" or google_grants(load_token(stored_as(sid)), sid)
        needs = _needs(sid)
        result[sid] = {
            "connected": state == "connected" and granted,
            "state": state,
            "configured": not needs,       # H158: the owner's own app at the provider
            "needs": needs,
            # A sign-in is stored and cannot be read (a damaged file, a changed key).
            "damaged": state == "unreadable",
            "missing_permission": state == "connected" and not granted,
            "label": info["label"],
            "redirect_uri": redirect_uri,
            "sign_in": sign_in_progress(sid),
        }
    return result


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def return_address(request: Request) -> tuple[str, bool]:
    """Where the provider sends the browser back, and whether the browser that asks gets there.

    Always ``127.0.0.1`` on the port in use: both providers take a loopback address for an app
    on the owner's own computer, and Spotify takes no name for it. A page opened at that
    computer's own address says which port its browser reaches; for any other page it is the
    port this hub listens on, and that browser is sent to its own computer instead."""
    here = _is_loopback(request.url.hostname or "")
    if here:
        scheme, port = request.url.scheme, request.url.port
    else:
        scheme, port = "http", (request.scope.get("server") or (None, None))[1]
    origin = f"{scheme}://127.0.0.1" + (f":{port}" if port and port != {"https": 443}.get(scheme, 80) else "")
    return origin + CALLBACK_PATH, here


def _cookie_name(flow_id: str) -> str:
    return f"nerva_sign_in_{flow_id}"


class ConnectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: ``browser``: the browser that opens the address returns to this hub. ``client``: the client
    #: that asks brings the return itself, from its own loopback listener or a pasted address.
    finish: str = Field(default="browser", pattern=r"^(browser|client)$")
    #: The listener's address, for ``client``: loopback, and the path the owner's app names.
    port: int | None = Field(default=None, ge=1, le=65535)


def _begin(request: Request, service: str, body: ConnectBody):
    """(the new sign-in, the address to open), or (None, a refusal)."""
    needs = _needs(service)
    if needs:
        return None, nocache_json({"error": _set_first(needs), "needs": needs}, status_code=409)
    from agents.core import estop

    if estop.is_engaged():
        return None, nocache_json({"error": "The emergency stop is on: resume first, then connect."}, status_code=409)
    redirect_uri, here = return_address(request)
    if body.port is not None:
        redirect_uri = f"http://127.0.0.1:{body.port}{CALLBACK_PATH}"
    flow = begin(service, redirect_uri)
    if here and body.finish == "browser":
        # The cookie has to be set by the address the provider returns to: a page at
        # ``localhost`` cannot set one for ``127.0.0.1``. So the browser goes there first.
        return flow, f"{redirect_uri.removesuffix(CALLBACK_PATH)}{START_PATH}?ticket={flow.ticket}"
    return flow, flow.url


@router.post("/api/oauth/{service}/connect", dependencies=WRITE_GUARDS)
async def oauth_connect(request: Request, body: ConnectBody,
                        service: str = Path(pattern=r"^(gmail|calendar|spotify)$")):
    """H188 — begin a sign-in: PKCE, a state and a binding, good for ten minutes and one use.
    ``url`` opens in the browser. ``returns_here`` false: the browser will end on an address of
    its own computer, and the owner pastes that address back (:func:`oauth_callback`)."""
    flow, opens = _begin(request, service, body)
    if flow is None:
        return opens
    return nocache_json({"url": opens, "id": flow.id, "binding": flow.binding, "redirect_uri": flow.redirect_uri,
                         "returns_here": opens != flow.url, "expires_in": FLOW_TTL,
                         "provider": "Spotify" if service == "spotify" else "Google"})


_PAGE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


@router.get(START_PATH, response_class=HTMLResponse)
async def oauth_start(request: Request, ticket: str = ""):
    """The address the owner opens: it marks this browser as the one that signs in, and goes on
    to the provider's page. The first browser to open it is the only one."""
    request.scope["query_string"] = b""        # the server's log would keep it otherwise
    flow = flow_to_open(ticket[:200])
    if flow is None:
        audit_door(request, "oauth", ok=False, supplied=bool(ticket))
        return _said("This sign-in link has been used or is too old. Connect again in Nerva.", 410)
    if flow.opened and not hmac.compare_digest(
            request.cookies.get(_cookie_name(flow.id), "").encode(), flow.binding.encode()):
        return _said("This sign-in was opened in another browser. Finish it there, or connect again in Nerva.", 403)
    flow.opened = True
    response = RedirectResponse(flow.url, status_code=303, headers=_PAGE_HEADERS)
    response.set_cookie(_cookie_name(flow.id), flow.binding, max_age=FLOW_TTL, path="/api/oauth/", httponly=True,
                        samesite="lax", secure=request.url.scheme == "https")
    return response


class OAuthCodeBody(BaseModel):
    code: str = Field(default="", max_length=4096)
    state: str = Field(default="", max_length=200)
    binding: str = Field(default="", max_length=200)
    error: str = Field(default="", max_length=200)


def _adopt(service: str, data: dict) -> dict:
    """The running plugins use the new sign-in now, each as far as its permission goes;
    ``{"connected": [...], "missing": [...]}`` in the owner's words."""
    stored = "spotify" if service == "spotify" else "google"
    covers, plugins, _variables = _SIGN_INS[stored]
    live, said = getattr(get_orch(), "plugins", None) or {}, {"connected": [], "missing": []}
    for name, plugin_name in zip(covers, plugins, strict=True):
        granted = stored != "google" or google_grants(data, name)
        said["connected" if granted else "missing"].append(OAUTH_SERVICES[name]["label"])
        if granted:
            clear_not_authenticated(OAUTH_SERVICES[name]["label"])
        plugin = live.get(plugin_name)
        for attr in ("access_token", "refresh_token"):
            if hasattr(plugin, attr):
                setattr(plugin, attr, data.get(attr, "") if granted else "")
    return said


async def _complete(request: Request, code: str, state: str, binding: str, error: str = ""):
    """Exchange a provider's authorization code; (ok, service or a sentence, has_refresh, granted)."""
    try:
        flow = redeem(state, binding)
    except SignInRefused as exc:
        audit_door(request, "oauth", ok=False, supplied=bool(state))   # H512
        return False, _REFUSED[exc.reason], False, {}
    ok, detail, has_refresh, granted = await _exchange(flow, code, error)
    said = " and ".join(granted.get("connected", ())) if ok else detail
    ended_flow(flow, "connected" if ok else "failed", said)
    if ok:
        await record(f"account sign-in made: {', '.join(granted['connected']) or OAUTH_SERVICES[detail]['label']}",
                     "account_connected")
    return ok, detail, has_refresh, granted


_REFUSED = {"unknown_state": "Invalid or expired state",
            "binding_mismatch": "This sign-in was not started in this browser"}


async def _exchange(flow: Flow, code: str, error: str):
    service = flow.service
    provider, exchange = (("Spotify", exchange_spotify_code) if service == "spotify"
                          else ("Google", exchange_google_code))
    if error or not code:
        return False, f"{provider} did not allow the sign-in", False, {}
    from agents.core import estop

    if estop.is_engaged():
        return False, "The emergency stop is on", False, {}
    try:
        result = await exchange(code, flow)
    except Exception as exc:  # noqa: BLE001 - a provider that cannot be asked is a failed sign-in, not a fault
        logger.warning("%s could not be asked to finish the sign-in (type=%s)", service, type(exc).__name__)
        result = None
    # What was stored; None when the account was disconnected in the meantime.
    held = await asyncio.to_thread(load_token, stored_as(service)) if result else None
    if not held:
        return False, "Token exchange failed", False, {}
    return True, service, bool(held.get("refresh_token")), _adopt(service, held)


@router.post(CALLBACK_PATH)
async def oauth_callback(body: OAuthCodeBody, request: Request):
    """The return of a sign-in that did not come back to this hub: the client that began it hands
    over the code and the state of the address the browser ended on, with its binding."""
    ok, detail, has_refresh, granted = await _complete(request, body.code, body.state, body.binding, body.error)
    if ok:
        return {"ok": True, "service": detail, "has_refresh": has_refresh, **granted}
    return JSONResponse({"ok": False, "error": detail}, status_code=400)


_CALLBACK_PAGE = ("<!doctype html><meta charset=\"utf-8\"><title>Nerva</title>"
                  "<body style=\"font-family:sans-serif;padding:2rem\"><p>{}</p></body>")


def _said(sentence: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(_CALLBACK_PAGE.format(html.escape(sentence)), status_code=status, headers=_PAGE_HEADERS)


@router.get(CALLBACK_PATH, response_class=HTMLResponse)
async def oauth_callback_redirect(request: Request, code: str = "", state: str = "", error: str = ""):
    """The provider's redirect lands here as a GET: the same exchange as the POST, for the browser
    :func:`oauth_start` marked, answered with a page the owner can close."""
    request.scope["query_string"] = b""        # the server's log would keep the code otherwise
    if not state:
        return _said("Sign-in was not completed. You can close this tab.", 400)
    cookie = _cookie_name(hashlib.sha256(state.encode()).hexdigest()[:16])
    ok, detail, _, granted = await _complete(request, code[:4096], state[:200],
                                             request.cookies.get(cookie, "")[:200], error[:200])
    if ok:
        on, off = (" and ".join(granted[part]) for part in ("connected", "missing"))
        said = f"{on} {'are' if len(granted['connected']) > 1 else 'is'} connected." if on else ""
        if off:
            said = (f"{said} Google gave no permission for {off}: to use it, connect again in Nerva and "
                    "leave every box ticked.").strip()
        response = _said(f"{said} You can close this tab.")
    elif detail == _REFUSED["binding_mismatch"]:
        return _said(f"Sign-in was not completed. {detail}: copy this page's address and paste it in the Nerva "
                     "window that started it, or connect again there.", 403)
    elif error or not code:
        response = _said(f"Sign-in was not completed. {detail}. You can close this tab.", 400)
    else:
        response = _said(f"Sign-in failed: {detail}. Connect again in Nerva.", 400)
    response.delete_cookie(cookie, path="/api/oauth/")
    return response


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


@router.get("/api/oauth/auth-url", dependencies=[Depends(admin_guard)])
async def oauth_auth_url(request: Request, service: str = ""):
    """The address of a new sign-in, as :func:`oauth_connect` gives it, for a script."""
    if service not in OAUTH_SERVICES:
        return JSONResponse({"error": f"Unknown service: {service}"}, status_code=404)
    flow, opens = _begin(request, service, ConnectBody())
    return opens if flow is None else nocache_json({"url": opens})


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
        clear_not_authenticated(OAUTH_SERVICES[name]["label"])      # the name the plugins report
    readable = bool(data) and not data.get("_unreadable")
    revoked = await revoke_google(data) if had and readable and stored == "google" else False
    await _audit(f"account sign-in removed: {', '.join(covers)} (ended at the provider: {revoked})",
                 "account_disconnected")
    return nocache_json({"ok": True, "was_connected": had, "services": list(covers),
                         "ended_at_provider": revoked,
                         "env_still_set": [name for name in variables if env_str(name)]})


class SpotifyCheckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step: str = Field(pattern=r"^(devices|play|pause|refused)$")
    device_id: str = Field(default="", max_length=128)
    #: What to play: Spotify is searched for it.
    words: str = Field(default="Clair de Lune Debussy", min_length=1, max_length=200)


@router.post("/api/oauth/spotify/check", dependencies=WRITE_GUARDS)
async def spotify_check(body: SpotifyCheckBody):
    """H601 — one step of the playback check the owner runs beside a device (`nerva accounts
    test-spotify`): which devices there are, play on one, pause it, and after a disconnect that a
    play is refused here. ``ok`` is what Spotify's player reports back, not that it took a request."""
    from agents.core.plugins import spotify_check as check

    plugin = (getattr(get_orch(), "plugins", None) or {}).get("spotify")
    if plugin is None:
        return nocache_json({"error": "The Spotify plugin is not loaded on this hub"}, status_code=409)
    if body.step in ("play", "pause") and not body.device_id:
        return nocache_json({"error": "Name the device"}, status_code=422)
    done = await {"devices": lambda: check.devices(plugin), "refused": lambda: check.refused(plugin),
                  "play": lambda: check.play(plugin, body.device_id, body.words),
                  "pause": lambda: check.pause(plugin, body.device_id)}[body.step]()
    if body.step != "devices":
        await _audit(f"Spotify playback check: {body.step} ({'confirmed' if done['ok'] else done.get('reason')})",
                     "spotify_check")
    return nocache_json({"step": body.step, **done})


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

    # H385: the same sign-in answers chats, so signing out withdraws all of it.
    if body.profile == nous_portal.ACCOUNT and await asyncio.to_thread(nous_portal.was_allowed):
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
