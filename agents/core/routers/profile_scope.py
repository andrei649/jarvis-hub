"""The Profiles screen's door to another local profile's jobs, skills and sessions (H155).

A fixed list of operations, for the direct local owner of this hub. The answer carries the
other hub's own status, so its "sign in" is never taken for this hub's.
"""
from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from agents.core import profile_relay
from agents.core.routers._deps import admin_guard, direct_local_owner
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["profiles"])

Area = Literal["jobs", "skills", "sessions"]
Name = Annotated[str, Path(max_length=64)]
Key = Annotated[str | None, Header(alias="X-Profile-Token")]


class ProfileChange(BaseModel):
    """The fields a change can take; each operation takes exactly its own."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(None, max_length=128)
    request: str | None = Field(None, max_length=128)     # one press of "run now", retried or not
    skill: str | None = Field(None, max_length=128)
    enabled: StrictBool | None = None
    title: str | None = Field(None, max_length=400)


class ProfileAnswer(BaseModel):
    profile: str
    status: int          # the other hub's own HTTP status
    body: dict[str, Any]


def _inventory(request: Request):
    if not direct_local_owner(request):
        raise HTTPException(403, "direct local owner required")
    inventory = getattr(request.app.state, "profile_inventory", None)
    if not inventory:
        raise HTTPException(503, "local profiles unavailable")
    return inventory


async def _relay(request: Request, name: str, key: str | None, method: str, path: str,
                 body: dict | None = None, headers: dict[str, str] | None = None) -> JSONResponse:
    environ, installation = _inventory(request)
    try:
        status, answer = await asyncio.to_thread(
            profile_relay.call, environ, installation, name, method, path,
            body=body, headers=headers, key=profile_relay.check_key(key))
    except profile_relay.RelayRefused as refused:
        return _refusal(refused)
    except (OSError, RuntimeError, ValueError):     # the profiles folder is linked or unreadable
        raise HTTPException(503, "local profiles unavailable") from None
    return nocache_json({"profile": name, "status": status, "body": answer})


def _refusal(refused: profile_relay.RelayRefused) -> JSONResponse:
    return nocache_json({"error": refused.code, "detail": str(refused)}, status_code=refused.status)


@router.get("/api/admin/local-profiles/{name}/{area}", dependencies=[Depends(admin_guard)],
            response_model=ProfileAnswer)
async def profile_area(request: Request, name: Name, area: Area, key: Key = None, archived: bool = False,
                       cursor: Annotated[str | None, Query(max_length=1024)] = None):
    """The jobs, skills or a page of the sessions of one running local profile."""
    return await _relay(request, name, key, "GET", profile_relay.read_path(area, archived=archived, cursor=cursor))


@router.post("/api/admin/local-profiles/{name}/{area}/{action}", dependencies=[Depends(admin_guard)],
             response_model=ProfileAnswer)
async def profile_change(request: Request, name: Name, area: Area, action: Annotated[str, Path(max_length=32)],
                         body: ProfileChange, key: Key = None):
    """One listed change in another local profile, decided by that profile's own hub."""
    _inventory(request)
    try:
        method, path, payload, headers = profile_relay.change(area, action, body.model_dump(exclude_none=True))
    except profile_relay.RelayRefused as refused:
        return _refusal(refused)
    return await _relay(request, name, key, method, path, payload, headers)
