"""H392 — a model that answers with nothing is asked again a bounded number of times.

A reply without words and without a tool call is one of two things. When the output limit cut
it, the whole output budget was paid for and spent where nobody can see it: the same request
would end the same way, so it is never repeated. When the model simply stopped, a short nudge
often gets the answer, because the tools have run and their results are in front of it.

:class:`EmptyReplies` is that budget for one answer of one agent. It hangs on the answer's
``turn_retry.TurnRetryState``, so the rounds of a tool loop share it and none counts for itself.
With the owner's fallback list each of its rows is asked once first (``ModelOrder.after_nothing``).
It allows :data:`EMPTY_RETRIES` more calls, half as many when the empty one was expensive, and none

* after two empty replies that are the same (one model, one count of output tokens): it will
  answer nothing however often it is paid for;
* for a model whose last answer ended empty a short while ago, so that a goal, a loop or a job
  that keeps calling does not pay the extra calls every time;
* for a committee of models, where one more call is many;
* when the time left is shorter than the empty call took.

A nudge never runs a tool again, and never leaves the model or the route the answer is on.
"""
from __future__ import annotations

import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from ..log_safe import log_safe
from .repetition_guard import is_truncated_finish
from .tool_protocol import PROVIDER_REJECTED_FINISH

logger = logging.getLogger("jarvis.llm.empty_replies")

EMPTY_RETRIES = 2
#: Prompt and output tokens of one empty call from which only half of the retries are made.
EXPENSIVE_TOKENS = 50_000
#: How long a model whose last answer ended empty is asked once per answer.
REMEMBER_SECONDS = 600.0
_REMEMBERED_MODELS = 256

NUDGE = ("[Nerva: your last reply was empty. Answer the message above now, in words, with what you "
         "already have. Do not repeat a tool call that has a result.]")

CUT_OFF_NOTICE = "reply_cut_off"
CUT_BY_BUDGET_NOTICE = "committee_cut_off"      #: H419: the budget of a committee was the limit

ANSWERED, EMPTY, EXHAUSTED, REFUSED = "answered", "empty", "exhausted", "refused"

#: Models whose last answer ended empty, and when (monotonic). In memory only.
_recent: OrderedDict[tuple[str, str, str], float] = OrderedDict()

#: How the wire said the text reply being generated ended; the list outlives a copied context.
_finish: ContextVar[list | None] = ContextVar("llm_reply_finish", default=None)


@contextmanager
def finish_scope():
    """Collect why each text reply generated inside ended, the last one last."""
    seen: list = []
    token = _finish.set(seen)
    try:
        yield seen
    finally:
        _finish.reset(token)


def note_finish(finish: object) -> None:
    """A backend's finalizer read this finish reason; a no-op outside a scope."""
    seen = _finish.get()
    if seen is not None and isinstance(finish, str) and finish:
        seen.append(finish)


def outcome(text: object, finish: object = None) -> str:
    """What a reply without tool calls is. A failed or refused call has its own fixed text, so
    it counts as answered here: ``turn_retry`` decides about those."""
    from .base import (
        NO_VISIBLE_ANSWER_REPLY,
        OUTPUT_LIMIT_REPLY,
        REFUSED_FINISHES,
        THINKING_EXHAUSTED_REPLY,
    )

    said = text.strip() if isinstance(text, str) else ""
    if said in (THINKING_EXHAUSTED_REPLY, OUTPUT_LIMIT_REPLY):
        return EXHAUSTED
    if said == NO_VISIBLE_ANSWER_REPLY:
        return EMPTY
    if said:
        return ANSWERED
    if finish in REFUSED_FINISHES or finish == PROVIDER_REJECTED_FINISH:
        return REFUSED
    return EXHAUSTED if is_truncated_finish(finish) else EMPTY


def named(text: str, finish: object = None) -> str:
    """*text*, or the sentence that says the output limit was reached when it is blank for that
    reason. Any other blank stays blank: the turn has its own words for it."""
    from .base import OUTPUT_LIMIT_REPLY

    if isinstance(text, str) and not text.strip() and is_truncated_finish(finish):
        return OUTPUT_LIMIT_REPLY
    return text


def tell_cut_off(text: object, finish: object) -> None:
    """A note beside an answer whose words the output limit cut: it may stop anywhere."""
    if isinstance(text, str) and outcome(text) == ANSWERED and is_truncated_finish(finish):
        from ..turn_notices import has_turn_notice, record_turn_notice

        if has_turn_notice(CUT_BY_BUDGET_NOTICE):       # H419: another limit was the lower one, and said so
            return
        record_turn_notice(CUT_OFF_NOTICE, "The model reached its output limit, so this answer may stop early. "
                                           "Ask it to go on, or raise llm.max_tokens.")


def _place_of(backend: Any, model: object) -> tuple[str, str, str]:
    """The model an answer is asked of: the kind of adapter, its address and the model's name."""
    native = getattr(backend, "_backend", backend)
    return type(native).__name__, str(getattr(native, "base_url", "")), str(model)


def with_nudge(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The request's rows with the nudge at their end. It joins a last user row instead of
    following it: some chat templates refuse two user turns in a row."""
    last = rows[-1] if rows else {}
    if last.get("role") == "user" and isinstance(last.get("content"), str):
        return [*rows[:-1], {**last, "content": f"{last['content']}\n\n{NUDGE}"}]
    return [*rows, {"role": "user", "content": NUDGE}]


class EmptyReplies:
    """How often one answer may still be asked again because the model said nothing."""

    def __init__(self, remaining) -> None:
        self._remaining = remaining        # the seconds this answer has left, or None
        self._again, self._allowed = 0, EMPTY_RETRIES
        self._last: tuple | None = None

    def again(self, backend: Any, model: object, *, usage: Any = None, size: int = 0,
              seconds: float = 0.0) -> bool:
        """Whether *model* at *backend*, which has just answered nothing, is worth another call.

        *usage*: what the provider counted for that call; *size*: its estimated prompt where the
        provider counted nothing; *seconds*: how long it took."""
        place = _place_of(backend, model)
        counted = usage is not None and getattr(usage, "reported", False)
        written = usage.output_tokens if counted else None
        tokens = (usage.input_tokens + usage.cache_read + usage.cache_write + usage.output_tokens
                  if counted else size)
        same, self._last = self._last == (place, written), (place, written)
        if tokens >= EXPENSIVE_TOKENS:
            self._allowed = EMPTY_RETRIES // 2         # for the rest of this answer
        left = self._remaining()
        if same:
            why = "it answered the same nothing twice"
        elif _ended_empty_lately(place):
            why = "its last answer ended empty as well"
        elif self._again >= self._allowed:
            why = "the retries are used up"
        elif getattr(getattr(backend, "_backend", backend), "asks_many", False):
            why = "it is a committee of models"
        elif left is not None and left <= seconds:
            why = "the time left is too short"
        else:
            self._again += 1
            logger.info("%s answered with nothing; asking again (%d of %d)",
                        log_safe(place[2], 200), self._again, self._allowed)
            return True
        _remember(place)
        logger.warning("%s answered with nothing; not asked again: %s", log_safe(place[2], 200), why)
        return False

    def answered(self, backend: Any, model: object) -> None:
        """*model* at *backend* wrote words or asked for a tool."""
        self._last = None
        _recent.pop(_place_of(backend, model), None)


class TextAnswer:
    """One text answer (no tool loop) as ``local_fallback.plain_text`` asks about it."""

    def __init__(self, budget: EmptyReplies, stage: Callable[[], bool], finishes: list, size: int) -> None:
        self._budget, self._stage, self._finishes, self._size = budget, stage, finishes, size
        self._began, self._took = time.monotonic(), 0.0
        self.usage: Any = None         # what the provider counted for the call in flight
        self.finish: str | None = None
        self.shown = False             # words of this answer have reached the reader

    def said(self, reply: object, backend: Any, model: object) -> bool:
        """Whether *reply* ends the answer as far as emptiness goes: it has words, it failed, or
        it is blank because the output limit was reached."""
        from .base import is_backend_failure_reply

        now = time.monotonic()
        self._took, self._began = now - self._began, now
        self.finish = self._finishes[-1] if self._finishes else None
        self._finishes.clear()
        kind = outcome(reply, self.finish)
        if kind == ANSWERED and not is_backend_failure_reply(str(reply).lstrip()):
            self._budget.answered(backend, model)
        return kind != EMPTY or self.shown

    def again(self, backend: Any, model: object) -> bool:
        """Ask the same model once more: the budget allows it and the nudge has room."""
        usage, self.usage = self.usage, None
        return (self._budget.again(backend, model, usage=usage, size=self._size, seconds=self._took)
                and self._stage())


def _ended_empty_lately(place: tuple[str, str, str]) -> bool:
    at = _recent.get(place)
    return at is not None and time.monotonic() - at < REMEMBER_SECONDS


def _remember(place: tuple[str, str, str]) -> None:
    _recent.pop(place, None)
    _recent[place] = time.monotonic()
    while len(_recent) > _REMEMBERED_MODELS:
        _recent.popitem(last=False)


__all__ = ["ANSWERED", "EMPTY", "EMPTY_RETRIES", "EXHAUSTED", "EXPENSIVE_TOKENS", "NUDGE", "EmptyReplies",
           "TextAnswer", "finish_scope", "named", "note_finish", "outcome",
           "tell_cut_off", "with_nudge"]
