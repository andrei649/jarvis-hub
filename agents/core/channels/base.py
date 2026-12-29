"""
base.py — what every channel adapter shares.

Each channel (voice, web, telegram) supplies its transport and registers with the
orchestrator for routing. What a conversation needs on every channel lives here once (H090):

* **One answer to a send.** ``send`` always answers a :class:`~.send_result.SendResult`, whatever
  the adapter's own code returns or raises.
* **One resend rule** (:meth:`ChannelAdapter.with_retry`): a message is sent again only when it
  surely did not arrive and waiting helps, at most twice.
* **One typing sign** (:meth:`ChannelAdapter.typing`): shown again and again while a turn runs, on
  a channel whose descriptor says it can.
* **One sign on the message itself** (:meth:`ChannelAdapter.show_turn_sign`): that its turn runs, and
  how it ended, on a channel whose descriptor says it can (:mod:`.turn_sign`).
* **A message of its own changed or taken back** (:meth:`ChannelAdapter.edit_message`,
  :meth:`ChannelAdapter.delete_message`); a channel that cannot raises instead of doing nothing.
* **One reply written in place** (:meth:`ChannelAdapter.begin_stream`) and one line that says a long
  turn still works (:meth:`ChannelAdapter.show_progress`), on a channel that can edit a message.
* **One conversation at a time** (:meth:`ChannelAdapter.in_session`): the turns of one conversation
  run in the order they came, different conversations side by side.
"""

import asyncio
import contextlib
import functools
import inspect
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Hashable
from typing import Any, Callable, ClassVar, Optional

from ..native_human_wait import PersonWaits, watch_person_waits
from .chat_lanes import ChatLanes
from .descriptor import ChannelDescriptor
from .reconnect import ChannelHealth
from .send_result import SendResult, absorb, kind_of, result_of

logger = logging.getLogger("jarvis.channels")

#: The waits before a message that could not be handed over is tried a second and a third time.
RESEND_AFTER_S = (0.5, 1.5)
#: A platform that asks to wait is waited for once, and not at all when it asks for longer than
#: this: the caller is told how long.
MAX_ASKED_WAIT_S = 10.0
#: No resend starts later than this after the first try, so a dead line never holds a turn.
RESEND_WINDOW_S = 12.0
#: A turn answered faster than this shows no typing sign.
TYPING_AFTER_S = 1.5
#: How often the sign is shown again (Telegram drops it after five seconds).
TYPING_EVERY_S = 4.0
#: At stop, how long the turns already in their conversations' lanes get to finish.
LANE_DRAIN_BUDGET = 2.0


class UnsupportedChannelOperation(RuntimeError):
    """This channel cannot do what was asked, and says so instead of doing nothing (H683)."""


async def _resend_pause(seconds: float) -> None:
    await asyncio.sleep(seconds)


def _outbound_safe(send):
    """H069: *send* with the transport gate in front of it — the agent's silence token is
    not sent (and counts as delivered), except already-policy-checked job output;
    every delivered text is sanitized first
    (:mod:`.outbound_safety`), copied to the inbox thread of its chat
    (:mod:`.turn_answers`), and has a receipt (H081) when the caller does not write one.
    H090: the transport runs under the common resend rule, and the answer is a ``SendResult``."""

    @functools.wraps(send)
    async def safe_send(self, message, *args, **kwargs) -> SendResult:
        from . import delivery_ledger, media_delivery, outbound_safety, turn_answers
        from .manager import ChannelManager, _delivery_target

        # JobRunner already applied the agent-silence policy. Script-only output
        # is literal data, even when it happens to equal the agent's token.
        # Consume this private marker here; transports still receive sanitized text.
        literal_job_output = kwargs.pop("_literal_job_output", False)
        if not literal_job_output and outbound_safety.is_silence(message):
            logger.info("Channel %s: the reply was the agent's silence token; nothing sent",
                        getattr(self, "channel_id", "?"))
            return SendResult.sent("silence")
        clean = outbound_safety.sanitize_outbound(message)
        if not (literal_job_output or self.descriptor.supports_media or kwargs.get("plain") is True):
            clean = media_delivery.unattached(clean)
        channel = getattr(self, "channel_id", "?")
        target = args[0] if args else _delivery_target(channel, self, kwargs)

        async def transport() -> SendResult:
            return await self.with_retry(lambda: send(self, clean, *args, **kwargs))

        if delivery_ledger.watched():
            return await turn_answers.reported(channel, target, clean, transport)
        options = {**kwargs, "chat_id": args[0]} if args and channel == "telegram" else kwargs
        return await ChannelManager._ledgered(
            channel, self, clean, options, None, transport,
            answer=not turn_answers.is_claimed(), reply=True)

    safe_send.__outbound_safe__ = True
    return safe_send


class ChannelAdapter(ABC):
    #: What this channel can display and how much of it (Hermes absorption 4a). The
    #: default is the honest minimum — plain text, no cap, no edits — so an adapter that
    #: declares nothing is rendered conservatively rather than assumed capable.
    descriptor: ClassVar[ChannelDescriptor] = ChannelDescriptor()

    #: The lanes of this channel's conversations (class default: a channel built without
    #: ``__init__`` has none yet).
    _lanes: Optional[ChatLanes] = None
    #: ``Gateway.pre_lane_interrupt``: a message that will wait for the running turn of its
    #: conversation may stop code that turn runs (H595). Unset, it only waits.
    pre_turn_interrupt: Optional[Callable] = None

    def __init_subclass__(cls, **kwargs):
        # H069: every adapter's own ``send`` passes the outbound gate, whoever calls it
        # (the manager, a job, the adapter itself). A synchronous test double is left as
        # it is: wrapping it would turn its bool into a coroutine.
        super().__init_subclass__(**kwargs)
        send = cls.__dict__.get("send")
        if (send is not None and inspect.iscoroutinefunction(send)
                and not getattr(send, "__outbound_safe__", False)):
            cls.send = _outbound_safe(send)

    def __init__(self, channel_id: str, handler: Optional[Callable] = None):
        self.channel_id = channel_id
        self.handler = handler
        self._running = False

    @property
    def health(self) -> ChannelHealth:
        """H100: what the status surface says about this channel's connection (created on
        first use, so an adapter built without ``__init__`` still has one)."""
        health = self.__dict__.get("_health")
        if health is None:
            health = self.__dict__["_health"] = ChannelHealth()
        return health

    def health_snapshot(self) -> dict:
        """Connection health for ``GET /status``: state, error kind, failures in a row,
        seconds to the next retry, the fatal reason. Kinds and counts only."""
        row = self.health.snapshot()
        if row["state"] == "idle" and getattr(self, "_running", False):
            row["state"] = "running"
        return row

    def delivery_state(self) -> tuple[bool, Optional[str]]:
        """(can a scheduled message leave now, what the owner should know). Shown where a
        destination is chosen; the send itself still decides. Never names an account."""
        state = self.health_snapshot()["state"]
        if state in ("fatal", "stopped"):
            return False, "The channel stopped. Check its connection."
        if state == "retrying":
            return True, "Reconnecting."
        return True, None

    def attachment_guidance(self) -> str:
        """H107: how the model attaches a file to the reply of the turn running now, or "" when
        this channel or this turn carries none."""
        return ""

    @abstractmethod
    async def start(self):
        ...

    @abstractmethod
    async def stop(self):
        ...

    @abstractmethod
    async def send(self, message: str, **kwargs) -> SendResult:
        """Hand *message* to the platform. An adapter's own code may answer a ``SendResult`` or a
        plain bool (a failure's cause goes to ``delivery_ledger.note_send_failure``) and may raise;
        its caller always gets a ``SendResult``."""

    # ── the one resend rule ──────────────────────────────────────────────────────

    async def with_retry(self, attempt: Callable[[], Awaitable]) -> SendResult:
        """Run *attempt* (one message, or one part of it) and answer how it ended. It runs again,
        at most twice, only when nothing of it can have arrived and waiting helps: the platform
        could not be reached, or asked for a short wait (granted once). A failure that may have arrived, or that
        a second try would only repeat, is final. Nested calls resend at the innermost one."""
        from . import delivery_ledger

        with delivery_ledger.outcome_scope() as outcome:
            if outcome.first_try is None:
                outcome.first_try = time.monotonic()
            for tries in range(len(RESEND_AFTER_S) + 1):
                outcome.forget_failure()
                try:
                    value: Any = await attempt()
                except Exception as exc:
                    value = False
                    delivery_ledger.note_send_failure(exc=exc)
                    if outcome.kind == "error":
                        # Nothing says how far the request got before the adapter raised.
                        outcome.kind, outcome.family, outcome.ambiguous = type(exc).__name__, "unknown", True
                    logger.warning("Channel %s: a send failed (%s)",
                                   getattr(self, "channel_id", "?"), type(exc).__name__)
                if absorb(value, outcome):
                    break
                wait = self._resend_wait(outcome, tries)
                if wait is None:
                    outcome.settled = True
                    break
                outcome.resends += 1
                logger.info("Channel %s: sending again in %.1f s (%s)",
                            getattr(self, "channel_id", "?"), wait, kind_of(outcome))
                await _resend_pause(wait)
            return result_of(value, outcome)

    @staticmethod
    def _resend_wait(outcome, tries: int) -> Optional[float]:
        """Seconds until the failed message may go again, or None when it must not."""
        if outcome.settled or outcome.partial or outcome.ambiguous or tries >= len(RESEND_AFTER_S):
            return None
        kind, wait = kind_of(outcome), None
        if kind == "not_connected":
            wait = RESEND_AFTER_S[tries]
        elif kind == "rate_limited" and tries == 0 and 0 < (outcome.retry_after or 0) <= MAX_ASKED_WAIT_S:
            wait = float(outcome.retry_after)
        if wait is None or time.monotonic() + wait - outcome.first_try > RESEND_WINDOW_S:
            return None
        return wait

    # ── the typing sign ──────────────────────────────────────────────────────────

    def typing_target(self, options: dict) -> Optional[Hashable]:
        """The chat that is shown the sign while the turn received with *options* runs, or None."""
        return None

    async def _show_typing(self, target: Hashable) -> None:
        """Show the platform's sign in *target* once. Only a channel that declares it has one."""
        return None

    @contextlib.asynccontextmanager
    async def typing(self, target: Optional[Hashable]):
        """Show *target* that an answer is being worked on, until the block ends. It rests while the
        turn waits for a person's answer. The sign is cosmetic: a platform that does not take it
        changes nothing."""
        if target is None or not self.descriptor.supports_typing:
            yield
            return
        with watch_person_waits() as waits:
            ended = asyncio.Event()
            beat = asyncio.create_task(self._keep_typing(target, waits, ended), name=f"{self.channel_id}-typing")
            try:
                yield
            finally:
                ended.set()
                beat.cancel()
                # Not later than the turn: a sign shown after the answer would announce another one.
                await asyncio.wait({beat}, timeout=1.0)

    async def _keep_typing(self, target: Hashable, waits: PersonWaits, ended: asyncio.Event) -> None:
        pause = TYPING_AFTER_S
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(ended.wait(), pause)
            if ended.is_set():
                return
            pause = TYPING_EVERY_S
            if waits.open:
                continue
            try:
                await self._show_typing(target)
            except Exception as exc:
                logger.debug("Channel %s: no typing sign (%s)", self.channel_id, type(exc).__name__)

    # ── the sign on a message (H105) ─────────────────────────────────────────────

    def turn_sign_target(self, options: dict) -> Optional[tuple[Any, int]]:
        """``(chat, message id)`` of the message received with *options*, or None for no sign."""
        return None

    async def show_turn_sign(self, chat: Any, message_id: int, state: Optional[str]) -> bool:
        """Put the sign for *state* on that message, in place of the one there; None takes it off.
        False only when the platform may take it a little later."""
        return True

    # ── a reply written in place (H068) ──────────────────────────────────────────

    def begin_stream(self, chat_id=None, **options) -> Any:
        """The draft of a reply that is written in place, or None. A channel whose descriptor says
        ``supports_edit`` supplies it (:mod:`.reply_stream` says what a draft does)."""
        return None

    async def edit_message(self, chat: Any, message_id: int, text: str) -> Optional[bool]:
        """Put *text* in place of the message Nerva sent as *message_id*. None: nobody knows
        whether it is there, so it must not be sent once more. A channel that cannot raises."""
        raise UnsupportedChannelOperation(f"{self.channel_id} cannot edit a message")

    async def delete_message(self, chat: Any, message_id: int) -> SendResult:
        """Take back the message Nerva sent as *message_id*; one that is gone already counts. Who
        may ask for it is judged by ``ChannelManager.delete_reply``. A channel that cannot raises."""
        raise UnsupportedChannelOperation(f"{self.channel_id} cannot delete a message")

    def being_written(self, chat: Any, message_id: int) -> bool:
        """Whether that message is a reply that is still being written in place."""
        return False

    def answered_message(self) -> Optional[tuple[Any, int]]:
        """``(chat, message id)`` of the message that the message being handled now is a reply to."""
        return None

    def stop_reading(self, chat: str, topic: str = "", *, asker: str | None = None) -> bool:
        """End the reading aloud of an answer in this chat, whose words are there already (H528). *asker*:
        only when the answer is for that person. Whether one was ended."""
        return False

    def message_on_its_way(self) -> bool:
        """Whether the chat being handled now has a message whose turn is about to begin."""
        return False

    async def show_progress(self, target: Hashable, line: str, *, message_id: Optional[int] = None) -> Optional[int]:
        """Show *line* in *target* as a message that rings no phone, or change the one that shows
        it. Its id; 0 when the platform surely did not take it, None when nobody knows."""
        return None

    async def clear_progress(self, target: Hashable, message_id: int, instead: str) -> bool:
        """Remove that message, or leave *instead* in it when the platform will not."""
        return False

    # ── one conversation at a time ───────────────────────────────────────────────

    def session_key(self, options: dict) -> Optional[Hashable]:
        """The conversation of a message received with *options*; its turns run one after another.
        None: the adapter has already put this message in its conversation's lane."""
        return None

    @staticmethod
    def beside_lane(text: str) -> Optional[str]:
        """The lane of a message that must not wait for its conversation's running turn, or None.
        H414: a ``/btw`` is asked beside that turn. H065: an approval never waits behind a side
        question's model call. H072: nor does a look at, or a stop of, background work. H060: nor
        a stop, which must never wait behind the turn it stops. H683: nor ``/cancel``, for the
        same reason, nor ``/delete``; each has a lane of its own, because it may wait for a moment
        and a stop must not wait behind it."""
        from ..commands import side_question_command_name

        name = side_question_command_name(text)
        if name is None:
            return None
        return ("approval" if name in {"approve", "deny"}
                else "background" if name in {"bg", "agents"}
                else "control" if name in {"stop", "pause", "resume", "queue"}
                else name if name in {"cancel", "delete"}
                else "side-question")

    def run_in_session(self, key: Hashable, turn: Callable[[], Awaitable]) -> asyncio.Task:
        """Put *turn* in the lane of *key* and go on; it runs when the earlier ones have ended."""
        if self._lanes is None:
            self._lanes = ChatLanes(name=self.channel_id)
        return self._lanes.submit(key, turn)

    async def in_session(self, key: Hashable, turn: Callable[[], Awaitable]) -> Any:
        """:meth:`run_in_session`, and wait for what *turn* answers or raises. A turn that is cut
        off when the channel stops answers None."""
        ended: list = []

        async def run() -> None:
            try:
                ended.append((await turn(), None))
            except Exception as exc:
                ended.append((None, exc))

        task = self.run_in_session(key, run)
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            task.cancel()
            raise
        if not ended:
            return None
        answer, failure = ended[0]
        if failure is not None:
            raise failure
        return answer

    async def close_lanes(self, budget: Optional[float] = None) -> None:
        """Give the turns already in their lanes a bounded time to finish (the channel stops)."""
        lanes, self._lanes = self._lanes, None
        if lanes is not None:
            await lanes.drain(LANE_DRAIN_BUDGET if budget is None else budget)

    def lane_usage(self) -> Optional[dict]:
        """H019 — this channel's lane slots (``ChatLanes.usage``) for ``GET /status``; None when
        it holds no lanes."""
        return self._lanes.usage() if self._lanes is not None else None

    # ── a message arrives ────────────────────────────────────────────────────────

    async def receive(self, text: str, **kwargs):
        """One message of a person: its turn runs in its conversation's order, under the typing
        sign, and its answer comes back."""
        if not self.handler:
            return None
        key = self.session_key(kwargs)
        if key is None:
            return await self._answer(text, kwargs)
        beside = self.beside_lane(text)
        if beside is not None:
            key = (beside, key)
        elif callable(self.pre_turn_interrupt):
            self.pre_turn_interrupt(channel=self.channel_id, sender=kwargs.get("sender"),
                                    chat_id=kwargs.get("chat_id"), client_id=kwargs.get("client_id"), text=text)
        return await self.in_session(key, lambda: self._answer(text, kwargs))

    async def _answer(self, text: str, options: dict):
        from . import turn_sign
        from .pairing import HeldReply

        target = self.turn_sign_target(options) if self.descriptor.supports_reactions else None
        async with turn_sign.shown(self, target, after=TYPING_AFTER_S) as sign:
            async with self.typing(self.typing_target(options)):
                answer = await self.handler(text, channel=self.channel_id, **options)
            # A notice (H059, H111) tells the person that the message was not passed on.
            if (sign is not None and sign.state is None and answer is not None
                    and not isinstance(answer, HeldReply)):
                sign.state = turn_sign.DONE
            return answer
