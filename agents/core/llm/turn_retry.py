"""H394 — what one answer does when a model call fails: ask again, or end there.

:func:`provider_errors.classify_failure` names a failure once; the name alone decides here
whether another request can help. A limit the provider lifts within seconds, an overloaded
provider, a server fault and a connection that was never made are asked again after a wait.
Everything else ends the answer at once: a refused key, no credit left, a refused message or a
conversation too long for the model would fail in the same way, and a request that went silent
may still be running and would be paid for twice.

One :class:`TurnRetryState` belongs to one answer of one agent (``Agent.generate_response``),
whatever started it: chat, stream, Telegram, a job, a loop, a sub-agent. It holds every limit,
so no caller counts for itself. The waits it hands out grow with decorrelated jitter, are never
shorter than what the provider asked for (``Retry-After``), and stay under
:data:`MAX_WAIT_SECONDS` each and :data:`MAX_TOTAL_SECONDS` together. A longer ``Retry-After``
is not slept through: the answer ends and says how long it is.

A request is asked again only while nothing of the answer has reached the reader. Each new try
is a whole new request, so the data-handling and rate-limit checks run for it too. A
model server of the owner's own is not waited for; neither is a chosen model with a fallback
list behind it, because the next model in the list is asked at once.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import random
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from ..iteration_budget import active_budget
from .empty_replies import EmptyReplies
from .provider_errors import ProviderFailure, forward_failures, is_local, provider_failure_scope

logger = logging.getLogger("jarvis.llm.turn_retry")

BASE_WAIT_SECONDS = 1.0
MAX_WAIT_SECONDS = 10.0
MAX_TOTAL_SECONDS = 20.0
#: How long past a provider's own ``Retry-After`` the next request goes out, so that the shared
#: 429 guard (``quota``), which holds requests for exactly that long, lets it through.
HOLD_MARGIN_SECONDS = 0.1

#: How many more requests a kind of failure is worth. A kind that is not here is worth none.
RETRIES: dict[str, int] = {"rate_limited": 2, "overloaded": 2, "server_error": 2, "unreachable": 1}

RATE_NOTICE = "provider.rate_limit"


def can_retry(kind: str) -> bool:
    """Whether the same request can succeed later without the owner changing anything."""
    return kind in RETRIES or kind == "idle_timeout"


class TurnRetryState:
    """Every limit on asking again for one answer. *sleep* and *rng* are the clock and the dice."""

    def __init__(self, wall_seconds: float | None = None, *, sleep=None, rng: random.Random | None = None) -> None:
        self.deadline = None if wall_seconds is None else time.monotonic() + wall_seconds
        #: H416: the answer's own budget, which a wait for the owner prolongs.
        self._budget = None if wall_seconds is None else active_budget()
        self.waited = 0.0
        self._sleep, self._rng = sleep, rng or random.Random()  # nosec B311 - jitter, not a secret
        self._used: Counter[tuple] = Counter()
        self._last: dict[tuple, float] = {}
        #: H392: the calls a reply with nothing in it is still worth.
        self.empty = EmptyReplies(self.remaining)

    def remaining(self) -> float | None:
        if self._budget is not None and not self._budget.closed:
            return self._budget.remaining()
        return None if self.deadline is None else self.deadline - time.monotonic()

    def next_delay(self, failure: ProviderFailure) -> float | None:
        """The seconds to wait before the same model is asked again, or None to end here."""
        place = (failure.provider, failure.model)
        if is_local(failure.provider) or self._used[place] >= RETRIES.get(failure.kind, 0):
            return None
        if failure.kind == "unreachable" and not failure.unsent:
            return None
        if failure.kind == "rate_limited" and failure.retry_in is None:
            return None        # no time was named: the shared guard holds this model for a while
        previous = self._last.get(place, BASE_WAIT_SECONDS)
        delay = min(MAX_WAIT_SECONDS, self._rng.uniform(BASE_WAIT_SECONDS, previous * 3))
        if failure.retry_in is not None:
            delay = max(delay, failure.retry_in + HOLD_MARGIN_SECONDS)
        left = self.remaining()
        if (delay > MAX_WAIT_SECONDS + HOLD_MARGIN_SECONDS or self.waited + delay > MAX_TOTAL_SECONDS
                or (left is not None and delay >= left / 2)):
            return None
        self._used[place] += 1
        self._last[place] = delay
        self.waited += delay
        return delay

    def answered(self, failure: ProviderFailure) -> None:
        """The model answered: a later round of the same answer starts counting afresh. The
        total wait does not start afresh."""
        self._used.pop((failure.provider, failure.model), None)
        self._last.pop((failure.provider, failure.model), None)

    async def wait(self, seconds: float) -> None:
        await (self._sleep or asyncio.sleep)(seconds)


_STATE: ContextVar[TurnRetryState | None] = ContextVar("turn_retry_state", default=None)


@contextmanager
def answer_retries(wall_seconds: float | None = None):
    """Around one agent's whole answer: its model calls may be asked again."""
    state = TurnRetryState(wall_seconds)
    token = _STATE.set(state)
    try:
        yield state
    finally:
        _STATE.reset(token)


def turn_seconds_left() -> float | None:
    """How much of this answer's own time limit is left, or None without one."""
    state = _STATE.get()
    return None if state is None else state.remaining()


def empty_replies() -> EmptyReplies:
    """This answer's budget for replies with nothing in them (H392); outside an answer, one of its own."""
    state = _STATE.get()
    return TurnRetryState().empty if state is None else state.empty


async def ask(send: Callable[[Any], Awaitable[Any]], *, emit=None, backend=None) -> Any:
    """``await send(emit)``, again after a wait when the failure is worth it.

    *send* makes one model call and answers its reply (a text or a ``ToolTurn``). *emit* is the
    reader's token callback; it is given a stand-in that holds the fixed text of a failed call
    until no other try is coming, so a reader never sees a failure that was repaired.
    """
    from .base import is_backend_failure_reply

    state = _STATE.get()
    if state is None or getattr(getattr(backend, "_backend", backend), "asks_many", False):
        return await send(emit)
    noticed = _rate_notice_present()
    before: ProviderFailure | None = None
    while True:
        held: list = []
        failures: list = []
        started = False

        async def pass_on(piece, notes=failures, waiting=held):
            nonlocal started
            # An adapter hands over its fixed failure text in one piece, after it noted the failure.
            if notes and not started and is_backend_failure_reply(str(piece).lstrip()):
                waiting.append(piece)
                return
            started = True
            await _deliver(emit, piece)

        try:
            with provider_failure_scope(failures):
                reply = await send(None if emit is None else pass_on)
        except BaseException:      # what the call noted still belongs to the scope outside
            forward_failures(failures)
            raise
        text = reply if isinstance(reply, str) else getattr(reply, "content", "")
        failed = (bool(failures) and not started and not getattr(reply, "tool_calls", ())
                  and is_backend_failure_reply(str(text or "").lstrip()))
        delay = state.next_delay(failures[-1]) if failed else None
        if delay is not None:
            before = failures[-1]
            logger.info("%s; asking again in %.1f s", before.message(), delay)
            await state.wait(delay)
            continue
        forward_failures(failures)
        for piece in held:
            await _deliver(emit, piece)
        if before is not None and not failed:
            state.answered(before)
            if not noticed:
                _drop_rate_notice()     # it told the reader to try again later; the reply is here
        return reply


@contextmanager
def noted_failures():
    """The failed calls of one agent's answer, for :func:`report_failure`. The scope outside
    gets them too, also when the answer is stopped or raises."""
    failures: list = []
    try:
        with provider_failure_scope(failures):
            yield failures
    finally:
        forward_failures(failures)


def report_failure(failures, reply) -> None:
    """At the end of an agent's answer: when *reply* is a failed call's fixed text, the last
    call noted in *failures* is what the turn tells the reader."""
    from ..turn_outcome import record_failed_call
    from .base import is_backend_failure_reply

    if failures and isinstance(reply, str) and is_backend_failure_reply(reply.lstrip()):
        record_failed_call(failures[-1])


async def _deliver(emit, piece) -> None:
    result = emit(piece)
    if inspect.isawaitable(result):
        await result


def _rate_notice_present() -> bool:
    from ..turn_notices import has_turn_notice

    return has_turn_notice(RATE_NOTICE)


def _drop_rate_notice() -> None:
    from ..turn_notices import drop_turn_notice

    drop_turn_notice(RATE_NOTICE)


__all__ = ["RETRIES", "TurnRetryState", "answer_retries", "ask", "can_retry", "empty_replies", "noted_failures",
           "report_failure", "turn_seconds_left"]
