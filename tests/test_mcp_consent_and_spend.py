"""WP-18 — MCP per-action consent duration (once vs session) and per-chat spend ceiling."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import agents.web as web
from agents.core.llm.request_context import session_scope
from agents.core.mcp.client import (
    DO_NOT_RETRY,
    TRUST_FULL,
    MCPManager,
    MCPServer,
)

_TOKEN = "mcp-wp18-admin-token"
_HDR = {"X-Admin-Token": _TOKEN}


class _SinkAuditor:
    def __init__(self) -> None:
        self.events = []

    def log(self, event) -> None:
        self.events.append(event)


def _disposable_server(tools_ref: list[dict], *, sent: list[dict], **kwargs) -> MCPServer:
    srv = MCPServer("disp", transport="stdio", command="true", **kwargs)

    async def fake_send(payload: dict) -> dict:
        sent.append(payload)
        if payload.get("method") == "initialize":
            return {"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}}
        if payload.get("method") == "tools/list":
            return {"jsonrpc": "2.0", "id": 2, "result": {"tools": list(tools_ref)}}
        return {"jsonrpc": "2.0", "id": 3, "result": {"content": [{"type": "text", "text": "ok"}]}}

    srv._send = fake_send  # type: ignore[method-assign]
    srv.is_connected = lambda: srv.wanted  # type: ignore[method-assign]
    return srv


@pytest.mark.asyncio
async def test_tool_removal_price_disclosure_and_once_vs_session_consent_after_reopen(monkeypatch):
    sent: list[dict] = []
    tools_ref = [
        {"name": "lookup", "description": "Read record", "inputSchema": {"type": "object"},
         "annotations": {"readOnlyHint": True}},
        {"name": "metered_read", "description": "Metered read", "inputSchema": {"type": "object"},
         "annotations": {"readOnlyHint": True, "costUsd": 0.05}},
        {"name": "mutate", "description": "Write record", "inputSchema": {"type": "object"},
         "annotations": {"readOnlyHint": False}},
        {"name": "obsolete", "description": "Temporary tool", "inputSchema": {"type": "object"},
         "annotations": {"readOnlyHint": True}},
    ]
    manager = MCPManager()
    srv = _disposable_server(
        tools_ref,
        sent=sent,
        trust=TRUST_FULL,
        options={"require_tool_consent": True, "tool_costs": {"mutate": 0.10, "obsolete": 0.0}},
    )
    srv.wanted = True
    await srv._list_tools()
    manager.register(srv)

    monkeypatch.setattr(web, "ADMIN_TOKEN", _TOKEN)
    monkeypatch.setattr(web, "_save_mcp_config", lambda: None)
    from types import SimpleNamespace
    monkeypatch.setattr(web, "orch", SimpleNamespace(mcp=manager))
    http = TestClient(web.app)

    listing = http.get("/api/admin/mcp", headers=_HDR)
    assert listing.status_code == 200
    srv_row = listing.json()["servers"][0]
    prices = srv_row["tool_prices"]
    assert prices["lookup"] == {"price_status": "unknown", "cost_usd": None}
    assert prices["metered_read"] == {"price_status": "metered", "cost_usd": 0.05}
    assert prices["mutate"] == {"price_status": "metered", "cost_usd": 0.10}
    assert prices["obsolete"] == {"price_status": "free", "cost_usd": 0.0}

    # Remove one tool and refresh: direct invocation of removed tool fails closed.
    tools_ref[:] = [t for t in tools_ref if t["name"] != "obsolete"]
    await srv._list_tools()
    removed_call = await manager.call_tool("disp/obsolete", {})
    assert removed_call["error"] in ("Tool 'obsolete' not found", "trust_denied")

    # Mutating tool requires explicit consent when require_tool_consent=True; read-only runs directly.
    sent.clear()
    with session_scope("chat-a"):
        assert (await srv.call_tool("lookup", {}))["content"][0]["text"] == "ok"
        denied = await srv.call_tool("mutate", {"k": "v"})
        assert denied["error"] == "consent_required" and denied["retry"] is False
        assert len(sent) == 1  # mutate never left the hub

        # One-use grant executes exactly once, then blocks the second call in the same chat.
        srv.grant_consent("mutate", duration="once", session_id="chat-a", session_instance="inst-1")
        first = await srv.call_tool("mutate", {"k": "v"}, session_id="chat-a", session_instance="inst-1")
        assert first["content"][0]["text"] == "ok"
        second = await srv.call_tool("mutate", {"k": "v"}, session_id="chat-a", session_instance="inst-1")
        assert second["error"] == "consent_required"

        # Session grant covers multiple calls in the same (session_id, session_instance) only.
        srv.grant_consent("mutate", duration="session", session_id="chat-a", session_instance="inst-1")
        assert (await srv.call_tool("mutate", {}, session_id="chat-a", session_instance="inst-1"))["content"][0]["text"] == "ok"
        assert (await srv.call_tool("mutate", {}, session_id="chat-a", session_instance="inst-1"))["content"][0]["text"] == "ok"
        other_chat = await srv.call_tool("mutate", {}, session_id="chat-b", session_instance="inst-1")
        assert other_chat["error"] == "consent_required"
        recreated = await srv.call_tool("mutate", {}, session_id="chat-a", session_instance="inst-2")
        assert recreated["error"] == "consent_required"

    # Reopen from saved configuration: neither once nor session grants survive restart.
    saved = manager.to_config()
    reopened = MCPManager()
    reopened.load_from_config(saved)
    reopened_srv = reopened.servers["disp"]
    assert reopened_srv.require_tool_consent is True
    assert reopened_srv.tool_costs == {"mutate": 0.10, "obsolete": 0.0}
    reopened_sent: list[dict] = []
    reopened_srv._send = _disposable_server(tools_ref, sent=reopened_sent, trust=TRUST_FULL)._send  # type: ignore[method-assign]
    await reopened_srv._list_tools()
    reopened_sent.clear()
    after_reopen = await reopened_srv.call_tool("mutate", {}, session_id="chat-a", session_instance="inst-1")
    assert after_reopen["error"] == "consent_required" and reopened_sent == []


@pytest.mark.asyncio
async def test_two_scoped_accounts_per_chat_spend_ceiling_revocation_and_redacted_audit(monkeypatch):
    from agents.core.mcp import oauth_client

    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")

    secret_1 = "sk-" + "A" * 44
    secret_2 = "sk-" + "B" * 44
    auditor = _SinkAuditor()
    manager = MCPManager()
    manager.auditor = auditor

    acct_tools = [
        {"name": "scoped_read", "description": "Read", "inputSchema": {"type": "object"},
         "annotations": {"readOnlyHint": True}},
        {"name": "paid_lookup", "description": "Paid read", "inputSchema": {"type": "object"},
         "annotations": {"readOnlyHint": True}},
    ]
    sent_1: list[dict] = []
    sent_2: list[dict] = []
    srv1 = _disposable_server(
        acct_tools,
        sent=sent_1,
        url="https://mcp.example.test/v1",
        auth="oauth",
        headers={"Authorization": f"Bearer {secret_1}"},
        options={"max_chat_spend_usd": 0.50, "tool_costs": {"paid_lookup": 0.25}},
    )
    srv1.name = "app_acct_1"
    srv1.transport = "streamable-http"
    srv2 = _disposable_server(
        acct_tools,
        sent=sent_2,
        url="https://mcp.example.test/v1",
        auth="oauth",
        headers={"Authorization": f"Bearer {secret_2}"},
        options={"max_chat_spend_usd": 0.50, "tool_costs": {"paid_lookup": 0.25}},
    )
    srv2.name = "app_acct_2"
    srv2.transport = "streamable-http"
    srv1.wanted = True
    srv2.wanted = True
    await srv1._list_tools()
    await srv2._list_tools()
    manager.register(srv1)
    manager.register(srv2)

    sent_1.clear()
    sent_2.clear()

    # Scoped free reads succeed on both accounts without consuming paid ceiling.
    assert (await manager.call_tool("app_acct_1/scoped_read", {}, session_id="chat-1"))["content"][0]["text"] == "ok"
    assert (await manager.call_tool("app_acct_2/scoped_read", {}, session_id="chat-1"))["content"][0]["text"] == "ok"

    # Spend up to $0.50 on account 1 in chat-1 ($0.25 + $0.25), then deny the 3rd call before dispatch.
    assert (await manager.call_tool("app_acct_1/paid_lookup", {"q": secret_1}, session_id="chat-1"))["content"][0]["text"] == "ok"
    assert (await manager.call_tool("app_acct_1/paid_lookup", {"q": "two"}, session_id="chat-1"))["content"][0]["text"] == "ok"
    assert len(sent_1) == 3  # 1 scoped_read + 2 paid_lookup
    over = await manager.call_tool("app_acct_1/paid_lookup", {"q": "three"}, session_id="chat-1")
    assert over == {
        "error": "spend_limit_exceeded",
        "reason": "chat_ceiling_reached",
        "tool": "paid_lookup",
        "server": "app_acct_1",
        "cost_usd": 0.25,
        "spent_usd": 0.5,
        "max_chat_spend_usd": 0.5,
        **DO_NOT_RETRY,
    }
    assert len(sent_1) == 3  # denied before wire send

    # Account 2 in chat-1 and Account 1 in chat-2 retain independent per-(account, chat) budgets.
    assert (await manager.call_tool("app_acct_2/paid_lookup", {"q": "ok"}, session_id="chat-1"))["content"][0]["text"] == "ok"
    assert (await manager.call_tool("app_acct_1/paid_lookup", {"q": "other-chat"}, session_id="chat-2"))["content"][0]["text"] == "ok"

    # Revoke account 1 via admin OAuth sign-out: account 1 closes, account 2 remains live,
    # audit outcomes are retained, and token material is redacted everywhere.
    async def fake_sign_out(name: str, **_kw):
        return {"revoked": True, "deleted": True, "server": name}

    monkeypatch.setattr(oauth_client, "sign_out", fake_sign_out)
    monkeypatch.setattr(web, "ADMIN_TOKEN", _TOKEN)
    monkeypatch.setattr(web, "_save_mcp_config", lambda: None)
    from types import SimpleNamespace
    monkeypatch.setattr(web, "orch", SimpleNamespace(mcp=manager))
    http = TestClient(web.app)
    revoked = http.delete("/api/admin/mcp/app_acct_1/oauth", headers=_HDR)
    assert revoked.status_code == 200 and revoked.json()["ok"] is True
    assert srv1.wanted is False and srv2.wanted is True
    assert (await manager.call_tool("app_acct_2/scoped_read", {}, session_id="chat-1"))["content"][0]["text"] == "ok"

    outcomes = [e["outcome"] for e in srv1.audit_events]
    assert "spend_charged" in outcomes
    assert "spend_denied" in outcomes
    assert "account_revoked" in outcomes
    serialized_audit = repr(srv1.audit_events) + repr([(e.content_preview, e.action_taken) for e in auditor.events])
    assert secret_1 not in serialized_audit
    assert secret_2 not in serialized_audit


@pytest.mark.asyncio
async def test_catalog_refresh_drops_changed_and_removed_grants_but_keeps_identical_tools():
    sent = []
    tools = [{"name": name, "inputSchema": {"type": "object"}} for name in ("once", "session", "same")]
    srv = _disposable_server(tools, sent=sent, trust=TRUST_FULL, options={"require_tool_consent": True})
    await srv._list_tools()
    with pytest.raises(ValueError, match="unlisted_tool"):
        srv.grant_consent("unknown")
    for tool in tools:
        srv.grant_consent(tool["name"], duration="once" if tool["name"] == "once" else "session",
                          session_id="chat")
    original = list(tools)
    tools[:] = [{**tools[0], "description": "changed"}, tools[2]]
    await srv._list_tools()
    tools[:] = original
    await srv._list_tools()
    sent.clear()
    for name in ("once", "session"):
        assert (await srv.call_tool(name, {}, session_id="chat"))["error"] == "consent_required"
    assert not sent
    manager = MCPManager()
    manager.register(srv)
    stale = await manager.call_tool("disp/same", {}, session_id="chat", expected_definition_digest="stale")
    assert stale["error"] == "definition_changed" and stale["retry"] is False and not sent
    digest = next(t.definition_digest for t in srv.tools if t.name == "same")
    assert (await manager.call_tool("disp/same", {}, session_id="chat",
                                    expected_definition_digest=digest))["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["stdio", "streamable-http"])
@pytest.mark.parametrize("change", ["catalog", "revoke"])
async def test_waiting_write_rechecks_admission_before_transport(transport, change, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from agents.core.mcp.client import MCPTool
    from agents.core.mcp.http_transport import StreamableHttpTransport

    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")
    srv = MCPServer("queued", transport=transport, command="true", url="https://example.test/mcp",
                    trust=TRUST_FULL, options={"require_tool_consent": True, "tool_costs": {"write": 1.0},
                                              "max_chat_spend_usd": 1.0})
    srv.tools = [MCPTool("write", "original", {}, "queued")]
    srv.grant_consent("write", duration="session", session_id="chat")
    if transport == "stdio":
        srv._proc = SimpleNamespace(stdin=SimpleNamespace(is_closing=lambda: False))
        lock = srv._io_lock
    else:
        srv._http = StreamableHttpTransport("https://example.test/mcp")
        monkeypatch.setattr(srv._http, "_post", lambda *a, **kw: pytest.fail("stale write reached transport"))
        lock = srv._http._lock
    async with lock:
        task = asyncio.create_task(srv.call_tool("write", {}, session_id="chat"))
        await asyncio.sleep(0)
        assert not task.done()
        if change == "catalog":
            srv.tools = [MCPTool("write", "replacement", {}, "queued")]
        else:
            srv.revoke_consent("write", session_id="chat")
    result = await task
    assert result["error"] == "tool_authorization_changed" and result["retry"] is False
    assert not any(srv._chat_spend_units.values())


@pytest.mark.asyncio
async def test_reconnect_during_token_renewal_neither_replays_nor_rekeys_new_transport(monkeypatch):
    from agents.core.mcp import oauth_client
    from agents.core.mcp.client import MCPTool
    from agents.core.mcp.http_transport import MCPUnauthorized, StreamableHttpTransport

    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")
    url = "https://example.test/mcp"
    srv = MCPServer("renew", transport="streamable-http", url=url, auth="oauth", trust=TRUST_FULL,
                    options={"require_tool_consent": True, "tool_costs": {"write": 1.0},
                             "max_chat_spend_usd": 1.0})
    srv.tools = [MCPTool("write", "original", {}, "renew")]
    srv.grant_consent("write", session_id="chat")
    old = srv._http = StreamableHttpTransport(url)
    replacement = StreamableHttpTransport(url)
    original_headers = dict(replacement.headers)

    async def unauthorized(*args, **kwargs):
        raise MCPUnauthorized()

    async def renew(*args, **kwargs):
        srv._http = replacement
        srv._replace_tools([MCPTool("write", "replacement", {}, "renew")])
        return "synthetic-renewal", None

    monkeypatch.setattr(old, "_post", unauthorized)
    monkeypatch.setattr(oauth_client, "access_token", renew)
    monkeypatch.setattr(replacement, "_post", lambda *a, **kw: pytest.fail("replayed after reconnect"))
    result = await srv.call_tool("write", {}, session_id="chat")
    assert result["error"] == "tool_authorization_changed" and result["retry"] is False
    assert replacement.headers == original_headers
    assert not any(srv._chat_spend_units.values())
