"""One WebSocket for a chat client: JSON-RPC both ways, heartbeat, replay after a drop.

The wire adds no authority and no second way to run anything. A socket is opened with a
ticket that works once and stands for the credentials it was requested with; every method
below is then carried out by calling the hub's own HTTP route in-process, so the guards,
the rate limit, the approval queue and the owner checks are the ones that route has.

Turns live in ``chat_reconnect``, not here: a socket that dies takes nothing with it. The
client opens another one, names the last event it handled and receives the next.
``docs/chat-wire.md`` is the protocol; :data:`METHODS` and :data:`TURN_EVENTS` are its
vocabulary, and a test holds the page and the hub's stream to them.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import HTTPException
from starlette.requests import Request
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from . import chat_reconnect

PROTOCOL = "nerva.chat.v1"
TICKET_PROTOCOL = "nerva-ticket."
TICKET_SECONDS = 30
HEARTBEAT_SECONDS = 2.0
#: A client that answered no heartbeat for this long is gone, whatever TCP still says.
SILENCE_SECONDS = 10.0
MAX_WIRES = 32
#: One caller's share, so a guest cannot take every place from the owner.
MAX_WIRES_EACH = 16
MAX_FRAME_BYTES = 1024 * 1024
MAX_REPLY_BYTES = 4 * 1024 * 1024
_MAX_TICKETS = 256
_MAX_TICKETS_EACH = 16
_MAX_CALLS = 16
#: What a ticket keeps from the request that asked for it. The browser's session cookie is
#: not kept: the socket has to bring its own, so such a ticket is no use to anyone else.
#: The profile the page showed goes along, so a command that edits settings is checked as over HTTP.
_CALLER_HEADERS = (b"x-admin-token", b"x-user-token", b"x-csrf-token", b"x-nerva-profile")
_NOT_FORWARDED = frozenset({b"connection", b"upgrade", b"content-length", b"content-type", b"accept",
                            b"last-event-id", b"transfer-encoding", *_CALLER_HEADERS})

#: ``turn.event`` carries one of these, exactly as ``POST /chat/stream`` sends it.
TURN_EVENTS = ("start", "token", "tool", "outcome_progress", "clarify", "end", "session_replaced",
               # Only after a drop: the reply from its start, and a question no longer open.
               "replay", "clarify_closed")

_TURN = re.compile(r"[0-9a-f]{32}")
_KEY = re.compile(r"[0-9a-f]{64}")
_SESSION = re.compile(r"[A-Za-z0-9_-]{1,128}")


class WireError(Exception):
    """A request the wire itself refuses; *code* is the JSON-RPC error code."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


# ── tickets ──────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class _Ticket:
    actor: str
    headers: tuple[tuple[bytes, bytes], ...]
    expires: float


_tickets: dict[bytes, _Ticket] = {}
_tickets_lock = threading.Lock()


def _digest(ticket: str) -> bytes:
    return hashlib.sha256(ticket.encode("ascii", "replace")).digest()


def issue_ticket(request: Request) -> str | None:
    """A ticket for the caller of *request*, or None when it names no one or too many wait."""
    from .routers.chat_pending import http_actor

    actor = http_actor(request)
    if not actor:
        return None
    ticket = secrets.token_hex(32)
    now = time.monotonic()
    kept = tuple((name, value) for name, value in request.scope.get("headers", ()) if name in _CALLER_HEADERS)
    with _tickets_lock:
        for key in [key for key, row in _tickets.items() if row.expires <= now]:
            del _tickets[key]
        own = [key for key, row in _tickets.items() if row.actor == actor]
        for key in own[:max(0, len(own) - _MAX_TICKETS_EACH + 1)]:   # the oldest makes way for its own successor
            del _tickets[key]
        if len(_tickets) >= _MAX_TICKETS:
            return None
        _tickets[_digest(ticket)] = _Ticket(actor, kept, now + TICKET_SECONDS)
    return ticket


def _spend_ticket(ticket: str) -> _Ticket | None:
    """The ticket's row, removed whether or not the socket is then admitted."""
    with _tickets_lock:
        row = _tickets.pop(_digest(ticket), None)
    return row if row is not None and row.expires > time.monotonic() else None


# ── the methods ──────────────────────────────────────────────────────────────────

def _named(params: dict, name: str, pattern: re.Pattern[str]) -> str:
    value = params.get(name)
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise WireError(-32602, f"invalid {name}")
    return value


def _cursor(params: dict, name: str) -> int:
    value = params.get(name)
    if type(value) is not int or not 0 <= value < 2**53:
        raise WireError(-32602, f"invalid {name}")
    return value


def _session_id(params: dict) -> str:
    return _named(params, "session_id", _SESSION)


def _only(params: dict, *names: str) -> None:
    extra = set(params) - set(names)
    if extra:
        raise WireError(-32602, "unknown parameter")


def _turn_headers(params: dict) -> dict[str, str]:
    return {"x-nerva-turn-id": _named(params, "turn", _TURN), "x-nerva-reconnect": _named(params, "key", _KEY)}


@dataclass(frozen=True)
class _Call:
    method: str
    path: str
    body: Any = None
    headers: dict[str, str] | None = None
    query: str = ""


def _start(params: dict) -> _Call:
    _only(params, "turn", "key", "request", "save_partial")
    keep = params.get("save_partial")           # H678: without it the hub decides, as over HTTP
    if (not isinstance(params.get("request"), dict)
            or not ("save_partial" not in params or isinstance(keep, bool) or keep == "auto")):
        raise WireError(-32602, "invalid request")
    headers = _turn_headers(params)
    if keep is not None:
        headers["x-nerva-save-partial"] = "auto" if keep == "auto" else "1" if keep else "0"
    if keep is True:
        headers["x-nerva-save-tool-outcomes"] = "1"
    return _Call("POST", "/chat/stream", params["request"], headers)


def _attach(params: dict) -> _Call:
    _only(params, "turn", "key", "after")
    return _Call("POST", "/chat/stream/resume", headers={
        **_turn_headers(params), "last-event-id": str(_cursor(params, "after")), "x-nerva-replay": "1"})


def _take(params: dict) -> _Call:
    _only(params, "turn", "key", "session_id", "session_instance", "take")
    return _Call("POST", "/chat/stream/attach", {
        "session_id": params.get("session_id"), "expected_session_instance": params.get("session_instance"),
        "take": params.get("take", False)}, _turn_headers(params))


def _turns(params: dict) -> _Call:
    _only(params, "session_id")
    return _Call("GET", "/chat/stream/live", query=urlencode({"session_id": _session_id(params)}))


def _discard(params: dict) -> _Call:
    _only(params, "turn", "key")
    return _Call("POST", "/chat/stream/discard", headers=_turn_headers(params))


def _stop(params: dict) -> _Call:
    _only(params, "turn", "hold")
    if not isinstance(params.get("hold", False), bool):
        raise WireError(-32602, "invalid hold")
    return _Call("POST", "/chat/interrupt", {"turn_id": _named(params, "turn", _TURN), "hold": params.get("hold", False)})


def _steer(params: dict) -> _Call:
    _only(params, "turn", "message")
    return _Call("POST", "/chat/steer", {"turn_id": _named(params, "turn", _TURN), "message": params.get("message")})


def _questions(params: dict) -> _Call:
    _only(params, "session_id")
    session = params.get("session_id")
    if session is not None and not isinstance(session, str):
        raise WireError(-32602, "invalid session_id")
    return _Call("GET", "/chat/pending", query=urlencode({"session_id": session}) if session else "")


def _answer(params: dict) -> _Call:
    prompt = _named(params, "id", _TURN)
    return _Call("POST", f"/chat/pending/{prompt}/answer", {k: v for k, v in params.items() if k != "id"})


def _sessions(params: dict) -> _Call:
    _only(params, "archived")
    if not isinstance(params.get("archived", False), bool):
        raise WireError(-32602, "invalid archived")
    return _Call("GET", "/sessions", query="archived=true" if params.get("archived") else "")


def _session(params: dict) -> _Call:
    _only(params, "session_id")
    return _Call("GET", f"/sessions/{quote(_session_id(params), safe='')}/view")


#: method -> (the HTTP route it stands for, whether it opens a stream of ``turn.event``).
METHODS: dict[str, tuple[Callable[[dict], _Call], bool]] = {
    "turn.start": (_start, True),
    "turn.attach": (_attach, True),
    "turn.list": (_turns, False),
    "turn.take": (_take, True),
    "turn.discard": (_discard, False),
    "turn.stop": (_stop, False),
    "turn.steer": (_steer, False),
    "question.list": (_questions, False),
    "question.answer": (_answer, False),
    "session.list": (_sessions, False),
    "session.view": (_session, False),
}


# ── one open socket ──────────────────────────────────────────────────────────────

class Wire:
    def __init__(self, ws: WebSocket, request: Request, actor: str):
        self.ws = ws
        self.request = request
        self.actor = actor
        self.lock = asyncio.Lock()
        self.calls: set[asyncio.Task] = set()
        self.keys: dict[str, str] = {}   # turn -> its private key, for turn.ack
        self.heard = time.monotonic()

    async def send(self, **message) -> None:
        async with self.lock:
            await self.ws.send_text(json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False))

    def admitted(self) -> bool:
        """The credentials still hold and still name the caller the ticket was made for."""
        from .routers.chat_pending import http_actor

        return http_actor(self.request) == self.actor

    async def heartbeat(self) -> None:
        beat = 0
        while time.monotonic() - self.heard <= SILENCE_SECONDS and self.admitted():
            beat += 1
            async with asyncio.timeout(SILENCE_SECONDS):
                await self.send(method="wire.ping", params={"n": beat})
            await asyncio.sleep(HEARTBEAT_SECONDS)

    async def receive(self) -> None:
        while True:
            raw = await self.ws.receive_text()
            self.heard = time.monotonic()
            if len(raw) > MAX_FRAME_BYTES or len(raw.encode("utf-8", "replace")) > MAX_FRAME_BYTES:
                raise WireError(-32600, "frame too large")
            await self.handle(raw)

    async def run(self) -> int:
        """Serve the socket until either side ends it; the close code to leave with."""
        await self.send(method="wire.ready", params={
            "protocol": PROTOCOL, "heartbeat_seconds": HEARTBEAT_SECONDS, "silence_seconds": SILENCE_SECONDS,
            "replay_seconds": chat_reconnect.grace(), "methods": sorted(METHODS), "turn_events": list(TURN_EVENTS)})
        sides = [asyncio.create_task(self.receive(), name="chat-wire-receive"),
                 asyncio.create_task(self.heartbeat(), name="chat-wire-heartbeat")]
        try:
            await asyncio.wait(sides, return_when=asyncio.FIRST_COMPLETED)
            if not self.admitted():
                return 1008
            return 1009 if sides[0].done() and isinstance(sides[0].exception(), WireError) else 1001
        finally:
            tasks = [*sides, *self.calls]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def handle(self, raw: str) -> None:
        try:
            frame = json.loads(raw)
        except (ValueError, RecursionError):
            await self.send(id=None, error={"code": -32700, "message": "not JSON"})
            return
        rid = frame.get("id") if isinstance(frame, dict) else None
        if type(rid) not in (int, str, type(None)) or (isinstance(rid, str) and len(rid) > 128):
            rid = None
        try:
            if not isinstance(frame, dict) or frame.get("jsonrpc") != "2.0" or not isinstance(frame.get("method"), str):
                raise WireError(-32600, "not a JSON-RPC 2.0 request")
            params = frame.get("params", {})
            if not isinstance(params, dict):
                raise WireError(-32602, "params must be an object")
            if frame["method"] == "wire.pong":
                return
            if frame["method"] == "turn.ack":
                self.ack(params)
                return
            if frame["method"] not in METHODS:
                raise WireError(-32601, "unknown method")
            if rid is None:
                raise WireError(-32600, "this method needs an id")
            if len(self.calls) >= _MAX_CALLS:
                raise WireError(-32000, "too many calls at once")
            build, streams = METHODS[frame["method"]]
            call = build(params)
        except WireError as exc:
            await self.send(id=rid, error={"code": exc.code, "message": str(exc)})
            return
        if streams:
            self.keys[params["turn"]] = params["key"]
            while len(self.keys) > 4 * _MAX_CALLS:
                del self.keys[next(iter(self.keys))]
        task = asyncio.create_task(self.dispatch(rid, call, params["turn"] if streams else None),
                                   name="chat-wire-call")
        self.calls.add(task)
        task.add_done_callback(self.calls.discard)

    def ack(self, params: dict) -> None:
        with contextlib.suppress(WireError):   # a notification has no reply to refuse in
            turn, seq = _named(params, "turn", _TURN), _cursor(params, "seq")
            if turn in self.keys:
                headers = {"x-nerva-turn-id": turn, "x-nerva-reconnect": self.keys[turn]}
                chat_reconnect.confirm(Request(self.scope(_Call("POST", "/chat/stream", headers=headers))), seq)

    def scope(self, call: _Call) -> dict[str, Any]:
        """The HTTP request *call* stands for, from the same peer with the same credentials."""
        base = self.request.scope
        headers = [(name, value) for name, value in base["headers"]
                   if name in _CALLER_HEADERS or not (name in _NOT_FORWARDED or name.startswith((
                       b"sec-websocket-", b"x-nerva-")))]
        headers += [(name.encode(), value.encode()) for name, value in (call.headers or {}).items()]
        headers += [(b"accept", b"application/json, text/event-stream")]
        if call.method == "POST":
            headers.append((b"content-type", b"application/json"))
        # A fresh scope: the router's own keys (route, path_params, root path) must not leak in.
        return {**{k: base[k] for k in ("asgi", "http_version", "scheme", "server", "client", "app") if k in base},
                "state": dict(base.get("state") or {}), "type": "http", "method": call.method,
                "path": call.path, "raw_path": call.path.encode(),
                "query_string": call.query.encode(), "root_path": "", "headers": headers,
                chat_reconnect.WIRE_SCOPE: True}

    async def dispatch(self, rid, call: _Call, turn: str | None) -> None:
        body = b"" if call.method == "GET" else json.dumps(call.body if call.body is not None else {}).encode()
        sent_body = False
        status, headers, buffer, following, unkept = 0, {}, b"", False, 0

        async def receive():
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.Event().wait()   # the socket's end cancels this whole task

        async def send(message):
            nonlocal status, headers, buffer, following, unkept
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in message.get("headers", ())}
                following = turn is not None and status == 200
                if following:
                    # No room, or a chat nothing durable names: the turn runs and ends with this socket.
                    kept = headers.get("x-nerva-reconnect") == "1"
                    unkept = 0 if kept else 1
                    await self.send(id=rid, result={
                        "turn": turn, "replay_seconds": chat_reconnect.grace() if kept else 0,
                        "run": chat_reconnect.RUN})
                return
            if message["type"] != "http.response.body":
                return
            buffer += message.get("body", b"")
            if following:
                while b"\n\n" in buffer:
                    block, buffer = buffer.split(b"\n\n", 1)
                    if unkept and block.startswith(b"data: "):
                        block, unkept = b"id: %d\n%s" % (unkept, block), unkept + 1
                    await self.forward(turn, block)
            elif len(buffer) > MAX_REPLY_BYTES:
                raise ValueError("reply too large for the wire")

        scope = self.scope(call)
        try:
            await scope["app"](scope, receive, send)
        except (asyncio.CancelledError, WebSocketDisconnect):
            raise
        except Exception:
            if self.ws.application_state is not WebSocketState.CONNECTED:
                return
            if not following:
                await self.send(id=rid, error={"code": -32603, "message": "the hub could not answer this"})
                return
        if following:
            # Not the reply's own `end` event: only that this socket gets no more of the turn.
            await self.send(method="turn.detached", params={"turn": turn})
            return
        await self.reply(rid, status, headers, buffer, streams=turn is not None)

    async def forward(self, turn: str, block: bytes) -> None:
        seq, _, data = block.partition(b"\n")
        if seq.startswith(b"id: ") and data.startswith(b"data: "):
            # The event is spliced in as the stream wrote it: nothing is read or rebuilt here.
            head = json.dumps({"turn": turn, "seq": int(seq[4:])})[:-1]
            async with self.lock:
                await self.ws.send_text('{"jsonrpc": "2.0", "method": "turn.event", "params": '
                                        + head + ', "event": ' + data[6:].decode() + "}}")

    async def reply(self, rid, status: int, headers: dict, raw: bytes, *, streams: bool) -> None:
        try:
            value = json.loads(raw) if raw else None
        except ValueError:
            value = None
        if 200 <= status < 300 and not streams:
            await self.send(id=rid, result=value)
            return
        data: dict[str, Any] = {"status": status, "body": value}
        if "retry-after" in headers:
            data["retry_after"] = headers["retry-after"]
        await self.send(id=rid, error={"code": -32000, "message": "refused by the hub", "data": data})


# ── the door ─────────────────────────────────────────────────────────────────────

_open_wires: list[str] = []   # the caller behind each open socket


def _refuse(ws, reason: str = "", *, supplied: bool = True) -> HTTPException:
    """The refusal of an upgrade, with its row in the sign-in audit (H512)."""
    from .routers._deps import audit_door

    audit_door(ws, "websocket", ok=False, tier="user", supplied=supplied, reason=reason)
    return HTTPException(403, "refused")


async def _ticketed_request(ws: WebSocket) -> tuple[Request, str]:
    """The upgrade as the HTTP request it stands for, once its ticket has been spent."""
    from .host_policy import connection_host_accepted
    from .routers._deps import user_guard
    from .routers.chat_pending import http_actor
    from .security.auth_audit import AUDIT_SURFACE_KEY
    from .security.browser_session import same_origin

    if not connection_host_accepted(ws):
        raise HTTPException(403, "refused")
    if not same_origin(ws):
        raise _refuse(ws, "origin")
    if ws.query_params:
        raise _refuse(ws, "malformed")
    protocols = ws.scope.get("subprotocols", [])
    offered = [p[len(TICKET_PROTOCOL):] for p in protocols if p.startswith(TICKET_PROTOCOL)]
    row = _spend_ticket(offered[0]) if len(offered) == 1 and PROTOCOL in protocols else None
    if row is None:
        raise _refuse(ws, supplied=bool(offered))
    headers = [(name, value) for name, value in ws.scope.get("headers", ())
               if name not in _CALLER_HEADERS and name != b"sec-websocket-protocol"]
    scheme = "https" if ws.url.scheme == "wss" else "http"
    request = Request({**ws.scope, "type": "http", "method": "GET", "scheme": scheme,
                       "headers": [*headers, *row.headers], AUDIT_SURFACE_KEY: "websocket"})
    await user_guard(request)
    if http_actor(request) != row.actor:
        raise _refuse(ws)
    return request, row.actor


async def serve(ws: WebSocket) -> None:
    try:
        request, actor = await _ticketed_request(ws)
        if len(_open_wires) >= MAX_WIRES or _open_wires.count(actor) >= MAX_WIRES_EACH:
            raise HTTPException(403, "refused")
    except (HTTPException, ValueError):
        await ws.close(code=1008)
        return
    _open_wires.append(actor)
    try:
        await ws.accept(subprotocol=PROTOCOL)
        wire = Wire(ws, request, actor)
        code = await wire.run()
        if ws.client_state is WebSocketState.CONNECTED and ws.application_state is WebSocketState.CONNECTED:
            with contextlib.suppress(Exception):   # the peer may already be gone
                await ws.close(code=code)
    except WebSocketDisconnect:
        pass
    finally:
        _open_wires.remove(actor)
