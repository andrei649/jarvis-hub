"""The backend suite has to pass with the Action Kernel and the action API on as well as off.

Both ship off. The proof is the suite itself, run with both on; `.github/workflows/kernel-switches.yml` does
that every week. Here: that the run has both switches and every test file, and that a test which is about
the hub without the kernel still gets that hub in such a run.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from agents.core import worktrees
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.day_report import (
    APPROVAL_REQUIRED,
    REPORT_SCHEMA,
    DayReportExporter,
    fingerprint_of,
)
from agents.core.kernel import authorize
from agents.core.kernel.flags import kernel_enabled, unified_action_api_enabled

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
SWITCHES = ("JARVIS_ACTION_KERNEL", "JARVIS_UNIFIED_ACTION_API")


def _job(workflow: str, key: str) -> dict:
    return yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"][key]


def _run(job: dict) -> dict:
    (step,) = [step for step in job["steps"] if "test_shard.py run" in str(step.get("run"))]
    return step


def test_every_week_the_whole_suite_runs_with_both_switches_on(monkeypatch):
    job, ordinary = _job("kernel-switches.yml", "suite"), _job("ci.yml", "test-group")
    run, plain = _run(job), _run(ordinary)
    assert not set(SWITCHES) & set(plain["env"]), "ci.yml runs it as it ships"
    assert run["env"] == plain["env"] | dict.fromkeys(SWITCHES, "1")
    assert run["run"] == plain["run"]                 # the same groups, together every test file
    groups = job["strategy"]["matrix"]["group"]
    assert groups == list(range(1, int(re.search(r"\}\}/(\d+)", run["run"])[1]) + 1))
    assert not any(step.get("continue-on-error") for step in job["steps"])
    shut_in, theirs = (next(step["run"] for step in each["steps"] if "bubblewrap" in str(step.get("run")))
                       for each in (job, ordinary))
    assert shut_in == theirs                          # it stops where the tests of a confined program would be skipped
    when = yaml.safe_load((WORKFLOWS / "kernel-switches.yml").read_text(encoding="utf-8"))[True]
    assert when["schedule"] and "workflow_dispatch" in when
    # The names are the ones the hub reads.
    for name in SWITCHES:
        monkeypatch.setenv(name, run["env"][name])
    assert kernel_enabled() and unified_action_api_enabled()


@pytest.fixture
def both_on(monkeypatch):
    for name in SWITCHES:
        monkeypatch.setenv(name, "1")


def test_a_test_about_the_hub_without_the_kernel_gets_it_in_that_run_too(both_on, action_kernel_off):
    assert not kernel_enabled() and unified_action_api_enabled()


def test_the_owners_step_names_the_two_writes_that_stop_without_a_card_while_the_kernel_is_on(
        both_on, tmp_path, monkeypatch):
    """The day report's export and the hourly reclaim of worktrees ask the kernel, whose policy wants a
    person for them, and neither has a card. No test of the suite is red because of it, so it is said here."""
    def kernel(action):
        return authorize(action, policy=AutonomyPolicy())

    report = {"schema": REPORT_SCHEMA, "date": "2026-12-28"}
    report["fingerprint"] = fingerprint_of(report)

    def export():
        done = DayReportExporter(tmp_path, authorizer=kernel).export(report, "json")
        return done["ok"], done.get("reason")

    def reclaim():
        return worktrees.write_refusal(authorizer=kernel, payload={"path": str(tmp_path), "operation": "reclaim"})

    assert export() == (False, APPROVAL_REQUIRED) and "did not grant" in reclaim()
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    assert export() == (True, None) and reclaim() is None
    step = (ROOT / "docs/OWNER_TASKS.md").read_text(encoding="utf-8").split('<a id="step-kernel"></a>')[1].split("<a id=")[0]
    assert "**export json**" in step and "`autonomy.worktree_auto_reclaim`" in step
