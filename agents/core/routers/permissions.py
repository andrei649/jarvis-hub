"""Permission ledger routes — read the consent ledger, narrow a grant.

``GET /api/permissions`` (user-guarded) is the ledger snapshot: flag state,
grants (active, consumed, revoked, expired, never), the built-in default-deny
list and the recent audit rows. ``POST /api/permissions/{id}/revoke``
(user-guarded) narrows one grant — narrowing needs no approval. There is no
widening route on purpose: a grant is widened only by the owner deciding the
``permission.grant`` task in the decision inbox (``PermissionLedger.request`` →
governed intake → ``apply_grant`` from the approved task's execution).

``/api/permissions/chat-edits`` (H066, H192) is the timed mode the frame of the desktop
shows on every page: file edits without asking in one chat, inside one folder, for 15, 30
or 60 minutes. ``GET`` reports the running ones with their folder and end, the cards that
wait, and whether the open chat may ask. ``POST`` files the ``permission.grant`` card and
grants nothing. ``POST …/{task_id}/decision`` is the owner's answer to that card, the same
decision the inbox records, and applies it at once instead of at the next tick. Ending one
is the ordinary revoke.

``/api/permissions/command-rules`` (H482) is for terminal commands that run without asking,
one narrow class at a time, until the owner revokes them. ``GET`` (admin: it shows commands)
reports the rules, the cards that wait and what the signed history of the owner's approvals
suggests. ``POST`` files a ``permission.grant`` card and grants nothing: the owner answers it
in the decision inbox like any other.

``/api/permissions/voices`` (H525) is for a voice that can sound like a person. ``GET`` (admin: it names
recordings and programs) reports every voice the hub knows with its class, its consent and the history of
consents, and one more when ``?voice=`` names it. ``POST`` files a ``permission.grant`` card and grants nothing.
Revoking is the ordinary revoke.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from agents.core.app_state import get_orch
from agents.core.permission_ledger import PermissionLedger, PermissionRequestError
from agents.core.routers._deps import admin_guard, owner_web_principal, user_guard
from agents.core.web_helpers import error_json, nocache_json

router = APIRouter(tags=["permissions"])

_default: PermissionLedger | None = None
_build_lock = threading.Lock()


def _build_default() -> PermissionLedger:
    global _default
    with _build_lock:
        if _default is None:
            _default = PermissionLedger()
        return _default


async def _get_ledger() -> PermissionLedger:
    """The orchestrator-bound ledger when web.py attached one, else a process-wide
    default at ``data_path('permissions.db')`` (built off the loop, once)."""
    orch = get_orch()
    bound = getattr(orch, "permission_ledger", None) if orch is not None else None
    if isinstance(bound, PermissionLedger):
        return bound
    if _default is not None:
        return _default
    return await asyncio.to_thread(_build_default)


@router.get("/api/permissions", dependencies=[Depends(user_guard)])
async def permissions_snapshot():
    """The consent ledger: grants, default-deny list, audit tail. A guest reads that a
    permission exists, not the owner's folders and commands in it (H435)."""
    from agents.core.session_access import without_words

    ledger = await _get_ledger()
    return nocache_json(without_words(await asyncio.to_thread(ledger.snapshot), "terms", "detail"))


class ChatEditsBody(BaseModel):
    session_id: str = Field(max_length=256)
    folder: str = Field(max_length=1024)
    minutes: int


class ChatEditsDecisionBody(BaseModel):
    action: Literal["accept", "reject"]


def _chat_edits():
    return getattr(getattr(get_orch(), "autonomy", None), "chat_edits", None)


def _refused(reason: str, message: str, status: int = 409):
    return nocache_json({"ok": False, "reason": reason, "message": message}, status_code=status)


@router.get("/api/permissions/chat-edits", dependencies=[Depends(user_guard)])
async def chat_edits_state(session_id: str = ""):
    """The timed file-edit permissions running now, the ones waiting, and this chat's offer.
    A guest reads that one runs and until when, not in which chat and folder of the owner's
    (H435)."""
    from agents.core.autonomy.chat_edits import REFUSALS
    from agents.core.session_access import without_words

    edits = _chat_edits()
    if edits is None or len(session_id) > 256:
        return _refused("unavailable", REFUSALS["unavailable"], 503)
    await edits.load(session_id)
    return nocache_json({"ok": True, **without_words(
        await asyncio.to_thread(edits.state, session_id), "session_id", "chat", "folder", "folders", "title")})


@router.post("/api/permissions/chat-edits", dependencies=[Depends(owner_web_principal)])
async def chat_edits_request(body: ChatEditsBody):
    """File the card that asks for it. Nothing is allowed until the owner approves the card."""
    from agents.core.autonomy.chat_edits import REFUSALS, ChatEditRefused

    edits = _chat_edits()
    if edits is None:
        return _refused("unavailable", REFUSALS["unavailable"], 503)
    await edits.load(body.session_id)
    try:
        # On the loop: the intake schedules the card's notification there.
        task_id = edits.request(body.session_id, body.folder, body.minutes)
    except ChatEditRefused as exc:
        return _refused(exc.reason, str(exc))
    return nocache_json({"ok": True, "task_id": task_id})


@router.post("/api/permissions/chat-edits/{task_id}/decision", dependencies=[Depends(owner_web_principal)])
async def chat_edits_decide(task_id: int, body: ChatEditsDecisionBody):
    """The owner's answer to one of these cards, applied at once."""
    from agents.core.autonomy.queue import TaskQueueError, decision_refusal

    edits, orch = _chat_edits(), get_orch()
    if edits is None or not any(task.id == task_id for task in edits.waiting()):
        return _refused("not_waiting", "This request is no longer waiting for an answer.", 404)
    try:
        await orch.autonomy.apply_decision(task_id, body.action, decided_by="admin")
    except TaskQueueError as exc:
        told = decision_refusal(exc)
        if told is not None:
            return error_json(exc, 409, told["detail"], extra={"reason": told["reason"]})
        return error_json(exc, 409, "decision could not be applied")
    if body.action == "accept":
        await orch.autonomy.tick(limit=1, task_id=task_id)
    task = orch.autonomy_queue.get(task_id)
    result = task.result if isinstance(task.result, dict) else {}
    return nocache_json({"ok": True, "status": task.status,
                         "applied": task.status == "done" and result.get("status") == "ok",
                         "expires_at": result.get("expires_at")})


class CommandRuleBody(BaseModel):
    pattern: str = Field(max_length=4000)
    target: str = Field(default="local-host", max_length=64)
    agent: str = Field(default="jarvis", max_length=64)
    folder: str = Field(default="", max_length=1024)


def _command_rules():
    return getattr(getattr(get_orch(), "autonomy", None), "command_rules", None)


@router.get("/api/permissions/command-rules", dependencies=[Depends(admin_guard)])
async def command_rules_state():
    """The command rules in force, the ones waiting for the owner, and the suggested ones."""
    from agents.core.autonomy.command_rules import REFUSALS, CommandRuleRefused

    rules = _command_rules()
    if rules is None:
        return _refused("unavailable", REFUSALS["unavailable"], 503)
    try:
        return nocache_json({"ok": True, **await asyncio.to_thread(rules.state)})
    except CommandRuleRefused as exc:
        return _refused(exc.reason, str(exc), 503)


@router.post("/api/permissions/command-rules", dependencies=[Depends(owner_web_principal)])
async def command_rules_request(body: CommandRuleBody):
    """File the card that asks for one rule. Nothing runs without asking until it is approved."""
    from agents.core.autonomy.command_rules import REFUSALS, CommandRuleRefused

    rules = _command_rules()
    if rules is None:
        return _refused("unavailable", REFUSALS["unavailable"], 503)
    try:
        # On the loop: the intake schedules the card's notification there.
        task_id = rules.request(body.pattern, body.target, body.agent, body.folder)
    except CommandRuleRefused as exc:
        return _refused(exc.reason, str(exc))
    return nocache_json({"ok": True, "task_id": task_id,
                         "title": get_orch().autonomy_queue.get(task_id).title})


class VoiceConsentBody(BaseModel):
    voice: str = Field(min_length=1, max_length=200)
    #: The digest ``GET`` showed for that voice: a voice that changed since is not asked for.
    key: str = Field(max_length=64)


@router.get("/api/permissions/voices", dependencies=[Depends(admin_guard)])
async def voice_consents_state(voice: str = ""):
    """Every voice this hub knows: what it is, whether it may be spoken, and the consents so far."""
    from agents.core.voice import voice_consent

    if len(voice) > 200:
        return _refused("too_long", voice_consent.REFUSALS["too_long"], 422)
    try:
        return nocache_json({"ok": True, **await asyncio.to_thread(voice_consent.state, get_orch(), voice)})
    except voice_consent.ConsentRefused as exc:
        return _refused(exc.reason, str(exc), 503)


@router.post("/api/permissions/voices", dependencies=[Depends(owner_web_principal)])
async def voice_consents_request(body: VoiceConsentBody):
    """File the card that asks for one voice. It is not spoken until the owner approves the card."""
    from agents.core.voice import voice_consent

    try:
        terms = await asyncio.to_thread(voice_consent.prepare, body.voice, body.key)
        # On the loop: the intake schedules the card's notification there.
        task_id = voice_consent.request(get_orch(), terms)
    except voice_consent.ConsentRefused as exc:
        return _refused(exc.reason, str(exc), 503 if exc.reason == "unavailable" else 409)
    return nocache_json({"ok": True, "task_id": task_id, "title": get_orch().autonomy_queue.get(task_id).title})


@router.post("/api/permissions/{grant_id}/revoke", dependencies=[Depends(user_guard)])
async def permissions_revoke(grant_id: str):
    """Narrow one grant. ``never`` rows are immutable (409); unknown ids are 404."""
    ledger = await _get_ledger()
    if len(grant_id) > 64:
        return nocache_json({"ok": False, "reason": "invalid_grant_id"}, status_code=400)
    try:
        grant = await asyncio.to_thread(ledger.revoke, grant_id, by="hud")
    except KeyError:
        return nocache_json({"ok": False, "reason": "unknown_grant"}, status_code=404)
    except PermissionRequestError as exc:
        return nocache_json({"ok": False, "reason": exc.reason}, status_code=409)
    return nocache_json({"ok": True, "grant": grant.as_dict()})
