"""H32.6 governed capability-acquisition status, audit, and lifecycle controls."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, Field

from agents.core.acquisition import approval
from agents.core.acquisition.managed_signing import SigningError
from agents.core.acquisition.package_store import PackageStoreError
from agents.core.acquisition.promotion import PromotionError, SigningKeyUnusable
from agents.core.acquisition.quarantine import QuarantineError
from agents.core.acquisition.store import CapabilityStoreError
from agents.core.app_state import get_orch
from agents.core.autonomy.decision_reasons import Responder, responder_scope
from agents.core.routers._deps import admin_guard, user_guard
from agents.core.web_helpers import nocache_json

logger = logging.getLogger("jarvis.web")

router = APIRouter(tags=["acquisition"])


class AcquisitionPurgeBody(BaseModel):
    model_config = {"extra": "forbid"}

    confirm: str = Field(..., min_length=1, max_length=64)


def _get_runtime():
    orch = get_orch()
    return getattr(orch, "acquisition", None) if orch is not None else None


def _unavailable():
    return nocache_json(
        {"status": "refused", "reason": "acquisition_unavailable"},
        status_code=409,
    )


@router.get("/api/acquisition/status", dependencies=[Depends(user_guard)])
async def acquisition_status():
    runtime = _get_runtime()
    if runtime is None:
        return nocache_json(
            {
                "enabled": False,
                "status": "unavailable",
                "reason": "acquisition_runtime_unavailable",
                "states": {},
                "reuse": {
                    "reused": 0,
                    "generated": 0,
                    "blocked": 0,
                    "abandoned": 0,
                    "reuse_rate": 0.0,
                },
                "packages": [],
                "audit": {
                    "status": "unavailable",
                    "events": 0,
                    "summarized_events": 0,
                    "chain_valid": False,
                },
            }
        )
    return nocache_json(runtime.status_snapshot())


@router.get("/api/acquisition/events", dependencies=[Depends(user_guard)])
async def acquisition_events(
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
):
    runtime = _get_runtime()
    if runtime is None:
        return nocache_json(
            {"enabled": False, "status": "unavailable", "events": []}
        )
    snapshot = runtime.status_snapshot()
    return nocache_json(
        {
            "enabled": bool(snapshot.get("enabled")),
            "status": str(snapshot.get("status", "unavailable")),
            "events": runtime.list_audit_events(limit=limit),
        }
    )


@router.get("/api/acquisition/requests", dependencies=[Depends(admin_guard)])
async def acquisition_requests(
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    """List the capability gaps a drive can actually be started from.

    Without this, `POST /api/acquisition/{request_id}/drive` was unaddressable:
    the audit ledger only exposes `request_hash` and the status snapshot only
    exposes per-state counts, so no surface in the product ever hands out a
    `request_id`. Only MISSING and BLOCKED are listed — `synthesize_and_propose`
    moves the request to `researching`, and `_TRANSITIONS` allows that edge from
    exactly those two states.

    The raw `goal` and the `fingerprint` are deliberately NOT projected: the
    ledger hashes goals on purpose and the HUD's contract is that they never
    reach it. `agent_id` + `reason` + `occurrences` + a short id is enough to
    pick a row.
    """
    runtime = _get_runtime()
    if runtime is None:
        return _unavailable()
    if runtime.is_enabled():
        try:
            # H353: a card declined in the inbox or a chat opens its gap again.
            await approval.settle(get_orch(), runtime)
        except _STATE_ERRORS:
            logger.warning("declined acquisition proposals could not be recorded", exc_info=True)
    if not runtime.is_enabled() or getattr(runtime, "request_store", None) is None:
        # Disabled stays lazy: no ensure_ledger(), nothing touches disk.
        return nocache_json({"enabled": False, "status": "disabled", "requests": []})
    from agents.core.acquisition.models import RequestStatus

    try:
        rows = runtime.request_store.list(
            statuses={RequestStatus.MISSING, RequestStatus.BLOCKED}
        )
    except Exception:  # fail closed, mirroring status_snapshot's closed-fail projection
        logger.warning("acquisition request listing failed", exc_info=True)
        rows = []
    return nocache_json(
        {
            "enabled": True,
            "requests": [
                {
                    "request_id": row.request_id,
                    "status": row.status.value,
                    "agent_id": row.agent_id,
                    "reason": row.reason,
                    "occurrences": row.occurrences,
                    "updated_at": row.updated_at,
                }
                for row in rows[:limit]
            ],
        }
    )


# ── H353: the owner's answer to what Nerva generated for itself ───────────────
# A drive ends in a proposal that waits. These routes show it, with the source and tests as
# they would be installed, and answer its card: approving signs, stores and registers the
# package, which then only ever runs in the sandbox. The goal it was written for stays out,
# as in the request list above.

_ProposalId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
_STATE_ERRORS = (PromotionError, QuarantineError, CapabilityStoreError, PackageStoreError)


class AcquisitionDecisionBody(BaseModel):
    model_config = {"extra": "forbid"}

    approve: bool
    #: The package the answer was given to, as the page showed it.
    package_hash: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    reason: str | None = Field(None, max_length=1000)


def _state_unreadable():
    logger.warning("acquisition proposals could not be read", exc_info=True)
    return nocache_json({"status": "refused", "reason": "acquisition_state_unavailable"}, status_code=503)


def _signing_store_unavailable(exc: Exception, status_code: int):
    """The signing code's own fixed sentence, with the folder the owner can put back."""
    return nocache_json({"status": "refused", "reason": "signing_store_unavailable", "needs": [str(exc)]},
                        status_code=status_code)


def _decision_refused(refused: approval.DecisionRefused):
    body: dict[str, Any] = {"status": "refused", "reason": refused.reason}
    if refused.needs:
        body["needs"] = list(refused.needs)
    if refused.detail:
        body["detail"] = refused.detail
    return nocache_json(body, status_code=refused.status_code)


@router.get("/api/acquisition/proposals", dependencies=[Depends(admin_guard)])
async def acquisition_proposals(limit: Annotated[int, Query(ge=1, le=200)] = 50):
    """The generated capabilities waiting for the owner's answer, then the answered ones."""
    runtime = _get_runtime()
    if runtime is None:
        return _unavailable()
    if not runtime.is_enabled():
        return nocache_json({"enabled": False, "status": "disabled", "proposals": []})
    try:
        rows = await approval.proposals(get_orch(), runtime, limit=limit)
    except _STATE_ERRORS:
        return _state_unreadable()
    if rows is None:
        return nocache_json({"enabled": True, "status": "unavailable",
                             "reason": "promotion_runtime_unavailable", "proposals": []})
    return nocache_json({"enabled": True, "status": "ready", "signing_key": runtime.signing_key_ready(),
                         "signing_key_lost": runtime.signing_key_lost(), "proposals": rows})


@router.get("/api/acquisition/proposals/{proposal_id}", dependencies=[Depends(admin_guard)])
async def acquisition_proposal(proposal_id: _ProposalId):
    """One proposal with its source and tests whole."""
    runtime = _get_runtime()
    if runtime is None:
        return _unavailable()
    try:
        return nocache_json(await approval.proposal(get_orch(), runtime, proposal_id))
    except approval.DecisionRefused as refused:
        return _decision_refused(refused)
    except _STATE_ERRORS:
        return _state_unreadable()


@router.post("/api/acquisition/proposals/{proposal_id}/decision", dependencies=[Depends(admin_guard)])
async def acquisition_decide(proposal_id: _ProposalId, body: AcquisitionDecisionBody):
    """Approve (install now, signed) or reject one proposal, quoting the package it shows."""
    runtime = _get_runtime()
    if runtime is None:
        return _unavailable()
    try:
        with responder_scope(Responder.owner_web()):
            return nocache_json(await approval.decide(
                get_orch(), runtime, proposal_id, approve=body.approve,
                package_hash=body.package_hash, reason=body.reason))
    except approval.DecisionRefused as refused:
        return _decision_refused(refused)
    except _STATE_ERRORS:
        return _state_unreadable()


@router.post("/api/acquisition/signing-key", dependencies=[Depends(admin_guard)])
async def acquisition_signing_key():
    """Create the key this hub signs installed packages with, once. It is never returned, and
    it approves nothing: each install still waits for the owner."""
    runtime = _get_runtime()
    if runtime is None:
        return _unavailable()
    try:
        status = runtime.create_signing_key()
    except SigningError as exc:
        logger.warning("the package signing store could not be read or written", exc_info=True)
        return _signing_store_unavailable(exc, 503)
    if status == "unavailable":
        return nocache_json({"status": "refused", "reason": "promotion_runtime_unavailable"}, status_code=409)
    return nocache_json({"status": status})


@router.get("/api/acquisition/ledger/export", dependencies=[Depends(admin_guard)])
async def acquisition_export():
    runtime = _get_runtime()
    if runtime is None:
        return _unavailable()
    return nocache_json(runtime.export_audit())


@router.post("/api/acquisition/ledger/purge", dependencies=[Depends(admin_guard)])
async def acquisition_purge(body: AcquisitionPurgeBody):
    if body.confirm != "PURGE ACQUISITION DETAIL":
        return nocache_json(
            {"status": "refused", "reason": "exact_owner_confirmation_required"},
            status_code=409,
        )
    runtime = _get_runtime()
    if runtime is None:
        return _unavailable()
    result = runtime.purge_audit(actor="owner")
    return nocache_json({"status": "purged", **result})


_SkillName = Annotated[
    str,
    Path(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]{0,63}$"),
]


@router.post("/api/acquisition/{name}/revoke", dependencies=[Depends(admin_guard)])
async def acquisition_revoke(name: _SkillName):
    runtime = _get_runtime()
    if runtime is None:
        return _unavailable()
    try:
        return nocache_json(await runtime.revoke(name))
    except (PromotionError, PackageStoreError, KeyError, ValueError):
        return nocache_json(
            {"status": "refused", "reason": "revocation_refused"},
            status_code=409,
        )


@router.post("/api/acquisition/{name}/rollback", dependencies=[Depends(admin_guard)])
async def acquisition_rollback(name: _SkillName):
    runtime = _get_runtime()
    if runtime is None:
        return _unavailable()
    try:
        return nocache_json(await runtime.rollback(name))
    except SigningKeyUnusable as exc:
        return _signing_store_unavailable(exc, 409)
    except (PromotionError, PackageStoreError, KeyError, ValueError):
        return nocache_json(
            {"status": "refused", "reason": "rollback_refused"},
            status_code=409,
        )


# ── A8-i: the production trigger for the governed acquisition loop ─────────────
# `AcquisitionRuntime.synthesize_and_propose` had no caller outside tests and the
# hermetic reality pack, so the H32 loop could only be driven from a Python shell
# and owner gate A8's §N walkthrough was unrunnable. This admin route drives
# gap → reuse-check → research → strict-local generate → sandbox verify →
# propose; every downstream rail (AST allowlist, grounding gate, sandbox,
# permanent owner approval, kernel gate) is unchanged and still holds.

_RequestId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


class AcquisitionCaseBody(BaseModel):
    model_config = {"extra": "forbid"}

    input: Any
    expected: Any


class AcquisitionDriveBody(BaseModel):
    model_config = {"extra": "forbid"}

    entrypoint: str = Field("run", pattern=r"^[a-z_][a-z0-9_]{0,63}$")
    cases: list[AcquisitionCaseBody] = Field(..., min_length=1, max_length=16)


def _sandbox_runner():
    """Sandbox command runner override — ``None`` selects the real Docker runner.
    Module-level so hermetic tests inject a fake sequence the way the H32 suite
    already does for ``synthesize_and_propose``'s ``runner=`` parameter."""
    return None


def _drive_seams():
    """Build the production research/generate seams, or an honest degraded 409.

    Returns ``(research, generate, None)`` on success, else ``(None, None,
    JSONResponse)``. Module-level so tests inject fakes the way they already do
    for ``_get_runtime``. The research path is constructed FRESH from
    ``SEARXNG_URL`` — never from the live websearch plugin, whose Tavily key
    would make the strict-local research backend refuse (cloud is forbidden on
    this path by design)."""
    import os

    from agents.core.acquisition.llm_synth import draft_plan, generate_capability
    from agents.core.acquisition.research import GovernedResearch, ResearchError
    from agents.core.plugins.degradation import degraded

    orch = get_orch()
    llm_router = getattr(orch, "llm_router", None) if orch is not None else None
    try:
        if llm_router is None:
            raise RuntimeError("no llm router")
        from agents.core.llm.auxiliary_text import AuxiliaryConfigError, task_backend

        try:            # H261: each step may have its own local server
            for task in ("acquisition_draft", "acquisition_capability"):
                task_backend(llm_router, task)
        except AuxiliaryConfigError:
            llm_router.local_backend  # noqa: B018 — unreadable choices are refused by the step itself
    except RuntimeError:
        return None, None, nocache_json(
            degraded(
                {"status": "refused"},
                reason="local_llm_required",
                needs=["a running LM Studio or Ollama local backend"],
            ),
            status_code=409,
        )

    try:
        research = GovernedResearch.from_websearch(
            searxng_url=os.environ.get("SEARXNG_URL", "").strip(),
            enabled=True,
            network_consent=True,
            draft=lambda goal, references: draft_plan(goal, references, router=llm_router),
        )
    except ResearchError:
        return None, None, nocache_json(
            degraded(
                {"status": "refused"},
                reason="searxng_backend_required",
                needs=["SEARXNG_URL"],
            ),
            status_code=409,
        )

    async def _generate(prompt: dict) -> dict:
        return await generate_capability(prompt, router=llm_router)

    return research, _generate, None


@router.post("/api/acquisition/{request_id}/drive", dependencies=[Depends(admin_guard)])
async def acquisition_drive(request_id: _RequestId, body: AcquisitionDriveBody):
    """Drive the governed acquisition loop for a captured capability gap."""
    from agents.core.plugins.degradation import degraded

    runtime = _get_runtime()
    if runtime is None:
        return _unavailable()
    if not runtime.is_enabled():
        return nocache_json(
            degraded(
                {"status": "refused"},
                reason="acquisition_disabled",
                needs=["settings: acquisition.enabled"],
            ),
            status_code=409,
        )
    store = getattr(runtime, "request_store", None)
    request = store.get(request_id) if store is not None else None
    if request is None:
        return nocache_json(
            {"status": "refused", "reason": "capability_request_not_found"},
            status_code=404,
        )

    # Reuse-before-generate: an available install/reuse candidate outranks synthesis.
    # A resolver failure degrades to synthesis (still fully governed), never a 500.
    try:
        decision = runtime.resolve_gap(request_id, get_orch())
    except Exception:
        logger.warning("acquisition reuse resolution failed; proceeding", exc_info=True)
        decision = None
    if decision is not None and decision.outcome != "no_reuse":
        return nocache_json(
            {
                "status": "refused",
                "reason": "reuse_available",
                "outcome": decision.outcome,
                "candidate": getattr(decision, "candidate_id", None),
            },
            status_code=409,
        )

    from agents.core.acquisition.generator import CapabilityContract, ContractCase

    try:
        # The contract is system-owned: the goal comes from the captured request,
        # never from the caller — only entrypoint/cases are caller-supplied.
        contract = CapabilityContract(
            goal=request.goal,
            entrypoint=body.entrypoint,
            cases=tuple(
                ContractCase(input=case.input, expected=case.expected) for case in body.cases
            ),
        )
    except (TypeError, ValueError):
        # Exception text stays out of the HTTP body (information exposure);
        # the server log keeps the specifics.
        logger.info("acquisition drive rejected an invalid contract", exc_info=True)
        return nocache_json(
            {"status": "refused", "reason": "invalid_contract"},
            status_code=400,
        )

    if runtime.ensure_promotion() is None:
        return nocache_json(
            degraded(
                {"status": "refused"},
                reason="promotion_unavailable",
                needs=[
                    "JARVIS_ACQUISITION_SANDBOX_IMAGE (digest-pinned)",
                    "bound tool_rpc + marketplace (autonomy_coordinator wiring)",
                ],
            ),
            status_code=409,
        )

    research, generate, degrade_response = _drive_seams()
    if degrade_response is not None:
        return degrade_response

    try:
        proposal = await runtime.synthesize_and_propose(
            request_id,
            contract=contract,
            research=research,
            generate=generate,
            runner=_sandbox_runner(),
        )
    except Exception:  # SynthesisError is a RuntimeError, not GenerationError
        logger.warning("acquisition drive failed", exc_info=True)
        proposal = None
    if proposal is None:
        updated = store.get(request_id)
        return nocache_json(
            {
                "status": "refused",
                "reason": "synthesis_failed",
                "request_status": updated.status.value if updated is not None else "unknown",
            },
            status_code=409,
        )
    # H353: the proposal goes to the owner's decision inbox. Without a queue to take the card
    # it still waits on the Acquisition page, which can answer it.
    asked = approval.request_card(get_orch(), runtime.ensure_promotion(), proposal)
    return nocache_json(
        {
            "status": "proposed",
            "proposal_id": proposal.proposal_id,
            "name": proposal.name,
            "request_status": "approval_pending",
            "task_id": asked.get("pending"),
            **({"card_refused": asked["refused"]} if "refused" in asked else {}),
            **({"card_detail": asked["detail"]} if asked.get("detail") else {}),
        }
    )


__all__ = ["AcquisitionCaseBody", "AcquisitionDriveBody", "AcquisitionPurgeBody", "router"]
