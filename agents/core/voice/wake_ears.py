"""wake_ears.py — the owner's wake words and what listens for each of them (H533).

``general.wake_words`` holds words and short phrases. :func:`plan` says for each of them who hears it, or why nobody
does; :class:`Ears` listens. There are two kinds of ear, and all of them run on this computer:

* **A model of one phrase** (:mod:`.micro_wake`): "Hey Jarvis", which comes with Nerva, and the owner's own ones.
  Cheap enough to run on every frame.
* **Any typed word** (:class:`WordEar`), once the owner has set the model up (:mod:`.wake_setup`): the beginning of
  what somebody says is written down by a small speech model, and only when it begins with a wake word does anything
  happen. In a quiet room it does nothing at all. What it wrote is compared and dropped.

``openwakeword``, when it is installed, is asked by the detector itself (:mod:`.wake_word`), and its models come first.
"""

from __future__ import annotations

import concurrent.futures
import logging
import threading
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import numpy as np

from . import micro_wake, wake_setup
from .client_config import fold

logger = logging.getLogger("jarvis.voice.wake_ears")

RATE = 16_000
#: More words than this are not listened for: each one is a hint to the speech model.
MAX_WORDS = 16
#: What may stand before a wake word.
GREETINGS = frozenset({"hey", "hei", "hi", "ok", "okay", "hello", "salut", "buna", "alo", "ei"})
ANY_WORD = "any-word"


@dataclass(frozen=True)
class Row:
    """One wake word: which ear hears it (None: nobody), what to say, and why nobody does."""
    word: str
    ear: str | None
    say: str = ""
    reason: str = ""

    def view(self) -> dict[str, Any]:
        return {"word": self.word, "heard": self.ear is not None, "by": self.ear, "say": self.say,
                "reason": self.reason or None, "message": REASONS.get(self.reason, "") or None}


REASONS = {
    "broken": f"Your model for this word, in {wake_setup.SHOWN_DIR}, is damaged or of a kind Nerva cannot run. "
              "The hub log says why.",
    "no_letters": "It has no letter or digit, so nobody can say it.",
    "too_many": f"Only the first {MAX_WORDS} wake words are listened for.",
    "needs_model": "No model here knows this word. Set up the model for any wake word.",
    "needs_package": "The model for any wake word is here, but faster-whisper is not installed "
                     "(pip install faster-whisper, then restart Nerva).",
}


@dataclass(frozen=True)
class Heard:
    """*word* was said. *before* is what the microphone has given since the person began, when more than the word
    itself was said, or since the word was over: they go on without waiting to be asked."""
    word: str
    before: bytes = b""


def _without_greeting(words: list[str]) -> list[str]:
    return words[1:] if len(words) > 1 and words[0] in GREETINGS else words


def _same(word: str, phrase: str) -> bool:
    """Whether the model of *phrase* is meant by *word*: "jarvis" means "Hey Jarvis"."""
    return bool(fold(word)) and _without_greeting(fold(word).split()) == _without_greeting(fold(phrase).split())


def _whisper_here() -> bool:
    from . import stt

    return bool(stt.HAS_WHISPER)


def plan(words: Any, known: Iterable[str] = ()) -> list[Row]:
    """Who hears each of *words*. *known* are the names of the models that ``openwakeword`` has loaded."""
    names = [str(name).lower() for name in known]
    try:
        single = [wake_setup.bundled()[0]]
    except (OSError, wake_setup.SetupRefused):
        single = []
    own = [(say, runs) for say, *_, runs in wake_setup.own_models()]
    any_word, rows, seen = None, [], set()
    for word in words if isinstance(words, (list, tuple)) else ():
        if not isinstance(word, str) or fold(word) in seen:
            continue
        said = fold(word)
        if not said:
            rows.append(Row(word, None, reason="no_letters"))
            continue
        seen.add(said)
        name = next((name for name in names if said.replace(" ", "_") in name), None)
        if name:
            rows.append(Row(word, "openwakeword", name.partition("_v")[0].replace("_", " ").title()))
        elif say := next((say for say, runs in own if runs and _same(word, say)), None):
            rows.append(Row(word, "own", say))
        elif say := next((say for say in single if _same(word, say)), None):
            rows.append(Row(word, "bundled", say))
        elif len(seen) > MAX_WORDS:
            rows.append(Row(word, None, reason="too_many"))
        else:
            if any_word is None:
                any_word = "" if wake_setup.model_folder(ANY_WORD) is None else "ready" if _whisper_here() else "package"
            rows.append(Row(word, "any-word", word) if any_word == "ready"
                        else Row(word, None, reason="broken" if any(_same(word, say) for say, _ in own)
                                 else "needs_package" if any_word else "needs_model"))
    return rows


def begins_with(text: str, words: Iterable[str]) -> tuple[str, str] | None:
    """The wake word that *text* begins with, a greeting before it left out, and what is said after it. *text* is
    a transcript: "Hey, Nerva! What time is it?" gives ``("nerva", "What time is it?")``."""
    pieces = text.split()
    spoken = [fold(piece) for piece in pieces]
    for word in words:
        wanted = fold(word).split()
        for greeting in (False, True):
            at, rest = 0, list(wanted)
            if greeting:
                if not spoken or spoken[0] not in GREETINGS:
                    continue
                at = 1
            while rest and at < len(spoken):
                part = spoken[at].split()             # "nerva-what" is one piece and two words
                if part != rest[:len(part)]:
                    break
                rest, at = rest[len(part):], at + 1
            if wanted and not rest:
                return word, " ".join(pieces[at:]).lstrip(",.;:!?- ")
    return None


class WordEar:
    """Hears any typed word: listens for somebody who begins to talk, and has the beginning written down once."""

    #: Mean loudness (of 32768) of somebody speaking, and how much louder than the room that is.
    LOUD, ABOVE_ROOM = 200, 2.5
    #: Kept from before it is clear that somebody talks.
    BEFORE_S = 0.4
    #: A pause this long, or this much talk, is enough to know how a sentence begins.
    PAUSE_S, BEGINNING_S = 0.4, 2.5
    #: Quiet for this long ends a sentence; nothing longer than this is one.
    OVER_S, LONGEST_S = 0.6, 15.0

    def __init__(self, words: list[str], write_down: Callable[[np.ndarray], str]) -> None:
        self.words, self._write_down = words, write_down
        self._pool = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="wake-word")
        self._room = 0.0
        self.reset()

    def reset(self) -> None:
        """Forget what was said. An answer that is still being worked out is not waited for."""
        self._said: list[np.ndarray] | None = None
        self._last: deque[np.ndarray] = deque()
        self._job: concurrent.futures.Future | None = None
        self._asked = 0
        self._talk = self._quiet = 0.0

    def close(self) -> None:
        self.reset()
        self._pool.shutdown(wait=False, cancel_futures=True)

    def feed(self, samples: np.ndarray) -> Heard | None:
        seconds = len(samples) / RATE
        level = float(np.abs(samples.astype(np.int32)).mean()) if len(samples) else 0.0
        loud = level > max(self.LOUD, self.ABOVE_ROOM * self._room)
        if self._said is None:
            self._last.append(samples)
            while sum(len(part) for part in self._last) > self.BEFORE_S * RATE:
                self._last.popleft()
            if not loud:
                self._room += 0.05 * (level - self._room)
                return None
            self._said, self._last = list(self._last) or [samples], deque()
            self._talk, self._quiet, self._asked = seconds, 0.0, 0
            return None
        self._talk, self._quiet = self._talk + seconds, 0.0 if loud else self._quiet + seconds
        if self._said or not self._asked:
            self._said.append(samples)
        if not self._asked and (self._quiet >= self.PAUSE_S or self._talk >= self.BEGINNING_S):
            self._asked = len(self._said)
            self._job = self._pool.submit(self._write_down, np.concatenate(self._said))
        found = self._answer() if self._job is not None and self._job.done() else None
        if found is not None:
            return found
        if self._talk >= self.LONGEST_S and self._job is None:
            self._room = level                        # a machine, a radio: this is how the room sounds
            self.reset()
        elif self._quiet >= self.OVER_S and self._job is None:
            self.reset()
        return None

    def _answer(self) -> Heard | None:
        job, self._job = self._job, None
        try:
            text = job.result()
        except Exception as exc:  # noqa: BLE001 — one sentence is lost, not the ear
            logger.warning("the wake word could not be looked for (%s)", type(exc).__name__)
            text = ""
        said, self._said = self._said or [], []       # it was not for Nerva: the rest of it is not kept
        found = begins_with(text, self.words)
        if found is None:
            return None
        word, more = found
        since = said if more else said[self._asked:]
        talks = any(np.abs(part.astype(np.int32)).mean() > self.LOUD for part in since)
        self.reset()
        return Heard(word, np.concatenate(since).tobytes() if talks else b"")


#: The small speech model, once for the hub's microphone and every page: ``(its file, the model)``. One sentence at a time.
_loaded: tuple[Any, Any] | None = None
_LOADING = threading.Lock()


def forget_model() -> None:
    """Let the small speech model go: its files changed."""
    global _loaded
    with _LOADING:
        _loaded = None


def _writer(words: list[str]) -> Callable[[np.ndarray], str]:
    """The small speech model, loaded from its folder when the first sentence comes. It never asks the network."""
    from agents.core.settings_db import get_value

    where = wake_setup.model_folder(ANY_WORD)
    if where is None:
        raise wake_setup.SetupRefused("absent", REASONS["needs_model"])

    def once(samples: np.ndarray, language: str) -> str:
        global _loaded
        with _LOADING:
            if _loaded is None or _loaded[0] != str(where):
                from .stt import WhisperModel

                _loaded = (str(where), WhisperModel(str(where), device="cpu", compute_type="int8", cpu_threads=2,
                                                    local_files_only=True))
            parts, _ = _loaded[1].transcribe(
                samples.astype(np.float32) / 32768, language=language, beam_size=1, temperature=0.0, max_new_tokens=32,
                condition_on_previous_text=False, without_timestamps=True, hotwords=", ".join(words))
            return " ".join(part.text.strip() for part in parts if getattr(part, "no_speech_prob", 0.0) < 0.6)

    def write_down(samples: np.ndarray) -> str:
        # A wake word is mostly a name, and this small model writes names best as English, also when the rest of the
        # sentence is not. When that finds nothing, the owner's own language is tried.
        text = once(samples, "en")
        own = str(get_value("voice", "stt_language", "ro") or "en").lower()
        if own.startswith("en") or begins_with(text, words) is not None or not text:
            return text
        return once(samples, own)

    return write_down


class Ears:
    """Every ear that the owner's words need, on one stream of 16-bit sound at 16 kHz."""

    def __init__(self, words: list[str], known: Iterable[str] = ()) -> None:
        self.rows = plan(words, known)
        single: dict[str, tuple[bytes, float, int]] = {}
        meant: dict[str, str] = {}
        own = {say: (path, cutoff, window) for say, path, cutoff, window, runs in wake_setup.own_models() if runs}
        for row in self.rows:
            if row.ear == "bundled":
                say, data, cutoff, window = wake_setup.bundled()
            elif row.ear == "own":
                say, (path, cutoff, window) = row.say, own[row.say]
                data = path.read_bytes()
            else:
                continue
            single.setdefault(say, (data, cutoff, window))
            meant.setdefault(say, row.word)
        self._meant = meant
        self._single = micro_wake.MicroEar(single) if single else None
        self._words: WordEar | None = None
        if any(row.ear == ANY_WORD for row in self.rows):
            heard = [row.word for row in self.rows if row.ear is not None]     # it hears "Jarvis" without "Hey" too
            self._words = WordEar(heard, _writer(heard))

    @property
    def hear_something(self) -> bool:
        return self._single is not None or self._words is not None

    def reset(self) -> None:
        if self._single is not None:
            self._single.reset()
        if self._words is not None:
            self._words.reset()

    def close(self) -> None:
        if self._words is not None:
            self._words.close()

    def feed(self, samples: np.ndarray) -> Heard | None:
        """The wake word that was just said. Called from one thread at a time, and never waits for the speech model."""
        found = None
        if self._single is not None and (said := self._single.feed(samples)):
            found = Heard(self._meant[max(said, key=said.get)])
        if self._words is not None:
            found = found or self._words.feed(samples)
        if found is not None:
            self.reset()
        return found


__all__ = ["ANY_WORD", "Ears", "Heard", "Row", "WordEar", "begins_with", "forget_model", "plan"]
