"""H316: a question from Nerva works as shipped, in the turn that asks it, wherever that turn began.

One booted hub serves the file, on a settings store nobody touched except for the one switch that
lets a model use tools at all (``llm.tool_loop_enabled``). The model is a scripted server; the questions,
the waiting, the answers over HTTP and the spoken turn are the hub's own.
"""
from __future__ import annotations

import json
import os
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, settings_db, settings_migrate
from agents.core.channels import pending_input_runtime
from agents.core.channels.pending_input_runtime import spoken_answer
from agents.core.channels.session_lifecycle import RESET_ACK
from agents.core.memory import session_index
from agents.core.security import anchor
from tests.test_h011_rollback_conversation import context  # noqa: F401
from tests.test_h066_chat_edit_permission import Model
from tests.test_session_command_runtime import command_host, message

OWNER, USER = {"X-Admin-Token": "h316-owner"}, {"X-User-Token": "h316-user"}
SOON = 20
QUESTION = {"question": "Which city?", "choices": ["Cluj", "Iasi"]}


class Hub:
    def __init__(self, client, orch, model):
        self.client, self.orch, self.model = client, orch, model

    def asks(self, args, times=1):
        """The model calls ``clarify`` *times* times in its next turn, then ends it."""
        self.model.requests.clear()
        self.model.script[:] = [{"tool_calls": [{"id": f"q{n}", "type": "function", "function": {
            "name": "clarify", "arguments": json.dumps(args)}}]} for n in range(times)]

    def steps(self):
        """What the model was sent in each step of the turn in which it may use tools."""
        return [body for body in self.model.requests if body.get("tools")]

    def told(self):
        """What the tool answered the model, one text for each call."""
        return [row["content"] for row in self.steps()[-1]["messages"] if row["role"] == "tool"]

    def offered(self):
        return {tool["function"]["name"] for tool in self.steps()[-1]["tools"]}


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    from agents import web

    before, home, model = dict(os.environ), tmp_path_factory.mktemp("h316"), Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {"JARVIS_HOME": str(home / "data"), "JARVIS_ADMIN_TOKEN": "h316-owner",
                            "JARVIS_USER_TOKEN": "h316-user", "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "",
                            "JARVIS_LM_STUDIO_URL": model.url,
                            "ANTHROPIC_API_KEY": "", "JARVIS_KEY_DIR": str(home / "keys")}.items():
            patch.setenv(name, value)
        patch.setattr(web, "ADMIN_TOKEN", "h316-owner")
        patch.setattr(web, "USER_TOKEN", "h316-user")
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        patch.setattr(anchor.IntentLog.__init__, "__defaults__", (home / "intent_log.json", None))
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        with TestClient(web.app) as client:
            yield Hub(client, web.orch, model)
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def hub(booted, monkeypatch):
    from agents import web
    from agents.core.routers._deps import user_guard

    for guard in (web._user_guard, user_guard):          # the real door: a guest gets a guest's conversation
        monkeypatch.delitem(web.app.dependency_overrides, guard, raising=False)
    booted.asks(QUESTION)
    yield booted
    assert not booted.orch._pending_input_service().inputs._active, "a question outlived its turn"


class Turn(threading.Thread):
    """``POST /chat`` on its own thread, as a client that waits for the reply sends it."""

    def __init__(self, hub, headers=OWNER, **body):
        super().__init__(daemon=True)
        self.hub, self.headers, self.body, self.reply = hub, headers, body, None
        self.start()

    def run(self):
        self.reply = self.hub.client.post("/chat", headers=self.headers,
                                          json={"message": "book a room in that city", **self.body})

    def question(self):
        end = time.monotonic() + SOON
        while time.monotonic() < end and self.is_alive():
            rows = self.hub.client.get("/chat/pending", headers=self.headers).json()["questions"]
            if rows:
                return rows[0]
            time.sleep(0.02)
        raise AssertionError(f"the turn asked nothing: {self.reply and self.reply.text}")

    def end(self):
        self.join(SOON)
        assert not self.is_alive(), "the turn still waits"
        assert self.reply.status_code == 200, self.reply.text
        return "\n".join(self.hub.told())


def answer(hub, prompt_id, headers=OWNER, **body):
    return hub.client.post(f"/chat/pending/{prompt_id}/answer", headers=headers, json=body).status_code


# ── over HTTP: the HUD, `nerva chat`, any client that reads its questions ────────


def test_a_fresh_install_asks_and_the_answer_goes_to_the_turn_and_the_person_that_asked(hub):
    assert settings_db.get_value("channels", "pending_inputs_enabled") is True
    turn = Turn(hub)
    question = turn.question()
    assert (question["question"], question["choices"]) == ("Which city?", ["Cluj (Recommended)", "Iasi"])
    assert hub.client.get("/chat/pending", headers=USER).json()["questions"] == []     # someone else's token
    assert answer(hub, question["id"], USER, answer="1") == 404
    assert answer(hub, question["id"], answer="7") == 422 and turn.is_alive()          # no such choice: it still waits
    assert answer(hub, question["id"], answer="2") == 200
    assert '"user_response": "Iasi"' in turn.end()
    assert len(hub.steps()) == 2                                                       # one turn, two model steps
    assert answer(hub, question["id"], answer="1") == 404                              # answered once


def test_the_owner_cannot_answer_for_a_guest_either(hub):
    settings_db.put_category("llm", {"guest_tools": ["echo", "time", "clarify"]})      # the owner lets guests be asked
    hub.orch.load_runtime_settings()
    try:
        turn = Turn(hub, USER)
        theirs = turn.question()
        assert answer(hub, theirs["id"], OWNER, answer="1") == 404
        assert answer(hub, theirs["id"], USER, other=True, answer="Oradea") == 200
        assert '"user_response": "Oradea"' in turn.end()
    finally:
        settings_db.put_category("llm", {"guest_tools": ["echo", "time", "todo"]})
        hub.orch.load_runtime_settings()


def test_nobody_answers_in_time_and_the_turn_goes_on_without_the_answer(hub, monkeypatch):
    monkeypatch.setitem(hub.orch._runtime_settings, "agents.clarify_timeout_seconds", 0.8)
    hub.asks({"questions": [{"id": "city", **QUESTION}, {"id": "day", "question": "Which day?"}]})
    turn = Turn(hub)
    first = turn.question()
    assert answer(hub, first["id"], answer="1") == 200
    late = None
    while turn.is_alive() and (late is None or late["id"] == first["id"]):
        late = next(iter(hub.client.get("/chat/pending", headers=OWNER).json()["questions"]), late)
    said = turn.end()
    assert '"timed_out": true' in said and '"user_response": "Cluj"' in said           # what was answered is kept
    assert "clarify_cancelled_or_timed_out" in said
    assert late["question"] == "Which day?" and answer(hub, late["id"], answer="Monday") == 404


def test_a_client_that_never_reads_its_questions_is_waited_for_once_and_briefly(hub, monkeypatch):
    monkeypatch.setattr(pending_input_runtime, "UNREAD_SECONDS", 0.6)
    hub.asks(QUESTION, times=3)
    began = time.monotonic()
    Turn(hub).end()
    first, second, third = hub.told()
    assert "prompt_delivery_failed" in first
    assert "clarify_context_unavailable" in second and "clarify_context_unavailable" in third   # both at once
    assert time.monotonic() - began < 10


@pytest.mark.parametrize("named", [False, True])
def test_a_streaming_client_that_drops_the_question_is_waited_for_once(hub, monkeypatch, named):
    """An older page and the phone app know no ``clarify`` event; the desktop names its turn, and
    there the question stays for as long as the owner's setting says."""
    monkeypatch.setattr(pending_input_runtime, "UNSHOWN_SECONDS", 0.5)
    monkeypatch.setitem(hub.orch._runtime_settings, "agents.clarify_timeout_seconds", 1.5)
    hub.asks(QUESTION, times=2)
    began = time.monotonic()
    got = hub.client.post("/chat/stream", json={"message": "book a room"},
                          headers={**OWNER, **({"X-Nerva-Turn-Id": "a" * 32} if named else {})})
    first, second = hub.told()
    assert got.text.count('"type": "clarify"') == (2 if named else 1)
    assert "clarify_cancelled_or_timed_out" in first
    assert ("clarify_cancelled_or_timed_out" if named else "clarify_context_unavailable") in second
    assert (time.monotonic() - began >= 3) is named


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
def test_a_client_that_says_it_cannot_show_a_question_is_not_waited_for(hub, path):
    got = hub.client.post(path, headers={**OWNER, "X-Nerva-Pending": "none"}, json={"message": "book a room"})
    assert got.status_code == 200 and "clarify_context_unavailable" in hub.told()[0]


def test_the_command_line_says_so_for_a_script():
    import io

    from agents.cli.client import HubClient
    from agents.cli.nerva import Context, main

    sent = []

    class Script(HubClient):
        def _bytes(self, method, path, body, *, timeout, headers, limit=None):
            sent.append((path, dict(headers or {})))
            return b'{"reply": "ok"}'

    ctx = Context(environ={}, client_factory=lambda _env: Script("http://127.0.0.1:9"), out=io.StringIO(),
                  err=io.StringIO(), inp=io.StringIO(""))
    main(["chat", "hello"], context=ctx)
    assert ("/chat", {"X-Nerva-Pending": "none"}) in sent


def test_the_owner_switches_questions_off_and_on_while_the_hub_runs(hub):
    def switch(on):
        got = hub.client.put("/api/admin/settings/channels", headers=OWNER,
                             json={"values": {"pending_inputs_enabled": on}})
        assert got.status_code == 200, got.text

    try:
        switch(False)
        hub.asks(QUESTION, times=0)
        Turn(hub).end()
        assert "time" in hub.offered() and not hub.offered() & {"clarify", "request_secret"}
    finally:
        switch(True)
    hub.asks(QUESTION)
    turn = Turn(hub)
    assert answer(hub, turn.question()["id"], cancel=True) == 200
    assert "clarify_cancelled_or_timed_out" in turn.end()


# ── at the hub's own microphone ─────────────────────────────────────────────────


@pytest.fixture
def room(hub, monkeypatch):
    """The voice channel and its pipeline; the devices, the speech model and the voice are stand-ins."""
    from agents.core.channels.voice import VoiceChannel
    from agents.core.voice.pipeline import VoicePipeline

    said, words = [], ["book a room"]
    channel = hub.orch.channels.get("voice") or VoiceChannel(handler=hub.orch.gateway.route)

    async def make():
        return VoicePipeline(on_transcription=channel.handle_transcription)

    pipeline = hub.client.portal.call(make)
    pipeline._running = True

    async def speak(text, **_kwargs):
        said.append(text)
        return "clip"

    async def play(_path):
        return True

    async def record():
        return "recording"

    async def transcribe(_clip, **_kwargs):
        return words.pop(0) if words else "[silence]"

    monkeypatch.setattr(channel, "pipeline", pipeline)
    monkeypatch.setattr(pipeline, "tts", SimpleNamespace(speak=speak))
    monkeypatch.setattr(pipeline, "stt", SimpleNamespace(transcribe_async=transcribe))
    monkeypatch.setattr(pipeline, "_play_audio", play)
    monkeypatch.setattr(pipeline, "_record_audio", record)

    def talk():
        """The wake word, and everything that follows from it; what the tool answered the model."""
        hub.client.portal.call(pipeline._capture_and_process, "nerva")
        assert said[-1] == "done"                        # and the turn's own answer was spoken
        return hub.told()[0]

    return SimpleNamespace(talk=talk, said=said, questions=lambda: [text for text in said if text != "done"], words=words, pipeline=pipeline)


def test_a_spoken_turn_asks_aloud_and_the_next_words_answer_it(room):
    room.words.append("The second one.")
    assert '"user_response": "Iasi"' in room.talk()
    assert room.questions() == ["Which city?\n1. Cluj (Recommended)\n2. Iasi"]


def test_silence_is_asked_once_more_and_then_the_spoken_turn_goes_on(room):
    assert "clarify_cancelled_or_timed_out" in room.talk()
    first, again = room.questions()
    assert first == again


def test_a_wake_word_inside_the_answer_starts_no_second_turn(room, monkeypatch):
    started, transcribe = [], room.pipeline.stt.transcribe_async

    async def answering(clip, **kwargs):
        if room.said:                                    # the question was asked: this is its answer
            monkeypatch.setattr(room.pipeline, "_capture_and_process", started.append)
            room.pipeline._on_wake_word("jarvis")
        return await transcribe(clip, **kwargs)

    room.pipeline.stt.transcribe_async = answering
    room.words.append("Cluj")
    assert '"user_response": "Cluj"' in room.talk() and started == []


def test_a_microphone_that_was_given_away_ends_the_question(room, monkeypatch):
    async def given_away():
        room.pipeline._running = False
        return "recording"

    async def first():
        monkeypatch.setattr(room.pipeline, "_record_audio", given_away)
        return "recording"

    monkeypatch.setattr(room.pipeline, "_record_audio", first)
    room.words.append("Cluj")
    said = room.talk()
    assert '"user_response"' not in said and '"ok": false' in said


def test_a_key_is_never_asked_for_aloud(hub, room):
    async def ask():
        with pending_input_runtime.spoken_at(room.pipeline):
            service = hub.orch._pending_input_service()
            from agents.core.channels.session import SessionSource

            with service.bind(SessionSource(channel="voice"), {}):
                service._declared_secret_name = lambda _name: True
                try:
                    return await service.request_secret({"name": "WEATHER_API_KEY"})
                finally:
                    del service._declared_secret_name

    assert hub.client.portal.call(ask) == {"ok": False, "reason": "secret_prompt_unavailable_here"}
    assert room.said == []


@pytest.mark.parametrize("words, several, answer_", [
    ("Two.", False, "Iasi"), ("option one", False, "Cluj"), ("a doua", False, "Iasi"), ("varianta unu", False, "Cluj"),
    ("iasi", False, "Iasi"), ("Neither, take Oradea.", False, "Neither, take Oradea"), ("seven", False, "seven"),
    ("one and two", True, ["Cluj", "Iasi"]), ("Iasi și Cluj", True, ["Iasi", "Cluj"]), ("the first", True, ["Cluj"]),
    ("both of them", True, "both of them")])
def test_what_people_say_names_a_choice_or_stays_their_own_words(words, several, answer_):
    assert spoken_answer(words, ("Cluj (Recommended)", "Iasi"), several) == answer_


@pytest.mark.parametrize("words, choices, several, answer_", [
    ("Two.", ("2 people (Recommended)", "4 people"), False, "2 people"),
    ("2", ("2 (Recommended)", "3", "4"), False, "2"), ("four", ("2 (Recommended)", "3", "4"), False, "4"),
    ("două", ("Patru (Recommended)", "Două"), False, "Două"), ("two and three", ("2 (Recommended)", "3", "4"), True, ["2", "3"]),
    ("one", ("2 people (Recommended)", "4 people"), False, "one"),                 # neither: the model reads the word
    ("one", ("1 bag today (Recommended)", "1 bag tomorrow"), False, "one"),        # both
    ("the second one", ("2 people (Recommended)", "4 people"), False, "4 people"),
    ("second", ("2 people (Recommended)", "4 people"), False, "4 people"),
    ("option two", ("2 people (Recommended)", "4 people"), False, "4 people")])
def test_a_number_the_choices_speak_of_is_no_place_in_the_list(words, choices, several, answer_):
    assert spoken_answer(words, choices, several) == answer_


@pytest.mark.parametrize("choices, words, told", [
    (["Cluj", "Iasi"], "Cancel.", '"reason": "clarify_cancelled_or_timed_out"'),
    (["Keep the booking", "Cancel"], "Cancel.", '"user_response": "Cancel"'),
    (["Keep the booking", "Cancel"], "the second one", '"user_response": "Cancel"'),
    (["Keep the server", "Stop"], "Stop.", '"user_response": "Stop"')])
def test_cancel_ends_the_question_unless_it_is_one_of_its_choices(hub, room, choices, words, told):
    hub.asks({"question": "Which?", "choices": choices})
    room.words.append(words)
    assert told in room.talk() and len(room.questions()) == 1


# ── a store from an earlier version ─────────────────────────────────────────────


def _store(tmp_path, monkeypatch, questions):
    """A settings store as the version before this one left it."""
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    settings_db.init_db(force=True)
    conn = settings_db.get_conn()
    with conn:
        conn.execute("DELETE FROM settings WHERE category='channels' AND key='confirm_conversation_changes'")
        conn.execute("DELETE FROM settings_migrations WHERE name='channels.pending_inputs_enabled+on'")
        conn.execute("UPDATE settings SET value=? WHERE category='channels' AND key='pending_inputs_enabled'",
                     (json.dumps(questions),))
    conn.close()


def _switches():
    return tuple(settings_db.get_value("channels", key) for key in ("pending_inputs_enabled", "confirm_conversation_changes"))


@pytest.mark.parametrize("questions, after", [(False, (True, False)), (True, (True, True))])
@pytest.mark.parametrize("by", ["boot", "nerva config migrate"])
def test_an_older_store_gets_questions_once_and_keeps_how_new_behaves(tmp_path, monkeypatch, questions, after, by):
    _store(tmp_path, monkeypatch, questions)
    planned = {change.setting: change.after for change in settings_migrate.plan()}
    assert planned["channels.confirm_conversation_changes"] is questions
    if by == "boot":
        settings_db.init_db()
    else:
        settings_migrate.apply(settings_migrate.plan())
    assert _switches() == after
    settings_db.put_category("channels", {"pending_inputs_enabled": False})
    settings_db.init_db()
    assert _switches() == (False, after[1])                          # the owner's later choice is kept


@pytest.mark.asyncio
@pytest.mark.parametrize("ask_first", [False, True])
async def test_new_in_telegram_asks_first_only_when_the_owner_wants_that(tmp_path, context, ask_first):  # noqa: F811
    orch, captured, gateway, ready, _pairing, _base = command_host(tmp_path, context)
    orch._runtime_settings["channels.confirm_conversation_changes"] = ask_first
    try:
        await message(gateway, "keep")
        import asyncio

        turn = asyncio.create_task(message(gateway, "/new"))
        if ask_first:
            await asyncio.wait_for(ready.wait(), SOON)
            assert not turn.done()
            await message(gateway, "/approve")
        assert (await asyncio.wait_for(turn, SOON)).startswith(RESET_ACK)
        assert ready.is_set() is ask_first and captured["model_texts"] == ["keep"]
    finally:
        orch._pending_input_service().close()
