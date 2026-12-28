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

import pytest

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


@pytest.mark.parametrize("echo, delay_s, loudness", [(0.5, 0.12, 0.5), (1.5, 0.4, 0.95)])
def test_its_own_voice_in_the_microphone_does_not_stop_the_reply_and_a_person_over_it_does(host, echo, delay_s, loudness):
    host.room.echo, host.room.delay_s = echo, delay_s
    ask(host)
    until(lambda: host.room.played)
    wait(host, 4.0)
    assert host.room.busy() and host.room.played[0]["to"] - host.room.played[0]["from"] == pytest.approx(6.0)
    began = host.room.talk(speech(3.0, pitch=210, loudness=loudness, seed=60))
    until(lambda: not host.room.busy())
    assert 0 < host.room.played[0]["to"] - began < 2.4
    assert len(host.room.played) == 1
