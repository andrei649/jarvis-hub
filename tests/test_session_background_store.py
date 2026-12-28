"""Background work survives restart without exposing the private instruction."""

import json
import sqlite3

import pytest

from agents.core import session_background_store as store
from agents.core.checkpoint import CheckpointManager
from agents.core.session_continuation import current_instance
from agents.core.session_heartbeat_route import HeartbeatRefused


@pytest.fixture
def cp(tmp_path):
    db = tmp_path / "background.db"
    manager = CheckpointManager(str(db))
    manager.initialize()
    manager.create_session_record("chat_one")
    manager.create_session_record("chat_two")
    yield manager
    manager.close()


def _instance(cp, sid="chat_one"):
    return current_instance(cp, sid)


def test_restart_claim_and_private_prompt(cp):
    instance = _instance(cp)
    first = store.start(cp, "chat_one", instance, None, "secret instruction", "frigga")
    assert first["task"]["status"] == "queued"
    assert "secret instruction" not in json.dumps(first)
    revision = first["task"]["revision"]
    reopened = CheckpointManager(cp.db_path)
    reopened.initialize()
    try:
        assert store.due(reopened) == [("chat_one", instance, revision)]
        running = store.claim(reopened, "chat_one", instance, revision)
        assert running["prompt"] == "secret instruction" and running["agent"] == "frigga"
        assert running["revision"] != revision
        assert store.is_running(cp, "chat_one", instance, running["revision"])
        assert not store.is_running(cp, "chat_one", instance, revision)
        assert store.due(cp) == []
        assert "secret instruction" not in json.dumps(store.list_items(cp, "chat_one", instance))
        assert "hub stopped" in store.list_items(cp, "chat_one", instance)["current"]["task"]["reason"]
        done = store.finish(cp, "chat_one", instance, running["revision"], "done")
        assert done["notice"]["kind"] == "reply" and done["notice"]["count"] == 1
        assert done["task"]["revision"] != running["revision"]
        assert not store.is_running(reopened, "chat_one", instance, running["revision"])
        stored = reopened._conn.execute("SELECT background_task FROM session_history_instances WHERE session_id='chat_one'").fetchone()[0]
        assert "secret instruction" not in stored
        assert store.list_items(reopened)["items"][0]["task"]["status"] == "done"
    finally:
        reopened.close()


def test_stale_revisions_and_replacement(cp):
    instance = _instance(cp)
    first = store.start(cp, "chat_one", instance, None, "first", "frigga")
    rev = first["task"]["revision"]
    with pytest.raises(HeartbeatRefused):
        store.start(cp, "chat_one", instance, None, "duplicate", "frigga")
    running = store.claim(cp, "chat_one", instance, rev)
    with pytest.raises(HeartbeatRefused):
        store.cancel(cp, "chat_one", instance, rev)
    cancelled = store.cancel(cp, "chat_one", instance, running["revision"])
    assert cancelled["notice"]["kind"] == "review"
    with pytest.raises(HeartbeatRefused):
        store.finish(cp, "chat_one", instance, running["revision"], "done")
    assert cancelled["task"]["revision"] != running["revision"]
    next_task = store.start(cp, "chat_one", instance, cancelled["task"]["revision"], "second", "frigga")
    with pytest.raises(HeartbeatRefused):
        store.cancel(cp, "chat_one", instance, rev)
    assert next_task["notice"] == cancelled["notice"]
    cp.delete_session_rows("chat_one")
    cp.create_session_record("chat_one")
    new_instance = _instance(cp)
    assert new_instance != instance
    assert store.list_items(cp, "chat_one", new_instance)["current"]["task"] is None
    assert store.list_items(cp, "chat_one", instance)["current"] is None
    with pytest.raises(HeartbeatRefused):
        store.claim(cp, "chat_one", instance, next_task["task"]["revision"])


def test_notices_coalesce_and_dismiss_exact_revision(cp):
    instance = _instance(cp)
    store.notify(cp, "chat_one", instance)
    one = store.list_items(cp, "chat_one", instance)["current"]["notice"]
    store.notify(cp, "chat_one", instance, "review")
    store.notify(cp, "chat_one", instance)
    three = store.list_items(cp, "chat_one", instance)["current"]["notice"]
    assert three["count"] == 3 and three["kind"] == "review" and three["revision"] != one["revision"]
    with pytest.raises(HeartbeatRefused):
        store.dismiss(cp, "chat_one", instance, one["revision"])
    assert store.dismiss(cp, "chat_one", instance, three["revision"])["notice"] is None
    assert store.list_items(cp)["items"] == []


def test_review_stays_until_dismissed_even_after_success(cp):
    instance = _instance(cp)
    queued = store.start(cp, "chat_one", instance, None, "first secret", "frigga")
    running = store.claim(cp, "chat_one", instance, queued["task"]["revision"])
    cancelled = store.cancel(cp, "chat_one", instance, running["revision"])
    second = store.start(cp, "chat_one", instance, cancelled["task"]["revision"], "second secret", "frigga")
    running = store.claim(cp, "chat_one", instance, second["task"]["revision"])
    done = store.finish(cp, "chat_one", instance, running["revision"], "done")
    assert done["notice"]["kind"] == "review" and done["notice"]["count"] == 2
    assert "secret" not in cp._conn.execute(
        "SELECT background_task FROM session_history_instances WHERE session_id='chat_one'").fetchone()[0]
    store.dismiss(cp, "chat_one", instance, done["notice"]["revision"])
    store.notify(cp, "chat_one", instance)
    assert store.list_items(cp, "chat_one", instance)["current"]["notice"]["kind"] == "reply"


def test_instance_rebind_does_not_inherit_task_or_notice(cp):
    old = _instance(cp)
    store.start(cp, "chat_one", old, None, "private", "frigga")
    store.notify(cp, "chat_one", old)
    with cp._lock, cp._conn:
        cp._conn.execute("UPDATE sessions SET instance_id='replacement' WHERE id='chat_one'")
        cp._conn.execute("UPDATE session_history_instances SET instance_id='replacement' WHERE session_id='chat_one'")
    listing = store.list_items(cp, "chat_one", "replacement")
    assert listing["current"]["task"] is None and listing["current"]["notice"] is None
    assert listing["items"] == [] and store.due(cp) == []


def test_migration_and_closed_store(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE session_history_instances (
            session_id TEXT PRIMARY KEY, instance_id TEXT NOT NULL,
            allow_legacy INTEGER NOT NULL DEFAULT 0, foreign_lineage INTEGER NOT NULL DEFAULT 0,
            read_marker TEXT)""")
    cp = CheckpointManager(str(path))
    cp.initialize()
    try:
        columns = {row[1] for row in cp._conn.execute("PRAGMA table_info(session_history_instances)")}
        assert {"background_task", "background_notice"} <= columns
    finally:
        cp.close()
    with pytest.raises(HeartbeatRefused) as exc:
        store.list_items(cp)
    assert exc.value.status == 503


def test_archiving_cancels_queued_work_even_when_reopened_before_dispatch(cp):
    instance = _instance(cp)
    task = store.start(cp, "chat_one", instance, None, "run", "frigga")["task"]
    cp.set_archived("chat_one", True)
    with pytest.raises(HeartbeatRefused):
        store.claim(cp, "chat_one", instance, task["revision"])
    failed = store.list_items(cp, "chat_one", instance)["current"]
    assert failed["task"]["status"] == "cancelled" and failed["notice"]["kind"] == "review"
    with pytest.raises(HeartbeatRefused):
        store.start(cp, "chat_one", instance, failed["task"]["revision"], "retry", "frigga")
    assert cp.unarchive("chat_one")
    assert store.due(cp) == []


def test_list_cap_and_selected_inactive(cp):
    instance = _instance(cp)
    store.start(cp, "chat_one", instance, None, "run", "frigga")
    for index in range(51):
        sid = f"list_{index}"
        cp.create_session_record(sid)
        store.notify(cp, sid, _instance(cp, sid))
    listing = store.list_items(cp, "chat_two", _instance(cp, "chat_two"))
    assert len(listing["items"]) == 50 and listing["more"]
    assert listing["current"]["session_id"] == "chat_two"
    assert listing["current"]["task"] is None and listing["current"]["notice"] is None
