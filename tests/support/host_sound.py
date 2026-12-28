"""A hub's loudspeaker and microphone in one room, without either (H527, H611).

The microphone hears what the loudspeaker plays, a moment later and at another loudness, and a person.
It is the clock too: every frame that is read moves the room's time on by 80 ms, so a test takes a
fraction of the time it describes and does not depend on how busy the machine is.
"""
from __future__ import annotations

import math
import threading
import time
import wave
from types import SimpleNamespace

import numpy as np

RATE = 16_000
FRAME = 1280


def speech(seconds: float, *, loudness: float = 0.3, pitch: float = 140.0, seed: int = 1) -> np.ndarray:
    """Synthetic speech, -1 to 1: a voice with overtones in syllables of uneven strength."""
    at = np.arange(int(seconds * RATE)) / RATE
    strength = np.random.default_rng(seed).uniform(0.3, 1.0, int(seconds / 0.21) + 1)[(at / 0.21).astype(int)]
    envelope = strength * (0.1 + 0.9 * np.sin(math.pi * (at % 0.21) / 0.21))
    voice = sum(np.sin(2 * math.pi * pitch * n * at) / n for n in (1, 2, 3)) / 1.8
    return loudness * envelope * voice


class Room:
    """Stands in for ``pyaudio`` (:attr:`microphone`) and ``pygame`` (:attr:`loudspeaker`)."""

    def __init__(self, *, echo: float = 0.5, delay_s: float = 0.12, pace_s: float = 0.003) -> None:
        self.echo, self.delay_s, self.pace_s = echo, delay_s, pace_s
        self.now = 100.0
        self.played: list[dict] = []         # {"path", "from", "to", "sound"}
        self.tones: list[dict] = []          # short sounds beside the clips: {"from", "sound"}
        self.people: list[tuple[float, np.ndarray]] = []
        self.wakes: list[float] = []         # when the wake word model fires
        self.listened: list[np.ndarray] = []     # the frames it was given
        self.opened = 0
        self._loaded = None
        self._lock = threading.Lock()
        self.microphone = SimpleNamespace(paInt16=8, PyAudio=lambda: SimpleNamespace(
            open=self._open, terminate=lambda: None))
        music = SimpleNamespace(load=self._load, play=self._play, get_busy=self.busy, stop=self._stop,
                                get_pos=lambda: int(1000 * (self.now - self.played[-1]["from"])), unload=lambda: None)
        self.loudspeaker = SimpleNamespace(mixer=SimpleNamespace(
            init=lambda: None, get_init=lambda: (RATE, -16, 1), music=music,
            Sound=lambda path: SimpleNamespace(get_raw=lambda: self._bytes(self._sound(path)),
                                               play=lambda: self._tone(self._sound(path)))))
        self.wake_model = SimpleNamespace(Model=lambda: SimpleNamespace(predict=self._predict, reset=lambda: None))

    # ── the loudspeaker ──

    @staticmethod
    def _sound(path) -> np.ndarray:
        with wave.open(path, "rb") as clip:
            return np.frombuffer(clip.readframes(clip.getnframes()), dtype=np.int16) / 32768

    def _load(self, path: str) -> None:
        self._loaded = (path, self._sound(path))

    def _play(self) -> None:
        path, sound = self._loaded
        with self._lock:
            self.played.append({"path": path, "from": self.now, "to": self.now + len(sound) / RATE, "sound": sound})

    def _tone(self, sound: np.ndarray) -> None:
        with self._lock:
            self.tones.append({"from": self.now, "sound": sound})

    def busy(self) -> bool:
        return bool(self.played) and self.now < self.played[-1]["to"]

    def _stop(self) -> None:
        with self._lock:
            self.played[-1]["to"] = min(self.played[-1]["to"], self.now)

    # ── the microphone ──

    def _open(self, **_options):
        self.opened += 1
        return SimpleNamespace(read=self.read, stop_stream=lambda: None, close=lambda: None)

    @staticmethod
    def _bytes(sound: np.ndarray) -> bytes:
        return (np.clip(sound, -1, 1) * 32767).astype(np.int16).tobytes()

    @staticmethod
    def _add(into: np.ndarray, start: float, sound: np.ndarray, share: float) -> None:
        """Add *share* of *sound*, which began *start* seconds after the frame did."""
        first = int(round(start * RATE))
        lo, hi = max(0, first), min(len(into), first + len(sound))
        if lo < hi:
            into[lo:hi] += share * sound[lo - first:hi - first]

    def read(self, frames: int, **_options) -> bytes:
        time.sleep(self.pace_s)
        with self._lock:
            began, heard = self.now, np.random.default_rng(7).normal(0, 0.0015, frames)
            for clip in self.played:
                sound = clip["sound"][:max(0, int((clip["to"] - clip["from"]) * RATE))]
                self._add(heard, clip["from"] + self.delay_s - began, sound, self.echo)
            for tone in self.tones:
                self._add(heard, tone["from"] + self.delay_s - began, tone["sound"], self.echo)
            for start, sound in self.people:
                self._add(heard, start - began, sound, 1.0)
            self.now += frames / RATE
        return self._bytes(heard)

    def talk(self, sound: np.ndarray) -> float:
        """A person talks from now on. When they began."""
        with self._lock:
            self.people.append((self.now, sound))
            return self.now

    def _predict(self, frame) -> dict:
        self.listened.append(np.array(frame))
        if self.wakes and self.now >= self.wakes[0]:
            self.wakes.pop(0)
            return {"hey_jarvis_v0.1": 0.9}
        return {"hey_jarvis_v0.1": 0.0}


def write_clip(path, sound: np.ndarray) -> str:
    with wave.open(str(path), "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(RATE)
        clip.writeframes(Room._bytes(sound))
    return str(path)


def heard_in(path) -> np.ndarray:
    return Room._sound(str(path))
