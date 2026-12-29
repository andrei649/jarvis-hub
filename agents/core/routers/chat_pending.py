"""Authenticated discovery/replies to live HTTP clarification; same model turn.

`nerva chat` uses these two routes to answer a turn's questions mid-turn (H226). A
secret prompt is listed with its name only; its value is stored through the secret
broker route, and the answer here is the marker ``"stored"``, never the value.
``POST /chat/interrupt`` (H224) stops the caller's own running turn, and ``/chat/held``
(H060) is what waits in a chat after that."""

import asyncio
import hashlib
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.background import BackgroundTask

from ..app_state import get_orch
from ._deps import _web, user_guard

router = APIRouter(tags=["chat"])


def http_actor(request: Request):
    """Derive identity from currently valid server credentials, never payloads."""
    web = _web()
    admin = request.headers.get("x-admin-token", "")
    user = request.headers.get("x-user-token", "")
    if web._user_credential_required():
        if web._admin_credential_ok(admin):
            identity = f"admin\0{admin}"
        elif web._user_credential_ok(user_supplied=user, admin_supplied=""):
            identity = f"user\0{user}"
        elif not (admin or user) and web._owner_session_ok(request):
            identity = f"session\0{web._browser_session.cookie_token(request)}"   # H509
        else:
            return None
    else:
        peer = web._real_client_host(request)
        if peer not in web._LOCALHOSTS:
            return None
        identity = f"localhost\0{peer}\0{web._web_principal(request).admin}"
    return hashlib.sha256(identity.encode()).hexdigest()


def http_owner(request: Request) -> bool:
    """Whether this request is the owner's, by the web chat door's own predicate (an admin
    credential, or a direct-localhost caller on a box that never configured one). Secret
    prompts (H226) are offered to and answered by the owner only."""
    try:
        return _web()._web_principal(request).admin is True
    except Exception:
        return False


def reaches_every_turn(request: Request) -> bool:
    """Whether this request may stop and guide a turn that another sign-in started (H236): the owner's, on a hub
    where the owner has a credential. On one without, everybody at this computer counts as the owner, so a turn
    stays with the credential that started it."""
    try:
        return http_owner(request) and _web()._admin_configured() is True
    except Exception:
        return False


def reads_questions(request: Request) -> bool:
    """False for a client that says it cannot show a question (``X-Nerva-Pending: none``): its
    turn is told at once that nobody can be asked, instead of waiting for an answer (H316)."""
    return request.headers.get("x-nerva-pending", "").strip().lower() != "none"


def shows_questions(request: Request) -> bool:
    """Whether a client that streams its turn is known to show the ``clarify`` event: it says so
    (``X-Nerva-Pending: stream``), or it names its turn, as the desktop, the terminal and the editor
    bridge do. For any other the question waits a minute, not an hour (H316)."""
    return (request.headers.get("x-nerva-pending", "").strip().lower() == "stream"
            or "x-nerva-turn-id" in request.headers)


def answers_here(request: Request) -> frozenset[str]:
    """What this client answers beside a question while its turn waits (H226): the card of an action
    the turn asked for (``approval``), and the yes to a change of the conversation
    (``confirmation``). A client that names neither is asked for neither."""
    named = request.headers.get("x-nerva-answers", "")[:200].lower().split(",")
    return frozenset(word.strip() for word in named) & {"approval", "confirmation"}


@asynccontextmanager
async def http_chat_binding(orch, request: Request, session_id):
    actor = http_actor(request)
    service = getattr(orch, "_pending_input_service", None)
    runtime = service() if actor is not None and callable(service) and reads_questions(request) else None
    if runtime is None or runtime.enabled() is not True:
        yield
        return
    task = asyncio.current_task()

    async def disconnect():
        while True:
            # The request body is already parsed. Await the disconnect event;
            # is_disconnected's cancelled scope can swallow watcher.cancel().
            if (await request.receive())["type"] == "http.disconnect":
                task.cancel()
                return

    with runtime.bind_http(actor, session_id, None, lambda: http_actor(request) == actor, poll=True,
                           owner=lambda: http_owner(request), answers=answers_here(request)):
        watcher = asyncio.create_task(disconnect(), name="chat-pending-disconnect")
        try:
            yield
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)


@router.post("/chat/stream/resume", dependencies=[Depends(user_guard)])
async def resume_stream(request: Request):
    """Reattach by private key, turn ID and Last-Event-ID. Never start a turn."""
    from ..chat_reconnect import reconnect

    return await reconnect(request)


@router.post("/chat/stream/discard", dependencies=[Depends(user_guard)])
async def discard_stream(request: Request):
    """Forget replay data and cancel any remaining work for this stream."""
    from ..chat_reconnect import reconnect

    return await reconnect(request, discard=True)


def _live_session(session_id):
    from ..session_continuation import is_valid_session_id

    return None if is_valid_session_id(session_id) else JSONResponse(
        {"error": "invalid_session_id"}, status_code=422, headers={"Cache-Control": "no-store"})


@router.get("/chat/stream/live", dependencies=[Depends(user_guard)])
async def live_streams(request: Request, session_id: str = Query(max_length=128)):
    """The caller's own replies in this conversation that are still being written, or that
    finished while no page was reading. Another credential's reply is not listed."""
    from ..chat_reconnect import live_turns

    return _live_session(session_id) or await live_turns(request, session_id)


class StreamAttach(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: str = Field(max_length=128)
    expected_session_instance: str = Field(min_length=1, max_length=128)
    take: bool = Field(default=False, description=
        "Take the reply over from a page that is still reading it.")


@router.post("/chat/stream/attach", dependencies=[Depends(user_guard)])
async def attach_stream(request: Request, body: StreamAttach):
    """Continue a reply in this page after a reload or in another window. The turn ID names it,
    X-Nerva-Reconnect is the new page's own key and the earlier page's key stops working.
    Never starts a turn."""
    from ..chat_reconnect import attach

    return _live_session(body.session_id) or await attach(
        request, body.session_id, body.expected_session_instance, take=body.take)


@router.get("/chat/pending", dependencies=[Depends(user_guard)])
async def list_pending(request: Request,
                       session_id: str | None = Query(default=None, max_length=128),
                       offset: int = Query(default=0, ge=0, le=4096),
                       limit: int = Query(default=20, ge=1, le=32)):
    from ..session_continuation import is_valid_session_id

    if session_id is not None and not is_valid_session_id(session_id):
        return JSONResponse({"error": "invalid_session_id"}, status_code=422,
                            headers={"Cache-Control": "no-store"})
    runtime = getattr(get_orch(), "__dict__", {}).get("_pending_inputs")
    actor = http_actor(request)
    questions, has_more = (runtime.http_questions(actor, session_id=session_id, offset=offset, limit=limit,
                                                   answers=answers_here(request))
                           if runtime is not None and actor is not None else ([], False))

    async def acknowledged():
        if runtime is not None:
            for question in questions:
                runtime.acknowledge_http(question["id"], actor)

    from ..channels.outbound_stream import safe_prompt

    return JSONResponse({"questions": [safe_prompt(question) for question in questions], "has_more": has_more},
                        headers={"Cache-Control": "no-store"}, background=BackgroundTask(acknowledged))


class PendingAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    answer: str | list[str] | None = Field(default=None, description=
        "Nonempty answer or up to four selected labels/numbers; 16384 characters total. Omit when cancelling.")
    other: bool = False
    cancel: bool = False

    @model_validator(mode="after")
    def bounded_answer(self):
        if self.cancel:
            if self.answer is not None or self.other:
                raise ValueError("cancel cannot include an answer")
            return self
        values = [self.answer] if isinstance(self.answer, str) else self.answer
        if (not isinstance(values, list) or not 1 <= len(values) <= 4
                or any(not isinstance(v, str) or not v.strip() for v in values)
                or sum(len(v) for v in values) > 16384
                or (self.other and not isinstance(self.answer, str))):
            raise ValueError("bounded nonempty answer required")
        return self


@router.post("/chat/pending/{prompt_id}/answer", dependencies=[Depends(user_guard)])
async def answer_pending(request: Request, body: PendingAnswer,
                         prompt_id: str = Path(pattern=r"^[0-9a-f]{32}$")):
    orch = get_orch()
    runtime = getattr(orch, "__dict__", {}).get("_pending_inputs")
    actor = http_actor(request)
    asked = runtime.http_prompt(prompt_id) if runtime is not None else None
    result = (runtime.answer_http(prompt_id, actor, body.answer, other=body.other, cancel=body.cancel,
                                  owner=http_owner(request))
              if runtime is not None and actor is not None else "unavailable")
    status = {"resolved": 200, "invalid": 422, "unavailable": 404}[result]
    if result == "resolved" and asked is not None:
        from ..channels.pending_owner import note_prompt

        await note_prompt(orch, asked[0], "declined" if body.cancel else "answered", session=asked[1])
    return JSONResponse({"ok": result == "resolved", "status": result}, status_code=status,
                        headers={"Cache-Control": "no-store"})


class TurnInterrupt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: str | None = Field(default=None, max_length=128, description=
        "Stop the caller's turn in this conversation.")
    turn_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$", description=
        "Stop the caller's turn sent with this X-Nerva-Turn-Id header (before a session id is known).")
    hold: bool = Field(default=False, description=
        "Also hold the caller's later messages in that conversation until it is resumed (H060).")

    @model_validator(mode="after")
    def names_a_turn(self):
        if self.session_id is None and self.turn_id is None:
            raise ValueError("name the turn to stop: session_id or turn_id")
        return self


@router.post("/chat/interrupt", dependencies=[Depends(user_guard)])
async def interrupt_turn(request: Request, body: TurnInterrupt):
    """H224 — stop the caller's own running ``POST /chat`` turn (Ctrl+C in `nerva chat -i`).

    Turns are found by the credential that started them, never by a name in the body:
    another credential's turn is simply not found. The owner finds every one, so a reply
    started on one device is stopped from another (H236). The body names which of the caller's
    turns (its session, or the turn id sent with ``POST /chat``); one naming neither is
    refused (422), so a client cannot stop every turn of a shared credential by accident. The stopped turn answers its own
    request with the interrupted reply and a ``turn_interrupted`` notice.

    With ``hold`` (H060) what the caller writes there afterwards, and what already waited
    behind the turn, is kept unsent until they send it or resume the chat; ``held`` says
    whether that is so. The hold is saved before the turn is stopped."""
    from .. import held_input, turn_interrupts
    from ..session_continuation import is_valid_session_id

    if body.session_id is not None and not is_valid_session_id(body.session_id):
        return JSONResponse({"error": "invalid_session_id"}, status_code=422,
                            headers={"Cache-Control": "no-store"})
    orch, actor = get_orch(), http_actor(request)
    turns = turn_interrupts.matching(actor, body.session_id, body.turn_id, owner=reaches_every_turn(request))
    sessions = sorted(set().union(*(turn.sessions for turn in turns)))
    if body.hold:
        scope = _held_scope(request)
        stopped, held = turn_interrupts.stop_and_hold(
            turns, lambda session: held_input.pause(orch, session, scope, surface="web"),
            named=body.turn_id is not None)
    else:
        stopped, held = turn_interrupts.stop(turns), False
    if stopped:
        for session in sessions:
            await held_input.record(orch, "chat.stop", session=session, surface="web", stopped=stopped, held=held)
    return JSONResponse({"ok": True, "interrupted": stopped, "held": held}, headers={"Cache-Control": "no-store"})


# ── H060: what waits in a chat after Stop ────────────────────────────────────


def _held_scope(request: Request) -> str | None:
    from ..held_input import scope_for

    return scope_for(_web()._web_principal(request), http_actor(request))


async def _held_session(request: Request, session_id: str):
    """``(refusal, scope)``: the caller may read this conversation and has a name of its own."""
    from ..foreign_history import http_owner_guard

    refused = _live_session(session_id)
    if refused is None:
        await http_owner_guard(getattr(get_orch(), "checkpoints", None), session_id, request)
        scope = _held_scope(request)
        if scope is not None:
            return None, scope
        refused = JSONResponse({"error": "unavailable"}, status_code=404, headers={"Cache-Control": "no-store"})
    return refused, None


def _held_answer(session_id: str, scope: str, status: int = 200, **extra) -> JSONResponse:
    from .. import held_input
    from ..session_continuation import current_instance

    orch = get_orch()
    return JSONResponse({**extra, **held_input.listing(orch, session_id, scope), "session_id": session_id,
                         "session_instance": current_instance(getattr(orch, "checkpoints", None), session_id)},
                        status_code=status, headers={"Cache-Control": "no-store"})


@router.get("/chat/held", dependencies=[Depends(user_guard)])
async def list_held(request: Request, session_id: str = Query(max_length=128)):
    """The caller's own messages that wait in this conversation, whichever window, terminal or
    chat they were written in, and whether the conversation is paused. An ``unconfirmed``
    one was sent and its reply was cut off: it is not sent again."""
    refused, scope = await _held_session(request, session_id)
    return refused or _held_answer(session_id, scope)


class HoldMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: str = Field(max_length=128)
    expected_session_instance: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=4096)
    agent: str = Field(default="jarvis", pattern=r"^[A-Za-z0-9_-]{1,64}$")
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$", description="The same id keeps the message once.")


@router.post("/chat/held", dependencies=[Depends(user_guard)])
async def hold_message(request: Request, body: HoldMessage):
    """Keep a message unsent in this conversation. It is sent by ``POST /chat/stream`` or
    ``POST /chat`` with its ``held_id``, once."""
    from .. import held_input
    from ..session_continuation import current_instance

    refused, scope = await _held_session(request, body.session_id)
    if refused is not None:
        return refused
    orch = get_orch()
    if current_instance(getattr(orch, "checkpoints", None), body.session_id) != body.expected_session_instance:
        return JSONResponse({"error": "session_replaced"}, status_code=409, headers={"Cache-Control": "no-store"})
    if not body.text.strip() or not held_input.waits(orch, body.text):
        return JSONResponse({"error": "not_a_message"}, status_code=422, headers={"Cache-Control": "no-store"})
    receipt = held_input.hold(orch, body.session_id, scope, body.text, agent=body.agent, surface="web",
                              request_id=body.request_id)
    kept = receipt.state not in {"refused", "full"}
    return _held_answer(body.session_id, scope, 200 if kept else 409, ok=kept, held=receipt.public(),
                        message=receipt.text)


class HeldSession(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: str = Field(max_length=128)


@router.post("/chat/held/resume", dependencies=[Depends(user_guard)])
async def resume_held(request: Request, body: HeldSession):
    """New messages run again. Nothing that waits is sent by this."""
    from .. import held_input

    refused, scope = await _held_session(request, body.session_id)
    if refused is not None:
        return refused
    lifted = held_input.resume(get_orch(), body.session_id, scope)
    if lifted:
        await held_input.record(get_orch(), "chat.resume", session=body.session_id, surface="web")
    return _held_answer(body.session_id, scope, ok=True, resumed=lifted)


@router.post("/chat/held/{held_id}/drop", dependencies=[Depends(user_guard)])
async def drop_held(request: Request, body: HeldSession, held_id: str = Path(pattern=r"^[0-9a-f]{32}$")):
    """Remove a message that waits, or one that reads as unconfirmed. One that is being
    answered is not touched."""
    from .. import held_input

    refused, scope = await _held_session(request, body.session_id)
    if refused is not None:
        return refused
    receipt = held_input.drop(get_orch(), body.session_id, scope, held_id)
    if receipt.state == "unknown":
        return JSONResponse({"error": "not_found"}, status_code=404, headers={"Cache-Control": "no-store"})
    if receipt.state == "dropped":
        await held_input.record(get_orch(), "chat.held.drop", session=body.session_id, surface="web",
                                number=receipt.number)
    return _held_answer(body.session_id, scope, 200 if receipt.state == "dropped" else 409,
                        ok=receipt.state == "dropped", held=receipt.public(), message=receipt.text)


class EditHeld(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: str = Field(max_length=128)
    was: str = Field(max_length=32768, description="The words shown when the change began; the edit is refused "
                     "when the message holds others by now.")
    text: str = Field(min_length=1, max_length=4096, description="The new words, as long as one chat message.")


@router.post("/chat/held/{held_id}/edit", dependencies=[Depends(user_guard)])
async def edit_held(request: Request, body: EditHeld, held_id: str = Path(pattern=r"^[0-9a-f]{32}$")):
    """H193: change the words of a message that waits, also while a reply runs. It stays unsent,
    with its number and its agent. One already sent, dropped or changed elsewhere is not touched."""
    from .. import held_input

    refused, scope = await _held_session(request, body.session_id)
    if refused is not None:
        return refused
    receipt = held_input.edit(get_orch(), body.session_id, scope, held_id, body.text, was=body.was)
    if receipt.state == "unknown":
        return JSONResponse({"error": "not_found"}, status_code=404, headers={"Cache-Control": "no-store"})
    done = receipt.state == "edited"
    if done:
        await held_input.record(get_orch(), "chat.held.edit", session=body.session_id, surface="web",
                                number=receipt.number)
    return _held_answer(body.session_id, scope, 200 if done else 409, ok=done, held=receipt.public(),
                        message=receipt.text)


class TurnSteer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    message: str = Field(min_length=1, max_length=4000, description=
        "Mid-turn guidance delivered to the running turn after the current step; never grants an approval.")
    session_id: str | None = Field(default=None, max_length=128, description=
        "Steer the caller's running turn in this conversation.")
    turn_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$", description=
        "Steer the caller's running turn sent with this X-Nerva-Turn-Id header.")
    now: bool = Field(default=False, description=
        "Redirect: end the model's request in flight and go on with this message at once, in the same turn (H236). "
        "A tool that runs finishes first.")

    @model_validator(mode="after")
    def valid_steer(self):
        if not self.message.strip():
            raise ValueError("nonempty message required")
        if self.session_id is None and self.turn_id is None:
            raise ValueError("name the turn to steer: session_id or turn_id")
        return self


@router.post("/chat/steer", dependencies=[Depends(user_guard)])
async def steer_turn(request: Request, body: TurnSteer):
    """H395 — deliver mid-turn guidance to the caller's own running chat turn.

    Scoped to ``http_actor(request)`` plus ``session_id`` or ``turn_id``; another
    credential's turn is never visible or steerable, except to the owner, whose turns they
    all are. With ``now`` the answer is redirected instead of guided at the next step, and
    ``redirected`` says whether the model was stopped for it. Delivered messages are wrapped as
    out-of-band user guidance with ``can_approve=False`` so steering never grants an
    ``ActionKernel`` approval.
    """
    from ..session_continuation import is_valid_session_id
    from ..turn_steer import steer_http_receipt

    if body.session_id is not None and not is_valid_session_id(body.session_id):
        return JSONResponse({"error": "invalid_session_id"}, status_code=422,
                            headers={"Cache-Control": "no-store"})
    status, pending, receipt = steer_http_receipt(
        http_actor(request), body.message, session_id=body.session_id, turn_id=body.turn_id,
        owner=reaches_every_turn(request), now=body.now,
    )
    redirected = {"redirected": receipt.pop("redirected")} if receipt is not None and "redirected" in receipt else {}
    code = {"queued": 200, "queue_full": 409, "invalid": 422, "no_active_turn": 404}[status]
    return JSONResponse(
        {"ok": status == "queued", "status": status, "pending": pending, **redirected,
         **({"steering": receipt} if receipt is not None else {})},
        status_code=code,
        headers={"Cache-Control": "no-store"},
    )
