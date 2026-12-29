"""Inbound sender pairing / approval endpoints (H12.19) — extracted from web.py (CLN-3).

H154: a bulk "clear pending" for a flooded inbox, admin-only and audited.
"""

import asyncio
import logging
import time
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from agents.core.routers._deps import admin_guard, audit_client

from agents.core.web_helpers import nocache_json
from agents.core.app_state import get_orch


logger = logging.getLogger(__name__)

router = APIRouter(tags=["pairing"])

_sender_pairing = None


def _get_sender_pairing():
    """Shared registry: prefer the orchestrator's, else a module-level singleton."""
    orch = get_orch()
    if orch is not None and getattr(orch, "sender_pairing", None) is not None:
        return orch.sender_pairing
    global _sender_pairing
    if _sender_pairing is None:
        from agents.core.channels.pairing import SenderPairing
        _sender_pairing = SenderPairing()
    return _sender_pairing


class PairingRequestBody(BaseModel):
    channel: str = Field(..., max_length=64)
    sender_id: str = Field(..., max_length=128)
    code: Optional[str] = Field(None, max_length=128)
    name: str = Field("", max_length=128)


class PairingDecisionBody(BaseModel):
    channel: str = Field(..., max_length=64)
    sender_id: str = Field(..., max_length=128)
    action: str = Field(..., max_length=16)   # approve | reject | block | unpair
    name: str = Field("", max_length=128)


class PairingCodeBody(BaseModel):
    code: Optional[str] = Field(None, max_length=128)


@router.post("/api/channels/pairing/request")
async def pairing_request(body: PairingRequestBody, request: Request = None):
    """Inbound first-contact from a sender. Authenticated by the pairing flow
    itself (not a user token); off (404) unless pairing is enabled. Records a
    pending request or auto-pairs on a correct code — never executes anything."""
    from agents.core.channels.pairing import pairing_enabled
    if not pairing_enabled():
        return nocache_json({"error": "pairing disabled"}, status_code=404)
    try:
        result = _get_sender_pairing().request(
            body.channel, body.sender_id, code=body.code, name=body.name,
            client=audit_client(request) if request is not None else "")
    except ValueError:
        return nocache_json({"error": "channel and sender_id required"}, status_code=400)
    return nocache_json(result)


@router.get("/api/channels/pairing", dependencies=[Depends(admin_guard)])
async def pairing_list(status: Optional[str] = None, channel: Annotated[Optional[str], Query(max_length=64)] = None):
    """The senders and what the owner decided about each; of one *channel* when it is named (H201).

    ``heard`` says whether a message of theirs is answered now. That is not always the status: the
    channel's list of the owner's own ids is asked first."""
    reg = _get_sender_pairing()
    senders = [{**row, **_heard(reg, row.get("channel"), row.get("sender_id"))}
               for row in reg.list_senders(status) if channel is None or row.get("channel") == channel]
    body = {"senders": senders, "summary": reg.summary()}
    if channel is not None:
        body["owner_ids"] = len(_owner_ids(channel))
    return nocache_json(body)


def _owner_ids(channel: str) -> set[str]:
    """The owner id list the channel asks. A running one keeps the list it was started with
    until it is connected again; else the one in effect, which the next start takes."""
    from agents.core.channels.pairing import allowlisted_sender_ids

    orch = get_orch()
    running = getattr((getattr(orch, "channels", None) or {}).get(channel), "allowed_users", None)
    return {str(i) for i in (running if isinstance(running, list) else allowlisted_sender_ids(channel))}


def _heard(reg, channel, sender_id) -> dict:
    """Whether the channel answers the sender now, and whether it is the owner's id list that lets them in.

    A list that is set shuts out everyone it does not name, approved or not, before the pairing
    gate is asked (``TelegramChannel._handle_update``)."""
    from agents.core.channels.pairing import sender_allowlisted

    listed = _owner_ids(str(channel))
    heard = (not listed or str(sender_id) in listed) and reg.is_allowed(str(channel), str(sender_id))
    return {"allowlisted": heard and sender_allowlisted(str(channel), str(sender_id)), "heard": heard}


@router.post("/api/channels/pairing/decide", dependencies=[Depends(admin_guard)])
async def pairing_decide(body: PairingDecisionBody):
    """Owner decision on a sender: approve / reject / block / unpair. Audited (H201), without
    the sender's id. ``heard`` says whether the channel answers them after it."""
    from agents.core.channels.catalog import SHIPPED

    reg = _get_sender_pairing()
    try:
        result = reg.decide(body.channel, body.sender_id, body.action, name=body.name)
    except ValueError:
        return nocache_json({"error": "unknown action"}, status_code=400)
    action = body.action.lower()
    changed = result.get("rejected", result.get("unpaired", True))
    audited = await _audit_pairing(
        action, f"pairing {action}: one sender of {body.channel if body.channel in SHIPPED else 'another channel'}"
                + ("" if changed else ", who had no such record"))
    return nocache_json({**result, **_heard(reg, body.channel, body.sender_id), "audited": audited})


async def _audit_pairing(action: str, preview: str) -> bool:
    """H154, H201 — one audit row for an owner action. Counts and channels only, never sender ids
    (the precedent is webhooks._audit_webhook). A broken audit log never turns the
    action itself into a 500: the change has already happened.

    Returns whether a row was written. Without an orchestrator (or one with no
    audit log) there is nowhere to write it, and the caller says so."""
    orch = get_orch()
    audit = getattr(orch, "audit", None) if orch else None
    if audit is None:
        return False
    from agents.core.security.types import SecurityEvent, SecurityEventType

    try:
        await asyncio.to_thread(audit.log, SecurityEvent(
            event_type=SecurityEventType.SETTINGS_CHANGE,
            timestamp=time.time(),
            content_preview=preview,
            action_taken=f"pairing_{action}",
        ))
    except Exception:
        logger.warning("pairing %s: the audit row could not be written", action, exc_info=True)
        return False
    return True


@router.post("/api/channels/pairing/clear-pending", dependencies=[Depends(admin_guard)])
async def pairing_clear_pending():
    """Drop every pending request at once — a bulk reject (H154).

    Approved and blocked senders are untouched and nobody is blocked, so a real
    contact caught in the sweep can simply ask again. ``audited`` is False when
    no audit row could be written (no audit log wired, or the write failed).

    Runs on the event loop, not in a worker thread: every other writer of the
    store (request/decide here, Telegram's deeplink redeem) mutates it on the
    loop without the store lock, and the gateway's inbound gate reads it there,
    so a threaded clear would race them.
    """
    cleared = _get_sender_pairing().clear_pending()
    audited = await _audit_pairing(
        "clear_pending", f"pairing clear pending: cleared={cleared} pending senders")
    return nocache_json({"ok": True, "cleared": cleared, "audited": audited})


@router.post("/api/channels/pairing/code", dependencies=[Depends(admin_guard)])
async def pairing_set_code(body: PairingCodeBody):
    """Set/rotate (or clear) the self-service pairing code."""
    reg = _get_sender_pairing()
    reg.set_code(body.code)
    return nocache_json({"has_code": reg.has_code()})


class PairingLinkBody(BaseModel):
    channel: str = Field("telegram", max_length=32)
    # The bot's @username, so the link can be built. Optional: the connected bot's own is
    # used. With neither, the token is still returned and the caller assembles the URL itself.
    bot_username: Optional[str] = Field(None, max_length=64)


def _running_bot(channel: str) -> str:
    """The @name of the bot connected now, so nobody has to type it (H118)."""
    orch = get_orch()
    adapter = (getattr(orch, "channels", None) or {}).get(channel) if orch is not None else None
    name = getattr(adapter, "bot_username", None)
    return name if isinstance(name, str) else ""


@router.post("/api/channels/pairing/link", dependencies=[Depends(admin_guard)])
async def pairing_mint_link(body: PairingLinkBody):
    """Mint a single-use pairing deeplink — the 60-second path.

    Admin-guarded, because the token IS the credential: whoever holds it pairs.
    It is returned exactly once and is never logged. The link is one-use and
    expires in minutes, so a screenshot of it is worthless tomorrow.

    Copying a code between two devices is where people give up, which is why this
    exists; it is safe because the token can only ever pair one sender, once.
    """
    reg = _get_sender_pairing()
    from agents.core.install_identity import InstallIdentityUnavailable, UNAVAILABLE_REASON

    try:
        minted = reg.mint_deeplink(body.channel)
    except InstallIdentityUnavailable:
        return nocache_json({"ok": False, "reason": UNAVAILABLE_REASON}, status_code=503)
    username = (body.bot_username or _running_bot(body.channel)).strip().lstrip("@")
    url = f"https://t.me/{username}?start={minted['token']}" if username else ""
    return nocache_json({
        "ok": True,
        "token": minted["token"],
        "url": url,
        "channel": minted["channel"],
        "expires_at": minted["expires_at"],
        "ttl_seconds": minted["ttl"],
        "single_use": True,
        # Said plainly, because a link that looks reusable gets treated as one.
        "note": "one use, then dead. Anyone who opens it first is the one paired.",
    })


@router.post("/api/channels/pairing/link/revoke", dependencies=[Depends(admin_guard)])
async def pairing_revoke_links():
    """Invalidate every outstanding pairing link at once.

    The button for "I pasted that in the wrong window". Narrowing, so it needs no
    approval — the same shape as revoking a permission.
    """
    return nocache_json({"ok": True, "revoked": _get_sender_pairing().revoke_deeplinks()})
