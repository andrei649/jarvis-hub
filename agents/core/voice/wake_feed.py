"""wake_feed.py — the wake word at a page's microphone, heard on the hub (H533).

A browser's own speech recognition can send what the microphone hears to the maker of the browser. So a page that
waits for the wake word sends the sound to its hub instead (``POST /api/voice/wake/feed``), where the same ears listen
as at the hub's own microphone (:mod:`.wake_ears`). The page must hold its microphone lease (H247), so the owner sees
it and can stop it. The sound is looked at and dropped; after a wake word, what is said next is kept until a pause,
written down once and handed to the page.
"""

from __future__ import annotations

import io
import threading
import time
import wave
from collections.abc import Callable

import numpy as np

from . import client_config, wake_ears

#: What a page may send at once: two seconds of sound.
MAX_BYTES = 2 * 2 * wake_ears.RATE
FRAME = 1280
#: Each one holds models and a little sound, and one that sends nothing for this long is forgotten.
MAX_PAGES, IDLE_S = 8, 30.0
#: Who says nothing for this long after the wake word is asked by a tone; the page then listens itself.
SPEAKS_WITHIN_S = 1.0
LONGEST_S = 15.0


class Page:
    """The ears of one page."""

    def __init__(self, words: list[str]) -> None:
        self.words = words
        self.used = time.monotonic()
        self.ears = wake_ears.Ears(words)
        self.lock = threading.Lock()
        self._rest = b""
        self._after: Sentence | None = None

    def feed(self, pcm: bytes) -> tuple[str | None, bytes | None]:
        """``(word, sound)``: the wake word once it was heard, and what was said after it once that is over (empty:
        nothing was). In a thread."""
        with self.lock:
            self.used = time.monotonic()
            pcm, frames = self._rest + pcm, []
            while len(pcm) >= FRAME * 2:
                frames.append(pcm[:FRAME * 2])
                pcm = pcm[FRAME * 2:]
            self._rest = pcm
            for frame in frames:
                if self._after is None:
                    found = self.ears.feed(np.frombuffer(frame, dtype=np.int16))
                    if found is not None:
                        self._after = Sentence(found.word, found.before)
                else:
                    self._after.add(frame)
                if self._after is not None and self._after.over:
                    done, self._after = self._after, None
                    self.ears.reset()
                    return done.word, done.sound
            return (self._after.word if self._after is not None else None), None


class Sentence:
    """What is said after the wake word, until a pause."""

    def __init__(self, word: str, before: bytes) -> None:
        self.word, self._parts = word, []
        self._quiet, self._began, self._long = 0.0, False, 0.0
        self._pause = client_config.silence_ms(client_config.PAGE_SILENCE_MS) / 1000
        for at in range(0, len(before), FRAME * 2):
            self.add(before[at:at + FRAME * 2])

    def add(self, frame: bytes) -> None:
        loud = bool(frame) and np.abs(np.frombuffer(frame, dtype=np.int16).astype(np.int32)).mean() > wake_ears.WordEar.LOUD
        seconds = len(frame) / 2 / wake_ears.RATE
        self._parts.append(frame)
        self._long += seconds
        self._began, self._quiet = self._began or loud, 0.0 if loud else self._quiet + seconds

    @property
    def over(self) -> bool:
        return self._long >= LONGEST_S or self._quiet >= (self._pause if self._began else SPEAKS_WITHIN_S)

    @property
    def sound(self) -> bytes:
        return b"".join(self._parts) if self._began else b""


class Pages:
    """Every page that waits for a wake word now, by the surface of its lease."""

    def __init__(self) -> None:
        self._pages: dict[str, Page] = {}
        self._lock = threading.Lock()

    def feed(self, surface: str, words: list[str], pcm: bytes) -> tuple[str | None, bytes | None]:
        now = time.monotonic()
        with self._lock:
            page = self._pages.get(surface)
            for name in [name for name, other in self._pages.items() if now - other.used > IDLE_S and other is not page]:
                self._pages.pop(name).ears.close()
            if page is None or page.words != words:
                if page is None and len(self._pages) >= MAX_PAGES:
                    raise OverflowError
                if page is not None:
                    page.ears.close()
                page = self._pages[surface] = Page(words)
        return page.feed(pcm)

    def forget(self) -> None:
        """The models changed: the next sound of each page gets new ears."""
        with self._lock:
            for page in self._pages.values():
                page.ears.close()
            self._pages.clear()


PAGES = Pages()


def as_wav(pcm: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(wake_ears.RATE)
        clip.writeframes(pcm)
    return out.getvalue()


async def question(sound: bytes, word: str, write_down: Callable) -> str:
    """What was said after *word* in *sound*, or "" when it was nothing or could not be understood."""
    from .local_providers import is_stt_sentinel

    if not sound:
        return ""
    text = await write_down(as_wav(sound))
    if not text or is_stt_sentinel(text):
        return ""
    found = wake_ears.begins_with(text, [word])
    return text if found is None else found[1]


__all__ = ["MAX_BYTES", "PAGES", "Page", "Pages", "question"]
