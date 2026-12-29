"""The owner's card and the owner's yes, waited for while the turn that needs them runs (H226).

`nerva chat` says which of these it answers (``X-Nerva-Answers: approval,confirmation``). For such a
turn a tool call that queued an approval card does not end the turn: the card is listed with the
turn's questions (``GET /chat/pending``), the terminal shows it and decides it through
``POST /autonomy/tasks/{id}/decision``, the route every other surface uses, and the turn goes on
with what the card became. Nothing here decides a card or runs one that is not approved: this
module reads the queue, and an approved task runs through the worker with every check it always has.
Left alone, or past its time, the card stays queued and the turn ends as it does without a terminal.

A yes before ``/new``, ``/reset`` or ``/undo`` is asked the same way when the owner switched that on.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from ..autonomy.queue import TaskStatus
from ..native_human_wait import native_human_wait_window
from ..turn_runtime import note_turn_progress
from . import pending_input_runtime as pending
from .pending_input import Answer, Prompt

logger = logging.getLogger("jarvis.channels.pending_owner")

#: How often a waiting turn looks at its card: it may be decided on another surface.
LOOK_SECONDS = 0.5
#: How long the turn waits for an approved action to finish before it goes on without its result.
#: A terminal command may take 600 seconds.
RUN_SECONDS = 630.0
#: The approved actions no turn waits for any more: they run to their end.
_LEFT: set[asyncio.Task] = set()
#: How long a yes to a conversation change is waited for.
CONFIRM_SECONDS = 300.0
CONFIRM_SETTING = "channels.confirm_conversation_changes"
_WAITING = frozenset({"proposed", "blocked"})


def _asks(kind: str):
    """The binding of the turn in flight when its owner answers *kind* where they are, else None."""
    binding = pending._CURRENT.get()
    if (binding is None or not binding.active or binding.unread or not binding.http_poll
            or kind not in binding.answers or not callable(binding.http_current)
            or not binding.runtime._allowed(binding.source) or not binding.owner_now()):
        return None
    return binding


def _somebody_elses_turn() -> bool:
    """A sub-agent, a board worker and a scheduled job have their own way to wait for a card."""
    from ..autonomy.jobs_guard import in_job_turn
    from ..kanban.context import scope_is_bound
    from ..subagents import current_spawn_id

    return in_job_turn() or scope_is_bound() or current_spawn_id() is not None


async def _wait(binding, prompt: Prompt, done: Callable[[], bool] = lambda: False) -> Answer | None:
    """The answer to *prompt*, or None once it is let go, out of time, or *done* says it is settled."""
    runtime = binding.runtime
    waiter = asyncio.create_task(runtime.inputs.wait(prompt), name=f"terminal-{prompt.kind}")

    def current() -> bool:
        return (binding.active and runtime._allowed(binding.source) and runtime._card_eligible(prompt)
                and runtime._delivered.get(prompt.id) is binding and not waiter.done())

    try:
        if await runtime._deliver(prompt, binding, prompt.question) is not True:
            return None
        with native_human_wait_window(deadline=prompt.deadline, current=current):
            while not waiter.done():
                if not current() or done():
                    return None
                note_turn_progress()          # waiting for the owner is not a stalled turn
                await asyncio.wait({waiter}, timeout=LOOK_SECONDS)
        answer = await waiter
        if answer is None:
            await runtime._note_unanswered(prompt, binding)
        return answer
    finally:
        runtime._retire(prompt)
        if not waiter.done():
            waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


def _answer_seconds(orch: Any) -> float:
    longest = orch.get_setting("agents.clarify_timeout_seconds", 3600)
    return float(longest) if isinstance(longest, (int, float)) and longest > 0 else 3600.0


def _card_seconds(task: Any, longest: float) -> float:
    """The time left for *task*'s own card, when that is the shorter one."""
    until = getattr(task, "approval_deadline_at", None)
    if not until:
        return longest
    try:
        left = (datetime.fromisoformat(until) - datetime.now(UTC)).total_seconds()
    except (TypeError, ValueError):
        return longest
    return max(1.0, min(longest, left))


def waits_for_card() -> bool:
    """Whether a card this turn queues now is waited for where the owner is."""
    return _asks("approval") is not None and not _somebody_elses_turn()


async def decide_in_turn(task_id: Any, tool: str, *, live: Callable[[], bool]) -> dict | None:
    """What the card *task_id* became while the turn waited for it: the answer of the tool call.
    ``None``: nobody decided it here, so it stays queued and the call says ``approval_required``."""
    if type(task_id) is not int or task_id <= 0 or not waits_for_card():
        return None
    binding = _asks("approval")
    orch = binding.runtime.orch
    worker = getattr(orch, "autonomy", None)
    queue = getattr(worker, "queue", None)
    task = queue.get(task_id) if queue is not None else None
    if task is None:
        return None

    def answer(reason: str, **more: Any) -> dict:
        return {"ok": False, "reason": reason, "tool": tool, "task_id": task_id, **more}

    if task.status in _WAITING:
        prompt = binding.runtime.inputs.register_approval(
            pending.pending_key(binding.source), task_id, task.title or tool,
            timeout_seconds=_card_seconds(task, _answer_seconds(orch)))
        try:
            await _wait(binding, prompt, lambda: getattr(queue.get(task_id), "status", None) not in _WAITING)
        except asyncio.CancelledError:
            from ..turn_approvals import record_pending_approval

            record_pending_approval(task_id)  # a stopped turn still names the card it leaves behind
            raise
        task = queue.get(task_id)
    if task is None or task.status in _WAITING or task.status == "deferred":
        return None
    if task.status == "expired":
        return answer("approval_timed_out", approval_outcome="expired_unanswered")
    if task.status == "rejected":
        why = (task.human_decision or {}).get("reason")
        return answer("owner_denied", approval_outcome="denied",
                      **({"denial_reason": why} if isinstance(why, str) and why else {}))
    if not live():
        return answer("registration_changed", approval_outcome="approved")
    return await _run(worker, tool, task_id, task.decision)


async def _run(worker: Any, tool: str, task_id: int, decision: str) -> dict | None:
    """Run the approved task now, as the scheduler would a moment later, and read what came of it.

    It gets a context of its own: what an approved task may do comes from its card and never from
    the turn that asked. Its own limits end it, never the time limit of a tool call or of the
    answer: those clocks rest meanwhile. A turn that is stopped ends it too."""
    from ..autonomy.chat_edits import run_permitted

    until = time.monotonic() + RUN_SECONDS

    run = asyncio.create_task(run_permitted(worker, tool, task_id, decision, RUN_SECONDS),
                              name=f"approved-in-turn-{task_id}", context=contextvars.Context())
    try:
        with native_human_wait_window(deadline=until, current=lambda: not run.done()):
            while not run.done() and (left := until - time.monotonic()) > 0:
                note_turn_progress()
                await asyncio.wait({run}, timeout=min(left, LOOK_SECONDS))
        if not run.done():
            _LEFT.add(run)
            run.add_done_callback(_LEFT.discard)
            return {"ok": False, "reason": "execution_pending", "tool": tool, "task_id": task_id,
                    "approval_outcome": "approved", "notice": "It was approved and still runs. Do not start it again."}
        ran = await run
    except asyncio.CancelledError:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        if getattr(worker.queue.get(task_id), "status", None) == "running":
            worker.queue.transition(task_id, TaskStatus.FAILED,       # not left as running for an hour
                                    result={"error": "stopped with the turn that waited for it"})
        raise
    if ran is None:
        return None
    ran = {**ran, "approval_outcome": "approved"}
    kept = getattr(worker.queue.get(task_id), "result", None)
    came_of_it = kept.get("result") if ran["ok"] is False and isinstance(kept, Mapping) else None
    if isinstance(came_of_it, Mapping):
        # A command that ran and failed says how: its exit code and what it printed, already scrubbed.
        ran["result"] = dict(came_of_it)
        if ran["reason"] == "invalid_result" and came_of_it.get("exit_code"):
            ran["reason"] = "command_failed"
    return ran


def confirms(orch: Any) -> bool:
    """Whether a change of the conversation is asked about first in the terminal it was typed in:
    the owner switched that on, and this client shows the question."""
    return _asks("confirmation") is not None and orch.get_setting(CONFIRM_SETTING, False) is True


async def confirm_in_turn(orch: Any, command: str, question: str) -> bool:
    """The owner's yes to *command*. No answer in time is a no."""
    binding = _asks("confirmation")
    if binding is None:
        return False
    prompt = binding.runtime.inputs.register_confirmation(
        pending.pending_key(binding.source), command, question, timeout_seconds=CONFIRM_SECONDS)
    given = await _wait(binding, prompt)
    return given is not None and given.choice == "once"


async def note_prompt(orch: Any, kind: str, outcome: str, *, session: str | None) -> None:
    """Write to the signed intent log how a prompt ended and on which surface; never its words."""
    from ..autonomy.decision_reasons import current_client

    log = getattr(getattr(orch, "intent_log", None), "record", None)
    if not callable(log):
        return
    where = current_client()
    try:
        await asyncio.to_thread(
            log, actor=where, action=f"chat.prompt.{kind}", why=outcome, cause=f"session:{session or ''}",
            metadata={"surface": where, "outcome": outcome, "session_id": str(session or "")})
    except Exception:
        logger.warning("how a prompt ended could not be recorded in the audit log", exc_info=True)
