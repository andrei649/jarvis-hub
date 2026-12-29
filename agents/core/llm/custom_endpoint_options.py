"""Owner options of one named endpoint: extra headers, extra body keys and its price.

They are configuration, not secrets: a header or value that looks like a key is refused,
because the endpoint's own credential has an encrypted store. Header values and body
values are written, sent and never read back. The canonical text below is part of the
owner's consent proof, so a changed option needs a new activation.
"""
from __future__ import annotations

import hashlib
import json
import re

from .request_context import ALLOWED_BODY_KEYS

FIELDS = ('extra_headers', 'extra_body', 'input_usd_per_mtok', 'output_usd_per_mtok')
MAX_HEADERS = 16
MAX_BYTES = 8192
MAX_PRICE = 100_000
#: Sampling and output-shape keys any request may carry, plus the generation knobs that only
#: a self-chosen server documents. An allow-list for the reason ``ALLOWED_BODY_KEYS`` gives:
#: a body key can also reach the tools, the model, the prompt or what the provider retains.
BODY_KEYS = ALLOWED_BODY_KEYS | frozenset({
    'chat_template_kwargs', 'enable_thinking', 'reasoning', 'reasoning_effort', 'service_tier',
    'verbosity', 'top_a', 'typical_p', 'tfs_z', 'min_tokens', 'stop_token_ids', 'ignore_eos',
    'skip_special_tokens', 'length_penalty', 'mirostat', 'mirostat_eta', 'mirostat_tau',
    'dry_multiplier', 'dry_base', 'dry_allowed_length', 'xtc_probability', 'xtc_threshold',
    'repeat_penalty', 'repeat_last_n', 'cache_prompt', 'num_ctx',
})
_HEADER = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?\Z')
_VALUE = re.compile(r'[\x21-\x7e](?:[\x20-\x7e]{0,1022}[\x21-\x7e])?\Z')
#: What HTTP itself or the hub's own transport owns.
_OWNED = frozenset({
    'accept', 'accept-encoding', 'connection', 'date', 'expect', 'forwarded', 'host', 'keep-alive',
    'origin', 'range', 'referer', 'te', 'trailer', 'transfer-encoding', 'upgrade', 'via',
})
_OWNED_PREFIXES = ('content-', 'proxy-', 'sec-', 'x-forwarded-')
_CREDENTIAL_WORDS = frozenset({
    'auth', 'authentication', 'authorization', 'bearer', 'cookie', 'cookies', 'cred', 'credential',
    'credentials', 'jwt', 'key', 'keys', 'passphrase', 'passwd', 'password', 'pwd', 'secret',
    'secrets', 'session', 'signature', 'token', 'tokens',
})
_SCHEME = re.compile(r'(?:bearer|basic|token|digest|apikey|api-key|hmac|negotiate)\s+\S', re.IGNORECASE)
#: Key shapes the shared scanner leaves alone in prose: a long bare hex run, and a vendor's
#: prefix before a run too short for the entropy rule.
_KEY_SHAPE = re.compile(
    r'(?<![0-9a-z])(?:[0-9a-f]{32,}(?![0-9a-z])'
    r'|(?:sk|pk|rk|fw|hf|r8|gsk|csk|xai|pplx|nvapi)[-_](?=[a-z_-]*\d)[a-z0-9_-]{16,})', re.IGNORECASE)
#: What people type where a local server wants some key: words ("lm-studio", "not-needed")
#: or a plain number. It is no secret, and it is text an answer may well contain.
_PLACEHOLDER = re.compile(r'(?:[a-z]+|[A-Z][a-z]*|[A-Z]+)(?:[-_. ](?:[a-z]+|[A-Z][a-z]*|[A-Z]+))*|\d{1,15}')
_PLACEHOLDER_MAX = 19
_KEY_MIN = 8                              # a shorter key would match ordinary text


class EndpointOptionRefused(ValueError):
    """A refused option. ``field`` and ``reason`` are fixed words, never the given value."""

    def __init__(self, field: str, reason: str) -> None:
        self.field, self.reason = field, reason
        super().__init__(f'{field}: {reason}')


def _names_a_credential(name: str) -> bool:
    from agents.core.security.log_redaction import _credential_field

    words = re.split(r'[-_.\s]+', re.sub(r'(?<=[a-z0-9])(?=[A-Z])', '-', name).lower())
    return _credential_field(name) or 'apikey' in name.lower() or not _CREDENTIAL_WORDS.isdisjoint(words)


def _holds_a_credential(text: str) -> bool:
    from agents.core.channels.outbound_safety import redact_secrets
    from agents.core.security.scanner import SecretScanner

    return (_SCHEME.match(text) is not None or _KEY_SHAPE.search(text) is not None
            or bool(SecretScanner().scan(text).findings)
            # Any value the hub itself holds as a credential, whatever it looks like.
            or redact_secrets(text) != text)


def is_placeholder(key: str) -> bool:
    return len(key) <= _PLACEHOLDER_MAX and _PLACEHOLDER.fullmatch(key) is not None


def searchable(key: str) -> bool:
    """Whether *key* found inside a text can only be the key."""
    return len(key) >= _KEY_MIN and not is_placeholder(key)


def _strings(value):
    if isinstance(value, dict):
        for name, item in value.items():
            yield name
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, str):
        yield value


def refuse_key(text: str, key: str) -> None:
    """Refuse options that hold *key*, an endpoint's stored credential. The options are
    kept in plain text. Case is ignored, because a header name is stored in lower case."""
    if is_placeholder(key):
        return
    options, wanted, inside = load(text), key.casefold(), searchable(key)
    for field in FIELDS[:2]:
        for item in _strings(options.get(field, {})):
            if item.casefold() == wanted or inside and wanted in item.casefold():
                raise EndpointOptionRefused(field, 'holds_a_credential')


def _headers(value, screen: bool) -> dict:
    field = 'extra_headers'
    if type(value) is not dict or len(value) > MAX_HEADERS:
        raise EndpointOptionRefused(field, 'invalid')
    seen = {}
    for name, text in value.items():
        if type(name) is not str or type(text) is not str or not _HEADER.fullmatch(name) \
                or not _VALUE.fullmatch(text) or name.lower() in seen:
            raise EndpointOptionRefused(field, 'invalid')
        lowered = name.lower()
        if lowered in _OWNED or lowered.startswith(_OWNED_PREFIXES):
            raise EndpointOptionRefused(field, 'owned_by_the_hub')
        if screen and (_names_a_credential(name) or _holds_a_credential(name)
                       or _holds_a_credential(text)):
            raise EndpointOptionRefused(field, 'holds_a_credential')
        seen[lowered] = text
    return seen


def _body_strings(value, depth: int = 0):
    from agents.core.security.log_redaction import _credential_field

    if depth > 8:
        raise EndpointOptionRefused('extra_body', 'invalid')
    if isinstance(value, dict):
        for key, item in value.items():
            if type(key) is not str or _credential_field(key):
                raise EndpointOptionRefused('extra_body', 'holds_a_credential')
            yield key
            yield from _body_strings(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from _body_strings(item, depth + 1)
    elif isinstance(value, str):
        yield value


def _body(value, screen: bool) -> dict:
    field = 'extra_body'
    if type(value) is not dict:
        raise EndpointOptionRefused(field, 'invalid')
    if any(type(key) is not str or key not in BODY_KEYS for key in value):
        raise EndpointOptionRefused(field, 'key_not_allowed')
    if screen and any(_holds_a_credential(text) for item in value.values() for text in _body_strings(item)):
        raise EndpointOptionRefused(field, 'holds_a_credential')
    return value


def _price(value, field: str) -> float:
    # The range alone refuses NaN and infinity; an integer of any size compares exactly.
    if type(value) not in (int, float) or not 0 <= value <= MAX_PRICE:
        raise EndpointOptionRefused(field, 'invalid')
    return float(value)


def canonical(options, *, screen: bool = True) -> str:
    """Validate owner options and return their one stored spelling; ``''`` for none.
    ``screen`` looks for credentials: on every write, not on each read of a stored row."""
    if options is None:
        return ''
    if type(options) is not dict or not set(options) <= set(FIELDS):
        raise EndpointOptionRefused('options', 'invalid')
    kept = {}
    if options.get('extra_headers') is not None:
        kept['extra_headers'] = _headers(options['extra_headers'], screen)
    if options.get('extra_body') is not None:
        kept['extra_body'] = _body(options['extra_body'], screen)
    prices = [options.get(field) for field in FIELDS[2:]]
    if any(price is not None for price in prices):
        if any(price is None for price in prices):
            raise EndpointOptionRefused('price', 'needs_input_and_output')
        kept.update({field: _price(price, field) for field, price in zip(FIELDS[2:], prices, strict=True)})
    kept = {field: value for field, value in kept.items() if value != {}}
    if not kept:
        return ''
    try:
        text = json.dumps(kept, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        raise EndpointOptionRefused('extra_body', 'invalid') from None
    if len(text) > MAX_BYTES:
        raise EndpointOptionRefused('options', 'too_large')
    return text


def load(text: str) -> dict:
    """The options of a stored row; a row nobody could have stored here is refused."""
    if text == '':
        return {}
    if type(text) is not str or len(text) > MAX_BYTES:
        raise EndpointOptionRefused('options', 'invalid')
    options = json.loads(text)
    if type(options) is not dict or not options or canonical(options, screen=False) != text:
        raise EndpointOptionRefused('options', 'invalid')
    return options


def carries_text(text: str) -> bool:
    """Whether the options hold anything besides prices."""
    return not load(text).keys().isdisjoint(FIELDS[:2])


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest() if text else ''


def price(options: dict) -> dict | None:
    """``{"input", "output"}`` USD per million tokens as the owner declared it, or None."""
    if FIELDS[2] not in options:
        return None
    return {'input': options[FIELDS[2]], 'output': options[FIELDS[3]]}


def public(options: dict) -> dict:
    """What a status view may show: names and prices, never a header or body value."""
    return {'extra_headers': sorted(options.get('extra_headers', {})),
            'extra_body': sorted(options.get('extra_body', {})),
            **{field: options.get(field) for field in FIELDS[2:]}}


def endpoint_meter(backend) -> tuple[str, dict | None] | None:
    """``(endpoint identity, declared price)`` when *backend* is a named endpoint's, for the
    cost meter: two endpoints may serve the same model name at different prices. Also for a call
    that a guest pays with its own key (H496), which costs the owner nothing."""
    runtime = getattr(getattr(backend, '_backend', backend), '_custom_endpoint_runtime', None)
    endpoint = getattr(runtime, 'endpoint', None)
    if endpoint is not None:
        return endpoint.identity, endpoint.price
    from .key_pools import OWN_KEY_METER, runs_on_own_key

    return OWN_KEY_METER if runs_on_own_key(backend) else None


def billed_by(backend) -> tuple[str, dict | None] | str | None:
    """Who bills for a call of *backend*, for the cost meter: :func:`endpoint_meter`, else the id of
    the built-in cloud provider, which has its own price for a model (H369)."""
    from .effective_window import listed_provider

    return endpoint_meter(backend) or listed_provider(backend) or None
