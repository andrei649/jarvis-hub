"""P4 — Creative / Publishing pack: a planner with provenance + a publish-is-held rail.

The pipeline plans stages (script→…→export) and per-platform export-pack *specs* with
provenance — never faking generated media (everything carries ``generated: False``). The
governance test proves the publishing-safety property with real primitives: the pipeline
drafts/plans freely (GRANT), but the terminal **release** (publishing to the world) is
QUEUED by the real kernel — nothing is auto-published on the user's behalf.

The last part renders those packs from one approved cut through the route a person uses: the cut
is a real little MP4 that a fake provider returns for an approved card, and each file is measured
again here, apart from the product's own measuring.
"""

import json
import os
import shutil
import struct
import subprocess
import tempfile
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.creative import (
    EXPORT_TARGETS,
    build_export_packs,
    plan_pipeline,
    release_action_payload,
    validate_asset,
)
from agents.core.kernel import Action, Verdict, authorize
from agents.core.observability import capability_registry as cr
from agents.core.observability.reality_harness import CASES, run_reality
from agents.core.security.capability import KillSwitch
from tests.test_hermes_video_generation import _approve, video  # noqa: F401 - `video` is a fixture

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="local ffmpeg not installed")


# ── pipeline plan ──────────────────────────────────────────────────────────────
def test_plan_has_ordered_stages_chained_by_provenance():
    plan = plan_pipeline({"goal": "Launch teaser", "inputs": ["brand_book.md", "demo.mp4"]})
    assert [s["id"] for s in plan["stages"]] == ["script", "image_prompts", "render", "assemble", "export"]
    assert plan["stages"][0]["inputs"] == ["brand_book.md", "demo.mp4"]   # first stage takes the brief
    assert plan["stages"][1]["inputs"] == ["<script>"]                    # each stage feeds the next
    assert plan["slug"] == "launch-teaser"


#: A mock product launch, told the way the brag pages document a launch video: a hook, the product,
#: what it does and a closing call, 15 to 25 seconds in all, in a landscape and a vertical format.
_KEY_MESSAGE = "Meet Nerva: your house, your model"
_LAUNCH = {
    "goal": "Launch Nerva 2.0 to people who run their own server",
    "platforms": ["youtube", "instagram"],
    "inputs": ["README.md"],
    "scenes": [
        {"id": "hook", "seconds": 4, "caption": "Your assistant lives in someone else's cloud"},
        {"id": "reveal", "seconds": 6, "caption": _KEY_MESSAGE, "transition": "dissolve"},
        {"id": "demo", "seconds": 8, "transition": "teleport"},
        {"id": "close", "seconds": 4, "caption": "Start tonight"},
    ],
    "base_lang": "en",
    "target_langs": ["ro"],
}


@pytest.fixture
def creative_api():
    from fastapi import FastAPI

    from agents.core.routers import creative
    from agents.core.routers._deps import user_guard

    app = FastAPI()
    app.include_router(creative.router)
    app.dependency_overrides[user_guard] = lambda: None
    return TestClient(app)


def test_a_launch_brief_becomes_a_storyboard_that_carries_the_key_message(creative_api):
    r = creative_api.post("/api/creative/plan", json=_LAUNCH)
    assert r.status_code == 200
    plan = r.json()
    assert plan["goal"] == _LAUNCH["goal"]
    board = plan["storyboard"]

    scenes = board["assembly"]["scenes"]
    assert [s["id"] for s in scenes] == ["hook", "reveal", "demo", "close"]
    assert [s["start"] for s in scenes] == sorted(s["start"] for s in scenes)
    assert 15 <= board["runtime_seconds"] == scenes[-1]["end"] <= 25
    assert board["assembly"]["unknown_transitions"] == ["teleport"]        # named, and planned as a cut
    assert [(p["target"], p["aspect"]) for p in plan["exports"]] == [("youtube", "16:9"), ("instagram", "9:16")]

    reveal = scenes[1]
    tracks = {t["lang"]: t for t in board["localization"]["tracks"]}
    assert list(tracks) == ["en", "ro"]
    for lang, track in tracks.items():
        said = [c for c in track["cues"] if c["text"] == _KEY_MESSAGE]
        assert len(said) == 1, lang
        assert reveal["start"] <= said[0]["start"] < said[0]["end"] <= reveal["end"], lang
        assert len(track["cues"]) == 3                                     # the scene without a caption has none
    assert (tracks["en"]["needs_translation"], tracks["ro"]["needs_translation"]) == (False, True)
    # Still a plan: no stage, scene, track or pack claims a file.
    assert '"generated":true' not in r.text.replace(" ", "").lower()


def test_a_brief_without_scenes_gets_no_invented_storyboard(creative_api):
    brief = {k: v for k, v in _LAUNCH.items() if k != "scenes"}
    assert "storyboard" not in creative_api.post("/api/creative/plan", json=brief).json()


@pytest.mark.parametrize("bad", [
    {"seconds": 0}, {"seconds": -1}, {"caption": "no length"}, {"seconds": 1, "caption": "x" * 501}, "hook",
])
def test_a_scene_that_cannot_be_planned_whole_is_refused(creative_api, bad):
    r = creative_api.post("/api/creative/plan", json={**_LAUNCH, "scenes": [bad]})
    assert r.status_code == 422


def test_nothing_is_faked_as_generated():
    plan = plan_pipeline({"goal": "x", "platforms": ["youtube"]})
    assert all(s["generated"] is False for s in plan["stages"])
    assert all(p["generated"] is False for p in plan["exports"])
    assert plan["provenance"]["generated"] is False


def test_export_packs_specs_for_known_targets_only():
    packs = build_export_packs("My Demo", ["youtube", "instagram", "readme", "tiktok"])
    targets = [p["target"] for p in packs]
    assert targets == ["youtube", "instagram", "readme"]   # tiktok unmodeled → dropped, not invented
    yt = next(p for p in packs if p["target"] == "youtube")
    assert yt["aspect"] == "16:9" and yt["filename"] == "my-demo-youtube.mp4"
    ig = next(p for p in packs if p["target"] == "instagram")
    assert ig["aspect"] == "9:16" and ig["format"] == "mp4"
    readme = next(p for p in packs if p["target"] == "readme")
    assert readme["format"] == "png" and readme["caption_kind"] == "markdown-embed"


def test_empty_or_garbage_brief_is_honest():
    assert plan_pipeline(None)["slug"] == "short-video"        # falls back to the format
    assert plan_pipeline({})["exports"][0]["target"] == "youtube"   # default platforms
    # an all-unknown platform list still yields a readme pack (never an empty/invented plan)
    assert plan_pipeline({"goal": "g", "platforms": ["tiktok"]})["exports"][0]["target"] == "readme"


def test_known_export_targets_are_the_three_ac_platforms():
    assert set(EXPORT_TARGETS) == {"youtube", "instagram", "readme"}


# ── governance rail: publish is held, drafting is free (real policy + kernel) ───
def _authorize(action):
    d = tempfile.mkdtemp(prefix="creative-gov-")
    try:
        ks = KillSwitch(path=os.path.join(d, "kill.json"))  # isolated, not halted
        return authorize(action, kill_switch=ks, policy=AutonomyPolicy())
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_release_is_queued_drafting_is_granted():
    plan = plan_pipeline({"goal": "teaser", "platforms": ["youtube"]})
    draft = _authorize(Action(kind="creative.draft", title="draft script", scope="global"))
    release = _authorize(Action(kind="release.publish", title="release campaign to youtube",
                                scope="global", payload=release_action_payload(plan["exports"][0])))
    assert draft.verdict is Verdict.GRANT                # planning/drafting runs freely
    assert release.verdict is Verdict.QUEUE              # publishing to the world is held
    assert "IRREVERSIBLE_OR_MONEY" in (release.reason or "")


# ── the reality case promotes the creative capability to VERIFIED ──────────────
def teardown_function():
    cr.clear_verifications()
    cr._OVERRIDES.clear()


async def test_creative_reality_case_present_and_passes():
    case = next((c for c in CASES if c.name == "creative-release-queued"), None)
    assert case is not None, "the P4 publish-is-held reality case must be registered"
    assert case.capability_id == "plugin:social_x" and case.live is False
    out = await run_reality([case], now="2026-06-28T00:00:00+00:00")
    assert out["passed"] == 1 and out["total"] == 1 and "plugin:social_x" in out["promoted"]


# ── the packs as files, from one approved cut ──────────────────────────────────
def _clip(path, *, seconds, rate=10, size="320x180", sound=False, sound_seconds=None):
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"color=c=0x20a040:s={size}:d={seconds}:r={rate}",
         *(["-f", "lavfi", "-i", f"sine=frequency=440:duration={sound_seconds or seconds}"] if sound else []),
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         *(["-c:a", "aac"] if sound else []), str(path)], check=True)
    return path.read_bytes()


def _probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_type,codec_name,width,height:format=duration,format_name",
                          "-of", "json", str(path)], check=True, capture_output=True).stdout
    found = json.loads(out)
    picture = next(s for s in found["streams"] if s["codec_type"] == "video")
    return SimpleNamespace(size=(picture["width"], picture["height"]), codec=picture["codec_name"],
                           seconds=float(found["format"]["duration"]), container=found["format"]["format_name"],
                           sound=any(s["codec_type"] == "audio" for s in found["streams"]))


@pytest.fixture
def studio(video, monkeypatch):  # noqa: F811
    """The hub's routes over the real queue, worker, kernel and media store of ``video``."""
    from agents import web

    monkeypatch.setenv("JARVIS_HOME", str(video.root))
    orch = SimpleNamespace(autonomy=video.worker, autonomy_queue=video.queue, kill_switch=None,
                           capabilities=None, intent_log=None)
    monkeypatch.setattr(web, "orch", orch, raising=False)
    client = TestClient(web.app)

    async def cut(data, *, prompt="a red fox runs"):
        video.state.video, video.state.polls = data, 0
        task = await _approve(video, video.runtime.submit({"prompt": prompt, "duration": 5}, "user"))
        assert task.result["status"] == "ok", task.result
        return task.result["result"]["catalog_id"]

    def export(cut_id, targets=("youtube", "instagram", "readme"), title="Launch teaser"):
        return client.post("/api/creative/export-packs", json={"title": title, "targets": list(targets), "cut": cut_id})

    return SimpleNamespace(cut=cut, export=export, client=client, video=video, orch=orch,
                           files=lambda: sorted((video.root / "media" / "generated").glob("*")),
                           tasks=lambda: len(video.queue.list(limit=100)))


@needs_ffmpeg
async def test_one_approved_cut_gives_a_youtube_mp4_an_instagram_mp4_and_a_readme_png_at_1200x630(studio, tmp_path):
    cut_id = await studio.cut(_clip(tmp_path / "cut.mp4", seconds=1.5, sound=True))
    cards = studio.tasks()

    answer = studio.export(cut_id)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    packs = {p["target"]: p for p in body["packs"]}
    assert all(p["generated"] is True for p in packs.values()), packs
    assert body["published"] is False and body["cut"]["artifact_id"] == cut_id

    expected = {"youtube": (1920, 1080), "instagram": (1080, 1920), "readme": (1200, 630)}
    for target, size in expected.items():
        pack = packs[target]
        got = studio.client.get(f"/api/artifacts/{pack['artifact_id']}/blob")
        assert got.status_code == 200 and len(got.content) == pack["measured"]["bytes"]
        assert (pack["measured"]["width"], pack["measured"]["height"]) == size
        if target == "readme":
            assert got.headers["content-type"] == "image/png" and got.content[:8] == b"\x89PNG\r\n\x1a\n"
            assert struct.unpack(">II", got.content[16:24]) == size
            from io import BytesIO

            from PIL import Image
            picture = Image.open(BytesIO(got.content)).convert("RGB")
            # the frame of the cut, whole: scaled to fit, with black at the sides
            assert picture.getpixel((600, 315))[1] > 100 and max(picture.getpixel((5, 315))) < 20
        else:
            saved = tmp_path / f"{target}.mp4"
            saved.write_bytes(got.content)
            seen = _probe(saved)
            assert seen.size == size and seen.codec == "h264" and "mp4" in seen.container
            assert abs(seen.seconds - 1.5) < 0.2 and seen.sound
            assert pack["measured"]["seconds"] == pytest.approx(seen.seconds, abs=0.01)
        assert validate_asset(target, pack["asset"]) == []      # the publish check takes the file as it is

    # Nothing was published or put up for approval, and the plan itself still claims nothing.
    assert studio.tasks() == cards
    plan = studio.client.post("/api/creative/plan", json={"goal": "Launch teaser", "platforms": list(expected)}).json()
    assert all(p["generated"] is False for p in plan["exports"])
    specs = studio.export("").json()["packs"]
    assert all(p["generated"] is False and "artifact_id" not in p for p in specs)

    # Asked again, the same files answer; one that was lost is made again.
    files = studio.files()
    again = {p["target"]: p for p in studio.export(cut_id).json()["packs"]}
    assert studio.files() == files
    assert {t: p["artifact_id"] for t, p in again.items()} == {t: p["artifact_id"] for t, p in packs.items()}
    next(p for p in files if p.suffix == ".png").unlink()
    remade = studio.export(cut_id, ["readme"]).json()["packs"][0]
    assert remade["generated"] is True and remade["reused"] is False
    assert studio.client.get(f"/api/artifacts/{remade['artifact_id']}/blob").status_code == 200


@needs_ffmpeg
async def test_a_cut_longer_than_a_platform_takes_is_refused_there_with_the_reason_and_not_trimmed(studio, tmp_path):
    cut_id = await studio.cut(_clip(tmp_path / "long.mp4", seconds=95, rate=1, size="64x36"))
    packs = {p["target"]: p for p in studio.export(cut_id, ["instagram", "readme"]).json()["packs"]}
    refused = packs["instagram"]
    assert refused["generated"] is False and "artifact_id" not in refused
    assert refused["refused"]["code"] == "too_long"
    assert "95 s" in refused["refused"]["reason"] and "at most 90 s" in refused["refused"]["reason"]
    assert packs["readme"]["generated"] is True                 # one refusal does not stop the others


@needs_ffmpeg
async def test_a_cut_whose_sound_outlasts_its_picture_still_gives_the_readme_a_still(studio, tmp_path):
    cut_id = await studio.cut(_clip(tmp_path / "cut.mp4", seconds=1, sound=True, sound_seconds=4))
    pack = studio.export(cut_id, ["readme"]).json()["packs"][0]
    assert pack["generated"] is True, pack
    assert (pack["measured"]["width"], pack["measured"]["height"]) == (1200, 630)


@needs_ffmpeg
async def test_a_file_over_the_storage_limit_or_of_another_size_is_refused_and_not_kept(studio, tmp_path, monkeypatch):
    from agents.core.artifact_store import MAX_UPLOAD
    from agents.core.creative import export_render

    assert export_render.MAX_PACK_BYTES == MAX_UPLOAD == 16 * 1024 * 1024
    cut_id = await studio.cut(_clip(tmp_path / "cut.mp4", seconds=0.5))
    before = studio.files()

    monkeypatch.setattr(export_render, "MAX_PACK_BYTES", 1000)
    pack = studio.export(cut_id, ["youtube"]).json()["packs"][0]
    assert pack["generated"] is False and pack["refused"]["code"] == "over_storage_limit"
    assert "the media store keeps" in pack["refused"]["reason"]
    monkeypatch.setattr(export_render, "MAX_PACK_BYTES", MAX_UPLOAD)

    real = export_render._pack_command
    monkeypatch.setattr(export_render, "_pack_command",
                        lambda *a: [str(x).replace("1200:630", "1200:628") for x in real(*a)])
    pack = studio.export(cut_id, ["readme"]).json()["packs"][0]
    assert pack["generated"] is False and pack["refused"]["code"] == "wrong_size"
    assert "1200x628" in pack["refused"]["reason"] and "1200x630" in pack["refused"]["reason"]
    assert studio.files() == before


@pytest.mark.parametrize("measured,code,says", [
    ({"bytes": 16 * 1024 * 1024 + 1}, "over_storage_limit", "16.0 MB"),
    ({"format": "hevc"}, "wrong_format", "hevc"),
    ({"width": 1920, "height": 1080}, "wrong_size", "1920x1080"),
    ({"seconds": 90.5}, "too_long", "90.5 s"),
    ({"seconds": 3.0}, "wrong_length", "3 s"),
])
def test_each_measured_fact_is_held_against_the_pack(measured, code, says):
    from agents.core.creative.export_render import ExportRefused, check_pack

    good = {"format": "mp4", "width": 1080, "height": 1920, "seconds": 10.0, "bytes": 16 * 1024 * 1024}
    check_pack("instagram", good, cut_seconds=10.0)
    with pytest.raises(ExportRefused) as refused:
        check_pack("instagram", {**good, **measured}, cut_seconds=10.0)
    assert refused.value.code == code and says in refused.value.message


async def test_only_a_cut_a_person_approved_is_rendered_and_a_stopped_or_paused_hub_renders_nothing(studio, monkeypatch):
    from agents.core import estop
    from agents.core.creative import export_render
    from agents.core.media_catalog import MediaCatalog

    def no_ffmpeg(*_a, **_k):
        raise AssertionError("ffmpeg must not start")

    monkeypatch.setattr(export_render, "_run_ffmpeg", no_ffmpeg)
    monkeypatch.setattr(export_render, "_probe", no_ffmpeg)
    monkeypatch.setattr(export_render.shutil, "which", lambda name: f"/usr/bin/{name}")    # on any machine
    data = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + b"\x00" * 200
    cut_id = await studio.cut(data)
    made = studio.files()[0]

    def refused(cut, status, reason):
        answer = studio.export(cut)
        assert (answer.status_code, answer.json()["reason"]) == (status, reason), answer.text
        assert answer.json()["error"] and "packs" not in answer.json()

    refused("md-000000000000", 404, "cut_not_found")
    refused("../../etc/passwd", 404, "cut_not_found")
    # A row that borrows the approved task's number is not what was approved.
    catalog = MediaCatalog(studio.video.root / "media" / "catalog.json")
    row = catalog.get(cut_id)
    for number, meta in enumerate(({"task_id": row["meta"]["task_id"]}, {}, {"task_id": 999}), start=1):
        catalog.add(kind="video", prompt="x", path=str(made), now=1.0, sha256=row["sha256"],
                    record_id=f"md-{number:012x}", meta=meta)
        refused(f"md-{number:012x}", 409, "cut_not_approved")

    task = studio.video.queue.get(row["meta"]["task_id"])
    for wrong in ({"decided_by": "policy"}, {"decided_by": None}, {"decision": "reject"}, {"status": "failed"}):
        with monkeypatch.context() as patch:
            patch.setattr(studio.video.queue, "get", lambda _id, wrong=wrong: SimpleNamespace(**{**vars(task), **wrong}))
            refused(cut_id, 409, "cut_not_approved")

    with monkeypatch.context() as patch:
        patch.setenv("JARVIS_SYSTEM_PROFILE", "gaming")
        refused(cut_id, 409, "paused")
    estop.engage("test")
    try:
        refused(cut_id, 409, "estop_engaged")
    finally:
        estop.disengage()
    studio.orch.kill_switch = SimpleNamespace(is_halted=lambda *_a, **_k: True, check=lambda *_a, **_k: None)
    refused(cut_id, 409, "not_allowed")
    studio.orch.kill_switch = None
    with monkeypatch.context() as patch:
        patch.setattr(export_render.shutil, "which", lambda _name: None)
        refused(cut_id, 503, "ffmpeg_missing")
    with export_render._RENDERING:                              # one export at a time; the second is told so
        refused(cut_id, 429, "busy")
    with monkeypatch.context() as patch:
        patch.setattr("agents.core.session_access.kept_apart", lambda: True)
        refused(cut_id, 404, "cut_not_found")
    made.write_bytes(data + b"changed")
    refused(cut_id, 409, "cut_changed")
