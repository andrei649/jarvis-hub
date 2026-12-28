"""One local background turn per saved desktop conversation."""
from __future__ import annotations

import asyncio
import logging
import sqlite3

from . import safe_mode
from . import session_background_store as store
from . import session_heartbeat as turns
from .session_continuation import current_instance
from .session_heartbeat_route import HeartbeatRefused

logger = logging.getLogger(__name__)
JOB = "chat-background"
CANCEL_CHECK_SECONDS = 1.0
_WEB = {"channel": "web", "sender": "", "chat": "", "scope": "dm"}


def available(orch):
    return turns.scheduler_running(orch, JOB)


async def change(orch, sid, instance, *, action, revision, prompt=None, agent="jarvis"):
    cp = orch.checkpoints
    if not instance:
        raise HeartbeatRefused("Reopen the saved conversation first.", 422)
    if action == "start":
        turns.validate_instruction(orch, prompt, agent)
        if not available(orch) or not orch.memory.conversation.persist:
            raise HeartbeatRefused("Background work requires a running scheduler and conversation saving.")
        return await asyncio.to_thread(store.start, cp, sid, instance, revision, prompt.strip(), agent)
    if action not in {"cancel", "dismiss"}:
        raise HeartbeatRefused("Unknown background action.", 422)
    operation = store.cancel if action == "cancel" else store.dismiss
    result = await asyncio.to_thread(operation, cp, sid, instance, revision)
    if action == "cancel":
        # Interrupt the local turn before acknowledging when possible. A different
        # hub process sees the durable cancellation at its next claim check.
        work = getattr(orch, "_background_turns", {}).get(revision)
        if work and work.get_loop() is asyncio.get_running_loop() and not work.done():
            work.cancel()
            await asyncio.wait({work}, timeout=1)
    return result


async def command(ctx):
    """The HTTP controls also work while the conversation is occupied."""
    if not ctx.principal.admin or ctx.principal.channel != "web" or ctx.principal.scope != "dm":
        return "Use background work in the owner's desktop Chat."
    orch, sid = ctx.orch, ctx.orch.session_id
    raw = ctx.args.strip()
    try:
        instance = await asyncio.to_thread(current_instance, orch.checkpoints, sid) if sid else None
        if not instance:
            return "Open a saved conversation before using /bg."
        current = (await asyncio.to_thread(store.list_items, orch.checkpoints, sid, instance))["current"]
        if current is None:
            return "The conversation changed. Reopen it before using /bg."
        task = current["task"]
        if raw and raw != "status":
            cancel = raw == "cancel"
            result = await change(orch, sid, instance, action="cancel" if cancel else "start",
                                  revision=task["revision"] if task else None, prompt=None if cancel else raw)
            task = result["task"]
        if not task:
            return "No background task here. Use /bg <instruction> for a local Jarvis turn. Tools may use the network."
        return (f"Background task {task['status']} ({task['agent']}). {task['reason']} "
                "Use /bg status or /bg cancel. While busy, use Background work in Chat. "
                "Tools may use the network. Cancellation cannot undo effects.")
    except HeartbeatRefused as exc:
        return f"Background work: {exc}"
    except (sqlite3.Error, OSError):
        return "Could not confirm background work. Check its status before trying again."


async def _run(orch, sid, instance, task):
    principal, _ = await turns.prepare_turn(
        orch, sid, _WEB, task["agent"], limit=1, runs=0, since=turns.now(), wall_seconds=86400,
    )
    if await asyncio.to_thread(store.is_running, orch.checkpoints, sid, instance, task["revision"]):
        await turns.run_turn(orch, sid, {**task, "channel": "web"}, principal)


async def _watch(orch, sid, instance, task):
    # The owner may cancel from another process. Only interrupt this exact claim.
    work = asyncio.create_task(_run(orch, sid, instance, task))
    active = orch.__dict__.setdefault("_background_turns", {})
    active[task["revision"]] = work
    try:
        while not work.done():
            done, _ = await asyncio.wait({work}, timeout=CANCEL_CHECK_SECONDS)
            if not done and not await asyncio.to_thread(
                store.is_running, orch.checkpoints, sid, instance, task["revision"]
            ):
                return False
        if work.cancelled() and not await asyncio.to_thread(
            store.is_running, orch.checkpoints, sid, instance, task["revision"]
        ):
            return False
        await work
        return True
    finally:
        active.pop(task["revision"], None)
        if not work.done():
            work.cancel()
        await asyncio.gather(work, return_exceptions=True)


async def _dispatch(orch, sid, instance, revision):
    cp = orch.checkpoints
    try:
        task = await asyncio.to_thread(store.claim, cp, sid, instance, revision)
        revision = task["revision"]
        if not await _watch(orch, sid, instance, task):
            return
        status, reason = "done", ""
    except asyncio.CancelledError:
        # A hard exit can also leave a running claim. Never replay that turn automatically.
        try:
            await asyncio.to_thread(store.finish, cp, sid, instance, revision, "interrupted",
                                    "Interrupted. Review the conversation and any external effects.")
        except (HeartbeatRefused, sqlite3.Error):
            logger.info("Background claim already changed or unavailable at shutdown")
        raise
    except HeartbeatRefused as exc:
        status, reason = "failed", str(exc)
    except Exception:
        logger.warning("Background turn could not finish", exc_info=True)
        status, reason = "failed", "Check the conversation and local model before trying again."
    # A concurrent cancellation or replacement wins this revision check.
    await asyncio.to_thread(store.finish, cp, sid, instance, revision, status, reason)


async def scan(orch):
    """Each scheduler slot takes one idle conversation, oldest first."""
    if safe_mode.enabled():
        return
    cp = getattr(orch, "checkpoints", None)
    if getattr(cp, "_conn", None) is None:
        return
    for sid, instance, revision in await asyncio.to_thread(store.due, cp):
        async with orch.turn_lease(sid, idle_only=True) as held:
            if not held:
                continue
            try:
                await _dispatch(orch, sid, instance, revision)
            except HeartbeatRefused:
                continue  # The claim changed or the conversation disappeared.
            return
