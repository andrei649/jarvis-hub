"""The sign on a person's own message that says where its turn stands (H105).

The typing sign says that Nerva is writing in a chat, and the answer says that it is done. Neither
belongs to one message, and a turn that ends without words, or is refused, shows nothing at all. On a
channel whose descriptor says ``supports_reactions`` the message itself carries a sign: ``working``
once its turn runs for as long as the typing sign waits, then how it ended.

* ``done``: it was answered. ``silent``: the agent chose to say nothing;
* ``waiting``: something it asked for waits for a person;
* ``not_done``: it was refused, failed, was stopped, or its answer did not get through.

A message that waits behind another answer of its chat is marked as ``working`` too, from when it
came in (H683): the person sees that it arrived, and its turn takes the sign over.

A message answered at once keeps no sign, its answer stands below it; any other end is shown always.
Where nobody can say how it ended (the hub closes, an answer was not confirmed or will be sent again),
``working`` is taken back and nothing else is claimed. The sign says and does nothing else: it asks for no approval, has no
receipt, and a platform that does not take it changes nothing in the turn.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextvars import ContextVar
from typing import Any

from . import turn_progress
from .send_result import FAILED, PARTIAL, UNKNOWN, SendResult

logger = logging.getLogger("jarvis.channels.turn_sign")

WORKING, DONE, SILENT, WAITING, NOT_DONE = "working", "done", "silent", "waiting", "not_done"
#: Nobody knows how it ended.
UNSURE = "unsure"
SETTING = "channels.turn_reactions"
#: How a turn's outcome (``turn_outcome``) is shown. Any other one is ``not_done``.
_OF_OUTCOME = {"answered": DONE, "command": DONE, "pending_approval": WAITING}
_OF_COMMAND = {"answered": DONE, "queued": WAITING}
#: How long the end of a turn waits for its sign; after that it is set beside the chat's next turn.
CLOSE_WAIT_S = 1.0
_CURSOR = "turn-signs"
_CLOSING: set[asyncio.Task] = set()
_CURRENT: ContextVar[TurnSign | None] = ContextVar("turn_sign", default=None)
#: The sign a message got while it waited for its turn.
_WAITED: ContextVar[TurnSign | None] = ContextVar("turn_sign_waited", default=None)


class TurnSign:
    """The sign of one turn on *message*, an ``(chat, message id)`` of *adapter*."""

    def __init__(self, adapter: Any, message: tuple[Any, int], *, after: float) -> None:
        self._adapter, self._message, self._after = adapter, message, after
        self.state: str | None = None
        self._shown = False
        self.taken = False
        self._ended = asyncio.Event()
        self._task = asyncio.create_task(self._begin(), name="turn-sign")

    def _row(self) -> list:
        return [turn_progress.delivery_ledger.this_boot(), self._adapter.channel_id, *self._message]

    async def _begin(self) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._ended.wait(), self._after)
        if not self._ended.is_set():
            self._shown = True
            turn_progress.note_screen(self._row(), shown=True, cursor=_CURSOR)
            await self._set(WORKING)

    async def _set(self, state: str | None) -> bool:
        """False when the platform may take it a little later."""
        try:
            return await self._adapter.show_turn_sign(*self._message, state) is not False
        except Exception as exc:
            logger.debug("no sign on a message: %s", type(exc).__name__)
            return True

    async def close(self) -> None:
        self._ended.set()
        task = asyncio.create_task(self._finish(), name="turn-sign-close")
        _CLOSING.add(task)
        task.add_done_callback(_CLOSING.discard)
        await asyncio.wait({task}, timeout=CLOSE_WAIT_S)

    async def _finish(self) -> None:
        await asyncio.wait({self._task})        # the first sign lands before the last one
        state = None if self.state == UNSURE else self.state
        if not self._shown and state in (None, DONE):
            return
        for pause in (*turn_progress.REMOVE_AGAIN_S, None):
            if await self._set(state):
                if self._shown:
                    turn_progress.note_screen(self._row(), shown=False, cursor=_CURSOR)
                return
            if pause is None:
                return                          # the next hub takes ``working`` back
            await asyncio.sleep(pause)


@contextlib.asynccontextmanager
async def waited(sign: TurnSign | None):
    """Around the turn of a message that got *sign* while it waited. A turn that wants no sign, or
    never comes to one, takes it back."""
    token = _WAITED.set(sign)
    try:
        yield
    finally:
        _WAITED.reset(token)
        if sign is not None and not sign.taken:
            await sign.close()


def _taken_over(adapter: Any, message: tuple[Any, int]) -> TurnSign | None:
    sign = _WAITED.get()
    if sign is None or sign.taken or (sign._adapter, sign._message) != (adapter, message):
        return None
    sign.taken = True
    return sign


@contextlib.asynccontextmanager
async def shown(adapter: Any, message: tuple[Any, int] | None, *, after: float):
    """The sign of the turn this block runs, or None when *message* gets none."""
    if message is None:
        yield None
        return
    sign = _taken_over(adapter, message) or TurnSign(adapter, message, after=after)
    token = _CURRENT.set(sign)
    try:
        yield sign
    finally:
        _CURRENT.reset(token)
        await sign.close()


def ended(state: str) -> None:
    """The turn running here ended in *state*. A later word replaces an earlier one."""
    sign = _CURRENT.get()
    if sign is not None:
        sign.state = state


def ended_as(outcome: str | None) -> None:
    """The same, from what ``turn_outcome`` recorded, unless something said it more exactly. None
    is a turn that recorded nothing."""
    sign = _CURRENT.get()
    if sign is not None and sign.state is None and outcome is not None:
        sign.state = _OF_OUTCOME.get(outcome, NOT_DONE)


def command_ended(status: str) -> None:
    """The same, for a command (``CommandOutcome.status``). ``continue`` goes on as a turn."""
    if status != "continue":
        ended(_OF_COMMAND.get(status, NOT_DONE))


def delivered(result: Any) -> None:
    """What the answer's delivery changes: one that did not get through was not an answer. One that
    may be there, or that the hub sends again by itself (``redelivery``), is neither."""
    if isinstance(result, SendResult) and not result:
        if (result.status == UNKNOWN or result.reason == "already_tried"
                or (result.status == FAILED and result.reason in turn_progress.delivery_ledger.TRANSIENT)):
            ended(UNSURE)
        elif result.status in (FAILED, PARTIAL):
            ended(NOT_DONE)


async def clear_left(manager: Any, ready: Any, held: Any) -> int:
    """Take back the ``working`` signs of a hub that died (as ``turn_progress.clear_left``)."""
    return await turn_progress.clear_rows(
        manager, ready, held, _CURSOR, lambda adapter, chat, message: adapter.show_turn_sign(chat, message, None))


__all__ = ["DONE", "NOT_DONE", "SETTING", "SILENT", "UNSURE", "WAITING", "WORKING", "TurnSign", "clear_left",
           "command_ended", "delivered", "ended", "ended_as", "shown", "waited"]
