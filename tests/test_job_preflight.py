"""H452. Check local configuration before reserving work or spending a model turn."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agents.core.autonomy import error_logger
from agents.core.autonomy.jobs import JobRunner, JobStore


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTONOMY_OWNER_CHAT_ID", raising=False)
    alerts = []
    monkeypatch.setattr(error_logger, "persist_problem", lambda alert: alerts.append(alert))
    orch = SimpleNamespace(agents={"jarvis": object()}, channels={}, process=AsyncMock(return_value="answer"))
    store = JobStore(tmp_path / "jobs.db")
    runner = JobRunner(store, orch=orch, scheduler=lambda: None, quiet=lambda: False)
    job = store.create(name="daily", schedule_text="0 12 * * *",
                       action={"type": "ask", "prompt": "private prompt"},
                       options={"repeat": 1})
    yield runner, orch, job, alerts
    store.close()


def issues(runner, job):
    return {p["code"]: p["reason"] for p in runner.doctor()["problems"] if p["job_id"] == job.id}


@pytest.mark.asyncio
async def test_missing_destination_pauses_before_spending_and_recovers_after_repair(rig):
    runner, orch, job, alerts = rig
    store = runner.store
    reason = issues(runner, job)["delivery_unavailable"]
    assert store.get(job.id).runnable and not store.incidents.list()
    run = await runner.fire(job.id)
    assert run.status == "failed" and reason in run.error
    assert store.get(job.id).paused_reason and store.get(job.id).attempts == 0
    assert not store.deliveries.list()
    assert (await runner.fire(job.id)).status == "skipped"
    assert (await runner.fire(job.id, force=True)).status == "failed"
    orch.process.assert_not_awaited()
    (incident,) = store.incidents.list()
    assert incident["failure_type"] == "delivery" and incident["occurrences"] == 2
    assert len(alerts) == 1
    assert "private prompt" not in repr(incident)
    assert "delivery_unavailable" in issues(runner, job)
    store.incidents.ack(incident["id"])
    store.update(job.id, options={"deliver": [], "repeat": 1})
    assert "delivery_unavailable" not in issues(runner, job)
    assert store.get(job.id).paused_reason
    runner.resume(job.id)
    assert (await runner.fire(job.id)).status == "ok"
    assert store.get(job.id).attempts == 1
    orch.process.assert_awaited_once()


@pytest.mark.asyncio
async def test_invalid_owner_is_checked_without_sending_or_exposing_the_value(rig):
    runner, orch, job, _ = rig
    send = AsyncMock()
    orch.channels["telegram"] = SimpleNamespace(send=send)
    orch.get_setting = lambda key, default=None: "private-recipient" if key == "autonomy.owner_chat_id" else default
    report = issues(runner, job)
    assert "owner" in report["delivery_unavailable"].lower()
    run = await runner.fire(job.id)
    assert "private-recipient" not in repr((report, run, runner.store.incidents.list()))
    assert runner.store.get(job.id).attempts == 0
    orch.process.assert_not_awaited()
    send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["agent", "process", "router"])
async def test_missing_model_path_stops_even_local_only_output(rig, missing):
    runner, orch, job, _ = rig
    runner.store.update(job.id, options={"deliver": [], **({"model": "chosen"} if missing == "router" else {})})
    if missing == "agent":
        orch.agents.clear()
    elif missing == "process":
        orch.process = None
    reason = issues(runner, job)["model_unavailable"]
    assert reason in (await runner.fire(job.id)).error
    assert runner.store.get(job.id).attempts == 0
    assert runner.store.get(job.id).paused_reason
    if orch.process:
        orch.process.assert_not_awaited()


@pytest.mark.asyncio
async def test_direct_delivery_requires_every_target_before_the_model_runs(rig):
    runner, orch, job, _ = rig
    send = AsyncMock(return_value=True)
    orch.channels["first"] = SimpleNamespace(send=send)
    runner.store.update(job.id, options={"deliver": ["absent", "first"]})
    report = issues(runner, job)
    assert "delivery_unavailable" in report
    assert (await runner.fire(job.id)).status == "failed"
    orch.process.assert_not_awaited()
    send.assert_not_awaited()
    assert not runner.store.deliveries.list()
    assert runner.store.get(job.id).paused_reason


@pytest.mark.asyncio
async def test_quiet_hold_is_still_prepared(rig):
    runner, orch, job, _ = rig
    runner._quiet = lambda: True
    assert "delivery_unavailable" not in issues(runner, job)
    assert (await runner.fire(job.id)).status == "ok"
    orch.process.assert_awaited_once()
    assert runner.store.deliveries.list()[0]["status"] == "held"


@pytest.mark.asyncio
async def test_changed_job_is_not_paused_by_a_stale_check(rig):
    runner, orch, job, alerts = rig
    orch.channels["telegram"] = SimpleNamespace(send=AsyncMock())

    def changed(key, default=None):
        if key == "autonomy.owner_chat_id":
            runner.store.update(job.id, options={"deliver": []})
            return ""
        return default

    orch.get_setting = changed
    assert (await runner.fire(job.id)).status == "skipped"
    assert runner.store.get(job.id).runnable and not alerts
    assert not runner.store.incidents.list()
    orch.process.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_shot_survives_reopen_and_a_spent_slot_stays_spent(rig, tmp_path):
    runner, orch, job, _ = rig
    runner.store.update(job.id, cron="@at 2035-10-11T09:00:00+00:00", options={})
    assert (await runner.fire(job.id)).status == "failed"
    reopened = JobStore(tmp_path / "jobs.db")
    try:
        recovered = JobRunner(reopened, orch=orch, scheduler=lambda: None, quiet=lambda: False)
        assert reopened.get(job.id).paused_reason and reopened.get(job.id).attempts == 0
        reopened.update(job.id, options={"deliver": []})
        recovered.resume(job.id)
        assert (await recovered.fire(job.id)).status == "ok"
        reopened.update(job.id, options={})
        assert (await recovered.fire(job.id, force=True)).status == "skipped"
        assert not reopened.get(job.id).paused_reason
    finally:
        reopened.close()
    orch.process.assert_awaited_once()


def test_temporary_settings_error_is_advisory_and_redacted(rig):
    runner, orch, job, _ = rig

    def unavailable(key, default=None):
        if key == "autonomy.owner_chat_id":
            raise OSError("private setting path")
        return default

    orch.get_setting = unavailable
    report = issues(runner, job)
    assert "channel_unavailable" in report and "delivery_unavailable" not in report
    assert "private setting path" not in repr(report)


@pytest.mark.asyncio
async def test_brief_is_not_built_for_a_missing_destination(rig, monkeypatch):
    runner, _, job, _ = rig
    build = AsyncMock(return_value="brief")
    monkeypatch.setattr(runner, "_brief", build)
    runner.store.update(job.id, action={"type": "brief", "kind": "morning"})
    assert (await runner.fire(job.id)).status == "failed"
    assert runner.store.get(job.id).attempts == 0
    build.assert_not_awaited()
