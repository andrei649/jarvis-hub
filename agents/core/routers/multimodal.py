"""Multimodal endpoints — vlm / desktop / media (CLN-3, behavior-frozen).

Extracted from the `agents/web.py` god-object. Covers the user-guarded surface:
- `GET  /api/vlm/status`     — whether a local VLM endpoint is configured
- `POST /api/vlm/describe`   — send image(s)+prompt to the local VLM
- `POST /api/screen/reflex`  — screenshot bytes → strict-LOCAL VLM → answer/grounding
- `POST /api/desktop/preview`— dry-run a desktop step plan
- `GET /api/desktop/session` + `POST .../takeover` + `.../handback` — who has the desktop
- `GET  /api/media`          — supported media kinds + wired backends
- `POST /api/media/generate` — governed media generation

and the owner's view of one picture's task (admin-guarded): its state, `…/cancel`, `…/again` and
`…/provenance`.

No module-global singleton is owned by these routes. The live orchestrator is
read at REQUEST time via `get_orch()` (the `/api/media/generate` handler needs
`orch.autonomy_queue`), so the test suite's `monkeypatch.setattr(web, "orch", ...)`
rebinds are still observed. Guards resolve lazily via `_deps` — no static import
edge back into `agents.web`.
"""


import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, SkipValidation

from agents.core import image_control
from agents.core.app_state import get_orch
from agents.core.desktop_drivers import driver_for_host
from agents.core.env_config import env_flag
from agents.core.image_generation_view import ImageTaskView
from agents.core.image_origin import ImageProvenance
from agents.core.image_source import SMALLER_NOTICE, admit
from agents.core.media_backends.comfyui import ImageEditRegion
from agents.core.routers._deps import admin_guard, user_guard
from agents.core.web_helpers import error_json, nocache_json, shown_json

router = APIRouter(tags=["multimodal"])


class VLMDescribeBody(BaseModel):
    prompt: str = Field(..., max_length=4000)
    images: list[str] = Field(default_factory=list, max_length=8)
    model: str = Field("", max_length=80)


@router.get("/api/vlm/status", dependencies=[Depends(user_guard)])
async def vlm_status():
    """Pure resolved configuration and public policy; never a reachability probe."""
    from agents.core.llm import vision_policy
    from agents.core.llm.vlm import VLMNotConfigured, resolve_vlm_config

    try:
        config = resolve_vlm_config()
    except VLMNotConfigured as exc:
        return nocache_json({"configured": False, "backend": "off", "reason": exc.reason,
                             "default_model": None, "reachable": None})
    except Exception:
        return nocache_json({"configured": False, "backend": "off", "reason": "vision_policy_unavailable",
                             "default_model": None, "reachable": None})
    try:
        identity = vision_policy.describe(config)
        origin = vision_policy.public_origin(config.base_url)
    except Exception:
        return nocache_json({"configured": False, "backend": "off", "reason": "vision_policy_unavailable",
                             "default_model": None, "reachable": None})
    return nocache_json({"configured": True, "backend": config.backend, "base_url": origin,
                         "default_model": config.model, "local": config.is_local, "reachable": None,
                         **identity.public()})


async def _run_interactive_local_vision(config, invoke, *, resolve_config):
    """One owned native client, with frozen policy spanning generation and cleanup."""
    from agents.core.commands import Principal
    from agents.core.llm import selection_guards as sg
    from agents.core.llm import vision_policy
    from agents.core.llm.vlm import VLMBackend

    frozen = vision_policy.interactive_local_identity(config)
    findings = sg.evaluate([sg.Choice("vision.model", frozen.provider, config.model)])
    if findings:
        raise sg.SelectionRefused(findings, sorted({finding.needs for finding in findings}))
    backend = VLMBackend(base_url=config.base_url, api_key=config.api_key, composer_auth=True)
    closed = False
    try:
        with vision_policy.interactive_local_request_scope(
                config, backend, resolve_config=resolve_config, frozen=frozen,
                principal=Principal(channel="web", admin=False)):
            try:
                result = await invoke(backend)
            finally:
                closed = True
                await backend.aclose()
        return result, frozen.public()
    finally:
        if not closed:
            await backend.aclose()


def _interactive_vision_failure(exc, *, screen=False):
    from agents.core.image_source import ImageRefused
    from agents.core.llm.data_handling import DataHandlingRefused
    from agents.core.llm.selection_guards import SelectionRefused
    from agents.core.llm.vision_policy import VisionPolicyUnavailable

    flags = {"ok": False, **({"generated": False} if screen else {})}
    if isinstance(exc, ImageRefused):
        return JSONResponse({**flags, "error": str(exc), "reason": exc.code}, status_code=422)
    if isinstance(exc, SelectionRefused):
        return JSONResponse({**exc.payload(), **flags}, status_code=409)
    if isinstance(exc, VisionPolicyUnavailable):
        return JSONResponse({**flags, "error": "VLM policy unavailable", "reason": "vision_policy_unavailable"}, status_code=503)
    if isinstance(exc, DataHandlingRefused):
        return JSONResponse({**flags, "error": "VLM configuration changed", "reason": "vision_destination_changed"}, status_code=409)
    return JSONResponse({**flags, "error": "VLM inference failed", "reason": "vision_inference_failed"}, status_code=502)


@router.post("/api/vlm/describe", dependencies=[Depends(user_guard)])
async def vlm_describe(body: VLMDescribeBody):
    """One explicit local image request; failure never becomes a model answer."""
    from dataclasses import replace

    from agents.core.llm.vlm import VLMNotConfigured, resolve_vlm_config

    try:
        config = resolve_vlm_config()
    except VLMNotConfigured as exc:
        return JSONResponse({"ok": False, "error": "VLM not configured", "reason": exc.reason}, status_code=503)
    except Exception:
        return JSONResponse({"ok": False, "error": "VLM policy unavailable", "reason": "vision_policy_unavailable"}, status_code=503)
    if not config.is_local:
        return JSONResponse({"ok": False, "error": "VLM must be local", "reason": "non_loopback_vlm"}, status_code=503)
    effective = replace(config, model=body.model) if body.model else config

    def live_config():
        current = resolve_vlm_config()
        return replace(current, model=body.model) if body.model else current

    async def generate(backend):
        # H520: data: and http(s) images only, never file paths. The backend reads each one (an
        # address through Nerva's own checked client) before the model server is asked.
        text = await backend.generate_vision_checked(effective.model, body.prompt, images=body.images)
        if not isinstance(text, str) or not text.strip() or text.strip() == "[VLM error]":
            raise ValueError('VLM produced no answer')
        return text, getattr(backend, "sent_smaller", False)

    try:
        (out, smaller), policy = await _run_interactive_local_vision(effective, generate,
                                                                     resolve_config=live_config)
    except Exception as exc:
        return _interactive_vision_failure(exc)
    return nocache_json({"ok": True, "model": effective.model, "response": out, **policy,
                         **({"size_notice": SMALLER_NOTICE} if smaller else {})})


class ScreenReflexBody(BaseModel):
    """Bytes-only contract: base64 image data, never a filesystem path."""

    image_base64: str = Field(..., min_length=1)
    question: str = Field("", max_length=4000)
    mode: str = Field("answer", max_length=16)  # "answer" | "ground"


@router.post("/api/screen/reflex", dependencies=[Depends(user_guard)])
async def screen_reflex(body: ScreenReflexBody):
    """0.65 — one screenshot → local VLM → answer (or UI grounding).

    `agents/core/screen_reflex.py` is the orchestration core; this is its only
    production caller. The image is held in memory for the duration of the
    request and handed to nothing but the resolved VLM.

    NON-NEGOTIABLE: a non-loopback VLM is refused (503) BEFORE any generation is
    attempted. A screen capture can hold anything on the owner's display, so the
    bytes must never reach a remote host — the `is_local` check is a gate here,
    not a label. The owner-gated halves of the reflex (the OS-level screen grab
    and the 0.64 global hotkey that fires it) stay on the host; this route takes
    the bytes the console can legitimately produce.
    """
    import base64

    from agents.core.llm.vlm import VLMNotConfigured, resolve_vlm_config
    from agents.core.screen_reflex import ScreenReflex

    try:
        image = base64.b64decode(body.image_base64, validate=True)
    except Exception as exc:  # CWE-209: log the detail, return a static message
        return error_json(exc, 400, "image_base64 is not valid base64")
    try:
        config = resolve_vlm_config()
    except VLMNotConfigured as exc:
        return JSONResponse(
            {
                "ok": False,
                "generated": False,
                "reason": f"VLM not configured ({exc.reason})",
            },
            status_code=503,
        )
    except Exception:
        return JSONResponse({"ok": False, "generated": False, "reason": "vision_policy_unavailable"}, status_code=503)
    if not config.is_local:
        return JSONResponse(
            {
                "ok": False,
                "generated": False,
                "reason": (
                    "screen reflex refuses a non-loopback VLM "
                    "(screen bytes must never leave the host)"
                ),
            },
            status_code=503,
        )
    async def observe(backend):
        reflex = ScreenReflex.from_backend(backend, model=config.model)
        # H520: a picture that cannot be read is refused by its own reason, not as a failed model.
        shown = (await admit(image)).data if 0 < len(image) <= reflex.max_image_bytes else image
        backend.may_send_smaller = body.mode != "ground"        # places are measured on the size first sent
        seen = await reflex.observe(shown, body.question, mode=body.mode)
        return {**seen, "size_notice": SMALLER_NOTICE} if getattr(backend, "sent_smaller", False) else seen

    try:
        result, policy = await _run_interactive_local_vision(config, observe, resolve_config=resolve_vlm_config)
    except Exception as exc:
        return _interactive_vision_failure(exc, screen=True)
    return nocache_json({**result, **policy})


class DesktopStepsBody(BaseModel):
    # Runtime shape/count checks belong to the bounded shared validator below.
    steps: SkipValidation[list[dict]] = Field(
        default_factory=list,
        json_schema_extra={"maxItems": 100},
    )


def desktop_host_enabled() -> bool:
    """Return true only for the explicit isolated-host double opt-in."""
    return env_flag("JARVIS_DESKTOP_HOST") and env_flag("JARVIS_DESKTOP_ISOLATED")


def desktop_launch_refusal(steps) -> dict | None:
    """Why a step that not every system has could not be done here, before anyone approves it.

    ``{"reason", "detail"}`` from the driver this host would run (it has no such action, or
    on Windows no program is set for the app), or None. The approved run asks again, with
    the setting as it is then.
    """
    from agents.core.desktop_drivers.contract import SUPPORTED_ACTIONS, SYSTEM_ACTIONS
    from agents.core.desktop_drivers.linux import X11_ONLY

    apps = [step["args"]["app"] for step in steps if step["action"] == "launch"]
    differ = [step["action"] for step in steps if step["action"] in X11_ONLY | SYSTEM_ACTIONS | {"launch"}]
    if not differ or not desktop_host_enabled():
        return None
    choice = driver_for_host()
    driver = choice.driver
    performs = getattr(driver, "supported_actions", None)
    if driver is None and choice.platform != "windows":
        # A Mac without its permission yet, for example: the driver it gets then has no more than these.
        performs = SUPPORTED_ACTIONS
    missing = next((action for action in differ if performs is not None and action not in performs), None)
    if missing is not None:
        return {"reason": "unsupported_action", "detail": f"Nerva cannot do `{missing}` on this computer's system."}
    refusal = getattr(driver, "launch_refusal", None)
    if not callable(refusal):
        return None
    return next((refused for refused in map(refusal, apps) if refused is not None), None)


def build_desktop_runtime(orch, *, authorizer=None, context=None):
    """Bind the driver THIS host can actually run to the live Action Kernel.

    The driver comes from ``desktop_drivers.driver_for_host``, which reads the
    same host probe the Host Readiness panel does — so the operator can never be
    driving a platform the panel says is unavailable, in either direction. On a
    host with no usable driver it binds an ``UnavailableDriver`` that refuses each
    step with the probe's own reason and hint.

    ``context`` (H287) is a ``PerformContext`` naming who the steps are for — the
    agent that asked and the origin of the turn it asked in; each step's kernel
    decision is then made for that requester. None keeps the default identity.
    """
    from agents.core.desktop_drivers import UnavailableDriver
    from agents.core.desktop_operator import DesktopActionExecutor, GovernedDesktop
    from agents.core.kernel.binding import make_action_kernel

    choice = driver_for_host()
    # A host with no usable driver gets one that refuses every step by name —
    # NOT a null driver that answers "deferred" and reads like pending work, and
    # not an early return, because the posture flags are checked by the executor
    # and the owner should read "the feature is off" before "your machine cannot
    # do it": turning it on is their first step either way.
    driver = choice.driver if choice.ok and choice.driver is not None else UnavailableDriver(
        choice.reason, hint=choice.hint, platform=choice.platform
    )
    executor = DesktopActionExecutor(
        driver,
        authorizer=authorizer if authorizer is not None else make_action_kernel(orch),
        context=context,
    )
    return GovernedDesktop(driver=driver, action_executor=executor)


async def execute_desktop_steps(orch, steps, *, approver=None, authorizer=None, context=None):
    """Run a validated plan against a fresh live runtime and always release it.

    One plan at a time, whoever asks: it holds the desktop (``desktop_session``) until its
    last call into the system has ended, and it stops where the owner takes the desktop."""
    from agents.core.desktop_operator import (
        DesktopProposalError,
        GovernedDesktop,
        proposal_refusal,
        validate_desktop_run_args,
    )
    from agents.core.desktop_session import desktop_session

    try:
        proposal = validate_desktop_run_args({"steps": steps})
    except DesktopProposalError as exc:
        return proposal_refusal(exc)
    lease = await desktop_session().begin(len(proposal["steps"]))
    if isinstance(lease, str):
        return GovernedDesktop.stopped_before(proposal["steps"], lease)
    # H287 — only a caller that knows who asked names the requester (the approved
    # rail); the read-only route below names none, and its call is unchanged.
    requester = {} if context is None else {"context": context}
    try:
        runtime = build_desktop_runtime(orch, authorizer=authorizer, **requester)
    except BaseException:
        lease.end()
        raise
    runtime.lease = lease
    # The runtime was made for this one plan, so its driver answers to this lease alone.
    calls = getattr(getattr(runtime, "driver", None), "host_calls", None)
    if calls is not None:
        calls.stop_requested = lease.taken_over
    try:
        return await runtime.run_live(proposal["steps"], approver=approver)
    finally:
        try:
            await runtime.close()
        finally:
            # A cancelled step can still be going on in its thread: the desktop is free after it.
            if calls is not None:
                calls.when_idle(lease.end)
            else:
                lease.end()


@router.get("/api/desktop/session", dependencies=[Depends(admin_guard)])
async def desktop_session_state():
    """H612 — who has the desktop, and which step of a plan is going on. No typed text."""
    from agents.core.desktop_session import desktop_session

    return nocache_json(desktop_session().snapshot())


@router.post("/api/desktop/takeover", dependencies=[Depends(admin_guard)])
async def desktop_takeover():
    """H612 — the owner takes the desktop: the step in progress stops, the rest is not tried.

    ``released`` says whether the plan has let go of the pointer and the keys. Every new
    plan is refused with ``human_control`` until the desktop is handed back."""
    from agents.core.desktop_session import desktop_session

    session = desktop_session()
    await asyncio.to_thread(session.take_over)
    released = await session.step_ended()
    return nocache_json({"ok": True, "released": released, **session.snapshot()})


@router.post("/api/desktop/handback", dependencies=[Depends(admin_guard)])
async def desktop_handback():
    """H612 — new plans may be asked for again. A stopped plan is not resumed."""
    from agents.core.desktop_session import desktop_session

    return nocache_json({"ok": True, **await asyncio.to_thread(desktop_session().hand_back)})


class DesktopPlanBody(BaseModel):
    kind: str = Field(..., max_length=16)
    app: str = Field("", max_length=64)
    action: str = Field("", max_length=32)
    value: SkipValidation[object] = None


@router.get("/api/desktop/allowlist", dependencies=[Depends(user_guard)])
async def desktop_allowlist():
    """T-0.25 / DRA-43 — what the desktop pack will and won't plan.

    Pure and inspectable: the allowlist is a constant, so this needs no
    orchestrator and does no desktop I/O. User-guarded because it advertises
    which apps and OS controls this install is willing to drive.
    """
    from agents.core.desktop_control import allowlist

    return nocache_json(allowlist())


@router.post("/api/desktop/plan", dependencies=[Depends(user_guard)])
async def desktop_plan(body: DesktopPlanBody):
    """T-0.25 / DRA-43 — turn a high-level request into a governed desktop step.

    Plans, never actions — the pack's own contract. An off-allowlist request
    comes back `{"ok": false, "reason": ...}` with 200: a refusal is a real
    answer from this surface, not a transport error.

    A returned step can be sent to `/api/desktop/run` unchanged, where every step
    that changes something waits for approval, and one that this computer's system
    does not have is refused before a card.
    """
    from agents.core.desktop_control import plan

    return nocache_json(
        plan(body.kind, app=body.app, action=body.action, value=body.value)
    )


class OperatorPlanBody(BaseModel):
    goal: str = Field(..., max_length=4000)
    params: dict = Field(default_factory=dict, json_schema_extra={"maxProperties": 32})
    allow_visual_fallback: bool = False


@router.post("/api/operator/plan", dependencies=[Depends(user_guard)])
async def operator_plan(body: OperatorPlanBody):
    """H28.2 / DRA-22 / DRA-42 — pick API → CLI → structured UI for a goal.

    Selection only: the router returns an implementation id and never executes it,
    so the Action Kernel and approval boundaries of the chosen surface stay the
    only way anything runs. Read-only, but user-guarded because the `considered`
    list discloses which operator surfaces this install has enabled.
    """
    from agents.core.operator_router import plan_payload

    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    try:
        payload = plan_payload(
            body.goal,
            orch=orch,
            params=body.params,
            allow_visual_fallback=body.allow_visual_fallback,
        )
    except ValueError as exc:
        return nocache_json({"ok": False, "reason": str(exc)}, status_code=400)
    return nocache_json(payload)


@router.post("/api/desktop/preview", dependencies=[Depends(user_guard)])
async def desktop_preview(body: DesktopStepsBody):
    """H15.3 — dry-run a desktop step plan (which steps need approval)."""
    from agents.core.desktop_operator import (
        DesktopProposalError,
        GovernedDesktop,
        proposal_refusal,
        validate_desktop_run_args,
    )

    try:
        proposal = validate_desktop_run_args({"steps": body.steps})
    except DesktopProposalError as exc:
        return nocache_json(proposal_refusal(exc))
    return nocache_json(await GovernedDesktop().preview(proposal["steps"]))


@router.post("/api/desktop/run", dependencies=[Depends(user_guard)])
async def desktop_run(body: DesktopStepsBody):
    """H28.4 — run isolated host steps through the live Action Kernel binding."""
    from agents.core.desktop_operator import (
        DesktopProposalError,
        GovernedDesktop,
        proposal_refusal,
        validate_desktop_run_args,
    )

    try:
        proposal = validate_desktop_run_args({"steps": body.steps})
    except DesktopProposalError as exc:
        return nocache_json(proposal_refusal(exc))
    if not desktop_host_enabled():
        return nocache_json({"ok": False, "reason": "desktop_host_disabled"})
    orch = get_orch()
    if any(GovernedDesktop.is_mutating(step["action"]) for step in proposal["steps"]):
        server = getattr(orch, "tool_rpc", None)
        if server is None or not callable(getattr(server, "handle", None)):
            return nocache_json({"ok": False, "reason": "desktop_proposal_unavailable"})
        result = await server.handle(
            {"tool": "desktop_run", "args": proposal},
            actor="jarvis",
        )
        return nocache_json(result)
    return nocache_json(await execute_desktop_steps(orch, proposal["steps"]))


class ImageStyleReference(BaseModel):
    model_config = {"extra": "forbid"}
    url: str = Field(..., min_length=1, max_length=2048)
    strength: float = Field(..., strict=True, ge=-2, le=2, allow_inf_nan=False)


class MediaGenBody(BaseModel):
    model_config = {"extra": "forbid"}
    kind: str = Field(..., max_length=20)
    prompt: str = Field(..., max_length=4000)
    cloud: bool = False
    size: Literal["1024x1024", "1536x1024", "1024x1536"] | None = None
    quality: Literal["auto", "low", "medium", "high"] | None = None
    aspect_ratio_exact: str | None = Field(None, max_length=16)
    resolution: Literal["512", "1K", "2K", "1k", "2k"] | None = None
    background: Literal["auto", "opaque", "transparent"] | None = None
    output_compression: int | None = Field(None, strict=True, ge=0, le=100)
    n: int | None = Field(None, strict=True, ge=1, le=1)
    aspect_ratio: Literal["square", "landscape", "portrait"] | None = None
    creativity: Literal["raw", "low", "medium", "high"] | None = None
    resume_task_id: int | None = Field(None, strict=True, ge=1, lt=2**63)
    enhance_task_id: int | None = Field(None, strict=True, ge=1, lt=2**63)
    refresh_catalog: bool | None = Field(None, strict=True)
    image_style_references: list[str | ImageStyleReference] | None = Field(None, min_length=1, max_length=10)
    seed: int | None = Field(None, strict=True, ge=0, le=2**63 - 1)
    width: int | None = Field(None, strict=True, ge=64, le=1024, multiple_of=64)
    height: int | None = Field(None, strict=True, ge=64, le=1024, multiple_of=64)
    steps: int | None = Field(None, strict=True, ge=1, le=40)
    # An edit of an artifact this hub already generated, addressed by its opaque id.
    # No path and no URL is accepted here, so nothing a model writes can point the
    # generator at a file the owner did not produce through this same route.
    reference: str | None = Field(None, pattern=r"^[a-f0-9]{32}$")
    strength: int | None = Field(None, strict=True, ge=1, le=100)
    region: ImageEditRegion | None = None
    references: list[str] | None = Field(None, min_length=1, max_length=16)
    upscale: int | None = Field(None, strict=True, ge=2, le=2)
    backend: str | None = Field(None, pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    model: str | None = Field(None, max_length=256)
    # Video only, in seconds. The provider is the one the owner chose, never named here.
    duration: int | None = Field(None, strict=True, ge=1, le=30)


@router.get("/api/media", dependencies=[Depends(user_guard)])
async def media_status():
    """Configured kinds, with explicit unprobed reachability for the local backend."""
    from agents.core.image_generation_runtime import configuration_status
    status = configuration_status()
    runtime = getattr(get_orch(), "cloud_images", None)
    cloud = runtime.status() if runtime is not None else {"configured": False}
    videos = getattr(get_orch(), "cloud_videos", None)
    video = videos.status() if videos is not None else {"provider": None}
    return nocache_json({
        "cloud_image": cloud,
        "cloud_video": video,
        "kinds": {"image": status["configured"] or cloud["configured"] or
                  any(entry.get("enabled") and entry.get("configured")
                      for entry in cloud.get("providers", {}).values()),
                  "thumbnail": False,
                  "video": bool(video.get("provider")
                                and video.get("providers", {}).get(video["provider"], {}).get("configured"))},
        "local_image": status,
    })


@router.post("/api/media/generate", dependencies=[Depends(user_guard)], responses={
    202: {"description": "Image or video proposal queued for human approval"},
})
async def media_generate(body: MediaGenBody):
    """Propose a local image through ToolRPC or use the existing cloud approval queue.

    0.62: paused when the active system profile turns heavy features off (e.g. the
    *gaming* profile frees the GPU). Default ``balanced`` leaves them on → unchanged."""
    from agents.core.system_profiles import active_name, heavy_features_enabled
    if body.region is not None and (body.cloud or body.kind != "image" or not body.reference
                                    or body.references is not None or body.upscale is not None):
        return nocache_json({"ok": False, "reason": "region requires one local reference at original size"}, status_code=422)
    if ((body.resume_task_id is not None or body.enhance_task_id is not None or body.refresh_catalog is not None)
            and (not body.cloud or body.kind != 'image')):
        return nocache_json({'ok': False, 'reason': 'cloud image operation required'}, status_code=422)
    if body.duration is not None and body.kind != "video":
        return nocache_json({"ok": False, "reason": "duration requires a video"}, status_code=422)
    if not heavy_features_enabled():
        return nocache_json(
            {"ok": False, "paused": True, "profile": active_name(),
             "error": f"media generation paused by the '{active_name()}' system profile "
                      "(heavy_features off — set JARVIS_SYSTEM_PROFILE=balanced to re-enable)"},
            status_code=200,
        )
    if body.cloud and body.kind == "image":
        from agents.core.action_origin import current_action_origin
        from agents.core.autonomy.queue import KernelRefused, intake_refusal
        from agents.core.llm.provider_routing import ProviderRoutingInvalid
        runtime = getattr(get_orch(), 'cloud_images', None)
        if runtime is None:
            return nocache_json({'ok': False, 'reason': 'cloud image runtime unavailable'}, status_code=503)
        options = {k: v for k, v in body.model_dump(exclude_none=True).items()
                   if k not in {'kind', 'cloud', 'prompt'}}
        if options.get('backend') == 'openai':
            options.pop('backend')
        try:
            if 'enhance_task_id' in options:
                if (body.prompt != '' or options.get('backend') != 'krea'
                        or set(options) != {'backend', 'enhance_task_id'}):
                    raise ValueError('invalid image enhancement')
                task_id = runtime.enhance(options['enhance_task_id'], current_action_origin())
            elif 'resume_task_id' in options:
                if (body.prompt != '' or options.get('backend') != 'krea'
                        or set(options) != {'backend', 'resume_task_id'}):
                    raise ValueError('invalid image continuation')
                task_id = runtime.resume(options['resume_task_id'], current_action_origin())
            elif 'refresh_catalog' in options:
                if (body.prompt != '' or options != {'backend': 'deepinfra', 'refresh_catalog': True}):
                    raise ValueError('invalid image catalog refresh')
                task_id = runtime.refresh_catalog('deepinfra', current_action_origin())
            else:
                task_id = runtime.submit(body.prompt, options, current_action_origin())
        except ProviderRoutingInvalid as exc:      # H583: names the setting, never its value
            return nocache_json({'ok': False, 'reason': exc.why}, status_code=422)
        except KernelRefused as exc:
            return nocache_json({'ok': False, **intake_refusal(exc)}, status_code=422)
        except Exception:
            return nocache_json({'ok': False, 'reason': 'cloud image proposal refused'}, status_code=422)
        return nocache_json({'ok': False, 'reason': 'approval_required', 'task_id': task_id}, status_code=202)
    if not body.cloud and any(getattr(body, field) is not None for field in (
        'size', 'quality', 'aspect_ratio_exact', 'resolution', 'background', 'output_compression',
        'n', 'aspect_ratio', 'creativity', 'image_style_references', 'resume_task_id', 'enhance_task_id', 'refresh_catalog',
    )):
        return nocache_json({'ok': False, 'reason': 'cloud options require cloud image generation'}, status_code=422)
    if not body.cloud and body.kind == "image":
        if body.references is not None and len(body.references) > 4:
            return nocache_json({'ok': False, 'reason': 'too many local image references'}, status_code=422)
        from agents.core.routers._component import require_component
        _, server, error = require_component("tool_rpc", "tool runtime unavailable")
        if error is not None:
            return error
        args = {"prompt": body.prompt}
        args.update({key: value for key in ("seed", "width", "height", "steps", "reference", "strength", "references", "upscale", "backend", "model")
                     if (value := getattr(body, key)) is not None})
        if body.region is not None:
            args["region"] = body.region.model_dump()
        result = await server.handle({"tool": "image_generate", "args": args}, actor="pepper")
        queued = result.get("reason") == "approval_required" and "task_id" in result
        return nocache_json(result, status_code=202 if queued else 422)
    orch = get_orch()
    from agents.core.creative.video_providers import chosen as chosen_video_provider

    if body.cloud and body.kind == "video" and chosen_video_provider() and getattr(orch, "cloud_videos", None) is not None:
        # The tool the model calls in a chat: one card with the provider, the seconds and the most it can cost.
        from agents.core.routers._component import require_component
        _, server, error = require_component("tool_rpc", "tool runtime unavailable")
        if error is not None:
            return error
        given = body.model_dump(exclude_none=True, exclude={"kind", "cloud"})
        if set(given) - {"prompt", "model", "duration"}:
            return nocache_json({"ok": False, "reason": "a video takes a prompt, a model and a duration here"}, status_code=422)
        result = await server.handle({"tool": "video_generate", "args": given}, actor="pepper")
        queued = result.get("reason") == "approval_required" and "task_id" in result
        return nocache_json(result, status_code=202 if queued else 422)
    from agents.core.media_catalog import default_catalog_if_enabled
    from agents.core.media_gen import MediaGenManager
    from agents.core.routers._component import task_intake
    # 0.46 (opt-in): catalog the generation when JARVIS_MEDIA_CATALOG is set; else
    # catalog=None → byte-identical (no prompt history written).
    m = MediaGenManager(enqueue=task_intake(orch),
                        catalog=default_catalog_if_enabled())
    result = await m.generate(body.kind, body.prompt, cloud=body.cloud)
    queued = result.get("reason") == "approval_required" and "task_id" in result
    return nocache_json(result, status_code=200 if result.get("ok") else 202 if queued else 422)


@router.get("/api/media/generated/{artifact_id}", dependencies=[Depends(user_guard)],
            response_class=Response, responses={
                200: {"content": {"image/png": {"schema": {"type": "string", "format": "binary"}}}},
                404: {"description": "Artifact not found or invalid"},
            })
async def media_generated_artifact(artifact_id: str):
    """Read a generated PNG by opaque id; never accept a host path or backend URL.

    Normal artifacts share the bounded edit reader. A completed Krea Enhance
    execution may admit a 4K download through its private, exact-pixel proof;
    that exception does not broaden generation or edit-reference limits.
    """
    from agents.core.media_backends.comfyui import ImageGenerationError

    try:
        data = image_control.picture(get_orch(), artifact_id)
    except ImageGenerationError:
        return nocache_json({"ok": False, "reason": "artifact_not_found"}, status_code=404)
    return Response(data, media_type="image/png", headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f'inline; filename="{artifact_id}.png"',
    })


@router.get("/api/media/catalog", dependencies=[Depends(user_guard)])
def media_catalog(
    q: Annotated[str | None, Query(max_length=256)] = None,
    kind: Annotated[str | None, Query(max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 200,
    cursor: Annotated[str | None, Query(max_length=1024)] = None,
):
    """Bounded retained-catalog scan. Empty matching pages may have continuation.

    stats describes this response; page.catalog_total counts retained authorized
    metadata, not all filtered matches or an exact ingestion snapshot.
    """
    from agents.core.media_library import gallery_page
    from agents.core.session_access import HOUSE_GUEST, kept_apart

    generated, attached = env_flag("JARVIS_MEDIA_CATALOG"), env_flag("JARVIS_BINARY_ARTIFACTS")
    # H435: a generated item carries the words it was asked for with and no author, so guests
    # see only the attachments guests uploaded.
    guest = kept_apart()
    try:
        result = gallery_page(generated=generated and not guest, attached=attached, q=q or '', kind=kind or '',
                              limit=limit, cursor=cursor, agent=HOUSE_GUEST if guest else None)
    except ValueError:
        return nocache_json({'error': 'Invalid gallery request; refresh the catalog.'}, status_code=400)
    return shown_json({"enabled": generated or attached, **result})


@router.get("/api/media/generation-tasks/{task_id}", dependencies=[Depends(admin_guard)],
            response_model=ImageTaskView)
async def media_generation_task(task_id: int = PathParam(..., ge=1, le=2**63 - 1)):
    """Owner-only image state/artifact metadata; excludes raw payload, results and paths."""
    found, error = _image_task(task_id)
    return error if error is not None else nocache_json(found.view().model_dump())


def _image_task(task_id):
    """``(task, None)``, or ``(None, the answer)`` when there is no such image task."""
    from agents.core.routers._component import require_component

    orch, _queue, error = require_component("autonomy_queue", "image task state not available")
    if error is not None:
        return None, error
    try:
        found = image_control.find(orch, task_id)
    except image_control.NotDone as exc:
        return None, nocache_json({"error": exc.words}, status_code=exc.status)
    if found is None:
        return None, nocache_json({"error": "image task not found"}, status_code=404)
    return found, None


def _not_done(exc):
    return shown_json({"ok": False, "reason": exc.reason, "error": exc.words}, status_code=exc.status)


@router.post("/api/media/generation-tasks/{task_id}/cancel", dependencies=[Depends(admin_guard)],
             response_model=ImageTaskView, responses={409: {"description": "Nothing left to stop"}})
async def media_generation_cancel(task_id: int = PathParam(..., ge=1, le=2**63 - 1)):
    """Stop one picture, waiting, approved or being made. The answer is its state afterwards."""
    found, error = _image_task(task_id)
    if error is not None:
        return error
    try:
        return nocache_json((await image_control.cancel(found, by="admin")).view().model_dump())
    except image_control.NotDone as exc:
        return _not_done(exc)


@router.post("/api/media/generation-tasks/{task_id}/again", dependencies=[Depends(admin_guard)], status_code=202,
             responses={202: {"description": "A new proposal waits for approval"}, 409: {"description": "Not over, or already made"}})
async def media_generation_again(task_id: int = PathParam(..., ge=1, le=2**63 - 1)):
    """Ask once more, with the same words and settings, for a picture that did not come. It is a new
    request with an approval of its own; nothing is sent by this."""
    found, error = _image_task(task_id)
    if error is not None:
        return error
    try:
        proposed = await image_control.propose_again(found)
    except image_control.NotDone as exc:
        return _not_done(exc)
    return nocache_json({"ok": False, "reason": "approval_required", "task_id": proposed}, status_code=202)


@router.get("/api/media/generation-tasks/{task_id}/provenance", dependencies=[Depends(admin_guard)],
            response_model=ImageProvenance)
async def media_generation_provenance(task_id: int = PathParam(..., ge=1, le=2**63 - 1)):
    """Who asked for this picture, with which words, settings, service and sources, and who approved."""
    found, error = _image_task(task_id)
    return error if error is not None else _provenance(found=found)


@router.get("/api/media/generated/{artifact_id}/provenance", dependencies=[Depends(admin_guard)],
            response_model=ImageProvenance)
async def media_generated_provenance(artifact_id: str):
    """The same for a picture by its id. A picture without a record says so; nothing is guessed."""
    from agents.core.routers._component import require_component

    _orch, _queue, error = require_component("autonomy_queue", "image task state not available")
    return error if error is not None else _provenance(artifact_id=artifact_id)


def _provenance(**which):
    from agents.core.media_backends.comfyui import ImageGenerationError

    try:
        return shown_json(image_control.provenance(get_orch(), **which).model_dump())
    except ImageGenerationError:
        return nocache_json({"ok": False, "reason": "artifact_not_found"}, status_code=404)
