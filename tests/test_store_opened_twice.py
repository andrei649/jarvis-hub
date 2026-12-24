"""Two processes open one store at the same moment: the first start, and the first after an update."""
from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from agents.core.autonomy.jobs import JobStore
from agents.core.channels.session_reset import SessionResetStore
from agents.core.checkpoint import CheckpointManager
from agents.core.idempotency import IdempotencyStore
from agents.core.llm.quota import QuotaStore
from agents.core.openai_api.store import OpenAIApiStore
from agents.core.persistence.shared_file import one_writer, use_wal
from agents.core.routers import workshop_tasks
from agents.core.verify import evidence


def _conversations(path):
    store = CheckpointManager(str(path))
    store.initialize()
    store._conn.close()


def _workshop_results(path):
    workshop_tasks._schema_lock = threading.Lock()      # each process has its own
    workshop_tasks._prepared = set()
    workshop_tasks._ensure_schema(SimpleNamespace(db_path=path))


def _evidence(path):
    evidence._connect().close()


STORES = {
    "jobs": lambda path: JobStore(path).close(),
    "conversations": _conversations,
    "api keys": OpenAIApiStore,
    "request keys": IdempotencyStore,
    "provider quota": QuotaStore,
    "chat resets": SessionResetStore,
    "workshop results": _workshop_results,
    "test evidence": _evidence,
}

#: What an update added: taken away again, the file is one an older version left.
ADDED = {
    "jobs": [("jobs", "options"), ("jobs", "attempts"), ("jobs", "last_delivery_status"),
             ("job_requests", "origin"), ("job_incidents", "failure_type"), ("job_incidents", "alerted_at"),
             ("job_catch_ups", "action"), ("job_catch_ups", "reason")],
    "api keys": [("conversations", "instructions")],
    "request keys": [("idempotency", "attempt")],
    "workshop results": [("board_task_results", "plan_state"), ("board_task_results", "correction_state")],
    "test evidence": [("events", "tree")],
}


#: Reading these is what an upgrade decides on. Conversations look at other tables first, and a
#: pause there would only put the two openers one behind the other.
DECIDES = {"conversations": ("table_info(sessions)",)}


class _SlowReader(sqlite3.Connection):
    """Leaves the other process time to look at the same tables before this one changes them."""

    decides = ("table_info", "sqlite_master")

    def execute(self, sql, *args):
        cursor = super().execute(sql, *args)
        if not any(part in sql for part in self.decides):
            return cursor
        rows = cursor.fetchall()
        time.sleep(0.1)
        return _Rows(rows)


class _Rows(list):
    def fetchall(self):
        return list(self)

    def fetchone(self):
        return self[0] if self else None


def _open_twice(open_store, path):
    start = threading.Barrier(2)

    def go():
        start.wait(timeout=30)
        open_store(path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        for future in [pool.submit(go) for _ in range(2)]:
            future.result()


@pytest.fixture
def together(tmp_path, monkeypatch):
    path = tmp_path / "store.db"
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(evidence, "_db_override", path)
    monkeypatch.setattr(workshop_tasks, "_schema_lock", workshop_tasks._schema_lock)
    monkeypatch.setattr(workshop_tasks, "_prepared", set())
    connect = sqlite3.connect

    def run(name):
        monkeypatch.setattr(_SlowReader, "decides", DECIDES.get(name, _SlowReader.decides))
        monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, **{"factory": _SlowReader} | kw))
        try:
            _open_twice(STORES[name], path)
        finally:
            monkeypatch.setattr(sqlite3, "connect", connect)
        return path

    return run


@pytest.mark.parametrize("name", STORES)
def test_a_new_store_opens_for_both(name, together):
    path = together(name)
    STORES[name](path)


@pytest.mark.parametrize("name", ADDED)
def test_a_store_from_an_older_version_opens_for_both(name, together, tmp_path):
    path = tmp_path / "store.db"
    STORES[name](path)
    with sqlite3.connect(path) as db:
        for table, column in ADDED[name]:
            db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    db.close()

    together(name)

    with sqlite3.connect(path) as db:
        for table, column in ADDED[name]:
            assert column in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    db.close()


def test_conversations_from_an_older_version_open_for_both_and_keep_their_rows(together, tmp_path):
    path = tmp_path / "store.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, agent_id TEXT, started_at TEXT, ended_at TEXT, "
                   "turn_count INTEGER DEFAULT 0, summary TEXT, metadata TEXT DEFAULT '{}')")
        db.execute("CREATE TABLE session_clock (session_id TEXT PRIMARY KEY, birth_at TEXT NOT NULL, "
                   "revision INTEGER NOT NULL DEFAULT 0, rebuilt_at TEXT NOT NULL, "
                   "compaction_sha256 TEXT NOT NULL DEFAULT '')")
        db.execute("INSERT INTO sessions(id, turn_count) VALUES('kept', 7)")
    db.close()

    together("conversations")

    with sqlite3.connect(path) as db:
        turns, instance = db.execute("SELECT turn_count, instance_id FROM sessions WHERE id='kept'").fetchone()
    db.close()
    assert turns == 7
    assert len(instance) == 32


def test_a_failed_upgrade_changes_nothing_and_leaves_the_file_free(tmp_path, monkeypatch):
    path = tmp_path / "store.db"
    store = CheckpointManager(str(path))
    monkeypatch.setattr("agents.core.session_titles.initialize_title_index",
                        lambda conn: (_ for _ in ()).throw(sqlite3.OperationalError("disk I/O error")))
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        store.initialize()
    assert store._conn is None
    with sqlite3.connect(path, timeout=0) as db:
        assert db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
        db.execute("CREATE TABLE free (x)")
    db.close()


def test_the_first_switch_to_wal_waits_for_a_writer(tmp_path):
    path = tmp_path / "store.db"
    writer = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    writer.execute("CREATE TABLE t (x)")
    writer.execute("BEGIN IMMEDIATE")
    reader = sqlite3.connect(path, timeout=5)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        use_wal(reader, 0)
    done = threading.Timer(0.2, writer.execute, ["COMMIT"])
    done.start()
    use_wal(reader, 10)
    assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    done.join()
    reader.close()
    writer.close()


def test_one_writer_takes_a_failed_change_back(tmp_path):
    db = sqlite3.connect(tmp_path / "store.db")
    with pytest.raises(ZeroDivisionError), one_writer(db):
        db.execute("CREATE TABLE half (x)")
        raise ZeroDivisionError
    assert not db.in_transaction
    assert db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
    db.close()
