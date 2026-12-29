"""H030 — what a tool a channel is offered still needs before it can do its work.

The tool offer (``tool_profiles``) says which tools a turn may call. It does not say whether
the provider behind one is set up: an image, video or speech tool is registered and offered
before a backend exists, and then refuses each call. :func:`provider_notes` asks, for the
tools a look is offered, the checks those tools and the approval queue apply before an
approval card is raised, and :func:`server_notes` does the same for the MCP servers a channel could use. The
Inspector (``nerva inspect --channel``) shows the answers.

Rules every check keeps:

- **Read-only and offline.** No request is sent and nothing is signed: "set up" means
  configured, not answering. A ComfyUI that is configured but switched off shows no note
  here; the tool says so when it is called.
- **Fixed sentences.** A note is written here. No key, address, path or error text of a
  provider or server is passed on; a machine code is, when it has the shape of one.
- **It decides nothing.** A note never hides a tool or offers one. A check that fails says
  it could not be made (:data:`UNCHECKED`).
"""
from __future__ import annotations

import fnmatch
import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

logger = logging.getLogger("jarvis.tool_setup")

UNCHECKED = "its setup could not be checked; the hub's log has the reason"
KERNEL_NOTE = "turn the Action Kernel on (JARVIS_ACTION_KERNEL=1)"
MEDIATION_NOTE = "turn signed task approvals on (JARVIS_TASK_MEDIATION=enforce)"
SIGNER_NOTE = "restart the hub: signed task approvals are on, but it has no key to sign them with"
PROFILE_NOTE = "the active system profile pauses heavy work: switch the profile to use it"
KEYS_NOTE = "HUD → Connect → Integrations, or `nerva config env --credentials` for the names"
#: A tool registered only with its switch on at boot, by the name a channel's list may give.
BOOT_SWITCHES = {
    "speak": "JARVIS_MEDIA_DIRECTOR=1",
    "video_analyze": "JARVIS_VIDEO_ANALYSIS=1",
}
MCP_SCREEN = "HUD → Connect → MCP servers"
SAFE_MODE_NOTE = "safe mode loads no MCP server: restart the hub without it (JARVIS_SAFE_MODE)"
_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_LOGIN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_GLOB_CHARS = frozenset("*?[")


# ── providers: one check per tool ────────────────────────────────────────────


def _can_sign(orch: Any) -> bool:
    """Whether the worker holds something to sign an approval with. Nothing is signed here."""
    signer = getattr(getattr(orch, "autonomy", None), "_mediation_signer", None)
    # The adapter a hub without a key is given has a ``sign`` that answers None.
    return callable(getattr(signer, "sign", None)) and getattr(signer, "_mac", signer) is not None


def _approval_path(orch: Any) -> list[str]:
    """What the paid and signed tools need on top of a provider: the kernel and mediation."""
    from agents.core.kernel import kernel_enabled

    missing = [] if kernel_enabled() else [KERNEL_NOTE]
    if getattr(getattr(orch, "autonomy_queue", None), "mediation_mode", None) != "enforce":
        missing.append(MEDIATION_NOTE)
    elif not _can_sign(orch):
        missing.append(SIGNER_NOTE)
    return missing


def _refused_request(orch: Any, kind: str) -> str:
    """What makes the approval queue refuse a request of *kind* that needs no signature of
    its own; "" when it takes one. The queue's own rule (``AutonomyWorker.govern_enqueue``)."""
    queue = getattr(orch, "autonomy_queue", None)
    mode = getattr(queue, "mediation_mode", None)
    if mode not in {"hold", "enforce"}:
        return ""
    signable = queue.classify_mediation(kind)
    if signable is False:
        return ""
    if signable is not True:
        return ("set JARVIS_TASK_MEDIATION=off: this request cannot be signed, so the hub refuses it "
                f"while JARVIS_TASK_MEDIATION={mode} (paid images and videos need it on enforce)")
    if mode == "hold":
        return ("set JARVIS_TASK_MEDIATION to enforce or off: with JARVIS_TASK_MEDIATION=hold the hub "
                "refuses new approval requests")
    return "" if _can_sign(orch) else SIGNER_NOTE


def _local_image_reason() -> str:
    """Why the local image runtime would refuse a request, in its own code; "" when it would not."""
    from agents.core.image_generation_runtime import LocalImageRuntime
    from agents.core.media_backends.comfyui import ImageGenerationError

    # Its own configuration check. Whether a kernel is bound to it is what the flag decides.
    runtime = LocalImageRuntime(queue=None, approved_task=lambda: None, authorizer=object(), enqueue=None)
    try:
        runtime._config({})
    except ImageGenerationError as exc:
        return _code(exc.reason)
    return ""


def _cloud_image_keys(runtime: Any) -> dict[str, str]:
    """``{provider: its plugin}`` for the cloud image providers whose key is set, whatever
    else is missing: a status row says "not configured" for every reason alike."""
    from agents.core import cloud_image_runtime as cloud
    from agents.core.media_backends import codex_image

    def set_up(read: Callable[[], Any]) -> bool:
        value = read()
        return isinstance(value, str) and bool(value.strip())

    found = {name: plugin for name, plugin, read in (
        ("openai", cloud.PLUGIN, runtime.key), ("fal", cloud.FAL_PLUGIN, runtime.fal_key),
        ("openrouter", cloud.OPENROUTER_PLUGIN, runtime.openrouter_key),
        ("krea", cloud.KREA_PLUGIN, runtime.krea_key), ("xai", cloud.XAI_PLUGIN, runtime.xai_key),
        ("deepinfra", cloud.DEEPINFRA_PLUGIN, runtime.deepinfra_key)) if set_up(read)}
    try:
        codex_image.resolve_credential(runtime.codex_source)
    except Exception:
        return found                    # no Codex sign-in, or one that is not usable
    return {**found, "openai-codex": cloud.CODEX_PLUGIN}


def _image_note(orch: Any, _agent_id: str) -> str | None:
    from agents.core import safe_mode
    from agents.core.image_generation_runtime import KIND
    from agents.core.plugin_gate import BUILTIN_PLUGINS
    from agents.core.system_profiles import heavy_features_enabled

    reason = _local_image_reason()
    refused = _refused_request(orch, KIND)
    if not reason:
        return refused or None
    if not heavy_features_enabled():
        return PROFILE_NOTE
    if reason == "kernel_required":
        return f"image requests need you to {' and '.join([KERNEL_NOTE, *([refused] if refused else [])])}"
    if reason == "runtime_changed_restart_required":
        return "restart the hub: its image code changed on disk"
    local = {
        "local_image_disabled": ("set JARVIS_LOCAL_IMAGE_GENERATION=1 and JARVIS_COMFYUI_CHECKPOINT "
                                 "for a local ComfyUI"),
        "checkpoint_required": "set JARVIS_COMFYUI_CHECKPOINT for the local ComfyUI",
    }.get(reason, f"correct the local image settings ({reason}; see docs/LOCAL_IMAGE_SETUP.md)")
    if refused:                         # or the owner sets it up, restarts and is refused again
        local += f" (and {refused})"
    # Local images the owner switched on and left half done are still theirs to finish.
    also_local = "" if reason == "local_image_disabled" else f"; for local images, {local}"
    missing = _approval_path(orch)
    runtime = getattr(orch, "cloud_images", None)
    if runtime is None:
        return f"no image backend is set up: {local}"
    keyed, rows = _cloud_image_keys(runtime), runtime.status()["providers"]
    if not keyed:
        note = f"no image backend is set up: {local}, or add a cloud image provider's key ({KEYS_NOTE})"
        return f"{note}; paid images also need you to {' and '.join(missing)}" if missing else note
    enabled = [name for name in keyed if rows[name]["enabled"]]
    if not enabled:
        # Last in the list, because the steps before it need a restart, and the gate then starts
        # from what ships: every cloud image plugin but OpenAI's is switched off again.
        plugins = " or ".join(
            f'"{BUILTIN_PLUGINS[plugin].name}" ({plugin}'
            f'{"" if BUILTIN_PLUGINS[plugin].enabled else "; again after each restart"})' for plugin in keyed.values())
        missing.append("restart the hub without safe mode, which switches every plugin off"
                       if safe_mode.enabled() else
                       f"switch the plugin {plugins} on (HUD → Admin → Plugin registry)")
    if missing:
        return f"a cloud image key is set, but paid images need you to {' and '.join(missing)}{also_local}"
    if any(rows[name]["configured"] for name in enabled):
        return None                     # asked for with cloud=true; local images stay off
    # What still declines is not a switch: it raises, and is reported as not checked.
    runtime._available(plugin=keyed[enabled[0]], probe_signing=False)
    return ("the DeepInfra key is set, but its model list was never read: ask for image_generate "
            f"with refresh_catalog and approve it{also_local}")


def _video_generate_note(orch: Any, _agent_id: str) -> str | None:
    from agents.core.cloud_image_runtime import _Declined
    from agents.core.creative import video_providers as vp

    missing = _approval_path(orch)
    also = f"; videos also need you to {' and '.join(missing)}" if missing else ""
    choice = vp.chosen()
    if not choice:
        return ("no video provider is chosen: add a key and press \"use for videos\" in HUD → Connect → "
                f"Integrations, or set JARVIS_VIDEO_PROVIDER{also}")
    runtime = getattr(orch, "cloud_videos", None)
    if runtime is None:
        return "video generation is not running on this hub (it needs the autonomy worker)"
    try:
        runtime._available(choice, probe_signing=False)
        reason = ""
    except _Declined as exc:
        reason = exc.reason
    except ValueError:
        if not missing:
            raise                       # the machinery, not a switch
        reason = ""
    if not reason and not missing:
        return None
    if reason == "credential_not_configured":
        return (f"{choice} is chosen for videos but has no key: set {vp.PROVIDERS[choice].key} "
                f"({KEYS_NOTE}){also}")
    if reason in ("", "enforced_mediation_unavailable"):
        return f"video requests need you to {' and '.join(missing or [MEDIATION_NOTE])}"
    return {"estop_engaged": "paused: the emergency stop is engaged",
            "video_generation_unavailable": PROFILE_NOTE}.get(reason, f"not available ({_code(reason)})")


def _video_analyze_note(orch: Any, agent_id: str) -> str | None:
    from agents.core.env_config import env_flag
    from agents.core.llm.data_handling import DataHandlingRefused
    from agents.core.llm.video_policy import (
        VideoPolicyRefused,
        authorization_check,
        describe_video_route_set,
    )

    try:
        routes = describe_video_route_set()
        if not routes:
            return ("no video model is set: set JARVIS_ROLE_VIDEO_PROVIDER, JARVIS_ROLE_VIDEO_MODEL "
                    "and JARVIS_ROLE_VIDEO_BASE_URL")
        missing = _approval_path(orch)
        if missing:
            return f"reading a video needs you to {' and '.join(missing)}"
        if any(not route.local for route in routes) and not env_flag("JARVIS_ROLE_VIDEO_ALLOW_REMOTE"):
            return ("the video model is not on this machine: set JARVIS_ROLE_VIDEO_ALLOW_REMOTE=1 to let "
                    "approved videos leave it, or choose a local model")
        for route in routes:
            # As a call that agreed to everything a call can agree to: what is refused then
            # is setup, not consent.
            authorization_check(route, allow_remote=True, confirm_expensive=True,
                                router=getattr(orch, "llm_router", None), actor=agent_id)
    except VideoPolicyRefused as exc:
        return f"the configured video model is refused: {exc}"          # fixed texts, no values
    except DataHandlingRefused:
        return ("the video model's data handling is not acknowledged: review it in HUD → Trust → Posture")
    return None


def _vision_note(_orch: Any, _agent_id: str) -> str | None:
    from agents.core.llm.vlm import VLMNotConfigured, resolve_vlm_config

    try:
        local = resolve_vlm_config().is_local
    except VLMNotConfigured as exc:
        return ("answers only a chat model that sees images in tool results: no image model is set up "
                f"({_code(exc.reason)}; JARVIS_VLM_BACKEND and JARVIS_VLM_MODEL)")
    return None if local else ("answers only a chat model that sees images in tool results: the image model is not on "
                               "this machine, so vision_analyze_cloud asks you for each picture")


def _speak_note(orch: Any, _agent_id: str) -> str | None:
    from agents.core.routers.media_director import get_director
    from agents.core.voice import speak_tool as speak

    missing = speak.missing_setup(get_director)
    says = {
        speak.REASON_DISABLED: "turn the Media Director on (JARVIS_MEDIA_DIRECTOR=1)",
        speak.REASON_UNAVAILABLE: "the Media Director could not start; the hub's log has the reason",
        speak.REASON_API_OFF: "turn the action API on (JARVIS_UNIFIED_ACTION_API=1)",
        speak.REASON_KERNEL_OFF: KERNEL_NOTE,
        speak.REASON_NO_ROOT: "name a media folder (JARVIS_MEDIA_ROOTS)",
        speak.REASON_TTS_UNAVAILABLE: ("install a speech engine (Piper, Kokoro or edge-tts; "
                                       "docs/FLAGS.md, `voice.local_only`)"),
        speak.REASON_UNRESOLVED: ("register a speaker that supports announce in the Media Director, "
                                  "with a driver for it (JARVIS_MEDIA_DRIVERS)"),
        speak.REASON_NO_DRIVER: "give that speaker a driver (JARVIS_MEDIA_DRIVERS)",
    }
    steps = [says.get(reason, _code(reason)) for reason in missing]
    if speak.REASON_DISABLED not in missing and (refused := _refused_request(orch, speak.SPEAK_KIND)):
        steps.append(refused)
    return "; ".join(steps) or None


_CHECKS: dict[str, Callable[[Any, str], str | None]] = {
    "image_generate": _image_note,
    "video_generate": _video_generate_note,
    "video_analyze": _video_analyze_note,
    "vision_analyze": _vision_note,
    "speak": _speak_note,
}


def provider_notes(orch: Any, offered: Iterable[str], *, agent_id: str = "") -> dict[str, str]:
    """``{tool: what to set up}`` for the offered tools whose provider cannot answer yet."""
    names = set(offered)
    notes: dict[str, str] = {}
    for name, check in _CHECKS.items():
        if name not in names:
            continue
        try:
            note = check(orch, agent_id)
        except Exception:
            # UNCHECKED sends the owner to the log, so the failure's own text has to be there.
            logger.warning("the setup of %s could not be checked", name, exc_info=True)
            note = UNCHECKED
        if note:
            notes[name] = note
    return notes


def switch_notes(patterns: Sequence[str] | None, registry: Iterable[str]) -> dict[str, str]:
    """A tool the channel's list names that is registered only with a switch on at boot."""
    named, known = set(patterns or ()), set(registry)
    return {name: f"not registered on this hub: set {switch} and restart the hub"
            for name, switch in BOOT_SWITCHES.items() if name in named and name not in known}


# ── MCP servers ──────────────────────────────────────────────────────────────


def _code(value: Any, fallback: str = "unknown") -> str:
    """The machine code *value* starts with; free text is never passed on."""
    head = str(value or "").split(":", 1)[0]
    return head if _CODE.fullmatch(head) else fallback


def _reaches(patterns: Sequence[str] | None, prefix: str) -> bool:
    """Whether one of *patterns* (None: no narrowing) can name a tool that starts with *prefix*."""
    if patterns is None:
        return True
    for pattern in patterns:
        literal = re.split(r"[*?\[]", pattern, maxsplit=1)[0]
        if literal.startswith(prefix) or (literal != pattern and prefix.startswith(literal)):
            return True
    return False


def _prefix(server: str) -> str:
    """How the model-facing name of each of *server*'s tools starts (a long one is cut)."""
    from agents.core.mcp import schema_normalize as names

    room = names.PROVIDER_NAME_MAX - names._DIGEST_CHARS - 1
    return f"{names.PROVIDER_NAME_PREFIX}{names._sanitize(server)}__"[:room]


def _named_server(pattern: str) -> str:
    """The server an ``mcp__<server>__…`` entry spells out, or "" when it spells none."""
    from agents.core.tool_profiles import MCP_TOOL_PREFIX

    if not pattern.startswith(MCP_TOOL_PREFIX):
        return ""
    server, separator, _tool = pattern[len(MCP_TOOL_PREFIX):].partition("__")
    return server if separator and server and not _GLOB_CHARS & set(server) else ""


def _down_note(srv: Any, name: str) -> str:
    if getattr(getattr(srv, "health", None), "state", None) == "connecting":
        return "not connected yet: it is starting"
    error = str(getattr(srv, "last_error", None) or "")
    code = _code(error, "connect_failed") if error else ""
    if code in {"oauth_required", "reauth_required", "token_origin_mismatch", "refresh_failed",
                "unauthorized"}:
        how = f"`nerva mcp login {name}`" if _LOGIN_NAME.fullmatch(name) else MCP_SCREEN
        return f"not connected: it needs you to sign in ({how})"
    if code == "secret_missing":
        return ("not connected: a saved key it needs is missing; remove it and install it again with "
                f"the key in {MCP_SCREEN}")
    if code == "transport_disabled":
        return ("not connected: servers over HTTP are off; set JARVIS_MCP_HTTP_CLIENT=1, restart the "
                f"hub and connect it in {MCP_SCREEN}")
    if code == "estop_engaged":
        return "not connected: the emergency stop is engaged"
    if code == "kill_switch_engaged":
        return "not connected: the kill switch is engaged"
    if not code or code == "closed_by_owner" or getattr(srv, "wanted", False) is not True:
        return f"not connected: connect it in {MCP_SCREEN}"
    return f"not connected: the last attempt failed ({code}); see {MCP_SCREEN}"


def _saved_servers(orch: Any) -> list[str]:
    """The names in ``mcp.servers``, as the start-up pass reads them."""
    getter = getattr(orch, "get_setting", None)
    rows = getter("mcp.servers", []) if callable(getter) else []
    names = [row.get("name") for row in rows if isinstance(row, Mapping)] if isinstance(rows, list) else []
    return sorted({name for name in names if isinstance(name, str) and name.strip()})


def _unloaded_note(orch: Any, name: str, lists: Mapping[str, Sequence[str]]) -> str:
    """How the saved server *name*, which this hub did not load, gets loaded; *lists* is the
    owner's load set as saved now. The HUD's list shows loaded servers only, so it is not
    the way."""
    from agents.core import load_set, safe_mode

    if safe_mode.enabled():
        return SAFE_MODE_NOTE
    then = f"then connect it in {MCP_SCREEN}"
    if name in lists["disabled"]:
        return ("saved but switched off: take it out of loadset.mcp_disabled (`nerva config`), restart "
                f"the hub, {then}")
    if not load_set.permits("mcp", name, lists=dict(lists)):
        return ("saved but switched off: add it to loadset.mcp_only (`nerva config`), restart the hub, "
                f"{then}")
    # A reload keeps the lists the hub started with; only a start reads them again.
    at_start = getattr(getattr(orch, "mcp", None), "saved_reload_load_set", None)
    if isinstance(at_start, Mapping) and not load_set.permits("mcp", name, lists=dict(at_start)):
        return f"saved but switched off when the hub started: restart the hub, {then}"
    return ("saved but not loaded: send /reload-mcp in the HUD chat and confirm its preview, or restart "
            f"the hub; {then}")


def server_notes(orch: Any, layers: Sequence[Sequence[str] | None], registry: Iterable[str],
                 *, listed: Sequence[str] | None = None) -> dict[str, str]:
    """``{server: note}`` for the MCP servers a look could use and cannot.

    *layers* are the lists a tool has to pass, all of them (None: that one narrows nothing);
    *listed* is the channel's own, whose entries may spell out a server the hub does not have.
    """
    from agents.core import load_set, safe_mode

    servers = getattr(getattr(orch, "mcp", None), "servers", None)
    servers = servers if isinstance(servers, Mapping) else {}
    names = list(registry)
    notes: dict[str, str] = {}
    prefixes: dict[str, str] = {}
    for name, srv in sorted(servers.items()):
        if getattr(srv, "session_scope", None):
            continue                    # an editor's server, for its own conversation only
        name = str(name)
        prefix = prefixes[name] = _prefix(name)
        if not all(_reaches(layer, prefix) for layer in layers):
            continue
        # Started at its first use (H556): its tools are offered, so nothing is missing.
        dormant = getattr(srv, "dormant", None)
        asleep = callable(dormant) and dormant() is True
        if srv.is_connected() is not True and not asleep:
            notes[name] = _down_note(srv, name)
        elif not any(tool.startswith(prefix) and all(
                layer is None or any(fnmatch.fnmatchcase(tool, item) for item in layer)
                for layer in layers) for tool in names):
            notes[name] = (("not started yet" if asleep else "connected") + ", but no tool of it can be offered here: the name may be wrong, its "
                           f"trust tier ({_code(str(srv.trust).replace('-', '_')).replace('_', '-')}) may "
                           f"refuse them, or their definitions are held for review; see {MCP_SCREEN}")
    unloaded = [name for name in _saved_servers(orch) if name not in servers]
    lists = load_set.declared("mcp") if unloaded else {}
    for name in unloaded:
        prefix = prefixes[name] = _prefix(name)
        if all(_reaches(layer, prefix) for layer in layers):
            notes[name] = _unloaded_note(orch, name, lists)
    for pattern in listed or ():
        server = _named_server(pattern)
        if not server or server in notes or any(_reaches((pattern,), p) for p in prefixes.values()):
            continue
        if not all(_reaches(layer, f"mcp__{server}__") for layer in layers):
            continue
        notes[server] = SAFE_MODE_NOTE if safe_mode.enabled() else (
            f"no MCP server has this name on this hub: install it from the catalog in {MCP_SCREEN} or with "
            "`nerva mcp install` (`nerva mcp catalog` lists the reviewed ones)")
    return notes


__all__ = ["BOOT_SWITCHES", "UNCHECKED", "provider_notes", "server_notes", "switch_notes"]
