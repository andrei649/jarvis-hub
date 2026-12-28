"""One message in a room and the answer an agent gives to it (H10.20), stopping or repeating it (H245), and the
turn an agent takes in a discussion the hub leads (H656)."""
from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import Any

from . import room_tool_log
from .autonomy import mode as approval_mode
from .llm_control import written_by_a_person
from .principal import read_by_a_room
from .web_helpers import logsafe

logger = logging.getLogger("jarvis.web")

STOPPED = "[stopped before an answer]"
FAILED = "[error: the agent could not process this message]"
#: The answers being written now, by room.
_running: dict[str, set[asyncio.Task]] = {}


async def say(orch: Any, store: Any, room_id: str, text: str, *, again: bool = False, session_id: str | None = None,
              answers: int | None = None) -> dict:
    """Keep *text* in the room, let an agent answer it, and keep the answer. *again*: the message is in the room
    already, and *answers* is its number. *session_id*: the conversation that the agent goes on with, of the member on
    another hub who wrote it. Raises ``rooms.RoomAuthorityError`` when another hub holds the room, also when it took it
    over meanwhile."""
    from . import agent_overrides
    from .turn_runtime import nothing_sent

    target = store.route(room_id, text)
    if target != "jarvis" and target not in (getattr(orch, "agents", None) or {}):
        # H202: a retired (or unknown) agent does not answer: the hub routes the message as
        # it routes one for Jarvis, so the reply is never stored or shown as that agent's.
        target = "jarvis"
    if again:
        store.require_authority(room_id)
    else:
        answers = (store.add_message(room_id, "user", text) or {}).get("seq")
    prompt = store.context_for(room_id) + text
    elsewhere = _read_elsewhere(orch, room_id)
    if elsewhere and session_id is None:
        # H278: not on the desktop's own conversation, whose words would be in the answer.
        session_id = "room-" + hashlib.sha256(str(room_id).encode()).hexdigest()[:24]
    off = agent_overrides.refusal_here(orch, target, "room")   # H260: the hub's words, not the agent's
    try:
        with room_tool_log.recording(lambda **call: store.add_tool_result(room_id, **call)), \
                approval_mode.room_scope(room_id), \
                read_by_a_room(elsewhere), \
                written_by_a_person(text):   # D18; H484: the room's approval floor; H278
            reply = off or await _stoppable(room_id, orch.handle_input(
                prompt, channel="room", agent_override=target if target != "jarvis" else None,
                **({"session_id": session_id} if session_id else {})))
    except asyncio.CancelledError:
        store.add_message(room_id, "assistant", STOPPED, agent="jarvis", answers=answers)
        raise
    except Exception as exc:  # noqa: BLE001
        # CWE-209: log the full detail server-side, never echo the raw exception
        # text (it can carry internal paths / stack info) back to the client.
        logger.warning("room handle_input failed (room=%s, agent=%s): %s", logsafe(room_id), logsafe(target), logsafe(exc))
        reply = FAILED
    if off or reply == STOPPED or nothing_sent(reply):
        target = "jarvis"
    kept = store.add_message(room_id, "assistant", reply, agent=target, answers=answers)
    return {"reply": reply, "agent": target, "mentioned": store.parse_mentions(text), "seq": (kept or {}).get("seq")}


class NoAnswer(Exception):
    """An agent's turn came to nothing. The text is the hub's own and may be shown."""


async def speak(orch: Any, room_id: str, agent: str, prompt: str, said: str, *, session_id: str, record: Any) -> str:
    """What *agent* says when it is its turn in the room's discussion. *said*, the room so far, is other agents'
    words: the turn reads it as content and is tainted by it, so no agent orders another. Like all work nobody
    watches it runs on a local model only, for the owner who started it. Raises :class:`NoAnswer`."""
    from . import context_refs
    from .action_origin import INBOUND_ACTION_ORIGIN, bind_action_origin, reset_action_origin
    from .commands import Principal
    from .kernel.unattended import through_door
    from .llm import local_turn
    from .llm.base import BANK_FIGURES_REPLIES
    from .llm.physical_local import physical_local_scope
    from .orchestrator import (
        bind_turn_principal,
        child_turn_scope,
        is_failed_turn_reply,
        reset_turn_principal,
    )
    from .session_runtime import hub_started
    from .turn_runtime import nothing_sent

    principal = bind_turn_principal(Principal(channel="web", admin=True))
    origin = bind_action_origin(INBOUND_ACTION_ORIGIN)
    read = context_refs.bind_attached(context_refs.with_room(prompt, room_id, said))
    try:
        with (room_tool_log.recording(record), approval_mode.room_scope(room_id),
              read_by_a_room(_read_elsewhere(orch, room_id)), hub_started(), child_turn_scope(session_id),
              physical_local_scope(), local_turn.scope(), through_door("discussion")):
            reply = await orch.handle_input(prompt, channel="room", session_id=session_id, agent_override=agent)
            kept = local_turn.kept_reply(reply) if isinstance(reply, str) else ""
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- the reason is for the log, not for the room
        logger.warning("a turn in a discussion failed (room=%s, agent=%s): %s", logsafe(room_id), logsafe(agent), logsafe(exc))
        raise NoAnswer("the local model could not be asked") from exc
    finally:
        context_refs.reset_attached(read)
        reset_action_origin(origin)
        reset_turn_principal(principal)
    if not kept.strip():
        raise NoAnswer("the answer was empty")
    if reply in BANK_FIGURES_REPLIES or nothing_sent(reply) or is_failed_turn_reply(agent, reply.strip()):
        # A marker in brackets repeats what the model's server or the exception said (CWE-209): that stays in the log.
        raise NoAnswer("the local model did not answer" if reply.lstrip().startswith("[") else reply.strip())
    return kept


def _read_elsewhere(orch: Any, room_id: str) -> bool:
    """H278 — whether somebody on another hub keeps a copy of the room, and reads its answers there."""
    shares = getattr(getattr(orch, "room_peers", None), "shares", None)
    return callable(shares) and shares(room_id)


async def _stoppable(room_id: str, turn: Any) -> str:
    task = asyncio.ensure_future(turn)
    running = _running.setdefault(room_id, set())
    running.add(task)
    try:
        await asyncio.wait({task})
        return STOPPED if task.cancelled() else task.result()
    finally:
        task.cancel()                      # the request went away, or the hub ends: so does its turn
        running.discard(task)
        if not running:
            _running.pop(room_id, None)


def stop(room_id: str) -> int:
    """End the answers being written in the room. How many there were."""
    stopping = [task for task in _running.get(room_id, ()) if task.cancel()]
    return len(stopping)


def last_asked(store: Any, room_id: str) -> str:
    """The last message a person wrote in the room, or ""."""
    return next((str(row["text"]) for row in reversed(store.history(room_id, 200)) if row.get("role") == "user"), "")


__all__ = ["NoAnswer", "last_asked", "say", "speak", "stop"]
