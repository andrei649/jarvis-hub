"""Tell a person who talks over Nerva from Nerva's own voice in the microphone (H527).

Without this, a loud speaker near the microphone makes Nerva interrupt itself. The browser's echo
canceller helps, but it can be absent, weak, or unaware of the sound that plays; the host's
microphone has none at all. So the listener is told how loud Nerva's own sound is at each moment
and works out from that what the microphone must be hearing of it: how much later it arrives, how
loud it comes back, how long the room rings after it. Only sound well above that is somebody else.

``frontend/src/barge-detector.ts`` is the same detector for the browser; both are held to the cases
in ``frontend/src/test/barge-cases.json``, so a change here must land there too.

Levels are the root mean square of a slice of sound, 0 to 1. Pure: no audio device, no clock.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import deque

#: Over-talk must last this long (a cough or a door is shorter) before it stops Nerva.
BARGE_MS = 360.0
#: Quieter than this is nobody who talks to the microphone.
FLOOR = 0.03
#: The bar when nobody can say how loud Nerva's own sound is: you have to speak up.
BLIND_FLOOR = 0.09
#: That bar also rises with the loudest of what was heard, up to here.
BLIND_CEILING = 0.3
#: How much later than it plays a sound may come back: device buffers, a wireless speaker, the room.
MAX_DELAY_MS = 600.0
STEP_MS = 40.0
#: Nerva's own sound counts as playing above this level.
AUDIBLE = 0.01
#: What the room keeps of a sound after 40 ms.
RINGS = 0.7
#: Room for echo above the loudest that came back so far.
MARGIN = 1.5
#: The share of the margin that already counts as "maybe somebody": the recording starts there.
EARLY = 0.85
#: Sound that follows Nerva's own this closely is Nerva, however loud (the volume was turned up).
FOLLOWS = 0.85
_WINDOW = 75            # 3 s of slices, to find the delay
_RECENT = 25            # 1 s, to say whether the sound follows now
_KNOWN = 12             # this many slices with sound teach enough to judge
_RATIOS = 200
_ENOUGH = 38            # 1.5 s of slices whose movement has nothing to do with Nerva's own: somebody talks
_STRANGE = 0.6
_FIRM = 0.75
_LOOK_EVERY = 5         # the delay does not change from one slice to the next


def _alike(xs: list[float], ys: list[float]) -> float:
    """How alike two rows of levels move: 1 the same, 0 nothing to do with each other."""
    n = len(xs)
    if n < 8:
        return 0.0
    mean_x, mean_y = sum(xs) / n, sum(ys) / n
    both = square_x = square_y = 0.0
    for x, y in zip(xs, ys, strict=True):
        dx, dy = x - mean_x, y - mean_y
        both, square_x, square_y = both + dx * dy, square_x + dx * dx, square_y + dy * dy
    return both / (square_x * square_y) ** 0.5 if square_x > 1e-9 and square_y > 1e-9 else 0.0


def _share(values, part: float) -> float:
    ranked = sorted(values)
    return ranked[min(len(ranked) - 1, int(part * len(ranked)))]


class EchoGuard:
    """Fed one slice at a time with :meth:`hear`. What it learned of the room stays for the next reply."""

    def __init__(self) -> None:
        self._own: deque[tuple[float, float]] = deque(maxlen=64)      # (when, how loud Nerva played)
        self._slices: deque[tuple[float, list[float]]] = deque(maxlen=_WINDOW)
        self._ratios: deque[float] = deque(maxlen=_RATIOS)
        self._blind: deque[float] = deque(maxlen=100)
        self._delay: int | None = None
        self._match = 1.0                     # how well the last seconds follow Nerva's own sound
        self._sure = False                    # it did follow once: a loud cough does not undo that
        self._looked = 0
        self._rings = 0.0
        self._talk = 0.0
        self._last: float | None = None

    @property
    def delay_ms(self) -> float | None:
        """How long Nerva's sound takes to come back, once known."""
        return None if self._delay is None else self._delay * STEP_MS

    @property
    def echo(self) -> float | None:
        """How loud it comes back, as a share of what is played."""
        return _share(self._ratios, 0.9) if len(self._ratios) >= _KNOWN else None

    def rest(self) -> None:
        """Nerva stopped speaking: what counts as talk starts again from nothing."""
        self._talk = 0.0
        self._last = None

    def hear(self, now: float, mic: float, own: float | None) -> str:
        """*mic* is the level heard at *now* (milliseconds), *own* what Nerva plays at that moment:
        0 for silence, None when it plays and nobody knows how loud. ``"barge"`` once somebody has
        talked long enough, ``"maybe"`` while it may be somebody, else ``""``."""
        passed = STEP_MS if self._last is None else min(100.0, max(0.0, now - self._last))
        self._last = now
        if own is None:
            loud, maybe = self._hear_blind(mic)
        else:
            loud, maybe = self._hear_beside(now, mic, own)
        self._talk = self._talk + passed if loud else max(0.0, self._talk - passed / 2)
        if self._talk >= BARGE_MS:
            self._talk = 0.0
            return "barge"
        return "maybe" if maybe or self._talk > 0 else ""

    def _hear_blind(self, mic: float) -> tuple[bool, bool]:
        if len(self._blind) < _RECENT:              # the first second only teaches how loud it is here
            self._blind.append(mic)
            return False, False
        bar = min(BLIND_CEILING, max(BLIND_FLOOR, 2 * _share(self._blind, 0.9)))
        if mic <= bar:
            self._blind.append(mic)
        return mic > bar, mic > EARLY * bar

    def _hear_beside(self, now: float, mic: float, own: float) -> tuple[bool, bool]:
        self._own.append((now, own))
        played = self._played(now)
        self._slices.append((mic, played))
        self._find_delay()
        near = (played if self._delay is None else
                played[max(0, self._delay - 2):self._delay + 3])
        self._rings = max(max(near), self._rings * RINGS)
        quiet = _share([level for level, _ in self._slices], 0.1)
        floor = max(FLOOR, 2.5 * quiet) if len(self._slices) >= 8 else FLOOR
        sounds = self._rings > AUDIBLE
        if not sounds:
            return mic > floor, mic > EARLY * floor
        known = len(self._ratios) >= _KNOWN
        bar = max(floor, MARGIN * _share(self._ratios, 0.9) * self._rings) if known else floor
        if len(self._slices) >= _ENOUGH and self._match < _STRANGE and not self._sure:
            # Taught by a person who talked from Nerva's first word, the echo would look far too loud.
            bar, loud = floor, mic > floor
        elif known:
            loud = mic > bar and self._follows() < FOLLOWS
        else:
            loud = mic > bar and len(self._slices) >= _KNOWN and self._follows() < FOLLOWS / 2
        if not loud:
            self._ratios.append(mic / self._rings)
        return loud, loud or (known and mic > EARLY * bar)

    def _played(self, now: float) -> list[float]:
        """How loud Nerva was at each step back from *now*."""
        rows, at = list(self._own), len(self._own) - 1
        found = []
        for step in range(int(MAX_DELAY_MS / STEP_MS) + 1):
            then = now - step * STEP_MS
            while at > 0 and rows[at][0] > then + STEP_MS / 2:
                at -= 1
            found.append(rows[at][1] if abs(rows[at][0] - then) <= 1.5 * STEP_MS else 0.0)
        return found

    def _find_delay(self) -> None:
        self._looked += 1
        if len(self._slices) < _KNOWN or self._looked % _LOOK_EVERY:
            return
        heard = [level for level, _ in self._slices]
        scores = [_alike(heard, [played[step] for _, played in self._slices])
                  for step in range(len(self._slices[-1][1]))]
        best = max(range(len(scores)), key=scores.__getitem__)
        if scores[best] > 0.5 and (self._delay is None or scores[best] > scores[self._delay] + 0.05):
            self._delay = best
        self._match = scores[best]
        self._sure = self._sure or (len(self._slices) >= _ENOUGH and self._match >= _FIRM)

    def _follows(self) -> float:
        recent = list(self._slices)[-_RECENT:]
        heard = [level for level, _ in recent]
        steps = range(len(recent[-1][1])) if self._delay is None else (self._delay,)
        return max(_alike(heard, [played[step] for _, played in recent]) for step in steps)


def _words(text: str) -> list[str]:
    plain = "".join(ch for ch in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(ch))
    return re.findall(r"[^\W_]+", plain)


def is_own_speech(transcript: str, spoken: list[str]) -> bool:
    """Whether *transcript* is Nerva hearing itself (H611): four words or more that stand, in order and
    nearly all of them, in what it was just saying. Fewer can be an answer that takes up its words
    ("the second one"), and those are the person's. ``isOwnSpeech`` in ``voice.ts`` is its twin."""
    said, own = _words(transcript), _words(" ".join(spoken))
    enough = math.ceil(len(said) * 0.8)
    if len(said) < 4 or len(own) < len(said) * 0.8:
        return False
    stretch = math.ceil(len(said) * 1.3)
    for start in range(int(len(own) - len(said) * 0.8) + 1):
        part = own[start:start + stretch]
        row = [0] * (len(part) + 1)
        for word in said:
            before, row = row, [0]
            for at, other in enumerate(part, start=1):
                row.append(before[at - 1] + 1 if word == other else max(before[at], row[at - 1]))
        if row[-1] >= enough:
            return True
    return False


__all__ = ["BARGE_MS", "EchoGuard", "FLOOR", "STEP_MS", "is_own_speech"]
