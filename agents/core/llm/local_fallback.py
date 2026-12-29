"""The owner's ordered model list, tried in turn when a model call fails (H031, H374).

``llm.local_fallbacks`` (``fallback_settings``) holds the rows. One :class:`ModelOrder`
belongs to one generation. After a rate limit, an overload, a refused key or a failed
connection it picks the next row this agent may use, and the same text request or tool
round continues there. A reply with nothing in it moves the list on as well, and that model does
not rest (H392). Tools that already ran are not run again.

Each hop is a new egress and spend decision, taken when the hop happens and again at the
physical request:

* a local-only agent, a strict-local hub, a private turn or ``cloud_fallback=never`` never
  reaches a cloud row;
* the agent's approved models, the managed settings layer, the daily spend cap and the
  provider's data-handling consent apply to the fallback model itself;
* the row names the host the owner accepted; another destination is refused;
* on every channel, a turn a local model already worked on is never sent to a cloud row;
* a web chat sends a cloud fallback only what that chat may send to a cloud model, which
  never includes the answers of other agents.

A row that may not be used, or that the conversation does not fit, is skipped and the
turn's notice says why.

A model that failed rests for a while (H606, ``model_rests``): the next generation starts at
the first one that does not. A resting model, the primary included, is asked only when no
other one in the list can answer.
"""

import asyncio
import inspect
import json
import logging
import time
from asyncio import current_task
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field, replace

from .. import managed_scope, trajectory
from ..env_config import env_flag
from ..security.guardrails import GuardrailsEngine, bind_guardrails
from ..turn_compaction import TurnCompaction, request_room
from ..turn_notices import record_turn_notice
from ..turn_usage import _wire_model, model_usage_scope
from . import nous_portal
from .base import (
    LMStudioBackend,
    OllamaBackend,
    is_backend_failure_reply,
    local_backend_degraded_reply,
)
from .custom_endpoint_options import billed_by
from .data_handling import (
    DataHandlingRefused,
    physical_request_guard_active,
    physical_request_scope,
)
from .effective_window import resolve_effective_window
from .fallback_settings import (
    endpoint_host,
    fixed_models,
    is_cloud_row,
    local_fallbacks,
    wire_model,
)
from .job_selection import current_selection
from .key_pools import runs_on_own_key
from .model_rests import Rests, note, reason_of
from .model_rests import rests as failure_rests
from .model_roles import public_local_origin
from .nous_portal_backend import backend_for
from .physical_local import physical_local_required, physical_local_scope
from .provider_errors import (
    GEMINI_DEGRADED_REPLY,
    ProviderFailure,
    forward_failures,
    moves_chain,
    note_provider_failure,
    provider_failure_scope,
)
from .request_context import current_session, job_reasoning_active, selected_reasoning
from .tokenizer import estimate_tokens
from .tool_protocol import TokenUsage
from .usage_context import current_observer, observer_scope

logger = logging.getLogger("jarvis.llm.fallback")

_LOCAL_PROVIDERS = {LMStudioBackend: "lm-studio", OllamaBackend: "ollama"}

_answered = ContextVar("local_fallback_models", default=None)


@dataclass
class ModelCalls:
    """What one model did in a generation, so each model is billed for its own work."""

    model: str
    route: str
    usage: TokenUsage | None = None   # the provider's counts, summed over this model's rounds
    answered: bool = False            # it wrote text or asked for a tool
    unreported: int = 0               # estimated output of rounds without provider counts
    sent: int = 0                     # estimated size of a text request
    endpoint: tuple | str | None = None     # who bills: a named endpoint with its declared price, or a provider's id
    api_calls: int = 0                # transport requests dispatched for this model

    def add(self, usage):
        from agents.core.orchestrator import _sum_usage

        self.usage = _sum_usage(self.usage, usage)


@dataclass(frozen=True)
class FallbackAnswer:
    """The last fallback target a request was sent to, for the meter and the audit row."""

    provider: str
    model: str   # the wire model
    route: str
    after: str   # "anthropic/claude-x (HTTP 429)", oldest first, joined with ", "
    skipped: str = ""
    calls: list = field(default_factory=list)   # every model that got a request, the first one included

    def billed(self, route=""):
        """The rows that cost something. A model whose only calls were refused generated
        nothing; the last model always has a row, as a turn without a list does. *route* is
        the caller's own name for the first model's route."""
        from ..cost_tracker import route_bills_nothing

        first = self.calls[0]
        if route and route_bills_nothing(route) == route_bills_nothing(first.route):
            first.route = route
        return [row for row in self.calls if row is self.calls[-1] or row.answered
                or (row.usage is not None and row.usage.reported)]


@contextmanager
def fallback_models():
    """Return actual selectors to the enclosing per-agent meter, including child tasks.

    A turn inside a turn (a sub-agent, a workflow step) may use the same agent id. It has its
    own meter maps and bill, so its selectors never reach the turn that started it."""
    from agents.core.orchestrator import turn_meter

    turn = turn_meter()
    outer, parent = _answered.get() or (None, None)
    models = {}
    token = _answered.set((turn, models))
    try:
        yield models
    finally:
        # Also when the turn ends in an error or runs out of time: what ran is billed.
        if parent is not None and outer is turn:
            parent.update(models)
        _answered.reset(token)


_merge_calls = ContextVar("local_fallback_merge_calls", default=None)


@contextmanager
def merge_meter():
    """Collect what the models that join the agents' answers did, for the turn's bill."""
    calls = []
    token = _merge_calls.set(calls)
    try:
        yield calls
    finally:
        _merge_calls.reset(token)


def report_merge(rows):
    calls = _merge_calls.get()
    if calls is not None:
        calls.extend(rows)


def record_answer(agent_id, answer, reply):
    """One audit row naming the provider and model that served the turn, best effort."""
    from ..app_state import get_orch
    from ..security.types import SecurityEvent, SecurityEventType

    failed = not isinstance(reply, str) or not reply.strip() or is_backend_failure_reply(reply.lstrip())
    try:
        log = getattr(get_orch(), "audit", None)
        if log is None:
            return
        preview = f"{agent_id}: {answer.provider}/{answer.model} after {answer.after}"
        if answer.skipped:
            preview += f"; skipped {answer.skipped}"
        log.log(SecurityEvent(
            event_type=SecurityEventType.LLM_CALL, timestamp=time.time(), content_preview=preview[:500],
            action_taken="model_fallback_failed" if failed else "model_fallback_answered"))
    except Exception:  # noqa: BLE001 - the answer is already with the user
        logger.warning("fallback answer was not written to the audit log", exc_info=True)


@dataclass(frozen=True)
class Target:
    """One provider and model a generation may be sent to."""

    provider: str
    model: str
    wire: str
    route: str
    backend: object   # guardrails-wrapped, what the caller generates with
    native: object = field(repr=False)
    host: str = ""      # cloud: the accepted destination
    origin: str = ""    # local: the loopback origin
    owned: bool = False  # built for this generation, closed with it

    @property
    def cloud(self):
        return not self.origin

    @property
    def name(self):
        return f"{self.provider}/{self.wire}"

    @property
    def rest_name(self):
        return self.provider, self.origin or self.host, self.wire


def _owner_turn():
    """Only the owner is told which models were skipped and why."""
    from agents.core.orchestrator import current_principal

    return getattr(current_principal(), "admin", False) is True


def _native(backend):
    return backend._backend if type(backend) is GuardrailsEngine else backend


def reply_limit(max_tokens, window_tokens):
    """The reply limit for a fallback model with this known window (None when unknown).

    An automatic limit (0) is taken from the model's own window, never from the window of
    the model that failed. An owner's limit stays, but may not exceed a quarter of the
    window: past that the prompt would have no room.
    """
    if not window_tokens:
        return max(0, max_tokens)
    share = max(1, window_tokens // 4)
    return min(max_tokens, share) if max_tokens > 0 else share


def _model_settings(provider):
    """The settings a managed policy pins to fix a cloud provider's own model."""
    from .providers import COMPATIBLE_MODEL, get_profile

    try:
        own = get_profile(provider).model_setting
    except KeyError:
        own = COMPATIBLE_MODEL
    return ("compatible_provider", COMPATIBLE_MODEL) if own == COMPATIBLE_MODEL else (own,)


def _pinned(*names):
    return [pin for name in names if (pin := managed_scope.setting_pin("llm", name)) is not None]


def _pinned_elsewhere(provider, model, *, cloud):
    """Whether a managed policy fixes another model for the route *provider* uses."""
    if not cloud:
        return any(pin[0] != model for pin in _pinned("default_model"))
    return any(pin[0] not in (provider, model) for pin in _pinned(*_model_settings(provider)))


def _primary_target(agent, backend, model):
    """The failed-over-from route, or None when it is not one the list applies to."""
    router = agent.llm_router
    native = _native(backend)
    provider = _LOCAL_PROVIDERS.get(type(native))
    if provider:
        origin = public_local_origin(native.base_url)
        deep = getattr(router, "_configured_deep_model", None)
        models = {getattr(router, "_local_model", None), deep() if callable(deep) else None}
        if (not origin or agent.id == "athena" or getattr(router, "_backend", None) is not native
                or model not in models or _pinned("default_model")):
            return None
        return Target(provider, model, wire_model(provider, model), "local", backend, native, origin=origin)
    if not any(native is getattr(router, slot, None)
               for slot in ("_gemini_backend", "_claude_backend", "_compatible_backend")):
        return None
    profile = getattr(native, "profile", None)
    provider = getattr(profile, "id", "") or ("gemini" if native is router._gemini_backend else "anthropic")
    if _pinned(*_model_settings(provider)):
        return None
    return Target(provider, model, model, "cloud", backend, native, host=_slot_host(native, provider))


def _slot_host(native, provider):
    from .fallback_settings import provider_host

    base = (getattr(native, "_signed_base", None) or getattr(native, "base_url", None)
            or getattr(native, "endpoint", None))
    return endpoint_host(base) if base else provider_host(provider)


def _row_name(row):
    """The name a row's model rests under: the one :class:`Target` gives it."""
    provider, model = row["provider"], row["model"]
    if is_cloud_row(row):
        return provider, row["host"], model
    return provider, row["origin"], wire_model(provider, model)


def local_slot(router, provider, origin):
    """The router's own connection to this local server, or None when it has none."""
    slots = [getattr(router, "_backend", None)]
    if getattr(router, "_ollama_available", False) is True:
        slots.append(getattr(router, "_ollama_backend", None))
    return next((slot for slot in slots if _LOCAL_PROVIDERS.get(type(slot)) == provider
                 and public_local_origin(slot.base_url) == origin), None)


def _cloud_adapter(router, provider, model):
    """``(native, route, owned)`` for a cloud row: the router's own adapter, or one built
    from the provider's declaration and the key the owner already set for it."""
    if provider == "gemini":
        return getattr(router, "_gemini_backend", None), "cloud-fallback", False
    if provider == "anthropic":
        return getattr(router, "_claude_backend", None), "claude", False
    if provider == nous_portal.PROVIDER:
        return backend_for(router, model), "cloud-compatible", False
    slot = getattr(router, "_compatible_backend", None)
    if slot is not None and getattr(router, "_compatible_provider_id", "") == provider:
        return slot, "cloud-compatible", False
    settings = getattr(router, "_admin_setting", None)
    from .backend_factory import construct_backend
    from .key_pools import router_pool
    try:
        # H372 — with the provider's whole key pool: added keys count, removed ones do not,
        # and a refused one is followed by the next.
        pool = router_pool(router, provider)
        return (construct_backend(provider, model=model, settings=settings, auth_pool=pool),
                "cloud-compatible", True)
    except Exception as exc:  # noqa: BLE001 - an adapter that cannot be built is not used
        logger.info("fallback provider %s is not available (%s)", provider, type(exc).__name__)
        return None, "", False


class ModelOrder:
    """One generation's original route and remaining alternatives, never shared by agents."""

    def __init__(self, agent, primary, rows, *, prompt=None, full_prompt=None, dispatch=None,
                 merge=False, local_work=False):
        self.agent = agent
        self.merge = merge     # joining other agents' answers, not answering the user's message
        self.primary = primary
        self.client = primary.native.client if primary.origin else None
        self.rows = rows
        self.target = primary
        self.queue = list(rows)   # the rows still to look at
        self.resting = []         # rows passed over because they rest, asked when nothing else is left
        self.rests = Rests()
        self.failed_now = set()   # the names that got a rest from this generation
        self.index = 0         # how many alternatives were tried
        self.active = True
        self.sent_prompt = prompt        # the user text the current target was given
        self.full_prompt = full_prompt if full_prompt is not None else prompt
        self.cloud_dispatch = dispatch   # the web chat's disclosure for the current target
        self.failed = []       # "provider/model (HTTP 429)" per failed call
        self.refused = set()   # providers that refused the key or account this turn
        self.skipped = []      # "provider/model: reason"
        self._skipped_now, self._reason = [], ""   # for the notice of the current hop
        self.local_work = local_work   # a local model already wrote or ran something in this turn
        self.dropped_history = False
        self.calls = [ModelCalls(primary.model, primary.route, endpoint=billed_by(primary.backend))]
        self._called = primary     # the target of ``calls[-1]``
        self.request_tokens = 0    # estimated size of the text request about to be sent
        self.unasked = True        # no model was chosen for a request yet
        self._last_round = False   # the models that rest are being asked after all
        self._started_at = ""      # why the primary was passed over, for the first notice
        self.began, self.asked_at = time.monotonic(), None   # when the call still running was made
        self.out_of_time = False   # the tool loop ran into its own time limit
        self._owned = []

    # The tool loop and the text loop read the current target through these.
    @property
    def model(self):
        return self.target.model

    @property
    def backend(self):
        return self.target.backend

    @property
    def native(self):
        return self.target.native

    @property
    def cloud(self):
        return self.target.cloud

    def current(self):
        """The list and the primary choice are still the ones this generation started with."""
        if not self.active or current_task().cancelling() or local_fallbacks() != self.rows:
            return False
        try:
            if not self.primary.origin:
                return not _pinned(*_model_settings(self.primary.provider))
            again = _primary_target(self.agent, self.primary.backend, self.primary.model)
        except managed_scope.ManagedUnreadable:
            return False
        return again is not None and again.origin == self.primary.origin and self.primary.native.client is self.client

    # ── choosing the next row ────────────────────────────────────────────────────

    def _cloud_refusal(self):
        """Why no cloud model may see this turn, or empty."""
        from ..memory.second_brain import private_context_active
        from ..session_runtime import current as turn_choices
        from .hybrid_router import LOCAL_ONLY_AGENTS, POLICY_LOCAL

        router = self.agent.llm_router
        policy = getattr(router, "get_agent_policy", None)
        if (self.agent.id in LOCAL_ONLY_AGENTS or not callable(policy)
                or policy(self.agent.id) == POLICY_LOCAL):
            return "this agent only uses local models"
        if env_flag("JARVIS_STRICT_LOCAL", False) or physical_local_required():
            return "only local models are allowed"
        if private_context_active():
            return "this turn holds private memory"
        choices = turn_choices()
        if choices is not None and choices.hold:   # H076: local routes only while they cannot be read
            return "the saved model choices cannot be read"
        if getattr(router, "_cloud_fallback_mode", "never") == "never":
            return "cloud fallback is off"
        return ""

    def _local_target(self, row):
        router, provider, model = self.agent.llm_router, row["provider"], row["model"]
        manager = getattr(router, "model_manager", None)
        if self.agent.id == "athena":
            return "this agent only uses cloud models"
        if manager is not None and getattr(manager, "enabled", True):
            return "the model manager controls local models"
        if _pinned_elsewhere(provider, model, cloud=False):
            return "the local model is pinned"
        native = local_slot(router, provider, row["origin"])
        if native is None:
            return "that local server is not connected"
        route = "local" if self.primary.origin else "local-fallback"
        return Target(provider, model, wire_model(provider, model), route,
                      self._guarded(native), native, origin=row["origin"])

    def _cloud_target(self, row):
        router, provider, model = self.agent.llm_router, row["provider"], row["model"]
        if reason := self._cloud_refusal():
            return reason
        if _pinned_elsewhere(provider, model, cloud=True):
            return "a managed policy pins another model"
        offered = fixed_models(provider)
        if offered is not None and model not in offered:
            return "the provider does not offer that model here"
        try:
            native, route, owned = _cloud_adapter(router, provider, model)
        except nous_portal.PortalError as exc:              # H385: allowed, signed in, and set to this model
            return str(exc)
        if owned and native is not None:
            self._owned.append(native)
        if native is None:
            return "the provider is not set up"
        if _slot_host(native, provider) != row["host"]:
            return "the provider's address changed"
        if self.agent.id == "athena":
            from agents.core.http_client import host_is_local
            if host_is_local(row["host"].rsplit(":", 1)[0]):
                return "this agent only uses cloud models"
        return Target(provider, model, model, route, self._guarded(native), native, host=row["host"], owned=owned)

    def _primary_route(self):
        router, native = self.agent.llm_router, self.primary.native
        if self.primary.origin:
            return self.primary.route
        return ("claude" if native is getattr(router, "_claude_backend", None)
                else "cloud-fallback" if native is getattr(router, "_gemini_backend", None) else "cloud-compatible")

    def _guarded(self, native):
        if native is self.primary.native:
            return self.primary.backend
        primary = self.primary.backend
        return bind_guardrails(primary if type(primary) is GuardrailsEngine else None, native)

    def _candidate(self, row, messages):
        """A usable :class:`Target`, or the reason it is skipped. The primary stands in the
        queue as itself when it was passed over because it rests."""
        router = self.agent.llm_router
        if row is self.primary:
            target = (self._cloud_refusal() if row.cloud else "") or replace(row, route=self._primary_route())
        else:
            target = self._cloud_target(row) if is_cloud_row(row) else self._local_target(row)
            if not isinstance(target, str) and (target.provider, target.wire, target.origin) == (
                    self.primary.provider, self.primary.wire, self.primary.origin):
                return ""   # the model this generation was routed to; nothing to report
        if isinstance(target, str):
            return target
        if not router.is_model_approved(self.agent.id, target.model):
            return "the model is not approved for this agent"
        if target.provider in self.refused:
            return "the provider refused the key or account"
        if messages is not None:
            if not getattr(target.backend, "supports_tools", False):
                return "the model cannot use tools"
            from .provider_replay import has_tool_calls
            from .tool_dialects import gemini_needs_signature
            # A gateway keeps Gemini's signature in a field Nerva does not carry.
            if has_tool_calls(messages) and (
                    getattr(target.native, "supports_provider_replay", False)
                    or target.route == "cloud-compatible" and gemini_needs_signature(target.model)):
                return "the provider cannot continue another model's tool calls"
        if target.cloud:
            from . import cloud_spend
            if reason := cloud_spend.blocked(router):
                return reason.rstrip(".")
            try:
                router.check_data_handling(target.backend, target.model, target.route, actual_use=False)
                if target.route == "cloud-compatible" and not target.owned:
                    router._check_selected_cloud_route(target.native, target.model, target.route)
            except DataHandlingRefused as exc:
                return str(exc).rstrip(".")
            except RuntimeError:
                return "the provider is not available"
        return target

    def _prompt_for(self, target):
        """``(prompt, dispatch, dropped_history)`` for *target*, or the reason it is refused."""
        from ..chat_cloud_history import build_cloud_prompt, cloud_prompt, web_turn_active

        if target.cloud and self.local_work:
            return "a local model already worked on this turn"
        if target.cloud and self.merge and web_turn_active():
            return "a web chat joins answers on this computer only"
        if not target.cloud or not web_turn_active():
            return self.full_prompt, None, False
        try:
            prompt, dispatch, dropped = cloud_prompt(
                self.agent.llm_router, target.native, target.model, self.agent.id, current_session(),
                fallback=True)
        except DataHandlingRefused as exc:
            return str(exc).rstrip(".")
        return build_cloud_prompt(self.agent, prompt), dispatch, dropped

    def _with_prompt(self, messages, prompt):
        """The tool transcript with the turn's own prompt replaced, or None when it is not there."""
        if prompt == self.sent_prompt:
            return list(messages)
        at = next((index for index, row in enumerate(messages)
                   if row.get("role") == "user" and row.get("content") == self.sent_prompt), None)
        if at is None:
            return None
        return [*messages[:at], {**messages[at], "content": prompt}, *messages[at + 1:]]

    def _place(self, target, messages, fits):
        """``(prompt, transcript)`` as *target* would get them, or the reason it cannot."""
        prompt = self._prompt_for(target)
        if isinstance(prompt, str):
            return prompt
        rows = None
        if messages is not None and (rows := self._with_prompt(messages, prompt[0])) is None:
            return "the turn's context changed"
        if fits is not None and not fits(target, prompt[0] if rows is None else rows):
            return "the conversation does not fit this model"
        return prompt, rows

    def _next(self, messages, fits, *, rested=True):
        """``(target, prompt, transcript, reason per skipped row)`` for the next usable model, or
        None in place of the target. With *rested*, the models that rest come last."""
        skipped, passed = [], []
        while self.queue or (rested and self.resting):
            if not self.queue:
                self.queue, self.resting, passed, self._last_round = self.resting, [], [], True
            row = self.queue.pop(0)
            name = self.primary.rest_name if row is self.primary else _row_name(row)
            if not self._last_round and (rest := self.rests.of(*name)) is not None:
                self.resting.append(row)
                passed.append(f"{name[0]}/{name[2]}: {rest.words()}")
                continue
            try:
                target = self._candidate(row, messages)
            except managed_scope.ManagedUnreadable:
                target = "the managed settings cannot be read"
            placed = target if isinstance(target, str) else self._place(target, messages, fits)
            if isinstance(placed, str):
                if placed:
                    skipped.append(f"{name[0]}/{name[2]}: {placed}")
                continue
            return target, *placed, skipped + passed
        return None, None, None, skipped + passed

    def _move(self, target, prompt, rows, messages, skipped, reason):
        if rows is not None:
            messages[:] = rows
        self.failed.append(f"{self.target.name} ({reason})")
        self.skipped.extend(skipped)
        self._skipped_now = skipped
        self._reason = reason
        self.sent_prompt, self.cloud_dispatch, self.dropped_history = prompt
        if not self.merge:
            from .auxiliary_routes import prompt_read

            prompt_read(self.sent_prompt)   # H066: a local model gets what a cloud one was not sent
        self.target = target
        self.index += 1

    def begin(self, messages=None, fits=None):
        """Before the first request: when the primary rests, start at the first model that does
        not (H606). True when the generation starts there; the primary then waits its turn
        behind the list."""
        self.unasked = False
        rest = self.rests.of(*self.primary.rest_name)
        # H496: a guest's own key does not rest because the owner's account did.
        if rest is None or runs_on_own_key(self.primary.backend) or not self.current():
            return False
        target, prompt, rows, skipped = self._next(messages, fits, rested=False)
        if target is None:
            self.queue, self.resting = list(self.rows), []
            return False
        self.resting.insert(0, self.primary)
        self._started_at = rest.words()
        self._move(target, prompt, rows, messages, skipped, rest.words())
        return True

    def failed_call(self, reply, failures):
        """The failure the current model's call ended in, or None. It starts the model's rest."""
        if not is_backend_failure_reply(reply) or not failures:
            return None
        failure = failures[-1]
        # A signed cloud provider notes its failures under its adapter's name.
        if ((self.target.origin and failure.provider != self.target.provider)
                or failure.model != self.target.model):
            return None
        # H496: what a guest's own key ran into says nothing about the owner's.
        if failure_rests(failure) and self.current() and not runs_on_own_key(self.target.backend):
            note(*self.target.rest_name, failure)
            self.failed_now.add(self.target.rest_name)
        return failure

    def asking(self):
        """A request to the current model is about to be sent."""
        self.asked_at = time.monotonic()

    def writing(self):
        """The current model's words arrive, so a turn that runs out of time now did not wait for it."""
        self.asked_at = None

    def _note_silence(self):
        """The turn's time limit ended a call before the provider's own timeout did: the model
        did not answer in time, so it rests. Not when someone stopped the turn, and not when
        earlier rounds and tools had used up most of the time."""
        asked, self.asked_at = self.asked_at, None
        now = time.monotonic()
        if (asked is None or not (self.out_of_time or trajectory.limit_passed())
                or now - asked < (now - self.began) / 2 or runs_on_own_key(self.target.backend)):
            return
        note(*self.target.rest_name, ProviderFailure(self.target.provider, self.target.model, None, "unreachable"))

    def answered(self):
        """The current model answered: it rests no longer."""
        self.rests.answered(*self.target.rest_name, failed=self.target.rest_name in self.failed_now)

    def advance(self, reply, failures, usage_sink, messages=None, fits=None):
        """Move to the next usable row after a failed call. False when the turn ends here.

        *messages* is the tool transcript, updated for the new model. ``fits(target, request)``
        says whether the new model's context window holds the prompt text or the transcript.
        """
        failure = self.failed_call(reply, failures)
        if failure is None or not (self.queue or self.resting):
            return False
        move = moves_chain(failure)
        if (self.target.origin and move != "provider" and failure.kind != "model_not_found"
                and (len(failures) != 1 or not failure.retryable_local)):
            return False
        if not move or not self.current():
            return False
        reason = reason_of(failure)
        if move == "provider":
            self.refused.add(self.target.provider)
        target, prompt, rows, skipped = self._next(messages, fits)
        if target is not None:
            self._move(target, prompt, rows, messages, skipped, reason)
            if usage_sink is not None:
                # A later answer supplies a lower bound, never the missing first call's counts.
                with observer_scope(usage_sink) as report:
                    report(TokenUsage(counts_complete=False, prompt_counts_complete=False))
            return True
        if skipped and _owner_turn():
            record_turn_notice(
                f"model_fallback_skipped_{self.agent.id}",
                f"{self.agent.id}: {self.target.name} failed ({reason}) and no other model was tried. "
                f"Skipped {'; '.join(skipped)}.")
        return False

    def after_nothing(self, messages=None, fits=None):
        """Move to the next usable row after a reply with nothing in it (H392). False when there
        is none. The model did answer, so it does not rest, and its call has its own counts."""
        if not (self.queue or self.resting) or not self.current():
            return False
        target, prompt, rows, skipped = self._next(messages, fits)
        if target is None:
            return False
        self._move(target, prompt, rows, messages, skipped, "empty reply")
        return True

    # ── sending to the current row ───────────────────────────────────────────────

    def guard(self, *, sending=True):
        """Run before the hop, again at the physical request, and (not *sending*) before the
        model's tools run, where no request leaves and no chat disclosure is bound."""
        if not self.current():
            raise DataHandlingRefused("local fallback choice changed")
        router, target = self.agent.llm_router, self.target
        try:
            if _pinned_elsewhere(target.provider, target.model, cloud=target.cloud):
                raise DataHandlingRefused("a managed policy pins another model")
        except managed_scope.ManagedUnreadable:
            raise DataHandlingRefused("the managed settings cannot be read") from None
        if not target.cloud:
            router.check_data_handling(target.backend, target.model)
            return
        if reason := self._cloud_refusal():
            raise DataHandlingRefused(reason)
        if not router.is_model_approved(self.agent.id, target.model):
            raise DataHandlingRefused("the fallback model is not approved for this agent")
        router.check_data_handling(target.backend, target.model, target.route, actual_use=sending)

    def received(self, turn, answered):
        """One tool round came back. *answered*: the model wrote text or asked for tools, so
        the transcript now holds its work."""
        self.asked_at = None
        calls = self.calls[-1]
        usage = turn.usage or TokenUsage(counts_complete=False)
        if answered or usage.reported:   # a refused call says nothing about the rounds before it
            calls.add(usage)
        if answered and not usage.reported:
            calls.unreported += estimate_tokens(
                (turn.content or "") + "".join(call.raw_arguments or "" for call in turn.tool_calls))
        if answered:
            self.answered()
            calls.answered = True
            self.local_work |= not self.target.cloud

    def metered(self, sink):
        """*sink*, with a text reply's counts also kept for the model that wrote it."""
        def report(usage):
            self.calls[-1].add(usage)
            if sink is not None:
                sink(usage)
        return report

    def before_tools(self):
        """A fallback model's tool calls are about to run."""
        if self.index:
            self.guard(sending=False)

    @contextmanager
    def dispatch(self, status_window, *, check_tool_payload=None, text_prompt=None):
        from ..chat_cloud_history import cloud_dispatch

        target = self.target
        path = "/api/chat" if check_tool_payload is not None else "/api/generate"
        if target.provider == "lm-studio":
            path = "/v1/chat/completions"

        def verify(request):
            if target.cloud:
                payload = json.loads(request.content)
                sent = _wire_model(request)
                there = endpoint_host(request.url) == target.host and "models" not in payload
            else:
                payload = json.loads(request.content)
                sent, there = payload.get("model"), str(request.url) == target.origin + path
            if self.target is not target or not there or sent != target.wire or not self.current():
                raise DataHandlingRefused("local fallback choice changed")
            if check_tool_payload is not None:
                check_tool_payload(payload)
            recorder = trajectory.active_recorder()
            if recorder is not None:
                recorder.model = target.wire
                if text_prompt is not None:
                    trajectory.note_prompt(text_prompt)
            if self._called is not target:
                self._called = target
                self.calls.append(ModelCalls(target.wire, target.route, sent=self.request_tokens,
                                             endpoint=billed_by(target.backend)))
            _, models = _answered.get() or (None, None)
            if models is not None:
                models[self.agent.id] = FallbackAnswer(
                    target.provider, target.wire, target.route, ", ".join(self.failed), "; ".join(self.skipped),
                    self.calls)
            first = self.primary.name if _owner_turn() else "the first model"
            why = (f"{first} is {self._started_at}" if self.index == 1 and self._started_at
                   else f"the previous model failed ({self._reason})")
            text = (f"{self.agent.id} asked {target.wire} on {target.provider}: {why}." if self._started_at
                    else f"{self.agent.id} tried {target.wire} on {target.provider} after {why}.")
            if self._skipped_now and _owner_turn():
                text += f" Skipped {'; '.join(self._skipped_now)}."
            if self.dropped_history:
                text += " Earlier turns were approved for another model and were not sent."
            record_turn_notice(f"local_model_fallback_{self.agent.id}_{self.index}", text)

        with (nullcontext() if target.cloud else physical_local_scope(),
              cloud_dispatch(self.cloud_dispatch), self._fresh_binding(target),
              physical_request_scope(self.guard, request_check=verify),
              model_usage_scope(model=target.model, route=target.route, agent_id=self.agent.id,
                                context_window=status_window, primary=not self.merge)):
            self.guard()
            yield

    @staticmethod
    def _fresh_binding(target):
        """A Gemini hop never reuses the lease or context cache bound for the primary."""
        from .gemini import GeminiBackend
        from .gemini_context import GeminiRequestBinding

        if not isinstance(target.native, GeminiBackend):
            return nullcontext()
        return target.native.request_scope(GeminiRequestBinding(
            lease=target.native.acquire_lease(), session_id=current_session()))

    async def aclose(self):
        """End this generation: nothing more may be sent, and adapters built for it close."""
        self.active = False
        self._note_silence()
        owned, self._owned = self._owned, []
        for native in owned:
            try:
                await native.aclose()
            except Exception:  # noqa: BLE001 - closing an idle client must not lose the reply
                logger.debug("fallback adapter close failed", exc_info=True)


def model_order(agent, backend, model, *, prompt=None, full_prompt=None, dispatch=None,
                merge=False, local_work=False):
    """The owner's list for this generation, or None when it does not apply.

    With *merge* the generation joins the answers of other agents; *local_work* says that a
    local model wrote one of them.
    """
    from ..session_runtime import choice_for  # H076, H260: a chosen model is not swapped

    if (not getattr(agent, "id", None) or agent.id == "howard" or not getattr(agent, "llm_router", None)
            or physical_request_guard_active()):
        return None
    from .moa import committee_of

    if committee_of(backend) is not None:       # it has its own answer to a model that fails
        return None
    rows = local_fallbacks()
    if (not rows or current_selection() is not None or job_reasoning_active()
            or selected_reasoning(None) is not None
            or choice_for(agent.llm_router, agent.id) is not None):
        return None
    try:
        primary = _primary_target(agent, backend, model)
    except (managed_scope.ManagedUnreadable, DataHandlingRefused):
        return None
    if primary is None:
        return None
    return ModelOrder(agent, primary, rows, prompt=prompt, full_prompt=full_prompt, dispatch=dispatch,
                      merge=merge, local_work=local_work)


async def plain_text(agent, backend, model, stage_prompt, system, max_tokens, temperature,
                     primary, on_token, compaction, deadline, order, nothing=None, going_on=None):
    """One text answer. *nothing* (H392) is told of each reply: ``said(reply)`` whether it has
    words or is final, ``again(backend, model)`` whether the same model is asked once more.
    *going_on* (H236) makes one request and makes it again when the person redirected the answer;
    *primary* does that itself."""
    if order is None:
        while True:
            reply = await primary(on_token)
            if nothing is None or nothing.said(reply, backend, model) or not nothing.again(backend, model):
                return reply
    try:
        return await _text_in_order(agent, stage_prompt, system, max_tokens, temperature,
                                    primary, on_token, compaction, deadline, order, nothing, going_on)
    finally:
        await order.aclose()


async def _text_in_order(agent, stage_prompt, system, max_tokens, temperature,
                         primary, on_token, compaction, deadline, order, nothing=None, going_on=None):
    loop = asyncio.get_running_loop()
    emitted = False
    held = []

    async def emit(piece):
        nonlocal emitted
        # The adapters report a failed call immediately before emitting their fixed
        # error. Hold only that terminal error while another choice is possible.
        if failures and not emitted:
            held.append(piece)
            return None
        emitted, order.asked_at = True, None
        result = on_token(piece)
        if inspect.isawaitable(result):
            await result

    def request_to(target, text):
        """What *target* would be sent and the window it must fit, or None for a bad window."""
        window = resolve_effective_window(target.native, target.model)
        if not window.valid:
            return None
        tokens = window.working(target.model)
        return window, {
            "prompt": stage_prompt(text),
            "system": agent.model_system_prompt(target.backend, target.model, system, allow_tools=not order.merge),
            "model": target.model, "window_tokens": tokens,
            # Automatic stays automatic here: a text request leaves the limit to the provider.
            "max_tokens": reply_limit(max_tokens, tokens) if max_tokens > 0 else max_tokens}

    def fits(target, text):
        request = request_to(target, text)
        if request is None:
            return False
        charged, ceiling, _ = request_room(**request[1])
        return charged <= ceiling

    async def alternate():
        target = order.target
        request = request_to(target, order.sent_prompt)
        if request is None:
            raise DataHandlingRefused("invalid local fallback window")
        window, sized = request
        prompt, instructions = sized["prompt"], sized["system"]
        (compaction or TurnCompaction("", False, 0)).guard_request(**sized, window=window)
        order.request_tokens = request_room(**sized)[0]

        with order.dispatch(window.authoritative_tokens(), text_prompt=prompt):
            trajectory.note_system(instructions)
            if on_token and hasattr(target.backend, "generate_stream"):
                return await target.backend.generate_stream(
                    model=target.model, prompt=prompt, system=instructions,
                    max_tokens=sized["max_tokens"], temperature=temperature, on_token=emit)
            return await target.backend.generate(model=target.model, prompt=prompt, system=instructions,
                                                 max_tokens=sized["max_tokens"], temperature=temperature)

    order.begin(fits=fits)
    while True:
        held.clear()
        order.asking()
        with provider_failure_scope() as failures:
            if order.index:
                timer = asyncio.timeout_at(deadline)
                try:
                    async with timer:
                        reply = await (alternate() if going_on is None else going_on(alternate))
                except TimeoutError as exc:
                    if not timer.expired():
                        raise
                    reply = _late_reply(order.target, exc)
                    if on_token:
                        await emit(reply)
            else:
                reply = await primary(emit if on_token else None)
        order.asked_at = None
        blank = nothing is not None and not nothing.said(reply, order.backend, order.model)
        if emitted and not blank:
            break
        if deadline is not None and loop.time() >= deadline:
            order.failed_call(reply, failures)
            break
        if blank:
            # H392: each row is asked once; only when none is left is the last model asked again.
            if order.after_nothing(fits=fits) or (
                    nothing.again(order.backend, order.model)
                    and (not order.index or fits(order.target, order.sent_prompt))):
                continue
            break
        if not order.advance(reply, failures, current_observer(), fits=fits):
            break

    if not is_backend_failure_reply(reply):
        order.answered()
    forward_failures(failures)
    for piece in held:
        result = on_token(piece)
        if inspect.isawaitable(result):
            await result
    return reply


def _late_reply(target, exc):
    """The fixed failure text for an alternative the turn's deadline ended."""
    if target.cloud:
        note_provider_failure(target.provider, target.model, exc, kind="unreachable")
        return {"gemini": GEMINI_DEGRADED_REPLY,
                "anthropic": "[Claude API error: request failed]"}.get(target.provider, "[OpenRouter error]")
    name = "Ollama" if target.provider == "ollama" else "LM Studio"
    return local_backend_degraded_reply(name, name, exc, model=target.model)
