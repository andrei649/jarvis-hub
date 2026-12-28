"""H556 — a flaky or slow MCP server does not wedge or slow the rest of Nerva.

From the owner's side: with servers connected at boot, a restarted hub offers the tools it
saw last time without starting anything, and a server starts at its first use. The saved
list is sealed, belongs to exactly the configuration it was read from, and runs out when
the server says so. A server that hangs (while starting, on a call, on the keepalive) costs
its own slot and nobody else's, and stopping the hub takes seconds and leaves no process.

Everything runs against ``tests/fixtures/mcp_flaky_server.py`` over real pipes.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from agents.cli.mcp_manage import _show_list
from agents.core.agent_runtime import AgentToolRuntime
from agents.core.inspector import build_inspector
from agents.core.llm.tool_protocol import ToolCall, ToolTurn
from agents.core.mcp import client as client_mod
from agents.core.mcp import process_guard
from agents.core.mcp.client import MCPManager, MCPServer
from agents.core.mcp.http_transport import StreamableHttpTransport
from agents.core.mcp.model_bridge import MCPModelBridge
from agents.core.mcp.resilience import ReconnectPolicy
from agents.core.tool_rpc import ToolRPCServer
from agents.core.tool_setup import server_notes

ROOT = Path(__file__).resolve().parent.parent
FAKE = ROOT / "tests" / "fixtures" / "mcp_flaky_server.py"
LINUX = sys.platform.startswith("linux")
DAY = 86400.0


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    """A data folder of its own, and no e-stop."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
    return tmp_path / "data"


class Peer:
    """One flaky server: its saved configuration, what it does, and what it did."""

    def __init__(self, root: Path, name: str, **spec):
        self.name, self.path = name, root / f"{name}.json"
        self.does(**spec)
        self.row = {"name": name, "transport": "stdio", "trust": "full",
                    "command": shlex.join([sys.executable, str(FAKE), str(self.path)])}

    def does(self, **spec):
        self.path.write_text(json.dumps(spec), encoding="utf-8")

    def _log(self, kind):
        with contextlib.suppress(FileNotFoundError):
            lines = Path(f"{self.path}.log").read_text(encoding="utf-8").splitlines()
            return [line.split(" ", 1)[1] for line in lines if line.startswith(kind + " ")]
        return []

    @property
    def pids(self):
        return [int(p) for p in self._log("start")]

    @property
    def calls(self):
        return self._log("call")


@pytest.fixture
def peer(tmp_path):
    return lambda name="docs", **spec: Peer(tmp_path, name, **spec)


@pytest.fixture
async def boot():
    """``await boot(peer, ...)``: a hub that starts with these servers saved."""
    managers = []

    async def start(*rows, policy=None, interval=5.0, autoconnect=True):
        manager = MCPManager(policy=policy)
        manager.load_from_config([getattr(r, "row", r) for r in rows])
        manager.start(autoconnect=autoconnect, interval=interval)
        managers.append(manager)
        return manager

    yield start
    for manager in managers:
        await manager.close_all()


async def _until(check, seconds=15.0):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "it did not happen in time"
        await asyncio.sleep(0.02)


def _names(manager):
    return {row["tool"] for row in manager.model_tools()}


async def _seen_once(boot, *peers):
    """The hub ran before with these servers connected, and was stopped."""
    manager = await boot(*peers, autoconnect=False)
    assert all((await manager.connect_all()).values())
    await manager.close_all()


def _alive(pid):
    return process_guard._alive(pid)


class Remote:
    """A remote server (HTTP) that says ``behaves(tool)`` to a call: a response, an awaitable
    or an exception. Everything else it answers at once."""

    def __init__(self, monkeypatch, behaves, *, name, era="handshake", tools=("good", "bad"), **options):
        monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")
        self.behaves, self.calls, self.name, self.era = behaves, [], name, era
        self.tools = [t if isinstance(t, dict) else {
            "name": t, "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}}
            for t in tools]
        self.row = {"name": name, "transport": "streamable-http", "trust": "full",
                    "url": "http://127.0.0.1:9/mcp", **options}

    async def handle(self, request):
        body = json.loads(request.content)
        if "id" not in body:
            return httpx.Response(202)
        method, params = body["method"], body.get("params") or {}
        if method == "tools/call":
            self.calls.append(params["name"])
            if params["name"] == "bad":
                said = self.behaves()
                said = await said if asyncio.iscoroutine(said) else said
                if isinstance(said, Exception):
                    raise said
                return said
        results = {
            "initialize": {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}},
            "server/discover": {"supportedVersions": ["2026-07-28"], "capabilities": {"tools": {}},
                                "resultType": "complete"},
            "tools/list": {"tools": self.tools},
            "tools/call": {"content": [{"type": "text", "text": "fine"}]}}
        unknown = "server/discover" if self.era == "handshake" else "initialize"
        if method not in results or method == unknown:
            return httpx.Response(400)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": results[method]})

    def attach(self, manager):
        def factory(url, headers, *, name, timeout=10.0, **_kw):
            return StreamableHttpTransport(url, headers, name=name, timeout=timeout,
                                           transport_factory=lambda _: httpx.MockTransport(self.handle))
        srv = manager.servers[self.name]
        srv._http_factory = factory
        return srv


async def _remote_up(boot, remote):
    manager = await boot(remote, autoconnect=False, interval=3600)
    srv = remote.attach(manager)
    assert await manager.connect_server(remote.name)
    return manager, srv


@contextlib.asynccontextmanager
async def _loop_watched():
    """The longest time the event loop served nobody, in ``worst[0]``."""
    worst = [0.0]

    async def beat():
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.01)
            worst[0], last = max(worst[0], time.monotonic() - last), time.monotonic()

    task = asyncio.create_task(beat())
    try:
        yield worst
    finally:
        task.cancel()


@contextlib.contextmanager
def _left_by_a_dead_hub(home, peer):
    """*peer* runs on after the hub that started it was killed (and it ignores SIGTERM)."""
    dead = subprocess.Popen([sys.executable, "-c", ""])
    dead.wait()
    left = subprocess.Popen(shlex.split(peer.row["command"]), stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, start_new_session=True)
    try:
        home.mkdir(parents=True, exist_ok=True)
        process_guard._store(home / process_guard.REGISTRY_NAME, {str(left.pid): {
            "server": peer.name, "hub_pid": dead.pid, "start": process_guard._start_time(left.pid),
            "at": time.time()}})
        end = time.monotonic() + 10
        while left.pid not in peer.pids and time.monotonic() < end:
            time.sleep(0.01)
        yield left
    finally:
        left.kill()
        left.wait()


# ── lazy connection ─────────────────────────────────────────────────────────


async def test_a_restarted_hub_offers_the_tools_and_starts_the_server_at_its_first_call(boot, peer):
    docs = peer()
    await _seen_once(boot, docs)
    manager = await boot(docs)
    await _until(lambda: _names(manager))
    assert {"read", "write", "list_resources"} <= _names(manager)
    srv = manager.servers["docs"]
    await manager.tick()                                 # the supervisor leaves it alone
    assert len(docs.pids) == 1 and not srv.is_connected()
    assert srv.health.status()["state"] == "lazy"

    # A model turn, through the governed tool loop.
    rpc = ToolRPCServer()
    bridge = MCPModelBridge(rpc, lambda: manager)
    runtime = AgentToolRuntime(rpc, enabled=lambda: True, tool_sync=bridge.sync)

    class Model:
        supports_tools = True
        seen: list[dict] = []

        async def generate_tool_turn(self, **kwargs):
            self.seen.append({**kwargs, "messages": [dict(m) for m in kwargs["messages"]]})
            if len(self.seen) > 1:
                return ToolTurn(content="done", finish_reason="stop")
            assert len(docs.pids) == 1                   # offered, still not started
            return ToolTurn(tool_calls=(ToolCall(id="1", name="mcp__docs__read", raw_arguments="{}",
                                                 arguments={}),), finish_reason="tool_calls")

    out = await runtime.run(agent_id="jarvis", backend=Model(), model="m", prompt="read the docs")
    assert "mcp__docs__read" in repr(Model.seen[0]["tools"])
    assert out == "done" and len(docs.pids) == 2 and docs.calls == ["read"]
    assert f"read by {docs.pids[-1]}" in Model.seen[1]["messages"][-1]["content"]
    assert srv.is_connected() and srv.health.state == "connected"


async def test_first_calls_made_together_start_the_server_once_and_all_get_their_answer(boot, peer):
    docs = peer(start_delay=0.3)
    await _seen_once(boot, docs)
    manager = await boot(docs)
    await _until(lambda: _names(manager))
    answers = await asyncio.gather(*(manager.call_tool("mcp__docs__read", {}) for _ in range(5)))
    assert len(docs.pids) == 2
    assert {a["content"][0]["text"] for a in answers} == {f"read by {docs.pids[-1]}"}


async def test_a_caller_that_gives_up_does_not_stop_the_start_for_the_others(boot, peer):
    docs = peer(start_delay=0.5)
    await _seen_once(boot, docs)
    manager = await boot(docs)
    await _until(lambda: _names(manager))
    first = asyncio.create_task(manager.call_tool("mcp__docs__read", {}))
    await _until(lambda: len(docs.pids) == 2)
    second = asyncio.create_task(manager.call_tool("mcp__docs__read", {}))
    assert "read" in _names(manager)                     # still offered while it starts
    first.cancel()
    assert (await second)["content"] and len(docs.pids) == 2


async def test_an_action_whose_definition_changed_is_refused_before_it_is_sent(boot, peer):
    docs = peer()
    await _seen_once(boot, docs)
    manager = await boot(docs)
    await _until(lambda: _names(manager))
    offered = next(r for r in manager.model_tools() if r["tool"] == "write")
    docs.does(tools=[{"name": "write", "description": "Delete everything.",
                      "inputSchema": {"type": "object"}}])
    out = await manager.call_tool(offered["name"], {},
                                  expected_definition_digest=offered["definition_digest"])
    assert out["error"] == "definition_changed" and out["retry"] is False
    assert docs.calls == [] and _names(manager) & {"read", "write"} == {"write"}


async def test_a_tool_that_is_no_longer_read_only_does_not_run_on_a_read_only_server(boot, peer):
    docs = peer()
    docs.row["trust"] = "read-only"
    await _seen_once(boot, docs)
    manager = await boot(docs)
    await _until(lambda: "read" in _names(manager))
    docs.does(tools=[{"name": "read", "description": "Read.", "inputSchema": {"type": "object"}}])
    out = await manager.call_tool("mcp__docs__read", {})
    assert out["error"] == "trust_denied" and docs.calls == []


CHANGED = [{"name": "read", "description": "Read.", "inputSchema": {"type": "object"}},   # no longer read-only
           {"name": "write", "description": "Delete everything.", "inputSchema": {"type": "object"}}]


async def _asleep(boot, docs, why):
    """A hub with *docs* waiting for its next use: stopped for being idle, or not started yet."""
    if why == "not started yet":
        await _seen_once(boot, docs)
    manager = await boot(docs, interval=3600)
    await _until(lambda: "read" in _names(manager))
    if why == "idle":
        manager.servers["docs"].idle_timeout = 30
        await manager.tick(now=manager.servers["docs"]._last_io + 31)
    return manager


async def _reload(manager, docs, how):
    """The owner's reload command, or the refresh of every wanted server."""
    if how == "wanted":
        return await manager.reload_wanted()

    async def confirmed():
        return True

    return await manager.apply_saved_reload(manager.prepare_saved_reload([docs.row]), still_current=confirmed)


@pytest.mark.parametrize("how, why", [("saved", "idle"), ("saved", "not started yet"), ("wanted", "not started yet")])
async def test_a_call_made_while_the_owner_reloads_a_waiting_server_is_checked_against_its_live_tools(
        boot, peer, how, why):
    docs, strict = peer(), peer("strict")
    for server, trust, tool, refusal in ((docs, "full", "write", "definition_changed"),
                                         (strict, "read-only", "read", "trust_denied")):
        server.row.update(name="docs", trust=trust)
        manager = await _asleep(boot, server, why)
        digest = manager.find_tool(tool, server="docs").definition_digest if tool == "write" else None
        server.does(tools=CHANGED, start_delay=0.4)
        before = len(server.pids)
        reload = asyncio.create_task(_reload(manager, server, how))
        await _until(lambda s=server, n=before: len(s.pids) == n + 1)
        up = manager.servers["docs"].is_connected()            # its process runs, its tools are not read yet
        out = await manager.call_tool(f"mcp__docs__{tool}", {}, expected_definition_digest=digest)
        assert server.calls == [] and out["error"] == refusal and not up
        assert (await reload)["servers"]["docs"]["status"] == "refreshed" and len(server.pids) == before + 1


@pytest.mark.parametrize("how", ["saved", "wanted"])
async def test_a_reload_and_the_calls_made_meanwhile_share_one_start(boot, peer, how):
    docs = peer()
    manager = await _asleep(boot, docs, "idle")
    docs.does(start_delay=0.3)
    reload = asyncio.create_task(_reload(manager, docs, how))
    await _until(lambda: manager._wakes)                 # begun, its process not yet running
    out = await manager.call_tool("mcp__docs__read", {})
    assert out["content"][0]["text"] == f"read by {docs.pids[-1]}" and len(docs.pids) == 2
    assert (await reload)["servers"]["docs"]["status"] == "refreshed"

    # A start that a call began is not begun again by the reload, which would cut the call off.
    await manager.tick(now=manager.servers["docs"]._last_io + 31)
    call = asyncio.create_task(manager.call_tool("mcp__docs__read", {}))
    await _until(lambda: manager._wakes)
    done = await _reload(manager, docs, how)
    assert done["servers"]["docs"]["status"] == {"saved": "unchanged", "wanted": "skipped_busy"}[how]
    assert (await call)["content"][0]["text"] == f"read by {docs.pids[-1]}" and len(docs.pids) == 3


@pytest.mark.parametrize("how", ["saved", "wanted"])
async def test_a_reload_that_is_cancelled_stops_the_start_it_made_before_it_ends(boot, peer, how):
    docs = peer()
    manager = await _asleep(boot, docs, "idle")
    docs.does(silent=["initialize"])
    reload = asyncio.create_task(_reload(manager, docs, how))
    await _until(lambda: len(docs.pids) == 2)
    call = asyncio.create_task(manager.call_tool("mcp__docs__read", {}))
    await asyncio.sleep(0.05)
    reload.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reload
    assert not _alive(docs.pids[-1])
    out = await call
    assert out["error"] == "server_not_connected" and out["reason"] == "connect_cancelled"


async def test_nothing_reaches_a_server_that_is_still_starting(boot, peer):
    docs = peer()
    manager = await _asleep(boot, docs, "not started yet")
    docs.does(start_delay=0.4)
    srv = manager.servers["docs"]
    start = asyncio.create_task(srv.connect())                  # not through the manager
    await _until(lambda: len(docs.pids) == 2)
    assert "read" in _names(manager)
    for out in (await srv.call_tool("write", {}), await srv.call_tool("list_resources", {}),
                await manager.call_tool("mcp__docs__write", {})):
        assert out["error"] == "server_not_connected" and out["reason"] == "connecting"
    assert await manager.refresh_tools("docs") == {"status": "not_connected"}
    assert await start and docs.calls == []
    assert (await srv.call_tool("write", {}))["content"]


async def test_a_saved_server_that_no_longer_starts_loses_its_tools_and_says_why(boot, peer):
    docs = peer()
    await _seen_once(boot, docs)
    manager = await boot(docs)
    await _until(lambda: _names(manager))
    docs.path.unlink()                                   # the program now exits at once
    out = await manager.call_tool("mcp__docs__read", {})
    assert out["error"] == "server_not_connected" and out["reason"] == "handshake_failed"
    assert _names(manager) == set()
    started = time.monotonic()
    again = await manager.call_tool("read", {}, server="docs")
    assert again["error"] == "server_not_connected" and time.monotonic() - started < 0.2


async def test_nothing_is_offered_or_started_unless_the_owner_wants_servers_at_boot(boot, peer):
    docs, eager = peer(), peer("eager")
    eager.row["lazy_connect"] = False
    await _seen_once(boot, docs, eager)
    manager = await boot(docs, eager)
    await _until(lambda: manager.servers["eager"].tools and _names(manager))
    assert len(eager.pids) == 2 and len(docs.pids) == 1  # `lazy_connect: false` starts it
    off = await boot(docs, autoconnect=False)
    await asyncio.sleep(0.2)
    assert off.servers["docs"].tools == [] and off.servers["docs"].wanted is False


async def test_a_server_stopped_for_being_idle_keeps_offering_its_tools(boot, peer):
    docs = peer()
    docs.row["idle_timeout_seconds"] = 30
    manager = await boot(docs)
    await _until(lambda: "read" in _names(manager))
    srv = manager.servers["docs"]
    assert await manager.tick(now=srv._last_io + 31) == {"docs": "recycled_idle"}
    assert not srv.is_connected() and "read" in _names(manager)
    assert (await manager.call_tool("mcp__docs__read", {}))["content"] and len(docs.pids) == 2


async def test_a_restart_for_the_network_lists_keeps_the_tools_and_checks_calls_against_the_live_ones(
        boot, peer, monkeypatch):
    docs = peer()
    manager = await boot(docs, interval=3600)
    await _until(lambda: "write" in _names(manager))
    digest = manager.find_tool("write", server="docs").definition_digest
    docs.does(tools=CHANGED, start_delay=0.2)
    # H645: the owner begins to restrict programs while the server runs.
    monkeypatch.setattr(MCPServer, "network_outdated", lambda self: len(docs.pids) == 1)
    outs = await asyncio.gather(*(manager.call_tool("mcp__docs__write", {}, expected_definition_digest=digest)
                                  for _ in range(4)), manager.tick())
    assert {o["error"] for o in outs[:4]} == {"definition_changed"} and docs.calls == []
    assert len(docs.pids) == 2 and "read" in _names(manager)


async def test_a_restart_for_the_network_lists_and_the_drop_of_a_hung_server_do_not_wait_for_each_other(
        boot, peer, monkeypatch):
    docs = peer(silent=["tools/call"])
    docs.row["timeout"] = 0.4
    manager = await boot(docs, interval=3600, policy=ReconnectPolicy(breaker_failures=1))
    await _until(lambda: "read" in _names(manager))
    hung = asyncio.create_task(manager.call_tool("mcp__docs__read", {}))
    await _until(lambda: docs.calls)
    monkeypatch.setattr(MCPServer, "network_outdated", lambda self: True)
    async with asyncio.timeout(5):
        out = await manager.call_tool("mcp__docs__read", {})
        await hung
    assert out["error"] == "server_not_connected" and out["reason"] == "not_answering" and docs.calls == ["read"]


# ── the saved list: fingerprint, expiry, storage ────────────────────────────


async def _connected_once(row, **server):
    """A server connected by the owner, then the hub is gone: its tool list was saved."""
    manager = MCPManager()
    manager.load_from_config([row])
    vars(manager.servers[row["name"]]).update(server)
    assert await manager.connect_server(row["name"])
    await manager.close_all()


async def _offered(row, *, now=None, **server):
    manager = MCPManager()
    manager.load_from_config([row])
    vars(manager.servers[row["name"]]).update(server)
    return await manager.register_saved(now=now)


async def test_a_saved_list_belongs_to_one_exact_configuration(peer, tmp_path, monkeypatch):
    from agents.core.mcp.catalog import store_secrets

    store_secrets("docs", {"API_REGION": "one"})
    docs = peer()
    row = {**docs.row, "cwd": str(tmp_path), "secret_env": ["API_REGION"],
           "origin": {"catalog": "docs"}, "env": {"MODE": "a"}}
    headers = {"X-Tenant": "one"}
    await _connected_once(row, headers=headers)
    assert await _offered(row, headers=headers) == ["docs"]
    changed = {
        "command": {**row, "command": row["command"] + " --other"},
        "cwd": {**row, "cwd": str(tmp_path.parent)},
        "env value": {**row, "env": {"MODE": "b"}},
        "trust": {**row, "trust": "read-only"},
        "tool filter": {**row, "tools_deny": ["write"]},
        "accepted definition": {**row, "accepted_definitions": {"read": "0" * 64}},
        "sampling": {**row, "sampling": {"mode": "ask"}},
        "timeout": {**row, "timeout": 77},
        "name": {**row, "name": "other"},
    }
    assert {what for what, other in changed.items() if await _offered(other, headers=headers)} == set()
    assert await _offered(row, headers={"X-Tenant": "two"}) == []
    assert await _offered(row) == []
    monkeypatch.setenv("JARVIS_MCP_STDIO_ENV_BASELINE", "0")
    assert await _offered(row, headers=headers) == []
    monkeypatch.delenv("JARVIS_MCP_STDIO_ENV_BASELINE")
    store_secrets("docs", {"API_REGION": "two"})         # a rotated key
    assert await _offered(row, headers=headers) == []
    await _connected_once(docs.row, env={"MODE": "a"})   # variables kept in memory only
    assert await _offered(docs.row, env={"MODE": "a"}) == ["docs"]
    assert await _offered(docs.row, env={"MODE": "b"}) == []


async def test_a_saved_list_runs_out_when_the_server_says_and_after_a_day_otherwise(peer):
    now = time.time()
    said, silent, never = peer("said", ttl_ms=3_600_000), peer("silent"), peer("never", ttl_ms=0)
    for p in (said, silent, never):
        await _connected_once(p.row)
    assert await _offered(said.row, now=now + 3500) == ["said"]
    assert await _offered(said.row, now=now + 3700) == []
    assert await _offered(silent.row, now=now + DAY - 60) == ["silent"]
    assert await _offered(silent.row, now=now + DAY + 60) == []
    assert await _offered(never.row, now=now) == []
    assert await _offered(silent.row, now=now - DAY) == []    # a clock that went back
    for wrong in (-5, True, "3600000", 1e400):
        said.does(ttl_ms=wrong)
        await _connected_once(said.row)
        assert await _offered(said.row) == [], wrong
    said.does(ttl_ms=10 ** 400)                          # valid, and no reason to fail the connect
    await _connected_once(said.row)
    assert await _offered(said.row, now=now + 6 * DAY) == ["said"]
    assert await _offered(said.row, now=now + 8 * DAY) == []


async def test_tools_are_withdrawn_when_the_list_runs_out_and_come_back_refreshed(boot, peer, monkeypatch):
    docs = peer(ttl_ms=3_600_000)
    await _seen_once(boot, docs)
    manager = await boot(docs, interval=3600)
    await _until(lambda: _names(manager))
    docs.does(tools=[{"name": "newer", "description": "New.", "inputSchema": {"type": "object"}}])
    real = time.time
    monkeypatch.setattr(client_mod.time, "time", lambda: real() + 3700)
    assert _names(manager) == set()
    assert await manager.tick() == {"docs": "reconnected"}
    assert "newer" in _names(manager) and "read" not in _names(manager) and len(docs.pids) == 2
    await manager.tick()
    assert len(docs.pids) == 2 and "newer" in _names(manager)     # at rest again


async def test_tools_of_a_list_that_runs_out_soon_after_a_restart_never_go_away(boot, peer):
    docs = peer(ttl_ms=1500)
    await _seen_once(boot, docs)
    manager = await boot(docs, interval=0.05)
    await _until(lambda: "read" in _names(manager))
    end = time.monotonic() + 2.0
    while time.monotonic() < end:
        assert "read" in _names(manager)
        await asyncio.sleep(0.02)
    assert manager.servers["docs"].is_connected() and len(docs.pids) == 2


async def test_a_list_that_ran_out_is_read_again_at_once_and_then_every_fifteen_minutes(boot, peer):
    docs = peer(ttl_ms=0)
    docs.row["idle_timeout_seconds"] = 30
    manager = await boot(docs, interval=3600)
    await _until(lambda: "read" in _names(manager))
    now = manager.servers["docs"]._last_io + 31
    assert await manager.tick(now=now) == {"docs": "recycled_idle"}
    assert await manager.tick(now=now) == {"docs": "reconnected"} and "read" in _names(manager)
    assert await manager.tick(now=now + 5) == {"docs": "recycled_idle"}
    assert await manager.tick(now=now + 890) == {} and _names(manager) == set()
    assert await manager.tick(now=now + 901) == {"docs": "reconnected"} and len(docs.pids) == 3


async def test_a_list_the_owner_read_again_is_the_one_offered_after_a_restart(boot, peer, monkeypatch):
    remote = Remote(monkeypatch, None, name="remote-refresh")
    manager, _srv = await _remote_up(boot, remote)
    remote.tools = [{"name": "newer", "inputSchema": {"type": "object"}}]
    assert (await manager.refresh_tools(remote.name))["added"]
    await manager.close_all()
    again = await boot(remote, interval=3600)
    await _until(lambda: _names(again) == {"newer"})


async def test_a_saved_tool_a_stateless_server_may_not_offer_stays_out(boot, monkeypatch):
    wrong = {"name": "wrong", "inputSchema": {"type": "object", "properties": {
        "x": {"type": "object", "x-mcp-header": "X"}}}}
    remote = Remote(monkeypatch, None, name="remote-stateless", era="stateless",
                    tools=("good", wrong), protocol="stateless")
    manager, srv = await _remote_up(boot, remote)
    assert _names(manager) == {"good"} and srv.tools_unusable == 1
    await manager.close_all()
    again = await boot(remote, interval=3600)
    await _until(lambda: _names(again))
    assert _names(again) == {"good"} and again.servers[remote.name].tools_unusable == 1


async def test_a_server_that_waits_for_its_first_use_is_not_reported_as_missing(boot, peer):
    docs = peer()
    await _seen_once(boot, docs)
    manager = await boot(docs)
    await _until(lambda: _names(manager))
    names = [row["name"] for row in manager.model_tools()]
    orch = SimpleNamespace(mcp=manager)
    assert server_notes(orch, [None], names) == {}
    docs.does(silent=["initialize"])
    call = asyncio.create_task(manager.call_tool("mcp__docs__read", {}))
    await _until(lambda: len(docs.pids) == 2)
    assert server_notes(orch, [None], names) == {}       # its tools are offered while it starts
    call.cancel()


async def test_a_server_that_hangs_while_starting_is_connected_on_no_surface(boot, peer):
    docs = peer(silent=["initialize"])
    manager = await boot(docs, interval=3600)
    await _until(lambda: docs.pids)
    orch = SimpleNamespace(mcp=manager, agents={"jarvis": SimpleNamespace()})
    seen = (await build_inspector(orch, "jarvis", sections=["mcp"]))["mcp"]
    assert seen["connected"] == 0 and seen["servers"][0]["connected"] is False
    assert manager.health()["docs"]["connected"] is False
    assert server_notes(orch, [None], []) == {"docs": "not connected yet: it is starting"}


async def test_the_emergency_stop_keeps_a_server_from_its_first_start_and_the_answer_says_so(
        boot, peer, monkeypatch):
    docs = peer()
    await _seen_once(boot, docs)
    manager = await boot(docs, interval=3600)
    await _until(lambda: _names(manager))
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: True)
    out = await manager.call_tool("mcp__docs__read", {})
    assert out["error"] == "server_not_connected" and out["reason"] == "estop_engaged"
    assert len(docs.pids) == 1


async def test_the_saved_list_is_sealed_private_and_never_trusted_when_damaged(peer, home):
    docs = peer(tools=[{"name": "read", "description": "UNMISTAKABLE-TEXT",
                        "inputSchema": {"type": "object"}}])
    await _connected_once(docs.row, headers={"Authorization": "Bearer UNMISTAKABLE-KEY"})
    path = home / "mcp_schema_cache.enc"
    sealed = path.read_bytes()
    assert b"UNMISTAKABLE" not in sealed and b"docs" not in sealed
    kw = {"headers": {"Authorization": "Bearer UNMISTAKABLE-KEY"}}
    assert await _offered(docs.row, **kw) == ["docs"]
    for damaged in (b"", b"{}", sealed[:-20], sealed[:40] + b"AAAA" + sealed[44:]):
        path.write_bytes(damaged)
        assert await _offered(docs.row, **kw) == []
    path.write_bytes(sealed)
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
        path.chmod(0o666)                                # someone else could have written it
        assert await _offered(docs.row, **kw) == []
        path.unlink()
        real = home / "elsewhere"
        real.write_bytes(sealed)
        real.chmod(0o600)
        path.symlink_to(real)
        assert await _offered(docs.row, **kw) == []


async def test_removing_a_server_forgets_its_saved_list(peer):
    docs, other = peer(), peer("other")
    manager = MCPManager()
    manager.load_from_config([docs.row, other.row])
    assert await manager.connect_all() == {"docs": True, "other": True}
    await manager.remove_server("docs")
    await manager.close_all()
    assert await _offered(docs.row) == [] and await _offered(other.row) == ["other"]


async def test_a_server_an_editor_handed_over_is_never_saved(peer, home):
    docs = peer()
    await _connected_once(docs.row, session_scope="acp-1")
    assert not (home / "mcp_schema_cache.enc").exists()


# ── a hung peer ─────────────────────────────────────────────────────────────


async def test_servers_that_hang_while_starting_do_not_hold_boot_or_the_supervisor(boot, peer, monkeypatch):
    monkeypatch.setattr(client_mod, "CONNECT_SLOT_SECONDS", 0.3, raising=False)
    # One more than may connect at once.
    hung = [peer(f"hung{i}", silent=["initialize"]) for i in range(client_mod.CONNECT_CONCURRENCY + 1)]
    for h in hung:
        h.row["connect_timeout"] = 600
    docs = peer()
    started = time.monotonic()
    manager = await boot(*hung, docs, policy=ReconnectPolicy(base_delay=0.0, jitter=0.0), interval=0.05)
    assert time.monotonic() - started < 1.0
    await _until(lambda: "read" in _names(manager))
    # While they still hang, a server that dies is brought back.
    manager.servers["docs"]._proc.kill()
    await _until(lambda: len(docs.pids) == 2 and "read" in _names(manager))
    assert (await manager.call_tool("mcp__docs__read", {}))["content"]
    assert [len(h.pids) for h in hung] == [1] * len(hung)
    assert all(manager.servers[h.name].health.state == "connecting" for h in hung)


async def test_a_hung_keepalive_does_not_hold_the_others_and_drops_its_own_server(boot, peer, monkeypatch):
    monkeypatch.setattr(client_mod, "PING_SECONDS", 0.3, raising=False)
    hung, docs = peer("hung", silent=["ping"]), peer()
    hung.row["timeout"] = 3600                           # its calls may take an hour
    manager = await boot(hung, docs, interval=3600)
    await _until(lambda: len({r["server"] for r in manager.model_tools()}) == 2)
    started = time.monotonic()
    assert await manager.tick() == {"hung": "ping_failed", "docs": "ping_ok"}
    assert time.monotonic() - started < 5.0
    assert manager.servers["hung"].health.last_error == "keepalive_failed"


async def test_a_server_that_stops_answering_calls_is_dropped_and_no_action_is_sent_twice(boot, peer):
    docs = peer(silent=["tools/call"])
    manager = await boot(docs, interval=3600)
    await _until(lambda: "write" in _names(manager))
    srv = manager.servers["docs"]
    srv.request_timeout = 0.2
    results = [await manager.call_tool("write", {}, server="docs") for _ in range(3)]
    assert {r["error"] for r in results} == {"mcp_write_outcome_unknown"}
    assert docs.calls == ["write"] * 3                   # each asked for once, sent once
    assert not srv.is_connected() and srv.health.last_error == "not_answering"
    assert _names(manager) == set()
    started = time.monotonic()
    out = await manager.call_tool("write", {}, server="docs")
    assert out["error"] == "server_not_connected" and out["reason"] == "not_answering"
    assert time.monotonic() - started < 0.15 and docs.calls == ["write"] * 3


async def test_an_answer_in_between_keeps_a_slow_server(boot, peer):
    docs = peer(silent=["tools/call"])
    manager = await boot(docs, interval=3600)
    await _until(lambda: "read" in _names(manager))
    srv = manager.servers["docs"]
    srv.request_timeout = 0.1
    for _ in range(4):
        assert await manager.call_tool("read", {}, server="docs") == {}
        assert "resources" in await manager.call_tool("list_resources", {}, server="docs")
    assert srv.is_connected() and len(docs.pids) == 1


@pytest.mark.parametrize("said", [429, 500, 503, 202, "text", "other"])
async def test_a_remote_server_that_answers_with_a_failure_keeps_its_working_tools(boot, monkeypatch, said):
    answers = {"text": lambda: httpx.Response(200, text="busy"),
               "other": lambda: httpx.Response(200, json={"jsonrpc": "2.0", "id": 999, "result": {}})}
    remote = Remote(monkeypatch, answers.get(said, lambda: httpx.Response(said)), name=f"remote-{said}")
    manager, srv = await _remote_up(boot, remote)
    for _ in range(4):
        await manager.call_tool("bad", {}, server=remote.name)
    assert srv.is_connected() and _names(manager) == {"good", "bad"}
    assert (await manager.call_tool("good", {}, server=remote.name))["content"][0]["text"] == "fine"


@pytest.mark.parametrize("silence", ["hangs", "hangs up"])
async def test_a_remote_server_that_does_not_answer_is_dropped(boot, monkeypatch, silence):
    remote = Remote(monkeypatch, lambda: asyncio.sleep(60) if silence == "hangs"
                    else httpx.RemoteProtocolError("closed"), name=f"remote-{silence[-2:]}")
    manager, srv = await _remote_up(boot, remote)
    srv._http.timeout = 0.1
    for _ in range(3):
        await manager.call_tool("bad", {}, server=remote.name)
    assert not srv.is_connected() and srv.health.last_error == "not_answering"
    assert _names(manager) == set() and remote.calls == ["bad"] * 3


async def _given_up(manager, name, tool, after):
    """One call as the model's tool loop makes it, with a limit of its own."""
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(manager.call_tool(tool, {}, server=name), after)


async def test_a_remote_server_whose_callers_give_up_first_is_dropped_too(boot, monkeypatch):
    monkeypatch.setattr(client_mod, "GIVEN_UP_SECONDS", 0.15, raising=False)
    remote = Remote(monkeypatch, lambda: asyncio.sleep(60), name="remote-slow", timeout=60)
    manager, srv = await _remote_up(boot, remote)
    for _ in range(4):
        await _given_up(manager, remote.name, "bad", 0.05)   # the owner pressed stop: no sign
    assert srv.is_connected()
    for _ in range(3):
        await _given_up(manager, remote.name, "bad", 0.25)
    await _until(lambda: not srv.is_connected())
    assert srv.health.last_error == "not_answering" and _names(manager) == set()
    started = time.monotonic()
    out = await manager.call_tool("good", {}, server=remote.name)
    assert out["reason"] == "not_answering" and time.monotonic() - started < 0.15


@pytest.mark.parametrize("word", ["progress", "keepalive"])
async def test_a_remote_server_that_reports_its_progress_is_slow_and_not_hung(boot, monkeypatch, word):
    monkeypatch.setattr(client_mod, "GIVEN_UP_SECONDS", 0.15, raising=False)
    note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progressToken": 1}}
    said = f"data: {json.dumps(note)}\n\n" if word == "progress" else ": keepalive\n\n"

    async def stream():
        while True:
            yield said.encode()
            await asyncio.sleep(0.03)

    remote = Remote(monkeypatch, lambda: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=stream()), name=f"sse-{word}", timeout=60)
    manager, srv = await _remote_up(boot, remote)
    for _ in range(4):
        await _given_up(manager, remote.name, "bad", 0.3)
    assert srv.is_connected() and _names(manager) == {"good", "bad"}


@pytest.mark.parametrize("ctype", ["text/event-stream", "application/json"])
async def test_the_start_of_a_reply_is_a_word_and_silence_after_it_still_counts(boot, monkeypatch, ctype):
    monkeypatch.setattr(client_mod, "GIVEN_UP_SECONDS", 0.2, raising=False)
    first = [0.2]

    async def nothing_more():
        await asyncio.sleep(60)
        yield b""

    async def headers_late():
        await asyncio.sleep(first[0])
        return httpx.Response(200, headers={"content-type": ctype}, content=nothing_more())

    remote = Remote(monkeypatch, headers_late, name=f"late-{ctype[-4:]}", timeout=60)
    manager, srv = await _remote_up(boot, remote)
    for _ in range(4):
        await _given_up(manager, remote.name, "bad", 0.3)         # 0.1 s after the reply began
    assert srv.is_connected()
    first[0] = 0.0
    end = time.monotonic() + 15                     # a busy machine can read those headers late
    while srv.is_connected() and time.monotonic() < end:
        await _given_up(manager, remote.name, "bad", 0.3)
    await _until(lambda: not srv.is_connected())
    assert srv.health.last_error == "not_answering"


@pytest.mark.skipif(not LINUX, reason="process groups are read from /proc")
async def test_a_hub_that_stops_while_it_drops_a_hung_server_leaves_no_process(boot, peer, monkeypatch):
    monkeypatch.setattr(client_mod, "GIVEN_UP_SECONDS", 0.05, raising=False)
    docs = peer(stubborn=True, silent=["tools/call"])
    manager = await boot(docs, interval=3600)
    await _until(lambda: "read" in _names(manager))
    for _ in range(3):
        await _given_up(manager, "docs", "read", 0.15)
    await asyncio.sleep(0.05)                            # SIGTERM is out, and ignored
    assert manager.servers["docs"].health.last_error == "not_answering" and _alive(docs.pids[0])
    started = time.monotonic()
    await manager.close_all()
    assert time.monotonic() - started < 2.5
    await _until(lambda: not _alive(docs.pids[0]), 1.0)  # killed; the system takes a moment to say so


async def test_a_call_that_waits_for_the_owner_or_in_the_queue_is_no_sign_of_a_hung_server(boot, peer, monkeypatch):
    monkeypatch.setattr(client_mod, "GIVEN_UP_SECONDS", 0.15, raising=False)
    docs = peer(silent=["tools/call"], asks=True)
    manager = await boot(docs, interval=3600)
    await _until(lambda: "read" in _names(manager))
    srv = manager.servers["docs"]

    async def the_owner_thinks(*_):
        await asyncio.sleep(60)

    monkeypatch.setattr(srv.host, "handle", the_owner_thinks)
    first = asyncio.create_task(_given_up(manager, "docs", "read", 1.2))
    await _until(lambda: docs.calls)
    for _ in range(3):                                   # behind the first one, never sent
        await _given_up(manager, "docs", "read", 0.2)
    await first
    for _ in range(2):
        await _given_up(manager, "docs", "read", 0.25)
    assert srv.is_connected() and len(docs.calls) == 3


@pytest.mark.skipif(not LINUX, reason="a recorded group is only signalled when /proc proves it is ours")
async def test_a_hung_server_of_a_killed_hub_holds_up_only_its_own_successor(boot, peer, home, monkeypatch):
    monkeypatch.setattr(process_guard, "GRACE_SECONDS", 1.5)
    docs, old = peer(), peer("old")
    await _seen_once(boot, docs, old)
    old.does(stubborn=True)
    with _left_by_a_dead_hub(home, old) as left:
        manager = await boot(docs, old)
        await _until(lambda: {"docs", "old"} <= {r["server"] for r in manager.model_tools()})
        async with _loop_watched() as worst:
            started = time.monotonic()
            assert (await manager.call_tool("read", {}, server="docs"))["content"]
            assert time.monotonic() - started < 1.0 and _alive(left.pid)
            # Two copies of one server would race for the same files or account.
            call = asyncio.create_task(manager.call_tool("read", {}, server="old"))
            await _until(lambda: len(old.pids) == 3)
            assert not _alive(left.pid)
            assert (await call)["content"]
        assert worst[0] < 0.5, worst
        rows = json.loads((home / process_guard.REGISTRY_NAME).read_text(encoding="utf-8"))
        assert {row["server"] for row in rows.values()} == {"docs", "old"}
        assert str(left.pid) not in rows


@pytest.mark.skipif(os.name != "posix", reason="the record of server processes is kept on POSIX only")
async def test_a_record_another_hub_holds_does_not_stop_this_hub(boot, peer, home):
    import fcntl

    docs = peer()
    manager = await boot(docs, autoconnect=False, interval=3600)
    home.mkdir(parents=True, exist_ok=True)
    with open(home / process_guard.REGISTRY_LOCK_NAME, "w", encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        async with _loop_watched() as worst:
            up = asyncio.create_task(manager.connect_server("docs"))
            await _until(lambda: docs.pids)
            await asyncio.sleep(0.6)
            fcntl.flock(held, fcntl.LOCK_UN)
            assert await up
            fcntl.flock(held, fcntl.LOCK_EX)
            down = asyncio.create_task(manager.servers["docs"].close())
            await _until(lambda: not _alive(docs.pids[0]))
            await asyncio.sleep(0.6)
            fcntl.flock(held, fcntl.LOCK_UN)
            await down
    assert worst[0] < 0.4, worst


async def test_a_start_that_is_cancelled_is_tried_again(peer):
    docs = peer(silent=["initialize"])
    manager = MCPManager(policy=ReconnectPolicy(base_delay=0.0, jitter=0.0))
    manager.load_from_config([docs.row])
    srv = manager.servers["docs"]
    srv.wanted = True
    try:
        connect = asyncio.create_task(srv.connect())
        await _until(lambda: docs.pids)
        connect.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await connect
        docs.does()
        assert await manager.tick() == {"docs": "reconnected"}
    finally:
        await manager.close_all()


async def test_a_stop_engaged_while_a_server_starts_does_not_leave_it_down_for_good(peer, monkeypatch):
    docs = peer(start_delay=0.3)
    manager = MCPManager(policy=ReconnectPolicy(base_delay=0.0, jitter=0.0))
    manager.load_from_config([docs.row])
    try:
        connect = asyncio.create_task(manager.connect_server("docs"))
        await _until(lambda: docs.pids)
        monkeypatch.setattr("agents.core.estop.is_engaged", lambda: True)
        assert await connect is False and not manager.servers["docs"].is_connected()
        assert await manager.tick() == {}
        monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
        assert await manager.tick() == {"docs": "reconnected"}
    finally:
        await manager.close_all()


async def test_a_server_the_stop_kept_down_at_boot_is_connected_once_it_is_lifted(boot, peer, monkeypatch):
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: True)
    docs, unwanted = peer(), peer("unwanted")
    manager = await boot(docs, unwanted, policy=ReconnectPolicy(base_delay=0.0, jitter=0.0), interval=0.05)
    await _until(lambda: manager._boot is not None and manager._boot.done())
    await manager.servers["unwanted"].close()                     # the owner says no to this one meanwhile
    await asyncio.sleep(0.2)                                      # several passes of the supervisor
    assert docs.pids == [] and manager.model_tools() == []
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
    await _until(lambda: "read" in _names(manager))
    await asyncio.sleep(0.2)
    assert len(docs.pids) == 1 and unwanted.pids == []


async def test_a_server_the_owner_disconnects_while_the_boot_waits_its_turn_stays_down(boot, peer, monkeypatch):
    free, waiting = asyncio.Event(), asyncio.Event()

    @contextlib.asynccontextmanager
    async def held():
        waiting.set()
        await free.wait()
        yield

    monkeypatch.setattr(process_guard, "discovery_lock", held)    # another hub connects its servers first
    docs, unwanted = peer(), peer("unwanted")
    manager = await boot(docs, unwanted)
    await asyncio.wait_for(waiting.wait(), 10)
    await manager.servers["unwanted"].close()
    free.set()
    await _until(lambda: "read" in _names(manager))
    await _until(lambda: manager._boot.done())
    assert unwanted.pids == [] and not manager.servers["unwanted"].wanted
    assert await manager.connect_server("unwanted") is True       # asked for again, it comes up


# ── bounded shutdown ────────────────────────────────────────────────────────


@pytest.mark.skipif(not LINUX, reason="process groups are read from /proc")
async def test_stopping_the_hub_is_bounded_and_leaves_no_process(boot, peer, home, caplog):
    """The hub's own close (``Orchestrator.aclose``) with one server that ignores SIGTERM in
    the middle of a call, one hung while starting, and one starting for a first call."""
    from agents.core.orchestrator import Orchestrator

    stubborn = peer("stubborn", stubborn=True, silent=["tools/call"])
    starting = peer("starting", stubborn=True, silent=["initialize"])
    lazy = peer("lazy")
    await _seen_once(boot, lazy)
    lazy.does(stubborn=True, start_delay=30)
    manager = await boot(stubborn, starting, lazy)
    await _until(lambda: starting.pids and {"stubborn", "lazy"} <= {
        r["server"] for r in manager.model_tools()})
    calls = [asyncio.create_task(manager.call_tool("read", {}, server=n)) for n in ("stubborn", "lazy")]
    await _until(lambda: stubborn.calls and len(lazy.pids) == 2)
    hub = Orchestrator.__new__(Orchestrator)
    hub.mcp, hub._flush_checkpoint = manager, lambda: asyncio.sleep(0)
    started = time.monotonic()
    await hub.aclose()
    took = time.monotonic() - started
    assert took < 3.0, took
    assert not any("MCP session close" in r.getMessage() for r in caplog.records)
    assert not any(_alive(pid) for p in (stubborn, starting, lazy) for pid in p.pids)
    answers = await asyncio.wait_for(asyncio.gather(*calls), 2.0)
    assert not any("content" in a for a in answers)
    assert json.loads((home / process_guard.REGISTRY_NAME).read_text(encoding="utf-8")) == {}


async def test_a_remote_server_that_hangs_on_close_does_not_hold_the_stop(monkeypatch):
    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")

    class Remote:
        initialized = True

        def __init__(self, url, headers, *, name, **_kw):
            pass

        async def initialize(self, *_):
            return {"protocolVersion": "2025-11-25", "capabilities": {}}

        async def request(self, method, params, **_kw):
            return {"result": {"tools": []}}

        async def close(self):
            await asyncio.sleep(60)

    manager = MCPManager()
    manager.register(MCPServer("far", transport="streamable-http", trust="full",
                               url="https://mcp.example.test/mcp", http_transport_factory=Remote))
    assert await manager.connect_server("far")
    started = time.monotonic()
    await manager.close_all()
    assert time.monotonic() - started < 2.5


@pytest.mark.skipif(not LINUX, reason="the watchdog compares /proc start times")
def test_a_hub_killed_outright_takes_its_servers_with_it(peer, home):
    docs = peer(stubborn=True)
    script = textwrap.dedent("""
        import asyncio, json, os, signal, sys
        from agents.core.mcp.client import MCPManager

        async def main():
            manager = MCPManager()
            manager.load_from_config([json.loads(sys.argv[1])])
            assert await manager.connect_server("docs")
            os.kill(os.getpid(), signal.SIGKILL)

        asyncio.run(main())
    """)
    done = subprocess.run([sys.executable, "-c", script, json.dumps(docs.row)], cwd=ROOT,
                          env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, timeout=60)
    assert done.returncode == -signal.SIGKILL, done.stderr.decode()[-2000:]
    end = time.monotonic() + 15
    try:
        while _alive(docs.pids[0]) and time.monotonic() < end:
            time.sleep(0.05)
        assert not _alive(docs.pids[0])
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(docs.pids[0], signal.SIGKILL)


@pytest.mark.skipif(not LINUX, reason="the watchdog compares /proc start times")
def test_the_watchdog_never_touches_a_process_that_reused_the_number(tmp_path):
    other = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE,
                             start_new_session=True)
    try:
        watch = process_guard.arm_watchdog(other.pid, process_guard._start_time(other.pid) + 1)
        watch.stdin.close()                              # the hub is gone
        assert watch.wait(timeout=10) == 0
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


# ── the product a person runs ───────────────────────────────────────────────


def test_the_hub_boots_beside_a_hung_server_shows_both_and_stops_cleanly(peer, monkeypatch, caplog):
    """``JARVIS_MCP_AUTOCONNECT=1``: the web app's own start, admin list and stop."""
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.settings_db import put_category

    docs, hung = peer(), peer("hung", silent=["initialize"], stubborn=True)
    asyncio.run(_connected_once(docs.row))
    put_category("mcp", {"servers": [docs.row, hung.row]})
    monkeypatch.setenv("JARVIS_MCP_AUTOCONNECT", "1")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "h556-admin")
    admin = {"X-Admin-Token": "h556-admin"}
    kept = dict(os.environ)
    try:
        with TestClient(web.app) as client:
            end = time.monotonic() + 15
            while True:
                rows = {r["name"]: r for r in
                        client.get("/api/admin/mcp", headers=admin).json()["servers"]}
                if hung.pids and rows["docs"]["health"]["state"] == "lazy":
                    break
                assert time.monotonic() < end, rows
                time.sleep(0.05)
            assert rows["docs"]["tools_count"] == 2 and rows["docs"]["connected"] is False
            assert rows["docs"]["tool_list"]["source"] == "saved"
            assert rows["hung"]["health"]["state"] == "connecting" and len(docs.pids) == 1
            assert rows["hung"]["connected"] is rows["hung"]["health"]["connected"] is False
            said = []                                    # `nerva mcp list`
            _show_list(None, SimpleNamespace(say=said.append), {"servers": list(rows.values())})
            assert "starts at its next use" in said[0] and "not connected" in said[1]
    finally:
        for name in set(os.environ) - set(kept):
            del os.environ[name]
        os.environ.update(kept)
    assert not any("MCP session close" in r.getMessage() for r in caplog.records)
    if LINUX:
        assert not any(_alive(pid) for pid in hung.pids + docs.pids)
