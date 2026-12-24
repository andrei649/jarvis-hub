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
from agents.core.http_client import PluginEgressError
from agents.core.mcp import http_transport, oauth_client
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
        self.next_get: list[int | Exception] = []       # what the next openings of the stream get instead of it
        self.next_answer: list[int | Exception] = []    # and the next answers to its questions
        self.accepts = ""                               # the only sign-in it knows; none: anybody's
        self.sessions = 1

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            self.opened.append(request.headers)
        if self.accepts and request.headers.get("authorization") != f"Bearer {self.accepts}":
            return httpx.Response(401)
        if request.method == "GET":
            if self.next_get:
                return self._instead(self.next_get)
            return (httpx.Response(200, headers={"content-type": "text/event-stream"}, content=self._events())
                    if self.stream == 200 else httpx.Response(self.stream))
        body = json.loads(request.content or b"{}")
        if "method" not in body and "id" in body:
            if self.next_answer:
                return self._instead(self.next_answer)
            self.answers[body["id"]] = body
        if "method" not in body or "id" not in body:
            return httpx.Response(202)
        result = {"initialize": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {"listChanged": self.tells}}},
                  "tools/list": {"tools": self.tools}}.get(body["method"], {})
        return httpx.Response(200, headers={"mcp-session-id": f"s{self.sessions}"}, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    @staticmethod
    def _instead(planned: list) -> httpx.Response:
        if isinstance(what := planned.pop(0), Exception):
            raise what
        return httpx.Response(what, headers={"content-type": "text/event-stream"} if what == 200 else {})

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
                                           transport_factory=lambda _target: httpx.MockTransport(lambda request: peer.handle(request)), **kw)

        manager = MCPManager(host=MCPHost(approvals=lambda: queue, generator=generator,
                                          budget=SamplingBudget(daily_tokens=20_000)))
        server = MCPServer("remote", transport="streamable-http", url=URL, http_transport_factory=factory, trust="full",
                           **(options or {"elicitation": True}))
        manager.register(server)
        managers.append(manager)
        server.wanted = True
        server.manager = manager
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


async def answers_a_question(peer: Peer, server: MCPServer, queue, number: str) -> bool:
    """The server can still ask something of its own accord, and hears the owner's refusal."""
    await until(lambda: server._http.listening)
    peer.ask(number)
    (card,) = await until(lambda: cards(queue))
    queue.decide(card["id"], False, by="owner")
    return (await until(lambda: peer.answers.get(number)))["result"] == {"action": "decline"}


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


@pytest.mark.parametrize("refusal", [
    400, 401, 403, 408, 409, 410, 429, 500, 503, httpx.ConnectError("down"), PluginEgressError("egress blocked: DNS lookup failed")], ids=str)
async def test_a_stream_that_was_open_opens_again_whatever_the_server_said_meanwhile(join, refusal):
    """409 is what the official SDK answers while it still holds the half that broke off."""
    peer, server, queue = await join(Peer())
    await until(lambda: server._http.listening)
    peer.next_get = [refusal, refusal]
    peer.cut()
    assert await until(lambda: len(peer.opened) >= (4 if isinstance(refusal, int) else 2) and not peer.next_get)
    assert await answers_a_question(peer, server, queue, "q1") and server.is_connected()


async def test_a_stream_refused_at_first_for_a_moment_is_opened_later(join):
    peer = Peer()
    peer.next_get = [409, 401]
    peer, server, queue = await join(peer)
    assert await answers_a_question(peer, server, queue, "q1") and len(peer.opened) == 3


@pytest.fixture
def sign_in(monkeypatch):
    """The hub's stored sign-in, with an authorization server that hands out ``new`` in place of ``old``:
    what it says and how often it was asked."""
    said = {"token": "new", "reason": None, "asked": 0}

    async def access_token(_server, _url, *, rejected=None, pins=None):
        said["asked"] += 1
        return said["token"], said["reason"]

    monkeypatch.setattr(oauth_client, "uses_sign_in", lambda _server: True)
    monkeypatch.setattr(oauth_client, "access_token", access_token)
    return said


async def test_a_sign_in_that_ran_out_while_the_stream_was_broken_is_renewed_and_the_stream_opens(join, sign_in):
    peer, server, queue = await join(Peer())
    await until(lambda: server._http.listening)
    sign_in.update(token=None, reason="refresh_failed")                  # the authorization server is away as well
    server._http.headers["Authorization"] = "Bearer old"
    peer.accepts = "new"
    peer.cut()
    await until(lambda: len(peer.opened) >= 3)
    assert server.is_connected() and not server._http.listening
    sign_in.update(token="new", reason=None)
    await until(lambda: server._http.listening)                          # no call was needed
    assert peer.opened[-1]["authorization"] == "Bearer new"
    assert await answers_a_question(peer, server, queue, "q1")


async def test_a_sign_in_that_cannot_be_renewed_ends_the_connection_for_the_owner_to_see(join, sign_in):
    peer, server, _queue = await join(Peer())
    await until(lambda: server._http.listening)
    sign_in.update(token=None, reason="reauth_required")
    server._http.headers["Authorization"] = "Bearer old"
    peer.accepts = "new"
    peer.cut()
    await until(lambda: not server.is_connected())
    assert server.last_error == "reauth_required"
    await asyncio.sleep(0.1)
    assert sign_in["asked"] == 2 and len(peer.opened) == 2               # once to connect, once for the 401


@pytest.mark.parametrize("renewal", [{"token": "newer"}, {"token": None, "reason": "reauth_required"}], ids=["given", "refused"])
async def test_a_server_that_refuses_only_its_stream_does_not_use_up_the_sign_in(join, sign_in, renewal):
    peer, server, queue = await join(Peer())
    sign_in.update(renewal)
    await until(lambda: server._http.listening)
    peer.next_get = [401] * 5
    peer.cut()
    await until(lambda: not peer.next_get)
    assert sign_in["asked"] == 2 and server.is_connected()               # once to connect, once for the stream
    assert await answers_a_question(peer, server, queue, "q1")


async def test_a_session_lost_while_nothing_runs_is_made_again_and_the_old_question_is_gone(join):
    peer, server, queue = await join(Peer())
    peer.ask("q1")
    (old,) = await until(lambda: cards(queue))
    first = server._http
    server.manager.start(interval=0.05)
    peer.next_get, peer.sessions = [404], 2
    peer.cut()
    await until(lambda: server._http is not first and server.is_connected() and server._http.listening, 15)
    assert peer.opened[-1]["mcp-session-id"] == "s2" and "last-event-id" not in peer.opened[-1]
    assert not cards(queue) and server.host.answer_elicitation(old["id"], {"colour": "red"})["ok"] is False
    assert await answers_a_question(peer, server, queue, "q2") and "q1" not in peer.answers


@pytest.mark.parametrize("lost", [httpx.ConnectError("down"), 503, 429, 401], ids=str)
async def test_an_answer_that_did_not_arrive_is_sent_again(join, lost):
    peer, server, queue = await join(Peer())
    peer.ask("q1")
    (card,) = await until(lambda: cards(queue))
    peer.next_answer = [lost, lost]
    peer.cut()
    assert server.host.answer_elicitation(card["id"], {"colour": "green"})["ok"]
    assert (await until(lambda: peer.answers.get("q1")))["result"] == {"action": "accept", "content": {"colour": "green"}}
    assert await answers_a_question(peer, server, queue, "q2")


async def test_an_answer_is_not_sent_again_for_ever_nor_after_a_stop_nor_when_the_server_does_not_want_it(join, monkeypatch):
    peer, server, queue = await join(Peer())

    async def answer(number: str, planned: list) -> None:
        peer.ask(number)
        (card,) = await until(lambda: cards(queue))
        peer.next_answer = planned
        assert server.host.answer_elicitation(card["id"], {"colour": "green"})["ok"]

    await answer("q1", [400, 500])
    await until(lambda: not server._http._asked)
    assert peer.next_answer == [500] and "q1" not in peer.answers         # refused: once is enough

    monkeypatch.setattr(http_transport, "ANSWER_KEPT_SECONDS", 0.05)
    await answer("q2", [503] * 50)
    await until(lambda: not server._http._asked)
    assert len(peer.next_answer) > 40 and "q2" not in peer.answers

    monkeypatch.setattr(http_transport, "ANSWER_KEPT_SECONDS", 5)
    monkeypatch.setattr(http_transport, "LISTEN_AGAIN_SECONDS", 0.1)
    await answer("q3", [503])
    await until(lambda: not peer.next_answer)
    monkeypatch.setattr("agents.core.mcp.host_requests.halted", lambda *_a, **_k: "estop")
    assert (await until(lambda: peer.answers.get("q3")))["result"] == {"action": "cancel"}


async def test_a_server_that_takes_no_answer_cannot_pile_up_what_waits_to_be_sent_again(join):
    peer, server, queue = await join(Peer())
    await until(lambda: server._http.listening)
    peer.next_answer = [503] * 100_000
    peer.ask("q0")
    (card,) = await until(lambda: cards(queue))
    for number in range(60):
        peer.ask(f"p{number}", "ping", {})
        peer.ask(f"q{number + 1}")
    await until(lambda: len(peer.next_answer) <= 100_000 - 118)         # all but the two that wait for the owner
    await until(lambda: len(server._http._asked) <= http_transport.MAX_ASKED_AT_ONCE)
    server.host.answer_elicitation(card["id"], {"colour": "green"})      # what the owner said is still sent again
    await asyncio.sleep(0.05)
    peer.next_answer.clear()
    assert (await until(lambda: peer.answers.get("q0")))["result"]["action"] == "accept"


async def test_a_renewal_of_the_sign_in_is_finished_when_nobody_waits_for_it_any_more(join, monkeypatch):
    _peer, server, _queue = await join(Peer())
    asked, may_end, stored = asyncio.Event(), asyncio.Event(), []

    async def access_token(*_args, **_kw):
        asked.set()
        await may_end.wait()
        stored.append("new")
        return "new", None

    monkeypatch.setattr(oauth_client, "uses_sign_in", lambda _server: True)
    monkeypatch.setattr(oauth_client, "access_token", access_token)
    waiting = asyncio.create_task(server._renew_bearer("Bearer old"))
    await asked.wait()
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    may_end.set()
    await until(lambda: stored)


@pytest.mark.parametrize("raw", [
    "data: " + "9" * 5000, "data: " + "[" * 200_000, "data: nope", 'data: {"method": "notifications/cancelled", "params": [1]}',
    "id: 7\u00e9\ndata: {}", "id: 7 \ndata: {}", "retry: \u00b2\ndata: {}", "data: " + "x" * 5_000_000,
], ids=["long number", "deep", "no json", "odd params", "id not ascii", "id with a space", "odd retry", "too large"])
async def test_no_event_ends_the_stream_for_good(join, raw):
    peer, server, queue = await join(Peer())
    await until(lambda: server._http.listening)
    peer.events.put_nowait(raw + "\n\n")
    peer.cut()
    await until(lambda: len(peer.opened) >= 2)
    assert await answers_a_question(peer, server, queue, "q1")


async def test_an_event_that_broke_off_halfway_is_asked_for_again(join):
    peer, server, queue = await join(Peer())
    peer.ask("q1", event="7")
    await until(lambda: cards(queue))
    peer.events.put_nowait('id: 8\ndata: {"jsonrpc": "2.0", ')
    peer.cut()
    await until(lambda: len(peer.opened) == 2)
    assert peer.opened[1]["last-event-id"] == "7"


async def test_a_server_that_forgot_the_last_event_is_asked_for_its_stream_without_it(join, monkeypatch):
    """The official SDK opens the stream and ends it at once when its event store does not know the number."""
    monkeypatch.setattr(http_transport, "LISTEN_AGAIN_MAX_SECONDS", 0.02)
    peer, server, queue = await join(Peer())
    peer.ask("p1", "ping", {}, event="7")
    await until(lambda: peer.answers.get("p1"))
    peer.next_get = [503] * 10 + [200] * http_transport.OPENED_IN_VAIN
    peer.cut()
    await until(lambda: not peer.next_get)
    assert all(headers["last-event-id"] == "7" for headers in peer.opened[1:])
    assert await answers_a_question(peer, server, queue, "q1") and "last-event-id" not in peer.opened[-1]


async def test_a_server_replaced_by_one_that_knows_nothing_of_the_connection_is_connected_again(join, monkeypatch):
    peer, server, queue = await join(Peer())
    await until(lambda: server._http.listening)
    first, known = server._http, peer.handle

    async def another(request):                                          # wants a handshake first, and says so with 400
        body = json.loads(request.content or b"{}")
        if request.headers.get("mcp-session-id") == "s1" and body.get("method") != "initialize":
            return httpx.Response(400)
        return await known(request)

    monkeypatch.setattr(peer, "handle", another)
    peer.sessions = 2
    server.manager.start(interval=0.05)
    peer.cut()
    await until(lambda: server._http is not first and server.is_connected(), 15)
    assert await answers_a_question(peer, server, queue, "q1")
