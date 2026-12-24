"""``/agents``: what is running now, in one bounded list, and a stop for one row.

It shows kinds, states, ages and the names of scheduled jobs. Instructions, goals and titles
stay out: the list can be read on Telegram, and those texts may belong to another
conversation. A job whose name repeats its own text (every reminder) is shown by id."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import datetime
from typing import Any

from . import session_background as background
from . import session_background_store as store
from .session_heartbeat_route import HeartbeatRefused, owner_route

logger = logging.getLogger(__name__)
ROWS = 15
USAGE = "Usage: /agents | /agents stop <id>"
IDLE = ("Nothing is running: no background task, chat turn, sub-agent, job, approved task, goal or code session. "
        "Start a task with /bg <instruction>.")
UNKNOWN = "No background work with that id runs on this hub. Send /agents for the current list."


def _tasks(orch: Any) -> list[str]:
    return [f"{row['id']}: background task {row['status']} ({row['agent']}), {background.age(row['updated_at'])}"
            for row in store.active(orch.checkpoints, ROWS + 1)]


def _turns(orch: Any) -> list[str]:
    working = {row["session_id"] for row in store.active(orch.checkpoints, 100) if row["status"] == "running"}
    return [f"chat turn on {row['surface']}, {background.age(row['started_at'])}"
            for row in orch.turn_holders() if row["session_id"] not in working]


def _delegations(orch: Any) -> list[str]:
    queue = getattr(orch, "autonomy_queue", None)
    if queue is None:
        return []
    return [f"{row['spawn_id']}: sub-agent {'stalled' if row.get('stalled_at') else 'running'} "
            f"({row['kind']}, {row['agent']}), {background.age(row['created_at'])}"
            for row in queue.delegation_list(limit=ROWS + 1, status="running")]


def _jobs(orch: Any) -> list[str]:
    runner = getattr(orch, "jobs", None)
    if runner is None:
        return []
    # A schedule slot leaves only a run; a request leaves a request and then the same run.
    runs = [(row["job_id"], "waiting" if row["script_state"] in _SCRIPT_WAITS else "running", row["started_at"])
            for row in runner.store.pending_runs(ROWS + 1)]
    started = {job_id for job_id, _, _ in runs}
    runs += [(row["job_id"], row["status"], row["created_at"]) for row in runner.store.dispatch.outstanding()
             if row["status"] == "queued" or row["job_id"] not in started]
    jobs = {job.id: job for job in runner.store.list()}
    return [f"job {status}: {_job_label(job_id, jobs.get(job_id))}, {_since(when)}" for job_id, status, when in runs]


#: A script run waits in these states: for its approval, or for the approved task to end.
_SCRIPT_WAITS = frozenset({"preparing", "submitting", "pending"})


def _job_label(job_id: str, job: Any) -> str:
    if job is None:
        return f"{job_id} (deleted)"
    name = _plain(job.name)
    texts = [_plain(job.action.get(key)) for key in ("message", "prompt", "title")]
    repeats = job.blueprint == "reminder" or not name or any(
        text and (name in text or text in name) for text in texts)
    return f"{job_id} ({job.action.get('type')})" if repeats else f"{' '.join(job.name.split())} ({job_id})"


def _plain(text: Any) -> str:
    return " ".join(str(text or "").casefold().split()).rstrip(".\u2026 ")


def _since(when: str) -> str:
    return background.age(datetime.fromisoformat(when).timestamp())


def _work(orch: Any) -> list[str]:
    queue, ledger = getattr(orch, "autonomy_queue", None), getattr(orch, "work_runs", None)
    tasks = queue.list(status="running", limit=ROWS + 1) if queue is not None else []
    goals = ledger.list_runs(active_only=True, limit=ROWS + 1) if ledger is not None else []
    return [*(f"task #{task.id} running ({task.kind}, {task.agent}), {_since(task.updated_at)}" for task in tasks),
            *(f"goal run {run.id} {'waiting' if run.barrier or run.status == 'blocked' else run.status}, "
              f"{background.age(run.started_at)}" for run in goals)]


def _kernels(orch: Any) -> list[str]:
    kernels = getattr(orch, "session_kernels", None)
    if kernels is None:
        return []
    return [f"code session {'in an unknown state' if row['alive'] is None else 'open'}, "
            f"idle {int(row['idle_seconds'])}s"
            for row in kernels.status() if row["alive"] is not False]


def _programs(orch: Any) -> list[str]:
    held = getattr(orch, "processes", None)
    return [] if held is None else [
        f"program {row['id']}, {background.age(row['started_at'])}, asked for by {row['agent'] or 'jarvis'}"
        for row in held.list(running=True, limit=ROWS + 1)]


_SOURCES = (("background tasks", _tasks), ("chat turns", _turns), ("sub-agents", _delegations),
            ("jobs", _jobs), ("approved work", _work), ("background programs", _programs), ("code sessions", _kernels))


async def _list(orch: Any) -> str:
    lines, unread = [], []
    for name, read in _SOURCES:
        try:
            # The kernel table belongs to this event loop.
            rows = read(orch) if read is _kernels else await asyncio.to_thread(read, orch)
        except Exception:  # noqa: BLE001 — a source that cannot be read is named, never read as idle
            logger.warning("/agents could not read %s", name, exc_info=True)
            unread.append(name)
            continue
        lines += [f"- {row}" for row in rows[:ROWS]]
        if len(rows) > ROWS:
            lines.append(f"- more {name} are not shown")
    problem = [f"These could not be read: {', '.join(unread)}."] if unread else []
    if not lines:
        return problem[0] if problem else IDLE
    return "\n".join(["Running now:", *lines, *problem,
                      "Stop a background task, a sub-agent or a program with /agents stop <id>."])


async def _stop(orch: Any, key: str) -> str:
    if key.startswith("bg-"):
        found = [row for row in await asyncio.to_thread(store.active, orch.checkpoints, 100) if row["id"] == key]
        if len(found) != 1:
            return UNKNOWN
        row = found[0]
        await background.change(orch, row["session_id"], row["session_instance"], action="cancel",
                                revision=row["revision"])
        return f"{key} is cancelled. Cancellation cannot undo effects already made."
    if key.startswith("proc_"):
        from .environments.processes import ProcessRefused

        try:
            return f"{key}: {(await orch.processes.stop(key, by='owner'))['said']}"
        except (AttributeError, ProcessRefused):
            return UNKNOWN
    manager = getattr(orch, "subagents", None)
    result = manager.stop(key, reason="owner:/agents") if manager is not None else {}
    if result.get("ok") is not True:
        return UNKNOWN
    return f"{key} is stopping. Work it already did is kept, and effects are not undone."


async def agents_command(ctx: Any) -> str:
    try:
        owner_route(ctx.principal)
    except HeartbeatRefused:
        return "Use /agents in the owner's desktop Chat or direct Telegram conversation."
    words = (ctx.args or "").split()
    if not words or words == ["list"]:
        return await _list(ctx.orch)
    if len(words) != 2 or words[0].lower() != "stop":
        return USAGE
    try:
        return await _stop(ctx.orch, words[1])
    except HeartbeatRefused as exc:
        return f"Nothing was stopped: {exc}"
    except (sqlite3.Error, OSError):
        return "The stop could not be confirmed. Send /agents before trying again."
