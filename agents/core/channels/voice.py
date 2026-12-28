"""
voice.py — Voice channel adapter.

Wraps the VoicePipeline (wake word -> STT -> TTS cycle)
into a ChannelAdapter that the orchestrator can route through.

H100: the channel's health is its microphone's. ``healthy`` while it gives sound, ``retrying`` while a
lost device waits for the next step of the reconnect ladder, and ``stopped`` with the reason when it is
closed on purpose: the owner did not allow it (``not_consented``), another surface has it (``mic_busy``,
``mic_paused``) or a library is missing (``not_installed``). Speaking needs no microphone, so it is judged apart.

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
    _draft: Optional[SpokenDraft] = None
    _stopping: Optional[asyncio.Task] = None

    #: The hub's own pipeline, as a microphone lease (H247).
    SURFACE = "host:hub"
    #: How long a start waits for the first word about the microphone, or for the pipeline to fail.
    SETTLE_SECONDS = 5.0

    async def start(self):
        # H247: the hub's always-on listener opens the microphone only with a lease — the
        # owner's consent (voice.mic_surfaces) and no other surface on this machine
        # holding it. A take-over pauses the pipeline; giving the mic back starts it again.
        self._running = True
        self.health.starting()
        self._loop = asyncio.get_running_loop()
        try:
            mic.ARBITER.arm("host", "hub", device=mic.HOST_DEVICE)
        except mic.MicRefused as refused:
            logger.info("Voice channel: the host microphone stays closed (%s)", refused.message)
            self.health.stopped(refused.code)
            return
        mic.ARBITER.on_change(self.SURFACE, self._on_lease)
        self._listen()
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

    def _listen(self) -> None:
        """Open the microphone and listen, beside whatever else the hub does."""
        first_word = asyncio.Event()
        pipeline = self.pipeline = VoicePipeline(on_transcription=self.handle_transcription)
        pipeline.on_interrupt = self._talked_over
        pipeline.before_question = self._say_what_is_written
        pipeline.on_stop = self._told_to_stop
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
        elif wait is None:
            self.health.stopped(kind)
        else:
            self.health.retrying(kind, wait)
        first_word.set()

    def _on_lease(self, state: str) -> None:
        if state == "paused":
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
            detector.WAKE_WORDS = words
            logger.info(f"Wake words updated: {words}")
