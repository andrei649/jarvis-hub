"""FB1: on an Apple machine the installer passes its own check, the chip is found, and a local model answers.

``.github/workflows/macos-install-native.yml`` sets ``NERVA_MACOS_NATIVE=1`` on a throw-away Mac where Ollama runs
with a small model. The first three tests need that Mac. The others run everywhere: they show that each of the three
fails when its part is missing, that the answer comes from a hub that really ran, and that the job counts a skipped
test as a failure.
"""
from __future__ import annotations

import io
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from agents.core.llm.local_fitness import DEFAULT_FLOOR
from scripts import bootstrap, install_smoke
from tests.fake_local_model import fake_local_model

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "macos-install-native.yml"
MODEL = "qwen2.5:0.5b"
NATIVE = ("test_install_sh_passes_its_own_check_on_this_mac",
          "test_the_installed_copy_finds_the_apple_chip_and_its_memory",
          "test_the_installed_copy_answers_one_message_with_the_ollama_model")

native = pytest.mark.skipif(os.environ.get("NERVA_MACOS_NATIVE") != "1",
                            reason="installs Nerva on a throw-away Mac (.github/workflows/macos-install-native.yml)")
posix = pytest.mark.skipif(os.name == "nt", reason="windows-lane os-posix-api: runs start.sh or a step of the job in bash")


# ── what each of the three has to say ────────────────────────────────────────────────

def installed_and_checked(said: str) -> None:
    steps = dict(re.findall(r"^\[ok  \] (\S+) +(.+)$", said, re.M))
    assert "[FAIL]" not in said and steps.get("smoke") == "ok", said
    assert steps.get("deps") == "installed_from:requirements-beta.lock", said


def apple_with_memory(gpu: dict) -> None:
    assert gpu["kind"] == "apple", gpu
    assert gpu["measured"] is True and type(gpu["vram_total_mb"]) is int, gpu
    assert 1024 < gpu["vram_total_mb"] < gpu["unified_memory_total_mb"], gpu


# ── on the Mac ───────────────────────────────────────────────────────────────────────

def _run(*argv: str) -> str:
    done = subprocess.run(argv, cwd=ROOT, timeout=1400, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", check=False)
    print(f"$ {' '.join(argv)}\n{done.stdout}")
    assert done.returncode == 0, done.stdout[-4000:]
    return done.stdout


@pytest.fixture(scope="module")
def installed() -> str:
    """What ``./install.sh --no-start`` printed here. The tests after it use the environment it made."""
    assert (platform.system(), platform.machine()) == ("Darwin", "arm64")
    assert not (ROOT / ".venv").exists(), "this has to be a first install"
    return _run("./install.sh", "--no-start")


@native
def test_install_sh_passes_its_own_check_on_this_mac(installed):
    installed_and_checked(installed)


@native
def test_the_installed_copy_finds_the_apple_chip_and_its_memory(installed):
    said = _run(".venv/bin/python", "-c", "import json; from agents.core import hardware; "
                "print('gpu', json.dumps(hardware.detect_gpu(force=True)))")
    apple_with_memory(json.loads(re.search(r"^gpu (\{.*\})$", said, re.M)[1]))


@native
def test_the_installed_copy_answers_one_message_with_the_ollama_model(installed):
    said = _run(".venv/bin/python", "scripts/install_smoke.py", "--answer-with", MODEL, "--json")
    answer = json.loads(said[said.index("{\n"):said.rindex("}") + 1])
    assert (answer["ok"], answer["model"]) == (True, MODEL) and answer["reply"].strip()


# ── each of the three fails when its part is missing ─────────────────────────────────

@pytest.mark.parametrize(("smoke", "passes"), [
    ({"step": "smoke", "ok": True, "reason": "ok"}, True),
    ({"step": "smoke", "ok": True, "reason": "skipped"}, False),        # install.sh --skip-smoke ends with 0 too
    ({"step": "smoke", "ok": False, "reason": "smoke_failed"}, False),
    (None, False),
])
def test_an_install_that_did_not_run_its_own_check_is_refused(smoke, passes):
    printed = io.StringIO()
    bootstrap._print_human({"steps": [{"step": "deps", "ok": True, "reason": "installed_from:requirements-beta.lock"},
                                      *([smoke] if smoke else [])]}, printed)
    if passes:
        return installed_and_checked(printed.getvalue())
    with pytest.raises(AssertionError):
        installed_and_checked(printed.getvalue())


@pytest.mark.parametrize(("system", "machine", "memory", "passes"), [
    ("Darwin", "arm64", (0, "7516192768\n"), True),
    ("Darwin", "arm64", (1, ""), False),            # the chip is there and no memory figure
    ("Darwin", "x86_64", (0, "7516192768\n"), False),
    ("Linux", "aarch64", (0, "7516192768\n"), False),
])
def test_a_probe_without_the_apple_chip_or_its_memory_is_refused(monkeypatch, system, machine, memory, passes):
    from agents.core import hardware

    monkeypatch.setattr(hardware, "_gpu_cache", None)
    monkeypatch.setattr(hardware.platform, "system", lambda: system)
    monkeypatch.setattr(hardware.platform, "machine", lambda: machine)
    monkeypatch.setattr(hardware.shutil, "which", lambda name: "/usr/sbin/sysctl" if name == "sysctl" else None)
    monkeypatch.setattr(hardware, "_run_argv", lambda argv, timeout=5.0: memory)
    gpu = hardware.detect_gpu(force=True)
    if passes:
        return apple_with_memory(gpu)
    with pytest.raises(AssertionError):
        apple_with_memory(gpu)


@posix
def test_a_hub_that_really_runs_answers_and_the_receipt_names_the_model(tmp_path, capsys, monkeypatch):
    """The whole of ``--answer-with``, with a stand-in only for Ollama itself."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-one")         # a key of the owner does not reach this hub
    monkeypatch.setenv("NERVA_PORT", "1")                             # nor a setting of the owner's shell
    before = sorted((ROOT / "skills").iterdir())
    # What the real qwen2.5:0.5b wrote here once: the hub drafts a skill from it.
    reply = "Hello from the stand-in. [learn: say hello | step1: Welcome | step2: Ask]"
    with fake_local_model(model=MODEL, reply=reply, ollama=True, others=("another:1b",)) as ollama:
        code = install_smoke.main(["--answer-with", MODEL, "--ollama", ollama.url, "--state-dir", str(tmp_path), "--json"])
    said = capsys.readouterr()
    assert code == 0, said.err
    answer = json.loads(said.out)
    assert (answer["model"], answer["ready_status"]) == (MODEL, 200)
    assert answer["reply"].startswith("Hello from the stand-in.")
    asked = next(body for _path, body in ollama.requests if install_smoke.LIVE_USER_TEXT in json.dumps(body))
    assert (asked["model"], asked["options"]["num_ctx"]) == (MODEL, DEFAULT_FLOOR), "what Settings asks of a chosen model"
    assert list((tmp_path / "data").iterdir()), "the hub kept its data in the folder it was given"
    assert list((tmp_path / "home" / "skills").glob("say_hello_*/PENDING_REVIEW")), "and so did the skill it drafted"
    assert sorted((ROOT / "skills").iterdir()) == before, "nothing was written into the program"


@posix
def test_a_hub_whose_model_fails_is_no_answer(tmp_path, capsys):
    """The hub says something then too, with status 200."""
    with fake_local_model(model=MODEL, status=500, ollama=True) as ollama:
        code = install_smoke.main(["--answer-with", MODEL, "--ollama", ollama.url, "--state-dir", str(tmp_path), "--json"])
    said = capsys.readouterr()
    assert code == 1 and not said.out
    assert f"ollama:{MODEL} was asked and wrote no answer" in said.err.split("\n")[0]


def _reply(kind="answered", tokens=4, reply="Hello.", asked=(("ollama", MODEL),), truncated=False) -> dict:
    return {"reply": reply, "outcome": {"completion": {"kind": kind}}, "usage": {
        "output_tokens": tokens, "breakdown_truncated": truncated,
        "breakdown": [{"provider": provider, "model": model} for provider, model in asked]}}


@pytest.mark.parametrize("body", [
    {}, {"reply": "Hello."}, _reply(kind="unavailable"), _reply(kind="timeout"), _reply(tokens=None), _reply(tokens=0),
    _reply(reply=" "), _reply(asked=()), _reply(asked=[("lm-studio", MODEL)]), _reply(asked=[("ollama", "qwen3:7b")]),
    _reply(asked=[("ollama", MODEL), ("anthropic", "a-cloud-model")]), _reply(truncated=True),
])
def test_an_answer_that_does_not_name_only_the_ollama_model_is_refused(body):
    install_smoke.wrote_the_answer(_reply(), MODEL)
    with pytest.raises(RuntimeError, match=re.escape(f"ollama:{MODEL}")):
        install_smoke.wrote_the_answer(body, MODEL)


# ── the workflow ─────────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def steps(workflow) -> dict[str, dict]:
    (job,) = workflow["jobs"].values()
    assert job["runs-on"] == "macos-latest"
    return {step.get("name", step.get("run", step.get("uses"))): step for step in job["steps"]}


@pytest.mark.parametrize("name", NATIVE)
@pytest.mark.parametrize(("change", "passes"), [("none", True), ("skipped", False), ("failure", False), ("gone", False)])
def test_a_case_that_did_not_run_on_the_mac_fails_the_job(steps, tmp_path, name, change, passes):
    names = [other for other in NATIVE if change != "gone" or other != name]
    inside = f"<{change}/>" if change in ("skipped", "failure") else ""
    cases = "".join(f'<testcase name="{one}">{inside if one == name else ""}</testcase>' for one in names)
    (tmp_path / "macos-install-junit.xml").write_text(
        f'<testsuites><testsuite tests="{len(names)}" errors="0" failures="{int(change == "failure")}" '
        f'skipped="{int(change == "skipped")}">{cases}</testsuite></testsuites>', encoding="utf-8")
    script = steps["Require that every case ran here"]["run"].split("<<'PY'\n", 1)[1].rsplit("PY", 1)[0]
    done = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert (done.returncode == 0) is passes, done.stdout + done.stderr


def test_the_job_starts_by_hand_and_for_the_files_it_runs(workflow, steps):
    starts = workflow[True]             # YAML reads the bare word ``on`` as true
    assert set(starts) == {"pull_request", "workflow_dispatch"}
    watched = starts["pull_request"]["paths"]
    assert all((ROOT / path).is_file() for path in watched), "each watched path exists"
    assert {"install.sh", "start.sh", "scripts/bootstrap.py", "scripts/install_smoke.py", "agents/core/hardware.py",
            "agents/core/llm/base.py", "tests/test_macos_install_native.py", "tests/fake_local_model.py",
            WORKFLOW.relative_to(ROOT).as_posix()} <= set(watched)
    ran = steps["The installer's own check, the chip, and one answer"]
    assert ran["env"]["NERVA_MACOS_NATIVE"] == "1" and "tests/test_macos_install_native.py" in ran["run"]
    assert "continue-on-error" not in WORKFLOW.read_text(encoding="utf-8")
    assert all(re.search(r"@[0-9a-f]{40}\b", line) for line in WORKFLOW.read_text(encoding="utf-8").splitlines() if "uses:" in line)


OLLAMA = "Ollama and a small model, for this job only"
ALONE = "Ollama answers without Nerva"


@posix
@pytest.mark.parametrize(("step", "programs", "passes", "says"), [
    (OLLAMA, {}, True, f"ollama pull {MODEL}"),
    (OLLAMA, {"shasum": "echo FAILED; exit 1"}, False, "FAILED"),                      # another archive than the pinned one
    (ALONE, {}, True, "ollama ps"),
    (ALONE, {"curl": "[ -e made ] || exit 22; echo '\"done\":true'"}, True, "::warning::The model did not run"),
    (ALONE, {"curl": "exit 22"}, False, "::warning::The model did not run"),
])
def test_ollama_is_the_pinned_one_and_answers_before_nerva_is_asked(steps, tmp_path, step, programs, passes, says):
    tools, ollama = tmp_path / "bin", tmp_path / "ollama" / "ollama"
    for folder in (tools, ollama.parent):
        folder.mkdir()
    stand_ins = {"curl": "echo '\"done\":true'", "shasum": "cat", "tar": "exit 0", "sleep": "exit 0", **programs}
    for file, body in [(ollama, 'echo "ollama $*"; [ "$1" != create ] || touch made'),
                       *((tools / name, body) for name, body in stand_ins.items())]:
        file.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        file.chmod(0o755)
    done = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", steps[step]["run"]], cwd=tmp_path,
                          env={**steps[step].get("env", {}), "PATH": f"{tools}:/usr/bin:/bin", "RUNNER_TEMP": str(tmp_path)},
                          capture_output=True, text=True, check=False)
    assert (done.returncode == 0) is passes, done.stdout + done.stderr
    assert says in done.stdout, done.stdout + done.stderr
