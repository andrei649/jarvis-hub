"""An image question whose answer outlives its page, like a text reply (H140).

A page that sends ``X-Nerva-Reconnect`` gets the answer as events, and the hub keeps them in the
relay of ``chat_reconnect``: the same live list, hand-over, resume, Stop and time limit as
``/chat/stream``. A caller without the header gets the one JSON answer it always did, and the work
stops when it goes away.
"""
from __future__ import annotations

import asyncio
import json
import logging
from functools import partial

from starlette.responses import JSONResponse, StreamingResponse

_PING_SECONDS = 10


async def _still_here() -> bool:
    return False


class ImageTurn:
    """What the work of one image question needs to know about the page that asked."""

    def __init__(self, request, binding=None, paused=lambda: None):
        self.disconnected = request.is_disconnected if binding is None else _still_here
        self.binding = binding
        self.paused = paused
        self.live = None
        self.sent = False  # the model has the question, and nothing further is being sent

    def begin(self):
        """The conversation's lease is held: rows saved from here on can be this turn's. Returns
        the refusal to answer with when the chat was paused while the question waited for the
        lease (H060) or the conversation is at another hub (H085); None when it may run."""
        refused = self.paused()
        if refused is not None:
            return refused
        if self.live is not None:
            self.live.began = True
        if self.binding is not None:
            self.binding.begin()
        return None

    def watch(self, client):
        """Notice each request to the model, a repeated one too, and each answer it begins."""
        async def sending(_request):
            self.sent = False

        async def answering(_response):
            self.sent = True

        client.event_hooks["request"].insert(0, sending)
        client.event_hooks["response"].append(answering)

    async def commit(self, save):
        """Save the answer whole. Stop and a dropped turn come too late from here on."""
        from .turn_interrupts import unregister

        unregister(self.live)
        saving = asyncio.create_task(save)
        try:
            await asyncio.shield(saving)
        except asyncio.CancelledError:
            await asyncio.wait({saving})
            raise


def _event(kind, **fields):
    return f"data: {json.dumps({'type': kind, **fields})}\n\n"


async def _answer(turn, work, actor, turn_id, session, agent, instance):
    from . import turn_interrupts

    live = None
    end = {"agent": agent, "session_id": session, "session_instance": instance}
    try:
        live = turn.live = turn_interrupts.register(actor, session, turn_id)
        if live is not None and not turn.binding.saves:
            live.began = True              # it takes no lease, so it runs already; see begin()
        response = await work(turn)
        result = json.loads(response.body)
        if response.status_code == 200 and result.get("ok") is True:
            return _event("end", **end, text=result["response"], notices=[], image={
                key: result[key] for key in ("model", "backend", "destination", "local", "warning", "size_notice") if key in result})
        problem = result.get("error")
    except turn_interrupts.TurnIdInUse:
        problem = "Turn ID already in use"
    except asyncio.CancelledError:
        if not turn_interrupts.absorb(live):
            raise
        turn.binding.saves = False
        return _event("end", **end, text=turn_interrupts.INTERRUPTED_REPLY, notices=[
            {"code": turn_interrupts.NOTICE_CODE, "text": turn_interrupts.NOTICE_TEXT}])
    except Exception:
        logging.getLogger(__name__).exception("image question failed")
        problem = None
    finally:
        turn_interrupts.unregister(live)
    turn.binding.saves = False
    return _event("end", **end, text="", notices=[], image={"error": problem or "Vision analysis failed"})


async def _events(*args, agent):
    yield _event("start", agent=agent)
    task = asyncio.create_task(_answer(*args))
    try:
        while not (await asyncio.wait({task}, timeout=_PING_SECONDS))[0]:
            yield ": ping\n\n"
        yield task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _paused(orch, request, session, actor):
    """H060: an image question cannot wait in a paused chat, so it is refused there, unsent."""
    from .held_input import paused, scope_for
    from .routers._deps import _web

    if orch is None or not paused(orch, session or getattr(orch, "session_id", None),
                                  scope_for(_web()._web_principal(request), actor)):
        return None
    return JSONResponse({"error": "Not sent: you stopped a reply in this chat, so new messages wait, and an image "
                                  "question cannot. Resume the chat, then ask again."}, status_code=409,
                        headers={"Cache-Control": "no-store"})


def _elsewhere(orch, session):
    """H085: the refusal of an image question in a conversation that went to another hub. Asked only once the
    lease is held, where the asker is known to be the owner: it names the other hub."""
    moves = getattr(orch, "session_moves", None)
    said = moves.refusal(session or getattr(orch, "session_id", None)) if moves is not None else ""
    return JSONResponse({"error": said, "reason": "conversation_elsewhere"}, status_code=409,
                        headers={"Cache-Control": "no-store"}) if said else None


async def respond(request, work, *, session, question, agent, saves):
    """Run *work* (an ``ImageTurn`` in, a JSON response out) for one image question.

    *saves*: whether the answer becomes part of the conversation."""
    from . import chat_reconnect
    from .app_state import get_orch
    from .routers.chat_pending import http_actor
    from .turn_interrupts import TURN_ID_HEADER, turn_id_from

    orch, actor = get_orch(), http_actor(request)
    paused = partial(_paused, orch, request, session, actor)
    refused = paused()
    if refused is not None:
        return refused

    def not_now():
        return _elsewhere(orch, session) or paused()

    if "x-nerva-reconnect" not in request.headers:
        return await work(ImageTurn(request, paused=not_now))
    session = session or getattr(orch, "session_id", None)
    if orch is None or not session or not actor:
        return await work(ImageTurn(request, paused=not_now))
    binding = chat_reconnect.Binding(orch, session, request, question=question, agent=agent, saves=saves)
    instance = (binding.sessions[session] or (None, None))[1]
    source = _events(ImageTurn(request, binding, not_now), work, actor,
                     turn_id_from(request.headers.get(TURN_ID_HEADER)), session, agent, instance, agent=agent)
    if binding.bound() and chat_reconnect.make_room():
        return chat_reconnect.start(request, source, binding)
    # Not kept: the same events, which end with their page.
    return StreamingResponse(source, media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
