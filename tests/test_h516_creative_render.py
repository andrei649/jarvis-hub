"""H516: a storyboard becomes one video of the media catalog, through the hub's routes.

The queue, the worker, the kernel and the media store are the real ones, and so are ffmpeg and ffprobe. The
video services are the stand-ins of ``test_hermes_video_generation`` behind the hub's own egress path: a real
small MP4 comes back, and no request leaves the machine.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from agents.core import estop
from agents.core.creative import render_job
from agents.core.creative.video_generation import matches as is_clip
from agents.core.media_catalog import MediaCatalog
from tests.test_hermes_video_generation import video  # noqa: F401 — the queue and the stand-ins

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                reason="local ffmpeg and ffprobe not installed")


def _png(colour) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 64), colour).save(out, format="PNG")
    return out.getvalue()


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    """A real clip by its length in seconds, made once."""
    folder, made = tmp_path_factory.mktemp("clips"), {}

    def clip(seconds: int) -> bytes:
        if seconds not in made:
            path = folder / f"{seconds}.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color=c=green:s=64x36:d={seconds}:r=12",
                            "-f", "lavfi", "-i", f"sine=duration={seconds}", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt",
                            "yuv420p", "-c:a", "aac", str(path)], check=True)
            made[seconds] = path.read_bytes()
        return made[seconds]

    return clip


@pytest.fixture
def studio(video, clips, monkeypatch):  # noqa: F811
    from agents import web

    monkeypatch.setenv("JARVIS_HOME", str(video.root))
    # The encoder's work grows with the picture. One test below renders at the real size.
    monkeypatch.setattr(render_job, "SIZES", {"16:9": (256, 144), "9:16": (720, 1280), "1:1": (144, 144)})
    orch = SimpleNamespace(autonomy=video.worker, autonomy_queue=video.queue, cloud_videos=video.runtime, kill_switch=None,
                           capabilities=None, intent_log=None)
    monkeypatch.setattr(web, "orch", orch, raising=False)
    executor = video.worker.executor.__self__
    # As the hub wires it (``wire_cloud_video``): a clip has its own guard, every other card the worker's.
    executor.execution_guard = lambda task: (video.runtime.guard if is_clip(task) else video.worker.execution_allowed)(task)
    render_job.wire_storyboard_render(orch, executor)
    client, catalog = TestClient(web.app), MediaCatalog(video.root / "media" / "catalog.json")
    generated = video.root / "media" / "generated"
    generated.mkdir(parents=True, exist_ok=True)
    video.state.video = clips(5)

    def keep(data: bytes, kind="image", *, suffix="png") -> str:
        digest = hashlib.sha256(data).hexdigest()
        path = generated / f"{digest[:32]}.{suffix}"
        path.write_bytes(data)
        return catalog.add(kind=kind, prompt="kept", path=str(path), now=time.time(), sha256=digest, meta={})["id"]

    def ask(*scenes, status=202, **more):
        answer = client.post("/api/creative/render", json={"title": "Launch teaser", "scenes": list(scenes), **more})
        assert answer.status_code == status, answer.text
        return answer.json()

    def state(job):
        return client.get(f"/api/creative/render/{job['id']}").json()

    def cards():
        return sorted(video.queue.list(status="blocked"), key=lambda task: task.id)

    async def answer(action="accept"):
        """The owner answers every card that waits now, and the worker runs."""
        waiting = cards()
        for card in waiting:
            video.state.polls = 0
            await video.worker.apply_decision(card.id, action, decided_by="test owner")
            await video.worker.tick()
        return waiting

    def go_on(job, status=202):
        answered = client.post(f"/api/creative/render/{job['id']}/continue")
        assert answered.status_code == status, answered.text
        return answered.json()

    return SimpleNamespace(
        client=client, video=video, orch=orch, executor=executor, keep=keep, ask=ask, state=state, cards=cards, answer=answer,
        go_on=go_on, catalog=catalog, generated=generated,
        posts=lambda: [r for r in video.requests if r.method == "POST"],
        rendered=lambda: [row for row in catalog.all() if row["backend"] == render_job.BACKEND])


def _seconds(client, artifact_id, folder) -> float:
    blob = client.get(f"/api/artifacts/{artifact_id}/blob")
    assert blob.status_code == 200 and blob.headers["content-type"] == "video/mp4"
    path = folder / "answer.mp4"
    path.write_bytes(blob.content)
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                                check=True, capture_output=True, text=True).stdout)


async def test_a_plan_with_one_prompt_scene_and_one_still_becomes_a_playable_mp4(studio, tmp_path):
    picture = studio.keep(_png("red"))
    job = studio.ask({"id": "title", "source": picture, "seconds": 2, "caption": "Meet Nerva"},
                     {"id": "fox", "prompt": "a red fox runs", "seconds": 4.5, "transition": "dissolve"})
    # The clip's card first, with its price; nothing is sent and the render is not asked for yet.
    [card] = studio.cards()
    assert job["state"] == "waiting_for_clips" and job["clips_cost_usd"] == card.payload["amount"] == pytest.approx(0.30)
    assert [scene["state"] for scene in job["scenes"]] == ["ready", "waiting"] and studio.posts() == []
    await studio.answer()
    # The clip is made, so the render is asked for by itself; its card names both files.
    [card] = studio.cards()
    waiting = studio.state(job)
    clip = waiting["scenes"][1]["media"]
    assert waiting["state"] == "waiting_for_your_yes" and waiting["render_task_id"] == card.id
    shown = card.payload["preview"]
    assert picture in shown["scene 1 (title)"] and clip in shown["scene 2 (fox)"] and "after a dissolve" in shown["scene 2 (fox)"]
    assert "6 s" in card.title and studio.rendered() == []
    await studio.answer()

    done = studio.state(job)
    assert done["state"] == "done" and done["generated"] is True and done["published"] is False, done
    assert _seconds(studio.client, done["video"]["artifact_id"], tmp_path) == pytest.approx(done["seconds"], abs=0.1) == 6.0
    assert "Meet Nerva" in done["captions"][0]["srt"]
    [row] = studio.rendered()
    sources = {item["id"]: item["sha256"] for item in studio.catalog.all()}
    assert row["id"] == done["video"]["artifact_id"] and row["meta"]["task_id"] == card.id
    assert row["meta"]["inputs"] == [f"{picture} {sources[picture]}", f"{clip} {sources[clip]}"]
    assert len(studio.posts()) == 1                                       # one paid clip, asked for once


async def test_two_pictures_and_a_clip_need_one_yes(studio, clips, tmp_path):
    clip = studio.keep(clips(5), "video", suffix="mp4")
    job = studio.ask({"source": studio.keep(_png("red")), "seconds": 1}, {"source": clip, "seconds": 2, "transition": "wipe"},
                     {"source": studio.keep(_png("blue")), "seconds": 1, "transition": "fadeblack"}, aspect="9:16")
    assert len(await studio.answer()) == 1 and studio.cards() == []
    done = studio.state(job)
    assert done["state"] == "done" and (done["video"]["width"], done["video"]["height"]) == (720, 1280)
    assert _seconds(studio.client, done["video"]["artifact_id"], tmp_path) == pytest.approx(2.5, abs=0.1)
    assert done["video"]["sound"] is True and studio.video.requests == []
    # The export files are made from it, as from any video a person approved.
    packs = studio.client.post("/api/creative/export-packs", json={"title": "teaser", "targets": ["youtube", "instagram", "readme"],
                                                                   "cut": done["video"]["artifact_id"]}).json()["packs"]
    assert [pack["generated"] for pack in packs] == [True, True, True], packs
    # The worker may run a card again when the hub stopped before its answer was written: no second video.
    task = studio.video.queue.get(done["render_task_id"])
    files = sorted(studio.generated.iterdir())
    again = await studio.executor.resolve("media.video")(task)
    assert again["status"] == "ok" and again["video"]["artifact_id"] == done["video"]["artifact_id"]
    assert sorted(studio.generated.iterdir()) == files


@pytest.mark.parametrize("what", ["declined", "emergency stop", "picture changed", "picture gone", "record changed"])
async def test_nothing_is_rendered_without_the_yes_the_card_and_the_same_files(studio, monkeypatch, what):
    picture = studio.keep(_png("red"))
    job = studio.ask({"source": picture, "seconds": 1})
    [card] = studio.cards()
    path = studio.catalog.get(picture)["path"]
    if what == "declined":
        await studio.answer("reject")
    else:
        await studio.video.worker.apply_decision(card.id, "accept", decided_by="test owner")
        if what == "emergency stop":
            monkeypatch.setattr(render_job.estop, "is_engaged", lambda: True)
        elif what == "picture changed":
            studio.catalog.remove(picture)
            other = _png("blue")
            Path(path).write_bytes(other)
            studio.catalog.add(kind="image", prompt="kept", path=path, now=1.0, record_id=picture, meta={},
                               sha256=hashlib.sha256(other).hexdigest())
        elif what == "picture gone":
            Path(path).unlink()
        else:
            jobs = render_job.RenderJobs.of(studio.orch)
            record = jobs._load(job["id"])
            record["scenes"][0]["seconds"] = 9
            jobs._save(record)
        await studio.video.worker.tick()
    ended = studio.state(job)
    assert ended["state"] == "stopped" and ended["why"] and ended["can_continue"] and studio.rendered() == []
    assert not list(studio.generated.glob("*.mp4"))
    if what == "declined":
        assert "declined" in ended["why"]
        assert studio.go_on(job)["state"] == "waiting_for_your_yes"        # and asks again only when told to
        await studio.answer()
        assert studio.state(job)["state"] == "done"


async def test_a_restart_between_the_clip_and_the_render_pays_for_one_clip(studio, monkeypatch):
    job = studio.ask({"prompt": "a red fox runs", "seconds": 5})
    monkeypatch.setattr(render_job.RenderJobs, "clip_made", lambda *_a: (_ for _ in ()).throw(RuntimeError("the hub stopped here")))
    await studio.answer()
    held = studio.state(job)
    assert held["state"] == "clips_ready" and held["scenes"][0]["media"] and studio.cards() == []
    assert studio.go_on(job)["state"] == "waiting_for_your_yes" and studio.go_on(job)["state"] == "waiting_for_your_yes"
    assert len(await studio.answer()) == 1
    assert studio.state(job)["state"] == "done" and len(studio.posts()) == 1


async def test_a_declined_clip_stops_the_storyboard_until_the_owner_goes_on(studio):
    job = studio.ask({"source": studio.keep(_png("red")), "seconds": 1}, {"id": "fox", "prompt": "a red fox runs", "seconds": 5})
    await studio.answer("reject")
    stopped = studio.state(job)
    assert stopped["state"] == "stopped" and "scene 2 (fox) was declined" in stopped["why"]
    assert studio.cards() == [] and studio.posts() == [] and studio.rendered() == []
    assert studio.go_on(job)["state"] == "waiting_for_clips" and len(studio.cards()) == 1
    await studio.answer()
    await studio.answer()
    assert studio.state(job)["state"] == "done" and len(studio.posts()) == 1


async def test_a_clip_that_comes_back_too_short_is_named_and_kept(studio, clips):
    studio.video.state.video = clips(1)
    job = studio.ask({"id": "fox", "prompt": "a red fox runs", "seconds": 5})
    await studio.answer()
    stopped = studio.state(job)
    assert stopped["state"] == "stopped" and "lasts 1 s, and the scene 5 s" in stopped["why"]
    assert studio.cards() == [] and studio.catalog.get(stopped["scenes"][0]["media"]) is not None


def test_what_cannot_be_made_is_refused_by_name_before_any_card(studio, clips, monkeypatch):
    red, short = studio.keep(_png("red")), studio.keep(clips(1), "video", suffix="mp4")
    fox = {"prompt": "a red fox runs", "seconds": 5}
    still = {"source": red, "seconds": 2}
    for scenes, reason, said in [
        ([still, {**still, "transition": "spiral"}], "transition_unsupported", "'spiral'"),
        ([still, {**still, "seconds": 0.5, "transition": "fade"}], "transition_too_long", "'fade'"),
        ([{**still, "transition": "fade"}], "transition_on_first_scene", "'fade'"),
        ([{"source": "md-000000000000", "seconds": 2}], "media_not_found", "md-000000000000"),
        ([{"source": "../../etc/passwd", "seconds": 2}], "media_not_found", "passwd"),
        ([{"source": short, "seconds": 4}], "clip_too_short", "lasts 1 s, and the scene 4 s"),
        ([{"id": "Opening", "seconds": 2}], "scene_needs_one_source", "Scene 1 (Opening)"),
        ([{**still, **fox}], "scene_needs_one_source", "Scene 1"),
        ([{**still, "seconds": 181}], "too_long", "180 s"),
        ([still, {**fox, "model": "ltx-2.5"}], "price_unverified", "Scene 2"),
        ([fox, {**fox, "seconds": 40}], "clip_too_short", "at most 15 s"),
        ([fox, {**fox, "prompt": "write fal-fixture-key on a wall"}], "prompt_screening_refused", "Scene 2"),
        ([{**fox, "image": "md-000000000000"}], "invalid_image_input", "Scene 1"),
        ([{**fox, "references": [red]}], "unsupported_video_option", "Scene 1"),
        ([{**still, "image": red}], "scene_needs_words", "Scene 1"),
    ]:
        answer = studio.ask(*scenes, status=404 if reason == "media_not_found" else 422)
        assert answer["reason"] == reason and said in answer["error"], answer
    with monkeypatch.context() as quiet:
        quiet.delenv("JARVIS_VIDEO_PROVIDER")
        assert studio.ask(fox, status=422)["reason"] == "no_video_provider"
    with monkeypatch.context() as bare:
        bare.setattr("agents.core.creative.export_render.shutil.which", lambda name: None)
        assert studio.ask(fox, status=503)["reason"] == "ffmpeg_missing"
    with monkeypatch.context() as stopped:
        stopped.setattr(estop, "is_engaged", lambda: True)
        assert studio.ask(fox, status=409)["reason"] == "estop_engaged"
    with monkeypatch.context() as guest:
        guest.setattr("agents.core.session_access.kept_apart", lambda: True)
        assert studio.ask(still, status=404)["reason"] == "render_not_found"
        assert studio.client.get("/api/creative/render").status_code == 404
    assert studio.video.queue.list(limit=100) == [] and studio.video.requests == []
    assert studio.client.get("/api/creative/render").json() == {"renders": []}


async def test_a_stop_while_another_clip_is_open_does_not_stay_on_the_storyboard(studio, monkeypatch):
    job = studio.ask({"prompt": "a red fox", "seconds": 5}, {"prompt": "a blue fox", "seconds": 5})
    first, _second = studio.cards()
    await studio.video.worker.apply_decision(first.id, "accept", decided_by="test owner")
    with monkeypatch.context() as stopped:         # it came while the first clip was being made
        stopped.setattr(render_job, "_check_open", lambda _kernel: (_ for _ in ()).throw(
            render_job.ExportRefused("estop_engaged", "The emergency stop is on, so nothing is rendered.", 409)))
        await studio.video.worker.tick()
    going = studio.state(job)
    assert [scene["state"] for scene in going["scenes"]] == ["ready", "waiting"]
    assert going["state"] == "waiting_for_clips" and going["why"] == ""


async def test_going_on_with_another_service_asks_for_the_shortest_clip_it_makes(studio, monkeypatch):
    """Veo makes 6 seconds for a scene of 5. xAI makes 5, so 5 are ordered and paid."""
    job = studio.ask({"prompt": "a red fox runs", "seconds": 5, "model": "veo3.1"})
    [card] = studio.cards()
    assert card.payload["video"]["body"]["billed_seconds"] == 6
    await studio.answer("reject")
    jobs = render_job.RenderJobs.of(studio.orch)
    record = jobs._load(job["id"])
    record["scenes"][0]["clip"]["model"] = ""
    jobs._save(record)
    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", "xai")
    studio.go_on(job)
    [card] = studio.cards()
    assert card.payload["video"]["body"]["billed_seconds"] == 5 and card.payload["amount"] == pytest.approx(0.35)


def test_a_clip_the_queue_refuses_takes_back_the_ones_asked_before_it(studio, monkeypatch):
    asked, submit = [], studio.video.runtime.submit

    def second_is_refused(args, origin, **more):
        asked.append(args)
        if len(asked) == 2:
            raise ValueError("no")
        return submit(args, origin, **more)

    monkeypatch.setattr(studio.video.runtime, "submit", second_is_refused)
    fox = {"prompt": "a red fox runs", "seconds": 5}
    assert studio.ask(fox, {**fox, "prompt": "a blue fox"}, status=422)["reason"] == "clip_refused"
    assert [task.status for task in studio.video.queue.list(limit=10)] == ["rejected"]
    assert studio.client.get("/api/creative/render").json() == {"renders": []}


def test_the_same_storyboard_sent_twice_asks_once(studio):
    fox = {"prompt": "a red fox runs", "seconds": 5}
    first, second = studio.ask(fox), studio.ask(fox)
    assert second["id"] == first["id"] and second["already_asked"] is True and len(studio.cards()) == 1
    assert [job["id"] for job in studio.client.get("/api/creative/render").json()["renders"]] == [first["id"]]


def test_the_same_storyboard_sent_at_the_same_moment_asks_once(studio):
    scenes = [{"prompt": f"fox {number}", "seconds": 5} for number in (1, 2)]
    together, answers = threading.Barrier(3), []

    def send():
        together.wait()
        answers.append(render_job.RenderJobs.of(studio.orch).start({"title": "t", "scenes": [dict(scene) for scene in scenes]}))

    threads = [threading.Thread(target=send) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len({answer["id"] for answer in answers}) == 1 and len(answers) == 3 and len(studio.cards()) == 2


@pytest.mark.parametrize("provider, scenes", [
    ("xai", ["text", "image", "reference"]), ("fal", ["text", "image"]), ("deepinfra", ["text", "image"])])
async def test_each_route_of_a_service_makes_a_clip_that_ends_up_in_the_video(studio, monkeypatch, provider, scenes):
    from agents.vendor.hermes_compat import video_clock

    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", provider)
    monkeypatch.setenv("DEEPINFRA_API_KEY", "di-fixture-key")
    monkeypatch.setattr(video_clock, "MAX_SLEEP_SECONDS", 0.01)
    monkeypatch.setattr("tests.test_hermes_video_generation.MP4", studio.video.state.video)   # what its DeepInfra answers
    studio.video.state.provider, studio.video.state.bodies = provider, []
    red, blue = _png("red"), _png("blue")
    ways = {"text": {}, "image": {"image": studio.keep(red)}, "reference": {"references": [studio.keep(red), studio.keep(blue)]}}
    model = {"model": "Wan-AI/Wan3.0-Video"} if provider == "deepinfra" else {}
    job = studio.ask(*({"prompt": f"a fox, by {way}", "seconds": 5, **ways[way], **model} for way in scenes))
    assert len(await studio.answer()) == len(scenes)
    sent = [json.loads(request.content) for request in studio.posts()]
    assert [body["prompt"] for body in sent] == [f"a fox, by {way}" for way in scenes]
    as_uri = [f"data:image/png;base64,{base64.b64encode(data).decode()}" for data in (red, blue)]
    held = [[uri in json.dumps(body) for uri in as_uri] for body in sent]
    assert held == [{"text": [False, False], "image": [True, False], "reference": [True, True]}[way] for way in scenes]
    [card] = await studio.answer()
    done = studio.state(job)
    assert done["state"] == "done" and done["video"]["seconds"] == pytest.approx(5 * len(scenes), abs=0.2), done
    assert all(scene["media"] in str(card.payload["preview"]) for scene in done["scenes"])
    assert len(studio.posts()) == len(scenes)


async def test_the_emergency_stop_ends_a_running_render(studio, monkeypatch):
    job = studio.ask({"source": studio.keep(_png("red")), "seconds": 170})
    [card] = studio.cards()
    await studio.video.worker.apply_decision(card.id, "accept", decided_by="test owner")
    from agents.core.creative import video_renderer

    begun, command = [], video_renderer._build_ffmpeg_command
    monkeypatch.setattr(video_renderer, "_build_ffmpeg_command", lambda *args, **more: begun.append(True) or command(*args, **more))
    monkeypatch.setattr(estop, "is_engaged", lambda: bool(begun))
    await studio.video.worker.tick()
    assert begun and studio.rendered() == [] and not list(studio.generated.glob("*.mp4"))
    monkeypatch.setattr(estop, "is_engaged", lambda: False)
    assert "emergency stop" in studio.state(job)["why"]


async def test_a_render_card_from_elsewhere_or_a_machines_yes_renders_nothing(studio):
    job = studio.ask({"source": studio.keep(_png("red")), "seconds": 1})
    [card] = studio.cards()
    copied = studio.video.worker.govern_enqueue("jarvis", "media.video", card.title, dict(card.payload))
    await studio.video.worker.apply_decision(copied, "accept", decided_by="test owner")
    await studio.video.worker.tick()
    assert studio.video.queue.get(copied).result["reason"] == "card_does_not_match"
    machine = SimpleNamespace(**{**vars(studio.video.queue.get(card.id)), "decision": "accept", "decided_by": "policy"})
    assert (await render_job.RenderJobs.of(studio.orch).run(machine))["reason"] == "human_decision_required"
    assert studio.rendered() == [] and studio.state(job)["state"] == "waiting_for_your_yes"


def test_every_surface_that_approves_shows_each_file(studio):
    from agents.cli.chat_prompts import media_lines
    from agents.cli.nerva import cmd_approvals
    from agents.core.routers.autonomy import _review_media

    picture = studio.keep(_png("red"))
    studio.ask({"id": "a\u202etitle", "source": picture, "seconds": 1})
    [card] = studio.cards()
    shown = {}
    _review_media(shown, card)
    said = "\n".join(media_lines({"kind": card.kind, "title": card.title, "payload": card.payload}))
    assert picture in said and picture in str(shown["effects"]) and shown["target"] == "this computer"
    assert "\u202e" not in said + card.title
    listed, pending = [], [{"id": card.id, "kind": card.kind, "title": card.title, "payload": card.payload}]
    hub = SimpleNamespace(get=lambda _path: {"pending": pending})
    cmd_approvals(SimpleNamespace(action="list", json=False), SimpleNamespace(client=lambda: hub, say=listed.append))
    assert picture in "\n".join(listed)


async def test_the_hub_gives_the_render_card_its_maker_and_the_other_cards_none(studio):
    """The executor the hub builds, not the one of this file's fixture."""
    from tests.test_web_tools_wiring import _coordinator

    run = _coordinator({}).build_executor().resolve("media.video")
    plain = SimpleNamespace(kind="media.video", payload={"prompt": "a fox"})
    assert (await run(plain))["reason"] == "no_provider_for_this_card"
    card = SimpleNamespace(id=1, kind="media.video", payload={"render": "vr-" + "0" * 16}, autonomy_level="ask", decision="accept",
                           decided_by="test owner")
    assert (await run(card))["reason"] == "render_not_found"
