"""Desktop gateways: save, test, choose and use other Nerva hubs (H175). Owner only.

The browser never holds a gateway's access key and never talks to it: a window opened on a
gateway keeps loading this hub's own page and sends its reads and writes to
``/api/gateways/{id}/hub/...``, where this hub adds the key and passes them on. What the far
hub may do stays its own decision: its guards, approvals and limits judge every request.
"""
from __future__ import annotations

import re
from contextlib import asynccontextmanager
from urllib.parse import unquote

import anyio
import anyio.to_thread
from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from agents.core import hub_gateway_link as links
from agents.core.app_state import get_orch
from agents.core.hub_gateways import LOCAL_ID, GatewayError, registry
from agents.core.routers._deps import admin_guard
from agents.core.security.browser_session import same_origin
from agents.core.web_helpers import nocache_json

#: Names the failure of a gateway request to the page, so it can tell this hub's answer about
#: the wire from an answer of the far hub.
STATE_HEADER = "X-Nerva-Gateway"


def _refusal(exc: GatewayError):
    response = nocache_json({"error": exc.code, "message": exc.message}, status_code=exc.status)
    response.headers[STATE_HEADER] = exc.code
    return response


class _OwnerRoute(APIRoute):
    """Gateway refusals become answers, and a body that does not validate is never echoed
    (it may hold an access key)."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def guarded(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                return _refusal(GatewayError("invalid_gateway", "Those gateway details are not valid."))
            except GatewayError as exc:
                if exc.code == "page_stays_there" and "text/html" in request.headers.get("accept", ""):
                    return PlainTextResponse(exc.message, exc.status)   # a link, read by a person
                return _refusal(exc)

        return guarded


async def _own_page(request: Request) -> None:
    """A loopback hub trusts a direct local caller, so a page on another site must not be able
    to spend this hub's saved keys through the owner's browser."""
    if not same_origin(request):
        raise GatewayError("other_site", "Open the gateway from Nerva's own page.", 403)


@asynccontextmanager
async def _lifespan(_app):
    yield
    await links.close_all()   # no SSH forward outlives the hub


router = APIRouter(route_class=_OwnerRoute, lifespan=_lifespan,
                   dependencies=[Depends(admin_guard), Depends(_own_page)])


class HeaderBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr = Field(max_length=64)
    value: StrictStr | None = Field(None, max_length=4096)


class SshBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: StrictStr = Field(max_length=255)
    user: StrictStr = Field(max_length=64)
    port: StrictInt = 22
    hub_port: StrictInt = 8080
    identity_file: StrictStr = Field("", max_length=1024)
    host_key: StrictStr = Field("", max_length=9000)


class GatewayBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: StrictStr = Field(max_length=16)
    label: StrictStr = Field(max_length=200)
    url: StrictStr | None = Field(None, max_length=2048)
    ssh: SshBody | None = None
    token: StrictStr | None = Field(None, max_length=4096)
    headers: list[HeaderBody] | None = Field(None, max_length=32)


class GatewayEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: StrictInt
    label: StrictStr | None = Field(None, max_length=200)
    url: StrictStr | None = Field(None, max_length=2048)
    ssh: SshBody | None = None
    #: Absent keeps the saved key (unless the address changes); "" removes it.
    token: StrictStr | None = Field(None, max_length=4096)
    headers: list[HeaderBody] | None = Field(None, max_length=32)


class LaunchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    launch_mode: StrictStr = Field(max_length=16)


async def _do(function, *args):
    return await anyio.to_thread.run_sync(function, *args)


async def _may_issue(request: Request, label: str) -> None:
    """Saving a gateway hands this hub authority over another one: never while this hub is
    stopped, and by the same Action Kernel decision as issuing a capability when the kernel is
    on. Both come on top of the owner guard."""
    from agents.core.routers.security import _admin_kernel_denial

    if await _do(links.stopped):
        raise links.stop_refusal()
    denied = _admin_kernel_denial(
        get_orch(), "admin.capability_issue", "admin:capability_issue",
        {"caps": [f"gateway:{label[:60]}"]}, request.headers.get("x-capability-token", ""))
    if denied is not None:
        raise GatewayError("kernel_denied", "This hub's safety controls refuse new access now.", 403)


def _own_address(request: Request, body: BaseModel) -> None:
    """A gateway that points at this very hub would send its own windows round in a circle."""
    server = request.scope.get("server") or ("", 0)
    url = getattr(body, "url", None) or ""
    if re.fullmatch(rf"http://(localhost|127\.0\.0\.1|\[::1\]):{server[1]}(/.*)?", url.strip().lower()):
        raise GatewayError("this_hub", "That is this hub, which is always in the list.", 409)


@router.get("/api/gateways")
async def gateways_list():
    """Saved gateways, the primary one and the launch mode. No access key, no header value."""
    return nocache_json(await _do(registry().listing))


@router.get("/api/gateways/launch")
async def gateways_launch():
    """The gateway a new desktop window opens on; ``null`` for this hub."""
    return nocache_json({"gateway": await _do(registry().launch_target)})


@router.put("/api/gateways/launch")
async def gateways_launch_mode(body: LaunchBody):
    """Open new windows on the primary gateway, or on the last one used."""
    await _do(registry().set_launch_mode, body.launch_mode)
    return nocache_json(await _do(registry().listing))


@router.post("/api/gateways")
async def gateways_add(body: GatewayBody, request: Request):
    """Save a gateway. Nothing is contacted: it stays untested until the owner tests it."""
    _own_address(request, body)
    await _may_issue(request, body.label)
    return nocache_json({"gateway": await _do(registry().create, body.model_dump())}, status_code=201)


@router.put("/api/gateways/{gateway_id}")
async def gateways_edit(gateway_id: str, body: GatewayEdit, request: Request):
    """Change a gateway. A changed address, key or header ends its live connections."""
    _own_address(request, body)
    await _may_issue(request, body.label or gateway_id)
    entry, changed = await _do(registry().update, gateway_id, body.model_dump(exclude_none=True))
    if changed:
        await links.close(gateway_id)
    return nocache_json({"gateway": entry})


@router.delete("/api/gateways/{gateway_id}")
async def gateways_remove(gateway_id: str):
    """Forget a gateway and its access key, and end its live connections, also while this hub is stopped."""
    await _do(registry().remove, gateway_id)
    await links.close(gateway_id)
    return nocache_json(await _do(registry().listing))


@router.post("/api/gateways/{gateway_id}/test")
async def gateways_test(gateway_id: str):
    """Reach the hub, then sign in to it. The result is kept and lets it become primary."""
    if gateway_id == LOCAL_ID:
        # This request crossed both steps itself: it was answered, and as the owner.
        return nocache_json({"ok": True, "legs": [
            {"name": "reach", "ok": True, "code": "ok", "message": "The hub answers."},
            {"name": "sign_in", "ok": True, "code": "ok",
             "message": "The hub accepts you as its owner."}]})
    entry = await _do(registry().get, gateway_id)
    try:
        entry, *access = await _do(registry().connection, gateway_id)
        legs = await links.probe(entry, *access)
    except GatewayError as exc:
        if exc.code in links.CUT_SHORT:
            raise
        legs = [{"name": "reach", "ok": False, "code": exc.code, "message": exc.message}]
    row = await _do(registry().record_test, gateway_id, entry["revision"], legs)
    return nocache_json({"ok": row["tested"], "legs": legs, "gateway": row})


@router.post("/api/gateways/{gateway_id}/primary")
async def gateways_primary(gateway_id: str):
    """Make a gateway primary; refused unless it just passed its test."""
    await _do(registry().set_primary, gateway_id)
    return nocache_json(await _do(registry().listing))


@router.post("/api/gateways/{gateway_id}/use")
async def gateways_use(gateway_id: str):
    """The owner opens a window on this gateway (``local``: back to this hub)."""
    return nocache_json({"gateway": await _do(registry().use, gateway_id)})


# ── passing a window's requests on ───────────────────────────────────

#: Never passed on: this hub's own credentials and cookies, who is calling and from where
#: (the far hub sees this hub), and hop-by-hop fields.
_KEPT_HERE = frozenset({
    "host", "connection", "keep-alive", "proxy-connection", "te", "trailer", "transfer-encoding",
    "upgrade", "expect", "cookie", "authorization", "origin", "referer", "accept-encoding",
    "x-admin-token", "x-user-token", "x-csrf-token", "x-capability-token", "forwarded",
    "x-real-ip", "x-nerva-profile-run",
})
_ANSWER_HEADERS = frozenset({
    "content-type", "content-length", "content-encoding", "content-disposition", "content-range",
    "accept-ranges", "etag", "last-modified", "cache-control", "retry-after",
})
#: This page's own origin must never run what another hub sends.
_ACTIVE_TYPES = re.compile(r"(java|ecma|live|type)script|/css|x-shockwave|wasm", re.I)
#: The far hub's own pages and its gateway list are not reachable through this one.
_NOT_PASSED = re.compile(r"(?:v1|v2|os|map|mission-control|static|workspace|docs|widget)?(?:/|$)"
                         r"|api/(?:gateways|auth)(?:/|$)", re.I)


def _far_target(request: Request, gateway_id: str) -> str:
    """The path and query to send, byte for byte as the page wrote them (an id may hold %2F)."""
    raw = (request.scope.get("raw_path") or request.url.path.encode()).decode("ascii", "replace")
    _, found, tail = raw.partition(f"/api/gateways/{gateway_id}/hub/")
    decoded = unquote(tail)
    if not found or "\\" in decoded or any(ord(c) < 32 for c in decoded) \
            or any(part in (".", "..") for part in decoded.split("/")):
        raise GatewayError("invalid_path", "That path cannot be opened through a gateway.", 400)
    if _NOT_PASSED.match(decoded):
        raise GatewayError("page_stays_there",
                           "This page opens only at that hub's own address.", 409)
    query = request.scope.get("query_string", b"").decode("ascii", "replace")
    return f"/{tail}" + (f"?{query}" if query else "")


class _Relay(StreamingResponse):
    """Streams the far hub's answer and always lets go of it, also when the page left first."""

    def __init__(self, reply: links.Reply, headers: dict[str, str]) -> None:
        super().__init__(reply.body(), status_code=reply.status, headers=headers)
        self._reply = reply

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self._reply.close()


async def _relay(gateway_id: str, request: Request):
    target = _far_target(request, gateway_id)
    link = await links.link_for(registry(), gateway_id)
    headers = {name: value for name, value in request.headers.items()
               if name not in _KEPT_HERE and not name.startswith(("sec-", "x-forwarded-", "proxy-"))}
    has_body = "content-length" in request.headers or "transfer-encoding" in request.headers
    reply = await link.open(request.method, target, headers=headers,
                            content=request.stream() if has_body else None)
    if reply.status == 401 or 300 <= reply.status < 400 and reply.status != 304:
        # A 401 here would make the page ask for *this* hub's key and send it on.
        await reply.close()
        raise GatewayError(*(("access_refused", "That hub no longer accepts the saved access key.")
                             if reply.status == 401 else
                             ("gateway_redirects", "That hub answers with a redirect.")), 502)
    answer = {name: value for name, value in reply.headers.items()
              if name in _ANSWER_HEADERS or name.startswith("x-nerva-") and name != STATE_HEADER.lower()}
    if _ACTIVE_TYPES.search(answer.get("content-type", "")):
        answer["content-type"] = "application/octet-stream"
    answer.setdefault("cache-control", "no-store")
    answer[STATE_HEADER] = "ok"
    answer["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    return _Relay(reply, answer)


@router.get("/api/gateways/{gateway_id}/hub/{path:path}")
async def gateway_read(gateway_id: str, path: str, request: Request):
    """Pass a window's read to its gateway."""
    return await _relay(gateway_id, request)


@router.post("/api/gateways/{gateway_id}/hub/{path:path}")
async def gateway_write(gateway_id: str, path: str, request: Request):
    """Pass a window's request to its gateway, which judges it like its own owner's."""
    return await _relay(gateway_id, request)


@router.put("/api/gateways/{gateway_id}/hub/{path:path}")
async def gateway_replace(gateway_id: str, path: str, request: Request):
    """Pass a window's replacement to its gateway."""
    return await _relay(gateway_id, request)


@router.patch("/api/gateways/{gateway_id}/hub/{path:path}")
async def gateway_change(gateway_id: str, path: str, request: Request):
    """Pass a window's partial change to its gateway."""
    return await _relay(gateway_id, request)


@router.delete("/api/gateways/{gateway_id}/hub/{path:path}")
async def gateway_delete(gateway_id: str, path: str, request: Request):
    """Pass a window's removal to its gateway."""
    return await _relay(gateway_id, request)
