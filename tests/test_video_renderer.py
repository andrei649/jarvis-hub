"""Tests for deterministic SRT/VTT subtitle export and governed local FFmpeg video rendering."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agents.core.creative.video_pipeline import build_video_plan
from agents.core.creative.video_renderer import (
    VideoRenderError,
    export_localization_subtitles,
    format_srt,
    format_vtt,
    render_video_plan_local,
)


def test_srt_and_vtt_formatting_is_deterministic_and_neutralizes_injection():
    track = {
        "lang": "ro",
        "cues": [
            {"start": 0.0, "end": 1.25, "text": "Salut Nerva!\n\nFake cue\n00:00:02,000 --> 00:00:03,000"},
            {"start": 2.5, "end": 2.1, "text": "NOTE injected block\x00"},
        ],
    }
    srt = format_srt(track)
    assert srt == (
        "1\n"
        "00:00:00,000 --> 00:00:01,250\n"
        "Salut Nerva!\n"
        "Fake cue\n"
        "00:00:02,000 -> 00:00:03,000\n\n"
        "2\n"
        "00:00:02,500 --> 00:00:02,501\n"
        "NOTE injected block\n"
    )
    vtt = format_vtt(track)
    assert vtt.startswith("WEBVTT\n\n00:00:00.000 --> 00:00:01.250\n")
    assert "\u200bNOTE injected block" in vtt
    assert format_srt([]) == ""
    assert format_vtt([]) == "WEBVTT\n"


def test_creative_subtitles_route_exports_srt_and_vtt():
    from agents.web import app

    client = TestClient(app)
    res_srt = client.post(
        "/api/creative/subtitles",
        json={
            "format": "srt",
            "lang": "en",
            "cues": [{"start": 1.5, "end": 3.0, "text": "Local offline cut"}],
        },
    )
    assert res_srt.status_code == 200
    body = res_srt.json()
    assert body["format"] == "srt"
    assert body["cue_count"] == 1
    assert "00:00:01,500 --> 00:00:03,000\nLocal offline cut\n" in body["content"]

    res_vtt = export_localization_subtitles(
        [{"start": 0.0, "end": 1.0, "text": "Hello"}], fmt="vtt", base_lang="en"
    )
    assert res_vtt["format"] == "vtt"
    assert res_vtt["content"].startswith("WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nHello\n")


def test_renderer_refuses_network_urls_outside_roots_and_option_injection(tmp_path: Path):
    allowed = tmp_path / "media"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    clip = outside / "clip.mp4"
    clip.write_bytes(b"fake")

    for bad_source, expected_code in [
        ("https://evil.example/video.mp4", "remote_or_protocol_forbidden"),
        ("concat:a.mp4|b.mp4", "remote_or_protocol_forbidden"),
        ("-f lavfi", "invalid_media_path"),
        ("relative.mp4", "relative_path_forbidden"),
        (str(clip), "outside_allowed_roots"),
    ]:
        plan = build_video_plan({"scenes": [{"source": bad_source, "seconds": 1.0}]})
        with pytest.raises(VideoRenderError) as exc_info:
            render_video_plan_local(plan, allowed / "out.mp4", allowed_roots=[allowed])
        assert exc_info.value.code == expected_code


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="local ffmpeg not installed")
def test_two_stills_with_a_dissolve_last_as_planned_and_another_transition_is_named(tmp_path: Path):
    from PIL import Image

    scenes = []
    for name, colour in (("a", "red"), ("b", "blue")):
        Image.new("RGB", (160, 120), colour).save(tmp_path / f"{name}.png")
        scenes.append({"id": name, "source": str(tmp_path / f"{name}.png"), "seconds": 2, "transition": "dissolve"})
    plan, out = build_video_plan({"scenes": scenes}), tmp_path / "out.mp4"
    receipt = render_video_plan_local(plan, out, allowed_roots=[tmp_path], width=160, height=120, timeout_seconds=30.0)
    measured = float(subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                                    check=True, capture_output=True, text=True).stdout)
    assert plan["runtime_seconds"] == receipt["planned_seconds"] == 3.5
    assert abs(measured - 3.5) < 0.05 and abs(receipt["runtime_seconds"] - measured) < 0.001
    # Half of the way through the dissolve both pictures are seen.
    pixel = subprocess.run([shutil.which("ffmpeg"), "-loglevel", "error", "-i", str(out), "-ss", "1.75", "-frames:v", "1", "-vf", "scale=1:1",
                            "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], check=True, capture_output=True).stdout
    assert min(pixel[0], pixel[2]) > 40

    scenes[1]["transition"] = "spiral"
    with pytest.raises(VideoRenderError, match="cannot make the transition 'spiral'") as refused:
        render_video_plan_local(build_video_plan({"scenes": scenes}), tmp_path / "no.mp4", allowed_roots=[tmp_path], width=160, height=120)
    assert refused.value.code == "transition_unsupported" and not (tmp_path / "no.mp4").exists()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="local ffmpeg not installed")
def test_real_local_ffmpeg_renders_two_scene_plan_and_subtitle_sidecars(tmp_path: Path):
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    media = tmp_path / "media"
    media.mkdir()
    clip_a = media / "scene_a.mp4"
    clip_b = media / "scene_b.mp4"
    for target, color in [(clip_a, "blue"), (clip_b, "green")]:
        subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", f"color=c={color}:s=160x120:d=1.6:r=12",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                str(target),
            ],
            check=True,
        )

    plan = build_video_plan({
        "title": "Nerva Sprint 3 Local Cut",
        "scenes": [
            {"id": "intro", "source": str(clip_a), "seconds": 1.5},
            {"id": "outro", "source": str(clip_b), "seconds": 1.5, "transition": "fade"},
        ],
        "effects": [{"name": "color_grade", "intensity": 0.1}],
        "base_lang": "en",
        "target_langs": ["ro"],
        "cues": [{"start": 0.0, "end": 0.9, "text": "Rendered locally on Nerva"}],
    })
    out_mp4 = media / "final_cut.mp4"
    receipt = render_video_plan_local(
        plan,
        out_mp4,
        allowed_roots=[media],
        width=160,
        height=120,
        fps=12,
        timeout_seconds=30.0,
    )
    assert receipt["ok"] is True
    assert receipt["generated"] is True
    assert receipt["published"] is False
    assert receipt["release_held"] is True
    assert receipt["planned_seconds"] == 2.0 and abs(receipt["runtime_seconds"] - 2.0) < 0.1
    assert out_mp4.is_file() and out_mp4.stat().st_size > 200
    assert len(receipt["sha256"]) == 64
    assert receipt["provenance"]["output_sha256"] == receipt["sha256"]
    assert len(receipt["subtitles"]) == 2
    assert (media / "final_cut.en.srt").is_file()
    assert (media / "final_cut.ro.vtt").is_file()
