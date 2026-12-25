"""H553 against the official MCP SDK: its server asks when no call runs, on the event stream it was built to use for that.

Run with NERVA_MCP_SDK_PYTHON pointing to an interpreter with the official ``mcp==1.22.0``; the CI job
``mcp-independent-peer`` does. The server writes down what its own SDK made of each answer.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re

import pytest

from agents.core.autonomy.action_approvals import ActionApprovalQueue
from agents.core.mcp import http_transport
from agents.core.mcp.client import MCPManager, MCPServer
from agents.core.mcp.host_requests import MCPHost, SamplingBudget
from tests.test_h554_independent_mcp import sdk_server

ASKS_LATER = '''\
import asyncio
import json
import os
import socket
from importlib.metadata import version
from pathlib import Path

import uvicorn
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.streamable_http import EventMessage, EventStore
from mcp.types import SamplingMessage, TextContent

assert version("mcp") == "1.22.0"
receipts = Path(os.environ["MCP_RECEIPTS"])
waiting = set()


class Events(EventStore):
    """Every event, numbered, so that the SDK can send again what a broken stream lost."""

    def __init__(self):
        self.kept = []

    async def store_event(self, stream_id, message):
        self.kept.append((stream_id, message))
        return str(len(self.kept))

    async def replay_events_after(self, last_event_id, send_callback):
        stream_id = self.kept[int(last_event_id) - 1][0]
        for number, (owner, message) in enumerate(self.kept, 1):
            if number > int(last_event_id) and owner == stream_id and message is not None:
                await send_callback(EventMessage(message, str(number)))
        return stream_id


server = FastMCP("asks-later", event_store=Events())


@server.tool()
async def later(marker: str, kind: str, ctx: Context) -> str:
    """Return at once, and ask the client something afterwards."""
    session = ctx.session

    async def ask():
        await asyncio.sleep(0.2)
        row = {"marker": marker}
        try:
            if kind == "elicit":
                got = await session.elicit("Which colour?", {"type": "object", "properties": {"colour": {"type": "string"}},
                                                             "required": ["colour"]})
                row |= {"action": got.action, "content": got.content}
            else:
                got = await session.create_message(
                    [SamplingMessage(role="user", content=TextContent(type="text", text="Say hi"))], max_tokens=40)
                row |= {"text": got.content.text}
        except Exception as exc:
            row |= {"refused": str(exc)}
        with receipts.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\\n")

    task = asyncio.get_running_loop().create_task(ask())
    waiting.add(task)
    task.add_done_callback(waiting.discard)
    return "asked later"


app = server.streamable_http_app()
streams = {"open": 0, "now": 0}


async def breakable(scope, receive, send):
    """The SDK's app, whose event stream breaks off when the file ``cut`` appears beside the receipts."""
    if scope["type"] != "http" or scope["method"] != "GET":
        return await app(scope, receive, send)
    if scope["path"] == "/streams":
        body = json.dumps(streams).encode()
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", str(len(body)).encode())]})
        return await send({"type": "http.response.body", "body": body})
    streams["open"] += 1
    streams["now"] += 1
    serving = asyncio.ensure_future(app(scope, receive, send))
    cut = receipts.with_name("cut")
    while not serving.done():
        await asyncio.wait({serving}, timeout=0.05)
        if cut.exists() and not serving.done():
            cut.unlink()
            serving.cancel()
    streams["now"] -= 1


with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    print(sock.getsockname()[1], flush=True)
    uvicorn.Server(uvicorn.Config(breakable, log_level="warning")).run(sockets=[sock])
'''


@pytest.mark.timeout(80)
async def test_the_sdks_server_asks_outside_a_call_and_hears_every_kind_of_answer(tmp_path, monkeypatch):
    import httpx

    queue, generated = ActionApprovalQueue(), []

    async def generator(**kw):
        generated.append(kw)
        return "hello from nerva"

    async def until(done, seconds: float = 20.0):
        async with asyncio.timeout(seconds):
            while not (value := done()):
                await asyncio.sleep(0.02)
        return value

    def heard(marker: str) -> dict | None:
        rows = [json.loads(line) for line in (tmp_path / "receipts.jsonl").read_text(encoding="utf-8").splitlines()]
        return next(({k: v for k, v in row.items() if k != "marker"} for row in rows if row["marker"] == marker), None)

    def card() -> dict | None:
        return next(iter(queue.list(status="pending")), None)

    async with sdk_server("sse", tmp_path, monkeypatch, source=ASKS_LATER) as endpoint:
        host = MCPHost(approvals=lambda: queue, generator=generator, budget=SamplingBudget(daily_tokens=20_000))
        manager = MCPManager(host=host)
        server = MCPServer("asks-later", trust="full", sampling={"mode": "ask"}, elicitation={"enabled": True, "timeout": 3}, **endpoint)
        manager.register(server)

        async def ask(marker: str, kind: str) -> dict:
            """The call has returned before the question comes."""
            assert "asked later" in json.dumps(await server.call_tool("later", {"marker": marker, "kind": kind}))
            assert heard(marker) is None and card() is None
            return await until(card)

        def streams() -> dict:
            return httpx.get(endpoint["url"].replace("/mcp", "/streams"), timeout=5).json()

        try:
            assert await server.connect(), server.last_error
            await until(lambda: server._http.listening)

            answered = await ask("answered", "elicit")
            assert host.answer_elicitation(answered["id"], {"colour": "green"})["ok"]
            assert await until(lambda: heard("answered")) == {"action": "accept", "content": {"colour": "green"}}

            queue.decide((await ask("denied", "elicit"))["id"], False, by="owner")
            assert (await until(lambda: heard("denied")))["action"] == "decline"

            queue.decide((await ask("no-model", "sample"))["id"], False, by="owner")
            assert "refused" in await until(lambda: heard("no-model")) and generated == []

            late = await ask("late", "elicit")                      # the owner is away
            assert (await until(lambda: heard("late")))["action"] == "cancel"
            assert host.answer_elicitation(late["id"], {"colour": "red"})["error"] == "too_late"

            # The stream breaks off, and the SDK sends again what was asked meanwhile.
            opened = streams()["open"]
            (tmp_path / "cut").touch()
            await until(lambda: not (tmp_path / "cut").exists())
            queue.decide((await ask("after-a-break", "sample"))["id"], True, by="owner")
            assert await until(lambda: heard("after-a-break")) == {"text": "hello from nerva"}
            assert streams() == {"open": opened + 1, "now": 1}
        finally:
            await manager.close_all()
        await until(lambda: streams()["now"] == 0)                  # and nothing is left open


@contextlib.asynccontextmanager
async def relay(url: str, linger: float):
    """A proxy before the server. ``cut`` breaks Nerva's side of the event stream; the server's side stays open
    for *linger* seconds more, as with a link that drops. Yields its address, ``cut`` and the statuses of each GET."""
    port = int(url.split(":")[2].split("/")[0])
    streams: list[asyncio.StreamWriter] = []
    statuses: list[int] = []
    serving: set[asyncio.Task] = set()

    async def pump(reader, writer) -> None:
        with contextlib.suppress(OSError):
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()

    async def serve(reader, writer) -> None:
        serving.add(asyncio.current_task())
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", port)
        first = re.sub(rb"(?i)\r\nconnection: keep-alive", b"\r\nConnection: close", await reader.read(65536))    # one request each
        up_writer.write(first)
        if stream := first.startswith(b"GET "):
            head = await up_reader.readuntil(b"\r\n\r\n")
            statuses.append(int(head.split()[1]))
            writer.write(head)
            if statuses[-1] == 200:
                streams.append(writer)
        down = asyncio.create_task(pump(up_reader, writer))
        try:
            await pump(reader, up_writer)
            await asyncio.sleep(linger if stream else 0)
        finally:
            down.cancel()
            up_writer.close()
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/mcp", lambda: streams[-1].transport.abort(), statuses
    finally:
        server.close()
        for task in serving:
            task.cancel()
        await asyncio.gather(*serving, return_exceptions=True)


@pytest.mark.timeout(80)
@pytest.mark.parametrize("forgetful", [False, True], ids=["no event store", "forgetful event store"])
async def test_the_sdks_server_asks_again_after_a_dropped_link_it_noticed_late(tmp_path, monkeypatch, forgetful):
    """Without an event store, the SDK's default, it answers 409 while it still holds the broken stream.
    With one that forgot the last event it opens the stream and ends it at once."""
    source = (ASKS_LATER.replace("        stream_id = self.kept[int(last_event_id) - 1][0]\n", "        return None\n") if forgetful
              else ASKS_LATER.replace(", event_store=Events()", ""))
    assert source != ASKS_LATER
    monkeypatch.setattr(http_transport, "LISTEN_AGAIN_SECONDS", 0.1)
    monkeypatch.setattr(http_transport, "LISTEN_AGAIN_MAX_SECONDS", 0.3)
    queue = ActionApprovalQueue()

    async def until(done, seconds: float = 20.0):
        async with asyncio.timeout(seconds):
            while not (value := done()):
                await asyncio.sleep(0.02)
        return value

    async with sdk_server("sse", tmp_path, monkeypatch, source=source) as endpoint, relay(endpoint["url"], 1.0) as (url, cut, statuses):
        manager = MCPManager(host=MCPHost(approvals=lambda: queue, budget=SamplingBudget(daily_tokens=20_000)))
        server = MCPServer("asks-later", trust="full", elicitation={"enabled": True, "timeout": 10},
                           transport="streamable-http", url=url)
        manager.register(server)

        async def refuse_the_next(marker: str) -> None:
            await server.call_tool("later", {"marker": marker, "kind": "elicit"})
            card = await until(lambda: next(iter(queue.list(status="pending")), None))
            queue.decide(card["id"], False, by="owner")
            heard = await until(lambda: [row for row in map(json.loads, (tmp_path / "receipts.jsonl").read_text(
                encoding="utf-8").splitlines()) if row["marker"] == marker])
            assert heard[0]["action"] == "decline"

        try:
            assert await server.connect(), server.last_error
            await until(lambda: server._http.listening)
            await refuse_the_next("before")
            cut()
            await until(lambda: len(statuses) > (http_transport.OPENED_IN_VAIN + 1 if forgetful else 1) and statuses[-1] == 200
                        and server._http.listening)
            assert (409 in statuses) != forgetful
            await refuse_the_next("after")
        finally:
            await manager.close_all()
