"""One-use tickets for a download the browser saves itself (H162).

A page that signs its requests with a header cannot put that header on a download the
browser performs. It asks for a ticket with the header instead and submits the ticket in a
form body: never in an address, so no history, access log or ``Referer`` keeps it.

A ticket is 32 random bytes, opens the one file name it was issued for, once, within
:data:`TTL_SECONDS`, and carries the sign-in it was issued to so the route can refuse it when
that sign-in has ended. Tickets live in memory only, as SHA-256 digests: a restart ends them
all, and nothing readable here can be redeemed. At most :data:`MAX_WAITING` wait at a time;
the oldest makes room for a new one.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
from dataclasses import dataclass

TTL_SECONDS = 60
MAX_WAITING = 16
#: What ``secrets.token_urlsafe(32)`` produces.
_TICKET_RE = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)


@dataclass(frozen=True)
class Ticket:
    name: str        #: the file it opens
    holder: tuple    #: the sign-in it was issued to, as the route describes it
    expires_at: float


class DownloadTickets:
    def __init__(self) -> None:
        self.clock = time.monotonic
        self._lock = threading.Lock()
        self._waiting: dict[str, Ticket] = {}     # digest -> ticket, oldest first

    def __len__(self) -> int:
        return len(self._waiting)

    def _drop_expired(self, now: float) -> None:
        self._waiting = {k: t for k, t in self._waiting.items() if t.expires_at > now}

    def waiting(self) -> bool:
        """Whether any ticket could still be used now."""
        with self._lock:
            self._drop_expired(self.clock())
            return bool(self._waiting)

    def issue(self, name: str, holder: tuple) -> str:
        ticket = secrets.token_urlsafe(32)
        with self._lock:
            now = self.clock()
            self._drop_expired(now)
            while len(self._waiting) >= MAX_WAITING:
                del self._waiting[next(iter(self._waiting))]
            self._waiting[_digest(ticket)] = Ticket(name, holder, now + TTL_SECONDS)
        return ticket

    def redeem(self, ticket: str) -> Ticket | None:
        """The waiting ticket, taken out: a second call with the same value gets ``None``."""
        if not _TICKET_RE.fullmatch(ticket):
            return None
        with self._lock:
            self._drop_expired(self.clock())
            return self._waiting.pop(_digest(ticket), None)

    def clear(self) -> None:
        with self._lock:
            self._waiting.clear()


def _digest(ticket: str) -> str:
    return hashlib.sha256(ticket.encode("ascii")).hexdigest()
