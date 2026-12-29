"""H608 — a sub-agent that hangs is seen, can be stopped by itself, and goes on once.

The parts as the hub wires them (``tests.test_h400_restart_continuity``): both tool loops, ``delegate_task``, the
spawn gate, the production runner, the routes and the queue on disk. A restart is a second hub on the same file.
The clock of a stall is shortened; everything else runs as it is."""

from __future__ import annotations

import asyncio

import pytest

from agents.core import estop, subagents
from agents.core.iteration_budget import IterationBudget
from tests.test_h400_delegation import TOOL, _Backend, _payload
from tests.test_h400_restart_continuity import _http, _until, boot  # noqa: F401 — a fixture

HANGS, WORKS = "Count the letters in the folder and say how many", "Count the invoices in the folder and say how many"
pytestmark = pytest.mark.usefixtures("_quick")


@pytest.fixture
def _quick(monkeypatch):
    estop.disengage()
    monkeypatch.setattr(subagents, "UNWIND_GRACE_SECONDS", 0.2)
    yield
    estop.disengage()


@pytest.fixture
def hub(boot, monkeypatch):  # noqa: F811
    hub = boot()
    _clock(hub)
    hub.hung, hub.calls = asyncio.Event(), []
    hang(hub, monkeypatch)
    return hub


def _clock(hub, seconds=0.1):
    hub.manager.stall_seconds = lambda: seconds
    hub.manager.heartbeat_seconds = 0.02


def hang(hub, monkeypatch, *, stubborn=None):
    """The first run of ``HANGS`` never answers; *stubborn* keeps it from ending when it is cancelled."""
    turn = hub._child_turn

    async def child(prompt, agent="jarvis", channel="internal"):
        hub.calls.append(prompt)
        if HANGS in prompt and "YOU ALREADY STARTED" not in prompt:
            hub.hung.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if stubborn is not None:
                    await stubborn.wait()
                raise
        return await turn(prompt, agent, channel)

    monkeypatch.setattr(hub.orch, "process_detailed", child)


async def _started(hub, *goals, **limits):
    _reply, parent = await hub.turn([(TOOL, {"background": True, "tasks": [
        {"goal": goal, **({"limits": limits} if limits else {})} for goal in goals]})])
    return [child["id"] for child in _payload(hub, parent)["result"]["children"]]


async def _listed(hub, monkeypatch):
    return {row["id"]: row for row in (await _http(hub, monkeypatch, "GET", "/api/subagents")).json()["spawns"]}


async def _ended(hub, spawn_id):
    await _until(lambda: (hub.queue.delegation_by_spawn(spawn_id) or {}).get("status") not in ("running", None))
    return hub.queue.delegation_by_spawn(spawn_id)


async def _resume(hub, monkeypatch, spawn_id, times=1):
    answers = await asyncio.gather(*(_http(hub, monkeypatch, "POST", f"/api/subagents/{spawn_id}/resume") for _ in range(times)))
    return [(answer.status_code, answer.json()) for answer in answers]


async def test_a_stalled_child_is_shown_and_left_alone_until_the_owner_says_otherwise(hub, monkeypatch):
    (child,) = await _started(hub, HANGS)
    await _until(lambda: hub.manager.get(child)["stalled"])
    await asyncio.sleep(0.3)                                     # several more such periods
    row = (await _listed(hub, monkeypatch))[child]
    assert row["status"] == "running" and row["stalled"] is True and row["can_resume"] is True
    assert row["live"]["type"] == "stalled" and row["used"]["model_calls"] == 0
    hub.manager.stop(child)
    await _ended(hub, child)


async def test_a_stalled_child_is_stopped_and_goes_on_once_as_what_it_was(hub, monkeypatch):
    hub.settings["autonomy.subagent_stall_action"] = "stop"
    _clock(hub, 0.4)                                             # a busy machine is not a stall of the other one
    hub.children = [_Backend([], final="12 invoices"), _Backend([], final="31 letters")]
    hung, works = await _started(hub, HANGS, WORKS, max_turns=5)
    row = await _ended(hub, hung)
    _clock(hub, 60)
    assert (row["status"], row["result"]["error"]) == ("failed", "stalled")
    assert "showed no activity" in row["result"]["detail"] and "waiting for its model" in row["result"]["detail"]
    assert row["dump_path"] and (await _ended(hub, works))["status"] == "done"      # the other one did not notice
    await _until(lambda: hub.manager.stats()["active"] == 0)                        # and its place is free
    assert (await _listed(hub, monkeypatch))[hung]["can_resume"] is True

    answers = await _resume(hub, monkeypatch, hung, times=3)
    assert sorted(status for status, _ in answers) == [202, 409, 409]
    again = next(body for status, body in answers if status == 202)["id"]
    done = await _ended(hub, again)
    assert done["status"] == "done" and done["result"]["output"] == "31 letters"
    assert len([prompt for prompt in hub.calls if HANGS in prompt]) == 2            # one more run in all
    assert "it was stopped because it did nothing for too long" in hub.calls[-1]
    first, second = hub.manager.get(hung), hub.manager.get(again)
    assert second["tools"] == first["tools"] and second["limits"] == first["limits"] and second["limits"]["max_turns"] == 5
    assert (await _listed(hub, monkeypatch))[hung] | {"can_resume": False, "resumed_by": again} == (await _listed(hub, monkeypatch))[hung]
    assert (await _resume(hub, monkeypatch, hung))[0][1]["reason"] == "already_resumed"
    # Its result is the one that is handed over: the stall was never received by anybody.
    rows = await hub.manager.claim_completions("test")
    assert [row["spawn_id"] for row in rows] == [works, again]
    history = (await _http(hub, monkeypatch, "GET", "/api/subagents/history")).json()["items"]
    assert [item.get("continued_by") for item in history if item["status"] == "failed"] == [done["delegation_id"]]


async def test_a_child_past_its_time_limit_goes_on_once_also_after_a_restart(hub, boot, monkeypatch):  # noqa: F811
    monkeypatch.setattr(subagents, "CHILD_TIMEOUT_MIN_SECONDS", 0.05)
    hub.manager._child_timeout = 0.15
    (child,) = await _started(hub, HANGS)
    row = await _ended(hub, child)
    assert (row["status"], row["result"]["error"]) == ("failed", "timeout")
    history = (await _http(hub, monkeypatch, "GET", "/api/subagents/history")).json()["items"]
    assert [item["interrupted"] for item in history] == ["timeout"]

    new = boot()
    new.children = [_Backend([], final="31 letters")]
    answers = await _resume(new, monkeypatch, child, times=2)
    assert sorted(status for status, _ in answers) == [202, 409]
    done = await _ended(new, next(body for status, body in answers if status == 202)["id"])
    assert done["status"] == "done" and done["result"]["continues_after"] == "timeout"
    assert "stopped at its time limit" in new.child_seen[0]["prompt"]


async def test_the_owner_ends_a_stalled_child_and_lets_it_go_on_in_one_step(hub, monkeypatch):
    _clock(hub, 60)
    hub.children = [_Backend([], final="31 letters")]
    (child,) = await _started(hub, HANGS)
    assert (await _resume(hub, monkeypatch, child))[0] == (409, {"ok": False, "reason": "not_lost", "id": child} | {
        "original_delegation_id": hub.manager.get(child)["delegation_id"]})         # at work: it is left alone
    _clock(hub)
    await _until(lambda: hub.manager.get(child)["stalled"])
    answers = await _resume(hub, monkeypatch, child, times=2)
    assert sorted(status for status, _ in answers) == [202, 409]
    assert hub.manager.get(child)["status"] == "failed"
    done = await _ended(hub, next(body for status, body in answers if status == 202)["id"])
    assert done["result"]["output"] == "31 letters"


async def test_a_stalled_child_is_not_stopped_for_a_run_that_may_not_start(hub, monkeypatch):
    (child,) = await _started(hub, HANGS)
    await _until(lambda: hub.manager.get(child)["stalled"])
    assert (await _http(hub, monkeypatch, "POST", "/api/subagents/pause")).status_code == 200
    status, body = (await _resume(hub, monkeypatch, child))[0]
    assert (status, body["reason"]) == (409, "spawn_paused") and hub.manager.get(child)["status"] == "running"
    await _http(hub, monkeypatch, "POST", "/api/subagents/resume")
    hub.mode = "off"
    status, body = (await _resume(hub, monkeypatch, child))[0]
    assert (status, body["reason"]) == (409, "approval_mode_off") and hub.manager.get(child)["status"] == "running"
    hub.manager.stop(child)
    await _ended(hub, child)


async def test_a_stalled_child_is_left_at_work_when_the_spawns_of_this_boot_are_used_up(hub, monkeypatch):
    (child,) = await _started(hub, HANGS)
    await _until(lambda: hub.manager.get(child)["stalled"])
    hub.manager.budget = IterationBudget(1)
    assert hub.manager.budget.consume()
    status, body = (await _resume(hub, monkeypatch, child))[0]
    assert (status, body["reason"]) == (429, "spawn_budget_exhausted") and hub.manager.get(child)["status"] == "running"
    hub.manager.stop(child)
    await _ended(hub, child)


async def test_a_quiet_outside_agent_is_not_stopped_by_a_request_that_is_refused(hub, monkeypatch):
    """The owner approved one run of that program: it cannot go on again, so asking must not end it."""
    class Quiet:
        seconds, name, model = 60, "probe", None

        def tree(self, _spawn_id):
            return None

        async def run(self, *_args, **_kwargs):
            await asyncio.Event().wait()

    started = await hub.manager.spawn_background("Read the folder", runtime=Quiet(), kind=subagents.RUNTIME_KIND)
    child = started["id"]
    await _until(lambda: hub.manager.get(child)["stalled"])
    for name in (child, started["delegation_id"]):
        status, body = (await _resume(hub, monkeypatch, name))[0]
        assert (status, body["reason"]) == (409, "outside_agent") and hub.manager.get(child)["status"] == "running"
    hub.manager.stop(child)
    await _ended(hub, child)


async def test_a_child_that_does_not_end_is_not_continued_beside_itself(hub, monkeypatch):
    held = asyncio.Event()
    hang(hub, monkeypatch, stubborn=held)
    (child,) = await _started(hub, HANGS)
    await _until(lambda: hub.manager.get(child)["stalled"])
    status, body = (await _resume(hub, monkeypatch, child))[0]
    assert (status, body["reason"]) == (409, "still_unwinding")
    assert hub.manager.stats()["active"] == 1 and len(hub.calls) == 1               # its place stays taken
    held.set()
    await _ended(hub, child)
    assert (await _resume(hub, monkeypatch, child))[0][0] == 202
    await _until(lambda: not hub.manager._background)


async def test_what_failed_or_was_stopped_by_the_owner_is_not_run_again(hub, monkeypatch):
    (child,) = await _started(hub, HANGS)
    await asyncio.wait_for(hub.hung.wait(), 5)
    hub.manager.stop(child)
    await _ended(hub, child)
    assert (await _resume(hub, monkeypatch, child))[0][1]["reason"] == "not_lost"
    hub.children = [_Backend([("echo", {"value": str(i)}) for i in range(5)])]
    (short,) = await _started(hub, WORKS, max_turns=2)
    assert (await _ended(hub, short))["result"]["error"] == "budget_turns"
    assert (await _resume(hub, monkeypatch, short))[0][1]["reason"] == "not_lost"
    assert not [row for row in (await _listed(hub, monkeypatch)).values() if row["can_resume"]]


async def test_the_command_and_the_message_name_the_way_on(hub):
    from agents.core import subagent_delivery

    row = {"spawn_id": "sub-1", "status": "failed", "goal": "g", "kind": "delegate",
           "result": {"error": "stalled", "detail": "no activity"}}
    assert "/delegations resume sub-1 continues it once." in subagent_delivery.message([row])
    went_on = {**row, "status": "done", "resumed_from": "x", "result": {"output": "ok", "continues_after": "stalled"}}
    assert "It continues one that was stopped in a stall." in subagent_delivery.message([went_on])


async def test_the_owners_settings_and_what_the_model_asks_for_reach_the_child(hub, monkeypatch):
    hub.settings.update({"llm.tool_loop_max_iterations": 6, "autonomy.subagent_max_cost_usd": 0.2, "autonomy.subagent_timeout_seconds": 90})
    plain, lower = [(await _started(hub, WORKS, **limits))[0] for limits in ({}, {"timeout_seconds": 30, "max_cost_usd": 0.1})]
    rows = await _listed(hub, monkeypatch)
    assert rows[plain]["limits"] == {"timeout_seconds": 90.0, "max_turns": 6, "max_cost_usd": 0.2}
    assert rows[lower]["limits"] == {"timeout_seconds": 30, "max_turns": 6, "max_cost_usd": 0.1}
    _reply, parent = await hub.turn([(TOOL, {"tasks": [{"goal": WORKS, "limits": {"max_turns": 0}}]})])
    (answer,) = hub.tool_results(parent)
    assert "invalid_limits" in str(answer) and "max_turns is a whole number" in str(answer)
    await _until(lambda: not hub.manager._background)
