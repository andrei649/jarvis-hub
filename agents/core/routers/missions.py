"""Mission Workspaces endpoints (roadmap 0.32) — `/api/missions`.

Thin governed surface over ``orch.missions`` (MissionStore): create a workspace
with a plan + budget, walk its pause/resume-able state machine, mark plan steps,
and read its budget + audit-trail. Reads are open (HUD polls them); every
*mutating* route is user-guarded (SEC-2), and the budget is a hard backend bound
— a step that exhausts it auto-fails the mission (a 409, not silent overrun).
"""

import logging

from core.log_safe import log_safe

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from agents.core.app_state import get_orch
from agents.core.routers._deps import user_guard
from agents.core.session_access import without_words
from agents.core.web_helpers import nocache_json

logger = logging.getLogger("jarvis.web")

router = APIRouter(tags=["missions"])


_BAD_PLAN_STEP = "a plan step is a title, or {title, parent} where parent is the index of an earlier step"


def _store():
    orch = get_orch()
    return getattr(orch, "missions", None) if orch else None


def _mission_payload(store, m) -> dict:
    d = m.to_dict()
    d["budget"] = store.budget_status(m.id)
    return _shown(d)


def _shown(row: dict) -> dict:
    """A mission for whoever asks (H435): a guest sees its state and budget, not what it is for,
    its steps' names or their results. The store keeps no author, so this holds for one they
    created too."""
    return without_words(row, "title", "goal", "result", "detail")


@router.get("/api/missions", dependencies=[Depends(user_guard)])
async def missions_list(status: str = Query(None), limit: int = Query(50, ge=1, le=500)):
    """List mission workspaces (most-recent first), optionally by status."""
    store = _store()
    if store is None:
        return nocache_json({"missions": []})
    return nocache_json({"missions": [_shown(m.to_dict()) for m in store.list(status=status, limit=limit)]})


@router.post("/api/missions", dependencies=[Depends(user_guard)])
async def missions_create(req: Request):
    """Create a workspace. Body: {title, goal?, plan?, max_steps?, max_seconds?}; a plan
    entry is a step title or {title, parent?}, parent the index of an earlier step (H666)."""
    store = _store()
    if store is None:
        return JSONResponse({"error": "missions not available"}, status_code=503)
    try:
        body = await req.json()
    except Exception:
        body = {}
    from agents.core.autonomy.missions import MissionError, DEFAULT_MAX_STEPS, DEFAULT_MAX_SECONDS
    try:
        m = store.create(
            title=(body or {}).get("title", ""),
            goal=(body or {}).get("goal", ""),
            plan=(body or {}).get("plan") or [],
            max_steps=int((body or {}).get("max_steps", DEFAULT_MAX_STEPS)),
            max_seconds=int((body or {}).get("max_seconds", DEFAULT_MAX_SECONDS)),
        )
    except (MissionError, ValueError, TypeError) as e:
        # Fixed message keyed on the failure category — the exception object never
        # reaches the response (CodeQL: no info exposure); detail is logged instead.
        logger.debug("mission create rejected: %s", log_safe(str(e)))
        if getattr(e, "code", None) == "bad_plan_step":
            return JSONResponse({"error": _BAD_PLAN_STEP, "code": "bad_plan_step"}, status_code=400)
        return JSONResponse({"error": "invalid mission parameters"}, status_code=400)
    return nocache_json({"ok": True, "mission": _mission_payload(store, m)})


@router.get("/api/missions/{mission_id}", dependencies=[Depends(user_guard)])
async def mission_get(mission_id: int):
    """Mission detail + budget + audit-trail events."""
    store = _store()
    if store is None:
        return JSONResponse({"error": "missions not available"}, status_code=503)
    m = store.get(mission_id)
    if m is None:
        return JSONResponse({"error": "mission not found"}, status_code=404)
    payload = _mission_payload(store, m)
    payload["events"] = _shown([e.to_dict() for e in store.events(mission_id)])
    return nocache_json(payload)


# Fixed, request-data-free sentences for each MissionError cause. Keyed on the literal
# `code` the raise site sets (agents/core/autonomy/missions.py), never on the exception
# text, which interpolates mission ids and step indices.
_REFUSAL_MESSAGES = {
    "mission_not_found": "mission not found",
    "mission_not_active": "mission is not active — start or resume it first",
    "illegal_transition": "operation not allowed in current mission state",
    "step_out_of_range": "no such step index in this mission's plan",
    "invalid_step_status": "step status must be one of: done, failed, skipped",
    "title_required": "mission title required",
    "mission_error": "operation not allowed in current mission state",
}


def _transition(mission_id: int, op: str, **kwargs):
    """Shared body for the state-machine endpoints: 404 unknown, 409 illegal/budget."""
    store = _store()
    if store is None:
        return JSONResponse({"error": "missions not available"}, status_code=503)
    if store.get(mission_id) is None:
        return JSONResponse({"error": "mission not found"}, status_code=404)
    from agents.core.autonomy.missions import MissionError, BudgetExceeded
    try:
        m = getattr(store, op)(mission_id, **kwargs)
    except BudgetExceeded as e:
        # Category-fixed messages; the exception never flows to the body (CodeQL).
        # op is an internal literal; mission_id (a path param) is omitted from the
        # log so no user-traced value reaches the sink — the sanitized exception
        # text already carries the id.
        logger.debug("mission op=%s budget exhausted: %s", op, log_safe(str(e)))
        return JSONResponse(
            {"error": "mission step budget exhausted", "budget_exceeded": True},
            status_code=409)
    except MissionError as e:
        logger.debug("mission op=%s rejected: %s", op, log_safe(str(e)))
        # One fixed sentence per CAUSE, keyed on the exception's literal `code`. The
        # exception TEXT still never reaches the body — it interpolates ids and statuses —
        # so this is the only way to tell these apart without leaking request data.
        #
        # It used to be a single string for all of them, and for two of the finish_step
        # causes that string was not vague but wrong: an out-of-range index and an invalid
        # status are not mission-state problems, yet the body blamed mission state and the
        # HUD duly told the operator to start or resume the mission — advice that cannot be
        # followed and does not address what actually went wrong.
        code = getattr(e, "code", "mission_error")
        return JSONResponse(
            {"error": _REFUSAL_MESSAGES.get(code, _REFUSAL_MESSAGES["mission_error"]),
             "code": code},
            status_code=409)
    return nocache_json({"ok": True, "mission": _mission_payload(store, m)})


@router.post("/api/missions/{mission_id}/start", dependencies=[Depends(user_guard)])
async def mission_start(mission_id: int):
    return _transition(mission_id, "start")


@router.post("/api/missions/{mission_id}/pause", dependencies=[Depends(user_guard)])
async def mission_pause(mission_id: int):
    return _transition(mission_id, "pause")


@router.post("/api/missions/{mission_id}/resume", dependencies=[Depends(user_guard)])
async def mission_resume(mission_id: int):
    return _transition(mission_id, "resume")


@router.post("/api/missions/{mission_id}/complete", dependencies=[Depends(user_guard)])
async def mission_complete(mission_id: int):
    return _transition(mission_id, "complete")


@router.post("/api/missions/{mission_id}/cancel", dependencies=[Depends(user_guard)])
async def mission_cancel(mission_id: int):
    return _transition(mission_id, "cancel")


@router.post("/api/missions/{mission_id}/steps/{idx}/finish", dependencies=[Depends(user_guard)])
async def mission_finish_step(mission_id: int, idx: int, req: Request):
    """Mark plan step ``idx`` terminal. Body: {status?: done|failed|skipped, result?}.

    Charges the step budget; exhausting it auto-fails the mission (409)."""
    try:
        body = await req.json()
    except Exception:
        body = {}
    return _transition(
        mission_id, "finish_step", idx=idx,
        status=(body or {}).get("status", "done"),
        result=(body or {}).get("result"),
    )
