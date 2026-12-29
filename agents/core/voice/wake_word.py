"""
wake_word.py — the hub's own microphone, always open for a wake word.
Continuously listens on a microphone stream and fires callback on detection.

The words are the owner's (``general.wake_words``, :meth:`WakeWordDetector.set_words`). What hears them is in
:mod:`.wake_ears`; the package openwakeword is not needed, and when it is installed its models are asked first.
While nobody here can hear any of the words the microphone is not opened (``no_wake_word``).

A microphone that fails (unplugged, taken by another program, an audio service that restarted) is
closed and opened again on the reconnect ladder every channel uses (H100), and ``on_state`` hears
about it: ``listening`` after each frame, ``device`` or ``error`` with the wait before the next try,
``not_installed`` when a library this needs is missing and ``no_wake_word`` when no word can be heard.
"""

import asyncio
import contextlib
import logging
import threading
from typing import Callable

import numpy as np

from ..channels.reconnect import Backoff
from . import listening, wake_ears

logger = logging.getLogger("jarvis.voice.wake_word")

try:
    import openwakeword
    HAS_OWW = True
except ImportError:
    HAS_OWW = False

try:
    import pyaudio
    HAS_PYAUDIO = True
except ImportError:
    HAS_PYAUDIO = False


#: A frame is 80 ms of sound; a microphone that gives none for this long is lost.
READ_TIMEOUT_S = 10.0
#: PortAudio's "input overflowed": sound was dropped because nobody read it in time. The next read
#: works, so it is no loss of the device until it happens this many times in a row.
_OVERFLOWED = -9981
_MAX_OVERFLOWS = 50


class NoWakeWord(Exception):
    """Nobody here can hear any of the owner's wake words, so there is nothing to open a microphone for."""


class WakeWordDetector:
    WAKE_WORDS = ["jarvis", "hub"]

    def __init__(self, callback: Callable[[str], None] = None):
        self.callback = callback
        #: ``(kind, seconds until the next try or None)``, on the event loop.
        self.on_state: Callable[[str, float | None], None] | None = None
        #: Asked about every frame first. True: somebody else listens now (a recording, or the ear beside
        #: Nerva's own voice), and no wake word is looked for in it.
        self.taken: Callable[[bytes], bool] | None = None
        self._backoff = Backoff()
        self._halted = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stopped = asyncio.Event()
        self._running = False
        #: A thread waits in the device's read, also after the wait for it was given up.
        self._reading = False
        self._owl = None
        self._owl_failed = False
        self._ears: wake_ears.Ears | None = None
        #: The words changed: the ears are made anew before the next frame is looked at.
        self._stale = False
        #: What was said together with the wake word, for whoever the callback tells (see ``wake_ears.Heard``).
        self.before = b""
        self._gate = threading.Lock()            # the device is read, or closed
        self._stream = None
        self._audio = None

    def _report(self, kind: str, wait: float | None = None) -> None:
        if self.on_state is not None:
            self.on_state(kind, wait)

    async def start(self):
        """Listen until :meth:`stop`, opening the microphone again whenever it is lost."""
        if not HAS_PYAUDIO:
            logger.warning("pyaudio not installed. Install: pip install pyaudio")
            self._report("not_installed")
            return

        self._loop, self._stopped, self._halted = asyncio.get_running_loop(), asyncio.Event(), False
        while not self._halted:
            try:
                if self._reading:                # one thread is lost to a device that hangs, not one for each try
                    raise TimeoutError("the last read of the microphone has not ended")
                # In a thread: loading the model and opening a device can take seconds.
                if self._ears is None or self._stale:
                    await asyncio.to_thread(self._tune)
                await asyncio.to_thread(self._open)
                self._running = True
                if self._halted:                 # stopped, or taken over, while the device was opening
                    self._running = False
                    self._close()
                    return
                listening.set_held(listening.HUB, True)       # H222: open until it is let go, also while Nerva answers
                listening.set_state(listening.HUB, "armed")   # the mic is open for the wake word
                logger.info("Wake word detection started")
                await self._listen_loop()
                return
            except NoWakeWord:
                logger.info("None of the wake words can be heard here; the microphone stays closed")
                self.stop()
                self._report("no_wake_word")
                return
            except Exception as exc:
                self._running = False
                if self._halted:
                    self._close()
                    return
                listening.set_held(listening.HUB, False)
                listening.set_state(listening.HUB, "off")
                kind, wait = "device" if isinstance(exc, OSError) else "error", self._backoff.failure()
                logger.warning("The microphone was lost (%s); opening it again in %.0f s", type(exc).__name__, wait)
                self._report(kind, wait)
                await asyncio.to_thread(self._close)      # a device that failed can take long to close
                await _pause(self._stopped, wait)

    def set_words(self, words: list[str]) -> None:
        """Listen for *words* from the next frame on."""
        self.WAKE_WORDS, self._stale = list(words), True

    def _tune(self) -> None:
        """Make the ears for the words of now. In a thread: it reads the models."""
        if HAS_OWW and self._owl is None and not self._owl_failed:
            # openwakeword exports `Model` (there is no OWWModel); with no arguments it loads
            # the pretrained models that were downloaded for it, e.g. hey_jarvis.
            try:
                self._owl = openwakeword.Model()
            except Exception as exc:
                self._owl_failed = True          # its models are a download of its own, and Nerva has one that works
                logger.warning("openwakeword is installed and has no usable model (%s); Nerva's own is used", type(exc).__name__)
        self._stale = False
        ears, old = wake_ears.Ears(self.WAKE_WORDS, self.models()), self._ears
        self._ears = ears
        if old is not None:
            old.close()
        known = self.models()
        if not ears.hear_something and (self._owl is None or known and self._matched(dict.fromkeys(known, 1.0)) is None):
            raise NoWakeWord

    def _open(self) -> None:
        audio = pyaudio.PyAudio()
        try:
            stream = audio.open(
                format=pyaudio.paInt16,
                channels=1,
                rate=16000,
                input=True,
                frames_per_buffer=1280,
            )
        except BaseException:
            audio.terminate()
            raise
        # Both at once, when they are ready: a stop meanwhile finds nothing half open.
        self._audio, self._stream = audio, stream

    def _frame(self, stream) -> bytes:
        with self._gate:
            if self._halted:
                raise OSError("the microphone was let go")
            self._reading = True
        try:
            return stream.read(1280)
        finally:
            with self._gate:
                self._reading, late = False, self._halted
            if late:                             # stopped meanwhile: PortAudio may not lose a device that is being read
                self._close()

    def _listen_for(self, pcm: bytes, fresh: bool) -> str | None:
        """The wake word in this frame. In a thread. *fresh*: somebody else listened until now, and the ears remember
        seconds of sound from before."""
        if self._stale:
            self._tune()
        if fresh:
            if callable(reset := getattr(self._owl, "reset", None)):
                reset()
            if self._ears is not None:
                self._ears.reset()
        # Model.predict takes 16-bit samples, not the raw byte buffer pyaudio returns.
        frame = np.frombuffer(pcm, dtype=np.int16)
        found = self._ears.feed(frame) if self._ears is not None else None
        word = self._matched(self._owl.predict(frame)) if self._owl is not None else None
        if word is not None and self._ears is not None:
            self._ears.reset()                   # once is enough
        self.before = found.before if found is not None and word is None else b""
        return word or (found.word if found is not None else None)

    async def _read(self) -> bytes:
        """The next frame; ``OSError`` when the microphone gives none."""
        loop = asyncio.get_running_loop()
        for _ in range(_MAX_OVERFLOWS):
            try:
                return await asyncio.wait_for(loop.run_in_executor(None, self._frame, self._stream), READ_TIMEOUT_S)
            except OSError as exc:            # TimeoutError is one: the device is silent
                if exc.errno != _OVERFLOWED or not self._running:
                    raise
        raise OSError("the microphone only overflows")

    async def _listen_loop(self):
        """Until the detector stops. Raises when the microphone or the model fails."""
        loop = asyncio.get_running_loop()
        away = False
        while self._running:
            pcm = await self._read()
            if self.taken is not None and self.taken(pcm):
                away = True
                self._backoff.success()
                self._report("listening")
                continue
            ww = await loop.run_in_executor(None, self._listen_for, pcm, away)
            away = False
            if not self._running:
                return
            self._backoff.success()
            self._report("listening")
            if ww:
                logger.info(f"Wake word detected: {ww}")
                if self.callback:
                    # Call on THIS (loop) thread, not a pool worker: the
                    # callback (VoicePipeline._on_wake_word) only schedules
                    # a task via asyncio.create_task, which needs a running
                    # loop — from an executor thread it raises RuntimeError.
                    try:
                        self.callback(ww)
                    except Exception:
                        logger.warning("the wake word was heard and not acted on", exc_info=True)

    def _matched(self, prediction: dict) -> str | None:
        """The wake word whose model fired: prediction keys are model names such as
        `hey_jarvis` or `hey_jarvis_v0.1`, so a configured word matches by containment."""
        for name, score in (prediction or {}).items():
            if score > 0.5:
                for ww in self.WAKE_WORDS:
                    if (said := wake_ears.fold(ww).replace(" ", "_")) and said in str(name).lower():
                        return ww
        return None

    def models(self) -> list[str]:
        """The names of the models openwakeword has loaded, such as `hey_jarvis_v0.1`; empty before a start."""
        return [str(name).lower() for name in (getattr(self._owl, "models", None) or ())]

    @property
    def running(self) -> bool:
        return self._running

    def _close(self) -> None:
        """Let go of the device. One that failed may refuse to be closed properly."""
        with self._gate:
            stream, self._stream = self._stream, None
            audio, self._audio = self._audio, None
        for end in ((stream.stop_stream, stream.close) if stream else ()) + ((audio.terminate,) if audio else ()):
            try:
                end()
            except Exception as exc:
                logger.debug("the microphone did not close cleanly (%s)", type(exc).__name__)

    def stop(self):
        """Close the microphone and do not open it again. From any thread."""
        first, self._halted = not self._halted, True
        self._running = False
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._stopped.set)
        if first:                        # stopped again, it speaks for no microphone: another may be open by now
            listening.set_held(listening.HUB, False)
            listening.set_state(listening.HUB, "off")
            if self._ears is not None:
                self._ears.close()
        with self._gate:
            reading = self._reading
        if not reading:                  # otherwise whoever reads it closes it, when that read ends
            self._close()
        logger.info("Wake word detection stopped")


async def _pause(stopped: asyncio.Event, seconds: float) -> None:
    """Wait *seconds*, or until the detector stops (a test seam, like the ladder's clock)."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stopped.wait(), seconds)
