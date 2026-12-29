"""Human Review Queue endpoints (H10.25) — extracted from web.py (CLN-3)."""

from fastapi import APIRouter, Request, Query, Depends
from agents.core.routers._deps import refused_to_guests, user_guard
from agents.core.routers._component import require_component
from fastapi.responses import JSONResponse

from agents.core.web_helpers import nocache_json, error_json, logger
from agents.core.app_state import get_orch
from agents.core.session_access import without_words


router = APIRouter(tags=["review"])


def _shown(row: dict) -> dict:
    """A flagged turn for whoever asks (H435): a guest sees that it waits, not what was said
    in it or what the reviewer wrote about it."""
    return without_words(row, "reason", "notes", "rubric", "input", "expected", "output")


@router.get("/api/review/queue", dependencies=[Depends(user_guard)])
async def review_queue_list(status: str = Query("", max_length=20)):
    orch = get_orch()
    q = getattr(orch, "review_queue", None) if orch else None
    if q is None:
        return nocache_json({"items": [], "rubric_criteria": []})
    from agents.core.observability.review_queue import RUBRIC_CRITERIA
    return nocache_json({"items": [_shown(item) for item in q.list(status or None)], "rubric_criteria": RUBRIC_CRITERIA})


@router.get("/api/review/stats")
async def review_queue_stats():
    orch = get_orch()
    q = getattr(orch, "review_queue", None) if orch else None
    if q is None:
        return nocache_json({"stats": {}})
    return nocache_json({"stats": q.stats()})


@router.post("/api/review/flag", dependencies=[Depends(user_guard)])
async def review_queue_flag(req: Request):
    """Manually flag a trace for review. Body: {trace, reason?}."""
    _, q, err = require_component("review_queue", "review queue not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = {}
    trace = (body or {}).get("trace")
    if not trace:
        return JSONResponse({"error": "trace required"}, status_code=400)
    return nocache_json({"ok": True, "item": _shown(q.flag(trace, (body or {}).get("reason", "manual")))})


@router.post("/api/review/{item_id}/vote", dependencies=[Depends(user_guard)])
async def review_queue_vote(item_id: str, req: Request):
    """Record a thumbs up/down + rubric for a queued item."""
    _, q, err = require_component("review_queue", "review queue not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = {}
    try:
        item = q.review(item_id, (body or {}).get("verdict", ""),
                        (body or {}).get("rubric"), (body or {}).get("notes", ""))
    except ValueError as e:
        return error_json(e, 400, "invalid review verdict")
    if item is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return nocache_json({"ok": True, "item": _shown(item)})


@router.post("/api/review/{item_id}/dataset", dependencies=[Depends(user_guard)])
async def review_queue_to_dataset(item_id: str, req: Request):
    """Promote a reviewed item into an eval dataset (H9.3b)."""
    refused = refused_to_guests("Only the owner makes a dataset from what was said.")
    if refused is not None:
        return refused
    _, q, err = require_component("review_queue", "review queue not available")
    if err is not None:
        return err
    item = q.get(item_id)
    if item is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    try:
        body = await req.json()
    except Exception:
        body = {}
    name = (body or {}).get("dataset", "review_flagged")
    case = q.to_eval_case(item)
    # WFL-088: an item with no prompt cannot be replayed — refusing beats
    # minting a case that burns a live inference and scores a fabricated 1.0.
    if not str(case.get("prompt") or "").strip():
        return JSONResponse({"error": "item has no prompt to replay"}, status_code=400)
    gold = (body or {}).get("expect_contains")
    if isinstance(gold, str) and gold.strip():
        case["expect_contains"] = gold.strip()
    try:
        from agents.core.observability.datasets import DatasetStore
        store = DatasetStore()
        cases = store.load(name) or []
        # Idempotent per trace: re-promoting replaces the item's case.
        trace_id = case["metadata"]["trace_id"]
        cases = [
            c for c in cases
            if (c.get("metadata") or {}).get("trace_id") != trace_id
        ]
        cases.append(case)
        version = store.save_version(name, cases)
    except Exception:
        logger.exception("review dataset write failed")
        return JSONResponse({"error": "dataset write failed", "code": 500}, status_code=500)
    q.mark_in_dataset(item_id)
    return nocache_json({"ok": True, "dataset": name, "version": version, "case": _shown(case)})
