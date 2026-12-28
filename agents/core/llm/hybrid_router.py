"""
hybrid_router.py — Multi-factor LLM router with model tiering.

Decides per-request which backend and model to use based on:
1. Token budget (context length)
2. Agent policy (local-only / cloud-only / claude / auto)
3. Backend availability (graceful degradation)
4. Howard special case: the Ollama model the owner chose (llm.howard_model), else an
   installed local one with a note; never a cloud (howard_model.py)
5. Heavy agents (Vision, Steve) → Claude API via Anthropic
6. Deep-think agents → second LM Studio model slot (DDR5, async-only)
7. Complexity-based escalation → auto agents with heavy/complex prompts
   routed to deep slot (controlled by JARVIS_AUTO_DEEP env flag)

Tier layout (LM Studio multi-model):
  Slot 1 (VRAM, fast):  DEFAULT_LOCAL_MODEL  — interactive agents, voice
  Slot 2 (DDR5, deep):  DEFAULT_DEEP_MODEL   — frigga, hephaestus, hercules
                                                + auto agents w/ heavy prompts
  Ollama (VRAM/RAM):    llm.howard_model     — Howard (default HOWARD_OLLAMA_MODEL)

Set JARVIS_DEEP_MODEL env var to override the deep-slot model name.
Set JARVIS_AUTO_DEEP=0 to disable complexity-based escalation.
"""

import asyncio
import contextlib
import logging
import os
import sys
import time
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Optional

from .. import managed_agents
from ..env_config import env_flag
from . import cloud_spend, howard_model, local_turn, model_config
from .base import (
    BANK_FIGURES_ELSEWHERE_REPLY,
    BANK_FIGURES_LOCAL_REPLY,
    CLOUD_SELECTION_UNAVAILABLE_REPLY,
    LOCAL_SELECTION_UNAVAILABLE_REPLY,
    NOTHING_SENT_PREFIX,
    LLMBackend,
    LMStudioBackend,
    OllamaBackend,
)
from .router import LLMRouter
from .tokenizer import estimate_tokens

logger = logging.getLogger("jarvis.llm.hybrid")

_QUIET: ContextVar[bool] = ContextVar("quiet_route_preview", default=False)
logger.addFilter(lambda _record: not _QUIET.get())


@contextlib.contextmanager
def quiet_preview():
    """A route preview a page asks for (D12): its warnings are no routing events, and the
    page asks again every few seconds."""
    held = _QUIET.set(True)
    try:
        yield
    finally:
        _QUIET.reset(held)


#: What the person wrote in the turn under way. The prompt that a route is asked for holds the
#: hub's words too, and they ask no deep question.
_ASKED: ContextVar[str | None] = ContextVar("asked_by_the_person", default=None)


@contextlib.contextmanager
def judged_by(question: str | None):
    """Until this ends, whether a request is a deep one is read in *question* (None: in the prompt)."""
    held = _ASKED.set(question)
    try:
        yield
    finally:
        _ASKED.reset(held)


# A settings writer's exclusive lease lasts one SQLite transaction (an admin save, a reset,
# a fresh process's init): a cloud route waits that out instead of refusing the turn
# (review of #1321). The wait is bounded; a lease held longer still refuses.
_SELECTION_BUSY_WAIT_SECONDS = 0.5
_SELECTION_BUSY_POLL_SECONDS = 0.02


def _read_selection_settled(read_selection, selection_gates):
    import time

    deadline = time.monotonic() + _SELECTION_BUSY_WAIT_SECONDS
    while True:
        try:
            return read_selection()
        except selection_gates.SelectionBusy:
            if time.monotonic() >= deadline:
                raise
            time.sleep(_SELECTION_BUSY_POLL_SECONDS)

# Token thresholds
LOCAL_MAX_TOKENS = 8_000
FLASH_MAX_TOKENS = 128_000

# H7.5 — Complexity-based escalation thresholds and keywords.
# Prompts exceeding HEAVY_TOKEN_THRESHOLD tokens OR containing any keyword
# from HEAVY_KEYWORDS are considered "heavy" and routed to the deep local slot
# for auto-policy agents (when JARVIS_AUTO_DEEP is enabled).
HEAVY_TOKEN_THRESHOLD = 2_000

# Bilingual RO/EN keyword set — matched case-insensitively as substrings.
HEAVY_KEYWORDS: frozenset[str] = frozenset(
    {
        # Romanian
        "analiz",  # analiză / analizare / analizez
        "raionament",  # raționament (diacritic-free variant)
        "raționament",  # raționament (with diacritic)
        "strategi",  # strategie / strategică / strategic
        "corelare",  # corelare
        "planific",  # planificare / planific
        "sintez",  # sinteză / sintetizare
        "demonstr",  # demonstrare / demonstrez
        "deduc",  # deducție / deduc
        # English
        "analys",  # analysis / analyse / analyzes
        "analyz",  # analyze / analyzed
        "rationament",  # alias without diacritic
        "reasoning",
        "strategy",
        "strateg",  # strategic / strategize
        "correlat",  # correlate / correlation
        "planning",
        "synthes",  # synthesis / synthesize
        "demonstrat",  # demonstrate / demonstration
        "deduct",  # deduction / deduct
    }
)

# Feature flag: set JARVIS_AUTO_DEEP=0 or JARVIS_AUTO_DEEP=false to disable.
# Default is ON (complexity-based escalation active). None asks the environment on each call:
# this module is imported while the hub's .env files and the administrator's pins are still
# being read, so a value taken here would miss both. Tests set the name instead.
AUTO_DEEP_ENABLED: bool | None = None


def _kind_of(provider_id: str) -> str:
    """The dialect a provider declares, "" for a name no declaration has."""
    from .providers import get_profile

    try:
        return get_profile(provider_id).backend_kind
    except KeyError:
        return ""


def _auto_deep() -> bool:
    return env_flag("JARVIS_AUTO_DEEP", True) if AUTO_DEEP_ENABLED is None else AUTO_DEEP_ENABLED


# Agent policy constants
POLICY_LOCAL = "local"
POLICY_CLOUD = "cloud"
POLICY_CLAUDE = "claude"
POLICY_AUTO = "auto"

# Which agents are local-only / cloud-only / claude
LOCAL_ONLY_AGENTS = {"frigga", "ultron", "howard"}
CLOUD_ONLY_AGENTS = {"athena"}
CLAUDE_AGENTS = {"vision", "steve"}

# Agents routed to the deep-think model slot (LM Studio slot 2, DDR5).
# These accept high latency in exchange for deeper reasoning.
DEEP_THINK_AGENTS = {"frigga", "hephaestus", "hercules"}


def is_heavy_request(prompt: str, *, token_threshold: int = HEAVY_TOKEN_THRESHOLD,
                     question: str | None = None) -> bool:
    """Return True if a prompt is considered heavy/complex.

    A prompt is heavy when:
    - Its estimated token count exceeds *token_threshold* (default HEAVY_TOKEN_THRESHOLD), OR
    - *question*, what the person asked (without one: the prompt), contains at least one keyword
      from HEAVY_KEYWORDS (case-insensitive substring match). The words that the hub puts around a
      question, as in "synthesize the following responses", are not the person's.

    This drives complexity-based escalation in select_backend() for POLICY_AUTO agents.
    Note: get_model() is NOT escalated because it has no prompt argument.
    """
    if estimate_tokens(prompt) > token_threshold:
        return True
    lower = (prompt if question is None else question).lower()
    return any(kw in lower for kw in HEAVY_KEYWORDS)


# Agents that should use Ollama instead of LM Studio
OLLAMA_PREFERRED_AGENTS = {"howard"}

# Public constants kept here for existing callers/tests; values live in model_config.
DEFAULT_LOCAL_MODEL = model_config.DEFAULT_LOCAL_MODEL
DEFAULT_CLAUDE_MODEL = model_config.DEFAULT_CLAUDE_MODEL
DEFAULT_GEMINI_FLASH_MODEL = model_config.DEFAULT_GEMINI_FLASH_MODEL
DEFAULT_GEMINI_PRO_MODEL = model_config.DEFAULT_GEMINI_PRO_MODEL
DEFAULT_DEEP_MODEL = model_config.DEFAULT_DEEP_MODEL
HOWARD_OLLAMA_MODEL = model_config.HOWARD_OLLAMA_MODEL
HOWARD_FALLBACK_MODEL = model_config.HOWARD_FALLBACK_MODEL


@lru_cache(maxsize=1)
def _registry_policies() -> dict:
    """Per-agent llm_policy from the canonical registry (agents/_system/agents.yaml).

    Cached for the process lifetime; any failure returns {} so routing degrades to
    the in-code policy sets rather than breaking. LOCAL_ONLY_AGENTS is enforced
    *before* this is consulted, so the registry can never pull a strict-local
    agent to the cloud.
    """
    try:
        import yaml as _yaml

        path = Path(__file__).resolve().parents[2] / "_system" / "agents.yaml"
        data = _yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return {
            aid: str((cfg or {}).get("llm_policy", "")).strip().lower()
            for aid, cfg in (data.get("agents") or {}).items()
        }
    except Exception:
        return {}


@lru_cache(maxsize=1)
def _registry_approved_models() -> dict:
    """Per-agent ``approved_models`` allowlist from the canonical registry (H23.2).

    Mirrors ``_registry_policies``: cached for the process; any failure returns {} so
    routing degrades to *unrestricted* (the pre-H23.2 behavior) rather than breaking.
    An agent absent here (or with an empty list) is unrestricted.
    """
    try:
        import yaml as _yaml

        path = Path(__file__).resolve().parents[2] / "_system" / "agents.yaml"
        data = _yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        out = {}
        for aid, cfg in (data.get("agents") or {}).items():
            models = (cfg or {}).get("approved_models") or []
            if isinstance(models, list) and models:
                out[aid] = [str(m).strip() for m in models if str(m).strip()]
        return out
    except Exception:
        return {}


def registry_policy(agent_id: str) -> str:
    """The agent's ``llm_policy``: the administrator's pin (H498), else agents.yaml's, else ""."""
    return managed_agents.pinned(agent_id, "llm_policy") or _registry_policies().get(agent_id, "")


def registry_approved_models(agent_id: str) -> list[str]:
    """The agent's ``approved_models``: the administrator's pin (H498), else agents.yaml's."""
    pinned = managed_agents.pinned(agent_id, "approved_models")
    return list(_registry_approved_models().get(agent_id, []) if pinned is None else pinned)


class ModelNotApprovedError(PermissionError):
    """An agent was routed to a model outside its ``approved_models`` allowlist (H23.2)."""


class LocalBackendUnavailableError(RuntimeError):
    """A strict-local agent could not select an available local backend."""

    public_reply = LOCAL_SELECTION_UNAVAILABLE_REPLY


class BankFiguresStayLocalError(LocalBackendUnavailableError):
    """This turn holds the owner's bank figures and no local model can answer it."""

    public_reply = BANK_FIGURES_LOCAL_REPLY


class BankFiguresModelElsewhereError(BankFiguresStayLocalError):
    """This turn holds the owner's bank figures and the model server is not on this computer."""

    public_reply = BANK_FIGURES_ELSEWHERE_REPLY


def _bank_refusal(agent_id: str, detail: str, *, elsewhere: bool = False) -> LocalBackendUnavailableError:
    """Why a held turn gets no model. An agent, or an owner, that allows no cloud at all is
    not sent to the setting that would allow one."""
    if agent_id in LOCAL_ONLY_AGENTS or env_flag("JARVIS_STRICT_LOCAL", False):
        return LocalBackendUnavailableError(detail)
    return (BankFiguresModelElsewhereError if elsewhere else BankFiguresStayLocalError)(detail)


def _on_this_computer(backend) -> bool:
    """Whether a selected local backend, or every member of a committee, is at a loopback
    address and reached without a proxy. The last word is ``physical_local``'s, on the
    request itself; asked here so the person is told before anything is sent."""
    from .data_handling import DataHandlingRefused
    from .direct_transport import require_direct_async_transport
    from .model_roles import public_local_origin

    members = getattr(backend, "_proposers", None)
    if isinstance(members, list | tuple):
        return all(_on_this_computer(b) for b in [*(m[1] for m in members), getattr(backend, "_agg_backend", None)])
    backend = getattr(backend, "_backend", backend)
    url, client = getattr(backend, "base_url", None), getattr(backend, "client", None)
    if isinstance(url, str) and not public_local_origin(url):
        return False
    if isinstance(url, str) and client is not None:
        try:
            require_direct_async_transport(client, url)
        except DataHandlingRefused:
            return False
    return True


class CloudBackendUnavailableError(LocalBackendUnavailableError):
    """A cloud-only agent could not select an eligible cloud backend."""

    public_reply = CLOUD_SELECTION_UNAVAILABLE_REPLY

    def __init__(self):
        super().__init__("No eligible cloud backend is available for Athena (strict-cloud)")


class RuntimeChoiceRefused(LocalBackendUnavailableError):
    """H076: the model chosen for this turn cannot answer, and nothing replaces it."""

    def __init__(self, reply: str):
        super().__init__(reply)
        self.public_reply = reply


class ProviderRoutingRefused(RuntimeChoiceRefused):
    """H583: OpenRouter is the hub's cloud route and its routing constraints are not usable."""

    def __init__(self, why: str):
        super().__init__(f"{NOTHING_SENT_PREFIX} {why}.")
        self.why = why


class HybridRouter(LLMRouter):
    def __init__(self, gemini_api_key: str = "", anthropic_api_key: str = ""):
        super().__init__()
        self.gemini_api_key = gemini_api_key
        self.anthropic_api_key = anthropic_api_key
        self._auxiliary_backends: dict = {}  # H379: the owner's background cloud routes, built on use
        self._gemini_backend: Optional[LLMBackend] = None
        self._claude_backend: Optional[LLMBackend] = None
        self._gemini_pool = None  # H12.20 — built in detect()
        self._anthropic_pool = None
        self._key_pools: dict = {}  # H372 — the pools this router's adapters use, by provider
        self._replaced_pools: dict = {}  # …and the ones the last detect() replaced
        self._local_available = False
        self._cloud_available = False
        self._claude_available = False
        self._daily_cost_cap = 0.0        # /admin → llm.daily_cost_cap_usd (0 = none)
        self._ollama_backend: Optional[OllamaBackend] = None
        self._task_lm_studio: Optional[LLMBackend] = None   # H261: see task_backend()
        self._ollama_available = False
        # /admin → llm.howard_model, and what Ollama has installed (None = not known).
        self._howard_model = HOWARD_OLLAMA_MODEL
        self._ollama_installed: Optional[howard_model.Installed] = None
        self._ollama_listed_at: Optional[float] = None
        self._howard_logged = ""
        self._local_model = DEFAULT_LOCAL_MODEL
        # Resolved in detect(): Claude model from /admin config (settings_db);
        # local model prefers the real model loaded in the live backend.
        self._claude_model = DEFAULT_CLAUDE_MODEL
        self._deep_model = model_config.deep_model_name()
        # /admin → llm.cloud_fallback: never | on-demand | always. Governs the
        # FALLBACK/escalation cloud hops for auto-policy agents (explicit cloud
        # policies like athena are policy, not fallback). Re-synced live by the
        # orchestrator's settings watcher via set_cloud_fallback_mode().
        self._cloud_fallback_mode = "on-demand"
        self._selected_provider_runtime = None
        self._selected_provider_required = False
        self._custom_endpoint_runtime = None
        self._custom_endpoint_required = False
        self._routing_refusal = ""   # H583: why OpenRouter's constraints switched its route off

        # Routing size thresholds (prompt INPUT tokens), live-tunable from /admin
        # via set_local_max / set_flash_max (settings watcher). Default to the
        # module constants; 0 / non-positive means "no limit" (sys.maxsize) — e.g.
        # a local-only user can let every prompt stay on the local model.
        self._local_max = LOCAL_MAX_TOKENS
        self._flash_max = FLASH_MAX_TOKENS

        # /admin → llm.gemini_model: the Gemini model used for cloud (flash-tier)
        # routes; oversized prompts still escalate to gemini-2.5-pro. Resolved in
        # detect() from settings_db.
        self._gemini_model = DEFAULT_GEMINI_FLASH_MODEL

        # H22.5 — LRU residency manager for the local fast↔deep model swap.
        # Default-off via JARVIS_MODEL_MANAGER; the orchestrator injects the real
        # LMStudioController-backed manager via attach_model_manager(). Kept off
        # the routing *decision* path — it's a best-effort residency side effect
        # the caller invokes right before a local generate.
        self._model_manager = None

    def task_backend(self, provider: str) -> Optional[LLMBackend]:
        """H261: the connection to LM Studio or Ollama for a background task the owner sent
        there by name, whichever of the two serves the chat. Never the other server, and None
        when it cannot be built. Nothing is contacted: a server that is down fails its request."""
        if self._backend is not None and self._backend_name == provider:
            return self._backend
        if provider == "ollama":
            return self._ollama_backend
        if provider != "lm-studio":
            return None
        if self._task_lm_studio is None:
            self._task_lm_studio = self._construct(
                provider, self._admin_setting, base_url=self.lm_studio_url or "http://localhost:1234")
        return self._task_lm_studio

    def attach_model_manager(self, manager) -> None:
        """Wire in the H22.5 ModelManager (called by the orchestrator at boot).

        The manager owns its own kill-switch; when off, ensure_resident() is a
        no-op, so attaching it unconditionally is safe."""
        self._model_manager = manager

    @property
    def model_manager(self):
        """The attached H22.5 ModelManager, or None if not wired."""
        return self._model_manager

    async def ensure_resident(self, model: str, route: str) -> None:
        """Best-effort: make `model` resident before a local generate (H22.5).

        Only acts for *local* routes (the fast/deep LM Studio slots); cloud /
        Claude routes have nothing to swap. No-op when no manager is attached or
        its kill-switch is off. Never raises — the manager swallows its own
        errors so routing degrades to the backend's JIT load."""
        mgr = self._model_manager
        if mgr is None or not model or not route:
            return
        if not route.startswith("local"):
            return
        await mgr.ensure_resident(model)

    @staticmethod
    def _admin_setting(key: str, default):
        """Read an `llm` setting from /admin config (settings_db), safely. In safe mode a
        forced one (llm.cloud_fallback) reads the stricter value, on every re-detect too.
        A routing constraint (H583) is read as stored and raises when it cannot be read:
        the default in its place would let more providers serve than the owner allowed."""
        from .provider_routing import SETTINGS_KEYS, stored_row

        if key in SETTINGS_KEYS.values():
            return stored_row(key, default)
        try:
            from ..safe_mode import get_value

            val = get_value("llm", key, default)
            return val if val else default
        except Exception:
            return default

    def _deep_model_available(self) -> bool:
        """Evidence that the deep slot is real (O26-P0.5 / finding F5).

        Before this gate, ANY prompt containing a heavy keyword ("analyze",
        "strategy", ...) rerouted an auto agent to the hardcoded deep model —
        which a default one-model install doesn't have loaded, turning common
        words into invisible latency/failures. Escalate only on evidence:
        (1) the owner explicitly pinned a deep model via JARVIS_DEEP_MODEL
        (deliberate intent — honored even if the listing hasn't refreshed), or
        (2) the live backend's served-model listing contains the deep model.
        """
        return model_config.deep_model_override_configured() or self._deep_model_listed()

    def _deep_model_listed(self) -> bool:
        """Whether the live backend's listing has the deep model, by the loose name match."""
        served = getattr(self, "_served_models", None) or set()
        deep = self._configured_deep_model().lower()
        return any(deep in m.lower() or m.lower() in deep for m in served)

    def _configured_deep_model(self) -> str:
        """Deep-slot model for this router, compatible with __new__ test fixtures."""
        return (
            getattr(self, "_deep_model", None)
            or model_config.deep_model_name()
            or DEFAULT_DEEP_MODEL
        )

    def key_pool(self, provider_id: str, *, rebuild: bool = False):
        """H372 — a provider's key pool, kept where the owner's view and changes find the one
        in use, and read again when its sources changed (or with *rebuild*). It stays the same
        object while its keys and strategy are the same (any secret the hub stores touches the
        same file), and with it the adapters built on it. A new pool goes on from the one it
        replaces, so a conversation stays on its key (H033). None for a provider that takes no
        API key."""
        from .key_pools import pool_for, pooled_profiles, sources_stamp

        pools = self.__dict__.setdefault("_key_pools", {})      # __new__ test fixtures have none
        known = pools.get(provider_id)
        if all(p.id != provider_id for p in pooled_profiles()):
            return None
        stamp = sources_stamp(provider_id)          # before the read: a change during it shows
        if known is not None and not rebuild and getattr(known, "made_from", None) == stamp:
            return known
        replaced = getattr(self, "_replaced_pools", {}).get(provider_id)
        pool = pool_for(provider_id)
        if known is not None and known.same_keys(pool):
            pool = known
        else:
            pools[provider_id] = pool.continue_from(known or replaced)
        pool.made_from = stamp
        return pool

    def _construct(self, provider_id: str, setting, *, compatible: bool = False, **fields):
        """The adapter of one declared provider, built from its declaration with the keys the
        hub holds for it; None when it cannot be, with the reason in the log. *setting* is the
        reader of the ``llm`` settings; its ``live`` attribute reads past this pass."""
        from .backend_factory import BackendUnavailable, NotConfigured, construct_backend
        from .hermes_profiles import AdoptedKeyRefused
        from .provider_routing import ProviderRoutingInvalid
        from .providers import compatible_choices

        try:
            if compatible and provider_id not in compatible_choices():
                raise BackendUnavailable("no declared provider with that name can be chosen here")
            return construct_backend(provider_id, settings=setting, auth_pool=self.key_pool(provider_id), **fields)
        except NotConfigured:
            return None
        except BackendUnavailable as exc:
            cause = exc.__cause__
            if isinstance(cause, ProviderRoutingInvalid):
                # Fail closed: a stored knob the settings validator would have refused must
                # not silently widen which providers may serve. (A row tampered with after
                # this point refuses each request instead.) The reason is kept: no other cloud
                # provider answers instead (_check_routing_refusal), and correcting the row
                # brings the route back (settings_moved).
                logger.error("OpenRouter provider routing refused, compatible route disabled: %s", cause)
                self._routing_refusal = cause.why
            else:
                logger.error("Provider %s refused: %s", provider_id,
                             cause if isinstance(cause, AdoptedKeyRefused) else exc)
            return None
        except Exception as exc:  # noqa: BLE001 - one provider that cannot be built never stops the others
            logger.error("Provider %s refused: %s", provider_id, type(exc).__name__)
            return None

    async def detect(self):
        # What this pass reads of the ``llm`` settings, kept so that a later change of one of
        # them can be told from a value already in use (``settings_moved``, H208).
        held: dict = {}

        def setting(key: str, default):
            value = self._admin_setting(key, default)
            held[key] = (default, value)
            return value

        setting.live = self._admin_setting

        previous_custom = getattr(self, '_custom_endpoint_runtime', None)
        if previous_custom is not None:
            previous_custom.retire()
        prior_custom_baseline = getattr(self, '_before_custom_compatible', None)
        if prior_custom_baseline is not None:
            await self._close_backend(prior_custom_baseline[0])
            self._before_custom_compatible = None
        self._custom_endpoint_runtime = None
        self._custom_endpoint_required = False
        previous_selected = getattr(self, '_selected_provider_runtime', None)
        if previous_selected is not None:
            previous_selected.retire()
        previous_builtin = getattr(self, '_before_selected_compatible', None)
        if previous_builtin is not None:
            await self._close_backend(previous_builtin[0])
            self._before_selected_compatible = None
        self._selected_provider_runtime = None
        self._selected_provider_required = False
        # Re-detection (admin "reconnect") rebuilds the cloud/Ollama backends;
        # the prior instances close when they have been idle for a while (H372), so
        # their sockets are not leaked: the owner adds a key or saves a setting while a
        # reply is being written, and that reply must not be lost. A chosen provider
        # without a key pool holds leases that its own close gives back.
        from .auxiliary_routes import replace_backends
        for _attr in ("_gemini_backend", "_claude_backend", "_ollama_backend", "_task_lm_studio", "_compatible_backend"):
            _prev = getattr(self, _attr, None)
            if _prev is not None:
                if _attr == "_compatible_backend" and getattr(_prev, "auth_pool", None) is None:
                    await self._close_backend(_prev)
                else:
                    await self._replace_backend(_prev)
                setattr(self, _attr, None)
        await replace_backends(self)        # H379: rebuilt from the current keys on next use
        from .model_rests import end_refused

        end_refused()                       # H606: a key that was refused may have been replaced
        # Resolve the connectivity knobs (/admin) before probing so the base
        # detect() honors them: backend pin + URLs.  Explicit process-level URL
        # overrides take precedence so operators and hermetic test runners can
        # isolate local backends without mutating the persisted admin database.
        self.backend_type = setting("backend_type", "auto")
        self.lm_studio_url = os.getenv("JARVIS_LM_STUDIO_URL") or setting(
            "lm_studio_url", "http://localhost:1234"
        )
        self.ollama_url = os.getenv("JARVIS_OLLAMA_URL") or setting(
            "ollama_url", "http://localhost:11434"
        )
        self._deep_model = model_config.deep_model_name()
        self._gemini_model = setting("gemini_model", DEFAULT_GEMINI_FLASH_MODEL)
        self._howard_model = str(setting("howard_model", HOWARD_OLLAMA_MODEL)).strip() or HOWARD_OLLAMA_MODEL
        await super().detect()
        self._local_available = self._backend is not None
        self.had_local_model = self._local_available or getattr(self, "had_local_model", False)
        if isinstance(self._backend, OllamaBackend):
            self._backend.num_ctx = max(0, int(setting("ollama_num_ctx", 0) or 0))
        if isinstance(self._backend, LMStudioBackend):        # H415, clamped per model at send time
            self._backend.reasoning_effort = str(setting("reasoning_effort", "") or "")
        # A provider catalog can list multiple models in arbitrary order.
        configured = setting("default_model", DEFAULT_LOCAL_MODEL)
        if self._backend is not None and configured in self._served_models:
            self._detected_model = configured
        self._local_model = self._detected_model or configured
        # H12.20 — build auth-profile pools (multi-key + failover). A *_API_KEYS
        # env var (comma/space separated) supplies extra accounts; falls back to
        # the single *_API_KEY, so single-key deployments are unchanged. H372 — plus
        # the keys the owner added in the hub, less the ones the owner removed: a
        # removed key does not come back through the router's own copy of it either.
        from .key_pools import allowed_key

        self._replaced_pools, self._key_pools = self._key_pools, {}
        self._gemini_pool = self.key_pool("gemini")
        self._anthropic_pool = self.key_pool("anthropic")
        self.gemini_api_key = allowed_key("gemini", self.gemini_api_key)
        self.anthropic_api_key = allowed_key("anthropic", self.anthropic_api_key)

        self._cloud_available = bool(self.gemini_api_key) or self._gemini_pool.size > 0
        if self._cloud_available:
            self._gemini_backend = self._construct(
                "gemini", setting, model=self._gemini_model, api_key=self.gemini_api_key)
            self._cloud_available = self._gemini_backend is not None

        # Explicit cloud adapter choice; this never changes agent/local policy. What the
        # provider is (its dialect, address, key and request rules) is its declaration's to say.
        self._compatible_backend = None
        self._compatible_model = setting("compatible_model", "")
        self._compatible_provider_id = setting("compatible_provider", "")
        self._routing_refusal = ""
        if self._compatible_provider_id and self._compatible_model:
            self._compatible_backend = self._construct(
                self._compatible_provider_id, setting, model=self._compatible_model, compatible=True)
            if self._compatible_backend is not None:
                self._cloud_available = True

        # Claude model is admin-configurable (/admin → llm.claude_model).
        self._claude_model = setting("claude_model", DEFAULT_CLAUDE_MODEL)
        # Not in ``held``: the settings watcher hands this one to the router by itself. A
        # system profile that keeps inference local (gaming) holds on a re-detect as well.
        from ..system_profiles import preferred_model_tier

        self.set_cloud_fallback_mode("never" if preferred_model_tier() != "auto"
                                     else self._admin_setting("cloud_fallback", "on-demand"))
        keyed = bool(self.anthropic_api_key) or self._anthropic_pool.size > 0
        self._claude_available = False
        if keyed:
            # H364 — the effort rung and its per-model override map are /admin
            # settings, read here so a change lands on the next detect() without
            # a restart. Empty (the default) sends nothing.
            self._claude_backend = self._construct(
                "anthropic", setting, model=self._claude_model, api_key=self.anthropic_api_key)
            self._claude_available = self._claude_backend is not None
        if self._claude_available:
            logger.info(
                f"Claude API available ({self._claude_model}; {self._anthropic_pool.size} auth profile(s))"
            )
        elif not keyed:
            logger.warning(
                "ANTHROPIC_API_KEY not set — Claude tiering disabled, heavy agents will fall back"
            )

        self._ollama_backend = self._construct("ollama", setting, base_url=self.ollama_url)
        self._ollama_available = await self._check(f"{self.ollama_url}/api/tags")
        self._ollama_installed = (await howard_model.read_installed(self.ollama_url)
                                  if self._ollama_available else None)
        self._ollama_listed_at = time.monotonic()
        if self._ollama_available:
            logger.info(f"Ollama available for Howard ({self._howard_model})")
        else:
            logger.warning("Ollama not available — Howard will fall back to default backend")

        # A signed owner choice is independent of the legacy compatible pair.
        # Read/construct off the loop; a stale selected choice never becomes a
        # reason to route to some other cloud provider.
        from agents.core.app_state import get_orch

        from .providers.install_service import get_install_service
        service = get_install_service(get_orch())
        if service is not None:
            await self.refresh_selected(service)
        from .custom_endpoint_service import get_custom_endpoint_service
        custom_service = get_custom_endpoint_service(get_orch())
        if custom_service is not None:
            await self.refresh_custom(custom_service)

        # Re-stamp: `super().detect()` stamped after the LOCAL probe, but the cloud,
        # Claude and Ollama flags above were measured after that. The age reported by
        # `/readyz` must cover every flag this method sets, not just the first.
        self._mark_probed()
        self._settings_held = held

    def settings_moved(self, written=()) -> bool:
        """Whether an ``llm`` setting that only ``detect()`` puts in use has another value now
        than the one this router holds. *written*: the settings the owner has just saved; the
        default local model among them counts whenever another one is running (a model loaded
        since, or the server did not have it yet), so saving it again puts it in use."""
        held = getattr(self, "_settings_held", None)
        if held is None:
            return False                     # not detected yet: the start reads them all
        refusal = getattr(self, "_routing_refusal", "")
        if refusal and self._routing_problem() != refusal:
            return True                      # the row that switched OpenRouter off was corrected
        for key, (default, value) in list(held.items()):
            now = self._admin_setting(key, default)
            if key == "default_model":       # a switch on the live router is saved afterwards
                if now == self._local_model:
                    held[key] = (default, now)
                elif now != value or key in written:
                    return True
            elif now != value:
                return True
        return False

    def _routing_problem(self) -> str:
        """Why the stored OpenRouter routing constraints cannot be applied now, or ``""``."""
        from .provider_routing import ProviderRoutingInvalid, provider_routing_from_settings

        try:
            provider_routing_from_settings(self._admin_setting)
        except ProviderRoutingInvalid as exc:
            return exc.why
        return ""

    def _check_routing_refusal(self, route: str = "cloud", backend=None) -> None:
        """H583: OpenRouter is the owner's cloud route and its constraints are not usable, so
        a cloud turn is refused with that reason; Gemini does not answer it instead. A row
        damaged after the route was built refuses the turn here in the same words."""
        from .nous_portal_backend import on_portal

        if not route.startswith("cloud") or on_portal(backend) is not None:
            return
        refusal = getattr(self, "_routing_refusal", "")
        if refusal and getattr(self, "_compatible_backend", None) is None:
            raise ProviderRoutingRefused(refusal)
        block = getattr(getattr(backend, "_backend", backend), "_current_block", None)
        if callable(block):
            from .provider_routing import ProviderRoutingInvalid

            try:
                block()
            except ProviderRoutingInvalid as exc:
                raise ProviderRoutingRefused(exc.why) from exc

    async def refresh_selected(self, service):
        """Apply an owner CAS locally without probing providers or changing local routes."""
        from .backend_factory import construct_selected_backend
        from .provider_selection import read_selection

        selected = await asyncio.to_thread(read_selection)
        prior_custom = getattr(self, '_custom_endpoint_runtime', None)
        if prior_custom is not None and selected is not None:
            prior_custom.retire()
            await self._close_backend(self._compatible_backend)
            baseline = getattr(self, '_before_custom_compatible', None)
            if baseline is not None:
                (self._compatible_backend, self._compatible_model,
                 self._compatible_provider_id, self._cloud_available) = baseline
            self._before_custom_compatible = None
            self._custom_endpoint_runtime = None
            self._custom_endpoint_required = False

        previous = self._selected_provider_runtime
        if selected is None:
            if previous is not None or self._selected_provider_required:
                if previous is not None:
                    previous.retire()
                old = self._compatible_backend if previous is not None else None
                baseline = getattr(self, '_before_selected_compatible', None)
                if baseline is not None:
                    (self._compatible_backend, self._compatible_model,
                     self._compatible_provider_id, self._cloud_available) = baseline
                else:
                    self._compatible_backend = None
                self._before_selected_compatible = None
                self._selected_provider_runtime = None
                if old is not None:
                    await self._close_backend(old)
            self._selected_provider_required = False
            return
        self._selected_provider_required = True
        if previous is not None and previous.active and previous.selection == selected:
            return
        if previous is None and getattr(self, '_before_selected_compatible', None) is None:
            self._before_selected_compatible = (self._compatible_backend,
                                                self._compatible_model,
                                                self._compatible_provider_id,
                                                self._cloud_available)
        backend = None
        try:
            runtime = await asyncio.to_thread(service.selected_runtime)
            if runtime is None or runtime.selection != selected:
                raise ValueError('selected binding changed')
            backend = construct_selected_backend(runtime)
            runtime.bind_backend(backend, self)
            await asyncio.to_thread(runtime.check)
        except Exception:
            logger.error('selected signed provider construction refused')
            if backend is not None:
                await self._close_backend(backend)
            if previous is not None:
                previous.retire()
                await self._close_backend(self._compatible_backend)
            self._selected_provider_runtime = None
            self._compatible_backend = None
            return
        if previous is not None:
            previous.retire()
            await self._close_backend(self._compatible_backend)
        self._selected_provider_runtime = runtime
        self._compatible_backend = backend
        self._compatible_provider_id = runtime.binding.provider_id
        self._compatible_model = runtime.binding.model
        self._cloud_available = True

    async def refresh_custom(self, service):
        """Apply a current owner custom choice without probing its destination."""
        from agents.core import settings_db

        from .backend_factory import construct_custom_backend
        from .custom_endpoints import read_router_choice

        previous = getattr(self, '_custom_endpoint_runtime', None)
        try:
            choice = await asyncio.to_thread(read_router_choice)
        except Exception:
            self._custom_endpoint_required = True
            if previous is not None:
                previous.retire()
                await self._close_backend(self._compatible_backend)
            self._custom_endpoint_runtime = None
            self._compatible_backend = None
            return
        if choice.active_key is None:
            if previous is not None or getattr(self, '_custom_endpoint_required', False):
                if previous is not None:
                    previous.retire()
                    await self._close_backend(self._compatible_backend)
                baseline = getattr(self, '_before_custom_compatible', None)
                if baseline is not None:
                    current_pair = await asyncio.to_thread(settings_db.compatible_pair_state)
                    if current_pair[1:] == getattr(self, '_before_custom_pair', None):
                        (self._compatible_backend, self._compatible_model,
                         self._compatible_provider_id, self._cloud_available) = baseline
                    else:
                        await self._close_backend(baseline[0])
                        self._compatible_backend = None
                self._before_custom_compatible = None
                self._before_custom_pair = None
                self._custom_endpoint_runtime = None
            self._custom_endpoint_required = False
            return
        self._custom_endpoint_required = True
        if previous is not None and previous.active and previous.choice == choice:
            try:
                await asyncio.to_thread(previous.check)
                return
            except Exception:
                # Failed health checks retire the old runtime; keep details out
                # of logs because endpoint errors may contain credentials.
                logger.warning('owner custom endpoint health check unavailable')
        previous_signed = getattr(self, '_selected_provider_runtime', None)
        if previous_signed is not None:
            previous_signed.retire()
            await self._close_backend(self._compatible_backend)
            baseline = getattr(self, '_before_selected_compatible', None)
            if baseline is not None:
                (self._compatible_backend, self._compatible_model,
                 self._compatible_provider_id, self._cloud_available) = baseline
            else:
                self._compatible_backend = None
            self._before_selected_compatible = None
            self._selected_provider_runtime = None
            self._selected_provider_required = False
        if previous is None and getattr(self, '_before_custom_compatible', None) is None:
            self._before_custom_compatible = (self._compatible_backend,
                                              self._compatible_model,
                                              self._compatible_provider_id,
                                              self._cloud_available)
            pair = await asyncio.to_thread(settings_db.compatible_pair_state)
            self._before_custom_pair = pair[1:]
        backend = None
        try:
            runtime = await asyncio.to_thread(service.current_runtime)
            if runtime is None or runtime.choice != choice:
                raise ValueError('custom choice changed')
            backend = construct_custom_backend(runtime)
            runtime.bind_backend(backend, self)
            await asyncio.to_thread(runtime.check)
        except Exception:
            logger.error('owner custom endpoint construction refused')
            if backend is not None:
                await self._close_backend(backend)
            if previous is not None:
                previous.retire()
                await self._close_backend(self._compatible_backend)
            self._custom_endpoint_runtime = None
            self._compatible_backend = None
            return
        if previous is not None:
            previous.retire()
            await self._close_backend(self._compatible_backend)
        self._custom_endpoint_runtime = runtime
        self._compatible_backend = backend
        self._compatible_provider_id = runtime.endpoint.identity
        self._compatible_model = runtime.endpoint.model
        self._cloud_available = True

    def _availability_changed(self, lm_up: bool, ol_up: bool) -> bool:
        """Howard's Ollama is tracked separately from the primary backend.

        With LM Studio serving, `_backend_name` stays "lm-studio" whether or not
        Ollama is up, so the base check alone cannot see an Ollama that arrived
        after boot — which is precisely the case that left Howard degraded for a
        whole session against a server that was answering.
        """
        if ol_up != self._ollama_available:
            return True
        return super()._availability_changed(lm_up, ol_up)

    async def refresh_availability(self) -> bool:
        """The base pass, and Ollama's list: a model can come or go while the server stays up."""
        if await super().refresh_availability():
            return True
        await self.refresh_howard_models(max_age=0.0)
        return False

    def without_a_model(self, agents) -> bool:
        """Whether a model server that the hub has not seen yet could be what a message to *agents*
        lacks: none can be found for one of them, or the main server had no model when it was read."""
        if self._backend is not None and self._served_models_known and not self._served_models:
            return True
        with quiet_preview():
            for agent in agents:
                try:
                    self.preview_backend(agent, "")
                except CloudBackendUnavailableError:
                    continue                 # a provider is what this one lacks
                except RuntimeError:
                    return True
                except PermissionError:
                    continue
        return False

    def stands_in_for_a_local_model(self, agent_id: str, route: str) -> bool:
        """Whether a provider got a message to *agent_id* only because no model server runs on this
        computer: with one, this agent would have asked it first."""
        return (route in ("cloud-flash", "cloud-pro", "cloud-compatible") and not self._local_available
                and self._cloud_fallback_mode == "on-demand" and self.get_agent_policy(agent_id) == POLICY_AUTO)

    async def refresh_howard_models(self, max_age: float = 2.0) -> None:
        """Read what Ollama has installed, unless that was done less than *max_age* seconds
        ago. A read that fails leaves the last list; the 5-minute pass notices a server that
        is gone."""
        last = self._ollama_listed_at
        if not self._ollama_available or (last is not None and time.monotonic() - last < max_age):
            return
        self._ollama_listed_at = time.monotonic()
        url = self.ollama_url
        found = await howard_model.read_installed(url)
        if found is not None and url == self.ollama_url:
            self._ollama_installed = found

    def get_agent_policy(self, agent_id: str) -> str:
        # Security floor first: code-enforced, the registry cannot override it.
        if agent_id in LOCAL_ONLY_AGENTS:
            return POLICY_LOCAL
        if agent_id in CLOUD_ONLY_AGENTS:
            return POLICY_CLOUD
        # agents.yaml is the canonical registry (ARCHITECTURE §3) — honor its
        # llm_policy before the in-code sets, which act as fallback defaults.
        registry = registry_policy(agent_id)
        if registry in (POLICY_LOCAL, POLICY_CLAUDE, POLICY_CLOUD, POLICY_AUTO):
            return registry
        if agent_id in CLAUDE_AGENTS:
            return POLICY_CLAUDE
        if agent_id in CLOUD_ONLY_AGENTS:
            return POLICY_CLOUD
        return POLICY_AUTO

    # ── H23.2 model pinning / reproducibility ─────────────────────────────────
    def approved_models(self, agent_id: str) -> list[str]:
        """The agent's approved-model allowlist (empty = unrestricted)."""
        return registry_approved_models(agent_id)

    def is_model_approved(self, agent_id: str, model: str) -> bool:
        """True if *model* is allowed for *agent_id* (an empty allowlist allows all)."""
        allowed = self.approved_models(agent_id)
        return (not allowed) or (model in allowed)

    @staticmethod
    def _models_strict() -> bool:
        # Strict by default (mirrors JARVIS_STRICT_EGRESS); opt out only explicitly.
        return env_flag("JARVIS_STRICT_MODELS", True)

    def _enforce_approved_models(self, agent_id: str, model: str, route: str) -> None:
        """Block (or, opted-out, warn) when routing picks a model off the agent's allowlist."""
        if self.is_model_approved(agent_id, model):
            return
        msg = (
            f"agent '{agent_id}' routed to unapproved model '{model}' "
            f"(route={route}, approved={self.approved_models(agent_id)})"
        )
        if self._models_strict():
            logger.error("model pin violation (blocked): %s", msg)
            raise ModelNotApprovedError(msg)
        logger.warning("model pin violation (JARVIS_STRICT_MODELS=0, allowing): %s", msg)

    def resolve_moa_preset(self, agent_id: str, name_or_model: str) -> tuple[LLMBackend, str, str]:
        """Resolve a Mixture-of-Agents preset (`moa:<name>` or `<name>`) for *agent_id* (H032)."""
        from .moa import build_moa_backend
        backend, model, route = build_moa_backend(self, agent_id, name_or_model)
        self._enforce_cloud_only_route(agent_id, backend, route)
        return backend, model, route

    def preview_backend(self, agent_id: str, prompt: str) -> tuple[LLMBackend, str, str]:
        """Read-only route preview; no job pin resolution or provider dispatch."""
        backend, model, route = self._chosen_or_policy(agent_id, prompt)
        self._enforce_cloud_only_route(agent_id, backend, route)
        self._check_selected_cloud_route(backend, model, route)
        self._check_routing_refusal(route, backend)
        self._refuse_stand_in(route, backend)
        if route not in ("local-moa", "hybrid-moa"):
            self._enforce_approved_models(agent_id, model, route)
        return backend, model, route

    def select_backend(self, agent_id: str, prompt: str) -> tuple[LLMBackend, str, str]:
        """Select backend + model + route, then enforce the agent's approved-model
        allowlist (H23.2). Returns: (backend, model_name, route_name)."""
        backend, model, route = self._select_backend_for_turn(agent_id, prompt)
        if agent_id == "howard":            # after every refusal: the note says who answers
            self._say_howard_note(model)
        return backend, model, route

    def _select_backend_for_turn(self, agent_id: str, prompt: str) -> tuple[LLMBackend, str, str]:
        """The checked choice; a turn that holds bank figures also stays on this computer."""
        if not local_turn.held():
            return self._select_backend_checked(agent_id, prompt)
        try:
            backend, model, route = self._select_backend_checked(agent_id, prompt)
        except (BankFiguresStayLocalError, CloudBackendUnavailableError):
            raise
        except LocalBackendUnavailableError as exc:
            raise _bank_refusal(agent_id, str(exc)) from exc
        if not _on_this_computer(backend):
            raise _bank_refusal(agent_id, f"the model server for {agent_id} is not on this computer", elsewhere=True)
        return backend, model, route

    def _select_backend_checked(self, agent_id: str, prompt: str) -> tuple[LLMBackend, str, str]:
        backend, model, route = self._chosen_or_policy(agent_id, prompt)
        from .job_selection import apply_selection
        backend, model, route = apply_selection(self, agent_id, backend, model, route)
        if local_turn.held() and not route.startswith(("local", "ollama")):
            raise _bank_refusal(agent_id, f"bank figures cannot go to route {route}")
        self._enforce_cloud_only_route(agent_id, backend, route)
        self._check_selected_cloud_route(backend, model, route)
        self._check_routing_refusal(route, backend)
        self._refuse_stand_in(route, backend)
        if route not in ("local-moa", "hybrid-moa"):
            self._enforce_approved_models(agent_id, model, route)
        from agents.core.memory.second_brain import private_context_active, strict_loopback_backend

        if private_context_active() and not strict_loopback_backend(agent_id, backend, route):
            raise LocalBackendUnavailableError("Private memory requires a loopback local model")
        return backend, model, route

    def _chosen_or_policy(self, agent_id: str, prompt: str) -> tuple[LLMBackend, str, str]:
        """The route the owner chose for this turn (H076), else the agent's policy route.

        A choice that cannot answer raises; the policy route never stands in for it. Every
        check the callers make after this one applies to a chosen route as to any other."""
        from agents.core import agent_overrides, session_runtime

        agent_overrides.check_on(self, agent_id, session_runtime.surface())   # H260
        chosen = session_runtime.route_for(self, agent_id)
        if chosen is None:
            try:
                backend, model, route = self._select_backend_inner(agent_id, prompt)
            except RuntimeError as exc:
                # A turn that would have gone to the cloud: OpenRouter's refusal is why it cannot.
                if (type(exc) in (RuntimeError, CloudBackendUnavailableError)
                        and not local_turn.strict_local()
                        and (self._cloud_fallback_mode != "never"
                             or self.get_agent_policy(agent_id) == POLICY_CLOUD)):
                    self._check_routing_refusal()
                raise
            compatible = getattr(self, "_compatible_backend", None)
            if compatible is not None and route.startswith("cloud"):
                backend, model, route = compatible, self._compatible_model, "cloud-compatible"
        else:
            backend, model, route = chosen
        session_runtime.check_hold(self, route)
        return backend, model, route

    def _refuse_stand_in(self, route, backend=None):
        """A chosen provider that stands alone and cannot answer is not replaced by another. The
        portal account (H385) stands in for nothing: the owner named it for this turn."""
        from .nous_portal_backend import on_portal
        from .providers import get_profile, stands_alone

        if on_portal(backend) is not None:
            return

        chosen = getattr(self, "_compatible_provider_id", "") or ""
        if (route.startswith("cloud") and getattr(self, "_compatible_backend", None) is None
                and stands_alone(chosen)):
            try:
                name = get_profile(chosen).display_name
            except KeyError:
                name = "provider"
            raise LocalBackendUnavailableError(f"explicit {name} main route is unavailable")

    def _enforce_cloud_only_route(self, agent_id, backend, route):
        if agent_id not in CLOUD_ONLY_AGENTS:
            return
        if route in ("local-moa", "hybrid-moa"):
            members = [(member[1], member[-1]) for member in getattr(backend, "_proposers", ())]
            members.append((getattr(backend, "_agg_backend", None), getattr(backend, "_agg_route", "")))
            if all(member_route.startswith(("cloud", "claude"))
                   and not self._known_local_compatible(member_backend, member_route)
                   for member_backend, member_route in members):
                return
        elif route.startswith(("cloud", "claude")) and not self._known_local_compatible(backend, route):
            return
        raise CloudBackendUnavailableError()

    def _known_local_compatible(self, backend, route):
        if route != "cloud-compatible":
            return False
        effective = getattr(backend, "_backend", backend)
        runtime = getattr(effective, "_custom_endpoint_runtime", None)
        if runtime is not None:
            return runtime.endpoint.destination_class != "public"
        if (effective is self._compatible_backend
                and _kind_of(getattr(self, "_compatible_provider_id", "")) == "openai-compatible"):
            from urllib.parse import urlsplit, urlunsplit

            from .custom_endpoints import CustomEndpointInvalid, classify_url

            try:
                original = getattr(effective, "base_url", None)
                if not isinstance(original, str) or not original:
                    return True
                parts = urlsplit(original)
                if parts.query or parts.fragment:
                    return True
                origin = urlunsplit((parts.scheme, parts.netloc, "/v1", "", ""))
                return classify_url(origin) != "public"
            except (CustomEndpointInvalid, TypeError, ValueError):
                return True
        return False

    def _check_selected_cloud_route(self, backend, model, route):
        """A changed cross-process selection cannot fall through a stale router."""
        if not route.startswith('cloud'):
            return
        from .nous_portal_backend import on_portal, require_current

        portal = on_portal(backend)
        if portal is not None:                     # H385: bound to the owner's consent, not to the hub's choice
            require_current(portal, model)
            return
        if getattr(self, "_compatible_provider_id", "") == "chatgpt-plan":
            from agents.core import chatgpt_connection

            plan = self._compatible_backend
            if (plan is None or plan is not getattr(backend, "_backend", backend)
                    or plan.generation != chatgpt_connection.selected_chat_generation(model)):
                raise CloudBackendUnavailableError()
        custom = getattr(self, '_custom_endpoint_runtime', None)
        if custom is not None:
            effective = getattr(backend, '_backend', backend)
            if (not custom.active or effective is not custom.backend
                    or model != custom.endpoint.model or not custom.proven_consent()):
                raise LocalBackendUnavailableError('custom endpoint is unavailable')
        elif getattr(self, '_custom_endpoint_required', False):
            raise LocalBackendUnavailableError('custom endpoint choice is unavailable')
        from pathlib import Path

        from agents.core import settings_db

        from .provider_selection import read_selection
        from .providers import selection_gates

        runtime = getattr(self, '_selected_provider_runtime', None)
        if not selection_gates.LEASES_SUPPORTED and runtime is None:
            return  # Signed selection cannot be committed on this host.
        if not Path(settings_db.DB_PATH).exists() and runtime is None:
            return
        try:
            selected = _read_selection_settled(read_selection, selection_gates)
        except selection_gates.SelectionNotPrivate as exc:
            if runtime is None:
                return  # Nor in a store that is not private: no signed CAS can land there.
            raise LocalBackendUnavailableError('selected signed provider state is unreadable') from exc
        except Exception as exc:
            raise LocalBackendUnavailableError('selected signed provider state is unreadable') from exc
        if selected is None:
            if runtime is not None or getattr(self, '_selected_provider_required', False):
                raise LocalBackendUnavailableError('selected signed provider changed')
            return
        effective = getattr(backend, '_backend', backend)
        if (runtime is None or runtime.selection != selected or not runtime.active
                or effective is not runtime.backend or model != runtime.binding.model):
            raise LocalBackendUnavailableError('selected signed provider is unavailable')

    def check_data_handling(self, backend, model, route="", *, actual_use=True):
        """Fresh H513 dispatch check; never wrap or replace the selected backend."""
        from .moa import committee_of

        committee = committee_of(backend)       # also under the guardrails: every member, not its aggregator alone
        if committee is not None:
            return committee.authorize_data_handling(actual_use=actual_use)
        from .data_handling import authorize
        return authorize(self, backend, model, route, actual_use=actual_use)

    def data_handling_posture(self):
        from .data_handling import posture
        return posture(self)

    def _select_backend_inner(self, agent_id: str, prompt: str) -> tuple[LLMBackend, str, str]:
        """Core multi-factor routing; wrapped by select_backend for pin enforcement.

        Returns: (backend, model_name, route_name)
        """
        # Howard special case: the Ollama model the owner chose for him
        if agent_id == "howard":
            return self._select_howard_backend()

        bank_figures = local_turn.held()
        if bank_figures and (agent_id in CLOUD_ONLY_AGENTS or not self._local_available):
            raise _bank_refusal(agent_id, f"no local model can take {agent_id}'s bank figures")
        strict_local = env_flag("JARVIS_STRICT_LOCAL", False)
        if strict_local and agent_id in CLOUD_ONLY_AGENTS:
            raise CloudBackendUnavailableError()
        policy = POLICY_LOCAL if strict_local or bank_figures else self.get_agent_policy(agent_id)

        if agent_id in CLOUD_ONLY_AGENTS and not self._cloud_permitted():
            raise CloudBackendUnavailableError()

        # H032 — Mixture-of-Agents committee preset routing (`moa:<name>` or active preset).
        if isinstance(self._local_model, str) and self._local_model.startswith("moa:"):
            return self.resolve_moa_preset(agent_id, self._local_model)

        from .moa import get_active_preset_name, get_preset
        active_moa = get_active_preset_name()
        if active_moa and agent_id not in DEEP_THINK_AGENTS:
            preset = get_preset(active_moa)
            if preset is not None:
                if policy == POLICY_LOCAL and not strict_local and not preset.is_pure_local:
                    pass
                else:
                    return self.resolve_moa_preset(agent_id, active_moa)

        # Deep-think agents: same LM Studio backend, different model slot (DDR5).
        # Only when local is available AND the deep model is actually there
        # (O26-P0.5/F5); falls through to normal routing otherwise.
        if agent_id in DEEP_THINK_AGENTS and self._local_available and self._deep_model_available():
            return self._backend, self._configured_deep_model(), "local-deep"

        token_count = estimate_tokens(prompt)

        if policy == POLICY_LOCAL:
            if self._local_available:
                return self._backend, self._local_model, "local"
            # NON-NEGOTIABLE (MOONSHOT §5.1 / AGENTS.md): strict-local agents
            # never leave the machine — no cloud fallback, fail closed instead.
            raise LocalBackendUnavailableError(
                f"Local backend unavailable for {agent_id} (policy=local) — "
                "strict-local agents never fall back to cloud; start LM Studio/Ollama"
            )

        if policy == POLICY_CLAUDE:
            if self._claude_available and not cloud_spend.refusal(self):
                return self._claude_backend, self._claude_model, "claude"
            logger.warning(f"Claude unavailable for {agent_id}, falling back to cloud")
            if self._cloud_permitted() and self._cloud_fallback_mode != "never":
                return self._gemini_backend, self._gemini_model, "cloud-fallback"
            if self._local_available:
                logger.warning(f"No cloud backend for {agent_id}, falling back to local")
                return self._backend, self._local_model, "local-fallback"
            raise RuntimeError(f"No LLM backend available for {agent_id}")

        if policy == POLICY_CLOUD:
            if self._cloud_permitted():
                return self._gemini_backend, self._gemini_model, "cloud"
            if agent_id in CLOUD_ONLY_AGENTS:
                raise CloudBackendUnavailableError()
            logger.warning(
                f"Cloud backend unavailable for {agent_id} (policy=cloud), falling back to local"
            )
            if self._local_available:
                return self._backend, self._local_model, "local-fallback"
            raise RuntimeError(f"No LLM backend available for {agent_id}")

        # POLICY_AUTO: prefer Claude for heavy agents, local for light
        if agent_id in CLAUDE_AGENTS and self._claude_available and not cloud_spend.refusal(self):
            # A CLAUDE_AGENTS agent always routes to Claude — the token count
            # does not change the backend, model, or route name.
            return self._claude_backend, self._claude_model, "claude"

        # Default: local first, cloud if context too big — governed by the
        # /admin llm.cloud_fallback knob (never | on-demand | always):
        #   never     → auto-policy agents NEVER spill to cloud (local or fail)
        #   on-demand → spill only when the context outgrows the local window
        #   always    → prefer cloud for auto agents whenever it's available
        if self._cloud_fallback_mode == "always" and self._cloud_permitted():
            return self._gemini_backend, self._gemini_model, "cloud-flash"
        # H7.5 — Complexity escalation: heavy prompts for auto-policy agents
        # are routed to the deep local slot (DDR5) when AUTO_DEEP_ENABLED.
        # This only applies here (token_count <= local threshold path) because
        # oversized prompts already spill to cloud via the branches below.
        if token_count <= self._local_max and self._local_available:
            if _auto_deep() and self._deep_model_available() and is_heavy_request(
                    prompt, question=_ASKED.get()):
                logger.debug(
                    "Complexity escalation: routing %s to deep slot (local-deep)", agent_id
                )
                return self._backend, self._configured_deep_model(), "local-deep"
            return self._backend, self._local_model, "local"
        if self._cloud_fallback_mode != "never":
            if token_count <= self._flash_max and self._cloud_permitted():
                return self._gemini_backend, self._gemini_model, "cloud-flash"
            if self._cloud_permitted():
                return self._gemini_backend, DEFAULT_GEMINI_PRO_MODEL, "cloud-pro"

        if self._local_available:
            logger.warning("Cloud unavailable, falling back to local (context may be truncated)")
            return self._backend, self._local_model, "local-fallback"

        raise RuntimeError("No LLM backend available")

    def _howard_choice(self) -> tuple[Optional[tuple[LLMBackend, str, str]], str]:
        """What answers as Howard now, and why it is not his own model ("" when it is).

        His own (``llm.howard_model``) when Ollama has it, or when Ollama's list is not
        known. Else the owner's default local model, else another one Ollama has. Only
        servers on this machine are looked at; None when none of them has a model."""
        wanted = getattr(self, "_howard_model", None) or HOWARD_OLLAMA_MODEL
        listed = getattr(self, "_ollama_installed", None)
        in_cloud = howard_model.cloud_name(wanted)
        if self._ollama_available:
            if not in_cloud and (listed is None or listed.holds(wanted)):
                return (self._ollama_backend, wanted, "ollama-howard"), ""
            listed = listed or howard_model.Installed()
            in_cloud = in_cloud or howard_model.tagged(wanted) in listed.cloud
        why = "cloud" if in_cloud else "missing" if self._ollama_available else "offline"

        def allowed(name: str) -> bool:
            return not self._models_strict() or self.is_model_approved("howard", name)

        ollama_main = self._ollama_available and self._backend_name == "ollama"
        if self._local_available and not ollama_main:
            main = self._main_chat_model(allowed)
            if main:
                return (self._backend, main, "local-fallback"), why
        if self._ollama_available:
            other = listed.pick(self._local_model, allowed)
            return ((self._ollama_backend, other, "ollama-howard") if other else None), why
        if self._local_available:           # it lists no model: its own error says so
            return (self._backend, self._local_model, "local-fallback"), why
        return None, why

    def _main_chat_model(self, allowed) -> Optional[str]:
        """The main local server's model that can stand in for Howard's, when it lists any."""
        def can_chat(name) -> bool:
            return (isinstance(name, str) and not name.startswith("moa:") and not howard_model.cloud_name(name)
                    and not howard_model.embedding_only({"name": name}) and allowed(name))

        served = getattr(self, "_served_models", None) or set()
        if not served and not getattr(self, "_detected_model", None):
            return None
        return next((name for name in (self._local_model, *sorted(served)) if can_chat(name)), None)

    def _select_howard_backend(self) -> tuple[LLMBackend, str, str]:
        """Howard's backend, model and route, or a refusal."""
        chosen, why = self._howard_choice()
        if chosen is not None:
            return chosen
        if self._ollama_available:          # the server is up; the reply alone says it is not
            self._say(howard_model.note(self._howard_model, why, None))
        # NON-NEGOTIABLE (MOONSHOT §5.1): Howard is LOCAL_ONLY — the digital twin's
        # archive never leaves the machine. No cloud fallback; fail closed.
        raise LocalBackendUnavailableError(
            "No local model available for howard (strict-local) — "
            "start Ollama or LM Studio; cloud fallback is forbidden"
        )

    def howard_note(self, answered: str = "") -> str:
        """What to tell the owner under Howard's answer: "" while his own model writes it.
        *answered* is the model that wrote it, when a job's provider pin decided that."""
        chosen, why = self._howard_choice()
        return howard_model.note(self._howard_model, why, answered or chosen[1]) if chosen is not None and why else ""

    def _say_howard_note(self, model: str) -> None:
        """Put the note beside the reply, unless a job's own pin chose *model*."""
        from .job_selection import pinned

        chosen, why = self._howard_choice()
        if chosen is not None and why and chosen[1] == model and not pinned():
            self._say(howard_model.note(self._howard_model, why, model))

    def _say(self, text: str) -> None:
        from agents.core.turn_notices import record_turn_notice

        record_turn_notice("howard_model", text)
        if text != getattr(self, "_howard_logged", ""):     # once per state, not once per message
            self._howard_logged = text
            logger.warning("%s", text)

    def ollama_default_model(self) -> str:
        """The model a caller that names Ollama and no model gets: Howard's when it is
        installed, else another chat model Ollama has on this machine."""
        listed = getattr(self, "_ollama_installed", None)
        wanted = getattr(self, "_howard_model", None) or HOWARD_OLLAMA_MODEL
        if not howard_model.cloud_name(wanted) and (listed is None or listed.holds(wanted)):
            return wanted
        other = (listed or howard_model.Installed()).pick(self._local_model, lambda _name: True)
        if other is None:
            raise LocalBackendUnavailableError("Ollama has no local model that can chat")
        return other

    def set_cloud_fallback_mode(self, mode) -> None:
        """Live update from /admin → llm.cloud_fallback (settings watcher, ≤30s)."""
        mode = str(mode or "on-demand").strip().lower()
        if mode not in ("never", "on-demand", "always"):
            mode = "on-demand"
        if mode != self._cloud_fallback_mode:
            logger.info("Cloud fallback mode → %s", mode)
        self._cloud_fallback_mode = mode

    def set_agent_overrides(self, table, *, cloud_allowed: bool = False) -> None:
        """H260: the owner's per-agent models and switches (``llm.agent_overrides``), and
        whether a chosen model may be a cloud one; pushed at every settings load."""
        self.agent_overrides = table
        self.agent_cloud_allowed = cloud_allowed is True

    @staticmethod
    def _resolve_threshold(value, default: int) -> int:
        """Coerce an /admin threshold to an int. Non-positive / blank / bad → no
        limit (sys.maxsize), so '0' in /admin means 'route everything here'."""
        try:
            n = int(value)
        except (TypeError, ValueError):
            return default
        return n if n > 0 else sys.maxsize

    def set_daily_cost_cap(self, value) -> None:
        """Live update from /admin → llm.daily_cost_cap_usd. 0 / unset = no cap."""
        try:
            cap = float(value or 0)
        except (TypeError, ValueError):
            cap = 0.0
        cap = max(0.0, cap)
        if cap != self._daily_cost_cap:
            logger.info("Daily cloud spend cap → %s",
                        f"${cap:.2f}" if cap else "none")
        self._daily_cost_cap = cap

    def _cloud_permitted(self) -> bool:
        """Check automatic cloud selection. Dispatch rechecks the actual destination."""
        if not self._cloud_available:
            return False
        reason = cloud_spend.refusal(self)
        if reason:
            logger.warning("%s", reason)
        return not reason

    def set_local_max(self, value) -> None:
        """Live update from /admin → llm.hybrid_local_max. Prompts up to this many
        input tokens route to the local model (0 = unlimited)."""
        resolved = self._resolve_threshold(value, LOCAL_MAX_TOKENS)
        if resolved != self._local_max:
            shown = "unlimited" if resolved == sys.maxsize else resolved
            logger.info("Local routing threshold → %s tokens", shown)
        self._local_max = resolved

    def set_flash_max(self, value) -> None:
        """Live update from /admin → llm.hybrid_flash_max. Prompts up to this many
        input tokens route to cloud Flash (above → Pro); 0 = unlimited."""
        resolved = self._resolve_threshold(value, FLASH_MAX_TOKENS)
        if resolved != self._flash_max:
            shown = "unlimited" if resolved == sys.maxsize else resolved
            logger.info("Flash routing threshold → %s tokens", shown)
        self._flash_max = resolved

    def set_active_model(self, model: str) -> None:
        """Switch the active local model used for `local` routing tiers.

        Updates both the auto-detected name (base class) and `_local_model`,
        which drives select_backend()/get_model() for POLICY_AUTO/local agents."""
        super().set_active_model(model)
        self._local_model = model

    def get_howard_model(self) -> str:
        """The model that answers as Howard now (not always the one the owner chose)."""
        chosen, _why = self._howard_choice()
        return chosen[1] if chosen is not None else HOWARD_FALLBACK_MODEL

    def get_model(self, agent_id: str) -> str:
        """Return the appropriate model name for this agent."""
        if agent_id == "howard":
            chosen, _why = self._howard_choice()
            return chosen[1] if chosen is not None else self._local_model
        if agent_id in CLAUDE_AGENTS and self._claude_available and not cloud_spend.refusal(self):
            return self._claude_model
        if agent_id in DEEP_THINK_AGENTS and self._local_available:
            return self._configured_deep_model()
        return self._local_model

    @property
    def backend(self) -> LLMBackend:
        if not self._local_available and not self._cloud_available:
            raise RuntimeError(
                "No LLM backend available. Start LM Studio/Ollama or configure GEMINI_API_KEY."
            )
        return self._claude_backend or self._backend or getattr(self, "_compatible_backend", None) or self._gemini_backend

    @property
    def name(self) -> str:
        parts = []
        if self._local_available:
            parts.append(self._backend_name)
        if self._ollama_available:
            parts.append("ollama-howard")
        if self._claude_available:
            parts.append("claude")
        if getattr(self, "_compatible_backend", None) is not None:
            parts.append("cloud-compatible")
        elif self._cloud_available:
            parts.append("gemini")
        return "+".join(parts) if parts else "none"

    def get_route_name(self, agent_id: str, prompt: str) -> str:
        _, _, route = self.select_backend(agent_id, prompt)
        return route

    def provider_catalog(self) -> list[dict]:
        """Return declared provider profiles without probing network backends."""
        from .custom_endpoint_service import profile_for
        from .custom_endpoints import CustomEndpointInvalid, list_endpoints
        from .providers import provider_catalog
        from .providers.selection_gates import SelectionUnavailable
        builtins = provider_catalog()
        try:
            return builtins + [profile_for(item).status() for item in list_endpoints()]
        except (CustomEndpointInvalid, SelectionUnavailable):
            return builtins

    async def aclose(self) -> None:
        """Close every backend's HTTP client pool (BUG-7).

        The base class only closes the local LM Studio / Ollama backend; the
        hybrid router also owns Gemini, Claude and the Howard/Ollama backends,
        each holding a pooled httpx.AsyncClient. Best-effort: `_close_backend`
        swallows per-backend errors so shutdown never raises.
        """
        await super().aclose()
        for attr in ("_gemini_backend", "_claude_backend", "_ollama_backend", "_task_lm_studio", "_compatible_backend"):
            backend = getattr(self, attr, None)
            if backend is not None:
                await self._close_backend(backend)
                setattr(self, attr, None)
        from .auxiliary_routes import close_backends
        await close_backends(self)
        baseline = getattr(self, '_before_selected_compatible', None)
        if baseline is not None:
            await self._close_backend(baseline[0])
            self._before_selected_compatible = None
        custom_baseline = getattr(self, '_before_custom_compatible', None)
        if custom_baseline is not None:
            await self._close_backend(custom_baseline[0])
            self._before_custom_compatible = None
