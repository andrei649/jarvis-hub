"""H462: a goal ends because the hub looked at its result, not because the worker said so."""

from __future__ import annotations

import hashlib
import json

import pytest

from agents.core.autonomy import goal_intake
from agents.core.autonomy.goal_contract import GoalContractError
from tests.goal_loop_world import goal_world  # noqa: F401
from tests.platform_marks import linked_test_file
from tests.test_h462_goal_entry_e2e import governed  # noqa: F401

GOAL = "Prepare the brief\nattempts: 1\nstep: draft: write the brief\nverify: "
TOTAL = "The Total is 42\n"


@pytest.mark.parametrize("check, content", [
    ("file exists: brief.md", TOTAL),
    ("file contains: brief.md :: Total is 42", TOTAL),
    (f"file sha256: brief.md = {hashlib.sha256(TOTAL.encode()).hexdigest()}", TOTAL),
    ("json value: brief.md :: totals.0.sum = 42", json.dumps({"totals": [{"sum": 42}]})),
])
async def test_a_goal_succeeds_on_what_the_hub_finds_in_the_file_with_budget_to_spare(
        goal_world, check, content):  # noqa: F811
    w = goal_world
    w.work = lambda _p: (w.files / "brief.md").write_bytes(content.encode()) and "done"
    card = await w.open(GOAL + check)
    assert str(w.files.resolve() / "brief.md") in card      # what is looked at, in full
    assert await w.go() == "succeeded"
    budget = w.ledger.budget_state(w.run_id)
    assert budget["exceeded"] is None and budget["steps_used"] == 1 < w.run.budget.max_steps
    assert w.verdict().passed and w.verdict("judge").passed


@pytest.mark.parametrize("check, content, why", [
    ("file exists: brief.md", None, "the file is not there"),
    ("file contains: brief.md :: Total is 42", b"The Total is 41", "the text is not in the file"),
    (f"file sha256: brief.md = {'0' * 64}", b"x", "the file has other bytes"),
    ("json value: brief.md :: sum = 1", b'{"sum": true}', "another value under that key"),
    ("json value: brief.md :: sum = [1]", b'{"sum": [true]}', "another value under that key"),
    ('json value: brief.md :: sum = {"a": 0}', b'{"sum": {"a": false}}', "another value under that key"),
    ("json value: brief.md :: sum = 1", b"{", "not valid JSON"),
    ("json value: brief.md :: sum.x = 1", b'{"sum": 1}', "no value under that key"),
])
async def test_a_finished_task_that_says_done_cannot_pass_a_goal_whose_result_is_missing(
        goal_world, check, content, why):  # noqa: F811
    w = goal_world

    def work(_prompt):
        if content is not None:
            (w.files / "brief.md").write_bytes(content)
        return "The brief is complete and every check passes."

    w.work = work
    await w.open(GOAL + check)
    assert await w.go() == "failed"
    assert w.queue.get(w.steps()[0].task_id).result["status"] == "ok"
    assert why in " ".join(w.verdict().evidence)
    assert not w.verdict("judge").passed


async def test_a_link_that_appears_later_and_an_unreadable_shape_are_not_evidence(goal_world):  # noqa: F811
    w = goal_world
    outside = w.files.parent / "outside.md"
    outside.write_text("Total")
    w.work = lambda _p: linked_test_file(w.files / "brief.md", outside) and "done"
    await w.open(GOAL + "file contains: brief.md :: Total\nverify: file exists: folder")
    (w.files / "folder").mkdir()
    assert await w.go() == "failed"
    evidence = " ".join(w.verdict().evidence)
    assert "verify-1: failed" in evidence and "it is not a regular file" in evidence


async def test_changing_the_file_roots_after_approval_does_not_move_the_check(goal_world, monkeypatch):  # noqa: F811
    w = goal_world
    other = w.files.parent / "other"
    other.mkdir()
    (other / "brief.md").write_text(TOTAL)
    await w.open(GOAL + "file contains: brief.md :: Total")
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(other))
    assert await w.go() == "failed"


async def test_a_criterion_added_mid_run_in_a_checkable_form_is_looked_at_too(goal_world):  # noqa: F811
    w = goal_world
    w.work = lambda _p: (w.files / "brief.md").write_text(TOTAL) and "done"
    await w.open(GOAL + "file exists: brief.md")
    said = await w.say("/subgoal file contains: brief.md :: Total")
    assert "Added to" in said and str(w.files.resolve()) in said
    assert "cannot be added" in await w.say("/subgoal gate: check.py")
    assert "Not added" in await w.say("/subgoal file contains: brief.md")
    assert await w.go() == "succeeded"
    assert "subgoal:1: passed" in " ".join(w.verdict().evidence)


async def test_a_criterion_in_words_beside_a_check_that_holds_still_withholds_success(goal_world):  # noqa: F811
    w = goal_world
    w.work = lambda _p: (w.files / "brief.md").write_text(TOTAL) and "done"
    await w.open(GOAL + "file exists: brief.md\nverify: an editor signed it off")
    assert await w.go() == "failed"
    assert "no probe" in w.verdict().reason


@pytest.mark.parametrize("line, reason", [
    ("file exists:", "check_malformed"),
    ("file contains: brief.md", "check_malformed"),
    ("file contains: brief.md :: ", "check_malformed"),
    ("file sha256: brief.md = abc", "check_malformed"),
    ("json value: brief.md :: a..b = 1", "check_malformed"),
    ("File Contains: brief.md", "check_malformed"),
    ("file exists: ../outside.md", "check_path_refused"),
    ("file exists: /etc/passwd", "check_path_refused"),
    ("file contains: .env :: x", "check_path_refused"),
])
def test_a_check_that_is_not_complete_or_not_readable_refuses_the_goal_and_says_why(
        tmp_path, monkeypatch, line, reason):
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(tmp_path))
    with pytest.raises(GoalContractError) as refused:
        goal_intake.draft_from_text(GOAL + line)
    assert refused.value.reason == reason
    assert goal_intake.refusal_text(reason) != reason


async def test_a_file_too_big_to_read_is_still_there(goal_world):  # noqa: F811
    from agents.core.autonomy.goal_probes import MAX_PROBE_BYTES

    w = goal_world

    def work(_prompt):
        with open(w.files / "brief.md", "wb") as stream:
            stream.truncate(MAX_PROBE_BYTES + 1)

    w.work = work
    await w.open(GOAL + "file exists: brief.md")
    assert await w.go() == "succeeded"


def test_two_steps_that_read_the_same_refuse_the_goal_since_only_one_would_be_done():
    with pytest.raises(GoalContractError) as refused:
        goal_intake.draft_from_text("Brief\nstep: draft: write it\nstep: draft: Write  it")
    assert refused.value.reason == "plan_step_repeated"
    assert "word them differently" in goal_intake.refusal_text("plan_step_repeated")


def test_the_card_says_when_a_check_already_holds_before_any_work(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(tmp_path))
    (tmp_path / "old.md").write_text("left from last week")
    draft = goal_intake.draft_from_text(GOAL + "file exists: old.md\nverify: file exists: new.md")
    assert goal_intake._already_true(draft) == ["verify-1 already holds now, before any work."]


async def test_a_card_that_puts_other_words_on_a_probe_cannot_pass(goal_world):  # noqa: F811
    from agents.core.autonomy.goal_contract import SuccessCheck

    w = goal_world
    draft = goal_intake.draft_from_text(GOAL + "file exists: brief.md")
    (w.files / "brief.md").write_text("x")
    ref = draft.checks[0].probe_ref
    goal = type("Goal", (), {})()
    goal.draft = type("Draft", (), {"checks": (SuccessCheck("c", "an editor signed", ref),),
                                    "gates": (), "attempts": 1})()
    from agents.core.autonomy.company_runtime import _read_back
    from agents.core.autonomy.goal_loop import GoalLoop

    await w.open(GOAL + "file exists: brief.md")
    report = await GoalLoop(w.ledger, w.queue.get, _read_back)._check(w.run_id, goal, record=False)
    assert not report.passed
