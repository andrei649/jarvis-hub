"""Backends of the owner's own for pictures, videos and web searches, registered as data (H517).

A row is ``{kind, name, protocol, url, models}`` in ``<data>/media/backends.json``: the address of a
program somebody else wrote that speaks an open protocol, and nothing the hub imports or runs.

* ``image`` / ``openai_images``: ``POST {url}/v1/images/generations``, this computer only.
* ``video`` / ``openai_videos``: ``POST {url}/v1/videos``, then its status and its file, this computer only.
* ``web`` / ``json_search``: ``GET {url}?q=...&count=...``.

Registering one sends it nothing. Each kind's own dispatcher reads the row when it needs it and
keeps its approvals and its network rules, so this file grants nothing by itself. Speech programs
(an approved command), browsers (``nerva browser attach``) and other machines' terminals (SSH) are
registered where they always were; ``routers/media_backends.py`` lists all seven kinds together.

There is no field for a key: an address that carries one is refused.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .media_providers import ProviderBase, ProviderRegistry

logger = logging.getLogger("jarvis.media.backends")

PROTOCOLS = {"image": "openai_images", "video": "openai_videos", "web": "json_search"}
#: The egress identity of the searches and videos sent to a row (``plugin_gate``).
PLUGIN = "own-media-backend"
MAX_PER_KIND = 8
MAX_MODELS = 32
MAX_FILE_BYTES = 256 * 1024
_NAME = re.compile(r"[a-z][a-z0-9_-]{1,31}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,127}")
_PATH = re.compile(r"(/[A-Za-z0-9._~-]+)*/?")
_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")


class CatalogError(ValueError):
    """Why a backend cannot be registered or read; ``reason`` is a fixed code, the text is for the owner."""

    def __init__(self, reason: str, detail: str) -> None:
        self.reason, self.detail = reason, detail
        super().__init__(detail)


@dataclass(frozen=True)
class OwnBackend(ProviderBase):
    """One registered row. ``kind`` and ``name`` are its identity in the shared registry."""

    domain: str
    provider_id: str
    protocol: str
    url: str
    models: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        return self.provider_id

    @property
    def kind(self) -> str:
        return self.domain

    @property
    def host(self) -> str:
        """The address as a person reads it on a card: host and port."""
        return urlsplit(self.url).netloc

    def is_available(self) -> bool:
        return True               # the row was checked; nothing is asked of the program here


def _path() -> Path:
    from .paths import data_path

    return data_path("media", "backends.json")


def _bad_url(detail: str) -> CatalogError:
    return CatalogError("invalid_url", detail)


def _clean_url(kind: str, raw: object) -> str:
    """The one form of an address this kind may be reached at."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 512:
        raise _bad_url("Give the address of the backend, such as http://127.0.0.1:8010.")
    raw = raw.strip()
    try:
        parts = urlsplit(raw)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        raise _bad_url("This is not an address.") from None
    if parts.username is not None or parts.password is not None or "?" in raw or "#" in raw:
        raise _bad_url("Give the address without a user name, a key or a question mark: it is kept and shown as it is.")
    if parts.scheme not in {"http", "https"} or not host or port == 0 or not _PATH.fullmatch(parts.path):
        raise _bad_url("The address starts with http:// or https:// and holds a host, a port and a plain path.")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if kind in {"image", "video"}:
        if parts.scheme != "http" or host not in {"127.0.0.1", "::1"} or port is None or parts.path not in {"", "/"}:
            raise _bad_url("Pictures and videos are asked of a program on this computer only: "
                           "http://127.0.0.1 with its port and no path.")
        return f"http://{_netloc(host, port)}"
    if literal is None:
        from .security.ssrf import BLOCKED_HOSTS

        if not _HOST.fullmatch(host) or host in BLOCKED_HOSTS:
            raise _bad_url("This host name cannot be used.")
        if parts.scheme != "https" and host != "localhost":
            raise _bad_url("A name needs https. http is taken for this computer (localhost) and for an address of your "
                           "own network, such as http://192.168.1.20:8010/search.")
    else:
        from .security.ssrf import resolve_and_validate

        # An address needs no lookup, so this asks nobody.
        near = resolve_and_validate(host, mode="lan")[1] is None
        if not near and (parts.scheme != "https" or resolve_and_validate(host, mode="public")[1] is not None):
            raise _bad_url("http is taken for this computer and for an address such as 192.168.1.20 or 10.0.0.5 only.")
    return f"{parts.scheme}://{_netloc(host, port)}{parts.path.rstrip('/')}"


def _netloc(host: str, port: int | None) -> str:
    shown = f"[{host}]" if ":" in host else host
    return shown if port is None else f"{shown}:{port}"


def reserved_names(kind: str) -> frozenset[str]:
    """The names Nerva's own backends of this kind answer to; a registration never takes one over."""
    if kind == "image":
        # The cloud picture services are asked for by name too: none of them may read as a local program.
        from .cloud_image_runtime import PROVIDER_NAMES

        return frozenset({"comfyui", "local", "auto", *PROVIDER_NAMES.values()})
    if kind == "video":
        from .creative.video_providers import PROVIDERS

        return frozenset({"auto", "off", *PROVIDERS})
    from .plugins.web_providers import AUTO, BUILTIN_NAMES, PORTAL_PROVIDER, search_providers

    return frozenset({AUTO, PORTAL_PROVIDER.name, *BUILTIN_NAMES, *search_providers()})


def checked(kind: object, name: object, url: object, models: object = ()) -> OwnBackend:
    """The row these values make, or :class:`CatalogError`. Reads no file and asks nobody."""
    if not isinstance(kind, str) or kind not in PROTOCOLS:
        raise CatalogError("invalid_kind", "A backend is registered here for image, video or web.")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise CatalogError("invalid_name", "The name is 2 to 32 small letters, digits, - or _, and starts with a letter.")
    if not isinstance(models, (list, tuple)) or len(models) > MAX_MODELS or any(
            not isinstance(m, str) or not _MODEL.fullmatch(m) for m in models) or len(set(models)) != len(models):
        raise CatalogError("invalid_models", f"Give up to {MAX_MODELS} different model names of letters, digits and . _ / : -")
    if (kind == "web") == bool(models):
        raise CatalogError("invalid_models", "A search backend has no models." if kind == "web"
                           else "Name at least one model this backend serves.")
    return OwnBackend(kind, name, PROTOCOLS[kind], _clean_url(kind, url), tuple(models))


def _pairs(items):
    value = dict(items)
    if len(value) != len(items):
        raise ValueError("duplicate field")
    return value


def rows() -> tuple[OwnBackend, ...]:
    """Every registered backend. A file that cannot be read whole is no list at all (CatalogError)."""
    path = _path()
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("too large")
        raw = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_pairs)
    except FileNotFoundError:
        return ()
    except (OSError, ValueError, RecursionError):
        raw = None
    try:
        if not isinstance(raw, dict) or set(raw) != {"version", "backends"} or raw["version"] != 1:
            raise ValueError("not a catalog")
        found = []
        for row in raw["backends"]:
            made = checked(row["kind"], row["name"], row["url"], row["models"])
            if set(row) != {"kind", "name", "protocol", "url", "models"} or row["protocol"] != made.protocol:
                raise ValueError("unknown protocol")
            found.append(made)
        ProviderRegistry(found)                       # one name once
        return tuple(found)
    except (ValueError, KeyError, TypeError):
        raise CatalogError("catalog_unreadable", f"The list of your own backends ({path}) cannot be read, so none of them is "
                           "used. Repair the file, or move it away to start again.") from None


def registry() -> ProviderRegistry[OwnBackend]:
    """The registered backends as the shared registry; empty while the file cannot be read."""
    try:
        return ProviderRegistry(rows())
    except CatalogError as exc:
        logger.warning("own media backends are not used: %s", exc.reason)
        return ProviderRegistry()


def get(kind: str, name: object) -> OwnBackend | None:
    return registry().get(kind, name)


def may_be_own(name: object) -> bool:
    """Whether a stored choice may name one of these while their list cannot be read. It then stays
    the choice and is refused by name: a search never falls to another service because a file broke."""
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        return False
    try:
        return any(row.name == name for row in rows())
    except CatalogError:
        return True


def _change(change) -> None:
    from .persistence.json_store import atomic_write_json
    from .vault import _file_lock

    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _file_lock(path.with_name(path.name + ".lock")):
        after = change(list(rows()))                  # an unreadable file is never written over
        atomic_write_json(path, {"version": 1, "backends": [as_dict(row) for row in after]})


def add(row: OwnBackend) -> None:
    """Register *row*. A taken name is refused: what an approval or a choice named must not change under it."""
    if row.name in reserved_names(row.kind):
        raise CatalogError("name_taken", f"{row.name} is the name of a backend that comes with Nerva. Choose another.")

    def change(now):
        if any((one.kind, one.name) == (row.kind, row.name) for one in now):
            raise CatalogError("name_taken", f"You already registered a {row.kind} backend named {row.name}. "
                               "Remove it first, or choose another name.")
        if sum(one.kind == row.kind for one in now) >= MAX_PER_KIND:
            raise CatalogError("too_many", f"There is room for {MAX_PER_KIND} {row.kind} backends of your own. Remove one first.")
        return [*now, row]

    _change(change)


def remove(kind: str, name: str) -> OwnBackend | None:
    """Forget one; returns what it was, or None when there was none."""
    gone: list[OwnBackend] = []

    def change(now):
        gone.extend(one for one in now if (one.kind, one.name) == (kind, name))
        return [one for one in now if one not in gone]

    if not _path().exists():
        return None
    _change(change)
    return gone[0] if gone else None


def as_dict(row: OwnBackend) -> dict:
    return {"kind": row.kind, "name": row.name, "protocol": row.protocol, "url": row.url, "models": list(row.models)}


__all__ = ["PLUGIN", "PROTOCOLS", "CatalogError", "OwnBackend", "add", "as_dict", "checked", "get", "may_be_own", "registry",
           "remove", "reserved_names", "rows"]
