"""H651: a tool server is installed and removed, and other programs are let in and put out again.

One hub, as a person runs it, on a throwaway profile. The owner's side is ``nerva mcp``. The other
side is never Nerva's word: a tool server in a process of its own writes down each call it gets,
and the programs that connect to Nerva are processes of their own as well.

``plain`` is a small server or client of these tests and always runs. ``sdk`` is the official MCP SDK
and needs NERVA_MCP_SDK_PYTHON (the CI job ``mcp-independent-peer`` sets it).
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from agents.cli.nerva import Context, main
from tests.support.fake_openai_server import FakeOpenAIServer
from tests.support.rehearsal_hub import rehearsal

pytestmark = pytest.mark.timeout(290)   # two starts of a real hub

ROOT = Path(__file__).resolve().parents[1]
PLAIN_SERVER = ROOT / "tests" / "support" / "scripted_mcp_server.py"
KINDS = ("plain", "sdk")

#: The official SDK's server: every request is written down before the SDK looks at it.
SDK_SERVER = '''\
import json, sys
from importlib.metadata import version
from pathlib import Path
from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolRequest, ToolAnnotations

assert version("mcp") == "1.22.0"
server, receipts = FastMCP("ledger"), Path(sys.argv[1])
handlers = server._mcp_server.request_handlers
dispatch = handlers[CallToolRequest]

async def write_down(request):
    with receipts.open("a", encoding="utf-8") as out:
        out.write(json.dumps({"tool": request.params.name, "arguments": request.params.arguments}) + "\\n")
    return await dispatch(request)

handlers[CallToolRequest] = write_down

@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def look(line: str) -> str:
    """Reads the ledger."""
    return line

@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def count(line: str) -> str:
    """Counts the ledger."""
    return line

server.run(transport="stdio")
'''

#: One visit of the official SDK's client: connect, list the tools, call the ones it was told to.
SDK_CLIENT = '''\
import asyncio, json, sys
from importlib.metadata import version
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

assert version("mcp") == "1.22.0"
to, calls, seen = *json.loads(sys.stdin.read()), {"answers": []}

async def visit():
    way = (streamablehttp_client(to["url"], headers=to["headers"]) if "url" in to
           else stdio_client(StdioServerParameters(**to)))
    async with way as streams, ClientSession(*streams[:2]) as session:
        seen["server"] = (await session.initialize()).serverInfo.name
        seen["tools"] = [tool.name for tool in (await session.list_tools()).tools]
        for tool, given in calls:
            got = await session.call_tool(tool, given if isinstance(given, dict) else {"text": given})
            seen["answers"].append([bool(got.isError), got.content[0].text])

try:
    asyncio.run(asyncio.wait_for(visit(), 60))
except Exception as exc:
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    seen["refused"] = f"{type(exc).__name__}: {exc}"
print(json.dumps(seen))
'''

#: The same visit with nothing but the standard library.
PLAIN_CLIENT = '''\
import json, os, subprocess, sys, urllib.error, urllib.request

to, calls, seen = *json.loads(sys.stdin.read()), {"answers": []}
if "url" in to:
    def send(message):
        request = urllib.request.Request(to["url"], json.dumps(message).encode(), {
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream", **to["headers"]})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=60) as reply:
                return json.loads(reply.read() or b"null")
        except urllib.error.HTTPError as refusal:
            return {"error": f"HTTP {refusal.code} {refusal.read().decode()}"}
else:
    bridge = subprocess.Popen([to["command"], *to["args"]], env={**os.environ, **to["env"]}, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    def send(message):
        bridge.stdin.write(json.dumps(message).encode() + b"\\n")
        bridge.stdin.flush()
        return json.loads(bridge.stdout.readline()) if "id" in message else None

def ask(number, method, **params):
    reply = send({"jsonrpc": "2.0", "id": number, "method": method, "params": params})
    if "error" in reply:
        raise SystemExit(print(json.dumps({**seen, "refused": str(reply["error"])})))
    assert reply["id"] == number, reply
    return reply["result"]

seen["server"] = ask(1, "initialize", protocolVersion="2025-06-18", capabilities={},
                     clientInfo={"name": "plain", "version": "1"})["serverInfo"]["name"]
send({"jsonrpc": "2.0", "method": "notifications/initialized"})
seen["tools"] = [tool["name"] for tool in ask(2, "tools/list")["tools"]]
for number, (tool, given) in enumerate(calls, 3):
    got = ask(number, "tools/call", name=tool, arguments=given if isinstance(given, dict) else {"text": given})
    seen["answers"].append([got["isError"], got["content"][0]["text"]])
print(json.dumps(seen))
'''


class Model(FakeOpenAIServer):
    """Calls ``look`` when it is asked to and is offered it; says so when it is not."""

    def tool_choice(self, payload: dict) -> dict | None:
        turn = payload["messages"][max(i for i, m in enumerate(payload["messages"]) if m["role"] == "user"):]
        asked = re.findall(r"Look up (\w+)", str(turn[0]["content"]))
        offered = [tool["function"]["name"] for tool in payload.get("tools") or []]
        look = [name for name in offered if name.startswith("mcp__") and name.endswith("__look")]
        if not asked or len(turn) > 1 or not look:
            return None
        return {"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": "", "tool_calls": [
            {"id": f"call_{asked[-1]}", "type": "function",
             "function": {"name": look[0], "arguments": json.dumps({"line": asked[-1]})}}]}}

    def reply(self, system: str, prompt: str) -> str:
        return "The kettle is on."

    def offered(self) -> set[str]:
        """The tools of MCP servers that the model was shown since the last time."""
        sent, self.requests[:] = [row["body"] for row in self.requests], []
        return {tool["function"]["name"] for body in sent for tool in body.get("tools") or []
                if tool["function"]["name"].startswith("mcp__")}


class Place:
    def __init__(self, hub, model, folder: Path):
        self.hub, self.model, self.folder = hub, model, folder
        self.sdk = os.environ.get("NERVA_MCP_SDK_PYTHON")
        for name, text in (("sdk_server", SDK_SERVER), ("sdk_client", SDK_CLIENT), ("plain_client", PLAIN_CLIENT)):
            (folder / f"{name}.py").write_text(text, encoding="utf-8")
        (folder / "tools.json").write_text(json.dumps([
            {"name": name, "description": does, "annotations": {"readOnlyHint": True},
             "inputSchema": {"type": "object", "properties": {"line": {"type": "string"}}}}
            for name, does in (("look", "Reads the ledger."), ("count", "Counts the ledger."))]), encoding="utf-8")

    def python(self, kind: str) -> str:
        if kind == "plain":
            return sys.executable
        if not self.sdk:
            pytest.skip("set NERVA_MCP_SDK_PYTHON to isolated mcp==1.22.0 interpreter")
        assert Path(self.sdk).is_file(), "SDK interpreter is missing"
        return self.sdk

    def nerva(self, *argv: str, code: int = 0) -> str:
        """``nerva mcp …``, as the owner types it."""
        out, err = io.StringIO(), io.StringIO()
        got = main(["mcp", *argv], context=Context(out=out, err=err, inp=io.StringIO(""), environ={
            "JARVIS_ADMIN_TOKEN": self.hub._token, "NERVA_HUB_URL": f"http://127.0.0.1:{self.hub.port}"}))
        assert got == code, (argv, got, out.getvalue(), err.getvalue())
        return out.getvalue()

    def inbound(self, *argv: str) -> dict:
        return json.loads(self.nerva("inbound", *argv, "--json"))

    def receipts(self, name: str) -> Path:
        path = self.folder / f"{name}.jsonl"
        path.touch()
        return path

    def server_command(self, kind: str, receipts: Path | None = None) -> str:
        what = ((PLAIN_SERVER, self.folder / "tools.json") if kind == "plain" else (self.folder / "sdk_server.py",))
        # Double quotes and forward slashes are read alike on every system.
        return " ".join(f'"{Path(part).as_posix()}"' for part in (self.python(kind), *what, receipts or self.receipts(kind)))

    def say(self, text: str) -> str:
        return self.hub.json("POST", "/chat", {"message": text})["reply"]

    def visit(self, kind: str, way: str, token: str, *calls: tuple[str, str | dict]) -> dict:
        """One visit of an independent program, set up with what ``nerva mcp inbound`` prints. A
        call is a tool with the question to it, or with its arguments."""
        told = self.inbound()
        if way == "http":
            to = {"url": told["url"], "headers": {"Authorization": f"Bearer {token}"} if token else {}}
        else:
            bridge = told["bridge"]
            to = {"command": bridge["command"], "args": bridge["args"], "env": {bridge["token_env"]: token}}
        done = subprocess.run([self.python(kind), str(self.folder / f"{kind}_client.py")],  # nosec B603
                              input=json.dumps([to, calls]), capture_output=True, text=True, encoding="utf-8",
                              timeout=100, check=False)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)


@pytest.fixture(scope="module")
def place(tmp_path_factory):
    folder = tmp_path_factory.mktemp("h651")
    with Model() as model, rehearsal(folder, model=model, seconds=280) as hub:
        hub.start()
        hub.json("PUT", "/api/admin/settings/llm", {"values": {"tool_loop_enabled": True}})
        yield Place(hub, model, folder)


@pytest.mark.parametrize("kind", KINDS)
def test_an_installed_server_serves_a_chat_and_a_removed_one_is_gone(place, kind):
    receipts, name = place.receipts(kind), f"ledger-{kind}"
    # Installed with one of its two tools, which is what a conversation gets.
    place.nerva("add", name, "--command", place.server_command(kind), "--tools", "look")
    place.model.offered()
    place.say("Look up kettle")
    assert json.loads(receipts.read_text(encoding="utf-8")) == {"tool": "look", "arguments": {"line": "kettle"}}
    [offered] = place.model.offered()
    assert offered.endswith("__look")

    # Removed: no conversation is offered the tool, and nothing reaches the server.
    place.nerva("remove", name)
    assert name not in place.nerva("list")
    place.say("Look up teapot")
    assert place.model.offered() == set()
    assert len(receipts.read_text(encoding="utf-8").splitlines()) == 1


@pytest.mark.parametrize("kind", KINDS)
def test_a_program_gets_in_only_while_the_owner_lets_it(place, kind):
    place.python(kind)
    # Off, as it is until the owner turns it on, also for a program on this machine with a good token.
    assert place.inbound("off")["enabled"] is False
    mine, other = place.inbound("token", f"{kind}-desk"), place.inbound("token", f"{kind}-lamp")
    assert "403" in place.visit(kind, "http", mine["token"])["refused"]

    # On: a program needs the token made for it, sees the agents and gets an agent's answer.
    place.inbound("on", "--all-agents")
    for way in ("http", "stdio"):
        seen = place.visit(kind, way, mine["token"], ("ask_jarvis", "Is the kettle on?"),
                           ("ask_frigga", "What is in the family diary?"), ("ask_jarvis", "/pause"),
                           ("ask_jarvis", "unload the model"))
        assert seen["answers"][0] == [False, "The kettle is on."]
        # An agent that stays on this machine is not handed to a program whose model may be elsewhere.
        assert seen["answers"][1][0] is True and "not exposed" in seen["answers"][1][1]
        # Nothing here administers the hub (docs/decisions/2026-12-24-mcp-remote-administration.md).
        assert len(seen["tools"]) > 1 and all(tool.startswith("ask_") for tool in seen["tools"])
        assert "ask_frigga" not in seen["tools"]
        assert "/pause is an owner command" in seen["answers"][2][1]
        assert seen["answers"][3][0] is True and "owner identity is required" in seen["answers"][3][1]
    assert "401" in place.visit(kind, "http", "")["refused"]

    # Only the agents the owner names, at once.
    place.inbound("on", "--agents", "jarvis")
    seen = place.visit(kind, "http", mine["token"], ("ask_vision", "Hello?"))
    assert seen["tools"] == ["ask_jarvis"] and seen["answers"][0][0] is True

    # Taken back: that program is out at its next request, the other one is not.
    place.inbound("revoke", mine["token_id"])
    assert "401" in place.visit(kind, "http", mine["token"])["refused"]
    assert place.visit(kind, "http", other["token"])["tools"] == ["ask_jarvis"]

    # Off again: nobody gets in.
    place.inbound("off")
    assert "403" in place.visit(kind, "http", other["token"])["refused"]


def test_a_restart_brings_back_no_removed_server_and_no_revoked_program(place):
    receipts = place.receipts("restart")
    for name in ("ledger-kept", "ledger-gone"):
        place.nerva("add", name, "--command", place.server_command("plain", receipts), "--tools", "look")
    place.nerva("remove", "ledger-gone")
    place.inbound("on", "--agents", "jarvis")
    gone, kept = place.inbound("token", "gone"), place.inbound("token", "kept")
    place.inbound("revoke", gone["token_id"])

    port = place.hub.port
    place.hub.stop()
    place.hub.start(port=port)

    assert [row["name"] for row in place.hub.json("GET", "/api/admin/mcp")["servers"]] == ["ledger-kept"]
    assert place.visit("plain", "http", kept["token"])["tools"] == ["ask_jarvis"]
    # The program is told why, and what helps.
    refused = place.visit("plain", "stdio", gone["token"])["refused"]
    assert "taken back" in refused and "nerva mcp inbound token" in refused
    place.inbound("off")
    place.nerva("remove", "ledger-kept")


def test_ci_runs_these_trials_against_the_official_sdk():
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    script = "\n".join(str(step.get("run", "")) for step in workflow["jobs"]["mcp-independent-peer"]["steps"])
    assert f"tests/{Path(__file__).name}" in script
