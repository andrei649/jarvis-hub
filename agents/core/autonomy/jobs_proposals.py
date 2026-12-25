"""Owner review of scheduled work. A decision and its job write commit together."""
from __future__ import annotations

import json
import secrets
import time

from .jobs import (
    MAX_NAME,
    instantiate_blueprint,
    resolve_schedule,
    run_at,
    utc_now,
    validate_action,
)
from .jobs_guard import guard_job

MAX_PENDING = 32
#: What the chat may ask for on an existing job. Each waits for the owner's decision.
CHANGES = ("edit", "pause", "resume", "remove", "run")
#: Who proposed a blueprint the owner filled in themselves. No agent's id has a space.
OWNER = "the owner"
#: Where its result goes (``deliver`` of the proposal).
OWNER_CHANNEL = "owner"
#: A blueprint half filled in from a chat is kept this long after the last answer.
DRAFT_SECONDS = 3600


class ProposalConflict(ValueError):
    """Public guidance that never quotes saved job content."""

    @property
    def public_reason(self):
        return str(self)


def _review(job):
    from .jobs_text import text_targets

    kind = job.action["type"]
    delivery = None
    if "media_ids" in job.action:
        delivery = ["telegram"]
    elif kind == "ask" and not job.action.get("deliver", True):
        delivery = []
    elif kind in {"ask", "remind", "brief"}:
        delivery = text_targets(job.options, job.action.get("channel") if kind == "remind" else None)
    # Ignore ordinary run activity unless it changes whether the task can run.
    return {"delivery": delivery, **{key: getattr(job, key) for key in (
        "name", "schedule_text", "cron", "action", "options", "enabled", "paused_reason", "created_at", "runnable",
    )}}


class JobProposals:
    def __init__(self, store):
        self.store = store
        with store._lock, store._conn:
            store._conn.execute("""CREATE TABLE IF NOT EXISTS job_proposals (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, details TEXT NOT NULL,
                created_at TEXT NOT NULL, UNIQUE(profile, details))""")
            store._conn.execute("""CREATE TABLE IF NOT EXISTS job_change_receipts (
                profile TEXT NOT NULL, id TEXT NOT NULL, job_id TEXT NOT NULL,
                operation TEXT NOT NULL, complete INTEGER NOT NULL,
                PRIMARY KEY(profile, id))""")
            store._conn.execute("""CREATE TABLE IF NOT EXISTS job_blueprint_drafts (
                profile TEXT NOT NULL, session TEXT NOT NULL, blueprint TEXT NOT NULL,
                params TEXT NOT NULL, expires_at REAL NOT NULL, PRIMARY KEY(profile, session))""")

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

    def match(self, reference):
        """The pending proposals whose id starts with *reference*."""
        return [row for row in self.list() if row["id"].startswith(reference)]

    def settled(self, reference):
        """``(id, operation)`` of accepted proposals whose id starts with *reference*; the
        operation is None for one that made a job."""
        s, size = self.store, len(reference)
        with s._lock:
            made = s._conn.execute("SELECT payload_hash FROM job_create_keys WHERE profile=? "
                                   "AND length(payload_hash)=32 AND substr(payload_hash,1,?)=?",
                                   (s.profile, size, reference)).fetchall()
            changed = s._conn.execute("SELECT id, operation FROM job_change_receipts WHERE profile=? "
                                      "AND substr(id,1,?)=?", (s.profile, size, reference)).fetchall()
        return [(row[0], None) for row in made] + [(row[0], row[1]) for row in changed]

    # ── a blueprint being filled in, one per conversation ──

    def draft(self, session):
        """The blueprint and the answers so far, or None. ``expired`` marks one left too long:
        it is given once, so the owner can be told, and forgotten."""
        s = self.store
        with s._lock, s._conn:
            row = s._conn.execute("SELECT * FROM job_blueprint_drafts WHERE profile=? AND session=?",
                                  (s.profile, session)).fetchone()
            if row is None:
                return None
            expired = row["expires_at"] <= time.time()
            if expired:
                s._conn.execute("DELETE FROM job_blueprint_drafts WHERE profile=? AND expires_at<=?",
                                (s.profile, time.time()))
        return {"blueprint": row["blueprint"], "params": json.loads(row["params"]), "expired": expired}

    def save_draft(self, session, blueprint, params):
        s = self.store
        with s._lock, s._conn:
            s._conn.execute("DELETE FROM job_blueprint_drafts WHERE profile=? AND expires_at<=?",
                            (s.profile, time.time()))
            s._conn.execute("INSERT OR REPLACE INTO job_blueprint_drafts VALUES (?,?,?,?,?)",
                            (s.profile, session, blueprint, json.dumps(params), time.time() + DRAFT_SECONDS))

    def drop_draft(self, session):
        s = self.store
        with s._lock, s._conn:
            return s._conn.execute("DELETE FROM job_blueprint_drafts WHERE profile=? AND session=?",
                                   (s.profile, session)).rowcount == 1

    def propose(self, blueprint, params, *, agent):
        return self._save(self.check(blueprint, params, agent=agent))

    def check(self, blueprint, params, *, agent):
        """What a proposal of this blueprint would hold, or ValueError. Nothing is saved."""
        if not isinstance(blueprint, str) or not isinstance(params, dict):
            raise ValueError("provide a template name and its parameters")
        name, schedule, action = instantiate_blueprint(blueprint, params)
        if len(schedule) > 200 or action.get("type") not in {"remind", "brief", "ask"}:
            raise ValueError("unsupported proposal action or schedule")
        # What the owner filled in delivers like the same blueprint sent in one line.
        own = agent == OWNER
        if not own:
            # The editor changes options.deliver. A second switch here would silently
            # override a later, explicit change of destination.
            action.pop("deliver", None)
        options = {} if own else {"deliver": []}
        errors = validate_action(action, options)
        if errors:
            raise ValueError("; ".join(errors))
        guard_job(action, options)
        s = self.store
        zone = s._schedule_zone()
        cron, _ = resolve_schedule(schedule, zone=zone)
        return {"blueprint": blueprint, "name": name, "agent": agent, "schedule_text": schedule,
                "cron": cron, "timezone": str(zone), "action": action, **({"deliver": OWNER_CHANNEL} if own else {})}

    def propose_change(self, operation, target, changes, *, agent):
        if not isinstance(target, str) or not target.strip():
            raise ProposalConflict("Provide the exact job name or ID from Scheduled jobs.")
        if operation not in CHANGES or not isinstance(changes, dict):
            raise ProposalConflict("Choose edit, pause, resume, remove or run.")
        if (bool(changes) != (operation == "edit") or changes.keys() - {"name", "schedule_text", "message", "prompt"}
                or any(not isinstance(v, str) or not v.strip() for v in changes.values())):
            raise ProposalConflict("Provide text changes for edit only. Leave changes empty for every other operation.")
        target = target.strip()
        job = self.store.get(target)
        if job is None:
            matches = [j for j in self.store.list() if j.name.casefold() == target.casefold()]
            if len(matches) != 1:
                raise ProposalConflict("No unique match. Ask for the job ID shown in Scheduled jobs.")
            job = matches[0]
        if operation == "pause" and job.paused_reason:
            raise ProposalConflict("Already paused. Check Scheduled jobs.")
        if operation == "resume" and job.enabled and not job.paused_reason:
            raise ProposalConflict("Not paused. Check Scheduled jobs.")
        if operation in ("resume", "run") and not job.has_attempt:
            raise ProposalConflict("It has no attempts left. Suggest a new time instead.")
        name = " ".join(changes.get("name", job.name).split())
        schedule = changes.get("schedule_text", job.schedule_text).strip()
        if len(name) > MAX_NAME or ("schedule_text" in changes and len(schedule) > 200):
            raise ProposalConflict("Shorten the proposed name or schedule.")
        action = dict(job.action)
        for field, kind in (("message", "remind"), ("prompt", "ask")):
            if field in changes:
                if action.get("type") != kind:
                    raise ProposalConflict("Use message for a reminder or prompt for an agent task.")
                action[field] = changes[field]
        if action != job.action:
            if "media_ids" in job.action:
                raise ProposalConflict("Review attachments and their destination in the job editor.")
            errors = validate_action(action, job.options)
            if errors:
                raise ValueError("; ".join(errors))
            guard_job(action, job.options)
        zone = self.store._schedule_zone()
        cron = resolve_schedule(schedule, zone=zone)[0] if "schedule_text" in changes else job.cron
        if operation == "edit" and (name, schedule, cron, action) == (job.name, job.schedule_text, job.cron, job.action):
            raise ProposalConflict("No change to review.")
        return self._save({"operation": operation, "job_id": job.id, "before": _review(job),
                           "blueprint": job.blueprint, "name": name, "agent": agent, "schedule_text": schedule,
                           "cron": cron, "timezone": str(zone), "action": action})

    def _save(self, details):
        agent = details["agent"]
        if not isinstance(agent, str) or not agent.strip() or len(agent) > 80:
            raise ValueError("a proposal needs its originating agent")
        s = self.store
        encoded = json.dumps(details, sort_keys=True)
        with s._lock, s._conn:
            s._conn.execute("BEGIN IMMEDIATE")
            if "job_id" in details:
                current = s._get_locked(details["job_id"])
                if current is None or _review(current) != details["before"]:
                    raise ProposalConflict("The job changed. Request a new suggestion.")
            existing = s._conn.execute("SELECT * FROM job_proposals WHERE profile=? AND details=?",
                                       (s.profile, encoded)).fetchone()
            if existing:
                return self._view(existing)
            count = s._conn.execute("SELECT COUNT(*) FROM job_proposals WHERE profile=?", (s.profile,)).fetchone()[0]
            if count >= MAX_PENDING:
                raise ValueError("review pending proposals in Scheduled jobs before suggesting another")
            proposal_id, created = secrets.token_hex(16), utc_now()
            # Older versions accept only hex creation IDs. Never let a downgrade
            # mistake a change for a request to create a second job.
            if "job_id" in details:
                proposal_id = "change-" + proposal_id
            s._conn.execute("INSERT INTO job_proposals (id,profile,details,created_at) VALUES (?,?,?,?)",
                            (proposal_id, s.profile, encoded, created))
        return {"id": proposal_id, "created_at": created, **details}

    def claim_change_locked(self, proposal, current, cron):
        """Consume exactly the reviewed configuration inside the job write transaction."""
        if not self.consume_locked(proposal["id"]):
            raise KeyError(proposal["id"])
        if current.id != proposal["job_id"] or _review(current) != proposal["before"]:
            raise ProposalConflict("The job changed. Dismiss this suggestion and request a new one.")
        if str(self.store._schedule_zone()) != proposal["timezone"] or cron != proposal["cron"]:
            raise ProposalConflict("The schedule or time zone changed. Request a new suggestion.")
        self.store._conn.execute("INSERT INTO job_change_receipts VALUES (?, ?, ?, ?, 0)",
                                 (self.store.profile, proposal["id"], current.id, proposal["operation"]))

    def _decide(self, proposal):
        """Consume the reviewed decision and write what it changes, in one transaction."""
        s, operation = self.store, proposal["operation"]
        with s._lock, s._conn:
            s._conn.execute("BEGIN IMMEDIATE")
            current = s._get_locked(proposal["job_id"])
            if current is None:
                raise ProposalConflict("The job was deleted.")
            self.claim_change_locked(proposal, current, current.cron)
            if operation == "pause":
                s._conn.execute("UPDATE jobs SET paused_reason=?, updated_at=? WHERE id=?",
                                ("paused by the owner", utc_now(), current.id))
            elif operation == "resume":
                s._conn.execute("UPDATE jobs SET paused_reason=NULL, consecutive_failures=0, enabled=1, "
                                "updated_at=? WHERE id=?", (utc_now(), current.id))
            elif operation == "remove":
                s.delete_locked(current.id)
                return None
            return s._get_locked(current.id)

    def apply_change(self, runner, proposal_id, operation):
        proposal = self.get(proposal_id)
        s = self.store
        if not proposal:
            replay = self._replay_change(proposal_id, operation)
            if replay is None:
                raise KeyError(proposal_id)
            return replay
        if operation not in CHANGES or proposal.get("operation") != operation:
            raise ProposalConflict("Review the requested operation again.")
        if operation == "run":
            from .. import safe_mode

            if safe_mode.enabled():
                # As POST /api/jobs/{id}/run: queued now, it would run unasked on the next start.
                raise ProposalConflict("Jobs do not run in safe mode. Restart the hub without it first.")
        try:
            if operation != "edit":
                job = self._decide(proposal)
                runner.after_change(operation, proposal["job_id"], job, key=proposal_id)
            else:
                before = proposal["before"]
                fields = {k: proposal[k] for k in ("name", "action") if proposal[k] != before[k]}
                if any(proposal[k] != before[k] for k in ("cron", "schedule_text")):
                    at = run_at(proposal["cron"])
                    fields["schedule_text"] = at.isoformat() if at else proposal["schedule_text"]
                if proposal["action"].get("type") == "ask":
                    runner._scheduled_agent(proposal["action"])
                job = runner.edit(proposal["job_id"], proposal=proposal, **fields)
            with s._lock, s._conn:
                s._conn.execute("UPDATE job_change_receipts SET complete=1 WHERE profile=? AND id=?",
                                (s.profile, proposal_id))
        except Exception:
            # A competing decision or failed scheduler setup can follow a committed write.
            replay = self._replay_change(proposal_id, operation)
            if replay is None:
                raise
            return replay
        return job, operation, False

    def _replay_change(self, proposal_id, operation):
        s = self.store
        with s._lock:
            row = s._conn.execute("SELECT * FROM job_change_receipts WHERE profile=? AND id=?",
                                  (s.profile, proposal_id)).fetchone()
            if row is None:
                return None
            if row["operation"] != operation:
                raise ProposalConflict("This decision was for a different operation.")
            job = s._get_locked(row["job_id"])
        if operation == "remove" and job is None and row["complete"]:
            return None, operation, True
        if job is None:
            raise ProposalConflict("The job was deleted after this decision.")
        if not row["complete"] and operation == "run":
            raise ProposalConflict("The run was not confirmed. Check the job's attempts before asking for another.")
        if not row["complete"]:
            raise ProposalConflict("The change was saved but scheduler setup is unconfirmed. Inspect Scheduled jobs.")
        return job, row["operation"], True

    def dismiss(self, proposal_id):
        s = self.store
        with s._lock, s._conn:
            return self.consume_locked(proposal_id)

    def consume_locked(self, proposal_id):
        s = self.store
        return s._conn.execute("DELETE FROM job_proposals WHERE profile=? AND id=?",
                               (s.profile, proposal_id)).rowcount == 1
