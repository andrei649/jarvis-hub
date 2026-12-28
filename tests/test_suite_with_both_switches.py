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

from agents.core.kernel.flags import kernel_enabled, unified_action_api_enabled

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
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
