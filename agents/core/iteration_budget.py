"""
iteration_budget.py — what one actor may spend: rounds (H20.x) and time (H416).

:class:`IterationBudget` is a thread-safe counter that caps how many loop iterations (LLM calls, sub-agent
spawns, pipeline steps) a single actor may burn. `refund()` gives an iteration
back — e.g. for programmatic tool-calling steps that shouldn't eat the budget.

Ported from hermes-agent `agent/iteration_budget.py` (Nous Research, MIT) and
adapted to jarvis conventions; see LICENSES/THIRD_PARTY.md.

:class:`TurnBudget` holds that counter together with the one deadline of an agent's answer.
The orchestrator opens it around the agent (:func:`budget_scope`), and whatever runs inside
asks it how long it may take instead of starting a clock of its own: the tool loop, each tool
call (which runs in a :meth:`~TurnBudget.share` of what is left), a script, a sub-agent, a wait
for the owner, the pause before a failed model call is sent again. A wait for the owner that
``native_human_wait`` has proven is given back to it, so a person's time is not the turn's.
"""

from __future__ import annotations

import asyncio
import contextvars
import math
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from typing import Any


class IterationBudget:
    """Thread-safe iteration counter for an agent or manager.

    Each actor (orchestrator turn loop, sub-agent manager, pipeline) holds its
    own budget. `consume()` returns False once the cap is reached — the caller
    stops instead of looping forever (OWASP unbounded-consumption, cf. K3).
    """

    def __init__(self, max_total: int):
        self.max_total = max(0, int(max_total))
        self._used = 0
        self._lock = threading.Lock()

    def consume(self) -> bool:
        """Try to consume one iteration. Returns True if allowed."""
        with self._lock:
            if self._used >= self.max_total:
                return False
            self._used += 1
            return True

    def refund(self) -> None:
        """Give back one iteration (e.g. for zero-cost bookkeeping turns)."""
        with self._lock:
            if self._used > 0:
                self._used -= 1

    @property
    def used(self) -> int:
        with self._lock:
            return self._used

    @property
    def remaining(self) -> int:
        with self._lock:
            return max(0, self.max_total - self._used)

    def status(self) -> dict:
        with self._lock:
            return {"max_total": self.max_total, "used": self._used,
                    "remaining": max(0, self.max_total - self._used)}


#: From this share of its time or of its rounds on, the model is asked once to finish.
WRAP_UP_AT = 0.8
#: What the tools of an answer leave for its last word: a fifth of its time, at most this.
RESERVE_SHARE, RESERVE_MAX_SECONDS = 0.2, 30.0
#: How much sooner than the time around it something ends, so that it still reports its own
#: end: ``(at most seconds, share of what is left)``.
_SOONER: dict[str, tuple[float, float]] = {
    "answer": (1.0, 0.05), "child": (15.0, 0.15), "script": (2.0, 0.1), "approval": (1.0, 0.1),
}


def _now() -> float:
    return time.monotonic()


class TurnBudget:
    """The one deadline of an answer (or of one call of it), and its rounds."""

    def __init__(self, wall_seconds: float, *, steps: IterationBudget | None = None,
                 inside: TurnBudget | None = None) -> None:
        wall = float(wall_seconds)
        self.wall_seconds = max(0.0, wall) if math.isfinite(wall) else 0.0
        #: The limit a person knows. The tool loop has a little less than the answer it is *inside*.
        self.limit_seconds = self.wall_seconds
        if inside is not None and self.wall_seconds < inside.wall_seconds <= self.wall_seconds + _SOONER["answer"][0]:
            self.limit_seconds = inside.limit_seconds
        self.steps = steps
        self._started = _now()
        self._waits: list[Callable[[], float]] = []
        self._root, self._base = self, 0.0
        self._waited = 0.0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False

    # ── time ─────────────────────────────────────────────────────
    def credit_from(self, seconds: Callable[[], float]) -> None:
        """Give back what *seconds* counts: the time a person was waited for."""
        self._root._waits.append(seconds)
        with suppress(RuntimeError):
            self._root._loop = asyncio.get_running_loop()

    def _credited(self) -> float:
        root = self._root
        if root._waits:
            try:
                here = asyncio.get_running_loop()
            except RuntimeError:            # a tool's thread: the count belongs to the loop
                here = None
            if here is not None and here is root._loop:
                root._waited = max(root._waited, sum(wait() for wait in root._waits))
        return root._waited - self._base

    def spent_seconds(self) -> float:
        return max(0.0, _now() - self._started - self._credited())

    def remaining(self) -> float:
        """Seconds left; 0 once the time is over."""
        return max(0.0, self.wall_seconds - self.spent_seconds())

    def reserve_seconds(self) -> float:
        """What the tools leave for the last word. A single call keeps nothing back."""
        if self._root is not self:
            return 0.0
        return min(RESERVE_SHARE * self.wall_seconds, RESERVE_MAX_SECONDS)

    def for_tool(self, default: float) -> float:
        """How long a tool call started now may take. Late in the answer it may use half of what
        is left, so that there is always time for the last word."""
        left = self.remaining()
        return min(default, left - min(self.reserve_seconds(), left / 2))

    def within(self, kind: str, default: float) -> float:
        """*default*, or what is left when that is less. Something that has to report its own
        end (see ``_SOONER``) ends a little before the time around it does."""
        left = self.remaining()
        most, share = _SOONER.get(kind, (0.0, 0.0))
        return min(default, left - min(most, share * left))

    def used_up_by(self, kind: str) -> bool:
        """Whether something of *kind* that ran out of time now ran out of this budget's (it ends
        sooner, see ``_SOONER``, and so does the tool loop in it), not of a limit of its own."""
        most, share = _SOONER.get(kind, (0.0, 0.0))
        return self.remaining() <= 2 * min(most, share * self.wall_seconds)

    # ── both ─────────────────────────────────────────────────────
    def fraction_spent(self) -> float:
        """The larger of the shares of time and of finished rounds that are used up."""
        time_share = self.spent_seconds() / self.wall_seconds if self.wall_seconds else 1.0
        steps = self.steps
        if steps is None or steps.max_total <= 0:
            return time_share
        return max(time_share, max(0, steps.used - 1) / steps.max_total)     # the last one is starting

    def share(self, seconds: float) -> TurnBudget:
        """The budget of one call inside this one, never longer than what is left."""
        part = TurnBudget(min(seconds, self.remaining()))
        self._credited()
        part._root, part._base = self._root, self._root._waited
        return part

    def close(self) -> None:
        self._closed = True

    @property
    def closed(self) -> bool:
        return self._closed or self._root._closed

    def status(self) -> dict:
        out: dict[str, Any] = {"wall_seconds": self.wall_seconds,
                               "remaining_seconds": round(self.remaining(), 3),
                               "fraction_spent": round(min(1.0, self.fraction_spent()), 4)}
        if self.steps is not None:
            out["rounds"] = self.steps.status()
        return out


_ACTIVE: contextvars.ContextVar[TurnBudget | None] = contextvars.ContextVar("turn_budget", default=None)


@contextmanager
def budget_scope(budget: TurnBudget) -> Iterator[TurnBudget]:
    """*budget* is what the code in this block, and the tasks it starts, may spend. It closes with
    the block: work that goes on after the answer has no part of it any more."""
    token = _ACTIVE.set(budget)
    try:
        yield budget
    finally:
        budget.close()
        _ACTIVE.reset(token)


def active_budget() -> TurnBudget | None:
    budget = _ACTIVE.get()
    return budget if budget is not None and not budget.closed else None


def time_for(kind: str, default: float) -> float:
    """The one timeout resolver: how long something of *kind* may take here. *default* is its
    own limit; the answer it belongs to can only shorten it."""
    budget = active_budget()
    return default if budget is None else budget.within(kind, default)


async def spend(budget: TurnBudget, work: Awaitable[Any]) -> Any:
    """``await work`` for as long as *budget* lasts, else :class:`TimeoutError`. Unlike
    ``asyncio.wait_for`` with a number, it follows a budget that a person's wait prolongs. The
    work stays in this task, so what it binds (the origin of an action) is seen by the caller."""
    loop = asyncio.get_running_loop()
    timer: list[asyncio.TimerHandle] = []
    async with asyncio.timeout(None) as limit:
        def look() -> None:
            left = budget.remaining()
            if left > 0:
                timer[:] = [loop.call_later(left, look)]
            else:
                limit.reschedule(loop.time())

        look()
        try:
            return await work
        finally:
            for handle in timer:
                handle.cancel()


__all__ = ["IterationBudget", "TurnBudget", "WRAP_UP_AT", "active_budget", "budget_scope", "spend", "time_for"]
