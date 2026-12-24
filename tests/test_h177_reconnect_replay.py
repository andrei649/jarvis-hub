"""H177 — drop the socket mid-turn and recover every event in order.

A real uvicorn server serves the hub on loopback and every client reaches it through a small
TCP relay that can cut a connection (RST), or go on accepting the hub's bytes and lose them,
as a dead network does. The model is scripted; its tokens and tool events are synthetic.
"""
import asyncio
import collections
import contextlib
import json
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

import agents.web as web
from agents.cli.client import HubClient, HubError
from agents.core import chat_reconnect as relay
from agents.core import chat_wire
from agents.core.checkpoint import CheckpointManager
from agents.core.observability import tool_events
from agents.core.routers import _deps, chat_pending
from agents.core.security import socket_tickets, token_store
from tests._route_introspect import iter_websocket_routes

TURN, KEY = "a" * 32, "b" * 64
PRIVATE = {"X-Nerva-Turn-Id": TURN, "X-Nerva-Reconnect": KEY}
TOKENS = [f"word{n} " for n in range(40)]
ANSWER = "".join(TOKENS)
DOC = Path(__file__).resolve().parents[1] / "docs" / "chat-wire.md"


class Relay:
    """TCP between a client and the hub. ``cut()`` resets every open connection."""

    def __init__(self, port):
        self.target, self.links, self.losing, self.down = port, set(), False, False
        self.last = b""   # what the hub sent most recently

    async def _pump(self, reader, writer, downstream):
        while data := await reader.read(65536):
            if downstream:
                self.last = data
                if self.losing:
                    continue
            writer.write(data)
            await writer.drain()

    async def _serve(self, reader, writer):
        if self.down:
            writer.transport.abort()
            return
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", self.target)
        link = (writer, up_writer)
        self.links.add(link)
        pumps = [asyncio.create_task(self._pump(reader, up_writer, False)),
                 asyncio.create_task(self._pump(up_reader, writer, True))]
        try:
            await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for pump in pumps:
                pump.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)
            self.links.discard(link)
            for end in link:
                end.transport.abort()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.http, self.ws = f"http://127.0.0.1:{self.port}", f"ws://127.0.0.1:{self.port}"
        return self

    def cut(self):
        for link in list(self.links):
            for end in link:
                end.transport.abort()
        self.losing = False

    async def __aexit__(self, *_):
        self.server.close()
        self.cut()
        await asyncio.sleep(0)


@pytest.fixture
async def hub(monkeypatch, tmp_path):
    from agents.core.memory import conversation, persistence
    from agents.core.memory.manager import MemoryManager

    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path / "memory")
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path / "memory")
    monkeypatch.setattr(chat_wire, "HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(socket_tickets, "_tickets", {})
    orch = MagicMock(session_id="test_session", agents={}, observer=None, notes=None)
    orch.checkpoints = CheckpointManager(":memory:")
    orch.checkpoints.initialize()
    orch.memory = MemoryManager(graph_backend="memory")
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    await orch.memory.new_session(orch.session_id, startup_placeholder=True)
    orch.memory.conversation._save_snapshot(orch.session_id)
    monkeypatch.setattr(web, "orch", orch)
    state = SimpleNamespace(calls=0, messages=[], reached={}, gates={}, stopped=asyncio.Event())

    def gate(number):
        """Hold the model before its word *number* until ``state.gates[number]`` is set."""
        state.reached[number], state.gates[number] = asyncio.Event(), asyncio.Event()

    state.gate = gate

    async def model(message, channel, on_token, agent_override=None, session_id=None, **_):
        state.calls += 1
        state.messages.append(message)
        try:
            for number, token in enumerate(TOKENS):
                if number in state.gates:
                    state.reached[number].set()
                    await state.gates[number].wait()
                await on_token(token)
            return ANSWER
        finally:
            state.stopped.set()

    orch.handle_input_stream = model
    server = uvicorn.Server(uvicorn.Config(web.app, host="127.0.0.1", port=0, lifespan="off",
                                           log_level="error", proxy_headers=False))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    state.port = server.servers[0].sockets[0].getsockname()[1]
    async with Relay(state.port) as wire:
        state.relay = wire
        try:
            yield state
        finally:
            await relay.cancel()
            wire.cut()
            server.should_exit = server.force_exit = True
            await asyncio.wait_for(task, 10)
            orch.checkpoints.close()


async def ticket(state, headers=None):
    async with httpx.AsyncClient(base_url=state.relay.http, trust_env=False) as http:
        response = await http.post("/chat/wire/ticket", headers=headers or {})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()["ticket"]


def dial(state, opened_with, **options):
    return connect(f"{state.relay.ws}/chat/wire", proxy=None, max_size=None,
                   subprotocols=[chat_wire.PROTOCOL, chat_wire.TICKET_PROTOCOL + opened_with], **options)


class Client:
    """A wire client as docs/chat-wire.md describes one: it answers pings and acknowledges."""

    def __init__(self, ws, *, acks=True):
        self.ws, self.acks, self.next_id, self.events = ws, acks, 0, []
        self.pings, self.detached = 0, False

    async def frame(self):
        frame = json.loads(await asyncio.wait_for(self.ws.recv(), 10))
        assert frame["jsonrpc"] == "2.0"
        method = frame.get("method")
        if method == "wire.ping":
            self.pings += 1
            await self.ws.send(json.dumps({"jsonrpc": "2.0", "method": "wire.pong", "params": frame["params"]}))
        elif method == "turn.event":
            self.events.append((frame["params"]["seq"], frame["params"]["event"]))
            if self.acks:
                await self.ws.send(json.dumps({"jsonrpc": "2.0", "method": "turn.ack",
                                               "params": {"turn": TURN, "seq": frame["params"]["seq"]}}))
        elif method == "turn.detached":
            self.detached = True
        return frame

    async def call(self, method, **params):
        self.next_id += 1
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params}))
        async with asyncio.timeout(15):
            while (frame := await self.frame()).get("id") != self.next_id:
                pass
        return frame

    async def until(self, done):
        async with asyncio.timeout(15):
            while not done():
                await self.frame()


@contextlib.asynccontextmanager
async def wire(state, **options):
    async with dial(state, await ticket(state)) as ws:
        client = Client(ws, **options)
        client.ready = (await client.frame())["params"]
        yield client


def ended(events):
    return bool(events) and events[-1][1]["type"] == "end"


def assert_whole_turn(events):
    assert [seq for seq, _ in events] == list(range(1, len(events) + 1))
    assert events[0][1]["type"] == "start" and events[-1][1]["type"] == "end"
    assert "".join(e["text"] for _, e in events if e["type"] == "token") == ANSWER
    assert events[-1][1]["text"] == ANSWER


# ── the acceptance, on each client a person runs ──────────────────────────────────

@pytest.mark.asyncio
async def test_a_wire_socket_cut_twice_mid_turn_recovers_every_event_in_order(hub):
    state = hub
    state.gate(7)
    state.gate(20)
    seen = []
    async with wire(state) as client:
        started = await client.call("turn.start", turn=TURN, key=KEY,
                                    request={"message": "once", "session_id": "test_session"})
        assert started["result"]["turn"] == TURN and started["result"]["replay_seconds"] == relay.grace()
        await asyncio.wait_for(state.reached[7].wait(), 5)
        await client.until(lambda: len(client.events) >= 3)   # the hub holds the newest words back a little
        state.relay.cut()
        seen += client.events
    state.gates[7].set()                               # the model goes on while nobody listens
    await asyncio.wait_for(state.reached[20].wait(), 5)
    async with wire(state) as client:
        assert "result" in await client.call("turn.attach", turn=TURN, key=KEY, after=seen[-1][0])
        await client.until(lambda: len(client.events) >= 3)
        state.relay.cut()
        seen += client.events
    state.gates[20].set()
    async with wire(state) as client:
        await client.call("turn.attach", turn=TURN, key=KEY, after=seen[-1][0])
        await client.until(lambda: ended(client.events))
        seen += client.events
        assert (await client.call("turn.discard", turn=TURN, key=KEY))["result"] == {"ok": True}
        gone = await client.call("turn.attach", turn=TURN, key=KEY, after=0)
        assert gone["error"]["data"]["status"] == 404
    assert_whole_turn(seen)
    assert state.calls == 1


async def swallow(state, client, wanted):
    """Let the hub write into a socket whose bytes no longer arrive, then lose the socket."""
    await client.call("turn.start", turn=TURN, key=KEY, request={"message": "once"})
    await client.until(lambda: len(client.events) >= 3)
    state.relay.losing = True
    state.gates[7].set()
    live = next(iter(relay._live.values()))
    async with asyncio.timeout(5):
        while not wanted(live):
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert not client.ws.close_code and live.sent <= client.events[-1][0]
    return live


@pytest.mark.asyncio
async def test_events_a_dead_socket_swallowed_arrive_on_the_next_one(hub):
    """The hub's writes all returned, yet nothing arrived: only a confirmation counts."""
    state = hub
    state.gate(7)
    async with wire(state) as client:
        await swallow(state, client, lambda live: live.done)
        state.relay.cut()
        seen = list(client.events)
    async with wire(state) as client:
        await client.call("turn.attach", turn=TURN, key=KEY, after=seen[-1][0])
        await client.until(lambda: ended(client.events))
    assert_whole_turn(seen + client.events)
    assert state.calls == 1


@pytest.mark.asyncio
async def test_a_reply_longer_than_the_buffer_waits_for_its_reader_and_is_never_shortened(hub, monkeypatch):
    monkeypatch.setattr(relay, "_MAX_FRAMES", 8)
    state = hub
    state.gate(7)
    async with wire(state) as client:
        live = await swallow(state, client, lambda live: len(live.frames) > 8)
        assert not live.done                           # it waits for the reader it still has
        state.relay.cut()
        after = client.events[-1][0]
    while not live.done:                               # and goes on once that reader is gone
        await asyncio.sleep(0.01)
    async with wire(state) as client:                  # what fell out of the buffer comes in one piece
        assert "result" in await client.call("turn.attach", turn=TURN, key=KEY, after=after)
        await client.until(lambda: ended(client.events))
    (_, replay), *rest = client.events
    assert replay["type"] == "replay" and replay["shortened"] is False
    assert [seq for seq, _ in client.events] == list(range(client.events[0][0], live.last + 1))
    whole = [*replay["events"], *(event for _, event in rest)]
    assert whole[0]["type"] == "start"
    assert "".join(e["text"] for e in whole if e["type"] == "token") == ANSWER
    assert state.calls == 1


@pytest.mark.asyncio
async def test_the_terminal_adds_only_what_it_missed_when_the_buffer_was_too_small(hub, monkeypatch):
    from agents.cli import client as terminal

    monkeypatch.setattr(relay, "_MAX_FRAMES", 4)
    monkeypatch.setattr(terminal, "STREAM_RETRY_SECONDS", 0.05)
    state = hub
    state.gate(7)
    got = []
    client = HubClient(state.relay.http)

    def read():
        for event in client.stream("/chat/stream", {"message": "once"}, headers={"X-Nerva-Turn-Id": TURN}):
            got.append(event)

    turn = asyncio.create_task(asyncio.to_thread(read))
    await asyncio.wait_for(state.reached[7].wait(), 5)
    await asyncio.sleep(0.1)
    live = next(iter(relay._live.values()))
    state.relay.down = True
    state.relay.cut()
    await asyncio.sleep(0.05)
    state.gates[7].set()
    async with asyncio.timeout(5):
        while not live.done:
            await asyncio.sleep(0.01)
    state.relay.down = False
    await asyncio.wait_for(turn, 10)
    assert "".join(e["text"] for e in got if e["type"] == "token") == ANSWER
    assert [e["type"] for e in got if e["type"] not in ("token", "outcome_progress")] == ["start", "reconnecting", "end"]
    assert state.calls == 1


@pytest.mark.asyncio
async def test_a_busy_tool_loop_during_the_drop_loses_no_event(hub):
    """More progress than the turn's own queue holds, all of it while the socket is down."""
    state = hub
    down, busy = asyncio.Event(), 600

    async def tool_loop(message, channel, on_token, **_):
        state.calls += 1
        await on_token("looking ")
        await down.wait()
        for number in range(busy):
            tool_events.TOOL_EVENTS.record({"tool": f"read_{number}", "status": "started"})
            if number % 50 == 0:
                await asyncio.sleep(0.01)
        await on_token("found")
        return "looking found"

    web.orch.handle_input_stream = tool_loop
    body = {"message": "once", "session_id": "test_session", "tool_events": True}
    async with httpx.AsyncClient(base_url=state.relay.http, trust_env=False, timeout=10) as http:
        seen = []
        with contextlib.suppress(httpx.TransportError):
            async with http.stream("POST", "/chat/stream", json=body, headers=PRIVATE) as response:
                async for line in response.aiter_lines():
                    if line.startswith("data: "):
                        seen.append(json.loads(line[6:]))
                        if seen[-1]["type"] == "token":
                            state.relay.cut()
        down.set()
        await asyncio.sleep(0.3)
        again = await http.post("/chat/stream/resume", headers={**PRIVATE, "Last-Event-ID": str(len(seen))})
    assert again.status_code == 200
    rows = [(int(i), json.loads(d)) for i, d in re.findall(r"id: (\d+)\ndata: (.*)\n", again.text)]
    assert [i for i, _ in rows] == list(range(len(seen) + 1, len(seen) + len(rows) + 1))
    tools = [e["event"] for _, e in rows if e["type"] == "tool"]
    assert [t["tool"] for t in tools] == [f"read_{n}" for n in range(busy)]
    assert rows[-1][1]["type"] == "end" and rows[-1][1]["text"] == "looking found"
    assert state.calls == 1


@pytest.mark.asyncio
async def test_the_terminal_chat_picks_the_same_reply_up_after_a_cut(hub, monkeypatch, tmp_path):
    from agents.cli import repl

    state = hub
    state.gate(7)
    drawn = []
    console = repl.Repl.__new__(repl.Repl)
    console._lock = threading.RLock()
    console.inflight, console.session_id, console.last_answer = {}, "test_session", ""
    console.asks, console._generation, console._stream_ok = collections.deque(), 0, None
    console.answer = drawn.append
    said = []
    console.say = said.append
    client = HubClient(state.relay.http)
    turn = asyncio.create_task(asyncio.to_thread(
        console._stream_turn, client, {"message": "once", "session_id": "test_session"}, "test_session", 0, TURN))
    await asyncio.wait_for(state.reached[7].wait(), 5)
    await asyncio.sleep(0.1)
    state.relay.cut()
    state.gates[7].set()
    assert await asyncio.wait_for(turn, 15) is True
    assert re.sub(r"\s", "", "".join(drawn)) == re.sub(r"\s", "", ANSWER)
    assert any("picking up the same reply" in line for line in said), said
    assert not any("incomplete" in line or "stopped" in line for line in said), said
    assert state.calls == 1
    assert not relay._live                             # the finished turn was let go


@pytest.mark.asyncio
async def test_an_editor_turn_survives_a_cut_and_a_cancel_ends_it_at_once(hub):
    from agents.cli.acp_hub import HubBackend

    state = hub
    state.gate(7)
    backend, events, cancel = HubBackend(HubClient(state.relay.http)), [], asyncio.Event()

    async def on_event(event):
        events.append(event)

    turn = asyncio.create_task(backend.stream_turn("test_session", "once", on_event, cancel))
    await asyncio.wait_for(state.reached[7].wait(), 5)
    await asyncio.sleep(0.1)
    state.relay.cut()
    state.gates[7].set()
    end = await asyncio.wait_for(turn, 15)
    assert end["text"] == ANSWER
    assert "".join(e["text"] for e in events if e["type"] == "token") == ANSWER
    assert state.calls == 1

    state.stopped.clear()
    state.gate(7)
    turn = asyncio.create_task(backend.stream_turn("test_session", "again", on_event, cancel))
    await asyncio.wait_for(state.reached[7].wait(), 5)
    cancel.set()
    assert await asyncio.wait_for(turn, 5) is None
    await asyncio.wait_for(state.stopped.wait(), 5)    # not after the replay window
    assert state.calls == 2


@pytest.mark.asyncio
async def test_the_terminal_client_never_retries_what_the_hub_refused_or_never_kept(hub):
    state = hub
    client = HubClient(state.relay.http)

    def run(headers):
        return list(client.stream("/chat/stream", {"message": "once", "session_id": "test_session"}, headers=headers))

    plain = await asyncio.to_thread(run, {})           # no turn id: the ordinary stream
    assert plain[-1]["text"] == ANSWER and not relay._live
    # The hub forgot the turn while the socket was down: said once, never sent again.
    state.gate(7)
    failure = {}

    def broken():
        try:
            run({"X-Nerva-Turn-Id": TURN})
        except HubError as exc:
            failure["error"] = exc

    turn = asyncio.create_task(asyncio.to_thread(broken))
    await asyncio.wait_for(state.reached[7].wait(), 5)
    await relay.cancel()
    state.relay.cut()
    await asyncio.wait_for(turn, 10)
    assert "error" in failure and state.calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["reset", "undo", "retry", "compress"])
async def test_a_command_that_moves_the_conversation_is_recovered_too(hub, command):
    from agents.core.session_continuation import current_instance
    from agents.core.session_transition import record_new_session

    state = hub

    async def move(message, channel, on_token, session_id=None, **_):
        web.orch.session_id = await web.orch.memory.new_session("moved")
        record_new_session(session_id, "moved", current_instance(web.orch.checkpoints, "moved"), command=command)
        return "moved it"

    web.orch.handle_input_stream = move
    async with wire(state) as client:
        await client.call("turn.start", turn=TURN, key=KEY,
                          request={"message": f"/{command}", "session_id": "test_session"})
        await client.until(lambda: ended(client.events))
        state.relay.cut()
    async with wire(state) as client:                  # the end was seen by nobody
        await client.call("turn.attach", turn=TURN, key=KEY, after=0)
        await client.until(lambda: ended(client.events))
    assert client.events[-1][1]["session_id"] == "moved" and client.events[-1][1]["text"] == "moved it"
    await web.orch.memory.clear("moved")
    async with wire(state) as client:
        gone = await client.call("turn.attach", turn=TURN, key=KEY, after=0)
    assert gone["error"]["data"]["status"] == 404


@pytest.mark.asyncio
async def test_a_chat_the_hub_cannot_recognise_again_or_has_no_room_for_still_answers(hub, monkeypatch):
    state = hub
    async with httpx.AsyncClient(base_url=state.relay.http, trust_env=False) as http:
        monkeypatch.setattr(relay, "_MAX_STREAMS", 0)
        full = await http.post("/chat/stream", json={"message": "once"}, headers=PRIVATE)
    assert full.status_code == 200 and "x-nerva-reconnect" not in full.headers
    assert json.loads(full.text.strip().split("data: ")[-1])["text"] == ANSWER
    state.gate(7)
    async with wire(state) as client:
        started = await client.call("turn.start", turn=TURN, key=KEY, request={"message": "once"})
        assert started["result"]["replay_seconds"] == 0    # and the client is told so
        await client.until(lambda: len(client.events) >= 3)
        state.gates[7].set()
        await client.until(lambda: ended(client.events))
        await client.until(lambda: client.detached)
    assert_whole_turn(client.events)


@pytest.mark.asyncio
async def test_finished_turns_make_room_before_a_new_one_goes_without_replay(hub, monkeypatch):
    monkeypatch.setattr(relay, "_MAX_STREAMS", 1)
    async with httpx.AsyncClient(base_url=hub.relay.http, trust_env=False) as http:
        for turn in ("c" * 32, "d" * 32):
            reply = await http.post("/chat/stream", json={"message": "once"},
                                    headers={**PRIVATE, "X-Nerva-Turn-Id": turn})
            assert reply.headers["x-nerva-reconnect"] == "1"
            assert reply.headers["x-nerva-reconnect-window"] == str(relay.grace())
    assert [key[2] for key in relay._live] == ["d" * 32]


# ── the door ──────────────────────────────────────────────────────────────────────

async def refused(state, opened_with, **options):
    with pytest.raises(InvalidStatus) as caught:
        async with dial(state, opened_with, **options):
            pass
    return caught.value.response.status_code


@pytest.mark.asyncio
async def test_a_ticket_opens_one_socket_once_and_soon(hub, monkeypatch):
    state = hub
    used = await ticket(state)
    async with dial(state, used) as ws:
        assert ws.subprotocol == chat_wire.PROTOCOL    # the answer never repeats the ticket
        assert await refused(state, used) == 403
    assert await refused(state, used) == 403
    assert await refused(state, "0" * 64) == 403
    monkeypatch.setattr(socket_tickets, "TICKET_SECONDS", -1)
    assert await refused(state, await ticket(state)) == 403
    with pytest.raises(InvalidStatus):
        async with connect(f"{state.relay.ws}/chat/wire", proxy=None):
            pass
    with pytest.raises(InvalidStatus):                 # and never from the address bar
        async with connect(f"{state.relay.ws}/chat/wire?ticket=x", proxy=None,
                           subprotocols=[chat_wire.PROTOCOL]):
            pass
    assert not socket_tickets._tickets


@pytest.mark.asyncio
async def test_the_sign_in_audit_says_why_a_socket_was_let_in_or_refused(hub, credentials, monkeypatch):
    state, rows = hub, []

    def record(kind, **fields):
        if fields.get("surface") == "websocket":
            rows.append((kind, fields["tier"], fields["reason"]))

    monkeypatch.setattr(_deps, "submit_auth_event", record)
    monkeypatch.setattr(web, "submit_auth_event", record)
    used = await ticket(state, credentials["guest"])
    async with dial(state, used):
        pass
    await refused(state, used)
    await refused(state, await ticket(state, credentials["guest"]), origin="https://evil.example")
    with pytest.raises(InvalidStatus):
        async with connect(f"{state.relay.ws}/chat/wire", proxy=None):
            pass
    assert rows == [("auth_success", "user", "credential"), ("auth_failure", "user", "invalid"),
                    ("auth_failure", "user", "origin"), ("auth_failure", "user", "missing")]


@pytest.mark.asyncio
async def test_a_page_of_another_site_or_a_rebound_name_cannot_open_the_wire(hub):
    state = hub
    assert "/chat/wire" in {route.path for route in iter_websocket_routes(web.app)}
    for origin in ("https://evil.example", f"http://localhost:{state.relay.port}", "null"):
        assert await refused(state, await ticket(state), origin=origin) == 403
    with pytest.raises(InvalidStatus) as caught:       # the browser's own address, under a foreign name
        async with connect(f"ws://rebound.example:{state.relay.port}/chat/wire", proxy=None, host="127.0.0.1",
                           origin=f"http://rebound.example:{state.relay.port}",
                           subprotocols=[chat_wire.PROTOCOL, chat_wire.TICKET_PROTOCOL + await ticket(state)]):
            pass
    assert caught.value.response.status_code == 403
    async with dial(state, await ticket(state), origin=state.relay.http):
        pass


@pytest.fixture
def credentials(monkeypatch, tmp_path):
    """The real guards, with one owner and one user credential."""
    monkeypatch.delitem(web.app.dependency_overrides, web._user_guard)
    monkeypatch.delitem(web.app.dependency_overrides, _deps.user_guard)
    monkeypatch.setattr(web, "USER_TOKEN", "test-user")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "test-admin")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "test-user")
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "test-admin")
    store = token_store.TokenStore(str(tmp_path / "tokens.db"))
    monkeypatch.setattr(token_store, "_store", store)
    yield {"owner": {"X-Admin-Token": "test-admin"}, "guest": {"X-User-Token": "test-user"}}
    store.close()


@pytest.mark.asyncio
async def test_the_wire_is_the_ticket_holder_and_no_more_until_the_sign_in_ends(hub, credentials, monkeypatch):
    state = hub
    async with httpx.AsyncClient(base_url=state.relay.http, trust_env=False) as http:
        assert (await http.post("/chat/wire/ticket")).status_code == 401
        assert (await http.post("/chat/wire/ticket", headers={"X-User-Token": "wrong"})).status_code == 401
    async with dial(state, await ticket(state, credentials["owner"])) as ws:
        owner = Client(ws)
        await owner.call("turn.start", turn=TURN, key=KEY, request={"message": "once"})
        await owner.until(lambda: ended(owner.events))
        async with dial(state, await ticket(state, credentials["guest"])) as other:
            guest = Client(other)                      # with both private values, still not theirs
            stolen = await guest.call("turn.attach", turn=TURN, key=KEY, after=0)
            assert stolen["error"]["data"]["status"] == 404 and not guest.events
            # An upgrade's own header cannot raise what the ticket stands for.
        async with dial(state, await ticket(state, credentials["guest"]),
                        additional_headers=credentials["owner"]) as other:
            guest = Client(other)
            assert "error" in await guest.call("turn.attach", turn=TURN, key=KEY, after=0)
        monkeypatch.setattr(web, "ADMIN_TOKEN", "rotated")
        monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "rotated")
        with pytest.raises(ConnectionClosed) as closed:
            while True:
                await owner.frame()
    assert closed.value.rcvd.code == 1008


@pytest.mark.asyncio
async def test_a_signed_in_browser_opens_the_wire_with_its_cookie_until_it_signs_out(hub, credentials, tmp_path):
    from agents.core.security import browser_session as bs

    state = hub
    state.gate(7)
    store = bs.BrowserSessionStore(str(tmp_path / "sessions.db"))
    bs.reset_session_store(store)
    page = {"Origin": state.relay.http, "Sec-Fetch-Site": "same-origin"}
    try:
        async with httpx.AsyncClient(base_url=state.relay.http, headers=page, trust_env=False) as browser:
            signed = await browser.post("/api/auth/login", json={"secret": "test-admin"})
            assert signed.status_code == 200, signed.text
            assert (await browser.post("/chat/wire/ticket")).status_code == 403          # no CSRF value, no ticket
            csrf = {"X-CSRF-Token": signed.json()["csrf"]}
            opened_with = await ticket(state, {**page, **csrf, "Cookie": _cookies(browser)})
            assert await refused(state, opened_with, origin=state.relay.http) == 403     # the ticket alone is no sign-in
            opened_with = await ticket(state, {**page, **csrf, "Cookie": _cookies(browser)})
            async with dial(state, opened_with, origin=state.relay.http,
                            additional_headers={"Cookie": _cookies(browser)}) as ws:
                client = Client(ws)
                started = await client.call("turn.start", turn=TURN, key=KEY, request={"message": "once"})
                assert "result" in started, started          # a write, admitted by the ticket's CSRF value
                await client.until(lambda: len(client.events) >= 3)
                assert (await browser.post("/api/auth/logout", headers=csrf)).status_code == 200
                with pytest.raises(ConnectionClosed) as closed:
                    while True:
                        await client.frame()
                assert closed.value.rcvd.code == 1008
    finally:
        bs.reset_session_store(None)
        store.close()
    assert state.calls == 1


def _cookies(browser):
    return "; ".join(f"{cookie.name}={cookie.value}" for cookie in browser.cookies.jar)


@pytest.mark.asyncio
async def test_one_caller_cannot_take_every_ticket_or_socket_from_the_others(hub, credentials, monkeypatch):
    monkeypatch.setattr(chat_wire, "MAX_WIRES_EACH", 1)
    monkeypatch.setattr(socket_tickets, "MAX_TICKETS", 4)
    monkeypatch.setattr(socket_tickets, "MAX_EACH", 2)
    state = hub
    first, *_, last = [await ticket(state, credentials["guest"]) for _ in range(6)]
    assert await refused(state, first) == 403                  # it made way for the guest's own later ones
    async with dial(state, last):
        assert await refused(state, await ticket(state, credentials["guest"])) == 403
        async with dial(state, await ticket(state, credentials["owner"])):
            pass
    assert not chat_wire._open_wires


@pytest.mark.asyncio
async def test_the_heartbeat_finds_a_silent_client_and_the_turn_waits_for_it(hub, monkeypatch):
    monkeypatch.setattr(chat_wire, "SILENCE_SECONDS", 1.5)       # a busy test machine is late by tenths of a second
    state = hub
    state.gate(7)
    async with wire(state) as client:
        assert client.ready["heartbeat_seconds"] == chat_wire.HEARTBEAT_SECONDS
        await client.call("turn.start", turn=TURN, key=KEY, request={"message": "once"})
        started = time.monotonic()                      # longer than the limit: answering keeps it open
        await client.until(lambda: time.monotonic() - started > 2 and client.pings >= 12)
        with pytest.raises(ConnectionClosed):           # and a client that stops answering is let go
            started = time.monotonic()
            while time.monotonic() - started < 5:
                await asyncio.wait_for(client.ws.recv(), 5)
    assert not state.stopped.is_set()
    seen = list(client.events)
    state.gates[7].set()
    async with wire(state) as client:
        await client.call("turn.attach", turn=TURN, key=KEY, after=seen[-1][0])
        await client.until(lambda: ended(client.events))
    assert client.events[0][0] > seen[-1][0] and client.events[-1][1]["text"] == ANSWER


@pytest.mark.asyncio
async def test_a_turn_over_the_wire_names_the_profile_its_page_showed(hub, monkeypatch):
    from agents.core.orchestrator import current_principal

    state, shown = hub, []
    monkeypatch.setattr(web.app.state, "runtime_profile", ("work", "run"), raising=False)
    answer = web.orch.handle_input_stream

    async def model(*args, **kwargs):
        shown.append(current_principal().profile_shown)
        return await answer(*args, **kwargs)

    web.orch.handle_input_stream = model
    for headers, turn in (({"X-Nerva-Profile": "work"}, "1" * 32), ({}, "2" * 32)):
        async with dial(state, await ticket(state, headers)) as ws:
            client = Client(ws)
            assert "result" in await client.call("turn.start", turn=turn, key=KEY, request={"message": "once"})
            await asyncio.wait_for(state.stopped.wait(), 5)
            state.stopped.clear()
    assert shown == [True, False]


@pytest.mark.asyncio
async def test_a_hub_published_under_a_path_serves_the_wire_too(hub, monkeypatch):
    monkeypatch.setattr(web.app, "root_path", "/nerva")    # a proxy strips it before the hub
    async with wire(hub) as client:
        assert "result" in await client.call("session.list")
        await client.call("turn.start", turn=TURN, key=KEY, request={"message": "once"})
        await client.until(lambda: ended(client.events))
    assert_whole_turn(client.events)


# ── both directions, one vocabulary ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_client_steers_stops_and_reads_sessions_over_the_same_socket(hub):
    state = hub
    state.gate(7)
    async with wire(state) as client:
        await client.call("turn.start", turn=TURN, key=KEY, request={"message": "once", "session_id": "test_session"})
        await client.until(lambda: len(client.events) >= 5)
        steered = await client.call("turn.steer", turn=TURN, message="in euros")
        assert steered["result"]["status"] == "queued"
        assert (await client.call("question.list"))["result"]["questions"] == []
        unknown = await client.call("question.answer", id="c" * 32, answer="yes")
        assert unknown["error"]["data"]["status"] in (404, 409)
        listed = await client.call("session.list")
        assert isinstance(listed["result"]["sessions"], list)
        viewed = await client.call("session.view", session_id="test_session")
        assert viewed["result"]["session"] == "test_session"
        other = "e" * 64                               # a second page with a key of its own
        (running,) = (await client.call("turn.list", session_id="test_session"))["result"]["turns"]
        assert running["turn_id"] == TURN and running["attached"] is True
        seen, client.events = client.events, []
        claim = {"turn": TURN, "key": other, "session_id": "test_session",
                 "session_instance": running["session_instance"]}
        assert (await client.call("turn.take", **claim))["error"]["data"]["body"]["error"] == "stream_attached"
        assert "result" in await client.call("turn.take", **claim, take=True)
        await client.until(lambda: client.events and client.events[0][1]["type"] == "replay")
        moved = await client.call("turn.attach", turn=TURN, key=KEY, after=seen[-1][0])
        assert moved["error"]["data"]["body"]["error"] == "stream_moved"
        assert (await client.call("turn.stop", turn=TURN))["result"]["interrupted"] == 1
        await client.until(lambda: ended(client.events))
        assert "turn_interrupted" in [n["code"] for n in client.events[-1][1]["notices"]]
    assert state.calls == 1


@pytest.mark.asyncio
async def test_bad_frames_are_refused_one_by_one_and_start_nothing(hub):
    state = hub
    async with wire(state) as client:
        for raw, code in (("{", -32700), ("[]", -32600), ('{"jsonrpc":"1.0","id":1,"method":"turn.start"}', -32600),
                          ('{"jsonrpc":"2.0","id":1,"method":"admin.anything"}', -32601),
                          ('{"jsonrpc":"2.0","id":1,"method":"turn.start","params":[]}', -32602),
                          ('{"jsonrpc":"2.0","method":"turn.start","params":{}}', -32600),
                          ('{"jsonrpc":"2.0","id":1,"method":"turn.start","params":{"turn":"x","key":"y","request":{}}}', -32602),
                          ('{"jsonrpc":"2.0","id":1,"method":"session.view","params":{"session_id":"../../status"}}', -32602)):
            await client.ws.send(raw)
            while "error" not in (frame := await client.frame()):
                pass
            assert frame["error"]["code"] == code, raw
        invalid = await client.call("turn.start", turn=TURN, key=KEY, request={"message": 5})
        assert invalid["error"]["data"]["status"] == 422
        assert (await client.call("session.list"))["result"]["sessions"] is not None   # still open
        await client.ws.send("x" * (chat_wire.MAX_FRAME_BYTES + 1))
        with pytest.raises(ConnectionClosed) as closed:
            while True:
                await client.frame()
    assert closed.value.rcvd.code == 1009
    assert state.calls == 0


def test_the_page_names_every_method_and_event_the_hub_uses():
    page = DOC.read_text(encoding="utf-8")
    source = Path(web.__file__).read_text(encoding="utf-8")
    producer = source[source.index("async def _chat_event_stream("):source.index('@app.post("/chat/stream"')]
    sent = set(re.findall(r"""['"]type['"]: ?['"](\w+)['"]""", producer)) | {"clarify"}
    assert sent | {"replay", "clarify_closed"} == set(chat_wire.TURN_EVENTS)
    for name in (*chat_wire.METHODS, *chat_wire.TURN_EVENTS, "wire.ready", "wire.ping", "wire.pong",
                 "turn.ack", "turn.event", "turn.detached"):
        assert f"`{name}`" in page, name


def test_http_actor_is_the_only_identity_the_wire_knows():
    """A ticket made by nobody is not made: the hub's own rule decides who is asking."""
    from starlette.requests import Request

    stranger = Request({"type": "http", "method": "POST", "path": "/chat/wire/ticket", "headers": [],
                        "client": ("203.0.113.9", 1), "server": ("localhost", 80), "scheme": "http",
                        "query_string": b""})
    assert chat_pending.http_actor(stranger) is None and chat_wire.issue_ticket(stranger) is None


@pytest.mark.asyncio
async def test_ctrl_c_in_the_terminal_ends_the_wait_for_a_hub_that_is_gone(hub, monkeypatch):
    from agents.cli import client as terminal
    from agents.cli import repl

    monkeypatch.setattr(terminal, "STREAM_RETRY_SECONDS", 0.05)
    state = hub
    state.gate(7)
    said = []
    client = HubClient(state.relay.http, timeout=2)
    console = repl.Repl.__new__(repl.Repl)
    console._lock, console._stream_ok = threading.RLock(), None
    console.inflight = {"session_id": "test_session", "turn_id": TURN, "stopped": False}
    console.answer, console.say = (lambda _text: None), said.append
    console.ctx = SimpleNamespace(client=lambda: client)
    turn = asyncio.create_task(asyncio.to_thread(
        console._stream_turn, client, {"message": "once", "session_id": "test_session"}, "test_session", 0, TURN))
    await asyncio.wait_for(state.reached[7].wait(), 5)
    await asyncio.sleep(0.1)
    state.relay.down = True
    state.relay.cut()
    async with asyncio.timeout(5):
        while not any("picking up" in line for line in said):
            await asyncio.sleep(0.01)
    assert not turn.done()
    await asyncio.to_thread(console.interrupt)
    assert await asyncio.wait_for(turn, 10) is True
    assert any("no longer waits" in line for line in said), said
    assert any("stream stopped" in line for line in said), said


def _console(client, said, drawn):
    from agents.cli import repl

    console = repl.Repl.__new__(repl.Repl)
    console._lock, console._stream_ok = threading.RLock(), None
    console.session_id, console.last_answer, console._generation = "test_session", "", 0
    console.asks = collections.deque()
    console.inflight = {"session_id": "test_session", "turn_id": TURN, "stopped": False}
    console.answer, console.say = drawn.append, said.append
    console.ctx = SimpleNamespace(client=lambda: client)
    return console


@pytest.mark.asyncio
@pytest.mark.parametrize("hub_forgot", [False, True])
async def test_a_question_whose_answer_never_came_is_picked_up_or_said_to_be_sent(hub, hub_forgot):
    """The socket dies between the prompt and the first byte of the reply."""
    state = hub
    state.gate(7)
    said, drawn = [], []
    client = HubClient(state.relay.http, timeout=2)
    console = _console(client, said, drawn)
    state.relay.losing = True
    turn = asyncio.create_task(asyncio.to_thread(
        console._stream_turn, client, {"message": "once", "session_id": "test_session"}, "test_session", 0, TURN))
    await asyncio.wait_for(state.reached[7].wait(), 5)
    if hub_forgot:
        await relay.cancel()
    state.relay.cut()
    state.gates[7].set()
    assert await asyncio.wait_for(turn, 15) is True
    assert state.calls == 1
    if hub_forgot:
        assert any("after the message was sent" in line for line in said), said
        assert not any("was not sent" in line for line in said), said
    else:
        assert re.sub(r"\s", "", "".join(drawn)) == re.sub(r"\s", "", ANSWER)


@pytest.mark.asyncio
async def test_a_second_drop_long_after_the_first_gets_its_own_time_although_the_turn_was_quiet(hub, monkeypatch):
    """A long tool or an open question sends no event, only the hub's sign of life every two seconds."""
    from agents.cli import client as terminal

    monkeypatch.setattr(terminal, "STREAM_RETRY_SECONDS", 0.05)
    monkeypatch.setattr(terminal, "STREAM_RECONNECT_SECONDS", 1.0)
    state = hub
    state.gate(7)
    said, drawn = [], []
    client = HubClient(state.relay.http, timeout=2)
    console = _console(client, said, drawn)
    turn = asyncio.create_task(asyncio.to_thread(
        console._stream_turn, client, {"message": "once", "session_id": "test_session"}, "test_session", 0, TURN))
    await asyncio.wait_for(state.reached[7].wait(), 5)
    await asyncio.sleep(0.1)
    state.relay.last = b""
    state.relay.cut()
    async with asyncio.timeout(10):                    # picked up again, and quiet past the time to give up
        while b": ping" not in state.relay.last:
            await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    state.relay.cut()
    await asyncio.sleep(0.1)
    assert not state.stopped.is_set(), said            # the hub was not told to drop the running turn
    state.gates[7].set()
    assert await asyncio.wait_for(turn, 15) is True
    assert re.sub(r"\s", "", "".join(drawn)) == re.sub(r"\s", "", ANSWER), said
    assert sum("picking up the same reply" in line for line in said) == 2, said
    assert state.calls == 1


@pytest.mark.asyncio
async def test_an_editor_is_told_when_the_reply_cannot_be_picked_up(hub, tmp_path):
    from agents.cli.acp_hub import HubBackend
    from tests.test_g11_acp import Editor, FakeBackend, _init, _wire

    state = hub
    state.gate(7)
    hub_backend, editor = HubBackend(HubClient(state.relay.http)), Editor()

    class Backend(FakeBackend):
        async def stream_turn(self, _session, message, on_event, cancel, *, attachments=None):
            return await hub_backend.stream_turn("test_session", message, on_event, cancel)

    _server, close = await _wire(Backend(), editor)
    try:
        _, session = await _init(editor, tmp_path)
        prompt = asyncio.create_task(editor.conn.request(
            "session/prompt", {"sessionId": session, "prompt": [{"type": "text", "text": "once"}]}))
        await asyncio.wait_for(state.reached[7].wait(), 5)
        async with asyncio.timeout(5):
            while not editor.kinds("agent_message_chunk"):
                await asyncio.sleep(0.01)
        await relay.cancel()
        state.relay.cut()
        await asyncio.wait_for(prompt, 10)
    finally:
        await close()
    said = "".join(update["content"]["text"] for update in editor.kinds("agent_message_chunk"))
    assert said.startswith("word0 ") and "stopped before its end" in said and "not sent again" in said, said
    assert state.calls == 1
