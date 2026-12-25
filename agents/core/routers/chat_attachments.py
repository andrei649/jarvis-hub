"""The files a reply handed to the owner (H580, :mod:`agents.core.reply_attachments`).

``GET /api/chat/attachments/{file_id}``: the kept bytes, for the owner only. An id that is unknown,
expired or gone with its conversation is the same 404. A picture, a sound or a video is served as
what it is, so the page can show it; anything else as bytes without a type. Every answer says
``attachment``, ``nosniff`` and a sandbox, so opening the address by hand never runs a file's
content as a page of the hub.
"""
from __future__ import annotations

import asyncio
from urllib.parse import quote

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from agents.core import reply_attachments
from agents.core.routers._deps import owner_web_principal
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["chat"])


@router.get("/api/chat/attachments/{file_id}", dependencies=[Depends(owner_web_principal)])
async def reply_attachment(file_id: str):
    found = await asyncio.to_thread(reply_attachments.Store().read, file_id)
    if found is None:
        return nocache_json({"error": "attachment_not_kept",
                             "detail": "This file is no longer kept. It stays where it was saved, in Files."}, 404)
    row, data = found
    return Response(data, media_type=row["mime"] if row["mime"] in reply_attachments.SHOWN else "application/octet-stream",
                    headers={
                        "Content-Disposition": f"attachment; filename=\"{row['name']}\"; filename*=UTF-8''{quote(row['name'])}",
                        "Content-Security-Policy": "sandbox; default-src 'none'",
                        "Cross-Origin-Resource-Policy": "same-origin",
                        "X-Content-Type-Options": "nosniff",
                        "Cache-Control": "no-store",
                    })
