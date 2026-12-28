"""owner_events.py — what happened to the owner's approval cards and conversations, in order (H559).

An MCP client that watches Nerva asks "what is new since I last looked". Two short logs answer:

* ``owner_card_events`` in the task queue's database: a card began to wait, was postponed, or
  stopped waiting, whoever or whatever changed it;
* ``owner_conversation_events`` in the session database: a conversation got another turn.

SQL triggers write them, in the transaction of the change itself, so no code path can forget
one and none is written for a change that did not happen. They hold numbers, names of states
and times; never a title, a payload or a word somebody said. The newest :data:`KEEP` rows stay.

A **cursor** is a place in both logs: for each, the number of the last row read and that row's
random mark. The mark is what makes it safe to resume. After a restored backup or an erased
hub the numbers run again, over other rows; the mark at the cursor's number is then missing
or another one, and so it is when the row was dropped because the client stayed away too long.
All of these answer ``reset``: the client reads its lists again and never skips something
without being told.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

CARDS, CONVERSATIONS = "owner_card_events", "owner_conversation_events"
#: Rows of each log. A task that the policy lets through at once writes two of them.
KEEP = 20_000
#: Each task begins as ``proposed`` and the policy decides on it at once. One that is still
#: ``proposed`` after this long waits for the owner; until then the log is read up to it only.
SETTLE_S = 2.0

QUEUED, POSTPONED, RESOLVED = "approval.queued", "approval.postponed", "approval.resolved"
UPDATED = "conversation.updated"

_WAITING = "('proposed','blocked','deferred')"
_CURSOR_RE = re.compile(r"1\.(\d{1,15})\.([0-9a-f]{8}|-)\.(\d{1,15})\.([0-9a-f]{8}|-)")


def _create(conn: sqlite3.Connection, table: str, columns: str, triggers: dict[str, tuple[str, str]]) -> None:
    conn.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, mark TEXT NOT NULL, at TEXT NOT NULL, {columns})""")
    names = ",".join(column.split()[0] for column in columns.split(","))
    for name, (when, values) in triggers.items():
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {name} {when} BEGIN
            INSERT INTO {table}(mark, at, {names})
            VALUES (lower(hex(randomblob(4))), strftime('%Y-%m-%dT%H:%M:%fZ','now'), {values});
            DELETE FROM {table} WHERE seq <= (SELECT MAX(seq) FROM {table}) - {KEEP};
        END""")  # nosec B608 - fixed names from this module


def initialize_cards(conn: sqlite3.Connection) -> None:
    """The log of the approval cards; the caller holds the write lock of the queue's file."""
    _create(conn, CARDS, "task_id INTEGER NOT NULL, was TEXT, became TEXT NOT NULL, by_person INTEGER NOT NULL", {
        "owner_card_event_on_insert": (
            f"AFTER INSERT ON tasks WHEN NEW.status IN {_WAITING}",
            "NEW.id, NULL, NEW.status, 0"),
        "owner_card_event_on_status": (
            "AFTER UPDATE OF status ON tasks WHEN OLD.status IS NOT NEW.status "
            f"AND (OLD.status IN {_WAITING} OR NEW.status IN {_WAITING})",
            "NEW.id, OLD.status, NEW.status, NEW.human_decision IS NOT NULL"),
    })
    # When a task was made and what became of it, for the reader below.
    conn.execute(f"CREATE INDEX IF NOT EXISTS idx_owner_card_events_task ON {CARDS}(task_id)")


def initialize_conversations(conn: sqlite3.Connection) -> None:
    """The log of the conversations; the caller holds the write lock of the session file."""
    _create(conn, CONVERSATIONS, "session_id TEXT NOT NULL", {
        "owner_conversation_event_on_insert": (
            "AFTER INSERT ON sessions WHEN COALESCE(NEW.turn_count, 0) > 0", "NEW.id"),
        "owner_conversation_event_on_turn": (
            "AFTER UPDATE OF turn_count ON sessions WHEN OLD.turn_count IS NOT NEW.turn_count", "NEW.id"),
    })
    # The row stays, without the name: a cursor may stand on it.
    conn.execute(f"""CREATE TRIGGER IF NOT EXISTS owner_conversation_event_on_delete
        AFTER DELETE ON sessions BEGIN
        UPDATE {CONVERSATIONS} SET session_id='' WHERE session_id=OLD.id;
    END""")  # nosec B608 - fixed names


# ── reading one log ──────────────────────────────────────────────────────────

Place = tuple[int, str]


def head(conn: sqlite3.Connection, table: str) -> Place:
    """Where a reader stands that wants only what comes next."""
    row = conn.execute(f"SELECT seq, mark FROM {table} ORDER BY seq DESC LIMIT 1").fetchone()  # nosec B608
    return (int(row[0]), str(row[1])) if row else (_written(conn, table), "-")


def _written(conn: sqlite3.Connection, table: str) -> int:
    """The number of the last row ever written, erased ones included."""
    row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
    return int(row[0]) if row else 0


def stands(conn: sqlite3.Connection, table: str, place: Place) -> bool:
    """Whether every row written after *place* is still there, and *place* is a place in this log."""
    seq, mark = place
    if mark != "-":
        row = conn.execute(f"SELECT mark FROM {table} WHERE seq=?", (seq,)).fetchone()  # nosec B608
        return row is not None and row[0] == mark
    row = conn.execute(f"SELECT MIN(seq) FROM {table}").fetchone()  # nosec B608
    return row[0] == seq + 1 if row[0] is not None else _written(conn, table) == seq


@dataclass(frozen=True)
class Row:
    """One row of a log. *event* is None when it says nothing to the owner."""

    place: Place
    at: str
    event: dict | None = None
    session_id: str | None = None


def card_rows(conn: sqlite3.Connection, after: Place, limit: int) -> list[Row]:
    found = conn.execute(f"""SELECT e.seq, e.mark, e.at, e.task_id, e.was, e.became, e.by_person,
            t.status, (julianday('now') - julianday(e.at)) * 86400.0,
            (julianday(e.at) - (SELECT julianday(b.at) FROM owner_card_events AS b
                                WHERE b.task_id = e.task_id AND b.was IS NULL)) * 86400.0,
            n.became, n.by_person, (julianday(n.at) - julianday(e.at)) * 86400.0
        FROM {CARDS} AS e LEFT JOIN tasks AS t ON t.id = e.task_id
        LEFT JOIN {CARDS} AS n ON e.was IS NULL AND n.seq = (
            SELECT MIN(f.seq) FROM owner_card_events AS f WHERE f.task_id = e.task_id AND f.seq > e.seq)
        WHERE e.seq > ? ORDER BY e.seq LIMIT ?""", (after[0], limit)).fetchall()  # nosec B608
    rows = []
    for seq, mark, at, task_id, was, became, by_person, now, age, lived, then, then_by_person, waited in found:
        kind = None
        if was is None:
            if became != "proposed":
                kind = QUEUED if became == "blocked" else POSTPONED
            elif now == "proposed":
                if 0 <= (age or 0) < SETTLE_S:
                    break                                   # the policy may be deciding on it now
                kind = QUEUED
            elif then not in (None, "blocked") and (then_by_person or waited >= SETTLE_S):
                kind = QUEUED                               # it waited, and is answered by now
        elif became in ("blocked", "proposed"):
            kind = QUEUED
        elif was == "proposed" and not by_person and lived is not None and lived < SETTLE_S:
            kind = None                                     # the policy let it through: it never waited
        else:
            kind = POSTPONED if became == "deferred" else RESOLVED
        rows.append(Row((int(seq), str(mark)), str(at), kind and {
            "id": f"card-{seq}-{mark}", "event": kind, "card_id": int(task_id), "status": str(became), "at": str(at)}))
    return rows


def conversation_rows(conn: sqlite3.Connection, after: Place, limit: int) -> list[Row]:
    found = conn.execute(f"SELECT seq, mark, at, session_id FROM {CONVERSATIONS} "  # nosec B608
                         "WHERE seq > ? ORDER BY seq LIMIT ?", (after[0], limit)).fetchall()
    return [Row((int(seq), str(mark)), str(at), {
        "id": f"conversation-{seq}-{mark}", "event": UPDATED, "session_id": str(sid), "at": str(at)} if sid else None,
        str(sid) or None) for seq, mark, at, sid in found]


# ── both logs as one ─────────────────────────────────────────────────────────

class BadCursor(ValueError):
    """The text is not a cursor of this hub's making."""


def _text(cards: Place, talks: Place) -> str:
    return f"1.{cards[0]}.{cards[1]}.{talks[0]}.{talks[1]}"


def _places(cursor: Any) -> tuple[Place, Place]:
    match = _CURSOR_RE.fullmatch(cursor) if isinstance(cursor, str) else None
    if match is None:
        raise BadCursor("not a cursor")
    return (int(match[1]), match[2]), (int(match[3]), match[4])


@dataclass(frozen=True)
class Page:
    events: tuple[dict, ...]
    cursor: str
    more: bool = False
    reset: bool = False


#: ``read(work)`` runs ``work(connection)`` on a store under whatever lock that store needs.
Read = Callable[[Callable[[sqlite3.Connection], Any]], Any]


def read_page(cards: Read, talks: Read, cursor: str | None, limit: int, *,
              owners: Callable[[str], bool]) -> Page:
    """Up to *limit* events after *cursor*, oldest first. Blocking (SQLite).

    Without a cursor: no events, only where the log ends now. *owners* says whether a
    conversation is the owner's own; events of any other are left out, and so are the cards
    that never waited. A page without events has read to the end of both logs, or as far as a
    card the policy is deciding on."""
    if cursor is None:
        return Page((), _text(cards(lambda c: head(c, CARDS)), talks(lambda c: head(c, CONVERSATIONS))))
    at_cards, at_talks = _places(cursor)
    known: dict[str, bool] = {}

    def own(row: Row) -> bool:
        sid = row.session_id
        if sid is None:
            return True
        if sid not in known:
            known[sid] = owners(sid)
        return known[sid]

    def after(read: Read, table: str, rows, place: Place) -> list[Row] | None:
        return read(lambda c: rows(c, place, limit + 1) if stands(c, table, place) else None)

    while True:
        new_cards = after(cards, CARDS, card_rows, at_cards)
        new_talks = after(talks, CONVERSATIONS, conversation_rows, at_talks)
        if new_cards is None or new_talks is None:
            return Page((), read_page(cards, talks, None, limit, owners=owners).cursor, reset=True)
        merged = _in_time(new_cards, new_talks)
        taken = merged[:limit]
        for row, is_card in taken:
            if is_card:
                at_cards = row.place
            else:
                at_talks = row.place
        events = tuple(row.event for row, _ in taken if row.event is not None and own(row))
        if events or len(merged) <= limit:
            return Page(events, _text(at_cards, at_talks), more=len(merged) > limit)


def _in_time(cards: list[Row], talks: list[Row]) -> list[tuple[Row, bool]]:
    """Both lists as one by time; each keeps its own order, whatever a clock did meanwhile."""
    out: list[tuple[Row, bool]] = []
    i = j = 0
    while i < len(cards) or j < len(talks):
        if j >= len(talks) or (i < len(cards) and cards[i].at <= talks[j].at):
            out.append((cards[i], True))
            i += 1
        else:
            out.append((talks[j], False))
            j += 1
    return out
