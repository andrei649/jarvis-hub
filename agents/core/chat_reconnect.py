"""Short, opt-in reattachment to the *same* sanitized chat event generator.

Only the original producer advances the generator. A writer acknowledges a
frame after send returns, preserving clarification delivery semantics. The
client cursor can be behind a successful socket write, so retain a bounded
tail. Never recreate the turn on a miss.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import threading
from collections import deque
from contextlib import aclosing, suppress

from starlette.responses import JSONResponse, StreamingResponse

GRACE = 10
_MAX_STREAMS = 16
_MAX_BYTES = 2 * 1024 * 1024
_MAX_FRAMES = 2048
_HEADER = "x-nerva-reconnect"
_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no", _HEADER: "1"}
_lock = threading.Lock()  # session erasure can run on a worker thread
_live: dict[tuple, _Turn] = {}


def _error(status: int):
    return JSONResponse({"error": "stream_unavailable"}, status_code=status,
                        headers={"Cache-Control": "no-store"})


def _identity(request):
    from .routers._deps import direct_local_owner
    from .routers.chat_pending import http_actor, http_owner
    from .turn_interrupts import TURN_ID_HEADER, turn_id_from

    actor = http_actor(request)
    turn = turn_id_from(request.headers.get(TURN_ID_HEADER))
    key = request.headers.get(_HEADER, "")
    if not actor or not turn or not re.fullmatch("[0-9a-f]{64}", key):
        return None
    return ((asyncio.get_running_loop(), actor, turn), hashlib.sha256(key.encode()).digest(),
            http_owner(request), direct_local_owner(request))


class Binding:
    """Keep both ends of a confirmed /new private across waits and erasure."""

    def __init__(self, orch, session, request):
        self.orch = orch
        self.request = request
        self.actor = _identity(request)
        self.sessions = {session: self.instance(session)}

    def instance(self, session):
        from .session_continuation import identity

        cp = self.orch.checkpoints
        with cp._lock:
            return identity(cp._conn, session) if cp._conn is not None else None

    def pin_transition(self, session, expected_instance):
        current = self.instance(session)
        if current is None or current[1] != expected_instance:
            return False
        self.sessions[session] = current
        return True

    def __call__(self):
        from .app_state import get_orch

        return (get_orch() is self.orch and self.actor is not None and _identity(self.request) == self.actor
                and all(original is not None and self.instance(sid) == original
                        for sid, original in self.sessions.items()))


class _Turn:
    def __init__(self, identity, source, still_bound):
        self.identity = identity
        self.still_bound = still_bound
        self.loop = identity[0][0]
        self.source = source
        self.frames: deque[bytes] = deque()
        self.size = self.last = self.sent = self.reader = 0
        self.changed = asyncio.Event()
        self.ack = asyncio.Event()
        self.done = self.revoked = False
        self.task = self.timer = None

    def expire_later(self):
        if self.timer:
            self.timer.cancel()
        deadline = self.loop.time() + GRACE

        def check():
            remaining = deadline - self.loop.time()
            try:
                if remaining > 0 and not self.revoked and self.still_bound():
                    self.timer = self.loop.call_later(min(1, remaining), check)
                    return
            except Exception:
                logging.getLogger(__name__).warning("Could not verify detached chat binding")
            self.close()

        self.timer = self.loop.call_later(min(1, GRACE), check)

    def close(self):
        self.revoked = True
        with _lock:
            if _live.get(self.identity[0]) is self:
                del _live[self.identity[0]]
        if self.timer:
            self.timer.cancel()
        self.frames.clear()
        self.changed.set()
        if (self.task and not self.task.done() and not self.task.cancelling()
                and self.task is not asyncio.current_task()):
            self.task.cancel()

    def acknowledge(self, cursor):
        self.sent = max(self.sent, cursor)
        self.ack.set()

    async def produce(self):
        try:
            async with aclosing(self.source):
                async for data in self.source:
                    if data.startswith(":"):  # readers have their own keepalive
                        continue
                    self.last += 1
                    frame = f"id: {self.last}\n{data}".encode()
                    if len(frame) > _MAX_BYTES:
                        self.close()
                        return
                    self.frames.append(frame)
                    self.size += len(frame)
                    while self.size > _MAX_BYTES or len(self.frames) > _MAX_FRAMES:
                        self.size -= len(self.frames.popleft())
                    self.changed.set()
                    while self.sent < self.last:
                        self.ack.clear()
                        await self.ack.wait()
        except Exception:
            # No exception content or prompt in the log. EOF without end is incomplete.
            logging.getLogger(__name__).warning("Chat reconnect producer failed")
        finally:
            self.done = True
            self.changed.set()

    def attach(self, request, cursor):
        if self.revoked:
            return _error(404)
        if not self.last - len(self.frames) <= cursor <= self.last:
            return _error(409)
        self.reader += 1
        self.changed.set()  # supersede a half-open reader
        self.acknowledge(cursor)
        self.expire_later()  # also bound a response never started by ASGI
        return _Reader(self, request, self.reader, cursor)

    async def read(self, request, reader, cursor):
        if reader != self.reader or self.revoked:
            return
        self.timer.cancel()
        if self.task is None:
            self.task = self.loop.create_task(self.produce(), name="chat-reconnect")
        while reader == self.reader and not self.revoked:
            # A socket write can suspend between any two frames. The session
            # may have been replaced under the same ID since admission.
            if _identity(request) != self.identity or not self.still_bound():
                self.close()
                return
            if cursor < self.last:
                offset = cursor - (self.last - len(self.frames))
                if offset < 0:
                    return
                yield self.frames[offset]
                cursor += 1
                self.acknowledge(cursor)
            elif self.done:
                return
            else:
                self.changed.clear()
                try:
                    await asyncio.wait_for(self.changed.wait(), 2)
                except TimeoutError:
                    yield b": ping\n\n"


class _Reader(StreamingResponse):
    def __init__(self, turn, request, reader, cursor):
        self.turn, self.reader = turn, reader
        super().__init__(turn.read(request, reader, cursor), media_type="text/event-stream", headers=_HEADERS)

    async def stream_response(self, send):
        async def bounded(message):
            async with asyncio.timeout(10):
                await send(message)

        try:
            await super().stream_response(bounded)
        finally:
            # Runs even on a failed ASGI send while the iterator is suspended at yield.
            if self.reader == self.turn.reader and not self.turn.revoked:
                self.turn.expire_later()


def start(request, source, still_bound):
    identity = _identity(request)
    if identity is None:
        return _error(400)
    if not still_bound():
        return _error(409)
    with _lock:
        if identity[0] in _live:
            return _error(409)
        if len(_live) >= _MAX_STREAMS:
            return _error(429)
        turn = _Turn(identity, source, still_bound)
        _live[identity[0]] = turn
    return turn.attach(request, 0)


async def reconnect(request, *, discard=False):
    from .app_state import get_orch
    from .foreign_history import http_owner_guard

    identity = _identity(request)
    with _lock:
        turn = _live.get(identity[0]) if identity else None
    if turn is None or turn.revoked:
        return _error(404)
    if not hmac.compare_digest(turn.identity[1], identity[1]):
        from .routers._deps import audit_door

        audit_door(request, "chat", ok=False, tier="user")   # H512: the key of another page
        return _error(404)
    if turn.identity[2:] != identity[2:]:
        return _error(404)
    if discard:
        turn.close()
        return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})
    cursor = request.headers.get("last-event-id", "")
    if not re.fullmatch("[0-9]{1,16}", cursor):
        return _error(400)
    if not turn.still_bound():
        turn.close()
        return _error(404)
    for sid in tuple(turn.still_bound.sessions):
        await http_owner_guard(get_orch().checkpoints, sid, request)
    if not turn.still_bound():
        turn.close()
        return _error(404)
    return turn.attach(request, int(cursor))


def forget(session=None):
    """Invalidate before returning from erasure, even on a storage worker."""
    with _lock:
        turns = [t for t in _live.values() if not session or session in t.still_bound.sessions]
        for turn in turns:
            turn.revoked = True
    for turn in turns:
        with suppress(RuntimeError):  # loop already closed
            turn.loop.call_soon_threadsafe(turn.close)


async def cancel(session=None):
    """Reap producers before erasure takes memory locks or shutdown closes stores."""
    loop = asyncio.get_running_loop()
    with _lock:
        turns = [t for t in _live.values() if t.loop is loop and (not session or session in t.still_bound.sessions)]
    for turn in turns:
        turn.close()
    await asyncio.gather(*(t.task for t in turns if t.task), return_exceptions=True)
