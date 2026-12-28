"""H063 integration: persistent route generations and genuine turn activity.

Routing-index pruning never deletes conversation data. A stable base-route lease
survives generation changes, so resetting cannot bypass an active turn's lease.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import math
import re
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from datetime import UTC, datetime
from time import time

from .. import held_input, session_commands
from ..commands import MESSAGE_ARRIVED, NOTHING_TO_CANCEL, side_question_command_name
from ..extensions.events import tell_session_moved
from ..paths import data_path
from ..session_runtime import carry_choices
from ..turn_runtime import SessionState, TurnStopped, note_turn_progress, refusal_reply
from .outbound_safety import FAILED_TURN_REPLY
from .route_targets import RouteTargets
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
_RESET_WITH_TITLE = re.compile(r"(/(?:new|reset))(?:@\w+)?\s+\S", re.IGNORECASE)
_activity = contextvars.ContextVar("nerva-session-activity", default=None)


def note_session_activity() -> None:
    """Token/tool/processing activity, scoped to the actual inbound turn."""
    note_turn_progress()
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
        self.targets = RouteTargets(self.path.with_name(self.path.stem + "_opened.sqlite"))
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

    def session_key(self, base: str, state, *, shared: bool = False) -> str:
        """The stored session a route's current generation is on: the conversation it was
        switched to with ``/open`` (H064), else the generation's own."""
        if shared and state.generation == 0:
            return self.orch._session_id_default
        return self.targets.target(base, state.generation) or generation_key(base, state.generation)

    def selected(self, base: str, state, *, shared: bool = False) -> str:
        """The session a route is on right now, loaded or not."""
        return self.orch._channel_sessions.get(base) or self.session_key(base, state, shared=shared)

    async def _resume_opened(self, base: str, state) -> str | None:
        """The opened conversation of this generation, loaded; None when there is none or
        the owner deleted it. One that is still listed but cannot be read refuses: falling
        back would answer from another conversation without saying so."""
        opened = self.targets.target(base, state.generation)
        if opened is None or await self.orch.memory.resume_session(opened):
            return opened
        if self.orch.checkpoints.session_row(opened) is not None:
            raise SessionResetError("Opened conversation unavailable")
        return None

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
            await asyncio.to_thread(conversation._save_snapshot, selected)
            if not self._existing_empty_snapshot(selected):
                raise SessionResetError("New transcript could not be saved")
        return selected

    def _unanswered(self, session: str) -> bool:
        """Whether *session* holds nothing a person wrote: it is empty, or has only messages
        Nerva sent. A reset by time passes it over, as it does one where messages wait unsent
        (H060): those are still the person's to send. There is nothing to forget in it, each
        sweep would otherwise open one more conversation for a silent chat, and an answer to
        the last of those messages must still find it."""
        if held_input.unfinished(self.orch, session):
            return True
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

    def _follow(self, old, new, channel: str, *, once: bool) -> None:
        """What was set for a chat's conversation goes with the chat to its new session."""
        if old == self.orch._session_id_default:
            # H076: the owner's shared conversation goes on elsewhere, so both keep the model
            # it was set to use; *once* says which of them has the next message.
            carry_choices(old, new, keep=True, once=once)
            return
        from ..session_loops import migrate_session
        from ..worktrees import note_saved

        migrate_session(str(old), str(new), channel=channel)   # G2: its loop and plan mode too
        note_saved(getattr(self.orch, "checkpoints", None), str(new))          # H474: its tree

    def reset_requested(self, text: str) -> bool:
        return reset_triggered(self.orch.get_setting, text)

    @contextmanager
    def track(self, base):
        if self.closed:
            raise SessionResetError("Session lifecycle is closed")
        episode = self.stalls.begin(base)

        def moved():
            note_turn_progress()
            self.stalls.progress(base, episode)

        token = _activity.set(moved)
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
                  shared=False, authorize_reset=None, new_topic=None):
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
                                             authorize_reset=authorize_reset, new_topic=new_topic) as current:
                if current is None:
                    return refusal_reply(TURN_BUSY_REPLY)
                selected, previous, title = current
                if title is not None:
                    prepared = session_commands.Prepared(lead=RESET_ACK, copied=False, title=title)
                    await session_commands.fill(self.orch, previous, selected, prepared)
                    return await session_commands.report(self.orch, selected, prepared)
                return await self._turn(source, text, base=base, kind=kind, selected=selected, draft=draft)
        except session_commands.ChangeRefused as exc:
            return exc.reply
        except (SessionResetError, RewindRefused, OverflowError, OSError):
            logger.warning("channel session lifecycle unavailable")
            return UNAVAILABLE

    async def _turn(self, source, text, *, base, kind, selected, draft):
        """Run one message on *selected*, under the leases the caller holds."""
        route = session_commands.channel_route.set((base, self.store.state(base).generation))
        try:
            with self.track(base):
                return await self.orch._run_channel_session_turn(
                    selected, text, source.channel, observe_only=False, draft=draft)
        finally:
            session_commands.channel_route.reset(route)
            # Completion is route activity; pending eligibility is a
            # separate ephemeral record, never persisted inbound text.
            self.store.touch(base, self.now(), source.channel, kind)

    @asynccontextmanager
    async def _current_session(self, source: SessionSource, *, base: str, kind: str, shared: bool,
                               text: str | None = None, authorize_reset=None, new_topic=None):
        """The session this route is on, held under its leases, any due reset applied.

        Yields ``(session id, the one before it, title)``, or None when another turn kept the
        route busy past the lease's bound. The title is None unless *text* or *new_topic*
        (H064) asked for a new conversation, and "" when it asked for one without a name.
        *text* is the message that opens a turn; a copy of a sent message passes none, so it
        can never ask for a reset.
        """
        async with self.orch.turn_lease(base) as acquired:
            if not acquired:
                yield None
                return
            state = self.store.state(base)
            policy = resolve_policy(self.orch.get_setting, source.channel, kind)
            explicit = text is not None and (new_topic is not None or self.reset_requested(text))
            # Read before anything moves: a title that cannot be used changes nothing.
            fresh = (new_topic or session_commands.parse(text)) if explicit else None
            now = self.now()
            current = self.selected(base, state)
            # Whether there is a conversation that a reset ends: not when /new is a chat's first word.
            began = (state.active or base in self.orch._channel_sessions
                     or current == self.orch._session_id_default)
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
                created = False
                if selected is None:
                    if shared and state.generation == 0 and not reset:
                        selected = self.orch._session_id_default
                    else:
                        with self._selection(keep=text is None):
                            opened = None if reset else await self._resume_opened(base, state)
                            if opened is not None:
                                selected = opened
                            elif await self.orch.memory.resume_session(key):
                                selected = key
                            else:
                                selected = await self._new_memory_session(
                                    key, prior_route=state.active and not reset
                                    and self.targets.target(base, state.generation) is None)
                                created = True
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
                if reset and current != selected:
                    tell_session_moved(current if began else None, selected)
                elif created:
                    tell_session_moved(None, selected)
                if reset and current and selected and current != selected:
                    from ..orchestrator import current_principal

                    # H076: the owner's own message started the new conversation, so a
                    # choice made for their next message goes with them. A copy of a
                    # message Nerva sent is not one.
                    self._follow(current, selected, source.channel,
                                 once=text is not None and current_principal().admin is True)
                    held_input.follow(self.orch, str(current), str(selected), fresh=explicit,      # H060
                                      messages=current != self.orch._session_id_default)
                yield selected, current, (fresh.text if fresh else "") if explicit else None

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
            "redirect": "No answer is being written in this conversation right now. Send your message as it is.",
            "bg": "No background task here. Use /bg <instruction> to start one.",
            "queue": "Nothing waits in this chat.",
            "cancel": NOTHING_TO_CANCEL,
        }.get(name, "There is no conversation here to ask about yet.")
        state = self.store.state(base)
        default = self.orch._session_id_default
        selected = self.orch._channel_sessions.get(base)
        if selected is None:
            selected = self.session_key(base, state, shared=shared)
        if name == "stop":
            # H060: also for a chat whose first message is still on its way to its turn.
            held_input.stopped_now(selected, MESSAGE_ARRIVED.get())
        sessions = getattr(getattr(self.orch.memory, "conversation", None), "sessions", {})
        if selected not in sessions and side_question_command_name(text) in {"approve", "deny"}:
            # H065: what waits for the owner is not about this conversation; the owner may
            # answer it from a chat that has none, or whose own cannot be loaded. Nothing is
            # read or appended.
            return await self.orch._run_side_question(default, text, source.channel)
        if selected not in sessions:
            known = state.active or selected == default or base in self.orch._channel_sessions
            if not known or not await self.orch.memory.resume_session(selected):
                # H060: the emergency stop and its release answer from any chat. H683: a message
                # is taken back from the chat, whatever became of its conversation.
                if name not in {"agents", "stop", "pause", "resume", "delete"}:
                    return none_yet
                selected = default
        return await self.orch._run_side_question(selected, text, source.channel)

    async def undo(self, source: SessionSource, *, shared=False) -> str:
        """Start a fresh route from the transcript before its last user exchange."""
        return await self.change(source, session_commands.SessionChange("undo", 1), shared=shared)

    async def change(self, source: SessionSource, change, *, shared=False, draft=None, authorize=None):
        """H064: apply one conversation change to this chat's own route and say where it is.

        The next session is prepared and filled first; the route moves last, in one write,
        so a change that fails leaves the chat on the conversation it had."""
        from ..memory.manager import RewindRefused
        from ..orchestrator import TURN_BUSY_REPLY

        if change.kind in {"new", "reset", "topic"}:
            return await self.run(source, "", shared=shared, new_topic=change, authorize_reset=authorize)
        base = self.orch._session_id_default if shared else build_session_key(source)
        kind = session_type(source)
        moved = None      # what to say about the route once a retried turn runs on it
        try:
            if self.closed:
                raise SessionResetError("Session lifecycle is closed")
            async with AsyncExitStack() as leases:
                if not await leases.enter_async_context(self.orch.turn_lease(base)):
                    return refusal_reply(TURN_BUSY_REPLY)
                state = self.store.state(base)
                actual = self.selected(base, state, shared=shared)
                if not await leases.enter_async_context(self.orch.turn_lease(actual)):
                    return refusal_reply(TURN_BUSY_REPLY)
                if change.kind == "open":
                    return await self._open(source, change, base=base, state=state, actual=actual,
                                            shared=shared, authorize=authorize, leases=leases)
                known = (actual in self.orch.memory.conversation.sessions
                         or await self.orch.memory.resume_session(actual))
                if not known:
                    raise session_commands.ChangeRefused(
                        "There is no conversation to undo; nothing changed." if change.kind == "undo"
                        else "Nothing to compress: there is no conversation here yet. Nothing changed."
                        if change.kind == "compress"
                        else "There is no conversation here yet. Nothing changed.")
                prepared = await session_commands.prepare(self.orch, actual, change)
                key = generation_key(base, state.generation + 1)
                if not await leases.enter_async_context(self.orch.turn_lease(key)):
                    return refusal_reply(TURN_BUSY_REPLY)
                self._authorized(authorize)
                selected = await self._new_memory_session(key, prior_route=False)
                try:
                    await session_commands.fill(self.orch, actual, selected, prepared)
                    self._authorized(authorize)
                    self.store.rotate(base, self.now(), source.channel, kind)
                except BaseException:
                    await asyncio.shield(session_commands.discard(self.orch, selected))
                    raise
                self.orch._channel_sessions[base] = selected
                tell_session_moved(actual, selected)
                if prepared.continues:
                    self._follow(actual, selected, source.channel, once=True)
                    # H060: so does what waits unsent, and the pause. The owner's own shared
                    # conversation keeps its messages: the desktop still shows it.
                    held_input.follow(self.orch, str(actual), str(selected),
                                      messages=actual != self.orch._session_id_default)
                else:
                    session_commands.follow(str(actual), str(selected), prepared, channel=source.channel)
                if prepared.retry is None:
                    return await session_commands.report(self.orch, selected, prepared)
                moved = (selected, prepared.lead)
                lead = session_commands.retry_lead.set(prepared.lead)
                try:
                    return await self._turn(source, prepared.retry, base=base, kind=kind,
                                            selected=selected, draft=draft)
                except Exception:
                    # The chat has moved whether the turn worked or not, and says so (H069
                    # answers a failed turn, but does not know that).
                    logger.exception("a retried turn failed on %s", source.channel)
                    return (f"{FAILED_TURN_REPLY}\n\n{prepared.lead} "
                            f"{await session_commands.state_line(self.orch, selected)}")
                finally:
                    session_commands.retry_lead.reset(lead)
        except TurnStopped as exc:       # H061: the hub ended the retried turn; the move stands
            if moved is None:
                raise
            return f"{exc}\n\n{moved[1]} {await session_commands.state_line(self.orch, moved[0])}"
        except session_commands.ChangeRefused as exc:
            return exc.reply
        except (SessionResetError, RewindRefused, OSError, ValueError, KeyError, TypeError):
            logger.warning("channel session change unavailable", exc_info=True)
            return session_commands.not_done(change, UNAVAILABLE)

    @staticmethod
    def _authorized(authorize) -> None:
        if authorize is not None and authorize() is not True:
            raise SessionResetError("Conversation change authority changed")

    @staticmethod
    def _generation(base: str, sid: str) -> bool:
        """*sid* is one of this route's own conversations."""
        head, _, number = sid.rpartition("_g")
        return sid == base or (head == base and number.isdigit())

    @staticmethod
    def _group_chat(source) -> bool:
        """A forum topic is a thread whether its chat is private or not; the turn's
        principal knows which."""
        from ..orchestrator import current_principal

        return current_principal().scope != "dm"

    async def _open(self, source, change, *, base, state, actual, shared, authorize, leases) -> str:
        """Switch this private chat to a saved conversation (H064)."""
        from ..orchestrator import TURN_BUSY_REPLY

        refuse = session_commands.ChangeRefused
        if shared and state.generation == 0:      # past that, /branch or /undo gave the chat a route of its own
            raise refuse("This chat follows the desktop conversation; open the other one there. Nothing changed.")
        if session_type(source) == "group" or self._group_chat(source):
            raise refuse("A saved conversation opens only in a private chat. Nothing changed.")
        sid, instance = await session_commands.find(self.orch, change.text)
        if sid == actual:
            return f"This chat is already on that conversation. {await session_commands.state_line(self.orch, sid)}"
        # Guests, groups and imports write as "user" rows too: such a conversation is read
        # on the desktop, where it keeps its marks.
        if not session_commands.reopens(self.orch, sid, generation=self._generation(base, sid),
                                        opened=self.targets.known(base, sid)):
            raise refuse("That conversation holds messages from another chat or tool; open it on the desktop. "
                         "Nothing changed.")
        if not await leases.enter_async_context(self.orch.turn_lease(sid)):
            return refusal_reply(TURN_BUSY_REPLY)
        await session_commands.load(self.orch, sid, instance)
        self._authorized(authorize)
        self.targets.set(base, state.generation, sid)
        self.store.touch(base, self.now(), source.channel, session_type(source))
        self.orch._channel_sessions[base] = sid
        self.orch.checkpoints.unarchive(sid)
        return ("Switched to a saved conversation; the previous one is still saved. "
                + await session_commands.state_line(self.orch, sid))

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
                opened = await self._resume_opened(base, state)
                if shared and state.generation == 0:
                    selected = self.orch._session_id_default
                elif opened is not None:
                    selected = opened
                elif await self.orch.memory.resume_session(key):
                    selected = key
                else:
                    selected = await self._new_memory_session(
                        key, prior_route=state.active and self.targets.target(base, state.generation) is None)
                    tell_session_moved(None, selected)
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
            lock = locks.setdefault(state.base, SessionState())
            current = self.selected(state.base, state)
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
                    previous = self.selected(state.base, state)
                    self.store.rotate(state.base, now, state.channel, state.kind)
                    tell_session_moved(previous, generation_key(state.base, state.generation + 1))
                    # G2: the next message opens the next generation; the loop and plan
                    # mode are waiting there for it.
                    self._follow(previous, generation_key(state.base, state.generation + 1),
                                 state.channel, once=False)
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
    if text.strip() in triggers:
        return True
    # H064: ``/new Trip notes`` names the new conversation; a custom trigger stays exact.
    name = _RESET_WITH_TITLE.match(text.strip())
    return name is not None and name.group(1).lower() in triggers


def lifecycle(orch) -> ChannelSessionLifecycle:
    service = orch.__dict__.get("_channel_lifecycle")
    if service is None:
        service = ChannelSessionLifecycle(orch)
        orch._channel_lifecycle = service
    return service
