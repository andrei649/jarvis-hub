"""http_transport.py — MCP *Streamable HTTP* client transport (DRA-25 remainder).

The outbound MCP client (``client.py``) spoke only stdio. This module adds the
spec'd remote transport — **Streamable HTTP** (MCP 2025-03-26+, the successor of
the deprecated HTTP+SSE pair) — as a small, injectable object that
``MCPServer`` drives exactly like its stdio pipe:

* every JSON-RPC message is a ``POST`` to the single MCP endpoint URL with
  ``Accept: application/json, text/event-stream``;
* the reply is either one JSON body or a ``text/event-stream`` whose events carry
  JSON-RPC messages — the message whose ``id`` matches ours ends the read;
* ``Mcp-Session-Id`` handed out on ``initialize`` is echoed on every later call
  and released with ``DELETE`` on close; a ``404`` on a session call drops it;
* the negotiated ``MCP-Protocol-Version`` is echoed after the handshake;
* a server that may ask something (H553) can do so outside a call too, on a stream of its own
  (:meth:`StreamableHttpTransport.listen`): one ``GET``, opened again after a break from the last
  event it gave a number to;
* a stateless server (2026-07-28, ``protocol.py``) has neither a handshake nor a session:
  the version, the method and its target are read off each request into headers.

Governance (MOONSHOT §5 — every cloud hop opt-in and auditable):

* the transport is **default-off**: ``MCPServer.connect`` refuses a
  ``streamable-http`` server with ``transport_disabled:JARVIS_MCP_HTTP_CLIENT``
  until the owner sets that flag; the tool-call contract in ``client.py`` denies
  the transport for the same reason, so a persisted config can never call out
  through a flag that is later unset;
* every byte leaves through ``agents.core.http_client.PluginHTTPClient`` — the
  same SSRF guard (resolve-then-pin, metadata hosts blocked, no cross-origin
  credential replay) and egress ledger every plugin uses. A loopback / RFC1918
  *literal* (or the reserved name ``localhost``) validates in ``lan`` mode so a
  self-hosted MCP server is reachable; any DNS name stays in ``public`` mode on
  purpose (a name that resolves somewhere private is the rebinding hole the
  guard exists to close);
* no new dependency: httpx is already a hard requirement of ``http_client``.

Nothing here authorizes anything — the ``mcp.tool_call`` contract and the
Action Kernel gates stay in ``client.py`` / the orchestrator.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import ssl
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import httpx

from agents.core.env_config import env_flag
from agents.core.http_client import (
    PluginEgressError,
    PluginHTTPClient,
    PluginTimeouts,
    _address_mode,
    _host_of,
)
from agents.core.mcp import protocol

logger = logging.getLogger("jarvis.mcp.http")

TRANSPORT_STDIO = "stdio"
TRANSPORT_STREAMABLE_HTTP = "streamable-http"
SUPPORTED_TRANSPORTS = (TRANSPORT_STDIO, TRANSPORT_STREAMABLE_HTTP)

#: Owner flag that arms the outbound Streamable HTTP client. Default OFF.
HTTP_CLIENT_FLAG = "JARVIS_MCP_HTTP_CLIENT"

#: Protocol version this client offers on ``initialize`` (the server may pick an
#: older one; we echo whatever it negotiated).
CLIENT_PROTOCOL_VERSION = protocol.HANDSHAKE_VERSIONS[-1]
SUPPORTED_PROTOCOL_VERSIONS = frozenset(protocol.HANDSHAKE_VERSIONS)
CLIENT_INFO = {"name": "nerva-hub", "version": "1.0"}


def negotiated_version(result: object) -> str | None:
    version = result.get("protocolVersion") if isinstance(result, dict) else None
    return version if isinstance(version, str) and version in SUPPORTED_PROTOCOL_VERSIONS else None

_TRANSPORT_ALIASES = {
    "stdio": TRANSPORT_STDIO,
    "streamable-http": TRANSPORT_STREAMABLE_HTTP,
    "streamable_http": TRANSPORT_STREAMABLE_HTTP,
    "streamablehttp": TRANSPORT_STREAMABLE_HTTP,
    "http": TRANSPORT_STREAMABLE_HTTP,
}

# Bounds on what one reply may cost us: an SSE stream is read event-by-event
# until the matching response arrives, but never past these caps.
MAX_SSE_EVENTS = 256
MAX_REPLY_BYTES = 4 * 1024 * 1024
#: H552 — the cap for content replies (``resources/read``, ``prompts/get``): a 50 MiB
#: resource as base64 plus its envelope. Asked for per request; every other reply keeps
#: :data:`MAX_REPLY_BYTES`.
MAX_CONTENT_REPLY_BYTES = 72 * 1024 * 1024
_ACCEPTED_STATUSES = frozenset({200, 202, 204})
#: The cap on the JSON-RPC error read from a refused (4xx) request.
_MAX_ERROR_BYTES = 64 * 1024
_SESSION_HEADER = "Mcp-Session-Id"
_VERSION_HEADER = "MCP-Protocol-Version"
# Headers the transport owns; a caller-supplied header of the same name is
# dropped so a config cannot desync the session/version handshake.
_RESERVED_HEADERS = frozenset({
    "accept", "content-type", "host", _SESSION_HEADER.lower(), _VERSION_HEADER.lower(),
    "mcp-method", "mcp-name",
})


def http_client_enabled() -> bool:
    """True only when the owner armed ``JARVIS_MCP_HTTP_CLIENT``."""
    return env_flag(HTTP_CLIENT_FLAG)


def normalize_transport(value: Any) -> str:
    """Canonical transport name for a config spelling (``"HTTP"`` → ``streamable-http``).

    Unknown spellings come back lower-cased and stripped so the caller can
    refuse them with the exact value it saw — they are never silently mapped
    onto a transport the client actually speaks.
    """
    key = str(value or TRANSPORT_STDIO).strip().lower()
    return _TRANSPORT_ALIASES.get(key, key)


def transport_allowed(transport: Any) -> bool:
    """Is *transport* both implemented and (for HTTP) armed by the owner flag?"""
    name = normalize_transport(transport)
    if name == TRANSPORT_STDIO:
        return True
    if name == TRANSPORT_STREAMABLE_HTTP:
        return http_client_enabled()
    return False


def validate_mcp_url(url: Any) -> str | None:
    """Return a refusal reason for *url*, or ``None`` when it is a usable endpoint."""
    raw = str(url or "").strip()
    if not raw:
        return "bad_url:empty"
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        return "bad_url:scheme"
    if not parsed.hostname:
        return "bad_url:host"
    if parsed.username or parsed.password:
        return "bad_url:credentials_in_url"
    if any(ch in raw for ch in "\r\n\x00 "):
        return "bad_url:control_chars"
    return None


class MCPTransportError(RuntimeError):
    """A transport-level refusal with a stable, machine-readable ``reason``."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def tls_context(ca_path: str | None = None, cert_chain: list[str] | None = None) -> ssl.SSLContext:
    """H547 — a verifying TLS context for one server: the default trust store, certifi,
    the owner's anchor (``JARVIS_CA_BUNDLE``), plus this server's CA bundle (a file or a
    directory) and its client certificate (``[cert]`` or ``[cert, key]``) for mTLS.

    Verification is never turned off here: the context starts from
    ``ssl.create_default_context()`` (hostname check on, ``CERT_REQUIRED``) and only adds.
    A missing or unreadable file raises :class:`MCPTransportError` ``tls_config`` with the
    kind of problem, never the file's content.
    """
    ctx = ssl.create_default_context()
    try:
        import certifi

        ctx.load_verify_locations(cafile=certifi.where())
    except Exception:  # pragma: no cover - certifi ships with httpx
        logger.debug("certifi anchors unavailable; system store only")
    from agents.core.tls_trust import _source

    _name, anchor = _source()
    if anchor and os.path.isfile(anchor):
        try:
            ctx.load_verify_locations(cafile=anchor)
        except (OSError, ssl.SSLError, ValueError):
            logger.warning("the owner's CA anchor could not be loaded for an MCP server")
    if ca_path:
        path = os.path.expanduser(ca_path)
        try:
            if os.path.isdir(path):
                ctx.load_verify_locations(capath=path)
            else:
                ctx.load_verify_locations(cafile=path)
        except FileNotFoundError as exc:
            raise MCPTransportError("tls_config", "ca_bundle_missing") from exc
        except (OSError, ssl.SSLError, ValueError) as exc:
            raise MCPTransportError("tls_config", "ca_bundle_unreadable") from exc
    if cert_chain:
        cert = os.path.expanduser(cert_chain[0])
        key = os.path.expanduser(cert_chain[1]) if len(cert_chain) > 1 else None
        # The private key must be the owner's alone: a key file the group or everyone can
        # read is refused (as ssh refuses one), not loaded with a warning.
        try:
            mode = os.stat(key or cert).st_mode
        except FileNotFoundError as exc:
            raise MCPTransportError("tls_config", "client_cert_missing") from exc
        except OSError as exc:
            raise MCPTransportError("tls_config", "client_cert_unreadable") from exc
        if os.name == "posix" and mode & 0o077:
            raise MCPTransportError("tls_config", "client_key_permissions")
        try:
            ctx.load_cert_chain(certfile=cert, keyfile=key, password=lambda: b"")
        except FileNotFoundError as exc:
            raise MCPTransportError("tls_config", "client_cert_missing") from exc
        except (OSError, ssl.SSLError, ValueError) as exc:
            raise MCPTransportError("tls_config", "client_cert_unreadable") from exc
    return ctx


#: ``last_failure`` after a 403: the endpoint knows who asks and says no. Asking again does not help.
DENIED = "http_status:403"


class MCPUnauthorized(MCPTransportError):
    """The endpoint answered 401. ``sent`` is the Authorization value that request carried
    (never logged): a refresh replaces that token only if it is still the stored one."""

    def __init__(self, sent: str = "") -> None:
        super().__init__("unauthorized")
        self.sent = sent


class _MCPHTTPClient(PluginHTTPClient):
    """PluginHTTPClient with the RESTRICTED-plugin address rule.

    There is no plugin manifest for an MCP endpoint, and the base class treats a
    manifest-less client as ``public`` — which rejects ``127.0.0.1``, i.e. every
    self-hosted MCP server. Reuse ``_address_mode``: a loopback / RFC1918
    literal (or ``localhost``) validates in ``lan`` mode, every DNS name stays
    ``public``. The resolve-then-pin guard itself is untouched.
    """

    def _manifest_mode(self, url: str) -> str:  # noqa: D401 - base-class hook
        return _address_mode(_host_of(url))


def _clean_headers(headers: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in dict(headers or {}).items():
        name = str(key).strip()
        if not name or name.lower() in _RESERVED_HEADERS:
            continue
        text = str(value)
        if any(ch in name for ch in "\r\n\x00") or any(ch in text for ch in "\r\n\x00"):
            raise MCPTransportError("bad_header", name)
        out[name] = text
    return out


def _authorization(headers: dict[str, str]) -> str:
    return next((value for name, value in headers.items() if name.lower() == "authorization"), "")


def parse_sse_events(text: str, *, max_events: int = MAX_SSE_EVENTS) -> list[Any]:
    """Decode the JSON ``data:`` payloads of a ``text/event-stream`` body.

    Multi-line ``data:`` fields are joined with ``\\n`` per the SSE spec; blank
    lines end an event; comment lines (``:``) and other fields are ignored.
    Non-JSON payloads are skipped rather than fatal.
    """
    events: list[Any] = []
    data_lines: list[str] = []

    def _flush() -> None:
        if not data_lines:
            return
        payload = "\n".join(data_lines)
        data_lines.clear()
        try:
            events.append(json.loads(payload))
        except json.JSONDecodeError:
            logger.debug("MCP SSE event skipped: not JSON")

    for raw in text.splitlines():
        if len(events) >= max_events:
            break
        line = raw.rstrip("\r")
        if not line:
            _flush()
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field == "data":
            data_lines.append(value)
    _flush()
    return events


#: H553 — requests a server may send inside one call's response stream before the rest are
#: refused at once (the stdio path's ``MAX_HOST_REQUESTS_PER_CALL``).
MAX_SERVER_REQUESTS_PER_CALL = 2
#: H553 — the requests that may wait for an answer at the same time when no call runs; one more is refused at once.
MAX_ASKED_AT_ONCE = 2
#: How long the server's own stream may be silent before it is opened anew, and the waits between two tries.
LISTEN_IDLE_SECONDS = 300.0
LISTEN_AGAIN_SECONDS = 1.0
LISTEN_AGAIN_MAX_SECONDS = 60.0
#: How long an answer that did not arrive is sent again, and after how many openings that
#: brought nothing the last event's number is no longer sent: the server may have forgotten it.
ANSWER_KEPT_SECONDS = 300.0
OPENED_IN_VAIN = 6
#: Answers to the ``GET`` that say the server has no stream of its own, answers that say only
#: "not now", and those a server behind a proxy that is starting gives.
_NO_STREAM = frozenset({405, 501})
_NOT_NOW = frozenset({401, 408, 409, 425, 429})
_AWAY = frozenset({502, 503, 504})
#: Review m3 — the most one call may wait in total on answers to the server's own requests
#: (approval cards, a model completion) before it is given up: past it the call times out
#: and the server's pending request is withdrawn.
MAX_PAUSED_SECONDS = 600.0


def _is_server_request(msg: Any) -> bool:
    """A JSON-RPC request *from* the server: a method and an id, no result or error."""
    return (isinstance(msg, dict) and isinstance(msg.get("method"), str)
            and msg.get("id") is not None and "result" not in msg and "error" not in msg)


class _Deadline:
    """A call's deadline that the time spent answering the server's own requests extends
    (the owner deciding an approval card does not count against the call)."""

    def __init__(self, seconds: float, *, max_paused: float | None = None) -> None:
        self._loop = asyncio.get_running_loop()
        self.at = self._loop.time() + float(seconds)
        self._paused_at: float | None = None
        #: Review m3 — a hard ceiling on the paused time of one call: the transport's lock
        #: is held while the owner decides, so no other call to this server runs then.
        self.max_paused = MAX_PAUSED_SECONDS if max_paused is None else float(max_paused)
        self._paused_total = 0.0

    def pause(self) -> None:
        if self._paused_at is None:
            self._paused_at = self._loop.time()

    def resume(self) -> None:
        if self._paused_at is not None:
            spent = max(0.0, self._loop.time() - self._paused_at)
            self.at += spent
            self._paused_total += spent
            self._paused_at = None

    def _paused_over(self) -> bool:
        if self._paused_at is None:
            return False
        return self._paused_total + (self._loop.time() - self._paused_at) > self.max_paused

    async def run(self, coro):
        task = asyncio.ensure_future(coro)
        try:
            while True:
                if self._paused_at is not None:
                    # Answering the server's request: the owner's (or the model's) time is
                    # not the call's — up to MAX_PAUSED_SECONDS in all for one call.
                    if self._paused_over():
                        raise TimeoutError
                    done, _pending = await asyncio.wait({task}, timeout=0.25)
                else:
                    remaining = self.at - self._loop.time()
                    if remaining <= 0:
                        raise TimeoutError
                    # In short slices, so a pause (or the paused ceiling) is seen promptly.
                    done, _pending = await asyncio.wait({task}, timeout=min(remaining, 0.25))
                if done:
                    return task.result()
        finally:
            if not task.done():
                task.cancel()
                # Bounded: a stream whose close hangs must not hold the caller past the
                # deadline it just ran out of; the cancelled task finishes on its own.
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.wait({task}, timeout=1.0)


def _match_response(messages: Any, req_id: int) -> dict | None:
    """First JSON-RPC message (of a dict, list, or nested list) whose id is *req_id*."""
    if isinstance(messages, dict):
        return messages if messages.get("id") == req_id else None
    if isinstance(messages, list):
        for item in messages:
            found = _match_response(item, req_id)
            if found is not None:
                return found
    return None


def whole_words(text: Any, limit: int = 1000) -> str:
    """*text* cut to *limit* at a space: half a key at the cut would escape the masking."""
    text = str(text or "")
    if len(text) <= limit:
        return text
    head, space, _ = text[:limit].rpartition(" ")
    return head if space else ""


def _failure_of(exc: BaseException) -> str:
    """A stable word for a request that got no usable reply: never the exception's text,
    which can hold the address with its query. The causes are walked because httpx wraps
    the socket's and OpenSSL's own errors."""
    text = str(exc)
    if isinstance(exc, PluginEgressError):
        return "dns_failed" if "DNS" in text else "egress_blocked"
    seen: BaseException | None = exc
    for _ in range(6):
        if seen is None:
            break
        if isinstance(seen, ssl.SSLCertVerificationError):
            return "tls_untrusted"
        if isinstance(seen, ssl.SSLError):
            return "tls_failed"
        seen = seen.__cause__ or seen.__context__
    if "CERTIFICATE_VERIFY_FAILED" in text:
        return "tls_untrusted"
    if "Circuit breaker open" in text:
        return "circuit_open"
    if isinstance(exc, (httpx.ConnectError, ConnectionError)):
        return "unreachable"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "timeout"
    return "connection_lost"


class StreamableHttpTransport:
    """One MCP endpoint over Streamable HTTP. Drive it with ``request``/``notify``.

    ``http_client`` / ``transport_factory`` / ``resolver`` are test seams: the
    default client is a guarded ``PluginHTTPClient`` (breaker ``mcp:<name>``);
    tests inject an ``httpx.MockTransport`` factory so no socket is opened.
    """

    def __init__(
        self,
        url: str,
        headers: dict | None = None,
        *,
        name: str = "mcp",
        timeout: float = 10.0,
        http_client: PluginHTTPClient | None = None,
        transport_factory: Callable | None = None,
        resolver: Callable | None = None,
        verify: ssl.SSLContext | None = None,
    ) -> None:
        reason = validate_mcp_url(url)
        if reason:
            raise MCPTransportError(reason, "streamable-http endpoint")
        self.url = str(url).strip()
        self.name = name
        self.timeout = float(timeout)
        self.headers = _clean_headers(headers)
        self.session_id: str | None = None
        self.protocol_version: str | None = None
        self.server_info: dict = {}
        self.initialized = False
        #: The last HTTP status the endpoint answered (G9: a 401 asks for sign-in).
        self.last_status: int | None = None
        #: Why the last request got no usable reply (:func:`_failure_of`), or None: what
        #: tells a wrong address from a peer that is down (``manage.explain``).
        self.last_failure: str | None = None
        #: The endpoint's own words when it refused ``initialize`` (untrusted text).
        self.refusal: str | None = None
        self._next_id = 0
        self._lock = asyncio.Lock()
        #: H553 — answers a request the server sends inside a response stream (sampling,
        #: elicitation, ping): ``async (message) -> {"result": …} | {"error": …}``. Set by
        #: ``MCPServer``; None → such a request is refused as unsupported.
        self.on_server_request: Callable | None = None
        #: H556 — told when a reply begins and of every line of a response stream.
        self.on_heard: Callable[[], None] | None = None
        #: Told of a notification on the server's own stream (:meth:`listen`), by its method.
        self.on_notification: Callable[[str], None] | None = None
        #: Told of a 401 outside a call, with the Authorization value that was refused and whether
        #: it may still be renewed for that alone; true when that was tried (:meth:`_listen`).
        self.on_unauthorized: Callable | None = None
        #: Asked before an answer is sent once more: the answer that may still go out.
        self.on_send_again: Callable[[dict, dict], dict] | None = None
        #: Whether the server's own stream is open now; None when the server has none.
        self.listening: bool | None = False
        self._listener: asyncio.Task | None = None
        self._asked: dict[Any, asyncio.Task] = {}        # the server's requests being answered, by their id
        self._withdrawn: set[Any] = set()                # those among them that the server took back
        self._last_event = ""
        self._retry_ms = 0
        self._client = http_client or _MCPHTTPClient(
            f"mcp:{name}",
            timeouts=PluginTimeouts(connect=5.0, read=self.timeout, total=self.timeout + 5.0),
            resolver=resolver,
            transport_factory=transport_factory,
            verify=verify,
        )

    # ── headers ──────────────────────────────────────────────────────────────

    def _request_headers(self, body: dict | None = None, extra: dict | None = None) -> dict[str, str]:
        params = (body or {}).get("params")
        stateless = protocol.request_version(params)
        if stateless is not None:
            return {**self.headers, **(extra or {}),
                    **protocol.request_headers(str(body.get("method") or ""), params),
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                    _VERSION_HEADER: stateless}
        headers = {
            **self.headers,
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if self.session_id:
            headers[_SESSION_HEADER] = self.session_id
        if self.protocol_version:
            headers[_VERSION_HEADER] = self.protocol_version
        return headers

    # ── JSON-RPC ─────────────────────────────────────────────────────────────

    async def initialize(self, capabilities: dict | None = None) -> dict:
        """The handshake alone: ``initialize`` + ``notifications/initialized``; returns the
        server result ({} on failure). *capabilities* is what the client declares (H553:
        sampling / elicitation only when the owner's settings and :attr:`on_server_request`
        can answer them)."""
        try:
            return (await self.negotiate(protocol.MODE_LEGACY, capabilities)).result
        except MCPTransportError as exc:
            if exc.reason == "handshake_failed":
                return {}
            raise

    async def negotiate(self, mode: str, capabilities: dict | None = None) -> protocol.Agreement:
        """Settle the protocol with the endpoint (:func:`protocol.negotiate`)."""
        self.initialized = False
        self.protocol_version = None
        self.refusal = None
        caps = dict(capabilities or {})
        failure: str | None = None

        def heard(reply: dict) -> dict:
            """D41: a denied request ends the negotiation; no other one is tried on it."""
            if self.last_failure != DENIED:
                return reply
            if isinstance(reply.get("error"), dict):
                self.refusal = whole_words(reply["error"].get("message"))
            raise MCPTransportError("access_denied")

        async def handshake(version: str) -> dict:
            nonlocal failure
            self.session_id = None                      # a refused handshake opened none
            reply = await self.request("initialize", {
                "protocolVersion": version, "capabilities": caps,
                "clientInfo": dict(CLIENT_INFO)})
            heard(reply)
            failure = self.last_failure
            if isinstance(reply.get("error"), dict):
                failure = failure or "refused_handshake"
                self.refusal = whole_words(reply["error"].get("message"))
            return reply

        async def discover(version: str) -> dict:
            self.session_id = None                      # a stateless server has no sessions
            return heard(await protocol.probe(self.request("server/discover", {
                "_meta": protocol.request_meta(version, CLIENT_INFO, caps)})))

        try:
            agreed = await protocol.negotiate(mode, handshake=handshake, discover=discover)
        except protocol.NegotiationError as exc:
            # What the handshake met, not what a discovery after it did. No shared version is
            # the whole reason: nothing lies under it.
            self.last_failure = failure if exc.reason == "handshake_failed" else None
            raise MCPTransportError(exc.reason) from None
        self.refusal = None
        self.protocol_version = agreed.version
        info = agreed.result.get("serverInfo")
        self.server_info = dict(info) if isinstance(info, dict) else (protocol.server_info(agreed) or {})
        self.initialized = True
        if agreed.era == protocol.ERA_HANDSHAKE:
            await self.notify("notifications/initialized")
        return agreed

    async def request(self, method: str, params: dict | None = None, *,
                      max_bytes: int | None = None, before_send: Callable[[], None] | None = None,
                      headers: dict | None = None, on_send: Callable[[], None] | None = None) -> dict:
        """Send one request; return the matching JSON-RPC response (``{}`` on any failure).
        *max_bytes* raises the reply cap for this request only (content reads); *headers* are
        the arguments a stateless server's tool asked to have repeated as headers. *on_send* is
        called when the request's body is about to leave: if it was not, the server never got
        the request."""
        async with self._lock:
            if before_send:
                before_send()
            self._next_id += 1
            req_id = self._next_id
            body = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
            deadline = _Deadline(self.timeout)
            self.last_failure = None
            try:
                reply = await deadline.run(self._post(body, req_id, max_bytes=max_bytes,
                                                      deadline=deadline, headers=headers,
                                                      on_send=on_send))
                if not reply and self.last_failure is None:
                    self.last_failure = "not_mcp"
                if self.initialized and protocol.agreement_in_doubt(self.last_status, reply.get("error")):
                    # Agree again before the next use if it ended. This request is not resent.
                    failure = self.last_failure
                    self.initialized = await self._still_agreed(params)
                    self.last_failure = failure
                return reply
            except MCPTransportError as exc:
                self.last_failure = exc.reason
                raise
            except PluginEgressError as exc:
                self.last_failure = _failure_of(exc)
                raise MCPTransportError("egress_blocked", str(exc)) from exc
            except TimeoutError:
                self.last_failure = "timeout"
                logger.warning("MCP HTTP request timed out (server=%s method=%s)", self.name, method)
                return {}
            except Exception as exc:  # network / decode — degrade like the stdio path
                self.last_failure = _failure_of(exc)
                logger.warning(
                    "MCP HTTP request failed (server=%s method=%s type=%s)",
                    self.name, method, type(exc).__name__,
                )
                return {}

    async def _still_agreed(self, params: dict | None) -> bool:
        """The endpoint refused a request in a way that can mean "not in this protocol": ask it
        something without an effect."""
        method, params = protocol.harmless(params)
        self._next_id += 1
        body = {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params}
        try:
            reply = await asyncio.wait_for(self._post(body, self._next_id),
                                           min(self.timeout, protocol.PROBE_SECONDS))
        except MCPUnauthorized:
            return True                                 # about sign-in, which the next use renews
        except Exception as exc:
            logger.debug("MCP HTTP %s did not answer %s (type=%s)", self.name, method, type(exc).__name__)
            return False
        return protocol.still_agreed(method, self.last_status, reply)

    async def notify(self, method: str, params: dict | None = None) -> None:
        """Send a notification (no id); the server answers 202 with no body."""
        body = {"jsonrpc": "2.0", "method": method}
        if params:
            body["params"] = params
        async with self._lock:
            try:
                await asyncio.wait_for(self._post(body, None), timeout=self.timeout)
            except MCPTransportError:
                raise
            except PluginEgressError as exc:
                raise MCPTransportError("egress_blocked", str(exc)) from exc
            except Exception as exc:
                logger.debug("MCP HTTP notification dropped (type=%s)", type(exc).__name__)

    async def _post(self, body: dict, req_id: int | None, *, max_bytes: int | None = None,
                    deadline: _Deadline | None = None, headers: dict | None = None,
                    on_send: Callable[[], None] | None = None) -> dict:
        """One POST. A 401 is raised here, after the response is closed: the endpoint did
        answer, so it must not count against the circuit breaker (five refused sign-ins
        would open it and read as an outage)."""
        reply = await self._exchange(body, req_id, max_bytes=max_bytes, deadline=deadline,
                                     headers=headers, on_send=on_send)
        if isinstance(reply, MCPUnauthorized):
            raise reply
        return reply

    async def _exchange(self, body: dict, req_id: int | None, *, max_bytes: int | None = None,
                        deadline: _Deadline | None = None, headers: dict | None = None,
                        on_send: Callable[[], None] | None = None) -> dict | MCPUnauthorized:
        payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
        sent = self._request_headers(body, headers)

        async def content():
            # Read only once there is a connection and the headers are on it.
            if on_send:
                on_send()
            yield payload

        stateless = protocol.request_version(body.get("params")) is not None
        async with self._client.stream(
            "POST", self.url, headers={**sent, "Content-Length": str(len(payload))}, content=content(),
        ) as response:
            self._heard()
            status = int(response.status_code)
            session = response.headers.get(_SESSION_HEADER.lower())
            if session and body.get("method") == "initialize":
                self.session_id = session.strip()
            if status == 404 and self.session_id:
                # Spec: the server forgot our session — start over next time.
                logger.warning("MCP HTTP session expired (server=%s)", self.name)
                self.session_id = None
                self.initialized = False
                self.protocol_version = None
                self.last_failure = "session_expired"
                return {}
            self.last_status = status
            if status == 401:
                # G9: the server wants (another) sign-in. Answered with the credential this
                # request carried, so a refresh replaces exactly the token that was refused.
                return MCPUnauthorized(_authorization(sent))
            if status not in _ACCEPTED_STATUSES:
                logger.warning("MCP HTTP %s returned status %s", self.name, status)
                self.last_failure = f"http_status:{status}"
                return await self._refusal(response, status, req_id)
            if req_id is None or status in (202, 204):
                return {}
            ctype = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
            if ctype == "text/event-stream":
                return await self._read_sse(response, req_id, max_bytes=max_bytes,
                                            deadline=deadline, answer=not stateless)
            raw = await self._read_capped(response, max_bytes=max_bytes)
            try:
                messages = json.loads(raw.decode("utf-8"))
            except (ValueError, RecursionError):
                logger.warning("MCP HTTP %s returned a non-JSON body", self.name)
                self.last_failure = "not_json"
                return {}
            return _match_response(messages, req_id) or {}

    def _heard(self) -> None:
        if self.on_heard is not None:
            self.on_heard()

    async def _refusal(self, response, status: int, req_id: int | None) -> dict:
        """The JSON-RPC error in a 4xx answer, so the caller learns why; ``{}`` without one.
        A server that refuses the whole request may not have read its id: such an answer has
        none, or a text of its own. The number of another request is not ours.
        A 5xx says nothing about whether the server acted, and stays ``{}``."""
        ctype = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
        if req_id is None or not 400 <= status < 500 or ctype != "application/json":
            return {}
        try:
            message = json.loads((await self._read_capped(response, max_bytes=_MAX_ERROR_BYTES)).decode("utf-8"))
        except (MCPTransportError, ValueError, RecursionError):
            return {}
        if not isinstance(message, dict) or not isinstance(message.get("error"), dict) \
                or (isinstance(message.get("id"), int) and message["id"] != req_id):
            return {}
        return {"error": message["error"]}

    @staticmethod
    async def _read_capped(response, *, max_bytes: int | None = None) -> bytes:
        cap = int(max_bytes or MAX_REPLY_BYTES)
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > cap:
                raise MCPTransportError("reply_too_large", f">{cap} bytes")
            chunks.append(chunk)
        return b"".join(chunks)

    async def _answer(self, message: dict, served: int, deadline: _Deadline | None) -> None:
        """H553 — answer one request the server sent inside our response stream, by POSTing
        the JSON-RPC response to the endpoint. The time the owner (or the model) takes is
        added to the call's deadline; at most :data:`MAX_SERVER_REQUESTS_PER_CALL` are served
        per call, later ones are refused at once."""
        if deadline is not None:
            deadline.pause()
        out = await self._outcome(message, served)
        if deadline is not None:
            deadline.resume()
        await self.post_answer(message, out)

    async def _outcome(self, message: dict, served: int) -> dict:
        """What the owner's host says to a request of the server, or why it is not asked."""
        method = str(message.get("method") or "")
        if not self.initialized and method != "ping":
            return {"error": {"code": -32000, "message": "MCP handshake incomplete"}}
        if self.on_server_request is None:
            return {"error": {"code": -32601, "message": "method not supported by this client"}}
        if served > MAX_SERVER_REQUESTS_PER_CALL and method != "ping":
            return {"error": {"code": -32001, "message": "too many requests in one call"}}
        try:
            return await self.on_server_request(message)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("MCP HTTP %s: answering %s failed", self.name, method[:60], exc_info=True)
            return {"error": {"code": -32603, "message": "internal error"}}

    async def post_answer(self, message: dict, out: dict) -> tuple[int, str]:
        """POST the JSON-RPC answer *out* to the server's request *message* (also used for
        an answer the owner gave just before the call was cancelled, review m6). What the
        server said to it, and the Authorization value it was sent with."""
        method = str(message.get("method") or "")
        if message.get("id") in self._withdrawn:
            return 202, ""                                      # the server wants no answer any more
        error = out.get("error") if isinstance(out, dict) else None
        reply = {"jsonrpc": "2.0", "id": message.get("id"),
                 **({"result": out["result"]} if isinstance(out, dict) and "result" in out else
                    {"error": error or {"code": -32603, "message": "internal error"}})}
        payload = json.dumps(reply, separators=(",", ":")).encode("utf-8")
        headers = self._request_headers()
        try:
            async with self._client.stream("POST", self.url, headers=headers, content=payload) as response:
                status = int(response.status_code)
                if status not in _ACCEPTED_STATUSES:
                    logger.warning("MCP HTTP %s refused our answer to %s (status %s)",
                                   self.name, method[:60], status)
                return status, _authorization(headers)
        except PluginEgressError as exc:
            raise MCPTransportError("egress_blocked", str(exc)) from exc

    async def _read_sse(self, response, req_id: int, *, max_bytes: int | None = None,
                        deadline: _Deadline | None = None, answer: bool = True) -> dict:
        """Consume an SSE stream until the response with our id arrives (or caps hit).
        A request the server sends on the stream (H553) is answered on the way, except by a
        stateless server (*answer* False): it may not send one, and it is skipped."""
        cap = int(max_bytes or MAX_REPLY_BYTES)
        data_lines: list[str] = []
        events = 0
        size = 0
        served = 0
        async for raw_line in response.aiter_lines():
            size += len(raw_line)
            if size > cap:
                raise MCPTransportError("reply_too_large", f">{cap} bytes")
            self._heard()                       # a keepalive comment too (H556)
            line = raw_line.rstrip("\r\n")
            if line:
                if line.startswith(":"):
                    continue
                field, _, value = line.partition(":")
                if value.startswith(" "):
                    value = value[1:]
                if field == "data":
                    data_lines.append(value)
                continue
            if not data_lines:
                continue
            events += 1
            payload = "\n".join(data_lines)
            data_lines.clear()
            try:
                message = json.loads(payload)
            except (ValueError, RecursionError):        # a number too long, or nested too deep
                continue
            if _is_server_request(message):
                if answer:
                    served += 1
                    await self._answer(message, served, deadline)
                if events >= MAX_SSE_EVENTS:
                    break
                continue
            found = _match_response(message, req_id)
            if found is not None:
                return found
            if events >= MAX_SSE_EVENTS:
                break
        # Stream ended without a terminating blank line — flush the tail.
        if data_lines:
            try:
                found = _match_response(json.loads("\n".join(data_lines)), req_id)
            except (ValueError, RecursionError):
                found = None
            if found is not None:
                return found
        return {}

    # ── the server's own stream (H553) ───────────────────────────────────────

    def listen(self) -> None:
        """Open the stream on which the server may ask something while no call runs, and keep it
        open until :meth:`close`. What arrives there belongs to no turn, so it is handled in a
        context of its own: nobody's conversation, surface or time limit."""
        if self._listener is None or self._listener.done():
            self._last_event, self._retry_ms = "", 0
            self._listener = contextvars.Context().run(
                asyncio.get_running_loop().create_task, self._listen(), name=f"mcp-stream-{self.name}")

    async def _listen(self) -> None:
        """Keep the stream open while the connection is agreed. A server that never opened it and
        says that it has none is left alone; after it was open once, only a plain "no such method"
        ends it. What went wrong once must not leave a server that looks connected and cannot ask."""
        wait, had, in_vain, renew, warned = LISTEN_AGAIN_SECONDS, False, 0, True, False
        while self.initialized:
            began, heard, status, sent, numbered = time.monotonic(), False, 0, "", bool(self._last_event)
            try:
                heard, status, sent = await self._open_stream()
            except PluginEgressError as exc:                    # no DNS, or stopped by the owner: both can end
                logger.log(logging.DEBUG if warned else logging.WARNING,
                           "MCP HTTP %s: its stream may not be opened: %s", self.name, exc)
                warned = True
            except (httpx.HTTPError, OSError, TimeoutError, RuntimeError) as exc:     # RuntimeError: the circuit breaker
                logger.debug("MCP HTTP %s: its stream was not opened (type=%s)", self.name, type(exc).__name__)
            except Exception as exc:
                logger.warning("MCP HTTP %s: its stream failed (type=%s)", self.name, type(exc).__name__)
            lived = time.monotonic() - began
            if self.listening:
                self.listening, had, renew, warned = False, True, True, False
            elif status == 401:
                renew = not await self._refused(sent, renew) and renew
            elif had and protocol.agreement_in_doubt(status, None):
                async with self._lock:                          # replaced by a server that knows nothing of us?
                    failure = self.last_failure
                    if not await self._still_agreed(None):
                        self.initialized = False
                    self.last_failure = failure
            if not self.initialized:
                return
            if status in _NO_STREAM or (status and not had and status < 500 and status not in _NOT_NOW):
                self.listening = None
                return
            in_vain = in_vain + 1 if numbered and status and status not in _NOT_NOW | _AWAY and not heard \
                and lived < 5 else 0
            if in_vain >= OPENED_IN_VAIN:
                self._last_event, in_vain = "", 0
            if heard or lived > LISTEN_AGAIN_MAX_SECONDS:
                wait = LISTEN_AGAIN_SECONDS
            else:
                wait = min(wait * 2, LISTEN_AGAIN_MAX_SECONDS)
            await asyncio.sleep(max(wait, min(self._retry_ms / 1000, LISTEN_AGAIN_MAX_SECONDS)))

    async def _refused(self, sent: str, renew: bool) -> bool:
        """:attr:`on_unauthorized`, whose failure must not end the stream for good."""
        try:
            return self.on_unauthorized is not None and bool(await self.on_unauthorized(sent, renew))
        except Exception as exc:
            logger.warning("MCP HTTP %s: its sign-in was not renewed (type=%s)", self.name, type(exc).__name__)
            return False

    async def _open_stream(self) -> tuple[bool, int, str]:
        """One ``GET``, read until it ends: whether the server sent something on it, the status, and
        the Authorization value it was asked with. ``listening`` is set if it was a stream."""
        headers = {name: value for name, value in self._request_headers().items() if name != "Content-Type"}
        headers["Accept"] = "text/event-stream"
        sent = _authorization(headers)
        if self._last_event:
            headers["Last-Event-ID"] = self._last_event
        async with self._client.stream(
            "GET", self.url, headers=headers,
            timeout=httpx.Timeout(self.timeout, connect=5.0, read=LISTEN_IDLE_SECONDS),
        ) as response:
            status = int(response.status_code)
            if status == 404 and self.session_id:
                logger.warning("MCP HTTP session expired (server=%s)", self.name)
                self.session_id, self.initialized = None, False
                return False, status, sent
            ctype = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
            if status != 200 or ctype != "text/event-stream":
                return False, status, sent
            self.listening = True
            try:
                return await self._read_stream(response), status, sent
            except httpx.HTTPError as exc:             # it broke off: no fault of the endpoint, so not for its breaker
                logger.debug("MCP HTTP %s: its stream ended (type=%s)", self.name, type(exc).__name__)
                return True, status, sent

    async def _read_stream(self, response) -> bool:
        data: list[str] = []
        size, heard, number = 0, False, self._last_event
        async for raw_line in response.aiter_lines():
            line = raw_line.rstrip("\r\n")
            size += len(line)
            if size > MAX_REPLY_BYTES:
                logger.warning("MCP HTTP %s: a message on its stream is too large", self.name)
                self._last_event = number                       # not to be sent the same one again
                return False
            if line:
                name, _, value = line.partition(":")
                value = value.removeprefix(" ")
                if name == "data":
                    data.append(value)
                elif name == "id" and len(value) <= 1024 and value.isascii() and value.isprintable() \
                        and value == value.strip():             # else no header can carry it
                    number = value
                elif name == "retry" and value.isascii() and value.isdigit():
                    self._retry_ms = int(value[:9])
                continue
            size = 0
            self._last_event = number                           # only of a whole event: half of one is sent again
            if data:
                heard = True
                with contextlib.suppress(ValueError, RecursionError):
                    self._received(json.loads("\n".join(data)))
                data.clear()
        return heard

    def _received(self, message: Any) -> None:
        if _is_server_request(message):
            number = message.get("id")
            if not isinstance(number, (int, str)):
                return                                          # no id of the protocol, so nothing to answer to
            if number in self._asked:
                return                                          # sent again after a break: it is being answered
            self._withdrawn.discard(number)
            task = asyncio.get_running_loop().create_task(self._answer_asked(message, len(self._asked)))
            self._asked[number] = task
            task.add_done_callback(lambda _task: self._asked.pop(number, None))
        elif isinstance(message, dict) and isinstance(message.get("method"), str) and "id" not in message:
            params = message.get("params")
            if message["method"] == "notifications/cancelled" and isinstance(params, dict):
                number = params.get("requestId")
                if isinstance(number, (int, str)) and (task := self._asked.get(number)) is not None:
                    if len(self._withdrawn) >= 64:              # kept for a late answer only
                        self._withdrawn.clear()
                    self._withdrawn.add(number)
                    task.cancel()
            elif self.on_notification is not None:
                self.on_notification(message["method"])

    async def _answer_asked(self, message: dict, waiting: int) -> None:
        """Answer a request that came outside any call. At most :data:`MAX_ASKED_AT_ONCE` are open; the wait
        for the owner has the limits of the request itself (``host_requests``). Only an answer to one of those
        is sent again: a server that takes no answer must not make the rest, which have no limit, pile up."""
        served = MAX_SERVER_REQUESTS_PER_CALL + 1 if waiting >= MAX_ASKED_AT_ONCE else 1
        out = await self._outcome(message, served)
        wait, until = LISTEN_AGAIN_SECONDS, time.monotonic() + ANSWER_KEPT_SECONDS
        kept = served == 1 and message.get("method") != "ping"
        while not await self._delivered(message, out):
            if not kept or not self.initialized or time.monotonic() + wait > until:
                logger.warning("MCP HTTP %s: an answer did not reach it", self.name)
                return
            await asyncio.sleep(wait)
            wait = min(wait * 2, LISTEN_AGAIN_MAX_SECONDS)
            if self.on_send_again is not None:
                out = self.on_send_again(message, out)

    async def _delivered(self, message: dict, out: dict) -> bool:
        """Send an answer. False: it is worth sending again. A server that had it already knows
        its request as answered and ignores the second."""
        try:
            status, sent = await self.post_answer(message, out)
        except (httpx.HTTPError, OSError, TimeoutError, RuntimeError) as exc:
            logger.debug("MCP HTTP %s: an answer was not sent (type=%s)", self.name, type(exc).__name__)
            return False
        if status == 401:
            await self._refused(sent, False)
        return status not in (401, 408, 425, 429) and status < 500

    async def _stop_listening(self) -> None:
        tasks = [task for task in (self._listener, *self._asked.values()) if task not in (None, asyncio.current_task())]
        self._listener, self.listening = None, False
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ── lifecycle ────────────────────────────────────────────────────────────

    async def close(self) -> None:
        """Release the server session (``DELETE``), then the pooled connections."""
        await self._stop_listening()
        try:
            if self.session_id:
                headers = {**self.headers, _SESSION_HEADER: self.session_id}
                if self.protocol_version:
                    headers[_VERSION_HEADER] = self.protocol_version
                resp = await self._client.delete(self.url, headers=headers)
                await resp.aclose()
        except Exception as exc:  # best effort — a 405 is spec-legal
            logger.debug("MCP HTTP session release skipped (type=%s)", type(exc).__name__)
        finally:
            self.session_id = None
            self.initialized = False
            self.protocol_version = None
            try:
                await self._client.close()
            except Exception as exc:  # pragma: no cover - teardown must not raise
                logger.debug("MCP HTTP client close failed (type=%s)", type(exc).__name__)

    def status(self) -> dict:
        return {
            "transport": TRANSPORT_STREAMABLE_HTTP,
            "url": self.url,
            "initialized": self.initialized,
            "session": bool(self.session_id),
            "protocol_version": self.protocol_version,
            "listening": self.listening,
            "server_info": dict(self.server_info),
            "header_names": sorted(self.headers),
        }
