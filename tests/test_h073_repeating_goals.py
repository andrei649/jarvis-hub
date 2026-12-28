"""H073: a goal that comes back is started from the chat, approved once on its card, and paused, looked at and
stopped from the chat. Each time it is due, a new run of exactly what was approved opens.

``goal_loop_world`` holds the governed path (the ``/goal`` command, the signed queue, the worker, the coordinator's
executor, the shipped company runtime); the scheduler here is the hub's own over a store on disk.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from agents.core import owner_clock
from agents.core.autonomy import goal_contract, goal_intake, goal_repeats
from agents.core.autonomy.goal_contract import GoalContractError
from agents.core.autonomy.jobs import JobRunner, JobStore
from agents.core.autonomy.queue import TaskQueueError
from agents.core.autonomy.work_runs import WorkRunError
from agents.core.observability.north_star import compute_north_star
from agents.core.routers import company
from tests.goal_loop_world import goal_world  # noqa: F401
from tests.test_h462_goal_entry_e2e import governed  # noqa: F401 — goal_world asks for it

GOAL = "Send the weekly figures\nevery: monday at 9\nstep: draft: write them down\nverify: plan tasks completed"


class Weeks:
    """The world with the hub's scheduler, and what a person or the clock does to a repeating goal."""

    def __init__(self, world, path):
        self.world, self.path = world, path
        self.start_hub()

    def start_hub(self):
        self.scheduler = AsyncIOScheduler(timezone=owner_clock.zone())
        self.scheduler.start(paused=True)                   # a test fires what is due itself
        self.world.orch.jobs = self.jobs = JobRunner(JobStore(self.path), scheduler=lambda: self.scheduler, orch=self.world.orch)
        self.jobs.register_all()

    def stop_hub(self):
        self.scheduler.shutdown(wait=False)
        self.jobs.store.close()

    async def propose(self, text=GOAL, answer="accept"):
        """What the chat said, and the result of the card once it was answered."""
        said = await self.world.say(f"/goal {text}")
        self.card = int(re.search(r"as task (\d+)", said).group(1))
        return said, await self.world.decide(self.card, answer)

    async def due(self):
        """Its time has come. The new run, or None."""
        (job,) = goal_repeats.jobs_of(self.world.orch)
        before = {run.id for run in self.world.ledger.list_runs(limit=50)}
        self.fired = await self.jobs.fire(job.id)
        new = [run for run in self.world.ledger.list_runs(limit=50) if run.id not in before]
        if new:
            self.world.run_id = new[0].id
        return new[0] if new else None

    def later(self, seconds):
        """The hub's clock and the ledger's, *seconds* after the test began."""
        now = lambda: self.real() + seconds  # noqa: E731
        self.monkeypatch.setattr(time, "time", now)
        self.world.ledger._clock = now
        self.world.rebuild()


@pytest.fixture
async def weeks(goal_world, tmp_path, monkeypatch):  # noqa: F811
    made = Weeks(goal_world, tmp_path / "jobs.db")
    made.monkeypatch, made.real = monkeypatch, time.time
    yield made
    made.stop_hub()


async def test_it_is_started_looked_at_paused_and_stopped_from_the_chat(weeks, monkeypatch):
    world = weeks.world
    said, result = await weeks.propose()
    zone = owner_clock.zone().key
    assert f"repeats: every Mon at 09:00 ({zone}), until you stop it." in said and "its steps ask as usual" in said
    assert "each run ends 24h after it opens" in said and "deadline" not in said
    (job,) = goal_repeats.jobs_of(world.orch)
    assert (result["status"], result["job_id"]) == ("ok", job.id) and world.ledger.list_runs() == []      # no run yet

    status = await world.say("/goal status")
    due = datetime.fromisoformat(weeks.jobs.snapshot()["next_runs"][job.id])
    assert due.weekday() == 0 and (due.hour, due.minute) == (9, 0)
    assert f"{job.id} · repeats · Send the weekly figures — every Mon at 09:00 ({zone}); next run {owner_clock.shown(due)}; no run yet" in status

    monkeypatch.setattr(company, "get_orch", lambda: world.orch)            # what the Company room shows
    (row,) = json.loads((await company.company_runs()).body)["repeating"]
    assert (row["id"], row["title"], row["paused"]) == (job.id, "Send the weekly figures", False) and "no run yet" in row["when"]

    first = await weeks.due()
    assert first is not None and weeks.fired.summary == f"opened run {first.id}"
    assert first.deadline_at == first.started_at + 24 * 3600
    status = await world.say("/goal status")
    assert "Running goals:" in status and "Goals that repeat:" in status and f"last run {first.id} of " in status
    assert await weeks.due() is None and weeks.fired.summary == "left out: the run before it still works"
    assert await world.go() == "succeeded"

    second = await weeks.due()                              # the same steps are asked for again, and done again
    assert second is not None and second.id != first.id and second.title == first.title
    assert await world.go() == "succeeded" and len(world.prompts) == 2
    assert {world.queue.get(step.task_id).status for step in world.steps()} == {"done"}

    said = await world.say("/goal pause")                   # there is one goal, so it needs no name
    assert f"no new run of it opens until you /goal resume {job.id}" in said
    assert weeks.jobs.registered_ids() == [] and await weeks.due() is None
    assert "paused (paused by the owner), so no run opens" in await world.say("/goal")
    assert "already paused" in await world.say(f"/goal pause {job.id}")
    assert "next run " in await world.say("/goal resume") and weeks.jobs.registered_ids() == [job.id]

    third = await weeks.due()
    said = await world.say(f"/goal stop {job.id}")
    assert "no new run of it opens" in said and third.id in said and world.run.stop_reason == "owner"
    assert await world.sweep() == "stopped" and goal_repeats.jobs_of(world.orch) == []
    assert "No goal is running" in await world.say("/goal status")


async def test_it_goes_on_after_a_restart_and_a_stopped_one_does_not_come_back(weeks):
    world = weeks.world
    await weeks.propose()
    (job,) = goal_repeats.jobs_of(world.orch)
    weeks.stop_hub()
    world.restart()
    weeks.start_hub()
    assert weeks.jobs.registered_ids() == [job.id]
    assert await weeks.due() is not None and await world.go() == "succeeded", world.run.stop_reason
    goal = goal_contract.approve_from_task(world.queue.get(weeks.card))
    assert goal_repeats.start(world.orch, goal, weeks.card).id == job.id          # the card is executed again
    await world.say("/goal stop")
    with pytest.raises(ValueError, match="was stopped"):
        goal_repeats.start(world.orch, goal, weeks.card)
    assert goal_repeats.jobs_of(world.orch) == []


HOUR = 3600


@pytest.mark.parametrize("answered_after", [None, 20, 30])
async def test_a_request_nobody_answered_in_time_costs_one_run_and_not_the_goal(weeks, answered_after):
    world = weeks.world
    await weeks.propose()
    first = await weeks.due()
    await world.sweep()
    (step,) = world.steps()
    for hour in (6, 20, 23.9, 24.1, 30, 48):
        weeks.later(hour * HOUR)
        await world.sweep()
        ended = hour > 24 or answered_after == 20 and hour > 20
        assert world.run.status == ("stopped" if ended else "blocked"), hour
        if answered_after == hour and not ended:
            await world.decide(step.task_id)
            assert world.queue.get(step.task_id).status == "done"           # that one step, and no further
        elif answered_after == hour:
            with pytest.raises(TaskQueueError):         # it is not in the inbox any more, so nothing runs
                await world.worker.apply_decision(step.task_id, "accept", decided_by="owner-42")
    task = world.queue.get(step.task_id)
    if answered_after == 20:
        assert (task.status, task.decided_by) == ("done", "owner-42")
    else:
        # the run's time and the card's signed record end together at 24h: the kernel ends the card as too old to run
        assert (task.status, world.prompts) == ("expired", [])
    assert world.ledger.outstanding_asks(first.id) == [] and world.ledger.ended_with_asks() == []
    assert f"last run {first.id} of " in (said := await world.say("/goal status")) and "stopped, its time ran out" in said
    assert "Running goals:" not in said

    weeks.later(7 * 24 * HOUR)
    second = await weeks.due()
    assert second is not None and second.id != first.id and weeks.fired.summary == f"opened run {second.id}"
    assert await world.go() == "succeeded", world.run.stop_reason


async def test_a_daily_goal_keeps_its_next_day_when_a_request_was_missed(weeks):
    world = weeks.world
    await weeks.propose(GOAL.replace("monday", "day"))
    first = await weeks.due()
    await world.sweep()
    weeks.later(23 * HOUR)                              # it waits, and its hours are not over
    assert await weeks.due() is None and world.ledger.get(first.id).status == "blocked"
    weeks.later(24 * HOUR - 5)                          # the same time a day later, and the scheduler is a little early
    second = await weeks.due()
    assert second is not None and world.ledger.get(first.id).stop_reason == "budget:deadline"
    assert world.ledger.get(first.id).status == "stopped" and second.deadline_at > first.deadline_at
    await world.sweep()
    asked = [world.ledger.steps(run.id)[0].task_id for run in (first, second)]
    assert [world.queue.get(task).status for task in asked] == ["rejected", "blocked"]      # one request in the inbox


async def test_a_goal_done_once_ends_at_its_deadline_too_and_a_stop_takes_its_request_back(weeks):
    world = weeks.world
    once = GOAL.replace("every: monday at 9\n", "")
    await world.open(once)
    await world.sweep()
    waits = world.steps()[0].task_id
    assert "takes no further step" in await world.say("/goal stop")
    await world.sweep()
    assert (world.run.status, world.run.stop_reason, world.queue.get(waits).status) == ("stopped", "owner", "rejected")

    await world.open(once)
    await world.sweep()
    waits = world.steps()[0].task_id
    weeks.later(25 * HOUR)
    assert await world.sweep() == "stopped" and world.queue.get(waits).status == "expired"
    changed = world.queue.get(waits).updated_at
    await world.sweep()                                 # and it rests: nothing is written about it again
    assert world.queue.get(waits).updated_at == changed and world.prompts == []


async def test_a_request_taken_back_is_in_the_audit_and_is_not_counted_as_the_owners_no(weeks, monkeypatch):
    world, seen = weeks.world, []
    log = SimpleNamespace(log=lambda event, detail: seen.append((event, detail["task_id"], detail.get("reason"))))
    monkeypatch.setattr(world.worker, "audit", log)
    for ended_by_owner in (True, False):                    # taken back, then refused by the owner
        await world.open(GOAL.replace("every: monday at 9\n", ""))
        await world.sweep()
        waits = world.steps()[0].task_id
        if ended_by_owner:
            await world.say("/goal stop")
            await world.sweep()
            assert ("autonomy.approval.withdrawn", waits, "the goal run that asked has ended") in seen
        else:
            await world.decide(waits, "reject")
        measured = compute_north_star(world.queue)
        refused = 0 if ended_by_owner else 1
        assert (measured["raw"]["rejected"], measured["proposal_funnel"]["rejected"]) == (refused, refused)


async def test_a_request_the_owner_accepted_is_not_taken_back(weeks):
    world = weeks.world
    await weeks.propose()
    await weeks.due()
    await world.sweep()
    (step,) = world.steps()
    world.ledger.request_stop(world.run_id)
    await world.worker.apply_decision(step.task_id, "accept", decided_by="owner-42")        # accepted, not yet started
    await world.sweep()
    task = world.queue.get(step.task_id)
    assert (task.status, task.decided_by) == ("approved", "owner-42") and world.steps()[0].outcome == "ok"


async def test_a_declined_card_schedules_nothing(weeks):
    await weeks.propose(answer="reject")
    assert goal_repeats.jobs_of(weeks.world.orch) == []


async def test_with_a_run_and_a_repeating_goal_a_verb_without_a_name_changes_nothing(weeks):
    world = weeks.world
    await weeks.propose()
    (job,) = goal_repeats.jobs_of(world.orch)
    run = await weeks.due()
    for verb in ("pause", "stop"):
        said = await world.say(f"/goal {verb}")
        assert said.startswith("Nothing changed") and run.id in said and f"{job.id} repeats" in said
    said = await world.say(f"/goal pause {job.id}")
    assert f"/goal pause {run.id} holds that one" in said and not world.run.barrier
    assert "Resumed. " in await world.say("/goal resume")   # the one thing that is paused
    await world.say(f"/goal pause {run.id}")
    assert world.run.barrier and weeks.jobs.registered_ids() == [job.id]


async def test_what_runs_is_what_the_card_said_or_nothing(weeks, monkeypatch):
    world = weeks.world
    await weeks.propose()
    (job,) = goal_repeats.jobs_of(world.orch)
    for change in ({"schedule_text": "every hour"}, {"name": "Another"}, {"action": {"type": "remind", "message": "x"}}):
        with pytest.raises(ValueError, match="a goal repeats as its card says"):
            weeks.jobs.edit(job.id, **change)
    with pytest.raises(ValueError, match="a goal repeats as its card says"):
        weeks.jobs.create(name="x", schedule_text="every hour", action={"type": "goal", "approval": weeks.card})
    real = world.queue.get

    def edited(task_id):
        task = real(task_id)
        task.payload["repeats"] = {**task.payload["repeats"], "text": "every 2 hours", "cron": "0 */2 * * *"}
        return task

    monkeypatch.setattr(world.queue, "get", edited)
    assert await weeks.due() is None and "payload_changed_after_approval" in weeks.fired.error
    monkeypatch.setattr(world.queue, "get", real)
    monkeypatch.setenv("JARVIS_COMPANY_MODE", "0")          # nothing would work the run, so none opens
    assert await weeks.due() is None and "company mode is off" in weeks.fired.error
    assert await weeks.due() is None
    paused = weeks.jobs.store.get(job.id)
    assert not paused.runnable and "3 consecutive failures" in paused.paused_reason, paused.paused_reason


@pytest.mark.parametrize("line, words", [
    ("every: tomorrow at 9", "names a time that comes back"), ("every: 5 minutes", "at most 24 times a day"),
    ("every: now and then", "was not understood: "), ("every:", "was not understood: say when"),
    ("every: monday at 9\nrepeat: friday at 9", "has one `every:` line"),
])
def test_a_time_that_cannot_repeat_refuses_the_goal(goal_world, line, words):  # noqa: F811
    with pytest.raises(GoalContractError) as refused:
        goal_intake.draft_from_text(f"Look\n{line}\nstep: write: a note")
    said = goal_intake.refusal_text(refused.value.reason)
    assert words in said and "nothing was proposed" in said


def test_a_repeating_goal_needs_its_steps_and_its_words_keep_their_time(goal_world):  # noqa: F811
    from dataclasses import replace

    with pytest.raises(GoalContractError, match="every_needs_steps"):
        goal_intake.draft_from_text("Look\nevery: day at 9\nscope: write")
    draft = goal_intake.draft_from_text(f"Look\nevery: weekdays at 8\nstep: write: a note\nverify: file exists: {goal_world.files}/a.md")
    lines = goal_intake.card_lines(draft)
    assert any("a check can hold because of what an earlier run left" in line for line in lines)
    assert any(line.startswith("repeats: weekdays at 08:00") for line in lines)
    for changed in ({"cron": "* * * * *"}, {"seconds": 10}, {"text": "every hour"}, {"more": 1}):
        with pytest.raises(GoalContractError, match="invalid_repeats"):
            replace(draft, repeats={**draft.repeats, **changed})
    once = goal_intake.draft_from_text("Look\nstep: write: a note")
    assert "repeats" not in once.as_payload()               # the fingerprint of an older card stays what it was


async def test_a_goal_whose_card_kept_the_words_without_every_still_comes_back(weeks, monkeypatch):
    """Cards made before H284 kept "monday at 9". Such words are now asked back in a reminder; the goal they stand for
    goes on, and one whose words are refused altogether does not take the others off the screen."""
    kept = {"text": "monday at 9", "cron": "0 9 * * 1", "seconds": goal_repeats.RUN_SECONDS}
    monkeypatch.setattr(goal_repeats, "read", lambda _value: dict(kept))
    said, result = await weeks.propose()
    assert "repeats: every Mon at 09:00" in said and result["status"] == "ok"
    store = weeks.jobs.store
    (job,) = goal_repeats.jobs_of(weeks.world.orch)

    def words(text):
        store._conn.execute("UPDATE jobs SET schedule_text=? WHERE id=?", (text, job.id))
        store._conn.commit()

    words("monday at 9")
    assert "every Mon at 09:00" in await weeks.world.say("/goal status")
    assert await weeks.due() is not None
    words("every other monday at 9")
    assert "every other monday at 9" in await weeks.world.say("/goal status")


async def test_the_ledger_opens_one_run_for_each_time_and_none_without_the_card(weeks):
    world = weeks.world
    await weeks.propose()
    goal = goal_contract.approve_from_task(world.queue.get(weeks.card))
    with pytest.raises(WorkRunError, match="occurrence_required"):
        world.ledger.open_run(goal, budget=goal.budget)
    run = world.ledger.open_run(goal, budget=goal.budget, occurrence="monday")
    again = goal_contract.approve_from_task(world.queue.get(weeks.card))
    assert world.ledger.open_run(again, budget=goal.budget, occurrence="monday").id == run.id
    with pytest.raises(WorkRunError, match="run_still_working"):
        world.ledger.open_run(again, budget=goal.budget, occurrence="tuesday")
    await world.open("Look once\nstep: write: a note\nverify: plan tasks completed")
    single = goal_contract.approve_from_task(world.queue.get(world.card_id))
    with pytest.raises(WorkRunError, match="goal_does_not_repeat"):
        world.ledger.open_run(single, budget=single.budget, occurrence="monday")
