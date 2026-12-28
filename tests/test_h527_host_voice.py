"""H527 on the hub's own loudspeaker and microphone: a reply is heard while the model still writes it,
its echo does not stop it, and a person who talks over it does.

The hub is the real app with its voice channel; sound libraries, wake word model, speech engines and the
language model are stand-ins, in one room (``tests/support/host_sound.py``).
"""
from __future__ import annotations

import asyncio
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from agents.core.live_tool_text import LiveToolText
from agents.core.voice import mic, pipeline, wake_word
from tests.golden_harness import FAKE_MODEL, FakeBackend
from tests.support.host_sound import Room, heard_in, speech, write_clip

FIRST = "The harbour opened in 1909. "
REST = "It grew for forty years. Then the last crane was sold."


class Model(FakeBackend):
    """Writes its first sentence, waits for :attr:`go_on`, then writes the rest."""

    def __init__(self) -> None:
        super().__init__(reply=FIRST + REST)
        self.go_on = threading.Event()
        self.ended: list[str] = []

    async def generate_stream(self, model, prompt, system="", max_tokens=1024, temperature=0.7, on_token=None, **_):
        self.calls.append({"prompt": prompt})
        try:
            for piece in FIRST.split(" "):
                await on_token(piece + " " if piece else "")
            while not self.go_on.is_set():
                await asyncio.sleep(0.002)
            await on_token(REST)
        except asyncio.CancelledError:
            self.ended.append("stopped")
            raise
        self.ended.append("finished")
        return FIRST + REST


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import settings_db

    folder, patch = tmp_path_factory.mktemp("h527"), pytest.MonkeyPatch()
    patch.setattr(settings_db, "DB_PATH", folder / "settings.db")
    patch.setattr(settings_db, "_initialized", False)
    patch.setattr(settings_db, "_wal_set", False)
    patch.setenv("JARVIS_HOME", str(folder))
    patch.setenv("JARVIS_LLM_WARMUP", "0")
    patch.setattr(web, "ADMIN_TOKEN", "")
    try:
        settings_db.put_category("channels", {"rate_limit": 600})
        with TestClient(web.app) as client:
            yield SimpleNamespace(client=client, orch=web.orch, folder=folder)
    finally:
        patch.undo()


@pytest.fixture
def host(app, monkeypatch):
    """The hub's voice channel in a room, with its microphone open."""
    room, model, channel = Room(), Model(), app.orch.channels["voice"]
    monkeypatch.setitem(sys.modules, "pygame", room.loudspeaker)
    monkeypatch.setattr(wake_word, "pyaudio", room.microphone, raising=False)
    monkeypatch.setattr(wake_word, "openwakeword", room.wake_model, raising=False)
    monkeypatch.setattr(wake_word, "HAS_OWW", True)
    monkeypatch.setattr(wake_word, "HAS_PYAUDIO", True)
    monkeypatch.setattr(pipeline, "now", lambda: room.now)
    monkeypatch.setattr(pipeline, "LOOK_S", 0.002)
    monkeypatch.setattr(pipeline, "TEMP_DIR", app.folder / "audio")         # nothing has made it yet
    monkeypatch.setattr(mic, "ARBITER", mic.MicArbiter(allowed=lambda: ["host", "hud"], audit=lambda *_: None))
    spoken, asked, recordings = [], ["tell me about the harbour"], []

    async def speak(text, *_args, **_options):
        spoken.append(text)
        return write_clip(app.folder / f"clip-{len(spoken)}.wav", speech(6.0, seed=len(spoken)))

    async def transcribe(path):
        recordings.append(heard_in(path))
        return asked.pop(0) if asked else "[silence]"

    call = app.client.portal.call

    async def ready():
        router = app.orch.llm_router
        router._backend, router._backend_name, router._detected_model = model, "fake-local", FAKE_MODEL
        router._local_model, router._local_available = FAKE_MODEL, True
        router._ollama_available = router._cloud_available = router._claude_available = False
        await channel.stop()
        await channel.start()
        channel.pipeline.tts = SimpleNamespace(speak=speak)
        channel.pipeline.stt = SimpleNamespace(transcribe_async=transcribe)

    call(ready)
    yield SimpleNamespace(room=room, model=model, channel=channel, spoken=spoken, asked=asked, recordings=recordings,
                          call=call, orch=app.orch, client=app.client)
    model.go_on.set()
    until(lambda: not channel.pipeline or not channel.pipeline._exchanges)
    call(channel.stop)


def until(done, seconds: float = 20.0):
    end = time.monotonic() + seconds
    while not (found := done()):
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.002)
    return found


def ask(host) -> None:
    """The wake word, and a question after it."""
    host.room.wakes.append(host.room.now)
    until(lambda: not host.room.wakes)
    host.room.talk(speech(1.5, pitch=210, loudness=0.4, seed=50))
    until(lambda: host.recordings)


def wait(host, seconds: float) -> None:
    """Until *seconds* have passed in the room."""
    end = host.room.now + seconds
    until(lambda: host.room.now >= end)


def test_the_first_sentence_is_heard_while_the_rest_is_still_being_written_and_everything_is_said_once(host):
    ask(host)
    until(lambda: host.room.played)
    assert host.spoken == ["The harbour opened in 1909."] and host.model.ended == []
    host.model.go_on.set()
    until(lambda: len(host.room.played) == 3)
    until(lambda: not host.channel.pipeline._exchanges)
    assert host.spoken == ["The harbour opened in 1909.", "It grew for forty years.", "Then the last crane was sold."]
    clips = host.room.played
    assert all(after["from"] >= before["to"] for before, after in zip(clips, clips[1:], strict=False))


def test_an_answer_after_a_tool_is_said_once_though_its_final_text_leaves_out_what_was_said_before(host, monkeypatch):
    """A turn with tools streams the words before each tool too; its reply is only the last of them (H362)."""
    async def with_a_tool(model, prompt, on_token=None, **_):
        live = LiveToolText(on_token)
        for written in ("I look in the register:", "The harbour opened in 1909. It grew for forty years."):
            live.next_round()
            for word in written.split(" "):
                await live.feed(word + " ")
        await live.finish(written)
        host.model.ended.append("finished")
        return written

    monkeypatch.setattr(host.model, "generate_stream", with_a_tool)
    ask(host)
    until(lambda: host.model.ended)
    until(lambda: not host.channel.pipeline._exchanges)
    said = [" ".join(words.split()) for words in host.spoken]
    assert said == ["I look in the register: The harbour opened in 1909.", "It grew for forty years."]


def test_talk_in_the_room_while_nerva_works_in_silence_between_two_sentences_stops_nothing(host):
    ask(host)
    until(lambda: host.room.played)
    until(lambda: not host.room.busy())
    wait(host, 1.5)
    host.room.talk(speech(3.0, pitch=210, loudness=0.6, seed=62))          # to somebody else, or the television
    wait(host, 5.0)
    assert host.model.ended == [] and len(host.recordings) == 1
    host.model.go_on.set()
    until(lambda: not host.channel.pipeline._exchanges)
    assert host.spoken == ["The harbour opened in 1909.", "It grew for forty years.", "Then the last crane was sold."]


@pytest.mark.parametrize("echo, delay_s, loudness, within", [(0.5, 0.12, 0.5, 1.2), (1.5, 0.4, 0.95, 2.4)])
def test_its_own_voice_in_the_microphone_does_not_stop_the_reply_and_a_person_over_it_does(
        host, echo, delay_s, loudness, within):
    host.room.echo, host.room.delay_s = echo, delay_s
    ask(host)
    until(lambda: host.room.played)
    wait(host, 4.0)
    assert host.room.busy() and host.room.played[0]["to"] - host.room.played[0]["from"] == pytest.approx(6.0)
    began = host.room.talk(speech(3.0, pitch=210, loudness=loudness, seed=60))
    until(lambda: not host.room.busy())
    assert 0 < host.room.played[0]["to"] - began < within
    assert len(host.room.played) == 1


# ── H611: what is said over the answer ───────────────────────────────────────


def set_talk_over(monkeypatch, value: str) -> None:
    from agents.core import settings_db

    read = settings_db.get_value
    monkeypatch.setattr(settings_db, "get_value", lambda category, key, default=None: value if (category, key) == (
        "voice", "talk_over") else read(category, key, default))


def talk_over(host, seconds: float = 1.5):
    """A person talks over the first sentence, once the room is known. Their voice."""
    until(lambda: host.room.played)
    wait(host, 3.0)
    said = speech(seconds, pitch=210, loudness=0.6, seed=61)
    host.room.talk(said)
    return said


def stops_written(host) -> list[dict]:
    """The stops in the order they were written (the log lists its newest first)."""
    return [row["metadata"] for row in host.orch.intent_log.list(200)[::-1] if row["action"] == "chat.stop"]


def test_talking_over_the_answer_stops_its_turn_and_the_new_question_is_heard_from_its_first_word(host):
    before = len(stops_written(host))
    host.asked.append("only the last one please")
    ask(host)
    said = talk_over(host)
    until(lambda: host.model.ended)
    assert host.model.ended == ["stopped"]
    until(lambda: len(host.recordings) == 2)
    # The first tenth of a second of what the person said stands in the recording, loud and clear.
    start, heard = said[800:2400], host.recordings[1]
    match = np.correlate(heard, start, "valid")
    assert match.max() > 0.8 * float(start @ start)
    host.model.go_on.set()
    until(lambda: len(host.model.calls) == 2 and host.model.ended[1:] == ["finished"])
    assert "only the last one please" in host.model.calls[1]["prompt"]
    until(lambda: not host.channel.pipeline._exchanges)
    assert not [words for words in host.spoken if "Stopped" in words]
    assert host.spoken[:2] == ["The harbour opened in 1909.", "The harbour opened in 1909."]
    stops = stops_written(host)[before:]
    assert [(stop["surface"], stop["stopped"], stop["held"]) for stop in stops] == [("voice", 1, False)]


def test_set_to_quiet_only_the_voice_stops_and_the_question_waits_for_the_end_of_the_answer(host, monkeypatch):
    set_talk_over(monkeypatch, "quiet")
    host.asked.append("only the last one please")
    ask(host)
    talk_over(host)
    until(lambda: not host.room.busy())
    wait(host, 4.0)
    assert host.model.ended == [] and len(host.model.calls) == 1
    host.model.go_on.set()
    until(lambda: len(host.model.calls) == 2)
    until(lambda: len(host.spoken) > 1)
    assert host.model.ended[0] == "finished" and host.spoken[1] == "The harbour opened in 1909."


def test_set_to_off_the_answer_is_said_to_its_end(host, monkeypatch):
    set_talk_over(monkeypatch, "off")
    ask(host)
    talk_over(host)
    wait(host, 2.0)
    assert host.room.busy() and len(host.recordings) == 1


def test_the_wake_word_in_its_own_voice_starts_no_recording(host):
    ask(host)
    until(lambda: host.room.played)
    given = len(host.room.listened)
    host.room.wakes.append(host.room.now + 1.0)           # what the model would say of "Jarvis" from the loudspeaker
    wait(host, 5.0)
    assert host.room.busy() and len(host.room.listened) == given and len(host.recordings) == 1
    host.room.wakes.clear()
    host.model.go_on.set()
    until(lambda: not host.channel.pipeline._exchanges)
    wait(host, 2.0)
    assert len(host.room.listened) > given                # and it listens again afterwards
    assert host.room.opened == 1


def test_what_it_was_just_saying_is_no_question_when_it_comes_back_as_a_transcript(host):
    host.asked.append("the harbor opened in 1909")
    ask(host)
    talk_over(host)
    until(lambda: len(host.recordings) == 2)
    until(lambda: not host.channel.pipeline._exchanges)
    assert len(host.model.calls) == 1


def test_an_announcement_can_be_talked_over_and_what_was_said_is_answered(host):
    host.asked[:] = ["how late is the next one"]
    future = host.client.portal.start_task_soon(host.channel.send, "The ferry of six o'clock was cancelled.")
    talk_over(host)
    assert future.result(timeout=20)
    until(lambda: host.model.calls)
    assert "how late is the next one" in host.model.calls[0]["prompt"]


def test_an_announcement_waits_for_somebody_who_is_talking_and_is_still_made(host):
    host.asked[:] = ["how late is the next one"]
    send = host.client.portal.start_task_soon
    first = send(host.channel.send, "The ferry of six o'clock was cancelled.")
    talk_over(host, 2.5)
    until(lambda: not host.room.busy())
    second = send(host.channel.send, "The bell in the harbour rings at eight.")
    until(lambda: len(host.recordings) == 1)
    assert len(host.room.played) == 1                      # nothing was said into their sentence
    host.model.go_on.set()
    assert first.result(timeout=20) and second.result(timeout=20)
    at = host.spoken.index("The bell in the harbour rings at eight.")
    assert f"clip-{at + 1}.wav" in [clip["path"].rsplit("/", 1)[-1] for clip in host.room.played]


def test_a_microphone_given_up_in_the_middle_of_a_sentence_keeps_nothing_of_it(host):
    host.room.wakes.append(host.room.now)
    until(lambda: host.channel.pipeline._recording is not None)
    host.room.talk(speech(3.0, pitch=210, loudness=0.4, seed=50))
    wait(host, 1.0)
    pipeline_now = host.channel.pipeline
    host.call(host.channel.stop)
    until(lambda: not pipeline_now._exchanges)
    assert host.recordings == [] and host.model.calls == []


# ── H316: a question in the middle of a spoken turn ──────────────────────────

QUESTION = "Which harbour?\n1. The old one (Recommended)\n2. The new one"


@pytest.fixture
def asking(host, monkeypatch):
    """A turn that writes a sentence, asks a question with the clarify tool's own code and then ends."""
    told = []

    async def with_a_question(model, prompt, on_token=None, **_):
        host.model.calls.append({"prompt": prompt})
        try:
            for piece in ("I look it up. ", "One ", "question: "):
                await on_token(piece)
            told.append(await host.orch._pending_input_service().clarify(
                {"question": "Which harbour?", "choices": ["The old one", "The new one"]}))
            await on_token("\nIt opened in 1909.")
        except asyncio.CancelledError:
            host.model.ended.append("stopped")
            raise
        host.model.ended.append("finished")
        return "It opened in 1909."

    monkeypatch.setattr(host.model, "generate_stream", with_a_question)
    host.told = told
    return host


def question_is_heard(host) -> None:
    until(lambda: QUESTION in host.spoken)
    until(lambda: len(host.room.played) == host.spoken.index(QUESTION) + 1)


def test_a_question_comes_after_what_was_written_before_it_and_its_echo_is_no_answer(asking):
    asking.asked.append("the second one")
    ask(asking)
    question_is_heard(asking)
    assert asking.spoken == ["I look it up.", "One question:", QUESTION]
    until(lambda: not asking.room.busy())
    wait(asking, 4.0)                                       # a person who thinks before the answer
    assert len(asking.recordings) == 1 and asking.told == []
    asking.room.talk(speech(1.0, pitch=210, loudness=0.4, seed=63))
    until(lambda: asking.told)
    assert asking.told[0]["user_response"] == "The new one"
    until(lambda: not asking.channel.pipeline._exchanges)
    assert asking.model.ended == ["finished"] and asking.spoken[3:] == ["It opened in 1909."]
    clips = asking.room.played
    assert all(after["from"] >= before["to"] for before, after in zip(clips, clips[1:], strict=False))


@pytest.mark.parametrize("talk", ["stop", "quiet"])
def test_an_answer_that_begins_over_the_question_answers_it_and_ends_no_turn(asking, monkeypatch, talk):
    set_talk_over(monkeypatch, talk)
    before = len(stops_written(asking))
    asking.asked.append("the second one")
    ask(asking)
    question_is_heard(asking)
    wait(asking, 3.0)
    asking.room.talk(speech(1.5, pitch=210, loudness=0.6, seed=64))
    until(lambda: asking.told)
    assert asking.told[0]["user_response"] == "The new one"
    until(lambda: not asking.channel.pipeline._exchanges)
    assert asking.model.ended == ["finished"] and len(asking.model.calls) == 1
    assert asking.spoken[-1] == "It opened in 1909." and len(stops_written(asking)) == before


@pytest.mark.parametrize("talk", ["stop", "off"])
def test_a_short_answer_at_once_after_the_question_is_heard(asking, monkeypatch, talk):
    set_talk_over(monkeypatch, talk)
    asking.asked.append("the second one")
    ask(asking)
    question_is_heard(asking)
    until(lambda: not asking.room.busy())
    wait(asking, 0.3)
    said = speech(0.8, pitch=210, loudness=0.5, seed=65)
    asking.room.talk(said)
    until(lambda: asking.told)
    assert asking.told[0]["user_response"] == "The new one"
    start, heard = said[800:2400], asking.recordings[1]
    assert np.correlate(heard, start, "valid").max() > 0.8 * float(start @ start)      # from its first word


def test_what_was_said_over_the_words_before_a_question_is_no_answer_to_it_and_comes_next(asking, monkeypatch):
    set_talk_over(monkeypatch, "quiet")
    asking.asked += ["and what about the crane", "the second one"]
    ask(asking)
    talk_over(asking)                                       # over "I look it up."
    until(lambda: QUESTION in asking.spoken and asking.room.busy())
    until(lambda: len(asking.recordings) == 2)              # it is understood at once: it could be a stop phrase (H532)
    assert asking.told == [] and asking.room.busy() and len(asking.model.calls) == 1
    until(lambda: not asking.room.busy())
    wait(asking, 1.0)
    asking.room.talk(speech(1.0, pitch=210, loudness=0.4, seed=66))
    until(lambda: asking.told)
    assert asking.told[0]["user_response"] == "The new one"
    until(lambda: len(asking.model.calls) == 2)
    assert "and what about the crane" in asking.model.calls[1]["prompt"]
    asking.call(asking.channel.stop)
