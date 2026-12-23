"""H063 integration: persistent route generations and genuine turn activity.

Routing-index pruning never deletes conversation data. A stable base-route lease
survives generation changes, so resetting cannot bypass an active turn's lease.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import math
from contextlib import AsyncExitStack, contextmanager
from datetime import UTC, datetime
from time import time

from ..commands import side_question_command_name
from ..paths import data_path
from .session import SessionSource, build_session_key, session_type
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
#: H062 — the speaker of a proactive message copied into its chat's conversation.
MIRROR_AGENT_ID = "delivery"
MIRROR_NO_CONVERSATION = "this chat has no conversation with Nerva yet; none was started"
MIRROR_EXPIRED = "this chat's conversation has expired; its next message starts a new one"
MIRROR_BUSY = "this chat's conversation is busy (a turn is running); nothing was added to it"
MIRROR_UNAVAILABLE = "this chat's conversation could not be read or written"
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

    async def _new_memory_session(self, key: str, *, prior_route: bool) -> str:
        from ..memory.persistence import memory_dir

        conversation = getattr(self.orch.memory, "conversation", None)
        persistent = bool(getattr(conversation, "persist", False))
        if (persistent and (prior_route or (memory_dir() / f"{key}.json").exists())
                and not self._existing_empty_snapshot(key)):
            raise SessionResetError("Existing transcript unavailable")
        selected = await self.orch.memory.new_session(key)
        if persistent:
            conversation._save_snapshot(selected)
            if not self._existing_empty_snapshot(selected):
                raise SessionResetError("New transcript could not be saved")
        return selected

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
            async with self.orch.turn_lease(base) as acquired:
                if not acquired:
                    return TURN_BUSY_REPLY
                state = self.store.state(base)
                policy = resolve_policy(self.orch.get_setting, source.channel, kind)
                explicit = not observe_only and self.reset_requested(text)
                now = self.now()
                reset = explicit or (not observe_only and state.last_activity is not None
                                     and should_reset(state.last_activity, now, policy))
                current = self.orch._channel_sessions.get(base, generation_key(base, state.generation))
                async with AsyncExitStack() as leases:
                    held = await leases.enter_async_context(self.orch.turn_lease(current))
                    if not held:
                        return TURN_BUSY_REPLY
                    key = generation_key(base, state.generation + int(reset))
                    selected_held = await leases.enter_async_context(self.orch.turn_lease(key))
                    if not selected_held:
                        return TURN_BUSY_REPLY
                    selected = None if reset else self.orch._channel_sessions.get(base)
                    if selected is None:
                        if shared and state.generation == 0 and not reset:
                            selected = self.orch._session_id_default
                        elif await self.orch.memory.resume_session(key):
                            selected = key
                        else:
                            selected = await self._new_memory_session(
                                key, prior_route=state.active and not reset)
                    actual_held = await leases.enter_async_context(self.orch.turn_lease(selected))
                    if not actual_held:
                        return TURN_BUSY_REPLY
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
                    if explicit:
                        return RESET_ACK
                    try:
                        if observe_only:
                            return await self.orch._run_channel_session_turn(
                                selected, text, source.channel, observe_only=True, draft=draft)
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

    async def _side_question(self, source: SessionSource, text: str, *, base: str, shared: bool) -> str:
        """H414: a ``/btw`` is a read-only peek at the route's current session.

        It takes no turn lease (it is asked while the main turn runs), never touches the
        route's activity clock (it must not extend the idle window), never rotates or
        creates a session (so it cannot answer about a fresh empty one), and appends
        nothing. A route whose session is not loaded is resumed only when the route is
        already known; an unknown route has no conversation to ask about.

        H058: a sender who may not run ``/btw`` here gets the access gate's audited refusal
        first — before anything about this route (whether it has a conversation) is said."""
        judge = getattr(self.orch, "_slash_access_denial", None)
        denied = await judge(text) if callable(judge) else None
        if denied is not None:
            return denied.reply
        none_yet = (
            "No turn is running in this conversation right now; send your message directly."
            if side_question_command_name(text) == "steer"
            else "There is no conversation here to ask about yet."
        )
        state = self.store.state(base)
        default = self.orch._session_id_default
        selected = self.orch._channel_sessions.get(base)
        if selected is None:
            selected = default if shared and state.generation == 0 else generation_key(base, state.generation)
        sessions = getattr(getattr(self.orch.memory, "conversation", None), "sessions", {})
        if selected not in sessions:
            if not (state.active or selected == default or base in self.orch._channel_sessions):
                return none_yet
            if not await self.orch.memory.resume_session(selected):
                return none_yet
        return await self.orch._run_side_question(selected, text, source.channel)

    async def mirror(self, source: SessionSource, text: str) -> tuple[bool, str]:
        """H062 — copy a message Nerva sent to a chat on its own (no inbound turn) into the
        conversation that chat's next message continues, so the reply is not blind to it.

        Hermes' delivery mirror, under this route's rules. It selects the session as
        :meth:`_side_question` does and writes one assistant turn (speaker
        :data:`MIRROR_AGENT_ID`) only into a conversation that exists and is current: it
        never creates or rotates one and never touches the route (the reset clock stays
        the chat's own), and it never writes while a turn holds the route or the session,
        nor waits for one. ``(True, "")`` once stored, else ``(False, reason)``; never
        raises."""
        body = str(text or "").strip()
        if not body or self.closed:
            return False, MIRROR_UNAVAILABLE
        orch = self.orch
        try:
            default = orch._session_id_default
            shared = bool(orch.get_setting("memory.cross_channel_sessions", False)) or not (
                source.thread_id or source.sender or source.client_id)
            base = default if shared else build_session_key(source)
            if not base:
                return False, MIRROR_NO_CONVERSATION
            async with AsyncExitStack() as leases:
                # Checked first, so a lease is taken only when free: taking it then does
                # not wait (the lease waits up to minutes for a running turn).
                if orch._lease_held(base) or not await leases.enter_async_context(orch.turn_lease(base)):
                    return False, MIRROR_BUSY
                state = self.store.state(base)
                selected = orch._channel_sessions.get(base)
                if selected is None:
                    if shared and state.generation == 0:
                        selected = default
                    elif state.active:
                        selected = generation_key(base, state.generation)
                    else:
                        return False, MIRROR_NO_CONVERSATION
                if state.active and self._expired(state):
                    return False, MIRROR_EXPIRED
                # Generation zero's session is the route key, held above (re-entrant).
                if ((selected != base and orch._lease_held(selected))
                        or not await leases.enter_async_context(orch.turn_lease(selected))):
                    return False, MIRROR_BUSY
                sessions = getattr(getattr(orch.memory, "conversation", None), "sessions", {})
                if selected not in sessions and not await orch.memory.resume_session(selected):
                    return False, MIRROR_UNAVAILABLE
                await orch.memory.add_turn(selected, "assistant", body, agent_id=MIRROR_AGENT_ID)
                return True, ""
        except Exception:
            logger.warning("a proactive message was not copied into its chat's conversation", exc_info=True)
            return False, MIRROR_UNAVAILABLE

    def _expired(self, state) -> bool:
        """Whether the route's next message starts a new conversation (its reset policy, or
        the index age past which :meth:`expire` retires it): a copy would not be read."""
        now = self.now()
        if should_reset(state.last_activity, now, resolve_policy(self.orch.get_setting, state.channel, state.kind)):
            return True
        days = self.orch.get_setting("sessions.store_max_age_days", 90)
        if type(days) is not int or not 0 <= days <= 36_500:
            raise SessionResetError("Invalid session index age")
        return bool(days) and (now - state.last_activity).total_seconds() >= days * 86_400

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
                elif should_reset(state.last_activity, now, policy):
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

    async def check_stalls(self) -> int:
        return await self.stalls.check(self.orch.get_setting("sessions.stall_seconds", 300), self._notify_stall)

    async def close(self) -> int:
        self.closed = True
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
        result = await send_to_target(self.orch, target, notice, source="session.stall", plain=True)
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
