"""Regression tests for the outbound MCP client (agents/core/mcp/client.py).

`MCPServer._send` calls `asyncio.wait_for`, but `asyncio` used to be imported
only locally inside `connect()` — so on the request path `asyncio` was undefined.
The resulting `NameError` was swallowed by the broad `except Exception` in
`_send`, which returned `{}`. Net effect: every outbound MCP request silently
failed (initialize / tools/list / tools/call all returned empty), with no crash
to reveal it. These tests exercise `_send` with a fake subprocess so the import
regression fails loudly instead of degrading to an empty response.
"""
import asyncio
import sys
from pathlib import Path

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))

from agents.core.mcp.client import MCPManager, MCPServer


class _FakeStdin:
    def is_closing(self) -> bool:
        return False

    def write(self, data: bytes) -> None:
        pass

    async def drain(self) -> None:
        pass


class _FakeStdout:
    def __init__(self, line: bytes):
        self._line = line

    async def readline(self) -> bytes:
        return self._line


class _FakeProc:
    def __init__(self, response: bytes):
        self.stdin = _FakeStdin()
        self.stdout = _FakeStdout(response)


class _FakeConnectProc:
    def __init__(self):
        self.stdin = _FakeStdin()
        self.stdout = _FakeStdout(b'{"jsonrpc":"2.0","id":1,"result":{}}\n')
        self.stderr = None
        self.returncode = None


async def test_stalled_local_writes_expire_including_host_replies():
    for stall_on in (1, 2):
        server = MCPServer("slow", command="echo")
        server.request_timeout = 0.05
        proc = server._proc = _FakeProc(b'{"jsonrpc":"2.0","id":"peer","method":"ping"}\n')
        writes = 0

        async def stall(stall_on=stall_on):
            nonlocal writes
            writes += 1
            if writes == stall_on:
                await asyncio.Event().wait()

        proc.stdin.drain = stall
        assert not await asyncio.wait_for(server.request("ping"), 2)
        assert writes == stall_on
        assert not server._io_lock.locked()


async def test_waiting_on_one_pipe_does_not_consume_shared_read_slots():
    slow = MCPServer("slow", command="echo")
    fast = MCPServer("fast", command="echo")
    slow._proc = _FakeProc(b"")
    fast._proc = _FakeProc(b'{"id":1,"result":{"ok":true}}\n')
    started = asyncio.Event()
    release = asyncio.Event()

    async def hold():
        started.set()
        await release.wait()

    slow._proc.stdin.drain = hold
    calls = [asyncio.create_task(slow.request("resources/read")) for _ in range(2)]
    try:
        await asyncio.wait_for(started.wait(), 2)
        result = await asyncio.wait_for(fast.request("resources/read"), 2)
        assert result["result"]["ok"]
    finally:
        release.set()
        await asyncio.gather(*calls)


async def test_shutdown_starts_every_close_even_if_a_peer_stalls_or_raises():
    manager = MCPManager()
    done = asyncio.Event()
    release = asyncio.Event()

    async def broken():
        raise RuntimeError("close failed")

    async def healthy():
        done.set()

    for name, close in (("slow", release.wait), ("broken", broken), ("fast", healthy)):
        server = MCPServer(name, command="echo")
        server.close = close
        manager.register(server)
    closing = asyncio.create_task(manager.close_all())
    try:
        await asyncio.wait_for(done.wait(), 2)
    finally:
        release.set()
        await closing


async def test_send_roundtrips_response_without_nameerror():
    # Before the fix `asyncio.wait_for` raised NameError (asyncio unimported on
    # this path); the broad except turned it into {}. A real response must come
    # back now, proving asyncio is in scope.
    srv = MCPServer("test", transport="stdio", command="echo")
    srv._proc = _FakeProc(b'{"jsonrpc": "2.0", "id": 1, "result": {"ok": true}}\n')
    resp = await srv._send({"jsonrpc": "2.0", "method": "ping", "id": 1})
    assert resp == {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}


async def test_send_returns_empty_when_not_connected():
    # Existing fast-fail path is preserved: no proc → warn + {}.
    srv = MCPServer("test", transport="stdio", command="echo")
    assert await srv._send({"jsonrpc": "2.0", "id": 1}) == {}


async def test_stdio_connect_passes_cwd_and_env_without_shell(monkeypatch):
    exec_calls = []

    async def fake_exec(*argv, **kwargs):
        exec_calls.append((argv, kwargs))
        return _FakeConnectProc()

    monkeypatch.setattr("agents.core.mcp.client.asyncio.create_subprocess_exec", fake_exec)

    srv = MCPServer(
        "worldview",
        transport="stdio",
        command="node dist/server.js",
        cwd="worldview/mcp",
        env={"WORLDVIEW_MCP_SECRET": "shared-secret"},
    )
    await srv.connect()

    assert exec_calls[0][0] == ("node", "dist/server.js")
    assert exec_calls[0][1]["cwd"] == "worldview/mcp"
    assert exec_calls[0][1]["env"]["WORLDVIEW_MCP_SECRET"] == "shared-secret"
