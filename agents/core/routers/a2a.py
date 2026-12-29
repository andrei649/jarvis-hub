"""Agent-to-Agent (A2A) endpoints (H16.2) — extracted from web.py (CLN-3).

Opt-in, allowlisted, approval-gated. The public routes (agent card, inbound task, what
became of a task) authenticate by peer HMAC, not a user token; management routes are
admin-gated.
"""

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from agents.core.routers._deps import admin_guard, audit_door, origin_host

from agents.core.security.log_redaction import scrub_record
from agents.core.web_helpers import nocache_json, shown_json


router = APIRouter(tags=["a2a"])

_a2a_registry = None


def _get_a2a_registry():
    global _a2a_registry
    if _a2a_registry is None:
        from agents.core.a2a import get_registry
        _a2a_registry = get_registry()
    return _a2a_registry


def _reachable(request: Request) -> bool:
    """Whether A2A answers this caller at all (H563): it came through A2A's own port, which
    has checked, or the hub's port is A2A's and may answer this address."""
    from agents.core import a2a_listener

    if request.scope.get(a2a_listener.OWN_PORT_KEY):
        return True
    arrived_at = (request.scope.get("server") or ("",))[0] or ""
    return a2a_listener.answers_on_the_hub(origin_host(request), arrived_at, _get_a2a_registry)


def _door_closed() -> bool:
    """H676: whether the owner refuses what would wait for them from another agent."""
    from agents.core.app_state import get_orch
    from agents.core.kernel.binding import unattended_policy
    from agents.core.kernel.unattended import DENY, named_door, with_policy

    return with_policy(named_door("a2a"), unattended_policy(get_orch())).disposition == DENY


async def _peers_changed() -> None:
    from agents.core import a2a_listener

    await a2a_listener.peers_changed()


def _tasks():
    """What becomes of a peer's tasks (H246), or None while the hub is starting."""
    from agents.core.app_state import get_orch

    return getattr(get_orch(), "a2a_tasks", None)


def _outbound():
    """What this hub asks of other agents (H246), or None while it is starting."""
    from agents.core.app_state import get_orch

    return getattr(get_orch(), "a2a_outbound", None)


def _secret_broker():
    from agents.core.app_state import get_orch

    orch = get_orch()
    return getattr(orch, "secret_broker", None) if orch is not None else None


class A2APeerBody(BaseModel):
    peer_id: str = Field(..., max_length=128)
    name: str = Field("", max_length=128)


class A2ACardBody(BaseModel):
    name: str = Field("jarvis", max_length=128)
    capabilities: list[str] = Field(default_factory=list)


class A2ADecisionBody(BaseModel):
    approve: bool


class A2APeerPolicyBody(BaseModel):
    """The owner's switches for a peer (H563): suspend it without revoking its credential,
    and how many tasks it may send in one conversation (1-20)."""
    model_config = ConfigDict(extra="forbid", strict=True)
    allowed: Optional[bool] = None
    turn_cap: Optional[int] = Field(None, ge=1, le=20)


async def _read_capped(request: Request, cap: int) -> Optional[bytes]:
    """The request body, or None once it is larger than *cap* bytes (H563): a stated
    ``Content-Length`` over the cap is refused unread, and a body without one stops being
    read past the cap, so a stranger cannot make the hub buffer more than *cap*."""
    declared = request.headers.get("content-length", "").strip()
    if declared.isascii() and declared.isdigit() and (len(declared) > 15 or int(declared) > cap):
        return None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > cap:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def _audit(action: str, preview: str) -> None:
    """One line in the signed, hash-chained audit log per A2A exchange (H563). Never the
    task's text: the peer, the task id, the outcome and the size only."""
    import logging
    import time

    from agents.core.app_state import get_orch

    orch = get_orch()
    audit_log = getattr(orch, "audit", None) if orch is not None else None
    if audit_log is None:
        return
    from agents.core.security.types import SecurityEvent, SecurityEventType

    try:
        await asyncio.to_thread(audit_log.log, SecurityEvent(
            event_type=SecurityEventType.AUDIT_LOG, timestamp=time.time(),
            content_preview=preview[:500], action_taken=action))
    except Exception:  # noqa: BLE001 - the exchange already happened; say so in the log
        logging.getLogger("jarvis.a2a").warning("an A2A audit line could not be written (%s)", action)


class A2AAskBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=16_000)
    agent: str = Field("", max_length=64)
    context_id: str = Field("", max_length=128)


class A2ACallbackBody(BaseModel):
    """Where a peer is told by itself what became of its tasks (H121); an empty address ends it."""
    url: str = Field("", max_length=2048)
    allow_lan: bool = False


class A2AAnswerBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=20_000)


class A2AOutboundBody(BaseModel):
    """Where and how this hub calls a peer (G14). The token is stored in the secret store. With
    ``known_as`` the peer is another Nerva: the id this hub has there, and the token is the
    shared secret that signs each task (H246)."""
    url: str = Field(..., max_length=2048)
    token: Optional[str] = Field(None, max_length=4096)
    keep_token: bool = False
    allow_lan: bool = False
    timeout: int = Field(60, ge=5, le=90)
    capabilities: list[str] = Field(default_factory=list, max_length=20)
    tenant: str = Field("", max_length=128)
    known_as: str = Field("", max_length=128)


@router.get("/.well-known/agent-card")
async def a2a_agent_card(request: Request):
    """Public: our advertised, signed Agent Card — only when A2A is enabled and answers
    the caller's address (H563)."""
    from agents.core.a2a import a2a_enabled
    if not a2a_enabled() or not _reachable(request):
        return nocache_json({"error": "a2a disabled"}, status_code=404)
    return nocache_json(_get_a2a_registry().agent_card())


@router.get("/.well-known/agent-card.json")
async def a2a_agent_card_v1(request: Request):
    """The same card in the shape of A2A v1.0, which other agents' ``discover`` reads (H246). It names no JSON-RPC
    address: this hub takes signed tasks at ``/api/a2a/task``."""
    from agents.core.a2a import a2a_enabled
    if not a2a_enabled() or not _reachable(request):
        return nocache_json({"error": "a2a disabled"}, status_code=404)
    card = _get_a2a_registry().agent_card()
    can = [str(word) for word in card.get("capabilities") or []]
    return nocache_json({
        "name": str(card.get("name") or "jarvis"), "description": "A Nerva hub. It takes signed tasks, and its owner decides about each.",
        "version": str(card.get("version") or "1.0"), "supportedInterfaces": [],
        "capabilities": {"streaming": False, "pushNotifications": False, "stateTransitionHistory": False,
                         "extendedAgentCard": False},
        "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"],
        "skills": [{"id": word, "name": word, "description": word, "tags": [word]} for word in can]})


@router.post("/api/a2a/task")
async def a2a_receive_task(request: Request):
    """Inbound peer task. Authenticated by the peer's HMAC signature (not a user
    token); off unless enabled; verified tasks land in the inbox for approval."""
    from agents.core.a2a import MAX_BODY_BYTES, a2a_enabled
    from agents.core.a2a_listener import OWN_PORT_KEY
    if not a2a_enabled() or not _reachable(request):
        return nocache_json({"error": "a2a disabled"}, status_code=404)
    from agents.core import idempotency

    refusal = idempotency.check_header(request)
    if refusal is not None:
        return refusal
    peer_id = request.headers.get("x-a2a-peer", "")
    signature = request.headers.get("x-signature-256", "")
    # H563 review m4: a peer that sends both signs "<timestamp>.<nonce>." + body.
    stamp = request.headers.get("x-a2a-timestamp")
    nonce = request.headers.get("x-a2a-nonce")
    if (stamp is None or nonce is None) and request.scope.get(OWN_PORT_KEY):
        # H563: on A2A's own port every task is bound to a moment. Said before anyone is
        # identified, so it tells a stranger nothing about the peers.
        audit_door(request, "a2a", ok=False, supplied=bool(signature))
        return nocache_json({"error": "timestamp_required"}, status_code=401)
    raw = await _read_capped(request, MAX_BODY_BYTES)
    if raw is None:                       # H563: refused unread, before anyone is identified
        return nocache_json({"error": "too_large"}, status_code=413)
    registry = _get_a2a_registry()
    # H659: a peer's retry of a task it already sent returns the first receipt, and no
    # second inbox row. The key is reserved only for an authenticated peer, in its scope.
    started = idempotency.Begin()
    if registry.verify_peer(peer_id, raw, signature, timestamp=stamp, nonce=nonce):
        started = await asyncio.to_thread(idempotency.begin, request, f"a2a:{peer_id}", raw)
        if started.refusal is not None:
            return started.refusal
        if started.replay is not None:
            return idempotency.replayed(started.replay.ref or {})
    try:
        receipt = registry.receive_task(peer_id, raw, signature, timestamp=stamp, nonce=nonce,
                                        closed=_door_closed())
    except PermissionError as exc:
        if started.claim is not None:
            started.claim.release()
        status = getattr(exc, "status", None)
        if status in (403, 409, 413, 429):
            # An authenticated peer refused by the owner's policy (H563 A2ARefused): it
            # may know why, and the refusal is audited.
            reason = str(getattr(exc, "reason", "refused"))
            await _audit("a2a_inbound_refused", f"peer={peer_id} reason={reason} bytes={len(raw)}")
            response = nocache_json({"error": reason}, status_code=status)
            if status == 429:
                response.headers["Retry-After"] = "60"
            return response
        # Unknown peer or bad signature — fail closed without leaking which.
        audit_door(request, "a2a", ok=False, supplied=bool(signature))   # H512
        return nocache_json({"error": "rejected"}, status_code=401)
    except ValueError:
        if started.claim is not None:
            started.claim.release()
        return nocache_json({"error": "invalid task body"}, status_code=400)
    except BaseException:
        if started.claim is not None:
            started.claim.release()
        raise
    refusal = await _ask_the_owner(peer_id, receipt["id"], len(raw))
    if refusal is not None:
        if started.claim is not None:
            started.claim.release()
        return refusal
    if started.claim is not None:
        await asyncio.to_thread(started.claim.done, {k: receipt.get(k) for k in ("id", "status", "accepted")})
    audit_door(request, "a2a", ok=True)
    await _audit("a2a_inbound", f"peer={peer_id} task={receipt.get('id')} status=pending bytes={len(raw)}")
    return nocache_json(receipt)


async def _ask_the_owner(peer_id: str, task_id: str, size: int):
    """Put an accepted task before the owner as a card (H246). A task that cannot be put there is taken out again,
    and the peer hears that it was not taken."""
    from agents.core.a2a_tasks import A2ATaskError
    from agents.core.autonomy.queue import TaskQueueError, UnattendedRefused, intake_refusal

    tasks = _tasks()
    if tasks is None:                     # the hub is still starting: the task waits in the inbox alone
        return None
    try:
        tasks.file(task_id)
        return None
    except UnattendedRefused:
        reason, status = "inbox_full", 429
    except TaskQueueError as exc:
        reason, status = str(intake_refusal(exc)["reason"]), 503
    except A2ATaskError as exc:
        reason, status = exc.reason, exc.status
    except Exception:  # noqa: BLE001 - whatever it was, the owner was not asked
        import logging

        logging.getLogger("jarvis.a2a").warning("a peer's task could not be put before the owner", exc_info=True)
        reason, status = "approval_queue_unavailable", 503
    _get_a2a_registry().forget(task_id)
    await _audit("a2a_inbound_refused", f"peer={peer_id} reason={reason} bytes={size}")
    response = nocache_json({"error": reason}, status_code=status)
    response.headers["Retry-After"] = "60"
    return response


@router.post("/api/a2a/task/state")
async def a2a_task_state(request: Request):
    """What became of a peer's own tasks (H246). Signed like a task, always with timestamp and nonce."""
    return await _peer_asks(request, lambda tasks, peer_id, asked: tasks.told(peer_id, asked))


@router.post("/api/a2a/task/cancel")
async def a2a_task_cancel(request: Request):
    """A peer takes its own tasks back (H121): the card is withdrawn, or the agent stops. The answer says what
    became of each, so one that was answered already is still answered."""
    return await _peer_asks(request, lambda tasks, peer_id, asked: tasks.cancel(peer_id, asked))


@router.post("/api/a2a/task/answer")
async def a2a_task_answer(request: Request):
    """Another Nerva tells what became of a task this hub gave it (H121), signed with the secret of that peer."""
    from agents.core.a2a import a2a_enabled
    if not a2a_enabled() or not _reachable(request):
        return nocache_json({"error": "a2a disabled"}, status_code=404)
    signature = request.headers.get("x-signature-256", "")
    raw = await _read_capped(request, 200_000)
    if raw is None:
        return nocache_json({"error": "too_large"}, status_code=413)
    outbound = _outbound()
    about = None if outbound is None else await asyncio.to_thread(
        outbound.hear, request.headers.get("x-a2a-peer", ""), raw, signature,
        timestamp=request.headers.get("x-a2a-timestamp"), nonce=request.headers.get("x-a2a-nonce"))
    if about is None:
        audit_door(request, "a2a", ok=False, supplied=bool(signature))
        return nocache_json({"error": "rejected"}, status_code=401)
    return nocache_json({"ok": True, "tasks": about})


async def _peer_asks(request: Request, answer):
    """A peer's signed request about its own tasks: ``answer(tasks, peer id, the ids it named)``."""
    from agents.core import estop
    from agents.core.a2a import a2a_enabled
    if not a2a_enabled() or not _reachable(request):
        return nocache_json({"error": "a2a disabled"}, status_code=404)
    peer_id, signature = request.headers.get("x-a2a-peer", ""), request.headers.get("x-signature-256", "")
    raw = await _read_capped(request, 4_000)
    if raw is None:
        return nocache_json({"error": "too_large"}, status_code=413)
    registry = _get_a2a_registry()
    try:
        asked = registry.admit_question(peer_id, raw, signature, timestamp=request.headers.get("x-a2a-timestamp"),
                                        nonce=request.headers.get("x-a2a-nonce"))
    except PermissionError as exc:
        status = getattr(exc, "status", None)
        if status in (403, 409, 429):
            response = nocache_json({"error": str(getattr(exc, "reason", "refused"))}, status_code=status)
            if status == 429:
                response.headers["Retry-After"] = "60"
            return response
        audit_door(request, "a2a", ok=False, supplied=bool(signature))
        return nocache_json({"error": "rejected"}, status_code=401)
    except ValueError:
        return nocache_json({"error": "invalid task body"}, status_code=400)
    tasks = _tasks()
    if tasks is None or estop.is_engaged():        # nothing leaves a stopped hub
        return nocache_json({"error": "estop_engaged" if tasks is not None else "approval_queue_unavailable"}, status_code=503)
    return nocache_json({"tasks": answer(tasks, peer_id, asked)})


@router.get("/api/a2a/peers", dependencies=[Depends(admin_guard)])
async def a2a_list_peers():
    """The peers, and where they reach this hub (H563): the address in effect and why."""
    from agents.core import a2a_listener

    return shown_json({"peers": _get_a2a_registry().list_peers(),
                       "listener": a2a_listener.status(_get_a2a_registry)})


@router.post("/api/a2a/peers", dependencies=[Depends(admin_guard)])
async def a2a_add_peer(body: A2APeerBody):
    """Allowlist a peer; the shared secret is returned ONCE."""
    try:
        peer = _get_a2a_registry().add_peer(body.peer_id, name=body.name)
    except ValueError:
        return nocache_json({"error": "peer_id is required"}, status_code=400)
    await _peers_changed()
    return nocache_json({**scrub_record(peer), "secret": peer["secret"]})      # H495: the secret, this once


@router.delete("/api/a2a/peers/{peer_id}", dependencies=[Depends(admin_guard)])
async def a2a_remove_peer(peer_id: str):
    ok = _get_a2a_registry().remove_peer(peer_id, secret_broker=_secret_broker())
    await _peers_changed()
    return nocache_json({"ok": ok}, status_code=200 if ok else 404)


@router.post("/api/a2a/peers/{peer_id}/policy", dependencies=[Depends(admin_guard)])
async def a2a_set_peer_policy(peer_id: str, body: A2APeerPolicyBody):
    """Suspend or allow an authenticated peer, and set its per-conversation turn cap (H563)."""
    try:
        result = _get_a2a_registry().set_peer_policy(peer_id, allowed=body.allowed, turn_cap=body.turn_cap)
    except KeyError:
        return nocache_json({"error": "unknown peer"}, status_code=404)
    except ValueError:
        return nocache_json({"error": "invalid_turn_cap"}, status_code=400)
    await _peers_changed()
    await _audit("a2a_peer_policy", f"peer={peer_id} allowed={result['allowed']} turn_cap={result['turn_cap']}")
    return nocache_json(result)


@router.put("/api/a2a/peers/{peer_id}/callback", dependencies=[Depends(admin_guard)])
async def a2a_set_peer_callback(peer_id: str, body: A2ACallbackBody):
    """Tell a peer by itself what became of its tasks, at the address its owner asked for (H121)."""
    try:
        result = _get_a2a_registry().set_callback(peer_id, body.url, allow_lan=body.allow_lan)
    except KeyError:
        return nocache_json({"error": "unknown peer"}, status_code=404)
    except ValueError as exc:
        return nocache_json({"error": str(exc) if str(exc).replace("_", "").isalnum() else "invalid"}, status_code=400)
    await _audit("a2a_peer_callback", f"peer={peer_id} set={result['callback'] is not None}")
    return nocache_json(result)


@router.put("/api/a2a/peers/{peer_id}/outbound", dependencies=[Depends(admin_guard)])
async def a2a_set_peer_outbound(peer_id: str, body: A2AOutboundBody):
    """Let this hub call the peer (G14): URL, optional bearer token, LAN opt-in, tags.

    A LAN address is refused unless ``allow_lan`` is set, and then only as a private IP
    literal or ``localhost``; an internet peer must use https. The token is never echoed."""
    try:
        result = _get_a2a_registry().set_outbound(
            peer_id, body.url, token=body.token or None, keep_token=body.keep_token,
            allow_lan=body.allow_lan, timeout=body.timeout, capabilities=body.capabilities,
            tenant=body.tenant, secret_broker=_secret_broker(), known_as=body.known_as)
    except KeyError:
        return nocache_json({"error": "unknown peer"}, status_code=404)
    except ValueError as exc:
        reason = str(exc) if str(exc).replace("_", "").isalnum() else "invalid"
        status = 503 if reason == "secret_store_unavailable" else 400
        return nocache_json({"error": reason}, status_code=status)
    return nocache_json(result)


@router.delete("/api/a2a/peers/{peer_id}/outbound", dependencies=[Depends(admin_guard)])
async def a2a_clear_peer_outbound(peer_id: str):
    ok = _get_a2a_registry().clear_outbound(peer_id, secret_broker=_secret_broker())
    return nocache_json({"ok": ok}, status_code=200 if ok else 404)


@router.post("/api/a2a/card", dependencies=[Depends(admin_guard)])
async def a2a_set_card(body: A2ACardBody):
    return nocache_json(_get_a2a_registry().set_card(body.name, body.capabilities))


@router.get("/api/a2a/inbox", dependencies=[Depends(admin_guard)])
async def a2a_inbox(status: Optional[str] = None, raw: bool = False):
    """The inbox with each task's cleaned, framed ``view``; the peer's raw ``task`` only
    with ``?raw=true`` (H563 review m6). ``outcome`` says what became of it (H246)."""
    tasks = _tasks()
    return nocache_json({"inbox": tasks.inbox(status, raw=raw) if tasks is not None
                         else _get_a2a_registry().list_inbox(status, raw=raw)})


@router.post("/api/a2a/inbox/{task_id}/decide", dependencies=[Depends(admin_guard)])
async def a2a_decide(task_id: str, body: A2ADecisionBody):
    """Yes or no to a peer's task. A yes lets an agent answer it as a guest (H246); a yes to one that failed
    lets it try again; a no to one the owner took ends it."""
    from agents.core.a2a_tasks import A2ATaskError

    tasks = _tasks()
    try:
        decided = (await tasks.decide(task_id, body.approve) if tasks is not None
                   else _get_a2a_registry().decide(task_id, body.approve))
    except (A2ATaskError, ValueError) as exc:
        for reason in ("request_expired", "kernel_refused"):
            if str(exc) == reason:
                return nocache_json({"error": reason, "reason": reason}, status_code=409)
        return nocache_json({"error": "task not found or already decided"}, status_code=404)
    await _audit("a2a_inbound_decided", f"peer={decided.get('peer_id')} task={task_id} approved={body.approve}")
    return nocache_json(decided)


@router.post("/api/a2a/inbox/{task_id}/take", dependencies=[Depends(admin_guard)])
async def a2a_take(task_id: str):
    """Put a peer's task into a chat of the owner's; nothing goes to the peer until the owner answers (H246)."""
    from agents.core.a2a_tasks import A2ATaskError

    tasks = _tasks()
    if tasks is None:
        return nocache_json({"error": "not initialized"}, status_code=503)
    try:
        row = await tasks.take(task_id)
    except A2ATaskError as exc:
        return nocache_json({"error": exc.reason, "reason": exc.reason}, status_code=exc.status)
    await _audit("a2a_inbound_taken", f"peer={row.get('peer_id')} task={task_id}")
    return nocache_json({"ok": True, "session_id": row["taken"]})


@router.post("/api/a2a/inbox/{task_id}/answer", dependencies=[Depends(admin_guard)])
async def a2a_answer(task_id: str, body: A2AAnswerBody):
    """Send the owner's answer to a task they took (H246)."""
    from agents.core.a2a_tasks import A2ATaskError

    tasks = _tasks()
    if tasks is None:
        return nocache_json({"error": "not initialized"}, status_code=503)
    try:
        await asyncio.to_thread(tasks.answer, task_id, body.text)
    except A2ATaskError as exc:
        return nocache_json({"error": exc.reason, "reason": exc.reason}, status_code=exc.status)
    return nocache_json({"ok": True})


@router.post("/api/a2a/inbox/{task_id}/stop", dependencies=[Depends(admin_guard)])
async def a2a_stop(task_id: str):
    """End the answer an agent is writing to a peer's task (H246)."""
    tasks = _tasks()
    return nocache_json({"ok": True, "stopped": bool(tasks is not None and tasks.stop(task_id))})


@router.get("/api/a2a/sent", dependencies=[Depends(admin_guard)])
async def a2a_sent():
    """The tasks this hub gave to other Nervas, and what came back (H246)."""
    from agents.core.a2a_sent import why_text

    outbound = _outbound()
    rows = outbound.sent.rows() if outbound is not None else []
    return shown_json({"sent": [{**{key: row.get(key) for key in (
        "key", "peer_id", "peer", "text", "context_id", "card", "state", "problem", "reply", "sent_at", "over_at")},
        "why": why_text(row["why"]) if row.get("why") else ""} for row in rows]})


@router.post("/api/a2a/peers/{peer_id}/ask", dependencies=[Depends(admin_guard)])
async def a2a_ask(peer_id: str, body: A2AAskBody):
    """The owner's own message to a peer (H478): what it has become; ``GET /api/a2a/sent`` has the answer later."""
    outbound = _outbound()
    if outbound is None:
        return nocache_json({"error": "not initialized"}, status_code=503)
    try:
        row = await outbound.ask(peer_id, body.text, agent=body.agent, context_id=body.context_id)
    except ValueError as exc:
        reason = str(exc)
        return nocache_json({"error": reason, "reason": reason},
                            status_code=404 if reason in ("unknown_peer", "peer_not_configured") else 409)
    return shown_json({"ok": True, "key": row.get("key"), "state": row.get("state"), "context_id": row.get("context_id")})


@router.delete("/api/a2a/sent/{key}", dependencies=[Depends(admin_guard)])
async def a2a_withdraw(key: str):
    """Cancel a task that is not over, at the peer too; take one that is over off the list (H562)."""
    outbound = _outbound()
    if outbound is None or not outbound.sent.cancel(key):
        return nocache_json({"error": "unknown_task"}, status_code=404)
    return nocache_json({"ok": True})
