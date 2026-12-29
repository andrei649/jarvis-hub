"""What a discussion between the agents of a room is, read from the room's log (H656).

The log is the source of truth. :func:`fold` adds one entry to the state and :func:`next_step` says what comes
next from the state and the time alone, so a hub that starts again reads the log and goes on; it does not resume
anything it remembered. The room keeps the state beside its log (``RoomStore``), so nothing is replayed for each
turn. A page from another hub may hold anything in an entry: it is cut, and what makes no sense changes nothing.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

KIND = "discussion"
MIN_TURNS, MAX_TURNS, DEFAULT_TURNS = 2, 24, 8
MIN_SECONDS, MAX_SECONDS, DEFAULT_SECONDS = 30, 3600, 600
MIN_AGENTS, MAX_AGENTS = 2, 8
TOPIC_CHARS = 2000
_DETAIL_CHARS, _NAME_CHARS = 300, 80

#: How a claimed turn can end. ``interrupted``: the hub stopped during it. It is not run again.
SPOKE, PASSED, FAILED, INTERRUPTED = "spoke", "passed", "failed", "interrupted"
OUTCOMES = frozenset({SPOKE, PASSED, FAILED, INTERRUPTED})


@dataclass(frozen=True)
class Speak:
    turn: int
    agent: str


@dataclass(frozen=True)
class End:
    """``turns`` or ``time`` used up, ``nothing_more`` to say, ``no_answers`` from anybody, ``moved``: another
    claim on the room is newer than the one the discussion was started under. The hub adds ``stopped`` (by the
    owner) and ``refused`` (by a guard that stops all work nobody watches)."""

    reason: str


def _began(said: dict, entry: dict) -> dict[str, Any] | None:
    names, turns, seconds, ident = (said.get(key) for key in ("agents", "max_turns", "max_seconds", "id"))
    if (not isinstance(ident, str) or not ident or not isinstance(names, list)
            or not MIN_AGENTS <= len(names) <= MAX_AGENTS or not all(isinstance(name, str) for name in names)
            or type(turns) is not int or not MIN_TURNS <= turns <= MAX_TURNS
            or type(seconds) is not int or not MIN_SECONDS <= seconds <= MAX_SECONDS):
        return None
    return {"id": ident[:_NAME_CHARS], "topic": str(said.get("topic") or "")[:TOPIC_CHARS],
            "agents": [name[:_NAME_CHARS] for name in names], "max_turns": turns, "max_seconds": seconds,
            "request": str(said.get("request") or "")[:_NAME_CHARS], "started_by": str(said.get("by") or "")[:_NAME_CHARS],
            "started_at": float(entry["ts"]), "seq": int(entry["seq"]), "epoch": int(entry["epoch"]),
            "running": True, "turn": 0, "open": None, "replies": 0, "quiet": 0, "failed": 0,
            "reason": "", "detail": "", "ended_by": "", "ended_at": None}


def fold(state: dict[str, Any] | None, entry: dict[str, Any]) -> dict[str, Any] | None:
    """The state after *entry* of the log."""
    if entry.get("kind") != KIND:
        return state
    try:
        said = json.loads(entry["text"])
    except (ValueError, RecursionError):
        return state
    if not isinstance(said, dict):
        return state
    what = said.get("what")
    if what == "started":
        return _began(said, entry) or state
    if state is None or not state["running"] or said.get("id") != state["id"]:
        return state
    if what == "ended":
        reason = str(said.get("reason") or "")[:_NAME_CHARS]
        why = said.get("detail") or (state["detail"] if reason == "no_answers" else "")
        return {**state, "running": False, "open": None, "reason": reason, "detail": str(why)[:_DETAIL_CHARS],
                "ended_by": str(said.get("by") or "")[:_NAME_CHARS], "ended_at": float(entry["ts"])}
    turn, held = said.get("turn"), state["open"]
    if what == "turn" and held is None and turn == state["turn"] + 1:
        return {**state, "turn": turn, "open": {"turn": turn, "agent": str(entry.get("agent") or "")[:_NAME_CHARS]}}
    if what not in OUTCOMES or held is None or held["turn"] != turn:
        return state
    state = {**state, "open": None}
    if what == SPOKE:
        return {**state, "replies": state["replies"] + 1, "quiet": 0, "failed": 0, "detail": ""}
    if what == INTERRUPTED:                  # says nothing about whether the agents have more to say
        return state
    failed = what == FAILED
    return {**state, "quiet": state["quiet"] + 1, "failed": state["failed"] + failed,
            "detail": str(said.get("detail") or "")[:_DETAIL_CHARS] if failed else state["detail"]}


def replay(entries: Iterable[dict[str, Any]], *, request: str = "") -> dict[str, Any] | None:
    """The latest discussion of a log, or the one that was started with *request*."""
    state = None
    for entry in entries:
        after = fold(state, entry)
        if request and state is not None and state["request"] == request and after is not None and after["id"] != state["id"]:
            return state
        state = after
    return state if state is None or not request or state["request"] == request else None


def ends_by(state: dict[str, Any]) -> float:
    return state["started_at"] + state["max_seconds"]


def next_step(state: dict[str, Any] | None, *, epoch: int, now: float) -> Speak | End | None:
    """Who speaks next, or why nobody does. ``None``: nothing runs, or a turn is still being taken."""
    if state is None or not state["running"]:
        return None
    if state["epoch"] != epoch:
        return End("moved")
    if state["open"] is not None:
        return None
    if state["turn"] >= state["max_turns"]:
        return End("turns")
    if state["quiet"] >= len(state["agents"]):
        return End("no_answers" if state["failed"] == state["quiet"] else "nothing_more")
    if now >= ends_by(state):
        return End("time")
    return Speak(state["turn"] + 1, state["agents"][state["turn"] % len(state["agents"])])


def view(state: dict[str, Any] | None) -> dict[str, Any] | None:
    """The state as a page shows it."""
    if state is None:
        return None
    shown = {key: state[key] for key in ("id", "topic", "agents", "turn", "max_turns", "max_seconds", "replies",
                                         "started_by", "started_at", "running", "reason", "detail", "ended_by", "ended_at")}
    return {**shown, "ends_by": ends_by(state), "speaking": state["open"]["agent"] if state["open"] else ""}


__all__ = ["DEFAULT_SECONDS", "DEFAULT_TURNS", "End", "FAILED", "INTERRUPTED", "KIND", "MAX_AGENTS", "MAX_SECONDS",
           "MAX_TURNS", "MIN_AGENTS", "MIN_SECONDS", "MIN_TURNS", "OUTCOMES", "PASSED", "SPOKE", "Speak", "TOPIC_CHARS",
           "ends_by", "fold", "next_step", "replay", "view"]
