"""What a provider's own model list says for the key on this hub (H680).

Some providers serve another set of models to each account, and one of them (Ramp Router)
publishes which reasoning efforts each model takes. That list is read only by the key check,
which the owner runs, and by a chat on Ramp Router that asked for an effort nobody has
described yet. So it is asked for only where there is a key, and a provider without one
is never contacted.

The last list of each account is kept in the data folder under a fingerprint of the key it was
read with. A list read with another key is not used: it belongs to another account.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .reasoning_effort import LADDER

logger = logging.getLogger("jarvis.llm.live_models")

MAX_MODELS = 1000
MAX_FILE = 16 * 1024 * 1024
#: Lists kept for one provider: a pool rotates over several accounts.
MAX_ACCOUNTS = 8
#: An older list is still used, and read again at the next occasion.
FRESH_SECONDS = 24 * 3600.0
#: How many of them a list shows before the owner types a name: a provider puts its own first.
SHOWN = 20
_lock = threading.Lock()
_held: tuple[tuple, dict] | None = None


@dataclass(frozen=True)
class Listing:
    models: tuple[str, ...] = ()
    #: model → its efforts, weakest first; () says "takes none". A model it says nothing about is absent.
    efforts: tuple[tuple[str, tuple[str, ...]], ...] = ()
    read_at: float = 0.0

    @property
    def fresh(self) -> bool:
        return 0 <= time.time() - self.read_at < FRESH_SECONDS


def _path() -> Path:
    from agents.core.paths import data_path

    return Path(data_path("cache", "provider_models.json"))


def _mark(key: str) -> str:
    return hashlib.sha256(b"provider-models:" + key.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _model_id(value: object) -> bool:
    return type(value) is str and 0 < len(value) <= 256 and value.isprintable() and " " not in value


def _efforts(row: dict) -> tuple[str, ...] | None:
    """``router.capabilities.reasoning`` of one row: () for "not supported", None when it does
    not say in words this build knows."""
    said: object = row
    for name in ("router", "capabilities", "reasoning"):
        said = said.get(name) if type(said) is dict else None
    if type(said) is not dict:
        return None
    if said.get("supported") is False:
        return ()
    values = {level.get("value") for level in said["efforts"] if type(level) is dict
              and type(level.get("value")) is str} if type(said.get("efforts")) is list else set()
    return tuple(level for level in LADDER if level in values and level != "none") or None


def read(body: object) -> Listing | None:
    """A provider's ``/models`` answer, in its own order, or None when it is not a list."""
    rows = body.get("data") if type(body) is dict else body
    if type(rows) is not list:
        return None
    found: dict[str, tuple[str, ...] | None] = {}
    for row in rows:
        if type(row) is dict and _model_id(row.get("id")) and row["id"] not in found and len(found) < MAX_MODELS:
            found[row["id"]] = _efforts(row)
    return Listing(tuple(found), tuple((m, e) for m, e in found.items() if e is not None), time.time())


def _saved() -> dict:
    """The file's rows, read again only when it changed. Callers do not write into them."""
    global _held
    path = _path()
    try:
        state = path.stat()
        stamp = (str(path), state.st_mtime_ns, state.st_size)
        if _held is not None and _held[0] == stamp:
            return _held[1]
        raw = json.loads(path.read_text(encoding="utf-8")) if state.st_size <= MAX_FILE else {}
    except (OSError, ValueError):
        return {}
    rows = raw if type(raw) is dict else {}
    _held = (stamp, rows)
    return rows


def keep_listing(provider: str, key: str, body: object) -> None:
    """Keep the list *provider* just sent to *key*. An answer that is not a list keeps the old one."""
    from agents.core.persistence.json_store import atomic_write_json

    listing = read(body)
    if listing is None or not listing.models or not key:
        return
    row = {"read_at": listing.read_at, "models": list(listing.models),
           "efforts": {model: list(levels) for model, levels in listing.efforts}}
    try:
        with _lock:
            rows = dict(_saved())
            held = rows.get(provider) if type(rows.get(provider)) is dict else {}
            held = {mark: other for mark, other in held.items() if mark != _mark(key)}
            rows[provider] = dict([*held.items(), (_mark(key), row)][-MAX_ACCOUNTS:])     # the newest last
            path = _path()
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(path, rows)
    except OSError:
        logger.warning("the model list of %s could not be saved", provider, exc_info=True)


def listing(provider: str, key: str) -> Listing:
    """The kept list for *provider* and *key*; an empty one when there is none. No network."""
    accounts = _saved().get(provider) if key else None
    row = accounts.get(_mark(key)) if type(accounts) is dict else None
    if type(row) is not dict:
        return Listing()
    models, efforts, read_at = row.get("models"), row.get("efforts"), row.get("read_at")
    if (type(models) is not list or not all(map(_model_id, models)) or type(efforts) is not dict
            or type(read_at) not in (int, float)):
        return Listing()
    kept = tuple((model, tuple(levels)) for model, levels in efforts.items()
                 if type(levels) is list and all(level in LADDER for level in levels))
    return Listing(tuple(models[:MAX_MODELS]), kept, float(read_at))


def for_hub(provider: str) -> Listing:
    """:func:`listing` for the key this hub uses at *provider* now."""
    if provider not in _saved():
        return Listing()
    from .provider_probe import configured_key
    from .providers import get_profile

    return listing(provider, configured_key(get_profile(provider)))
