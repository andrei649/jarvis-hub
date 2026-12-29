"""Tests for scripts/release_gate.py (H23.25 — the one-command RC readiness gate)."""

import importlib.util
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location(
        "release_gate", REPO / "scripts" / "release_gate.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gate = _load()

BACKLOG_OPEN = """
| A1 | ⭐B0 demo | ⬜ **the gate** |
| A2 | 72h soak | ⬜ |
| A7 | Recruit partners | ⬜ |
"""

BACKLOG_DONE = """
| A1 | ⭐B0 demo | ✅ 2026-08-01 |
| A2 | 72h soak | ✅ report attached |
| A7 | Recruit partners | ✅ two partners |
"""


def test_suite_check_pass_fail_and_skip_semantics():
    ok = gate.check_suite(skip=False, runner=lambda args: 0)
    assert (ok["status"], ok["name"]) == ("PASS", "offline-suite")
    assert gate.check_suite(skip=False, runner=lambda args: 3)["status"] == "FAIL"
    skipped = gate.check_suite(skip=True, runner=lambda args: 0)
    assert (skipped["status"], skipped["name"]) == ("WARN", "snapshot-guards")
    assert gate.check_suite(skip=True, runner=lambda args: 1)["status"] == "FAIL"


def test_code_complete_checks_release_tooling_inventory(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "REPO", tmp_path)
    missing = gate.check_code_complete()
    assert missing["tier"] == "code" and missing["status"] == "FAIL"
    for relative in gate.RELEASE_TOOLING:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("present", encoding="utf-8")
    complete = gate.check_code_complete()
    assert complete["status"] == "PASS"
    assert str(len(gate.RELEASE_TOOLING)) in complete["detail"]


def test_skip_tests_runs_the_snapshot_guard_subset():
    seen = []
    gate.check_suite(skip=True, runner=lambda args: seen.append(list(args)) or 0)
    assert seen == [gate.SNAPSHOT_GUARD_TESTS]


def test_fast_gate_includes_readiness_and_lifespan_guards():
    assert {
        "tests/test_capability_readiness_matrix.py",
        "tests/test_h2311_operability.py",
        "tests/test_lifespan_smoke.py",
    } <= set(gate.SNAPSHOT_GUARD_TESTS)


def test_status_sync_check_against_real_repo_is_clean():
    result = gate.check_status_sync()
    assert result["status"] == "PASS", result["detail"]

    baseline_path = REPO / "docs" / "nerva2" / "BASELINE.md"
    disposition_path = REPO / "docs" / "nerva2" / "REUSE_BUILD_RETIRE.md"
    dependencies_path = REPO / "docs" / "nerva2" / "DEPENDENCIES.md"
    hybrid_path = REPO / "docs" / "nerva2" / "HYBRID_COGNITION_BOUNDARY.md"
    risks_path = REPO / "docs" / "nerva2" / "RISKS.md"
    registry_path = REPO / "docs" / "nerva2" / "CONTRACT_REGISTRY.json"
    baseline = baseline_path.read_text(encoding="utf-8")
    disposition = disposition_path.read_text(encoding="utf-8")
    dependencies = dependencies_path.read_text(encoding="utf-8")
    hybrid = hybrid_path.read_text(encoding="utf-8")
    risks = risks_path.read_text(encoding="utf-8")
    registry = json.loads(registry_path.read_text(encoding="utf-8"))

    assert "616f4d3e348675d56f0f600cca2d622b58ded804" in baseline
    assert "does **not** close E0" in baseline
    assert "Remaining E0 work" in baseline
    for state in ("`LIVE`", "`GATED`", "`SEAM`", "`STUB`", "`MIXED`"):
        assert state in baseline
    for decision in ("`REUSE`", "`INTEGRATE`", "`BUILD`", "`REFACTOR`", "`RETIRE`"):
        assert decision in disposition
    for relative in (
        "agents/core/orchestrator.py",
        "agents/core/agent_runtime.py",
        "agents/core/kernel/__init__.py",
        "agents/core/autonomy/observer.py",
        "agents/core/observability/capability_registry.py",
        "agents/core/memory/bitemporal.py",
        "agents/core/cognition/memory.py",
        "agents/core/learning/background_review.py",
        "agents/core/acquisition/runtime.py",
        "agents/core/observability/eval.py",
    ):
        assert (REPO / relative).is_file(), relative

    assert "8b8e64d599262f15334ce547b7adfa3c042a7a78" in risks
    assert "does **not** close E0" in risks
    assert "No risk below is marked `CLOSED`" in risks
    risk_ids = (
        "SEC-01",
        "SEC-02",
        "SEC-03",
        "SEC-04",
        "SEC-05",
        "SEC-06",
        "SEC-07",
        "PRIV-01",
        "PRIV-02",
        "PRIV-03",
        "PRIV-04",
        "DATA-01",
        "DATA-02",
        "DATA-03",
        "DATA-04",
        "MEM-01",
        "MEM-02",
        "MEM-03",
        "AUTO-01",
        "AUTO-02",
        "AUTO-03",
        "AUTO-04",
        "AUTO-05",
        "AUTO-06",
        "RES-01",
        "RES-02",
        "RES-03",
        "RES-04",
        "RES-05",
        "OPS-01",
        "OPS-02",
        "OPS-03",
        "OPS-04",
        "OPS-05",
        "PROD-01",
        "PROD-02",
        "PROD-03",
        "PROD-04",
        "PROD-05",
        "SUP-01",
    )
    for risk_id in risk_ids:
        assert risks.count(f"| `{risk_id}` |") == 1, risk_id
    for invariant in (
        "Ultron is the sole privileged-action authority",
        "Prediction is not consent",
        "Belief is not fact",
        "Simulation is not mutation",
        "Every material completion claim has environment-appropriate verification evidence",
        "Deletion/export covers derived state",
    ):
        assert invariant in risks
    assert "E0.3b must reconcile ORIZONT 27–33" in risks
    for relative in (
        "docs/THREAT_MODEL.md",
        "docs/PRIVACY.md",
        "docs/superpowers/plans/2026-08-02-qa4-ungoverned-counter-park.md",
        "agents/core/kernel/__init__.py",
        "agents/core/autonomy/queue.py",
        "agents/core/autonomy/worker.py",
        "agents/core/security/audit.py",
        "agents/core/autonomy/audit_sink.py",
        "agents/core/data_purge.py",
        "agents/core/memory/bitemporal.py",
        "agents/core/cognition/memory.py",
        "agents/core/learning/background_review.py",
        "agents/core/autonomy/reflection.py",
        "agents/core/acquisition/runtime.py",
        "agents/core/observability/capability_registry.py",
        "agents/core/observability/reality_harness.py",
        "agents/core/observability/eval.py",
    ):
        assert (REPO / relative).is_file(), relative

    assert "a2766a98d16be40389ca587c6677c9e5e5d6e270" in dependencies
    assert "E12 Hybrid Cognition" in dependencies
    assert "No model, agent, preference predictor, simulator, metacognitive controller" in dependencies
    assert "Cortex chooses a route; it cannot authorize" in dependencies
    assert "Simulation never mutates live Atlas" in dependencies
    assert "## 2. Delivery prerequisite DAG — acyclic" in dependencies
    assert "### 2.1 Runtime cognitive feedback graph — cycles expected" in dependencies
    assert "E0 Baseline + E1 Cortex + E2 Atlas + E3 Episodes + E6 Reflection" in dependencies
    assert "E4 Howard, E8 Synapse Skills SDK, E9 Research Lab and E12 Hybrid Cognition" in dependencies
    assert "E12 ──belief / metacognition only────> Cortex / World Model / Research Lab" in dependencies
    assert "E12 advisory outputs ─" not in dependencies
    assert "Cortex, Episodes, Howard, World Model, Experience, E12" in dependencies
    assert "Cortex, Howard, Night Shift, Reflection, World Model, E12" in dependencies
    assert "Episodes, Howard, Synapse, Experience, E12, human review" in dependencies
    assert "E12 has no privileged-action authority" in hybrid
    assert "A probability is never promoted to fact" in hybrid
    assert "Any external effect ──> Ultron / Action Kernel" in hybrid

    assert registry["schema_version"] == 1
    assert registry["program_issue"] == 757
    assert registry["epic_issue"] == 758
    delivery = registry["delivery_dependencies"]
    assert delivery["E5"] == ["E0", "E1", "E2", "E3", "E6"]
    assert delivery["E12"] == ["E0", "E1", "E2", "E3", "E6", "E9"]
    assert {"E4", "E8", "E9", "E12"}.isdisjoint(delivery["E5"])
    known_epics = {"E0", *delivery}
    assert all(set(blockers) <= known_epics for blockers in delivery.values())

    visiting = set()
    visited = set()

    def visit(epic):
        assert epic not in visiting, f"cycle in delivery dependencies at {epic}"
        if epic in visited:
            return
        visiting.add(epic)
        for blocker in delivery.get(epic, []):
            visit(blocker)
        visiting.remove(epic)
        visited.add(epic)

    for epic in delivery:
        visit(epic)

    feedback = registry["runtime_feedback_edges"]
    assert ["E12", "E1"] in feedback
    assert ["E12", "E7"] in feedback
    assert ["E12", "E9"] in feedback
    assert all(edge[0] in known_epics and edge[1] in known_epics for edge in feedback)

    boundaries = registry["epic_boundaries"]
    assert boundaries == [
        {
            "id": "E12",
            "issue": 773,
            "owner": "Hybrid Cognition Lab",
            "status": "discovery",
            "depends_on": ["E0", "E1", "E2", "E3", "E6", "E9"],
            "authority": "advisory_only",
            "can_authorize_actions": False,
            "can_mutate_live_state": False,
            "boundary_path": "docs/nerva2/HYBRID_COGNITION_BOUNDARY.md",
        }
    ]
    contracts = registry["contracts"]
    ids = [contract["id"] for contract in contracts]
    assert len(ids) == len(set(ids))
    assert {
        "nerva.observation.v1",
        "nerva.atlas.snapshot.v1",
        "nerva.capability.v1",
        "nerva.decision.v1",
        "nerva.action.v1",
        "nerva.episode.v1",
        "nerva.lesson.v1",
        "nerva.preference.v1",
        "nerva.work-run.v1",
        "nerva.scenario.v1",
        "nerva.benchmark.v1",
        "nerva.evidence.v1",
    } == set(ids)
    assert [
        contract["id"]
        for contract in contracts
        if contract["authority"] == "privileged_action"
    ] == ["nerva.action.v1"]
    assert {
        "Atlas",
        "Synapse",
        "Cortex",
        "Ultron",
        "Episodes",
        "Reflection",
        "Howard",
        "Night Shift",
        "World Model",
        "Research Lab",
        "Verification Fabric",
    } <= {contract["owner"] for contract in contracts}
    by_id = {contract["id"]: contract for contract in contracts}
    contracts_by_owner = {}
    for contract in contracts:
        contracts_by_owner.setdefault(contract["owner"], []).append(contract)
    epic_owners = {
        "E1": "Cortex",
        "E2": "Atlas",
        "E3": "Episodes",
        "E4": "Howard",
        "E5": "Night Shift",
        "E6": "Reflection",
        "E7": "World Model",
        "E8": "Synapse",
        "E9": "Research Lab",
    }
    for dependent, blockers in delivery.items():
        if dependent == "E11":
            continue
        for blocker in blockers:
            if blocker == "E0":
                continue
            owner = epic_owners[blocker]
            assert any(
                dependent in contract["unblocks"]
                for contract in contracts_by_owner[owner]
            ), f"{blocker} ({owner}) does not expose a contract unblocking {dependent}"
    for contract_id in (
        "nerva.atlas.snapshot.v1",
        "nerva.decision.v1",
        "nerva.episode.v1",
        "nerva.lesson.v1",
        "nerva.benchmark.v1",
        "nerva.evidence.v1",
    ):
        assert "E12" in by_id[contract_id]["unblocks"], contract_id
    for contract in contracts:
        # The checker owns the vocabulary; the one state this gate refuses outright is
        # `accepted` — acceptance is the owner's, and the program may never self-assign it.
        assert contract["status"] in {"proposed", "candidate", "evolves_existing"}, contract["id"]
        assert contract["unblocks"]
        # A `candidate` claim must say what it is claiming and, like every other row,
        # point only at files that exist: a status is earned by shipped code.
        if contract["status"] == "candidate":
            assert contract.get("candidate_note", "").strip(), contract["id"]
        for relative in contract["evidence_paths"]:
            assert (REPO / relative).is_file(), f"{contract['id']}: {relative}"


def test_status_sync_check_runs_the_full_generated_artifact_gate():
    seen = []
    assert gate.check_status_sync(runner=lambda args: seen.append(args) or 0)["status"] == "PASS"
    assert seen == [
        [str(gate.REPO / "scripts" / "status_sync.py"), "--check", "--reuse-test-counts"]
    ]
    failed = gate.check_status_sync(runner=lambda args: 1)
    assert failed["status"] == "FAIL"
    assert "python scripts/status_sync.py --reuse-test-counts" in failed["detail"]


def test_doc_links_real_canon_is_clean_and_broken_is_reported(tmp_path, monkeypatch):
    clean = gate.check_doc_links()
    assert clean["status"] == "PASS", clean["detail"]
    doc = tmp_path / "X.md"
    doc.write_text("see [gone](missing/nowhere.md)", encoding="utf-8")
    monkeypatch.setattr(gate, "REPO", tmp_path)
    broken = gate.check_doc_links(files=["X.md"])
    assert broken["status"] == "FAIL"
    assert "nowhere.md" in broken["detail"]


def test_version_tag_matrix():
    version = gate.read_version()
    assert version
    assert gate.check_version_tag(tag_reader=lambda: "")["status"] == "WARN"
    assert gate.check_version_tag(tag_reader=lambda: f"v{version}")["status"] == "PASS"
    assert gate.check_version_tag(tag_reader=lambda: "v0.0.1")["status"] == "WARN"


@pytest.fixture
def tagged_repo(tmp_path, monkeypatch):
    """A repository at version 1.0.0 that the gate reads; call it to commit and tag."""
    monkeypatch.setattr(gate, "REPO", tmp_path)
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "__init__.py").write_text('__version__ = "1.0.0"\n', encoding="utf-8")

    days = iter(range(1, 28))

    def git(*args):
        # Each step a day later: of two tags on one commit, git prefers the newer one.
        when = f"2026-01-{next(days):02d}T12:00:00Z"
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "tag.gpgSign=false",
             "-c", "commit.gpgSign=false", "-c", "core.hooksPath=", *args],
            cwd=tmp_path, check=True, capture_output=True,
            env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when},
        )

    def commit(*tags):
        git("commit", "-q", "--allow-empty", "-m", "a commit")
        for tag in tags:
            git("tag", "-a", tag, "-m", tag)

    git("init", "-q")
    return commit


def test_a_pilot_tag_does_not_hide_the_version_tag(tagged_repo):
    tagged_repo("v1.0.0")
    tagged_repo("workspace-pilot-1")
    result = gate.check_version_tag()
    assert (result["status"], result["detail"]) == ("PASS", "tag v1.0.0 matches __version__")


def test_a_pilot_tag_on_the_released_commit_does_not_hide_the_version_tag(tagged_repo):
    tagged_repo("v1.0.0", "workspace-pilot-1")
    assert gate.check_version_tag()["detail"] == "tag v1.0.0 matches __version__"


def test_a_pilot_tag_alone_is_not_a_version(tagged_repo):
    tagged_repo("workspace-pilot-1")
    result = gate.check_version_tag()
    assert result["status"] == "WARN"
    assert result["detail"] == "__version__=1.0.0; no version tag (v*)"


def test_owner_rows_never_pass_without_ledger_tick(tmp_path):
    results = gate.check_owner_and_market(
        backlog_text=BACKLOG_OPEN, feedback_db=tmp_path / "absent.db", soak_reports=[]
    )
    by_name = {result["name"]: result for result in results}
    assert by_name["b0-manual-signoff"]["status"] == "FAIL"
    assert by_name["72h-soak"]["status"] == "FAIL"
    assert by_name["design-partners"]["status"] == "FAIL"
    assert by_name["partner-feedback"]["status"] == "FAIL"
    assert all(result["tier"] in ("owner", "market") for result in results)


@pytest.mark.parametrize("status", ["🟡 run 2 is recorded, not ✅ before run 3", "⬜ the owner took the ✅ back"])
def test_a_tick_inside_the_sentence_does_not_sign_a_row(tmp_path, status):
    """ADV-158: a tick anywhere in the cell passed, also in a sentence that says it is not done."""
    rows = gate.check_owner_and_market(
        backlog_text=f"| A1 | ⭐B0 demo | {status} |\n| A7 | Recruit partners | **✅ done** |\n",
        feedback_db=tmp_path / "absent.db", soak_reports=[])
    by_name = {row["name"]: row["status"] for row in rows}
    assert by_name["b0-manual-signoff"] == "FAIL" and by_name["design-partners"] == "PASS"


def test_owner_rows_pass_only_from_ledger_and_soak_needs_evidence(tmp_path):
    results = gate.check_owner_and_market(
        backlog_text=BACKLOG_DONE, feedback_db=tmp_path / "absent.db", soak_reports=[]
    )
    by_name = {result["name"]: result for result in results}
    assert by_name["b0-manual-signoff"]["status"] == "PASS"
    assert by_name["72h-soak"]["status"] == "WARN"
    report = _soak(tmp_path / "2026-08-04-soak-report.md", ended="2026-08-04T00:00:00+00:00")
    assert _soak_row([report])["status"] == "PASS"
    assert _soak_row([report], backlog=BACKLOG_OPEN)["status"] == "FAIL"


def _soak(report, *, ended, **changed):
    """The two files a finished soak leaves: the report, and the verdict beside it."""
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("# Soak report\n", encoding="utf-8")
    record = {"verdict": "PASS", "complete": True, "requested_seconds": 72 * 3600,
              "elapsed_seconds": 72 * 3600 + 2.0, "last_sample": ended, "generated_at": ended, **changed}
    (report.parent / report.name.replace("report.md", "verdict.json")).write_text(
        json.dumps(record), encoding="utf-8")
    return report


def _soak_row(reports, backlog=BACKLOG_DONE):
    rows = gate.check_owner_and_market(
        backlog_text=backlog, feedback_db=REPO / "absent.db", soak_reports=reports)
    return {row["name"]: row for row in rows}["72h-soak"]


@pytest.mark.parametrize(("changed", "status", "said"), [
    ({"verdict": "FAIL"}, "FAIL", "FAIL over 72.0 h"),
    ({"verdict": "INCONCLUSIVE"}, "WARN", "INCONCLUSIVE"),
    ({"verdict": None}, "WARN", "no verdict"),
    ({"requested_seconds": 7200, "elapsed_seconds": 7201}, "WARN", "2.0 h"),
    ({"elapsed_seconds": 71.9 * 3600, "complete": False}, "WARN", "71.9 h"),
    ({"elapsed_seconds": 72 * 3600 - 1}, "WARN", "shorter than 72 h"),     # not rounded up to a pass
    ({"elapsed_seconds": "259200"}, "WARN", "does not say how long"),
    ({"elapsed_seconds": None}, "WARN", "does not say how long"),          # graded before it was recorded
    ({"elapsed_seconds": float("nan")}, "WARN", "does not say how long"),
    ({"complete": "yes"}, "WARN", "it was asked for"),
    ({"requested_seconds": 80 * 3600, "elapsed_seconds": 73 * 3600, "complete": False}, "WARN",
     "73.0 h — shorter than the 80 h it was asked for"),
])
def test_the_soak_row_does_not_pass_without_a_pass_over_72_hours(tmp_path, changed, status, said):
    row = _soak_row([_soak(tmp_path / "2026-12-20-soak-report.md", ended="2026-12-20T00:00:00+00:00", **changed)])
    assert row["status"] == status and said in row["detail"]
    assert "2026-12-20-soak-report.md" in row["detail"]


@pytest.mark.parametrize("beside", [None, "{torn", "[]"])
def test_a_soak_report_without_a_readable_verdict_is_no_pass(tmp_path, beside):
    report = _soak(tmp_path / "2026-12-20-soak-report.md", ended="x")
    verdict = tmp_path / "2026-12-20-soak-verdict.json"
    verdict.unlink() if beside is None else verdict.write_text(beside, encoding="utf-8")
    older = _soak(tmp_path / "2026-12-01-soak-report.md", ended="2026-12-01T00:00:00+00:00")
    for reports in ([report], [older, report]):       # an older pass does not stand in for it
        row = _soak_row(reports)
        assert row["status"] == "WARN" and "2026-12-20-soak-verdict.json" in row["detail"]
    _soak(older, ended="2026-12-01T00:00:00+00:00", verdict="FAIL")
    assert _soak_row([older, report])["status"] == "FAIL"


def test_the_newest_72_hour_soak_decides_and_a_short_try_does_not(tmp_path):
    passed = _soak(tmp_path / "b-soak-report.md", ended="2026-12-10T00:00:00+00:00")
    # Graded again later: it is still the older window.
    older = _soak(tmp_path / "c-soak-report.md", ended="2026-12-01T00:00:00+00:00",
                  verdict="FAIL", generated_at="2026-12-24T00:00:00+00:00")
    short = _soak(tmp_path / "d-soak-report.md", ended="2026-12-20T00:00:00+00:00",
                  requested_seconds=120, elapsed_seconds=121.0, verdict="FAIL")
    assert _soak_row([passed, older, short])["status"] == "PASS"
    ended_early = _soak(tmp_path / "a-soak-report.md", ended="2026-12-21T00:00:00+00:00",
                        elapsed_seconds=36_000.0, complete=False, verdict="FAIL")
    row = _soak_row([ended_early, passed, older, short])
    assert row["status"] == "FAIL" and "a-soak-report.md" in row["detail"]


def test_the_soak_row_reads_what_the_one_command_run_leaves(tmp_path, monkeypatch):
    """Through the grader itself, in the folder that ``soak_report.py --start`` writes to."""
    spec = importlib.util.spec_from_file_location("soak_report_for_gate", REPO / "scripts" / "soak_report.py")
    soak = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(soak)
    monkeypatch.setattr(gate, "REPO", tmp_path)

    def run(name, hours, asked):
        begun = soak.datetime(2026, 12, 20, tzinfo=soak.UTC)
        folder = tmp_path / "soak-out" / name
        folder.mkdir(parents=True)
        samples = folder / f"{name}-soak-samples.jsonl"
        rows = [_healthy_sample((begun + soak.timedelta(minutes=10 * n)).isoformat(), n * 600)
                for n in range(6 * hours + 1)]
        rows[0]["run"] = {"requested_seconds": asked * 3600, "interval_seconds": 600}
        samples.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        soak.main(["--grade", str(samples)])

    assert _soak_row(None)["status"] == "WARN"
    run("one", 2, 2)
    row = _soak_row(None)
    assert row["status"] == "WARN" and "PASS over 2.0 h" in row["detail"]
    run("two", 72, 72)
    row = _soak_row(None)
    assert row["status"] == "PASS" and "PASS over 72.0 h" in row["detail"]
    run("three", 73, 80)
    row = _soak_row(None)
    assert row["status"] == "WARN" and "INCONCLUSIVE" in row["detail"]


def _healthy_sample(at, elapsed):
    ok = {"status": 200, "body": {}}
    return {
        "at": at, "health": {"status": 200, "body": {"uptime_seconds": elapsed}},
        "ready": {"status": 200, "body": {"ready": True}}, "audit": {"status": 200, "body": {"valid": True}},
        "north_star": ok, "kernel": ok, "queue": ok, "resilience": ok, "capabilities": ok,
        "memory": {"rss_bytes": 100_000_000}, "db": {"total_bytes": 1000, "wal_bytes": 10}, "log_errors": {},
        "window": {"elapsed_seconds": elapsed, "took_seconds": 0.1, "asleep_seconds": 0.0, "away_seconds": 0.0},
    }


def test_partner_feedback_counts_real_rows(tmp_path):
    db = tmp_path / "feedback.db"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE feedback (id INTEGER PRIMARY KEY, ts TEXT, kind TEXT,"
            " score INTEGER, message TEXT, session_id TEXT)"
        )
        conn.execute("INSERT INTO feedback (ts, kind, score) VALUES ('t', 'nps', 9)")
    results = gate.check_owner_and_market(
        backlog_text=BACKLOG_OPEN, feedback_db=db, soak_reports=[]
    )
    row = {result["name"]: result for result in results}["partner-feedback"]
    assert row["status"] == "PASS"
    assert "1 feedback record" in row["detail"]


def test_partner_feedback_is_read_where_the_hub_writes_it(tmp_path, monkeypatch):
    from agents.core import feedback_store

    def seen():
        results = gate.check_owner_and_market(backlog_text=BACKLOG_OPEN, soak_reports=[])
        return {result["name"]: result for result in results}["partner-feedback"]

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    assert (seen()["status"], seen()["detail"]) == ("FAIL", "no feedback recorded")
    assert not (tmp_path / "data").exists()          # reading creates nothing

    (tmp_path / "data").mkdir()
    feedback_store.close()
    feedback_store.initialize(str(tmp_path / "data" / "feedback.db"))
    try:
        feedback_store.record("nps", score=9)
        assert (seen()["status"], seen()["detail"][:19]) == ("PASS", "1 feedback record(s"), "with the hub running"
    finally:
        feedback_store.close()
    assert (seen()["status"], seen()["detail"][:19]) == ("PASS", "1 feedback record(s"), "with the hub stopped"


def test_render_orders_tiers_and_exit_verdict():
    results = [
        {"tier": "code", "name": "release-tooling", "status": "PASS", "detail": "present"},
        {"tier": "machine", "name": "offline-suite", "status": "PASS", "detail": "ok"},
        {"tier": "owner", "name": "b0-manual-signoff", "status": "FAIL", "detail": "missing"},
        {"tier": "market", "name": "design-partners", "status": "FAIL", "detail": "missing"},
    ]
    text = gate.render(results)
    assert text.index("code-complete") < text.index("machine-verified")
    assert text.index("machine-verified") < text.index("owner-verified")
    assert text.index("owner-verified") < text.index("market-verified")
    assert "NOT READY" in text and "2 FAIL" in text


def test_lane_a_parser_reads_the_real_backlog():
    rows = gate.lane_a_status((REPO / "BACKLOG.md").read_text(encoding="utf-8"))
    assert {"A1", "A2", "A7"} <= set(rows)


def test_companion_gate_row_runs_the_ci_gate_in_an_ephemeral_store():
    seen = []
    ok = gate.check_companion_gate(runner=lambda args: seen.append(list(args)) or 0)
    assert (ok["tier"], ok["name"], ok["status"]) == ("machine", "companion-eval", "PASS")
    (argv,) = seen
    assert argv[:3] == ["-m", "agents.core.observability.companion_eval", "--ci-gate"]
    assert "--store-root" in argv               # ephemeral — never the repo store
    assert gate.check_companion_gate(runner=lambda args: 1)["status"] == "FAIL"


def test_live_eval_evidence_owner_row_reads_recorded_lanes(tmp_path):
    import time as _time

    empty = gate.check_live_eval_evidence(store_root=tmp_path)
    assert (empty["tier"], empty["status"]) == ("owner", "FAIL")
    assert "--live-gate" in empty["detail"]     # actionable, never auto-passed

    lane = tmp_path / "datasets" / f"{gate.LIVE_EVAL_PREFIX}-owner-model"
    lane.mkdir(parents=True)
    now = _time.time()

    def record(folder=lane, **changed):
        folder.mkdir(exist_ok=True)
        with (folder / "runs.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"run_id": "abc", "ts": now - 3600, "version": 1, "score": 0.8,
                                 "passed": 7, "total": 8, "cases": [], "verdict": "PASS",
                                 "min_score": 0.5, **changed}) + "\n")

    record()
    fresh = gate.check_live_eval_evidence(store_root=tmp_path, now=now)
    assert fresh["status"] == "PASS"
    assert f"{gate.LIVE_EVAL_PREFIX}-owner-model" in fresh["detail"]

    stale = gate.check_live_eval_evidence(
        store_root=tmp_path, now=now + (gate.LIVE_EVAL_STALE_DAYS + 2) * 86400
    )
    assert stale["status"] == "WARN"
    assert "stale" in stale["detail"]

    early = gate.check_live_eval_evidence(store_root=tmp_path, now=now - 5 * 86400)
    assert early["status"] == "WARN" and "in the future" in early["detail"]

    # The last live run decides, whichever model it was for and however high it scored.
    other = tmp_path / "datasets" / f"{gate.LIVE_EVAL_PREFIX}-another-model"
    record(other, ts=now - 60, score=0.99, verdict="FAIL")
    failed = gate.check_live_eval_evidence(store_root=tmp_path, now=now)
    assert failed["status"] == "FAIL" and "failed" in failed["detail"]
    assert "score 0.99" in failed["detail"] and "floor 0.5" in failed["detail"]
    assert gate.check_live_eval_evidence(
        store_root=tmp_path, now=now + (gate.LIVE_EVAL_STALE_DAYS + 2) * 86400)["status"] == "FAIL"
    record(ts=now - 30, verdict=None)                 # recorded before runs carried a verdict
    unknown = gate.check_live_eval_evidence(store_root=tmp_path, now=now)
    assert unknown["status"] == "WARN" and "no verdict" in unknown["detail"]
    record(other, ts=now - 10)
    assert gate.check_live_eval_evidence(store_root=tmp_path, now=now)["status"] == "PASS"


@pytest.mark.parametrize("line", [b"{torn", b"[]", b'{"ts": null, "verdict": "PASS"}',
                                  b'{"ts": NaN, "verdict": "PASS"}', b"\xff\xfe"])
def test_a_live_run_that_cannot_be_read_is_not_a_pass(tmp_path, line):
    lane = tmp_path / "datasets" / f"{gate.LIVE_EVAL_PREFIX}-owner-model"
    lane.mkdir(parents=True)
    good = json.dumps({"ts": 1000.0, "score": 1.0, "verdict": "PASS", "min_score": 0.5}).encode()
    (lane / "runs.jsonl").write_bytes(good + b"\n" + line)
    row = gate.check_live_eval_evidence(store_root=tmp_path, now=1060.0)
    assert row["status"] == "WARN" and "cannot be read" in row["detail"]


def test_the_live_row_looks_where_the_live_gate_writes(tmp_path, monkeypatch):
    from agents.core.observability.datasets import DatasetStore

    for name in ("JARVIS_EVAL_STORE", "JARVIS_HOME", "JARVIS_MEMORY_DIR", "JARVIS_PROFILE"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("JARVIS_USER_HOME", str(tmp_path / "Nerva"))   # the installed app's data folder
    DatasetStore().record_run(f"{gate.LIVE_EVAL_PREFIX}-m", 1, {"score": 1.0}, lambda _: {"verdict": "PASS"})
    assert gate.check_live_eval_evidence()["status"] == "PASS"


def test_the_golden_row_does_not_start_a_live_run_that_nobody_records(monkeypatch):
    """Its store is thrown away, so a live verdict from it would be lost: the owner row has that."""
    monkeypatch.setenv("NERVA_EVAL_LIVE", "1")
    monkeypatch.setenv("JARVIS_EVAL_LIVE", "1")
    monkeypatch.setenv("JARVIS_EVAL_LIVE_MODEL", "")
    assert gate.check_companion_gate()["status"] == "PASS"


@pytest.mark.parametrize("found", [{"NERVA_EVAL_LIVE": "1"}, {"JARVIS_EVAL_LIVE": "1"},
                                   {"NERVA_EVAL_LIVE": "1", "JARVIS_EVAL_LIVE": "yes"}])
def test_the_golden_row_hands_the_eval_one_spelling_of_the_live_switch_and_it_is_off(monkeypatch, found):
    """Both spellings are one variable: a second one with another value is a refused pair."""
    for name in ("NERVA_EVAL_LIVE", "JARVIS_EVAL_LIVE"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    for name, value in found.items():
        monkeypatch.setenv(name, value)
    handed = {}

    def run(argv, **options):
        handed.update(options["env"])
        return gate.subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(gate.subprocess, "run", run)
    assert gate.check_companion_gate()["status"] == "PASS"
    assert {name: value for name, value in handed.items() if name.endswith("_EVAL_LIVE")} == {"JARVIS_EVAL_LIVE": "0"}
    assert handed["PATH"]                             # the rest of the environment is still there


def test_live_eval_evidence_ignores_the_deterministic_lane(tmp_path):
    lane = tmp_path / "datasets" / "companion_v1"
    lane.mkdir(parents=True)
    (lane / "runs.jsonl").write_text(
        json.dumps({"run_id": "abc", "ts": 1.0, "score": 1.0, "cases": []}) + "\n",
        encoding="utf-8",
    )
    result = gate.check_live_eval_evidence(store_root=tmp_path)
    assert result["status"] == "FAIL"           # golden-runner runs are not live evidence
