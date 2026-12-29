"""H534 — the room somebody speaks in is where the answer is heard.

The hub starts as it ships. The owner switches room satellites on and pairs them over HTTP, and the program
that ships for them (``scripts/room_satellite.py``) asks over the real port with a recording. The model, the
two speech engines and the microphone are stand-ins.
"""

from __future__ import annotations

import asyncio
import io
import math
import socket
import struct
import time
import wave
from types import SimpleNamespace

import pytest

from agents.core import settings_db
from agents.core.channels.inbound_voice import InboundVoiceReader
from agents.core.channels.spoken_reply import SpokenReply
from agents.core.voice import room_voice
from tests.golden_harness import FAKE_MODEL, FakeBackend
from tests.support.room_satellites import (
    client_program,
    free_port,
    open_port,
    pair,
    satellite,
    until,
)

OWNER, USER = {"X-Admin-Token": "rooms-owner"}, {"X-User-Token": "rooms-user"}


def tone(hz: int, seconds: float = 0.2, rate: int = 16_000) -> bytes:
    return b"".join(struct.pack("<h", int(9000 * math.sin(2 * math.pi * hz * n / rate)))
                    for n in range(int(seconds * rate)))


def wav(pcm: bytes, rate: int = 16_000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(rate)
        clip.writeframes(pcm)
    return out.getvalue()


def samples(path) -> bytes:
    with wave.open(str(path)) as clip:
        return clip.readframes(clip.getnframes())


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    from fastapi.testclient import TestClient

    from agents import web

    folder, patch = tmp_path_factory.mktemp("rooms"), pytest.MonkeyPatch()
    patch.setattr(settings_db, "DB_PATH", folder / "settings.db")
    patch.setattr(settings_db, "_initialized", False)
    patch.setattr(settings_db, "_wal_set", False)
    patch.setenv("JARVIS_HOME", str(folder))
    patch.setenv("JARVIS_LLM_WARMUP", "0")
    patch.setattr(web, "ADMIN_TOKEN", "")
    patch.setattr(room_voice, "LOOK_SECONDS", 0.05)
    try:
        settings_db.put_category("channels", {"rate_limit": 600})
        with TestClient(web.app) as client:
            yield SimpleNamespace(client=client, orch=web.orch)
    finally:
        patch.undo()


@pytest.fixture
def rooms(app, monkeypatch, tmp_path):
    """The hub with the real guards, off as shipped, with nobody paired."""
    from agents import web
    from agents.core.routers._deps import user_guard

    for guard in (user_guard, web._user_guard):
        web.app.dependency_overrides.pop(guard, None)
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER["X-Admin-Token"])
    monkeypatch.setattr(web, "USER_TOKEN", USER["X-User-Token"])
    service, model = web.app.state.room_voice, FakeBackend(reply="It is ten past four.")
    told, heard = [], []

    async def listen(audio, _language):
        heard.append(audio)
        return "what time is it"

    async def speak(text, _lang):
        told.append(text)
        path = tmp_path / f"clip-{len(told)}.wav"
        path.write_bytes(wav(tone(300 + 100 * len(told))))
        return str(path)

    monkeypatch.setattr(service, "_reader", InboundVoiceReader(transcribe=listen, available=True))
    monkeypatch.setattr(service, "_spoken", SpokenReply(synthesize=speak, available=True, backend="stand-in"))
    router = app.orch.llm_router
    router._backend, router._backend_name, router._detected_model = model, "fake-local", FAKE_MODEL
    router._local_model, router._local_available = FAKE_MODEL, True
    router._ollama_available = router._cloud_available = router._claude_available = False
    hub = SimpleNamespace(client=app.client, orch=app.orch, service=service, model=model, told=told, heard=heard,
                          port=free_port(), folder=tmp_path)
    hub.on = lambda **voice: (open_port(app.client, OWNER, hub.port, **voice), until(lambda: service.state != "off"))
    hub.pair = lambda name, room, **how: pair(app.client, OWNER, name, room, **how)
    hub.asks = lambda name, key, *question: satellite(tmp_path, hub.port, name, key, *question)
    hub.status = lambda: app.client.get("/api/voice/wyoming").json()
    room_voice.LAST_SPOKEN.forget()
    yield hub
    for row in service.satellites():
        service.unpair(row["id"])
    settings_db.put_category("voice", {"wyoming_enabled": False, "wyoming_host": "127.0.0.1", "local_only": False})
    until(lambda: service.state == "off")


def refused(port) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    except OSError:
        return True
    return False


# ── the answer is heard in the room it was asked in ──────────────────────────


def test_a_spoken_question_is_answered_aloud_in_the_room_it_was_asked_in_and_in_no_other(rooms, capsys):
    kitchen, attic = rooms.pair("kitchen", "Kitchen"), rooms.pair("attic", "Attic")
    rooms.on()
    listening = client_program().Hub("127.0.0.1", rooms.port, "attic", attic)      # in the other room, waiting
    question, answer = rooms.folder / "question.wav", rooms.folder / "answer.wav"
    question.write_bytes(wav(tone(440, 0.35)))
    assert rooms.asks("kitchen", kitchen, "--wav", str(question), "--save", str(answer)) == 0
    assert "You:    what time is it" in (said := capsys.readouterr().out) and "Nerva:  It is ten past four." in said
    [recording] = rooms.heard
    with wave.open(io.BytesIO(recording)) as clip:
        assert clip.readframes(clip.getnframes()) == tone(440, 0.35), "the hub heard what the microphone heard"
    assert "what time is it" in rooms.model.calls[-1]["prompt"]
    assert rooms.told == ["It is ten past four."] and samples(answer) == tone(400)
    listening._socket.settimeout(0.2)
    with pytest.raises(TimeoutError):
        listening.read()
    listening.close()
    rows = {row["id"]: row for row in rooms.service.satellites()}
    assert rows["kitchen"]["last"]["said"] == "spoken" and rows["attic"]["last"] is None


def test_each_room_has_a_conversation_of_its_own_with_a_guests_rights(rooms, monkeypatch):
    from agents.core.action_origin import current_action_origin
    from agents.core.orchestrator import current_principal

    seen = []
    keys = {name: rooms.pair(name, name) for name in ("kitchen", "attic")}
    rooms.on()

    async def turn(text, channel, *_args):
        who = current_principal()
        seen.append((rooms.orch.session_id, channel, who.admin, who.audience, current_action_origin()))
        return "Yes."

    monkeypatch.setattr(rooms.orch, "_handle_input", turn)
    for name in ("kitchen", "attic", "kitchen"):
        assert rooms.asks(name, keys[name], "--ask", "are you there", "--save", str(rooms.folder / "a.wav")) == 0
    assert {row[1:] for row in seen} == {("satellite", False, "room", "inbound")}
    assert seen[0][0] == seen[2][0] != seen[1][0]


def test_a_long_answer_is_heard_to_its_end(rooms, monkeypatch):
    key = rooms.pair("kitchen", "Kitchen")
    monkeypatch.setattr(rooms.service._spoken, "max_chars", 40)
    rooms.model.reply = "The harbour is open again. The lighthouse is not. The ferry leaves at noon."
    rooms.on()
    assert rooms.asks("kitchen", key, "--ask", "news", "--save", str(rooms.folder / "a.wav")) == 0
    assert len(rooms.told) == 3
    assert samples(rooms.folder / "a.wav") == tone(400) + tone(500) + tone(600)


# ── consent ──────────────────────────────────────────────────────────────────


def test_no_port_is_open_before_the_owner_switches_it_on_and_pairs_somebody(rooms, monkeypatch):
    key = rooms.pair("kitchen", "Kitchen")
    assert rooms.status()["state"] == "off" and refused(rooms.port)
    rooms.service.unpair("kitchen")
    rooms.on()
    until(lambda: rooms.status()["state"] == "nothing_paired")
    assert refused(rooms.port) and rooms.status()["reachable"] is False
    key = rooms.pair("kitchen", "Kitchen")
    status = rooms.status()
    assert (status["state"], status["listening"], status["reachable"], status["note"]) == ("listening", True, True, "")

    held = client_program().Hub("127.0.0.1", rooms.port, "kitchen", key)
    settings_db.put_category("voice", {"wyoming_enabled": False})
    until(lambda: rooms.status()["state"] == "off")
    with pytest.raises((client_program().Refused, ConnectionError)):
        held.read()
    assert refused(rooms.port)


def test_the_emergency_stop_and_safe_mode_close_it(rooms, monkeypatch):
    from agents.core import estop, safe_mode

    rooms.pair("kitchen", "Kitchen")
    rooms.on()
    until(lambda: rooms.service.state == "listening")
    for module, name, state in ((estop, "is_engaged", "emergency_stop"), (safe_mode, "enabled", "safe_mode")):
        with monkeypatch.context() as stop:
            stop.setattr(module, name, lambda: True)
            until(lambda wanted=state: rooms.service.state == wanted)
            assert refused(rooms.port)
        until(lambda: rooms.service.state == "listening")


@pytest.mark.parametrize("address", ["0.0.0.0", "8.8.8.8", "::", "myhost", "", "192.168.1.20/24"])
def test_only_a_private_address_can_be_opened(rooms, address):
    answer = rooms.client.put("/api/admin/settings/voice", headers=OWNER, json={"values": {"wyoming_host": address}})
    assert answer.status_code >= 400 or answer.json().get("errors"), answer.text
    assert settings_db.get_value("voice", "wyoming_host", "") == "127.0.0.1"


def test_a_port_somebody_else_has_is_named_and_the_hub_goes_on(rooms):
    rooms.pair("kitchen", "Kitchen")
    with socket.create_server(("127.0.0.1", rooms.port)):
        rooms.on()
        until(lambda: rooms.service.state == "port_in_use")
        assert "Another program" in rooms.status()["note"] and rooms.status()["reachable"] is False
        assert rooms.client.get("/healthz").status_code == 200
    until(lambda: rooms.service.state == "listening")


# ── who gets in ──────────────────────────────────────────────────────────────


def test_an_unpaired_satellite_is_dropped_now_and_stays_out_after_a_restart(rooms, capsys):
    from agents.core.satellite_hub import SatelliteHub

    key, _other = rooms.pair("kitchen", "Kitchen"), rooms.pair("attic", "Attic")
    rooms.on()
    held = client_program().Hub("127.0.0.1", rooms.port, "kitchen", key)
    assert rooms.client.delete("/api/voice/rooms/kitchen", headers=OWNER).status_code == 200
    with pytest.raises((client_program().Refused, ConnectionError)):
        held.read()
    assert rooms.asks("kitchen", key, "--ask", "hello") == 1
    assert "knows no satellite of this name" in capsys.readouterr().err
    restarted = SatelliteHub()
    room_voice.RoomVoice(restarted, None, store=room_voice.PairedSatellites(rooms.service._store.path))
    assert set(restarted._pairings) == {"attic"}
    assert rooms.told == []


def test_a_satellite_unpaired_while_it_waits_hears_nothing(rooms, monkeypatch, capsys):
    key, _other = rooms.pair("kitchen", "Kitchen"), rooms.pair("attic", "Attic")
    rooms.on()

    async def turn(_text, _channel, *_args):
        rooms.service.unpair("kitchen")
        return "The code of the door is 4711."

    monkeypatch.setattr(rooms.orch, "_handle_input", turn)
    assert rooms.asks("kitchen", key, "--ask", "the code?") == 1
    assert "4711" not in capsys.readouterr().out and rooms.told == []


def test_a_wrong_key_an_old_question_and_another_address_are_refused(rooms, capsys):
    key = rooms.pair("kitchen", "Kitchen")
    away = rooms.pair("attic", "Attic", address="192.168.1.41")
    again = rooms.pair("kitchen", "Kitchen")
    rooms.on()
    for name, used, says in (("kitchen", key, "refused this key"), ("attic", away, "at another address")):
        assert rooms.asks(name, used, "--ask", "hello") == 1
        assert says in capsys.readouterr().err
    program = client_program()
    first = program.Hub("127.0.0.1", rooms.port, "kitchen", again)
    first.close()
    sent = {"satellite_id": "kitchen", "credential": again, "nonce": "n" * 16, "timestamp": time.time()}
    replies = []
    for _ in range(2):
        raw = object.__new__(program.Hub)
        raw._socket = socket.create_connection(("127.0.0.1", rooms.port), timeout=5)
        raw._lines = raw._socket.makefile("rb")
        raw.send("satellite-auth", sent)
        replies.append(raw.read()[:2])
        raw.close()
    assert replies == [("satellite-auth-ok", {"satellite_id": "kitchen"}),
                       ("satellite-auth-refused", {"reason": "replayed_nonce"})]


def test_a_stranger_on_the_port_reaches_no_engine_and_no_model(rooms, monkeypatch, caplog):
    from agents.core.voice import wyoming

    rooms.pair("kitchen", "Kitchen")
    rooms.on()
    monkeypatch.setattr(wyoming, "AUTH_SECONDS", 0.3)
    raw = object.__new__(client_program().Hub)

    def connect():
        raw._socket = socket.create_connection(("127.0.0.1", rooms.port), timeout=5)
        raw._lines = raw._socket.makefile("rb")

    connect()
    raw.send("audio-start", {"rate": 16000, "width": 2, "channels": 1})
    raw.send("audio-chunk", {}, b"\0" * 3200)
    raw.send("audio-stop")
    raw.send("transcript", {"text": "hello"})
    assert [raw.read()[:2] for _ in range(2)] == [("voice-context-refused", {"reason": "authentication_required"})] * 2
    assert raw._lines.read(1) == b"", "somebody who does not say who he is, is put out"
    for junk in (b"x" * 200_000 + b"\n", b"[1]\n", b'{"type":"x","payload_length":99999999}\n',
                 b'{"data":' + b"[" * 16_000 + b"\n"):
        connect()
        raw._socket.sendall(junk)
        with pytest.raises((client_program().Refused, ConnectionError)):
            raw.read()
    assert rooms.heard == [] and rooms.model.calls == []
    assert "Unhandled exception" not in caplog.text
    monkeypatch.setattr(rooms.service._wyoming, "_max_connections", 1)
    first = socket.create_connection(("127.0.0.1", rooms.port))
    until(lambda: len(rooms.service._wyoming._open) == 1)
    second = socket.create_connection(("127.0.0.1", rooms.port), timeout=5)
    assert second.recv(1) == b""
    first.close()
    second.close()


def test_a_stranger_who_keeps_talking_is_put_out_in_time(rooms, monkeypatch):
    """Else a handful of them hold every place, and no paired satellite gets in."""
    from agents.core.voice import wyoming

    key = rooms.pair("kitchen", "Kitchen")
    rooms.on()
    held = client_program().Hub("127.0.0.1", rooms.port, "kitchen", key)
    monkeypatch.setattr(wyoming, "AUTH_SECONDS", 0.4)
    raw = object.__new__(client_program().Hub)
    raw._socket = socket.create_connection(("127.0.0.1", rooms.port), timeout=5)
    raw._lines = raw._socket.makefile("rb")

    def put_out():
        time.sleep(0.05)
        try:
            raw.send("ping")
            return raw._lines.readline() == b""
        except ConnectionError:
            return True

    until(put_out, 3.0)
    raw.close()
    held.send("ping")
    assert held.read()[0] == "pong", "a paired one stays"
    held.close()


def test_only_the_owner_pairs_and_the_key_is_shown_once(rooms):
    body = {"id": "kitchen", "room": "Kitchen", "address": "127.0.0.1"}
    for headers in ({}, USER):
        assert rooms.client.post("/api/voice/rooms", headers=headers, json=body).status_code in (401, 403)
        assert rooms.client.get("/api/voice/rooms", headers=headers).status_code in (401, 403)
        assert rooms.client.delete("/api/voice/rooms/kitchen", headers=headers).status_code in (401, 403)
    key = rooms.pair("kitchen", "Kitchen", speaks=False)
    listed = rooms.client.get("/api/voice/rooms", headers=OWNER).text
    assert key not in listed and "digest" not in listed
    assert key not in rooms.service._store.path.read_text(encoding="utf-8")
    assert "Kitchen" not in rooms.client.get("/api/voice/wyoming").text
    # A guest's page of microphones neither ends nor rewrites it.
    assert rooms.client.delete("/api/satellites/kitchen", headers=USER).status_code == 409
    assert rooms.client.post("/api/satellites/register", headers=USER, json={"satellite_id": "kitchen"}).status_code == 409
    assert rooms.service.is_paired("kitchen")


@pytest.mark.parametrize("wrong", [{"id": "Kit chen"}, {"room": "  "}, {"address": "8.8.8.8"}, {"address": "kitchen.local"},
                                   {"days": 0}, {"speaks": "yes"}])
def test_a_pairing_that_cannot_work_is_refused(rooms, wrong):
    body = {"id": "kitchen", "room": "Kitchen", "address": "127.0.0.1", **wrong}
    assert rooms.client.post("/api/voice/rooms", headers=OWNER, json=body).status_code == 422
    assert rooms.service.satellites() == []


# ── when it stays text ───────────────────────────────────────────────────────


def test_a_room_that_may_not_speak_gets_the_words_only(rooms, capsys):
    key = rooms.pair("office", "Office", speaks=False)
    rooms.on()
    assert rooms.asks("office", key, "--ask", "what time is it") == 0
    said = capsys.readouterr().out
    assert "It is ten past four." in said and "not said aloud" in said and rooms.told == []


@pytest.mark.parametrize("local", [False, True])
def test_the_words_of_a_private_agent_go_to_no_speech_service(rooms, monkeypatch, local, capsys):
    from agents.core.turn_outcome import record_agent_observation

    key = rooms.pair("kitchen", "Kitchen")
    rooms.on()
    settings_db.put_category("voice", {"local_only": local})

    async def turn(_text, _channel, *_args):
        record_agent_observation("frigga", "answered")
        return "You slept six hours."

    monkeypatch.setattr(rooms.orch, "_handle_input", turn)
    assert rooms.asks("kitchen", key, "--ask", "how did I sleep", "--save", str(rooms.folder / "a.wav")) == 0
    assert (rooms.told == ["You slept six hours."]) is local
    assert ("a private agent answered" in capsys.readouterr().out) is not local


def test_another_question_of_the_same_satellite_does_not_lend_its_agent(rooms, monkeypatch, capsys):
    """Two questions at once from one satellite: the private one waits while the other is answered."""
    import threading

    from agents.core.turn_outcome import record_agent_observation

    key = rooms.pair("kitchen", "Kitchen")
    rooms.on()
    answered, spoken, private = threading.Event(), threading.Event(), "You slept six hours."

    async def turn(text, _channel, *_args):
        record_agent_observation("frigga" if text == "private" else "jarvis", "answered")
        return private if text == "private" else "Noon."

    say = rooms.service._speak

    async def held(text, context):
        if text == private:
            answered.set()
            while not spoken.is_set():
                await asyncio.sleep(0.005)
        return await say(text, context)

    monkeypatch.setattr(rooms.orch, "_handle_input", turn)
    monkeypatch.setattr(rooms.service._wyoming, "_speaker", held)
    first = threading.Thread(target=lambda: rooms.asks("kitchen", key, "--ask", "private"))
    first.start()
    assert answered.wait(10)
    assert rooms.asks("kitchen", key, "--ask", "the time", "--save", str(rooms.folder / "b.wav")) == 0
    spoken.set()
    first.join(10)
    assert rooms.told == ["Noon."] and "a private agent answered" in capsys.readouterr().out


def test_a_voice_the_hub_cannot_turn_into_samples_is_named(rooms, monkeypatch, capsys):
    from agents.core.channels import audio_container
    from agents.core.voice import whisper_audio

    key = rooms.pair("kitchen", "Kitchen")
    rooms.on()

    async def mp3(_text, _lang):
        path = rooms.folder / "clip.mp3"
        path.write_bytes(b"ID3 not a sound")
        return str(path)

    def no_library(_audio):
        raise ImportError("av")

    monkeypatch.setattr(rooms.service._spoken, "_synthesize", mp3)
    monkeypatch.setattr(audio_container, "ffmpeg_path", lambda: None)
    monkeypatch.setattr(whisper_audio, "decode", no_library)
    assert rooms.asks("kitchen", key, "--ask", "what time is it") == 0
    assert "ten past four" in (said := capsys.readouterr().out) and "needs ffmpeg" in said


def test_a_recording_that_gives_no_words_says_why_and_asks_nothing(rooms, monkeypatch, capsys):
    from agents.core.voice import wyoming

    key = rooms.pair("kitchen", "Kitchen")
    rooms.on()
    question = rooms.folder / "question.wav"
    question.write_bytes(wav(tone(440, 0.5)))
    with monkeypatch.context() as small:
        small.setattr(wyoming, "MAX_HEARD_BYTES", 8000)
        assert rooms.asks("kitchen", key, "--wav", str(question)) == 0
    assert "that was too long" in capsys.readouterr().out
    monkeypatch.setattr(rooms.service, "_reader", InboundVoiceReader(available=False))
    assert rooms.asks("kitchen", key, "--wav", str(question)) == 0
    assert "faster-whisper" in capsys.readouterr().out
    assert rooms.model.calls == [] and rooms.heard == []


def test_a_question_that_fails_is_answered_so(rooms, monkeypatch, capsys):
    key = rooms.pair("kitchen", "Kitchen")
    rooms.on()

    async def turn(*_args, **_options):
        raise RuntimeError("no model")

    monkeypatch.setattr(rooms.orch, "_handle_input", turn)
    assert rooms.asks("kitchen", key, "--ask", "hello", "--save", str(rooms.folder / "a.wav")) == 0
    assert "Something went wrong" in capsys.readouterr().out


# ── the room as an output device ─────────────────────────────────────────────


def test_the_room_somebody_spoke_in_is_where_the_media_director_points(rooms, monkeypatch):
    from agents.core.media_director import (
        DeviceRegistry,
        LocalFileMediaDriver,
        MediaDevice,
        MediaDirector,
        SessionBoard,
    )

    key = rooms.pair("kitchen", "Kitchen")
    rooms.on()
    registry = DeviceRegistry()
    for room in ("kitchen", "office"):
        registry.register(MediaDevice(room, room, "local", room=room, supports=("announce", "play")))
    director = MediaDirector(registry=registry, sessions=SessionBoard(), drivers={"local": LocalFileMediaDriver(path=None)},
                             local_roots=(rooms.folder,), presence_room="office", spoken_room=room_voice.spoken_room)
    clip = rooms.folder / "clip.wav"
    clip.write_bytes(wav(tone(300)))
    asked = {"content": {"type": "local", "value": str(clip)}, "target": "presence:auto", "mode": "announce",
             "privacy": "household", "urgency": "normal"}
    assert director.presence_room == "office"
    assert director.plan_present(asked)["reason"] == "presence_unknown"      # nobody spoke, and nobody is at the desk
    assert rooms.asks("kitchen", key, "--ask", "hello", "--save", str(rooms.folder / "a.wav")) == 0
    assert director.presence_room == "kitchen" and director.plan_present(asked)["device"]["id"] == "kitchen"
    monkeypatch.setattr(room_voice, "SPOKEN_SECONDS", 0.0)
    assert director.presence_room == "office"


def test_the_shared_director_follows_the_room_somebody_spoke_in(rooms, monkeypatch):
    from agents.core.routers import media_director

    monkeypatch.setattr(media_director, "_director", None)
    room_voice.LAST_SPOKEN.note("Attic")
    assert media_director.get_director().presence_room == "Attic"
