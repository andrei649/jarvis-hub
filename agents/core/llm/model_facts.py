"""model_facts.py — what this hub knows of one model before it is chosen (H377, H364).

Price, context, images, tools and reasoning efforts, from Nerva's own declarations: no provider
is asked. What nobody has recorded is ``None`` ("unknown"), never a zero or a "no": an owner who
reads "$0" or "no images" would choose by it.
"""
from __future__ import annotations


def price(provider: str, model: str) -> dict | None:
    """``{"input", "output"}`` list price in USD per million tokens at a cloud *provider*.

    The zero rows of the price table are models on the owner's own machine; the same model at a
    vendor is billed, so there the price is unknown. So is the price of a ``:free`` variant: the
    table knows only the paid model it is a variant of."""
    from .providers import get_profile
    from .selection_guards import price_of

    try:
        if "local" in get_profile(provider).capabilities:
            return None
    except KeyError:
        return None
    found = None if str(model).endswith(":free") else price_of(model)
    return found if found and (found["input"] or found["output"]) else None


def _context(model: str) -> int:
    from agents.core.context_compressor import CLOUD_WINDOWS

    name = str(model or "").strip().lower().rsplit("/", 1)[-1]
    family = max((f for f in CLOUD_WINDOWS if name.startswith(f)), key=len, default="")
    return CLOUD_WINDOWS[family] if family else 0


def about(provider: str, model: str) -> dict | None:
    """What a list shows beside a cloud model; None for a provider nobody declared."""
    from .cost_estimator import PRICES_VERIFIED
    from .provider_request import GEMINI_LEVELS
    from .providers import COMPATIBLE_MODEL, get_profile

    try:
        profile = get_profile(provider)
    except KeyError:
        return None
    # A provider that serves its own closed family says it for every model it has. One that
    # takes any model ID (OpenRouter, an adopted vendor) says nothing about a single model.
    own_family = bool(profile.closed_models) or profile.model_setting != COMPATIBLE_MODEL
    efforts = profile.supported_reasoning_efforts(model)
    if efforts is None and profile.backend_kind == "gemini":
        efforts = GEMINI_LEVELS.get(model)          # what the adapter itself reads
    cost = price(provider, model)
    return {
        "context_tokens": _context(model),
        "vision": profile.supports_vision if own_family else None,
        "tools": True if own_family else None,
        "efforts": None if efforts is None else list(efforts),
        "input_usd": cost["input"] if cost else None, "output_usd": cost["output"] if cost else None,
        "price_checked": PRICES_VERIFIED if cost else None,
    }


__all__ = ["about", "price"]
