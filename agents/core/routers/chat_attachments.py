"""The files of a chat: what a reply handed to the owner (H580, :mod:`agents.core.reply_attachments`)
and what the owner attached to a question (H522, :mod:`agents.core.chat_files`). Owner only.

``GET /api/chat/attachments/{file_id}``: the kept bytes of either. An id that is unknown, expired or
gone with its conversation is the same 404. A picture, a sound or a video is served as what it is,
so the page can show it; anything else as bytes without a type. Every answer says ``attachment``,
``nosniff`` and a sandbox, so opening the address by hand never runs a file's content as a page of
the hub.

``POST /api/chat/attachments`` keeps one file (the raw bytes) for a conversation and an agent,
``GET`` lists what is kept there and ``DELETE`` removes one or all of it. ``/chat`` takes the ids as
``attached_files``.

``POST /api/chat/attachments/named-image`` opens a picture the owner named in a question, after the
click that asked for it. The answer is the picture; nothing is kept or sent to a model.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from agents.core import chat_files, image_source, reply_attachments
from agents.core.routers._deps import owner_web_principal
from agents.core.validation import is_valid_session_id
from agents.core.web_helpers import nocache_json, read_bounded_body

logger = logging.getLogger("jarvis.chat_attachments")
router = APIRouter(tags=["chat"])
_OWNER = [Depends(owner_web_principal)]
#: Reading a large document takes a while: two at a time, and the rest wait.
_reading = asyncio.Semaphore(2)

Agent = Annotated[str, Query(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_-]*$")]


def _refused(why: chat_files.FileRefused):
    return nocache_json({"error": why.code, "detail": f"{str(why)[0].upper()}{str(why)[1:]}."}, why.status)


def _chat(session_id: str | None, agent: str):
    """``(conversation, refusal)``: the one named, or the hub's current one as ``/chat`` takes it."""
    from agents.core.app_state import get_orch

    orch = get_orch()
    session_id = session_id or getattr(orch, "session_id", None)
    if orch is None or not is_valid_session_id(session_id) or agent not in orch.agents:
        return "", nocache_json({"error": "chat_unavailable",
                                 "detail": "This conversation or agent is not available."}, 409)
    return session_id, None


def _not_kept(exc: Exception):
    logger.warning("the attached files could not be read or written: %s", type(exc).__name__)
    return nocache_json({"error": "store_unavailable",
                         "detail": "The hub's data folder could not be read or written."}, 503)


@router.post("/api/chat/attachments", dependencies=_OWNER, openapi_extra={"requestBody": {
    "required": True, "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
async def attach_file(request: Request, name: Annotated[str, Query(min_length=1, max_length=512)],
                      session_id: str | None = None, agent: Agent = "jarvis"):
    session_id, gone = _chat(session_id, agent)
    if gone is not None:
        return gone
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/octet-stream":
        return nocache_json({"error": "content_type", "detail": "Send the file as application/octet-stream."}, 415)
    data = await read_bounded_body(request, chat_files.MAX_BYTES)
    if data is None:
        return _refused(chat_files.too_large())
    async with _reading:
        try:
            return nocache_json(await asyncio.to_thread(chat_files.ChatFiles().take, session_id, agent, name, data))
        except chat_files.FileRefused as why:
            return _refused(why)
        except (OSError, sqlite3.Error) as exc:
            return _not_kept(exc)


@router.get("/api/chat/attachments", dependencies=_OWNER)
async def attached_files(session_id: str | None = None, agent: Agent = "jarvis"):
    session_id, gone = _chat(session_id, agent)
    if gone is not None:
        return gone
    try:
        return nocache_json({"files": await asyncio.to_thread(chat_files.ChatFiles().of, session_id, agent)})
    except (OSError, sqlite3.Error) as exc:
        return _not_kept(exc)


async def _discard(session_id: str | None, agent: str, file_id: str | None):
    session_id, gone = _chat(session_id, agent)
    if gone is not None:
        return gone
    try:
        count = await asyncio.to_thread(chat_files.ChatFiles().discard, session_id, agent, file_id)
    except (OSError, sqlite3.Error) as exc:
        return _not_kept(exc)
    if file_id is not None and not count:
        return nocache_json({"error": "attachment_not_kept", "detail": "This file is not kept here."}, 404)
    return nocache_json({"ok": True, "deleted": count})


@router.delete("/api/chat/attachments", dependencies=_OWNER)
async def remove_attached_files(session_id: str | None = None, agent: Agent = "jarvis"):
    return await _discard(session_id, agent, None)


@router.delete("/api/chat/attachments/{file_id}", dependencies=_OWNER)
async def remove_attached_file(file_id: str, session_id: str | None = None, agent: Agent = "jarvis"):
    return await _discard(session_id, agent, file_id)


class NamedImage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference: str = Field(min_length=1, max_length=2048)


@router.post("/api/chat/attachments/named-image", dependencies=_OWNER)
async def named_image(body: NamedImage):
    try:
        name, picture = await image_source.named(body.reference, image_source.ATTACHED)
    except image_source.ImageRefused as why:
        return nocache_json({"error": why.code, "detail": f"{str(why)[0].upper()}{str(why)[1:]}."}, 422)
    return nocache_json({"name": chat_files.plain_name(name), "image": picture.data_uri,
                         "width": picture.width, "height": picture.height})


@router.get("/api/chat/attachments/{file_id}", dependencies=_OWNER)
async def reply_attachment(file_id: str):
    found = await asyncio.to_thread(reply_attachments.Store().read, file_id)
    if found is None:
        return nocache_json({"error": "attachment_not_kept",
                             "detail": "This file is no longer kept. What a reply made stays where it was saved, in Files."}, 404)
    row, data = found
    ascii_name = row["name"].encode("ascii", "replace").decode().replace("?", "_")      # a header is latin-1
    return Response(data, media_type=row["mime"] if row["mime"] in reply_attachments.SHOWN else "application/octet-stream",
                    headers={
                        "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(row['name'])}",
                        "Content-Security-Policy": "sandbox; default-src 'none'",
                        "Cross-Origin-Resource-Policy": "same-origin",
                        "X-Content-Type-Options": "nosniff",
                        "Cache-Control": "no-store",
                    })
