"""H527: Nerva's own voice in the microphone does not interrupt it; a person over it does.

The same cases hold the browser's detector (``frontend/src/test/barge-detector.test.ts``)."""
import json
from pathlib import Path

import pytest

from agents.core.voice.echo_guard import EchoGuard, is_own_speech

SHARED = json.loads((Path(__file__).parents[1] / "frontend/src/test/barge-cases.json").read_text(encoding="utf-8"))


def barge_at(case: dict, guard: EchoGuard) -> int | None:
    own = case["own"] or [None] * len(case["mic"])
    for number, (mic, level) in enumerate(zip(case["mic"], own, strict=True)):
        if guard.hear(number * SHARED["step_ms"], mic, level) == "barge":
            return number * SHARED["step_ms"]
    return None


@pytest.mark.parametrize("case", SHARED["cases"], ids=lambda case: case["name"])
def test_the_guard_answers_every_shared_case_as_the_browser_does(case):
    at = barge_at(case, EchoGuard())
    assert at == case["barge_at"]
    assert (at is None) == ("somebody_from" not in case)
    if at is not None:
        assert 0 < at - case["somebody_from"] <= case["within"]


def test_the_guard_says_how_late_and_how_loud_its_own_voice_comes_back():
    guard = EchoGuard()
    barge_at(SHARED["cases"][0], guard)
    assert guard.delay_ms == 120 and 0.4 < guard.echo < 0.8


@pytest.mark.parametrize("transcript, own", SHARED["own_speech"])
def test_what_nerva_was_saying_is_told_from_what_a_person_says_in_its_words(transcript, own):
    """H611: the same answers as ``isOwnSpeech`` in the browser."""
    assert is_own_speech(transcript, SHARED["spoken"]) is own
