"""Reattachment to the *same* sanitized chat event generator.

Only the original producer advances the generator. It runs on without a reader:
the frames wait in a bounded tail, and frames pushed out of the tail are folded
into a compact head, so a page opened later can still draw the whole reply. A
question is the exception: the producer holds at it until a send returns, so a
question nobody received is never taken as asked. Never recreate the turn on a miss.

One reader owns a turn. ``resume`` continues with the private key of the page that
has it. ``attach`` lets another page of the same credential take it over with a key
of its own, and the earlier key stops working: two windows never share a turn.

A completed socket write only means the bytes left this machine. A reader on the chat wire
(``chat_wire``) says which events arrived, and there nothing counts as received before that.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
from collections import deque
from contextlib import aclosing, suppress

from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse

from .persistence.shared_file import reading

GRACE = 1800
GRACE_SETTING = "channels.web_detached_seconds"
MAX_GRACE = 3600
_START = 10  # seconds a response has to begin, whatever the setting says
# A silent reply still says that often that the connection lives. The page gives up on one
# after 7 seconds of nothing, the terminal and an editor after 10.
HEARTBEAT_SECONDS = 2
_MAX_STREAMS = 16
_MAX_BYTES = 2 * 1024 * 1024
_MAX_FRAMES = 2048
_HEADER = "x-nerva-reconnect"
_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no", _HEADER: "1"}
# Names this process, so a page can tell a restarted hub from a reply that expired.
RUN = secrets.token_hex(8)
_RUN_HEADER = "X-Nerva-Hub-Run"
_WINDOW_HEADER = "X-Nerva-Reconnect-Window"
# Sent by a reader that can draw a reply again from its start once the hub has folded it.
_REPLAY_HEADER = "x-nerva-replay"
# Scope key of an in-process call from the wire; a request from outside cannot set it.
WIRE_SCOPE = "nerva.chat_wire"
_lock = threading.Lock()  # session erasure can run on a worker thread
_live: dict[tuple, _Turn] = {}


def _error(status: int, error="stream_unavailable"):
    return JSONResponse({"error": error, "run": RUN}, status_code=status,
                        headers={"Cache-Control": "no-store"})


def grace() -> int:
    """How long a turn is kept for a page that went away; 0 stops it at once."""
    from .app_state import get_orch

    read = getattr(get_orch(), "get_setting", None)
    value = read(GRACE_SETTING, GRACE) if callable(read) else GRACE
    return value if type(value) is int and 0 <= value <= MAX_GRACE else GRACE


def _caller(request):
    """(credential, owner, direct local owner), or None without a credential."""
    from .routers._deps import direct_local_owner
    from .routers.chat_pending import http_actor, http_owner

    actor = http_actor(request)
    return (actor, http_owner(request), direct_local_owner(request)) if actor else None


def _identity(request):
    from .turn_interrupts import TURN_ID_HEADER, turn_id_from

    caller = _caller(request)
    turn = turn_id_from(request.headers.get(TURN_ID_HEADER))
    key = request.headers.get(_HEADER, "")
    if caller is None or not turn or not re.fullmatch("[0-9a-f]{64}", key):
        return None
    return ((asyncio.get_running_loop(), caller[0], turn), hashlib.sha256(key.encode()).digest(), *caller[1:])


class Binding:
    """Keep both ends of a confirmed change of conversation private across waits and erasure."""

    def __init__(self, orch, session, request, *, question="", agent="", saves=True):
        self.orch = orch
        self.session, self.question, self.agent = session, question, agent
        self.saves = saves  # whether the question and its reply are written into the conversation
        self.asked, self.began = time.time(), None
        self.request = Request(request.scope)  # not the body, which can hold many images
        self.actor = _identity(request)
        self.sessions = {session: self.instance(session)}

    def bound(self):
        """Whether the conversation has a durable identity a later page can be checked against."""
        return self.sessions[self.session] is not None

    def begin(self):
        """The turn holds its conversation's lease: its saved rows are dated from here on."""
        self.began = time.time()

    def instance(self, session):
        from .session_continuation import identity

        cp = self.orch.checkpoints
        with reading(cp) as conn:
            return identity(conn, session) if conn is not None else None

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


def _event(data):
    return json.loads(data[data.index("{"):])


def _question_waits(event):
    """Whether the question in a replayed frame can still be answered."""
    from .app_state import get_orch

    runtime = getattr(get_orch(), "__dict__", {}).get("_pending_inputs")
    return runtime is not None and runtime.http_waiting(event.get("id")) is True


class _Head:
    """What the frames dropped from the tail said, folded so it stays small."""

    def __init__(self):
        self.text: list[str] = []
        self.events: list[dict] = []
        self.outcome = self.status = None
        self.size, self.shortened = 0, False

    def add(self, frame):
        event = _event(frame.decode())
        kind = event.get("type")
        if kind == "outcome_progress":
            self.outcome = event          # each one replaces the last
            return
        if kind == "status":              # so does this one (H412)
            self.status = event
            return
        self.size += len(event.get("text") or "") if kind == "token" else len(frame)
        if kind == "token":
            self.text.append(event.get("text") or "")
        else:
            self.events.append(event)

    def drop(self):
        self.__init__()
        self.shortened = True

    def replay(self):
        shown = [event for event in self.events if event.get("type") != "clarify" or _question_waits(event)]
        if self.status:
            shown.append(self.status)
        if self.text:
            shown.append({"type": "token", "text": "".join(self.text)})
        if self.outcome:
            shown.append(self.outcome)
        return {"type": "replay", "events": shown, "shortened": self.shortened}


class _Turn:
    def __init__(self, identity, source, still_bound):
        self.identity = identity
        self.still_bound = still_bound
        self.loop = identity[0][0]
        self.source = source
        self.frames: deque[bytes] = deque()
        self.head = _Head()
        self.size = self.last = self.sent = self.reader = 0
        self.connected = None
        self.confirms = False   # the reader confirms events itself (the chat wire)
        self.questions: set[int] = set()
        self.retired: deque[bytes] = deque(maxlen=32)
        self.changed = asyncio.Event()
        self.ack = asyncio.Event()
        self.done = self.revoked = False
        self.task = self.timer = None

    @property
    def dropped(self):
        return self.last - len(self.frames)

    def expire_later(self, at_least=0):
        if self.timer:
            self.timer.cancel()
        window = max(grace(), at_least)
        deadline = self.loop.time() + window

        def check():
            remaining = deadline - self.loop.time()
            try:
                if remaining > 0 and not self.revoked and self.still_bound():
                    self.timer = self.loop.call_later(min(1, remaining), check)
                    return
            except Exception:
                logging.getLogger(__name__).warning("Could not verify detached chat binding")
            self.close()

        self.timer = self.loop.call_later(min(1, window), check)

    def close(self):
        self.revoked = True
        with _lock:
            if _live.get(self.identity[0]) is self:
                del _live[self.identity[0]]
        if self.timer:
            self.timer.cancel()
        self.frames.clear()
        self.head = _Head()
        self.changed.set()
        if (self.task and not self.task.done() and not self.task.cancelling()
                and self.task is not asyncio.current_task()):
            self.task.cancel()

    def acknowledge(self, cursor):
        self.sent = max(self.sent, cursor)
        self.ack.set()

    def _written(self, reader, cursor):
        """A send of *cursor* returned: enough for an HTTP reader, not for one that confirms."""
        if reader == self.reader and not self.confirms:
            self.acknowledge(cursor)

    async def _sent(self, number):
        while self.sent < number:
            self.ack.clear()
            await self.ack.wait()

    async def _fit(self):
        """Fold the oldest frames. The turn waits for a page that is reading, and text no page
        has received is never dropped."""
        while self.size > _MAX_BYTES or len(self.frames) > _MAX_FRAMES:
            oldest = self.dropped + 1
            if self.connected is not None and self.sent < oldest:
                self.ack.clear()
                await self.ack.wait()
                continue
            if self.head.size + len(self.frames[0]) > _MAX_BYTES // 2:
                await self._sent(oldest)
                self.head.drop()
            frame = self.frames.popleft()
            self.size -= len(frame)
            self.questions.discard(oldest)
            self.head.add(frame.split(b"\n", 1)[1])

    async def produce(self):
        try:
            async with aclosing(self.source):
                async for data in self.source:
                    if data.startswith(":"):  # readers have their own keepalive
                        continue
                    frame = f"id: {self.last + 1}\n{data}".encode()
                    if len(frame) > _MAX_BYTES:
                        self.close()
                        return
                    self.last += 1
                    self.frames.append(frame)
                    self.size += len(frame)
                    question = '"clarify"' in data and _event(data).get("type") == "clarify"
                    if question:
                        self.questions.add(self.last)
                    self.changed.set()
                    await self._fit()
                    if question:
                        # The generator counts a question as delivered when it is resumed.
                        await self._sent(self.last)
        except Exception:
            # No exception content or prompt in the log. EOF without end is incomplete.
            logging.getLogger(__name__).warning("Chat reconnect producer failed")
        finally:
            self.done = True
            self.changed.set()

    def attach(self, request, cursor):
        if self.revoked:
            return _error(404)
        if cursor < self.dropped and request.headers.get(_REPLAY_HEADER) == "1":
            return self._open(request, None)
        if not self.dropped <= cursor <= self.last:
            return _error(409)
        self.acknowledge(cursor)
        return self._open(request, cursor)

    def take(self, request, identity):
        """Hand the turn to another page of the same credential, from its first word."""
        if self.identity[1] != identity[1]:
            self.retired.append(self.identity[1])
        self.identity = identity
        return self._open(request, None)

    def _open(self, request, cursor):
        self.reader += 1
        self.connected = self.reader
        self.confirms = request.scope.get(WIRE_SCOPE) is True
        self.changed.set()  # supersede a half-open reader
        self.expire_later(_START)  # also bound a response never started by ASGI
        return _Reader(self, request, self.reader, cursor)

    def _frame(self, number, again):
        frame = self.frames[number - self.dropped - 1]
        if again and number in self.questions and not _question_waits(_event(frame.split(b"\n", 1)[1].decode())):
            return f'id: {number}\ndata: {{"type": "clarify_closed"}}\n\n'.encode()
        return frame

    async def read(self, request, reader, cursor):
        if reader != self.reader or self.revoked:
            return
        self.timer.cancel()
        while reader == self.reader and not self.revoked:
            # A socket write can suspend between any two frames. The session
            # may have been replaced under the same ID since admission.
            if _identity(request) != self.identity or not self.still_bound():
                self.close()
                return
            if cursor is None:
                cursor = self.dropped
                yield f"id: {cursor}\ndata: {json.dumps(self.head.replay())}\n\n".encode()
                self._written(reader, cursor)
            elif cursor < self.last:
                if cursor < self.dropped:
                    return
                yield self._frame(cursor + 1, cursor < self.sent)
                cursor += 1
                self._written(reader, cursor)
            elif self.done:
                return
            else:
                self.changed.clear()
                try:
                    await asyncio.wait_for(self.changed.wait(), HEARTBEAT_SECONDS)
                except TimeoutError:
                    yield b": ping\n\n"


class _Reader(StreamingResponse):
    def __init__(self, turn, request, reader, cursor):
        self.turn, self.reader = turn, reader
        super().__init__(turn.read(request, reader, cursor), media_type="text/event-stream",
                         headers={**_HEADERS, _RUN_HEADER: RUN, _WINDOW_HEADER: str(grace())})

    async def stream_response(self, send):
        async def bounded(message):
            async with asyncio.timeout(10):
                await send(message)

        try:
            await super().stream_response(bounded)
        finally:
            # Runs even on a failed ASGI send while the iterator is suspended at yield.
            if self.reader == self.turn.reader and not self.turn.revoked:
                self.turn.connected = None
                self.turn.ack.set()  # the producer may go on without a reader
                self.turn.expire_later()


def make_room() -> bool:
    """Whether a new turn can be kept. A finished reply nobody is reading gives up its place."""
    with _lock:
        if len(_live) < _MAX_STREAMS:
            return True
        idle = [turn for turn in _live.values() if turn.done and turn.connected is None
                and turn.loop is asyncio.get_running_loop()]
    if not idle:
        return False
    min(idle, key=lambda turn: turn.still_bound.asked).close()
    return True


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
    # Accepted once is run once, even if this page is gone before its first byte.
    turn.task = turn.loop.create_task(turn.produce(), name="chat-reconnect")
    return turn.attach(request, 0)


async def _confirm(turn, request):
    """The binding still holds, and the caller may read every conversation it names."""
    from .app_state import get_orch
    from .foreign_history import http_owner_guard

    if turn.still_bound():
        for sid in tuple(turn.still_bound.sessions):
            await http_owner_guard(get_orch().checkpoints, sid, request)
        if turn.still_bound():
            return True
    turn.close()
    return False


def confirm(request, cursor):
    """The wire client says it has every event up to *cursor* of its own turn."""
    identity = _identity(request)
    with _lock:
        turn = _live.get(identity[0]) if identity else None
    if turn is not None and turn.confirms and turn.identity == identity and cursor <= turn.last:
        turn.acknowledge(cursor)


async def reconnect(request, *, discard=False):
    identity = _identity(request)
    with _lock:
        turn = _live.get(identity[0]) if identity else None
    if turn is None or turn.revoked:
        return _error(404)
    same_owner = turn.identity[2:] == identity[2:]
    if not hmac.compare_digest(turn.identity[1], identity[1]):
        # Only a page that had this turn learns that another one has it now.
        if same_owner and any(hmac.compare_digest(key, identity[1]) for key in turn.retired):
            return _error(409, "stream_moved")
        from .routers._deps import audit_door

        audit_door(request, "chat", ok=False, tier="user")   # H512: a key this turn never had
        return _error(404)
    if not same_owner:
        return _error(404)
    if discard:
        turn.close()
        return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})
    cursor = request.headers.get("last-event-id", "")
    if not re.fullmatch("[0-9]{1,16}", cursor):
        return _error(400)
    if not await _confirm(turn, request):
        return _error(404)
    if turn.identity != identity:  # taken over while the guard ran
        return _error(409, "stream_moved")
    return turn.attach(request, int(cursor))


def _own_turns(caller, session):
    loop = asyncio.get_running_loop()
    with _lock:
        turns = [turn for (owner_loop, actor, _), turn in _live.items()
                 if owner_loop is loop and actor == caller[0] and turn.identity[2:] == caller[1:]
                 and turn.still_bound.session == session and not turn.revoked]
    return sorted(turns, key=lambda turn: turn.still_bound.asked)


async def live_turns(request, session):
    """The caller's own replies in this conversation that a page can still attach to."""
    caller = _caller(request)
    found = []
    for turn in _own_turns(caller, session) if caller else []:
        if not await _confirm(turn, request):
            continue
        bound = turn.still_bound
        found.append({"turn_id": turn.identity[0][2], "question": bound.question, "agent": bound.agent,
                      "session_instance": bound.sessions[session][1], "asked_at": bound.asked,
                      "began_at": bound.began, "saves": bound.saves, "done": turn.done, "attached": turn.connected is not None,
                      "kept_seconds": grace()})
    return JSONResponse({"turns": found, "run": RUN}, headers={"Cache-Control": "no-store"})


async def attach(request, session, expected_instance, *, take=False):
    """Continue a running or just finished reply in this page. Never starts a turn."""
    identity = _identity(request)
    if identity is None:
        return _error(400)
    with _lock:
        turn = _live.get(identity[0])
    if turn is None or turn.revoked or turn.identity[2:] != identity[2:] or turn.still_bound.session != session:
        return _error(404)
    if not await _confirm(turn, request) or turn.revoked:
        return _error(404)
    if turn.still_bound.sessions[session][1] != expected_instance:
        return _error(409, "session_replaced")
    # The same page may ask again: the answer to its first request can be lost.
    if turn.connected is not None and not take and not hmac.compare_digest(turn.identity[1], identity[1]):
        return _error(409, "stream_attached")
    return turn.take(request, identity)


def running(session, instance) -> bool:
    """A kept turn holds this conversation, so its history is loaded and can be shown as it is."""
    with _lock:
        return any(turn.still_bound.began is not None and not turn.done and not turn.revoked
                   and (turn.still_bound.sessions.get(session) or (None, None))[1] == instance
                   for turn in _live.values())


def forget(session=None):
    """Invalidate before returning from erasure, even on a storage worker."""
    from . import http_runs

    http_runs.forget(session)
    with _lock:
        turns = [t for t in _live.values() if not session or session in t.still_bound.sessions]
        for turn in turns:
            turn.revoked = True
    for turn in turns:
        with suppress(RuntimeError):  # loop already closed
            turn.loop.call_soon_threadsafe(turn.close)


async def cancel(session=None):
    """Reap producers before erasure takes memory locks or shutdown closes stores."""
    from . import http_runs

    await http_runs.cancel(session)
    loop = asyncio.get_running_loop()
    with _lock:
        turns = [t for t in _live.values() if t.loop is loop and (not session or session in t.still_bound.sessions)]
    for turn in turns:
        turn.close()
    await asyncio.gather(*(t.task for t in turns if t.task), return_exceptions=True)
