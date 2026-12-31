"""Security / trust endpoints (H17.1–H17.4 + posture) — extracted from web.py (CLN-3).

Covers the `/api/security/*` surface: prompt-injection quarantine, governance
gate, capability tokens + kill-switch, externally-anchored audit + intent
attribution, and the packaged security posture.
"""

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Request, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, model_validator
from typing import Annotated

from agents.core.routers._deps import admin_guard, audit_capability, presented_capability, user_guard
from agents.core.routers import guest_credentials
from agents.core.routers._component import component_unavailable, require_component

from agents.core.session_access import INTENT_WORDS, without_words
from agents.core.web_helpers import nocache_json, shown_json
from agents.core.app_state import get_orch

logger = logging.getLogger("jarvis.web")


router = APIRouter(tags=["security"])
router.include_router(guest_credentials.router)     # H496: a guest's own keys


class DependencyAuditComponent(BaseModel):
    """A bounded package identity, never a path, command, credential, or install request."""

    model_config = ConfigDict(extra="forbid")
    surface: Literal["installed", "extension", "mcp"]
    name: StrictStr = Field(min_length=1, max_length=128, pattern=r"^@?[A-Za-z0-9._/-]+$")
    version: StrictStr = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._+!-]+$")
    origin: StrictStr = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._+-]+$")
    ecosystem: Literal["PyPI", "npm"]

    @model_validator(mode="after")
    def consistent_ecosystem(self):
        if self.surface != "mcp" and self.ecosystem != "PyPI":
            raise ValueError("installed and extension components require PyPI")
        return self


class DependencyAuditError(BaseModel):
    model_config = ConfigDict(extra="forbid")
    surface: Literal["installed", "extension", "mcp"]
    reason: StrictStr = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_:. -]+$")
    location: StrictStr | None = Field(default=None, max_length=120, pattern=r"^[A-Za-z0-9._+-]+$")
    server: StrictStr | None = Field(default=None, max_length=120, pattern=r"^[A-Za-z0-9._+-]+$")
    index: int | None = Field(default=None, ge=0, le=4096)
    coverage_unavailable: StrictBool = False


class DependencyAuditSkip(BaseModel):
    model_config = ConfigDict(extra="forbid")
    venv: StrictBool = False
    plugins: StrictBool = False
    mcp: StrictBool = False


class DependencyAuditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    components: list[DependencyAuditComponent] = Field(max_length=4096)
    errors: list[DependencyAuditError] = Field(default_factory=list, max_length=4096)
    fail_on: Literal["low", "moderate", "high", "critical"] = "low"
    ignore_vuln: list[Annotated[StrictStr, Field(min_length=1, max_length=128,
                                                   pattern=r"^[A-Za-z0-9._:-]+$")]] = Field(default_factory=list, max_length=64)
    osv_url: StrictStr = Field(default="https://api.osv.dev", max_length=200)
    skip: DependencyAuditSkip = Field(default_factory=DependencyAuditSkip)


@router.post("/api/security/dependencies/audit", dependencies=[Depends(admin_guard)])
async def security_dependencies_audit(body: DependencyAuditRequest):
    """OSV lookup through the hub's real PluginHTTPClient and egress kernel hook."""
    from agents.core.security import dep_audit

    orch = get_orch()
    if orch is None:
        return nocache_json({"error": "governance_unavailable"}, status_code=503)
    from agents.core.action_origin import current_action_origin
    from agents.core.kernel import Action, Verdict
    from agents.core.kernel.binding import make_action_kernel

    if make_action_kernel(orch) is None:
        return nocache_json({"error": "governance_unavailable"}, status_code=503)

    def authorize_egress(plugin, method, url, host):
        # Rebind for each OSV page/detail request: a changed policy or engaged
        # kill-switch applies to the next outbound call in this same audit.
        kernel = make_action_kernel(orch)
        if kernel is None:
            return "governance_unavailable"
        decision = kernel(Action(kind="plugin.egress", agent=plugin,
                                 title=f"dependency audit {method} {host}",
                                 payload={"plugin": plugin, "method": method,
                                          "host": host, "url": url,
                                          "risk_tier": 2},  # trusted route: external read
                                 origin=current_action_origin()))
        return None if decision.verdict is Verdict.GRANT else (decision.reason or "not_granted")
    try:
        client = dep_audit.default_client(body.osv_url, authorize_egress=authorize_egress)
    except ValueError:
        return nocache_json({"error": "invalid_osv_url"}, status_code=422)
    components = [dep_audit.Component(**row.model_dump()) for row in body.components]
    errors = [row.model_dump(exclude_none=True, exclude_defaults=True) for row in body.errors]
    report = await asyncio.to_thread(
        dep_audit.audit, components, client, fail_on=body.fail_on,
        ignore=body.ignore_vuln, errors=errors, database=body.osv_url,
        skipped=body.skip.model_dump(),
    )
    return nocache_json({"report": report.to_dict(), "human": dep_audit.render(report)})


class DataHandlingAck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: StrictStr = Field(min_length=1, max_length=64)
    acknowledged: StrictBool
    scope: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    target: Literal[
        "role:approval_judge", "role:telegram_media_reader",
        "role:video_analysis", "role:video_fallback_1", "role:video_fallback_2",
        "role:video_fallback_3", "role:video_fallback_4",
    ] | None = None


@router.post("/api/security/data-handling/ack", dependencies=[Depends(admin_guard)])
async def data_handling_ack(body: DataHandlingAck):
    from agents.core.llm.data_handling import acknowledge, ConsentUnavailable, StaleAcknowledgment
    orch, router_, error = require_component("llm_router", "model router unavailable")
    if error is not None:
        error.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return error
    try:
        result = await asyncio.to_thread(acknowledge, router_, body.provider, body.acknowledged,
                                        body.scope, getattr(orch, "audit", None), target=body.target, role_context=orch)
        return nocache_json(result)
    except StaleAcknowledgment as exc:
        return nocache_json({"error": str(exc)}, status_code=409)
    except ValueError as exc:
        return nocache_json({"error": str(exc)}, status_code=422)
    except ConsentUnavailable:
        return nocache_json({"error": "consent audit or settings unavailable; no change granted"}, status_code=503)


class AdvisoryAck(BaseModel):
    """H500: one row of the posture's ``advisories.hits``, as it was shown."""
    model_config = ConfigDict(extra="forbid")
    id: StrictStr = Field(min_length=1, max_length=80)
    package: StrictStr = Field(min_length=1, max_length=128)
    version: StrictStr = Field(min_length=1, max_length=64)
    surface: Literal["installed", "mcp", "extension"]
    origin: StrictStr = Field(default="", max_length=120)


@router.post("/api/security/advisories/ack", dependencies=[Depends(admin_guard)])
async def advisory_ack(body: AdvisoryAck):
    """H500: stop the start-up warning for one known-compromised release, in one place. The
    posture keeps listing it while it is there."""
    try:
        from agents.core.security import dep_audit

        outcome = await asyncio.to_thread(dep_audit.acknowledge, body.id, only=(
            body.package, body.version, body.surface, body.origin))
    except Exception:
        logger.warning("known-compromised release acknowledgement not recorded", exc_info=True)
        return nocache_json({"error": "The acknowledgement could not be saved; the warning stays on."},
                            status_code=503)
    status = outcome["status"]
    if status == "acknowledged":
        return nocache_json({"status": status, "id": outcome["id"], "releases": outcome["releases"]})
    if status == "unknown_advisory":
        return nocache_json({"error": "No such advisory in this Nerva version."}, status_code=404)
    if status == "not_installed":
        return nocache_json({"error": "That release is no longer there; reload the posture."}, status_code=409)
    return nocache_json({"error": f"{outcome.get('path') or 'The acknowledgement file'} cannot be read, so nothing "
                                  "was changed and the warning stays on. Move that file away, then try again."},
                        status_code=503)


class CredentialShare(BaseModel):
    """H496: share (or stop sharing) one of the owner's integrations with guest turns."""
    model_config = ConfigDict(extra="forbid")
    integration: StrictStr = Field(min_length=3, max_length=160)
    shared: StrictBool
    note: StrictStr = Field(default="", max_length=200)


@router.post("/api/security/credential-shares", dependencies=[Depends(admin_guard)])
async def credential_share(body: CredentialShare):
    from agents.core.security import credential_scope
    # H496: ``integration`` is the grant's text — ``<kind>:<name>`` for every guest, or
    # ``<kind>:<name>@<channel>:<sender>`` for one guest (what the posture lists back).
    try:
        kind, name, guest = credential_scope.parse_grant(body.integration)
    except ValueError as exc:
        return nocache_json({"error": str(exc)}, status_code=422)
    audit = getattr(get_orch(), "audit", None)
    try:
        if body.shared:
            result = await asyncio.to_thread(credential_scope.share, kind, name, guest=guest,
                                             by="owner", note=body.note, audit=audit)
        else:
            result = await asyncio.to_thread(credential_scope.unshare, kind, name, guest=guest,
                                             by="owner", audit=audit)
    except ValueError as exc:
        return nocache_json({"error": str(exc)}, status_code=422)
    except Exception:
        logger.warning("credential share could not be recorded", exc_info=True)
        return nocache_json({"error": "share audit or ledger unavailable; nothing changed"},
                            status_code=503)
    return nocache_json(result)


def _admin_kernel_denial(orch, kind: str, cap_name: str, payload: dict, token_id: str):
    """ORIZONT-24 K1 wave-4a/4b: mediate an admin write through the Action Kernel
    (default-off).

    Returns a deny-reason (caller → HTTP 403) or ``None`` (allow). **DENY only** — GRANT
    and QUEUE both allow through: an unknown ``admin.*`` kind classifies high-risk and the
    policy returns ASK→QUEUE, but we do not gate the operator's admin UX on an approval
    card, we only honor a hard **DENY** (a halted kill-switch, a missing capability token,
    or a *presented* token that lacks the named capability). Default-off: returns ``None``
    unless ``JARVIS_ACTION_KERNEL`` is set and a bound kernel is reachable.

    wave-4b: a token is now MANDATORY for this kind (``kernel.TOKEN_MANDATORY_KINDS``).
    Every route that calls this already sits behind ``admin_guard`` — the caller is
    already proven — so when nothing was *presented* via ``x-capability-token`` we mint
    a short-lived, single-capability operator token ourselves and present that instead
    of an empty one, letting the kernel's real capability nucleus run rather than
    tolerating an absent token. An explicitly presented token still wins (a future
    finer-grained caller can supply its own). ``make_action_kernel`` is imported lazily
    so the router stays import-cheap and the exerciser can substitute a spy.
    """
    from agents.core.kernel import kernel_enabled
    if not kernel_enabled():
        return None
    from agents.core.kernel.binding import make_action_kernel
    kernel = make_action_kernel(orch)
    if kernel is None:
        return None
    from agents.core.kernel import Action, Capability, Verdict
    from agents.core.kernel.capabilities import issue_operator_capability
    if not token_id:
        token_id = issue_operator_capability(getattr(orch, "capabilities", None), cap_name)
    scope = (payload or {}).get("scope", "global")
    decision = kernel(
        Action(kind=kind, agent="operator", title=f"admin {kind}",
               payload=payload, scope=scope, origin="external"),
        capability=Capability(token_id=token_id or "", name=cap_name))
    return decision.reason if decision.verdict is Verdict.DENY else None


@router.post("/api/security/spotlight", dependencies=[Depends(user_guard)])
async def security_spotlight(req: Request):
    """H17.1 — datamark untrusted content + flag prompt-injection attempts."""
    from agents.core.security.quarantine import spotlight
    try:
        body = await req.json()
    except Exception:
        body = {}
    text = (body or {}).get("text", "")
    if not text:
        return JSONResponse({"error": "text required"}, status_code=400)
    return nocache_json(spotlight(text, (body or {}).get("source", "untrusted")))


@router.post("/api/security/scan-injection", dependencies=[Depends(user_guard)])
async def security_scan_injection(req: Request):
    """H17.1 — return prompt-injection patterns found in text (empty = clean)."""
    from agents.core.security.quarantine import detect_injection
    try:
        body = await req.json()
    except Exception:
        body = {}
    flags = detect_injection((body or {}).get("text", ""))
    return nocache_json({"flags": flags, "suspicious": bool(flags)})


@router.get("/api/security/governance")
async def security_governance():
    """H17.2 — public trust scorecard: injection + harm suites + OWASP Top 10 + gate."""
    from agents.core.security.governance import governance_gate
    return nocache_json(governance_gate())


# ── H17.3 Capability tokens + out-of-band kill-switch ─────────────────────────

@router.post("/api/security/capabilities/issue", dependencies=[Depends(admin_guard)])
async def capabilities_issue(req: Request):
    """Mint a scoped, expiring capability token (out-of-band; admin only)."""
    orch, broker, err = require_component("capabilities", "capability broker not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = {}
    caps = (body or {}).get("capabilities") or []
    if not caps:
        return JSONResponse({"error": "capabilities required"}, status_code=400)
    # wave-4a: minting a capability is a privileged escalation → kernel-mediated. While a
    # halt is engaged this is denied; the operator's recovery path is to disengage the
    # kill-switch (which bypasses the kernel — see kill_switch_set) and then re-credential.
    denied = _admin_kernel_denial(
        orch, "admin.capability_issue", "admin:capability_issue",
        {"caps": sorted(str(c) for c in caps)},
        presented_capability(req))
    if denied is not None:
        return JSONResponse({"error": f"kernel denied: {denied}"}, status_code=403)
    try:
        ttl = float(body.get("ttl", 3600))
    except (TypeError, ValueError):
        return JSONResponse({"error": "ttl must be a number"}, status_code=400)
    token = broker.issue(caps, source=body.get("source", ""),
                         task_id=body.get("task_id", ""), ttl=ttl)
    return nocache_json({"ok": True, "token": token})


@router.get("/api/security/capabilities/check")
async def capabilities_check(token: str, capability: str, request: Request):
    """Check whether a token currently grants a capability (read-only)."""
    orch = get_orch()
    broker = getattr(orch, "capabilities", None) if orch else None
    kill = getattr(orch, "kill_switch", None) if orch else None
    if broker is None or kill is None:
        # Two components, one message: `require_component` guards one at a time,
        # and splitting this would rename the second refusal. The body still
        # comes from the shared factory so the shape stays in one place.
        return component_unavailable("capability broker not available")
    from agents.core.security.capability import authorize
    audit_capability(request, broker, token)   # H512: this open route would tell a guesser unseen
    return nocache_json(authorize(broker, kill, token, capability))


@router.get("/api/security/kill-switch")
async def kill_switch_status():
    """Public content-free out-of-band kill-switch status."""
    _, kill, err = require_component("kill_switch", "kill-switch not available")
    if err is not None:
        return err
    return nocache_json(kill.public_status())


@router.get("/api/security/kill-switch/details", dependencies=[Depends(admin_guard)])
async def kill_switch_details():
    """The existing full halt map for authenticated owner diagnostics."""
    _, kill, err = require_component("kill_switch", "kill-switch not available")
    if err is not None:
        return err
    from agents.core.two_stops import work_paused

    return shown_json({**kill.status(), **work_paused()})


@router.post("/api/security/kill-switch", dependencies=[Depends(admin_guard)])
async def kill_switch_set(req: Request):
    """Engage/disengage the kill-switch (operator action; agent can't reach this)."""
    orch, kill, err = require_component("kill_switch", "kill-switch not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = {}
    scope = (body or {}).get("scope", "global")
    if (body or {}).get("engage", True):
        # wave-4a: engaging a halt is a privileged escalation → kernel-mediated.
        # DISENGAGE is the safety-restoring action and is deliberately NOT mediated:
        # a halted kill-switch would otherwise DENY its own release (is_halted → deny),
        # bricking recovery. So disengage stays admin-guard-only and always works.
        denied = _admin_kernel_denial(
            orch, "admin.kill_switch", "admin:kill_switch",
            {"scope": scope, "engage": True},
            presented_capability(req))
        if denied is not None:
            return JSONResponse({"error": f"kernel denied: {denied}"}, status_code=403)
        engaged = kill.engage(scope, body.get("reason", ""))
        processes = getattr(orch, "processes", None)
        wake = getattr(processes, "wake_all", None)
        if callable(wake):
            wake()
        return nocache_json({"ok": True, "engaged": engaged})
    from agents.core.two_stops import work_paused

    # What still holds work back once the agents are released, and how that is lifted.
    return nocache_json({"ok": True, "disengaged": kill.disengage(scope), **work_paused()})


# ── K3 loop circuit breaker — status + operator reset ─────────────────────────

@router.get("/api/security/loop-breaker")
async def loop_breaker_status():
    """Kernel loop circuit-breaker status (read-only): tripped + threshold/window."""
    _, det, err = require_component("loop_detector", "loop breaker not available")
    if err is not None:
        return err
    return nocache_json(det.status())


@router.post("/api/security/loop-breaker/reset", dependencies=[Depends(admin_guard)])
async def loop_breaker_reset():
    """Reset (close) the kernel loop circuit-breaker after a runaway trip (operator action).

    Like the kill-switch *disengage*, this is a recovery action — admin-guard-only and
    deliberately NOT kernel-mediated, so a tripped breaker (or an engaged halt) can never
    block its own reset."""
    _, det, err = require_component("loop_detector", "loop breaker not available")
    if err is not None:
        return err
    was = det.tripped
    det.reset()
    return nocache_json({"ok": True, "was_tripped": was, "tripped": det.tripped})


# ── H17.4 Externally-anchored audit + intent attribution ──────────────────────

@router.post("/api/security/audit/action", dependencies=[Depends(admin_guard)])
async def audit_record_action(req: Request):
    """Record a signed action with causal intent attribution (why it happened)."""
    _, log, err = require_component("intent_log", "intent log not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = {}
    for k in ("actor", "action", "why"):
        if not (body or {}).get(k):
            return JSONResponse({"error": "actor, action, why required"}, status_code=400)
    entry = log.record(body["actor"], body["action"], body["why"],
                       cause=body.get("cause", ""), metadata=body.get("metadata"))
    return nocache_json({"ok": True, "entry": entry})


@router.get("/api/security/audit/intent", dependencies=[Depends(user_guard)])
async def audit_intent(limit: int = Query(100, ge=1, le=1000)):
    """List signed intent records + chain/signature verification."""
    _, log, err = require_component("intent_log", "intent log not available")
    if err is not None:
        return err
    # H495: an entry from before the scrub is signed as it is; it is masked where it is shown.
    return shown_json({"verify": log.verify(), "entries": without_words(
        log.list(limit), *INTENT_WORDS, "metadata")})       # H435: metadata repeats the call's own fields


@router.post("/api/security/audit/anchor", dependencies=[Depends(admin_guard)])
async def audit_anchor():
    """Anchor the audit / intent chain head into the external transparency log."""
    orch, anchor, err = require_component("transparency", "transparency anchor not available")
    if err is not None:
        return err
    root = ""
    if getattr(orch, "audit", None) is not None:
        try:
            root = orch.audit.tail_hash()
        except Exception:
            root = ""
    if not root and getattr(orch, "intent_log", None) is not None:
        root = orch.intent_log.head()
    receipt = anchor.anchor(root or "empty", source="audit")
    return nocache_json({"ok": True, "receipt": receipt})


@router.get("/api/security/audit/verify", dependencies=[Depends(user_guard)])
async def audit_verify():
    """Verify the Merkle hash chain of the security audit log (tamper evidence).

    'Tamper-evident' is only real if the chain is actually checked — this is the
    check. Returns the first broken row id when integrity fails.

    Reports `tamper_evident` separately from `valid`, because they are different claims:
    an UNKEYED chain that verifies proves only that nobody edited a row without also
    recomputing its hash, which anyone with file access can do. `reason` says which
    situation you are in, in plain English — including the case where a key was
    configured on a chain that predates it, which is a false verdict with a very
    different remedy from an actual rewrite (adversarial audit 2026-07-25, AUDIT-1)."""
    _, audit, err = require_component("audit", "audit log not available")
    if err is not None:
        return err
    return nocache_json(await asyncio.to_thread(audit.chain_status))


@router.get("/api/security/audit/anchors", dependencies=[Depends(user_guard)])
async def audit_anchors(limit: int = Query(100, ge=1, le=1000)):
    """List external anchor receipts + verify the anchor chain."""
    _, anchor, err = require_component("transparency", "transparency anchor not available")
    if err is not None:
        return err
    return nocache_json({"verify": anchor.verify(), "anchors": anchor.list(limit)})


@router.get("/api/security/posture", dependencies=[Depends(admin_guard)])
async def security_posture():
    """Packaged security posture: encrypted secrets + signed skills + sandbox + guardrails (H12.1)."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)

    # Secrets at-rest backend. `encrypted_at_rest` is DERIVED from it below, never
    # asserted: it used to be the literal `True`, so a box where the secret store
    # could not even be constructed still got a green "encrypted" badge on the
    # security posture page — the one screen whose whole job is to not do that.
    try:
        from core.secrets import SecretStore
        at_rest_cipher = SecretStore().backend
    except Exception:
        logger.warning("secret store unavailable — posture reports unknown", exc_info=True)
        at_rest_cipher = "unavailable"
    # "fernet"  → AES via the cryptography package.
    # "hmac-fallback" → the pure-Python HMAC-keystream + HMAC-tag cipher used when
    #   cryptography is absent. Genuinely encrypted and authenticated, but not a
    #   vetted AEAD, so it is reported as encrypted AND flagged as the weaker path
    #   rather than being silently equated with fernet.
    # anything else → we could not open the store, so we do not know.
    secrets_posture: dict = {"backend": at_rest_cipher}
    if at_rest_cipher in ("fernet", "hmac-fallback"):
        secrets_posture["encrypted_at_rest"] = True
        secrets_posture["strength"] = "aead" if at_rest_cipher == "fernet" else "fallback-cipher"
        if at_rest_cipher == "hmac-fallback":
            secrets_posture["note"] = (
                "the 'cryptography' package is not installed — secrets use the "
                "pure-Python fallback cipher; install it for AES-based Fernet"
            )
    else:
        secrets_posture["encrypted_at_rest"] = None  # unknown, not false and not true
        secrets_posture["note"] = "secret store could not be opened — at-rest state unknown"

    # Skill signing posture.
    from core.skills import signing as _signing
    from agents.core import product_posture
    from agents.core.security import hardened as _hardened
    skills = list(getattr(orch.skills, "skills", {}).values()) if getattr(orch, "skills", None) else []
    skill_rows = [s.to_dict() for s in skills]
    untrusted = [s for s in skill_rows if not s.get("trusted")]

    # Sandbox isolation posture (HF-6 — flag host-exec without isolation, not just
    # docker availability). Reflects the orchestrator's live Sandbox instance.
    try:
        sandbox_sec = orch.sandbox.security_status()
    except Exception:
        # Sandbox is optional; absence just means posture reports an unavailable
        # backend rather than failing the security-posture endpoint. `isolated` and
        # `insecure_host_exec` are None rather than False — False would be a claim
        # ("nothing runs unisolated") made from a status read that failed.
        sandbox_sec = {"backend": "unavailable", "isolated": None,
                       "insecure_host_exec": None, "docker": False,
                       "note": "sandbox status could not be read"}

    return nocache_json({
        "secrets": secrets_posture,
        "data_handling": _data_handling_posture(getattr(orch, "llm_router", None), role_context=orch),
        "credential_shares": _credential_shares_posture(),
        "skills": {
            # signing_posture() rather than require_signed(): the latter raises on a
            # misconfigured gate (enforcement on, no key), which is correct for the
            # enforcement path and useless here — a 500 tells the owner nothing. This
            # reports `effective` and `integrity_only` so "the flag is on" is not mistaken
            # for "signatures prove authorship" (SEC-B2).
            **_signing.signing_posture(),
            "total": len(skill_rows),
            "trusted": len(skill_rows) - len(untrusted),
            "untrusted": len(untrusted),
            "untrusted_names": [s["name"] for s in untrusted],
            "detail": skill_rows,
        },
        "sandbox": {"docker_available": sandbox_sec.get("docker", False), **sandbox_sec},
        "guardrails": {"mode": orch.get_setting("security.guardrails_mode", "WARN")},
        # CDX-12: the Design-Partner / Hardened profile posture (opt-in, default-off).
        "hardened": _hardened.posture(),
        "product_posture": product_posture.snapshot(getattr(orch, "_runtime_settings", {})),
        # H490: a hub in safe mode runs in a reduced posture, and says which layers it left out.
        "safe_mode": _safe_mode_status(),
        # H501: the host's own posture (root, sshd passwords, container storage), read now.
        "host": await asyncio.to_thread(_host_posture),
        # H500: known-compromised releases installed in this interpreter or pinned by an MCP
        # server or an extension, acknowledged or not.
        "advisories": await asyncio.to_thread(_advisory_posture),
    })


def _credential_shares_posture():
    """H496: which of the owner's integrations guest turns may use (none by default)."""
    from agents.core.security import credential_scope
    try:
        return credential_scope.describe()
    except Exception:
        return {"kinds": list(credential_scope.KINDS), "shares": [], "error": "share ledger unavailable"}


def _data_handling_posture(router_, *, role_context=None):
    from agents.core.llm.data_handling import COVERAGE, posture
    if router_ is None:
        return {"providers": [], "settings_readable": False, "coverage": COVERAGE}
    try:
        return posture(router_, role_context=role_context)
    except Exception:
        logger.warning("data-handling posture unavailable", exc_info=True)
        return {"providers": [], "settings_readable": False, "coverage": COVERAGE}


def _host_posture() -> dict:
    from agents.core import host_posture

    return host_posture.report()


def _advisory_posture() -> dict:
    """H500: a check that could not run is ``unknown``, never an empty (clean-looking) list,
    and never fails the whole posture read: its module failing to import (it needs
    ``packaging``) included."""
    try:
        from agents.core.security import dep_audit

        return dep_audit.advisory_posture()
    except Exception as exc:
        logger.warning("known-compromised release check unavailable", exc_info=True)
        return {"status": "unknown", "reason": "advisories_unavailable", "detail": type(exc).__name__,
                "checked": [], "hits": [], "unacknowledged": None, "errors": []}


def _safe_mode_status() -> dict:
    from agents.core import safe_mode

    return safe_mode.status()
