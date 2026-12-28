"""The two optional speech packages work with what ``pip install`` gives, or say why they do not.

``whisper-without-torch``: ``pip install faster-whisper`` alone transcribes on the CPU; a graphics card
that turns out to be unusable is given up for the CPU once; a model that does not load is reported by
the capabilities route, the doctor and the channels instead of "ready".

``kokoro-real-package``: ``kokoro-onnx`` with its two files speaks English offline; without them, or
with a package of a similar name, Kokoro is unavailable for a named reason; Romanian goes to Piper.

The packages are fakes: real files on ``sys.path``, imported by a fresh copy of the product's modules.
"""

from __future__ import annotations

import asyncio
import importlib
import io
import json
import logging
import sys
import threading
import wave
import zipfile
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "agents", ROOT / "scripts"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import doctor  # noqa: E402

from agents.core import settings_db  # noqa: E402
from agents.core.routers import voice as voice_router  # noqa: E402
from agents.core.routers._deps import user_guard  # noqa: E402
from agents.core.voice import local_providers as lp  # noqa: E402

CUBLAS = "Library cublas64_12.dll is not found or cannot be loaded"
PIPER_WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 28
MODEL, VOICES = "kokoro-v1.0.onnx", "voices-v1.0.bin"

WHISPER = '''
from types import SimpleNamespace
loads, heard = [], []
fail_load, fail_listen, pyav_refuses = {}, {}, False

class _Model:
    def __init__(self, size, device="auto", compute_type="default"):
        loads.append((device, compute_type))
        if device in fail_load:
            raise fail_load[device]
        self.device = device

    def transcribe(self, audio, language=None, beam_size=5, vad_filter=False):
        if pyav_refuses and not hasattr(audio, "dtype"):
            raise TypeError("open() got an unexpected keyword argument 'metadata_errors'")
        def segments():                       # like the real one: the work happens in the loop
            heard.append((self.device, audio.read() if hasattr(audio, "read") else audio))
            if self.device in fail_listen:
                raise fail_listen[self.device]
            yield SimpleNamespace(text=" turn on the light", start=0.0, end=1.0)
        return segments(), SimpleNamespace(duration=2.0)

WhisperModel = _Model
'''

KOKORO = '''
import numpy as np
loads, said = [], []
fail_load = fail_create = None
VOICES = ["af_heart", "am_michael", "bf_emma", "bm_george", "ff_siwis"]

class Kokoro:
    def __init__(self, model_path, voices_path):
        loads.append((model_path, voices_path))
        if fail_load:
            raise fail_load

    def get_voices(self):
        return list(VOICES)

    def create(self, text, voice, speed=1.0, lang="en-us"):
        if voice not in VOICES:
            raise ValueError(f"Voice {voice} not found in available voices")
        if fail_create:
            raise fail_create
        said.append((text, voice, lang))
        return np.full(2400, 0.5, dtype=np.float32), 24000
'''


def _package(folder: Path, name: str, body: str) -> None:
    (folder / name).mkdir(parents=True)
    (folder / name / "__init__.py").write_text(body, encoding="utf-8")


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A hub with its own data folder and settings, no speech engine, and a site folder to install into."""
    site = tmp_path / "site"
    site.mkdir()
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    for name in ("XTTS_SERVER_URL", "ELEVENLABS_API_KEY", "FISH_AUDIO_API_KEY", "JARVIS_STT_COMPUTE_TYPE",
                 "JARVIS_STT_BEAM_SIZE", "JARVIS_VOICE_COMMANDS", "JARVIS_VOICE_COMMAND_TIMEOUT_S"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False, raising=False)
    settings_db.init_db(force=True)
    monkeypatch.setitem(sys.modules, "torch", None)             # import torch raises ImportError
    monkeypatch.setitem(sys.modules, "edge_tts", None)
    for name in ("faster_whisper", "kokoro_onnx", "kokoro_tts", "kokoro", "av"):
        monkeypatch.setitem(sys.modules, name, None)            # record it, so that a fake is taken back
        del sys.modules[name]
    ct2 = ModuleType("ctranslate2")
    ct2.get_cuda_device_count = lambda: 1                       # it counts a card whose libraries are missing
    monkeypatch.setitem(sys.modules, "ctranslate2", ct2)
    if hasattr(lp, "_WHISPER_LOAD"):
        monkeypatch.setitem(lp._WHISPER_LOAD, "error", None)
    for providers in {lp, importlib.import_module("core.voice.local_providers")}:
        monkeypatch.setattr(providers, "piper_status",
                            lambda load=True: {"available": False, "via": None, "voices": []})

    def fresh(name: str):
        """The module imported again, as a hub that starts now would."""
        module = sys.modules.get(name) or importlib.import_module(name)
        parent, _, child = name.rpartition(".")
        monkeypatch.setitem(sys.modules, name, module)          # both are put back after the test
        monkeypatch.setattr(sys.modules[parent], child, module, raising=False)
        del sys.modules[name]
        importlib.invalidate_caches()
        return importlib.import_module(name)

    def start():
        """Start the hub's voice modules after an install."""
        if (ROOT / "agents/core/voice/kokoro_local.py").exists():
            fresh("agents.core.voice.kokoro_local")
        mods = SimpleNamespace(**{side + kind: fresh(f"{prefix}core.voice.{kind}")
                                  for side, prefix in (("", "agents."), ("web_", "")) for kind in ("tts", "stt")})
        for module in (mods.tts, mods.web_tts):
            monkeypatch.setattr(module, "TEMP_DIR", tmp_path / "clips")
        monkeypatch.setattr(voice_router, "_caps_cache", None)
        monkeypatch.setattr(voice_router, "_STT_ENGINE", None)
        return mods

    app = FastAPI()
    app.include_router(voice_router.router)
    app.dependency_overrides[user_guard] = lambda: None
    client = TestClient(app)
    kokoro_dir = tmp_path / "home" / "voice" / "kokoro"

    def kokoro_files(model: str = MODEL):
        kokoro_dir.mkdir(parents=True, exist_ok=True)
        (kokoro_dir / model).write_bytes(b"onnx")
        with zipfile.ZipFile(kokoro_dir / VOICES, "w") as archive:
            for name in ("bm_george", "af_heart", "ff_siwis"):
                archive.writestr(f"{name}.npy", b"")

    def doctor_row():
        """The doctor's voice row, read from the real route."""
        opener = lambda request, timeout=None: SimpleNamespace(  # noqa: E731
            read=lambda: client.get(doctor.VOICE_CAPABILITIES_PATH).content)
        return doctor.check_voice(opener, readyz=doctor.Check("readyz", doctor.OK, "ok", ""), env={})

    return SimpleNamespace(
        site=site, start=start, client=client, kokoro_files=kokoro_files, kokoro_dir=kokoro_dir, doctor=doctor_row,
        install=lambda name, body="": _package(site, name, body), clips=tmp_path / "clips", monkeypatch=monkeypatch,
        caps=lambda: client.get("/api/voice/capabilities").json(),
        say=lambda text, **kw: client.post("/tts", json={"text": text, **kw}),
        listen=lambda: client.post("/api/voice/stt?lang=en", content=b"\x1a\x45\xdf\xa3 recording"),
        set=lambda **kw: settings_db.put_category("voice", kw))


def _speaks_piper(host, mods, said: list) -> None:
    async def fake(self, text, voice, lang=None):
        said.append((text, lang))
        path = mods.tts.TEMP_DIR / f"response_piper_{len(said)}.wav"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(PIPER_WAV)
        return str(path)

    for module in (mods.tts, mods.web_tts):
        host.monkeypatch.setattr(module.TTSEngine, "_speak_piper", fake)


# ── whisper-without-torch ─────────────────────────────────────────────────────────────


def test_faster_whisper_alone_transcribes_on_the_cpu_even_when_ctranslate2_counts_a_card(host):
    host.install("faster_whisper", WHISPER)
    host.start()
    assert host.caps()["providers"]["stt"] == "faster-whisper"
    answer = host.listen()
    assert (answer.status_code, answer.json()["text"]) == (200, "turn on the light")
    import faster_whisper

    assert faster_whisper.loads == [("cpu", "int8")]
    assert host.caps()["stt"] is True and host.caps()["stt_error"] is None


def test_a_torch_that_does_not_load_is_no_torch(host):
    host.install("faster_whisper", WHISPER)
    host.install("torch", "raise OSError('[WinError 126] c10.dll')")
    del sys.modules["torch"]
    assert host.start().stt.STTEngine().transcribe(b"x", language="en") == "turn on the light"


def test_a_card_only_compute_type_does_not_stop_the_cpu(host):
    host.install("faster_whisper", WHISPER)
    host.monkeypatch.setenv("JARVIS_STT_COMPUTE_TYPE", "float16")
    stt = host.start().stt
    stt.STTEngine(device="cpu")
    stt.STTEngine(device="cuda")
    import faster_whisper

    assert faster_whisper.loads == [("cpu", "int8"), ("cuda", "float16")]


@pytest.mark.parametrize("when", ["fail_load", "fail_listen"])
def test_a_card_without_its_cuda_library_is_given_up_once_and_the_log_says_so(host, when, caplog):
    host.install("faster_whisper", WHISPER)
    engine_class = host.start().stt.STTEngine
    import faster_whisper

    getattr(faster_whisper, when)["cuda"] = RuntimeError(CUBLAS)
    with caplog.at_level(logging.WARNING):
        engine = engine_class(device="cuda")
        recording = io.BytesIO(b"the whole recording")
        assert engine.transcribe(recording, language="en") == "turn on the light"
        assert engine.transcribe(b"again", language="en") == "turn on the light"
    assert [device for device, _ in faster_whisper.loads] == ["cuda", "cpu"]
    assert faster_whisper.loads[-1] == ("cpu", "int8")
    assert ("cpu", b"the whole recording") in faster_whisper.heard        # read again from its start
    lines = [r.getMessage() for r in caplog.records if "graphics card" in r.getMessage()]
    assert len(lines) == 1 and CUBLAS in lines[0] and "CPU" in lines[0]


def test_two_recordings_that_fail_together_load_one_cpu_model(host):
    host.install("faster_whisper", WHISPER)
    engine = host.start().stt.STTEngine(device="cuda")
    import faster_whisper

    faster_whisper.fail_listen["cuda"] = RuntimeError(CUBLAS)
    gate, heard = threading.Barrier(4), []
    real = engine._heard

    def together(model, audio, language, words):
        if model.device == "cuda":
            gate.wait(5)
        return real(model, audio, language, words)

    engine._heard = together
    threads = [threading.Thread(target=lambda: heard.append(engine.transcribe(b"x", language="en"))) for _ in range(4)]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert heard == ["turn on the light"] * 4
    assert [device for device, _ in faster_whisper.loads] == ["cuda", "cpu"]


@pytest.mark.parametrize("fault", ["CUDA failed with error out of memory", "the file is damaged"])
def test_another_failure_does_not_leave_the_card(host, fault):
    host.install("faster_whisper", WHISPER)
    engine = host.start().stt.STTEngine(device="cuda")
    import faster_whisper

    faster_whisper.fail_listen["cuda"] = RuntimeError(fault)
    assert engine.transcribe(b"x", language="en").startswith("[STT error")
    faster_whisper.fail_listen.clear()
    assert engine.transcribe(b"x", language="en") == "turn on the light"
    assert len(faster_whisper.loads) == 1


def test_a_model_that_does_not_load_is_reported_by_name_after_the_first_attempt(host):
    host.install("faster_whisper", WHISPER)
    host.start()
    import faster_whisper

    faster_whisper.fail_load["cpu"] = ConnectionError("cannot reach C:\\Users\\someone\\.cache")
    assert host.caps()["stt"] is True                        # nobody has tried yet
    for _ in range(2):                                       # the first recording, and one more
        answer = host.listen()
        assert answer.status_code == 503, answer.text
        assert "ConnectionError" in answer.json()["error"] and answer.json()["stt"] is False
    caps = host.caps()
    assert caps["stt"] is False and caps["providers"]["stt"] is None
    assert "ConnectionError" in caps["stt_error"] and "someone" not in json.dumps(caps)
    row = host.doctor()
    assert row.status != doctor.OK and "ConnectionError" in row.detail and "stt none" in row.detail
    assert len(faster_whisper.loads) == 1


def test_a_model_lost_with_the_card_is_reported_too(host):
    host.install("faster_whisper", WHISPER)
    mods = host.start()
    import faster_whisper

    faster_whisper.fail_listen["cuda"] = RuntimeError(CUBLAS)
    host.monkeypatch.setattr(mods.web_stt, "_auto_device", lambda: "cuda")
    assert mods.web_stt.STTEngine().device == "cuda"
    faster_whisper.fail_load["cpu"] = MemoryError()
    answer = host.listen()
    assert answer.status_code == 503 and "MemoryError" in answer.json()["error"]
    assert "MemoryError" in host.caps()["stt_error"]


def test_the_hubs_own_microphone_reports_its_failure_and_the_browser_may_still_try(host):
    host.install("faster_whisper", WHISPER)
    host.start()
    import faster_whisper

    from agents.core.voice import pipeline

    host.monkeypatch.setattr(pipeline, "STTEngine", sys.modules["agents.core.voice.stt"].STTEngine)
    faster_whisper.fail_load["cpu"] = ConnectionError("offline")
    pipeline.VoicePipeline()
    assert "ConnectionError" in host.caps()["stt_error"]
    faster_whisper.fail_load.clear()
    assert host.listen().json()["text"] == "turn on the light"
    assert host.caps()["stt"] is True and host.caps()["stt_error"] is None


def test_a_voice_note_hears_that_the_model_did_not_load_not_that_nothing_is_installed(host):
    from agents.core.channels.inbound_voice import REASON_NOT_LOADED, InboundVoiceReader, note

    host.install("faster_whisper", WHISPER)
    host.start()
    import faster_whisper

    faster_whisper.fail_load["cpu"] = ConnectionError("offline")
    reader = InboundVoiceReader()
    assert reader.refusal() is None
    first = asyncio.run(reader(b"OggS recording", language="en"))
    assert first.reason == REASON_NOT_LOADED and "could not load" in note(first)
    assert reader.refusal().reason == REASON_NOT_LOADED          # the next one is not even downloaded


def test_a_package_that_does_not_import_is_not_called_missing(host):
    host.install("faster_whisper", "raise OSError('ctranslate2.dll')")
    host.start()
    answer = host.listen()
    assert answer.status_code == 503 and "does not import (OSError)" in answer.json()["error"]
    assert "OSError" in host.caps()["stt_error"] and "OSError" in host.doctor().detail


def test_nothing_installed_still_says_what_to_install(host):
    host.start()
    answer = host.listen()
    assert answer.status_code == 503 and "pip install faster-whisper" in answer.json()["error"]
    assert host.caps()["stt_error"] is None and host.doctor().status == doctor.OK


AV = '''
import numpy as np
from types import SimpleNamespace
opened = []
class InvalidDataError(ValueError): pass
error = SimpleNamespace(InvalidDataError=InvalidDataError)
class AudioResampler:
    def __init__(self, format, layout, rate): assert (format, layout, rate) == ("flt", "mono", 16000)
    def resample(self, frame): return [] if frame is None else [frame]
class _Container:
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def decode(self, audio):
        return iter([SimpleNamespace(to_ndarray=lambda: np.ones((1, 4), dtype=np.float32)) for _ in range(2)])
def open(file, mode="r", options=None):
    opened.append((file.read(), options))
    return _Container()
'''


@pytest.mark.parametrize("give", [bytes, io.BytesIO, str])
def test_the_newest_pyav_which_faster_whisper_cannot_use_is_worked_around(host, give, tmp_path):
    """Reproduced on 2026-12-24 with faster-whisper 1.2.1 and PyAV 19.1.0, what pip installs together."""
    host.install("faster_whisper", WHISPER)
    host.install("av", AV)
    engine = host.start().stt.STTEngine()
    import av
    import faster_whisper

    faster_whisper.pyav_refuses = True
    (tmp_path / "note.webm").write_bytes(b"recording")
    audio = str(tmp_path / "note.webm") if give is str else give(b"recording")
    assert engine.transcribe(audio, language="en") == "turn on the light"
    assert faster_whisper.heard[0][1].tolist() == [1.0] * 8
    [(read, options)] = av.opened
    assert read == b"recording" and options == {"protocol_whitelist": "none"}


# ── kokoro-real-package ───────────────────────────────────────────────────────────────


def _wav(data: bytes) -> tuple[int, int, int, bytes]:
    with wave.open(io.BytesIO(data)) as wav:
        return wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.readframes(wav.getnframes())


@pytest.mark.parametrize("model", [MODEL, "kokoro-v1.0.int8.onnx"])
def test_kokoro_onnx_with_its_files_speaks_an_english_reply_as_a_playable_wav(host, model):
    host.install("kokoro_onnx", KOKORO)
    host.kokoro_files(model)
    host.start()
    caps = host.caps()
    assert caps["providers"]["kokoro"] is True and caps["tts"] is True and caps["tts_local"] is True
    assert caps["voices"] == ["auto", "kokoro:af_heart", "kokoro:bm_george"]        # English ones only
    answer = host.say("Your meeting starts at three.", lang="en")
    assert answer.status_code == 200 and answer.headers["content-type"] == "audio/wav"
    channels, width, rate, frames = _wav(answer.content)
    assert (channels, width, rate, len(frames)) == (1, 2, 24000, 4800)
    assert abs(int.from_bytes(frames[:2], "little", signed=True) - 16383) <= 1
    import kokoro_onnx

    assert kokoro_onnx.loads == [(str(host.kokoro_dir / model), str(host.kokoro_dir / VOICES))]
    assert kokoro_onnx.said == [("Your meeting starts at three.", "bm_george", "en-gb")]
    assert "kokoro" in host.doctor().detail and list(host.clips.iterdir()) == []


def test_missing_model_files_leave_kokoro_unavailable_and_name_them(host):
    host.install("kokoro_onnx", KOKORO)
    host.start()
    for present in (None, MODEL):
        if present:
            host.kokoro_files()
            (host.kokoro_dir / VOICES).unlink()
        caps = host.caps()
        state = caps["providers"]["kokoro_status"]
        assert caps["providers"]["kokoro"] is False and caps["tts"] is False and caps["tts_local"] is False
        assert state["reason"] == "model_files_missing" and MODEL in state["message"] and VOICES in state["message"]
        assert host.say("Hello there.", lang="en").status_code == 503
        assert "kokoro not usable" in host.doctor().detail and VOICES in host.doctor().detail
    host.kokoro_files()                                     # no restart needed for the files
    assert host.say("Hello there.", lang="en").status_code == 200


@pytest.mark.parametrize("name,body", [("kokoro_tts", "def convert_text_to_audio(*a): pass"), ("kokoro", "")])
def test_a_package_with_a_similar_name_does_not_make_kokoro_ready(host, name, body):
    from agents.core.channels.spoken_reply import SpokenReply
    from agents.core.voice import speak_tool

    host.install(name, body)
    host.kokoro_files()
    mods = host.start()
    assert mods.tts.HAS_KOKORO is False
    state = host.caps()["providers"]["kokoro_status"]
    assert state["available"] is False and state["reason"] == "wrong_package"
    assert "pip install kokoro-onnx" in state["message"] and "pip install kokoro-onnx" in host.doctor().detail
    assert host.say("Hello there.", lang="en").status_code == 503
    assert SpokenReply().is_available is False and speak_tool.tts_installed() is False


@pytest.mark.parametrize("asked,spoken", [
    ("en-GB-RyanNeural", ("bm_george", "en-gb")), ("en-US-GuyNeural", ("am_michael", "en-us")),
    ("no-such-voice", ("bm_george", "en-gb")), ("kokoro", ("bm_george", "en-gb")),
    ("kokoro:bf_emma", ("bf_emma", "en-gb")), ("af_heart", ("af_heart", "en-us")),
    ("kokoro:gone", ("bm_george", "en-gb"))])
def test_a_voice_kokoro_does_not_have_falls_back_to_one_it_has(host, asked, spoken):
    host.install("kokoro_onnx", KOKORO)
    host.kokoro_files()
    host.start()
    assert host.say("Hello there.", lang="en", voice=asked).status_code == 200
    import kokoro_onnx

    assert kokoro_onnx.said[-1][1:] == spoken


def test_the_owners_kokoro_voice_speaks_before_the_cloud_one(host):
    from agents.core.channels.spoken_reply import SpokenReply

    host.install("kokoro_onnx", KOKORO)
    host.install("edge_tts", "class Communicate:\n    def __init__(self, *a): raise AssertionError('cloud')\n")
    del sys.modules["edge_tts"]
    host.kokoro_files()
    host.set(tts_voice="kokoro:af_heart")
    mods = host.start()
    assert mods.tts.HAS_EDGE is True
    assert host.say("Hello there.", lang="en").status_code == 200
    import kokoro_onnx

    assert kokoro_onnx.said[-1][1] == "af_heart"
    assert SpokenReply().backend_label() == "kokoro (local, English only)"


ROMANIAN = [("Salut!", "ro"), ("Bună ziua, întâlnirea începe la trei.", "ro"),
            ("Buna ziua, intalnirea este maine la trei.", "en"), ("Întâlnirea cu banca este la ora trei.", "")]


@pytest.mark.parametrize("text,lang", ROMANIAN)
@pytest.mark.parametrize("local_only", [False, True])
def test_romanian_goes_to_piper(host, text, lang, local_only):
    host.install("kokoro_onnx", KOKORO)
    host.kokoro_files()
    host.set(local_only=local_only)
    mods, said = host.start(), []
    _speaks_piper(host, mods, said)
    answer = host.say(text, lang=lang)
    assert answer.status_code == 200 and answer.content == PIPER_WAV and len(said) == 1
    import kokoro_onnx

    assert kokoro_onnx.said == []


def test_an_owner_who_chose_kokoro_hears_romanian_from_piper_before_the_cloud(host):
    host.install("kokoro_onnx", KOKORO)
    host.install("edge_tts", "class Communicate:\n    def __init__(self, *a): raise AssertionError('cloud')\n")
    del sys.modules["edge_tts"]
    host.kokoro_files()
    host.set(tts_voice="kokoro:bm_george")
    mods, said = host.start(), []
    _speaks_piper(host, mods, said)
    assert host.say("Bună ziua, masa este gata.", lang="ro").content == PIPER_WAV and len(said) == 1


@pytest.mark.parametrize("text,lang", ROMANIAN)
def test_romanian_without_piper_is_refused_with_a_clear_message(host, text, lang):
    from agents.core.channels.spoken_reply import REASON_LANGUAGE, SpokenReply

    host.install("kokoro_onnx", KOKORO)
    host.kokoro_files()
    host.set(sentence_streaming=True)
    host.start()
    answer = host.say(text, lang=lang)
    assert answer.status_code == 503 and answer.json()["reason"] == "language_not_supported"
    assert "Kokoro speaks English only" in answer.json()["error"] and "piper-tts" in answer.json()["error"]
    head = json.loads(host.client.post("/tts/stream", json={"text": text, "lang": lang}).content.split(b"\n")[0])
    assert head["bytes"] == 0 and "English only" in head["error"]
    assert asyncio.run(SpokenReply()(text, lang=lang)).reason == REASON_LANGUAGE
    import kokoro_onnx

    assert kokoro_onnx.said == []


def test_the_owner_is_not_asked_to_approve_a_sentence_that_cannot_be_said(host):
    from agents.core.tool_rpc import ToolRPCValidationError
    from agents.core.voice import speak_tool

    host.install("kokoro_onnx", KOKORO)
    host.kokoro_files()
    host.start()
    host.monkeypatch.setenv("JARVIS_MEDIA_DIRECTOR", "1")
    tool = speak_tool.SpeakTool(director=lambda: SimpleNamespace(), approved_task=lambda: None, authorizer=None)
    host.monkeypatch.setattr(tool, "_presentable", lambda director: None)
    with pytest.raises(ToolRPCValidationError, match="tts_language_not_supported"):
        tool.preflight({"text": "Bună ziua, masa este gata.", "target": "kitchen", "lang": "ro"})


@pytest.mark.parametrize("text", ["The meeting with Ștefan is at five.", "Good morning, today is the day."])
def test_an_english_reply_is_spoken_even_when_the_page_is_romanian(host, text):
    host.install("kokoro_onnx", KOKORO)
    host.kokoro_files()
    host.start()
    assert host.say(text, lang="ro").headers["content-type"] == "audio/wav"


def test_short_everyday_replies_are_told_apart_when_the_page_names_the_other_language(host):
    """The page starts as English and speaks sentence by sentence, so short Romanian ones arrive as "en"."""
    host.install("kokoro_onnx", KOKORO)
    host.kokoro_files()
    host.start()
    for text in ("Am deschis lumina.", "Da, am notat.", "Gata, am oprit muzica.", "Ai doua intalniri programate.",
                 "Trimit emailul imediat.", "Afara ploua, ia o umbrela.", "Temperatura e de 20 de grade.",
                 "Rezumatul zilei e gata.", "Doresti sa continui?", "Am trimis un e-mail.", "Nicio problema.",
                 "I-am spus lui Andrei."):
        assert host.say(text, lang="en").status_code == 503, text
    for text in ("Am I late?", "I am done.", "Alarm set for 8 am.", "It is eight o'clock.", "E-mail sent.",
                 "AI model loaded.", "UN report published.", "LA traffic looks heavy.", "Da Vinci's notebook.",
                 "Lights off.", "Seven o'clock."):
        assert host.say(text, lang="en").status_code == 200, text


def test_replies_that_wait_for_kokoro_do_not_hold_up_the_rest_of_the_hub(host):
    from concurrent.futures import ThreadPoolExecutor

    host.install("kokoro_onnx", KOKORO)
    host.kokoro_files()
    mods = host.start()
    import kokoro_onnx

    release, real = threading.Event(), kokoro_onnx.Kokoro.create

    def slow(self, *args, **kwargs):
        release.wait(20)
        return real(self, *args, **kwargs)

    kokoro_onnx.Kokoro.create = slow

    async def ask():
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(6))      # a two-core machine's
        replies = [asyncio.ensure_future(mods.tts.TTSEngine().speak("Hello there.", lang="en")) for _ in range(12)]
        try:
            await asyncio.sleep(0.3)
            await asyncio.wait_for(asyncio.to_thread(lambda: None), 3)              # any other route's work
        finally:
            release.set()
        return await asyncio.gather(*replies)

    said = asyncio.run(ask())
    assert 1 <= sum(path is not None for path in said) < 12                         # the rest go to the next engine
    assert host.say("Hello there.", lang="en").status_code == 200


@pytest.mark.parametrize("voice", [None, "kokoro:bm_george"])
def test_a_failed_kokoro_reply_falls_through_to_piper(host, voice):
    from agents.core.channels.spoken_reply import SpokenReply

    host.install("kokoro_onnx", KOKORO)
    host.kokoro_files()
    mods, said = host.start(), []
    _speaks_piper(host, mods, said)
    import kokoro_onnx

    kokoro_onnx.fail_create = RuntimeError("no phonemes")
    answer = host.say("Hello there.", lang="en", voice=voice)
    assert answer.content == PIPER_WAV and said == [("Hello there.", "en")]
    note = asyncio.run(SpokenReply()("Hello there.", lang="en"))
    assert note.ok and note.backend == "piper (local)"           # the engine that spoke, not the first in line


def test_an_edge_voice_that_fails_offline_leaves_the_reply_to_kokoro(host):
    host.install("kokoro_onnx", KOKORO)
    host.install("edge_tts", "class Communicate:\n    def __init__(self, *a): raise OSError('offline')\n")
    del sys.modules["edge_tts"]
    host.kokoro_files()
    host.start()
    assert host.say("Hello there.", lang="en").headers["content-type"] == "audio/wav"


def test_a_model_that_does_not_load_makes_kokoro_unavailable_until_its_files_change(host):
    host.install("kokoro_onnx", KOKORO)
    host.kokoro_files()
    host.start()
    import kokoro_onnx

    kokoro_onnx.fail_load = RuntimeError("bad protobuf in /home/someone")
    assert host.say("Hello there.", lang="en").status_code == 500
    caps = host.caps()
    assert caps["providers"]["kokoro_status"]["reason"] == "load_failed" and caps["tts"] is False
    assert "RuntimeError" in caps["providers"]["kokoro_status"]["message"] and "someone" not in json.dumps(caps)
    assert "RuntimeError" in host.doctor().detail
    assert host.say("Hello there.", lang="en").status_code == 503 and len(kokoro_onnx.loads) == 1
    kokoro_onnx.fail_load = None
    (host.kokoro_dir / MODEL).write_bytes(b"a whole model this time")
    assert host.say("Hello there.", lang="en").status_code == 200


def test_a_reply_that_takes_too_long_stops_and_frees_kokoro(host):
    host.install("kokoro_onnx", KOKORO)
    host.kokoro_files()
    mods = host.start()
    import kokoro_onnx

    from agents.core.voice import kokoro_local

    entered, release, real = threading.Event(), threading.Event(), kokoro_onnx.Kokoro.create

    def slow(self, *args, **kwargs):
        entered.set()
        release.wait(5)
        return real(self, *args, **kwargs)

    kokoro_onnx.Kokoro.create = slow
    host.monkeypatch.setattr(kokoro_local, "timeout_for", lambda default: 0.2)
    long = " ".join(f"This is sentence number {n} of the reply." for n in range(40))

    async def ask():
        said = await mods.tts.TTSEngine().speak(long, lang="en")
        release.set()                                        # the piece in hand ends, the rest is dropped
        return said

    assert asyncio.run(ask()) is None and entered.is_set()
    kokoro_onnx.Kokoro.create = real
    host.monkeypatch.setattr(kokoro_local, "timeout_for", lambda default: 5)
    assert len(kokoro_onnx.said) == 1
    assert host.say("Hello there.", lang="en").status_code == 200


def test_the_reply_is_not_quoted_in_the_log_when_kokoro_fails(host, caplog):
    host.install("kokoro_onnx", KOKORO)
    host.kokoro_files()
    host.start()
    import kokoro_onnx

    kokoro_onnx.fail_create = ValueError("Nothing to synthesize, 'my private words' produced no phonemes")
    with caplog.at_level(logging.DEBUG):
        host.say("Hello there.", lang="en")
    assert "Kokoro TTS error" in caplog.text and "my private words" not in caplog.text


def test_both_requirement_files_name_the_same_optional_package_and_no_lock_does():
    for name in ("requirements.txt", "requirements-beta.txt"):
        lines = [line for line in (ROOT / name).read_text(encoding="utf-8").splitlines() if "kokoro" in line.lower()]
        assert lines and all(line.startswith("#") and "kokoro-onnx" in line for line in lines), name
    for lock in ROOT.glob("requirements*.lock"):
        assert "kokoro" not in lock.read_text(encoding="utf-8").lower(), lock.name
