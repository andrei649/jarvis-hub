"""
voice.py — Voice pipeline coordinator.
Manages wake word → STT → response → TTS cycle.

The hub has one microphone and one listener on it at a time. While a sentence is recorded the
recorder has it; while Nerva speaks an :class:`~.echo_guard.EchoGuard` has it, so that a person who
talks over the reply stops it and Nerva's own voice does not (H527); only otherwise is the wake
word looked for, so Nerva saying its own name wakes nobody (H611).
"""

import asyncio
import contextlib
import logging
import threading
import time
from collections import deque
from typing import Callable, Optional

from agents.core.paths import data_path

from . import listening
from .echo_guard import STEP_MS, EchoGuard, is_own_speech
from .stt import STTEngine
from .tts import TTSEngine, discard_clip
from .wake_word import WakeWordDetector

logger = logging.getLogger("jarvis.voice")

RATE = 16_000
#: Mean loudness (of 32768) that is somebody speaking, and the pause that ends what they say.
LOUD = 200
SILENCE_SECS = 1.5
MAX_SECS = 15.0
#: Kept from before it is clear that somebody talks, so the first words are in the recording.
BEFORE_S = 1.2
#: How long a room and a sound card go on after Nerva's last word.
RINGS_S = 0.6
#: How finely the loudness of a clip is known, in milliseconds.
LEVEL_MS = 20
#: How often a playing clip is looked at.
LOOK_S = 0.05
#: The clock of the ear (a test puts the time of its room here).
now = time.monotonic


def _level(pcm: bytes) -> float:
    """How loud 16-bit sound is, 0 to 1."""
    import numpy as np

    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768
    return float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0


class Utterance:
    """What one person says, from the first frame to a pause."""

    def __init__(self, before: bytes = b"", *, started: bool = False) -> None:
        self.began = now()
        self.frames = [before] if before else []
        self.started = started
        self.done = asyncio.Event()
        self._seconds = self._quiet = 0.0

    def add(self, pcm: bytes) -> None:
        import numpy as np

        self.frames.append(pcm)
        seconds = len(pcm) / 2 / RATE
        self._seconds += seconds
        if np.abs(np.frombuffer(pcm, dtype=np.int16).astype(np.int32)).mean() > LOUD:
            self.started, self._quiet = True, 0.0
        elif self.started:
            self._quiet += seconds
        if self._seconds >= MAX_SECS or (self.started and self._quiet >= SILENCE_SECS):
            self.done.set()


class VoicePipeline:
    #: Called at once when somebody talks over the reply: whether the answer itself is to end too.
    on_interrupt: Callable[[bool], None] | None = None
    _recording: Utterance | None = None      # what somebody says right now
    _interruption: Utterance | None = None   # ... when it began over Nerva's voice; the next thing to answer
    _speaking = 0
    _exchanges = 0
    _rings_until = 0.0
    _guard: EchoGuard | None = None
    _talk_over = "stop"
    _voice: asyncio.Lock | None = None       # one sound at a time
    _said: tuple[tuple[str, float], ...] = ()    # what Nerva said last, and until when
    _heard_from = float("inf")
    _playing: tuple[list[float] | None, Callable[[], float]] | None = None

    def __init__(self, on_transcription: Callable = None):
        self.detector = WakeWordDetector(callback=self._on_wake_word)
        self.detector.taken = self._take
        from ..settings_db import get_value
        self.stt = STTEngine(model_size=get_value("voice", "stt_model_size", "medium"), device="auto")
        self.tts = TTSEngine(default_voice=get_value("voice", "tts_voice", "auto"))
        self.on_transcription = on_transcription
        self._running = False
        self._last_audio: Optional[str] = None

    async def start(self):
        self._running = True
        for left in TEMP_DIR.glob("input_*.wav"):       # of an earlier version, or of a hub that was ended
            discard_clip(left)
        logger.info("Voice pipeline started")
        await self.detector.start()

    def stop(self):
        self._running = False
        if self._recording is not None:           # the microphone is given up: what it was hearing is not kept
            self._recording.frames, self._recording.started = [], False
            self._recording.done.set()
            self._recording = None
        self.detector.stop()
        listening.set_state(listening.HUB, "off")
        logger.info("Voice pipeline stopped")

    def _on_wake_word(self, word: str):
        logger.info(f"Wake: {word}")
        task = asyncio.create_task(self._capture_and_process(word))
        # B6: surface exceptions from the fire-and-forget capture task.
        task.add_done_callback(
            lambda t: logger.error("wake-word processing failed: %s", t.exception(), exc_info=t.exception())
            if not t.cancelled() and t.exception() else None)

    async def _capture_and_process(self, wake_word: str):
        # H222: say what the host's mic path is doing, and fall back when it is done.
        self._exchanges += 1
        try:
            while True:
                listening.set_state(listening.HUB, "listening")
                await self._answer_one(await self._what_was_said())
                if self._interruption is None:
                    return
        finally:
            self._exchanges -= 1
            self._interruption = None
            listening.set_state(listening.HUB, "armed" if self.detector.running else "off")

    async def _what_was_said(self) -> Optional[str]:
        interruption, self._interruption = self._interruption, None
        if interruption is None:
            return await self._record_audio()
        return await self._recorded(interruption)

    async def _answer_one(self, audio_path: Optional[str]) -> None:
        """Answer one recording, if somebody said something in it."""
        if not audio_path:
            return
        async with listening.holding(listening.HUB, "thinking"):
            try:
                text = await self.stt.transcribe_async(audio_path)
            finally:
                discard_clip(audio_path)    # what the microphone heard is kept as text or not at all
            if not text or text == "[silence]":
                return

            if is_own_speech(text, [words for words, until in self._said if until > self._heard_from - RINGS_S]):
                logger.info("The microphone heard only what Nerva was saying")
                return
            logger.info(f"STT: {text}")
            response = await self.on_transcription(text) if self.on_transcription else None
            audio_out = await self.tts.speak(response) if response else None
        if audio_out:
            await self.say(audio_out, response)

    # ── one microphone ───────────────────────────────────────────────────────────

    def _take(self, pcm: bytes) -> bool:
        """A frame of the open microphone, before the wake word is looked for in it. True: it was ours,
        and "Jarvis" from the loudspeaker wakes nobody."""
        if self._recording is not None:
            self._recording.add(pcm)
            if self._recording.done.is_set():
                self._recording = None
            return True
        if self._speaking and (self._playing is not None or now() < self._rings_until):
            self._beside_own_voice(pcm)
            return True
        if self._speaking and self._guard is not None:      # it works in silence: talk in the room stops nothing
            self._guard.rest()
            self._before.clear()
        return now() < self._rings_until

    def _beside_own_voice(self, pcm: bytes) -> None:
        if self._talk_over == "off":
            return
        if self._guard is None:
            self._guard, self._before = EchoGuard(), deque(maxlen=int(BEFORE_S * 1000 / STEP_MS))
        at_ms, step = now() * 1000, int(RATE * STEP_MS / 1000) * 2
        parts = [pcm[at:at + step] for at in range(0, len(pcm), step)]
        for number, part in enumerate(parts, start=1 - len(parts)):
            self._before.append(part)
            if self._interruption is None and self._guard.hear(
                    at_ms + number * STEP_MS, _level(part), self._own_level(number * STEP_MS)) == "barge":
                logger.info("Somebody talks over the reply")
                self._recording = self._interruption = Utterance(b"".join(self._before), started=True)
                self._before.clear()
                if self.on_interrupt is not None:
                    self.on_interrupt(self._talk_over == "stop")

    def _own_level(self, ago_ms: float) -> float | None:
        """How loud Nerva was *ago_ms* (0 or less) from now; None when it plays and nobody can say."""
        if self._playing is None:
            return 0.0
        levels, position = self._playing
        if levels is None:
            return None
        at = int((position() + ago_ms) / LEVEL_MS)
        return levels[at] if 0 <= at < len(levels) else 0.0

    @contextlib.contextmanager
    def replying(self):
        """Nerva speaks, silences between two sentences included."""
        self._speaking += 1
        if self._speaking == 1:
            from ..settings_db import get_value
            self._talk_over = get_value("voice", "talk_over", "stop")
            if self._guard is not None:
                self._guard.rest()
        try:
            yield
        finally:
            self._speaking -= 1
            self._rings_until = now() + RINGS_S

    async def say(self, path: str, words: str = "") -> bool:
        """Play a clip of *words* of an answer. False when somebody talked over it, or over what came
        just before it: then it is not played."""
        if self._voice is None:
            self._voice = asyncio.Lock()
        async with self._voice:
            return await self._say(path, words)

    async def announce(self, path: str, words: str = "") -> None:
        """Play a clip that belongs to no answer, once whoever talks now has been heard out."""
        while self._interruption is not None or self._recording is not None:
            await asyncio.sleep(LOOK_S)
        await self.say(path, words)

    async def _say(self, path: str, words: str) -> bool:
        if self._interruption is None and self._recording is not None:
            await self._until_over(self._recording)     # somebody who said the wake word is heard out first
        if self._interruption is not None:
            discard_clip(path)
            return False
        with self.replying():
            async with listening.holding(listening.HUB, "speaking"):
                self._said = (*self._said[-9:], (str(words), float("inf")))
                try:
                    await self._play_audio(path)
                finally:
                    self._said = (*self._said[:-1], (str(words), now()))
        if self._interruption is None:
            return True
        if not self._exchanges:                   # an announcement: nobody waits for the answer to it
            self._on_wake_word("")
        return False

    async def _record_audio(self) -> Optional[str]:
        """Record from mic until silence. Returns temp path."""
        if self.detector.running and getattr(self.detector, "taken", None) is not None:
            self._recording = said = Utterance()
            return await self._recorded(said)
        return await asyncio.to_thread(self._record_and_say_so)     # off the event loop

    def _record_and_say_so(self) -> Optional[str]:
        """H222: the recording has the microphone until its thread ends, also when voice is switched off meanwhile."""
        recording = f"recording:{threading.get_ident()}"
        listening.set_held(recording, True)
        try:
            return self._record_audio_blocking()
        finally:
            listening.set_held(recording, False)

    async def _until_over(self, said: Utterance) -> None:
        with contextlib.suppress(TimeoutError):       # a microphone that is lost sends no more frames
            await asyncio.wait_for(said.done.wait(), MAX_SECS + RINGS_S)
        if self._recording is said:
            self._recording = None

    async def _recorded(self, said: Utterance) -> Optional[str]:
        """Wait until *said* is over, then write it down. Returns temp path."""
        await self._until_over(said)
        self._heard_from = said.began
        return self._write(said.frames) if said.started else None

    @staticmethod
    def _write(frames: list[bytes]) -> str:
        import wave

        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        out_path = str(TEMP_DIR / f"input_{abs(hash(str(frames[-1])))}.wav")
        with wave.open(out_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(RATE)
            wf.writeframes(b"".join(frames))
        return out_path

    def _record_audio_blocking(self) -> Optional[str]:
        """Blocking PyAudio capture + wave write — must run in a worker thread."""
        try:
            import numpy as np
            import pyaudio

            CHUNK = 1024
            FORMAT = pyaudio.paInt16
            CHANNELS = 1

            p = pyaudio.PyAudio()
            stream = p.open(format=FORMAT, channels=CHANNELS, rate=RATE,
                           input=True, frames_per_buffer=CHUNK)

            frames = []
            silent_chunks = 0
            silence_threshold = int(RATE / CHUNK * SILENCE_SECS)
            max_chunks = int(RATE / CHUNK * MAX_SECS)
            started = False

            for _ in range(max_chunks):
                data = stream.read(CHUNK, exception_on_overflow=False)
                frames.append(data)
                audio_np = np.frombuffer(data, dtype=np.int16)
                volume = np.abs(audio_np).mean()

                if volume > LOUD:
                    started = True
                    silent_chunks = 0
                elif started:
                    silent_chunks += 1

                if started and silent_chunks >= silence_threshold:
                    break

            stream.stop_stream()
            stream.close()
            p.terminate()

            if not frames or not started:
                return None

            return self._write(frames)

        except Exception as e:
            logger.error(f"Record error: {e}")
            return None

    async def _play_audio(self, path: str):
        """Play a clip from the TTS engine, then delete it (it is played once)."""
        try:
            import pygame
            pygame.mixer.init()
            pygame.mixer.music.load(path)
            listens = getattr(getattr(self, "detector", None), "running", False)
            levels = await asyncio.to_thread(clip_levels, pygame, path) if listens else None
            pygame.mixer.music.play()
            self._playing = (levels, pygame.mixer.music.get_pos)
            try:
                while pygame.mixer.music.get_busy():
                    if self._interruption is not None:
                        pygame.mixer.music.stop()
                        break
                    await asyncio.sleep(LOOK_S)
            finally:
                self._playing = None
                pygame.mixer.music.unload()   # Windows cannot delete a file the mixer holds
        except Exception as e:
            logger.error(f"Playback error: {e}")
        finally:
            discard_clip(path)


def clip_levels(pygame, path: str) -> list[float] | None:
    """How loud a clip is, one level (of 40 ms) for every LEVEL_MS; None when that cannot be known."""
    try:
        rate, depth, channels = pygame.mixer.get_init()
        if depth != -16:
            return None
        raw, hop = pygame.mixer.Sound(path).get_raw(), int(rate * LEVEL_MS / 1000) * 2 * channels
        return [_level(raw[at:at + 2 * hop]) for at in range(0, len(raw), hop)]
    except Exception as exc:
        logger.debug("the loudness of a clip is not known (%s)", type(exc).__name__)
        return None


TEMP_DIR = data_path("audio")
