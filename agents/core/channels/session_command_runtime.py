"""Owner-confirmed conversation changes, fenced before any history append."""

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass

from .. import session_commands
from ..memory.manager import RewindRefused
from ..memory.session_undo import undo_last_exchange
from ..session_copy import drop_automatic_name
from .ephemeral import EphemeralReply
from .pending_input_runtime import pending_key
from .session import build_session_key, session_type, shares_conversation
from .session_command_consent import SessionCommandConsent
from .session_lifecycle import lifecycle
from .session_reset import SessionResetError


@dataclass(frozen=True)
class _Snapshot:
    base: str
    generation: int
    actual: str
    clock: object
    history_instance: str | None
    history_revision: int | None
    shared: bool
    transport_generation: object


class SessionCommandRuntime:
    def __init__(self, pending):
        self.pending = pending
        self.orch = pending.orch

    def _owner(self, source, delivery):
        return (self.pending._allowed(source)
                and self.orch._channel_principal(
                    source.channel, source.sender, delivery.get("chat_id")).admin)

    def _actual(self, service, base, shared):
        state = service.store.state(base)
        return state, service.selected(base, state, shared=shared)

    async def _ends_with_exchange(self, actual, change) -> bool:
        """Whether *change* takes back exactly the last stored prompt and what follows it,
        which is all the in-place rewind can do. Not with N above one, nor when a hub
        command was typed after the last message: those go to a new session."""
        turns = await self.orch.memory.get_history(actual)
        last = max((at for at, turn in enumerate(turns) if turn.get("role") == "user"), default=None)
        return change.count <= 1 and (last is None or session_commands.exchanges(self.orch, turns)[-1:] == [last])

    def _clock(self, actual):
        checkpoints = getattr(self.orch, "checkpoints", None)
        if checkpoints is None:
            raise RewindRefused("conversation clock unavailable")
        return checkpoints.clock_snapshot(actual)

    def _history_head(self, actual):
        conversation = getattr(getattr(self.orch, "memory", None), "conversation", None)
        if conversation is None:
            raise RewindRefused("conversation history unavailable")
        return conversation.instances.get(actual), conversation.revisions.get(actual)

    def _route_current(self, service, source, delivery, base, generation, actual, shared):
        if service.closed or not self._owner(source, delivery):
            return False
        if shares_conversation(self.orch.get_setting, source) != shared:
            return False
        state, current = self._actual(service, base, shared)
        return state.generation == generation and current == actual

    def _current(self, snap, service, source, delivery):
        if not self._route_current(service, source, delivery, snap.base, snap.generation,
                                   snap.actual, snap.shared):
            return False
        return (self._clock(snap.actual) == snap.clock
                and getattr((getattr(self.orch, "channels", None) or {}).get(source.channel),
                            "_pending_callback_generation", None) is snap.transport_generation
                and self._history_head(snap.actual) ==
                (snap.history_instance, snap.history_revision))

    def _consent(self):
        worker = getattr(self.orch, "autonomy", None)
        return SessionCommandConsent(getattr(self.orch, "permission_ledger", None),
                                     getattr(worker, "govern_enqueue", None))

    def _consent_key(self, source):
        return pending_key(source)

    async def handle(self, source, text, delivery):
        if source.channel != "telegram":
            return None
        service = lifecycle(self.orch)
        try:
            change = session_commands.parse(text)
        except session_commands.ChangeRefused:
            return None     # the channel handler judges the sender, then says what is wrong
        operation = "undo" if change is not None and change.kind == "undo" else (
            "reset" if service.reset_requested(text) else None)
        # A store that never held the setting asks; the shipped value is not to (H316).
        if operation is None or self.orch.get_setting("channels.confirm_conversation_changes", True) is not True:
            return None
        if (delivery.get("pending_input_eligible", True) is not True
                or not self._owner(source, delivery)):
            # H058: a non-owner's /new, /reset or /undo gets the access gate's audited
            # refusal; an owner turn that is not eligible here (an attachment) keeps this one.
            from ..orchestrator import current_principal

            judge = getattr(self.orch, "_slash_access_denial", None)
            denied = (await judge(text, reset_trigger=operation == "reset")
                      if callable(judge) and current_principal().admin is not True else None)
            return EphemeralReply(denied.reply if denied is not None
                                  else "Only the current owner can confirm this conversation change.")
        from ..after_turn import settled
        from ..orchestrator import TURN_BUSY_REPLY
        from ..turn_runtime import refusal_reply

        shared = shares_conversation(self.orch.get_setting, source)
        base = self.orch._session_id_default if shared else build_session_key(source)
        try:
            async with AsyncExitStack() as locks:
                if not await locks.enter_async_context(self.orch.turn_lease(base)):
                    return EphemeralReply(refusal_reply(TURN_BUSY_REPLY))
                state, actual = self._actual(service, base, shared)
                if not await locks.enter_async_context(self.orch.turn_lease(actual)):
                    return EphemeralReply(refusal_reply(TURN_BUSY_REPLY))
                if not self._route_current(service, source, delivery, base,
                                           state.generation, actual, shared):
                    return EphemeralReply("Conversation or authority changed; nothing was applied.")
                await settled(self.orch, actual)      # H426: what is left or undone is on disk first
                conversation = getattr(self.orch.memory, "conversation", None)
                if conversation is None:
                    raise RewindRefused("conversation history unavailable")
                if actual not in conversation.sessions:
                    # Loading an existing transcript is a read-only prerequisite:
                    # never create an unknown session to make /undo appear valid.
                    expected_history = state.active or self._clock(actual) is not None
                    resumed = await self.orch.memory.resume_session(actual)
                    if not self._route_current(service, source, delivery, base,
                                               state.generation, actual, shared):
                        return EphemeralReply("Conversation or authority changed; nothing was applied.")
                    if not resumed and expected_history:
                        raise RewindRefused("existing conversation transcript unavailable")
                history_instance, history_revision = self._history_head(actual)
                snap = _Snapshot(base, state.generation, actual, self._clock(actual),
                                 history_instance, history_revision, shared,
                                 getattr((getattr(self.orch, "channels", None) or {}).get(source.channel),
                                         "_pending_callback_generation", None))
                if operation == "undo" and snap.clock is None:
                    return EphemeralReply("There is no conversation to undo; nothing changed.")
            key = self._consent_key(source)
            consent = self._consent()
            status = consent.check(key, operation)
            if status == "deny":
                return EphemeralReply("This conversation change is denied; nothing changed.")
            choice = None
            if status != "allow":
                question = (f"Undo the last {change.count} exchanges?" if operation == "undo" and change.count > 1
                            else "Undo the last exchange?" if operation == "undo"
                            else "Start a new conversation? Your existing conversation stays saved.")
                choice = await self.pending.confirmation(operation, question)
                if choice not in {"once", "always"}:
                    return EphemeralReply("Conversation change cancelled; nothing changed.")
            async with AsyncExitStack() as locks:
                if not await locks.enter_async_context(self.orch.turn_lease(base)):
                    return EphemeralReply(refusal_reply(TURN_BUSY_REPLY))
                if not await locks.enter_async_context(self.orch.turn_lease(snap.actual)):
                    return EphemeralReply(refusal_reply(TURN_BUSY_REPLY))
                status = consent.check(key, operation)
                if (not self._current(snap, service, source, delivery) or status == "deny"
                        or (choice is None and status != "allow")):
                    return EphemeralReply("Conversation or authority changed; nothing was applied.")
                notice = ""
                if choice == "always":
                    try:
                        task_id = consent.request_always(key, operation, f"{source.channel}:{source.sender}")
                        notice = f" Permanent approval is pending in Decision Inbox (task {task_id})."
                    except Exception:
                        notice = " Permanent approval could not be requested; this applies once only."
                def authorize():
                    return self._current(snap, service, source, delivery)
                if operation == "reset":
                    result = await service.run(source, text, shared=shared, authorize_reset=authorize)
                elif not await self._ends_with_exchange(snap.actual, change):
                    result = await service.change(source, change, shared=shared, authorize=authorize)
                else:
                    turns = await self.orch.memory.get_history(snap.actual)
                    removed = session_commands.undone(turns, session_commands.exchanges(self.orch, turns), change)
                    await undo_last_exchange(self.orch.memory, snap.actual, snap.clock,
                                             authorize=authorize)
                    if not session_commands.messages(self.orch, removed.turns):
                        await asyncio.to_thread(drop_automatic_name, self.orch.checkpoints, snap.actual)
                    service.store.touch(base, service.now(), source.channel, session_type(source))
                    result = await session_commands.report(self.orch, snap.actual, removed)
                # The prompt taken back is there to be edited: that notice is never deleted.
                return EphemeralReply(result + notice, 0 if operation == "undo" else None)
        except session_commands.ChangeRefused as exc:
            return EphemeralReply(exc.reply)
        except (SessionResetError, RewindRefused, OSError, ValueError):
            return EphemeralReply("Conversation change unavailable; nothing was applied.")
