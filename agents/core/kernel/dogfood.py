"""What the Action Kernel did, day by day: the evidence for making it the default.

docs/decisions/2026-09-01-action-kernel-default-rail.md asks for four weeks in a row with both
switches on, no false denial and no action around the kernel. ``KERNEL_METRICS`` starts again with
every process and cannot show that. While the hub runs, every decision, and every ten minutes that
it ran, are added to ``security/kernel_evidence.db``: kinds, reasons and counts, never a title or a
payload. The file begins with the first time both switches are on; from then on a day with one of
them off is evidence too.

``nerva kernel evidence`` prints :meth:`KernelEvidence.report`, with or without a running hub, and
``nerva kernel mark`` records what the owner found about a denial.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import threading
import time
from collections.abc import Iterable
from datetime import date, timedelta
from itertools import takewhile
from pathlib import Path

from agents.core import owner_clock
from agents.core.memory.private_db import ensure_private
from agents.core.paths import data_path
from agents.core.persistence.shared_file import one_writer, use_wal
from agents.core.security.log_redaction import scrub_record

from .flags import kernel_enabled, unified_action_api_enabled
from .metrics import KERNEL_METRICS

logger = logging.getLogger(__name__)

NEEDED_DAYS = 28
TICK_SECONDS = 600.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (day TEXT, slot INTEGER, both_on INTEGER, PRIMARY KEY (day, slot));
CREATE TABLE IF NOT EXISTS tally (day TEXT, kind TEXT, what TEXT, count INTEGER, PRIMARY KEY (day, kind, what));
CREATE TABLE IF NOT EXISTS denial (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, kind TEXT, reason TEXT,
    count INTEGER, first REAL, mark TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS unreviewed ON denial (day, kind, reason) WHERE mark = '';
"""


class KernelEvidence:
    """The stored evidence of one data folder. Equal denials of a day are one row until it is reviewed."""

    def __init__(self, path: str | Path | None = None, *, clock=None) -> None:
        self.path = Path(path or data_path("security", "kernel_evidence.db"))
        self.wait = 2.0  # seconds to wait for another process that writes
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._failed = False

    def _store(self, *, begin: bool = False) -> sqlite3.Connection | None:
        """The open store; None when there is none yet and this is not its beginning."""
        there = self.path.exists()
        if self._conn is not None and not there:  # removed while the hub ran
            self._close()
        if self._conn is None and (there or begin):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            ensure_private(self.path)
            conn = sqlite3.connect(self.path, timeout=self.wait, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                use_wal(conn, self.wait)
                conn.execute("PRAGMA synchronous=NORMAL")
                with one_writer(conn):
                    for statement in filter(str.strip, _SCHEMA.split(";")):
                        conn.execute(statement)
            except BaseException:
                conn.close()
                raise
            self._conn = conn
        return self._conn

    def _close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def close(self) -> None:
        with self._lock:
            self._close()

    def note(self, kind: str = "", what: str = "", reason: str = "") -> None:
        """The hub runs now and, with *what*, it decided this. Never raises: a decision does not wait for it."""
        both_on = kernel_enabled() and unified_action_api_enabled()
        now = self._clock()
        at = owner_clock.at(now)          # the owner's day, not the UTC one
        day = at.date().isoformat()
        try:
            with self._lock:
                store = self._store(begin=both_on)
                if store is None:
                    return
                store.execute(f"PRAGMA busy_timeout={int(self.wait * 1000)}")
                with one_writer(store):
                    store.execute(
                        "INSERT INTO seen VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET both_on = min(both_on, excluded.both_on)",
                        (day, (at.hour * 60 + at.minute) // 10, both_on))
                    if what:
                        store.execute("INSERT INTO tally VALUES (?, ?, ?, 1) ON CONFLICT DO UPDATE SET count = count + 1",
                                      (day, kind, what))
                    if what == "deny":
                        store.execute(
                            "INSERT INTO denial (day, kind, reason, count, first) VALUES (?, ?, ?, 1, ?)"
                            " ON CONFLICT (day, kind, reason) WHERE mark = '' DO UPDATE SET count = count + 1",
                            (day, kind, scrub_record(reason), now))
            self._failed = False
        except (OSError, sqlite3.Error) as exc:
            if not self._failed:  # once, not once per decision
                logger.warning("kernel evidence was not stored: %s", exc)
            self._failed = True

    def mark(self, ids: Iterable[int], mark: str) -> list[int]:
        """Record what the owner found about these denials: ``expected`` or ``wrong``. Returns the ids that exist."""
        with self._lock:
            store = self._store()
            if store is None:
                return []
            with one_writer(store):
                return [number for number in ids
                        if store.execute("UPDATE denial SET mark = ? WHERE id = ?", (mark, number)).rowcount]

    def report(self) -> dict | None:
        """Every day since the first, the days in a row that count, and every denial. None without evidence.

        A day counts when the hub ran with both switches on every time it was seen, no action went
        around the kernel and no denial of that day is marked wrong. A day without the hub ends the
        row, except today, which is not over.
        """
        with self._lock:
            store = self._store()
            if store is None:
                return None
            seen = {row["day"]: row for row in store.execute(
                "SELECT day, count(*) AS slots, min(both_on) AS both_on FROM seen GROUP BY day")}
            tally: dict[str, dict[str, int]] = {}
            for row in store.execute("SELECT day, what, sum(count) AS count FROM tally GROUP BY day, what"):
                tally.setdefault(row["day"], {})[row["what"]] = row["count"]
            around = {row["kind"]: row["count"] for row in store.execute(
                "SELECT kind, sum(count) AS count FROM tally WHERE what = 'ungoverned' GROUP BY kind ORDER BY kind")}
            denials = [dict(row) for row in store.execute("SELECT * FROM denial ORDER BY id")]
        if not seen:
            return None
        wrong = {row["day"] for row in denials if row["mark"] == "wrong"}
        today = owner_clock.at(self._clock()).date()
        day, days = date.fromisoformat(min(seen)), []
        while day <= max(today, date.fromisoformat(max(seen))):
            key, there = day.isoformat(), seen.get(day.isoformat())
            row = {"day": key, "hours": round(there["slots"] / 6, 1) if there else 0.0,
                   "switches": "no data" if there is None else "on" if there["both_on"] else "off"}
            row |= {what: tally.get(key, {}).get(what, 0) for what in ("grant", "queue", "deny", "ungoverned")}
            row["counts"] = row["switches"] == "on" and not row["ungoverned"] and key not in wrong
            days.append(row)
            day += timedelta(days=1)
        not_yet = days[-1]["switches"] == "no data" and days[-1]["day"] == today.isoformat()
        run = list(takewhile(lambda row: row["counts"], reversed(days[:-1] if not_yet else days)))
        since = run[-1]["day"] if run else None
        unreviewed = [row["day"] for row in denials if not row["mark"]]
        return {
            "needed": NEEDED_DAYS,
            "run": len(run),
            "since": since,
            "unreviewed": len(unreviewed),
            "ready": len(run) >= NEEDED_DAYS and not any(day >= since for day in unreviewed),
            "days": days,
            "around_the_kernel": around,
            "denials": denials,
        }


async def watch() -> None:
    """Keep the evidence of the running hub until this task is cancelled."""
    evidence = KernelEvidence()
    KERNEL_METRICS.evidence = evidence
    try:
        while True:
            evidence.note()
            await asyncio.sleep(TICK_SECONDS)
    finally:
        KERNEL_METRICS.evidence = None
        with contextlib.suppress(sqlite3.Error):
            evidence.close()


__all__ = ["NEEDED_DAYS", "KernelEvidence", "watch"]
