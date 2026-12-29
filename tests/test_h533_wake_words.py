"""H533: Nerva comes with a wake word model that works, and the words the owner types are the ones that wake it."""
from __future__ import annotations

import ast
import hashlib
import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from agents.core.voice import micro_wake, wake_ears, wake_setup
from tests.support.host_sound import speech
from tests.support.wake_hub import CLIPS, OWNER, USER, app, clip, host, small_model, until  # noqa: F401

QUIET = np.zeros(8000)


def pcm(sound) -> bytes:
    return (np.clip(sound, -1, 1) * 32768).clip(-32768, 32767).astype(np.int16).tobytes()


# ── the model that comes with Nerva ──────────────────────────────────────────────


def test_the_bundled_model_is_the_published_one_and_answers_like_tensorflow_lite():
    say, data, cutoff, window = wake_setup.bundled()
    assert say == "Hey Jarvis" and hashlib.sha256(data).hexdigest() == wake_setup.manifest()["bundled"]["sha256"]
    reference = json.loads((CLIPS / "reference.json").read_text(encoding="utf-8"))["answers"]
    for name, wanted in reference.items():
        sound = np.frombuffer(pcm(np.concatenate([QUIET, clip(name), np.zeros(4800)])), dtype=np.int16)
        model = micro_wake.MicroModel(data)
        answers = [round(sure * 256) for spectrum in micro_wake.Spectra().feed(sound)
                   if (sure := model.feed(spectrum)) is not None]
        assert len(answers) == len(wanted)
        # A spectrum is computed in floating point here and in fixed point there: two steps of 256 are allowed.
        assert max(abs(a - b) for a, b in zip(answers, wanted, strict=True)) <= 2, name
        ear = micro_wake.MicroEar({say: (data, cutoff, window)})
        times = sum(bool(ear.feed(sound[at:at + 1280])) for at in range(0, len(sound), 1280))
        assert times == (1 if name == "hey_jarvis" else 0)


def test_a_changed_or_foreign_model_file_is_refused_and_never_run(tmp_path, monkeypatch):
    data = wake_setup.bundled()[1]
    copy = tmp_path / "wake_models"
    shutil.copytree(wake_setup.HERE, copy)
    (copy / "hey_jarvis.tflite").write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    monkeypatch.setattr(wake_setup, "HERE", copy)
    with pytest.raises(wake_setup.SetupRefused, match="not the file it was tested with"):
        wake_setup.bundled()
    assert wake_ears.plan(["jarvis"])[0].ear is None
    generator = np.random.default_rng(3)
    damaged = [b"", b"MZ", data[:3000], data[:-2000]]
    for _ in range(40):
        piece = bytearray(data)
        for at in generator.integers(0, len(piece), 60):
            piece[at] = int(generator.integers(0, 256))
        damaged.append(bytes(piece))
    for file in damaged:                         # it runs or it is refused; it never raises anything else
        try:
            micro_wake.MicroModel(file)
        except micro_wake.ModelError:
            continue


def test_the_desktop_build_carries_the_model_and_its_licence():
    """PyInstaller packs only the data files its recipe names."""
    recipe = ast.parse((Path(__file__).resolve().parents[1] / "packaging/nerva.spec").read_text(encoding="utf-8"))
    datas = next(node.value for node in recipe.body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == "datas" for target in node.targets))
    packed = [ast.unparse(row) for row in datas.elts]
    folder = "os.path.join('agents', 'core', 'voice', 'wake_models')"
    assert f"(os.path.join(ROOT, {folder.removeprefix('os.path.join(')}, {folder})" in packed
    assert any("micro-wake-word-models-Apache-2.0.txt" in row for row in packed)
    assert {path.name for path in wake_setup.HERE.iterdir()} == {"NOTICE", "hey_jarvis.tflite", "models.json"}


# ── at the hub's own microphone ──────────────────────────────────────────────────


def test_hey_jarvis_starts_a_turn_out_of_the_box(host):  # noqa: F811
    host.asked.append("what time is it")
    host.start()
    until(lambda: host.channel.health.state == "healthy")
    host.room.talk(clip("dinner"))
    until(lambda: host.room.now > host.room.people[-1][0] + 4)
    assert host.prompts() == [] and host.asked                           # talk in the room wakes nobody
    host.room.talk(clip("hey_jarvis"))
    until(lambda: host.channel.pipeline._exchanges)
    host.room.talk(speech(1.5, pitch=210, loudness=0.4, seed=50))
    until(lambda: host.spoken)
    assert "what time is it" in host.prompts()[-1] and host.spoken == ["It is noon."]


@pytest.fixture
def any_word(host, monkeypatch):  # noqa: F811
    """The model for any word, copied by hand into its folder."""
    listed, files = small_model()
    monkeypatch.setattr(wake_setup, "manifest", lambda: listed)
    folder = wake_setup.folder() / listed["setup"][0]["folder"]
    folder.mkdir(parents=True)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    yield folder
    shutil.rmtree(folder.parent)


def say(host, small: str, big: str = "", seconds: float = 1.6) -> None:  # noqa: F811
    """A person says one sentence: what the small model makes of its beginning, and the big one of all of it."""
    host.small.answers.append(small)
    if big:
        host.asked.append(big)
    wanted = len(host.small.heard) + len(host.small.answers)
    host.room.talk(speech(seconds, pitch=190, loudness=0.4, seed=7))
    until(lambda: len(host.small.heard) >= wanted)
    until(lambda: host.room.now > host.room.people[-1][0] + seconds + 2.5)
    until(lambda: not host.channel.pipeline._exchanges)


def test_the_configured_word_starts_a_turn_and_another_does_not(host, any_word):  # noqa: F811
    host.settings(words=["nerva"])
    host.start()
    until(lambda: host.channel.health.state == "healthy")
    for other in ("Minerva is a goddess.", "Jarvis, what time is it?", "Never mind.", "I like Nerva.", ""):
        say(host, other)
    host.small.answers.append("Hey Jarvis!")
    host.room.talk(clip("hey_jarvis"))                                   # not one of the owner's words any more
    until(lambda: len(host.small.heard) == 6 and host.room.now > host.room.people[-1][0] + 3)
    assert host.prompts() == [] and host.spoken == []

    say(host, "Hey Nerva, what time", "Hey Nerva, what time is it?")     # said in one breath
    until(lambda: host.spoken)
    assert "what time is it?" in host.prompts()[-1] and "Nerva, what" not in host.prompts()[-1]
    # The sound stays in the hub: the small model was loaded from its folder and may not ask the network for it.
    where, options = host.small.options[0]
    assert where == str(any_word) and options["local_files_only"] is True and options["device"] == "cpu"

    until(lambda: not host.channel.pipeline._exchanges)
    host.settings(words=["atlas"])                                       # saved while it listens
    until(lambda: host.channel.pipeline.detector._ears.rows[0].word == "atlas")
    turns = len(host.prompts())
    say(host, "Nerva, what time is it?")
    assert len(host.prompts()) == turns
    say(host, "Atlas, open the", "Atlas, open the door.")
    until(lambda: len(host.prompts()) > turns)
    assert "open the door." in host.prompts()[-1] and host.room.opened == 1


def test_the_word_alone_is_followed_by_the_tone_and_the_question(host, any_word):  # noqa: F811
    host.start()
    until(lambda: host.channel.health.state == "healthy")
    host.small.answers.append("Nerva.")
    host.asked.append("turn on the lights")
    host.room.talk(speech(0.6, pitch=190, loudness=0.4, seed=7))
    until(lambda: host.channel.pipeline._exchanges)
    until(lambda: host.room.tones)
    host.room.talk(speech(1.2, pitch=190, loudness=0.4, seed=8))
    until(lambda: host.spoken)
    assert "turn on the lights" in host.prompts()[-1]


def test_a_sentence_in_the_owners_language_is_heard_too(host, any_word):  # noqa: F811
    from agents.core import settings_db

    settings_db.put_category("voice", {"stt_language": "ro"})
    host.start()
    until(lambda: host.channel.health.state == "healthy")
    host.small.answers.append("nervous stingy luminous")               # what the first try, in English, makes of it
    say(host, "Nerva, stinge", "Nerva, stinge lumina.")
    until(lambda: host.spoken)
    assert "stinge lumina." in host.prompts()[-1] and [o["language"] for o in host.small.asked] == ["en", "ro"]


def test_an_agents_name_as_wake_word_calls_that_agent(host, any_word, monkeypatch):  # noqa: F811
    received = []

    async def receive(text, **_):
        received.append(text)

    monkeypatch.setattr(host.channel, "receive", receive)
    host.settings(words=["friday", "nerva"])
    host.start()
    until(lambda: host.channel.health.state == "healthy")
    say(host, "Friday, read", "Friday, read my mail.")
    say(host, "Nerva, read", "Nerva, read my mail.")
    until(lambda: len(received) == 2)
    assert received == ["Friday, read my mail.", "read my mail."]
    assert host.orch.router._check_wake_word(["friday"]) == "friday"


def test_a_word_no_model_knows_is_not_listened_for_and_the_microphone_stays_closed(host):  # noqa: F811
    host.settings(words=["computer"])
    host.start()
    assert host.channel.health.state == "stopped" and host.channel.health.error == "no_wake_word"
    assert host.room.opened == 0
    assert host.client.get("/api/voice/mic", headers=USER).json()["devices"] == []
    host.settings(words=["computer", "Jarvis"])
    until(lambda: host.channel.health.state == "healthy")
    assert host.room.opened == 1


def test_the_owners_own_model_is_used_and_a_broken_one_is_named(host):  # noqa: F811
    folder = wake_setup.folder()
    folder.mkdir(parents=True, exist_ok=True)
    described = {"wake_word": "Computer", "micro": {"probability_cutoff": 0.9, "sliding_window_size": 5}}
    try:
        (folder / "computer.json").write_text(json.dumps(described), encoding="utf-8")
        (folder / "computer.tflite").write_bytes(b"not a model")
        assert wake_ears.plan(["computer"])[0].view()["reason"] == "broken"
        (folder / "computer.tflite").write_bytes(wake_setup.bundled()[1] + b"\0")
        ears = wake_ears.Ears(["computer"])
        assert (ears.rows[0].ear, ears.rows[0].say) == ("own", "Computer")
        sound = np.frombuffer(pcm(np.concatenate([QUIET, clip("hey_jarvis"), QUIET])), dtype=np.int16)
        assert [found.word for at in range(0, len(sound), 1280) if (found := ears.feed(sound[at:at + 1280]))] == ["computer"]
        for bad in ({"model": "../../settings.db"}, {"micro": None}, {"wake_word": "!!"}):
            (folder / "computer.json").write_text(json.dumps({**described, **bad}), encoding="utf-8")
            assert wake_ears.plan(["computer"])[0].ear is None
    finally:
        shutil.rmtree(folder)


@pytest.mark.parametrize(("text", "found"), [
    ("Nerva", ("nerva", "")), ("Nerva.", ("nerva", "")), ("Hey, Nerva! What time is it?", ("nerva", "What time is it?")),
("ok nervă, stop", ("nerva", "stop")), ("Salut Nerva", ("nerva", "")),
    ("Good night house, lights off.", ("good night house", "lights off.")), ("Good night.", None), ("Minerva", None),
    ("Nervana", None), ("I said Nerva", None), ("hey", None), ("", None), ("hey hey Nerva", None),
])
def test_only_a_sentence_that_begins_with_the_word_is_for_nerva(text, found):
    assert wake_ears.begins_with(text, ["nerva", "good night house"]) == found


# ── at a page's microphone ───────────────────────────────────────────────────────


def test_a_page_has_its_wake_word_heard_by_the_hub(host, any_word):  # noqa: F811
    post = host.client.post
    feed = "/api/voice/wake/feed?client=tab1"

    def send(sound) -> list[dict]:
        data = pcm(sound)
        answers = [post(feed, content=data[at:at + 8192], headers=USER) for at in range(0, len(data), 8192)]
        assert {answer.status_code for answer in answers} == {200}
        return [answer.json() for answer in answers]

    assert post(feed, content=b"\0\0" * 160, headers=USER).status_code == 409       # no lease: nobody would see it listen
    assert post(feed, content=b"\0\0" * 160, headers={"X-User-Token": "wrong"}).status_code == 401
    lease = {"surface": "hud", "client": "tab1"}
    assert post("/api/voice/mic/arm", json=lease, headers=USER).status_code == 200
    assert post(feed, content=b"\0" * 70_000, headers=USER).status_code == 413
    assert post(feed, content=b"\0\0\0", headers=USER).status_code == 422

    from agents.core.routers import voice as routes

    async def transcribe_async(wav, language):
        assert wav[:4] == b"RIFF" and language == "en"
        return host.asked.pop(0)

    engine = routes._STT_ENGINE
    routes._STT_ENGINE = type("Engine", (), {"transcribe_async": staticmethod(transcribe_async)})()
    try:
        assert {str(row) for row in send(clip("dinner"))} == {"{'heard': None}"}
        host.asked.append("what time is it?")
        answers = send(np.concatenate([QUIET, clip("hey_jarvis"), QUIET / 2, speech(1.0, loudness=0.4), np.zeros(24_000)]))
        said = [row for row in answers if "said" in row]
        assert said == [{"heard": "jarvis", "said": "what time is it?"}]
        answers = send(np.concatenate([QUIET, clip("hey_jarvis"), np.zeros(32_000)]))
        assert [row for row in answers if "said" in row] == [{"heard": "jarvis", "said": ""}]
    finally:
        routes._STT_ENGINE = engine
    assert post("/api/voice/mic/stop", json={"surface": "hud:tab1"}, headers=OWNER).json()["stopped"] is True
    assert post(feed, content=b"\0\0" * 160, headers=USER).status_code == 409
