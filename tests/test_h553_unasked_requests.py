"""H553: an MCP server over HTTP asks the owner something while no call runs, on its own event stream.

It is answered as in a call: the owner's answer, a denial, and a cancel when nobody answers in time. The stream is
opened again after a break, from the last event the server numbered. ``test_h553_independent_stream.py`` does the
same against the official SDK.
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from agents.core.autonomy.action_approvals import ActionApprovalQueue
from agents.core.mcp import http_transport
from agents.core.mcp.client import MCPManager, MCPServer
from agents.core.mcp.host_requests import MCPHost, SamplingBudget
from agents.core.mcp.http_transport import StreamableHttpTransport

URL = "http://127.0.0.1:9/mcp"
COLOUR = {"message": "Which colour?", "requestedSchema": {
    "type": "object", "properties": {"colour": {"type": "string"}}, "required": ["colour"]}}
SAMPLE = {"messages": [{"role": "user", "content": {"type": "text", "text": "Say hi"}}], "maxTokens": 40}


class Peer:
    """An MCP server with a stream of its own. ``say`` puts a message on it, ``cut`` breaks it off."""

    def __init__(self, *, stream: int = 200, tells: bool = False) -> None:
        self.stream, self.tells = stream, tells
        self.opened: list[httpx.Headers] = []
        self.answers: dict = {}
        self.events: asyncio.Queue = asyncio.Queue()
        self.tools = [{"name": "look", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}}]
        self.generated: list = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            self.opened.append(request.headers)
            return (httpx.Response(200, headers={"content-type": "text/event-stream"}, content=self._events())
                    if self.stream == 200 else httpx.Response(self.stream))
        body = json.loads(request.content or b"{}")
        if "method" not in body and "id" in body:
            self.answers[body["id"]] = body
        if "method" not in body or "id" not in body:
            return httpx.Response(202)
        result = {"initialize": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {"listChanged": self.tells}}},
                  "tools/list": {"tools": self.tools}}.get(body["method"], {})
        return httpx.Response(200, headers={"mcp-session-id": "s1"}, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    async def _events(self):
        while (event := await self.events.get()) is not None:
            if isinstance(event, Exception):
                raise event
            yield event.encode()

    def say(self, message: dict, number: str = "") -> None:
        self.events.put_nowait((f"id: {number}\n" if number else "") + f"data: {json.dumps({'jsonrpc': '2.0', **message})}\n\n")

    def ask(self, number, method: str = "elicitation/create", params: dict = COLOUR, event: str = "") -> None:
        self.say({"id": number, "method": method, "params": params}, event)

    def cut(self) -> None:
        self.events.put_nowait(httpx.ReadError("the connection was reset"))


@pytest.fixture
async def join(monkeypatch):
    """Connect the hub's MCP client to a peer: ``(peer, server, the owner's queue)``."""
    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
    monkeypatch.setattr(http_transport, "LISTEN_AGAIN_SECONDS", 0.01)
    monkeypatch.setattr("agents.core.mcp.client.TOOLS_CHANGED_SECONDS", 0.01)
    managers = []

    async def connect(peer: Peer, **options) -> tuple[Peer, MCPServer, ActionApprovalQueue]:
        queue = ActionApprovalQueue()

        async def generator(**kw):
            peer.generated.append(kw)
            return "hello from nerva"

        def factory(url, headers, *, name, **kw):
            return StreamableHttpTransport(url, headers, name=name,
                                           transport_factory=lambda _target: httpx.MockTransport(peer.handle), **kw)

        manager = MCPManager(host=MCPHost(approvals=lambda: queue, generator=generator,
                                          budget=SamplingBudget(daily_tokens=20_000)))
        server = MCPServer("remote", transport="streamable-http", url=URL, http_transport_factory=factory, trust="full",
                           **(options or {"elicitation": True}))
        manager.register(server)
        managers.append(manager)
        assert await server.connect()
        return peer, server, queue

    yield connect
    for manager in managers:
        await manager.close_all()


async def until(done, seconds: float = 5.0):
    async with asyncio.timeout(seconds):
        while not (value := done()):
            await asyncio.sleep(0.005)
    return value


def cards(queue) -> list[dict]:
    return list(queue.list(status="pending"))


async def test_the_owner_answers_denies_or_lets_a_question_pass(join):
    peer, server, queue = await join(Peer(), elicitation={"enabled": True, "timeout": 1})
    peer.ask("q1")
    (card,) = await until(lambda: cards(queue))
    assert "Which colour?" in json.dumps(card)
    assert server.host.answer_elicitation(card["id"], {"colour": "green"})["ok"]
    assert (await until(lambda: peer.answers.get("q1")))["result"] == {"action": "accept", "content": {"colour": "green"}}

    peer.ask("q2")
    (card,) = await until(lambda: cards(queue))
    queue.decide(card["id"], False, by="owner")
    assert (await until(lambda: peer.answers.get("q2")))["result"] == {"action": "decline"}

    peer.ask("q3")                                                       # nobody answers
    (card,) = await until(lambda: cards(queue))
    assert (await until(lambda: peer.answers.get("q3")))["result"] == {"action": "cancel"}
    assert server.host.answer_elicitation(card["id"], {"colour": "red"})["error"] == "too_late"
    assert len(peer.opened) == 1


async def test_a_completion_is_asked_for_and_a_denial_calls_no_model(join):
    peer, _server, queue = await join(Peer(), sampling={"mode": "ask"})
    peer.ask("s1", "sampling/createMessage", SAMPLE)
    (card,) = await until(lambda: cards(queue))
    queue.decide(card["id"], False, by="owner")
    assert (await until(lambda: peer.answers.get("s1")))["error"]["code"] == -1 and peer.generated == []
    peer.ask("s2", "sampling/createMessage", SAMPLE)
    (card,) = await until(lambda: cards(queue))
    queue.decide(card["id"], True, by="owner")
    assert (await until(lambda: peer.answers.get("s2")))["result"]["content"]["text"] == "hello from nerva"


async def test_the_stream_opens_again_after_a_break_and_a_waiting_question_is_still_answered(join):
    peer, server, queue = await join(Peer())
    assert await until(lambda: server._http.listening)
    peer.ask("q1", event="7")
    (card,) = await until(lambda: cards(queue))
    peer.cut()
    await until(lambda: len(peer.opened) == 2)
    assert peer.opened[0].get("last-event-id") is None and peer.opened[1]["last-event-id"] == "7"
    assert peer.opened[1]["mcp-session-id"] == "s1" and peer.opened[1]["accept"] == "text/event-stream"
    peer.ask("q1", event="8")                                            # sent once more: it is one question
    peer.ask("q2", event="9")
    await until(lambda: len(cards(queue)) == 2)
    server.host.answer_elicitation(card["id"], {"colour": "green"})
    assert (await until(lambda: peer.answers.get("q1")))["result"]["content"] == {"colour": "green"}
    for _ in range(8):                                                   # and breaks do not count against the server
        peer.cut()
    await until(lambda: len(peer.opened) >= 10)
    assert await server.ping()


async def test_a_question_the_server_takes_back_leaves_no_card_and_gets_no_answer(join):
    peer, _server, queue = await join(Peer())
    peer.ask("q1")
    await until(lambda: cards(queue))
    peer.say({"method": "notifications/cancelled", "params": {"requestId": "q1"}})
    await until(lambda: not cards(queue))
    peer.ask(["no", "id"])                                               # nor does what cannot be answered end the stream
    peer.ask("p1", "ping", {})
    await until(lambda: peer.answers.get("p1"))
    assert "q1" not in peer.answers


async def test_two_questions_wait_at_most_and_the_kill_switch_refuses_all(join, monkeypatch):
    peer, _server, queue = await join(Peer())
    for number in ("q1", "q2", "q3"):
        peer.ask(number)
    assert (await until(lambda: peer.answers.get("q3")))["error"]["message"] == "too many requests in one call"
    assert len(cards(queue)) == 2 and set(peer.answers) == {"q3"}
    monkeypatch.setattr("agents.core.mcp.host_requests.halted", lambda *_a, **_k: "estop")
    for card in cards(queue):
        queue.decide(card["id"], False, by="owner")
    await until(lambda: len(peer.answers) == 3)
    peer.ask("q4")
    assert (await until(lambda: peer.answers.get("q4")))["result"] == {"action": "decline"} and not cards(queue)


async def test_no_stream_is_opened_for_a_server_that_may_ask_nothing_and_none_is_forced(join):
    peer, server, _queue = await join(Peer(), sampling={"mode": "off"})
    assert peer.opened == [] and not server._http.listening
    peer, server, _queue = await join(Peer(stream=405))                  # the server has no such stream
    await until(lambda: peer.opened)
    await asyncio.sleep(0.1)
    assert len(peer.opened) == 1 and server._http.listening is None and await server.ping()


async def test_a_changed_tool_list_is_read_again(join):
    peer, server, _queue = await join(Peer(tells=True), sampling={"mode": "off"})
    await until(lambda: peer.opened)
    assert [tool.name for tool in server.tools] == ["look"]
    peer.tools = [*peer.tools, {"name": "find", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}}]
    peer.say({"method": "notifications/tools/list_changed"})
    await until(lambda: [tool.name for tool in server.tools] == ["look", "find"])


async def test_what_waits_ends_with_the_connection(join):
    peer, server, queue = await join(Peer())
    peer.ask("q1")
    await until(lambda: cards(queue))
    await server.close()
    assert not cards(queue) and [task for task in asyncio.all_tasks() if task.get_name().startswith("mcp-stream-")] == []
