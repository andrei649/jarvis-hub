"""Durable scheduled text receipts across independent store connections."""

import hashlib

import pytest

from agents.core.autonomy import jobs_delivery
from agents.core.autonomy.jobs import JobStore, utc_now
from agents.core.autonomy.jobs_delivery import DeliveryCapacity, JobDeliveries


def _setup(path):
    store = JobStore(path)
    deliveries = JobDeliveries(store)
    job = store.create(name="Daily note", schedule_text="every 1h",
                       action={"type": "remind", "message": "Hello"})
    run = store.record_run(job.id, started_at=utc_now(), finished_at=utc_now(), status="ok")
    return store, deliveries, job, run.id


def _binding(value):
    return hashlib.sha256(value.encode()).hexdigest()


def test_prepare_is_atomic_idempotent_and_bound_to_live_job(tmp_path):
    first, deliveries, job, run_id = _setup(tmp_path / "jobs.db")
    second = JobStore(first._path)
    other = JobDeliveries(second)
    targets = {"telegram": _binding("one"), "second": _binding("two")}
    try:
        rows = deliveries.prepare(job, run_id, "exact text", targets)
        assert len(rows) == 2
        assert all(r["text"] == "exact text" and r["status"] == "unsent" for r in rows)
        assert [r["id"] for r in other.prepare(job, run_id, "exact text", targets)] == [
            r["id"] for r in rows]
        assert len(other.list(job_id=job.id)) == 2
        with pytest.raises(ValueError, match="prepared differently"):
            other.prepare(job, run_id, "different", targets)
        with pytest.raises(ValueError, match="prepared differently"):
            other.prepare(job, run_id, "exact text", {"telegram": targets["telegram"]})
        with pytest.raises(ValueError, match="run unavailable"):
            other.prepare(job, run_id + 100, "exact text", targets)
        first.update(job.id, action={"type": "remind", "message": "Changed"})
        with pytest.raises(ValueError, match="job changed"):
            other.prepare(job, run_id, "exact text", targets)
        with pytest.raises(ValueError, match="job changed"):
            deliveries.claim(rows[0]["id"], rows[0]["revision"])
        assert deliveries.open_count(job.id) == 2
    finally:
        second.close()
        first.close()


def test_claim_settle_and_ack_are_cas_across_connections(tmp_path):
    first, deliveries, job, run_id = _setup(tmp_path / "jobs.db")
    second = JobStore(first._path)
    other = JobDeliveries(second)
    try:
        row = deliveries.prepare(job, run_id, "send me", {"telegram": _binding("one")})[0]
        claimed = other.claim(row["id"], row["revision"])
        assert claimed["status"] == "sending" and claimed["attempts"] == 1
        with pytest.raises(ValueError, match="receipt changed"):
            deliveries.claim(row["id"], row["revision"])
        # A restarted process sees the ambiguous in-flight attempt and cannot auto-claim it.
        assert deliveries.get(row["id"])["status"] == "sending"
        assert deliveries.get(row["id"])["text"] == ""
        with pytest.raises(ValueError, match="receipt changed"):
            deliveries.claim(row["id"], claimed["revision"])
        unknown = deliveries.settle(row["id"], claimed["revision"], "unknown")
        assert unknown["text"] == "send me" and unknown["attempts"] == 1
        assert other.preview(row["id"])["text"] == "send me"
        assert other.open_count(job.id) == 1
        ack = other.acknowledge(row["id"], unknown["revision"])
        assert ack["status"] == "acknowledged" and ack["text"] == ""
        assert deliveries.open_count(job.id) == 0
        with pytest.raises(ValueError, match="receipt changed"):
            deliveries.settle(row["id"], claimed["revision"], "sent")
    finally:
        second.close()
        first.close()


def test_held_receipt_survives_restart_and_claim_removes_hold(tmp_path):
    first, deliveries, job, run_id = _setup(tmp_path / "jobs.db")
    try:
        row = deliveries.prepare(job, run_id, "later", {"telegram": _binding("one")}, held=True)[0]
        assert row["status"] == "held"
        assert first.held_count() == 1
        assert deliveries.by_hold(row["held_id"])["id"] == row["id"]
        assert deliveries.list(job_id=job.id, open_only=True)[0]["status"] == "held"
        assert deliveries.preview(row["id"])["text"] == "later"
    finally:
        first.close()
    reopened = JobStore(tmp_path / "jobs.db")
    other = JobDeliveries(reopened)
    try:
        assert other.get(row["id"])["text"] == ""
        claimed = other.claim(row["id"], row["revision"])
        assert reopened.held_count() == 0
        assert claimed["held_id"] == row["held_id"]
        assert other.preview(row["id"])["text"] == "later"
        assert other.open_count(job.id) == 1
        retry = other.settle(row["id"], claimed["revision"], "unsent")
        assert retry["text"] == "later"
        sent = other.settle(row["id"], other.claim(row["id"], retry["revision"])["revision"], "sent")
        assert sent["text"] == "" and sent["attempts"] == 2
        assert other.list(job_id=job.id, open_only=True) == []
    finally:
        reopened.close()


def test_validation_and_explicit_deletion_revoke_payloads(tmp_path):
    store, deliveries, job, run_id = _setup(tmp_path / "jobs.db")
    try:
        with pytest.raises(ValueError, match="invalid delivery text"):
            deliveries.prepare(job, run_id, "é" * 524_289, {"telegram": _binding("one")})
        with pytest.raises(ValueError, match="target binding"):
            deliveries.prepare(job, run_id, "text", {"telegram": "raw address"})
        row = deliveries.prepare(job, run_id, "private", {"telegram": _binding("one")}, held=True)[0]
        with store._lock, store._conn:
            store._conn.execute("BEGIN IMMEDIATE")
            deliveries.delete_locked(store._conn, job.id)
            store._conn.execute("DELETE FROM job_held WHERE job_id=?", (job.id,))
            store._conn.execute("DELETE FROM jobs WHERE id=?", (job.id,))
        assert deliveries.get(row["id"]) is None
        assert store.held_count() == 0
    finally:
        store.close()


def test_large_unicode_payload_and_held_cancel(tmp_path):
    store, deliveries, job, run_id = _setup(tmp_path / "jobs.db")
    try:
        text = "Bună ziua — " * 500
        row = deliveries.prepare(job, run_id, text, {"telegram": _binding("one")}, held=True)[0]
        assert row["text"] == text
        assert deliveries.get(row["id"])["text"] == ""
        assert deliveries.by_hold(row["held_id"])["text"] == ""
        assert deliveries.list(job_id=job.id)[0]["text"] == ""
        ack = deliveries.acknowledge(row["id"], row["revision"])
        assert ack["status"] == "acknowledged" and ack["text"] == ""
        assert store.held_count() == 0
    finally:
        store.close()


def test_missing_held_payload_cannot_be_claimed(tmp_path):
    store, deliveries, job, run_id = _setup(tmp_path / "jobs.db")
    try:
        row = deliveries.prepare(job, run_id, "later", {"telegram": _binding("one")}, held=True)[0]
        store.release(row["held_id"])
        with pytest.raises(ValueError, match="hold unavailable"):
            deliveries.claim(row["id"], row["revision"])
        assert deliveries.get(row["id"])["status"] == "held"
    finally:
        store.close()


def test_legacy_holds_quarantined_once_across_connections(tmp_path):
    first, deliveries, job, _run_id = _setup(tmp_path / "jobs.db")
    legacy_id = first.hold(job.id, "legacy private note", None)
    named_id = first.hold(job.id, "other legacy note", "  Second  ")
    legacy_date = next(row.created_at for row in first.held() if row.id == legacy_id)
    linked_run = first.record_run(job.id, started_at=utc_now(), finished_at=utc_now(), status="ok")
    linked = deliveries.prepare(job, linked_run.id, "tracked", {"telegram": _binding("one")}, held=True)[0]
    second = JobStore(first._path)
    other = JobDeliveries(second)
    try:
        legacy = other.by_hold(legacy_id)
        assert legacy["status"] == "unknown"
        assert legacy["run_id"] == -legacy_id
        assert legacy["target"] == "telegram"
        assert legacy["created_at"] == legacy_date
        assert other.preview(legacy["id"])["text"] == "legacy private note"
        assert other.by_hold(named_id)["target"] == "second"
        assert first.held_count() == 1
        assert other.by_hold(linked["held_id"])["status"] == "held"
        assert deliveries.quarantine_legacy() == 0
        with pytest.raises(ValueError, match="receipt changed"):
            other.claim(legacy["id"], legacy["revision"])
        other.acknowledge(legacy["id"], legacy["revision"])
        assert other.preview(legacy["id"]) is None
    finally:
        second.close()
        first.close()


def test_capacity_counts_rows_and_payload_bytes_without_pruning(tmp_path, monkeypatch):
    first, deliveries, job, run_id = _setup(tmp_path / "jobs.db")
    second = JobStore(first._path)
    other = JobDeliveries(second)
    targets = {"telegram": _binding("one"), "second": _binding("two")}
    try:
        plan = first._conn.execute("""EXPLAIN QUERY PLAN SELECT COALESCE(SUM(LENGTH(CAST(text AS BLOB))),0)
            FROM job_deliveries WHERE status IN ('unsent','held','sending','unknown')""").fetchall()
        # SQLite 3.40 uses the expression index but omits the newer COVERING label.
        assert any("INDEX job_deliveries_payload" in row[3] for row in plan)
        monkeypatch.setattr(jobs_delivery, "MAX_OPEN_PER_JOB", 2)
        rows = deliveries.prepare(job, run_id, "éé", targets)
        next_run = first.record_run(job.id, started_at=utc_now(), finished_at=utc_now(), status="ok")
        with pytest.raises(DeliveryCapacity, match="capacity"):
            other.prepare(job, next_run.id, "later", {"telegram": targets["telegram"]})
        assert len(other.list(job_id=job.id, open_only=True)) == 2
        monkeypatch.setattr(jobs_delivery, "MAX_OPEN_PER_JOB", 2_048)
        monkeypatch.setattr(jobs_delivery, "MAX_OPEN", 2)
        with pytest.raises(DeliveryCapacity, match="capacity"):
            other.prepare(job, next_run.id, "later", {"telegram": targets["telegram"]})
        monkeypatch.setattr(jobs_delivery, "MAX_OPEN", 8_192)
        monkeypatch.setattr(jobs_delivery, "MAX_PAYLOAD_BYTES", 10)
        with pytest.raises(DeliveryCapacity, match="payload capacity"):
            other.prepare(job, next_run.id, "éé", {"telegram": targets["telegram"]})
        assert len(other.list(job_id=job.id)) == 2
        sent = deliveries.settle(rows[0]["id"], deliveries.claim(
            rows[0]["id"], rows[0]["revision"])["revision"], "sent")
        assert sent["text"] == ""
        assert other.prepare(job, next_run.id, "éé", {"telegram": targets["telegram"]})[0]["text"] == "éé"
    finally:
        second.close()
        first.close()
