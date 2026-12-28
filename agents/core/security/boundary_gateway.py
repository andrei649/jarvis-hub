"""H493: the credential boundary for a local process the hub starts (an MCP server).

A sandboxed script has no network and asks the hub through its mailbox. A local process
has a network of its own, so it gets the other half of the same exchange: an address on
this machine, ``http://127.0.0.1:<port>``, in the variable the owner's binding names
(``base_env=``), and a token where the key would be. It sends its requests there as if it
were the service; :class:`~agents.core.security.credential_boundary.CredentialBoundary`
checks each one, puts the key in and sends it to the bound address.

The listener is up only while such a process runs. It answers nothing without a live
token, never proxies to an address the caller names, and refuses ``CONNECT``: there is no
interception of TLS and no certificate authority to protect.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import json
import logging
from contextlib import suppress

from .auth_audit import submit_auth_event
from .credential_boundary import (
    _TOKEN,
    MAX_REQUEST_BYTES,
    METHODS,
    BoundaryRefused,
    CredentialLease,
    _basic_plain,
)

logger = logging.getLogger("jarvis.security.boundary_gateway")

HOST = "127.0.0.1"
_HEAD_LIMIT = 64 * 1024
_READ_TIMEOUT = 15.0
_MAX_CONNECTIONS = 32


class BoundaryGateway:
    """One loopback listener for every local process that holds tokens."""

    def __init__(self) -> None:
        self._leases: list[CredentialLease] = []
        self._server: asyncio.Server | None = None
        self._lock = asyncio.Lock()
        self._open = 0
        self.port = 0

    @property
    def running(self) -> bool:
        return self._server is not None

    async def attach(self, lease: CredentialLease) -> str:
        """Serve *lease* and return the address its process sends to."""
        async with self._lock:
            if self._server is None:
                # In a context of its own: the requests it answers belong to the process, not
                # to the turn that happened to start it.
                self._server = await asyncio.get_running_loop().create_task(
                    asyncio.start_server(self._serve, HOST, 0, limit=_HEAD_LIMIT),
                    context=contextvars.Context())
                self.port = self._server.sockets[0].getsockname()[1]
            self._leases.append(lease)
            return f"http://{HOST}:{self.port}"

    async def detach(self, lease: CredentialLease) -> None:
        """End *lease*; the last one takes the listener down."""
        lease.close()
        async with self._lock:
            self._leases = [held for held in self._leases if held is not lease]
            if not self._leases and self._server is not None:
                server, self._server, self.port = self._server, None, 0
                server.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._open += 1
        try:
            if self._open > _MAX_CONNECTIONS:
                await _reply(writer, 503, {"error": "busy"})
                return
            try:
                await self._answer(reader, writer)
            except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
                await _reply(writer, 400, {"error": "invalid_request"})
        except (ConnectionError, OSError):
            logger.debug("a boundary connection ended early")
        finally:
            self._open -= 1
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), _READ_TIMEOUT)
        lines = head.decode("latin-1").split("\r\n")
        method, target, _version = lines[0].split(" ")
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if not line:
                continue
            name, colon, value = line.partition(":")
            if not colon or name in headers:
                raise ValueError("header")
            headers[name] = value.strip()
        lower = {name.lower(): value for name, value in headers.items()}
        # Only this machine's own address: a web page that rebinds a name to it is not it.
        if lower.get("host") != f"{HOST}:{self.port}" or "transfer-encoding" in lower:
            await _reply(writer, 400, {"error": "invalid_request"})
            return
        if method not in METHODS or not target.startswith("/") or target.startswith("//"):
            await _reply(writer, 405 if method not in METHODS else 400, {"error": "invalid_request"})
            return
        length = int(lower.get("content-length") or 0)
        if not 0 <= length <= MAX_REQUEST_BYTES:
            await _reply(writer, 413, {"error": "request_too_large"})
            return
        body = await asyncio.wait_for(reader.readexactly(length), _READ_TIMEOUT) if length else b""
        if not self._leases:
            _audit_refusal("token_not_live", writer)
            await _reply(writer, 403, {"error": "token_not_live"})
            return
        lease, origin, held = self._addressed(headers)
        answer = await lease.request({"method": method, "url": origin + target, "headers": headers,
                                      "body_b64": base64.b64encode(body).decode("ascii")})
        if not answer.get("ok"):
            if not held or answer.get("reason") == "token_not_live":
                _audit_refusal(answer.get("reason"), writer)
            await _reply(writer, 403, {"error": answer.get("reason", "refused")})
            return
        await _write(writer, answer["status"], answer["headers"],
                     base64.b64decode(answer["body_b64"]), head_only=method == "HEAD")

    def _addressed(self, headers: dict[str, str]) -> tuple[CredentialLease, str, bool]:
        """Whose request this is, the first address its token is bound to, and whether it
        carries such a token at all."""
        for value in headers.values():
            found = []
            with suppress(BoundaryRefused):         # malformed Basic text holds no token
                found = _TOKEN.findall(_basic_plain(value))
            for token in found:
                for lease in self._leases:
                    grant = lease.grant(token)
                    if grant is not None:
                        return lease, grant.binding.origins[0], True
        # No live token in it: no lease can answer, and the first one's refusal says why
        # (a real key, or nothing at all) and leaves the attempt in the ledger.
        lease = self._leases[0]
        return lease, lease.bindings()[0].origins[0], False


#: Refusals of a request without a live token that say nothing about the secret it brought.
_NOT_A_SECRET = frozenset({"invalid_url", "cleartext_refused", "header_refused", "invalid_request",
                           "request_too_large", "token_misplaced", "boundary_failed"})


def _audit_refusal(reason: object, writer: asyncio.StreamWriter) -> None:
    """H512: any program on this machine may try the address, so a request that brings a wrong
    secret, or none, has its row beside the refused sign-ins. The ledger has the address."""
    if reason in _NOT_A_SECRET:
        return
    peer = writer.get_extra_info("peername") or ("",)
    submit_auth_event("auth_failure", tier="service", surface="key_exchange", merge=True,
                      reason="missing" if reason == "token_required" else "invalid", client=peer[0])


async def _write(writer: asyncio.StreamWriter, status: int, headers: list, body: bytes, *,
                 head_only: bool = False) -> None:
    lines = [f"HTTP/1.1 {int(status)} -"]
    lines += [f"{name}: {value}" for name, value in headers
              if not any(ch in f"{name}{value}" for ch in "\r\n")]
    lines += [f"Content-Length: {len(body)}", "Connection: close", "", ""]
    writer.write("\r\n".join(lines).encode("latin-1", errors="replace") + (b"" if head_only else body))
    await writer.drain()


async def _reply(writer: asyncio.StreamWriter, status: int, payload: dict) -> None:
    await _write(writer, status, [["Content-Type", "application/json"]],
                 json.dumps(payload).encode("utf-8"))


__all__ = ["HOST", "BoundaryGateway"]
