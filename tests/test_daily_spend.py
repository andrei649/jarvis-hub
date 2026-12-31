"""Synthetic, local-only checks for the UTC spend ledger."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agents.core import cost_tracker


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_TESTING", "1")
    cost_tracker.reset()
    yield
    cost_tracker.reset()


def test_daily_rows_and_restart(monkeypatch):
    monkeypatch.setattr(cost_tracker, "_today", lambda: "2026-12-09")
    cost_tracker.record("a", 1_000_000, 0, "claude-sonnet", "cloud", provider_usage=True)
    cost_tracker.record("b", 10, 5, "unlisted", "cloud", provider_usage=False)
    cost_tracker.record_unmeasured("b", calls=2)
    report = cost_tracker.daily_report()
    assert report["cost_usd"] == report["today_usd"] == 2.0
    assert report["legacy_usd"] == 0
    assert report["recorded"] is True
    assert report["unpriced_calls"] == 1 and report["unmeasured_calls"] == 2
    assert [(row["model"], row["locality"]) for row in report["rows"]] == [
        ("claude-sonnet", "cloud"), ("unlisted", "cloud")]
    assert report["rows"][0]["provider_usage_calls"] == 1
    assert report["rows"][1]["estimated_calls"] == 1
    cost_tracker._state["loaded"] = False
    cost_tracker._usage.clear()
    cost_tracker._daily.clear()
    cost_tracker._daily_rows.clear()
    assert cost_tracker.daily_report() == report


def test_utc_rollover_missing_and_legacy(tmp_path, monkeypatch):
    clock = ["2026-12-08"]
    monkeypatch.setattr(cost_tracker, "_today", lambda: clock[0])
    cost_tracker.record("a", 1_000_000, 0, "claude-sonnet", "cloud")
    clock[0] = "2026-12-09"
    cost_tracker.record("a", 1_000_000, 0, "claude-sonnet", "cloud")
    report = cost_tracker.daily_report("2026-12-08")
    assert report["days"] == ["2026-12-09", "2026-12-08"]
    assert report["today_usd"] == report["cost_usd"] == 2.0
    missing = cost_tracker.daily_report("2026-12-01")
    assert missing["recorded"] is False and missing["rows"] == []
    assert missing["cost_usd"] == 0
    cost_tracker.reset()
    (tmp_path / "cost_usage.json").write_text(json.dumps({
        "agents": {}, "daily": {"2026-12-08": 3.25}, "sessions": {}}), encoding="utf-8")
    cost_tracker._state["loaded"] = False
    old = cost_tracker.daily_report("2026-12-08")
    assert old["recorded"] and old["legacy_usd"] == old["cost_usd"] == 3.25
    assert old["rows"] == [] and old["today_usd"] == 0


@pytest.mark.parametrize("contents", ["{broken", '{"agents":{"a":"bad"},"daily":{},"sessions":{}}'])
def test_corrupt_store_is_preserved_and_meter_fails_closed(tmp_path, contents):
    path = tmp_path / "cost_usage.json"
    path.write_text(contents, encoding="utf-8")
    cost_tracker._state["loaded"] = False
    with pytest.raises(cost_tracker.CostMeterUnavailable):
        cost_tracker.spend_today_usd()
    with pytest.raises(cost_tracker.CostMeterUnavailable):
        cost_tracker.daily_report()
    cost_tracker.record("a", 1_000_000, 0, "claude-sonnet", "cloud")
    assert path.read_text(encoding="utf-8") == contents


def test_failed_write_preserves_old_store_and_rejects_cap_read(tmp_path, monkeypatch):
    cost_tracker.record("a", 1_000_000, 0, "claude-sonnet", "cloud")
    path = tmp_path / "cost_usage.json"
    before = path.read_bytes()
    def broken_replace(*_args):
        raise OSError("synthetic write failure")
    monkeypatch.setattr(cost_tracker.os, "replace", broken_replace)
    cost_tracker.record("a", 1_000_000, 0, "claude-sonnet", "cloud")
    assert path.read_bytes() == before
    with pytest.raises(cost_tracker.CostMeterUnavailable):
        cost_tracker.spend_today_usd()
    with pytest.raises(cost_tracker.CostMeterUnavailable):
        cost_tracker.daily_report()


def test_reset_is_memory_only_until_next_write(tmp_path):
    cost_tracker.record("a", 1_000_000, 0, "claude-sonnet", "cloud")
    path = tmp_path / "cost_usage.json"
    before = path.read_bytes()
    cost_tracker.reset()
    assert path.read_bytes() == before
    assert cost_tracker.spend_today_usd() == 0
    cost_tracker.record("a", 1_000_000, 0, "claude-sonnet", "cloud")
    assert cost_tracker.spend_today_usd() == 2.0


def test_day_limit_trims_all_day_maps(monkeypatch):
    monkeypatch.setattr(cost_tracker, "_MAX_DAYS", 2)
    clock = ["2026-12-07"]
    monkeypatch.setattr(cost_tracker, "_today", lambda: clock[0])
    cost_tracker.record_unmeasured("a")
    clock[0] = "2026-12-08"
    cost_tracker.record("a", 1, 1, "local", "local")
    clock[0] = "2026-12-09"
    cost_tracker.record("a", 1_000_000, 0, "claude-sonnet", "cloud")
    assert cost_tracker.daily_report()["days"] == ["2026-12-09", "2026-12-08"]
    assert not cost_tracker.daily_report("2026-12-07")["recorded"]


def test_two_processes_accumulate_without_lost_updates(tmp_path):
    code = ("from agents.core import cost_tracker\n"
            "for _ in range(12):\n"
            " cost_tracker.record('worker', 1000000, 0, 'claude-sonnet', 'cloud')\n")
    env = {**os.environ, "JARVIS_HOME": str(tmp_path), "JARVIS_TESTING": "1", "PYTHONUTF8": "1"}
    processes = [subprocess.Popen([sys.executable, "-c", code], env=env,
                                  cwd=Path(__file__).resolve().parents[1],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                 for _ in range(2)]
    for process in processes:
        _, err = process.communicate(timeout=30)
        assert process.returncode == 0, err.decode()
    assert cost_tracker.spend_today_usd() == 48.0
    report = cost_tracker.daily_report()
    assert report["rows"][0]["calls"] == 24
    assert report["rows"][0]["usage_source_unknown_calls"] == 24


def test_many_mixed_model_calls_never_trip_the_consistency_check(monkeypatch):
    """The day total follows its rows, so ordinary rounding is never a meter failure."""
    import random

    monkeypatch.setattr(cost_tracker, "_today", lambda: "2026-12-09")
    # The 9,000 calls stay in memory (the locks are real); the next test reads a store.
    monkeypatch.setattr(cost_tracker, "_current_unlocked", cost_tracker._load_unlocked)
    monkeypatch.setattr(cost_tracker, "_save_unlocked", lambda: None)
    models = (("gpt-4o-mini", "cloud-compatible"), ("gemini-2.5-flash", "cloud-flash"),
              ("claude-sonnet-4-5", "claude"))
    final = []
    for seed in range(30):
        cost_tracker.reset()
        rng = random.Random(seed)
        for call in range(1, 301):
            model, route = rng.choice(models)
            cost_tracker.record("writer", rng.randint(500, 9000), rng.randint(50, 1500), model, route)
            try:
                report = cost_tracker.daily_report()
            except cost_tracker.CostMeterUnavailable:
                pytest.fail(f"seed {seed}: the meter became unavailable after {call} calls")
        final.append(report)
    for report in final:
        assert sum(row["calls"] for row in report["rows"]) == 300
        assert report["cost_usd"] == report["today_usd"] == round(
            sum(row["cost_usd"] for row in report["rows"]), 6)
        assert report["legacy_usd"] == 0


def test_a_day_stored_with_rounding_drift_stays_readable(tmp_path, monkeypatch):
    """A ledger written while the total and the rows were rounded apart still loads."""
    monkeypatch.setattr(cost_tracker, "_today", lambda: "2026-12-09")
    row = {"calls": 12, "input_tokens": 60_000, "output_tokens": 6_000, "cost_usd": 0.01217,
           "unpriced_calls": 0, "usage_source_unknown_calls": 12}

    def store(total):
        cost_tracker.reset()
        (tmp_path / "cost_usage.json").write_text(json.dumps({
            "agents": {}, "sessions": {}, "daily": {"2026-12-09": total},
            "daily_rows": {"2026-12-09": {
                json.dumps(["cloud-flash", "gemini-2.5-flash", "cloud"]): row}}}), encoding="utf-8")
        cost_tracker._state["loaded"] = False

    store(0.012169)
    report = cost_tracker.daily_report()
    assert report["cost_usd"] == report["today_usd"] == 0.01217 and report["legacy_usd"] == 0
    assert cost_tracker.spend_today_usd() == 0.01217
    cost_tracker.record("writer", 1_000_000, 0, "claude-sonnet", "claude")
    assert cost_tracker.daily_report()["today_usd"] == 2.01217
    store(0.01)
    with pytest.raises(cost_tracker.CostMeterUnavailable):
        cost_tracker.daily_report()
    with pytest.raises(cost_tracker.CostMeterUnavailable):
        cost_tracker.spend_today_usd()
