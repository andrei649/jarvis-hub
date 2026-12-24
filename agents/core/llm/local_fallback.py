"""Ordered retries for text and tool rounds on the already selected local server."""

import asyncio
import inspect
import json
from asyncio import current_task
from contextlib import contextmanager
from contextvars import ContextVar

from .. import managed_scope, trajectory
from ..security.guardrails import GuardrailsEngine
from ..turn_compaction import TurnCompaction
from ..turn_notices import record_turn_notice
from ..turn_usage import model_usage_scope
from .base import (
    LMStudioBackend,
    OllamaBackend,
    is_backend_failure_reply,
    local_backend_degraded_reply,
)
from .data_handling import (
    DataHandlingRefused,
    physical_request_guard_active,
    physical_request_scope,
)
from .effective_window import resolve_effective_window
from .fallback_settings import local_fallbacks, wire_model
from .job_selection import current_selection
from .model_roles import public_local_origin
from .physical_local import physical_local_scope
from .provider_errors import note_provider_failure, provider_failure_scope
from .request_context import job_reasoning_active, selected_reasoning
from .tool_protocol import TokenUsage
from .usage_context import current_observer, observer_scope

_answered = ContextVar("local_fallback_models", default=None)


@contextmanager
def fallback_models():
    """Return actual selectors to the enclosing per-agent meter, including child tasks."""
    parent = _answered.get()
    models = {}
    token = _answered.set(models)
    try:
        yield models
        if parent is not None:
            parent.update(models)
    finally:
        _answered.reset(token)


def _choices(agent, native, provider, origin, primary):
    router = agent.llm_router
    manager = getattr(router, "model_manager", None)
    if (getattr(router, "_backend", None) is not native
            or getattr(router, "_local_model", None) != primary
            or (manager is not None and getattr(manager, "enabled", True))
            or public_local_origin(native.base_url) != origin):
        return []
    order = local_fallbacks()
    if not order:
        return []
    try:
        if managed_scope.setting_pin("llm", "default_model") is not None:
            return []
        active = wire_model(provider, primary)
        return [row["model"] for row in order
                if row["provider"] == provider and row["origin"] == origin
                and wire_model(provider, row["model"]) != active
                and router.is_model_approved(agent.id, row["model"])]
    except (managed_scope.ManagedUnreadable, DataHandlingRefused):
        return []


class LocalOrder:
    """One generation's original route and remaining alternatives, never shared by agents."""

    def __init__(self, agent, backend, native, provider, origin, primary, choices):
        self.agent = agent
        self.backend = backend
        self.native = native
        self.client = native.client
        self.provider = provider
        self.origin = origin
        self.primary = primary
        self.choices = choices
        self.index = 0
        self.reason = ""
        self.active = True

    @property
    def model(self):
        return self.choices[self.index - 1] if self.index else self.primary

    def current(self):
        return (self.active and not current_task().cancelling()
                and self.native.client is self.client
                and _choices(self.agent, self.native, self.provider, self.origin, self.primary) == self.choices)

    def advance(self, reply, failures, usage_sink):
        if (self.index == len(self.choices) or not is_backend_failure_reply(reply)
                or len(failures) != 1):
            return False
        failure = failures[0]
        if (failure.provider != self.provider or failure.model != self.model
                or not failure.retryable_local or not self.current()):
            return False
        self.reason = f"HTTP {failure.status}" if failure.status else "connection failed"
        self.index += 1
        # A later answer supplies a lower bound, never the missing first call's counts.
        if usage_sink is not None:
            with observer_scope(usage_sink) as report:
                report(TokenUsage(counts_complete=False, prompt_counts_complete=False))
        return True

    def guard(self):
        if not self.current():
            raise DataHandlingRefused("local fallback choice changed")
        self.agent.llm_router.check_data_handling(self.backend, self.model)

    @contextmanager
    def dispatch(self, status_window, *, check_tool_payload=None, text_prompt=None):
        target = self.model
        actual = wire_model(self.provider, target)
        path = "/api/chat" if check_tool_payload is not None else "/api/generate"
        if self.provider == "lm-studio":
            path = "/v1/chat/completions"

        def verify(request):
            payload = json.loads(request.content)
            if (self.model != target or str(request.url) != self.origin + path
                    or payload.get("model") != actual or not self.current()):
                raise DataHandlingRefused("local fallback choice changed")
            if check_tool_payload is not None:
                check_tool_payload(payload)
            recorder = trajectory.active_recorder()
            if recorder is not None:
                recorder.model = actual
                if text_prompt is not None:
                    trajectory.note_prompt(text_prompt)
            models = _answered.get()
            if models is not None:
                models[self.agent.id] = actual
            record_turn_notice(
                f"local_model_fallback_{self.agent.id}_{self.index}",
                f"{self.agent.id} tried {actual} on {self.provider} after the previous model failed ({self.reason}).",
            )

        with (physical_local_scope(), physical_request_scope(self.guard, request_check=verify),
              model_usage_scope(model=target, route="local", agent_id=self.agent.id,
                                context_window=status_window)):
            self.guard()
            yield


def forward_failures(failures):
    for failure in failures:
        note_provider_failure(failure.provider, failure.model, kind=failure.kind, status=failure.status)


def local_order(agent, backend, model):
    from ..session_runtime import chosen_model  # H076: a chosen model is not swapped

    native = backend._backend if type(backend) is GuardrailsEngine else backend
    provider = {LMStudioBackend: "lm-studio", OllamaBackend: "ollama"}.get(type(native))
    if (not provider or not getattr(agent, "id", None) or agent.id in ("howard", "athena")
            or physical_request_guard_active() or not getattr(agent, "llm_router", None)):
        return None
    origin = public_local_origin(native.base_url)
    order = _choices(agent, native, provider, origin, model) if origin else []
    if (not order or current_selection() is not None or job_reasoning_active()
            or selected_reasoning(None) is not None or chosen_model()):
        return None

    return LocalOrder(agent, backend, native, provider, origin, model, order)


async def plain_text(agent, backend, model, stage_prompt, system, max_tokens, temperature,
                     primary, on_token, compaction, deadline):
    order = local_order(agent, backend, model)
    if order is None:
        return await primary(on_token)
    loop = asyncio.get_running_loop()
    emitted = False
    held = []

    async def emit(piece):
        nonlocal emitted
        # Both native adapters report a failed call immediately before emitting its
        # fixed error. Hold only that terminal error while another choice is possible.
        if failures and not emitted:
            held.append(piece)
            return None
        emitted = True
        result = on_token(piece)
        if inspect.isawaitable(result):
            await result

    async def alternate():
        from ..context_compressor import window_for

        window = resolve_effective_window(order.native, target)
        if not window.valid:
            raise DataHandlingRefused("invalid local fallback window")
        instructions = agent.model_system_prompt(backend, target, system)
        budget = compaction or TurnCompaction("", False, 0)
        prompt = stage_prompt()
        budget.guard_request(prompt=prompt, system=instructions, model=target,
                             window_tokens=window.tokens or window_for(target), max_tokens=max_tokens)

        with order.dispatch(window.authoritative_tokens(), text_prompt=prompt):
            trajectory.note_system(instructions)
            if on_token:
                return await backend.generate_stream(model=target, prompt=prompt, system=instructions,
                                                     max_tokens=max_tokens, temperature=temperature, on_token=emit)
            return await backend.generate(model=target, prompt=prompt, system=instructions,
                                          max_tokens=max_tokens, temperature=temperature)

    while True:
        target = order.model
        held.clear()
        with provider_failure_scope() as failures:
            if order.index:
                timer = asyncio.timeout_at(deadline)
                try:
                    async with timer:
                        reply = await alternate()
                except TimeoutError as exc:
                    if not timer.expired():
                        raise
                    name = "Ollama" if order.provider == "ollama" else "LM Studio"
                    reply = local_backend_degraded_reply(name, name, exc, model=target)
                    if on_token:
                        await emit(reply)
            else:
                reply = await primary(emit if on_token else None)
        if (emitted or (deadline is not None and loop.time() >= deadline)
                or not order.advance(reply, failures, current_observer())):
            break

    forward_failures(failures)
    for piece in held:
        result = on_token(piece)
        if inspect.isawaitable(result):
            await result
    return reply
