"""Minimal owner-visible state, never a serialization of a raw autonomy row."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from agents.core import image_cancel
from agents.core.llm.gpu_handoff import NOT_STARTED, words
from agents.core.media_backends import (
    codex_image,
    deepinfra_image,
    krea_image,
    openrouter_image,
    xai_image,
)
from agents.core.media_backends.comfyui import (
    _HISTORY_ERROR_MARKER,
    _HISTORY_ERROR_REASON,
    _PROMPT_REFUSED_MARKER,
    _PROMPT_REFUSED_REASON,
)
from agents.core.media_backends.local_openai_image import (
    _RESPONSE_FAILURE_MARKER,
    _RESPONSE_FAILURE_REASONS,
)
from agents.core.media_backends.openai_image import ENDPOINT

_CLOUD_PROVIDER_FAILURES = frozenset({
    "cloud_image_provider_error",
    "cloud_image_response_too_large",
    "cloud_image_invalid_response",
    "cloud_image_provider_unreachable",
})
#: Where the request of each plugin goes. A result under another address is not that provider's.
_CLOUD_ADDRESSES = {
    "cloud-image": (ENDPOINT, "https://api.openai.com/v1/images/edits"),
    "cloud-image-fal": "https://fal.run/",
    "cloud-image-codex": codex_image.BASE_URL + "/",
    "cloud-image-openrouter": openrouter_image.BASE_URL + "/",
    "cloud-image-krea": krea_image.BASE_URL + "/",
    "cloud-image-xai": xai_image.BASE_URL + "/",
    "cloud-image-deepinfra": deepinfra_image.BASE_URL + "/",
}
_SAID = {
    "cloud_image_provider_unreachable": "The provider could not be reached, so nothing was sent and nothing is charged.",
    _PROMPT_REFUSED_REASON: "ComfyUI refused the job, so nothing was made. Check that the model file it should use is there.",
    "expired": "Nobody answered this request in time. Nothing was sent.",
}


class ImageArtifactView(BaseModel):
    id: str
    bytes: int
    width: int
    height: int


class ImageTaskView(BaseModel):
    task_id: int
    state: Literal["awaiting_approval", "queued", "generating", "ready", "failed", "rejected", "deferred", "refused", "uncertain",
                   "cancelling", "cancelled"]
    artifact: ImageArtifactView | None = None
    resume_available: bool = False
    enhance_available: bool = False
    # What became of the chat model, and why a picture was not started, in words (H515).
    note: str | None = Field(default=None, exclude_if=lambda value: value is None)


def _cloud_provider_response_failed(task) -> bool:
    """Recognize only the fixed cloud provider-response failure envelope."""
    payload = task.payload
    execution = task.result
    return (
        task.kind == "plugin.egress"
        and type(payload) is dict
        and _at_its_provider(payload.get("plugin"), payload.get("url"))
        and type(execution) is dict
        and execution.get("status") == "failed"
        and type(execution.get("reason")) is str
        and (payload.get("method") == "POST" and set(execution) == {"status", "reason"}
             and execution["reason"] in _CLOUD_PROVIDER_FAILURES
             # Krea says itself that a job it had taken failed, also when it is asked again later.
             or payload["plugin"] == "cloud-image-krea" and execution["reason"] == "krea_job_failed")
    )


def _at_its_provider(plugin, url) -> bool:
    known = _CLOUD_ADDRESSES.get(plugin) if type(plugin) is str else None
    return type(url) is str and (url in known if type(known) is tuple else known is not None and url.startswith(known))


def _fetches_saved_job(task) -> bool:
    """Whether *task* only looks again at a Krea job that another request started and paid for."""
    image = task.payload.get("image") if isinstance(task.payload, dict) else None
    return task.kind == "plugin.egress" and isinstance(image, dict) and "resume" in image


def cancelled_words(task, where: str, *, sent: bool, stopped: bool | None = None) -> str:
    """What became of a picture that the owner stopped, as far as it is known."""
    if _fetches_saved_job(task):
        return "Cancelled. The saved job at the provider is as it was: its own request can still be continued."
    if not sent:
        return "Cancelled before it was sent. Nothing was made" + (" or charged." if where == "cloud" else ".")
    if where == "cloud":
        return ("Cancelled after the request was sent. The provider may still finish the picture and charge for it. "
                "Nerva does not fetch or keep it.")
    if stopped:
        return "Cancelled. The image program has ended the job, and no picture was kept."
    return ("Cancelled, but the image program did not confirm that it ended the job. It may go on for a while. "
            "Nerva does not keep its picture.")


def _cancelled_result(task) -> dict | None:
    """``sent`` and ``stopped`` of a task that ended because the owner stopped it, or None."""
    execution = task.result
    if type(execution) is not dict:
        return None
    inner = execution["result"] if type(execution.get("result")) is dict else execution
    if execution.get("reason") == image_cancel.CANCELLED:
        return {"sent": False, **inner}
    if inner.get("detail") == image_cancel.CANCELLED:           # it was made meanwhile, and not kept
        return {"sent": True, "stopped": True, "handoff": inner.get("handoff")}
    return None


def with_stop(view: ImageTaskView, task, *, where: str, marker, attempted: bool) -> ImageTaskView:
    """*view*, told of a stop that the task's own row does not know yet: one under way, one after
    which the hub was ended, or one of a picture that another process was making."""
    if view.state in {"ready", "cancelled"} or image_cancel.marked(marker) is None:
        return view
    if image_cancel.stopping(marker):
        view.state, view.note = "cancelling", "Waiting for the image program to end the job." if where == "local" else None
    else:
        view.state, view.note = "cancelled", cancelled_words(task, where, sent=attempted)
    view.resume_available = False
    return view


def _local_provider_response_failed(task) -> bool:
    """Recognize only the canonical local backend marker and reason pairs."""
    payload = task.payload
    execution = task.result
    if not (task.kind == "tool.rpc"
            and type(payload) is dict
            and payload.get("tool") == "image_generate"
            and payload.get("target") == "image_generate"
            and type(execution) is dict
            and set(execution) == {"status", "reason", "tool", "result"}
            and execution["status"] == "failed"
            and execution["tool"] == "image_generate"
            and type(execution["reason"]) is str):
        return False
    media = execution["result"]
    return (type(media) is dict
            and set(media) - {"handoff"} == {"ok", "reason", "provider_response_failed"}
            and media["ok"] is False
            and type(media["reason"]) is str
            and media["reason"] == execution["reason"]
            and type(media["provider_response_failed"]) is str
            and ((media["provider_response_failed"] == _RESPONSE_FAILURE_MARKER
                  and execution["reason"] in _RESPONSE_FAILURE_REASONS)
                 or (media["provider_response_failed"] == _HISTORY_ERROR_MARKER
                     and execution["reason"] == _HISTORY_ERROR_REASON)
                 or (media["provider_response_failed"] == _PROMPT_REFUSED_MARKER
                     and execution["reason"] == _PROMPT_REFUSED_REASON)))


def project_image_task(task) -> ImageTaskView:
    states = {"blocked": "awaiting_approval", "proposed": "awaiting_approval",
              "approved": "queued", "running": "generating", "rejected": "rejected",
              "deferred": "deferred", "quarantined": "refused", "expired": "refused"}
    result = ImageTaskView(task_id=task.id, state=states.get(task.status, "uncertain"),
                           note=_SAID["expired"] if task.status == "expired" else None)
    if (stopped := _cancelled_result(task)) is not None:
        said = [cancelled_words(task, "cloud" if task.kind == "plugin.egress" else "local",
                                sent=stopped.get("sent") is not False, stopped=stopped.get("stopped") is True)]
        if model := words("", stopped.get("handoff")):
            said.append(model)
        result.state, result.note = "cancelled", " ".join(said)
        return result
    if task.status != "done":
        return result
    if _cloud_provider_response_failed(task):
        result.state = "failed"
        result.note = _SAID.get(task.result["reason"])
        return result
    # Cloud completion is established only by CloudImageRuntime.recover, which
    # checks the durable artifact. A local-tool-shaped result is not cloud proof.
    if task.kind == "plugin.egress":
        return result
    media = task.result.get("result") if type(task.result) is dict else None
    if type(media) is dict:
        reason = media.get("reason") if type(media.get("reason")) is str else ""
        result.note = words(reason, media.get("handoff")) or None
        if media.get("ok") is False and reason in NOT_STARTED:
            result.state = "refused"
            return result
    if _local_provider_response_failed(task):
        result.state = "failed"
        result.note = " ".join(filter(None, (_SAID.get(task.result["reason"]), result.note))) or None
        return result
    try:
        execution = task.result
        media = execution["result"]
        artifact = media["result"]
        if not (execution["status"] == "ok" and execution["tool"] == "image_generate"
                and media["ok"] is True and media["kind"] == "image"
                and isinstance(artifact["artifact_id"], str)
                and re.fullmatch(r"[a-f0-9]{32}", artifact["artifact_id"])):
            return result
        for key, limit in (("bytes", 16 * 1024 * 1024), ("width", 2048), ("height", 2048)):
            if type(artifact[key]) is not int or not 1 <= artifact[key] <= limit:
                return result
        result.artifact = ImageArtifactView(id=artifact["artifact_id"], bytes=artifact["bytes"], width=artifact["width"], height=artifact["height"])
        result.state = "ready"
    except (KeyError, TypeError):
        return result
    return result
