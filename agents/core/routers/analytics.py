"""Analytics / cost / traces / reflection endpoints — extracted from web.py (CLN-3).

Covers the observability read surface across four address spaces:

* `/api/analytics/*` — per-agent LLM usage + cost summary (H7.10), the usage insights of a
  period (H417), model-tier
  classification, and the on-device-vs-cloud locality counter-metric (MOONSHOT §6).
* `/api/cost` — estimated $ cost per agent + per day off the tracer (H10.24).
* `/api/traces/*` — the H9.2 Trace Explorer (list / get / clear) over the
  in-memory trace ring buffer.
* `/api/admin/traces/*` — the turns of the last fourteen days, without their words, as
  rows and as an OpenTelemetry file (H282).
* `/api/reflection/*` — nightly reflection status + manual trigger (H5.15).

Orchestrator-only: every handler reads its subsystem off the live orchestrator
(`orch.run_history` / `orch.reflector` / `orch.tracer`) via `get_orch()`, with no
web-module globals. The cost/model-tier handlers are pure leaf calls into
`core.cost_tracker`.
"""

import asyncio
import contextlib
import json as _json
import sqlite3
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from agents.core.app_state import get_orch
from agents.core.routers._deps import admin_guard, refused_to_guests, user_guard
from agents.core.session_access import without_words
from agents.core.web_helpers import error_json, nocache_json, safe_reflect

router = APIRouter(tags=["observe"])


# ── H22 first-party local analytics: beacon ingest ───────────────────

class AnalyticsEvent(BaseModel):
    """Validated body for the public analytics beacon (H22).

    Deliberately tiny: a page-view / custom event. Nothing sensitive — `props`
    is a small free-form bag, `session_id` is an opaque per-visit token (not a
    user id). Lengths are bounded so the public ingest can't bloat the table;
    the store clips again as a backstop. extra='forbid' rejects junk keys."""

    model_config = {"extra": "forbid"}

    name: str = Field(..., min_length=1, max_length=128)
    path: str | None = Field(default=None, max_length=512)
    referrer: str | None = Field(default=None, max_length=512)
    session_id: str | None = Field(default=None, max_length=128)
    props: dict | None = Field(default=None)

    @field_validator("name")
    @classmethod
    def _no_first_run_step(cls, v):
        """The first run's steps are read from the same table, and this route asks nobody who
        they are: a step is recorded, and the first task checked, by its own route (H630)."""
        if v.startswith("funnel."):
            raise ValueError("a first-run step is recorded with POST /api/onboarding/funnel")
        return v

    @field_validator("props")
    @classmethod
    def _bound_props(cls, v):
        """Bound the one free-form field at the parse layer (review #2): the other
        fields are length-capped, but ``props`` was unbounded → reject (422) an
        oversized bag rather than buffer/parse it."""
        if v is None:
            return v
        if len(v) > 30:
            raise ValueError("props has too many keys (max 30)")
        if len(_json.dumps(v, ensure_ascii=False)) > 2048:
            raise ValueError("props too large (max 2048 bytes serialized)")
        return v


@router.post("/api/analytics/event")
async def ingest_analytics_event(event: AnalyticsEvent):
    """Ingest a single first-party analytics event (privacy-first, local-only).

    Public beacon by design (page-view tracking must work without auth), but it
    is rate-limited by the global unauthenticated throttle and writes nothing
    sensitive — a single bounded INSERT into the local events table. Aggregation
    happens on read (`/api/analytics/*` KPIs), Plausible-style. CLN-3: route lives
    here; auth-matrix classifies it INTENTIONALLY_OPEN (public ingress, mints
    nothing)."""
    from agents.core import analytics_store
    try:
        # record_event does a blocking SQLite INSERT+commit (and an occasional
        # prune sweep); offload it so this high-traffic public beacon can't stall
        # the event loop per page view.
        event_id = await asyncio.to_thread(
            analytics_store.record_event,
            event.name,
            path=event.path,
            referrer=event.referrer,
            props=event.props,
            session_id=event.session_id,
        )
        return nocache_json({"ok": True, "id": event_id})
    except Exception as e:
        return error_json(e, 200, "analytics ingest failed", extra={"ok": False})


@router.get("/api/analytics/cost")
async def get_analytics_cost():
    """Return per-agent LLM usage and cost summary (H7.10)."""
    from agents.core.cost_tracker import get_summary
    return get_summary()


@router.get("/api/analytics/session-usage", dependencies=[Depends(admin_guard)])
async def get_session_usage(session_id: str = Query("default", min_length=1, max_length=200)):
    """H403/H443 — what one conversation has used, in all and by purpose: its turns
    (``turn``) and the post-turn learning reviews made for it (``background_review``, a
    ``/refine`` included), each with calls, tokens, cost and ``unmeasured_calls`` (calls
    that were dispatched and never certified by the provider: a review cancelled or
    failed mid-call). ``found`` is false for a conversation the ledger has no row for."""
    from agents.core.cost_tracker import session_usage

    row = await asyncio.to_thread(session_usage, session_id)
    return nocache_json({"session_id": session_id, "found": row is not None, "usage": row})


@router.get("/api/analytics/insights", dependencies=[Depends(admin_guard)])
async def get_usage_insights(days: int = Query(30, ge=1, le=365)):
    """H417 — what the hub measured over the last ``days`` UTC days: calls, tokens and
    estimated cost by day and model with the source of the counts, what the cloud providers'
    own counts come to and what of it is not confirmed (``cloud_requests``, H143), chats and messages, which tools replies called and in
    which order, how the calls of each tool ended by day (``tool_outcomes``, H047), the hours and weekdays messages came in, how agents' runs went, the skills
    used and what was learned (``observability/usage_insights.py``). Read-only, no model.
    ``missing`` names a store that could not be read; its part is null, never a zero.
    ``monitoring`` is the answer of ``/api/analytics/monitoring``."""
    from agents.core.observability.usage_insights import insights

    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    return nocache_json(await insights(orch, days))


@router.get("/api/analytics/turn-limits", dependencies=[Depends(admin_guard)])
async def get_turn_limits():
    """H286 — what one answer may spend, as it is enforced now: time, model turns, money, tries and
    sub-agents, each with its unit, the setting it comes from and what happens when it is reached
    (``turn_limits.py``). A limit that cannot be read has ``source: unknown`` and no value."""
    from agents.core.turn_limits import effective_limits

    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    return nocache_json({"limits": await asyncio.to_thread(effective_limits, orch)})


@router.get("/api/analytics/monitoring", dependencies=[Depends(admin_guard)])
async def get_monitoring():
    """H047 — is the measuring itself working? For each record the figures are read from: kept
    or not, since when, when last written, and what is wrong with it
    (``observability/monitoring.py``). Read-only; asking sends nothing anywhere. ``exported_to``
    names the collector that turns' traces are sent to, "" for none (H282)."""
    from agents.core.observability.monitoring import monitoring

    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    return nocache_json(await asyncio.to_thread(monitoring, orch))


@router.get("/api/analytics/model-tiers")
async def get_model_tiers():
    """Return per-agent model tier classification and usage summary."""
    from agents.core import cost_tracker

    summary = cost_tracker.get_summary()

    def classify_tier(model: str) -> str:
        m = (model or "").lower()
        if m.startswith("custom:"):
            # The meter names a named endpoint as "custom:<key>/<model>"; the key is the
            # owner's word for a machine and says nothing about the model.
            m = m.partition("/")[2]
        if not m or m == cost_tracker.UNPRICED_MODEL:
            # The router could not name what ran. It is not a tier — putting it in
            # "standard" would claim a mid-priced cloud turn we never measured, which
            # is the same confident-wrong answer the meter itself stopped giving.
            return "unknown"
        if "local" in m or m == "default":
            return "local"
        if "haiku" in m or "mini" in m or "flash" in m:
            return "fast"
        if "opus" in m:
            return "heavy"
        return "standard"

    tiers: dict[str, list] = {"local": [], "fast": [], "standard": [], "heavy": [],
                              "unknown": []}
    for agent_name, data in summary.get("agents", {}).items():
        # An agent whose figure the meter could not complete belongs in `unknown`
        # whatever its last model id says. Classifying on the STRING alone only ever
        # caught the literal sentinel, so an agent that ran `grok-4.6` — a real model
        # nobody here has priced — landed under `standard` with a $0.00 cost, which is
        # the confident-wrong answer this endpoint's own comment says it stopped giving.
        # The flag is the thing that knows; the id only looks like it does.
        unpriced = int(data.get("unpriced_calls", 0))
        tier = "unknown" if unpriced else classify_tier(data.get("model", "default"))
        tiers[tier].append({
            "agent": agent_name,
            "model": data.get("model", "unknown"),
            "calls": data.get("calls", 0),
            "cost_usd": data.get("cost_usd", 0),
            # Carried per row so a surface printing a dollar amount can say how many of
            # this agent's runs it does not cover, rather than implying it covers all.
            "unpriced_calls": unpriced,
            "priced": unpriced == 0,
        })

    return {
        "tiers": tiers,
        "total_cost_usd": summary.get("total_cost_usd", 0),
        "unpriced_calls": summary.get("unpriced_calls", 0),
        "tier_counts": {k: len(v) for k, v in tiers.items()},
    }


@router.get("/api/analytics/locality")
async def analytics_locality():
    """% of agent runs served on-device vs cloud (MOONSHOT §6 counter-metric).

    Drives the HUD Trust mode's "%-local" meter with a REAL number from the run
    history's route field — `local_pct` is null until there's at least one routed
    run, so the meter shows "—" rather than a fabricated 100%."""
    orch = get_orch()
    rh = getattr(orch, "run_history", None) if orch else None
    if rh is None:
        return nocache_json({"local_pct": None, "local": 0, "cloud": 0,
                              "unknown": 0, "total": 0})
    return nocache_json(rh.locality())


@router.get("/api/metrics/north-star")
async def metrics_north_star(days: int = Query(7, ge=1, le=90)):
    """The MOONSHOT §6 metric set in one call — north-star + counter-metrics.

    Weekly autonomous actions *accepted* per active user, plus interrupt rate,
    reject rate, %-local, and p95 per-turn non-LLM latency. Open like the sibling
    analytics/locality + traces meters (non-sensitive aggregate counts; the whole
    app is localhost-only until a token is set). Single-user today, so the meter
    reports `active_users` honestly rather than fabricating a fleet."""
    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    queue = getattr(orch, "autonomy_queue", None)
    if queue is None:
        return nocache_json({"error": "autonomy queue not available"}, status_code=503)
    from agents.core.observability.north_star import compute_north_star
    # Mirror the worker's local-time night window (autonomy.night_start/end) so the
    # night-shift split matches what actually gated the overnight tier caps.
    get_setting = getattr(orch, "get_setting", None)
    try:
        night_window = (
            int(get_setting("autonomy.night_start", 23) or 23),
            int(get_setting("autonomy.night_end", 6) or 6),
        ) if callable(get_setting) else (23, 6)
    except (TypeError, ValueError):
        night_window = (23, 6)
    try:
        ambient_night_window = (
            int(get_setting("ambient.quiet_hours_start", 22) or 22),
            int(get_setting("ambient.quiet_hours_end", 7) or 7),
        ) if callable(get_setting) else (22, 7)
        owner_timezone = (
            str(get_setting("general.timezone", "Europe/Bucharest"))
            if callable(get_setting)
            else "Europe/Bucharest"
        )
    except (TypeError, ValueError):
        ambient_night_window = (22, 7)
        owner_timezone = "UTC"
    from agents.core.ambient.runtime import get_ambient_runtime

    ambient = get_ambient_runtime(orch)
    # compute_north_star runs several full TaskQueue (SQLite) scans; offload it so
    # the metrics endpoint can't stall the event loop.
    result = await asyncio.to_thread(
        compute_north_star,
        queue,
        getattr(orch, "run_history", None),
        getattr(orch, "tracer", None),
        budget=getattr(getattr(orch, "autonomy", None), "budget", None),
        attention_ledger=getattr(orch, "attention_ledger", None),
        ambient_store=ambient.store if ambient.enabled else None,
        ambient_night_ledger=ambient.night_ledger if ambient.enabled else None,
        owner_timezone=owner_timezone,
        days=days,
        night_window=night_window,
        ambient_night_window=ambient_night_window,
    )
    return nocache_json(result)


@router.get("/api/metrics/capabilities", dependencies=[Depends(user_guard)])
async def metrics_capabilities():
    """V2 — capability readiness registry: a SEAM/WIRED/VERIFIED/GA state per capability.

    Derived from the plugin/component/skill registries (ORIZONT 24 Track V); makes
    "looks done, isn't wired" a visible state instead of a per-caller guess.
    Registered tool descriptions may contain connected server content, so this
    full snapshot requires user authentication. 503 until the orchestrator is up.
    Nothing is VERIFIED until the reality harness (V1) lands — `harness_pending`
    reflects that honestly."""
    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    from agents.core.observability.capability_registry import snapshot
    from agents.core.plugins.honesty import check_bridges
    await check_bridges(orch)
    # Keep static H296 schemas; connected tool descriptions still need the user guard.
    return nocache_json(snapshot(orch, live_schemas=False))


@router.get("/api/capabilities", dependencies=[Depends(user_guard)])
async def capabilities():
    """Canonical user-facing capability inventory (H27.8).

    Extends the legacy metrics surface without removing it: the same live registry snapshot is
    available here under the normal user guard for planners and product clients.
    """
    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    from agents.core.observability.capability_registry import snapshot
    from agents.core.plugins.honesty import check_bridges
    await check_bridges(orch)
    return nocache_json(snapshot(orch))


@router.post("/api/capabilities/skills/{name}/verify", dependencies=[Depends(admin_guard)])
async def verify_skill_capability(name: str):
    """H354 — run the reality harness's case for one loaded skill, now, and answer with
    the record it leaves behind.

    The same probe the CI lane runs (``skill_reality_case``), through the same promotion
    path (``run_reality`` → ``record_verification``): a green probe promotes the skill's
    record to VERIFIED in this process, a red one un-verifies it. The verdict lives until
    the next boot (``promotion_scope: in_process_only``): nothing is written to disk and
    the durable evidence ledger is not consulted (GAP-9's V3 constraint). One skill, one
    in-process probe, no network — bounded by construction. 404 for a name the loader
    does not hold; the name is echoed in the body, never logged. A skill that is only a page
    for the model has nothing to run: ``verdict`` is ``nothing_to_verify``, ``passed`` null."""
    orch = get_orch()
    loader = getattr(orch, "skills", None) if orch else None
    skills = getattr(loader, "skills", None) if loader is not None else None
    if not orch or not isinstance(skills, dict):
        return nocache_json({"error": "not initialized"}, status_code=503)
    if name not in skills:
        return nocache_json({"error": f"skill '{name}' is not loaded", "reason": "unknown_skill"},
                            status_code=404)
    from dataclasses import asdict

    from agents.core.observability.capability_registry import build_records
    from agents.core.observability.reality_harness import (
        HARNESS_ID,
        run_reality,
        skill_reality_case,
        skill_without_a_program,
    )

    case = skill_reality_case(orch, name)
    if skill_without_a_program(orch, name):
        run = {"harness_id": HARNESS_ID}
        result = {"passed": None, "detail": "its page is loaded; it has no commands of its own, so nothing was run"}
        verdict = "nothing_to_verify"
    else:
        run = await run_reality([case])
        result = run["results"][0]
        result["passed"] = bool(result["passed"])
        verdict = "passed" if result["passed"] else "failed"
    record = next((r for r in build_records(orch) if r.id == case.capability_id), None)
    return nocache_json({
        "ok": True,
        "skill": name,
        "capability_id": case.capability_id,
        "ref": case.ref,
        "passed": result["passed"],
        "verdict": verdict,
        "detail": result["detail"],
        "harness_id": run["harness_id"],
        "verified_at": record.last_verified if record is not None else None,
        "promotion_scope": "in_process_only",
        "record": asdict(record) if record is not None else None,
    })


@router.get("/v1/capabilities", dependencies=[Depends(user_guard)])
async def client_protocol_capabilities(request: Request):
    """Static mounted chat/session wire contract, separate from live readiness."""
    from agents.core.client_protocol import describe_client_protocol
    return nocache_json(describe_client_protocol(request.app))


@router.get("/api/metrics/kernel", dependencies=[Depends(user_guard)])
async def metrics_kernel():
    """Live tally of Action-Kernel decisions — grant/deny/queue per action kind, deny-rate,
    and the recent denials (with reasons, so a halt / runaway / over-budget is visible).

    In-memory observability (resets on restart; the IntentLog audit chain is the durable
    record). Owner-authenticated because denial reasons may contain private scopes.
    Empty until `JARVIS_ACTION_KERNEL` is on and
    actions are actually mediated — no orchestrator dependency (a module-level meter).
    `evidence` is what outlives a restart: the days in a row that count towards making the
    kernel the default, or null before both of its switches were on once."""
    from agents.core.kernel.metrics import KERNEL_METRICS

    evidence, report = KERNEL_METRICS.evidence, None
    if evidence is not None:
        with contextlib.suppress(OSError, sqlite3.Error):  # the hub's log already names the damaged file
            report = await asyncio.to_thread(evidence.report)
    kept = {key: report[key] for key in ("needed", "run", "since", "unreviewed", "ready")} if report else None
    return nocache_json({**KERNEL_METRICS.snapshot(), "evidence": kept})


@router.get("/api/reflection/status", dependencies=[Depends(user_guard)])
async def reflection_status():
    """Daily reflection status (H5.15)."""
    orch = get_orch()
    if not orch or not hasattr(orch, "reflector") or not orch.reflector:
        return nocache_json({"enabled": False, "last_run": None, "last_result": None})
    return nocache_json({**without_words(orch.reflector.status(), "lessons"),
                         "enabled": bool(orch.get_setting("system.reflection_enabled", True))})


@router.post("/api/reflection/run", dependencies=[Depends(user_guard)])
async def reflection_run():
    """Trigger nightly reflection manually (H5.15). It reads the conversation the owner is on,
    so somebody kept apart from the owner cannot start it (H435)."""
    refused = refused_to_guests("a reflection reads the owner's conversation")
    if refused is not None:
        return refused
    orch = get_orch()
    if not orch or not hasattr(orch, "reflector") or not orch.reflector:
        return nocache_json({"ok": False, "error": "reflector not initialized"})
    try:
        result = await orch.reflector.run(
            enabled=orch.get_setting("system.reflection_enabled", True),
            force=True,
        )
        return nocache_json({"ok": True, "result": result})
    except Exception as e:
        return error_json(e, 200, "reflection run failed", extra={"ok": False})


# ── H9.2 Trace Explorer endpoints ────────────────────────────────

@router.get("/api/traces", dependencies=[Depends(user_guard)])
async def list_traces(limit: int = Query(50, ge=1, le=200)):
    """Return recent per-request traces (most-recent first, summarized)."""
    orch = get_orch()
    if not orch:
        return nocache_json({"traces": [], "error": "not initialized"}, status_code=503)
    tracer = getattr(orch, "tracer", None)
    if tracer is None:
        return nocache_json({"traces": [], "error": "tracer not available"})
    limit = max(1, min(limit, 500))
    return nocache_json({"traces": [without_words(trace) for trace in tracer.list(limit)]})


@router.get("/api/cost", dependencies=[Depends(user_guard)])
async def cost_breakdown():
    """H10.24 — $ cost per agent and per day over the retained traces, as the cost meter
    priced each turn (local models = $0). ``unpriced_calls`` counts the model calls these
    dollars do not cover, because no price is known for them."""
    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    tracer = getattr(orch, "tracer", None)
    if tracer is None:
        return nocache_json(
            {"by_agent": [], "by_day": [], "summary": {}, "error": "tracer not available"}
        )
    return nocache_json({
        "by_agent": tracer.cost_by_agent(),
        "by_day": tracer.cost_by_day(),
        "summary": tracer.cost_summary(),
    })


@router.get("/api/traces/{trace_id}", dependencies=[Depends(user_guard)])
async def get_trace(trace_id: str):
    """Return the full trace dict for a specific trace id."""
    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    tracer = getattr(orch, "tracer", None)
    if tracer is None:
        return nocache_json({"error": "tracer not available"}, status_code=503)
    item = tracer.get(trace_id)
    if item is None:
        return nocache_json({"error": f"trace '{safe_reflect(trace_id)}' not found"}, status_code=404)
    return nocache_json(without_words(item))


@router.post("/api/traces/clear", dependencies=[Depends(admin_guard)])
async def clear_traces():
    """Erase the traces: the ring buffer, the kept history and what waits for a collector."""
    from agents.core.observability import trace_export
    from agents.core.observability.trace_history import TRACE_HISTORY

    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    tracer = getattr(orch, "tracer", None)
    if tracer is None:
        return nocache_json({"error": "tracer not available"}, status_code=503)
    tracer.clear()
    trace_export.forget(orch)
    try:
        await asyncio.to_thread(TRACE_HISTORY.clear)
    except OSError as exc:
        return error_json(exc, 500, "the kept traces could not be erased", extra={"ok": False})
    return nocache_json({"ok": True})


def _asked_day(day: str) -> str:
    """*day* as an ISO date, "" for none; 422 for anything else."""
    try:
        if day and date.fromisoformat(day).isoformat() != day:
            raise ValueError(day)
    except ValueError:
        raise HTTPException(422, "day: expected a date such as 2026-12-31") from None
    return day


@router.get("/api/admin/traces/kept", dependencies=[Depends(admin_guard)])
async def kept_traces(days: int = Query(14, ge=1, le=14), day: str = Query("", max_length=10),
                      limit: int = Query(50, ge=1, le=500), by_cost: bool = False):
    """H282 — what each turn of one UTC ``day``, or of the last ``days``, did and cost, newest or
    dearest first: agents, models, tokens, times and the cost ledger's amount for each call. They
    are kept fourteen days, over a restart, without the question or the answer. ``turns`` and
    ``cost_usd`` are of all of them, not only of those shown."""
    from agents.core.observability.trace_history import TRACE_HISTORY

    asked = _asked_day(day)

    def read() -> dict:
        rows = list(TRACE_HISTORY.rows(days, asked))
        shown = sorted(rows, key=lambda row: -row["cost_usd"]) if by_cost else rows
        return {"turns": len(rows), "cost_usd": round(sum(row["cost_usd"] for row in rows), 6),
                "unpriced_calls": sum(int(row.get("unpriced_calls", 0)) for row in rows), "traces": shown[:limit]}

    try:
        return nocache_json(await asyncio.to_thread(read))
    except OSError as exc:
        return error_json(exc, 500, "the kept traces could not be read")


@router.get("/api/admin/traces/export", dependencies=[Depends(admin_guard)])
async def export_traces(days: int = Query(14, ge=1, le=14), day: str = Query("", max_length=10)):
    """H282 — the same turns as a file of OpenTelemetry JSON lines, one trace a line, which a
    collector's file receiver reads. No words of a conversation, and nothing leaves this computer
    but the answer to this request."""
    from agents.core.observability import trace_export
    from agents.core.observability.trace_history import TRACE_HISTORY

    rows = await asyncio.to_thread(lambda: list(TRACE_HISTORY.rows(days, _asked_day(day))))
    name = f"nerva-traces-{day or f'{days}-days'}.jsonl"
    return StreamingResponse(trace_export.lines(rows), media_type="application/x-ndjson", headers={
        "Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{name}"', "X-Nerva-Traces": str(len(rows))})
