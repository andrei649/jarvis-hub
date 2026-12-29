"""model_facts.py — what this hub knows of one model before it is chosen (H377, H364).

Price, context, images, tools and reasoning efforts, with no provider asked. :func:`about` is what
Nerva itself declares; :func:`facts` adds the model list on this hub (:mod:`model_catalog`): for
what Nerva has not recorded, and for the context size and the price as a turn uses them (H369).
What nobody has recorded is ``None`` ("unknown"), never a zero or a "no": an owner who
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
    from . import model_catalog, nous_portal
    from .cost_estimator import price_record

    if provider == nous_portal.PROVIDER:            # H385: what the account's own list said when it was chosen
        row = nous_portal.chosen()
        if row is None or row["id"] != model:
            return about(provider, model)
        return {"context_tokens": row["context"] or 0, "vision": None, "tools": None, "efforts": None,
                "input_usd": row["input"], "output_usd": row["output"],
                "price_checked": row["checked"] if row["input"] is not None else None}
    own, listed = about(provider, model), model_catalog.about(provider, model)
    if own is None or listed is None:
        return own
    out = {**listed, **{key: value for key, value in own.items() if value is not None}}
    out["context_tokens"] = model_catalog.window(provider, model) or own["context_tokens"]
    if own["efforts"] is None and listed["reasoning"] and not listed["efforts"]:
        out["efforts"] = None                       # it reasons, and the list names no levels
    row = price_record(provider, model)
    if row is not None:
        out["long_prices"] = model_catalog.long_price_view(row["long_prices"])
        out["input_usd"], out["output_usd"], out["price_checked"] = row["input"], row["output"], row["checked"]
    elif own["input_usd"] is None:
        # The list writes 0 for a subscription plan or a trial too; only ":free" says it is free.
        free = str(model).endswith(":free") and listed["input_usd"] == listed["output_usd"] == 0
        out["input_usd"], out["output_usd"] = (0.0, 0.0) if free else (None, None)
        out["price_checked"] = model_catalog.current().read_at(provider)[:10] if free else None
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
