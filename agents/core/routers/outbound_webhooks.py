"""H409: the owner's outbound webhooks. Register an address for lifecycle events, switch it,
give it a new secret, test it, read what was sent. Admin only; every change writes an audit row
that names the subscriber, its host and its events, never its path or its signing secret.

The signing secret is in the answer to a create and to a rotate, and nowhere else.
What is sent and under which rules: ``agents/core/outbound_webhooks.py``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from agents.core import outbound_webhooks as hooks
from agents.core.app_state import get_orch
from agents.core.routers._deps import admin_guard
from agents.core.web_helpers import nocache_json, shown_json

logger = logging.getLogger("jarvis.outbound_webhooks")

router = APIRouter(tags=["webhooks"], dependencies=[Depends(admin_guard)])
Ident = Annotated[str, PathParam(pattern=r"^whs_[0-9a-f]{16}$")]


class OutboundCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: StrictStr = Field(max_length=hooks.MAX_URL_CHARS)
    events: list[StrictStr] = Field(min_length=1, max_length=32)
    name: StrictStr = Field(default="", max_length=hooks.MAX_NAME_CHARS)


class OutboundChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: StrictStr | None = Field(default=None, max_length=hooks.MAX_URL_CHARS)
    events: list[StrictStr] | None = Field(default=None, min_length=1, max_length=32)
    name: StrictStr | None = Field(default=None, max_length=hooks.MAX_NAME_CHARS)
    enabled: StrictBool | None = None


def _refusal(exc: hooks.WebhookRefused):
    return nocache_json({"error": exc.message, "code": exc.code},
                        status_code=409 if exc.code in ("full", "busy") else 422)


def _unknown():
    return nocache_json({"error": "no such outbound webhook"}, status_code=404)


async def _changed(action: str, row: dict) -> None:
    """Take the change over in the running worker, and write it down."""
    await asyncio.to_thread(hooks.OUTBOUND.refresh)
    hooks.OUTBOUND.poke()
    audit = getattr(get_orch(), "audit", None)
    if audit is None:
        return
    from agents.core.security.types import SecurityEvent, SecurityEventType

    try:
        await asyncio.to_thread(audit.log, SecurityEvent(
            event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
            content_preview=(f"outbound webhook {action}: id={row['id']} name={json.dumps(row['name'])} "
                             f"to={json.dumps(row['url'])} events={json.dumps(row['events'])} enabled={row['enabled']}"),
            action_taken=f"outbound_webhook_{action}"))
    except Exception:
        logger.warning("outbound webhook %s: the audit row could not be written", action, exc_info=True)


@router.get("/api/outbound-webhooks")
async def outbound_webhooks():
    """The subscribers, the events there are, and whether anything stops the sending now."""
    def read() -> dict:
        return {"webhooks": hooks.OUTBOUND.store.everyone(), "events": hooks.event_choices(),
                **hooks.OUTBOUND.status()}

    return shown_json(await asyncio.to_thread(read))


@router.post("/api/outbound-webhooks")
async def create_outbound_webhook(body: OutboundCreate):
    try:
        row, key = await asyncio.to_thread(lambda: hooks.OUTBOUND.store.create(
            url=body.url, events=body.events, name=body.name, now=time.time()))
    except hooks.WebhookRefused as exc:
        return _refusal(exc)
    await _changed("create", row)
    return nocache_json({**row, "signing_secret": key}, status_code=201)


@router.patch("/api/outbound-webhooks/{ident}")
async def change_outbound_webhook(ident: Ident, body: OutboundChange):
    try:
        row = await asyncio.to_thread(lambda: hooks.OUTBOUND.store.change(
            ident, url=body.url, events=body.events, name=body.name, enabled=body.enabled))
    except hooks.WebhookRefused as exc:
        return _refusal(exc)
    if row is None:
        return _unknown()
    await _changed("change", row)
    return shown_json({"ok": True, "webhook": row})


@router.delete("/api/outbound-webhooks/{ident}")
async def delete_outbound_webhook(ident: Ident):
    row = await asyncio.to_thread(hooks.OUTBOUND.store.drop, ident)
    if row is None:
        return _unknown()
    await _changed("delete", row)
    return nocache_json({"ok": True})


@router.post("/api/outbound-webhooks/{ident}/rotate")
async def rotate_outbound_webhook(ident: Ident):
    """A new signing secret at once: the next request, a repeat too, is signed with it."""
    key = await asyncio.to_thread(hooks.OUTBOUND.store.new_secret, ident)
    row = await asyncio.to_thread(hooks.OUTBOUND.store.shown, ident)
    if key is None or row is None:
        return _unknown()
    await _changed("rotate", row)
    return nocache_json({**row, "signing_secret": key})


@router.post("/api/outbound-webhooks/{ident}/test")
async def test_outbound_webhook(ident: Ident):
    """Send ``webhook.ping`` through the same path as every event and wait for the first try."""
    row = await asyncio.to_thread(hooks.OUTBOUND.store.shown, ident)
    if row is None:
        return _unknown()
    if not row["enabled"]:
        return nocache_json({"error": "this webhook is off; switch it on, then test it", "code": "off"}, status_code=409)
    try:
        report = await hooks.OUTBOUND.test(ident)
    except hooks.WebhookRefused as exc:
        return _refusal(exc)
    return nocache_json({"ok": (report["delivery"] or {}).get("state") == "delivered", **report})


@router.get("/api/outbound-webhooks/{ident}/deliveries")
async def outbound_webhook_deliveries(ident: Ident, limit: Annotated[int, Query(ge=1, le=200)] = 50):
    """The newest deliveries: event, state, tries, the receiver's status. Not the body."""
    if await asyncio.to_thread(hooks.OUTBOUND.store.shown, ident) is None:
        return _unknown()
    return nocache_json({"deliveries": await asyncio.to_thread(hooks.OUTBOUND.store.recent, ident, limit)})
