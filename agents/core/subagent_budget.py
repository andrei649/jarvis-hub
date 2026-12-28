"""H608 — what one sub-agent may use, and what it has used.

Three limits, each for one child, each only able to lower what the hub allows anyway:

* ``timeout_seconds`` — its wall clock (at most ``autonomy.subagent_timeout_seconds``);
* ``max_turns`` — rounds of its tool loop (at most ``llm.tool_loop_max_iterations``);
* ``max_cost_usd`` — what its requests to cloud models may cost. It holds before a request is
  sent: the most the request can cost (``cloud_ledger``) must fit in what is left, beside what
  was spent and what is set aside for requests whose cost is not known yet. A model without a
  known price does not fit. A model on this computer costs nothing.

The time and turn limits hold for each run. The cost limit holds for the task: a child that
goes on, after an approval or an interruption, starts with what the earlier runs spent.

A child counts its own requests. The receipt of the turn that delegated still has them too,
and two children that run at the same time are not billed for each other.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from .iteration_budget import TurnBudget
from .turn_usage import TurnUsage, child_usage_scope

logger = logging.getLogger("jarvis.subagent_budget")

LIMITS = ("timeout_seconds", "max_turns", "max_cost_usd")
MAX_TIMEOUT_SECONDS = 3600
MAX_TURNS = 32
MAX_COST_USD = 1000.0

#: The meters the code in flight counts in: its own sub-agent's last, and that of each
#: sub-agent it was started under, whose cost limit it is spending too.
_METERS: ContextVar[tuple[ChildMeter, ...]] = ContextVar("nerva_child_meters", default=())


def limits_problem(value: object) -> str | None:
    """What is wrong with the ``limits`` of a spawn, or None."""
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) - set(LIMITS):
        return f"limits is an object with only {', '.join(LIMITS)}"
    seconds, turns, cost = (value.get(name) for name in LIMITS)
    if seconds is not None and (type(seconds) is not int or not 1 <= seconds <= MAX_TIMEOUT_SECONDS):
        return f"timeout_seconds is a whole number from 1 to {MAX_TIMEOUT_SECONDS}"
    if turns is not None and (type(turns) is not int or not 1 <= turns <= MAX_TURNS):
        return f"max_turns is a whole number from 1 to {MAX_TURNS}"
    if cost is not None and (type(cost) not in (int, float) or not math.isfinite(cost) or not 0 <= cost <= MAX_COST_USD):
        return f"max_cost_usd is a number from 0 to {MAX_COST_USD:g}"
    return None


def limits_of(value: object) -> dict[str, Any]:
    """The limits that were named, or {} (also for a record that is not readable: what the hub
    allows still holds)."""
    if limits_problem(value) is not None or not isinstance(value, Mapping):
        return {}
    return {name: value[name] for name in LIMITS if value.get(name) is not None}


class ChildMeter:
    """What one run of a sub-agent has used."""

    def __init__(self, *, max_turns: int | None = None, max_cost_usd: float | None = None,
                 spent_before: float = 0.0, on_turn: Callable[[int], None] | None = None,
                 on_over: Callable[[dict[str, Any]], None] | None = None,
                 on_spend: Callable[[], Awaitable[None]] | None = None) -> None:
        self.usage = TurnUsage()
        self.max_turns = max_turns
        self.max_cost_usd = max_cost_usd
        self.spent_before = max(0.0, float(spent_before))
        self.turns = 0
        self.over: dict[str, Any] | None = None
        self.last_word = False      #: its turns ran out, and its model still wrote what it has (H416)
        self.time: TurnBudget | None = None     #: the time of the run
        self.out_of_time = False    #: its turn ended because that time was over, and gave no answer
        self.closed = False
        self._on_turn, self._on_over, self._on_spend = on_turn, on_over, on_spend
        self._lock = threading.Lock()
        self._rows: list[Any] = []

    # ── turns ────────────────────────────────────────────────────────────────

    def turn(self) -> None:
        self.turns += 1
        if self._on_turn is not None:
            self._on_turn(self.turns)

    def turns_ran_out(self, limit: int, *, last_word: bool = False) -> None:
        self.last_word = last_word
        self.over = self.over or {
            "error": "budget_turns",
            "detail": f"it used the {limit} model turn{'' if limit == 1 else 's'} it was allowed and had not finished"}

    def deadline(self) -> None:
        self.out_of_time = self.out_of_time or (self.time is not None and self.time.used_up_by("answer"))

    # ── cost ─────────────────────────────────────────────────────────────────

    def spent_usd(self) -> float:
        """Spent and set aside, the earlier runs of the task included."""
        with self._lock:
            return self.spent_before + sum(row.counted_usd for row in self._rows)

    def hold(self, row: Any, *, free: bool, model: str) -> str | None:
        """Count a request about to leave, or say why it does not fit."""
        if self.closed or free:
            return None
        bound = getattr(row, "bound_usd", None)
        if self.max_cost_usd is None:
            if row is not None:
                with self._lock:
                    self._rows.append(row)
            return None
        if bound is None:
            return (f"{model} has no known price, so its cost limit of ${self.max_cost_usd:g} cannot be kept with it. "
                    "Use a model with a known price or one on this computer, or give the task no cost limit.")
        with self._lock:
            taken = self.spent_before + sum(held.counted_usd for held in self._rows)
            if taken + bound > self.max_cost_usd:
                return (f"its next request to {model} could cost up to ${bound:.4f}, and ${max(0.0, self.max_cost_usd - taken):.4f} "
                        f"of its ${self.max_cost_usd:g} is left")
            self._rows.append(row)
        return None

    async def held(self) -> None:
        """A request was counted: write the amount down before it leaves."""
        if self.max_cost_usd is not None and self._on_spend is not None:
            await self._on_spend()

    def refuse(self, why: str) -> None:
        if self.over is None:
            self.over = {"error": "budget_cost", "detail": why}
            if self._on_over is not None:
                self._on_over(self.over)

    # ── the record ───────────────────────────────────────────────────────────

    def used(self) -> dict[str, Any]:
        """``turns``, ``model_calls``, tokens and cost of this run. ``complete`` is false when a
        provider did not say what a request used; the numbers are then what is known."""
        return {"turns": self.turns, **self.usage.known_totals(),
                "spent_usd": round(self.spent_usd(), 6)}

    def close(self) -> None:
        self.closed = True
        self.usage.close()


# ── the code in flight ───────────────────────────────────────────────────────


@contextmanager
def meter_scope(meter: ChildMeter | None, time: TurnBudget | None = None) -> Iterator[None]:
    """Run the block as the sub-agent of *meter*, which has *time*."""
    if meter is None:
        yield
        return
    meter.time = time
    token = _METERS.set((*_METERS.get(), meter))
    try:
        with child_usage_scope(meter.usage):
            yield
    finally:
        _METERS.reset(token)
        meter.close()


def _mine() -> ChildMeter | None:
    meters = _METERS.get()
    return meters[-1] if meters and not meters[-1].closed else None


def turn_limit(configured: int) -> int:
    """How many rounds the tool loop that starts now may make: the hub's number, or what is
    left of the sub-agent's own. A sub-agent whose turn starts several loops has one number."""
    meter = _mine()
    if meter is None or meter.max_turns is None:
        return configured
    return min(configured, max(0, meter.max_turns - meter.turns))


def note_turn() -> None:
    """A round of the tool loop starts."""
    meter = _mine()
    if meter is not None:
        meter.turn()


def may_have_last_word() -> bool:
    """Whether a loop whose rounds are used up may ask its model once more, without tools (H416).
    A sub-agent that was given ``max_turns`` makes no request beyond that number."""
    meter = _mine()
    return meter is None or meter.max_turns is None


def note_turns_ran_out(limit: int, *, last_word: bool = False) -> None:
    """The tool loop ended because its rounds were used up; *last_word*: its model still wrote
    what it has."""
    meter = _mine()
    if meter is not None:
        meter.turns_ran_out(meter.turns or limit, last_word=last_word)


def note_deadline() -> None:
    """A turn ran out of time without an answer. Its clock ends a little before that of the
    sub-agent it is the turn of (H416); that sub-agent was then stopped at its time limit."""
    meter = _mine()
    if meter is not None:
        meter.deadline()


def _count(request: Any, backend: str) -> tuple[list[ChildMeter], str | None]:
    from .llm import cloud_ledger

    meters = [meter for meter in _METERS.get() if not meter.closed]
    if not meters or not cloud_ledger.is_billable(request):
        return [], None
    row = cloud_ledger.row_of(request)
    free = row is None and cloud_ledger.costs_nothing(request, backend)
    model = getattr(row, "model", None) or "this model"
    for meter in meters:
        why = meter.hold(row, free=free, model=model)
        if why is not None:
            meters[-1].refuse(why)          # the one that asked is stopped, also at an outer limit
            return meters, why
    return meters, None


async def admit(request: Any, backend: str) -> str | None:
    """Before a model request leaves, after the daily limit let it through: why it does not fit
    in the sub-agent's own cost limit, or None. Costs nothing outside a sub-agent."""
    if not _METERS.get():
        return None
    meters, why = _count(request, backend)
    if why is None:
        try:
            for meter in meters:
                await meter.held()
        except BaseException:              # cancelled here: it never leaves, so nothing stays set aside
            from .llm import cloud_ledger

            cloud_ledger.never_sent(request)
            raise
    return why


def admit_sync(request: Any, backend: str) -> str | None:
    return _count(request, backend)[1] if _METERS.get() else None


__all__ = ["ChildMeter", "LIMITS", "MAX_TURNS", "admit", "admit_sync", "limits_of", "limits_problem", "may_have_last_word",
           "meter_scope", "note_deadline", "note_turn", "note_turns_ran_out", "turn_limit"]
