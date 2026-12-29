"""hub_restart_request.py — the owner's restart from the HUD, through the control gate (H160).

``POST /api/admin/ops/restart`` is an owner's confirmed request. It still crosses the gate a
privileged host action crosses, as ``host.control`` with the action ``hub.restart``:

1. the stops (``hub_update.restart_halt``, H084), then the host-control contract;
2. the Action Kernel, bound to this hub's kill switch, approval policy and audit trail. A
   restart is classed reversible, so in the approval mode *auto* the kernel grants it;
3. where the owner's approval mode asks first (*ask* or *off*), the kernel answers QUEUE and
   the restart becomes an approval card (:func:`request`). A person's accept of the unchanged
   card restarts the hub once (:func:`apply_approved`); a DENY refuses with or without a card.

The verdict is asked for whether or not ``JARVIS_ACTION_KERNEL`` is on: that switch decides
if the kernel mediates what Nerva does by itself, and this gate stands in front of an action
that ends every conversation in progress. Only a hub that has no approval policy yet (it is
still starting, or its autonomy did not load) has no kernel to ask: with the switch off the
owner's confirmation and the stops decide there, with it on the restart is refused.

The gate is read again right before the hub is told to stop, without spending a second
decision (``kernel.revalidate``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from agents.core import hub_update, hub_update_apply

logger = logging.getLogger("jarvis.hub_restart_request")

KIND = "host.control"
ACTION = "hub.restart"
TITLE = "Restart Nerva"
PAYLOAD = {"action": ACTION, "target": "hub", "operation": ACTION}
PREVIEW = {"action": "restart Nerva, asked for in the HUD",
           "effect": "stops serving once requests in progress finish, then starts again with the same code; "
                     "a chat turn still running is interrupted",
           "undo": "none needed: conversations, settings and queued work are kept"}
#: Why a restart was not done; everything else a refusal says comes from the stops.
APPROVAL_REQUIRED = "approval_required"
KERNEL_DENIED = "kernel_denied"
KERNEL_UNAVAILABLE = "kernel_unavailable"


class Gate:
    """The control gate of one restart: None to let it go on, else why not.

    ``detail`` holds the kernel's own reason and ``note`` the line the action log starts with.
    *approved* is set only by :func:`apply_approved`: a person accepted the card, which is
    what a QUEUE verdict asks for. It never answers a DENY.
    """

    def __init__(self, orch: Any, *, approved: bool = False) -> None:
        self._orch = orch
        self._approved = approved
        self.detail = ""
        self.note = ""

    def __call__(self, *, final: bool = False) -> str | None:
        try:
            return self._decide(final)
        except Exception:  # noqa: BLE001 — a gate that cannot answer refuses
            logger.warning("the control gate of a restart did not answer", exc_info=True)
            self.detail = "the gate could not be read"
            return KERNEL_UNAVAILABLE

    def _decide(self, final: bool) -> str | None:
        from agents.core.automation_contracts import contract_denial
        from agents.core.autonomy.remediation import HOST_CONTROL_CONTRACT
        from agents.core.kernel import Action, Verdict, kernel_enabled
        from agents.core.kernel.binding import make_action_kernel

        blocked = contract_denial(HOST_CONTROL_CONTRACT.evaluate(
            {"kind": KIND, "action": ACTION, "agent": "owner", "target": "hub"}))
        if blocked:
            self.detail = str(blocked)
            return KERNEL_DENIED
        kernel = make_action_kernel(self._orch) if self._orch is not None else None
        if kernel is None:
            if kernel_enabled():
                self.detail = "this hub has no approval policy loaded"
                return KERNEL_UNAVAILABLE
            self.note = "allowed: confirmed by the owner (no approval policy is loaded to ask)"
            return None
        action = Action(kind=KIND, agent="owner", title=TITLE, scope=hub_update.RESTART_HALT_SCOPE,
                        payload={**PAYLOAD, "risk_tier": 1, "reversible": True}, origin="manual")
        decision = (kernel.revalidate if final else kernel)(action)
        self.detail = str(decision.reason or "")
        if decision.verdict is Verdict.GRANT:
            self.note = f"allowed by the control gate: {self.detail}"
            return None
        if decision.verdict is Verdict.QUEUE:
            if self._approved:
                self.note = "allowed: the owner accepted the approval card"
                return None
            return APPROVAL_REQUIRED
        return KERNEL_DENIED


def request(orch: Any) -> dict:
    """The owner's confirmed request: ``{"action": record}``, ``{"pending": card id}`` or
    ``{"refused": reason, "detail": the gate's own words}``. Blocking (files, the queue)."""
    from agents.core.autonomy import irreversible

    gate = Gate(orch)
    record, refused = hub_update.restart(kill_switch=getattr(orch, "kill_switch", None), gate=gate)
    if record is not None:
        return {"action": record}
    if refused != APPROVAL_REQUIRED:
        return {"refused": refused, "detail": gate.detail}
    with hub_update_apply._STATE_LOCK:   # two clicks are one card
        for task in irreversible.pending(orch, KIND):
            if (getattr(task, "payload", None) or {}).get("operation") == ACTION:
                return {"pending": int(task.id), "detail": gate.detail}
        queued = irreversible.enqueue(orch, KIND, title=TITLE, payload=dict(PAYLOAD), preview=dict(PREVIEW))
        if "pending" not in queued:
            return {"refused": str(queued.get("refused") or "approval_queue_unavailable"),
                    "detail": "; ".join(filter(None, (gate.detail, queued.get("detail"))))}
        hub_update_apply._remember_card(KIND, queued["pending"], dict(PAYLOAD))
    return {"pending": queued["pending"], "detail": gate.detail}


async def apply_approved(task: Any, orch: Any) -> dict:
    """A person accepted the restart card: restart once, unless the gate says no by now."""
    refused = hub_update_apply._decision_ok(task)
    if refused:
        return {"status": "refused", "reason": refused}
    if hub_update_apply.held_here(task):
        return {"status": "refused", "reason": "hub_applies_restart"}
    payload, why = await asyncio.to_thread(hub_update_apply._take_card, KIND, task, tuple(PAYLOAD))
    if payload is None:
        return {"status": "refused", "reason": why}
    gate = Gate(orch, approved=True)
    record, refused = await asyncio.to_thread(
        lambda: hub_update.restart("owner restart approved in the HUD",
                                   kill_switch=getattr(orch, "kill_switch", None), gate=gate))
    if record is None:
        return {"status": "refused", "reason": refused, "detail": gate.detail}
    return {"status": "ok", "kind": KIND, "action": ACTION, "action_id": record["id"], "restart": "requested"}


def held_here(task: Any = None) -> str | None:
    """Only the hub can restart itself; another process leaves the card for it."""
    return "hub_applies_restart" if hub_update_apply.held_here(task) else None


__all__ = ["ACTION", "APPROVAL_REQUIRED", "Gate", "KERNEL_DENIED", "KERNEL_UNAVAILABLE", "KIND", "apply_approved",
           "held_here", "request"]
