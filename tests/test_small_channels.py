"""Small faults of the channels, the rooms and the MCP client that reviewers met beside their own work.

Each test is one of those faults as the owner, or a caller, would meet it.
"""

from __future__ import annotations

import asyncio
import io
import threading

import httpx
import pytest

from agents.core.channels.telegram import TelegramChannel
from agents.core.mcp.client import MCPManager, MCPServer
from agents.core.rooms import RoomStore
from agents.core.security.secret_sources import leases
from tests.mcp_manage_world import HDR, READ, HttpMCP, _Forward, hub_app

ENDED = "sk-ended-at-its-source-0123456789"


async def test_a_telegram_request_with_an_ended_key_in_a_header_is_stopped(monkeypatch):
    monkeypatch.setattr(leases.CredentialLeases, "ended", lambda self: {ENDED: "TELEGRAM_BOT_TOKEN"})
    reached = []

    def answer(request):
        reached.append(request.url.path)
        return httpx.Response(200, json={"ok": True, "result": {}})

    channel = TelegramChannel("1:abc")
    monkeypatch.setattr("agents.core.channels.transport.client_options",
                        lambda _channel: {"transport": httpx.MockTransport(answer)})
    channel._open_client()
    try:
        with pytest.raises(leases.WithdrawnCredential):
            await channel.client.get(f"{channel.api_base}/getMe", headers={"X-Proxy-Auth": f"Bearer {ENDED}"})
        assert reached == []
        await channel.client.get(f"{channel.api_base}/getMe")
        assert len(reached) == 1
    finally:
        await channel.client.aclose()


# ── MCP ──────────────────────────────────────────────────────────────────────


class SlowList(HttpMCP):
    """It holds ``tools/list`` back until the test lets it go."""

    def __init__(self):
        super().__init__(tools=[READ])
        self.asked, self.go = threading.Event(), threading.Event()

    def answer(self, msg):
        if msg["method"] == "tools/list":
            self.asked.set()
            self.go.wait(10)
        return super().answer(msg)


@pytest.fixture
def no_stop(monkeypatch):
    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)


@pytest.mark.parametrize("stopped", [False, True], ids=["", "with the emergency stop on"])
async def test_a_server_disconnected_while_its_tools_are_read_offers_none(no_stop, monkeypatch, stopped):
    peer = SlowList()
    manager = MCPManager()
    server = MCPServer("slow", transport="streamable-http", url=peer.url, trust="full")
    manager.register(server)
    try:
        connecting = asyncio.create_task(manager.connect_server("slow"))
        assert await asyncio.to_thread(peer.asked.wait, 10)
        async def leave_the_answer(self):
            """The answer had arrived in this process when the owner disconnected."""

        with monkeypatch.context() as patch:
            patch.setattr("agents.core.http_client.PluginHTTPClient.close", leave_the_answer)
            await server.close()
        if stopped:
            monkeypatch.setattr("agents.core.estop.is_engaged", lambda: True)
        peer.go.set()
        assert await connecting is False
        monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
        assert (server.wanted, server.all_tools(), manager.get_tools(), manager.model_tools()) == (False, [], [], [])
        assert server.listing is None
        # The owner connects it again: its tools are back.
        assert await manager.connect_server("slow") is True and [t.name for t in server.tools] == ["look"]
    finally:
        peer.go.set()
        await manager.close_all()
        peer.close()


async def test_a_server_disconnected_while_it_waits_for_its_turn_is_not_connected(no_stop):
    peers = SlowList(), HttpMCP(tools=[READ])
    manager = MCPManager()
    manager.connect_concurrency = 1
    for name, peer in zip(("first", "second"), peers, strict=True):
        manager.register(MCPServer(name, transport="streamable-http", url=peer.url, trust="full"))
    try:
        both = asyncio.create_task(manager.connect_all())
        assert await asyncio.to_thread(peers[0].asked.wait, 10)
        await manager.servers["second"].close()
        peers[0].go.set()
        assert await both == {"first": True, "second": False}
        second = manager.servers["second"]
        assert (second.is_connected(), second.all_tools(), peers[1].initialized) == (False, [], 0)
        assert await manager.connect_server("second") is True
    finally:
        peers[0].go.set()
        await manager.close_all()
        for peer in peers:
            peer.close()


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch, hub_app(patch, tmp_path_factory.mktemp("hub")) as running:
        running.orch.rooms = RoomStore(None, host_id="laptop", signing_secret="s")
        yield running


def test_a_test_connection_lists_a_tool_whose_name_is_no_text(hub):
    """Half a surrogate pair is legal in JSON and has no UTF-8 form."""
    peer = HttpMCP(tools=[{**READ, "name": "\ud800odd", "description": "\udfff reads"}, READ])
    try:
        found = hub.call("POST", "/probe", {"name": "odd", "transport": "streamable-http", "url": peer.url,
                                            "trust": "full"})
    finally:
        peer.close()
    assert found["ok"] is True and [tool["name"] for tool in found["tools"]] == ["?odd", "look"]


# ── rooms ────────────────────────────────────────────────────────────────────


def _copied(hub, room, page):
    return hub.client.post(f"/api/rooms/{room}/replicate", json={"page": page}, headers=HDR)


def test_a_room_whose_log_lost_its_start_to_tool_rows_is_copied_to_a_new_hub(hub):
    home = RoomStore(None, host_id="home", signing_secret="s")
    room = home.create("Trip")["id"]
    home.add_message(room, "user", "the first words")
    for turn in range(52):
        home.add_message(room, "user", f"question {turn}")
        for call in range(40):
            home.add_tool_result(room, agent="friday", child="", tool="look", outcome="ok", summary=str(call))
    page = home.export_log_page(room, limit=0)
    assert page["entries"][0]["seq"] > 1, "the log has begun to lose its start"

    answer = _copied(hub, room, page)
    assert (answer.status_code, answer.json().get("last_seq")) == (200, page["last_seq"]), answer.text
    here = hub.client.get(f"/api/rooms/{room}/replica-state", headers=HDR).json()
    assert (here["authority_role"], here["last_digest"]) == ("replica", page["last_digest"])


def _nerva(hub, *argv):
    from agents.cli.nerva import Context, main

    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={}, out=out, err=err, inp=io.StringIO(""), client_factory=lambda env: _Forward(hub))
    return main(["rooms", *argv], context=ctx), out.getvalue() + err.getvalue()


def test_a_copy_that_parted_is_deleted_from_the_terminal_and_copied_anew(hub):
    home = RoomStore(None, host_id="home", signing_secret="s")
    room = home.create("Kitchen")["id"]
    home.add_message(room, "user", "hello")
    assert _copied(hub, room, home.export_log_page(room)).status_code == 200
    # The same room, written anew at the other hub: nothing in common any more.
    home._rooms[room]["event_log"], home._rooms[room]["history"] = [], []
    home.add_message(room, "user", "from the start again")
    home.add_message(room, "user", "and more")
    parted = _copied(hub, room, home.export_log_page(room))
    assert (parted.status_code, parted.json()["error"]) == (409, "log_divergence")

    code, said = _nerva(hub, "delete", room)
    assert code != 0 and "copy" in said and "--confirm" in said
    assert hub.orch.rooms.get(room) is not None, "nothing is deleted before you confirm"
    code, said = _nerva(hub, "delete", room, "--confirm")
    assert code == 0 and room in said and hub.orch.rooms.get(room) is None
    assert _copied(hub, room, home.export_log_page(room)).json()["last_seq"] == 2


def test_the_terminal_says_that_a_room_held_here_is_gone_for_good(hub):
    room = hub.orch.rooms.create("Ours")["id"]
    code, said = _nerva(hub, "delete", room)
    assert code != 0 and "this hub holds" in said and "for good" in said and hub.orch.rooms.get(room) is not None
    assert _nerva(hub, "delete", "no-such-room")[0] != 0
