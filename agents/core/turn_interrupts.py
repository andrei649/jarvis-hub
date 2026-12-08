"""Stop queued or running turns in ``/chat`` and ``/chat/stream`` for their caller.

A turn registers before waiting for its session lease, under the
**credential that started it** (:func:`agents.core.routers.chat_pending.http_actor`, a
hash of the token, browser session or localhost peer — never a name the request
carries). ``POST /chat/interrupt`` cancels only the turns registered under the
caller's own credential that match the supplied session or the exact
turn id its client chose and sent in the ``X-Nerva-Turn-Id`` header
(the first turn of a chat has no session id the client knows yet). A request that
names neither stops nothing. Another credential's turn is not found, not refused, so
a caller cannot even learn that it exists.

Cancelling is the same thing the hub already does when the HTTP client goes away
(``http_chat_binding``'s disconnect watcher, ``/chat/stream``'s runner): the turn's
task is cancelled where it awaits. What this adds is that the turn ends with a reply,
:data:`INTERRUPTED_REPLY`, and a ``turn_interrupted`` notice, instead of a dropped
connection — and the turn's own ``finally`` blocks (approvals sink, lease, principal)
run exactly as on any other exit. Nothing here can approve, execute or bypass anything:
it only stops work that its caller started.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

INTERRUPTED_REPLY = "Interrupted. Nothing more was done for this message."
NOTICE_CODE = "turn_interrupted"
NOTICE_TEXT = ("You stopped this turn. A step that was already running may still finish; "
               "nothing after it was started.")

#: The client-chosen id of one ``POST /chat`` turn (header ``X-Nerva-Turn-Id``).
TURN_ID_HEADER = "x-nerva-turn-id"
TURN_ID_PATTERN = r"^[0-9a-f]{32}$"
_TURN_ID = re.compile(TURN_ID_PATTERN)


def turn_id_from(value: object) -> str | None:
    """A well-formed client turn id, or None (anything else is ignored, never an error)."""
    return value if isinstance(value, str) and _TURN_ID.match(value) else None


@dataclass(eq=False)
class LiveTurn:
    actor: str
    session_id: str
    task: asyncio.Task
    turn_id: str | None = None
    interrupted: bool = False
    interrupt_consumed: bool = False


_live: dict[str, set[LiveTurn]] = {}


class TurnIdInUse(ValueError):
    """The actor already has a live request with this client-chosen id."""


def register(actor: str | None, session_id: str | None, turn_id: str | None = None) -> LiveTurn | None:
    task = asyncio.current_task()
    if not actor or task is None:
        return None
    clean_id = turn_id_from(turn_id)
    turns = _live.setdefault(actor, set())
    if clean_id is not None and any(turn.turn_id == clean_id for turn in turns):
        raise TurnIdInUse("turn_id_in_use")
    turn = LiveTurn(actor, str(session_id or ""), task, clean_id)
    turns.add(turn)
    return turn


def unregister(turn: LiveTurn | None) -> None:
    if turn is None:
        return
    turns = _live.get(turn.actor)
    if turns is not None:
        turns.discard(turn)
        if not turns:
            del _live[turn.actor]


@contextmanager
def track(actor: str | None, session_id: str | None,
          turn_id: str | None = None) -> Iterator[LiveTurn | None]:
    """Register the current task as *actor*'s running turn for the block's duration.

    ``actor`` None (no credential could be derived) registers nothing: such a turn
    cannot be interrupted over HTTP, only by disconnecting."""
    turn = register(actor, session_id, turn_id)
    try:
        yield turn
    finally:
        unregister(turn)


def interrupt(actor: str | None, session_id: str | None = None, turn_id: str | None = None) -> int:
    """Cancel *actor*'s running turns that match every name given (*session_id*,
    *turn_id*); how many. Naming neither stops nothing: there is no "stop them all"."""
    if not actor or (session_id is None and turn_id is None):
        return 0
    stopped = 0
    for turn in tuple(_live.get(actor, ())):
        if session_id is not None and turn.session_id != session_id:
            continue
        if turn_id is not None and turn.turn_id != turn_id:
            continue
        if turn.task.done() or turn.interrupted:
            continue
        turn.interrupted = True
        turn.task.cancel()
        stopped += 1
    return stopped


def running(actor: str | None) -> int:
    """How many turns *actor* has running (for tests and diagnostics)."""
    return len(_live.get(actor or "", ()))


def absorb(turn: LiveTurn | None) -> bool:
    """Whether a CancelledError the turn just raised is this module's interrupt.

    When it is, the task's cancel request is withdrawn (``uncancel``) so the web door
    can answer normally; a cancel from anywhere else (a disconnect, shutdown) is not
    absorbed and keeps propagating."""
    if turn is None or not turn.interrupted or turn.interrupt_consumed:
        return False
    task = asyncio.current_task()
    if task is None or task is not turn.task or task.cancelling() != 1:
        return False
    task.uncancel()
    # A later disconnect, erasure or shutdown can cancel the interrupted reply
    # while it waits for buffer space. Only the original Stop is recoverable.
    turn.interrupt_consumed = True
    return True
