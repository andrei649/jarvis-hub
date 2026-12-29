"""creative/video_renderer.py — Deterministic SRT/VTT export & governed local FFmpeg renderer.

Bridges ``creative/video_pipeline.py`` (pure production planner) to local offline execution:

* ``format_srt(track)`` / ``format_vtt(track)`` — pure, zero-dependency, deterministic subtitle
  serialization from ``plan_localization`` tracks or cue lists, sanitizing control characters,
  blank-line cue splits, and ``-->`` header injection.
* ``render_video_plan_local(...)`` — governed local ``ffmpeg`` renderer over approved workspace
  roots with zero network protocols and no playlists or manifests (``local_media.LOCAL_INPUT``),
  ``OwnedJobProcess`` containment on Windows, atomic output swap, and SHA-256 provenance receipts.
* **The file is what the plan says, or there is no file.** A picture stands for its whole scene, a
  clip keeps its sound, and each transition of the planner is made (:data:`XFADES`). A transition or
  an effect that cannot be made is refused by its name, and the length in the receipt is read from
  the finished file.
* **Publish remains held**: rendering produces a local reviewable ``.mp4`` + provenance receipt
  (``published: False``, ``release_held: True``); external publishing stays gated behind
  ``creative/publishing.py`` and the Action Kernel.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess  # nosec B404 - fixed argv, shell=False, local file protocol whitelist only
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from ..env_config import env_str
from ..local_media import LOCAL_INPUT
from .provenance import fingerprint
from .video_pipeline import TRANSITIONS, build_video_plan, plan_localization

MAX_RENDER_SCENES = 32
MAX_TOTAL_RENDER_SECONDS = 600.0
MAX_INPUT_FILE_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
MAX_SUBTITLE_CUES = 2000
MAX_RENDER_TIMEOUT_SECONDS = 900.0
MAX_INPUT_PIXELS = 7680 * 4320
#: How much of a scene its clip may leave open; the last picture stands for that long. A service
#: rounds the length it was asked for, and more than this is another length.
CLIP_SLACK_SECONDS = 0.5
#: The planner's transitions, by the name ffmpeg's ``xfade`` gives them. A cut needs none.
XFADES = {"dissolve": "fade", "fade": "fade", "fadeblack": "fadeblack", "wipe": "wipeleft", "slide": "slideleft"}
#: The planner's effects that a filter here makes. The others are refused, not left out.
RENDERED_EFFECTS = frozenset({"color_grade", "denoise", "speed_ramp", "zoom"})
_SOUND_RATE = 48_000
_SOUND_BITS = 128_000
_PROBE_SECONDS = 20.0
#: How often a running encode asks whether it should stop.
_STOP_CHECK_SECONDS = 0.25
_MEMORY_LIMIT_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB JobObject ceiling
_FORBIDDEN_SCHEMES = (
    "://", "concat:", "subfile:", "pipe:", "crypto:", "data:", "fd:", "udp:", "tcp:", "rtp:", "rtmp:",
)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class VideoRenderError(ValueError):
    """Raised when a render plan, media path, or FFmpeg execution fails validation."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


def _clamp_seconds(value: object) -> float:
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(num) or num < 0.0:
        return 0.0
    return min(num, 86_399.999)


def _format_timestamp(seconds: float, *, sep: str) -> str:
    ms_total = round(_clamp_seconds(seconds) * 1000)
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{sep}{millis:03d}"


def _clean_cue_text(raw: object) -> str:
    text = str(raw if raw is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL_RE.sub("", text)
    lines = [line.strip().replace("-->", "->") for line in text.split("\n")]
    kept = [line for line in lines if line]
    return "\n".join(kept)[:500]


def _extract_cues(track_or_cues: dict | Sequence[dict]) -> list[tuple[float, float, str]]:
    if isinstance(track_or_cues, dict):
        raw_cues = track_or_cues.get("cues") or []
    elif isinstance(track_or_cues, Sequence) and not isinstance(track_or_cues, (str, bytes)):
        raw_cues = track_or_cues
    else:
        raw_cues = []
    normalized: list[tuple[float, float, str]] = []
    for item in list(raw_cues)[:MAX_SUBTITLE_CUES]:
        if not isinstance(item, dict):
            continue
        text = _clean_cue_text(item.get("text"))
        if not text:
            continue
        start = _clamp_seconds(item.get("start"))
        end = max(start + 0.001, _clamp_seconds(item.get("end")))
        normalized.append((start, end, text))
    return normalized


def format_srt(track_or_cues: dict | Sequence[dict]) -> str:
    """Serialize timed cues deterministically as SubRip (``.srt``) UTF-8 text."""
    cues = _extract_cues(track_or_cues)
    if not cues:
        return ""
    blocks = []
    for idx, (start, end, text) in enumerate(cues, start=1):
        blocks.append(
            f"{idx}\n{_format_timestamp(start, sep=',')} --> {_format_timestamp(end, sep=',')}\n{text}"
        )
    return "\n\n".join(blocks) + "\n"


def format_vtt(track_or_cues: dict | Sequence[dict]) -> str:
    """Serialize timed cues deterministically as WebVTT (``.vtt``) UTF-8 text."""
    cues = _extract_cues(track_or_cues)
    if not cues:
        return "WEBVTT\n"
    blocks = ["WEBVTT"]
    for start, end, text in cues:
        escaped = text
        if escaped.startswith(("NOTE", "STYLE", "REGION", "WEBVTT")):
            escaped = "\u200b" + escaped
        blocks.append(f"{_format_timestamp(start, sep='.')} --> {_format_timestamp(end, sep='.')}\n{escaped}")
    return "\n\n".join(blocks) + "\n"


def _is_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction) and is_junction():
        return True
    if os.name == "nt":
        try:
            st = os.stat(path, follow_symlinks=False)
        except OSError:
            return False
        if getattr(st, "st_reparse_tag", 0) or (getattr(st, "st_file_attributes", 0) & 0x400):
            return True
    return False


def _normalize_roots(allowed_roots: Sequence[str | Path]) -> list[Path]:
    roots: list[Path] = []
    for raw in allowed_roots or ():
        p = Path(raw)
        if not p.is_absolute() or _is_reparse(p) or not p.is_dir():
            raise VideoRenderError("invalid_allowed_root", f"Invalid allowed root: {raw}")
        resolved = p.resolve(strict=True)
        if resolved == Path("/") or (resolved.drive and resolved == Path(resolved.drive.upper() + "\\")):
            raise VideoRenderError("broad_allowed_root", "Filesystem root cannot be an allowed media root")
        roots.append(resolved)
    if not roots:
        raise VideoRenderError("missing_allowed_roots", "At least one allowed root is required")
    return roots


def _resolve_within_roots(raw_path: str | Path, roots: Sequence[Path], *, must_exist: bool) -> Path:
    text = str(raw_path or "").strip()
    if not text or text.startswith("-") or "\x00" in text:
        raise VideoRenderError("invalid_media_path", "Invalid or unsafe media path")
    lowered = text.lower()
    if any(token in lowered for token in _FORBIDDEN_SCHEMES):
        raise VideoRenderError("remote_or_protocol_forbidden", "Network URLs and FFmpeg stream protocols are forbidden")
    candidate = Path(text)
    if not candidate.is_absolute():
        raise VideoRenderError("relative_path_forbidden", "Media paths must be absolute within allowed_roots")
    # Check no ancestor up to matching root is a symlink/junction
    resolved = candidate.resolve(strict=must_exist)
    matched_root = None
    for root in roots:
        if resolved == root or root in resolved.parents:
            matched_root = root
            break
    if matched_root is None:
        raise VideoRenderError("outside_allowed_roots", "Path is outside approved media roots")
    cur = candidate
    while cur != matched_root and cur.parent != cur:
        if _is_reparse(cur):
            raise VideoRenderError("reparse_escape", "Symlinks and NTFS junctions are refused")
        cur = cur.parent
    return resolved


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def is_still(path: Path) -> bool:
    """Whether the file is one picture (PNG, JPEG, WebP), which has no length of its own."""
    with path.open("rb") as handle:
        head = handle.read(12)
    return head.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")


def probe_media(ffprobe: str, path: Path, *, still: bool = False) -> dict:
    """What ffprobe reads in a file: picture size, codec, container, length and sound.
    A *still* has no length, so its ``seconds`` is None."""
    try:
        run = subprocess.run(  # nosec B603
            [ffprobe, "-v", "error", *LOCAL_INPUT, "-show_entries",
             "stream=codec_type,codec_name,width,height,avg_frame_rate,duration:format=duration,format_name",
             "-of", "json", str(path)],
            stdin=subprocess.DEVNULL, capture_output=True, shell=False, timeout=_PROBE_SECONDS,
            check=False, env=_minimal_env(ffprobe))
        found = json.loads(run.stdout.decode("utf-8", errors="replace") or "{}")
        streams = found.get("streams") or []
        picture = next(s for s in streams if s.get("codec_type") == "video")
        seconds = math.inf if still else float(found["format"]["duration"])
        over, under = (picture.get("avg_frame_rate") or "0/1").split("/")
        rate = float(over) / float(under) if float(under) else 0.0
        if run.returncode != 0 or (not still and not math.isfinite(seconds)) or seconds <= 0:
            raise ValueError("no length")
        return {"width": int(picture["width"]), "height": int(picture["height"]),
                "codec": str(picture.get("codec_name") or ""),
                "container": str((found.get("format") or {}).get("format_name") or ""),
                "seconds": None if still else round(seconds, 3), "rate": rate,
                # The sound can outlast the picture. WebM names no length per stream.
                "picture_seconds": None if still else min(seconds, float(picture.get("duration") or seconds)),
                "sound": any(s.get("codec_type") == "audio" for s in streams)}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, StopIteration):
        raise VideoRenderError("unreadable_media", f"The size and length of {path.name} cannot be read") from None


def _named(scene: dict, index: int) -> str:
    return str(scene.get("id") or f"scene {index + 1}")


def timeline_frames(plan: dict, fps: int) -> list[tuple[int, int]]:
    """``(frames of the scene, frames it shares with the one before)`` for each scene, or a refusal
    that names the transition: one nobody makes, or one longer than a scene it joins."""
    assembly = plan.get("assembly") or {}
    scenes = assembly.get("scenes") or []
    unknown = [str(name) for name in assembly.get("unknown_transitions") or []]
    unknown += [str(sc.get("transition")) for sc in scenes if sc.get("transition", "cut") not in TRANSITIONS]
    if unknown:
        raise VideoRenderError("transition_unsupported", "The renderer cannot make the transition "
                               f"{', '.join(repr(name) for name in dict.fromkeys(unknown))}. It makes: {', '.join(TRANSITIONS)}")
    frames: list[tuple[int, int]] = []
    for index, scene in enumerate(scenes):
        seconds, name = _clamp_seconds(scene.get("seconds")), scene.get("transition", "cut")
        length = max(1, round(seconds * fps))
        shared = 0
        if index and name != "cut":
            before = _clamp_seconds(scenes[index - 1].get("seconds"))
            shared = max(1, round(TRANSITIONS[name] * fps))
            if TRANSITIONS[name] > min(before, seconds) or shared > min(length, frames[-1][0]):
                raise VideoRenderError(
                    "transition_too_long", f"The transition '{name}' into {_named(scene, index)} takes {TRANSITIONS[name]:g} s, "
                    f"and the scenes it joins last {before:g} s and {seconds:g} s. Make them longer or use a cut")
        frames.append((length, shared))
    return frames


def _check_effects(effects_plan: dict) -> None:
    asked = [str(item.get("name")) for item in effects_plan.get("effects") or [] if isinstance(item, dict)]
    refused = [name for name in asked if name not in RENDERED_EFFECTS]
    refused += [str(name) for name in effects_plan.get("unknown_effects") or []]
    if refused:
        raise VideoRenderError("effect_unsupported", f"The renderer cannot make the effect "
                               f"{', '.join(repr(name) for name in dict.fromkeys(refused))}. It makes: {', '.join(sorted(RENDERED_EFFECTS))}")


def _speed(effects_plan: dict) -> float:
    """How much faster than its source a scene runs (``speed_ramp``, bounded as in the filter)."""
    speed = 1.0
    for item in effects_plan.get("effects") or []:
        if isinstance(item, dict) and item.get("name") == "speed_ramp":
            raw = (item.get("params") or {}).get("factor", 1.0)
            speed *= max(0.25, min(4.0, float(raw) if isinstance(raw, (int, float)) else 1.0))
    return speed


def _sound_filters(speed: float) -> list[str]:
    """The sound at *speed* times its pace, in the steps ``atempo`` takes."""
    steps = []
    while speed > 2.0 or speed < 0.5:
        step = 2.0 if speed > 2.0 else 0.5
        steps.append(f"atempo={step}")
        speed /= step
    return steps if speed == 1.0 else [*steps, f"atempo={speed:.4f}"]


def _effect_filters(effects_plan: dict) -> list[str]:
    filters: list[str] = []
    for item in (effects_plan or {}).get("effects") or []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        params = item.get("params") if isinstance(item.get("params"), dict) else {}
        if name == "color_grade":
            raw_int = params.get("intensity", 0.15)
            intensity = max(-0.5, min(0.5, float(raw_int) if isinstance(raw_int, (int, float)) else 0.15))
            sat = round(1.0 + intensity, 3)
            contrast = round(1.0 + (intensity * 0.5), 3)
            filters.append(f"eq=contrast={contrast}:saturation={sat}")
        elif name == "denoise":
            filters.append("hqdn3d=1.5:1.5:6:6")
        elif name == "speed_ramp":
            raw_factor = params.get("factor", 1.0)
            factor = max(0.25, min(4.0, float(raw_factor) if isinstance(raw_factor, (int, float)) else 1.0))
            pts = round(1.0 / factor, 4)
            filters.append(f"setpts={pts}*PTS")
        elif name == "zoom":
            raw_scale = params.get("scale", 1.08)
            scale = max(1.0, min(2.0, float(raw_scale) if isinstance(raw_scale, (int, float)) else 1.08))
            filters.append(f"crop=iw/{scale:.3f}:ih/{scale:.3f}")
    return filters


def _joined(kind: str, scenes: list[dict], frames: list[tuple[int, int]], fps: int) -> list[str]:
    """The filters that join the parts ``v0, v1, …`` (or ``a0, …``) into ``vout`` (``aout``): one
    part after the other, a transition over the frames both share."""
    if len(scenes) == 1:
        return [f"[{kind}0]{'null' if kind == 'v' else 'anull'}[{kind}out]"]
    parts, before, made = [], f"{kind}0", frames[0][0]
    for index in range(1, len(scenes)):
        length, shared = frames[index]
        after = f"{kind}out" if index == len(scenes) - 1 else f"{kind}j{index}"
        if kind == "v":
            how = (f"xfade=transition={XFADES[scenes[index]['transition']]}:duration={shared / fps:.6f}:offset={(made - shared) / fps:.6f}"
                   if shared else "concat=n=2:v=1:a=0")
            # ``concat`` drops the frame rate and time base that the next ``xfade`` asks for.
            how += f",fps={fps},settb=AVTB,format=yuv420p"
        else:
            how = f"acrossfade=d={shared / fps:.6f}:c1=tri:c2=tri" if shared else "concat=n=2:v=0:a=1"
        parts.append(f"[{before}][{kind}{index}]{how}[{after}]")
        before, made = after, made + length - shared
    return parts


def _rate_limit(max_bytes: int, seconds: float, sound: bool) -> int:
    """The most video bits a second with which a file of *seconds* stays under *max_bytes*."""
    return int(max_bytes * 8 * 0.9 / seconds) - (_SOUND_BITS if sound else 0)


def _build_ffmpeg_command(
    ffmpeg_bin: str,
    scenes: list[dict],
    effects_plan: dict,
    temp_output: Path,
    *,
    width: int,
    height: int,
    fps: int,
    frames: list[tuple[int, int]] | None = None,
    max_bytes: int | None = None,
) -> list[str]:
    frames = frames or timeline_frames({"assembly": {"scenes": scenes}}, fps)
    cmd: list[str] = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
    ]
    filter_parts: list[str] = []
    post_filters = _effect_filters(effects_plan)
    sound = any(sc.get("sound") for sc in scenes)
    for sc in scenes:
        # One thread each: every decoder thread holds pictures of its own, and all inputs are open at once.
        cmd.extend(["-threads", "1", *LOCAL_INPUT, "-i", sc["resolved_source"]])
    # The sound is read from inputs of its own. ``acrossfade`` asks for the sound of later clips early,
    # and from a shared input their pictures would come along and wait in memory (gigabytes at 720p).
    heard: dict[int, int] = {}
    for idx, sc in enumerate(scenes):
        if sc.get("sound"):
            heard[idx] = len(scenes) + len(heard)
            cmd.extend(["-vn", *LOCAL_INPUT, "-i", sc["resolved_source"]])
    for idx in range(len(scenes)):
        count = frames[idx][0]
        chain = [
            "setpts=PTS-STARTPTS",
            # ``fps`` gives no frame at all for a lone picture, so it gets a second of itself first.
            "tpad=stop_mode=clone:stop_duration=1",
            *post_filters,
            f"scale={width}:{height}:force_original_aspect_ratio=decrease",
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2",
            "setsar=1",
            f"fps={fps}",
            "format=yuv420p",
            # A picture stands until its scene ends. So does the last frame of a clip.
            f"tpad=stop_mode=clone:stop={count}",
            f"trim=end_frame={count}",
            "setpts=PTS-STARTPTS",
            "settb=AVTB",
        ]
        filter_parts.append(f"[{idx}:v]{','.join(chain)}[v{idx}]")
        if sound:
            source = f"[{heard[idx]}:a:0]" if idx in heard else f"anullsrc=r={_SOUND_RATE}:cl=stereo,"
            tempo = [*_sound_filters(_speed(effects_plan))] if idx in heard else []
            filter_parts.append(source + ",".join([
                *tempo, f"aresample={_SOUND_RATE}", "aformat=sample_fmts=fltp:channel_layouts=stereo",
                "apad", f"atrim=duration={count / fps:.6f}", "asetpts=PTS-STARTPTS"]) + f"[a{idx}]")
    filter_parts += _joined("v", scenes, frames, fps)
    if sound:
        filter_parts += _joined("a", scenes, frames, fps)
    size = ["-preset", "ultrafast", "-crf", "23"]
    if max_bytes is not None:
        rate = _rate_limit(max_bytes, sum(length - shared for length, shared in frames) / fps, sound)
        size = ["-preset", "veryfast", "-crf", "23", "-maxrate", str(rate), "-bufsize", str(rate * 2),
                # Stops an encode that is already too large; its size then refuses it.
                "-fs", str(max_bytes + 1024 * 1024)]
    cmd.extend([
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[vout]",
        *(["-map", "[aout]", "-c:a", "aac", "-b:a", str(_SOUND_BITS)] if sound else ["-an"]),
        "-c:v",
        "libx264",
        *size,
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(temp_output),
    ])
    return cmd


def _minimal_env(ffmpeg_bin: str) -> dict[str, str]:
    env: dict[str, str] = {"PATH": str(Path(ffmpeg_bin).parent)}
    for key in ("SystemRoot", "WINDIR", "TEMP", "TMP", "HOME"):
        val = env_str(key, "")
        if val:
            env[key] = val
    return env


def _check_stop(stopped: Callable[[], bool] | None) -> None:
    if stopped is not None and stopped():
        raise VideoRenderError("render_stopped", "The render was stopped before it was finished")


async def _run_windows_ffmpeg(command: list[str], scratch: Path, env: dict[str, str], timeout_s: float,
                              stopped: Callable[[], bool] | None = None) -> bytes:
    from agents.core.workspace.win_job_process import OwnedJobProcess

    try:
        owner = OwnedJobProcess.spawn(command, cwd=str(scratch), env=env, memory_limit=_MEMORY_LIMIT_BYTES)
    except OSError as exc:
        raise VideoRenderError("containment_unavailable", "Windows JobObject containment failed") from exc
    deadline = time.monotonic() + timeout_s
    chunks: list[bytes] = []
    total = 0
    exit_code: int | None = None
    try:
        await owner.start_io()
        owner.writer.close()
        while not owner.api.wait_process(owner.process_handle, 0):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise VideoRenderError("render_timeout", "FFmpeg render exceeded timeout")
            _check_stop(stopped)
            try:
                chunk = await asyncio.wait_for(owner.reader.read(4096), min(remaining, 0.1))
                if chunk:
                    total += len(chunk)
                    if total <= 65536:
                        chunks.append(chunk)
            except TimeoutError:
                pass
        import ctypes

        wt = owner.api.wt
        code = wt.DWORD()
        get_exit = owner.api.k.GetExitCodeProcess
        get_exit.argtypes = (wt.HANDLE, ctypes.POINTER(wt.DWORD))
        get_exit.restype = wt.BOOL
        if get_exit(owner.process_handle, ctypes.byref(code)):
            exit_code = int(code.value)
    finally:
        await owner.terminate_and_drain()
    if exit_code not in (0, None):
        detail = b"".join(chunks).decode("utf-8", errors="replace").strip()[:400]
        raise VideoRenderError("ffmpeg_failed", detail or f"FFmpeg exited with code {exit_code}")
    return b"".join(chunks)


def _run_posix_ffmpeg(command: list[str], scratch: Path, env: dict[str, str], timeout_s: float,
                      stopped: Callable[[], bool] | None = None) -> None:
    child = subprocess.Popen(  # nosec B603
        command,
        cwd=str(scratch),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    deadline = time.monotonic() + timeout_s
    try:
        while True:
            _check_stop(stopped)
            left = deadline - time.monotonic()
            try:
                _out, err = child.communicate(timeout=max(0.0, left if stopped is None else min(left, _STOP_CHECK_SECONDS)))
                break
            except subprocess.TimeoutExpired as exc:
                if time.monotonic() >= deadline:
                    raise VideoRenderError("render_timeout", "FFmpeg render exceeded timeout") from exc
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
    if child.returncode != 0:
        detail = (err or b"").decode("utf-8", errors="replace").strip()[:400]
        raise VideoRenderError("ffmpeg_failed", detail or f"FFmpeg exited with code {child.returncode}")


def _check_source(scene: dict, index: int, ffprobe: str, speed: float = 1.0) -> dict:
    """The facts of a scene's file, or a refusal: a picture too large, or a clip that ends early."""
    path = Path(scene["resolved_source"])
    still = is_still(path)
    found = probe_media(ffprobe, path, still=still)
    if found["width"] * found["height"] > MAX_INPUT_PIXELS:
        raise VideoRenderError("source_too_large", f"The picture of {_named(scene, index)} is larger than 8K")
    if not still and found["picture_seconds"] / speed + CLIP_SLACK_SECONDS < scene["seconds"]:
        raise VideoRenderError("clip_too_short", f"The clip of {_named(scene, index)} lasts {found['picture_seconds'] / speed:g} s, "
                                                 f"and the scene {scene['seconds']:g} s")
    return {**found, "still": still}


def render_video_plan_local(
    plan_or_brief: dict,
    output_path: str | Path,
    *,
    allowed_roots: Sequence[str | Path],
    ffmpeg_path: str | None = None,
    width: int = 640,
    height: int = 360,
    fps: int = 24,
    timeout_seconds: float = 60.0,
    export_subtitles: bool = True,
    max_bytes: int | None = None,
    stopped: Callable[[], bool] | None = None,
) -> dict:
    """Render a ``video_pipeline`` plan locally via governed ``ffmpeg`` without publishing.

    With *max_bytes* the picture is kept as good as that size allows and a larger file is refused;
    *stopped* is asked a few times a second and ends the encode when it answers True."""
    if (
        not isinstance(width, int) or isinstance(width, bool) or not (64 <= width <= 3840) or width % 2
        or not isinstance(height, int) or isinstance(height, bool) or not (64 <= height <= 2160) or height % 2
        or not isinstance(fps, int) or isinstance(fps, bool) or not (1 <= fps <= 60)
    ):
        raise VideoRenderError("invalid_dimensions", "Even dimensions in [64..3840]x[64..2160] and fps in [1..60] required")
    if not isinstance(timeout_seconds, (int, float)) or not (1.0 <= float(timeout_seconds) <= MAX_RENDER_TIMEOUT_SECONDS):
        raise VideoRenderError("invalid_timeout", f"Timeout must be between 1 and {MAX_RENDER_TIMEOUT_SECONDS:g} seconds")

    roots = _normalize_roots(allowed_roots)
    raw_out = Path(output_path)
    if raw_out.suffix.lower() != ".mp4":
        raise VideoRenderError("invalid_output_extension", "Rendered video output must end in .mp4")
    parent_dir = _resolve_within_roots(raw_out.parent, roots, must_exist=True)
    if _is_reparse(raw_out):
        raise VideoRenderError("reparse_escape", "Output target cannot be a symlink or junction")
    final_out = parent_dir / raw_out.name

    plan = (
        plan_or_brief
        if isinstance(plan_or_brief, dict) and isinstance(plan_or_brief.get("assembly"), dict)
        else build_video_plan(plan_or_brief if isinstance(plan_or_brief, dict) else {})
    )
    raw_scenes = (plan.get("assembly") or {}).get("scenes") or []
    if not raw_scenes or len(raw_scenes) > MAX_RENDER_SCENES:
        raise VideoRenderError("invalid_scene_count", f"Expected 1..{MAX_RENDER_SCENES} scenes to render")
    if any(not isinstance(sc, dict) for sc in raw_scenes):
        raise VideoRenderError("invalid_scene", "Scene entry must be a dict")
    effects = plan.get("effects") or {}
    _check_effects(effects)

    prepared_scenes: list[dict] = []
    input_hashes: list[dict] = []
    total_duration = 0.0
    for sc in raw_scenes:
        secs = _clamp_seconds(sc.get("seconds"))
        if secs <= 0.0:
            raise VideoRenderError("invalid_scene_duration", "Each rendered scene requires seconds > 0")
        total_duration += secs
        if total_duration > MAX_TOTAL_RENDER_SECONDS:
            raise VideoRenderError("duration_limit_exceeded", "Total render duration exceeds 600s cap")
        src_resolved = _resolve_within_roots(sc.get("source", ""), roots, must_exist=True)
        st = src_resolved.stat()
        if not src_resolved.is_file() or st.st_size <= 0 or st.st_size > MAX_INPUT_FILE_BYTES:
            raise VideoRenderError("invalid_source_media", f"Invalid or oversized source clip: {src_resolved.name}")
        prepared_scenes.append({**sc, "seconds": secs, "resolved_source": str(src_resolved)})
        input_hashes.append({"id": sc.get("id"), "sha256": _sha256_file(src_resolved), "bytes": st.st_size})

    frames = timeline_frames(plan, fps)
    planned = sum(length - shared for length, shared in frames) / fps
    ffmpeg_bin = ffmpeg_path or shutil.which("ffmpeg")
    if not ffmpeg_bin or not Path(ffmpeg_bin).is_file():
        raise VideoRenderError("ffmpeg_unavailable", "Local ffmpeg binary is not installed on PATH")
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin:
        raise VideoRenderError("ffprobe_unavailable", "Local ffprobe binary is not installed on PATH")
    ffmpeg_bin, ffprobe_bin = str(Path(ffmpeg_bin).resolve()), str(Path(ffprobe_bin).resolve())
    for index, scene in enumerate(prepared_scenes):
        scene["sound"] = _check_source(scene, index, ffprobe_bin, _speed(effects))["sound"]

    temp_fd, temp_str = tempfile.mkstemp(prefix=".nerva-render-", suffix=".mp4", dir=str(parent_dir))
    os.close(temp_fd)
    temp_out = Path(temp_str)
    try:
        with tempfile.TemporaryDirectory(prefix="nerva-ffmpeg-cwd-") as scratch_str:
            scratch = Path(scratch_str)
            cmd = _build_ffmpeg_command(
                ffmpeg_bin,
                prepared_scenes,
                effects,
                temp_out,
                width=width,
                height=height,
                fps=fps,
                frames=frames,
                max_bytes=max_bytes,
            )
            env = _minimal_env(ffmpeg_bin)
            if sys.platform == "win32":
                asyncio.run(_run_windows_ffmpeg(cmd, scratch, env, float(timeout_seconds), stopped))
            else:
                _run_posix_ffmpeg(cmd, scratch, env, float(timeout_seconds), stopped)
        if not temp_out.is_file() or temp_out.stat().st_size <= 0:
            raise VideoRenderError("empty_render_output", "FFmpeg produced an empty output file")
        if max_bytes is not None and temp_out.stat().st_size > max_bytes:
            raise VideoRenderError("render_too_large", f"The video is over {max_bytes / (1024 * 1024):g} MB")
        measured = probe_media(ffprobe_bin, temp_out)
        if abs(measured["seconds"] - planned) > max(0.2, 3 / fps):
            raise VideoRenderError("wrong_length", f"The video lasts {measured['seconds']:g} s, and the plan {planned:g} s")
        os.replace(temp_out, final_out)
    except BaseException:
        temp_out.unlink(missing_ok=True)
        raise

    subtitles_written: list[dict] = []
    if export_subtitles:
        tracks = ((plan.get("localization") or {}).get("tracks")) or []
        for track in tracks:
            if not isinstance(track, dict) or not track.get("cues"):
                continue
            lang = re.sub(r"[^A-Za-z0-9_-]", "", str(track.get("lang") or "und"))[:12] or "und"
            srt_text = format_srt(track)
            vtt_text = format_vtt(track)
            if srt_text:
                srt_path = parent_dir / f"{final_out.stem}.{lang}.srt"
                vtt_path = parent_dir / f"{final_out.stem}.{lang}.vtt"
                srt_path.write_text(srt_text, encoding="utf-8", newline="\n")
                vtt_path.write_text(vtt_text, encoding="utf-8", newline="\n")
                subtitles_written.append({
                    "lang": lang,
                    "needs_translation": bool(track.get("needs_translation")),
                    "srt_path": str(srt_path),
                    "vtt_path": str(vtt_path),
                })

    out_size = final_out.stat().st_size
    out_sha = _sha256_file(final_out)
    plan_hash = fingerprint({
        "title": plan.get("title"),
        "inputs": input_hashes,
        "effects": effects.get("effects"),
        "timeline": [[sc["seconds"], sc.get("transition", "cut")] for sc in prepared_scenes],
        "dimensions": f"{width}x{height}@{fps}",
    })
    return {
        "ok": True,
        "generated": True,
        "published": False,
        "release_held": True,
        "output_path": str(final_out),
        "size_bytes": out_size,
        "sha256": out_sha,
        "runtime_seconds": measured["seconds"],
        "planned_seconds": round(planned, 3),
        "sound": measured["sound"],
        "subtitles": subtitles_written,
        "provenance": {
            "stage": "local_ffmpeg_render",
            "generator": "ffmpeg:libx264",
            "plan_fingerprint": plan_hash,
            "output_sha256": out_sha,
            "inputs": input_hashes,
            "generated": True,
        },
    }


def export_localization_subtitles(
    cues: Sequence[dict],
    *,
    fmt: str = "srt",
    base_lang: str = "en",
) -> dict:
    """Plan localization for one track and export deterministic ``srt`` or ``vtt`` text."""
    kind = str(fmt or "srt").strip().lower()
    if kind not in ("srt", "vtt"):
        raise VideoRenderError("invalid_subtitle_format", "Subtitle format must be 'srt' or 'vtt'")
    loc = plan_localization(base_lang, [], cues)
    track = loc["tracks"][0] if loc.get("tracks") else {"lang": base_lang, "cues": []}
    content = format_srt(track) if kind == "srt" else format_vtt(track)
    return {
        "format": kind,
        "lang": track["lang"],
        "cue_count": len(_extract_cues(track)),
        "content": content,
        "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
    }
