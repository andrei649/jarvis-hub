"""H674 — a compaction summary never holds the owner's turn past a short bound.

Three clocks, kept apart on purpose, as Hermes keeps them:

- **The hold** (:class:`SummaryHold`): how long an arriving turn may wait for the
  strict-local LLM summary — ``memory.compression_max_turn_hold_seconds``, default
  10 s (0 = never wait). On expiry the turn goes on without it (verbatim turns when
  they still fit the window, else the deterministic digest) and the owner is told.
  The summary keeps being written in the background, one per session at a time, and
  seeds the next turn's iterative merge when it lands.
- **The pause** (:data:`FAILURE_PAUSE`): after a summary failed, that conversation asks for
  no other one for a minute; its turns go on with the last good summary and a digest.
- **The inactivity deadline** (:func:`stream_summary`): the summarizer streams, and
  is cut after ``memory.compression_summary_idle_seconds`` (default 60 s) with
  nothing received. A slow stream that keeps talking — reasoning included — is never
  cut; a wedged one no longer holds the backend's whole read budget.

A degraded reply ("⚠️ Ollama is not answering…") is a failure here, never a summary.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from typing import Any

logger = logging.getLogger("jarvis.compaction")

HOLD_SETTING = "memory.compression_max_turn_hold_seconds"
DEFAULT_HOLD = 10.0
MAX_HOLD = 120.0
IDLE_SETTING = "memory.compression_summary_idle_seconds"
DEFAULT_IDLE = 60.0
MAX_IDLE = 600.0
#: How long a cut-off summarizer gets to close its stream.
CLOSE_GRACE = 1.0
#: How long a conversation waits after a failed summary before it asks for one again.
FAILURE_PAUSE = 60.0

NOTICE_CODE = "compaction_deferred"
DEFERRED_NOTICE = ("The conversation summary is taking longer than usual, so this reply was written "
                   "from a shorter view of the earlier conversation; the summary should be ready "
                   "for the next message.")


class SummaryStalled(RuntimeError):
    """The summarizer went quiet for longer than the inactivity deadline."""


class SummaryUnusable(RuntimeError):
    """The summarizer answered with a failure (a degraded reply) or with nothing."""


class NoSummaryModel(RuntimeError):
    """No model may write the summary: this computer has no model server the hub can ask."""


class SummaryPaused(RuntimeError):
    """The last summary of this conversation failed less than FAILURE_PAUSE ago."""


def turn_mark(row: dict) -> str:
    """Names one saved turn by its own content, so it is found again after the window moved."""
    named = [row.get("role"), row.get("content"), row.get("timestamp"), row.get("agent_id")]
    return hashlib.sha256(json.dumps(named, default=str).encode("utf-8")).hexdigest()


def _where(history: list[dict], rows: list[dict]) -> int | None:
    """The place in *history* where *rows*, its latest ones, begin."""
    mark = turn_mark(rows[0])
    return next((i for i in range(len(history) - len(rows), -1, -1) if turn_mark(history[i]) == mark), None)


def opening(history: list[dict], window: list[dict], keep_first: int) -> list[dict]:
    """The first *keep_first* turns of the conversation, as far as the window has moved past them. No summary
    reads them, because they stay word for word: so they come back in front of it."""
    return history[:min(keep_first, _where(history, window) or 0)] if keep_first > 0 and window else []


def reach_back(history: list[dict], window: list[dict], entry: dict | None, unread: str | None,
               keep_first: int) -> tuple[list[dict], dict | None]:
    """The turns to compact and the summary to merge them into.

    The prompt window moves with every message, so a turn that no summary has read (the
    summarizer was down) can leave it. *entry* is the last good summary, whose ``through``
    names the last turn it covers; *unread* names the first turn no summary covers when
    there is none yet. The first *keep_first* rows of *window* are the conversation's
    (:func:`opening`); the turns between that point and the others come back in front of
    those, and ``covered`` is counted again for the rows returned. A named turn that is gone
    from the history (undone, cleared) gives the window alone and no summary to merge."""
    if entry and int(entry.get("after") or 0) > keep_first and len(history) > keep_first:
        # Fewer turns are protected than when it was written: the ones between are in no summary.
        entry, unread = None, turn_mark(history[keep_first])
    mark = entry.get("through") if entry else unread
    head, rest = window[:keep_first], window[keep_first:]
    if not mark or not rest:
        return window, None
    at = next((i for i in range(len(history) - 1, -1, -1) if turn_mark(history[i]) == mark), None)
    first = _where(history, rest)
    if at is None or first is None:
        return window, None
    start = max(keep_first, min(first, at))
    return [*head, *history[start:first], *rest], ({**entry, "covered": at - start + 1} if entry else None)


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds != seconds or seconds in (float("inf"), float("-inf")):
        return None
    return seconds


def hold_seconds(value: Any) -> float:
    """The configured hold: a finite number clamped to 0..120 (0 = never wait), else 10."""
    seconds = _finite(value)
    if seconds is None:
        return DEFAULT_HOLD
    return min(max(0.0, seconds), MAX_HOLD)


def idle_seconds(value: Any) -> float:
    """The configured inactivity deadline, up to 600 s. There is no "off": a value that
    is not a positive number keeps the default, because a summarizer with no deadline
    is exactly what this row removed."""
    seconds = _finite(value)
    if seconds is None or seconds <= 0:
        return DEFAULT_IDLE
    return min(seconds, MAX_IDLE)


def _accepts(method: Callable, name: str) -> bool:
    try:
        return name in inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False


async def stream_summary(backend, idle: float, *, model: str, prompt: str, system: str,
                         max_tokens: int, temperature: float,
                         call_scope: Callable[[], AbstractContextManager] | None = None) -> str:
    """One summary from a local *backend*, cut after *idle* seconds with nothing received.

    Everything the backend receives counts as the stream talking: a visible token, and
    — through ``on_activity`` where the backend offers it — a reasoning chunk that
    shows no text. A backend with no stream at all is awaited whole (it cannot say it
    is alive, so the deadline covers the whole call). An optional task-bound scope
    is entered inside the owned worker. Its yielded revocation callback runs
    before cancellation, so a cancellation-resistant worker cannot keep retry
    permission during cleanup."""
    from .llm.base import is_degraded_reply

    loop = asyncio.get_running_loop()
    last = loop.time()

    def alive() -> None:
        nonlocal last
        last = loop.time()

    async def on_token(_text: str) -> None:
        alive()

    revoke_call = None

    async def invoke():
        nonlocal revoke_call
        with (call_scope() if call_scope is not None else nullcontext()) as revoke:
            revoke_call = revoke if callable(revoke) else None
            streamer = getattr(backend, "generate_stream", None)
            if streamer is None:
                return await backend.generate(model=model, prompt=prompt, system=system,
                                              max_tokens=max_tokens, temperature=temperature)
            extra = {"on_activity": alive} if _accepts(streamer, "on_activity") else {}
            return await streamer(model=model, prompt=prompt, system=system, max_tokens=max_tokens,
                                  temperature=temperature, on_token=on_token, **extra)

    task = asyncio.ensure_future(invoke())
    try:
        while not task.done():
            quiet_left = last + idle - loop.time()
            if quiet_left <= 0:
                raise SummaryStalled(f"the summarizer sent nothing for {idle:.0f}s")
            await asyncio.wait({task}, timeout=quiet_left)
    finally:
        if revoke_call is not None:
            revoke_call()
        if not task.done():
            # Close the stream (its HTTP response with it) before going on; a backend
            # that will not stop within the grace is left to finish on its own.
            task.cancel()
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
            await asyncio.wait({task}, timeout=CLOSE_GRACE)
    text = task.result()
    if not isinstance(text, str) or not text.strip() or is_degraded_reply(text):
        raise SummaryUnusable("the summarizer answered with a failure, not a summary")
    return text


class SummaryHold:
    """Per-session single flight for LLM compaction summaries, with a bounded hold."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._flights: dict[str, asyncio.Task] = {}
        self._clock = clock
        self._paused: dict[str, float] = {}

    def paused(self, session_id: str) -> bool:
        return self._paused.get(session_id, 0.0) > self._clock()

    def failed(self, session_id: str) -> None:
        now = self._clock()
        self._paused = {sid: until for sid, until in self._paused.items() if until > now}
        self._paused[session_id] = now + FAILURE_PAUSE

    def _settled(self, session_id: str, task: asyncio.Task) -> None:
        if self._flights.get(session_id) is task:
            self._flights.pop(session_id, None)
        if task.cancelled():
            return
        if task.exception() is not None:
            self.failed(session_id)
        else:
            self._paused.pop(session_id, None)

    def busy(self, session_id: str) -> bool:
        task = self._flights.get(session_id)
        return task is not None and not task.done()

    async def wait(self, session_id: str, make: Callable[[], Awaitable[str]], hold: float,
                   on_late: Callable[[str], Any]) -> str | None:
        """The summary when it is ready within *hold* seconds; ``None`` when the turn
        must go on without it. A summary still being written for this session from an
        earlier turn is not started again, nor waited on again: this turn goes on, and
        that one seeds the next. A deferred summary calls *on_late* when it lands; one
        that fails seeds nothing. A failure within the hold reaches the caller, and so does
        :class:`SummaryPaused` for a minute after any failure: the summarizer is not asked."""
        if self.busy(session_id):
            return None
        if self.paused(session_id):
            raise SummaryPaused("the last summary of this conversation failed a moment ago")
        task = asyncio.ensure_future(make())
        self._flights[session_id] = task
        task.add_done_callback(lambda done: self._settled(session_id, done))
        try:
            if hold > 0:
                await asyncio.wait({task}, timeout=hold)
        finally:
            # Still being written — past the hold, or this turn was cancelled while it
            # waited: whenever it lands, it seeds the next turn.
            if not task.done():
                task.add_done_callback(lambda done: self._landed(done, on_late))
        if task.done():
            return task.result()
        return None

    @staticmethod
    def _landed(task: asyncio.Task, on_late: Callable[[str], Any]) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.info("the deferred summary for this session was not written (%s: %s); the "
                        "conversation tries again in %.0fs", type(error).__name__, error, FAILURE_PAUSE)
            return
        try:
            on_late(task.result())
        except Exception:
            logger.warning("seeding a deferred compaction summary failed", exc_info=True)

    async def aclose(self, budget: float) -> None:
        """Stop every summary still being written, waiting at most *budget* seconds."""
        from .lifecycle_budget import wait_task

        for session_id, task in list(self._flights.items()):
            await wait_task(task, budget, f"deferred compaction summary ({session_id})")
            self._flights.pop(session_id, None)


__all__ = [
    "DEFAULT_HOLD", "DEFAULT_IDLE", "DEFERRED_NOTICE", "FAILURE_PAUSE", "HOLD_SETTING", "IDLE_SETTING",
    "NOTICE_CODE", "NoSummaryModel", "SummaryHold", "SummaryPaused", "SummaryStalled", "SummaryUnusable", "hold_seconds",
    "idle_seconds", "reach_back", "stream_summary", "turn_mark",
]
