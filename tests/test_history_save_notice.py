"""Only fixed, per-turn storage advice may travel with a reply."""

import asyncio
import errno
import sqlite3

import pytest

from agents.core import turn_notices as notices


@pytest.mark.asyncio
async def test_storage_notice_is_scoped_prioritized_and_safe_for_a_worker_thread():
    assert not notices.record_history_save_failure(None)
    rows, token = notices.open_turn_notices()
    try:
        for index in range(6):
            notices.record_turn_notice(str(index), "earlier")
        await asyncio.to_thread(notices.record_history_save_failure, OSError(errno.EIO, "private location"))
        assert rows[0]["code"] == "history_save_unconfirmed"
        wrapped = RuntimeError("private message")
        wrapped.__cause__ = OSError(errno.ENOSPC, "private location")
        await asyncio.to_thread(notices.record_history_save_failure, wrapped)
        notices.record_history_save_failure(None)
        assert [r["code"] for r in rows] == ["history_disk_full", *map(str, range(6))]
        assert "private" not in repr(rows)
    finally:
        notices.reset_turn_notices(token)
    assert not notices.record_history_save_failure(wrapped)


def test_native_disk_codes_and_unrelated_errors():
    windows = OSError()
    windows.winerror = 112
    database = sqlite3.OperationalError("private")
    database.sqlite_errorcode = sqlite3.SQLITE_FULL
    cycle = RuntimeError("disk full")
    cycle.__cause__ = cycle
    for exc, expected in [(windows, "history_disk_full"), (database, "history_disk_full"),
                          (cycle, "history_save_unconfirmed"), (None, "history_save_unconfirmed")]:
        rows, token = notices.open_turn_notices()
        try:
            assert notices.record_history_save_failure(exc)
            assert rows[0]["code"] == expected
        finally:
            notices.reset_turn_notices(token)


def test_plain_chat_reports_failed_snapshot_without_leaking_details_or_replaying(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.checkpoint import CheckpointManager
    from agents.core.memory import conversation, persistence

    cp = CheckpointManager(str(tmp_path / "chat.db"))
    cp.initialize()
    try:
        cp.create_session_record("storage_trial")
        memory = conversation.ConversationMemory()
        monkeypatch.setattr(conversation, "_memory_dir", lambda: tmp_path)
        monkeypatch.setattr(persistence, "_memory_dir", lambda: tmp_path)
        calls = []

        def no_space(*args, **kwargs):
            raise OSError(errno.ENOSPC, "private location")

        async def answer(*args, **kwargs):
            calls.append(1)
            await memory.add_turn("storage_trial", "assistant", "visible answer", channel="web")
            return "visible answer"

        hub = MagicMock(session_id="storage_trial", checkpoints=cp, handle_input=answer)
        monkeypatch.setattr(web, "orch", hub)
        client = TestClient(web.app)
        with monkeypatch.context() as failure:
            failure.setattr(persistence, "atomic_write_json", no_space)
            response = client.post("/chat", json={"message": "first"})
        assert response.status_code == 200
        assert response.json()["reply"] == "visible answer"
        assert [n["code"] for n in response.json()["notices"]] == ["history_disk_full"]
        assert "private location" not in response.text
        assert len(calls) == 1
        assert client.post("/chat", json={"message": "later"}).json()["notices"] == []
    finally:
        cp.close()
