"""H061 — how many conversations run at once, who owns a running one, and what an idle
one keeps in memory.

The parts, and where each one's state lives:

- :class:`SessionState` is a session's turn lease (it *is* the lock in
  ``Orchestrator._turn_leases``) with what belongs to it: ``generation`` counts the turns
  that ever took it, for as long as the hub keeps the entry; ``run`` is the turn that holds
  it now, and is None between turns.
- :class:`TurnRun` is one turn, from its first lease or place to its last: the sessions it
  holds (a channel turn holds its route's key and its session's), its place under the cap,
  the tasks inside it, and when it last moved. A context that is not, or no longer, a holder of a session does not own it:
  a task that outlived its turn takes its own lease, and one left behind by a turn that was
  ended may not write to a conversation (:class:`TurnAbandoned`) nor, when the sweep ended
  it, call a tool.
- :class:`SlotGate` is the hub-wide cap, ``sessions.max_concurrent_sessions``. A place is
  counted in the same step that checks for one, so a burst cannot overshoot it. A turn asks
  for its place after it has its session's lease, so several messages in one chat take one
  place, not one each; whoever waits is served in order, for no longer than the lease wait.
  A caller that takes no lease (a webhook, a room, MCP, a workflow step) gets its place from
  ``Orchestrator.handle_input`` itself (:func:`place`); a turn inside a turn shares the
  place. Two kinds of text need none: a command answered without a model
  (``commands.control_command_name``), so the owner can stop or inspect a full hub, and
  ``/btw``, which has :data:`SIDE_QUESTION_PLACES` of its own because it is asked while the
  main turn runs.
- What an idle conversation keeps in memory is its loaded transcript
  (``ConversationMemory``); the agents themselves hold nothing per conversation.
  :func:`sweep` lets the longest unused go when memory is short, and past
  :data:`WARM_SESSION_LIMIT` in any case. A transcript leaves only when the copy on disk
  reads back identical, and the next read or message brings it back, so the prompt built
  from it does not change.

:func:`sweep` runs every minute (the scheduler's ``session-sweep`` job).
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import math
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from time import monotonic
from typing import Any

logger = logging.getLogger("jarvis.sessions")

CAP_SETTING = "sessions.max_concurrent_sessions"
#: Above the Telegram adapter's eight chat lanes, so a burst there leaves room for the HUD.
DEFAULT_CAP = 12
MAX_CAP = 256
#: ``/btw`` questions answered at the same time, beside the cap.
SIDE_QUESTION_PLACES = 2
STALE_SETTING = "sessions.stale_turn_seconds"
DEFAULT_STALE_SECONDS = 1800
MIN_STALE_SECONDS = 60
MAX_STALE_SECONDS = 86_400

#: Transcripts kept loaded when memory is not short.
WARM_SESSION_LIMIT = 128
#: At elevated memory only a conversation unused this long is let go; at critical, any idle one.
WARM_IDLE_SECONDS = 300.0
#: The sweep reads memory again when the pressure watch's last sample is older than this.
PRESSURE_MAX_AGE_SECONDS = 30.0

TURN_CAPACITY_REPLY = (
    "I'm already working on as many conversations as I can handle at once — "
    "send that again in a moment."
)
TURN_STALLED_REPLY = (
    "I stopped working on that message: it had made no progress for too long. A step that "
    "was already running may still finish, so check what changed before you send it again."
)


class TurnStopped(RuntimeError):
    """The sweep ended this turn (no progress); raised out of the turn's lease."""


class TurnAbandoned(RuntimeError):
    """Work left behind by a turn that was ended no longer owns its conversation."""


_run: contextvars.ContextVar[TurnRun | None] = contextvars.ContextVar("nerva_turn_run", default=None)
_leases: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar("nerva_turn_leases", default=frozenset())
_refused_for_capacity: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "nerva_turn_refused_for_capacity", default=False)


class SessionState(asyncio.Lock):
    """One session's turn lease, the turn holding it and how many held it before."""

    def __init__(self) -> None:
        super().__init__()
        self.generation = 0
        self.run: TurnRun | None = None


class TurnRun:
    """One running turn: the sessions it holds, its place, its last sign of progress."""

    def __init__(self, surface: str, holders: dict[int, TurnRun], *, gate: SlotGate | None = None,
                 beside: bool = False) -> None:
        self.surface = surface
        self.session_id = ""
        self.started_at = time.time()
        self.progress_at = monotonic()
        self.task = asyncio.current_task()
        #: A side question: it holds no conversation and none of the cap's places.
        self.beside = beside
        #: Ended by the sweep; ``abandoned`` is also set when a cancel ended the turn.
        self.stopped = False
        self.abandoned = False
        self._gate = gate
        self._holders = holders
        #: The task of every lease and nested turn still open. The turn lasts as long as any
        #: of them, so a step it left running keeps the place it runs in.
        self._inside: list[asyncio.Task | None] = []
        self._held: dict[str, tuple[SessionState, int]] = {}
        self._took: set[str] = set()

    def enter(self) -> asyncio.Task | None:
        """One more part of the turn begins; pass the result to :meth:`leave`."""
        task = asyncio.current_task()
        self._inside.append(task)
        self._holders[id(self)] = self
        return task

    def leave(self, task: asyncio.Task | None) -> None:
        self._inside.remove(task)
        if not self._inside:
            self._close()

    def _close(self) -> None:
        self._holders.pop(id(self), None)
        if self._gate is not None:
            gate, self._gate = self._gate, None
            gate.release()

    def runs_on(self, key: str) -> None:
        """The conversation this turn is about, whether or not it holds the lease."""
        self._took.add(key)
        self.session_id = key
        self.progress_at = monotonic()

    def hold(self, key: str, state: SessionState) -> None:
        state.generation += 1
        state.run = self
        self._held[key] = (state, state.generation)
        self.runs_on(key)

    def owns(self, key: str) -> bool:
        """Whether this turn still holds *key*'s lease: the same holder, the same generation."""
        held = self._held.get(key)
        return held is not None and held[0].run is self and held[0].generation == held[1]

    @property
    def live(self) -> bool:
        return bool(self._inside) and not self.stopped

    @property
    def placed(self) -> bool:
        return self._gate is not None

    def take(self, gate: SlotGate) -> None:
        """A turn that began without a place got one from *gate*."""
        self._gate = gate

    def let_go(self, key: str) -> None:
        """Release *key*'s lease if this turn still owns it."""
        owned = self.owns(key)
        held = self._held.pop(key, None)
        if owned:
            held[0].run = None
            held[0].release()

    def stop(self) -> None:
        """End the turn from outside: it owns nothing from here on, and its tasks are cancelled."""
        self.stopped = self.abandoned = True
        for key in list(self._held):
            self.let_go(key)
        self._close()
        for task in {task for task in self._inside if task is not None}:
            if not task.done():
                task.cancel()

    def absorb_stop(self) -> bool:
        """Whether the sweep ended this turn and nobody else is cancelling its task: its
        cancel is taken back, so the task that ran the turn (a channel's worker, say) goes on
        and can tell the sender. A disconnect or a shutdown at the same time stays a cancel."""
        if not self.stopped or self.task is None or asyncio.current_task() is not self.task \
                or self.task.cancelling() != 1:
            return False
        self.task.uncancel()
        return True

    @contextmanager
    def ending(self) -> Iterator[None]:
        """Around the outermost part of the turn: a turn the sweep ended leaves it as
        :class:`TurnStopped`, a cancelled one is marked abandoned."""
        try:
            yield
            if self.absorb_stop():          # ended, and the body swallowed the cancel
                raise TurnStopped(TURN_STALLED_REPLY)
        except BaseException as exc:
            if self.absorb_stop():
                raise TurnStopped(TURN_STALLED_REPLY) from None
            if isinstance(exc, asyncio.CancelledError):
                self.abandoned = True
            raise


def bind_lease(run: TurnRun, key: str) -> tuple[contextvars.Token, contextvars.Token]:
    """Mark this context, and what it starts from here on, as *run* holding *key*."""
    return _bind(run, {key})


def _bind(run: TurnRun, keys: set[str]) -> tuple[contextvars.Token, contextvars.Token]:
    held = _leases.get() if _run.get() is run else frozenset()
    return _run.set(run), _leases.set(held | keys)


def reset_lease(tokens: tuple[contextvars.Token, contextvars.Token]) -> None:
    _run.reset(tokens[0])
    _leases.reset(tokens[1])


def outside_any_turn() -> contextvars.Context:
    """A copy of this context that belongs to no turn, for work a turn sets off but that is
    not part of it (a scheduler's jobs)."""
    context = contextvars.copy_context()
    for variable, outside in ((_run, None), (_leases, frozenset()), (_refused_for_capacity, False),
                              (_control_task, None)):
        context.run(variable.set, outside)
    return context


def holds(key: str) -> bool:
    """Whether this context took *key*'s lease, or was started inside it, and the turn still
    owns it. Two steps of one turn that run side by side do not share a lease either took."""
    run = _run.get()
    return run is not None and key in _leases.get() and run.owns(key)


def run_abandoned(session_id: str) -> bool:
    """Whether this context was left behind by a turn on *session_id* that was ended, or
    cancelled, before it finished."""
    run = _run.get()
    return run is not None and run.abandoned and session_id in run._took


def run_stopped() -> bool:
    """Whether this context belongs to a turn the sweep ended."""
    run = _run.get()
    return run is not None and run.stopped


def note_turn_progress() -> None:
    """A token, a tool event, a wait for the owner's answer: the turn is moving."""
    run = _run.get()
    if run is not None:
        run.progress_at = monotonic()


class SlotGate:
    """Places for running turns, first come first served, under a cap read when needed."""

    def __init__(self, cap: Callable[[], int]) -> None:
        self._cap = cap
        self.running = 0
        self._waiting: deque[asyncio.Future] = deque()

    def claim_now(self) -> bool:
        if self._waiting or self.running >= self._cap():
            return False
        self.running += 1
        return True

    async def claim(self, timeout: float) -> bool:
        if self.claim_now():
            return True
        place = asyncio.get_running_loop().create_future()
        self._waiting.append(place)
        try:
            await asyncio.wait({place}, timeout=timeout)
            return place.done()
        except BaseException:
            if place.done():          # handed over just as the wait was cancelled
                self.release()
            raise
        finally:
            if place in self._waiting:
                self._waiting.remove(place)

    def release(self) -> None:
        self.running -= 1
        self.hand_over()

    def hand_over(self) -> None:
        """Give free places to whoever waits (also after the owner raised the cap)."""
        while self._waiting and self.running < self._cap():
            self.running += 1
            self._waiting.popleft().set_result(None)


def _setting(orch: Any, key: str, default: Any) -> Any:
    try:
        return orch.get_setting(key, default)
    except Exception:   # a bare stand-in, or settings that cannot be read: the bound stays
        return default


def cap(orch: Any) -> int:
    """How many turns may run at once. Anything but a whole number in range is the default."""
    value = _setting(orch, CAP_SETTING, DEFAULT_CAP)
    return value if type(value) is int and 1 <= value <= MAX_CAP else DEFAULT_CAP


def gate_for(orch: Any) -> SlotGate:
    gate = orch.__dict__.get("_turn_gate")
    if gate is None:
        gate = orch.__dict__["_turn_gate"] = SlotGate(lambda: cap(orch))
    return gate


def _side_gate(orch: Any) -> SlotGate:
    gate = orch.__dict__.get("_side_question_gate")
    if gate is None:
        gate = orch.__dict__["_side_question_gate"] = SlotGate(lambda: SIDE_QUESTION_PLACES)
    return gate


def _is_control(orch: Any, text: Any) -> bool:
    """Whether this hub's own command registry answers *text*, without a model."""
    from .commands import CommandRegistry, control_command_name

    registry = getattr(orch, "commands", None)
    name = control_command_name(text) if isinstance(registry, CommandRegistry) else None
    return name is not None and registry.get(name) is not None


#: The task that is about to take a lease for a control command. Not a plain flag: what the
#: command starts copies this context, and must not inherit the exemption.
_control_task: contextvars.ContextVar[asyncio.Task | None] = contextvars.ContextVar(
    "nerva_control_command_task", default=None)


@contextmanager
def speaking(orch: Any, text: Any) -> Iterator[None]:
    """Around the entry of one message: a control command's leases take no place."""
    token = _control_task.set(asyncio.current_task() if _is_control(orch, text) else None)
    try:
        yield
    finally:
        _control_task.reset(token)


def needs_place() -> bool:
    """Whether a first lease taken here counts under the cap."""
    task = _control_task.get()
    return task is None or task is not asyncio.current_task()


def enclosing_run() -> TurnRun | None:
    """The running turn this context is part of. Not one that is over, and not a control
    command's when this is a task the command started: that work needs a place of its own."""
    run = _run.get()
    if run is None or not run.live or (not run.placed and run.task is not asyncio.current_task()):
        return None
    return run


@asynccontextmanager
async def place(orch: Any, text: Any, *, surface: str, session_id: str | None = None) -> AsyncIterator[bool]:
    """A place under the cap for one turn that may have no lease: yields True once it has
    one, False when the hub stayed full for as long as a message waits. Inside a running
    turn it is that turn's place. Leaving it raises :class:`TurnStopped` when the sweep ended
    the turn."""
    run = enclosing_run()
    outermost = run is None
    if run is None or not run.placed:
        if _is_control(orch, text):
            yield True
            return
        from .commands import side_question_command_name

        beside = side_question_command_name(text) is not None
        gate = _side_gate(orch) if beside else gate_for(orch)
        from .orchestrator import _TURN_LEASE_MAX_WAIT_SECONDS

        note_refusal(capacity=False)
        if not await gate.claim(getattr(orch, "_turn_lease_max_wait", _TURN_LEASE_MAX_WAIT_SECONDS)):
            logger.warning("a %s turn found no free place on this hub and was answered busy", surface)
            note_refusal(capacity=True)
            yield False
            return
        if run is None:
            run = TurnRun(surface, orch.__dict__.setdefault("_turn_holders", {}), gate=gate, beside=beside)
        else:
            run.take(gate)
    inside = run.enter()
    if outermost:
        key = getattr(orch, "_lease_key", None)
        run.runs_on(str(key(session_id) if callable(key) else session_id))
    tokens = _bind(run, set())
    try:
        if outermost:
            with run.ending():
                yield True
        else:
            yield True
    finally:
        reset_lease(tokens)
        run.leave(inside)


def nothing_sent(reply: Any) -> bool:
    """Whether *reply* is the hub's refusal: the model set for the turn cannot answer (H076),
    or the agent it names is turned off (H260)."""
    from .llm.base import NOTHING_SENT_PREFIX

    return isinstance(reply, str) and reply.startswith(NOTHING_SENT_PREFIX)


#: What the hub writes for an agent whose call raised or ran out of time.
_AGENT_FAILED = re.compile(r"\[[a-z][a-z0-9_-]{0,63} (?:error: |timeout[]:])")


def not_answered(reply: Any) -> bool:
    """Whether *reply* says that the turn never ran (the hub was full, or refused it:
    :func:`nothing_sent`), was ended, or got no answer from its model (H277): for a caller that
    would take the text for a result."""
    from .channels.outbound_safety import EMPTY_TURN_REPLY
    from .llm.base import is_backend_failure_reply

    return isinstance(reply, str) and (reply in (TURN_CAPACITY_REPLY, TURN_STALLED_REPLY, EMPTY_TURN_REPLY)
                                       or is_backend_failure_reply(reply) or _AGENT_FAILED.match(reply) is not None)


def stale_after(orch: Any) -> float | None:
    """Seconds without progress after which a turn is ended, or None when switched off.

    Never shorter than one model call may take: a call that sends no tokens (a local model
    reading a long prompt) shows nothing until it answers or its own timeout ends it."""
    value = _setting(orch, STALE_SETTING, DEFAULT_STALE_SECONDS)
    if type(value) in (int, float) and value == 0:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) \
            or not MIN_STALE_SECONDS <= value <= MAX_STALE_SECONDS:
        value = DEFAULT_STALE_SECONDS
    longest = getattr(orch, "longest_model_call_seconds", None)
    return max(float(value), longest() + MIN_STALE_SECONDS) if callable(longest) else float(value)


def note_refusal(*, capacity: bool) -> None:
    """Why the lease this context just asked for was refused (read by :func:`refusal_reply`)."""
    _refused_for_capacity.set(capacity)


def refusal_reply(busy: str) -> str:
    """What to answer after a refused lease: *busy* (this conversation's own previous message
    is still running), or that the hub is at its cap."""
    return TURN_CAPACITY_REPLY if _refused_for_capacity.get() else busy


# ── the sweep ─────────────────────────────────────────────────────────────────────


def _stop_stalled(orch: Any) -> int:
    limit = stale_after(orch)
    if limit is None:
        return 0
    now = monotonic()
    stalled = [run for run in list(orch.__dict__.get("_turn_holders", {}).values())
               if now - run.progress_at >= limit]
    for run in stalled:
        logger.warning("a %s turn made no progress for %.0f s and was ended; its conversation is free again",
                       run.surface, now - run.progress_at)
        run.stop()
    return len(stalled)


def _idle(orch: Any, *keys: Any) -> bool:
    table = orch.__dict__.get("_turn_leases", {})
    return not any(str(key) in table and table[str(key)].locked() for key in keys)


async def _release_transcript(orch: Any, sid: str) -> bool:
    """Drop one idle transcript, holding its lease so that no turn starts on it meanwhile."""
    table = orch.__dict__.setdefault("_turn_leases", {})
    state = table.setdefault(sid, SessionState())
    if state.locked():
        return False
    await state.acquire()          # free, so this does not suspend
    try:
        return await orch.memory.conversation.evict(sid)
    finally:
        state.release()


async def _reap_ended_routes(orch: Any) -> int:
    """Forget a chat's session whose durable route row was ended (retired by another
    process, or removed) while this hub still held it."""
    service = orch.__dict__.get("_channel_lifecycle")
    if service is None or service.closed:
        return 0
    routes = orch._channel_sessions
    reaped = 0
    for base, sid in list(routes.items()):
        if not _idle(orch, base, sid):
            continue
        ended = not (await asyncio.to_thread(service.store.state, base)).active
        if not ended or routes.get(base) != sid or not _idle(orch, base, sid):
            continue
        del routes[base]
        reaped += 1
        await _release_transcript(orch, sid)
    return reaped


async def _trim_transcripts(orch: Any) -> int:
    from . import resource_pressure

    conversation = getattr(getattr(orch, "memory", None), "conversation", None)
    if not hasattr(conversation, "evict"):
        return 0
    monitor = resource_pressure.monitor()
    await asyncio.to_thread(monitor.fresh, PRESSURE_MAX_AGE_SECONDS)
    level = monitor.memory.level
    now = monotonic()
    warm = sorted((conversation.last_used.get(sid, 0.0), sid) for sid in conversation.sessions)
    excess = len(warm) - WARM_SESSION_LIMIT
    min_idle = {0: math.inf, 1: WARM_IDLE_SECONDS}.get(level, 0.0)
    # The chat that spoke last is the likeliest to speak next.
    spoke = {sid: at for sid, at in orch.__dict__.get("_turn_finished_at", {}).items() if sid in conversation.sessions}
    in_use = {orch.__dict__.get("_session_id_default"), conversation.current_session_id,
              max(spoke, key=spoke.__getitem__, default=None)}
    evicted = 0
    for used, sid in warm:
        if sid in in_use or (excess - evicted <= 0 and now - used < min_idle):
            continue
        evicted += await _release_transcript(orch, sid)
    if evicted:
        logger.info("%d idle conversation(s) left memory (memory %s); they are read back when used",
                    evicted, {0: "normal", 1: "elevated"}.get(level, "critical"))
        from . import mem_trim

        await mem_trim.housekeeping(orch)      # hand the freed pages back to the system
    return evicted


async def sweep(orch: Any) -> dict[str, int]:
    """End stalled turns, forget chats whose route ended, and let idle transcripts go. One
    part that fails does not stop the others."""
    counts = {"stalled": _stop_stalled(orch), "reaped": 0, "evicted": 0}
    gate_for(orch).hand_over()
    for name, part in (("reaped", _reap_ended_routes), ("evicted", _trim_transcripts)):
        try:
            counts[name] = await part(orch)
        except Exception:
            logger.warning("the session sweep could not finish one part (%s)", name, exc_info=True)
    return counts


__all__ = [
    "CAP_SETTING", "DEFAULT_CAP", "DEFAULT_STALE_SECONDS", "MAX_CAP", "MAX_STALE_SECONDS", "MIN_STALE_SECONDS",
    "SIDE_QUESTION_PLACES", "STALE_SETTING", "SessionState", "SlotGate", "TURN_CAPACITY_REPLY",
    "TURN_STALLED_REPLY", "TurnAbandoned", "TurnRun", "TurnStopped", "WARM_IDLE_SECONDS", "WARM_SESSION_LIMIT",
    "bind_lease", "cap", "enclosing_run", "gate_for", "holds", "needs_place", "not_answered", "note_refusal",
    "nothing_sent", "note_turn_progress", "outside_any_turn", "place", "refusal_reply", "reset_lease", "run_abandoned",
    "run_stopped", "speaking", "stale_after", "sweep",
]
