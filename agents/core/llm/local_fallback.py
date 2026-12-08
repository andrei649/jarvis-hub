"""Ordered retries for plain text on the already selected local server."""

import asyncio
import inspect
import json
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
from .usage_context import current_observer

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


async def plain_text(agent, backend, model, prompt, system, max_tokens, temperature,
                     primary, on_token, compaction, deadline):
    native = backend._backend if type(backend) is GuardrailsEngine else backend
    provider = {LMStudioBackend: "lm-studio", OllamaBackend: "ollama"}.get(type(native))
    if (not provider or not getattr(agent, "id", None) or agent.id in ("howard", "athena")
            or physical_request_guard_active() or not getattr(agent, "llm_router", None)):
        return await primary(on_token)
    origin = public_local_origin(native.base_url)
    order = _choices(agent, native, provider, origin, model) if origin else []
    if (not order or current_selection() is not None or job_reasoning_active()
            or selected_reasoning(None) is not None):
        return await primary(on_token)

    loop = asyncio.get_running_loop()
    client = native.client
    emitted = False
    held = []
    reason = ""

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

    def verify(request):
        path = "/api/generate" if provider == "ollama" else "/v1/chat/completions"
        if (native.client is not client or str(request.url) != origin + path
                or json.loads(request.content).get("model") != wire_model(provider, target)
                or _choices(agent, native, provider, origin, model) != order):
            raise DataHandlingRefused("local fallback choice changed")
        actual = wire_model(provider, target)
        recorder = trajectory.active_recorder()
        if recorder is not None:
            recorder.model = actual
        models = _answered.get()
        if models is not None:
            models[agent.id] = actual
        record_turn_notice(f"local_model_fallback_{agent.id}_{index}",
                           f"{agent.id} tried {actual} on {provider} after the previous model failed ({reason}).")

    async def alternate():
        from ..context_compressor import window_for

        window = resolve_effective_window(native, target)
        if not window.valid:
            raise DataHandlingRefused("invalid local fallback window")
        instructions = agent.model_system_prompt(backend, target, system)
        budget = compaction or TurnCompaction("", False, 0)
        budget.guard_request(prompt=prompt, system=instructions, model=target,
                             window_tokens=window.tokens or window_for(target), max_tokens=max_tokens)

        def guard():
            agent.llm_router.check_data_handling(backend, target)

        with (physical_local_scope(), physical_request_scope(guard, request_check=verify),
              model_usage_scope(model=target, route="local", agent_id=agent.id,
                                context_window=window.authoritative_tokens())):
            guard()
            trajectory.note_system(instructions)
            if on_token:
                return await backend.generate_stream(model=target, prompt=prompt, system=instructions,
                                                     max_tokens=max_tokens, temperature=temperature, on_token=emit)
            return await backend.generate(model=target, prompt=prompt, system=instructions,
                                          max_tokens=max_tokens, temperature=temperature)

    for index, target in enumerate([model, *order]):
        held.clear()
        with provider_failure_scope() as failures:
            if index:
                timer = asyncio.timeout_at(deadline)
                try:
                    async with timer:
                        reply = await alternate()
                except TimeoutError as exc:
                    if not timer.expired():
                        raise
                    name = "Ollama" if provider == "ollama" else "LM Studio"
                    reply = local_backend_degraded_reply(name, name, exc, model=target)
                    if on_token:
                        await emit(reply)
            else:
                reply = await primary(emit if on_token else None)
        if emitted or index == len(order) or not is_backend_failure_reply(reply) or len(failures) != 1:
            break
        failure = failures[0]
        if (failure.provider != provider or failure.model != target
                or not failure.retryable_local
                or (deadline is not None and loop.time() >= deadline)
                or _choices(agent, native, provider, origin, model) != order):
            break
        reason = f"HTTP {failure.status}" if failure.status else "connection failed"
        # A later answer can supply a lower bound, never the missing first call's counts.
        observer = current_observer()
        if observer is not None:
            observer(TokenUsage(counts_complete=False, prompt_counts_complete=False))

    for failure in failures:
        note_provider_failure(failure.provider, failure.model, kind=failure.kind, status=failure.status)
    for piece in held:
        result = on_token(piece)
        if inspect.isawaitable(result):
            await result
    return reply
