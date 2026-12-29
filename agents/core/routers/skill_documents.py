"""H619 — make a skill from a document, approve it, and take it out of use again.

Owner only. ``POST /api/skill-documents`` reads the file it is sent, makes the whole skill and
answers what an approval would install; nothing is installed by it. A decision names the exact
address that was read (:mod:`agents.core.skills.document_skill`).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import sqlite3
from collections.abc import Callable

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from agents.core.app_state import get_orch
from agents.core.routers._component import component_unavailable
from agents.core.routers._deps import admin_guard
from agents.core.skills import document_skill
from agents.core.skills.mutation_ledger import SkillLedgerError
from agents.core.skills.transfer import TransferRefused
from agents.core.web_helpers import nocache_json

logger = logging.getLogger("jarvis.routers.skill_documents")

router = APIRouter(tags=["skills"], dependencies=[Depends(admin_guard)])

_ADDRESS = r"^sha256:[0-9a-f]{64}$"


def _refusal(reason: str, detail: str, status: int):
    return nocache_json({"ok": False, "reason": reason, "error": detail}, status_code=status)


def _not_the_owner():
    from agents.core.action_origin import current_action_origin
    from agents.core.security.taint import is_untrusted_source

    if is_untrusted_source(current_action_origin()):
        return _refusal("untrusted_origin", "only the owner decides about a skill from a document", 403)
    return None


async def _answer(work: Callable):
    """``work(orch, loader)`` off the event loop, with its refusals as answers."""
    orch = get_orch()
    loader = getattr(orch, "skills", None) if orch else None
    if loader is None:
        return component_unavailable("skills are not available")
    try:
        return nocache_json(await asyncio.to_thread(work, orch, loader))
    except TransferRefused as exc:
        return _refusal(exc.code, exc.detail, exc.status)
    except SkillLedgerError:
        return _refusal("ledger_unavailable", "the skill ledger could not record the change, so nothing changed", 503)
    except (OSError, sqlite3.Error):
        logger.warning("a skill from a document could not be read or stored", exc_info=True)
        return _refusal("store_unavailable", "this hub could not read or store it; nothing was installed", 503)


def _check_agents(orch, agents: list[str]) -> None:
    from agents import web

    settings, known = web._get_agent_settings(), getattr(getattr(orch, "config", None), "agents", {})
    for agent in agents:
        registered = known.get(agent)
        if (registered is None or getattr(registered, "status", None) != "active"
                or (agent != "jarvis" and agent not in getattr(orch, "agents", {}))
                or settings.get(agent, {}).get("enabled") is False):
            raise TransferRefused("agent_unavailable", f"{agent} is not an active agent of this hub", status=422)


@router.get("/api/skill-documents")
async def list_document_skills():
    """The skills made from documents, the ones that wait for approval, and which files can be read."""
    return await _answer(lambda _orch, loader: document_skill.overview(loader))


class DocumentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: StrictStr = Field(..., min_length=1, max_length=255)
    #: The file itself, base64.
    data: StrictStr = Field(..., max_length=document_skill.MAX_DOCUMENT_BYTES * 4 // 3 + 8)
    #: The agents the skill is for. No other agent is shown it.
    agents: list[StrictStr] = Field(..., min_length=1, max_length=document_skill.MAX_AGENTS)
    #: Left out: what the document itself offers.
    title: StrictStr | None = None
    description: StrictStr | None = None
    steps: list[StrictStr] | None = Field(None, max_length=200)


@router.post("/api/skill-documents")
async def propose_document_skill(body: DocumentBody):
    """Make a skill from one document and show it whole. It waits for approval; nothing is in use yet."""
    refused = _not_the_owner()
    if refused is not None:
        return refused
    try:
        data = await asyncio.to_thread(base64.b64decode, body.data, validate=True)
        document = await document_skill.read_document(data, body.filename)
    except (binascii.Error, ValueError) as exc:
        if isinstance(exc, TransferRefused):
            return _refusal(exc.code, exc.detail, exc.status)
        return _refusal("bad_data", "the file did not arrive whole", 422)

    def work(orch, loader):
        _check_agents(orch, body.agents)
        return document_skill.propose(document, agents=body.agents, title=body.title, description=body.description,
                                      steps=body.steps, loader=loader)
    return await _answer(work)


@router.get("/api/skill-documents/{offer_id}")
async def review_document_skill(offer_id: str):
    """One waiting skill as an approval would install it, with a diff against the one in use."""
    return await _answer(lambda _orch, loader: document_skill.review(offer_id, loader))


class DocumentDecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: StrictStr = Field(..., pattern="^(approve|reject)$")
    #: The address the review showed: the decision is about those bytes and no others.
    address: StrictStr = Field(..., pattern=_ADDRESS)
    #: The ``local`` of the review, when an installed skill would be replaced.
    replace: StrictStr = Field("", pattern=r"^(sha256:[0-9a-f]{64})?$")


@router.post("/api/skill-documents/{offer_id}")
async def decide_document_skill(offer_id: str, body: DocumentDecisionBody):
    """Install exactly the reviewed skill and switch it on (``skill.install``, ``skill.generation``), or drop it."""
    refused = _not_the_owner()
    if refused is not None:
        return refused
    if body.decision == "reject":
        return await _answer(lambda _orch, _loader: document_skill.reject(offer_id, body.address))
    return await _answer(lambda _orch, loader: document_skill.approve(offer_id, body.address, replace=body.replace,
                                                                      loader=loader))


@router.post("/api/skill-documents/skills/{folder}/withdraw")
async def withdraw_document_skill(folder: str):
    """Take a skill made from a document out of use, for every agent and conversation at once. Its
    files stay and it waits for review. The next push tells the owner's hubs that got it from here."""
    refused = _not_the_owner()
    if refused is not None:
        return refused

    def work(orch, loader):
        sync = getattr(orch, "e2e_sync", None)
        return document_skill.withdraw(folder, loader=loader, tell=sync.note_withdrawn if sync is not None else None)
    return await _answer(work)
