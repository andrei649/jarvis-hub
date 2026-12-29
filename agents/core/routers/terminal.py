"""The owner's terminals in the app (H138, H185). None of these routes starts a program.

  GET    /api/terminal/sessions               the open terminals, and whether one can be opened here
  POST   /api/terminal/sessions               open one in a folder
  POST   /api/terminal/sessions/{id}/lines    submit a line: it is asked for as a card, or answered (cd, clear)
  POST   /api/terminal/sessions/{id}/stop     end the program that runs in it, with all it started
  DELETE /api/terminal/sessions/{id}          close it; ``running`` = stop | leave for a program that still runs
  POST   /api/terminal/ticket                 a ticket that opens the socket below once
  WS     /api/terminal/sessions/{id}/ws       what it shows from place ``since`` on; typing, Ctrl+C and size come back

The yes to a line is given where every other is (``POST /autonomy/tasks/{id}/decision``).

Frames of the socket. Hub: ``state``, ``output`` (``text``, ``from``, ``next``, ``missed``), ``tail`` (the line that
has no end yet, whole each time; an ``output`` takes it back), ``refused``. Page: ``resize``, ``input``, ``interrupt``. It closes with 1008 when the
sign-in does not hold (any more), 4404 when the terminal is not open (any more) and 4409 when another page took it.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket
from pydantic import BaseModel, ConfigDict, Field
from starlette.websockets import WebSocketDisconnect

from agents.core.app_state import get_orch
from agents.core.environments import terminal_sessions
from agents.core.environments.processes import MAX_MINUTES
from agents.core.environments.terminal_sessions import Session, TerminalRefused, Terminals
from agents.core.host_policy import connection_host_accepted
from agents.core.routers._deps import admin_guard, issue_owner_ticket, refuse_upgrade
from agents.core.security import socket_tickets
from agents.core.security.auth_audit import AUDIT_SURFACE_KEY
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["terminal"])
http_router = APIRouter(prefix="/api/terminal", dependencies=[Depends(admin_guard)])
SOCKET, PROTOCOL = "terminal", "nerva-terminal"
GONE, TAKEN = 4404, 4409
#: How often the page is looked after when nothing comes, how long output is gathered, how often the sign-in is asked again.
_LOOK_SECONDS, _GATHER_SECONDS, _GUARD_SECONDS = 0.3, 0.02, 1.0
_MAX_FRAME = 20_000


def _held() -> Terminals:
    return terminal_sessions.of(get_orch())


def _refusal(refused: TerminalRefused):
    status = {"terminal_unknown": 404, "terminal_unavailable": 503}.get(refused.reason, 409)
    return nocache_json({"ok": False, "reason": refused.reason, "detail": str(refused)}, status_code=status)


class OpenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cwd: str | None = Field(None, max_length=1024)
    cols: int = Field(80, ge=1, le=10_000)
    rows: int = Field(24, ge=1, le=10_000)


class LineBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line: str = Field(max_length=16_000)
    typed_input: bool = False
    minutes: int = Field(terminal_sessions.MINUTES, ge=1, le=MAX_MINUTES)


@http_router.get("/sessions")
async def list_terminals():
    try:
        held = _held()
        return nocache_json({"sessions": [session.view() for session in held.list()], "available": not held.unavailable(),
                             "why": held.unavailable(), "folders": held.roots(), "most_at_once": terminal_sessions.MAX_SESSIONS})
    except TerminalRefused as refused:
        return nocache_json({"sessions": [], "available": False, "why": str(refused), "folders": [],
                             "most_at_once": terminal_sessions.MAX_SESSIONS})


@http_router.post("/sessions")
async def open_terminal(body: OpenBody):
    try:
        return nocache_json(_held().open(body.cwd, body.cols, body.rows).view(), status_code=201)
    except TerminalRefused as refused:
        return _refusal(refused)


@http_router.post("/sessions/{session_id}/lines")
async def submit_line(session_id: str, body: LineBody):
    """202 with the request that waits for its yes; 200 for a line that starts nothing."""
    try:
        session = _held().get(session_id)
        await _held().submit(session, body.line, typed=body.typed_input, minutes=body.minutes)
    except TerminalRefused as refused:
        return _refusal(refused)
    return nocache_json(session.view(), status_code=202 if session.line else 200)


@http_router.post("/sessions/{session_id}/stop")
async def stop_program(session_id: str):
    try:
        session = _held().get(session_id)
        await _held().stop(session)
    except TerminalRefused as refused:
        return _refusal(refused)
    return nocache_json(session.view())


@http_router.delete("/sessions/{session_id}")
async def close_terminal(session_id: str, running: Literal["", "stop", "leave"] = ""):
    try:
        await _held().close(_held().get(session_id), running)
    except TerminalRefused as refused:
        return _refusal(refused)
    return nocache_json({"ok": True})


@http_router.post("/ticket")
async def terminal_ticket(request: Request):
    """A ticket that opens a terminal's socket once, within 30 seconds (H159)."""
    return issue_owner_ticket(request, SOCKET, PROTOCOL)


router.include_router(http_router)


# ── the socket ───────────────────────────────────────────────────────────────

def _upgrade_request(ws: WebSocket) -> tuple[Request, str | None]:
    """The upgrade as the owner's guard reads a request: the host and origin rules of HTTP, no sign-in in the address."""
    if set(ws.query_params) - {"since"}:
        raise HTTPException(403, "unsupported terminal query")
    if not connection_host_accepted(ws):
        raise HTTPException(403, "host not allowed")
    scheme, host = "https" if ws.url.scheme == "wss" else "http", ws.headers.get("host", "")
    origin = ws.headers.get("origin")
    if origin is not None:
        try:
            came, here = urlsplit(origin), urlsplit(f"{scheme}://{host}")
            usual = {"https": 443, "http": 80}
            same = (came.scheme, came.hostname, came.port or usual.get(came.scheme)) == (here.scheme, here.hostname, here.port or usual[scheme])
        except ValueError:
            same = False
        if not same or came.netloc.rpartition("@")[1] or came.path not in {"", "/"} or came.query or came.fragment:
            raise refuse_upgrade(ws, "origin", "origin not allowed")
    try:
        headers = socket_tickets.owner_headers(ws, SOCKET, PROTOCOL)
    except socket_tickets.Refused as exc:
        raise refuse_upgrade(ws, exc.reason, "invalid terminal sign-in") from exc
    scope = {**ws.scope, "type": "http", "method": "GET", "scheme": scheme, "headers": headers, AUDIT_SURFACE_KEY: "websocket"}
    return Request(scope), PROTOCOL if PROTOCOL in ws.scope.get("subprotocols", []) else None


class _Closed(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


async def _show(ws: WebSocket, held: Terminals, session: Session, page: object, since: int, request: Request) -> None:
    """Send what the terminal shows from *since* on, until another page holds it or it is closed."""
    changed, state, tail, asked = session.hold(page), None, "", 0.0
    while True:
        if time.monotonic() - asked >= _GUARD_SECONDS:
            await admin_guard(request)
            asked = time.monotonic()
        if session.page is not page:
            raise _Closed(TAKEN)
        changed.clear()
        held.look(session)
        found = session.read(since)
        if found["text"] or found["missed"]:
            await ws.send_json({"type": "output", **found})
            tail = ""                                # the page drops the open line: this may have ended it
        since = found["next"]
        more = bool(session.read(since)["text"])
        unfinished = "" if more else await asyncio.to_thread(session.unfinished)
        if unfinished != tail and not more:
            await ws.send_json({"type": "tail", "text": unfinished})
            tail = unfinished
        # After what it wrote, so a page that sees "idle" has seen the end.
        if not more and (now := session.view()) != state:
            await ws.send_json({"type": "state", **now})
            state = now
        if session.closed:
            raise _Closed(GONE)
        if not more:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(changed.wait(), _LOOK_SECONDS)
                await asyncio.sleep(_GATHER_SECONDS)


async def _hear(ws: WebSocket, held: Terminals, session: Session, page: object, request: Request) -> None:
    """Do what the page asks for, as long as it holds the terminal. The sign-in is asked again before each."""
    while True:
        message = await ws.receive()
        if message["type"] == "websocket.disconnect":
            return
        await admin_guard(request)
        if session.page is not page:
            raise _Closed(TAKEN)
        try:
            frame = json.loads(message.get("text") or "") if len(message.get("text") or "") <= _MAX_FRAME else None
            kind = frame.get("type") if isinstance(frame, dict) else None
            if kind == "resize" and type(frame.get("cols")) is int and type(frame.get("rows")) is int:
                session.resize(frame["cols"], frame["rows"])
            elif kind == "input" and isinstance(frame.get("text"), str):
                held.type(session, frame["text"])
            elif kind == "interrupt":
                await held.interrupt(session)
            else:
                raise TerminalRefused("bad_frame", "The hub did not understand what the page sent.")
        except ValueError:
            await ws.send_json({"type": "refused", "reason": "bad_frame", "detail": "The hub did not understand what the page sent."})
        except TerminalRefused as refused:
            await ws.send_json({"type": "refused", "reason": refused.reason, "detail": str(refused)})


@router.websocket("/api/terminal/sessions/{session_id}/ws")
async def terminal_socket(ws: WebSocket, session_id: str):
    page, session, held, jobs, code = object(), None, None, [], None
    try:
        request, protocol = _upgrade_request(ws)
        await admin_guard(request)
        place = ws.query_params.get("since", "0")
        if not place.isascii() or not place.isdecimal() or len(place) > 15:
            raise HTTPException(400, "invalid place")
        try:
            held = _held()
        except TerminalRefused as refused:
            raise HTTPException(503, str(refused)) from refused
        await ws.accept(subprotocol=protocol)
        try:
            session = held.get(session_id)
        except TerminalRefused:
            raise _Closed(GONE) from None
        jobs = [asyncio.create_task(_show(ws, held, session, page, int(place), request)),
                asyncio.create_task(_hear(ws, held, session, page, request))]
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        for job in done:
            job.result()
    except HTTPException:
        code = 1008
        return                                          # nothing past a refused guard runs (H511)
    except _Closed as closed:
        code = closed.code
    except (WebSocketDisconnect, RuntimeError):         # the page went away, also while something was sent
        pass
    finally:
        if session is not None:
            held.leave(session, page)
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.wait(jobs)
        if code is not None:
            with contextlib.suppress(RuntimeError):
                await ws.close(code=code)


__all__ = ["router"]
