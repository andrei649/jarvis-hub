"""The model catalog: what each declared provider serves, under which names (H359, H680).

The list ships with Nerva (``model_catalog.json``, taken from https://models.dev, MIT), so a
hub that has never been online resolves a name. It is refreshed when the owner asks
(:func:`refresh`), or once a day when they turn ``llm.model_catalog_refresh`` on
(:func:`refresh_when_due`; off as shipped). Either sends one GET for the public list and nothing
else, and never as part of a turn. A refreshed list is saved in the data folder and used while it
is newer than the one that shipped.

What "verified" means here, on every read and before a refreshed list is saved:

* the file's own SHA-256 matches its content, so a damaged copy is not used (this finds damage,
  it is not a signature);
* every row is checked field by field: a row of models.dev that does not fit is left out, and a
  file of ours with such a row is not used at all;
* a provider is joined only while the catalog names the host reviewed for it in
  ``catalog_identity.CATALOG_KEYS``. In a refresh, a provider that no longer does, or that lost
  most of its models, keeps the rows it had.

A name is resolved for one provider (:func:`resolve`): its exact model ID, the same model written
another way ("Claude Opus 5.5", "anthropic/claude-opus-5.5"), or a family ("opus", "qwen-max"),
which means its newest released model. When a name fits several models nothing is guessed:
:class:`AmbiguousModel` lists them. A name the catalog does not know is returned as typed, because
providers add models before any catalog does.

A turn reads two facts here, from memory or disk and only for the exact model at the provider that
serves it (H369): how much it reads at once (:func:`window`) and its list price
(``cost_estimator.price_row``). An old list keeps answering, marked stale: the size of a model hardly
ever changes, and an old dated price says more than none.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from .catalog_identity import CATALOG_KEYS, PICKS, provider_id

logger = logging.getLogger("jarvis.llm.model_catalog")

SCHEMA = 1
SOURCE = "https://models.dev/api.json"
BUNDLED = Path(__file__).with_name("model_catalog.json")
MAX_FILE = 8 * 1024 * 1024
MAX_MODELS = 2000                    # of one provider
REFRESH_SECONDS = 45.0
#: How often the list is read by itself, once the owner turned that on.
AUTO_SETTING = "llm.model_catalog_refresh"
AUTO_HOURS = 24.0
RETRY_SECONDS = 6 * 3600.0           # after a read that failed
#: Past this age, or with a date in the future, the owner is told that the list may be out of date.
STALE_DAYS = 30
#: A refresh that leaves a provider with less than this part of its models keeps the old rows.
KEEP_BELOW = 0.5
#: No vendor in the list starts a higher price for long requests below this many tokens. Up to here a
#: row that does not say where its higher price starts still has a price; above it, none.
FLAT_UP_TO = 32_000
MAX_TIERS = 8
MAX_CANDIDATES = 8
MAX_FOUND = 20
EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
STATUSES = ("", "alpha", "beta", "deprecated")
_ID = re.compile(r"[\x21-\x7e]{1,256}")
_DAY = re.compile(r"20\d\d-[01]\d-[0-3]\d")
_DATED = re.compile(r"-20\d{6}$")
_VERSION = re.compile(r"[a-z]?(\d+)")          # 5, v4, k3

_lock = threading.Lock()
_loaded: tuple[tuple, Catalog] | None = None
_wait_until = 0.0                    # monotonic: no read by itself before this


class CatalogInvalid(ValueError):
    """The bytes are not a catalog this build can use."""


class AmbiguousModel(ValueError):
    """The name fits several models of the provider; ``candidates`` are their exact IDs."""

    def __init__(self, typed: str, candidates: Iterable[str]):
        self.typed, self.candidates = typed, tuple(candidates)[:MAX_CANDIDATES]
        super().__init__(f"{typed[:80]} fits several models here: {', '.join(self.candidates)}. Name one of them")


@dataclass(frozen=True, slots=True)
class Model:
    """One model as one provider serves it. ``canonical`` names it across providers."""

    id: str
    name: str
    canonical: str
    family: str
    released: str
    status: str
    context: int
    output: int
    vision: bool
    tools: bool
    reasoning: bool
    efforts: tuple[str, ...]
    input_usd: float | None
    output_usd: float | None
    cached_usd: float | None = None          # a prompt token that was read from the vendor's cache
    prompt_limit: int = 0                    # less than ``context`` where the vendor caps the prompt alone
    #: ``(prompt tokens, input, output, cached)``: the whole request costs this once its prompt is above
    #: that size. ``()``: one price for every size; None: nobody knows where a higher one starts.
    long_prices: tuple[tuple[int, float, float, float | None], ...] | None = None

    @property
    def reads(self) -> int:
        """How many tokens one request may bring, or 0 when the list does not say."""
        return min(filter(None, (self.context, self.prompt_limit)), default=0)

    @property
    def group(self) -> str:
        """The same for one model at every provider and under its dated name."""
        lab, _, tail = self.canonical.rpartition("/")
        return f"{lab}/{_DATED.sub('', spelled(tail))}"

    @property
    def variant(self) -> bool:
        return ":" in self.id

    def about(self) -> dict:
        """What a list shows beside the ID."""
        return {
            "name": self.name, "family": self.family, "released": self.released,
            "retired": self.status == "deprecated", "preview": self.status in ("alpha", "beta"),
            "context_tokens": self.context, "output_tokens": self.output, "vision": self.vision,
            "tools": self.tools, "reasoning": self.reasoning, "efforts": list(self.efforts),
            "input_usd": self.input_usd, "output_usd": self.output_usd,
            "long_prices": long_price_view(self.long_prices),
        }


def long_price_view(tiers: Iterable[tuple] | None) -> list[dict]:
    """The higher prices for long requests, as a list or a guard says them."""
    return [{"above_tokens": above, "input_usd": paid_in, "output_usd": paid_out}
            for above, paid_in, paid_out, _cached in tiers or ()]


@dataclass(frozen=True, slots=True)
class Catalog:
    as_of: str                       # when models.dev was read, UTC
    origin: str                      # "shipped" or "refreshed"
    providers: dict[str, tuple[Model, ...]]
    problem: str = ""                # why a saved copy is not the one in use
    kept: dict[str, str] = field(default_factory=dict)       # provider → the older day its rows are from
    shipped_as_of: str = ""          # the date of the list that came with Nerva

    def read_at(self, provider: str) -> str:
        """When the rows of *provider* were read from models.dev."""
        return self.kept.get(provider, self.as_of)

    def models(self, provider: str) -> tuple[Model, ...]:
        return self.providers.get(provider, ())

    def get(self, provider: str, model: str) -> Model | None:
        return next((row for row in self.models(provider) if row.id == model), None)


def spelled(text: object) -> str:
    """One spelling for a model name: lower case, with ``-`` for dots, spaces and ``_``."""
    return re.sub(r"[\s._]+", "-", str(text or "").strip().lower()).strip("-")


# ── reading models.dev, and our own file ─────────────────────────────────────

def _words(value: object, limit: int) -> str:
    return value.strip() if type(value) is str and value.isprintable() and len(value) <= limit else ""


def _count(value: object) -> int:
    return value if type(value) is int and 0 <= value <= 1_000_000_000 else 0


def _price(value: object) -> float | None:
    return float(value) if type(value) in (int, float) and 0 <= value <= 100_000 else None


def _tier(above: object, *prices: object) -> tuple[int, float, float, float | None] | None:
    paid_in, paid_out, cached = map(_price, prices)
    if not _count(above) or paid_in is None or paid_out is None or not (paid_in or paid_out):
        return None
    return above, paid_in, paid_out, cached


def _in_order(tiers: list) -> tuple | None:
    """*tiers* from the smallest size up, or None when one of them says nothing usable."""
    if len(tiers) > MAX_TIERS or None in tiers or len({tier[0] for tier in tiers}) != len(tiers):
        return None
    return tuple(sorted(tiers))


def _long_prices(cost: dict) -> tuple | None:
    """Where a vendor asks more for a long request. One that is there and cannot be read makes the
    price above :data:`FLAT_UP_TO` unknown; it is never left out without a word."""
    rows = cost.get("tiers")
    if not rows and cost.get("context_over_200k") is not None:
        over = cost["context_over_200k"]
        rows = [{**over, "tier": {"type": "context", "size": 200_000}}] if type(over) is dict else None
    elif rows is None:
        rows = []
    if type(rows) is not list:
        return None
    tiers = []
    for row in rows:
        start = row.get("tier") if type(row) is dict else None
        size = start.get("size") if type(start) is dict and start.get("type") == "context" else None
        # Some rows give the last size at the lower price, others the first one at the higher.
        size = size - 1 if type(size) is int and size % 1000 == 1 else size
        tiers.append(_tier(size, row.get("input"), row.get("output"), row.get("cache_read")) if size else None)
    return _in_order(tiers)


def _entry(key: str, model: object, entry: object) -> Model | None:
    """One models.dev row, or None when it is malformed or does not answer in text."""
    if type(model) is not str or not _ID.fullmatch(model) or type(entry) is not dict:
        return None
    modalities = entry.get("modalities")
    said = modalities.get("output") if type(modalities) is dict else None
    reads = modalities.get("input") if type(modalities) is dict else None
    released, status = entry.get("release_date"), entry.get("status") or ""
    if (type(said) is not list or "text" not in said or type(reads) is not list
            or entry.get("type", "chat") not in ("chat", None)
            or type(released) is not str or not _DAY.fullmatch(released) or status not in STATUSES):
        return None
    limit = entry.get("limit") if type(entry.get("limit")) is dict else {}
    cost = entry.get("cost") if type(entry.get("cost")) is dict else {}
    options = entry.get("reasoning_options")
    levels = {level for option in (options if type(options) is list else [])
              if type(option) is dict and option.get("type") == "effort" and type(option.get("values")) is list
              for level in option["values"] if type(level) is str}
    canonical = entry.get("canonical_model_id")
    if type(canonical) is not str or not _ID.fullmatch(canonical) or "/" not in canonical:
        # A lab's own entry has none, and a gateway's ID already names the lab.
        canonical = model if "/" in model else f"{key}/{model}"
    return Model(
        id=model, name=_words(entry.get("name"), 200) or model, canonical=canonical,
        family=_words(entry.get("family"), 80), released=released, status=status,
        context=_count(limit.get("context")), output=_count(limit.get("output")),
        vision="image" in reads, tools=entry.get("tool_call") is True, reasoning=entry.get("reasoning") is True,
        efforts=tuple(level for level in EFFORTS if level in levels),
        input_usd=_price(cost.get("input")), output_usd=_price(cost.get("output")),
        cached_usd=_price(cost.get("cache_read")), prompt_limit=_count(limit.get("input")),
        long_prices=_long_prices(cost))


def _hosts_agree(provider: str, row: dict) -> bool:
    from .providers import get_profile

    reviewed = CATALOG_KEYS[provider][1]
    if reviewed is None:
        reviewed = urlsplit(get_profile(provider).default_base_url or "").hostname or ""
    named = row.get("api")
    if named in (None, ""):
        return reviewed == ""
    try:
        parts = urlsplit(named) if type(named) is str else None
        return parts is not None and parts.scheme == "https" and bool(reviewed) and parts.hostname == reviewed
    except ValueError:
        return False


def read_public(payload: object) -> dict[str, tuple[Model, ...]]:
    """The declared providers' models out of a models.dev document. A provider it does not have,
    or has at another host than the reviewed one, is left out."""
    if type(payload) is not dict:
        raise CatalogInvalid("the public list is not an object")
    found: dict[str, tuple[Model, ...]] = {}
    for provider, (key, _host) in CATALOG_KEYS.items():
        row = payload.get(key)
        if type(row) is not dict or type(row.get("models")) is not dict or not _hosts_agree(provider, row):
            continue
        models = [m for name, entry in list(row["models"].items())[:MAX_MODELS]
                  if (m := _entry(key, name, entry)) is not None]
        if models:
            found[provider] = tuple(sorted(models, key=lambda m: m.id))
    return found


def _row(model: Model) -> list:
    flags = "".join(mark for mark, on in (("v", model.vision), ("t", model.tools), ("r", model.reasoning)) if on)
    return [model.id, model.name, model.canonical, model.family, model.released, model.status, model.context,
            model.output, flags, ",".join(model.efforts), model.input_usd, model.output_usd,
            model.cached_usd, model.prompt_limit,
            None if model.long_prices is None else [list(tier) for tier in model.long_prices]]


def _digest(as_of: str, providers: dict[str, list], kept: dict[str, str] | None = None) -> str:
    text = json.dumps([SCHEMA, as_of, providers, *([kept] if kept else [])], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def dump(as_of: str, providers: dict[str, tuple[Model, ...]], kept: dict[str, str] | None = None) -> bytes:
    """The file :func:`parse` reads: one model a line, so that a change can be reviewed. *kept*
    has the older date of each provider whose rows were not read this time."""
    rows = {provider: [_row(model) for model in models] for provider, models in sorted(providers.items())}
    head = {"schema": SCHEMA, "source": SOURCE, "license": "MIT, models.dev (github.com/sst/models.dev)",
            "as_of": as_of, **({"kept": kept} if kept else {}), "sha256": _digest(as_of, rows, kept)}
    def line(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    lines = [f"{line(key)}:{line(value)}," for key, value in head.items()] + ['"providers":{']
    for index, (provider, models) in enumerate(rows.items()):
        lines += [f"{line(provider)}:[", ",\n".join(map(line, models)), "]" + ("," if index < len(rows) - 1 else "")]
    return ("{" + "\n".join(lines) + "\n}}\n").encode("utf-8")


def _saved_model(raw: object) -> Model:
    # A list saved before H369 says nothing of the cached price, the prompt limit and long requests.
    raw = [*raw, None, 0, None] if type(raw) is list and len(raw) == 12 else raw
    if type(raw) is not list or len(raw) != 15:
        raise CatalogInvalid("a row has another shape")
    said = raw[14]
    long_prices = (_in_order([_tier(*tier) if type(tier) is list and len(tier) == 4 else None for tier in said])
                   if type(said) is list else None)
    texts, (context, output), (flags, efforts) = raw[:6], raw[6:8], raw[8:10]
    prices, prompt_limit = raw[10:13], raw[13]
    levels = tuple(filter(None, efforts.split(","))) if type(efforts) is str else ("?",)
    if (any(type(value) is not str for value in (*texts, flags)) or not _ID.fullmatch(raw[0])
            or not _DAY.fullmatch(raw[4]) or raw[5] not in STATUSES or not set(flags) <= set("vtr")
            or not set(levels) <= set(EFFORTS)
            or any(type(size) is not int or _count(size) != size for size in (context, output, prompt_limit))
            or any(price is not None and _price(price) is None for price in prices)
            or (long_prices is None) != (said is None)):
        raise CatalogInvalid("a row has a value out of range")
    return Model(*texts, context, output, "v" in flags, "t" in flags, "r" in flags, levels, *map(_price, prices),
                 prompt_limit, long_prices)


def parse(data: bytes, origin: str) -> Catalog:
    """A catalog file, or :class:`CatalogInvalid`. Never half of one."""
    if len(data) > MAX_FILE:
        raise CatalogInvalid("the file is too large")
    try:
        body = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise CatalogInvalid("the file is not JSON") from exc
    if type(body) is not dict or body.get("schema") != SCHEMA or type(body.get("providers")) is not dict:
        raise CatalogInvalid("the file has another shape")
    as_of, rows, kept = body.get("as_of"), body["providers"], body.get("kept", {})
    try:
        dates = [as_of, *kept.values()] if type(kept) is dict else [None]
        if any(type(date) is not str or datetime.fromisoformat(date).tzinfo is None for date in dates):
            raise CatalogInvalid("the file has no date")
        if body.get("sha256") != _digest(as_of, rows, kept):
            raise CatalogInvalid("the file is damaged: its checksum does not match")
    except (TypeError, ValueError) as exc:
        raise exc if isinstance(exc, CatalogInvalid) else CatalogInvalid("the file has no date") from exc
    if any(type(models) is not list for models in rows.values()):
        raise CatalogInvalid("the file has another shape")
    return Catalog(as_of, origin, {provider: tuple(map(_saved_model, models))
                                   for provider, models in rows.items() if provider in CATALOG_KEYS}, kept=kept)


# ── the one in use ───────────────────────────────────────────────────────────

def _saved_path() -> Path:
    from agents.core.paths import data_path

    return Path(data_path("cache", "model_catalog.json"))


def _stamp(path: Path) -> tuple:
    try:
        state = path.stat()
        return str(path), state.st_mtime_ns, state.st_size
    except OSError:
        return str(path), 0, 0


def current() -> Catalog:
    """The newest usable list: the one the owner refreshed, else the one that shipped. No network."""
    global _loaded
    saved = _saved_path()
    stamp = (_stamp(BUNDLED), _stamp(saved))
    with _lock:
        if _loaded is not None and _loaded[0] == stamp:
            return _loaded[1]
    shipped, refreshed, problem = Catalog("", "shipped", {}), None, ""
    try:
        shipped = parse(BUNDLED.read_bytes(), "shipped")
    except (OSError, CatalogInvalid) as exc:
        problem = "the list that came with Nerva cannot be read"
        logger.error("model catalog: %s (%s)", problem, exc)
    if stamp[1][1]:
        try:
            refreshed = parse(saved.read_bytes(), "refreshed")
        except (OSError, CatalogInvalid) as exc:
            problem = f"the refreshed list cannot be used: {exc}" if isinstance(exc, CatalogInvalid) else (
                "the refreshed list cannot be read")
            logger.warning("model catalog: %s", problem)
    if refreshed is not None and (not shipped.as_of or datetime.fromisoformat(refreshed.as_of)
                                  > datetime.fromisoformat(shipped.as_of)):
        providers, kept = dict(refreshed.providers), dict(refreshed.kept)
        for provider, models in shipped.providers.items():
            # One that the download does not have, or whose rows it kept from an older read.
            if provider not in providers or (datetime.fromisoformat(refreshed.read_at(provider))
                                             < datetime.fromisoformat(shipped.as_of)):
                providers[provider], kept[provider] = models, shipped.as_of
        chosen = replace(refreshed, providers=providers, kept=kept)
    else:
        chosen = shipped
    chosen = replace(chosen, problem=problem, shipped_as_of=shipped.as_of)
    with _lock:
        _loaded = (stamp, chosen)
    return chosen


def merged(fresh: dict[str, tuple[Model, ...]], held: Catalog) -> tuple[dict[str, tuple[Model, ...]], list[str]]:
    """*fresh*, with the held rows of every provider that it lost or cut by more than half."""
    out, kept = dict(fresh), []
    for provider, models in held.providers.items():
        if len(out.get(provider, ())) < KEEP_BELOW * len(models):
            out[provider] = models
            kept.append(provider)
    return out, sorted(kept)


def _store(payload: object, now: str) -> dict:
    fresh = read_public(payload)
    if not fresh:
        raise CatalogInvalid("it names none of Nerva's providers")
    held = current()
    providers, kept = merged(fresh, held)
    from agents.core.persistence.private_file import atomic_private_write

    path = _saved_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = dump(now, providers, {provider: held.read_at(provider) for provider in kept})
    atomic_private_write(path, lambda stage: stage.write_bytes(data))
    return {"kept": kept}


async def refresh() -> dict:
    """Read the public list once, because the owner asked. ``ok`` is False when nothing changed,
    and ``detail`` says why; the list in use stays."""
    import asyncio

    from .vision_catalog import fetch_payload

    shipped = (await asyncio.to_thread(current)).shipped_as_of
    if shipped and _now() < datetime.fromisoformat(shipped):
        # A list dated before the shipped one is never used, so there is nothing to read it for.
        return {"ok": False, "detail": f"This computer's clock says {_now():%Y-%m-%d %H:%M} UTC, which is before the "
                f"list that came with Nerva was made ({shipped[:10]}). Set the clock, then read the list again. "
                "The list you have stays in use."}
    payload = await fetch_payload(timeout=REFRESH_SECONDS)
    if payload is None:
        return {"ok": False, "detail": "models.dev did not send its list. The list you have stays in use."}
    try:
        done = await asyncio.to_thread(_store, payload, _now().isoformat(timespec="seconds"))
    except CatalogInvalid as exc:
        return {"ok": False, "detail": f"The list from models.dev was not used: {exc}. The list you have stays in use."}
    except OSError:
        logger.warning("model catalog: the refreshed list could not be saved", exc_info=True)
        return {"ok": False, "detail": "The refreshed list could not be saved. The list you have stays in use."}
    return {"ok": True, "detail": "", **done}


def _now() -> datetime:
    return datetime.now(UTC)


def age_days(held: Catalog) -> float | None:
    """How old the list is by this machine's clock; negative when its date is in the future."""
    if not held.as_of:
        return None
    return (_now() - datetime.fromisoformat(held.as_of)).total_seconds() / 86400


def _due(held: Catalog) -> bool:
    age = age_days(held)
    return age is None or not -AUTO_HOURS / 24 <= age < AUTO_HOURS / 24


async def refresh_when_due() -> dict:
    """The daily read, for the hub's scheduler. The caller has checked :data:`AUTO_SETTING`."""
    global _wait_until
    import asyncio

    if not _due(await asyncio.to_thread(current)):
        return {"skipped": True, "reason": "fresh"}
    if time.monotonic() < _wait_until:
        return {"skipped": True, "reason": "waiting"}
    _wait_until = time.monotonic() + RETRY_SECONDS
    done = await refresh()
    if done["ok"]:
        # Also by a clock nobody can set: whatever the dates say, one read a day is enough.
        _wait_until = time.monotonic() + AUTO_HOURS * 3600
        logger.info("model catalog: read again from models.dev")
    else:
        logger.warning("model catalog: %s", done["detail"])
    return done


# ── what a turn reads ────────────────────────────────────────────────────────

def row(provider: str, model: object) -> Model | None:
    """The list's own row for this exact model at *provider*, or None: also for a provider the owner
    pointed at another server, whose models no list knows."""
    if provider not in CATALOG_KEYS or type(model) is not str:
        return None
    found = current().get(provider, model)
    return found if found is not None and at_home(provider) else None


def window(provider: str, model: object) -> int | None:
    """How many tokens this model reads at once, or None when the list does not say."""
    if provider == "nous-portal":                  # H385: the account's own list
        from .nous_portal import chosen

        own = chosen()
        return own["context"] if own is not None and own["id"] == model else None
    found = row(provider, model)
    # Under 1,000 is a placeholder in a public list, not a model that holds a conversation.
    return found.reads if found is not None and found.reads >= 1000 else None


# ── names ────────────────────────────────────────────────────────────────────

def _best(rows: list[Model]) -> Model:
    """Of one model's IDs at a provider: no ``:variant``, no "latest", no date, then the shortest."""
    return min(rows, key=lambda m: (m.variant, "latest" in m.id, bool(_DATED.search(m.id)), len(m.id), m.id))


def _plain_version(model: Model) -> tuple[int, ...] | None:
    """The version in a family's ordinary model ("claude-opus-5-5" → 5, 5), or None for one that
    is something else as well ("…-fast", "…-latest", "…-preview")."""
    family = set(spelled(model.family).split("-"))
    numbers = []
    for word in _DATED.sub("", spelled(model.canonical.rpartition("/")[2])).split("-"):
        word = re.sub(r"^([a-z]+)(?=\d)", lambda m: "" if m[1] in family else m[1], word)
        if word in family or word == "":
            continue
        version = _VERSION.fullmatch(word)
        if version is None:
            return None
        numbers.append(int(version[1]))
    return tuple(numbers) if numbers else None


def _newest(rows: list[Model], family: str, statuses: Collection[str]) -> Model | None:
    ordinary = [(m.released, version, m) for m in rows if m.family == family and m.status in statuses
                and not m.variant and (version := _plain_version(m)) is not None]
    if not ordinary:
        return None
    newest = max(ordinary, key=lambda row: row[:2])
    return _best([m for _day, _version, m in ordinary if m.group == newest[2].group])


def _alias(rows: list[Model], typed: str, statuses: Collection[str]) -> str | None:
    key = spelled(typed)
    if not key:
        return None
    if len(same := [m for m in rows if m.id.lower() == typed.lower()]) == 1:
        return same[0].id
    named: dict[str, list[Model]] = {}
    for m in rows:
        if key in {spelled(m.id), spelled(m.id.rpartition("/")[2]), spelled(m.canonical), m.group,
                   spelled(m.canonical.rpartition("/")[2]), spelled(m.name.removesuffix("(latest)"))}:
            named.setdefault(m.group, []).append(m)
    if named:
        found = [_best(models).id for models in named.values()]
    else:
        word = key.removesuffix("-latest")
        families = {m.family for m in rows if m.family}
        exact = {f for f in families if spelled(f) == word}
        wanted = exact or {f for f in families if spelled(f).endswith(f"-{word}")}
        found = [m.id for f in sorted(wanted) if (m := _newest(rows, f, statuses)) is not None]
    if len(found) > 1:
        raise AmbiguousModel(typed, sorted(found))
    return found[0] if found else None


def resolve(provider: str, typed: str, *, allowed: Collection[str] | None = None) -> str:
    """The exact model ID *typed* means at *provider* (a declared id), or *typed* as it is when
    the catalog does not know it. *allowed*: the only models the hub sends there, when it is
    limited to some. Raises :class:`AmbiguousModel`; never asks the network."""
    typed = str(typed or "").strip()
    rows = list(current().models(provider))
    # An ID means itself, also one the hub does not send: that is refused, not replaced.
    if not typed or any(m.id == typed for m in rows):
        return typed
    if allowed is not None:
        if typed in allowed:
            return typed
        rows = [m for m in rows if m.id in allowed]
    # A retired model answers to its family's name only where the hub sends nothing newer.
    return _alias(rows, typed, ("",) if allowed is None else ("", "deprecated")) or typed


def allowed_models(provider: str) -> tuple[str, ...] | None:
    """The only models the hub's settings take for *provider*, or None when any ID may be typed."""
    from .fallback_settings import fixed_models

    if provider == "gemini":
        from agents.core.settings_db import DEFAULTS

        return tuple(next(row["opts"] for row in DEFAULTS
                          if (row["category"], row["key"]) == ("llm", "gemini_model")))
    return fixed_models(provider)


def at_home(provider: str) -> bool:
    """Whether the hub reaches *provider* at its own address. One that the owner pointed at
    another server has that server's models, which no catalog knows."""
    from .host_protocol import hostname_of
    from .providers import get_profile

    try:
        profile = get_profile(provider)
    except KeyError:
        return False
    return not profile.base_url_env or (
        hostname_of(profile.resolve_base_url()) == hostname_of(profile.default_base_url or ""))


def choice(provider: str, typed: str) -> str:
    """:func:`resolve` under the hub's own limits and address for that provider. A model that the
    account's own list names is that model, whatever the catalog would read in its name."""
    from . import live_models

    typed = str(typed or "").strip()
    if not at_home(provider) or typed in live_models.for_hub(provider).models:
        return typed
    return resolve(provider, typed, allowed=allowed_models(provider))


# ── lists ────────────────────────────────────────────────────────────────────

def picks(provider: str) -> tuple[str, ...]:
    """The models a list offers for *provider* before a search, each one in the catalog now."""
    if not at_home(provider):
        return ()
    listed = {m.id for m in current().models(provider) if m.status != "deprecated"}
    return tuple(model for model in PICKS.get(provider, ()) if model in listed)


def offered(provider: str) -> tuple[str, ...]:
    """What a list shows for *provider* before the owner types: the models its declaration
    names, the picks, and the first of the account's own list once its key was checked."""
    from . import live_models
    from .fallback_settings import fixed_models
    from .providers import get_profile

    only = fixed_models(provider)
    if only is not None:
        return only
    return tuple(dict.fromkeys((*get_profile(provider).fallback_models, *picks(provider),
                                *live_models.for_hub(provider).models[:live_models.SHOWN])))


def about(provider: str, model: str) -> dict | None:
    row = current().get(provider, model) if at_home(provider) else None
    return row.about() if row is not None else None


def find(text: str, *, keyed: Collection[str] = (), limit: int = MAX_FOUND) -> dict:
    """The models whose names hold every word of *text*, each with the providers that serve it.

    "glm at openrouter" is written ``openrouter: glm`` or ``openrouter:glm``. A provider with a key
    on this hub (*keyed*) comes first in a model's list; a model the settings would refuse is not
    offered."""
    prefix, separator, rest = text.partition(":")
    only = provider_id(prefix) if separator else None
    words = [spelled(word) for word in (rest if only else text).split() if spelled(word)]
    groups: dict[str, list[tuple[str, Model]]] = {}
    held = current()
    for provider, models in held.providers.items():
        if only and provider != only or not at_home(provider):
            continue
        allowed = allowed_models(provider)
        for m in models:
            if m.id.startswith("~"):         # a gateway's own moving name for another row
                continue
            said = spelled(f"{m.id} {m.canonical} {m.name} {m.family}")
            if all(word in said for word in words) and (allowed is None or m.id in allowed):
                groups.setdefault(m.group, []).append((provider, m))
    query = "-".join(words)

    def rank(rows: list[tuple[str, Model]]) -> tuple:
        first = rows[0][1]
        exact = query in {spelled(first.canonical.rpartition("/")[2]), spelled(first.name), first.group}
        return exact, first.status == "", any(p in keyed for p, _ in rows), max(m.released for _, m in rows)

    ordered = sorted(groups.values(), key=lambda rows: rows[0][1].group)
    ordered.sort(key=rank, reverse=True)
    out = []
    for rows in ordered[:limit]:
        by_provider: dict[str, list[Model]] = {}
        for provider, m in rows:
            by_provider.setdefault(provider, []).append(m)
        lead = _best([m for _, m in rows])
        offers = [{"provider": provider, "model": best.id, "keyed": provider in keyed,
                   "read": held.read_at(provider)[:10], **best.about()}
                  for provider, models in by_provider.items() for best in [_best(models)]]
        offers.sort(key=lambda o: (not o["keyed"], o["retired"], o["provider"]))
        out.append({"model": lead.canonical, "name": lead.name.removesuffix("(latest)").strip(),
                    "family": lead.family, "released": lead.released, "offers": offers})
    return {"models": out, "more": max(0, len(ordered) - limit), "provider": only}


def automatic() -> bool:
    """Whether the hub reads the list by itself once a day."""
    from agents.core import safe_mode

    return safe_mode.get_value(*AUTO_SETTING.split("."), False) is True


def summary() -> dict:
    held = current()
    age = age_days(held)
    return {"as_of": held.as_of, "origin": held.origin, "source": SOURCE, "problem": held.problem,
            "age_days": None if age is None else max(0, int(age)),
            "stale": age is None or not -1 <= age <= STALE_DAYS, "automatic": automatic(),
            "providers": len(held.providers), "models": sum(map(len, held.providers.values()))}
