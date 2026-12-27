"""monitoring.py — is the measuring itself working? (H047)

Hermes has ``hermes monitoring status`` for its export of health data. Nerva exports none: what
it measures stays on this computer. This says, for each record the insights and the monitor
pages are read from, whether it is being kept, since when, when it was last written, and why
not when it is not. It reads and counts; it repairs nothing and calls nobody.

``status`` of a record is ``ok``, ``degraded`` (it exists and some of it is lost, unreadable or
late; ``detail`` says what and what to do) or ``off`` (this hub does not keep it). The whole is
``degraded`` when any record is.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger("jarvis.monitoring")

#: The computer's memory and disks are read every minute; three missed readings is a watch that stopped.
WATCH_LATE = 200.0


def _iso(epoch: float | None) -> str | None:
    return None if epoch is None else datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds")


def _row(name: str, *, kept: str, since: Any = None, last: Any = None, problem: str | None = None,
         detail: str = "", status: str | None = None) -> dict[str, Any]:
    return {"name": name, "status": status or ("degraded" if problem else "ok"), "kept": kept, "since": since,
            "last": last, "detail": problem or detail}


def _cost_ledger(orch) -> dict[str, Any]:
    from agents.core import cost_tracker

    found = cost_tracker.ledger_health()
    problem = None if found["ok"] else (
        "cost_usage.json in the data folder could not be read or written, so model use is not counted. "
        "Repair it or move it away, then restart the hub")
    return _row("cost_ledger", kept="disk", since=found["since"], last=_iso(found["last_write"]), problem=problem)


def _tool_outcomes(orch) -> dict[str, Any]:
    from agents.core.observability.tool_stats import TOOL_STATS

    found = TOOL_STATS.health()
    waiting = f". Calls counted only in memory until then: {found['unsaved']}" if found["unsaved"] else ""
    return _row("tool_outcomes", kept="disk", since=found["since"], last=found["last_write"],
                problem=found["error"] and f"{found['error']}{waiting}",
                detail="" if found["since"] else "No tool call ended yet")


def _size_comparison(orch) -> dict[str, Any]:
    from agents.core.token_calibration import CALIBRATION

    found, _unsaved, error = CALIBRATION.state()
    pairs = [pair[2] for row in found["models"].values() for pair in row["pairs"]]
    return _row("size_comparison", kept="disk", since=_iso(min(pairs, default=None)), last=_iso(max(pairs, default=None)),
                problem=error, detail=f"The newest requests of {len(found['models'])} models" if pairs else "No request was compared yet")


def _run_history(orch) -> dict[str, Any]:
    history = orch.run_history
    if history is None:
        return _row("run_history", kept="disk", problem="It did not start; the hub's log says why")
    times = [row["ts"] for runs in list(history._runs.values()) for row in list(runs)]
    problem = None
    if history.path is not None and history.path.exists():
        try:
            json.loads(history.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problem = f"{history.path.name} in the data folder cannot be read ({type(exc).__name__}); the next run replaces it"
    return _row("run_history", kept="disk", since=_iso(min(times, default=None)), last=_iso(max(times, default=None)),
                problem=problem, detail=f"The newest {history.max_per_agent} runs of each agent")


def _egress_ledger(orch) -> dict[str, Any]:
    from agents.core.observability.egress_monitor import EGRESS_MONITOR

    ledger = EGRESS_MONITOR.snapshot(limit=1)
    recent, ledger = ledger["recent"], ledger["ledger"]
    problem = None
    if not ledger["persistent"] or ledger["error"] or ledger["unsaved_events"]:
        problem = (f"{ledger['error'] or 'It is not kept on disk'}. "
                   f"{ledger['unsaved_events']} connections are only in memory")
    return _row("network_ledger", kept="disk", since=ledger["since"], last=recent[0]["ts"] if recent else None, problem=problem)


def _tool_trail(orch) -> dict[str, Any]:
    from agents.core.observability.tool_events import TOOL_EVENTS

    found = TOOL_EVENTS.health()
    return _row("tool_trail", kept="memory", since=found["since"], last=found["last"],
                detail=f"{found['kept']} of {found['seen']} events, at most {found['limit']}; empty after a restart")


def _traces(orch) -> dict[str, Any]:
    tracer = getattr(orch, "tracer", None)
    if tracer is None:
        return _row("traces", kept="memory", problem="It did not start; the hub's log says why")
    newest = tracer.list(limit=1)
    with tracer._lock:
        kept, limit = len(tracer._buf), tracer._buf.maxlen
    return _row("traces", kept="memory", last=_iso(newest[0]["ts"]) if newest else None,
                detail=f"{kept} turns, at most {limit}; empty after a restart")


def _computer_watch(orch) -> dict[str, Any]:
    from agents.core import resource_pressure
    from agents.core.observability.tool_events import TOOL_EVENTS

    sampled = resource_pressure.monitor().sampled_at
    started = datetime.fromisoformat(TOOL_EVENTS.health()["since"]).timestamp()     # when this hub's code was loaded
    late = time.time() - (sampled or started) > WATCH_LATE
    return _row("computer_watch", kept="memory", last=_iso(sampled), detail="Memory and disk space, once a minute",
                problem="Memory and disks are no longer read every minute; the scheduler may be stopped" if late else None)


def _parts(orch) -> dict[str, Any]:
    registry = getattr(orch, "components", None)
    if registry is None:
        return _row("hub_parts", kept="memory", problem="The list of the hub's parts is missing")
    failed = registry.failed()
    return _row("hub_parts", kept="memory", detail=f"{len(registry.health())} parts started",
                problem=f"Not started: {', '.join(failed)}. The hub's log says why" if failed else None)


_SOURCES = {"cost_ledger": _cost_ledger, "tool_outcomes": _tool_outcomes, "size_comparison": _size_comparison, "run_history": _run_history,
            "network_ledger": _egress_ledger, "tool_trail": _tool_trail, "traces": _traces,
            "computer_watch": _computer_watch, "hub_parts": _parts}


def monitoring(orch) -> dict[str, Any]:
    """The state of every record (module doc). It reads files: call it in a worker thread."""
    rows = []
    for name, look in _SOURCES.items():
        try:
            rows.append(look(orch))
        except Exception as exc:
            logger.warning("monitoring: %s could not be checked", name, exc_info=True)
            rows.append(_row(name, kept="", problem=f"It could not be checked ({type(exc).__name__}); the hub's log says why"))
    return {"status": "degraded" if any(row["status"] == "degraded" for row in rows) else "ok",
            "exported": False, "records": rows}


__all__ = ["monitoring"]
