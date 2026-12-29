"""H525: every voice is classified by what it can do, and one that can sound like a person is spoken only with the
owner's recorded consent for that voice.

The hub boots as it ships. The speech programs are real child processes; each writes its own sound, so a clip says
who spoke. Edge is off, so nothing leaves the machine and Piper's published voice is the stock one.
"""
from __future__ import annotations

import asyncio
import inspect
import io
import json
import os
import sys
import wave
from types import SimpleNamespace

import pytest

from agents.core import settings_db
from agents.core.channels import voice_mode
from agents.core.permission_ledger import PermissionLedger
from agents.core.voice import kokoro_local, tts, voice_capability, voice_catalogue, voice_consent
from agents.core.voice import local_providers as lp
from tests.platform_marks import helper_program_posix
from tests.support.trusted_python import NO_TRUSTED_PYTHON, trusted_python
from tests.telegram_hub import OWNER, booted, methods, words

VOICES = "/api/permissions/voices"
COMMANDS = "/api/admin/voice/commands"
PIPER_STOCK = "ro_RO-mihai-medium"


def sound(level: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(8000)
        clip.writeframes(level.to_bytes(2, "little") * 800)
    return out.getvalue()


STOCK, MINE, OTHER = sound(1), sound(2), sound(3)


def python() -> str:
    """An interpreter that the check of a command accepts: GitHub's own lies where every user can write."""
    return trusted_python() or pytest.skip(NO_TRUSTED_PYTHON)


def program(path, option: str, clip: bytes, ran) -> None:
    """A speech program: notes that it ran, and writes *clip* where its *option* says."""
    path.write_text(f"#!{sys.executable}\nimport sys\nsys.stdin.read()\nopen({str(ran)!r}, 'a').write({path.name!r} + '\\n')\n"
                    f"open(sys.argv[sys.argv.index({option!r}) + 1], 'wb').write({clip!r})\n", encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("h525")
    root.chmod(0o755)
    for name in ("bin", "opt", "models"):
        (root / name).mkdir(mode=0o755)
    ran = root / "ran.txt"
    ran.write_text("", encoding="utf-8")
    program(root / "bin" / "piper", "--output_file", STOCK, ran)
    (root / "models" / f"{PIPER_STOCK}.onnx").write_bytes(b"stock model")
    (root / "models" / f"{PIPER_STOCK}.onnx.json").write_text("{}", encoding="utf-8")
    from core.voice import tts as web_tts  # the name the /tts route imports it under

    before = dict(os.environ)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings_db, "DB_PATH", root / "settings.db")
        patch.setenv("JARVIS_VOICE_COMMANDS", "1")
        patch.setenv("JARVIS_ADMIN_TOKEN", "h525-owner")
        patch.setenv("PATH", f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}")
        for module in (tts, web_tts):
            patch.setattr(module, "HAS_EDGE", False)
            patch.setattr(module, "HAS_KOKORO", False)
        patch.setattr(lp, "_import_piper", lambda: None)
        settings_db.init_db(force=True)
        with booted(root / "data") as api:
            settings_db.put_category("voice", {"piper_model_dir": str(root / "models"), "persona_voice_consent": True})
            api.client.headers.update({"X-Admin-Token": "h525-owner"})
            yield World(api, root, ran)
    os.environ.clear()
    os.environ.update(before)


class World:
    def __init__(self, api, root, ran):
        self.api, self.client, self.root, self.ran_file = api, api.client, root, ran
        self.queue, self.ledger = api.orch.autonomy_queue, api.orch.permission_ledger

    def decide(self, task_id, action="accept"):
        answer = self.client.post(f"/autonomy/tasks/{task_id}/decision", json={"action": action})
        assert answer.status_code == 200, answer.text

        async def tick():
            return await self.api.orch.autonomy.tick(limit=1, task_id=task_id)

        if action == "accept":
            self.client.portal.call(tick)
        return self.queue.get(task_id)

    def command(self, name, clip=MINE, *, file="say.py", more=(), **said):
        """An approved command provider called *name*; *more* is what else its argv says."""
        script = self.root / "opt" / file
        program(script, "--out", clip, self.ran_file)
        asked = self.client.post(COMMANDS, json={"side": "tts", "provider_id": name, **said,
                                                 "argv": [python(), str(script), "--out", "{output}", *more]})
        assert asked.status_code == 202, asked.text
        done = self.decide(asked.json()["pending"])
        assert done.status == "done", done.result
        return done

    def tts(self, voice=None):
        answer = self.client.post("/tts", json={"text": "Bună ziua.", "lang": "ro", **({"voice": voice} if voice else {})})
        assert answer.status_code == 200, answer.text
        return answer.content

    def last(self):
        return self.client.get("/api/voice/capabilities").json()["last_consent_status"]

    def state(self, voice=""):
        answer = self.client.get(VOICES, params={"voice": voice})
        assert answer.status_code == 200, answer.text
        return answer.json()

    def row(self, voice):
        return next(row for row in self.state(voice)["voices"] if row["selector"] == voice)

    def ask(self, voice, key=None):
        return self.client.post(VOICES, json={"voice": voice, "key": key or self.row(voice)["key"]})

    def consent(self, voice):
        asked = self.ask(voice)
        assert asked.status_code == 200, asked.text
        assert self.decide(asked.json()["task_id"]).status == "done"
        return next(row for row in self.state()["history"] if row["status"] == "active")["id"]

    def ran(self, name):
        return self.ran_file.read_text(encoding="utf-8").splitlines().count(name)


@pytest.fixture
def hub(world):
    # The tests share one hub and ask for more consents in a minute than an owner does; with the Action
    # Kernel on, more than ten of one kind open its loop breaker.
    world.api.orch.loop_detector.reset()
    yield world
    settings_db.put_category("voice", {"persona_voice_consent": True, "tts_voice": "ro-RO-EmilNeural"})
    for grant in world.ledger.persona_voices():
        world.ledger.revoke(grant.id, by="test")
    for task in voice_consent.waiting(world.api.orch):
        world.decide(task.id, "reject")


# ── the whole way ────────────────────────────────────────────────────────────


@helper_program_posix
def test_an_unclassified_command_voice_is_not_spoken_without_recorded_consent(hub):
    hub.command("mine")
    before = hub.ran("say.py")

    assert hub.tts("provider:mine") == STOCK, "a stock voice answers instead"
    assert hub.ran("say.py") == before, "the program was never started"
    last = hub.last()
    assert (last["capability"], last["allowed"], last["requested_voice"]) == ("unclassified", False, "provider:mine")
    assert "provider:mine needs recorded owner consent" in last["message"] and voice_consent.WHERE in last["message"]

    asked = hub.ask("provider:mine")
    card = hub.queue.get(asked.json()["task_id"])
    assert (card.kind, card.status) == ("permission.grant", "blocked")
    assert "`provider:mine`" in card.title and str(hub.root / "opt" / "say.py") in card.title
    assert hub.tts("provider:mine") == STOCK, "a card is not an answer"

    assert hub.decide(card.id).status == "done"
    assert hub.tts("provider:mine") == MINE and hub.ran("say.py") == before + 1
    grant = hub.state()["history"][0]
    assert (grant["voice"], grant["status"], grant["ended_at"]) == ("provider:mine", "active", None)

    assert hub.client.post(f"/api/permissions/{grant['id']}/revoke").status_code == 200
    assert hub.tts("provider:mine") == STOCK and hub.ran("say.py") == before + 1
    ended = hub.state()["history"][0]
    assert ended["id"] == grant["id"] and ended["status"] == "revoked" and ended["ended_by"] == "hud"
    assert ended["ended_at"] >= ended["granted_at"] and ended["granted_by"]


@helper_program_posix
@pytest.mark.parametrize("name, file, said, capability", [
    ("plain", "say.py", {"voice_capability": "stock"}, "stock"),
    ("copy", "say.py", {"voice_capability": "cloning"}, "cloning"),
    ("claims", "xtts_say.py", {"voice_capability": "stock"}, "cloning"),      # it names the engine it runs
    ("silent", "say.py", {}, "unclassified"),
])
def test_what_the_owner_declares_on_the_card_decides_unless_the_command_names_a_cloning_engine(hub, name, file, said, capability):
    card = hub.command(name, file=file, **said)
    assert card.payload["preview"]["voice"]["capability"] == capability
    assert card.payload["preview"]["voice"]["declared"] == said.get("voice_capability")
    assert hub.tts(f"provider:{name}") == (MINE if capability == "stock" else STOCK)
    assert hub.last()["capability"] == capability
    row = next(r for r in hub.client.get(COMMANDS).json()["providers"]["tts"] if r["provider_id"] == name)
    assert row["voice"]["needs_consent"] is (capability != "stock")


@helper_program_posix
def test_the_declaration_is_part_of_what_is_approved(hub):
    program(hub.root / "opt" / "say.py", "--out", MINE, hub.ran_file)
    body = {"side": "tts", "provider_id": "said", "argv": [python(), str(hub.root / "opt" / "say.py"),
                                                            "--out", "{output}"]}
    asked = hub.client.post(COMMANDS, json={**body, "voice_capability": "cloning"})
    card = hub.queue.get(asked.json()["pending"])
    assert card.title.endswith(", in a cloned or persona voice")            # what a chat shows is the title
    other = hub.client.post(COMMANDS, json={**body, "voice_capability": "stock"})
    assert (other.status_code, other.json()["error"]) == (409, "request_waiting"), "not the card that waits"
    hub.decide(card.id, "reject")
    for bad in ({**body, "voice_capability": "mine"}, {**body, "side": "stt", "voice_capability": "stock"}):
        assert hub.client.post(COMMANDS, json=bad).status_code == 422


@helper_program_posix
def test_a_consent_does_not_cover_what_the_command_becomes(hub):
    hub.command("mine")
    hub.consent("provider:mine")
    assert hub.tts("provider:mine") == MINE
    hub.command("mine", OTHER)                                  # the owner approves another program under that name
    assert hub.tts("provider:mine") == STOCK and hub.last()["reason"] == "not_recorded"
    hub.consent("provider:mine")
    assert hub.tts("provider:mine") == OTHER


@helper_program_posix
def test_a_consent_does_not_cover_another_recording_given_to_the_same_command(hub):
    recording = hub.root / "opt" / "me.wav"
    recording.write_bytes(b"my voice")
    hub.command("mine", more=["--speaker", str(recording)], voice_capability="cloning")
    assert hub.row("provider:mine")["source"].endswith("say.py with the file me.wav"), "the card says which"
    hub.consent("provider:mine")
    assert hub.tts("provider:mine") == MINE
    before = hub.ran("say.py")
    recording.write_bytes(b"somebody else")
    assert hub.tts("provider:mine") == STOCK and hub.last()["reason"] == "not_recorded"
    assert hub.ran("say.py") == before


@helper_program_posix
def test_the_voice_command_speaks_of_the_voice_in_settings_as_it_stands_now(hub):
    def said():
        """The whole answer: a long one grows in place, with a cursor at its end until it is complete."""
        def whole(calls):
            texts = [str(fields.get("text", "")) for _method, fields, _files in calls]
            return any("Voice mode here" in text and "\u258d" not in text for text in texts)
        return words(hub.api.send({"text": "/voice"}, whole))

    hub.command("mine")
    hub.tts("provider:mine")                                    # asked for by name; Settings holds a stock voice
    assert "A stock voice speaks for now" not in said()
    settings_db.put_category("voice", {"tts_voice": "provider:mine"})
    assert "A stock voice speaks for now: provider:mine needs recorded owner consent" in said()     # nothing spoken yet
    hub.consent("provider:mine")
    assert "A stock voice speaks for now" not in said()         # nor since the consent
    settings_db.put_category("voice", {"tts_voice": "provider:gone"})
    assert "Nothing is spoken for now: provider:gone is not used" in said()
    assert hub.client.post("/tts", json={"text": "Bună ziua.", "lang": "ro"}).status_code == 503
    settings_db.put_category("voice", {"tts_voice": "somebody"})
    assert "A stock voice speaks for now: somebody is not used" in said() and hub.tts() == STOCK


def test_the_open_read_names_no_reference_the_voice_does_not_name(hub, monkeypatch):
    monkeypatch.setenv("FISH_AUDIO_VOICE_ID", "reference-of-somebody")
    settings_db.put_category("voice", {"tts_voice": "fish"})
    hub.tts("fish")
    told = hub.client.get("/api/voice/capabilities").text
    assert "fish needs recorded owner consent" in told and "reference-of-somebody" not in told
    assert "reference-of-somebody" in hub.row("fish")["source"]             # the owner's page does


@helper_program_posix
def test_the_owners_no_and_the_switch_are_kept(hub):
    hub.command("mine")
    asked = hub.ask("provider:mine")
    assert hub.ask("provider:mine").json()["reason"] == "already_waiting"
    hub.decide(asked.json()["task_id"], "reject")
    assert hub.tts("provider:mine") == STOCK
    hub.consent("provider:mine")
    assert hub.ask("provider:mine").json()["reason"] == "already_active"
    settings_db.put_category("voice", {"persona_voice_consent": False})     # one switch for all of them
    assert hub.tts("provider:mine") == STOCK
    assert hub.last()["reason"] == "switch_off" and "voice.persona_voice_consent" in hub.last()["message"]
    refused = hub.ask("provider:mine")
    assert (refused.status_code, refused.json()["reason"]) == (409, "switch_off")
    settings_db.put_category("voice", {"persona_voice_consent": True})
    assert hub.tts("provider:mine") == MINE


@helper_program_posix
def test_with_no_stock_voice_here_the_answer_says_why_nothing_was_spoken(hub, tmp_path):
    hub.command("mine")
    settings_db.put_category("voice", {"piper_model_dir": str(tmp_path)})
    try:
        answer = hub.client.post("/tts", json={"text": "Bună ziua.", "lang": "ro", "voice": "provider:mine"})
    finally:
        settings_db.put_category("voice", {"piper_model_dir": str(hub.root / "models")})
    assert (answer.status_code, answer.json()["reason"]) == (503, "voice_consent_required")
    assert "needs recorded owner consent" in answer.json()["error"]


@helper_program_posix
def test_what_is_asked_for_is_what_the_owner_was_shown(hub):
    hub.command("mine")
    shown = hub.row("provider:mine")["key"]
    hub.command("mine", OTHER)
    refused = hub.ask("provider:mine", shown)
    assert (refused.status_code, refused.json()["reason"]) == (409, "changed")
    for voice, reason in (("en-GB-RyanNeural", "stock"), ("provider:nobody", "unusable"), ("piper:../x", "unusable")):
        assert hub.ask(voice, "0" * 64).json()["reason"] == reason
    assert voice_consent.waiting(hub.api.orch) == []


# ── every way to a voice ─────────────────────────────────────────────────────


@helper_program_posix
def test_the_stream_and_a_telegram_reply_ask_the_same_question(hub):
    hub.command("mine")
    settings_db.put_category("voice", {"tts_voice": "provider:mine", "sentence_streaming": True})
    hub.api.model.reply = "Este ora patru."

    def streamed():
        body = hub.client.post("/tts/stream", json={"text": "Bună ziua.", "lang": "ro"}).content
        head, _, rest = body.partition(b"\n")
        return rest[:json.loads(head)["bytes"]]

    def telegram():
        """One question answered in words and then aloud."""
        voice_mode.default_store().set("telegram", OWNER, "always")
        try:
            hub.api.send({"text": "cât e ceasul?"}, lambda c: {"sendVoice", "sendAudio"} & set(methods(c)))
        finally:
            voice_mode.default_store().set("telegram", OWNER, "off")

    before = hub.ran("say.py")
    try:
        assert streamed() == STOCK and hub.tts() == STOCK
        telegram()
        assert hub.ran("say.py") == before
        said = hub.api.send({"text": "/voice"}, lambda c: "Voice mode here" in words(c))
        assert "A stock voice speaks for now: provider:mine needs recorded owner consent" in words(said)
        hub.consent("provider:mine")
        assert streamed() == MINE and hub.tts() == MINE
        telegram()
        assert hub.ran("say.py") == before + 3
    finally:
        settings_db.put_category("voice", {"sentence_streaming": False})


@helper_program_posix
def test_a_piper_model_nobody_published_needs_consent_also_when_it_is_picked_by_language(hub):
    models = hub.root / "models"
    for suffix, body in ((".onnx", b"a person"), (".onnx.json", b"{}")):
        (models / f"ro_RO-ana-medium{suffix}").write_bytes(body)       # sorts before the published one
    try:
        pick = lambda: lp.pick_piper_model("ro", allow_persona=tts.TTSEngine()._piper_allowed)  # noqa: E731
        assert hub.tts("piper:ro_RO-ana-medium") == STOCK and hub.last()["capability"] == "unclassified"
        assert pick() == PIPER_STOCK
        hub.consent("piper:ro_RO-ana-medium")
        assert pick() == "ro_RO-ana-medium"
        hub.tts("piper:ro_RO-ana-medium")
        assert hub.last()["allowed"] is True
        (models / "ro_RO-ana-medium.onnx").write_bytes(b"another person")      # the same name, another voice
        assert pick() == PIPER_STOCK
        hub.tts("piper:ro_RO-ana-medium")
        assert hub.last()["reason"] == "not_recorded"
    finally:
        for suffix in (".onnx", ".onnx.json"):
            (models / f"ro_RO-ana-medium{suffix}").unlink()


@helper_program_posix
def test_a_consent_names_one_hosted_voice_and_one_recording(hub, monkeypatch, tmp_path):
    from core.voice.tts import TTSEngine

    spoke = []
    for engine in ("elevenlabs", "xtts", "fish"):
        async def stand_in(self, text, voice, engine=engine):
            spoke.append((engine, voice))
        monkeypatch.setattr(TTSEngine, f"_speak_{engine}", stand_in)
    recording = tmp_path / "me.wav"
    recording.write_bytes(b"my voice")
    monkeypatch.setenv("XTTS_SPEAKER_WAV", str(recording))
    voices = ["elevenlabs:one", "elevenlabs:two", "fish:one", "xtts:anything"]
    for voice in voices:
        hub.tts(voice)
        assert hub.last()["capability"] == "cloning"
    assert spoke == []
    hub.consent("elevenlabs:one")
    hub.consent("xtts")
    for voice in voices:
        hub.tts(voice)
    assert spoke == [("elevenlabs", "elevenlabs:one"), ("xtts", "xtts:anything")]
    recording.write_bytes(b"somebody else")
    hub.tts("xtts")
    assert len(spoke) == 2


@helper_program_posix
def test_a_consent_that_ends_while_the_reply_waits_its_turn_stops_it(hub, monkeypatch):
    from tests.test_h517_voice_revision import HeldSlot

    hub.command("mine")
    grant = hub.consent("provider:mine")
    before = hub.ran("say.py")

    async def wait_and_revoke():
        slot = HeldSlot()
        monkeypatch.setattr(lp, "_slot", lambda: slot)
        speaking = asyncio.create_task(tts.TTSEngine().speak("Bună ziua.", voice="provider:mine", lang="ro"))
        try:
            await asyncio.wait_for(slot.waiting.wait(), 5)
            await asyncio.to_thread(hub.ledger.revoke, grant)
        finally:
            slot.release()
        return await speaking

    assert hub.client.portal.call(wait_and_revoke) is None and hub.ran("say.py") == before
    assert tts.last_persona_consent_status()["reason"] == "not_recorded", "and the reason is written down"


# ── fail closed ──────────────────────────────────────────────────────────────


@helper_program_posix
def test_no_readable_record_is_no_consent(hub, monkeypatch):
    hub.command("mine")
    grant = hub.consent("provider:mine")
    found = voice_capability.classify("provider:mine")
    assert voice_consent.check(found).allowed is True
    other = PermissionLedger(hub.ledger.path)                   # after a restart it still holds
    assert [g.id for g in other.persona_voices()] == [grant]
    other.close()

    monkeypatch.setattr("agents.core.app_state.get_orch", lambda: None)
    assert voice_consent.check(found).reason == "ledger"
    monkeypatch.undo()
    with hub.ledger._lock:                                      # a row somebody edited in the file
        hub.ledger._conn.execute("UPDATE grants SET granted_by='nobody' WHERE id=?", (grant,))
        hub.ledger._conn.commit()
    try:
        assert voice_consent.check(found).reason == "not_recorded"
    finally:
        with hub.ledger._lock:
            hub.ledger._conn.execute("DELETE FROM grants WHERE id=?", (grant,))
            hub.ledger._conn.commit()


def test_only_the_whole_and_exact_terms_can_be_asked_for():
    from agents.core.permission_ledger import valid_persona_voice_terms

    good = {"voice": "xtts", "backend": "xtts", "capability": "cloning", "source": "the recording me.wav", "mark": "a" * 64}
    assert valid_persona_voice_terms(good)
    for bad in ({**good, "capability": "stock"}, {**good, "mark": "a"}, {**good, "source": "x\ny"}, {**good, "voice": ""},
                {**good, "source": "x" * 301}, {**good, "more": "x"}, {}, None):
        assert not valid_persona_voice_terms(bad), bad


# ── the classes ──────────────────────────────────────────────────────────────


def test_every_engine_that_speaks_has_a_class_and_no_other_can_be_reached():
    """An engine added to ``TTSEngine`` or to the table alone fails here."""
    engines = {name.removeprefix("_speak_") for name in vars(tts.TTSEngine) if name.startswith("_speak_")}
    assert engines | {"provider"} == set(voice_capability.BACKENDS)
    assert {f"_speak_{name}" for name in ("xtts", "elevenlabs", "fish")} <= set(vars(tts.TTSEngine))
    # speak() is the only way in: nothing else calls an engine or a speech program.
    from pathlib import Path

    root = Path(tts.__file__).resolve().parents[2]
    callers = {path.relative_to(root).as_posix() for path in root.rglob("*.py")
               for text in [path.read_text(encoding="utf-8")]
               if "lp.speak_command(" in text or "local_providers.speak_command(" in text or ".speak_piper(" in text
               or "._speak_xtts(" in text or "._speak_elevenlabs(" in text or "._speak_fish(" in text}
    assert callers == {"core/voice/tts.py", "core/voice/provider_registry.py"}
    assert "still_allowed" in inspect.getsource(tts.TTSEngine._speak_command)


@pytest.mark.parametrize("voice, backend, capability", [
    ("en-GB-RyanNeural", "edge", "stock"), ("sr-Latn-RS-NicholasNeural", "edge", "stock"),
    ("en-US-AvaMultilingualNeural", "edge", "stock"), ("en-US-FisherNeural", "edge", "stock"),
    ("kokoro", "kokoro", "stock"), ("bm_george", "kokoro", "stock"), ("kokoro:af_heart", "kokoro", "stock"),
    ("bm_andrei", "kokoro", "unclassified"), ("kokoro:somebody", "kokoro", "unclassified"),
    ("piper", "piper", "stock"), ("piper:en_US-amy-low", "piper", "stock"), ("PIPER:en_US-amy-low", "piper", "stock"),
    ("piper:en_US-amy", "piper", "unclassified"), ("piper:en_US-xtts-clone", "piper", "unclassified"),
    ("xtts", "xtts", "cloning"), ("XTTS:andrei", "xtts", "cloning"), ("my-xtts-voice", "xtts", "cloning"),
    ("elevenlabs:id", "elevenlabs", "cloning"), ("fish", "fish", "cloning"), ("fish:id", "fish", "cloning"),
    ("command", "command", "unclassified"), ("command:anything", "command", "unclassified"),
    ("provider:nobody", "provider", "unclassified"), ("andrei", None, "unclassified"), ("", None, "unclassified"),
    ("neutts:me", None, "unclassified"), (None, None, "unclassified"), (7, None, "unclassified"),
])
def test_a_voice_is_what_its_engine_can_do_not_what_it_is_called(monkeypatch, voice, backend, capability):
    monkeypatch.setattr(lp, "stored_command", lambda side, *, provider_id=None: {})
    found = voice_capability.classify(voice)
    assert (found.backend, found.capability) == (backend, capability)


@pytest.mark.parametrize("shape", [["--speaker", "{}"], ["--speaker={}"], ["{}"]])
def test_every_file_a_command_line_names_is_part_of_the_consent(monkeypatch, tmp_path, shape):
    script, model = tmp_path / "say.py", tmp_path / "me.onnx"
    model.write_bytes(b"one")
    argv = [sys.executable, str(script), *(item.format(model) for item in shape), "--log", str(tmp_path), "{output}"]
    monkeypatch.setattr(lp, "stored_command", lambda side, *, provider_id=None: {
        "argv": argv, "bound": [{"path": sys.executable, "sha256": "a"}, {"path": str(script), "sha256": "b"}]})

    def mark():
        return voice_capability.terms(voice_capability.classify("command"))["mark"]

    first = mark()
    assert mark() == first
    model.write_bytes(b"another")
    second = mark()
    model.unlink()
    assert len({first, second, mark()}) == 3


def test_kokoro_never_falls_back_to_a_voice_nobody_published():
    model = SimpleNamespace(get_voices=lambda: ["am_mydad", "af_bella"])
    assert kokoro_local._pick_voice(model, "en-GB-RyanNeural") == "af_bella"
    assert kokoro_local._pick_voice(model, "am_mydad") == "am_mydad"        # asked for by name, after the consent
    with pytest.raises(ValueError):
        kokoro_local._pick_voice(SimpleNamespace(get_voices=lambda: ["am_mydad"]), "kokoro")
    assert len(voice_catalogue.KOKORO) == 54 and len(voice_catalogue.PIPER) > 150


# ── the standalone app beside the hub ────────────────────────────────────────


def test_the_standalone_app_speaks_no_other_elevenlabs_voice_without_a_recorded_consent(monkeypatch, tmp_path):
    import importlib.util
    import threading
    import urllib.request
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("jarvis_os_h525", Path(__file__).parent.parent / "apps/jarvis-os/server.py")
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    asked = []

    class Hosted:
        def open(self, request, timeout):
            asked.append(request.full_url.rsplit("/", 1)[1])
            return io.BytesIO(b"mp3")

    monkeypatch.setattr(app, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(app, "_model_opener", Hosted)
    monkeypatch.setattr(app, "check_claude_subscription", lambda **k: {})
    monkeypatch.setattr(app, "check_ollama_status", lambda *a, **k: {}, raising=False)
    monkeypatch.setenv("ELEVENLABS_API_KEY", "synthetic")
    monkeypatch.delenv("ELEVENLABS_VOICE_ID", raising=False)
    server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.JarvisRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def say() -> bytes:
        url = f"http://127.0.0.1:{server.server_port}/api/tts"
        request = urllib.request.Request(url, json.dumps({"text": "hello"}).encode(), {"Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as reply:
            return reply.read()

    try:
        assert say() == b"mp3" and asked == [app.STOCK_VOICE_ID]            # the published one
        app.save_config({"elevenlabsVoiceId": "somebody"})
        assert json.loads(say())["mode"] == "browser_speech" and len(asked) == 1
        app.save_config({"elevenlabsVoiceConsent": True})
        assert say() == b"mp3" and asked[1:] == ["somebody"]
        app.save_config({"elevenlabsVoiceId": "another"})                   # the consent was for the other one
        assert "copy of a person" in json.loads(say())["error"]
        app.save_config({"elevenlabsVoiceId": "somebody", "elevenlabsVoiceConsent": False})
        assert json.loads(say())["mode"] == "browser_speech" and len(asked) == 2
        kept = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["elevenlabsConsents"]
        assert [(row["voiceId"], row["action"]) for row in kept] == [("somebody", "granted"), ("somebody", "revoked")]
        assert all(row["at"].endswith("Z") for row in kept)
        with pytest.raises(ValueError):
            app.save_config({"elevenlabsVoiceConsent": "yes"})
    finally:
        server.shutdown()
        server.server_close()
