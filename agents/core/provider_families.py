"""Who does each kind of work for Nerva: every family of providers, read from its own registry (H357).

A family is a kind of work that more than one program or service can do. Each has one registry, and
the hub asks that registry when it needs the work done:

* ``memory``   ``memory/providers.py::PROVIDERS``
* ``web``      ``plugins/web_providers.py`` (``register_search_provider``)
* ``image``    ``media_backends/registry.py`` on this computer, ``cloud_image_runtime.PROVIDER_NAMES`` elsewhere
* ``video``    ``creative/video_providers.py``
* ``tts``      ``voice/voice_capability.py::BACKENDS`` and ``voice/provider_registry.py``
* ``stt``      ``voice.stt_engine`` and ``voice/provider_registry.py``
* ``browser``  ``browser_providers.py::REGISTRY``, and the broker for one the owner attached
* ``context``  ``context_engines.py::ENGINES``

This module only reads them: nothing is asked of a provider, chosen, or started. *ready* means set
up as far as this computer can tell, never that the other side answers. Which families Nerva has,
and which it leaves out and why, is in ``docs/PROVIDER_FAMILIES.md``.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from .env_config import env_str

logger = logging.getLogger("jarvis.provider_families")

HERE = "this computer"
_NO_KEY = "It has no key. Add one under Connect, Integrations."


def _row(name: str, place: str, why: str = "", *, in_use: bool | None = None, yours: bool = False) -> dict:
    """One provider. *place* is where the work goes; *in_use* is None where nothing is chosen in advance."""
    return {"name": name, "source": "yours" if yours else "nerva", "place": place, "ready": not why,
            "reason": why, "in_use": in_use}


def _family(chosen: str, rows: list[dict], *, problem: str = "", change: str) -> dict:
    return {"chosen": chosen, "problem": problem, "change": change, "providers": rows}


def _note(orch: Any, tool: str) -> str:
    """What the tool of a family still waits for, whichever provider does it."""
    from .tool_setup import provider_notes

    note = provider_notes(orch, {tool}).get(tool, "")
    return f"{note[:1].upper()}{note[1:]}." if note else ""


def _memory(orch: Any, _engines: Mapping) -> dict:
    from .memory import providers

    manager = getattr(orch, "memory", None)
    used = str(getattr(manager, "vector_backend", None) or "")
    asked = getattr(manager, "vector_problem", None)
    by_environment = getattr(manager, "_chosen_by", "") in ("VECTOR_BACKEND", "code")
    rows = []
    for one in providers.PROVIDERS.list("memory"):
        url = one.address()
        why = (providers.refusal(one.name, by_environment and one.name == used) or "") if one.service \
            else one.why_not(False) or ""
        rows.append(_row(one.name, f"{one.place} at {providers.host_of(url)}" if url else one.place, why,
                         in_use=one.name == used))
    problem, closed = str((asked() if callable(asked) else None) or ""), str(getattr(manager, "_unopened", "") or "")
    if not used and closed:
        problem = f"{closed!r} could not be opened when Nerva started, so nothing is stored or found."
    return _family(used or closed, rows, problem=problem,
                   change="Remember, or: nerva memory move")


#: Where a search goes, for the backends that need no key; the others are in the Integrations list.
_WEB_PLACES = {"duckduckgo": "html.duckduckgo.com", "searxng": "your SearXNG server",
               "nous-gateway": "your Nous Portal account"}


def _web(orch: Any, _engines: Mapping) -> dict:
    from .integrations_catalog import SEARCH_ROWS
    from .plugins import web_providers as web

    plugin = (getattr(orch, "plugins", None) or {}).get("websearch")
    found = web.describe(plugin)
    own = web.own_search_providers()
    hosts = {**_WEB_PLACES, **{row.name: row.host for row in SEARCH_ROWS}, **{name: one.url for name, one in own.items()}}
    rows = []
    for one in found["providers"]:
        used = one["name"] == found["primary"]
        why = ""
        if not one["configured"]:
            why = "SEARXNG_URL is not set." if one["name"] == "searxng" else (
                "It is not turned on (nerva portal tools)." if one["name"] == "nous-gateway" else _NO_KEY)
        elif one["missing"]:
            why = f"The package {one['missing']} is not installed."
        elif not one["eligible"]:
            why = f"{web.TIER_ENV}={found['tier']} leaves it out."
        elif one["named_only"] and not used:
            why = "Not in use. It searches only while you have chosen it."
        rows.append(_row(one["name"], hosts.get(one["name"], "a service outside this computer"), why, in_use=used,
                         yours=one["name"] in own))
    problem = ""
    if not found["primary"]:
        problem = {
            web.REASON_UNKNOWN: f"There is no search backend called {found['backend']!r}, so nothing is searched.",
            web.REASON_INVALID_TIER: f"{web.TIER_ENV} takes any, free or paid, so nothing is searched.",
        }.get(found["reason"], f"{found['backend']!r} cannot search now, and no other one is asked in its place."
              if found["backend"] != web.AUTO else "No search backend can answer.")
    return _family(found["backend"], rows, problem=problem, change=f"Connect, Integrations, or {web.BACKEND_ENV}")


def _image(orch: Any, _engines: Mapping) -> dict:
    from .cloud_image_runtime import PROVIDER_NAMES
    from .plugin_gate import BUILTIN_PLUGINS
    from .routers.media_backends import _images

    here = [_row(one["name"], one["url"], one["reason"], yours=one["name"] != "comfyui") for one in _images()]
    if not any(row["name"] == "comfyui" for row in here):
        here.insert(0, _row("comfyui", HERE, "It needs JARVIS_LOCAL_IMAGE_GENERATION=1 and JARVIS_COMFYUI_CHECKPOINT."))
    runtime = getattr(orch, "cloud_images", None)
    cloud = runtime.status()["providers"] if runtime is not None else {}
    away = []
    for plugin, name in PROVIDER_NAMES.items():
        shown = cloud.get(name, {})
        why = ("" if shown.get("configured") else f"The plugin {plugin} is off." if not shown.get("enabled")
               else "It is not set up. Its key is under Connect, Integrations.")
        away.append(_row(name, BUILTIN_PLUGINS[plugin].allowed_domains[0], why))
    return _family("", [*here, *away], problem=_note(orch, "image_generate"),
                   change="You name it with each picture, under Build, Images")


def _video(orch: Any, _engines: Mapping) -> dict:
    from .creative import video_providers as video

    chosen, named = video.chosen(), str(env_str(video.CHOICE_ENV, "") or "").strip().lower()
    rows = [_row(row.name, row.host, "" if video.key_set(row.name) else _NO_KEY, in_use=row.name == chosen, yours=row.own)
            for row in (*video.PROVIDERS.values(), *video.own_rows().values())]
    problem = (f"There is no video provider called {named!r}, so no video is made." if named not in ("", "off", chosen)
               else _note(orch, "video_generate"))
    return _family(chosen or named, rows, problem=problem, change=f"Connect, Integrations, or {video.CHOICE_ENV}")


def _spoken(orch: Any, engines: Mapping) -> dict:
    from .routers.media_backends import _speech
    from .routers.voice import _speech_server
    from .voice import kokoro_local, local_providers, voice_capability, voice_consent

    kokoro, server = kokoro_local.status(bool(engines.get("has_kokoro"))), _speech_server()
    command = local_providers.command_status("tts")
    reasons = {
        "piper": "" if local_providers.piper_status()["available"] else "Piper or a voice for it is not installed.",
        "kokoro": "" if kokoro["available"] else str(kokoro["message"]),
        "edge": "" if engines.get("has_edge") else "The package edge-tts is not installed.",
        "xtts": "" if env_str("XTTS_SERVER_URL") else "XTTS_SERVER_URL is not set.",
        "openai": "" if server["set"] else "No speech server is set under Settings, Voice.",
        "elevenlabs": "" if env_str("ELEVENLABS_API_KEY") else _NO_KEY,
        "fish": "" if env_str("FISH_AUDIO_API_KEY") else _NO_KEY,
        "command": "" if command["ready"] else "No approved program can run now.",
    }
    voice, found, answer = voice_consent.configured()
    used = found.backend if answer.allowed else None          # another voice reads the reply then, or none
    only_here = local_providers.local_only()
    rows = []
    for name in voice_capability.BACKENDS:
        if name == "provider":                    # stands for the approved programs, which are listed by name below
            continue
        here = voice_capability.on_this_machine(name)
        place = HERE if here else "a program of yours, which may send the text on" if name == "command" else \
            "a speech service outside this computer"
        why = reasons.get(name, "Its state is not known.")
        if not why and only_here and not here and name != "xtts":
            why = "voice.local_only keeps the text on this computer."
        rows.append(_row(name, place, why, in_use=name == used))
    for one in _speech("tts"):
        rows.append(_row(one["name"], "a program of yours, which may send the text on",
                         one["reason"] or ("voice.local_only keeps the text on this computer." if only_here else ""),
                         in_use=answer.allowed and voice == f"provider:{one['name']}", yours=True))
    return _family(voice, rows, problem=str(answer.message or ""), change="Settings, Voice")


def _heard(orch: Any, engines: Mapping) -> dict:
    from .routers.media_backends import _speech
    from .routers.voice import _transcription_server, whisper_load_error
    from .voice import local_providers

    mode, named, server = local_providers.stt_mode(), local_providers.selected_stt_provider(), _transcription_server()
    whisper = "" if engines.get("has_whisper") else "The package faster-whisper is not installed."
    whisper = whisper or whisper_load_error() or ""
    program = mode == "command" or (mode == "auto" and bool(whisper))          # "auto" asks one only without Whisper
    command = local_providers.command_status("stt")
    rows = [
        _row("whisper", HERE, whisper, in_use=mode == "whisper" or (mode == "auto" and not whisper)),
        _row("server", server or "your transcription server", "" if server else "voice.stt_server_url is not set, or cannot "
             "be used while everything has to stay on this computer.", in_use=mode == "server"),
        _row("command", "a program of yours", "" if command["ready"] else "No approved program can run now.",
             in_use=program and named is None and bool(command["ready"])),
        *(_row(one["name"], "a program of yours", one["reason"], yours=True,
               in_use=program and one["name"] == named) for one in _speech("stt"))]
    known = {row["name"] for row in rows if row["source"] == "yours"}
    lost = named is not None and named not in known and mode in ("auto", "command")
    return _family(mode, rows, change="Settings, Voice",
                   problem=f"The chosen program {named!r} is not registered, so it writes nothing down." if lost else "")


#: Why the hub's own browser cannot start, by the runtime's code.
_BROWSER = {
    "browser_switched_off": "The browser is off: set JARVIS_PLAYWRIGHT_HOST=1 in the .env file and restart Nerva.",
    "browser_needs_action_kernel": "It needs JARVIS_UNIFIED_ACTION_API=1 and JARVIS_ACTION_KERNEL=1.",
    "browser_needs_mediation": "It needs JARVIS_TASK_MEDIATION=enforce.",
    "browser_allowlist_unavailable": "No site is named that it may open: JARVIS_BROWSER_ALLOWED_DOMAINS.",
    "browser_package_missing": "The packages of requirements-browser.txt are not installed.",
    "browser_chrome_missing": "No Google Chrome or Chromium was found on this computer.",
    "browser_cleanup_unverified": "An earlier browser could not be closed for certain. Restart Nerva.",
}


def _browser(orch: Any, _engines: Mapping) -> dict:
    from . import browser_providers as browsers
    from .routers.browser import _session_runtime
    from .routers.media_backends import _browsers

    runtime, chosen = _session_runtime(), browsers.chosen()
    code = runtime.unavailable_reason() if runtime is not None else "browser_unavailable"
    rows = []
    for one in browsers.REGISTRY.list("browser"):
        why = one.missing() or ("" if code == "browser_engine_unsupported" else code)
        rows.append(_row(one.name, HERE, why and _BROWSER.get(why, "The browser tool is not running on this hub."),
                         in_use=one.name == chosen))
    rows += [_row(one["name"], "a browser you attached", yours=True) for one in _browsers()]
    problem = "" if browsers.selected() else f"There is no browser called {chosen!r}, so none is started."
    return _family(chosen, rows, problem=problem, change=f"{browsers.CHOICE_ENV}, or: nerva browser attach")


def _context(orch: Any, _engines: Mapping) -> dict:
    from . import context_engines as engines

    chosen = str(orch.get_setting(engines.SETTING, engines.DEFAULT) or engines.DEFAULT).strip()
    used = chosen if chosen in engines.ENGINES else engines.DEFAULT
    problem = "" if chosen in engines.ENGINES else f"There is no context engine called {chosen!r}, so {used} is used."
    if orch.get_setting("memory.context_compression", False) is not True:
        problem = "Compress long context is off, so none of them is used."
    rows = [_row(name, f"older messages {engines.does(name)}", in_use=name == used and "is off" not in problem)
            for name in engines.ENGINES]
    return _family(chosen, rows, problem=problem, change="Settings, Memory")


#: Every family, in the order the page shows them.
READERS: dict[str, Callable[[Any, Mapping], dict]] = {
    "memory": _memory, "web": _web, "image": _image, "video": _video, "tts": _spoken, "stt": _heard,
    "browser": _browser, "context": _context,
}


def listing(orch: Any, engines: Mapping | None = None) -> dict:
    """Every family with its providers. *engines* says which speech packages this process has.
    A family that cannot be read says so and hides no other."""
    out = []
    for name, read in READERS.items():
        try:
            found = read(orch, engines or {})
        except Exception:  # noqa: BLE001 - one family that cannot be read never hides the others
            logger.warning("the providers of %s cannot be listed", name, exc_info=True)
            found = _family("", [], change="", problem="This cannot be read now. The hub's log has the reason.")
        out.append({"family": name, **found})
    return {"families": out}


__all__ = ["READERS", "listing"]
