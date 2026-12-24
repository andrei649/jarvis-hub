"""H343: the owner's side of a project's own skills (``agents/core/skills/project_skills.py``).

A checkout can carry skills. They are used by the sessions that work in it once its owner trusts
the project, here or with ``nerva skills project``; nothing else turns them on. Every route
is an admin's: the answers name folders of this computer, and the three writes widen or
narrow what a session may load."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from agents.core.app_state import get_orch
from agents.core.skills import project_skills
from agents.core.skills.approval import SkillApprovalStoreError
from agents.core.web_helpers import nocache_json

from ._deps import admin_guard

router = APIRouter(tags=["skills"], dependencies=[Depends(admin_guard)])

_STATUS = {"not_found": 404, "kernel_denied": 403, "scan_dangerous": 403, "not_trusted": 409,
           "reviewed_source_changed": 409, "kernel_error": 503, "scan_unavailable": 503,
           "reviewed_source_unavailable": 503, "store_unavailable": 503}


class ProjectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    root: str = Field(..., min_length=1, max_length=4096)


class ProjectSkillBody(ProjectBody):
    path: str = Field(..., min_length=1, max_length=512)
    expected_fingerprint: str = Field(..., pattern=r"^sha256:[0-9a-f]{64}$")


async def _answer(work, *args) -> Any:
    """``work(loader, *args)`` off the event loop (it reads and scores files), as a reply."""
    orch = get_orch()
    loader = getattr(orch, "skills", None) if orch else None
    if loader is None:
        return nocache_json({"error": "skills are not available", "reason": "unavailable"}, status_code=503)
    try:
        return nocache_json(await asyncio.to_thread(work, loader, *args))
    except project_skills.ProjectRefused as exc:
        return nocache_json({"error": str(exc), "reason": exc.reason}, status_code=_STATUS.get(exc.reason, 422))
    except SkillApprovalStoreError as exc:
        return nocache_json({"error": str(exc), "reason": "store_unavailable"}, status_code=503)


def _recorded(action: str, why: str, details: dict) -> bool:
    from .skills import _record_intent

    return _record_intent(get_orch(), action, why, details)


@router.get("/api/skill-projects")
async def skill_projects():
    """The trusted projects, and those with skills that a session worked in and nobody trusts yet."""
    setting = getattr(get_orch(), "get_setting", None)
    default = setting("llm.project_dir", "") if callable(setting) else ""
    return await _answer(lambda loader: {"projects": project_skills.overview(loader, default),
                                         "folders": list(project_skills.SKILL_DIRS)})


@router.get("/api/skill-projects/project")
async def skill_project(root: str = Query(..., min_length=1, max_length=4096)):
    """One project's skills, each with what the package check found. Loads none of an untrusted one."""
    return await _answer(project_skills.view, root)


@router.get("/api/skill-projects/skill")
async def skill_project_skill(root: str = Query(..., min_length=1, max_length=4096),
                              path: str = Query(..., min_length=1, max_length=512)):
    """Every file of one project skill, as the owner reviews it before approving."""
    return await _answer(project_skills.skill_detail, root, path)


@router.post("/api/skill-projects/trust")
async def skill_project_trust(body: ProjectBody):
    """Trust one project: its skills are used by the sessions that work in it. Crosses the
    action kernel as a ``permission.grant``."""
    def work(loader):
        found = project_skills.trust(loader, body.root)
        return {**found, "audited": _recorded("skill.project_trust", "the owner trusts a project's skills",
                                              {"root": found["covers"]})}
    return await _answer(work)


@router.post("/api/skill-projects/untrust")
async def skill_project_untrust(body: ProjectBody):
    """End a project's trust and the approvals of its skills, at once."""
    def work(loader):
        ended = project_skills.untrust(loader, body.root)
        return {"root": body.root, "changed": ended,
                "audited": ended and _recorded("skill.project_untrust", "the owner ended the trust of a project",
                                               {"root": body.root})}
    return await _answer(work)


@router.post("/api/skill-projects/approve")
async def skill_project_approve(body: ProjectSkillBody):
    """Approve exactly the reviewed bytes of one project skill: the text of a doubtful one may
    load, and its code may run. A dangerous one is refused, and so are any other bytes."""
    def work(loader):
        row = project_skills.approve_skill(loader, body.root, body.path, body.expected_fingerprint)
        return {**row, "audited": _recorded("skill.project_approve", "the owner approved a project's skill",
                                            {"root": body.root, "path": body.path,
                                             "fingerprint": body.expected_fingerprint})}
    return await _answer(work)
