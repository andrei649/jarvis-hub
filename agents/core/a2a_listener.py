"""a2a_listener.py — who the A2A routes answer, and A2A's own port (H563).

A peer needs our Agent Card, the inbound task, the question what became of one and the word
that it is taken back, and a peer that this hub gave a task may tell the answer (H246). To let one in from the
network without this module, the owner had to bind the whole hub to the network, chat and
administration included. Two settings scope that:

* ``JARVIS_A2A_PORT`` gives A2A a listener of its own. :class:`PeerDoor` serves exactly
  :data:`PEER_ROUTES` there and answers a bare 404 to everything else. The hub's own port
  then answers 404 to those routes.
* ``JARVIS_A2A_HOST`` is the address A2A may answer on. It counts only together with a peer
  that could sign a request (:func:`scope`): the address alone, or a peer alone, leaves A2A to
  this computer. Without a port of its own the rule holds on the hub's port too
  (:func:`answers_on_the_hub`), so a hub that the owner put on the network for a phone does
  not thereby offer A2A to the network.

An address that is not an IP address counts as none. A port that is not a usable number
closes A2A: falling back to the hub's port would answer more than the owner asked for.

:class:`PeerDoor` hands an admitted request to the hub's own app, so the Host check, the
request limit, the audit and the task route are the same code on both ports. It passes on
only the headers in :data:`PEER_HEADERS`: a hub credential presented on this port is never
read, so the port cannot be used to try one. On this port a task must carry a timestamp and
a nonce (the route checks), so a captured request is worthless after a few minutes.

:class:`Listener` keeps the socket in step with the rule while the hub runs: the first
allowed peer opens the network address, suspending the last one closes it, and an address
that is not there yet (a VPN still starting) is tried again. A failure leaves A2A closed and
never stops the hub. The signature proves who sent a task and that nobody changed it. It does
not hide the text: a network address needs a VPN, or a TLS proxy in front.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import ipaddress
import logging
import os
import socket
from collections.abc import Callable
from typing import Any, NamedTuple

import uvicorn
from uvicorn.protocols.http.auto import AutoHTTPProtocol

from agents.core.a2a import A2ARegistry, a2a_enabled
from agents.core.env_config import env_int, env_str

logger = logging.getLogger("jarvis.a2a")

#: The whole surface of the A2A port: path -> the one method it answers.
PEER_ROUTES = {"/.well-known/agent-card": "GET", "/.well-known/agent-card.json": "GET",
               "/api/a2a/task": "POST", "/api/a2a/task/state": "POST", "/api/a2a/task/cancel": "POST",
               "/api/a2a/task/answer": "POST"}
#: What of a request reaches the hub's app from the A2A port. No cookie, no hub credential.
PEER_HEADERS = frozenset(name.encode() for name in (
    "host", "content-length", "content-type", "transfer-encoding", "accept", "user-agent",
    "x-a2a-peer", "x-signature-256", "x-a2a-timestamp", "x-a2a-nonce", "idempotency-key",
    "forwarded", "x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "x-real-ip",
))
#: Set on a request's scope by :class:`PeerDoor`; no client can set a scope key.
OWN_PORT_KEY = "nerva.a2a_own_port"
LOOPBACK = "127.0.0.1"
#: Connections the A2A port holds at a time, in all and from one address (one more is dropped),
#: and the seconds one may last: a stranger who opens many and sends nothing does not use up the
#: hub's sockets, and from one address does not keep the peers out.
MAX_CONNECTIONS = 64
MAX_PER_ADDRESS = 16
CONNECTION_SECONDS = 30.0
#: Seconds between two looks at the rule and the socket.
CHECK_SECONDS = 15.0


class Scope(NamedTuple):
    """Who may reach the A2A routes right now."""

    port: int | None   # A2A's own port; None: the hub's port; 0: closed, see ``why``
    host: str             # the address A2A may answer on
    network: bool         # whether ``host`` is reachable from another computer
    why: str              # a key of :data:`_NOTES`


_NOTES = {
    "off": "A2A is off (NERVA_A2A_ENABLED).",
    "port_unreadable": "NERVA_A2A_PORT is not a port number, so A2A answers nowhere.",
    "port_taken_by_hub": "NERVA_A2A_PORT is the hub's own port, so A2A answers nowhere. Choose another number.",
    "host_unreadable": "NERVA_A2A_HOST is not an IP address, so A2A answers only this computer.",
    "no_peer": "NERVA_A2A_HOST names a network address, but no peer is allowed yet, so A2A answers only "
               "this computer.",
    "loopback": "A2A answers only this computer.",
    "network": "The signature does not hide a task's text: use a VPN or a TLS proxy.",
}


def is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def own_port() -> int | None:
    """A2A's own port; None when it has none, 0 when the value is not a usable port."""
    raw = env_str("JARVIS_A2A_PORT").strip()
    if not raw:
        return None
    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 5 and 0 < int(raw) < 65536 else 0


def resolve_a2a_bind(host: str, usable_peer: bool) -> tuple[str, bool, str]:
    """``(address, reachable from the network, why)``: a network address needs both the
    setting and a peer that could sign a request."""
    named = host.strip()
    if not named or is_loopback(named):
        return (LOOPBACK if named in ("", "localhost") else named), False, "loopback"
    try:
        address = str(ipaddress.ip_address(named))
    except ValueError:
        return LOOPBACK, False, "host_unreadable"
    return (address, True, "network") if usable_peer else (LOOPBACK, False, "no_peer")


def scope(registry: Callable[[], A2ARegistry]) -> Scope:
    """The rule in effect, read from the settings and the peers as they are now."""
    port = own_port()
    if not a2a_enabled():
        return Scope(port and 0, LOOPBACK, False, "off")
    if port == 0:
        return Scope(0, LOOPBACK, False, "port_unreadable")
    if port is not None and port == env_int("JARVIS_PORT", 8080):
        return Scope(0, LOOPBACK, False, "port_taken_by_hub")
    return Scope(port, *resolve_a2a_bind(env_str("JARVIS_A2A_HOST"), registry().has_usable_peer()))


_refusal_said = False


def answers_on_the_hub(client: str, arrived_at: str, registry: Callable[[], A2ARegistry]) -> bool:
    """Whether the A2A routes on the hub's own port answer *client* (the address the hub's
    proxy rules settled on, ``""`` when unknown), whose request arrived at our address
    *arrived_at*. Never once A2A has a port of its own."""
    global _refusal_said
    rule = scope(registry)
    if rule.port is not None or rule.why == "off":
        return False
    if is_loopback(client):
        return True
    if rule.network and (ipaddress.ip_address(rule.host).is_unspecified or rule.host == arrived_at):
        return True
    if not _refusal_said:          # one line a run: a stranger may knock for days
        _refusal_said = True
        why = (f"NERVA_A2A_HOST is {rule.host}, and the request arrived at another address of the hub."
               if rule.network else _NOTES[rule.why])
        logger.warning("[SECURITY] a request to A2A from another computer was refused. %s To let your peers in, set "
                       "NERVA_A2A_HOST, and NERVA_A2A_PORT for a port of its own (docs/A2A_PEERS.md).", why)
    return False


class PeerDoor:
    """The app on A2A's own port: :data:`PEER_ROUTES` and nothing else of the hub."""

    def __init__(self, hub: Callable, registry: Callable[[], A2ARegistry]) -> None:
        self._hub = hub
        self._registry = registry

    async def __call__(self, scope_: dict, receive: Callable, send: Callable) -> None:
        if scope_["type"] == "websocket":
            await receive()
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope_["type"] != "http":
            return
        path = scope_["path"]
        if PEER_ROUTES.get(path) != scope_["method"] or not self._admits(scope_):
            await _not_found(send)
            return
        await self._hub({**scope_, OWN_PORT_KEY: True, "raw_path": path.encode("ascii"), "query_string": b"",
                         "headers": [pair for pair in scope_["headers"] if pair[0].lower() in PEER_HEADERS]},
                        receive, send)

    def _admits(self, scope_: dict) -> bool:
        """The rule once more for each request: a connection made before the last peer was
        suspended, or a socket that is about to move, opens nothing."""
        rule = scope(self._registry)
        client = (scope_.get("client") or ("",))[0]
        return bool(rule.port) and (rule.network or is_loopback(client))


async def _not_found(send: Callable) -> None:
    body = b'{"error":"not found"}'
    await send({"type": "http.response.start", "status": 404, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
        (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": body})


class _Connection(AutoHTTPProtocol):
    """uvicorn's HTTP connection, bounded in number and in time."""

    _timers: tuple = ()

    def connection_made(self, transport) -> None:
        super().connection_made(transport)
        address = self.client and self.client[0]
        from_there = sum(1 for other in self.connections if other.client and other.client[0] == address)
        if len(self.connections) > MAX_CONNECTIONS or from_there > MAX_PER_ADDRESS:
            self.connections.discard(self)     # now, so that a burst of refused ones takes no room
            transport.abort()
            return
        # A request under way at the deadline may still finish; then the connection goes.
        loop = asyncio.get_running_loop()
        self._timers = (loop.call_later(CONNECTION_SECONDS, self.shutdown),
                        loop.call_later(CONNECTION_SECONDS + 2, transport.abort))

    def connection_lost(self, exc) -> None:
        for timer in self._timers:
            timer.cancel()
        super().connection_lost(exc)


class _Server(uvicorn.Server):
    """A second server in the hub's process: the first one answers the signals."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


def _open_socket(host: str, port: int) -> socket.socket:
    """Bound and listening here, not by uvicorn: its answer to a taken port is to exit."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    where = socket.getaddrinfo(host, port, family, socket.SOCK_STREAM, flags=socket.AI_NUMERICHOST)[0][4]
    # The protocol is named: asyncio turns Nagle's delay off only for a socket that says TCP.
    sock = socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    try:
        if os.name == "posix":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        elif hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind(where)
        sock.listen(128)
        sock.setblocking(False)
    except BaseException:
        sock.close()
        raise
    return sock


class Listener:
    """Keeps A2A's own port open at the address :func:`scope` allows, and at no other."""

    def __init__(self, hub: Callable, registry: Callable[[], A2ARegistry]) -> None:
        self._door = PeerDoor(hub, registry)
        self._registry = registry
        self._lock = asyncio.Lock()
        self._server: _Server | None = None
        self._task: asyncio.Task | None = None
        self._bound: tuple[str, int] | None = None
        self._problem = ""
        self._said = ""

    @property
    def bound(self) -> tuple[str, int] | None:
        """The address and port that answer now, or None."""
        return self._bound if self._task is not None and not self._task.done() else None

    async def sync(self) -> None:
        """Bring the socket in step with the rule. Never raises for a port it cannot open."""
        async with self._lock:
            rule = scope(self._registry)
            wanted = (rule.host, rule.port) if rule.port else None
            if wanted != self.bound:
                await self._close()
                self._problem = ""
                if wanted is not None:
                    await self._open(*wanted)
            self._say(rule)

    async def _open(self, host: str, port: int) -> None:
        try:
            sock = _open_socket(host, port)
        except OSError as exc:
            self._problem = f"A2A could not open {_shown(host, port)} ({exc.strerror or type(exc).__name__})"
            return
        server = _Server(uvicorn.Config(
            self._door, lifespan="off", ws="none", proxy_headers=False, server_header=False, log_config=None,
            http=_Connection, timeout_graceful_shutdown=1))
        # A context of its own: this may run inside the owner's request that added a peer, and
        # what that request may do must not pass to the peers' requests.
        task = asyncio.create_task(server.serve(sockets=[sock]), name="a2a-listener", context=contextvars.Context())
        while not server.started and not task.done():
            await asyncio.sleep(0.01)
        if task.done():
            sock.close()
            failure = None if task.cancelled() else task.exception()
            self._problem = f"A2A could not serve {_shown(host, port)} ({type(failure).__name__})"
            return
        self._server, self._task, self._bound = server, task, (host, port)

    async def _close(self) -> None:
        server, task = self._server, self._task
        self._server = self._task = self._bound = None
        if server is None or task is None:
            return
        server.should_exit = True
        _done, late = await asyncio.wait({task}, timeout=5)
        if late:
            task.cancel()
            await asyncio.wait({task}, timeout=1)
        if not task.cancelled() and task.done() and task.exception() is not None:
            logger.warning("the A2A port closed with an error (%s)", type(task.exception()).__name__)

    def _say(self, rule: Scope) -> None:
        """Each new state is said once in the log."""
        if rule.port is None and not rule.network and rule.why in ("off", "loopback"):
            self._said = ""
            return
        note = self.status(rule)["note"]
        if note == self._said:
            return
        self._said = note
        level = logging.INFO if rule.why in ("off", "loopback") and not self._problem else logging.WARNING
        logger.log(level, "[SECURITY] %s", note)

    def status(self, rule: Scope | None = None) -> dict:
        """What the owner is shown: the address in effect and why it is that one."""
        rule = rule or scope(self._registry)
        return describe(rule, self.bound, self._problem)

    async def watch(self) -> None:
        while True:
            await asyncio.sleep(CHECK_SECONDS)
            try:
                await self.sync()
            except Exception:  # noqa: BLE001 - the next look tries again; the port stays as it is
                logger.exception("the A2A port could not be checked")

    async def close(self) -> None:
        async with self._lock:
            await self._close()


def _shown(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _where_on_the_hub(rule: Scope) -> str:
    """The address half of the note when A2A shares the hub's port."""
    if not rule.network:
        return ""
    if is_loopback(env_str("JARVIS_HOST", "127.0.0.1").strip() or LOOPBACK):
        return ". NERVA_HOST keeps that port on this computer, so other computers reach it only through a proxy"
    return " at every address of the hub" if ipaddress.ip_address(rule.host).is_unspecified else f" at {rule.host}"


def describe(rule: Scope, bound: tuple[str, int] | None = None, problem: str = "") -> dict:
    address = _shown(*bound) if bound else ""
    note = _NOTES[rule.why]
    if problem:
        note = f"{problem}, so it answers nowhere. Nerva tries again every {CHECK_SECONDS:g} seconds."
    elif address:
        note = f"Peers reach {address}, and nothing else of the hub answers there. {note}"
    elif rule.port is None and rule.why != "off":
        note = f"Peers use the hub's own port{_where_on_the_hub(rule)}. {note}"
    return {"enabled": rule.why != "off", "own_port": rule.port is not None, "address": address,
            "network": rule.network and (rule.port is None or bool(address)), "note": note}


#: The listener of the running hub, for the routes that change the peers.
_running: Listener | None = None


@contextlib.asynccontextmanager
async def beside(hub: Any, registry: Callable[[], A2ARegistry]):
    """Run A2A's own port for as long as the hub's lifespan body runs."""
    global _running
    listener = Listener(hub, registry)
    try:
        await listener.sync()
    except Exception:  # noqa: BLE001 - A2A stays closed; the hub starts
        logger.exception("the A2A port could not be opened")
    watcher = asyncio.create_task(listener.watch(), name="a2a-listener-watch")
    _running = listener
    try:
        yield listener
    finally:
        _running = None
        watcher.cancel()
        await asyncio.wait({watcher})
        await listener.close()


async def peers_changed() -> None:
    """Called after the owner adds, removes, suspends or allows a peer."""
    if _running is not None:
        await _running.sync()


def status(registry: Callable[[], A2ARegistry]) -> dict:
    return _running.status() if _running is not None else describe(scope(registry))
