"""SW-06 — ``nerva trial report`` applies the roadmap's rule per task, clause by clause, and decides nothing.

Each case is a synthetic log written with ``nerva trial record`` itself.
"""
from __future__ import annotations

import io
import json
import re
from types import SimpleNamespace

import pytest

from agents.cli import nerva as cli
from agents.cli.client import HubUnavailable
from agents.cli.nerva import EXIT_OK, EXIT_USAGE, Context, main

D1, D2, D3, D4 = "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-07"


def _no_hub(environ):
    raise HubUnavailable("http://127.0.0.1:9", "refused")


@pytest.fixture(scope="module")
def parser():
    return cli.build_parser()                      # the real one, built once: it takes longer than a command


@pytest.fixture
def nerva(tmp_path, parser, monkeypatch):
    monkeypatch.setattr(cli, "build_parser", lambda: parser)

    def call(*words):
        out, err = io.StringIO(), io.StringIO()
        context = Context(environ={"JARVIS_HOME": str(tmp_path / "home")}, out=out, err=err, inp=io.StringIO(),
                          client_factory=_no_hub)
        return SimpleNamespace(code=main([str(word) for word in words], context=context), out=out.getvalue(),
                               err=err.getvalue())
    return call


def run(day, product="nerva", *, task="T1", result="ok", minutes=10, cost=0, retries=0, interventions=1, lost=0, wrong=0,
        model="same-model", given="synthetic-a", incidents=(), extra=()):
    return ("record", "--day", day, "--task", task, "--product", product, "--result", result, "--minutes", minutes,
            "--retries", retries, "--interventions", interventions, "--lost-context", lost, "--wrong-destination", wrong,
            "--build", f"private-build-{product}", "--used-profile", "private-profile", "--model", model,
            *(["--input", given] if given else []), *(["--cost", cost] if cost is not None else []),
            *(word for name in incidents for word in ("--incident", name)), *extra)


BASE = run(D1, "other")
BACK = ("return-path", "--task", "T1", "--tested", "yes", "--day", D3)
GOOD = [BASE, run(D1), run(D2), run(D3), BACK]


def swap(at, row):
    return [*GOOD[:at], row, *GOOD[at + 1:]]


#: name: (the log, the verdict, the clause that says why and its status, words the owner reads)
LOGS = {
    "everything holds": (GOOD, "holds", None, "the rule holds"),
    "one day failed": (swap(2, run(D2, result="failed")), "fails", ("success every day", "fails"), f"failed on {D2}"),
    "a failure after the three days": ([*GOOD, run(D4, result="failed")], "fails", ("success every day", "fails"), D4),
    "a second run that day was fine": ([*GOOD, run(D2, result="failed")], "fails", ("success every day", "fails"), D2),
    "more interventions": (swap(2, run(D2, interventions=2)), "fails", ("interventions", "fails"), "1.33 per run > 1"),
    "a difference that rounds away": ([run(D1, "other", interventions=1000), run(D1, interventions=1000),
                                       *[run(D2, interventions=1000)] * 4, run(D3, interventions=1001), BACK],
                                      "fails", ("interventions", "fails"), " > "),
    "slower": (swap(3, run(D3, minutes=10.5)), "decide", ("time", "decide"), "10.17 per run > 10"),
    "dearer": (swap(3, run(D3, cost="0.03")), "decide", ("cost", "decide"), "0.01 per run > 0"),
    "cost never noted": (swap(3, run(D3, cost=None)), "decide", ("cost", "decide"), "1 of 4 runs do not say"),
    "context lost more often": (swap(3, run(D3, lost=1)), "decide", ("lost context", "decide"), "per run > 0"),
    "more retries": (swap(3, run(D3, retries=1)), "decide", ("retries", "decide"), "per run > 0"),
    "a day without the task": ([*(row for row in GOOD if row is not GOOD[2]), run(D2, task="T2")], "open",
                               ("all three days recorded", "open"), f"nothing recorded on {D2}"),
    "a missed day made up later": ([*(row for row in GOOD if row is not GOOD[2]), run(D2, task="T2"), run(D4)], "open",
                                   ("all three days recorded", "open"), f"nothing recorded on {D2}"),
    "only two days yet": ([BASE, run(D1), run(D2), BACK], "open", ("all three days recorded", "open"), "2 of 3 trial days"),
    "three runs on one day": ([BASE, run(D1), run(D1), run(D1), BACK], "open", ("all three days recorded", "open"), "1 of 3"),
    "no baseline": (GOOD[1:], "open", ("baseline", "open"), "no run on the other product"),
    "only a baseline": ([BASE], "open", ("success every day", "open"), "no Nerva run yet"),
    "return never tried": (GOOD[:-1], "open", ("return path tested", "open"), "return path tested: no"),
    "return tried again without success": ([*GOOD, ("return-path", "--task", "T1", "--tested", "no", "--day", D4)], "open",
                                           ("return path tested", "open"), f"return path tested: no, {D4}"),
    "another model": (swap(3, run(D3, model="new-model")), "decide", ("same model", "decide"), "mismatch: nerva new-model"),
    "another input": (swap(0, run(D1, "other", given="synthetic-b")), "decide", ("same input", "decide"),
                      "mismatch: nerva synthetic-a; other synthetic-b"),
    "input never noted": (swap(3, run(D3, given=None)), "decide", ("same input", "decide"), "mismatch possible"),
    "something went to the wrong place": (swap(1, run(D1, wrong=1)), "blocked", ("no incident", "blocked"), "wrong destination (#2)"),
    **{f"incident {name}": (swap(1, run(D1, incidents=[name])), "blocked", ("no incident", "blocked"), f"{name} (#2)")
       for name in ("lost-edit", "wrong-profile", "disclosure", "duplicate-effect", "unexplained-delivery")},
    "an incident after the three days": ([*GOOD, run(D4, incidents=["disclosure"])], "blocked", ("no incident", "blocked"), "disclosure"),
    "an incident on the other product": (swap(0, run(D1, "other", incidents=["lost-edit"])), "holds", None, "the rule holds"),
}


@pytest.mark.parametrize("name", LOGS)
def test_each_clause_of_the_rule_gives_its_verdict_and_names_itself(nerva, name):
    log, verdict, why, words = LOGS[name]
    for row in log:
        done = nerva("trial", *row)
        assert done.code == EXIT_OK, done.err
    task = json.loads(nerva("trial", "report", "--json").out)["tasks"][0]
    assert (task["task"], task["verdict"]) == ("T1", verdict)
    off = {clause["clause"]: clause["status"] for clause in task["clauses"] if clause["status"] != "ok"}
    if why:
        assert off[why[0]] == why[1]
        if len(log) >= len(GOOD) - 1 and "baseline" not in off:
            assert list(off) == [why[0]]                                 # one clause off, one clause named
    else:
        assert not off
    text = nerva("trial", "report").out
    assert words in text
    assert "switch" not in text.lower() and "your decision" in text


def test_the_worst_clause_gives_the_verdict_and_the_others_are_still_named(nerva):
    for row in (BASE, run(D1, incidents=["lost-edit"], minutes=99, result="failed"), run(D1, "other", task="T2")):
        nerva("trial", *row)
    text = nerva("trial", "report").out
    first, second = text.split("\nT1: ")[1].split("\nT2: ")
    for clause in ("BLOCKED  no incident", "FAILED   success every day", "open     return path tested", "decide   time"):
        assert clause in first
    assert "open, not enough recorded yet" in second


def test_a_new_trial_leaves_earlier_runs_out_and_says_so(nerva):
    for row in (run("2026-11-02", incidents=["disclosure"]), run("2026-11-03", result="failed"), *GOOD):
        nerva("trial", *row)
    assert "T1: blocked" in nerva("trial", "report").out
    text = nerva("trial", "report", "--from", D1).out
    assert "T1: the rule holds" in text
    assert "Left out: 2 earlier Nerva run(s), 1 of them with an incident" in text


def test_a_withdrawn_incident_no_longer_blocks_but_the_report_says_a_row_is_gone(nerva):
    for row in (*GOOD, run(D3, incidents=["disclosure"]), ("remove", "6")):
        assert nerva("trial", *row).code == EXIT_OK
    text = nerva("trial", "report").out
    assert "T1: the rule holds" in text and "Withdrawn entries, not counted: 1" in text


def test_an_interrupted_run_in_the_comparison_is_named(nerva):
    for row in (run(D1, "other", interventions=3, extra=["--interrupted"]), *GOOD[1:]):
        nerva("trial", *row)
    assert "Interrupted runs, counted like the others: #1\n" in nerva("trial", "report").out
    nerva("trial", "remove", "1")
    assert "Interrupted" not in nerva("trial", "report").out


def test_an_empty_log_is_no_verdict(nerva):
    done = nerva("trial", "report")
    assert done.code == EXIT_OK and done.out.startswith("No trial rows yet")


def test_the_second_file_holds_counts_and_fixed_words_only(nerva, tmp_path):
    for row in (*GOOD[:3], run(D3, minutes=4321.5, cost="98.76", incidents=["disclosure"], interventions=2, extra=["--interrupted"]),
                BACK):
        nerva("trial", *row)
    target = tmp_path / "counts.json"
    assert nerva("trial", "report", "--counts", target).code == EXIT_OK
    text = target.read_text(encoding="ascii")
    for private in ("private", "same-model", "synthetic", "2026", "4321", "98.76", str(tmp_path)):
        assert private not in text, private
    made = json.loads(text)
    task = made["tasks"]["T1"]
    assert (made["trial_days"], task["verdict"], task["nerva"]["runs"], task["nerva"]["ok"], task["other"]["runs"]) == (
        3, "blocked", 3, 3, 1)
    assert (task["nerva"]["interventions"], task["nerva"]["interrupted"], task["nerva"]["incidents"]["disclosure"]) == (4, 1, 1)

    def leaves(value):
        return [leaf for item in value.values() for leaf in leaves(item)] if isinstance(value, dict) else [value]

    assert all(isinstance(leaf, int) or re.fullmatch(r"[a-z-]+", leaf) for leaf in leaves(made))


def test_the_second_file_replaces_only_an_earlier_one_of_its_kind(nerva, tmp_path):
    for row in GOOD[:2]:
        nerva("trial", *row)
    target, notes = tmp_path / "counts.json", tmp_path / "notes.json"
    assert nerva("trial", "report", "--counts", target).code == EXIT_OK
    nerva("trial", *run(D2))
    assert nerva("trial", "report", "--counts", target).code == EXIT_OK
    assert json.loads(target.read_text(encoding="ascii"))["trial_days"] == 2
    notes.write_text('{"mine": 1}', encoding="utf-8")
    refused = nerva("trial", "report", "--counts", notes)
    assert refused.code == EXIT_USAGE and "left alone" in refused.err
    assert notes.read_text(encoding="utf-8") == '{"mine": 1}'
