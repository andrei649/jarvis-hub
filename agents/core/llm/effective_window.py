"""How much a model reads at once, and where that figure comes from.

:func:`resolve_effective_window` is synchronous and asks nobody: it reads what the backend and the
last answer of the model server say. :func:`read_window` may ask the owner's own model server.

A figure nobody reported is an estimate, and :class:`Capacity` says so on every surface (H673). An
estimate that is too large is found out when the provider refuses a request as too long; that model
is then planned smaller for a while (:func:`note_refused_size`), so the next message is compacted
instead of refused again. Such a finding, and a loaded size smaller than the estimate, only makes
compaction come sooner. It never makes Nerva refuse a request by itself.
"""
import inspect
import logging
import re
import threading
import time
from dataclasses import dataclass, replace

logger = logging.getLogger('jarvis.llm.effective_window')

#: Where a capacity comes from, in the words the owner reads. The ones in ESTIMATES are not a number
#: the provider gave for this model as it runs now.
SOURCES = {
    'provider': 'given by the provider',
    'settings': 'set in Settings as the Ollama context size',
    'refusal': 'named by the provider when it refused a longer request',
    'list': 'the provider did not report a limit; this is the one in the model list',
    'family': 'the provider did not report a limit; this is the usual one of the model family',
    'default': 'the provider did not report a limit; this is a small default for a model Nerva does not know',
    'learned': 'lowered after the provider refused a longer request',
}
ESTIMATES = frozenset({'list', 'family', 'default', 'learned'})


@dataclass(frozen=True)
class Capacity:
    """How many tokens a model reads at once, as far as is known, and how that is known."""
    tokens: int
    source: str

    @property
    def estimated(self) -> bool:
        return self.source in ESTIMATES

    @property
    def words(self) -> str:
        return ('estimated: ' if self.estimated else '') + SOURCES[self.source]

    def as_dict(self) -> dict:
        return {'tokens': self.tokens, 'source': self.source, 'estimated': self.estimated, 'words': self.words}


def table_source(model: str) -> str:
    from ..context_compressor import MODEL_WINDOWS

    name = str(model or '').strip().lower().rsplit('/', 1)[-1]
    return 'family' if any(name.startswith(family) for family in MODEL_WINDOWS) else 'default'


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
    # Where ``tokens`` comes from (a key of SOURCES); "" is a window the backend itself gave.
    origin: str = ''
    # What the owner's model server last said it loaded this model with.
    loaded: int | None = None
    # A lower size found out from a refusal: (tokens, whether the provider named the number).
    ceiling: tuple[int, bool] | None = None

    def working(self, model: str) -> int:
        """The window to plan a request of *model* with: the reported one, the listed one, else the
        shipped table of model families, which is small for a name it does not know. A loaded size
        counts here only where it is larger: a request is not refused for a smaller one, since the
        server itself answers that better (see :meth:`capacity`)."""
        from ..context_compressor import window_for

        return self.tokens or max(self.loaded or 0, self.listed or window_for(model))

    def capacity(self, model: str) -> Capacity:
        """What *model* reads at once: the size older messages are compacted for, and the one shown."""
        from ..context_compressor import window_for

        if self.tokens:
            return Capacity(self.tokens, self.origin or 'provider')
        if self.loaded:
            best = Capacity(self.loaded, 'provider')
        elif self.listed:
            best = Capacity(self.listed, 'list')
        else:
            best = Capacity(window_for(model), table_source(model))
        if self.ceiling is not None and self.ceiling[0] < best.tokens:
            return Capacity(self.ceiling[0], 'refusal' if self.ceiling[1] else 'learned')
        return best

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


def _native(backend):
    """The backend that sends the request, past the guardrail and routing wrappers."""
    for _ in range(8):
        inner = getattr(backend, '_backend', None)
        if inner is None or inner is backend:
            break
        backend = inner
    return backend


def _provider_of(native) -> str:
    """The provider's id as a failed call names it (``provider_errors.note_provider_failure``)."""
    from .base import LMStudioBackend, OllamaBackend

    if isinstance(native, LMStudioBackend):
        return 'lm-studio'
    if isinstance(native, OllamaBackend):
        return 'ollama'
    name = getattr(getattr(native, 'profile', None), 'id', None) or getattr(native, 'provider', None)
    return name if type(name) is str else ''


def _unreported(backend, model: str) -> EffectiveWindow:
    """The window of a model whose backend reports none."""
    native = _native(backend)
    loaded = _loaded_size(native, model)
    return EffectiveWindow(listed=listed_window(backend, model), loaded=loaded,
                           ceiling=_ceiling_of(_provider_of(native), model, loaded))


def given_by(backend) -> str:
    """Who gave a window *backend* reports: the owner, for an Ollama context size of the settings."""
    return 'settings' if getattr(_native(backend), 'num_ctx', 0) else 'provider'


def resolve_effective_window(backend, model: str) -> EffectiveWindow:
    from .job_selection import selected_window, selected_window_origin
    pinned = selected_window(model)
    if pinned is not None:
        return EffectiveWindow(pinned, origin=selected_window_origin())
    try:
        reader = getattr(backend, 'context_window', None)
        if reader is None:
            return _unreported(backend, model)
        if not callable(reader):
            return EffectiveWindow(valid=False)
        value = reader(model)
        if inspect.isawaitable(value):
            if inspect.iscoroutine(value):
                value.close()
            return EffectiveWindow(valid=False)
        if value is None:
            return _unreported(backend, model)
        if type(value) is not int or value <= 0:
            return EffectiveWindow(valid=False)
        if getattr(backend, 'window_is_a_default', False) is True:      # none of its models gave one
            return EffectiveWindow(value, origin='default')
        return EffectiveWindow(value, backend_tokens=value, origin=given_by(backend))
    except Exception:
        return EffectiveWindow(valid=False)


async def read_window(backend, model: str) -> EffectiveWindow:
    """:func:`resolve_effective_window` after asking the owner's own model server, where it is one.
    Another provider is not asked."""
    from .base import OllamaBackend

    window = resolve_effective_window(backend, model)
    if window.tokens is not None or not window.valid:
        return window
    native = _native(backend)
    if isinstance(native, OllamaBackend):
        size = await native.resolve_context_window(model)
        if size is not None:
            return EffectiveWindow(size, origin=given_by(native)) if type(size) is int and size > 0 else (
                EffectiveWindow(valid=False))
    return await read_loaded(backend, model, window)


async def read_loaded(backend, model: str, window: EffectiveWindow) -> EffectiveWindow:
    """*window* with the context size the model is loaded with, asked again where the last answer is
    old. A server that does not answer leaves the estimate in place."""
    native = _native(backend)
    if await _ask_loaded(native, model):
        window = replace(window, loaded=(loaded := _loaded_size(native, model)),
                         ceiling=_ceiling_of(_provider_of(native), model, loaded))
    return window


# ── what the owner's model server says it loaded ─────────────────────────────────

_MOST_TOKENS = 1_000_000_000
#: Seconds before a server is asked again: about a model it named, and about one it did not.
_ASK_AGAIN, _ASK_UNLOADED = 60.0, 5.0
#: Seconds an answer is used for when no newer one comes.
_ANSWER_LASTS = 3600.0
_ASK_TIMEOUT = 2.0
_KEPT = 256
_lock = threading.Lock()
_loaded: dict[str, tuple[float, dict[str, int]]] = {}      # server address -> (when, {model: tokens})
_asked: dict[str, float] = {}


def _address(url: object) -> str:
    return str(url or '').strip().rstrip('/').lower()


def _size(value: object) -> int | None:
    return value if type(value) is int and 0 < value <= _MOST_TOKENS else None


def declare_loaded(url: object, sizes: dict) -> None:
    """Keep the loaded context sizes one model server lists, in place of what it said before."""
    found = {name: size for name, value in list(sizes.items())[:_KEPT] if (size := _size(value))}
    with _lock:
        _loaded[_address(url)] = (time.monotonic(), found)
        _asked[_address(url)] = time.monotonic()


def forget_loaded() -> None:
    """A model was loaded or unloaded: what the servers said before no longer holds."""
    with _lock:
        _loaded.clear()
        _asked.clear()


def _loaded_size(native, model: str) -> int | None:
    when, sizes = _loaded.get(_address(getattr(native, 'base_url', '')), (0.0, {}))
    if not sizes or time.monotonic() - when > _ANSWER_LASTS:
        return None
    return sizes.get(model) or sizes.get(f'{model}:latest')


async def _ask_loaded(native, model: str) -> bool:
    """Ask LM Studio or Ollama which context size its loaded models have; True after an answer."""
    from .base import LMStudioBackend, OllamaBackend
    from .local_model_inventory import loaded_sizes

    if not isinstance(native, (LMStudioBackend, OllamaBackend)):
        return False
    address, now = _address(native.base_url), time.monotonic()
    wait = _ASK_AGAIN if _loaded_size(native, model) else _ASK_UNLOADED
    with _lock:
        if (last := _asked.get(address)) is not None and now - last < wait:
            return False
        _asked[address] = now
    paths = (('/api/ps',) if isinstance(native, OllamaBackend) else ('/api/v0/models', '/api/v1/models'))
    try:
        for path in paths:
            answer = await native.client.get(path, timeout=_ASK_TIMEOUT)
            if answer.is_success:
                declare_loaded(native.base_url, loaded_sizes(path, answer.json()))
                return True
    except Exception as exc:       # a figure to plan with is never worth a failed turn
        logger.debug('the model server did not say its loaded context (%s)', type(exc).__name__)
    return False


# ── what a refusal tells ─────────────────────────────────────────────────────────

_NAMED_LIMIT = re.compile(
    r'\bn_ctx\b\W{0,4}(\d[\d,]{2,12})'
    r'|\bcontext (?:length|window|size|limit)\b(?:\s*(?:is|of|only|:|=|\()){0,3}\s*(\d[\d,]{2,12})'
    r'|>\s*(\d[\d,]{2,12}) maximum'
    r'|\bmaximum number of tokens allowed\W{0,3}(\d[\d,]{2,12})', re.IGNORECASE)
_LEAST_CEILING = 2_048
_LOWER_BY = 0.75
#: Seconds a lowered size is kept: the owner may have loaded the model with more by then.
_CEILING_LASTS = 3600.0


@dataclass(frozen=True)
class _Ceiling:
    tokens: int
    named: bool
    at: float
    loaded: int | None       # what the server had loaded then; another size ends the ceiling


_ceilings: dict[tuple[str, str], _Ceiling] = {}


def named_limit(text: str) -> int | None:
    """The limit a provider writes into its refusal of a request that is too long."""
    found = _NAMED_LIMIT.search(text or '')
    return int(next(group for group in found.groups() if group).replace(',', '')) if found else None


def note_refused_size(provider: str, model: str | None, text: str) -> None:
    """The provider refused the request of this turn as longer than *model* can read.

    Its next messages are compacted for the number it named, or for less than what was sent. The
    text comes from outside: it can only lower the size, and not below a small floor."""
    from ..turn_compaction import active_compaction

    turn = active_compaction()
    sent = turn.sent.pop(model, None) if turn is not None and model else None     # one refusal counts once
    if sent is None:
        return
    key, now = (str(provider), str(model)), time.monotonic()
    with _lock:
        before = _ceilings.pop(key, None)
        if before is not None and now - before.at > _CEILING_LASTS:
            before = None
        limit = named_limit(text)
        planned = min(sent.planned, before.tokens) if before is not None else sent.planned
        if limit is not None and _LEAST_CEILING <= limit < planned:
            tokens, named = limit, True
        else:       # no number, or one already planned with: what was sent is too much
            tokens, named = int(min(sent.tokens, planned) * _LOWER_BY), False
        _ceilings[key] = _Ceiling(max(_LEAST_CEILING, tokens), named, now, sent.loaded)
        while len(_ceilings) > _KEPT:
            _ceilings.pop(next(iter(_ceilings)))
        _asked.clear()       # the server may have loaded the model anew: ask it before the next message
    # FP: logs the provider, model ID, and integer token budget only, no token material.
    # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
    logger.info('%s refused a request to %s as too long; older messages are compacted for %d tokens now',
                provider, model, max(_LEAST_CEILING, tokens))


def note_read_size(model: str, tokens: int) -> None:
    """A provider counted *tokens* of input for *model*: a lower size found out before was wrong."""
    with _lock:
        for key in [key for key, row in _ceilings.items() if key[1] == model and tokens > row.tokens]:
            del _ceilings[key]


def _ceiling_of(provider: str, model: str, loaded: int | None) -> tuple[int, bool] | None:
    row = _ceilings.get((provider, model))
    if row is None or time.monotonic() - row.at > _CEILING_LASTS:
        return None
    if loaded is not None and row.loaded is None:
        # The server says its size only now. A larger one than was refused means a new load.
        return (row.tokens, row.named) if loaded * _LOWER_BY <= row.tokens / _LOWER_BY else None
    if loaded is not None and loaded != row.loaded:
        return None
    return row.tokens, row.named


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
