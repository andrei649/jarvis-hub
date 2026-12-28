"""
web.py — Jarvis Web UI with streaming (SSE), dashboard, and gateway integration.
"""

import asyncio
import contextlib
import functools
import json
import logging
import os
import re
import secrets
import sys
import time
import weakref
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from typing import Annotated, Literal, NotRequired, Optional, TypedDict

from agents.core.env_config import env_flag, env_int, env_list, env_plain, env_str
from agents.core.cors_policy import CORS_HEADERS, CORS_METHODS, normalize_cors_origins
from agents.core.host_policy import connection_host_accepted
from agents.core.proxy_trust import (
    announce_trusted_proxies,
    forwarded_client,
    forwarded_proto,
    is_trusted_peer,
    resolve_trusted_proxies,
)
from agents.core.paths import data_path

sys.path.insert(0, str(Path(__file__).parent))

from agents.core.channels.gateway import Gateway
from agents.core.channels.telegram import TelegramChannel
from agents.core.channels.group_policy import GroupPolicy
from agents.core.channels.inbound_policy import InboundPolicy
from agents.core.channels.voice import VoiceChannel
from agents.core.channels.web import WebChannel
from agents.core.config import JarvisConfig
from agents.core.errors import E_INTERNAL_UNEXPECTED, E_SECURITY_BLOCKED, JarvisError
from agents.core.llm.model_config import agent_model
from agents.core.log import log_error, setup_logging
from agents.core.log_safe import log_safe
from agents.core.orchestrator import (
    TURN_BUSY_REPLY,
    Orchestrator,
    bind_turn_principal,
    reset_turn_principal,
)
from agents.core.orchestrator_bindings import bind_external_orchestrator_attribute
from agents.core.security.guardrails import SecurityBlockError
from agents.core.turn_runtime import TurnStopped, not_answered, refusal_reply, speaking
from agents.core.turn_approvals import open_turn_approvals, reset_turn_approvals
# Pure response/format helpers live in core.web_helpers (CLN-3 shared kernel) so
# the extracted routers can import them without reaching back into this module.
# Re-exported here under their original private names for backward compatibility.
from agents.core.web_helpers import nocache_json as _nocache_json
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator
from agents.core import process_start_fix, profile_endpoint, reply_attachments
from agents.core.kanban.chat_sources import BoardReference, BoardSource

logger = logging.getLogger("jarvis.web")

# A hub that is told to stop while it starts a program must not hang there (Python 3.12, CPython gh-103847).
process_start_fix.apply()

DEV_MODE = env_flag("DEV_MODE")

# ── Admin authentication ──────────────────────────────────────────
# The /api/admin/* routes can read settings, clear memory and expose env.
# AUD-6 (full-replace posture): the managed token store is the authoritative
# credential system; the static JARVIS_ADMIN_TOKEN is only the *bootstrap*.
#   - JARVIS_ADMIN_TOKEN, if set, is accepted (constant-time) — UNTIL a rotation
#     through the store supersedes it, after which it is revoked for good
#     (TokenStore.env_revoked), so adopting a managed token truly replaces it.
#   - Issued tokens (TTL / rotation / hash-at-rest) are first-class admin creds.
#   - With no admin credential configured at all, a direct-localhost origin is
#     trusted (dev posture); a Pi/LAN deployment is locked down.
#   - Lost every token? `python scripts/token_recover.py rotate admin` mints a fresh
#     one from the machine itself, in the store this hub reads (it loads the hub's .env
#     first) — no HTTP. A packaged build ships no Python to run it: remove
#     security/tokens.db under the data home instead (review-H273g m2).
ADMIN_TOKEN = env_plain("JARVIS_ADMIN_TOKEN").strip()
_LOCALHOSTS = {"127.0.0.1", "::1", "localhost"}

# token_store is a leaf module (imports only agents.core.paths), so there is no
# import edge back into web.
from agents.core.security.token_store import get_token_store
from agents.core.security.auth_audit import (
    AUDIT_SURFACE_KEY,
    claim_failure_row,
    claim_refusal_row,
    share_failure_claim,
    submit_auth_event,
)
from agents.core.routers._deps import route_tier
from agents.core.security import browser_session as _browser_session
from agents.core.security import oidc_sign_in as _oidc_sign_in


def _admin_env_token() -> str:
    """ENV-039: the bootstrap token may arrive via `.env`, which loads *after*
    this module (PluginManager.build). The module global — the import-time value
    and the test suite's monkeypatch channel — wins when set; otherwise the
    environment is re-read at call time so a `.env`-only token still activates."""
    return ADMIN_TOKEN or env_str("JARVIS_ADMIN_TOKEN").strip()


def _user_env_token() -> str:
    """ENV-039: same late-`.env` resolution as `_admin_env_token`."""
    return USER_TOKEN or env_str("JARVIS_USER_TOKEN").strip()


def _env_admin_active() -> bool:
    """True when the static admin env token is set AND not yet superseded by a
    rotation (AUD-6). Once rotated, the env token is dead even if still exported."""
    return bool(_admin_env_token()) and not get_token_store().env_revoked("admin")


def _same_secret(supplied: str, expected: str) -> bool:
    """Constant-time equality for any text. ``compare_digest`` raises on a non-ASCII string,
    so a wrong secret with such a letter would end as a 500 instead of a refusal; half a
    surrogate pair (a JSON escape can send one) must not raise here either."""
    return secrets.compare_digest(supplied.encode("utf-8", "surrogatepass"),
                                  expected.encode("utf-8", "surrogatepass"))


def _live_credential(scope: str) -> tuple[bool, bool]:
    """Whether a *scope* credential that works now exists, and whether one can be sent as a
    header by a page (``fetch`` refuses a value outside Latin-1). Unlike ``_ever_configured``,
    which keeps a hub locked, this is false once every credential expired or was revoked."""
    if get_token_store().has_scope(scope):
        return True, True
    env, active = ((_admin_env_token(), _env_admin_active()) if scope == "admin"
                   else (_user_env_token(), _env_user_active()))
    return active, active and all(ord(char) < 256 for char in env)


def _ever_configured(scope: str) -> bool:
    """Whether the token store shows a *scope* credential was ever configured: a
    rotation or a revoke with ``--revoke-env`` left its persistent ``revoked:<scope>``
    flag, or an issued token is still on file, live or expired (the hub never purges
    expired rows). An issued token deleted by a revoke without ``--revoke-env`` leaves no
    trace; that residual is recorded under H273's Known limits.

    Once true for a store it stays true for that store, without listing its table again:
    this runs on every guarded request, and the table only grows through ``issue``
    (review-H273g n1). A store emptied later (``purge_expired``, a revoke of the only issued
    token, a deleted file) therefore keeps a running hub locked until it restarts."""
    store = get_token_store()
    try:
        seen = _CONFIGURED_SCOPES.setdefault(store, set())
    except TypeError:                   # a store that cannot be weakly referenced: no memo
        seen = set()
    if scope in seen:
        return True
    if store.env_revoked(scope) or any(row["scope"] == scope for row in store.list_tokens()):
        seen.add(scope)
        return True
    return False


#: Scopes each token store has shown configured, kept for as long as the store lives.
_CONFIGURED_SCOPES: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def _admin_configured() -> bool:
    """Whether an admin credential was ever configured: an env token (active, or
    superseded by a rotation), or one the store shows (``_ever_configured``). Drives the
    localhost fallback: only a box that never had an admin credential trusts a direct
    localhost origin, so it can mint its first token. Once an admin credential was
    configured and every one is revoked or has expired, no local process mints a fresh one
    over HTTP (review-H273f MAJOR-1); recovery is ``scripts/token_recover.py rotate admin``
    on the box. A box that never had an admin credential keeps trusting a direct
    localhost caller as admin, whatever happened to its user tokens (review-H273g m1)."""
    return bool(_admin_env_token()) or _ever_configured("admin")

# HF-7 — by default the localhost-origin gate fails CLOSED behind a reverse proxy
# (forwarding headers present → request.client.host is the proxy, untrustworthy →
# require a token). Hermes absorption 5b: trust is no longer a switch but the
# JARVIS_TRUSTED_PROXIES CIDR list (agents/core/proxy_trust.py) — forwarding
# headers count only when the socket peer sits inside it. TRUSTED_PROXY is kept
# as an informational, read-only convenience ("is any proxy trusted at import
# time?"); the functions below consult proxy_trust on every request, so tests
# set the environment, not this name. It is read with the silent resolver (H691):
# logging is not configured at import, so the trust set and its warnings are said
# by the lifespan's announce_trusted_proxies(), not to bare stderr here.
try:
    TRUSTED_PROXY = bool(resolve_trusted_proxies())
except ValueError:
    TRUSTED_PROXY = False  # malformed list — the boot guard refuses before serving

_FORWARDING_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded")
_malformed_proxy_list_warned = False


def _warn_malformed_proxy_list_once() -> None:
    """A malformed JARVIS_TRUSTED_PROXIES must never 500 a request: it is read as
    "no trusted proxies" (the closed posture) and said once, by exception type."""
    global _malformed_proxy_list_warned
    if not _malformed_proxy_list_warned:
        _malformed_proxy_list_warned = True
        logger.warning("JARVIS_TRUSTED_PROXIES could not be parsed (ValueError); "
                       "treating every peer as untrusted until it is fixed")


def _real_client_host(request: Request) -> str:
    """Origin host for the localhost-fallback gate (HF-7, Hermes absorption 5b).

    No forwarding headers → the socket peer, which a direct client cannot spoof.
    Forwarding headers present → the address a *trusted* proxy vouches for
    (``proxy_trust.forwarded_client``: the X-Forwarded-For chain walked right-to-
    left past trusted hops, X-Real-IP as the fallback). From a peer outside
    JARVIS_TRUSTED_PROXIES the answer is "" so the localhost check fails closed —
    a LAN host sending ``X-Forwarded-For: 127.0.0.1`` never becomes localhost.
    """
    peer = request.client.host if request.client else ""
    if not any(h in request.headers for h in _FORWARDING_HEADERS):
        return peer
    try:
        return forwarded_client(
            peer,
            xff=request.headers.get("x-forwarded-for", ""),
            x_real_ip=request.headers.get("x-real-ip", ""),
        )
    except ValueError:
        _warn_malformed_proxy_list_once()
        return ""


class _ForwardedProtoMiddleware:
    """X-Forwarded-Proto from a listed proxy sets the request scheme (H691).

    uvicorn's own proxy-header layer is switched off (serve.py), so this is where a
    TLS-terminating proxy's ``X-Forwarded-Proto`` becomes ``request.url.scheme`` —
    and ``request.base_url``, which the widget snippet and the MCP resource URL are
    built from. Believed only from a peer inside JARVIS_TRUSTED_PROXIES
    (``proxy_trust.forwarded_proto``); from anyone else, or with an ambiguous value,
    the socket scheme stands. A malformed list fails closed and is said once. Pure
    ASGI, so WebSocket scopes get ws/wss too. The scheme is set on the scope in
    place, as uvicorn's layer does: the router writes ``scope["route"]`` into the
    same dict, and the outer golden-signals middleware reads its route label from
    it — a copy would leave every forwarded request counted as ``<unmatched>``.

    It runs outside the rate limiter, which reads the owner's browser session to decide
    who is exempt: that session counts over HTTPS only, so under the socket's own scheme
    a signed-in owner behind a TLS proxy was limited as a stranger (H162).
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            values = [value.decode("latin-1") for name, value in scope.get("headers") or ()
                      if name == b"x-forwarded-proto"]
            if values:
                client = scope.get("client")
                try:
                    scheme = forwarded_proto(client[0] if client else "", values,
                                             websocket=scope["type"] == "websocket")
                except ValueError:
                    _warn_malformed_proxy_list_once()
                    scheme = ""
                if scheme:
                    scope["scheme"] = scheme
        await self.app(scope, receive, send)


def _admin_credential_ok(supplied: str) -> bool:
    """True if *supplied* is a valid admin credential (AUD-6): a valid, unexpired
    issued admin token in the store, OR the static env token while it is still
    active (set and not yet superseded by a rotation — see _env_admin_active)."""
    if not supplied:
        return False
    if get_token_store().verify(supplied) == "admin":
        return True
    return _env_admin_active() and _same_secret(supplied, _admin_env_token())


def _owner_credential_hash_valid(cred_hash: str) -> bool:
    """Whether the admin credential a browser session was opened with is still valid
    (H509): a managed admin token still on file and unexpired, or the bootstrap env token
    while it is active. Rotating or revoking the credential therefore signs every browser
    session opened with it out on its next request."""
    if not cred_hash:
        return False
    if get_token_store().scope_of_hash(cred_hash) == "admin":
        return True
    env = _admin_env_token()
    if env and _env_admin_active() and secrets.compare_digest(_browser_session.token_hash(env), cred_hash):
        return True
    # H159: opened by the owner's account at an identity provider, which stands beside an owner
    # credential and never in place of one (``sign_in_refusal`` says the same).
    return _live_credential("admin")[0] and _oidc_sign_in.credential_valid(cred_hash)


def _owner_session(request) -> str:
    """The request's owner browser session (H509): ``"ok"``, ``"csrf_failed"``, or an outcome
    that refuses it (``"none"``, and for the audit ``"unproven"``, ``"ended"``, ``"insecure"``).

    Consulted only where no header credential authenticated the request, so a header
    token route never becomes cookie-driven. Positive same-origin evidence is required,
    a mutating request must carry the session's ``X-CSRF-Token``, and over plain HTTP
    from another device the cookie counts only with ``JARVIS_ALLOW_INSECURE_SIGNIN=1``
    (``agents/core/security/browser_session.py``). A request with no well-formed session
    cookie never touches the store."""
    if not _browser_session.cookie_present(request):
        return _browser_session.NONE
    if not _browser_session.transport_ok(
            request, loopback=_real_client_host(request) in _LOCALHOSTS):
        return _browser_session.INSECURE
    try:
        state, _session = _browser_session.session_state(
            request, _owner_credential_hash_valid, audit_client=_client_ip(request))
    except Exception:
        logger.warning("owner browser session could not be read; treated as absent", exc_info=True)
        return _browser_session.NONE
    return state


async def _owner_session_async(request) -> str:
    """``_owner_session`` off the event loop (the store is SQLite) when a cookie is present."""
    if not _browser_session.cookie_present(request):
        return _browser_session.NONE
    return await asyncio.to_thread(_owner_session, request)


def _owner_session_ok(request) -> bool:
    """True when the request carries a live owner browser session that passed CSRF."""
    return _owner_session(request) == _browser_session.OK


def _audit_origin(request) -> dict:
    """Where an authentication row says the request came from: the client address a listed
    proxy vouches for, else the socket peer, and ``surface`` for a WebSocket upgrade."""
    scope = getattr(request, "scope", None)
    surface = scope.get(AUDIT_SURFACE_KEY) if isinstance(scope, dict) else None
    return {"client": _client_ip(request), **({"surface": surface} if surface else {})}


def _refuse_row(request, tier: str, reason: str, came_from: dict) -> None:
    """A guard's refusal: a row, unless it is for the wrong secret this request already has one for."""
    if claim_refusal_row(request, tier, reason):
        submit_auth_event("auth_failure", tier=tier, reason=reason, **came_from)


def _note_wrong_secret(request, tier: str, *, merge: bool = False) -> None:
    """A row for a header secret that was compared and found wrong on a request nobody
    refused for it: once per request, whoever compares it again."""
    if claim_failure_row(request, tier, "invalid"):
        submit_auth_event("auth_failure", tier=tier, reason="invalid", merge=merge,
                          **_audit_origin(request))


def _wrong_header(request, *, refused: bool = False) -> str:
    """The tier whose header secret on the request is wrong: ``"admin"``, ``"user"`` or ``""``.

    A request can carry both, and one that is right lets it in whatever the other is. A
    header for which this hub never had a credential is not a guess at anything. *refused*:
    the caller found neither right, so nothing is compared again."""
    admin = request.headers.get("x-admin-token", "")
    if admin and _admin_configured() and (refused or not _admin_credential_ok(admin)):
        return "admin"
    user = request.headers.get("x-user-token", "")
    if user and _user_credential_required() and (refused or not _guest_credential_ok(user)):
        return "user"
    return ""


def _note_wrong_header(request) -> None:
    """Record the wrong one of two header secrets on a request the other one let in, or on a
    direct-localhost one that needs none (H512). A wrong owner secret is a guess at the owner
    and a row each time. A stale guest token beside the right owner secret gains nothing: its
    rows are merged and counted."""
    wrong = _wrong_header(request)
    if wrong:
        _note_wrong_secret(request, wrong, merge=wrong == "user")


def _csrf_refusal(request, tier: str, came_from: dict) -> HTTPException:
    _refuse_row(request, tier, "csrf", came_from)
    return HTTPException(status_code=403, detail="csrf token missing or wrong")


async def _admin_guard(request: Request):
    """Authorize an /api/admin/* request or raise 401/403."""
    supplied = request.headers.get("x-admin-token", "")
    came_from = _audit_origin(request)
    if _admin_credential_ok(supplied):
        submit_auth_event("auth_success", tier="admin", reason="credential", **came_from)
        return
    # H509: the owner's browser session (cookie + same origin + CSRF on writes).
    session = await _owner_session_async(request) if not supplied else _browser_session.NONE
    if session == _browser_session.OK:
        submit_auth_event("auth_success", tier="admin", reason="session", **came_from)
        return
    if session == _browser_session.CSRF_FAILED:
        raise _csrf_refusal(request, "admin", came_from)
    # No admin credential configured at all → dev posture: trust a direct-localhost
    # origin (so a fresh box can mint its first token), reject the network. Behind
    # an untrusted reverse proxy _real_client_host returns "" → fails closed
    # (HF-7); only a peer listed in JARVIS_TRUSTED_PROXIES may vouch for the client
    # through X-Forwarded-For (the legacy JARVIS_TRUSTED_PROXY=1 means loopback only).
    if not _admin_configured():
        if _real_client_host(request) in _LOCALHOSTS:
            submit_auth_event("auth_success", tier="admin", reason="local_bypass", **came_from)
            return
        submit_auth_event("auth_failure", tier="admin", reason="network_disabled", **came_from)
        raise HTTPException(
            status_code=403,
            detail="admin disabled from network — set JARVIS_ADMIN_TOKEN to enable remote access",
        )
    # A credential is configured but none/invalid was supplied. Recovery if every
    # token is lost: the offline `token_store` CLI on the box.
    reason = "invalid" if supplied else _browser_session.AUDIT_REASONS.get(session, "missing")
    _refuse_row(request, "admin", reason, came_from)
    raise HTTPException(status_code=401, detail="admin token required")


# ── User authentication (HF-1) ────────────────────────────────────
# The assistant itself (/chat), personal memory, notes, code execution and
# other user-facing routes must not be reachable unauthenticated on a LAN/Pi.
# Same model as the admin guard, one tier down:
#   - If JARVIS_USER_TOKEN is set, require a matching X-User-Token header.
#     A valid X-Admin-Token also satisfies it (admin is a superset of user).
#   - If it is NOT set, allow only *direct* localhost — so single-user local
#     dev keeps working out of the box, but a networked deployment is locked
#     down until a token is set. Forwarding headers mean we're behind a proxy
#     and request.client.host can't be trusted, so we fail closed there (HF-7).
USER_TOKEN = env_plain("JARVIS_USER_TOKEN").strip()


def _env_user_active() -> bool:
    """True when the static user env token is set AND not superseded by a rotation
    (AUD-6) — the user-tier analog of _env_admin_active."""
    return bool(_user_env_token()) and not get_token_store().env_revoked("user")


def _user_credential_required() -> bool:
    """Whether a user-tier caller must present a credential: one was ever configured.

    The single predicate the HTTP user guard, the MCP transport and the MCP identity
    gate share (review-H273e M1). A token in the environment counts even once rotated
    away or revoked, and so does one the store shows was configured (``_ever_configured``:
    a rotation, a revoke with ``--revoke-env``, an issued token live or expired). Then
    nothing valid may remain and every caller without a credential is refused, rather
    than the hub falling back to the no-credential localhost posture. The admin tier asks
    the same question for its own credentials (``_admin_configured``): where an admin
    credential was ever configured, no local process mints its way back in (review-H273f
    MAJOR-1); where none was, a direct localhost caller is still admin and can mint a user
    token, so this lock binds remote callers only (review-H273g m1)."""
    return bool(_user_env_token()) or _ever_configured("user")


def _guest_credential_ok(supplied: str) -> bool:
    """True if *supplied* is a valid user credential itself: a managed user token, or the
    active static env token."""
    if not supplied:
        return False
    if get_token_store().verify(supplied) == "user":
        return True
    return _env_user_active() and _same_secret(supplied, _user_env_token())


def _user_credential_ok(user_supplied: str = "", admin_supplied: str = "") -> bool:
    """Validate a presented user credential the SAME way ``_user_guard`` does.

    Request-free core of the user identity check, so a non-HTTP caller (the MCP
    in-process mutating-tool path, which has no ``Request``) can enforce the
    identical rule instead of forking it:

      * a valid user-scope token in the managed store, OR
      * a user token matching the active static env token, OR
      * a valid admin credential (admin ⊇ user).

    AUD-6 full-replace: managed tokens are first-class; the static env tokens are
    the bootstrap, revoked once rotated. Only meaningful when
    ``_user_credential_required()`` is True; with no token configured the localhost
    posture applies and no credential is needed."""
    # An admin credential is a superset of user access — accept it too.
    return _guest_credential_ok(user_supplied) or _admin_credential_ok(admin_supplied)


def _separated_guest(request: Request) -> bool:
    """H435: whether this request comes from someone the owner's conversations are kept from:
    signed in with the user token on a hub that also has an owner credential. Where only one
    of the two is configured nobody can be told apart, and the household shares as before."""
    if not (_admin_configured() and _user_credential_required()) or _web_principal(request).admin:
        return False
    from agents.core.session_access import isolation_on

    return isolation_on(orch)


async def _user_guard(request: Request):
    """Authorize a user-facing request or raise 401/403. See USER_TOKEN above.

    H435: a guest's request then runs on the guests' own conversation, never on the one the
    owner's HUD has open."""
    await _authorize_user(request)
    from agents.core import session_access

    apart = _admin_configured() and _user_credential_required()
    session_access.bind_person(session_access.OWNER if _web_principal(request).admin
                               else session_access.HOUSE_GUEST if apart else session_access.UNKNOWN)
    if isinstance(orch, Orchestrator) and _separated_guest(request):
        await session_access.bind_guest(orch)


async def _authorize_user(request: Request):
    user_supplied = request.headers.get("x-user-token", "")
    admin_supplied = request.headers.get("x-admin-token", "")
    came_from = _audit_origin(request)
    if _user_credential_required():
        if _user_credential_ok(
            user_supplied=user_supplied,
            admin_supplied=admin_supplied,
        ):
            reason = "admin_credential" if admin_supplied and not user_supplied else "credential"
            submit_auth_event("auth_success", tier="user", reason=reason, **came_from)
            if user_supplied and admin_supplied:
                _note_wrong_header(request)
            return
        # H509: the owner's browser session admits user routes too (owner ⊇ user), but
        # only where an admin header would (a user credential is configured: HF-1), and
        # only when no header credential was presented — a header is judged on its own.
        session = (await _owner_session_async(request) if not (user_supplied or admin_supplied)
                   else _browser_session.NONE)
        if session == _browser_session.OK:
            submit_auth_event("auth_success", tier="user", reason="session", **came_from)
            return
        if session == _browser_session.CSRF_FAILED:
            raise _csrf_refusal(request, "user", came_from)
        reason = ("invalid" if (user_supplied or admin_supplied)
                  else _browser_session.AUDIT_REASONS.get(session, "missing"))
        _refuse_row(request, "user", reason, came_from)
        raise HTTPException(status_code=401, detail="user token required")
    # No token configured → only localhost may reach user routes. Fails closed
    # behind an untrusted reverse proxy (HF-7); only a peer listed in
    # JARVIS_TRUSTED_PROXIES may vouch for the client through X-Forwarded-For.
    if _real_client_host(request) not in _LOCALHOSTS:
        submit_auth_event("auth_failure", tier="user", reason="network_disabled", **came_from)
        raise HTTPException(
            status_code=403,
            detail="user routes disabled from network — set JARVIS_USER_TOKEN to enable remote access",
        )
    submit_auth_event("auth_success", tier="user", reason="local_bypass", **came_from)
    if admin_supplied:   # a wrong owner secret here still makes the caller a guest
        _note_wrong_header(request)


# ── Rate limiting (HF-2) ──────────────────────────────────────────
# Per-IP HTTP rate limit — defense-in-depth on top of the per-channel gateway
# limiter and the HF-1 auth guard: it dampens DoS and brute-force (e.g. guessing
# a user/admin token) from unauthenticated network clients. Localhost and
# *validly* authenticated requests are exempt, so the single-user HUD is never
# throttled — but a wrong-token attempt is NOT exempt, nor is a wrong owner token
# beside a valid guest one: past the limit each is answered 429. (A stale guest token beside
# the owner's live browser session is: that is the owner.) It is no cap on
# guessing: every token is still compared, because an address that floods the hub
# must not shut out the owner who shares it, so a right one passes after any number of
# wrong ones, and only a long token keeps guessing hopeless. WebSocket upgrades are not
# limited. Fixed 60s window; JARVIS_RATE_LIMIT=0 disables it.
RATE_LIMIT_PER_MIN = env_int("JARVIS_RATE_LIMIT", 120, minimum=0)  # H274: -5 is not "off"
_RATE_WINDOW = 60.0
_RATE_MAX_IPS = 4096
_rate_hits: dict[str, list[float]] = {}


def _client_ip(request: Request) -> str:
    """Best-effort client IP for rate limiting.

    X-Forwarded-For is attacker-controlled unless a trusted reverse proxy sets
    it, so it is honoured only when the socket peer sits inside
    JARVIS_TRUSTED_PROXIES (same trust model as _real_client_host; Hermes
    absorption 5b); otherwise the socket peer, which a direct client cannot
    spoof, is the bucket key. Trusting XFF blindly let any client send
    ``X-Forwarded-For: 127.0.0.1`` to dodge the HF-2 brute-force/DoS throttle
    and rotate everyone's buckets (audit 2026-07-15). Both resolvers recognise
    the same _FORWARDING_HEADERS as "behind a proxy"; the RFC 7239 ``Forwarded``
    header itself is not parsed (named residual) — a trusted proxy that sends
    only that header keys every client on its own address."""
    peer = request.client.host if request.client else ""
    if any(h in request.headers for h in _FORWARDING_HEADERS):
        try:
            if is_trusted_peer(peer):
                return forwarded_client(
                    peer,
                    xff=request.headers.get("x-forwarded-for", ""),
                    x_real_ip=request.headers.get("x-real-ip", ""),
                ) or peer
        except ValueError:
            _warn_malformed_proxy_list_once()
    return peer


#: Scope key: what the limiter's look at the owner cookie found (audit only).
_SESSION_SEEN_KEY = "nerva.owner_session_seen"


def _request_is_authed(request: Request) -> bool:
    """True only if the request carries a *valid* user or admin token, or a live owner
    browser session (H509)."""
    user_supplied = request.headers.get("x-user-token", "")
    admin_supplied = request.headers.get("x-admin-token", "")
    if _user_credential_ok(user_supplied=user_supplied, admin_supplied=admin_supplied):
        return True
    if user_supplied or admin_supplied:
        return False
    session = _owner_session(request)
    scope = getattr(request, "scope", None)
    if isinstance(scope, dict):
        scope[_SESSION_SEEN_KEY] = session   # for the limiter's row, not for a decision
    return session == _browser_session.OK


def _owner_beside_a_stale_guest(request: Request) -> bool:
    """A live owner session came with a guest token the hub does not know: a browser keeps the token it was
    once given. The owner is not counted for it. A wrong owner secret beside the session is still a guess.
    Only the limiter asks this; every guard judges the header as before."""
    if not request.headers.get("x-user-token") or request.headers.get("x-admin-token"):
        return False
    return _owner_session_ok(request)


def _rate_limited(ip: str, now: float) -> bool:
    """Record a hit for *ip*; return True once it exceeds the per-minute limit."""
    hits = _rate_hits.get(ip)
    if hits is None:
        if len(_rate_hits) >= _RATE_MAX_IPS:
            _rate_hits.clear()  # crude cap — bounds memory under X-Forwarded-For spoofing
        hits = _rate_hits[ip] = []
    cutoff = now - _RATE_WINDOW
    hits[:] = [t for t in hits if t >= cutoff]
    hits.append(now)
    return len(hits) > RATE_LIMIT_PER_MIN


orch: Orchestrator = None
gateway: Gateway = None


@asynccontextmanager
async def _turn_lease(orchestrator, session_id=None, *, side_question=False):
    """The session's turn lease (Hermes absorption 0.5) — a no-op for a stand-in without one.

    A ``/btw`` side question (H414) holds no lease: it reads a snapshot and writes nothing,
    and it exists to be asked while the main turn is still running."""
    lease = getattr(orchestrator, "turn_lease", None)
    if lease is None or side_question:
        yield True
        return
    async with (lease(session_id) if session_id is not None else lease()) as acquired:
        yield acquired


def _telegram_command_menus(orch):
    """H057: (everyone's Telegram menu, (owner chat, owner's menu) | None) from the
    registry: user-tier commands for everyone, and in the owner's chat every command, then
    the owner's quick commands, bundles and skills, in the order the chat looks a name up."""
    from agents.core.channels.outbound import _owner_chat_id
    from agents.core.commands import ADMIN, Principal, telegram_menu

    registry = orch.commands
    commands = registry.commands()
    # Review nit: the default menu is what a guest may run here, in a DM and in a group
    # (the owner's allow-lists, H058), never every user-tier command.
    guest = [{c.name for c in registry.visible(Principal(channel="telegram", admin=False, scope=scope))}
             for scope in ("dm", "group")]
    everyone = telegram_menu([c for c in commands if c.tier != ADMIN and c.name in guest[0] & guest[1]])
    raw = _owner_chat_id(orch)
    # Only a private chat (a positive id): an owner chat that is a group would show the
    # owner's commands to everyone in it.
    owner = (int(raw), telegram_menu(commands)) if raw.isdigit() and int(raw) > 0 else None
    if owner is not None and getattr(orch, "skills", None) is not None:
        from agents.core.channels.skill_menu import project_shortcut_menu, project_skill_menu

        menu = owner[1]
        menu.extend({"command": entry.name, "description": entry.description} for entry in
                    project_shortcut_menu(registry, slots=100 - len(menu), taken=orch._command_name_taken))
        projected = project_skill_menu(
            orch.skills, platform="telegram", slots=100 - len(menu),
            taken=orch._command_name_taken, reserved=(row["command"] for row in menu),
        )
        menu.extend({"command": entry.name, "description": entry.description}
                    for entry in projected.entries)
    return everyone, owner


def _telegram_inline_catalogue(orch, uid: int) -> tuple:
    """H682: what this Telegram user may run in their direct chat with the bot, uncapped. An inline
    query names no chat, so a person is judged as in their own: the owner's rule stays the one of a
    message (``Orchestrator._channel_principal``)."""
    from agents.core.command_discovery import catalogue
    from agents.core.owner_language import one_answer
    from agents.core.skills import switches

    token = switches.bind_turn_channel("telegram")
    try:
        with one_answer():
            found = catalogue(orch, orch._channel_principal("telegram", str(uid), uid, "private"))
    finally:
        switches.reset_turn_channel(token)
    return found.entries if found is not None else ()


def _telegram_allowed_user_ids() -> list[int]:
    """Owner Telegram user ids from TELEGRAM_ALLOWED_USER_IDS (comma-separated).

    An empty list is a real and correct configuration — pairing (H12.19) is the mechanism
    that admits senders, and this is the belt to its braces. What was NOT correct is the
    previous state, in which the list could never be populated at all, so the guards
    consulting it were decorative.

    A non-numeric entry is dropped with a warning rather than raising: a typo in one id
    must not silently widen the allowlist to everyone, and must not take the bot down
    either.
    """
    raw = os.environ.get("TELEGRAM_ALLOWED_USER_IDS", "").strip()
    if not raw:
        return []
    ids: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(int(part))
        except ValueError:
            logger.warning("TELEGRAM_ALLOWED_USER_IDS: ignoring a non-numeric entry")
    return ids


def _channel_open_timeout(orch) -> float:
    from agents.core.channels.connect_deadline import (
        CONNECT_TIMEOUT_SETTING,
        DEFAULT_CONNECT_TIMEOUT,
        channel_connect_timeout,
    )
    return channel_connect_timeout(orch.get_setting(CONNECT_TIMEOUT_SETTING, DEFAULT_CONNECT_TIMEOUT))


def _inbound_audit(orch):
    """H111: the row a rule that left a message unanswered writes, without holding the poll loop."""
    from agents.core.security.types import SecurityEvent, SecurityEventType

    def write(preview: str, action: str) -> None:
        event = SecurityEvent(event_type=SecurityEventType.AUDIT_LOG, timestamp=time.time(),
                              content_preview=preview, action_taken=action)
        asyncio.get_running_loop().run_in_executor(None, orch.audit.log, event)

    return write


def _build_web_channel(gateway) -> WebChannel:
    gateway.register_channel("web")
    channel = WebChannel(handler=gateway.route)
    channel.pre_turn_interrupt = gateway.pre_lane_interrupt
    return channel


def _build_voice_channel(orch, gateway) -> VoiceChannel:
    """The voice channel with the wake words set now (H118)."""
    from agents.core.settings_db import get_value

    gateway.register_channel("voice")
    channel = VoiceChannel(handler=gateway.route, wake_words=get_value("general", "wake_words", ["jarvis", "hub"]))
    channel.pre_turn_interrupt = gateway.pre_lane_interrupt
    channel.stop_turn = orch.stop_spoken_turn
    channel.addressed = orch.router.addressed_by      # H533: a wake word can be an agent's name
    return channel


def _build_telegram_channel(orch, gateway, token: str) -> TelegramChannel:
    """The Telegram channel as this hub runs it, with the settings in effect now."""
    # SEC-B3 (adversarial audit 2026-07-25): this was constructed with no
    # allowed_user_ids, so `self.allowed_users == []` and BOTH `if self.allowed_users
    # and ...` guards inside the channel were unreachable no-ops. The security-wave
    # plan specified TELEGRAM_ALLOWED_USER_IDS parsing; it was never implemented, so
    # the code read as guarded and was not.
    channel = TelegramChannel(
        token=token, handler=gateway.route,
        connect_timeout_seconds=_channel_open_timeout(orch),
        pending_reply_handler=gateway.route_pending,
        pending_callback_handler=gateway.route_pending_callback,
        pre_turn_interrupt=gateway.pre_lane_interrupt,
        pre_turn_refused=gateway.pre_lane_refused,
        allowed_user_ids=_telegram_allowed_user_ids(),
        group_policy=GroupPolicy.from_env(os.environ),
        # The one SenderPairing this process holds: the object the gateway gates
        # on and the pairing router mints/revokes deeplinks from. A channel that
        # opened its own store over the same file would resurrect spent links —
        # a `/start <token>` redeemed here came back on the owner's next save.
        pairing=gateway.pairing,
        inbound=gateway.inbound,        # H111: one set of rules, and one count of what they ignored
    )
    # G16 (H070): a MEDIA: attachment crosses the Action Kernel when it is on.
    from agents.core.kernel.binding import make_action_kernel
    channel.media_kernel = make_action_kernel(orch)
    # H107: a file the kernel leaves to the owner waits as an approval of its own.
    channel.media_request = lambda chat, item, **place: orch.channel_replies.request_file(
        "telegram", chat, item, **place)
    channel.is_owner_chat = lambda chat: orch._channel_principal("telegram", str(chat), chat).admin
    channel.is_reset_text = lambda text: orch._reset_trigger(text)     # H116: an old one of these starts nothing
    channel.command_menu = lambda: _telegram_command_menus(orch)
    channel.inline_catalogue = lambda uid: _telegram_inline_catalogue(orch, uid)
    return channel


def _refresh_telegram_channel(orch, channel: TelegramChannel) -> None:
    """H017: give a channel that is about to be reopened the settings it was built with, as
    they are now. Its token and its proxy are read when it opens."""
    channel.adopt_settings(allowed_user_ids=_telegram_allowed_user_ids(),
                           group_policy=GroupPolicy.from_env(os.environ),
                           connect_timeout_seconds=_channel_open_timeout(orch))


def _log_known_compromised_releases() -> None:
    """H500: log each unacknowledged known-compromised release installed in this interpreter,
    at every start (each restart) until the owner acknowledges it. Offline and read-only. A
    check that cannot run, its module failing to import included (it needs ``packaging``),
    says so in the log and never stops the start."""
    try:
        from agents.core.security import dep_audit

        dep_audit.log_startup_advisories()
    except Exception as exc:
        logging.getLogger("jarvis.security.advisories").warning(
            "security advisory: the known-compromised release check could not run (%s)", type(exc).__name__)


async def _start_activation_clock() -> None:
    """GAP-0: an install the bootstrap did not make (a container, a packaged app, an older
    one) counts from this start, marked as inferred. An existing clock is kept. A measure
    never stops the hub."""
    from agents.core import first_action

    try:
        await asyncio.to_thread(first_action.infer_install_at_boot)
    except Exception as exc:
        logger.warning("the activation clock could not be started (%s)", type(exc).__name__)


@asynccontextmanager
async def lifespan(application: FastAPI):
    global orch, gateway
    # H273: the .env files come first, before anything the start reads (the boot
    # guards, the data home, logging, the orchestrator with its audit log, memory and
    # router), so a value there is in effect for all of it. serve.py has already loaded
    # them when it is the entry; the first load in a process is the only one.
    from agents.core.env_provenance import load_hub_env
    load_hub_env()
    from agents.core.routers.status import profile_scope
    application.state.runtime_profile = profile_scope(os.environ)
    # Keys and choices the owner set in the HUD's Integrations panel (encrypted secret
    # store): applied after the .env files, only where they left a name unset (.env wins).
    from agents.core.integration_keys import apply_stored as _apply_integration_keys
    _apply_integration_keys()
    # G21: the channels' plain settings set in the HUD's Channels panel (settings DB),
    # likewise only where .env left a name unset, before the channels are wired below.
    from agents.core.channel_config import apply_stored as _apply_channel_config
    _apply_channel_config()
    # H254: provider and bot keys the owner bound to a password manager or vault. Filled
    # before the front-door check and the router, so both see the key in effect; a bound
    # name with no value at its source reads as unset, never as an older copy.
    from agents.core.security.secret_sources import hub as secret_hub
    await secret_hub.open_leases()
    # O26-P0.6 (F6): the fail-closed boot guards (unauthenticated external
    # bind, hardened-profile preconditions) used to run only in serve.py — a
    # raw `python -m uvicorn agents.web:app` start silently skipped them.
    # They run here so every entry point enforces the same posture.
    from core.boot_guards import enforce_boot_posture
    enforce_boot_posture()
    # H504: a CA variable that is set but cannot be trusted as written stops the start
    # here, named with its repair — not as an unnamed FileNotFoundError on a model call.
    from agents.core.tls_trust import enforce_ca_environment
    enforce_ca_environment()
    from agents.core import outbound
    outbound.say_at_start()     # H281: which way out, or why nothing gets out
    # H689: one hub per data root whatever the entry (serve.py has already taken it; a bare
    # `uvicorn agents.web:app` from docker-compose or CI takes it here).
    from agents.core import install_identity
    install_identity.acquire_hub_lock()
    # Packaged installs / $JARVIS_USER_HOME: scaffold the owner's data folder
    # (Documents/Jarvis — README, .env, memory/, skills/, souls/) BEFORE any
    # store opens under the data root. Idempotent no-op in a plain dev checkout.
    from core.paths import ensure_user_home
    scaffolded_home = ensure_user_home()
    setup_logging()
    # H010: only serve.py applies a staged in-place restore (at boot, before this module
    # is imported); a raw-uvicorn start, or one where it was deferred, says it still waits.
    from agents.core import backup as _backup
    restore_waiting = _backup.unapplied_restore_warning()
    if restore_waiting:
        logger.warning(restore_waiting)
    # H501: say once, in the log, when the host itself is set up dangerously (root,
    # sshd passwords, a container's data root not on a volume). Read-only, never blocks.
    from agents.core import host_posture
    await asyncio.to_thread(host_posture.log_startup)
    # H500: a known-compromised release installed in this interpreter is logged at every
    # start (each restart) until the owner acknowledges it. Offline, read-only, never blocks,
    # even when the check itself cannot load.
    await asyncio.to_thread(_log_known_compromised_releases)
    from agents.core import safe_mode
    if safe_mode.enabled():
        logger.warning(
            "SAFE MODE: only shipped skills, personas and schedules load; saved MCP servers, "
            "acquired packages, plugins and their grants, outbound webhooks, memory in prompts, "
            "owner jobs and loosened settings are left out (JARVIS_SAFE_MODE)"
        )
    if scaffolded_home is not None:
        logger.info("User data home: %s", scaffolded_home)
    await _start_activation_clock()
    # SEC-4 / audit F-08: warn when private runtime state lives inside the git
    # checkout (accidental commit/zip/share risk). Set JARVIS_HOME to relocate it.
    from core.paths import data_root, is_inside_repo
    if is_inside_repo():
        logger.warning("Runtime state is inside the git checkout (%s) — set JARVIS_HOME "
                       "to store it outside the repo.", data_root())
    # H495: what a hub wrote before it masked credentials, before a store of this one reads its file.
    from agents.core.security import earlier_text
    await asyncio.to_thread(earlier_text.before_stores, data_root())
    config = JarvisConfig()
    orch = Orchestrator(config)

    from core.channel_inbox import ChannelInboxStore
    from agents.core.settings_db import get_value
    bind_external_orchestrator_attribute(
        orch, "channel_inbox", ChannelInboxStore()
    )
    gateway = Gateway(
        handler=orch.channel_handler,
        pending_handler=orch.channel_pending_handler,
        pending_callback_handler=orch.channel_pending_callback,
        interrupt_handler=orch.interrupt_channel_message,
        command_probe=orch.command_refused_here,        # H058: a refused command skips the lane
        pairing=getattr(orch, "sender_pairing", None),
        inbox_store=orch.channel_inbox,
        command_source_adapter=lambda: (getattr(orch, "channels", None) or {}).get("telegram"),
        inbound=InboundPolicy(
            is_owner=lambda channel, sender, chat: orch._channel_principal(channel, sender, chat).admin,
            audit=_inbound_audit(orch)),
    )
    gateway.set_rate_limit(int(safe_mode.get_value("channels", "rate_limit", 10)))  # /admin → channels.rate_limit (H490)
    # /admin → channels.<id>_enabled: a channel the owner turned off is not wired (H151)
    web_enabled, voice_enabled, telegram_enabled = (
        bool(get_value("channels", f"{name}_enabled", True)) for name in ("web", "voice", "telegram"))
    gateway.register_channel("telegram")

    await orch.load_agents()

    # H691: say which proxies ended up trusted — Nerva's list with its warnings, and
    # uvicorn's own proxy-header layer when it believes anyone. The import-time read
    # is silent (setup_logging() did not exist yet); the environment is now final
    # (.env loaded, both allowlists checked), so this is where it is said, once.
    announce_trusted_proxies()

    # Load MCP servers from settings DB
    _load_mcp_config()
    # H556 — reconnect/keepalive supervisor; JARVIS_MCP_AUTOCONNECT also connects every
    # saved server in the background, in parallel and bounded (boot never waits on one).
    try:
        orch.mcp.start(autoconnect=env_flag("JARVIS_MCP_AUTOCONNECT", False))
    except Exception:
        logger.warning("MCP supervisor not started", exc_info=True)

    orch.checkpoints.create_session_record(
        orch.session_id,
        agent_id="orchestrator",
        metadata={"source": "web", "agents": len(orch.agents)},
    )

    build_web = functools.partial(_build_web_channel, gateway)
    build_voice = functools.partial(_build_voice_channel, orch, gateway)
    if web_enabled:
        await orch.register_channel(build_web())
    else:
        logger.warning("Web chat channel disabled (/admin → channels.web_enabled)")
    if voice_enabled:
        await orch.register_channel(build_voice())
    else:
        logger.warning("Voice channel disabled (/admin → channels.voice_enabled)")

    # H017, H118: the owner can also start each channel later, without a restart
    # (POST /api/admin/channels/{channel_id}/activate): the same functions build them.
    build_telegram = functools.partial(_build_telegram_channel, orch, gateway)
    application.state.inbound_policy = gateway.inbound      # H111: what GET /api/admin/channels/rules shows
    application.state.channel_wiring = {
        "telegram": (build_telegram, functools.partial(_refresh_telegram_channel, orch), asyncio.Lock()),
        "web": (build_web, None, asyncio.Lock()), "voice": (build_voice, None, asyncio.Lock())}

    # H254: bound to an external source that has no value now, the channel is wired all the
    # same: it stays closed, says why, and opens when the source answers.
    tg_token = env_str("TELEGRAM_BOT_TOKEN")
    if not telegram_enabled:
        logger.warning("Telegram channel disabled (/admin → channels.telegram_enabled)")
    elif tg_token or secret_hub.supplied_elsewhere("TELEGRAM_BOT_TOKEN"):
        telegram_ch = build_telegram(tg_token)
        await orch.register_channel(telegram_ch)
        logger.info("Telegram channel wired with bot token")
    else:
        logger.warning("TELEGRAM_BOT_TOKEN not set — telegram channel disabled")

    # H091: the messengers of extension packages that the owner turned on.
    from agents.core.channels.packages import PackagedChannels
    application.state.packaged_channels = packaged = PackagedChannels(orch, gateway)
    try:
        packaged.restore()
    except Exception:       # a package's channel must not keep the hub from starting
        logger.exception("The channels of extension packages could not be restored")

    # H534: the port for the satellites the owner paired; it opens by itself when the owner says so.
    from agents.core.voice.room_voice import RoomVoice
    application.state.room_voice = None
    try:
        application.state.room_voice = rooms = RoomVoice(orch.satellite_hub, gateway.route)
        rooms.start()
    except Exception:       # a file of theirs must not keep the hub from starting
        logger.exception("Room satellites could not be started")

    # H222: before a channel can open the microphone, whether or not a page is ever opened.
    from agents.core.voice import cue as mic_cue
    mic_cue.CUE.start()

    # H677: the first message must not race a cold model. Wait for the boot warm-up —
    # bounded by system.startup_warmup_timeout_seconds — before any channel opens.
    from agents.core.lifecycle_budget import WARMUP_SETTING, gate_warmup, warmup_timeout
    await gate_warmup(getattr(orch, "_warmup_task", None),
                      warmup_timeout(get_value(*WARMUP_SETTING.split(".", 1), 20)))
    await orch.start_channels()
    # A fixed owner notice is considered only after live bot identity is known.
    from agents.core.hub_restart_apply import after_boot as restart_after_boot
    await restart_after_boot(orch)
    logger.info(
        f"Jarvis Beta ready — {orch.llm_router.name}, "
        f"{len(orch.agents)} agents, {list(orch.channels.keys())} channels, "
        f"{list(orch.skills.skills.keys())} skills"
    )
    # H161 — the memory/disk watch: read what the last run left (a suspected OOM
    # restart) and mark this run as not yet cleanly stopped.
    from agents.core import resource_pressure
    resource_pressure.monitor().start()
    # H624: after an update's restart, check that this hub serves the new commit and roll
    # the update back when it does not (a background check; a no-op with no update in flight).
    from agents.core import hub_update_apply
    hub_update_apply.on_boot()
    # H302: a background program that an unclean end of the last hub left running is ended now.
    if getattr(orch, "processes", None) is not None:
        try:
            await asyncio.to_thread(orch.processes.recover)
        except Exception:  # what an earlier hub left must not keep this one from starting
            logger.exception("Background programs of an earlier hub could not be settled")
        try:
            await orch.processes.resume()     # H588: those on other machines went on without the hub
        except Exception:
            logger.exception("Background programs on other machines could not be followed again")
    # Nerva Workspace: say now, not at the first sign-in, when this hub's audit key is not
    # the trail's (it then refuses every write with 503; reads the database read-only).
    from agents.core.workspace import audit as workspace_audit
    try:
        workspace_audit.startup_key_check()
    except Exception:  # a diagnostic must never keep the hub from starting
        logger.exception("Nerva Workspace audit key check failed")
    # Nerva Workspace: scheduled reports + housekeeping (a no-op tick while the workspace
    # is off; NERVA_WORKSPACE_SCHEDULER=0 keeps it from starting at all).
    from agents.core.workspace import scheduler as workspace_scheduler
    workspace_scheduler.start_background()
    earlier = earlier_text.Behind(data_root(), orch.checkpoints).start()
    from agents.core.memory import vault_sync
    vault_stop = asyncio.Event()
    vault_worker = asyncio.create_task(vault_sync.watch(vault_stop), name="vault-live-index")
    from agents.core.kernel import dogfood
    kernel_evidence = asyncio.create_task(dogfood.watch(), name="kernel-evidence")
    secret_watch = secret_hub.follow(lambda: orch)
    room_copies = (asyncio.create_task(orch.room_follow.watch(), name="room-copies")          # H245
                   if getattr(orch, "room_follow", None) is not None else None)
    peer_answers = (asyncio.create_task(orch.a2a_outbound.watch(orch.a2a_tasks), name="peer-answers")      # H246
                    if getattr(orch, "a2a_outbound", None) is not None else None)
    from agents.core.outbound_webhooks import OUTBOUND
    await OUTBOUND.start(orch)                                          # H409
    from agents.core import hub_idle
    until_idle = asyncio.create_task(hub_idle.watch(orch), name="until-idle") if hub_idle.wanted() else None
    # H283: systemd's READY/STOPPING are not sent from here — uvicorn binds the port
    # only after this startup returns; serve.py's NotifyingServer sends them.
    # H563: A2A's own port (JARVIS_A2A_PORT), beside the hub's; nothing opens without it.
    from agents.core import a2a_listener
    from agents.core.routers import a2a as a2a_routes
    async with a2a_listener.beside(application, lambda: a2a_routes._get_a2a_registry()):
        with profile_endpoint.publish(application.state, os.environ, env_int("JARVIS_PORT", 8080),
                                      installation=install_identity.install_id()):
            yield
            # Record clean shutdown before even the endpoint file cleanup can block.
            resource_pressure.monitor().stop()
    await OUTBOUND.stop()
    for ends in (until_idle, room_copies, peer_answers):
        if ends is not None:
            ends.cancel()
            await asyncio.wait({ends})
    from agents.core import chat_reconnect
    await chat_reconnect.cancel()
    await asyncio.to_thread(earlier.stop)
    vault_stop.set()
    await vault_worker
    secret_watch.cancel()
    await asyncio.wait({secret_watch})
    # Before the orchestrator closes: in-flight workspace report runs use its model router.
    try:
        await workspace_scheduler.stop_background()
    except Exception:  # a workspace fault must not keep the hub from closing and unlocking
        logger.exception("Nerva Workspace scheduler did not stop cleanly")
    from agents.core.hermes_runtime.service import get_service as get_hermes_runtime
    await get_hermes_runtime().stop()
    # H055: no language server (third-party code) outlives the hub.
    try:
        from agents.core.codeintel.lsp import get_manager as _lsp_manager
        await _lsp_manager().shutdown()
    except Exception:
        logger.exception("language servers did not stop cleanly")
    from agents.core import power
    power.KEEP_AWAKE.release_all()   # H182: no power assertion outlives the hub
    from agents.core.ambient.runtime import close_ambient_runtimes
    close_ambient_runtimes()
    # Symmetric lifecycle: stop channels and release the globals so a closed app
    # context (e.g. a TestClient context manager in tests) does not leak a live
    # orchestrator into the next caller. Guarded because multiple app contexts
    # share these module globals and a prior teardown may have cleared them.
    application.state.channel_wiring = {}      # H017: nothing is connected to a hub that is closing
    application.state.inbound_policy = None
    application.state.packaged_channels = None
    if application.state.room_voice is not None:
        await application.state.room_voice.stop()
        application.state.room_voice = None
    if orch is not None:
        await orch.stop_channels()
    packaged.close()
    await asyncio.to_thread(mic_cue.CUE.stop)    # H222: after the microphone is closed, not before
    if orch is not None:
        # BUG-7 / NEW-1: release pooled httpx clients (LLM backends), MCP
        # sessions and the autonomy sqlite queue so a closed app context
        # (e.g. a TestClient context manager) does not leak them.
        await orch.aclose()
    await asyncio.to_thread(OUTBOUND.close)
    secret_hub.leases.stop()
    orch = None
    gateway = None
    kernel_evidence.cancel()               # last: closing the orchestrator can still decide something
    with contextlib.suppress(asyncio.CancelledError):
        await kernel_evidence
    install_identity.release_hub_lock()   # H689: the root is free once this hub has stopped


from agents import __version__ as _APP_VERSION  # CDX-4: single-source the version
from agents.core import storage_failure
from core.web_base_path import configured_root_path, render_ui_html, RootPathRoutingMiddleware

app = FastAPI(root_path=configured_root_path(), title="Nerva", version=_APP_VERSION, lifespan=lifespan)
app.add_middleware(RootPathRoutingMiddleware)
app.add_middleware(storage_failure.StorageFailureMiddleware)   # H210: a failed write names a full disk
# H691: the scheme a listed proxy states is added further down, just outside _rate_limit.

# CORS (HF-2): same-origin only by default — with no header the browser blocks
# cross-origin reads, which is what we want. Set
# JARVIS_CORS_ORIGINS=https://a.example,https://b.example to allow specific
# origins (e.g. a site hosting an embedded widget). Empty = unchanged behaviour.
# AUD-18/F30: the list is VALIDATED before it reaches the middleware. A browser
# matches Origin exactly, so a malformed entry ("example.com", a trailing slash)
# silently never matches — the operator reads the config as enabled while it does
# nothing. Rejected entries are logged with the reason instead of being dropped
# in silence, and CORS is only installed when something usable survives.
_cors_configured = env_list("JARVIS_CORS_ORIGINS")
_cors_origins, _cors_rejected = normalize_cors_origins(_cors_configured, allow_credentials=True)
for _bad in _cors_rejected:
    logger.warning("Ignoring JARVIS_CORS_ORIGINS entry %s — %s", _bad["value"], _bad["reason"])
if _cors_configured and not _cors_origins:
    logger.warning(
        "JARVIS_CORS_ORIGINS was set but no entry was usable — CORS is NOT enabled. "
        "Origins must look like https://host[:port] with no path or trailing slash."
    )
if _cors_origins:
    # Path-scoped: /api/workspace* and /workspace* never get CORS headers (Nerva Workspace
    # spec §6) — its cookie is SameSite=Lax, so a listed same-site origin could read it.
    from agents.core.workspace.http import WorkspaceExemptCORSMiddleware
    app.add_middleware(
        WorkspaceExemptCORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=list(CORS_METHODS),
        allow_headers=list(CORS_HEADERS),
    )


@app.exception_handler(JarvisError)
async def jarvis_error_handler(request: Request, exc: JarvisError):
    log_error(logger, exc.code, **exc.meta)
    return _nocache_json(exc.to_dict(), status_code=400)


@app.exception_handler(SecurityBlockError)
async def security_block_handler(request: Request, exc: SecurityBlockError):
    # CWE-209: the block reason (already logged above with full detail) can name
    # the matched scanner rule / redacted content — never echo it to the client.
    log_error(logger, E_SECURITY_BLOCKED, reason=str(exc))
    return _nocache_json(
        {"code": "JARVIS-SECURITY-001", "category": "security", "severity": "warning",
         "message": "Security policy blocked this request"},
        status_code=403,
    )


from agents.core.managed_scope import ManagedRefused  # noqa: E402


@app.exception_handler(ManagedRefused)
async def managed_refused_handler(request: Request, exc: ManagedRefused):
    """G1 — a configuration write the administrator's managed layer refuses, from any
    route: 409 naming the managed file, audited (a route that maps it itself answers first)."""
    from agents.core.managed_scope import audit_refusal

    await asyncio.to_thread(audit_refusal, exc, f"{request.method} {request.url.path}")
    return _nocache_json(exc.payload(), status_code=409)


@app.exception_handler(Exception)
async def generic_error_handler(request: Request, exc: Exception):
    log_error(logger, E_INTERNAL_UNEXPECTED, component="web", detail=str(exc), exc=exc)
    if await storage_failure.caused(request.method, exc):   # H210: the owner can act on this one
        answer = _workspace_errors.error_response(_workspace_errors.WorkspaceError(
            "storage_full", storage_failure.MESSAGE, storage_failure.STATUS)
        ) if _workspace_errors.is_workspace_path(request) else _nocache_json(
            storage_failure.payload(), status_code=storage_failure.STATUS)
        answer.headers[storage_failure.HEADER] = "1"
        return answer
    if _workspace_errors.is_workspace_path(request):
        # The workspace UI reads every failure as {"error", "message"} (spec §7).
        return _workspace_errors.error_response(
            _workspace_errors.WorkspaceError("internal_error", "Internal server error", 500))
    return _nocache_json(
        {"code": "JARVIS-INTERNAL-001", "category": "internal", "severity": "error", "message": "Internal server error"},
        status_code=500,
    )


from fastapi.exceptions import RequestValidationError  # noqa: E402

from agents.core.workspace import errors as _workspace_errors  # noqa: E402

app.add_exception_handler(
    _workspace_errors.WorkspaceError, _workspace_errors.workspace_error_handler,  # type: ignore[arg-type]
)


@app.exception_handler(RequestValidationError)
async def chat_reference_validation_handler(request: Request, exc: RequestValidationError):
    """Redact reference input before delegating to Workspace or FastAPI validation."""
    # The matched route uses the logical path even under a configured root path.
    path = getattr(request.scope.get("route"), "path", None)
    if path == "/sessions/import":
        # Union validation errors can otherwise echo a whole private transcript.
        return _nocache_json({"detail": "invalid_import"}, status_code=422)
    if path == "/api/kanban/board-note/preview":
        return _nocache_json({"detail": "invalid_board_reference"}, status_code=422)
    if path in {"/chat", "/chat/stream"}:
        body = exc.body if isinstance(exc.body, dict) else {}
        if "workshop_source" in body:
            return _nocache_json({"detail": "invalid_workshop_source"}, status_code=422)
        if "board_references" in body:
            return _nocache_json({"detail": "invalid_board_reference"}, status_code=422)
        if "history_reference" in body or any("history_reference" in error.get("loc", ()) for error in exc.errors()):
            return _nocache_json({"detail": "invalid_history_reference"}, status_code=422)
        if "require_full_attachments" in body:
            return _nocache_json({"detail": "invalid_attachment"}, status_code=422)
    return await _workspace_errors.validation_error_handler(request, exc)


HERE = Path(__file__).parent / "web"
_start_time = time.time()

# Live polling endpoints return per-request data (system stats, agent status);
# tell the browser and any intermediary not to cache stale snapshots (IMP-2).
_NO_STORE_PATHS = {
    "/status", "/dashboard", "/api/agents", "/tasks", "/ticker",
    "/api/cognition", "/api/oauth/status", "/api/oracle/status", "/api/oracle/conflicts",
    "/api/trust/status", "/api/media/session", "/api/media/devices",
    "/api/self-improvement/status", "/api/swarm/summary", "/api/presence/owner",
    "/api/system-map",
    "/api/ops/estop",
    "/api/status/slots",   # H019: who holds the turn slots, read by `nerva status`
}


@app.middleware("http")
async def _no_store_for_polling(request: Request, call_next):
    # The CLI checks a content-free probe first. Check again on the actual
    # request in case another profile has taken over the port in between.
    expected = request.headers.getlist(profile_endpoint.HEADER)
    if expected:
        current = getattr(request.app.state, "profile_run", None)
        if expected == ["probe"] and request.method == "GET" and request.url.path == "/healthz":
            response = await call_next(request)
            if (current and _real_client_host(request) in _LOCALHOSTS
                    and not getattr(request.state, "untrusted_host", True)):
                response.headers[profile_endpoint.HEADER] = current
                response.headers[profile_endpoint.KEY_HEADER] = (
                    "owner" if _admin_configured() else "user" if _user_credential_required() else "none")
            response.headers["Cache-Control"] = "no-store"
            return response
        # H510: under a Host this box does not answer to, no run ID matches. A match
        # told a page on a rebound name whether the default profile is the one running.
        if (not current or expected != [current]
                or getattr(request.state, "untrusted_host", True)):
            return JSONResponse({"error": "profile_changed"}, status_code=409,
                                headers={"Cache-Control": "no-store"})
    response = await call_next(request)
    if request.url.path in _NO_STORE_PATHS:
        response.headers["Cache-Control"] = "no-store"
    elif request.url.path == "/api/curator" or request.url.path.startswith("/api/curator/"):
        # Include guard/validation failures before a curator handler can emit its
        # private response; preserve the handler's stronger nocache projection.
        if "no-store" not in response.headers.get("Cache-Control", "").lower():
            response.headers["Cache-Control"] = "no-store"
    return response


# H23.11/AUD-17: machine-facing endpoints a supervisor or monitor polls — the
# liveness/readiness probes (LB / systemd / Docker HEALTHCHECK) and the Prometheus
# /metrics scrape. They are unauthenticated by design and frequently arrive from a
# non-localhost peer (reverse-proxy / docker-bridge gateway / monitoring host), so
# they must bypass the unauthenticated per-IP throttle — otherwise unrelated load
# from that same source IP could 429 a probe and make a load balancer evict a
# perfectly healthy instance (the opposite of the operability goal).
_PROBE_PATHS = {"/healthz", "/readyz", "/metrics"}
_HOST_EXEMPT_PROBES = {"/healthz", "/readyz"}

# Nerva Workspace (/api/workspace/*, /workspace*) is not counted here: it serves many
# people of one company, often behind one NAT address, and enforces its own per-account
# and per-IP throttles (docs/business/WORKSPACE_PILOT_SPEC.md §6 "Rate limits").
_WORKSPACE_PREFIXES = ("/api/workspace", "/workspace")


def _is_workspace_path(path: str) -> bool:
    """True for the workspace app and API (logical path: the root path is stripped)."""
    return any(path == prefix or path.startswith(prefix + "/") for prefix in _WORKSPACE_PREFIXES)


#: Open routes that judge a secret of their own: the tier and surface of the row for a request
#: the limiter refuses before they see it, as the route itself would write them.
_OWN_DOORS = (
    ("/api/auth/", "admin", ""), ("/api/mcp/server/rpc", "user", "mcp"), ("/v1/", "user", ""),
    ("/api/channels/pairing/request", "user", "pairing"),
    ("/api/webhooks/", "service", "webhook"), ("/api/a2a/task", "service", "a2a"),
    ("/api/room-peers/peer/", "service", "room_peer"), ("/api/widget/", "service", "widget"),
    ("/api/media/screen/", "service", "media_screen"),
    ("/api/oauth/", "service", "oauth"),
    ("/api/security/capabilities/check", "service", "capability"),
    ("/api/backup/", "service", "backup"),
    ("/ui-plugins/frame/", "service", "plugin_frame"),
)


def _over_limit_row(request: Request, wrong: str, authed: bool) -> None:
    """The row of a request the limiter answers with 429 (H512): merged and counted, so a
    flood is one row a minute for each address and reason, and no guess goes uncounted.

    ``invalid`` when a header secret was compared and is wrong; what the owner cookie's
    guard would say when one was sent; else ``throttled``. The tier is the one the route's
    guard writes (``user`` on a page anyone may open); a wrong owner secret beside a valid
    guest token is a guess at the owner."""
    guard = route_tier(app, request)
    door, surface = next(((tier, surface) for prefix, tier, surface in _OWN_DOORS
                          if not guard and request.url.path.startswith(prefix)), ("", ""))
    if wrong:
        surface = "mcp" if surface == "mcp" else ""   # the other doors do not read these headers
        tier = "user" if not authed and (guard == "user" or surface) else wrong
        reason = "invalid"
    else:
        cookie = _browser_session.AUDIT_REASONS.get(request.scope.get(_SESSION_SEEN_KEY, ""))
        tier, reason = guard or door or ("admin" if cookie else "user"), cookie or "throttled"
    if surface:
        request.scope[AUDIT_SURFACE_KEY] = surface
    submit_auth_event("auth_failure", tier=tier, reason=reason, merge=True,
                      **_audit_origin(request))


def _carries_a_waiting_ticket(request: Request) -> bool:
    """H162: a browser saves a backup with a one-use ticket in the body and no header to show,
    so the limiter cannot tell it from a stranger. Past the limit the route still judges the
    ticket, but only while the owner has one waiting (at most a minute)."""
    return (request.method == "POST" and request.url.path == "/api/backup/download"
            and DOWNLOAD_TICKETS.waiting())


@app.middleware("http")
async def _rate_limit(request: Request, call_next):
    """HF-2: throttle unauthenticated network clients (DoS / token brute-force).

    It compares the header secrets and the owner cookie to decide who is exempt, so each
    wrong one leaves a row here when no guard writes it (H512): on a 429, and on a route
    without a guard. A wrong owner secret counts against the address although a valid guest
    token came with it. A stale guest token beside a live owner session does not."""
    if (RATE_LIMIT_PER_MIN > 0 and request.url.path not in _PROBE_PATHS
            and not _is_workspace_path(request.url.path)):
        ip = _client_ip(request)
        # The exemption follows the localhost gate's origin, not the bucket key (H691):
        # an unlisted same-box proxy connects from 127.0.0.1 for every client it
        # forwards, and a listed one whose chain vouches for nothing keys on its own
        # address — neither is a local client, so neither is waved through.
        if _real_client_host(request) not in _LOCALHOSTS:
            authed = _request_is_authed(request)
            # One right header is nothing to look at twice; two may hide a wrong one.
            both = "x-user-token" in request.headers and "x-admin-token" in request.headers
            wrong = _wrong_header(request, refused=not authed) if both or not authed else ""
            known = authed or _owner_beside_a_stale_guest(request)
            counted = wrong == "admin" or not known
            if (counted and _rate_limited(ip, time.time())
                    and (wrong or not _carries_a_waiting_ticket(request))):
                logger.warning("Rate limit exceeded for %s on %s",
                               log_safe(ip), log_safe(request.url.path))
                _over_limit_row(request, wrong, authed)
                return JSONResponse(
                    {"error": "rate limit exceeded", "code": 429},
                    status_code=429,
                    headers={"Retry-After": str(int(_RATE_WINDOW))},
                )
            dead_cookie = request.scope.get(_SESSION_SEEN_KEY) == _browser_session.ENDED
            if wrong or dead_cookie:
                share_failure_claim(request)
                try:
                    return await call_next(request)
                finally:
                    if wrong:
                        _note_wrong_secret(request, wrong, merge=known and wrong == "user")
                    elif claim_failure_row(request):
                        submit_auth_event("auth_failure", tier="admin", reason="session_invalid",
                                          **_audit_origin(request))
    return await call_next(request)


# H691: registered after _rate_limit so that it runs before it. What is added further down
# runs earlier still and must not read the scheme.
app.add_middleware(_ForwardedProtoMiddleware)


# Hermes absorption 5b — the Host-header guard (agents/core/host_policy.py). A page
# on a name the attacker has re-pointed at this box (DNS rebinding) reaches the API
# from the victim's browser with a loopback origin; the only tell is the Host
# header, which carries the attacker's name. Registered AFTER _rate_limit so that,
# with Starlette's last-added-runs-first order, it runs BEFORE the limiter and every
# route (a refused request never touches a rate bucket) and INSIDE _security_headers
# and _golden_signals, so the 400 still carries the headers and is counted.
# @app.middleware("http") does not cover WebSocket scopes. Each upgrade route (the
# Kanban events, the Hermes runtime) calls connection_host_accepted() and the admin
# guard explicitly in its router, before it accepts the socket.
# H510: /healthz and /readyz (_HOST_EXEMPT_PROBES) answer any name, so a monitor that
# polls by an unlisted one keeps working, but such a name gets the bare verdict only
# (routers/ops.py) and never a profile match (_no_store_for_polling). /metrics is
# refused like every other route unless JARVIS_METRICS_ALLOW_ANY_HOST opts a monitor
# in. tests/test_h510_rebound_host_probes_and_upgrades.py holds each probe and each
# upgrade route to this.
_HOST_REFUSAL_LOG_FIRST = 10   # log every one of the first refusals …
_HOST_REFUSAL_LOG_EVERY = 100  # … then one in this many, so a flood cannot fill the log
_host_refusals = 0


def _peer_trust_class(peer: str) -> str:
    """Coarse label for a refusal log line: never the address, never the header."""
    if peer in _LOCALHOSTS:
        return "loopback"
    try:
        if is_trusted_peer(peer):
            return "trusted-proxy"
    except ValueError:
        _warn_malformed_proxy_list_once()
    return "network"


@app.middleware("http")
async def _host_guard(request: Request, call_next):
    """Refuse a request whose Host header does not name this box (DNS rebinding)."""
    global _host_refusals
    accepted = connection_host_accepted(request)
    request.state.untrusted_host = not accepted
    if accepted:
        return await call_next(request)
    if request.url.path in _HOST_EXEMPT_PROBES:
        return await call_next(request)
    if request.url.path == "/metrics" and env_flag("JARVIS_METRICS_ALLOW_ANY_HOST", False):
        return await call_next(request)
    _host_refusals += 1
    if _host_refusals <= _HOST_REFUSAL_LOG_FIRST or _host_refusals % _HOST_REFUSAL_LOG_EVERY == 0:
        peer = request.client.host if request.client else ""
        logger.warning("Host header refused (refusal #%d, peer class %s) on %s",
                       _host_refusals, _peer_trust_class(peer), log_safe(request.url.path))
    return JSONResponse({"error": "host not allowed", "code": 400}, status_code=400)


# AUD-3: security headers (clickjacking, MIME-sniff, and a CSP as defense-in-depth
# behind the HUD's output escaping). The HUD ships its own inline <script>/<style>,
# so script/style-src must allow 'unsafe-inline'; the CSP still blocks external
# scripts, plugins/objects and cross-origin framing. Override the policy with
# $JARVIS_CSP, or set $JARVIS_DISABLE_CSP=1 to drop the CSP header if it ever
# interferes with a deployment.
_DEFAULT_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: https: blob:; "
    "media-src 'self' blob:; "
    "font-src 'self' data:; "
    "connect-src 'self' ws: wss:; "
    "object-src 'none'; base-uri 'self'; frame-ancestors 'self'"
)
# Blank means unset (H274): an empty header would be no policy at all.
_CSP_POLICY = (os.environ.get("JARVIS_CSP") or "").strip() or _DEFAULT_CSP
_CSP_ENABLED = not env_flag("JARVIS_DISABLE_CSP")


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if _CSP_ENABLED:
        response.headers.setdefault("Content-Security-Policy", _CSP_POLICY)
    return response


# AUD-17: HTTP golden signals (RED — rate/errors/duration) for every request,
# exposed at GET /metrics. Registered last so it is the OUTERMOST middleware: the
# duration spans the whole stack (incl. a rate-limit 429) — what a client sees —
# and the in-flight gauge counts genuinely concurrent requests. Labels use the
# matched route template (request.scope["route"].path) to bound cardinality.
from agents.core.observability.http_metrics import HTTP_METRICS  # noqa: E402


@app.middleware("http")
async def _golden_signals(request: Request, call_next):
    HTTP_METRICS.inc_in_flight()
    start = time.perf_counter()
    status = 500  # if call_next raises, the client sees a 500 — record it as such
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        duration = time.perf_counter() - start
        route = request.scope.get("route")
        template = getattr(route, "path", None) or "<unmatched>"
        HTTP_METRICS.dec_in_flight()
        HTTP_METRICS.record(request.method, template, status, duration)


def _uptime_str() -> str:
    s = int(time.time() - _start_time)
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def _sys_info() -> dict:
    """Host/CPU/GPU readiness — honest (CDX-10).

    Every value is *probed*; when a probe fails we surface ``unknown`` / ``none`` / ``0``,
    never a plausible-but-fabricated host, CPU brand or GPU. The trust/readiness screen
    must never imply hardware (or a loaded model) that isn't actually there.
    """
    import contextlib
    import platform
    import socket

    base = {
        "host": "unknown",
        "cpu": "unknown",
        "ram_used": 0, "ram_total": 0,
        "gpu": "unknown",
        "vram_used": 0, "vram_total": 0, "gpu_load": 0,
        "backend": "unknown",
        "model": "unknown",
        "latency": 0,
        "uptime": _uptime_str(),
        "sessions": 0,
    }
    with contextlib.suppress(Exception):
        base["host"] = socket.gethostname() or "unknown"
    # CPU — the real model string, no fabricated brand. platform.processor() is often blank
    # on Linux, so fall back to the /proc/cpuinfo model name, then to a bare thread count.
    with contextlib.suppress(Exception):
        import psutil
        cpu = (platform.processor() or "").strip()
        if not cpu:
            with contextlib.suppress(OSError), open("/proc/cpuinfo", encoding="utf-8") as fh:
                for line in fh:
                    if line.lower().startswith("model name"):
                        cpu = line.split(":", 1)[1].strip()
                        break
        n = psutil.cpu_count(logical=True)
        if cpu and n:
            base["cpu"] = f"{cpu} · {n} thr"
        elif cpu:
            base["cpu"] = cpu
        elif n:
            base["cpu"] = f"{n} threads"
        vm = psutil.virtual_memory()
        base["ram_used"] = round(vm.used / 1e9, 1)
        base["ram_total"] = round(vm.total / 1e9, 1)
    # GPU — use the shared NVIDIA/Apple/AMD probe; optional used/load measurements
    # may be unavailable even when total memory is known. Keep each field independent
    # so an unavailable measurement cannot discard the other probed values.
    # The probe lives in core/hardware.py (DRA-44); `force=True` keeps
    # this screen's used/load numbers live (and keeps the shutil.which monkeypatch in
    # tests/test_sys_info_honest.py order-independent). hardware.py reports MB; this
    # readiness screen has always reported GB.
    with contextlib.suppress(Exception):
        from agents.core import hardware
        gpu = hardware.detect_gpu(force=True)
        base["gpu"] = gpu.get("name") or "unknown"
        if gpu.get("measured"):
            for target, source, divisor in (
                ("vram_used", "vram_used_mb", 1024),
                ("vram_total", "vram_total_mb", 1024),
                ("gpu_load", "load_pct", 1),
            ):
                with contextlib.suppress(TypeError, ValueError, OverflowError):
                    base[target] = int(gpu.get(source)) // divisor
    return base


_AGENT_SETTINGS = {}  # this process's own additions, over the saved settings; nothing here writes it


def _get_agent_settings() -> dict:
    """Each loaded agent's settings as the web chat has them: ``{id: {field: value}}``.

    H260: what the owner saves (``PUT /api/admin/agents/{id}``) is the setting
    ``llm.agent_overrides``, so it survives a restart. The agents, skills and chat routes
    read it here at request time."""
    from agents.core import agent_overrides

    saved = agent_overrides.display(orch, "web")
    return {aid: {**saved.get(aid, {}), **_AGENT_SETTINGS.get(aid, {})} for aid in {*saved, *_AGENT_SETTINGS}}


_AGENT_META = {
    "jarvis":     {"tier": "CNS", "role": "Prime Orchestrator"},
    "friday":     {"tier": "CNS", "role": "Daily Intel"},
    "pepper":     {"tier": "CNS", "role": "Chief of Staff"},
    "jerome":     {"tier": "CNS", "role": "Leisure & Soundtrack"},
    "athena":     {"tier": "BIZ", "role": "External Strategist"},
    "stark":      {"tier": "BIZ", "role": "Biz Intel"},
    "veronica":   {"tier": "BIZ", "role": "Content & Comms"},
    "vision":     {"tier": "BIZ", "role": "Deep Research / OSINT"},
    "steve":      {"tier": "SEC", "role": "CTO / Builds"},
    "oracle":     {"tier": "SEC", "role": "N8N Workflows"},
    "ultron":     {"tier": "SEC", "role": "Security & Automation"},
    "gecko":      {"tier": "FND", "role": "Markets & Capital"},
    "hercules":   {"tier": "FND", "role": "Fitness & Nutrition"},
    "hephaestus": {"tier": "FND", "role": "Builder & Mechanic"},
    "frigga":     {"tier": "FND", "role": "Family Matriarch"},
}


# SOUL.md front-matter tier words -> HUD tier codes, for agents with no curated
# row above. Registry-only agents (e.g. howard) describe themselves in
# their SOUL front-matter; the HUD roster must not silently drop them just
# because this table was never extended.
_TIER_FROM_SOUL = {
    "command": "CNS",
    "business": "BIZ",
    "tech": "SEC",
    "foundation": "FND",
}


def _soul_meta_for(agent) -> dict:
    """Best-effort {tier, role} from an agent's parsed SOUL front-matter."""
    meta = {}
    try:
        meta = (agent.soul or {}).get("meta") or {}
    except Exception:
        meta = {}
    tier_word = str(meta.get("tier", "")).strip().lower()
    role = str(meta.get("archetype", "")).strip()
    return {"tier": _TIER_FROM_SOUL.get(tier_word, ""), "role": role}


def _enrich_agents() -> list[dict]:
    if not orch:
        return []
    result = []
    settings = _get_agent_settings()
    for aid, agent in orch.agents.items():
        soul_meta = _soul_meta_for(agent)
        meta = _AGENT_META.get(aid) or {
            "tier": soul_meta["tier"] or "FND",
            "role": soul_meta["role"],
        }
        overrides = settings.get(aid, {})
        status = overrides.get("status") or "ready" if agent.has_heartbeat else "idle"
        cfg = agent.config or {}
        result.append({
            "id": aid,
            "name": overrides.get("name") or agent.name,
            "tier": overrides.get("tier") or meta["tier"],
            "role": overrides.get("role") or meta["role"] or soul_meta["role"],
            "status": status,
            "enabled": overrides.get("enabled", True),
            "has_heartbeat": agent.has_heartbeat,
            "model": overrides.get("model") or agent_model(cfg),
        })
    return result


class ChatAttachment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=200)
    text: str = Field(..., min_length=1, max_length=64_000)


class HistoryReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    turn: StrictInt = Field(ge=0)
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    excerpt: str = Field(min_length=1, max_length=8_000)
    allow_cloud: StrictBool = False

    @field_validator("session_id")
    @classmethod
    def _valid_source_session(cls, value):
        from agents.core.validation import is_valid_session_id
        if not is_valid_session_id(value):
            raise ValueError("invalid session_id")
        return value

    @field_validator("excerpt")
    @classmethod
    def _bounded_excerpt(cls, value):
        if len(value.encode("utf-8")) > 8_000:
            raise ValueError("excerpt exceeds 8000 UTF-8 bytes")
        return value


from agents.core import chat_cloud_history
from agents.core.routers._deps import noted_client as _noted_client, same_profile as _same_profile


class WorkshopChatSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    board_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,256}$")
    card_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,256}$")
    version: StrictInt = Field(ge=1)


class ChatRequest(BaseModel):
    # Unknown fields still fail; explicit sessions are validated and hydrated.
    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1, max_length=4096)
    agent: str = "jarvis"
    reasoning: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"] | None = None
    # H364: the model and provider for this message alone (owner only; nothing is saved).
    model: str | None = Field(default=None, pattern=chat_cloud_history.MODEL_PATTERN)
    provider: str | None = Field(default=None, pattern=chat_cloud_history.PROVIDER_PATTERN)
    session_id: str | None = None
    expected_session_instance: str | None = Field(default=None, min_length=1, max_length=128,
                                                  pattern=r"^[A-Za-z0-9_-]+$")
    # G11 (H544): /chat/stream only — also send the turn's bounded tool events (tool, call
    # id, status; never arguments or results) as `tool` events, for an editor's tool cards.
    tool_events: bool = False
    # H544: with tool_events, the owner's: the file and lines a file tool's call is about go with it
    # (path, line, end_line), for an editor that shows them. Nothing else of the arguments.
    tool_places: bool = False
    # H194: /chat/stream only, the owner's: what the turn does, in order, as `turn_event`
    # events: tool calls (name and state), the model's thinking, the approvals it asks for.
    turn_events: bool = False
    # G11 review M2: content an editor attaches beside the prompt (a fetched page, a buffer,
    # a file outside its folder). Attached like an @file: reference — fenced as content,
    # never the owner's words, and the turn is tainted.
    attachments: list[ChatAttachment] | None = Field(default=None, max_length=8)
    # H522: files the owner attached in the app, by the ids POST /api/chat/attachments gave. Each is
    # read for this turn; one longer than a turn carries is cut, and the model is told so.
    attached_files: list[Annotated[str, Field(pattern=r"^at-[0-9a-f]{32}$")]] | None = Field(
        default=None, min_length=1, max_length=8)
    # Require every supplied editor attachment to fit after @file expansion; an empty
    # attachment list or a slash command with this flag is a 422; a cut item is a 413.
    require_full_attachments: StrictBool = False
    history_reference: HistoryReference | None = None
    board_references: list[BoardReference] | None = Field(default=None, min_length=1, max_length=8)
    allow_board_cloud: StrictBool = False
    workshop_source: WorkshopChatSource | None = None
    allow_workshop_cloud: StrictBool = False
    cloud_history: chat_cloud_history.HistoryChoice | None = None
    preload_skills: list[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]] | None = Field(
        default=None, min_length=1, max_length=5,
    )
    # H060: send this waiting message (GET /chat/held), once. `message` and `agent` are the
    # ones the person was shown; the hub refuses when it holds something else.
    held_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")

    @property
    def plain(self) -> bool:
        """Text alone: what can wait in a paused chat."""
        return not (self.attachments or self.attached_files or self.history_reference or self.board_references
                    or self.workshop_source or self.cloud_history)

    @model_validator(mode="after")
    def _held_message_is_sent_as_it_is(self):
        if self.held_id is not None and (not self.plain or self.preload_skills or self.reasoning
                                         or self.model or self.provider):
            raise ValueError("a held message is sent as it was written; nothing can be added to it")
        return self

    @model_validator(mode="after")
    def _validate_preload(self):
        if self.preload_skills:
            if len(set(self.preload_skills)) != len(self.preload_skills):
                raise ValueError("choose distinct skills")
            if self.message.lstrip().startswith("/") or self.cloud_history is not None:
                raise ValueError("preloaded skills require an ordinary local text turn")
        return self

    @field_validator("session_id")
    @classmethod
    def _valid_session(cls, value):
        from agents.core.validation import is_valid_session_id
        if value is not None and not is_valid_session_id(value):
            raise ValueError("invalid session_id")
        return value

    @model_validator(mode="after")
    def _instance_requires_session(self):
        if self.expected_session_instance is not None and self.session_id is None:
            raise ValueError("expected_session_instance requires session_id")
        return self

    @field_validator("message")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        # A blank/whitespace turn shouldn't reach the orchestrator or spend an
        # LLM call — reject cheaply so an accidental Enter on an empty box is a
        # no-op, not a wasted turn.
        if not v.strip():
            raise ValueError("message must not be empty")
        return v


class TurnNotice(BaseModel):
    code: str
    text: str

    @field_validator("text")
    @classmethod
    def safe_text(cls, value: str) -> str:
        from agents.core.channels.outbound_safety import sanitize_outbound

        return str(sanitize_outbound(value))


class TurnCompletion(TypedDict):
    kind: str
    explanation: str
    severity: Literal['info', 'warning']
    unanswered_tool_results: int


class TurnToolAccounting(TypedDict):
    proposed: int
    queued: int
    executed: int | None
    failures: int | None
    basis: Literal['observed', 'unknown']


class TurnOutputFlow(TypedDict):
    tokens: int | None
    basis: Literal['provider_complete', 'visible_estimate', 'unknown']


class TurnFileMutation(TypedDict):
    attempt: int
    operation: Literal['write', 'delete']
    outcome: Literal['refused', 'unknown', 'applied_unverified']


class TurnRecall(TypedDict):
    # H430: what one memory provider's LAST prefetch this turn put in the prompt (counts and
    # closed words, never memory text); the HUD renders each as one line, e.g.
    # "🧠 Long-term memory — recalled 2 memories".
    schema: Literal['nerva.recall-status.v1']
    provider: Literal['long_term_memory', 'message_archive']
    basis: Literal['this_turn', 'previous_recall', 'unavailable']
    recalled: int | None
    withheld: dict[str, int]
    untrusted: int


class TurnFailure(TypedDict):
    # H394: why the turn gave no whole answer (``failure_surface.error_surface``). Every word is
    # the hub's own; what the provider answered is never in it. A client reads the code, and
    # shows title and action for one it does not know. The provider, model, status and billing
    # page are the owner's to read: null for a guest.
    code: str
    source: Literal['provider', 'local', 'gateway']
    title: str
    action: str
    provider: str | None
    model: str | None
    status: int | None
    retryable: bool
    retry_after: int | None
    billing_url: str | None


class TurnUsageDetail(TypedDict):
    input_tokens: int | None
    output_tokens: int | None
    estimated_cost_usd: float | None
    usage_basis: Literal['provider_complete', 'measured_zero', 'unknown']
    cost_basis: Literal['price_table', 'owner_price', 'local_zero', 'measured_zero', 'unknown']


class TurnVerification(TypedDict):
    """The answer stands over code whose checks did not all pass (H405)."""
    status: Literal['unverified', 'failed', 'error', 'targeted', 'adhoc', 'stale', 'held']
    check: NotRequired[str]
    exit_code: NotRequired[int]


class TurnOutcome(TypedDict):
    # The completion is source-assigned; latency remains an optional display choice.
    latency_ms: NotRequired[int]
    duration_ms: NotRequired[int]
    prompt_elapsed_ms: NotRequired[int]
    model: NotRequired[str]
    context_detail: NotRequired[dict[str, int]]
    context_pct: NotRequired[float]
    cache_hit: NotRequired[float]
    tps: NotRequired[float]
    compressions: NotRequired[int]
    total_tokens: NotRequired[int]
    usage_detail: NotRequired[TurnUsageDetail]
    title: NotRequired[str]
    battery: NotRequired[bool]
    completion: NotRequired[TurnCompletion]
    tools: NotRequired[TurnToolAccounting]
    output: NotRequired[TurnOutputFlow]
    file_mutations: NotRequired[list[TurnFileMutation]]
    file_mutation_attribution: NotRequired[Literal['unknown']]
    verification: NotRequired[TurnVerification]
    failure: NotRequired[TurnFailure]
    recall: NotRequired[list[TurnRecall]]   # one per provider that prefetched, in display order


class ModelCall(TypedDict):
    provider: str
    model: str


class ReplyAttachment(TypedDict):
    id: str
    name: str
    mime: str
    size: int


class ChatResponse(BaseModel):
    reply: str

    @field_validator("reply")
    @classmethod
    def safe_reply(cls, value: str) -> str:
        from agents.core.channels.outbound_stream import final_text

        return final_text(value)

    session_id: str | None = None
    session_instance: str | None = Field(default=None, exclude_if=lambda value: value is None)
    history_source_used: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    board_sources: list[BoardSource] | None = Field(default=None, exclude_if=lambda value: value is None)
    model_calls: list[ModelCall] | None = Field(default=None, min_length=1, max_length=8,
                                                exclude_if=lambda value: value is None)
    reply_usage: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    usage: dict | None = None
    runtime_stops: list[str] = []
    # The turn's reply is prose ("…this action requires approval"), which names
    # nothing the client can show, poll or link to. These are the queue ids the
    # turn pushed onto the approval queue — a report, not a grant: every one of
    # them is still `proposed` and still needs the owner's decision.
    pending_approvals: list[int] = []
    # H677: True when the turn was served while the local model was still warming up
    # (the boot gate expired first), so a slow first reply is named, not mysterious.
    warming: bool = False
    # H674: what the owner should know beside the reply (e.g. the conversation summary
    # was still being written), one per kind: {"code", "text"}.
    notices: list[TurnNotice] = []
    outcome: TurnOutcome | None = None
    # H580: files the reply handed to the owner, each kept at /api/chat/attachments/{id}. What was
    # refused is a notice ("attachment_refused").
    attachments: list[ReplyAttachment] = Field(default=[], exclude_if=lambda value: not value)
    # H060: the message was not run (it waits, or was sent before): its receipt.
    held: dict | None = Field(default=None, exclude_if=lambda value: value is None)


# ── mount static files ────────────────────────────────────────────

static_dir = HERE / "static"
if static_dir.is_dir():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

# HUD v2 (Vite + React + TS). Source in /frontend; the built bundle is committed
# under web/v2 so the Python runtime needs no Node. Served at /v2 (see route below).
v2_assets = HERE / "v2" / "assets"
if v2_assets.is_dir():
    app.mount("/v2/assets", StaticFiles(directory=str(v2_assets)), name="v2-assets")

# Nerva Workspace bundle (agents/web/workspace, built by vite.workspace.config.ts). Mounted
# before the workspace_ui router is included so the hashed assets win over its catch-all.
# The stylesheet loads its fonts relative to itself; with nosniff and font-src 'self' they
# must be served as font/woff2, which not every platform's MIME table knows.
import mimetypes  # noqa: E402

mimetypes.add_type("font/woff2", ".woff2")
from agents.core.routers import workspace_ui as _workspace_ui  # noqa: E402

_workspace_assets = _workspace_ui.assets_app()
if _workspace_assets is not None:
    app.mount(_workspace_ui.ASSETS_MOUNT, _workspace_assets, name="workspace-assets")


# ── HTML ─────────────────────────────────────────────────────────

@app.get("/favicon.ico", response_class=FileResponse)
async def favicon():
    return FileResponse(str(HERE / "static" / "favicon.svg"), media_type="image/svg+xml")

@app.get("/sw.js", response_class=FileResponse)
async def service_worker():
    return FileResponse(str(HERE / "static" / "sw.js"), media_type="application/javascript")


# T-0.29 — PWA surface for the HUD **v2** (the shipped default). The legacy
# /sw.js above is v1's worker and stays untouched. Both files are emitted by the
# Vite build (frontend/public/ → agents/web/v2/) and are served from the ROOT
# path on purpose: a worker under /v2/ could only control /v2/, but the default
# HUD is mounted at "/". 404 honestly when the bundle hasn't been built rather
# than serving a stub that would register a non-existent worker.

@app.get("/manifest.webmanifest")
@app.get("/v2/manifest.webmanifest")
async def v2_manifest(request: Request):
    path = HERE / "v2" / "manifest.webmanifest"
    if not path.is_file():
        return JSONResponse({"error": "v2 bundle not built"}, status_code=404)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    prefix = request.app.root_path
    manifest.update(start_url=prefix + "/", scope=prefix + "/")
    for icon in manifest.get("icons", []):
        if icon["src"].startswith("/"):
            icon["src"] = prefix + icon["src"]
    return JSONResponse(manifest, media_type="application/manifest+json", headers={"Cache-Control": "no-store"})


@app.get("/sw-v2.js")
@app.get("/v2/sw-v2.js")
async def v2_service_worker(request: Request):
    path = HERE / "v2" / "sw-v2.js"
    if not path.is_file():
        return JSONResponse({"error": "v2 bundle not built"}, status_code=404)
    return FileResponse(
        str(path),
        media_type="application/javascript",
        # Explicit root scope: the file is already at the root path, but the
        # header keeps the registration valid if it is ever moved under /v2/.
        headers={"Service-Worker-Allowed": request.app.root_path + "/", "Cache-Control": "no-cache"},
    )

async def _hud_page(built: Path, request: Request) -> HTMLResponse:
    """The HUD's page, already in the look the owner saved (H134)."""
    from agents.core.appearance_bootstrap import dressed

    page = render_ui_html(built.read_text(encoding="utf-8"), request.app.root_path)
    return HTMLResponse(await asyncio.to_thread(dressed, page), headers={"Cache-Control": "no-store"})


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    # The V2 cockpit is the PRIMARY HUD (default). Set JARVIS_HUD=v1 for the legacy
    # HUD; v2 is always at /v2 and the legacy HUD always at /v1. Falls back to legacy
    # if the v2 bundle hasn't been built.
    if os.environ.get("JARVIS_HUD", "").lower() != "v1":
        v2_html = HERE / "v2" / "index.html"
        if v2_html.is_file():
            return await _hud_page(v2_html, request)
    return HTMLResponse((HERE / "templates" / "index.html").read_text(encoding="utf-8"))


@app.get("/v1", response_class=HTMLResponse)
async def index_v1():
    return HTMLResponse((HERE / "templates" / "index.html").read_text(encoding="utf-8"))


@app.get("/v2", response_class=HTMLResponse)
@app.get("/v2/{path:path}", response_class=HTMLResponse)
async def hud_v2(request: Request, path: str = ""):
    # SPA shell for the v2 HUD; client-side routing handles {path}. Static assets
    # are served by the /v2/assets mount above (registered first, so it wins).
    html = HERE / "v2" / "index.html"
    if not html.is_file():
        return HTMLResponse(
            "<h1>HUD v2 not built</h1><p>Run <code>cd frontend &amp;&amp; npm install "
            "&amp;&amp; npm run build</code> (outputs to agents/web/v2/).</p>",
            status_code=503,
        )
    return await _hud_page(html, request)



# ── Chat ─────────────────────────────────────────────────────────

def _web_principal(request: Request):
    """Who is chatting through the HTTP door.

    The owner iff an admin credential was presented — or, exactly as `_admin_guard`
    decides for the admin routes, a direct-localhost origin while no admin credential is
    configured at all (the fresh-box posture). Anything else is a user.
    """
    from agents.core.commands import Principal
    from agents.core.routers._deps import profile_was_shown

    supplied = request.headers.get("x-admin-token", "")
    admin = _admin_credential_ok(supplied)
    if not admin and not supplied and not request.headers.get("x-user-token", ""):
        admin = _owner_session_ok(request)   # H509: the owner's browser session
    if supplied and not admin and _admin_configured():
        # The guard let a guest token (or this machine) in; the owner secret sent beside it
        # is still a guess, and this door compares it (H512).
        _note_wrong_secret(request, "admin")
    if not admin and not _admin_configured():
        admin = _real_client_host(request) in _LOCALHOSTS
    return Principal(channel="web", sender=None, admin=admin, profile_shown=profile_was_shown(request))


def _selected_turn_outcome(orchestrator, measured: dict | None, *, usage: dict | None = None,
                           session_id: str | None = None) -> dict | None:
    """Only present requested metrics; a broken display setting cannot break chat."""
    if measured is None:
        return None
    result = {name: measured[name] for name in (
        'completion', 'tools', 'output', 'file_mutations', 'file_mutation_attribution', 'verification', 'recall', 'failure')
              if name in measured}
    try:
        from agents.core.settings_db import selected_status_fields

        fields = selected_status_fields(orchestrator.get_setting("display.status_bar_fields", ["latency"]))
        if fields is not None:
            mapping = {'latency': 'latency_ms', 'duration': 'duration_ms',
                       'prompt_elapsed': 'prompt_elapsed_ms'}
            for field in fields:
                key = mapping.get(field, field)
                if key in measured:
                    result[key] = measured[key]
            if ('total_tokens' in fields and type(usage) is dict
                    and usage.get('usage_basis') == 'provider_complete'
                    and all(type(usage.get(key)) is int and 0 <= usage[key] <= 1_000_000_000_000
                            for key in ('input_tokens', 'output_tokens'))
                    and usage['input_tokens'] + usage['output_tokens'] <= 1_000_000_000_000):
                result['total_tokens'] = usage['input_tokens'] + usage['output_tokens']
            if (('context_detail' in fields or 'context_pct' in fields)
                    and type(usage) is dict
                    and usage.get('usage_basis') in ('provider_complete', 'measured_zero', 'unknown')
                    and usage.get('cost_basis') in ('price_table', 'owner_price', 'local_zero',
                                                    'measured_zero', 'unknown')):
                complete = usage['usage_basis'] in ('provider_complete', 'measured_zero')
                counts = [usage.get(key) for key in ('input_tokens', 'output_tokens')]
                counts_ok = complete and all(type(value) is int and 0 <= value <= 1_000_000_000_000
                                             for value in counts)
                cost = usage.get('estimated_cost_usd')
                cost_ok = (counts_ok and usage['cost_basis'] != 'unknown'
                           and type(cost) in (int, float) and 0 <= cost <= 1_000_000_000
                           and (usage['cost_basis'] in ('price_table', 'owner_price') or cost == 0))
                result['usage_detail'] = {
                    'input_tokens': counts[0] if counts_ok else None,
                    'output_tokens': counts[1] if counts_ok else None,
                    'estimated_cost_usd': cost if cost_ok else None,
                    'usage_basis': usage['usage_basis'] if counts_ok else 'unknown',
                    'cost_basis': usage['cost_basis'] if cost_ok else 'unknown',
                }
            if 'title' in fields and session_id and type(session_id) is str:
                checkpoints = getattr(orchestrator, 'checkpoints', None)
                read_title = getattr(checkpoints, 'session_title', None)
                if callable(read_title) and orchestrator.get_setting('memory.session_titles', True) is True:
                    title = read_title(session_id).get('title')
                    if type(title) is str and title.strip():
                        from agents.core.channels.outbound_safety import sanitize_outbound

                        result['title'] = str(sanitize_outbound(title))[:200]
            if 'battery' in fields:
                result['battery'] = True  # selected client-owned PowerChip source
    except Exception:
        # Status preferences are optional; retain measured core fields only.
        logger.warning('optional turn status selection unavailable')
    return result or None


async def _bind_status_scope(collector, orchestrator, session_id: str | None) -> None:
    """Use only the authenticated turn and an existing durable chat instance."""
    from agents.core.orchestrator import current_principal

    checkpoints = getattr(orchestrator, 'checkpoints', None)
    reader = getattr(checkpoints, 'clock_snapshot', None)
    if not callable(reader) or type(session_id) is not str or not session_id:
        return
    try:
        clock = await asyncio.to_thread(reader, session_id)
        instance = getattr(clock, 'instance_id', None)
        principal = current_principal()
        if type(instance) is str and instance:
            collector.bind_status_scope((
                'web:owner' if principal.admin else 'web:user', session_id, instance))
    except Exception:
        logger.warning('status cache scope unavailable', exc_info=True)


@app.post("/chat", response_model=ChatResponse, dependencies=[Depends(_user_guard), Depends(_same_profile), Depends(_noted_client)])
async def chat(req: ChatRequest, request: Request):
    _validate_strict_attachment_request(req)
    if not orch:
        if req.workshop_source:
            raise HTTPException(status_code=503, detail="workshop_source_unavailable")
        if req.board_references:
            raise HTTPException(status_code=503, detail="board_reference_unavailable")
        return ChatResponse(reply="Jarvis not initialized.")
    req = _pin_sourced_destination(req, request)
    req = _held_request(req, request)
    if req.expected_session_instance is not None:
        state = await _guard_chat_request(req, request)
        if state != "current":
            return _instance_refusal(state)
    from agents.core.turn_usage import turn_usage_scope
    from agents.core.turn_stops import turn_stops_scope
    from agents.core.session_runtime import message_model_scope
    model, refused = await _message_model(req, request)
    if refused is not None:
        return refused
    with message_model_scope(model):
        disclosure = await chat_cloud_history.prepare(orch, req, owner=_web_principal(request).admin)
        with chat_cloud_history.web_turn(disclosure), turn_usage_scope() as collector, turn_stops_scope() as stops:
            return await _chat_with_usage(req, request, collector, stops)


def _read_as(request: Request) -> str:
    """Where the reply is read, when the client says it is no page that draws it (session_runtime.read_as)."""
    return "cli" if request.headers.get("x-nerva-terminal") == "1" else "voice" if request.headers.get("x-nerva-spoken") == "1" else ""


def _reply_may_carry_files(orch, message: str) -> bool:
    """H580: whether what comes back is a model's reply. A command prints its text as it is."""
    from agents.core.runtime_commands import asks_a_model
    try:
        return bool(asks_a_model(orch, message))
    except Exception:
        return True


async def _message_model(req: ChatRequest, request: Request):
    """H364 — ``(choice, refusal)`` for the model this message names, before anything of it is
    kept or sent. The choice is the owner's: a guest's message runs on the hub's own."""
    if req.model is None and req.provider is None:
        return None, None
    if not _web_principal(request).admin:
        raise HTTPException(status_code=403, detail="message_model_owner_required")
    from agents.core.runtime_commands import asks_a_model, choose_for_message
    from agents.core.session_runtime import RuntimeChoiceError, stays_local
    if not asks_a_model(orch, req.message):
        return None, None
    try:
        choice = await choose_for_message(orch, req.model, req.provider, req.agent)
        # chat_cloud_history.cloud_prompt refuses these to a cloud model, inside the turn.
        if not stays_local(**choice) and (req.preload_skills or req.message.lstrip().startswith("/")):
            raise RuntimeChoiceError("A message that starts with / or carries a skill is answered only by a local model "
                                     f"in this chat, not by {choice['provider']}:{choice['model']}. Nothing was sent.")
        return choice, None
    except RuntimeChoiceError as exc:
        return None, JSONResponse({"error": "message_model_unavailable", "detail": str(exc)}, status_code=409)


def _held_request(req: ChatRequest, request: Request) -> ChatRequest:
    """H060 — the request a held message is sent with: a ``held_id``, or the owner typing
    ``/queue send N``, becomes a request for that message as it was written. Only a look: the
    turn claims it under the conversation's lease (``held_input.take``)."""
    from agents.core import held_input
    from agents.core.routers.chat_pending import http_actor

    scope = held_input.scope_for(_web_principal(request), http_actor(request))
    session = req.session_id or getattr(orch, "session_id", None)
    words = held_input.queue_words(req.message)
    number = held_input.number_in(words[1]) if words and words[0] == "send" and scope == held_input.OWNER else None
    if req.held_id is None and number is None:
        return req
    found = held_input.find(orch, session, scope, **({"ident": req.held_id} if req.held_id else {"number": number}))
    if found is None or found["state"] != "held":
        return req                          # the turn answers with what became of it
    if req.held_id is not None and (found["text"][:4096] != req.message
                                    or (found["agent"] or "jarvis") != req.agent):
        raise HTTPException(status_code=409, detail="held_message_changed")
    return req.model_copy(update={"message": found["text"], "agent": found["agent"] or "jarvis",
                                  "held_id": found["id"], "model": None, "provider": None, **found["options"]})


def _held_entry(req: ChatRequest, request: Request):
    """This request as ``held_input`` sees it, at either chat door."""
    from agents.core import held_input
    from agents.core.routers.chat_pending import http_actor
    from agents.core.turn_interrupts import TURN_ID_HEADER, turn_id_from

    options = {key: value for key, value in (("reasoning", req.reasoning), ("preload_skills", req.preload_skills),
                                         ("model", req.model), ("provider", req.provider))
               if value}
    return held_input.Entry(
        orch, held_input.scope_for(_web_principal(request), http_actor(request)), req.message, surface="web",
        agent=req.agent, options=options, plain=req.plain, ident=req.held_id,
        request_id=turn_id_from(request.headers.get(TURN_ID_HEADER)))


async def _busy_command_refusal(request: Request, session_id, message) -> str | None:
    """H058 — the web door's busy path. While a turn holds the lease of the session this
    request addresses, a slash command its principal may not run is refused (and audited)
    here, before the door interrupts running work or waits for that lease; otherwise None
    and the command plane judges it inside the turn, on the cold path."""
    import inspect

    judge = getattr(orch, "busy_command_refusal", None)
    if not inspect.iscoroutinefunction(judge) or type(message) is not str:
        return None                      # a stand-in hub without the command plane
    token = bind_turn_principal(_web_principal(request))
    try:
        outcome = await judge(message, session_id)
    finally:
        reset_turn_principal(token)
    reply = getattr(outcome, "reply", None)
    return reply if type(reply) is str else None


async def _guard_chat_request(req: ChatRequest, request: Request):
    from agents.core.foreign_history import http_owner_guard
    origin = await http_owner_guard(orch.checkpoints, req.session_id or getattr(orch, "session_id", None), request)
    state = _instance_state(req.session_id, req.expected_session_instance)
    if state != "current":
        return state
    if (req.history_reference is not None or req.board_references or req.workshop_source) and origin.tainted:
        raise HTTPException(status_code=409, detail="history_destination_untrusted")
    if (_get_agent_settings().get(req.agent, {}).get("enabled") is False
            or (req.agent != "jarvis" and req.agent not in orch.agents)):
        raise HTTPException(status_code=409, detail="chat_agent_unavailable")
    return "current"


def _session_instance(session_id):
    from agents.core.session_continuation import current_instance

    return current_instance(getattr(orch, "checkpoints", None), session_id)


def _instance_state(session_id, expected_instance) -> str:
    if expected_instance is None:
        return "current"
    from agents.core.persistence.shared_file import reading
    from agents.core.session_continuation import identity

    with reading(orch.checkpoints) as conn:
        if conn is None:
            return "replaced"
        if conn.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone() is None:
            return "missing"
        current = identity(conn, session_id)
    return "current" if current and current[1] == expected_instance else "replaced"


def _instance_matches(session_id, expected_instance) -> bool:
    return _instance_state(session_id, expected_instance) == "current"


def _instance_refusal(state):
    missing = state == "missing"
    return JSONResponse({"error": "session_not_found" if missing else "session_replaced"},
                        status_code=404 if missing else 409)


def _pin_sourced_destination(req: ChatRequest, request: Request) -> ChatRequest:
    if req.board_references and not _web_principal(request).admin:
        raise HTTPException(status_code=403, detail="board_reference_owner_required")
    if (req.history_reference is None and not req.board_references and not req.workshop_source) or req.session_id is not None:
        return req
    from agents.core.persistence.shared_file import reading
    from agents.core.session_continuation import identity
    from agents.core.validation import is_valid_session_id
    sid = getattr(orch, "session_id", None)
    cp = getattr(orch, "checkpoints", None)
    if not is_valid_session_id(sid) or cp is None or cp._conn is None:
        raise HTTPException(status_code=409, detail="history_destination_unavailable")
    with reading(cp) as conn:
        if identity(conn, sid) is None:
            raise HTTPException(status_code=409, detail="history_destination_unavailable")
    return req.model_copy(update={"session_id": sid})


async def _history_source(req: ChatRequest, request: Request):
    if req.history_reference is None:
        return None
    if not _web_principal(request).admin:
        raise HTTPException(status_code=403, detail="history_reference_owner_required")
    from agents.core.commands import preappend_command_name, side_question_command_name
    if (req.message.lstrip().startswith("/") or preappend_command_name(req.message)
            or side_question_command_name(req.message)):
        raise HTTPException(status_code=400, detail="history_reference_requires_message")
    from agents.core.llm.hybrid_router import LOCAL_ONLY_AGENTS
    if req.agent not in LOCAL_ONLY_AGENTS and not req.history_reference.allow_cloud:
        raise HTTPException(status_code=403, detail="history_reference_cloud_disclosure_required")
    from agents.core.session_continuation import ContinuationRefused
    from agents.core.session_transcript import resolve_history_reference
    try:
        return await resolve_history_reference(orch, req.history_reference)
    except ContinuationRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.reason) from exc
    except Exception as exc:
        logger.exception("history source unavailable")
        raise HTTPException(status_code=503, detail="history_source_unavailable") from exc


def _attach_history_source(req: ChatRequest, expansion, verified):
    if verified is None:
        return expansion
    from agents.core import context_refs
    attachment, provenance = verified
    if len(expansion.attached) >= context_refs.MAX_EDITOR_ITEMS:
        raise HTTPException(status_code=413, detail="history_reference_attachment_limit")
    before = len(expansion.attached)
    expansion = context_refs.attach_editor_content(expansion, req.message, [attachment])
    if (len(expansion.attached) != before + 1
            or expansion.attached[-1].get("text") != attachment["text"]
            or expansion.attached[-1].get("truncated")):
        raise HTTPException(status_code=413, detail="history_reference_attachment_limit")
    expansion.history_source = provenance
    expansion.history_destination = req.session_id or getattr(orch, "session_id", None)
    return expansion


async def _verified_board_sources(req: ChatRequest):
    if not req.board_references:
        return None
    from agents.core import context_refs
    from agents.core.commands import preappend_command_name, side_question_command_name
    from agents.core.llm.hybrid_router import LOCAL_ONLY_AGENTS
    from agents.core.routers.kanban import reviewed_chat_sources
    if (req.message.lstrip().startswith("/") or preappend_command_name(req.message)
            or side_question_command_name(req.message)):
        raise HTTPException(status_code=400, detail="board_reference_requires_message")
    if req.agent not in LOCAL_ONLY_AGENTS and not req.allow_board_cloud:
        raise HTTPException(status_code=403, detail="board_reference_cloud_disclosure_required")
    refs = req.board_references
    if len({(ref.board, ref.task_id) for ref in refs}) != len(refs):
        raise HTTPException(status_code=422, detail="duplicate_board_reference")
    sizes = [len(ref.excerpt.encode("utf-8")) for ref in refs]
    if max(sizes) > context_refs.MAX_REF_BYTES or sum(sizes) > context_refs.MAX_TOTAL_BYTES:
        raise HTTPException(status_code=413, detail="board_reference_attachment_limit")
    try:
        return await asyncio.to_thread(reviewed_chat_sources, refs)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("board reference unavailable")
        raise HTTPException(status_code=503, detail="board_reference_unavailable") from exc


def _attach_board_sources(req, expansion, verified):
    if verified is None:
        return expansion
    from agents.core import context_refs
    items = [
        {"name": f"Kanban {'result' if ref.source == 'result' else 'summary'} ({ref.board}/{ref.task_id})",
         "text": ref.excerpt} for ref in req.board_references
    ]
    names = {item["name"] for item in items}
    if any(row["kind"] == "editor" and row["name"] in names for row in expansion.attached):
        raise HTTPException(status_code=422, detail="duplicate_board_reference")
    before = len(expansion.attached)
    if before + len(items) > context_refs.MAX_EDITOR_ITEMS:
        raise HTTPException(status_code=413, detail="board_reference_attachment_limit")
    context_refs.attach_editor_content(expansion, req.message, items)
    added = expansion.attached[before:]
    if len(added) != len(items) or any(row["truncated"] for row in added):
        raise HTTPException(status_code=413, detail="board_reference_attachment_limit")
    expansion.board_sources = verified
    expansion.history_destination = req.session_id
    return expansion


def _consumed_board_sources(verified, expansion):
    if verified is None:
        return None
    return verified if expansion is not None and expansion.board_sources_recorded else []


def _validate_strict_attachment_request(req: ChatRequest):
    if req.workshop_source:
        from agents.core.commands import preappend_command_name, side_question_command_name
        from agents.core.llm.hybrid_router import LOCAL_ONLY_AGENTS

        if (not req.require_full_attachments or len(req.attachments or []) != 1
                or req.attached_files or req.history_reference or req.board_references or req.cloud_history
                or any(mark in req.message for mark in ("@file:", "@diff", "@url:"))
                or preappend_command_name(req.message) or side_question_command_name(req.message)):
            raise HTTPException(status_code=422, detail="invalid_workshop_source")
        if req.agent not in LOCAL_ONLY_AGENTS and not req.allow_workshop_cloud:
            raise HTTPException(status_code=403, detail="workshop_cloud_disclosure_required")
    if req.require_full_attachments:
        if not req.attachments and not req.attached_files:
            raise HTTPException(status_code=422, detail="attachments_required")
    if ((req.require_full_attachments or req.attached_files) and req.message.lstrip().startswith("/")):
        raise HTTPException(status_code=422, detail="attachments_require_message")


def _verify_workshop_passage(source: WorkshopChatSource, passage: ChatAttachment) -> None:
    from agents.core.workshop_studio import WorkshopStudioError, get_workshop_store

    try:
        board = get_workshop_store().get_board(source.board_id)
    except WorkshopStudioError as exc:
        raise HTTPException(status_code=409, detail="workshop_source_changed") from exc
    card = next((item for item in board["cards"] if item["id"] == source.card_id), None)
    if card and card["versions"]:
        latest = card["versions"][-1]
        name = f"Workshop · {card['title'][:160]} · v{source.version}"
        text = latest["content"].replace("\r\n", "\n").replace("\r", "\n")
        if (latest["version"] == source.version and passage.name == name
                and passage.text.strip() and passage.text in text):
            return
    raise HTTPException(status_code=409, detail="workshop_source_changed")


async def _expand_references(req: ChatRequest, request: Request):
    """What the message names with ``@file:``, ``@diff`` and ``@url:``. The message of a guest, on
    a hub that can tell one from the owner, names nothing here: the files are the owner's, also
    where the two share a conversation (H435)."""
    from agents.core import context_refs

    if _admin_configured() and _user_credential_required() and not _web_principal(request).admin:
        return context_refs.refuse_all(req.message)
    return await asyncio.to_thread(context_refs.expand, req.message)


async def _attach_chat_files(req: ChatRequest, request: Request, expansion):
    """H522: the text of the files the owner attached in the app, fenced as file content. One that is
    not there, or for which this message has no room left, refuses the turn before anything is sent."""
    if not req.attached_files:
        return expansion
    if not _web_principal(request).admin:
        raise HTTPException(status_code=403, detail="attached_files_owner_required")
    if expansion is None:
        raise HTTPException(status_code=422, detail="attachments_require_message")
    from agents.core import chat_files, context_refs

    session = req.session_id or getattr(orch, "session_id", None) or ""
    try:
        files = await asyncio.to_thread(chat_files.ChatFiles().texts, session, req.agent, req.attached_files)
    except chat_files.FileRefused as refused:
        raise HTTPException(status_code=refused.status, detail=refused.code) from None
    before = len(expansion.attached)
    expansion = context_refs.attach_editor_content(
        expansion, req.message, [{"name": name, "text": reading.text} for name, reading in files])
    added = expansion.attached[before:]
    # The app said how much of each file goes along: no less may (3: a letter is never cut in half).
    if len(added) != len(files) or any(
            record["bytes"] < min(record["size"], context_refs.MAX_REF_BYTES) - 3 for record in added):
        raise HTTPException(status_code=413, detail="attachment_limit")
    for record, (name, reading) in zip(added, files, strict=True):
        record["kind"] = "file"
        expansion.warnings += [f"{name} — {note}" for note in reading.notes]
    expansion.compose()
    return expansion


async def _attach_editor_attachments(req: ChatRequest, expansion):
    if expansion is None or not req.attachments:
        return expansion
    from agents.core import context_refs

    before = len(expansion.attached)
    expansion = context_refs.attach_editor_content(
        expansion, req.message, [item.model_dump() for item in req.attachments])
    if req.require_full_attachments:
        added = expansion.attached[before:]
        if (len(added) != len(req.attachments)
                or any(row["truncated"] or row["text"] != item.text
                       for row, item in zip(added, req.attachments, strict=True))):
            raise HTTPException(status_code=413, detail="attachment_limit")
    if req.workshop_source:
        await asyncio.to_thread(_verify_workshop_passage, req.workshop_source, req.attachments[0])
        expansion.workshop_source = req.workshop_source.model_dump()
        expansion.history_destination = req.session_id
    return expansion


async def _chat_with_usage(req: ChatRequest, request: Request, collector, stops):
    from agents.core.session_runtime import read_as_scope

    state = await _guard_chat_request(req, request)
    if state != "current":
        return _instance_refusal(state)
    verified_history = await _history_source(req, request)
    verified_boards = await _verified_board_sources(req)
    expansion = None
    # Declared before the try so the failure branch can report it too: a turn that
    # queued an action and *then* raised still left those rows on the queue, and
    # answering "Internal error." with an empty list would hide them.
    queued_approvals: list[int] = []
    turn_notices: list[dict] = []
    attachments: list[dict] = []
    carries_files = False
    transition_sink = None
    try:
        if req.session_id is not None:
            from agents.core.session_continuation import ContinuationRefused, prepare_session
            try:
                await prepare_session(orch, req.session_id)
            except ContinuationRefused as exc:
                return JSONResponse({"error": exc.reason, "usage": collector.snapshot(),
                                     "runtime_stops": stops.snapshot()}, status_code=exc.status)
        refused = await _busy_command_refusal(request, req.session_id, req.message)
        if refused is not None:   # H058: answered now — no interrupt, no wait behind the turn
            return ChatResponse(reply=refused, history_source_used=False if verified_history else None,
                                board_sources=[] if verified_boards else None,
                                usage=collector.snapshot(), runtime_stops=stops.snapshot())
        entry = _held_entry(req, request)                     # H060

        def held_answer(receipt, session):
            return ChatResponse(reply=receipt.text, held=receipt.public(), session_id=session,
                                session_instance=_session_instance(session),
                                history_source_used=False if verified_history else None,
                                board_sources=[] if verified_boards else None,
                                usage=collector.snapshot(), runtime_stops=stops.snapshot())

        waiting = entry.early(req.session_id or getattr(orch, "session_id", None))
        if waiting is not None:
            return held_answer(waiting, req.session_id or getattr(orch, "session_id", None))
        from agents.core import code_interruptions
        from agents.core.commands import side_question_command_name
        side_question = side_question_command_name(req.message) is not None
        # H579: @file:path references in the owner's own message are attached for this turn:
        # the model reads them after the message, which itself goes on as typed.
        from agents.core import context_refs
        from agents.core.commands import command_text, preappend_command_name

        # A checkpoint command or a /btw side question (H414) is answered before the
        # turn is appended: it is not a message for the model, so nothing is attached
        # or prefixed to it.
        checkpoint_command = preappend_command_name(req.message) is not None
        expansion = None if checkpoint_command else await _expand_references(req, request)
        expansion = await _attach_chat_files(req, request, expansion)
        expansion = await _attach_editor_attachments(req, expansion)
        if expansion is not None:
            expansion = _attach_history_source(req, expansion, verified_history)
            expansion = _attach_board_sources(req, expansion, verified_boards)
        # H10.21: inject the active session's notes as persistent context.
        message = req.message
        notes = getattr(orch, "notes", None)
        if notes is not None and not checkpoint_command and not command_text(req.message):
            prefix = notes.context_for(req.session_id or getattr(orch, "session_id", "web"))
            if prefix:
                message = prefix + message
        from agents.core import session_titles
        from agents.core.llm.request_context import reasoning_scope
        from agents.core.memory.second_brain import local_project_view
        from agents.core.routers._deps import direct_local_owner
        principal_token = bind_turn_principal(_web_principal(request))
        attached_token = context_refs.bind_attached(expansion)
        words_token = session_titles.bind_own_words(message, req.message)   # H413: titled from these
        # Opened here, not inside the turn: the turn resets its own binds before
        # returning, so this is the only place that still holds the list once the
        # reply is in hand. The turn appends to THIS list (see turn_approvals).
        sink, approvals_token = open_turn_approvals()
        from agents.core.turn_notices import open_turn_notices, reset_turn_notices
        notices, notices_token = open_turn_notices()      # H674, bound here for the same reason
        from agents.core.turn_outcome import open_turn_outcome, reset_turn_outcome
        outcome_sink, outcome_token = open_turn_outcome()
        from agents.core.session_transition import open_session_transition, reset_session_transition
        transition_sink, transition_token = open_session_transition()
        measured_outcome = None
        from agents.core.lifecycle_budget import WARMUP
        warming = WARMUP.warming
        from agents.core import turn_interrupts
        from agents.core import turn_notices as turn_notices_mod
        from agents.core.routers.chat_pending import http_actor
        live = None
        bound_session = bound_instance = None
        # Until the handler binds a session, the shared default can belong to another chat.
        reply_session = req.session_id or getattr(orch, "session_id", None)
        try:
            live = turn_interrupts.register(
                http_actor(request), reply_session,
                request.headers.get(turn_interrupts.TURN_ID_HEADER))
            if not side_question:   # H414: a side question must not interrupt the running work
                code_interruptions.interrupt(str(req.session_id or getattr(orch, "session_id", None) or ""))
            with reasoning_scope(req.reasoning), local_project_view(direct_local_owner(request)), speaking(orch, message):
                async with _turn_lease(orch, req.session_id, side_question=side_question) as acquired:
                    if not acquired:
                        return ChatResponse(reply=refusal_reply(TURN_BUSY_REPLY), history_source_used=False if verified_history else None,
                                            board_sources=[] if verified_boards else None,
                                            usage=collector.snapshot(),
                                            runtime_stops=stops.snapshot())
                    if not _instance_matches(req.session_id, req.expected_session_instance):
                        return JSONResponse({"error": "session_replaced"}, status_code=409)
                    if req.session_id is not None:
                        await prepare_session(orch, req.session_id)
                    if not _instance_matches(req.session_id, req.expected_session_instance):
                        return JSONResponse({"error": "session_replaced"}, status_code=409)
                    bound_session = req.session_id or getattr(orch, "session_id", None)
                    bound_instance = _session_instance(bound_session)
                    waiting = entry.admit(bound_session)
                    if waiting is not None:
                        return held_answer(waiting, bound_session)
                    if live is not None:
                        live.session_id, live.began = str(bound_session or ""), True
                    from agents.core.routers.chat_pending import http_chat_binding
                    async with http_chat_binding(orch, request, req.session_id or getattr(orch, "session_id", None)):
                        await _bind_status_scope(collector, orch, req.session_id or getattr(orch, "session_id", None))
                        conversation_token = code_interruptions.bind_conversation(
                            str(req.session_id or getattr(orch, "session_id", None) or ""))
                        # H224: the caller (and only the caller's credential) can stop this
                        # turn with POST /chat/interrupt; it then ends with a reply.
                        from agents.core import turn_steer
                        from agents.core.commands import preappend_command_name
                        actor_id = http_actor(request)
                        turn_hdr = request.headers.get(turn_interrupts.TURN_ID_HEADER)
                        steer_ctx = (nullcontext() if preappend_command_name(message) is not None
                                     else turn_steer.track_turn_steer(
                                         session_id=req.session_id or getattr(orch, "session_id", None),
                                         actor=actor_id,
                                         turn_id=turn_hdr,
                                         owner=_web_principal(request).admin is True,
                                     ))
                        try:
                            with steer_ctx, entry.running():
                                try:
                                    if not _instance_matches(req.session_id, req.expected_session_instance):
                                        return JSONResponse({"error": "session_replaced"}, status_code=409)
                                    await entry.note_sent(bound_session)
                                    carries_files = _reply_may_carry_files(orch, req.message)
                                    with (reply_attachments.offered(carries_files and _web_principal(request).admin),
                                          read_as_scope(_read_as(request))):
                                        reply = await orch.handle_input(
                                            message, channel="web",
                                            agent_override=req.agent if req.preload_skills or req.agent != "jarvis" else None,
                                            **({"preload_skills": tuple(req.preload_skills)} if req.preload_skills else {}),
                                            **({"session_id": req.session_id} if req.session_id is not None else {}),
                                        )
                                except asyncio.CancelledError:
                                    if not turn_interrupts.absorb(live):
                                        raise
                                    reply = turn_interrupts.INTERRUPTED_REPLY
                                    turn_notices_mod.record_turn_notice(turn_interrupts.NOTICE_CODE, turn_interrupts.NOTICE_TEXT)
                                # A command may have changed sessions.
                                reply_session = getattr(orch, "session_id", reply_session)
                                if carries_files:
                                    kept = await reply_attachments.collect(
                                        reply, source=reply_attachments.session_source(reply_session),
                                        owner=_web_principal(request).admin)
                                    reply, attachments = kept.text, kept.files
                                    reply_attachments.note_problems(kept.problems)
                        finally:
                            code_interruptions.reset_conversation(conversation_token)
        except turn_interrupts.TurnIdInUse:
            return JSONResponse({"error": "turn_id_in_use"}, status_code=409)
        except TurnStopped as exc:            # H061: the hub ended a turn that had stalled
            reply = str(exc)
        except asyncio.CancelledError:
            if not turn_interrupts.absorb(live):
                raise
            reply = turn_interrupts.INTERRUPTED_REPLY
            turn_notices_mod.record_turn_notice(turn_interrupts.NOTICE_CODE, turn_interrupts.NOTICE_TEXT)
        finally:
            turn_interrupts.unregister(live)
            entry.give_back()
            measured_outcome = outcome_sink.close(usage=collector.snapshot(), status=collector.status_snapshot())
            reset_turn_outcome(outcome_token)
            reset_session_transition(transition_token)
            queued_approvals[:] = sink
            turn_notices[:] = notices
            reset_turn_approvals(approvals_token)
            reset_turn_notices(notices_token)
            reset_turn_principal(principal_token)
            context_refs.reset_attached(attached_token)
            session_titles.reset_own_words(words_token)
        return ChatResponse(reply=reply, session_id=reply_session if isinstance(reply_session, str) else None,
                            session_instance=(bound_instance if reply_session == bound_session
                                              else transition_sink.instance(reply_session)),
                            board_sources=_consumed_board_sources(verified_boards, expansion),
                            history_source_used=(expansion.history_source is None) if verified_history else None,
                            model_calls=collector.reply_model_calls(reply_session),
                            reply_usage=collector.reply_usage(reply_session),
                            pending_approvals=queued_approvals, warming=warming, notices=turn_notices,
                            attachments=attachments,
                            outcome=_selected_turn_outcome(orch, measured_outcome, usage=collector.snapshot(),
                                                           session_id=reply_session), usage=collector.snapshot(),
                            runtime_stops=stops.snapshot())
    except HTTPException:
        raise
    except Exception:
        # Constant reply — exception text in the client body is an
        # information-exposure pattern; the log line above keeps the specifics.
        logger.exception("chat error")
        # H064: a /retry moved the conversation before its turn failed; the client follows it.
        return ChatResponse(reply="Internal error.", pending_approvals=queued_approvals,
                            session_id=transition_sink and transition_sink.session_id,
                            session_instance=transition_sink and transition_sink.instance_id,
                            board_sources=_consumed_board_sources(verified_boards, expansion),
                            history_source_used=(expansion is not None and expansion.history_source is None)
                                if verified_history else None,
                            notices=turn_notices, usage=collector.snapshot(),
                            runtime_stops=stops.snapshot())


_CHAT_STREAM_PING_SECONDS = 15.0


async def _chat_event_stream(orch, message: str, agent: str, agent_override, principal=None, reasoning=None, session_id=None,
                             attached=None, own_words=None, pending_actor=None, pending_current=None, refused=None,
                             tool_events=False, turn_id=None, pending_poll=False, pending_answers=(), pending_shows=True, pending_owner=None, board_sources=None,
                             disclosure=None, local_projects=False, still_bound=None, expected_session_instance=None,
                             save_partial="off", save_tool_outcomes=False, entry=None, message_model=None, read_as="",
                             turn_events=False, tool_places=False):
    """SSE producer for /chat/stream — cancellation-safe (AUD-7 / F8).

    The model turn runs in a background ``runner`` task feeding a queue; this
    generator consumes it. The consume loop is wrapped in try/finally so that ANY
    exit cancels the runner and awaits its cancellation: a normal end, an error,
    OR — the bug this fixes — the client disconnecting mid-stream, where Starlette
    throws ``GeneratorExit`` into this generator. Previously ``task.cancel()`` sat
    after the loop and was skipped on disconnect, leaving the LLM turn running
    orphaned (burning the backend, never releasing resources).

    H223/H224: the turn is registered with ``turn_interrupts`` under the caller's own
    credential (*pending_actor*, ``http_actor``) and its ``X-Nerva-Turn-Id`` (*turn_id*),
    so ``POST /chat/interrupt`` stops a streamed turn the way it stops a ``POST /chat``
    one: the stream ends with the interrupted reply and a ``turn_interrupted`` notice.
    With *pending_poll* (header ``X-Nerva-Pending: poll``, `nerva chat -i`) the turn's
    questions are offered through ``GET /chat/pending`` exactly as for ``POST /chat``
    (the owner check is *pending_owner*, ``http_owner``) instead of as in-stream events.
    *pending_poll* None: the client shows no question, so none is asked (H316)."""
    # A detached reader can stall at a send. Backpressure tokens and end the
    # stream as incomplete if synchronous progress callbacks cannot keep up.
    queue: asyncio.Queue = asyncio.Queue(maxsize=128 if still_bound is not None else 0)
    overflow = False

    def enqueue_progress(event):
        nonlocal overflow
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            overflow = True

    # Parity with /chat: the ids this turn pushed onto the approval queue, so a
    # streamed "…requires approval" names something the HUD can act on. Filled by
    # the runner just before it announces the end, because the sink lives in the
    # runner task's context and the consumer below is what has to report it.
    queued_approvals: list[int] = []
    turn_notices: list[dict] = []
    sourced = attached is not None and attached.history_source is not None
    live_usage = None
    from agents.core.channels.media_delivery import DirectiveFilter
    from agents.core.channels.outbound_stream import OutboundStream, final_text, safe_notices, safe_prompt
    from agents.core.session_runtime import read_as_scope

    outbound = OutboundStream()
    # H580: a MEDIA: line of a model's reply is never written out; the end names the file instead.
    carries_files = _reply_may_carry_files(orch, message if own_words is None else own_words)
    directives = DirectiveFilter() if carries_files else None
    attachments: list[dict] = []
    draft = None

    async def on_token(token: str):
        from agents.core.turn_outcome import current_turn_outcome, record_visible_output

        visible = outbound.push(directives.feed(token) if directives is not None else token)
        if visible:
            if draft is not None:
                await draft.push(visible)
            record_visible_output(visible)
            await queue.put(("token", visible))
        outcome = current_turn_outcome()
        if visible and outcome is not None:
            await queue.put(("outcome_progress", _selected_turn_outcome(orch, outcome.progress(
                usage=live_usage.snapshot() if live_usage is not None else None,
                status=live_usage.status_snapshot() if live_usage is not None else None),
                usage=live_usage.snapshot() if live_usage is not None else None)))

    async def on_clarify(prompt):
        acknowledged = asyncio.get_running_loop().create_future()
        await queue.put(("clarify", (prompt, acknowledged)))
        return await acknowledged

    async def runner():
        nonlocal live_usage
        from agents.core.turn_usage import turn_usage_scope
        from agents.core.turn_stops import turn_stops_scope
        loop = asyncio.get_running_loop()

        def usage_progress(snapshot):
            from agents.core.turn_outcome import current_turn_outcome

            outcome = current_turn_outcome()
            if outcome is None:
                return
            event = ('outcome_progress', _selected_turn_outcome(orch, outcome.progress(
                usage=snapshot, status=collector.status_snapshot()), usage=snapshot))
            try:
                if asyncio.get_running_loop() is loop:
                    enqueue_progress(event)
            except RuntimeError:
                loop.call_soon_threadsafe(enqueue_progress, event)

        def row_progress(kind, row):
            try:
                if asyncio.get_running_loop() is loop:
                    enqueue_progress((kind, row))
                    return
            except RuntimeError:
                pass
            loop.call_soon_threadsafe(enqueue_progress, (kind, row))

        def tool_progress(row):
            # G11 (H544): already cut to tool/call id/status by the trail itself.
            row_progress("tool", row)

        from agents.core import turn_events as turn_log
        from agents.core import turn_status
        from agents.core.observability.tool_events import turn_listener
        listening = turn_listener(tool_progress, places=tool_places) if tool_events else nullcontext()
        with (chat_cloud_history.web_turn(disclosure), turn_usage_scope() as collector, turn_stops_scope() as stops,
              listening, turn_log.listening((lambda row: row_progress("turn_event", row)) if turn_events else None),
              turn_status.listening(lambda row: row_progress("status", row))):      # H412
            collector.observe_progress(usage_progress)
            live_usage = collector
            await run_in_scope(collector, stops, usage_progress)

    async def run_in_scope(collector, stops, progress):
        nonlocal draft
        # The principal is bound inside the task: a ContextVar set on the endpoint would
        # not reliably reach a generator Starlette drives later. The approval collector
        # is bound here for the same reason.
        from agents.core import context_refs, session_titles
        from agents.core.llm.request_context import reasoning_scope
        from agents.core.memory.second_brain import local_project_view
        from agents.core.session_runtime import message_model_scope
        from agents.core.session_transition import open_session_transition, reset_session_transition

        transition_sink, transition_token = open_session_transition()
        principal_token = bind_turn_principal(principal) if principal is not None else None
        sink, approvals_token = open_turn_approvals()
        from agents.core.turn_notices import open_turn_notices, reset_turn_notices
        notices, notices_token = open_turn_notices()             # H674
        from agents.core.turn_outcome import open_turn_outcome, reset_turn_outcome
        outcome_sink, outcome_token = open_turn_outcome()
        # H430: a memory prefetch's recall line goes out when the prefetch finishes, not
        # with the first token — a slow first token must not hold the indicator back.
        outcome_sink.observe_progress(lambda: progress(collector.snapshot()))
        attached_token = context_refs.bind_attached(attached)   # H579: bound in the task, as above
        words_token = session_titles.bind_own_words(message, message if own_words is None else own_words)  # H413

        # A queued stop or refusal can finish before the handler binds the requested chat.
        session = session_id or getattr(orch, "session_id", None)
        bound_session = bound_instance = None
        steer_entry = waiting = None

        async def end(text: str, *, queued_stop: bool = False) -> None:
            from agents.core.turn_outcome import record_visible_output

            # A queued stop never started output. Running streams keep the CLI token contract.
            held = directives.finish() if directives is not None and not queued_stop else ""
            held = outbound.push(held) if held else ""
            tail, text = ("", final_text(text)) if queued_stop else outbound.finish(text)
            tail = held + tail
            if tail:
                record_visible_output(tail)
                await queue.put(("token", tail))
                await queue.put(("outcome_progress", _selected_turn_outcome(orch, outcome_sink.progress(
                    usage=collector.snapshot(), status=collector.status_snapshot()),
                    usage=collector.snapshot())))
            queued_approvals[:] = sink
            turn_notices[:] = notices
            measured = outcome_sink.close(usage=collector.snapshot(), status=collector.status_snapshot())
            await queue.put(("end", (text, session if isinstance(session, str) else None,
                                      bound_instance if session == bound_session else transition_sink.instance(session),
                                     _selected_turn_outcome(orch, measured, usage=collector.snapshot(),
                                                            session_id=session), collector.snapshot(),
                                     stops.snapshot(), transition_sink.finish(session),
                                     collector.reply_model_calls(session), collector.reply_usage(session),
                                     steer_entry.receipt() if steer_entry is not None else None,
                                     waiting.public() if waiting is not None else None, turn_log.exchange())))

        from agents.core import turn_events as turn_log
        from agents.core import turn_interrupts
        from agents.core import turn_notices as turn_notices_mod
        live = None
        try:
            if refused is not None:
                # H058: the endpoint already refused this command on the busy path (and
                # audited it); it ends here, without waiting for the running turn's lease.
                await end(refused)
                return
            waiting = entry.early(session) if entry is not None else None      # H060
            if waiting is not None:
                bound_session, bound_instance = session, _session_instance(session)
                await end(waiting.text)
                return
            live = turn_interrupts.register(pending_actor, session, turn_id)
            from agents.core import code_interruptions
            from agents.core.commands import side_question_command_name
            side_question = side_question_command_name(own_words or message) is not None
            if not side_question:
                code_interruptions.interrupt(str(session_id or getattr(orch, "session_id", None) or ""))
            with (reasoning_scope(reasoning), message_model_scope(message_model), local_project_view(local_projects),
                  speaking(orch, message)):
                async with _turn_lease(orch, session_id, side_question=side_question) as acquired:
                    if not acquired:
                        await end(refusal_reply(TURN_BUSY_REPLY))
                        return
                    if not _instance_matches(session_id, expected_session_instance):
                        await queue.put(("session_replaced", None))
                        return
                    if session_id is not None:
                        from agents.core.session_continuation import prepare_session
                        await prepare_session(orch, session_id)
                    if not _instance_matches(session_id, expected_session_instance):
                        await queue.put(("session_replaced", None))
                        return
                    if still_bound is not None and not still_bound():
                        raise RuntimeError("chat binding changed before dispatch")
                    if still_bound is not None:
                        still_bound.begin()
                    bound_session = session_id or getattr(orch, "session_id", None)
                    bound_instance = _session_instance(bound_session)
                    waiting = entry.admit(bound_session) if entry is not None else None
                    if waiting is not None:
                        await end(waiting.text)
                        return
                    if live is not None:
                        live.session_id, live.began = str(bound_session or ""), True
                    pending_service = getattr(orch, "_pending_input_service", None)
                    runtime = (pending_service() if pending_actor is not None and pending_poll is not None
                               and callable(pending_service) else None)
                    bound_session = session_id or getattr(orch, "session_id", None)
                    if runtime is None:
                        binding = nullcontext()
                    elif pending_poll:
                        # H223: questions go through GET /chat/pending, as on POST /chat.
                        binding = runtime.bind_http(pending_actor, bound_session, None, pending_current,
                                                    poll=True, owner=pending_owner, answers=pending_answers)
                    else:
                        binding = runtime.bind_http(pending_actor, bound_session, on_clarify, pending_current,
                                                    shows=pending_shows)
                    with binding:
                        await _bind_status_scope(collector, orch, session_id or getattr(orch, "session_id", None))
                        conversation_token = code_interruptions.bind_conversation(
                            str(session_id or getattr(orch, "session_id", None) or ""))
                        from agents.core import turn_steer
                        from agents.core.commands import preappend_command_name
                        steer_ctx = (nullcontext() if preappend_command_name(own_words or message) is not None
                                     else turn_steer.track_turn_steer(
                                         session_id=bound_session,
                                         actor=pending_actor,
                                         turn_id=turn_id,
                                         owner=bool(principal and principal.admin),
                                     ))
                        try:
                            # H223/H224: POST /chat/interrupt stops this streamed turn too,
                            # for the credential that started it and the turn it names.
                            if save_partial != "off" and bound_instance:
                                from agents.core.memory.interrupted import Capture
                                draft = Capture(orch.checkpoints, bound_session, bound_instance,
                                                tools=save_tool_outcomes, asked=save_partial == "asked")
                            with (steer_ctx as steer_entry, draft or nullcontext(),
                                  entry.running() if entry is not None else nullcontext()):
                                try:
                                    if not _instance_matches(session_id, expected_session_instance):
                                        await queue.put(("session_replaced", None))
                                        return
                                    if entry is not None:
                                        await entry.note_sent(bound_session)
                                    with (reply_attachments.offered(carries_files and bool(principal and principal.admin)),
                                          read_as_scope(read_as)):
                                        full = await orch.handle_input_stream(
                                            message, channel="web", on_token=on_token, agent_override=agent_override,
                                            **({"preload_skills": disclosure.preload_skills}
                                               if disclosure and disclosure.preload_skills else {}),
                                            **({"session_id": session_id} if session_id is not None else {}),
                                        )
                                except asyncio.CancelledError:
                                    if not turn_interrupts.absorb(live):
                                        raise
                                    full = turn_interrupts.INTERRUPTED_REPLY
                                    turn_notices_mod.record_turn_notice(turn_interrupts.NOTICE_CODE,
                                                                        turn_interrupts.NOTICE_TEXT)
                                    if draft is not None and draft.attempted:
                                        turn_notices_mod.record_turn_notice(
                                            "tool_effects_review",
                                            "An action may still finish. Reopen this chat and check its tool "
                                            "outcomes and activity before repeating anything.")
                                    if save_partial == "asked" and (draft is None or not draft.size):
                                        turn_notices_mod.record_turn_notice(
                                            "reply_fragment_not_confirmed",
                                            "No saved text was confirmed before Stop. Some replies stay hidden "
                                            "until the final check. Review the conversation and activity before retrying.")
                        finally:
                            code_interruptions.reset_conversation(conversation_token)
            actual = getattr(orch, "session_id", session)
            if still_bound is None:
                session = actual
            elif actual and actual == transition_sink.session_id:
                # Only a change this turn made and confirmed can move a reconnecting reader.
                if not still_bound.pin_transition(actual, transition_sink.instance(actual)):
                    await queue.put(("session_replaced", None))
                    return
                session = actual
            if carries_files:
                kept = await reply_attachments.collect(full, source=reply_attachments.session_source(session),
                                                       owner=bool(principal and principal.admin))
                full, attachments[:] = kept.text, kept.files
                reply_attachments.note_problems(kept.problems)
            await end(full)
        except turn_interrupts.TurnIdInUse:
            await end("Turn ID already in use.")
        except TurnStopped as exc:            # H061: the hub ended a turn that had stalled
            await end(str(exc))
        except HTTPException:
            # H435: the owner wrote here while this guest's message waited (see turn_lease).
            await end("This conversation is the owner's now. Start a new chat and send your message again.")
        except asyncio.CancelledError:
            if not turn_interrupts.absorb(live):
                raise  # client disconnected → propagate so the turn actually stops
            turn_notices_mod.record_turn_notice(turn_interrupts.NOTICE_CODE, turn_interrupts.NOTICE_TEXT)
            await end(turn_interrupts.INTERRUPTED_REPLY, queued_stop=True)
        except Exception:
            logger.exception("chat stream runner error")
            # Constant marker — the SSE end event reaches the client verbatim,
            # so exception text here would leak internals the same way the
            # non-stream path used to. The ids go out even here: whatever the turn
            # queued before it raised is still sitting on the approval queue.
            queued_approvals[:] = sink
            turn_notices[:] = notices
            # H064: a /retry moved the conversation before its turn failed; the client
            # follows it, a reconnecting reader too once its reply is bound to both ends.
            moved = transition_sink
            if still_bound is not None and moved.session_id and not still_bound.pin_transition(
                    moved.session_id, moved.instance_id):
                moved = None
            await queue.put(("error", (collector.snapshot(), stops.snapshot(),
                                       moved and moved.session_id, moved and moved.instance_id)))
        finally:
            turn_interrupts.unregister(live)
            if entry is not None:
                entry.give_back()
            reset_session_transition(transition_token)
            outcome_sink.close()
            reset_turn_outcome(outcome_token)
            reset_turn_approvals(approvals_token)
            reset_turn_notices(notices_token)
            context_refs.reset_attached(attached_token)
            session_titles.reset_own_words(words_token)
            if principal_token is not None:
                reset_turn_principal(principal_token)

    from agents.core.lifecycle_budget import WARMUP
    warming = WARMUP.warming          # H677: served before the boot warm-up finished
    task = asyncio.create_task(runner())
    try:
        # H223: a turn the hub keeps names its conversation at once, so a client that dies before
        # the end can be told where its answer went.
        kept = {"session_id": session_id} if still_bound is not None else {}
        yield f"data: {json.dumps({'type': 'start', 'agent': agent, **kept})}\n\n"
        while True:
            try:
                kind, data = await asyncio.wait_for(queue.get(), _CHAT_STREAM_PING_SECONDS)
            except TimeoutError:
                # Local models can prefill for longer than the client's idle timeout.
                yield ": ping\n\n"
                continue
            if overflow:
                return
            if kind == "token":
                yield f"data: {json.dumps({'type': 'token', 'text': data})}\n\n"
            elif kind == "outcome_progress":
                yield f"data: {json.dumps({'type': 'outcome_progress', 'outcome': data})}\n\n"
            elif kind == "tool":
                yield f"data: {json.dumps({'type': 'tool', 'event': data})}\n\n"
            elif kind == "turn_event":
                yield f"data: {json.dumps({'type': 'turn_event', 'event': data})}\n\n"
            elif kind == "status":
                yield f"data: {json.dumps({'type': 'status', 'status': data})}\n\n"
            elif kind == "clarify":
                prompt, acknowledged = data
                yield f"data: {json.dumps(safe_prompt(prompt))}\n\n"
                if not acknowledged.done():
                    acknowledged.set_result(True)
            elif kind == "end":
                full, actual_session, session_instance, outcome, usage, stops, transition, model_calls, reply_usage, steering, held, exchange = data
                turn_notices[:] = safe_notices(turn_notices)
                extra = {"session_transition": transition} if transition is not None else {}
                if steering is not None:
                    extra["steering"] = steering
                if held is not None:
                    extra["held"] = held
                if exchange is not None:
                    extra["exchange"] = exchange        # H194: names this question and its reply
                if attachments:
                    extra["attachments"] = attachments
                if model_calls:
                    extra["model_calls"] = model_calls
                    if reply_usage is not None:
                        extra["reply_usage"] = reply_usage
                if sourced:
                    extra["history_source_used"] = attached.history_source is None
                if board_sources is not None:
                    extra["board_sources"] = _consumed_board_sources(board_sources, attached)
                yield f"data: {json.dumps({'type': 'end', 'agent': agent, 'text': full, 'session_id': actual_session, 'session_instance': session_instance, 'pending_approvals': queued_approvals, 'warming': warming, 'notices': turn_notices, 'outcome': outcome, 'usage': usage, 'runtime_stops': stops, **extra})}\n\n"
                break
            elif kind == "session_replaced":
                yield 'data: {"type":"session_replaced"}\n\n'
                break
            elif kind == "error":
                # Same shape on the error end event — a client that always reads the
                # field should never have to special-case the failure branch, and a
                # turn that queued something before failing still has to name it.
                usage, stops, moved_to, moved_instance = data
                turn_notices[:] = safe_notices(turn_notices)
                extra = {"history_source_used": attached.history_source is None} if sourced else {}
                if board_sources is not None:
                    extra["board_sources"] = _consumed_board_sources(board_sources, attached)
                yield f"data: {json.dumps({'type': 'end', 'agent': agent, 'text': 'Eroare internă.', 'session_id': moved_to, 'session_instance': moved_instance, 'pending_approvals': queued_approvals, 'warming': warming, 'notices': turn_notices, 'outcome': None, 'usage': usage, 'runtime_stops': stops, **extra})}\n\n"
                break
    finally:
        # Runs on normal completion AND on client disconnect (GeneratorExit). Awaiting
        # a non-yielding coroutine here is allowed during generator close, so the model
        # turn is always cancelled and reaped — never left running for a gone client.
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("chat stream runner cleanup failed")


@app.post("/chat/stream", dependencies=[Depends(_user_guard), Depends(_same_profile), Depends(_noted_client)])
async def chat_stream(req: ChatRequest, request: Request):
    return await _stream_turn(req, request)


async def _stream_turn(req: ChatRequest, request: Request, run=None):
    """The checks of a streamed turn, then the turn. With *run* (``http_runs.Run``, H476) the hub holds
    the turn and not this request: the events themselves are returned, or the response that refuses it."""
    _validate_strict_attachment_request(req)
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    req = _pin_sourced_destination(req, request)
    req = _held_request(req, request)
    reconnect = run is None and "x-nerva-reconnect" in request.headers
    binding = run.binding if run is not None else None
    if reconnect:
        # Without a conversation or a credential to check a later page against, the reply is
        # an ordinary stream: the missing response header tells the page it cannot resume.
        from agents.core.routers.chat_pending import http_actor
        reconnect = bool((req.session_id or getattr(orch, "session_id", None)) and http_actor(request))
    if reconnect and req.session_id is None:
        # A queued or detached turn must never follow a later choice in another tab.
        req = req.model_copy(update={"session_id": orch.session_id})
    if reconnect:
        from agents.core import chat_reconnect
        binding = chat_reconnect.Binding(orch, req.session_id, request, question=req.message, agent=req.agent)
    state = await _guard_chat_request(req, request)
    if state != "current":
        return _instance_refusal(state)
    from agents.core.session_runtime import message_model_scope
    model, no_model = await _message_model(req, request)
    if no_model is not None:
        return no_model
    with message_model_scope(model):
        disclosure = await chat_cloud_history.prepare(orch, req, owner=_web_principal(request).admin)
    verified_history = await _history_source(req, request)
    verified_boards = await _verified_board_sources(req)

    if req.session_id is not None:
        from agents.core.session_continuation import ContinuationRefused, prepare_session
        try:
            await prepare_session(orch, req.session_id)
        except ContinuationRefused as exc:
            return JSONResponse({"error": exc.reason}, status_code=exc.status)
    refused = await _busy_command_refusal(request, req.session_id, req.message)   # H058, see /chat
    agent_override = req.agent if req.preload_skills or req.agent != "jarvis" else None
    # H579: @file:path references are attached for the turn here too, as on /chat.
    from agents.core import context_refs
    from agents.core.commands import command_text, preappend_command_name

    checkpoint_command = preappend_command_name(req.message) is not None   # see /chat
    expansion = (None if checkpoint_command or refused is not None
                 else await _expand_references(req, request))
    expansion = await _attach_chat_files(req, request, expansion)
    expansion = await _attach_editor_attachments(req, expansion)
    if expansion is not None:
        expansion = _attach_history_source(req, expansion, verified_history)
        expansion = _attach_board_sources(req, expansion, verified_boards)
    # H10.21 parity (Q2): the stream path injects the session's notes block the
    # same way /chat does — before this, persistent notes silently stopped
    # applying the moment the cockpit switched to streaming.
    message = req.message
    notes = getattr(orch, "notes", None)
    if notes is not None and not checkpoint_command and not command_text(req.message):
        prefix = notes.context_for(req.session_id or getattr(orch, "session_id", "web"))
        if prefix:
            message = prefix + message
    from agents.core import turn_interrupts
    from agents.core.routers.chat_pending import (
        answers_here, http_actor, http_owner, reads_questions, shows_questions)
    from agents.core.routers._deps import direct_local_owner
    actor = http_actor(request)
    # H223: `nerva chat -i` asks for the POST /chat question path (GET /chat/pending, which
    # also carries the owner's secret prompts) instead of in-stream clarify events.
    pending_poll = request.headers.get("x-nerva-pending", "").strip().lower() == "poll"
    if not reads_questions(request):
        pending_poll = None         # H316: nobody reads a question there, so none is asked
    if run is not None:
        pending_poll = False        # H476: a run keeps its questions and says that it waits
    if reconnect and not (binding.bound() and chat_reconnect.make_room()):
        reconnect, binding = False, None
    from agents.core.memory.interrupted import copy_mode
    keeps = copy_mode(orch, request.headers.get("x-nerva-save-partial"), _web_principal(request).admin)     # H678
    if keeps == "asked" and not (expansion is not None and not expansion.block and not req.message.lstrip().startswith("/")
                                 and not (req.attachments or req.attached_files or req.history_reference or req.board_references
                                          or req.workshop_source or req.cloud_history)):
        keeps = copy_mode(orch, None, _web_principal(request).admin)    # asked by name: ordinary typed text only
    stream = _chat_event_stream(orch, message, req.agent, agent_override, principal=_web_principal(request), reasoning=req.reasoning, session_id=req.session_id,
                           disclosure=disclosure,
                           attached=expansion, own_words=req.message, pending_actor=actor, board_sources=verified_boards,
                           pending_current=lambda: actor is not None and http_actor(request) == actor,
                           refused=refused, tool_events=req.tool_events,
                           turn_id=(run.id if run is not None else
                                    turn_interrupts.turn_id_from(request.headers.get(turn_interrupts.TURN_ID_HEADER))),
                           pending_poll=pending_poll, pending_answers=answers_here(request), pending_shows=run is not None or shows_questions(request), pending_owner=lambda: http_owner(request),
                            local_projects=direct_local_owner(request), still_bound=binding,
                            expected_session_instance=req.expected_session_instance,
                            entry=_held_entry(req, request),
                            save_tool_outcomes=(keeps == "auto"
                                                or request.headers.get("x-nerva-save-tool-outcomes") == "1"),
                            save_partial=keeps, message_model=model, read_as=_read_as(request),
                            turn_events=req.turn_events and _web_principal(request).admin,
                            tool_places=req.tool_places and _web_principal(request).admin)
    if run is not None:
        return stream
    if reconnect:
        return chat_reconnect.start(request, stream, binding)
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# Voice routes (/tts, /tts/stream, /api/voice/*) extracted to routers/voice.py (CLN-3).


# ── Status (HUD-compatible) ──────────────────────────────────────

# ... extracted to routers/status.py (CLN-3)


async def _llm_ready() -> dict:
    """Compatibility readiness projection over the shared local inventory."""
    from agents.core.llm.local_model_inventory import project_llm_status

    projected = project_llm_status(await _list_local_models())
    return {"state": projected["model_state"], "model": projected["loaded_model"]}


# ... /status extracted to routers/status.py (CLN-3)




# ── Dashboard (HUD-compatible) ───────────────────────────────────

_dashboard_cache = {"weather": "", "news": [], "cached_at": 0}
# Serialize cache refreshes so concurrent /dashboard requests don't race on the
# weather/calendar update (double-fetch or partial write under load). BUG-1.
_dashboard_lock = asyncio.Lock()


# CLN-3: /dashboard, /tasks, /ticker extracted to agents/core/routers/dashboard.py
# (`_dashboard_cache` + `_dashboard_lock` above stay here — the router reads them
#  through `sys.modules.get("agents.web")` so tests' monkeypatch is still observed.)




# ── Existing endpoints (unchanged) ───────────────────────────────

# `/memory` + `/memory/clear` (bare HUD routes) live in the memory_hud router (CLN-3).




# CLN-3: /sessions + /sessions/resume extracted to agents/core/routers/sessions.py


# /security route extracted to agents/core/routers/security_hud.py (CLN-3).


# /bench route extracted to agents/core/routers/bench.py (CLN-3).








# ── H15.4 Secret broker + H10.1 Embeddable Chat Widget ────────────────────────
# Both surfaces (/api/secrets/broker..., /api/admin/widgets, /api/widget...) live
# in the secrets router (CLN-3). They reach state only via the orchestrator
# (orch.secret_broker / orch.widgets), so nothing web.py-owned moved.


# ── H13.2 Constrained decoding (GBNF grammar) ─────────────────────────────────

# ── H14.3 Sleep-time memory consolidation ─────────────────────────────────────
# `/api/memory/consolidate` lives in the memory_kg router (CLN-3).


# ── H7.11 Learning-loop promotions ────────────────────────────────────────────

# /api/learning/propose extracted to agents/core/routers/learning.py (CLN-3)


# /api/workflows step/generate + hierarchical extracted to routers/workflows.py (CLN-3).


# /api/context/compress (+ ContextCompressBody) extracted to routers/tools.py (CLN-3)


# CLN-3: vlm/desktop/media routes (VLMDescribeBody/DesktopStepsBody/MediaGenBody +
# /api/vlm/status, /api/vlm/describe, /api/desktop/preview, /api/media,
# /api/media/generate) extracted to agents/core/routers/multimodal.py.


# H21.0 — mount the cognition APIRouter (keeps cognition endpoints out of the
# web.py god-object). User-guarded like the rest of the /api surface.
from agents.core.cognition.api import router as _cognition_router  # noqa: E402

app.include_router(_cognition_router, dependencies=[Depends(_user_guard)])

# Per-domain routers extracted from this god-object (CLN-3). These preserve the
# original (ungated) behavior of their routes — mounted without extra deps.
from agents.core.routers.feedback import router as _feedback_router  # noqa: E402
from agents.core.routers.onboarding import router as _onboarding_router  # noqa: E402
from agents.core.routers.wyoming import router as _wyoming_router  # noqa: E402

app.include_router(_wyoming_router)
app.include_router(_onboarding_router)
from agents.core.routers.preferences import router as _preferences_router  # noqa: E402

app.include_router(_preferences_router)
from agents.core.routers.chat_pending import router as _chat_pending_router  # noqa: E402
from agents.core.routers.chat_wire import router as _chat_wire_router  # noqa: E402
app.include_router(_chat_pending_router)
app.include_router(_chat_wire_router)   # H177: POST /chat/wire/ticket + the /chat/wire socket
from agents.core.routers.http_runs import router as _http_runs_router  # noqa: E402
app.include_router(_http_runs_router)   # H476: /v1/runs, one long agent run by its id
# H165 — the owner's docs, read-only from an allowlist; user-guarded on the router.
from agents.core.routers.help_docs import router as _help_docs_router  # noqa: E402

app.include_router(_help_docs_router)
from agents.core.routers.composer_vision import router as _composer_vision_router
app.include_router(_composer_vision_router)
app.include_router(_feedback_router)
# Owner-scheduled jobs (Hermes absorption, wave 2): every route carries admin_guard itself.
from agents.core.routers.jobs import router as _jobs_router  # noqa: E402

app.include_router(_jobs_router)
from agents.core.routers.chat_attachments import router as _chat_attachments_router  # noqa: E402

app.include_router(_chat_attachments_router)
# These preserve each route's original per-route deps (gating lives on the routes
# themselves, not the include), so behavior is unchanged.
from agents.core.routers.a2a import router as _a2a_router  # noqa: E402
from agents.core.routers.outside_agents import router as _outside_agents_router  # noqa: E402
from agents.core.routers.actions import router as _actions_router  # noqa: E402
from agents.core.routers.admin import router as _admin_router  # noqa: E402
from agents.core.routers.analytics import router as _analytics_router  # noqa: E402
from agents.core.routers.arena import router as _arena_router  # noqa: E402
from agents.core.routers.autonomy import router as _autonomy_router  # noqa: E402
from agents.core.routers.kanban import router as _kanban_router  # noqa: E402
from agents.core.routers.hermes_runtime import router as _hermes_runtime_router  # noqa: E402
from agents.core.routers.missions import router as _missions_router  # noqa: E402
from agents.core.routers.bench import router as _bench_router  # noqa: E402
from agents.core.routers.ops import router as _ops_router  # noqa: E402
from agents.core.routers.media_director import router as _media_director_router  # noqa: E402
from agents.core.routers.media_screens import router as _media_screens_router  # noqa: E402
from agents.core.routers.acquisition import router as _acquisition_router  # noqa: E402
from agents.core.routers.ambient import router as _ambient_router  # noqa: E402
from agents.core.routers.self_improvement import router as _self_improvement_router  # noqa: E402
from agents.core.routers.backup import DOWNLOAD_TICKETS, router as _backup_router  # noqa: E402
from agents.core.routers.company import router as _company_router  # noqa: E402
from agents.core.routers.operator_bench import router as _operator_bench_router  # noqa: E402
from agents.core.routers.host_probe import router as _host_probe_router  # noqa: E402
from agents.core.routers.power import router as _power_router  # noqa: E402
from agents.core.routers.pressure import router as _pressure_router  # noqa: E402
from agents.core.routers.model_setup import router as _model_setup_router  # noqa: E402
from agents.core.routers.permissions import router as _permissions_router  # noqa: E402
from agents.core.routers.report import router as _report_router  # noqa: E402
from agents.core.routers.openai_compat import router as _openai_compat_router  # noqa: E402
from agents.core.routers.files import router as _files_router  # noqa: E402
from agents.core.routers.room_peers import router as _room_peers_router  # noqa: E402
from agents.core.routers.hooks import router as _hooks_router  # noqa: E402  (G17 owner hooks)
from agents.core.routers.channel_config import router as _channel_config_router  # noqa: E402
from agents.core.routers.channel_packages import router as _channel_packages_router  # noqa: E402
from agents.core.routers.brain import router as _brain_router  # noqa: E402
from agents.core.routers.browser import router as _browser_router  # noqa: E402
from agents.core.routers.canvas import router as _canvas_router  # noqa: E402
from agents.core.routers.capture import router as _capture_router  # noqa: E402
from agents.core.routers.jarvis_os import router as _jarvis_os_router  # noqa: E402
from agents.core.routers.data_spaces import router as _data_spaces_router  # noqa: E402
from agents.core.routers.design_manifest import router as _design_manifest_router  # noqa: E402
from agents.core.routers.vault import router as _vault_router  # noqa: E402
from agents.core.routers.packs import router as _packs_router  # noqa: E402
from agents.core.routers.integrations import router as _integrations_router  # noqa: E402
from agents.core.routers.memory_hud import router as _memory_hud_router  # noqa: E402
from agents.core.routers.memory_kg import router as _memory_kg_router  # noqa: E402
from agents.core.routers.mesh import router as _mesh_router  # noqa: E402
from agents.core.routers.models_llm import router as _models_llm_router  # noqa: E402
from agents.core.routers.provider_credentials import router as _provider_credentials_router  # noqa: E402
from agents.core.routers.provider_selection import router as _provider_selection_router  # noqa: E402
from agents.core.routers.integrations_setup import router as _integrations_setup_router  # noqa: E402
from agents.core.routers.media_backends import router as _media_backends_router  # noqa: E402
from agents.core.routers.secret_sources import router as _secret_sources_router  # noqa: E402
from agents.core.routers.stored_secrets import router as _stored_secrets_router  # noqa: E402
from agents.core.routers.owner_config import router as _owner_config_router  # noqa: E402
from agents.core.routers.custom_endpoints import router as _custom_endpoints_router  # noqa: E402
from agents.core.routers.multimodal import router as _multimodal_router  # noqa: E402
from agents.core.routers.notes import router as _notes_router  # noqa: E402
from agents.core.routers.provenance import router as _provenance_router  # noqa: E402
from agents.core.routers.oauth import router as _oauth_router  # noqa: E402
from agents.core.routers.chatgpt_plan import router as _chatgpt_plan_router  # noqa: E402
from agents.core.routers.nous_portal import router as _nous_portal_router  # noqa: E402
from agents.core.routers.nous_proxy import router as _nous_proxy_router  # noqa: E402
from agents.core.routers.market import router as _market_router  # noqa: E402
from agents.core.routers.market_watchlist import router as _market_watchlist_router  # noqa: E402
from agents.core.routers.creative import router as _creative_router  # noqa: E402
from agents.core.routers.security_skills import router as _security_skills_router  # noqa: E402
from agents.core.routers.coach import router as _coach_router  # noqa: E402
from agents.core.routers.profile_scope import router as _profile_scope_router  # noqa: E402
from agents.core.routers.system_profiles import router as _system_profiles_router  # noqa: E402
from agents.core.routers.support import router as _support_router  # noqa: E402
from agents.core.routers.codeintel import router as _codeintel_router  # noqa: E402
from agents.core.routers.pairing import router as _pairing_router  # noqa: E402
from agents.core.routers.browser_auth import router as _browser_auth_router  # noqa: E402
from agents.core.routers.quickbar import router as _quickbar_router  # noqa: E402
from agents.core.routers.commands import router as _commands_router  # noqa: E402
from agents.core.routers.dashboard import router as _dashboard_router  # noqa: E402
from agents.core.routers.agents_api import router as _agents_api_router  # noqa: E402
from agents.core.routers.dashboard import dashboard  # noqa: E402  (re-export: MCP route-tool + drift guard resolve web.dashboard)
from agents.core.routers.payments import router as _payments_router  # noqa: E402
from agents.core.routers.mcp import router as _mcp_router  # noqa: E402
from agents.core.routers.acp import router as _acp_router  # noqa: E402  (G11 editor agent)
from agents.core.routers.voice import router as _voice_router  # noqa: E402
from agents.core.routers.eval import router as _eval_router  # noqa: E402
from agents.core.routers.heartbeat import router as _heartbeat_router  # noqa: E402
from agents.core.routers.learning import router as _learning_router  # noqa: E402
from agents.core.routers.workflows import router as _workflows_router  # noqa: E402
from agents.core.routers.plugins import router as _plugins_router  # noqa: E402
from agents.core.routers.extension_packages import router as _extension_packages_router  # noqa: E402  (H028)
from agents.core.routers.quality import router as _quality_router  # noqa: E402
from agents.core.routers.review import router as _review_router  # noqa: E402
from agents.core.routers.sessions import router as _sessions_router  # noqa: E402
from agents.core.routers.rooms import router as _rooms_router  # noqa: E402
from agents.core.routers.secrets import router as _secrets_router  # noqa: E402
from agents.core.routers.security import router as _security_router  # noqa: E402
from agents.core.routers.security_hud import router as _security_hud_router  # noqa: E402
from agents.core.routers.skills import router as _skills_router  # noqa: E402
from agents.core.routers.skill_curator import router as _skill_curator_router  # noqa: E402
from agents.core.routers.skill_setup import router as _skill_setup_router  # noqa: E402  (G20, H342)
from agents.core.routers.skill_taps import router as _skill_taps_router  # noqa: E402  (G20, H025)
from agents.core.routers.skill_publish import router as _skill_publish_router  # noqa: E402  (H352)
from agents.core.routers.ui_plugins import router as _ui_plugins_router  # noqa: E402  (H211)
from agents.core.routers.skill_projects import router as _skill_projects_router  # noqa: E402  (H343)
from agents.core.routers.skill_documents import router as _skill_documents_router  # noqa: E402  (H619)
from agents.core.routers.status import router as _status_router  # noqa: E402
from agents.core.routers.status import status  # noqa: E402  (re-export: MCP route-tool + drift guard resolve web.status)
from agents.core.routers.swarm import router as _swarm_router  # noqa: E402
from agents.core.routers.system_map import router as _system_map_router  # noqa: E402
from agents.core.routers.presence import router as _presence_router  # noqa: E402
from agents.core.routers.tools import router as _tools_router  # noqa: E402
from agents.core.routers.webhooks import router as _webhooks_router  # noqa: E402
from agents.core.routers.outbound_webhooks import router as _outbound_webhooks_router  # noqa: E402  (H409)
from agents.core.routers.moa import router as _moa_router  # noqa: E402  (H032 MoA presets)
from agents.core.routers.browser_broker import router as _browser_broker_router  # noqa: E402  (H086 broker)
from agents.core.routers.pets import router as _pets_router  # noqa: E402  (H214/H238/H590 Petdex)

app.include_router(_webhooks_router)
app.include_router(_outbound_webhooks_router)
app.include_router(_a2a_router)
app.include_router(_outside_agents_router)
app.include_router(_pairing_router)
app.include_router(_browser_auth_router)   # H509 owner browser sign-in
app.include_router(_quickbar_router)
app.include_router(_commands_router)
app.include_router(_canvas_router)
from agents.core.routers.artifact_store import router as _artifact_store_router
app.include_router(_artifact_store_router)
app.include_router(_browser_router)
app.include_router(_capture_router)
app.include_router(_jarvis_os_router)
app.include_router(_rooms_router)
app.include_router(_notes_router)
app.include_router(_market_router)
app.include_router(_market_watchlist_router)
app.include_router(_creative_router)
app.include_router(_security_skills_router)
app.include_router(_coach_router)
app.include_router(_system_profiles_router)
app.include_router(_profile_scope_router)
app.include_router(_support_router)
app.include_router(_codeintel_router)
app.include_router(_actions_router)
app.include_router(_arena_router)
app.include_router(_review_router)
app.include_router(_quality_router)
app.include_router(_security_router)
app.include_router(_security_hud_router)
app.include_router(_skills_router)
app.include_router(_skill_curator_router)
app.include_router(_skill_setup_router)   # G20: a skill's declared variables (H342)
app.include_router(_skill_taps_router)   # G20: skill taps, the trusted sources (H025)
app.include_router(_skill_publish_router)   # H352: publishing a skill to a GitHub repository
app.include_router(_extension_packages_router)   # H028: one installed extension, and how it goes away
app.include_router(_ui_plugins_router)   # H211: UI plugins by other people, in a sealed frame
app.include_router(_skill_projects_router)   # H343: the skills of a trusted project
app.include_router(_skill_documents_router)   # H619: a skill made from a document
app.include_router(_status_router)
app.include_router(_data_spaces_router)
app.include_router(_design_manifest_router)
app.include_router(_vault_router)
app.include_router(_packs_router)
app.include_router(_secrets_router)
app.include_router(_mesh_router)
app.include_router(_autonomy_router)
app.include_router(_kanban_router)
app.include_router(_hermes_runtime_router)
app.include_router(_missions_router)
app.include_router(_models_llm_router)
app.include_router(_provider_credentials_router)
app.include_router(_provider_selection_router)
app.include_router(_integrations_setup_router)   # HUD Integrations panel (keys, test, consented choice)
app.include_router(_media_backends_router)   # H517: backends of the owner's own, one list for seven kinds
app.include_router(_secret_sources_router)   # H494: where each key comes from, and what else holds it
app.include_router(_stored_secrets_router)   # H187: where the key to the stored secrets is
app.include_router(_owner_config_router)   # H268/H632: one edit path by name, the source map
app.include_router(_custom_endpoints_router)
app.include_router(_moa_router)
app.include_router(_browser_broker_router)
app.include_router(_pets_router)
app.include_router(_oauth_router)
app.include_router(_chatgpt_plan_router)
app.include_router(_nous_portal_router)
app.include_router(_brain_router)
app.include_router(_swarm_router)
app.include_router(_system_map_router)
app.include_router(_presence_router)
app.include_router(_memory_hud_router)
app.include_router(_memory_kg_router)
app.include_router(_analytics_router)
app.include_router(_admin_router)
app.include_router(_integrations_router)
app.include_router(_dashboard_router)
app.include_router(_payments_router)
app.include_router(_mcp_router)
app.include_router(_acp_router)
app.include_router(_agents_api_router)
app.include_router(_voice_router)
app.include_router(_multimodal_router)
app.include_router(_provenance_router)
app.include_router(_eval_router)
app.include_router(_heartbeat_router)
app.include_router(_learning_router)
app.include_router(_workflows_router)
app.include_router(_tools_router)
app.include_router(_plugins_router)
app.include_router(_sessions_router)
app.include_router(_bench_router)
app.include_router(_ops_router)
app.include_router(_media_director_router)
app.include_router(_media_screens_router)
app.include_router(_acquisition_router)
app.include_router(_ambient_router)
app.include_router(_self_improvement_router)
app.include_router(_backup_router)
app.include_router(_company_router)
app.include_router(_operator_bench_router)
app.include_router(_host_probe_router)
app.include_router(_power_router)   # H182: GET /api/power + /api/power/stream
app.include_router(_pressure_router)   # H161: GET /api/system/pressure + dismiss
app.include_router(_model_setup_router)
app.include_router(_permissions_router)
app.include_router(_report_router)
# G12 (H560/H614): OpenAI-compatible API. Off unless openai_api.enabled; each route checks
# its own bearer key in the handler (never the hub tokens), see routers/openai_compat.py.
app.include_router(_openai_compat_router)
# H477 — which tools and skills there are for whoever asks, from what is registered now.
from agents.core.routers.client_discovery import router as _client_discovery_router  # noqa: E402

app.include_router(_client_discovery_router)
app.include_router(_nous_proxy_router)     # H041: /v1/nous, with an owner key of the same API
# G21 (H142): the owner's HUD file browser over approved folders. Admin-only; rename and
# delete are approval cards at the irreversible tier, never applied by the request.
app.include_router(_files_router)
# H658: remote room members. Owner routes are admin-only; the /api/room-peers/peer/* routes
# take no hub token — a pinned Ed25519 signature and the NervaRoom grant this hub issued
# authenticate them — and every route answers 404 unless JARVIS_ROOM_PEERS is on.
app.include_router(_room_peers_router)
app.include_router(_hooks_router)
# G21 (H151/H160): view and edit channel settings from the HUD. Admin-only; secrets only
# through the integration-key store and never echoed; .env and managed pins win.
app.include_router(_channel_config_router)
app.include_router(_channel_packages_router)
# H175: the owner's other hubs — saved, tested, made primary and used from the desktop.
from agents.core.routers.gateways import router as _gateways_router  # noqa: E402
app.include_router(_gateways_router)

from agents.core.routers.workshop_studio import router as _workshop_studio_router  # noqa: E402
app.include_router(_workshop_studio_router)
from agents.core.routers.workshop_search import router as _workshop_search_router  # noqa: E402
app.include_router(_workshop_search_router)
from agents.core.routers.workshop_tasks import router as _workshop_tasks_router  # noqa: E402
app.include_router(_workshop_tasks_router)
from agents.core.routers.workshop_handoff import router as _workshop_handoff_router  # noqa: E402
app.include_router(_workshop_handoff_router)
from agents.core.routers.code_review import router as _code_review_router  # noqa: E402
app.include_router(_code_review_router)
from agents.core.routers.git_review import router as _git_review_router  # noqa: E402  (H186)
app.include_router(_git_review_router)
from agents.core.routers.projects import router as _projects_router  # noqa: E402  (H196)
app.include_router(_projects_router)
from agents.core.routers.research_reports import router as _research_reports_router  # noqa: E402
app.include_router(_research_reports_router)
from agents.core.routers.profile_bundles import router as _profile_bundles_router  # noqa: E402
app.include_router(_profile_bundles_router)
from agents.core.routers.environments import router as _environments_router  # noqa: E402

app.include_router(_environments_router)
from agents.core.routers.processes import router as _processes_router  # noqa: E402
app.include_router(_processes_router)
from agents.core.routers.terminal import router as _terminal_router  # noqa: E402
app.include_router(_terminal_router)
from agents.core.routers.migration import router as _migration_router  # noqa: E402
app.include_router(_migration_router)

# Nerva Workspace — the B2B pilot app (docs/business/WORKSPACE_PILOT_SPEC.md). Every
# /api/workspace route answers 404 workspace_disabled while NERVA_WORKSPACE is off and
# authenticates with its own session cookie (ws_user_guard / ws_admin_guard), never the
# hub tokens. Importing the domain routers registers their approval effects.
from agents.core.routers.workspace_admin import router as _workspace_admin_router  # noqa: E402
from agents.core.routers.workspace_approvals import router as _workspace_approvals_router  # noqa: E402
from agents.core.routers.workspace_auth import router as _workspace_auth_router  # noqa: E402
from agents.core.routers.workspace_chat import router as _workspace_chat_router  # noqa: E402
from agents.core.routers.workspace_documents import router as _workspace_documents_router  # noqa: E402
from agents.core.routers.workspace_workshop_publications import router as _workspace_workshop_publications_router  # noqa: E402
from agents.core.routers.workspace_reports import router as _workspace_reports_router  # noqa: E402

app.include_router(_workspace_auth_router)
app.include_router(_workspace_admin_router)
app.include_router(_workspace_documents_router)
app.include_router(_workspace_workshop_publications_router)
app.include_router(_workspace_chat_router)
app.include_router(_workspace_reports_router)
app.include_router(_workspace_approvals_router)
app.include_router(_workspace_ui.router)   # /workspace shell; after the assets mount


# /api/digest/run (+ DigestRunBody) and /api/schedule/parse extracted to routers/tools.py (CLN-3)


# /learning and /learning/promote (+ PromoteRequest) extracted to agents/core/routers/learning.py (CLN-3)


# ── Admin panel ──────────────────────────────────────────────────


ADMIN_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="ro">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1.0"/>
<title>NERVA · Admin</title>
<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">
<link rel="stylesheet" href="/static/fonts.css">
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/admin.css">
</head>
<body>
<div id="root"></div>
<script src="/static/i18n.js?v=2"></script>
<script>var _t = window._t || function(k){return k;};</script>
<script src="/static/react.production.min.js"></script>
<script src="/static/react-dom.production.min.js"></script>
<script src="/static/data.js?v=2"></script>
<script src="/static/components.js?v=2"></script>
<script src="/static/admin.js?v=2"></script>
</body>
</html>"""


@app.get("/admin", response_class=HTMLResponse)
async def admin_page():
    return HTMLResponse(
        content=ADMIN_HTML_TEMPLATE,
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


# ── Admin control surface ────────────────────────────────────────────────────
# All admin-guarded `/api/admin/*` routes — settings, env, audit, memory/clear,
# agents/stats, apm, prompts/* (H10.22 prompt VC), PUT /api/admin/agents/{id},
# llm/test, and /api/admin/stats (admin charts) — live in the admin router
# (CLN-3). EXCEPTIONS that stay out of it: `/api/admin/mcp*` (still inline below)
# and `/api/admin/widgets*` (the secrets router). The admin-only helpers `_svs`
# and `_SECRET_HINTS` moved into that router. The per-agent settings it writes are the
# setting `llm.agent_overrides` (H260), read here by `_get_agent_settings()`.


# ── Local model management (browse / switch) — H12.9 ─────────────
#
# Surfaces models available in the live local backends (LM Studio + Ollama,
# the same providers the HybridRouter talks to) so the HUD can browse them,
# see which is active, and switch with a single click — Jan.ai style.

async def _list_local_models() -> dict:
    """Return the shared configured/catalog/resident local-model inventory."""
    from agents.core.llm.local_model_inventory import get_local_model_inventory

    return await get_local_model_inventory()


# ── MCP (Model Context Protocol) admin endpoints ─────────────────













def _save_mcp_config():
    """Persist MCP servers configuration to settings DB."""
    from agents.core import safe_mode
    from agents.core.settings_db import put_category
    if safe_mode.enabled():
        # H275: in safe mode the manager holds none of the saved servers, so writing
        # its list back would erase them. The routes refuse first; this is the floor.
        logger.warning("Safe mode: the MCP server configuration is not rewritten")
        return
    config = orch.mcp.to_config()
    # H285: a saved server the load set switched off is not in the manager; it is kept
    # in the saved list exactly as it was, so switching it back on finds it again.
    live = {row.get("name") for row in config}
    config += [dict(row) for row in _MCP_HELD if row.get("name") not in live]
    return put_category("mcp", {"servers": config})  # H549: an install that was not written is undone


#: H285 — saved MCP servers the owner's load set switched off at boot: not registered,
#: written back unchanged by every save.
_MCP_HELD: list[dict] = []


def mcp_held_names() -> set[str]:
    return {str(row.get("name")) for row in _MCP_HELD}


def _load_mcp_config():
    """Load MCP servers configuration from settings DB."""
    from copy import deepcopy

    from agents.core.settings_db import get_category, put_category
    from agents.core import load_set, safe_mode
    from agents.core.mcp import declared_env

    manager = orch.mcp
    lists = load_set.declared("mcp")
    # Load-set edits are next-start settings. A command rereading saved server
    # definitions must retain this boot's policy, including for newly saved names.
    snapshot = {key: tuple(lists[key]) for key in ("disabled", "only")}
    manager.saved_reload_load_set = snapshot

    def commit_held(rows):
        if orch.mcp is not manager or manager.saved_reload_load_set is not snapshot:
            raise RuntimeError("manager_changed")
        _MCP_HELD[:] = deepcopy(rows)
        load_set.begin("mcp")
        for row in _MCP_HELD:
            load_set.note_skipped("mcp", str(row.get("name") or ""))
        present = {row["name"] for row in manager.to_config()} | {
            str(row.get("name") or "") for row in _MCP_HELD}
        load_set.finish("mcp", present, lists=snapshot)

    manager.saved_reload_commit_held = commit_held
    items = get_category("mcp")
    for item in items:
        if item["key"] == "servers":
            if safe_mode.enabled():
                # H275: none is registered; the saved configuration stays as it is. The
                # empty list a fresh settings DB seeds leaves nothing out.
                if item["value"]:
                    safe_mode.note("mcp_servers")
                    logger.warning("Safe mode: %d saved MCP servers not loaded", len(item["value"]))
                return
            # H502: a variable an entry declares in the clear is moved to the encrypted store
            # before any server is loaded, or its server says why it was not started.
            settled, undelivered = declared_env.settle(
                item["value"] if isinstance(item["value"], list) else [],
                save=lambda done: put_category("mcp", {"servers": done}),
                audit=getattr(orch, "intent_log", None))
            rows = [row for row in settled if isinstance(row, dict)]
            load_set.begin("mcp")
            kept = [row for row in rows if load_set.permits("mcp", str(row.get("name") or ""), lists=lists)]
            _MCP_HELD[:] = [row for row in rows if row not in kept]
            for row in _MCP_HELD:
                load_set.note_skipped("mcp", str(row.get("name") or ""))
            load_set.finish("mcp", {str(row.get("name") or "") for row in rows}, lists=lists)
            orch.mcp.load_from_config(kept)
            for name, why in undelivered.items():
                if name in orch.mcp.servers:
                    orch.mcp.servers[name].declared_why = why
            logger.info(f"Loaded {len(kept)} MCP servers from settings ({len(_MCP_HELD)} switched off)")
            return
    logger.info("No MCP servers configured in settings")


# ── Admin Charts endpoint → core/routers/admin.py (CLN-3) ──────────


# `GET /api/resilience` + `GET /api/cognition` (system/ops reads) live in the ops router (CLN-3).


# `/memory/stats` (HUD/SystemsPanel) lives in the memory_hud router (CLN-3).


# ── Memory + Knowledge-Graph surface ──────────────────────────────────────────
# All `/api/memory/*` (except the data-space routes below) and all `/api/kg/*`
# routes live in the memory_kg router (CLN-3). The `_kg()` + `_structured_recall()`
# helpers moved there with them (they were used only by those handlers).


# ── H10.26 Data Spaces (per-agent data scope) ─────────────────────
# The `/api/memory/profile` + `/api/memory/spaces...` routes live in the
# data_spaces router (CLN-3). The `_data_spaces` singleton + its accessor stay
# here (unblock B): tests monkeypatch `web._data_spaces`, and the router reads it
# back at request time via `web._get_data_spaces()`.

_data_spaces = None


def _get_data_spaces():
    global _data_spaces
    if _data_spaces is None:
        from agents.core.data_spaces import DataSpaces
        _data_spaces = DataSpaces()
    return _data_spaces


# ── END H10.26 Data Spaces ────────────────────────────────────────


# `/api/memory/recall` lives in the memory_kg router (CLN-3).


# ── Analytics / cost / traces / reflection surface ───────────────────────────
# All `/api/analytics/*`, `/api/cost`, `/api/traces/*` (H9.2 Trace Explorer) and
# `/api/reflection/*` routes live in the analytics router (CLN-3). Every handler
# reads its subsystem off the live orchestrator via get_orch(); none used a
# web-module global, so nothing stayed behind.


# ── H12.4 Wyoming protocol (local-voice interop) → core/routers/wyoming.py (CLN-3) ──
# ── END H12.4 Wyoming endpoints ───────────────────────────────────


# ── H12.2 Onboarding (drop folder → private chat with docs) → core/routers/onboarding.py (CLN-3) ──
# ── END H12.2 Onboarding endpoints ────────────────────────────────


# ── Extracted to core/routers/ (CLN-3): H10.8 webhooks · H16.2 a2a · H12.19 pairing ──
# ──   · H12.18 canvas · H15.1 browser · H12.7 capture (mounted near the cognition router). ──


# ── H16.3 Governed payments (mandate / cap / approval / audit) ─────

_payment_broker = None


def _get_payment_broker():
    global _payment_broker
    if _payment_broker is None:
        from agents.core.payments import PaymentBroker
        from agents.core.security.anchor import IntentLog
        from agents.core.kernel.binding import make_action_kernel
        # ORIZONT-24 K1 payment micro-wave: bind the same kernel.authorize the wave-1
        # brokers use (kill-switch · capabilities · policy · audit). None if the live
        # orchestrator/policy isn't reachable → kernel-less, unchanged behavior.
        # Default-off at runtime regardless (JARVIS_ACTION_KERNEL).
        orch_obj = globals().get("orch")
        budget_ledger = getattr(orch_obj, "budget_ledger", None)
        _payment_broker = PaymentBroker(
            audit=IntentLog(path=str(data_path("security/payments_intent.json"))),
            kernel=make_action_kernel(orch_obj, budget_ledger=budget_ledger),
            ledger=budget_ledger,
        )
    return _payment_broker


# Routes extracted to agents/core/routers/payments.py (CLN-3). The singleton +
# accessor above stay here (web owns it; tests patch web._payment_broker); the
# router resolves it at request time via sys.modules.
# ── END H16.3 Governed payments ───────────────────────────────────


# ── H10.5 MCP Server Mode (expose Jarvis agents as governed MCP tools) ─

def _mcp_agent_request_guard(
    agent_id: str, text: str, identity: object | None = None
) -> Optional[str]:
    """Govern hidden mutation paths inside an ``ask_*`` MCP call.

    MCP tools must expose their mutation surface explicitly. The orchestrator's
    command fast-path executes a parsed skill before normal agent routing, so
    allowing it here would create undeclared write tools behind a conversational
    descriptor. Local-model lifecycle intent is the one explicitly authorized
    conversational effect: only ``ask_jarvis`` with a transport-verified owner
    identity may reach it, after which the lifecycle executor still requires
    system-control permission, host contract, Action Kernel GRANT and durable
    audit preflight.
    """
    skills = getattr(orch, "skills", None)
    parser = getattr(skills, "parse_command", None)
    if not callable(parser):
        return "MCP agent request guard unavailable"
    if parser(text) is not None:
        return (
            "direct skill commands are not exposed over MCP; "
            "use an explicitly listed governed tool"
        )
    from agents.core.llm_control import detect_llm_control

    request = detect_llm_control(text)
    if request is not None and not request[0].endswith("status"):
        if agent_id != "jarvis":
            return "local model lifecycle control is available only through ask_jarvis"
        if not _mcp_agent_identity_check(identity):
            return "a valid MCP owner identity is required for local model lifecycle control"
    return None

def _build_mcp_server():
    """Build a JarvisMCPServer over the live orchestrator's agents."""
    from agents.core import agent_overrides
    from agents.core.mcp.server import JarvisMCPServer
    from agents.core.mcp.write_quota import shared_quota

    agents = {
        aid: f"{a.config.get('name', aid)} — {a.config.get('tier', '')} tier agent"
        for aid, a in orch.agents.items() if agent_overrides.is_on(orch, aid, "mcp")   # H260
    }

    async def _runner(agent_id: str, text: str) -> str:
        from agents.core.mcp.inbox_tools import transport_guest

        caller = transport_guest()
        if caller is not None:
            # H435: a client that is not the owner has a conversation of its own.
            from agents.core.session_access import outside_turn
            reply = await outside_turn(orch, text, channel="mcp", who=caller, agent_override=agent_id)
        else:
            reply = await orch.handle_input(text, channel="mcp", agent_override=agent_id)
        if not_answered(reply):
            raise RuntimeError(reply)          # the client reads a tool error, not an answer
        return reply

    allowed = _mcp_exposed_agents(agents)
    route_tools = _build_mcp_route_tools()
    mutating_route_tools = _build_mcp_mutating_route_tools()
    return JarvisMCPServer(
        _runner,
        agents,
        allowed_agents=allowed,
        lan_only=True,
        route_tools=route_tools,
        mutating_route_tools=mutating_route_tools,
        agent_request_guard=_mcp_agent_request_guard,
        inbox_tools=_build_mcp_inbox_tools(),
        # H558: built per request, so the quotas are the process-wide ones.
        write_quota=shared_quota("write"),
        ask_quota=shared_quota("ask"),
        refusals=_mcp_refusals(),
    )


def _mcp_exposed_agents(agents) -> list[str]:
    """H651 — the agents another program may ask. Unset: all but the strictly local ones,
    whose answers would otherwise go to a program that may hand them to a cloud model; the
    owner can name them. Anything but a list of ids offers nobody."""
    from agents.core.llm.hybrid_router import LOCAL_ONLY_AGENTS

    chosen = orch.get_setting("mcp.exposed_agents", None)
    if chosen is None:
        return [aid for aid in agents if aid not in LOCAL_ONLY_AGENTS]
    return [aid for aid in chosen if isinstance(aid, str)] if isinstance(chosen, list) else []


def _mcp_refusals():
    from agents.core.mcp.inbox_tools import HUB_REFUSALS, RefusalLog

    return RefusalLog(orch.audit if orch else None, HUB_REFUSALS)


def _build_mcp_inbox_tools():
    """G10 / H559 — the owner's conversations and approval cards over MCP.

    Offered with the read surface (``JARVIS_MCP_ROUTE_TOOLS``, default OFF); every tool
    still needs the transport's owner verdict. ``approval_respond`` is listed and callable
    only while the write surface is on too (``JARVIS_MCP_MUTATING_TOOLS``, forced off by
    the hardened profile), and answers through ``POST /autonomy/tasks/{id}/decision``'s
    own handler. See ``agents/core/mcp/inbox_tools.py``.
    """
    from agents.core.mcp.route_tools import mutating_tools_enabled, route_tools_enabled

    if not route_tools_enabled():
        return None
    from agents.core.app_state import get_orch
    from agents.core.mcp.inbox_tools import InboxTools, build_orch_backend

    return InboxTools(
        build_orch_backend(get_orch),
        writes_enabled=lambda: route_tools_enabled() and mutating_tools_enabled(),
        refusals=_mcp_refusals(),
    )


def _build_mcp_route_tools():
    """H22.9 (read-only) — bind allow-listed READ-ONLY routes for MCP exposure.

    Gated OFF by default via the ``JARVIS_MCP_ROUTE_TOOLS`` kill-switch: when the
    switch is off this returns ``[]`` and the MCP server exposes only the existing
    ``ask_<agent>`` tools (unchanged behaviour). When on, the curated read-only
    routes (``/status``, ``/api/memory/search``, ``/dashboard``) are bound to their
    in-process handlers — no loopback HTTP, no mutating routes (those are post-1.0).
    """
    from agents.core.mcp.route_tools import build_route_tools, route_tools_enabled

    if not route_tools_enabled():
        return []
    from agents.core.routers.codeintel import search_payload as codeintel_search
    from agents.core.routers.memory_kg import memory_search

    handlers = {
        "status": status,
        "memory_search": memory_search,
        "dashboard": dashboard,
        # 0.31 — plain-signature shared helper (no fastapi Query default) so the
        # in-process route-tool dispatch can reflect + call it cleanly.
        "codeintel_search": codeintel_search,
    }
    return build_route_tools(handlers)


def _build_mcp_mutating_route_tools():
    """H22.9 (mutating) — bind allow-listed WRITE routes for MCP exposure.

    DOUBLE-gated OFF by default: returns ``[]`` unless BOTH
    ``JARVIS_MCP_ROUTE_TOOLS`` AND ``JARVIS_MCP_MUTATING_TOOLS`` are on. When both
    are on, the curated mutating route(s) are bound to an in-process write adapter
    (NOT a loopback HTTP call) and every invocation is audited via ``orch.audit``.

    SECURITY: the in-process adapter has no ``Request``, so it cannot run
    ``Depends(user_guard)`` directly. Instead a per-identity gate
    (``_mcp_identity_check``) is threaded onto every mutating tool; it re-applies
    the SAME rule ``user_guard`` uses (``_user_credential_required`` /
    ``_user_credential_ok``). A mutating call without a valid identity is refused
    even with both kill-switches on. The transport (``mcp_server_rpc``) extracts
    the credential from the request headers and passes it to the server. Residual
    gap: a leaked token alone drives the write surface, and the unset-token posture
    trusts the in-process call unconditionally — see the caveat block in
    ``agents/core/mcp/route_tools.py``.
    """
    from agents.core.mcp.route_tools import build_mutating_route_tools

    async def _invoke_memory_remember(args: dict):
        """Same write as ``POST /api/memory/remember`` (sans Request body parse)."""
        from agents.core.learning.direct_memory import remember

        _, result = await remember(orch, args, origin="remember_mcp")
        return result

    invokers = {"memory_remember": _invoke_memory_remember}
    auditor = orch.audit if orch else None
    # MCP writes require the Action Kernel. Disabled/unavailable, DENY, and QUEUE
    # all fail closed after identity; only an explicit GRANT reaches the adapter.
    from agents.core.kernel.binding import make_action_kernel
    return build_mutating_route_tools(
        invokers, auditor=auditor, identity_check=_mcp_identity_check,
        kernel=make_action_kernel(orch),
    )


def _mcp_identity_check(token: Optional[str]) -> bool:
    """Per-identity gate for MCP mutating tools — the SAME rule as ``user_guard``.

    Reuses the HTTP guard's primitives so the rule is never forked:
      * If ``JARVIS_USER_TOKEN`` is UNSET → localhost-only dev posture: the HTTP
        guard trusts a localhost origin and needs no token, so the in-process MCP
        call (localhost-equivalent) is allowed with no credential. Dev unchanged.
      * If it is SET → require a credential that matches ``JARVIS_USER_TOKEN`` (or
        a matching ``JARVIS_ADMIN_TOKEN``, admin ⊇ user), exactly as the HTTP 401
        path checks it."""
    if not _user_credential_required():
        return True
    if not isinstance(token, str):
        return False                # nobody, or a program with a sign-in of its own: not that credential
    return _user_credential_ok(user_supplied=token, admin_supplied=token)


def _mcp_agent_identity_check(identity: object | None) -> bool:
    """Accept the owner, by credential or by a transport-verified OAuth identity.

    OAuth proof is represented by a non-string marker created only after the MCP
    resource server validates signature, audience, expiry and scope. Header text
    can therefore never imitate that proof. A caller the transport did not take for the
    owner (H651: a program with a token of its own, the user token) is refused first.
    """
    from agents.core.mcp.inbox_tools import transport_guest
    from agents.core.mcp.server import VerifiedMCPIdentity

    if transport_guest() is not None:
        return False
    if isinstance(identity, VerifiedMCPIdentity):
        return bool(identity.subject.strip())
    return _mcp_identity_check(identity if isinstance(identity, str) else None)




# ── H16.1 MCP OAuth 2.1 Resource Server (2025-11 spec) ────────────

_mcp_rs = None


def _get_mcp_rs():
    """Process-stable MCP resource server (HMAC key from settings, else the hub's kept one)."""
    global _mcp_rs
    if _mcp_rs is None:
        from agents.core.mcp.oauth import MCPResourceServer, issued_tokens, kept_signing_key
        secret = (orch.get_setting("mcp.oauth_secret", "") if orch else "") or kept_signing_key()
        _mcp_rs = MCPResourceServer(secret=secret or None, record=issued_tokens())
    return _mcp_rs










# ── END H10.5 MCP Server endpoints ────────────────────────────────


# H9.3b Dataset Regression routes extracted to agents/core/routers/eval.py (CLN-3).


# /api/workflows list/run/traces extracted to routers/workflows.py (CLN-3).


# ── H9.1 Visual Workflow Builder store (singleton stays in web.py) ─
# Lazy singleton WorkflowStore — created on first request so tests can
# inject a custom path before the module is fully imported.

_wf_store_instance = None  # lazily-created WorkflowStore (H9.1)


def _wf_store():
    """Return (and lazily create) the module-level WorkflowStore instance."""
    global _wf_store_instance
    if _wf_store_instance is None:
        from core.workflows.storage import WorkflowStore
        _wf_store_instance = WorkflowStore()
    return _wf_store_instance


# /api/workflows CRUD (create/update/delete) extracted to routers/workflows.py (CLN-3).


# `/memory/{agent_id}` (per-agent memory context) lives in the memory_hud router (CLN-3).


# /plugins and /plugins/{plugin_id}/toggle extracted to agents/core/routers/plugins.py (CLN-3)


# /learning/stats extracted to agents/core/routers/learning.py (CLN-3)


# /security/status route extracted to agents/core/routers/security_hud.py (CLN-3).


# /bench/stats route extracted to agents/core/routers/bench.py (CLN-3).


# /heartbeat/* routes extracted to agents/core/routers/heartbeat.py (CLN-3).


# ... /api/status extracted to routers/status.py (CLN-3)
