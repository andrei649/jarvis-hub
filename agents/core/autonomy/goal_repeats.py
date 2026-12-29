"""A goal that repeats: approved once, and opened again each time (H073).

``every: <time>`` in the goal text makes the card a standing one. Accepting it opens no run: it saves a scheduled
job that holds the number of the card and nothing else. Each time the job is due, the goal is read back from that
card and a new run of it opens, with the budget the card shows and its hours counted from its own start.

* What repeats is what was approved. The goal is minted again from the accepted card each time, and its time is part
  of the fingerprint, so neither can be changed without a new card. The job itself cannot be edited, only paused,
  resumed, run now and removed.
* Every step of every run asks as the steps of any goal do.
* A time that comes while a run of the same goal still works opens no second one. A run whose hours are over no
  longer works, answered or not.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any

logger = logging.getLogger("jarvis.goal_repeats")

ACTION = "goal"
MAX_PER_DAY = 24
MAX_TEXT = 120
#: The hours one run has, as a goal that is done once.
RUN_SECONDS = 24 * 3600
#: How far apart the scheduler may start the same daily time on two days. A run that waits for the owner and has no
#: more than this left is over: without it one missed request would also cost a daily goal its next day.
START_JITTER = 60.0


class RepeatRefused(ValueError):
    """The reason code of an ``every:`` line that cannot be used."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _resolved(text: str) -> tuple[str, str]:
    from .jobs import fires_per_day, is_one_shot, resolve_schedule

    cron, said = resolve_schedule(text)
    if is_one_shot(cron):
        raise RepeatRefused("every_is_once")
    if fires_per_day(cron) > MAX_PER_DAY:
        raise RepeatRefused("every_too_often")
    return cron, said


def _kept(text: str) -> str:
    """The words of a card, readable now: one made before H284 may say "monday at 9", which meant every week and is
    asked back today without the "every"."""
    from .jobs import resolve_schedule

    try:
        resolve_schedule(text)
    except ValueError:
        return f"every {text}"
    return text


def read(value: str) -> dict[str, Any]:
    """The owner's ``every:`` line as what the card approves. ``every: monday at 9`` and ``every: 0 9 * * 1`` both do."""
    value = " ".join(value.split())
    if not value or len(value) > MAX_TEXT - 6:
        raise RepeatRefused("every_not_read:say when, such as `every: monday at 9`")
    why = ""
    for text in (value, f"every {value}"):
        try:
            cron, _said = _resolved(text)
        except RepeatRefused:
            raise
        except ValueError as exc:
            why = why or str(exc)
            continue
        return {"text": text, "cron": cron, "seconds": RUN_SECONDS}
    raise RepeatRefused(f"every_not_read:{why}")


def valid(repeats: Any) -> bool:
    """Whether *repeats* is what :func:`read` writes, and its words still mean its time."""
    if (not isinstance(repeats, Mapping) or set(repeats) != {"text", "cron", "seconds"} or repeats["seconds"] != RUN_SECONDS
            or type(repeats["text"]) is not str or len(repeats["text"]) > MAX_TEXT):
        return False
    try:
        return _resolved(_kept(repeats["text"]))[0] == repeats["cron"]
    except ValueError:
        return False


def said(repeats: Mapping[str, Any]) -> str:
    """When it repeats, in words, on the owner's clock."""
    from agents.core import owner_clock

    words = _resolved(_kept(repeats["text"]))[1]
    return f"{words if words.startswith(('every', 'cron', 'hourly', 'week')) else 'every ' + words} ({owner_clock.zone().key})"


# ── the job behind it ────────────────────────────────────────────────────────

def jobs_of(orch: Any) -> list[Any]:
    """The scheduled jobs that are goals, oldest first."""
    store = getattr(getattr(orch, "jobs", None), "store", None)
    return [] if store is None else sorted((job for job in store.list() if job.action.get("type") == ACTION),
                                           key=lambda job: job.created_at)


def start(orch: Any, goal: Any, card: int) -> Any:
    """Schedule the goal approved on task *card*. A card makes one job, ever: a second execution of it finds that
    one, and brings no goal back that the owner has stopped since."""
    from .jobs import MAX_NAME, JobCreateReplay

    jobs = getattr(orch, "jobs", None)
    if jobs is None:
        raise ValueError("the scheduler is not available")
    key = f"goal card {card}"                       # a caller's own key has no space in it
    try:
        return jobs.arm(name=goal.title[:MAX_NAME], schedule_text=_kept(goal.repeats["text"]), first_run=False, approved_goal=True,
                        action={"type": ACTION, "approval": card}, options={"deliver": []}, create_key=key,
                        payload_hash=goal.approved_fingerprint)[0]
    except JobCreateReplay as made:
        job = jobs.store.get(made.receipt["job_id"])
        if job is None:
            raise ValueError("the goal of this card was stopped") from None
        return job


def _end_if_over(ledger: Any, job: Any) -> None:
    """End the run before when its hours are up and the sweep that ends such a run has not come yet."""
    before = working(ledger, job)
    if before is None or not before.deadline_at:
        return
    left = before.deadline_at - ledger.now()
    if left <= (START_JITTER if before.status == "blocked" else 0):
        if before.status != "stopping":
            ledger.request_stop(before.id, reason="budget:deadline")
        ledger.settle_stop(before.id)


async def open_due(orch: Any, job: Any) -> str:
    """Open the run *job* is due for, and say what happened. What stands in the way is raised, so that the job
    records a failure and pauses after three."""
    from .company_runtime import flag_enabled
    from .goal_contract import approve_from_task
    from .work_runs import WorkRunError, WorkRunLedger

    ledger = getattr(orch, "work_runs", None)
    if not flag_enabled() or not isinstance(ledger, WorkRunLedger):
        raise RuntimeError("company mode is off (JARVIS_COMPANY_MODE), so nothing would work this goal")
    task = await asyncio.to_thread(orch.autonomy_queue.get, job.action["approval"])
    if task is None:
        raise RuntimeError("the card that approved this goal is gone")
    goal = approve_from_task(task)
    if not goal.repeats or goal.repeats["cron"] != job.cron:
        raise RuntimeError("this is not the time the card approved; propose the goal again")
    try:
        await asyncio.to_thread(_end_if_over, ledger, job)
    except WorkRunError as exc:                     # a sweep settled it at the same moment
        logger.debug("run of %s was already settling: %s", job.id, exc.reason)
    try:
        run = await asyncio.to_thread(ledger.open_run, goal, budget=goal.budget, occurrence=f"{job.id}:{time.time_ns()}")
    except WorkRunError as exc:
        if exc.reason == "run_still_working":
            return "left out: the run before it still works"
        raise RuntimeError(f"the run could not be opened: {exc.reason}") from exc
    return f"opened run {run.id}"


def working(ledger: Any, job: Any) -> Any:
    """The run of *job* that still works, or None."""
    return next((run for run in ledger.runs_for_approval(job.action["approval"], limit=1) if not run.terminal), None)


def _outcome(run: Any) -> str:
    """How a run went, with the reason when it did not get to its end."""
    if run.stop_reason in {"budget:seconds", "budget:deadline"}:
        return f"{run.status}, its time ran out"
    return f"{run.status}, its steps ran out" if run.stop_reason == "budget:steps" else run.status


def view(orch: Any, ledger: Any, jobs: list[Any]) -> list[dict[str, Any]]:
    """Each repeating goal of *jobs* for a screen: when, what is next and how the run before went."""
    from agents.core import owner_clock

    due = orch.jobs.snapshot()["next_runs"] if jobs else {}
    rows = []
    for job in jobs:
        try:
            facts = [said({"text": job.schedule_text})]
        except ValueError:                          # words that are refused by now must not hide the other goals
            facts = [f"{job.schedule_text} ({job.cron})"]
        if not job.runnable:
            facts.append(f"paused ({job.paused_reason or 'switched off'}), so no run opens")
        elif job.id in due:
            facts.append(f"next run {owner_clock.shown(datetime.fromisoformat(due[job.id]))}")
        before = ledger.runs_for_approval(job.action["approval"], limit=1)
        facts.append(f"last run {before[0].id} of {owner_clock.shown(before[0].started_at)}: {_outcome(before[0])}" if before
                     else "no run yet")
        rows.append({"id": job.id, "title": job.name, "paused": not job.runnable, "when": "; ".join(facts)})
    return rows


def line(orch: Any, ledger: Any, job: Any) -> str:
    """One repeating goal in the chat's words."""
    (row,) = view(orch, ledger, [job])
    return f"{row['id']} · repeats · {row['title']} — {row['when']}"


__all__ = ["ACTION", "MAX_PER_DAY", "RUN_SECONDS", "RepeatRefused", "jobs_of", "line", "open_due", "read", "said", "start",
           "valid", "view", "working"]
