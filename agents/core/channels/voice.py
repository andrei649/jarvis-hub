"""
voice.py — Voice channel adapter.

Wraps the VoicePipeline (wake word -> STT -> TTS cycle)
into a ChannelAdapter that the orchestrator can route through.
"""

import asyncio
import logging
from typing import Callable, Optional

from .base import ChannelAdapter
from .catalog import SHIPPED
from .send_result import SendResult
from ..voice import mic
from ..voice.pipeline import VoicePipeline

logger = logging.getLogger("jarvis.channels.voice")


class VoiceChannel(ChannelAdapter):
    descriptor = SHIPPED["voice"]

    def __init__(self, handler: Optional[Callable] = None,
                 wake_words: Optional[list[str]] = None):
        super().__init__("voice", handler)
        self.wake_words = wake_words or ["jarvis", "hub"]
        self.pipeline: Optional[VoicePipeline] = None

    #: The hub's own pipeline, as a microphone lease (H247).
    SURFACE = "host:hub"
    #: How long a start waits for the pipeline to fail. One that listens never returns.
    SETTLE_SECONDS = 1.0

    async def start(self):
        # H247: the hub's always-on listener opens the microphone only with a lease — the
        # owner's consent (voice.mic_surfaces) and no other surface on this machine
        # holding it. A take-over pauses the pipeline; giving the mic back starts it again.
        self._running = True
        self._loop = asyncio.get_running_loop()
        try:
            mic.ARBITER.arm("host", "hub", device=mic.HOST_DEVICE)
        except mic.MicRefused as refused:
            logger.info("Voice channel: the host microphone stays closed (%s)", refused.message)
            return
        mic.ARBITER.on_change(self.SURFACE, self._on_lease)
        await self._run_pipeline()
        logger.info("Voice channel started")

    async def _run_pipeline(self):
        self.pipeline = VoicePipeline(on_transcription=self.handle_transcription)
        await self.set_wake_words(self.wake_words)
        # H118: the pipeline's start ends when it stops listening, so it runs beside the
        # channel's own start. What fails at once (no microphone) still fails the start.
        self._listening = asyncio.create_task(self.pipeline.start())
        self._listening.add_done_callback(self._listening_ended)
        done, _ = await asyncio.wait({self._listening}, timeout=self.SETTLE_SECONDS)
        if done:
            self._listening.result()

    @staticmethod
    def _listening_ended(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None:
            logger.error("Voice pipeline ended: %s", type(task.exception()).__name__)

    def _on_lease(self, state: str) -> None:
        if state == "paused":
            if self.pipeline:
                self.pipeline.stop()
                self.pipeline = None
        elif state == "armed" and self._running and self.pipeline is None:
            loop = getattr(self, "_loop", None)
            if loop is not None and not loop.is_closed():
                loop.call_soon_threadsafe(lambda: loop.create_task(self._run_pipeline()))

    async def stop(self):
        self._running = False
        if self.pipeline:
            self.pipeline.stop()
            self.pipeline = None
        mic.ARBITER.stop(self.SURFACE)
        await self.close_lanes()
        logger.info("Voice channel stopped")

    def delivery_state(self):
        if not self.pipeline or not self.pipeline.tts:
            return False, "Speech output is not running on this hub."
        return super().delivery_state()

    async def send(self, message: str, **kwargs) -> SendResult:
        if not self.pipeline or not self.pipeline.tts:
            logger.warning("TTS not available")
            return SendResult.refused("no_speech_output")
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
            await self.pipeline._play_audio(audio_path)
        except Exception as e:
            # A part of it may have been heard, so it is never spoken again by itself.
            logger.error(f"Voice send error: {e}")
            return SendResult.unconfirmed("playback_failed")
        return SendResult.sent()

    def session_key(self, options: dict):
        # One microphone, one conversation.
        return "default"

    async def handle_transcription(self, text: str) -> Optional[str]:
        # DEBUG, not INFO: the transcript is spoken user content. Keeping it below
        # the default level keeps it out of the default-INFO sink (stderr and the
        # opt-in rotating file log, H23.11) unless an operator explicitly enables DEBUG.
        logger.debug(f"Voice transcription: {text[:60]}")
        return await self.receive(text)

    async def set_wake_words(self, words: list[str]):
        self.wake_words = words
        detector = getattr(self.pipeline, "detector", None)
        if detector:
            detector.WAKE_WORDS = words
            logger.info(f"Wake words updated: {words}")
