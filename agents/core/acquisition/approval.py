"""H353 — the owner's decision on a capability Nerva generated for itself, and the install it starts.

The acquisition loop ends in a proposal: generated source that passed its tests, its contract
and a mutation of it in the sealed sandbox, and waits in quarantine. This module is the part
that was missing after it:

* :func:`request_card` puts the proposal in the decision inbox as a ``skill.install`` card at
  the irreversible tier (:mod:`agents.core.autonomy.irreversible`). The card names the exact
  package, receipt, source and test hashes. The source itself is not on it: it was written for
  a request that never left this machine, and a card can be opened in a chat.
* :func:`proposals` and :func:`proposal` are what the Acquisition page of the console reads:
  the waiting and past proposals, and one with its source and tests whole.
* :func:`decide` answers from that page. It answers the same card, so there is one decision
  however it was given, and runs the approved install at once.
* :func:`apply_approved` is what an accepted card runs, wherever it was accepted: every hash
  on the card is compared with the proposal, the permanent owner decision is recorded on it,
  and the existing install checks the receipt again, signs, stores and registers the package.

A declined card is recorded on its proposal by :func:`settle`, which every read here starts
with, so a card refused in the inbox, in a chat or as one of a group ends the same way: the
package can never be installed and its gap can be driven again. A card that expired decided
nothing: the proposal still waits, and the page can answer it.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

from agents.core.autonomy.irreversible import MACHINE_DECIDERS

from .generator import OWNER_SUBMITTED_ROUTE
from .promotion import PromotionError
from .quarantine import QuarantineError

logger = logging.getLogger("jarvis.acquisition.approval")

APPROVAL_KIND = "skill.install"
#: Card states that wait for a person, and the ones an accepted card passes through.
_WAITING = frozenset({"proposed", "blocked", "deferred"})
_MOVING = frozenset({"approved", "running"})
_APPROVALS = frozenset({"accept", "approve"})
#: What a card binds. Each is compared with the proposal before anything is decided.
_BOUND = ("proposal_id", "name", "version", "package_hash", "receipt_hash", "source_sha256", "test_sha256")
#: How many cards of this kind one read looks at, newest first.
_CARDS_MAX = 1000


class DecisionRefused(Exception):
    """An answer that was not applied. ``reason`` is stable; ``needs`` names what is missing, and
    ``detail`` is a sentence for the owner."""

    def __init__(self, reason: str, *, needs: tuple[str, ...] = (), status_code: int = 409, detail: str = ""):
        super().__init__(reason)
        self.detail = detail
        self.reason = reason
        self.needs = needs
        self.status_code = status_code


def held_here(task: Any = None) -> str | None:
    """Only the hub offers an installed capability to its agents: another process that works
    the same queue leaves the card for it."""
    from agents.core.install_identity import hub_lock_held_elsewhere

    return "hub_installs_capabilities" if hub_lock_held_elsewhere() else None


def _queue(orch: Any) -> Any:
    return getattr(getattr(orch, "autonomy", None), "queue", None)


def _cards(orch: Any) -> dict[str, Any] | None:
    """The newest card of each proposal, or None when the queue cannot say."""
    lister = getattr(_queue(orch), "list", None)
    if not callable(lister):
        return None
    try:
        found = lister(kind=APPROVAL_KIND, limit=_CARDS_MAX)
    except Exception:  # noqa: BLE001 — cannot tell: nothing is settled on its account
        logger.warning("the approval queue could not list the install cards", exc_info=True)
        return None
    cards: dict[str, Any] = {}
    for task in sorted(found, key=lambda row: row.id, reverse=True):
        payload = task.payload if isinstance(task.payload, dict) else {}
        cards.setdefault(str(payload.get("proposal_id") or ""), task)
    return cards


def _package(broker: Any, proposal: Any) -> Any:
    """The quarantined package of *proposal*, or None when it is gone or fails its own check."""
    from .quarantine import QuarantinePackageRejected

    try:
        record = broker.quarantine.get_record(proposal.artifact_id)
    except QuarantinePackageRejected:
        return None
    return record.package if record is not None else None


def _generated(broker: Any, proposal: Any) -> bool:
    """Whether this is a capability Nerva generated. An extension the owner submitted shares
    the store but has its own card (``extensions.install``) and is never decided here."""
    package = _package(broker, proposal)
    if package is not None:
        return package.model_route != OWNER_SUBMITTED_ROUTE
    return broker.requests.get(proposal.request_id) is not None


def _installed_hash(broker: Any, name: str) -> str:
    current = broker.packages.get(name)
    return current.package_hash if current is not None else ""


def _bound(proposal: Any, package: Any) -> dict:
    return {"proposal_id": proposal.proposal_id, "name": proposal.name, "version": proposal.version,
            "package_hash": proposal.package_hash, "receipt_hash": proposal.receipt_hash,
            "source_sha256": package.source_hash, "test_sha256": package.test_hash}


def request_card(orch: Any, broker: Any, proposal: Any) -> dict:
    """The waiting card of *proposal*, asked for when there is none: ``{"pending": task id}``
    or ``{"refused": reason}``. Without an ``await``, so two callers never make two cards."""
    from agents.core.autonomy import irreversible

    card = (_cards(orch) or {}).get(proposal.proposal_id)
    if card is not None and card.status in _WAITING | _MOVING:
        return {"pending": card.id}
    try:
        package = _package(broker, proposal)
    except QuarantineError:
        return {"refused": "promotion_store_unavailable"}
    if package is None:
        return {"refused": "package_unavailable"}
    replaces = _installed_hash(broker, proposal.name)
    request = broker.requests.get(proposal.request_id)
    preview = {
        "capability": f"{proposal.name} {proposal.version}",
        "asked by": f"{request.agent_id} ({request.reason})" if request is not None else "a capability gap",
        "source": (f"main.py sha256 {package.source_hash} ({len(package.code.encode('utf-8'))} bytes), "
                   "written by the local model; read it on the Acquisition page of the console"),
        "checked": "passed its tests, its contract and a mutation of it in the sealed sandbox",
        "replaces": f"the installed package {replaces[:12]}" if replaces else "nothing",
        "effect": ("signs and stores exactly this code and offers it to the agents as a tool that only "
                   "runs in the sandbox, without network, until you revoke it"),
    }
    return irreversible.enqueue(
        orch, APPROVAL_KIND, title=f"Install generated capability {proposal.name} {proposal.version}",
        payload={**_bound(proposal, package), "replaces_package_hash": replaces}, preview=preview)


async def settle(orch: Any, runtime: Any) -> Any:
    """The promotion broker with every past answer recorded, or None when acquisition is off
    or not composed: a half-done install finished or taken back, a declined card's proposal
    rejected, and a waiting proposal whose package is gone from quarantine closed."""
    broker = await runtime.settled_promotion()
    if broker is None:
        return None
    waiting = [row for row in broker.proposals.list()
               if row.status in {"pending", "approved"} and _generated(broker, row)]
    cards = (_cards(orch) or {}) if waiting else {}
    for row in waiting:
        card = cards.get(row.proposal_id)
        declined = card is not None and card.status == "rejected"
        by_owner = declined and str(card.decided_by or "").strip().lower() not in MACHINE_DECIDERS
        if by_owner and row.status == "pending":
            broker.decide(row.proposal_id, approved=False, actor="owner", permanent=True)
        elif declined or _package(broker, row) is None:
            broker.abandon(row.proposal_id)
    return broker


def _view(broker: Any, proposal: Any, card: Any) -> dict:
    request = broker.requests.get(proposal.request_id)
    result = card.result if card is not None and isinstance(card.result, dict) else {}
    moving = card is not None and card.status in _MOVING
    # Approved with no install running: it was interrupted, or refused for a reason that may
    # have passed. The owner can answer it again.
    status = proposal.status
    if moving:
        status = "installing" if card.status == "running" else "approved"
    elif status == "approved":
        status = "interrupted"
    can_decide = not moving and proposal.status in {"pending", "approved"}
    return {
        "proposal_id": proposal.proposal_id,
        "name": proposal.name,
        "version": proposal.version,
        "status": status,
        "package_hash": proposal.package_hash,
        "created_at": proposal.created_at,
        "decided_at": proposal.decided_at,
        "request": ({"request_id": request.request_id, "agent_id": request.agent_id, "reason": request.reason,
                     "occurrences": request.occurrences} if request is not None else None),
        "replaces": (_installed_hash(broker, proposal.name)[:12] or None) if can_decide else None,
        "can_decide": can_decide,
        "card": ({"task_id": card.id, "status": card.status,
                  "reason": str(result.get("reason") or "") or None} if card is not None else None),
    }


async def proposals(orch: Any, runtime: Any, *, limit: int) -> list[dict] | None:
    """Newest first, the ones waiting for an answer before the rest; None when acquisition is
    off or not composed. Never the goal a capability was generated for."""
    broker = await settle(orch, runtime)
    if broker is None:
        return None
    cards = _cards(orch) or {}
    rows = [_view(broker, row, cards.get(row.proposal_id))
            for row in broker.proposals.list() if _generated(broker, row)]
    return sorted(rows, key=lambda row: not row["can_decide"])[:limit]


async def _find(orch: Any, runtime: Any, proposal_id: str) -> tuple[Any, Any]:
    broker = await settle(orch, runtime)
    if broker is None:
        raise DecisionRefused("acquisition_unavailable")
    found = broker.proposals.get(proposal_id)
    if found is None or not _generated(broker, found):
        raise DecisionRefused("proposal_not_found", status_code=404)
    return broker, found


async def proposal(orch: Any, runtime: Any, proposal_id: str) -> dict:
    """One proposal with its source and tests whole, as they would be installed."""
    from agents.core.skills import package_scan

    from .promotion import _scored_files

    broker, found = await _find(orch, runtime, proposal_id)
    package = _package(broker, found)
    if package is None:
        raise DecisionRefused("package_unavailable")
    scan = await asyncio.to_thread(package_scan.attested_scan, _scored_files(package),
                                   store=getattr(broker.marketplace, "scans", None))
    summary = scan.summary()
    return {
        **_view(broker, found, (_cards(orch) or {}).get(proposal_id)),
        "entrypoint": package.entrypoint,
        "source": package.code,
        "source_sha256": package.source_hash,
        "tests": package.test_code,
        "test_sha256": package.test_hash,
        "scan": {key: summary[key] for key in ("verdict", "counts", "rules")},
        "signing_key": runtime.signing_key_ready(),
    }


async def decide(orch: Any, runtime: Any, proposal_id: str, *, approve: bool, package_hash: str,
                 reason: str | None = None) -> dict:
    """The owner's answer from the console, quoting the package it was read as.

    An approval is given to the proposal's own card and that one task is run, so the answer
    here already says ``installed`` or why not. With the hub halted, it stays approved and
    installs when the hub runs again."""
    from agents.core.autonomy.queue import TaskQueueError, decision_refusal

    broker, found = await _find(orch, runtime, proposal_id)
    if found.package_hash != package_hash:
        raise DecisionRefused("proposal_changed")
    card = (_cards(orch) or {}).get(proposal_id)
    if found.status not in {"pending", "approved"}:
        raise DecisionRefused(f"already_{found.status}")
    if card is not None and card.status in _MOVING:
        raise DecisionRefused("install_in_progress")
    worker = getattr(orch, "autonomy", None)
    if not approve:
        if card is not None and card.status in _WAITING:
            try:
                await worker.apply_decision(card.id, "reject", decided_by="admin", reason=reason)
            except TaskQueueError:
                raise DecisionRefused("decision_conflict") from None
        if found.status == "approved":
            broker.abandon(proposal_id)
        else:
            broker.decide(proposal_id, approved=False, actor="owner", permanent=True)
        return {"status": "rejected", "proposal_id": proposal_id, "name": found.name}
    if lost := runtime.signing_key_lost():
        raise DecisionRefused("signing_store_unavailable", needs=(lost,))
    if not runtime.signing_key_ready():
        raise DecisionRefused("managed_signing_key_required", needs=("a signing key: create it on this page",))
    asked = request_card(orch, broker, found)
    if "pending" not in asked:
        raise DecisionRefused(str(asked.get("refused") or "approval_queue_unavailable"),
                              detail=str(asked.get("detail") or ""))
    task_id = asked["pending"]
    try:
        await worker.apply_decision(task_id, "accept", decided_by="admin", reason=reason)
    except TaskQueueError as exc:
        told = decision_refusal(exc)
        if told is not None:
            raise DecisionRefused(told["reason"], detail=told["detail"]) from None
        raise DecisionRefused("decision_conflict") from None
    await worker.tick(limit=1, task_id=task_id)
    task = _queue(orch).get(task_id)
    result = task.result if task is not None and isinstance(task.result, dict) else {}
    answer = {"proposal_id": proposal_id, "name": found.name, "task_id": task_id}
    if task is not None and task.status in _MOVING:
        return {"status": "approved", **answer}
    if result.get("status") == "installed":
        return {"status": "installed", **answer}
    raise DecisionRefused(str(result.get("reason") or "install_failed"))


async def apply_approved(task: Any, orch: Any) -> dict:
    """A person accepted the card (``irreversible.execute`` checked who): record the permanent
    owner decision on exactly that proposal and run the signed install."""
    if str(getattr(task, "decision", "") or "").strip().lower() not in _APPROVALS:
        return {"status": "refused", "reason": "edit_not_supported"}
    payload = dict(task.payload)
    proposal_id = payload.get("proposal_id")
    runtime = getattr(orch, "acquisition", None)
    try:
        broker = await runtime.settled_promotion() if runtime is not None else None
        if broker is None:
            return {"status": "refused", "reason": "acquisition_unavailable"}
        found = broker.proposals.get(proposal_id) if isinstance(proposal_id, str) else None
        if found is None or not _generated(broker, found):
            return {"status": "refused", "reason": "proposal_not_found"}
        package = _package(broker, found)
        if package is None:
            broker.abandon(proposal_id)
            return {"status": "refused", "reason": "package_unavailable"}
        bound = _bound(found, package)
        if any(payload.get(key) != bound[key] for key in _BOUND):
            return {"status": "refused", "reason": "payload_changed"}
        installed = _installed_hash(broker, found.name)
        if found.status == "installed" and installed == found.package_hash:
            return {"status": "installed", "name": found.name, "package_hash": found.package_hash}
        if found.status not in {"pending", "approved"}:
            return {"status": "refused", "reason": f"already_{found.status}"}
        if installed != payload.get("replaces_package_hash"):
            # Another install of this name landed since the card was written: what it says it
            # replaces is no longer so. The proposal still waits; a new card can be asked for.
            return {"status": "refused", "reason": "installed_package_moved"}
        if runtime.signing_key_lost():
            return {"status": "refused", "reason": "signing_store_unavailable"}
        if not runtime.signing_key_ready():
            return {"status": "refused", "reason": "managed_signing_key_required"}
        broker.decide(proposal_id, approved=True, actor="owner", permanent=True)
    except (PromotionError, QuarantineError):
        logger.warning("an approved capability could not be read; nothing was installed", exc_info=True)
        return {"status": "failed", "reason": "promotion_store_unavailable"}
    result = await runtime.execute_install_task(SimpleNamespace(payload={"proposal_id": proposal_id}))
    reason = result.get("reason")
    if reason == "install_failed":
        await runtime.recover_failed_install()
        if broker.proposals.get(proposal_id).status == "installed":
            return {"status": "installed", "name": found.name, "package_hash": found.package_hash}
    if reason in {"install_failed", "promotion_refused"}:
        broker.abandon(proposal_id)
    return result


__all__ = ["APPROVAL_KIND", "DecisionRefused", "apply_approved", "decide", "held_here", "proposal",
           "proposals", "request_card", "settle"]
