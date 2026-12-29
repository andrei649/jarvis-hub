"""Which words of a prompt the hub put together are a person's (see ``llm_control``).

A leaf module: the workflow engine marks its steps without importing the Action Kernel, which
may only be loaded under its full name.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

#: What a person wrote of the prompt the hub is about to run: one entry, taken by the first turn.
_own_words: ContextVar[list[str] | None] = ContextVar("llm_control_own_words", default=None)


@contextmanager
def written_by_a_person(words: str) -> Iterator[None]:
    """The hub puts the prompt of the turn run inside together itself, and only *words* of it are a
    person's. The rest (another agent's answer, "Start LM Studio and try again" in a failure, a
    note, the lines of a room) is never read as a command to start or load a model."""
    token = _own_words.set([words])
    try:
        yield
    finally:
        _own_words.reset(token)
