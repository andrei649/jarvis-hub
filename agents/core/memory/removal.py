"""Owner review and irreversible approval for linked tracking and tier records."""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time

from agents.core.autonomy import irreversible
from agents.core.memory.decay import ReviewChanged

KIND = "memory.forget"
logger = logging.getLogger(__name__)


def held_here(task):
    from agents.core.install_identity import hub_lock_held_elsewhere

    return "hub_applies_memory_removal" if hub_lock_held_elsewhere() else None


def _tiers(orch):
    cog = getattr(orch, "cognition", None)
    # A switched-off memory module can still hold records.
    return getattr(cog.module("memory"), "tiers", None) if cog is not None else None


def _card(payload):
    return {"tracking_ids": payload["ids"], "living_tier_ids": payload["tier_ids"],
            "scope": "Permanent removal. Chats, saved facts, other stores and backups remain."}


def _denied(orch, payload):
    from agents.core.kernel import Action, Verdict, kernel_enabled
    from agents.core.kernel.binding import make_action_kernel

    if not kernel_enabled():
        return False
    kernel = make_action_kernel(orch)
    if kernel is None:
        return True
    action = Action(kind=KIND, agent="owner", title="Remove reviewed memory records",
                    payload={**payload, "risk_tier": irreversible.RISK_TIER, "reversible": False},
                    origin="manual")
    return kernel(action).verdict is Verdict.DENY


def request(orch, item_id, review):
    plan = orch.decay.reviewed_removal(item_id, _tiers(orch))
    if plan is None:
        return 404, {"error": "not found"}
    if review is None:
        return 200, plan
    if not secrets.compare_digest(review, plan["review"]):
        raise ReviewChanged
    payload = {"id": item_id, "review": review, "ids": [r["id"] for r in plan["items"]],
               "tier_ids": [r["id"] for r in plan["items"] if r["tier"] is not None]}
    if _denied(orch, payload):
        return 403, {"error": "Memory removal denied."}
    card = _card(payload)
    for task in irreversible.pending(orch, KIND):
        if (all(task.payload.get(k) == v for k, v in payload.items())
                and task.payload.get("preview") == card):
            return 202, {"ok": True, "pending": str(task.id)}
    title = f"Remove {len(payload['ids'])} tracking and {len(payload['tier_ids'])} living memory records"
    queued = irreversible.enqueue(orch, KIND, title=title, payload=payload, preview=card)
    if "pending" not in queued:
        return 503, {"error": "Memory approval queue unavailable."}
    return 202, {"ok": True, "pending": str(queued["pending"])}


def _audit(orch, task, result):
    from agents.core.security.types import SecurityEvent, SecurityEventType

    try:
        orch.audit.log(SecurityEvent(
            event_type=SecurityEventType.AUDIT_LOG, timestamp=time.time(), action_taken=KIND,
            content_preview=json.dumps({"task_id": task.id, "tracking_count": len(result["removed"]),
                                        "tier_count": len(result["removed_tiers"]), **result}),
        ))
    except Exception:
        # The task result still carries the exact IDs. Never retry a completed removal.
        logger.warning("Memory removal completed without a separate audit receipt")
        return False
    return True


async def apply_approved(task, orch):
    """Called only by the irreversible executor after its human decision check."""
    if task.decision not in ("accept", "approve") or task.risk_tier != irreversible.RISK_TIER:
        return {"status": "refused", "reason": "unchanged_human_approval_required"}
    payload = task.payload
    if (not all(k in payload for k in ("id", "review", "ids", "tier_ids"))
            or payload.get("preview") != _card(payload)):
        return {"status": "refused", "reason": "payload_changed"}
    loop = asyncio.get_running_loop()

    def apply():
        if held_here(task) or _denied(orch, {k: payload[k] for k in ("id", "review", "ids", "tier_ids")}):
            return {"status": "refused", "reason": "removal_not_allowed"}
        try:
            result = orch.decay.reviewed_removal(payload["id"], _tiers(orch), payload)
        except ReviewChanged:
            return {"status": "refused", "reason": "review_changed"}
        except (OSError, ValueError, TypeError, KeyError):
            return {"status": "failed", "reason": "reload_and_review_remaining_records"}
        finally:
            # Even a cancelled executor can finish writing in this thread.
            invalidate = getattr(orch, "_recall_purged", None)
            if callable(invalidate):
                loop.call_soon_threadsafe(invalidate)
        if result is None:
            return {"status": "refused", "reason": "record_missing"}
        return {"status": "ok", **result, "audited": _audit(orch, task, result)}

    return await asyncio.to_thread(apply)
