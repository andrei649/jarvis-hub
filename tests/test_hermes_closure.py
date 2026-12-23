"""The closure record says only what a test in this repository can show.

``docs/research/2026-12-23-hermes-closure.csv`` lists the audit requirements that moved after
December 8. A row that names no test, names a missing one, or calls itself closed while listing an
open part must stop the build, and the summary page must be the one the record produces.
"""

import csv
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))

from scripts import hermes_closure as closure  # noqa: E402


def _write(path, *rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        out = csv.DictWriter(handle, closure.FIELDS, lineterminator="\n")
        out.writeheader()
        for row in rows:
            out.writerow({**dict.fromkeys(closure.FIELDS, ""), **row})


GOOD = {"id": "H061", "state": "closed", "what_holds": "A burst is bounded.", "test": "tests/test_hermes_closure.py"}


def test_every_row_of_the_record_is_backed_by_a_test_or_a_reason():
    assert closure.problems() == []


def test_the_summary_page_is_the_one_the_record_produces():
    assert closure.main(["build", "--check"]) == 0


def test_the_audit_counts_the_page_relies_on_have_not_moved():
    counts = closure.tally()
    assert [counts[p]["total"] for p in closure.PRIORITIES] == [220, 182, 58]


@pytest.mark.parametrize(
    ("row", "complaint"),
    [
        ({"id": "H002"}, "not one of the requirements"),
        ({"state": "done"}, "unknown state"),
        ({"what_holds": " "}, "says nothing about what now holds"),
        ({"still_open": "Windows."}, "something is still open"),
        ({"state": "advanced"}, "does not say what is open"),
        ({"state": "owner", "still_open": "A real phone."}, "without saying what to do"),
        ({"test": ""}, "no test named"),
        ({"test": "tests/test_never_written.py"}, "does not exist"),
    ],
)
def test_a_row_that_cannot_be_checked_is_named(tmp_path, monkeypatch, row, complaint):
    path = tmp_path / "closure.csv"
    _write(path, {**GOOD, **row})
    monkeypatch.setattr(closure, "RECORD", path)
    assert [p for p in closure.problems() if complaint in p]


def test_two_rows_for_one_requirement_are_refused(tmp_path, monkeypatch):
    path = tmp_path / "closure.csv"
    _write(path, GOOD, {**GOOD, "state": "advanced", "still_open": "Windows."})
    monkeypatch.setattr(closure, "RECORD", path)
    with pytest.raises(SystemExit, match="H061"):
        closure.record()


def test_a_stale_page_fails_the_check_and_build_repairs_it(tmp_path, monkeypatch, capsys):
    path, page = tmp_path / "closure.csv", tmp_path / "closure.md"
    _write(path, GOOD)
    monkeypatch.setattr(closure, "RECORD", path)
    monkeypatch.setattr(closure, "PAGE", page)
    monkeypatch.setattr(closure, "ROOT", tmp_path)
    monkeypatch.setattr(closure, "problems", lambda: [])
    assert closure.main(["build", "--check"]) == 1
    assert "stale" in capsys.readouterr().err
    assert closure.main(["build"]) == 0 and closure.main(["build", "--check"]) == 0
    text = page.read_text(encoding="utf-8")
    assert "**1 are closed**" in text and "[H061](../../tests/test_hermes_closure.py)" in text


def test_open_lists_untouched_and_advanced_requirements_but_not_closed_ones(tmp_path, monkeypatch, capsys):
    path = tmp_path / "closure.csv"
    _write(path, GOOD, {"id": "H060", "state": "advanced", "what_holds": "x", "still_open": "A second client.",
                        "test": "tests/test_hermes_closure.py"})
    monkeypatch.setattr(closure, "RECORD", path)
    assert closure.main(["open", "--family", "HM-04"]) == 0
    out = capsys.readouterr().out
    assert "H061 " not in out and "H060 P0 HM-04 advanced: A second client." in out and "H062 P0 HM-04 untouched" in out
