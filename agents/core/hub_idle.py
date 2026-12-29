"""hub_idle.py: a hub that was started for its scheduled jobs alone, and ends when they are done (H459).

``serve.py --until-idle`` is what ``nerva jobs wake`` runs. Such a hub is a whole one: its scheduler fires what is
due, approvals and messages work, and a person may open it. It ends by itself once nothing is running, waiting to
run or due soon, for :data:`QUIET_SECONDS` in a row. As soon as somebody uses it over HTTP it is an ordinary hub and
stays until it is stopped.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger("jarvis.hub_idle")

SWITCH = "--until-idle"
QUIET_SECONDS = 20.0
#: A job that is due this soon is waited for: another start would cost more.
SOON = timedelta(minutes=10)
#: What the hub does on its own clock all the time (``restart_runtime.KINDS``). A task that waits is counted below.
_ROUTINE = frozenset({"worker", "control"})
#: What a supervisor or a monitor asks for, which is nobody using the hub.
_PROBES = frozenset({"/healthz", "/readyz", "/livez", "/metrics", "<unmatched>"})

_stop: Callable[[], None] | None = None


def install(stop: Callable[[], None]) -> None:
    """Called by serve.py when it was started with :data:`SWITCH`; *stop* lets the server end."""
    global _stop
    _stop = stop


def wanted() -> bool:
    return _stop is not None


def reset() -> None:
    global _stop
    _stop = None


def in_use() -> bool:
    from agents.core.observability.http_metrics import HTTP_METRICS

    return any(route not in _PROBES for _method, route in HTTP_METRICS.routes())


def busy(orch: Any) -> str:
    """What this hub still has to do, in words, or ""."""
    from agents.core.autonomy.work_runs import SUBGOAL_OPEN_STATUSES
    from agents.core.autonomy_coordinator import NOTICE_KINDS
    from agents.core.restart_runtime import runtime_for

    if any(count for kind, count in runtime_for(orch).snapshot()["by_kind"].items() if kind not in _ROUTINE):
        return "work is running"
    jobs = getattr(orch, "jobs", None)
    if jobs is not None:
        if jobs.store.dispatch.outstanding():
            return "a job is waiting to run"
        due = jobs.wake.next_due() if getattr(jobs, "wake", None) is not None else None
        if due is not None and due - datetime.now(UTC) < SOON:
            return "a job is due soon"
    queue = getattr(orch, "autonomy_queue", None)
    if queue is not None:
        # The hub's own notices are no work: on a busy computer its health monitor files the next one before the
        # last is ticked off, and the hub would never end. One that is left is ticked off by the next hub.
        waiting = queue.stats(without=NOTICE_KINDS)
        if waiting.get("approved") or waiting.get("running"):
            return "an approved task is waiting to run"
    processes = getattr(orch, "processes", None)
    if processes is not None and any(row["status"] == "running" for row in processes.list()):
        return "a background program is running"
    runs = getattr(orch, "work_runs", None)
    # A goal that waits for the owner's answer waits for as long as they take; one that waits for a program or a
    # clock is woken by that.
    if runs is not None and getattr(orch, "company_runtime", None) is not None and any(
            run.status in SUBGOAL_OPEN_STATUSES and run.status != "blocked" and not run.barrier
            for run in runs.list_runs(active_only=True, limit=50)):
        return "a goal is being worked"
    return ""


async def watch(orch: Any, *, quiet: float = QUIET_SECONDS, every: float = 1.0) -> str:
    """End the hub once it is idle. Returns why it stopped watching."""
    since: float | None = None
    while True:
        await asyncio.sleep(every)
        if in_use():
            logger.info("somebody uses this hub, so it stays until it is stopped")
            return "in use"
        try:
            doing = await asyncio.to_thread(busy, orch)
        except Exception:
            logger.warning("it could not be told whether the hub is idle; it stays", exc_info=True)
            return "unknown"
        if doing:
            since = None
            continue
        since = time.monotonic() if since is None else since
        if time.monotonic() - since >= quiet:
            logger.info("the scheduled jobs are done, so this hub ends")
            if _stop is not None:
                _stop()
            return "idle"


__all__ = ["QUIET_SECONDS", "SWITCH", "busy", "in_use", "install", "reset", "wanted", "watch"]
