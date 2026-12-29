"""A discussion between the agents of a room that the hub leads by itself (H656).

The owner starts one with a topic and its limits. From then on no client is needed: the hub gives each agent its
turn, in the order they were named, writes what it says in the room and ends the discussion when the turns or the
time are used up, when a whole round had nothing to add or no agent answered, or when the owner stops it. Whoever
opens the room later reads it there.

* **The log decides** (``room_discussion_state``). A hub that starts again finds the discussion in the room and goes
  on. The turn that was cut off is noted as interrupted and not run again: its tools may have done something.
* **One holder per turn.** :meth:`RoomStore.take_turn` gives a turn to one driver. Its answer is written only while
  the turn is still its own, so nothing follows the entry that ends the discussion, however late a model answers.
* **Never by itself.** Only the owner starts one. The guards of all work nobody watches are asked before each turn
  (the kill switch, plan mode, approval mode ``off``) or during it (the emergency stop), and end the discussion.
* **On this computer.** The turns use a local model only, so what a private agent says reaches no cloud.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import time
import uuid
from types import SimpleNamespace
from typing import Any

from . import agent_overrides, estop, room_turns, safe_mode
from . import room_discussion_state as talk
from .autonomy import mode as approval_mode
from .rooms import RoomAuthorityError
from .web_helpers import logsafe

logger = logging.getLogger("jarvis.room_discussion")

JOB = "room-discussions"
SCAN_SECONDS = 5
#: How often a running turn is checked against a stop, the time and the emergency stop.
CHECK_SECONDS = 0.5
TURN_KIND = "room.discussion_turn"
#: What an agent reads of the room: its last messages, each cut, as much as fits.
READ_MESSAGES, READ_CHARS, MESSAGE_CHARS = 40, 24_000, 4_000

#: The task that drives each discussion of this process, by room and discussion, and who holds a turn.
_driving: dict[tuple[str, str], asyncio.Task] = {}
_holders: dict[str, asyncio.Task] = {}


def _alive(task: asyncio.Task | None) -> bool:
    return task is not None and not task.done() and not task.get_loop().is_closed()


def _refused(why: str, detail: str, status: int = 409) -> RoomAuthorityError:
    return RoomAuthorityError(why, status=status, detail=detail)


# ── starting and stopping ────────────────────────────────────────────────────


def _speakers(orch: Any, room: dict, asked: list[str] | None) -> list[str]:
    from .llm.hybrid_router import CLOUD_ONLY_AGENTS

    names = [str(name).strip().lower() for name in (asked or room["agents"])]
    if len(set(names)) != len(names) or not talk.MIN_AGENTS <= len(names) <= talk.MAX_AGENTS:
        raise _refused("choose_agents", f"name {talk.MIN_AGENTS} to {talk.MAX_AGENTS} different agents", 422)
    members = {str(name).lower() for name in room["agents"]}
    for name in names:
        if members and name not in members:
            raise _refused("not_in_the_room", f"{name} is not in this room", 422)
        if name not in orch.agents:
            raise _refused("unknown_agent", f"there is no agent {name} on this hub", 422)
        if name in CLOUD_ONLY_AGENTS:
            raise _refused("cloud_agent", f"{name} answers only through a cloud model, and a discussion stays on this computer", 422)
        if off := agent_overrides.refusal_here(orch, name, "room"):
            raise _refused("agent_off", off, 422)
    return names


async def start(orch: Any, store: Any, room_id: str, *, topic: str, agents: list[str] | None, max_turns: int,
                max_seconds: int, by: str, request: str = "") -> dict[str, Any] | None:
    """Start a discussion for *by*. ``{"discussion", "repeated"}``; None without the room. Raises
    :class:`RoomAuthorityError` with the reason when it may not start."""
    from .session_heartbeat import scheduler_running

    room = await asyncio.to_thread(store.get, room_id)
    if room is None:
        return None
    if known := await asyncio.to_thread(store.discussion_asked, room_id, request, topic):
        return {"discussion": known, "repeated": True}
    await asyncio.to_thread(store.require_authority, room_id)
    names = _speakers(orch, room, agents)
    if safe_mode.enabled():
        raise _refused("safe_mode", "agents hold no discussion in safe mode")
    if not scheduler_running(orch, JOB):
        raise _refused("no_scheduler", "the hub's scheduler does not run, so nothing would lead the discussion")
    for name in names:
        if why := _stopped_by(orch, room_id, name, turn=0, max_turns=max_turns, since=time.time(), seconds=max_seconds):
            raise _refused("not_allowed_now", why)
    out = await asyncio.to_thread(store.start_discussion, room_id, topic=topic, agents=names, max_turns=max_turns,
                                  max_seconds=max_seconds, by=by, request=request)
    if out is None:
        return None
    discussion, new = out
    if new:
        _lead(orch, store, room_id, discussion["id"])
    return {"discussion": discussion, "repeated": not new}


async def stop(store: Any, room_id: str, *, by: str) -> bool:
    """End the room's discussion, and the turn that is being taken. Whether one ran."""
    running = await asyncio.to_thread(store.discussion, room_id)
    if running is None or not await asyncio.to_thread(store.end_discussion, room_id, running["id"], reason="stopped", by=by):
        return False
    await leave(room_id)
    return True


async def leave(room_id: str | None = None) -> None:
    """End the turns of the room's discussion in this process; what the room says about it is the caller's. Without a
    room: of every discussion, before a hub that stops closes its model. A turn that failed because of that would
    count as an agent without an answer; one that is cut off is noted by the next hub, and the discussion goes on."""
    here = asyncio.get_running_loop()
    tasks = [task for (room, _ident), task in list(_driving.items())
             if room_id in (None, room) and _alive(task) and task.get_loop() is here]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.wait(tasks, timeout=1)


async def scan(orch: Any) -> None:
    """The hub's scheduler job: lead each discussion that nobody in this process leads, as after a restart."""
    store = getattr(orch, "rooms", None)
    if store is None:
        return
    for room_id, ident in await asyncio.to_thread(store.discussions_running):
        if safe_mode.enabled():
            await _end(store, room_id, ident, "refused", "the hub was started in safe mode")
        else:
            _lead(orch, store, room_id, ident)


# ── leading one ──────────────────────────────────────────────────────────────


def _lead(orch: Any, store: Any, room_id: str, ident: str) -> None:
    key = (room_id, ident)
    if _alive(_driving.get(key)):
        return
    # Nothing of the request that started it belongs to the turns: neither its caller nor its limits.
    task = contextvars.Context().run(asyncio.get_running_loop().create_task, _drive(orch, store, room_id, ident))
    _driving[key] = task
    task.add_done_callback(lambda done: _driving.pop(key, None) if _driving.get(key) is done else None)


async def _end(store: Any, room_id: str, ident: str, reason: str, detail: str = "") -> None:
    try:
        await asyncio.to_thread(store.end_discussion, room_id, ident, reason=reason, detail=detail)
    except RoomAuthorityError:
        logger.info("a discussion ended in a room that another hub took over")


def _stopped_by(orch: Any, room_id: str, agent: str, *, turn: int, max_turns: int, since: float, seconds: int) -> str:
    """Why this turn may not run now, or ""."""
    from .session_loops import tick_decision

    if estop.get_state() is not None:
        return "the emergency stop is active"
    with approval_mode.room_scope(room_id):
        allowed, reason = tick_decision(
            orch, _session(room_id, "", agent), SimpleNamespace(max_ticks=max_turns, ticks_fired=turn), agent=agent,
            budget_since=since, wall_seconds=seconds + 60, kind=TURN_KIND)       # the state ends it before this budget
    return "" if allowed else reason or "a guard of this hub refused it"


async def _drive(orch: Any, store: Any, room_id: str, ident: str) -> None:
    holder, agents = uuid.uuid4().hex, (store.discussion(room_id, ident) or {}).get("agents", [])
    _holders[holder] = asyncio.current_task()
    try:
        alive = {name for name, task in list(_holders.items()) if _alive(task)}
        if not await asyncio.to_thread(store.adopt_discussion, room_id, ident, alive):
            return
        while (now := await asyncio.to_thread(store.discussion, room_id, ident)) and now["running"]:
            step = await asyncio.to_thread(store.next_turn, room_id, ident, now=time.time())
            if isinstance(step, talk.Speak) and (why := _stopped_by(
                    orch, room_id, step.agent, turn=now["turn"], max_turns=now["max_turns"], since=now["started_at"],
                    seconds=now["max_seconds"])):
                await _end(store, room_id, ident, "refused", why)
                return
            step = await asyncio.to_thread(store.take_turn, room_id, ident, holder, now=time.time())
            if step is None or not await _turn(orch, store, room_id, now, step, holder):
                return
    except RoomAuthorityError:
        logger.info("a discussion was left: another hub holds its room now")
    except Exception:
        # Its turn stays open, and the next scan notes it as interrupted and goes on.
        logger.warning("a discussion could not go on (room=%s)", logsafe(room_id), exc_info=True)
    finally:
        _holders.pop(holder, None)
        if not (store.discussion(room_id, ident) or {}).get("running"):
            _put_away(orch, room_id, ident, agents)


def _put_away(orch: Any, room_id: str, ident: str, agents: list[str]) -> None:
    """What was said is in the room. The conversation each agent had of its own for it goes to the archived chats."""
    try:
        for agent in agents:
            orch.checkpoints.set_archived(_session(room_id, ident, agent), True)
    except Exception:  # noqa: BLE001 -- they stay in the list of chats
        logger.warning("the agents' own conversations of a discussion could not be archived", exc_info=True)


async def _turn(orch: Any, store: Any, room_id: str, now: dict[str, Any], step: talk.Speak, holder: str) -> bool:
    """One agent's turn. Whether the discussion goes on."""
    ident = now["id"]
    room, history = await asyncio.to_thread(lambda: (store.get(room_id), store.history(room_id, READ_MESSAGES)))
    prompt, said = brief(room or {}, now, step, history)

    def record(**call: Any) -> Any:
        return store.add_tool_result(room_id, **call, held=(ident, holder))

    work = asyncio.create_task(room_turns.speak(
        orch, room_id, step.agent, prompt, said, session_id=_session(room_id, ident, step.agent), record=record))
    try:
        while not work.done():
            await asyncio.wait({work}, timeout=max(0.01, min(CHECK_SECONDS, now["ends_by"] - time.time())))
            if work.done():
                break
            if not await asyncio.to_thread(store.holds_turn, room_id, ident, holder):
                return False                                    # stopped, deleted, or taken over
            if estop.get_state() is not None:
                await _end(store, room_id, ident, "refused", "the emergency stop is active")
                return False
            if time.time() >= now["ends_by"]:
                await _end(store, room_id, ident, "time")
                return False
        try:
            reply = await work
            outcome = {"outcome": talk.PASSED} if _nothing_to_add(reply) else {"outcome": talk.SPOKE, "text": reply}
        except room_turns.NoAnswer as exc:
            outcome = {"outcome": talk.FAILED, "detail": str(exc)}
        return await asyncio.to_thread(store.settle_turn, room_id, ident, holder, **outcome)
    finally:
        if not work.done():
            work.cancel()
            await asyncio.wait({work}, timeout=1)


# ── what an agent reads ──────────────────────────────────────────────────────


def _session(room_id: str, ident: str, agent: str) -> str:
    """The conversation an agent has of its own for one discussion: never the owner's."""
    return "room-" + hashlib.sha256(f"{room_id}\0{ident}\0{agent}".encode()).hexdigest()[:24]


def _nothing_to_add(reply: str) -> bool:
    return reply.strip().strip("\"'`*_[]().!").upper() == "PASS"


def brief(room: dict[str, Any], now: dict[str, Any], step: talk.Speak, history: list[dict]) -> tuple[str, str]:
    """``(what the agent is asked, what was said in the room)``, from the room alone."""
    rows, left = [], READ_CHARS
    for row in reversed([row for row in history if row.get("role") in ("user", "assistant")]):
        text = str(row["text"])
        text = text if len(text) <= MESSAGE_CHARS else text[:MESSAGE_CHARS] + " [cut here]"
        if len(text) > left:
            break
        left -= len(text)
        who = row["agent"] if row["agent"] else "a person" if row["role"] == "user" else "the hub"
        rows.append({"who": who, "said": text})
    described = f"[Room: {room.get('name', '')}]\n{room['description']}\n\n" if (room.get("description") or "").strip() else ""
    prompt = (
        f"{described}The owner asks the agents of this room to discuss the following among themselves:\n\n{now['topic']}\n\n"
        f"They speak in this order: {', '.join(now['agents'])}. This is turn {step.turn} of {now['max_turns']}, and it is yours, "
        f"{step.agent}. What was said in the room so far is attached. Take up what the others said and say what you have to add, "
        "in a few sentences and only for yourself. If you have nothing new to add, answer with the one word PASS.")
    return prompt, json.dumps(rows[::-1], ensure_ascii=False, indent=1)


__all__ = ["JOB", "SCAN_SECONDS", "TURN_KIND", "brief", "leave", "scan", "start", "stop"]
