"""Durable, per-target scheduled text delivery receipts."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime

from .jobs_dispatch import identity

MAX_TEXT_BYTES = 1_048_576
MAX_PAYLOAD_BYTES = 64 * 1_048_576
MAX_OPEN = 8_192
MAX_OPEN_PER_JOB = 2_048
MAX_TERMINAL_PER_JOB = 200
MAX_TERMINAL = 10_000
_SUMMARY = ("SELECT id,run_id,job_id,target,binding,revision,status,created_at,"
            "attempts,held_id,requested,resolved_from,route,'' AS text FROM job_deliveries ")
#: H455: what the job's list asked for, why this place was chosen and its name for the owner.
#: NULL in a receipt written before they were kept.
_ROUTE_COLUMNS = ("requested", "resolved_from", "route")


def _view(row):
    return dict(row) if row is not None else None


class DeliveryCapacity(ValueError):
    """The retained delivery queue needs owner review before accepting more."""


class JobDeliveries:
    def __init__(self, store):
        self.store = store
        with store._lock, store._conn:
            store._conn.execute("BEGIN IMMEDIATE")
            store._conn.execute("""CREATE TABLE IF NOT EXISTS job_deliveries (
                id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL,
                job_id TEXT NOT NULL, target TEXT NOT NULL, binding TEXT NOT NULL,
                job_created_at TEXT NOT NULL, fingerprint TEXT NOT NULL,
                revision TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, text TEXT NOT NULL,
                text_hash TEXT NOT NULL, was_held INTEGER NOT NULL DEFAULT 0,
                held_id INTEGER UNIQUE, requested TEXT, resolved_from TEXT, route TEXT,
                UNIQUE(run_id,target))""")
            columns = {row[1] for row in store._conn.execute("PRAGMA table_info(job_deliveries)")}
            for name in _ROUTE_COLUMNS:
                if name not in columns:
                    store._conn.execute(f"ALTER TABLE job_deliveries ADD COLUMN {name} TEXT")
            store._conn.execute(
                "CREATE INDEX IF NOT EXISTS job_deliveries_job ON job_deliveries(job_id,id)"
            )
            store._conn.execute(
                "CREATE INDEX IF NOT EXISTS job_deliveries_status ON job_deliveries(status,id)"
            )
            store._conn.execute("""CREATE INDEX IF NOT EXISTS job_deliveries_payload
                ON job_deliveries(status,LENGTH(CAST(text AS BLOB)))""")
        self.quarantine_legacy()

    def quarantine_legacy(self) -> int:
        """Move old untracked holds into review without making them sendable."""
        s = self.store
        with s._lock, s._conn:
            s._conn.execute("BEGIN IMMEDIATE")
            rows = s._conn.execute("""SELECT h.* FROM job_held h
                LEFT JOIN job_deliveries d ON d.held_id=h.id WHERE d.id IS NULL
                ORDER BY h.id""").fetchall()
            for row in rows:
                target = (row["channel"] or "telegram").strip().lower() or "telegram"
                if len(target) > 80:
                    target = "legacy"
                job = s._conn.execute("SELECT * FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
                text = row["text"]
                s._conn.execute("""INSERT INTO job_deliveries
                    (run_id,job_id,target,binding,job_created_at,fingerprint,revision,status,
                     created_at,attempts,text,text_hash,was_held,held_id)
                    VALUES(?,?,?,?,?,?,?,'unknown',?,0,?,?,1,?)""",
                    (-row["id"], row["job_id"], target, hashlib.sha256(
                        f"legacy:{row['id']}".encode()).hexdigest(),
                     job["created_at"] if job else "", identity(s._row_to_job(job)) if job else "",
                     secrets.token_hex(16), row["created_at"], text,
                     hashlib.sha256(text.encode()).hexdigest(), row["id"]),
                )
                s._conn.execute("DELETE FROM job_held WHERE id=?", (row["id"],))
            return len(rows)

    @staticmethod
    def delete_locked(conn, job_id):
        """Revoke receipts inside JobStore's job-deletion transaction."""
        conn.execute("DELETE FROM job_deliveries WHERE job_id=?", (str(job_id),))

    def prepare(self, job, run_id: int, text: str, targets: dict[str, str], *, held=False,
                routes: dict[str, tuple[str, str, str]] | None = None) -> list[dict]:
        if type(run_id) is not int or run_id <= 0:
            raise ValueError("invalid delivery run")
        if type(text) is not str or not text:
            raise ValueError("invalid delivery text")
        try:
            text_bytes = len(text.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise ValueError("invalid delivery text") from exc
        if text_bytes > MAX_TEXT_BYTES:
            raise ValueError("invalid delivery text")
        if type(targets) is not dict or not targets:
            raise ValueError("delivery targets required")
        if any(type(target) is not str or not target or len(target) > 80 or
               type(binding) is not str or len(binding) != 64 or
               any(c not in "0123456789abcdef" for c in binding)
               for target, binding in targets.items()):
            raise ValueError("invalid delivery target binding")
        if type(held) is not bool:
            raise ValueError("invalid delivery hold")
        s = self.store
        with s._lock, s._conn:
            s._conn.execute("BEGIN IMMEDIATE")
            row = s._conn.execute("SELECT * FROM jobs WHERE id=?", (job.id,)).fetchone()
            if row is None:
                raise ValueError("delivery job unavailable")
            live = s._row_to_job(row)
            fingerprint = identity(live)
            if live.created_at != job.created_at or fingerprint != identity(job):
                raise ValueError("delivery job changed")
            run = s._conn.execute(
                "SELECT 1 FROM job_runs WHERE id=? AND job_id=?", (run_id, job.id)
            ).fetchone()
            if run is None:
                raise ValueError("delivery run unavailable")
            existing = s._conn.execute(
                "SELECT * FROM job_deliveries WHERE run_id=? ORDER BY id", (run_id,)
            ).fetchall()
            digest = hashlib.sha256(text.encode()).hexdigest()
            if existing:
                if (len(existing) != len(targets) or
                    any(r["job_id"] != job.id or r["job_created_at"] != live.created_at or
                        r["fingerprint"] != fingerprint or r["target"] not in targets or
                        r["binding"] != targets[r["target"]] or r["text_hash"] != digest or
                        bool(r["was_held"]) != held for r in existing)):
                    raise ValueError("delivery run already prepared differently")
                return [_view(r) for r in existing]
            total = s._conn.execute(
                "SELECT COUNT(*) FROM job_deliveries WHERE status IN ('unsent','held','sending','unknown')"
            ).fetchone()[0]
            per_job = s._conn.execute(
                "SELECT COUNT(*) FROM job_deliveries WHERE job_id=? AND status IN ('unsent','held','sending','unknown')",
                (job.id,),
            ).fetchone()[0]
            if total + len(targets) > MAX_OPEN or per_job + len(targets) > MAX_OPEN_PER_JOB:
                raise DeliveryCapacity("delivery capacity reached")
            payload_bytes = s._conn.execute("""SELECT COALESCE(SUM(LENGTH(CAST(text AS BLOB))),0)
                FROM job_deliveries WHERE status IN ('unsent','held','sending','unknown')""").fetchone()[0]
            if payload_bytes + len(targets) * text_bytes > MAX_PAYLOAD_BYTES:
                raise DeliveryCapacity("delivery payload capacity reached")
            now = datetime.now(UTC).isoformat()
            for target, binding in targets.items():
                held_id = None
                if held:
                    held_id = s._conn.execute(
                        "INSERT INTO job_held(job_id,text,channel,created_at) VALUES(?,?,?,?)",
                        (job.id, text, target, now),
                    ).lastrowid
                s._conn.execute("""INSERT INTO job_deliveries
                    (run_id,job_id,target,binding,job_created_at,fingerprint,revision,status,
                     created_at,attempts,text,text_hash,was_held,held_id,requested,resolved_from,route)
                    VALUES(?,?,?,?,?,?,?,?,?,0,?,?,?,?,?,?,?)""",
                    (run_id, job.id, target, binding, live.created_at, fingerprint,
                     secrets.token_hex(16), "held" if held else "unsent", now, text,
                     digest, int(held), held_id, *(routes or {}).get(target, (None, None, None))),
                )
            return [_view(r) for r in s._conn.execute(
                "SELECT * FROM job_deliveries WHERE run_id=? ORDER BY id", (run_id,)
            )]

    def get(self, receipt_id: int) -> dict | None:
        with self.store._lock:
            return _view(self.store._conn.execute(
                _SUMMARY + "WHERE id=?", (receipt_id,)
            ).fetchone())

    def of_run(self, run_id: int) -> list[dict]:
        with self.store._lock:
            return [_view(row) for row in self.store._conn.execute(
                _SUMMARY + "WHERE run_id=? ORDER BY id", (run_id,)).fetchall()]

    def reroute(self, receipt_id: int, revision: str, *, binding: str, resolved_from: str, route: str) -> dict:
        """Give an unsent receipt its fallback place. The attempt that proved the first one
        gone stays counted."""
        s = self.store
        with s._lock, s._conn:
            s._conn.execute("BEGIN IMMEDIATE")
            changed = s._conn.execute(
                "UPDATE job_deliveries SET binding=?,resolved_from=?,route=?,revision=? "
                "WHERE id=? AND revision=? AND status='unsent'",
                (binding, resolved_from, route, secrets.token_hex(16), receipt_id, revision),
            ).rowcount
            if changed != 1:
                raise ValueError("delivery receipt changed")
            return _view(s._conn.execute("SELECT * FROM job_deliveries WHERE id=?", (receipt_id,)).fetchone())

    def preview(self, receipt_id: int) -> dict | None:
        with self.store._lock:
            row = self.store._conn.execute(
                "SELECT revision,text FROM job_deliveries WHERE id=? "
                "AND status IN ('unsent','held','unknown','sending')",
                (receipt_id,),
            ).fetchone()
            return dict(row) if row else None

    def by_hold(self, held_id: int) -> dict | None:
        with self.store._lock:
            return _view(self.store._conn.execute(
                _SUMMARY + "WHERE held_id=?", (held_id,)
            ).fetchone())

    def list(self, *, job_id=None, limit=100, open_only=False, before=None) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 101:
            raise ValueError("delivery limit must be 1-101")
        if before is not None and (type(before) is not int or before <= 0):
            raise ValueError("invalid delivery cursor")
        with self.store._lock:
            rows = self.store._conn.execute(
                _SUMMARY + "WHERE (:job IS NULL OR job_id=:job) AND (:before IS NULL OR id<:before) "
                "AND (:all_states OR status IN ('unsent','held','sending','unknown')) "
                "ORDER BY id DESC LIMIT :limit",
                {"job": job_id, "before": before, "all_states": not open_only, "limit": limit},
            ).fetchall()
        return [_view(row) for row in rows]

    def open_count(self, job_id) -> int:
        with self.store._lock:
            return self.store._conn.execute(
                "SELECT COUNT(*) FROM job_deliveries WHERE job_id=? "
                "AND status IN ('unsent','unknown','sending')", (str(job_id),)
            ).fetchone()[0]

    def claim(self, receipt_id: int, revision: str) -> dict:
        s = self.store
        with s._lock, s._conn:
            s._conn.execute("BEGIN IMMEDIATE")
            row = s._conn.execute("SELECT * FROM job_deliveries WHERE id=?", (receipt_id,)).fetchone()
            if row is None or row["revision"] != revision or row["status"] not in ("unsent", "held"):
                raise ValueError("delivery receipt changed")
            live = s._conn.execute("SELECT * FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
            if (live is None or live["created_at"] != row["job_created_at"] or
                identity(s._row_to_job(live)) != row["fingerprint"]):
                raise ValueError("delivery job changed")
            if row["status"] == "held":
                held_row = s._conn.execute(
                    "SELECT job_id,text,channel FROM job_held WHERE id=?", (row["held_id"],)
                ).fetchone()
                if (held_row is None or held_row["job_id"] != row["job_id"] or
                    held_row["text"] != row["text"] or held_row["channel"] != row["target"]):
                    raise ValueError("delivery hold unavailable")
            new_revision = secrets.token_hex(16)
            changed = s._conn.execute(
                "UPDATE job_deliveries SET status='sending',revision=?,attempts=attempts+1 "
                "WHERE id=? AND revision=? AND status IN ('unsent','held')",
                (new_revision, receipt_id, revision),
            ).rowcount
            if changed != 1:
                raise ValueError("delivery receipt changed")
            if row["held_id"] is not None:
                s._conn.execute("DELETE FROM job_held WHERE id=?", (row["held_id"],))
            return _view(s._conn.execute(
                "SELECT * FROM job_deliveries WHERE id=?", (receipt_id,)
            ).fetchone())

    def settle(self, receipt_id: int, revision: str, status: str) -> dict:
        if status not in ("sent", "unknown", "unsent"):
            raise ValueError("invalid delivery status")
        s = self.store
        with s._lock, s._conn:
            s._conn.execute("BEGIN IMMEDIATE")
            new_revision = secrets.token_hex(16)
            changed = s._conn.execute(
                "UPDATE job_deliveries SET status=?,revision=?,text=CASE WHEN ?='sent' THEN '' ELSE text END "
                "WHERE id=? AND revision=? AND status='sending'",
                (status, new_revision, status, receipt_id, revision),
            ).rowcount
            if changed != 1:
                raise ValueError("delivery receipt changed")
            if status == "sent":
                self._prune_locked(s._conn, receipt_id)
            return _view(s._conn.execute(
                "SELECT * FROM job_deliveries WHERE id=?", (receipt_id,)
            ).fetchone())

    def acknowledge(self, receipt_id: int, revision: str) -> dict:
        s = self.store
        with s._lock, s._conn:
            s._conn.execute("BEGIN IMMEDIATE")
            row = s._conn.execute("SELECT held_id FROM job_deliveries WHERE id=? AND revision=? "
                                  "AND status IN ('unsent','held','unknown','sending')",
                                  (receipt_id, revision)).fetchone()
            if row is None:
                raise ValueError("delivery receipt changed")
            s._conn.execute(
                "UPDATE job_deliveries SET status='acknowledged',revision=?,text='' WHERE id=?",
                (secrets.token_hex(16), receipt_id),
            )
            if row["held_id"] is not None:
                s._conn.execute("DELETE FROM job_held WHERE id=?", (row["held_id"],))
            self._prune_locked(s._conn, receipt_id)
            return _view(s._conn.execute(
                "SELECT * FROM job_deliveries WHERE id=?", (receipt_id,)
            ).fetchone())

    @staticmethod
    def _prune_locked(conn, keep_id):
        # Terminal records have no payload; open records are never silently discarded.
        conn.execute("""DELETE FROM job_deliveries WHERE id != ? AND status IN ('sent','acknowledged')
            AND id NOT IN (SELECT id FROM job_deliveries WHERE status IN ('sent','acknowledged')
                           ORDER BY id DESC LIMIT ?)""", (keep_id, MAX_TERMINAL))
        conn.execute("""DELETE FROM job_deliveries WHERE id != ? AND status IN ('sent','acknowledged')
            AND id NOT IN (SELECT id FROM job_deliveries AS newer WHERE newer.job_id=job_deliveries.job_id
                           AND newer.status IN ('sent','acknowledged') ORDER BY id DESC LIMIT ?)""",
                     (keep_id, MAX_TERMINAL_PER_JOB))
