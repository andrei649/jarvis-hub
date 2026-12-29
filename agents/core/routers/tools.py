"""Agentic-tools endpoints — extracted from web.py (CLN-3).

Covers seven non-contiguous routes: `GET /api/tools/toolsets` (H147, the Skills page's grid),
`GET /api/capabilities/hub`, `GET /api/capabilities/hub/scope` and
`POST /api/capabilities/toolsets/switch` (H204, what is on and for whom), `POST /api/context/compress` (H20.3 context
compression), `POST /api/digest/run` (H12.23 multi-source digest), and
`POST /api/schedule/parse` (H10.27 NL→cron). Behavior-frozen move: paths,
methods, guards and bodies are byte-identical to the originals.

The orchestrator is resolved at request time via `get_orch()`. No web.py-owned
singleton is referenced by these handlers, so nothing stays behind in web.py
beyond the route surface.
"""

import asyncio
import logging
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from agents.core.app_state import get_orch
from agents.core.routers._deps import admin_guard, user_guard
from agents.core.web_helpers import nocache_json

logger = logging.getLogger("jarvis.routers.tools")
router = APIRouter(tags=["tools"])


@router.get("/api/tools/toolsets", dependencies=[Depends(admin_guard)])
async def tools_toolsets():
    """H147 — the installed toolsets: which of their tools this hub registered, which need an
    approval, and the settings, provider integrations, environment variables (set or not,
    never a value) and Console pages that configure each. ``wired`` is false when the hub
    has no tool server, so nothing is available. H204: each says where it is switched off
    (``enabled``, ``off_for``), null while ``switches_readable`` is false."""
    from agents.core.capability_hub import toolset_rows

    server = getattr(get_orch(), "tool_rpc", None)
    return nocache_json({**await asyncio.to_thread(toolset_rows, server), "wired": server is not None})


@router.get("/api/capabilities/hub", dependencies=[Depends(admin_guard)])
async def capability_hub(unused_days: int = Query(30, ge=1, le=3650)):
    """H204 — beside the lists of skills and toolsets: the switches that wait for the owner's
    approval, the skills nobody used in ``unused_days`` days (null: not known), whether agents
    may use tools at all, and the profile this hub runs."""
    from agents.core.capability_hub import overview

    orch = get_orch()
    if not orch or getattr(orch, "skills", None) is None:
        return nocache_json({"error": "not initialized"}, status_code=503)
    return nocache_json(await asyncio.to_thread(overview, orch, unused_days))


@router.get("/api/capabilities/hub/scope", dependencies=[Depends(admin_guard)])
async def capability_scope(kind: Literal["skill", "toolset"], name: str = Query(min_length=1, max_length=128),
                           view: str = Query("owner", max_length=80)):
    """H204 — what one skill or toolset reaches: its tools, who serves them and what is still
    to be set up, and for each agent whether a turn of ``view`` (the Inspector's views) is
    offered it and why not. Read-only, asked of the code a turn runs."""
    from agents.core.capability_hub import scope
    from agents.core.inspector import VIEWS
    from agents.core.settings_db import SettingsUnreadable

    orch = get_orch()
    if not orch or getattr(orch, "skills", None) is None:
        return nocache_json({"error": "not initialized"}, status_code=503)
    try:
        return nocache_json(await scope(orch, kind, name, view))
    except LookupError:
        return nocache_json({"error": f"no {kind} named {name!r}", "reason": "not_found"}, status_code=404)
    except ValueError:
        return nocache_json({"error": "unknown view", "reason": "unknown_view", "views": list(VIEWS)}, status_code=400)
    except SettingsUnreadable:
        return nocache_json({"error": "the switches could not be read", "reason": "switches_unavailable"},
                            status_code=503)


class ToolsetSwitchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    toolsets: list[Annotated[str, Field(min_length=1, max_length=32)]] = Field(min_length=1, max_length=64)
    enabled: StrictBool
    agent: str | None = Field(None, max_length=64)


@router.post("/api/capabilities/toolsets/switch", dependencies=[Depends(admin_guard)])
async def switch_toolsets(body: ToolsetSwitchBody):
    """H204 — switch tool groups for every agent, or for ``agent`` only. Off counts from the
    next tool call. On widens what a model may be offered, so it creates one exact approval
    task (202) and changes nothing until that has run. It never adds a tool that the agent's
    own list, the channel or the posture withholds."""
    from agents.core.job_toolsets import CATALOG
    from agents.core.routers.skills import _switch_agent, switch_failure
    from agents.core.skills import switch_approval

    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    ids = list(dict.fromkeys(body.toolsets))
    unknown = [name for name in ids if name not in CATALOG]
    if unknown:
        return nocache_json({"error": f"no tool group named {', '.join(map(repr, unknown[:5]))}", "reason": "not_found",
                             "toolsets": list(CATALOG)}, status_code=404)
    agent, refused = _switch_agent(orch, body.agent, "")
    if refused is not None:
        return refused
    try:
        if body.enabled:
            outcome = await asyncio.to_thread(switch_approval.request_toolsets, orch, ids, agent=agent)
        else:
            outcome = await asyncio.to_thread(switch_approval.disable_toolsets, ids, agent=agent)
    except Exception as exc:
        return switch_failure(exc, "tool group")
    said = {"enabled": body.enabled, "agent": agent or None, "off_everywhere": outcome["off_everywhere"]}
    if outcome.get("status") == "pending":
        return nocache_json({**said, "ok": True, "status": "pending", "enabled": False, "task_id": outcome["task_id"],
                             "pending": outcome["pending"]}, status_code=202)
    if body.enabled and agent and not outcome["changed"] and outcome["off_everywhere"]:
        return nocache_json({**said, "error": f"{', '.join(outcome['off_everywhere'])}: off for every agent; switch it "
                                              "on for every agent", "reason": "off_everywhere"}, status_code=409)
    if outcome["changed"]:
        _record_toolsets_off(orch, outcome["changed"], agent)
        again = getattr(orch, "settings_as_stored", None)      # every reader has it now, not at the next offer
        if callable(again):
            again()
    return nocache_json({**said, "ok": True, "status": outcome.get("status", "applied"), "changed": outcome["changed"],
                         "unchanged": outcome["unchanged"], "unstorable": outcome["unstorable"]})


def _record_toolsets_off(orch, changed: list[str], agent: str) -> None:
    """A switch-off in the intent log. The switch store's own record is the authority."""
    audit = getattr(orch, "intent_log", None)
    if not callable(getattr(audit, "record", None)):
        return
    try:
        audit.record(actor="owner", action="toolset.disable", cause="skills.switch",
                     why=f"the owner switched the tool groups {', '.join(changed)} off for {agent or 'every agent'}",
                     metadata={"toolsets": changed, "agent": agent or None})
    except Exception:
        logger.warning("a toolset switch was not written to the intent log", exc_info=True)


class ContextCompressBody(BaseModel):
    turns: list[dict] = Field(default_factory=list)
    max_tokens: int = Field(2000, ge=100, le=100000)
    keep_recent: int = Field(4, ge=1, le=50)


@router.post("/api/context/compress", dependencies=[Depends(user_guard)])
async def context_compress(body: ContextCompressBody):
    """H20.3 — compress a long turn history (keep recent, digest/summarize older)."""
    orch = get_orch()
    from agents.core.context_compressor import ContextCompressor
    from agents.core.turn_runtime import nothing_sent
    summarizer = None
    if orch is not None:
        async def summarizer(text):  # noqa: E731 — wire the LLM summarizer
            summary = await orch.process(f"Summarize this conversation concisely:\n{text}",
                                         channel="compress")
            return "" if nothing_sent(summary) else summary   # H260: then the fixed digest, not the refusal
    cc = ContextCompressor(summarizer=summarizer, max_tokens=body.max_tokens,
                           keep_recent=body.keep_recent)
    return nocache_json(await cc.compress(body.turns))


class DigestRunBody(BaseModel):
    topic: str = Field("", max_length=200)
    sources: Optional[list[str]] = Field(None, max_length=10)
    limit: int = Field(10, ge=1, le=50)
    # Typed, so a non-numeric weight is a 422 from the framework rather than a
    # ValueError out of `float(weight)` deep in DigestSource.__init__ — which
    # surfaced to the caller as an opaque 500.
    weights: Optional[dict[str, float]] = None


@router.post("/api/digest/run", dependencies=[Depends(user_guard)])
async def digest_run(body: DigestRunBody):
    """H12.23 — composable multi-source digest ranked by weight × idea-reality."""
    from agents.core.digest import build_default_aggregator
    from agents.core.http_client import PluginHTTPClient
    client = PluginHTTPClient.for_plugin("digest")

    async def _fetch(url: str) -> str:
        # Google News answers with a redirect that adds the reader's language. Each hop is
        # checked against the plugin's allowed hosts like the first request.
        resp = await client.get(url, follow_redirects=True)
        resp.raise_for_status()
        return resp.text

    agg = build_default_aggregator(_fetch, weights=body.weights, names=body.sources)
    return nocache_json(await agg.run(body.topic, limit=body.limit))


@router.post("/api/schedule/parse", dependencies=[Depends(user_guard)])
async def schedule_parse(req: Request):
    """H10.27 — parse a natural-language schedule into a cron expression."""
    from agents.core.autonomy.nl_schedule import parse_schedule
    from agents.core.autonomy.schedule_timezone import app_schedule_timezone
    try:
        body = await req.json()
    except Exception:
        body = {}
    text = (body or {}).get("text", "")
    if not text:
        return JSONResponse({"error": "text required"}, status_code=400)
    runner = getattr(get_orch(), "jobs", None)
    try:
        resolver = runner.scheduler_timezone if runner is not None else app_schedule_timezone
        zone = await asyncio.to_thread(resolver)
    except ValueError as exc:
        return nocache_json({"ok": False, "error": str(exc)}, status_code=422)
    result = parse_schedule(text, zone=zone)
    if romanian := result.pop("error_ro", None):
        from agents.core import owner_language

        if await asyncio.to_thread(owner_language.of, text) == owner_language.ROMANIAN:
            result["error"] = romanian
    return nocache_json(result, status_code=200 if result.get("ok") else 422)
