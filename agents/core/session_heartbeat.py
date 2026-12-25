"""One bounded, idle-only owner instruction per durable conversation."""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sqlite3
from contextlib import AsyncExitStack, nullcontext
from time import time as now
from types import SimpleNamespace

from . import estop, safe_mode, session_background_store
from .session_continuation import identity, prepare_session
from .session_heartbeat_route import HeartbeatRefused, live_owner, owner_route
from .session_loops import (
    TICK_KIND,
    _deliver,
    _route_base,
    _session_busy,
    _touch_route,
    tick_decision,
)

logger = logging.getLogger(__name__)


def _read_or_change(cp, sid, instance, change=None):
    """Check identity and revision inside the same transaction as each write."""
    if getattr(cp, "_conn", None) is None:
        raise HeartbeatRefused("Conversation storage is unavailable.", 503)
    with cp._lock, cp._conn as db:
        if change:
            db.execute("BEGIN IMMEDIATE")
        current = identity(db, sid)
        if not current:
            raise HeartbeatRefused("Open a saved conversation first.", 404)
        if instance is not None and current[1] != instance:
            raise HeartbeatRefused("The conversation was replaced. Reopen it.")
        row = db.execute("SELECT state FROM session_heartbeats WHERE session_id=? AND instance_id=?",
                         (sid, current[1])).fetchone()
        state = json.loads(row[0]) if row else None
        if change:
            state = change(state)
            if state is None:
                db.execute("DELETE FROM session_heartbeats WHERE session_id=?", (sid,))
            else:
                if state["status"] in {"active", "running"} and db.execute(
                    "SELECT json_extract(metadata,'$.archived_at') FROM sessions WHERE id=?", (sid,)
                ).fetchone()[0]:
                    raise HeartbeatRefused("Reopen the archived conversation before scheduling work.")
                state["revision"] = secrets.token_hex(16)
                db.execute("INSERT OR REPLACE INTO session_heartbeats VALUES (?,?,?)",
                           (sid, current[1], json.dumps(state)))
        return state


def _check_revision(state, revision):
    if (state and state["revision"]) != revision:
        raise HeartbeatRefused("This instruction changed. Refresh and review it again.")


def scheduler_running(orch, job="session-heartbeats"):
    scheduler = getattr(getattr(orch, "heartbeat_scheduler", None), "scheduler", None)
    return bool(not safe_mode.enabled() and scheduler and scheduler.running and scheduler.get_job(job))


def validate_instruction(orch, prompt, agent):
    if (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 2000
            or prompt.lstrip().startswith("/")):
        raise HeartbeatRefused("Enter a plain instruction of 1–2000 characters.", 422)
    if not isinstance(agent, str) or agent not in orch.agents or agent == "athena":
        raise HeartbeatRefused("Choose an available agent that can use a local model.", 422)


async def control(orch, session_id, principal, *, expected_session_instance, action="status",
                  revision=None, prompt=None, agent="jarvis", interval_seconds=None, limit=10, command=False):
    route = owner_route(principal)
    if not command and not expected_session_instance:
        raise HeartbeatRefused("Open a saved conversation first.", 422)
    cp = getattr(orch, "checkpoints", None)

    def verify(state):
        if state and state["route"] != route:
            raise HeartbeatRefused("Manage this instruction in its original conversation.", 403)

    def change(state):
        verify(state)
        if not command:
            _check_revision(state, revision)
        when = now()
        if action == "start":
            if state:
                raise HeartbeatRefused("Clear the existing instruction before starting another.")
            validate_instruction(orch, prompt, agent)
            if type(interval_seconds) is not int or not 60 <= interval_seconds <= 86400:
                raise HeartbeatRefused("Choose an interval from 60 seconds to one day.", 422)
            if type(limit) is not int or not 1 <= limit <= 100:
                raise HeartbeatRefused("Choose between 1 and 100 runs.", 422)
            return {
                "route": route, "channel": route["channel"], "prompt": prompt.strip(), "agent": agent,
                "interval_seconds": interval_seconds, "limit": limit, "runs": 0, "status": "active",
                "next_at": when + interval_seconds, "since": when, "last_started_at": None,
                "last_finished_at": None, "reason": "",
            }
        if not state:
            raise HeartbeatRefused("There is no recurring instruction here.")
        if action == "clear":
            return None
        if action == "pause" and state["status"] in {"active", "running"}:
            return dict(state, status="paused", reason="Paused by owner", next_at=None)
        if action == "resume" and state["status"] == "paused" and state["runs"] < state["limit"]:
            return dict(state, status="active", reason="", since=when, next_at=when + state["interval_seconds"])
        raise HeartbeatRefused("That action is unavailable. Check the current state and run limit.")

    try:
        if action == "status":
            state = await asyncio.to_thread(_read_or_change, cp, session_id, expected_session_instance)
            verify(state)
        elif action in {"pause", "clear"}:
            # Stop future runs even while a claimed turn holds the conversation.
            # Its final revision check preserves this newer owner decision.
            state = await asyncio.to_thread(_read_or_change, cp, session_id, expected_session_instance, change)
        else:
            async with orch.turn_lease(session_id) as held:
                if not held:
                    raise HeartbeatRefused("This conversation is busy. Try again after the turn.")
                if not orch.memory.conversation.persist:
                    raise HeartbeatRefused("Enable conversation saving before scheduling work.")
                if safe_mode.enabled():
                    raise HeartbeatRefused("Recurring work is unavailable in safe mode.")
                live_owner(orch, session_id, route)
                state = await asyncio.to_thread(_read_or_change, cp, session_id, expected_session_instance, change)
    except (sqlite3.Error, OSError, json.JSONDecodeError) as exc:
        raise HeartbeatRefused("Could not read or save the instruction. Check the conversation again.", 503) from exc
    public = {k: v for k, v in state.items() if k not in {"route", "since"}} if state else None
    return {"heartbeat": public, "scheduler_running": scheduler_running(orch)}


def _due(cp):
    if getattr(cp, "_conn", None) is None:
        return []
    with cp._lock:
        rows = cp._conn.execute(
            "SELECT h.session_id,h.instance_id,h.state FROM session_heartbeats h "
            "JOIN sessions s ON s.id=h.session_id AND s.instance_id=h.instance_id "
            "WHERE json_extract(h.state,'$.status')='active' AND json_extract(h.state,'$.next_at')<=? "
            "ORDER BY json_extract(h.state,'$.next_at')", (now(),)).fetchall()
    return [(sid, instance, json.loads(raw)) for sid, instance, raw in rows]


async def prepare_turn(orch, sid, route, agent, *, limit, runs, since, wall_seconds, kind=TICK_KIND):
    if estop.get_state() is not None:
        raise HeartbeatRefused("Emergency stop is active.")
    if agent not in orch.agents:
        raise HeartbeatRefused("The selected agent is unavailable.")
    if not orch.memory.conversation.persist:
        raise HeartbeatRefused("Conversation saving is disabled.")
    live_owner(orch, sid, route)
    async with orch.memory._lock:
        orch.memory._ensure_rewind_ready(sid, activate=False)
    await prepare_session(orch, sid)
    principal = live_owner(orch, sid, route)
    when = now()
    allowed, reason = tick_decision(
        orch, sid, SimpleNamespace(max_ticks=limit, ticks_fired=runs),
        now=when, agent=agent, budget_since=since,
        wall_seconds=wall_seconds, kind=kind,
    )
    if not allowed or estop.get_state() is not None:
        raise HeartbeatRefused(reason or "Emergency stop is active.")
    return principal, when


async def run_turn(orch, sid, state, principal, *, may_send=None, heading="", door="heartbeat"):
    """One local turn. On Telegram its reply is sent to the chat, unless *may_send* says the
    owner cancelled it in the meantime. *door* is what started it (``kernel.unattended``)."""
    from . import chat_cloud_history
    from .after_turn import settled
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
    from .turn_notices import open_turn_notices, reset_turn_notices, watch_saved_reply

    prompt, agent, channel = state["prompt"], state["agent"], state["channel"]
    web = (chat_cloud_history.web_turn(chat_cloud_history.WebTurn(prompt, sid, agent))
           if channel == "web" else nullcontext())
    token = bind_turn_principal(principal)
    notices, notice_token = open_turn_notices()
    try:
        with (hub_started(), child_turn_scope(sid), physical_local_scope(), web,
              watch_saved_reply(sid) as saved, local_turn.scope(),
              through_door(door)):      # H676
            reply = await orch.handle_input(prompt, channel=channel, session_id=sid, agent_override=agent)
            expected = local_turn.kept_reply(reply)
            await settled(orch, sid)            # H426: only a save that landed counts below
    finally:
        reset_turn_notices(notice_token)
        reset_turn_principal(token)
    if any(n["code"] in {"history_disk_full", "history_save_unconfirmed"} for n in notices):
        raise HeartbeatRefused("Could not confirm the saved reply. Check the conversation before resuming.")
    if reply in BANK_FIGURES_REPLIES:
        raise HeartbeatRefused(reply.removeprefix("⚠️ "))
    if not isinstance(reply, str) or not reply.strip() or is_failed_turn_reply(agent, reply.strip()):
        raise HeartbeatRefused("The local turn did not complete. Check the conversation and model.")
    if saved[sid] != expected:
        raise HeartbeatRefused("No matching saved reply was confirmed. Review the conversation before retrying.")
    if expected != reply and channel == "web":
        raise HeartbeatRefused(local_turn.NOT_SHOWN_REASON)     # the page reads the conversation
    if channel == "telegram":
        live_owner(orch, sid, state["route"])
        if may_send is not None and not await may_send():
            return
        if not await _deliver(orch, state["route"], heading + reply):
            raise HeartbeatRefused("Telegram delivery was not confirmed. Check before resuming.")
        _touch_route(orch, state["route"])


async def _tick(orch, sid, instance, state):
    route = state["route"]
    if _session_busy(orch, sid, route):
        return
    async with AsyncExitStack() as leases:
        # Match channel entry order. The first generation can itself be the route.
        base = _route_base(route)
        for key in dict.fromkeys((base or sid, sid)):
            if not await leases.enter_async_context(orch.turn_lease(key, idle_only=True)):
                return
        cp = orch.checkpoints

        async def update(**fields):
            def write(current):
                _check_revision(current, state["revision"])
                return dict(current, **fields)

            return await asyncio.to_thread(_read_or_change, cp, sid, instance, write)

        try:
            current = await asyncio.to_thread(_read_or_change, cp, sid, instance)
            _check_revision(current, state["revision"])
            principal, when = await prepare_turn(
                orch, sid, route, state["agent"], limit=state["limit"], runs=state["runs"],
                since=state["since"], wall_seconds=state["limit"] * state["interval_seconds"] + 86400,
            )
            # Commit before the turn can act. After an interrupted process the owner
            # can pause and review the counted attempt. Never silently replay it.
            state = await update(status="running", last_started_at=when, runs=state["runs"] + 1,
                                 next_at=None, reason="If interrupted, pause and review this attempt before resuming.")
            await run_turn(orch, sid, state, principal)
            if state["channel"] == "web":
                # A pause or clear during the turn supersedes the schedule, not its saved reply.
                await asyncio.to_thread(session_background_store.notify, cp, sid, instance)
        except HeartbeatRefused as exc:
            failure = str(exc)
        except Exception:
            logger.warning("Recurring conversation turn failed", exc_info=True)
            failure = "Check the conversation and local model before resuming."
        else:
            done = state["runs"] >= state["limit"]
            await update(status="done" if done else "active", last_finished_at=now(),
                         reason="Run limit reached" if done else "",
                         next_at=None if done else when + state["interval_seconds"])
            return
        await update(status="paused", reason=failure, next_at=None)
        if state["channel"] == "web":
            await asyncio.to_thread(session_background_store.notify, cp, sid, instance, "review")


async def scan(orch):
    """At most one attempt per due conversation per pass. Missed intervals coalesce."""
    try:
        rows = await asyncio.to_thread(_due, getattr(orch, "checkpoints", None))
    except Exception:
        logger.warning("Recurring conversation storage unavailable", exc_info=True)
        return
    if rows and safe_mode.enabled():
        safe_mode.note("owner_jobs")
        return
    for sid, instance, state in rows:
        try:
            await _tick(orch, sid, instance, state)
        except HeartbeatRefused:
            continue  # Another decision, deletion or replacement won the revision check.
        except Exception:
            logger.warning("Recurring conversation check failed", exc_info=True)
