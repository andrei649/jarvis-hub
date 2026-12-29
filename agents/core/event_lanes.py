"""One line per subscriber for the lifecycle events that are only watched (H567, H615).

Both observer buses hand their deliveries to an :class:`EventLanes`: the owner's hooks
(``hooks.runner.observe``) and the activated extensions (``extensions.events``).

* **Order.** The deliveries of one line run one after another, in the order they were put,
  from whichever thread. A line does not wait for another line.
* **Bounds.** A line holds at most ``each`` deliveries (the running one counts) and all lines
  together at most ``total``. A subscriber that hangs fills its own line first.
* **Cancellation.** :meth:`EventLanes.cancel` drops what waits for one subscriber at once and,
  when asked, cancels its delivery that runs. What is put afterwards starts when that one has
  unwound, so two deliveries of one line never overlap.
* A delivery that is cancelled from outside (its event loop is closing) takes the rest of its
  line with it: nothing is started on a loop that is going away.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("jarvis.event_lanes")


@dataclass(slots=True)
class _Delivery:
    owner: str                                   # who can cancel it: a hook's id, an extension's id
    make: Callable[[], Coroutine[Any, Any, Any]]
    context: contextvars.Context


@dataclass(slots=True)
class _Lane:
    loop: Any
    waiting: deque[_Delivery] = field(default_factory=deque)
    current: _Delivery | None = None
    task: asyncio.Task | None = None
    withdrawn: bool = False                      # cancel() ended the running delivery, not its loop


class EventLanes:
    """Ordered, bounded, cancellable deliveries, one line per subscriber."""

    def __init__(self, *, each: int, total: int) -> None:
        self.each, self.total = max(1, int(each)), max(1, int(total))
        self.dropped = 0
        self._dropped_by: dict[str, int] = {}
        self._lanes: dict[str, _Lane] = {}
        self._pending = 0
        self._lock = threading.RLock()

    # ── putting ──────────────────────────────────────────────────────────────
    def put(self, key: str, owner: str, make: Callable[[], Coroutine[Any, Any, Any]], *, loop: Any,
            context: contextvars.Context | None = None) -> bool:
        """Queue one delivery on line *key*, to run on *loop*. False when it was dropped."""
        delivery = _Delivery(owner, make, context if context is not None else contextvars.copy_context())
        with self._lock:
            lane = self._lanes.get(key)
            if lane is not None and lane.loop is not loop and self._abandoned(lane):
                self._forget(key, lane)
                lane = None
            if self._pending >= self.total or (lane is not None and self._length(lane) >= self.each):
                self._drop(owner)
                return False
            if lane is None:
                lane = self._lanes[key] = _Lane(loop)
            lane.waiting.append(delivery)
            self._pending += 1
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is lane.loop:
            self._start(key)
            return True
        try:
            lane.loop.call_soon_threadsafe(self._start, key)
        except Exception:  # noqa: BLE001 - a loop that takes no callback delivers nothing
            with self._lock:
                kept = deque(d for d in lane.waiting if d is not delivery)
                self._pending -= len(lane.waiting) - len(kept)
                lane.waiting = kept
                self._drop(owner)
                self._tidy(key, lane)
            return False
        return True

    @staticmethod
    def _length(lane: _Lane) -> int:
        return len(lane.waiting) + (lane.current is not None)

    @staticmethod
    def _abandoned(lane: _Lane) -> bool:
        """Its loop closed under it, so nothing in it can end by itself."""
        closed = getattr(lane.loop, "is_closed", None)
        return callable(closed) and closed() is True

    def _drop(self, owner: str, count: int = 1) -> None:
        self.dropped += count
        self._dropped_by[owner] = self._dropped_by.get(owner, 0) + count

    def _forget(self, key: str, lane: _Lane) -> None:
        self._pending -= self._length(lane)
        lane.waiting.clear()
        lane.current = None
        self._lanes.pop(key, None)

    def _tidy(self, key: str, lane: _Lane) -> None:
        if not self._length(lane) and self._lanes.get(key) is lane:
            del self._lanes[key]

    # ── running (on the line's loop only) ────────────────────────────────────
    def _start(self, key: str) -> None:
        while True:
            with self._lock:
                lane = self._lanes.get(key)
                if lane is None or lane.current is not None or not lane.waiting:
                    return
                delivery = lane.current = lane.waiting.popleft()
                lane.withdrawn = False
            coroutine = delivery.make()
            try:
                task = lane.loop.create_task(coroutine, context=delivery.context)
            except Exception:  # noqa: BLE001 - this delivery is lost, the next may still run
                coroutine.close()
                logger.debug("an event delivery could not be started", exc_info=True)
                with self._lock:
                    lane.current = None
                    self._pending -= 1
                    self._drop(delivery.owner)
                    self._tidy(key, lane)
                continue
            with self._lock:
                lane.task = task
                stop = lane.withdrawn            # cancelled between the two locks
            task.add_done_callback(lambda done, lane=lane: self._ended(key, lane, done))
            if stop:
                task.cancel()
            return

    def _ended(self, key: str, lane: _Lane, task: asyncio.Task) -> None:
        with self._lock:
            if self._lanes.get(key) is not lane or lane.task is not task:
                return
            lane.current, lane.task = None, None
            self._pending -= 1
            if task.cancelled() and not lane.withdrawn:
                for delivery in lane.waiting:
                    self._drop(delivery.owner)
                self._pending -= len(lane.waiting)
                lane.waiting.clear()
            self._tidy(key, lane)
        if not task.cancelled() and task.exception() is not None:
            logger.info("an event delivery failed", exc_info=task.exception())
        self._start(key)

    # ── ending ───────────────────────────────────────────────────────────────
    def cancel(self, owner: str | None, *, running: bool) -> int:
        """Drop every delivery that waits for *owner* (``None``: for anyone), and with *running*
        cancel the one under way. Returns how many never ran. Safe from any thread; it waits
        for nothing, so it may be called while the delivery holds something the caller holds."""
        stopped, gone = [], 0
        with self._lock:
            for key, lane in list(self._lanes.items()):
                kept = deque(d for d in lane.waiting if owner is not None and d.owner != owner)
                gone += len(lane.waiting) - len(kept)
                self._pending -= len(lane.waiting) - len(kept)
                lane.waiting = kept
                if running and lane.current is not None and owner in (None, lane.current.owner):
                    lane.withdrawn = True
                    if lane.task is not None:
                        stopped.append((lane.loop, lane.task))
                self._tidy(key, lane)
        for loop, task in stopped:
            self._cancel_task(loop, task)
        return gone

    @staticmethod
    def _cancel_task(loop: Any, task: asyncio.Task) -> None:
        try:
            here = asyncio.get_running_loop() is loop
        except RuntimeError:
            here = False
        try:
            if here:
                task.cancel()
            else:
                loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:                     # the loop is closed: the task cannot go on either
            logger.debug("an event delivery's loop is closed", exc_info=True)

    async def drain(self, timeout: float | None = None) -> int:
        """Wait until every line is empty, or for *timeout* seconds. Returns how many
        deliveries there were. A line of another loop is not waited for."""
        here = asyncio.get_running_loop()
        end = None if timeout is None else time.monotonic() + timeout
        with self._lock:
            found = self._pending
        idle = 0
        while idle < 50:
            with self._lock:
                mine = [lane for lane in self._lanes.values() if lane.loop is here]
                tasks = {lane.task for lane in mine if lane.task is not None}
            if not mine or (end is not None and time.monotonic() >= end):
                break
            if tasks:
                idle = 0
                await asyncio.wait(tasks, timeout=None if end is None else max(0.0, end - time.monotonic()),
                                   return_when=asyncio.FIRST_COMPLETED)
            else:
                idle += 1
            await asyncio.sleep(0)               # the callbacks that start the next ones
        return found

    async def aclose(self, grace: float) -> None:
        """Give what is under way *grace* seconds, then end it and drop the rest."""
        await self.drain(timeout=grace)
        self.cancel(None, running=True)
        await self.drain(timeout=grace)

    # ── what the owner is shown ──────────────────────────────────────────────
    @property
    def pending(self) -> int:
        with self._lock:
            return self._pending

    def counts(self, owner: str) -> dict[str, int]:
        """``waiting`` (the running one not counted) and ``dropped`` for one subscriber."""
        with self._lock:
            return {"waiting": sum(d.owner == owner for lane in self._lanes.values() for d in lane.waiting),
                    "dropped": self._dropped_by.get(owner, 0)}

    def forget_counts(self, owner: str) -> None:
        with self._lock:
            self._dropped_by.pop(owner, None)


__all__ = ["EventLanes"]
