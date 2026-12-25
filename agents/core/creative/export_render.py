"""creative/export_render.py — the export packs as real files, made from one approved cut.

``pipeline.build_export_packs`` says what each platform takes. This module makes the files: an
MP4 for YouTube and Instagram and a PNG still for the README, from a video in the media catalog
that a person approved. The rules:

* **The cut carries the approval.** Its catalog row names the task that made it, and the row's id
  is derived from what was approved. A video without such a task is refused. No second card is
  raised: an export only makes another local copy, and it is not published.
* **A file is measured, not assumed.** After ffmpeg ends, the picture size, the format, the length
  and the bytes are read back from the file. A file that differs from its pack, or is larger than
  the media store keeps, is not stored; the pack then says why and stays ``generated: False``.
* **Nothing is cropped or cut short.** The picture is scaled to fit and the rest is filled with
  black. A cut that is longer than the platform takes is refused, not trimmed. Its sound is kept.
* **The same request twice** gives the file that is already stored.

ffmpeg runs with the limits of ``video_renderer`` on a private copy of the cut, whose digest the
catalog has just checked.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import shutil
import subprocess  # nosec B404 - fixed ffprobe argv, shell=False, local file protocol only
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .. import estop
from ..artifact_store import MAX_UPLOAD, sniff
from ..image_generation_runtime import _task_binding
from ..local_media import LOCAL_INPUT
from ..media_catalog import MediaCatalog
from ..media_library import catalog_snapshot, read_catalog_blob
from ..paths import data_root
from .pipeline import EXPORT_TARGETS, build_export_packs
from .video_renderer import VideoRenderError, _minimal_env, _run_posix_ffmpeg, _run_windows_ffmpeg

logger = logging.getLogger("jarvis.creative.export_render")

VERSION = "export-pack-v1"
#: Names an export in the catalog; the HUD leaves these out of its list of cuts.
BACKEND = "local:export-pack"
#: The media store neither keeps nor serves a larger file.
MAX_PACK_BYTES = MAX_UPLOAD
#: Per file. A ten-minute cut at 1080p has to fit on a slow computer.
RENDER_SECONDS = 900.0
_PROBE_SECONDS = 20.0
#: Encoders round a length to whole frames; more than this is a different length.
_LENGTH_SLACK = 0.5
_MAX_CUT_PIXELS = 7680 * 4320
_LABELS = {"youtube": "YouTube", "instagram": "Instagram", "readme": "README"}
_MEDIA_TYPES = {"mp4": "video/mp4", "png": "image/png"}
_SUFFIXES = {"video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov"}
_RENDERING = threading.Lock()


class ExportRefused(Exception):
    """A request or one file that is refused: a fixed code, a sentence, an HTTP status."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _megabytes(count: int) -> str:
    return f"{count / (1024 * 1024):.1f} MB"


# ── measuring ────────────────────────────────────────────────────────────────

def _probe(ffprobe: str, path: Path) -> dict:
    """What ffprobe reads in a video: picture size, codec, container, length and sound."""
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
        seconds = float(found["format"]["duration"])
        over, under = (picture.get("avg_frame_rate") or "0/1").split("/")
        rate = float(over) / float(under) if float(under) else 0.0
        if run.returncode != 0 or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("no length")
        return {"width": int(picture["width"]), "height": int(picture["height"]),
                "codec": str(picture.get("codec_name") or ""),
                "container": str(found["format"].get("format_name") or ""),
                "seconds": round(seconds, 3), "rate": rate,
                # The sound can outlast the picture. WebM names no length per stream.
                "picture_seconds": min(seconds, float(picture.get("duration") or seconds)),
                "sound": any(s.get("codec_type") == "audio" for s in streams)}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, StopIteration):
        raise ExportRefused("unreadable_video", "The video's size and length cannot be read.") from None


def measure_file(path: Path, *, ffprobe: str) -> dict:
    """The facts of one rendered file, read from the file: format, picture size, length, bytes."""
    size = path.stat().st_size
    with path.open("rb") as handle:
        data = handle.read(MAX_UPLOAD + 1)
    try:
        media_type = sniff(data)
    except ValueError:
        media_type = ""
    if media_type == "image/png":
        from ..media_backends.comfyui import validate_png

        width, height = validate_png(data)
        return {"format": "png", "media_type": media_type, "width": width, "height": height,
                "seconds": None, "bytes": size}
    if media_type != "video/mp4":
        raise ExportRefused("wrong_format", "The rendered file is not a finished PNG or MP4.")
    found = _probe(ffprobe, path)
    return {"format": "mp4" if found["codec"] == "h264" else found["codec"], "media_type": media_type,
            "width": found["width"], "height": found["height"], "seconds": found["seconds"],
            "bytes": size, "sound": found["sound"]}


def check_pack(target: str, measured: dict, *, cut_seconds: float | None = None) -> None:
    """Refuse a file that is not what its pack asks for. The reason names both numbers."""
    spec, name = EXPORT_TARGETS[target], _LABELS[target]
    if measured["bytes"] > MAX_PACK_BYTES:
        raise ExportRefused(
            "over_storage_limit",
            f"The {name} file is over {_megabytes(MAX_PACK_BYTES)}, the most the media store keeps. "
            "Use a shorter cut.")
    if measured["format"] != spec["format"]:
        raise ExportRefused("wrong_format", f"The {name} file is {measured['format'] or 'unknown'}, "
                                            f"and {name} takes {spec['format']}.")
    if (measured["width"], measured["height"]) != (spec["width"], spec["height"]):
        raise ExportRefused(
            "wrong_size", f"The {name} file measures {measured['width']}x{measured['height']}, "
                          f"and {name} takes {spec['width']}x{spec['height']}.")
    if not spec["max_seconds"]:
        return
    seconds = measured["seconds"]
    if seconds > spec["max_seconds"]:
        raise _too_long(target, seconds)
    if cut_seconds is not None and abs(seconds - cut_seconds) > _LENGTH_SLACK:
        raise ExportRefused("wrong_length", f"The {name} file lasts {seconds:g} s, and the cut {cut_seconds:g} s.")


def _too_long(target: str, seconds: float) -> ExportRefused:
    name = _LABELS[target]
    return ExportRefused(
        "too_long", f"The cut lasts {seconds:g} s, and {name} takes at most "
                    f"{EXPORT_TARGETS[target]['max_seconds']} s. Nothing was trimmed; use a shorter cut.")


# ── rendering one file ───────────────────────────────────────────────────────

def _pack_command(ffmpeg: str, source: Path, output: Path, spec: dict, cut: dict) -> list[str]:
    width, height = spec["width"], spec["height"]
    fit = (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
           f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1")
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    if spec["format"] == "png":
        # The middle of the cut: the first frame of a video is often black.
        seconds = cut.get("picture_seconds", cut["seconds"])
        last = seconds - 2.0 / cut["rate"] if cut["rate"] > 0 else 0.0
        at = max(0.0, min(seconds / 2, last))
        return [*command, "-ss", f"{at:.3f}", *LOCAL_INPUT, "-i", str(source), "-map", "0:v:0", "-vf", fit,
                "-frames:v", "1", "-pix_fmt", "rgb24", "-c:v", "png", "-f", "image2", "-update", "1", str(output)]
    return [*command, *LOCAL_INPUT, "-i", str(source), "-map", "0:v:0", "-map", "0:a:0?", "-vf", fit,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
            # Stops an encode that is already too large; the size check below then refuses it.
            "-fs", str(MAX_PACK_BYTES + 1024 * 1024), "-f", "mp4", str(output)]


def _run_ffmpeg(command: list[str], scratch: Path) -> None:
    env = _minimal_env(command[0])
    try:
        if sys.platform == "win32":
            import asyncio

            asyncio.run(_run_windows_ffmpeg(command, scratch, env, RENDER_SECONDS))
        else:
            _run_posix_ffmpeg(command, scratch, env, RENDER_SECONDS)
    except VideoRenderError as exc:
        # ffmpeg's own words can hold local paths: they stay in the log.
        logger.warning("export render failed (%s): %s", exc.code, exc)
        if exc.code == "render_timeout":
            raise ExportRefused("render_timeout", f"The file was not ready after {RENDER_SECONDS:g} s, so it "
                                                  "was stopped. Use a shorter cut.") from None
        raise ExportRefused("render_failed", "ffmpeg could not make this file. The hub's log has its message.") from None


def render_pack(target: str, source: Path, scratch: Path, *, cut: dict, ffmpeg: str, ffprobe: str) -> tuple[Path, dict]:
    """Make one pack's file in *scratch* and return it with its measured facts, or refuse."""
    spec = EXPORT_TARGETS[target]
    if spec["max_seconds"] and cut["seconds"] > spec["max_seconds"]:
        raise _too_long(target, cut["seconds"])
    output = scratch / f"{target}.{spec['format']}"
    _run_ffmpeg(_pack_command(ffmpeg, source, output, spec, cut), scratch)
    if spec["format"] == "png" and not output.is_file():
        # No picture at that moment, because the sound runs on after it: take the first frame.
        _run_ffmpeg(_pack_command(ffmpeg, source, output, spec, {**cut, "picture_seconds": 0.0}), scratch)
    if not output.is_file() or output.stat().st_size <= 0:
        raise ExportRefused("render_failed", "ffmpeg ended without a file.")
    if output.stat().st_size > MAX_PACK_BYTES:
        check_pack(target, {"bytes": output.stat().st_size})
    measured = measure_file(output, ffprobe=ffprobe)
    check_pack(target, measured, cut_seconds=cut["seconds"])
    return output, measured


# ── the approved cut ─────────────────────────────────────────────────────────

def _approved_cut(cut_id: str, root: Path, queue) -> tuple[dict, dict, bytes]:
    """The catalog row and bytes of a video whose own task a person approved."""
    records, _ = catalog_snapshot(root)
    row = records.get(cut_id)
    if row is None:
        raise ExportRefused("cut_not_found", "There is no such cut in the media catalog.", 404)
    if row.get("kind") != "video":
        raise ExportRefused("cut_not_a_video", "The cut must be a video.")
    unapproved = ExportRefused("cut_not_approved", "No approval by a person is on record for this cut. Use a video "
                                                   "that was made from an approved card.", 409)
    task_id = (row.get("meta") or {}).get("task_id")
    if type(task_id) is not int or task_id < 1:
        raise unapproved
    if queue is None:
        raise ExportRefused("approval_unreadable", "The approval of this cut cannot be read now.", 503)
    try:
        task = queue.get(task_id)
        binding = _task_binding(task) if task is not None else ""
    except Exception as exc:
        logger.warning("export: approval record unreadable: %s", type(exc).__name__)
        raise ExportRefused("approval_unreadable", "The approval of this cut cannot be read now.", 503) from None
    if (task is None or task.status != "done" or task.decision not in {"accept", "edit"}
            or not task.decided_by or str(task.decided_by).strip().lower() == "policy"
            or cut_id != "md-" + hashlib.sha256(binding.encode()).hexdigest()[:12]):
        raise unapproved
    if not row.get("sha256"):
        raise unapproved
    try:
        meta, data = read_catalog_blob(cut_id, root, records=records)
    except ValueError:
        raise ExportRefused("cut_changed", "The cut's file is missing, or it changed after it was made.", 409) from None
    if meta["mime"] not in _SUFFIXES:
        raise ExportRefused("cut_not_a_video", "The cut must be a video.")
    return row, meta, data


# ── storing ──────────────────────────────────────────────────────────────────

def _export_id(target: str, sha256: str) -> str:
    spec = EXPORT_TARGETS[target]
    key = json.dumps([VERSION, target, spec["width"], spec["height"], spec["format"], sha256])
    return "md-" + hashlib.sha256(key.encode()).hexdigest()[:12]


def _stored(target: str, cut: dict, root: Path) -> dict | None:
    """The facts of the file an earlier request stored, when it is still there and unchanged."""
    record_id = _export_id(target, cut["sha256"])
    records, _ = catalog_snapshot(root)
    row = records.get(record_id)
    if row is None:
        return None
    measured = (row.get("meta") or {}).get("measured")
    try:
        if (row["meta"].get("cut_sha256") != cut["sha256"] or not isinstance(measured, dict)):
            raise ValueError("another file")
        read_catalog_blob(record_id, root, records=records)
        check_pack(target, measured, cut_seconds=cut["seconds"])
    except (ValueError, KeyError, TypeError, ExportRefused):
        # Its file is gone or changed: render it again under the same id.
        MediaCatalog(root / "media" / "catalog.json").remove(record_id)
        return None
    return {"artifact_id": record_id, "sha256": row["sha256"], "measured": measured, "reused": True}


def _store(target: str, made: Path, measured: dict, cut: dict, root: Path) -> dict:
    folder = root / "media" / "generated"
    if folder.is_symlink() or (root / "media").is_symlink():
        raise ExportRefused("store_unavailable", "The media store cannot be written.", 503)
    folder.mkdir(parents=True, exist_ok=True)
    data = made.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    path = folder.resolve() / f"{uuid.uuid4().hex}{made.suffix}"
    try:
        with open(path, "xb") as handle:
            handle.write(data)
        row = MediaCatalog(root / "media" / "catalog.json").add(
            kind="image" if measured["format"] == "png" else "video",
            prompt=f"{_LABELS[target]} export of {cut['id']}: {cut['prompt']}"[:4096],
            path=str(path), now=time.time(), backend=BACKEND, cloud=False,
            record_id=_export_id(target, cut["sha256"]), sha256=digest,
            meta={"cut": cut["id"], "cut_sha256": cut["sha256"], "target": target, "measured": measured,
                  "generator": VERSION})
    except (OSError, ValueError) as exc:
        path.unlink(missing_ok=True)
        logger.warning("export: the file was not stored: %s", exc)
        raise ExportRefused("store_unavailable", "The file was made, but the media store did not take it.") from None
    return {"artifact_id": row["id"], "sha256": digest, "measured": measured, "reused": False}


# ── the entry ────────────────────────────────────────────────────────────────

def _check_open(kernel) -> None:
    from ..kernel import Action, Verdict
    from ..system_profiles import active_name, heavy_features_enabled

    if estop.is_engaged():
        raise ExportRefused("estop_engaged", "The emergency stop is on, so nothing is rendered.", 409)
    if not heavy_features_enabled():
        raise ExportRefused("paused", f"The '{active_name()}' system profile pauses heavy work such as rendering.", 409)
    if not callable(kernel):
        raise ExportRefused("kernel_unavailable", "The Action Kernel is not available, so nothing is rendered.", 503)
    decision = kernel(Action(kind="creative.draft", title="render export packs", scope="global"))
    if decision.verdict is not Verdict.GRANT:
        raise ExportRefused("not_allowed", f"The Action Kernel did not allow the render: {decision.reason}.", 409)


def _tools() -> tuple[str, str]:
    found = shutil.which("ffmpeg"), shutil.which("ffprobe")
    for name, path in zip(("ffmpeg", "ffprobe"), found, strict=True):
        if not path:
            raise ExportRefused(f"{name}_missing", f"{name} is not installed on the hub's computer. Install ffmpeg, "
                                                   "which brings both ffmpeg and ffprobe, and restart the hub.", 503)
    return str(Path(found[0]).resolve()), str(Path(found[1]).resolve())


def render_export_packs(cut_id: str, title: str, targets, *, queue, kernel, root: Path | None = None) -> dict:
    """Render each requested pack from one approved cut. Blocking: call it off the event loop.

    A refused pack does not stop the others. It keeps ``generated: False`` and carries
    ``refused: {code, reason}``; only a pack whose file was measured and stored says True.
    """
    root = Path(root) if root is not None else data_root()
    row, meta, data = _approved_cut(cut_id, root, queue)
    _check_open(kernel)
    packs = build_export_packs(title, list(dict.fromkeys(targets or [])))
    ffmpeg, ffprobe = _tools()
    if not _RENDERING.acquire(blocking=False):
        raise ExportRefused("busy", "Another export is being rendered. Try again when it is ready.", 429)
    try:
        # ``resolve``: ffmpeg gets a path without links, and Windows a long name.
        with tempfile.TemporaryDirectory(prefix="nerva-export-") as folder:
            scratch = Path(folder).resolve()
            source = scratch / f"cut{_SUFFIXES[meta['mime']]}"
            source.write_bytes(data)
            cut = {**_probe(ffprobe, source), "id": cut_id, "sha256": meta["sha256"],
                   "prompt": str(row.get("prompt") or "")}
            if cut["width"] * cut["height"] > _MAX_CUT_PIXELS:
                raise ExportRefused("cut_too_large", "The cut's picture is larger than 8K.")
            for pack in packs:
                _render_one(pack, source, scratch, cut, root, kernel, ffmpeg=ffmpeg, ffprobe=ffprobe)
    finally:
        _RENDERING.release()
    return {"packs": packs, "published": False, "release_held": True,
            "cut": {"artifact_id": cut_id, "sha256": cut["sha256"], "width": cut["width"],
                    "height": cut["height"], "seconds": cut["seconds"], "approved": True}}


def _render_one(pack: dict, source: Path, scratch: Path, cut: dict, root: Path, kernel, *, ffmpeg: str, ffprobe: str) -> None:
    target = pack["target"]
    try:
        kept = _stored(target, cut, root)
        if kept is None:
            _check_open(kernel)
            made, measured = render_pack(target, source, scratch, cut=cut, ffmpeg=ffmpeg, ffprobe=ffprobe)
            kept = _store(target, made, measured, cut, root)
            made.unlink(missing_ok=True)
    except ExportRefused as exc:
        pack["refused"] = {"code": exc.code, "reason": exc.message}
        return
    except (OSError, ValueError) as exc:
        logger.warning("export: %s failed: %s", target, exc)
        pack["refused"] = {"code": "render_failed", "reason": "The file could not be made. The hub's log has the cause."}
        return
    measured = kept["measured"]
    pack.update(kept, generated=True, asset={
        # What the publish check takes, so the finished file can be named there as it is.
        "artifact_id": kept["artifact_id"], "filename": pack["filename"],
        "media_type": _MEDIA_TYPES[pack["format"]], "bytes": measured["bytes"],
        **({} if measured["seconds"] is None else {"duration_seconds": measured["seconds"]}),
    }, provenance={"generator": VERSION, "cut": cut["id"], "cut_sha256": cut["sha256"],
                   "output_sha256": kept["sha256"], "generated": True})


__all__ = ["ExportRefused", "check_pack", "measure_file", "render_export_packs", "render_pack"]
