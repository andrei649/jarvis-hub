"""H626: the page that says what works on Windows itself and in WSL 2 is made from the checks that try it on both."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
import yaml

from agents.core import host_programs, wsl_paths
from scripts import doctor, host_matrix

REPO = Path(__file__).resolve().parents[1]
WORKFLOW = REPO / ".github" / "workflows" / "h626-windows-wsl-native.yml"
GUIDE = (REPO / "docs" / "WINDOWS.md").read_text(encoding="utf-8")


def test_the_table_of_the_guide_is_the_one_that_is_tried():
    assert host_matrix.with_table(GUIDE) == GUIDE, "run: python scripts/host_matrix.py --write"
    assert len({row.name for row in host_matrix.ROWS}) == len(host_matrix.ROWS) >= 20
    for row in host_matrix.ROWS:
        for says in (row.windows, row.wsl):
            assert re.fullmatch(r"(yes|no)([,:] .+)?", says), (row.name, says)


def test_each_line_really_tries_something_here_and_leaves_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(host_matrix.tempfile, "tempdir", str(tmp_path))
    answers = tmp_path / "answers.json"
    assert host_matrix.main(["--json", str(answers)]) == 0
    made = json.loads(answers.read_text(encoding="utf-8"))
    state = {row["name"]: row["state"] for row in made["answers"]}
    for name in ("files", "undo-command", "private-files", "programs", "job-scripts", "files-page"):
        assert state[name] == "works", made
    assert [path.name for path in tmp_path.iterdir()] == ["answers.json"]
    assert "a file that a command deleted came back" in capsys.readouterr().out


@pytest.mark.parametrize("side", ["windows", "wsl"])
def test_an_answer_that_is_not_as_the_guide_says_fails_the_run(monkeypatch, capsys, side):
    def run(state):
        monkeypatch.setattr(host_matrix, "ROWS", tuple(
            host_matrix.Row(row.name, row.what, row.windows, row.wsl, lambda _place, row=row: (state(row.says(side)), "said"))
            for row in host_matrix.ROWS))
        return host_matrix.main(["--expect", side])

    monkeypatch.setattr(host_programs, "side", lambda: side)
    rows = host_matrix.ROWS
    assert run(lambda says: "works" if says.startswith("yes") else "no") == 0
    monkeypatch.setattr(host_matrix, "ROWS", rows)
    assert run(lambda says: "missing" if ", with" in says else "works" if says.startswith("yes") else "no") == 0
    for wrong in (lambda says: "no", lambda says: "works", lambda says: "missing" if says == "yes" else "no"):
        monkeypatch.setattr(host_matrix, "ROWS", rows)
        assert run(wrong) == 1
    assert "DIFFERS" in capsys.readouterr().out


def test_a_line_that_breaks_counts_as_not_working_and_the_run_on_the_wrong_side_fails(monkeypatch, capsys):
    def broken(_place):
        raise OSError("the disk is gone")

    row = host_matrix.Row("files", "Read files", "yes", "yes", broken)
    monkeypatch.setattr(host_matrix, "ROWS", (row,))
    monkeypatch.setattr(host_programs, "side", lambda: "wsl")
    assert host_matrix.main([]) == 1 and "OSError: the disk is gone" in capsys.readouterr().out
    assert host_matrix.main(["--expect", "windows"]) == 1 and "This is wsl, not windows" in capsys.readouterr().out


def report(path: Path, cases: dict[str, str]) -> Path:
    rows = "".join(f'<testcase classname="{name[:-3].replace("/", ".")}" name="test_it">{inside}</testcase>'
                   for name, inside in cases.items())
    path.write_text(f"<testsuites><testsuite>{rows}</testsuite></testsuites>", encoding="utf-8")
    return path


def test_two_reports_are_the_same_only_when_all_of_it_ran_on_both(tmp_path):
    whole = dict.fromkeys(host_matrix.TESTS, "")
    first = report(tmp_path / "windows.xml", whole)
    assert host_matrix.main(["--same", str(first), str(report(tmp_path / "wsl.xml", whole))]) == 0
    name = host_matrix.TESTS[0]
    for cases, said in (({**whole, name: '<skipped message="no"/>'}, "skipped"), ({**whole, name: "<failure/>"}, "failure"),
                        ({key: value for key, value in whole.items() if key != name}, "no test of"),
                        ({**whole, "tests/test_more.py": ""}, "only in wsl.xml")):
        second = report(tmp_path / "wsl.xml", cases)
        assert host_matrix.main(["--same", str(first), str(second)]) == 1
        assert said in "\n".join(host_matrix.same_tests(first, second))


def test_one_job_asks_both_sides_the_same_and_compares_them():
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["both-sides"]
    steps = "\n".join(str(step.get("run", "")) for step in job["steps"])
    linux = (REPO / "scripts" / "wsl_native_tests.sh").read_bytes()
    assert b"\r" not in linux
    for side, text in (("windows", steps), ("wsl", linux.decode("utf-8"))):
        assert f"host_matrix.py --expect {side}" in text and "host_matrix.py --tests" in text
        assert f"h626-{side}.xml" in text
    assert "--same h626-windows.xml h626-wsl.xml" in steps and "wsl_native_tests.sh" in steps
    assert "NERVA_HOST_NATIVE=wsl" in linux.decode("utf-8")
    assert any(step.get("env", {}).get("NERVA_HOST_NATIVE") == "windows" for step in job["steps"])
    for name in host_matrix.TESTS:
        assert (REPO / name).is_file(), name


@pytest.mark.skipif(os.name == "nt", reason="the check is about a Linux that sees the drives of Windows")
def test_the_doctor_warns_when_the_data_of_a_wsl_hub_lies_on_a_drive_of_windows(monkeypatch, tmp_path):
    table = tmp_path / "mounts"
    table.write_text(f"C:\\134 {tmp_path}/c 9p rw,aname=drvfs;path=C:\\;uid=1000 0 0\n", encoding="utf-8")
    real = wsl_paths._windows_mounts
    monkeypatch.setattr(wsl_paths, "_windows_mounts", lambda _table: real(str(table)))
    env = {"JARVIS_HOME": str(tmp_path / "c" / "nerva")}
    assert doctor.check_data_root_private(REPO, env).reason == "skipped:not_windows"          # no WSL
    monkeypatch.setattr(wsl_paths, "running_under_wsl", lambda: True)
    row = doctor.check_data_root_private(REPO, env)
    assert (row.status, row.reason) == (doctor.WARN, "data_root_on_windows_drive") and "docs/WINDOWS.md" in row.detail
    assert doctor.check_data_root_private(REPO, {"JARVIS_HOME": str(tmp_path / "home")}).status == doctor.SKIP
