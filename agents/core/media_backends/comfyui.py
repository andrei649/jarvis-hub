"""Bounded, loopback-only ComfyUI transport for two fixed workflows: text-to-image
and an edit of an artifact this hub already generated.

This module does not grant permission to generate. The governed runtime owns
approval and the durable single-use attempt before calling this transport.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import math
import os
import re
import stat
import struct
import tempfile
import uuid
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .. import image_cancel
from ..archive_safe import _fsync_dir
from ..env_config import truthy

_IMPORTED_SOURCE_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
_READ_CHUNK_BYTES = 64 * 1024
_DIGEST_SIDECAR_MAX_BYTES = 128
_HISTORY_ERROR_REASON = "generation_failed"
_HISTORY_ERROR_MARKER = "comfyui_history_error_v1"
_PROMPT_REFUSED_REASON = "image_program_refused"
_PROMPT_REFUSED_MARKER = "comfyui_prompt_refused_v1"


class ImageGenerationError(ValueError):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class _ComfyHistoryError(ImageGenerationError):
    """The matching ComfyUI history entry reports an execution error."""

    def __init__(self):
        super().__init__(_HISTORY_ERROR_REASON)


class _ComfyPromptRefused(ImageGenerationError):
    """ComfyUI answered the job with 400: it checks a job before it queues it, so there is none.
    Most often the model file that the job names is not in ComfyUI."""

    def __init__(self):
        super().__init__(_PROMPT_REFUSED_REASON)


class ImageWithheldAfterGeneration(ImageGenerationError):
    """The backend request completed and returned an image; then a gate re-checked
    after the request (the local runtime's guard) declined for a GOVERNANCE cause, so
    the image is withheld, never published. Its reason is ``withheld_after_generation``
    — the capability ran and worked, governance withheld the result — and ``cause`` is
    the gate's own reason (review round 4, item 3)."""

    def __init__(self, cause: str):
        super().__init__("withheld_after_generation")
        self.cause = cause


def governance_withholds(reason) -> bool:
    """Whether a post-request decline with *reason* is governance withholding a generated
    image: a refusal of the image capability's kind (``tool.rpc``), in the worker's one
    vocabulary — a kernel denial, a mediation hold, a changed approval or backend
    binding, a runtime gate switched off (review round 5, item 1). Anything else is the
    guard's machinery breaking (``local_guard_failed``, ``kernel_error``,
    ``approval_binding_invalid``, ``backend_source_changed``, ...): a failure."""
    from ..autonomy.worker import is_refusal_reason

    return is_refusal_reason("tool.rpc", reason)


def withheld_after_generation(guard):
    """*guard* as a post-request check: a governance decline becomes
    :class:`ImageWithheldAfterGeneration`; a guard that broke raises its own error — a
    failure under its own reason, exactly as before the request (review round 5, item 1).
    The image is not published either way."""
    def check():
        try:
            guard()
        except ImageWithheldAfterGeneration:
            raise
        except ImageGenerationError as exc:
            if not governance_withholds(exc.reason):
                raise
            raise ImageWithheldAfterGeneration(exc.reason) from None
    return check


def implementation_fingerprint():
    """Checked shared PNG/endpoint/artifact implementation identity."""
    try:
        if hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != _IMPORTED_SOURCE_SHA256:
            raise ImageGenerationError("backend_source_changed")
    except OSError:
        raise ImageGenerationError("backend_source_changed") from None
    return _IMPORTED_SOURCE_SHA256


@dataclass(frozen=True)
class ComfyUIConfig:
    base_url: str
    checkpoint: str
    output_root: Path
    timeout: float = 120.0
    poll_interval: float = 0.5
    max_json_bytes: int = 1024 * 1024
    max_image_bytes: int = 16 * 1024 * 1024

    @classmethod
    def from_env(cls, env=None, *, output_root=None):
        env = os.environ if env is None else env
        if not truthy(env.get("JARVIS_LOCAL_IMAGE_GENERATION")):
            return None
        checkpoint = env.get("JARVIS_COMFYUI_CHECKPOINT", "")
        if not checkpoint:
            raise ImageGenerationError("checkpoint_required")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,160}\.safetensors", checkpoint):
            raise ImageGenerationError("invalid_checkpoint")
        raw = env.get("JARVIS_COMFYUI_URL", "http://127.0.0.1:8188")
        try:
            url = urlsplit(raw)
            port = url.port
            valid = (
                url.scheme == "http" and url.hostname in {"127.0.0.1", "::1"}
                and port is not None and 1 <= port <= 65535
                and url.username is None and url.password is None
                and url.path in {"", "/"} and not url.query and not url.fragment
                and not any(char.isspace() for char in raw)
                and "?" not in raw and "#" not in raw
            )
        except (ValueError, TypeError):
            valid = False
        if not valid:
            raise ImageGenerationError("invalid_endpoint")
        if output_root is None:
            from ..paths import data_path
            output_root = data_path("media", "generated")
        host = "[::1]" if url.hostname == "::1" else "127.0.0.1"
        return cls(f"http://{host}:{port}", checkpoint, Path(output_root).resolve())

    def fingerprint(self) -> str:
        # Include implementation bytes: a queued approval does not authorize a
        # changed workflow/backend after a software update.
        try:
            current_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        except OSError:
            raise ImageGenerationError("backend_source_changed") from None
        if current_hash != _IMPORTED_SOURCE_SHA256:
            raise ImageGenerationError("backend_source_changed")
        from .registry import registry_fingerprint
        encoded = json.dumps({
            "url": self.base_url, "checkpoint": self.checkpoint,
            "root": str(self.output_root), "timeout": self.timeout,
            "backend_sha256": _IMPORTED_SOURCE_SHA256, "protocol": "comfyui",
            "registry_sha256": registry_fingerprint(), "poll": self.poll_interval,
            "json_limit": self.max_json_bytes, "image_limit": self.max_image_bytes,
        }, sort_keys=True).encode()
        return hashlib.sha256(encoded).hexdigest()


def backend_catalog(env=None):
    """Configured local aliases only; never probes a service or discovers models."""
    env = os.environ if env is None else env
    default = ComfyUIConfig.from_env(env)
    if default is None:
        return {}
    raw_models = env.get("JARVIS_COMFYUI_CHECKPOINTS", default.checkpoint)
    models = list(dict.fromkeys([default.checkpoint, *raw_models.split(",")]))
    records = {"comfyui": {"url": default.base_url, "checkpoints": models}}
    try:
        raw = env.get("JARVIS_LOCAL_IMAGE_BACKENDS", "{}")
        if len(raw) > 8192:
            raise ValueError
        extra = json.loads(raw)
        if not isinstance(extra, dict) or len(extra) > 8 or "comfyui" in extra:
            raise ValueError
        records.update(extra)
        for name, record in records.items():
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", name) or not isinstance(record, dict) or set(record) != {"url", "checkpoints"}:
                raise ValueError
            checkpoints = record["checkpoints"]
            if not isinstance(checkpoints, list) or not 1 <= len(checkpoints) <= 32:
                raise ValueError
            for model in checkpoints:
                # Reuse loopback/checkpoint validation, including traversal refusal.
                ComfyUIConfig.from_env({"JARVIS_LOCAL_IMAGE_GENERATION": "1", "JARVIS_COMFYUI_URL": record["url"], "JARVIS_COMFYUI_CHECKPOINT": model})
    except (ValueError, TypeError):
        raise ImageGenerationError("invalid_backend_catalog") from None
    return records


def resolve_config(options=None):
    options = options or {}
    catalog = backend_catalog()
    if not catalog:
        return None
    name = options.get("backend", "comfyui")
    record = catalog.get(name)
    if record is None:
        raise ImageGenerationError("backend_not_configured")
    model = options.get("model", record["checkpoints"][0])
    if model not in record["checkpoints"]:
        raise ImageGenerationError("model_not_configured")
    return ComfyUIConfig.from_env({"JARVIS_LOCAL_IMAGE_GENERATION": "1", "JARVIS_COMFYUI_URL": record["url"], "JARVIS_COMFYUI_CHECKPOINT": model})


ARTIFACT_ID = re.compile(r"[a-f0-9]{32}")
class ImageEditRegion(BaseModel):
    """Rectangle in original PNG pixels, bound to the exact bytes reviewed."""

    model_config = ConfigDict(extra="forbid", strict=True)
    x: int = Field(ge=0, lt=1024)
    y: int = Field(ge=0, lt=1024)
    width: int = Field(ge=1, le=1024)
    height: int = Field(ge=1, le=1024)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


OPTION_KEYS = ("seed", "width", "height", "steps", "reference", "strength", "references", "upscale", "backend", "model", "region")


def validate_options(prompt, options):
    """Normalize one generation's options into the exact dict the approval will bind.

    Two shapes, never mixed. Without ``reference`` this is text-to-image and the
    caller chooses the canvas. With one it is an *edit*: the size comes from the
    reference's own pixels, so ``width``/``height`` are refused rather than accepted
    and silently ignored — an ignored option is a lie told to whoever approves it.
    """
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000:
        raise ImageGenerationError("invalid_prompt")
    if not isinstance(options, dict) or set(options) - set(OPTION_KEYS):
        raise ImageGenerationError("invalid_options")
    if "backend" in options and (not isinstance(options["backend"], str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", options["backend"])):
        raise ImageGenerationError("invalid_options")
    if "model" in options and (not isinstance(options["model"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,160}\.safetensors", options["model"])):
        raise ImageGenerationError("invalid_options")
    if "upscale" in options and (type(options["upscale"]) is not int or options["upscale"] != 2):
        raise ImageGenerationError("invalid_options")
    references = options.get("references")
    if "references" in options and (
        "reference" in options or not isinstance(references, list)
        or not 1 <= len(references) <= 4
        or len({str(r) for r in references}) != len(references)
        or any(not isinstance(r, str) or not ARTIFACT_ID.fullmatch(r) for r in references)
    ):
        raise ImageGenerationError("invalid_options")
    reference = references[0] if references else options.get("reference")
    if reference is None:
        if "reference" in options or "strength" in options:
            raise ImageGenerationError("invalid_options")
        result = {"seed": 0, "width": 512, "height": 512, "steps": 20, **options}
        bounds = (("seed", 0, 2**63 - 1), ("width", 64, 1024), ("height", 64, 1024), ("steps", 1, 40))
    else:
        if "width" in options or "height" in options:
            raise ImageGenerationError("invalid_options")
        # The id is the whole handle. Nothing here accepts a host path, a URL or a
        # filename, so no argument can point the edit at a file outside the artifact
        # root — see ``artifact_bytes``.
        if not isinstance(reference, str) or not ARTIFACT_ID.fullmatch(reference):
            raise ImageGenerationError("invalid_options")
        result = {"seed": 0, "steps": 20, "strength": 60, **options}
        bounds = (("seed", 0, 2**63 - 1), ("steps", 1, 40), ("strength", 1, 100))
    if "region" in options:
        if "reference" not in options or "upscale" in options:
            raise ImageGenerationError("invalid_options")
        try:
            result["region"] = ImageEditRegion.model_validate(options["region"]).model_dump()
        except ValidationError:
            raise ImageGenerationError("invalid_options") from None
    for key, low, high in bounds:
        value = result[key]
        if type(value) is not int or not low <= value <= high:
            raise ImageGenerationError("invalid_options")
    if reference is None and (result["width"] % 64 or result["height"] % 64):
        raise ImageGenerationError("invalid_options")
    return result


def artifact_bytes(artifact_id, root, *, max_dimension=2048):
    """Read one already-generated PNG out of the artifact root, by opaque id only.

    This is the single reader for both the HTTP artifact route and the edit path, so
    a reference image is reachable on exactly the terms a download is: a 32-hex id
    this hub minted, resolving to a real file directly inside the root. A symlink, a
    path that resolves elsewhere, an oversized file or bytes that are not the PNG
    subset ``validate_png`` accepts are all one refusal — the caller learns that the
    reference is unusable, not which of those it was.
    """
    if not isinstance(artifact_id, str) or not ARTIFACT_ID.fullmatch(artifact_id):
        raise ImageGenerationError("reference_not_found")
    root = Path(root).resolve()
    candidate = root / (artifact_id + ".png")
    try:
        if candidate.is_symlink() or candidate.resolve() != candidate or candidate.parent != root:
            raise OSError
        with candidate.open("rb") as handle:
            data = handle.read(16 * 1024 * 1024 + 1)
        if len(data) > 16 * 1024 * 1024:
            raise OSError
        validate_png(data, max_dimension=max_dimension)
        expected = _expected_artifact_digest(root / (artifact_id + ".sha256.json"))
        if expected is not None and hashlib.sha256(data).hexdigest() != expected:
            raise ValueError
    except (OSError, ValueError, ImageGenerationError):
        raise ImageGenerationError("reference_not_found") from None
    return data


def _expected_artifact_digest(sidecar: Path) -> str | None:
    """Return a strict optional binding without blocking on special files."""
    try:
        before = sidecar.lstat()
    except FileNotFoundError:
        return None  # Pre-sidecar legacy image.
    if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= _DIGEST_SIDECAR_MAX_BYTES:
        raise ValueError("invalid digest sidecar")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(sidecar, flags)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        after = sidecar.lstat()
        if (not stat.S_ISREG(info.st_mode) or not stat.S_ISREG(after.st_mode)
                or (before.st_dev, before.st_ino) != (info.st_dev, info.st_ino)
                or (after.st_dev, after.st_ino) != (info.st_dev, info.st_ino)
                or not 0 < info.st_size <= _DIGEST_SIDECAR_MAX_BYTES):
            raise ValueError("invalid digest sidecar")
        raw = handle.read(_DIGEST_SIDECAR_MAX_BYTES + 1)
    if len(raw) != info.st_size:
        raise ValueError("invalid digest sidecar")

    def unique_pairs(pairs):
        row = {}
        for key, value in pairs:
            if key in row:
                raise ValueError("invalid digest sidecar")
            row[key] = value
        return row

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
    except (UnicodeError, ValueError):
        raise ValueError("invalid digest sidecar") from None
    if (not isinstance(value, dict) or set(value) != {"version", "sha256"}
            or type(value["version"]) is not int or value["version"] != 1
            or type(value["sha256"]) is not str
            or re.fullmatch(r"[0-9a-f]{64}", value["sha256"]) is None):
        raise ValueError("invalid digest sidecar")
    return value["sha256"]


def checked_region_box(data, region, size):
    from PIL import Image

    if max(size) > 1024:
        raise ImageGenerationError("reference_dimensions_exceeded")
    if hashlib.sha256(data).hexdigest() != region["sha256"]:
        raise ImageGenerationError("region_reference_changed")
    # Browser coordinates must match raw PNG coordinates used by the mask.
    try:
        with Image.open(io.BytesIO(data)) as image:
            orientation = image.getexif().get(274, 1)
    except (OSError, ValueError, SyntaxError) as exc:
        raise ImageGenerationError("invalid_image") from exc
    if orientation != 1:
        raise ImageGenerationError("region_reference_orientation")
    x, y = region["x"], region["y"]
    right, bottom = x + region["width"], y + region["height"]
    if right > size[0] or bottom > size[1]:
        raise ImageGenerationError("region_out_of_bounds")
    return x, y, right, bottom


def _keep_region(original, generated, box):
    # Latent masking guides the model, but decoding can alter even unmasked pixels.
    # Copy only the requested rectangle onto the original before publishing.
    from PIL import Image

    try:
        with Image.open(io.BytesIO(original)) as source, Image.open(io.BytesIO(generated)) as edit:
            canvas = source.convert("RGBA")
            canvas.paste(edit.convert("RGBA").crop(box), box)
            canvas.info.clear()
            output = io.BytesIO()
            canvas.save(output, format="PNG")
            return output.getvalue()
    except (OSError, ValueError) as exc:
        raise ImageGenerationError("invalid_image") from exc


def _workflow(config, prompt, opts, reference_name=None, reference_size=None):
    """One graph in two fixed shapes. Node "9" is the only output in both, so the
    result extraction never has to ask which shape ran.

    Text-to-image samples an empty latent at full denoise. An edit encodes the
    owner's own uploaded artifact into the latent instead and samples it at
    ``strength`` — denoise below 1 is precisely what makes the result an edit of
    that image rather than a fresh one that merely shares the prompt.
    """
    graph = {
        "3": {"class_type": "KSampler", "inputs": {
            "seed": opts["seed"], "steps": opts["steps"], "cfg": 7,
            "sampler_name": "euler", "scheduler": "normal", "denoise": 1,
            "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0], "latent_image": ["5", 0],
        }},
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": config.checkpoint}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["4", 1]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "nerva", "images": ["8", 0]}},
    }
    if opts.get("upscale") == 2:
        graph["30"] = {"class_type": "ImageScaleBy", "inputs": {"image": ["8", 0], "upscale_method": "bicubic", "scale_by": 2}}
        graph["9"]["inputs"]["images"] = ["30", 0]
    if reference_name is None:
        graph["5"] = {"class_type": "EmptyLatentImage", "inputs": {
            "width": opts["width"], "height": opts["height"], "batch_size": 1}}
        return graph
    graph["3"]["inputs"]["latent_image"] = ["10", 0]
    graph["3"]["inputs"]["denoise"] = opts["strength"] / 100
    graph["10"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["11", 0], "vae": ["4", 2]}}
    names = reference_name if isinstance(reference_name, list) else [reference_name]
    graph["11"] = {"class_type": "LoadImage", "inputs": {"image": names[0], "upload": "image"}}
    pixels = ["11", 0]
    for index, name in enumerate(names[1:], 1):
        load, scale, blend = str(11 + index * 3), str(12 + index * 3), str(13 + index * 3)
        graph[load] = {"class_type": "LoadImage", "inputs": {"image": name, "upload": "image"}}
        graph[scale] = {"class_type": "ImageScale", "inputs": {"image": [load, 0], "upscale_method": "bicubic", "width": reference_size[0], "height": reference_size[1], "crop": "disabled"}}
        graph[blend] = {"class_type": "ImageBlend", "inputs": {"image1": pixels, "image2": [scale, 0], "blend_factor": 1 / (index + 1), "blend_mode": "normal"}}
        pixels = [blend, 0]
    graph["10"]["inputs"]["pixels"] = pixels
    if region := opts.get("region"):
        graph["40"] = {"class_type": "SolidMask", "inputs": {
            "value": 0.0, "width": reference_size[0], "height": reference_size[1]}}
        graph["41"] = {"class_type": "SolidMask", "inputs": {
            "value": 1.0, "width": region["width"], "height": region["height"]}}
        graph["42"] = {"class_type": "MaskComposite", "inputs": {
            "destination": ["40", 0], "source": ["41", 0], "operation": "add",
            "x": region["x"], "y": region["y"]}}
        graph["43"] = {"class_type": "SetLatentNoiseMask", "inputs": {
            "samples": ["10", 0], "mask": ["42", 0]}}
        graph["3"]["inputs"]["latent_image"] = ["43", 0]
    return graph


def validate_png(data: bytes, *, max_dimension=2048):
    """Validate the fixed writer's static, noninterlaced 8-bit PNG output.

    Framing/CRC alone accepts corrupt compressed pixels. Bound inflation to the
    IHDR scanline size and validate filters before publishing any bytes. This
    deliberately supports the grayscale/RGB (+alpha) subset emitted by SaveImage,
    not palette, interlaced or animated images. PNG rules: https://www.w3.org/TR/png-3/
    """
    if (type(max_dimension) is not int or max_dimension not in {2048, 4096}
            or len(data) > 16 * 1024 * 1024 or not data.startswith(b"\x89PNG\r\n\x1a\n")):
        raise ImageGenerationError("invalid_image")
    pos, chunks, dimensions, has_data = 8, 0, None, False
    compressed = bytearray()
    data_ended, channels = False, 0
    while pos + 12 <= len(data):
        size = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4:pos + 8]
        end = pos + 12 + size
        if end > len(data) or chunks >= 4096 or not re.fullmatch(b"[A-Za-z]{4}", kind):
            break
        body = data[pos + 8:pos + 8 + size]
        crc = struct.unpack_from(">I", data, pos + 8 + size)[0]
        if zlib.crc32(kind + body) != crc:
            break
        if chunks == 0:
            if kind != b"IHDR" or size != 13:
                break
            width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", body)
            channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(color, 0)
            if not (0 < width <= max_dimension and 0 < height <= max_dimension and channels
                    and depth == 8 and compression == filtering == interlace == 0):
                break
            dimensions = (width, height)
        elif kind == b"IHDR":
            break
        elif kind == b"IDAT":
            if data_ended:
                break
            compressed.extend(body)
        elif kind != b"IEND":
            # Unsupported critical data and compressed metadata are outside the
            # fixed SaveImage contract and must not reach the browser decoder.
            if kind[0] < ord("a") or kind in {b"acTL", b"fcTL", b"fdAT", b"zTXt", b"iCCP"}:
                break
            if kind == b"iTXt":
                # SaveImage/Pillow uses uncompressed international text for a
                # non-Latin-1 prompt. Flag=1 would make a browser inflate data
                # outside our pixel-size budget, so only flag=method=0 is valid.
                keyword, separator, rest = body.partition(b"\0")
                if (not separator or not 1 <= len(keyword) <= 79
                        or rest[:2] != b"\0\0" or len(rest[2:].split(b"\0", 2)) != 3):
                    break
            data_ended |= has_data
        has_data |= kind == b"IDAT"
        if kind == b"IEND":
            if size == 0 and end == len(data) and dimensions and has_data:
                stride = dimensions[0] * channels + 1
                expected = stride * dimensions[1]
                decoder = zlib.decompressobj()
                try:
                    pixels = decoder.decompress(compressed, expected + 1)
                except zlib.error:
                    break
                if (len(pixels) != expected or not decoder.eof or decoder.unused_data
                        or decoder.unconsumed_tail or any(pixels[row] > 4 for row in range(0, expected, stride))):
                    break
                return dimensions
            break
        pos, chunks = end, chunks + 1
    raise ImageGenerationError("invalid_image")


class ComfyUIBackend:
    def __init__(self, config: ComfyUIConfig, *, transport=None, unfinished=False):
        self.config = config
        self._transport = transport
        # What is known of the one job this instance sends: "" not sent, "sent" its answer is
        # not known, "running", "over". It decides how long the memory is waited for.
        # *unfinished*: a hub that was ended may have left a job there.
        self._job = "sent" if unfinished else ""
        self._prompt_id = None
        self._stopping = False          # the owner cancelled: learn the job's number before it ends

    @property
    def address(self):
        return self.config.base_url

    def _dial_comfyui(self):
        return httpx.AsyncClient(
            trust_env=False, follow_redirects=False, transport=self._transport,
            headers={"Accept-Encoding": "identity"},
            timeout=httpx.Timeout(10.0, connect=3.0),
        )

    def _url(self, path):
        """Where every request of this backend goes. The config is a plain dataclass: from_env
        admits only literal loopback, but a directly built one is not checked, so it is checked
        here before any send (H381) — nothing of a picture may leave the machine."""
        from .registry import local_endpoint
        base = local_endpoint(self.config.base_url)
        if base != self.config.base_url:
            raise ImageGenerationError("invalid_endpoint")
        return base + path

    async def answers(self):
        """Refuse when the image program does not answer. Nothing is sent to it but a question."""
        try:
            async with self._dial_comfyui() as client:
                await self._request(client, "GET", "/queue")
        except (httpx.HTTPError, ImageGenerationError):
            raise ImageGenerationError("image_program_unavailable") from None

    async def settled(self, seconds):
        """Wait until this instance's job is over, or *seconds*. A job whose answer was lost has
        no number, so then the whole queue has to be empty."""
        if self._job in ("", "over"):
            return
        with contextlib.suppress(TimeoutError, httpx.HTTPError, ImageGenerationError):
            async with asyncio.timeout(seconds), self._dial_comfyui() as client:
                while True:
                    queue = await self._request(client, "GET", "/queue")
                    rows = [*(queue.get("queue_running") or ()), *(queue.get("queue_pending") or ())]
                    if not (rows if self._prompt_id is None else
                            any(isinstance(row, list) and self._prompt_id in row[:2] for row in rows)):
                        return
                    await asyncio.sleep(self.config.poll_interval)

    @property
    def sent(self):
        """Whether a job of this instance reached ComfyUI, or may have."""
        return bool(self._job)

    def stopping(self):
        self._stopping = True

    async def stop(self, seconds):
        """End this instance's own job, and no other: ComfyUI's ``/interrupt`` alone ends whatever
        runs. True once ComfyUI does not list it any more, or when no job was ever sent."""
        if self._job in ("", "over"):
            return True
        if self._prompt_id is None:
            return False
        told = set()
        with contextlib.suppress(TimeoutError, httpx.HTTPError, ImageGenerationError):
            async with asyncio.timeout(seconds), self._dial_comfyui() as client:
                while True:
                    queue = await self._request(client, "GET", "/queue")
                    place = next((name for name in ("queue_running", "queue_pending")
                                  if any(isinstance(row, list) and self._prompt_id in row[:2]
                                         for row in queue.get(name) or ())), None)
                    if place is None:
                        self._job = "over"
                        return True
                    if place not in told:       # it can go from waiting to running in between
                        told.add(place)
                        if place == "queue_running":
                            await client.post(self._url("/interrupt"), json={"prompt_id": self._prompt_id})
                        else:
                            await client.post(self._url("/queue"), json={"delete": [self._prompt_id]})
                    await asyncio.sleep(self.config.poll_interval)
        return False

    async def release(self):
        """Have ComfyUI unload its models and free their memory, once the job at hand is over.
        It answers with nothing, and before the memory is free."""
        with contextlib.suppress(httpx.HTTPError, ImageGenerationError):
            async with self._dial_comfyui() as client:
                await client.post(self._url("/free"), json={"unload_models": True, "free_memory": True})

    async def _request(self, client, method, path, *, binary=False, **kwargs):
        limit = self.config.max_image_bytes if binary else self.config.max_json_bytes
        async with client.stream(method, self._url(path), **kwargs) as response:
            if response.headers.get("content-encoding", "identity").strip().lower() not in {"", "identity"}:
                raise ImageGenerationError("content_encoding_refused")
            if 300 <= response.status_code < 400:
                raise ImageGenerationError("redirect_refused")
            if response.status_code != 200:
                if response.status_code == 400 and path == "/prompt":
                    raise _ComfyPromptRefused()
                raise ImageGenerationError("backend_http_error")
            if binary and response.headers.get("content-type", "").split(";")[0].lower() != "image/png":
                raise ImageGenerationError("invalid_image")
            data = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=_READ_CHUNK_BYTES):
                if len(data) + len(chunk) > limit:
                    raise ImageGenerationError("response_too_large")
                data.extend(chunk)
        if binary:
            return bytes(data)
        try:
            def unique_object(pairs):
                value = {}
                for key, item in pairs:
                    if key in value:
                        raise ValueError("duplicate JSON key")
                    value[key] = item
                return value

            def refuse_nonfinite(_constant):
                raise ValueError("non-finite JSON number")

            def finite_float(raw):
                value = float(raw)
                if not math.isfinite(value):
                    raise ValueError("non-finite JSON number")
                return value

            value = json.loads(data, object_pairs_hook=unique_object,
                               parse_constant=refuse_nonfinite, parse_float=finite_float)
        except (ValueError, UnicodeError, RecursionError):
            raise ImageGenerationError("invalid_response") from None
        if not isinstance(value, dict):
            raise ImageGenerationError("invalid_response")
        return value

    async def _upload(self, client, data):
        """Put the reference into ComfyUI's own input directory; LoadImage reads
        nothing else.

        The name we send is fixed. The name we *use* is the one the service returns,
        because it renames on collision — and that returned name is re-validated
        before it may reach a workflow node, so the transport still chooses no
        filename on the strength of a response body.
        """
        try:
            body = await self._request(
                client, "POST", "/upload/image",
                files={"image": ("nerva-reference.png", data, "image/png")},
                data={"type": "input", "subfolder": "", "overwrite": "false"},
            )
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise ImageGenerationError("image_program_unavailable") from None
        except httpx.HTTPError:
            # The /prompt rule applies here too: a POST whose outcome we cannot
            # observe is never retried, not even after a restart.
            raise ImageGenerationError("reference_upload_unknown") from None
        name = body.get("name")
        if (not isinstance(name, str)
                or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_. ()-]{0,180}\.png", name)
                or body.get("subfolder") not in {"", None} or body.get("type") != "input"):
            raise ImageGenerationError("invalid_response")
        return name

    async def _submit(self, client, graph):
        """Send the job. When the owner cancels during it, its answer is still waited for: only its
        number tells which job of ComfyUI's to end."""
        sending = asyncio.ensure_future(self._request(client, "POST", "/prompt", json={"prompt": graph}))
        try:
            return await asyncio.shield(sending)
        except asyncio.CancelledError:
            if self._stopping:
                with contextlib.suppress(httpx.HTTPError, ImageGenerationError, TimeoutError):
                    number = (await asyncio.wait_for(sending, 10)).get("prompt_id")
                    if isinstance(number, str) and re.fullmatch(r"[A-Za-z0-9-]{1,80}", number):
                        self._job, self._prompt_id = "running", number
            raise
        finally:
            if not sending.done():
                sending.cancel()
                await asyncio.wait([sending])

    async def generate(self, prompt, options, *, guard=None):
        self.config.fingerprint()
        self._url("")               # refused before a reference is read or anything is dialled
        opts = validate_options(prompt, options)
        # Resolved before a socket is opened. An unusable reference must not cost a
        # submission whose outcome we would then be unable to observe.
        ids = opts.get("references", [opts["reference"]] if "reference" in opts else [])
        references = [artifact_bytes(item_id, self.config.output_root) for item_id in ids]
        reference_size = validate_png(references[0]) if references else None
        if reference_size and (reference_size[0] > 1024 or reference_size[1] > 1024):
            raise ImageGenerationError("reference_dimensions_exceeded")
        box = checked_region_box(references[0], opts["region"], reference_size) if "region" in opts else None
        try:
            async with asyncio.timeout(self.config.timeout):
                async with self._dial_comfyui() as client:
                    reference_name = [await self._upload(client, data) for data in references] or None
                    self._job = "sent"
                    try:
                        submitted = await self._submit(client, _workflow(self.config, prompt, opts, reference_name, reference_size))
                    except (httpx.ConnectError, httpx.ConnectTimeout):
                        self._job = ""          # no connection was made, so nothing was sent
                        raise ImageGenerationError("image_program_unavailable") from None
                    except _ComfyPromptRefused:
                        self._job = ""
                        raise
                    except httpx.HTTPError:
                        # A response timeout cannot tell us whether ComfyUI queued
                        # the job. Never retry POST, including after restart.
                        raise ImageGenerationError("submission_unknown") from None
                    prompt_id = submitted.get("prompt_id")
                    if not isinstance(prompt_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,80}", prompt_id) or submitted.get("node_errors"):
                        raise ImageGenerationError("invalid_response")
                    self._job, self._prompt_id = "running", prompt_id
                    while True:
                        history = await self._request(client, "GET", "/history/" + prompt_id)
                        entry = history.get(prompt_id)
                        if entry is not None:
                            break
                        await asyncio.sleep(self.config.poll_interval)
                    self._job = "over"
                    if not isinstance(entry, dict):
                        raise ImageGenerationError("invalid_response")
                    status = entry.get("status", {})
                    if (type(history) is dict and set(history) == {prompt_id}
                            and type(entry) is dict and type(status) is dict
                            and set(status) == {"status_str", "completed", "messages"}
                            and status["status_str"] == "error"
                            and status["completed"] is False
                            and type(status["messages"]) is list):
                        raise _ComfyHistoryError()
                    if not isinstance(status, dict) or status.get("status_str") != "success" or status.get("completed") is not True:
                        raise ImageGenerationError("generation_failed")
                    try:
                        images = entry["outputs"]["9"]["images"]
                        if not isinstance(images, list) or len(images) != 1:
                            raise KeyError
                        output = images[0]
                        filename = output["filename"]
                        if not isinstance(filename, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,180}\.png", filename):
                            raise KeyError
                        if output.get("subfolder") != "" or output.get("type") != "output":
                            raise KeyError
                    except (KeyError, TypeError):
                        raise ImageGenerationError("invalid_output") from None
                    data = await self._request(client, "GET", "/view", binary=True, params={"filename": filename, "subfolder": "", "type": "output"})
                    width, height = validate_png(data)
        except TimeoutError:
            raise ImageGenerationError("generation_timeout_submission_may_continue") from None
        except httpx.HTTPError:
            raise ImageGenerationError("backend_unavailable_submission_may_continue") from None
        def recheck():
            self.config.fingerprint()
            if guard is not None:
                guard()

        withheld = withheld_after_generation(recheck)
        withheld()
        if box is not None:
            if (width, height) != reference_size:
                raise ImageGenerationError("region_output_size")
            data = await asyncio.to_thread(_keep_region, references[0], data, box)
            validate_png(data)
        return save_artifact(self.config.output_root, data, width, height,
                             prompt_id=prompt_id, guard=withheld)


def save_artifact(output_root, data, width, height, *, prompt_id=None, guard=None):
    """Publish validated bytes atomically under a core-minted opaque name."""
    # Only validated bytes cross to the filesystem. Backend names never
    # choose a destination and exclusive creation never overwrites a file.
    artifact_id = uuid.uuid4().hex
    destination = output_root / (artifact_id + ".png")
    sidecar = output_root / (artifact_id + ".sha256.json")
    reservation = output_root / (".nerva-" + artifact_id + ".reserve")
    digest = hashlib.sha256(data).hexdigest()
    binding = json.dumps({"version": 1, "sha256": digest}, separators=(",", ":")).encode("ascii")
    temporary = sidecar_temporary = None
    reserved = bound = png_link_attempted = published = False
    try:
        output_root.mkdir(parents=True, exist_ok=True)
        os.mkdir(reservation)
        reserved = True
        # Even a dangling symlink occupies its final name. The reservation
        # serializes cooperating local publishers using the same minted ID.
        if os.path.lexists(destination) or os.path.lexists(sidecar):
            raise OSError("artifact name occupied")
        with tempfile.NamedTemporaryFile(mode="wb", dir=output_root,
                                         prefix=".nerva-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        with tempfile.NamedTemporaryFile(mode="wb", dir=output_root,
                                         prefix=".nerva-", suffix=".tmp", delete=False) as handle:
            sidecar_temporary = Path(handle.name)
            handle.write(binding)
            handle.flush()
            os.fsync(handle.fileno())
        # Both files are on the same filesystem. link is atomic and refuses
        # an existing destination on Windows and POSIX; replace would erase
        # an unrelated artifact on a collision. Unsupported filesystems fail.
        os.link(sidecar_temporary, sidecar)
        bound = True
        _fsync_dir(output_root)
        if guard is not None:
            guard()
        if not image_cancel.publishing():
            raise ImageGenerationError(image_cancel.CANCELLED)
        png_link_attempted = True
        os.link(temporary, destination)
        published = True
        _fsync_dir(output_root)
    except OSError:
        raise ImageGenerationError("artifact_write_failed") from None
    finally:
        if bound and png_link_attempted and not published and temporary is not None:
            # A link may have become visible even if its caller reports an
            # error. Remove our binding for a definite competing inode; if
            # identity cannot be checked, retain it so a mixed pair
            # fails closed instead of silently becoming legacy-unbound.
            try:
                final = destination.lstat()
            except FileNotFoundError:
                pass
            except OSError:
                published = True
            else:
                try:
                    staged = temporary.stat()
                except OSError:
                    published = True
                else:
                    published = (stat.S_ISREG(final.st_mode)
                                 and (staged.st_dev, staged.st_ino) == (final.st_dev, final.st_ino))
        if bound and not published:
            with contextlib.suppress(OSError):
                sidecar.unlink()
        if temporary is not None:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
        if sidecar_temporary is not None:
            with contextlib.suppress(OSError):
                sidecar_temporary.unlink(missing_ok=True)
        if reserved:
            with contextlib.suppress(OSError):
                reservation.rmdir()
    return {"path": str(destination), "artifact_id": artifact_id, "prompt_id": prompt_id,
            "bytes": len(data), "width": width, "height": height,
            "sha256": digest}
