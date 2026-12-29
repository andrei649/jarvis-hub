"""Authenticated Nerva host for the adapted Hermes board consumers."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.websockets import WebSocketDisconnect

from agents.core.app_state import get_orch
from agents.core.commands import Principal
from agents.core.host_policy import connection_host_accepted
from agents.core.kanban import dashboard_api
from agents.core.kanban.chat_sources import BoardReference
from agents.core.kanban.cli import execute_command
from agents.core.kanban.cli_upstream.board_selection import selected_board
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.projects_cli import execute_command as execute_project_command
from agents.core.paths import data_path
from agents.core.security import socket_tickets
from agents.core.security.auth_audit import AUDIT_SURFACE_KEY

from ..web_helpers import MaskedRoute
from ._deps import admin_guard, issue_owner_ticket, owner_web_principal, refuse_upgrade

router = APIRouter(tags=["kanban"])
SOCKET, PROTOCOL = "kanban", "nerva-kanban"
logger = logging.getLogger("jarvis.kanban")


def _enabled():
    orch = get_orch()
    return orch is not None and orch.get_setting("llm.kanban", False) is True


def _owner_context(*, mutate: bool):
    if not _enabled():
        raise HTTPException(503, "Kanban is disabled (llm.kanban)")
    home = data_path("kanban")
    return KanbanContext(home, "owner", board=selected_board(home), can_mutate=mutate)


async def owner_scope():
    with kanban_scope(_owner_context(mutate=True)):
        yield


def reviewed_chat_sources(references):
    with kanban_scope(_owner_context(mutate=False)):
        return dashboard_api.verify_chat_sources(references)


http_router = APIRouter(prefix="/api/kanban", dependencies=[Depends(admin_guard), Depends(owner_scope)],
                        route_class=MaskedRoute)      # H495
http_router.include_router(dashboard_api.router)


class CommandBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    argv: list[str] = Field(max_length=128)

    @field_validator("argv")
    @classmethod
    def bounded_arguments(cls, argv):
        sizes = [len(arg.encode("utf-8")) for arg in argv]
        if any(size > 8192 for size in sizes) or sum(sizes) > 65536:
            raise ValueError("Kanban arguments exceed the size limit")
        return argv


@http_router.post("/command")
async def command(body: CommandBody):
    return await execute_command(get_orch(), body.argv, Principal(channel="web", admin=True))


@http_router.post("/projects/command")
async def project_command(body: CommandBody):
    return await execute_project_command(get_orch(), body.argv, Principal(channel="web", admin=True))


@http_router.post("/swarm")
def create_swarm(payload: dashboard_api.SwarmBody, board: str | None = None):
    return dashboard_api.create_swarm(payload, board)


@http_router.get("/swarm/{root}")
def get_swarm(root: str, board: str | None = None):
    return dashboard_api.get_swarm(root, board)


@http_router.get("/events")
def events_page(
    since: int | None = Query(None, ge=0, le=2**63 - 1), task_id: str | None = Query(None, max_length=200),
    assignee: str | None = Query(None, max_length=200), tenant: str | None = Query(None, max_length=200),
    kinds: str | None = Query(None, max_length=1000), board: str | None = Query(None, max_length=200),
):
    """The board's events after *since*, one page at a time, for the terminal; the socket below streams them."""
    return dashboard_api.events_page(since, task_id, assignee, tenant, kinds, board)


router.include_router(http_router)


class BoardNotePreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    references: list[BoardReference] = Field(min_length=1, max_length=8)


def _board_note_preview(references: list[BoardReference]):
    with kanban_scope(_owner_context(mutate=False)):
        return dashboard_api.preview_board_note(references)


@router.post("/api/kanban/board-note/preview", dependencies=[Depends(owner_web_principal)])
async def board_note_preview(body: BoardNotePreviewBody):
    from agents.core import context_refs

    if len({(ref.board, ref.task_id) for ref in body.references}) != len(body.references):
        raise HTTPException(422, "duplicate_board_reference")
    try:
        sizes = [len(ref.excerpt.encode("utf-8")) for ref in body.references]
    except UnicodeEncodeError as exc:
        raise HTTPException(422, "invalid_board_reference") from exc
    if max(sizes) > context_refs.MAX_REF_BYTES or sum(sizes) > context_refs.MAX_TOTAL_BYTES:
        raise HTTPException(413, "board_reference_attachment_limit")
    draft = await asyncio.to_thread(_board_note_preview, body.references)
    return JSONResponse(draft, headers={"Cache-Control": "no-store"})


def _upgrade_request(ws: WebSocket) -> tuple[Request, str | None]:
    """Apply HTTP host/auth policy to upgrades without URL credentials."""
    if set(ws.query_params) - {"board", "since"}:
        raise HTTPException(403, "unsupported event query")
    host = ws.headers.get("host", "")
    if not connection_host_accepted(ws):
        raise HTTPException(403, "host not allowed")
    scheme = "https" if ws.url.scheme == "wss" else "http"
    origin = ws.headers.get("origin")
    if origin is not None:
        try:
            actual, expected = urlsplit(origin), urlsplit(f"{scheme}://{host}")
            if (actual.scheme, actual.hostname, actual.port or (443 if actual.scheme == "https" else 80)) != (
                expected.scheme, expected.hostname, expected.port or (443 if scheme == "https" else 80)
            ) or actual.username is not None or actual.password is not None or actual.path not in {"", "/"} or actual.query or actual.fragment:
                raise ValueError
        except ValueError as exc:
            raise refuse_upgrade(ws, "origin", "origin not allowed") from exc
    try:
        headers = socket_tickets.owner_headers(ws, SOCKET, PROTOCOL)
    except socket_tickets.Refused as exc:
        raise refuse_upgrade(ws, exc.reason, "invalid event authentication") from exc
    scope = {**ws.scope, "type": "http", "method": "GET", "scheme": scheme, "headers": headers,
             AUDIT_SURFACE_KEY: "websocket"}
    return Request(scope), PROTOCOL if PROTOCOL in ws.scope.get("subprotocols", []) else None


# Apart from http_router: a ticket needs the owner, not an open board, and is not masked.
ticket_router = APIRouter(prefix="/api/kanban", dependencies=[Depends(admin_guard)])


@ticket_router.post("/events/ticket")
async def events_ticket(request: Request):
    """A ticket that opens ``/api/kanban/events`` once, within 30 seconds (H159)."""
    return issue_owner_ticket(request, SOCKET, PROTOCOL)


router.include_router(ticket_router)


@router.websocket("/api/kanban/events")
async def events(ws: WebSocket):
    tail = None
    try:
        request, protocol = _upgrade_request(ws)
        await admin_guard(request)
        if not _enabled():
            raise HTTPException(503, "Kanban is disabled")
        raw_cursor = ws.query_params.get("since")
        if raw_cursor is not None and (not raw_cursor.isascii() or not raw_cursor.isdecimal()
                                       or len(raw_cursor) > 19 or int(raw_cursor) > 2**63 - 1):
            raise HTTPException(400, "invalid event cursor")
        home = data_path("kanban")
        board = selected_board(home)
        with kanban_scope(KanbanContext(home, "owner", board=board, can_mutate=False)):
            if not dashboard_api.has_database(ws.query_params.get("board")):       # nothing was put on it yet
                with kanban_scope(KanbanContext(home, "owner", board=board, can_mutate=True)):
                    await asyncio.to_thread(dashboard_api.make_database, ws.query_params.get("board"))
            # Pass the raw board to the strict validator, not the donor's lenient helper.
            tail = dashboard_api._EventTail(ws.query_params.get("board"))
            cursor = int(raw_cursor) if raw_cursor is not None else await tail.latest()
            await ws.accept(subprotocol=protocol)
            while True:
                await admin_guard(request)
                if not _enabled():
                    raise HTTPException(503, "Kanban is disabled")
                cursor, batch = await tail.poll(cursor)
                if batch:
                    await ws.send_json({"events": batch, "cursor": cursor})
                try:
                    message = await asyncio.wait_for(ws.receive(), dashboard_api._EVENT_POLL_SECONDS)
                except TimeoutError:
                    continue
                if message["type"] == "websocket.disconnect":
                    break
    except (HTTPException, ValueError, PermissionError, UnicodeError):
        await ws.close(code=1008)
        return   # leave explicitly: nothing past a refused guard runs (H511)
    except sqlite3.Error as exc:
        logger.warning("the board's events cannot be read: %s", type(exc).__name__)
        await ws.close(code=1011)
        return
    except WebSocketDisconnect:
        pass
    finally:
        if tail is not None:
            await tail.shutdown()
