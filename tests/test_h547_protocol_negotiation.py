"""H547: which MCP protocol is agreed with a server, and what a reconnect may repeat.

Each server here is a separate process (``fixtures/mcp_era_server.py``) that records every
message before it acts on it, so what was sent, and how often a write ran, is read from the
server's side. Servers are added and connected through the owner's admin routes.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest

import agents.web as web
from agents.core.autonomy.action_approvals import ActionApprovalQueue
from agents.core.mcp import protocol
from agents.core.mcp import resources as res_mod
from agents.core.mcp.client import MCPManager, MCPServer, operational_options
from agents.core.mcp.host_requests import MCPHost
from agents.core.mcp.resilience import ReconnectPolicy
from agents.core.mcp.saved_reload import SavedReloadRefused, candidates
from tests.mcp_era_peer import EraPeer

NS = "io.modelcontextprotocol/"
ADMIN = {"X-Admin-Token": "h547-admin"}
TRANSPORTS = ["stdio", "http"]


@pytest.fixture
async def rig(monkeypatch, tmp_path):
    """The hub's admin routes over a real manager, host and approval queue, and one fixture
    server."""
    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
    monkeypatch.setattr(res_mod, "cache_dir", lambda server: tmp_path / "mcp_cache" / server)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "h547-admin")
    monkeypatch.setattr(web, "_save_mcp_config", lambda: None)
    queue = ActionApprovalQueue()
    manager = MCPManager(host=MCPHost(approvals=lambda: queue),
                         policy=ReconnectPolicy(base_delay=0.0, jitter=0.0))
    monkeypatch.setattr(web, "orch", SimpleNamespace(mcp=manager))
    peer = EraPeer(tmp_path)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                                 base_url="http://127.0.0.1", headers=ADMIN) as client:

        async def add(kind: str, *args: str, **config) -> dict:
            where = ({"command": peer.command(*args)} if kind == "stdio"
                     else {"transport": "streamable-http", "url": await peer.start(*args)})
            made = await client.post("/api/admin/mcp",
                                     json={"name": "peer", "trust": "full", "unchecked": True, **where, **config})
            assert made.status_code == 200, made.text
            return (await client.post("/api/admin/mcp/peer/connect")).json()

        async def row() -> dict:
            return (await client.get("/api/admin/mcp")).json()["servers"][0]

        async def card(call: asyncio.Task) -> str:
            """The id of the card *call* put in the owner's queue."""
            while not (waiting := queue.list("pending")):
                assert not call.done(), call.result()
                await asyncio.sleep(0.01)
            return waiting[0]["id"]

        async def fill(card_id: str, **content) -> dict:
            return (await client.post(f"/api/admin/mcp/elicitations/{card_id}/answer",
                                      json={"content": content})).json()

        try:
            yield SimpleNamespace(client=client, manager=manager, peer=peer, add=add, row=row,
                                  queue=queue, card=card, fill=fill)
        finally:
            await manager.close_all()
            await peer.stop()


def _text(result: dict) -> str:
    return result["content"][0]["text"]


# ── which protocol is agreed ────────────────────────────────────────────────


@pytest.mark.parametrize("kind", TRANSPORTS)
@pytest.mark.parametrize("version", ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"])
async def test_an_older_server_is_agreed_with_by_its_handshake_alone(rig, kind, version):
    connected = await rig.add(kind, "--version", version)
    assert connected["connected"], connected
    listed = await rig.row()
    assert listed["connected"] is True
    assert listed["protocol"] == {"mode": "auto", "era": "handshake", "version": version, "ping": True,
                                  "server": {"name": "era-fixture", "version": "7.1"}}
    assert _text(await rig.manager.call_tool("read", {"marker": "m"})) == '{"marker": "m"}'
    assert rig.peer.methods() == ["initialize", "notifications/initialized", "tools/list", "tools/call"]
    assert all("_meta" not in row["params"] for row in rig.peer.rows())


@pytest.mark.parametrize("kind", TRANSPORTS)
@pytest.mark.parametrize("code", [-32022, -32601, -32602, -32020])
async def test_a_server_without_a_handshake_is_agreed_with_through_discovery(rig, kind, code):
    connected = await rig.add(kind, "--era", "stateless", "--init-error", str(code))
    assert connected["connected"], connected
    assert (await rig.row())["protocol"] == {
        "mode": "auto", "era": "stateless", "version": "2026-07-28", "ping": True,
        "server": {"name": "era-fixture", "version": "7.1"}}
    assert _text(await rig.manager.call_tool("read", {"marker": "m"})) == '{"marker": "m"}'
    # One handshake and one discovery; no operation is sent to find out what the server speaks.
    assert rig.peer.methods() == ["initialize", "server/discover", "tools/list", "tools/call"]


@pytest.mark.parametrize("kind", TRANSPORTS)
@pytest.mark.parametrize("only,code,mode", [
    ("2024-11-05", -32602, "auto"), ("2025-06-18", -32022, "auto"), ("2025-03-26", -32000, "stateless"),
    ("2025-06-18", -32602, "legacy")])
async def test_an_older_server_that_refuses_the_version_is_asked_again_in_one_it_lists(
        rig, kind, only, code, mode):
    connected = await rig.add(kind, "--version", only, "--strict", str(code), protocol=mode)
    assert connected["connected"], connected
    assert (await rig.row())["protocol"]["version"] == only
    first = ["server/discover"] if mode == "stateless" else []
    assert rig.peer.methods() == [*first, "initialize", "initialize", "notifications/initialized", "tools/list"]
    assert [row["params"]["protocolVersion"] for row in rig.peer.rows()
            if row["method"] == "initialize"] == ["2025-11-25", only]


@pytest.mark.parametrize("kind", TRANSPORTS)
async def test_a_server_that_lists_only_unknown_versions_is_not_asked_again(rig, kind):
    refused = await rig.add(kind, "--version", "2024-10-07", "--strict", "-32602")
    assert refused["connected"] is False and refused["reason"] == "unsupported_protocol_version"
    assert rig.peer.methods() == ["initialize", "server/discover"]


@pytest.mark.parametrize("kind", TRANSPORTS)
async def test_the_owner_chooses_which_protocol_is_tried(rig, kind):
    assert (await rig.add(kind, "--era", "dual", protocol="stateless"))["connected"]
    assert (await rig.row())["protocol"]["era"] == "stateless"
    assert rig.peer.methods() == ["server/discover", "tools/list"]


@pytest.mark.parametrize("kind", TRANSPORTS)
async def test_discovery_first_falls_back_to_the_handshake(rig, kind):
    assert (await rig.add(kind, "--version", "2025-11-25", protocol="stateless"))["connected"]
    assert (await rig.row())["protocol"]["version"] == "2025-11-25"
    assert rig.peer.methods()[:3] == ["server/discover", "initialize", "notifications/initialized"]
    assert "_meta" not in rig.peer.rows()[-1]["params"]


async def test_a_server_silent_on_discovery_still_gets_the_handshake(rig, monkeypatch):
    monkeypatch.setattr(protocol, "PROBE_SECONDS", 0.3)
    assert (await rig.add("stdio", "--silent-discover", protocol="stateless"))["connected"]
    assert (await rig.row())["protocol"]["era"] == "handshake"


@pytest.mark.parametrize("kind", TRANSPORTS)
async def test_handshake_only_never_sends_discovery(rig, kind):
    refused = await rig.add(kind, "--era", "stateless", protocol="legacy")
    assert refused["connected"] is False and refused["reason"] == "unsupported_protocol_version"
    assert rig.peer.methods() == ["initialize"]
    listed = await rig.row()
    assert listed["protocol"] == {"mode": "legacy", "era": None, "version": None, "ping": None, "server": None}
    assert listed["tools"] == []


@pytest.mark.parametrize("kind", TRANSPORTS)
async def test_a_server_with_no_shared_version_is_refused_before_its_tools_are_read(
        rig, kind, monkeypatch):
    monkeypatch.setattr(protocol, "STATELESS_VERSIONS", ("2099-01-01",))
    refused = await rig.add(kind, "--era", "stateless")
    assert refused["connected"] is False and refused["reason"] == "unsupported_protocol_version"
    assert set(rig.peer.methods()) <= {"initialize", "server/discover"}
    answer = await rig.manager.call_tool("write", {"marker": "x"})
    assert "error" in answer and rig.peer.effects() == []


@pytest.mark.parametrize("kind", TRANSPORTS)
@pytest.mark.parametrize("era", ["handshake", "stateless"])
async def test_an_empty_catalog_is_a_live_connection_with_no_tools(rig, kind, era):
    connected = await rig.add(kind, "--era", era, "--empty")
    assert connected == {"ok": True, "server": "peer", "connected": True, "tools_count": 0, "tools": []}
    listed = await rig.row()
    assert listed["connected"] and listed["resource_tools"] == []
    assert rig.manager.model_tools() == []
    assert "error" in await rig.manager.call_tool("write", {"marker": "x"}, server="peer")
    assert rig.peer.effects() == []


# ── what a request carries once discovery was agreed ────────────────────────


@pytest.mark.parametrize("kind", TRANSPORTS)
async def test_each_stateless_request_names_its_protocol(rig, kind):
    assert (await rig.add(kind, "--era", "stateless"))["connected"]
    region, retries = "S\u00e3o Paulo ", 3
    args = {"region": region, "options": {"retries": retries}}
    # The fixture answers only when the headers it decodes equal the body.
    assert "content" in await rig.manager.call_tool("routed", args)
    assert "content" in await rig.manager.call_tool("routed", {"region": "=?base64?eA==?="})
    assert "content" in await rig.manager.call_tool("routed", {"region": None})
    assert (await rig.manager.call_tool("read_resource", {"uri": "file:///notes/a%20b.txt"}))["contents"]
    rows = [row for row in rig.peer.rows() if row["method"] != "initialize"]
    assert {row["params"]["_meta"][NS + "protocolVersion"] for row in rows} == {"2026-07-28"}
    assert all(row["params"]["_meta"][NS + "clientInfo"]["name"] for row in rows)
    assert all(row["params"]["_meta"][NS + "clientCapabilities"] == {} for row in rows)
    names = [tool.name for tool in rig.manager.servers["peer"].tools]
    if kind == "http":
        call = next(row for row in rows if row["method"] == "tools/call")
        assert call["headers"]["mcp-param-region"].startswith("=?base64?")
        assert call["headers"]["mcp-param-retries"] == "3"
        assert not any("mcp-session-id" in row["headers"] for row in rows)
        assert "misrouted" not in names          # its header annotation cannot be honoured
    else:
        assert "misrouted" in names


@pytest.mark.parametrize("given,hidden,unusable", [
    ({"tools_allow": ["nothing"]}, 6, 0), ({"tools_deny": ["*"]}, 6, 0), ({"tools_allow": ["misrouted"]}, 5, 1)])
async def test_a_catalog_the_owners_filter_empties_is_not_shown_as_empty(rig, given, hidden, unusable):
    assert (await rig.add("http", "--era", "stateless", **given))["connected"]
    row = await rig.row()
    assert row["tools"] == [] and (row["tools_hidden"], row["tools_unusable"]) == (hidden, unusable)
    await rig.client.post("/api/admin/mcp/peer/disconnect")
    row = await rig.row()
    assert (row["tools_hidden"], row["tools_unusable"]) == (0, 0)


# ── reconnecting ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("era", ["handshake", "stateless"])
@pytest.mark.parametrize("kind", TRANSPORTS)
async def test_a_reconnect_never_repeats_a_write_whose_answer_was_lost(rig, kind, era):
    assert (await rig.add(kind, "--era", era))["connected"]
    lost = await rig.manager.call_tool("write", {"marker": "lost"})
    assert lost["error"] == "mcp_write_outcome_unknown" and lost["retry"] is False
    assert rig.peer.effects() == [{"marker": "lost"}]

    if kind == "http":
        # The HTTP server goes away and comes back; the owner presses connect.
        await rig.peer.start("--era", era)
        assert (await rig.client.post("/api/admin/mcp/peer/connect")).json()["connected"]
    else:
        await asyncio.wait_for(rig.manager.servers["peer"]._proc.wait(), 10)
        assert (await rig.manager.tick())["peer"] == "reconnected"
    assert "content" in await rig.manager.call_tool("read", {"marker": "after"})
    assert rig.peer.effects() == [{"marker": "lost"}]
    assert rig.peer.methods().count("tools/call") == 2
    # A new write is a new decision, and runs once.
    await rig.manager.call_tool("write", {"marker": "second"})
    assert rig.peer.effects() == [{"marker": "lost"}, {"marker": "second"}]


@pytest.mark.parametrize("before,now,closed,code", [
    ("handshake", "stateless", "", -32022),
    ("stateless", "handshake", "200:-32600", -32600),
    ("stateless", "handshake", "400:-32600", -32600),
    ("stateless", "handshake", "400:-32000", -32000),
    ("stateless", "handshake", "404:0", None),
    ("handshake", "handshake", "400:-32600", -32600),      # the same server, restarted
])
async def test_a_replaced_http_server_is_agreed_with_again_without_a_replay(rig, before, now, closed, code):
    assert (await rig.add("http", "--era", before))["connected"]
    rig.manager.servers["peer"].health.policy = ReconnectPolicy()     # the waits the hub has
    await rig.peer.start("--era", now, *(["--closed", closed] if closed else []))
    refused = await rig.manager.call_tool("write", {"marker": "one"})
    if code:
        assert refused["error"]["code"] == code
    else:
        assert refused["error"] == "mcp_write_outcome_unknown"    # it did not say what it did
    assert rig.peer.effects() == []
    assert (await rig.row())["connected"] is False
    # The next use reconnects at once; only this call is sent, not the refused one.
    assert "content" in await rig.manager.call_tool("write", {"marker": "two"})
    assert (await rig.row())["protocol"]["era"] == now
    assert rig.peer.effects() == [{"marker": "two"}]
    assert rig.manager.servers["peer"].health.consecutive_failures == 0


async def test_a_replaced_server_nobody_calls_is_agreed_with_again_by_the_supervisor(rig):
    assert (await rig.add("http"))["connected"]
    rig.manager.servers["peer"].health.policy = ReconnectPolicy()
    await rig.peer.start()
    await rig.manager.call_tool("read", {})
    assert await rig.manager.tick() == {"peer": "reconnected"}


@pytest.mark.parametrize("answer", ["200:-32600", "400:-32600", "400:-32050", "404:-32050"])
@pytest.mark.parametrize("era", ["handshake", "stateless"])
async def test_a_server_that_refuses_a_bad_argument_stays_connected(rig, era, answer):
    assert (await rig.add("http", "--era", era))["connected"]
    server = rig.manager.servers["peer"]
    server.health.policy = ReconnectPolicy()
    opened = rig.peer.methods().count("initialize")
    for _ in range(4):
        refused = await rig.manager.call_tool("read", {"marker": f"refuse {answer}"})
        assert refused["error"]["code"] == int(answer.partition(":")[2])
        assert server.is_connected()
    assert "content" in await rig.manager.call_tool("read", {"marker": "good"})
    assert rig.peer.methods().count("initialize") == opened
    assert rig.peer.methods().count("tools/call") == 5
    assert server.health.consecutive_failures == 0


@pytest.mark.parametrize("era", ["handshake", "stateless"])
async def test_an_ordinary_error_does_not_end_the_connection(rig, era):
    assert (await rig.add("http", "--era", era))["connected"]
    assert (await rig.manager.servers["peer"].request("no/such"))["error"]["code"] == -32601
    assert (await rig.manager.servers["peer"].request("tools/call", {"name": "x"}))["error"]["code"] == -32602
    assert (await rig.row())["connected"] is True


@pytest.mark.parametrize("fault", ["stopped", "never connects"])
async def test_a_call_that_never_left_is_reported_as_not_done_and_costs_nothing(rig, fault, monkeypatch):
    assert (await rig.add("http", max_chat_spend_usd=1.0, tool_costs={"write": 0.5}))["connected"]
    if fault == "stopped":
        await rig.peer.stop()
    else:
        async def hang(*_args):
            await asyncio.sleep(60)
        http = rig.manager.servers["peer"]._http
        monkeypatch.setattr(http._client, "_prepare_target", hang)
        http.timeout = 0.05
    answer = await rig.manager.call_tool("write", {"marker": "one"})
    assert answer["error"] == "mcp_connection_lost" and "was not done" in answer["message"]
    assert rig.peer.effects() == [] and _spent(rig) == {}


@pytest.mark.parametrize("kind", TRANSPORTS)
async def test_an_unknown_kind_of_result_is_not_taken_for_success_nor_sent_again(rig, kind):
    assert (await rig.add(kind, "--era", "stateless"))["connected"]
    answer = await rig.manager.call_tool("strange", {})
    assert answer["error"] == "mcp_write_outcome_unknown"
    assert rig.peer.effects() == [{"marker": "strange"}]


async def test_keepalive_works_without_the_removed_ping(rig):
    assert (await rig.add("stdio", "--era", "stateless"))["connected"]
    assert await rig.manager.servers["peer"].ping() is True
    assert "ping" not in rig.peer.methods()


# ── a stateless server that needs the owner before it can finish ────────────


PRICED = {"elicitation": True, "max_chat_spend_usd": 1.0, "tool_costs": {"ask": 0.5}}


def _spent(rig) -> dict:
    return rig.manager.servers["peer"]._chat_spend_units


@pytest.mark.parametrize("kind", TRANSPORTS)
async def test_input_a_stateless_server_needs_is_asked_once_and_the_call_completes_once(rig, kind):
    assert (await rig.add(kind, "--era", "stateless", **PRICED))["connected"]
    call = asyncio.create_task(rig.manager.call_tool("ask", {}))
    card = await rig.card(call)
    shown = rig.queue.get(card)
    assert shown["tool"] == "mcp.elicitation" and shown["args"]["message"] == "Your name?"
    assert rig.peer.effects() == []
    assert (await rig.fill(card, name="Ada"))["ok"] is True
    assert '"Ada"' in _text(await call)
    first, second = [row for row in rig.peer.rows() if row["method"] == "tools/call"]
    assert first["id"] != second["id"]
    assert second["params"]["requestState"] == "state \u00e9/1="      # echoed as it came
    assert len(rig.peer.effects()) == 1 and len(rig.queue.list()) == 1
    assert list(_spent(rig).values()) == [500_000]


@pytest.mark.parametrize("kind", TRANSPORTS)
@pytest.mark.parametrize("owner", ["rejects", "lets it expire", "approves without filling it in",
                                   "never turned questions on"])
async def test_input_the_owner_does_not_give_leaves_the_call_undone(rig, kind, owner, monkeypatch):
    asks = owner != "never turned questions on"
    if owner == "lets it expire":
        wait = rig.queue.await_decision
        monkeypatch.setattr(rig.queue, "await_decision", lambda card, timeout: wait(card, timeout=0.05))
    assert (await rig.add(kind, "--era", "stateless", **{**PRICED, "elicitation": asks}))["connected"]
    call = asyncio.create_task(rig.manager.call_tool("ask", {"required": True}))
    if asks:
        card = await rig.card(call)
        if owner != "lets it expire":
            rig.queue.decide(card, owner != "rejects")
    answer = await call
    assert answer["error"] == "mcp_input_refused" and answer["retry"] is False
    assert len(rig.queue.list()) == int(asks)
    assert rig.peer.effects() == [] and rig.peer.methods().count("tools/call") == 1
    assert _spent(rig) == {}


@pytest.mark.parametrize("wants", [["elicitation"] * 3, ["sampling"], ["roots"]])
async def test_a_stateless_server_gets_no_more_than_the_owner_allows_any_server(rig, wants):
    """Two requests for each call, and a model's answer only where the owner turned that on."""
    assert (await rig.add("stdio", "--era", "stateless", **PRICED))["connected"]
    answer = await rig.manager.call_tool("ask", {"wants": wants})
    assert answer["error"] == "mcp_input_refused"
    assert rig.queue.list() == [] and rig.peer.effects() == []


@pytest.mark.parametrize("limit", ["idle_timeout_seconds", "max_lifetime_seconds", "keepalive_interval"])
async def test_a_server_waiting_for_the_owner_is_in_use(rig, limit):
    assert (await rig.add("stdio", "--era", "stateless", elicitation=True, **{limit: 60}))["connected"]
    call = asyncio.create_task(rig.manager.call_tool("ask", {}))
    card = await rig.card(call)
    much_later = time.time() + 90
    assert await rig.manager.tick(much_later) == {}
    assert (await rig.fill(card, name="Ada"))["ok"] is True
    assert '"Ada"' in _text(await call)
    assert len(rig.peer.effects()) == 1 and rig.peer.methods().count("tools/call") == 2
    # Once the call is over the limit applies again.
    assert (await rig.manager.tick(much_later))["peer"] in ("recycled_idle", "reconnected", "ping_ok")


@pytest.mark.parametrize("kind,back", [("stdio", False), ("stdio", True), ("http", False)])
async def test_a_server_lost_while_the_owner_is_asked_is_reported_as_not_done(rig, kind, back):
    assert (await rig.add(kind, "--era", "stateless", **PRICED))["connected"]
    call = asyncio.create_task(rig.manager.call_tool("ask", {}))
    card = await rig.card(call)
    if kind == "http":
        await rig.peer.stop()
    else:
        process = rig.manager.servers["peer"]._proc
        process.kill()
        await asyncio.wait_for(process.wait(), 10)
    if back:
        assert (await rig.manager.tick())["peer"] == "reconnected"
    assert (await rig.fill(card, name="Ada"))["ok"] is True
    answer = await call
    assert answer["error"] == "mcp_connection_lost" and "was not done" in answer["message"]
    assert rig.peer.effects() == [] and rig.peer.methods().count("tools/call") == 1
    assert _spent(rig) == {}


async def test_an_http_server_that_is_back_by_then_gets_the_owners_answer_once(rig):
    assert (await rig.add("http", "--era", "stateless", **PRICED))["connected"]
    call = asyncio.create_task(rig.manager.call_tool("ask", {}))
    card = await rig.card(call)
    await rig.peer.start("--era", "stateless")
    await rig.fill(card, name="Ada")
    assert '"Ada"' in _text(await call)
    assert len(rig.peer.effects()) == 1 and list(_spent(rig).values()) == [500_000]


@pytest.mark.parametrize("kind", TRANSPORTS)
async def test_a_call_lost_after_the_owners_answer_was_sent_may_have_run(rig, kind):
    assert (await rig.add(kind, "--era", "stateless", **PRICED))["connected"]
    call = asyncio.create_task(rig.manager.call_tool("ask", {"lost": True}))
    await rig.fill(await rig.card(call), name="Ada")
    answer = await call
    assert answer["error"] == "mcp_write_outcome_unknown" and answer["retry"] is False
    assert len(rig.peer.effects()) == 1 and list(_spent(rig).values()) == [500_000]


@pytest.mark.parametrize("kind", TRANSPORTS)
async def test_a_call_cancelled_before_it_ran_costs_nothing_and_one_under_way_keeps_its_cost(rig, kind):
    priced = {**PRICED, "tool_costs": {"ask": 0.5, "write": 0.25}}
    assert (await rig.add(kind, "--era", "stateless", **priced))["connected"]
    asking = asyncio.create_task(rig.manager.call_tool("ask", {}))
    await rig.card(asking)
    asking.cancel()
    await asyncio.gather(asking, return_exceptions=True)
    assert asking.cancelled() and _spent(rig) == {}

    running = asyncio.create_task(rig.manager.call_tool("write", {"marker": "slow"}))
    while not rig.peer.effects():
        assert not running.done(), running.result()
        await asyncio.sleep(0.01)
    waiting = asyncio.create_task(rig.manager.call_tool("ask", {}))      # behind the slow one
    await asyncio.sleep(0.05)
    waiting.cancel()
    running.cancel()
    await asyncio.gather(waiting, running, return_exceptions=True)
    assert list(_spent(rig).values()) == [250_000]
    assert rig.peer.methods().count("tools/call") == 2


async def test_a_priced_read_that_was_not_done_costs_nothing(rig):
    priced = {"max_chat_spend_usd": 1.0, "tool_costs": {"read_resource": 0.3}}
    assert (await rig.add("http", "--era", "stateless", **priced))["connected"]
    refused = await rig.manager.call_tool("read_resource", {"uri": "a://ask"})
    assert refused["error"] == "mcp_input_refused" and _spent(rig) == {}
    assert "error" in await rig.manager.call_tool("read_resource", {"uri": ""})
    assert _spent(rig) == {}
    assert (await rig.manager.call_tool("read_resource", {"uri": "a://b"}))["contents"]
    assert list(_spent(rig).values()) == [300_000]
    await rig.peer.stop()
    assert (await rig.manager.call_tool("read_resource", {"uri": "a://b"}))["error"] == "mcp_connection_lost"
    assert list(_spent(rig).values()) == [300_000]


@pytest.mark.parametrize("stop", ["revoke", "disconnect"])
async def test_access_taken_back_while_the_owner_is_asked_stops_the_call(rig, stop):
    assert (await rig.add("stdio", "--era", "stateless", **PRICED))["connected"]
    call = asyncio.create_task(rig.manager.call_tool("ask", {}))
    card = await rig.card(call)
    if stop == "revoke":
        rig.manager.servers["peer"].revoke_consent()
    else:
        assert (await rig.client.post("/api/admin/mcp/peer/disconnect")).status_code == 200
    await rig.fill(card, name="Ada")
    answer = await call
    assert answer["error"] == "tool_authorization_changed"
    assert rig.peer.effects() == [] and rig.peer.methods().count("tools/call") == 1
    assert _spent(rig) == {}


# ── the setting itself ──────────────────────────────────────────────────────


async def test_the_protocol_setting_is_checked_saved_and_reloaded(rig):
    bad = await rig.client.post("/api/admin/mcp", json={
        "name": "bad", "command": "x-mcp", "protocol": "sse"})
    assert bad.status_code == 400 and bad.json() == {"error": "invalid_option", "option": "protocol"}
    for given, kept in (("modern", "stateless"), ("2026-07-28", "stateless"),
                        ("handshake", "legacy"), ("Auto", "auto")):
        assert operational_options({"protocol": given}, strict=True) == ({"protocol": kept}, None)
    manager = MCPManager()
    manager.register(MCPServer("a", command="x-mcp", options={"protocol": "legacy"}))
    saved = manager.to_config()
    assert saved[0]["protocol"] == "legacy"
    assert candidates(saved)[0]["a"].protocol_mode == "legacy"
    with pytest.raises(SavedReloadRefused):
        candidates([{**saved[0], "protocol": "sse"}])
