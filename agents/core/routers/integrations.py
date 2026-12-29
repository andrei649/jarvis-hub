"""Integrations endpoints (transcripts / write-back / social / webhook channels) — extracted from web.py (CLN-3)."""

import asyncio
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from agents.core.channels.media_delivery import MAX_FILES_PER_REPLY
from agents.core.routers._component import task_intake
from agents.core.routers._deps import admin_guard, refused_to_guests, user_guard

from agents.core.web_helpers import nocache_json
from agents.core.app_state import get_orch


router = APIRouter(tags=["integrations"])


class TranscriptIngestBody(BaseModel):
    transcript: str = Field(..., max_length=200_000)
    source: str = Field("", max_length=200)
    target: str | None = Field(None, max_length=16)   # todoist | notion


@router.post("/api/transcripts/ingest", dependencies=[Depends(user_guard)])
async def transcript_ingest(body: TranscriptIngestBody):
    """H12.25 — meeting transcript → action items → approval queue (governed).

    Nothing is created externally here; each item lands as an ask-tier task the
    owner approves, or says why it was refused. Without a live queue, returns an
    extraction-only preview."""
    orch = get_orch()
    from agents.core.autonomy.transcript_watcher import TranscriptWatcher
    from agents.core.routers.capture import _get_capture

    intake = task_intake(orch)
    # One meeting can leave a hundred cards: they wait in the inbox and the digest, and do
    # not take the day's interruptions. Off the loop, because each is signed and stored.
    watcher = TranscriptWatcher(
        enqueue=partial(intake, attention_mode="digest") if intake is not None else None)
    out = await asyncio.to_thread(
        watcher.ingest, body.transcript, source=body.source, target=body.target)
    try:
        out["capture"] = _get_capture().sync_transcript(
            body.transcript, source=body.source or "transcript"
        )
    except Exception:
        out["capture"] = {"captured": False, "reason": "unavailable"}
    return nocache_json(out)


class WriteBackBody(BaseModel):
    target: str = Field(..., max_length=40)
    action: str = Field(..., max_length=40)
    fields: dict = Field(default_factory=dict)
    agent: str | None = Field(None, max_length=40)
    source: str = Field("", max_length=120)
    account_id: str | None = Field(None, max_length=64)
    return_to: dict | None = None


@router.get("/api/integrations/writeback", dependencies=[Depends(user_guard)])
async def writeback_targets():
    """H10.30 — list supported governed write-back targets (Notion/GitHub/Calendar)."""
    orch = get_orch()
    from agents.core.writeback import WriteBackBroker
    wb = getattr(orch, "writeback", None) if orch else None
    targets = wb.targets() if wb is not None else WriteBackBroker().targets()
    return nocache_json({"targets": targets})


@router.post("/api/integrations/writeback", dependencies=[Depends(user_guard)])
async def writeback_request(body: WriteBackBody):
    """H10.30 — request a governed write-back into an external system.

    Validates against the allowlist and enqueues an ask-tier task. Nothing is
    written externally here; on approval the autonomy worker dispatches it to the
    write-back executor (credentials resolved at action time, behind approval).
    Without a live queue, returns a validation-only preview."""
    orch = get_orch()
    from agents.core.writeback import WriteBackBroker
    wb = getattr(orch, "writeback", None) if orch else None
    if wb is None:
        wb = WriteBackBroker(enqueue=task_intake(orch))
    result = wb.request(
        body.target,
        body.action,
        body.fields,
        agent=body.agent,
        source=body.source,
        account_id=body.account_id,
        return_to=body.return_to,
    )
    return nocache_json(result, status_code=200 if result.get("ok") else 422)


class SocialActionBody(BaseModel):
    platform: str = Field(..., max_length=40)
    action: str = Field(..., max_length=40)
    fields: dict = Field(default_factory=dict)
    agent: str | None = Field(None, max_length=40)
    source: str = Field("", max_length=120)


@router.get("/api/integrations/social", dependencies=[Depends(user_guard)])
async def social_targets():
    """H12.21 — list supported governed social actions (X post/reply/DM)."""
    orch = get_orch()
    from agents.core.social import SocialBroker
    sb = getattr(orch, "social", None) if orch else None
    targets = sb.targets() if sb is not None else SocialBroker().targets()
    return nocache_json({"targets": targets})


@router.post("/api/integrations/social", dependencies=[Depends(user_guard)])
async def social_request(body: SocialActionBody):
    """H12.21 — request a governed social write (X/Twitter post/reply/DM).

    Validates against the allowlist and enqueues an ask-tier task. Nothing is
    posted here; on approval the autonomy worker dispatches it to the social
    executor (OAuth/bearer resolved at action time, behind approval — never raw
    cookies). Without a live queue, returns a validation-only preview."""
    orch = get_orch()
    from agents.core.social import SocialBroker
    sb = getattr(orch, "social", None) if orch else None
    if sb is None:
        sb = SocialBroker(enqueue=task_intake(orch))
    result = sb.request(body.platform, body.action, body.fields,
                        agent=body.agent, source=body.source)
    return nocache_json(result, status_code=200 if result.get("ok") else 422)


class ChannelReplyBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=4_000)
    agent: str | None = Field(None, max_length=40)
    source: str = Field("", max_length=120)


def _channel_inbox(orch=None):
    orch = get_orch() if orch is None else orch
    return getattr(orch, "channel_inbox", None) if orch else None


def _phone_chats_refused() -> JSONResponse | None:
    """H435: the inbox holds what was said in the owner's own chats, word for word, so a guest
    who is kept apart from the owner neither reads a thread nor answers in one."""
    return refused_to_guests("the channel inbox holds the owner's chats")


@router.get("/api/channels/inbox/status", dependencies=[Depends(user_guard)])
async def channels_inbox_status():
    """Safe Comms v0: status for the bounded live channel inbox.

    Only telegram/web are considered live reply transports in this wave.
    """
    inbox = _channel_inbox()
    if inbox is None:
        from agents.core.channel_inbox import SUPPORTED_INBOX_CHANNELS
        # Same keys as the live shape, so a client never has to special-case this branch.
        # active_channels/by_channel are empty because nothing is stored — which is the
        # truth here, unlike `channels`, which is the constant vocabulary either way.
        return nocache_json({"enabled": False, "stats": {
            "enabled": False,
            "channels": sorted(SUPPORTED_INBOX_CHANNELS),
            "active_channels": [],
            "by_channel": {},
            "threads": 0,
            "messages": 0,
        }})
    return nocache_json({"enabled": True, "stats": inbox.stats()})


@router.get("/api/channels/inbox", dependencies=[Depends(user_guard)])
async def channels_inbox_list(limit: int = 50):
    """Safe Comms v0: list persisted telegram/web inbox threads. A guest gets none, and
    ``owner_only`` says why (H435)."""
    if _phone_chats_refused() is not None:
        return nocache_json({"threads": [], "owner_only": True})
    inbox = _channel_inbox()
    if inbox is None:
        return nocache_json({"threads": []})
    return nocache_json({"threads": inbox.threads(limit=max(1, min(int(limit or 50), 200)))})


@router.get("/api/channels/inbox/{thread_id}", dependencies=[Depends(user_guard)])
async def channels_inbox_thread(thread_id: str, limit: int = 50):
    """Safe Comms v0: read messages in one persisted inbox thread (H435: the owner's)."""
    refused = _phone_chats_refused()
    if refused is not None:
        return refused
    inbox = _channel_inbox()
    if inbox is None:
        return JSONResponse({"error": "channel inbox unavailable"}, status_code=503)
    thread = inbox.thread(thread_id)
    if thread is None:
        return JSONResponse({"error": "thread not found"}, status_code=404)
    return nocache_json({
        "thread": thread,
        "messages": inbox.messages(thread_id, limit=max(1, min(int(limit or 50), 200))),
    })


@router.post("/api/channels/inbox/{thread_id}/reply", dependencies=[Depends(user_guard)])
async def channels_inbox_reply(thread_id: str, body: ChannelReplyBody):
    """Safe Comms v0: queue a governed reply to a live telegram/web thread.

    Nothing sends here. The reply is executed only if the owner approves the
    task in the existing autonomy decision inbox.
    """
    refused = _phone_chats_refused()
    if refused is not None:
        return refused
    orch = get_orch()
    if orch is None:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    broker = getattr(orch, "channel_replies", None)
    if broker is None:
        from agents.core.channel_reply import ChannelReplyBroker
        # The worker lives on orch.autonomy (autonomy_worker is only ever set by
        # a test double); reading the wrong attribute dropped govern_enqueue so
        # the fallback broker could never queue a reply.
        worker = getattr(orch, "autonomy", None) or getattr(orch, "autonomy_worker", None)
        enqueue = getattr(worker, "govern_enqueue", None)
        broker = ChannelReplyBroker(
            inbox=_channel_inbox(orch),
            enqueue=enqueue,
            channel_manager=getattr(orch, "channel_manager", None),
        )
    result = broker.request(thread_id, body.text, agent=body.agent, source=body.source)
    return nocache_json(result, status_code=200 if result.get("ok") else 422)


@router.get("/api/channels/send-rate-limit", dependencies=[Depends(admin_guard)])
async def channels_send_rate_limit():
    """0.44 read surface: the per-channel OUTBOUND send rate-limiter status —
    configured caps (global + per-channel) and current in-window usage. Reports
    ``enabled: false`` (the default) when no cap is set: sends are unlimited and
    nothing is recorded, so the limiter is byte-identical until an operator opts in
    via JARVIS_CHANNEL_SEND_RATE / JARVIS_CHANNEL_SEND_RATES."""
    from agents.core.channels.send_rate_limit import status_snapshot
    return nocache_json(status_snapshot())


@router.get("/api/channels/deliveries", dependencies=[Depends(admin_guard)])
async def channels_deliveries(limit: int = 50, state: str = ""):
    """H081 — delivery receipts: what happened to each outbound reply (sent, failed,
    partial, unknown, skipped), the counts per state, the chats registered as gone, and
    each channel's connection health (H100). No message text is returned:
    a row carries the channel, the chat it went to, its length and the failure kind,
    and ``kept`` when its reply still waits, encrypted, to be sent again (``resend`` has the limits).
    ``state`` filters to one state (``unknown``, ``failed`` …)."""
    from agents.core.channels import delivery_ledger
    store = delivery_ledger.store()
    if store is None:
        return JSONResponse({"error": "delivery ledger unavailable"}, status_code=503)
    states = (state,) if state in delivery_ledger.STATES else None
    orch = get_orch()
    channels = {}
    manager = getattr(orch, "channel_manager", None) if orch else None
    for cid, ch in (getattr(manager, "channels", None) or getattr(orch, "channels", None) or {}).items():
        reader = getattr(ch, "health_snapshot", None)
        if callable(reader):
            try:
                channels[str(cid)] = reader()
            except Exception:
                channels[str(cid)] = {"state": "unknown"}
    snapshot = store.receipt_snapshot(max(1, min(int(limit or 50), 200)), states=states,
                                      dead_limit=200)
    return nocache_json({**snapshot, "health": channels})


class DeadTargetClearBody(BaseModel):
    channel: str = Field(..., min_length=1, max_length=32)
    target: str = Field(..., min_length=1, max_length=128)


@router.post("/api/channels/dead-targets/clear", dependencies=[Depends(admin_guard)])
async def channels_dead_target_clear(body: DeadTargetClearBody):
    """H081 — lift a chat's "gone" flag so the next reply to it is tried again. The flag
    also lifts by itself when that chat writes to the bot or a send to it succeeds."""
    from agents.core.channels import delivery_ledger
    store = delivery_ledger.store()
    if store is None:
        return JSONResponse({"error": "delivery ledger unavailable"}, status_code=503)
    return nocache_json({"cleared": store.clear_dead(body.channel, body.target)})


class ChannelSendBody(BaseModel):
    channel: str = Field(..., max_length=32)
    #: May be empty only when a file is attached.
    text: str = Field("", max_length=4_000)
    #: One line, sent as the first line of the message (H480 `-s`).
    subject: str = Field("", max_length=200)
    source: str = Field("api", max_length=64)
    #: H018: names this delivery. The same key for the same destination is not sent twice within
    #: 24 hours while an earlier try arrived or may have.
    key: str = Field("", max_length=100)
    #: H480: files on the hub's machine, each in a folder Nerva may send from.
    attachments: list[Annotated[str, Field(min_length=1, max_length=1_024)]] = Field(
        default_factory=list, max_length=MAX_FILES_PER_REPLY)


@router.get("/api/channels/targets", dependencies=[Depends(admin_guard)])
async def channels_targets():
    """H018/H480 — the destinations this hub can send to with no inbound thread first.

    Lists every direct-send channel, whether it is ready and, when it is not, the
    missing piece by name (`no owner chat is configured (autonomy.owner_chat_id)`).
    Unready channels are listed rather than hidden: an empty list would read as "this
    hub cannot send", which is a different and usually wrong diagnosis. ``names`` lists
    the names the owner declared (H062); a send takes one in place of a channel."""
    from agents.core.channels.outbound import configured_names, configured_targets
    orch = get_orch()
    if orch is None:
        return JSONResponse({"error": "no orchestrator on this hub"}, status_code=503)
    return nocache_json({"targets": configured_targets(orch), "names": configured_names(orch)})


@router.post("/api/channels/send", dependencies=[Depends(admin_guard)])
async def channels_send(body: ChannelSendBody):
    """H018/H480 — send one message to a configured destination: a channel id, or a name the
    owner declared (``#dev``, H062).

    Admin-guarded and reversible-tier: a bare outbound message to the owner's own
    channel does not queue for approval, so the IntentLog record is its only trace and
    `audited` is reported back rather than assumed. A reply into a live conversation is
    a different action (`channel.reply`, KERNEL) and does not come through here.

    ``receipt`` says how the words ended, on a 422 too: ``state`` (``sent``, ``already_sent``, ``silent``,
    ``failed``, ``partial``, ``held``, or ``unknown``: it may have arrived), the platform's ids of
    the messages it confirmed, and the end of the chat's number.

    ``attachments`` (H480) go only to the owner's private chat, after the file policy of
    ``media_delivery`` and, when it is on, the Action Kernel. One that may not leave sends
    nothing (422). 502: the channel did not take everything; the reason says what arrived."""
    from agents.core.channels.outbound import send_to_target
    orch = get_orch()
    if orch is None:
        return JSONResponse({"error": "no orchestrator on this hub"}, status_code=503)
    result = await send_to_target(orch, body.channel, body.text, subject=body.subject, source=body.source,
                                  key=body.key, attachments=body.attachments)
    if not result.get("ok"):
        return JSONResponse({"error": result.get("reason", "send refused"), **result},
                            status_code=502 if "partial" in result else 422)
    return nocache_json(result)
