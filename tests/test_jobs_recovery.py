"""Read-only evidence for catch-up decisions, including old and pruned stores."""
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from agents.core.autonomy.jobs import JobRunner, JobStore

DAY = datetime(2026, 11, 10, tzinfo=UTC)


@pytest.fixture
def recovery(tmp_path, monkeypatch):
    from agents.core import settings_db

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    settings_db.init_db(force=True)
    store = JobStore(tmp_path / "jobs.db")
    runner = JobRunner(store, orch=SimpleNamespace(), scheduler=lambda: None, quiet=lambda: False)
    runner._pinned_timezone = ZoneInfo("UTC")
    yield store, runner
    store.close()


def job(store, *, prompt="private prompt"):
    item = store.create(name="private name", schedule_text="0 9 * * *",
                        action={"type": "ask", "prompt": prompt, "deliver": False})
    with store._lock, store._conn:
        store._conn.execute("UPDATE jobs SET created_at=?,updated_at=? WHERE id=?",
                            (DAY.isoformat(), DAY.isoformat(), item.id))
    return item


def test_invalid_timestamps_cannot_confirm_a_complete_scan(recovery):
    store, runner = recovery
    item = job(store)
    with store._lock, store._conn:
        store._conn.execute("UPDATE jobs SET created_at='?',updated_at='?' WHERE id=?", (item.id,))
    assert runner.fire_overdue_jobs(now=DAY) == []
    assert runner.recovery_report()["scan"] == "incomplete"
    assert runner.recovery_report()["failures"] == 1


def test_legacy_schema_upgrades_under_concurrent_open(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE job_catch_ups (job_id TEXT NOT NULL, slot TEXT NOT NULL, "
                     "claimed_at TEXT NOT NULL, PRIMARY KEY(job_id,slot))")
        conn.execute("INSERT INTO job_catch_ups VALUES ('old', ?, ?)",
                     (DAY.isoformat(), DAY.isoformat()))

    conn.close()
    gate = threading.Barrier(2)

    def open_store():
        gate.wait(timeout=10)
        store = JobStore(path)
        try:
            assert store.catch_up_report()[0][0]["action"] == "legacy"
        finally:
            store.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(open_store) for _ in range(2)]
        for future in futures:
            future.result()


def test_not_run_and_legacy_claim(recovery):
    store, runner = recovery
    item = job(store)
    assert runner.recovery_report() == {
        "scan": "not_run", "checked_at": None, "failures": 0, "recent": [], "more": False,
    }
    with store._lock, store._conn:
        store._conn.execute("INSERT INTO job_catch_ups(job_id,slot,claimed_at) VALUES(?,?,?)",
                            (item.id, DAY.isoformat(), DAY.isoformat()))
    row = runner.recovery_report()["recent"][0]
    assert row == {"job_id": item.id, "slot": DAY.isoformat(), "action": "legacy",
                   "reason": None, "status": None, "request_id": None,
                   "run_id": None, "run_status": None}
    # Reporting itself only reads an already-migrated store.
    with store._lock:
        store._conn.set_authorizer(lambda op, *args: 1 if op in (18, 23, 24, 26) else 0)
    try:
        assert runner.recovery_report()["recent"][0] == row
    finally:
        with store._lock:
            store._conn.set_authorizer(None)


def test_queued_merged_and_current_status_survive_reopen(recovery):
    store, runner = recovery
    queued = job(store)
    merged = job(store)
    existing = store.dispatch.enqueue(merged.id)
    outcomes = runner.fire_overdue_jobs(now=DAY + timedelta(hours=10))
    assert [o["action"] for o in outcomes] == ["queued", "queued"]
    report = runner.recovery_report()
    assert report["scan"] == "complete" and report["failures"] == 0
    by_id = {r["job_id"]: r for r in report["recent"]}
    assert by_id[queued.id]["action"] == "queued"
    assert by_id[merged.id]["action"] == "merged"
    assert by_id[merged.id]["request_id"] == existing["id"]
    assert by_id[merged.id]["status"] == "queued"
    run = store.record_run(merged.id, started_at=DAY.isoformat(), finished_at=DAY.isoformat(), status="pending")
    store.dispatch.state(existing["id"], "waiting", run=run.as_dict())
    pending = {r["job_id"]: r for r in runner.recovery_report()["recent"]}[merged.id]
    assert (pending["status"], pending["run_id"], pending["run_status"]) == ("waiting", str(run.id), "pending")
    with store._lock, store._conn:
        store._conn.execute("UPDATE job_runs SET status='ok' WHERE id=?", (run.id,))
    reopened = JobStore(store._path)
    try:
        fresh = JobRunner(reopened, orch=SimpleNamespace(), scheduler=lambda: None)
        assert fresh.recovery_report()["scan"] == "not_run"
        completed = {r["job_id"]: r for r in fresh.recovery_report()["recent"]}[merged.id]
        assert (completed["status"], completed["run_status"]) == ("completed", "ok")
        with reopened._lock, reopened._conn:
            reopened._conn.execute("DELETE FROM job_requests WHERE id=?", (existing["id"],))
            reopened._conn.execute("DELETE FROM job_runs WHERE id=?", (run.id,))
        lost = {r["job_id"]: r for r in fresh.recovery_report()["recent"]}[merged.id]
        assert lost["action"] == "merged" and lost["request_id"] == existing["id"]
        assert lost["status"] is None and lost["run_id"] == str(run.id) and lost["run_status"] is None
    finally:
        reopened.close()


def test_miss_reasons_and_bounded_recent(recovery, monkeypatch):
    from agents.core.autonomy import jobs as jobs_module

    store, runner = recovery
    monkeypatch.setattr(jobs_module, "CATCH_UP_MAX_PER_BOOT", 1)
    for _ in range(3):
        job(store)
    runner.fire_overdue_jobs(now=DAY + timedelta(hours=10))
    missed = [r for r in runner.recovery_report()["recent"] if r["action"] == "missed"]
    assert sorted(r["reason"] for r in missed) == ["boot_limit"] * 2
    assert all(r["status"] is None and r["run_id"] and r["run_status"] == "skipped" for r in missed)
    late = job(store)
    runner.fire_overdue_jobs(now=DAY + timedelta(hours=17))
    assert {r["job_id"]: r for r in runner.recovery_report()["recent"]}[late.id]["reason"] == "outside_window"
    for n in range(25):
        with store._lock, store._conn:
            store._conn.execute("INSERT INTO job_catch_ups(job_id,slot,claimed_at) VALUES(?,?,?)",
                                (f"legacy-{n}", (DAY + timedelta(days=n)).isoformat(), DAY.isoformat()))
    report = runner.recovery_report()
    assert len(report["recent"]) == 20 and report["more"] is True
    assert "private" not in str(report)


def test_failed_enqueue_is_retryable_and_report_is_incomplete(recovery, monkeypatch):
    store, runner = recovery
    item = job(store)
    real = store.dispatch.enqueue
    monkeypatch.setattr(store.dispatch, "enqueue", lambda *a, **k: (_ for _ in ()).throw(ValueError("full")))
    assert runner.fire_overdue_jobs(now=DAY + timedelta(hours=10)) == []
    report = runner.recovery_report()
    assert report["scan"] == "incomplete" and report["failures"] == 1 and report["recent"] == []
    monkeypatch.setattr(store.dispatch, "enqueue", real)
    assert runner.fire_overdue_jobs(now=DAY + timedelta(hours=10))[0]["job_id"] == item.id
