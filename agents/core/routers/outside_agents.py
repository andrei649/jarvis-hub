"""The owner's outside agents (H421): the programs, and the runs of them. The owner's alone, in every word."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agents.core.app_state import get_orch
from agents.core.outside_agents import (
    MAX_FOLDERS,
    MAX_HOSTS,
    MAX_TASK,
    MAX_WORDS,
    OutsideRefused,
    confined,
)
from agents.core.routers._component import component_unavailable
from agents.core.routers._deps import admin_guard
from agents.core.subagents import RUNTIME_KIND
from agents.core.web_helpers import shown_json

router = APIRouter(tags=["outside-agents"])
_SHOWN_RUNS = 20
_SHOWN_ANSWER = 4_000


class AgentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: list[str] = Field(..., min_length=1, max_length=MAX_WORDS)
    hosts: list[str] = Field(..., min_length=1, max_length=MAX_HOSTS)
    folders: list[str] = Field(default_factory=list, max_length=MAX_FOLDERS)


class TaskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str = Field(..., min_length=1, max_length=MAX_TASK)


def _parts():
    orch = get_orch()
    held, workers = getattr(orch, "outside_agents", None), getattr(orch, "subagents", None)
    if held is None or workers is None:
        return None, None, component_unavailable("outside agents unavailable")
    return held, workers, None


def _refused(exc: OutsideRefused, status: int = 422) -> JSONResponse:
    return shown_json({"error": exc.reason, "detail": exc.detail}, status_code=status)


def _run(rec: dict, *, whole: bool = False) -> dict:
    """A run for the page: the manager's record, or the durable row of an earlier start of the hub."""
    rec = {"id": rec.get("spawn_id"), "task": rec.get("goal") or "", **rec}
    result = rec.get("result") if isinstance(rec.get("result"), dict) else {}
    tree = rec.get("worktree") or {}
    answer = str(result.get("output") or "")
    return {"id": rec["id"], "agent": rec["agent"], "task": rec["task"] if whole else rec["task"][:300], "status": rec["status"],
            "started_at": rec["created_at"], "ended_at": rec["finished_at"], "branch": tree.get("branch"), "path": tree.get("path"),
            "files": (tree.get("changed_files") or [])[:50], "files_total": tree.get("changed_files_total") or 0,
            "answer": answer if whole else answer[:_SHOWN_ANSWER], "cut": not whole and len(answer) > _SHOWN_ANSWER,
            "why": str(result.get("detail") or result.get("reason") or "") if rec["status"] not in ("running", "done") else "",
            "about": result.get("outside") or {}}


@router.get("/api/outside-agents", dependencies=[Depends(admin_guard)])
async def outside_agents_list():
    """The programs the owner added, the last runs, and why none can run on this computer, if so."""
    held, workers, err = _parts()
    if err is not None:
        return err
    runs = [_run(workers.get(row["id"])) for row in workers.list() if row.get("runtime")]
    return shown_json({"problem": await asyncio.to_thread(confined) or "", "agents": [held.view(name) for name in held.names()],
                       "runs": runs[::-1][:_SHOWN_RUNS]})


@router.put("/api/outside-agents/{name}", dependencies=[Depends(admin_guard)])
async def outside_agents_put(name: str, body: AgentBody):
    """Add a program, or change it."""
    held, _workers, err = _parts()
    if err is not None:
        return err
    try:
        return shown_json(await asyncio.to_thread(held.add, name, body.command, body.hosts, body.folders))
    except OutsideRefused as exc:
        return _refused(exc)


@router.delete("/api/outside-agents/{name}", dependencies=[Depends(admin_guard)])
async def outside_agents_remove(name: str, forget: bool = False):
    """Take a program off the list; ``forget`` deletes its folder too, with its sign-in."""
    held, workers, err = _parts()
    if err is not None:
        return err
    if any(row.get("runtime") == name and row["status"] in ("running", "stopping") for row in workers.list()):
        return shown_json({"error": "running", "detail": f"{name} is at work; stop it first"}, status_code=409)
    folder = str(held.folder(name))
    if not await asyncio.to_thread(held.remove, name, forget=forget):
        return shown_json({"error": "unknown_runtime", "detail": f"there is no outside agent {name}"}, status_code=404)
    return shown_json({"removed": name, "folder": "" if forget else folder})


@router.post("/api/outside-agents/{name}/run", dependencies=[Depends(admin_guard)])
async def outside_agents_run(name: str, body: TaskBody):
    """The owner gives it a task: no card, because the owner asks."""
    held, workers, err = _parts()
    if err is not None:
        return err
    answer = await held.start(workers, name, body.task)
    if answer["ok"]:
        return shown_json(answer, status_code=202)
    status = {"unknown_runtime": 404, "not_confined": 409, "worktree_unavailable": 409, "concurrency_cap": 429, "spawn_budget_exhausted": 429}
    return shown_json({"error": answer["reason"], "detail": answer["detail"]}, status_code=status.get(answer["reason"], 422))


@router.get("/api/outside-agents/runs/{run_id}", dependencies=[Depends(admin_guard)])
async def outside_agents_run_show(run_id: str):
    """One run with its whole answer."""
    _held, workers, err = _parts()
    if err is not None:
        return err
    rec, queue = workers.get(run_id), getattr(get_orch(), "autonomy_queue", None)
    if rec is None and queue is not None:
        rec = await asyncio.to_thread(queue.delegation_by_spawn, run_id)
    if rec is None or rec.get("kind") != RUNTIME_KIND:
        return shown_json({"error": "unknown_run", "detail": f"there is no run {run_id}"}, status_code=404)
    return shown_json(_run(rec, whole=True))


__all__ = ["router"]
