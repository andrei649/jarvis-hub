"""H210: a change the hub could not save because its disk is full says so, from any route."""

import errno
import sqlite3
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from fastapi.testclient import TestClient  # noqa: E402

from agents import web  # noqa: E402
from agents.core import notes_store, storage_failure  # noqa: E402
from agents.core.observability.fault_injection import FaultPlan, inject  # noqa: E402
from agents.core.paths import data_root  # noqa: E402

HEADER = "X-Nerva-Storage-Full"
APPEARANCE = "/api/preferences/appearance"


@pytest.fixture
def client():
    # The store opened by another test would keep its connection from before the fault.
    notes_store.reset_note_docs_store()
    yield TestClient(web.app, raise_server_exceptions=False)
    notes_store.reset_note_docs_store()


@pytest.fixture
def full_disk(monkeypatch):
    monkeypatch.setenv("JARVIS_FAULT_INJECT", "1")
    monkeypatch.setenv("JARVIS_HARDENED", "0")
    with inject(FaultPlan(kind="disk_full", duration_s=60)) as handle:
        yield handle


def _leftovers():
    return [p.name for p in data_root().iterdir() if "storage-check" in p.name]


def test_full_disk_on_a_real_write_route_is_named(client, full_disk):
    answer = client.post("/api/notes/docs", json={"title": "Trip"})
    assert answer.status_code == 507, answer.text
    body = answer.json()
    assert body["code"] == "JARVIS-STORAGE-FULL"
    assert body["message"].startswith("The hub ran out of storage space")
    assert "no-store" in answer.headers["cache-control"]
    assert answer.headers[HEADER] == "1"
    for private in (str(data_root()), "notes.db", "disk is full", "No space", "Traceback"):
        assert private not in answer.text


def test_a_route_that_hides_the_cause_behind_its_own_answer_still_says_the_disk_is_full(client, full_disk):
    answer = client.put(APPEARANCE, json={"lang": "ro"})
    # The route's own refusal is unchanged; the cause rides beside it.
    assert (answer.status_code, answer.json()) == (503, {"error": "appearance preferences unavailable"})
    assert answer.headers[HEADER] == "1"


def test_the_same_refusal_for_another_reason_does_not_blame_the_disk(client, monkeypatch):
    from agents.core.routers import preferences

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(preferences, "update_appearance", locked)
    answer = client.put(APPEARANCE, json={"lang": "ro"})
    assert answer.status_code == 503
    assert HEADER not in answer.headers
    assert _leftovers() == []


def test_a_database_that_really_cannot_grow_is_named_although_the_disk_has_room(client, monkeypatch, tmp_path):
    """SQLite's own SQLITE_FULL, raised by SQLite and not by a fake."""
    from agents.core.routers import notes

    conn = sqlite3.connect(tmp_path / "small.db", check_same_thread=False)
    conn.execute("CREATE TABLE t (x BLOB)")
    pages = conn.execute("PRAGMA page_count").fetchone()[0]
    conn.execute(f"PRAGMA max_page_count = {pages}")

    async def grows(*_args, **_kwargs):
        conn.execute("INSERT INTO t VALUES (zeroblob(100000))")

    monkeypatch.setattr(notes, "_docs_call", grows)
    try:
        answer = client.post("/api/notes/docs", json={"title": "Trip"})
    finally:
        conn.close()
    assert (answer.status_code, answer.json()["code"]) == (507, "JARVIS-STORAGE-FULL")


def test_words_about_a_full_disk_are_not_a_full_disk(client, monkeypatch):
    from agents.core.routers import notes

    async def says_so(*_args, **_kwargs):
        raise RuntimeError("no space left on device, database or disk is full")

    monkeypatch.setattr(notes, "_docs_call", says_so)
    answer = client.post("/api/notes/docs", json={"title": "Trip"})
    assert (answer.status_code, answer.json()["code"]) == (500, "JARVIS-INTERNAL-001")


def test_a_workspace_failure_keeps_its_own_shape(client, monkeypatch):
    def broken(_conn):
        raise OSError(errno.ENOSPC, "No space left on device", "/private/workspace.db")

    from agents.core.workspace import identity

    monkeypatch.setenv("NERVA_WORKSPACE", "1")
    monkeypatch.setattr(identity, "ensure_org", broken)
    answer = client.get("/api/workspace/session")
    assert answer.status_code == 507, answer.text
    assert set(answer.json()) == {"error", "message"}
    assert answer.json()["error"] == "storage_full"
    assert "private" not in answer.text


def test_only_a_failed_write_is_checked(client, monkeypatch):
    checked = []
    monkeypatch.setattr(storage_failure, "storage_is_full", lambda: checked.append(1) or True)
    assert HEADER not in client.get(APPEARANCE).headers                          # a read
    assert HEADER not in client.put(APPEARANCE, json={"lang": 5}).headers        # refused input
    assert HEADER not in client.post("/api/notes/docs", json={"title": "Kept"}).headers
    assert checked == []


def test_the_check_leaves_nothing_behind_and_answers_no_when_it_cannot_tell(monkeypatch, tmp_path):
    assert storage_failure.storage_is_full() is False
    assert _leftovers() == []
    monkeypatch.setattr(storage_failure, "data_root", lambda: tmp_path / "missing")
    assert storage_failure.storage_is_full() is False
