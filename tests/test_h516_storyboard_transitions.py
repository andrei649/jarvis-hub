"""H516: what the local renderer makes of a plan. A still picture stands for as long as the plan says, each
transition is made or refused by its name, the sound of a clip is kept, and the receipt states the length that
was measured in the file."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from agents.core.creative import video_renderer
from agents.core.creative.video_pipeline import TRANSITIONS, build_video_plan
from agents.core.creative.video_renderer import VideoRenderError, render_video_plan_local

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                reason="local ffmpeg and ffprobe not installed")
SMALL = {"width": 160, "height": 120, "fps": 24, "timeout_seconds": 30.0}


def still(path: Path, colour: str) -> str:
    from PIL import Image

    Image.new("RGB", (160, 120), colour).save(path)
    return str(path)


def clip(path: Path, colour: str, seconds: float, *, tone: bool = False) -> str:
    sound = ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac"] if tone else []
    subprocess.run([shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"color=c={colour}:s=160x120:d={seconds}:r=12", *sound, "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    return str(path)


def probe(path: Path) -> dict:
    out = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_entries",
                          "format=duration:stream=codec_type", "-of", "json", str(path)],
                         check=True, capture_output=True, text=True).stdout
    found = json.loads(out)
    return {"seconds": float(found["format"]["duration"]), "streams": [s["codec_type"] for s in found["streams"]]}


def colour_at(path: Path, seconds: float) -> tuple[int, int, int]:
    raw = subprocess.run([shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(path), "-ss", str(seconds),
                          "-frames:v", "1", "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
                         check=True, capture_output=True).stdout
    return tuple(raw[:3])


def loudness(path: Path, start: float, seconds: float) -> float:
    said = subprocess.run([shutil.which("ffmpeg"), "-hide_banner", "-ss", str(start), "-t", str(seconds), "-i", str(path), "-vn",
                           "-af", "volumedetect", "-f", "null", "-"], check=True, capture_output=True, text=True).stderr
    return float(said.split("mean_volume:")[1].split("dB")[0])


def render(media: Path, scenes: list[dict], **more) -> tuple[dict, Path]:
    out = media / "out.mp4"
    return render_video_plan_local(build_video_plan({"scenes": scenes, **more}), out, allowed_roots=[media], **SMALL), out


def test_two_stills_of_two_seconds_make_a_video_of_four_seconds(tmp_path):
    receipt, out = render(tmp_path, [{"source": still(tmp_path / "a.png", "red"), "seconds": 2},
                                     {"source": still(tmp_path / "b.png", "blue"), "seconds": 2}])
    measured = probe(out)["seconds"]
    assert measured == pytest.approx(4.0, abs=0.1)
    assert receipt["runtime_seconds"] == pytest.approx(measured, abs=0.01) and receipt["planned_seconds"] == 4.0
    red, blue = colour_at(out, 1.8), colour_at(out, 2.2)
    assert red[0] > 200 > 60 > red[2] and blue[2] > 200 > 60 > blue[0]


@pytest.mark.parametrize("transition", sorted(set(TRANSITIONS) - {"cut"}))
def test_each_transition_of_the_plan_is_seen_between_the_two_scenes(tmp_path, transition):
    receipt, out = render(tmp_path, [
        {"source": still(tmp_path / "a.png", "red"), "seconds": 2},
        {"source": still(tmp_path / "b.png", "blue"), "seconds": 2, "transition": transition}])
    overlap = TRANSITIONS[transition]
    assert probe(out)["seconds"] == pytest.approx(4.0 - overlap, abs=0.1)
    assert receipt["runtime_seconds"] == pytest.approx(receipt["planned_seconds"], abs=0.1)
    middle = colour_at(out, 2.0 - overlap / 2)
    # Neither picture alone, which is what a hard cut shows at any moment.
    assert middle[0] < 230 and middle[2] < 230 and middle != colour_at(out, 0.5) and middle != colour_at(out, 3.0)
    if transition == "fadeblack":
        assert max(middle) < 120
    else:
        assert min(middle[0], middle[2]) > 40


@pytest.mark.parametrize("scenes, code, named", [
    ([{}, {"transition": "spiral"}], "transition_unsupported", "spiral"),
    ([{}, {"transition": "fade", "seconds": 0.5}], "transition_too_long", "fade"),
])
def test_a_transition_that_cannot_be_made_is_refused_by_name_and_leaves_no_file(tmp_path, scenes, code, named):
    source = still(tmp_path / "a.png", "red")
    with pytest.raises(VideoRenderError) as refused:
        render(tmp_path, [{"source": source, "seconds": 2, **scene} for scene in scenes])
    assert refused.value.code == code and named in str(refused.value)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["a.png"]


def test_an_effect_that_cannot_be_made_is_refused_by_name(tmp_path):
    source = still(tmp_path / "a.png", "red")
    for name in ("stabilize", "subtitle_burn", "sparkle"):
        with pytest.raises(VideoRenderError) as refused:
            render(tmp_path, [{"source": source, "seconds": 1}], effects=[{"name": name}])
        assert refused.value.code == "effect_unsupported" and name in str(refused.value)


def test_a_clip_shorter_than_its_scene_is_refused_with_both_lengths(tmp_path):
    with pytest.raises(VideoRenderError) as refused:
        render(tmp_path, [{"id": "opening", "source": clip(tmp_path / "a.mp4", "red", 1), "seconds": 3}])
    assert refused.value.code == "clip_too_short" and "opening" in str(refused.value)
    assert "3 s" in str(refused.value) and "1 s" in str(refused.value)


def test_the_sound_of_a_clip_is_kept_next_to_a_silent_picture(tmp_path):
    receipt, out = render(tmp_path, [
        {"source": still(tmp_path / "a.png", "red"), "seconds": 1},
        {"source": clip(tmp_path / "b.mp4", "blue", 2, tone=True), "seconds": 2, "transition": "dissolve"}])
    found = probe(out)
    assert sorted(found["streams"]) == ["audio", "video"] and receipt["sound"] is True
    assert found["seconds"] == pytest.approx(2.5, abs=0.15)


def test_the_sound_of_later_clips_does_not_bring_their_pictures_into_memory(tmp_path, monkeypatch):
    """``acrossfade`` reads ahead. When it read the picture's own input, twelve clips of 5 s took 2.5 GB."""
    commands, build = [], video_renderer._build_ffmpeg_command
    monkeypatch.setattr(video_renderer, "_build_ffmpeg_command", lambda *args, **more: commands.append(build(*args, **more)) or commands[-1])
    loud = clip(tmp_path / "a.mp4", "red", 2, tone=True)
    receipt, out = render(tmp_path, [{"source": loud, "seconds": 2}, {"source": clip(tmp_path / "b.mp4", "blue", 2), "seconds": 2, "transition": "fade"},
                                     {"source": loud, "seconds": 2, "transition": "fade"}])
    [command] = commands
    inputs = [at for at, word in enumerate(command) if word == "-i"]
    assert [command[at + 1] for at in inputs] == [loud, str(tmp_path / "b.mp4"), loud, loud, loud]
    graph = command[command.index("-filter_complex") + 1]
    assert "[3:a:0]" in graph and "[4:a:0]" in graph and "[0:a" not in graph and "[2:a" not in graph
    assert command[:inputs[3]].count("-vn") == 1 and command[:inputs[4]].count("-vn") == 2       # the sound's own inputs
    # The first and the last clip are heard and the one between them is silent.
    quiet, heard = loudness(out, 1.9, 0.2), [loudness(out, 0.3, 0.4), loudness(out, 3.4, 0.4)]
    assert receipt["sound"] is True and min(heard) > -40 and quiet < min(heard)
