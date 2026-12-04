"""Read-only retained sub-agent history for the owner."""

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request

from agents.core.autonomy.queue import TaskQueue
from agents.core.routers import mesh
from agents.core.subagents import SubAgentManager, Transcript


@pytest.mark.asyncio
async def test_history_is_admin_only_bounded_and_keeps_delivery_pending(tmp_path, monkeypatch):
    queue = TaskQueue(str(tmp_path / "autonomy.db")).initialize()
    transcript_path = tmp_path / "child.jsonl"
    Transcript(transcript_path).append("start", agent="athena")
    for i in range(52):
        queue.delegation_start({
            "delegation_id": f"d{i:02}", "spawn_id": f"s{i:02}",
            "boot_id": "old-boot" if i < 40 else "new-boot", "agent": "athena",
            "goal": "  brief\n" + "word " * 100 + "TAIL_SECRET",
            "created_at": 1000 + i,
            "transcript_path": str(transcript_path) if i == 51 else f"/private/transcript-{i}",
        })
    queue.delegation_finish("d51", "done", {"output": "private result " * 10000})
    queue.close()
    reopened = TaskQueue(str(tmp_path / "autonomy.db")).initialize()

    from agents import web

    monkeypatch.setattr(web, "orch", SimpleNamespace(
        autonomy_queue=reopened, subagents=SubAgentManager(store=reopened, state_dir=tmp_path / "subagents")
    ))

    async def owner_only(request: Request):
        if request.headers.get("x-admin-token") != "owner":
            raise HTTPException(status_code=401, detail="admin token required")

    monkeypatch.setattr(web, "_admin_guard", owner_only)
    app = FastAPI()
    app.include_router(mesh.router)
    statements = []
    reopened._conn.set_trace_callback(statements.append)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/api/subagents/history")).status_code == 401
            reply = await client.get("/api/subagents/history", headers={"x-admin-token": "owner"})
            assert reply.status_code == 200
            assert "no-store" in reply.headers["cache-control"]
            items = reply.json()["items"]
            assert list(reply.json()) == ["items"]
            assert len(items) == 50
            assert [item["delegation_id"] for item in items] == [f"d{i:02}" for i in range(51, 1, -1)]
            assert all(set(item) == {"delegation_id", "agent", "goal", "status", "created_at"} for item in items)
            assert items[0]["created_at"] == 1051.0 and items[0]["status"] == "done"
            assert items[-1]["created_at"] == 1002.0 and items[-1]["status"] == "running"
            assert all(len(item["goal"]) <= 200 and "\n" not in item["goal"] for item in items)
            assert "TAIL_SECRET" not in str(items) and "private result" not in str(items)
            assert "/private/" not in str(items)
            assert any("FROM subagent_delegations" in sql and "result_json" not in sql
                       and "SELECT *" not in sql for sql in statements)
            assert not any("UPDATE subagent_delegations" in sql for sql in statements)
            result = await client.get("/api/subagents/d51/result", headers={"x-admin-token": "owner"})
            assert result.status_code == 200 and result.json()["delegation_id"] == "d51"
            transcript = await client.get("/api/subagents/d51/transcript", headers={"x-admin-token": "owner"})
            assert transcript.status_code == 200
            assert [event["type"] for event in transcript.json()["events"]] == ["start"]
            monkeypatch.setattr(web, "orch", SimpleNamespace(autonomy_queue=None))
            unavailable = await client.get("/api/subagents/history", headers={"x-admin-token": "owner"})
            assert unavailable.status_code == 503
            assert unavailable.json() == {"error": "delegation record unavailable"}
        claimed = reopened.delegation_claim("test")
        assert [row["delegation_id"] for row in claimed] == ["d51"]
    finally:
        reopened._conn.set_trace_callback(None)
        reopened.close()
