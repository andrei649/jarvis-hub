"""The messengers that extension packages add: their keys and their switch (H091).

Owner/admin only on every route; writes also need this origin. A key is taken, stored encrypted and
never answered again; a malformed body is refused without repeating it (``_QuietRoute``). The rules are
in ``agents/core/channels/packages.py``.

* ``GET    /api/admin/channels/packages`` — every channel of an activated package: the service it talks
  to, which keys are set, whether it is on, and how its connection is.
* ``PUT    /api/admin/channels/packages/{channel_id}/secret`` — one key (``{"name", "value"}``).
* ``DELETE /api/admin/channels/packages/{channel_id}/secret/{name}`` — take a key out.
* ``POST   /api/admin/channels/packages/{channel_id}/enable`` and ``.../disable`` — on and off, now and
  for later starts. A channel is off until the first of these.

404 for a channel that no activated package declares; 409 ``managed`` while the administrator does not
let configuration be written.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictStr

from agents.core.channels.packages import UnknownChannel
from agents.core.integration_keys import InvalidKey
from agents.core.managed_scope import ManagedRefused
from agents.core.routers._deps import admin_guard
from agents.core.routers.channel_config import WRITE_GUARDS, _audit, _managed
from agents.core.routers.integrations_setup import _QuietRoute
from agents.core.web_helpers import nocache_json

router = APIRouter(route_class=_QuietRoute, tags=["channels"])

CHANNEL_PATTERN = r"^ext-[a-z][a-z0-9_]{0,26}-[a-z][a-z0-9_]{0,26}$"
KEY_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"


class KeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: StrictStr = Field(min_length=1, max_length=64, pattern=KEY_PATTERN)
    value: SecretStr = Field(min_length=1, max_length=4096)


async def _with_service(request: Request, channel_id: str, work: Callable[[Any], Awaitable[Any]]) -> Any:
    service = getattr(request.app.state, "packaged_channels", None)
    if service is None:
        return nocache_json({"error": "not_ready", "detail": "the hub is starting or stopping; try again when it is "
                                                             "ready"}, status_code=503)
    try:
        return nocache_json(await work(service))
    except UnknownChannel:
        return nocache_json({"error": "unknown_channel", "detail": "no activated extension declares this; see nerva "
                                                                   "channels packages"}, status_code=404)
    except InvalidKey as exc:
        return nocache_json({"error": "invalid_value", "detail": str(exc)}, status_code=422)    # holds no part of it
    except ManagedRefused as exc:
        return await _managed(exc, channel_id)


@router.get("/api/admin/channels/packages", dependencies=[Depends(admin_guard)])
async def packaged_channels(request: Request):
    async def work(service: Any) -> dict:
        return {"channels": await asyncio.to_thread(service.listing)}

    return await _with_service(request, "packages", work)


@router.put("/api/admin/channels/packages/{channel_id}/secret", dependencies=WRITE_GUARDS)
async def packaged_channel_key_put(body: KeyBody, request: Request, channel_id: str = Path(..., pattern=CHANNEL_PATTERN)):
    async def work(service: Any) -> dict:
        await asyncio.to_thread(service.set_key, channel_id, body.name, body.value.get_secret_value())
        await _audit(f"channels: {channel_id} key {body.name} set", "channel_secret_set")
        return {"ok": True, "channels": await asyncio.to_thread(service.listing)}

    return await _with_service(request, channel_id, work)


@router.delete("/api/admin/channels/packages/{channel_id}/secret/{name}", dependencies=WRITE_GUARDS)
async def packaged_channel_key_delete(request: Request, channel_id: str = Path(..., pattern=CHANNEL_PATTERN),
                                      name: str = Path(..., pattern=KEY_PATTERN)):
    async def work(service: Any) -> dict:
        removed = await asyncio.to_thread(service.clear_key, channel_id, name)
        await _audit(f"channels: {channel_id} key {name} removed", "channel_secret_cleared")
        return {"ok": True, "removed": removed, "channels": await asyncio.to_thread(service.listing)}

    return await _with_service(request, channel_id, work)


@router.post("/api/admin/channels/packages/{channel_id}/enable", dependencies=WRITE_GUARDS)
async def packaged_channel_enable(request: Request, channel_id: str = Path(..., pattern=CHANNEL_PATTERN)):
    async def work(service: Any) -> dict:
        answer = await service.enable(channel_id)
        await _audit(f"channels: {channel_id} turned on: {answer['status']}", "channel_activated")
        return answer

    return await _with_service(request, channel_id, work)


@router.post("/api/admin/channels/packages/{channel_id}/disable", dependencies=WRITE_GUARDS)
async def packaged_channel_disable(request: Request, channel_id: str = Path(..., pattern=CHANNEL_PATTERN)):
    async def work(service: Any) -> dict:
        answer = await service.disable(channel_id)
        await _audit(f"channels: {channel_id} turned off: {answer['status']}", "channel_deactivated")
        return answer

    return await _with_service(request, channel_id, work)
