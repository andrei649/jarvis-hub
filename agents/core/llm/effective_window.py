"""Synchronous, request-local capacity metadata; never probes or unwraps backends."""
import inspect
import logging
from dataclasses import dataclass

logger = logging.getLogger('jarvis.llm.effective_window')


@dataclass(frozen=True)
class EffectiveWindow:
    tokens: int | None = None
    valid: bool = True
    # Set only by the raw backend metadata read. Job/configured ceilings and
    # estimated family budgets may govern dispatch but are not H686 evidence.
    backend_tokens: int | None = None
    # What the hub's model list says of this exact model at this provider (H369). Read only where
    # nobody reported a window: it plans a request, and is neither a pin nor proof of a loaded size.
    listed: int | None = None

    def working(self, model: str) -> int:
        """The window to plan a request of *model* with: the reported one, the listed one, else the
        shipped table of model families, which is small for a name it does not know."""
        from ..context_compressor import window_for

        return self.tokens or self.listed or window_for(model)

    def authoritative_tokens(self) -> int | None:
        """One immutable, actual backend window suitable for status projection."""
        value = self.backend_tokens
        if (self.valid and type(value) is int and 0 < value <= 1_000_000_000_000
                and type(self.tokens) is int and self.tokens == value):
            return value
        return None


def listed_provider(backend) -> str:
    """The id under which the hub's model list knows the provider of *backend*, or ""."""
    from .catalog_identity import CATALOG_KEYS

    for _ in range(8):                      # past the guardrail and routing wrappers
        inner = getattr(backend, '_backend', None)
        if inner is None or inner is backend:
            break
        backend = inner
    name = getattr(getattr(backend, 'profile', None), 'id', None)
    return name if type(name) is str and name in CATALOG_KEYS else ''


def listed_window(backend, model: str) -> int | None:
    """The model list's window for *model* at the provider of *backend*: no network, never a raise."""
    from .model_catalog import window
    try:
        return window(listed_provider(backend), model)
    except Exception:
        logger.warning('the model list could not be read for a window', exc_info=True)
        return None


def resolve_effective_window(backend, model: str) -> EffectiveWindow:
    from .job_selection import selected_window
    pinned = selected_window(model)
    if pinned is not None:
        return EffectiveWindow(pinned)
    try:
        reader = getattr(backend, 'context_window', None)
        if reader is None:
            return EffectiveWindow(listed=listed_window(backend, model))
        if not callable(reader):
            return EffectiveWindow(valid=False)
        value = reader(model)
        if inspect.isawaitable(value):
            if inspect.iscoroutine(value):
                value.close()
            return EffectiveWindow(valid=False)
        if value is None:
            return EffectiveWindow(listed=listed_window(backend, model))
        if type(value) is not int or value <= 0:
            return EffectiveWindow(valid=False)
        return EffectiveWindow(value, backend_tokens=value)
    except Exception:
        return EffectiveWindow(valid=False)


def authoritative_context_window(backend, model: str, *, resolved: int | None = None) -> int | None:
    """Physical backend window only; a configured/model-family fallback is insufficient."""
    try:
        reader = getattr(backend, 'context_window', None)
        if not callable(reader):
            return None
        value = reader(model)
        if inspect.isawaitable(value):
            if inspect.iscoroutine(value):
                value.close()
            return None
        if type(value) is not int or not 0 < value <= 1_000_000_000_000:
            return None
        if resolved is not None and (type(resolved) is not int or resolved != value):
            return None
        return value
    except Exception:
        return None
