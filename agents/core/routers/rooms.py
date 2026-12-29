"""Chat Channels / Rooms endpoints (H10.20 + H657 failover/fencing) — extracted from web.py."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from agents.core import room_discussion, room_follow, room_turns
from agents.core import room_discussion_state as talk
from agents.core.app_state import get_orch
from agents.core.autonomy import mode as approval_mode
from agents.core.rooms import RoomAuthorityError
from agents.core.routers._component import require_component
from agents.core.routers._deps import admin_guard, user_guard
from agents.core.session_access import kept_apart, may_see, signature
from agents.core.web_helpers import nocache_json, shown_json

logger = logging.getLogger("jarvis.web")


router = APIRouter(tags=["rooms"])


class RoomReplicateBody(BaseModel):
    page: dict[str, Any] | None = None
    room_id: str | None = None
    room_meta: dict[str, Any] | None = None
    authority_epoch: int | None = None
    authority_host: str | None = None
    after_seq: int = 0
    base_seq: int | None = None
    base_digest: str | None = None
    entries: list[dict[str, Any]] | None = None


class RoomPromoteBody(BaseModel):
    confirm: bool = False
    new_host: str = Field("", max_length=80)
    reason: str = Field("", max_length=300)
    expected_epoch: int | None = None      # refused when the room has moved on since it was looked at
    force: bool = False                    # take it although the copy is behind, or may only be a copy
    holder_off: bool = False               # H475: the owner says the hub that held it is switched off; else that is waited for


class RoomRenameBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=120, pattern=r"\S")
    description: str | None = Field(None, max_length=8000)


class RoomApprovalModeBody(BaseModel):
    mode: Literal["auto", "ask", "off"]


class RoomDiscussionBody(BaseModel):
    topic: str = Field(..., min_length=1, max_length=talk.TOPIC_CHARS, pattern=r"\S")
    agents: list[str] | None = Field(None, max_length=talk.MAX_AGENTS)      # who speaks, in this order; else the room's
    max_turns: int = Field(talk.DEFAULT_TURNS, ge=talk.MIN_TURNS, le=talk.MAX_TURNS)
    max_seconds: int = Field(talk.DEFAULT_SECONDS, ge=talk.MIN_SECONDS, le=talk.MAX_SECONDS)
    client_event_id: str = Field("", max_length=80, pattern=r"^[A-Za-z0-9_-]*$")   # sent again, it starts no second one


class RoomDemoteBody(BaseModel):
    proof: dict[str, Any] = Field(default_factory=dict)


@router.get("/api/rooms", dependencies=[Depends(user_guard)])
async def rooms_list():
    orch = get_orch()
    store = getattr(orch, "rooms", None) if orch else None
    held = approval_mode.room_modes(orch) if store else {}
    return shown_json({"rooms": [{**room, "approval_mode": held.get(room["id"], "auto")}
                                   for room in store.list()] if store else []})


@router.post("/api/rooms", dependencies=[Depends(user_guard)])
async def rooms_create(req: Request):
    _, store, err = require_component("rooms", "rooms not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = {}
    if not (body or {}).get("name"):
        return JSONResponse({"error": "name required"}, status_code=400)
    room = store.create(
        body["name"],
        (body or {}).get("description", ""),
        (body or {}).get("agents"),
        (body or {}).get("default_agent", "jarvis"),
        **signature(),
    )
    return shown_json({"ok": True, "room": room})


@router.get("/api/rooms/{room_id}", dependencies=[Depends(user_guard)])
async def rooms_get(room_id: str):
    orch = get_orch()
    store = getattr(orch, "rooms", None) if orch else None
    room = store.get(room_id) if store else None
    if room is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return shown_json({**room, "approval_mode": approval_mode.room_mode(orch, room_id)})


@router.post("/api/rooms/{room_id}/approval-mode", dependencies=[Depends(admin_guard)])
async def rooms_approval_mode(room_id: str, body: RoomApprovalModeBody):
    """H484 — the least this room asks before an action: ``auto`` (it adds nothing), ``ask``
    or ``off`` (everything waits). It raises the approval mode for every action asked in the
    room, whatever the global mode or the agent's override says, and never lowers it. A room
    that was deleted can still be set back to ``auto``."""
    orch, store, err = require_component("rooms", "rooms not available")
    if err is not None:
        return err
    if store.get(room_id) is None and approval_mode.room_mode(orch, room_id) == "auto":
        return JSONResponse({"error": "not found"}, status_code=404)
    try:
        out = await asyncio.to_thread(approval_mode.set_room_mode, orch, room_id, body.mode,
                                      actor="admin", surface="api")
    except approval_mode.ModeManaged as exc:
        return shown_json({"error": "managed", "detail": str(exc)}, status_code=409)
    except approval_mode.ModeNotSaved:
        return shown_json({"error": "mode_not_saved"}, status_code=503)
    except ValueError as exc:
        return shown_json({"error": "invalid_room", "detail": str(exc)}, status_code=422)
    return shown_json({"ok": True, **out})


@router.delete("/api/rooms/{room_id}", dependencies=[Depends(user_guard)])
async def rooms_delete(room_id: str):
    orch = get_orch()
    store = getattr(orch, "rooms", None) if orch else None
    if store is not None and (theirs := _not_yours(store, room_id)):
        return theirs
    if store is None or not store.delete(room_id):
        return JSONResponse({"error": "not found"}, status_code=404)
    await room_discussion.leave(room_id)
    return shown_json({"ok": True, "deleted": room_id})


@router.get("/api/rooms/{room_id}/history", dependencies=[Depends(user_guard)])
async def rooms_history(room_id: str, limit: int = Query(50, ge=1, le=200)):
    orch = get_orch()
    store = getattr(orch, "rooms", None) if orch else None
    if store is None or store.get(room_id) is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return shown_json({"history": store.history(room_id, limit)})


@router.get("/api/rooms/{room_id}/replica-state", dependencies=[Depends(user_guard)])
async def rooms_replica_state(room_id: str):
    """H657 — inspect authority epoch, role, log cursor, fencing state, and lineage."""
    _, store, err = require_component("rooms", "rooms not available")
    if err is not None:
        return err
    state = store.replica_state(room_id)
    if state is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return shown_json(state)


@router.get("/api/rooms/{room_id}/log-page", dependencies=[Depends(user_guard)])
async def rooms_log_page(
    room_id: str,
    after_seq: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
):
    """H657 — export a verbatim hash-chained page of room log events for standby replicas."""
    orch, store, err = require_component("rooms", "rooms not available")
    if err is not None:
        return err
    page = room_follow.page_of(orch, store, room_id, after_seq, limit=limit, most_bytes=None)
    if page is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    # H495: the other hub checks each entry against its digest, so the owner gets it word for word.
    # Whoever is kept apart from the owner reads it like the room's history, masked.
    return shown_json(page) if kept_apart() else nocache_json(page)


@router.post("/api/rooms/{room_id}/replicate", dependencies=[Depends(admin_guard)])
async def rooms_replicate(room_id: str, body: RoomReplicateBody):
    """H657 — ingest a verbatim room log page onto a standby replica (idempotent, gap/epoch-safe).
    The room's approval floor travels with it (H484): the page may raise this hub's, never lower
    it, and a page whose floor cannot be kept here is not taken."""
    orch, store, err = require_component("rooms", "rooms not available")
    if err is not None:
        return err
    page = body.page if isinstance(body.page, dict) else body.model_dump(exclude={"page"}, exclude_none=True)
    try:
        result = await room_follow.take_page(orch, store, room_id, page)
    except RoomAuthorityError as exc:
        return shown_json(
            {"ok": False, "error": exc.reason, "detail": exc.detail},
            status_code=exc.status,
        )
    return shown_json(result)


@router.post("/api/rooms/{room_id}/promote", dependencies=[Depends(admin_guard)])
async def rooms_promote(room_id: str, body: RoomPromoteBody):
    """H657 — promote a surviving replica host to owner at ``epoch + 1`` (explicit confirm). H475 — only once no other
    hub writes in the room: the one that holds it lets go when it can be reached (that may take half a minute), or has
    stopped by itself after a while. ``holder_off`` is the owner's word that it is switched off."""
    orch, store, err = require_component("rooms", "rooms not available")
    if err is not None:
        return err
    follow = getattr(orch, "room_follow", None)
    if body.confirm and not body.force:
        why = None
        if (store.replica_state(room_id) or {}).get("authority_role") == "fenced":
            why = ("copy_behind", "another hub took this room over, and this hub does not have what was said there. "
                                  "Follow that hub's room first, or send force to go on from what is here")
        elif follow is not None and not follow.may_stand_in(room_id):
            why = ("copy_only", "the hub that holds this room let this one keep a copy, not take the room over. "
                                "Invite this hub again with that permission, or send force if that hub is gone for good")
        if why:
            return shown_json({"ok": False, "error": why[0], "detail": why[1]}, status_code=409)
    state = store.replica_state(room_id)
    claim = functools.partial(store.promote, room_id, confirm=body.confirm, new_host=body.new_host or None, reason=body.reason,
                              expected_epoch=state["authority_epoch"] if state and body.expected_epoch is None else body.expected_epoch)
    try:
        if state is None or not body.confirm or body.expected_epoch not in (None, state["authority_epoch"]):
            result = claim()                   # says what is wrong, and claims nothing
        elif follow is not None:
            result = await follow.take_over(room_id, claim, holder_off=body.holder_off)
        else:
            if not body.holder_off and not store.lease.may_write(room_id):
                room_follow.refuse_unless_silent(store, room_id)
            result = claim(alone=body.holder_off)
    except RoomAuthorityError as exc:
        return shown_json(
            {"ok": False, "error": exc.reason, "detail": exc.detail},
            status_code=exc.status,
        )
    if result is not None and follow is not None:
        follow.soon()                      # the hub that held it is told
    if result is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return shown_json(result)


@router.post("/api/rooms/{room_id}/demote", dependencies=[Depends(admin_guard)])
async def rooms_demote(room_id: str, body: RoomDemoteBody):
    """H657 — fence and demote an old host upon proof of a newer authority epoch."""
    _, store, err = require_component("rooms", "rooms not available")
    if err is not None:
        return err
    try:
        result = store.demote(room_id, proof=body.proof)
    except RoomAuthorityError as exc:
        return shown_json(
            {"ok": False, "error": exc.reason, "detail": exc.detail},
            status_code=exc.status,
        )
    if result is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return shown_json(result)


def _not_yours(store, room_id: str):
    """H656: everybody signed in reads and writes in a room, and its transcript is its maker's: a guest takes
    away or renames only a room a guest made."""
    if (room := store.get(room_id)) is None or may_see(room):
        return None
    return shown_json({"error": "not_yours", "detail": "Only the owner can rename or delete this room."}, status_code=403)


def _held_elsewhere(exc: RoomAuthorityError):
    return shown_json({"ok": False, "error": exc.reason, "detail": exc.detail}, status_code=exc.status)


@router.post("/api/rooms/{room_id}/message", dependencies=[Depends(user_guard)])
async def rooms_message(room_id: str, req: Request):
    """Post a message to a room; @mention routes to a specific agent."""
    orch, store, err = require_component("rooms", "rooms not available")
    if err is not None:
        return err
    if store.get(room_id) is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    try:
        body = await req.json()
    except Exception:
        body = {}
    text = (body or {}).get("message", "")
    if not text:
        return JSONResponse({"error": "message required"}, status_code=400)
    try:
        return shown_json(await room_turns.say(orch, store, room_id, text))
    except RoomAuthorityError as exc:
        return _held_elsewhere(exc)


@router.post("/api/rooms/{room_id}/retry", dependencies=[Depends(user_guard)])
async def rooms_retry(room_id: str):
    """H245 — let an agent answer the last message in the room once more."""
    orch, store, err = require_component("rooms", "rooms not available")
    if err is not None:
        return err
    if store.get(room_id) is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    text = room_turns.last_asked(store, room_id)
    if not text:
        return JSONResponse({"error": "nothing_to_retry"}, status_code=409)
    try:
        return shown_json(await room_turns.say(orch, store, room_id, text, again=True))
    except RoomAuthorityError as exc:
        return _held_elsewhere(exc)


@router.post("/api/rooms/{room_id}/stop", dependencies=[Depends(user_guard)])
async def rooms_stop(room_id: str):
    """H245 — end the answers that are being written in the room now, and (H656) the discussion of its agents, which
    is the owner's to end."""
    orch = get_orch()
    store = getattr(orch, "rooms", None) if orch else None
    ended = False
    if store is not None and not kept_apart():
        with contextlib.suppress(RoomAuthorityError):       # another hub holds the room and leads its discussion
            ended = await room_discussion.stop(store, room_id, by="owner")
    return shown_json({"ok": True, "stopped": room_turns.stop(room_id), "discussion_ended": ended})


@router.post("/api/rooms/{room_id}/discussions", dependencies=[Depends(admin_guard)])
async def rooms_discuss(room_id: str, body: RoomDiscussionBody):
    """H656 — let agents of the room discuss a topic among themselves, within a number of turns and a time. The hub
    leads it: it goes on when the page is closed. ``GET /api/rooms/{id}`` says how it stands, and what is said is in
    the room's history."""
    orch, store, err = require_component("rooms", "rooms not available")
    if err is not None:
        return err
    try:
        out = await room_discussion.start(
            orch, store, room_id, topic=body.topic.strip(), agents=body.agents or None, max_turns=body.max_turns,
            max_seconds=body.max_seconds, by="owner", request=body.client_event_id)
    except RoomAuthorityError as exc:
        return _held_elsewhere(exc)
    if out is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return shown_json({"ok": True, **out})


@router.patch("/api/rooms/{room_id}", dependencies=[Depends(user_guard)])
async def rooms_rename(room_id: str, body: RoomRenameBody):
    """H245 — change the name or the description; a hub that keeps a copy takes them with its next round."""
    _, store, err = require_component("rooms", "rooms not available")
    if err is not None:
        return err
    if theirs := _not_yours(store, room_id):
        return theirs
    try:
        room = store.rename(room_id, name=body.name.strip(), description=body.description)
    except RoomAuthorityError as exc:
        return _held_elsewhere(exc)
    if room is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return shown_json({"ok": True, "room": room})
