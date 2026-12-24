"""program_door.py: the declared way out for the programs the hub starts, the browser among them (H281).

A command, a local MCP server, a hook or a language server finds a proxy in the usual variables, and whoever can
start a program can print them. So no program gets the address of the owner's proxy, which can hold a password. It
gets an address of this computer, with a password of its own that is made up anew when the hub starts. Behind that
door the hub does the asking: straight for what is at home, else through the proxy, with the sign-in the owner gave.

The door is open only while a proxy is declared. It refuses nothing by itself: a program the owner restricts is
held (``child_network.py``), and its gate goes on through :func:`connect` like the door does. The browser's pass is
for the hosts of its own run.

A program also gets the owner's certificates (``NERVA_CA_BUNDLE``), added to the public ones: those that a proxy
which opens the encrypted traffic signs with would otherwise make every ``git``, ``pip`` and ``curl`` fail.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from agents.core import outbound, tls_trust
from agents.core.env_config import process_env

from . import child_network as gate

logger = logging.getLogger("jarvis.security.program_door")

USER = "nerva"
_VARIABLES = ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")
_AT_HOME = "localhost,127.0.0.1,::1"
#: What reads a file of certificates in place of its own, and what reads one beside its own.
_WHOLE = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "PIP_CERT", "GIT_SSL_CAINFO")
_BESIDE = "NODE_EXTRA_CA_CERTS"
_MAX_PASSES = 256


class ProxyRefused(OSError):
    """The owner's proxy did not open the connection. The text names no address."""


# ── onward ───────────────────────────────────────────────────────────────────


async def connect(method: str, host: str, port: int, first: bytes, addresses: list[str] | None = None):
    """The connection behind a program's request, ``(reader, writer, what goes ahead)``, or None when the host does
    not answer. *addresses* are checked ones for a straight connection. :class:`ProxyRefused` says why the proxy
    did not."""
    scheme = "https" if method == "CONNECT" else "http"
    try:
        address = await asyncio.to_thread(outbound.policy().way, host, port, scheme=scheme)
    except outbound.InvalidProxy as exc:
        raise ProxyRefused(f"the declared proxy cannot be used: {exc}") from None
    if not address:
        upstream = await gate._dial([host] if addresses is None else addresses, port)
        return (*upstream, first) if upstream else None
    parts, sign_in = urlsplit(address), outbound.basic(address)
    secure = {"ssl": tls_trust.trust_context(), "server_hostname": parts.hostname} if parts.scheme == "https" else {}
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(parts.hostname, parts.port, limit=gate._HEAD_LIMIT, **secure), gate._DIAL_TIMEOUT)
    except (OSError, TimeoutError):
        raise ProxyRefused("the declared proxy does not answer") from None
    header = f"Proxy-Authorization: {sign_in}\r\n" if sign_in else ""
    if method != "CONNECT":
        line, _, rest = first.partition(b"\r\n")
        verb, path, version = line.split(b" ")
        shown = f"[{host}]" if ":" in host else host
        authority = shown if port == 80 else f"{shown}:{port}"
        return reader, writer, b" ".join((verb, f"http://{authority}".encode("latin-1") + path, version)) + (
            f"\r\n{header}".encode("latin-1")) + rest
    try:
        authority = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        writer.write(f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n{header}\r\n".encode("latin-1"))
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), gate._HEAD_TIMEOUT)
        status = head.split(b" ", 2)[1].decode("ascii")
        if status[:1] != "2" or len(status) != 3:
            raise ProxyRefused("the declared proxy asks for a sign-in, or refused the one it was given (407)"
                               if status == "407" else f"the declared proxy refused {host} ({status[:3]})")
        return reader, writer, first
    except BaseException as exc:
        writer.close()
        if isinstance(exc, (asyncio.CancelledError, ProxyRefused)):
            raise
        raise ProxyRefused("the declared proxy gave no answer that can be read") from None


# ── the door ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True, repr=False)
class _Pass:
    label: str
    pins: tuple[tuple[str, str], ...] | None = None        # the only hosts, each with its checked address; None: any


class _Door:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server: asyncio.Server | None = None
        self._port = 0
        self._passes: dict[str, _Pass] = {}

    def let_in(self, label: str, pins: Mapping[str, str] | None = None) -> tuple[int, str]:
        """The door's port, and a password for *label*: always the same one, except with *pins*."""
        wanted = _Pass(label, None if pins is None else tuple(sorted(pins.items())))
        with self._lock:
            if self._server is None:
                self._server = asyncio.run_coroutine_threadsafe(
                    asyncio.start_server(self._serve, "127.0.0.1", 0, limit=gate._HEAD_LIMIT),
                    gate._gate_loop()).result(gate._START_TIMEOUT)
                self._port = self._server.sockets[0].getsockname()[1]
            password = next((key for key, held in self._passes.items() if pins is None and held == wanted), "")
            if not password:
                password = secrets.token_urlsafe(18)
                self._passes[password] = wanted
                while len(self._passes) > _MAX_PASSES:
                    self._passes.pop(next(iter(self._passes)))
            return self._port, password

    def forget(self, password: str) -> None:
        with self._lock:
            self._passes.pop(password, None)

    def _held(self, head: bytes) -> _Pass | None:
        for line in head.split(b"\r\n")[1:]:
            name, _, value = line.partition(b":")
            if name.strip().lower() == b"proxy-authorization":
                kind, _, text = value.strip().partition(b" ")
                with contextlib.suppress(ValueError):
                    user, _, password = base64.b64decode(text.strip(), validate=True).decode("utf-8").partition(":")
                    if kind.lower() == b"basic" and user == USER:
                        return next((held for key, held in self._passes.items()
                                     if secrets.compare_digest(key.encode(), password.encode())), None)
        return None

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async with gate._closing(writer):
            try:
                await self._answer(reader, writer)
            except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                logger.debug("a program's connection through the door ended early")

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), gate._HEAD_TIMEOUT)
        held = self._held(head)
        if held is None:
            writer.write(b'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="nerva"\r\n'
                         b"Content-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return
        try:
            method, host, port, first = gate._parse_head(head)
        except ValueError:
            await gate._reply(writer, 400, "invalid_request", "This address takes proxy requests only.")
            return
        pins = None if held.pins is None else dict(held.pins)
        if pins is not None and host not in pins:
            _record(held.label, method, host, port, "host_not_in_this_run")
            await gate._reply(writer, 403, "host_not_in_this_run", f"{host} is not a host of this run.")
            return
        try:
            upstream = await connect(method, host, port, first, None if pins is None else [pins[host]])
        except ProxyRefused as exc:
            _record(held.label, method, host, port, "proxy_refused")
            await gate._reply(writer, 502, "proxy_refused", f"No connection to {host}: {exc}.")
            return
        if upstream is None:
            await gate._reply(writer, 502, "unreachable", f"No connection to {host}:{port}.")
            return
        _record(held.label, method, host, port)
        up_reader, up_writer, first = upstream
        async with gate._closing(up_writer):
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
            await gate._splice(reader, up_writer, up_reader, writer, first=first)


def _record(label: str, method: str, host: str, port: int, reason: str = "") -> None:
    from agents.core.http_client import _record_egress

    shown = f"[{host}]" if ":" in host else host
    _record_egress(gate.LEDGER_PREFIX + label, host[:253], method, allowed=not reason, reason=reason,
                   local=outbound.at_home(host), url=f"{'https' if method == 'CONNECT' else 'http'}://{shown}:{port}")


DOOR = _Door()


# ── what a program is given ──────────────────────────────────────────────────


def certificates(env: Mapping[str, str]) -> dict[str, str]:
    """*env* with the owner's certificates, where there are any."""
    given, bundle = dict(env), tls_trust.program_bundle()
    if bundle is not None:
        given.update(dict.fromkeys(_WHOLE, str(bundle)))
        given[_BESIDE] = str(tls_trust.owners_file())
    return given


def environment(env: Mapping[str, str] | None, label: str) -> dict[str, str] | None:
    """*env* (None: the hub's own, inherited) with the way out and the certificates that program *label* is to
    use. An inherited one stays inherited when neither is declared."""
    declared = outbound.policy().declared
    if not declared and tls_trust.owners_file() is None:
        return None if env is None else dict(env)
    given = certificates(process_env if env is None else env)
    if declared:
        # Also when the declared address cannot be used: the door then says so, and nothing goes round it.
        port, password = DOOR.let_in(label)
        for name in ("all_proxy", "ALL_PROXY", outbound.PROXY_ENV, outbound.SHOWN):
            given.pop(name, None)
        for name in _VARIABLES:
            given[name] = f"http://{USER}:{password}@127.0.0.1:{port}"
        given["no_proxy"] = given["NO_PROXY"] = _AT_HOME
        given["NODE_USE_ENV_PROXY"] = "1"       # Node's own fetch reads the variables only when asked
    return given


def browser_way(pins: Mapping[str, str]) -> tuple[dict[str, str], str] | None:
    """Playwright's ``proxy`` option for a run that may reach the hosts of *pins* (host: checked address), and the
    pass to :meth:`_Door.forget` when it is over. None while no proxy is declared, or for a run that stays at home."""
    if not outbound.policy().declared or all(outbound.at_home(host) for host in pins):
        return None
    port, password = DOOR.let_in("browser", pins)
    return {"server": f"http://127.0.0.1:{port}", "username": USER, "password": password}, password


__all__ = ["DOOR", "ProxyRefused", "browser_way", "certificates", "connect", "environment"]
