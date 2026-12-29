"""event_waits.py — ``events_wait``: a call that is answered when something happened (H559).

It looks at the logs of ``agents/core/owner_events.py`` twice a second until there is an event or
its time is over. A wait holds no lock, no thread and no database transaction in between. One ends
early when its client hangs up (:data:`CLIENT_GONE`, set by the HTTP route), when the hub stops
(:func:`end_all`, called before the server drains its requests) and when the same client has begun
:data:`PER_CALLER` newer ones: a client that lost its connection may leave waits that nobody
reads, and they must not keep it from coming back.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar

from agents.core.owner_events import Page

DEFAULT_WAIT_S = 25
MAX_WAIT_S = 300
#: Open waits of one client, and of all clients together.
PER_CALLER = 4
TOTAL = 16
LOOK_EVERY_S = 0.5

#: Whether the client of the request in flight has hung up.
CLIENT_GONE: ContextVar[Callable[[], bool]] = ContextVar("nerva_mcp_client_gone", default=lambda: False)


class TooManyWaits(Exception):
    """No room for another wait: :data:`TOTAL` of other clients are open."""


class _Wait:
    def __init__(self, caller: str) -> None:
        self.caller, self.ended = caller, False


#: The HTTP route builds a server for each request, so the open waits are counted here.
_OPEN: list[_Wait] = []


def end_all() -> None:
    """The hub stops: every open wait answers with what it has, which is nothing new."""
    for wait in list(_OPEN):
        wait.ended = True


async def wait_for_events(read: Callable[[str], Awaitable[Page]], cursor: str, *,
                          seconds: float, caller: str) -> Page:
    """The first page with an event (or a reset) after *cursor*, or an empty one after *seconds*."""
    others = [wait for wait in _OPEN if wait.caller == caller and not wait.ended]
    if len(others) >= PER_CALLER:
        others[0].ended = True
    elif sum(1 for wait in _OPEN if not wait.ended) >= TOTAL:
        raise TooManyWaits
    mine, gone = _Wait(caller), CLIENT_GONE.get()
    _OPEN.append(mine)
    try:
        ends = time.monotonic() + seconds
        while True:
            page = await read(cursor)
            left = ends - time.monotonic()
            if page.events or page.reset or left <= 0 or mine.ended or gone():
                return page
            cursor = page.cursor
            await asyncio.sleep(min(LOOK_EVERY_S, left))
    finally:
        del _OPEN[_OPEN.index(mine)]
