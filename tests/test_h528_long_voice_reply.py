"""H528 — a long reply is spoken whole on Telegram: in parts, joined into as few clips as the upload limit allows.

The hub boots as it ships; Telegram's side of the wire, the model and the speech engine are stand-ins. ffmpeg is one
too, except in the last tests: it reads the sentence numbers back out of the samples and writes them into an Ogg page,
so that a test can say which sentence is in which clip.
"""
from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import re
import shutil
import struct
import subprocess
import time
import wave

import pytest

from agents.core import settings_db
from agents.core.channels import audio_container, spoken_reply
from agents.core.channels import telegram as telegram_module
from agents.core.channels.audio_container import (
    MAX_CLIP_SECONDS,
    duration_seconds,
    pack_voice,
    prepare_voice,
    sniff,
)
from agents.core.channels.spoken_reply import SpokenReply, speech_parts
from agents.core.voice.speech_text import for_speech
from tests.telegram_hub import OWNER, booted, methods, ogg_opus, ogg_page, words

RATE = 48000
SAID = RATE // 5            # samples per sentence: a fifth of a second
LIMIT = 20_000              # bytes a clip may weigh, here
SENTENCES = 60
CLIPS = ("sendVoice", "sendAudio", "sendDocument")


def reply(count: int = SENTENCES) -> str:
    return "\n\n".join(f"Sentence {n} says a little more about the garden, the weather and the long way home."
                       for n in range(1, count + 1))


def sound(numbers) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(RATE)
        clip.writeframes(b"".join(struct.pack("<h", n) * SAID for n in numbers))
    return out.getvalue()


def heard(pcm: bytes) -> list[int]:
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    found: list[int] = []
    for value in samples[::400]:
        if value and value not in found:
            found.append(value)
    return found


def in_clip(data: bytes) -> list[int]:
    """The sentences in one clip, whichever form it has."""
    if sniff(data) == "wav":
        return heard(data[44:])
    return json.loads(re.search(rb"\[[\d, ]*\]", data).group())


def codec(_binary, demuxer, target, data, _most, _shape=()):
    """ffmpeg's part: samples out of a WAV, or an Ogg/Opus file of about 32 kbit/s out of samples."""
    if target[-1] == "s16le":
        return data[44:]
    pcm = data[44:] if demuxer == "wav" else data
    seconds = len(pcm) / 2 / RATE
    packet = json.dumps(heard(pcm)).encode()
    head = ogg_page(0, 0, b"OpusHead" + struct.pack("<BBHIhB", 1, 1, 0, 48000, 0, 0), flags=2)
    pages, left = [], int(seconds * 4000)
    while left > 0 or not pages:
        pages.append(ogg_page(int(seconds * 48000), len(pages) + 1, packet + b"\0" * min(left, 3000)))
        packet, left = b"", left - 3000
    return head + b"".join(pages)


class Engine:
    def __init__(self, folder):
        self.folder, self.said, self.fails_at, self.waits = folder, [], None, 0.0

    async def __call__(self, text, lang):
        self.said.append(text)
        if self.fails_at == len(self.said):
            return None
        await asyncio.sleep(self.waits if "Sentence" in text else 0)
        path = self.folder / f"part{len(self.said)}.wav"
        path.write_bytes(sound(int(n) for n in re.findall(r"Sentence (\d+)", text)))
        return str(path)


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    with booted(tmp_path_factory.mktemp("h528")) as api:
        api.send({"text": "/voice always"}, lambda c: "sendMessage" in methods(c))
        yield api
        api.send({"text": "/voice off"}, lambda c: "sendMessage" in methods(c))


def rest(hub) -> None:
    """Until no turn is running: every answer is spoken here, and the reading comes after the text a test waited for."""
    until = time.monotonic() + 20
    while hub.adapter._lanes.busy:
        assert time.monotonic() < until
        time.sleep(0.01)


@pytest.fixture
def engine(hub, tmp_path, monkeypatch):
    rest(hub)
    engine = Engine(tmp_path)
    hub.adapter._speaker = SpokenReply(synthesize=engine, available=True, backend="stand-in")
    monkeypatch.setattr(audio_container, "ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(audio_container, "_run", codec)
    monkeypatch.setattr(hub.adapter, "descriptor", dataclasses.replace(hub.adapter.descriptor, max_upload_bytes=LIMIT))
    hub.model.reply = reply()
    hub.spoken = []
    say = hub.adapter.line.said
    monkeypatch.setattr(hub.adapter.line, "said", lambda kind, chat, sender, facts: (
        hub.spoken.append(facts) if kind == "spoken" else None, say(kind, chat, sender, facts))[1])
    yield engine
    hub.answers.clear()


def turn(hub, text="tell me everything", **message) -> list:
    """Every call of one turn, to its very end: the reading is over and the chat's lane is free."""
    before, start = len(hub.spoken), len(hub.calls)
    hub.send({"text": text, **message}, lambda calls: True)
    until = time.monotonic() + 20
    while len(hub.spoken) == before:
        assert time.monotonic() < until, hub.calls[start:]
        time.sleep(0.01)
    rest(hub)
    return hub.calls[start:]


def clips(calls) -> list[tuple[str, dict, tuple]]:
    return [(method, fields, next(iter(files.values()))) for method, fields, files in calls if method in CLIPS]


def test_a_long_reply_is_spoken_whole_in_order_and_every_clip_is_under_the_limit(hub, engine):
    calls = turn(hub)
    sent = clips(calls)

    assert [n for text in engine.said for n in map(int, re.findall(r"Sentence (\d+)", text))] == list(range(1, SENTENCES + 1))
    assert len(engine.said) > 2 and all(len(text) <= spoken_reply.MAX_SPOKEN_CHARS for text in engine.said)
    assert [n for _m, _f, file in sent for n in in_clip(file[1])] == list(range(1, SENTENCES + 1)), "nothing lost or moved"
    assert len(sent) > 1 and {method for method, _f, _file in sent} == {"sendVoice"}
    for at, (_method, fields, (name, data, mime)) in enumerate(sent, 1):
        assert len(data) <= LIMIT and sniff(data) == "ogg_opus" and mime == "audio/ogg"
        assert fields["caption"] == f"{at} of {len(sent)}" and name == f"reply-{at}-of-{len(sent)}.ogg"
        assert fields["duration"] == str(duration_seconds(data))
    assert "Sentence 60 says" in words(calls), "the words are there too"
    assert methods(calls).index("sendVoice") > max(i for i, m in enumerate(methods(calls)) if m == "sendMessage")
    assert hub.spoken[-1]["ok"] and (hub.spoken[-1]["clips"], hub.spoken[-1]["sent"]) == (len(sent), len(sent))


def test_under_telegrams_own_limit_the_parts_become_one_clip(hub, engine, monkeypatch):
    shipped = type(hub.adapter).descriptor
    assert shipped.max_upload_bytes == 50 * 1024 * 1024
    monkeypatch.setattr(hub.adapter, "descriptor", shipped)
    (_method, fields, (name, data, _mime)), = clips(turn(hub))
    assert len(engine.said) > 2 and in_clip(data) == list(range(1, SENTENCES + 1))
    assert name == "reply.ogg" and "caption" not in fields


def test_a_short_reply_is_one_clip_as_before(hub, engine):
    hub.model.reply = reply(2)
    (method, fields, file), = clips(turn(hub))
    assert (method, file[0], in_clip(file[1])) == ("sendVoice", "reply.ogg", [1, 2]) and "caption" not in fields


def test_without_ffmpeg_every_part_arrives_by_itself_in_order(hub, engine, monkeypatch):
    monkeypatch.setattr(audio_container, "ffmpeg_path", lambda: None)
    monkeypatch.setattr(hub.adapter, "descriptor", type(hub.adapter).descriptor)
    sent = clips(turn(hub))
    assert len(sent) == len(engine.said) > 2 and {method for method, _f, _file in sent} == {"sendAudio"}
    assert [n for _m, _f, file in sent for n in in_clip(file[1])] == list(range(1, SENTENCES + 1))
    assert [fields["caption"].splitlines()[0] for _m, fields, _file in sent] == [
        f"{at} of {len(sent)}" for at in range(1, len(sent) + 1)]
    assert "no ffmpeg" in sent[0][1]["caption"]


def test_the_first_clip_that_does_not_arrive_is_the_last_and_the_chat_is_told(hub, engine):
    real = hub.answers
    whole = len(clips(turn(hub)))
    assert whole > 2
    seen = []
    # The second clip of the next turn fails; the first is answered as usual.
    class Second(list):
        def __bool__(self):
            seen.append(1)
            return len(seen) == 2

        def pop(self, _at):
            return 500, {"description": "Internal Server Error"}

    real["sendVoice"] = Second()
    calls = turn(hub)
    assert len(clips(calls)) == 2, "nothing goes after the one that failed, and nothing goes twice"
    assert f"Only 1 of {whole} parts of the voice note arrived. The rest of the answer is in the text above." in words(calls)
    assert {key: hub.spoken[-1][key] for key in ("ok", "reason", "sent")} == {"ok": False, "reason": "partly_sent", "sent": 1}


def test_a_reply_longer_than_the_owner_lets_be_read_says_so_with_its_last_clip(hub, engine):
    settings_db.put_category("voice", {"spoken_reply_max_chars": 2000})
    try:
        sent = clips(turn(hub))
    finally:
        settings_db.put_category("voice", {"spoken_reply_max_chars": 6000})
    read = [n for _m, _f, file in sent for n in in_clip(file[1])]
    assert read == list(range(1, len(read) + 1)) and 10 < len(read) < SENTENCES
    assert sum(map(len, engine.said)) <= 2000
    assert sent[-1][1]["caption"].endswith(telegram_module.REST_IN_TEXT)
    assert all(telegram_module.REST_IN_TEXT not in fields["caption"] for _m, fields, _file in sent[:-1])


def test_a_part_the_engine_cannot_make_ends_the_reading_and_the_clip_says_so(hub, engine):
    engine.fails_at = 2
    calls = turn(hub)
    sent = clips(calls)
    assert len(engine.said) == 2, "no part after the missing one"
    assert [n for _m, _f, file in sent for n in in_clip(file[1])] == list(range(1, 1 + engine.said[0].count("Sentence")))
    assert sent[-1][1]["caption"].endswith(telegram_module.REST_IN_TEXT)
    assert hub.spoken[-1]["ended"] == "tts_failed"


def test_no_part_is_begun_after_the_time_for_speaking_is_over(hub, engine, monkeypatch):
    monkeypatch.setattr(SpokenReply.speech, "__kwdefaults__", {"lang": "ro", "budget_s": 0.0})
    sent = clips(turn(hub))
    assert len(engine.said) == 1 and sent[-1][1]["caption"].endswith(telegram_module.REST_IN_TEXT)
    assert hub.spoken[-1]["ended"] == "spoken_time"


def test_the_recording_sign_stays_up_while_a_long_reply_is_spoken(hub, engine, monkeypatch):
    monkeypatch.setattr(telegram_module, "RECORDING_SIGN_S", 0.02)
    engine.waits = 0.05
    calls = turn(hub)
    signs = [fields for method, fields, _files in calls if method == "sendChatAction" and fields["action"] == "record_voice"]
    assert len(signs) > 2
    after = len(hub.calls)
    time.sleep(0.08)
    assert len(hub.calls) == after, "and goes with the last clip"


@pytest.mark.parametrize("command", ["/cancel", "/stop"])
def test_cancel_and_stop_end_the_reading_and_leave_the_words(hub, engine, command):
    engine.waits = 30       # the first part is still being made when the command comes, however busy the machine is
    start, until = len(hub.calls), time.monotonic() + 20
    hub.send({"text": "tell me everything"}, lambda c: True)
    while not engine.said:
        assert time.monotonic() < until
        time.sleep(0.01)
    assert hub.adapter.stop_reading(str(OWNER), asker="5151") is False, "another person's /cancel leaves it"
    assert hub.adapter.stop_reading("77") is False and hub.adapter.stop_reading(str(OWNER), "12") is False
    try:
        # Every reply is spoken here, so the command's own answer ends with a clip too.
        said = words(hub.send({"text": command}, lambda c: "sendMessage" in methods(c) and clips(c)))
        rest(hub)
        calls = hub.calls[start:]
    finally:
        if command == "/stop":
            hub.send({"text": "/resume"}, lambda c: clips(c))
    assert sum("Sentence" in text for text in engine.said) == 1 and "Sentence 60 says" in words(calls)
    assert all(in_clip(file[1]) == [] for _m, _f, file in clips(calls)), "only the command's own answer is spoken"
    assert command == "/stop" or "voice note being made here was stopped" in said


def test_deleting_the_answer_takes_its_voice_notes_along(hub, engine):
    start = len(hub.calls)
    ids = {method: start + at for at, (method, _f, _x) in reversed(list(enumerate(turn(hub), 1)))}      # the first of each
    notes = [start + at for at, (method, _f, _x) in enumerate(hub.calls[start:], 1) if method in CLIPS]
    def deleted(calls):
        return {fields["message_id"] for method, fields, _x in calls if method == "deleteMessage"}

    calls = hub.send({"text": "/delete", "reply_to_message": {"message_id": ids["sendMessage"]}},
                     lambda c: len(deleted(c)) >= len(notes) + 1 and "sendMessage" in methods(c), wait=10)
    assert notes and {ids["sendMessage"], *notes} <= deleted(calls)


@pytest.mark.parametrize("value", [0, 199, 20_001, "6000", True, None, 600.5])
def test_the_limit_takes_only_a_number_of_characters_in_its_range(value):
    assert settings_db.validate_category("voice", {"spoken_reply_max_chars": value})
    assert settings_db.validate_category("voice", {"spoken_reply_max_chars": 200}) == []


@pytest.mark.parametrize("text", [
    reply(90), "word " * 3000, "x" * 4000, "Ăsta e un răspuns lung, cu diacritice și fără punct " * 80,
    "一句话。" * 900, "Costs 3.14 at Dr. Pop. " * 200, "Short one.", ""],
    ids=["sentences", "no-stop", "one-word", "romanian", "chinese", "abbreviations", "short", "empty"])
def test_the_parts_hold_every_word_in_order_and_none_is_too_long(text):
    parts, whole = speech_parts(text, lang="en", max_chars=20_000)
    assert whole and "".join("".join(parts).split()) == "".join(for_speech(text, lang="en").split())
    assert all(0 < len(part) <= spoken_reply.MAX_SPOKEN_CHARS for part in parts)
    if text.startswith("word"):
        assert set(" ".join(parts).split()) == {"word"}, "no word is broken"


# ── packing ─────────────────────────────────────────────────────────────────


def test_a_part_that_cannot_be_made_small_enough_ends_the_reading_there(monkeypatch):
    big = sound(range(1, 40))
    clips_, whole = pack_voice([sound([1]), big, sound([2])], limit=len(big) // 2, ffmpeg=False)
    assert not whole and [in_clip(clip.data) for clip in clips_] == [[1]], "never a clip after a hole"


def test_a_join_that_fails_leaves_every_part_as_a_clip_of_its_own(monkeypatch):
    monkeypatch.setattr(audio_container, "_run", lambda binary, demuxer, *rest: (
        codec(binary, demuxer, *rest) if demuxer == "wav" else None))
    clips_, whole = pack_voice([sound([1]), sound([2])], limit=10**6, ffmpeg="ffmpeg")
    assert whole and [in_clip(clip.data) for clip in clips_] == [[1], [2]]


@pytest.mark.parametrize("harm", [lambda d: d[:-200], lambda d: d[:900] + b"\0" * 40 + d[940:],
                                  lambda d: d + ogg_opus(1).replace(struct.pack("<I", 7), struct.pack("<I", 8))],
                         ids=["cut-short", "damaged", "two-streams"])
def test_a_malformed_ogg_is_written_anew_and_a_sound_one_is_left_alone(harm):
    good, asked = ogg_opus(4), []

    def convert(data, binary, container):
        asked.append(container)
        return ogg_opus(3)

    assert prepare_voice(good, ffmpeg="ffmpeg", convert=convert).data == good and asked == []
    mended = prepare_voice(harm(good), ffmpeg="ffmpeg", convert=convert)
    assert (mended.data, mended.mode, mended.duration, asked) == (ogg_opus(3), "voice", 3, ["ogg_opus"])
    assert prepare_voice(harm(good), ffmpeg=False).data == harm(good), "without ffmpeg it goes as it is"


# ── the real ffmpeg ─────────────────────────────────────────────────────────


def _has_opus() -> bool:
    binary = shutil.which("ffmpeg")
    return binary is not None and b"libopus" in subprocess.run(
        [binary, "-hide_banner", "-encoders"], capture_output=True, timeout=30, check=False).stdout


needs_ffmpeg = pytest.mark.skipif(not _has_opus(), reason="no ffmpeg with an Opus encoder on this computer")


def tone(hz: int, seconds: float, rate: int = 22050) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(rate)
        clip.writeframes(b"".join(struct.pack("<h", 12000 if (i * hz * 2 // rate) % 2 else -12000)
                                  for i in range(int(seconds * rate))))
    return out.getvalue()


def pitches(data: bytes) -> list[int]:
    """The tones of a clip in order, by counting how often the wave crosses zero in each tenth of a second."""
    pcm = audio_container._samples(data, "ffmpeg")
    found, last, held = [], 0, 0
    for at in range(0, len(pcm) - 9600, 9600):
        part = struct.unpack("<4800h", pcm[at:at + 9600])
        if max(part) > 4000:
            hz = round(sum(a < 0 <= b for a, b in zip(part, part[1:], strict=False)) * 10, -2)
            # A tenth that straddles two tones reads as a third one: a tone counts once it is held.
            last, held = hz, held + 1 if hz == last else 1
            if hz and held == 3 and (not found or found[-1] != hz):
                found.append(hz)
    return found


@needs_ffmpeg
def test_the_real_ffmpeg_joins_the_parts_in_order_under_the_limit():
    parts = [tone(hz, 2) for hz in (300, 600, 900, 1200, 1500, 1800)]
    (one,), whole = pack_voice(parts, limit=10**7)
    assert whole and sniff(one.data) == "ogg_opus" and 12 <= one.duration <= 15
    assert [hz for hz in pitches(one.data) if hz % 300 == 0] == [300, 600, 900, 1200, 1500, 1800]
    several, whole = pack_voice(parts, limit=30_000)
    assert whole and len(several) > 1 and all(len(clip.data) <= 30_000 for clip in several)
    assert [hz for clip in several for hz in pitches(clip.data) if hz % 300 == 0] == [300, 600, 900, 1200, 1500, 1800]


@needs_ffmpeg
def test_one_sound_over_the_limit_is_split_and_a_cut_ogg_is_mended():
    long = tone(500, 20)
    several, whole = pack_voice([long], limit=30_000)
    assert whole and len(several) > 1 and all(len(clip.data) <= 30_000 for clip in several)
    assert abs(sum(clip.duration for clip in several) - 20) <= len(several)
    cut = pack_voice([tone(500, 4)], limit=10**7)[0][0].data[:-500]
    assert duration_seconds(cut) is None
    mended = prepare_voice(cut)
    assert mended.mode == "voice" and 2 <= mended.duration <= 4
    assert MAX_CLIP_SECONDS == 600
