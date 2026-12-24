"""Owner browser sign-in for a networked hub (H509, G13).

``POST /api/auth/login`` exchanges the owner secret — any valid admin credential, the
bootstrap ``JARVIS_ADMIN_TOKEN`` or a managed admin token — for an ``HttpOnly``,
``SameSite=Strict`` session cookie (``Secure`` over HTTPS). ``GET /api/auth/session``
tells the HUD whether it is signed in and hands it the session's CSRF token;
``POST /api/auth/logout`` ends this browser's session and ``POST /api/auth/logout-all``
ends every one. The session model, the cookie, CSRF and the throttle live in
``agents/core/security/browser_session.py``; the guards that accept the cookie are in
``agents/web.py`` (``_owner_session``).

A guest's user token, an OpenAI-compatible API key or a Workspace session never opens
an owner session: only an admin credential does. Loopback is unchanged — a box with no
admin credential still trusts a direct loopback caller and has nothing to sign in with.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from agents.core.security import browser_session as bs
from agents.core.security.auth_audit import claim_failure_row, submit_auth_event
from agents.core.web_helpers import nocache_json

from ._deps import _web, admin_guard

router = APIRouter(tags=["auth"])

_LOGIN_BODY_LIMIT = 8192
#: What a sign-in answers for each ``bs.sign_in_refusal``: audit reason, status, error, message.
_REFUSALS = {
    "origin_mismatch": ("origin", 403, "csrf_failed", "cross-origin sign-in refused"),
    "no_owner_credential": (
        "no_credential", 409, "no_owner_credential",
        "no owner secret works on this hub: none was set up, or the last one expired or was "
        "revoked. On the machine it runs on, mint one with scripts/token_recover.py rotate admin; "
        "a hub that never had one also takes JARVIS_ADMIN_TOKEN and a restart, and a browser on "
        "that machine is already its owner"),
    "https_required": (
        "https_required", 403, "https_required",
        "browser sign-in from another device needs HTTPS: over plain HTTP the session cookie "
        "would be sent to every service on this host. Put the hub behind HTTPS (and the name you "
        "open in JARVIS_ALLOWED_HOSTS), or set JARVIS_ALLOW_INSECURE_SIGNIN=1 to accept "
        "the risk on a trusted network"),
}


def _refuse(status: int, error: str, message: str, **extra: Any) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if "retry_after_seconds" in extra:
        headers["Retry-After"] = str(extra["retry_after_seconds"])
    return JSONResponse({"error": error, "message": message, **extra}, status_code=status,
                        headers=headers)


def _client(request: Request) -> str:
    """The browser's address: what a listed proxy vouches for, else the socket peer."""
    return _web()._client_ip(request)


def _refuse_sign_in(request: Request, reason: str, status: int, error: str,
                    message: str) -> JSONResponse:
    """Refuse before the secret is checked, and record why (H512)."""
    submit_auth_event("auth_failure", tier="admin", reason=reason, client=_client(request))
    return _refuse(status, error, message)


def _loopback(request: Request) -> bool:
    """The real client address is loopback (the localhost gate's origin, HF-7). With the
    name the browser opened it decides whether this is a browser on the hub's own
    machine (``bs.on_this_machine``) or one a local forwarder relays."""
    web = _web()
    return web._real_client_host(request) in web._LOCALHOSTS


def _refusal(request: Request) -> str:
    """Why no session can be opened or used from here, ``""`` when one can. The session read
    shows it and the sign-in enforces it, so the two cannot disagree."""
    return bs.sign_in_refusal(request, loopback=_loopback(request),
                              configured=_web()._live_credential("admin")[0])


def _session_payload(session: dict | None) -> dict:
    if not session:
        return {"signed_in": False}
    return {"signed_in": True, "csrf": session["csrf_token"],
            "expires_at": session["expires_at"],
            "idle_expires_at": session.get("idle_expires_at")}


@router.get("/api/auth/session")
async def auth_session(request: Request):
    """Whether this browser holds a live owner session (and its CSRF token if so).

    Open by design: an anonymous caller learns only ``signed_in: false`` and what this
    browser can do from where it is. ``capabilities`` says so per way of authenticating:
    ``password`` (the owner secret opens a session here), ``session`` (a session cookie
    counts here) and ``token`` (a page can use a header token: the hub has an owner
    credential, a guest one, or both; ``guest_token_available`` says whether there is a
    guest one). A credential that expired or was revoked counts for none of them, and one
    set in the environment with characters outside Latin-1 not for ``token``: a page cannot
    send it as a header.
    ``sign_in_available`` repeats ``password``; ``reason`` says why a session is ruled out
    (``origin_mismatch``, ``no_owner_credential`` or ``https_required``), and is the refusal
    a sign-in from here would get. The CSRF token comes back solely for a valid session cookie
    sent with positive same-origin evidence.
    Reading it counts as use (the HUD reads it on load), so it refreshes the idle clock."""
    web = _web()
    refusal = _refusal(request)
    guest = web._live_credential("user")[1]
    session = None
    if bs.cookie_present(request):
        if refusal:
            why = _REFUSALS[refusal][0]
        else:
            state, session = await asyncio.to_thread(
                bs.session_state, request, web._owner_credential_hash_valid, touch=True,
                audit_client=_client(request))
            why = bs.AUDIT_REASONS.get(state, "")
        if session:
            submit_auth_event("auth_success", tier="admin", reason="session",
                              client=_client(request))
        elif why:
            claim_failure_row(request)   # the rate limiter looked at this cookie too
            submit_auth_event("auth_failure", tier="admin", reason=why, client=_client(request))
    payload = _session_payload(session)
    payload["capabilities"] = {"password": not refusal, "session": not refusal,
                               "token": guest or web._live_credential("admin")[1]}
    payload["sign_in_available"] = not refusal
    payload["guest_token_available"] = guest
    if refusal:
        payload["reason"] = refusal
    return nocache_json(payload)


@router.post("/api/auth/login")
async def auth_login(request: Request):
    """Exchange the owner secret for a browser session cookie.

    Same-origin and ``application/json`` only (a cross-site form cannot send either);
    over plain HTTP from another device only with ``JARVIS_ALLOW_INSECURE_SIGNIN=1``, which
    is settled before the body is read.
    Throttled per address before the secret is checked; the hub-wide failure count
    never refuses a correct secret (anyone could otherwise lock the owner out), it only
    slows and refuses wrong ones. Loopback is exempt from both. The secret is compared
    in constant time. Each sign-in rotates the session: the one the browser presented
    is revoked."""
    web = _web()
    client = _client(request)
    refusal = _refusal(request)
    if refusal:
        return _refuse_sign_in(request, *_REFUSALS[refusal])
    if not bs.is_json(request):
        return _refuse_sign_in(request, "malformed", 415, "unsupported_media_type",
                               "send application/json")
    raw = await request.body()
    if len(raw) > _LOGIN_BODY_LIMIT:
        return _refuse_sign_in(request, "malformed", 413, "too_large", "sign-in body too large")
    try:
        body = json.loads(raw or b"{}")
    except (ValueError, RecursionError):   # nested past the parser's stack, within the cap
        return _refuse_sign_in(request, "malformed", 422, "invalid_request", "body must be JSON")
    secret = body.get("secret") if isinstance(body, dict) else None
    if not isinstance(secret, str) or not secret.strip() or len(secret) > bs.MAX_SECRET_LENGTH:
        return _refuse_sign_in(request, "malformed", 422, "invalid_request", "secret is required")
    secret = secret.strip()
    loopback = _loopback(request)
    store = bs.get_session_store()
    ip = client
    attempt, global_wait = None, None
    if not bs.on_this_machine(request, loopback=loopback):
        try:
            # Behind a local forwarder every network browser arrives from loopback: that
            # one address identifies none of them, so their failures count only hub-wide
            # and none of them can lock the others out (M1).
            attempt, global_wait = await asyncio.to_thread(
                store.reserve_attempt, ip, per_address=not loopback)
        except bs.Throttled as exc:
            submit_auth_event("auth_failure", tier="admin", reason="throttled", client=client)
            return _refuse(429, "too_many_attempts", "too many failed sign-ins; try again later",
                           retry_after_seconds=exc.retry_after)
    # Only an admin credential opens an owner session: a guest's user token, an API key
    # or anything else is a wrong secret (and counted as one).
    ok = await asyncio.to_thread(web._admin_credential_ok, secret)
    if not ok:
        # Compared and wrong, whatever the answer says: one row a guess (H512).
        submit_auth_event("auth_failure", tier="admin", reason="invalid", client=client)
        if global_wait:
            # Many failures hub-wide: slow every further wrong guess and say so, but
            # never refuse the right secret (that would be a lockout anyone can cause).
            await asyncio.sleep(bs.GLOBAL_BACKOFF_SECONDS)
            return _refuse(429, "too_many_attempts", "too many failed sign-ins; try again later",
                           retry_after_seconds=global_wait)
        return _refuse(401, "invalid_secret", "that is not this hub's owner secret")
    if attempt is not None:
        await asyncio.to_thread(store.settle_success, attempt)
    previous = bs.cookie_token(request)
    if previous:
        await asyncio.to_thread(store.revoke, bs.token_hash(previous))
    opened = await asyncio.to_thread(
        store.create, cred_hash=bs.token_hash(secret), ip=ip,
        user_agent=request.headers.get("user-agent", ""))
    submit_auth_event("auth_success", tier="admin", reason="sign_in", client=client)
    response = nocache_json({"signed_in": True, "csrf": opened["csrf"],
                             "expires_at": opened["expires_at"]})
    bs.set_session_cookie(response, request, opened["token"])
    return response


@router.post("/api/auth/logout")
async def auth_logout(request: Request):
    """Sign this browser out: revoke the session it presents and expire the cookie.

    Needs no other credential — it can only end the session it is shown — but a
    cross-origin request is refused so another site cannot sign the owner out."""
    if not bs.same_origin(request):
        return _refuse_sign_in(request, "origin", 403, "csrf_failed",
                               "cross-origin sign-out refused")
    token = bs.cookie_token(request)
    revoked = False
    if token:
        revoked = await asyncio.to_thread(bs.get_session_store().revoke, bs.token_hash(token))
        if not revoked:
            claim_failure_row(request)
        submit_auth_event("auth_success" if revoked else "auth_failure", tier="admin",
                          reason="sign_out" if revoked else "session_invalid",
                          client=_client(request))
    response = nocache_json({"signed_in": False, "revoked": revoked})
    bs.clear_session_cookies(response, request)
    return response


@router.post("/api/auth/logout-all", dependencies=[Depends(admin_guard)])
async def auth_logout_all(request: Request):
    """Sign out everywhere: revoke every owner browser session (owner only; a cookie
    caller must send its CSRF token, which the admin guard checks)."""
    count = await asyncio.to_thread(bs.get_session_store().revoke_all)
    submit_auth_event("token_revoked", tier="admin", reason="sign_out", count=count)
    response = nocache_json({"signed_in": False, "revoked": count})
    bs.clear_session_cookies(response, request)
    return response
