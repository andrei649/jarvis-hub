"""H063 integration: persistent route generations and genuine turn activity.

Routing-index pruning never deletes conversation data. A stable base-route lease
survives generation changes, so resetting cannot bypass an active turn's lease.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import math
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from datetime import UTC, datetime
from time import time

from ..commands import side_question_command_name
from ..paths import data_path
from .session import SessionSource, build_session_key, session_type
from .session_mirror import Copies
from .session_reset import (
    SessionResetError,
    SessionResetStore,
    generation_key,
    resolve_policy,
    should_reset,
)
from .session_stall import StallWatcher

logger = logging.getLogger("jarvis.channels.session_lifecycle")
RESET_ACK = "Started a new conversation. Your previous conversation is still saved."
UNAVAILABLE = "Session state is unavailable; this request could not be completed."
_activity = contextvars.ContextVar("nerva-session-activity", default=None)


def note_session_activity() -> None:
    """Token/tool/processing activity, scoped to the actual inbound turn."""
    callback = _activity.get()
    if callback is not None:
        callback()


def session_activity_callback():
    """Observer for genuine model tokens; None outside a tracked channel turn."""
    return _activity.get()


class ChannelSessionLifecycle:
    def __init__(self, orch):
        self.orch = orch
        self.clock = getattr(orch, "_session_clock", time)
        self.path = getattr(orch, "_session_lifecycle_path", None) or data_path("channel_routes.sqlite")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.store = SessionResetStore(self.path)
        self.closed = False
        progress_clock = getattr(orch, "_session_progress_clock", None)
        self.stalls = StallWatcher(clock=progress_clock) if progress_clock is not None else StallWatcher()
        self.copies = Copies()   # H062: delivered messages still to be added to their conversation

    def now(self) -> datetime:
        value = self.clock()
        if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
            raise SessionResetError("Invalid session clock")
        try:
            return datetime.fromtimestamp(value, UTC)
        except (OverflowError, ValueError, OSError):
            raise SessionResetError("Invalid session clock") from None

    def _existing_empty_snapshot(self, key: str) -> bool:
        from ..memory.persistence import load_memory_snapshot, memory_dir

        path = memory_dir() / f"{key}.json"
        if not path.exists() or path.is_symlink():
            return False
        snapshot = load_memory_snapshot(key)
        return snapshot.get("session_id") == key and snapshot.get("turns") == []

    async def _new_memory_session(self, key: str, *, prior_route: bool, unlisted: bool = False) -> str:
        """*unlisted* keeps it out of the conversation history until it holds a turn."""
        from ..memory.persistence import memory_dir

        conversation = getattr(self.orch.memory, "conversation", None)
        persistent = bool(getattr(conversation, "persist", False))
        if (persistent and (prior_route or (memory_dir() / f"{key}.json").exists())
                and not self._existing_empty_snapshot(key)):
            raise SessionResetError("Existing transcript unavailable")
        placeholder = {"startup_placeholder": True} if unlisted and conversation is not None else {}
        selected = await self.orch.memory.new_session(key, **placeholder)
        if persistent:
            conversation._save_snapshot(selected)
            if not self._existing_empty_snapshot(selected):
                raise SessionResetError("New transcript could not be saved")
        return selected

    def _unanswered(self, session: str) -> bool:
        """Whether *session* holds nothing a person wrote: it is empty, or has only messages
        Nerva sent. A reset by time passes it over. There is nothing to forget in it, each
        sweep would otherwise open one more conversation for a silent chat, and an answer to
        the last of those messages must still find it."""
        conversation = self._conversation()
        turns = (getattr(conversation, "sessions", None) or {}).get(session)
        if turns is not None:
            return all(turn.role == "assistant" for turn in turns)
        if not getattr(conversation, "persist", False):
            return False
        from ..memory.persistence import load_memory_snapshot

        snapshot = load_memory_snapshot(session)
        return (snapshot.get("session_id") == session and isinstance(snapshot.get("turns"), list)
                and all(isinstance(turn, dict) and turn.get("role") == "assistant" for turn in snapshot["turns"]))

    def reset_requested(self, text: str) -> bool:
        return reset_triggered(self.orch.get_setting, text)

    @contextmanager
    def track(self, base):
        if self.closed:
            raise SessionResetError("Session lifecycle is closed")
        episode = self.stalls.begin(base)
        token = _activity.set(lambda: self.stalls.progress(base, episode))
        watcher = asyncio.create_task(self._watch_stall(base, episode))
        try:
            yield
        finally:
            watcher.cancel()
            self.stalls.finish(base, episode)
            _activity.reset(token)

    async def _watch_stall(self, base: str, episode: int) -> None:
        try:
            while self.stalls.matches(base, episode):
                seconds = self.orch.get_setting("sessions.stall_seconds", 300)
                if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0:
                    return
                await asyncio.sleep(min(float(seconds), 60.0))
                await self.check_stalls()
        except asyncio.CancelledError:
            return
        except Exception:
            logger.warning("session stall watcher stopped", exc_info=True)

    async def run(self, source: SessionSource, text: str, *, observe_only=False, draft=None,
                  shared=False, authorize_reset=None):
        from ..memory.manager import RewindRefused
        from ..orchestrator import TURN_BUSY_REPLY

        base = self.orch._session_id_default if shared else build_session_key(source)
        kind = session_type(source)
        try:
            if self.closed:
                raise SessionResetError("Session lifecycle is closed")
            if observe_only:
                return await self._observe(source, text, base=base, kind=kind, draft=draft, shared=shared)
            if side_question_command_name(text) is not None:
                return await self._side_question(source, text, base=base, shared=shared)
            async with self._current_session(source, base=base, kind=kind, shared=shared, text=text,
                                             authorize_reset=authorize_reset) as current:
                if current is None:
                    return TURN_BUSY_REPLY
                selected, explicit = current
                if explicit:
                    return RESET_ACK
                try:
                    with self.track(base):
                        return await self.orch._run_channel_session_turn(
                            selected, text, source.channel, observe_only=False, draft=draft)
                finally:
                    # Completion is route activity; pending eligibility is a
                    # separate ephemeral record, never persisted inbound text.
                    self.store.touch(base, self.now(), source.channel, kind)
        except (SessionResetError, RewindRefused, OverflowError, OSError):
            logger.warning("channel session lifecycle unavailable")
            return UNAVAILABLE

    @asynccontextmanager
    async def _current_session(self, source: SessionSource, *, base: str, kind: str, shared: bool,
                               text: str | None = None, authorize_reset=None):
        """The session this route is on, held under its leases, any due reset applied.

        Yields ``(session id, whether *text* asked for the reset)``, or None when another
        turn kept the route busy past the lease's bound. *text* is the message that opens a
        turn; a copy of a sent message passes none, so it can never ask for a reset.
        """
        async with self.orch.turn_lease(base) as acquired:
            if not acquired:
                yield None
                return
            state = self.store.state(base)
            policy = resolve_policy(self.orch.get_setting, source.channel, kind)
            explicit = text is not None and self.reset_requested(text)
            now = self.now()
            current = self.orch._channel_sessions.get(base, generation_key(base, state.generation))
            reset = explicit or (state.last_activity is not None
                                 and should_reset(state.last_activity, now, policy)
                                 and not self._unanswered(current))
            async with AsyncExitStack() as leases:
                held = await leases.enter_async_context(self.orch.turn_lease(current))
                if not held:
                    yield None
                    return
                key = generation_key(base, state.generation + int(reset))
                selected_held = await leases.enter_async_context(self.orch.turn_lease(key))
                if not selected_held:
                    yield None
                    return
                selected = None if reset else self.orch._channel_sessions.get(base)
                if selected is None:
                    if shared and state.generation == 0 and not reset:
                        selected = self.orch._session_id_default
                    else:
                        with self._selection(keep=text is None):
                            if await self.orch.memory.resume_session(key):
                                selected = key
                            else:
                                selected = await self._new_memory_session(
                                    key, prior_route=state.active and not reset)
                actual_held = await leases.enter_async_context(self.orch.turn_lease(selected))
                if not actual_held:
                    yield None
                    return
                # Prepare the new memory session before committing the route.
                # A refused create/resume must leave the old route intact.
                if reset:
                    # The owner configured idle/daily rollover; only an explicit
                    # command needs the turn's authority rechecked at commit.
                    if explicit and authorize_reset is not None and authorize_reset() is not True:
                        raise SessionResetError("Reset authority changed")
                    state = self.store.rotate(base, now, source.channel, kind)
                self.store.touch(base, now, source.channel, kind)
                if not (shared and state.generation == 0):
                    self.orch._channel_sessions[base] = selected
                if (reset and current and selected and current != selected
                        and current != self.orch._session_id_default):
                    from ..session_loops import migrate_session

                    # G2: the chat's loop and plan mode follow it to its new session.
                    migrate_session(str(current), str(selected), channel=source.channel)
                yield selected, explicit

    async def append(self, source: SessionSource, text: str, *, shared: bool, channel: str | None) -> bool:
        """H062: add a message Nerva sent on its own to the session this route is on.

        *channel* is what the turn is recorded under; None for a note that holds none of the
        message. True once stored; False when the route stayed busy. Raises when it cannot be stored:
        a transcript that is missing or unreadable is never replaced by a fresh one here.
        """
        base = self.orch._session_id_default if shared else build_session_key(source)
        if base is None:
            raise SessionResetError("There is no conversation yet")
        if shared and self._unrouted(source, base):
            # No channel ever moved the shared conversation: it is the default session,
            # and opening a route for it here would start resetting the owner's HUD.
            async with self.orch.turn_lease(base) as held:
                if not held:
                    return False
                if base not in self._conversation().sessions:
                    with self._selection(keep=True):
                        if not await self.orch.memory.resume_session(base):
                            await self._new_memory_session(base, prior_route=False)
                await self.orch.memory.add_turn(base, "assistant", text, channel=channel)
                return True
        async with self._current_session(source, base=base, kind=session_type(source),
                                         shared=shared) as current:
            if current is None:
                return False
            await self.orch.memory.add_turn(current[0], "assistant", text, channel=channel)
            return True

    def _conversation(self):
        return getattr(self.orch.memory, "conversation", self.orch.memory)

    @contextmanager
    def _selection(self, *, keep: bool):
        """Opening a session selects it. With *keep* the owner's selection stays: the
        session was opened to store something in it, not to talk in it."""
        conversation = self._conversation()
        before = getattr(conversation, "current_session_id", None)
        try:
            yield
        finally:
            if keep and hasattr(conversation, "current_session_id"):
                conversation.current_session_id = before

    def _unrouted(self, source: SessionSource, base: str) -> bool:
        """Whether the shared conversation has no route of its own (``_session_channel_input``)."""
        state = self.store.state(base)
        policy = resolve_policy(self.orch.get_setting, source.channel, session_type(source))
        return (policy.mode == "none" and base not in self.orch._channel_sessions
                and not state.active and state.generation == 0)

    async def _side_question(self, source: SessionSource, text: str, *, base: str, shared: bool) -> str:
        """H414: a ``/btw`` is a read-only peek at the route's current session.

        It takes no turn lease (it is asked while the main turn runs), never touches the
        route's activity clock (it must not extend the idle window), never rotates or
        creates a session (so it cannot answer about a fresh empty one), and appends
        nothing. A route whose session is not loaded is resumed only when the route is
        already known; an unknown route has no conversation to ask about.

        H072: ``/bg status``, ``/bg cancel`` and ``/agents`` come the same way: the turn they
        ask about holds this route. ``/agents`` needs no conversation of its own.

        H058: a sender who may not run ``/btw`` here gets the access gate's audited refusal
        first — before anything about this route (whether it has a conversation) is said."""
        judge = getattr(self.orch, "_slash_access_denial", None)
        denied = await judge(text) if callable(judge) else None
        if denied is not None:
            return denied.reply
        name = side_question_command_name(text)
        none_yet = {
            "steer": "No turn is running in this conversation right now; send your message directly.",
            "bg": "No background task here. Use /bg <instruction> to start one.",
        }.get(name, "There is no conversation here to ask about yet.")
        state = self.store.state(base)
        default = self.orch._session_id_default
        selected = self.orch._channel_sessions.get(base)
        if selected is None:
            selected = default if shared and state.generation == 0 else generation_key(base, state.generation)
        sessions = getattr(getattr(self.orch.memory, "conversation", None), "sessions", {})
        if selected not in sessions:
            known = state.active or selected == default or base in self.orch._channel_sessions
            if not known or not await self.orch.memory.resume_session(selected):
                if name != "agents":
                    return none_yet
                selected = default
        return await self.orch._run_side_question(selected, text, source.channel)

    async def undo(self, source: SessionSource, *, shared=False) -> str:
        """Start a fresh route from the transcript before its last user exchange."""
        from ..orchestrator import TURN_BUSY_REPLY

        base = self.orch._session_id_default if shared else build_session_key(source)
        kind = session_type(source)
        try:
            async with self.orch.turn_lease(base) as acquired:
                if not acquired:
                    return TURN_BUSY_REPLY
                state = self.store.state(base)
                actual = self.orch._channel_sessions.get(
                    base, self.orch._session_id_default if shared and state.generation == 0
                    else generation_key(base, state.generation))
                async with self.orch.turn_lease(actual) as held:
                    if not held:
                        return TURN_BUSY_REPLY
                    if (actual not in self.orch.memory.conversation.sessions
                            and not await self.orch.memory.resume_session(actual)):
                        return "There is no conversation to undo; nothing changed."
                    turns = await self.orch.memory.get_history(actual)
                    last_user = next((i for i in range(len(turns) - 1, -1, -1)
                                      if turns[i].get("role") == "user"), None)
                    if last_user is None:
                        return "There is no conversation to undo; nothing changed."
                    new_key = generation_key(base, state.generation + 1)
                    async with self.orch.turn_lease(new_key) as new_held:
                        if not new_held:
                            return TURN_BUSY_REPLY
                        new_actual = await self._new_memory_session(new_key, prior_route=False)
                        from ..memory.manager import untrusted_embeddings

                        # H443: the copy stands as its source does (``/undo`` on the HUD too).
                        inherit = getattr(self.orch, "inherit_conversation_standing", None)
                        unclean = (await inherit(actual, new_actual)
                                   if callable(inherit) and turns[:last_user] else False)
                        with untrusted_embeddings(unclean):
                            for turn in turns[:last_user]:
                                await self.orch.memory.add_turn(
                                    new_actual, turn["role"], turn["content"],
                                    agent_id=turn.get("agent_id"), tools=turn.get("tools"),
                                    media=turn.get("media"))   # H586: keep image provenance
                        self.store.rotate(base, self.now(), source.channel, kind)
                        self.orch._channel_sessions[base] = new_actual
                        return "Removed the last exchange. Earlier conversation is preserved."
        except (SessionResetError, OSError, ValueError, KeyError, TypeError):
            logger.warning("channel session undo unavailable", exc_info=True)
            return UNAVAILABLE

    async def _observe(self, source, text, *, base, kind, draft, shared):
        """Context-only ingress keeps the existing no-turn-lease contract.

        It never rotates a generation. A memory await may overlap expiry or a
        normal turn, so select from the current generation and winning route.
        """
        while True:
            state = self.store.state(base)
            key = generation_key(base, state.generation)
            selected = self.orch._channel_sessions.get(base)
            if selected is None:
                if shared and state.generation == 0:
                    selected = self.orch._session_id_default
                elif await self.orch.memory.resume_session(key):
                    selected = key
                else:
                    selected = await self._new_memory_session(key, prior_route=state.active)
                current = self.store.state(base)
                if (current.generation, current.active) != (state.generation, state.active):
                    continue
                if not (shared and state.generation == 0):
                    selected = self.orch._channel_sessions.setdefault(base, selected)
            break
        self.store.touch(base, self.now(), source.channel, kind)
        return await self.orch._run_channel_session_turn(
            selected, text, source.channel, observe_only=True, draft=draft)

    async def expire(self) -> dict:
        """Retire/reset idle routing entries; skip every active route/session."""
        if self.closed:
            return {"retired": 0, "rotated": 0}
        now = self.now()
        days = self.orch.get_setting("sessions.store_max_age_days", 90)
        if type(days) is not int or not 0 <= days <= 36_500:
            raise SessionResetError("Invalid session index age")
        retired = rotated = 0
        for state in self.store.entries():
            if not state.active:
                continue
            locks = self.orch.__dict__.setdefault("_turn_leases", {})
            temporary = state.base not in locks
            lock = locks.setdefault(state.base, asyncio.Lock())
            current = self.orch._channel_sessions.get(state.base, generation_key(state.base, state.generation))
            actual = locks.get(current)
            if lock.locked() or (actual is not None and actual.locked()):
                if temporary:
                    del locks[state.base]
                continue
            # Acquiring a just-checked unlocked asyncio.Lock does not suspend.
            await lock.acquire()
            try:
                policy = resolve_policy(self.orch.get_setting, state.channel, state.kind)
                age = (now - state.last_activity).total_seconds()
                if days and age >= days * 86_400:
                    self.store.retire(state.base)
                    self.orch._channel_sessions.pop(state.base, None)
                    retired += 1
                elif should_reset(state.last_activity, now, policy) and not self._unanswered(current):
                    if not await self._prepare_next(state):
                        continue
                    if actual is not None and actual is not lock and actual.locked():
                        continue    # a turn opened this session directly while we prepared
                    previous = self.orch._channel_sessions.get(
                        state.base, generation_key(state.base, state.generation))
                    self.store.rotate(state.base, now, state.channel, state.kind)
                    from ..session_loops import migrate_session

                    # G2: the next message opens the next generation; the loop and plan
                    # mode are waiting there for it.
                    if previous != self.orch._session_id_default:
                        migrate_session(str(previous), generation_key(state.base, state.generation + 1),
                                        channel=state.channel)
                    self.orch._channel_sessions.pop(state.base, None)
                    rotated += 1
            finally:
                lock.release()
                if temporary and locks.get(state.base) is lock:
                    del locks[state.base]
        return {"retired": retired, "rotated": rotated}

    async def _prepare_next(self, state) -> bool:
        """Save the empty session an idle route moves on to, before it moves. The history
        does not list it while it is empty.

        A route that is known but has no transcript is a lost one and is refused; without
        this the chat's next message after a sweep met that refusal. False leaves the route
        where it is, to be tried by the next sweep.
        """
        if not getattr(self._conversation(), "persist", False):
            return True
        key = generation_key(state.base, state.generation + 1)
        try:
            if not self._existing_empty_snapshot(key):
                with self._selection(keep=True):
                    await self._new_memory_session(key, prior_route=False, unlisted=True)
            return True
        except (SessionResetError, OSError, ValueError):
            logger.warning("an idle channel route was not reset: its next session could not be prepared")
            return False

    async def check_stalls(self) -> int:
        return await self.stalls.check(self.orch.get_setting("sessions.stall_seconds", 300), self._notify_stall)

    async def close(self) -> int:
        self.closed = True
        await self.copies.close()
        return await self.stalls.close()

    async def _notify_stall(self, base, episode, idle) -> bool:
        from .outbound import send_to_target

        timeout = self.orch.get_setting("sessions.stall_seconds", 300)
        if not self.stalls.is_due(base, episode, timeout):
            return False
        target = self.orch.get_setting("sessions.stall_channel", "telegram")
        if target not in {"telegram", "web"}:
            return False
        minutes = max(1, int(idle // 60))
        notice = f"Nerva has made no progress on a pending conversation for {minutes} min."
        result = await send_to_target(self.orch, target, notice, source="session.stall", plain=True,
                                      mirror=False)
        return bool(result.get("ok"))


def reset_triggered(get_setting, text: str) -> bool:
    """Whether *text* is exactly one of the owner's ``sessions.reset_triggers``.

    A floor command (H058: ``/help`` or ``/whoami``, in any casing, with the bot's ``@name``
    or arguments) never is, whatever is stored and before the store is read: it answers
    every sender, so no setting turns it into an owner command. The settings write refuses
    one; this covers a value stored before that, or by hand."""
    from ..slash_access import floor_command

    if floor_command(text) is not None:
        return False
    triggers = get_setting("sessions.reset_triggers", ["/new", "/reset"])
    if (not isinstance(triggers, list) or len(triggers) > 32
            or any(not isinstance(t, str) or not t.strip() or len(t) > 120 for t in triggers)):
        raise SessionResetError("Invalid reset triggers")
    return text.strip() in triggers


def lifecycle(orch) -> ChannelSessionLifecycle:
    service = orch.__dict__.get("_channel_lifecycle")
    if service is None:
        service = ChannelSessionLifecycle(orch)
        orch._channel_lifecycle = service
    return service
