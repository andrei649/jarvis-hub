"""Closed-lifetime model selection for one scheduled model phase."""
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


def pinnable_providers():
    """The declared providers a job or a sub-agent may name: every one that answers chats, but
    not a sign-in (the ChatGPT plan answers the owner's own web messages only)."""
    from .providers import list_profiles

    return tuple(profile.id for profile in list_profiles()
                 if profile.auth_type != 'oauth' and (profile.answers_chats or 'local' in profile.capabilities))


class SelectionError(RuntimeError):
    """An explicit job selection cannot be honored safely."""


@dataclass
class _Lifetime:
    open: bool = True
    resolved: tuple | None = None
    # How the pinned window is known, a key of effective_window.SOURCES; "" is the provider's own.
    window_origin: str = ''


@dataclass(frozen=True)
class Selection:
    model: str | None
    provider: str | None
    lifetime: _Lifetime

    def check(self):
        if not self.lifetime.open:
            raise SelectionError('job model scope is closed')


_selection: ContextVar[Selection | None] = ContextVar('job_model_selection', default=None)


def validate_pins(options):
    if 'model' in options:
        model = options['model']
        if not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,255}', model):
            raise ValueError('model must be a bounded model identifier')
    if 'provider' in options:
        provider = options['provider']
        if not isinstance(provider, str):
            raise ValueError('provider must name a configured model adapter')
        if provider not in pinnable_providers():
            from .provider_selection import read_selection
            selected = read_selection()
            if selected is None or selected.binding.provider_id != provider:
                raise ValueError('provider must name a configured model adapter')
    if options.get('no_agent') and ('model' in options or 'provider' in options):
        raise ValueError('model/provider pins require an agent')


def model_problem(router, agent_id, options) -> str | None:
    """Check the loaded adapters without selecting a route, probing a server or reading keys."""
    model, provider = options.get('model'), options.get('provider')
    if (model or provider) and not callable(getattr(router, 'select_backend', None)):
        return 'Configure a model router before running this job.'
    if isinstance(model, str) and model.startswith('moa:') and provider:
        return 'Remove the provider pin from the MoA job.'

    from .hybrid_router import (
        CLOUD_ONLY_AGENTS,
        LOCAL_ONLY_AGENTS,
        HybridRouter,
        LocalBackendUnavailableError,
    )
    from .local_turn import strict_local

    if not isinstance(router, HybridRouter) or not hasattr(router, '_backend_name'):
        return None
    local_providers = {'lm-studio', 'ollama'}
    strict = strict_local()
    local = getattr(router, '_local_available', False) or getattr(router, '_ollama_available', False)
    cloud = any(getattr(router, name, None) is not None
                for name in ('_gemini_backend', '_claude_backend', '_compatible_backend'))
    if agent_id in CLOUD_ONLY_AGENTS and (strict or not cloud):
        return 'Check cloud availability and policy for this cloud-only agent.'
    if not local and (strict or agent_id in LOCAL_ONLY_AGENTS):
        return 'Start a local model for this agent.'
    if not local and not cloud:
        return 'Configure an available model before running this job.'
    if provider in local_providers and agent_id in CLOUD_ONLY_AGENTS:
        return 'Choose a cloud provider for this cloud-only agent.'
    if provider and provider not in local_providers and (agent_id in LOCAL_ONLY_AGENTS or strict):
        return 'Choose a local provider for this local-only agent.'
    if options.get('reasoning_effort') and (
            provider in local_providers or agent_id in LOCAL_ONLY_AGENTS or strict or not cloud):
        return 'Remove the reasoning effort. This job runs on a local model, which refuses one.'

    runtime = getattr(router, '_selected_provider_runtime', None)
    if (provider and provider not in local_providers and getattr(router, '_selected_provider_required', False)
            and not getattr(runtime, 'active', False)):
        return 'Restore the selected provider before running this job.'
    if provider and runtime is not None and getattr(runtime, 'active', False):
        binding = getattr(runtime, 'binding', None)
        if provider not in local_providers and provider != getattr(binding, 'provider_id', None):
            return 'Match the job provider to the selected provider.'
        if provider == getattr(binding, 'provider_id', None) and model and model != getattr(binding, 'model', None):
            return 'Match the job model to the selected provider model.'

    if provider == 'lm-studio':
        if (not getattr(router, '_local_available', False)
                or getattr(router, '_backend_name', None) != 'lm-studio'
                or getattr(router, '_backend', None) is None):
            return 'Start the configured LM Studio provider for this job.'
        backend = router._backend
        baseline_model = getattr(router, '_local_model', None)
    elif provider == 'ollama':
        if (getattr(router, '_local_available', False)
                and getattr(router, '_backend_name', None) == 'ollama'
                and getattr(router, '_backend', None) is not None):
            if getattr(router, '_ollama_available', False):
                # Either adapter can supply the window, depending on the final route.
                return None
            backend = router._backend
            baseline_model = getattr(router, '_local_model', None)
        elif (getattr(router, '_ollama_available', False)
                and getattr(router, '_ollama_backend', None) is not None):
            backend = router._ollama_backend
            try:
                baseline_model = router.ollama_default_model()
            except LocalBackendUnavailableError:
                return 'Install a model in Ollama for this job.'
        else:
            return 'Start the configured Ollama provider for this job.'
    elif provider == 'gemini' and getattr(router, '_gemini_backend', None) is None:
        return 'Configure the Gemini provider for this job.'
    elif provider == 'anthropic' and getattr(router, '_claude_backend', None) is None:
        return 'Configure the Anthropic provider for this job.'
    elif (provider and provider == getattr(router, '_compatible_provider_id', None)
          and getattr(router, '_compatible_backend', None) is None and getattr(router, '_routing_refusal', '')):
        return 'Correct the OpenRouter routing settings (llm.openrouter_…) before running this job.'
    elif (provider and provider not in local_providers | {'gemini', 'anthropic'}
          and (getattr(router, '_compatible_backend', None) is None
               or getattr(router, '_compatible_provider_id', None) != provider)):
        return 'Configure the requested compatible provider for this job.'

    if provider in local_providers and model and model not in (baseline_model, getattr(router, '_deep_model', None)):
        from .base import OllamaBackend

        if isinstance(backend, OllamaBackend):
            window = backend.context_window(model)
            if window is None or window == 0:
                return 'Load local model context metadata for this job.'
            if window < 2048:
                return 'Choose a local model with a larger context window.'
        elif not callable(getattr(backend, 'context_window', None)):
            return 'Load local model context metadata for this job.'
    return None


def current_selection():
    selection = _selection.get()
    if selection is not None:
        selection.check()
    return selection


def pinned():
    """Whether this context runs under a job's pin, closed or not; never raises."""
    return _selection.get() is not None


@contextmanager
def selection_scope(options):
    validate_pins(options)
    if not ('model' in options or 'provider' in options):
        yield
        return
    selection = Selection(options.get('model'), options.get('provider'), _Lifetime())
    token = _selection.set(selection)
    try:
        yield selection
    finally:
        selection.lifetime.open = False
        _selection.reset(token)


def _without_images(messages, counted):
    """*messages* with each row's ``images`` removed; their number goes into *counted*."""
    if not isinstance(messages, list):
        return messages
    rows = []
    for row in messages:
        if isinstance(row, dict) and isinstance(row.get('images'), list):
            counted.append(len(row['images']))
            row = {key: value for key, value in row.items() if key != 'images'}
        rows.append(row)
    return rows


def _prompt_estimate(args, kwargs):
    """Token estimate of one scoped request, attached images at their flat cost (H297).

    An image's base64 is not text the model reads: tokenizing it charged one ordinary
    screenshot ~143K tokens and refused the job, while the tool loop budgets the same
    image at :data:`~.tokenizer.IMAGE_TOKEN_COST`. Both accountings now agree.
    """
    from .tokenizer import IMAGE_TOKEN_COST, estimate_tokens
    counted: list[int] = []
    kwargs = dict(kwargs)
    if 'messages' in kwargs:
        kwargs['messages'] = _without_images(kwargs['messages'], counted)
    args = list(args)
    if len(args) > 1:   # (model, messages, ...) — a prompt string passes through as is
        args[1] = _without_images(args[1], counted)
    return estimate_tokens(json.dumps([args, kwargs], default=str)) + IMAGE_TOKEN_COST * sum(counted)


class _ScopedBackend:
    def __init__(self, backend, model, selection):
        self._backend = backend
        self._model = model
        self._selection = selection

    def __getattr__(self, name):
        value = getattr(self._backend, name)
        if name not in {'generate', 'generate_stream', 'generate_turn', 'generate_tool_turn'}:
            return value

        async def call(*args, **kwargs):
            self._selection.check()
            requested = kwargs.get('model', args[0] if args else None)
            if requested != self._model:
                raise SelectionError('job model changed during execution')
            resolved = self._selection.lifetime.resolved
            if resolved is not None:
                window = resolved[2]
                reserve = kwargs.get('max_tokens', window // 4)
                if type(reserve) is not int or reserve <= 0 or reserve > window // 4:
                    raise SelectionError('job completion budget exceeds resolved window')
                if _prompt_estimate(args, kwargs) + reserve > window:
                    raise SelectionError('job prompt exceeds resolved context window')
            result = await value(*args, **kwargs)
            self._selection.check()
            return result
        return call


def scoped_backend(backend, model):
    selection = current_selection()
    return _ScopedBackend(backend, model, selection) if selection is not None else backend


def apply_selection(router, agent_id, backend, model, route):
    """Constrain existing routing; selecting a provider never expands cloud policy.

    Local adapters can be selected explicitly. Cloud adapters must be the provider
    chosen by the existing policy for this request (including spend/fallback gates).
    """
    selection = current_selection()
    if selection is None:
        return backend, model, route
    if selection.model and selection.model.startswith('moa:'):
        if selection.provider is not None:
            raise SelectionError('moa preset pins define their own member providers; omit provider')
        from .moa import MoAConfigError
        try:
            backend, model, route = router.resolve_moa_preset(agent_id, selection.model)
        except MoAConfigError as exc:
            raise SelectionError(str(exc)) from exc
        probe = getattr(backend, 'context_window', None)
        window = probe(model) if callable(probe) else 32768
        if type(window) is not int or window < 2048:
            raise SelectionError('pinned context window is too small for the job runtime')
        resolved = selection.lifetime.resolved
        if resolved is not None and (resolved[0] is not backend or resolved[1:] != (model, window)):
            raise SelectionError('job provider/model/window changed during execution')
        guessed = not callable(probe) or getattr(backend, 'window_is_a_default', False) is True
        selection.lifetime.window_origin = 'default' if guessed else ''
        selection.lifetime.resolved = (backend, model, window)
        return scoped_backend(backend, model), model, route
    if route.startswith(('local', 'ollama')):
        provider = 'ollama' if backend is getattr(router, '_ollama_backend', None) else router._backend_name
    elif route == 'claude':
        provider = 'anthropic'
    elif backend is getattr(router, '_compatible_backend', None):
        provider = getattr(getattr(backend, 'profile', None), 'id', None)
    else:
        provider = 'gemini'
    baseline_backend, baseline_model = backend, model
    wanted = selection.provider
    if wanted and wanted != provider:
        if wanted == 'lm-studio' and router._local_available and router._backend_name == wanted:
            backend, model, route = router._backend, router._local_model, 'local'
        elif wanted == 'ollama' and router._ollama_available:
            backend, model, route = router._ollama_backend, router.ollama_default_model(), 'local-ollama'
        else:
            raise SelectionError('requested provider is unavailable or not selected by agent policy')
    if selection.model:
        model = selection.model
        selected = getattr(backend, '_selected_provider_runtime', None)
        if selected is not None and model != selected.binding.model:
            raise SelectionError('pinned signed model differs from owner selection')
        # Gemini swaps any model with a "/" for its own default. A pin must not be
        # swapped silently: "google/x" is Gemini's "x", any other vendor is refused.
        if '/' in model and type(backend).__name__ == 'GeminiBackend':
            vendor, _, name = model.partition('/')
            if vendor != 'google' or not name or '/' in name:
                raise SelectionError('pinned model is not one Gemini serves')
            model = name
    from ..context_compressor import MODEL_WINDOWS, window_for
    from .effective_window import given_by, listed_window, table_source
    probe = getattr(backend, 'context_window', None)
    window = probe(model) if callable(probe) else None
    origin = given_by(backend)
    if type(window) is not int or window <= 0:
        name = model.lower().rsplit('/', 1)[-1]
        if route.startswith(('local', 'ollama')) and (backend is not baseline_backend or model != baseline_model):
            raise SelectionError('changed local model requires a known loaded context window')
        listed = listed_window(backend, model)
        if listed is None and not any(name.startswith(family) for family in MODEL_WINDOWS) and model != baseline_model:
            raise SelectionError('pinned model context window is unknown')
        window = listed or window_for(model)
        origin = 'list' if listed else table_source(model)
    if window < 2048:
        raise SelectionError('pinned context window is too small for the job runtime')
    resolved = selection.lifetime.resolved
    if resolved is not None and (resolved[0] is not backend or resolved[1:] != (model, window)):
        raise SelectionError('job provider/model/window changed during execution')
    selection.lifetime.window_origin = origin
    selection.lifetime.resolved = (backend, model, window)
    return scoped_backend(backend, model), model, route


def reply_share(window):
    """How much of a job's window its answer may take: a quarter, and no more than the model list
    says this model can write (H369), which a vendor would refuse."""
    from . import model_catalog
    from .effective_window import listed_provider
    share = window // 4
    backend, model, _window = current_selection().lifetime.resolved
    row = model_catalog.row(listed_provider(backend), model)
    return min(share, row.output) if row is not None and row.output else share


def selected_window_origin():
    """How the window of :func:`selected_window` is known (H673)."""
    selection = current_selection()
    return selection.lifetime.window_origin if selection is not None else ''


def selected_window(model=None):
    """Resolved request window, or None for ordinary unpinned work."""
    selection = current_selection()
    if selection is None:
        return None
    resolved = selection.lifetime.resolved
    if resolved is None or (model is not None and model != resolved[1]):
        raise SelectionError('job model capability resolution is missing or mismatched')
    return resolved[2]
