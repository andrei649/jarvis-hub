"""Stop queued or running turns in ``/chat`` and ``/chat/stream`` for their caller.

A turn registers before waiting for its session lease, under the
**credential that started it** (:func:`agents.core.routers.chat_pending.http_actor`, a
hash of the token, browser session or localhost peer — never a name the request
carries). ``POST /chat/interrupt`` cancels only the turns registered under the
caller's own credential that match the supplied session or the exact
turn id its client chose and sent in the ``X-Nerva-Turn-Id`` header
(the first turn of a chat has no session id the client knows yet). A request that
names neither stops nothing. Another credential's turn is not found, not refused, so
a caller cannot even learn that it exists. The owner finds every turn, as with ``/stop``:
a reply that was started at the desk can be stopped from the phone (H236).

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
from collections.abc import Callable, Iterable, Iterator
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
    #: The channel it answers on, when a channel started it.
    surface: str = ""
    interrupted: bool = False
    interrupt_consumed: bool = False
    #: It holds its conversation's lease. Before that it only waits behind another turn.
    began: bool = False
    #: Who wrote the message it answers, as its surface names people; "" when it names none.
    asker: str = ""
    #: The conversation its reply goes to, when that is no longer *session_id* (a ``/retry``).
    moved_to: str = ""

    @property
    def sessions(self) -> set[str]:
        """The conversations a Stop finds it by, and holds."""
        return {self.session_id, self.moved_to} - {""}


_live: dict[str, set[LiveTurn]] = {}


class TurnIdInUse(ValueError):
    """The actor already has a live request with this client-chosen id."""


def register(actor: str | None, session_id: str | None, turn_id: str | None = None, *,
             surface: str = "") -> LiveTurn | None:
    task = asyncio.current_task()
    if not actor or task is None:
        return None
    clean_id = turn_id_from(turn_id)
    turns = _live.setdefault(actor, set())
    if clean_id is not None and any(turn.turn_id == clean_id for turn in turns):
        raise TurnIdInUse("turn_id_in_use")
    turn = LiveTurn(actor, str(session_id or ""), task, clean_id, surface)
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


def moved(session_id: str) -> None:
    """H060: the current task's turn goes on in *session_id*. A window that still names the
    conversation it left finds it too."""
    task = asyncio.current_task()
    for turns in _live.values():
        for turn in turns:
            if turn.task is task:
                turn.moved_to = str(session_id or "")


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
    return len(_cancel(matching(actor, session_id, turn_id)))


def matching(actor: str | None, session_id: str | None = None, turn_id: str | None = None, *,
             owner: bool = False) -> list[LiveTurn]:
    """*actor*'s turns that :func:`interrupt` would stop; for the *owner*, those of every credential."""
    if not actor or (session_id is None and turn_id is None):
        return []
    mine = tuple(_live.get(actor, ())) if not owner else tuple(turn for turns in _live.values() for turn in turns)
    return [turn for turn in mine
            if (session_id is None or session_id in turn.sessions)
            and (turn_id is None or turn.turn_id == turn_id) and _stoppable(turn)]


def _stoppable(turn: LiveTurn) -> bool:
    return not turn.task.done() and not turn.interrupted


def _cancel(turns: list[LiveTurn]) -> list[LiveTurn]:
    for turn in turns:
        turn.interrupted = True
        turn.task.cancel()
    return turns


def stop_and_hold(turns: list[LiveTurn], pause: Callable[[str], bool], *, named: bool) -> tuple[int, bool]:
    """H060 — stop *turns* and hold what comes after them: ``(how many stopped, held)``.

    *pause* writes the hold for a conversation. It runs before the cancel, so a message
    already waiting behind the stopped turn finds it, and is left to be held: cancelling it
    too would lose its words. A caller that *named* one message which still waits takes that
    message back, and pauses nothing."""
    began = [turn for turn in turns if turn.began]
    if not turns or (named and not began):
        return len(_cancel(turns)), False
    paused = [pause(session) for session in set().union(*(turn.sessions for turn in turns))]     # every one
    held = all(paused)
    # Nothing holds a waiting message where the pause did not take: it is stopped as before.
    return len(_cancel(turns if not held else began)), held


def in_conversations(sessions: Iterable[str]) -> list[LiveTurn]:
    """Every turn on one of *sessions*, whoever started it: for the owner's own ``/stop``."""
    wanted, current = set(sessions), asyncio.current_task()
    return [turn for turns in tuple(_live.values()) for turn in tuple(turns)
            if turn.sessions & wanted and turn.task is not current and _stoppable(turn)]


def answering(session: str) -> list[LiveTurn]:
    """H683 — the turns whose answer is being written in *session*. One that still waits for its
    place is none of them: a ``/cancel`` ends what runs and leaves what comes after it."""
    return [turn for turn in in_conversations([session]) if turn.began]


def stop(turns: list[LiveTurn]) -> int:
    """End *turns* and nothing else: their conversation is not paused."""
    return len(_cancel(turns))


def stop_on(surface: str) -> list[LiveTurn]:
    """Stop the turns that answer on *surface*, for a channel with one place and one person at a time
    (the hub's loudspeaker, H611). Those stopped."""
    return _cancel([turn for turns in tuple(_live.values()) for turn in tuple(turns)
                    if surface and turn.surface == surface and _stoppable(turn)])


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
