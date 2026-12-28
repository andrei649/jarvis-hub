"""H598: where a picture that Nerva made comes from.

When a picture is published, one small record is written beside the approvals: which task made it, with
which service and model, from which pictures, and the digest of the picture. The words it was asked
for with are not copied: they stay in the task, and a record is believed only for the task whose
approved content it names and for the bytes it names. Nothing is guessed: without a record that holds,
the answer says that the origin was not recorded.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

logger = logging.getLogger("jarvis.image_origin")

_ID = re.compile(r"[a-f0-9]{32}")
_SHA = re.compile(r"[a-f0-9]{64}")
_TOO_LARGE = 32 * 1024


class ImageSource(BaseModel):
    """A picture that the new one was made from: one of Nerva's own, or an address."""

    id: str | None = None
    sha256: str | None = None
    url: str | None = None


class ImageProvenance(BaseModel):
    recorded: bool                              # the picture's own record was found and holds
    note: str = ""
    task_id: int | None = None
    where: Literal["local", "cloud"] | None = None
    provider: str | None = None
    model: str | None = None
    prompt: str | None = None
    options: dict[str, Any] = {}
    sources: list[ImageSource] = []
    asked_by: str | None = None
    asked_at: str | None = None
    approved_by: str | None = None
    approved_at: str | None = None
    made_at: str | None = None
    artifact_id: str | None = None
    sha256: str | None = None


NOT_RECORDED = "The origin of this picture was not recorded."
_REQUEST_ONLY = "What was asked for. No picture is recorded for it."
_TASK_GONE = "The request that made this picture is no longer kept, so its words and approval are not known."


def _path(root: Path, artifact_id: str) -> Path:
    return root / "media" / "image_origin" / f"{artifact_id}.json"


def _root(root: Path | None) -> Path:
    from .paths import data_root

    return Path(data_root() if root is None else root)


def sources(options: dict, output_root: Path) -> list[dict]:
    """The pictures an edit starts from, with the digest of each as it is now."""
    from .media_backends.comfyui import ImageGenerationError, artifact_bytes

    found = []
    for artifact_id in options.get("references") or ([options["reference"]] if options.get("reference") else []):
        row = {"id": artifact_id}
        with contextlib.suppress(ImageGenerationError, OSError):       # the backend reads it next and refuses it by name
            row["sha256"] = hashlib.sha256(artifact_bytes(artifact_id, output_root)).hexdigest()
        found.append(row)
    return found


def write(artifact_id: str, *, sha256: str, task: Any, where: str, provider: str, model: str,
          sources: Sequence[dict] = (), made_at: float | None = None, root: Path | None = None) -> None:
    """Keep the record of one published picture. A picture is never lost for its record."""
    from .image_generation_runtime import _task_binding
    from .persistence import atomic_write_json

    try:
        path = _path(_root(root), artifact_id)
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, {
            "version": 1, "artifact_id": artifact_id, "sha256": sha256, "task_id": task.id,
            "binding": _task_binding(task), "where": where, "provider": provider, "model": model,
            "sources": list(sources), "made_at": time.time() if made_at is None else made_at})
    except Exception:  # noqa: BLE001 — said by the missing record: "the origin was not recorded"
        logger.warning("the origin of a picture could not be recorded", exc_info=True)


def read(artifact_id: str, *, root: Path | None = None) -> dict | None:
    """The record of *artifact_id*, or None when there is none that can be used."""
    if not isinstance(artifact_id, str) or not _ID.fullmatch(artifact_id):
        return None
    try:
        path = _path(_root(root), artifact_id)
        if path.is_symlink() or path.stat().st_size > _TOO_LARGE:
            return None
        row = json.loads(path.read_text(encoding="utf-8"))
        rows = row["sources"]
        if (row["version"] == 1 and row["artifact_id"] == artifact_id and _SHA.fullmatch(row["sha256"])
                and type(row["task_id"]) is int and row["where"] in {"local", "cloud"}
                and all(isinstance(row[key], str) for key in ("binding", "provider", "model"))
                and isinstance(row["made_at"], (int, float)) and isinstance(rows, list)
                and all(isinstance(item, dict) and set(item) <= {"id", "sha256"} for item in rows)):
            return row
    except (OSError, ValueError, KeyError, TypeError):
        logger.debug("no usable origin record", exc_info=True)
    return None


#: What the providers' own words for a request repeat, or what is said elsewhere in the answer.
_NOT_OPTIONS = frozenset({"prompt", "_binding", "cloud", "backend", "model", "selected_model", "reference", "references",
                          "reference_digests", "body", "endpoint", "surface", "image_url", "stream"})


def _asked(task: Any) -> dict:
    """What the task itself says: the words, the options, who asked and who approved."""
    from .cloud_image_runtime import PROVIDER_NAMES, matches

    decided = task.human_decision if isinstance(getattr(task, "human_decision", None), dict) else {}
    accepted = decided.get("action") in {"accept", "edit"}
    found = {"task_id": task.id, "asked_by": task.agent, "asked_at": task.created_at,
             "approved_by": decided.get("by") if accepted else None, "approved_at": decided.get("at") if accepted else None}
    if matches(task):
        image = task.payload["image"]
        body = dict(image["body"])
        styles = body.pop("style_references_json", None)
        digests = body.get("reference_digests") or []
        refs = [{"url": ref} if "://" in str(ref) else {"id": ref} for ref in body.get("references") or ()]
        for row, digest in zip(refs, digests, strict=False):
            row["sha256"] = digest
        if isinstance(image.get("enhance"), dict):
            refs = [{"id": image["enhance"]["artifact_id"], "sha256": image["enhance"]["sha256"]}]
        found.update(where="cloud", provider=PROVIDER_NAMES[task.payload["plugin"]],
                     model=body.get("selected_model") or body.get("model"))
    else:
        body = dict(task.payload["args"])
        styles, refs = None, [{"id": ref} for ref in body.get("references") or
                              ([body["reference"]] if body.get("reference") else ())]
        found.update(where="local", provider=body.get("backend"), model=body.get("model"))
    options = {key: value for key, value in body.items() if key not in _NOT_OPTIONS}
    if styles:
        options["image_style_references"] = json.loads(styles)
    return {**found, "prompt": body.get("prompt"), "options": options, "sources": refs}


def asked_sources(task: Any) -> list[dict]:
    """The pictures of Nerva's own that a cloud request was approved with, with their digests."""
    return [row for row in _asked(task)["sources"] if "id" in row]


def of_request(task: Any, note: str = _REQUEST_ONLY) -> ImageProvenance:
    """What an image task was asked for, whether or not a picture came of it."""
    return ImageProvenance(recorded=False, note=note, **_asked(task))


def of_picture(artifact_id: str, data: bytes, get_task: Callable[[int], Any], *, asked: Any = None,
               root: Path | None = None) -> ImageProvenance:
    """The origin of the picture *artifact_id* with the bytes *data*. *asked* is the task it was
    looked up by, whose own words stand in when the picture was made before records were kept."""
    from .image_generation_runtime import _task_binding

    digest, row = hashlib.sha256(data).hexdigest(), read(artifact_id, root=root)
    if row is None or row["sha256"] != digest:
        if asked is None:
            return ImageProvenance(recorded=False, note=NOT_RECORDED, artifact_id=artifact_id, sha256=digest)
        return of_request(asked, NOT_RECORDED + " This is what its request says.").model_copy(
            update={"artifact_id": artifact_id, "sha256": digest})
    kept = {"recorded": True, "artifact_id": artifact_id, "sha256": digest, "where": row["where"],
            "provider": row["provider"], "model": row["model"], "task_id": row["task_id"],
            "made_at": datetime.fromtimestamp(row["made_at"], UTC).isoformat()}
    task = get_task(row["task_id"])
    try:
        if task is None or _task_binding(task) != row["binding"]:
            raise ValueError("task changed")
        words = _asked(task)
    except (ValueError, KeyError, TypeError, AttributeError):
        return ImageProvenance(**kept, sources=row["sources"], note=_TASK_GONE)
    # The record has the digests of its sources as they were read; the request has their addresses.
    return ImageProvenance(**{**words, **kept, "sources": row["sources"] or words["sources"]})


__all__ = ["ImageProvenance", "ImageSource", "NOT_RECORDED", "asked_sources", "of_picture", "of_request", "read", "sources", "write"]
