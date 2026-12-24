"""The chat recovery trials run in CI and pass at any hour (SW-03)."""
from __future__ import annotations

import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from agents.core import settings_db
from agents.core.autonomy.jobs import JobRunner, JobStore

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def quiet_at(tmp_path, monkeypatch):
    """Which hours the hub calls quiet, read from its saved settings."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    settings_db.init_db(force=True)
    store = JobStore(tmp_path / "jobs.db")

    def hours():
        orch = SimpleNamespace(get_setting=lambda key, default=None: settings_db.get_value(*key.split("."), default))
        runner = JobRunner(store, orch=orch, scheduler=lambda: None)
        runner._pinned_timezone = UTC
        quiet = set()
        for hour in range(24):
            monkeypatch.setattr(runner, "_now", lambda hour=hour: datetime(2026, 12, 24, hour, tzinfo=UTC).timestamp())
            if runner.quiet_hours():
                quiet.add(hour)
        return quiet

    yield hours
    store.close()


def test_the_trial_hub_is_never_quiet(quiet_at):
    spec = importlib.util.spec_from_file_location(
        "routing_consent_hub", ROOT / "frontend/e2e/support/routing_consent_hub.py")
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)

    assert quiet_at() == {22, 23, 0, 1, 2, 3, 4, 5, 6}
    fixture.no_quiet_hours()
    assert quiet_at() == set()


def test_the_browser_workflow_runs_the_trials_once_in_chromium():
    job = yaml.safe_load((ROOT / ".github/workflows/e2e.yml").read_text(encoding="utf-8"))["jobs"]["e2e"]
    steps = [step for step in job["steps"] if "playwright.routing-consent.config.ts" in step.get("run", "")]
    assert [step["if"] for step in steps] == ["${{ !cancelled() && matrix.project == 'chromium' }}"]
    upload = [step for step in job["steps"] if step.get("name", "").startswith("Upload artifacts")]
    assert "frontend/e2e/.results/" in upload[0]["with"]["path"]     # its failures and traces are kept
