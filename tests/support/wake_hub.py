"""The real hub with its voice channel in a simulated room, for the wake word (H602, H533).

The sound libraries, the language model and the two speech engines are stand-ins; the wake word model that comes with
Nerva is the real one, and what it hears are the clips in ``tests/fixtures/wake``.
"""
from __future__ import annotations

import hashlib
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core.voice import mic, pipeline, stt, wake_ears, wake_feed, wake_setup, wake_word
from tests.golden_harness import FAKE_MODEL, FakeBackend
from tests.support.host_sound import Room, speech, write_clip

CLIPS = Path(__file__).resolve().parents[1] / "fixtures" / "wake"
OWNER, USER = {"X-Admin-Token": "wake-owner"}, {"X-User-Token": "wake-user"}


def clip(name: str):
    return Room._sound(str(CLIPS / f"{name}.wav"))


def until(done, seconds: float = 20.0):
    end = time.monotonic() + seconds
    while not (found := done()):
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.002)
    return found


def small_model(text: str = "tiny") -> tuple[dict, dict[str, bytes]]:
    """The list of models with files small enough for a test, and those files."""
    files = {"config.json": b"{}", "model.bin": text.encode() * 4096}
    real = wake_setup.manifest()
    row = {**real["setup"][0], "files": [{"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                                         for name, data in files.items()]}
    return {**real, "setup": [row]}, files


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import settings_db

    folder, patch = tmp_path_factory.mktemp("wake"), pytest.MonkeyPatch()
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
    """The hub's voice channel in a room, allowed to listen and not started yet. openwakeword is not installed."""
    from agents import web
    from agents.core import settings_db
    from agents.core.routers._deps import user_guard

    # tests/conftest.py lets everybody in and clears the tokens; here the real guards decide.
    for guard in (user_guard, web._user_guard):
        web.app.dependency_overrides.pop(guard, None)
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER["X-Admin-Token"])
    monkeypatch.setattr(web, "USER_TOKEN", USER["X-User-Token"])
    room, model, channel = Room(pace_s=0.001), FakeBackend(reply="It is noon."), app.orch.channels["voice"]
    monkeypatch.setitem(sys.modules, "pygame", room.loudspeaker)
    monkeypatch.setattr(wake_word, "pyaudio", room.microphone, raising=False)
    monkeypatch.setattr(wake_word, "HAS_OWW", False)
    monkeypatch.setattr(wake_word, "HAS_PYAUDIO", True)
    monkeypatch.setattr(pipeline, "now", lambda: room.now)
    monkeypatch.setattr(pipeline, "LOOK_S", 0.002)
    monkeypatch.setattr(pipeline, "TEMP_DIR", app.folder / "audio")
    monkeypatch.setattr(mic, "ARBITER", mic.MicArbiter(audit=lambda *_: None))
    monkeypatch.setattr(wake_setup, "_JOBS", {})
    monkeypatch.setattr(wake_ears, "_loaded", None)
    spoken, asked = [], []                       # what Nerva says, and what the big speech model writes down
    small = SimpleNamespace(answers=[], heard=[], options=[], asked=[])      # ... and the small one, for the beginning of a sentence

    class Small:
        def __init__(self, where, **options):
            small.options.append((where, options))

        def transcribe(self, samples, **options):
            small.heard.append(samples)
            small.asked.append(options)
            text = small.answers.pop(0) if small.answers else ""
            return iter([SimpleNamespace(text=text, no_speech_prob=0.0)] if text else []), None

    async def speak(text, *_args, **_options):
        spoken.append(text)
        return write_clip(app.folder / f"clip-{len(spoken)}.wav", speech(1.0, seed=len(spoken)))

    async def transcribe(_path, **_options):
        return asked.pop(0) if asked else "[silence]"

    monkeypatch.setattr(stt, "WhisperModel", Small, raising=False)
    monkeypatch.setattr(stt, "HAS_WHISPER", True)
    monkeypatch.setattr(pipeline, "STTEngine", lambda **_: SimpleNamespace(transcribe_async=transcribe))
    monkeypatch.setattr(pipeline, "TTSEngine", lambda **_: SimpleNamespace(speak=speak))
    call = app.client.portal.call

    def settings(words=("nerva", "jarvis"), surfaces=("host", "hud")):
        """Saved in the settings page: the hub follows at once."""
        for category, values in (("general", {"wake_words": list(words)}), ("voice", {"mic_surfaces": list(surfaces)})):
            answer = app.client.put(f"/api/admin/settings/{category}", json={"values": values}, headers=OWNER)
            assert answer.status_code == 200, answer.text

    async def ready():
        router = app.orch.llm_router
        router._backend, router._backend_name, router._detected_model = model, "fake-local", FAKE_MODEL
        router._local_model, router._local_available = FAKE_MODEL, True
        router._ollama_available = router._cloud_available = router._claude_available = False
        await channel.stop()

    call(ready)
    settings_db.put_category("voice", {"stt_language": "en"})
    settings()
    yield SimpleNamespace(room=room, model=model, channel=channel, spoken=spoken, asked=asked, small=small, call=call,
                          settings=settings, orch=app.orch, client=app.client, folder=app.folder,
                          start=lambda: call(channel.start), prompts=lambda: [c["prompt"] for c in model.calls])
    until(lambda: not channel.pipeline or not channel.pipeline._exchanges)
    call(channel.stop)
    wake_feed.PAGES.forget()
