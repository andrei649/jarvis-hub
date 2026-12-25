"""creative/video_renderer.py — Deterministic SRT/VTT export & governed local FFmpeg renderer.

Bridges ``creative/video_pipeline.py`` (pure production planner) to local offline execution:

* ``format_srt(track)`` / ``format_vtt(track)`` — pure, zero-dependency, deterministic subtitle
  serialization from ``plan_localization`` tracks or cue lists, sanitizing control characters,
  blank-line cue splits, and ``-->`` header injection.
* ``render_video_plan_local(...)`` — governed local ``ffmpeg`` renderer over approved workspace
  roots with zero network protocols and no playlists or manifests (``local_media.LOCAL_INPUT``),
  ``OwnedJobProcess`` containment on Windows, atomic output swap, and SHA-256 provenance receipts.
* **Publish remains held**: rendering produces a local reviewable ``.mp4`` + provenance receipt
  (``published: False``, ``release_held: True``); external publishing stays gated behind
  ``creative/publishing.py`` and the Action Kernel.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import re
import shutil
import signal
import subprocess  # nosec B404 - fixed argv, shell=False, local file protocol whitelist only
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

from ..env_config import env_str
from ..local_media import LOCAL_INPUT
from .provenance import fingerprint
from .video_pipeline import build_video_plan, plan_localization

MAX_RENDER_SCENES = 32
MAX_TOTAL_RENDER_SECONDS = 600.0
MAX_INPUT_FILE_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
MAX_SUBTITLE_CUES = 2000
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


def _build_ffmpeg_command(
    ffmpeg_bin: str,
    scenes: list[dict],
    effects_plan: dict,
    temp_output: Path,
    *,
    width: int,
    height: int,
    fps: int,
) -> list[str]:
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
    concat_inputs: list[str] = []
    for idx, sc in enumerate(scenes):
        cmd.extend([*LOCAL_INPUT, "-i", sc["resolved_source"]])
        dur = sc["seconds"]
        chain = [
            f"trim=duration={dur:.3f}",
            "setpts=PTS-STARTPTS",
            *post_filters,
            f"scale={width}:{height}:force_original_aspect_ratio=decrease",
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2",
            "setsar=1",
            f"fps={fps}",
            "format=yuv420p",
        ]
        label = f"v{idx}"
        filter_parts.append(f"[{idx}:v]{','.join(chain)}[{label}]")
        concat_inputs.append(f"[{label}]")
    filter_parts.append(f"{''.join(concat_inputs)}concat=n={len(scenes)}:v=1:a=0[vout]")
    cmd.extend([
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[vout]",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-an",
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


async def _run_windows_ffmpeg(command: list[str], scratch: Path, env: dict[str, str], timeout_s: float) -> bytes:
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


def _run_posix_ffmpeg(command: list[str], scratch: Path, env: dict[str, str], timeout_s: float) -> None:
    child = subprocess.Popen(  # nosec B603
        command,
        cwd=str(scratch),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        _out, err = child.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        raise VideoRenderError("render_timeout", "FFmpeg render exceeded timeout") from exc
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
    if child.returncode != 0:
        detail = (err or b"").decode("utf-8", errors="replace").strip()[:400]
        raise VideoRenderError("ffmpeg_failed", detail or f"FFmpeg exited with code {child.returncode}")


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
) -> dict:
    """Render a ``video_pipeline`` plan locally via governed ``ffmpeg`` without publishing."""
    if (
        not isinstance(width, int) or isinstance(width, bool) or not (64 <= width <= 3840) or width % 2
        or not isinstance(height, int) or isinstance(height, bool) or not (64 <= height <= 2160) or height % 2
        or not isinstance(fps, int) or isinstance(fps, bool) or not (1 <= fps <= 60)
    ):
        raise VideoRenderError("invalid_dimensions", "Even dimensions in [64..3840]x[64..2160] and fps in [1..60] required")
    if not isinstance(timeout_seconds, (int, float)) or not (1.0 <= float(timeout_seconds) <= 300.0):
        raise VideoRenderError("invalid_timeout", "Timeout must be between 1 and 300 seconds")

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

    prepared_scenes: list[dict] = []
    input_hashes: list[dict] = []
    total_duration = 0.0
    for sc in raw_scenes:
        if not isinstance(sc, dict):
            raise VideoRenderError("invalid_scene", "Scene entry must be a dict")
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

    ffmpeg_bin = ffmpeg_path or shutil.which("ffmpeg")
    if not ffmpeg_bin or not Path(ffmpeg_bin).is_file():
        raise VideoRenderError("ffmpeg_unavailable", "Local ffmpeg binary is not installed on PATH")
    ffmpeg_bin = str(Path(ffmpeg_bin).resolve())

    temp_fd, temp_str = tempfile.mkstemp(prefix=".nerva-render-", suffix=".mp4", dir=str(parent_dir))
    os.close(temp_fd)
    temp_out = Path(temp_str)
    try:
        with tempfile.TemporaryDirectory(prefix="nerva-ffmpeg-cwd-") as scratch_str:
            scratch = Path(scratch_str)
            cmd = _build_ffmpeg_command(
                ffmpeg_bin,
                prepared_scenes,
                plan.get("effects") or {},
                temp_out,
                width=width,
                height=height,
                fps=fps,
            )
            env = _minimal_env(ffmpeg_bin)
            if sys.platform == "win32":
                asyncio.run(_run_windows_ffmpeg(cmd, scratch, env, float(timeout_seconds)))
            else:
                _run_posix_ffmpeg(cmd, scratch, env, float(timeout_seconds))
        if not temp_out.is_file() or temp_out.stat().st_size <= 0:
            raise VideoRenderError("empty_render_output", "FFmpeg produced an empty output file")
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
        "effects": (plan.get("effects") or {}).get("effects"),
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
        "runtime_seconds": round(total_duration, 3),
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
