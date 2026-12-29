"""Owner-only, read-only presence and deletion notices."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from agents.core.checkpoint import CheckpointManager
from agents.core.memory import persistence


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    checkpoints = CheckpointManager(str(tmp_path / "checkpoints.db"))
    checkpoints.initialize()

    @asynccontextmanager
    async def turn_lease(_sid, **_):
        yield True

    orch = SimpleNamespace(checkpoints=checkpoints, session_id="selected", memory=None,
                           notes=None, turn_lease=turn_lease)
    from agents.core.routers import sessions

    monkeypatch.setattr(sessions, "get_orch", lambda: orch)
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "owner-secret")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "guest-secret")
    yield orch, tmp_path
    checkpoints.close()


def client():
    from agents import web

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                             base_url="http://localhost")


OWNER = {"X-Admin-Token": "owner-secret"}


@pytest.mark.asyncio
async def test_auth_validation_identity_and_read_only(host):
    orch, root = host
    orch.checkpoints.create_session_record("chosen")
    before = orch.checkpoints._conn.execute("SELECT * FROM sessions WHERE id='chosen'").fetchone()
    instance = orch.checkpoints._conn.execute("SELECT instance_id FROM sessions WHERE id='chosen'").fetchone()[0]
    async with client() as http:
        for headers in ({}, {"X-User-Token": "guest-secret"}):
            assert (await http.get("/sessions/chosen/presence", headers=headers)).status_code in (401, 403)
        for query in ("wait=-1", "wait=21", "wait=1.5"):
            assert (await http.get(f"/sessions/chosen/presence?{query}", headers=OWNER)).status_code == 422
        assert (await http.get("/sessions/../presence", headers=OWNER)).status_code != 200
        response = await http.get("/sessions/chosen/presence", headers=OWNER)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert set(response.json()) == {"state", "instance"}
        assert response.json()["state"] == "present"
        assert response.json()["instance"] == instance
        assert (await http.get("/sessions/absent/presence", headers=OWNER)).json() == {
            "state": "missing", "instance": None}
        assert (await http.get("/sessions/selected/presence", headers=OWNER)).json() == {
            "state": "unknown", "instance": None}
        (root / "disk-only.json").write_text("{}")
        assert (await http.get("/sessions/disk-only/presence", headers=OWNER)).json() == {
            "state": "unknown", "instance": None}
    assert orch.session_id == "selected"
    assert orch.checkpoints._conn.execute("SELECT * FROM sessions WHERE id='chosen'").fetchone() == before


@pytest.mark.asyncio
async def test_wait_wakes_after_row_removal_and_cleans_up(host, monkeypatch):
    from agents.core import session_archive
    from agents.core.routers import sessions

    orch, root = host
    orch.checkpoints.create_session_record("chosen")
    first_probe = asyncio.Event()
    loop = asyncio.get_running_loop()
    original_probe = sessions._presence_state

    def probe(*args):
        result = original_probe(*args)
        loop.call_soon_threadsafe(first_probe.set)
        return result

    monkeypatch.setattr(sessions, "_presence_state", probe)
    monkeypatch.setattr(session_archive, "_write_backup", lambda _record, path: Path(path))
    monkeypatch.setattr(session_archive, "prune_backups", lambda _root: [])
    monkeypatch.setattr(session_archive, "_files", lambda sid, _root: {
        "snapshot": root / f"{sid}.json", "log": root / f"{sid}.jsonl"})
    monkeypatch.setattr(session_archive, "forget_skill_loads", lambda _sid: None)
    monkeypatch.setattr("agents.core.todo_tool.TODOS", SimpleNamespace(read=lambda _sid: None,
                                                                 forget=lambda _sid: False))
    async with client() as http:
        waiting = asyncio.create_task(http.get("/sessions/chosen/presence?wait=5", headers=OWNER))
        await asyncio.wait_for(first_probe.wait(), 2)
        deleted = await session_archive.delete_leased(orch, "chosen")
        assert deleted["ok"] is True
        response = await asyncio.wait_for(waiting, 1)
    assert response.json() == {"state": "missing", "instance": None}
    assert orch.session_id == "selected"
    assert not session_archive._presence_waiters


@pytest.mark.asyncio
async def test_wait_timeout_rechecks_identity_and_cancel_removes_waiter(host, monkeypatch):
    from agents.core import session_archive
    from agents.core.routers import sessions

    orch, _ = host
    orch.checkpoints.create_session_record("chosen")
    async with client() as http:
        response = await http.get("/sessions/chosen/presence?wait=1", headers=OWNER)
        assert response.json()["state"] == "present"
        assert response.json()["instance"]
        waiting = asyncio.create_task(http.get("/sessions/chosen/presence?wait=20", headers=OWNER))
        for _ in range(100):
            if session_archive._presence_waiters:
                break
            await asyncio.sleep(.01)
        assert session_archive._presence_waiters
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
    assert not session_archive._presence_waiters
    monkeypatch.setattr(orch.checkpoints, "_conn", None)
    assert sessions._presence_state(orch, "chosen") == ("unknown", None)


@pytest.mark.asyncio
async def test_wait_rechecks_admin_and_reconnected_store(host, monkeypatch):
    from agents import web
    from agents.core import session_archive
    from agents.core.routers import sessions

    orch, root = host
    orch.checkpoints.create_session_record("chosen")
    old_instance = sessions._presence_state(orch, "chosen")[1]
    ready = asyncio.Event()
    loop = asyncio.get_running_loop()
    original_probe = sessions._presence_state

    def probe(*args):
        result = original_probe(*args)
        loop.call_soon_threadsafe(ready.set)
        return result

    monkeypatch.setattr(sessions, "_presence_state", probe)
    async with client() as http:
        waiting = asyncio.create_task(http.get("/sessions/chosen/presence?wait=5", headers=OWNER))
        await asyncio.wait_for(ready.wait(), 2)
        monkeypatch.setattr(web, "ADMIN_TOKEN", "rotated-secret")
        session_archive._publish_removal("chosen")
        refused = await asyncio.wait_for(waiting, 1)
        assert refused.status_code == 401
        assert "chosen" not in refused.text
        monkeypatch.setattr(web, "ADMIN_TOKEN", "owner-secret")

        ready.clear()
        waiting = asyncio.create_task(http.get("/sessions/chosen/presence?wait=5", headers=OWNER))
        await asyncio.wait_for(ready.wait(), 2)
        replacement = CheckpointManager(str(root / "replacement.db"))
        replacement.initialize()
        try:
            replacement.create_session_record("chosen")
            new_orch = SimpleNamespace(checkpoints=replacement, session_id="selected")
            monkeypatch.setattr(sessions, "get_orch", lambda: new_orch)
            session_archive._publish_removal("chosen")
            response = await asyncio.wait_for(waiting, 1)
            assert response.json() == {"state": "present", "instance":
                                       original_probe(new_orch, "chosen")[1]}
            assert response.json()["instance"] != old_instance
        finally:
            replacement.close()
    assert not session_archive._presence_waiters


@pytest.mark.asyncio
async def test_waiter_cap(host, monkeypatch):
    from agents.core import session_archive

    monkeypatch.setattr(session_archive, "_MAX_PRESENCE_WAITERS", 1)
    first = session_archive.watch_removal("chosen")
    try:
        assert first is not None
        assert session_archive.watch_removal("another") is None
    finally:
        session_archive.unwatch_removal("chosen", first)
    assert not session_archive._presence_waiters


@pytest.mark.asyncio
async def test_committed_row_removal_notifies_even_if_file_cleanup_fails(host):
    from agents.core import session_archive

    orch, _ = host
    orch.checkpoints.create_session_record("chosen")
    watcher = session_archive.watch_removal("chosen")

    class BrokenFile:
        def unlink(self):
            raise OSError("synthetic cleanup failure")

    try:
        with pytest.raises(OSError, match="synthetic cleanup failure"):
            await asyncio.to_thread(session_archive._delete_traces, "chosen", orch.checkpoints,
                                    {"snapshot": BrokenFile()})
        await asyncio.wait_for(watcher[1].wait(), 1)
        assert orch.checkpoints._conn.execute("SELECT 1 FROM sessions WHERE id='chosen'").fetchone() is None
    finally:
        session_archive.unwatch_removal("chosen", watcher)
