"""GAP-9 — the reality-evidence ledger (durable transcript, never authority).

Pins the two halves of the design: runs persist as bounded, append-only
`nerva.reality.run.v1` records (a red run included), AND the V3 constraint
survives — nothing reads the ledger back into the registry, so a persisted
green run cannot resurrect VERIFIED across a boot.
"""

import contextlib
import json
import os
import subprocess
import sys

import pytest

from agents.core.observability import capability_registry
from agents.core.observability.reality_evidence import (
    _RING_LIMIT,
    SCHEMA,
    RealityEvidenceLedger,
    explain_verdict,
    main,
)
from agents.core.observability.reality_harness import run_reality
from agents.core.observability.reality_types import RealityCase
from tests.fake_local_model import closed_local_url, fake_local_model


@pytest.fixture(autouse=True)
def _clean_registry():
    capability_registry.clear_verifications()
    yield
    capability_registry.clear_verifications()


def _case(name="rail", *, passed=True, capability_id="action:echo"):
    async def probe():
        return passed

    return RealityCase(
        capability_id=capability_id,
        name=name,
        contract="the echo rail echoes",
        probe=probe,
    )


async def _run(cases):
    return await run_reality(cases)


def _verdict_message(record):
    """Newline-joined, NOT the raw list.

    A bare `assert rc == 0` reports only "assert 1 == 0" and discards which case
    broke the verdict. But passing the list itself is barely better: pytest
    renders it through `saferepr`, which truncates in the middle — measured, the
    `[UNEXCUSED]` row is elided when it is not last, i.e. exactly the line the
    message exists to carry. Joining on newlines renders every row.
    """
    return "\n" + "\n".join(explain_verdict(record)["lines"])


def _row(cid, *, passed, live=False, name=None, skipped=False):
    return {"capability_id": cid, "name": name or f"{cid} probe",
            "passed": passed, "skipped": skipped, "live": live}


def test_explain_verdict_names_the_unexcused_case_and_nothing_else():
    """A red run used to print only the arithmetic — "131/136 passed, 1 expected
    seam failures, 3 owner-live cases not exercised" — and exit 1. The one fact
    a reader needs, *which* case broke the verdict, was in the JSON artifact and
    nowhere in the log, so a flake here cost #1017 a full investigation.

    The two excusals are per-CASE, but the record stores them as capability-id
    lists, and an id is shared by a capability's offline and owner-live rows.
    So the owner-live excusal only applies to a row that is itself `live`:
    an offline sibling failing under the same id is a regression, not an
    excusal — the same distinction the run-verdict test below pins.
    """
    record = {
        "cases": [
            _row("action:echo", passed=True),
            _row("skill:Weather Intel", passed=False),                 # expected seam
            _row("action:house.control", passed=False, live=True),     # owner-live, off-box
            _row("action:house.control", passed=False, live=False),    # its OFFLINE sibling: real
            _row("component:camera_source", passed=False, skipped=True),
            _row("component:orchestrator", passed=False, name="the regression"),
        ],
        "expected_seam_failures": ["skill:Weather Intel"],
        "owner_live_not_exercised": ["action:house.control"],
    }
    unexcused = explain_verdict(record)["unexcused"]
    ids = [c["capability_id"] for c in unexcused]

    assert "component:orchestrator" in ids
    # the offline sibling must NOT be excused by its owner-live twin's id
    assert ids.count("action:house.control") == 1
    # …and the genuinely excused / passing / skipped rows must not appear
    assert "skill:Weather Intel" not in ids
    assert "action:echo" not in ids
    assert "component:camera_source" not in ids
    assert len(ids) == 2

    lines = explain_verdict(record)["lines"]
    blob = "\n".join(lines)
    assert "component:orchestrator" in blob and "the regression" in blob
    assert "skill:Weather Intel" in blob, "every failing row is listed, tagged"
    assert "expected-seam" in blob and "owner-live" in blob and "UNEXCUSED" in blob


def test_explain_verdict_is_quiet_when_every_failure_is_excused():
    record = {
        "cases": [_row("action:echo", passed=True),
                  _row("skill:Weather Intel", passed=False)],
        "expected_seam_failures": ["skill:Weather Intel"],
        "owner_live_not_exercised": [],
    }
    assert explain_verdict(record)["unexcused"] == []


@pytest.mark.asyncio
async def test_run_is_recorded_with_schema_join_and_honesty_fields(tmp_path):
    cases = [_case()]
    run = await _run(cases)
    ledger = RealityEvidenceLedger(tmp_path)
    record = ledger.record_run(run, cases, revision="abc123", lane="scheduled")
    assert record["schema"] == SCHEMA
    assert record["totals"] == {
            "passed": 1, "total": 1, "skipped": 0, "cases": 1, "expected_seam_failures": 0,
            "owner_live_not_exercised": 0,
        }
    # The artifact says what it is: a transcript, never authority.
    assert record["promotion_scope"] == "in_process_only"
    assert record["durable_promotion"] is False
    row = record["cases"][0]
    # ref joins the artifact to CapabilityRecord.verification.
    assert row["ref"] == cases[0].ref
    assert row["contract"] == "the echo rail echoes"
    stored = ledger.runs()
    assert len(stored) == 1
    assert stored[0]["schema"] == SCHEMA


@pytest.mark.asyncio
async def test_a_red_run_is_evidence_too(tmp_path):
    cases = [_case(passed=False)]
    run = await _run(cases)
    record = RealityEvidenceLedger(tmp_path).record_run(run, cases)
    assert record["totals"]["passed"] == 0
    assert record["promoted_in_process"] == []
    assert record["cases"][0]["passed"] is False


@pytest.mark.asyncio
async def test_ring_cap_keeps_only_the_latest_runs(tmp_path):
    cases = [_case()]
    run = await _run(cases)
    ledger = RealityEvidenceLedger(tmp_path)
    for i in range(_RING_LIMIT + 5):
        ledger.record_run(run, cases, runner_id=f"runner-{i}")
    stored = ledger.runs()
    assert len(stored) == _RING_LIMIT
    assert stored[-1]["runner_id"] == f"runner-{_RING_LIMIT + 4}"
    assert stored[0]["runner_id"] == "runner-5"


@pytest.mark.asyncio
async def test_unbounded_probe_metadata_is_bounded_and_events_dropped(tmp_path):
    async def probe():
        return {
            "passed": True,
            "metadata": {
                "events": ["raw"] * 10_000,  # the operator ledger shape: dropped
                "counters": {"actions": 3},
                "huge": "x" * 100_000,
            },
        }

    case = RealityCase(
        capability_id="action:echo", name="rail", contract="c", probe=probe
    )
    run = await _run([case])
    record = RealityEvidenceLedger(tmp_path).record_run(run, [case])
    metadata = record["cases"][0]["metadata"]
    assert "events" not in metadata
    assert metadata["counters"] == {"actions": 3}
    assert len(metadata["huge"]) <= 300


@pytest.mark.asyncio
async def test_torn_ledger_line_never_poisons_history(tmp_path):
    cases = [_case()]
    ledger = RealityEvidenceLedger(tmp_path)
    ledger.record_run(await _run(cases), cases)
    with ledger.path.open("a", encoding="utf-8") as handle:
        handle.write('{"torn": \n')
    ledger.record_run(await _run(cases), cases)
    assert len(ledger.runs()) == 2


@pytest.mark.asyncio
async def test_persisted_green_run_cannot_resurrect_verified(tmp_path):
    # The V3 no-durable-promotion pin: a green run on disk, then a fresh boot
    # (clear_verifications simulates it) — the registry must NOT see VERIFIED,
    # and the ledger must not be consulted by the registry at all.
    cases = [_case()]
    run = await _run(cases)  # promotes in-process
    RealityEvidenceLedger(tmp_path).record_run(run, cases)
    capability_registry.clear_verifications()  # the boot
    assert capability_registry._VERIFICATIONS == {}
    # No production module CONSUMES the ledger: nothing imports
    # reality_evidence and nothing constructs its ledger class, so the
    # registry cannot be fed from disk even by accident.
    #
    # The grep matches import statements and the ledger class name rather than
    # the bare substring: a module may legitimately *name* this lane as the
    # provenance of a measurement it was handed (evidence_receipt.py labels an
    # EvidenceValue "reality_evidence.totals"), and a label in a string cannot
    # promote anything. An import or a ledger construction can, so those stay
    # forbidden — which is the invariant this test exists to pin.
    import re
    import subprocess  # noqa: S404 - test-only source grep, fixed argv

    grep = subprocess.run(  # noqa: S603,S607
        ["grep", "-rn", "-E", r"(^|\s)(import|from)\s+\S*reality_evidence|RealityEvidenceLedger", "agents/"],
        capture_output=True,
        text=True,
        check=False,
    )
    readers = [
        line
        for line in grep.stdout.splitlines()
        if not re.match(r"^agents/core/observability/reality_evidence\.py:", line)
        and ".pyc" not in line.split(":", 1)[0]
    ]
    assert readers == []


def test_workflow_uploads_evidence_on_always_with_bounded_retention():
    from pathlib import Path

    text = Path(".github/workflows/reality.yml").read_text(encoding="utf-8")
    assert "reality_evidence" in text
    assert text.count("if: ${{ always() }}") >= 2
    assert "retention-days: 14" in text
    # The evidence step must not weaken the lane: no continue-on-error.
    assert "continue-on-error" not in text


def test_ledger_lives_directly_under_its_root(tmp_path):
    ledger = RealityEvidenceLedger(tmp_path / "nested")
    assert ledger.path.parent == (tmp_path / "nested")
    assert ledger.path.name == "runs.jsonl"


# ── the scheduled lane's actual entry point (red 4 nights: #980 called a
#    non-existent ``agents.core.skills.discover``) ──────────────────────────
@pytest.mark.asyncio
async def test_run_and_record_boots_the_orchestrator_and_discovers_skills(tmp_path, monkeypatch):
    """Exercise ``_run_and_record`` in-process, offline, exactly as
    ``python -m agents.core.observability.reality_evidence --lane scheduled``
    does: it must return a record (not raise) and the skills-discovery path
    must have produced the derived ``skill:*`` cases."""
    import argparse

    from agents.core.observability.reality_evidence import _run_and_record

    home = tmp_path / "home"
    monkeypatch.setenv("JARVIS_HOME", str(home))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(home / "keys"))
    store_root = tmp_path / "evidence"
    args = argparse.Namespace(
        store_root=str(store_root),
        revision="deadbeef",
        runner_id="pytest",
        lane="scheduled",
    )
    record = await _run_and_record(args)

    assert record["schema"] == SCHEMA
    assert record["lane"] == "scheduled"
    assert record["revision"] == "deadbeef"
    assert record["totals"]["cases"] == len(record["cases"]) > 0
    skill_cases = [c for c in record["cases"] if str(c["capability_id"]).startswith("skill:")]
    assert skill_cases, "skills discovery ran, so skill:* cases must exist"
    # The person who runs the harness reads a passing proactive-pack row with its numbers.
    proactive = [c for c in record["cases"] if c["metadata"].get("pack") == "proactive"]
    assert [(c["capability_id"], c["passed"]) for c in proactive] == [("plugin:digest", True)]
    assert proactive[0]["metadata"]["night_shift"]["done"] == 1
    assert proactive[0]["metadata"]["proposal_funnel"]["accepted"] == 1
    # The ledger landed under the requested root, not the data root.
    ledger = RealityEvidenceLedger(store_root)
    assert ledger.path.exists()
    assert len(ledger.runs()) == 1


def test_run_and_record_uses_the_loader_discover_not_a_package_attribute():
    """Pin the fix shape: discovery is ``SkillLoader.discover`` on the
    orchestrator — the ``agents.core.skills`` package exposes no ``discover``."""
    import inspect

    from agents.core import skills as skills_pkg
    from agents.core.observability import reality_evidence

    assert not hasattr(skills_pkg, "discover")
    source = inspect.getsource(reality_evidence._run_and_record)
    assert "orch.skills.discover()" in source
    assert "skill_registry.discover()" not in source


def test_main_exits_zero_offline_when_only_seam_capabilities_fail(tmp_path, monkeypatch):
    """The scheduled lane's exit verdict mirrors the pytest contract: a SEAM capability
    (registered, no runtime behind it) is expected to fail its probe and must not turn the
    nightly red — anything else failing still exits 1 (CTO decision D3, 2026-09-02)."""
    from agents.core.observability.reality_evidence import main

    home = tmp_path / "home"
    monkeypatch.setenv("JARVIS_HOME", str(home))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(home / "keys"))
    out = tmp_path / "latest-run.json"
    rc = main(["--store-root", str(tmp_path), "--json-out", str(out), "--lane", "local"])
    record = json.loads(out.read_text(encoding="utf-8"))
    totals = record["totals"]
    failing = {case["capability_id"] for case in record["cases"] if not case["passed"] and not case["skipped"]}
    assert rc == 0, _verdict_message(record)
    assert totals["passed"] + totals["expected_seam_failures"] >= totals["total"]
    assert set(record["expected_seam_failures"]) | set(record["owner_live_not_exercised"]) == failing


def test_main_exits_zero_in_live_mode_when_owner_hardware_is_absent(tmp_path, monkeypatch):
    """The scheduled lane runs with JARVIS_REALITY_HARNESS=1 on a GitHub runner: the
    owner-live cases report their opt-in as missing and must count as
    'not exercised on this host', never as a red nightly (2026-09-03 run 70)."""
    from agents.core.observability.reality_evidence import main

    home = tmp_path / "home"
    monkeypatch.setenv("JARVIS_HOME", str(home))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(home / "keys"))
    monkeypatch.setenv("JARVIS_REALITY_HARNESS", "1")
    out = tmp_path / "latest-run.json"
    rc = main(["--store-root", str(tmp_path), "--json-out", str(out), "--lane", "scheduled"])
    record = json.loads(out.read_text(encoding="utf-8"))
    totals = record["totals"]
    failing = {c["capability_id"] for c in record["cases"] if not c["passed"] and not c["skipped"]}
    assert rc == 0, _verdict_message(record)
    # Every owner-live case of the seeded pack is excused here, and nothing else is. The house
    # and camera packs were the last owner-live cases; since their removal (2026-11-25) the
    # seeded pack may carry none, and then nothing may be reported as "not exercised".
    from agents.core.observability import reality_harness as rh

    live_ids = {case.capability_id for case in rh.CASES if case.live}
    assert set(record["owner_live_not_exercised"]) <= live_ids
    assert (totals["owner_live_not_exercised"] >= 1) == bool(live_ids)
    assert set(record["expected_seam_failures"]) | set(record["owner_live_not_exercised"]) == failing
    for case in record["cases"]:
        # a capability id is shared by its offline and owner-live cases; only the
        # failing owner-live rows are the ones the verdict excused
        if case["capability_id"] in record["owner_live_not_exercised"] and not case["passed"]:
            assert case["live"] is True and case["promotable"] is False


def test_orchestrator_canvas_and_approvals_resolve_under_jarvis_home(tmp_path, monkeypatch):
    """Relocated or xdist-isolated JARVIS_HOME boots must never share CWD memory_logs/."""
    from pathlib import Path

    from agents.core.config import JarvisConfig
    from agents.core.orchestrator import Orchestrator

    home = tmp_path / "isolated_home"
    monkeypatch.setenv("JARVIS_HOME", str(home))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(home / "keys"))
    orch = Orchestrator(JarvisConfig())

    canvas_path = Path(orch.canvas.path).resolve()
    approvals_path = Path(getattr(orch.action_approvals, "path", None) or orch.action_approvals._path).resolve()
    assert canvas_path.is_relative_to(home.resolve())
    assert approvals_path.is_relative_to(home.resolve())


# ── one command for the owner's own machine ──────────────────────────────────────────

_WATCHED: list[tuple[str, set[str]]] = []


def _watch(event, args):
    if _WATCHED and event in {"open", "sqlite3.connect", "os.listdir", "os.scandir", "os.mkdir"}:
        root, seen = _WATCHED[-1]
        with contextlib.suppress(TypeError, ValueError):
            path = os.path.abspath(os.fsdecode(args[0]))
            if path == root or path.startswith(root + os.sep):
                seen.add(path)


@pytest.fixture
def daily_hub(tmp_path, monkeypatch):
    """The data folder of a hub in daily use, and what this process opened of it."""
    home = tmp_path / "daily"
    home.mkdir()
    (home / "settings.db").write_bytes(b"the owner's settings")
    monkeypatch.setenv("JARVIS_HOME", str(home))
    monkeypatch.setenv("JARVIS_USER_HOME", str(home / "folder"))
    monkeypatch.delenv("JARVIS_REALITY_HARNESS", raising=False)
    seen: set[str] = set()
    if not getattr(_watch, "installed", False):
        sys.addaudithook(_watch)      # cannot be removed; it is idle while _WATCHED is empty
        _watch.installed = True
    _WATCHED.append((str(home), seen))
    yield home, seen
    _WATCHED.pop()
    assert [path.name for path in home.iterdir()] == ["settings.db"]
    assert (home / "settings.db").read_bytes() == b"the owner's settings"


def test_one_command_proves_the_local_model_without_opening_the_daily_hub(daily_hub, tmp_path, capsys):
    out = tmp_path / "run.json"
    with fake_local_model() as server:
        code = main(["--local-live", "model", "--lm-studio-url", server.url,
                     "--ollama-url", closed_local_url(), "--json-out", str(out)])
    said = capsys.readouterr().out
    assert code == 0, said
    assert "local-model-live: passed" in said and "synthetic-model" in said and "local" in said
    record = json.loads(out.read_text(encoding="utf-8"))
    (row,) = record["cases"]
    assert row["passed"] is True and row["live"] is True
    assert row["metadata"]["locality"] == "local" and row["metadata"]["hub_data_opened"] is False
    assert record["durable_promotion"] is False
    assert daily_hub[1] == set()


def test_the_command_says_not_exercised_and_does_not_exit_green_without_a_server(daily_hub, capsys):
    code = main(["--local-live", "model", "--lm-studio-url", closed_local_url(),
                 "--ollama-url", closed_local_url()])
    said = capsys.readouterr().out
    assert code == 2 and "not exercised on this host" in said and "passed" not in said
    assert daily_hub[1] == set()


@pytest.mark.parametrize("name", ["JARVIS_REALITY_HARNESS", "NERVA_REALITY_HARNESS"])
def test_a_harness_switched_off_by_hand_skips_the_command_too(daily_hub, monkeypatch, capsys, name):
    monkeypatch.setenv(name, "0")
    with fake_local_model() as server:
        code = main(["--local-live", "model", "--lm-studio-url", server.url])
    assert code == 2 and "skipped" in capsys.readouterr().out and server.requests == []


def test_the_command_refuses_to_write_into_the_daily_hub(daily_hub, capsys):
    home = daily_hub[0]
    for args in (["--store-root", str(home / "reality")], ["--json-out", str(home / "run.json")]):
        with fake_local_model() as server:
            assert main(["--local-live", "model", "--lm-studio-url", server.url, *args]) == 2
        assert "hub's data" in capsys.readouterr().out and server.requests == []
    assert daily_hub[1] == set()


@pytest.mark.parametrize("flag, where", [
    ("--json-out", "missing/run.json"),     # a folder that is not there
    ("--json-out", "."),                    # a folder where a file is meant
    ("--store-root", "taken"),              # a file where a folder is meant
])
def test_a_record_that_cannot_be_kept_there_is_refused_before_anything_is_asked(
        daily_hub, tmp_path, capsys, flag, where):
    (tmp_path / "taken").write_text("the owner's file", encoding="utf-8")
    with fake_local_model() as server:
        code = main(["--local-live", "model", "--lm-studio-url", server.url, flag, str(tmp_path / where)])
    said = capsys.readouterr().out
    assert code == 2 and f"nothing was run: {flag}" in said and server.requests == []
    assert (tmp_path / "taken").read_text(encoding="utf-8") == "the owner's file"


def test_a_record_that_cannot_be_saved_after_the_run_still_leaves_the_result_on_screen(
        daily_hub, tmp_path, capsys):
    (tmp_path / "runs.jsonl").mkdir()       # the folder is fine, the file in it cannot be written
    with fake_local_model() as server:
        code = main(["--local-live", "model", "--lm-studio-url", server.url,
                     "--ollama-url", closed_local_url(), "--store-root", str(tmp_path)])
    said = capsys.readouterr().out
    assert "local-model-live: passed" in said and "--store-root was not written" in said
    assert code == 2


def test_a_record_may_go_to_a_file_that_is_there_although_its_folder_takes_no_new_one(
        daily_hub, monkeypatch, capsys):
    monkeypatch.setenv("JARVIS_REALITY_HARNESS", "0")       # what is asked for is not the point here
    assert main(["--local-live", "--json-out", os.devnull]) == 2
    said = capsys.readouterr().out
    assert "nothing was run" not in said and "skipped" in said


@pytest.mark.parametrize("windows, address, path", [
    (True, "file:///C:/Users/a%20b/settings.db?mode=ro", "C:/Users/a b/settings.db"),
    (True, "file:C:/hub/settings.db", "C:/hub/settings.db"),
    (False, "file:///hub/settings.db?mode=ro", "/hub/settings.db"),
    (False, "file://localhost/hub/settings.db#part", "/hub/settings.db"),
])
def test_the_file_behind_an_sqlite_address_is_known_on_either_system(monkeypatch, windows, address, path):
    from agents.core.observability import local_live_reality

    monkeypatch.setattr(local_live_reality, "_WINDOWS", windows)
    assert local_live_reality._sqlite_file(address) == path


def test_the_isolated_child_cannot_open_the_daily_hub_or_leave_this_machine(tmp_path):
    from agents.core.paths import app_root

    daily, scratch = tmp_path / "daily", tmp_path / "daily" / "scratch"
    scratch.mkdir(parents=True)
    (daily / "settings.db").write_text("x", encoding="utf-8")
    linked = [str(tmp_path / "linked"), str(scratch / "linked")]     # also inside the case's own folder
    try:
        for name in linked:
            os.symlink(daily, name, target_is_directory=True)
    except OSError:
        linked = []                     # Windows without the right to make links
    probe = f"""
import os, socket, sqlite3
from agents.core.observability.local_live_reality import Isolation
guard = Isolation([{str(daily)!r}], [{str(scratch)!r}])
guard.install()
open(os.path.join({str(scratch)!r}, "mine"), "w").close()
def refused(call):
    try:
        call()
    except PermissionError:
        return True
    return False
db = os.path.join({str(daily)!r}, "settings.db")
assert guard.opened == 0
assert refused(lambda: open(db)) and refused(lambda: sqlite3.connect(db))
assert refused(lambda: sqlite3.connect("file:" + db + "?mode=ro", uri=True))
assert refused(lambda: os.listdir({str(daily)!r})) and guard.opened == 4
address = {(daily / "settings.db").as_uri()!r}      # as the hub's own code opens a database
assert refused(lambda: sqlite3.connect(address + "?mode=ro", uri=True))
assert refused(lambda: sqlite3.connect(address.replace("file://", "file://localhost"), uri=True))
assert refused(lambda: os.link(db, os.path.join({str(scratch)!r}, "second-name")))
for linked in {linked!r}:               # a file reached through a linked folder
    assert refused(lambda: open(os.path.join(linked, "settings.db"))), linked
os.chdir({str(daily)!r})
assert not refused(lambda: open(os.path.join({str(scratch)!r}, "mine"), "r").close())   # "r" is no path
assert refused(lambda: socket.create_connection(("192.0.2.7", 80), 0.1))
assert refused(lambda: socket.getaddrinfo("models.example.com", 80))
"""
    done = subprocess.run([sys.executable, "-c", probe], cwd=app_root(), capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
