"""
voice.py — Voice pipeline coordinator.
Manages wake word → STT → response → TTS cycle.

The hub has one microphone and one listener on it at a time. While a sentence is recorded the
recorder has it; while Nerva speaks an :class:`~.echo_guard.EchoGuard` has it, so that a person who
talks over the reply stops it and Nerva's own voice does not (H527); only otherwise is the wake
word looked for, so Nerva saying its own name wakes nobody (H611).

A stop phrase that is all somebody said ends the conversation and the answer that is on its way, and asks
nothing. Short tones say when to speak, that it was heard, that Nerva still works and that it is over (H532).
"""

import asyncio
import contextlib
import logging
import threading
import time
from collections import deque
from typing import Awaitable, Callable, Optional

from agents.core.paths import data_path

from . import client_config, listening, tones, wake_ears
from .echo_guard import STEP_MS, EchoGuard, is_own_speech
from .stt import STTEngine
from .tts import TTSEngine, discard_clip
from .wake_word import WakeWordDetector

logger = logging.getLogger("jarvis.voice")

RATE = 16_000
#: Mean loudness (of 32768) that is somebody speaking. The pause that ends it is ``voice.silence_ms``.
LOUD = 200
MAX_SECS = 15.0
#: Kept from before it is clear that somebody talks, so the first words are in the recording.
BEFORE_S = 1.2
#: How long a room and a sound card go on after Nerva's last word.
RINGS_S = 0.6
#: How finely the loudness of a clip is known, in milliseconds.
LEVEL_MS = 20
#: How often a playing clip is looked at.
LOOK_S = 0.05
#: Who says nothing for this long after the wake word is told by a tone to speak; who speaks at once is not
#: talked into. The microphone is deaf for the tone and this long after it.
CUE_AFTER_S = 0.4
CUE_RINGS_S = 0.25
#: A sound card that takes longer than this to begin a tone is not waited for.
CUE_GIVE_UP_S = 1.0
#: When Nerva is first heard to be working, and how often after that.
THINK_AFTER_S = 1.5
THINK_EVERY_S = 2.5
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
        self.deaf_until = 0.0                    # a tone sounds: what comes in is not somebody
        self.beside: asyncio.Task | None = None  # what understands it while an answer is written to its end
        self._seconds = self._quiet = 0.0
        self._pause = client_config.silence_ms(client_config.HUB_SILENCE_MS) / 1000

    def add(self, pcm: bytes) -> None:
        import numpy as np

        if now() < self.deaf_until:
            return
        self.frames.append(pcm)
        seconds = len(pcm) / 2 / RATE
        self._seconds += seconds
        if np.abs(np.frombuffer(pcm, dtype=np.int16).astype(np.int32)).mean() > LOUD:
            self.started, self._quiet = True, 0.0
        elif self.started:
            self._quiet += seconds
        if self._seconds >= MAX_SECS or (self.started and self._quiet >= self._pause):
            self.done.set()


class VoicePipeline:
    #: Called at once when somebody talks over the reply: whether the answer itself is to end too.
    on_interrupt: Callable[[bool], None] | None = None
    #: Waited for before a question is asked: what the turn wrote before it is said first.
    before_question: Callable[[], Awaitable[None]] | None = None
    #: Called when somebody said only a stop phrase: whatever is being answered is to end.
    on_stop: Callable[[], None] | None = None
    #: What was said after a wake word, for whom that word is: "Friday" is an agent's name.
    addressed: Callable[[str, str], str] | None = None
    _recording: Utterance | None = None      # what somebody says right now
    _interruption: Utterance | None = None   # ... when it began over Nerva's voice; the next thing to answer
    _waiting: Utterance | None = None        # ... while a question is asked: it is no answer to it
    _understood: str | None = None           # the words of _interruption, when they were understood beside the answer
    _speaking = 0
    _exchanges = 0
    _rings_until = _tone_until = 0.0
    _guard: EchoGuard | None = None
    _before: deque[bytes] = deque(maxlen=0)
    _perhaps = False                         # the last sound beside a question may be somebody who answers it
    _talk_over = "stop"
    _let_go = False                          # stopped: another pipeline may have the microphone now
    _voice: asyncio.Lock | None = None       # one sound at a time
    _said: tuple[tuple[str, float], ...] = ()    # what Nerva said last, and until when
    _heard_from = float("inf")
    _tone: asyncio.Task | None = None
    _ending: asyncio.Task | None = None
    _playing: tuple[list[float] | None, Callable[[], float]] | None = None

    def __init__(self, on_transcription: Callable = None):
        self.detector = WakeWordDetector(callback=self._on_wake_word)
        self.detector.taken = self._take
        from ..settings_db import get_value
        self.stt = STTEngine(model_size=get_value("voice", "stt_model_size", "medium"), device="auto")
        self.tts = TTSEngine(default_voice=get_value("voice", "tts_voice", "auto"))
        self.on_transcription = on_transcription
        self._running = False
        self._asking = False
        self._last_audio: Optional[str] = None

    async def start(self):
        self._running, self._let_go = True, False
        for left in TEMP_DIR.glob("input_*.wav"):       # of an earlier version, or of a hub that was ended
            discard_clip(left)
        logger.info("Voice pipeline started")
        await self.detector.start()

    def stop(self):
        self._running = False
        self._forget_recording()                 # the microphone is given up: what it was hearing is not kept
        self.detector.stop()
        if not self._let_go:                     # a second stop says nothing about who listens now
            listening.set_state(listening.HUB, "off")
        self._let_go = True
        logger.info("Voice pipeline stopped")

    def _says(self, state: str) -> None:
        """Say what the hub does. A pipeline that was stopped answers to the end, and the microphone may be
        another's by now: then only that one speaks for it."""
        (listening.set_unless_held if self._let_go else listening.set_state)(listening.HUB, state)

    def _forget_recording(self) -> None:
        if self._recording is not None:
            self._recording.frames, self._recording.started = [], False
            self._recording.done.set()
            self._recording = None

    def _on_wake_word(self, word: str):
        if self._asking:             # the words that come now answer a question; they begin no turn
            return
        logger.info(f"Wake: {word}")
        before = getattr(self.detector, "before", b"") if word else b""     # said in one breath with the wake word
        task = asyncio.create_task(self._capture_and_process(word, before))
        # B6: surface exceptions from the fire-and-forget capture task.
        task.add_done_callback(
            lambda t: logger.error("wake-word processing failed: %s", t.exception(), exc_info=t.exception())
            if not t.cancelled() and t.exception() else None)

    async def _capture_and_process(self, wake_word: str, before: bytes = b""):
        # H222: say what the host's mic path is doing, and fall back when it is done.
        self._exchanges += 1
        called = bool(wake_word)             # they speak after the word; what waits already was said before it
        try:
            while True:
                if not self._let_go:
                    listening.set_state(listening.HUB, "listening")
                if self._understood is not None and not called:
                    self._interruption, text, self._understood = None, self._understood, None
                    await self._answer_one(text)
                else:
                    recording = await (self._go_on(before) if before and called else self._record_audio() if called else self._what_was_said())
                    self._cue_beside("stop" if recording else "end")
                    await self._answer_one(recording=recording, called=wake_word if called else "")
                called = False
                if self._interruption is None:
                    return
        finally:
            self._exchanges -= 1
            self._interruption = self._understood = None
            self._says("armed" if self.detector.running else "off")

    async def _what_was_said(self) -> Optional[str]:
        interruption, self._interruption = self._interruption, None
        if interruption is None:
            return await self._record_audio()
        return await self._recorded(interruption)

    async def _answer_one(self, text: str = "", recording: Optional[str] = None, called: str = "") -> None:
        """Answer what somebody said: *text*, or what is in *recording*, if anything is. *called* is the wake word
        before it."""
        if not text and not recording:
            return
        async with listening.holding(listening.HUB, "thinking", unless_held=self._let_go), self._heard_to_work():
            text = text or await self._understand(recording, called)
            if not text:
                return
            if called and self.addressed is not None:
                text = self.addressed(called, text)
            response = await self._ask(text) if self.on_transcription else None
            audio_out = await self.tts.speak(response) if response else None
        if audio_out:
            await self.say(audio_out, response)

    async def _understand(self, recording: str, called: str = "") -> str:
        """The words in *recording* that are a question; "" when there are none. A stop phrase ends everything.
        The wake word *called*, when the recording begins with it, is no part of the question."""
        try:
            text = await self.stt.transcribe_async(recording)
        finally:
            discard_clip(recording)    # what the microphone heard is kept as text or not at all
        if not text or text == "[silence]":
            return ""
        if is_own_speech(text, [words for words, until in self._said if until > self._heard_from - RINGS_S]):
            logger.info("The microphone heard only what Nerva was saying")
            return ""
        if called and (found := wake_ears.begins_with(text, [called])) is not None:
            text = found[1]
            if not text:
                return ""
        logger.info(f"STT: {text}")
        if not client_config.is_stop_phrase(text):
            return text
        await self.end_conversation()
        return ""

    async def end_conversation(self) -> None:
        """What a stop phrase does: whatever is being answered or waits to be asked ends, and the last tone says so."""
        for name in ("_interruption", "_waiting"):           # a question from before the stop is not asked either
            said = getattr(self, name)
            if said is not None and said.began <= self._heard_from:
                setattr(self, name, None)
                self._understood = None
        if self.on_stop is not None:
            self.on_stop()
        self._ending = asyncio.create_task(self._cue("end"), name="voice-end-tone")
        await asyncio.shield(self._ending)       # the turn that ends may be the one that called this

    async def _ask(self, text: str) -> Optional[str]:
        """Hand on a question and wait for its answer. An answer that is written to its end although somebody
        talks over it can still be ended by a stop phrase, so what they say is understood meanwhile."""
        beside = asyncio.create_task(self._understand_beside(), name="voice-beside-the-answer")
        try:
            return await self.on_transcription(text)
        finally:
            said = self._interruption            # what waited for the end of a question is back in its place
            if said is None or self._talk_over != "quiet" or said.beside not in (None, beside):
                beside.cancel()
            else:
                await beside

    async def _understand_beside(self) -> None:
        while (self._asking or (said := self._interruption) is None or said.beside is not None
               or self._talk_over != "quiet"):               # what is said over a question answers it
            await asyncio.sleep(LOOK_S)
        said.beside = asyncio.current_task()     # once: a second exchange waits for its own
        recording = await self._recorded(said)
        if not self._asking:                     # a tone would sound like somebody who answers
            self._cue_beside("stop")
        words = await self._understand(recording) if recording else ""
        if said is not self._interruption and said is not self._waiting:       # a stop phrase came after it
            return
        if words:
            self._understood = words
        elif said is self._waiting:
            self._waiting = None
        else:
            self._interruption = None

    # ── tones ────────────────────────────────────────────────────────────────────

    async def _cue(self, name: str) -> float:
        """Play a tone. How long it is heard, 0 when it is not."""
        if not self._running or not client_config.cues():
            return 0.0
        if self._tone is not None and self._tone is not asyncio.current_task():
            await asyncio.wait({self._tone})     # in the order they were asked for
        try:
            lasts = await asyncio.wait_for(asyncio.to_thread(tones.play, name), CUE_GIVE_UP_S)
            self._tone_until = now() + lasts + CUE_RINGS_S       # nobody looks for a wake word in it
            return lasts
        except Exception as exc:                 # no loudspeaker, or no pygame: a conversation works without tones
            logger.debug("a tone was not played (%s)", type(exc).__name__)
            return 0.0

    def _cue_beside(self, name: str) -> None:
        """Play a tone while the work goes on."""
        self._tone = asyncio.create_task(self._cue(name), name="voice-tone")

    async def _tell_to_speak(self, said: Utterance) -> None:
        """The tone that says "speak now", unless somebody does already."""
        while now() < said.began + CUE_AFTER_S:
            await asyncio.sleep(LOOK_S)
        if said.started or said.done.is_set() or not client_config.cues():
            return
        said.deaf_until = float("inf")
        try:
            lasts = await self._cue("start")
        finally:
            said.deaf_until = 0.0
        if lasts:
            said.deaf_until = now() + lasts + CUE_RINGS_S

    @contextlib.asynccontextmanager
    async def _heard_to_work(self):
        """A soft tone now and then until Nerva speaks, or the block ends. None sounds into a question or its answer."""
        async def tick() -> None:
            await asyncio.sleep(THINK_AFTER_S)
            while self._asking or not self._speaking:
                if self._recording is None and not self._asking:
                    await self._cue("thinking")
                await asyncio.sleep(THINK_EVERY_S)

        task = asyncio.create_task(tick(), name="voice-thinking-tone")
        try:
            yield
        finally:
            task.cancel()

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
        if self._speaking and self._guard is not None and not self._asking:
            # It works in silence: talk in the room stops nothing.
            self._guard.rest()
            self._before.clear()
        return now() < max(self._rings_until, self._tone_until)

    def _beside_own_voice(self, pcm: bytes) -> None:
        if self._talk_over == "off" and not self._asking:
            return
        if self._guard is None:
            self._guard, self._before = EchoGuard(), deque(maxlen=int(BEFORE_S * 1000 / STEP_MS))
        at_ms, step = now() * 1000, int(RATE * STEP_MS / 1000) * 2
        parts = [pcm[at:at + step] for at in range(0, len(pcm), step)]
        for number, part in enumerate(parts, start=1 - len(parts)):
            self._before.append(part)
            if self._interruption is not None:
                continue
            heard = self._guard.hear(at_ms + number * STEP_MS, _level(part), self._own_level(number * STEP_MS))
            self._perhaps = heard == "maybe"
            if heard == "barge" and (self._talk_over != "off" or self._playing is None):
                logger.info("Somebody talks over the reply")
                self._recording = self._interruption = Utterance(b"".join(self._before), started=True)
                self._before.clear()
                if self.on_interrupt is not None and not self._asking:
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
        await self._sound(path, words)
        if self._interruption is None:
            return True
        if not self._exchanges:                   # an announcement: nobody waits for the answer to it
            self._on_wake_word("")
        return False

    async def _sound(self, path: str, words: str) -> bool:
        """Play *path* beside the open microphone. False when it could not be played."""
        with self.replying():
            async with listening.holding(listening.HUB, "speaking", unless_held=self._let_go):
                self._said = (*self._said[-9:], (str(words), float("inf")))
                try:
                    return await self._play_audio(path) is not False
                finally:
                    self._said = (*self._said[:-1], (str(words), now()))

    # ── a question ───────────────────────────────────────────────────────────────

    def live(self) -> bool:
        return self._running

    async def ask(self, question: str, *, tries: int = 2) -> Optional[str]:
        """Say *question* and take the next words as its answer, without a wake word (H316). Words that
        begin over the question are its answer too; they do not end the turn that asks.

        None when it could not be said, "" when nobody spoke after *tries* times."""
        if self.before_question is not None:
            await self.before_question()
        if self._voice is None:
            self._voice = asyncio.Lock()
        async with self._voice:                   # nothing else is said into the question or its answer
            if self._recording is not None:
                await self._until_over(self._recording)
            self._waiting, self._interruption = self._interruption, None    # said over the answer before: still the next turn
            self._asking = True
            try:
                for _ in range(tries):
                    clip = await self.tts.speak(question)
                    if not clip:
                        return None
                    if not await self._put(clip, question):
                        return None
                    words = await self._hear() if self._running else ""
                    if not self._running:        # the microphone was given away: nothing it heard counts
                        return ""
                    if words:
                        return words
                return ""
            finally:
                self._asking = self._perhaps = False
                self._interruption, self._waiting = self._waiting, None
                if self._running:
                    listening.set_state(listening.HUB, "thinking")

    async def _put(self, clip: str, question: str) -> bool:
        """Say the question, and let the room ring out: its own echo is no answer. Who talks meanwhile is heard."""
        with self.replying():
            self._perhaps = False
            self._before.clear()
            if self._guard is not None:
                self._guard.rest()
            if not await self._sound(clip, question):
                return False
            if not self._perhaps:
                self._before.clear()              # the end of the question does not belong to the answer
            while self.detector.running and self._interruption is None and now() < self._rings_until:
                await asyncio.sleep(LOOK_S)
        return True

    async def _hear(self) -> str:
        """The words said next, "" for silence or for what the recogniser could not read."""
        listening.set_state(listening.HUB, "listening")
        recording = asyncio.ensure_future(self._what_was_said())
        try:
            clip = await asyncio.shield(recording)
        except asyncio.CancelledError:
            self._forget_recording()
            recording.add_done_callback(_discard_recording)      # a thread that records ends by itself
            raise
        if not clip:
            return ""
        self._cue_beside("stop")
        self._says("thinking")
        try:
            words = (await self.stt.transcribe_async(clip) or "").strip()
        finally:
            discard_clip(clip)
        return "" if words.startswith("[") and words.endswith("]") else words

    async def _go_on(self, before: bytes) -> Optional[str]:
        """Record from *before*, which was said in one breath with the wake word, until silence. Returns temp path."""
        self._recording = said = Utterance()
        for at in range(0, len(before), 2560):
            said.add(before[at:at + 2560])
        if said.done.is_set():                   # they had finished when the wake word was understood
            self._recording = None
        return await self._recorded(said)

    async def _record_audio(self) -> Optional[str]:
        """Record from mic until silence. Returns temp path."""
        if self.detector.running and getattr(self.detector, "taken", None) is not None:
            if self._asking:                      # the question says whose turn it is: no tone, which would cost its answer a word
                self._recording = said = Utterance(b"".join(self._before) if self._perhaps else b"")
                return await self._recorded(said)
            self._recording = said = Utterance()
            tone = asyncio.create_task(self._tell_to_speak(said), name="voice-start-tone")
            try:
                return await self._recorded(said)
            finally:
                tone.cancel()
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
            silence_threshold = int(RATE / CHUNK * client_config.silence_ms(client_config.HUB_SILENCE_MS) / 1000)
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

    async def _play_audio(self, path: str) -> bool:
        """Play a clip from the TTS engine, then delete it (it is played once). False when it failed."""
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
            return True
        except Exception as e:
            logger.error(f"Playback error: {e}")
            return False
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


def _discard_recording(recording: asyncio.Future) -> None:
    if not recording.cancelled() and recording.exception() is None and recording.result():
        discard_clip(recording.result())


TEMP_DIR = data_path("audio")
