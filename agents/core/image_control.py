"""H598: what the owner does with one picture's task: read it, stop it, ask for it once more, and see
where the picture comes from. The screen and the terminal reach this through ``routers/multimodal.py``.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import image_cancel, image_origin
from .action_origin import bind_action_origin, current_action_origin, reset_action_origin
from .autonomy.queue import KernelRefused, TaskQueueError, intake_refusal
from .image_generation_view import ImageTaskView, project_image_task, with_stop
from .security.taint import is_untrusted_source

#: The states of a task that ended without a picture, so that it can be asked for once more.
NO_PICTURE = frozenset({"failed", "refused", "rejected", "cancelled", "uncertain"})
_NOT_BEGUN = frozenset({"proposed", "blocked", "deferred", "approved"})


class NotDone(Exception):
    """Nothing was changed. ``status`` is the HTTP answer, ``reason`` a code, the text is for the owner."""

    def __init__(self, status: int, reason: str, words: str):
        super().__init__(words)
        self.status, self.reason, self.words = status, reason, words


@dataclass
class ImageTask:
    task: Any
    orch: Any
    runtime: Any                    # the cloud runtime, or None for a picture made on this computer

    @property
    def where(self) -> str:
        return "local" if self.runtime is None else "cloud"

    def _record(self, suffix: str) -> Path | None:
        from .image_generation_runtime import record_path

        try:
            return record_path(self.task, suffix) if self.runtime is None else self.runtime._path(self.task, suffix)
        except (AttributeError, ValueError, KeyError, TypeError, OSError):
            return None             # a task of before there were records

    def view(self) -> ImageTaskView:
        if self.runtime is not None:
            shown = self.runtime.project(self.task)
        else:
            shown = project_image_task(self.task)
        marker, attempt = self._record("cancel"), self._record("attempt")
        if marker is None:
            return shown
        return with_stop(shown, self.task, where=self.where, marker=marker,
                         attempted=attempt is not None and attempt.exists())

    def again_now(self) -> ImageTask:
        """The same task as the queue has it now."""
        return ImageTask(self.orch.autonomy_queue.get(self.task.id), self.orch, self.runtime)


def find(orch: Any, task_id: int) -> ImageTask | None:
    """The image task *task_id*, or None when there is none. Raises NotDone without a cloud runtime."""
    from .cloud_image_runtime import matches

    task = orch.autonomy_queue.get(task_id)
    if task is None or type(task.id) is not int or task.id < 1 or task.id != task_id:
        return None
    if matches(task):
        runtime = getattr(orch, "cloud_images", None)
        if runtime is None:
            raise NotDone(503, "cloud_image_unavailable", "cloud image runtime unavailable")
        return ImageTask(task, orch, runtime)
    if (task.kind not in {"toolrpc.image_generate", "tool.rpc"}
            or not isinstance(task.payload, dict) or task.payload.get("tool") != "image_generate"
            or (task.kind == "tool.rpc" and task.payload.get("target") != "image_generate")):
        return None
    return ImageTask(task, orch, None)


async def cancel(found: ImageTask, *, by: str) -> ImageTask:
    """Stop the picture. Raises NotDone when there is nothing to stop any more."""
    from .image_generation_runtime import _write_exclusive

    write = _write_exclusive if found.runtime is None else found.runtime.write_new
    for _ in range(3):                              # the worker may take it between two looks
        status = found.task.status
        if status in _NOT_BEGUN:
            try:
                await found.orch.autonomy.withdraw(found.task.id, by=by, reason=image_cancel.CANCELLED)
                return found.again_now()
            except TaskQueueError:
                found = found.again_now()
                continue
        if status != "running":
            break
        marker = found._record("cancel")
        if marker is None or found.task.payload.get("method") == "GET" and "resume" not in found.task.payload["image"]:
            raise NotDone(409, "cannot_be_cancelled", "This task does not make a picture that can be stopped.")
        try:
            here = await image_cancel.stop(marker, by=by, write=write)
        except image_cancel.AlreadyMade:
            raise NotDone(409, "already_made", "The picture was made just before you cancelled. It is kept.") from None
        except (OSError, ValueError):
            raise NotDone(503, "cancel_not_recorded", "Not cancelled: the hub could not write that down. Try again.") from None
        for _ in range(50 if here else 0):          # the worker writes the end down a moment later
            if found.again_now().task.status != "running":
                break
            await asyncio.sleep(0.02)
        return found.again_now()
    shown = found.view()
    if shown.state == "cancelled":
        return found                                # a second press finds what the first did
    raise NotDone(409, "already_over", "There is nothing to cancel: this task is over.")


async def propose_again(found: ImageTask) -> int:
    """A new request with the same words and settings, which waits for a yes of its own."""
    shown = found.view()
    if shown.state not in NO_PICTURE:
        raise NotDone(409, "not_over" if shown.artifact is None else "already_made",
                      "This request is not over yet." if shown.artifact is None else "This request already has its picture.")
    task, payload = found.task, found.task.payload
    origin = current_action_origin()
    for before in (payload.get("taint_source"), task.origin):
        if isinstance(before, str) and is_untrusted_source(before):
            origin = before                         # words from outside stay words from outside
            break
    token = bind_action_origin(origin)
    try:
        if found.runtime is not None:
            return found.runtime.again(task, origin)
        args = {key: value for key, value in payload["args"].items() if key != "_binding"}
        answer = await found.orch.tool_rpc.handle({"tool": "image_generate", "args": args}, actor=task.agent)
    except KernelRefused as exc:
        refusal = intake_refusal(exc)
        raise NotDone(422, str(refusal.get("reason")), str(refusal.get("detail") or refusal.get("reason"))) from None
    except Exception:
        raise NotDone(422, "proposal_refused", "It cannot be asked for again as it was: the service, its setup or a "
                      "picture it starts from has changed. Make a new proposal.") from None
    finally:
        reset_action_origin(token)
    if answer.get("reason") != "approval_required" or "task_id" not in answer:
        raise NotDone(422, str(answer.get("reason") or "proposal_refused"),
                      f"It was not asked for again: {answer.get('reason') or 'the hub refused it'}. Make a new proposal.")
    return answer["task_id"]


def picture(orch: Any, artifact_id: str) -> bytes:
    """The bytes of a picture that Nerva made. Raises ImageGenerationError."""
    from .media_backends.comfyui import artifact_bytes
    from .paths import data_path

    reader = getattr(getattr(orch, "cloud_images", None), "read_artifact", None)
    data = reader(artifact_id) if callable(reader) else None
    return artifact_bytes(artifact_id, data_path("media", "generated")) if data is None else data


def provenance(orch: Any, *, artifact_id: str | None = None, found: ImageTask | None = None) -> image_origin.ImageProvenance:
    """Where the picture *artifact_id*, or the one of *found*, comes from; for a task without a
    picture, what it asked for. Raises ImageGenerationError for a picture that is not there."""
    if artifact_id is None:
        made = found.view().artifact
        if made is None:
            return image_origin.of_request(found.task)
        artifact_id = made.id
    root = found.runtime.root if found is not None and found.runtime is not None else None
    return image_origin.of_picture(artifact_id, picture(orch, artifact_id), orch.autonomy_queue.get,
                                   asked=None if found is None else found.task, root=root)


__all__ = ["ImageTask", "NO_PICTURE", "NotDone", "cancel", "find", "picture", "propose_again", "provenance"]
