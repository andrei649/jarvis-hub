"""Pending owner decisions. Only the reviewed template can become a job."""
from __future__ import annotations

import json
import secrets

from .jobs import instantiate_blueprint, resolve_schedule, utc_now, validate_action
from .jobs_guard import guard_job

MAX_PENDING = 32


class JobProposals:
    def __init__(self, store):
        self.store = store
        with store._lock, store._conn:
            store._conn.execute("""CREATE TABLE IF NOT EXISTS job_proposals (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, details TEXT NOT NULL,
                created_at TEXT NOT NULL, UNIQUE(profile, details))""")

    @staticmethod
    def _view(row):
        return {"id": row["id"], "created_at": row["created_at"], **json.loads(row["details"])}

    def list(self):
        s = self.store
        with s._lock:
            rows = s._conn.execute("SELECT * FROM job_proposals WHERE profile=? ORDER BY created_at, id",
                                   (s.profile,)).fetchall()
        return [self._view(row) for row in rows]

    def get(self, proposal_id):
        s = self.store
        with s._lock:
            row = s._conn.execute("SELECT * FROM job_proposals WHERE profile=? AND id=?",
                                  (s.profile, proposal_id)).fetchone()
        return self._view(row) if row else None

    def propose(self, blueprint, params, *, agent):
        if not isinstance(agent, str) or not agent.strip() or len(agent) > 80:
            raise ValueError("a proposal needs its originating agent")
        if not isinstance(blueprint, str) or not isinstance(params, dict):
            raise ValueError("provide a template name and its parameters")
        name, schedule, action = instantiate_blueprint(blueprint, params)
        if len(schedule) > 200 or action.get("type") not in {"remind", "brief", "ask"}:
            raise ValueError("unsupported proposal action or schedule")
        # The editor changes options.deliver. A second switch here would silently
        # override a later, explicit change of destination.
        action.pop("deliver", None)
        options = {"deliver": []}
        errors = validate_action(action, options)
        if errors:
            raise ValueError("; ".join(errors))
        guard_job(action, options)
        s = self.store
        zone = s._schedule_zone()
        cron, _ = resolve_schedule(schedule, zone=zone)
        details = {"blueprint": blueprint, "name": name, "agent": agent, "schedule_text": schedule,
                   "cron": cron, "timezone": str(zone), "action": action}
        encoded = json.dumps(details, sort_keys=True)
        with s._lock, s._conn:
            s._conn.execute("BEGIN IMMEDIATE")
            existing = s._conn.execute("SELECT * FROM job_proposals WHERE profile=? AND details=?",
                                       (s.profile, encoded)).fetchone()
            if existing:
                return self._view(existing)
            count = s._conn.execute("SELECT COUNT(*) FROM job_proposals WHERE profile=?", (s.profile,)).fetchone()[0]
            if count >= MAX_PENDING:
                raise ValueError("review pending proposals in Scheduled jobs before suggesting another")
            proposal_id, created = secrets.token_hex(16), utc_now()
            s._conn.execute("INSERT INTO job_proposals (id,profile,details,created_at) VALUES (?,?,?,?)",
                            (proposal_id, s.profile, encoded, created))
        return {"id": proposal_id, "created_at": created, **details}

    def dismiss(self, proposal_id):
        s = self.store
        with s._lock, s._conn:
            return self.consume_locked(proposal_id)

    def consume_locked(self, proposal_id):
        s = self.store
        return s._conn.execute("DELETE FROM job_proposals WHERE profile=? AND id=?",
                               (s.profile, proposal_id)).rowcount == 1
