"""Wave 3 (F41) regressions: WriteBack multi-account/return_to HTTP wiring,
MCP consent/spend HTTP routes, and Kanban dashboard Nerva adapters."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from agents.core.kanban import dashboard_api
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.upstream import kanban_db as kb
from agents.core.mcp.client import MCPManager, MCPServer, MCPTool
from agents.core.routers import integrations as integrations_router
from agents.core.routers import mcp as mcp_router


def _kanban_client(home: Path, *, board: str = "default", mutate: bool = True) -> TestClient:
    app = FastAPI()

    async def scope():
        with kanban_scope(KanbanContext(home=home, profile="owner", board=board, can_mutate=mutate)):
            yield

    app.include_router(dashboard_api.router, prefix="/api/kanban", dependencies=[Depends(scope)])
    return TestClient(app)


def test_writeback_http_forwards_account_id_and_return_to_and_rejects_malformed(monkeypatch):
    app = FastAPI()
    app.include_router(integrations_router.router)
    app.dependency_overrides[integrations_router.user_guard] = lambda: True
    monkeypatch.setattr(integrations_router, "get_orch", lambda: None)
    client = TestClient(app)

    ok_resp = client.post(
        "/api/integrations/writeback",
        json={
            "target": "notion",
            "action": "create_page",
            "fields": {"title": "Board review"},
            "account_id": "work",
            "return_to": {"client_id": "hud-main", "session_id": "sess-42"},
        },
    )
    assert ok_resp.status_code == 200, ok_resp.text
    payload = ok_resp.json()["payload"]
    assert payload["account_id"] == "work"
    assert payload["credential_ref"] == "{{secret:notion_work_token}}"
    assert payload["return_to"] == {"client_id": "hud-main", "session_id": "sess-42"}

    bad_account = client.post(
        "/api/integrations/writeback",
        json={
            "target": "notion",
            "action": "create_page",
            "fields": {"title": "Board review"},
            "account_id": "bad account!",
        },
    )
    assert bad_account.status_code == 422
    assert bad_account.json()["reason"] == "invalid_account_id"

    bad_return = client.post(
        "/api/integrations/writeback",
        json={
            "target": "notion",
            "action": "create_page",
            "fields": {"title": "Board review"},
            "return_to": {},
        },
    )
    assert bad_return.status_code == 422
    assert bad_return.json()["reason"] == "invalid_return_to"


def test_mcp_router_wires_spend_options_and_consent_grant_revoke_routes(monkeypatch):
    app = FastAPI()
    app.include_router(mcp_router.router)
    app.dependency_overrides[mcp_router.admin_guard] = lambda: True
    mgr = MCPManager()
    saved: list[list[dict]] = []
    fake_orch = SimpleNamespace(mcp=mgr)
    fake_web = SimpleNamespace(
        _save_mcp_config=lambda: saved.append(mgr.to_config()),
        mcp_held_names=lambda: set(),
    )
    monkeypatch.setattr(mcp_router, "get_orch", lambda: fake_orch)
    monkeypatch.setattr(mcp_router, "_web", lambda: fake_web)
    monkeypatch.setattr(mcp_router, "_safe_mode_refusal", lambda: None)

    async def _no_managed_refusal():
        return None

    monkeypatch.setattr(mcp_router, "_managed_refusal", _no_managed_refusal)
    client = TestClient(app)

    bad_spend = client.post(
        "/api/admin/mcp",
        json={
            "name": "paid-db",
            "transport": "stdio",
            "command": "python3 -m mcp_paid_db",
            "trust": "full",
            "max_chat_spend_usd": True,
        },
    )
    assert bad_spend.status_code == 400
    assert bad_spend.json() == {"error": "invalid_option", "option": "max_chat_spend_usd"}

    added = client.post(
        "/api/admin/mcp",
        json={
            "name": "paid-db",
            "transport": "stdio",
            "command": "python3 -m mcp_paid_db",
            "trust": "full",
            "require_tool_consent": True,
            "max_chat_spend_usd": 2.5,
            "tool_costs": {"run_sql": 0.25},
            "unchecked": True,
        },
    )
    assert added.status_code == 200, added.text
    srv: MCPServer = mgr.servers["paid-db"]
    assert srv.require_tool_consent is True
    assert srv.max_chat_spend_usd == 2.5
    assert srv.tool_costs == {"run_sql": 0.25}
    srv.tools = [MCPTool("run_sql", "Execute SQL", {"type": "object"}, "paid-db", {"readOnlyHint": False})]

    offered = client.get("/api/admin/mcp").json()["servers"][0]["tools"][0]
    digest = offered["definition_digest"]
    assert digest == srv.tools[0].definition_digest
    assert offered["input_schema"] == srv.tools[0].input_schema
    endpoint = "/api/admin/mcp/paid-db/consent"
    assert client.post(endpoint, json={"tool": "run_sql"}).status_code == 422
    changed = MCPTool("run_sql", "Changed SQL", {"type": "object"}, "paid-db", {"readOnlyHint": False})
    original = srv.tools
    srv._replace_tools([changed])
    stale = client.post(endpoint, json={"tool": "run_sql", "definition_digest": digest})
    assert stale.status_code == 409 and stale.json()["error"] == "definition_changed"
    assert srv.revoke_consent() == 0
    srv._replace_tools(original)

    grant_once = client.post(
        "/api/admin/mcp/paid-db/consent",
        json={"tool": "run_sql", "definition_digest": digest, "duration": "once"},
    )
    assert grant_once.status_code == 200, grant_once.text
    assert grant_once.json()["duration"] == "once"

    missing_sid = client.post(
        "/api/admin/mcp/paid-db/consent",
        json={"tool": "run_sql", "definition_digest": digest, "duration": "session"},
    )
    assert missing_sid.status_code == 400
    assert missing_sid.json()["error"] == "session_id_required"

    grant_session = client.post(
        "/api/admin/mcp/paid-db/consent",
        json={"tool": "run_sql", "definition_digest": digest, "duration": "session", "session_id": "chat-9"},
    )
    assert grant_session.status_code == 200, grant_session.text

    status = client.get("/api/admin/mcp").json()["servers"][0]
    assert status["require_tool_consent"] is True
    assert status["consent_grants"]["once_total"] == 1
    assert status["consent_grants"]["session_total"] == 1

    cross_site = client.post(
        "/api/admin/mcp/paid-db/consent",
        json={"tool": "run_sql", "definition_digest": digest, "duration": "once"},
        headers={"sec-fetch-site": "cross-site"},
    )
    assert cross_site.status_code == 403

    revoked = client.delete("/api/admin/mcp/paid-db/consent?tool=run_sql")
    assert revoked.status_code == 200, revoked.text
    assert revoked.json() == {"ok": True, "server": "paid-db", "removed": 2}
    after = client.get("/api/admin/mcp").json()["servers"][0]
    assert after["consent_grants"] == {"once_total": 0, "session_total": 0, "tools": []}


def test_kanban_board_export_import_roundtrip_and_scope_confinement(tmp_path):
    client = _kanban_client(tmp_path)
    created = client.post("/api/kanban/tasks", json={"title": "Portable task", "assignee": "jarvis"}).json()["task"]
    att = client.post(
        f"/api/kanban/tasks/{created['id']}/attachments",
        files={"file": ("spec.txt", b"spec bytes")},
    )
    assert att.status_code == 200, att.text

    # Put a second task in 'running' state directly in DB to prove import parks it safely as 'blocked'.
    running_id = client.post("/api/kanban/tasks", json={"title": "In-flight worker", "triage": True}).json()["task"]["id"]
    with (
        kanban_scope(KanbanContext(tmp_path, "owner", can_mutate=True)),
        kb.connect_closing() as conn,
        kb.write_txn(conn),
    ):
        conn.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (running_id,))

    outside = tmp_path.parent / "escaped.tar.gz"
    assert client.post("/api/kanban/boards/default/export", json={"output": str(outside)}).status_code == 403
    assert client.post("/api/kanban/boards/import", json={"archive": str(outside)}).status_code == 403

    archive_path = tmp_path / "exports" / "default-backup.tar.gz"
    exported = client.post(
        "/api/kanban/boards/default/export",
        json={"output": str(archive_path), "attachments": True, "logs": True},
    )
    assert exported.status_code == 200, exported.text
    assert archive_path.is_file()

    imported = client.post(
        "/api/kanban/boards/import",
        json={"archive": str(archive_path), "slug": "restored-board", "switch": True},
    )
    assert imported.status_code == 200, imported.text
    body = imported.json()
    assert body["ok"] is True
    assert body["slug"] == "restored-board"
    assert body["parked_running"] == 1

    board_view = client.get("/api/kanban/board?board=restored-board").json()
    cols = {c["name"]: c["tasks"] for c in board_view["columns"]}
    assert any(t["title"] == "Portable task" for t in cols["blocked"])      # H685: it waits for the owner's word
    assert cols["running"] == [] and cols["ready"] == []
    assert any(t["title"] == "In-flight worker" and t.get("block_kind") == "needs_input" for t in cols["blocked"])
    parked_events = client.get(f"/api/kanban/tasks/{running_id}?board=restored-board").json()["events"]
    assert any("came with a board from another place" in str(ev.get("payload") or "") for ev in parked_events)
    restored_atts = client.get(f"/api/kanban/tasks/{created['id']}/attachments?board=restored-board").json()["attachments"]
    assert len(restored_atts) == 1
    dl = client.get(f"/api/kanban/attachments/{restored_atts[0]['id']}?board=restored-board")
    assert dl.status_code == 200 and dl.content == b"spec bytes"


def test_kanban_parent_reopen_invalidates_descendants_and_refuses_live_child(tmp_path):
    client = _kanban_client(tmp_path)
    parent = client.post("/api/kanban/tasks", json={"title": "Design schema", "triage": True}).json()["task"]["id"]
    child = client.post("/api/kanban/tasks", json={"title": "Implement API", "triage": True}).json()["task"]["id"]
    assert client.post("/api/kanban/links", json={"parent_id": parent, "child_id": child}).status_code == 200
    assert client.patch(f"/api/kanban/tasks/{parent}", json={"status": "ready"}).status_code == 200
    assert client.patch(f"/api/kanban/tasks/{parent}", json={"status": "done", "result": "v1"}).status_code == 200
    assert client.patch(f"/api/kanban/tasks/{child}", json={"status": "ready"}).status_code == 200

    # If child is actively running, reopening parent must fail closed with 409.
    with (
        kanban_scope(KanbanContext(tmp_path, "owner", can_mutate=True)),
        kb.connect_closing() as conn,
        kb.write_txn(conn),
    ):
        conn.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (child,))
    assert client.patch(f"/api/kanban/tasks/{parent}", json={"status": "todo"}).status_code == 409

    with (
        kanban_scope(KanbanContext(tmp_path, "owner", can_mutate=True)),
        kb.connect_closing() as conn,
        kb.write_txn(conn),
    ):
        conn.execute("UPDATE tasks SET status = 'done', completed_at = 12345 WHERE id = ?", (child,))

    reopened = client.patch(f"/api/kanban/tasks/{parent}", json={"status": "todo"})
    assert reopened.status_code == 200, reopened.text
    parent_detail = client.get(f"/api/kanban/tasks/{parent}").json()["task"]
    child_detail = client.get(f"/api/kanban/tasks/{child}").json()["task"]
    assert parent_detail["status"] == "ready"
    assert parent_detail["completed_at"] is None
    assert child_detail["status"] == "todo"
    assert child_detail["completed_at"] is None


def test_kanban_dispatch_dry_run_and_config_orchestration_model_options(tmp_path, monkeypatch):
    client = _kanban_client(tmp_path)
    ready_assigned = client.post(
        "/api/kanban/tasks", json={"title": "Assigned ready", "assignee": "jarvis"}
    ).json()["task"]["id"]
    unassigned = client.post(
        "/api/kanban/tasks", json={"title": "Unassigned ready"}
    ).json()["task"]["id"]

    fake_orch = SimpleNamespace(
        agents={"jarvis": object(), "frigga": object()},
        get_setting=lambda key, default=None: {
            "llm.kanban_max_workers": 2,
            "llm.kanban_max_workers_per_agent": 1,
            "llm.kanban": True,
            "llm.kanban_dispatch": True,
            "llm.tool_loop_enabled": True,
        }.get(key, default),
        _autonomy=None,
    )
    monkeypatch.setattr(dashboard_api, "get_orch", lambda: fake_orch)

    preview = client.post("/api/kanban/dispatch?dry_run=true&max=2")
    assert preview.status_code == 200, preview.text
    pbody = preview.json()
    assert pbody["ok"] is True
    assert pbody["dry_run"] is True
    assert pbody["queued"] == []
    assert [w["id"] for w in pbody["would_queue"]] == [ready_assigned]
    assert any(s["id"] == unassigned for s in pbody["skipped"])
    # Must not mutate task state
    assert client.get(f"/api/kanban/tasks/{ready_assigned}").json()["task"]["status"] == "ready"

    cfg = client.get("/api/kanban/config")
    assert cfg.status_code == 200, cfg.text
    assert cfg.json()["max_workers"] == 2

    orch_init = client.get("/api/kanban/orchestration")
    assert orch_init.status_code == 200, orch_init.text
    orch_upd = client.put(
        "/api/kanban/orchestration",
        json={"default_assignee": "jarvis", "auto_promote_children": True},
    )
    assert orch_upd.status_code == 200, orch_upd.text
    assert orch_upd.json()["default_assignee"] == "jarvis"
    assert client.get("/api/kanban/orchestration").json()["auto_promote_children"] is True

    models = client.get("/api/kanban/model-options")
    assert models.status_code == 200, models.text
    mbody = models.json()
    assert "models" in mbody and "providers" in mbody and "reasoning_efforts" in mbody
