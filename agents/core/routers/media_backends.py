"""The backends of others that Nerva uses, for all seven kinds in one list, and the ones registered as data (H517).

Owner/admin only, and a write must come from this origin (``integrations_setup.WRITE_GUARDS``).

* ``GET  /api/admin/backends``: every family of providers with the built-in ones too
  (``provider_families``). Read only.
* ``GET  /api/admin/media/backends``: per kind, what is registered, whether it can be used now and
  how one is added. It asks no backend anything.
* ``POST /api/admin/media/backends``: register a picture, video or search backend: ``{kind, name,
  url, models}`` (``media_backend_catalog``). Nothing is sent to it.
* ``DELETE /api/admin/media/backends/{kind}/{name}``: forget it, and stop using it if it was chosen.
* ``POST /api/admin/media/backends/{kind}/{name}/use``: make it the one that searches or videos go
  to. It takes ``acknowledge``: the owner is told what the backend will receive and at which address,
  and the consent is in the audit log before the choice is stored.

A picture backend needs no choice: a picture is asked of it by name. Speech programs, browsers and
other machines' terminals keep the registration they had, with its own approval; they are only listed.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from agents.core import media_backend_catalog as catalog
from agents.core.app_state import get_orch
from agents.core.web_helpers import nocache_json

from ._deps import admin_guard
from .integrations_setup import (
    WRITE_GUARDS,
    _audit,
    _env_managed,
    _managed_env,
    _managed_refused,
    _QuietRoute,
)

router = APIRouter(route_class=_QuietRoute, tags=["integrations"])

NAME_PATTERN = r"^[a-z][a-z0-9_-]{1,31}$"
#: How one of each kind is added: in the words the page shows.
HOW = {
    "image": "Register its address here. It speaks POST /v1/images/generations, on this computer.",
    "video": "Register its address here. It speaks POST /v1/videos, on this computer.",
    "web": "Register its address here. It answers GET with q and count.",
    "tts": "Settings, Voice, Command providers: name the program that speaks. It runs after you approve it, with JARVIS_VOICE_COMMANDS=1.",
    "stt": "Settings, Voice, Command providers: name the program that writes speech down. It runs after you approve it, with JARVIS_VOICE_COMMANDS=1.",
    "browser": "Start the browser with a debugging port, then: nerva browser attach --name NAME --cdp http://127.0.0.1:9222",
    "terminal": "Name the machine in JARVIS_TERMINAL_SSH_HOSTS in the .env file, then restart Nerva.",
}
RECEIVES = {"web": "every search query", "video": "every video prompt you approve"}


class BackendBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: StrictStr = Field(max_length=16)
    name: StrictStr = Field(max_length=64)
    url: StrictStr = Field(max_length=1024)
    models: list[StrictStr] = Field(default_factory=list, max_length=catalog.MAX_MODELS)


class UseBackendBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    acknowledge: StrictBool = False


def _refused(exc: catalog.CatalogError):
    status = {"name_taken": 409, "too_many": 409, "catalog_unreadable": 409}.get(exc.reason, 422)
    return nocache_json({"error": exc.reason, "detail": exc.detail}, status_code=status)


def _choice_of(kind: str) -> str:
    from agents.core.integrations_catalog import VIDEO_CHOICE, WEB_BACKEND

    return {"web": WEB_BACKEND, "video": VIDEO_CHOICE}.get(kind, "")


def _chosen(kind: str) -> str:
    if kind == "web":
        from agents.core.plugins.web_providers import configured_backend

        return configured_backend()
    if kind == "video":
        from agents.core.creative.video_providers import chosen

        return chosen()
    return ""


def _waits_for(kind: str) -> str:
    """What the registered and chosen backend of *kind* still needs before it is asked anything; "" when nothing."""
    from types import SimpleNamespace

    from agents.core import tool_setup
    from agents.core.kernel import kernel_enabled
    from agents.core.plugins.web_providers import TIER_ENV, resolve

    if kind == "web":
        return "" if resolve(SimpleNamespace()).primary else f"{TIER_ENV} in the .env file leaves it out. It counts as free."
    if kind == "video":
        note = tool_setup.provider_notes(get_orch(), {"video_generate"}).get("video_generate", "")
        return f"Not yet: {note}." if note else ""
    return "" if kernel_enabled() else f"Not yet: {tool_setup.KERNEL_NOTE}."


def _own(kind: str) -> list[dict]:
    chosen = _chosen(kind)
    taken = catalog.reserved_names(kind)
    out = []
    for row in catalog.registry().list(kind):
        why = ""
        if row.name in taken:
            why = "This name now belongs to a backend that comes with Nerva. Remove it and choose another name."
        elif kind != "image" and chosen != row.name:
            why = "Not in use. Choose it to use it."
        else:
            why = _waits_for(kind)
        out.append({**catalog.as_dict(row), "source": "registered", "removable": True, "ready": not why, "reason": why,
                    "chosen": None if kind == "image" else chosen == row.name})
    return out


def _images() -> list[dict]:
    from agents.core.env_config import env_flag
    from agents.core.media_backends.registry import configured_provider_registry

    own = {row["name"]: row for row in _own("image")}
    if not env_flag("JARVIS_LOCAL_IMAGE_GENERATION"):
        why = "Pictures on this computer are off: set JARVIS_LOCAL_IMAGE_GENERATION=1 in the .env file and restart Nerva."
        return [{**row, "ready": False, "reason": why} for row in own.values()]
    try:
        live = {provider.name: provider for provider in configured_provider_registry().list("image")}
    except ValueError:
        why = "The picture backends in the .env file cannot be read, so none is used."
        return [{**row, "ready": False, "reason": why} for row in own.values()]
    out, why = [], _waits_for("image")
    for name, provider in live.items():
        mine = own.pop(name, None)
        if mine is not None and mine["url"] == provider.url:
            out.append(mine)
        else:
            out.append({"kind": "image", "name": name, "protocol": provider.protocol, "url": provider.url,
                        "models": list(provider.models), "source": "environment", "removable": mine is not None,
                        "ready": not why, "reason": why, "chosen": None})
    return out + list(own.values())


def _speech(side: str) -> list[dict]:
    from agents.core.voice.provider_registry import speech_registry

    return [{"kind": side, "name": one.name, "protocol": "command", "url": "", "models": [], "source": "approved",
             "removable": False, "ready": (ready := one.is_available()),
             "reason": "" if ready else "The program cannot run now. Settings, Voice, Command providers says why.",
             "chosen": None} for one in speech_registry(side).list(side)]


def _browsers() -> list[dict]:
    from agents.core.browser_broker import BrowserControlBroker
    from agents.core.session_access import kept_apart

    if kept_apart():
        return []
    broker = getattr(get_orch(), "browser_broker", None)
    names = sorted(broker.attached()) if isinstance(broker, BrowserControlBroker) else []
    return [{"kind": "browser", "name": name, "protocol": "controller", "url": "", "models": [], "source": "attached",
             "removable": False, "ready": True, "reason": "", "chosen": None} for name in names]


def _terminals() -> list[dict]:
    from agents.core.env_config import env_flag, env_json_object, env_str
    from agents.core.environments.ssh_transport import parse_hosts

    hosts = parse_hosts(env_json_object("JARVIS_TERMINAL_SSH_HOSTS"))
    off = [name for name in ("JARVIS_TERMINAL_TARGETS", "JARVIS_TERMINAL_SSH_HOST") if not env_flag(name)]
    why = f"Commands on other machines are off: set {'=1 and '.join(off)}=1 in the .env file and restart Nerva." if off else ""
    why = why or ("" if env_str("JARVIS_TERMINAL_SSH_KNOWN_HOSTS")
                  else "Name the file with the machines' keys in JARVIS_TERMINAL_SSH_KNOWN_HOSTS.")
    return [{"kind": "terminal", "name": name, "protocol": "ssh", "url": f"{host.user}@{host.hostname}:{host.port}",
             "models": [], "source": "environment", "removable": False, "ready": not why, "reason": why, "chosen": None}
            for name, host in sorted(hosts.items())]


def listing() -> dict:
    """Every kind with what is registered for it. A kind that cannot be read says so and the others stay."""
    from agents.core.integration_keys import env_owned

    readers = {"image": _images, "video": lambda: _own("video"), "web": lambda: _own("web"),
               "tts": lambda: _speech("tts"), "stt": lambda: _speech("stt"), "browser": _browsers,
               "terminal": _terminals}
    problem = ""
    try:
        catalog.rows()
    except catalog.CatalogError as exc:
        problem = exc.detail
    kinds = []
    for kind, read in readers.items():
        try:
            found, trouble = read(), problem if kind in catalog.PROTOCOLS else ""
        except Exception:  # noqa: BLE001 - one kind that cannot be read never hides the others
            found, trouble = [], "What is registered for this kind cannot be read. The settings it comes from are not valid."
        kinds.append({"kind": kind, "how": HOW[kind], "registers_here": kind in catalog.PROTOCOLS, "problem": trouble,
                      "choice_in_env": bool(_choice_of(kind)) and env_owned(_choice_of(kind)), "backends": found})
    return {"kinds": kinds}


@router.get("/api/admin/media/backends", dependencies=[Depends(admin_guard)])
async def media_backends_list():
    return nocache_json(await asyncio.to_thread(listing))


@router.get("/api/admin/backends", dependencies=[Depends(admin_guard)])
async def provider_families_list():
    """H357 — for each kind of work (search memory, web search, pictures, videos, speech both ways, the
    browser, long conversations): who does it now, who else could, and what keeps each from it. Read from
    the registries the work itself goes through; no provider is asked anything."""
    from agents.core.provider_families import listing as families

    from .voice import _voice_engines

    engines = await _voice_engines()
    return nocache_json(await asyncio.to_thread(families, get_orch(), engines))


@router.post("/api/admin/media/backends", dependencies=WRITE_GUARDS, status_code=201)
async def media_backend_register(body: BackendBody):
    def register():
        row = catalog.checked(body.kind, body.name, body.url, body.models)
        if row.kind == "image" and any(one["name"] == row.name and one["source"] == "environment" for one in _images()):
            raise catalog.CatalogError("name_taken", f"{row.name} is already named in the .env file. Choose another name.")
        catalog.add(row)
        return row

    try:
        row = await asyncio.to_thread(register)
    except catalog.CatalogError as exc:
        return _refused(exc)
    await _audit(f"media backend registered: {row.kind} {row.name} at {row.url}", "media_backend_registered")
    return nocache_json({"ok": True, "backend": catalog.as_dict(row)}, status_code=201)


async def _choose(kind: str, name: str):
    """Store (or, with "", take back) the choice of a kind; the refusal to answer with, or None."""
    from agents.core import integration_keys
    from agents.core.managed_scope import ManagedRefused

    variable = _choice_of(kind)
    refused = await _managed_env(variable)
    if refused is not None:
        return refused
    try:
        await asyncio.to_thread(integration_keys.set_choice, variable, name)
    except integration_keys.EnvManaged:
        return _env_managed(variable)
    except ManagedRefused as exc:
        return await _managed_refused(exc)
    return None


@router.delete("/api/admin/media/backends/{kind}/{name}", dependencies=WRITE_GUARDS)
async def media_backend_remove(kind: str = Path(pattern=r"^(image|video|web)$"), name: str = Path(pattern=NAME_PATTERN)):
    from agents.core.integration_keys import env_owned

    if catalog.get(kind, name) is None:
        try:
            await asyncio.to_thread(catalog.rows)
        except catalog.CatalogError as exc:
            return _refused(exc)
        return nocache_json({"error": "unknown_backend", "detail": f"No {kind} backend named {name} is registered."},
                            status_code=404)
    used = bool(_choice_of(kind)) and _chosen(kind) == name
    note = ""
    if used and env_owned(_choice_of(kind)):
        note = f"{_choice_of(kind)} in the .env file still names it, so nothing of this kind works until you change that."
    elif used:                        # first, so that the same name with another address is asked about again
        refused = await _choose(kind, "")
        if refused is not None:
            return refused
    try:
        gone = await asyncio.to_thread(catalog.remove, kind, name)
    except catalog.CatalogError as exc:
        return _refused(exc)
    await _audit(f"media backend removed: {kind} {name}" + (f" at {gone.url}" if gone else ""), "media_backend_removed")
    return nocache_json({"ok": True, "was_in_use": used, "note": note})


@router.post("/api/admin/media/backends/{kind}/{name}/use", dependencies=WRITE_GUARDS)
async def media_backend_use(body: UseBackendBody, kind: str = Path(pattern=r"^(image|video|web)$"),
                            name: str = Path(pattern=NAME_PATTERN)):
    from agents.core.integration_keys import env_owned

    row = catalog.get(kind, name)
    if row is None or name in catalog.reserved_names(kind):
        return nocache_json({"error": "unknown_backend", "detail": f"No {kind} backend named {name} is registered."},
                            status_code=404)
    if kind == "image":
        return nocache_json({"error": "not_selectable", "detail": "A picture is asked of this backend by its name; "
                             "there is nothing to choose."}, status_code=409)
    if env_owned(_choice_of(kind)):
        return _env_managed(_choice_of(kind))
    receives = f"{row.name} at {row.url} will receive {RECEIVES[kind]}. Nerva does not know what it does with them."
    if not body.acknowledge:
        return nocache_json({"error": "acknowledge", "detail": receives}, status_code=409)
    try:
        await _audit(f"consent (media backend): {_choice_of(kind)} → {row.name}, knowing that {row.url} receives "
                     f"{RECEIVES[kind]}", "media_backend_consent", required=True)
    except Exception:  # noqa: BLE001 - whatever the log's trouble is, there is no consent on record
        return nocache_json({"error": "consent_not_recorded", "detail": "Your answer could not be written to the audit log, "
                             "so nothing was changed."}, status_code=503)
    refused = await _choose(kind, row.name)
    return refused if refused is not None else nocache_json({"ok": True, "detail": receives})
