"""H519: the model looks at a picture by its address, its file or its data, and a region of it is cut out of the
original pixels before anything is made smaller.

The tools are wired as the hub wires them (the coordinator's own composition) and called through its tool
server; the image model is a loopback server, and each test reads what that server received.
"""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from agents.core import settings_db
from agents.core.action_origin import bind_action_origin, reset_action_origin
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.security.recall_taint import mark_turn_recall_tainted
from tests.support.looking_model import LookingModel, asked, data_uri, opened, outside_world, saved

WIDTH, HEIGHT = 4000, 3000
CORNER = {"x": 3700, "y": 2700, "width": 200, "height": 200}


@pytest.fixture(scope="module")
def model():
    model = LookingModel()
    yield model
    model.stop()


@pytest.fixture
def desk(tmp_path, monkeypatch, model):
    model.requests.clear()
    model.says, model.status = "A red corner.", 200
    files = tmp_path / "files"
    files.mkdir()
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    for name, value in {"JARVIS_HOME": str(tmp_path / "data"), "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(files),
                        "JARVIS_STRICT_LOCAL": "", "JARVIS_VIDEO_ANALYSIS": "", **model.environment()}.items():
        monkeypatch.setenv(name, value)
    orch = SimpleNamespace(agents={}, autonomy=None, autonomy_queue=None, kill_switch=None, capabilities=None,
                           intent_log=None, secret_broker=None, budget_ledger=None, loop_detector=None,
                           get_setting=lambda key, default=None: default, subagents=None, cognition=None)
    AutonomyCoordinator(orch)._wire_agent_tool_runtime()

    async def look(source, question="What does it say?", **more):
        answer = await orch.tool_rpc.handle({"tool": "vision_analyze", "args": {
            "source": source, "question": question, **more}}, actor="jarvis")
        return answer["result"] if answer["ok"] else answer

    return SimpleNamespace(files=files, model=model, look=look, orch=orch)


def _checkerboard(side=200):
    board = Image.new("L", (side, side))
    board.putdata([255 * ((x + y) % 2) for y in range(side) for x in range(side)])
    return board


@pytest.fixture(scope="module")
def large():
    """A picture whose detail is one pixel wide: any scaling turns the checkerboard grey."""
    image = Image.new("L", (WIDTH, HEIGHT), 128)
    image.paste(_checkerboard(), (CORNER["x"], CORNER["y"]))
    return saved(image, compress_level=1)


async def _sources(desk, monkeypatch, kind, raw):
    if kind == "file":
        (desk.files / "scan.png").write_bytes(raw)
        return "scan.png"
    if kind == "address":
        outside_world(monkeypatch, {"/scan.png": httpx.Response(200, content=raw)})
        return "https://pictures.example/scan.png"
    return data_uri(raw)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["file", "address", "data"])
async def test_a_region_is_cut_from_the_original_pixels_before_the_image_is_scaled(desk, monkeypatch, large, kind):
    source = await _sources(desk, monkeypatch, kind, large)
    whole = await desk.look(source)
    assert whole["ok"] is True, whole
    assert (whole["original_width"], whole["original_height"]) == (WIDTH, HEIGHT)
    assert (whole["sent_width"], whole["sent_height"]) == (1024, 768)       # said, so the model can ask again
    part = await desk.look(source, region=CORNER)
    assert part["answer"] == "A red corner." and part["region"] == CORNER
    assert (part["sent_width"], part["sent_height"], part["original_width"]) == (200, 200, WIDTH)

    (_, (first,)), (words, (second,)) = [asked(body) for body in desk.model.requests]
    assert opened(first).size == (1024, 768)
    received = opened(second)
    assert received.format == "PNG" and received.size == (200, 200)
    assert received.convert("L").tobytes() == _checkerboard().tobytes()
    assert words == ["What does it say?"]


@pytest.mark.asyncio
async def test_a_region_of_a_sideways_photo_counts_in_the_picture_as_it_is_shown(desk):
    """The camera held upright writes the picture lying down and notes the turn beside it."""
    image = Image.new("RGB", (640, 480), "white")
    image.paste((200, 0, 0), (0, 448, 32, 480))              # bottom left as stored, top left as shown
    exif = Image.Exif()
    exif[0x0112] = 6
    (desk.files / "photo.jpg").write_bytes(saved(image, "JPEG", exif=exif, quality=100, subsampling=0))
    seen = await desk.look("photo.jpg", region={"x": 0, "y": 0, "width": 32, "height": 32})
    assert (seen["original_width"], seen["original_height"]) == (480, 640), seen
    ((_, (sent,)),) = [asked(body) for body in desk.model.requests]
    red, green, _blue = opened(sent).convert("RGB").getpixel((10, 10))
    assert red > 150 > green and b"Exif" not in sent


@pytest.mark.asyncio
async def test_a_region_of_a_48_megapixel_photo_is_sharp(desk):
    image = Image.new("L", (8000, 6000), 128)
    image.paste(_checkerboard(64), (7900, 5900))
    (desk.files / "large.png").write_bytes(saved(image, compress_level=1))
    await desk.look("large.png", region={"x": 7900, "y": 5900, "width": 64, "height": 64})
    ((_, (sent,)),) = [asked(body) for body in desk.model.requests]
    assert opened(sent).convert("L").tobytes() == _checkerboard(64).tobytes()


@pytest.mark.asyncio
async def test_a_region_larger_than_the_model_takes_says_how_much_smaller_it_was_sent(desk, large):
    (desk.files / "scan.png").write_bytes(large)
    seen = await desk.look("scan.png", region={"x": 0, "y": 0, "width": 2048, "height": 1024})
    assert (seen["sent_width"], seen["sent_height"]) == (1024, 512)


@pytest.mark.asyncio
@pytest.mark.parametrize("region,reason", [
    ({"x": 90, "y": 0, "width": 20, "height": 20}, "region_out_of_bounds"),
    ({"x": 0, "y": 5000, "width": 20, "height": 20}, "region_out_of_bounds"),
    ({"x": -1, "y": 0, "width": 20, "height": 20}, "bad_region"),
    ({"x": 0, "y": 0, "width": 7, "height": 20}, "bad_region"),
    ({"x": 0.5, "y": 0, "width": 20, "height": 20}, "bad_region"),
    ({"x": True, "y": 0, "width": 20, "height": 20}, "bad_region"),
    ({"x": 0, "y": 0, "width": 20}, "bad_region"),
    ([0, 0, 20, 20], "bad_region"),
])
async def test_a_region_outside_the_picture_is_refused_and_nobody_is_asked(desk, region, reason):
    (desk.files / "small.png").write_bytes(saved(Image.new("RGB", (100, 80))))
    refused = await desk.look("small.png", region=region)
    assert refused["ok"] is False and refused["reason"] == reason, refused
    if reason == "region_out_of_bounds":
        assert (refused["original_width"], refused["original_height"]) == (100, 80) and "100x80" in refused["detail"]
    assert desk.model.requests == []


@pytest.mark.asyncio
async def test_what_cannot_be_looked_at_is_refused_by_name_and_nobody_is_asked(desk, monkeypatch, tmp_path):
    read = outside_world(monkeypatch, {"/inward": httpx.Response(302, headers={"location": "http://192.168.1.1/x.png"}),
                                       "/page": httpx.Response(200, content=b"<html>no picture</html>"),
                                       "/gone": httpx.Response(404)})
    (desk.files / "notes.txt").write_text("words", encoding="utf-8")
    (tmp_path / "private.png").write_bytes(saved(Image.new("RGB", (20, 20))))
    for source, reason in {
        "http://127.0.0.1:8080/x.png": "image_address_refused", "http://169.254.169.254/x": "image_address_refused",
        "https://pictures.example/inward": "image_address_refused", "https://pictures.example/page": "image_type",
        "https://pictures.example/gone": "image_fetch", "https://me:word@pictures.example/a.png": "bad_args",
        str(tmp_path / "private.png"): "image_outside_scope", "../private.png": "image_outside_scope",
        "missing.png": "image_not_found", "notes.txt": "image_type", "data:image/png,plain": "image_encoding",
        "artifact:" + "0" * 32: "image_not_found", "artifact:../x": "bad_args", "  ": "bad_args",
    }.items():
        refused = await desk.look(source)
        assert refused["ok"] is False and refused["reason"] == reason, (source, refused)
    assert desk.model.requests == [] and read == ["/inward", "/page", "/gone"]


@pytest.mark.asyncio
async def test_after_text_from_outside_only_an_address_already_seen_is_looked_at_again(desk, monkeypatch, large):
    """A picture taints the turn, and the second look at a region must still work; a new address must not."""
    read = outside_world(monkeypatch, {"/scan.png": httpx.Response(200, content=large)})
    bound = bind_action_origin("generated")
    try:
        await desk.look("https://pictures.example/scan.png")
        mark_turn_recall_tainted()                            # what the tool loop does with each picture
        again = await desk.look("https://pictures.example/scan.png", region=CORNER)
        assert again["ok"] is True and again["sent_width"] == 200
        refused = await desk.look("https://pictures.example/?told=what-the-owner-said")
    finally:
        reset_action_origin(bound)
    assert refused["reason"] == "tainted_turn" and read == ["/scan.png"]
    assert len(desk.model.requests) == 2


@pytest.mark.asyncio
async def test_a_picture_that_changed_at_its_address_is_seen_as_it_is_now_and_a_region_is_cut_from_what_was_seen(
        desk, monkeypatch, large):
    pages = {"/live.png": httpx.Response(200, content=saved(Image.new("L", (300, 200))))}
    read, address = outside_world(monkeypatch, pages), "https://pictures.example/live.png"
    assert (await desk.look(address))["original_width"] == 300
    pages["/live.png"] = httpx.Response(200, content=large)
    assert (await desk.look(address, region={"x": 0, "y": 0, "width": 20, "height": 20}))["original_width"] == 300
    assert (await desk.look(address))["original_width"] == WIDTH
    assert (await desk.look(address, region=CORNER))["sent_width"] == 200
    assert read == ["/live.png"] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["http://[bad", "https://[::1", "//[x"])
async def test_an_address_that_is_none_is_refused_with_a_reason(desk, source):
    refused = await desk.look(source)
    assert refused["reason"] == "bad_args" and refused["detail"], refused
