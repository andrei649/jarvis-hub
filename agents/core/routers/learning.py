"""Learning-loop endpoints — extracted from web.py (CLN-3).

Covers the learning surface: propose agent promotions into the decision inbox
(`/api/learning/propose`), propose prompt optimizations (`/api/learning/evolve`),
the learning overview (`/learning`), manual bench-agent promotion
(`/learning/promote`), live learning stats for SystemsPanel (`/learning/stats`), the
one payload the memory map is drawn from (`/api/learning/graph`, H445), and the finished
background reviews the owner has not read about (`/api/learning/review-notices`, H403).

The orchestrator (which owns `learning`, `agents`, `_run_learning_loop`, and
`promote_bench_agent`) is resolved at request time via `get_orch()` (late binding
to `web.orch`), matching the other extracted routers — no static import edge into
web. Behavior is unchanged: handlers branch on a missing/partial orchestrator
exactly as the inline versions did.
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from agents.core.app_state import get_orch
from agents.core.memory.learning_graph import build_learning_graph
from agents.core.routers._deps import admin_guard, user_guard
from agents.core.routers.dashboard import read_journey
from agents.core.routers.integrations_setup import same_origin_write
from agents.core.routers.memory_kg import read_kg_map
from agents.core.routers.skills import skill_switch_view
from agents.core.web_helpers import MaskedRoute, nocache_json

logger = logging.getLogger("jarvis.web")

router = APIRouter(tags=["learning"], route_class=MaskedRoute)      # H495


@router.post("/api/learning/propose", dependencies=[Depends(admin_guard)])
async def learning_propose():
    """Run the learning loop now: propose agent promotions into the decision inbox."""
    orch = get_orch()
    if not orch or not hasattr(orch, "_run_learning_loop"):
        return JSONResponse({"error": "not available"}, status_code=503)
    proposals = await orch._run_learning_loop()
    return nocache_json({"ok": True, "proposed": proposals, "count": len(proposals)})


@router.post("/api/learning/evolve", dependencies=[Depends(admin_guard)])
async def learning_evolve():
    """DRA-41 — propose prompt optimizations into the decision inbox now.

    The self-evolution twin of `/api/learning/propose`. Also runs unattended on
    the weekly learning-loop cadence; this route is the "run it now" surface.
    Proposals are gated: approving one does not hot-swap a live prompt, it points
    the owner at the existing prompt-VC commit route.
    """
    orch = get_orch()
    if not orch or not hasattr(orch, "_run_prompt_evolution"):
        return JSONResponse({"error": "not available"}, status_code=503)
    proposals = await orch._run_prompt_evolution()
    return nocache_json({"ok": True, "proposed": proposals, "count": len(proposals)})


_EMPTY_MAP = {"entities": [], "relations": [], "clipped": False, "relations_clipped": False, "error": None}


@router.get("/api/learning/review-notices", dependencies=[Depends(admin_guard)])
async def learning_review_notices():
    """H403 — the background reviews that finished and the owner has not read about, newest first.
    Reading them uses none up; the next chat reply shows what still waits, as before."""
    orch = get_orch()
    waiting = getattr(orch, "waiting_review_notices", None)
    return nocache_json({"notices": waiting() if callable(waiting) else []})


@router.post("/api/learning/review-notices/{notice_id}/read",
             dependencies=[Depends(admin_guard), Depends(same_origin_write)])
async def learning_review_notice_read(notice_id: str = Path(pattern=r"^[0-9a-f]{16}$")):
    """The owner has read this one (Dismiss): it is not shown again, in chat neither."""
    orch = get_orch()
    if orch is None:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    return nocache_json({"ok": True, "waiting": await orch.review_notice_read(notice_id)})


@router.get("/api/learning/graph", dependencies=[Depends(user_guard)])
async def learning_graph(limit: int = Query(500, ge=1, le=1000)):
    """H445 — everything it learned as one graph, oldest first: the knowledge graph's
    entities and relations, the facts it keeps and the skills, each under the id its edit
    and its delete take (``memory/learning_graph.py``). Never an entity's property values.

    ``limit`` bounds each kind on its own; ``clipped`` says which was cut. ``missing`` names
    a store that could not be read (``graph`` | ``rings`` | ``skills`` | ``facts``): the rest
    is still answered, and what is absent is never passed off as empty."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    kg, missing = _EMPTY_MAP, []
    if getattr(getattr(orch, "memory", None), "graph", None) is None:
        missing.append("graph")
    else:
        try:
            kg = await read_kg_map(orch, limit)
            if kg["error"]:
                missing.append("graph")
        except Exception:
            logger.warning("learning graph: the knowledge graph could not be read", exc_info=True)
            missing.append("graph")
    entries, drift, unread = await read_journey(orch)
    installed: dict = {}
    try:
        installed = await asyncio.to_thread(skill_switch_view, orch)
    except Exception:
        logger.warning("learning graph: the skills could not be read", exc_info=True)
        unread = [*unread, "skills"]
    if "skills" in unread:
        # Half a skill (learned but not whether it is switched off, or the reverse) would
        # be drawn as something it may not be.
        installed, entries = {}, [it for it in entries if it["store"] != "skill"]
    missing += [name for name in ("rings", "facts", "skills") if name in unread]
    body = build_learning_graph(kg["entities"], kg["relations"], entries, installed, limit=limit)
    body["clipped"].update(entity=kg["clipped"], relation=kg["relations_clipped"])
    body["missing"] = missing
    if drift:
        body["drift"] = drift
    return nocache_json(body)


@router.get("/learning", dependencies=[Depends(user_guard)])
async def get_learning():
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    return {
        "stats": orch.learning.get_stats(active_ids=set(orch.agents.keys())),
        "optimizations": {
            aid: orch.learning.optimize_prompt(aid)
            for aid in orch.agents
        },
        "promotion_suggestions": orch.learning.suggest_promotions(active_ids=set(orch.agents.keys())),
    }


class PromoteRequest(BaseModel):
    bench_agent: str


@router.post("/learning/promote", dependencies=[Depends(admin_guard)])
async def learning_promote(body: PromoteRequest):
    """Manually promote a bench agent to active status."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    bench_id = body.bench_agent.strip().lower()
    if not bench_id:
        return JSONResponse({"error": "bench_agent is required"}, status_code=400)
    promoted = orch.promote_bench_agent(bench_id)
    if not promoted:
        # Honest result: a no-op (unknown bench id, or already active) is not a
        # success — say so with 404 so the HUD shows an error, not a fake "ok".
        return JSONResponse(
            {"ok": False, "bench_agent": bench_id, "promoted": False,
             "error": f"'{bench_id}' is not a promotable bench agent (unknown or already active)"},
            status_code=404,
        )
    return nocache_json({
        "ok": True,
        "bench_agent": bench_id,
        "promoted": promoted,
        "active_agents": list(orch.agents.keys()),
    })


@router.get("/learning/stats", dependencies=[Depends(user_guard)])
async def learning_stats():
    """Live learning stats for SystemsPanel."""
    orch = get_orch()
    if not orch or not hasattr(orch, 'learning') or not orch.learning:
        return nocache_json({"interactions_total": 0, "success_rate": 0, "prompt_optimizations": [], "promotion_candidates": [], "demotion_warnings": []})
    try:
        stats = orch.learning.get_stats()
        # `agents_tracked` is a COUNT; iterating it raised TypeError on every call.
        # `agent_ids` is the list this always meant.
        active_ids = list(stats.get("agent_ids") or [])
        optimizations = []
        for aid in active_ids:
            opt = orch.learning.optimize_prompt(aid) if hasattr(orch.learning, 'optimize_prompt') else None
            if opt:
                optimizations.append({"agent": aid, "before": "", "after": opt, "improvement": ""})
        promotions = orch.learning.suggest_promotions(active_ids) if hasattr(orch.learning, 'suggest_promotions') else []
        promos = [{"agent": p.get("bench_agent", p.get("agent", "")), "triggers": p.get("count", 0), "threshold": p.get("threshold", 0)} for p in promotions]
        total = stats.get("total_interactions", 0)
        successful = stats.get("successful", 0)
        rate = successful / total if total > 0 else 0
        return nocache_json({
            "interactions_total": total,
            "success_rate": round(rate, 3),
            "prompt_optimizations": optimizations,
            "promotion_candidates": promos,
            "demotion_warnings": [],
        })
    except Exception:
        # Zeros here are a claim: "the hub has had 0 interactions with a 0% success
        # rate", which the SystemsPanel renders as a real reading. A failed read is
        # a different fact, so say which one this is.
        logger.warning("learning stats read failed", exc_info=True)
        return nocache_json({
            "interactions_total": None, "success_rate": None,
            "prompt_optimizations": [], "promotion_candidates": [],
            "demotion_warnings": [],
            "available": False,
            "degraded": {"source": "learning", "reason": "read-failed"},
        })
