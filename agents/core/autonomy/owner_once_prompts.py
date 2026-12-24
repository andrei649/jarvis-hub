"""Transport-bound owner replies; no model or persisted field creates a grant."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import math
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from ..approval_outcomes import ApprovalTurnContext, current_approval_turn
from ..first_action import note_decision
from ..native_human_wait import native_human_wait_window
from ..owner_once_context import OwnerReplySource, current_owner_reply_source
from .decision_reasons import normalize_reason
from .inbox import build_owner_once_card, parse_owner_once_callback_data
from .owner_once import OwnerOnceClaim, OwnerOnceOffer, OwnerOnceOwner, OwnerOnceWaitOutcome
from .queue import _row_to_task


@dataclass(eq=False)
class _Prompt:
    offer: OwnerOnceOffer
    source: OwnerReplySource
    turn: ApprovalTurnContext
    check: Callable[[], bool]
    future: asyncio.Future
    request_task: asyncio.Task
    message_id: int | None = None
    delivered_at: float | None = None
    native_deadline: float | None = None
    active: bool = True
    committed: OwnerOnceClaim | OwnerOnceWaitOutcome | None = None
    handoff_failed: bool = False


@dataclass(eq=False)
class _Invocation:
    source: OwnerReplySource
    turn: ApprovalTurnContext
    identity: tuple
    check: Callable[[], bool]


class OwnerOncePrompts:
    """One coordinator's bounded, process-local live reply registrations.

    Queue CAS owns durable authority. Registry locks only protect references;
    never hold one while entering the queue or making a transport call.
    """

    def __init__(self, coordinator):
        self.coordinator = coordinator
        self.worker = coordinator._orch.autonomy
        self.queue = self.worker.queue
        self._pending: dict[str, _Prompt] = {}
        self._claims: dict[int, tuple[OwnerOnceClaim, _Prompt]] = {}
        self._observed: dict[int, tuple[OwnerOnceWaitOutcome, _Prompt]] = {}
        self._origins: dict[int, _Invocation] = {}
        self._lock = threading.RLock()
        # Stable registration identities, including across copied contexts.
        self._pending_hook = self.pending
        self._callback_hook = self.callback
        self._denial_pending_hook = self.denial_pending
        self._denial_hook = self.denial_reply
        self._stop_hook = self.stop

    def install(self, channel) -> None:
        channel.owner_once_pending = self._pending_hook
        channel.on_owner_once_callback = self._callback_hook
        channel.owner_once_denial_pending = self._denial_pending_hook
        channel.on_owner_once_denial_reply = self._denial_hook
        channel.on_owner_once_stop = self._stop_hook

    def _source_live(self, source, turn) -> bool:
        try:
            channel = source.channel
            orch = self.coordinator._orch
            return (source.live() and turn.live()
                    and orch.autonomy is self.worker and self.worker.queue is self.queue
                    and orch.channels.get('telegram') is channel
                    and channel.owner_once_pending is self._pending_hook
                    and channel.on_owner_once_callback is self._callback_hook
                    and channel.owner_once_denial_pending is self._denial_pending_hook
                    and channel.on_owner_once_denial_reply is self._denial_hook
                    and channel.on_owner_once_stop is self._stop_hook
                    and self.coordinator._callback_is_owner(source.chat_id, source.user_id) is True
                    and turn.principal_key == json.dumps(
                        ['telegram', str(source.user_id), str(source.chat_id)], separators=(',', ':')))
        except Exception:
            return False

    def can_reply(self) -> bool:
        source, turn = current_owner_reply_source(), current_approval_turn()
        if source is None or turn is None or not self._source_live(source, turn):
            return False
        with self._lock:
            return len(self._pending) + len(self._claims) < 32

    @staticmethod
    def _identity(task) -> tuple:
        return tuple(copy.deepcopy(getattr(task, name)) for name in (
            'created_at', 'agent', 'kind', 'title', 'payload', 'risk_tier',
            'autonomy_level', 'origin', 'kernel_intake_id',
        ))

    def _origin_live(self, origin: _Invocation) -> bool:
        try:
            return self._source_live(origin.source, origin.turn) and origin.check() is True
        except Exception:
            return False

    def register_invocation(self, task_id: int, *, check) -> bool:
        """Remember a live reply origin before the context-free judge is scheduled.

        This only prevents premature unattended closure. It grants no approval,
        offer, worker claim or dispatch authority.
        """
        if not self.can_reply() or not callable(check):
            return False
        task = self.queue.get(task_id)
        if task is None or task.kind != 'toolrpc.terminal_run':
            return False
        origin = _Invocation(current_owner_reply_source(), current_approval_turn(),
                             self._identity(task), check)
        if not self._origin_live(origin):
            return False
        with self._lock:
            for registered_id, previous in tuple(self._origins.items()):
                if not self._origin_live(previous):
                    self._origins.pop(registered_id, None)
            if len(self._origins) >= 32 or task_id in self._origins:
                return False
            self._origins[task_id] = origin
        return True

    def reply_available(self, task_id: int) -> bool:
        """Check the captured transport even from the judge's fresh Context."""
        with self._lock:
            origin = self._origins.get(task_id)
        if origin is None or not self._origin_live(origin):
            return False
        task = self.queue.get(task_id)
        return task is not None and self._identity(task) == origin.identity

    def release_invocation(self, task_id: int) -> None:
        with self._lock:
            self._origins.pop(task_id, None)
            self._observed.pop(task_id, None)

    def _observe(self, prompt: _Prompt, state: str, decision_id: str = ''
                 ) -> OwnerOnceWaitOutcome:
        outcome = OwnerOnceWaitOutcome(state, prompt.offer.task_id, prompt.offer.nonce,
                                       decision_id)
        with self._lock:
            self._observed[prompt.offer.task_id] = (outcome, prompt)
        return outcome

    def consume_outcome(self, outcome: OwnerOnceWaitOutcome, task) -> str | None:
        """Validate one process-local observation; durable owner denial is mandatory."""
        return self.consume_outcome_detail(outcome, task)[0]

    def consume_outcome_detail(self, outcome: OwnerOnceWaitOutcome,
                               task) -> tuple[str | None, str | None]:
        """Consume the same observation once; reason comes only from durable CAS."""
        if type(outcome) is not OwnerOnceWaitOutcome or task is None:
            return None, None
        with self._lock:
            bound = self._observed.get(outcome.task_id)
            if (bound is None or bound[0] is not outcome or bound[1].offer.task_id != task.id
                    or bound[1].offer.nonce != outcome.nonce):
                return None, None
            self._observed.pop(outcome.task_id, None)
        prompt = bound[1]
        if outcome.state in {'timeout', 'withdrawn', 'denied'}:
            durable = self._durable_owner_denial(prompt, task)
            if durable is not None:
                decision_id, reason = durable
                return (('denied', reason) if outcome.state != 'denied'
                        or outcome.decision_id == decision_id else (None, None))
            if outcome.state == 'denied':
                return None, None
        return (outcome.state, None) if outcome.state in {
            'timeout', 'withdrawn', 'denied', 'held',
        } else (None, None)

    def _durable_owner_denial(self, prompt: _Prompt, task) -> tuple[str, str | None] | None:
        """Read the exact delivered offer and human CAS, including during publication lag."""
        try:
            offer = prompt.offer
            with self.queue._lock:
                binding = self.queue._conn.execute(
                    'SELECT * FROM task_owner_once WHERE task_id=?', (offer.task_id,),
                ).fetchone()
                row = self.queue._conn.execute(
                    'SELECT * FROM tasks WHERE id=?', (offer.task_id,),
                ).fetchone()
                durable = _row_to_task(row) if row is not None else None
                denial = self.queue._conn.execute(
                    'SELECT * FROM task_smart_approvals WHERE task_id=?', (offer.task_id,),
                ).fetchone()
                if (binding is None or durable is None or denial is None
                        or task.created_at != durable.created_at
                        or binding['task_birth'] != durable.created_at
                        or durable.status != 'rejected' or durable.decided_by != 'owner_once'
                        or durable.decision != 'owner-deny'
                        or binding['denial_snapshot_sha256'] != denial['snapshot_sha256']
                        or binding['denial_annotation_sha256'] != hashlib.sha256(
                            denial['annotation'].encode()).hexdigest()
                        or self.queue._unsigned_smart_hold_verdict(denial) != 'deny'
                        or self.queue._approval_snapshot_digest_locked(replace(
                            durable, status='blocked', decided_by='policy',
                            decision='needs-approval', human_decision=None,
                        )) != binding['denial_snapshot_sha256']):
                    return None
            if (binding['task_birth'] != task.created_at
                    or binding['offer_nonce_sha256'] != hashlib.sha256(
                        offer.nonce.encode()).hexdigest()
                    or binding['deadline_at'] != offer.deadline_at
                    or binding['state'] != 'revoked'
                    or binding['origin_id'] != prompt.turn.turn_id
                    or binding['session_id'] != prompt.turn.session_id
                    or binding['session_instance'] != prompt.turn.session_instance
                    or binding['principal_key'] != prompt.turn.principal_key
                    or binding['chat_id'] != prompt.source.chat_id
                    or binding['user_id'] != prompt.source.user_id
                    or binding['message_id'] != prompt.message_id
                    or binding['generation'] != prompt.source.generation
                    or binding['approval_receipt'] is not None
                    or binding['signature'] is not None):
                return None
            human = durable.human_decision
            if not self.queue._owner_once_denial_metadata_valid_locked(
                offer.task_id, human, binding,
            ):
                return None
            _valid, reason = self.queue._owner_once_denial_metadata(human)
            return human['id'], reason
        except Exception:
            return None

    def _live(self, prompt: _Prompt) -> bool:
        try:
            return (self._source_live(prompt.source, prompt.turn)
                    and datetime.now(UTC) < datetime.fromisoformat(prompt.offer.deadline_at)
                    and prompt.check() is True)
        except Exception:
            return False

    def _request_live(self, prompt: _Prompt) -> bool:
        task, loop = prompt.request_task, prompt.future.get_loop()
        with self._lock:
            registered = prompt.active and self._pending.get(prompt.offer.nonce) is prompt
        return (registered and not task.done() and not task.cancelling()
                and loop.is_running() and not loop.is_closed())

    def _wake(self, prompt: _Prompt, result) -> Future:
        delivered = Future()

        def resolve():
            ok = not prompt.future.done() and self._request_live(prompt)
            if ok:
                prompt.future.set_result(result)
            if not delivered.done():
                delivered.set_result(ok)

        loop = prompt.future.get_loop()
        try:
            if loop.is_closed() or not loop.is_running():
                delivered.set_result(False)
                return delivered
            try:
                same_loop = asyncio.get_running_loop() is loop
            except RuntimeError:
                same_loop = False
            # On the origin loop, scheduling resolve would let the awakened
            # request run before this callback receives its handoff result.
            # That request can execute a synchronous approved operation and
            # starve the callback's one-second acknowledgement window.
            if same_loop:
                resolve()
            else:
                loop.call_soon_threadsafe(resolve)
        except RuntimeError:
            delivered.set_result(False)
        return delivered

    async def _wake_confirmed(self, prompt: _Prompt, result) -> bool:
        delivered = self._wake(prompt, result)
        # A completed same-loop handoff must be consumed before yielding to the
        # awakened request, whose approved operation may be synchronous.
        if delivered.done():
            return delivered.result()
        return await asyncio.wait_for(asyncio.wrap_future(delivered), timeout=1)

    async def _send(self, prompt: _Prompt, card: dict):
        source = prompt.source
        loop = source.originating_task.get_loop()
        if loop is asyncio.get_running_loop():
            return await source.channel.send_owner_once_card(source.chat_id, card)
        sent = asyncio.run_coroutine_threadsafe(
            source.channel.send_owner_once_card(source.chat_id, card), loop,
        )
        return await asyncio.wrap_future(sent)

    async def request(self, task_id: int, snapshot_sha256: str, *, check,
                      timeout: float = 120) -> OwnerOnceClaim | OwnerOnceWaitOutcome | None:
        """Wait for one exact committed reply, revoking on any interrupted wait."""
        if not self.can_reply():
            return None
        source, turn = current_owner_reply_source(), current_approval_turn()

        def current():
            return self._source_live(source, turn) and check() is True

        offer = self.queue.offer_owner_once(task_id, snapshot_sha256, turn=turn,
                                            live_check=current, timeout=timeout)
        if offer is None:
            return None
        prompt = _Prompt(offer, source, turn, check, asyncio.get_running_loop().create_future(),
                         asyncio.current_task())
        prompt.native_deadline = time.monotonic() + max(0.0, (
            datetime.fromisoformat(offer.deadline_at) - datetime.now(UTC)
        ).total_seconds())
        transferred = False
        delivered = False
        with self._lock:
            self._pending[offer.nonce] = prompt
        try:
            card = build_owner_once_card(self.queue.get(task_id), offer.nonce)
            remaining = (datetime.fromisoformat(offer.deadline_at) - datetime.now(UTC)).total_seconds()
            if remaining <= 0 or not self._live(prompt):
                return None
            message_id = await asyncio.wait_for(self._send(prompt, card), remaining)
            if (type(message_id) is not int or message_id <= 0 or not self._live(prompt)
                    or not self.queue.mark_owner_once_delivered(
                        offer, chat_id=source.chat_id, user_id=source.user_id,
                        message_id=message_id, generation=source.generation,
                        live_check=lambda: self._live(prompt))):
                return None
            with self._lock:
                prompt.delivered_at = time.monotonic()
                prompt.message_id = message_id
                delivered = True
            remaining = (datetime.fromisoformat(offer.deadline_at) - datetime.now(UTC)).total_seconds()
            if remaining <= 0:
                return self._observe(prompt, 'timeout')
            # Only the delivered, exact native owner wait pauses execution clocks.
            with native_human_wait_window(
                deadline=time.monotonic() + remaining,
                current=lambda: self._live(prompt) and self._request_live(prompt),
            ):
                while True:
                    with self._lock:
                        committed, handoff_failed = prompt.committed, prompt.handoff_failed
                    if type(committed) is OwnerOnceWaitOutcome and committed.state == 'denied':
                        with self._lock:
                            self._observed[task_id] = (committed, prompt)
                        return committed
                    if prompt.future.done():
                        result = prompt.future.result()
                        if (type(result) is OwnerOnceClaim and result is committed
                                and not handoff_failed and self._live(prompt)):
                            with self._lock:
                                self._claims[task_id] = (result, prompt)
                            transferred = True
                            return result
                        if type(committed) is OwnerOnceClaim:
                            return self._observe(prompt, 'held', committed.decision_id)
                    remaining = (datetime.fromisoformat(offer.deadline_at)
                                 - datetime.now(UTC)).total_seconds()
                    if remaining <= 0:
                        return (self._observe(prompt, 'held', committed.decision_id)
                                if type(committed) is OwnerOnceClaim else
                                self._observe(prompt, 'timeout'))
                    if not self._live(prompt) or not self._request_live(prompt):
                        return (self._observe(prompt, 'held', committed.decision_id)
                                if type(committed) is OwnerOnceClaim else
                                self._observe(prompt, 'withdrawn'))
                    await asyncio.wait({prompt.future}, timeout=min(0.05, remaining))
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            return self._observe(prompt, 'timeout') if delivered else None
        except Exception:
            # A delivered prompt can end without authority even if its waiter fails.
            return self._observe(prompt, 'withdrawn') if delivered else None
        finally:
            with self._lock:
                prompt.active = False
                if self._pending.get(offer.nonce) is prompt:
                    self._pending.pop(offer.nonce)
            if not transferred:
                self.queue.revoke_owner_once(offer, reason='owner-reply-unavailable')

    def _matched(self, nonce, *, chat_id, user_id, message_id) -> _Prompt | None:
        with self._lock:
            prompt = self._pending.get(nonce) if type(nonce) is str else None
        if (prompt is None or prompt.future.done() or type(chat_id) is not int
                or type(user_id) is not int or type(message_id) is not int
                or chat_id != prompt.source.chat_id or user_id != prompt.source.user_id
                or message_id != prompt.message_id or not self._live(prompt)
                or not self._request_live(prompt)):
            return None
        return prompt

    def pending(self, callback: dict) -> bool:
        try:
            parsed = parse_owner_once_callback_data(callback.get('data'))
            message = callback.get('message') or {}
            return (parsed is not None and self._matched(
                parsed[0], chat_id=(message.get('chat') or {}).get('id'),
                user_id=(callback.get('from') or {}).get('id'),
                message_id=message.get('message_id')) is not None)
        except Exception:
            return False

    def denial_pending(self, *, chat_id, user_id, reply_to_message_id) -> bool:
        """Side-effect-free exact-card selector; the queue still decides authority."""
        if (type(chat_id) is not int or type(user_id) is not int
                or type(reply_to_message_id) is not int or reply_to_message_id <= 0):
            return False
        with self._lock:
            matches = tuple(prompt for prompt in self._pending.values()
                            if prompt.source.chat_id == chat_id
                            and prompt.message_id == reply_to_message_id
                            and prompt.delivered_at is not None)
        return (len(matches) == 1 and matches[0].native_deadline is not None
                and time.monotonic() < matches[0].native_deadline
                and self._matched(matches[0].offer.nonce, chat_id=chat_id,
                                  user_id=user_id,
                                  message_id=reply_to_message_id) is matches[0])

    async def denial_reply(self, reason: str | None, *, chat_id, user_id,
                           message_id, reply_to_message_id, received_at) -> str | None:
        """Apply text only as metadata to a delivered owner's exact rejection CAS."""
        dispatch_task = asyncio.current_task()
        channel = self.coordinator._orch.channels.get('telegram')
        if (type(chat_id) is not int or type(user_id) is not int
                or type(message_id) is not int or message_id <= 0
                or type(reply_to_message_id) is not int or reply_to_message_id <= 0
                or type(received_at) not in (int, float) or not math.isfinite(received_at)
                or channel is None
                or channel._owner_once_denial_fast.get((chat_id, message_id)) is not dispatch_task):
            return None
        try:
            normalize_reason(reason)
        except ValueError:
            return 'invalid_reason'
        with self._lock:
            matches = tuple(prompt for prompt in self._pending.values()
                            if prompt.source.channel is channel
                            and prompt.source.chat_id == chat_id
                            and prompt.message_id == reply_to_message_id
                            and prompt.delivered_at is not None)
        if len(matches) != 1:
            return None
        prompt = matches[0]
        if (prompt.native_deadline is None
                or received_at < prompt.delivered_at
                or received_at >= prompt.native_deadline
                or not self.denial_pending(chat_id=chat_id, user_id=user_id,
                                           reply_to_message_id=reply_to_message_id)):
            return None
        owner = OwnerOnceOwner(prompt.turn.principal_key, 'telegram', chat_id, user_id,
                               reply_to_message_id, prompt.source.generation)

        def current() -> bool:
            return (
                asyncio.current_task() is dispatch_task
                and channel._owner_once_denial_fast.get((chat_id, message_id)) is dispatch_task
                and channel.on_owner_once_denial_reply is self._denial_hook
                and prompt.native_deadline is not None
                and time.monotonic() < prompt.native_deadline
                and self._request_live(prompt) and self._live(prompt)
                and chat_id == prompt.source.chat_id and user_id == prompt.source.user_id
                and reply_to_message_id == prompt.message_id
            )

        try:
            if not self.queue.reject_owner_once(
                prompt.offer, prompt.offer.nonce, authenticated_owner=owner,
                live_check=current, reason=reason,
            ):
                return None
            task = self.queue.get(prompt.offer.task_id)
            durable = self._durable_owner_denial(prompt, task)
            if durable is None:
                return None
            result = OwnerOnceWaitOutcome('denied', prompt.offer.task_id,
                                          prompt.offer.nonce, durable[0])
            with self._lock:
                prompt.committed = result
            if (not self._request_live(prompt)
                    or not await self._wake_confirmed(prompt, result)):
                with self._lock:
                    prompt.handoff_failed = True
                self.queue.revoke_owner_once(prompt.offer, reason='owner-waiter-unavailable')
                self._wake(prompt, None)
                return None
            return 'accepted'
        except BaseException:
            with self._lock:
                prompt.handoff_failed = True
            self.queue.revoke_owner_once(prompt.offer, reason='owner-reply-interrupted')
            self._wake(prompt, None)
            raise

    async def callback(self, nonce, choice, *, chat_id, user_id, message_id) -> str | None:
        prompt = self._matched(nonce, chat_id=chat_id, user_id=user_id, message_id=message_id)
        if prompt is None or choice not in {'once', 'deny'}:
            return None
        owner = OwnerOnceOwner(prompt.turn.principal_key, 'telegram', chat_id, user_id,
                               message_id, prompt.source.generation)
        def current():
            return self._request_live(prompt) and self._live(prompt)

        try:
            if choice == 'deny':
                if not self.queue.reject_owner_once(prompt.offer, nonce, authenticated_owner=owner,
                                                     live_check=current):
                    return None
                task = self.queue.get(prompt.offer.task_id)
                human = task.human_decision if task is not None else None
                if (task is None or task.status != 'rejected' or task.decided_by != 'owner_once'
                        or task.decision != 'owner-deny' or type(human) is not dict
                        or human.get('action') != 'reject' or human.get('by') != 'owner_once'
                        or type(human.get('id')) is not str):
                    return None
                result = OwnerOnceWaitOutcome('denied', prompt.offer.task_id,
                                              prompt.offer.nonce, human['id'])
            else:
                result = self.queue.decide_owner_once(
                    prompt.offer, nonce, choice, authenticated_owner=owner, live_check=current,
                )
                if type(result) is not OwnerOnceClaim:
                    return None
            with self._lock:
                prompt.committed = result
            if (not self._request_live(prompt)
                    or not await self._wake_confirmed(prompt, result)):
                with self._lock:
                    prompt.handoff_failed = True
                self.queue.revoke_owner_once(prompt.offer, reason='owner-waiter-unavailable')
                self._wake(prompt, None)
                return None
            if choice == 'once':   # this yes does not pass through the worker's decision
                note_decision(lambda: self.queue.get(prompt.offer.task_id))
            return 'accepted' if choice == 'once' else 'rejected'
        except BaseException:
            with self._lock:
                prompt.handoff_failed = True
            self.queue.revoke_owner_once(prompt.offer, reason='owner-reply-interrupted')
            self._wake(prompt, None)
            raise

    def claim_current(self, claim: OwnerOnceClaim) -> bool:
        with self._lock:
            bound = self._claims.get(claim.task_id) if type(claim) is OwnerOnceClaim else None
        return bound is not None and bound[0] is claim and self._live(bound[1])

    def release_claim(self, claim: OwnerOnceClaim, *, completed: bool = False) -> None:
        with self._lock:
            bound = self._claims.get(claim.task_id)
            if bound is not None and bound[0] is claim:
                self._claims.pop(claim.task_id)
            else:
                bound = None
        if bound is not None and not completed:
            self.queue.revoke_owner_once(bound[1].offer, reason='owner-execution-withdrawn')

    def stop(self, generation: str) -> None:
        with self._lock:
            for task_id, origin in tuple(self._origins.items()):
                if origin.source.generation == generation:
                    self._origins.pop(task_id)
            prompts = tuple(self._pending.values()) + tuple(p for _, p in self._claims.values())
            for task_id, (_claim, prompt) in tuple(self._claims.items()):
                if prompt.source.generation == generation:
                    self._claims.pop(task_id)
        for prompt in prompts:
            if prompt.source.generation == generation:
                self.queue.revoke_owner_once(prompt.offer, reason='owner-channel-stopped')
                self._wake(prompt, None)
