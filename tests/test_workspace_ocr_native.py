"""NWS-10: the real Tesseract reads a two-page scan for Workspace, and the job that asks macOS cannot pass by skipping.

``.github/workflows/workspace-ocr-native.yml`` sets ``NERVA_OCR_NATIVE=tesseract`` on a throw-away Mac with
Tesseract, ``pypdfium2`` and ``pytesseract`` installed. Without it the same upload goes through a stand-in engine.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import ocr_returns_trial as trial
from tests.fixtures.workspace.doc_helpers import upload
from tests.support.workspace_fixtures import (  # noqa: F401 (ws is a fixture)
    authed,
    db,
    login,
    make_app,
    seed_company,
    ws,
)
from tests.test_workspace_assistant_helpers import ask, new_conversation
from tests.test_workspace_ocr_check import machine  # noqa: F401 (a fixture: stand-ins for the engine)

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "workspace-ocr-native.yml"
JOBS = ("tesseract-on-macos", "windows-reader")
SETTINGS = {"NERVA_WORKSPACE_KILLABLE_EXTRACTION": "1", "NERVA_WORKSPACE_OCR": "1", "NERVA_WORKSPACE_OCR_LANG": "eng"}
#: What is printed on each page of the scan and on no other.
WORDS = {1: "Paper rolls", 2: "Thermal ribbon"}

native = pytest.mark.skipif(os.environ.get("NERVA_OCR_NATIVE") != "tesseract",
                            reason="reads with a real Tesseract (.github/workflows/workspace-ocr-native.yml)")


@native
def test_ocr_check_ends_with_0_and_names_tesseract():
    done = subprocess.run([sys.executable, "-m", "agents.core.workspace", "ocr-check"], cwd=ROOT, timeout=200,
                          env={**os.environ, **SETTINGS}, capture_output=True, text=True, check=False)
    print(done.stdout)
    assert done.returncode == 0, done.stdout + done.stderr
    assert re.search(r"^engine: Tesseract \(.+\), languages eng$", done.stdout, re.M)
    assert "generated scan: 2 pages read correctly in " in done.stdout


@pytest.fixture(params=["stand-in", pytest.param("tesseract", marks=native)])
def scan(request, tmp_path, monkeypatch, ws):  # noqa: F811
    """A two-page PDF of pictures only, on a computer that can read it."""
    target = tmp_path / "returns.pdf"
    trial.draw(",", 300, target, trial._font()[0])
    if request.param == "stand-in":
        request.getfixturevalue("machine").scans(target.read_bytes(), [
            "\n".join(" ".join(row) for row in trial.rows_of(page, ",")) for page in range(len(trial.PAGES))])
    for name, value in SETTINGS.items():        # ``ws`` starts with every workspace setting cleared
        monkeypatch.setenv(name, value)
    return target.read_bytes()


def test_a_two_page_scan_goes_through_workspace(scan):
    from fastapi.testclient import TestClient

    from agents.core.routers import workspace_auth, workspace_chat, workspace_documents
    from agents.core.workspace import retrieval

    conn = db()
    try:
        company = seed_company(conn)
        client = TestClient(make_app(workspace_auth.router, workspace_documents.router, workspace_chat.router))
        csrf = login(client, company.member_a.email)

        def read(document: int) -> dict:
            """What was kept of the scan, what a search finds, and what an answer cites."""
            found = {}
            for page, words in WORDS.items():
                for word in words.split():
                    hits = retrieval.search(conn, department_ids=[company.dept_a], include_company=False, query=word)
                    assert [(hit.document_id, hit.page) for hit in hits] == [(document, page)], word
                    found[word] = hits[0].text
            asked = ask(client, csrf, new_conversation(client, csrf, company.dept_a), f"{WORDS[2]}?")
            assert asked.status_code == 201, asked.text
            [citation] = asked.json()["assistant_message"]["citations"]
            assert (citation["document_id"], citation["page"]) == (document, 2) and WORDS[2] in citation["excerpt"]
            shown = client.get(f"/api/workspace/documents/{document}").json()
            assert (shown["status"], shown["ocr"], shown["page_count"]) == ("ready", True, 2)
            kept = [tuple(row) for row in conn.execute(
                "SELECT ord, page, text FROM chunks WHERE document_id = ? ORDER BY ord", (document,))]
            return {"kept": kept, "found": found, "characters": shown["char_count"]}

        response = upload(client, csrf, company.dept_a, "returns.pdf", scan)
        assert response.status_code == 201, response.text
        made = response.json()
        assert (made["status"], made["ocr"], made["page_count"]) == ("ready", True, 2), made
        first = read(made["id"])
        original = client.get(f"/api/workspace/documents/{made['id']}/file")
        assert (original.status_code, original.content) == (200, scan)

        with conn:      # so that the same result can only come from reading the scan again
            conn.execute("UPDATE chunks SET text = 'stale' WHERE document_id = ?", (made["id"],))
        again = client.post(f"/api/workspace/documents/{made['id']}/reindex", headers=authed(client, csrf))
        assert (again.status_code, again.json()["status"], again.json()["ocr"]) == (200, "ready", True), again.text
        assert read(made["id"]) == first
        assert client.get(f"/api/workspace/documents/{made['id']}/file").content == scan
    finally:
        conn.close()


# ── the workflow ─────────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _steps(workflow: dict, job: str) -> dict[str, str]:
    return {step.get("name", step.get("run", "")): step.get("run", "") for step in workflow["jobs"][job]["steps"]}


def _all_ran(job: str) -> list[str]:
    if job == "windows-reader":
        return ["test_native_windows_job_assignment_and_pipe_roundtrip", "test_native_windows_generated_pdf_ocr_all_pages"]
    return ["test_ocr_check_ends_with_0_and_names_tesseract", "test_a_two_page_scan_goes_through_workspace[stand-in]",
            "test_a_two_page_scan_goes_through_workspace[tesseract]"]


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize(("change", "passes"), [("none", True), ("skipped", False), ("failure", False), ("gone", False)])
def test_a_case_that_did_not_run_fails_the_job(workflow, tmp_path, job, change, passes):
    names = _all_ran(job)
    if change == "gone":
        names.pop()
    inside = f"<{change}/>" if change in ("skipped", "failure") else ""
    cases = "".join(f'<testcase name="{name}">{inside if name == names[-1] else ""}</testcase>' for name in names)
    (tmp_path / "ocr-native-junit.xml").write_text(
        f'<testsuites><testsuite tests="{len(names)}" errors="0" failures="{int(change == "failure")}" '
        f'skipped="{int(change == "skipped")}">{cases}</testsuite></testsuites>', encoding="utf-8")
    script = _steps(workflow, job)["Require that every case ran here"].split("<<'PY'\n", 1)[1].rsplit("PY", 1)[0]
    done = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert (done.returncode == 0) is passes, done.stdout + done.stderr


def test_the_jobs_start_by_hand_and_for_the_files_that_read_scans(workflow):
    starts = workflow[True]             # YAML reads the bare word ``on`` as true
    assert set(starts) == {"pull_request", "workflow_dispatch"}
    watched = starts["pull_request"]["paths"]
    files = {path.relative_to(ROOT).as_posix() for pattern in watched for path in ROOT.glob(pattern)}
    assert all(list(ROOT.glob(pattern)) for pattern in watched), "each watched path exists"
    assert files >= {"agents/core/workspace/extract.py", "agents/core/workspace/extract_process.py",
                     "agents/core/workspace/ocr_check.py", "agents/core/workspace/ocr_parts.py",
                     "agents/core/workspace/win_job_process.py", "scripts/ocr_returns_trial.py",
                     "tests/test_workspace_ocr_native.py", "tests/test_workspace_windows_ocr_job.py"}
    assert {job: workflow["jobs"][job]["runs-on"] for job in workflow["jobs"]} == dict(
        zip(JOBS, ("macos-latest", "windows-latest"), strict=True))
    assert {name: str(workflow["env"][name]) for name in SETTINGS} == SETTINGS


def test_what_the_job_installs_is_pinned_and_in_no_requirements_file(workflow):
    text = WORKFLOW.read_text(encoding="utf-8")
    assert all(re.search(r"@[0-9a-f]{40}\b", line) for line in text.splitlines() if "uses:" in line)
    installs = _steps(workflow, JOBS[0])["Tesseract and its two packages, for this job only"]
    for package in ("pypdfium2", "pytesseract"):
        assert re.search(rf"^{package}==[\d.]+( --hash=sha256:[0-9a-f]{{64}})+$", installs, re.M)
        for listed in (*ROOT.glob("requirements*"), ROOT / "pyproject.toml"):
            assert package not in listed.read_text(encoding="utf-8").lower(), listed.name
    assert "pip install --no-deps --require-hashes" in installs


@pytest.mark.skipif(os.name == "nt", reason="windows-lane os-posix-api: runs the steps of the jobs in bash")
@pytest.mark.parametrize(("version", "code"), [("5.5.6", 0), ("5.5.60", 1), ("5.6.0", 1)])
def test_another_tesseract_than_the_pinned_one_ends_the_job(workflow, tmp_path, version, code):
    step = next(s for s in workflow["jobs"][JOBS[0]]["steps"] if "TESSERACT_VERSION" in s.get("env", {}))
    done = _bash(tmp_path, step["run"], {**step["env"]}, brew="exit 0", pip="exit 0",
                 tesseract=f"printf 'tesseract {version}\\n leptonica-1.87.0\\n'")
    assert done.returncode == code, done.stdout + done.stderr
    assert ("Change TESSERACT_VERSION" in done.stdout) is bool(code)


@pytest.mark.skipif(os.name == "nt", reason="windows-lane os-posix-api: runs the steps of the jobs in bash")
@pytest.mark.parametrize(("step", "says", "code", "passes"), [
    ("Which reader and which languages this Windows has", "engine: the Windows reader (x), languages eng", 0, True),
    ("Which reader and which languages this Windows has", "missing: language eng is not installed in Windows", 1, False),
    ("Which reader and which languages this Windows has", "engine: Tesseract (x), languages eng", 0, False),
    ("Which reader and which languages this Windows has", "engine: the Windows reader (x), languages eng\nnote: "
     "Windows did not list its OCR languages, so they were not checked", 0, False),
    ("The discount and return trial", "exact rows: 20/32", 0, True),
    ("The discount and return trial", "exact rows: 20/32", 1, False),
    ("The discount and return trial", "nothing was scored", 0, False),
])
def test_the_windows_job_passes_only_with_an_ocr_language_and_a_score(workflow, tmp_path, step, says, code, passes):
    done = _bash(tmp_path, _steps(workflow, "windows-reader")[step], {},
                 python=f'case "$1" in -c) echo Windows;; *) echo "{says}"; exit {code};; esac')
    assert (done.returncode == 0) is passes, done.stdout + done.stderr
    assert says in done.stdout, "what was printed stays in the log"


def _bash(tmp_path: Path, script: str, env: dict[str, str], **programs: str) -> subprocess.CompletedProcess:
    """*script* as GitHub's ``shell: bash`` runs it, with stand-ins for the programs it starts."""
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in programs.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tools / name).chmod(0o755)
    return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], cwd=tmp_path,
                          env={**env, "PATH": f"{tools}:/usr/bin:/bin", "RUNNER_TEMP": str(tmp_path)},
                          capture_output=True, text=True, check=False)
