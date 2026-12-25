"""Durable manual requests; acceptance grants no execution authority."""

from __future__ import annotations

import hashlib
import json
import uuid
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime

from agents.core.persistence.shared_file import one_writer

ACTIVE = ("queued", "running", "waiting")
ORIGINS = ("manual", "first_run", "first_run_asked", "catch_up")


class IdempotencyKeyReused(ValueError):
    """The same profile's key already names a different owner job."""


def identity(job):
    return hashlib.sha256(
        json.dumps([job.action, job.options], sort_keys=True).encode()
    ).hexdigest()


class ManualDispatch:
    def __init__(self, store):
        self.store = store
        with store._lock, one_writer(store._conn):
            store._conn.execute("""CREATE TABLE IF NOT EXISTS job_requests (
                id TEXT PRIMARY KEY, job_id TEXT NOT NULL, status TEXT NOT NULL,
                created_at TEXT NOT NULL, fingerprint TEXT NOT NULL, run_id INTEGER,
                result TEXT, reason TEXT NOT NULL DEFAULT '')""")
            store._conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS job_request_active ON job_requests(job_id) WHERE status IN ('queued','running','waiting')"
            )
            # H687 — who asked: 'manual' (the owner's ▶ now, which runs even a paused
            # job), 'first_run' (queued at creation by the first-run policy, which the
            # drain checks again) or 'first_run_asked' (the create call asked for it).
            # Both first runs obey pause like a cron slot. Rows written before the
            # column existed were all manual.
            columns = {row[1] for row in store._conn.execute("PRAGMA table_info(job_requests)")}
            if "origin" not in columns:
                store._conn.execute(
                    "ALTER TABLE job_requests ADD COLUMN origin TEXT NOT NULL DEFAULT 'manual'"
                )
            store._conn.execute("""CREATE TABLE IF NOT EXISTS job_request_keys (
                profile TEXT NOT NULL, key_hash TEXT NOT NULL, job_id TEXT NOT NULL,
                request_id TEXT NOT NULL, terminal_receipt TEXT,
                PRIMARY KEY(profile, key_hash))""")
            store._conn.execute(
                "CREATE INDEX IF NOT EXISTS job_request_keys_request ON job_request_keys(request_id)"
            )

    @contextmanager
    def gate(self, job_id, *, delivery=False):
        # Fixed stripes bound filesystem growth even as owners delete/recreate jobs.
        stripe = int(hashlib.sha256(job_id.encode()).hexdigest()[:8], 16) % 64
        prefix = ".delivery-gate-" if delivery else ".gate-"
        path = self.store._path.with_name(self.store._path.name + f"{prefix}{stripe}")
        from agents.core.vault import VaultError, _file_lock

        with ExitStack() as stack:
            try:
                stack.enter_context(_file_lock(path, timeout=0))
            except VaultError as exc:
                if str(exc) != "timed out waiting for vault lock":
                    raise
                yield False
                return
            yield True

    def enqueue(self, job_id, *, origin="manual", idempotency_key=None, catch_up_slot=None):
        if origin not in ORIGINS:
            raise ValueError(f"unknown request origin {origin!r}")
        from agents.core.idempotency import parse_key

        key = parse_key(idempotency_key)
        key_hash = hashlib.sha256(key.encode("ascii")).hexdigest() if key is not None else None
        # Resolve an already-finished approval before coalescing another click.
        for row in self.outstanding():
            if row["job_id"] == job_id and row["status"] == "waiting":
                current = self.get(row["id"])
                if current and current["status"] != "waiting":
                    self.state(
                        row["id"], current["status"], reason=current["reason"], run=current["run"]
                    )
        s = self.store
        with s._lock, s._conn:
            s._conn.execute("BEGIN IMMEDIATE")
            if catch_up_slot is not None:
                s.claim_catch_up_locked(job_id, catch_up_slot)
            if key_hash is not None:
                bound = s._conn.execute(
                    "SELECT job_id,request_id,terminal_receipt FROM job_request_keys WHERE profile=? AND key_hash=?",
                    (s.profile, key_hash),
                ).fetchone()
                if bound is not None:
                    if bound["job_id"] != job_id:
                        raise IdempotencyKeyReused("idempotency key reused for another job")
                    return self._get_unlocked(bound["request_id"]) or json.loads(bound["terminal_receipt"])
            row = s._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            existing = s._conn.execute(
                "SELECT id, status, origin FROM job_requests WHERE job_id=? AND status IN ('queued','running','waiting')",
                (job_id,),
            ).fetchone()
            if existing:
                request_id = existing["id"]
                if origin == "manual" and existing["origin"] != "manual" and existing["status"] == "queued":
                    # The owner's ▶ now folds into a queued first run and makes it theirs.
                    s._conn.execute("UPDATE job_requests SET origin='manual' WHERE id=?", (request_id,))
            else:
                count = s._conn.execute(
                    "SELECT COUNT(*) FROM job_requests WHERE status IN ('queued','running','waiting')"
                ).fetchone()[0]
                if count >= 256:
                    raise ValueError("manual request capacity reached; wait for queued work")
                request_id = uuid.uuid4().hex
                s._conn.execute(
                    "INSERT INTO job_requests(id,job_id,status,created_at,fingerprint,origin) VALUES(?,?,?,?,?,?)",
                    (
                        request_id,
                        job_id,
                        "queued",
                        datetime.now(UTC).isoformat(),
                        identity(s._row_to_job(row)),
                        origin,
                    ),
                )
            if key_hash is not None:
                s._conn.execute(
                    "INSERT INTO job_request_keys(profile,key_hash,job_id,request_id) VALUES(?,?,?,?)",
                    (s.profile, key_hash, job_id, request_id),
                )
            receipt = self._get_unlocked(request_id)
            if catch_up_slot is not None:
                s._conn.execute("UPDATE job_catch_ups SET action=?,request_id=? WHERE job_id=? AND slot=?",
                                ("merged" if existing else "queued", request_id, job_id, catch_up_slot))
        return receipt

    def cancel_queued(self, job_id, *, origin, reason):
        """Cancel the job's not-yet-claimed request of ``origin`` (one, or a tuple of
        them); how many were cancelled."""
        origins = (origin,) if isinstance(origin, str) else tuple(origin)
        s = self.store
        cancelled = 0
        with s._lock, s._conn:  # one transaction, one fixed statement per origin
            for one in origins:
                cancelled += s._conn.execute(
                    "UPDATE job_requests SET status='cancelled', reason=? WHERE job_id=? AND status='queued' AND origin=?",
                    (reason, job_id, one),
                ).rowcount
        return cancelled

    def get(self, request_id):
        s = self.store
        with s._lock:
            return self._get_unlocked(request_id)

    def _get_unlocked(self, request_id):
        s = self.store
        row = s._conn.execute("SELECT * FROM job_requests WHERE id=?", (request_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result.pop("fingerprint")
        encoded = result.pop("result")
        result["run"] = json.loads(encoded) if encoded else None
        if result["status"] == "waiting":
            run = s._conn.execute(
                "SELECT * FROM job_runs WHERE id=? AND job_id=?",
                (result["run_id"], result["job_id"]),
            ).fetchone()
            if run is None:
                result.update(status="unknown", reason="pending execution evidence unavailable")
            elif run["status"] != "pending":
                result.update(status="completed", run=dict(run))
        return result

    def outstanding(self):
        with self.store._lock:
            return [
                dict(r)
                for r in self.store._conn.execute(
                    "SELECT * FROM job_requests WHERE status IN ('queued','running','waiting') ORDER BY created_at,id LIMIT 256"
                )
            ]

    def state(self, request_id, status, *, reason="", run=None):
        s = self.store
        with s._lock, s._conn:
            s._conn.execute(
                "UPDATE job_requests SET status=?,reason=?,run_id=?,result=? WHERE id=?",
                (
                    status,
                    reason,
                    run.get("id") if run else None,
                    json.dumps(run) if run else None,
                    request_id,
                ),
            )
            if run and run.get("id") is not None:
                s._conn.execute("UPDATE job_catch_ups SET run_id=? WHERE request_id=? AND run_id IS NULL",
                                (str(run["id"]), request_id))
            old = s._conn.execute(
                "SELECT id FROM job_requests WHERE status NOT IN ('queued','running','waiting') "
                "ORDER BY created_at DESC,id DESC LIMIT -1 OFFSET 200"
            ).fetchall()
            for row in old:
                receipt = self._get_unlocked(row["id"])
                s._conn.execute(
                    "UPDATE job_request_keys SET terminal_receipt=? WHERE request_id=?",
                    (json.dumps(receipt), row["id"]),
                )
                s._conn.execute("DELETE FROM job_requests WHERE id=?", (row["id"],))

    def claim(self, request_id):
        """The claimed request's origin, or False. Hold the shared execution gate throughout the firing."""
        s = self.store
        with s._lock, s._conn:
            s._conn.execute("BEGIN IMMEDIATE")
            row = s._conn.execute(
                "SELECT * FROM job_requests WHERE id=? AND status='queued'", (request_id,)
            ).fetchone()
            if row is None:
                return False
            job = s._conn.execute("SELECT * FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
            if job is None or identity(s._row_to_job(job)) != row["fingerprint"]:
                s._conn.execute(
                    "UPDATE job_requests SET status='cancelled',reason='job deleted or configuration changed' WHERE id=?",
                    (request_id,),
                )
                return False
            s._conn.execute("UPDATE job_requests SET status='running' WHERE id=?", (request_id,))
            return row["origin"] or "manual"

    async def drain(self, runner, *, job_id=None):
        """Run what is queued, or only what is queued for *job_id*."""
        for row in self.outstanding():
            if job_id is not None and row["job_id"] != job_id:
                continue
            if row["status"] == "waiting":
                current = self.get(row["id"])
                if current is not None and current["status"] != "waiting":
                    self.state(
                        row["id"], current["status"], reason=current["reason"], run=current["run"]
                    )
                continue
            with self.gate(row["job_id"]) as acquired:
                if not acquired:
                    continue
                current = self.get(row["id"])
                if current is None:
                    continue
                if row["status"] == "running" and current["status"] == "running":
                    # No process owns the gate: execution was interrupted. Never replay.
                    self.state(
                        row["id"],
                        "unknown",
                        reason="execution interrupted after claim; not replayed",
                    )
                    continue
                # Do not consume queued -> running until a fresh per-request
                # admission succeeds. A drain already in flight may process a
                # later row after restart admission closes.
                orch = getattr(runner, "_orch", None)
                if orch is None:
                    await self._run_queued(runner, row)
                    continue
                from agents.core.restart_runtime import runtime_for

                lease = runtime_for(orch).acquire("manual")
                if lease is None:
                    continue
                try:
                    with lease.bind():
                        await self._run_queued(runner, row)
                finally:
                    lease.release()

    async def _run_queued(self, runner, row):
        """Caller holds the per-job gate and, when available, admission."""
        left_to_hub, job = getattr(runner, "left_to_hub", None), self.store.get(row["job_id"])
        if left_to_hub is not None and job is not None and left_to_hub(job):
            return      # stays queued for the hub, which has what this process lacks (H452)
        origin = self.claim(row["id"])
        if not origin:
            current = self.get(row["id"])
            if current and current["status"] == "cancelled":
                self.state(row["id"], "cancelled", reason=current["reason"])
            return
        # A policy first run is checked again when it comes to run (H687):
        # the job may have changed, or quiet hours or its first slot come.
        due = getattr(runner, "first_run_due", None)
        if origin == "first_run" and due is not None:
            still, why = due(row["job_id"])
            if not still:
                self.state(row["id"], "cancelled", reason=f"first run no longer due: {why}")
                return
        try:
            # A first run obeys pause like a cron slot; only the owner's own
            # ▶ now runs a paused job (H687).
            run = await runner._fire_once(
                row["job_id"], force=origin == "manual", expected_identity=row["fingerprint"]
            )
        except BaseException as exc:
            self.state(
                row["id"],
                "unknown",
                reason="execution interrupted after claim; not replayed",
            )
            if not isinstance(exc, Exception):
                raise
            return
        if self.store.get(row["job_id"]) is None:
            self.state(
                row["id"],
                "unknown",
                reason="job deleted during execution; effects not replayed",
                run=run.as_dict(),
            )
            return
        self.state(
            row["id"],
            "waiting" if run.status == "pending" else "completed",
            run=run.as_dict(),
        )
