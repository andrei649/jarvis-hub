"""Model Arena / Blind Comparison endpoints (H10.19) — extracted from web.py (CLN-3)."""

from fastapi import APIRouter, Request, Depends
from agents.core import agent_overrides
from agents.core.routers._deps import user_guard
from agents.core.routers._component import require_component
from fastapi.responses import JSONResponse

from agents.core.session_access import kept_apart, without_words
from agents.core.web_helpers import MaskedRoute, error_json, nocache_json
from agents.core.app_state import get_orch
from agents.core.turn_runtime import not_answered, nothing_sent


router = APIRouter(tags=["arena"], route_class=MaskedRoute)      # H495


def _shown(arena, match: dict) -> dict:
    """H435: a guest reads the question and the answers of a guest's match, not of another's."""
    return match if arena.by_guest(match["id"]) else without_words(match, "query", "response")


@router.post("/api/arena/run", dependencies=[Depends(user_guard)])
async def arena_run(req: Request):
    """Create a blind match. Body: {query, candidates:{model:response}} or
    {query, agents:[id,...]} to run the query against those agents live."""
    orch, arena, err = require_component("arena", "arena not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = {}
    query = (body or {}).get("query", "")
    if not query:
        return JSONResponse({"error": "query required"}, status_code=400)
    candidates = (body or {}).get("candidates") or {}
    if not candidates:
        agents = (body or {}).get("agents") or []
        if len(agents) < 2 or not orch:
            return JSONResponse({"error": "provide candidates or >=2 agents"}, status_code=400)
        # H260: a refusal is not an answer to vote on, and it names the agent. One that is off is
        # known before any model is asked; a model that cannot answer, when its turn comes.
        for aid in agents:
            if isinstance(aid, str) and (off := agent_overrides.refusal_here(orch, aid, "arena")):
                return JSONResponse({"error": off}, status_code=409)
        for aid in agents:
            try:
                reply = await orch.handle_input(query, channel="arena", agent_override=aid)
                if nothing_sent(reply):
                    return JSONResponse({"error": reply}, status_code=409)
                candidates[aid] = f"[error:{reply}]" if not_answered(reply) else reply
            except Exception as e:
                candidates[aid] = f"[error:{e}]"
    try:
        match = arena.create_match(query, candidates, guest=kept_apart())
    except ValueError as e:
        return error_json(e, 400, "invalid match request")
    return nocache_json({"ok": True, "match": match})


@router.post("/api/arena/vote", dependencies=[Depends(user_guard)])
async def arena_vote(req: Request):
    """Vote for a label; reveals the mapping and updates ELO/win-rate."""
    _, arena, err = require_component("arena", "arena not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = {}
    match_id = (body or {}).get("match_id", "")
    winner = (body or {}).get("winner", "")
    if not match_id or not winner:
        return JSONResponse({"error": "match_id and winner required"}, status_code=400)
    try:
        return nocache_json({"ok": True, "match": _shown(arena, arena.vote(match_id, winner))})
    except KeyError:
        return JSONResponse({"error": "unknown match"}, status_code=404)
    except ValueError as e:
        return error_json(e, 400, "invalid vote")


@router.get("/api/arena/match/{match_id}", dependencies=[Depends(user_guard)])
async def arena_match(match_id: str):
    _, arena, err = require_component("arena", "arena not available")
    if err is not None:
        return err
    m = arena.get_match(match_id)
    if m is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return nocache_json(_shown(arena, m))


@router.get("/api/arena/leaderboard", dependencies=[Depends(user_guard)])
async def arena_leaderboard():
    orch = get_orch()
    arena = getattr(orch, "arena", None) if orch else None
    if arena is None:
        return nocache_json({"leaderboard": []})
    return nocache_json({"leaderboard": arena.leaderboard()})
