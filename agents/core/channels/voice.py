"""
voice.py — Voice channel adapter.

Wraps the VoicePipeline (wake word -> STT -> TTS cycle)
into a ChannelAdapter that the orchestrator can route through.

H100: the channel's health is its microphone's. ``healthy`` while it gives sound, ``retrying`` while a
lost device waits for the next step of the reconnect ladder, and ``stopped`` with the reason when it is
closed on purpose: the owner did not allow it (``not_consented``), another surface has it (``mic_busy``,
``mic_paused``), a library is missing (``not_installed``), nobody here can hear any of the wake words
(``no_wake_word``) or somebody pressed stop (``mic_stopped``, H602). Speaking needs no microphone, so it is judged apart.
A microphone that was stopped stays closed until somebody starts it again (:meth:`VoiceChannel.listen_again`) or the
channel or the hub is started; a changed setting does not open it.

H527: a reply is said while it is written (:mod:`..voice.early_speech`), and once: what the turn has
already said through this channel is not handed back to the pipeline to be said again.
"""

import asyncio
import contextlib
import contextvars
import functools
import logging
from typing import Callable, Optional

from .base import ChannelAdapter
from .catalog import SHIPPED
from .pending_input_runtime import spoken_at
from .send_result import SendResult
from ..voice import mic
from ..voice.early_speech import SpokenDraft
from ..voice.pipeline import VoicePipeline

logger = logging.getLogger("jarvis.channels.voice")

#: How long a stop waits for the listener to let go of the device.
LISTENER_STOP_S = 0.5
#: Whether the turn of what was just heard has said its answer, and whether a stop phrase ended it since:
#: ``{"said": bool, "over": bool}``.
_TURN: contextvars.ContextVar[dict | None] = contextvars.ContextVar("nerva-spoken-turn", default=None)


def _said() -> None:
    turn = _TURN.get()
    if turn is not None:
        turn["said"] = True


class VoiceChannel(ChannelAdapter):
    descriptor = SHIPPED["voice"]

    def __init__(self, handler: Optional[Callable] = None,
                 wake_words: Optional[list[str]] = None):
        super().__init__("voice", handler)
        self.wake_words = wake_words or ["jarvis", "hub"]
        self.pipeline: Optional[VoicePipeline] = None
        self._listening: Optional[asyncio.Task] = None
        self._turns: list[dict] = []             # of what was heard and is being answered

    #: Ends the turn whose answer is being said (H611); ``Orchestrator.stop_spoken_turn``.
    stop_turn: Optional[Callable] = None
    #: What was said, for whom the wake word names (H533); ``IntentRouter.addressed_by``.
    addressed: Optional[Callable[[str, str], str]] = None
    #: Somebody pressed stop (H602).
    stopped_by_owner = False
    _draft: Optional[SpokenDraft] = None
    _stopping: Optional[asyncio.Task] = None
    _letting_go = False
    _arming: Optional[asyncio.Task] = None

    #: The hub's own pipeline, as a microphone lease (H247).
    SURFACE = "host:hub"
    #: How long a start waits for the first word about the microphone, or for the pipeline to fail.
    SETTLE_SECONDS = 5.0

    async def start(self):
        # H247: the hub's always-on listener opens the microphone only with a lease — the
        # owner's consent (voice.mic_surfaces) and no other surface on this machine
        # holding it. A take-over pauses the pipeline; giving the mic back starts it again.
        self._running, self.stopped_by_owner = True, False
        self._loop = asyncio.get_running_loop()
        if not self._arm():
            return
        # The pipeline listens until the channel stops, so it is a task of its own: a start that
        # waited for it would run into the start budget and be closed again as a failed one.
        listening = self._listening
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._first_word.wait(), self.SETTLE_SECONDS)
        # H118: a listener that broke at once fails the start. A device that is missing does not: it is
        # ``retrying``, and a start that failed would close the channel and end the ladder (H100).
        if listening.done() and (broke := listening.result()) is not None:
            raise broke
        logger.info("Voice channel started")

    def _arm(self, pipeline: Optional[VoicePipeline] = None) -> bool:
        """Ask for this computer's microphone and listen. False when it stays closed; the health says why."""
        self.health.starting()
        try:
            mic.ARBITER.arm("host", "hub", device=mic.HOST_DEVICE)
        except mic.MicRefused as refused:
            logger.info("Voice channel: the host microphone stays closed (%s)", refused.message)
            self.health.stopped(refused.code)
            return False
        mic.ARBITER.on_change(self.SURFACE, self._on_lease)
        self._listen(pipeline)
        return True

    def _arm_beside(self) -> None:
        """The same while the hub works: a new pipeline loads the speech model, which takes seconds, in a thread."""
        async def arm() -> None:
            try:
                pipeline = await asyncio.to_thread(VoicePipeline, on_transcription=self.handle_transcription)
            except Exception as exc:  # noqa: BLE001 — a task that nobody waits for would fail unseen
                logger.error("Voice pipeline failed: %s", type(exc).__name__)
                self.health.failed_fatally("listener_failed")
                return
            if self._running and not self.stopped_by_owner and not self._has_lease():
                self._arm(pipeline)

        if self._arming is None or self._arming.done():
            self._arming = asyncio.create_task(arm(), name="voice-arm")

    def listen_again(self) -> None:
        """Start the microphone that was stopped, or that had nothing to listen for (H602). Asks for consent and for
        the device again."""
        self.stopped_by_owner = False
        if self._running and not self._has_lease():
            self._arm_beside()

    def _has_lease(self) -> bool:
        return mic.ARBITER.lease(self.SURFACE) is not None

    def settings_changed(self, words: object) -> None:
        """The owner's settings were read again: listen for *words*, and as long as this computer may (H533). From any
        thread; most of the time nothing changed."""
        words = [word for word in words if isinstance(word, str)] if isinstance(words, list) else self.wake_words
        loop = getattr(self, "_loop", None)
        if loop is None or loop.is_closed():
            self.wake_words = words
            return
        loop.call_soon_threadsafe(self._follow_settings, words, "host" in mic.ARBITER.allowed())

    def _follow_settings(self, words: list[str], allowed: bool) -> None:
        changed, self.wake_words = words != self.wake_words, words
        if not self._running:
            return
        if self._has_lease():
            if not allowed:
                self._close_microphone("not_consented")
            elif changed and self.pipeline is not None:
                self.pipeline.detector.set_words(words)
        elif allowed and not self.stopped_by_owner and (
                self.health.error == "not_consented" or (changed and self.health.error == "no_wake_word")):
            self._arm_beside()

    def models_changed(self) -> None:
        """A wake word model was set up or removed (H602). From any thread."""
        loop = getattr(self, "_loop", None)
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._follow_models)

    def _follow_models(self) -> None:
        if self._has_lease():
            if self.pipeline is not None:
                self.pipeline.detector.set_words(self.wake_words)
        elif self._running and not self.stopped_by_owner and self.health.error == "no_wake_word":
            self._arm_beside()

    def _close_microphone(self, why: str) -> None:
        """Let go of the microphone and of its lease. The pipeline stays: Nerva can still speak here."""
        if self.pipeline is not None:
            self.pipeline.stop()
        self._give_back()
        self.health.stopped(why)

    def _give_back(self) -> None:
        self._letting_go = True
        try:
            mic.ARBITER.stop(self.SURFACE)
        finally:
            self._letting_go = False

    def _listen(self, pipeline: Optional[VoicePipeline] = None) -> None:
        """Open the microphone and listen, beside whatever else the hub does."""
        first_word = asyncio.Event()
        pipeline = self.pipeline = pipeline or VoicePipeline(on_transcription=self.handle_transcription)
        pipeline.on_interrupt = self._talked_over
        pipeline.before_question = self._say_what_is_written
        pipeline.on_stop = self._told_to_stop
        pipeline.addressed = self.addressed
        detector = getattr(pipeline, "detector", None)
        if detector is not None:
            detector.on_state = functools.partial(self._microphone, pipeline, first_word)
        self._first_word = first_word
        self._listening = asyncio.create_task(self._run_pipeline(pipeline, first_word), name="voice-pipeline")

    async def _run_pipeline(self, pipeline, first_word: asyncio.Event) -> Exception | None:
        """Listen until the pipeline stops. Returns what broke it, for a start that still waits."""
        try:
            if self.pipeline is pipeline:        # not stopped or taken over before this task ran
                await self.set_wake_words(self.wake_words)
                await pipeline.start()
        except Exception as exc:
            logger.error("Voice pipeline failed: %s", type(exc).__name__)
            if self.pipeline is pipeline:
                self._give_back()
                self.health.failed_fatally("listener_failed")
            return exc
        finally:
            first_word.set()
        return None

    def _microphone(self, pipeline, first_word: asyncio.Event, kind: str, wait: Optional[float]) -> None:
        """What the detector says about the microphone, as this channel's health."""
        if self.pipeline is not pipeline:        # it was let go while the device was opening
            pipeline.stop()
            return
        if kind == "listening":
            self.health.ok()
        elif wait is None:                       # nothing listens, so nobody is told that the microphone is taken
            self._close_microphone(kind)
        else:
            self.health.retrying(kind, wait)
        first_word.set()

    def _on_lease(self, state: str) -> None:
        if state == "stopped":
            if self._running and not self._letting_go:       # H602: by a person, who sees it closed at once
                self.stopped_by_owner = True
                self._close_microphone("mic_stopped")
        elif state == "paused":
            if self.pipeline:
                self.pipeline.stop()
                self.pipeline = None
                self.health.stopped("mic_paused")
        elif state == "armed" and self._running and self.pipeline is None:
            loop = getattr(self, "_loop", None)
            if loop is not None and not loop.is_closed():
                loop.call_soon_threadsafe(self._listen_again)

    def _listen_again(self) -> None:
        if self._running and self.pipeline is None:
            self.health.starting()
            self._listen()

    async def stop(self):
        self._running = False
        if self.pipeline:
            self.pipeline.stop()
            self.pipeline = None
        mic.ARBITER.stop(self.SURFACE)
        self.health.stopped()
        if self._listening is not None and not self._listening.done():
            # It ends by itself once its read or its wait does; a device that hangs is left behind.
            await asyncio.wait({self._listening}, timeout=LISTENER_STOP_S)
        self._listening = None
        await self.close_lanes()
        logger.info("Voice channel stopped")

    def delivery_state(self):
        if not self.pipeline or not self.pipeline.tts:
            return False, "Speech output is not running on this hub."
        return True, None                        # the health is the microphone's: speaking does not use it

    async def send(self, message: str, **kwargs) -> SendResult:
        if not self.pipeline or not self.pipeline.tts:
            logger.warning("TTS not available")
            return SendResult.refused("no_speech_output")
        turn = _TURN.get()
        if turn is not None and turn["over"] and any(turn is other for other in self._turns):
            return SendResult.sent()             # H532: silence is what was asked for; what outlives the turn does speak
        _said()
        try:
            audio_path = await self.pipeline.tts.speak(
                message, lang=kwargs.get("lang", "ro")
            )
        except Exception as e:
            logger.error(f"Voice send error: {e}")
            return SendResult.failed("unknown", "speech_failed")
        if not audio_path:
            return SendResult.failed("unknown", "speech_failed")
        try:
            await self.pipeline.announce(audio_path, message)
        except Exception as e:
            # A part of it may have been heard, so it is never spoken again by itself.
            logger.error(f"Voice send error: {e}")
            return SendResult.unconfirmed("playback_failed")
        return SendResult.sent()

    def begin_stream(self, chat_id=None, **options):
        """The reply said while it is written; None when this hub cannot speak."""
        if not self.pipeline or not self.pipeline.tts:
            return None
        self._draft = SpokenDraft(self.pipeline, begun=_said)
        return self._draft

    def _talked_over(self, stop: bool) -> None:
        """Somebody talks over what is being said: no more of it is, and with *stop* an answer that is
        still being written ends (H611)."""
        draft = self._draft
        if draft is None or not draft.started:
            return
        draft.cut = True                     # now: the turn can end before the sound does, with words of its own
        if stop and draft.being_written and callable(self.stop_turn):
            self._stopping = asyncio.create_task(self.stop_turn(), name="stop-spoken-turn")

    async def _say_what_is_written(self) -> None:
        """What the turn wrote before its question is heard before it (H316)."""
        if self._draft is not None:
            await self._draft.catch_up()

    def _told_to_stop(self) -> None:
        """A stop phrase (H532): nothing more is said, and an answer that is being worked on ends, heard or not."""
        for turn in self._turns:
            turn["over"] = True
        if self._draft is not None:
            self._draft.cut = True
        if callable(self.stop_turn):
            self._stopping = asyncio.create_task(self.stop_turn(), name="stop-spoken-turn")

    def session_key(self, options: dict):
        # One microphone, one conversation.
        return "default"

    async def handle_transcription(self, text: str) -> Optional[str]:
        # DEBUG, not INFO: the transcript is spoken user content. Keeping it below
        # the default level keeps it out of the default-INFO sink (stderr and the
        # opt-in rotating file log, H23.11) unless an operator explicitly enables DEBUG.
        logger.debug(f"Voice transcription: {text[:60]}")
        turn = {"said": False, "over": False}
        self._turns.append(turn)
        token = _TURN.set(turn)
        try:
            # H316: a question of this turn is asked and answered at the microphone it came from.
            with spoken_at(self.pipeline):
                answer = await self.receive(text)
        finally:
            _TURN.reset(token)
            self._turns = [other for other in self._turns if other is not turn]
        return None if turn["said"] or turn["over"] else answer

    async def set_wake_words(self, words: list[str]):
        self.wake_words = words
        detector = getattr(self.pipeline, "detector", None)
        if detector:
            detector.set_words(words)
            logger.info(f"Wake words updated: {words}")
