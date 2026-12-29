"""H109 — a voice note is heard and answered with a voice note, each with its length, and with words when it cannot be.

The hub boots as it ships; Telegram's side of the wire, the model and the two speech engines are stand-ins.
"""
from __future__ import annotations

import io
import random
import struct
import wave

import pytest

from agents.core import settings_db
from agents.core.channels import audio_container
from agents.core.channels.inbound_voice import CUT_LINE, MAX_TRANSCRIPT_CHARS, InboundVoiceReader
from agents.core.channels.spoken_reply import SpokenReply
from tests.telegram_hub import booted, methods, ogg_opus, words


def wav(seconds: float, rate: int = 8000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(rate)
        clip.writeframes(b"\0\0" * int(seconds * rate))
    return out.getvalue()


class Speech:
    """The two local engines: what they were given, and what they answer."""

    def __init__(self, folder):
        self.folder, self.heard, self.said, self.clip = folder, "what time is it", [], ogg_opus(3)
        self.listened = []

    async def listen(self, audio, language):
        self.listened.append(audio)
        return self.heard

    async def speak(self, text, lang):
        self.said.append(text)
        if self.clip is None:
            return None
        path = self.folder / "clip.bin"
        path.write_bytes(self.clip)
        return str(path)


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    root = tmp_path_factory.mktemp("h109")
    with booted(root) as api:
        api.send({"text": "/voice voice"}, lambda c: "sendMessage" in methods(c))    # voice for voice, by the owner
        yield api
        api.send({"text": "/voice off"}, lambda c: "sendMessage" in methods(c))


@pytest.fixture
def speech(hub, tmp_path):
    engines = Speech(tmp_path)
    hub.adapter._voice_reader = InboundVoiceReader(transcribe=engines.listen, available=True)
    hub.adapter._speaker = SpokenReply(synthesize=engines.speak, available=True, backend="stand-in")
    hub.model.reply = "It is ten past four."
    yield engines
    hub.answers.clear()


def note(hub, data, done, *, says=None):
    hub.files["note.ogg"] = data
    voice = {"file_id": "note.ogg", "file_size": len(data), "mime_type": "audio/ogg"}
    if says is not None:
        voice["duration"] = says
    return hub.send({"voice": voice}, done)


def upload(calls, method):
    return next((fields, files) for name, fields, files in calls if name == method)


def test_a_voice_note_is_heard_and_answered_with_a_timed_voice_note(hub, speech, monkeypatch):
    monkeypatch.setattr("agents.core.channels.telegram.TelegramChannel._echo_transcripts", staticmethod(lambda: True))
    asked = ogg_opus(4)
    calls = note(hub, asked, lambda c: "sendVoice" in methods(c), says=4)

    assert speech.listened == [asked], "the engine got the bytes Telegram handed over"
    assert "what time is it" in hub.model.calls[-1]["prompt"]
    assert methods(calls)[:2] == ["getFile", "download"] and methods(calls)[-1] == "sendVoice"
    assert "I heard (0:04): “what time is it”" in words(calls)
    assert "It is ten past four." in words(calls), "the words are always there too"
    fields, files = upload(calls, "sendVoice")
    assert (fields["duration"], files["voice"][1:]) == ("3", (speech.clip, "audio/ogg"))


def test_a_typed_question_is_answered_in_words_only(hub, speech):
    hub.send({"text": "and in words?"}, lambda c: "ten past four" in words(c))
    hub.send({"text": "again"}, lambda c: "ten past four" in words(c))      # the turn before is over
    assert speech.said == []


@pytest.mark.parametrize("clip, refused, tried, length", [
    (wav(3), [], ["sendAudio"], "3"),                                                 # nothing to convert it with
    (ogg_opus(3), ["sendVoice"], ["sendVoice", "sendAudio"], "3"),                    # the person takes no voice notes
    (ogg_opus(3), ["sendVoice", "sendAudio"], ["sendVoice", "sendAudio", "sendDocument"], None),
    (b"ID3\x04\0\0\0\0\0\0 a clip that does not say", [], ["sendVoice"], None),
], ids=["no-ffmpeg", "voice-refused", "audio-refused", "unknown-length"])
def test_a_reply_that_cannot_be_a_voice_note_goes_as_the_next_best_thing(hub, speech, monkeypatch, clip, refused, tried, length):
    monkeypatch.setattr(audio_container, "ffmpeg_path", lambda: None)
    speech.clip = clip
    hub.answers.update({method: [(400, {"description": "Bad Request: VOICE_MESSAGES_FORBIDDEN"})] for method in refused})
    calls = note(hub, ogg_opus(4), lambda c: tried[-1] in methods(c), says=4)
    assert [m for m in methods(calls) if m in ("sendVoice", "sendAudio", "sendDocument")] == tried
    fields, files = upload(calls, tried[-1])
    assert fields.get("duration") == length and next(iter(files.values()))[1] == clip
    assert ("no ffmpeg" in fields.get("caption", "")) == (clip[:4] == b"RIFF")
    assert "ten past four" in words(calls)


def test_a_clip_ffmpeg_converts_is_measured_after_the_conversion(hub, speech, monkeypatch):
    monkeypatch.setattr(audio_container, "ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(audio_container, "_convert", lambda data, binary, container: ogg_opus(5))
    speech.clip = wav(3)
    fields, files = upload(note(hub, ogg_opus(4), lambda c: "sendVoice" in methods(c)), "sendVoice")
    assert fields["duration"] == "5" and files["voice"][2] == "audio/ogg"


def test_with_no_voice_to_speak_with_the_words_still_arrive(hub, speech):
    speech.clip = None
    calls = note(hub, ogg_opus(4), lambda c: "ten past four" in words(c), says=4)
    calls += hub.send({"text": "still there?"}, lambda c: "ten past four" in words(c))
    assert speech.said and not {"sendVoice", "sendAudio", "sendDocument"} & set(methods(calls))


@pytest.mark.parametrize("says, plays, fetched", [(61, 3, False), (2, 61, True), (None, 61, True)],
                         ids=["said-so", "said-less", "said-nothing"])
def test_a_note_longer_than_the_owners_limit_is_refused_with_both_lengths(hub, speech, says, plays, fetched):
    settings_db.put_category("channels", {"max_inbound_voice_seconds": 60})
    try:
        calls = note(hub, ogg_opus(plays), lambda c: "listen to recordings" in words(c), says=says)
    finally:
        settings_db.put_category("channels", {"max_inbound_voice_seconds": 1800})
    assert "it plays for 1:01, and I listen to recordings of up to 1:00." in words(calls)
    assert ("download" in methods(calls)) is fetched and speech.listened == []


def test_a_note_cut_to_what_one_turn_takes_says_so(hub, speech):
    speech.heard = "word " * MAX_TRANSCRIPT_CHARS
    calls = note(hub, ogg_opus(4), lambda c: "sendVoice" in methods(c), says=4)
    assert words(calls).index(CUT_LINE) < words(calls).index("ten past four")


def test_the_limit_is_a_checked_setting():
    row = next(r for r in settings_db.DEFAULTS if (r["category"], r["key"]) == ("channels", "max_inbound_voice_seconds"))
    assert row["value"] == 1800
    for bad in (0, -1, True, 1.5, "60", 14401):
        assert settings_db.validate_category("channels", {"max_inbound_voice_seconds": bad})
    assert settings_db.validate_category("channels", {"max_inbound_voice_seconds": 60}) == []


# ── the length of a clip, from its own bytes ─────────────────────────────────


def mp3(frames: int, *, xing: bool = False, tag: bool = False) -> bytes:
    """MPEG-2 layer III, 24 kHz, 48 kbit/s mono: 576 samples in 144 bytes, what the cloud voice sends."""
    frame = b"\xff\xf3\x64\xc4" + bytes(140)
    first = b"\xff\xf3\x64\xc4" + bytes(9) + b"Xing" + bytes(127) if xing else b""
    return (b"ID3\x04\0\0\0\0\0\x05extra" if tag else b"") + first + frame * frames + (b"TAG" + bytes(125) if tag else b"")


def flac(samples: int, rate: int = 16000) -> bytes:
    return b"fLaC\x80\0\0\x22" + bytes(10) + (rate << 44 | 15 << 36 | samples).to_bytes(8, "big") + bytes(16)


def m4a(length: int, scale: int, *, wide: bool = False, last: bool = False) -> bytes:
    def box(name, body):
        return struct.pack(">I", 8 + len(body)) + name + body

    head = b"\x01\0\0\0" + bytes(16) + struct.pack(">IQ", scale, length) if wide else bytes(12) + struct.pack(">II", scale, length)
    parts = [box(b"moov", box(b"udta", b"x") + box(b"mvhd", head + bytes(80))), box(b"mdat", bytes(50))]
    return box(b"ftyp", b"M4A \0\0\0\0") + b"".join(parts[::-1] if last else parts)


VORBIS = b"\x01vorbis" + struct.pack("<IBI", 0, 1, 22050) + bytes(12)
CLIPS = {"opus": (ogg_opus(7.4), 7), "opus-short": (ogg_opus(0.1), 1), "wav": (wav(7.4), 7), "mp3": (mp3(308), 7),
         "mp3-xing-tags": (mp3(308, xing=True, tag=True), 7), "flac": (flac(118400), 7), "m4a": (m4a(7400, 1000), 7),
         "m4a-wide-last": (m4a(7400, 1000, wide=True, last=True), 7)}


@pytest.mark.parametrize("name", CLIPS)
def test_each_container_says_how_long_it_plays_and_a_broken_one_never_raises(name):
    data, seconds = CLIPS[name]
    assert audio_container.duration_seconds(data) == seconds
    dice = random.Random(name)
    for _ in range(150):
        broken = bytearray(data[:dice.randrange(len(data))])
        for _ in range(3):
            if broken:
                broken[dice.randrange(min(len(broken), 200))] = dice.randrange(256)
        read = audio_container.duration_seconds(bytes(broken))
        assert read is None or 1 <= read <= audio_container.MAX_DURATION_S


def test_a_clip_whose_bytes_do_not_say_has_no_length():
    from tests.telegram_hub import ogg_page

    streams = ogg_opus(3) + ogg_page(48000, 0, b"x", serial=8)
    vorbis = ogg_page(0, 0, VORBIS, flags=2) + ogg_page(22050 * 7, 1, b"x", flags=4)
    assert audio_container.duration_seconds(vorbis) == 7
    for data in (b"", b"not audio", streams, m4a(0, 1000), flac(0), ogg_opus(3)[:-1], ogg_page(1 << 60, 0, VORBIS, flags=2)):
        assert audio_container.duration_seconds(data) is None
