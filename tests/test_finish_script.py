"""scripts/finish.py: the finish-line queue, its proofs, CI counters and the Windows lane."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("finish_script", ROOT / "scripts" / "finish.py")
finish = importlib.util.module_from_spec(_spec)
sys.modules["finish_script"] = finish
_spec.loader.exec_module(finish)

QUEUE_TEXT = """# Coada

## Itemi

| # | Comportament | Stare |
|---|---|---|
| 1 | Multe AI-uri | așteaptă ownerul |
| 9 | HUD cu CI verde | NEÎNDEPLINIT |

## F01 · prima felie
- item: 9
- stare: in-lucru
- ramura: claude/one
- cai: a.py, tests/test_a.py
- dovada: `python -m pytest tests/test_a.py -q`
- dovada: `python scripts/x.py --check "two words"`
- dovada-ci: `test (ubuntu-latest)`
- rollback: revert
- depinde: -

## F02 · a doua felie
- item: decizie:2026-11-29
- stare: urmeaza
- cai: b.py
- dovada: `python -m pytest tests/test_b.py -q`
- rollback: revert
- depinde: F01

## Alte note

- item: nu aparține niciunei felii
"""

LOG_TEXT = """\
2026-11-28T22:00:00.0000000Z ____________________ test_alpha ____________________
2026-11-28T22:00:00.0000001Z tests\\test_one.py:10: in test_alpha
2026-11-28T22:00:00.0000002Z     value = thing()
2026-11-28T22:00:00.0000003Z E   OverflowError: Python int too large to convert to SQLite INTEGER
2026-11-28T22:00:00.0000004Z _________ ERROR at setup of test_beta __________
2026-11-28T22:00:00.0000005Z tests\\test_two.py:5: in env
2026-11-28T22:00:00.0000006Z E   IndexError: list index out of range
2026-11-28T22:00:00.0000007Z ____________________ test_gamma[a-b] ____________________
2026-11-28T22:00:00.0000008Z tests\\test_one.py:30: in test_gamma
2026-11-28T22:00:00.0000009Z Traceback: OverflowError: Python int too large to convert to SQLite INTEGER
2026-11-28T22:00:00.0000010Z E   KeyError: 'task_id'
2026-11-28T22:00:01.0000000Z =========================== short test summary info ===========================
2026-11-28T22:00:01.0000001Z FAILED tests/test_one.py::test_alpha - OverflowError: Python int too large to convert to SQLite INTEGER
2026-11-28T22:00:01.0000002Z ERROR tests/test_two.py::test_beta - IndexError: list index out of range
2026-11-28T22:00:01.0000003Z FAILED tests/test_one.py::test_gamma[a-b] - KeyError: 'task_id'
2026-11-28T22:00:01.0000004Z FAILED tests/test_three.py::test_delta - AssertionError: assert 1 == 2
2026-11-28T22:00:01.0000005Z FAILED tests/test_four.py::test_no_message
"""

RULES = {"classes": [
    {"id": "sqlite", "slice": "F12", "title": "SQLite", "decision": "defect", "cause": "c", "reason": "r",
     "match": ["too large to convert to SQLite INTEGER"]},
    {"id": "roots", "slice": "F07", "title": "Roots", "decision": "posix", "reason": "r",
     "match": [], "files": ["tests/test_two.py"]},
    {"id": "roots", "match": ["never matches"]},
]}


def test_queue_parses_items_slices_and_only_backticked_proofs():
    items, slices = finish.parse_queue(QUEUE_TEXT)

    assert [(item["id"], item["state"]) for item in items] == [("1", "așteaptă ownerul"), ("9", "NEÎNDEPLINIT")]
    assert [entry["id"] for entry in slices] == ["F01", "F02"]
    assert slices[0]["title"] == "prima felie"
    assert finish.proof_commands(slices[0]) == [
        "python -m pytest tests/test_a.py -q", 'python scripts/x.py --check "two words"']
    assert slices[0]["dovada-ci"] == "`test (ubuntu-latest)`"
    assert finish.dependencies(slices[1]) == ["F01"]
    assert "nota" not in slices[1] and slices[1]["item"] == "decizie:2026-11-29"


@pytest.mark.parametrize("needle, replacement, complaint", [
    ("- item: 9\n", "", "missing 'item'"),
    ("- item: 9\n", "- item: hermes\n", "is not 1-9"),
    ("- item: 9\n", "- item: 12\n", "is not 1-9"),
    ("- stare: in-lucru\n", "- stare: aproape\n", "stare 'aproape'"),
    ("- rollback: revert\n- depinde: -\n\n## F02", "- depinde: -\n\n## F02", "missing 'rollback'"),
    ("- dovada: `python -m pytest tests/test_b.py -q`\n", "- dovada: rulează testele\n", "no `backticked` proof"),
    ("- depinde: F01", "- depinde: F09", "unknown slice F09"),
    ("## F02 · a doua", "## F01 · a doua", "duplicate slice id"),
])
def test_a_slice_without_item_proof_or_rollback_is_refused(needle, replacement, complaint):
    assert needle in QUEUE_TEXT
    with pytest.raises(finish.FinishError, match=complaint):
        finish.parse_queue(QUEUE_TEXT.replace(needle, replacement, 1))


def test_the_repository_queue_is_valid_and_every_lane_class_has_a_slice():
    items, slices = finish.load_queue()
    ids = {entry["id"] for entry in slices}
    rules = json.loads(finish.LANE_RULES.read_text(encoding="utf-8"))["classes"]

    assert [item["id"] for item in items] == [str(n) for n in range(1, 10)]
    assert {rule["slice"] for rule in rules} <= ids
    assert {rule["decision"] for rule in rules} <= set(finish.DECISIONS)
    assert all(rule.get("reason") and rule.get("title") for rule in rules)
    for rule in rules:
        assert f"`{rule['id']}`" in finish.LANE_DOC.read_text(encoding="utf-8")


def test_prove_runs_exactly_the_slice_commands_and_reports_failure(monkeypatch, tmp_path, capsys):
    queue = tmp_path / "QUEUE.md"
    queue.write_text(QUEUE_TEXT, encoding="utf-8")
    monkeypatch.setattr(finish, "QUEUE", queue)
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs["cwd"]))
        return type("Done", (), {"returncode": 1 if "x.py" in argv[1] else 0})()

    monkeypatch.setattr(finish.subprocess, "run", fake_run)

    assert finish.main(["prove", "f01"]) == 1
    assert calls == [
        ([sys.executable, "-m", "pytest", "tests/test_a.py", "-q"], finish.ROOT),
        ([sys.executable, "scripts/x.py", "--check", "two words"], finish.ROOT),
    ]
    calls.clear()
    assert finish.main(["prove", "F02"]) == 0 and len(calls) == 1
    calls.clear()
    assert finish.main(["prove", "F01", "--dry-run"]) == 0 and calls == []
    assert finish.main(["prove", "F77"]) == 2
    assert "no slice F77" in capsys.readouterr().err


def test_status_prints_queue_and_fails_while_main_is_red(monkeypatch, tmp_path, capsys):
    queue = tmp_path / "QUEUE.md"
    queue.write_text(QUEUE_TEXT, encoding="utf-8")
    monkeypatch.setattr(finish, "QUEUE", queue)
    monkeypatch.setattr(finish, "ci_state", lambda: [
        {"workflow": "ci.yml", "conclusion": "failure", "sha": "947ce335", "created": "t",
         "failed_jobs": ["test (windows-latest)"]},
        {"workflow": "e2e.yml", "conclusion": "success", "sha": "947ce335", "created": "t", "failed_jobs": []},
    ])

    assert finish.main(["status"]) == 1
    out = capsys.readouterr().out
    assert "F01  in-lucru" in out and "picate: test (windows-latest)" in out and "main este ROȘU" in out

    monkeypatch.setattr(finish, "ci_state", lambda: [
        {"workflow": "ci.yml", "conclusion": "success", "failed_jobs": []}])
    assert finish.main(["status"]) == 0
    assert "main este VERDE" in capsys.readouterr().out
    assert finish.main(["status", "--offline"]) == 0
    assert "CI pe main" not in capsys.readouterr().out


def test_ci_state_names_the_failed_jobs_of_the_latest_push_run():
    asked = []

    def run(args):
        asked.append(args)
        if args[:2] == ["run", "list"]:
            workflow = args[args.index("--workflow") + 1]
            if workflow == "e2e.yml":
                return "[]"
            return json.dumps([{"databaseId": 7, "conclusion": "failure",
                                "headSha": "947ce3358aaaa", "createdAt": "2026-11-28T21:38:13Z"}])
        return json.dumps({"jobs": [{"name": "test (ubuntu-latest)", "conclusion": "success"},
                                    {"name": "test (windows-latest)", "conclusion": "failure"},
                                    {"name": "frontend", "conclusion": "skipped"}]})

    states = finish.ci_state(run)

    assert states[0] == {"workflow": "ci.yml", "run": 7, "conclusion": "failure", "sha": "947ce335",
                         "created": "2026-11-28T21:38:13Z", "failed_jobs": ["test (windows-latest)"]}
    assert states[1] == {"workflow": "e2e.yml", "conclusion": "none", "failed_jobs": []}
    assert all("--branch" in call and "main" in call for call in asked if call[:2] == ["run", "list"])


def test_counters_take_the_last_measured_count_and_touch_only_tests_backend(monkeypatch, tmp_path, capsys):
    status = tmp_path / "project-status.json"
    original = '{\n  "routes": 941,\n  "backend": 1,\n  "tests": {\n    "backend": 37356,\n    "frontend": 5037\n  }\n}\n'
    status.write_bytes(original.encode("utf-8"))
    log = tmp_path / "ubuntu.log"
    log.write_text("x backend test count: 11 (tracked 11)\ny backend test count: 37370 (tracked 37356)\n",
                   encoding="utf-8")
    monkeypatch.setattr(finish, "STATUS_JSON", status)
    synced = []
    monkeypatch.setattr(finish.subprocess, "run",
                        lambda argv, **kw: synced.append(argv) or type("Done", (), {"returncode": 0})())

    assert finish.main(["counters", "--log", str(log), "--check"]) == 1
    assert status.read_bytes() == original.encode("utf-8") and synced == []

    assert finish.main(["counters", "--log", str(log)]) == 0
    assert status.read_bytes() == original.replace("37356", "37370").encode("utf-8")
    assert synced == [[sys.executable, str(finish.ROOT / "scripts" / "status_sync.py"), "--reuse-test-counts"]]

    assert finish.main(["counters", "--log", str(log), "--check"]) == 0
    assert "already agrees" in capsys.readouterr().out
    log.write_text("no count here\n", encoding="utf-8")
    assert finish.main(["counters", "--log", str(log)]) == 2


def test_lane_classifies_by_traceback_then_by_file_and_keeps_the_rest_visible():
    rows, sections = finish.parse_job_log(LOG_TEXT)
    assert len(rows) == 5 and rows[4] == ("FAILED", "tests/test_four.py", "test_no_message", "")
    assert set(sections) == {"test_alpha", "test_beta", "test_gamma[a-b]"}

    result = finish.classify(rows, sections, RULES["classes"])

    assert {rid: bucket["tests"] for rid, bucket in result.items()} == {"sqlite": 2, "roots": 1, "coada-lunga": 2}
    assert dict(result["sqlite"]["files"]) == {"tests/test_one.py": 2}
    assert sum(result["sqlite"]["by_file"].values()) == 0
    assert dict(result["roots"]["by_file"]) == {"tests/test_two.py": 1}

    excluding = [dict(RULES["classes"][0], not_tests=["tests/test_one.py::test_alpha"], mark="some_mark",
                      marked=1, mark_reason="why", mark_proof="proof"), *RULES["classes"][1:]]
    narrowed = finish.classify(rows, sections, excluding)
    assert narrowed["sqlite"]["tests"] == 1 and narrowed["coada-lunga"]["tests"] == 3
    narrowed_text = finish.render_lane(narrowed, {"classes": excluding}, "jurnal de test")
    assert "## Marcaje POSIX în vigoare" in narrowed_text
    assert "| `some_mark` | `sqlite` | 1 | why | proof |" in narrowed_text
    without_roots = finish.render_lane({k: v for k, v in result.items() if k != "roots"}, RULES, "jurnal de test")
    assert "## Clase fără eșecuri în această rulare" in without_roots and "- `roots` (" in without_roots
    assert "## Clase fără eșecuri în această rulare" not in narrowed_text

    text = finish.render_lane(result, RULES, "jurnal de test")
    assert "Marcaje POSIX" not in text
    assert "**5 eșecuri în 4 fișiere, 3 clase.**" in text
    assert "| [`sqlite`](#sqlite) | 2 | 1 | 0 | defect real de produs | F12 |" in text
    assert "| [`roots`](#roots) | 1 | 1 | 1 | test legitim doar pe POSIX (marcat explicit, cu motiv) | F07 |" in text
    assert text.index("## roots") < text.index("## coada-lunga")
    assert "`test_three.py` (1)" in text and "netriat" in text


def test_lane_command_writes_the_document_and_refuses_a_green_log(monkeypatch, tmp_path, capsys):
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps(RULES), encoding="utf-8")
    doc = tmp_path / "windows-lane.md"
    log = tmp_path / "win.log"
    log.write_text(LOG_TEXT, encoding="utf-8")
    monkeypatch.setattr(finish, "LANE_RULES", rules)
    monkeypatch.setattr(finish, "LANE_DOC", doc)
    monkeypatch.setattr(finish, "ROOT", tmp_path)

    assert finish.main(["lane", "--log", str(log)]) == 0
    assert not doc.exists() and "    5  total" in capsys.readouterr().out
    assert finish.main(["lane", "--log", str(log), "--write", "--source", "rularea 1"]) == 0
    assert "Sursa: rularea 1." in doc.read_text(encoding="utf-8")

    log.write_text("===== 10 passed in 1s =====\n", encoding="utf-8")
    assert finish.main(["lane", "--log", str(log)]) == 2
    assert "no pytest failure summary" in capsys.readouterr().err


def test_tests_for_reads_the_code_graph_and_names_what_it_cannot_answer():
    modules = {"agents/core/video.py": {"tst": ["tests/test_video.py", "tests/test_video_windows.py"]},
               "agents/core/quiet.py": {}}

    tests, unknown = finish.tests_for(
        ["agents/core/video.py", "agents\\core\\quiet.py", "agents/core/brand_new.py", "tests/test_other.py",
         "tests/helpers.py", "docs/finish/QUEUE.md"], modules)

    assert tests == ["tests/test_other.py", "tests/test_video.py", "tests/test_video_windows.py"]
    assert unknown == ["agents/core/brand_new.py"]


def test_tests_for_prints_one_pytest_command_for_named_paths(monkeypatch, tmp_path, capsys):
    graph = tmp_path / "ai_graph.json"
    graph.write_text(json.dumps({"modules": {"scripts/finish.py": {"tst": ["tests/test_finish_script.py",
                                                                           "tests/test_gone.py"]}}}), encoding="utf-8")
    monkeypatch.setattr(finish, "GRAPH", graph)

    assert finish.main(["tests-for", "scripts/finish.py"]) == 0

    out = capsys.readouterr()
    assert out.out.strip() == "python -m pytest tests/test_finish_script.py -q -p no:cacheprovider"
    assert "direct importers only" in out.err


def test_job_logs_retry_with_allow_escape_sequences_and_parse_ansi_crlf(monkeypatch, tmp_path, capsys):
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps(RULES), encoding="utf-8")
    monkeypatch.setattr(finish, "LANE_RULES", rules)
    calls = []
    ansi_log = (
        "2026-12-04T23:42:02.9292896Z ____________________ test_alpha ____________________\r\n"
        "2026-12-04T23:42:02.9295470Z \x1b[32mINFO\x1b[0m overflow: Python int too large to convert to SQLite INTEGER\r\n"
        "2026-12-04T23:42:03.7739130Z =========================== short test summary info ===========================\r\n"
        "2026-12-04T23:42:03.7740106Z FAILED tests/test_one.py::test_alpha - AssertionError: \x1b[31mboom\x1b[0m\r\n"
    )

    def fake_gh(args):
        calls.append(args)
        if args == ["api", "repos/andrei649/jarvis-hub/actions/jobs/99/logs"]:
            raise finish.FinishError(
                "gh api repos/andrei649/jarvis-hub/actions/jobs/99/logs failed: "
                "the response contains terminal escape sequences; pass --allow-escape-sequences to output it anyway"
            )
        if args == ["api", "--allow-escape-sequences", "repos/andrei649/jarvis-hub/actions/jobs/99/logs"]:
            return ansi_log
        raise AssertionError(f"unexpected gh call: {args}")

    monkeypatch.setattr(finish, "gh", fake_gh)

    assert finish.main(["lane", "--job", "99"]) == 0
    assert calls == [
        ["api", "repos/andrei649/jarvis-hub/actions/jobs/99/logs"],
        ["api", "--allow-escape-sequences", "repos/andrei649/jarvis-hub/actions/jobs/99/logs"],
    ]
    out = capsys.readouterr().out
    assert "    1    1 fișiere  sqlite" in out

