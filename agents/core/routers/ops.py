"""System/ops read endpoints — extracted from web.py (CLN-3).

Covers public/HUD-facing system reads plus the machine-facing operability probes:
- `GET /healthz` — liveness: the process is up and serving (H23.11). Never touches
  the orchestrator, so it answers even mid-startup or with the LLM down — exactly
  what a load balancer / systemd `WatchdogSec` / Docker `HEALTHCHECK` wants.
- `GET /readyz` — readiness: the app finished booting (orchestrator + agents
  loaded). Returns **503** until ready so an orchestrator can hold traffic back
  during startup; LLM availability is reported but does NOT gate readiness (the
  hub degrades gracefully when the local model is down). (H23.11)
- `GET /api/resilience` — circuit-breaker states + resilience metrics (unguarded).
- `GET /api/cognition` — the last dynamic routing/cognition context (user-guarded).

The orchestrator is resolved at request time via `get_orch()` (late binding to
`web.orch`), matching the other extracted routers — no static import edge into
web. Behavior is unchanged from the inline versions.
"""

import time

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from agents.core.app_state import get_orch
from agents.core.observability.http_metrics import HTTP_METRICS, PROM_CONTENT_TYPE
from agents.core.routers._deps import admin_guard, user_guard

# `agents.core.*` flavour on purpose — `core.security.ssrf` is a distinct module
# object and every production refusal lands in this one.
from agents.core.security.ssrf import blocked_requests
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["ops"])

# Captured at import (≈ process start). Used only for the liveness uptime read;
# monotonic so a wall-clock adjustment can't make it go backwards.
_PROCESS_START = time.monotonic()


# ── Operability probes (machine-facing: LB / systemd / Docker HEALTHCHECK) ──

def _host_unverified(request: Request | None) -> bool:
    """Whether a probe request came under a Host this box does not answer to (H510).

    `/healthz` and `/readyz` stay reachable by any name, so a supervisor that polls by
    an unlisted one keeps its answer (200, or 503 while `/readyz` is not ready). A page
    on a rebound DNS name reads that same answer, so under such a Host the body is the
    bare verdict. `web._host_guard` records its decision on every HTTP request; a
    request that carries none is read as unverified rather than trusted. A direct call
    (no request) is not an HTTP caller.
    """
    return request is not None and getattr(request.state, "untrusted_host", True)


@router.get("/healthz")
async def healthz(request: Request = None):
    """Liveness probe — 200 as long as the ASGI app is serving requests.

    Deliberately dependency-free (no orchestrator/LLM/DB touch) so it can never
    flap on a slow backend: it answers the single question a supervisor asks —
    "is this process alive enough to keep, or should it be restarted?".
    """
    if _host_unverified(request):
        # H510: alive, and nothing else. Uptime and the safe-mode posture are for
        # the names this box answers to.
        return nocache_json({"status": "ok"})
    from agents.core import safe_mode

    return nocache_json({
        "status": "ok",
        "uptime_seconds": round(time.monotonic() - _PROCESS_START, 1),
        # H275: a flag read from the environment, still dependency-free.
        "safe_mode": safe_mode.enabled(),
    })


# A backend availability flag older than this is reported as stale. `detect()` runs
# at boot and on an admin reconnect — never on a timer — so on a long-lived process
# the flag describes the box as it was at startup, not as it is now.
_LLM_PROBE_STALE_AFTER = 300.0  # seconds


def _llm_snapshot(orch) -> dict:
    """What we actually know about the LLM backend, and when we last knew it.

    Deliberately NOT part of `checks`: nothing here is measured at request time.
    `/readyz` is scraped by load balancers and systemd, so probing a model server
    on every scrape would put an unbounded network call on the readiness path —
    the exact defect this endpoint is supposed to detect elsewhere. Instead we
    report the last real measurement together with its age, so a stale reading is
    labelled stale rather than read as a live pass.
    """
    llm = getattr(orch, "llm_router", None) if orch else None
    if llm is None:
        return {"configured_backend": None, "measured": None,
                "note": "no LLM router on the orchestrator"}
    age = None
    probe_age = getattr(llm, "probe_age_seconds", None)
    if callable(probe_age):
        try:
            age = probe_age()
        except Exception:  # a router stub without the timing fields
            age = None
    snapshot = {
        # What the owner CONFIGURED / what detect() selected. A name, not a verdict.
        "configured_backend": getattr(llm, "name", "none"),
        # What was actually MEASURED, and when. None = never probed.
        "measured": None,
    }
    if age is None:
        snapshot["note"] = "backend availability has never been probed"
        return snapshot
    reachable = bool(getattr(llm, "_local_available", False))
    stale = age > _LLM_PROBE_STALE_AFTER
    snapshot["measured"] = {
        "local_backend_reachable": reachable,
        "age_seconds": round(age, 1),
        "stale": stale,
    }
    if stale:
        snapshot["note"] = (
            f"last probed {round(age)}s ago — availability is not re-measured on a "
            "timer, so treat this as a startup reading, not current health"
        )
    return snapshot


def readiness_snapshot() -> dict:
    """The /readyz verdict as pure data — shared with the first-run command center.

    Ready = the orchestrator exists and has loaded its agents. LLM availability is
    reported but intentionally does NOT gate readiness: the hub answers with a
    graceful fallback when the local model is down, so flipping to not-ready there
    would needlessly drain a healthy instance.

    Every entry under `checks` is measured at request time. Anything we merely
    *configured* — or measured once at boot — lives under `llm`, with its age, so a
    monitor cannot mistake a setting for a passing check. It previously could:
    `checks["llm_backend"]` held the configured backend NAME, which is truthy
    whether or not that backend is up, so `/readyz` published a clean bill of
    health for an unreachable model.
    """
    orch = get_orch()
    agents = getattr(orch, "agents", None) if orch else None
    n_agents = len(agents) if agents else 0
    checks = {
        "orchestrator": orch is not None,
        "agents_loaded": n_agents,
        "channels": len(getattr(orch, "channels", {}) or {}) if orch else 0,
    }
    ready = orch is not None and n_agents > 0
    from agents.core import safe_mode

    # H275: said, never a reason to be not-ready — a safe-mode hub serves.
    from agents.core.lifecycle_budget import WARMUP

    # H677: the boot warm-up is reported, never a reason to be not-ready (the gate
    # already held the channels; a turn served while it still runs is marked warming).
    body = {"ready": ready, "checks": checks, "llm": _llm_snapshot(orch), "safe_mode": safe_mode.status(),
            "warmup": WARMUP.snapshot()}
    if not ready:
        body["reason"] = "starting" if orch is None else "agents-not-loaded"
    return body


@router.get("/readyz")
async def readyz(request: Request = None):
    """Readiness probe — 200 once boot finished, **503** while still starting."""
    body = readiness_snapshot()
    status_code = 200 if body["ready"] else 503
    if _host_unverified(request):
        # H510: keep liveness/readiness probes operable for unlisted probe Hosts,
        # while stripping backend names and internal agent/channel counts.
        return nocache_json({"ready": bool(body["ready"])}, status_code=status_code)
    # 503 so a load balancer holds traffic back; never cache a readiness verdict.
    return nocache_json(body, status_code=status_code)


@router.get("/metrics", response_class=PlainTextResponse)
async def metrics():
    """AUD-17: Prometheus scrape — HTTP golden signals (rate/errors/duration) +
    in-flight gauge. Unauthenticated like the probes (a monitor polls it from a
    trusted network); expose it off-loopback only behind access control. The RED
    signals are recorded by the `_golden_signals` middleware in web.py."""
    return PlainTextResponse(HTTP_METRICS.render(), media_type=PROM_CONTENT_TYPE)


@router.get("/api/resilience")
async def resilience_public():
    """Public resilience metrics and circuit breaker states (no admin auth).

    DRA-47 — also carries the three top-level numbers the Observe HUD reads
    (`uptime`, `ssrf_blocked`, `redactions`) and used to substitute a seed for.
    `uptime` is a DURATION since process start (HH:MM:SS), deliberately not an
    availability percentage; the two counters are process-lifetime and reset with
    the process. `redactions` is null — never 0 — when no guardrails engine is
    attached, so the HUD renders "—" instead of "nothing was redacted". There is
    deliberately no `errors_24h`: ResilienceMetrics has no time window, so a key
    named that would be a mislabelled number.
    """
    from core.resilience import _circuit_breakers, get_metrics
    metrics = get_metrics().get_stats()
    breakers = {
        key: {
            "state": cb.state,
            "failure_count": cb.failure_count,
            "last_failure_time": cb.last_failure_time,
        }
        for key, cb in _circuit_breakers.items()
    }
    uptime_seconds = max(0.0, time.monotonic() - _PROCESS_START)
    whole = int(uptime_seconds)
    orch = get_orch()
    engine = getattr(orch, "security", None) if orch else None
    redactions = None
    if engine is not None and hasattr(engine, "stats"):
        try:
            redactions = engine.stats()["counters"].get("redacted")
        except Exception:
            redactions = None
    return nocache_json({
        "metrics": metrics,
        "circuit_breakers": breakers,
        "uptime_seconds": round(uptime_seconds, 1),
        "uptime": f"{whole // 3600:02d}:{(whole % 3600) // 60:02d}:{whole % 60:02d}",
        "ssrf_blocked": blocked_requests(),
        "redactions": redactions,
    })


@router.get("/api/cognition", dependencies=[Depends(user_guard)])
async def get_cognition():
    """Return the last dynamic routing/cognition context, or an honest empty.

    Before any request has been routed there is nothing to show. This used to
    manufacture one: the first five entries of ``INTENT_RULES`` were returned as
    ``scoring`` — so the panel drew weight bars for keywords the owner had never
    typed — alongside a ``decision`` with ``confidence: 1.0`` and
    ``agents_selected: ["jarvis"]`` for a routing decision that never happened.
    Nothing marked any of it synthetic, so the HUD rendered "ROUTING DECISION /
    STANDBY / Confidence 100%" as though the router had actually decided that.

    Now the empty case is returned as empty, with ``live: false`` and a ``state``
    the UI can render as "nothing routed yet".
    """
    orch = get_orch()
    cog = getattr(orch, "last_cognition", None) if orch else None
    if not cog:
        return nocache_json({
            "scoring": [],
            "decision": None,
            "trace": [],
            "live": False,
            "state": "no-request-routed-yet" if orch is not None else "starting",
        })
    return nocache_json({**cog, "live": True, "state": "last-request"})


# ── Global emergency stop (ESTOP) — pause NEW autonomous work, resumable ──

def _other_stop() -> dict[str, str]:
    """The sentence on the app's *Stop all agents*, when it is on: this stop does not lift it."""
    from agents.core import two_stops

    said = two_stops.agents_stopped(get_orch())
    return {"other_stop": said} if said else {}


@router.get("/api/ops/estop", dependencies=[Depends(user_guard)])
async def estop_state():
    """Current emergency-stop state (engaged flag + reason/engaged_at), and ``other_stop``: a
    sentence when the app's *Stop all agents* is on, which this stop does not lift."""
    from agents.core import estop
    state = estop.get_state()
    return nocache_json({"engaged": state is not None, "state": state, **_other_stop()})


@router.post("/api/ops/estop/engage", dependencies=[Depends(admin_guard)])
async def estop_engage(body: dict | None = None):
    """Engage the emergency stop: heartbeats and autonomy ticks pause on the
    very next check. Owner chat keeps working; in-flight work is not killed."""
    from agents.core import estop
    reason = None
    if isinstance(body, dict):
        raw = body.get("reason")
        if isinstance(raw, str) and raw.strip():
            reason = raw.strip()[:500]
    estop.engage(reason)
    return nocache_json({"engaged": True, "state": estop.get_state(), **_other_stop()})


@router.post("/api/ops/estop/resume", dependencies=[Depends(admin_guard)])
async def estop_resume():
    """Lift the emergency stop; autonomous dispatch resumes on the next tick."""
    from agents.core import estop
    lifted = estop.disengage()
    return nocache_json({"engaged": estop.is_engaged(), "lifted": lifted, **_other_stop()})


# ── G21 (H160/H173): restart the hub and check for an update, owner-only ──

async def _same_origin(request: Request) -> None:
    from agents.core.routers.integrations_setup import same_origin_write

    await same_origin_write(request)


_OPS_WRITE = [Depends(admin_guard), Depends(_same_origin)]


async def _ops_audit(preview: str, action: str) -> None:
    import asyncio

    from agents.core.security.types import SecurityEvent, SecurityEventType

    orch = get_orch()
    audit = getattr(orch, "audit", None) if orch is not None else None
    if audit is None:
        return
    try:
        await asyncio.to_thread(audit.log, SecurityEvent(
            event_type=SecurityEventType.AUDIT_LOG, timestamp=time.time(),
            content_preview=preview[:500], action_taken=action))
    except Exception:  # noqa: BLE001 — the action happened; a lost audit row is only logged
        import logging

        logging.getLogger("jarvis.routers.ops").warning("ops audit row lost (%s)", action)


@router.get("/api/admin/ops/update", dependencies=[Depends(admin_guard)])
async def ops_update_check():
    """What the hub runs, how it stands against its upstream as of the last fetch, and why
    applying an update from the HUD is not offered (``apply_refused``)."""
    import asyncio

    from agents.core import hub_update

    return nocache_json(await asyncio.to_thread(hub_update.check))


@router.post("/api/admin/ops/update/fetch", dependencies=_OPS_WRITE)
async def ops_update_fetch():
    """Fetch the tracked upstream in the background; poll the action by its id."""
    import asyncio

    from agents.core import hub_update

    record, refused = await asyncio.to_thread(hub_update.start_fetch)
    if record is None:
        return nocache_json({"error": refused}, status_code=409)
    await _ops_audit("update check: fetch of the tracked upstream started", "ops_update_fetch")
    return nocache_json(record, status_code=202)


#: H160 — the live action log. Reading it costs a counter until something changes; a
#: connection is let go after FOLLOW_MAX_S, so the page comes back through the guard.
FOLLOW_EVERY_S = 0.25
FOLLOW_KEEPALIVE_S = 15.0
FOLLOW_MAX_S = 600.0


async def _follow_actions():
    """SSE frames ``{"type": "ops_action", "action": …, "from": n, "lines": […]}``: the action
    under way (or the one that just ended), first whole, then only its new lines. ``from`` is
    the number of the first line sent; lines the bounded log already dropped are not resent."""
    import asyncio
    import json

    from agents.core import hub_update

    seen, shown, sent = None, None, 0
    began = quiet = time.monotonic()
    while True:
        leaving = hub_update.stopping()     # read first: the last lines still go out
        version = hub_update.version()
        if version != seen:
            seen = version
            action = hub_update.snapshot()
            frame = {"type": "ops_action", "action": None, "from": 0, "lines": []}
            if action is not None:
                lines, dropped = action.pop("lines"), action.get("dropped", 0)
                if action["id"] != shown or sent < dropped:
                    shown, sent = action["id"], dropped
                frame.update(action=action, lines=lines[sent - dropped:])
                frame["from"] = sent
                sent = dropped + len(lines)
            quiet = time.monotonic()
            yield f"data: {json.dumps(frame, default=str)}\n\n"
        elif time.monotonic() - quiet >= FOLLOW_KEEPALIVE_S:
            quiet = time.monotonic()
            yield ": keepalive\n\n"
        if leaving or time.monotonic() - began >= FOLLOW_MAX_S:
            return
        await asyncio.sleep(FOLLOW_EVERY_S)


@router.get("/api/admin/ops/actions/stream", dependencies=[Depends(admin_guard)])
async def ops_action_stream():
    """The running ops action's log, live, as server-sent events (a restart, an update, a
    rollback, a fetch). The connection ends when the hub stops; connect again, and the hub
    that starts next goes on with the same action until it is over."""
    return StreamingResponse(_follow_actions(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/api/admin/ops/actions/{action_id}", dependencies=[Depends(admin_guard)])
async def ops_action(action_id: str = Path(..., pattern=r"^[0-9a-f]{16}$")):
    """One ops action's status and its log lines (a fetch, a restart)."""
    from agents.core import hub_update

    record = hub_update.view(action_id)
    if record is None:
        return nocache_json({"error": "unknown_action"}, status_code=404)
    return nocache_json(record)


class RestartBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirm: StrictStr = Field(min_length=1, max_length=16)


#: H084 — why a restart asked from the HUD is held while a stop is engaged, in the words the
#: panel prints after "not restarted ·". A restart made by hand keeps either stop engaged.
_RESTART_HELD = {
    "estop_engaged": ("the emergency stop is engaged (/pause), so Nerva does not restart itself; restart it "
                      "the way it was started (the stop stays engaged), or lift the stop first with /resume "
                      "in chat or Resume autonomy in Admin"),
    "kill_switch_engaged": ("the kill switch holds every agent or the owner's actions (Stop all agents), so "
                            "Nerva does not restart itself; restart it the way it was started (the halt stays "
                            "engaged), or resume first in Trust › Emergency stop"),
}


_BY_HAND = "restart it the way it was started"
#: H160 — what the panel prints when the control gate, not a stop, refuses the restart.
_GATE_REFUSED = {
    "kernel_denied": (403, "the control gate refused it ({why}); " + _BY_HAND),
    "kernel_unavailable": (503, "the control gate could not decide ({why}); " + _BY_HAND),
    "approval_queue_unavailable": (503, "your approval mode asks first ({why}) and there is no approval queue to ask "
                                        "in; " + _BY_HAND),
    "approval_queue_refused": (503, "your approval mode asks first ({why}) and the approval queue refused the "
                                    "card; " + _BY_HAND),
}


@router.post("/api/admin/ops/restart", dependencies=_OPS_WRITE)
async def ops_restart(body: RestartBody):
    """Restart the hub (``{"confirm": "restart"}``), through the control gate. 202 when this
    process will restart itself in a moment, or ``pending_approval`` when the owner's approval
    mode asks first; 403 when the gate denies it; 409 ``manual`` when it was started some
    other way."""
    import asyncio

    from agents.core import hub_restart_request, hub_update

    if body.confirm != hub_update.RESTART_CONFIRM:
        return nocache_json({"error": "confirm_required", "detail": 'send {"confirm": "restart"}'},
                            status_code=400)
    # H084: no approval card stands behind this restart, so the engine reads the emergency
    # stop and the live kill switch itself and refuses while either holds it, also when one
    # cannot be read: 409 ``estop_engaged`` or ``kill_switch_engaged`` with the words of
    # _RESTART_HELD. (Kept out of the docstring above, which is the published OpenAPI text.)
    # H160: the same request also crosses the Action Kernel as ``host.control``.
    asked = await asyncio.to_thread(hub_restart_request.request, get_orch())
    if "pending" in asked:
        await _ops_audit(f"hub restart queued for approval (task {asked['pending']})", "ops_restart")
        return nocache_json({"status": "pending_approval", "task_id": asked["pending"], "restart": "pending_approval",
                             "detail": asked["detail"]}, status_code=202)
    record, refused = asked.get("action"), asked.get("refused")
    if record is None:
        if refused not in ("manual", "action_running"):
            await _ops_audit(f"hub restart refused: {refused}", "ops_restart_refused")
        if refused in _GATE_REFUSED:
            status, words = _GATE_REFUSED[refused]
            return nocache_json({"error": refused, "restart": hub_update.restart_mode(),
                                 "detail": words.format(why=asked["detail"] or "no reason given")}, status_code=status)
        detail = _RESTART_HELD.get(refused) or (
            "this hub was not started by serve.py, so it cannot restart itself; restart it the "
            "way it was started (systemd, START.bat, the service manager)"
            if refused == "manual" else "another ops action is running")
        return nocache_json({"error": refused, "restart": hub_update.restart_mode(), "detail": detail},
                            status_code=409)
    await _ops_audit("hub restart requested from the HUD", "ops_restart")
    return nocache_json({**record, "restart": "requested"}, status_code=202)


# ── H624: trusted update, verified restart, rollback (each act behind an approval card) ──

class UpdateApplyBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ref: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    dirty_policy: StrictStr = Field(default="refuse", pattern=r"^(refuse|stash)$")


class UpdateRollbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    restore_data: bool | None = None


class UpdateTrustBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: StrictStr = Field(pattern=r"^(ssh|gpg|pinned)$")
    keys: list[StrictStr] | None = Field(default=None, max_length=8)
    principal: StrictStr | None = Field(default=None, max_length=64)
    public_key: StrictStr | None = Field(default=None, max_length=64000)
    fingerprints: list[StrictStr] | None = Field(default=None, max_length=8)
    commit: StrictStr | None = Field(default=None, max_length=64)


class UpdateChannelBody(BaseModel):
    """``branch`` null: from the branch the checkout follows again."""
    model_config = ConfigDict(extra="forbid", strict=True)
    branch: StrictStr | None = Field(max_length=200)
    remote: StrictStr = Field(default="origin", max_length=64)


_UPDATE_REFUSAL_STATUS = {"invalid_ref": 400, "invalid_branch": 400, "invalid_dirty_policy": 400, "invalid_mode": 400,
                          "invalid_commit": 400, "invalid_principal": 400, "invalid_key": 400,
                          "invalid_fingerprint": 400, "fingerprint_mismatch": 400,
                          "approval_queue_unavailable": 503, "approval_queue_refused": 503}


def _update_refusal(exc):
    return nocache_json({"error": exc.code, "detail": exc.detail},
                        status_code=_UPDATE_REFUSAL_STATUS.get(exc.code, 409))


@router.get("/api/admin/ops/update/plan", dependencies=[Depends(admin_guard)])
async def ops_update_plan(ref: str | None = None, dirty_policy: str = "refuse"):
    """What applying ``ref`` (default: the pinned commit, else the tracked upstream) would
    change — commits, files, dependency lock, possible migrations, versions, the trust
    verdict — and every reason it would be refused. Reads only."""
    import asyncio

    from agents.core import hub_update_apply

    try:
        return nocache_json(await asyncio.to_thread(hub_update_apply.plan, ref, dirty_policy))
    except hub_update_apply.UpdateRefused as exc:
        return _update_refusal(exc)


@router.get("/api/admin/ops/update/receipts", dependencies=[Depends(admin_guard)])
async def ops_update_receipts():
    """The pinned trust, the update in flight and the update/rollback receipts."""
    import asyncio

    from agents.core import hub_update_apply

    return nocache_json(await asyncio.to_thread(hub_update_apply.status))


async def _queue_update(fn, *args):
    import asyncio

    from agents.core import hub_update_apply

    orch = get_orch()
    if orch is None:
        return None, nocache_json({"error": "hub_not_ready"}, status_code=503)
    try:
        return await asyncio.to_thread(fn, orch, *args), None
    except hub_update_apply.UpdateRefused as exc:
        return None, _update_refusal(exc)


@router.post("/api/admin/ops/update/apply", dependencies=_OPS_WRITE)
async def ops_update_apply(body: UpdateApplyBody):
    """Queue a ``hub.update`` card (irreversible tier) for the verified target; nothing
    changes until a person accepts it."""
    from agents.core import hub_update_apply

    result, refused = await _queue_update(hub_update_apply.request_apply, body.ref, body.dirty_policy)
    if refused is not None:
        return refused
    plan = result["plan"]
    await _ops_audit(f"update to {plan['to']} queued for approval (task {result['pending']})", "ops_update_apply")
    return nocache_json({"status": "pending_approval", "task_id": result["pending"], "from": plan["from"],
                         "to": plan["to"], "plan": plan}, status_code=202)


@router.post("/api/admin/ops/update/rollback", dependencies=_OPS_WRITE)
async def ops_update_rollback(body: UpdateRollbackBody):
    """Queue a ``hub.update_rollback`` card for the last verified update."""
    from agents.core import hub_update_apply

    result, refused = await _queue_update(hub_update_apply.request_rollback, body.restore_data)
    if refused is not None:
        return refused
    plan = result["plan"]
    await _ops_audit(f"rollback to {plan['to']} queued for approval (task {result['pending']})",
                     "ops_update_rollback")
    return nocache_json({"status": "pending_approval", "task_id": result["pending"], "plan": plan},
                        status_code=202)


@router.post("/api/admin/ops/update/trust", dependencies=_OPS_WRITE)
async def ops_update_trust(body: UpdateTrustBody):
    """Queue a ``hub.update_trust`` card: which signing keys (SSH or OpenPGP) or which one
    commit an update may apply."""
    from agents.core import hub_update_apply

    result, refused = await _queue_update(hub_update_apply.request_trust, body.model_dump(exclude_none=True))
    if refused is not None:
        return refused
    await _ops_audit(f"update trust change ({result['mode']}) queued for approval (task {result['pending']})",
                     "ops_update_trust")
    return nocache_json({"status": "pending_approval", "task_id": result["pending"], "mode": result["mode"]},
                        status_code=202)


@router.post("/api/admin/ops/update/channel", dependencies=_OPS_WRITE)
async def ops_update_channel(body: UpdateChannelBody):
    """Queue a ``hub.update_channel`` card: which branch updates come from (H173). The choice is in
    ``GET /api/admin/ops/update`` (``follows``); no code changes by it."""
    from agents.core import hub_update_apply

    result, refused = await _queue_update(hub_update_apply.request_channel, body.branch, body.remote)
    if refused is not None:
        return refused
    await _ops_audit(f"update channel {result['channel']} queued for approval (task {result['pending']})",
                     "ops_update_channel")
    return nocache_json({"status": "pending_approval", "task_id": result["pending"], "channel": result["channel"]},
                        status_code=202)


# ── H174: uninstall from inside the app (one approval card, then the hub stops for good) ──

class UninstallBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: StrictStr = Field(pattern=r"^(desktop_app|software|software_and_data)$")
    typed: StrictStr = Field(min_length=1, max_length=4096)
    list_id: StrictStr = Field(pattern=r"^[0-9a-f]{16}$")


_UNINSTALL_STATUS = {"confirm_required": 400, "approval_queue_unavailable": 503, "approval_queue_refused": 503}


@router.get("/api/admin/ops/uninstall", dependencies=[Depends(admin_guard)])
async def ops_uninstall_summary():
    """What an uninstall would remove, for each mode (the desktop app; the program; the program
    and the data): every path that exists with its size, what stays, the ``list_id`` of the list,
    the name to type and each reason why the mode is refused here. Reads only."""
    import asyncio

    from agents.core import uninstall_app

    return nocache_json(await asyncio.to_thread(uninstall_app.summary))


@router.post("/api/admin/ops/uninstall", dependencies=_OPS_WRITE)
async def ops_uninstall(body: UninstallBody):
    """Queue a ``system.uninstall`` card (irreversible tier) for the list the owner saw. Nothing is
    removed until a person accepts it; 409 ``changed`` when the list is no longer that one, 400
    ``confirm_required`` when ``typed`` is not the ``phrase`` of the mode."""
    import asyncio

    from agents.core import uninstall_app

    orch = get_orch()
    if orch is None:
        return nocache_json({"error": "hub_not_ready"}, status_code=503)
    asked = await asyncio.to_thread(uninstall_app.request, orch, body.mode, body.typed, body.list_id)
    if "pending" not in asked:
        return nocache_json({"error": asked["refused"], "detail": asked["detail"]},
                            status_code=_UNINSTALL_STATUS.get(asked["refused"], 409))
    await _ops_audit(f"uninstall ({body.mode}) queued for approval (task {asked['pending']})", "ops_uninstall")
    return nocache_json({"status": "pending_approval", "task_id": asked["pending"], "receipt": asked["receipt"]},
                        status_code=202)
