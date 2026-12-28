"""H196 - the owner's projects and the lanes in their repositories, for the side of the chat page.

``GET  /api/projects``                              the projects and their folders; starts no git;
``GET  /api/projects/{id}``                         one project: repositories, branches, lanes, and the chats in them;
``POST /api/projects``                              a new project with its first folder;
``PATCH /api/projects/{id}``                        its name;
``POST /api/projects/{id}/folders``                 one more folder;
``POST /api/projects/{id}/archive``                 off the list, with everything kept;
``POST /api/projects/{id}/lanes``                   a lane from a base branch, with a new chat, this chat or nobody in it;
``POST /api/projects/{id}/lanes/{name}/attach``     a chat works in the lane from its next message on;
``POST /api/projects/{id}/lanes/{name}/remove``     the lane goes, or the reason why it stays.

A chat leaves a lane with ``POST /api/git/worktrees/leave`` (H186). Everything here is the owner's: the
admin tier, and a write only from the hub's own page. The rules are in :mod:`agents.core.repo_lanes`.
"""
from __future__ import annotations

import asyncio
import inspect
from typing import Any, Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, model_validator

from agents.core import repo_lanes
from agents.core.app_state import get_orch
from agents.core.git_actions import GitActionRefused
from agents.core.web_helpers import nocache_json

from ._deps import admin_guard
from .skill_setup import WRITE_GUARDS, _QuietRoute, _unavailable

router = APIRouter(route_class=_QuietRoute, tags=["projects"])

_ID = Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")
_NAME = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
_LANE = Path(pattern=_NAME)
_CHAT = r"^[A-Za-z0-9_-]{1,128}$"
_STATUS = {"not_found": 404, "no_chat": 404}


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ProjectBody(_Body):
    name: StrictStr = Field(min_length=1, max_length=120, pattern=r"\S")
    folder: StrictStr = Field(min_length=1, max_length=4096)


class NameBody(_Body):
    name: StrictStr = Field(min_length=1, max_length=120, pattern=r"\S")


class FolderBody(_Body):
    path: StrictStr = Field(min_length=1, max_length=4096)


class RepoBody(_Body):
    #: The repository, as the project's page names it; empty: the project's first.
    repo: StrictStr = Field(default="", max_length=4096)


class LaneBody(RepoBody):
    name: StrictStr = Field(pattern=_NAME)
    #: A branch here or of a remote, a tag or a commit; None: where the project is now.
    base: StrictStr | None = Field(default=None, min_length=1, max_length=240)
    fetch: StrictBool = False
    chat: Literal["none", "new", "this"] = "none"
    session_id: StrictStr | None = Field(default=None, pattern=_CHAT)

    @model_validator(mode="after")
    def one_chat(self):
        if (self.chat == "this") != (self.session_id is not None):
            raise ValueError("session_id goes with chat=this")
        return self


class AttachBody(RepoBody):
    #: None: the chat that has the lane already, else a new one.
    session_id: StrictStr | None = Field(default=None, pattern=_CHAT)


class RemoveBody(RepoBody):
    #: The code of the list of git-ignored files the owner was shown; None: such a lane stays, with the list.
    confirm: StrictStr | None = Field(default=None, pattern=r"^[0-9a-f]{12}$")


async def _answer(work, *args: Any):
    orch = get_orch()
    if not orch:
        return _unavailable()
    try:
        done = work(orch, *args) if inspect.iscoroutinefunction(work) else asyncio.to_thread(work, orch, *args)
        return nocache_json(await done)
    except GitActionRefused as exc:
        return nocache_json(exc.as_dict(), status_code=_STATUS.get(exc.code, 409))


@router.get("/api/projects", dependencies=[Depends(admin_guard)])
async def projects_list():
    return await _answer(repo_lanes.overview)


@router.get("/api/projects/{project_id}", dependencies=[Depends(admin_guard)])
async def project_detail(project_id: str = _ID):
    return await _answer(repo_lanes.detail, project_id)


@router.post("/api/projects", dependencies=WRITE_GUARDS)
async def project_create(body: ProjectBody):
    return await _answer(repo_lanes.create, body.name, body.folder)


@router.patch("/api/projects/{project_id}", dependencies=WRITE_GUARDS)
async def project_rename(body: NameBody, project_id: str = _ID):
    return await _answer(repo_lanes.rename, project_id, body.name)


@router.post("/api/projects/{project_id}/folders", dependencies=WRITE_GUARDS)
async def project_add_folder(body: FolderBody, project_id: str = _ID):
    return await _answer(repo_lanes.add_folder, project_id, body.path)


@router.post("/api/projects/{project_id}/archive", dependencies=WRITE_GUARDS)
async def project_archive(project_id: str = _ID):
    return await _answer(repo_lanes.archive, project_id)


async def _make(orch, project_id: str, body: LaneBody) -> dict:
    repo = await asyncio.to_thread(repo_lanes.repo_of, orch, project_id, body.repo)
    made = await repo_lanes.make(orch, repo, body.name, base=body.base, ask_remote=body.fetch)
    out = {"ok": True, "name": body.name, "path": made["path"], "branch": made["branch"], "begun": made["begun_at"],
           "session_id": None, "left": "", "not_attached": ""}
    if body.chat != "none":
        try:
            held = await repo_lanes.attach(orch, repo, body.name, body.session_id)
            out.update(session_id=held["session_id"], left=held.get("left") or "")
        except GitActionRefused as exc:                 # the lane is there: say both
            out["not_attached"] = exc.detail or exc.code
    return out


@router.post("/api/projects/{project_id}/lanes", dependencies=WRITE_GUARDS)
async def lane_create(body: LaneBody, project_id: str = _ID):
    return await _answer(_make, project_id, body)


async def _attach(orch, project_id: str, name: str, body: AttachBody) -> dict:
    repo = await asyncio.to_thread(repo_lanes.repo_of, orch, project_id, body.repo)
    held = await repo_lanes.attach(orch, repo, name, body.session_id)
    return {"ok": True, "session_id": held["session_id"], "path": held["path"], "branch": held["branch"], "left": held.get("left") or ""}


@router.post("/api/projects/{project_id}/lanes/{name}/attach", dependencies=WRITE_GUARDS)
async def lane_attach(body: AttachBody, project_id: str = _ID, name: str = _LANE):
    return await _answer(_attach, project_id, name, body)


def _remove(orch, project_id: str, name: str, body: RemoveBody) -> dict:
    return repo_lanes.remove(orch, repo_lanes.repo_of(orch, project_id, body.repo), name, body.confirm)


@router.post("/api/projects/{project_id}/lanes/{name}/remove", dependencies=WRITE_GUARDS)
async def lane_remove(body: RemoveBody, project_id: str = _ID, name: str = _LANE):
    return await _answer(_remove, project_id, name, body)


__all__ = ["router"]
