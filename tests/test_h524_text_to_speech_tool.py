"""H524: the model makes a sound clip with a chosen voice and backend, and the clip reaches the owner.

One hub boots as it ships, with a scripted model behind it that calls tools, a speech server that speaks the
OpenAI API on loopback, and a stand-in for Telegram. Piper is a real child process. Edge is a stand-in that
notes what it was sent, so a test can say that nothing left.
"""
from __future__ import annotations

import contextlib
import inspect
import io
import json
import os
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from agents.core import settings_db
from agents.core.channels import audio_container
from agents.core.media_catalog import MediaCatalog
from agents.core.voice import clip_tool, openai_speech, tts, voice_capability, voice_consent
from agents.core.voice import local_providers as lp
from tests.platform_marks import helper_program_posix
from tests.telegram_hub import GUEST, OWNER, booted, methods, words
from tests.test_h066_chat_edit_permission import Model
from tests.test_h525_voice_capability import program, sound

PIPER, SERVER, EDGE = sound(1), sound(2), b"ID3\x04" + b"edge" * 20
TOOL = clip_tool.TOOL
CLIPS = {"sendVoice", "sendAudio", "sendDocument"}


class Speech:
    """A server that answers ``POST /v1/audio/speech``."""

    def __init__(self):
        self.asked, self.answer = [], None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.asked.append((self.path, body, self.headers.get("Authorization")))
                status, data = outer.answer or (200, SERVER)
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()


class World:
    def __init__(self, api, root, model, speech, edge, ran):
        self.api, self.client, self.root, self.model = api, api.client, root, model
        self.speech, self.edge, self.ran_file = speech, edge, ran
        self.queue, self.catalog = api.orch.autonomy_queue, MediaCatalog(root / "data" / "media" / "catalog.json")

    def call(self, text="Dinner is ready.", **args):
        """One call of the tool as the model of the owner's console turn makes it."""
        from agents.core import orchestrator
        from agents.core.commands import Principal

        async def run():
            token = orchestrator._turn_principal.set(Principal(channel="web", admin=True))
            try:
                return await self.api.orch.tool_rpc.handle({"tool": TOOL, "args": {"text": text, **args}}, actor="jarvis")
            finally:
                orchestrator._turn_principal.reset(token)

        answer = self.client.portal.call(run)
        return answer["result"] if answer.get("ok") else answer

    def says(self, *script):
        """What the model answers, in order: a dict is a call of the tool, a text the reply."""
        self.model.script[:] = [
            {"content": step} if isinstance(step, str) else step if callable(step) else {"tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": TOOL, "arguments": json.dumps(step)}}]}
            for step in script]

    def decide(self, task_id, action="accept"):
        answer = self.client.post(f"/autonomy/tasks/{task_id}/decision", json={"action": action})
        assert answer.status_code == 200, answer.text

        async def tick():
            return await self.api.orch.autonomy.tick(limit=1, task_id=task_id)

        if action == "accept":
            self.client.portal.call(tick)
        return self.queue.get(task_id)

    def rows(self):
        return [row for row in self.catalog.all() if row["kind"] == "audio"]

    def saved(self, answer):
        name = answer["media"].removeprefix("MEDIA: media/generated/")
        return (self.root / "data" / "media" / "generated" / name).read_bytes()

    def files(self):
        folder = self.root / "data" / "media" / "generated"
        return sorted(path.name for path in folder.iterdir()) if folder.is_dir() else []

    def cards(self):
        return [task for task in self.queue.list(limit=200) if task.kind == clip_tool.KIND]


class Script(list):
    """What the model answers next. A step can be a function of the request it answers."""

    def __init__(self, model):
        super().__init__()
        self._model = model

    def pop(self, index=-1):
        step = super().pop(index)
        return step(self._model.requests[-1]) if callable(step) else step


def tool_answer(body):
    """What the tool told the model, read from the request that carries it."""
    return json.loads(next(m["content"] for m in reversed(body["messages"]) if m["role"] == "tool"))["result"]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    import httpx
    from core.voice import tts as web_tts

    root = tmp_path_factory.mktemp("h524")
    root.chmod(0o755)
    for name in ("bin", "opt", "models"):
        (root / name).mkdir(mode=0o755)
    ran = root / "ran.txt"
    ran.write_text("", encoding="utf-8")
    piper = root / "bin" / "piper"
    program(piper, "--output_file", PIPER, ran)
    piper.write_text(piper.read_text(encoding="utf-8").replace("'piper' + ", "' '.join(sys.argv) + "), encoding="utf-8")
    for name in ("ro_RO-mihai-medium", "en_US-amy-low"):
        (root / "models" / f"{name}.onnx").write_bytes(b"model")
        (root / "models" / f"{name}.onnx.json").write_text("{}", encoding="utf-8")
    before, model, speech, edge = dict(os.environ), Model(), Speech(), []
    model.script = Script(model)

    async def spoken_by_edge(self, text, voice):
        edge.append((text, voice))
        with tts._new_clip("edge", ".mp3") as path:
            path.write_bytes(EDGE)
        return str(path)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings_db, "DB_PATH", root / "settings.db")
        patch.setenv("JARVIS_ADMIN_TOKEN", "h524-owner")
        patch.setenv("JARVIS_VOICE_COMMANDS", "1")
        patch.setenv("PATH", f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}")
        for name in ("OPENAI_API_KEY", "ELEVENLABS_API_KEY", "FISH_AUDIO_API_KEY", "XTTS_SERVER_URL"):
            patch.setenv(name, "")
        for module in (tts, web_tts):
            patch.setattr(module, "HAS_EDGE", True)
            patch.setattr(module, "HAS_KOKORO", False)
            patch.setattr(module.TTSEngine, "_speak_edge", spoken_by_edge)
        patch.setattr(lp, "_import_piper", lambda: None)
        patch.setattr(audio_container, "ffmpeg_path", lambda: None)
        settings_db.init_db(force=True)
        assert settings_db.get_value("voice", "tts_voice") == "auto", "what a new install speaks with"
        settings_db.put_category("llm", {"tool_loop_enabled": True})
        settings_db.put_category("memory", {"session_titles": False})
        real = httpx.AsyncClient
        with booted(root / "data") as api:
            telegram = httpx.AsyncClient

            def client(*args, **kwargs):        # the stand-in answers only what the bot asks
                asked_by = sys._getframe(1).f_globals["__name__"]
                return (telegram if ".channels." in asked_by else real)(*args, **kwargs)

            # Its own scope: what booted() put there has to go back before booted() ends.
            wire = pytest.MonkeyPatch()
            wire.setattr(httpx, "AsyncClient", client)
            from agents.core.llm.base import LMStudioBackend

            api.orch.llm_router._backend, api.orch.llm_router._backend_name = LMStudioBackend(model.url), "lm-studio"
            settings_db.put_category("voice", {"piper_model_dir": str(root / "models")})
            api.client.headers.update({"X-Admin-Token": "h524-owner"})
            try:
                yield World(api, root, model, speech, edge, ran)
            finally:
                wire.undo()
    model.stop()
    speech.httpd.shutdown()
    speech.httpd.server_close()
    os.environ.clear()
    os.environ.update(before)


DEFAULTS = {"tts_voice": "auto", "speech_server_url": "", "speech_server_model": "", "speech_server_voice": "",
            "local_only": False, "persona_voice_consent": False}


@pytest.fixture
def hub(world):
    world.speech.asked.clear()
    world.edge.clear()
    world.model.script.clear()
    world.speech.answer = None
    settings_db.put_category("voice", {**DEFAULTS, "piper_model_dir": str(world.root / "models")})
    world.api.orch.loop_detector.reset()
    yield world
    for task in world.cards():
        if task.status in ("proposed", "blocked"):
            world.decide(task.id, "reject")
    for grant in world.api.orch.permission_ledger.persona_voices():
        world.api.orch.permission_ledger.revoke(grant.id, by="test")


def with_server(hub, voice="af_heart", **more):
    settings_db.put_category("voice", {"speech_server_url": hub.speech.url, "speech_server_voice": voice,
                                       "tts_voice": "openai", **more})


# ── the whole way ────────────────────────────────────────────────────────────


@helper_program_posix
def test_the_model_makes_a_clip_and_telegram_sends_it_as_a_voice_note(
        hub, action_kernel_off):      # with it on every file waits for the owner
    with_server(hub, speech_server_model="kokoro")
    before = {row["id"] for row in hub.rows()}
    hub.says({"text": "**Dinner** is ready at 7 & bring bread.", "lang": "en"},
             lambda body: {"content": f"Here it is.\n{tool_answer(body)['media']}"})
    sent = hub.api.send({"text": "make me a voice note about dinner"}, lambda calls: CLIPS & set(methods(calls)))

    (path, body, key), = hub.speech.asked
    assert (path, body["input"], body["voice"], body["model"], key) == (
        "/v1/audio/speech", "Dinner is ready at 7 and bring bread.", "af_heart", "kokoro", None)
    method, _fields, files = next(call for call in sent if call[0] in CLIPS)
    assert method == "sendAudio" and next(iter(files.values()))[1] == SERVER
    assert "MEDIA:" not in words(sent) and "Here it is." in words(sent)
    row, = [row for row in hub.rows() if row["id"] not in before]
    assert (row["prompt"], row["cloud"], row["backend"]) == (
        "Dinner is ready at 7 and bring bread.", False, "your speech server (this computer)")
    assert hub.edge == [] and hub.cards() == [], "nothing left this computer, so nobody was asked"


@helper_program_posix
def test_a_new_install_makes_the_clip_with_the_voice_of_this_computer_for_the_language(hub):
    ran = len(hub.ran_file.read_text(encoding="utf-8").splitlines())
    made = hub.call("Masa e gata.", lang="ro")
    assert made["ok"] is True and made["local"] is True and made["backend"] == "piper (this computer)", made
    assert (made["mime"], made["seconds"], made["bytes"]) == ("audio/wav", 1, len(PIPER))
    assert hub.saved(made) == PIPER and "notice" not in made
    lines = hub.ran_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == ran + 1 and "ro_RO-mihai-medium.onnx" in lines[-1] and hub.edge == []
    blob = hub.client.get(f"/api/artifacts/{made['artifact_id']}/blob")
    assert (blob.status_code, blob.content, blob.headers["content-type"]) == (200, PIPER, "audio/wav")


@helper_program_posix
def test_romanian_words_are_read_by_a_romanian_voice_also_when_the_model_does_not_say_the_language(hub):
    ran = hub.ran_file.read_text(encoding="utf-8")
    assert hub.call("Masa este gata la ora 7 & pâinea este aici.")["backend"] == "piper (this computer)"
    assert "ro_RO-mihai-medium" in hub.ran_file.read_text(encoding="utf-8")[len(ran):]
    assert max(hub.rows(), key=lambda row: row["created_at"])["prompt"] == "Masa este gata la ora 7 și pâinea este aici."
    settings_db.put_category("voice", {"tts_voice": "ro-RO-AlinaNeural"})          # the owner's own choice stays
    card = hub.queue.get(hub.call("Masa este gata.")["task_id"])
    assert card.payload["args"] == {"text": "Masa este gata.", "voice": "ro-RO-AlinaNeural"}


# ── a voice that leaves this computer ────────────────────────────────────────


@helper_program_posix
def test_a_cloud_voice_waits_for_a_card_and_the_clip_then_comes_to_the_chat_that_asked(hub):
    files = hub.files()
    hub.says({"text": "Dinner is ready.", "voice": "en-GB-RyanNeural"}, "Approve the card and it comes.")
    hub.api.send({"text": "say it with Ryan"}, lambda calls: "Approve the card" in words(calls))
    told = tool_answer(hub.model.requests[-1])
    card = hub.queue.get(told["task_id"])
    assert (told["ok"], told["reason"], card.status, card.kind) == (False, "approval_required", "blocked", clip_tool.KIND)
    assert card.payload["args"] == {"text": "Dinner is ready.", "voice": "en-GB-RyanNeural"}
    assert card.payload[clip_tool.SENT_TO] == "Microsoft Edge voices (cloud)"
    assert "en-GB-RyanNeural" in card.title and "Microsoft Edge" in card.title
    assert hub.edge == [] and hub.files() == files, "asking sends nothing"

    before = len(hub.api.calls)
    assert hub.decide(card.id).status == "done"
    assert hub.edge == [("Dinner is ready.", "en-GB-RyanNeural")], "exactly what the card said"
    wait(lambda: CLIPS & set(methods(hub.api.calls[before:])))
    time.sleep(0.2)
    sent = [call for call in hub.api.calls[before:] if call[0] in CLIPS]
    assert [(method, next(iter(files.values()))[1]) for method, _f, files in sent] == [("sendVoice", EDGE)]
    assert "the sound clip you approved, spoken by Microsoft Edge voices (cloud)" in words(hub.api.calls[before:])
    assert max(hub.rows(), key=lambda row: row["created_at"])["cloud"] is True


@helper_program_posix
def test_in_the_console_the_approved_clip_stands_in_the_conversation(hub):
    hub.client.portal.call(hub.api.orch.new_session, "clip-chat")
    hub.says({"text": "Dinner is ready.", "voice": "en-GB-RyanNeural"}, "Approve the card and it comes.")
    said = hub.client.post("/chat", json={"message": "say it with Ryan", "session_id": "clip-chat"})
    assert said.status_code == 200, said.text
    assert hub.decide(tool_answer(hub.model.requests[-1])["task_id"]).status == "done"

    def last():
        turns = hub.client.get("/sessions/clip-chat/view").json()["turns"]
        return next((turn for turn in reversed(turns) if "you approved" in json.dumps(turn)), None)

    turn = wait(last)
    assert "MEDIA:" not in json.dumps(turn)
    file, = turn["attachments"]
    assert file["mime"] == "audio/mpeg"
    assert hub.client.get(f"/api/chat/attachments/{file['id']}").content == EDGE


def wait(there, seconds=12.0):
    until = time.monotonic() + seconds
    while not (found := there()):
        assert time.monotonic() < until, "it never came"
        time.sleep(0.05)
    return found


@helper_program_posix
def test_a_clip_approved_after_a_restart_still_comes_to_the_chat_that_asked(hub):
    hub.says({"text": "Dinner is ready.", "voice": "en-GB-RyanNeural"}, "Approve the card and it comes.")
    hub.api.send({"text": "say it with Ryan"}, lambda calls: "Approve the card" in words(calls))
    card = tool_answer(hub.model.requests[-1])["task_id"]
    held = hub.api.orch.tool_rpc.sound_clips
    held._asked, held._made = {}, {}                     # what a new process begins with, before it reads the file
    held._load()
    before = len(hub.api.calls)
    assert hub.decide(card).status == "done"
    wait(lambda: CLIPS & set(methods(hub.api.calls[before:])))
    assert clip_tool.Clips(held.path).untold() == [], "and is not told again by the next one"


@helper_program_posix
def test_a_card_that_no_conversation_waits_for_says_where_the_clip_is(hub, monkeypatch):
    from agents.core import subagents

    monkeypatch.setattr(subagents, "conversation_origin", lambda: None)            # a sub-agent asked
    asked = hub.call(voice="en-GB-RyanNeural")
    assert "kept in media/generated" in asked["detail"] and "this conversation" not in asked["detail"]
    before = len(hub.api.calls)
    done = hub.decide(asked["task_id"])
    assert done.status == "done" and hub.api.orch.tool_rpc.sound_clips.untold() == []
    assert hub.saved(done.result["result"]) == EDGE, "the card names the file"
    assert not CLIPS & set(methods(hub.api.calls[before:]))


@helper_program_posix
def test_a_call_that_was_taken_away_meanwhile_sends_nothing_and_the_chat_is_told(hub):
    hub.says({"text": "Dinner is ready.", "voice": "en-GB-RyanNeural"}, "Approve the card and it comes.")
    hub.api.send({"text": "say it with Ryan"}, lambda calls: "Approve the card" in words(calls))
    card, before = tool_answer(hub.model.requests[-1])["task_id"], len(hub.api.calls)
    settings_db.put_category("llm", {"channel_tools": {"telegram": ["time"]}})
    try:
        ran = hub.decide(card).result
    finally:
        settings_db.put_category("llm", {"channel_tools": {}})
    assert ran["status"] == "failed" and hub.edge == []
    wait(lambda: "The sound clip you approved was not made: Nothing ran." in words(hub.api.calls[before:]))


@helper_program_posix
def test_the_pages_and_the_terminal_that_approve_show_the_whole_text_the_voice_and_who_gets_it(hub):
    from agents.cli import chat_prompts

    text = "Dinner is ready. " * 80 + "This is the last word."
    card = hub.queue.get(hub.call(text, voice="en-GB-RyanNeural")["task_id"])
    said = card.payload["args"]["text"]
    assert said.endswith("the last word.") and len(said) > 1300
    shown = hub.client.get(f"/api/autonomy/tasks/{card.id}/preview").json()
    assert shown["target"] == "Microsoft Edge voices (cloud)"
    assert "".join(row["value"] for row in shown["effects"] if row["field"].startswith("text")) == said
    assert {"field": "voice", "value": "en-GB-RyanNeural"} in shown["effects"]
    lines = "\n".join(chat_prompts.clip_lines(card.to_dict()))
    assert "en-GB-RyanNeural" in lines and "Microsoft Edge voices (cloud)" in lines and "the last word." in lines
    assert chat_prompts.clip_lines({"kind": "toolrpc.speak", "payload": card.payload}) == []


@helper_program_posix
def test_a_refused_card_sends_nothing(hub):
    asked = hub.call(voice="en-GB-RyanNeural")
    files = hub.files()
    assert hub.decide(asked["task_id"], "reject").status == "rejected"
    assert hub.edge == [] and hub.files() == files


@helper_program_posix
def test_the_approved_text_goes_only_where_the_card_said(hub, monkeypatch):
    posted = []

    async def post(url, **more):
        posted.append(url)
        return SERVER, ".wav"

    monkeypatch.setattr(openai_speech, "post_audio", post)
    settings_db.put_category("voice", {"speech_server_url": "http://192.168.9.9:8880/v1", "speech_server_voice": "af_heart"})
    asked = hub.call(voice="openai")
    card = hub.queue.get(asked["task_id"])
    assert card.payload["args"]["voice"] == "openai:af_heart", "the voice itself, not a word that stands for one"
    assert card.payload[clip_tool.SENT_TO] == "your speech server at 192.168.9.9 (your network)"
    settings_db.put_category("voice", {"speech_server_url": "http://192.168.9.10:8880/v1"})
    ran = hub.decide(card.id).result
    assert (ran["status"], ran["reason"], posted) == ("failed", "destination_changed", [])

    settings_db.put_category("voice", {"speech_server_url": "http://192.168.9.9:8880/v1"})
    assert hub.decide(hub.call(voice="openai")["task_id"]).status == "done"
    assert posted == ["http://192.168.9.9:8880/v1/audio/speech"]


@helper_program_posix
def test_when_the_approved_voice_does_not_answer_no_other_cloud_gets_the_text(hub, monkeypatch):
    async def silent(url, **more):
        return None

    monkeypatch.setattr(openai_speech, "post_audio", silent)
    settings_db.put_category("voice", {"speech_server_url": "http://192.168.9.9:8880/v1", "speech_server_voice": "af_heart"})
    ran = hub.decide(hub.call(voice="openai", lang="en")["task_id"])
    said = ran.result["result"]
    assert said["backend"] == "piper (this computer)" and "openai:af_heart did not answer" in said["notice"]
    settings_db.put_category("voice", {"piper_model_dir": str(hub.root / "opt")})       # nothing here speaks
    before = len(hub.api.calls)
    hub.says({"text": "Dinner is ready.", "voice": "openai"}, "Approve the card and it comes.")
    hub.api.send({"text": "say it"}, lambda calls: "Approve the card" in words(calls))
    ran = hub.decide(tool_answer(hub.model.requests[-1])["task_id"]).result
    assert (ran["status"], ran["reason"]) == ("failed", "tts_failed")
    wait(lambda: "The sound clip you approved was not made" in words(hub.api.calls[before:]))
    assert hub.edge == []


@helper_program_posix
def test_a_text_that_must_stay_here_is_never_asked_about(hub, monkeypatch):
    from agents.core import orchestrator
    from agents.core.commands import Principal

    async def by(actor, principal):
        token = orchestrator._turn_principal.set(principal)
        try:
            return (await hub.api.orch.tool_rpc.handle({"tool": TOOL, "args": {
                "text": "Dinner is ready.", "voice": "en-GB-RyanNeural"}}, actor=actor))["result"]
        finally:
            orchestrator._turn_principal.reset(token)

    owner, cards = Principal(channel="web", admin=True), len(hub.cards())
    made = hub.client.portal.call(by, "frigga", owner)
    assert made["local"] is True and "what frigga says stays on this computer" in made["notice"]
    settings_db.put_category("voice", {"local_only": True})
    assert "voice.local_only keeps speech" in hub.call(voice="en-GB-RyanNeural")["notice"]
    settings_db.put_category("voice", {"piper_model_dir": str(hub.root / "opt")})
    refused = hub.call(voice="en-GB-RyanNeural")
    assert refused["reason"] == "no_local_voice" and "voice.local_only" in refused["detail"]
    settings_db.put_category("voice", {"local_only": False})
    assert hub.client.portal.call(by, "frigga", owner)["reason"] == "no_local_voice"
    nobody = hub.client.portal.call(by, "jarvis", None)                                 # a job, a heartbeat
    assert nobody["reason"] == "needs_the_owner"
    assert hub.edge == [] and len(hub.cards()) == cards


@helper_program_posix
def test_a_guest_is_not_offered_the_tool_also_when_the_owner_lists_it(hub):
    settings_db.put_category("llm", {"guest_tools": ["time", TOOL]})
    try:
        hub.says("Hello.")
        hub.api.send({"text": "make me a clip"}, lambda calls: "Hello." in words(calls), sender=GUEST)
        offered = {tool["function"]["name"] for tool in hub.model.requests[-1].get("tools") or ()}
        assert "time" in offered and TOOL not in offered
    finally:
        settings_db.put_category("llm", {"guest_tools": ["echo", "time", "todo"]})
    hub.says("Hello.")
    hub.api.send({"text": "make me a clip"}, lambda calls: "Hello." in words(calls))
    assert TOOL in {tool["function"]["name"] for tool in hub.model.requests[-1]["tools"]}


def test_a_group_is_not_offered_it_since_a_clip_is_only_ever_sent_to_a_direct_chat():
    from agents.core.principal import PRIVATE
    from agents.core.tool_profiles import WITHHELD_REASONS, ToolPosture, resolve_tools

    settings = {"llm.guest_tools": [TOOL]}

    def offered(audience):
        reasons = {}
        found, _ = resolve_tools([{"name": TOOL, "gated": False}], posture=ToolPosture("inbound", "owner", "telegram", audience),
                                 agent_patterns=None, settings=lambda key, default=None: settings.get(key, default),
                                 reasons=reasons)
        return bool(found), reasons.get(TOOL)

    assert offered(PRIVATE) == (True, None) and offered("room") == (False, "read_by_a_room")
    assert TOOL in WITHHELD_REASONS["read_by_a_room"]


# ── whose voice ──────────────────────────────────────────────────────────────


@helper_program_posix
def test_a_voice_the_hub_cannot_tell_needs_the_owners_consent_and_the_answer_says_so(hub):
    with_server(hub, voice="ana")
    made = hub.call(lang="en")
    assert hub.speech.asked == [] and hub.saved(made) == PIPER
    assert "openai needs recorded owner consent" in made["notice"]
    settings_db.put_category("voice", {"persona_voice_consent": True})
    orch = hub.api.orch
    assert hub.decide(voice_consent.request(orch, voice_consent.prepare("openai"))).status == "done"
    made = hub.call(lang="en")
    assert hub.saved(made) == SERVER and hub.speech.asked[-1][1]["voice"] == "ana" and "notice" not in made
    settings_db.put_category("voice", {"speech_server_model": "another"})       # the same name, said with another model
    assert "needs recorded owner consent" in hub.call(lang="en")["notice"] and len(hub.speech.asked) == 1


@pytest.mark.parametrize("address, voice, capability, named", [
    ("http://127.0.0.1:1/v1", "openai:af_heart", "stock", "openai:af_heart"),
    ("http://127.0.0.1:1/v1", "openai:alloy", "unclassified", "openai:alloy"),       # there it is an alias for anything
    ("https://api.openai.com/v1", "openai", "stock", "openai:alloy"),
    ("https://api.openai.com/v1", "openai:voice_123", "unclassified", "openai:voice_123"),
    ("http://127.0.0.1:1/v1", "openai", "unclassified", "openai"),                   # no voice is named anywhere
    ("", "openai:af_heart", "unclassified", "openai:af_heart"),
])
def test_what_a_voice_of_the_speech_server_is(monkeypatch, address, voice, capability, named):
    monkeypatch.setattr(lp, "_setting", lambda key, default: {"speech_server_url": address}.get(key, default))
    found = voice_capability.classify(voice)
    assert (found.backend, found.capability, found.voice) == ("openai", capability, named)
    assert (voice_capability.terms(found) is None) == (capability == "stock" or not found.source)


# ── the speech services ──────────────────────────────────────────────────────


@helper_program_posix
@pytest.mark.parametrize("answer", [(200, b"ID3\x04" + b"\0" * (openai_speech.MAX_AUDIO_BYTES + 1)),
                                    (200, b"<html>not a sound</html>"), (500, b"broken"), (200, b"")])
def test_an_answer_that_is_too_large_or_no_sound_is_not_kept(hub, answer):
    with_server(hub, piper_model_dir=str(hub.root / "opt"), local_only=True)
    hub.speech.answer = answer
    before, rows = hub.files(), len(hub.rows())
    refused = hub.call()
    assert refused["reason"] == "no_local_voice" and len(hub.speech.asked) == 1
    assert hub.files() == before and len(hub.rows()) == rows and not list(tts.TEMP_DIR.glob("response_openai_*"))


@pytest.mark.parametrize("engine", ["xtts", "fish"])
def test_the_other_services_are_read_within_the_same_limit(hub, monkeypatch, engine):
    monkeypatch.setenv("XTTS_SERVER_URL", hub.speech.url)
    monkeypatch.setenv("FISH_AUDIO_URL", hub.speech.url)
    monkeypatch.setenv("FISH_AUDIO_API_KEY", "synthetic")
    speak = getattr(tts.TTSEngine(), f"_speak_{engine}")
    path = hub.client.portal.call(speak, "Hello.", engine)
    assert Path(path).read_bytes() == SERVER
    tts.discard_clip(path)
    hub.speech.answer = (200, b"ID3\x04" + b"\0" * (openai_speech.MAX_AUDIO_BYTES + 1))
    assert hub.client.portal.call(speak, "Hello.", engine) is None
    assert not list(tts.TEMP_DIR.glob(f"response_{engine}_*"))
    assert "openai_speech.post_audio" in inspect.getsource(tts.TTSEngine._hosted)
    assert all("httpx" not in inspect.getsource(getattr(tts.TTSEngine, f"_speak_{name}"))
               for name in ("xtts", "elevenlabs", "fish", "openai"))


def test_only_openai_gets_the_openai_key(hub, monkeypatch):
    posted = []

    async def post(url, *, headers=None, **more):
        posted.append((url, dict(headers or {})))
        return EDGE, ".mp3"

    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-key")
    with_server(hub)
    path = hub.client.portal.call(tts.TTSEngine()._speak_openai, "Hello.", "openai")
    assert hub.speech.asked[-1][2] is None
    tts.discard_clip(path)
    monkeypatch.setattr(openai_speech, "post_audio", post)
    settings_db.put_category("voice", {"speech_server_url": "https://api.openai.com/v1"})
    tts.discard_clip(hub.client.portal.call(tts.TTSEngine()._speak_openai, "Hello.", "openai:alloy"))
    assert posted == [("https://api.openai.com/v1/audio/speech", {"Authorization": "Bearer synthetic-key"})]
    monkeypatch.setenv("OPENAI_API_KEY", "")
    assert hub.client.portal.call(tts.TTSEngine()._speak_openai, "Hello.", "openai:alloy") is None and len(posted) == 1


@pytest.mark.parametrize("address, fine", [
    ("http://127.0.0.1:8880/v1", True), ("http://localhost:8880", True), ("http://192.168.1.5:8000/v1/", True),
    ("https://api.openai.com/v1", True), ("http://speech.lan/v1/audio/speech", True), ("", True),
    ("http://api.openai.com/v1", False), ("https://speech.example.com/v1", False), ("ftp://127.0.0.1/v1", False),
    ("http://me:pw@127.0.0.1/v1", False), ("http://127.0.0.1/v1?x=1", False), ("127.0.0.1:8880", False),
    ("https://api.openai.com.example.com/v1", False), ("http://127.0.0.1/../v1", False),
])
def test_the_speech_server_is_at_home_or_openai(hub, monkeypatch, address, fine):
    wrong = settings_db.validate_category("voice", {"speech_server_url": address})
    assert (wrong == []) is fine, wrong
    monkeypatch.setattr(lp, "_setting", lambda key, default: {"speech_server_url": address}.get(key, default))
    found = openai_speech.server()                       # also when it was written past the check
    assert (found is not None) is (fine and bool(address))
    if found:
        assert found.endpoint.endswith("/v1/audio/speech") and found.endpoint.count("/audio/speech") == 1
        assert found.here is any(name in address for name in ("127.0.0.1", "localhost"))


@helper_program_posix
def test_the_same_voice_answers_the_speaker_button_and_local_only_keeps_a_server_elsewhere_silent(hub, monkeypatch):
    with_server(hub)
    said = hub.client.post("/tts", json={"text": "Hello.", "lang": "ro"})
    assert (said.status_code, said.content, said.headers["content-type"]) == (200, SERVER, "audio/wav")
    caps = hub.client.get("/api/voice/capabilities").json()
    assert caps["providers"]["speech_server"] == {"set": True, "here": True, "official": False, "speaks": True}
    assert {"auto", "openai"} <= set(caps["voices"]) and hub.speech.url not in json.dumps(caps)
    settings_db.put_category("voice", {"speech_server_url": "http://192.168.9.9/v1", "local_only": True})

    async def never(url, **more):
        raise AssertionError(url)

    monkeypatch.setattr(openai_speech, "post_audio", never)
    assert hub.client.post("/tts", json={"text": "Hello.", "lang": "en"}).content == PIPER


# ── what is asked, what is kept ──────────────────────────────────────────────


@pytest.mark.parametrize("args, reason", [
    ({"text": 7}, "invalid_text"), ({"text": "x" * 1501}, "text_too_long"), ({"text": "& " * 700}, "text_too_long"),
    ({"text": "```\ncode\n```"}, "nothing_to_say"), ({"text": ""}, "nothing_to_say"),
    ({"voice": "../../etc"}, "invalid_voice"), ({"voice": ["a"]}, "invalid_voice"),
    ({"lang": "fr"}, "unsupported_lang"), ({"path": "/tmp/x"}, "unexpected_argument"),
    ({"voice": "somebody"}, "unknown_voice"),
    ({"text": "The key is sk-proj-" + "aB3dE5fG7h" * 5}, "text_holds_a_secret"),
])
def test_what_cannot_be_spoken_is_refused_by_name(hub, args, reason):
    before = hub.files()
    answer = hub.call(**{"text": "Hello.", **args})
    assert answer["ok"] is False and answer["reason"] == reason and answer.get("detail"), answer
    assert hub.files() == before and hub.edge == []


@helper_program_posix
def test_clips_made_at_once_are_two_files_and_the_oldest_go_past_the_limit(hub, monkeypatch):
    import asyncio

    from agents.core import orchestrator
    from agents.core.commands import Principal

    async def both():
        token = orchestrator._turn_principal.set(Principal(channel="web", admin=True))
        try:
            call = {"tool": TOOL, "args": {"text": "The same words.", "lang": "en"}}
            return await asyncio.gather(*(hub.api.orch.tool_rpc.handle(call, actor="jarvis") for _ in range(2)))
        finally:
            orchestrator._turn_principal.reset(token)

    first, second = (answer["result"] for answer in hub.client.portal.call(both))
    assert first["artifact_id"] != second["artifact_id"] and hub.saved(first) == hub.saved(second) == PIPER
    other = hub.root / "data" / "media" / "generated" / "picture.png"
    other.write_bytes(b"png")
    picture = hub.catalog.add(kind="image", prompt="", path=str(other), now=1.0)
    monkeypatch.setattr(clip_tool, "MAX_CLIPS", 2)
    third = hub.call(lang="en")
    assert len(hub.rows()) == 2 and hub.saved(third) == PIPER and third["artifact_id"] in {row["id"] for row in hub.rows()}
    assert other.exists() and hub.catalog.get(picture["id"]), "only clips of this tool go"
    assert len([name for name in hub.files() if name.startswith("md-")]) == 2


def test_an_install_that_already_has_a_voice_keeps_it(hub):
    settings_db.put_category("voice", {"tts_voice": "en-GB-RyanNeural"})
    settings_db.init_db()
    assert settings_db.get_value("voice", "tts_voice") == "en-GB-RyanNeural"


def test_the_languages_are_the_ones_the_engine_has(hub):
    assert set(clip_tool.LANGS) == set(tts.TTSEngine.VOICE_MAP)
