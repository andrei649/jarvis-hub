"""The chat wire's two doors: a ticket over HTTP, then the socket it opens (H177)."""
from fastapi import APIRouter, Depends, Request, WebSocket
from fastapi.responses import JSONResponse

from .. import chat_wire
from ..security import socket_tickets
from ._deps import user_guard

router = APIRouter(tags=["chat"])


@router.post("/chat/wire/ticket", dependencies=[Depends(user_guard)])
async def wire_ticket(request: Request):
    """A ticket that opens ``/chat/wire`` once, within 30 seconds, as this caller."""
    ticket = chat_wire.issue_ticket(request)
    if ticket is None:
        return JSONResponse({"error": "ticket_unavailable"}, status_code=429,
                            headers={"Cache-Control": "no-store", "Retry-After": "5"})
    return JSONResponse({"ticket": ticket, "expires_in": socket_tickets.TICKET_SECONDS, "protocol": chat_wire.PROTOCOL},
                        headers={"Cache-Control": "no-store"})


@router.websocket("/chat/wire")
async def wire(ws: WebSocket):
    """JSON-RPC both ways for one chat client; ``docs/chat-wire.md`` is the protocol."""
    await chat_wire.serve(ws)
