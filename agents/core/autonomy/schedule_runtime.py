"""schedule_runtime.py — what makes a work run continue without being asked.

The supervisor advances a run one step when someone ticks it. This module decides
*when* that happens, so a goal approved on Tuesday is still being worked at 3am on
Thursday. It is the difference between an agent you drive and a company that
keeps going.

Waking is not a licence, so the rules are about restraint, not throughput:

* **Never advance a run that should not be running.** A terminal run and a run
  whose budget is spent are skipped without a tick. A stopping run gets only the
  supervisor's stop settlement; it cannot dispatch another step.
* **A blocked run does not get poked.** It is waiting on the owner's decision;
  ticking it changes nothing and adds noise. It becomes due again only once the
  decision lands and something resumes it. It does not outlive its own end, though
  (H073): past its deadline, or with a limit spent and no ask left open, no answer can
  resume it, so it is ``budget_spent`` and settled like any other. Before that an open
  ask keeps it: the owner may still say yes to that one step.
* **A parked run does not get poked either (H464).** A run waiting on a build, a
  deploy or a clock carries a barrier; while it holds, the run is skipped as
  ``waiting`` and no tick — so no step of budget — is spent asking "is it done
  yet?". The check clears a stale barrier as it goes, so the run is due again on
  the first sweep after the process exits, the trigger fires or the time passes.
  A spent budget outranks a barrier: the cap only covers the wall clock, so a
  steps budget spent while parked must read ``budget_spent``, never ``waiting`` —
  and the scheduler clears that run's barrier itself (``why=budget_spent``,
  ``by=scheduler``), since a spent run is never ticked for the check to clear it.
* **Night hours are quiet hours for attention, not for work.** During the night
  window a run may still take steps, but a step that would interrupt the owner is
  deferred to the morning. This mirrors `is_night_window` in the existing worker
  rather than inventing a second notion of night.
* **One run at a time by default.** ``max_concurrent`` bounds how many runs the
  scheduler is willing to advance per sweep, so enabling company mode on a box
  with ten open goals does not mean ten simultaneous agents.
* **A spent run is settled, not forgotten (H464d).** A run whose budget is spent is
  never ticked, so the supervisor's own settle never reached it and it stayed open —
  ``planning`` or ``working``, no reason — for ever. The sweep hands it to
  ``settle_spent`` (the supervisor's), which re-reads the budget and settles it the
  way any spent run is settled; a budget that merely could not be read is skipped as
  ``budget_spent`` but never settled on that account.
* **A sweep a moment early is the same sweep.** The timer fires on a fixed schedule
  and each sweep reads the clock a few milliseconds late, so "one interval since the
  last tick" allows :data:`DUE_SLACK_SECONDS` of slack (at most 1 % of the interval);
  without it a run is skipped on every sweep that happens to start earlier than the
  one before (H464d).
* **Nothing here retries.** A tick that failed is the supervisor's business; the
  scheduler simply comes back at the next interval. A scheduler with its own retry
  loop would multiply the supervisor's failure budget behind its back.
* **Sweeps are idempotent and stateless.** Everything the scheduler needs is in
  the ledger, so a restart resumes correctly and two sweeps in a row cannot
  double-spend a step (the ledger's budget is the real bound).

Default-off with the rest of company mode: ``ScheduleConfig.enabled`` is ``False``
and the caller checks ``JARVIS_COMPANY_MODE`` before constructing one.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from agents.core import owner_clock
from agents.core.autonomy.work_runs import TERMINAL_STATUSES

logger = logging.getLogger("jarvis.schedule_runtime")

FLAG = "JARVIS_COMPANY_MODE"

# How early a sweep may start and still count as one interval after a run's last
# tick (capped at 1 % of the interval): the timer's own jitter, never a real early
# sweep (H464d).
DUE_SLACK_SECONDS = 1.0

# Why a run was not advanced this sweep. Every skip is reported: a silently
# skipped run looks identical to one that had nothing to do.
SKIP_REASONS = (
    "terminal",        # already finished; a record, not a resource
    "stopping",        # a stop is in flight — the supervisor closes it out
    "blocked",         # waiting on the owner; poking it changes nothing
    "budget_spent",    # a limit is already out
    "waiting",         # parked on a process, a trigger or a clock (H464)
    "not_due",         # its interval has not elapsed
    "at_capacity",     # max_concurrent reached this sweep
)


@dataclass(frozen=True)
class ScheduleConfig:
    enabled: bool = False
    # Seconds between ticks for one run. The default is deliberately unhurried:
    # a work run is measured in hours, and a tighter loop mostly buys wasted
    # model calls against an approval that has not arrived yet.
    interval_seconds: float = 300.0
    max_concurrent: int = 1
    # Local hours during which a step that would interrupt the owner is deferred.
    # Work continues; only the interruption waits.
    night_start: int = 23
    night_end: int = 6

    def __post_init__(self) -> None:
        if self.interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        if self.max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        for hour in (self.night_start, self.night_end):
            if not 0 <= int(hour) <= 23:
                raise ValueError("night window hours must be 0-23")


def due_slack(interval_seconds: float) -> float:
    """The slack :meth:`ScheduleRuntime.due` allows on the per-run interval."""
    return min(DUE_SLACK_SECONDS, 0.01 * float(interval_seconds))


def next_due_after_tick(sweep_seconds: float, interval_seconds: float) -> float:
    """Seconds from a run's tick to the first later sweep on which it is due again.

    Sweeps come every ``sweep_seconds``; a run is due once ``interval_seconds``
    (less :func:`due_slack`) have passed since its last tick. So it is due on the
    first sweep that far on: one sweep when the sweep is at least the interval, else
    the first multiple of the sweep past the interval — 360 s for a 120 s sweep and a
    300 s interval, 400 s for a 200 s sweep. The hub's park before grading stops this
    much (and a minute) short of the run's end, so the run is still due, and graded,
    on a sweep before its time runs out (H464d).
    """
    sweep, interval = float(sweep_seconds), float(interval_seconds)
    if not (math.isfinite(sweep) and sweep > 0):
        return interval
    sweeps = max(1, math.ceil((interval - due_slack(interval)) / sweep))
    return sweep * sweeps


@dataclass(frozen=True)
class SweepEntry:
    run_id: str
    ticked: bool
    reason: str = ""
    outcome: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id, "ticked": self.ticked,
            "reason": self.reason, "outcome": self.outcome,
        }


@dataclass(frozen=True)
class SweepResult:
    entries: tuple[SweepEntry, ...]
    at: float

    @property
    def ticked(self) -> tuple[str, ...]:
        return tuple(e.run_id for e in self.entries if e.ticked)

    @property
    def skipped(self) -> dict[str, str]:
        return {e.run_id: e.reason for e in self.entries if not e.ticked}

    def as_dict(self) -> dict[str, Any]:
        return {
            "at": self.at,
            "ticked": list(self.ticked),
            "skipped": self.skipped,
            "entries": [e.as_dict() for e in self.entries],
        }


def is_night(hour: int, *, start: int, end: int) -> bool:
    """True inside the night window, which may wrap past midnight."""
    hour, start, end = int(hour) % 24, int(start) % 24, int(end) % 24
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


class ScheduleRuntime:
    """Decides which runs to advance, and ticks them through the supervisor.

    ``tick`` is the supervisor's own ``tick(run_id)``. ``clock`` and ``local_hour``
    are injectable so night-window behaviour is testable without waiting for 3am.
    """

    def __init__(
        self,
        ledger: Any,
        *,
        tick: Callable[[str], Any],
        reconcile: Callable[[], Any] | None = None,
        config: ScheduleConfig | None = None,
        clock: Callable[[], float] = time.time,
        local_hour: Callable[[], int] | None = None,
        barrier_active: Callable[[str], bool] | None = None,
        settle_spent: Callable[[str], Any] | None = None,
    ) -> None:
        self._ledger = ledger
        self._tick = tick
        # H464d: settles a run the sweep skips as budget_spent (the supervisor's
        # ``settle_spent``). Optional, so a scheduler built without one behaves
        # exactly as before.
        self._settle_spent = settle_spent
        # Reading the answers to outstanding asks. Optional so a scheduler built
        # without one behaves exactly as before; wired, it runs BEFORE the runs are
        # listed, so a run whose ask was answered overnight is eligible in this
        # same pass rather than waiting a whole interval to notice.
        self._reconcile = reconcile
        # H464: "is this run parked?" (RunBarriers.active). Optional, so a scheduler
        # built without one behaves exactly as before.
        self._barrier_active = barrier_active
        self.config = config or ScheduleConfig()
        self._clock = clock
        self._local_hour = local_hour or (lambda: owner_clock.at().hour)
        # Last tick per run. In memory: after a restart every run is due again,
        # which is the safe direction — a missed tick costs a delay, an extra one
        # costs a step the ledger's budget already bounds.
        self._last: dict[str, float] = {}

    # ── the sweep ────────────────────────────────────────────────────────

    def due(self, run: Any, *, now: float) -> str:
        """``""`` when the run should be advanced, else the skip reason."""
        status = str(getattr(run, "status", ""))
        if status in TERMINAL_STATUSES:
            return "terminal"
        if status == "stopping":
            return "stopping"
        if status == "blocked":
            return "budget_spent" if self._blocked_for_good(run) else "blocked"
        try:
            if self._ledger.budget_state(run.id)["exceeded"]:
                return "budget_spent"
        except Exception:
            logger.debug("scheduler could not read a budget", exc_info=True)
            return "budget_spent"
        # After the budget (H464 review F9): a barrier's cap covers only the wall
        # clock, so a steps or interrupts budget spent while a run is parked on a
        # far-off clock would otherwise read "waiting" and never be reported spent.
        if self._barrier_active is not None:
            try:
                if self._barrier_active(run.id):
                    return "waiting"
            except Exception:
                # A broken check must not park a run forever: tick it normally.
                logger.debug("barrier check failed; ticking normally", exc_info=True)
        last = self._last.get(run.id)
        interval = self.config.interval_seconds
        if last is not None and (now - last) < interval - due_slack(interval):
            return "not_due"
        return ""

    def _blocked_for_good(self, run: Any) -> bool:
        """Whether no answer can move this blocked run any more. Writes nothing; a ledger
        that cannot be read leaves the run waiting."""
        try:
            if not self._ledger.budget_state(run.id, settle=False)["exceeded"]:
                return False
            return (0 < run.deadline_at <= self._ledger.now()
                    or not self._ledger.outstanding_asks(run.id, limit=1))
        except Exception:
            logger.debug("scheduler could not read a blocked run", exc_info=True)
            return False

    def _clear_spent_barrier(self, run: Any) -> None:
        """A spent run is never ticked, so the barrier check never runs on it and a
        barrier it carries would sit in the record — "waiting on …" — with no audit
        of why it stopped mattering. Clear it here (H464 review round 2, N3): a
        compare-and-clear on the barrier this sweep read, so a newer one is left
        alone. Best effort; clearing only ever un-parks."""
        barrier = getattr(run, "barrier", None)
        if not barrier:
            return
        try:
            self._ledger.clear_barrier(
                run.id, why="budget_spent", by="scheduler", expect_id=barrier.get("id")
            )
        except Exception:
            logger.debug("scheduler could not clear a spent run's barrier", exc_info=True)

    def _settle(self, run: Any) -> str:
        """Settle a run skipped as ``budget_spent`` (H464d). The hook re-reads the
        budget, so a read that failed here settles nothing. Best effort: a failure
        leaves the run where it was, to be tried again on the next sweep."""
        if self._settle_spent is None:
            return ""
        try:
            result = self._settle_spent(run.id)
        except Exception:
            logger.warning("scheduler could not settle spent run %s", run.id, exc_info=True)
            return ""
        return str(getattr(result, "outcome", "") or "")

    def quiet_hours(self) -> bool:
        """True when a step that would interrupt the owner should wait.

        Work does not stop at night — only the interruption does. The supervisor
        is told through :meth:`interruptions_allowed` so the decision lives in one
        place rather than being re-derived per planner.
        """
        return is_night(
            self._local_hour(),
            start=self.config.night_start,
            end=self.config.night_end,
        )

    def interruptions_allowed(self) -> bool:
        return not self.quiet_hours()

    async def sweep(self) -> SweepResult:
        """One pass over the open runs. Idempotent; safe to call from a timer."""
        now = float(self._clock())
        if not self.config.enabled:
            return SweepResult((), now)

        # Reconciling is not poking: a blocked run is waiting on the owner, and
        # reading the answer they already gave is the opposite of nagging them.
        # A reconciler that fails must not cost the sweep — the runs it could not
        # unblock simply stay blocked, which is where they already were.
        if self._reconcile is not None:
            try:
                self._reconcile()
            except Exception:
                logger.warning("scheduler could not reconcile pending asks", exc_info=True)

        try:
            runs = self._ledger.list_runs(active_only=True, limit=100)
        except Exception:
            logger.warning("scheduler could not list runs", exc_info=True)
            return SweepResult((), now)

        entries: list[SweepEntry] = []
        advanced = 0
        for run in runs:
            reason = self.due(run, now=now)
            if reason:
                outcome = ""
                if reason == "stopping":
                    # The supervisor checks stop before budgets, barriers or planning.
                    outcome = (await self._advance(run.id, now)).outcome
                elif reason == "budget_spent":
                    # Only the sweep writes this, never a status read (snapshot).
                    self._clear_spent_barrier(run)
                    outcome = self._settle(run)
                entries.append(SweepEntry(run.id, False, reason, outcome))
                continue
            if advanced >= self.config.max_concurrent:
                # Not an error: the next sweep picks it up. Reported so a run that
                # never advances is visible rather than mysteriously idle.
                entries.append(SweepEntry(run.id, False, "at_capacity"))
                continue
            entries.append(await self._advance(run.id, now))
            advanced += 1
        return SweepResult(tuple(entries), now)

    async def _advance(self, run_id: str, now: float) -> SweepEntry:
        """Tick one run. A failed tick is recorded, never retried here."""
        self._last[run_id] = now
        try:
            result = self._tick(run_id)
            if hasattr(result, "__await__"):
                result = await result
        except Exception as exc:
            logger.warning("scheduler tick failed for %s", run_id, exc_info=True)
            return SweepEntry(run_id, True, "tick_failed", exc.__class__.__name__)
        return SweepEntry(run_id, True, "", str(getattr(result, "outcome", "") or ""))

    # ── observability ────────────────────────────────────────────────────

    def snapshot(self) -> dict[str, Any]:
        """What the scheduler is doing, for the HUD and the brief."""
        now = float(self._clock())
        try:
            runs = self._ledger.list_runs(active_only=True, limit=100)
        except Exception:
            runs = []
        return {
            "enabled": self.config.enabled,
            "interval_seconds": self.config.interval_seconds,
            "max_concurrent": self.config.max_concurrent,
            "quiet_hours": self.quiet_hours(),
            "night_window": [self.config.night_start, self.config.night_end],
            "open_runs": len(runs),
            "due": [run.id for run in runs if not self.due(run, now=now)],
            "waiting": {
                run.id: reason
                for run in runs
                if (reason := self.due(run, now=now))
            },
        }


def next_due_at(last_tick: float | None, *, interval: float, now: float) -> float:
    """When a run becomes due again. A run never ticked is due immediately."""
    if last_tick is None:
        return now
    return float(last_tick) + float(interval)


def sweep_summary(results: Sequence[SweepResult]) -> dict[str, Any]:
    """Roll several sweeps into counts — for the morning brief."""
    ticked = 0
    skips: dict[str, int] = {}
    for result in results:
        ticked += len(result.ticked)
        for reason in result.skipped.values():
            skips[reason] = skips.get(reason, 0) + 1
    return {"sweeps": len(results), "ticked": ticked, "skipped": skips}


__all__ = [
    "DUE_SLACK_SECONDS",
    "FLAG",
    "SKIP_REASONS",
    "ScheduleConfig",
    "ScheduleRuntime",
    "SweepEntry",
    "SweepResult",
    "due_slack",
    "is_night",
    "next_due_after_tick",
    "next_due_at",
    "sweep_summary",
]
