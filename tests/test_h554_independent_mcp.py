"""H554: Nerva consent and spend gates against an independent MCP SDK server.

Run with NERVA_MCP_SDK_PYTHON pointing to an isolated Python environment with
the official ``mcp==1.22.0`` package. The SDK server writes its own receipts;
Nerva's transport and policy code are not mocked.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
from pathlib import Path

import pytest

from agents.core.mcp.client import MCPServer

SDK_SERVER = '''\
import json
import os
from importlib.metadata import version
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolRequest, ToolAnnotations

assert version("mcp") == "1.22.0"

server = FastMCP("independent-proof", json_response=os.environ.get("PROOF_HTTP") == "json")
receipts = Path(os.environ["MCP_RECEIPTS"])

# Observe inbound calls before FastMCP validates arguments or runs a tool.
handlers = server._mcp_server.request_handlers
dispatch = handlers[CallToolRequest]

async def record(request):
    tool = request.params.name
    marker = (request.params.arguments or {}).get("marker")
    with receipts.open("a", encoding="utf-8") as out:
        out.write(json.dumps({"tool": tool, "marker": marker}) + "\\n")
        out.flush()
        os.fsync(out.fileno())
    return await dispatch(request)

handlers[CallToolRequest] = record

@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def probe(marker: str) -> str:
    """Return a synthetic marker."""
    return marker

@server.tool(annotations=ToolAnnotations(readOnlyHint=False))
def mutate(marker: str) -> str:
    """Record a synthetic write."""
    return marker

if os.environ.get("PROOF_HTTP"):
    import socket
    import uvicorn

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        # A connection can queue on the same socket while the SDK starts.
        print(sock.getsockname()[1], flush=True)
        config = uvicorn.Config(server.streamable_http_app(), log_level="warning")
        uvicorn.Server(config).run(sockets=[sock])
else:
    server.run(transport="stdio")
'''


def _receipts(path: Path) -> list[dict[str, str]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture(params=["stdio", "sse", "json"])
async def sdk_endpoint(request, tmp_path: Path, monkeypatch):
    sdk_python = os.environ.get("NERVA_MCP_SDK_PYTHON")
    if not sdk_python:
        pytest.skip("set NERVA_MCP_SDK_PYTHON to isolated mcp==1.22.0 interpreter")
    assert Path(sdk_python).is_file(), "SDK interpreter is missing"

    script = tmp_path / "sdk_server.py"
    script.write_text(SDK_SERVER, encoding="utf-8")
    receipts = tmp_path / "receipts.jsonl"
    receipts.touch()
    env = {"MCP_RECEIPTS": str(receipts)}
    if request.param == "stdio":
        yield {"command": shlex.join([sdk_python, str(script)]), "cwd": str(tmp_path), "env": env}
        return

    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")
    for key in ("SYSTEMROOT", "PATH", "TEMP", "TMP"):
        if key in os.environ:
            env[key] = os.environ[key]
    process = await asyncio.create_subprocess_exec(
        sdk_python, str(script), cwd=tmp_path, env={**env, "PROOF_HTTP": request.param},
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
