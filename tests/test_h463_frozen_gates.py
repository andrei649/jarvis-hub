"""H463: the check that was approved is the check that runs, whatever happens to its file.

The gate goes through the hub's own governed local terminal: a real process, started only
after the owner approved that run."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from agents.core.autonomy import goal_intake
from agents.core.autonomy.goal_contract import GoalContractError
from agents.core.autonomy.goal_probes import gate_verdict
from tests.goal_loop_world import goal_world  # noqa: F401
from tests.platform_marks import scheduled_scripts_posix
from tests.test_h462_goal_entry_e2e import governed  # noqa: F401

pytestmark = scheduled_scripts_posix

GATE = ("from pathlib import Path\n"
        "text = Path('brief.md').read_text()\n"
        "print('looked at', len(text), 'characters')\n"
        "raise SystemExit(0 if 'Total: 42' in text else 3)\n")
GOAL = ("Prepare the brief\nattempts: 1\nstep: draft: write the brief\n"
        "verify: plan tasks completed\nverify: gate: check.py")


def _gates(w):
    return [w.queue.get(s.task_id) for s in w.steps() if s.kind == "goal.gate" and s.task_id]


@pytest.mark.parametrize("brief, after_approval, outcome", [
    ("Total: 41", "raise SystemExit(0)\n", "failed"),     # weakened to pass: the original fails it
    ("Total: 42", "raise SystemExit(1)\n", "succeeded"),  # broken: the original still passes it
    ("Total: 42", None, "succeeded"),                     # deleted: the original still runs
])
async def test_the_original_check_decides_after_its_file_was_changed(
        goal_world, brief, after_approval, outcome):  # noqa: F811
    w = goal_world
    script = w.scripts / "check.py"
    script.write_text(GATE)

    def work(_prompt):            # the worker changes the result and the check's own file
        (w.files / "brief.md").write_text(brief)
        script.unlink() if after_approval is None else script.write_text(after_approval)
        return "done"

    w.work = work
    card = await w.open(GOAL)
    assert "raise SystemExit(0 if 'Total: 42' in text else 3)" in card
    assert await w.go() == outcome
    gate, = _gates(w)
    assert "Total: 42" in gate.payload["args"]["command"]
    ran = gate.result["result"]
    assert ran["exit_code"] == (0 if outcome == "succeeded" else 3)
    assert ran["stdout"].startswith("looked at 9")
    evidence = " ".join(w.verdict().evidence)
    assert ("verify-2: passed" if outcome == "succeeded" else "the script exited with 3") in evidence
    assert w.verdict("judge").passed is (outcome == "succeeded")


async def test_editing_the_stored_check_cannot_pass_the_goal(goal_world):  # noqa: F811
    w = goal_world
    (w.scripts / "check.py").write_text(GATE)
    w.work = lambda _p: (w.files / "brief.md").write_text("Total: 41") and "done"
    await w.open(GOAL)
    (w.scripts / "check.py").write_text("raise SystemExit(0)\n")
    weak = goal_intake.bind_gate("gate: check.py", "verify-2")
    payload = dict(w.queue.get(w.card_id).payload)
    payload["gates"] = [weak.as_dict()]
    payload["checks"] = [payload["checks"][0],
                         {**payload["checks"][1], "describe": weak.text, "probe_ref": weak.text}]
    from agents.core.autonomy.goal_contract import draft_from_payload

    payload["fingerprint"] = draft_from_payload(payload).fingerprint()     # a consistent forgery
    with sqlite3.connect(w.queue.db_path) as db:
        db.execute("UPDATE tasks SET payload = ? WHERE id = ?", (json.dumps(payload), w.card_id))
    assert await w.go() == "stopped"
    assert "approved_goal_changed" in w.run.stop_reason
    assert not _gates(w) and w.verdict() is None


async def test_nothing_runs_before_the_owner_approves_the_run_of_the_gate(goal_world):  # noqa: F811
    w = goal_world
    (w.scripts / "check.py").write_text("open('ran', 'w').close()\n")
    await w.open(GOAL)
    await w.sweep()
    await w.decide(w.steps()[0].task_id)
    for _ in range(3):
        await w.sweep()
    gate, = _gates(w)
    assert gate.status == "blocked" and gate.risk_tier == 3 and w.run.status == "blocked"
    assert not (w.files / "ran").exists()
    w.restart()                                   # the wait and the frozen check outlive the hub
    await w.sweep()
    assert len(_gates(w)) == 1
    await w.decide(gate.id)
    assert (w.files / "ran").exists()
    assert await w.go() == "succeeded"
    assert len(_gates(w)) == 1


async def test_a_gate_waits_for_the_approved_work_to_finish(goal_world):  # noqa: F811
    w = goal_world
    (w.scripts / "check.py").write_text(GATE)
    w.work = lambda _p: (w.files / "brief.md").write_text("Total: 42") and "done"
    await w.open(GOAL)
    await w.sweep()
    step = w.steps()[0]
    await w.worker.apply_decision(step.task_id, "accept", decided_by="owner-42")   # not run yet
    for _ in range(3):
        await w.sweep()
    assert _gates(w) == [] and w.run.barrier["target"] == f"task:{step.task_id}"
    await w.worker.tick(task_id=step.task_id)
    assert await w.go() == "succeeded"


async def test_a_gate_the_owner_declines_fails_the_goal_and_is_not_asked_again(goal_world):  # noqa: F811
    w = goal_world
    (w.scripts / "check.py").write_text("raise SystemExit(0)\n")
    await w.open(GOAL.replace("attempts: 1", "attempts: 4"))
    assert await w.go(decide=lambda t: "reject" if "gate" in t.title else "accept") == "failed"
    assert len(_gates(w)) == 1
    assert "its run was not approved" in " ".join(w.verdict().evidence)


async def test_a_gate_nobody_answers_fails_the_goal_without_doing_the_work_again(goal_world):  # noqa: F811
    from agents.core.autonomy.queue import normalize_approval_deadline

    w = goal_world
    (w.scripts / "check.py").write_text("raise SystemExit(0)\n")
    await w.open(GOAL.replace("attempts: 1", "attempts: 4"))
    await w.sweep()
    await w.decide(w.steps()[0].task_id)
    for asked in range(1, 4):
        for _ in range(3):
            await w.sweep()
        step = w.steps()[-1]
        assert (len(_gates(w)), step.outcome) == (asked, "queued")
        w.ledger.settle_expired_ask(w.run_id, step.seq, task_id=step.task_id,
                                    expired_at=normalize_approval_deadline("2026-12-24T00:00:00+00:00"))
    assert await w.go() == "failed"
    assert len(w.prompts) == 1 and w.ledger.unmet_attempts(w.run_id) == []
    assert "not answered or not queued, 3 times" in " ".join(w.verdict().evidence)


async def test_a_gate_is_not_put_to_the_owner_while_a_cheaper_check_fails(goal_world):  # noqa: F811
    w = goal_world
    (w.scripts / "check.py").write_text("raise SystemExit(0)\n")
    await w.open(GOAL + "\nverify: file exists: brief.md")
    assert await w.go() == "failed"
    assert _gates(w) == []
    assert "another check had already failed" in " ".join(w.verdict().evidence)


async def test_every_gate_must_pass_and_each_runs_on_the_finished_work(goal_world):  # noqa: F811
    w = goal_world
    (w.scripts / "check.py").write_text(GATE)
    (w.scripts / "second.py").write_text("raise SystemExit(7)\n")
    w.work = lambda _p: (w.files / "brief.md").write_text("Total: 42") and "done"
    await w.open(GOAL + "\nverify: gate: second.py")
    assert await w.go() == "failed"
    assert [t.title for t in _gates(w)] == ["Goal gate check.py, attempt 1",
                                            "Goal gate second.py, attempt 1"]
    evidence = " ".join(w.verdict().evidence)
    assert "verify-2: passed" in evidence and "exited with 7" in evidence


@pytest.mark.parametrize("break_it, reason", [
    (lambda w, m: m.setenv("JARVIS_TERMINAL_LOCAL_HOST", "0"), "off"),
    (lambda w, m: (w.scripts / "check.py").unlink(), "missing"),
    (lambda w, m: (w.scripts / "check.py").write_text("print("), "cannot be used"),
    (lambda w, m: (w.scripts / "check.py").write_text("#" * 2001), "2000 bytes"),
])
async def test_a_gate_that_could_not_run_refuses_the_goal_before_a_card_exists(
        goal_world, monkeypatch, break_it, reason):  # noqa: F811
    w = goal_world
    (w.scripts / "check.py").write_text(GATE)
    break_it(w, monkeypatch)
    reply = await w.say(f"/goal {GOAL}")
    assert reply.startswith("Not proposed:") and reason in reply
    assert w.queue.list(kind="goal.approve") == []


def test_only_the_owners_own_words_may_add_a_gate(goal_world):  # noqa: F811
    w = goal_world
    (w.scripts / "check.py").write_text(GATE)
    with pytest.raises(GoalContractError, match="gate_needs_owner"):
        goal_intake.propose_goal(w.orch, GOAL, requested_by="agent")
    assert w.queue.list(kind="goal.approve") == []


async def test_the_card_and_the_docket_show_the_whole_source_as_it_will_run(goal_world, monkeypatch):  # noqa: F811
    from agents.core.routers import autonomy as routes

    w = goal_world
    source = "x = 1  # \u202eodd\n" + "".join(f"# line {n} {'.' * 40}\n" for n in range(25))
    (w.scripts / "check.py").write_text(source, encoding="utf-8")
    card = await w.say(f"/goal {GOAL}")
    assert "\\u202eodd" in card and "\u202e" not in card and "line 24" in card
    assert f"with {sys.executable}, in " in card         # and the program that runs it
    task = w.queue.list(kind="goal.approve")[0]
    monkeypatch.setattr(routes, "require_component", lambda *_a: (w.orch, w.queue, None))
    shown = json.loads((await routes.autonomy_task_preview(task.id)).body)
    text = "".join(effect["value"] for effect in shown["effects"])
    assert all(f"line {n} " in text for n in range(25)) and "\\u202eodd" in text
    assert all(len(effect["value"]) <= 400 for effect in shown["effects"])


def test_only_the_approved_command_finished_with_zero_passes(goal_world):  # noqa: F811
    w = goal_world
    (w.scripts / "check.py").write_text(GATE)
    gate = goal_intake.draft_from_text(GOAL).gates[0]
    task = SimpleNamespace(kind="toolrpc.terminal_run", status="done",
                           payload={"tool": "terminal_run", "args": gate.args},
                           result={"status": "ok", "tool": "terminal_run",
                                   "result": {"ok": True, "exit_code": 0, "stdout": ""}})
    assert gate_verdict(gate, task)[0] is True
    other = SimpleNamespace(**{**vars(task), "payload": {
        "tool": "terminal_run", "args": {**gate.args, "cwd": "/"}}})
    for bad in (None, other,
                SimpleNamespace(**{**vars(task), "status": "running"}),
                SimpleNamespace(**{**vars(task), "result": {}}),
                SimpleNamespace(**{**vars(task), "result": {**task.result, "result": {
                    "ok": True, "exit_code": False}}})):
        assert gate_verdict(gate, bad)[0] is False
    with pytest.raises(GoalContractError):
        goal_intake.draft_from_text(GOAL.replace("draft:", "goal.gate:"))
    assert dataclasses.replace(gate, script="other.py").text != gate.text
