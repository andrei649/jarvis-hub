"""``GET /v1/toolsets`` and ``GET /v1/skills``: what this hub can do for whoever asks (H477).

Two kinds of caller. A request with an ``Authorization: Bearer`` header is a client of the
OpenAI-compatible API and is judged by that key alone, as on ``/v1/models``; it never falls back to
what this computer is trusted with. Any other request needs a hub sign-in, as every user route does.
The answer (``toolset_discovery``) is what a turn of that caller is offered, read from what is
registered now."""
from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from .. import toolset_discovery
from ..app_state import get_orch
from ..openai_api.protocol import ApiError
from ..web_helpers import shown_json
from . import openai_compat
from ._deps import _web, user_guard

router = APIRouter(tags=["discovery"])

_AGENT = Query(default="jarvis", max_length=64, description="Whose turn: an agent of this hub.")


async def _caller(request: Request):
    """``(who asks, the agents they may name)``. Raises the refusal of the door they came to."""
    orch = get_orch()
    if request.headers.get("authorization", "").partition(" ")[0].lower() == "bearer":
        key = await openai_compat._admit(request)
        return toolset_discovery.of_key(key), openai_compat._agents(openai_compat._orch(), key)
    await user_guard(request)
    return toolset_discovery.of_request(_web()._web_principal(request)), list(getattr(orch, "agents", None) or {})


async def _answer(request: Request, agent: str, look) -> JSONResponse:
    try:
        caller, agents = await _caller(request)
    except ApiError as exc:
        return openai_compat._error(exc)
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503, headers={"Cache-Control": "no-store"})
    if agent not in agents:
        return JSONResponse({"error": "agent_not_found", "detail": "This hub has no such agent for you."},
                            status_code=404, headers={"Cache-Control": "no-store"})
    return shown_json(await look(orch, caller, agent))


@router.get("/v1/toolsets")
async def list_toolsets(request: Request, agent: str = _AGENT):
    """The tool groups of this hub and the tools in each, as a turn of the caller is offered them.
    The owner sees every registered tool, with the reason when a turn does not get it."""
    return await _answer(request, agent, toolset_discovery.toolsets)


@router.get("/v1/skills")
async def list_skills(request: Request, agent: str = _AGENT):
    """The skills that are open to a turn of the caller, each with its commands if it has any."""
    return await _answer(request, agent, toolset_discovery.skills)
