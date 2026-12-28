"""tool_events.py — the tool loop's own trail, kept somewhere the owner can read it.

``AgentToolRuntime`` emits a typed event at every step it takes: ``tool_requested``,
``tool_started``, ``tool_result`` / ``tool_failed``, the loop breakers
(``tool_loop_repeated``, ``tool_loop_failing``, ``tool_cap_reached``), the profile
decision (``tool_profile``) and — since the Hermes absorption 5a fence —
``tool_result_untrusted`` whenever a result is wrapped as DATA and the turn is
tainted. Every one of them went nowhere: ``_emit`` returns immediately when no sink
is passed, and ``Agent.generate_response``, the only production caller of ``run``,
never passed one. So the fence worked and left no trace, and the owner-verification
packet asked its reader to check "the timeline" for an event that had no destination.

This is that destination. One in-process, thread-safe, bounded ring buffer, read back
through ``GET /api/admin/tool-events`` and ``nerva tools``.

In memory on purpose. This is live observability, not the durable record — the signed
audit log is that — so it resets on restart and can never grow without bound. How each
call ended is also counted by day, which does outlast a restart (``tool_stats.py``, H047). The
events the runtime emits already carry only bounded identifiers, machine reasons and
counts, never a tool's arguments and never its result; :func:`_bounded` re-applies
those limits here rather than trusting them, because a future emitter that forgets is
a leak into a surface the owner reads casually.
"""

from __future__ import annotations

import logging
import threading
from collections import Counter, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from agents.core.observability.tool_stats import TOOL_STATS

logger = logging.getLogger("jarvis.tool_events")

#: G11 (H544) — the fields of a row a turn's own client is shown live (an editor's
#: tool-call card): which tool, which call, where it stands. Never more than the trail, unless the
#: client asks for :data:`PLACE_FIELDS` too.
LIVE_FIELDS = ("event", "tool", "call_id", "status")
#: H544 — which file a call of a file tool is about, and which lines. The turn's own client alone is
#: told, and only when it asks: this trail, the turn's record and the counts never hold it.
PLACE_FIELDS = ("path", "line", "end_line")
#: The turn's own listeners. The ContextVar holds a **mutable list** bound by whoever
#: started the turn: a tool call runs in a child task or a worker thread with a *copy*
#: of the context, and a copy still points at the same list (``turn_approvals`` does
#: the same). Nothing outside that turn's context tree reaches it.
_turn_listeners: ContextVar[list[Callable[[dict[str, Any]], None]] | None] = ContextVar(
    "nerva_turn_tool_listeners", default=None)
#: ``(agent, call id)`` -> the place of a call that has not ended. None when nobody asked for places.
_turn_places: ContextVar[dict[tuple[Any, Any], dict[str, Any]] | None] = ContextVar(
    "nerva_turn_tool_places", default=None)


@contextmanager
def turn_listener(callback: Callable[[dict[str, Any]], None], *, places: bool = False) -> Iterator[None]:
    """Tell *callback* about every tool event of the turn running in this context, as a
    row cut to :data:`LIVE_FIELDS` (with *places*, :data:`PLACE_FIELDS` too). The callback may be
    called from a worker thread and must not block; one that raises is dropped from this turn's list."""
    token, placed = _turn_listeners.set([callback]), _turn_places.set({} if places else None)
    try:
        yield
    finally:
        _turn_places.reset(placed)
        _turn_listeners.reset(token)


def places_wanted() -> bool:
    return _turn_places.get() is not None


def note_place(agent_id: str, call_id: str, place: dict[str, Any]) -> None:
    """The next events of this call carry *place* (``FileTools.place``) to the turn's own client."""
    places = _turn_places.get()
    if places is not None:
        places[(agent_id, call_id)] = {key: place[key] for key in PLACE_FIELDS if key in place}


#: Events kept. A busy turn emits a handful per tool call, so this is roughly the last
#: few dozen turns — enough to answer "what did it just do", short of a log file.
MAX_EVENTS = 500
#: Per-event limits, re-applied here rather than trusted from the emitter.
MAX_KEYS = 16
MAX_VALUE_CHARS = 256
MAX_LIST_ITEMS = 8
#: H399 — in-flight calls whose latest heartbeat row is tracked for coalescing. A call
#: keeps at most one ``tool_heartbeat`` row in the ring (each beat replaces the last),
#: so a long call cannot push the real trail out of it; past this many concurrent
#: calls the oldest tracked beat is simply no longer coalesced.
MAX_TRACKED_HEARTBEATS = 64


def _bounded_value(value: Any) -> Any:
    """One event field, cut to a size a casual reader can take in.

    Scalars pass through; a string is cut; a list becomes a short list of cut strings;
    anything else becomes its type name rather than a repr, because a repr is exactly
    how a tool's arguments would leak into a surface that promises not to carry them.
    """
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return value[:MAX_VALUE_CHARS]
    if isinstance(value, (list, tuple)):
        return [str(item)[:MAX_VALUE_CHARS] for item in list(value)[:MAX_LIST_ITEMS]]
    return type(value).__name__


def _bounded(event: Any) -> dict[str, Any]:
    if not isinstance(event, dict):
        return {"event": "malformed", "kind": type(event).__name__}
    out: dict[str, Any] = {}
    for key, value in list(event.items())[:MAX_KEYS]:
        out[str(key)[:MAX_VALUE_CHARS]] = _bounded_value(value)
    return out


class ToolEventLog:
    """Bounded, thread-safe. The runtime hands events over from a worker thread."""

    def __init__(self, max_events: int = MAX_EVENTS, *, outcomes: Any = None) -> None:
        self._outcomes = outcomes       # H047 — counts how calls ended, by day, on disk
        self._started = datetime.now(UTC)
        self._events: deque[dict[str, Any]] = deque(maxlen=max(1, int(max_events)))
        self._counts: Counter[str] = Counter()
        self._seq = 0
        self._lock = threading.Lock()
        # H399 — (agent_id, call_id) → the call's heartbeat row still in the ring.
        self._beats: dict[tuple[Any, Any], dict[str, Any]] = {}

    def record(self, event: Any) -> None:
        """Append one event. Never raises: an observability sink that can break a turn
        is worse than a missing line (the runtime swallows a raising sink, but it also
        stops using it, so this must simply not raise)."""
        try:
            row = _bounded(event)
        except Exception:
            row = {"event": "malformed"}
        with self._lock:
            self._seq += 1
            row["seq"] = self._seq
            row["at"] = datetime.now(UTC).isoformat()
            self._coalesce_heartbeat(row)
            self._events.append(row)
            self._counts[str(row.get("event", "unknown"))] += 1
        self._counted(row)
        self._observed(row)
        self._traced(row)
        self._live(row)

    def _counted(self, row: dict[str, Any]) -> None:
        if self._outcomes is None:
            return
        try:
            self._outcomes.count(row)
        except Exception:
            logger.warning("the end of a tool call could not be counted", exc_info=True)

    @staticmethod
    def _live(row: dict[str, Any]) -> None:
        try:
            from agents.core.turn_events import note_tool

            note_tool({key: row[key] for key in LIVE_FIELDS if key in row})     # H194
        except Exception:
            logger.debug("a turn's own record missed a tool event", exc_info=True)
        listeners = _turn_listeners.get()
        if not listeners:
            return
        live = {key: row[key] for key in LIVE_FIELDS if key in row}
        places, call = _turn_places.get(), (row.get("agent_id"), row.get("call_id"))
        if places:
            live |= places.get(call, {})
            if row.get("event") in ("tool_result", "tool_failed"):
                places.pop(call, None)              # a server may give the next call the same id
        for callback in list(listeners):
            try:
                callback(dict(live))
            except Exception:
                logger.debug("turn tool listener failed; dropped", exc_info=True)
                with suppress(ValueError):
                    listeners.remove(callback)

    @staticmethod
    def _traced(row: dict[str, Any]) -> None:
        """G18 (H401): when the event belongs to a delegated sub-agent (its context carries
        the child's transcript), the bounded row also joins that child's live transcript —
        its ``tool_trace``. The call id links it to this log and the audit trail."""
        try:
            from agents.core.subagents import trace_tool_event

            trace_tool_event(dict(row))
        except Exception:
            logger.debug("sub-agent tool trace failed", exc_info=True)

    def _coalesce_heartbeat(self, row: dict[str, Any]) -> None:
        """H399 — keep one heartbeat row per in-flight call. Called under the lock.

        A beat replaces the same call's previous beat (the latest elapsed time is the
        only news a beat carries), so however long a call runs it holds one slot of
        the ring, and the trail's ``tool_result_untrusted``, ``tool_failed`` and
        loop-breaker rows are never evicted by "still running". The call's terminal
        event stops tracking it, leaving its last beat as the record of how long it
        ran. Counts still see every beat.
        """
        event = row.get("event")
        key = (row.get("agent_id"), row.get("call_id"))
        if event in {"tool_result", "tool_failed"}:
            self._beats.pop(key, None)
            return
        if event != "tool_heartbeat":
            return
        previous = self._beats.pop(key, None)
        if previous is not None:
            for index, existing in enumerate(self._events):
                if existing is previous:
                    del self._events[index]
                    break
        while len(self._beats) >= MAX_TRACKED_HEARTBEATS:
            self._beats.pop(next(iter(self._beats)))
        self._beats[key] = row

    @staticmethod
    def _observed(row: dict[str, Any]) -> None:
        """Tell watching extensions a tool call finished.

        The fan-out lives here rather than in the tool loop because this is already
        the one place every tool event lands, it is already bounded, and it already
        promises never to raise — so an extension observer costs the hot path a
        dict lookup and a None check. Only the terminal pair is forwarded, and only
        the two fields `_bounded` has already cut: the tool's name and its status.
        Arguments and results are not omitted here, they never reached this store.
        """
        event = row.get("event")
        if event not in {"tool_result", "tool_failed"}:
            return
        try:
            from agents.core.extensions.events import EXTENSION_EVENTS

            EXTENSION_EVENTS.emit("tool.completed", tool=row.get("tool"),
                                  status=row.get("status"))
        except Exception:
            # Observability must never break the turn it observes — but a failure
            # that leaves no trace at all is the thing this module exists to stop,
            # so it goes to the log rather than into a bare `pass`.
            logger.debug("extension event fan-out failed", exc_info=True)

    def snapshot(self, limit: int = 100) -> list[dict[str, Any]]:
        """The most recent events, newest last (reading order for a trail)."""
        bound = max(1, min(int(limit or 1), MAX_EVENTS))
        with self._lock:
            rows = list(self._events)[-bound:]
        return [dict(row) for row in rows]

    def counts(self) -> dict[str, int]:
        """Per-event-name totals since boot. Monotonic: they survive ring eviction, so
        "did the fence ever fire" has an answer even after the buffer has turned over."""
        with self._lock:
            return dict(self._counts)

    def health(self) -> dict[str, Any]:
        """What this trail holds of what it was given, and since when."""
        with self._lock:
            return {"since": self._started.isoformat(timespec="seconds"), "kept": len(self._events),
                    "seen": self._seq, "limit": self._events.maxlen,
                    "last": self._events[-1]["at"] if self._events else None}

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
            self._counts.clear()
            self._beats.clear()
            self._seq = 0


#: The process-wide log. One per process, like the egress monitor next door.
TOOL_EVENTS = ToolEventLog(outcomes=TOOL_STATS)
