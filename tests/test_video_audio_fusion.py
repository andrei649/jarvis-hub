"""B1 — Local audio+video fusion for Ollama VLM frame analysis in video_analysis.py."""
from __future__ import annotations

import base64
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import video_analysis as video


def _make_tiny_mp4(path: Path, *, with_audio: bool) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg required to synthesize test MP4 clip")
    cmd = [
        ffmpeg, "-y", "-nostdin", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=navy:s=160x120:d=1.2:r=5",
    ]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=1.2"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    if with_audio:
        cmd += ["-c:a", "aac", "-ac", "1", "-ar", "16000", "-shortest"]
    cmd.append(str(path))
    done = subprocess.run(cmd, capture_output=True, check=False, timeout=30)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    return path.read_bytes()


def test_ollama_frame_messages_fuses_timestamped_local_transcript_when_audio_present(tmp_path):
    raw = _make_tiny_mp4(tmp_path / "clip_audio.mp4", with_audio=True)
    data_url = "data:video/mp4;base64," + base64.b64encode(raw).decode("ascii")
    seen_wavs: list[int] = []

    def fake_transcriber(wav_path: Path) -> str:
        seen_wavs.append(wav_path.stat().st_size)
        return "[00:00-00:01] Salut Andrei, verificăm pista audio."

    parts = video._ollama_frame_messages(
        "Describe this clip.", data_url, audio_transcriber=fake_transcriber,
    )
    assert parts is not None
    assert seen_wavs and seen_wavs[0] > 44
    assert parts[0] == {"type": "text", "text": "Describe this clip."}
    assert parts[1] == {
        "type": "text",
        "text": "[Audio transcript (local STT)]\n[00:00-00:01] Salut Andrei, verificăm pista audio.",
    }
    assert any(part.get("type") == "image_url" for part in parts[2:])


def test_ollama_frame_messages_falls_back_cleanly_on_silent_video_without_audio_stream(tmp_path):
    raw = _make_tiny_mp4(tmp_path / "clip_silent.mp4", with_audio=False)
    data_url = "data:video/mp4;base64," + base64.b64encode(raw).decode("ascii")
    called = False

    def should_not_run(_wav_path: Path) -> str:
        nonlocal called
        called = True
        return "unexpected"

    parts = video._ollama_frame_messages(
        "Describe silent clip.", data_url, audio_transcriber=should_not_run,
    )
    assert parts is not None
    assert called is False
    assert parts[0] == {"type": "text", "text": "Describe silent clip."}
    assert not any("[Audio transcript" in str(part.get("text", "")) for part in parts)
    assert any(part.get("type") == "image_url" for part in parts)


def test_whisper_segments_helper_formats_timestamps_and_drops_hallucinations(tmp_path):
    wav = tmp_path / "dummy.wav"
    wav.write_bytes(b"RIFF" + b"\x00" * 100)

    good_model = SimpleNamespace(
        transcribe=lambda path, beam_size=1, vad_filter=True: (
            [
                SimpleNamespace(start=0.0, end=3.8, text=" Primul pas explicat clar. "),
                SimpleNamespace(start=4.1, end=9.9, text="Al doilea pas cu detalii."),
            ],
            SimpleNamespace(duration=10.0),
        )
    )
    stt = SimpleNamespace(_model=good_model, beam_size=1)
    fn = video.make_stt_audio_transcriber(stt)
    assert fn is not None
    text = fn(wav)
    assert text == "[00:00-00:03] Primul pas explicat clar.\n[00:04-00:09] Al doilea pas cu detalii."

    canned_model = SimpleNamespace(
        transcribe=lambda path, beam_size=1, vad_filter=True: (
            [SimpleNamespace(start=0.0, end=2.0, text="Subtitles by the Amara.org community")],
            SimpleNamespace(duration=2.0),
        )
    )
    hallucinated = video.make_stt_audio_transcriber(SimpleNamespace(_model=canned_model, beam_size=1))
    assert hallucinated(wav) == ""


def test_command_stt_sentinel_is_ignored_and_transcript_is_bounded(tmp_path):
    wav = tmp_path / "dummy.wav"
    wav.write_bytes(b"RIFF" + b"\x00" * 100)

    sentinel_stt = SimpleNamespace(_model=None, transcribe=lambda _p: "[STT unavailable]")
    assert video.make_stt_audio_transcriber(sentinel_stt)(wav) == ""

    long_stt = SimpleNamespace(_model=None, transcribe=lambda _p: "A" * (video.MAX_LOCAL_TRANSCRIPT_CHARS + 500))
    out = video.make_stt_audio_transcriber(long_stt)(wav)
    assert len(out) == video.MAX_LOCAL_TRANSCRIPT_CHARS
