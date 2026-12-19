"""provider_routing.py — H583: which upstream provider may serve an OpenRouter request.

OpenRouter is an aggregator: one model id is served by several upstream providers,
and by default OpenRouter picks among them on its own. Six knobs steer that pick,
and they travel as one ``provider`` object in the request body:

* ``sort`` — rank the candidates by ``price``, ``throughput`` or ``latency``;
* ``only`` — a whitelist of provider slugs, everything else is excluded;
* ``ignore`` — a blacklist of provider slugs;
* ``order`` — an explicit priority; providers not listed remain as fallbacks;
* ``require_parameters`` — refuse a provider that would silently drop a request
  parameter (the tool schema, temperature, …);
* ``data_collection`` — ``deny`` routes only to providers that do not store or train
  on prompts, ``allow`` lets any provider serve.

The last two are privacy and correctness controls rather than tuning: a product
that measures its %-local should not, the one time it does route to the cloud, land
the prompt on a provider that trains on it. ``data_collection`` is therefore seeded
``deny`` in the ``llm`` settings (``openrouter_*`` rows beside ``compatible_provider``)
and an owner opts in to ``allow``. The object goes to OpenRouter only — an arbitrary
OpenAI-compatible server does not know it — and falsy knobs are omitted so
OpenRouter's own defaults apply to them.

Pure module (no I/O, no httpx): ``settings_db`` imports the slug check from here to
refuse a bad write with a 422, and ``OpenRouterBackend`` rebuilds the object from
the settings rows before every request (and once at construction, to refuse a bad
stored value up front), so an owner's change governs the next request. An invalid
value raises :class:`ProviderRoutingInvalid` instead of being dropped, because
dropping an ``only`` or ``ignore`` entry would *widen* the set of providers the
owner allowed; the backend then sends nothing. The same holds for a constraint this
module does not implement (OpenRouter's ``zdr``, ``allow_fallbacks``, ``max_price``,
``quantizations``, a misspelt knob): :func:`provider_block_from` refuses it by name
rather than send the request without it or pass it on unchecked, and for a settings
row that cannot be read or holds an empty value: :func:`provider_routing_from_settings`
refuses it rather than put the row's default in its place.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

SORTS = ("price", "throughput", "latency")
DATA_COLLECTION = ("deny", "allow")
DEFAULT_DATA_COLLECTION = "deny"
SLUG_LISTS = ("only", "ignore", "order")
MAX_SLUGS = 32
# OpenRouter's lower-case provider slugs, with the ``/``-qualified variants it also
# accepts (``deepinfra/turbo``). Anything else — spaces, quotes, ``;`` — is not a slug.
SLUG = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,63}$")

# llm settings key → knob. The rows themselves are declared in settings_db.DEFAULTS.
SETTINGS_KEYS = {
    "sort": "openrouter_sort",
    "only": "openrouter_only",
    "ignore": "openrouter_ignore",
    "order": "openrouter_order",
    "require_parameters": "openrouter_require_parameters",
    "data_collection": "openrouter_data_collection",
}


class ProviderRoutingInvalid(ValueError):
    """A provider-routing knob holds a value OpenRouter would not understand."""


def _as_list(value: Any) -> list:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return list(value)
    raise ProviderRoutingInvalid(f"expected a list of provider slugs, got {type(value).__name__}")


def invalid_slugs(values: Iterable[Any]) -> list[str]:
    """The entries of *values* that are not provider slugs (case-insensitive)."""
    bad = []
    for value in values:
        if not isinstance(value, str) or not SLUG.match(value.strip().lower()):
            bad.append(repr(value)[:40])
    return bad


def _slugs(name: str, value: Any) -> list[str]:
    items = _as_list(value)
    bad = invalid_slugs(items)
    if bad:
        raise ProviderRoutingInvalid(f"{name}: not a provider slug: {', '.join(bad)}")
    out: list[str] = []
    for item in items:
        slug = item.strip().lower()
        if slug not in out:
            out.append(slug)
    if len(out) > MAX_SLUGS:
        raise ProviderRoutingInvalid(f"{name}: more than {MAX_SLUGS} provider slugs")
    return out


def slug_list_problem(name: str, values: Any) -> str:
    """``""`` when *values* is a usable slug list for knob *name*, else the reason.

    The settings write path calls this so a list the backend would refuse is
    refused at the 422 instead of disabling the route later.
    """
    try:
        _slugs(name, values)
    except ProviderRoutingInvalid as exc:
        return str(exc)
    return ""


def build_provider_block(
    *,
    sort: Any = "",
    only: Any = (),
    ignore: Any = (),
    order: Any = (),
    require_parameters: Any = False,
    data_collection: Any = "",
) -> dict[str, Any] | None:
    """OpenRouter's ``provider`` object from the six knobs, or ``None`` when all are unset.

    Validates every knob and raises :class:`ProviderRoutingInvalid` on the first bad
    one. Slugs are lower-cased and de-duplicated in order; ``require_parameters`` is
    sent only as a literal ``True``; empty knobs are left out.
    """
    block: dict[str, Any] = {}
    if sort not in ("", None):
        if not isinstance(sort, str) or sort.strip().lower() not in SORTS:
            raise ProviderRoutingInvalid(f"sort: {sort!r} is not one of {SORTS}")
        block["sort"] = sort.strip().lower()
    for name, value in (("only", only), ("ignore", ignore), ("order", order)):
        slugs = _slugs(name, value)
        if slugs:
            block[name] = slugs
    if not isinstance(require_parameters, bool):
        raise ProviderRoutingInvalid("require_parameters: expected a boolean")
    if require_parameters:
        block["require_parameters"] = True
    if data_collection not in ("", None):
        if not isinstance(data_collection, str) or data_collection.strip().lower() not in DATA_COLLECTION:
            raise ProviderRoutingInvalid(
                f"data_collection: {data_collection!r} is not one of {DATA_COLLECTION}")
        block["data_collection"] = data_collection.strip().lower()
    return block or None


def provider_block_from(knobs: Any) -> dict[str, Any] | None:
    """:func:`build_provider_block` over a mapping of knobs, ``None`` for none.

    A constraint that is not one of the six knobs raises :class:`ProviderRoutingInvalid`
    naming it, before anything is sent.
    """
    if knobs is None or isinstance(knobs, Mapping) and not knobs:
        return None
    if not isinstance(knobs, Mapping):
        raise ProviderRoutingInvalid(
            f"expected a mapping of provider-routing constraints, got {type(knobs).__name__}")
    unsupported = sorted(repr(name)[:40] for name in knobs if name not in SETTINGS_KEYS)
    if unsupported:
        raise ProviderRoutingInvalid(
            f"unsupported provider-routing constraint {', '.join(unsupported)} "
            f"(supported: {', '.join(SETTINGS_KEYS)})")
    return build_provider_block(**knobs)


def provider_routing_from_settings(read: Callable[[str, Any], Any]) -> dict[str, Any]:
    """The six knobs from the ``llm`` settings rows, via ``read(key, default)``.

    *read* answers *default* for a row that is not stored. A stored value is passed on
    as stored for :func:`build_provider_block` to judge, never replaced by the row's
    default: a stored ``false`` in place of an ``only`` list would otherwise drop the
    owner's allow-list, and an empty ``data_collection`` would leave OpenRouter's own
    ``allow`` in force. An empty value (``None``, or ``""`` anywhere but ``sort``), a
    value that does not validate and a read that fails raise
    :class:`ProviderRoutingInvalid` naming the row, so the request is refused.
    """
    defaults = {"sort": "", "only": [], "ignore": [], "order": [],
                "require_parameters": False, "data_collection": DEFAULT_DATA_COLLECTION}
    knobs: dict[str, Any] = {}
    for name, key in SETTINGS_KEYS.items():
        try:
            value = read(key, defaults[name])
        except Exception as exc:
            raise ProviderRoutingInvalid(
                f"llm.{key}: the stored value cannot be read ({type(exc).__name__})") from exc
        if value is None or (value == "" and name != "sort"):
            raise ProviderRoutingInvalid(f"llm.{key}: the stored value is empty")
        try:
            build_provider_block(**{name: value})   # each knob is judged on its own
        except ProviderRoutingInvalid as exc:
            raise ProviderRoutingInvalid(f"llm.{key}: {exc}") from None
        knobs[name] = value
    return knobs
