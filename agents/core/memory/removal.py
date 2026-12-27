"""Owner review and irreversible approval for tracking records and all that was made from them.

A tracking ID leads to its living memory record, to the kept situation of the same ID with its
timeline facts (``ambient.memory``), and, for a turn, to the copies search memory keeps of it: they
carry the mark at the end of the ID (``manager.TURN_MARK``). Nothing is matched by its wording. Copies
from before the mark existed cannot be matched; the review counts them. A service the owner left that
does not answer is named: it deletes its copies when it does.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import sqlite3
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


#: What an approval names, and the task's payload with it.
KEYS = ("id", "review", "ids", "tier_ids", "situation_ids", "fact_ids", "copy_ids", "unread_places")


def _card(payload):
    return {"tracking_ids": payload["ids"], "living_tier_ids": payload["tier_ids"],
            "situation_ids": payload["situation_ids"], "timeline_fact_ids": payload["fact_ids"],
            "search_copy_ids": payload["copy_ids"],
            "deleted_when_they_answer": payload["unread_places"],
            "scope": "Permanent removal. Chats and their summaries, saved facts, the memory graph and backups remain."}


def _tracked(orch, item_id, approval=None):
    from agents.core.ambient.runtime import situation_memory

    with situation_memory(orch) as situations:
        return orch.decay.reviewed_removal(item_id, _tiers(orch), approval, situations)


_TURN = re.compile(r"turn:(.+):[0-9]+:([0-9a-f]+)")


async def _plan(orch, item_id):
    """``(what a removal would take out, the part of the review the tracking store checks, turn marks)``."""
    plan = await asyncio.to_thread(_tracked, orch, item_id)
    if plan is None:
        return None
    turns = [found.groups() for row in plan["items"] if (found := _TURN.fullmatch(row["id"]))]
    marks = sorted({mark for _chat, mark in turns})
    copies, unread, unmarked = [], [], 0
    if marks and getattr(orch, "memory", None) is not None:
        copies, unread = await orch.memory.turn_copies(marks)
        copies.sort(key=lambda copy: (copy["id"], copy["store"]))
        # A turn from before the mark: how many copies of its chat could be its own.
        reached = {copy["metadata"]["turn_ref"] for copy in copies}
        for chat in sorted({chat for chat, mark in turns if mark not in reached}):
            kept = await orch.memory.session_embeddings(chat)
            if kept is None:
                raise OSError("the search store does not answer")
            unmarked += sum("turn_ref" not in row["metadata"] for row in kept)
    # Not where a copy is: one that waited here for its service can be there by the time of the approval.
    kept = sorted({json.dumps([copy["id"], copy["metadata"]], sort_keys=True) for copy in copies})
    tracking, plan["review"] = plan["review"], hashlib.sha256(
        json.dumps([plan["review"], kept, unread], sort_keys=True).encode()).hexdigest()
    plan["search_copies"] = [{"id": copy["id"], "store": copy["store"]} for copy in copies]
    plan["unread_places"] = unread
    plan["unmarked_copies"] = unmarked
    return plan, tracking, marks


def _payload(plan):
    return {"id": plan["id"], "review": plan["review"], "ids": [r["id"] for r in plan["items"]],
            "tier_ids": [r["id"] for r in plan["items"] if r["tier"] is not None],
            "situation_ids": [r["id"] for r in plan["situations"]],
            "fact_ids": [fact for r in plan["situations"] for fact in r["facts"]],
            # One copy can be in two places, under one ID.
            "copy_ids": list(dict.fromkeys(r["id"] for r in plan["search_copies"])),
            "unread_places": plan["unread_places"]}


def _denied(orch, payload) -> str:
    """Why the Action Kernel refuses this removal, or "" when it does not."""
    from agents.core.autonomy.queue import KernelRefused
    from agents.core.kernel import Action, Verdict, kernel_enabled
    from agents.core.kernel.binding import make_action_kernel

    if not kernel_enabled():
        return ""
    kernel = make_action_kernel(orch)
    if kernel is None:
        return str(KernelRefused("the kernel is not available"))
    action = Action(kind=KIND, agent="owner", title="Remove reviewed memory records",
                    payload={**payload, "risk_tier": irreversible.RISK_TIER, "reversible": False},
                    origin="manual")
    decision = kernel(action)
    return str(KernelRefused(getattr(decision, "reason", ""))) if decision.verdict is Verdict.DENY else ""


async def request(orch, item_id, review):
    found = await _plan(orch, item_id)
    if found is None:
        return 404, {"error": "not found"}
    plan = found[0]
    if review is None:
        return 200, plan
    if not secrets.compare_digest(review, plan["review"]):
        raise ReviewChanged
    return await asyncio.to_thread(_ask, orch, _payload(plan))


def _ask(orch, payload):
    if why := _denied(orch, payload):
        return 403, {"error": f"Memory removal denied: {why}"}
    card = _card(payload)
    for task in irreversible.pending(orch, KIND):
        if (all(task.payload.get(k) == v for k, v in payload.items())
                and task.payload.get("preview") == card):
            return 202, {"ok": True, "pending": str(task.id)}
    others = len(payload["situation_ids"]) + len(payload["fact_ids"]) + len(payload["copy_ids"])
    title = (f"Remove {len(payload['ids'])} tracking and {len(payload['tier_ids'])} living memory records"
             + (f" with {others} made from them" if others else ""))
    queued = irreversible.enqueue(orch, KIND, title=title, payload=payload, preview=card)
    if "pending" not in queued:
        return 503, {"error": queued.get("detail") or "Memory approval queue unavailable."}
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
    if not all(k in payload for k in KEYS) or payload.get("preview") != _card(payload):
        return {"status": "refused", "reason": "payload_changed"}
    approved = {k: payload[k] for k in KEYS}
    loop = asyncio.get_running_loop()

    def drop_cached_recall():
        invalidate = getattr(orch, "_recall_purged", None)
        if callable(invalidate):
            loop.call_soon_threadsafe(invalidate)

    if await asyncio.to_thread(lambda: held_here(task) or _denied(orch, approved)):
        return {"status": "refused", "reason": "removal_not_allowed"}
    try:
        found = await _plan(orch, payload["id"])
        if found is None:
            return {"status": "refused", "reason": "record_missing"}
        plan, tracking, marks = found
        if _payload(plan) != approved:
            return {"status": "refused", "reason": "review_changed"}
        later = []
        if marks and getattr(orch, "memory", None) is not None:
            # First: while the tracking ID is there, what is left can be reviewed and removed again.
            later = await orch.memory.forget_turns(marks, plan["unread_places"])
    except ReviewChanged:
        return {"status": "refused", "reason": "review_changed"}
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, sqlite3.Error):
        return {"status": "failed", "reason": "search_memory_not_cleared_review_again"}
    finally:
        drop_cached_recall()

    def apply():
        try:
            result = _tracked(orch, payload["id"], {**approved, "review": tracking})
        except ReviewChanged:
            return {"status": "refused", "reason": "review_changed"}
        except (OSError, ValueError, TypeError, KeyError):
            return {"status": "failed", "reason": "reload_and_review_remaining_records"}
        finally:
            # Even a cancelled executor can finish writing in this thread.
            drop_cached_recall()
        if result is None:
            return {"status": "refused", "reason": "record_missing"}
        result["removed_copies"], result["deleted_later"] = approved["copy_ids"], later
        return {"status": "ok", **result, "audited": _audit(orch, task, result)}

    return await asyncio.to_thread(apply)
