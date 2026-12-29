"""H622: an approved hook on each watched event, when it crashes, hangs, answers, or is taken back.

One booted hub; one approved program for each event of the owner's hooks that is only watched. Every event is made to
happen the way it does for a person (a Telegram message, ``/new``, a command, a tool call, the smart
approval, a sub-agent, a card of the board), once without a hook and once for each fault. The hub's
answers must be the same each time, and the run must be told as what it was.
"""

from __future__ import annotations

import os
import time

import pytest

from agents.core.hooks import runner, store
from tests.support.lifecycle_hub import ACTIONS, DRIVERS, lifecycle_hub, until

WATCHED = [name for name, spec in store.EVENTS.items() if spec["effect"] == "observe"]
#: The fault, and what each of its runs is: ``(outcome, reason, exit code, ignored)``.
FAULTS = {
    "crash": ("failed", "exit_3", 3, None),
    "answer": ("failed", "exit_2", 2, "observer_output"),        # both ways in which a hook says no
    "sleep 30": ("timeout", "timeout", None, None),
}
POSIX = pytest.mark.skipif(os.name == "nt", reason="a process group is looked up by its number (POSIX)")


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    with lifecycle_hub(tmp_path_factory.mktemp("h622")) as made:
        yield made


@pytest.fixture(scope="module")
def usual(booted):
    """What the hub answers without any hook."""
    assert booted.client.get("/api/hooks").json()["hooks"] == []
    return {name: action(booted) for name, action in ACTIONS.items()}


@pytest.fixture(scope="module")
def watchers(booted, usual):
    made = booted.watch_all(WATCHED, timeout_s=1)
    yield made
    booted.clear()


@pytest.fixture(scope="module")
def rounds(booted, watchers):
    """Each fault once, for every event: the hub's answers, how long it took, and the runs."""
    found = {}

    def play(fault):
        if fault not in found:
            found[fault] = None                 # a round that fails is not played again for each event
            for hook in watchers.values():
                hook.mode(fault)
            booted.settle()
            before = {event: len(booted.runs(hook.id)) for event, hook in watchers.items()}
            started = time.monotonic()
            answers = {name: action(booted) for name, action in ACTIONS.items()}
            took = time.monotonic() - started
            # Only what this round made: a hub does work of its own beside it.
            until(lambda: all(len(booted.runs(h.id)) > before[e] for e, h in watchers.items()), seconds=30)
            found[fault] = answers, took, {e: booted.runs(h.id)[before[e]] for e, h in watchers.items()}
        assert found[fault] is not None, "this round failed before"
        return found[fault]

    return play


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def test_the_matrix_has_every_watched_event():
    """A new event needs a line in ``DRIVERS``, or this fails."""
    assert set(DRIVERS) == set(WATCHED)


@pytest.mark.parametrize("event", WATCHED)
@pytest.mark.parametrize("fault", FAULTS, ids=["crash", "answer", "timeout"])
def test_every_gateway_event_survives_failure_answer_and_timeout(rounds, usual, event, fault):
    answers, _took, runs = rounds(fault)
    assert answers[DRIVERS[event]] == usual[DRIVERS[event]], "the hub did something else because of a hook"
    run, (outcome, reason, code, ignored) = runs[event], FAULTS[fault]
    assert (run["event"], run["outcome"], run["reason"], run["ignored"]) == (event, outcome, reason, ignored)
    assert run["blocked"] is False and run["fail_open"] is False
    if code is not None:
        assert run["exit_code"] == code


def test_nothing_waits_for_a_program_that_hangs(rounds):
    """Every event had a program that hangs, each for its whole second; together they would take 17."""
    _answers, took, runs = rounds("sleep 30")
    assert min(run["duration_ms"] for run in runs.values()) >= 1000
    assert took < 10


@POSIX
def test_a_program_that_hung_is_gone(booted, watchers, rounds):
    rounds("sleep 30")
    booted.settle()
    pids = {line["pid"] for hook in watchers.values() for line in hook.told()}
    assert len(pids) > len(WATCHED)
    until(lambda: all(_gone(pid) for pid in pids))


def test_the_last_run_of_each_is_on_the_hooks_page_and_in_the_audit(booted, watchers, rounds):
    rounds("crash")
    booted.settle()
    page = {row["id"]: row for row in booted.client.get("/api/hooks").json()["hooks"]}
    rows = booted.client.get("/api/security/audit/intent", params={"limit": 1000}).json()
    assert rows["verify"]["ok"] is True
    for event, hook in watchers.items():
        assert page[hook.id]["last_run"]["event"] == event
        told = [row["metadata"] for row in rows["entries"] if row["actor"] == f"hook:{hook.id}"]
        assert "exit_3" in {row["reason"] for row in told}
        assert {row["approved_task_id"] for row in told} == {page[hook.id]["task_id"]}


@pytest.fixture(scope="module")
def revoked(booted, watchers, usual):
    """Four at a time (that many run at once): while its program runs and another event waits, the
    owner takes the hook back; then the event happens once more. Half are switched off, half removed."""
    booted.clear()
    found = {}
    for start in range(0, len(WATCHED), 4):
        batch, way = WATCHED[start:start + 4], "disable" if start % 8 else "remove"
        hooks = booted.watch_all(batch, program="taken-back-{}".format, mode="sleep 30")
        actions = sorted({DRIVERS[e] for e in batch})
        first = {name: ACTIONS[name](booted) for name in actions}
        until(lambda hooks=hooks: all(hook.told() for hook in hooks.values()))
        for name in actions:
            ACTIONS[name](booted)
        waiting = {e: booted.row(h.id)["waiting"] for e, h in hooks.items()}
        for hook in hooks.values():
            answer = (booted.client.post(f"/api/hooks/{hook.id}/disable", json={}) if way == "disable"
                      else booted.client.delete(f"/api/hooks/{hook.id}"))
            assert answer.status_code == 200, answer.text
        taken_back = time.monotonic()
        booted.settle()
        took = time.monotonic() - taken_back
        again = {name: ACTIONS[name](booted) for name in actions}
        booted.settle()
        for event, hook in hooks.items():
            found[event] = {"first": first[DRIVERS[event]], "again": again[DRIVERS[event]], "took": took,
                            "waiting": waiting[event], "runs": booted.runs(hook.id), "told": hook.told()}
        booted.clear()
    return found


@pytest.mark.parametrize("event", WATCHED)
def test_a_hook_that_is_taken_back_is_stopped_at_once_and_starts_no_more(revoked, usual, event):
    seen = revoked[event]
    assert seen["first"] == seen["again"] == usual[DRIVERS[event]]
    assert seen["waiting"] >= 1, "another event waited behind the one it was told"
    assert [(run["outcome"], run["reason"]) for run in seen["runs"]] == [("stopped", "hook_switched_off")]
    assert [line["at"] for line in seen["told"]] == ["start"], "one start, no end, and no other start"
    assert seen["took"] < 10
    if os.name != "nt":
        until(lambda: _gone(seen["told"][0]["pid"]))


def test_the_owners_switch_off_says_how_many_events_it_dropped(booted, watchers):
    hook = booted.watch("command.completed", program="dropped", mode="sleep 30")
    for _ in range(3):
        booted.write("/help")
    until(hook.told)
    assert booted.client.post(f"/api/hooks/{hook.id}/disable", json={}).status_code == 200
    rows = booted.client.get("/api/security/audit/intent", params={"limit": 100}).json()["entries"]
    (row,) = [r for r in rows if r["action"] == "hook.disable" and r["metadata"]["hook"] == hook.id]
    assert row["metadata"]["waiting_events_dropped"] == 2
    assert runner.backlog(hook.id) == {"waiting": 0, "dropped": 0}


def test_a_hook_that_waits_for_its_turn_to_run_does_not_start_once_it_is_switched_off(booted, watchers):
    """Four others run, so the fifth waits after its checks; switched off then, it starts no process."""
    busy = booted.watch_all(["command.completed", "message.received", "turn.completed", "model.requested"],
                            program="busy-{}".format, mode="sleep 1.5")
    booted.write("/help")
    booted.write("hello")
    until(lambda: all(hook.told() for hook in busy.values()))
    fifth = booted.watch("session.started", program="fifth")
    booted.write("/new")
    assert booted.client.post(f"/api/hooks/{fifth.id}/disable", json={}).status_code == 200
    booted.settle()
    assert fifth.told() == [] and [run["outcome"] for run in booted.runs(fifth.id)] == ["skipped"]
