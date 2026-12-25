"""stream_observers.py: what a built-in plugin hears of an answer while it is written (H414).

An answer that a model writes into a chat is a stream: a ``start`` with its first words, ``delta`` events while it
goes on, an ``end``. A plugin of the hub that has an ``async def on_stream(event)`` and declares ``stream_access`` in its
manifest hears them (``PluginManager.stream_observers``). A command's answer is no stream, and a third-party extension
is never told: it gets no object of the host.

* **No turn awaits a plugin.** Each has a queue of its own, emptied beside the chat. ``on_stream`` runs on the hub's
  event loop, as every coroutine there: one that is not ``async`` is not admitted, and work that blocks belongs in
  ``asyncio.to_thread``.
* **A slow plugin** loses deltas, and the end says how many. When its queue holds nothing but starts and ends, it misses
  whole answers, and the next start says how many: a start it was given room for always has room for its end. One that
  fails again and again is told nothing more until the hub starts again.
* **Bounded.** The words of :data:`GATHER_SECONDS` are one delta; an answer has at most :data:`MAX_DELTAS` of them.
* **The words themselves** go only to a plugin with ``stream_access="text"``, which must work without a network, and
  never when a strictly local agent speaks. Every other one hears how many characters there were.
* **Nothing comes back.** What ``on_stream`` returns is not read, so no plugin can change, hold or answer a reply.
"""
from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any

logger = logging.getLogger("jarvis.stream_observers")

COUNTS, TEXT = "counts", "text"
GATHER_SECONDS = 0.25
MAX_DELTAS = 400
MAX_DELTA_CHARS = 4_000
MAX_QUEUED = 128
CALL_SECONDS = 5.0
MAX_FAILURES = 5


@dataclass(frozen=True)
class StreamEvent:
    kind: str                    # start, delta or end
    turn_id: str
    session_id: str
    surface: str                 # where it is written: web, telegram, voice …
    agent: str
    model: str                   # at the end: the one that answered, also when another had begun
    at: float                    # seconds since 1970
    waited_ms: int = 0           # from the question to the first words
    index: int = 0               # which delta this is, from 1
    chars: int = 0               # in this delta; at the end: in the whole answer
    text: str = ""               # of a delta, for a plugin that may read it
    ms: int = 0                  # at the end: from the first words to the last
    status: str = ""             # at the end: done, failed or stopped
    dropped: int = 0             # at the end: deltas of this answer the plugin was too slow for
    missed: int = 0              # at the start: whole answers it was too slow for since the last one it heard


def can_hear(plugin: Any) -> bool:
    """Whether *plugin* has an ``async def on_stream``. A plain one would hold every chat while it runs."""
    return inspect.iscoroutinefunction(getattr(plugin, "on_stream", None))


class _Heard:
    """One answer, as one plugin hears it."""

    __slots__ = ("feed", "private", "dropped")

    def __init__(self, feed: _Feed, private: bool) -> None:
        self.feed, self.private, self.dropped = feed, private, 0


class _Feed:
    """The events of one plugin, in order, and the task that hands them over."""

    def __init__(self, plugin_id: str, plugin: Any, access: str) -> None:
        self.plugin_id, self.plugin, self.access = plugin_id, plugin, access
        self.failures = 0
        self._queue: deque[tuple[_Heard, StreamEvent]] = deque()
        self._open = 0                    # answers it heard begin whose end is not queued yet
        self._missed = 0
        self._task: asyncio.Task | None = None

    def begin(self, event: StreamEvent, *, private: bool) -> _Heard | None:
        """Queue the start of an answer; None when the plugin does not hear this answer at all."""
        if self.failures >= MAX_FAILURES:
            return None
        # Deltas give way, so what counts is the starts and ends: those queued, the ends still to come, and these two.
        if sum(queued.kind != "delta" for _, queued in self._queue) + self._open + 2 > MAX_QUEUED:
            if not self._missed:
                logger.warning("plugin %s is too slow for the answers in the chats and misses whole ones", self.plugin_id)
            self._missed += 1
            return None
        heard = _Heard(self, private)
        self._open += 1
        self.put(heard, replace(event, missed=self._missed))
        self._missed = 0
        return heard

    def put(self, heard: _Heard, event: StreamEvent) -> None:
        if event.kind == "end":
            self._open -= 1
        if self.failures >= MAX_FAILURES:
            return
        if event.text and (heard.private or self.access != TEXT):
            event = replace(event, text="")
        if len(self._queue) >= MAX_QUEUED:
            oldest = next((place for place, (_, queued) in enumerate(self._queue) if queued.kind == "delta"), None)
            if oldest is None:            # only ever a delta: begin() kept room for each end
                heard.dropped += 1
                return
            self._queue[oldest][0].dropped += 1
            del self._queue[oldest]
        self._queue.append((heard, event))
        if self._task is None or self._task.done():
            # Nothing of the turn belongs to the plugin: neither its principal nor its limits.
            self._task = contextvars.Context().run(asyncio.get_running_loop().create_task, self._hand_over())

    async def _hand_over(self) -> None:
        while self._queue and self.failures < MAX_FAILURES:
            heard, event = self._queue.popleft()
            if event.kind == "end":       # counted now: a delta can give way after the end was queued
                event = replace(event, dropped=heard.dropped)
            try:
                async with asyncio.timeout(CALL_SECONDS):
                    await self.plugin.on_stream(event)
                self.failures = 0
            except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - a plugin's fault never reaches the chat
                if isinstance(exc, asyncio.CancelledError) and asyncio.current_task().cancelling():
                    raise                 # the hub stops this task; any other is the plugin's own
                self.failures += 1
                if self.failures == MAX_FAILURES:
                    self._queue.clear()
                logger.warning("plugin %s could not take a stream event (%s)%s", self.plugin_id, type(exc).__name__,
                               "; it hears nothing more until the hub starts again" if self.failures == MAX_FAILURES else "")


class Stream:
    """One turn of a chat, from the question on. It tells nothing before a model has written something."""

    def __init__(self, feeds: list[_Feed], *, turn: Callable[[], Any], session: Callable[[], Any], surface: str) -> None:
        self._feeds, self._turn, self._session, self._surface = feeds, turn, session, surface
        self._heard: list[_Heard] = []
        self._asked = time.perf_counter()
        self._agent = self._model = ""
        self._private = False
        self._begin: StreamEvent | None = None
        self._first = self._last = 0.0
        self._pending, self._waiting = "", 0
        self._index = self._chars = 0

    def answering(self, agent: str, model: str) -> None:
        """Which agent speaks next, and with which model. Another one after the first is a stream of its own."""
        from .llm.hybrid_router import LOCAL_ONLY_AGENTS

        if self._begin is not None and agent != self._agent:
            self.end("done")
        self._agent, self._model, self._private = agent, str(model or ""), agent in LOCAL_ONLY_AGENTS

    def answered(self, model: str) -> None:
        """Another model finished what one had begun."""
        self._model = str(model or "")

    def words(self, text: str) -> None:
        if not self._agent or not text:
            return
        now = time.perf_counter()
        if self._begin is None:
            self._first = now
            self._begin = StreamEvent("start", str(self._turn() or uuid.uuid4().hex[:16]), str(self._session() or ""),
                                      self._surface, self._agent, self._model, time.time(),
                                      waited_ms=int((now - self._asked) * 1000))
            self._heard = [heard for feed in self._feeds if (heard := feed.begin(self._begin, private=self._private))]
            self._last = now
        self._pending += text[:max(0, MAX_DELTA_CHARS - len(self._pending))]
        self._waiting += len(text)
        self._chars += len(text)
        if now - self._last >= GATHER_SECONDS and self._index < MAX_DELTAS:
            self._flush(now)

    def _flush(self, now: float) -> None:
        if self._begin is None or not self._waiting:
            return
        self._index += 1
        self._tell(replace(self._begin, kind="delta", at=time.time(), waited_ms=0, index=self._index, chars=self._waiting,
                           text=self._pending))
        self._pending, self._waiting, self._last = "", 0, now

    def end(self, status: str) -> None:
        """The answer is over."""
        begin, now = self._begin, time.perf_counter()
        if begin is None:
            return
        if self._index < MAX_DELTAS:
            self._flush(now)
        self._tell(replace(begin, kind="end", at=time.time(), model=self._model, chars=self._chars,
                           ms=int((now - self._first) * 1000), status=status))
        self._begin, self._index, self._chars = None, 0, 0
        self._asked = now

    def _tell(self, event: StreamEvent) -> None:
        for heard in self._heard:
            heard.feed.put(heard, event)


_STREAM: contextvars.ContextVar[Stream | None] = contextvars.ContextVar("nerva_answer_stream", default=None)


def bind(stream: Stream | None) -> contextvars.Token:
    return _STREAM.set(stream)


def reset(token: contextvars.Token) -> None:
    _STREAM.reset(token)


def answering(agent: str, model: str) -> None:
    """Called where a turn has chosen the model that writes its answer."""
    stream = _STREAM.get()
    if stream is not None:
        stream.answering(agent, model)


def answered(model: str) -> None:
    """Called where a fallback model has answered in its place."""
    stream = _STREAM.get()
    if stream is not None:
        stream.answered(model)


class StreamObservers:
    """Who hears the streams of this hub. *admitted* is asked at the start of each turn: ``(plugin id, plugin,
    access)`` of every plugin that is switched on now."""

    def __init__(self, admitted: Callable[[], Iterable[tuple[str, Any, str]]]) -> None:
        self._admitted = admitted
        self._feeds: dict[str, _Feed] = {}

    def begin(self, *, turn: Callable[[], Any], session: Callable[[], Any], surface: str) -> Stream | None:
        """A stream for the turn that starts now, or None when nobody listens."""
        feeds = []
        for plugin_id, plugin, access in self._admitted():
            feed = self._feeds.get(plugin_id)
            if feed is None or feed.plugin is not plugin or feed.access != access:
                feed = self._feeds[plugin_id] = _Feed(plugin_id, plugin, access)
            feeds.append(feed)
        return Stream(feeds, turn=turn, session=session, surface=surface) if feeds else None


__all__ = ["COUNTS", "Stream", "StreamEvent", "StreamObservers", "TEXT", "answered", "answering", "bind", "can_hear", "reset"]
