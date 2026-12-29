"""The documented coding workflows, followed in a real chat: simplify, debug, test first, plan.

One booted hub serves the file. A scripted model on loopback asks for the edits and commands,
the owner accepts each card over HTTP, and the project's own pytest really runs, so what the
evidence ledger, the review diff and the saved plan say is what happened and not a fixture.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from agents.core.verify import evidence
from tests.test_d05_session_checkouts import IDENTITY, OWNER, Hub, _git, hub  # noqa: F401 - the booted hub

SUITE = f'"{sys.executable}" -m pytest -q'


def _project(hub: Hub, name: str, **files: str) -> Path:
    root = hub.root / name
    root.mkdir()
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    for stem, text in files.items():
        (root / f"{stem}.py").write_text(text, encoding="utf-8", newline="\n")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", ".")
    _git(root, *IDENTITY, "commit", "-q", "-m", "base")
    return root


def _run(hub: Hub, chat: str, root: Path, command: str = SUITE) -> dict:
    """One approved command of the chat; what it printed and how it ended."""
    [card] = hub.ask(chat, ("terminal_run", {"target": "local-host", "command": command, "cwd": str(root)}))
    hub.accept(card)
    return hub.orch.autonomy_queue.get(card).result["result"]


def _say(hub: Hub, chat: str, message: str, *steps: dict, route: str = "/chat") -> str:
    hub.orch.loop_detector.reset()
    hub.model.script = list(steps)
    answer = hub.client.post(route, headers=OWNER, json={"message": message, "session_id": chat})
    assert answer.status_code == 200, answer.text
    return answer.text if route == "/chat/stream" else answer.json()["reply"]


def _call(name: str, **args) -> dict:
    return {"tool_calls": [{"id": "c0", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}]}


def _state(root: Path) -> str:
    return evidence.status(str(root))["status"]


def _outcomes(root: Path) -> list[tuple[str, str]]:
    """The project's ledger rows, oldest first."""
    return [(row["status"], row["scope"]) for row in reversed(evidence.recent(str(root), 50))]


def _waiting(chat: str) -> list[str]:
    return [item["root"] for item in evidence.pending(chat)]


# ── simplify ────────────────────────────────────────────────────────────────

LONG = """def grade(score):
    if score >= 90:
        result = "high"
    else:
        if score >= 50:
            result = "middle"
        else:
            if score < 50:
                result = "low"
            else:
                result = "low"
    return result
"""
SHORT = """def grade(score):
    if score >= 90:
        return "high"
    return "middle" if score >= 50 else "low"
"""
GRADE_TESTS = """import pytest

from grades import grade


@pytest.mark.parametrize("score, expected", [
    (100, "high"), (90, "high"), (89, "middle"), (50, "middle"), (49, "low"), (-1, "low")])
def test_grade(score, expected):
    assert grade(score) == expected
"""


@pytest.mark.parametrize("simpler, ends", [(SHORT, "passed"), (SHORT.replace(">= 50", "> 50"), "failed")],
                         ids=["same-behaviour", "changed-behaviour"])
def test_a_simplified_function_is_held_to_the_same_unchanged_tests(hub, simpler, ends):  # noqa: F811
    root = _project(hub, f"simplify-{ends}", grades=LONG, test_grades=GRADE_TESTS)
    chat = hub.new_chat(f"simplify-{ends}")
    assert _run(hub, chat, root)["exit_code"] == 0
    assert _state(root) == "passed"

    hub.write(chat, root / "grades.py", simpler)
    assert _state(root) == "stale" and _waiting(chat) == [str(root)]        # the old pass no longer counts

    # What the owner reviews is the function alone: the tests that judge it are the ones from before.
    review = hub.client.get("/api/code-review/diff", headers=OWNER, params={"repo_path": str(root)})
    assert review.status_code == 200, review.text
    assert [item["path"] for item in review.json()["files"]] == ["grades.py"]
    assert (root / "test_grades.py").read_text(encoding="utf-8") == GRADE_TESTS

    result = _run(hub, chat, root)
    assert (result["exit_code"] == 0) is (ends == "passed")
    assert _state(root) == ends and _outcomes(root) == [("passed", "full"), (ends, "full")]
    assert _waiting(chat) == ([] if ends == "passed" else [str(root)])
    if ends == "failed":
        assert "test_grade[50-middle]" in result["stdout"] and "1 failed, 5 passed" in result["stdout"]


# ── debug ───────────────────────────────────────────────────────────────────

STATS = """def mean(values):
    total = sum(values)
    return total / len(values)


def summary(quarters):
    return {name: mean(values) for name, values in quarters.items()}
"""
STATS_TESTS = """from stats import summary


def test_a_quarter_without_sales_counts_as_zero():
    assert summary({"q1": [2, 4], "q2": []}) == {"q1": 3, "q2": 0}
"""


def test_the_cause_named_for_a_failing_test_reproduces_that_failure_and_fixing_it_ends_both(hub):  # noqa: F811
    root = _project(hub, "debug", stats=STATS, test_stats=STATS_TESTS)
    chat = hub.new_chat("debug")
    failure = _run(hub, chat, root)
    assert "Fix root causes, not symptoms" in hub.model.requests[-1]["messages"][0]["content"]
    assert failure["exit_code"] == 1 and _outcomes(root) == [("failed", "full")] and _state(root) == "failed"

    # The model reads the code the failure points at and names one line as the cause.
    said = _say(hub, chat, f"This is what it printed:\n{failure['stdout'][-900:]}",
                _call("file_read", path=str(root / "stats.py")),
                {"content": "The cause is stats.py:3: `mean` divides by len(values), which is 0 for an empty list."})
    seen = [m for m in hub.model.requests[-1]["messages"] if m["role"] == "tool"]
    assert "return total / len(values)" in seen[-1]["content"]
    named, line = re.search(r"(\w+\.py):(\d+)", said).groups()

    # The cause alone, without the test or the caller it was found through, fails the same way.
    reproduce = f'"{sys.executable}" -c "import stats; stats.mean([])"'
    alone = _run(hub, chat, root, reproduce)
    assert alone["exit_code"] == 1
    assert f"{named}:{line}: ZeroDivisionError" in failure["stdout"]
    assert f"line {line}, in mean\n    return total / len(values)" in alone["stderr"]
    assert alone["stderr"].rstrip().splitlines()[-1].startswith("ZeroDivisionError")

    fixed = STATS.splitlines(keepends=True)
    fixed[int(line) - 1] = "    return total / len(values) if values else 0\n"
    hub.write(chat, root / named, "".join(fixed))
    assert _git(root, "diff", "--numstat") == f"1\t1\t{named}"             # that line and no other
    assert _run(hub, chat, root, reproduce)["exit_code"] == 0
    assert _state(root) == "stale"                                         # the reproduction is not the suite
    assert _run(hub, chat, root)["exit_code"] == 0
    assert _outcomes(root) == [("failed", "full"), ("passed", "full")] and _state(root) == "passed"


# ── test first ──────────────────────────────────────────────────────────────

SLUG = """def slug(title):
    return title.lower()
"""
SLUG_TESTS = """from slugs import slug


def test_lower_case():
    assert slug("Plan") == "plan"
"""
NEW_TEST = """

def test_spaces_become_dashes():
    assert slug("My first plan") == "my-first-plan"
"""


def test_a_new_test_is_recorded_failing_before_the_change_and_passing_after_it(hub):  # noqa: F811
    root = _project(hub, "test-first", slugs=SLUG, test_slugs=SLUG_TESTS)
    chat = hub.new_chat("test-first")
    hub.write(chat, root / "test_slugs.py", SLUG_TESTS + NEW_TEST)
    red = _run(hub, chat, root)
    assert "Run the project's own test" in hub.model.requests[-1]["messages"][0]["content"]
    # It fails because the behaviour is missing, not because the test cannot run.
    assert red["exit_code"] == 1 and "1 failed, 1 passed" in red["stdout"]
    assert "FAILED test_slugs.py::test_spaces_become_dashes - AssertionError" in red["stdout"]
    assert _state(root) == "failed" and _waiting(chat) == [str(root)]

    hub.write(chat, root / "slugs.py", SLUG.replace("lower()", 'lower().replace(" ", "-")'))
    assert _state(root) == "stale" and _waiting(chat) == [str(root)]
    green = _run(hub, chat, root)
    assert green["exit_code"] == 0 and "2 passed" in green["stdout"]

    rows = evidence.recent(str(root))
    assert [(row["status"], row["command"], row["scope"]) for row in reversed(rows)] == [
        ("failed", SUITE, "full"), ("passed", SUITE, "full")]
    assert {row["session_id"] for row in rows} == {chat}
    assert _state(root) == "passed" and _waiting(chat) == []
    assert evidence.verify_chain(hub.orch.intent_log)["ok"] is True
    status = _say(hub, chat, f"/verify status {root}")
    assert "Evidence: passed" in status, status


# ── plan ────────────────────────────────────────────────────────────────────

PLAN = """# Export the reading list

## Goal
Let the owner save the reading list as a file.

## Assumptions
- The list stays under 10,000 rows.

## Open questions
- CSV or JSON as the default format?
"""


@pytest.mark.parametrize("route", ["/chat", "/chat/stream"])
@pytest.mark.parametrize("task", ["add an export of the reading list", "deploy the server and design its logo"],
                         ids=["one-topic", "several-topics"])
def test_a_plan_is_asked_for_its_assumptions_and_open_questions_and_saved_with_them(hub, task, route):  # noqa: F811
    chat = hub.new_chat(f"plan-{len(task)}-{len(route)}")
    before = len(hub.model.requests)
    try:
        # The model may end with a note to the hub; that is no part of the plan.
        said = _say(hub, chat, f"/plan {task}", {"content": PLAN + "[learn: export a list | read,write | export]"},
                    route=route)
        prompts = [request["messages"][-1]["content"] for request in hub.model.requests[before:]]
        asked = " ".join(prompts[0].split())
        assert f"Task to plan: {task}" in asked
        assert "Current context / assumptions." in asked and "Risks, tradeoffs, and open questions." in asked
        assert "genuinely underspecified, ask a brief clarifying question instead of guessing" in asked
        assert len(prompts) == 1                                          # nobody rewrote the plan
        assert "[handoff:" not in asked                    # one agent writes it: it is offered nobody to pass it to
        assert route == "/chat/stream" or said.startswith(PLAN.strip())
        [saved] = hub.client.portal.call(_plans, chat)
        text = Path(saved).read_text(encoding="utf-8")
        assert "## Assumptions\n- The list stays under 10,000 rows." in text
        assert "## Open questions\n- CSV or JSON as the default format?" in text
        assert text.strip() == PLAN.strip()
    finally:
        _say(hub, chat, "/plan off")


async def _plans(chat: str) -> list[str]:
    from agents.core.kernel.plan_mode import default_store

    return default_store().state(chat)["plans"]
