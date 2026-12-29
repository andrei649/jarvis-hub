"""H554: Nerva consent and spend gates against an independent MCP SDK server.

Run with NERVA_MCP_SDK_PYTHON pointing to an isolated Python environment with
the official ``mcp==1.22.0`` package (``tests/fixtures/mcp_sdk_peer/requirements.lock``); the
CI job ``mcp-independent-peer`` does. The SDK server writes its own receipts;
Nerva's transport and policy code are not mocked. These trials start at the outbound client;
``tests/test_h554_independent_hub.py`` starts at the approval card.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from agents.core.mcp.client import MCPServer

SDK_SERVER = '''\
import json
import os
from importlib.metadata import version
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolRequest, ListPromptsRequest, ListResourcesRequest, ToolAnnotations

assert version("mcp") == "1.22.0"

server = FastMCP("independent-proof", json_response=os.environ.get("PROOF_HTTP") == "json")
receipts = Path(os.environ["MCP_RECEIPTS"])

# Observe inbound calls before FastMCP validates arguments or runs a tool.
handlers = server._mcp_server.request_handlers
dispatch = handlers[CallToolRequest]
if os.environ.get("PROOF_EMPTY"):
    # FastMCP advertises empty resource/prompt surfaces unless their handlers are removed.
    handlers.pop(ListPromptsRequest)
    handlers.pop(ListResourcesRequest)

async def record(request):
    tool = request.params.name
    marker = (request.params.arguments or {}).get("marker")
    if marker != "lost-write":
        with receipts.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"tool": tool, "marker": marker}) + "\\n")
            out.flush()
            os.fsync(out.fileno())
    result = await dispatch(request)
    if marker == "lost-write" and not os.environ.get("PROOF_HTTP"):
        os._exit(0)  # The completed write has no reply; only an explicit reconnect follows.
    return result

handlers[CallToolRequest] = record

if not os.environ.get("PROOF_EMPTY"):
    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def probe(marker: str) -> str:
        """Return a synthetic marker."""
        return marker

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False))
    def mutate(marker: str) -> str:
        """Record a synthetic write."""
        if marker == "lost-write":
            with receipts.open("a", encoding="utf-8") as out:
                out.write(json.dumps({"tool": "mutate", "marker": marker}) + "\\n")
                out.flush()
                os.fsync(out.fileno())
        return marker

if os.environ.get("PROOF_HTTP"):
    import socket
    import uvicorn

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        # A connection can queue on the same socket while the SDK starts.
        print(sock.getsockname()[1], flush=True)
        app = server.streamable_http_app()

        async def drop_lost_reply(scope, receive, send):
            if scope["type"] != "http" or scope["method"] != "POST":
                return await app(scope, receive, send)
            events = []
            while True:
                event = await receive()
                events.append(event)
                if not event.get("more_body"):
                    break
            body = b"".join(event.get("body", b"") for event in events)

            async def replay():
                return events.pop(0) if events else await receive()

            async def discard(_event):
                return None

            lost = b'"lost-write"' in body
            await app(scope, replay, discard if lost else send)

        config = uvicorn.Config(drop_lost_reply, log_level="warning")
        uvicorn.Server(config).run(sockets=[sock])
else:
    server.run(transport="stdio")
'''


def _receipts(path: Path) -> list[dict[str, str]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture(params=["stdio", "sse", "json"])
async def sdk_endpoint(request, tmp_path: Path, monkeypatch):
    transport, empty = request.param if isinstance(request.param, tuple) else (request.param, False)
    async with sdk_server(transport, tmp_path, monkeypatch, empty=empty) as endpoint:
        yield endpoint


@asynccontextmanager
async def sdk_server(transport: str, tmp_path: Path, monkeypatch, *, empty: bool = False, source: str = SDK_SERVER):
    """The settings Nerva needs to reach one SDK server that writes ``receipts.jsonl``."""
    sdk_python = os.environ.get("NERVA_MCP_SDK_PYTHON")
    if not sdk_python:
        pytest.skip("set NERVA_MCP_SDK_PYTHON to isolated mcp==1.22.0 interpreter")
    assert Path(sdk_python).is_file(), "SDK interpreter is missing"

    script = tmp_path / "sdk_server.py"
    script.write_text(source, encoding="utf-8")
    receipts = tmp_path / "receipts.jsonl"
    receipts.touch()
    env = {"MCP_RECEIPTS": str(receipts)}
    if empty:
        env["PROOF_EMPTY"] = "1"
    if transport == "stdio":
        yield {"command": shlex.join([sdk_python, str(script)]), "cwd": str(tmp_path), "env": env}
        return

    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")
    for key in ("SYSTEMROOT", "PATH", "TEMP", "TMP"):
        if key in os.environ:
            env[key] = os.environ[key]
    process = await asyncio.create_subprocess_exec(
        sdk_python, str(script), cwd=tmp_path, env={**env, "PROOF_HTTP": transport},
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        port = int(await asyncio.wait_for(process.stdout.readline(), 15))
        yield {"transport": "streamable-http", "url": f"http://127.0.0.1:{port}/mcp"}
    finally:
        if process.returncode is None:
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 10)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise


@pytest.mark.asyncio
async def test_independent_sdk_receipts_for_consent_and_spend(tmp_path: Path, sdk_endpoint):
    receipts = tmp_path / "receipts.jsonl"
    server = MCPServer(
        "independent", **sdk_endpoint,
        trust="full",
        options={"require_tool_consent": True, "max_chat_spend_usd": 0.50,
                 "tool_costs": {"mutate": 0.25}},
    )
    try:
        assert await server.connect(), server.last_error
        assert server.protocol_version == "2025-06-18"
        assert {tool.name for tool in server.tools} == {"probe", "mutate"}
        assert next(tool for tool in server.tools if tool.name == "mutate").read_only is False

        # A read reaches the SDK; an unapproved write does not.
        assert (await server.call_tool("probe", {"marker": "read"}))["content"]
        assert _receipts(receipts) == [{"tool": "probe", "marker": "read"}]
        denied = await server.call_tool("mutate", {"marker": "deny"}, session_id="deny-chat")
        assert denied["error"] == "consent_required" and denied["retry"] is False
        assert _receipts(receipts) == [{"tool": "probe", "marker": "read"}]

        # A one-use grant permits exactly one server-side effect.
        server.grant_consent("mutate", duration="once", session_id="once-chat")
        assert (await server.call_tool("mutate", {"marker": "once"}, session_id="once-chat"))["content"]
        denied = await server.call_tool("mutate", {"marker": "second-once"}, session_id="once-chat")
        assert denied["error"] == "consent_required"
        assert [row["marker"] for row in _receipts(receipts)] == ["read", "once"]

        # A session grant expires when the caller's session instance changes.
        server.grant_consent("mutate", duration="session", session_id="expire-chat",
                             session_instance="first")
        assert (await server.call_tool("mutate", {"marker": "session"},
                                       session_id="expire-chat", session_instance="first"))["content"]
        denied = await server.call_tool("mutate", {"marker": "expired"},
                                        session_id="expire-chat", session_instance="second")
        assert denied["error"] == "consent_required"
        assert [row["marker"] for row in _receipts(receipts)] == ["read", "once", "session"]

        # Explicit revocation blocks the next call on the same live session.
        server.grant_consent("mutate", duration="session", session_id="revoke-chat")
        assert (await server.call_tool("mutate", {"marker": "before-revoke"},
                                       session_id="revoke-chat"))["content"]
        assert server.revoke_consent("mutate", session_id="revoke-chat") == 1
        denied = await server.call_tool("mutate", {"marker": "revoked"}, session_id="revoke-chat")
        assert denied["error"] == "consent_required"
        assert [row["marker"] for row in _receipts(receipts)] == [
            "read", "once", "session", "before-revoke"]

        # Two $0.25 calls fill this chat's $0.50 ceiling; the third stays local.
        server.grant_consent("mutate", duration="session", session_id="budget-chat")
        for marker in ("budget-one", "budget-two"):
            assert (await server.call_tool("mutate", {"marker": marker},
                                           session_id="budget-chat"))["content"]
        denied = await server.call_tool("mutate", {"marker": "over-budget"},
                                        session_id="budget-chat")
        assert denied["error"] == "spend_limit_exceeded"
        assert denied["reason"] == "chat_ceiling_reached" and denied["retry"] is False
        # A final successful round trip proves the channel stayed usable.
        assert (await server.call_tool("probe", {"marker": "end"}))["content"]
    finally:
        await server.close()
    assert [row["marker"] for row in _receipts(receipts)] == [
        "read", "once", "session", "before-revoke", "budget-one", "budget-two", "end"]


@pytest.mark.asyncio
@pytest.mark.parametrize("sdk_endpoint", ["stdio", "sse", "json"], indirect=True)
async def test_independent_sdk_lost_write_result_requires_explicit_reconnect(
    tmp_path: Path, sdk_endpoint,
):
    receipts = tmp_path / "receipts.jsonl"
    server = MCPServer("independent-lost-write", **sdk_endpoint, trust="full")
    try:
        assert await server.connect(), server.last_error
        result = await server.call_tool("mutate", {"marker": "lost-write"})
        assert result["error"] == "mcp_write_outcome_unknown" and result["retry"] is False
        assert _receipts(receipts) == [{"tool": "mutate", "marker": "lost-write"}]

        assert await server.connect(), server.last_error
        assert (await server.call_tool("probe", {"marker": "after-reconnect"}))["content"]
    finally:
        await server.close()
    assert _receipts(receipts) == [
        {"tool": "mutate", "marker": "lost-write"},
        {"tool": "probe", "marker": "after-reconnect"},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sdk_endpoint,filtered",
    [((transport, empty), not empty) for transport in ("stdio", "sse", "json")
     for empty in (True, False)],
    indirect=["sdk_endpoint"],
)
async def test_independent_sdk_empty_or_filtered_catalog_is_live(
    tmp_path: Path, sdk_endpoint, filtered: bool,
):
    server = MCPServer(
        "independent-empty", **sdk_endpoint,
        tools_allow=[] if filtered else None,
    )
    try:
        assert await server.connect(), server.last_error
        assert server.is_connected()
        assert server.tools == [] and server.utility_tools == []
        assert "result" in await server.request("ping")
        denied = await server.call_tool("probe", {"marker": "not-offered"})
        assert denied["error"] == ("tool_filtered" if filtered else "trust_denied")
    finally:
        await server.close()
    assert _receipts(tmp_path / "receipts.jsonl") == []
