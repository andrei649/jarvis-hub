"""The short browser check: one named set, run by `npm run e2e:smoke` and by HUD E2E on request.

What a run of the set proves is in the specs (frontend/e2e). Here: which tests are in it, and
when the workflow runs it. The set itself is listed by Playwright in
frontend/src/test/e2e-smoke-selection.test.ts, which runs in the frontend job.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import subprocess
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
FLOWS = {"load", "chat", "settings", "phone"}
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/e2e.yml").read_text(encoding="utf-8"))
TRIGGERS = WORKFLOW[True]                     # YAML 1.1 reads the key `on` as true
JOB = WORKFLOW["jobs"]["e2e"]
SMOKE = {"suite": "smoke", "browsers": "chromium", "iterations": "1"}
FULL = {"suite": "full", "browsers": "chromium", "iterations": "1"}


def evaluate(expression: str, event: str, inputs: dict | None, project: str = "chromium"):
    """A workflow expression, for the few operators this file uses (&&, ||, !, ==, a call)."""
    text = re.sub(r"^\$\{\{|\}\}$", "", expression.strip())
    text = re.sub(r"!(?!=)", " not ", text.replace("&&", " and ").replace("||", " or "))
    names = {"github.event_name": event, "matrix.project": project,
             **{f"inputs.{name}": (inputs or {}).get(name) for name in ("suite", "browsers", "iterations")}}
    calls = {"fromJSON": json.loads, "always": lambda: True, "failure": lambda: False, "cancelled": lambda: False,
             "format": lambda pattern, *args: pattern.format(*args)}

    def value(node):
        match node:
            case ast.Constant():
                return node.value
            case ast.Attribute():
                return names[ast.unparse(node)]
            case ast.UnaryOp(op=ast.Not()):
                return not value(node.operand)
            case ast.Compare(ops=[ast.Eq()]):
                return value(node.left) == value(node.comparators[0])
            case ast.Compare(ops=[ast.NotEq()]):
                return value(node.left) != value(node.comparators[0])
            case ast.Call():
                return calls[ast.unparse(node.func)](*map(value, node.args))
            case ast.BoolOp():
                stop = isinstance(node.op, ast.Or)
                for part in node.values:
                    result = value(part)
                    if bool(result) is stop:
                        break
                return result
        raise AssertionError(f"not covered here: {ast.unparse(node)}")

    return value(ast.parse(text.strip(), mode="eval").body)


def projects(event: str, inputs: dict | None = None) -> list[str]:
    return [row["project"] for row in evaluate(JOB["strategy"]["matrix"]["include"], event, inputs)]


def commands(event: str, inputs: dict | None = None) -> list[str]:
    """The Playwright commands of the first job a run starts (the schedule starts it with Chromium)."""
    project = projects(event, inputs)[0]
    return [line.strip() for step in JOB["steps"] if evaluate(step.get("if", "always()"), event, inputs, project)
            for line in step.get("run", "").splitlines() if "npm run e2e" in line or "playwright test" in line]


def step_named(name: str) -> dict:
    return next(step for step in JOB["steps"] if step.get("name") == name)


def test_every_named_flow_has_a_test_in_the_smoke_set():
    tags = set()
    for spec in (FRONTEND / "e2e").glob("*.spec.ts"):
        tags |= set(re.findall(r"@smoke:(\w+)", spec.read_text(encoding="utf-8")))
    assert tags == FLOWS


def test_the_smoke_command_runs_the_smoke_configuration():
    scripts = json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))["scripts"]
    assert scripts["e2e:smoke"] == "playwright test -c playwright.smoke.config.ts"
    assert (FRONTEND / "playwright.smoke.config.ts").is_file()


def test_a_manual_smoke_run_runs_the_smoke_set_and_nothing_else():
    assert commands("workflow_dispatch", SMOKE) == ["npm run e2e:smoke"]


@pytest.mark.parametrize("browsers", ["chromium", "matrix"])
def test_a_manual_smoke_run_is_one_chromium_job_whatever_browsers_is_set_to(browsers):
    inputs = {**SMOKE, "browsers": browsers}
    rows = evaluate(JOB["strategy"]["matrix"]["include"], "workflow_dispatch", inputs)
    assert rows == [{"project": "smoke", "browser": "chromium"}]
    assert commands("workflow_dispatch", inputs) == ["npm run e2e:smoke"]
    assert evaluate(JOB["env"]["E2E_BROWSER_MATRIX"], "workflow_dispatch", inputs) == "0"


@pytest.mark.parametrize(("event", "inputs"), [("push", None), ("schedule", None), ("workflow_dispatch", FULL)])
def test_every_other_run_keeps_the_full_suite(event, inputs):
    ran = commands(event, inputs)
    assert "npm run e2e:smoke" not in ran
    assert ran[0] == 'npm run e2e -- --project="$E2E_PROJECT"'
    assert [c.rsplit(" ", 1)[-1] for c in ran[1:]] == ["playwright.workspace.config.ts",
                                                      "playwright.routing-consent.config.ts",
                                                      "playwright.memory-graph.config.ts",
                                                      "playwright.runtime-mismatch.config.ts",
                                                      "playwright.deep-links.config.ts",
                                                      "playwright.voice.config.ts",
                                                      "playwright.media-screen.config.ts",
                                                      "playwright.sw03.config.ts",
                                                      "playwright.private-vault.config.ts",
                                                      "playwright.composer-live.config.ts",
                                                      "playwright.preview.config.ts",
                                                      "playwright.ui-plugins.config.ts",
                                                      "playwright.terminal.config.ts"]
    assert len(projects(event, inputs)) == (4 if event == "schedule" else 1)


def test_a_manual_full_matrix_still_starts_the_four_browsers():
    assert len(projects("workflow_dispatch", {**FULL, "browsers": "matrix"})) == 4


def test_the_smoke_set_is_a_choice_on_a_manual_run_and_adds_no_pull_request_trigger():
    assert set(TRIGGERS) == {"schedule", "workflow_dispatch", "push"}
    suite = TRIGGERS["workflow_dispatch"]["inputs"]["suite"]
    assert (suite["type"], suite["options"], suite["default"]) == ("choice", ["full", "smoke"], "full")


def test_only_a_smoke_run_publishes_times_and_a_failed_one_does_too():
    condition = step_named("Publish smoke times")["if"]
    assert evaluate(condition, "workflow_dispatch", SMOKE, "smoke") and "always()" in condition
    assert not evaluate(condition, "push", None, "chromium")
    # The job's clock starts before the first installation.
    assert "JOB_STARTED" in JOB["steps"][0]["run"]
    assert 'echo "TESTS_STARTED=' in step_named("Short browser check")["run"].splitlines()[0]


@pytest.mark.skipif(os.name == "nt", reason="the browser workflow runs on ubuntu only and its steps are bash")
@pytest.mark.parametrize(("job", "tests", "lines"), [
    (100, 40, ["Tests, with the hub's start: 4", "installation: 10", "Within the three minutes"]),
    (300, 200, ["Tests, with the hub's start: 20", "installation: 30", "Over the three minutes"]),
    (60, None, ["Tests: not started", "installation: 6", "Within the three minutes"]),
])
def test_the_published_times_say_whether_the_whole_job_fits_the_limit(tmp_path, job, tests, lines):
    summary = tmp_path / "summary.md"
    now = int(time.time())
    env = {"PATH": os.environ["PATH"], "GITHUB_STEP_SUMMARY": str(summary), "JOB_STARTED": str(now - job)}
    if tests is not None:
        env["TESTS_STARTED"] = str(now - tests)
    subprocess.run(["bash", "-e", "-c", step_named("Publish smoke times")["run"]], env=env, check=True)
    text = summary.read_text(encoding="utf-8")
    for line in lines:
        assert line in text


@pytest.fixture
def hub(monkeypatch):
    monkeypatch.syspath_prepend(str(FRONTEND / "e2e/support"))
    monkeypatch.syspath_prepend(str(ROOT / "tests/support"))
    spec = importlib.util.spec_from_file_location("smoke_hub", FRONTEND / "e2e/support/smoke_hub.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_smoke_hub_removes_the_home_of_an_old_killed_run_and_no_other(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(hub.tempfile, "gettempdir", lambda: str(tmp_path))
    for name in ("nerva-e2e-smoke-old", "nerva-e2e-smoke-now", "somebody-else"):
        (tmp_path / name / "home").mkdir(parents=True)
        if name != "nerva-e2e-smoke-now":
            os.utime(tmp_path / name, (1, 1))
    hub.remove_old_runs()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["nerva-e2e-smoke-now", "somebody-else"]


def test_the_smoke_hub_starts_from_an_empty_home_without_the_developer_settings(hub, tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", "/somebody/else")
    monkeypatch.setenv("NERVA_WORKSPACE", "1")
    for name in ("OPENAI_API_KEY", "GH_TOKEN", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "sample-value")
    monkeypatch.setenv("https_proxy", "http://proxy.example:3128")
    env = hub.hub_environment(tmp_path, port=18600, model_url="http://127.0.0.1:18601")
    assert env["JARVIS_HOME"] == str(tmp_path / "home")
    assert env["JARVIS_LM_STUDIO_URL"] == "http://127.0.0.1:18601"
    assert env["PYTHON_DOTENV_DISABLED"] == "1"
    assert "NERVA_WORKSPACE" not in env and "sample-value" not in env.values()
    # Its own web requests go to a closed port, not through the machine's proxy.
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:9" and "https_proxy" not in env
