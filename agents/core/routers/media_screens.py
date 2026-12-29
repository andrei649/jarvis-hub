"""Screens (H535): the page a TV or a tablet opens, what that page asks, and the owner's list.

The four routes below ``/api/media/screen`` take no hub sign-in. Each asks for a secret of its own: a
code that works once, the key that code was exchanged for, or the ticket of one clip. See
``agents/core/media_screens.py``.
"""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from agents.core import media_screens
from agents.core.routers._deps import admin_guard, audit_door, user_guard
from agents.core.routers.media_director import (
    _configured_url_allowlist,
    _disabled_body,
    _enabled,
    get_director,
)
from agents.core.web_helpers import nocache_json, shown_json

router = APIRouter(tags=["media"])

_PAGE = Path(__file__).resolve().parents[2] / "web" / "screen.html"
_DOOR = "media_screen"
_OFF = ("Screens are off in this Nerva. Its .env needs NERVA_MEDIA_DIRECTOR=1 and browser_tab in "
        "NERVA_MEDIA_DRIVERS, and Nerva has to be started again.")


def _on() -> bool:
    return _enabled() and media_screens.SCREEN_KIND in get_director().driver_kinds


def _refused(error: str, status: int) -> JSONResponse:
    return nocache_json({"error": error}, status_code=status)


# ── the page on the device ───────────────────────────────────────────────────


def page_policy(html: str, sites: list[str]) -> str:
    """The page's Content-Security-Policy: its own script by digest, this hub, and media from the
    sites the owner allows (``NERVA_MEDIA_URL_ALLOWLIST``)."""
    scripts = " ".join(
        f"'sha256-{base64.b64encode(hashlib.sha256(found.encode('utf-8')).digest()).decode()}'"
        for found in re.findall(r"<script>(.*?)</script>", html, re.S))
    media = " ".join(["'self'", *(f"{scheme}://{prefix}{site}" for site in sites
                                  for scheme in ("https", "http") for prefix in ("", "*."))])
    return (f"default-src 'none'; script-src {scripts}; style-src 'unsafe-inline'; connect-src 'self'; "
            f"img-src {media}; media-src {media} data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


@router.get("/screen")
async def screen_page() -> Response:
    """The page to open on the device that should show and play. It holds nothing of the owner's."""
    html = _PAGE.read_bytes().decode("utf-8")
    return Response(html, media_type="text/html; charset=utf-8", headers={
        "Content-Security-Policy": page_policy(html, _configured_url_allowlist()), "Cache-Control": "no-store"})


class PairBody(BaseModel):
    code: str = Field(..., max_length=32)


class ReportBody(BaseModel):
    page: str = Field(..., min_length=8, max_length=64)
    seq: int = Field(..., ge=0, lt=2**53)
    state: Literal["loading", "playing", "paused", "finished", "error", "idle"]
    src: str = Field("", max_length=2100)
    position: float = Field(0.0, ge=0, le=10_000_000, allow_inf_nan=False)
    limit: float | None = Field(None, ge=0, le=86_400, allow_inf_nan=False)
    error: str = Field("", max_length=40)


def _caller(request: Request) -> str:
    """The screen whose key came with the request; else it is refused."""
    if not _on():
        raise media_screens.ScreenRefused("screens_off")
    key = request.headers.get(media_screens.KEY_HEADER, "")
    device_id = media_screens.hub().by_key(key)
    if device_id is None:                     # a right key gets no row: this comes every two seconds
        audit_door(request, _DOOR, ok=False, supplied=bool(key))
        raise media_screens.ScreenRefused("screen_not_paired")
    return device_id


def _turned_away(refused: media_screens.ScreenRefused) -> JSONResponse:
    if refused.reason == "screens_off":
        return _refused(_OFF, 404)
    return _refused(refused.reason, 409 if refused.reason == "screen_taken_over" else 401)


@router.post("/api/media/screen/pair")
async def screen_pair(body: PairBody, request: Request):
    """Exchange the code the owner sees for this page's key, once."""
    if not _on():
        return _refused(_OFF, 404)
    paired = media_screens.hub().pair(body.code)
    audit_door(request, _DOOR, ok=paired is not None, supplied=bool(body.code))
    if paired is None:
        return _refused("This code is wrong or its ten minutes are over. Ask Nerva for a new one.", 403)
    device = get_director().registry.get(paired[0])
    return nocache_json({"key": paired[1], "name": device.name if device is not None else ""})


@router.get("/api/media/screen/next")
async def screen_next(request: Request, page: str = Query(..., min_length=8, max_length=64),
                      have: int = Query(0, ge=0, lt=2**53)):
    """What this screen should show, as soon as it is not number *have*; null after a while."""
    try:
        return nocache_json({"command": await media_screens.hub().ask(_caller(request), page, have)})
    except media_screens.ScreenRefused as refused:
        return _turned_away(refused)


@router.post("/api/media/screen/status")
async def screen_status(body: ReportBody, request: Request):
    """What the page's own player does now."""
    try:
        wanted = media_screens.hub().hear(_caller(request), body.page, body.model_dump(exclude={"page"}))
    except media_screens.ScreenRefused as refused:
        return _turned_away(refused)
    return nocache_json({"seq": wanted})


@router.get("/api/media/screen/clip/{ticket}")
async def screen_clip(ticket: str, request: Request):
    """The file of the command that the ticket was made for, in parts when the player asks for parts."""
    from agents.core.media_director import MediaError, _validated_local

    value = media_screens.hub().clip(ticket) if _on() else None
    kind = media_screens.media_type(value) if value else None
    if kind is None:
        audit_door(request, _DOOR, ok=False)
        return _refused("no such clip", 404)
    try:
        path = _validated_local(value, get_director().local_roots)
    except (MediaError, OSError):
        return _refused("no such clip", 404)
    return FileResponse(path, media_type=kind[1], headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'", "Cross-Origin-Resource-Policy": "same-origin"})


# ── the owner's side ─────────────────────────────────────────────────────────


class ScreenBody(BaseModel):
    #: A screen that is on the list already gets a new code; without it a new one is made.
    id: str = Field("", max_length=64)
    name: str = Field("", max_length=120)
    room: str = Field("", max_length=64)


@router.get("/api/media/screens", dependencies=[Depends(user_guard)])
async def screens_list():
    """Each screen, whether its page is open, and what it does now; never what plays."""
    if not _enabled():
        return nocache_json(_disabled_body())
    if not _on():
        return nocache_json({"enabled": False, "hint": _OFF})
    paired = media_screens.hub().rows()
    return shown_json({"enabled": True, "screens": [
        {"id": row["id"], "name": row["name"], "room": row["room"], "paired": row["id"] in paired,
         **paired.get(row["id"], {"connected": False, "state": "unreachable"})}
        for row in get_director().registry.list() if row["kind"] == media_screens.SCREEN_KIND]})


@router.post("/api/media/screens", dependencies=[Depends(admin_guard)])
async def screens_code(body: ScreenBody):
    """Add a screen, or pair one again: answers the code to type on the device."""
    from agents.core.media_director import MODES, MediaDevice, MediaError

    if not _on():
        return _refused(_OFF, 409)
    registry = get_director().registry
    device = registry.get(body.id) if body.id else None
    if body.id and (device is None or device.kind != media_screens.SCREEN_KIND):
        return _refused("no such screen", 404)
    if device is None:
        slug = re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-")[:40] or "screen"
        taken = {row["id"] for row in registry.list()}
        name = next(one for one in (slug, *(f"{slug}-{n}" for n in range(2, 1000))) if one not in taken)
        try:
            device = registry.register(MediaDevice(
                id=name, name=body.name.strip(), kind=media_screens.SCREEN_KIND, room=body.room.strip(),
                supports=tuple(sorted(MODES))))
        except MediaError as exc:
            return _refused(exc.reason, 422)
    code, seconds = media_screens.hub().new_code(device.id)
    return nocache_json({"id": device.id, "name": device.name, "code": code, "seconds": int(seconds)})


@router.delete("/api/media/screens/{device_id}", dependencies=[Depends(admin_guard)])
async def screens_forget(device_id: str):
    """End the page's key: the screen goes dark. The device stays on the list."""
    if not _on():
        return _refused(_OFF, 409)
    if not media_screens.hub().forget(device_id):
        return _refused("this screen is not paired", 404)
    return nocache_json({"ok": True})
