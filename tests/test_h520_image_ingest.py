"""H520: a picture is read, checked and brought to a type every model takes before it is stored or
sent, and only a refusal for its size is answered with a second, smaller request."""

import asyncio
import base64
import functools
import hashlib
import io
import json
import struct
import threading
import time
import zlib

import httpx
import pytest
from PIL import Image

from agents.core import http_client, image_source
from agents.core.agent_runtime import AgentToolRuntime
from agents.core.channels import media_reader
from agents.core.llm import vlm
from agents.core.llm.egress import llm_async_client
from agents.core.screen_locator import LocalVLMLocator
from tests.test_h277_selected_composer import _bind_native_store
from tests.test_h277_selected_ollama import _review, selected  # noqa: F401
from tests.test_h277_vision_auto_consumer import route  # noqa: F401
from tests.test_h277_xai_image import _answer, _body, _selected
from tests.test_h297_production_images import (
    _answer as claude_answer,
)
from tests.test_h297_production_images import (
    _error,
    _file_server,
    _http_claude,
    _read_call,
    _tool_results,
)

CHAT = "/api/vlm/composer/chat-prepared"
SELECTED = "/api/vlm/composer/selected-chat"
TOO_LARGE = {"error": {"message": "messages.0.content.1.image: image exceeds 5 MB maximum: 6291456 bytes"}}


def _saved(image, kind, **options) -> bytes:
    out = io.BytesIO()
    image.save(out, format=kind, **options)
    return out.getvalue()


def _picture(width=60, height=40):
    image = Image.new("RGB", (width, height), "white")
    image.paste((200, 30, 30), (0, 0, width // 2, height // 2))
    return image


def _photo(width=60, height=40) -> bytes:
    """A phone's JPEG: taken sideways, with the place written in it."""
    exif = Image.Exif()
    exif[0x0112] = 6
    exif.get_ifd(0x8825).update({1: "N", 2: (44.0, 26.0, 6.0)})
    return _saved(_picture(width, height), "JPEG", exif=exif, quality=95)


def _uri(raw: bytes, label="image/png") -> str:
    return f"data:{label};base64,{base64.b64encode(raw).decode()}"


def _opened(raw: bytes):
    image = Image.open(io.BytesIO(raw))
    image.load()
    return image


# ── the conversation's own image turn, through the app ───────────────────────

@pytest.fixture
def conversation(route, monkeypatch, tmp_path):  # noqa: F811
    """A real conversation whose model is asked over a fake wire; ``replies`` are (status, body)."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    orch, backend, sid = _selected(monkeypatch)
    _bind_native_store(orch, monkeypatch, tmp_path, sid)
    route.replies = [(200, _answer("A red corner."))]

    def respond(request):
        route.requests.append(request)
        status, body = route.replies.pop(0)
        return httpx.Response(status, json=body)

    monkeypatch.setattr(vlm, "llm_async_client", lambda provider, **kwargs:
                        llm_async_client(provider, transport=httpx.MockTransport(respond), **kwargs))

    def ask(*images):
        digests = [hashlib.sha256(image.encode()).hexdigest() for image in images]
        status = route.client.post("/api/vlm/composer/prepare", json={
            "prompt": "Describe this", "agent": "jarvis", "session_id": sid, "selected_turn": True,
            "image_digests": digests}).json()
        return route.client.post(CHAT, json=_body(status, sid, images=list(images)))

    def sent():
        found = []
        for request in route.requests:
            found.append([part["image_url"] for part in json.loads(request.content)["input"][-1]["content"]
                          if part["type"] == "input_image"])
        return found

    def kept():
        history = orch.memory.conversation
        instance = history.active_image_instance(sid)
        rows = history.active_images.list(sid, instance, "jarvis")
        return list(history.active_images.resolve(sid, instance, "jarvis", [row["handle"] for row in rows])) \
            if rows else []

    route.ask, route.sent, route.kept = ask, sent, kept
    route.history = lambda: asyncio.run(orch.memory.get_history(sid))
    yield route
    asyncio.run(backend.aclose())


def test_a_mislabelled_sideways_photo_is_stored_and_sent_upright_with_its_real_type_and_without_its_place(
        conversation):
    photo = _photo()
    assert _opened(photo).getexif().get_ifd(0x8825)
    answered = conversation.ask(_uri(photo, "image/png"))
    assert answered.status_code == 200, answered.text
    ((address,),) = conversation.sent()
    header, _, payload = address.partition(",")
    assert header == "data:image/jpeg;base64"
    (stored,) = conversation.kept()
    assert base64.b64decode(payload) == stored
    shown = _opened(stored)
    assert (shown.format, shown.size) == ("JPEG", (40, 60)) and not dict(shown.getexif())
    assert b"Exif" not in stored
    red, _, blue = shown.getpixel((35, 5))          # the marked corner turned with the picture
    assert red > 150 > blue


@pytest.mark.parametrize("kind", ["BMP", "TIFF", "AVIF"])
def test_a_type_no_provider_takes_is_stored_and_sent_as_png(conversation, kind):
    answered = conversation.ask(_uri(_saved(_picture(), kind), f"image/{kind.lower()}"))
    assert answered.status_code == 200, answered.text
    ((address,),) = conversation.sent()
    assert address.startswith("data:image/png;base64,")
    (stored,) = conversation.kept()
    assert _opened(stored).format == "PNG" and _opened(stored).size == (60, 40)


def _bomb() -> bytes:
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 40_000, 40_000, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0")) + chunk(b"IEND", b""))


REFUSED = {
    "image_empty": b"",
    "image_type": b"%PDF-1.7 not a picture at all",
    "image_svg": b"<?xml version='1.0'?><svg xmlns='http://www.w3.org/2000/svg'><rect/></svg>",
    "image_heic": b"\0\0\0\x18ftypheic\0\0\0\0mif1heic",
    "image_animated": _saved(_picture(), "GIF", save_all=True, append_images=[Image.new("RGB", (60, 40))]),
    "image_many_pages": _saved(_picture(), "TIFF", save_all=True, append_images=[_picture()]),
    "image_unreadable": _saved(_picture(400, 400), "JPEG")[:900],
    "image_dimensions_too_large": _bomb(),
}


@pytest.mark.parametrize("code", REFUSED)
def test_a_picture_that_cannot_be_used_is_refused_by_name_before_the_model_and_the_history(conversation, code):
    refused = conversation.ask(_uri(REFUSED[code]))
    assert refused.status_code == 422, refused.text
    assert refused.json()["image_reason"] == code and refused.json()["error"]
    assert conversation.requests == [] and conversation.history() == [] and conversation.kept() == []


@pytest.mark.parametrize("status,body", [(413, {"error": "too large"}), (400, TOO_LARGE)])
def test_a_size_refusal_is_answered_once_with_a_smaller_copy_and_kept_once(conversation, status, body):
    conversation.replies = [(status, body), (200, _answer("A red corner."))]
    original = _saved(_picture(900, 600), "PNG")
    answered = conversation.ask(_uri(original))
    assert answered.status_code == 200, answered.text
    assert "smaller copies" in answered.json()["size_notice"]
    (first,), (second,) = conversation.sent()
    sizes = [_opened(base64.b64decode(address.partition(",")[2])).size for address in (first, second)]
    assert sizes == [(900, 600), (675, 450)]
    assert [row["role"] for row in conversation.history()] == ["user", "assistant"]
    assert conversation.kept() == [original], "the conversation keeps the picture that was given"


@pytest.mark.parametrize("status,body", [
    (400, {"error": {"message": "invalid model"}}),
    (400, {"error": {"message": "image: prompt is too long: 250000 tokens exceed the maximum"}}),
    (400, {"error": {"message": "the number of images exceeds the limit of 5"}}),
    (400, {"error": {"message": "image input: your current quota is exceeded"}}),
    (401, TOO_LARGE), (429, TOO_LARGE), (500, TOO_LARGE)])
def test_no_other_refusal_is_sent_a_second_time(conversation, status, body):
    conversation.replies = [(status, body), (200, _answer("never"))]
    refused = conversation.ask(_uri(_saved(_picture(900, 600), "PNG")))
    assert refused.status_code == 502, refused.text
    assert len(conversation.requests) == 1 and conversation.history() == []


def test_a_second_size_refusal_ends_the_turn(conversation):
    conversation.replies = [(413, {}), (413, {}), (200, _answer("never"))]
    refused = conversation.ask(_uri(_saved(_picture(900, 600), "PNG")))
    assert refused.status_code == 502, refused.text
    assert len(conversation.requests) == 2 and conversation.history() == []


def test_a_smaller_copy_and_an_empty_answer_share_the_two_calls_the_owner_was_told_of(conversation, monkeypatch):
    monkeypatch.setenv("JARVIS_ROLE_VISION_EMPTY_RETRIES", "1")
    conversation.replies = [(413, {}), (200, _answer("")), (200, _answer("never"))]
    refused = conversation.ask(_uri(_saved(_picture(900, 600), "PNG")))
    assert refused.status_code == 502, refused.text
    assert len(conversation.requests) == 2 and conversation.history() == []


# ── the conversation's local Ollama turn ─────────────────────────────────────

def _ollama_replies(selected, *replies):  # noqa: F811
    waiting = list(replies)

    def send(request):
        selected.calls.append(request)
        status, body = waiting.pop(0)
        return httpx.Response(status, json=body)

    selected.turn.backend.client = llm_async_client(
        "ollama", base_url=selected.turn.backend.base_url, trust_env=False,
        transport=httpx.MockTransport(send))


def _ollama_pictures(selected):  # noqa: F811
    return [base64.b64decode(json.loads(call.content)["messages"][-1]["images"][0]) for call in selected.calls]


def test_the_ollama_turn_normalizes_and_shrinks_the_same_way(selected):  # noqa: F811
    _ollama_replies(selected, (413, {}), (200, selected.response))
    payload = _review(selected, images=(_uri(_saved(_picture(900, 600), "BMP"), "image/jpeg"),))
    answered = selected.client.post(SELECTED, json=payload)
    assert answered.status_code == 200, answered.text
    first, second = (_opened(raw) for raw in _ollama_pictures(selected))
    assert (first.format, first.size, second.size) == ("PNG", (900, 600), (675, 450))
    assert "smaller copies" in answered.json()["size_notice"] and len(selected.orch.committed) == 1
    instance = selected.memory.active_image_instance("selected_s")
    (stored,) = selected.memory.active_images.resolve("selected_s", instance, "jarvis",
                                                      [answered.json()["active_image_handle"]])
    assert _opened(stored).format == "PNG" and _opened(stored).size == (900, 600)


def test_the_ollama_turn_repeats_no_other_refusal(selected):  # noqa: F811
    _ollama_replies(selected, (400, {"error": "model does not support images"}), (200, selected.response))
    refused = selected.client.post(SELECTED, json=_review(selected))
    assert refused.status_code == 502
    assert len(selected.calls) == 1 and selected.orch.committed == []


# ── an image address ─────────────────────────────────────────────────────────

@pytest.fixture
def describe(route, monkeypatch):  # noqa: F811
    """``/api/vlm/describe`` with a loopback model; ``pages`` is what the outside world serves."""
    monkeypatch.setenv("JARVIS_ROLE_VISION_PROVIDER", "")
    monkeypatch.setenv("JARVIS_VLM_URL", "http://127.0.0.1:1234/v1")
    monkeypatch.setenv("JARVIS_VLM_MODEL", "vision-test")
    route.pages, route.fetched = {}, []

    def serve(request):
        host = request.headers["host"]
        route.fetched.append(f"{host}{request.url.path}")
        return route.pages[f"{host}{request.url.path}"]

    def resolver(host, *, mode):
        if host == "pictures.example":
            return ["93.184.216.34"], None
        return http_client_resolver(host, mode=mode)

    from agents.core.security.ssrf import resolve_and_validate as http_client_resolver
    monkeypatch.setattr(http_client, "PluginHTTPClient", functools.partial(
        http_client.PluginHTTPClient, resolver=resolver,
        transport_factory=lambda target: httpx.MockTransport(serve)))
    route.describe = lambda *images: route.client.post(
        "/api/vlm/describe", json={"prompt": "What is it?", "images": list(images)})
    return route


def _described(describe):
    (request,) = describe.requests
    return [part["image_url"]["url"] for part in json.loads(request.content)["messages"][-1]["content"]
            if part["type"] == "image_url"]


def test_an_image_address_is_read_by_nerva_and_only_the_picture_reaches_the_model(describe):
    describe.pages = {"pictures.example/a": httpx.Response(302, headers={"location": "/b"}),
                      "pictures.example/b": httpx.Response(200, content=_saved(_picture(), "BMP"))}
    answered = describe.describe("https://pictures.example/a")
    assert answered.status_code == 200, answered.text
    (address,) = _described(describe)
    assert address.startswith("data:image/png;base64,") and b"pictures.example" not in describe.requests[0].content
    assert describe.fetched == ["pictures.example/a", "pictures.example/b"]


@pytest.mark.parametrize("address", ["http://127.0.0.1:8080/api/status", "http://169.254.169.254/latest/meta-data",
                                     "http://[::1]/x.png", "https://pictures.example/inward"])
def test_an_address_inside_the_network_is_never_read(describe, address):
    describe.pages = {"pictures.example/inward":
                      httpx.Response(302, headers={"location": "http://192.168.1.1/x.png"})}
    refused = describe.describe(address)
    assert refused.status_code == 422 and refused.json()["reason"] == "image_address_refused", refused.text
    assert describe.requests == [] and describe.fetched in ([], ["pictures.example/inward"])


@pytest.mark.parametrize("source,code", [("/etc/passwd", "image_source"), ("file:///etc/passwd", "image_source"),
                                         ("data:image/png,plain", "image_encoding"),
                                         ("https://pictures.example/long", "image_too_large"),
                                         ("https://pictures.example/gone", "image_fetch")])
def test_what_is_no_image_source_is_refused_before_the_model(describe, monkeypatch, source, code):
    monkeypatch.setattr(vlm.image_source, "VISION", image_source.Limits(50_000, 10_000_000))
    describe.pages = {"pictures.example/long": httpx.Response(200, content=b"x" * 60_000),
                      "pictures.example/gone": httpx.Response(404)}
    refused = describe.describe(source)
    assert refused.status_code == 422 and refused.json()["reason"] == code, refused.text
    assert describe.requests == []


# ── the screen: an answer may come from a smaller copy, a place on it may not ─

def _screen_model(monkeypatch, says):
    """A model server that refuses the first picture for its size; ``says(width, height)`` answers the next."""
    seen = []

    def respond(request):
        address = json.loads(request.content)["messages"][-1]["content"][1]["image_url"]["url"]
        seen.append(_opened(base64.b64decode(address.partition(",")[2])).size)
        if len(seen) == 1:
            return httpx.Response(413, json={})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": says(*seen[-1])}}]})

    monkeypatch.setattr(vlm, "llm_async_client", lambda provider, **kwargs:
                        llm_async_client(provider, transport=httpx.MockTransport(respond), **kwargs))
    return seen


@pytest.mark.asyncio
async def test_no_click_is_aimed_by_a_copy_of_another_size_than_the_one_it_is_measured_on(monkeypatch):
    seen = _screen_model(monkeypatch, lambda width, height: f"Save at ({width // 2},{height // 2})")
    config = vlm.VLMConfig(backend="lmstudio", base_url="http://127.0.0.1:1234/v1", model="m", api_key="",
                           is_local=True, preset="", convention="absolute_resized")
    found = await LocalVLMLocator(config)(query="Save", screenshot=_saved(_picture(2048, 1024), "PNG"))
    assert (found["ok"], found.get("reason")) == (False, "vlm_no_answer"), found
    assert seen == [(1024, 512)]


@pytest.mark.parametrize("mode,requests", [("answer", 2), ("ground", 1)])
def test_the_screen_question_says_that_a_smaller_copy_was_read_and_never_takes_a_place_from_one(
        describe, monkeypatch, mode, requests):
    seen = _screen_model(monkeypatch, lambda width, height: "Save at (5,6)")
    answered = describe.client.post("/api/screen/reflex", json={
        "image_base64": base64.b64encode(_saved(_picture(900, 600), "PNG")).decode(), "mode": mode}).json()
    assert len(seen) == requests
    assert ("smaller copies" in answered.get("size_notice", "")) is (mode == "answer") is answered["ok"], answered


# ── a tool's picture in the agent's loop ─────────────────────────────────────

async def _tool_turn(tmp_path, name, data, *replies):
    server, path = _file_server(tmp_path, name, data)
    sent, events, waiting = [], [], [httpx.Response(200, json=_read_call(path)), *replies]

    def handler(request):
        sent.append(json.loads(request.content))
        return waiting.pop(0)

    async def sink(event):
        events.append(event["event"])

    answer = await AgentToolRuntime(server, enabled=lambda: True).run(
        agent_id="jarvis", backend=_http_claude(handler), model="claude-sonnet-4-5", prompt="what is in it?",
        system="sys", max_tokens=64, temperature=0.0, event_sink=sink)
    return answer, sent, events


def _source(payload):
    (result,) = _tool_results(payload)
    content = result["content"] if isinstance(result["content"], list) else []
    return next((part["source"] for part in content if part.get("type") == "image"), None)


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", [_error(413, "request_too_large", "Request exceeds the maximum size"),
                                     _error(400, "invalid_request_error", TOO_LARGE["error"]["message"])])
async def test_a_tool_picture_refused_for_its_size_is_sent_once_more_smaller(tmp_path, refusal):
    answer, sent, events = await _tool_turn(
        tmp_path, "shot.png", _saved(_picture(3000, 2000), "PNG"), refusal,
        httpx.Response(200, json=claude_answer("a red corner")))
    assert answer == "a red corner" and len(sent) == 3
    sizes = [_opened(base64.b64decode(_source(payload)["data"])).size for payload in sent[1:]]
    assert sizes == [(3000, 2000), (1567, 1045)]
    assert "smaller copies" in json.dumps(_tool_results(sent[2]))
    assert "tool_result_images_shrunk" in events and "tool_result_images_detached" not in events


@pytest.mark.asyncio
async def test_a_tool_picture_refused_for_another_reason_is_never_sent_again(tmp_path):
    answer, sent, events = await _tool_turn(
        tmp_path, "shot.png", _saved(_picture(3000, 2000), "PNG"),
        _error(400, "invalid_request_error", "Could not process image"),
        httpx.Response(200, json=claude_answer("I could not see it")))
    assert answer == "I could not see it" and len(sent) == 3
    assert _source(sent[1]) is not None and _source(sent[2]) is None
    assert "tool_result_images_shrunk" not in events


@pytest.mark.asyncio
@pytest.mark.parametrize("name,data,media_type", [
    ("photo.png", _photo(), "image/jpeg"), ("scan.tiff", _saved(_picture(), "TIFF"), "image/png")])
async def test_a_file_the_agent_reads_is_sent_as_what_it_really_is(tmp_path, name, data, media_type):
    _, sent, _ = await _tool_turn(tmp_path, name, data, httpx.Response(200, json=claude_answer("ok")))
    source = _source(sent[1])
    assert source["media_type"] == media_type
    assert _opened(base64.b64decode(source["data"])).format == media_type.removeprefix("image/").upper()


# ── a photo from the channel, and the bound on decoding ──────────────────────

@pytest.mark.asyncio
async def test_a_photo_that_cannot_be_read_says_so_and_asks_no_model(describe, monkeypatch):
    monkeypatch.setattr("agents.core.llm.data_handling.authorize_role_target", lambda *_a, **_k: None)
    reader = media_reader.InboundImageReader.from_env()
    said = await reader(REFUSED["image_unreadable"])
    assert (said.ok, said.reason) == (False, media_reader.REASON_UNREADABLE), said
    assert "picture I can read" in media_reader.note(said) and describe.requests == []


@pytest.mark.asyncio
async def test_what_a_photo_shows_says_when_only_a_smaller_copy_was_read(describe, monkeypatch):
    monkeypatch.setattr("agents.core.llm.data_handling.authorize_role_target", lambda *_a, **_k: None)
    seen = _screen_model(monkeypatch, lambda width, height: "A red corner.")
    said = await media_reader.InboundImageReader.from_env()(_saved(_picture(900, 600), "PNG"))
    assert said.ok and len(seen) == 2
    assert "A red corner." in said.text and "smaller copy" in said.text


@pytest.mark.asyncio
async def test_many_pictures_at_once_are_decoded_two_at_a_time_beside_the_event_loop(monkeypatch):
    real, lock, running, seen = image_source.normalize, threading.Lock(), set(), []

    def slow(raw, limits):
        with lock:
            running.add(threading.get_ident())
            seen.append((len(running), threading.current_thread() is threading.main_thread()))
        time.sleep(0.03)
        try:
            return real(raw, limits)
        finally:
            with lock:
                running.discard(threading.get_ident())

    monkeypatch.setattr(image_source, "normalize", slow)
    raw, ticks = _saved(_picture(), "PNG"), 0
    work = asyncio.gather(*(image_source.resolve(raw) for _ in range(8)),
                          *(asyncio.to_thread(image_source.admit_now, raw) for _ in range(4)))
    while not work.done():
        ticks += 1
        await asyncio.sleep(0.005)
    assert len(await work) == 12 and ticks > 5
    assert max(count for count, _ in seen) == image_source.WORKERS == 2
    assert not any(on_loop for _, on_loop in seen)


@pytest.mark.parametrize("status,text,refused", [
    (413, "", True), (400, "Image size is 22.5 MB, which exceeds the allowed limit of 20.0 MB", True),
    (400, "At least one of the image dimensions exceed max allowed size: 8000 pixels", True),
    (400, "Request payload size exceeds the limit: 20971520 bytes.", True),
    (400, '{"code": "image_too_large"}', True), (400, "image is too small", False),
    (400, "Invalid image: file size (24MB) exceeds the limit", True),
    (400, "You provided 8 images, which exceeds the maximum of 5", False),
    (400, "The image length and width are refused: height:5 or width:5 must be larger than 10", False),
    (400, "Invalid image. You exceeded your current quota", False),
    (400, "image storage quota of 100 MB exceeded", False),
    (400, "image URL download exceeded the 10 second limit", False),
    (400, "context length exceeded: 9000 tokens", False), (404, "image exceeds 5 MB maximum", False),
    (200, "image exceeds 5 MB maximum", False)])
def test_which_answers_are_a_size_refusal(status, text, refused):
    assert image_source.is_size_refusal(status, text) is refused


@pytest.mark.parametrize("kind", ["JPEG", "PNG", "WEBP"])
def test_what_a_camera_wrote_beside_the_picture_is_removed_and_nothing_else_changes(kind):
    exif, plain = Image.Exif(), _saved(_picture(), kind)
    exif[0x010F] = "SecretCamera"
    noted = _saved(_picture(), kind, exif=exif)
    assert b"SecretCamera" in noted
    taken = image_source.normalize(noted)
    assert taken.media_type == f"image/{kind.lower()}" and b"SecretCamera" not in taken.data
    assert (taken.width, taken.height) == (60, 40)
    kept = image_source.normalize(plain)
    assert kept.data == plain and not kept.changed


def test_camera_notes_that_cannot_be_read_do_not_stop_the_picture():
    taken = image_source.normalize(_saved(_picture(), "JPEG", exif=b"Exif\x00\x00broken notes"))
    assert taken.changed and b"broken notes" not in taken.data and (taken.width, taken.height) == (60, 40)


@pytest.mark.parametrize("order", ["<u2", ">u2"])
def test_a_scan_of_sixteen_bits_keeps_its_greys_in_either_byte_order(order):
    pixels = b"".join(value.to_bytes(2, "little" if order[0] == "<" else "big") for value in (10_000, 30_000))
    raw = _saved(Image.frombytes("I;16" if order[0] == "<" else "I;16B", (2, 1), pixels), "TIFF")
    shown = _opened(image_source.normalize(raw).data)
    assert [shown.getpixel((x, 0)) for x in (0, 1)] == [10_000, 30_000]


def test_measurements_are_refused_as_what_they_are_and_not_as_damaged():
    with pytest.raises(image_source.ImageRefused, match="measurements"):
        image_source.normalize(_saved(Image.new("F", (4, 4)), "TIFF"))


def test_a_photo_too_heavy_after_turning_is_made_to_fit():
    noise = Image.effect_noise((700, 500), 90).convert("RGB")
    exif = Image.Exif()
    exif[0x0112] = 3
    raw = _saved(noise, "JPEG", quality=60, exif=exif)
    taken = image_source.normalize(raw, image_source.Limits(len(raw), 10_000_000))
    assert taken.changed and len(taken.data) <= len(raw) and _opened(taken.data).format == "JPEG"
