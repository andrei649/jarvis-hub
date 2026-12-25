"""One command says what GitHub enforces on main, from both places GitHub keeps rules, and changes nothing.

Every test runs the command itself. The answers are what ``gh api -i`` prints; the two of a repository without
approvals were saved from the real one.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import check_repo_controls as controls

RULES = "repos/andrei649/jarvis-hub/rules/branches/main"
PROTECTION = "repos/andrei649/jarvis-hub/branches/main/protection"
ORIGIN = {"ruleset_source_type": "Repository", "ruleset_source": "andrei649/jarvis-hub", "ruleset_id": 17879112}
POLICY_CHECKS = json.loads(controls.POLICY.read_text(encoding="utf-8"))["merge"]["required_check_names"]
MISSING_REASONS = {200: "OK", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 502: "Bad Gateway"}


def answer(status, body):
    text = body if isinstance(body, str) else json.dumps(body)
    return f"HTTP/2.0 {status} {MISSING_REASONS[status]}\nContent-Type: application/json\n\n{text}"


def pull_request(origin=ORIGIN, **changed):
    parameters = {"required_approving_review_count": 0, "dismiss_stale_reviews_on_push": False,
                  "required_reviewers": [], "require_code_owner_review": False, "require_last_push_approval": False,
                  "required_review_thread_resolution": False, "allowed_merge_methods": ["merge", "squash", "rebase"]}
    parameters.update(changed)
    return {"type": "pull_request", "parameters": parameters, **origin}


def checks_rule(*names, origin=ORIGIN):
    return {"type": "required_status_checks", **origin,
            "parameters": {"strict_required_status_checks_policy": False, "do_not_enforce_on_create": False,
                           "required_status_checks": [{"context": name} for name in names]}}


NOT_PROTECTED = answer(404, {"message": "Branch not protected", "status": "404"})
MAY_NOT_READ = answer(404, {"message": "Not Found", "status": "404"})
COMPLETE = [{"type": "deletion", **ORIGIN},
            pull_request(required_approving_review_count=1, dismiss_stale_reviews_on_push=True,
                         require_last_push_approval=True),
            checks_rule(*POLICY_CHECKS)]
OLD_PROTECTION = {
    "url": f"https://api.github.com/{PROTECTION}",
    "required_status_checks": {"strict": True, "contexts": ["hud-v2-build"],
                               "checks": [{"context": "hud-v2-build", "app_id": 15368}]},
    "required_pull_request_reviews": {"dismiss_stale_reviews": True, "require_code_owner_reviews": False,
                                      "require_last_push_approval": False, "required_approving_review_count": 2},
    "required_signatures": {"enabled": False}, "enforce_admins": {"enabled": False},
    "required_linear_history": {"enabled": True}, "allow_force_pushes": {"enabled": False}}


@pytest.fixture
def report(monkeypatch, capsys):
    """Run the command against saved answers; a page of rules past the first is empty unless it is given."""

    def run(rules, protection, code=0):
        pages = rules if isinstance(rules, list) and rules and isinstance(rules[0], str) else [
            rules if isinstance(rules, str) else answer(200, rules)]
        calls = []

        def gh(argv, **_options):
            calls.append(argv)
            if RULES in argv:
                page = next(int(part.split("=")[1]) for part in argv if part.startswith("page="))
                text = pages[page - 1] if page <= len(pages) else answer(200, [])
            else:
                assert PROTECTION in argv
                text = protection if isinstance(protection, str) else answer(200, protection)
            failed = " 200 " not in text.split("\n", 1)[0]
            return subprocess.CompletedProcess(argv, int(failed), text, "gh: refused" if failed else "")

        monkeypatch.setattr(controls.shutil, "which", lambda name: f"/tools/{name}")
        monkeypatch.setattr(controls.subprocess, "run", gh)
        assert controls.main([]) == code
        for argv in calls:  # every call is a read
            assert argv[1:3] == ["api", "-i"]
            assert argv[argv.index("--method") + 1] == "GET"
            assert not {"-X", "--input", "graphql"} & set(argv)
        out = capsys.readouterr().out
        assert "changed nothing" in out
        return out

    return run


def row(text, label):
    """The line of one setting or comparison, without its label."""
    found = [line.split(label, 1)[1].strip() for line in text.splitlines() if line.strip().startswith(label)]
    assert len(found) == 1, (label, text)
    return found[0]


def test_no_rule_in_either_place_is_reported_as_read_and_empty(report):
    out = report([], NOT_PROTECTED)
    assert row(out, "rulesets") == "read, no rule"
    assert row(out, "branch protection") == "read, no rule"
    assert row(out, "approvals required") == "0  [no rule]"
    assert row(out, "old approval dropped after a push") == "no  [no rule]"
    assert row(out, "last push needs someone else's approval") == "no  [no rule]"
    assert row(out, "required checks") == "none  [no rule]"
    assert "unknown" not in out.lower()
    assert row(out, "same: approvals")
    differs = row(out, "differs: checks")
    assert all(name in differs for name in POLICY_CHECKS)


def test_a_rule_that_only_branch_protection_holds_is_found_and_named(report):
    out = report([], OLD_PROTECTION)
    assert row(out, "rulesets") == "read, no rule"
    assert row(out, "approvals required") == "2  [branch protection]"
    assert row(out, "old approval dropped after a push") == "yes  [branch protection]"
    assert row(out, "last push needs someone else's approval") == "no  [branch protection]"
    assert row(out, "required checks") == "1"
    assert row(out, "hud-v2-build").startswith("[branch protection]")
    assert "administrators may merge past it" in out
    assert "required_linear_history" in out and "allow_force_pushes" not in out
    assert "2 approvals" in row(out, "differs: approvals")


def test_a_complete_ruleset_is_reported_with_its_differences_from_the_policy(report):
    out = report(COMPLETE, NOT_PROTECTED)
    assert row(out, "approvals required") == "1  [ruleset 17879112]"
    assert row(out, "old approval dropped after a push") == "yes  [ruleset 17879112]"
    assert row(out, "last push needs someone else's approval") == "yes  [ruleset 17879112]"
    assert row(out, "required checks") == str(len(POLICY_CHECKS))
    for name in POLICY_CHECKS:
        line = row(out, f"{name}  ")
        assert line.startswith("[ruleset 17879112]") and "pull request" in line and "no " not in line
    assert row(out, "same: checks")
    assert "1 approval " in row(out, "differs: approvals")
    assert "last push" in row(out, "differs: approvals")
    assert row(out, "same: merge method")


def test_both_places_are_read_and_the_stricter_value_wins(report):
    second = {**ORIGIN, "ruleset_id": 22}
    out = report([pull_request(), pull_request(second, required_approving_review_count=1)],
                 {**OLD_PROTECTION, "required_status_checks": None})
    assert row(out, "approvals required") == "2  [branch protection]"
    out = report([pull_request(), pull_request(second, required_approving_review_count=3)], OLD_PROTECTION)
    assert row(out, "approvals required") == "3  [ruleset 22]"
    out = report([pull_request()], NOT_PROTECTED)
    assert row(out, "approvals required") == "0  [ruleset 17879112]"


@pytest.mark.parametrize(("name", "says"), [
    ("test (windows-2019)", "no workflow in this checkout"),       # nothing posts it
    ("validate", "no workflow in this checkout"),                  # removed in 2026
    ("Analyze (python)", "no pull request starts it"),             # push to main and weekly only
    ("policy", "may never report it"),                             # a paths filter
    ("test (windows-latest)", "ci-full"),                          # a matrix job behind a label
    ("e2e (chromium)", "cannot tell"),                             # its names are computed when it runs
])
def test_a_required_check_that_a_pull_request_will_not_report_is_called_out(report, name, says):
    out = report([checks_rule(name, "in-sync")], NOT_PROTECTED)
    assert says in row(out, f"{name}  ")
    assert "every pull request" in row(out, "in-sync  ")
    assert name in out.split("differs: checks", 1)[1]


def test_a_check_of_another_app_is_not_judged_by_the_workflows(report):
    rule = checks_rule("Vercel")
    rule["parameters"]["required_status_checks"][0]["integration_id"] = 8329
    assert "another app" in row(report([rule], NOT_PROTECTED), "Vercel  ")


@pytest.mark.parametrize("protection", [
    MAY_NOT_READ,
    answer(403, {"message": "Resource not accessible by integration"}),
    answer(401, {"message": "Requires authentication"}),
    answer(404, {"message": "Branch not found"}),
    answer(502, "<html>Bad gateway</html>"),
    answer(200, "{\"required_pull"),
    answer(200, []),
    answer(200, {}),
    "",
], ids=["may-not-read", "app-may-not-read", "not-signed-in", "no-such-branch", "outage", "cut-off", "list", "empty",
        "silent"])
def test_branch_protection_that_cannot_be_read_is_unknown_and_never_no_rule(report, protection):
    out = report([pull_request()], protection, code=1)
    assert "NOT COMPLETE" in out
    assert row(out, "branch protection").startswith("UNKNOWN")
    for label in ("approvals required", "old approval dropped after a push",
                  "last push needs someone else's approval", "required checks"):
        assert row(out, label).startswith("unknown"), label
        assert "branch protection: unknown" in row(out, label)
    assert row(out, "unknown: approvals") and row(out, "unknown: checks")
    assert "no rule" not in out and "same: approvals" not in out and "same: checks" not in out


def test_the_reader_is_told_who_can_read_it(report):
    out = report([], MAY_NOT_READ, code=1)
    assert "administrator" in row(out, "branch protection") and "Settings" in row(out, "branch protection")


def test_a_strict_rule_is_still_told_when_the_other_place_is_unreadable(report):
    out = report(COMPLETE, MAY_NOT_READ, code=1)
    assert row(out, "approvals required") == "at least 1  [ruleset 17879112; branch protection: unknown]"
    assert row(out, "old approval dropped after a push").startswith("yes")
    assert row(out, "required checks").startswith(f"at least {len(POLICY_CHECKS)}")
    assert row(out, "differs: approvals")
    assert row(out, "unknown: checks")


@pytest.mark.parametrize("rules", [
    answer(403, {"message": "Upgrade to GitHub Pro or make this repository public to enable this feature."}),
    answer(200, {"message": "odd"}),
    answer(200, ["deletion"]),
    answer(200, [{"parameters": {}}]),
], ids=["refused", "object", "strings", "no-type"])
def test_rulesets_that_cannot_be_read_are_unknown_too(report, rules):
    out = report(rules, NOT_PROTECTED, code=1)
    assert row(out, "rulesets").startswith("UNKNOWN")
    assert row(out, "approvals required") == "unknown  [rulesets: unknown]"
    assert row(out, "unknown: merge method")


def test_a_setting_missing_from_a_rule_is_unknown_and_not_off(report):
    rule = pull_request(required_approving_review_count="1")
    del rule["parameters"]["dismiss_stale_reviews_on_push"]
    rule["parameters"]["require_last_push_approval"] = None
    broken = checks_rule("in-sync")
    broken["parameters"]["required_status_checks"].append({"name": "x"})
    out = report([rule, broken], NOT_PROTECTED, code=1)
    assert "NOT COMPLETE" in out
    for label in ("approvals required", "old approval dropped after a push", "last push needs someone else's approval"):
        assert row(out, label) == "unknown  [ruleset 17879112: unknown]"
    assert row(out, "required checks").startswith("at least 1")
    odd = {**OLD_PROTECTION, "required_status_checks": {"contexts": [{"name": "x"}, "in-sync"], "checks": [{"context": []}]}}
    out = report([], odd, code=1)
    assert row(out, "required checks") == "at least 1  [branch protection: unknown]"


def test_a_rule_on_the_second_page_is_read(report):
    page = [{"type": "deletion", **ORIGIN}] * 100
    out = report([answer(200, page), answer(200, [pull_request(required_approving_review_count=1)])], NOT_PROTECTED)
    assert row(out, "approvals required") == "1  [ruleset 17879112]"
    out = report([answer(200, page), answer(502, "oops")], NOT_PROTECTED, code=1)
    assert row(out, "rulesets").startswith("UNKNOWN")


def test_other_ways_to_need_an_approval_count_as_a_difference(report):
    out = report([pull_request(require_code_owner_review=True)], NOT_PROTECTED)
    assert "code owner" in row(out, "differs: approvals")
    out = report([pull_request(required_reviewers=[{"minimum_approvals": 1, "file_patterns": ["*"]}])], NOT_PROTECTED)
    assert "named reviewers" in row(out, "differs: approvals")
    # GitHub turns this one on by itself; it does nothing while no approval is required.
    out = report([pull_request(require_extra_approval_for_unattributed_changes=True)], NOT_PROTECTED)
    assert row(out, "same: approvals")
    assert "require_extra_approval_for_unattributed_changes" in out
    # A setting newer than this command is shown, and nothing is promised about it.
    out = report([pull_request(require_two_keys=True)], NOT_PROTECTED, code=1)
    assert "require_two_keys" in row(out, "unknown: approvals")


def test_a_kind_of_rule_newer_than_this_command_is_unknown_and_never_safe(report):
    out = report([{"type": "two_person_review", "parameters": {"approvals": 2}, **ORIGIN}], NOT_PROTECTED, code=1)
    assert "two_person_review" in row(out, "unknown: approvals") and "same: approvals" not in out
    newer = {**OLD_PROTECTION, "required_pull_request_reviews": None, "two_person_review": {"enabled": True}}
    out = report([], newer, code=1)
    assert "two_person_review" in row(out, "unknown: approvals") and "same: approvals" not in out
    # The kinds that GitHub documents and that ask for nobody's approval stay an answer.
    out = report([{"type": kind, **ORIGIN} for kind in ("update", "non_fast_forward", "merge_queue")],
                 {**newer, "two_person_review": {"enabled": False}, "enabled": True, "lock_branch": {"enabled": True}})
    assert row(out, "same: approvals") and "lock_branch" in out


def test_a_rule_that_waits_for_a_scan_is_a_difference_though_it_names_no_check(report):
    for kind in ("code_scanning", "license_compliance_scanning"):
        out = report([checks_rule(*POLICY_CHECKS), {"type": kind, "parameters": {}, **ORIGIN}], NOT_PROTECTED)
        assert kind in row(out, "differs: checks") and "same: checks" not in out


def test_a_merge_method_that_the_rules_forbid_is_a_difference(report):
    assert "rebase" in row(report([pull_request(allowed_merge_methods=["rebase"])], NOT_PROTECTED),
                           "differs: merge method")


def test_the_comparison_follows_the_policy_file(report, monkeypatch, tmp_path):
    policy = json.loads(controls.POLICY.read_text(encoding="utf-8"))
    policy["review"]["independent_reviewer_required"] = True
    policy["merge"]["required_check_names"] = ["in-sync"]
    changed = tmp_path / "selfdev-policy.json"
    changed.write_text(json.dumps(policy), encoding="utf-8")
    monkeypatch.setattr(controls, "POLICY", changed)
    out = report([checks_rule("in-sync")], NOT_PROTECTED)
    assert "independent reviewer" in row(out, "differs: approvals")
    assert row(out, "same: checks")
    assert row(report(COMPLETE, NOT_PROTECTED), "same: approvals")

    changed.write_text("{}", encoding="utf-8")
    out = report(COMPLETE, NOT_PROTECTED, code=1)
    assert "selfdev-policy.json" in out and "same:" not in out and "differs:" not in out
    assert row(out, "approvals required") == "1  [ruleset 17879112]"


def test_an_unreadable_workflow_never_becomes_a_check_that_nothing_posts(report, monkeypatch, tmp_path):
    (tmp_path / "ok.yml").write_text("on: pull_request\njobs:\n  lint: {}\n", encoding="utf-8")
    (tmp_path / "bad.yml").write_text("on: [\n", encoding="utf-8")
    monkeypatch.setattr(controls, "WORKFLOWS", tmp_path)
    out = report([checks_rule("lint", "gone")], NOT_PROTECTED)
    assert "every pull request" in row(out, "lint  ")
    assert "cannot tell" in row(out, "gone  ") and "bad.yml" in row(out, "gone  ")


def test_a_check_is_judged_by_when_its_workflow_starts(report, monkeypatch, tmp_path):
    flows = {
        "taken-out": "on: {pull_request: {branches: ['**', '!main']}}\njobs: {taken-out: {}}",
        "covered": "on: {pull_request: {branches: [release, 'ma*']}}\njobs: {covered: {}}",
        "skippable": "on: [pull_request]\njobs: {skippable: {if: github.actor != 'x'}}",
        "labelled": "on: {pull_request: {types: [labeled]}}\njobs: {labelled: {}}",
        "pushed": "on: push\njobs: {pushed: {}}",
        "parts": "on: pull_request\njobs: {parts: {strategy: {matrix: {os: [a, b], n: [1]}}}}",
        "called": "on: pull_request\njobs: {called: {uses: ./x.yml}}",
    }
    for name, text in flows.items():
        (tmp_path / f"{name}.yml").write_text(text, encoding="utf-8")
    monkeypatch.setattr(controls, "WORKFLOWS", tmp_path)
    out = report([checks_rule("taken-out", "covered", "skippable", "labelled", "pushed", "parts (b, 1)",
                              "parts (c, 1)", "called / build")], NOT_PROTECTED)
    for name, says in {"taken-out": "no pull request starts it", "covered": "every pull request reports it",
                       "skippable": "as passed too when it is skipped", "labelled": "may never report it",
                       "pushed": "may never report it", "parts (b, 1)": "every pull request reports it",
                       "parts (c, 1)": "no workflow in this checkout", "called / build": "cannot tell"}.items():
        assert says in row(out, f"{name}  "), name


def test_text_from_github_cannot_move_the_cursor(report):
    out = report([checks_rule("in\x1b[2Jsync\nsame: approvals")], NOT_PROTECTED)
    assert "\x1b" not in out
    assert "differs: approvals" not in out and row(out, "same: approvals")


@pytest.mark.parametrize("failure", ["absent", "slow", "signed-out"])
def test_without_a_working_gh_everything_is_unknown(monkeypatch, capsys, failure):
    def gh(argv, **_options):
        if failure == "slow":
            raise subprocess.TimeoutExpired(argv, 30)
        return subprocess.CompletedProcess(argv, 4, "", "To get started with GitHub CLI, please run:  gh auth login\n")

    monkeypatch.setattr(controls.shutil, "which", lambda name: None if failure == "absent" else f"/tools/{name}")
    monkeypatch.setattr(controls.subprocess, "run", gh)
    assert controls.main([]) == 1
    out = capsys.readouterr().out
    assert row(out, "rulesets").startswith("UNKNOWN") and row(out, "branch protection").startswith("UNKNOWN")
    assert "no rule" not in out and "same:" not in out
    assert {"absent": "not installed", "slow": "30 seconds", "signed-out": "gh auth login"}[failure] in out


@pytest.mark.skipif(os.name == "nt", reason="windows-lane os-posix-api: the stand-in gh is a #! script")
def test_the_command_runs_as_the_runbook_writes_it(tmp_path):
    (tmp_path / "rules").write_bytes(answer(200, COMPLETE).replace("\n", "\r\n").encode())
    (tmp_path / "protection").write_bytes(NOT_PROTECTED.replace("\n", "\r\n").encode())
    gh = tmp_path / "gh"
    gh.write_text(f'#!/bin/sh\necho "$*" >> "{tmp_path}/calls"\n'
                  f'case "$*" in *protection*) cat "{tmp_path}/protection"; exit 1;; *) cat "{tmp_path}/rules";; esac\n',
                  encoding="utf-8")
    gh.chmod(0o755)
    assert shutil.which("gh", path=str(tmp_path))
    done = subprocess.run([sys.executable, "scripts/check_repo_controls.py"], cwd=controls.ROOT, check=False,
                          capture_output=True, timeout=60,
                          env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"})
    out = done.stdout.decode("utf-8")
    assert done.returncode == 0, done.stderr
    assert row(out, "approvals required") == "1  [ruleset 17879112]"
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2 and all("--method GET" in call for call in calls)
    runbook = Path(controls.ROOT / "docs" / "MAINTENANCE_RUNBOOK.md").read_text(encoding="utf-8")
    assert "python scripts/check_repo_controls.py" in runbook
