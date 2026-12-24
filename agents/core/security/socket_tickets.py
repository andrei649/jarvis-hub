"""Single-use tickets that open a WebSocket (H159, H177).

A browser can put no header on an upgrade, only a list of protocol names, and proxies write that
list to their logs. So a page asks over HTTP, with its usual sign-in, for a ticket and offers it
as ``nerva-ticket.<ticket>`` beside the socket's own protocol. A ticket opens the one socket it
was issued for, once, within :data:`TICKET_SECONDS`, and stands for the header credential it was
asked with: the socket's guard judges that credential when the socket opens and again while it is
open. It does not hold the browser's session cookie: the upgrade brings its own, so a ticket from
a signed-in browser is no use to anyone else.

Tickets live in memory only, under their SHA-256 digests.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass

TICKET_PROTOCOL = "nerva-ticket."
TICKET_SECONDS = 30
MAX_TICKETS = 256
#: One caller's share, so a guest cannot take every place from the owner.
MAX_EACH = 16
#: What a ticket keeps from the request that asked for it. The profile the page showed goes along,
#: so a command that edits settings is checked as over HTTP.
CALLER_HEADERS = (b"x-admin-token", b"x-user-token", b"x-csrf-token", b"x-nerva-profile")
#: The form that carried the owner token itself, which the hub no longer takes.
_TOKEN_PROTOCOL = "nerva-admin."  # nosec B105 - a protocol prefix, not a value

_now = time.monotonic

Headers = tuple[tuple[bytes, bytes], ...]


@dataclass(frozen=True)
class Ticket:
    socket: str
    actor: str
    headers: Headers
    expires: float


_tickets: dict[bytes, Ticket] = {}
_lock = threading.Lock()


class Refused(ValueError):
    """An upgrade whose sign-in is not one; *reason* is the audit's word for why."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _digest(ticket: str) -> bytes:
    return hashlib.sha256(ticket.encode("utf-8", "replace")).digest()


def issue(socket: str, actor: str, headers: Iterable[tuple[bytes, bytes]]) -> str | None:
    """A ticket for *socket* that stands for *headers*, or None when too many wait."""
    ticket = secrets.token_hex(32)
    now = _now()
    kept = tuple((name, value) for name, value in headers if name in CALLER_HEADERS)
    with _lock:
        for key in [key for key, row in _tickets.items() if row.expires <= now]:
            del _tickets[key]
        own = [key for key, row in _tickets.items() if (row.socket, row.actor) == (socket, actor)]
        for key in own[:max(0, len(own) - MAX_EACH + 1)]:   # the oldest makes way for its own successor
            del _tickets[key]
        if len(_tickets) >= MAX_TICKETS:
            return None
        _tickets[_digest(ticket)] = Ticket(socket, actor, kept, now + TICKET_SECONDS)
    return ticket


def spend(ticket: str, socket: str) -> Ticket | None:
    """The ticket's row, removed whether or not it is one for *socket*."""
    with _lock:
        row = _tickets.pop(_digest(ticket), None)
    return row if row is not None and row.socket == socket and row.expires > _now() else None


def owner_headers(ws, socket: str, protocol: str) -> list[tuple[bytes, bytes]]:
    """The headers of an upgrade to an owner's *socket*, for its guard to judge: with the sign-in
    of the ticket it offers, or as they came when it offers none (a program's own header, the
    browser's session cookie, this machine). Raises :class:`Refused`."""
    offered = ws.scope.get("subprotocols") or []
    headers = list(ws.scope.get("headers") or [])
    if any(name.startswith(_TOKEN_PROTOCOL) for name in offered):
        raise Refused("malformed")
    tickets = [name[len(TICKET_PROTOCOL):] for name in offered if name.startswith(TICKET_PROTOCOL)]
    if not tickets:
        return headers
    if len(tickets) != 1 or protocol not in offered or ws.headers.get("x-admin-token"):
        raise Refused("malformed")
    row = spend(tickets[0], socket)
    if row is None:
        raise Refused("invalid")
    return [*((name, value) for name, value in headers
              if name not in CALLER_HEADERS and name != b"sec-websocket-protocol"), *row.headers]
