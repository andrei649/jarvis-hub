"""tones.py — the short tones of a voice conversation on the hub's own loudspeaker (H532).

``start``: speak now. ``stop``: what you said was heard. ``thinking``: the answer is still being worked on.
``end``: the conversation is over. A page plays the same ones (``frontend/src/voice-cues.ts``; both are held to
``frontend/src/test/voice-control-cases.json``). They are made here, so there is no sound file.
"""
from __future__ import annotations

import functools
import io
import wave

RATE = 16_000
LOUDNESS = 0.12
#: Each tone: pitch in Hz and length in milliseconds, one after the other.
TONES: dict[str, tuple[tuple[int, int], ...]] = {
    "start": ((660, 70), (880, 90)), "stop": ((520, 90),), "thinking": ((440, 50),), "end": ((660, 80), (440, 130)),
}
#: How long a note takes to rise and to fade, so that it does not click.
EDGE_S = 0.008


def seconds(name: str) -> float:
    return sum(ms for _, ms in TONES[name]) / 1000


@functools.lru_cache(maxsize=len(TONES))
def wav(name: str, rate: int = RATE) -> bytes:
    """The tone as a WAV file."""
    import numpy as np

    notes = []
    for pitch, ms in TONES[name]:
        at = np.arange(round(ms * rate / 1000)) / rate
        edge = np.minimum(1.0, np.minimum(at, at[::-1]) / EDGE_S)
        notes.append(LOUDNESS * edge * np.sin(2 * np.pi * pitch * at))
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(rate)
        clip.writeframes((np.concatenate(notes) * 32767).astype("<i2").tobytes())
    return out.getvalue()


def play(name: str) -> float:
    """Play a tone beside whatever plays; how many seconds it lasts, 0 when this computer cannot. Opens the sound
    card, so call it off the event loop."""
    import pygame

    pygame.mixer.init()
    pygame.mixer.Sound(io.BytesIO(wav(name))).play()
    return seconds(name)


__all__ = ["TONES", "play", "seconds", "wav"]
