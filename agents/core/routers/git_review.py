"""H186 - what the owner does with a reviewed diff: stage to pull request, each with its undo.

``GET  /api/git/repos``                    the git projects in the owner's file roots;
``GET  /api/git/status``                   one checkout: branch, changed files, remotes, what was done and what can be undone;
``GET  /api/git/branches``                 its branches, and the usual base of a pull request;
``GET  /api/git/worktrees``                the project's worktrees: whose they are and whether they can go;
``POST /api/git/worktrees/leave``          move a conversation back into the project folder;
``POST /api/git/worktrees/remove``         remove one worktree that is clean and pushed, or say why it stays;
``POST /api/git/actions/preview``          what an action would do now, with the digest that names it. Changes nothing;
``POST /api/git/actions``                  do it (stage, unstage, branch) or queue its card (discard, commit, push, pull_request);
``POST /api/git/actions/{id}/rollback``    take one action back, the same way;
``POST /api/git/commit-message``           a suggestion for what is staged, by the model on this computer;
``GET  /api/git/pull-comments``            what people wrote on the pull request of this branch.

A worktree is made or entered with ``POST /sessions/worktree`` (H474). Everything here is the
owner's: the admin tier, and a write only from the hub's own page. The rules are in :mod:`agents.core.git_actions`.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from agents.core import (
    git_actions,
    git_remote,
    git_scopes,
    git_suggest,
    worktree_base,
    worktree_commands,
    worktrees,
)
from agents.core.app_state import get_orch
from agents.core.git_actions import GitActionRefused
from agents.core.web_helpers import nocache_json

from ._deps import admin_guard
from .skill_setup import WRITE_GUARDS, _QuietRoute, _unavailable

logger = logging.getLogger("jarvis.routers.git_review")
router = APIRouter(route_class=_QuietRoute, tags=["git-review"])

_REPO = Query("", max_length=4096)
_STATUS = {"not_found": 404, "key_missing": 409, "approval_queue_unavailable": 503, "no_model": 503}


class ActionBody(BaseModel):
    """One action and what it needs: ``paths``, ``message``, ``remote``, ``name`` or the text of a pull request."""

    model_config = ConfigDict(extra="forbid", strict=True)
    repo_path: StrictStr = Field(default="", max_length=4096)
    action: Literal["stage", "unstage", "discard", "commit", "push", "branch", "pull_request"]
    paths: list[StrictStr] | None = Field(default=None, max_length=git_actions.MAX_PATHS)
    message: StrictStr | None = Field(default=None, max_length=git_actions.MAX_MESSAGE * 2)
    push: StrictBool = False
    remote: StrictStr | None = Field(default=None, max_length=64)
    name: StrictStr | None = Field(default=None, max_length=240)
    base: StrictStr | None = Field(default=None, max_length=240)
    title: StrictStr | None = Field(default=None, max_length=1000)
    body: StrictStr | None = Field(default=None, max_length=40_000)
    draft: StrictBool = True
    #: What the page's diff was read from (``seen`` of ``GET /api/code-review/diff``): of the files, or of the whole index.
    seen: dict[StrictStr, StrictStr] | None = Field(default=None, max_length=git_actions.MAX_PATHS)
    seen_index: StrictStr | None = Field(default=None, max_length=64)

    def args(self) -> dict:
        return self.model_dump(exclude={"repo_path", "action", "digest"}, exclude_none=True)


class DoBody(ActionBody):
    digest: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")


class RepoBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    repo_path: StrictStr = Field(default="", max_length=4096)


class LeaveBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: StrictStr = Field(min_length=1, max_length=200)


class RemoveBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: StrictStr = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _refusal(exc: GitActionRefused):
    return nocache_json(exc.as_dict(), status_code=_STATUS.get(exc.code, 409))


async def _answer(work, *args, **kwargs):
    try:
        return nocache_json(await asyncio.to_thread(work, *args, **kwargs))
    except GitActionRefused as exc:
        return _refusal(exc)


@router.get("/api/git/repos", dependencies=[Depends(admin_guard)])
async def git_repos():
    return await _answer(git_scopes.repos)


def _status(orch, raw: str) -> dict:
    repo = git_actions.scoped_repo(raw)
    branch, head = git_actions.head_of(repo)
    refused = git_actions.why_not(repo)
    remotes = git_remote.remotes(repo)
    rows = [{"path": git_actions._text(name), "status": code} for name, code in sorted(git_actions.status(repo).items())]
    return {"repo_path": str(repo), "branch": branch, "head": head, "files": rows, "in_progress": git_actions.busy_with(repo),
            "remotes": [{"name": name, "address": address, "github": slug} for name in remotes for address, slug in [_address(repo, name)]],
            "base": (worktree_base.default_branch(repo) or "").partition("/")[2], "protected": worktrees.is_protected(branch),
            "refused": refused.as_dict() if refused else None, "receipts": git_actions.receipts(orch, repo)}


def _address(repo, name: str) -> tuple[str, str]:
    """An address without the sign-in some hold: ``https://name:key@host`` never reaches a screen."""
    try:
        found, slug = git_remote.address(repo, name)
    except GitActionRefused:
        return "", ""
    scheme, sep, rest = found.partition("://")
    host, slash, path = rest.partition("/")
    return (f"{scheme}{sep}{host.rpartition('@')[2]}{slash}{path}" if sep else found), slug


@router.get("/api/git/status", dependencies=[Depends(admin_guard)])
async def git_status(repo_path: str = _REPO):
    return await _answer(_status, get_orch(), repo_path)


@router.get("/api/git/branches", dependencies=[Depends(admin_guard)])
async def git_branches(repo_path: str = _REPO):
    return await _answer(lambda: git_scopes.branches(git_actions.scoped_repo(repo_path)))


# ── worktrees ────────────────────────────────────────────────────────────────

def _trees(orch) -> dict:
    repo, why = worktree_commands._project(orch)
    if repo is None:
        raise GitActionRefused("no_project", f"{why}. `nerva config set llm.project_dir /your/project` names one" if "llm.project_dir" in why else why)
    try:
        rows = worktrees.classify_all(repo, owners=worktree_commands.HubOwners(orch))
    except worktree_commands.REFUSED as exc:
        raise GitActionRefused("not_readable", worktree_commands.refused_text(exc)) from None
    kept = ("path", "branch", "head", "primary", "age_seconds", "size_bytes", "verdict", "reason", "tracked_changes", "untracked",
            "unpushed", "abandoned", "sessions", "made_for")
    trees = [{**{key: row[key] for key in kept if row.get(key) is not None}, "name": worktree_commands.Path(row["path"]).name,
              "begun": "" if row.get("primary") else worktree_base.said(worktrees.tree_record(row["path"]))} for row in rows]
    return {"project": str(repo), "trees": trees}


@router.get("/api/git/worktrees", dependencies=[Depends(admin_guard)])
async def git_worktrees():
    orch = get_orch()
    return await _answer(_trees, orch) if orch else _unavailable()


def _leave(session: str) -> dict:
    record = worktrees.session_tree_or_none(session)
    if not record:
        raise GitActionRefused("not_there", "this conversation is not in a worktree")
    worktrees.set_session_tree(session, None)
    return {"ok": True, "path": record["path"]}


@router.post("/api/git/worktrees/leave", dependencies=WRITE_GUARDS)
async def git_worktree_leave(body: LeaveBody):
    return await _answer(_leave, body.session_id)


def _remove(orch, name: str) -> dict:
    refused = worktrees.write_refusal()
    if refused:
        raise GitActionRefused("not_now", refused)
    repo, why = worktree_commands._project(orch)
    if repo is None:
        raise GitActionRefused("no_project", why)
    try:
        tree = worktree_commands._there(repo, name)
        row = worktrees.reclaim(repo, tree.path, owners=worktree_commands.HubOwners(orch))
    except worktree_commands.REFUSED as exc:
        raise GitActionRefused("not_removed", worktree_commands.refused_text(exc)) from None
    if not row["removed"]:
        raise GitActionRefused(str(row.get("reason")), worktree_commands._kept(name, row))
    return {"ok": True, "archive": str(row.get("archive") or ""), "branch_deleted": bool(row.get("branch_deleted")), "branch": row.get("branch") or ""}


@router.post("/api/git/worktrees/remove", dependencies=WRITE_GUARDS)
async def git_worktree_remove(body: RemoveBody):
    orch = get_orch()
    return await _answer(_remove, orch, body.name) if orch else _unavailable()


# ── the actions ──────────────────────────────────────────────────────────────

@router.post("/api/git/actions/preview", dependencies=WRITE_GUARDS)
async def git_action_preview(body: ActionBody):
    return await _answer(git_actions.plan, body.repo_path, body.action, body.args())


@router.post("/api/git/actions", dependencies=WRITE_GUARDS)
async def git_action_run(body: DoBody):
    orch = get_orch()
    if not orch:
        return _unavailable()
    return await _sent(git_actions.run, orch, body.repo_path, body.action, body.args(), body.digest)


@router.post("/api/git/actions/{ident}/rollback", dependencies=WRITE_GUARDS)
async def git_action_rollback(ident: str = Path(pattern=r"^[0-9a-f]{16}$")):
    orch = get_orch()
    if not orch:
        return _unavailable()
    return await _sent(git_actions.undo, orch, ident)


async def _sent(work, *args):
    try:
        done = await asyncio.to_thread(work, *args)
    except GitActionRefused as exc:
        return _refusal(exc)
    waits = "task_id" in done
    return nocache_json({"ok": True, "status": "pending_approval" if waits else "done", **done}, status_code=202 if waits else 200)


@router.post("/api/git/commit-message", dependencies=WRITE_GUARDS)
async def git_commit_message(body: RepoBody):
    orch = get_orch()
    if not orch:
        return _unavailable()
    try:
        repo = await asyncio.to_thread(git_actions.scoped_repo, body.repo_path)
        return nocache_json(await git_suggest.commit_message(orch, repo))
    except GitActionRefused as exc:
        return _refusal(exc)


@router.get("/api/git/pull-comments", dependencies=[Depends(admin_guard)])
async def git_pull_comments(repo_path: str = _REPO, pull: int | None = Query(None, ge=1, le=10_000_000)):
    orch = get_orch()
    if not orch:
        return _unavailable()
    try:
        repo = await asyncio.to_thread(git_actions.scoped_repo, repo_path)
        return nocache_json(await git_remote.pull_comments(orch, repo, pull))
    except GitActionRefused as exc:
        return _refusal(exc)


__all__ = ["router"]
