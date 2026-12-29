"""selection_proof.py — which models answer here now, and proof that one uses its saved key (H208).

Questions the settings cannot answer:

* :func:`in_use` — the routes the *running* router would send a chat to: the local model
  server, the chosen cloud provider (or Gemini, when none is chosen) and Anthropic; for each
  the model, the host, the key's name and at most its last four characters, and whose chats
  use it. It is read off the live router, never off the settings, so a choice that did not
  take effect (no key, a stale endpoint consent) shows as chosen and not usable, with why.
  Where the settings choose something else than what runs, the row says so (:func:`_compare`)
  and a check of it is not called proven.
  "Whose chats" is the router's own answer too: it is asked where each agent's message would
  go (:func:`_ask`), so no second copy of its rules can say something else.
* :func:`prove` — the owner asks for one real call. One short fixed message (nothing of the
  owner's) goes through the same backend object, the same data-handling gate and the same
  spending limit as a chat message, and :mod:`wire_witness` looks at the request as it
  leaves: the host it goes to, the model named in it, and whether its authentication header
  carries the key that is saved now. The provider's answer says the rest.

* :func:`prove_cache` — whether the provider really gives the discount on context it has seen
  before (H363). The same long, meaningless text goes through the route twice, and the result
  sets the provider's own counters against what the cost meter took for the two calls.

* :func:`try_choice` — the same two questions about a provider and model the owner has not
  chosen yet (H360), asked of a copy of the router that has taken the choice.

A proof is refused, with nothing sent, where no chat could take the route: ``JARVIS_STRICT_LOCAL``,
the daily spending limit reached, a missing key, or no agent the router sends there (with
``llm.cloud_fallback`` at ``never`` that is a provider no cloud or Claude agent uses). It
never tries another provider. The call is billed like any other and is in the cost meter as
``connection_check``. The last result is kept in memory for the page and is dropped the
moment the provider, the model, the address or the key changes: it proves that key only.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import hashlib
import hmac
import json
import logging
import secrets
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from . import local_keys

logger = logging.getLogger("jarvis.selection_proof")

MESSAGE = "This is a connection check from Nerva. Reply with the single word: ready."
SYSTEM = "You are answering a connection check. Reply with one word."
MAX_TOKENS = 256          # a reasoning model spends some before its first visible word
TIMEOUT_SECONDS = 90
METER_NAME = "connection_check"
#: Header names a model request carries its key in, after any scheme word.
_KEY_HEADERS = ("authorization", "x-api-key", "x-goog-api-key", "api-key")
_IN_FLIGHT = threading.Lock()
#: Salt of this process, so a kept fingerprint says nothing about a key.
_SALT = secrets.token_bytes(32)
_LAST: dict[str, tuple[str, dict]] = {}


class ProofRefused(Exception):
    """Nothing was sent; the message says why, in words for the owner."""

    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


@dataclass
class Route:
    """One route of the live router. ``backend`` and ``keys`` never leave this module."""

    id: str                    # "local" | "cloud" | "anthropic"
    provider: str
    name: str
    model: str
    route: str
    address: str = ""
    backend: Any = field(default=None, repr=False)
    key_name: str = ""
    keys: tuple[str, ...] = field(default=(), repr=False)
    key_kind: str = "key"      # "key" | "sign-in" | "none"
    comparable: bool = True    # whether ``keys`` is what the request's key must be one of
    sign_in: str = field(default="", repr=False)    # which sign-in this is; its access token changes by the hour
    problem: str = ""          # why it cannot answer, "" when it can
    when: str = ""
    used: bool = False         # whether some chat can take it
    behind: str = ""           # what the settings choose instead, when this is not it
    other: str = ""            # the model they choose, when the owner can put it in use here
    chosen: bool = True        # False: a check of this route proves another model than the chosen one

    @property
    def host(self) -> str:
        return _authority(self.address)

    def shown_key(self) -> dict:
        return {"kind": self.key_kind, "name": self.key_name,
                "hint": _hint(self.keys[0]) if len(self.keys) == 1 and not _external(self.key_name) else None}

    def public(self) -> dict:
        kept = _LAST.get(self.id)
        same = kept is not None and hmac.compare_digest(kept[0], _fingerprint(self))
        cached = _LAST.get(f"{self.id}:cache")
        if cached is not None and not hmac.compare_digest(cached[0], _fingerprint(self)):
            cached = None
        return {"id": self.id, "provider": self.provider, "name": self.name, "model": self.model,
                "host": self.host, "ready": not self.problem, "problem": self.problem, "when": self.when,
                "behind": self.behind, "other_model": self.other,
                "key": self.shown_key(),
                "last_proof": kept[1] if same else None,
                "caches": _asks_for_caching(self.backend), "last_cache_check": cached[1] if cached else None}


def _authority(address: str) -> str:
    try:
        parts = urlsplit(address)
        host = parts.hostname or ""
        host = f"[{host}]" if ":" in host else host
        usual = {"http": 80, "https": 443}.get(parts.scheme)      # a Host header leaves it out
        return f"{host}:{parts.port}" if parts.port and parts.port != usual else host
    except ValueError:
        return ""


def _external(name: str) -> bool:
    """Whether an external secret source supplies *name* (H254): no character of it is shown."""
    from agents.core.security.secret_sources.leases import LEASES

    return LEASES.read(name)[0]


def _hint(value: str) -> str | None:
    from agents.core.integration_keys import HINT_MIN_LENGTH

    return f"…{value[-4:]}" if len(value) >= HINT_MIN_LENGTH else None


def _fingerprint(route: Route) -> str:
    material = json.dumps([route.provider, route.model, route.address, route.key_name, sorted(route.keys), route.behind,
                           route.sign_in])
    return hmac.new(_SALT, material.encode("utf-8"), hashlib.sha256).hexdigest()


# ── which routes there are ───────────────────────────────────────────────────────

def _profile(provider: str):
    from .providers import get_profile

    try:
        return get_profile(provider)
    except KeyError:
        return None


def _address(backend: Any, profile: Any) -> str:
    return str(getattr(backend, "_signed_base", None) or getattr(backend, "base_url", None)
               or getattr(backend, "endpoint", None) or getattr(profile, "default_base_url", "") or "")


def key_names(provider: str) -> tuple[str, ...]:
    """The environment names *provider*'s key is read from, first one first."""
    profile = _profile(provider)
    if profile is None:
        return ()
    return tuple(profile.env_vars) or ((profile.auth_env,) if profile.auth_env else ())


#: Shown in the place of a key's name when every key of the pool was added in Nerva itself.
ADDED_KEYS = "a key added in Nerva"


def key_pool(provider: str) -> dict | None:
    """``{"name", "count"}`` of the pool that chats with *provider* use instead of a saved key."""
    from agents.core.env_config import env_str

    profile = _profile(provider)
    several = f"{profile.auth_env}S" if profile is not None and profile.auth_env else ""
    if not several or not env_str(several).strip():      # asked for every row of the page
        return None
    name, keys = _saved_key(provider)
    return {"name": name, "count": len(keys)} if keys and name == several else None


def _saved_key(provider: str) -> tuple[str, tuple[str, ...]]:
    """``(name, keys)`` in effect now: of a provider with a key pool (H372) every key of it, as
    the router uses them (several from ``*_API_KEYS``, the ones added in Nerva, without the
    removed ones). A name bound to an external secret source (H254) is the only place its key
    comes from, as for the router."""
    from agents.core.env_config import env_str
    from agents.core.security.secret_sources.leases import LEASES

    from . import key_pools

    names = LEASES.homes(key_names(provider))
    if any(p.id == provider for p in key_pools.pooled_profiles()):
        name, keys = key_pools.names_and_keys(provider)
        if keys:
            return name or ADDED_KEYS, tuple(keys)
        return (names[0] if names else ""), ()
    for name in names:
        value = env_str(name, "").strip()
        if value:
            return name, (value,)
    return (names[0] if names else ""), ()


def _custom_key(runtime: Any) -> tuple[str, ...]:
    if runtime.endpoint.auth_type == "none":
        return ()
    try:
        return (runtime.service._credentials().read(runtime.service._binding(runtime.endpoint),
                                                    runtime.choice.credential_generation),)
    except Exception as exc:  # noqa: BLE001 — unreadable: nothing can be shown to match it
        logger.warning("the saved key of a named endpoint could not be read (type=%s)", type(exc).__name__)
        return ()


def _local(router: Any) -> Route:
    from agents.core.session_runtime import PROVIDER_LABELS

    backend = getattr(router, "_backend", None)
    provider = str(getattr(router, "_backend_name", "") or "")
    if backend is None or provider not in PROVIDER_LABELS:
        return Route("local", "", "Local model", "", "local", key_kind="none",
                     problem="No local model server answers. Start LM Studio or Ollama, or set its address below.")
    address = _address(backend, _profile(provider))
    key = local_keys.key_for(address)           # H382
    return Route("local", provider, PROVIDER_LABELS[provider],
                 str(getattr(router, "_local_model", "") or getattr(router, "active_model", "") or ""),
                 "local", address, backend, key_name=local_keys.KEYS[provider] if key else "",
                 keys=(key,) if key else (), key_kind="key" if key else "none")


def _compatible(router: Any, provider: str) -> Route:
    """The provider chosen in the cloud slot, usable or not."""
    backend = getattr(router, "_compatible_backend", None)
    model = str(getattr(router, "_compatible_model", "") or "")
    profile = getattr(backend, "profile", None) or _profile(provider)
    route = Route("cloud", provider, getattr(profile, "display_name", "") or provider, model, "cloud-compatible",
                  _address(backend, profile), backend)
    runtime = getattr(backend, "_custom_endpoint_runtime", None)
    if runtime is not None:
        route.name, route.address = runtime.endpoint.name, runtime.endpoint.base_url
        route.keys = _custom_key(runtime)
        route.key_name = "its saved key" if runtime.endpoint.auth_type != "none" else ""
        route.key_kind = "key" if runtime.endpoint.auth_type != "none" else "none"
    elif provider == "chatgpt-plan":
        from agents.core import chatgpt_connection

        account, route.sign_in, _access = chatgpt_connection.signed_in()
        route.key_kind = "sign-in"
        route.key_name = f"your ChatGPT sign-in{f' ({account})' if account else ''}"
        # The router keeps its adapter after the sign-in has ended, and no chat can use it then.
        try:
            covered = chatgpt_connection.selected_chat_generation(model)
        except chatgpt_connection.ConnectionError:
            covered = None
        if covered is None or covered != getattr(backend, "generation", None):
            backend = None
    elif getattr(backend, "_selected_provider_runtime", None) is not None:
        # Only the package's own runtime may read its key; the wire shows that one was sent.
        route.key_name, route.comparable = "the key saved for its package", False
    else:
        route.key_name, route.keys = _saved_key(provider)
    refusal = getattr(router, "_routing_refusal", "")
    if backend is None and refusal:
        route.problem = f"It is chosen, but {refusal}."       # H583: its routing constraints
    elif backend is None:
        route.problem = (
            "It is chosen, but the endpoint, its key or your consent for it is not usable. Activate it again below."
            if provider.startswith("custom") else
            "It is chosen, but you are not signed in, or the sign-in no longer covers this model. Sign in, or choose "
            "the model again, on the ChatGPT plan row below."
            if provider == "chatgpt-plan" else
            "It is chosen, but no model is set for it." if not model else
            f"It is chosen, but no key is set ({route.key_name})." if not route.keys else
            "It is chosen, but Nerva refused to set it up with this key or address. The hub's log says why.")
    return route


# ── what the settings choose ─────────────────────────────────────────────────────

_SOON = "The hub takes it over within half a minute."


def _compare(router: Any, found: list[Route]) -> None:
    """Mark each route whose model or provider is not the one the settings choose, and add
    the chosen provider when no route holds it: what runs is never shown as what was chosen."""
    from .hybrid_router import DEFAULT_CLAUDE_MODEL, DEFAULT_GEMINI_FLASH_MODEL, DEFAULT_LOCAL_MODEL

    setting = getattr(router, "_admin_setting", None)
    if not callable(setting):
        return
    by_id = {route.id: route for route in found}

    def differs(route: Route | None, wanted: str) -> None:
        if route is not None and route.model != wanted:
            route.behind = f"The settings choose {wanted}; the running hub still uses {route.model}. {_SOON}"
            route.chosen = False

    local = by_id["local"]
    wanted = str(setting("default_model", DEFAULT_LOCAL_MODEL))
    if local.backend is not None and local.model != wanted:
        if wanted in (getattr(router, "_served_models", None) or ()):
            local.behind = f"The settings choose {wanted}, which {local.name} offers too; the running hub uses {local.model}."
            local.other, local.chosen = wanted, False
        else:
            # The value Nerva ships with is nobody's choice: the server's own model answers.
            from agents.core.settings_db import DEFAULTS

            shipped = [row["value"] for row in DEFAULTS if (row["category"], row["key"]) == ("llm", "default_model")]
            local.chosen = wanted in (DEFAULT_LOCAL_MODEL, *shipped)
            local.behind = f"The settings name {wanted}, which {local.name} did not list, so {local.model} answers."
            if not local.chosen:
                local.behind += " Load it there, then save it again in the settings."
    differs(by_id.get("anthropic"), str(setting("claude_model", DEFAULT_CLAUDE_MODEL)))
    gemini = next((route for route in found if route.provider == "gemini"), None)
    differs(gemini, str(setting("gemini_model", DEFAULT_GEMINI_FLASH_MODEL)))
    if getattr(router, "_custom_endpoint_required", False) or getattr(router, "_selected_provider_required", False):
        return                  # an owner's endpoint or a signed package goes before the pair
    provider, model = (str(setting(key, "")) for key in ("compatible_provider", "compatible_model"))
    held = str(getattr(router, "_compatible_provider_id", "") or "")
    cloud = by_id.get("cloud")
    if held == provider:
        if held:
            differs(cloud, model)
    elif cloud is not None:
        now = f"The settings choose {_named(provider)}{f' ({model})' if model else ''}" if provider else \
            "The settings no longer choose it"
        cloud.behind, cloud.chosen = f"{now}; the running hub still uses {cloud.name}. {_SOON}", False
    elif provider:
        found.append(Route("cloud", provider, _named(provider), model, "cloud-compatible",
                           problem=f"It is chosen in the settings, and the running hub does not use it yet. {_SOON}"))


# ── whose chats take them ────────────────────────────────────────────────────────

@dataclass
class _Asked:
    """The router's answers: for each situation, ``agent -> [(backend, model), ...]`` (several
    for a Mixture-of-Agents preset)."""

    agents: frozenset[str]
    ordinary: dict[str, list]
    long: dict[str, list]              # longer than the local limit; empty when there is none
    longest: dict[str, list]           # longer than the limit of the smaller Gemini model
    heavy: dict[str, list]             # a request the router calls demanding
    alone: dict[str, list]             # no local model server answers
    committee: str = ""                # the preset that answers some of them
    chosen: str = ""                   # the model web chats were set to with /model


def _members(backend: Any, model: str) -> list:
    proposers = getattr(backend, "_proposers", None)
    if proposers is not None:
        return [*((member[1], member[2]) for member in proposers), (backend._agg_backend, backend._agg_model)]
    scoped = type(backend).__name__ == "_ScopedBackend"
    return [(backend._backend if scoped else backend, model)]


#: Set while the router is only asked: what it logs about a real message is not true then.
_ASKING: contextvars.ContextVar[bool] = contextvars.ContextVar("selection_asking", default=False)
logging.getLogger("jarvis.llm.hybrid").addFilter(lambda _record: not _ASKING.get())


def _where(router: Any, agents: frozenset[str], message: str) -> dict[str, list]:
    from .hybrid_router import judged_by

    out, asking = {}, _ASKING.set(True)
    try:
        for agent in agents:
            try:
                with judged_by(None):
                    backend, model, _route = router.preview_backend(agent, message)
            except Exception:  # noqa: BLE001  # nosec B112 — the router refuses this agent's chat: it goes nowhere
                continue
            out[agent] = _members(backend, model)
    finally:
        _ASKING.reset(asking)
    return out


def _ask(router: Any, orch: Any) -> _Asked | None:
    """Where the router would send each agent's web message now. Reads only: nothing is sent,
    and what depends on no local server answering is asked of a copy."""
    from agents.core import session_runtime

    from .hybrid_router import HEAVY_KEYWORDS, _registry_policies
    from .moa import get_active_preset_name
    from .tokenizer import MessageOfSize

    if not callable(getattr(router, "preview_backend", None)):
        return None
    agents = frozenset(_registry_policies()) | frozenset(getattr(orch, "agents", None) or ())
    limits = [limit if isinstance(limit, int) and limit < sys.maxsize else 0
              for limit in (getattr(router, "_local_max", 0), getattr(router, "_flash_max", 0))]
    without = copy.copy(router)
    without._backend, without._local_available, without._ollama_available = None, False, False
    without._moa_backend_cache = {}
    # A model the owner set for every web chat (/model … --global, or the channel's) goes first.
    with session_runtime.peek(orch, channel="web", session="", once=False) as frame:
        asked = _Asked(
            agents=agents, ordinary=_where(router, agents, MESSAGE),
            long=_where(router, agents, MessageOfSize(limits[0] + 1)) if limits[0] else {},
            longest=_where(router, agents, MessageOfSize(max(limits) + 1)) if limits[1] else {},
            heavy=_where(router, agents, sorted(HEAVY_KEYWORDS)[0]),
            alone=_where(without, agents, MESSAGE), chosen=frame.label)
    if any(len(members) > 1 for members in asked.ordinary.values()):
        asked.committee = str(get_active_preset_name() or "")
    return asked


def _takes(asked: dict[str, list], route: Route, model: str | None = None) -> frozenset[str]:
    """The agents whose message goes to *route*'s server, for *model* (None: any model)."""
    def same(backend: Any) -> bool:
        if backend is route.backend:
            return True
        # Ollama as the main server and as howard's own is two objects for one address.
        return (route.id == "local" and type(backend) is type(route.backend)
                and _address(backend, None) == _address(route.backend, None))

    return frozenset(agent for agent, members in asked.items()
                     if any(same(backend) and model in (None, named) for backend, named in members))


def _join(names) -> str:
    names = sorted(names)
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def _who(agents: frozenset[str], everyone: frozenset[str]) -> str:
    rest = everyone - agents
    if not rest:
        return "every agent"
    return f"every agent except {_join(rest)}" if len(rest) < len(agents) else _join(agents)


def _held_at_never(router: Any) -> str:
    """"" unless automatic use of the cloud is off; else what holds it off."""
    if getattr(router, "_cloud_fallback_mode", "never") != "never":
        return ""
    try:
        from agents.core.settings_db import get_value

        saved = str(get_value("llm", "cloud_fallback", "") or "")
    except Exception:  # noqa: BLE001 — the router's own mode is what counts
        saved = "never"
    return ('the setting llm.cloud_fallback is "never"' if saved in ("", "never") else
            "the system profile or safe mode of this hub turns automatic use of the cloud off")


def _fallback_rows(router: Any) -> list[dict]:
    """The owner's fallback list (H374) as far as a chat may go along it now: the cloud rows
    only where the hub lets a failed reply move on to a cloud model."""
    from agents.core.env_config import env_flag

    from .fallback_settings import local_fallbacks

    cloud = getattr(router, "_cloud_fallback_mode", "never") != "never" and not env_flag("JARVIS_STRICT_LOCAL", False)
    return [row for row in local_fallbacks() if cloud or "origin" in row]


def fallbacks(router: Any) -> list[str]:
    """That list for the page: what is tried, in order, when a model in use fails."""
    if router is None:
        return []
    return [f"{_named(row['provider'])} ({row['model']})" for row in _fallback_rows(router)]


def _named(provider: str) -> str:
    return str(getattr(_profile(provider), "display_name", "") or provider)


def _describe(router: Any, asked: _Asked, route: Route, others: list[Route]) -> str:
    """Whose chats use *route*, in the words of the page."""
    from agents.core.env_config import env_flag

    from . import cloud_spend

    everyone, says = asked.agents, []
    now = _takes(asked.ordinary, route, route.model)
    if now:
        says.append(f"Chats with {_who(now, everyone)} use it.")
    limit = getattr(router, "_local_max", 0)
    clauses: dict[frozenset[str], list[str]] = {}
    for more, because in ((_takes(asked.long, route, route.model), f"a message is longer than {limit} tokens"),
                          (_takes(asked.alone, route, route.model), "no local model answers")):
        if more - now:
            clauses.setdefault(more, []).append(because)
    for more, because in clauses.items():
        says.append(f"Chats with {_who(more, everyone)} use it when {' or '.join(because)}.")
    if route.id == "local":
        for other in others:
            if away := _takes(asked.ordinary, other):
                says.append(f"Chats with {_who(away, everyone)} go to {other.name}"
                            f"{' as well' if away & now else ' instead'}.")
    # The same server and key, another model: the deep one, howard's own, Gemini Pro, /model's.
    for where, when in ((asked.ordinary, ""), (asked.heavy, " for a demanding request"),
                        (asked.longest, " for a very long message")):
        for model in sorted({named for members in where.values() for _backend, named in members}):
            if model != route.model and (them := _takes(where, route, model)) and not (
                    when and them <= _takes(asked.ordinary, route, model)):
                says.append(f"Chats with {_who(them, everyone)} use its model {model}{when}.")
    if route.id != "local":
        never = _held_at_never(router)
        if env_flag("JARVIS_STRICT_LOCAL", False):
            return "Chats do not use it: this hub is strictly local (JARVIS_STRICT_LOCAL)."
        if spent := cloud_spend.refusal(router):
            return f"Chats do not use it now. {spent}"
        if moves := [row["model"] for row in _fallback_rows(router)
                     if row["provider"] == route.provider and "origin" not in row]:
            says.append(f"A failed reply of another model moves on to {_join(moves)} here (your fallback list).")
        if not says:
            return f"No chat uses it now{': ' + never if never else ''}."
        if never and now:
            says.append(f"No other agent does: {never}.")
    if asked.committee:
        says.append(f'The Mixture-of-Agents preset "{asked.committee}" is active: it asks several models for one reply.')
    if asked.chosen:
        says.append(f"Web chats are set to {asked.chosen} with /model.")
    return " ".join(says) or "No chat uses it now."


def _reachable(router: Any, asked: _Asked, route: Route, orch: Any) -> bool:
    """Whether some chat can take *route*: an agent's own, or one set to its model with /model."""
    from agents.core import session_runtime

    if any(_takes(where, route) for where in (asked.ordinary, asked.long, asked.longest, asked.alone)):
        return True
    if route.id == "local":
        return True
    allowed = session_runtime._setting(orch, session_runtime.CLOUD_SETTING, False) is True
    return session_runtime.cloud_problem(router, route.provider, route.model, allowed=allowed) is None


# ── the list ─────────────────────────────────────────────────────────────────────

def _found(router: Any) -> list[Route]:
    """Every route the live router holds, the local one first."""
    from .providers import stands_alone

    out = [_local(router)]
    chosen = str(getattr(router, "_compatible_provider_id", "") or "")
    owned = bool(getattr(router, "_custom_endpoint_required", False)
                 or getattr(router, "_selected_provider_required", False))
    if chosen or owned:
        out.append(_compatible(router, chosen or "custom"))
    gemini = getattr(router, "_gemini_backend", None)
    # The router's own rule: these choices are refused when they cannot answer; for any other
    # one, Gemini answers in its place when it has a key.
    alone = owned or stands_alone(chosen)
    if gemini is not None and (not chosen or out[-1].backend is None) and not alone:
        name, keys = _saved_key("gemini")
        out.append(Route("cloud" if not chosen else "gemini", "gemini", "Gemini",
                         str(getattr(router, "_gemini_model", "") or ""), "cloud",
                         _address(gemini, _profile("gemini")), gemini, name, keys))
    claude = getattr(router, "_claude_backend", None)
    if claude is not None:
        name, keys = _saved_key("anthropic")
        out.append(Route("anthropic", "anthropic", "Anthropic", str(getattr(router, "_claude_model", "") or ""),
                         "claude", _address(claude, _profile("anthropic")), claude, name, keys))
    return out


def routes(router: Any, orch: Any = None) -> list[Route]:
    """Every route of the live router, and whose chats take it."""
    if router is None:
        return []
    found = _found(router)
    _compare(router, found)
    asked = _ask(router, orch)
    for route in found:
        if asked is None or route.backend is None:
            continue
        route.used = _reachable(router, asked, route, orch)
        route.when = _describe(router, asked, route, [r for r in found if r.backend is not None and r is not route])
        if route.id == "gemini":
            route.when += f" It stands in because {found[1].name} cannot answer."
    return found


def in_use(router: Any, orch: Any = None) -> list[dict]:
    """The routes as the page shows them; never a key."""
    return [route.public() for route in routes(router, orch)]


# ── the proof ────────────────────────────────────────────────────────────────────

@dataclass
class _Seen:
    """What one outgoing request was. The key itself is compared and forgotten."""

    host: str
    model: str
    carried: bool
    matches: bool


def _look(request: Any, route: Route) -> _Seen:
    from agents.core.turn_usage import _wire_model

    keys = route.keys
    if route.key_kind == "sign-in":          # read as the request leaves: the send may have renewed it
        from agents.core.chatgpt_connection import signed_in

        keys = signed_in()[2:]

    presented = ""
    for name in _KEY_HEADERS:
        value = request.headers.get(name, "")
        if value:
            presented = value.rsplit(" ", 1)[-1]
            break
    digest = hashlib.sha256(presented.encode("utf-8", "replace")).digest()
    matches = [hmac.compare_digest(digest, hashlib.sha256(key.encode("utf-8", "replace")).digest()) for key in keys]
    # A named endpoint is dialled at the address it was checked at; its name is in Host.
    host = request.headers.get("host", "") or _authority(str(request.url))
    return _Seen(host, str(_wire_model(request) or ""), bool(presented), bool(presented) and any(matches))


def _refusal(router: Any, route: Route) -> tuple[str, str] | None:
    from agents.core.env_config import env_flag

    from . import cloud_spend

    if route.problem:
        return "not_ready", route.problem
    if not route.model:
        return "no_model", f"No model is set for {route.name}."
    if route.id == "local":
        return None
    if env_flag("JARVIS_STRICT_LOCAL", False):
        return "not_allowed", "This hub is strictly local (JARVIS_STRICT_LOCAL), so no cloud provider is used."
    if problem := cloud_spend.refusal(router):
        return "not_allowed", problem
    if not route.used:
        never = _held_at_never(router)
        return "not_allowed", (f"No chat uses {route.name}: {never}. Change that, then check again." if never else
                               f"No chat uses {route.name} now, so there is nothing to prove.")
    return None


async def prove(router: Any, route_id: str, orch: Any = None) -> dict:
    """Send the check through *route_id* and say what left and what came back."""
    return await _prove(router, route_id, orch, _send, "")


async def prove_cache(router: Any, route_id: str, orch: Any = None) -> dict:
    """Send one long text through *route_id* twice, and set what the provider counted against
    what the cost meter took."""
    return await _prove(router, route_id, orch, _send_twice, ":cache")


async def _prove(router: Any, route_id: str, orch: Any, send: Any, kept_as: str) -> dict:
    route = next((r for r in await asyncio.to_thread(routes, router, orch) if r.id == route_id), None)
    if route is None:
        raise ProofRefused("not_in_use", "This provider does not answer chats now. Choose it first, then check it.")
    refused = await asyncio.to_thread(_refusal, router, route)
    if refused:
        raise ProofRefused(*refused)
    if kept_as and not _asks_for_caching(route.backend):
        raise ProofRefused("no_caching", f"Nerva does not ask {route.name} to keep a text in its cache, so there is "
                                         "nothing to check here.")
    if not _IN_FLIGHT.acquire(blocking=False):
        raise ProofRefused("busy", "Another check is running. Wait for its answer.")
    try:
        result = await send(router, route)
    finally:
        _IN_FLIGHT.release()
    _LAST[f"{route.id}{kept_as}"] = (_fingerprint(route), result)
    return result


# ── a choice tried before it is made (H360) ──────────────────────────────────────

#: Where the router keeps the adapter and the model of each model setting.
_SLOTS = {"compatible_model": ("_compatible_backend", "_compatible_model"),
          "gemini_model": ("_gemini_backend", "_gemini_model"),
          "claude_model": ("_claude_backend", "_claude_model")}


def _as_if_chosen(router: Any, profile: Any, model: str) -> tuple[Any, Any]:
    """``(copy of the router, adapter)`` as they would be with *profile* and *model* chosen:
    built from the declaration by the factory the router itself uses. The live router, its
    adapters and the settings stay as they are. The caller closes the adapter."""
    from .backend_factory import BackendUnavailable, NotConfigured, construct_backend
    from .key_pools import router_pool
    from .provider_routing import ProviderRoutingInvalid

    if profile.closed_models and model not in profile.closed_models:
        raise ProofRefused("no_model", f"{profile.display_name} takes only {_join(profile.closed_models)} here.")
    try:
        backend = construct_backend(profile.id, model=model, settings=router._admin_setting,
                                    auth_pool=router_pool(router, profile.id))
    except NotConfigured:
        raise ProofRefused("not_ready", f"No key is set for {profile.display_name} ({profile.auth_env}). "
                                        "Save it first.") from None
    except BackendUnavailable as exc:
        if isinstance(exc.__cause__, ProviderRoutingInvalid):       # H583
            raise ProofRefused("not_ready", f"Nothing was sent: {exc.__cause__.why}.") from None
        raise ProofRefused("not_ready", f"Nerva refuses to set up {profile.display_name} with this key or "
                                        "address.") from None
    shadow = copy.copy(router)
    shadow._moa_backend_cache = {}
    slot, name = _SLOTS[profile.model_setting]
    setattr(shadow, slot, backend)
    setattr(shadow, name, model)
    if profile.compatible_choice:
        # The choice would end one of the owner's endpoints or of a signed package.
        shadow._compatible_provider_id = profile.id
        shadow._custom_endpoint_runtime, shadow._custom_endpoint_required = None, False
        shadow._selected_provider_runtime, shadow._selected_provider_required = None, False
        shadow._check_selected_cloud_route = lambda _backend, _model, _route: None
    if slot == "_claude_backend":
        shadow._claude_available = True
    else:
        shadow._cloud_available = True
    return shadow, backend


async def try_choice(router: Any, provider: str, model: str, orch: Any = None, *, send: bool = False) -> dict:
    """What choosing *provider* and *model* would do, with nothing chosen: whose chats would
    use it, at which address and with which key; with *send*, one real call through it."""
    from . import selection_guards
    from .model_facts import facts

    profile = _profile(provider)
    if router is None or not callable(getattr(router, "_admin_setting", None)):
        raise ProofRefused("not_ready", "The hub's model router is not running yet.")
    if profile is None or not profile.answers_chats or profile.auth_type == "oauth":
        raise ProofRefused("not_in_use", "No declared provider with that name can be tried here.")
    shadow, backend = await asyncio.to_thread(_as_if_chosen, router, profile, model)
    try:
        def look():
            found = _found(shadow)
            route = next((r for r in found if r.backend is backend), None)
            if route is None:       # another chosen provider would still answer in its place
                before = next(r for r in found if r.id == "cloud")
                raise ProofRefused("not_allowed", f"Chats would not use it: {before.name} is chosen and goes "
                                                  f"before {profile.display_name}.")
            asked = _ask(shadow, orch)
            route.used = _reachable(shadow, asked, route, orch)
            route.when = _describe(shadow, asked, route, [r for r in found if r.backend is not None and r is not route])
            now = next((r for r in _found(router) if r.id == route.id and r.backend is not None), None)
            choice = selection_guards.Choice(f"llm.{profile.model_setting}", profile.id, model)
            return route, _refusal(shadow, route), now, selection_guards.evaluate([choice])

        route, refused, now, findings = await asyncio.to_thread(look)
        shown = route.public()
        result = {"provider": route.provider, "name": route.name, "model": route.model, "host": route.host,
                  "dialect": profile.api_mode, "key": shown["key"], "when": route.when, "used": route.used,
                  "data_policy": profile.data_policy_for(model)[0], "about": facts(profile.id, model), "guards": [f.as_dict() for f in findings],
                  "now": {"name": now.name, "model": now.model} if now is not None else None, "proof": None}
        if send:
            if refused:
                raise ProofRefused(*refused)
            if not _IN_FLIGHT.acquire(blocking=False):
                raise ProofRefused("busy", "Another check is running. Wait for its answer.")
            try:
                result["proof"] = await _send(shadow, route)
            finally:
                _IN_FLIGHT.release()
        return result
    finally:
        await router._close_backend(backend)


@dataclass
class _Call:
    """One check message: what left, what came back and what the two sides counted."""

    seen: list[_Seen]
    failed: str
    failure: Any
    usage: dict                # the turn receipt's totals
    counted: Any               # the provider's own counters (``TokenUsage``), None when it sent none
    metered: dict | None       # the call as the cost meter took it


async def _send(router: Any, route: Route) -> dict:
    started = time.monotonic()
    call = await _call(router, route, SYSTEM)
    return {**_verdict(route, call.seen, call.failed, call.failure),
            **_about(route, [call], started)}


def _about(route: Route, calls: list[_Call], started: float) -> dict:
    def total(name: str):
        parts = [call.usage.get(name) for call in calls]
        return None if None in parts else sum(parts)

    return {"id": route.id, "provider": route.provider, "name": route.name, "model": route.model, "host": route.host,
            "key": route.shown_key(), "sent": sum(len(call.seen) for call in calls),
            "seconds": round(time.monotonic() - started, 1), "input_tokens": total("input_tokens"),
            "output_tokens": total("output_tokens"), "cost_usd": total("estimated_cost_usd"), "at": time.time()}


async def _call(router: Any, route: Route, system: str) -> _Call:
    from agents.core.chat_cloud_history import WebTurn, _Dispatch, cloud_dispatch, web_turn
    from agents.core.turn_usage import model_usage_scope, turn_usage_scope

    from . import data_handling
    from .base import is_degraded_reply
    from .model_roles import _origin
    from .provider_errors import provider_failure_scope
    from .usage_context import text_usage_scope
    from .wire_witness import watching

    seen: list[_Seen] = []
    counted: list = []
    answer, failed = "", ""

    def check():
        return router.check_data_handling(route.backend, route.model, route.route)

    usage: dict = {}
    with provider_failure_scope() as failures, web_turn(WebTurn(MESSAGE, None, "")), \
            turn_usage_scope() as collector:
        try:
            target = await asyncio.to_thread(data_handling.resolve, router, route.backend, route.model, route.route)
            # The same one-destination disclosure a cloud chat message is sent under: another
            # host, or another model, is stopped at the request.
            disclosure = (None if target.policy == "local" else
                          _Dispatch(target.provider, route.model, target.scope, _origin(route.address)))
            async with asyncio.timeout(TIMEOUT_SECONDS):
                with cloud_dispatch(disclosure), data_handling.physical_request_scope(check), \
                        model_usage_scope(model=route.model, route=route.route, agent_id=METER_NAME), \
                        text_usage_scope(counted.append), \
                        watching(lambda request: seen.append(_look(request, route))):
                    answer = await route.backend.generate(route.model, MESSAGE, system=system,
                                                          max_tokens=MAX_TOKENS)
        except data_handling.DataHandlingRefused as exc:
            failed = str(exc)
        except TimeoutError:
            failed = f"{route.name} did not finish answering in {TIMEOUT_SECONDS} seconds."
        except Exception as exc:  # noqa: BLE001 — a failed check is its result
            logger.warning("connection check failed (provider=%s, type=%s)", route.provider, type(exc).__name__)
            failed = "The call failed."
        usage = collector.snapshot()
    counters = counted[0] if len(counted) == 1 else None
    metered = await asyncio.to_thread(_charge, route, usage, counters) if seen else None
    failure = failures[-1] if failures else None
    if not failed and (is_degraded_reply(answer) or (failure is not None and not str(answer or "").strip())):
        failed = "The call failed."
    if not failed:
        failure = None          # another key of the same provider answered after the first one
    return _Call(seen, failed, failure, usage, counters, metered)


def _verdict(route: Route, seen: list[_Seen], failed: str, failure: Any) -> dict:
    """``{ok, verdict, message, status_code}`` from what left and what came back."""
    def says(verdict: str, message: str, ok: bool = False) -> dict:
        return {"ok": ok, "verdict": verdict, "message": message,
                "status_code": getattr(failure, "status", None)}

    if not seen:
        return says("not_sent", f"Nothing was sent. {failed}".strip())
    last = seen[-1]
    if last.host.lower() != route.host.lower():
        return says("other_host", f"The request went to {last.host}, not to {route.host}.")
    if last.model and last.model != route.model:
        return says("other_model", f"The request asked for {last.model}, not for {route.model}.")
    if route.key_kind != "none" and not last.carried:
        return says("no_key", f"The request to {route.host} carried no key.")
    if route.key_kind == "sign-in" and not last.matches:
        return says("other_key", f"The request to {route.host} carried a sign-in that is not the one saved now "
                                 f"({route.key_name}). Restart the hub, then check again.")
    if route.key_kind == "key" and route.comparable and not last.matches:
        return says("other_key", f"The request to {route.host} carried a key that is not the one saved now "
                                 f"({route.key_name}). Restart the hub, then check again.")
    carried = {"key": f"with {route.key_name}" if route.key_name.startswith(("its", "the")) else
               f"with the saved key ({route.key_name})",
               "sign-in": f"with {route.key_name}", "none": "with no key"}[route.key_kind]
    left = f"The request for {route.model} went to {route.host} {carried}"
    if not failed and not route.chosen:
        return says("other_selected", f"{left}, and {route.name} answered, but this is not what you chose. {route.behind}")
    if not failed:
        return says("proven", f"{left}, and {route.name} answered. {route.behind}".rstrip(), ok=True)
    kind, status = getattr(failure, "kind", ""), getattr(failure, "status", None)
    code = f" (HTTP {status})" if status else ""
    said = {
        "auth": f"{route.name} refused {'the key' if route.key_kind == 'key' else 'the sign-in'}{code}. "
                "Replace it, then check again.",
        "rate_limited": f"{route.name} is limiting requests{code}. Wait a minute and check again.",
        "model_not_found": f"{route.name} does not have the model {route.model}{code}. Choose another model.",
        "billing": f"the account at {route.name} has no credit left{code}. Add credit there, then check again.",
        "overloaded": f"{route.name} is overloaded{code}. Wait a minute and check again.",
        "idle_timeout": f"{route.name} did not finish its answer{code}. Try again later.",
        "server_error": f"{route.name} answered with a fault of its own{code}. Try again later.",
        "unreachable": "nothing answered at that address. Check that it is right and that the server runs.",
    }.get(kind) or (f"{route.name} refused the request{code}." if status else failed)
    return says(kind or "failed", f"{left}, but {said}")


# ── the discount on context the provider has seen before (H363) ──────────────────

#: The words of the text that is sent twice. A word is at least one token, so the text is longer
#: than the 4,096 tokens below which the most demanding Claude models keep nothing.
_CACHE_WORDS = ("river", "stone", "paper", "cloud", "green", "table", "morning", "window", "garden", "bridge")
CACHE_TEXT_WORDS = 4_600


def _asks_for_caching(backend: Any) -> bool:
    return getattr(backend, "asks_for_caching", False) is True


def _cache_text() -> str:
    """A long text that says nothing. It begins with a number of its own, so an earlier check
    has not put it in the provider's cache already."""
    words = [_CACHE_WORDS[index % len(_CACHE_WORDS)] for index in range(CACHE_TEXT_WORDS)]
    return (f"Check number {secrets.token_hex(8)}. {SYSTEM} The words below are filler and mean nothing.\n"
            + "\n".join(" ".join(words[at:at + 20]) for at in range(0, len(words), 20)))


async def _send_twice(router: Any, route: Route) -> dict:
    started, text = time.monotonic(), _cache_text()
    calls: list[_Call] = []
    verdict: dict = {}
    for _ in range(2):
        calls.append(await _call(router, route, text))
        verdict = _verdict(route, calls[-1].seen, calls[-1].failed, calls[-1].failure)
        if not verdict["ok"]:
            break
    else:
        verdict = {"status_code": None, **await asyncio.to_thread(_cache_verdict, route, calls)}
    return {**verdict, **_about(route, calls, started),
            "calls": [{"input_tokens": call.counted.input_tokens, "cache_read_tokens": call.counted.cache_read,
                       "cache_write_tokens": call.counted.cache_write, "output_tokens": call.counted.output_tokens,
                       "metered_usd": call.metered["cost_usd"] if call.metered and call.metered["priced"] else None}
                      for call in calls if call.counted is not None]}


def _usd(amount: float) -> str:
    return f"${amount:.6f}"


def _cache_verdict(route: Route, calls: list[_Call]) -> dict:
    """``{ok, verdict, message}`` from the counters of the two calls and what was metered for them."""
    from .cost_estimator import price_row

    def says(verdict: str, message: str, ok: bool = False) -> dict:
        return {"ok": ok, "verdict": verdict, "message": message}

    first, second = (call.counted for call in calls)
    if any(counted is None or counted.counts_complete is not True for counted in (first, second)):
        return says("not_counted", f"{route.name} answered twice, but did not say how many tokens it read from "
                                   "its cache or wrote to it, so the discount cannot be checked.")
    kept = first.cache_read + first.cache_write
    if not kept and not second.cache_read:
        return says("not_cached", f"{route.name} kept nothing of the first request, so repeated context is paid "
                                  "in full on this model.")
    if second.cache_read < kept:
        several = getattr(getattr(route.backend, "auth_pool", None), "size", 0) > 1
        return says("read_again", f"{route.name} kept {kept} tokens of the first request but read only "
                                  f"{second.cache_read} of them from its cache for the second one, and charged "
                                  "for the rest again. " + (
                                      "You use several keys, and keys of different accounts do not share a cache."
                                      if several else "Check again in a minute."))
    due = saved = 0.0
    for call in calls:
        used = call.counted
        prompt = used.input_tokens + used.cache_read + used.cache_write
        price = price_row(route.provider, route.model, prompt)
        if price is None or price["cached"] is None or price["cache_write"] is None:
            return says("no_price", f"{route.name} read {second.cache_read} tokens of the second request from its "
                                    f"cache, but Nerva has no price for {route.model}, so the amount cannot be checked.")
        amount = (used.input_tokens * price["input"] + used.cache_read * price["cached"]
                  + used.cache_write * price["cache_write"] + used.output_tokens * price["output"]) / 1_000_000
        due += amount
        saved += (prompt * price["input"] + used.output_tokens * price["output"]) / 1_000_000 - amount
        rows = call.metered
        if rows is None or not rows["priced"] or (rows["input_tokens"], rows["output_tokens"]) != (
                prompt, used.output_tokens) or abs(rows["cost_usd"] - amount) > 1e-6:
            taken = "nothing" if rows is None else (f"{rows['input_tokens']} tokens in, {rows['output_tokens']} out "
                                                    f"and {_usd(rows['cost_usd'])}")
            return says("other_bill", f"The provider counted {prompt} tokens in and {used.output_tokens} out for one "
                                      f"call, which is {_usd(amount)}, but Nerva's cost meter took {taken}.")
    return says("cached", f"{route.name} read {second.cache_read} of the {prompt} prompt tokens of the second request "
                          f"from its cache, at {_usd(price['cached'])} per million instead of {_usd(price['input'])}. "
                          f"By its counters the two calls cost {_usd(due)}, and Nerva's cost meter has the same. "
                          f"Without the cache they would have cost {_usd(due + saved)}.", ok=True)


def _charge(route: Route, usage: dict, counted: Any = None) -> dict | None:
    """The check is a real call: it is in the cost meter like any other. Answers it as metered."""
    try:
        from agents.core import cost_tracker

        from .custom_endpoint_options import billed_by

        inputs, outputs = usage.get("input_tokens"), usage.get("output_tokens")
        if inputs is None or outputs is None:
            cost_tracker.record_unmeasured(METER_NAME, purpose=METER_NAME)
            return None
        return cost_tracker.record(METER_NAME, int(inputs), int(outputs), model=route.model, route=route.route,
                                   purpose=METER_NAME, provider_usage=True, endpoint=billed_by(route.backend),
                                   requests=getattr(counted, "each", ()))
    except Exception:  # noqa: BLE001 — accounting never fails the check
        logger.warning("a connection check was not metered", exc_info=False)
        return None


__all__ = ["MESSAGE", "ProofRefused", "fallbacks", "in_use", "key_names", "key_pool", "prove", "prove_cache", "routes", "try_choice"]
