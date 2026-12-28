"""creative/render_job.py — a storyboard becomes one video of the media catalog (H516, T-0.47).

``pipeline.plan_pipeline`` puts scenes on a timeline and ``video_renderer`` makes a file from files.
This module goes from the one to the other. A scene names a picture or a clip of the media catalog,
or the words from which ``video_generation`` makes a clip. The rules:

* **Everything that can be refused is refused before a card.** A missing ffmpeg, a transition nobody
  makes, a picture that is not there, a clip that is too short or a price Nerva does not know costs
  the owner no yes.
* **Each clip that has to be made is one paid card of its own**, the same as in a chat, with its own
  most it can cost. A clip is asked for once: a restart finds the card again in the job's record, and
  only the owner's **Continue** asks anew for one that was declined or failed.
* **The render is one more card**, raised when every scene has its file. It names each file. What runs
  is what it names: the job's record and the files' digests are compared again before ffmpeg starts.
* **The video carries where it came from.** Its catalog row names the approved task and the digest of
  each file it is made of, so ``export_render`` takes it as an approved cut. It also keeps the plan it
  came from: one linked record for each stage (``provenance``). A storyboard that was changed after its
  plan is rendered as it was sent, and says which stages no longer match. Nothing is published.

The render card has the kind ``media.video``, whose other cards no provider answers
(``media_gen.refuse_without_a_maker``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .. import estop
from ..artifact_store import MAX_UPLOAD
from ..cloud_image_runtime import _Declined, _safe, _write
from ..image_generation_runtime import _task_binding
from ..media_catalog import MediaCatalog
from ..media_library import CATALOG_ID, catalog_snapshot, read_catalog_blob
from ..paths import data_root
from ..security.store_seal import open_text, seal_text, unopened
from ..vault import _file_lock
from . import video_providers as vp
from .export_render import ExportRefused, _check_open, _megabytes, _tools
from .pipeline import plan_pipeline
from .provenance import compare, fingerprint, plan_id
from .provenance import one_line as _clean
from .video_pipeline import TRANSITIONS, build_video_plan
from .video_renderer import (
    MAX_RENDER_SCENES,
    MAX_RENDER_TIMEOUT_SECONDS,
    VideoRenderError,
    _check_source,
    format_srt,
    render_video_plan_local,
    timeline_frames,
)

logger = logging.getLogger("jarvis.creative.render_job")

VERSION = "storyboard-render-v1"
#: Names a rendered storyboard in the catalog.
BACKEND = "local:storyboard"
#: The picture of the video, by its shape.
SIZES = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (720, 720)}
FPS = 24
#: The media store keeps files of :data:`MAX_UPLOAD`; a longer video would have to look worse than this.
MAX_SECONDS = 180.0
#: The brief of the plan a storyboard came from is kept in the record of its render.
MAX_BRIEF_CHARS = 64 * 1024
JOB_ID = re.compile(r"vr-[a-f0-9]{16}")
_RECENT = 20
_SUFFIXES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
             "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov"}
_WAITING = frozenset({"proposed", "blocked", "deferred"})
_RUNNING = frozenset({"approved", "running"})
#: The scene states that **Continue** asks for again.
_ASK_AGAIN = frozenset({"not_asked", "declined", "expired", "failed"})
#: The renderer's reasons that a person can act on; its other sentences can hold a path of this computer.
_SAID = frozenset({"clip_too_short", "source_too_large", "transition_unsupported", "transition_too_long", "render_too_large",
                   "wrong_length", "invalid_scene_duration", "invalid_scene_count"})
_CLIP_REASONS = {
    "no_video_provider": "No video service is chosen. Choose one under Connect, Integrations, or give the scene a picture or a clip.",
    "credential_not_configured": "The chosen video service has no key.",
    "enforced_mediation_unavailable": "Making clips needs signed approvals (NERVA_TASK_MEDIATION=enforce) and the Action Kernel.",
    "price_unverified": "Nerva has no checked price for this model with this kind of request, so it does not ask for it.",
    "model_required": "The chosen video service needs a model by name.",
    "invalid_model": "The chosen video service has no such model.",
    "invalid_image_input": "The picture to animate must be a PNG that Nerva made.",
    "reference_not_found": "The picture to animate or to follow is not in the media store, or it is not a PNG that Nerva made.",
    "invalid_reference_images": "Name one to seven different pictures to follow.",
    "conflicting_inputs": "A scene can animate one picture or follow several, not both.",
    "modality_unsupported": "This model does not take a picture to animate.",
    "unsupported_video_option": "The chosen video service does not take a picture for this kind of request.",
    "prompt_screening_refused": "The words look as if they hold a key or a password, so they are not sent.",
    "estop_engaged": "The emergency stop is on.",
}


def _refuse_render(exc: VideoRenderError) -> ExportRefused:
    if exc.code in _SAID:
        return ExportRefused(exc.code, f"{exc}.")
    logger.warning("storyboard render failed (%s): %s", exc.code, exc)
    return ExportRefused(exc.code, {
        "render_timeout": f"The video was not ready after {MAX_RENDER_TIMEOUT_SECONDS:g} s, so it was stopped.",
        "render_stopped": "The render was stopped before it was finished.",
        "unreadable_media": "A file of a scene cannot be read as a picture or a video.",
    }.get(exc.code, "ffmpeg could not make the video. The hub's log has its message."))


def matches(task) -> bool:
    payload = getattr(task, "payload", None)
    return (getattr(task, "kind", None) == "media.video" and isinstance(payload, dict)
            and isinstance(payload.get("render"), str))


# ── the plan and the card ────────────────────────────────────────────────────


def _plan(job: dict) -> dict:
    return build_video_plan({
        "title": job["title"], "base_lang": job["base_lang"], "target_langs": job["target_langs"],
        "scenes": [{key: scene[key] for key in ("id", "seconds", "transition", "caption")} for scene in job["scenes"]],
    })


def _planned(job: dict) -> dict:
    """The plan as the storyboard is now: the brief of its plan with the scenes of the job."""
    return plan_pipeline({**job["brief"], "base_lang": job["base_lang"], "target_langs": job["target_langs"], "scenes": job["scenes"]})


def _origin(job: dict, kept: dict | None) -> dict | None:
    """The plan a storyboard came from, and which of its stages still match. None for a storyboard
    from before plans were kept."""
    if not isinstance(kept, dict) or not isinstance(job.get("brief"), dict):
        return None
    chain = kept.get("chain") or []
    stages = compare(chain, _planned(job))
    return {"plan_id": kept.get("id"), "goal": kept.get("goal"), "stages": stages, "files": None, "video": None,
            "matches": kept.get("id") == plan_id(chain) and all(stage["matches"] for stage in stages)}


def _named(index: int, scene: dict) -> str:
    return f"scene {index + 1}" + (f" ({scene['id']})" if scene["id"] != f"scene {index + 1}" else "")


def _opening(index: int, scene: dict) -> str:
    """The scene's name at the start of a sentence, its own part as the person wrote it."""
    return "S" + _named(index, scene)[1:]


def _identity(job: dict) -> str:
    """What the render card binds: the files and how they are joined."""
    return fingerprint([VERSION, job["title"], job["aspect"], [
        [scene["id"], scene["seconds"], scene["transition"], scene["caption"], (scene["source"] or {}).get("id"),
         (scene["source"] or {}).get("sha256")] for scene in job["scenes"]], *([job["plan"]] if job.get("plan") else [])])


def _card(job: dict) -> tuple[str, dict]:
    """The title of the render card and the lines a person reads before deciding."""
    seconds, count = _plan(job)["runtime_seconds"], len(job["scenes"])
    width, height = SIZES[job["aspect"]]
    lines = {
        "video": job["title"],
        "result": f"{width}x{height}, {seconds:g} s, at most {_megabytes(MAX_UPLOAD)}, with the sound of its clips",
        "effect": "Made on this computer with ffmpeg and kept in the media store. Nothing is sent or published.",
    }
    for index, scene in enumerate(job["scenes"]):
        source = scene["source"]
        lines[_named(index, scene)] = (
            f"{source['kind']} {source['id']}, {scene['seconds']:g} s"
            + (f", after a {scene['transition']}" if index and scene["transition"] != "cut" else ""))
    if any(scene["caption"] for scene in job["scenes"]):
        lines["captions"] = "Kept beside the video as subtitles, not written into the picture."
    return f"Join {count} scene{'' if count == 1 else 's'} into the video \"{job['title']}\", {seconds:g} s, on this computer", lines


def card_lines(task) -> list[tuple[str, str]]:
    """The lines of a render card, for the surfaces that show one."""
    preview = task.payload.get("preview") if matches(task) else None
    return [(str(name), str(value)) for name, value in preview.items()] if isinstance(preview, dict) else []


class RenderJobs:
    """The storyboard renders of one hub, each a sealed JSON record under ``media/render-jobs``."""

    def __init__(self, *, worker, videos=None, kernel=None, root=None) -> None:
        self.worker, self.videos, self.kernel = worker, videos, kernel
        self.root = Path(root) if root is not None else data_root()

    @classmethod
    def of(cls, orch) -> RenderJobs:
        from ..kernel.binding import make_action_kernel

        return cls(worker=getattr(orch, "autonomy", None), videos=getattr(orch, "cloud_videos", None),
                   kernel=make_action_kernel(orch) if orch is not None else None)

    # ── the record ───────────────────────────────────────────────────────────

    @property
    def _folder(self) -> Path:
        return _safe(self.root / "media" / "render-jobs")

    def _load(self, job_id: object) -> dict:
        if isinstance(job_id, str) and JOB_ID.fullmatch(job_id):
            try:
                path = self._folder / f"{job_id}.json"
                if not path.is_symlink():
                    job = json.loads(open_text(path.read_text(encoding="utf-8")))
                    # A record with a part that stays sealed would ask a service for other words.
                    if isinstance(job, dict) and job.get("id") == job_id and job.get("version") == VERSION and not unopened(job):
                        return job
            except (OSError, ValueError):
                logger.warning("a storyboard record cannot be read: %s", job_id)
        raise ExportRefused("render_not_found", "There is no such render.", 404)

    def _save(self, job: dict) -> None:
        text = seal_text(json.dumps(job, ensure_ascii=False))
        _write(self._folder / f"{job['id']}.json", text.encode("utf-8"), replace=True)

    def _lock(self, name: str):
        return _file_lock(self._folder / f"{name}.lock")

    def _jobs(self, limit: int | None = _RECENT) -> list[dict]:
        """The newest records, or all of them, newest first."""
        def age(path: Path) -> float:
            try:
                return path.stat().st_mtime
            except OSError:
                return 0.0

        found = []
        for path in sorted(self._folder.glob("vr-*.json"), key=age, reverse=True)[:limit]:
            try:
                found.append(self._load(path.stem))
            except ExportRefused:
                continue
        return sorted(found, key=lambda job: job["created_at"], reverse=True)

    # ── what the queue says ──────────────────────────────────────────────────

    def _task_state(self, task_id: int | None) -> tuple[str, str, dict]:
        """``(state, reason, result)`` of one card: waiting, making, made, declined, expired or failed."""
        task = self.worker.queue.get(task_id) if task_id else None
        if task is None:
            return "not_asked", "", {}
        result = task.result if isinstance(task.result, dict) else {}
        reason = str(result.get("reason") or result.get("error") or "")[:200]
        if task.status in _WAITING:
            return "waiting", "", result
        if task.status in _RUNNING:
            return "making", "", result
        if task.status == "done" and result.get("status") == "ok":
            return "made", "", result
        if task.status in {"rejected", "expired"}:
            return {"rejected": "declined"}.get(task.status, task.status), reason, result
        return "failed", reason or str(result.get("status") or task.status), result

    def _scene_state(self, scene: dict) -> tuple[str, str, str]:
        """``(state, reason, catalog id)`` of one scene."""
        if scene["source"]:
            return "ready", "", scene["source"]["id"]
        state, reason, result = self._task_state(scene["task_id"])
        if state != "made":
            return state, reason, ""
        found = (result.get("result") or {}).get("catalog_id")
        return ("ready", "", found) if isinstance(found, str) and CATALOG_ID.fullmatch(found) else ("failed", "no_file", "")

    def view(self, job: dict) -> dict:
        """The job as its owner sees it. Reads the queue; writes and asks nothing."""
        plan, scenes = _plan(job), []
        for scene, slot in zip(job["scenes"], plan["assembly"]["scenes"], strict=True):
            state, reason, media = self._scene_state(scene)
            scenes.append({
                "id": scene["id"], "seconds": scene["seconds"], "transition": slot["transition"], "start": slot["start"],
                "end": slot["end"], "caption": scene["caption"], "state": state, "reason": reason, "media": media,
                "kind": (scene["source"] or {}).get("kind") or "clip", "made_from_words": scene["clip"] is not None,
                "prompt": (scene["clip"] or {}).get("prompt", ""), "task_id": scene["task_id"], "cost": scene["cost"],
            })
        card, reason, result = self._task_state((job["render"] or {}).get("task_id"))
        video = result.get("video") if card == "made" else None
        states = {scene["state"] for scene in scenes}
        if card == "made":
            state = "done"
        elif card in {"waiting", "making"}:
            state = {"waiting": "waiting_for_your_yes", "making": "rendering"}[card]
        elif card != "not_asked" or job["problem"] or states & _ASK_AGAIN:
            state = "stopped"
        else:
            state = "clips_ready" if states == {"ready"} else "waiting_for_clips"
        why = "" if state != "stopped" else (job["problem"] or {}).get("message") or self._why(scenes, card, reason, result)
        return {
            "id": job["id"], "title": job["title"], "created_at": job["created_at"], "aspect": job["aspect"],
            "width": SIZES[job["aspect"]][0], "height": SIZES[job["aspect"]][1], "seconds": plan["runtime_seconds"],
            "state": state, "why": why, "can_continue": state in {"stopped", "clips_ready"}, "scenes": scenes,
            "clips_cost_usd": round(sum(float((scene["cost"] or {}).get("usd") or 0) for scene in job["scenes"]), 2),
            "render_task_id": (job["render"] or {}).get("task_id"), "video": video, "generated": state == "done",
            "captions": [{"lang": track["lang"], "needs_translation": track["needs_translation"], "srt": format_srt(track)}
                         for track in plan["localization"]["tracks"] if track["cues"]],
            "provenance": _origin(job, job.get("plan")),
            "published": False, "release_held": True,
        }

    def one(self, job_id: str) -> dict:
        """One render. A finished one is held against its files as they are now, which reads each of them."""
        self._readable()
        job = self._load(job_id)
        found = self.view(job)
        if found["video"] and found["provenance"]:
            found["provenance"] = self._checked(job, found["video"])
        return found

    def _checked(self, job: dict, video: dict) -> dict:
        """What the media store keeps with the video, held against the storyboard, its files and the video itself."""
        records, _ = catalog_snapshot(self.root)
        meta = (records.get(video["artifact_id"]) or {}).get("meta") or {}
        # Without its row the video is gone from the store, and the job still knows the plan.
        found = _origin(job, meta.get("plan") if meta else job["plan"]) or {**_origin(job, job["plan"]), "matches": False}

        def same(item_id: str, digest: str) -> bool:
            try:
                return self._read(item_id, 0, {"id": ""}, records)[0]["sha256"] == digest
            except ExportRefused:
                return False

        found["video"] = same(video["artifact_id"], video["sha256"])
        found["files"] = [{"scene": scene["id"], "media": item.split(" ")[0], "matches": same(*item.split(" "))}
                          for scene, item in zip(job["scenes"], video["inputs"], strict=False)]
        found["matches"] = found["matches"] and found["video"] and all(item["matches"] for item in found["files"])
        return found

    def recent(self) -> list[dict]:
        self._readable()
        return [self.view(job) for job in self._jobs()]

    def _readable(self) -> None:
        if self.worker is None:
            raise ExportRefused("approval_queue_unavailable", "The approval queue is not available, so the state of a render cannot be read.", 503)

    @staticmethod
    def _why(scenes: list[dict], card: str, reason: str, result: dict) -> str:
        said = {"declined": "was declined", "expired": "waited too long for an answer", "failed": "failed",
                "not_asked": "was not asked for yet"}
        if card != "not_asked":
            return str(result.get("detail") or f"The render {said[card]}{f' ({reason})' if reason and card == 'failed' else ''}.")
        return " ".join(f"The clip of {_named(index, scene)} {said[scene['state']]}"
                        f"{' (' + scene['reason'] + ')' if scene['reason'] and scene['state'] == 'failed' else ''}."
                        for index, scene in enumerate(scenes) if scene["state"] in said)

    # ── asking ───────────────────────────────────────────────────────────────

    def _open(self) -> None:
        if self.worker is None:
            raise ExportRefused("approval_queue_unavailable", "The approval queue is not available, so nothing is rendered.", 503)
        _check_open(self.kernel)
        _tools()

    def _new(self, request: dict) -> dict:
        """The job of a request, its plan checked; no file is read yet."""
        aspect = request.get("aspect") or "16:9"
        if aspect not in SIZES:
            raise ExportRefused("unknown_shape", f"The picture can be {', '.join(SIZES)}.")
        given = request.get("scenes") or []
        if not 1 <= len(given) <= MAX_RENDER_SCENES:
            raise ExportRefused("invalid_scene_count", f"A video takes 1 to {MAX_RENDER_SCENES} scenes.")
        job = {"version": VERSION, "id": "vr-" + uuid.uuid4().hex[:16], "created_at": time.time(),
               "title": _clean(request.get("title"), 120) or "Untitled", "aspect": aspect,
               "base_lang": _clean(request.get("base_lang"), 12) or "en",
               "target_langs": [_clean(lang, 12) for lang in request.get("target_langs") or []],
               "scenes": [], "render": None, "problem": None}
        for index, asked in enumerate(given):
            name = _clean(asked.get("id"), 80) or f"scene {index + 1}"
            transition = _clean(asked.get("transition"), 40).lower() or "cut"
            source, prompt = str(asked.get("source") or "").strip(), str(asked.get("prompt") or "").strip()
            seconds = float(asked.get("seconds") or 0)
            scene = {"id": name, "seconds": round(seconds, 3), "transition": transition, "caption": str(asked.get("caption") or "").strip()[:500],
                     "source": {"id": source} if source else None, "clip": None, "task_id": None, "cost": None}
            if bool(source) == bool(prompt):
                raise ExportRefused("scene_needs_one_source", f"{_opening(index, scene)} needs either a picture or clip of the "
                                                              "media store, or the words for a new clip.")
            if index == 0 and transition != "cut":
                raise ExportRefused("transition_on_first_scene", f"The first scene has none before it, so the transition '{transition}' cannot "
                                                                 "be made. Put it on the scene it leads into.")
            # A frame is the shortest scene, and a length that is no number is no length.
            if not math.isfinite(seconds) or seconds < 1 / FPS:
                raise ExportRefused("invalid_scene_duration", f"{_opening(index, scene)} needs a length in seconds.")
            if prompt:
                scene["clip"] = {"prompt": prompt, "image": str(asked.get("image") or "").strip(),
                                 "references": [str(ref).strip() for ref in asked.get("references") or []],
                                 "model": str(asked.get("model") or "").strip()}
            elif asked.get("image") or asked.get("references") or asked.get("model"):
                raise ExportRefused("scene_needs_words", f"{_opening(index, scene)} has no words for a new clip, so there is nothing "
                                                         "to do with a picture to animate, pictures to follow or a model.")
            job["scenes"].append(scene)
        plan = build_video_plan({"scenes": [{key: s[key] for key in ("id", "seconds", "transition")} for s in job["scenes"]]})
        try:
            timeline_frames(plan, FPS)
        except VideoRenderError as exc:
            raise _refuse_render(exc) from None
        if plan["runtime_seconds"] > MAX_SECONDS:
            raise ExportRefused("too_long", f"The scenes last {plan['runtime_seconds']:g} s, and a video here can last {MAX_SECONDS:g} s: the "
                                            f"media store keeps files of up to {_megabytes(MAX_UPLOAD)}.")
        brief = request.get("brief")
        given_brief = brief or {"goal": job["title"]}
        job["brief"] = {key: given_brief.get(key) for key in ("goal", "format", "platforms", "inputs")}
        if len(json.dumps(job["brief"], ensure_ascii=False)) > MAX_BRIEF_CHARS:
            raise ExportRefused("plan_too_large", f"The plan has more than {MAX_BRIEF_CHARS // 1024} KB of text, too much to keep with a video. "
                                                  "Shorten its source inputs, or ask for the video without the plan.")
        planned = plan_pipeline(brief) if brief else _planned(job)
        job["plan"] = {"id": planned["provenance"]["plan_id"], "goal": planned["goal"], "chain": planned["provenance"]["chain"]}
        job["asked"] = fingerprint([*(job[key] for key in ("title", "aspect", "base_lang", "target_langs", "scenes")),
                                    *([job["plan"]["id"]] if brief else [])])
        return job

    def _read(self, item_id: str, index: int, scene: dict, records: dict) -> tuple[dict, bytes]:
        """A picture (by its catalog id, or the id the Images page shows) or a clip, whole and unchanged."""
        gone = ExportRefused("media_not_found", f"{_opening(index, scene)} names {_clean(item_id, 64)}, and the media store has no such "
                                                "picture or clip, or its file changed.", 404)
        try:
            if vp.ARTIFACT_ID.fullmatch(item_id):
                from ..media_backends.comfyui import artifact_bytes

                data = artifact_bytes(item_id, self.root / "media" / "generated")
                meta = {"mime": "image/png", "sha256": hashlib.sha256(data).hexdigest()}
            else:
                meta, data = read_catalog_blob(item_id, self.root, records=records)
        except ValueError:
            raise gone from None
        if meta["mime"] not in _SUFFIXES:
            raise ExportRefused("not_a_picture_or_clip", f"{_opening(index, scene)} names a file that is neither a picture (PNG, JPEG, WebP) nor a video.")
        return meta, data

    def _bind_sources(self, job: dict) -> None:
        """Read the file of each scene once: it is there, it can be shown for the scene's length, and
        its digest goes into the job."""
        _ffmpeg, ffprobe = _tools()
        records, _ = catalog_snapshot(self.root)
        with tempfile.TemporaryDirectory(prefix="nerva-storyboard-") as folder:
            for index, scene in enumerate(job["scenes"]):
                if not scene["source"] or scene["source"].get("sha256"):
                    continue
                meta, data = self._read(scene["source"]["id"], index, scene, records)
                path = Path(folder).resolve() / f"scene{_SUFFIXES[meta['mime']]}"
                path.write_bytes(data)
                try:
                    found = _check_source({**scene, "id": _named(index, scene), "resolved_source": str(path)}, index, ffprobe)
                except VideoRenderError as exc:
                    raise _refuse_render(exc) from None
                scene["source"].update(kind="picture" if found["still"] else "clip", sha256=meta["sha256"])

    def _picture(self, item_id: str, records: dict) -> str:
        """The id under which the video service's picture input knows a picture of the gallery."""
        row = records.get(item_id)
        path = Path(str(row.get("path") or "")) if row else None
        if (path is not None and path.suffix == ".png" and vp.ARTIFACT_ID.fullmatch(path.stem)
                and path.parent == (self.root / "media" / "generated").resolve()):
            return path.stem
        return item_id

    def _clip_args(self, job: dict, scene: dict) -> dict:
        records, _ = catalog_snapshot(self.root)
        clip = scene["clip"]
        args = {"prompt": clip["prompt"], "duration": clip.get("duration") or math.ceil(scene["seconds"]), "aspect_ratio": job["aspect"]}
        if clip["model"]:
            args["model"] = clip["model"]
        if clip["image"]:
            args["image"] = self._picture(clip["image"], records)
        if clip["references"]:
            args["reference_images"] = [self._picture(ref, records) for ref in clip["references"]]
        return args

    def _clip_refused(self, index: int, scene: dict, exc: Exception) -> ExportRefused:
        code = str(getattr(exc, "reason", "") or (exc if isinstance(exc, vp.VideoRequestError) else "clip_refused"))
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
            code = "clip_refused"
        if code == "clip_refused":
            logger.warning("storyboard: a clip was refused (type=%s)", type(exc).__name__)
        return ExportRefused(code, f"{_opening(index, scene)}: {_CLIP_REASONS.get(code, 'the clip cannot be asked for (' + code + ').')}")

    @staticmethod
    def _long_enough(args: dict, seconds: float) -> dict:
        """The request for the shortest clip of this model that fills *seconds*, else for its longest.
        A model makes certain lengths only, and the nearest one can be too short."""
        best = None
        for duration in range(args["duration"], 31):
            body = vp.normalize_request({**args, "duration": duration})
            if best is None or body["billed_seconds"] > best[1]["billed_seconds"]:
                best = duration, body
            if body["billed_seconds"] >= seconds:
                break
        if best is None:                    # longer than any service makes in one clip
            best = 30, vp.normalize_request({**args, "duration": 30})
        args["duration"] = best[0]
        return best[1]

    def _price_clips(self, job: dict, wanted: list[int]) -> None:
        """Check every clip that has to be made, and say what each can cost, before the first is asked for."""
        for index in wanted:
            scene = job["scenes"][index]
            scene["clip"].pop("duration", None)     # the length that an earlier service was asked for
            try:
                if self.videos is None:
                    raise _Declined("no_video_provider", "")
                name = vp.chosen()
                if not name:
                    raise _Declined("no_video_provider", "")
                self.videos._available(name)
                args = {**self._clip_args(job, scene), "provider": name}
                body = self._long_enough(args, scene["seconds"])
                self.videos._bind_images(body)
                if self.videos.redact(body["prompt"]) != body["prompt"]:
                    raise _Declined("prompt_screening_refused", "")
            except ValueError as exc:
                raise self._clip_refused(index, scene, exc) from None
            if body["billed_seconds"] < scene["seconds"]:
                raise ExportRefused("clip_too_short", f"{_opening(index, scene)} lasts {scene['seconds']:g} s, and this model makes at most "
                                                      f"{body['billed_seconds']} s in one clip. Split the scene.")
            scene["clip"]["duration"], scene["cost"] = args["duration"], vp.estimate(body)

    def _ask_clip(self, job: dict, index: int) -> None:
        from ..action_origin import current_action_origin
        from ..autonomy.queue import KernelRefused

        scene = job["scenes"][index]
        try:
            scene["task_id"] = self.videos.submit(self._clip_args(job, scene), current_action_origin())
        except KernelRefused as exc:
            raise ExportRefused("not_allowed", f"{_opening(index, scene)}: {exc}", 409) from None
        except Exception as exc:
            raise self._clip_refused(index, scene, exc) from None
        self._save(job)

    def start(self, request: dict) -> dict:
        """Check a storyboard, then ask: for each clip that has to be made, else for the render."""
        self._open()
        job = self._new(request)
        with self._lock("start"):
            for earlier in self._jobs():
                if earlier.get("asked") == job["asked"] and self.view(earlier)["state"] in {
                        "waiting_for_clips", "waiting_for_your_yes", "rendering"}:
                    return {**self.view(earlier), "already_asked": True}      # pressed twice: no second paid card
            self._bind_sources(job)
            wanted = [index for index, scene in enumerate(job["scenes"]) if scene["clip"]]
            self._price_clips(job, wanted)
            self._save(job)
            # Still under the first lock: until its cards are there, the same storyboard sent at the
            # same moment would not see that this one asks for them.
            with self._lock(job["id"]):
                try:
                    for index in wanted:
                        self._ask_clip(job, index)
                    self._ask_render(job)
                except ExportRefused:
                    self._take_back(job)
                    raise
                return self.view(job)

    def _take_back(self, job: dict) -> None:
        """One clip was refused after others were asked for: none of them is paid for nothing."""
        left = False
        for scene in job["scenes"]:
            if scene["task_id"]:
                try:
                    self.worker.queue.withdraw(scene["task_id"], by="storyboard", reason="another_scene_was_refused")
                except Exception as exc:  # noqa: BLE001 — it was answered meanwhile: the job keeps its record
                    logger.warning("storyboard: a clip's card could not be taken back (type=%s)", type(exc).__name__)
                    left = True
        if not left:
            (self._folder / f"{job['id']}.json").unlink(missing_ok=True)

    def _settle(self, job: dict) -> bool:
        """Take in the clips that were made. True when every scene has its file."""
        for scene in job["scenes"]:
            if not scene["source"]:
                state, _reason, media = self._scene_state(scene)
                if state == "ready":
                    scene["source"] = {"id": media}
        return all(scene["source"] for scene in job["scenes"])

    def _ask_render(self, job: dict) -> None:
        """One card for the render, when every scene has its file and none is open."""
        from ..action_origin import current_action_origin
        from ..autonomy.queue import KernelRefused

        if not self._settle(job):
            self._save(job)
            return
        if self._task_state((job["render"] or {}).get("task_id"))[0] in {"waiting", "making", "made"}:
            return
        self._bind_sources(job)
        title, preview = _card(job)
        payload = {"render": job["id"], "nonce": uuid.uuid4().hex, "plan_sha256": _identity(job), "preview": preview}
        try:
            task_id = self.worker.govern_enqueue(agent="pepper", kind="media.video", title=title, payload=payload, risk_tier=2,
                                                 autonomy_level="ask", origin=current_action_origin())
        except KernelRefused as exc:
            raise ExportRefused("not_allowed", f"{exc}", 409) from None
        except Exception as exc:
            logger.warning("storyboard: the render card was not taken (type=%s)", type(exc).__name__)
            raise ExportRefused("approval_queue_refused", "The approval queue did not take the render.", 503) from None
        job["render"] = {"task_id": task_id, "binding": _task_binding(self.worker.queue.get(task_id))}
        job["problem"] = None
        self._save(job)

    def go_on(self, job_id: str) -> dict:
        """The owner's **Continue**: ask again for what was declined, failed or never asked."""
        self._open()
        with self._lock(self._load(job_id)["id"]):
            job = self._load(job_id)
            again = [index for index, scene in enumerate(job["scenes"]) if self._scene_state(scene)[0] in _ASK_AGAIN]
            self._price_clips(job, again)
            for index in again:
                self._ask_clip(job, index)
            self._ask_render(job)
            return self.view(job)

    def clip_made(self, task, result: object) -> None:
        """A clip's card ran. When it was the last one a storyboard waited for, ask for the render."""
        if not isinstance(result, dict) or result.get("status") != "ok":
            return
        media = (result.get("result") or {}).get("catalog_id")
        for found in self._jobs(None):
            if not any(scene["task_id"] == task.id and not scene["source"] for scene in found["scenes"]):
                continue
            with self._lock(found["id"]):
                job = self._load(found["id"])
                for scene in job["scenes"]:
                    if scene["task_id"] == task.id and not scene["source"]:
                        scene["source"] = {"id": media}
                self._save(job)
                if not self._settle(job):
                    return                  # another clip is still open, so nothing can hinder the render yet
                try:
                    self._open()
                    self._ask_render(job)
                except ExportRefused as exc:
                    job["problem"] = {"code": exc.code, "message": exc.message}
                    self._save(job)
            return

    # ── rendering ────────────────────────────────────────────────────────────

    def _approved(self, task) -> dict:
        """The job of an accepted card, when it is still exactly what the card says."""
        from ..autonomy.worker import HUMAN_APPROVALS, MACHINE_DECIDERS

        if (task.autonomy_level != "ask" or task.decision not in HUMAN_APPROVALS
                or str(task.decided_by or "").strip().lower() in MACHINE_DECIDERS):
            raise ExportRefused("human_decision_required", "Only a person's yes starts a render.")
        job = self._load(task.payload["render"])
        changed = ExportRefused("card_does_not_match", "The storyboard is not the one on the card, so nothing was rendered.")
        if (job["render"] or {}).get("binding") != _task_binding(task) or task.payload.get("plan_sha256") != _identity(job):
            raise changed
        if task.payload.get("preview") != _card(job)[1]:
            raise changed
        return job

    def _stored(self, record_id: str, records: dict) -> dict | None:
        """The video an earlier run of this card kept, when the hub stopped before it said so."""
        if record_id not in records:
            return None
        meta, _data = read_catalog_blob(record_id, self.root, records=records)
        return {"artifact_id": record_id, "sha256": meta["sha256"], "bytes": meta["size"], **{
            key: records[record_id]["meta"].get(key) for key in ("seconds", "width", "height", "sound", "inputs")},
            "plan_id": (records[record_id]["meta"].get("plan") or {}).get("id")}

    def _render(self, task, stopped) -> dict:
        job = self._approved(task)
        record_id = "md-" + hashlib.sha256(_task_binding(task).encode()).hexdigest()[:12]
        records, _ = catalog_snapshot(self.root)
        kept = self._stored(record_id, records)
        if kept is not None:
            return kept
        self._open()
        width, height = SIZES[job["aspect"]]
        plan = _plan(job)
        with tempfile.TemporaryDirectory(prefix="nerva-storyboard-") as name:
            folder = Path(name).resolve()
            for index, (scene, slot) in enumerate(zip(job["scenes"], plan["assembly"]["scenes"], strict=True)):
                meta, data = self._read(scene["source"]["id"], index, scene, records)
                if meta["sha256"] != scene["source"]["sha256"]:
                    raise ExportRefused("media_changed", f"The file of {_named(index, scene)} changed after the card was made.", 409)
                path = folder / f"scene{index}{_SUFFIXES[meta['mime']]}"
                path.write_bytes(data)
                slot.update(source=str(path), id=_named(index, scene))
            try:
                made = render_video_plan_local(plan, folder / "video.mp4", allowed_roots=[folder], width=width, height=height, fps=FPS,
                                               timeout_seconds=MAX_RENDER_TIMEOUT_SECONDS, export_subtitles=False,
                                               max_bytes=MAX_UPLOAD, stopped=stopped)
            except VideoRenderError as exc:
                raise _refuse_render(exc) from None
            _check_open(self.kernel)                   # the emergency stop may have come meanwhile
            return self._keep(task, job, record_id, folder / "video.mp4", {
                "seconds": made["runtime_seconds"], "width": width, "height": height, "sound": made["sound"]})

    def _keep(self, task, job: dict, record_id: str, made: Path, measured: dict) -> dict:
        data = made.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        inputs = [f"{scene['source']['id']} {scene['source']['sha256']}" for scene in job["scenes"]]
        path = _safe(self.root / "media" / "generated").resolve() / f"{uuid.uuid4().hex}.mp4"
        try:
            with open(path, "xb") as handle:
                handle.write(data)
            MediaCatalog(self.root / "media" / "catalog.json").add(
                kind="video", prompt=job["title"], path=str(path), now=time.time(), backend=BACKEND, cloud=False, record_id=record_id,
                sha256=digest, meta={"task_id": task.id, "sha256": digest, "render": job["id"], "generator": VERSION,
                                     "plan_sha256": task.payload["plan_sha256"], "inputs": inputs, **measured,
                                     **({"plan": job["plan"]} if job.get("plan") else {})})
        except (OSError, ValueError) as exc:
            path.unlink(missing_ok=True)
            logger.warning("storyboard: the video was not kept: %s", exc)
            raise ExportRefused("store_unavailable", "The video was made, but the media store did not take it.", 503) from None
        return {"artifact_id": record_id, "sha256": digest, "bytes": len(data), "inputs": inputs, **measured,
                "plan_id": (job.get("plan") or {}).get("id")}

    async def run(self, task) -> dict:
        """The accepted card: render once, off the loop. The emergency stop and the worker end it."""
        ended = threading.Event()
        work = asyncio.create_task(asyncio.to_thread(self._render, task, lambda: ended.is_set() or estop.is_engaged()))
        try:
            video = await asyncio.shield(work)
        except asyncio.CancelledError:
            ended.set()
            await asyncio.wait({work}, timeout=15)
            raise
        except ExportRefused as exc:
            if exc.code == "render_stopped" and estop.is_engaged():
                return {"status": "refused", "reason": "estop_engaged", "detail": "The emergency stop ended the render. Nothing was kept."}
            declined = exc.code in {"estop_engaged", "paused", "kernel_unavailable", "not_allowed", "human_decision_required",
                                    "card_does_not_match", "media_changed", "media_not_found", "render_not_found", "ffmpeg_missing", "ffprobe_missing"}
            return {"status": "refused" if declined else "failed", "reason": exc.code, "detail": exc.message}
        return {"status": "ok", "video": video, "published": False}


# ── wiring ───────────────────────────────────────────────────────────────────


async def off_the_loop(work, *args):
    """*work* in a thread; a card it raises is still pushed from the hub's own loop."""
    from ..autonomy.worker import decision_push_loop

    loop = asyncio.get_running_loop()

    def call():
        with decision_push_loop(loop):
            return work(*args)

    return await asyncio.to_thread(call)


def wire_storyboard_render(orch, executor) -> None:
    """Run accepted render cards, and look at a storyboard again when one of its clips was made."""
    from ..media_gen import refuse_without_a_maker
    from .video_generation import matches as is_clip

    previous = executor.resolve("plugin.egress")

    async def clip(task):
        result = await previous(task)
        if is_clip(task):
            try:
                await off_the_loop(RenderJobs.of(orch).clip_made, task, result)
            except Exception as exc:  # noqa: BLE001 — the paid clip is kept whatever becomes of the storyboard
                logger.warning("storyboard: could not go on after a clip (type=%s)", type(exc).__name__)
        return result

    async def render(task):
        return await (RenderJobs.of(orch).run(task) if matches(task) else refuse_without_a_maker(task))

    if callable(previous):
        executor.register("plugin.egress", clip)
    executor.register("media.video", render)


__all__ = ["BACKEND", "MAX_SECONDS", "SIZES", "TRANSITIONS", "RenderJobs", "card_lines", "matches", "off_the_loop", "wire_storyboard_render"]
