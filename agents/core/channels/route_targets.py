"""H064: which saved conversation a chat was switched to with ``/open``.

A chat's session id is derived from its route and generation (``session_reset``), so a chat
switched to another saved conversation needs a durable note of it, or a restart would drop
the owner back into the old one. The note names the generation it was made in: the next
``/new``, ``/undo`` or idle rollover starts a new generation and leaves it behind. It lives
in a file of its own beside the route index, whose schema an earlier hub checks strictly.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path

from ..validation import is_valid_session_id
from .session_reset import SessionResetError

MAX_ROWS = 10_000


class RouteTargets:
    """``(route, session)`` rows; the newest one of the current generation is in force."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        if self.path.is_symlink():
            raise SessionResetError("Invalid opened-conversation store path")
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.execute("CREATE TABLE IF NOT EXISTS targets (base TEXT NOT NULL, session TEXT NOT NULL, "
                   "generation INTEGER NOT NULL, opened_at REAL NOT NULL, PRIMARY KEY(base, session))")
        return db

    def _query(self, sql: str, args: tuple):
        if not self.path.exists():      # nothing was ever opened: reading creates no file
            return None
        try:
            with closing(self._connect()) as db:
                return db.execute(sql, args).fetchone()
        except (sqlite3.Error, OSError) as exc:
            raise SessionResetError("Opened-conversation store unavailable") from exc

    def target(self, base: str, generation: int) -> str | None:
        """The conversation *base* was switched to in this generation, or None."""
        row = self._query("SELECT session FROM targets WHERE base=? AND generation=? "
                          "ORDER BY opened_at DESC, rowid DESC LIMIT 1", (base, generation))
        if row is None:
            return None
        if not is_valid_session_id(row[0]):
            raise SessionResetError("Invalid opened-conversation record")
        return row[0]

    def known(self, base: str, session: str) -> bool:
        """Whether this chat opened *session* before."""
        return self._query("SELECT 1 FROM targets WHERE base=? AND session=?", (base, session)) is not None

    def set(self, base: str, generation: int, session: str) -> None:
        if not is_valid_session_id(base) or not is_valid_session_id(session):
            raise SessionResetError("Invalid opened conversation")
        try:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                newest = db.execute("SELECT MAX(opened_at) FROM targets WHERE base=?", (base,)).fetchone()[0]
                # Order must hold when the wall clock steps back.
                stamp = max(time.time(), (newest or 0) + 0.001)
                db.execute("INSERT INTO targets(base,session,generation,opened_at) VALUES(?,?,?,?) "
                           "ON CONFLICT(base,session) DO UPDATE SET generation=excluded.generation,"
                           "opened_at=excluded.opened_at", (base, session, generation, stamp))
                db.execute("DELETE FROM targets WHERE rowid IN (SELECT rowid FROM targets "
                           "ORDER BY opened_at DESC LIMIT -1 OFFSET ?)", (MAX_ROWS,))
                db.execute("COMMIT")
        except (sqlite3.Error, OSError) as exc:
            raise SessionResetError("Opened-conversation store unavailable") from exc
