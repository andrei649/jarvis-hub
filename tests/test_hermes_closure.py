"""The closure record says only what a test in this repository can show.

``docs/research/2026-12-23-hermes-closure.csv`` lists the audit requirements that moved after
December 8. A row that names no test, names a missing one, or calls itself closed while listing an
open part must stop the build, and the summary page must be the one the record produces.
"""

import csv
import re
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


def test_every_upstream_change_and_page_has_one_row_with_a_test_or_a_reason():
    assert closure.followup_problems() == []


def test_the_changes_and_pages_the_review_listed_have_not_moved():
    kinds = [item["kind"] for item in closure.due().values()]
    assert [kinds.count("change"), kinds.count("page")] == [45, 324]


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
    monkeypatch.setattr(closure, "BACKLOG", tmp_path / "BACKLOG.md")
    closure.BACKLOG.write_text("- [ ] **HM-04 — Conversation.** Text.\n", encoding="utf-8")
    monkeypatch.setattr(closure, "ROOT", tmp_path)
    monkeypatch.setattr(closure, "problems", lambda: [])
    monkeypatch.setattr(closure, "followup_problems", lambda: [])
    assert closure.main(["build", "--check"]) == 1
    assert "stale" in capsys.readouterr().err
    assert closure.main(["build"]) == 0 and closure.main(["build", "--check"]) == 0
    text = page.read_text(encoding="utf-8")
    assert "**1 are closed**" in text and "[H061](../../tests/test_hermes_closure.py)" in text
    assert "\n  **Record:** 1 of 30 requirements closed" in closure.BACKLOG.read_text(encoding="utf-8")


def test_open_lists_untouched_and_advanced_requirements_but_not_closed_ones(tmp_path, monkeypatch, capsys):
    path = tmp_path / "closure.csv"
    _write(path, GOOD, {"id": "H060", "state": "advanced", "what_holds": "x", "still_open": "A second client.",
                        "test": "tests/test_hermes_closure.py"})
    monkeypatch.setattr(closure, "RECORD", path)
    assert closure.main(["open", "--family", "HM-04"]) == 0
    out = capsys.readouterr().out
    assert "H061 " not in out and "H060 P0 HM-04 advanced: A second client." in out and "H062 P0 HM-04 untouched" in out


DUE = {"D01": {"family": "HM-01", "kind": "change", "title": "Open a page", "check": "It opens.", "held": ""},
       "D09": {"family": "HM-01", "kind": "change", "title": "Another platform", "check": "Ask first.", "held": "yes"},
       "website/docs/a.md": {"family": "HM-04", "kind": "page", "title": "a", "check": "Compare it.", "held": ""}}
FOLLOWUPS = [{"id": "D01", "state": "covered", "test": "tests/test_hermes_closure.py::test_two_rows_for_one_requirement_are_refused"},
             {"id": "D09", "state": "held", "note": "A platform outside the current scope."},
             {"id": "website/docs/a.md", "state": "tracked", "requirement": "H061", "note": "The same burst."}]


def _followups(tmp_path, monkeypatch, *rows, requirement=None):
    path, rec = tmp_path / "followups.csv", tmp_path / "closure.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        out = csv.DictWriter(handle, closure.FOLLOWUP_FIELDS, lineterminator="\n")
        out.writeheader()
        out.writerows({**dict.fromkeys(closure.FOLLOWUP_FIELDS, ""), **row} for row in rows)
    _write(rec, *([requirement] if requirement else []))
    monkeypatch.setattr(closure, "FOLLOWUPS", path)
    monkeypatch.setattr(closure, "RECORD", rec)
    monkeypatch.setattr(closure, "due", lambda: DUE)


@pytest.mark.parametrize(
    ("index", "change", "complaint"),
    [
        (0, {"id": "D99"}, "not a change or page"),
        (0, {"id": "D99"}, "D01: no row"),
        (0, {"state": "done"}, "unknown state"),
        (0, {"test": ""}, "no test named"),
        (0, {"test": "tests/test_never_written.py"}, "does not exist"),
        (0, {"test": "tests/test_hermes_closure.py::test_nobody_wrote"}, "does not exist"),
        (0, {"state": "held", "note": "Later."}, "only what the review held"),
        (1, {"state": "irrelevant", "note": "Not ours."}, "only what the review held"),
        (1, {"note": ""}, "no note says why"),
        (2, {"requirement": "H002"}, "did not leave open"),
    ],
)
def test_a_followup_that_cannot_be_checked_is_named(tmp_path, monkeypatch, index, change, complaint):
    _followups(tmp_path, monkeypatch, *FOLLOWUPS)
    assert closure.followup_problems() == []
    rows = [{**row, **change} if i == index else row for i, row in enumerate(FOLLOWUPS)]
    _followups(tmp_path, monkeypatch, *rows)
    assert [p for p in closure.followup_problems() if complaint in p]


def test_a_family_is_finished_only_when_its_requirements_changes_and_pages_are(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(closure, "audit", lambda: {"H061": {"backlog": "HM-08", "priority": "P0", "acceptance": "A burst is bounded."},
                                                   "H062": {"backlog": "HM-01", "priority": "P0", "acceptance": "It scrolls."}})
    _followups(tmp_path, monkeypatch, {**FOLLOWUPS[0], "state": "open", "test": "", "note": "Nothing opens it."}, *FOLLOWUPS[1:])
    assert closure.family_left("HM-01") == ["H062 untouched: It scrolls.", "D01 open: Nothing opens it."]
    assert closure.family_left("HM-04") == ["website/docs/a.md waits for H061 (untouched)"]
    _followups(tmp_path, monkeypatch, *FOLLOWUPS, requirement=GOOD)
    assert closure.family_left("HM-04") == [] and closure.family_left("HM-08") == []
    assert closure.main(["family", "hm-04"]) == 0
    assert "nothing left" in capsys.readouterr().out


def test_a_familys_backlog_row_is_ticked_and_worded_by_the_record(tmp_path, monkeypatch):
    asked = {"H061": {"backlog": "HM-04", "priority": "P0", "acceptance": "A burst is bounded."},
             "H062": {"backlog": "HM-04", "priority": "P0", "acceptance": "It scrolls."}}
    monkeypatch.setattr(closure, "audit", lambda: asked)
    monkeypatch.setattr(closure, "BACKLOG", tmp_path / "BACKLOG.md")
    before, note, other = "- [ ] **HM-04 — Conversation.** Text.\n", "  An older note.\n", "- [ ] **HM-03 — Held.** No row of the audit.\n"
    closure.BACKLOG.write_text(before + note + other, encoding="utf-8")

    def row(*rest):
        _followups(tmp_path, monkeypatch, *FOLLOWUPS)
        _write(closure.RECORD, GOOD, *rest)
        text = closure.backlog()
        closure.BACKLOG.write_text(text, encoding="utf-8")
        assert text.endswith(note + other) and closure.backlog() == text          # a second build changes nothing
        return text.removesuffix(note + other).splitlines()

    assert row() == ["- [ ] **HM-04 — Conversation.** Text.",
                     "  **Record:** 1 of 2 requirements closed, each by a test of its whole acceptance sentence. Still to do (1): H062 "
                     f"([record](docs/research/{closure.PAGE.name}))."]
    waits = {"id": "H062", "state": "owner", "still_open": "A real phone.", "owner_steps": "Scroll on it."}
    head, said = row(waits)
    assert head.startswith("- [ ]") and f"Waits for the owner: [H062]({closure.OWNER_STEP})" in said
    head, said = row({"id": "H062", "state": "excluded", "still_open": "No phones (decision of November 25)."})
    assert head.startswith("- [x]") and "1 ruled out by a recorded decision. 1 upstream changes and pages compared, none left open" in said
    head, said = row({"id": "H062", "state": "closed", "what_holds": "It scrolls.", "test": GOOD["test"]})
    assert head.startswith("- [x]") and "2 of 2 requirements closed" in said
    head, said = row(waits | {"state": "advanced", "what_holds": "It scrolls here.", "test": GOOD["test"]})
    assert head.startswith("- [ ]") and "Still to do (1): H062" in said                # opened again: the tick goes


def test_the_backlog_rows_of_the_families_are_the_ones_the_record_produces():
    text = closure.BACKLOG.read_text(encoding="utf-8")
    assert closure.backlog() == text
    families = {row["backlog"] for row in closure.audit().values()}
    assert len(re.findall(rf"^{re.escape(closure.RECORD_LINE)}", text, re.M)) == len(families) == 26
    assert '<a id="step-hermes-requirements"></a>' in (repo_root / "docs/OWNER_TASKS.md").read_text(encoding="utf-8")
