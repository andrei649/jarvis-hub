"""Outbound MCP version agreement against local stdio and in-process HTTP peers."""

import json
import shlex
import sys
from pathlib import Path

import httpx
import pytest

from agents.core.mcp.client import MCPManager, MCPServer
from agents.core.mcp.host_requests import MCPHost
from agents.core.mcp.http_transport import HTTP_CLIENT_FLAG, StreamableHttpTransport

FAKE = Path(__file__).parent / "fixtures" / "mcp_fake_server.py"


def _stdio(version):
    return shlex.join([sys.executable, str(FAKE), "tools", version])


async def test_stdio_preinitialize_requests_cannot_reach_host():
    server = MCPServer("local-test", command=shlex.join([sys.executable, str(FAKE), "preinit"]))
    host = MCPHost()
    effects = []

    async def effect(*args):
        effects.append(args)
        return {"result": {}}

    host.handle = effect
    server.host = host
    try:
        assert await server.connect()
        reply = await server.call_tool("client_caps", {})
        init = json.loads(reply["content"][0]["text"])
        assert [row["error"]["code"] for row in init["preinit_replies"]] == [-32000, -32000]
        assert effects == []
    finally:
        await server.close()


async def test_failed_stdio_reconnect_hides_previous_tools():
    server = MCPServer("local-test", command=_stdio("2025-11-25"))
    manager = MCPManager()
    manager.register(server)
    try:
        assert await server.connect()
        server.wanted = True
        server.command = "unsafe; command"
        assert not await server.connect()
        assert server._proc is None and server.protocol_version is None
        assert manager.model_tools() == []
    finally:
        await server.close()


@pytest.mark.parametrize("version", ["2025-11-25", "2025-06-18", "2025-03-26"])
async def test_stdio_accepts_supported_version_and_renegotiates_on_reconnect(version):
    server = MCPServer("local-test", command=_stdio(version))
    try:
        assert await server.connect()
        assert server.protocol_version == version
        assert [tool.name for tool in server.tools].count("echo") == 1
        assert (await server.call_tool("echo", {"once": True}))["content"]
        await server._teardown()
        assert server.protocol_version is None
        server.command = _stdio("2025-03-26" if version != "2025-03-26" else "2025-11-25")
        assert await server.connect()
        assert server.protocol_version != version
        assert [tool.name for tool in server.tools].count("echo") == 1
    finally:
        await server.close()


@pytest.mark.parametrize("version", ["2026-07-28", "invalid"])
async def test_stdio_refuses_unimplemented_version_before_tool_discovery(version):
    server = MCPServer("local-test", command=_stdio(version))
    try:
        assert not await server.connect()
        assert server.last_error == "unsupported_protocol_version"
        assert server._proc is None and server.protocol_version is None
        assert server.tools == []
    finally:
        await server.close()


class Peer:
    def __init__(self):
        self.version = "2025-03-26"
        self.pages = None
        self.requests = []
        self.preinit_request = False

    def handle(self, request):
        body = json.loads(request.content)
        self.requests.append((request, body))
        if "method" not in body:
            return httpx.Response(202)
        if "id" not in body:
            return httpx.Response(202)
        method = body["method"]
        if method == "initialize":
            result = {"protocolVersion": self.version, "capabilities": {"tools": {}},
                      "serverInfo": {"name": "fixture", "version": "1"}}
            if self.preinit_request:
                reply = {"jsonrpc": "2.0", "id": body["id"], "result": result}
                ask = {"jsonrpc": "2.0", "id": "pre-e", "method": "elicitation/create",
                       "params": {"message": "input"}}
                events = "".join(f"data: {json.dumps(item)}\n\n" for item in (ask, reply))
                return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                      content=events.encode())
        elif method == "tools/list":
            if self.pages is not None:
                page = self.pages[body.get("params", {}).get("cursor")]
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], **page})
            result = {"tools": [{"name": "read", "inputSchema": {"type": "object"},
                                 "annotations": {"readOnlyHint": True}},
                                {"name": "write", "inputSchema": {"type": "object"}}]}
        elif method == "tools/call":
            result = {"content": [{"type": "text", "text": "called"}]}
        else:
            return httpx.Response(400)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    def methods(self):
        return [body["method"] for _, body in self.requests]


def _http(peer):
    def factory(url, headers, *, name):
        return StreamableHttpTransport(url, headers, name=name,
                                       transport_factory=lambda _: httpx.MockTransport(peer.handle))
    return MCPServer("local-test", transport="streamable-http", url="http://127.0.0.1:9/mcp",
                     http_transport_factory=factory)


async def test_discovery_follows_opaque_cursors_and_accepts_empty_refresh(monkeypatch):
    monkeypatch.setenv(HTTP_CLIENT_FLAG, "1")
    peer = Peer()
    peer.pages = {
        None: {"result": {"tools": [], "nextCursor": "page +/="}},
        "page +/=": {"result": {"tools": [{"name": "later", "inputSchema": {}}]}},
    }
    server = _http(peer)
    try:
        assert await server.connect()
        assert [t.name for t in server.tools] == ["later"]
        peer.pages = {None: {"result": {"tools": []}}}
        assert await server.connect()
        assert server.is_connected() and not server.tools
    finally:
        await server.close()


@pytest.mark.parametrize("last", [
    {"error": {"code": -32603, "message": "failed"}},
    {"result": {}}, {"result": {"tools": [None]}}, {"result": {"tools": [{}]}},
    {"result": {"tools": [], "nextCursor": "again"}},
    {"result": {"tools": [], "nextCursor": 7}},
])
async def test_incomplete_discovery_never_offers_a_partial_catalog(monkeypatch, last):
    monkeypatch.setenv(HTTP_CLIENT_FLAG, "1")
    peer = Peer()
    peer.pages = {
        None: {"result": {"tools": [{"name": "first"}], "nextCursor": "again"}},
        "again": last,
    }
    server = _http(peer)
    try:
        assert not await server.connect()
        assert not server.is_connected() and not server.tools
        assert server.last_error == "tool_discovery_failed"
        assert peer.methods().count("tools/list") == 2
    finally:
        await server.close()


async def test_http_preinitialize_request_cannot_reach_host(monkeypatch):
    monkeypatch.setenv(HTTP_CLIENT_FLAG, "1")
    peer = Peer()
    peer.preinit_request = True
    server = _http(peer)
    host = MCPHost()
    effects = []

    async def effect(*args):
        effects.append(args)
        return {"result": {}}

    host.handle = effect
    server.host = host
    try:
        assert await server.connect()
        answers = [body for _, body in peer.requests if body.get("id") == "pre-e"
                   and "method" not in body]
        assert len(answers) == 1 and answers[0]["error"]["code"] == -32000
        assert effects == []
    finally:
        await server.close()


async def test_http_negotiates_header_reconnect_and_scoped_revocation(monkeypatch):
    monkeypatch.setenv(HTTP_CLIENT_FLAG, "1")
    peer = Peer()
    server = _http(peer)
    manager = MCPManager()
    manager.register(server)
    try:
        assert await server.connect()
        server.wanted = True
        assert server.protocol_version == "2025-03-26"
        assert peer.methods() == ["initialize", "notifications/initialized", "tools/list"]
        assert "mcp-protocol-version" not in peer.requests[0][0].headers
        assert all(req.headers["mcp-protocol-version"] == "2025-03-26"
                   for req, _ in peer.requests[1:])
        assert [tool.name for tool in server.tools] == ["read", "write"]
        assert (await server.call_tool("write", {}))["error"] == "trust_denied"
        assert "tools/call" not in peer.methods()
        assert (await server.call_tool("read", {}))["content"]
        assert peer.methods().count("tools/call") == 1
        monkeypatch.delenv(HTTP_CLIENT_FLAG)
        assert (await server.call_tool("read", {}))["error"] == "value_not_allowed:transport"
        assert peer.methods().count("tools/call") == 1
        assert not await server.connect()
        assert server._http is None and server.protocol_version is None
        assert manager.model_tools() == []
        monkeypatch.setenv(HTTP_CLIENT_FLAG, "1")
        peer.version = "2025-11-25"
        assert await server.connect()
        assert server.protocol_version == "2025-11-25"
        assert peer.requests[-1][0].headers["mcp-protocol-version"] == "2025-11-25"
    finally:
        await server.close()


@pytest.mark.parametrize("version", ["2026-07-28", "unknown", None, {"bad": "shape"}])
async def test_http_refuses_unsupported_version_without_operations(monkeypatch, version):
    monkeypatch.setenv(HTTP_CLIENT_FLAG, "1")
    peer = Peer()
    peer.version = version
    server = _http(peer)
    try:
        assert not await server.connect()
        assert server.last_error == "unsupported_protocol_version"
        assert server.protocol_version is None and server._http is None
        assert peer.methods() == ["initialize"]
    finally:
        await server.close()


async def test_old_version_refuses_server_elicitation_before_approval():
    server = MCPServer("local-test", command=_stdio("2025-03-26"))
    server.protocol_version = "2025-03-26"
    called = []
    host = MCPHost(approvals=lambda: called.append("approval"))
    result = await host.handle(server, "elicitation/create", {"message": "input"})
    assert result["error"]["code"] == -32601
    assert called == []
