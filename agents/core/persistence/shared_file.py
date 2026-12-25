"""Open a SQLite store that another process may be opening at the same moment.

The hub and a command can start together on one data folder. On a new folder, and on the first
start after an update, both find the same table or column missing, both add it, and the slower
one used to fail to start with "duplicate column name" or "database is locked".
"""
from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def one_writer(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Look at the tables and change them under the file's write lock, or change nothing.

    The other process waits (its connection's own timeout) and then sees the finished tables.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def use_wal(conn: sqlite3.Connection, wait: float) -> None:
    """Switch the file to WAL; keep trying for ``wait`` seconds.

    SQLite refuses the first switch at once while another connection writes: the connection's
    own timeout does not apply to it. A file that is already in WAL mode answers directly.
    """
    deadline = time.monotonic() + wait
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


@contextmanager
def reading(store) -> Iterator[sqlite3.Connection]:
    """H426: the connection for what a turn only looks up in *store* (the checkpoint store). It
    does not wait for a write there that the disk has not taken yet: it sees the last committed
    state. The body must not write, and must not take ``_lock`` or a second reading."""
    own = getattr(type(store), "_reading", None)
    if own is not None:
        with own(store) as conn:
            yield conn
        return
    with store._lock:                   # a stand-in with one connection
        yield store._conn
