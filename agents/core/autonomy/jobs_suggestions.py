"""Suggested automations: Nerva offers a filled-in blueprint, the owner decides once (H458).

A suggestion proposes and never schedules. Its row is the memory of the decision: accepting
moves it in the same transaction that inserts the job, so two windows, two processes or the
app and Telegram end with one job; a dismissed or accepted key is never offered again, also
after its job is deleted. Scheduling the same blueprint by hand settles its suggestion too.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, NamedTuple

from .jobs import BLUEPRINTS, instantiate_blueprint, resolve_schedule, utc_now
from .jobs_blueprints import deep_link, slash_form

#: Suggestions waiting at one time. The next one is offered after a decision.
MAX_PENDING = 5


class Starter(NamedTuple):
    key: str
    blueprint: str
    params: dict[str, Any]


#: What a new profile is offered. Each works with no edits.
STARTERS = (
    Starter("morning_brief", "morning_brief", {}),
    Starter("inbox_watch", "inbox_watch", {}),
    Starter("weekly_review", "weekly_review", {}),
    Starter("habit_reminder", "habit_reminder", {}),
)


class SuggestionConflict(ValueError):
    """The decision cannot be applied; the text says why and what to do instead."""


class SuggestionSettled(Exception):
    """Another window decided first; the row says how."""


class JobSuggestions:
    def __init__(self, store):
        self.store = store
        with store._lock, store._conn:
            store._conn.execute("""CREATE TABLE IF NOT EXISTS job_suggestions (
                profile TEXT NOT NULL, dedup_key TEXT NOT NULL, blueprint TEXT NOT NULL,
                params TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL,
                decided_at TEXT, job_id TEXT, PRIMARY KEY(profile, dedup_key))""")

    def _rows_locked(self):
        s = self.store
        return {row["dedup_key"]: row for row in s._conn.execute(
            "SELECT * FROM job_suggestions WHERE profile=? ORDER BY rowid", (s.profile,))}

    def _offer_starters(self) -> None:
        """Add the starters that were never offered, up to the cap. Writes nothing otherwise."""
        s = self.store
        with s._lock:
            rows = self._rows_locked()
        pending = sum(row["state"] == "pending" for row in rows.values())
        if pending >= MAX_PENDING or all(starter.key in rows for starter in STARTERS):
            return
        with s._lock, s._conn:
            s._conn.execute("BEGIN IMMEDIATE")
            rows = self._rows_locked()
            pending = sum(row["state"] == "pending" for row in rows.values())
            for key, blueprint, params in STARTERS:
                if key in rows or pending >= MAX_PENDING:
                    continue
                own = s._conn.execute("SELECT id FROM jobs WHERE blueprint=? ORDER BY created_at LIMIT 1",
                                      (blueprint,)).fetchone()
                now = utc_now()
                s._conn.execute("INSERT INTO job_suggestions VALUES (?,?,?,?,?,?,?,?)",
                                (s.profile, key, blueprint, json.dumps(params), "accepted" if own else "pending",
                                 now, now if own else None, own["id"] if own else None))
                pending += own is None

    def _view(self, row) -> dict | None:
        """The suggestion exactly as accepting it would schedule it. None when this version's
        catalog no longer has it in that form."""
        params, zone = json.loads(row["params"]), self.store._schedule_zone()
        try:
            name, schedule_text, action = instantiate_blueprint(row["blueprint"], params)
        except ValueError:
            return None
        spec = BLUEPRINTS[row["blueprint"]]
        shown = {"name": name, "schedule_text": schedule_text, "cron": resolve_schedule(schedule_text, zone=zone)[0],
                 "timezone": str(zone), "action": action}
        return {"key": row["dedup_key"], "blueprint": row["blueprint"], "description": spec["description"],
                "params": params, **shown, "created_at": row["created_at"],
                "slash": slash_form(row["blueprint"], spec, params),
                "link": deep_link(row["blueprint"], spec, params),
                "revision": hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()[:32]}

    def list(self) -> list[dict]:
        self._offer_starters()
        s = self.store
        with s._lock:
            rows = [row for row in self._rows_locked().values() if row["state"] == "pending"]
        return [view for row in rows if (view := self._view(row)) is not None]

    def row(self, key: str) -> dict:
        self._offer_starters()
        with self.store._lock:
            row = self._rows_locked().get(key)
        if row is None:
            raise KeyError(key)
        return dict(row)

    def view(self, key: str) -> dict | None:
        return self._view(self.row(key))

    def dismiss(self, key: str) -> None:
        """Never offer *key* again. Dismissing twice is the same decision."""
        s = self.store
        self.row(key)
        with s._lock, s._conn:
            s._conn.execute("UPDATE job_suggestions SET state='dismissed', decided_at=? "
                            "WHERE profile=? AND dedup_key=? AND state='pending'", (utc_now(), s.profile, key))
        row = self.row(key)
        if row["state"] != "dismissed":
            raise SuggestionConflict(f"Already accepted as job {row['job_id']}. Pause or delete that job instead.")

    def claim_locked(self, key: str) -> None:
        """Inside the job insert's transaction: the suggestion must still be waiting."""
        s = self.store
        if s._conn.execute("SELECT 1 FROM job_suggestions WHERE profile=? AND dedup_key=? AND state='pending'",
                           (s.profile, key)).fetchone() is None:
            raise SuggestionSettled(key)

    def settle_locked(self, job_id: str, *, blueprint: str | None, key: str | None) -> None:
        """Inside the job insert's transaction: this job answers the suggestion it came from,
        or, when the owner scheduled the blueprint on their own, every one of that blueprint."""
        s = self.store
        if key is not None:
            s._conn.execute("UPDATE job_suggestions SET state='accepted', decided_at=?, job_id=? "
                            "WHERE profile=? AND state='pending' AND dedup_key=?",
                            (utc_now(), job_id, s.profile, key))
        else:
            s._conn.execute("UPDATE job_suggestions SET state='accepted', decided_at=?, job_id=? "
                            "WHERE profile=? AND state='pending' AND blueprint=?",
                            (utc_now(), job_id, s.profile, blueprint))
