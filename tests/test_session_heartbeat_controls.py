"""Owner controls for the recurring conversation heartbeat."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.core import heartbeat_commands
from agents.core.commands import Principal, build_default_registry
from agents.core.routers import sessions
from agents.core.routers._deps import owner_web_principal


def test_heartbeat_command_parser_rejects_malformed_and_unbounded_runs():
    parse = heartbeat_commands._parse
    assert parse("every 5m check the task --times 3") == (
        "start", {"prompt": "check the task", "interval_seconds": 300, "limit": 3, "agent": "jarvis"})
    for bad in ("every 59s check", "every 1m check --times nope", "every 1m check --times 101",
                "every 1m check --times 2 trailing", "every 1m /pause", "every 25h check",
                "every " + "9" * 5000 + "m check", "every 1m check --times " + "9" * 5000):
        assert parse(bad) is None


@pytest.mark.asyncio
async def test_heartbeat_command_requires_owner_dm_and_uses_shared_control(monkeypatch):
    calls = []

    async def control(*args, **kwargs):
        calls.append((args, kwargs))
        return {"heartbeat": {"status": "active", "runs": 0, "limit": 3,
                              "interval_seconds": 300, "next_at": 1_800_000_000,
                              "agent": "jarvis", "reason": None}, "scheduler_running": False}

    monkeypatch.setattr("agents.core.session_heartbeat.control", control)
    registry = build_default_registry()
    orch = SimpleNamespace(session_id="session-1")
    guest = await registry.dispatch("/hb every 5m check --times 3", orch=orch,
                                    principal=Principal(channel="telegram", admin=False))
    assert guest.status == "refused" and not calls
    group = await registry.dispatch("/heartbeat every 5m check --times 3", orch=orch,
                                    principal=Principal(channel="telegram", admin=True, scope="group"))
    assert "direct conversation" in group.reply and not calls
    owner = await registry.dispatch("/hb every 5m check --times 3", orch=orch,
                                    principal=Principal(channel="web", admin=True))
    assert "scheduler: unavailable" in owner.reply and "network" in owner.reply
    assert len(calls) == 1
    assert calls[0][1] == {"expected_session_instance": None, "action": "start", "revision": None,
                           "command": True, "prompt": "check", "interval_seconds": 300,
                           "limit": 3, "agent": "jarvis"}


def test_heartbeat_http_requires_instance_revision_and_exact_body(monkeypatch):
    app = FastAPI()
    app.include_router(sessions.router)
    owner = Principal(channel="web", admin=True)
    app.dependency_overrides[owner_web_principal] = lambda: owner
    monkeypatch.setattr(sessions, "get_orch", lambda: SimpleNamespace(checkpoints=object()))
    monkeypatch.setattr("agents.core.foreign_history.http_owner_guard", lambda *a: _guard())
    calls = []

    async def control(*args, **kwargs):
        assert args[2] is owner
        calls.append(kwargs)
        return {"heartbeat": None, "scheduler_running": True}

    monkeypatch.setattr("agents.core.session_heartbeat.control", control)
    with TestClient(app) as client:
        assert client.get("/sessions/session-1/heartbeat").status_code == 422
        assert client.post("/sessions/session-1/heartbeat", json={"expected_session_instance": "i",
                           "action": "pause"}).status_code == 422
        assert client.post("/sessions/session-1/heartbeat", json={"expected_session_instance": "i",
                           "action": "pause", "revision": None, "unknown": True}).status_code == 422
        response = client.get("/sessions/session-1/heartbeat?expected_session_instance=i")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        response = client.post("/sessions/session-1/heartbeat", json={"expected_session_instance": "i",
                               "action": "pause", "revision": "r1"})
        assert response.status_code == 200
    assert [call["action"] for call in calls] == ["status", "pause"]
    assert calls[1]["revision"] == "r1" and calls[1]["expected_session_instance"] == "i"


async def _guard():
    return None
