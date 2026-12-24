"""Same-invocation review of a terminal command or a file edit; the worker still runs it."""
from __future__ import annotations

import asyncio
import copy
import logging
import time

from ..approval_outcomes import (
    DENIAL_BREAKER_NOTICE,
    DENIAL_NOTICE,
    current_approval_turn,
    record_invocation_outcome,
)
from .owner_once import OwnerOnceClaim, OwnerOnceWaitOutcome
from .smart_approvals import TERMINAL_TOOL, board_request, smart_policy
from .task_approval_judge import TaskApprovalJudge

logger = logging.getLogger(__name__)


async def review_terminal_task(worker, *, actor: str, args: dict, task_id: int,
                               registration_is_live) -> dict | None:
    """Join Smart review first, then a real originating owner's consent reply."""
    proposed = worker.queue.get(task_id)
    if proposed is not None and board_request(proposed.payload):
        # A board worker is parked while its request waits, and goes on in a run of its own
        # once the request is done. Running it here would do its work twice.
        return None
    reviewed = await _review_smart_terminal_task(
        worker, actor=actor, args=args, task_id=task_id,
        registration_is_live=registration_is_live,
    )
    if reviewed is not None:
        return reviewed
    from ..owner_once_context import current_owner_reply_source

    source, turn = current_owner_reply_source(), current_approval_turn()
    if source is None or turn is None:
        return None
    queue = worker.queue
    original = queue.get(task_id)
    if (original is None or original.agent != actor or original.kind != 'toolrpc.terminal_run'
            or original.payload.get('args') != args):
        return None
    fields = ('created_at', 'agent', 'kind', 'title', 'payload', 'risk_tier',
              'autonomy_level', 'origin', 'kernel_intake_id')
    identity = tuple(copy.deepcopy(getattr(original, field)) for field in fields)

    def current():
        # This predicate also runs from the reply task inside a queue transaction.
        return (registration_is_live() is True and source.live() and turn.live()
                and worker.queue is queue)

    def live(task):
        return (current() and task is not None
                and tuple(getattr(task, field) for field in fields) == identity)

    def answer(reason, **extra):
        return {'ok': False, 'reason': reason, 'tool': 'terminal_run', 'task_id': task_id, **extra}

    if not live(original):
        return answer('terminal_review_changed')
    task = original
    if task.status == 'blocked':
        prompts = getattr(worker, '_consent_prompts', None)
        if (prompts is None or not prompts.reply_available(task_id)
                or queue.pending_consent_offer(task_id) is None):
            return None
        result = await prompts.request(task_id, check=lambda: current()
                                       and getattr(worker, '_consent_prompts', None) is prompts)
        if result is None:
            return None
        task = queue.get(task_id)
        if not live(task):
            return answer('terminal_review_changed')
        from .consent_types import ConsentWaitOutcome

        if type(result) is ConsentWaitOutcome:
            human = task.human_decision or {}
            if human.get('offer_revision') == result.revision and human.get('action') in {'session', 'always', 'deny'}:
                if task.status != 'rejected' or human.get('action') != 'deny':
                    # Report a real choice without reviving an expired/withdrawn
                    # execution wait or minting an invocation capability.
                    return answer('terminal_execution_held', approval_outcome='approved')
            else:
                return answer('approval_timed_out' if result.state == 'timeout' else 'approval_withdrawn',
                              approval_outcome=result.state)
        if task.status == 'rejected':
            human = task.human_decision or {}
            reason = human.get('reply_reason', human.get('reason'))
            extra = {'approval_outcome': 'denied'}
            if type(reason) is str and 0 < len(reason) <= 280:
                extra['denial_reason'] = reason
            return answer('owner_denied', **extra)
    if not queue.consent_task_marker(task_id):
        return None
    if task.status == 'approved':
        try:
            await worker.tick(limit=1, task_id=task_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning('consent terminal execution unavailable', exc_info=True)
            return answer('terminal_execution_unavailable')
        task = queue.get(task_id)
    deadline = time.monotonic() + args.get('timeout', 30)
    while live(task) and task.status == 'running' and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
        task = queue.get(task_id)
    if not live(task):
        return answer('terminal_review_changed')
    if task.status == 'done':
        execution = task.result
        if (type(execution) is dict and execution.get('status') == 'ok'
                and type(execution.get('result')) is dict and execution['result'].get('ok') is True
                and queue.verify_consent_terminal_result(task_id)):
            return {'ok': True, 'tool': 'terminal_run', 'task_id': task_id,
                    'result': execution['result']}
        return answer('terminal_execution_unverified')
    return answer({'approved': 'terminal_execution_held', 'running': 'terminal_execution_pending',
                   'failed': 'terminal_execution_failed'}.get(task.status, 'terminal_review_changed'))


async def review_file_edit(worker, *, tool: str, task_id: int, registration_is_live) -> dict | None:
    """The guardian's review of one plain edit (H485). ``None``: the owner's card stays, for a
    denied edit too: the guardian can take a card away, never the owner's say in it."""
    task = worker.queue.get(task_id)
    if task is None or task.kind != f'toolrpc.{tool}':
        return None
    return await _review_smart_terminal_task(
        worker, actor=task.agent, args=copy.deepcopy(task.payload.get('args')), task_id=task_id,
        registration_is_live=registration_is_live, tool=tool)


async def _review_smart_terminal_task(worker, *, actor: str, args: dict, task_id: int,
                                     registration_is_live, tool: str = TERMINAL_TOOL) -> dict | None:
    """Join an existing exact review and read durable state, never infer authority."""
    adapter = getattr(worker, 'approval_judge', None)
    if type(adapter) is not TaskApprovalJudge:
        return None
    judge = adapter._judge
    policy = smart_policy(judge._env) if judge is not None else None
    if policy is None or not policy.enabled:
        return None
    queue = worker.queue
    original = queue.get(task_id)
    if (original is None or original.agent != actor or original.kind != f'toolrpc.{tool}'
            or original.payload.get('args') != args):
        return None
    settled_denial = adapter.current_terminal_denial(task_id)
    snapshot = settled_denial[0] if settled_denial is not None else adapter._snapshot(original)
    status = judge.status()
    if (snapshot is None or policy.guarded(snapshot) is None or not status.configured
            or not judge.wants(snapshot, status)):
        return None
    digest = snapshot['snapshot_sha256']
    turn = current_approval_turn()
    # Review/approval change authority fields; the originating operation must not change.
    fields = ('created_at', 'agent', 'kind', 'title', 'payload', 'risk_tier',
              'autonomy_level', 'origin', 'kernel_intake_id')
    identity = tuple(copy.deepcopy(getattr(original, field)) for field in fields)

    def live(task):
        return (registration_is_live() is True and worker.approval_judge is adapter
                and adapter._judge is judge and current_approval_turn() is turn
                and (turn is None or turn.live()) and task is not None
                and tuple(getattr(task, field) for field in fields) == identity)

    def answer(reason, **extra):
        if tool != TERMINAL_TOOL and reason.startswith('terminal_'):
            reason = 'edit_' + reason.removeprefix('terminal_')
        return {'ok': False, 'reason': reason, 'tool': tool, 'task_id': task_id, **extra}

    if not live(original):
        return answer('terminal_review_changed')
    await adapter.wait_for_review(task_id, digest, timeout=status.timeout)
    task = queue.get(task_id)
    if not live(task):
        return answer('terminal_review_changed')
    denial = adapter.current_terminal_denial(task_id)
    if denial is not None and denial[0]['snapshot_sha256'] == digest:
        _denied_snapshot, _result, current = denial
        reply = answer('guardian_denied', notice=DENIAL_NOTICE)
        if turn is not None:
            observation = queue.chat_invocation_outcome(turn, task_id)
            if observation is not None and 'guardian' in observation:
                record_invocation_outcome(turn, observation)
                reply['guardian'] = observation['guardian']
                if observation['guardian']['breaker'] is True:
                    reply['notice'] = DENIAL_BREAKER_NOTICE
        prompts = getattr(worker, '_owner_once_prompts', None)
        if prompts is None or not prompts.can_reply():
            queue.reject_smart_terminal_denial(
                task_id, digest, check=lambda: registration_is_live() is True
                and worker.approval_judge is adapter and current(),
            )
            return reply

        def reply_live():
            # Runs under queue CAS and in Telegram's callback task. It must
            # neither read the queue nor depend on that task's ContextVars.
            return (registration_is_live() is True and worker.approval_judge is adapter
                    and adapter._judge is judge and turn is not None and turn.live()
                    and getattr(worker, '_owner_once_prompts', None) is prompts
                    and current())

        claim = await prompts.request(task_id, digest, check=reply_live)
        if type(claim) is OwnerOnceWaitOutcome:
            state, denial_reason = prompts.consume_outcome_detail(claim, queue.get(task_id))
            observed = {
                'timeout': ('approval_timed_out', 'expired_unanswered'),
                'withdrawn': ('approval_withdrawn', 'withdrawn'),
                'denied': ('owner_denied', 'denied'),
                'held': ('terminal_execution_held', 'approved'),
            }.get(state)
            if observed is not None:
                result = {**reply, 'reason': observed[0], 'approval_outcome': observed[1]}
                if state == 'denied' and denial_reason is not None:
                    result['denial_reason'] = denial_reason
                return result
            queue.reject_smart_terminal_denial(task_id, digest, check=reply_live)
            return reply
        if claim is None:
            queue.reject_smart_terminal_denial(task_id, digest, check=reply_live)
            return reply
        if type(claim) is not OwnerOnceClaim:
            queue.reject_smart_terminal_denial(task_id, digest, check=reply_live)
            return reply
        completed = False
        try:
            if not live(queue.get(task_id)):
                return answer('terminal_review_changed')
            await worker._run_owner_once(
                claim, live_check=lambda: reply_live() and prompts.claim_current(claim),
            )
            task = queue.get(task_id)
            if not live(task):
                return answer('terminal_review_changed')
            if task.status == 'done':
                execution = task.result
                if (type(execution) is dict and execution.get('status') == 'ok'
                        and type(execution.get('result')) is dict
                        and execution['result'].get('ok') is True
                        and queue.verify_owner_once_terminal_result(task_id)):
                    completed = True
                    return {'ok': True, 'tool': tool, 'task_id': task_id,
                            'result': execution['result'],
                            **({'guardian': reply['guardian']} if 'guardian' in reply else {})}
                return answer('terminal_execution_unverified')
            return answer('terminal_execution_held' if task.status == 'approved'
                          else 'terminal_execution_failed')
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning('owner-once terminal execution unavailable', exc_info=True)
            return answer('terminal_execution_unavailable')
        finally:
            prompts.release_claim(claim, completed=completed)
    if task.status == 'blocked':
        return None
    if task.decision != 'smart-approve' or task.decided_by != 'smart_approval':
        return answer('terminal_review_changed')
    if task.status == 'approved':
        try:
            # Exact selection uses the same claim/receipt/kernel/handler pipeline as the scheduler.
            await worker.tick(limit=1, task_id=task_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning('named terminal execution unavailable', exc_info=True)
            return answer('terminal_execution_unavailable')
        task = queue.get(task_id)
        if task is not None and task.status == 'blocked' and live(task):
            return None   # The approval ended before it could be used: the owner's card is back.
    # A scheduler may already own the claim. Observe its bounded durable completion;
    # never claim a RUNNING task or retry an APPROVED task in this invocation.
    deadline = time.monotonic() + args.get('timeout', 30)
    while live(task) and task.status == 'running' and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
        task = queue.get(task_id)
    if not live(task):
        return answer('terminal_review_changed')
    if task.status == 'done':
        execution = task.result
        if (isinstance(execution, dict) and execution.get('status') == 'ok'
                and isinstance(execution.get('result'), dict)
                and execution['result'].get('ok') is True):
            if not queue.verify_smart_terminal_result(task_id):
                return answer('terminal_execution_unverified')
            return {'ok': True, 'tool': tool, 'task_id': task_id,
                    'result': execution['result']}
        reason = execution.get('reason') if isinstance(execution, dict) else None
        return answer(reason if isinstance(reason, str) and len(reason) <= 256
                      else 'terminal_execution_failed')
    return answer({'approved': 'terminal_execution_held', 'running': 'terminal_execution_pending',
                   'failed': 'terminal_execution_failed'}.get(task.status, 'terminal_review_changed'))
