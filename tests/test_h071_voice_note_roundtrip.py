"""H071: a voice note sent on Telegram is fetched, turned into words, answered, and the answer comes back as sound; when
a part of that fails the words arrive, and the person is told.

Everything but the two ends is real: the hub with its lifespan, the bot's own client over TLS to a stand-in for
api.telegram.org on loopback, and two speech programs the owner approved, run as child processes. The recording
carries the words that were said inside its own bytes, and the program that listens reads them from there; the
program that speaks puts the words it was given into the clip. So what arrives says what was really heard and said.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import struct
import sys
import time
from datetime import UTC, datetime

import pytest

from agents.core import settings_db
from agents.core.channels import audio_container, live_trial, voice_mode
from tests import telegram_hub
from tests import test_h018_h070_telegram_delivery_proof as proof
from tests.platform_marks import helper_program_posix
from tests.support import telegram_live
from tests.support.telegram_live import OWNER, Phone, hurry
from tests.support.telegram_setup import nerva
from tests.support.trusted_python import NO_TRUSTED_PYTHON, trusted_python
from tests.telegram_hub import ogg_opus, ogg_page

world = proof.world
ADMIN = proof.ADMIN
QUESTION, ANSWER = "what time is it", "It is ten past four."
pytestmark = helper_program_posix

LISTEN = """import re, sys
data = open(sys.argv[sys.argv.index("--audio") + 1], "rb").read()
assert data[:4] == b"OggS", "not a voice note"
print(re.search(rb"said:([^;]*);", data)[1].decode())
"""
FAIL = "raise SystemExit(3)\n"


def recording(words: str, seconds: float = 4) -> bytes:
    """A real Ogg/Opus stream whose comment header holds the words."""
    plain = ogg_opus(seconds)
    said = f"said:{words};".encode()
    head = ogg_page(0, 1, b"OpusTags" + struct.pack("<I", len(said)) + said + struct.pack("<I", 0))
    empty = ogg_page(0, 1, b"OpusTags" + struct.pack("<II", 0, 0))
    assert empty in plain
    return plain.replace(empty, head)


SPEAK = ("import struct, sys\n" + "\n\n".join(map(inspect.getsource, (telegram_hub._ogg_crc, ogg_page, ogg_opus, recording)))
         + '\nopen(sys.argv[sys.argv.index("--out") + 1], "wb").write(recording(sys.stdin.read(), 3))\n')


class _Handler(telegram_live._Handler):
    def do_GET(self) -> None:
        sink = self.server.sink
        if not self.path.startswith("/file/"):
            super().do_GET()
            return
        body = sink.files.get(self.path.rsplit("/", 1)[-1])
        sink.fetched.append(self.path.rsplit("/", 1)[-1])
        self.send_response(200 if body else 404)
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def _method(self, method: str, body: dict) -> None:
        if method == "getFile":
            self._answer(200, {"ok": True, "result": {"file_path": f"voice/{body['file_id']}"}})
        else:
            super()._method(method, body)


class Recorder(Phone):
    """The owner's phone: records a note when the check asks for one."""

    def __init__(self, folder) -> None:
        super().__init__(folder)
        self._server.RequestHandlerClass = _Handler
        self.files: dict[str, bytes] = {}
        self.fetched: list[str] = []
        self.records: bytes | None = None

    def phone(self, body: dict, message: dict) -> None:
        if self.present and self.records and "record a voice note here now" in str(body.get("text")):
            self.note(self.records)

    def note(self, data: bytes, *, sender: int = OWNER) -> None:
        name = f"note-{len(self._said)}.ogg"
        self.files[name] = data
        self.arrives({"message": {
            "message_id": 9000 + len(self._said), "date": int(datetime.now(UTC).timestamp()),
            "from": {"id": sender, "is_bot": False, "first_name": "Ana"}, "chat": {"id": sender, "type": "private"},
            "voice": {"file_id": name, "file_size": len(data), "duration": 4, "mime_type": "audio/ogg"}}})


@pytest.fixture(scope="module", autouse=True)
def _phone():
    from agents.core.voice import local_providers, tts

    before = dict(os.environ)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(proof, "BotApi", Recorder)
        patch.setenv("JARVIS_VOICE_COMMANDS", "1")
        patch.setattr(tts, "HAS_EDGE", False)
        patch.setattr(tts, "HAS_KOKORO", False)
        patch.setattr(local_providers, "_import_piper", lambda: None)
        yield
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture(scope="module")
def ready(_phone, world):
    """The two programs, asked for and approved as the owner does it, and voice for voice in the owner's chat."""
    folder = world.root / "speech"
    folder.mkdir(mode=0o755)
    world.root.chmod(0o755)
    argv = {"stt": ["--audio", "{audio}"], "tts": ["--out", "{output}"]}
    for side in argv:
        write(folder / f"{side}.py", LISTEN if side == "stt" else SPEAK)
    world.speech = folder
    program = trusted_python() or pytest.skip(NO_TRUSTED_PYTHON)
    world.command = {side: [program, str(folder / f"{side}.py"), *more] for side, more in argv.items()}
    for side in argv:
        approve(world, side)
    settings_db.put_category("voice", {"stt_engine": "command", "tts_voice": "command", "stt_language": "en"})
    voice_mode.default_store().set("telegram", OWNER, voice_mode.VOICE)
    yield world
    voice_mode.default_store().set("telegram", OWNER, voice_mode.OFF)


def write(path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def approve(hub, side: str) -> None:
    voice = {"voice_capability": "stock"} if side == "tts" else {}
    asked = hub.client.post("/api/admin/voice/commands", headers=ADMIN,
                            json={"side": side, "argv": hub.command[side], **voice})
    assert asked.status_code == 202, asked.text
    task_id = asked.json()["pending"]
    done = hub.client.post(f"/autonomy/tasks/{task_id}/decision", headers=ADMIN, json={"action": "accept"})
    assert done.status_code == 200, done.text

    async def tick():
        return await hub.orch.autonomy.tick(limit=1, task_id=task_id)

    hub.client.portal.call(tick)
    assert hub.orch.autonomy_queue.get(task_id).status == "done"


@pytest.fixture
def hub(ready, monkeypatch):
    api = ready.api
    api.sent.clear()
    api.script.clear()
    api.calm()
    api.fetched.clear()
    api.records = recording(QUESTION)
    ready.model.reply, ready.adapter._voice_reader, ready.adapter._speaker = ANSWER, None, None
    ready.model.calls.clear()
    monkeypatch.setattr(audio_container, "ffmpeg_path", lambda: None)
    hurry(monkeypatch, ready.adapter)
    yield ready
    api.script.clear()


@pytest.fixture
def broken(hub):
    """Make one of the two programs fail, approved as it is, and put the good one back."""
    changed = []

    def fail(side: str) -> None:
        changed.append(side)
        write(hub.speech / f"{side}.py", FAIL)
        approve(hub, side)

    yield fail
    for side in changed:
        write(hub.speech / f"{side}.py", LISTEN if side == "stt" else SPEAK)
        approve(hub, side)


CLIPS = ("sendVoice", "sendAudio", "sendDocument")


def clips(sent) -> list[tuple[str, bytes]]:
    return [(method, next(iter(files.values()))[1]) for method, _body, files in sent if files]


def quiet(hub, seconds: float = 0.6) -> list:
    """What was sent, once nothing more came for a while."""
    count = -1
    while count != len(hub.api.sent):
        count = len(hub.api.sent)
        time.sleep(seconds)
    return list(hub.api.sent)


# ── there and back ───────────────────────────────────────────────────────────


def test_a_real_note_is_transcribed_and_answered_with_a_playable_clip(hub):
    note = recording(QUESTION)
    hub.api.note(note)
    sent = hub.api.until(lambda sent: any(method in CLIPS for method, _b, _f in sent))

    assert len(hub.api.fetched) == 1, "the recording was fetched from Telegram's file address, once"
    assert QUESTION in hub.model.calls[-1]["prompt"], "the model was asked what the recording says"
    assert ANSWER in proof.words(sent), "the words are always there too"
    (method, clip), = clips(sent)
    assert method == "sendVoice" and clip == recording(ANSWER, 3), "the clip says the answer, not something else"
    assert audio_container.duration_seconds(clip) == 3 and sent[-1][1]["duration"] == "3"
    # What was spoken is not kept on this computer.
    from agents.core.voice.tts import TEMP_DIR

    assert not list(TEMP_DIR.glob("response_command_*")) and not list(TEMP_DIR.glob("run-*"))


@pytest.mark.parametrize("refused, tried", [
    (["sendVoice"], ["sendVoice", "sendAudio"]),
    (["sendVoice", "sendAudio"], ["sendVoice", "sendAudio", "sendDocument"]),
])
def test_a_clip_telegram_refuses_goes_as_the_next_best_thing_once(hub, refused, tried):
    for method in refused:
        hub.api.script[method] = [(400, "Bad Request: VOICE_MESSAGES_FORBIDDEN")]
    hub.api.note(recording(QUESTION))
    hub.api.until(lambda sent: any(method == tried[-1] for method, _b, _f in sent))
    sent = quiet(hub)
    assert [method for method, _clip in clips(sent)] == tried
    assert len({clip for _method, clip in clips(sent)}) == 1 and proof.words(sent).count(ANSWER) >= 1


def test_when_the_speaking_program_fails_the_words_stand(hub, broken):
    broken("tts")
    hub.api.note(recording(QUESTION))
    hub.api.until(lambda sent: ANSWER in proof.words(sent))
    assert clips(quiet(hub)) == [], "no clip, and nothing said about it that is not so"


def test_when_the_listening_program_fails_the_person_is_told_and_no_model_runs(hub, broken):
    broken("stt")
    hub.api.note(recording(QUESTION))
    sent = hub.api.until(lambda sent: "did not manage to read it" in proof.words(sent))
    assert hub.model.calls == [] and clips(quiet(hub)) == [] and ANSWER not in proof.words(sent)


def test_a_recording_telegram_no_longer_has_is_said_so(hub):
    hub.api.note(b"")
    hub.api.until(lambda sent: "could not download it" in proof.words(sent))
    assert hub.model.calls == [] and clips(quiet(hub)) == []


def test_the_note_is_heard_in_the_language_the_owner_set(hub, monkeypatch):
    from agents.core.voice import local_providers

    heard = []
    real = local_providers.transcribe_command

    async def spy(audio, language, **more):
        heard.append(language)
        return await real(audio, language, **more)

    monkeypatch.setattr(local_providers, "transcribe_command", spy)
    hub.api.note(recording(QUESTION))
    hub.api.until(lambda sent: any(method in CLIPS for method, _b, _f in sent))
    assert heard == ["en"]


# ── the same, as the owner proves it on the real service ─────────────────────


def check(hub, *argv):
    code, out, err = nerva(hub.client, "channels", "trial", "telegram", "--steps", "voice", *argv)
    return code, out, err


def test_the_owners_check_follows_one_note_there_and_back(hub, tmp_path):
    kept = tmp_path / "voice.json"
    code, out, err = check(hub, "--out", str(kept))
    assert code == 0, out + err
    assert "voice: You record a voice note in the chat with the bot." in err and "voice: passed" in out
    assert "Your voice note of 0:04 arrived and was turned into 15 characters of text." in out
    assert "The answer arrived in words." in out and "verified as api.telegram.org" in out
    assert "The answer was spoken by your TTS command (locality not checked) and arrived as a voice note." in out

    report = json.loads(kept.read_text(encoding="utf-8"))
    assert report["ok"] is True and report["mode"] == "live" and report["complete"] is False
    heard, words, aloud = report["steps"][0]["checks"]
    assert (heard["seconds"], aloud["method"]) == (4, "sendVoice") and aloud["message_id"] and words["message_ids"]
    assert aloud["sha256"] == hashlib.sha256(clips(hub.api.sent)[-1][1]).hexdigest()
    for private in (QUESTION, ANSWER, str(OWNER), str(hub.speech)):
        assert private not in kept.read_text(encoding="utf-8")


def test_the_check_says_which_part_of_the_way_failed(hub, broken, monkeypatch):
    from agents.core.channels import live_trial_voice

    hub.api.script["sendVoice"] = [(400, "Bad Request")]
    code, out, _err = check(hub)
    assert code == 0 and "arrived as an audio file, because it could not be a voice note." in out

    broken("tts")
    code, out, _err = check(hub)
    assert code == 1 and "  ok  The answer arrived in words." in out
    assert "NOT OK  The answer was not spoken: the speech engine failed. Its words stand." in out

    broken("stt")
    code, out, _err = check(hub)
    assert code == 1 and "arrived and was not understood: the local transcriber did not manage to read it." in out

    monkeypatch.setattr(live_trial_voice, "OWNER_SECONDS", 4.0)
    hub.api.records = None
    code, out, _err = check(hub)
    assert code == 1 and "No voice note of yours arrived within 4 seconds." in out


def test_the_check_says_what_is_missing_before_it_asks_for_a_note(hub, monkeypatch):
    voice_mode.default_store().set("telegram", OWNER, voice_mode.OFF)
    try:
        code, out, _err = check(hub)
        assert code == 1 and "voice: skipped" in out and "Send /voice voice to the bot" in out
    finally:
        voice_mode.default_store().set("telegram", OWNER, voice_mode.VOICE)
    monkeypatch.setenv("JARVIS_VOICE_COMMANDS", "0")
    code, out, _err = check(hub)
    assert code == 1 and "This hub cannot listen to a voice note: there is no speech engine installed here yet." in out
    assert hub.api.sent == []


def test_the_command_offers_the_voice_step_the_hub_has_and_leaves_it_out_of_the_whole_check():
    from agents.cli import channels as command

    assert command.TRIAL_EXTRA == live_trial.EXTRA_STEPS == ("voice",) and not {"voice"} & set(live_trial.STEPS)
