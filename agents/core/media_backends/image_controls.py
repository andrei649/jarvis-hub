"""H598: which settings each picture service and model takes, in one table.

``GET /api/media`` publishes it, the picture page builds its fields from it and
``docs/IMAGE_CONTROLS.md`` is written from it (``scripts/gen_image_controls.py``). It is read from the
tables that the adapters refuse with, so a setting that is not here is refused and not ignored. Two
more names are taken: ``n``, which can only be 1, and with Krea and DeepInfra ``aspect_ratio``, which
says ``size`` in one word.

A model has ``create`` and, when it can change a picture, ``edit``. Each maps the name of a setting to
its choices, or to ``{"min", "max"}`` (``"step"``) for a number.
"""
from __future__ import annotations

from typing import Any

from . import codex_image, deepinfra_image, krea_image, openai_image, openrouter_image, xai_image
from .fal_catalog import FAL_MODELS
from .fal_image import _SIZE_KEY

Control = list[Any] | dict[str, int]
_SEED = {"min": 0, "max": 2**63 - 1}
_SIZES = ["1024x1024", "1536x1024", "1024x1536"]
#: Sizes above this one are refused: the hub keeps pictures of up to 2048 points a side.
_TOO_LARGE = frozenset({"4K"})


def _model(create: dict[str, Control], edit: dict[str, Control] | None = None) -> dict[str, Any]:
    return {"create": create, **({"edit": edit} if edit is not None else {})}


def _fal(meta: dict[str, Any]) -> dict[str, Any]:
    def taken(supports: set) -> dict[str, Control]:
        return {**({"size": _SIZES} if _SIZE_KEY[meta["size_style"]] in supports else {}),
                **({"steps": {"min": 1, "max": 40}} if "num_inference_steps" in supports else {}),
                **({"seed": _SEED} if "seed" in supports else {})}
    return _model(taken(meta["supports"]), taken(meta["edit_supports"]) if meta.get("edit_endpoint") else None)


def _openrouter(model: str) -> dict[str, Any]:
    meta = openrouter_image.IMAGE_API_MODELS.get(model)
    if meta is None:
        return _model({"size": _SIZES}, {"size": _SIZES})
    taken: dict[str, Control] = {"size": _SIZES, "aspect_ratio_exact": list(meta["ratios"])}
    for name, values in (("resolution", [value for value in meta["resolutions"] if value not in _TOO_LARGE]),
                         ("quality", list(meta["quality"])), ("background", list(meta["background"]))):
        if values:
            taken[name] = values
    if meta["compression"]:
        taken["output_compression"] = {"min": 0, "max": 100}
    if meta["seed"]:
        taken["seed"] = _SEED
    return _model(taken, taken)


def _xai(meta: dict[str, Any]) -> dict[str, Any]:
    quality = {"quality": list(xai_image.QUALITIES)} if meta["quality"] else {}
    return _model({"size": _SIZES, "resolution": list(xai_image.RESOLUTIONS), **quality}, {"size": _SIZES, **quality})


def cloud() -> dict[str, dict[str, Any]]:
    """``{provider: {model: {"create", "edit"}}}``. ``*`` stands for every model of a provider."""
    tiers = {model: _model({"size": _SIZES}, {"size": _SIZES}) for model in openai_image.IMAGE2_TIERS}
    krea = _model({"size": _SIZES, "creativity": ["raw", "low", "medium", "high"], "seed": _SEED,
                   "image_style_references": {"min": 1, "max": krea_image.MAX_STYLE_REFERENCES}})
    return {
        "openai": {openai_image.MODEL: _model({"size": _SIZES, "quality": ["low", "medium", "high"]}), **tiers},
        "openai-codex": {model: tiers[model] for model in codex_image.IMAGE2_TIERS},
        "fal": {model: _fal(meta) for model, meta in FAL_MODELS.items()},
        "openrouter": {model: _openrouter(model) for model in openrouter_image.MODELS},
        "krea": dict.fromkeys(krea_image.MODEL_CATALOG, krea),
        "xai": {model: _xai(meta) for model, meta in xai_image.MODEL_CATALOG.items()},
        "deepinfra": {"*": _model({"size": sorted(deepinfra_image.SIZES.values(), key=_SIZES.index)})},
    }


def local(protocol: str) -> dict[str, Any]:
    """The settings of a service on this computer: ``comfyui`` or ``openai_images``."""
    side = {"min": 64, "max": 1024, "step": 64}
    if protocol != "comfyui":
        return _model({"width": side, "height": side})
    drawn: dict[str, Control] = {"steps": {"min": 1, "max": 40}, "seed": _SEED, "upscale": [2]}
    return _model({"width": side, "height": side, **drawn}, {"strength": {"min": 1, "max": 100}, **drawn})
