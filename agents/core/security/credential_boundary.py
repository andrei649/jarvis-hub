"""H035 / H493: a child process holds an opaque token, the hub holds the key.

Code the hub starts but did not write (an ``execute_code`` script, a session-kernel cell,
an MCP server's process) sometimes needs a key. It never gets one. In the variable that
would hold the key it finds a random token, good for that one run. When the child asks the
hub to send a request, the hub checks the request, puts the real value in the one header
the owner named, and sends it to the one place the owner said the key belongs to.

**The owner's binding.** The setting ``security.credential_bindings`` is a list with one
entry per key, written ``NAME ORIGIN [option ...]``::

    WEATHER_API_KEY https://api.weather.example header=X-API-Key
    REPO_TOKEN https://api.repo.example methods=GET+POST base_env=REPO_API_URL

* ``NAME`` is a variable of the hub's environment, or a secret of the same name in the
  hub's encrypted store. The setting holds names and places, never a value.
* ``ORIGIN`` is ``https://host[:port]``; several are joined with ``+``. Plain ``http`` is
  accepted for this machine only, so a key is never sent in the clear over a network.
* ``header`` is where the key goes (default ``Authorization``), ``methods`` what may be
  sent with it (default ``GET+HEAD``) and ``base_env`` the variable a local process reads
  its service address from (``agents/core/security/boundary_gateway.py``). Without
  ``base_env`` the entry is for scripts: a local process cannot be sent to the hub with it.
* A method listed there is the owner's standing yes: the request goes out without another
  question. ``DELETE`` is what the policy always asks about first, and a script's request has
  no approval card, so it cannot be listed.

Without a binding there is no token: the child is told the name was withheld.

**What a request must look like** (:meth:`CredentialBoundary.exchange`). Exactly one live
token of this run, in the bound header and nowhere else, to a bound origin, with a bound
method. A request that carries a real key instead of the token is refused, not forwarded.
A request that changes something is refused once the run has read outside text. Redirects
are handed back, never followed: the next hop is a new request with the same checks. Every
attempt crosses the Action Kernel (``plugin.egress``) and lands in the egress ledger, and
the key is taken out of the answer before the child sees it.

**What this does not cover** (:meth:`CredentialBoundary.status` says so to the owner): a
key that signs a request instead of travelling in it (AWS SigV4, a service-account file,
an SSH key), and a key a service wants in the URL or the body. A local MCP server that
would need such a key, any key without a binding, or one written in its command, is not
started, unless the owner names it in ``security.raw_key_servers`` or turns ``security.refuse_raw_child_keys`` off.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import secrets
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from .key_recognition import MIN_KNOWN as _MIN_KNOWN
from .key_recognition import MIN_NAMED as _MIN_BOUND
from .key_recognition import (
    credential_named,
    keys_behind,
    keys_in_arguments,
    plain_setting,
    without_placeholders,
)

logger = logging.getLogger("jarvis.security.credential_boundary")

SETTING = "security.credential_bindings"
STRICT_SETTING = "security.refuse_raw_child_keys"
#: Local MCP servers the owner lets hold their keys themselves, by name.
RAW_SERVERS_SETTING = "security.raw_key_servers"
#: The reason a child that would hold, or carries, a real key is refused with.
RAW_REFUSED = "raw_credential_refused"
#: Where a key is that is written among a local server's arguments, not in its environment.
IN_COMMAND = "the command"
#: The name egress rows and kernel decisions carry.
PLUGIN = "credential-boundary"
#: The one mailbox operation a sandboxed script reaches the boundary with.
TOOL = "credential_http_request"

MAX_BINDINGS = 32
MAX_REQUEST_BYTES = 512 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_URL_CHARS = 8192
MAX_HEADERS = 64
MAX_HEADER_CHARS = 8192

READ_METHODS = frozenset({"GET", "HEAD"})
#: How the kernel words a grant it holds back for the action's origin alone. Any other
#: wording is a refusal here, so a change of the text can only refuse more.
_TAINT_ONLY = "tainted-source escalation ("
METHODS = READ_METHODS | {"POST", "PUT", "PATCH", "DELETE"}
#: What a binding may allow. ``DELETE`` is irreversible for the policy, so it needs the owner's
#: yes each time, and a child's request has no card to ask with.
BINDABLE_METHODS = METHODS - {"DELETE"}

_TOKEN = re.compile(r"nvsbx_[0-9a-f]{32}")
_HEADER_NAME = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}\Z")
_SCHEMES = frozenset({"bearer", "token", "key", "apikey", "api-key", "bot"})
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
#: Set by the transport, never by the child.
_TRANSPORT_HEADERS = frozenset({
    "host", "connection", "content-length", "transfer-encoding", "keep-alive", "te", "trailer",
    "upgrade", "accept-encoding", "expect",
})
#: A child may not use these: they carry other credentials, hide the body from the check
#: below, or turn an allowed method into another one.
_REFUSED_HEADERS = re.compile(
    r"(?i)(?:proxy-.*|cookie2?|content-encoding|forwarded|x-forwarded-.*|x-http-method(?:-override)?"
    r"|x-method-override)\Z")
_CREDENTIAL_HEADER = re.compile(r"(?i).*(?:auth|api-?key|token|secret|passw|credential|signature)")
_WITHHELD_RESPONSE_HEADERS = frozenset({
    "set-cookie", "set-cookie2", "connection", "content-length", "transfer-encoding", "keep-alive",
    "content-encoding", "trailer", "upgrade",
})


class BoundaryRefused(Exception):
    """A bounded reason code. Never carries a value, a URL or upstream text."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


# ── the owner's bindings ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class Binding:
    """Where one key belongs. Names and places only."""

    name: str
    origins: tuple[str, ...]
    header: str = "Authorization"
    methods: frozenset[str] = READ_METHODS
    base_env: str = ""

    def as_dict(self) -> dict:
        return {"name": self.name, "origins": list(self.origins), "header": self.header,
                "methods": sorted(self.methods), **({"base_env": self.base_env} if self.base_env else {})}


def _origin_of(url: str) -> str:
    """``scheme://host:port`` of *url*, or a refusal for one that is not plain HTTP(S)."""
    if not isinstance(url, str) or len(url) > MAX_URL_CHARS or re.search(r"[\x00-\x20\x7f\\]", url):
        raise BoundaryRefused("invalid_url")
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").lower().rstrip("."), parts.port
    except ValueError:
        raise BoundaryRefused("invalid_url") from None
    if parts.scheme not in ("http", "https") or not host:
        raise BoundaryRefused("invalid_url")
    if parts.username is not None or parts.password is not None:
        raise BoundaryRefused(RAW_REFUSED)
    if parts.scheme == "http" and host not in _LOOPBACK:
        raise BoundaryRefused("cleartext_refused")
    shown = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{shown}:{port or (443 if parts.scheme == 'https' else 80)}"


def parse_binding(text: object) -> Binding:
    """One line of the setting; a ``ValueError`` says what is wrong with it, in words."""
    from agents.core.code_env import CHANNEL_PROXY_NAMES, persistent_write_refusal

    parts = text.split() if isinstance(text, str) and len(text) <= 2048 else []
    if len(parts) < 2:
        raise ValueError("write NAME https://host, then any of header=, methods=, base_env=")
    name, places, options = parts[0], parts[1], parts[2:]
    if name in CHANNEL_PROXY_NAMES or persistent_write_refusal(name) is not None:
        raise ValueError("the first word must be the name of a variable that holds a service's key")
    origins = []
    for place in places.split("+"):
        try:
            origins.append(_origin_of(place))
        except BoundaryRefused as refusal:
            raise ValueError(f"{name}: the address must be https://host (http only for this machine), "
                             f"without a name or password in it ({refusal.reason})") from None
        rest = urlsplit(place)
        if rest.path not in ("", "/") or rest.query or rest.fragment:
            raise ValueError(f"{name}: give the address only, without a path")
    values: dict[str, str] = {}
    for option in options:
        key, equals, value = option.partition("=")
        if not equals or not value or key not in ("header", "methods", "base_env") or key in values:
            raise ValueError(f"{name}: only header=, methods= and base_env= may follow, once each")
        values[key] = value
    header = values.get("header", "Authorization")
    if (not _HEADER_NAME.match(header) or header.lower() in _TRANSPORT_HEADERS
            or _REFUSED_HEADERS.match(header)):
        raise ValueError(f"{name}: that header cannot carry a key")
    methods = frozenset(part.upper() for part in values.get("methods", "GET+HEAD").split("+"))
    if "DELETE" in methods:
        raise ValueError(f"{name}: DELETE needs your approval each time and a script's request cannot ask "
                         "for it, so it cannot be bound")
    if not methods <= BINDABLE_METHODS:
        raise ValueError(f"{name}: methods are GET, HEAD, POST, PUT and PATCH, joined with +")
    base_env = values.get("base_env", "")
    if base_env and (base_env in CHANNEL_PROXY_NAMES or persistent_write_refusal(base_env) is not None
                     or base_env == name):
        raise ValueError(f"{name}: base_env must be the name of another variable")
    return Binding(name, tuple(dict.fromkeys(origins)), header, methods, base_env)


def parse_bindings(value: object) -> dict[str, Binding]:
    """The whole setting; raises on the first bad line, so a half-read list grants nothing."""
    if value in (None, ""):
        return {}
    if not isinstance(value, (list, tuple)) or len(value) > MAX_BINDINGS:
        raise ValueError(f"expected a list of at most {MAX_BINDINGS} bindings")
    found: dict[str, Binding] = {}
    for line in value:
        binding = parse_binding(line)
        if binding.name in found:
            raise ValueError(f"{binding.name} is bound twice; join its addresses with +")
        found[binding.name] = binding
    return found


def setting_problem(value: object) -> str | None:
    """Why the settings store must refuse *value*, or None."""
    try:
        parse_bindings(value)
    except ValueError as exc:
        return str(exc)
    return None


# ── what counts as a credential ──────────────────────────────────────────────


def _environment_values() -> list[str]:
    """The keys in the hub's own environment, by the name of the variable that holds them."""
    from agents.core.channels.outbound_safety import _IGNORE_ENV_VALUES
    from agents.core.env_config import credential_values

    return [key for name, value in credential_values(credential_named, min_length=_MIN_KNOWN)
            if value not in _IGNORE_ENV_VALUES
            for _name, key in keys_behind(name, value) if len(key) >= _MIN_KNOWN]


def holds_known_value(text: str, *, stored: Callable[[str], bool] | None = None,
                      own: Callable[[], Iterable[str]] | None = None) -> bool:
    """*text* contains a credential the hub holds. Undecidable is yes.

    Only values are looked for, not shapes: a script that says ``password = "x"`` holds no
    key of the owner's. *own* are values known to be keys whatever they are called; those are
    also found URL-encoded and in base64."""
    if not isinstance(text, str) or not text:
        return False
    try:
        if any(value in text for value in _environment_values()):
            return True
        if own is not None and any(form in text for value in own() for form in _forms(value)
                                   if len(form) >= _MIN_BOUND):
            return True
        return stored is not None and bool(stored(text))
    except Exception:
        logger.warning("a child's text could not be checked for keys; refusing it", exc_info=True)
        return True


def carries_credential(name: str, value: str, *, stored: Callable[[str], bool] | None = None,
                       own: Callable[[], Iterable[str]] | None = None) -> bool:
    """A variable a script may not receive as it is: by its name alone, or by what is in it.

    Leaving a variable out costs a script one line of its report, so the name is enough here.
    Whether a local server may start is a narrower question: :func:`holds_key`."""
    if plain_setting(name, value):
        return False
    return credential_named(name) or holds_key(name, value, stored=stored, own=own)


def holds_key(name: str, value: str, *, stored: Callable[[str], bool] | None = None,
              own: Callable[[], Iterable[str]] | None = None) -> bool:
    """The value is a key or carries one: by its name and form, a vendor's format, or because
    the hub holds it. ``AUTH_TYPE=basic`` is none of these."""
    if plain_setting(name, value):
        return False
    return (any(True for _ in keys_behind(name, value)) or _key_format(value)
            or holds_known_value(value, stored=stored, own=own))


def _key_format(text: str) -> bool:
    """A vendor's key format, or a key the outbound check knows. Unreadable is yes."""
    from agents.core.security.log_redaction import scrub_credentials

    if scrub_credentials(text) == text:
        return False
    # The masking for logs also takes ``Bearer ${NAME}`` and ``?session=x``, which are no keys.
    # A key in the form of a placeholder's name is still one.
    if any(scrub_credentials(word) != word for word in re.findall(r"[\w-]{16,}", text)):
        return True
    bare = without_placeholders(text)
    return scrub_credentials(bare) != bare


def argument_keys(argv: Iterable[str]) -> list[tuple[str, str]]:
    """``(name, key)`` for each key written on a command line. The name may be empty."""
    arguments = [str(part) for part in argv]
    found = list(keys_in_arguments(arguments))
    for argument in arguments:
        rest = argument
        for _name, key in found:
            rest = rest.replace(key, "")
        if _key_format(rest):
            pieces = [piece for piece in re.split(r"[\s=,:;&?\"'/@]+", rest) if _key_format(piece)]
            found += [("", piece) for piece in pieces or [argument]]
    return found


def _argument_label(name: str) -> str:
    """How a key in a command is named to the owner; never by text that is a key itself."""
    if not re.fullmatch(r"[A-Za-z_][\w.-]{0,63}", name) or _key_format(name):
        return IN_COMMAND
    return f"{name} in {IN_COMMAND}"


def _forms(value: str) -> list[str]:
    """The ways *value* may be written in a request or an answer, longest first."""
    from agents.core.skills.skill_secrets import _forms as encoded

    forms = set(encoded(value)) | {value, json.dumps(value)[1:-1], value.replace("/", "\\/")}
    return sorted((form for form in forms if form), key=len, reverse=True)


# ── one run's tokens ─────────────────────────────────────────────────────────


@dataclass(frozen=True, repr=False)
class _Grant:
    binding: Binding
    resolve: Callable[[], str | None]


class CredentialLease:
    """The tokens of one run. They mean nothing to any other run, and nothing once it ends."""

    def __init__(self, boundary: CredentialBoundary, *, agent: str,
                 grants: Iterable[tuple[Binding, Callable[[], str | None]]],
                 expires_at: float | None = None) -> None:
        self._boundary = boundary
        self.agent = agent
        self.expires_at = expires_at
        #: The holder still runs (a process that died took its tokens with it).
        self.alive: Callable[[], bool] = lambda: True
        self._grants = {f"nvsbx_{secrets.token_hex(16)}": _Grant(binding, resolve)
                        for binding, resolve in grants}

    def __repr__(self) -> str:
        return f"CredentialLease(agent={self.agent!r}, live={self.live()})"

    @property
    def env(self) -> dict[str, str]:
        """What the child finds in its environment: the variable's name, and its token."""
        return {grant.binding.name: token for token, grant in self._grants.items()}

    def bindings(self) -> list[Binding]:
        return [grant.binding for grant in self._grants.values()]

    def tokens(self) -> list[str]:
        return list(self._grants)

    def grant(self, token: str) -> _Grant | None:
        return self._grants.get(token)

    def live(self) -> bool:
        return (bool(self._grants) and self.alive()
                and (self.expires_at is None or self._boundary.now() < self.expires_at))

    def close(self) -> None:
        self._grants = {}

    async def request(self, args: Mapping[str, object], *, tainted: bool = False) -> dict:
        """Answer one request of the child, as the mailbox carries it. Never raises."""
        try:
            return await self._boundary.exchange(self, args, tainted=tainted)
        except BoundaryRefused as refusal:
            return {"ok": False, "reason": refusal.reason, "tool": TOOL}
        except Exception as exc:  # noqa: BLE001 - an exchange that failed sent nothing back
            logger.warning("a boundary request could not be completed (type=%s)", type(exc).__name__)
            return {"ok": False, "reason": "boundary_failed", "tool": TOOL}


class CredentialBoundary:
    """The one place an opaque token becomes a key."""

    def __init__(
        self,
        *,
        settings: Callable[[str, object], object],
        authorizer: Callable[[], object | None],
        secret_broker: Callable[[], object | None] = lambda: None,
        configured: Callable[[], Iterable[tuple[str, str]]] = lambda: (),
        environment: Callable[[str], str | None] | None = None,
        clock: Callable[[], float] = time.time,
        resolver=None,
        transport_factory=None,
    ) -> None:
        self._settings = settings
        self._authorizer = authorizer
        self._secret_broker = secret_broker
        # ``(variable, value)`` of what the owner configured for the local MCP servers: a key
        # may be written there and nowhere else.
        self._configured = configured
        self._environment = environment
        self._clock = clock
        # The SSRF guard's own test seams (``PluginHTTPClient``); None in the hub.
        self._resolver = resolver
        self._transport_factory = transport_factory

    def now(self) -> float:
        return self._clock()

    # ── what the owner bound ─────────────────────────────────────────────────

    def bindings(self) -> dict[str, Binding]:
        """The live bindings; an unreadable setting binds nothing."""
        try:
            return parse_bindings(self._settings(SETTING, []))
        except Exception as exc:
            logger.warning("the boundary's bindings could not be read (type=%s); no key is granted",
                           type(exc).__name__)
            return {}

    def strict(self) -> bool:
        """Refuse to start a local process that would hold a real key. Unreadable is yes."""
        try:
            return self._settings(STRICT_SETTING, True) is not False
        except Exception:
            return True

    def may_hold_keys(self, server: str) -> bool:
        """The owner named this local MCP server as one that holds its keys itself."""
        try:
            named = self._settings(RAW_SERVERS_SETTING, [])
        except Exception:
            return False
        return isinstance(named, (list, tuple)) and bool(server) and server in named

    def redact(self, text: str) -> str:
        broker = self._secret_broker()
        redact = getattr(broker, "redact", None)
        return redact(text) if callable(redact) else text

    def _stored(self, text: str) -> bool:
        holds = getattr(self._secret_broker(), "holds", None)
        return bool(holds(text)) if callable(holds) else False

    def value_of(self, name: str) -> str | None:
        """The key itself, read when it is needed: the hub's environment, then its store."""
        value = None
        if self._environment is not None:
            value = self._environment(name)
        else:
            from agents.core.env_config import env_str

            value = env_str(name)
        if isinstance(value, str) and value.strip():
            return value
        broker = self._secret_broker()
        if broker is None:
            return None
        found = broker.inject(broker.reference(name), approved=True)
        return found["text"] if found.get("injected") == [name] else None

    def _own_values(self) -> list[str]:
        """Every bound key, whatever its name and wherever it is kept, and the keys written in
        an MCP server's configuration: its environment, headers, address and command."""
        bound = self.bindings()
        found = {value for name in bound if (value := self._quiet_value(name))}
        for name, value in self._configured():
            text = value.strip() if isinstance(value, str) else ""
            if name in bound:
                found.add(text)
            found.update(key for _name, key in keys_behind(name, text) if len(key) >= _MIN_KNOWN)
        return [value for value in found if len(value) >= _MIN_BOUND]

    def holds_known_value(self, text: str) -> bool:
        return holds_known_value(text, stored=self._stored, own=self._own_values)

    def carries_credential(self, name: str, value: str) -> bool:
        """As the function of that name; a bound name is a key whatever it is called."""
        if name in self.bindings() and value.strip():
            return True
        return carries_credential(name, value, stored=self._stored, own=self._own_values)

    def server_keys(self, env: Mapping[str, str], argv: Iterable[str]) -> list[str]:
        """What of a local server's variables and command is a real key: names, never values.
        A key in the command is ``<option> in the command``, or ``the command``."""
        bound, arguments = self.bindings(), [str(part) for part in argv]
        names = {name for name, value in env.items() if value.strip() and (
            name in bound or holds_key(name, value, stored=self._stored, own=self._own_values))}
        written = argument_keys(arguments)
        names |= {_argument_label(name) for name, _key in written}
        if not written and any(self.holds_known_value(part) for part in (*arguments, " ".join(arguments))):
            names.add(IN_COMMAND)
        return sorted(names)

    # ── minting ──────────────────────────────────────────────────────────────

    def lease(self, *, agent: str, names: Iterable[str], expires_at: float | None = None,
              resolve: Callable[[str], str | None] | None = None) -> CredentialLease:
        """Fresh tokens for *names* that are bound and have a value. The rest get none."""
        bound = self.bindings()
        read = resolve or self.value_of
        grants = []
        for name in sorted(set(names)):
            binding = bound.get(name)
            if binding is None or self._cloud_refused(agent, binding):
                continue
            grants.append((binding, lambda name=name: read(name)))
        return CredentialLease(self, agent=agent, grants=grants, expires_at=expires_at)

    @staticmethod
    def _cloud_refused(agent: str, binding: Binding) -> bool:
        """A strictly local agent gets no key to a place outside this machine."""
        from agents.core.kernel.capabilities import LOCAL_ONLY_AGENTS

        return (str(agent).strip().lower() in LOCAL_ONLY_AGENTS
                and any((urlsplit(origin).hostname or "") not in _LOOPBACK for origin in binding.origins))

    # ── the exchange ─────────────────────────────────────────────────────────

    async def exchange(self, lease: CredentialLease, args: Mapping[str, object], *,
                       tainted: bool = False) -> dict:
        """Check one request, send it with the key, and hand back an answer without it."""
        method, url, headers, body = _request_parts(args)
        host = _host_for_ledger(url)
        try:
            origin = _origin_of(url)
            token = await asyncio.to_thread(self._checked_token, lease, url, headers, body)
            grant = lease.grant(token) if lease.live() else None
            if grant is None:
                raise BoundaryRefused("token_not_live")
            binding = grant.binding
            if self.bindings().get(binding.name) != binding or self._cloud_refused(lease.agent, binding):
                raise BoundaryRefused("binding_changed")
            if origin not in binding.origins:
                raise BoundaryRefused("host_not_bound")
            if method not in binding.methods:
                raise BoundaryRefused("method_not_bound")
            if tainted and method not in READ_METHODS:
                raise BoundaryRefused("untrusted_write_refused")
            placed = _placed_header(headers, binding.header, token)
            value = grant.resolve()
            if not isinstance(value, str) or not value.strip() or re.search(r"[\r\n\x00]", value):
                raise BoundaryRefused("credential_unavailable")
        except BoundaryRefused as refusal:
            self._record_refusal(host, method, url, refusal.reason)
            raise
        sent = {name: text for name, text in headers.items() if name.lower() != binding.header.lower()}
        sent[binding.header] = placed(value.strip())
        status, answered, content = await self._send(lease.agent, method, url, sent, body)
        return await asyncio.to_thread(
            self._answer, url, status, answered, content, token=token, value=value.strip(),
            whole=sent[binding.header].split(" ", 1)[-1])

    def _checked_token(self, lease: CredentialLease, url: str, headers: dict[str, str],
                       body: bytes) -> str:
        """The one token this request carries. A real key anywhere in it is refused first."""
        from agents.core.security.log_redaction import scrub_credentials

        text = body.decode("utf-8", errors="replace")
        plain_headers = {name: _basic_plain(value) for name, value in headers.items()}
        parts = [url, unquote(url), *plain_headers.values(), text]
        own = [value for name in self.bindings() if (value := self._quiet_value(name))]
        own += [value for grant_token in lease.tokens()
                if (grant := lease.grant(grant_token)) and (value := _quiet(grant.resolve))]
        for part in parts:
            bare = _TOKEN.sub("", part)
            if (any(form in bare for value in own for form in _forms(value))
                    or self.holds_known_value(bare) or scrub_credentials(bare) != bare):
                raise BoundaryRefused(RAW_REFUSED)
        for name, value in plain_headers.items():
            if _REFUSED_HEADERS.match(name):
                raise BoundaryRefused("header_refused")
            if _CREDENTIAL_HEADER.match(name) and value.strip() and not _TOKEN.search(value):
                raise BoundaryRefused(RAW_REFUSED)
        found = {token for part in parts for token in _TOKEN.findall(part)}
        if not found:
            raise BoundaryRefused("token_required")
        if len(found) != 1:
            raise BoundaryRefused("one_token_per_request")
        token = found.pop()
        grant = lease.grant(token)
        if grant is None:
            raise BoundaryRefused("token_not_live")
        carriers = [name for name, value in plain_headers.items() if token in value]
        if (token in url or token in unquote(url) or token in text
                or [name.lower() for name in carriers] != [grant.binding.header.lower()]):
            raise BoundaryRefused("token_misplaced")
        return token

    def _quiet_value(self, name: str) -> str | None:
        return _quiet(lambda: self.value_of(name))

    async def _send(self, agent: str, method: str, url: str, headers: dict[str, str],
                    body: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
        from agents.core.http_client import PluginEgressError, PluginTimeouts
        from agents.core.resilience import get_circuit_breaker

        client = _boundary_client()(
            PLUGIN, timeouts=PluginTimeouts(connect=5.0, read=20.0, total=25.0),
            circuit_breaker=get_circuit_breaker(f"{PLUGIN}:{_origin_of(url)}"),
            resolver=self._resolver, transport_factory=self._transport_factory,
            authorize_egress=self._gate(agent),
        )
        try:
            async with client, client.stream(
                    method, url, headers={**headers, "Accept-Encoding": "identity"},
                    follow_redirects=False, **({"content": body} if body else {})) as response:
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    # It could not be checked for the key, so it is not handed on.
                    raise BoundaryRefused("encoded_answer_refused")
                content = bytearray()
                async for chunk in response.aiter_raw():
                    content.extend(chunk)
                    if len(content) > MAX_RESPONSE_BYTES:
                        raise BoundaryRefused("answer_too_large")
                return response.status_code, list(response.headers.multi_items()), bytes(content)
        except BoundaryRefused:
            raise
        except PluginEgressError:
            raise BoundaryRefused("egress_denied") from None
        except Exception as exc:  # noqa: BLE001 - never upstream text in the answer
            logger.warning("a boundary request failed (type=%s)", type(exc).__name__)
            raise BoundaryRefused("upstream_failed") from None

    def _gate(self, agent: str) -> Callable[[str, str, str, str], str | None]:
        """The Action Kernel's word on this request. No kernel, no request.

        A read in a run that has seen outside text is the one escalated decision that
        passes: the policy granted it, and the kernel then held it for its origin. Every
        other plugin's read passes at that point too (``make_egress_kernel_hook``), and here
        it can only go to the address the owner bound. A change does not pass.

        The tier is stated because the policy asks about every ``plugin.egress`` without one,
        a read included. EXTERNAL (it reaches a third party, on the owner's binding) holds for
        what a binding may allow; ``DELETE``, the policy's own irreversible case, never gets
        here (:data:`BINDABLE_METHODS`)."""
        from agents.core.action_origin import current_action_origin
        from agents.core.kernel import Action, Verdict
        from agents.core.kernel.unattended import check_only

        origin = current_action_origin()

        def gate(plugin: str, method: str, url: str, host: str) -> str | None:
            kernel = self._authorizer()
            if kernel is None:
                return "governance_unavailable"
            with check_only():      # it never files a card: what needs one is refused below
                decision = kernel(Action(
                    kind="plugin.egress", agent=agent, title=f"credentialed request {method} {host}",
                    payload={"plugin": plugin, "method": method, "host": host, "risk_tier": 2},
                    origin=origin))
            if decision.verdict is Verdict.GRANT or (
                    decision.verdict is Verdict.QUEUE and method in READ_METHODS
                    and str(decision.reason or "").startswith(_TAINT_ONLY)):
                return None
            return decision.reason or "not_granted"

        return gate

    def _answer(self, url: str, status: int, headers: list[tuple[str, str]], content: bytes, *,
                token: str, value: str, whole: str) -> dict:
        """The upstream's answer with the key put back to its token wherever it is echoed."""
        # latin-1 maps every byte to one character and back, so binary content survives; a
        # key outside ASCII is looked for as the bytes it is sent as.
        forms = sorted({form.encode("utf-8").decode("latin-1") for form in (whole, *_forms(value))},
                       key=len, reverse=True)

        def clean(text: str) -> str:
            for form in forms:
                text = text.replace(form, token)
            return self.redact(text)

        body = clean(content.decode("latin-1")).encode("latin-1", errors="replace")
        return {
            "ok": True, "status": status, "url": url,
            "headers": [[name, clean(text)] for name, text in headers
                        if name.lower() not in _WITHHELD_RESPONSE_HEADERS],
            "body_b64": base64.b64encode(body).decode("ascii"),
        }

    @staticmethod
    def _record_refusal(host: str, method: str, url: str, reason: str) -> None:
        from agents.core.http_client import _record_egress

        _record_egress(PLUGIN, host, method, allowed=False, local=host in _LOOPBACK,
                       reason=reason, url=url if host else None)

    # ── what the owner is told ───────────────────────────────────────────────

    def status(self, *, servers: Iterable[object] = ()) -> dict:
        """The coverage table: what is exchanged here, and what a child still holds itself."""
        try:
            problem = setting_problem(self._settings(SETTING, []))
        except Exception:
            problem = "the setting could not be read"
        rows = [{**binding.as_dict(), "available": self._quiet_value(name) is not None}
                for name, binding in sorted(self.bindings().items())]
        # A server refused for the keys it would hold is not running, so it holds none.
        uncovered, refused = [], []
        for server in sorted(servers, key=lambda server: str(getattr(server, "name", ""))):
            if getattr(server, "raw_credentials", None):
                row = {"server": str(getattr(server, "name", "")), "names": sorted(server.raw_credentials)}
                if getattr(server, "last_error", None) == RAW_REFUSED:
                    refused.append({**row, "allow_as": getattr(server, "owner_label", row["server"])})
                else:
                    uncovered.append(row)
        return {
            "setting": SETTING, "bindings": rows, **({"problem": problem} if problem else {}),
            "raw_child_keys": "refused" if self.strict() else "allowed",
            "uncovered_servers": uncovered, "refused_servers": refused,
            "never_exchanged": [
                "a key that signs the request (AWS SigV4, a service-account file, an SSH key)",
                "a key the service wants in the address or the body",
            ],
        }


# ── request parts ────────────────────────────────────────────────────────────


def _quiet(read: Callable[[], str | None]) -> str | None:
    try:
        value = read()
    except Exception:  # noqa: BLE001 - a key that cannot be read is no key
        return None
    return value.strip() if isinstance(value, str) and value.strip() else None


def _request_parts(args: Mapping[str, object]) -> tuple[str, str, dict[str, str], bytes]:
    method, url = args.get("method", "GET"), args.get("url")
    raw_headers, encoded = args.get("headers") or {}, args.get("body_b64") or ""
    if (set(args) - {"method", "url", "headers", "body_b64"} or not isinstance(method, str)
            or method.upper() not in METHODS or not isinstance(url, str)
            or not isinstance(raw_headers, Mapping) or len(raw_headers) > MAX_HEADERS
            or not isinstance(encoded, str)):
        raise BoundaryRefused("invalid_request")
    headers: dict[str, str] = {}
    seen: set[str] = set()
    for name, value in raw_headers.items():
        if (not isinstance(name, str) or not _HEADER_NAME.match(name) or not isinstance(value, str)
                or len(value) > MAX_HEADER_CHARS or not value.isascii()
                or re.search(r"[\r\n\x00]", value) or name.lower() in seen):
            raise BoundaryRefused("invalid_request")
        seen.add(name.lower())
        if name.lower() not in _TRANSPORT_HEADERS:
            headers[name] = value
    if len(encoded) > MAX_REQUEST_BYTES * 2:
        raise BoundaryRefused("request_too_large")
    try:
        body = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise BoundaryRefused("invalid_request") from None
    if len(body) > MAX_REQUEST_BYTES:
        raise BoundaryRefused("request_too_large")
    return method.upper(), url, headers, body


def _host_for_ledger(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()[:253]
    except ValueError:
        return ""


def _basic_plain(value: str) -> str:
    """``Basic <base64>`` as the text it stands for, so what it hides is checked too."""
    scheme, _, rest = value.partition(" ")
    if scheme.lower() == "basic":
        try:
            return base64.b64decode(rest.strip(), validate=True).decode("utf-8")
        except (binascii.Error, ValueError):
            raise BoundaryRefused("invalid_request") from None
    return value


def _placed_header(headers: dict[str, str], header: str, token: str) -> Callable[[str], str]:
    """How the bound header is written once the key takes the token's place.

    The token stands alone, after one of the usual scheme words, or as either half of a
    ``Basic`` pair. Anything else around it is text the child chose, which the key must not
    be glued to."""
    value = next(text for name, text in headers.items() if name.lower() == header.lower()).strip()
    if value == token:
        return lambda key: key
    scheme, _, rest = value.partition(" ")
    if scheme.lower() in _SCHEMES and rest.strip() == token:
        return lambda key: f"{scheme} {key}"
    if scheme.lower() == "basic":
        user, colon, word = _basic_plain(value).partition(":")
        if colon and token in (user, word):
            def basic(key: str) -> str:
                pair = f"{key if user == token else user}:{key if word == token else word}"
                return "Basic " + base64.b64encode(pair.encode("utf-8")).decode("ascii")
            return basic
    raise BoundaryRefused("token_misplaced")


def _boundary_client():
    from agents.core.http_client import RequiredEgressHTTPClient, _address_mode, _host_of

    class BoundaryHTTPClient(RequiredEgressHTTPClient):
        """The pinned client for owner-bound origins: a literal address of this machine or
        network is dialled as one, a name is resolved to public addresses only."""

        def _manifest_mode(self, url: str) -> str:
            return _address_mode(_host_of(url))

    return BoundaryHTTPClient


# ── the child's half ─────────────────────────────────────────────────────────

_CHILD = '''
import os as _nerva_os
_nerva_os.environ.update(@ENV@)


def _nerva_boundary():
    import base64, email.message, io, urllib.error, urllib.request, urllib.response

    def jarvis_http_request(method, url, headers=None, body=None):
        """Send one request through the hub, which puts the real key in the token's place."""
        if isinstance(body, str):
            body = body.encode("utf-8")
        answer = jarvis_tool_call(@TOOL@, {
            "method": str(method), "url": str(url),
            "headers": {str(k): str(v) for k, v in dict(headers or {}).items()},
            "body_b64": base64.b64encode(body or b"").decode("ascii")})
        if answer.get("ok"):
            answer["body"] = base64.b64decode(answer.pop("body_b64"))
        return answer

    class BoundaryHandler(urllib.request.BaseHandler):
        handler_order = 100

        def http_open(self, request):
            data = request.data
            if data is not None and not isinstance(data, (bytes, bytearray)):
                data = data.read() if hasattr(data, "read") else b"".join(data)
            headers = dict(request.unredirected_hdrs)
            headers.update(request.headers)
            if data is not None and not request.has_header("Content-type"):
                headers["Content-type"] = "application/x-www-form-urlencoded"
            answer = jarvis_http_request(request.get_method(), request.full_url, headers, data)
            if not answer.get("ok"):
                raise urllib.error.URLError("the hub refused this request: %s" % answer.get("reason"))
            message = email.message.Message()
            for name, value in answer["headers"]:
                message[name] = value
            response = urllib.response.addinfourl(
                io.BytesIO(answer["body"]), message, request.full_url, answer["status"])
            response.msg = ""
            return response

        https_open = http_open

    urllib.request.install_opener(urllib.request.build_opener(BoundaryHandler))
    return jarvis_http_request


jarvis_http_request = _nerva_boundary()
'''


def child_source(lease: CredentialLease | None) -> str:
    """What the host puts in front of a run's own code: the tokens, and the way out."""
    if lease is None or not lease.env:
        return ""
    return _CHILD.replace("@ENV@", repr(lease.env)).replace("@TOOL@", repr(TOOL))


__all__ = ["PLUGIN", "RAW_REFUSED", "RAW_SERVERS_SETTING", "SETTING", "STRICT_SETTING", "TOOL", "Binding",
           "BoundaryRefused", "CredentialBoundary", "CredentialLease", "carries_credential", "child_source",
           "argument_keys", "credential_named", "holds_key", "holds_known_value",
           "parse_binding", "parse_bindings", "setting_problem"]
