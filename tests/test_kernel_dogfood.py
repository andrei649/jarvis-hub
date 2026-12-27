"""Day-by-day evidence for making the Action Kernel the default: it outlives a restart and
says which days count (docs/decisions/2026-09-01-action-kernel-default-rail.md)."""
import asyncio
import io
import json
import os
import sqlite3
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from agents.cli import nerva, owner_time
from agents.core.autonomy.policy import ACT
from agents.core.kernel import Action, authorize, dogfood
from agents.core.kernel.metrics import KERNEL_METRICS, KernelMetrics

TODAY = date(2026, 12, 24)


@pytest.fixture
def box(tmp_path, monkeypatch):
    """One data folder, a clock the test moves, and both switches on."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    for name in ("JARVIS_ACTION_KERNEL", "JARVIS_UNIFIED_ACTION_API"):
        monkeypatch.setenv(name, "1")
    state = SimpleNamespace(now=0.0, path=tmp_path / "security" / "kernel_evidence.db")

    def at(day, hour=10):
        state.now = datetime(day.year, day.month, day.day, hour).timestamp()

    def hub():
        """What a hub that has just started has: an empty meter and the kept evidence."""
        meter = KernelMetrics()
        meter.evidence = dogfood.KernelEvidence(clock=lambda: state.now)
        return meter

    state.at, state.hub = at, hub
    state.report = lambda: dogfood.KernelEvidence(clock=lambda: state.now).report()
    at(TODAY)
    return state


def _days(report):
    return {row["day"]: row for row in report["days"]}


def test_a_restart_keeps_every_count_and_a_day_with_a_switch_off_does_not_count(box, monkeypatch):
    yesterday = TODAY - timedelta(days=1)
    box.at(yesterday)
    hub = box.hub()
    hub.record("payment", "grant")
    hub.record("payment", "grant")
    hub.record("payment", "deny", "kill-switch engaged for scope 'global'")
    hub.record_ungoverned("draft_email")
    hub.evidence.close()
    box.at(TODAY)
    monkeypatch.setenv("JARVIS_UNIFIED_ACTION_API", "0")
    restarted = box.hub()
    assert restarted.snapshot()["total"] == 0
    restarted.record("kg.write", "queue")
    restarted.evidence.close()

    report = box.report()
    first, second = _days(report)[yesterday.isoformat()], _days(report)[TODAY.isoformat()]
    assert (first["grant"], first["queue"], first["deny"], first["ungoverned"]) == (2, 0, 1, 1)
    assert first["switches"] == "on" and second["switches"] == "off" and second["queue"] == 1
    assert [(row["kind"], row["reason"], row["count"], row["mark"]) for row in report["denials"]] == [
        ("payment", "kill-switch engaged for scope 'global'", 1, "")]
    assert (report["run"], report["since"], report["ready"]) == (0, None, False)


def test_four_weeks_count_only_in_a_row_and_gaps_are_shown(box):
    start = TODAY - timedelta(days=30)
    for number in range(31):
        if number != 1:                                  # the hub did not run on the second day
            box.at(start + timedelta(days=number))
            box.hub().evidence.note()
    report = box.report()
    assert _days(report)[(start + timedelta(days=1)).isoformat()]["switches"] == "no data"
    assert (report["run"], report["since"]) == (29, (start + timedelta(days=2)).isoformat())
    assert report["ready"] is True and report["needed"] == 28
    # A day that is not over yet does not end the row; a whole day without the hub does.
    box.at(TODAY + timedelta(days=1), hour=1)
    assert box.report()["run"] == 29
    box.at(TODAY + timedelta(days=2), hour=1)
    assert (box.report()["run"], box.report()["ready"]) == (0, False)


def test_a_false_denial_or_an_action_around_the_kernel_starts_the_four_weeks_again(box):
    start = TODAY - timedelta(days=29)
    for number in range(30):
        box.at(start + timedelta(days=number))
        hub = box.hub()
        hub.evidence.note()
        if number == 5:
            hub.record_ungoverned("draft_email")
        if number == 10:
            hub.record("payment", "deny", "approval_payload_mismatch")
    report = box.report()
    assert (report["run"], report["ready"], report["unreviewed"]) == (24, False, 1)
    evidence = dogfood.KernelEvidence(clock=lambda: box.now)
    denial = report["denials"][0]["id"]
    assert evidence.mark([denial], "expected") == [denial]
    assert (box.report()["run"], box.report()["unreviewed"]) == (24, 0)
    assert evidence.mark([denial, 99], "wrong") == [denial]
    report = box.report()
    assert (report["run"], report["since"]) == (19, (start + timedelta(days=11)).isoformat())
    assert report["denials"][0]["mark"] == "wrong"


def test_equal_denials_of_a_day_are_one_line_until_they_are_reviewed(box):
    hub = box.hub()
    for _ in range(3):
        hub.record("shell", "deny", "loop circuit breaker tripped (runaway)")
    hub.record("shell", "deny", "budget: tokens")
    rows = box.report()["denials"]
    assert sorted((row["reason"], row["count"]) for row in rows) == [
        ("budget: tokens", 1), ("loop circuit breaker tripped (runaway)", 3)]
    hub.evidence.mark([row["id"] for row in rows], "expected")
    hub.record("shell", "deny", "budget: tokens")        # a later one is not covered by that review
    assert sorted((row["reason"], row["count"], row["mark"]) for row in box.report()["denials"]) == [
        ("budget: tokens", 1, ""), ("budget: tokens", 1, "expected"),
        ("loop circuit breaker tripped (runaway)", 3, "expected")]


def test_only_kinds_reasons_and_counts_are_kept_and_the_file_is_private(box, monkeypatch):
    monkeypatch.setattr(KERNEL_METRICS, "evidence", dogfood.KernelEvidence(clock=lambda: box.now))
    policy = SimpleNamespace(decide=lambda action: SimpleNamespace(tier=0, outcome=ACT, reason="ok"))
    authorize(Action(kind="payment", title="TITLE-TEXT", payload={"to": "PAYLOAD-TEXT"}), policy=policy)
    halted = SimpleNamespace(is_halted=lambda scope: True)
    authorize(Action(kind="payment", title="TITLE-TEXT", payload={"to": "PAYLOAD-TEXT"}, scope="home"),
              policy=policy, kill_switch=halted)
    KERNEL_METRICS.record("mcp.call", "deny", "server said sk-ant-api03-" + "a" * 40)
    KERNEL_METRICS.evidence.close()
    stored = b"".join(path.read_bytes() for path in box.path.parent.iterdir())
    assert b"TITLE-TEXT" not in stored and b"PAYLOAD-TEXT" not in stored and b"a" * 40 not in stored
    today = _days(box.report())[TODAY.isoformat()]
    assert (today["grant"], today["deny"]) == (1, 2)
    if os.name != "nt":
        assert box.path.stat().st_mode & 0o777 == 0o600


def test_nothing_is_stored_before_both_switches_were_on_once(box, monkeypatch):
    monkeypatch.setenv("JARVIS_UNIFIED_ACTION_API", "0")
    box.hub().record("payment", "grant")
    assert not box.path.exists() and box.report() is None
    monkeypatch.setenv("JARVIS_UNIFIED_ACTION_API", "1")
    box.hub().record("payment", "grant")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")      # from here on, an off day is evidence too
    box.hub().evidence.note()
    assert box.report()["days"][0]["switches"] == "off"


def test_a_store_that_cannot_be_written_never_reaches_the_decision(box, caplog):
    hub = box.hub()
    hub.record("payment", "grant")
    lock = sqlite3.connect(box.path)
    lock.execute("BEGIN EXCLUSIVE")
    hub.evidence.wait = 0.05
    with caplog.at_level("WARNING"):
        hub.record("payment", "grant")
        hub.record("payment", "grant")
    lock.rollback()
    lock.close()
    assert hub.snapshot()["total"] == 3
    assert caplog.text.count("kernel evidence was not stored") == 1
    box.path.parent.joinpath("kernel_evidence.db").unlink()
    hub.record("payment", "grant")                       # removed under the hub: it begins again
    assert _days(box.report())[TODAY.isoformat()]["grant"] == 1


async def test_the_running_hub_keeps_the_evidence_and_lets_go_of_it_when_it_stops(box, monkeypatch):
    monkeypatch.setattr(dogfood, "TICK_SECONDS", 0.01)
    task = asyncio.create_task(dogfood.watch())
    while not box.path.exists() or KERNEL_METRICS.evidence is None:
        await asyncio.sleep(0.01)
    KERNEL_METRICS.record("payment", "grant")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert KERNEL_METRICS.evidence is None
    KERNEL_METRICS.record("payment", "grant")
    evidence = dogfood.KernelEvidence().report()
    assert evidence["days"][-1]["grant"] == 1 and evidence["days"][-1]["switches"] == "on"


def test_the_hub_starts_and_stops_the_watch(box):
    from starlette.testclient import TestClient

    from agents import web

    with TestClient(web.app, client=("127.0.0.1", 50000)) as client:
        assert KERNEL_METRICS.evidence is not None
        answer = client.get("/api/metrics/kernel").json()
        assert answer["enabled"] is answer["unified_action_api"] is True
        assert answer["evidence"]["needed"] == 28 and answer["evidence"]["run"] == 1
    assert KERNEL_METRICS.evidence is None


def _cli(*args):
    out, err = io.StringIO(), io.StringIO()
    code = nerva.main(["kernel", *args], context=nerva.Context(
        environ=dict(os.environ), out=out, err=err,
        client_factory=lambda env: pytest.fail("the evidence is read offline")))
    return code, out.getvalue(), err.getvalue()


def test_the_owner_reads_and_marks_it_with_one_command(box, monkeypatch):
    code, out, _ = _cli("evidence")
    assert code == 0 and "No evidence yet" in out and "JARVIS_UNIFIED_ACTION_API" in out
    monkeypatch.setattr(dogfood.time, "time", lambda: box.now)
    box.at(TODAY - timedelta(days=2))
    denied_at = box.now
    box.hub().record("payment", "deny", "kill-switch engaged\x1b[2J for scope 'global'")
    box.at(TODAY)
    box.hub().record("payment", "grant")
    code, out, _ = _cli("evidence")
    assert code == 0
    assert "Days in a row that count: 1 of 28, since 2026-12-24" in out
    assert "2026-12-23  no data" in out and "\x1b" not in out
    assert f"#1  {owner_time.shown(denied_at)}  payment  not reviewed" in out and "for scope 'global'" in out
    assert "nerva kernel mark expected 1" in out
    assert "python scripts/soak_report.py --start" in out and "workflow" not in out
    assert _cli("mark", "expected", "1")[0] == 0
    assert "not reviewed" not in _cli("evidence")[1]
    code, _, err = _cli("mark", "wrong", "7")
    assert code != 0 and "7" in err
    assert json.loads(_cli("evidence", "--json")[1])["denials"][0]["mark"] == "expected"


async def test_a_damaged_file_is_named_and_leaves_the_live_counts_alone(box, monkeypatch):
    from agents.core.routers.analytics import metrics_kernel

    box.path.parent.mkdir(parents=True)
    box.path.write_bytes(b"not a database " * 100)
    hub = box.hub()
    hub.record("payment", "grant")
    monkeypatch.setattr("agents.core.kernel.metrics.KERNEL_METRICS", hub)
    answer = json.loads((await metrics_kernel()).body)
    assert answer["total"] == 1 and answer["evidence"] is None
    code, out, err = _cli("evidence")
    assert code == 1 and not out and str(box.path) in err
    assert box.path.read_bytes().startswith(b"not a database")
