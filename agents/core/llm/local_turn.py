"""A turn that was given the owner's bank figures is answered by a local model only.

``scope()`` covers one turn, or one workflow run. Reading bank figures calls ``hold()``;
from then on every model choice in that scope is made as for a strictly local agent, and
what the turn wrote is not kept in the conversation, where a later cloud turn would read
it. A turn started inside a held one (a workflow step, a delegated agent) is held too, and
a hold inside a turn also holds what started it, because the reply goes back there.

``llm.bank_figures_cloud_ok`` is the owner's agreement to a cloud model; with it nothing is held.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

from ..env_config import env_flag

CLOUD_OK_SETTING = "llm.bank_figures_cloud_ok"
NOT_KEPT_REPLY = "(A reply about your bank figures. It is not kept in the conversation.)"
NOT_SHOWN_REASON = ("The answer holds bank figures, which are not kept in a conversation, so it cannot be shown "
                    "here. Ask in the chat, or turn on \"Let a cloud model read bank balances and spending\" in "
                    "Settings, LLM: such answers are then kept.")
NOT_KEPT_REQUEST = "(A message carrying your bank figures. It is not kept in the conversation.)"

#: An amount, in case a model's own words open like a failure. The address of the server is none.
_FIGURE, _ADDRESS = re.compile(r"\d[.,]\d|\d{3}"), re.compile(r"\(https?://[^\s)]*\)")


class LocalOnlyText(str):
    """Text gathered for a prompt that only a local model may read."""


class _Hold:
    __slots__ = ("parent", "value")

    def __init__(self, parent: _Hold | None) -> None:
        self.parent = parent
        self.value = False


_HOLD: ContextVar[_Hold | None] = ContextVar("nerva_local_turn", default=None)


@contextmanager
def scope():
    token = _HOLD.set(_Hold(_HOLD.get()))
    try:
        yield
    finally:
        _HOLD.reset(token)


def scoped(method):
    @wraps(method)
    async def call(*args, **kwargs):
        with scope():
            return await method(*args, **kwargs)
    return call


def hold() -> None:
    state = _HOLD.get()
    if state is None:                   # read outside a turn: hold the caller's own context
        state = _Hold(None)
        _HOLD.set(state)
    while state is not None:
        state.value = True
        state = state.parent


def held() -> bool:
    state = _HOLD.get()
    while state is not None:
        if state.value:
            return True
        state = state.parent
    return False


def strict_local() -> bool:
    """The owner's strict-local switch is on, or this turn holds bank figures."""
    return env_flag("JARVIS_STRICT_LOCAL", False) or held()


def storable(text: str) -> str:
    """The request as the conversation keeps it."""
    return NOT_KEPT_REQUEST if held() else text


def kept_reply(reply: str) -> str:
    """The reply as the conversation keeps it. A refusal, or the fixed reply of a model
    server that failed, holds no figures and stays."""
    from .base import is_backend_failure_reply

    if not held() or (is_backend_failure_reply(reply) and not _FIGURE.search(_ADDRESS.sub("", reply))):
        return reply
    return NOT_KEPT_REPLY
