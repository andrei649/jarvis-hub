"""model_facts.py — what this hub knows of one model before it is chosen (H377, H364).

Price, context, images, tools and reasoning efforts, with no provider asked. :func:`about` is what
Nerva itself declares and works with; :func:`facts` adds, for what Nerva has not recorded, the
model list on this hub (:mod:`model_catalog`). What nobody has recorded is ``None`` ("unknown"),
never a zero or a "no": an owner who reads "$0" or "no images" would choose by it.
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
    """What Nerva declares of a cloud model; None for a provider nobody declared."""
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


def facts(provider: str, model: str) -> dict | None:
    """What a list shows beside a cloud model: :func:`about`, and what the hub's model list says
    where that is unknown. ``price_checked`` is the day of the price that is shown."""
    from . import model_catalog

    own, listed = about(provider, model), model_catalog.about(provider, model)
    if own is None or listed is None:
        return own
    out = {**listed, **{key: value for key, value in own.items() if value is not None}}
    out["context_tokens"] = own["context_tokens"] or listed["context_tokens"]
    if own["efforts"] is None and listed["reasoning"] and not listed["efforts"]:
        out["efforts"] = None                       # it reasons, and the list names no levels
    if own["input_usd"] is None:
        prices = listed["input_usd"], listed["output_usd"]
        # The list writes 0 for a subscription plan or a trial too; only ":free" says it is free.
        known = None not in prices and (any(prices) or str(model).endswith(":free"))
        out["input_usd"], out["output_usd"] = prices if known else (None, None)
        out["price_checked"] = model_catalog.current().as_of[:10] if known else None
    return out


def offered(provider: str, current: str = "") -> tuple[str, ...]:
    """The models the settings let the owner choose at *provider* without typing a name, the one
    in use first. Where any ID may be typed: the declared ones, the hub's picks and the first of the
    account's own list (H359)."""
    from agents.core.settings_db import DEFAULTS

    from . import model_catalog
    from .providers import get_profile

    profile = get_profile(provider)
    choices = next((row.get("opts") for row in DEFAULTS
                    if (row["category"], row["key"]) == ("llm", profile.model_setting)), None)
    names = profile.closed_models or choices or model_catalog.offered(provider)
    return tuple(dict.fromkeys(name for name in (current, *names) if name))


def takes_any(provider: str) -> bool:
    """Whether the owner may type a model ID that :func:`offered` does not name."""
    from agents.core.settings_db import DEFAULTS

    from .providers import get_profile

    profile = get_profile(provider)
    return not profile.closed_models and not any(
        row.get("opts") for row in DEFAULTS if (row["category"], row["key"]) == ("llm", profile.model_setting))


def rows(provider: str, models, said: dict[str, dict] | None = None) -> list[dict]:
    """Each model with its facts and its data policy; what the provider itself said (*said*)
    goes before what this hub has recorded."""
    from .providers import get_profile

    profile = get_profile(provider)
    return [{"model": model, "data_policy": profile.data_policy_for(model)[0],
             "about": {**(facts(provider, model) or {}), **((said or {}).get(model) or {})}} for model in models]


__all__ = ["about", "facts", "offered", "price", "rows", "takes_any"]
