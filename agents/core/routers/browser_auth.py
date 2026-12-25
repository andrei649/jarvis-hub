"""Owner browser sign-in for a networked hub (H509, G13).

``POST /api/auth/login`` exchanges the owner secret — any valid admin credential, the
bootstrap ``JARVIS_ADMIN_TOKEN`` or a managed admin token — for an ``HttpOnly``,
``SameSite=Strict`` session cookie (``Secure`` over HTTPS). ``GET /api/auth/session``
tells the HUD whether it is signed in and hands it the session's CSRF token;
``POST /api/auth/logout`` ends this browser's session and ``POST /api/auth/logout-all``
ends every one. The session model, the cookie, CSRF and the throttle live in
``agents/core/security/browser_session.py``; the guards that accept the cookie are in
``agents/web.py`` (``_owner_session``).

The other device need not see the owner secret (H159): ``POST /api/auth/code`` gives a
signed-in owner a one-time code that the same login takes, and ``/api/auth/oidc/start`` and
``/api/auth/oidc/callback`` sign the owner in with their account at an identity provider.
``GET /api/auth/providers`` lists the ways that work from where the browser is.

A guest's user token, an OpenAI-compatible API key or a Workspace session never opens
an owner session: only an admin credential does, or what its owner set up or asked for.
Loopback is unchanged — a box with no admin credential still trusts a direct loopback
caller and has nothing to sign in with.
"""

from __future__ import annotations

import asyncio
import html
import json
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from agents.core.security import browser_session as bs
from agents.core.security import oidc_sign_in, sign_in_code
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
    """Exchange the owner secret, or a one-time code (H159), for a browser session cookie.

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
    body = body if isinstance(body, dict) else {}
    code, secret = "", body.get("secret")
    if "code" in body:
        code = sign_in_code.normalize(body["code"]) if isinstance(body["code"], str) else ""
        if not code or "secret" in body:
            return _refuse_sign_in(request, "malformed", 422, "invalid_request",
                                   f"a one-time code has {sign_in_code.CODE_LENGTH} letters and digits")
    elif not isinstance(secret, str) or not secret.strip() or len(secret) > bs.MAX_SECRET_LENGTH:
        return _refuse_sign_in(request, "malformed", 422, "invalid_request", "secret is required")
    try:
        attempt, global_wait = await _reserve(request)
    except bs.Throttled as exc:
        return _throttled(request, exc)
    # Only an admin credential opens an owner session, or a code that one asked for: a guest's
    # user token, an API key or anything else is a wrong secret (and counted as one).
    ends_by = None
    if code:
        grant = await asyncio.to_thread(sign_in_code.codes().redeem, code)
        ok = grant is not None and await asyncio.to_thread(web._owner_credential_hash_valid, grant.cred_hash)
        cred_hash, ends_by = (grant.cred_hash, grant.session_expires) if ok else ("", None)
    else:
        secret = secret.strip()
        ok = await asyncio.to_thread(web._admin_credential_ok, secret)
        cred_hash = bs.token_hash(secret)
    way = {"surface": "sign_in_code"} if code else {}
    if not ok:
        # Compared and wrong, whatever the answer says: one row a guess (H512).
        submit_auth_event("auth_failure", tier="admin", reason="invalid", client=client, **way)
        if global_wait:
            # Many failures hub-wide: slow every further wrong guess and say so, but
            # never refuse the right secret (that would be a lockout anyone can cause).
            await asyncio.sleep(bs.GLOBAL_BACKOFF_SECONDS)
            return _refuse(429, "too_many_attempts", "too many failed sign-ins; try again later",
                           retry_after_seconds=global_wait)
        if code:
            return _refuse(401, "invalid_code", "that code is wrong, was already used, or is older than "
                                                f"{sign_in_code.CODE_SECONDS // 60} minutes; ask for a new one")
        return _refuse(401, "invalid_secret", "that is not this hub's owner secret")
    opened = await _open_session(request, attempt, cred_hash, ends_by=ends_by)
    submit_auth_event("auth_success", tier="admin", reason="sign_in", client=client, **way)
    response = nocache_json({"signed_in": True, "csrf": opened["csrf"],
                             "expires_at": opened["expires_at"]})
    bs.set_session_cookie(response, request, opened["token"])
    return response


async def _reserve(request: Request) -> tuple[int | None, int | None]:
    """Count this sign-in as a failure until it is not one: ``(attempt, hub-wide wait)``."""
    loopback = _loopback(request)
    if bs.on_this_machine(request, loopback=loopback):
        return None, None
    # Behind a local forwarder every network browser arrives from loopback: that
    # one address identifies none of them, so their failures count only hub-wide
    # and none of them can lock the others out (M1).
    return await asyncio.to_thread(bs.get_session_store().reserve_attempt, _client(request),
                                   per_address=not loopback)


def _throttled(request: Request, exc: bs.Throttled) -> JSONResponse:
    submit_auth_event("auth_failure", tier="admin", reason="throttled", client=_client(request))
    return _refuse(429, "too_many_attempts", "too many failed sign-ins; try again later",
                   retry_after_seconds=exc.retry_after)


async def _open_session(request: Request, attempt: int | None, cred_hash: str,
                        *, ends_by: float | None = None) -> dict:
    """A new session on *cred_hash*, in place of the one this browser presented."""
    store = bs.get_session_store()
    if attempt is not None:
        await asyncio.to_thread(store.settle_success, attempt)
    previous = bs.cookie_token(request)
    if previous:
        await asyncio.to_thread(store.revoke, bs.token_hash(previous))
    return await asyncio.to_thread(
        store.create, cred_hash=cred_hash, ip=_client(request),
        user_agent=request.headers.get("user-agent", ""), ends_by=ends_by)


# ── ways in without the owner secret (H159) ──────────────────────────────────────────

@router.get("/api/auth/providers")
async def auth_providers(request: Request):
    """The ways to sign in as the owner that work from this browser, or why none does.

    Open by design, like the session read: it says no more than the sign-in screen shows."""
    refusal = _refusal(request)
    if refusal:
        return nocache_json({"providers": [], "reason": refusal})
    listed = [{"id": "password", "name": "Owner secret"}, {"id": "code", "name": "One-time code"}]
    outside = oidc_sign_in.provider()
    if outside is not None:
        listed.append({"id": "oidc", "name": outside.name})
    return nocache_json({"providers": listed})


@router.post("/api/auth/code", dependencies=[Depends(admin_guard)])
async def auth_code(request: Request):
    """A one-time code that signs another device in as the owner (owner only)."""
    web = _web()
    if not web._live_credential("admin")[0]:
        return _refuse_sign_in(request, *_REFUSALS["no_owner_credential"])
    supplied = request.headers.get("x-admin-token", "")
    if supplied:
        code = sign_in_code.codes().issue(bs.token_hash(supplied))
    else:
        session = await asyncio.to_thread(bs.get_session_store().resolve, bs.cookie_token(request))
        if session is None:       # signed out since the guard looked
            return _refuse(401, "session_ended", "sign in again to get a code")
        code = sign_in_code.codes().issue(session["cred_hash"], session=session["id_hash"],
                                          session_expires=session["expires_at"])
    submit_auth_event("token_issued", tier="admin", reason="issue", client=_client(request),
                      surface="sign_in_code")
    return nocache_json({"code": code, "expires_in": sign_in_code.CODE_SECONDS})


def _callback_address(request: Request) -> str:
    return str(request.base_url).rstrip("/") + "/api/auth/oidc/callback"


@router.post("/api/auth/oidc/start")
async def auth_oidc_start(request: Request):
    """Begin a sign-in at the identity provider: the address to open, and a cookie that ties the
    answer to this browser. Same page and transport rules as the owner secret."""
    refusal = _refusal(request)
    if refusal:
        return _refuse_sign_in(request, *_REFUSALS[refusal])
    try:
        address, sealed = await oidc_sign_in.begin(_callback_address(request))
    except oidc_sign_in.SignInFailed as exc:
        return _refuse(502 if exc.unreachable else 409, "provider_unavailable", exc.message)
    response = nocache_json({"url": address})
    bs.set_flow_cookie(response, request, sealed, oidc_sign_in.FLOW_SECONDS)
    return response


_NOT_SIGNED_IN = ("<!doctype html><html lang=\"en\"><meta charset=\"utf-8\">"
                  "<meta name=\"viewport\" content=\"width=device-width\"><title>Nerva: not signed in</title>"
                  "<body style=\"font-family:sans-serif;padding:2rem\"><h1>Not signed in</h1><p>{}</p>"
                  "<p><a href=\"{}\">Back to Nerva</a></p></body></html>")


@router.get("/api/auth/oidc/callback", response_class=HTMLResponse)
async def auth_oidc_callback(request: Request):
    """The identity provider sends the browser back here. The state in the address must be the one
    in this browser's cookie; then the account the provider vouches for must be the owner's."""
    client, attempt = _client(request), None
    home = bs.cookie_path(request).rstrip("/") + "/v2/"

    def answer(status: int, message: str, reason: str = "") -> Response:
        if reason:
            submit_auth_event("auth_failure", tier="admin", reason=reason, client=client,
                              surface="sign_in_provider")
        page = HTMLResponse(_NOT_SIGNED_IN.format(html.escape(message), html.escape(home)), status_code=status)
        page.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        bs.clear_flow_cookie(page, request)
        return page

    # The provider's page brought the browser here, so nothing says "same origin": the cookie does.
    if not _web()._live_credential("admin")[0]:
        return answer(409, _REFUSALS["no_owner_credential"][3], "no_credential")
    if not bs.transport_ok(request, loopback=_loopback(request)):
        return answer(403, _REFUSALS["https_required"][3], "https_required")
    said = request.query_params
    state, code, issuer = said.get("state", ""), said.get("code", ""), said.get("iss")
    try:
        flow = oidc_sign_in.opened_here(bs.flow_cookie(request), state, _callback_address(request))
        if not code or len(code) > 4096:
            return answer(400, "The sign-in was not completed at the identity provider.")
        attempt, _wait = await _reserve(request)
        cred_hash = await oidc_sign_in.finish(flow, code=code, issuer=issuer)
    except bs.Throttled:
        return answer(429, "Too many failed sign-ins from this device. Try again later.", "throttled")
    except oidc_sign_in.SignInFailed as exc:
        if exc.unreachable:
            if attempt is not None:
                await asyncio.to_thread(bs.get_session_store().withdraw_attempt, attempt)
            return answer(502, exc.message)
        return answer(400 if exc.reason == "malformed" else 403, exc.message, exc.reason)
    opened = await _open_session(request, attempt, cred_hash)
    submit_auth_event("auth_success", tier="admin", reason="sign_in", client=client,
                      surface="sign_in_provider")
    response = RedirectResponse(home, status_code=303,
                                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    bs.set_session_cookie(response, request, opened["token"])
    bs.clear_flow_cookie(response, request)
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
        # After the session: a code asked for until then goes too.
        sign_in_code.codes().drop(bs.token_hash(token))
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
    sign_in_code.codes().drop()
    submit_auth_event("token_revoked", tier="admin", reason="sign_out", count=count)
    response = nocache_json({"signed_in": False, "revoked": count})
    bs.clear_session_cookies(response, request)
    return response
