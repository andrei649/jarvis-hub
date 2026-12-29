"""Creative / Publishing pack (P4, Track P) — governed asset-pipeline planner.

`POST /api/creative/plan` takes a brief (goal / format / platforms / inputs) and returns an
ordered pipeline plan (script → image prompts → render → assemble → export) plus per-platform
export-pack *specs* (YouTube / Instagram / README) — each carrying provenance and
`generated: false`. A brief that lists its `scenes` also gets a `storyboard` back: the scenes on
one timeline and their captions per language. `POST /api/creative/export-packs` returns just the export specs, or, when
it names an approved `cut` from the media catalog, renders those packs from it as local files
(`creative/export_render.py`) and says `generated: true` for each file that was measured.

`POST /api/creative/render` turns such scenes into one video (`creative/render_job.py`): each names a
picture or clip of the media catalog, or the words for a new clip. The render waits for a yes, and so
does each clip that a service has to make. The video keeps the plan it came from, and
`GET /api/creative/render/{id}` says whether the storyboard and its files still match it.

Honest + offline: the plan never generates media, and nothing here publishes. Generating a clip
(image/video models) is owner-gated; releasing a finished campaign is an irreversible
side-effect the Action Kernel QUEUEs for approval, so nothing goes out on your behalf. There is
no uploader: the owner publishes the finished file by hand, on the platform itself.
"""

import asyncio
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from agents.core.app_state import get_orch
from agents.core.routers._deps import user_guard
from agents.core.web_helpers import nocache_json

logger = logging.getLogger("jarvis.routers.creative")
router = APIRouter(tags=["creative"])


class SceneBody(BaseModel):
    """One scene of the storyboard. An unknown `transition` becomes a cut and is named in the plan."""

    id: str = Field("", max_length=80)
    seconds: float = Field(..., gt=0.0, le=3600.0)
    caption: str = Field("", max_length=500)
    transition: str = Field("", max_length=40)


class BriefBody(BaseModel):
    goal: str = Field("", max_length=500)
    format: str = Field("short-video", max_length=40)
    platforms: list[str] = Field(default_factory=list, max_length=20)   # youtube | instagram | readme
    inputs: list[str] = Field(default_factory=list, max_length=200)
    scenes: list[SceneBody] = Field(default_factory=list, max_length=200)
    #: The language the captions are written in, and those a translation is still needed for.
    base_lang: str = Field("en", max_length=12)
    target_langs: list[Annotated[str, Field(max_length=12)]] = Field(default_factory=list, max_length=20)


class RenderSceneBody(SceneBody):
    """A scene with what it shows: something of the media catalog, or the words for a new clip."""

    #: Catalog id (``md-…``) of a picture or a clip, or the id of a picture on the Images page.
    source: str = Field("", max_length=64)
    #: A clip is made from these words, each on a paid card of its own.
    prompt: str = Field("", max_length=2000)
    #: With `prompt`: the picture to animate, or the pictures to follow.
    image: str = Field("", max_length=64)
    references: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=7)
    model: str = Field("", max_length=128)


class RenderBody(BaseModel):
    title: str = Field("", max_length=120)
    aspect: Literal["16:9", "9:16", "1:1"] = "16:9"
    #: What `POST /api/creative/plan` was asked with, when the scenes come from that plan. Without it
    #: the video names the plan of the scenes as they are sent.
    brief: BriefBody | None = None
    scenes: list[RenderSceneBody] = Field(..., min_length=1, max_length=32)
    base_lang: str = Field("en", max_length=12)
    target_langs: list[Annotated[str, Field(max_length=12)]] = Field(default_factory=list, max_length=20)


class ExportBody(BaseModel):
    title: str = Field("asset", max_length=200)
    targets: list[str] = Field(default_factory=list, max_length=20)
    #: Catalog id (``md-…``) of an approved video. Empty: specs only, nothing is rendered.
    cut: str = Field("", max_length=64)


class PublishBody(BaseModel):
    """T-0.50 — one finished asset's publish-readiness request.

    Deliberately carries no credentials and no destination account: this surface
    computes *readiness*, it never uploads. The owner publishes by hand, on the
    platform itself.
    """

    platform: str = Field(..., max_length=40)          # youtube | instagram | readme
    meta: dict | None = None
    asset: dict | None = None
    confirmations: dict | None = None


@router.post("/api/creative/plan", dependencies=[Depends(user_guard)])
async def creative_plan(body: BriefBody):
    """Plan the creative pipeline from a brief — stages, export-pack specs, and the storyboard
    of the scenes it lists, with provenance."""
    from agents.core.creative import plan_pipeline
    return nocache_json(plan_pipeline(body.model_dump()))


@router.post("/api/creative/export-packs", dependencies=[Depends(user_guard)])
async def creative_export_packs(body: ExportBody):
    """Per-platform export packs: the specs, or with an approved `cut` the rendered, measured files."""
    from agents.core.creative import build_export_packs

    cut = body.cut.strip()
    if not cut:
        return nocache_json({"packs": build_export_packs(body.title, body.targets)})

    from agents.core.creative.export_render import ExportRefused, render_export_packs
    from agents.core.kernel.binding import make_action_kernel
    from agents.core.session_access import kept_apart

    orch = get_orch()
    try:
        # H435: a generated video is the owner's; a guest is not told whether it exists.
        if kept_apart():
            raise ExportRefused("cut_not_found", "There is no such cut in the media catalog.", 404)
        return nocache_json(await asyncio.to_thread(
            render_export_packs, cut, body.title, body.targets,
            queue=getattr(orch, "autonomy_queue", None),
            kernel=make_action_kernel(orch) if orch is not None else None,
        ))
    except ExportRefused as exc:
        return nocache_json({"error": exc.message, "reason": exc.code}, status_code=exc.status)


# ── H516: a storyboard becomes one video ─────────────────────────────────────

async def _render_answer(work, asked: bool = False):
    """What *work* answers, off the event loop, or its refusal in its own words."""
    from agents.core.creative.export_render import ExportRefused
    from agents.core.creative.render_job import RenderJobs, off_the_loop
    from agents.core.session_access import kept_apart
    from agents.core.vault import VaultError

    try:
        # H435: what the hub made is the owner's; a guest is not told whether it exists.
        if kept_apart():
            raise ExportRefused("render_not_found", "There is no such render.", 404)
        return nocache_json(await off_the_loop(lambda: work(RenderJobs.of(get_orch()))), status_code=202 if asked else 200)
    except ExportRefused as exc:
        return nocache_json({"error": exc.message, "reason": exc.code}, status_code=exc.status)
    except (OSError, ValueError, VaultError) as exc:      # a lock that stays taken is a VaultError
        logger.warning("storyboard: the record or the queue failed (type=%s)", type(exc).__name__)
        return nocache_json({"error": "The renders cannot be read or written now. The hub's log has the cause.",
                             "reason": "store_unavailable"}, status_code=503)


@router.post("/api/creative/render", dependencies=[Depends(user_guard)], responses={
    202: {"description": "Checked; its clips, or the render itself, wait for the owner's yes"},
})
async def creative_render(body: RenderBody):
    """Check a storyboard and ask for the clips it still needs, or for its render."""
    return await _render_answer(lambda jobs: jobs.start(body.model_dump()), asked=True)


@router.get("/api/creative/render", dependencies=[Depends(user_guard)])
async def creative_renders():
    """The newest storyboard renders with their state."""
    return await _render_answer(lambda jobs: {"renders": jobs.recent()})


@router.get("/api/creative/render/{render_id}", dependencies=[Depends(user_guard)])
async def creative_render_state(render_id: str):
    """One storyboard render: its scenes, what each waits for, its cost, its video, and whether that
    still matches its plan and its files."""
    return await _render_answer(lambda jobs: jobs.one(render_id))


@router.post("/api/creative/render/{render_id}/continue", dependencies=[Depends(user_guard)], responses={
    202: {"description": "What was declined, failed or not asked for waits for the owner's yes again"},
})
async def creative_render_continue(render_id: str):
    """Ask again for the clips and the render that were declined, failed or never asked for."""
    return await _render_answer(lambda jobs: jobs.go_on(render_id), asked=True)


# ── T-0.50 publish readiness (never publishes) ───────────────────────────────
# `creative/publishing.py` had no route and no HUD: the whole publish-readiness
# story was invisible to the product. These two endpoints expose it, and stop
# exactly where the governance line is — `release_payload` is what the Action
# Kernel may be *asked* to approve, never an upload. There is no platform
# uploader: the owner publishes the file by hand.

def _publish_platform_or_error(platform: str):
    from agents.core.creative.publishing import PLATFORM_RULES

    target = str(platform or "").strip().lower()
    if target not in PLATFORM_RULES:
        return None, nocache_json(
            {"error": f"unknown platform '{platform}'", "platform": platform,
             "supported": sorted(PLATFORM_RULES)},
            status_code=400,
        )
    return target, None


@router.post("/api/creative/publish/checklist", dependencies=[Depends(user_guard)])
async def creative_publish_checklist(body: PublishBody):
    """Pre-publish checks for one asset: automatic validation + the manual
    confirmations (disclosure / rights / preview) an owner must tick.

    Read-only and pure. Manual checks default to *unconfirmed* — nothing is
    assumed on the owner's behalf."""
    from agents.core.creative.publishing import (
        prepublish_checklist,
        validate_asset,
        validate_metadata,
    )

    target, err = _publish_platform_or_error(body.platform)
    if err is not None:
        return err
    return nocache_json({
        "platform": target,
        "checklist": prepublish_checklist(
            target, body.meta, asset=body.asset, confirmations=body.confirmations
        ),
        "violations": validate_metadata(target, body.meta) + validate_asset(target, body.asset),
    })


@router.post("/api/creative/publish/package", dependencies=[Depends(user_guard)])
async def creative_publish_package(body: PublishBody):
    """Package a finished asset for review. **Never uploads.**

    `ready_for_approval` means the package may be submitted to the Action
    Kernel; it never means published, and `release_payload` stays `None` until
    the asset, its metadata and every manual confirmation pass."""
    from agents.core.creative.publishing import build_publish_package

    target, err = _publish_platform_or_error(body.platform)
    if err is not None:
        return err
    return nocache_json(build_publish_package(
        target, body.meta, asset=body.asset, confirmations=body.confirmations
    ))


class SubtitleCueBody(BaseModel):
    start: float = Field(0.0, ge=0.0, le=86400.0)
    end: float = Field(0.0, ge=0.0, le=86400.0)
    text: str = Field("", max_length=500)


class SubtitleExportBody(BaseModel):
    format: Literal["srt", "vtt"] = "srt"
    lang: str = Field("en", min_length=1, max_length=12)
    cues: list[SubtitleCueBody] = Field(default_factory=list, max_length=2000)


@router.post("/api/creative/subtitles", dependencies=[Depends(user_guard)])
async def creative_export_subtitles(body: SubtitleExportBody):
    """Export deterministic SubRip (.srt) or WebVTT (.vtt) subtitle text from timed cues."""
    from agents.core.creative.video_renderer import export_localization_subtitles

    return nocache_json(
        export_localization_subtitles(
            [cue.model_dump() for cue in body.cues],
            fmt=body.format,
            base_lang=body.lang,
        )
    )
