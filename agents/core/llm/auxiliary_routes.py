"""H379 — owner-approved cloud routes for background work, one per auxiliary task.

Every auxiliary task runs on this machine unless the owner names a cloud provider for it
in ``llm.auxiliary_routes`` (empty as shipped). A route is ``{"provider": id, "model": id}``;
an empty model takes the provider profile's own cheap default (``default_aux_model``, or
``default_vision_model()`` for the vision role).

A route is permission to try, never a way around the agent policy. ``generate_auxiliary``
decides after the policy: every agent of the conversation must be allowed a cloud by
``router.get_agent_policy`` (``frigga``, ``ultron`` and ``howard`` never are), and the caller
must know which agents those are. The agents that READ a message do not say whose words are
IN it, so a title or a recall question also needs the text to be exactly what was sent to
start the turn (``own_message``, ``_own_words``), and a summary needs that of every message,
and replies made from nothing but the conversation (``TurnSources``, ``ConversationAgents``).
Anything unknown, private, a guest's, a strict-local hub or turn, or a missing consent keeps
the call on the local model, and the reason is kept for the panel. The decision is taken again at every physical request.

``review``, ``soul_description``, ``oneshot`` and the acquisition tasks never leave: their
input is not bounded to agents that may use a cloud.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ..env_config import env_flag, env_str
from .job_selection import current_selection
from .providers import get_profile, list_profiles

logger = logging.getLogger("jarvis.llm.auxiliary_routes")

SETTING = ("llm", "auxiliary_routes")
VISION = "vision"
#: The tasks that may be given a cloud provider.
CLOUD_TASKS = ("session_title", "query_rewrite", "compression")
#: The others, and why the owner is not offered a cloud for them.
LOCAL_ONLY = MappingProxyType({
    "review": "It reads whole conversations and writes memory, so it stays on this machine.",
    "acquisition_capability": "It writes code that this machine will run, so it stays on this machine.",
    "acquisition_draft": "It drafts a plan from your own goal, so it stays on this machine.",
    "soul_description": "It reads an agent's identity file, so it stays on this machine.",
    "oneshot": "Side questions and plugin calls can carry any conversation, so they stay on this machine.",
})
#: What leaves this machine when a task is given a cloud provider.
_FROM_YOU = (": whatever is sent from the chat page, the terminal, an API client or a channel, pasted and piped "
             "text included.")
SENDS = MappingProxyType({
    "session_title": "The first message of a new conversation, to name it" + _FROM_YOU,
    "query_rewrite": "Your current message, to phrase the memory search" + _FROM_YOU,
    "compression": ("Earlier turns of a conversation held on a channel, to summarise them. Never a conversation "
                    "that has a message from the chat page, the terminal or an API client, a message you did not "
                    "send yourself, or an answer that drew on a tool, saved memory, looked-up data, a file or a "
                    "command."),
    "vision": "The image and the question asked about it.",
})
#: What the vision role's resolvers can use from a saved choice.
VISION_PROVIDERS = ("openrouter", "deepinfra")
#: These pick an image model from their own catalog when none is named.
_CATALOG_VISION = frozenset({"deepinfra"})
ROUTE_PREFIX = "cloud-background:"
MAX_MODEL = 256

#: Why a configured route did not run, by code. Shown as is by the panel.
HOLDS = MappingProxyType({
    "strict_local": "This hub is set to strict local.",
    "cloud_off": "Cloud use is switched off (llm.cloud_fallback is never).",
    "local_turn": "This turn may use only a model on this machine.",
    "task_off": "This task is switched off.",
    "provider_unavailable": "The provider has no key on this hub, or its route was refused.",
    "agent_local": "An agent in this conversation may only use the local model.",
    "unknown_conversation": "The hub cannot say which agents this text came from.",
    "model_not_approved": "The model is not on an agent's approved list.",
    "composed": "The text is not only a message you sent: another part of the hub or a file added to it.",
    "mixed_sources": ("An earlier answer drew on more than this conversation (a tool, saved memory, a lookup, a file or "
                      "a command), so the hub cannot say whose words it repeats."),
    "private_turn": "The turn read private memory.",
    "guest": "The turn belongs to a guest.",
    "web_history": "The conversation has web chat turns, which leave only with your choice on each message.",
    "address": "The provider now answers from another address than the one you accepted.",
    "consent": "The provider's data handling, or today's cloud limit, refused it.",
    "failed": "The provider did not answer.",
    "data_ack": "Acknowledge this provider's data handling under Trust before it is used.",
    "environment": "The vision settings in the environment decide; the saved choice is not used.",
})
#: The settings that must be on for the task to run at all.
FEATURES = MappingProxyType({
    "session_title": ("memory.session_titles",),
    "query_rewrite": ("memory.recall_enabled", "memory.recall_query_rewrite"),
    "compression": ("memory.context_compression", "memory.compression_summarizer"),
})


class RouteConfigError(ValueError):
    """The saved background routes cannot be read or are not valid."""


class RouteHeld(RuntimeError):
    """A configured cloud route that this call may not use."""

    def __init__(self, code: str):
        super().__init__(HOLDS[code])
        self.code = code


@dataclass(frozen=True)
class AuxRoute:
    task: str
    provider: str
    model: str
    source: str            # "managed setting" | "profile" | "fallback"
    default_model: bool    # the model is the provider's own default
    host: str = ""         # H635: a row of the task's fallback list, and the host accepted for it


@dataclass(frozen=True)
class Caller:
    """Who the work is for, captured while the turn is still bound."""

    principal: Any = None
    origin: str | None = None


def capture_caller() -> Caller:
    from agents.core.action_origin import current_action_origin
    from agents.core.orchestrator import current_principal

    return Caller(current_principal(), current_action_origin())


# ── what may be chosen ────────────────────────────────────────────────────────────

def text_provider(profile) -> bool:
    """A cloud chat provider that this hub can call per request; one reached by signing in
    (a subscription, an account) is not."""
    from .backend_factory import supports_chat_profile

    return (profile.auth_type != "oauth" and profile.answers_chats
            and profile.data_policy != "local" and supports_chat_profile(profile))


def provider_allowed(task: str, provider: object) -> bool:
    if not isinstance(provider, str):
        return False
    if task == VISION:
        return provider in VISION_PROVIDERS
    try:
        profile = get_profile(provider)
    except KeyError:
        return False
    return task in CLOUD_TASKS and profile.id == provider and text_provider(profile)


def default_model(task: str, provider: str) -> str:
    try:
        return get_profile(provider).resolve_aux_model(vision=task == VISION) or ""
    except KeyError:
        return ""


def routes_problem(value: object) -> str | None:
    """Why *value* is not a map of background routes, or None."""
    expected = ("auxiliary_routes: expected {task: {provider, model}} for "
                f"{', '.join((*CLOUD_TASKS, VISION))}, with a cloud provider this hub supports")
    if type(value) is not dict or len(value) > len(CLOUD_TASKS) + 1:
        return expected
    for task, row in value.items():
        if type(row) is not dict or set(row) != {"provider", "model"} or not provider_allowed(task, row["provider"]):
            return expected
        model = row["model"]
        if (not isinstance(model, str) or model != model.strip() or len(model) > MAX_MODEL
                or not model.isprintable() or any(ch.isspace() for ch in model)):
            return "auxiliary_routes: a model ID has at most 256 printable characters and no spaces"
        if (not model and not default_model(task, row["provider"])
                and not (task == VISION and row["provider"] in _CATALOG_VISION)):
            return f"auxiliary_routes: {row['provider']} has no default model for {task}; name one"
    return None


# ── what is chosen ────────────────────────────────────────────────────────────────

def saved_routes() -> tuple[dict[str, dict], set[str]]:
    """``(routes, tasks an administrator pinned)``. An invalid map raises: it names no
    provider, and the callers then stay local."""
    from agents.core import managed_scope, settings_db

    pin = settings_db.pin_in_force(*SETTING, managed_scope.setting_pin(*SETTING))
    pinned = {} if pin is None else pin[0]
    saved: Any = {}
    if Path(settings_db.DB_PATH).exists():
        try:
            found, saved = settings_db.read_raw_setting(*SETTING, readonly=True)
        except settings_db.SettingsUnreadable as exc:
            raise RouteConfigError("background routes unavailable") from exc
        if not found:
            saved = {}
    if routes_problem(saved) or routes_problem(pinned):
        raise RouteConfigError("invalid background routes")
    return {**saved, **pinned}, set(pinned)


def configured_route(task: str) -> AuxRoute | None:
    routes, pinned = saved_routes()
    row = routes.get(task)
    if row is None:
        return None
    model = row["model"] or default_model(task, row["provider"])
    return AuxRoute(task, row["provider"], model,
                    "managed setting" if task in pinned else "profile", not row["model"])


def cloud_route(task: str) -> AuxRoute | None:
    """The configured text route, or None: a store that cannot be read names no cloud."""
    if task not in CLOUD_TASKS:
        return None
    try:
        return configured_route(task)
    except Exception:  # noqa: BLE001 - fail closed: no readable choice means local
        logger.warning("background routes unreadable; %s stays local", task)
        return None


def fallback_routes(task: str) -> list[AuxRoute]:
    """H635: the cloud rows of the task's fallback list, in order."""
    from .fallback_settings import is_cloud_row, task_fallbacks

    if task not in CLOUD_TASKS:
        return []
    return [_row_route(task, row) for row in task_fallbacks(task) if is_cloud_row(row)]


def _row_route(task: str, row: dict) -> AuxRoute:
    return AuxRoute(task, row["provider"], row["model"], "fallback", False, row["host"])


def _still_chosen(route: AuxRoute) -> bool:
    return route in fallback_routes(route.task) if route.host else cloud_route(route.task) == route


def vision_from_environment() -> bool:
    """Whether an operator's vision variable decides, so that a saved choice does not."""
    return any(env_str(name, "").strip() for name in _VISION_ENV)


_VISION_ENV = ("JARVIS_ROLE_VISION_PROVIDER", "JARVIS_ROLE_VISION_MODEL", "JARVIS_ROLE_VISION_BASE_URL",
               "JARVIS_ROLE_VISION_KEY", "JARVIS_VLM_BACKEND", "JARVIS_VLM_URL")


def vision_env(name: str, read: Callable[[str, str], str]) -> str:
    """One vision-role variable, with the saved provider and model behind the environment.

    Any vision variable the operator set decides alone, as before; the saved choice is read
    only when none of them is set and the hub allows a cloud at all."""
    value = read(name, "")
    if value or name not in ("JARVIS_ROLE_VISION_PROVIDER", "JARVIS_ROLE_VISION_MODEL"):
        return value
    if any(read(other, "").strip() for other in _VISION_ENV) or hub_hold():
        return value
    try:
        route = configured_route(VISION)
    except Exception:  # noqa: BLE001 - an unreadable choice configures nothing
        return value
    if route is None:
        return value
    return route.provider if name.endswith("PROVIDER") else route.model


# ── the backend ───────────────────────────────────────────────────────────────────

def _router_backend(router, provider: str):
    """The router's own adapter for *provider*: same key pool, same consent scope."""
    if provider == "gemini":
        return getattr(router, "_gemini_backend", None)
    if provider == "anthropic":
        return getattr(router, "_claude_backend", None)
    if (provider == getattr(router, "_compatible_provider_id", "")
            and getattr(router, "_selected_provider_runtime", None) is None
            and getattr(router, "_custom_endpoint_runtime", None) is None):
        return getattr(router, "_compatible_backend", None)
    return None


def _provider_key(router, provider: str) -> tuple[object, str]:
    """What the provider's adapter is built from: its key pool (H372; the router replaces it
    when the owner changes a key), or its one key when it has none, and its address."""
    from .key_pools import router_pool

    profile, pool = get_profile(provider), router_pool(router, provider)
    keys = profile.auth_key() if pool is None else pool if pool.size else None
    return keys, str(profile.resolve_base_url() or "")


def _has_key(provider: str) -> bool:
    from .key_pools import configured

    return configured().get(provider, bool(get_profile(provider).auth_key()))


def route_backend(router, provider: str, model: str):
    """The adapter that serves *provider*, built once per key and address. No request."""
    from .backend_factory import construct_backend

    owned = _router_backend(router, provider)
    if owned is not None:
        return owned
    identity = _provider_key(router, provider)
    cache = getattr(router, "_auxiliary_backends", None)
    if cache is None:
        cache = router._auxiliary_backends = {}
    entry = cache.get(provider)
    if entry is not None and entry[0] == identity:
        return entry[1]
    settings = getattr(router, "_admin_setting", None)
    backend = None
    if identity[0]:
        pool = None if isinstance(identity[0], str) else identity[0]
        try:
            backend = construct_backend(provider, model=model, settings=settings, auth_pool=pool)
        except Exception as exc:  # noqa: BLE001 - a refused adapter is an unavailable provider
            logger.warning("background provider %s refused: %s", provider, type(exc).__name__)
    if backend is None:
        raise RouteHeld("provider_unavailable")
    cache[provider] = (identity, backend)
    if entry is not None:
        retire(router, entry[1])
    return backend


#: A replaced adapter is closed when its connections have been idle for this long: a request
#: under way keeps its connection, and a task that holds the adapter may still send another.
_RETIRE_IDLE = 600.0
_RETIRE_CHECK = 30.0


def _busy(client) -> bool:
    """Whether a request of *client* is under way (an answer still being read counts)."""
    transports = [getattr(client, "_transport", None), *getattr(client, "_mounts", {}).values()]
    transports += [inner for one in transports if (inner := getattr(one, "inner", None)) is not None]
    connections = [one for transport in transports
                   for one in getattr(getattr(transport, "_pool", None), "connections", ())]
    if any(not body.closed for transport in transports for body in getattr(transport, "_streams", ())):
        return True                               # a chosen provider's answer has a connection of its own
    return any(not (one.is_idle() or one.is_closed()) for one in connections)


def retire(router, backend) -> bool:
    """Take a replaced adapter out of use without cutting off what still runs on it (H372): it
    is closed once it has been idle for a while, or with the router. False when that cannot be
    arranged (no loop, no client), so that the caller closes it."""
    try:
        client = getattr(backend, "client", None)             # a signed provider's proves itself first
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    if not callable(getattr(client, "aclose", None)):
        return False
    waiting = router.__dict__.setdefault("_retired_clients", {})
    waiting[id(client)] = client

    def look(idle_since: float) -> None:
        if waiting.get(id(client)) is not client:
            return                                # the router closed it
        now = loop.time()
        if _busy(client):
            idle_since = now
        if now - idle_since < _RETIRE_IDLE:
            loop.call_later(_RETIRE_CHECK, look, idle_since)
            return
        waiting.pop(id(client))
        task = loop.create_task(client.aclose())
        _RETIRING.add(task)
        task.add_done_callback(_RETIRING.discard)

    loop.call_later(_RETIRE_CHECK, look, loop.time())
    return True


_RETIRING: set = set()


async def replace_backends(router) -> None:
    """Take every adapter built here out of use: re-detection builds them again from the
    current keys on next use, and a request under way ends on the one it began with."""
    cache = getattr(router, "_auxiliary_backends", None) or {}
    router._auxiliary_backends = {}
    for _identity, backend in cache.values():
        if not retire(router, backend):
            await router._close_backend(backend)


async def close_backends(router) -> None:
    """Close every adapter built here, and the ones already replaced (router shutdown)."""
    cache = getattr(router, "_auxiliary_backends", None) or {}
    router._auxiliary_backends = {}
    for _identity, backend in cache.values():
        await router._close_backend(backend)
    await close_retired(router)


async def close_retired(router) -> None:
    """Close what :func:`retire` still holds open (router shutdown)."""
    retired = getattr(router, "_retired_clients", None) or {}
    while retired:
        await router._close_backend(retired.popitem()[1])


def configured_backends(router):
    """``(backend, model)`` for each configured text route, so the data-handling panel can
    show its policy and take the owner's consent before the first call."""
    for task in CLOUD_TASKS:
        for route in (cloud_route(task), *fallback_routes(task)):
            if route is None:
                continue
            try:
                yield route_backend(router, route.provider, route.model), route.model
            except RouteHeld:
                continue


def features_off(task: str, setting: Callable[[str, Any], Any]) -> tuple[str, ...]:
    """The settings of *task* that are off, read with ``setting(key, default)``."""
    return tuple(key for key in FEATURES.get(task, ())
                 if not setting(key, key == "memory.session_titles"))


def hold_text(code: str | None, off: tuple[str, ...] = ()) -> str:
    if code == "task_off":
        return f"This task is switched off. Turn on {' and '.join(off)} under Settings to use it."
    return HOLDS.get(code or "", "")


def standing_hold(router, task: str, provider: str, model: str, *, off: tuple[str, ...] = ()) -> str | None:
    """What keeps a saved route from running at all, whoever is talking. No request.
    *off* names the task's own settings that are switched off."""
    from .data_handling import needs_acknowledgment

    if task == VISION and vision_from_environment():
        return "environment"
    if held := hub_hold():
        return held
    if task == VISION:
        return None if _has_key(provider) else "provider_unavailable"
    if off:
        return "task_off"
    try:
        return "data_ack" if needs_acknowledgment(router, route_backend(router, provider, model), model) else None
    except Exception:  # noqa: BLE001 - no router, no key or no consent store: it cannot run
        return "provider_unavailable"


# ── the decision ──────────────────────────────────────────────────────────────────

def _policy_hold(router, route: AuxRoute, agents) -> str | None:
    """The agent policy, first and always: no other permission can come before it."""
    from .hybrid_router import LOCAL_ONLY_AGENTS, POLICY_LOCAL

    if not agents:
        return "unknown_conversation"
    policy = getattr(router, "get_agent_policy", None)
    approved = getattr(router, "is_model_approved", None)
    if not callable(policy) or not callable(approved):
        return "unknown_conversation"
    if any(agent in LOCAL_ONLY_AGENTS or policy(agent) == POLICY_LOCAL for agent in agents):
        return "agent_local"
    if not all(approved(agent, route.model) for agent in agents):
        return "model_not_approved"
    return None


def hub_hold() -> str | None:
    """What keeps every background route on this machine, whatever the task."""
    from agents.core import safe_mode

    from .local_turn import held
    from .physical_local import physical_local_required

    if env_flag("JARVIS_STRICT_LOCAL", False):
        return "strict_local"
    if physical_local_required() or held():     # held: this turn read bank figures
        return "local_turn"     # asked before a request is built: a refused one ends the turn
    try:
        mode = safe_mode.get_value("llm", "cloud_fallback", "on-demand")
    except Exception:  # noqa: BLE001 - an unreadable mode allows no cloud
        return "cloud_off"
    return "cloud_off" if mode not in ("on-demand", "always") else None


def hold_reason(router, route: AuxRoute, agents, caller: Caller) -> str | None:
    """Why this call stays local, or None. Pure: nothing is sent or recorded."""
    from agents.core.memory.second_brain import private_context_active
    from agents.core.security.credential_scope import KIND_PROVIDER, allowed

    held = _policy_hold(router, route, agents) or hub_hold()
    if held:
        return held
    if private_context_active():
        return "private_turn"
    if not allowed(KIND_PROVIDER, route.provider, principal=caller.principal, origin=caller.origin):
        return "guest"
    if not _still_chosen(route):
        return "consent"        # the owner changed or withdrew it while the call was prepared
    return None


_LAST: dict[str, dict] = {}
_LAST_LOCK = threading.Lock()


def note_outcome(task: str, *, local: bool, reason: str = "", provider: str = "", model: str = "", tried=()) -> None:
    """The receipt of one run: who answered (empty: nobody), and each model that did not and why."""
    with _LAST_LOCK:
        _LAST[task] = {"route": "local" if local else "cloud", "reason": reason, "at": time.time(),
                       "provider": provider, "model": model, "tried": [dict(row) for row in tried]}


def last_outcome(task: str) -> dict | None:
    """Where the configured task last ran in this process, and what held it back."""
    with _LAST_LOCK:
        row = _LAST.get(task)
        return dict(row) if row else None


#: H261: the last models that failed a task, newest first, one row per model and address.
_FAILED: dict[str, list[dict]] = {}
MAX_FAILED = 4


def note_failed(task: str, provider: str, model: str, place: str, reason: str) -> None:
    """A model that was to do *task* did not. *place* is the address it was asked at (a local
    origin or a cloud host), never a path; *reason* is the hub's own words. A model ID that
    is an address or looks like a key is left out."""
    from agents.core import settings_db

    if "://" in model or settings_db._looks_like_credential(model):
        model = ""
    row = {"provider": provider, "model": model, "place": place, "reason": reason[:200], "at": time.time()}
    name = ("provider", "model", "place")
    with _LAST_LOCK:
        rows = _FAILED.get(task, [])
        known = bool(rows) and all(rows[0][key] == row[key] for key in (*name, "reason"))
        _FAILED[task] = [row, *(old for old in rows if any(old[key] != row[key] for key in name))][:MAX_FAILED]
    logger.log(logging.DEBUG if known else logging.WARNING, "background task %s failed: %s at %s (%s)",
               task, provider or "local", place or "no address", row["reason"])


def last_failures(task: str) -> list[dict]:
    """What failed for *task* since the hub started, newest first."""
    with _LAST_LOCK:
        return [dict(row) for row in _FAILED.get(task, [])]


# ── whose words are in the text ───────────────────────────────────────────────────

_OWN_MESSAGE: ContextVar[str | None] = ContextVar("jarvis_own_message", default=None)
_TURN_AGENTS: ContextVar[frozenset[str] | None] = ContextVar("jarvis_turn_agents", default=None)
MAX_CONVERSATIONS = 512
MAX_OWN_MESSAGES = 4096


@contextmanager
def own_message(text: str | None):
    """A channel that received *text* from a person says so for the turn it starts.

    Only such a text, or the message of a request to the chat route (``_own_words``), may be
    titled or reworded by a cloud. A workflow step, a room, a webhook or a timer hands the hub
    text that was put together (another agent's reply is often inside), says nothing here,
    and stays local."""
    token = _OWN_MESSAGE.set(text if isinstance(text, str) else None)
    try:
        yield
    finally:
        _OWN_MESSAGE.reset(token)


def _own_words() -> str | None:
    """What was sent to start this turn, alone; None when no entrance said so.

    A request to the chat route counts whoever makes it (the desktop, the terminal, an API
    client): its message is what the caller addressed to the agent, and the hub cannot tell
    a typed sentence from a pasted or piped one. The owner is told so when choosing."""
    from agents.core import chat_cloud_history

    web = chat_cloud_history.web_message()
    return _OWN_MESSAGE.get() if web is None else web


def background_prompt(task: str, message: str) -> str:
    """The one prompt *task* builds from *message*; "" for a task that reads more."""
    if task == "session_title":
        from agents.core.session_titles import title_prompt

        return title_prompt(message)
    if task == "query_rewrite":
        from agents.core.memory.query_rewrite import rewrite_prompt

        return rewrite_prompt(message)
    return ""


def _prompt_hold(task: str, prompt: str) -> str | None:
    """A one-message task sends the person's own message and nothing else."""
    if task == "compression":
        return None             # its sources are checked per stored turn (ConversationAgents)
    words = _own_words()
    return None if words and prompt and prompt == background_prompt(task, words) else "composed"


def _digest(text: object) -> str:
    return hashlib.sha256(str(text).encode("utf-8", "surrogatepass")).hexdigest()


def _as_kept(text: object) -> object:
    """A message as the conversation keeps it (H495): what the rows are compared with."""
    from agents.core.security.store_scrub import scrub_stored_text

    return scrub_stored_text(text) if isinstance(text, str) else text


#: Tools whose answers come from the owner's own folders. They say which file they read
#: (:func:`note_file`), and whoever relies on a conversation decides whether it may.
FILE_TOOLS = frozenset({"file_read", "file_list", "file_search", "file_write", "file_patch"})
#: Refusals in which nothing answered: the hub's own words about a call not made. A refusal
#: that is not here may quote somebody, as an owner hook's reason does (``hook_blocked``).
_HUB_REFUSALS = frozenset({
    "approval_required", "too_many_tool_calls", "tool_not_allowed", "bad_tool_arguments", "tool_cap_reached",
    "job_lifecycle_blocked", "job_toolset_not_allowed", "plan_mode", "kernel_denied", "guardian_denied",
    "cloud_history_disclosure_required"})
#: What a conversation can hold beside the owner's typed text and answers made from it alone
#: (``ConversationAgents.other_text``), by code. ``unknown``: not followed from its first message.
OTHER_TEXT = ("unknown", "message", "reply", "lookup", "memory", "project", "prompt", "steer", "tool_text", "tool")


class TurnSources:
    """What the models of one turn were given, so a reply can be told apart from one that may
    repeat words from outside its conversation (core memory, a connector's data, a file).

    Followed as a chain, so a new block in a prompt is refused until someone allows it: the
    builder vouches for a turn text made only of the message, its conversation and the hub's
    fixed notes; the agent vouches for the prompt it wraps around a vouched text; and the
    generation, which reads the prompt last, marks the turn when that prompt was not vouched.

    Two questions are kept apart. ``mixed`` holds back a cloud summary, so any tool counts.
    ``other`` is the first thing (an :data:`OTHER_TEXT` code) that was neither the owner's
    typed text nor made from it; there a file tool is noted by its path in ``files`` instead,
    and the hub's own facts about the owner's approvals do not count."""

    __slots__ = ("message", "session_id", "_plain", "_typed", "_why", "read", "mixed", "other", "files")

    def __init__(self, message: str, session_id: str = "") -> None:
        self.message = message
        self.session_id = session_id
        self._plain: set[str] = set()
        self._typed: set[str] = set()
        self._why: dict[str, str] = {}  # for a text not vouched for: what it holds, when known
        self.read = False           # a model was asked at all
        self.mixed = False
        self.other = ""
        self.files: set[str] = set()

    def vouch(self, text: str) -> None:
        self._plain.add(_digest(text))

    def vouched(self, text: str) -> bool:
        return _digest(text) in self._plain

    def vouch_typed(self, text: str) -> None:
        self._typed.add(_digest(text))

    def vouched_typed(self, text: str) -> bool:
        return _digest(text) in self._typed

    def holds(self, text: str, code: str) -> None:
        if code:
            self._why[_digest(text)] = code

    def held(self, text: str) -> str:
        return self._why.get(_digest(text), "")

    def note(self, code: str) -> None:
        self.other = self.other or code


_SOURCES: ContextVar[TurnSources | None] = ContextVar("jarvis_turn_sources", default=None)


def turn_text_built(text: str, message: str, added, *, approvals: str = "", why: str = "") -> None:
    """*text* was composed for an agent from *message*, its conversation and the *added*
    parts, which are everything that is not one of the hub's fixed notes. *approvals* is the
    one of them that says how the owner answered this conversation's cards. *why* names what
    is in the parts (an :data:`OTHER_TEXT` code); it counts once a model reads the text."""
    sources = _SOURCES.get()
    if sources is None:
        return
    sources.holds(text, why)
    if message != sources.message:
        return
    if not any(added):
        sources.vouch(text)
    if not any(part for part in added if part != approvals):
        sources.vouch_typed(text)


def cloud_text_built(text: str, message: str, added) -> None:
    """The same for the text a web chat sends to a model that is not on this computer
    (``chat_cloud_history.cloud_prompt``): *message*, the turns of this chat the owner sent
    along, the hub's fixed notes and *added*. It answers only for the owner's typed text; a
    web chat's summaries never leave, so ``mixed`` stays as it was."""
    sources = _SOURCES.get()
    if sources is not None and message == sources.message and not any(added):
        sources.vouch_typed(text)


def prompt_built(prompt: str, text: str, plain: str) -> None:
    """An agent wrapped *text* into *prompt*. *plain* is that prompt with the hub's own frame
    only: one that says anything more, by whatever block, is not vouched for."""
    sources = _SOURCES.get()
    if sources is None:
        return
    sources.holds(prompt, sources.held(text))
    if prompt != plain:
        return
    if sources.vouched(text):
        sources.vouch(prompt)
    if sources.vouched_typed(text):
        sources.vouch_typed(prompt)


def prompt_read(prompt: str) -> None:
    """*prompt* goes to a model that answers this turn, the first one or one that stands in."""
    sources = _SOURCES.get()
    if sources is not None:
        sources.read = True
        if not sources.vouched(prompt):
            sources.mixed = True
        if not sources.vouched_typed(prompt):
            sources.note(sources.held(prompt) or "prompt")


def note_other_source(code: str = "prompt") -> None:
    """Something outside the conversation reached this turn's models by another way."""
    sources = _SOURCES.get()
    if sources is not None:
        sources.mixed = True
        sources.note(code)


def turn_sources_mixed() -> None:
    """This turn's reply may not be summarised in a cloud; the text is the hub's own facts
    about the owner's approvals, so it is not :data:`OTHER_TEXT`."""
    sources = _SOURCES.get()
    if sources is not None:
        sources.mixed = True


def note_other_text(code: str) -> None:
    """Text that is neither the owner's nor made from it reached this turn. Said where it
    enters, so the reason is known; a cloud summary has its own rule and is not held here."""
    sources = _SOURCES.get()
    if sources is not None:
        sources.note(code)


def note_file(path: str) -> None:
    """A file tool answered from *path*, with every link already followed; "" when unknown."""
    sources = _SOURCES.get()
    if sources is not None:
        sources.files.add(path)


def note_tool_answer(name: str, result: object, *, ran: bool = True) -> None:
    """A model of this turn is about to read *result*, whoever produced it. *ran* is false
    for an answer made without calling the tool: then its name says nothing about the text."""
    refused = (isinstance(result, dict) and result.get("ok") is False
               and result.get("reason") in _HUB_REFUSALS)
    if not refused and not (ran and name in FILE_TOOLS):
        note_other_text("tool")


def turn_other_text(session_id: str) -> tuple[str, frozenset[str]]:
    """What the turn running now has read beside the owner's typed text, as an
    :data:`OTHER_TEXT` code ("" for nothing), and the files it read. A turn of another
    conversation, or one whose prompt nobody followed to a model, is ``unknown``."""
    sources = _SOURCES.get()
    if sources is None or not session_id or sources.session_id != session_id or not sources.read:
        return "unknown", frozenset()
    return sources.other, frozenset(sources.files)


class _Conversation:
    __slots__ = ("agents", "hold", "own", "replies", "other", "typed", "files")

    def __init__(self) -> None:
        self.agents: set[str] = set()
        self.hold = ""              # why its text never leaves again, once something said so
        self.own: set[str] = set()  # digests of the messages an entrance vouched for
        self.replies: set[str] = set()  # digests of the replies made from this conversation alone
        self.other = ""             # the first text in it that is not the owner's, for good
        self.typed: set[str] = set()    # digests of the replies made from the owner's text alone
        self.files: set[str] = set()    # the files those replies were also made from


class ConversationAgents:
    """Whose words a conversation holds, for conversations this process has followed from
    their first message.

    The stored history names only the agent that signed a reply, not the ones a combined
    reply was made from, nor where a message came from. So every message is noted before it
    is stored: one that is not exactly what the owner sent, a guest's, or a web chat's
    (whose turns leave only by the choice on each message) holds the conversation for good,
    also after the row itself was dropped or summarised. So does every reply that a turn did
    not vouch for: one made with a tool, saved memory or looked-up data, and one no model
    wrote (a command, a skill, another part of the hub). A conversation met half way (a
    restart, a copy, a resumed session) is unknown, and unknown stays local. In memory only
    and bounded.

    :meth:`other_text` answers a second question from the same evidence: whether everything
    in a conversation is the owner's own typed text and answers made from that alone. The
    timed permission for file edits (``autonomy/chat_edits.py``) runs only on a yes. A web
    chat may be such a conversation, although its text never leaves."""

    def __init__(self) -> None:
        self._known: OrderedDict[str, _Conversation | None] = OrderedDict()

    async def note_message(self, memory, session_id: str, text: str, channel: str, *, owner: bool) -> None:
        """*text* is about to be stored as a user message. Never raises."""
        from agents.core.chat_cloud_history import web_turn_active
        from agents.core.session_runtime import turn_is_the_hubs_own

        _SOURCES.set(TurnSources(text, session_id if isinstance(session_id, str) else ""))
        if not isinstance(session_id, str) or not session_id:
            return
        if session_id not in self._known:
            try:
                fresh = await memory.get_history(session_id, 1) == []
            except Exception:  # noqa: BLE001 - an unreadable conversation is an unknown one
                fresh = False
            self._known.setdefault(session_id, _Conversation() if fresh else None)
            while len(self._known) > MAX_CONVERSATIONS:
                self._known.popitem(last=False)
        self._known.move_to_end(session_id)
        known = self._known[session_id]
        if known is None:
            return
        if not (known.hold and known.other):   # a row stored since by anything but a followed turn
            try:
                self._check_rows(session_id, known, await memory.get_history(session_id))
            except Exception:  # noqa: BLE001 - what cannot be read cannot be vouched for
                self.hold(session_id, "mixed_sources")
                known.other = known.other or "unknown"
        if str(channel or "").strip().lower() == "web" or web_turn_active():
            self.hold(session_id, "web_history")
        if _own_words() != text or len(known.own) >= MAX_OWN_MESSAGES:
            self.hold(session_id, "composed")
        elif not owner:
            self.hold(session_id, "guest")
        else:
            known.own.add(_digest(_as_kept(text)))
            if not turn_is_the_hubs_own():      # a recurring instruction comes in like a web chat's message
                return
        known.other = known.other or "message"

    def note_agents(self, session_id: str, agents) -> None:
        """*agents* are about to answer in *session_id*."""
        agents = frozenset(agent for agent in agents if isinstance(agent, str) and agent)
        _TURN_AGENTS.set(agents)
        known = self._known.get(session_id)
        if known is not None:
            known.agents.update(agents)

    def note_reply(self, session_id: str, text: str, *, plain: bool) -> None:
        """*text* is about to be stored as this turn's reply; *plain* is false when the
        caller knows of a tool or a lookup."""
        known, sources = self._known.get(session_id), _SOURCES.get()
        if known is None:
            return
        if (plain and sources is not None and sources.read and not sources.mixed
                and len(known.replies) < MAX_OWN_MESSAGES):
            known.replies.add(_digest(_as_kept(text)))
        else:
            self.hold(session_id, "mixed_sources")
        if (sources is not None and sources.read and not sources.other and sources.session_id == session_id
                and len(known.typed) < MAX_OWN_MESSAGES):
            known.typed.add(_digest(_as_kept(text)))
            known.files.update(sources.files)
        else:
            known.other = known.other or (sources.other if sources is not None else "") or "reply"

    def _check_rows(self, session_id: str, known: _Conversation, rows) -> None:
        for row in rows:
            digest, media = _digest(row.get("content")), row.get("media")
            if row.get("role") == "user":
                if media or digest not in known.own:
                    self.hold(session_id, "composed")
                    known.other = known.other or "message"
                continue
            if media or row.get("tools") or digest not in known.replies:
                self.hold(session_id, "mixed_sources")
            if media or digest not in known.typed:
                known.other = known.other or "reply"

    def hold(self, session_id: str, code: str) -> None:
        """Nothing of *session_id* leaves from now on; the first reason is kept."""
        known = self._known.get(session_id)
        if known is not None and not known.hold:
            known.hold = code

    def of(self, session_id: str) -> frozenset[str] | None:
        known = self._known.get(session_id)
        return None if known is None else frozenset(known.agents)

    async def in_history(self, memory, session_id: str, names) -> frozenset[str] | None:
        """The agents of the whole stored conversation, or :class:`RouteHeld` when a turn of
        it may hold anyone else's words. A reply not signed by an agent of *names* makes it
        unknown."""
        from .hybrid_router import LOCAL_ONLY_AGENTS

        known = self._known.get(session_id)
        if known is None:
            return None
        if known.agents & LOCAL_ONLY_AGENTS:
            return frozenset(known.agents)
        try:
            rows = await memory.get_history(session_id)
        except Exception:  # noqa: BLE001
            return None
        self._check_rows(session_id, known, rows)
        if known.hold:
            raise RouteHeld(known.hold)
        signed = {row.get("agent_id") for row in rows if row.get("role") != "user"}
        return known.agents | signed if all(name in names for name in signed) else None

    def other_text(self, session_id: str, rows) -> tuple[str, frozenset[str]]:
        """What *rows*, every stored turn of the conversation, hold beside the owner's own
        typed messages and answers made from them alone: "" when each one is vouched for,
        else an :data:`OTHER_TEXT` code. With it, the files the answers were made from too."""
        known = self._known.get(session_id)
        if known is None:
            return "unknown", frozenset()
        self._check_rows(session_id, known, rows)
        return known.other, frozenset(known.files)


def turn_agents() -> frozenset[str] | None:
    """The agents that will read this turn's message; None outside a turn."""
    return _TURN_AGENTS.get()


# ── accounting ────────────────────────────────────────────────────────────────────

def ledger_name(task: str) -> str:
    """The task's own row in the cost ledger."""
    return f"background:{task}"


class _Meter:
    def __init__(self) -> None:
        self.usages: list = []
        self.dispatched = 0

    def count(self, request) -> None:
        from agents.core.turn_usage import _generation_request

        if _generation_request(request):
            self.dispatched += 1


@contextmanager
def metered(task: str, model: str, route: str, *, session_id: str = "", provider: str = ""):
    """Charge what the provider reported for this call to the task's ledger row. A request
    that was sent and never certified is one unmeasured call, not a zero."""
    from .usage_context import text_usage_scope

    meter = _Meter()
    try:
        with text_usage_scope(meter.usages.append):
            yield meter
    finally:
        _charge(task, model, route, session_id, meter, provider)


def _charge(task, model, route, session_id, meter, provider="") -> None:
    from agents.core import cost_tracker

    try:
        measured = 0
        for usage in meter.usages:
            if getattr(usage, "counts_complete", None) is False or not (
                    usage.reported or getattr(usage, "counts_complete", None) is True):
                continue
            measured += 1
            cost_tracker.record(
                ledger_name(task), usage.input_tokens + usage.cache_read + usage.cache_write,
                usage.output_tokens, model=model or cost_tracker.UNPRICED_MODEL, route=route,
                session_id=session_id, purpose=ledger_name(task), provider_usage=True, endpoint=provider or None,
                requests=usage.each)
        if meter.dispatched > measured:
            cost_tracker.record_unmeasured(ledger_name(task), session_id=session_id,
                                           purpose=ledger_name(task), calls=meter.dispatched - measured)
    except Exception:  # noqa: BLE001 - accounting never fails the work
        logger.warning("background usage not recorded for %s", task, exc_info=True)


# ── the call ──────────────────────────────────────────────────────────────────────

def _request_check(router, route, origin, agents, caller, meter):
    """Every physical request again: the destination, the model and the whole decision."""
    from agents.core.turn_usage import _generation_request, _wire_model

    from .data_handling import DataHandlingRefused
    from .model_roles import _origin

    def check(request):
        if (_origin(str(request.url)) != origin or not _generation_request(request)
                or _wire_model(request) != route.model):
            raise DataHandlingRefused("background destination changed")
        if hold_reason(router, route, agents, caller):
            raise DataHandlingRefused("background route is no longer allowed")
        meter.count(request)

    return check


async def _generate_cloud(router, route: AuxRoute, *, agents, caller, session_id, system, prompt,
                          max_tokens, temperature, summary_idle=None) -> str:
    from agents.core import chat_cloud_history
    from agents.core.turn_usage import model_usage_scope

    from . import data_handling
    from .base import is_degraded_reply
    from .fallback_settings import endpoint_host
    from .model_roles import _origin

    held = hold_reason(router, route, agents, caller) or _prompt_hold(route.task, prompt)
    if held:
        raise RouteHeld(held)
    backend = route_backend(router, route.provider, route.model)
    target = data_handling.resolve(router, backend, route.model)
    native, profile = data_handling._provider(router, backend)
    address = (getattr(native, "_signed_base", None) or getattr(native, "base_url", None)
               or getattr(native, "endpoint", None) or profile.default_base_url)
    origin = _origin(address)
    if route.host and endpoint_host(address) != route.host:
        raise RouteHeld("address")
    if target.provider != route.provider or not target.scope or origin is None:
        raise RouteHeld("provider_unavailable")
    label = ROUTE_PREFIX + route.provider
    call = {"model": route.model, "prompt": prompt, "system": system,
            "max_tokens": max_tokens, "temperature": temperature}
    with (chat_cloud_history.background_dispatch(route.task, prompt, target, route.model, origin),
          metered(route.task, route.model, label, session_id=session_id, provider=route.provider) as meter,
          data_handling.auxiliary_request_scope(
              router, backend, route.model, role=route.task,
              request_check=_request_check(router, route, origin, agents, caller, meter)),
          model_usage_scope(model=route.model, route=label, primary=False)):
        if route.task == "compression":
            from agents.core.compaction_hold import DEFAULT_IDLE, stream_summary

            answer = await stream_summary(backend, DEFAULT_IDLE if summary_idle is None else summary_idle, **call)
        else:
            answer = await backend.generate(**call)
    if not isinstance(answer, str) or not answer.strip() or is_degraded_reply(answer):
        raise RouteHeld("failed")
    return answer


async def generate_auxiliary(
    router, task: str, *, agents: Callable[[], Awaitable[frozenset[str] | None]],
    caller: Caller | None = None, session_id: str = "", system: str, prompt: str,
    max_tokens: int, temperature: float, summary_idle: float | None = None,
    json_schema: dict | None = None, on_cloud: Callable[[], None] | None = None,
) -> str:
    """One background answer, on the owner's cloud route when this call may use it and on
    the strict-local rail otherwise.

    *agents* names every agent the conversation belongs to; ``None`` (or nobody) means the
    caller cannot say, and the call stays local, as it does when *agents* raises
    :class:`RouteHeld`. *on_cloud* is told when the answer came from a cloud.

    The chosen model is asked first, then the owner's list for this task (H635), then the
    task's own local model if it was not the chosen one. Without a list a cloud failure falls
    back to the local model and a local failure never falls forward to a cloud."""
    from . import auxiliary_chain
    from .auxiliary_text import generate_local_auxiliary
    from .fallback_settings import task_fallbacks

    route = cloud_route(task) if current_selection() is None else None
    rows = task_fallbacks(task) if current_selection() is None else []
    request = {"system": system, "prompt": prompt, "max_tokens": max_tokens, "temperature": temperature,
               "summary_idle": summary_idle, "json_schema": json_schema}
    if route is None and not rows:
        return await generate_local_auxiliary(router, task, **request)
    who, asked = caller or capture_caller(), []

    async def conversation():
        if not asked:
            asked.append(await agents())
        return asked[0]

    def cloud_step(one: AuxRoute):
        async def ask(_on_token):
            return await _generate_cloud(
                router, one, agents=await conversation(), caller=who, session_id=session_id, system=system,
                prompt=prompt, max_tokens=max_tokens, temperature=temperature, summary_idle=summary_idle)

        return auxiliary_chain.Step(one.provider, one.host or _provider_place(one.provider), one.model, ask, cloud=True)

    steps = auxiliary_chain.row_steps(router, task, rows, request, lambda row: cloud_step(_row_route(task, row)))
    own = auxiliary_chain.own_step(router, task, request)
    steps = [own, *steps] if route is None else [cloud_step(route), *steps, own]
    return await auxiliary_chain.in_order(router, task, steps, on_cloud=on_cloud, resting=bool(rows))


def _provider_place(provider: str) -> str:
    from .fallback_settings import provider_host

    return provider_host(provider)


# ── what the owner sees ───────────────────────────────────────────────────────────

def public_origin(url: object) -> str:
    """``scheme://host[:port]`` of an address: never a path, userinfo or query."""
    from .model_roles import _DEFAULT_PORTS, _origin

    origin = _origin(str(url or ""))
    if origin is None:
        return ""
    scheme, host, port = origin
    host = f"[{host}]" if ":" in host else host
    return f"{scheme}://{host}" + (f":{port}" if port != _DEFAULT_PORTS[scheme] else "")


def provider_choices() -> list[dict]:
    """Every provider a background task can be given, with its cheap and vision defaults."""
    from .key_pools import configured

    rows, keyed = [], configured()
    for profile in list_profiles():
        text, vision = text_provider(profile), profile.id in VISION_PROVIDERS
        if not text and not vision:
            continue
        policy, note = profile.data_policy_for(profile.default_aux_model)
        rows.append({"id": profile.id, "name": profile.display_name, "configured": keyed.get(profile.id, bool(profile.auth_key())),
                     "text": text, "vision": vision,
                     "default_model": profile.resolve_aux_model(),
                     "default_vision_model": profile.resolve_aux_model(vision=True),
                     "base_url": public_origin(profile.resolve_base_url() or ""),
                     "data_policy": policy, "data_policy_note": note})
    return rows


__all__ = [
    "AuxRoute", "CLOUD_TASKS", "Caller", "ConversationAgents", "FEATURES", "FILE_TOOLS", "HOLDS", "LOCAL_ONLY",
    "OTHER_TEXT", "ROUTE_PREFIX", "RouteConfigError",
    "RouteHeld", "SENDS", "SETTING", "TurnSources", "VISION", "background_prompt", "capture_caller", "close_backends", "close_retired", "cloud_route",
    "cloud_text_built",
    "configured_backends", "configured_route", "default_model", "features_off", "generate_auxiliary", "hold_reason",
    "fallback_routes", "hold_text", "hub_hold", "last_failures", "last_outcome", "ledger_name", "metered", "note_failed", "note_file", "note_other_source",
    "note_other_text", "note_outcome", "note_tool_answer", "own_message", "prompt_built",
    "prompt_read", "provider_allowed", "provider_choices", "public_origin", "route_backend", "routes_problem", "saved_routes",
    "standing_hold", "turn_agents", "turn_other_text", "turn_sources_mixed", "turn_text_built", "vision_env", "vision_from_environment",
]
