"""Tests for the /tts endpoint."""
import asyncio
import contextlib
import json
import pytest
import os
import tempfile
from unittest.mock import patch
from fastapi.testclient import TestClient
from agents import web
from agents.core.routers.voice import TTSRequest  # voice routes extracted from web.py (CLN-3)


@pytest.fixture
def client():
    with TestClient(web.app) as c:
        yield c


def test_tts_request_model():
    req = TTSRequest(text="Salut, ce mai faci?", lang="ro")
    assert req.text == "Salut, ce mai faci?"
    assert req.lang == "ro"


@patch("core.voice.tts.HAS_EDGE", True)
@patch("core.voice.tts.TTSEngine.speak")
def test_tts_endpoint_success(mock_speak, client):
    # We use a real temporary file so FileResponse works perfectly without mocking stats or file system
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
        tmp.write(b"dummy audio data")
        tmp_path = tmp.name

    try:
        mock_speak.return_value = tmp_path

        resp = client.post("/tts", json={"text": "Salut", "lang": "ro"})
        assert resp.status_code == 200
        assert resp.content == b"dummy audio data"
        assert resp.headers["content-type"] == "audio/mpeg"
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


@patch("core.voice.tts.HAS_EDGE", False)
def test_tts_endpoint_no_edge(client):
    resp = client.post("/tts", json={"text": "Salut", "lang": "ro"})
    assert resp.status_code == 503
    data = resp.json()
    assert "error" in data
    assert "edge-tts not installed" in data["error"]


@pytest.mark.asyncio
async def test_tts_engine_cloning_fallbacks():
    import agents.core.voice.tts as tts_module
    from agents.core.voice.tts import TTSEngine

    engine = TTSEngine(consent_getter=lambda: True)

    # HAS_EDGE must be True so speak() reaches _speak_edge after xtts returns None
    with patch.object(tts_module, "HAS_EDGE", True), \
         patch.object(engine, "_speak_edge", return_value="mock_edge_path") as mock_edge, \
         patch.object(engine, "_speak_xtts", return_value=None) as mock_xtts:

        res = await engine.speak("salut", voice="xtts", lang="ro")
        assert res == "mock_edge_path"
        mock_xtts.assert_called_once()
        mock_edge.assert_called_once()


@pytest.mark.asyncio
async def test_tts_engine_elevenlabs_no_key_fallback():
    import agents.core.voice.tts as tts_module
    from agents.core.voice.tts import TTSEngine

    engine = TTSEngine()

    # HAS_EDGE must be True so speak() reaches _speak_edge after elevenlabs returns None
    with patch.dict(os.environ, {}, clear=True), \
         patch.object(tts_module, "HAS_EDGE", True), \
         patch.object(engine, "_speak_edge", return_value="mock_edge_path") as mock_edge:

        res = await engine.speak("hello", voice="elevenlabs", lang="en")
        assert res == "mock_edge_path"
        mock_edge.assert_called_once()


# ── Sentence-level streaming (H5.16) ────────────────────────────

@pytest.mark.asyncio
async def test_speak_stream_yields_per_sentence():
    """speak_stream splits into sentences and synthesizes each, preserving order."""
    from agents.core.voice.tts import TTSEngine

    engine = TTSEngine()
    seen = []

    async def fake_speak(sentence, voice=None, lang=None):
        seen.append(sentence)
        return f"/tmp/{len(seen)}.mp3"

    with patch.object(engine, "speak", side_effect=fake_speak):
        chunks = [c async for c in engine.speak_stream("One. Two? Three!", lang="en")]

    assert [c[1] for c in chunks] == ["One.", "Two?", "Three!"]
    assert [c[0] for c in chunks] == [0, 1, 2]
    assert all(c[2] is not None for c in chunks)
    assert seen == ["One.", "Two?", "Three!"]


@pytest.mark.asyncio
async def test_speak_stream_isolates_chunk_failure():
    """A sentence that fails to synthesize yields path=None; the stream continues."""
    from agents.core.voice.tts import TTSEngine

    engine = TTSEngine()
    calls = {"n": 0}

    async def flaky_speak(sentence, voice=None, lang=None):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("boom")
        return "/tmp/ok.mp3"

    with patch.object(engine, "speak", side_effect=flaky_speak):
        chunks = [c async for c in engine.speak_stream("A. B. C.", lang="en")]

    assert [c[2] for c in chunks] == ["/tmp/ok.mp3", None, "/tmp/ok.mp3"]


def _parse_tts_stream(body: bytes):
    """Parse the /tts/stream wire framing into a list of (header_dict, audio_bytes)."""
    frames = []
    pos = 0
    while pos < len(body):
        nl = body.index(b"\n", pos)
        header = json.loads(body[pos:nl].decode("utf-8"))
        start = nl + 1
        audio = body[start:start + header["bytes"]]
        frames.append((header, audio))
        pos = start + header["bytes"]
    return frames


@patch("core.voice.tts.HAS_EDGE", True)
def test_tts_stream_disabled_by_default(client):
    resp = client.post("/tts/stream", json={"text": "Hi. There.", "lang": "en"})
    assert resp.status_code == 409
    assert resp.json()["enabled"] is False


@patch("agents.core.routers.voice._tts_stream_enabled", return_value=True)
@patch("core.voice.tts.HAS_EDGE", False)
def test_tts_stream_no_edge(_enabled, client):
    resp = client.post("/tts/stream", json={"text": "Hi.", "lang": "en"})
    assert resp.status_code == 503
    assert "edge-tts not installed" in resp.json()["error"]


@patch("agents.core.routers.voice._tts_stream_enabled", return_value=True)
@patch("core.voice.tts.HAS_EDGE", True)
@patch("core.voice.tts.TTSEngine.speak")
def test_tts_stream_frames_per_sentence(mock_speak, _enabled, client):
    # Each synthesized chunk is a tiny real file so the endpoint can read its bytes.
    paths = []

    async def fake_speak(sentence, voice=None, lang=None):
        f = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
        f.write(b"audio-" + sentence.encode("utf-8"))
        f.close()
        paths.append(f.name)
        return f.name

    mock_speak.side_effect = fake_speak
    try:
        resp = client.post("/tts/stream", json={"text": "One. Two?", "lang": "en"})
        assert resp.status_code == 200
        frames = _parse_tts_stream(resp.content)
        # Two sentence frames + one terminal frame.
        assert len(frames) == 3
        assert frames[0][0]["text"] == "One." and frames[0][1] == b"audio-One."
        assert frames[1][0]["text"] == "Two?" and frames[1][1] == b"audio-Two?"
        assert frames[-1][0]["done"] is True and frames[-1][1] == b""
    finally:
        for p in paths:
            if os.path.exists(p):
                os.remove(p)


# ── Clips are temporary: unique, ordered, and gone after use ─────

@pytest.fixture
def clip_dir(tmp_path, monkeypatch):
    """A clip folder of its own, with a fake edge-tts that writes one clip per synthesis."""
    import agents.core.voice.tts as channel_module    # what the voice channel speaks with
    import core.voice.tts as route_module             # what the routes import

    class FakeEdge:
        started: list[str] = []
        fail_on: str | None = None
        wait_on: str | None = None       # this sentence is never finished
        together = 1                     # how many syntheses run at once before any ends

        def __init__(self, text, _voice):
            self.text = text

        async def save(self, path):
            cls = type(self)
            cls.started.append(self.text)
            turn = len(cls.started)
            with open(path, "wb") as fh:
                fh.write(b"half")
            await asyncio.sleep(0.01)
            while len(cls.started) < cls.together:
                await asyncio.sleep(0.001)
            if self.text == cls.fail_on:
                raise RuntimeError("synthesis failed half way")
            if self.text == cls.wait_on:
                await asyncio.Event().wait()
            with open(path, "wb") as fh:
                fh.write(f"audio-{turn}-{self.text}".encode())

    class FakeModule:
        Communicate = FakeEdge

    for tts_module in (route_module, channel_module):
        monkeypatch.setattr(tts_module, "HAS_EDGE", True)
        monkeypatch.setattr(tts_module, "edge_tts", FakeModule, raising=False)
        monkeypatch.setattr(tts_module, "TEMP_DIR", tmp_path)
    monkeypatch.setattr("agents.core.routers.voice._tts_stream_enabled", lambda: True)
    return tmp_path, FakeEdge


def _left(folder):
    return sorted(p.name for p in folder.iterdir())


async def _post_and_leave(path, payload, *, leave_when):
    """POST *payload* to the hub as uvicorn does, and hang up once ``leave_when(body)`` is true."""
    body, gone = bytearray(), asyncio.Event()
    request = [{"type": "http.request", "body": json.dumps(payload).encode(), "more_body": False}]

    async def receive():
        if request:
            return request.pop()
        while not leave_when(bytes(body)):
            await asyncio.sleep(0.001)
        gone.set()
        return {"type": "http.disconnect"}

    async def send(message):
        if not gone.is_set():            # uvicorn drops what is sent after a disconnect
            body.extend(message.get("body", b""))

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": path, "raw_path": path.encode(), "root_path": "",
        "query_string": b"", "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
        "client": ("testclient", 50000), "server": ("testserver", 80), "state": {},
    }
    await asyncio.wait_for(web.app(scope, receive, send), 10)
    assert gone.is_set()
    return bytes(body)


def test_stream_sends_every_sentence_in_order_and_keeps_no_clip(client, clip_dir):
    folder, edge = clip_dir
    edge.started = []
    resp = client.post("/tts/stream", json={"text": "One. Two? One.", "lang": "en"})
    frames = _parse_tts_stream(resp.content)
    assert [(h["idx"], h["text"], audio) for h, audio in frames[:-1]] == [
        (0, "One.", b"audio-1-One."), (1, "Two?", b"audio-2-Two?"), (2, "One.", b"audio-3-One.")]
    assert frames[-1][0]["done"] is True
    assert _left(folder) == []


def test_a_listener_who_leaves_part_way_stops_the_rest_and_leaves_no_clip(clip_dir):
    folder, edge = clip_dir
    edge.started, left_at = [], []

    def heard_the_first(got):
        if b"audio-1-" in got:
            left_at.append(len(edge.started))
        return bool(left_at)

    text = " ".join(f"Sentence number {n}." for n in range(30))
    body = asyncio.run(_post_and_leave("/tts/stream", {"text": text, "lang": "en"}, leave_when=heard_the_first))
    assert b"audio-1-Sentence number 0." in body and b"audio-30-" not in body
    # The sentence that ends as the client hangs up may let one more start; the rest never do.
    assert len(edge.started) <= left_at[0] + 1 < 30
    assert _left(folder) == []


def test_a_listener_who_leaves_during_a_synthesis_cancels_it_and_leaves_no_half_clip(clip_dir):
    folder, edge = clip_dir
    edge.started, edge.wait_on = [], "Two."
    body = asyncio.run(_post_and_leave("/tts/stream", {"text": "One. Two. Three.", "lang": "en"},
                                       leave_when=lambda got: b"audio-1-One." in got and "Two." in edge.started))
    assert edge.started == ["One.", "Two."] and b"Two." not in body
    assert _left(folder) == []


def test_a_sentence_that_fails_half_way_is_skipped_and_leaves_no_clip(client, clip_dir):
    folder, edge = clip_dir
    edge.started, edge.fail_on = [], "Two."
    frames = _parse_tts_stream(client.post("/tts/stream", json={"text": "One. Two. Three.", "lang": "en"}).content)
    assert [h["bytes"] > 0 for h, _ in frames] == [True, False, True, False]
    assert _left(folder) == []
    edge.fail_on = "Alone."
    assert client.post("/tts", json={"text": "Alone.", "lang": "en"}).status_code == 500
    assert _left(folder) == []


def test_two_requests_for_the_same_sentence_never_share_or_delete_each_others_clip(clip_dir):
    folder, edge = clip_dir
    edge.started, edge.together = [], 2

    async def both():
        import httpx

        transport = httpx.ASGITransport(app=web.app, client=("testclient", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            return await asyncio.gather(*(c.post("/tts", json={"text": "Same words.", "lang": "en"})
                                          for _ in range(2)))

    answers = asyncio.run(both())
    assert [r.status_code for r in answers] == [200, 200]
    assert sorted(r.content for r in answers) == [b"audio-1-Same words.", b"audio-2-Same words."]
    assert _left(folder) == []


@pytest.mark.parametrize("engine", ["xtts", "elevenlabs", "fish"])
def test_cloned_voice_clips_have_their_own_names_too(engine, clip_dir, monkeypatch):
    import httpx

    from core.voice.tts import TTSEngine

    folder, _ = clip_dir
    monkeypatch.setenv("ELEVENLABS_API_KEY", "x")
    monkeypatch.setenv("FISH_AUDIO_API_KEY", "x")
    @contextlib.asynccontextmanager
    async def answered(self, method, url, **sent):
        yield httpx.Response(200, content=b"ID3clip")

    monkeypatch.setattr(httpx.AsyncClient, "stream", answered)
    speak = getattr(TTSEngine(), f"_speak_{engine}")
    first, second = asyncio.run(speak("Same words.", engine)), asyncio.run(speak("Same words.", engine))
    assert first != second and len(_left(folder)) == 2


def test_the_voice_channel_deletes_the_clip_it_played(clip_dir, monkeypatch):
    import sys
    from unittest.mock import MagicMock

    from agents.core.channels.voice import VoiceChannel
    from agents.core.voice.pipeline import VoicePipeline
    from agents.core.voice.tts import TTSEngine

    folder, edge = clip_dir
    edge.started = []
    pygame, heard = MagicMock(), []
    pygame.mixer.music.load.side_effect = lambda path: heard.append(open(path, "rb").read())
    pygame.mixer.music.get_busy.return_value = False
    monkeypatch.setitem(sys.modules, "pygame", pygame)
    channel = VoiceChannel.__new__(VoiceChannel)
    channel.pipeline = VoicePipeline.__new__(VoicePipeline)
    channel.pipeline.tts = TTSEngine()
    assert bool(asyncio.run(channel.send("Hello.", lang="en"))) is True
    assert heard == [b"audio-1-Hello."]
    assert _left(folder) == []
