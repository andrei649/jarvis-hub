"""H385: the owner's Nous Portal account, step by step: allow, sign in, model, try, use, withdraw.
H041: its hosted tools and the proxy for local programs, each turned on by itself."""

import asyncio

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from agents.core import portal_uses, session_runtime
from agents.core.app_state import get_orch
from agents.core.llm import cloud_ledger, nous_gateway, nous_portal, nous_proxy
from agents.core.llm import selection_guards as sg
from agents.core.routers._deps import admin_guard
from agents.core.routers.integrations_setup import WRITE_GUARDS
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["integrations"])
BASE = "/api/admin/nous-portal"
_READ = [Depends(admin_guard)]


def _refused(exc: nous_portal.PortalError) -> JSONResponse:
    text = str(exc)
    return nocache_json({"error": text[:1].upper() + text[1:], "reason": exc.reason}, status_code=exc.status)


def _blocked(orch, model: str | None) -> str:
    """Why a message could not be sent with the account now although every step is done, or ""."""
    if not model:
        return ""
    allowed = session_runtime._setting(orch, session_runtime.CLOUD_SETTING, False) is True
    return session_runtime.cloud_problem(getattr(orch, "llm_router", None), nous_portal.PROVIDER, model,
                                         allowed=allowed) or ""


def _view() -> dict:
    orch, found = get_orch(), nous_portal.status()
    model = (found["model"] or {}).get("id")
    return {**found, "places": portal_uses.places(), "blocked": _blocked(orch, model) if found["step"] in ("try", "use") else "",
            "choose_with": f"/model {nous_portal.PROVIDER}:{model}" if model else None}


@router.get(BASE, dependencies=_READ)
async def portal_status():
    """Where the flow stands, the text to agree to, and where the account is used. Contacts nobody."""
    try:
        return nocache_json(await asyncio.to_thread(_view))
    except nous_portal.PortalError as exc:
        return _refused(exc)


class Allow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    #: The digest of the text that was shown; another text is not agreed to.
    revision: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")


@router.post(BASE + "/allow", dependencies=WRITE_GUARDS)
async def portal_allow(body: Allow):
    try:
        await asyncio.to_thread(nous_portal.allow, body.revision)
        return nocache_json(await asyncio.to_thread(_view))
    except nous_portal.PortalError as exc:
        return _refused(exc)


@router.post(BASE + "/login", dependencies=WRITE_GUARDS)
async def portal_login():
    try:
        return nocache_json(await asyncio.to_thread(nous_portal.start_login))
    except nous_portal.PortalError as exc:
        return _refused(exc)


class Poll(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    login_id: StrictStr = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


@router.post(BASE + "/poll", dependencies=WRITE_GUARDS)
async def portal_poll(body: Poll):
    try:
        result = await asyncio.to_thread(nous_portal.poll_login, body.login_id)
        if result["state"] == "complete":
            await asyncio.to_thread(nous_portal.audit, "Signed in to Nous Portal for chat", "nous_portal_signed_in")
        return nocache_json(result)
    except nous_portal.PortalError as exc:
        return _refused(exc)


@router.get(BASE + "/models", dependencies=_READ)
async def portal_models():
    """The account's own list of chat models, with context and price. Asks the portal."""
    try:
        return nocache_json({"models": await nous_portal.models()})
    except nous_portal.PortalError as exc:
        return _refused(exc)


class ModelChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: StrictStr = Field(min_length=1, max_length=256)
    confirm_expensive: StrictBool = False


def _cost(row: dict) -> list[sg.Finding]:
    """H378's question about the price, from the account's own list."""
    line, choice = sg._cost_line(), sg.Choice(setting="nous-portal model", provider=nous_portal.PROVIDER, model=row["id"])
    if row["input"] is None:
        return [sg.Finding("cost", sg.CONFIRM_EXPENSIVE, choice,
                           f"{row['id']}: the portal's list names no price, so Nerva cannot count what it costs, and a "
                           "daily cloud limit refuses it", {"price": "unknown"})]
    if line <= 0 or row["output"] < line:
        return []
    return [sg.Finding("cost", sg.CONFIRM_EXPENSIVE, choice,
                       f"{row['id']} costs {sg._usd(row['input'])}/M input and {sg._usd(row['output'])}/M output tokens (you "
                       f"are asked at {sg._usd(line)}/M output and up, {'.'.join(sg.COST_SETTING)})",
                       {"input": row["input"], "output": row["output"], "threshold": line})]


@router.post(BASE + "/model", dependencies=WRITE_GUARDS)
async def portal_model(body: ModelChoice):
    """Set the account up for one model of its own list."""
    try:
        row = await nous_portal.find(body.model)
        findings = _cost(row)
        if findings and not body.confirm_expensive:
            return nocache_json(sg.SelectionRefused(findings, [sg.CONFIRM_EXPENSIVE]).payload(), status_code=409)
        await asyncio.to_thread(sg.record, findings, "nous-portal")
        await asyncio.to_thread(nous_portal.choose, row)
        note = await asyncio.to_thread(portal_uses.follow_model, get_orch())
        await asyncio.to_thread(nous_portal.audit, f"Nous Portal model: {row['id']}", "nous_portal_model")
        return nocache_json({**await asyncio.to_thread(_view), "note": note})
    except nous_portal.PortalError as exc:
        return _refused(exc)


@router.post(BASE + "/try", dependencies=WRITE_GUARDS)
async def portal_try():
    """Send one short fixed sentence and say what it cost."""
    try:
        return nocache_json(await portal_uses.try_model(get_orch()))
    except nous_portal.PortalError as exc:
        return _refused(exc)


class Fallback(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    on: StrictBool


@router.post(BASE + "/fallback", dependencies=WRITE_GUARDS)
async def portal_fallback(body: Fallback):
    """Put the account at the end of the fallback list, or take it out."""
    try:
        await asyncio.to_thread(portal_uses.set_fallback, get_orch(), body.on)
        await asyncio.to_thread(nous_portal.audit, "Nous Portal in the fallback list: " + ("on" if body.on else "off"),
                                "nous_portal_fallback")
        return nocache_json(await asyncio.to_thread(_view))
    except nous_portal.PortalError as exc:
        return _refused(exc)


def _gateway_view() -> dict:
    from agents.core.openai_api import policy
    from agents.core.openai_api.store import get_store

    orch, found = get_orch(), nous_gateway.overview()
    api_on = policy.enabled()
    proxy = found["proxy"]
    proxy.update({"path": "/v1/nous", "api_on": api_on, "why": nous_proxy.refusal(orch) if proxy["on"] else proxy["why"],
                  "owner_keys": sum(key.owner for key in get_store().list_keys()) if api_on else 0})
    return found


@router.get(BASE + "/tools", dependencies=_READ)
async def portal_tools():
    """The portal's hosted tools with who does each now, the proxy, and the text to agree to for each.
    Contacts nobody."""
    try:
        return nocache_json(await asyncio.to_thread(_gateway_view))
    except nous_portal.PortalError as exc:
        return _refused(exc)


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    on: StrictBool
    #: The digest of the text that was shown for this part; needed to turn it on.
    revision: StrictStr = Field(default="", pattern=r"^([0-9a-f]{64})?$")


async def _switch(part: str, body: Part):
    try:
        note = ""
        if body.on:
            await asyncio.to_thread(nous_gateway.turn_on, part, body.revision)
        else:
            note = await asyncio.to_thread(nous_gateway.turn_off, part)
        return nocache_json({**await asyncio.to_thread(_gateway_view), "note": note})
    except nous_portal.PortalError as exc:
        return _refused(exc)


@router.post(BASE + "/tools/{tool}", dependencies=WRITE_GUARDS)
async def portal_tool(tool: str, body: Part):
    """Send one tool through the portal's gateway, or stop."""
    if tool not in nous_gateway.OFFERED:
        return nocache_json({"error": "Nerva cannot send that tool through the portal", "reason": "not_offered"},
                            status_code=404)
    return await _switch(tool, body)


@router.post(BASE + "/proxy", dependencies=WRITE_GUARDS)
async def portal_proxy(body: Part):
    """Open ``/v1/nous`` for the owner's programs on this computer, or close it."""
    return await _switch(nous_gateway.PROXY, body)


@router.get(BASE + "/usage", dependencies=_READ)
async def portal_usage(days: int = Query(default=30, ge=1, le=400), limit: int = Query(default=100, ge=1, le=500),
                       before: str = Query(default="", max_length=64)):
    """What used the account, and for what: conversation, agent, purpose, tokens, cache and cost.
    ``before`` is the id of a listed request: the answer goes on with what is older than it."""
    try:
        return nocache_json(await asyncio.to_thread(portal_uses.usage, get_orch(), days=days, limit=limit, before=before))
    except cloud_ledger.UnknownRequest:
        return nocache_json({"error": "No request of this account has that id; list the newest again and go on from there",
                             "reason": "unknown_request"}, status_code=404)
    except cloud_ledger.LedgerUnavailable:
        return nocache_json({"error": "The record of cloud requests cannot be read", "reason": "ledger_unavailable"},
                            status_code=503)


@router.post(BASE + "/withdraw", dependencies=WRITE_GUARDS)
async def portal_withdraw():
    """End the permission and the sign-in, and take the account out of every place that chose it."""
    try:
        return nocache_json(await portal_uses.withdraw(get_orch()))
    except nous_portal.PortalError as exc:
        return _refused(exc)
