"""Turn-scoped proof of a successfully completed direct session change."""
from __future__ import annotations

import contextvars
import re

#: The chat commands that move a conversation to another session (H064). ``/new`` alone
#: earns the completion marker a reconnecting client replays (``finish``).
COMMANDS = frozenset({"new", "reset", "undo", "retry", "branch", "compress", "open"})

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


def _valid(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


class SessionTransition:
    def __init__(self) -> None:
        self.session_id: str | None = None
        self.instance_id: str | None = None
        self.command: str | None = None
        self.created_session_id: str | None = None
        self.created_instance_id: str | None = None
        self.closed = False

    def finish(self, actual_session: object) -> dict[str, str] | None:
        if self.closed:
            return None
        self.closed = True
        if self.command == "new" and _valid(self.session_id) and self.session_id == actual_session:
            return {"command": "new", "session_id": self.session_id}
        return None

    def instance(self, actual_session: object) -> str | None:
        return self.instance_id if self.session_id == actual_session else None


_current: contextvars.ContextVar[SessionTransition | None] = contextvars.ContextVar(
    "nerva_session_transition", default=None)


def open_session_transition():
    sink = SessionTransition()
    return sink, _current.set(sink)


def reset_session_transition(token) -> None:
    sink = _current.get()
    if sink is not None:
        sink.closed = True
    _current.reset(token)


def capture_created_session(created: object, instance: object) -> None:
    """Capture the new durable identity before later command awaits can replace it."""
    sink = _current.get()
    if sink is not None and not sink.closed and _valid(created) and _valid(instance):
        sink.created_session_id = created
        sink.created_instance_id = instance


def record_new_session(previous: object, created: object, instance: object = None, *, command: str = "new") -> None:
    """Called only after a governed direct session change has fully succeeded."""
    sink = _current.get()
    if (sink is not None and not sink.closed and _valid(previous) and _valid(created)
            and previous != created and command in COMMANDS):
        sink.session_id = created
        sink.instance_id = (instance if _valid(instance) else sink.created_instance_id
                            if sink.created_session_id == created else None)
        sink.command = command
