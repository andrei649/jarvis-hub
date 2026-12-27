"""One local background turn per saved conversation, started from desktop Chat or the
owner's Telegram DM. Its completion goes back to the conversation that started it."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
import uuid
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager

from . import safe_mode, subagent_delivery
from . import session_background_store as store
from . import session_heartbeat as turns
from .commands import BACKGROUND_CONTROLS, MESSAGE_ARRIVED
from .session_continuation import current_instance, prepare_session
from .session_heartbeat_route import HeartbeatRefused, live_owner, owner_route
from .session_loops import TICK_KIND, _address, _deliver, _route_base, _tick_principal

logger = logging.getLogger(__name__)
JOB = "chat-background"
CANCEL_CHECK_SECONDS = 1.0
#: A running claim says it is alive this often. One silent for LOST_SECONDS belonged to a
#: process that stopped: it is reported, never run again.
BEAT_SECONDS = 15.0
LOST_SECONDS = 120.0
FINISH_RETRY_SECONDS = (0.2, 1.0, 5.0)   # a busy store is asked again before the next check does it
#: Finished sub-agents wait this long for siblings that still run, so a fan-out ends in one
#: message. A notice nobody could deliver within a day is dropped; the result stays listed.
GATHER_SECONDS = 60.0
NOTICE_MAX_AGE = 86400.0
#: How often results are written into a conversation that refuses them, 90 s apart (their hold runs out).
DELIVERY_TRIES = 20
FINISHED = "Background task finished.\n\n"
DROPPED = "This background task was not started: /bg cancel arrived after it."
_WEB = {"channel": "web", "sender": "", "chat": "", "scope": "dm"}


def available(orch):
    return turns.scheduler_running(orch, JOB)


async def change(orch, sid, instance, *, action, revision, prompt=None, agent="jarvis", route=None):
    cp = orch.checkpoints
    if not instance:
        raise HeartbeatRefused("Reopen the saved conversation first.", 422)
    if action == "start":
        turns.validate_instruction(orch, prompt, agent)
        if not available(orch) or not orch.memory.conversation.persist:
            raise HeartbeatRefused("Background work requires a running scheduler and conversation saving.")
        if route and route["channel"] != "web":
            live_owner(orch, sid, route)
        return await asyncio.to_thread(store.start, cp, sid, instance, revision, prompt.strip(), agent, route)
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


def age(since):
    """How long ago *since* was, in the largest whole unit."""
    seconds = max(0, int(time.time() - float(since or 0)))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


async def _destination(orch, sid, instance, revision, telegram):
    try:
        route = await asyncio.to_thread(store.route_of, orch.checkpoints, sid, instance, revision)
    except HeartbeatRefused:
        return "It changed just now. Use /bg status."
    if not route:
        return "Its reply appears in Background work in desktop Chat."
    return "Its reply is sent to this chat." if telegram else "Its reply is sent to the owner's Telegram chat."


def _drop_earlier(orch, chat, when):
    """A cancel answers beside the running turn, so it can overtake a ``/bg`` instruction
    that was sent first and still waits for that turn. Remember when it arrived."""
    cancels = orch.__dict__.setdefault("_background_cancels", {})
    cancels[chat] = max(when, cancels.pop(chat, 0.0))
    while len(cancels) > 256:
        cancels.pop(next(iter(cancels)))


def _dropped(orch, chat, arrived):
    return arrived <= orch.__dict__.get("_background_cancels", {}).get(chat, -1.0)


async def command(ctx):
    """``/bg``. Its status and cancel forms answer beside a running turn (commands.py,
    ``side_question_command_name``), because that turn can be the background task itself."""
    orch, sid = ctx.orch, ctx.orch.session_id
    raw = ctx.args.strip()
    control = raw.lower() if raw.lower() in BACKGROUND_CONTROLS else None
    try:
        route = owner_route(ctx.principal)
    except HeartbeatRefused:
        return "Use background work in the owner's desktop Chat or direct Telegram conversation."
    telegram = route["channel"] == "telegram"
    cancel = control in {"cancel", "stop"}
    chat = _route_base(route) or sid
    arrived = MESSAGE_ARRIVED.get() or time.perf_counter()
    if cancel:
        _drop_earlier(orch, chat, arrived)
    elif control is None and _dropped(orch, chat, arrived):
        return DROPPED
    try:
        instance = await asyncio.to_thread(current_instance, orch.checkpoints, sid) if sid else None
        if not instance:
            return "Open a saved conversation before using /bg."
        current = (await asyncio.to_thread(store.list_items, orch.checkpoints, sid, instance))["current"]
        if current is None:
            return "The conversation changed. Reopen it before using /bg."
        task = current["task"]
        if control not in {"", "status"}:
            if cancel and (not task or task["status"] not in {"queued", "running"}):
                ended = f" The last one is {task['status']}." if task else ""
                if orch._lease_held(chat, sid):
                    ended += " A /bg instruction still waiting for the current reply will not start."
                return f"No background task is waiting or running here.{ended} /agents lists the others."
            result = await change(orch, sid, instance, action="cancel" if cancel else "start",
                                  revision=task["revision"] if task else None, prompt=None if cancel else raw,
                                  route=route)
            task = result["task"]
            if not cancel and _dropped(orch, chat, arrived):
                # The cancel looked while this start was being saved, and found nothing.
                await change(orch, sid, instance, action="cancel", revision=task["revision"])
                return DROPPED
        if not task:
            return "No background task here. Use /bg <instruction> for a local Jarvis turn. Tools may use the network."
        live = task["status"] in {"queued", "running"}
        parts = [f"Background task {task['status']} ({task['agent']}, {age(task['updated_at'])}).", task["reason"]]
        if live:
            parts.append(await _destination(orch, sid, instance, task["revision"], telegram))
            parts.append("Use /bg status or /bg cancel. Tools may use the network.")
        if task["status"] != "done":
            parts.append("Cancellation cannot undo effects.")
        return " ".join(part for part in parts if part)
    except HeartbeatRefused as exc:
        return f"Background work: {exc}"
    except (sqlite3.Error, OSError):
        return "Could not confirm background work. Check its status before trying again."


async def _run(orch, sid, instance, task):
    route = task["route"] or _WEB

    async def wanted():
        return await asyncio.to_thread(store.is_running, orch.checkpoints, sid, instance, task["revision"])

    principal, _ = await turns.prepare_turn(
        orch, sid, route, task["agent"], limit=1, runs=0, since=turns.now(), wall_seconds=86400,
        kind=TICK_KIND,
    )
    if await wanted():
        await turns.run_turn(orch, sid, {**task, "route": route, "channel": route["channel"]}, principal,
                             may_send=wanted, heading=FINISHED)


async def _watch(orch, sid, instance, task):
    # The owner may cancel from another process. Only interrupt this exact claim.
    work = asyncio.create_task(_run(orch, sid, instance, task))
    active = orch.__dict__.setdefault("_background_turns", {})
    active[task["revision"]] = work
    heard = time.monotonic()
    try:
        while not work.done():
            done, _ = await asyncio.wait({work}, timeout=CANCEL_CHECK_SECONDS)
            if done:
                break
            try:
                if time.monotonic() - heard >= BEAT_SECONDS:
                    await asyncio.to_thread(store.beat, orch.checkpoints, sid, instance, task["revision"])
                    heard = time.monotonic()
                if not await asyncio.to_thread(
                    store.is_running, orch.checkpoints, sid, instance, task["revision"]
                ):
                    return False
            except sqlite3.Error:
                # A busy database says nothing about this turn. The next check asks again,
                # and the reply is only sent after a check that succeeds.
                logger.warning("Background turn could not be checked; it continues", exc_info=True)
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
    # Known to this process from here on: a store that stays busy must not turn a finished task
    # into one that "did not finish because the hub stopped" (_report_lost).
    ended = orch.__dict__.setdefault("_background_ended", {})
    ended[revision] = (status, reason)
    for wait in (*FINISH_RETRY_SECONDS, None):
        try:
            # A concurrent cancellation or replacement wins this revision check.
            await asyncio.to_thread(store.finish, cp, sid, instance, revision, status, reason)
        except sqlite3.Error:
            if wait is None:
                logger.warning("The end of a background turn could not be stored; the next check tries again",
                               exc_info=True)
                return
            await asyncio.sleep(wait)
        except HeartbeatRefused:
            ended.pop(revision, None)
            raise
        else:
            ended.pop(revision, None)
            return


def _telegram_up(orch):
    channels = getattr(getattr(orch, "channel_manager", None), "channels", None) or {}
    return getattr(channels.get("telegram"), "_running", False) is True


def _may_tell(orch, route):
    """A notice carries no conversation text, so it needs the owner's DM as confirmed now,
    not the original conversation: after ``/new`` the owner still hears the outcome."""
    return _telegram_up(orch) and _tick_principal(orch, route)[0] is not None


async def _report_lost(orch):
    """A process that stopped mid-turn cannot report it. This one does; it never replays."""
    cp = orch.checkpoints
    own, ended = getattr(orch, "_background_turns", {}), getattr(orch, "_background_ended", {})
    for sid, instance, revision in await asyncio.to_thread(store.lost, cp, time.time() - LOST_SECONDS):
        if revision in own:
            continue    # the machine slept; the turn is still in this process
        status, reason = ended.get(revision) or (
            "interrupted", "The hub stopped during this turn. Review the conversation and any external effects.")
        try:
            await asyncio.to_thread(store.finish, cp, sid, instance, revision, status, reason)
        except HeartbeatRefused:
            logger.info("A stranded background claim changed before it was reported")
        ended.pop(revision, None)


async def _tell_ended(orch):
    """One message per chat for its tasks that ended without a reply. The notice is taken
    before the send, so an uncertain send is not repeated."""
    cp, chats = orch.checkpoints, {}
    for sid, instance, task in await asyncio.to_thread(store.untold, cp):
        old = time.time() - task["updated_at"] > NOTICE_MAX_AGE
        if not old and not _may_tell(orch, task["route"]):
            continue
        if await asyncio.to_thread(store.settle_telling, cp, sid, instance, task["revision"]) and not old:
            place = (task["route"]["chat"], task["route"].get("topic"))
            chats.setdefault(place, (task["route"], []))[1].append(task)
    for route, tasks in chats.values():
        lines = [f"A background task did not finish ({task['status']}). {task['reason']}" for task in tasks]
        await _deliver(orch, route, "\n".join([*lines, "It will not run again by itself. Start another with /bg <instruction>."]))


async def _tell_delegations(orch):
    """Finished sub-agents whose results nobody has received (H401: also those of a hub that
    died), given once to the conversation that started them."""
    queue = getattr(orch, "autonomy_queue", None)
    if not hasattr(queue, "delegation_unannounced"):
        return
    failed = orch.__dict__.setdefault("_undelivered", Counter())
    for group in await asyncio.to_thread(queue.delegation_unannounced, time.time() - subagent_delivery.DELIVER_WITHIN):
        if group["more_running"] and time.time() - group["first_finished_at"] < GATHER_SECONDS:
            continue
        sid = group["origin"]["session"]
        try:
            await _tell_group(orch, queue, group)
            failed.pop(sid, None)
        except Exception:
            failed[sid] += 1
            logger.warning("Sub-agent results could not be given to their conversation", exc_info=True)
            if failed[sid] >= DELIVERY_TRIES:       # it takes no message: they stay with /delegations collect
                failed.pop(sid)
                await asyncio.to_thread(queue.delegation_announce, [key for key, _ in group["results"]])


async def _tell_group(orch, queue, group):
    """Write one conversation's finished results into it (H401). They are held first and count
    as received once that message is saved, so a hub that dies in between loses none, and one
    that finds the message already there writes nothing. One that could not be saved is tried
    again when the hold has run out."""
    from .action_origin import INBOUND_ACTION_ORIGIN, bind_action_origin, reset_action_origin

    route = dict(group["origin"])
    sid, asked_in = route.pop("session"), route.pop("instance", None)
    keys = [key for key, _ in group["results"]]
    if route["channel"] == "telegram" and not _may_tell(orch, route):
        return
    instance = await asyncio.to_thread(current_instance, orch.checkpoints, sid)
    if not instance or (asked_in and asked_in != instance):
        # The conversation is gone, or its id names another one now. That one hears that there
        # is something, never what; the results stay with /delegations collect.
        def take():
            count = len(queue.delegation_announce(keys))
            return (f"{count} sub-agent{'s' if count > 1 else ''} of an earlier conversation ended. "
                    "/delegations collect shows each result once.", "review") if count else None

        await _tell_origin(orch, sid, route, take)
        return
    holder = f"conversation:{uuid.uuid4().hex}"
    # What a sub-agent answers is text it read or made up, and so is the turn it stands in.
    origin = bind_action_origin(INBOUND_ACTION_ORIGIN)
    try:
        async with _idle_chat(orch, sid, route) as idle:
            rows = await asyncio.to_thread(queue.delegation_lease, keys, holder) if idle else []
            if not rows:                 # its chat is busy, or all of them were collected meanwhile
                return
            text = await _write_results(orch, sid, rows)
            if not await asyncio.to_thread(queue.delegation_ack, holder, f"conversation:{sid}"):
                return                   # the hold ran out meanwhile: another hub gives them
            if route["channel"] == "telegram":
                await _deliver(orch, route, text, session=sid)
            else:
                kind = "reply" if all(row["status"] == "done" for row in rows) else "review"
                await asyncio.to_thread(store.notify, orch.checkpoints, sid, instance, kind)
    finally:
        reset_action_origin(origin)


async def _write_results(orch, sid, rows):
    """Save the message for *rows* in the conversation, unless it already stands there. Answers
    the whole message: a chat is sent it after this, so it has none of it yet. Raises when it
    could not be saved."""
    from .outside_agents import message
    from .subagents import RUNTIME_KIND

    async with orch.memory._lock:
        orch.memory._ensure_rewind_ready(sid, activate=False)
    await prepare_session(orch, sid)
    said = [str(turn["content"]) for turn in await orch.memory.get_history(sid) if turn["role"] == "assistant"]
    outside = [row for row in rows if row.get("kind") == RUNTIME_KIND]      # H421
    own = [row for row in rows if row.get("kind") != RUNTIME_KIND]
    whole = [*map(message, outside), *filter(None, [subagent_delivery.message(own)])]
    parts = [text for text in whole[:len(outside)] if not any(text in other for other in said)]
    parts += filter(None, [subagent_delivery.message(own, said)])
    text, names = "\n\n".join(parts), sorted({str(row.get("agent") or "") for row in rows})
    # Whose words these are decides which models may read them later (memory.local_hold).
    known = {"contributors": names} if not outside and all(name in orch.agents for name in names) else {}
    if text:
        await orch.memory.add_turn(sid, "assistant", text, agent_id="commands", **known)
    conversation = orch.memory.conversation
    if not await conversation.settled(sid) or sid in conversation.unsaved:
        raise OSError("the conversation could not be saved")
    return "\n\n".join(whole)


@asynccontextmanager
async def _idle_chat(orch, sid, route):
    """Hold the conversation *sid* and its chat for one message; False while somebody talks."""
    async with AsyncExitStack() as leases:
        for key in dict.fromkeys((_route_base(route) or sid, sid)):
            if not await leases.enter_async_context(orch.turn_lease(key, idle_only=True)):
                yield False
                return
        yield True


async def _tell_origin(orch, sid, route, take):
    """Say in the conversation *sid* what *take* answers, ``(text, kind)``, once its chat is idle.
    *take* marks it told; None when another hub was first."""
    cp = orch.checkpoints
    telegram = route["channel"] == "telegram"
    if telegram and not _may_tell(orch, route):
        return
    instance = await asyncio.to_thread(current_instance, cp, sid)
    async with _idle_chat(orch, sid, route) as idle:
        said = await asyncio.to_thread(take) if idle else None
        if said is None:
            return
        text, kind = said
        if instance:
            try:
                async with orch.memory._lock:
                    orch.memory._ensure_rewind_ready(sid, activate=False)
                await prepare_session(orch, sid)
                await orch.memory.add_turn(sid, "assistant", text, agent_id="commands")
            except Exception:
                logger.warning("A notice of finished work could not be saved in its conversation", exc_info=True)
                kind = "review"
            if not telegram:
                await asyncio.to_thread(store.notify, cp, sid, instance, kind)
        if telegram:
            await _deliver(orch, route, text, session=sid)


async def _tell_programs(orch):
    """H302: a program that ended is told once, in the conversation its start was asked for in."""
    held = getattr(orch, "processes", None)
    if held is None:
        return
    for record in await asyncio.to_thread(held.untold, time.time() - NOTICE_MAX_AGE):
        try:
            await _tell_program(orch, held, record)
        except Exception:
            logger.warning("The end of a background program could not be told", exc_info=True)


async def _tell_program(orch, held, record):
    from .process_commands import brief

    route = {key: value for key, value in record["origin"].items() if key not in ("session", "instance")}
    shown = brief(record)
    text = (f"The background program {shown['id']} is over. {shown['said']}\n`{' '.join(shown['command'].split())[:200]}`\n"
            f"/processes show {shown['id']} shows its last output.")
    kind = "reply" if record["status"] == "exited" and record["exit_code"] == 0 else "review"
    await _tell_origin(orch, record["origin"]["session"], route,
                       lambda: (text, kind) if held.told(record["id"]) else None)


async def _tell_peer_answers(orch):
    """H246, H562: what other agents answered, told once in the conversation that asked them, those of one
    approved card together."""
    sent = getattr(getattr(orch, "a2a_outbound", None), "sent", None)
    if sent is None:
        return
    from .a2a_sent import message
    from .action_origin import INBOUND_ACTION_ORIGIN, bind_action_origin, reset_action_origin

    for rows in sent.untold():
        if time.time() - max(row.get("over_at") or 0 for row in rows) > NOTICE_MAX_AGE:
            sent.told(rows)
            continue
        origin = rows[0]["origin"]
        route = {key: value for key, value in origin.items() if key not in ("session", "instance")}
        kind = "reply" if all(row["state"] == "done" for row in rows) else "review"
        token = bind_action_origin(INBOUND_ACTION_ORIGIN)      # the text is another agent's, and so is the turn it stands in
        try:
            await _tell_origin(orch, origin["session"], route,
                               lambda rows=rows, kind=kind: (message(rows), kind) if sent.told(rows) else None)
        except Exception:
            logger.warning("A peer's answer could not be told", exc_info=True)
        finally:
            reset_action_origin(token)


async def _tell_clips(orch):
    """H524: a sound clip the owner approved goes to the conversation that asked for it, once."""
    held = getattr(getattr(orch, "tool_rpc", None), "sound_clips", None)
    if held is None:
        return
    for clip in held.untold():
        if time.time() - clip["at"] > NOTICE_MAX_AGE:
            held.told(clip["card"])
            continue
        try:
            await _tell_clip(orch, held, clip)
        except Exception:
            logger.warning("A sound clip could not be delivered", exc_info=True)


async def _tell_clip(orch, held, clip):
    from . import reply_attachments
    from .channels import media_delivery

    sid, card = clip["origin"]["session"], clip["card"]
    route = {key: value for key, value in clip["origin"].items() if key != "session"}
    words = f"Here is the sound clip you approved, spoken by {clip['backend']}.{' ' + clip['notice'] if clip['notice'] else ''}"
    if not clip["path"]:
        failed = f"The sound clip you approved was not made: {clip['notice']}."
        await _tell_origin(orch, sid, route, lambda: (failed, "review") if held.told(card) else None)
        return
    if route["channel"] == "telegram":
        told = []
        await _tell_origin(orch, sid, route, lambda: (told.append(card), (words, "reply"))[1] if held.told(card) else None)
        if told and (problem := await _send_clip(orch, route, clip["path"])):
            await _deliver(orch, route, f"The clip did not go: {problem}. It is kept in Nerva's data folder as {clip['path']}.", session=sid)
        return
    file = await asyncio.to_thread(lambda: media_delivery.resolve(media_delivery.located(clip["path"])))

    def take():
        if not held.told(card):
            return None
        if isinstance(file, media_delivery.Refusal):
            return f"The sound clip you approved cannot be handed over: {file.text}.", "review"
        said = f"{words}\nMEDIA: {clip['path']}"         # the console shows the kept copy in place of the line
        # The page looks for a copy kept after the message was stored, and the message is stored next.
        reply_attachments.Store().keep(reply_attachments.session_source(sid), said, [(clip["path"], file)], [],
                                       now=time.time() + 60)
        return said, "reply"

    await _tell_origin(orch, sid, route, take)


async def _send_clip(orch, route, path):
    """The file to the owner's Telegram chat, through the gates of every file sent there; why it did not go, or ""."""
    from .channels import outbound_files

    manager, place = orch.channel_manager, _address(route)
    place["chat_id"] = int(place["chat_id"])
    files, problem = await outbound_files.prepare(manager.channels["telegram"], [path], place["chat_id"])
    if files is None:
        return problem
    if problem := outbound_files.ask(manager.channels["telegram"], files, place):
        return problem
    _sent, problems = await outbound_files.deliver(manager, "telegram", files, place)
    return "; ".join(problems)


async def _notices(orch):
    for step in (_report_lost, _tell_ended, _tell_delegations, _tell_programs, _tell_peer_answers, _tell_clips):
        try:
            await step(orch)
        except Exception:
            logger.warning("Background notices could not be checked", exc_info=True)


async def scan(orch):
    """Each scheduler slot takes one idle conversation, oldest first."""
    if safe_mode.enabled():
        return
    cp = getattr(orch, "checkpoints", None)
    if getattr(cp, "_conn", None) is None:
        return
    await _notices(orch)
    if await _run_next(orch, cp):
        await _notices(orch)


async def _run_next(orch, cp):
    for sid, instance, revision in await asyncio.to_thread(store.due, cp):
        try:
            route = await asyncio.to_thread(store.route_of, cp, sid, instance, revision)
        except HeartbeatRefused:
            continue
        if route and not _telegram_up(orch):
            continue    # after a restart the hub may be up before its Telegram connection
        async with AsyncExitStack() as leases:
            # A channel turn takes its chat's route first, then the session (session_heartbeat._tick).
            for key in dict.fromkeys((_route_base(route) or sid, sid)):
                if not await leases.enter_async_context(orch.turn_lease(key, idle_only=True)):
                    break
            else:
                try:
                    await _dispatch(orch, sid, instance, revision)
                except HeartbeatRefused:
                    continue  # The claim changed or the conversation disappeared.
                return True
    return False
