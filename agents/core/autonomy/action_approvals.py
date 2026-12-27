"""
action_approvals.py — H10.18 Action-Level Approval (sub-task granularity).

A live queue of pending **tool-call** approvals: an agent can register an action
before executing it, then `await_decision` until a human approves or rejects it
from the HUD — finer-grained than the task-level decision inbox (H6.2). Each item
carries a dry-run preview (H12.5) so the reviewer sees what the call would do.

H277: an optional approval judge (``approval_judge.ApprovalJudge``, attached by the
orchestrator; off unless ``JARVIS_ROLE_APPROVAL_JUDGE_MODEL`` is set) scores a queued item
*after* ``request`` returned — the card is shown at once and annotated with
``item["judge"]`` when the judge answers. The annotation is advisory: ``decide``,
``await_decision`` and every gate ignore it, a failed or late judgement leaves the item
(and the file) exactly as it was, and the first answer is the only one. With an intent log
attached, each judgement and each decision is one signed audit row that names the judge.
At most :data:`JUDGE_MAX_CONCURRENT` judge calls run at once and at most
:data:`JUDGE_MAX_PENDING` are in flight or waiting; past that an item is not judged (no
annotation; ``judge_status_public()["skipped_busy"]`` counts it). An action queued with a
taint mark (on itself, its metadata, a nested argument, or an untrusted turn origin) is
stored with ``tainted: True`` only when a judge is configured; a non-local judge never sees it.

H487 — the answer is durable and has one shape (``item["response"]``: answer, by, principal,
surface, reason, at; read through ``approval_contract``). Silence is an answer too, and it is
never a yes: a card carries ``expires_at`` when its producer waits or the owner set a limit,
and it expires when that passes. A card whose producer was waiting in a hub process that has
since stopped expires at once — nobody is left to act on the answer. A card asked for by an
owner's chat turn remembers that conversation privately, so the owner's reason reaches it on
its next turn (:meth:`ActionApprovalQueue.chat_outcome_snapshot`).
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

from ..first_action import note_decision
from ..iteration_budget import active_budget
from ..native_human_wait import wait_is_credited, waiting_for_person
from ..persistence import JsonStore
from .advisory_judgements import (
    JUDGE_MAX_CONCURRENT as JUDGE_MAX_CONCURRENT,
)
from .advisory_judgements import (
    JUDGE_MAX_PENDING as JUDGE_MAX_PENDING,
)
from .advisory_judgements import (
    AdvisoryJudgements,
)
from .approval_grouping import OwnerRegistrationContext, member_snapshot, registration_fingerprint
from .decision_reasons import normalize_reason, responder_fields

logger = logging.getLogger("jarvis.autonomy.action_approvals")

#: ``decided_by`` labels the hub itself uses to take a card back; a no from one of these is
#: a withdrawal, not the owner's refusal.
WITHDRAWN_BY = frozenset({"system", "superseded", "unbound", "expired"})
#: Cards that hold a proposal for review, not an action waiting to run: the owner's time
#: limit on requests does not apply to them.
REVIEW_TOOLS = ("skill.", "memory.")
#: Private bookkeeping, never in a public item.
_PRIVATE = ("_grouping", "_asker", "_waiter")


def _response(answer: str, by: str, *, reason: str | None = None, why: str | None = None,
              attribute: bool = True) -> dict:
    """The one durable shape of an answer to a tool card."""
    return {"id": uuid.uuid4().hex, "answer": answer, "by": by, "reason": reason,
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            **({"why": why} if why else {}), **(responder_fields() if attribute else {})}


class ActionApprovalQueue(AdvisoryJudgements, JsonStore):
    """Pending tool-call approvals. Persists items when given a *path* (A7);
    in-memory (path=None) otherwise. asyncio.Events are runtime-only and are
    re-created lazily for items reloaded from disk."""

    _items: dict[str, dict]
    _events: dict[str, asyncio.Event]

    def __init__(self, path: "str | Path | None" = None) -> None:
        self._init_judgements()
        self._judge_import_warned = False
        #: Names this process's queue: a card another process was waiting on has no asker left.
        self._waiter_id = uuid.uuid4().hex
        #: Seconds an unanswered card may wait when its producer names no limit (or None).
        self.default_expiry: Callable[[], float | None] | None = None
        #: H676: ``(agent, tool)``, raises when the turn came through a door the owner set to refuse.
        self.door_check: Callable[[str, str], None] | None = None
        #: Told about each stored card so it can be delivered; never decides anything.
        self.on_request: Callable[[dict], None] | None = None
        #: Told once, with the asking conversation, when a card its model asked for is refused.
        self.on_chat_denial: Callable[[str, str, str], None] | None = None
        super().__init__(path)

    def _serialize(self):
        return self._items

    def _deserialize(self, raw) -> None:
        self._items = raw if isinstance(raw, dict) else {}
        self._events = {}                 # events are not persisted
        self._registration_namespace = next((
            metadata['namespace'] for item in self._items.values()
            if isinstance(item, dict)
            and (metadata := self._group_metadata(item)) is not None
        ), uuid.uuid4().hex)

    # ── request ──────────────────────────────────────────────────────────────

    def _default_expiry_seconds(self) -> float | None:
        if not callable(self.default_expiry):
            return None
        try:
            seconds = self.default_expiry()
        except Exception:  # noqa: BLE001 — without a limit the card waits; it never runs unanswered
            logger.warning("the approval time limit could not be read; the card has none", exc_info=True)
            return None
        return float(seconds) if type(seconds) in (int, float) and seconds > 0 else None

    def request(self, action: dict, *, grouping_context: OwnerRegistrationContext | None = None) -> dict:
        """Register a pending tool-call approval and return the queue item. At a door the owner
        set to refuse (H676) it raises ``UnattendedRefused`` and stores nothing; a proposal for
        review (:data:`REVIEW_TOOLS`) asks for no permission to run, so it still waits."""
        from ..approval_outcomes import current_approval_turn

        action = action or {}
        if callable(self.door_check) and not str(action.get("tool") or "").startswith(REVIEW_TOOLS):
            self.door_check(str(action.get("agent") or ""), str(action.get("tool") or ""))
        fingerprint = registration_fingerprint(action, grouping_context, self._registration_namespace)
        if fingerprint is not None:
            # Caller-owned argument dictionaries must not mutate grouped snapshots.
            action = copy.deepcopy(action)
        action_id = uuid.uuid4().hex[:12]
        tool = action.get("tool", "")
        args = action.get("args") or {}
        tainted = False
        try:
            if self._judge is not None and self._judge.status().configured:
                from .approval_judge import action_is_tainted

                tainted = action_is_tainted(action)
        except ImportError:
            if not self._judge_import_warned:
                self._judge_import_warned = True
                logger.warning("approval judge import unavailable; requests continue without it")
        except Exception:  # noqa: BLE001 — advisory setup never fails a request
            logger.debug("approval judge taint check unavailable", exc_info=True)
        try:
            from .dry_run import preview_task
            preview = preview_task({"kind": tool, "title": action.get("summary", tool),
                                    "payload": args, "risk_tier": action.get("risk_tier", 2)})
        except Exception:
            preview = {}
        item = {
            "id": action_id,
            "tool": tool,
            "args": args,
            "agent": action.get("agent", ""),
            "task_id": action.get("task_id"),
            "summary": action.get("summary") or preview.get("summary", tool),
            "preview": preview,
            "status": "pending",
            "decided_by": None,
            "created_at": time.time(),
            "decided_at": None,
        }
        if tainted:
            item["tainted"] = True      # H277 review F4: a non-local judge never sees it
        limit = None if str(item["tool"]).startswith(REVIEW_TOOLS) else self._default_expiry_seconds()
        if limit is not None:
            item["expires_at"] = item["created_at"] + limit
        turn = current_approval_turn()
        if turn is not None:
            item["_asker"] = {"session_id": turn.session_id, "session_instance": turn.session_instance,
                              "principal_key": turn.principal_key, "turn_id": turn.turn_id}
        with self._lock:
            backups = []
            if fingerprint is not None:
                siblings = [entry for entry in self._items.values()
                            if entry.get('status') == 'pending'
                            and (metadata := self._group_metadata(entry)) is not None
                            and metadata['namespace'] == self._registration_namespace
                            and metadata['fingerprint'] == fingerprint]
                backups = [(entry, copy.deepcopy(entry)) for entry in siblings]
                group_id = siblings[0]['_grouping']['id'] if siblings else uuid.uuid4().hex
                snapshot = uuid.uuid4().hex
                item['_grouping'] = {'id': group_id, 'snapshot': snapshot,
                                     'namespace': self._registration_namespace,
                                     'fingerprint': fingerprint, 'member_snapshot': member_snapshot(item)}
                for sibling in siblings:
                    sibling['_grouping']['snapshot'] = snapshot
            self._items[action_id] = item
            self._events[action_id] = asyncio.Event()
            self._save_changes_locked(backups, added=action_id)
        try:
            self._schedule_judge(item)
        except Exception:  # noqa: BLE001 — the judge is advisory: it never fails a request
            logger.debug("approval judge not scheduled for %s", action_id, exc_info=True)
        public = self._public_item(item)
        if callable(self.on_request):
            try:
                self.on_request(copy.deepcopy(public))
            except Exception:  # noqa: BLE001 — an undelivered card still waits in the inbox
                logger.warning("card %s was stored but could not be announced", action_id, exc_info=True)
        return public

    # ── silence ──────────────────────────────────────────────────────────────

    def _expiry_reason(self, item: dict, now: float) -> str | None:
        """Why a pending card can no longer be answered, or None while it can."""
        waiter = item.get("_waiter")
        if waiter is not None and waiter != self._waiter_id:
            return "asker_gone"
        if "expires_at" not in item:
            return None
        deadline = item["expires_at"]
        if type(deadline) not in (int, float) or not deadline > now:
            return "deadline"          # an unreadable limit is a passed one
        return None

    def _expire_locked(self, item: dict, why: str) -> None:
        backups = self._backup_group_locked(item)
        item["status"] = "expired"
        item["expired_at"] = time.time()
        item["response"] = _response("expired", "system", why=why, attribute=False)
        self._rotate_group_snapshot_locked(item)
        self._save_changes_locked(backups)
        if why == "deadline":
            self._count_chat_denial(item)

    def _count_chat_denial(self, item: dict) -> None:
        """H486: silence and a "no" both count. A question an MCP server asked is that
        server's, not a request of the model, so its answer does not."""
        asker = item.get("_asker")
        if (not callable(self.on_chat_denial) or not isinstance(asker, dict)
                or str(item.get("agent") or "").startswith("mcp:")):
            return
        try:
            self.on_chat_denial(asker.get("session_id"), asker.get("session_instance"), asker.get("principal_key"))
        except Exception:  # noqa: BLE001 — the answer itself is already stored
            logger.warning("a refused card was not counted", exc_info=True)

    def _expire_due_locked(self, only: str | None = None) -> list[str]:
        """Close every pending card whose time is up; the ids closed. A save that fails
        raises with that card still pending."""
        now, closed = time.time(), []
        for action_id, item in list(self._items.items()):
            if (only is not None and action_id != only) or not isinstance(item, dict) \
                    or item.get("status") != "pending":
                continue
            why = self._expiry_reason(item, now)
            if why is not None:
                self._expire_locked(item, why)
                closed.append(action_id)
        return closed

    def expire_due(self) -> list[str]:
        """Close the cards nobody answered in time (also done before every read, on any
        thread: a producer waiting on one wakes by its own timer, which reads the same state)."""
        with self._lock:
            try:
                closed = self._expire_due_locked()
            except Exception:  # noqa: BLE001 — a read still answers; a decision re-checks and raises
                logger.warning("unanswered cards could not be closed", exc_info=True)
                closed = []
        for action_id in closed:
            self._clear_judge_pending(action_id)
        return closed

    # ── decide ───────────────────────────────────────────────────────────────

    def decide(self, action_id: str, approved: bool, by: str = "user",
               reason: str | None = None) -> Optional[dict]:
        human_reason = normalize_reason(reason)
        changed = False
        with self._lock:
            item = self._items.get(action_id)
            if item is None:
                return None
            self._expire_due_locked(only=action_id)     # a late yes answers an expired card: no
            if item["status"] == "pending":
                backups = self._backup_group_locked(item)
                item["status"] = "approved" if approved else "rejected"
                item["decided_by"] = by
                item["decided_at"] = time.time()
                if human_reason is not None:
                    item["human_reason"] = human_reason
                withdrawn = not approved and by in WITHDRAWN_BY
                item["response"] = _response(
                    "approved" if approved else "withdrawn" if withdrawn else "rejected",
                    by, reason=human_reason, attribute=not withdrawn)
                self._rotate_group_snapshot_locked(item)
                self._save_changes_locked(backups)
                changed = True
                if not approved and not withdrawn:
                    self._count_chat_denial(item)
            event = self._events.get(action_id)
            decided = self._public_item(item)
        self._clear_judge_pending(action_id)
        if event is not None:
            event.set()
        if changed:
            self._audit_row(by, "action_approval.decided", "the owner's decision on a queued tool call",
                            action_id, {"tool": decided.get("tool", ""), "agent": decided.get("agent", ""),
                                        "approved": bool(approved), "by": by,
                                        "judge": (decided.get("judge") or {}).get("judge"),
                                        **({"human_reason": human_reason} if human_reason is not None else {})})
            if approved:   # a yes to a tool call is an accepted action like a yes to a queued task
                note_decision(SimpleNamespace(id=item["id"], kind=f"tool:{decided.get('tool', '')}",
                                              decided_by=by, decision="accept"))
        return decided

    async def await_decision(self, action_id: str, timeout: Optional[float] = None) -> str:
        """Block until the action is decided; return its final status ('approved'/
        'rejected'), or persist terminal 'expired' when its wait deadline wins.

        H416: a caller that waits inside a tool call waits no longer than that call may take, so
        the card is closed with its caller and never approved for nobody. A wait that is given
        back to the turn (``native_human_wait``) keeps its whole time."""
        budget = None if wait_is_credited() else active_budget()
        if budget is not None:
            timeout = budget.within("approval", float("inf") if timeout is None else float(timeout))
        with self._lock:
            item = self._items.get(action_id)
            if item is None:
                return "unknown"
            self._expire_due_locked(only=action_id)
            if item["status"] != "pending":
                return item["status"]
            now = time.time()
            if "expires_at" in item:
                left = max(0.0, item["expires_at"] - now)
                timeout = left if timeout is None else min(float(timeout), left)
            if timeout is not None or item.get("_waiter") != self._waiter_id:
                # Durable before the wait: after a restart this card has nobody to answer.
                backups = [(item, copy.deepcopy(item))]
                item["_waiter"] = self._waiter_id
                if timeout is not None:
                    item["expires_at"] = min(item.get("expires_at", now + timeout), now + timeout)
                try:
                    self._save_changes_locked(backups)
                except Exception:  # noqa: BLE001 — the wait itself still fails closed
                    logger.warning("the wait on card %s could not be recorded", action_id, exc_info=True)
            # re-create the event lazily (e.g. for an item reloaded from disk).
            event = self._events.get(action_id)
            if event is None:
                event = self._events[action_id] = asyncio.Event()
        try:
            with waiting_for_person():
                await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            # The same lock as decide(): only the winner may close a pending card.
            with self._lock:
                item = self._items.get(action_id)
                if item is not None and item.get("status") == "pending":
                    self._expire_locked(item, "deadline")
                status = item.get("status", "unknown") if item is not None else "unknown"
            self._clear_judge_pending(action_id)
            event.set()  # every waiter observes the same durable terminal state
            return status
        # B1: guard against a concurrent clear() between the await and the read.
        with self._lock:
            return self._items.get(action_id, {}).get("status", "unknown")

    # ── queries ──────────────────────────────────────────────────────────────

    def _public_item(self, item: dict) -> dict:
        out = copy.deepcopy(item) if '_grouping' in item else dict(item)
        for key in _PRIVATE:
            out.pop(key, None)
        if isinstance(out.get('response'), dict):
            out['response'] = dict(out['response'])
        with self._judge_lock:
            if item["id"] in self._judge_pending and item.get("status") == "pending":
                out["judge_pending"] = True
        return out

    @staticmethod
    def _group_metadata(item: dict) -> dict | None:
        metadata = item.get('_grouping')
        if not isinstance(metadata, dict):
            return None
        for key in ('id', 'snapshot', 'namespace'):
            value = metadata.get(key)
            if (not isinstance(value, str) or len(value) != 32
                    or any(ch not in '0123456789abcdef' for ch in value)):
                return None
        value = metadata.get('fingerprint')
        if (not isinstance(value, str) or len(value) != 64
                or any(ch not in '0123456789abcdef' for ch in value)):
            return None
        if metadata.get('member_snapshot') != member_snapshot(item):
            return None
        return metadata

    def _group_members_locked(self, group_id: str) -> list[dict]:
        members = [item for item in self._items.values()
                   if item.get('status') == 'pending'
                   and (metadata := self._group_metadata(item)) is not None
                   and metadata['id'] == group_id]
        members.sort(key=lambda item: item['created_at'])
        if members:
            first = members[0]['_grouping']
            if any(any(item['_grouping'][key] != first[key]
                       for key in ('id', 'snapshot', 'namespace', 'fingerprint')) for item in members):
                return []  # malformed/mismatched persisted context never forms a group
        return members

    def _rotate_group_snapshot_locked(self, item: dict) -> None:
        metadata = self._group_metadata(item)
        if metadata is None:
            return
        snapshot = uuid.uuid4().hex
        for member in self._group_members_locked(metadata['id']):
            member['_grouping']['snapshot'] = snapshot

    def _backup_group_locked(self, item: dict) -> list[tuple[dict, dict]]:
        metadata = self._group_metadata(item)
        members = self._group_members_locked(metadata['id']) if metadata else []
        return [(member, copy.deepcopy(member)) for member in members or [item]]

    def _save_changes_locked(self, backups: list[tuple[dict, dict]], *, added: str | None = None) -> None:
        """Publish in-memory changes only if the durable atomic write succeeds."""
        try:
            self._save()
        except Exception:
            for item, original in backups:
                item.clear()
                item.update(original)
            if added is not None:
                self._items.pop(added, None)
                self._events.pop(added, None)
            raise

    def pending_groups(self) -> list[dict]:
        """Optional card projection. Machine lists and per-caller IDs remain complete."""
        self.expire_due()
        with self._lock:
            identifiers = {metadata['id'] for item in self._items.values()
                           if item.get('status') == 'pending'
                           and (metadata := self._group_metadata(item)) is not None}
            groups = []
            for identifier in identifiers:
                members = self._group_members_locked(identifier)
                if len(members) > 1:
                    groups.append({'id': identifier, 'leader_id': members[0]['id'],
                                   'count': len(members),
                                   'member_ids': [member['id'] for member in members],
                                   'snapshot': members[0]['_grouping']['snapshot']})
            groups.sort(key=lambda group: self._items[group['leader_id']]['created_at'])
            return groups

    def reject_group(self, group_id: str, *, snapshot: str, member_ids: list[str],
                     by: str = 'user', reason: str | None = None) -> list[dict] | None:
        """Reject an exact current group, all or none; never grant any approval."""
        human_reason = normalize_reason(reason)
        self.expire_due()
        with self._lock:
            members = self._group_members_locked(group_id)
            if (len(members) < 2 or [item['id'] for item in members] != member_ids
                    or members[0]['_grouping']['snapshot'] != snapshot):
                return None
            before = [dict(item) for item in members]
            events = [self._events.get(item['id']) for item in members]
            now = time.time()
            for item in members:
                item.update(status='rejected', decided_by=by, decided_at=now,
                            response=_response('rejected', by, reason=human_reason))
                if human_reason is not None:
                    item['human_reason'] = human_reason
            try:
                self._save()
            except Exception:
                for item, original in zip(members, before, strict=True):
                    item.clear()
                    item.update(original)
                raise
            decided = [self._public_item(item) for item in members]
        for item, event in zip(decided, events, strict=True):
            self._clear_judge_pending(item['id'])
            if event is not None:
                event.set()
            self._audit_row(by, 'action_approval.decided', "the owner's decision on a queued tool call",
                            item['id'], {'tool': item.get('tool', ''), 'agent': item.get('agent', ''),
                                         'approved': False, 'by': by, 'group_id': group_id,
                                         'judge': (item.get('judge') or {}).get('judge'),
                                         **({'human_reason': human_reason} if human_reason is not None else {})})
        return decided

    def _clear_judge_pending(self, action_id: str) -> None:
        with self._judge_lock:
            self._judge_pending.discard(action_id)

    def get(self, action_id: str) -> Optional[dict]:
        self.expire_due()
        with self._lock:
            item = self._items.get(action_id)
            return self._public_item(item) if item else None

    def list(self, status: Optional[str] = None) -> list[dict]:
        self.expire_due()
        with self._lock:
            items = [self._public_item(i) for i in self._items.values()]
        if status:
            items = [i for i in items if i["status"] == status]
        items.sort(key=lambda i: i["created_at"], reverse=True)
        return items

    def stats(self) -> dict:
        self.expire_due()
        with self._lock:
            items = list(self._items.values())
        return {
            "total": len(items),
            "pending": sum(1 for i in items if i["status"] == "pending"),
            "approved": sum(1 for i in items if i["status"] == "approved"),
            "rejected": sum(1 for i in items if i["status"] == "rejected"),
            "expired": sum(1 for i in items if i["status"] == "expired"),
        }

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._events.clear()
            self._save()
        with self._judge_lock:
            self._judge_pending.clear()

    # ── the way back to the asker ─────────────────────────────────────────────

    def _chat_observation(self, item: dict) -> dict:
        response = item.get("response") if isinstance(item.get("response"), dict) else {}
        status = str(item.get("status") or "")
        outcome = {"pending": "waiting", "expired": "expired_unanswered"}.get(
            status, str(response.get("answer") or status))
        row = {"card": item["id"], "originating_turn_id": item["_asker"].get("turn_id"),
               "tool": str(item.get("tool") or "")[:128], "state": status, "outcome": outcome}
        if outcome in ("approved", "rejected"):
            row["decision"] = {"by": str(item.get("decided_by") or ""),
                               **({"human_reason": item["human_reason"]} if item.get("human_reason") else {})}
        row["revision"] = hashlib.sha256(json.dumps(
            [row, response.get("id")], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        return row

    def _chat_items_locked(self, context) -> list[dict]:
        wanted = {"session_id": context.session_id, "session_instance": context.session_instance,
                  "principal_key": context.principal_key}
        return [item for item in self._items.values()
                if isinstance(item, dict) and isinstance(asker := item.get("_asker"), dict)
                and all(asker.get(key) == value for key, value in wanted.items())]

    def chat_outcome_snapshot(self, context, *, limit: int = 8) -> list[dict]:
        """What this conversation has not been told yet about the cards its earlier turns
        asked for: how each was answered, and the owner's reason. Same consumer rule as
        ``TaskQueue.chat_outcome_snapshot``: the same session, instance and principal."""
        if context is None or not context.live():
            return []
        self.expire_due()
        with self._lock:
            rows = [(item, self._chat_observation(item)) for item in self._chat_items_locked(context)
                    if item["_asker"].get("turn_id") != context.turn_id and item.get("_waiter") is None]
            fresh = [row for item, row in rows if item["_asker"].get("told") != row["revision"]]
        return fresh[-max(0, limit):] if limit > 0 else []

    def ack_chat_outcomes(self, context, observations: list[dict]) -> int:
        """Record that a persisted answer carried these exact observations."""
        if context is None or not context.live():
            return 0
        seen = {row.get("card"): row.get("revision") for row in observations
                if isinstance(row, dict) and isinstance(row.get("card"), str)}
        if not seen:
            return 0
        with self._lock:
            told = [(item, row) for item in self._chat_items_locked(context)
                    if seen.get(item["id"]) == (row := self._chat_observation(item))["revision"]]
            if not told:
                return 0
            backups = [(item, copy.deepcopy(item)) for item, _row in told]
            for item, row in told:
                item["_asker"] = {**item["_asker"], "told": row["revision"]}
            self._save_changes_locked(backups)
            return len(told)

    def purge_chat_outcomes(self, session_id: str, session_instance: str | None = None) -> int:
        """Forget which conversation asked, when it is deleted; the cards and answers stay."""
        with self._lock:
            named = [item for item in self._items.values()
                     if isinstance(item, dict) and isinstance(asker := item.get("_asker"), dict)
                     and asker.get("session_id") == session_id
                     and session_instance in (None, asker.get("session_instance"))]
            if not named:
                return 0
            backups = [(item, copy.deepcopy(item)) for item in named]
            for item in named:
                item.pop("_asker", None)
            self._save_changes_locked(backups)
            return len(named)

    # ── H277: the advisory approval judge ────────────────────────────────────

    def annotate(self, action_id: str, annotation: dict) -> Optional[dict]:
        """Store the first judgement on a still-pending item; ``None`` (and nothing written)
        when the item is gone, already decided, or already judged."""
        with self._lock:
            item = self._items.get(action_id)
            if item is None or item.get("status") != "pending" or "judge" in item:
                return None
            item["judge"] = dict(annotation)
            self._save()
            return dict(annotation)

    def _pending_snapshot(self, action_id: str) -> Optional[dict]:
        """Re-read persisted and live state at dispatch; unreadable disk fails closed."""
        from .approval_judge import normalise_snapshot

        with self._lock:
            item = self._items.get(action_id)
            if not item or item.get("status") != "pending" or "judge" in item:
                return None
            if self.path is not None:
                try:
                    persisted = json.loads(self.path.read_text(encoding="utf-8")).get(action_id)
                except (OSError, ValueError, AttributeError):
                    return None
                if (not isinstance(persisted, dict) or persisted.get("status") != "pending"
                        or "judge" in persisted):
                    return None
                # Both views must allow the call; disk edits may add new taint.
                from .approval_judge import action_is_tainted

                if action_is_tainted(persisted):
                    item = {**item, "tainted": True}
            return normalise_snapshot(item)

    def _record_judgement(self, snapshot: dict, stored: dict) -> None:
        from .approval_judge import rationale_sha256

        action_id = snapshot["id"]
        self._audit_row("approval_judge", "action_approval.judged", "", action_id, {
            "tool": snapshot.get("tool", ""), "agent": snapshot.get("agent", ""),
            "score": stored.get("score"), "flags": list(stored.get("flags") or []),
            "truncated": bool(stored.get("truncated")),
            "judge": stored.get("judge"), "rationale_sha256": rationale_sha256(stored)})

    def _audit_row(self, actor: str, action: str, why: str, action_id: str, metadata: dict) -> None:
        audit = self._audit
        if audit is None:
            return
        if action == "action_approval.judged":
            from .approval_judge import ADVISORY_WHY

            why = ADVISORY_WHY
        try:
            audit.record(actor=str(actor or "user"), action=action, why=why,
                         cause=f"action_approval:{action_id}", metadata=metadata)
        except Exception:  # noqa: BLE001 — the audit is best effort; a decision never fails on it
            logger.warning("action approval audit row failed for %s", action_id, exc_info=True)
