"""session_processes.py: the background programs of one conversation (H241).

``environments/processes.py`` keeps the programs of the whole hub, and each remembers the conversation its start
was asked for in. Here is the question which of them are *this* conversation's: for a window that shows them, for
``/processes here`` and for an agent, which may not end what another conversation left running.

A conversation is more than one session id. ``/undo``, ``/retry`` and a chat's daily rollover go on under a new
one, and the programs go with it (:func:`moved`). A conversation that was continued into a new part is all of its
parts. A copy (``/branch``) is another conversation and has none of the original's programs.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from .environments.processes import Processes, ProcessRefused, session_of

logger = logging.getLogger("jarvis.session_processes")

NOT_HERE = "This conversation has no background program with that id."


def parts(orch: Any, session: str) -> set[str]:
    """Every session id of the conversation that *session* is part of."""
    members = getattr(getattr(orch, "checkpoints", None), "lineage_members", None)
    return {session, *(members(session) if callable(members) else ())} - {""}


async def owned(orch: Any, held: Processes, session: str, *, running: bool = False, limit: int = 50) -> list[dict]:
    """The programs of the conversation *session*, newest first."""
    return await asyncio.to_thread(lambda: held.list(running=running, limit=limit, sessions=parts(orch, session)))


async def find(orch: Any, held: Processes, session: str, ident: object) -> dict:
    """The program *ident* of the conversation *session*. One of another conversation is not found, as one that
    does not exist: this answer does not say that it runs."""
    def look() -> dict:
        record = held.get(ident)
        if session_of(record) not in parts(orch, session):
            raise ProcessRefused("process_unknown", NOT_HERE)
        return record

    return await asyncio.to_thread(look)


def elsewhere(orch: Any, record: Any, session: str) -> bool:
    """Whether *record* was asked for in a conversation, and that is another one than *session*."""
    asked_in = session_of(record)
    return bool(asked_in) and asked_in not in parts(orch, session)


def moved(old: str, new: str, *, channel: str | None = None) -> None:
    """The conversation *old* goes on as *new*. Never raises: a program that stays behind is still in the list of
    all programs, and the conversation has moved already."""
    from .app_state import get_orch

    held = getattr(get_orch(), "processes", None)
    if not isinstance(held, Processes):
        return
    try:
        held.moved(old, new, channel=channel)
    except Exception:
        logger.warning("background programs could not follow %s -> %s", old, new, exc_info=True)


__all__ = ["NOT_HERE", "elsewhere", "find", "moved", "owned", "parts"]
