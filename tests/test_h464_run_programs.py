"""H464: a run starts a program, waits for it without spending anything, looks at how it ended and takes it
with it when it is stopped.

The goal is proposed as text, approved on its card, and every start is approved again; the program is a real
one that starts another. ``goal_loop_world`` holds the governed path (mediated queue, worker, kernel, the
coordinator's own terminal tool, the shipped company runtime).
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

from agents.core.autonomy import goal_intake
from agents.core.autonomy.goal_contract import GoalContractError
from agents.core.environments.processes import Processes
from tests.goal_loop_world import goal_world  # noqa: F401
from tests.test_h302_process_tree import PROGRAM, alive, until
from tests.test_h462_goal_entry_e2e import governed  # noqa: F401 — goal_world asks for it


def goal(*words, minutes=5, **more) -> str:
    lines = ["Build the site", f"run: {sys.executable} program.py {' '.join(words)} :: {minutes} min", "verify: plan tasks completed"]
    return "\n".join([*lines, *(f"{key.replace('_', ' ')}: {value}" for key, value in more.items())])


class Runs:
    """A world whose hub keeps programs, with the steps a run with one takes."""

    def __init__(self, world):
        self.world, self.held = world, world.orch.processes
        (world.files / "program.py").write_text(PROGRAM, encoding="utf-8")

    async def started(self, *words, **more):
        """Propose, approve, start: the program's record and its two pids."""
        await self.world.open(goal(*words, **more))
        await self.world.sweep()
        (step,) = self.world.steps()
        assert self.held.list() == []                      # nothing runs before its own approval
        await self.world.decide(step.task_id)
        record = self.held.of_task(step.task_id)
        assert record["status"] == "running"
        while "child" not in (await self.held.read(record["id"]))["output"]["text"]:
            await asyncio.sleep(0.02)
        return record, (record["pid"], int((await self.held.read(record["id"]))["output"]["text"].split()[1]))

    async def ended(self, ident):
        for _ in range(400):
            if self.held.get(ident)["status"] != "running":
                return self.held.get(ident)
            await asyncio.sleep(0.05)
        raise AssertionError("it did not end")


@pytest.fixture
async def runs(goal_world):  # noqa: F811
    made = Runs(goal_world)
    yield made
    await made.held.shutdown()


async def test_a_run_waits_for_its_program_and_spends_nothing_until_it_ends(runs):
    world = runs.world
    record, (pid, child) = await runs.started("sleep=1.5", "exit=0")
    assert await world.sweep() not in ("succeeded", "failed")
    barrier = world.runtime.parts.barriers.state(world.run_id)
    assert (barrier["kind"], barrier["target"]) == ("pid", pid) and "program.py" in barrier["waiting_on"]
    before = (world.run.steps_used, world.ledger.verdicts(world.run_id))
    for _ in range(3):
        await world.sweep()
        assert (world.run.steps_used, world.ledger.verdicts(world.run_id)) == before
        assert not world.run.terminal
    assert (await runs.ended(record["id"]))["exit_code"] == 0 and not alive(child)
    await world.sweep()
    assert world.run.status == "succeeded" and world.verdict().passed


async def test_a_program_that_fails_is_no_completion_and_another_attempt_starts_it_again(runs):
    world = runs.world
    record, _ = await runs.started("exit=3", attempts=2)
    await world.sweep()
    assert (await runs.ended(record["id"]))["exit_code"] == 3
    await world.go()                                        # it is started again, approved again, and fails again
    programs = runs.held.list()
    assert len(programs) == 2 and {row["exit_code"] for row in programs} <= {3, None}
    for row in programs:
        await runs.ended(row["id"])
    await world.go()
    assert world.run.status != "succeeded" and world.run.terminal
    assert not world.verdict().passed


async def test_stopping_the_run_ends_the_program_and_all_it_started(runs):
    world = runs.world
    record, (pid, child) = await runs.started("own-group")
    await world.sweep()
    world.ledger.request_stop(world.run_id, reason="enough")
    ended = await runs.ended(record["id"])
    assert (ended["status"], ended["said"].rpartition(": ")[2]) == ("stopped", "the work it belonged to ended.")
    assert not alive(pid) and not alive(child)


async def test_a_hub_that_ended_uncleanly_leaves_no_barrier_and_no_program(runs, tmp_path, monkeypatch):
    world = runs.world
    record, (pid, child) = await runs.started()
    await world.sweep()
    assert world.run.barrier
    (live,) = runs.held._live.values()                      # the hub is gone: nobody follows it any more
    live.task.cancel = lambda: None
    runs.held._live = {}
    monkeypatch.setattr(runs.held, "_settle", lambda _live, _row: None)     # nor writes down how it ended
    live.task.set_name("orphaned")
    if os.name == "nt":                                     # there the program ends with the hub: its job is closed
        from agents.core.sandbox import Sandbox

        Sandbox._release_windows_job(live.proc, terminate=False)
        await asyncio.to_thread(until, lambda: not alive(pid) and not alive(child))
    next_hub = Processes(runs.held.folder)
    assert await asyncio.to_thread(next_hub.recover) == 1
    assert not alive(pid) and not alive(child)
    assert next_hub.get(record["id"])["said"].endswith(
        "so its exit code is not known." if os.name == "nt" else "the hub had ended without stopping it.")
    assert world.runtime.parts.barriers.active(world.run_id) is False and not world.run.barrier


@pytest.mark.parametrize("line, reason", [
    ("run: make build && make install", "program_needs_a_shell"), ("run: rm -rf /", "program_never_runs"),
    ("run: make :: /nowhere/at/all", "program_folder_refused"), ("run: make :: 9999 min", "program_malformed"),
    ("run:", "program_malformed"),
])
def test_a_program_that_could_not_be_started_refuses_the_goal(goal_world, line, reason):  # noqa: F811
    with pytest.raises(GoalContractError) as refused:
        goal_intake.draft_from_text(f"Build\n{line}\nverify: plan tasks completed")
    assert refused.value.reason == reason and "nothing was proposed" in goal_intake.refusal_text(reason)


def test_the_card_names_the_command_the_folder_and_the_limit_and_nothing_else_may_run(goal_world):  # noqa: F811
    from dataclasses import replace

    draft = goal_intake.draft_from_text("Build\nrun: make site :: 90 min\nverify: plan tasks completed")
    said = f"run `make site` in {goal_world.files} for at most 90 minutes"
    assert any(said in line for line in goal_intake.card_lines(draft)) and draft.scope_kinds == ("toolrpc.terminal_run",)
    row = dict(draft.plan[0])
    row["task"] = {**row["task"], "command": "make other"}
    with pytest.raises(GoalContractError):
        replace(draft, plan=(row,))


def test_the_terminal_that_is_off_refuses_the_goal(goal_world, monkeypatch):  # noqa: F811
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "0")
    with pytest.raises(GoalContractError) as refused:
        goal_intake.draft_from_text("Build\nrun: make\nverify: plan tasks completed")
    assert refused.value.reason == "program_terminal_off"
