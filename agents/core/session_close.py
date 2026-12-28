"""session_close.py: close a conversation (H236): end what it still runs, and put it away.

Archiving takes a conversation out of the list and leaves its work alone. Closing is for one that is over: the answer
being written, a background task, its sub-agents, the programs it left running, its loop, its recurring instruction and
its code session end first. Nothing that was said is deleted, and what already happened is not undone. A request that
waits for the owner's yes stays in Approvals: the answer to it is the owner's, not a side effect of tidying up.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from . import session_processes

logger = logging.getLogger("jarvis.session_close")

#: How long the answer that was stopped may take to save what it had written.
SETTLE_SECONDS = 10.0
REASON = "The conversation was closed."


class CloseRefused(ValueError):
    def __init__(self, reason: str, message: str, status: int, ended: dict[str, int] | None = None) -> None:
        super().__init__(message)
        self.reason, self.status, self.ended = reason, status, ended or {}


async def _recurring(orch: Any, sessions: set[str]) -> int:
    from .session_heartbeat import HeartbeatRefused, _read_or_change
    from .session_loops import _loops

    count = 0
    for session in sessions:
        manager = await asyncio.to_thread(_loops().LoopManager, session)
        if manager.state is not None and manager.state.status == "active":
            count += await asyncio.to_thread(manager.pause, REASON) is not None
        paused = []

        def pause(state, paused=paused):
            if not state or state["status"] not in {"active", "running"}:
                return state
            paused.append(state["prompt"])
            return dict(state, status="paused", reason=REASON, next_at=None)

        try:
            await asyncio.to_thread(_read_or_change, orch.checkpoints, session, None, pause)
        except HeartbeatRefused:
            continue                                     # a part that is not stored has no instruction
        count += len(paused)
    return count


async def _answers(_orch: Any, sessions: set[str]) -> int:
    from . import code_interruptions, turn_interrupts

    for session in sessions:
        code_interruptions.interrupt(session)
    return turn_interrupts.stop(turn_interrupts.in_conversations(sessions))


async def _tasks(orch: Any, sessions: set[str]) -> int:
    from . import session_background as background

    count = 0
    for row in await asyncio.to_thread(background.store.active, orch.checkpoints, 1000):
        if row["session_id"] in sessions:
            await background.change(orch, row["session_id"], row["session_instance"], action="cancel", revision=row["revision"])
            count += 1
    return count


async def _sub_agents(orch: Any, sessions: set[str]) -> int:
    queue, manager = getattr(orch, "autonomy_queue", None), getattr(orch, "subagents", None)
    if queue is None or manager is None:
        return 0
    rows = await asyncio.to_thread(queue.delegation_list, limit=500, status="running")
    mine = [row["spawn_id"] for row in rows if row.get("parent_session") in sessions]
    return sum(manager.stop(spawn, reason="conversation closed").get("ok") is True for spawn in mine)


async def _programs(orch: Any, sessions: set[str]) -> int:
    held = getattr(orch, "processes", None)
    if held is None:
        return 0
    rows = await asyncio.to_thread(held.list, running=True, limit=200, sessions=sessions)
    ended = await asyncio.gather(*(held.stop(row["id"], by="owner") for row in rows))
    if any(row["status"] == "running" for row in ended):
        raise RuntimeError("a program did not end")
    return len(ended)


async def _code_sessions(orch: Any, sessions: set[str]) -> int:
    kernels = getattr(orch, "session_kernels", None)
    return 0 if kernels is None else sum([await kernels.close_session(session) for session in sessions])


#: What may start something new ends first.
_STEPS: tuple[tuple[str, Callable[[Any, set[str]], Awaitable[int]]], ...] = (
    ("recurring", _recurring), ("answers", _answers), ("tasks", _tasks), ("sub_agents", _sub_agents),
    ("programs", _programs), ("code_sessions", _code_sessions))


async def close(orch: Any, session: str) -> dict:
    """End the work of the conversation *session* and archive it: ``{"ended": {what: how many}}``. When a part of it
    could not be ended, that is said, and the conversation stays in the list."""
    checkpoints = orch.checkpoints
    if await asyncio.to_thread(checkpoints.session_row, session) is None:
        raise CloseRefused("not_found", "That conversation is not here.", 404)
    sessions = await asyncio.to_thread(session_processes.parts, orch, session)
    ended: dict[str, int] = {}
    left: list[str] = []
    for name, step in _STEPS:
        try:
            if count := await step(orch, sessions):
                ended[name] = count
        except Exception:
            logger.warning("closing a conversation could not end its %s", name, exc_info=True)
            left.append(name)
    if left:
        raise CloseRefused("still_running", f"This could not be ended: {', '.join(left).replace('_', ' ')}. "
                                            "The conversation stays in the list.", 409, ended)
    async with orch.turn_lease(session, max_wait=SETTLE_SECONDS) as free:        # what was cut off is saved
        if not free:
            raise CloseRefused("session_busy", "Its last answer is still ending. Close it again in a moment.", 409, ended)
        if not await asyncio.to_thread(checkpoints.set_archived, session, True, reason="manual"):
            raise CloseRefused("store_unavailable", "It was not put away: the session store is unavailable.", 503, ended)
    return {"ended": ended}
