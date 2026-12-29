"""Room satellites over the Wyoming protocol (H12.4, H534): whether the hub's port is open, and pairing."""

import asyncio

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StrictBool

from agents.core.app_state import get_orch
from agents.core.routers._deps import admin_guard
from agents.core.web_helpers import nocache_json, shown_json

router = APIRouter(tags=["wyoming"])


def _wyoming_listening(port: int) -> bool:
    """Is anything actually accepting Wyoming connections on this box right now?

    A real connect, not a flag: the setting alone would say yes while nothing listens. Loopback
    only and 0.2s, so the status endpoint stays cheap. Not asked while the hub's own port is open.
    """
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def _rooms(request: Request):
    """The hub's service for room satellites, or None before its start and in a bare app."""
    return getattr(request.app.state, "room_voice", None)


@router.get("/api/voice/wyoming")
async def wyoming_status(request: Request):
    """Whether room satellites can reach this hub.

    ``enabled`` (the setting), ``listening`` (a port is open) and ``state`` (why not) are separate:
    a switched-on setting is not an open port. It names no satellite and no address: it is an open read.
    """
    from agents.core.voice.room_voice import SAYS
    from agents.core.voice.wyoming import PROTOCOL_VERSION
    orch, rooms = get_orch(), _rooms(request)
    enabled = bool(orch and orch.get_setting("voice.wyoming_enabled", False))
    port = int(orch.get_setting("voice.wyoming_port", 10700)) if orch else 10700
    state = rooms.state if rooms is not None else "off"
    own = state == "listening"
    listening = own or await asyncio.to_thread(_wyoming_listening, port)
    return nocache_json({
        "protocol": "wyoming",
        "version": PROTOCOL_VERSION,
        "enabled": enabled,
        "listening": listening,
        "reachable": bool(enabled and own),
        "state": state,
        "note": "" if own else SAYS.get(state, SAYS["failed"]),
        "port": port,
        "role": "handle",  # transcript → reply-to-speak
    })


class PairBody(BaseModel):
    id: str = Field(..., max_length=40)
    room: str = Field(..., max_length=64)
    #: The satellite's own address: its key works from there only.
    address: str = Field(..., max_length=64)
    days: int = Field(365, ge=1, le=3650)
    #: Whether answers are said aloud in that room; without it they come as text.
    speaks: StrictBool = False


def _off():
    return nocache_json({"error": "Room satellites are not running in this hub. Its log says why."}, status_code=503)


@router.get("/api/voice/rooms", dependencies=[Depends(admin_guard)])
async def voice_rooms(request: Request):
    """The paired satellites, whether each is connected, and what became of its last answer."""
    rooms = _rooms(request)
    if rooms is None:
        return _off()
    return shown_json({"state": rooms.state, "says": rooms.says(), "satellites": rooms.satellites()})


@router.post("/api/voice/rooms", dependencies=[Depends(admin_guard)])
async def voice_rooms_pair(body: PairBody, request: Request):
    """Pair a satellite. The key in the answer is shown once and kept nowhere."""
    from agents.core.voice.room_voice import PairingRefused

    rooms = _rooms(request)
    if rooms is None:
        return _off()
    try:
        key = rooms.pair(satellite_id=body.id, room=body.room, peer=body.address, days=body.days, speaks=body.speaks)
    except PairingRefused as exc:
        return nocache_json({"error": str(exc)}, status_code=422)
    except OSError:
        return nocache_json({"error": "The pairing could not be written, so nothing was paired."}, status_code=500)
    await rooms.look()
    return nocache_json({"id": body.id, "key": key, "state": rooms.state, "says": rooms.says()})


@router.delete("/api/voice/rooms/{satellite_id}", dependencies=[Depends(admin_guard)])
async def voice_rooms_unpair(satellite_id: str, request: Request):
    """End a satellite's key, and its connection, now."""
    rooms = _rooms(request)
    if rooms is None:
        return _off()
    try:
        found = rooms.unpair(satellite_id)
    except OSError:
        return nocache_json({"error": "It is out now, but that could not be written: it is paired again after a "
                                      "restart of Nerva. Free some disk space and unpair it again."}, status_code=500)
    await rooms.look()
    return nocache_json({"ok": True}) if found else nocache_json({"error": "no such satellite"}, status_code=404)
