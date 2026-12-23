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

import sys
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from agents.core import own_messages
from agents.core.host_policy import direct_loopback


def _web():
    # Always present at request time (the app is running). Not an import edge.
    return sys.modules.get("agents.web")


async def user_guard(request: Request):
    admitted = await _web()._user_guard(request)
    # H064: read only when the route runs a turn that names no speaker of its own.
    own_messages.request_by_owner.set(lambda: _web()._web_principal(request).admin)
    return admitted


async def admin_guard(request: Request):
    return await _web()._admin_guard(request)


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
