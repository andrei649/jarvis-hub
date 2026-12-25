"""H426 — what a finished turn leaves behind is recorded after it, in order, one step at a time.

The records a turn is followed by (its checkpoint, its interactions and their cost, the audit
line, living memory, the trace) used to be a chain of awaits inside the turn: a store that did
not answer held the reply, and one that raised lost it and every record after it. The hub now
queues them as one entry. Entries run one after another, each behind the save of the
conversation it is about, and each step on its own: one that fails is named in the log and the
next one runs. The turn gives its entry the same short moment as its save
(``persist_lane.SAVE_GRACE``) and then goes on without it.

What a turn cost does not wait there: it has a queue of its own (:func:`bills_of`).

A conversation change closes the conversation it leaves through the same queue
(``Orchestrator.new_session``), so that checkpoint never overtakes the last turn's records.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Awaitable, Callable, Sequence

from .memory import persist_lane

logger = logging.getLogger("jarvis.after_turn")

Step = tuple[str, Callable[[], object]]


class AfterTurn:
    def __init__(self) -> None:
        self._pending: dict[asyncio.Task, tuple[str, float]] = {}
        self._tail: asyncio.Task | None = None
        self._generation = 0

    def _here(self, session_id: str | None = None) -> list[asyncio.Task]:
        loop = asyncio.get_running_loop()
        return [task for task, (sid, _at) in self._pending.items()
                if task.get_loop() is loop and session_id in (None, sid)]

    def behind(self) -> bool:
        """Whether an entry already outlasted a turn's grace: the next turn does not wait again."""
        return any(time.monotonic() - at > persist_lane.SAVE_GRACE for _sid, at in self._pending.values())

    def submit(self, session_id: str | None, steps: Sequence[Step], *,
               first: Callable[[], Awaitable[object]] | None = None) -> asyncio.Task:
        """Queue *steps* behind every entry before it, in a copy of the caller's context.
        *first* is waited for before they start (the save they follow)."""
        previous = self._tail
        if previous is not None and (previous.done() or previous.get_loop() is not asyncio.get_running_loop()):
            previous = None
        generation = self._generation

        async def run() -> None:
            if previous is not None:
                await asyncio.wait({previous})
            if first is not None:
                await self._step("save", first)
            for name, step in steps:
                if generation != self._generation:      # the owner erased what this was about
                    break
                await self._step(name, step)

        task = self._tail = asyncio.create_task(run(), name="after-turn")
        self._pending[task] = (str(session_id or ""), time.monotonic())
        task.add_done_callback(lambda done: self._pending.pop(done, None))
        return task

    @staticmethod
    async def _step(name: str, step: Callable[[], object]) -> None:
        try:
            result = step()
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.warning("after-turn step '%s' failed; the ones after it still run", name, exc_info=True)

    async def settled(self, session_id: str | None = None, timeout: float | None = None) -> bool:
        """Wait, at most *timeout* seconds, for what is queued so far (about one conversation, or
        all of it); whether it has ended."""
        waiting = self._here(session_id)
        if waiting:
            await asyncio.wait(waiting, timeout=timeout)
        return all(task.done() for task in waiting)

    def discard(self) -> None:
        """A forget: no step that has not begun yet is run."""
        self._generation += 1

    async def drain(self, budget: float) -> dict:
        """The hub's stop: what is queued gets *budget* seconds; then it is dropped and counted."""
        waiting = self._here()
        if waiting:
            await asyncio.wait(waiting, timeout=max(0.0, float(budget)))
        left = [task for task in waiting if not task.done()]
        if left:
            self.discard()
        return {"queued": len(waiting), "abandoned": len(left)}


def queue_of(orch) -> AfterTurn:
    """The hub's queue, made on first use (a test double is built without ``__init__``)."""
    return orch.__dict__.setdefault("_after_turn", AfterTurn())


def bills_of(orch) -> AfterTurn:
    """The queue of what turns cost. One of its own: the daily limit is only as good as the ledger,
    so a bill waits for earlier bills and for nothing else, and a forget does not drop it."""
    return orch.__dict__.setdefault("_turn_bills", AfterTurn())


async def moment(task: asyncio.Task | None) -> None:
    """Give a queued entry the time a turn has for its own save."""
    if task is not None and not task.done():
        await asyncio.wait({task}, timeout=persist_lane.SAVE_GRACE)


async def settled(orch, session_id: str | None = None, timeout: float = persist_lane.SETTLE_BUDGET) -> bool:
    """Wait, at most *timeout* seconds, until a conversation is on disk with everything its last
    turns leave behind (every conversation without *session_id*); whether it is. For whoever is
    about to delete, copy, move or leave it: it holds that turn's lease, but no lock."""
    deadline = time.monotonic() + timeout
    conversation = getattr(getattr(orch, "memory", None), "conversation", None)
    wait = getattr(conversation, "settled", None)
    saved = await wait(session_id, timeout) if callable(wait) else True
    for name in ("_after_turn", "_turn_bills"):
        queue = getattr(orch, "__dict__", {}).get(name)
        if queue is not None:
            saved = await queue.settled(session_id, max(0.0, deadline - time.monotonic())) and saved
    return saved
