"""``/v1/runs``: start a long agent run, then poll, watch, steer, stop or approve it by its id (H476).

For the owner's own programs, with the sign-in of the rest of the hub: every route needs what
``POST /chat/stream`` needs and the owner's credential on top. ``docs/RUNS_API.md`` is the guide."""
from __future__ import annotations

import asyncio
import re
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .. import http_runs, idempotency
from ..app_state import get_orch
from ..web_helpers import nocache_json, shown_json
from ._deps import _web, admin_guard, same_profile, user_guard
from .autonomy import AutonomyDecisionBody, _approval_projection, _task_judge, autonomy_decide
from .chat_pending import PendingAnswer, http_actor

router = APIRouter(tags=["runs"], dependencies=[Depends(user_guard), Depends(admin_guard)])

RunId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


def _error(status: int, error: str, detail: str, **headers: str) -> JSONResponse:
    return JSONResponse({"error": error, "detail": detail}, status_code=status,
                        headers={"Cache-Control": "no-store", **headers})


def _found(run_id: str):
    """``(orch, run)``, or the refusal that says there is no such run."""
    orch = get_orch()
    run = http_runs.find(orch, run_id) if orch else None
    if run is None:
        return orch, None, _error(404, "run_not_found", "There is no run with this id. The hub keeps a run for "
                                  f"{http_runs.ROW_DAYS} days.")
    return orch, run, None


class RunStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: str = Field(min_length=1, max_length=4096, description="What the run is to do, as a chat message.")
    session_id: str | None = Field(default=None, max_length=128, description=
        "Work in this saved conversation. Without it the run gets a new conversation of its own.")
    agent: str = Field(default="jarvis", max_length=64)
    reasoning: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"] | None = None
    model: str | None = Field(default=None, max_length=256)
    provider: str | None = Field(default=None, max_length=64)

    @field_validator("input")
    @classmethod
    def says_something(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("input must not be empty")
        return value


@router.post("/v1/runs", status_code=202, dependencies=[Depends(same_profile)])
async def start_run(body: RunStart, request: Request):
    """Start a run and answer at once with its ``run_id``. A retry with the same
    ``Idempotency-Key`` answers with the run of the first request and starts nothing."""
    orch = get_orch()
    cp = http_runs.store(orch)
    if cp is None:
        return _error(503, "runs_unavailable", "The hub is starting, or it keeps no conversations.")
    try:
        key = idempotency.parse_key(request.headers.get(idempotency.HEADER))
    except idempotency.InvalidKey as exc:
        return _error(400, "invalid_idempotency_key", str(exc))
    fingerprint = idempotency.fingerprint("POST", "/v1/runs", await request.body()) if key else None
    # One start at a time: the same key sent twice at once starts one run, and the limit holds.
    async with orch.__dict__.setdefault("_http_run_starts", asyncio.Lock()):
        before = await asyncio.to_thread(http_runs.by_key, cp, key) if key else None
        if before is not None:
            if before[1] != fingerprint:
                return _error(409, "idempotency_key_reused", "This Idempotency-Key was used for a different request.")
            replay = shown_json({**http_runs.public(orch, http_runs.find(orch, before[0]), full=True), "replayed": True},
                                status_code=202)
            replay.headers[idempotency.REPLAYED_HEADER] = "true"
            return replay
        try:
            return await _start(orch, body, request, key, fingerprint)
        except http_runs.Refused as exc:
            headers = {"Retry-After": "5"} if exc.status == 429 else {}
            return _error(exc.status, exc.error, exc.detail, **headers)


async def _start(orch, body: RunStart, request: Request, key: str | None, fingerprint: str | None):
    from ..session_commands import discard

    web = _web()
    http_runs.admission()
    try:
        chat = web.ChatRequest(message=body.input, agent=body.agent, reasoning=body.reasoning, model=body.model,
                               provider=body.provider, session_id=body.session_id, tool_events=True)
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_url=False, include_context=False)[0]
        return _error(422, "invalid_request", f"{'.'.join(map(str, first['loc'])) or 'body'}: {first['msg']}")
    fresh = body.session_id is None
    if fresh:
        chat.session_id = f"session_{uuid4().hex}"
        await orch.memory.new_session(chat.session_id, startup_placeholder=True, select=False)
        await asyncio.to_thread(orch.memory.conversation._save_snapshot, chat.session_id)
    started = False
    try:
        if not fresh:
            await _open(orch, chat.session_id)
        run = http_runs.prepare(orch, request, chat.session_id, chat.agent)
        source = await web._stream_turn(chat, request, run=run)
        if isinstance(source, JSONResponse):
            return source
        await http_runs.start(orch, run, source, key, fingerprint)
        started = True
    finally:
        if fresh and not started:
            await asyncio.shield(discard(orch, chat.session_id))
    return shown_json(http_runs.public(orch, run, full=True), status_code=202)


async def _open(orch, session: str) -> None:
    """The conversation the caller named is a saved one that takes messages now."""
    from ..held_input import OWNER, paused
    from ..session_continuation import ContinuationRefused, prepare_session

    try:
        await prepare_session(orch, session)
    except ContinuationRefused as exc:
        raise http_runs.Refused(exc.status, exc.reason, "This conversation cannot be continued. Name a saved one, or "
                                "leave session_id out for a new one.") from None
    if paused(orch, session, OWNER):
        raise http_runs.Refused(409, "conversation_paused", "A reply was stopped in this conversation, so new messages "
                                "wait there. Resume it (POST /chat/held/resume), or leave session_id out.")


@router.get("/v1/runs")
async def list_runs(limit: int = Query(default=20, ge=1, le=100)):
    """The newest runs, whichever of the owner's sign-ins started them."""
    orch = get_orch()
    runs = await asyncio.to_thread(http_runs.recent, orch, limit) if orch else []
    return shown_json({"object": "list", "data": [http_runs.public(orch, run) for run in runs]})


@router.get("/v1/runs/{run_id}")
async def run_state(run_id: RunId):
    """Where the run stands: its state, its reply, its open questions and the approvals it asked for."""
    orch, run, missing = _found(run_id)
    return missing or shown_json(_with_cards(orch, run))


def _with_cards(orch, run) -> dict:
    """The state with every card as the approval inbox shows it, so that whoever answers sees what runs."""
    out = http_runs.public(orch, run, full=True)
    found = dict(http_runs.cards(orch, run))
    out["approvals"] = [{**row, **({"card": _approval_projection(found[row["task_id"]], _task_judge(orch)),
                                    "preview": f"/autonomy/tasks/{row['task_id']}/preview"}
                                   if found.get(row["task_id"]) is not None else {})} for row in out["approvals"]]
    return out


class _Events(StreamingResponse):
    """A reader that takes nothing for ten seconds is let go; it can come back with its cursor."""

    async def stream_response(self, send):
        async def bounded(message):
            async with asyncio.timeout(10):
                await send(message)

        await super().stream_response(bounded)


@router.get("/v1/runs/{run_id}/events")
async def run_events(run_id: RunId, request: Request,
                     after: int | None = Query(default=None, ge=0, le=10**12, description=
                                               "Start after this event id, like the Last-Event-ID header.")):
    """The run's events as SSE. Come back with ``Last-Event-ID`` and read on from there: leaving
    never stops the run. The stream ends when nothing more can happen in it."""
    orch, run, missing = _found(run_id)
    if missing is not None:
        return missing
    last = request.headers.get("last-event-id")
    if last is not None:
        if not re.fullmatch("[0-9]{1,12}", last):
            return _error(400, "invalid_cursor", "Last-Event-ID is the id of an event of this run.")
        after = int(last)
    if run.readers >= http_runs.MAX_READERS:
        return _error(429, "too_many_readers", "Too many readers follow this run already.", **{"Retry-After": "5"})
    caller = http_actor(request)

    async def events():
        run.readers += 1
        try:
            async for frame in http_runs.watch(orch, run_id, after, lambda: http_actor(request) == caller):
                yield frame
        finally:
            run.readers -= 1

    return _Events(events(), media_type="text/event-stream",
                   headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _ended(run) -> JSONResponse:
    waiting = f" Its approvals can still be answered with POST /v1/runs/{run.id}/approval." if run.approvals else ""
    return _error(409, "turn_ended", f"This run's turn has ended.{waiting}")


@router.post("/v1/runs/{run_id}/stop", dependencies=[Depends(same_profile)])
async def stop_run(run_id: RunId):
    """Stop the run at its next safe point. A step that is already running may still finish; an
    approval it asked for stays in the inbox."""
    orch, run, missing = _found(run_id)
    if missing is not None:
        return missing
    if not http_runs.stop(run):
        return _ended(run)
    return nocache_json({"ok": True, "run_id": run.id, "stopping": True}, status_code=202)


class RunSteer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    message: str = Field(min_length=1, max_length=4000, description=
        "Guidance for the next step of the running turn. It never grants an approval.")


@router.post("/v1/runs/{run_id}/steer", dependencies=[Depends(same_profile)])
async def steer_run(run_id: RunId, body: RunSteer):
    """Give the working run guidance without stopping it. It approves nothing."""
    orch, run, missing = _found(run_id)
    if missing is not None:
        return missing
    if run.done:
        return _ended(run)
    status, pending = http_runs.steer(run, body.message)
    if status == "queued":
        return nocache_json({"ok": True, "run_id": run.id, "status": status, "pending": pending}, status_code=202)
    if status == "invalid":
        return _error(422, "invalid_message", "The message is empty.")
    if status == "queue_full":
        return _error(409, "steer_queue_full", "Too much guidance waits already. Send it again after the next step.")
    return _error(409, "not_steerable", "The run is not working on an answer yet, or it runs a command. "
                  "Try again when its state is running.")


class RunAnswer(PendingAnswer):
    question_id: str = Field(pattern=r"^[0-9a-f]{32}$", description="The id of one of the run's questions.")


@router.post("/v1/runs/{run_id}/answer", dependencies=[Depends(same_profile)])
async def answer_run(run_id: RunId, body: RunAnswer):
    """Answer a question the run asked (state ``waiting_input``), or refuse to with ``cancel``."""
    orch, run, missing = _found(run_id)
    if missing is not None:
        return missing
    result = http_runs.answer(orch, run, body.question_id, body.answer, other=body.other, cancel=body.cancel)
    if result == "resolved":
        return nocache_json({"ok": True, "run_id": run.id})
    if result == "invalid":
        return _error(422, "invalid_answer", "The question does not take this answer.")
    return _error(404, "question_closed", "This run has no such question open.")


class RunDecision(AutonomyDecisionBody):
    model_config = ConfigDict(extra="forbid")
    task_id: int = Field(ge=1, strict=True, description="Which of the run's approvals.")


@router.post("/v1/runs/{run_id}/approval", dependencies=[Depends(same_profile)])
async def decide_run(run_id: RunId, body: RunDecision):
    """Answer an approval this run asked for: accept, edit, reject or defer. It is the decision of
    the approval inbox (``POST /autonomy/tasks/{id}/decision``), with the same checks and record."""
    orch, run, missing = _found(run_id)
    if missing is not None:
        return missing
    if body.task_id not in run.approvals:
        return _error(404, "approval_not_found", "This run asked for no approval with this number.")
    answer = await autonomy_decide(body.task_id, AutonomyDecisionBody(
        action=body.action, payload=body.payload, reason=body.reason))
    run.wake()          # whoever watches hears of it now
    return answer
