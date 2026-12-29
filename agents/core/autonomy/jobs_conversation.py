"""H115 — the chat in Nerva that a job was set in, as a place its result can go.

A reminder typed in the app or in ``nerva chat`` has no chat to send to: its place is the saved
conversation. The result is added there as Nerva's message, under the conversation's turn lease
(so a running answer is finished first), and marks it unread in every open window.

What never goes into a conversation: words that came from outside (a script, a watched page, a
brief's titles), because the owner's next message there acts on what it reads; and the answer of a
strictly local agent, because a cloud model may answer in that conversation later.
"""

from __future__ import annotations

import asyncio
import contextvars
from typing import Any

from .. import session_loops
from ..channels.session_mirror import NERVA_TEXT, OUTSIDE_TEXT, _without_bank_figures

#: How the address of such a place starts. A Telegram address is a number, so the two never meet.
PREFIX = "conversation:"
#: The surfaces whose chats are saved conversations of the owner on this hub.
SURFACES = frozenset({"web", "cli"})
FROM_OUTSIDE = "text that came from outside is not put into a chat in Nerva"
#: The two ends of a conversation: a result for it goes home instead.
DELETED, ARCHIVED = "that chat was deleted", "that chat was archived"
LOCAL_AGENT = "the answer of an agent that stays on this computer is not put into a chat in Nerva"


class NotStored(RuntimeError):
    """Nothing was added; the message is the reason. *gone*: the conversation will not come back."""

    def __init__(self, reason: str, *, gone: bool = False) -> None:
        super().__init__(reason)
        self.gone = gone


def is_conversation(address: Any) -> bool:
    return isinstance(address, str) and address.startswith(PREFIX)


def record_of(orch: Any, principal: Any) -> dict | None:
    """The conversation the owner is speaking in, when this hub keeps it."""
    from ..principal import PRIVATE, audience_of

    channel, session = getattr(principal, "channel", ""), str(getattr(orch, "session_id", None) or "")
    if channel not in SURFACES or getattr(principal, "admin", False) is not True or audience_of(principal) != PRIVATE:
        return None
    if not session or problem(orch, session):
        return None
    return {"channel": channel, "session": session}


def problem(orch: Any, session: str) -> str:
    """Why *session* cannot take a message, or "". Read again at each run."""
    row = getattr(getattr(orch, "checkpoints", None), "session_row", None)
    found = row(session) if callable(row) else None
    if found is None:
        return DELETED
    from ..session_background_store import _archived

    return ARCHIVED if _archived(found.get("metadata")) else ""


class Conversation:
    """One conversation for one job. Stands where a channel's adapter does in a destination."""

    def __init__(self, orch: Any, author: str) -> None:
        self._orch, self._author = orch, author

    async def deliver(self, address: str, text: str, *, check: Any) -> None:
        """Add *text*, or raise :class:`NotStored`. *check* runs once the conversation is held,
        because the job can be removed or stopped while an answer there was being written."""
        # In a context of its own: a run must not lend its session, tools or lease to the chat.
        await asyncio.create_task(self._add(address.removeprefix(PREFIX), text, check),
                                  context=contextvars.Context())

    async def _add(self, session: str, text: str, check: Any) -> None:
        from ..action_origin import DEFAULT_ACTION_ORIGIN, INBOUND_ACTION_ORIGIN, bind_action_origin
        from ..channels.outbound_safety import redact_secrets

        if self._author == OUTSIDE_TEXT:
            raise NotStored(FROM_OUTSIDE)
        async with self._orch.turn_lease(session) as held:
            if not held:
                raise NotStored("that chat was still answering another message")
            why = problem(self._orch, session)
            if why:
                raise NotStored(why, gone=True)
            try:
                check()
            except ValueError as exc:
                raise NotStored(str(exc)) from exc
            if await session_loops._open_conversation(self._orch, session):
                raise NotStored("that chat could not be opened")
            # What a model wrote may rest on something it read: the chat counts as one that read it (H443).
            bind_action_origin(INBOUND_ACTION_ORIGIN if self._author == NERVA_TEXT else DEFAULT_ACTION_ORIGIN)
            await self._orch.memory.add_turn(
                session, "assistant", redact_secrets(_without_bank_figures(self._orch, text)), channel="web")
        await session_loops._tell_windows(self._orch, session, "reply")


__all__ = ["ARCHIVED", "Conversation", "DELETED", "FROM_OUTSIDE", "LOCAL_AGENT", "NotStored", "PREFIX", "is_conversation", "problem", "record_of"]
