"""The date a parked card waits for, and whether a board starts work at all (H037, H075).

A date is part of the ``scheduled`` event that parked the card. It goes where the card's history
goes: through a restart, a backup and a board archive. The newest such event counts, so a card that
is parked again has only its new date. Whether a board is paused is this hub's own state, in a table
beside its cards; ``board.json`` is part of what an approval covers, so it is not written there.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime

from agents.core import owner_clock, owner_language
from agents.core.autonomy.nl_schedule import parse_schedule
from agents.core.autonomy.schedule_timezone import app_schedule_timezone

from .upstream import kanban_db as kb

_STATE = "nerva_board_state"
#: The event that says why a card whose date came is not started.
HELD = "start_held"
#: Past any date Nerva writes (a year ahead at most) and any calendar the pages can show.
_LATEST = 32_503_680_000
_HOW = "Say a date (2026-12-31 09:00), a delay (+2h, 'in 3 days') or 'tomorrow at 9'."
_HOW_RO = "Spune o dată (2026-12-31 09:00), o durată (+2h, „peste 3 zile”) sau „mâine la 9”."


def parse_date(text: str) -> int:
    """The moment *text* names, in seconds. A time without an offset is on the owner's clock."""
    said = text.strip().removeprefix("+").strip()
    if not said:
        raise ValueError(f"no date given. {_HOW}")
    if said.split()[0].lower() not in {"in", "în", "peste"}:
        said = f"in {said}"                 # a bare "2h" is a delay here, never "every 2 hours"
    found = parse_schedule(said, now=datetime.fromtimestamp(time.time(), UTC), zone=app_schedule_timezone())
    if "at" not in found and owner_language.of(text) == owner_language.ROMANIAN:
        raise ValueError(f"{found.get('error_ro') or 'ora aceasta se repetă, iar un card așteaptă o singură dată'}. {_HOW_RO}")
    if "at" not in found:
        raise ValueError(f"{found.get('error') or 'that is a repeating time, and a card waits for one'}. {_HOW}")
    return int(datetime.fromisoformat(found["at"]).timestamp())


def shown(wake_at: int) -> str:
    moment = owner_clock.at(wake_at)
    return f"{moment:%Y-%m-%d %H:%M} ({moment.tzinfo})"


def dates(conn: sqlite3.Connection, task_id: str | None = None) -> dict[str, int]:
    """The date of every parked card that has one, or of *task_id* alone."""
    found = {}
    for row in conn.execute(
            "SELECT t.id, e.payload FROM tasks t JOIN task_events e ON e.id = "
            "(SELECT MAX(id) FROM task_events WHERE task_id = t.id AND kind = 'scheduled') "
            "WHERE t.status = 'scheduled' AND (? IS NULL OR t.id = ?)", (task_id, task_id)).fetchall():
        wake_at = kb._json_dict(row["payload"]).get("wake_at")
        if type(wake_at) is int and 0 < wake_at < _LATEST:       # an archive from elsewhere can hold anything
            found[row["id"]] = wake_at
    return found


def wake_due(conn: sqlite3.Connection) -> list[str]:
    """Let every card whose date has come go on, once: to ``ready``, or to ``todo`` while a card it
    depends on is open. Returns the cards."""
    now, woken = int(time.time()), []
    for task_id in [task_id for task_id, wake_at in dates(conn).items() if wake_at <= now]:
        with kb.write_txn(conn):
            # Read again under the write lock: the owner may have moved the date or let the card go.
            wake_at = dates(conn, task_id).get(task_id)
            if wake_at is None or wake_at > now or not kb.unblock_task(conn, task_id, allow_nested=True):
                continue
            kb._append_event(conn, task_id, "deadline_woken", {
                "wake_at": wake_at, "late_seconds": now - wake_at, "status": kb.get_task(conn, task_id).status})
        woken.append(task_id)
    return woken


def gone_on(conn: sqlite3.Connection) -> frozenset[str]:
    """The cards that a date let go on and that are still open: parked again, a card waits for its
    new date, and an end is an end."""
    return frozenset(row["id"] for row in conn.execute(
        "SELECT t.id FROM tasks t JOIN task_events e ON e.id = (SELECT MAX(id) FROM task_events "
        "WHERE task_id = t.id AND kind IN ('scheduled', 'deadline_woken', 'completed', 'archived')) "
        "WHERE e.kind = 'deadline_woken' AND t.status NOT IN ('scheduled', 'done', 'archived')").fetchall())


def say_held(conn: sqlite3.Connection, task_id: str, reason: str, detail: str) -> None:
    """Write on the card why it does not start although its date came, once for each reason in a row."""
    said = {"reason": reason, "detail": detail}
    with kb.write_txn(conn):
        last = conn.execute("SELECT kind, payload FROM task_events WHERE task_id = ? AND kind IN "
                            "('deadline_woken', 'claimed', ?) ORDER BY id DESC LIMIT 1", (task_id, HELD)).fetchone()
        if last is None or last["kind"] != HELD or kb._json_dict(last["payload"]) != said:
            kb._append_event(conn, task_id, HELD, said)


def kept(conn: sqlite3.Connection, key: str) -> str | None:
    """What this hub keeps under *key* in the board's database, or None."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (_STATE,)).fetchone() is None:
        return None
    row = conn.execute(f"SELECT value FROM {_STATE} WHERE key = ?", (key,)).fetchone()  # nosec B608 - fixed name
    return row["value"] if row is not None else None


def keep(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Keep *value* under *key*, inside the caller's write."""
    _state_table(conn)
    conn.execute(f"INSERT INTO {_STATE} (key, value) VALUES (?, ?) "  # nosec B608 - fixed name
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def _state_table(conn: sqlite3.Connection) -> None:
    conn.execute(f"CREATE TABLE IF NOT EXISTS {_STATE} (key TEXT PRIMARY KEY, value TEXT NOT NULL)")


def is_paused(conn: sqlite3.Connection) -> bool:
    """Whether the owner paused this board: nothing on it is proposed or started."""
    return kept(conn, "dispatch_paused") is not None


def set_paused(conn: sqlite3.Connection, paused: bool) -> None:
    with kb.write_txn(conn):
        _state_table(conn)
        if paused:
            conn.execute(f"INSERT OR IGNORE INTO {_STATE} (key, value) VALUES ('dispatch_paused', ?)",  # nosec B608
                         (str(int(time.time())),))
        else:
            conn.execute(f"DELETE FROM {_STATE} WHERE key = 'dispatch_paused'")  # nosec B608 - fixed name


def board_is_paused(board: str) -> bool:
    """:func:`is_paused` of the board *board*, without making its database."""
    if not kb.kanban_db_path(board).is_file():
        return False
    with kb.connect_closing(board=board) as conn:
        return is_paused(conn)


def pause_shown(board: str) -> bool | None:
    """:func:`board_is_paused` for a page or a list: None for a board that cannot be read, which
    must not take the others off the page. What decides whether work starts asks the other one."""
    try:
        return board_is_paused(board)
    except Exception:                    # a damaged file is refused in several ways; none of them says "goes on"
        return None
