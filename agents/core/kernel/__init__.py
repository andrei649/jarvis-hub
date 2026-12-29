"""kernel — ORIZONT-24 Track K · the Action Kernel (K1 facade).

One mediated front door so **every** privileged agent action passes through
``authorize(action, capability, budget) -> Decision`` (``grant | deny | queue``).

**Compose, don't replace.** This facade calls the *existing* primitives — it does
not reimplement them:
  * KillSwitch + CapabilityBroker → the ``security.capability.authorize`` nucleus.
  * risk classification → ``autonomy.policy.AutonomyPolicy.decide``.
  * approval card → ``autonomy.dry_run.preview_task`` (the shape brokers build today).
  * audit → an ``IntentLog``-style sink (``.record(actor, action, why, metadata)``).

A ``QUEUE`` decision reuses today's ``TaskQueue`` (the broker still enqueues);
the kernel only decides grant/deny/queue. Default-OFF behind ``JARVIS_ACTION_KERNEL``
(see ``flags.kernel_enabled``); K2/K3/K4 deepen capabilities/budgets/syscalls.
"""

from __future__ import annotations

if __name__ != "agents.core.kernel":
    raise ImportError("Action Kernel authority must be imported as agents.core.kernel")

import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from ..security.capability import authorize as _capability_authorize
from ..security.taint import is_tainted, is_untrusted_source
from .budget import CALLER_TOO_OFTEN, BudgetDimension, BudgetLedger, BudgetLimits, LoopDetector
from .flags import kernel_enabled
from .metrics import KERNEL_METRICS
from .unattended import QUEUE as _UNATTENDED_QUEUE
from .unattended import bound_door, is_check_only, unattended_door, with_policy

# NOTE: autonomy.policy / autonomy.dry_run are imported lazily inside authorize()
# — importing them at module top would pull the whole autonomy package (observer,
# watchers, …) during a broker→kernel import and risk a cycle. security.capability
# and flags are broker-free, so they're safe at top.

__all__ = [
    "Verdict", "Action", "Capability", "Budget", "Decision",
    "BudgetLimits", "BudgetDimension", "BudgetLedger", "LoopDetector",
    "authorize", "revalidate", "kernel_enabled", "TOKEN_MANDATORY_KINDS",
]


class Verdict(StrEnum):
    """The three outcomes of a mediation decision."""
    GRANT = "grant"   # execute now
    DENY = "deny"     # refused (carries a reason)
    QUEUE = "queue"   # routed to the approval queue (an interrupt-budgeted card)


@dataclass(frozen=True)
class Action:
    """A privileged action presented for mediation."""
    kind: str                              # broker KIND, e.g. "call.outbound"
    agent: str = "jarvis"
    title: str = ""
    payload: dict = field(default_factory=dict)
    scope: str = "global"                  # kill-switch scope (node uses "node:<id>")
    origin: str = "generated"


@dataclass(frozen=True)
class Capability:
    """The capability a caller presents. K1 tolerates an empty token (brokers do
    not yet carry one); K2 makes a valid token mandatory for privileged actions
    — starting with :data:`TOKEN_MANDATORY_KINDS` (wave-4b), other KERNEL kinds
    stay K1-tolerant until their own wave flips them."""
    token_id: str = ""
    name: str = ""


# K2 wave-4b: for these action kinds a capability token is MANDATORY — an absent
# token no longer falls through to kill-switch-only gating (unlike every other
# KERNEL-mediated kind, still K1-tolerant). The two callers of these kinds
# (routers/security.py, routers/memory_kg.py) already mint an operator token
# themselves when the caller didn't present one explicitly (see
# kernel.capabilities.issue_operator_capability), so a legitimate
# already-authenticated request is unaffected; this only refuses a call that
# genuinely reaches the kernel with no token at all (a mint failure, or a
# caller that bypasses the router helpers).
TOKEN_MANDATORY_KINDS = frozenset({"admin.kill_switch", "admin.capability_issue", "kg.write"})


@dataclass(frozen=True)
class Budget:
    """Carried on every action. **Inert in K1** — money caps already live in the
    policy and the interrupt budget is checked by the broker; K3 gives this teeth
    (per-task token/wall-time/recursion + a loop-wide circuit breaker)."""
    amount: float = 0.0
    interrupt_remaining: int | None = None


@dataclass(frozen=True)
class Decision:
    """``grant | deny(reason) | queue(card)``."""
    verdict: Verdict
    reason: str = ""
    tier: int | None = None
    card: dict | None = None
    task_id: int | None = None

    @property
    def allowed(self) -> bool:
        return self.verdict is Verdict.GRANT


def _emit_audit(audit, action: Action, decision: Decision) -> None:
    """Best-effort audit of every decision — never blocks the gate.

    This is the universal exit for *every* decision, so it's also where the in-process
    metrics meter tallies (grant/deny/queue per kind), independent of whether a durable
    ``audit`` sink is wired. Both are best-effort: observability must never break the gate.
    """
    with contextlib.suppress(Exception):  # observability tally — never blocks the gate
        KERNEL_METRICS.record(action.kind, decision.verdict.value, decision.reason)
    if audit is None:
        return
    # best-effort: an audit hiccup must never block authorization
    with contextlib.suppress(Exception):  # pragma: no cover
        metadata = {"verdict": decision.verdict.value, "tier": decision.tier,
                    "scope": action.scope, "agent": action.agent}
        if decision.verdict is Verdict.GRANT and decision.task_id is not None:
            metadata["approved_task_id"] = decision.task_id
        audit.record(
            actor="kernel",
            action=f"authorize:{action.kind}",
            why=f"{decision.verdict.value}:{decision.reason}" if decision.reason
            else decision.verdict.value,
            metadata=metadata,
        )


def authorize(action: Action,
              capability: Capability | None = None,
              budget: Budget | None = None,
              *,
              kill_switch=None,
              capabilities=None,
              policy,
              audit=None,
              budget_ledger: BudgetLedger | None = None,
              loop_detector: LoopDetector | None = None,
              now: float | None = None,
              approval_check: Callable[[Action], bool] | None = None,
              unattended_policy: Callable[[], object] | None = None,
              _non_consuming: bool = False) -> Decision:
    """Mediate a privileged *action*. Composes the existing nucleus + policy + audit.

    Order (mirrors the design diagram): kill-switch + capability → budget/loop
    scheduler (K3) → policy → audit (always). Returns ``Decision ∈ grant | deny | queue``.

    The K3 scheduler is **inert unless** a ``budget_ledger`` and/or ``loop_detector`` is
    supplied: a runaway loop (breaker tripped) or an over-budget task (token/time/depth)
    is denied *before* policy work, audited. K1 brokers pass neither, so behavior is
    unchanged for them.
    """
    from ..autonomy.dry_run import preview_task
    from ..autonomy.policy import ACT, ASK, NOTIFY, RiskTier

    capability = capability or Capability()
    # `budget` is accepted but inert in K1 (money caps live in the policy, the
    # interrupt budget is checked by the broker); K3 gives it teeth. Intentionally
    # not normalized/read here.

    # 1) Kill-switch + capability — via the existing nucleus when a token is
    #    presented, else kill-switch only for most kinds (K1-tolerant); wave-4b
    #    makes a token mandatory for TOKEN_MANDATORY_KINDS specifically.
    if capability.token_id and capabilities is not None:
        gate = _capability_authorize(
            capabilities, kill_switch, capability.token_id, capability.name,
            scope=action.scope, now=now,
        )
        if not gate.get("allowed"):
            decision = Decision(Verdict.DENY, reason=gate.get("reason", "denied"))
            if not _non_consuming:
                _emit_audit(audit, action, decision)
            return decision
    elif capabilities is not None and action.kind in TOKEN_MANDATORY_KINDS:
        # K2 wave-4b: no token presented for a token-mandatory kind. Surface a
        # halted kill-switch with its own reason first (matches the presented-
        # token path, where the nucleus checks the kill-switch before the
        # capability), then fail closed on the missing token.
        if kill_switch is not None and kill_switch.is_halted(action.scope):
            decision = Decision(Verdict.DENY,
                                reason=f"kill-switch engaged for scope '{action.scope}'")
        else:
            decision = Decision(Verdict.DENY, reason="capability token required for this action")
        if not _non_consuming:
            _emit_audit(audit, action, decision)
        return decision
    elif kill_switch is not None and kill_switch.is_halted(action.scope):
        decision = Decision(Verdict.DENY,
                            reason=f"kill-switch engaged for scope '{action.scope}'")
        if not _non_consuming:
            _emit_audit(audit, action, decision)
        return decision

    # 1b) Plan mode (H668) — a session the owner put in plan mode runs reads only. It is
    #     a floor in front of the policy, the approval queue and every sealed receipt, so
    #     a plan turn cannot even queue a card for a write. It only ever denies: a kind it
    #     does not refuse falls through to the gates below, unchanged.
    from .plan_mode import action_denial as _plan_mode_denial

    try:
        planned = _plan_mode_denial(action.kind, action.payload)
    except Exception:  # noqa: BLE001 — a plan-mode check that fails, fails closed
        from .plan_mode import current_session as _plan_session
        planned = "plan mode: state unavailable" if _plan_session() else None
    if planned is not None:
        decision = Decision(Verdict.DENY, reason=planned)
        if not _non_consuming:
            _emit_audit(audit, action, decision)
        return decision

    # 1c) A skill package its scan found dangerous (H332) is refused here too: a floor in
    #     front of the policy, so no autonomy level and no approval turns it into a grant.
    #     A scan that names no known verdict is refused as well.
    scan = action.payload.get("scan") if isinstance(action.payload, dict) else None
    if action.kind in ("skill.install", "skill.generation") and scan is not None and (
            not isinstance(scan, dict) or scan.get("verdict") not in ("safe", "caution")):
        decision = Decision(Verdict.DENY, reason="the skill package scan refused it")
        if not _non_consuming:
            _emit_audit(audit, action, decision)
        return decision

    # 2) Budget + loop circuit breaker (K3, folds H23.1). Inert unless supplied — a
    #    runaway loop or an over-budget task is halted at the front door before any work.
    if loop_detector is not None and not (
        not loop_detector.tripped if _non_consuming else loop_detector.record(action.kind, now)
    ):
        # An outside caller past its own limit is refused while the breaker stays closed.
        decision = Decision(Verdict.DENY, reason="loop circuit breaker tripped (runaway)"
                            if loop_detector.tripped else CALLER_TOO_OFTEN)
        if not _non_consuming:
            _emit_audit(audit, action, decision)
        return decision
    if budget_ledger is not None:
        over = budget_ledger.exceeded(now)
        if over:
            decision = Decision(Verdict.DENY, reason=f"budget: {over}")
            if not _non_consuming:
                _emit_audit(audit, action, decision)
            return decision

    # 3) Policy — the single risk-classification + outcome evaluation for this action.
    # Kernel-owned identity (kind/agent) must win over payload: a request body or
    # LLM tool args forwarded as payload must not be able to shadow the action's
    # kind/agent (or spoof risk_tier) and downgrade a QUEUE-worthy action to GRANT.
    pdec = policy.decide({**(action.payload or {}), "kind": action.kind, "agent": action.agent})
    tier = int(pdec.tier)
    # 3a) Unattended origins (H676, ``kernel/unattended.py``) — nobody is there to answer
    #     a request from the scheduler's doors, or from one the turn came through. A name
    #     that is no door is refused before any card exists; a scheduler door is never
    #     granted on the policy alone (3c for the others). A sealed receipt (a recorded
    #     approval of that exact task) is decided below, unchanged.
    label_door, turn_door = unattended_door(action.origin), bound_door()
    refused = next((found for found in (label_door, turn_door)
                    if found is not None and found.disposition != _UNATTENDED_QUEUE), None)
    # Whether a person approved this exact action knowing that its turn had read text from outside (3b).
    outside_approved = False
    if refused is not None:
        decision = Decision(Verdict.DENY, reason=refused.reason, tier=tier)
    elif pdec.outcome in (ACT, NOTIFY) and label_door is not None:
        card = preview_task({"kind": action.kind, "title": action.title,
                             "payload": action.payload, "risk_tier": tier})
        decision = Decision(Verdict.QUEUE, reason=f"{label_door.reason}; {pdec.reason}",
                            tier=tier, card=card)
    elif pdec.outcome in (ACT, NOTIFY):
        decision = Decision(Verdict.GRANT, reason=pdec.reason, tier=tier)
    else:  # ASK (or anything unexpected) → queue for approval
        # Only a trusted, action-bound receipt can satisfy the ordinary tier-3
        # policy ASK for terminal, checkpoint, a private Hermes continuation,
        # or exact signed provider admission. The payload's
        # ID alone carries no authority.
        approved_task_id = (
            action.payload.get("approved_task_id")
            if isinstance(action.payload, dict) else None
        )
        trusted_receipt = False
        sealed_terminal = action.kind == "terminal.exec"
        sealed_checkpoint = action.kind in {"checkpoint.restore", "checkpoint.maintenance"}
        sealed_hermes = action.kind == "hermes.runtime"
        # G17: an owner hook run carries the receipt of the human-accepted task that
        # activated that exact hook; the hooks store's check confirms the binding.
        sealed_hook = action.kind == "hook.exec"
        # An exact, human-accepted hub update card carries a signed RUNNING
        # task checked by the update executor at the physical-effect fence.
        sealed_update = action.kind == "hub.update"
        sealed_restart = action.kind == "hub.restart"
        sealed_provider = False
        sealed_provider_egress = False
        sealed_provider_credential = False
        sealed_provider_selection = False
        sealed_custom_endpoint = False
        sealed_browser_step = False
        if action.kind == "plugin.load":
            from ..llm.providers.admission_contract import PROVIDER_LOAD_CONTRACT
            with contextlib.suppress(Exception):
                sealed_provider = PROVIDER_LOAD_CONTRACT.evaluate(action.payload).admissible
        elif action.kind == "plugin.egress":
            from ..llm.providers.admission_contract import PROVIDER_EGRESS_CONTRACT
            with contextlib.suppress(Exception):
                sealed_provider_egress = PROVIDER_EGRESS_CONTRACT.evaluate(action.payload).admissible
        elif action.kind == "provider.credential":
            from ..llm.providers.admission_contract import PROVIDER_CREDENTIAL_CONTRACT
            from ..llm.providers.install_service import credential_receipt_matches
            with contextlib.suppress(Exception):
                sealed_provider_credential = (
                    PROVIDER_CREDENTIAL_CONTRACT.evaluate(action.payload).admissible
                    and credential_receipt_matches(action))
        elif action.kind == "provider.selection":
            from ..llm.providers.admission_contract import PROVIDER_SELECTION_CONTRACT
            from ..llm.providers.install_service import selection_receipt_matches
            with contextlib.suppress(Exception):
                sealed_provider_selection = (
                    PROVIDER_SELECTION_CONTRACT.evaluate(action.payload).admissible
                    and selection_receipt_matches(action))
        elif action.kind == "provider.custom_endpoint":
            from ..llm.custom_endpoint_consent import receipt_matches
            from ..llm.custom_endpoint_contract import CUSTOM_ENDPOINT_CONTRACT
            with contextlib.suppress(Exception):
                sealed_custom_endpoint = (
                    CUSTOM_ENDPOINT_CONTRACT.evaluate(action.payload).admissible
                    and receipt_matches(action))
        elif action.kind == "browser.step":
            from ..browser_kernel import browser_receipt_matches
            with contextlib.suppress(Exception):
                sealed_browser_step = browser_receipt_matches(action)
        task_receipt = (
            (sealed_terminal or sealed_checkpoint or sealed_hermes or sealed_hook
             or sealed_update or sealed_restart)
            and isinstance(approved_task_id, int)
            and not isinstance(approved_task_id, bool)
            and approved_task_id > 0
        )
        if (
            (task_receipt or sealed_provider or sealed_provider_egress or sealed_provider_credential
             or sealed_provider_selection or sealed_custom_endpoint or sealed_browser_step)
            and pdec.outcome == ASK
            and tier == int(RiskTier.IRREVERSIBLE_OR_MONEY)
            and callable(approval_check)
        ):
            # A missing/broken mode hook or receipt checker fails closed. The
            # callback receives the actual Action, not an untrusted ID alone.
            with contextlib.suppress(Exception):
                mode = policy.effective_mode(action.agent)
                known_update_mode = True
                if sealed_update or sealed_restart:
                    from ..autonomy.mode import is_unset, normalize_mode

                    overrides = policy.agent_modes
                    override = overrides.get(action.agent) if isinstance(overrides, dict) else None
                    known_update_mode = (normalize_mode(policy.mode)[1]
                                         and (is_unset(override) or normalize_mode(override)[1]))
                # A hook's receipt is the owner's standing approval of that exact hook,
                # so it holds in "ask" too; "off" (everything waits) still refuses it.
                if known_update_mode and (mode == "auto" or (sealed_hook and mode == "ask")):
                    trusted_receipt = approval_check(action) is True
        if trusted_receipt:
            seal_reason = ("sealed_terminal_approval" if sealed_terminal else
                           "sealed_checkpoint_approval" if sealed_checkpoint else
                           "sealed_provider_approval" if sealed_provider else
                           "sealed_provider_egress_approval" if sealed_provider_egress else
                           "sealed_provider_credential_approval" if sealed_provider_credential else
                           "sealed_provider_selection_approval" if sealed_provider_selection else
                           "sealed_custom_endpoint_approval" if sealed_custom_endpoint else
                           "sealed_browser_approval" if sealed_browser_step else
                           "sealed_hook_approval" if sealed_hook else
                           "sealed_update_approval" if sealed_update else
                           "sealed_restart_approval" if sealed_restart else
                           "sealed_hermes_approval")
            decision = Decision(Verdict.GRANT, reason=f"{seal_reason}; {pdec.reason}", tier=tier,
                                task_id=approved_task_id if task_receipt else None)
            if sealed_browser_step:
                from ..browser_kernel import browser_receipt_covers_outside_text
                with contextlib.suppress(Exception):
                    outside_approved = browser_receipt_covers_outside_text(action) is True
        else:
            card = preview_task({"kind": action.kind, "title": action.title,
                                 "payload": action.payload, "risk_tier": tier})
            decision = Decision(Verdict.QUEUE, reason=pdec.reason, tier=tier, card=card)

    # 3b) Taint (H23.6 / CDX-7) — an action carrying content from an untrusted source
    #     can't auto-execute; escalate a GRANT to approval (indirect-injection guard).
    #     Two signals: a tainted *payload* (marked by an upstream producer, e.g. osint),
    #     OR a declared untrusted *origin* (e.g. an external HTTP write → origin="external",
    #     an inbound channel, a web/rss/worldview feed). The default origin "generated"
    #     (an in-house action) is trusted, so normal actions are unaffected. Origin is the
    #     honest provenance signal: taint can't be propagated *through* an LLM (it launders
    #     content), so the kernel trusts the caller's declared origin rather than guessing.
    #     One receipt already is that approval: a browser step of a card which said that its turn
    #     had read outside text, and which a person accepted (``browser_receipt_covers_outside_text``).
    if decision.verdict is Verdict.GRANT and not outside_approved and (
            is_tainted(action.payload) or is_untrusted_source(action.origin)):
        why = "tainted payload" if is_tainted(action.payload) else f"untrusted origin '{action.origin}'"
        card = preview_task({"kind": action.kind, "title": action.title,
                             "payload": action.payload, "risk_tier": tier})
        decision = Decision(Verdict.QUEUE, reason=f"tainted-source escalation ({why}); {pdec.reason}",
                            tier=tier, card=card)

    # 3c) The door the turn came through (H676). What the policy alone granted to an outside
    #     caller waits for a person; then the owner's choice: what would wait is refused
    #     instead at a door set to ``deny``. A check that never files a card is left alone.
    if (decision.verdict is Verdict.GRANT and pdec.outcome in (ACT, NOTIFY)
            and turn_door is not None and not turn_door.own_work):
        card = preview_task({"kind": action.kind, "title": action.title,
                             "payload": action.payload, "risk_tier": tier})
        decision = Decision(Verdict.QUEUE, reason=f"{turn_door.reason}; {pdec.reason}", tier=tier, card=card)
    if decision.verdict is Verdict.QUEUE and not is_check_only():
        for found in (label_door, turn_door):
            chosen = with_policy(found, unattended_policy)
            if chosen is not None and chosen.disposition != _UNATTENDED_QUEUE:
                decision = Decision(Verdict.DENY, reason=chosen.reason, tier=tier)
                break

    # 4) Audit — always.
    if not _non_consuming:
        _emit_audit(audit, action, decision)
    return decision


def revalidate(action: Action, capability: Capability | None = None,
               budget: Budget | None = None, **bound) -> Decision:
    """Read the current kernel floors without recording an action or audit event.

    This is a physical-dispatch check for an already authorized action. It is
    deliberately fail-closed if any live primitive is unavailable.
    """
    try:
        decision = authorize(action, capability, budget, _non_consuming=True, **bound)
        if action.kind == "terminal.exec" and decision.verdict is Verdict.GRANT:
            task_id = action.payload.get("approved_task_id") if isinstance(action.payload, dict) else None
            if (type(task_id) is not int or task_id <= 0 or decision.task_id != task_id):
                return Decision(Verdict.DENY, reason="sealed terminal approval unavailable")
        return decision
    except Exception:
        return Decision(Verdict.DENY, reason="kernel revalidation unavailable")
