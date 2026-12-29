"""Lazy auth-guard dependencies for extracted routers (CLN-3).

The real guards live in `agents/web.py`. Router modules must NOT import web at
load time — importing web executes the app construction + `include_router(...)`
of these very routers, an import cycle. So these wrappers resolve the guard at
REQUEST time, and they look web up in `sys.modules` rather than `import`-ing it:
the guards only ever run while a request is in flight, by which point
`agents.web` is always loaded, and a `sys.modules` lookup is not a static import
edge — so this module stays a leaf and the routers↔web import cycle disappears
(CodeQL flagged the `from agents import web` form on every router import).
Routers get `get_orch` from `core.app_state` (same sys.modules pattern), so the
routers package has no static import back into `agents.web` at all.
"""

import logging
import sys
import time
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from agents.core import own_messages
from agents.core.autonomy.decision_reasons import note_client
from agents.core.host_policy import direct_loopback
from agents.core.security import socket_tickets
from agents.core.security.auth_audit import submit_auth_event

logger = logging.getLogger(__name__)


def _web():
    # Always present at request time (the app is running). Not an import edge.
    return sys.modules.get("agents.web")


#: The profile a write is meant for, as the page or the command that sends it showed it.
PROFILE_HEADER = "x-nerva-profile"
_READS = frozenset({"GET", "HEAD", "OPTIONS"})


#: H226: how a program that is no page names itself, for the record of who answered where.
CLIENT_HEADER = "x-nerva-client"


async def noted_client(request: Request) -> None:
    """For a route that does not go through the two guards below (the chat routes of ``web.py``)."""
    note_client(request.headers.get(CLIENT_HEADER))


async def user_guard(request: Request):
    note_client(request.headers.get(CLIENT_HEADER))
    admitted = await _web()._user_guard(request)
    same_profile(request)
    # H064: read only when the route runs a turn that names no speaker of its own.
    own_messages.request_by_owner.set(lambda: _web()._web_principal(request).admin)
    await _conversation_saved(request)
    return admitted


async def admin_guard(request: Request):
    note_client(request.headers.get(CLIENT_HEADER))
    await _web()._admin_guard(request)
    same_profile(request)
    await _conversation_saved(request)


async def _conversation_saved(request: Request) -> None:
    """H426: a request about one conversation reads and changes it as the last reply left it,
    also while the disk is slow: it waits a moment for that conversation's own saves. In the
    guards, after them, so that it holds for every guarded route that names a conversation."""
    from agents.core.memory import persist_lane, persistence
    from agents.core.validation import is_valid_session_id

    session_id = (getattr(request, "path_params", None) or {}).get("session_id")
    if is_valid_session_id(session_id):
        await persist_lane.LANE.settled(persistence.lane_key(session_id), 2.0)


def same_profile(request: Request) -> None:
    """H203: refuse a write that names another profile than the one this hub runs, e.g. when a
    different profile took over the port of an open page. In the guards, so that it holds for
    every guarded route, and after them, so that only an authorized caller learns the name."""
    named = request.headers.get(PROFILE_HEADER)
    if named is not None and request.method not in _READS:
        _refuse_other_profile(request, named)


def _running_profile(request: Request) -> str | None:
    return getattr(request.app.state, "runtime_profile", (None, None))[0]


def profile_was_shown(request: Request) -> bool:
    """Whether the page or command behind this request named the profile this hub runs."""
    named = request.headers.get(PROFILE_HEADER)
    return named is not None and named == _running_profile(request)


def _refuse_other_profile(request: Request, named: str) -> None:
    running = _running_profile(request)
    if named != running:
        raise HTTPException(status_code=409, detail=f"this hub runs profile {running or 'unknown'}, not the one that "
                                                    "was shown. Reload the page, or run the command again. "
                                                    "Nothing was changed")


def edited_profile(request: Request, profile: Annotated[str | None, Query(max_length=64)] = None) -> None:
    """The same check for a client that names the profile as ``?profile=`` on a settings route."""
    if profile is not None:
        _refuse_other_profile(request, profile)


def audit_client(request) -> str:
    """The address an authentication row names: what a listed proxy vouches for, else the
    socket peer (``agents.web._client_ip``)."""
    resolve = getattr(_web(), "_client_ip", None)
    if callable(resolve):
        return resolve(request)
    return request.client.host if request.client else ""


def origin_host(request) -> str:
    """The caller's address as the localhost rule sees it (``agents.web._real_client_host``):
    ``""`` when forwarding headers come from a proxy the owner did not list."""
    resolve = getattr(_web(), "_real_client_host", None)
    return resolve(request) if callable(resolve) else ""


def audit_door(request, surface: str, *, ok: bool, supplied: bool = True, tier: str = "service",
               reason: str = "") -> None:
    """The row of a door that judges a secret of its own: a webhook, a peer hub, a widget (H512).

    A program repeats one stale secret for days, so its refusals are one row a minute for each
    address, with their number; its admissions are one row a minute like a page's."""
    submit_auth_event("auth_success" if ok else "auth_failure", tier=tier,
                      reason=reason or ("credential" if ok else "invalid" if supplied else "missing"),
                      client=audit_client(request), surface=surface, merge=not ok)


def audit_capability(request, broker, token: str) -> None:
    """The row of a capability token this hub did not mint, or whose time is over (H512). A live
    one that lacks the grant is a right secret: the refusal is the kernel's, not an
    authentication."""
    known = broker.get(token)
    if known is None or time.time() >= known["expires_at"]:
        audit_door(request, "capability", ok=False, supplied=bool(token))


def presented_capability(request) -> str:
    """The ``x-capability-token`` a caller names for one act, ``""`` for none (the kernel helper
    then mints its own). The Action Kernel compares it, so a wrong one is audited when that is on."""
    from agents.core.app_state import get_orch
    from agents.core.kernel import kernel_enabled

    token = request.headers.get("x-capability-token", "") if request is not None else ""
    broker = getattr(get_orch(), "capabilities", None)
    if token and broker is not None and kernel_enabled():
        try:
            audit_capability(request, broker, token)
        except Exception:  # noqa: BLE001 - the kernel decides the act, with or without the row
            logger.debug("capability check not audited", exc_info=True)
    return token


_ADMIN_GUARDS = frozenset({"admin_guard", "_admin_guard"})
_USER_GUARDS = frozenset({"user_guard", "_user_guard"})


@lru_cache(maxsize=4)
def _route_tiers(app, _count: int) -> list:
    """``(methods, path pattern, "admin"|"user"|"")`` for each HTTP route, in serving order."""
    try:
        from fastapi.routing import _iter_routes_with_context  # included routers stay wrapped
        routes = [context or route for route, context in _iter_routes_with_context(app.routes)]
    except ImportError:
        routes = list(app.routes)
    out = []
    for route in routes:
        methods, pattern = getattr(route, "methods", None), getattr(route, "path_regex", None)
        if not methods or pattern is None:
            continue
        names, todo = set(), [getattr(route, "dependant", None)]
        while todo:
            node = todo.pop()
            names.add(getattr(getattr(node, "call", None), "__name__", ""))
            todo.extend(getattr(node, "dependencies", None) or ())
        out.append((methods, pattern, "admin" if names & _ADMIN_GUARDS
                    else "user" if names & _USER_GUARDS else ""))
    return out


def route_tier(app, request) -> str:
    """The tier of the hub guard on the route a request is for, ``""`` when it has none. Read
    from the route table for a request that is refused before routing; for the audit only."""
    try:
        path, root = request.scope["path"], (request.scope.get("root_path") or "").rstrip("/")
        path = path[len(root):] if root and path.startswith(root + "/") else path
        for methods, pattern, tier in _route_tiers(app, len(app.routes)):
            if request.method in methods and pattern.match(path):
                return tier
    except Exception:  # noqa: BLE001 - the table is fastapi's own; the refusal stands without it
        logger.debug("route table unavailable to the auth audit", exc_info=True)
    return ""


def refuse_upgrade(ws, reason: str, detail: str) -> HTTPException:
    """The refusal of a WebSocket upgrade before its guard runs, recorded in the audit."""
    submit_auth_event("auth_failure", tier="admin", reason=reason,
                      client=audit_client(ws), surface="websocket")
    return HTTPException(403, detail)


def issue_owner_ticket(request: Request, socket: str, protocol: str) -> JSONResponse:
    """The answer of a ticket route of an owner's WebSocket (H159), after the owner guard."""
    ticket = socket_tickets.issue(socket, "owner", request.scope.get("headers", ()))
    if ticket is None:
        return JSONResponse({"error": "ticket_unavailable"}, status_code=429,
                            headers={"Cache-Control": "no-store", "Retry-After": "5"})
    return JSONResponse({"ticket": ticket, "expires_in": socket_tickets.TICKET_SECONDS, "protocol": protocol},
                        headers={"Cache-Control": "no-store"})


def refused_to_guests(detail: str) -> JSONResponse | None:
    """H435: the 403 of a page whose answer is the owner's own words, for a caller who is kept
    apart from the owner; None for everybody else. *detail* says what the page holds."""
    from agents.core.session_access import kept_apart

    if not kept_apart():
        return None
    return JSONResponse({"ok": False, "error": "owner_required", "detail": detail}, status_code=403,
                        headers={"Cache-Control": "no-store"})


def direct_local_owner(request: Request) -> bool:
    """A local reader must reach the hub directly and hold the web owner's authority."""
    if not direct_loopback(request):
        return False
    host = request.url.hostname
    if not host or (host not in {"127.0.0.1", "::1", "localhost"}
                    and host != getattr(request.app.state, "profile_host", None)):
        return False
    origin = f"{request.url.scheme}://{request.url.netloc}"
    return (
        request.headers.get("origin", origin) == origin
        and request.headers.get("sec-fetch-site") != "cross-site"
        and _web()._web_principal(request).admin is True
    )


async def owner_web_principal(request: Request,
                              _owner: Annotated[None, Depends(admin_guard)]):
    """Resolve the same owner predicate and principal as the web chat door."""
    principal = _web()._web_principal(request)
    if not principal.admin or principal.channel != "web":
        raise HTTPException(status_code=403, detail="owner required")
    return principal
