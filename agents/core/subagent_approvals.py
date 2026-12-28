"""H491 — a sub-agent that needs the owner's approval waits for it, and goes on once.

A sub-agent cannot ask anybody: nobody sits at its turn, and a call that waited there would
hold its parent's turn open. Its gated call becomes a card in the owner's inbox (which names
the sub-agent and the agent that delegated), its turn ends, and its delegation row is closed
as ``waiting`` with what is needed to go on: the brief it was given, the tools it had, who it
worked for and in which room. Nothing keeps running meanwhile, so a restart loses nothing.

When every request it waits for is settled — approved and run, refused, expired — the
sub-agent continues in a new run of the same task, told what was decided and what the
approved action returned. The hand-over is one conditional write in the queue's own database
(``TaskQueue.delegation_start``): whichever hub process, tick or boot gets there first, it
continues once. The action itself is run by the approval queue, never by the continuation.

The continuation has no more than the first run had: the tools that run was allowed (that are
still registered), the same agent, principal, room and model pin. What an action returned is
data from outside, so the continuation starts tainted: everything it does with an effect asks.

This module is the pure part — what is stored, what is decided and what is said. The spawning
is :class:`agents.core.subagents.SubAgentManager`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from typing import Any

WAITING, RESUMED = "waiting", "resumed"
#: How many times one delegated task may stop for the owner. Each stop is a person's
#: decision; past this many the task is ended rather than asked about again.
MAX_ROUNDS = 8
#: Waiting sub-agents read from the store at a time. A pass looks at all of them: any number
#: of unanswered ones never keeps an answered one waiting.
PASS_LIMIT = 50
_RESULT_CHARS = 8000
_REASON_CHARS = 500
_TITLE_CHARS = 200
#: Refusals of the spawn gate that no later pass would change.
FINAL_REFUSALS = frozenset({"invalid_selection", "invalid_output_schema", "invalid_context", "recursion_depth_cap"})

_SAID = {
    "ran": "The owner approved it and it has run. Its effect is done: do not do it again.",
    "failed": "The owner approved it, but it failed when it ran.",
    "refused": "The owner refused it. It did not run. Do not ask for the same thing again.",
    "withdrawn": "The hub withdrew the request before the owner decided. It did not run.",
    "cancelled": "The owner cancelled it, and no picture was kept. Do not ask for the same thing again.",
    "expired": "Nobody answered in time, so it did not run.",
    "gone": "The request no longer exists; whether it ran is not known.",
}


# ── who the sub-agent works for ──────────────────────────────────────────────


def standing() -> dict[str, Any]:
    """Who and where the sub-agent in flight works for, as its continuation must find it.
    Only a turn at an operator surface keeps its principal. One that came in from outside
    continues as an outside turn nobody vouches for (a guest's); any other as the hub's own."""
    from .action_origin import (
        OPERATOR_TURN_CHANNELS,
        current_action_origin,
        current_unattended_door,
    )
    from .autonomy.mode import current_room
    from .orchestrator import current_principal
    from .tool_profiles import SURFACE_INBOUND, classify_turn

    who = current_principal()
    return {
        "principal": {"channel": who.channel, "sender": who.sender, "admin": who.admin is True,
                      "chat": who.chat, "scope": who.scope}
        if who.channel in OPERATOR_TURN_CHANNELS else None,
        "inbound": classify_turn(who, current_action_origin()).surface == SURFACE_INBOUND,
        "room": current_room(),
        "door": current_unattended_door(),
    }


@contextmanager
def as_before(kept: Mapping[str, Any]) -> Iterator[None]:
    """Run the block as what :func:`standing` recorded, with a tainted action origin."""
    from .action_origin import INBOUND_ACTION_ORIGIN, bind_action_origin, reset_action_origin
    from .autonomy.mode import room_scope
    from .commands import Principal
    from .kernel.unattended import through_door
    from .orchestrator import bind_turn_principal, reset_turn_principal
    from .security.taint import TAINTED_RECALL_ORIGIN

    who = kept.get("principal")
    with ExitStack() as stack:
        if isinstance(who, Mapping):
            stack.callback(reset_turn_principal, bind_turn_principal(Principal(
                channel=str(who.get("channel") or "unknown"), sender=who.get("sender"),
                admin=who.get("admin") is True, chat=who.get("chat"), scope=str(who.get("scope") or "dm"))))
        stack.callback(reset_action_origin, bind_action_origin(
            INBOUND_ACTION_ORIGIN if kept.get("inbound") is not False else TAINTED_RECALL_ORIGIN))
        stack.enter_context(room_scope(kept.get("room")))
        stack.enter_context(through_door(str(kept.get("door") or "")))     # H676: it still came that way
        yield


# ── what it waits for ────────────────────────────────────────────────────────


def _status(task: Any) -> str:
    return str(getattr(task.status, "value", task.status))


def requests(store: Any, task_ids: Iterable[int]) -> list[dict[str, Any]]:
    """The requests *task_ids* as a card and the parent name them. One that was settled while
    the sub-agent was still finishing counts too: it was told only that approval was needed.
    Blocking."""
    from .subagents import card_safe

    found = []
    for task_id in dict.fromkeys(task_ids):
        task = store.get(task_id)
        if task is not None:
            found.append({"task_id": task_id, "title": card_safe(task.title)[:_TITLE_CHARS]})
    return found


def _decision(task: Any) -> dict[str, Any]:
    from .autonomy.worker import MACHINE_DECIDERS
    from .image_cancel import stopped
    from .subagents import card_safe

    status = _status(task)
    result = task.result if isinstance(task.result, Mapping) else None
    by_machine = str(task.decided_by or "").strip().lower() in MACHINE_DECIDERS
    outcome = {"done": "ran", "failed": "failed", "expired": "expired",
               "rejected": "withdrawn" if by_machine else "refused"}.get(status, "withdrawn")
    if outcome == "ran" and result is not None and (
            result.get("status") in ("failed", "refused") or result.get("ok") is False):
        outcome = "failed"                       # the handler answered, and says it did nothing
    if stopped(result) is not None:
        outcome = "cancelled"                    # H598: taken back or stopped, not refused and not failed
    out = {"task_id": task.id, "title": card_safe(task.title)[:_TITLE_CHARS], "outcome": outcome}
    said = task.human_decision.get("reason") if isinstance(task.human_decision, Mapping) else None
    if outcome in ("refused", "ran", "failed") and isinstance(said, str) and card_safe(said):
        out["reason"] = card_safe(said)[:_REASON_CHARS]
    return out


def decisions(store: Any, waiting: Iterable[Mapping[str, Any]]) -> list[tuple[dict[str, Any], Any]] | None:
    """``(decision, the action's result)`` per request, or None while one is open. Blocking."""
    from .autonomy.queue import TERMINAL

    done = {status.value for status in TERMINAL}
    found = []
    for row in waiting:
        task = store.get(int(row["task_id"]))
        if task is None:
            found.append(({"task_id": row["task_id"], "title": row.get("title", ""), "outcome": "gone"}, None))
        elif _status(task) not in done:
            return None
        else:
            found.append((_decision(task), task.result))
    return found


def continuation(settled: list[tuple[dict[str, Any], Any]]) -> str:
    """What the sub-agent is told when it goes on. An action's title and result stand in the
    same data fence a tool result does; the owner's own reason is the owner's word."""
    from .security.quarantine import fence_text

    parts = ["YOU ALREADY STARTED THIS TASK and stopped because an action needed the owner's approval. "
             "What was decided is below. Continue from there: do not start over, and finish the task."]
    for said, result in settled:
        known: dict[str, Any] = {"request": said["title"]}
        if said["outcome"] in ("ran", "failed") and result is not None:
            known["result"] = result
        try:
            text = json.dumps(known, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError, RecursionError):
            text = json.dumps({"request": said["title"], "result": "unreadable"})
        if len(text) > _RESULT_CHARS:
            text = text[:_RESULT_CHARS] + f"\n[cut: {len(text) - _RESULT_CHARS} more characters]"
        why = f" The owner's reason: {said['reason']}" if said.get("reason") else ""
        parts.append(f"REQUEST #{said['task_id']}: {_SAID[said['outcome']]}{why}\n"
                     + fence_text(text, source=f"approval #{said['task_id']}"))
    return "\n\n".join(parts)


__all__ = ["FINAL_REFUSALS", "MAX_ROUNDS", "PASS_LIMIT", "RESUMED", "WAITING", "as_before", "continuation",
           "decisions", "requests", "standing"]
