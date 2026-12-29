"""Which saved messages may be shown to a model that could answer from another machine.

A reply is saved under one name, and Jarvis's name also covers a reply that other agents
wrote or took part in. So each reply of a turn records the agents it was made from
(``contributors``), and only a reply that says so, with no strictly local agent among
them, is open. Everything else is held: a reply saved before this record existed, the
output of a command (it may be a recap), a text restored from another Nerva. A question
is open when its own reply is: both are saved with the same mark (``exchange``), because
the next message in the history may answer another question (steps of a workflow run side
by side). One that got no answer (no local model, a stopped turn) is held whoever speaks
next.

A workflow writes a step's question from what earlier steps answered, so after a step
whose reply is not open, everything the same run says is held (``hub_run``, ``run_step``).

The record says who took part, not what the text is about: an agent that repeats
something in its own later reply is not recognised here.
"""

from __future__ import annotations

import re
import secrets
from contextlib import contextmanager
from contextvars import ContextVar

HELD, OPEN, ASKED = 0, 1, 2
MAX_CONTRIBUTORS = 32
_AGENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_EXCHANGE = re.compile(r"[0-9a-f]{16}\Z")


def is_local_only(agent_id: object) -> bool:
    from agents.core.llm.hybrid_router import LOCAL_ONLY_AGENTS

    return isinstance(agent_id, str) and agent_id.strip().lower() in LOCAL_ONLY_AGENTS


def validated_contributors(value: object, role: str) -> list[str] | None:
    """The agents a reply was made from, or ``[]`` on a message the hub put to no agent.
    Anything else is None: not known."""
    if not isinstance(value, list) or len(value) > MAX_CONTRIBUTORS:
        return None
    if any(not isinstance(name, str) or not _AGENT.match(name) for name in value):
        return None
    return list(value) if (role == "assistant") == bool(value) else None


def open_contributors(contributors: object) -> bool:
    return bool(contributors) and not any(is_local_only(name) for name in contributors)


def validated_exchange(value: object, role: str) -> str | None:
    """The mark a question shares with its reply. Anything else is None: not known."""
    known = isinstance(value, str) and role in ("user", "assistant") and _EXCHANGE.match(value)
    return value if known else None


#: The question this turn saved and has not answered yet. Steps that run side by side are
#: tasks of their own, so each has its own.
_ASKED: ContextVar[str | None] = ContextVar("nerva_history_exchange", default=None)


def ask() -> str:
    """The mark for the question about to be saved; :func:`answer` gives it to its reply."""
    mark = secrets.token_hex(8)
    _ASKED.set(mark)
    return mark


def answer() -> str | None:
    """The mark of this turn's question, once: what is saved later in the same turn is not
    its reply."""
    mark = _ASKED.get()
    _ASKED.set(None)
    return mark


class _Run:
    held = False


class _Step:
    open = False


_RUN: ContextVar[_Run | None] = ContextVar("nerva_history_hub_run", default=None)
_STEP: ContextVar[_Step | None] = ContextVar("nerva_history_run_step", default=None)


@contextmanager
def hub_run():
    """One run whose questions the hub writes itself; a run inside another one is part of it."""
    if _RUN.get() is not None:
        yield
        return
    token = _RUN.set(_Run())
    try:
        yield
    finally:
        _RUN.reset(token)


@contextmanager
def run_step():
    """One question of a run. Unless its saved reply was open, what the run says next is held:
    the step may have answered with a command's output, or under Jarvis's name for another."""
    run, step = _RUN.get(), _Step()
    token = _STEP.set(step)
    try:
        yield
    finally:
        _STEP.reset(token)
        if run is not None and not step.open:
            run.held = True


def run_held() -> bool:
    run = _RUN.get()
    return run is not None and run.held


def note_reply(contributors: object) -> None:
    """The reply of the step under way was saved with these *contributors*."""
    step = _STEP.get()
    if step is not None and open_contributors(contributors):
        step.open = True


def disclosure(turn: object) -> int:
    """What one saved turn says by itself: HELD, OPEN, or ASKED (its answer decides)."""
    if not isinstance(turn, dict):
        return HELD
    origin, role = turn.get("foreign_origin"), turn.get("role")
    if origin is not None:
        return HELD if origin == "nerva" else OPEN     # no other product has these agents
    known = validated_contributors(turn.get("contributors"), role) if isinstance(role, str) else None
    if role == "user":
        return OPEN if known == [] else ASKED
    if role == "assistant" and known and open_contributors(known) and not is_local_only(turn.get("agent_id")):
        return OPEN
    return HELD


def exchange_of(turn: object) -> str | None:
    """The mark one saved turn carries (``foreign_origin`` text never has one)."""
    if not isinstance(turn, dict) or turn.get("foreign_origin") is not None:
        return None
    role = turn.get("role")
    return validated_exchange(turn.get("exchange"), role) if isinstance(role, str) else None


def held_turns(turns: list) -> list[bool]:
    """For each turn of one whole saved conversation, whether it is held."""
    said = [disclosure(turn) for turn in turns]
    replies: dict[str, bool] = {}       # the mark -> every reply that has it is open
    for turn, mark in zip(turns, said, strict=True):
        exchange = exchange_of(turn)
        if exchange is not None and turn.get("role") == "assistant":
            replies[exchange] = replies.get(exchange, True) and mark == OPEN
    return [not (mark == OPEN or (mark == ASKED and replies.get(exchange_of(turn), False)))
            for turn, mark in zip(turns, said, strict=True)]
