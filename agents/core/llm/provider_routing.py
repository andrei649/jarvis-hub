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
and an owner opts in to ``allow``. The object goes to OpenRouter only, which the address
decides as much as the profile (:func:`at_openrouter`) — an arbitrary OpenAI-compatible
server does not know it — and falsy knobs are omitted so OpenRouter's own defaults
apply to them. The Nous Portal decides the upstream provider itself and answers a
caller's routing object with HTTP 400 (Hermes ``plugins/model-providers/nous`` at
59b2aeef6c7a), so neither of its wires is ever sent one.

``settings_db`` imports the slug check from here to refuse a bad write with a 422, and
``OpenRouterBackend`` rebuilds the object from the settings rows before every request
(and once at construction, to refuse a bad stored value up front), so an owner's change
governs the next request. An invalid value raises :class:`ProviderRoutingInvalid`
instead of being dropped, because dropping an ``only`` or ``ignore`` entry would *widen*
the set of providers the owner allowed; the backend then sends nothing. The same holds
for a stored row that is empty in the wrong way (``null``, ``""`` where a list belongs)
and for a settings store that cannot be read: neither reads as "no constraint".
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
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


SETTINGS_PREFIX = "openrouter_"
# What OpenRouter's Image API takes in ``provider`` (its /images schema has no
# ``require_parameters``); chat completions take all six.
IMAGE_API_KNOBS = frozenset(SETTINGS_KEYS) - {"require_parameters"}


class ProviderRoutingInvalid(ValueError):
    """A provider-routing knob holds a value OpenRouter would not understand.

    ``row`` is the settings row to correct (``""``: the rows could not be read), ``why``
    what a person is told, without the value, and ``public_reply`` the same as an answer.
    The message, with the value, is for the log.
    """

    def __init__(self, message: str, *, row: str = "", way_out: str = "") -> None:
        super().__init__(message)
        self.row = row
        self.way_out = way_out

    @property
    def why(self) -> str:
        if not self.row:
            return ("the OpenRouter routing settings (llm.openrouter_…) cannot be read, so it is not "
                    "known which providers may serve")
        return self.way_out or (f"the OpenRouter routing setting {self.row} holds a value that cannot "
                                f"be used; correct it in Admin → Settings → {self.row}")

    @property
    def public_reply(self) -> str:
        from .base import NOTHING_SENT_PREFIX

        return f"{NOTHING_SENT_PREFIX} {self.why}."


def at_openrouter(url: object) -> bool:
    """Whether *url* is OpenRouter's own API, whatever the provider profile is called."""
    from .host_protocol import hostname_of  # settings_db imports this module: no httpx yet

    host = hostname_of(url)
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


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


def unsupported_setting_problem(key: str) -> str:
    """``""`` unless *key* is an ``llm.openrouter_*`` name Nerva has no knob for.

    OpenRouter has more constraints than these six (``allow_fallbacks``, ``zdr``,
    ``max_price``, …). A write of one is refused by name: accepting it without applying
    it would leave the owner believing in a limit that no request carries.
    """
    if not key.startswith(SETTINGS_PREFIX) or key in SETTINGS_KEYS.values():
        return ""
    hint = (f"; to allow no other provider, list the allowed ones in {SETTINGS_KEYS['only']}"
            if key == "openrouter_allow_fallbacks" else "")
    return (f"{key[:80]}: not a routing constraint Nerva can apply; it knows "
            f"{', '.join(SETTINGS_KEYS.values())}{hint}")


def stored_row(key: str, default: Any) -> Any:
    """One ``llm.openrouter_*`` row exactly as stored, *default* only when it is absent.

    Unlike ``settings_db.get_value`` this raises when the store cannot be read: a
    constraint that cannot be read is not a constraint that is not there.
    """
    from .. import settings_db

    try:
        found, value = settings_db.read_setting("llm", key)
        if not isinstance(found, bool):
            raise ValueError("invalid setting presence")
    except Exception as exc:
        raise ProviderRoutingInvalid(
            f"the llm.openrouter_* settings cannot be read ({type(exc).__name__})") from exc
    return value if found else default


def _no_value(name: str, value: Any) -> bool:
    """A stored value that would read as "unset" although nobody left the row unset."""
    if value is None:
        return True
    if name in SLUG_LISTS:
        return isinstance(value, str) and not _as_list(value)
    return name == "data_collection" and value == ""


def provider_routing_from_settings(read: Callable[[str, Any], Any]) -> dict[str, Any]:
    """The six knobs from the ``llm`` settings rows, via ``read(key, default)``.

    Raises :class:`ProviderRoutingInvalid`, naming the row, for the first one that is
    not usable as it is stored.
    """
    defaults = {"sort": "", "only": [], "ignore": [], "order": [], "require_parameters": False,
                "data_collection": DEFAULT_DATA_COLLECTION}
    knobs = {name: read(SETTINGS_KEYS[name], default) for name, default in defaults.items()}
    for name, value in knobs.items():
        row = f"llm.{SETTINGS_KEYS[name]}"
        if _no_value(name, value):
            raise ProviderRoutingInvalid(f"{row}: {value!r} is not a value", row=row)
        try:
            build_provider_block(**{name: value})
        except ProviderRoutingInvalid as exc:
            raise ProviderRoutingInvalid(f"{row}: {exc}", row=row) from exc
    return knobs


def stored_provider_routing() -> dict[str, Any]:
    """The owner's six knobs as they are stored now, read with one query: a turn asks for them
    while its route is chosen, and no change can fall between two of them."""
    from .. import settings_db

    try:
        rows = settings_db.read_settings("llm", SETTINGS_KEYS.values())
    except Exception as exc:
        raise ProviderRoutingInvalid(
            f"the llm.openrouter_* settings cannot be read ({type(exc).__name__})") from exc
    return provider_routing_from_settings(rows.get)


def reads_stored_rows(read: Callable) -> Callable:
    """Marks a ``read(key, default)`` that answers a routing knob with :func:`stored_row`."""
    read.reads_stored_rows = True
    return read


def provider_routing_now(read: Callable[[str, Any], Any]) -> dict[str, Any]:
    """The six knobs through *read*; with one query when *read* is the settings store itself."""
    if getattr(read, "reads_stored_rows", False):
        return stored_provider_routing()
    return provider_routing_from_settings(read)


def image_provider_block(surface: str) -> dict[str, Any]:
    """The ``provider`` object for an OpenRouter image request on *surface*.

    The Image API has no ``require_parameters``. With that setting on, the request is
    refused rather than sent without the promise the owner asked for.
    """
    knobs = stored_provider_routing()
    if surface != "chat" and knobs["require_parameters"]:
        row = f"llm.{SETTINGS_KEYS['require_parameters']}"
        raise ProviderRoutingInvalid(
            f"{row}: OpenRouter's Image API cannot apply it", row=row,
            way_out=(f"OpenRouter's Image API cannot apply {row}; choose an image model that OpenRouter "
                     f"serves through chat, or turn {row} off in Admin → Settings"))
    return build_provider_block(**knobs) or {}
