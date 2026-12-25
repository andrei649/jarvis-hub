"""H563 — the scoped listener policy of the A2A channel, against a hostile peer.

A peer needs two routes. These tests boot the real hub once with A2A on a port of its own
and talk to that port over a socket: a hostile peer that holds a valid shared secret (and
even the owner's token) finds the task route and the agent card there and nothing else of
the hub; a network address opens only when the owner named one AND a peer is allowed; and
no peer can make the hub forget a request another peer already sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import os
import signal
import socket
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

import agents.core.routers.a2a as a2a_router
import agents.web as web
from agents.core import a2a, idempotency
from agents.core.a2a import A2ARefused, A2ARegistry, _hmac
from tests._route_introspect import iter_effective_routes

OWNER = {"X-Admin-Token": "synthetic-h563-owner-token"}
HERE, ELSEWHERE = ("127.0.0.1", 50000), ("203.0.113.9", 50000)      # TEST-NET-3: another computer
TASK, CARD = "/api/a2a/task", "/.well-known/agent-card"
PEERS = {("POST", TASK), ("GET", CARD), ("GET", CARD + ".json"),
         ("POST", TASK + "/state"), ("POST", TASK + "/cancel"), ("POST", TASK + "/answer")}      # H246, H121
HOST, PORT = "JARVIS_A2A_HOST", "JARVIS_A2A_PORT"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def booted():
    """The hub as it runs, its lifespan included, with ``NERVA_A2A_PORT`` set."""
    before, patch, port = dict(os.environ), pytest.MonkeyPatch(), _free_port()
    patch.setattr(web, "ADMIN_TOKEN", OWNER["X-Admin-Token"])
    for name in (HOST, "NERVA_A2A_HOST", "NERVA_A2A_PORT", "NERVA_A2A_ENABLED", "JARVIS_ALLOWED_HOSTS"):
        patch.delenv(name, raising=False)
    patch.setenv("JARVIS_A2A_ENABLED", "1")
    patch.setenv(PORT, str(port))
    try:
        with TestClient(web.app, headers=OWNER, client=HERE) as hub:
            yield SimpleNamespace(hub=hub, port=port)
    finally:
        patch.undo()
        os.environ.clear()
        os.environ.update(before)


@pytest.fixture
def world(booted, monkeypatch, tmp_path):
    """An honest peer (alice) and a hostile one with a valid shared secret (mallory)."""
    from agents.core import a2a_listener

    registry = A2ARegistry(path=str(tmp_path / "a2a.json"), identity_secret="idk")
    monkeypatch.setattr(a2a_router, "_a2a_registry", registry)
    monkeypatch.setattr(idempotency, "_store", idempotency.IdempotencyStore(tmp_path / "idem.db"))
    monkeypatch.setattr(a2a_listener, "CONNECTION_SECONDS", 600.0)       # a slow machine, not the subject
    keys = {name: registry.add_peer(name)["secret"] for name in ("alice", "mallory")}
    peer = httpx.Client(base_url=f"http://127.0.0.1:{booted.port}", trust_env=False, timeout=10)

    def sync():
        booted.hub.portal.call(a2a_listener.peers_changed)

    def signed(name, payload, nonce, *, at=None, **extra):
        raw, stamp = json.dumps(payload), str(int(at or time.time()))
        return raw, {"X-A2A-Peer": name, "X-A2A-Timestamp": stamp, "X-A2A-Nonce": nonce,
                     "X-Signature-256": _hmac(keys[name], f"{stamp}.{nonce}.{raw}"), **extra}

    def send(*args, **kw):
        raw, headers = signed(*args, **kw)
        return peer.post(TASK, content=raw, headers=headers)

    def shown():
        return booted.hub.get("/api/a2a/peers").json()["listener"]

    sync()
    yield SimpleNamespace(hub=booted.hub, port=booted.port, reg=registry, keys=keys, peer=peer, sync=sync,
                          signed=signed, send=send, shown=shown)
    peer.close()
    monkeypatch.undo()                 # the settings as the hub booted with them, then the port follows
    sync()


# ── the port serves the peer routes and nothing else ─────────────────────────────


def test_a_peer_reaches_the_task_route_on_its_own_port_and_nothing_else(world):
    assert world.send("mallory", {"task": "summarise the paper"}, "nonce-0001").json()["accepted"] is True
    assert world.peer.get(CARD).json()["name"] == "jarvis"

    # Every route of the hub, asked for with the owner's own token and the peer's signature.
    raw, headers = world.signed("mallory", {}, "nonce-0002")
    asked, open_ = 0, []
    for path, methods, _route in _every_route():
        concrete = path.replace("{", "").replace("}", "")
        for method in methods:
            if (method, path) in PEERS:
                continue
            answer = world.peer.request(method, concrete, headers={**headers, **OWNER},
                                        content=raw if method in ("POST", "PUT", "PATCH") else None)
            asked += 1
            if answer.status_code != 404 or answer.text not in ('{"error":"not found"}', ""):
                open_.append((method, path, answer.status_code))
    assert asked > 500 and open_ == []
    for path in ("/", "/v2/", "/docs", "/openapi.json", "/static/x", TASK + "/", "/API/a2a/task", "//api/a2a/task",
                 "/x/../api/a2a/inbox"):
        assert world.peer.post(path, headers=OWNER).status_code == 404, path

    # The hub's own port no longer has the two routes, not even for this computer.
    assert world.hub.post(TASK, content=raw, headers=headers).status_code == 404
    assert world.hub.get(CARD).status_code == 404
    assert world.hub.get("/api/a2a/inbox").json()["inbox"][0]["peer_id"] == "mallory"
    assert len(world.reg.list_inbox()) == 1


def _every_route():
    for route in iter_effective_routes(web.app):
        methods = sorted(set(getattr(route, "methods", None) or ()) - {"HEAD"})
        if methods:
            yield route.path, methods, route


def test_a_hub_credential_sent_to_the_a2a_port_is_never_read():
    from agents.core.a2a_listener import OWN_PORT_KEY, PeerDoor

    seen, sent = [], []

    async def hub(scope, _receive, _send):
        seen.append(scope)

    async def send(message):
        sent.append(message)

    registry = SimpleNamespace(has_usable_peer=lambda: False)
    headers = [(b"host", b"127.0.0.1"), (b"x-a2a-peer", b"mallory"), (b"X-Admin-Token", b"guess"),
               (b"x-user-token", b"guess"), (b"cookie", b"nerva=guess"), (b"authorization", b"Bearer guess"),
               (b"x-nerva-profile", b"work"), (b"origin", b"http://127.0.0.1")]
    scope = {"type": "http", "method": "POST", "path": TASK, "raw_path": b"/api/a2a/%74ask", "query_string": b"a=1",
             "headers": headers, "client": HERE, "server": ("127.0.0.1", 1)}
    with pytest.MonkeyPatch.context() as env:
        env.setenv("JARVIS_A2A_ENABLED", "1")
        env.setenv(PORT, "18770")
        env.delenv(HOST, raising=False)
        asyncio.run(PeerDoor(hub, lambda: registry)(dict(scope), None, send))
        assert [name for name, _ in seen[0]["headers"]] == [b"host", b"x-a2a-peer"]
        assert seen[0]["raw_path"] == TASK.encode() and seen[0]["query_string"] == b"" and seen[0][OWN_PORT_KEY] is True
        # A connection from another computer opens nothing while the rule says this computer only.
        asyncio.run(PeerDoor(hub, lambda: registry)({**scope, "client": ELSEWHERE}, None, send))
    assert len(seen) == 1 and sent[0]["status"] == 404


def test_the_a2a_port_applies_identity_size_host_and_replay_rules(world):
    raw, headers = world.signed("alice", {"task": "pay invoice 7"}, "nonce-0001")
    as_alice = {**headers, "X-Signature-256": _hmac(world.keys["mallory"], raw)}
    assert world.peer.post(TASK, content=raw, headers=as_alice).json() == {"error": "rejected"}
    rebound = world.peer.post(TASK, content=raw, headers={**headers, "Host": "rebound.attacker.example"})
    assert rebound.status_code == 400
    # A task not bound to a moment is refused before anyone is identified: known peer or not.
    for name in ("alice", "nobody"):
        bare = world.peer.post(TASK, content=raw, headers={
            "X-A2A-Peer": name, "X-Signature-256": _hmac(world.keys["alice"], raw)})
        assert (bare.status_code, bare.json()) == (401, {"error": "timestamp_required"})
    assert world.send("alice", {"task": "old"}, "nonce-0002", at=time.time() - 600).status_code == 401
    big = world.peer.post(TASK, headers=headers, content=(b"x" * 16_000 for _ in range(8)))    # no length stated
    assert (big.status_code, big.json()) == (413, {"error": "too_large"})
    assert world.reg.list_inbox() == [] and world.reg._recent == {}

    assert world.peer.post(TASK, content=raw, headers=headers).status_code == 200
    for extra in ({}, {"Idempotency-Key": "a-fresh-key-0001"}):
        again = world.peer.post(TASK, content=raw, headers={**headers, **extra})
        assert (again.status_code, again.json()) == (409, {"error": "replayed"})
    a2a_router._a2a_registry = A2ARegistry(path=str(world.reg.path), identity_secret="idk")     # a restart
    assert world.peer.post(TASK, content=raw, headers=headers).status_code == 409
    assert len(a2a_router._a2a_registry.list_inbox()) == 1


def test_idle_connections_neither_pile_up_nor_keep_the_peers_out(world, monkeypatch):
    from agents.core import a2a_listener

    monkeypatch.setattr(a2a_listener, "MAX_CONNECTIONS", 3)
    monkeypatch.setattr(a2a_listener, "CONNECTION_SECONDS", 0.5)
    held = [socket.create_connection(("127.0.0.1", world.port), timeout=5) for _ in range(6)]
    try:
        for sock in held[:3]:
            sock.sendall(b"POST /api/a2a/task HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Le")     # and then nothing
        deadline = time.monotonic() + 5
        while (connections := len(a2a_listener._running._server.server_state.connections)) != 3:
            assert time.monotonic() < deadline, connections
            time.sleep(0.02)
        for sock in held:                                            # the extra ones at once, the rest in time
            with contextlib.suppress(ConnectionResetError):          # dropped, not answered
                while sock.recv(4096):
                    pass
    finally:
        for sock in held:
            sock.close()
    assert world.send("alice", {"task": "real work"}, "nonce-0001").status_code == 200


def test_one_address_cannot_hold_every_connection(world, monkeypatch):
    from agents.core import a2a_listener

    monkeypatch.setattr(a2a_listener, "MAX_CONNECTIONS", 4)
    monkeypatch.setattr(a2a_listener, "MAX_PER_ADDRESS", 2)
    held = [socket.create_connection(("127.0.0.1", world.port), timeout=5, source_address=("127.0.0.2", 0))
            for _ in range(8)]
    try:
        # The connections are taken in order, so the peer's arrives after all of the stranger's.
        assert world.send("alice", {"task": "real work"}, "nonce-0001").status_code == 200
        held_by = [conn.client[0] for conn in a2a_listener._running._server.server_state.connections]
        assert held_by.count("127.0.0.2") == 2
    finally:
        for sock in held:
            sock.close()


# ── two switches open the network, and either one closes it ──────────────────────────


def _reached(address, port):
    try:
        with socket.create_connection((address, port), timeout=2):
            return True
    except OSError:
        return False


def test_the_network_address_opens_with_the_first_allowed_peer_and_closes_with_the_last(world, monkeypatch):
    from agents.core import a2a_listener

    local, wide = f"127.0.0.1:{world.port}", f"0.0.0.0:{world.port}"

    def expect(address, network, words):
        shown = world.shown()
        assert (shown["address"], shown["network"]) == (address, network), shown
        assert words in shown["note"], shown
        served = [sock.getsockname() for server in a2a_listener._running._server.servers for sock in server.sockets]
        assert [f"{host}:{port}" for host, port in served] == [address]      # the socket itself, not the report
        assert _reached("127.0.0.1", world.port)

    expect(local, False, "only this computer")                       # two peers, no address named
    for name in ("alice", "mallory"):
        assert world.hub.delete(f"/api/a2a/peers/{name}").status_code == 200
    monkeypatch.setenv(HOST, "0.0.0.0")
    world.sync()
    expect(local, False, "no peer is allowed yet")                   # an address, no peer
    world.keys["alice"] = world.hub.post("/api/a2a/peers", json={"peer_id": "alice"}).json()["secret"]
    expect(wide, True, "nothing else of the hub")                    # both
    assert world.send("alice", {"task": "on the wide address"}, "nonce-net-1").status_code == 200
    assert world.peer.get("/healthz").status_code == 404
    world.hub.post("/api/a2a/peers/alice/policy", json={"allowed": False})
    expect(local, False, "no peer is allowed yet")                   # its only peer suspended
    world.hub.post("/api/a2a/peers/alice/policy", json={"allowed": True})
    expect(wide, True, "nothing else of the hub")
    world.hub.delete("/api/a2a/peers/alice")
    expect(local, False, "no peer is allowed yet")
    monkeypatch.setenv(HOST, "nerva.example")                        # not an address
    world.reg.add_peer("bob")
    world.sync()
    expect(local, False, "not an IP address")


@pytest.mark.parametrize("host, usable, expected", [
    ("", True, ("127.0.0.1", False)), ("localhost", True, ("127.0.0.1", False)), ("::1", True, ("::1", False)),
    ("0.0.0.0", False, ("127.0.0.1", False)), ("0.0.0.0", True, ("0.0.0.0", True)),
    ("::", False, ("127.0.0.1", False)), ("::", True, ("::", True)), (" 192.0.2.7 ", True, ("192.0.2.7", True)),
    ("192.0.2.7", False, ("127.0.0.1", False)), ("*", True, ("127.0.0.1", False)),
    ("0.0.0.0:8770", True, ("127.0.0.1", False)), ("192.0.2.0/24", True, ("127.0.0.1", False)),
])
def test_an_address_alone_or_a_peer_alone_never_widens_the_bind(host, usable, expected):
    from agents.core.a2a_listener import resolve_a2a_bind

    assert resolve_a2a_bind(host, usable)[:2] == expected


@pytest.mark.parametrize("record, usable", [
    ({"secret": "s"}, True), ({"secret": "s", "allowed": True}, True), ({"secret": "s", "allowed": False}, False),
    ({"secret": ""}, False), ({}, False), ({"secret": 7}, False), ("not a record", False),
])
def test_only_an_allowed_peer_that_could_sign_counts_as_a_peer(tmp_path, record, usable):
    path = tmp_path / "a2a.json"
    path.write_text(json.dumps({"peers": {"p": record}}), encoding="utf-8")
    assert A2ARegistry(path=str(path), identity_secret="idk").has_usable_peer() is usable


# ── the hub's own port, when A2A has none ────────────────────────────────────────────


def test_a_hub_on_the_network_does_not_offer_a2a_to_the_network_by_itself(world, monkeypatch, caplog):
    from agents.core import a2a_listener

    monkeypatch.setenv(PORT, "")
    monkeypatch.setattr(a2a_listener, "_refusal_said", False)
    monkeypatch.setenv("JARVIS_HOST", "0.0.0.0")                     # the whole hub, for the owner's phone
    raw = json.dumps({"task": "hello"})
    headers = {"X-A2A-Peer": "alice", "X-Signature-256": _hmac(world.keys["alice"], raw)}
    phone, here = TestClient(web.app, client=ELSEWHERE), TestClient(web.app, client=HERE)

    def ask(client, **extra):
        return client.post(TASK, content=raw, headers={**headers, **extra}).status_code

    for _ in range(2):
        assert ask(phone) == 404 and phone.get(CARD).status_code == 404
    assert [r.getMessage() for r in caplog.records if "another computer was refused" in r.getMessage()]
    assert sum("another computer was refused" in r.getMessage() for r in caplog.records) == 1
    assert ask(here, **{"X-Forwarded-For": "127.0.0.1"}) == 404      # a proxy nobody listed vouches for no one
    assert world.reg.list_inbox() == []
    assert ask(here) == 200 and ask(here) == 409                     # this computer, as before
    monkeypatch.setenv(HOST, "0.0.0.0")
    assert ask(phone) == 409 and phone.get(CARD).status_code == 200  # let in, and still a replay
    monkeypatch.setenv(HOST, "192.0.2.7")                            # one address: requests that arrive at it
    assert ask(phone) == 404
    arrived = TestClient(web.app, client=ELSEWHERE, base_url="http://192.0.2.7")
    assert ask(arrived) == 409
    for name in ("alice", "mallory"):
        world.reg.set_peer_policy(name, allowed=False)
    assert ask(arrived) == 404


def test_on_the_hubs_own_port_the_owner_reads_which_address_answers(world, monkeypatch, caplog):
    from agents.core import a2a_listener

    monkeypatch.setenv(PORT, "")
    monkeypatch.setenv(HOST, "0.0.0.0")
    world.sync()
    monkeypatch.setenv("JARVIS_HOST", "127.0.0.1")                   # only a proxy can bring a peer here
    note = world.shown()["note"]
    assert "NERVA_HOST keeps that port on this computer" in note
    monkeypatch.setenv("JARVIS_HOST", "0.0.0.0")
    assert "at every address of the hub" in world.shown()["note"]
    monkeypatch.setenv(HOST, "192.0.2.7")
    assert "at 192.0.2.7" in world.shown()["note"]
    # A peer that knocks at another address is refused for that reason, not for a missing setting.
    monkeypatch.setattr(a2a_listener, "_refusal_said", False)
    assert TestClient(web.app, client=ELSEWHERE, base_url="http://192.0.2.8").get(CARD).status_code == 404
    said = [r.getMessage() for r in caplog.records if "another computer was refused" in r.getMessage()]
    assert len(said) == 1 and "NERVA_A2A_HOST is 192.0.2.7" in said[0]


# ── a port that cannot be opened ─────────────────────────────────────────────────────


def test_a_port_that_cannot_be_opened_closes_a2a_and_leaves_the_hub_running(world, monkeypatch):
    def closed(words):
        world.sync()
        shown = world.shown()
        assert shown["address"] == "" and shown["network"] is False and words in shown["note"], shown
        assert not _reached("127.0.0.1", world.port)
        assert world.hub.get(CARD).status_code == 404                # never back to the hub's port
        assert world.hub.get("/healthz").status_code == 200

    monkeypatch.setenv(PORT, "80 80")
    closed("not a port number")
    monkeypatch.setenv(PORT, "0")
    closed("not a port number")
    monkeypatch.setenv("JARVIS_PORT", "18080")
    monkeypatch.setenv(PORT, "18080")
    closed("the hub's own port")
    monkeypatch.setenv("JARVIS_A2A_ENABLED", "0")
    monkeypatch.setenv(PORT, str(world.port))
    closed("A2A is off")
    monkeypatch.setenv("JARVIS_A2A_ENABLED", "1")
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        monkeypatch.setenv(PORT, str(other.getsockname()[1]))
        closed("could not open")
    world.sync()                                                     # the other program let go
    assert world.shown()["address"].endswith(os.environ[PORT])


def test_the_second_server_leaves_signals_and_the_callers_context_alone(monkeypatch):
    from agents.core import a2a_listener

    port, who, seen = _free_port(), contextvars.ContextVar("who", default="nobody"), []
    monkeypatch.setenv("JARVIS_A2A_ENABLED", "1")
    monkeypatch.setenv(PORT, str(port))
    monkeypatch.setenv(HOST, "")

    async def hub(_scope, _receive, send):
        seen.append(who.get())
        await a2a_listener._not_found(send)

    async def run():
        before = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
        who.set("the owner, who is adding a peer")
        async with a2a_listener.beside(hub, lambda: SimpleNamespace(has_usable_peer=lambda: False)) as listener:
            assert listener.bound == ("127.0.0.1", port)
            assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)) == before
            async with httpx.AsyncClient(trust_env=False) as peer:
                await peer.get(f"http://127.0.0.1:{port}{CARD}")
        assert a2a_listener._running is None and not _reached("127.0.0.1", port)

    assert threading.current_thread() is threading.main_thread()
    asyncio.run(run())
    assert seen == ["nobody"]


# ── what one peer sends never makes the hub forget another's request ─────────────────


def _sign_body(reg, peer, key, text):
    body = json.dumps({"task": text})
    return reg.receive_task(peer, body, _hmac(key, body))


def test_one_peer_cannot_make_the_hub_forget_anothers_request(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_A2A_ENABLED", "1")
    monkeypatch.setattr(a2a, "MAX_SEEN", 4)
    reg = A2ARegistry(path=str(tmp_path / "a2a.json"), identity_secret="idk")
    alice, mallory = reg.add_peer("alice")["secret"], reg.add_peer("mallory")["secret"]

    def replayed(registry, peer, key, text):
        with pytest.raises(A2ARefused) as refused:
            _sign_body(registry, peer, key, text)
        return refused.value.reason, refused.value.status

    assert _sign_body(reg, "alice", alice, "pay invoice 7")["accepted"]
    for i in range(4):                                               # decided at once: no cap stops her
        reg.decide(_sign_body(reg, "mallory", mallory, f"filler {i}")["id"], False)
    assert replayed(reg, "mallory", mallory, "one more") == ("timestamp_required", 403)
    assert len(reg._recent["mallory"]) == 4                          # refused before it spent the budget
    for i in range(6):                                               # the way out the refusal names
        body, stamp, nonce = json.dumps({"task": "stamped"}), str(int(time.time())), f"nonce-{i:04}"
        got = reg.receive_task("mallory", body, _hmac(mallory, f"{stamp}.{nonce}.{body}"), timestamp=stamp, nonce=nonce)
        reg.decide(got["id"], False)
    for registry in (reg, A2ARegistry(path=str(reg.path), identity_secret="idk")):     # and after a restart
        assert replayed(registry, "alice", alice, "pay invoice 7") == ("replayed", 409)
        assert replayed(registry, "mallory", mallory, "filler 0") == ("replayed", 409)
    assert _sign_body(reg, "alice", alice, "another task")["accepted"]   # alice has room of her own
    # A new shared secret starts over: nothing signed with the old one verifies any more.
    reg.remove_peer("mallory")
    fresh = reg.add_peer("mallory")["secret"]
    assert _sign_body(reg, "mallory", fresh, "filler 0")["accepted"]
    with pytest.raises(PermissionError):
        _sign_body(reg, "mallory", mallory, "filler 1")


def test_requests_remembered_before_the_update_stay_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_A2A_ENABLED", "1")
    path = tmp_path / "a2a.json"
    reg = A2ARegistry(path=str(path), identity_secret="idk")
    key = reg.add_peer("alice")["secret"]
    _sign_body(reg, "alice", key, "sent last week")
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored["seen"] = [row[:3] for row in stored["seen"]]              # as the previous version wrote it
    path.write_text(json.dumps(stored), encoding="utf-8")
    after = A2ARegistry(path=str(path), identity_secret="idk")
    assert _sign_body(after, "alice", key, "sent today")["accepted"]
    with pytest.raises(A2ARefused) as refused:
        _sign_body(after, "alice", key, "sent last week")
    assert refused.value.reason == "replayed"
