"""H056: an editor's conversation from its first message to its last, over the real program.

``python scripts/nerva.py acp`` runs in its own process, as an editor starts it, against a real hub on a
loopback port with a scripted model. The editor at the other end of its pipes is this file; the same steps
in Neovim and in Emacs themselves are ``test_h542_two_hosts.py``, which needs those programs.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import sys

import pytest

from agents.cli.client import HubClient
from agents.core.acp.jsonrpc import ConnectionClosed, JsonRpcConnection, RpcError
from agents.core.acp.server import BackendRefused
from tests.platform_marks import editor_signal_posix
from tests.terminal_chat_rig import OWNER, REPO, TOKEN, served, tool
from tests.test_g11_acp import Editor, FakeBackend, _card, _wire

pytestmark = pytest.mark.timeout(180)


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    home = tmp_path_factory.mktemp("h056")
    with served(home) as running:
        running.token_file = home / "admin-token"
        running.token_file.write_text(TOKEN, encoding="utf-8")
        running.token_file.chmod(0o600)
        running.project = running.folder / "shop"
        running.project.mkdir()
        yield running


class _Pipe:
    def __init__(self, writer):
        self.write, self.drain = writer.write, writer.drain


class Program(Editor):
    """``nerva acp`` as an editor starts it, and the editor at the other end."""

    def __init__(self, hub, **opts):
        super().__init__(**opts)
        self.hub, self.cwd = hub, str(hub.project)

    async def __aenter__(self):
        kept = {name: value for name, value in os.environ.items()
                if not name.upper().startswith(("JARVIS_", "NERVA_"))}
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, str(REPO / "scripts" / "nerva.py"), "acp", "--token-file", str(self.hub.token_file),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, limit=8 * 1024 * 1024,
            env={**kept, "PYTHONUTF8": "1", "JARVIS_HOME": str(self.hub.home / "editor"),
                 "NERVA_HUB_URL": self.hub.url}, cwd=self.cwd)
        self.conn = JsonRpcConnection(self.process.stdout, _Pipe(self.process.stdin), on_request=self.on_request,
                                      on_notification=self.on_notification)
        self.reading = asyncio.ensure_future(self.conn.serve())
        self.greeting = await self.ask("initialize", protocolVersion=1, clientCapabilities={})
        return self

    async def __aexit__(self, *_):
        with contextlib.suppress(ProcessLookupError):
            self.process.stdin.close()
            await asyncio.wait_for(self.process.wait(), 20)
        await self.reading

    async def ask(self, method, **params):
        return await self.conn.request(method, params, timeout=60)

    async def new(self) -> str:
        return (await self.ask("session/new", cwd=self.cwd, mcpServers=[]))["sessionId"]

    async def prompt(self, sid, text):
        return await self.ask("session/prompt", sessionId=sid, prompt=[{"type": "text", "text": text}])

    @property
    def said(self) -> str:
        return "".join(u["content"]["text"] for u in self.kinds("agent_message_chunk"))


async def _until(check, seconds=20.0):
    for _ in range(int(seconds / 0.02)):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("it did not happen in time")


async def test_a_conversation_is_opened_prompted_closed_and_loaded_with_its_history(hub):
    (hub.project / "till.txt").write_text("drawer 7\n", encoding="utf-8")
    async with Program(hub) as editor:
        assert editor.greeting["agentCapabilities"]["sessionCapabilities"]["close"] == {}
        sid = await editor.new()
        hub.model.play(tool("file_read", path=str(hub.project / "till.txt")), ["It is ", "drawer 7."])
        assert (await editor.prompt(sid, "which drawer is it?"))["stopReason"] == "end_turn"
        assert editor.said == "It is drawer 7."
        assert "drawer 7" in hub.model.asked[-1]                      # what the tool read reached the model
        assert await editor.ask("session/close", sessionId=sid) == {}
        with pytest.raises(RpcError, match="unknown session"):
            await editor.prompt(sid, "still there?")

        editor.updates.clear()
        listed = (await editor.ask("session/list", cwd=editor.cwd))["sessions"]
        assert [row["sessionId"] for row in listed][0] == sid
        assert "modes" in await editor.ask("session/load", sessionId=sid, cwd=editor.cwd, mcpServers=[])
        assert [u["content"]["text"] for u in editor.kinds("user_message_chunk")] == ["which drawer is it?"]
        assert editor.said == "It is drawer 7."
        hub.model.play(["The one you asked about."])
        await editor.prompt(sid, "and which was that?")
        assert "which drawer is it?" in hub.model.asked[-1] and "It is drawer 7." in hub.model.asked[-1]


async def test_a_conversation_nobody_wrote_in_is_not_in_the_editors_list(hub):
    """An editor opens one for every chat; the person who looks for an earlier chat has no use for them."""
    async with Program(hub) as editor:
        used, empty = await editor.new(), await editor.new()
        hub.model.play(["Hello."])
        await editor.prompt(used, "hello")
        for cwd in ({"cwd": editor.cwd}, {}):
            rows = [row["sessionId"] for row in (await editor.ask("session/list", **cwd))["sessions"]]
            assert used in rows and empty not in rows


async def test_a_closed_conversation_leaves_the_editors_others_running(hub):
    async with Program(hub) as editor:
        first, second = await editor.new(), await editor.new()
        hub.model.play(["It is held.\n", hub.model.HOLD, "And finished."])
        running = asyncio.ensure_future(editor.prompt(second, "count slowly"))
        await _until(hub.model.held.is_set)
        await editor.ask("session/close", sessionId=first)
        hub.model.go.set()
        assert (await running)["stopReason"] == "end_turn" and editor.said == "It is held.\nAnd finished."


async def test_a_conversation_closed_in_the_middle_of_an_answer_ends_the_turn(hub):
    async with Program(hub) as editor:
        sid = await editor.new()
        hub.model.play(["It has begun.\n", hub.model.HOLD, "never seen"])
        running = asyncio.ensure_future(editor.prompt(sid, "count slowly"))
        await _until(hub.model.held.is_set)
        await editor.ask("session/close", sessionId=sid)
        assert (await running)["stopReason"] == "cancelled"
        hub.model.go.set()
        assert "never seen" not in editor.said
        await editor.ask("session/load", sessionId=sid, cwd=editor.cwd, mcpServers=[])     # it was let go


async def _runs(hub, sid) -> bool:
    """Whether the hub still writes a reply in *sid*, read or not. Asked over the network, as the
    program is: the hub names a turn to the one who started it."""
    client = HubClient(hub.url, admin_token=TOKEN)
    return bool((await asyncio.to_thread(client.get, f"/chat/stream/live?session_id={sid}"))["turns"])


@pytest.mark.parametrize("how", ["cancel", "close the pipe", pytest.param("signal", marks=editor_signal_posix)])
async def test_a_turn_the_editor_leaves_is_over_on_the_hub_too(hub, how):
    """The hub keeps a reply going for a page that lost its connection, so hanging up is not enough."""
    async with Program(hub) as editor:
        sid = await editor.new()
        hub.model.play(["It has begun.\n", hub.model.HOLD, "never seen"])
        running = asyncio.ensure_future(editor.prompt(sid, "count slowly"))
        await _until(hub.model.held.is_set)
        assert await _runs(hub, sid)
        if how == "cancel":
            await editor.conn.notify("session/cancel", {"sessionId": sid})
            assert (await running)["stopReason"] == "cancelled"
        else:
            if how == "signal":
                editor.process.send_signal(signal.SIGTERM)
            else:
                editor.process.stdin.close()
            assert await asyncio.wait_for(editor.process.wait(), 20) == 0
            with pytest.raises(ConnectionClosed):
                await running
        assert not await _runs(hub, sid)
        hub.model.go.set()


@editor_signal_posix
async def test_an_editor_that_ends_its_agent_with_a_signal_lets_the_conversation_go(hub):
    """Neovim and Emacs end the agent with SIGTERM. The conversation used to stay held for five minutes."""
    async with Program(hub, answer="hang") as editor:
        sid = await editor.new()
        target = hub.project / "price.txt"
        hub.model.play(tool("file_write", path=str(target), content="9\n"), ["I asked."])
        running = asyncio.ensure_future(editor.prompt(sid, "set the price"))
        await _until(editor.permission_seen.is_set)
        cards = hub.client.get("/autonomy/approvals", headers=OWNER).json()["pending"]
        assert [card["payload"]["args"]["path"] for card in cards] == [str(target)]
        editor.process.send_signal(signal.SIGTERM)
        assert await asyncio.wait_for(editor.process.wait(), 20) == 0
        with pytest.raises(ConnectionClosed):
            await running
    assert hub.client.get("/autonomy/approvals", headers=OWNER).json()["pending"] == []    # rejected, not left behind
    assert not target.exists()
    async with Program(hub) as again:
        assert "modes" in await again.ask("session/load", sessionId=sid, cwd=again.cwd, mcpServers=[])


async def test_closing_rejects_the_cards_it_still_asks_about_and_says_when_the_hub_did_not_hear(tmp_path):
    class Deaf(FakeBackend):
        async def close_session(self, session_id):
            raise BackendRefused(0, "no hub answered")

    class Elsewhere(FakeBackend):                  # its lease ran out and another editor opened it
        async def close_session(self, session_id):
            raise BackendRefused(409, "not_holder")

    for backend, answer in ((FakeBackend([_card()]), None), (Elsewhere([_card()]), None),
                            (Deaf([_card()]), "within five minutes")):
        editor = Editor(answer="hang")
        _server, close = await _wire(backend, editor)
        try:
            await editor.conn.request("initialize", {"protocolVersion": 1})
            sid = (await editor.conn.request("session/new", {"cwd": str(tmp_path)}))["sessionId"]
            running = asyncio.ensure_future(editor.conn.request("session/prompt", {
                "sessionId": sid, "prompt": [{"type": "text", "text": "write it"}]}))
            await editor.permission_seen.wait()
            if answer is None:
                assert await editor.conn.request("session/close", {"sessionId": sid}) == {}
            else:
                with pytest.raises(RpcError, match=answer):
                    await editor.conn.request("session/close", {"sessionId": sid})
            assert (await running)["stopReason"] == "cancelled"
            assert [row[:2] for row in backend.decisions] == [(7, "reject")]
            for bad in ({"sessionId": sid}, {"sessionId": "acp_other"}, {}, None):
                with pytest.raises(RpcError):
                    await editor.conn.request("session/close", bad)
        finally:
            await close()


@pytest.mark.parametrize("args, after, said", [
    ({"old_text": "price = 5", "new_text": "price = 9"}, "\ufeffa = 1\r\nprice = 9\r\n", ""),
    ({"patches": [{"old_text": "a = 1", "new_text": "a = 2"}, {"old_text": "price = 5", "new_text": "b = 3"}]},
     "\ufeffa = 2\r\nb = 3\r\n", ""),
    ({"old_text": "price  =  5", "new_text": "price = 9"}, "\ufeffa = 1\r\nprice = 9\r\n", "Not an exact match"),
    ({"old_text": "price = 7", "new_text": "price = 9"}, None, "this edit would be refused"),
])
async def test_an_edit_of_a_passage_is_drawn_as_the_diff_it_makes(tmp_path, args, after, said):
    (tmp_path / "price.txt").write_bytes("\ufeffa = 1\r\nprice = 5\r\n".encode())
    card = _card(kind="toolrpc.file_patch", payload={"tool": "file_patch", "args": {
        "path": str(tmp_path / "price.txt"), **args}})
    backend, editor = FakeBackend([card]), Editor(answer="reject")
    _server, close = await _wire(backend, editor)
    try:
        await editor.conn.request("initialize", {"protocolVersion": 1})
        sid = (await editor.conn.request("session/new", {"cwd": str(tmp_path)}))["sessionId"]
        await editor.conn.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]})
    finally:
        await close()
    call = editor.permissions[0]["toolCall"]
    first = call["content"][0]                       # CodeCompanion draws a diff only when it comes first
    assert (first["newText"] if first["type"] == "diff" else None) == after
    assert "price.txt" in call["title"]
    told = "".join(u["content"]["text"] for u in editor.kinds("agent_message_chunk"))
    assert (said in told) if said else "Before you answer" not in told


def test_the_line_beside_the_accept_key_says_what_is_asked():
    from agents.core.acp.render import card_tool_call

    def line(tool_name, args, **extra):
        return card_tool_call(_card(9, kind=f"toolrpc.{tool_name}", title=f"Tool '{tool_name}' via RPC",
                                    payload={"tool": tool_name, "args": args}, **extra))["title"]

    assert line("terminal_run", {"command": "git commit -m 'fix: x' && git push"}).startswith(
        "`git commit -m 'fix: x' && git push`")
    assert "\u23ce rm -rf b" in line("terminal_run", {"command": "ls a\nrm -rf b"})       # never one innocent line
    assert line("terminal_run", {"command": "x" * 3000}).count("\u2026") == 1              # a cut is seen
    assert line("mcp__mail__send", {"to": "someone"}) == "#9 Tool 'mcp__mail__send' via RPC {\"to\": \"someone\"}"
    assert "/srv/shop/big.txt" in line("file_write", {"path": "/srv/shop/big.txt", "content": "x"})
    assert line("terminal_run", {"command": "rm a"}, reversible=False) == "IRREVERSIBLE \u00b7 `rm a` \u00b7 request #9"
    # A name with two blanks is another name, and a hidden character is not nothing.
    assert "`rm -r 'My\u2423\u2423Files'\ufffd`" in line("terminal_run", {"command": "rm -r 'My  Files'\u200b"})


def test_a_command_is_shown_with_the_computer_and_the_folder_it_runs_in():
    from agents.core.acp.render import card_tool_call

    call = card_tool_call(_card(9, kind="toolrpc.terminal_run", payload={"tool": "terminal_run", "args": {
        "command": "rm -rf build", "target": "web-server", "cwd": "/srv/shop", "background_minutes": 5}}))
    assert call["title"] == ("`rm -rf build` \u00b7 target: web-server \u00b7 cwd: /srv/shop "
                             "\u00b7 background_minutes: 5 \u00b7 request #9")
    body = "\n".join(block["content"]["text"] for block in call["content"])
    assert "target: web-server\ncwd: /srv/shop\nbackground_minutes: 5" in body


def test_the_editors_list_names_a_conversation_as_the_hub_does(hub):
    opened = hub.client.post("/api/acp/sessions", headers=OWNER, json={"cwd": str(hub.project)}).json()
    hub.model.play(["Fine."])
    with hub.client.stream("POST", "/chat/stream", headers=OWNER, json={
            "message": "why does the till round up", "session_id": opened["session_id"]}) as answer:
        answer.read()
    named = hub.client.patch(f"/sessions/{opened['session_id']}/title", headers=OWNER,
                             json={"title": "The till's rounding"})
    assert named.status_code == 200, named.text
    rows = hub.client.get("/api/acp/sessions", headers=OWNER).json()["sessions"]
    assert next(row for row in rows if row["session_id"] == opened["session_id"])["title"] == "The till's rounding"
    closed = hub.client.delete(f"/api/acp/sessions/{opened['session_id']}",
                               headers={**OWNER, "X-ACP-Holder": opened["holder"]})
    assert closed.status_code == 200, closed.text
