"""What a turn is doing while there is nothing of its answer to show yet (H412).

A compaction can wait for a model to write a summary, and a page named with ``@url:`` for a
web site. Whoever draws the turn as it runs (``/chat/stream``, a reply written in place on a
channel) listens here and shows one line at a time; the next line, or the first words of the
answer, take its place. A line is never the record of anything: what a compaction did is in the
answer, in the notices beside it and in the audit log (H390).

Without a listener (``POST /chat``, a scheduled job, a delegated child) a line goes nowhere. A
line holds no words of the conversation.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from contextvars import ContextVar
from typing import Any

logger = logging.getLogger("jarvis.turn_status")

COMPACTION = "compaction"
PAGE = "page"
#: The last line of a piece of work; nothing of its kind is running after it.
DONE = "done"

_listener: ContextVar[_Ear | None] = ContextVar("jarvis_turn_status", default=None)


class _Ear:
    def __init__(self, hear: Callable[[dict[str, Any]], None]) -> None:
        self._tell, self._open, self._phase = hear, True, {}

    def hear(self, kind: str, phase: str, text: str, outcome: str) -> bool:
        if not self._open:              # work left over from a turn that has ended
            return False
        self._phase[kind] = phase
        row = {"kind": kind, "phase": phase, "text": text}
        try:
            self._tell({**row, "outcome": outcome} if outcome else row)
        except Exception:  # noqa: BLE001 - a line that cannot be shown never costs the turn
            logger.debug("a status line was not shown", exc_info=True)
        return True

    def unfinished(self, kind: str) -> bool:
        return self._phase.get(kind, DONE) != DONE

    def close(self) -> None:
        self._open = False


@contextlib.contextmanager
def listening(hear: Callable[[dict[str, Any]], None]) -> Iterator[_Ear]:
    """Give *hear* every line of this turn. It may be called from a worker thread."""
    ear = _Ear(hear)
    token = _listener.set(ear)
    try:
        yield ear
    finally:
        ear.close()
        _listener.reset(token)


def say(kind: str, phase: str, text: str, *, outcome: str = "") -> bool:
    """One line about what runs now; whether someone could be told."""
    ear = _listener.get()
    return ear is not None and ear.hear(kind, phase, text, outcome)


def unfinished(kind: str) -> bool:
    """Whether the last line of *kind* said that something runs."""
    ear = _listener.get()
    return ear is not None and ear.unfinished(kind)


@contextlib.asynccontextmanager
async def written_into(draft: Any) -> AsyncIterator[None]:
    """Show the lines in *draft*, the message a channel edits in place, until its final text
    replaces them. *draft* is None on a channel that cannot edit: nothing is shown there."""
    if draft is None:
        yield
        return
    waiting: asyncio.Queue[str | None] = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def hear(row: dict[str, Any]) -> None:
        if row["phase"] != DONE:        # the answer says that one
            loop.call_soon_threadsafe(waiting.put_nowait, row["text"])

    async def write() -> None:
        while (line := await waiting.get()) is not None:
            await draft.push(line + "\n")

    writer = asyncio.create_task(write(), name="channel-status-lines")
    try:
        with listening(hear):
            yield
    finally:
        # Never cut off in the middle of a frame: a frame that may or may not have arrived
        # would keep the answer from taking its place.
        await asyncio.sleep(0)          # the last line is in the queue before its end is
        waiting.put_nowait(None)
        await writer


__all__ = ["COMPACTION", "DONE", "PAGE", "listening", "say", "unfinished", "written_into"]
