"""H532: how a hands-free voice conversation is steered without a hand on it — words that end it, tones
that say what the microphone does, and one talk key that every client reads from the hub.

The hub is the real app; its loudspeaker and microphone stand in one room (``tests/support/host_sound.py``).
The pages' half of the same rules is ``frontend/src/test/voice-controls.test.tsx`` and
``frontend/e2e/voice-controls.spec.ts``.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from tests.support.host_sound import RATE, speech
from tests.test_h527_host_voice import (  # noqa: F401 — the hub in a room
    QUESTION,
    app,
    ask,
    asking,
    host,
    question_is_heard,
    talk_over,
    until,
    wait,
)

CASES = json.loads((Path(__file__).parents[1] / "frontend/src/test/voice-control-cases.json").read_text(encoding="utf-8"))


@pytest.fixture
def voice_settings(app):  # noqa: F811
    from agents.core import settings_db

    before = {row["key"]: row["value"] for row in settings_db.get_category("voice")}

    def change(**values):
        settings_db.put_category("voice", values)

    yield change
    names = ("talk_key", "cues", "stop_phrases", "silence_ms", "dictation_cleanup", "mic_surfaces", "talk_over")
    settings_db.put_category("voice", {name: before[name] for name in names if name in before})


def at_the_hub():
    """A client on the hub's own computer, which is where the settings are changed without a sign-in."""
    from fastapi.testclient import TestClient

    from agents import web

    return TestClient(web.app, base_url="http://localhost", client=("127.0.0.1", 50000))


def heard(app, monkeypatch, text: str) -> dict:  # noqa: F811
    """What ``POST /api/voice/stt`` answers when Whisper hears *text*."""
    from core.voice import stt

    from agents.core.routers import voice as voice_router

    async def transcribe(_audio, language=None):
        return text

    engine = SimpleNamespace(transcribe_async=transcribe, _use_command=lambda: False)
    monkeypatch.setattr(stt, "HAS_WHISPER", True)
    monkeypatch.setattr(voice_router, "_stt_engine", lambda: engine)
    answer = app.client.post("/api/voice/stt?lang=en", content=b"sound", headers={"Content-Type": "audio/webm"})
    assert answer.status_code == 200, answer.text
    return answer.json()


# ── the words that end it ────────────────────────────────────────────────────


def test_a_recording_says_stop_only_when_a_stop_phrase_is_all_that_was_said(app, monkeypatch):  # noqa: F811
    for text, stop in CASES["stop"]:
        answer = heard(app, monkeypatch, text)
        assert answer.get("stop", False) is stop, text
        assert answer["text"] == text


def test_the_dictation_clean_up_neither_hides_a_stop_phrase_nor_makes_a_question_of_one(
        app, monkeypatch, voice_settings):  # noqa: F811
    voice_settings(dictation_cleanup=True, stop_phrases=["stop", "full stop"])
    for text in ("Stop.", "Um, stop.", "full stop"):       # the clean-up writes the last one as a dot
        assert heard(app, monkeypatch, text).get("stop") is True, text
    assert "stop" not in heard(app, monkeypatch, "Um, stop the backup job")


def test_the_owner_chooses_the_words_and_an_empty_list_switches_them_off(app, monkeypatch, voice_settings):  # noqa: F811
    voice_settings(stop_phrases=["Nerva, that is all"])
    assert heard(app, monkeypatch, "nerva that is all!")["stop"] is True
    assert "stop" not in heard(app, monkeypatch, "stop")
    voice_settings(stop_phrases=[])
    assert "stop" not in heard(app, monkeypatch, "stop")


def test_a_stop_phrase_alone_ends_the_conversation_and_sends_no_turn(host):  # noqa: F811
    host.asked[:] = ["Oprește-te."]
    ask(host)
    until(lambda: not host.channel.pipeline._exchanges)
    assert host.model.calls == [] and host.spoken == [] and len(host.recordings) == 1
    # The microphone goes back to its wake word, and a sentence with the same word in it is a question.
    host.recordings.clear()
    host.asked[:] = ["stop the backup job"]
    ask(host)
    until(lambda: host.model.calls)
    assert "stop the backup job" in host.model.calls[0]["prompt"]


@pytest.mark.parametrize("talking_over", ["stop", "quiet"])
def test_a_stop_phrase_over_the_answer_ends_the_answer_too_and_is_no_question(host, voice_settings, talking_over):  # noqa: F811
    voice_settings(talk_over=talking_over)
    host.asked.append("Oprește-te!")
    ask(host)
    talk_over(host, 0.8)
    until(lambda: host.model.ended)
    assert host.model.ended == ["stopped"]
    until(lambda: not host.channel.pipeline._exchanges)
    assert not [call for call in host.model.calls if "Oprește-te!" in call["prompt"]]
    assert host.spoken == ["The harbour opened in 1909."] and len(host.recordings) == 2


def test_the_wake_word_and_a_stop_phrase_end_an_answer_that_is_not_heard_yet(host, monkeypatch):  # noqa: F811
    begun = []

    async def think(model, prompt, on_token=None, **_):
        begun.append(prompt)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            host.model.ended.append("stopped")
            raise

    monkeypatch.setattr(host.model, "generate_stream", think)
    host.asked.append("stop")
    ask(host)
    until(lambda: begun)
    host.recordings.clear()
    ask(host)
    until(lambda: host.model.ended)
    until(lambda: not host.channel.pipeline._exchanges)
    assert host.model.ended == ["stopped"] and len(begun) == 1 and host.spoken == []


def test_the_wake_word_and_a_stop_phrase_are_heard_while_another_question_waits_for_the_answer_to_be_written(
        host, voice_settings):  # noqa: F811
    voice_settings(talk_over="quiet")
    host.asked[:] = ["tell me about the harbour", "and the lighthouse", "stop"]
    ask(host)
    talk_over(host, 0.8)
    until(lambda: host.channel.pipeline._understood)       # it waits until the first answer is written
    host.recordings.clear()
    ask(host)
    until(lambda: host.model.ended)
    until(lambda: not host.channel.pipeline._exchanges)
    assert host.model.ended == ["stopped"]
    assert not [call for call in host.model.calls if "and the lighthouse" in call["prompt"]]


def test_what_a_stopped_turn_left_running_can_still_speak_when_it_is_done(host, monkeypatch, voice_settings):  # noqa: F811
    voice_settings(talk_over="quiet")
    write, left = host.model.generate_stream, {}

    async def with_work_beside(*args, **options):
        done = asyncio.Event()

        async def later():
            await done.wait()
            return await host.channel.send("Your export is ready.")

        left.setdefault("work", (done, asyncio.create_task(later())))
        return await write(*args, **options)

    monkeypatch.setattr(host.model, "generate_stream", with_work_beside)
    host.asked.append("stop")
    ask(host)
    talk_over(host, 0.8)
    until(lambda: host.model.ended)
    until(lambda: not host.channel.pipeline._exchanges)

    async def finish():
        left["work"][0].set()
        return await left["work"][1]

    assert host.call(finish).status == "sent" and host.spoken[-1] == "Your export is ready."


def test_a_stop_phrase_said_to_a_question_ends_the_turn_that_asked(asking):  # noqa: F811
    asking.asked.append("Stop.")
    ask(asking)
    question_is_heard(asking)
    until(lambda: not asking.room.busy())
    wait(asking, 1.0)
    asking.room.talk(speech(1.0, pitch=210, loudness=0.4, seed=63))
    until(lambda: asking.model.ended)
    until(lambda: not asking.channel.pipeline._exchanges)
    assert asking.model.ended == ["stopped"] and len(asking.model.calls) == 1
    assert asking.spoken == ["I look it up.", "One question:", QUESTION]
    until(lambda: cues(asking)[-1:] == ["end"])


def test_a_stop_phrase_over_the_words_before_a_question_ends_the_turn_while_it_is_asked(asking, voice_settings):  # noqa: F811
    voice_settings(talk_over="quiet")
    asking.asked.append("Stop.")
    ask(asking)
    talk_over(asking)
    until(lambda: asking.model.ended)
    until(lambda: not asking.channel.pipeline._exchanges)
    assert asking.model.ended == ["stopped"] and asking.told == [] and len(asking.model.calls) == 1
    assert len(asking.recordings) == 2 and asking.channel.pipeline._interruption is None


async def test_a_satellite_that_heard_a_stop_phrase_gets_no_turn(app):  # noqa: F811
    from agents.core.voice.wyoming import WyomingEvent, WyomingServer

    asked = []

    async def handler(text):
        asked.append(text)
        return "yes"

    server = WyomingServer(handler)
    answers = [await server.dispatch(WyomingEvent("transcript", {"text": text})) for text in ("Stop.", "stop the music")]
    assert [answer.data["text"] for answer in answers] == ["", "yes"] and asked == ["stop the music"]


# ── the tones ────────────────────────────────────────────────────────────────


def cues(host) -> list[str]:  # noqa: F811
    """The tones that came from the loudspeaker, by name."""
    named = {tuple(pitch for pitch, _ in notes): name for name, notes in CASES["tones"].items()}
    found = []
    for tone in host.room.tones:
        sound, notes, at = tone["sound"], [], 0
        lengths = {round(sum(ms for _, ms in shape) * RATE / 1000): shape for shape in CASES["tones"].values()}
        shape = lengths[len(sound)]
        for _, ms in shape:
            size = round(ms * RATE / 1000)
            part = sound[at:at + size]
            at += size
            notes.append(round(float(np.argmax(np.abs(np.fft.rfft(part, RATE))))))
        found.append(next(name for pitches, name in named.items()
                          if len(pitches) == len(notes) and all(abs(a - b) < 15 for a, b in zip(pitches, notes, strict=True))))
    return found


def test_tones_say_when_it_listens_when_it_has_heard_and_when_it_is_over(host):  # noqa: F811
    host.asked[:] = ["Stop."]
    host.room.wakes.append(host.room.now)
    until(lambda: host.room.tones)                         # nobody speaks yet: go on
    wait(host, 1.0)
    assert host.recordings == []
    host.room.talk(speech(1.0, pitch=210, loudness=0.4, seed=50))
    until(lambda: not host.channel.pipeline._exchanges)
    assert cues(host) == ["start", "stop", "end"]


def test_no_tone_is_in_what_is_transcribed_and_none_starts_a_recording_by_itself(host):  # noqa: F811
    host.room.echo = 1.0
    host.room.wakes.append(host.room.now)
    until(lambda: host.room.tones)
    wait(host, 3.0)
    assert host.recordings == []                           # the tone alone was not taken for somebody
    host.room.talk(speech(1.0, pitch=210, loudness=0.4, seed=50))
    until(lambda: host.recordings)
    spectrum = np.abs(np.fft.rfft(host.recordings[0][:RATE], RATE))
    quiet = host.recordings[0][:RATE // 4]                 # before anybody spoke
    assert np.abs(quiet).max() < 0.02 and spectrum[880] < spectrum[205:215].max() / 5


def test_who_speaks_right_after_the_wake_word_is_not_talked_into(host):  # noqa: F811
    host.asked[:] = ["Stop."]
    said = speech(1.5, pitch=210, loudness=0.4, seed=50)
    host.room.wakes.append(host.room.now)
    host.room.talk(said)
    until(lambda: host.recordings)
    until(lambda: not host.channel.pipeline._exchanges)
    assert cues(host) == ["stop", "end"]
    match = np.correlate(host.recordings[0], said[3200:6400], "valid")
    assert match.max() > 0.8 * float(said[3200:6400] @ said[3200:6400])


def test_a_long_wait_for_the_answer_is_heard_and_ends_with_its_first_word(host, monkeypatch):  # noqa: F811
    from agents.core.voice import pipeline

    monkeypatch.setattr(pipeline, "THINK_AFTER_S", 0.02)
    monkeypatch.setattr(pipeline, "THINK_EVERY_S", 0.02)
    write, may_begin = host.model.generate_stream, []

    async def slowly(*args, **options):
        while not may_begin:
            await asyncio.sleep(0.002)
        return await write(*args, **options)

    monkeypatch.setattr(host.model, "generate_stream", slowly)
    ask(host)
    until(lambda: cues(host).count("thinking") >= 3)
    may_begin.append(True)
    until(lambda: host.room.played)
    so_far = len(host.room.tones)
    until(lambda: not host.room.busy())
    wait(host, 2.0)                                        # between two sentences it is silent
    host.model.go_on.set()
    until(lambda: not host.channel.pipeline._exchanges)
    assert len(host.room.tones) == so_far


def test_no_tone_sounds_between_a_question_and_its_answer_and_the_answer_is_said_to_be_heard(  # noqa: F811
        asking, monkeypatch):  # noqa: F811
    from agents.core.voice import pipeline

    monkeypatch.setattr(pipeline, "THINK_AFTER_S", 0.02)
    monkeypatch.setattr(pipeline, "THINK_EVERY_S", 0.02)
    asking.asked.append("the second one")
    ask(asking)
    question_is_heard(asking)
    so_far = len(asking.room.tones)
    until(lambda: not asking.room.busy())
    wait(asking, 4.0)                                      # a person who thinks before the answer
    assert len(asking.room.tones) == so_far
    asking.room.talk(speech(1.0, pitch=210, loudness=0.4, seed=63))
    until(lambda: asking.told)
    assert asking.told[0]["user_response"] == "The new one"
    until(lambda: len(asking.room.tones) > so_far)
    assert cues(asking)[so_far] == "stop"


def test_switched_off_no_tone_is_played(host, voice_settings):  # noqa: F811
    voice_settings(cues=False)
    host.asked[:] = ["Stop."]
    host.room.wakes.append(host.room.now)
    wait(host, 1.5)
    host.room.talk(speech(1.0, pitch=210, loudness=0.4, seed=50))
    until(lambda: not host.channel.pipeline._exchanges)
    assert host.room.tones == [] and len(host.recordings) == 1


# ── what every client reads from the hub ─────────────────────────────────────


def test_every_client_reads_the_same_key_words_and_thresholds(app, voice_settings):  # noqa: F811
    got = app.client.get("/api/voice/config")
    assert got.status_code == 200 and got.json() == CASES["defaults"]
    voice_settings(talk_key="Ctrl+Alt+T", cues=False, stop_phrases=["enough", " Enough! "], silence_ms=2000)
    assert app.client.get("/api/voice/config").json() == {
        **CASES["defaults"], "talk_key": "mod+alt+t", "cues": False, "stop_phrases": ["enough"], "silence_ms": 2000}


def test_a_key_is_written_in_one_way_and_one_that_no_keyboard_sends_is_refused(app, voice_settings):  # noqa: F811
    from agents.core import settings_db

    for raw, normal in CASES["chords"]:
        voice_settings(talk_key=raw)
        assert app.client.get("/api/voice/config").json()["talk_key"] == normal, raw
    for raw in CASES["refused_chords"]:
        answer = at_the_hub().put("/api/admin/settings/voice", json={"values": {"talk_key": raw}})
        assert answer.status_code == 422 and "talk_key" in answer.text, (raw, answer.text)
    voice_settings(talk_key="")
    assert app.client.get("/api/voice/config").json()["talk_key"] == ""      # no key at all
    assert settings_db.get_value("voice", "talk_key", "?") == ""


@pytest.mark.parametrize("by", ["boot", "nerva config migrate"])
@pytest.mark.parametrize("stored, after", [("mod+shift+space", CASES["defaults"]["talk_key"]), ("f8", "f8"), ("", "")])
def test_a_store_with_the_first_shipped_key_gets_the_one_the_desktop_app_leaves_free(tmp_path, monkeypatch, stored, after, by):
    from agents.core import settings_db, settings_migrate

    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    settings_db.init_db(force=True)
    with settings_db.get_conn() as conn:
        conn.execute("DELETE FROM settings_migrations WHERE name LIKE 'voice.talk_key%'")
        conn.execute("UPDATE settings SET value=? WHERE category='voice' AND key='talk_key'", (json.dumps(stored),))
    conn.close()
    if by == "boot":
        settings_db.init_db()
    else:
        settings_migrate.apply(settings_migrate.plan())
    assert settings_db.get_value("voice", "talk_key") == after
    settings_db.put_category("voice", {"talk_key": "mod+shift+space"})
    settings_db.init_db()
    assert settings_db.get_value("voice", "talk_key") == "mod+shift+space"       # chosen since: it is kept


@pytest.mark.parametrize("bad", [{"stop_phrases": ["..."]}, {"stop_phrases": ["x" * 61]}, {"stop_phrases": ["a"] * 21},
                                 {"silence_ms": 100}, {"silence_ms": 60_000}, {"cues": "loud"}])
def test_words_and_pauses_that_cannot_work_are_refused(app, bad):  # noqa: F811
    answer = at_the_hub().put("/api/admin/settings/voice", json={"values": bad})
    assert answer.status_code == 422 and next(iter(bad)) in answer.text


def test_a_setting_that_was_broken_by_hand_leaves_the_shipped_one(app, monkeypatch):  # noqa: F811
    from agents.core import settings_db

    broken = {"talk_key": "banana", "stop_phrases": "stop", "silence_ms": "soon", "cues": None}
    read = settings_db.get_value
    monkeypatch.setattr(settings_db, "get_value", lambda category, key, default=None:
                        broken[key] if category == "voice" and key in broken else read(category, key, default))
    assert app.client.get("/api/voice/config").json() == CASES["defaults"]


def test_the_pause_that_ends_a_sentence_is_the_owners_on_the_hubs_microphone_too(host, voice_settings):  # noqa: F811
    def pause_after_speech() -> float:
        host.recordings.clear()
        host.asked[:] = ["Stop."]
        host.room.wakes.append(host.room.now)
        until(lambda: not host.room.wakes)
        host.room.talk(speech(1.0, pitch=210, loudness=0.4, seed=50))
        until(lambda: host.recordings)
        until(lambda: not host.channel.pipeline._exchanges)
        loud = np.nonzero(np.abs(host.recordings[0]) > 0.05)[0]
        return (len(host.recordings[0]) - loud[-1]) / RATE

    assert pause_after_speech() == pytest.approx(1.5, abs=0.2)
    voice_settings(silence_ms=3000)
    assert pause_after_speech() == pytest.approx(3.0, abs=0.2)


# ── a computer that cannot record says why ───────────────────────────────────


@pytest.mark.parametrize("system, distribution, package, device, service, said", [
    ("linux", {"ID": "ubuntu", "ID_LIKE": "debian"}, "none", None, True, "sudo apt install portaudio19-dev python3-dev, then .venv/bin/python -m pip install pyaudio"),
    ("linux", {"ID": "fedora"}, "broken", None, True, "does not load. In Nerva's folder: sudo dnf install portaudio-devel, then .venv/bin/python -m pip install --force-reinstall pyaudio"),
    ("linux", {}, "none", None, True, "with the package manager of your system"),
    ("darwin", {}, "none", None, True, "brew install portaudio, then .venv/bin/python -m pip install pyaudio"),
    ("win32", {}, "none", None, True, r"In Nerva's folder: .venv\Scripts\python -m pip install pyaudio."),
    ("linux", {}, "works", False, False, "No sound service (PulseAudio or PipeWire) runs"),
    ("linux", {}, "works", False, True, "This computer has no microphone that a program can use"),
    ("darwin", {}, "works", False, True, "System Settings, Privacy & Security, Microphone"),
    ("android", {}, "none", None, True, "In Termux"),
])
def test_a_computer_that_cannot_record_says_what_is_missing_and_what_helps_there(
        app, monkeypatch, voice_settings, system, distribution, package, device, service, said):  # noqa: F811
    """``nerva channels test voice`` and the Channels page ask the same route."""
    import sys as real_sys

    from agents.core.channels import local_check
    from agents.core.voice import mic_environment

    def device_info():
        if not device:
            raise OSError("no default input device")

    opened = []
    pyaudio = SimpleNamespace(PyAudio=lambda: SimpleNamespace(get_default_input_device_info=device_info, terminate=lambda: None,
                                                              open=lambda **_: opened.append(1)))
    fake_sys = SimpleNamespace(platform=system, **({"getandroidapilevel": lambda: 34} if system == "android" else {}))
    monkeypatch.setattr(mic_environment, "sys", fake_sys)
    monkeypatch.setattr(mic_environment.platform, "freedesktop_os_release", lambda: distribution)
    monkeypatch.setattr(mic_environment, "_sound_service", lambda: service)
    monkeypatch.setitem(real_sys.modules, "pyaudio", pyaudio if package == "works" else None)
    monkeypatch.setattr(mic_environment.importlib.util, "find_spec", lambda name: object() if package == "broken" else None)
    monkeypatch.setattr(local_check, "HAS_OWW", True)
    monkeypatch.setattr(local_check, "HAS_PYAUDIO", package == "works")
    monkeypatch.setattr(app.orch.channels["voice"], "_running", True)        # switched on, with no microphone
    voice_settings(mic_surfaces=["host", "hud"])
    answer = at_the_hub().post("/api/admin/channels/voice/test", json={})
    assert answer.status_code == 200, answer.text
    detail = answer.json()["test"]["detail"]
    assert said in detail and "may listen for the wake word, but it cannot" in detail and opened == []
