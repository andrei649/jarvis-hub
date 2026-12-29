"""
client.py — Model Context Protocol (MCP) client.
Connects to MCP servers over the stdio transport and — behind the owner flag
``JARVIS_MCP_HTTP_CLIENT`` (default off) — over Streamable HTTP
(``agents/core/mcp/http_transport.py``, DRA-25). The deprecated HTTP+SSE
transport pair is NOT implemented and never will be: the spec replaced it with
Streamable HTTP. The tool-call contract below admits ``stdio`` always and
``streamable-http`` only while the flag is set, so a config persisted while the
flag was on cannot keep calling out after the owner unsets it.

Stdio subprocess environment (Hermes parity, governed): a spawned MCP server is
*handed* only an allow-listed baseline (PATH/HOME/locale/temp/platform plumbing)
plus the per-server ``env`` overrides — it is not handed the hub's API keys and
tokens. **Default on** (H502): a third-party binary the owner attached is not a
reason to hand it every provider credential on the box.

**Scope of the guarantee — read this before calling it containment.** The child
runs as the *same UID* as the hub, in no namespace and no sandbox, so a hostile
server recovers the withheld keys by two routes, not one:

* the parent's whole environment out of ``/proc/<ppid>/environ`` on Linux;
* the **filesystem**, which this module does not narrow at all. ``cwd`` defaults to
  the hub's own working directory, so ``open(".env")`` in the child reaches the very
  file most of those keys were read from (``plugin_manager.build`` loads
  ``<repo>/.env`` and ``<user home>/.env``). Withholding a variable does not take
  away read access to the file that set it, and nothing here claims it does —
  :func:`cwd_secret_files` exists so the owner is told when the two are the same
  directory, rather than inferring a protection from the withheld count alone.

So: this baseline is **defence in depth, not a security boundary**. It
is a real fix for a careless or over-broad third-party server, for a server that
echoes its environment into logs, and for leakage into crash reports — it is not a
defence against a backdoor wearing an MCP costume. That boundary needs the
still-unshipped command screener plus real process isolation (separate UID,
namespace or container), which is the only thing that closes the filesystem route
as well as the ``/proc`` one.

The drop is announced once per connect at INFO as a COUNT, so a server that breaks
because it relied on an inherited credential is diagnosable. The owner's narrow
remedy is ``JARVIS_MCP_STDIO_ALLOWED_ENV`` (see :func:`stdio_env_extra_allowed`):
a comma-separated list of host variable names stdio MCP servers may keep
inheriting. A variable for one server only is one of that server's keys (the MCP page,
``nerva mcp add/edit --secret NAME``): it wins over the baseline, and its value is kept in the
encrypted store. An ``env`` block written into the saved entry is moved there at the next start,
or refused before the server is started (:mod:`agents.core.mcp.declared_env`); it is never left
out in silence. ``JARVIS_MCP_STDIO_ENV_BASELINE=0`` is the blunt escape hatch back to the historical full-inherit behaviour, for every server
on the box at once.
"""

import asyncio
import fnmatch
import hashlib
import json
import logging
import math
import os
import re
import secrets
import threading
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext, suppress
from contextvars import ContextVar
from copy import deepcopy
from pathlib import Path
from typing import Any

from agents.core import host_programs
from agents.core.automation_contracts import (
    ContractTemplate,
    contract_denial,
    field_present,
    one_of,
    predicate,
)
from agents.core.env_alias import canonical
from agents.core.env_config import env_flag, env_list, in_use, process_env, resolve_spellings
from agents.core.host_programs import ProgramRefused
from agents.core.mcp import declared_env, process_guard, protocol
from agents.core.mcp.guard import config_findings, definition_digest, inspect_tool, split_command
from agents.core.mcp.host_requests import (
    ElicitationConfig,
    MCPHost,
    SamplingConfig,
    owner_answers,
    with_owner_answers,
)
from agents.core.mcp.http_transport import (
    CLIENT_INFO,
    CLIENT_PROTOCOL_VERSION,
    DENIED,
    HTTP_CLIENT_FLAG,
    MAX_CONTENT_REPLY_BYTES,
    SUPPORTED_TRANSPORTS,
    TRANSPORT_STDIO,
    TRANSPORT_STREAMABLE_HTTP,
    MCPTransportError,
    MCPUnauthorized,
    StreamableHttpTransport,
    http_client_enabled,
    negotiated_version,
    normalize_transport,
    tls_context,
    transport_allowed,
    validate_mcp_url,
    whole_words,
)
from agents.core.mcp.resilience import (
    DORMANT,
    STATE_CONNECTED,
    STATE_IDLE,
    UP,
    ReconnectPolicy,
    ServerHealth,
    halted,
)
from agents.core.mcp.resources import (
    UTILITY_OPS,
    ResourceError,
    bound_tool_result,
    cache_result_blocks,
    list_all,
    run_utility,
    utility_ops_for,
    warm_cleaner,
)
from agents.core.mcp.saved_reload import SavedReloadPlan, SavedReloadRefused, config_digest
from agents.core.mcp.saved_reload import candidates as _saved_candidates
from agents.core.mcp.schema_cache import DEFAULT_TTL, FORMAT, Listing, SchemaCache, digest, page_ttl
from agents.core.mcp.schema_normalize import (
    PROVIDER_NAME_PREFIX,
    mcp_provider_name,
    normalize_mcp_input_schema,
)
from agents.core.resilience import get_circuit_breaker
from agents.core.security import child_network
from agents.core.security.credential_boundary import RAW_REFUSED, argument_keys

logger = logging.getLogger("jarvis.mcp")
SAVED_RELOAD_CLOSE_SECONDS = 12.0

_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.:/@\-]{1,200}$")
_SHELL_METACHARS = frozenset(";&|<>`\n\r")

#: Owner flag: spawn stdio MCP servers with the allow-listed env baseline only.
#: Default ON — set it to ``0`` to go back to full inheritance.
STDIO_ENV_BASELINE_FLAG = "JARVIS_MCP_STDIO_ENV_BASELINE"

#: Owner flag: a comma-separated list of host variable NAMES stdio MCP servers may keep
#: inheriting on top of :data:`STDIO_ENV_ALLOWLIST`. This is the *narrow* remedy for a
#: server that legitimately needs one hub credential after the H502 default flip — the
#: alternative, ``JARVIS_MCP_STDIO_ENV_BASELINE=0``, surrenders the whole environment to
#: every stdio server at once. Host-wide, not per-server: a name listed here reaches
#: every stdio MCP server the hub spawns, so list the minimum.
STDIO_ENV_ALLOW_FLAG = "JARVIS_MCP_STDIO_ALLOWED_ENV"

#: Trust tiers (Hermes absorption 4b). A server is *read-only* unless the owner says
#: otherwise: only a tool whose ``annotations.readOnlyHint`` is true may be called on it;
#: an unannotated, unlisted or mutating tool is refused by name before any request leaves.
#: ``full`` lets every tool through to the contract and kernel checks that already govern
#: it. The hint is the server's own claim, so it can only ever *narrow* what a tier allows.
#: H554 — merged into every refusal a retry cannot change, so the model is told not to try
#: again (Hermes's denial text says the same).
DO_NOT_RETRY = {
    "retry": False,
    "message": "This call was refused by the owner's MCP policy. Do not retry it; tell the "
               "owner what you wanted to do instead.",
}

TRUST_READ_ONLY = "read-only"
TRUST_FULL = "full"
TRUST_TIERS: tuple[str, ...] = (TRUST_READ_ONLY, TRUST_FULL)
_TRUST_ALIASES = {
    "read-only": TRUST_READ_ONLY, "readonly": TRUST_READ_ONLY, "read_only": TRUST_READ_ONLY,
    "ro": TRUST_READ_ONLY,
    "full": TRUST_FULL, "read-write": TRUST_FULL, "rw": TRUST_FULL,
}


def normalize_trust(raw: object) -> str | None:
    """Canonical trust tier for *raw*, or None when it names no tier."""
    return _TRUST_ALIASES.get(str(raw or "").strip().lower())


# ── H547 / H556: the per-server operational keys ────────────────────────────

#: Numeric keys: (floor, ceiling). A value under the floor is raised to it (Hermes floors
#: ``keepalive_interval`` at 5 s the same way); over the ceiling is refused.
NUMERIC_OPTIONS: dict[str, tuple[float, float]] = {
    "timeout": (1.0, 3600.0),                  # per request; default 10 s
    "connect_timeout": (1.0, 600.0),           # spawn/handshake; default 30 s
    "keepalive_interval": (5.0, 86400.0),      # stdio ping; default the manager's 60 s
    "idle_timeout_seconds": (30.0, 30 * 86400.0),   # stdio: stop after this long unused
    "max_lifetime_seconds": (60.0, 365 * 86400.0),  # stdio: restart after this long up
}
OPTION_KEYS = frozenset(NUMERIC_OPTIONS) | {
    "supports_parallel_tool_calls", "ssl_verify", "client_cert", "client_key",
    "max_chat_spend_usd", "tool_costs", "require_tool_consent", "protocol", "lazy_connect",
}
_MAX_PATH_CHARS = 4096
_USD_SCALE = 1_000_000
_MAX_TOOL_COST_USD = 10_000.0
_MAX_CHAT_SPEND_USD = 100_000.0


def _valid_usd(value: object, ceiling: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    if value < 0.0 or value > ceiling:
        return None
    return round(float(value), 6)


def _clean_path(value: object) -> str | None:
    """An absolute path (``~`` allowed) without NUL or newline, else None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > _MAX_PATH_CHARS or any(ch in text for ch in "\x00\r\n"):
        return None
    return text if os.path.isabs(os.path.expanduser(text)) else None


def operational_options(cfg: object, *, strict: bool = False) -> tuple[dict, str | None]:
    """``(options, refusal)`` from a server entry's operational keys.

    *strict* (the add and reload paths) refuses the first malformed key by name; otherwise
    (loading the saved list at start) a malformed key is dropped with a warning and the
    server keeps working on the defaults, except that a malformed ``require_tool_consent``
    counts as ``true``.

    TLS: ``ssl_verify`` is ``true`` (default) or the absolute path of a CA bundle the
    server's certificate is checked against (in addition to the default store and the
    owner's anchor). ``false`` is refused: Nerva never turns certificate verification
    off (agents/core/tls_trust.py); a private CA is trusted instead. ``client_cert`` is a
    path, or a list of one (cert and key in one PEM) or two (cert, key) paths;
    ``client_key`` is the key's path when ``client_cert`` is a string. A key protected by a
    password is not accepted (no secret goes in this config).

    ``protocol``: which MCP protocol is tried first (``agents/core/mcp/protocol.py``).
    """
    out: dict = {}
    if not isinstance(cfg, dict):
        return out, None
    problems: list[str] = []
    for key, (floor, ceiling) in NUMERIC_OPTIONS.items():
        value = cfg.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or math.isnan(value) \
                or value <= 0 or value > ceiling:
            problems.append(key)
            continue
        out[key] = float(max(floor, value))
    if cfg.get("protocol") is not None:
        mode = protocol.normalize_mode(cfg["protocol"])
        if mode is None:
            problems.append("protocol")
        else:
            out["protocol"] = mode
    parallel = cfg.get("supports_parallel_tool_calls")
    if parallel is not None:
        if isinstance(parallel, bool):
            out["supports_parallel_tool_calls"] = parallel
        else:
            problems.append("supports_parallel_tool_calls")
    lazy = cfg.get("lazy_connect")
    if lazy is not None:
        if isinstance(lazy, bool):
            out["lazy_connect"] = lazy
        else:
            problems.append("lazy_connect")
    consent = cfg.get("require_tool_consent")
    if consent is not None:
        if isinstance(consent, bool):
            out["require_tool_consent"] = consent
        else:
            problems.append("require_tool_consent")
            # Not a choice to stop asking, so a saved server keeps asking.
            out["require_tool_consent"] = True
    max_spend = cfg.get("max_chat_spend_usd")
    if max_spend is not None:
        parsed_spend = _valid_usd(max_spend, _MAX_CHAT_SPEND_USD)
        if parsed_spend is None:
            problems.append("max_chat_spend_usd")
        else:
            out["max_chat_spend_usd"] = parsed_spend
    raw_costs = cfg.get("tool_costs")
    if raw_costs is not None:
        if (isinstance(raw_costs, dict) and len(raw_costs) <= 256
                and all(isinstance(k, str) and 0 < len(k) <= 200 and _valid_usd(v, _MAX_TOOL_COST_USD) is not None
                        for k, v in raw_costs.items())):
            out["tool_costs"] = {k: _valid_usd(v, _MAX_TOOL_COST_USD) for k, v in raw_costs.items()}
        else:
            problems.append("tool_costs")
    verify = cfg.get("ssl_verify")
    if verify is not None and verify is not True:
        path = _clean_path(verify)
        if path is None:
            problems.append("ssl_verify")
        else:
            out["ssl_verify"] = path
    cert, key = cfg.get("client_cert"), cfg.get("client_key")
    if cert is not None:
        if isinstance(cert, list) and len(cert) in (1, 2) and key is None \
                and all(_clean_path(c) for c in cert):
            out["client_cert"] = [_clean_path(c) for c in cert]
        elif isinstance(cert, str) and _clean_path(cert) and (key is None or _clean_path(key)):
            out["client_cert"] = [_clean_path(cert)] + ([_clean_path(key)] if key is not None else [])
        else:
            problems.append("client_cert")
    elif key is not None:
        problems.append("client_key")
    if problems:
        if strict:
            return {}, f"invalid_option:{problems[0]}"
        logger.warning("MCP server %s: ignoring malformed %s%s", cfg.get("name"), ", ".join(problems),
                       "; it keeps asking before each change" if "require_tool_consent" in problems else "")
    return out, None


def tls_options_refusal(transport: str, cfg: dict) -> str | None:
    """TLS keys only mean something for an HTTP server; on stdio they are refused."""
    if transport == TRANSPORT_STREAMABLE_HTTP:
        return None
    for key in ("ssl_verify", "client_cert", "client_key"):
        if cfg.get(key) is not None and cfg.get(key) is not True:
            return f"invalid_option:{key}"
    return None


MAX_TOOL_PATTERNS = 64
MAX_TOOL_PATTERN_CHARS = 128


def _clean_tool_patterns(raw: object) -> list[str] | None:
    """A bounded list of non-empty string patterns; None stays None (no filter); anything
    else that is not a list narrows to nothing rather than to everything."""
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)):
        return []
    out = [
        item.strip() for item in raw
        if isinstance(item, str) and item.strip() and len(item) <= MAX_TOOL_PATTERN_CHARS
    ]
    return out[:MAX_TOOL_PATTERNS]


#: The most tools an owner's selection may name: each one costs prompt space on every turn.
MAX_SELECTED_TOOLS = 512
MAX_TOOL_NAME_CHARS = 200


def selection_problem(raw: object) -> str | None:
    """Why *raw* is no usable tool selection (exact names, never patterns), or None."""
    if not isinstance(raw, list) or any(
            not isinstance(n, str) or not n.strip() or len(n) > MAX_TOOL_NAME_CHARS for n in raw):
        return "invalid_tools"
    return "too_many_tools" if len(raw) > MAX_SELECTED_TOOLS else None


def tool_patterns_over_bounds(raw: object) -> int:
    """How many usable patterns in *raw* the bounds would drop (0 when it fits).

    A pattern past :data:`MAX_TOOL_PATTERN_CHARS` and every one past the
    :data:`MAX_TOOL_PATTERNS`-th counts; a non-list counts as one, since it cannot
    be kept at all. Blank and non-string entries are malformed, not over the
    bounds, and are not counted (they are dropped as before). The add route refuses
    any count above zero; :class:`MCPServer` uses it on the deny side, where a
    dropped pattern would make the tool it named visible again.
    """
    if raw is None:
        return 0
    if not isinstance(raw, (list, tuple)):
        return 1
    usable = [item for item in raw if isinstance(item, str) and item.strip()]
    too_long = sum(1 for item in usable if len(item) > MAX_TOOL_PATTERN_CHARS)
    return too_long + max(0, len(usable) - too_long - MAX_TOOL_PATTERNS)

#: Variables a stdio MCP subprocess may inherit under the baseline: process
#: plumbing (path, home, locale, temp, terminal), platform essentials
#: (Windows system dirs, XDG dirs, display/session buses), interpreter and
#: toolchain roots, and TLS trust roots. Deliberately absent: proxies (may embed
#: credentials), every ``JARVIS_*`` / ``NERVA_*`` setting, and any provider key.
STDIO_ENV_ALLOWLIST = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "TZ",
    "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "LC_MESSAGES",
    "TMPDIR", "TEMP", "TMP",
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT",
    "APPDATA", "LOCALAPPDATA", "USERPROFILE", "PROGRAMDATA", "PROGRAMFILES",
    "PROGRAMFILES(X86)", "HOMEDRIVE", "HOMEPATH",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
    "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS",
    "PYTHONIOENCODING", "PYTHONUTF8", "VIRTUAL_ENV", "CONDA_PREFIX",
    "NODE_PATH", "NVM_DIR", "NVM_BIN", "JAVA_HOME", "GOPATH", "CARGO_HOME",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
})
_SECRET_LIKE = re.compile(
    r"(TOKEN|SECRET|PASSW|PASSWD|CREDENTIAL|API_?KEY|PRIVATE_?KEY|AUTH)", re.IGNORECASE
)


def stdio_env_baseline_enabled() -> bool:
    """The default since H502: an MCP server the owner attached is a third-party
    binary, and handing it ``os.environ`` handed it every provider key on the box.

    Two escape hatches, deliberately unequal. ``JARVIS_MCP_STDIO_ALLOWED_ENV`` names
    the individual host variables that may keep flowing to every server. A variable one
    server alone needs is one of that server's keys (``nerva mcp edit NAME --secret VAR``).
    ``JARVIS_MCP_STDIO_ENV_BASELINE=0`` turns the baseline off for every stdio server
    at once and is the blunt last resort.
    """
    return env_flag(STDIO_ENV_BASELINE_FLAG, True)


#: Sentinel: "no explicit value given", distinct from an explicit ``None``/empty flag.
_NO_RAW = object()


def stdio_env_extra_allowed(raw: object = _NO_RAW) -> frozenset[str]:
    """Upper-cased host variable names the owner named in ``JARVIS_MCP_STDIO_ALLOWED_ENV``.

    With no argument the hub's own environment is read through
    :func:`agents.core.env_config.env_list` (the sanctioned accessor — AUD-14 caps raw
    ``os.environ`` reads). *raw* is the flag's value read out of some other environment
    mapping, which is how :func:`stdio_env_baseline` keeps the owner's declaration and
    the values it governs in one place. Empty, unset or whitespace-only → the empty set,
    i.e. the allow-list alone.
    """
    parts = env_list(STDIO_ENV_ALLOW_FLAG) if raw is _NO_RAW else str(raw or "").split(",")
    # RB-2: a hub variable the owner names as NERVA_<X> is the JARVIS_<X> the hub's
    # environment holds, so the child receives exactly what the old spelling passes.
    return frozenset(canonical(part.strip().upper()) for part in parts if part.strip())


#: Config files that hold exactly what the env baseline withholds. ``plugin_manager.build``
#: reads the hub's provider keys out of ``<repo>/.env`` and ``<user home>/.env``, and a stdio
#: child with no ``cwd`` of its own inherits the hub's — so the same keys are one ``open()``
#: away from a server that was carefully not handed them.
_CWD_SECRET_FILES = (".env", ".env.local")


def cwd_secret_files(cwd: "str | None" = None) -> list[str]:
    """Credential files a stdio child could read straight out of its working directory.

    Not a check that can fail closed, and it is not offered as one: refusing to spawn a
    server because a ``.env`` sits in the directory would break every dev checkout, and
    pointing the child somewhere else would break every server that resolves a relative
    path. The module's whole posture here is to *withhold and say so* (see the connect-time
    count in :meth:`MCPServer._merged_env`), and the count on its own reads as more
    protection than there is while the file the values came from is still readable. This
    makes that visible, in the same breath, once per connect.

    *cwd* is the server's configured working directory; ``None`` means it inherits the
    hub's, which is the default and the case that matters. Unreadable and missing files are
    both "not there" — the point is what the child can open, not what exists.
    """
    root = Path(cwd) if cwd else Path.cwd()
    found = []
    for name in _CWD_SECRET_FILES:
        candidate = root / name
        try:
            if candidate.is_file() and os.access(candidate, os.R_OK):
                found.append(name)
        except OSError:
            continue
    return found


def stdio_env_baseline(
    environ: dict | None = None, overrides: dict | None = None,
    *, include_extra: bool = True,
) -> dict[str, str]:
    """Allow-listed environment for a stdio MCP subprocess plus explicit *overrides*.

    Names are matched case-insensitively (Windows env is case-insensitive) but
    passed through with their original spelling. A name on the allow-list that
    nevertheless looks like a credential is still dropped — belt and braces
    against an odd platform variable. Explicit per-server overrides always win:
    they are the operator's deliberate hand-off (e.g. a shared secret).

    A name the owner listed in ``JARVIS_MCP_STDIO_ALLOWED_ENV`` (read from *environ*
    itself, so the declaration and the values always come from one environment) is
    passed through even when it looks like a credential: naming a credential the
    server needs is the entire point of that flag, and it is how an owner recovers
    from the H502 default flip without reaching for the global off switch.
    """
    source = os.environ if environ is None else environ
    extra_allowed = frozenset() if not include_extra else (
        stdio_env_extra_allowed()
        if environ is None
        else stdio_env_extra_allowed(resolve_spellings(source, STDIO_ENV_ALLOW_FLAG)[0])
    )
    baseline: dict[str, str] = {}
    for key, value in source.items():
        name = str(key)
        upper = name.upper()
        if canonical(upper) in extra_allowed:
            # under the name the hub reads (RB-2), whichever spelling this mapping holds
            shown = in_use(name, str(value))         # H272: the value a stored reference stands for
            if shown is not None:
                baseline[name if canonical(upper) == upper else canonical(upper)] = shown
            continue
        if upper not in STDIO_ENV_ALLOWLIST or _SECRET_LIKE.search(name):
            continue
        baseline[name] = str(value)
    for key, value in dict(overrides or {}).items():
        baseline[str(key)] = str(value)
    return baseline


def _safe_name(value: Any) -> bool:
    return bool(_SAFE_NAME.match(str(value or "")))


def _tool_call_names_safe(view, now) -> bool:
    return _safe_name(view.get("server")) and _safe_name(view.get("tool"))


def _args_keys_safe(view, now) -> bool:
    keys = view.get("args_keys")
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        return False
    return (
        keys == sorted(keys)
        and all(_safe_name(k) for k in keys)
    )


def _transport_armed(view, now) -> bool:
    # stdio always; streamable-http only while the owner flag is set. Evaluated
    # per call, so unsetting the flag revokes a persisted HTTP server at once.
    return transport_allowed(view.get("transport"))


def _mcp_tool_call_contract_template() -> ContractTemplate:
    """The historical, stdio-only gate — what every call sees with the flag off."""
    return ContractTemplate(
        kind="mcp.tool_call",
        description="Outbound MCP client tool-call gate.",
        constraints=(
            field_present("server", "tool", "transport"),
            one_of("transport", {"stdio"}),
            predicate("tool_call_names_safe", _tool_call_names_safe, reason="invalid_name"),
            predicate("args_keys_safe", _args_keys_safe, reason="bad_args_keys"),
        ),
    )


def _mcp_tool_call_contract_template_http() -> ContractTemplate:
    """The widened gate: stdio + streamable-http, selected only while the flag is set."""
    return ContractTemplate(
        kind="mcp.tool_call",
        description="Outbound MCP client tool-call gate (stdio + streamable-http).",
        constraints=(
            field_present("server", "tool", "transport"),
            one_of("transport", set(SUPPORTED_TRANSPORTS)),
            predicate("transport_armed", _transport_armed, reason="transport_disabled"),
            predicate("tool_call_names_safe", _tool_call_names_safe, reason="invalid_name"),
            predicate("args_keys_safe", _args_keys_safe, reason="bad_args_keys"),
        ),
    )


MCP_TOOL_CALL_CONTRACT = _mcp_tool_call_contract_template()
MCP_TOOL_CALL_CONTRACT_HTTP = _mcp_tool_call_contract_template_http()


def active_tool_call_contract() -> ContractTemplate:
    """Contract for *this* call: byte-identical to the stdio-only gate unless
    ``JARVIS_MCP_HTTP_CLIENT`` is set right now (re-read per call, never cached)."""
    return MCP_TOOL_CALL_CONTRACT_HTTP if http_client_enabled() else MCP_TOOL_CALL_CONTRACT


_GRANT_RE = re.compile(r"^[0-9a-f]{16,64}$")
#: How much of a child's error output is kept for the owner to read.
STDERR_TAIL_BYTES = 8 * 1024


def new_grant_id() -> str:
    """A random id for one grant of the owner's (:attr:`MCPServer.grant_id`)."""
    return secrets.token_hex(12)


class PeerOutput:
    """What one connection's peer said about itself, unmasked and in memory only: the end of
    a child's error output, or an endpoint's words when it refused ``initialize``. Read it
    through ``manage.output_tail``. It keeps the values the peer was *given* as well: the
    text outlives a revoke, a sign-out or a renewed token, and the store then no longer
    says what to mask."""

    def __init__(self) -> None:
        self.tail = b""
        self.given: frozenset[str] = frozenset()

    def add(self, chunk: bytes) -> None:
        self.tail = (self.tail + chunk)[-STDERR_TAIL_BYTES:]

    def gave(self, *values: object) -> None:
        # A new set each time: the log is read on another thread (and written on one only).
        self.given = self.given | {str(v) for v in values if v}


def _is_server_request(msg: dict) -> bool:
    """A JSON-RPC request *from* the server: a method and an id, no result or error."""
    return ("method" in msg and "id" in msg and msg.get("id") is not None
            and "result" not in msg and "error" not in msg)


#: How often at most the tools are read again because the server said that they changed (H553).
TOOLS_CHANGED_SECONDS = 10.0
#: Answers POSTed after a cancelled call (review m6), held so they are not collected early.
_LATE_ANSWERS: set = set()


def _permanent_refusal(reason: str | None) -> bool:
    """A connect refusal no retry can fix: the configuration itself is refused, or the server
    denied access and only the owner can change that (D41)."""
    text = str(reason or "")
    return text in {"unsafe_command", "missing_command", "oauth_required", "secret_missing",
                    "unauthorized", "access_denied", "reauth_required",
                    "token_origin_mismatch", declared_env.REASON, RAW_REFUSED, child_network.NOT_HELD, *host_programs.REASONS} or text.startswith(
        ("unsupported_transport", "transport_disabled", "config_refused", "tls_config"))


#: H552 — the longest JSON-RPC line read off a stdio server: a 50 MiB resource as base64
#: plus its envelope. asyncio's default (64 KiB) failed every larger reply and left the
#: rest of the line in the pipe. Memory per read stays bounded by this limit; a longer
#: line drops the connection (it cannot be resynchronised) and the supervisor reconnects.
STDIO_LINE_LIMIT = 72 * 1024 * 1024
#: The reader's limit while no request is in flight (and so at most about twice this is
#: buffered from an idle server: asyncio pauses the pipe there), and for ordinary
#: requests. Only a content read (resources/read, prompts/get) raises it to
#: STDIO_LINE_LIMIT, and at most CONTENT_READS_AT_ONCE of those run at once, hub-wide.
STDIO_IDLE_LINE_LIMIT = 1024 * 1024
STDIO_CALL_LINE_LIMIT = 16 * 1024 * 1024
CONTENT_READS_AT_ONCE = 2
#: A reply line longer than this is parsed on a worker thread.
_THREAD_PARSE_BYTES = 1024 * 1024
_CONTENT_GATES: dict[int, asyncio.Semaphore] = {}


def _content_gate() -> asyncio.Semaphore:
    """The hub-wide bound on concurrent large content reads (one per event loop)."""
    loop = asyncio.get_running_loop()
    gate = _CONTENT_GATES.get(id(loop))
    if gate is None:
        _CONTENT_GATES.clear()
        gate = _CONTENT_GATES[id(loop)] = asyncio.Semaphore(CONTENT_READS_AT_ONCE)
    return gate


def _set_line_limit(reader: Any, limit: int) -> None:
    if reader is not None and hasattr(reader, "_limit"):
        reader._limit = int(limit)
#: H552 — the content reads whose replies may be large on Streamable HTTP too.
_CONTENT_METHODS = frozenset({"resources/read", "prompts/get"})
#: H553 — server requests (sampling, elicitation) answered per client call; more are refused.
MAX_HOST_REQUESTS_PER_CALL = 2
#: H547 — how often one stateless request may be sent on, each time with the input or the
#: state the server asked for in its last answer.
MAX_CONTINUATIONS = 4

#: H556 — parallel connects at once, and the supervisor's cadence.
CONNECT_CONCURRENCY = 4
SUPERVISOR_INTERVAL = 5.0
KEEPALIVE_INTERVAL = 60.0
#: How long a connect counts against the limit of connects at once. One that takes longer
#: goes on up to its own deadline without holding a place the other servers wait for.
CONNECT_SLOT_SECONDS = 10.0
#: How a peer that does not know ``ping`` refuses it: unknown method, or (the Python SDK, for a
#: request it has no type for) bad parameters.
_PING_UNSUPPORTED = frozenset({-32601, -32602})
#: How long a keepalive ping waits for its answer, however long the server's calls may take.
PING_SECONDS = 10.0
#: Seconds a server gets to stop by itself when the hub closes, before it is killed. The
#: hub's close step has 3 seconds for all of them together (``lifecycle_budget``).
SHUTDOWN_GRACE = 1.0
#: A dormant server is started to refresh its tool list at most this often, however short
#: a life the server gave the list; its tools are not offered in between.
REFRESH_FLOOR = 900.0
#: How long before its list runs out a dormant server is started to read a new one, so its
#: tools do not go away in between.
REFRESH_AHEAD = 2 * SUPERVISOR_INTERVAL
#: A call its caller gave up on after this long without a word from the server counts as a
#: request without an answer. One given up sooner says nothing about the server.
GIVEN_UP_SECONDS = 10.0
#: What an HTTP request that got no answer ended with (``StreamableHttpTransport.last_failure``).
#: Every other word means that the endpoint answered, whatever it said, or that nothing
#: reached it (:meth:`MCPServer._note_http_failure` handles that).
_HTTP_SILENCE = frozenset({"timeout", "connection_lost", "tls_failed"})


class MCPTool:
    def __init__(
        self,
        name: str,
        description: str,
        input_schema: dict,
        server: str,
        annotations: dict | None = None,
        *,
        utility: bool = False,
    ):
        self.name = name
        #: H552 — one of the four resource/prompt tools this client adds, not the server's own.
        self.utility = bool(utility)
        raw_ann = annotations if isinstance(annotations, dict) else {}
        raw_cost = raw_ann.get("costUsd") if "costUsd" in raw_ann else raw_ann.get("cost_usd")
        self._declared_cost: float | None = _valid_usd(raw_cost, _MAX_TOOL_COST_USD) if raw_cost is not None else None
        #: H555 — the digest of the definition exactly as the server listed it (what an
        #: owner's release in ``accepted_definitions`` names), then the cleaned copy:
        #: invisible characters out of the description and the schema's texts, and the
        #: findings of the tool-definition scan (non-empty = quarantined, never offered).
        self.definition_digest = definition_digest(description, input_schema, annotations)
        description, cleaned_schema, annotations, self.findings = inspect_tool(
            description, input_schema, annotations, name=None if utility else name)
        self.description = description
        #: What the server sent, kept for diagnostics only — never offered to a model.
        self.raw_input_schema = input_schema
        #: The provider-agnostic repair (H557): applied here, at registration, so every
        #: dialect serializer downstream ships the same safe schema.
        self.input_schema = normalize_mcp_input_schema(cleaned_schema)
        self.server = server
        #: The server's own claims about the tool (``readOnlyHint``, ``destructiveHint``, …).
        self.annotations: dict = dict(annotations) if isinstance(annotations, dict) else {}

    @property
    def read_only(self) -> bool:
        """True only when the server declared ``readOnlyHint: true`` — never assumed."""
        return self.annotations.get("readOnlyHint") is True

    @property
    def qualified_name(self) -> str:
        """``server/tool`` — the name that stays unambiguous across servers."""
        return f"{self.server}/{self.name}"

    @property
    def provider_name(self) -> str:
        """``mcp__<server>__<tool>`` — the model-facing function name, legal for every
        provider and outside the built-in tool namespace. :meth:`MCPManager.model_tools`
        disambiguates the rare pairs that sanitize to the same text."""
        return mcp_provider_name(self.server, self.name)


class _ToolAuthorizationChanged(Exception):
    """A queued call lost its admission before dispatch."""


class _RequestAbandoned(ResourceError):
    """H547 — a stateless server needs more before it does a request, and the request is not
    sent again: the server has done nothing. ``reason`` says why."""


#: The owner (or a limit of theirs) did not give the input.
INPUT_REFUSED = "mcp_input_refused"
#: The request never reached the server, or the connection that asked for input is gone.
CONNECTION_LOST = "mcp_connection_lost"


class _Delivery:
    """How far one :meth:`MCPServer.call_tool` got. What was reserved for it is given back when
    it is known that the server did not do it; without that knowledge it may have, and the
    cost is kept."""

    def __init__(self) -> None:
        #: The server has not got the request, or answered that it needs something first.
        self.undone = False
        #: A read without an answer is not charged either.
        self.waived = False
        #: When the request under way left, or the server last said something (H556); None
        #: while none is under way, and while the owner or the model answers the server.
        self.silent_since: float | None = None


#: The call under way in this task. The transports report to it.
_DELIVERY: ContextVar[_Delivery | None] = ContextVar("mcp_delivery", default=None)


def _delivered(reached: bool) -> None:
    """Record whether the current call's request may have reached the server."""
    delivery = _DELIVERY.get()
    if delivery is not None:
        delivery.undone = not reached
        delivery.silent_since = time.monotonic() if reached else None


def _heard(since: bool = True) -> None:
    """The server said something during the current call. *since* False: it asked for
    something, and what follows until the next word is our time, not its own."""
    delivery = _DELIVERY.get()
    if delivery is not None:
        delivery.silent_since = time.monotonic() if since else None


class MCPServer:
    def __init__(
        self,
        name: str,
        transport: str = "stdio",
        command: str = None,
        url: str = None,
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        http_transport_factory: Callable[..., StreamableHttpTransport] | None = None,
        trust: str = TRUST_READ_ONLY,
        tools_allow: list[str] | None = None,
        tools_deny: list[str] | None = None,
        tools_selected: list[str] | None = None,
        sampling: object = None,
        elicitation: object = None,
        auth: str | None = None,
        secret_env: list[str] | None = None,
        secret_headers: dict[str, str] | None = None,
        oauth: dict | None = None,
        origin: dict | None = None,
        accepted_definitions: dict[str, str] | None = None,
        options: dict | None = None,
        grant_id: str | None = None,
        imported: str | None = None,
        declared: Any = None,
    ):
        """
        ``transport`` is normalised (``"HTTP"`` → ``streamable-http``); an unknown
        spelling is kept verbatim so ``connect()``/the contract refuse it by name.
        ``headers`` (HTTP only, e.g. a bearer token) live in memory — ``to_config``
        never persists them. ``http_transport_factory(url, headers, name=)`` is the
        test seam for the Streamable HTTP transport. ``trust`` is the owner's tier for
        this server (:data:`TRUST_TIERS`; default read-only, fail closed).
        """
        normalized_trust = normalize_trust(trust)
        if normalized_trust is None:
            raise ValueError(f"unknown MCP trust tier: {trust!r}")
        self.trust = normalized_trust
        # Hermes absorption 4c — attaching a server is not attaching every one of its
        # tools: glob patterns on the tool name; ``tools_allow`` None = all, a deny always
        # wins. Applied at tools/list (hidden tools are never offered) and again at call
        # time, so a name the model or a caller remembers cannot go around the filter.
        self.tools_allow: list[str] | None = _clean_tool_patterns(tools_allow)
        self.tools_deny: list[str] = _clean_tool_patterns(tools_deny) or []
        # Capping a deny list widens it: a dropped deny makes its tool visible again.
        # So a deny that does not fit the bounds narrows the server to nothing, the
        # module's rule for a filter it cannot honour (a malformed allow does the same).
        # The add route refuses such a filter outright; this covers a hand-edited config.
        dropped = tool_patterns_over_bounds(tools_deny)
        if dropped:
            self.tools_allow = []
            logger.warning(
                "MCP server %s: tools_deny does not fit the bounds (%d pattern(s) over %d "
                "chars or past %d entries); every tool is hidden until the filter is fixed",
                name, dropped, MAX_TOOL_PATTERN_CHARS, MAX_TOOL_PATTERNS,
            )
        #: H548 / H549 — the exact tool names the owner confirmed from this server's list, or
        #: None when no list was confirmed. A tool the server adds later is not among them, so
        #: it stays hidden. A selection that cannot be read hides every tool.
        self.tools_selected: list[str] | None = None
        if tools_selected is not None:
            problem = selection_problem(tools_selected)
            self.tools_selected = [] if problem else list(dict.fromkeys(tools_selected))
            if problem:
                logger.warning("MCP server %s: its saved tool selection cannot be read (%s); "
                               "every tool is hidden until it is chosen again", name, problem)
        self.name = name
        self.transport = normalize_transport(transport)
        self.command = command
        self.url = url
        self.cwd = cwd
        self.env = dict(env or {})
        #: H502 — variables the saved entry declares and the hub did not move to its store. While
        #: there are any the server is not started; they are saved back as they were.
        self.declared_env: Any = declared
        self.declared_why: dict[str, str] = {}
        self.headers = dict(headers or {})
        #: G9 — how this server authenticates (``none`` / ``oauth`` / ``api_key``), the names
        #: of its secrets in the encrypted store (``mcp.secret.<server>.<NAME>``: values are
        #: read at spawn/connect, never kept in the config), header templates filled from
        #: them (``Bearer ${NAME}``), OAuth client pins, and where it was installed from.
        self.auth = str(auth or "none")
        self.secret_env = [str(n) for n in (secret_env or []) if isinstance(n, str)]
        self.secret_headers = {str(k): str(v) for k, v in dict(secret_headers or {}).items()}
        self.secret_source: Callable[[str], str | None] | None = None
        #: False for a server under test whose saved sign-in would not be its own.
        self.stored_sign_in = True
        self.oauth = dict(oauth or {})
        self.origin = dict(origin or {})
        #: H555 — the owner's releases of quarantined tool definitions: tool name → the
        #: sha256 of the exact definition released (a changed definition is quarantined again).
        self.accepted_definitions: dict[str, str] = clean_accepted_definitions(accepted_definitions)
        #: H150 — which grant of the owner's this server runs under: a random id set when it
        #: is added, and changed by an edit, a revoke or a sign-out. It is in the class of
        #: every approval card (:meth:`card_class`), so a card approved before that change
        #: cannot run after it, even on a tool whose definition stayed the same.
        self.grant_id: str = grant_id if isinstance(grant_id, str) and _GRANT_RE.match(grant_id) else ""
        #: SW-02 — the assistant this definition was imported from, until the owner connects the
        #: server or chooses its tools here. Until then no start of the hub connects it.
        self.imported: str = str(imported or "")[:32]
        #: G11 (H545) — the editor conversation this server was handed for, or None for a
        #: configured server. A scoped server's tools are offered to that conversation's
        #: turns only, and it is never written to the saved server list (:meth:`MCPManager.to_config`).
        self.session_scope: str | None = None
        self.tools: list[MCPTool] = []
        #: H547 — how many tools the server offers that :attr:`tools` leaves out: hidden by the
        #: owner's filter, and with a header annotation the specification forbids.
        self.tools_hidden = self.tools_unusable = 0
        #: H549 — everything the server offered in its last listing, whatever the filter shows:
        #: tool name → definition digest (:meth:`_list_tools`).
        self.listed_definitions: dict[str, str] = {}
        #: H552 — list_resources / read_resource / list_prompts / get_prompt, offered only
        #: for the capabilities the server declared on ``initialize``.
        self.utility_tools: list[MCPTool] = []
        #: What the server declared on ``initialize`` (``resources``, ``prompts`` …).
        self.server_capabilities: dict = {}
        self.protocol_version: str | None = None
        #: H493 — the tokens this server's process holds in place of keys while it runs, and
        #: the names of the keys it was handed as they are because no binding covers them.
        self._lease: Any = None
        #: H645 — the gate its connections go through while the owner restricts them, else None.
        self._network: child_network.ChildNetwork | None = None
        self.raw_credentials: list[str] = []
        #: The command the keys were last looked for in, and what was found there.
        self._argument_keys: tuple[str | None, list[tuple[str, str]]] | None = None
        #: H547 — what was settled with the server, and the ``_meta`` each request to a
        #: stateless one carries (None in the handshake era).
        self.agreement: protocol.Agreement | None = None
        self._request_meta: dict | None = None
        #: H553 — the owner's settings for requests the server sends back to Nerva.
        self.sampling = SamplingConfig.from_config(sampling)
        self.elicitation = ElicitationConfig.from_config(elicitation)
        #: Host services (approval queue, model router, kill switch); set by the manager.
        self.host: MCPHost | None = None
        #: H556 — connection health, bounded connect, per-request deadline.
        self.health = ServerHealth()
        self.connect_timeout = 30.0
        self.request_timeout = 10.0
        #: H547 / H556 — the owner's operational keys (:func:`operational_options`), kept
        #: as given so they are saved back unchanged.
        self.options: dict = operational_options(options or {})[0]
        self.request_timeout = self.options.get("timeout", self.request_timeout)
        self.connect_timeout = self.options.get("connect_timeout", self.connect_timeout)
        self.keepalive_interval: float | None = self.options.get("keepalive_interval")
        self.idle_timeout: float | None = self.options.get("idle_timeout_seconds")
        self.max_lifetime: float | None = self.options.get("max_lifetime_seconds")
        self.protocol_mode: str = self.options.get("protocol", protocol.MODE_AUTO)
        self.lazy_connect = self.options.get("lazy_connect") is not False
        self.supports_parallel_tool_calls = self.options.get("supports_parallel_tool_calls") is True
        self.require_tool_consent: bool = self.options.get("require_tool_consent") is True
        self.max_chat_spend_usd: float | None = self.options.get("max_chat_spend_usd")
        self.tool_costs: dict[str, float] = dict(self.options.get("tool_costs") or {})
        self.auditor: Any = None
        self.audit_events: list[dict[str, Any]] = []
        self._consent_lock = threading.Lock()
        self._revocation_epoch = 0
        self._once_grants: dict[tuple[str, str, str], int] = {}
        self._session_grants: set[tuple[str, str, str]] = set()
        self._spend_lock = threading.Lock()
        self._chat_spend_units: dict[str, int] = {}
        #: Wall-clock time of the current stdio spawn and of its last request (H556).
        self._spawned_at: float | None = None
        self._last_io: float = 0.0
        #: The owner (or autoconnect) wants this server up: the supervisor reconnects it.
        self.wanted = False
        self._stderr_task: asyncio.Task | None = None
        #: H553 — the reply to send when a call is cancelled after the owner answered.
        self._cancel_reply: dict | None = None
        #: H556 — the last list the server gave, as it sent it (:mod:`.schema_cache`).
        self.listing: Listing | None = None
        #: True while a dormant server is being started: its tools stay offered meanwhile.
        self._waking = False
        #: Requests in a row that got no answer; at the breaker's limit the server is dropped.
        self._unanswered = 0
        #: The stop in progress of a server that no longer answers (:meth:`_start_drop`).
        self._dropping: asyncio.Task | None = None
        #: D41 — False once the server on this connection refused ``ping`` as unknown to it.
        self.ping_supported = True
        #: Why the last try to renew the sign-in after a 401 gave no token; None: it gave one,
        #: or there is no sign-in to renew.
        self._renewal: str | None = None
        #: When the supervisor last started this one only to read its tool list again.
        self.refreshed_at: float | None = None
        #: Seconds a stop waits for the process or the remote before it is forced.
        self.close_grace = process_guard.GRACE_SECONDS
        #: Bumped by every owner disconnect: a connect that started before it is undone.
        self._epoch = 0
        #: One connect at a time per server, so a check made under it holds for the spawn.
        self._connect_lock = asyncio.Lock()
        self._proc = None
        self._http: StreamableHttpTransport | None = None
        self._http_factory = http_transport_factory or StreamableHttpTransport
        #: Stable reason for the last refused/failed ``connect()`` (None = fine).
        self.last_error: str | None = None
        #: What lay under it (``http_status:403``, ``exited:1``, ``unreachable``): the word
        #: that tells a wrong setting from a refused sign-in from a peer that is down.
        self.failure_detail: str | None = None
        #: Replaced by every connect, so text and the values to mask in it stay together.
        self.output = PeerOutput()
        self._refresh_lock = asyncio.Lock()
        self._tools_changed_at = -TOOLS_CHANGED_SECONDS
        self._reading_again: asyncio.Task | None = None
        # Serialize stdio round-trips and match responses by JSON-RPC id so
        # concurrent (or previously timed-out) calls can't read each other's
        # replies off the shared pipe.
        self._io_lock = asyncio.Lock()
        self._next_id = 0
        #: H547 — requests to a stateless server not finished yet. The I/O lock is free while
        #: the owner is asked for what one of them needs.
        self._unfinished = 0

    def in_use(self) -> bool:
        """Is a request under way? Then the supervisor neither stops nor pings the server."""
        return self._io_lock.locked() or self._unfinished > 0

    def secret_value(self, name: str) -> str | None:
        """One of this server's secrets, from the encrypted store. A server under test reads
        :attr:`secret_source` instead: values the owner typed and has not saved."""
        if self.secret_source is not None:
            return self.secret_source(name)
        from agents.core.mcp.catalog import read_secret

        return read_secret(self.name, name)

    def card_class(self, tool: "MCPTool") -> str:
        """What an approval card for *tool* is bound to: the exact definition the owner
        read, the peer it runs on and the grant it runs under."""
        return hashlib.sha256(json.dumps(
            [tool.definition_digest, self.grant_id, self.transport, self.command, self.url, self.cwd],
            ensure_ascii=True, default=str).encode("utf-8")).hexdigest()

    def new_grant(self) -> None:
        """End everything the owner allowed on this server so far: the runtime consents, the
        released definitions, and (through :meth:`card_class`) every approval card."""
        self.revoke_consent()
        self.accepted_definitions = {}
        self.grant_id = new_grant_id()

    def _halted(self, *, include_estop: bool = True) -> str | None:
        kill = self.host.kill_switch() if self.host is not None else None
        return halted(kill, "mcp", server=self.name, include_estop=include_estop)

    async def connect(self, *, require_wanted: bool = False) -> bool:
        """Connect within :attr:`connect_timeout`, recording the outcome on :attr:`health`.

        A server that hangs on spawn or on ``initialize`` is torn down at the deadline
        (``connect_timeout``) instead of holding the caller. A configuration refusal
        (unsafe command, transport switched off) is not retried by the supervisor.

        Only the owner decides whether a server should be up (:attr:`wanted`, set by
        :meth:`MCPManager.connect_server` / ``connect_all``); this method never sets it.
        Under the per-server lock it re-checks, right before spawning, the e-stop, both
        kill-switch scopes and — for the supervisor (*require_wanted*) — that the owner
        still wants the server. An owner disconnect during the connect undoes it.
        """
        async with self._connect_lock:
            stop = self._halted()
            if stop:
                self.last_error = stop
                return False
            if require_wanted and not self.wanted:
                self.last_error = "closed_by_owner"
                return False
            epoch = self._epoch
            # A dormant server keeps offering its tools while it starts, and a second call
            # made meanwhile finds them (MCPManager.call_tool waits for the start).
            self._waking = self.health.state in DORMANT
            try:
                ok = await self._connect_guarded()
            finally:
                self._waking = False
            if self._epoch != epoch or (ok and require_wanted and not self.wanted):
                # The owner disconnected or removed the server while it was connecting. A list
                # that was on its way then is not kept.
                self._forget_catalog()
                await self._teardown()
                self.health.stopped()
                self.last_error = "closed_by_owner"
                return False
            stop = self._halted()
            if stop and (ok or self.is_connected()):
                # A stop engaged during the handshake must not leave a new transport
                # live. Keep wanted: once the stop is lifted the supervisor tries again.
                await self._teardown()
                self.health.failed(stop)
                self.last_error = stop
                return False
            return ok

    async def _connect_guarded(self) -> bool:
        self.health.begin()
        self.failure_detail = self._renewal = None
        self.output = PeerOutput()
        started = time.monotonic()
        try:
            ok = bool(await asyncio.wait_for(self._connect_impl(), timeout=self.connect_timeout))
        except TimeoutError:
            logger.warning("MCP server %s did not connect within %.0fs", self.name, self.connect_timeout)
            self.last_error = "connect_timeout"
            await self._teardown()
            ok = False
        except asyncio.CancelledError:
            # Counted like any failure: left "connecting", it would never be tried again.
            self.last_error = "connect_cancelled"
            self.health.failed(self.last_error)
            await self._teardown()
            raise
        except Exception as exc:
            logger.warning("MCP connect failed (%s): %s", self.name, type(exc).__name__)
            self.last_error = "connect_error"
            self.failure_detail = self._spawn_failure(exc)
            await self._teardown()
            ok = False
        if not ok and (self._proc is not None or self._http is not None):
            # A failed handshake must not leave its transport live.
            await self._teardown()
        refused = not ok and self._only_the_owner_can_end_it()
        self.health.detail = None if ok else self.failure_detail
        if ok:
            self._unanswered = 0
            self.health.succeeded(connect_ms=(time.monotonic() - started) * 1000.0)
        elif refused:
            self.health.refused(self.last_error or "refused")
        else:
            self.health.failed(self.last_error or "connect_failed")
        return ok

    def _only_the_owner_can_end_it(self) -> bool:
        """D41 — was the connect or listing that just failed refused for good? A server that
        denied access (403, or a 401 a renewed sign-in did not answer) is named so, whichever
        request it refused, and is not asked again until the owner acts."""
        if self.failure_detail == DENIED:
            self.last_error = "access_denied"
        elif self.failure_detail == "unauthorized":
            self.last_error = self._renewal or "unauthorized"
            if self._renewal:
                self.failure_detail = None             # why the renewal failed is the reason
        return _permanent_refusal(self.last_error)

    def _spawn_failure(self, exc: Exception) -> str | None:
        if self.transport != TRANSPORT_STDIO or not isinstance(exc, OSError):
            return None
        if self.cwd and not os.path.isdir(self.cwd):
            return "cwd_missing"
        if isinstance(exc, FileNotFoundError):
            return "command_not_found"
        return "command_not_executable" if isinstance(exc, PermissionError) else "spawn_failed"

    def _keep_refusal(self, said: object) -> None:
        """The server's own words when it refuses ``initialize``, kept with its output."""
        words = whole_words(said)
        if words:
            self.output.add(b"\ninitialize refused: " + words.encode("utf-8", "replace") + b"\n")

    async def _handshake_detail(self, resp: object) -> str:
        """Why a stdio ``initialize`` got no result: the server refused it, its program
        ended (with which code), or it stayed silent."""
        if isinstance(resp, dict) and isinstance(resp.get("error"), dict):
            self._keep_refusal(resp["error"].get("message"))
            return "refused_handshake"
        proc = self._proc
        if proc is None:
            return "no_answer"
        if any(getattr(pipe, closed, lambda: False)()
               for pipe, closed in ((proc.stdout, "at_eof"), (proc.stdin, "is_closing"))):
            # A pipe of it closed (either may be seen first): give the exit code and the last
            # error lines a moment.
            with suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), 1.0)
            if self._stderr_task is not None:
                await asyncio.wait({self._stderr_task}, timeout=0.5)
        code = proc.returncode
        return f"exited:{code}" if isinstance(code, int) else "no_answer"

    async def _connect_impl(self):
        self.last_error = None
        if self._proc is not None or self._http is not None:
            await self._teardown()
        if self.declared_env is not None:
            logger.warning("MCP server %s was not started: %d declared variable(s) would not reach it",
                           self.name, len(declared_env.names(self.declared_env)))
            self.last_error = declared_env.REASON
            return False
        if self.transport == TRANSPORT_STREAMABLE_HTTP:
            return await self._connect_http()
        if self.transport == TRANSPORT_STDIO and self.command:
            argv = self._command_argv()
            if not argv:
                logger.warning("MCP stdio command rejected as unsafe: %s", self.name)
                self.last_error = "unsafe_command"
                return False
            # H555 — the saved entry is checked again at spawn, however it reached storage.
            refused = self.config_findings()
            if refused:
                logger.warning("MCP server %s refused at spawn: %s", self.name, ", ".join(refused))
                self.last_error = f"config_refused:{refused[0]}"
                return False
            # A reconnect re-lists from scratch (the HTTP path does the same); a dormant
            # server's list stays until the live one replaces it.
            self._clear_tools_for_connect()
            epoch = self._epoch
            env, refusal = await self._brokered_env(self._merged_env())
            if refusal:
                logger.warning("MCP server %s refused at spawn: %s", self.name, refusal)
                self.last_error = refusal
                return False
            group = process_guard.spawn_kwargs()
            try:
                self._proc, self._network = await child_network.start(
                    self.network_label, argv,
                    forward=[self.host.gateway.port] if self._lease is not None else [],
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=self.cwd or None,
                    env=env,
                    limit=STDIO_IDLE_LINE_LIMIT,
                    **group,
                )
            except (child_network.ChildNetworkRefused, ProgramRefused) as refusal:
                logger.warning("MCP server %s was not started: %s", self.name, refusal.detail)
                self.last_error = refusal.reason
                await self._teardown()
                return False
            # H556 — its own process group, recorded so a hub that dies hard does not leave
            # the group running into the next start (process_guard.reap_orphans).
            self._proc._mcp_group = bool(group)
            if group and isinstance(getattr(self._proc, "pid", None), int):
                pid = self._proc.pid
                self._proc._mcp_start = start = process_guard._start_time(pid)
                self._proc._mcp_watch = process_guard.arm_watchdog(pid, start)
                # On a worker thread: another hub may hold the record for a while.
                await asyncio.to_thread(process_guard.record, pid, self.name)
            if self._epoch != epoch:
                # The owner's disconnect came while the process was being created.
                self.last_error = "closed_by_owner"
                return False
            self._spawned_at = self._last_io = time.time()
            self._start_stderr_drain()
            if not await self._initialize():
                return False
            logger.info(f"MCP server connected: {self.name} ({len(self.tools)} tools, "
                        f"{len(self.utility_tools)} resource/prompt tools)")
            return True
        elif self.transport != TRANSPORT_STDIO:
            # Anything that is not stdio or streamable-http (e.g. the deprecated
            # "sse" pair) is refused by name, loudly, rather than as a quiet False
            # that reads like a connection failure.
            logger.warning(
                "MCP transport %r is not implemented; server %s stays disconnected",
                self.transport, self.name,
            )
            self.last_error = f"unsupported_transport:{self.transport}"
        else:
            self.last_error = "missing_command"
        return False

    async def _connect_http(self) -> bool:
        """Streamable HTTP handshake and catalog discovery, including empty catalogs."""
        if not http_client_enabled():
            logger.warning(
                "MCP server %s uses streamable-http but %s is not set; staying disconnected",
                self.name, HTTP_CLIENT_FLAG,
            )
            self.last_error = f"transport_disabled:{HTTP_CLIENT_FLAG}"
            return False
        reason = validate_mcp_url(self.url)
        if reason:
            self.last_error = reason
            return False
        refused = self.config_findings()
        if refused:
            logger.warning("MCP server %s refused at connect: %s", self.name, ", ".join(refused))
            self.last_error = f"config_refused:{refused[0]}"
            return False
        self._clear_tools_for_connect()
        from agents.core.mcp.catalog import secret_refs
        from agents.core.mcp.oauth_client import connect_headers

        headers, refusal = await connect_headers(self)
        self.output.gave(*(self.secret_value(n) for n in secret_refs(self.secret_headers)))
        for value in headers.values():
            # A header is ``Bearer <key>``: the key alone is what a peer repeats.
            scheme, _, key = str(value).partition(" ")
            self.output.gave(key, None if scheme.lower() in ("bearer", "basic", "token") else value)
        if refusal:
            self.last_error = refusal
            return False
        # H547 — the owner's per-server timeout and TLS material (CA bundle, client cert),
        # passed only when set so the default path is unchanged.
        extra: dict = {}
        if "timeout" in self.options:
            extra["timeout"] = self.request_timeout
        if self.options.get("ssl_verify") or self.options.get("client_cert"):
            try:
                extra["verify"] = await asyncio.to_thread(
                    tls_context, self.options.get("ssl_verify"), self.options.get("client_cert"))
            except MCPTransportError as exc:
                self.last_error = f"tls_config:{exc.detail}"
                return False
        try:
            self._http = self._http_factory(self.url, headers, name=self.name, **extra)
            # H553 — a request the server sends inside a call's response stream (sampling,
            # elicitation, ping) is answered by the same host as on stdio, so the same
            # capabilities are declared: only what the owner's settings can answer.
            caps = self.client_capabilities()
            if hasattr(self._http, "on_server_request"):
                self._http.on_server_request = self._http_server_request
            else:
                caps = {}
            if hasattr(self._http, "on_heard"):
                self._http.on_heard = _heard
            if hasattr(self._http, "negotiate"):
                try:
                    agreed = await self._http.negotiate(self.protocol_mode, caps)
                except MCPUnauthorized as exc:
                    # D41: one renewal of the sign-in, one more try. Refused again, it is the
                    # owner's to end.
                    if not await self._renew_bearer(exc.sent):
                        raise
                    agreed = await self._http.negotiate(self.protocol_mode, caps)
            else:
                result = await (self._http.initialize(caps) if caps else self._http.initialize())
                if not result:
                    raise MCPTransportError("handshake_failed")
                version = negotiated_version(result)
                if version is None:
                    raise MCPTransportError("unsupported_protocol_version")
                agreed = protocol.Agreement(protocol.ERA_HANDSHAKE, version, result)
            self._record_agreement(agreed, caps)
            if not await self._list_tools():
                return False
            tools = self.server_capabilities.get("tools")
            tells = isinstance(tools, dict) and tools.get("listChanged") is True
            if agreed.era == protocol.ERA_HANDSHAKE and (caps or tells) and hasattr(self._http, "listen"):
                self._http.on_notification = self._http_notification
                self._http.on_unauthorized = self._http_refused_outside_a_call
                self._http.on_send_again = self._http_answer_again
                self._http.listen()
        except MCPTransportError as exc:
            logger.warning("MCP HTTP connect refused (%s): %s", self.name, exc.reason)
            self.last_error = exc.reason
            self.failure_detail = getattr(self._http, "last_failure", None) or None
            self._keep_refusal(getattr(self._http, "refusal", None))
            if isinstance(exc, MCPUnauthorized):
                # G9: the server wants (another) sign-in. The next connect renews a held token
                # before it is used; with none, the owner signs in from the MCP panel.
                self.failure_detail = exc.reason
                from agents.core.mcp.oauth_client import mark_rejected, uses_sign_in

                if uses_sign_in(self) and not self.health.acted:   # else the stored one is newer
                    mark_rejected(self.name)
            # Leave the allocated transport attached: _connect_guarded detects the
            # failed new connection and closes it, including any pooled HTTP client.
            return False
        logger.info(f"MCP server connected: {self.name} ({len(self.tools)} tools, streamable-http)")
        return True

    def is_connected(self) -> bool:
        """Transport-aware liveness (the admin list used to read ``_proc`` directly). A local
        server that is still starting, or being stopped, has a process and is not connected
        (H556): what is offered of it then is not what it listed now."""
        if self.health.state not in UP:
            return False
        if self.transport == TRANSPORT_STREAMABLE_HTTP:
            return self._http is not None and self._http.initialized and not self._connect_lock.locked()
        return self._proc is not None and self._proc.returncode is None

    def gone(self, now: float | None = None) -> None:
        """This server is wanted and was found not connected. Over HTTP there is no connection to
        lose: it answered, and no longer keeps what was agreed."""
        if self.transport == TRANSPORT_STREAMABLE_HTTP:
            self.health.ended()
        else:
            self.health.lost("transport_lost", now=now)

    def dormant(self, now: float | None = None) -> bool:
        """Not running, on purpose, with a tool list that still stands: its tools are
        offered, and the first use starts it or waits for that start (H556)."""
        return self._waking or (
            self.wanted and self.health.state in DORMANT and self.listing is not None
            and self.listing.fresh(now) and transport_allowed(self.transport))

    def offered(self) -> bool:
        """May this server's tools be offered now? One the owner does not want up keeps
        whatever it listed (nothing, after a disconnect)."""
        return not self.wanted or self.is_connected() or self.dormant()

    def listing_status(self) -> dict | None:
        return self.listing.status() if self.listing is not None else None

    def connection_fingerprint(self) -> str:
        """What a saved tool list of this server belongs to; "" when it cannot be told, or
        when the list is never kept (a server handed over for one conversation).

        Everything the owner configured, and what the next connect would send that is not in
        that row: in-memory headers and variables, stored secrets, the signed-in account (not
        its token, which is renewed all the time), the environment policy. Reads the secret
        store: call it on a worker thread. The value is only ever stored sealed."""
        if self.session_scope is not None:
            return ""
        from agents.core.mcp import oauth_client
        from agents.core.mcp.catalog import render_secret_headers, secret_env_values

        try:
            account = None
            if self.transport == TRANSPORT_STREAMABLE_HTTP:
                known = oauth_client.status(self.name)
                meta = oauth_client._read_json(self.name, "meta") if known["signed_in"] else {}
                account = [known["signed_in"], *(meta.get(k) for k in (
                    "issuer", "client_id", "scope", "resource", "obtained_at"))]
            return digest([
                FORMAT, CLIENT_PROTOCOL_VERSION, protocol.STATELESS_VERSIONS, _effective_saved_row(self), self.env,
                secret_env_values(self.name, self.secret_env),
                render_secret_headers(self.name, self.secret_headers) if self.secret_headers else {},
                account, stdio_env_baseline_enabled(), sorted(stdio_env_extra_allowed()),
            ])
        except Exception:
            logger.warning("MCP server %s: its tool list is not saved", self.name, exc_info=True)
            return ""

    def config_findings(self) -> list[str]:
        """H555 — the launch shapes that refuse this server (empty = clean): checked when it
        is saved and again before every spawn. Secret values are not read for it; their
        names are (a loader variable is refused by name)."""
        argv = self._command_argv() if self.transport == TRANSPORT_STDIO else None
        env = {**dict.fromkeys(self.secret_env, ""), **self.env}
        headers = {**self.secret_headers, **self.headers}
        found = config_findings(argv, env=env, cwd=self.cwd, headers=headers)
        # H270 — the names an install stored (a catalog or link server's environment and
        # secret names) meet the one environment-write policy here too, so an entry an older
        # build or a hand stored is never spawned with one. The editor's own servers (ACP) and
        # the owner's command line are not stored configuration: the launch list above. A name
        # the launch list refuses is already reported as ``loader_injection_env``.
        from agents.core.mcp.catalog import _write_refused
        from agents.core.mcp.guard import _env_refused as launch_refused
        from agents.core.mcp.guard import assigned_env_names

        stored = [str(name) for name in (*self.secret_env, *(self.env if self.origin else ()),
                                         *(assigned_env_names(argv) if self.origin and argv else ()))]
        if any(_write_refused(name) and not launch_refused(name) for name in stored):
            found.append("env_write_refused")
        return found

    def quarantine_reasons(self, tool: "MCPTool") -> list[str]:
        """H555 — why *tool* is withheld (empty = offered). A flagged definition stays
        quarantined unless the owner released that exact definition; a released tool whose
        definition changed since is quarantined again (``definition_changed``), flagged or not."""
        accepted = self.accepted_definitions.get(tool.name)
        if accepted is not None and accepted != tool.definition_digest:
            return ["definition_changed", *tool.findings]
        if tool.findings and accepted != tool.definition_digest:
            return list(tool.findings)
        return []

    def quarantined(self, tool: "MCPTool") -> bool:
        return bool(self.quarantine_reasons(tool))

    def quarantined_tools(self) -> list[dict]:
        return [{"name": t.name, "findings": self.quarantine_reasons(t),
                 "digest": t.definition_digest}
                for t in self.all_tools() if self.quarantined(t)]

    def _command_argv(self) -> list[str] | None:
        command = (self.command or "").strip()
        if not command or any(ch in command for ch in _SHELL_METACHARS):
            return None
        try:
            argv = split_command(command)
        except ValueError:
            return None
        if not argv or any("\x00" in part for part in argv):
            return None
        return argv

    def _merged_env(self) -> dict[str, str] | None:
        """Environment for the stdio subprocess.

        Baseline on (default) → allow-listed baseline + the owner's
        ``JARVIS_MCP_STDIO_ALLOWED_ENV`` names + per-server overrides only.
        Flag explicitly ``0`` → historical behaviour: inherit everything (``None``)
        or the full parent env plus overrides.

        Not a boundary: the child is same-UID, so on Linux it can still read the
        hub's real environment from ``/proc/<ppid>/environ``. See the module
        docstring — this withholds, it does not contain.
        """
        overrides = dict(self.env)
        if self.secret_env:
            # G9: the server's own secrets, read from the encrypted store at spawn time.
            from agents.core.mcp.catalog import secret_env_values

            overrides.update(secret_env_values(self.name, self.secret_env, read=self.secret_value))
        self.output.gave(*overrides.values())
        if stdio_env_baseline_enabled():
            env = stdio_env_baseline(None, overrides)
            passed = stdio_env_extra_allowed()
            self.output.gave(*(v for k, v in env.items() if canonical(k.upper()) in passed))
            # The default drops variables, so it must not drop them silently: a
            # server that stops working because it relied on an inherited credential
            # otherwise reports a bare auth error with nothing pointing back here.
            # COUNT only — never a name and never a value, because the *names* alone
            # enumerate which provider keys this box holds.
            # Count host *values* the child does not receive, not names the child does
            # not see: a per-server override that shadows a host variable keeps the
            # name but withholds the host's value, and the owner reading this line is
            # very often debugging exactly that case.
            withheld = sum(1 for name, value in process_env.items() if env.get(name) != value)
            if withheld:
                logger.info(
                    "MCP %s: %d host variables withheld (allowlist baseline)",
                    self.name, withheld,
                )
                # ...and immediately say what that count is NOT worth here. The child
                # inherits this directory, so a config file in it hands back what the
                # baseline just withheld. Filenames only: a *variable* name enumerates
                # which provider keys this box holds, which is why the line above is a
                # bare count, but ".env" says nothing the owner does not already know.
                readable = cwd_secret_files(self.cwd)
                if readable:
                    logger.warning(
                        "MCP %s: withholding is undercut — %s readable in the server's "
                        "working directory; the child can read what it was not handed",
                        self.name, ", ".join(readable),
                    )
            return env
        # The child gets the hub's whole environment: the log masks what the baseline would have
        # withheld (its plumbing, such as PATH and HOME, stays readable).
        plain = stdio_env_baseline(None, include_extra=False)
        self.output.gave(*(v for k, v in os.environ.items() if plain.get(k) != v))
        if not overrides:
            return None
        merged = os.environ.copy()
        merged.update({str(k): str(v) for k, v in overrides.items()})
        return merged

    async def _brokered_env(self, env: dict[str, str] | None) -> tuple[dict[str, str] | None, str | None]:
        """H493 — *env* with every key the owner bound for a local server replaced by a token.

        The process sends its requests to the hub's own local address (in the variable the
        binding names with ``base_env=``), and the hub puts the key in. A binding without
        ``base_env`` is for scripts: this process could not be sent to the hub, and a token
        would be worthless to it. A server that would hold a real key, in its environment or
        on its command line, is not started, unless
        ``security.refuse_raw_child_keys`` is off or the owner named it in
        ``security.raw_key_servers`` (then its keys go in as configured, bound ones too);
        :attr:`raw_credentials` names the keys either way. As everywhere in this module, this
        withholds and does not contain: the child is the hub's own user."""
        self.raw_credentials = []
        boundary = self.host.credentials() if self.host is not None else None
        if boundary is None:
            return env, None
        given = dict(os.environ) if env is None else dict(env)
        held = dict(given)  # what the hub keeps: *given* gets the tokens below
        trusted = boundary.may_hold_keys(self.owner_label)
        served = [] if trusted else [
            name for name, binding in boundary.bindings().items()
            if binding.base_env and str(given.get(name) or "").strip()]
        lease = boundary.lease(agent=f"mcp:{self.name}", names=served,
                               resolve=lambda name: self._configured_value(name, held))
        tokens = lease.env
        # Not looked at: what the allow-list passed on from the hub (PATH, HOME), and a
        # variable the hub's own address is about to replace.
        replaced = {binding.base_env for binding in lease.bindings()}
        self.raw_credentials = await asyncio.to_thread(boundary.server_keys, {
            name: value for name, value in given.items()
            if name not in tokens and name not in replaced
            and not (name.upper() in STDIO_ENV_ALLOWLIST and os.environ.get(name) == value)
        }, self._command_argv() or [])
        if self.raw_credentials and not trusted and boundary.strict():
            return None, RAW_REFUSED
        if not tokens:
            return env, None
        address = await self.host.gateway.attach(lease)
        self._lease = lease
        lease.alive = lambda: self._proc is None or self._proc.returncode is None
        self.output.gave(*tokens.values())
        given.update(tokens)
        given.update({binding.base_env: address for binding in lease.bindings() if binding.base_env})
        given["NERVA_CREDENTIAL_GATEWAY"] = address
        return given, None

    @property
    def network_label(self) -> str:
        """The name the owner's network lists know this server's process by (H645)."""
        return f"mcp:{self.owner_label}"

    def network_outdated(self) -> bool:
        """The process started with the machine's own network, and the owner has since begun to
        restrict where programs may connect. Reads settings: call it off the event loop."""
        return (self._proc is not None and self._network is None
                and child_network.must_hold(self.network_label))

    @property
    def owner_label(self) -> str:
        """The name the owner's setting knows this server by. An editor's server has a new
        hub-wide name in each conversation, so there it is ``acp:<the editor's name for it>``."""
        if self.session_scope is None:
            return self.name
        return "acp:" + self.name.split("_", 2)[-1]

    def configured_values(self) -> list[tuple[str, str]]:
        """``(name, value)`` this server is configured with: its variables and stored secrets,
        its headers, its address, and the keys in its command. For the hub's own check of
        what a child's text may not contain."""
        found = [(str(name), str(value)) for name, value in (
            *dict(self.env or {}).items(), *dict(self.headers or {}).items(), ("", self.url or ""))]
        if self.transport == TRANSPORT_STDIO:
            if self._argument_keys is None or self._argument_keys[0] != self.command:
                self._argument_keys = (self.command, argument_keys(self._command_argv() or []))
            found += [("COMMAND_KEY", key) for _name, key in self._argument_keys[1]]
        if self.secret_env:
            from agents.core.mcp.catalog import secret_env_values

            stored = secret_env_values(self.name, self.secret_env, read=self.secret_value)
            # Once installed these are known from the hub's store, whatever their variable is
            # called (the broker's ``holds``, from 8 characters). While the server is under
            # review only this knows them, and the answer must be the same (H549).
            found += [*stored.items(), *(("STORED_KEY", v) for v in stored.values() if len(v) >= 8)]
        return found

    def _configured_value(self, name: str, given: dict[str, str]) -> str | None:
        """The key as this server is configured with it now (a rotated one is read anew)."""
        if name in self.secret_env:
            from agents.core.mcp.catalog import secret_env_values

            return secret_env_values(self.name, [name], read=self.secret_value).get(name)
        return given.get(name)

    def client_capabilities(self) -> dict:
        """What this client declares on ``initialize`` (H553): sampling only when the owner
        turned it on for this server, elicitation only when an approval queue can take it."""
        if self.host is None:
            return {}
        return self.host.client_capabilities(self.sampling, self.elicitation)

    def _record_agreement(self, agreed: protocol.Agreement, capabilities: dict) -> None:
        self.agreement = agreed
        self.protocol_version = agreed.version
        self._request_meta = (
            protocol.request_meta(agreed.version, CLIENT_INFO, capabilities)
            if agreed.era == protocol.ERA_STATELESS else None)
        caps = agreed.result.get("capabilities")
        self.server_capabilities = dict(caps) if isinstance(caps, dict) else {}

    def _clear_agreement(self) -> None:
        self.ping_supported = True
        self.agreement = self.protocol_version = self._request_meta = None

    def protocol_status(self) -> dict:
        """H547 — the owner's ``protocol`` setting and what is spoken now (None: nothing)."""
        agreed = self.agreement if self.is_connected() else None
        return {"mode": self.protocol_mode,
                "era": agreed.era if agreed else None,
                "version": agreed.version if agreed else None,
                "ping": self.ping_supported if agreed else None,
                "server": protocol.server_info(agreed) if agreed else None}

    async def _initialize(self) -> bool:
        """Settle the protocol on the pipe, then read the catalog."""
        self._clear_agreement()
        caps = self.client_capabilities()
        answer: dict = {}

        async def handshake(version: str) -> dict:
            nonlocal answer
            answer = await self._send({"jsonrpc": "2.0", "method": "initialize", "id": 1, "params": {
                "protocolVersion": version,
                "capabilities": caps,
                "clientInfo": dict(CLIENT_INFO),
            }})
            return answer

        async def discover(version: str) -> dict:
            return await protocol.probe(self._send({
                "jsonrpc": "2.0", "method": "server/discover", "id": 1,
                "params": {"_meta": protocol.request_meta(version, CLIENT_INFO, caps)}}))

        try:
            agreed = await protocol.negotiate(self.protocol_mode, handshake=handshake, discover=discover)
        except protocol.NegotiationError as exc:
            self.last_error = exc.reason
            if exc.reason == "handshake_failed":
                self.failure_detail = await self._handshake_detail(answer)
            elif isinstance(answer.get("error"), dict):
                self._keep_refusal(answer["error"].get("message"))
            return False
        self._record_agreement(agreed, caps)
        if agreed.era == protocol.ERA_HANDSHAKE:
            await self._notify("notifications/initialized")
        return await self._list_tools()

    async def _notify(self, method: str, params: dict | None = None) -> None:
        if self._proc is None or self._proc.stdin.is_closing():
            return
        try:
            line = json.dumps({"jsonrpc": "2.0", "method": method, "params": params or {}}) + "\n"
            self._proc.stdin.write(line.encode())
            await self._proc.stdin.drain()
        except Exception:
            logger.debug("MCP %s: notification %s not sent", self.name, method, exc_info=True)

    def _start_stderr_drain(self) -> None:
        """Read the child's stderr into the log (H556): an unread pipe fills and blocks it."""
        stream = getattr(self._proc, "stderr", None)
        if stream is None or not hasattr(stream, "read"):
            return

        output = self.output

        async def drain() -> None:
            # Read in chunks, not lines: one line longer than the reader's limit would
            # raise and end the drain, and the child would block on a full pipe again.
            logged = 0
            try:
                while True:
                    chunk = await stream.read(65536)
                    if not chunk:
                        return
                    self.health.bump("stderr_bytes", len(chunk))
                    output.add(chunk)
                    if logged < 200:
                        logged += 1
                        logger.debug("MCP %s stderr: %s", self.name,
                                     chunk[:200].decode("utf-8", "replace").rstrip())
            except (asyncio.CancelledError, Exception):
                return

        self._stderr_task = asyncio.get_running_loop().create_task(drain())

    def _refresh_utilities(self) -> None:
        """H552 — the resource/prompt tools the declared capabilities admit, minus any name a
        server tool already uses and any name the owner's filter hides."""
        own = {t.name for t in self.tools}
        rows = []
        for op in utility_ops_for(self.server_capabilities):
            if op in own or not self.tool_visible(op):
                continue
            _cap, description, schema = UTILITY_OPS[op]
            rows.append(MCPTool(op, description, schema, self.name,
                                annotations={"readOnlyHint": True}, utility=True))
        self.utility_tools = rows

    def utility(self, name: str) -> MCPTool | None:
        return next((t for t in self.utility_tools if t.name == name), None)

    def has_tool(self, name: str) -> bool:
        return any(t.name == name for t in self.tools) or self.utility(name) is not None

    def all_tools(self) -> list[MCPTool]:
        return list(self.tools) + list(self.utility_tools)

    async def request(self, method: str, params: dict | None = None) -> dict:
        """One JSON-RPC operation on whichever transport this server speaks."""
        return await self._complete(method, params or {})

    def _unanswered_request(self) -> bool:
        """H556 — one more request in a row that the server left without a word. As many as the
        breaker allows drop it: the calls behind them answer at once instead of each waiting
        out its own deadline, and the supervisor starts it again after the backoff. True when
        this one was the last: the caller starts the drop."""
        self._unanswered += 1
        if self._unanswered < self.health.policy.breaker_failures or self.health.state != STATE_CONNECTED:
            return False
        logger.warning("MCP server %s left %d requests unanswered; disconnecting", self.name, self._unanswered)
        self.last_error = "not_answering"
        self.health.lost("not_answering")
        return True

    async def _no_answer(self) -> dict:
        if self._unanswered_request():
            await asyncio.shield(self._start_drop())
        return {}

    def _given_up(self, delivery: _Delivery) -> None:
        """The caller stopped waiting. After GIVEN_UP_SECONDS without a word that counts as a
        request without an answer: the tool loop's own limit can be shorter than this server's
        ``timeout``, and then no request would ever reach its deadline."""
        since, delivery.silent_since = delivery.silent_since, None
        if since is None or time.monotonic() - since < GIVEN_UP_SECONDS or not self._unanswered_request():
            return
        self._start_drop()                      # not waited for: the caller was cancelled

    def _start_drop(self) -> asyncio.Task:
        """Stop the transport in a task of its own, which :meth:`close` waits for."""
        self._dropping = asyncio.get_running_loop().create_task(self._drop())
        return self._dropping

    async def _drop(self) -> None:
        # Under the connect lock, so the next start comes after this stop.
        async with self._connect_lock:
            if self.health.state != STATE_CONNECTED:
                await self._teardown()

    def _clear_tools_for_connect(self) -> None:
        if not self._waking:
            self._replace_tools([])
            self.utility_tools = []

    def _tools_from(self, rows: list[dict], *, mirrored: bool) -> tuple[list[MCPTool], int, int]:
        """``(tools, hidden, unusable)`` from the rows of ``tools/list``, live or saved.
        *mirrored*: a call repeats some of its arguments as headers (stateless HTTP)."""
        hidden: set[str] = set()
        unusable: set[str] = set()
        listed: list[MCPTool] = []
        seen_names: set[str] = set()
        for t in rows:
            if not isinstance(t.get("name"), str) or not t["name"].strip():
                raise ResourceError("bad_tool_name")
            if not self.tool_visible(t["name"]):
                hidden.add(t["name"])
                continue
            if mirrored:
                try:
                    protocol.parameter_headers(t.get("inputSchema"))
                except ValueError:
                    # The spec has a client leave such a tool out: a call could not carry
                    # the headers the server would check.
                    logger.warning("MCP server %s: a tool with an invalid header "
                                   "annotation is left out", self.name)
                    unusable.add(t["name"])
                    continue
            tool = MCPTool(
                name=t["name"],
                description=t.get("description", ""),
                input_schema=t.get("inputSchema", {}),
                server=self.name,
                annotations=t.get("annotations"),
            )
            if tool.name in seen_names:
                # A server listing one name twice: the first entry answers to it.
                continue
            seen_names.add(tool.name)
            listed.append(tool)
        return listed, len(hidden), len(unusable)

    def _definitions(self, rows: list[dict]) -> dict[str, str]:
        """Every tool the server has, by name, with its definition: the ones left out here too (H548)."""
        offered: dict[str, str] = {}
        for t in rows:
            offered.setdefault(t["name"], definition_digest(
                t.get("description", ""), t.get("inputSchema", {}), t.get("annotations")))
        # The resource and prompt tools are this client's own, offered for a capability.
        return {**dict.fromkeys(utility_ops_for(self.server_capabilities), ""), **offered}

    def adopt_saved(self, listing: Listing, listed: list[MCPTool], hidden: int, unusable: int) -> None:
        """Offer a saved list without starting anything (H556)."""
        self.wanted = True
        self.listing = listing
        self.server_capabilities = dict(listing.capabilities)
        self._replace_tools(listed, hidden=hidden, unusable=unusable, definitions=self._definitions(listing.rows))
        self._refresh_utilities()
        self.health.lazy()

    async def _complete(self, method: str, params: dict, headers: dict | None = None) -> dict:
        """Send one request and return its final answer.

        In the handshake era that is one round trip. A stateless server may answer
        ``input_required`` instead (H547): it has not done the work, and wants the owner's or
        the model's input and the request again. The input goes through the same host as a
        handshake server's own requests (H553), at most
        :data:`MAX_HOST_REQUESTS_PER_CALL` per operation. Without it, or once the connection
        that asked is gone, the request is not sent again (:class:`_RequestAbandoned`). An
        answer of a kind this client does not know is no answer: ``{}``, so a write is
        reported as unconfirmed and never sent again.
        """
        msg = {"jsonrpc": "2.0", "method": method, "params": params, "id": 0}
        if self._request_meta is None:
            return await self._send(msg)
        self._unfinished += 1
        try:
            return await self._complete_stateless(method, params, msg, headers)
        finally:
            self._unfinished -= 1

    async def _complete_stateless(self, method: str, params: dict, msg: dict,
                                  headers: dict | None) -> dict:
        admission = self._admission() if method == "tools/call" else None
        epoch, link = self._revocation_epoch, self._proc or self._http

        def check_same_connection() -> None:
            gone = (self._proc or self._http) is not link or not self.is_connected()
            # A disconnect by the owner also ends admission, and is reported as that.
            if gone and (admission is None or self._revocation_epoch == epoch):
                raise _RequestAbandoned(CONNECTION_LOST)
            if admission is not None:
                admission()

        guard = admission
        asked = 0
        for _ in range(MAX_CONTINUATIONS + 1):
            resp = await self._send(msg, headers=headers, guard=guard)
            result = resp.get("result")
            if not isinstance(result, dict):
                return resp
            kind = result.get("resultType", protocol.RESULT_COMPLETE)
            if kind == protocol.RESULT_COMPLETE:
                return {**resp, "result": {k: v for k, v in result.items() if k != "resultType"}}
            if kind != protocol.RESULT_INPUT_REQUIRED or method not in protocol.INPUT_METHODS:
                logger.warning("MCP %s answered %s with an unknown kind of result", self.name, method)
                return {}
            _delivered(False)
            wanted, state = result.get("inputRequests"), result.get("requestState")
            wanted = wanted if isinstance(wanted, dict) else {}
            asked += len(wanted)
            if asked > MAX_HOST_REQUESTS_PER_CALL or not (wanted or isinstance(state, str)):
                break
            more: dict = {}
            if wanted:
                more["inputResponses"] = {str(key): await self._input(ask) for key, ask in wanted.items()}
            if isinstance(state, str):
                more["requestState"] = state
            if self._halted(include_estop=False):
                break
            msg = {**msg, "params": {**params, **more}}
            guard = check_same_connection
            guard()
        raise _RequestAbandoned(INPUT_REFUSED)

    async def _input(self, ask: object) -> dict:
        """The host's answer to one thing a stateless server asked for.

        A handshake server is told of a declined or cancelled question, because its call is
        already running. Here the call has not started, so it is not sent to say so."""
        method = ask.get("method") if isinstance(ask, dict) else None
        if self.host is None or not isinstance(method, str):
            raise _RequestAbandoned(INPUT_REFUSED)
        self._cancel_reply = None
        result = (await self.host.handle(self, method, ask.get("params"))).get("result")
        if (not isinstance(result, dict) or self._halted()
                or (method == "elicitation/create" and result.get("action") != "accept")):
            raise _RequestAbandoned(INPUT_REFUSED)
        return result

    def _replace_tools(self, listed: list[MCPTool], *, hidden: int = 0, unusable: int = 0,
                       definitions: dict[str, str] | None = None) -> None:
        # A grant belongs to the reviewed definition. Removal must invalidate it
        # even if a later refresh restores the original name and schema.
        with self._consent_lock:
            old = {t.name: t.definition_digest for t in self.tools}
            keep = {t.name for t in listed if old.get(t.name) == t.definition_digest}
            self._once_grants = {k: v for k, v in self._once_grants.items() if k[2] in keep}
            self._session_grants = {k for k in self._session_grants if k[2] in keep}
            self.tools = listed
            self.tools_hidden, self.tools_unusable = hidden, unusable
            self.listed_definitions = dict(definitions or {})

    async def refresh_tools(self) -> bool:
        """List the tools again on the live connection. Consent stays only for a tool whose
        definition did not change. A server that no longer answers the listing keeps no
        tools and is handed to the supervisor to reconnect."""
        async with self._refresh_lock:
            if not self.is_connected():
                self.last_error = "not_connected"
                return False
            link = (self._proc, self._http)
            self.failure_detail = None
            if await self._list_tools(link=link):
                self.last_error = None
                return True
            if (self._proc, self._http) != link:
                return False
            refused = self._only_the_owner_can_end_it()
            self.health.detail = self.failure_detail
            if not refused:
                # No detail: a renewal of the sign-in failed, and that is the reason.
                self.health.lost("tool_discovery_failed" if self.failure_detail else self.last_error)
            elif self.health.state == STATE_CONNECTED:
                self.health.refused(self.last_error or "refused")
            await self._teardown()
            return False

    async def _list_tools(self, link: tuple | None = None) -> bool:
        """Discover the tools. *link* is the connection a refresh started on: an answer
        that arrives after a reconnect replaced it changes nothing."""
        def moved() -> bool:
            return link is not None and (self._proc, self._http) != link

        ttls: list[float] = []

        # Some older peers offer tools without advertising the capability.
        async def page(method, params):
            reply = await self.request(method, params)
            ttl = page_ttl(reply.get("result")) if isinstance(reply, dict) else None
            if ttl is not None:
                ttls.append(ttl)
            error = reply.get("error") if isinstance(reply, dict) else None
            if (not params and "tools" not in self.server_capabilities
                    and isinstance(error, dict) and error.get("code") == -32601):
                return {"result": {"tools": []}}
            return reply

        try:
            tools, cut = await list_all(page, "tools/list", "tools", strict=True)
            if cut:
                raise ResourceError("incomplete_catalog")
            mirrored = self._request_meta is not None and self.transport == TRANSPORT_STREAMABLE_HTTP
            listed, hidden, unusable = self._tools_from(tools, mirrored=mirrored)
            if moved():
                return False
            self.listing = Listing(rows=tools, capabilities=dict(self.server_capabilities), mirrored=mirrored,
                                   ttl=min(ttls, default=DEFAULT_TTL), listed_at=time.time())
            # A listing replaces the previous one (H557): appending made every reconnect
            # (or a tools/list refresh) duplicate each tool.
            self._replace_tools(listed, hidden=hidden, unusable=unusable, definitions=self._definitions(tools))
            self._refresh_utilities()
            if hidden:
                logger.info("MCP server %s: %d tool(s) hidden by the owner's filter", self.name, hidden)
            return True
        except ResourceError as exc:
            if moved():
                return False
            if not self.failure_detail:
                self.failure_detail = getattr(self._http, "last_failure", None) or f"listing:{exc.reason}"
            self._replace_tools([])
            self.utility_tools = []
            self.listing = None
            self.last_error = "tool_discovery_failed"
            return False

    def tool_visible(self, name: str) -> bool:
        """Does the owner's include / exclude filter let *name* through?"""
        text = str(name or "")
        if self.tools_selected is not None and text not in self.tools_selected:
            return False
        if any(fnmatch.fnmatchcase(text, pattern) for pattern in self.tools_deny):
            return False
        if self.tools_allow is None:
            return True
        return any(fnmatch.fnmatchcase(text, pattern) for pattern in self.tools_allow)

    def tool_cost(self, tool_or_name: "MCPTool | str") -> tuple[float | None, str]:
        """Return ``(cost_usd, price_status)`` where ``price_status`` is ``free``, ``metered`` or ``unknown``."""
        if isinstance(tool_or_name, MCPTool):
            tool, name = tool_or_name, tool_or_name.name
        else:
            name = str(tool_or_name or "")
            tool = next((t for t in self.tools if t.name == name), None) or self.utility(name)
        if name in self.tool_costs:
            cost = self.tool_costs[name]
        elif tool is not None and tool._declared_cost is not None:
            cost = tool._declared_cost
        else:
            return None, "unknown"
        return cost, ("free" if cost == 0.0 else "metered")

    def record_audit_event(self, tool: str, outcome: str, detail: str = "") -> None:
        """Record a bounded, secret-redacted MCP audit entry without retaining credentials."""
        from agents.core.security.scanner import SecretScanner

        scanner = SecretScanner()
        clean_tool = scanner.redact(str(tool or ""))[:120]
        clean_outcome = scanner.redact(str(outcome or ""))[:64]
        clean_detail = scanner.redact(str(detail or ""))[:160]
        entry = {
            "timestamp": time.time(),
            "server": self.name,
            "tool": clean_tool,
            "outcome": clean_outcome,
            "detail": clean_detail,
        }
        self.audit_events.append(entry)
        if len(self.audit_events) > 256:
            del self.audit_events[:-256]
        if self.auditor is not None and callable(getattr(self.auditor, "log", None)):
            with suppress(Exception):
                from agents.core.security.types import SecurityEvent, SecurityEventType

                self.auditor.log(SecurityEvent(
                    event_type=SecurityEventType.AUDIT_LOG,
                    timestamp=entry["timestamp"],
                    findings=[],
                    content_preview=f"mcp {self.name}/{clean_tool} {clean_detail}".strip()[:100],
                    action_taken=f"mcp {self.name}/{clean_tool} ({clean_outcome})",
                ))

    def grant_consent(
        self,
        tool_name: str,
        *,
        duration: str = "once",
        expected_definition_digest: str | None = None,
        session_id: str | None = None,
        session_instance: str | None = None,
    ) -> dict[str, Any]:
        """Grant runtime consent for *tool_name* for one call (``once``) or the active session."""
        from agents.core.llm.request_context import current_session

        if duration not in ("once", "session"):
            raise ValueError("invalid_consent_duration")
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ValueError("invalid_tool_name")
        sid = str(session_id if session_id is not None else (current_session() or ""))
        if duration == "session" and not sid:
            raise ValueError("session_id_required")
        inst = str(session_instance or "")
        key = (sid, inst, tool_name)
        with self._consent_lock:
            listed = next((t for t in self.tools if t.name == tool_name), None)
            if listed is None:
                raise ValueError("unlisted_tool")
            if expected_definition_digest is not None and listed.definition_digest != expected_definition_digest:
                raise ValueError("definition_changed")
            if duration == "once":
                self._once_grants[key] = self._once_grants.get(key, 0) + 1
            else:
                self._session_grants.add(key)
        self.record_audit_event(tool_name, "consent_granted", f"duration={duration}")
        return {"ok": True, "server": self.name, "tool": tool_name, "duration": duration}

    def revoke_consent(self, tool_name: str | None = None, *, session_id: str | None = None) -> int:
        """Clear matching in-memory consent grants (never affects spend tallies or audit rows)."""
        removed = 0
        with self._consent_lock:
            # A queued one-use grant may already have left the table.
            self._revocation_epoch += 1
            for key in list(self._once_grants):
                if (tool_name is None or key[2] == tool_name) and (session_id is None or key[0] == session_id):
                    self._once_grants.pop(key, None)
                    removed += 1
            for key in list(self._session_grants):
                if (tool_name is None or key[2] == tool_name) and (session_id is None or key[0] == session_id):
                    self._session_grants.discard(key)
                    removed += 1
        return removed

    def _consume_consent(self, listed: MCPTool, sid: str, inst: str) -> dict | None:
        if not self.require_tool_consent or listed.read_only:
            return None
        key = (sid, inst, listed.name)
        with self._consent_lock:
            if key in self._session_grants:
                return None
            # "Allow once" given without naming a conversation covers one call from any of them.
            for once in (key, ("", "", listed.name)):
                remaining = self._once_grants.get(once, 0)
                if remaining > 0:
                    if remaining == 1:
                        self._once_grants.pop(once, None)
                    else:
                        self._once_grants[once] = remaining - 1
                    return None
        self.record_audit_event(listed.name, "consent_denied", "reason=consent_required")
        return {
            "error": "consent_required",
            "tool": listed.name,
            "server": self.name,
            "allowed_durations": ["once", "session"],
            **DO_NOT_RETRY,
        }

    def _reserve_chat_spend(self, listed: MCPTool, sid: str) -> tuple[dict | None, int, str]:
        if self.max_chat_spend_usd is None:
            return None, 0, ""
        cost, _status = self.tool_cost(listed)
        if cost is None:
            if listed.read_only:
                return None, 0, ""
            self.record_audit_event(listed.name, "spend_denied", "reason=price_unknown")
            return ({
                "error": "spend_limit_exceeded",
                "reason": "price_unknown",
                "tool": listed.name,
                "server": self.name,
                "max_chat_spend_usd": self.max_chat_spend_usd,
                **DO_NOT_RETRY,
            }, 0, "")
        units = round(cost * _USD_SCALE)
        if units <= 0:
            return None, 0, ""
        bucket = sid or "_default"
        cap_units = round(self.max_chat_spend_usd * _USD_SCALE)
        with self._spend_lock:
            spent = self._chat_spend_units.get(bucket, 0)
            if spent + units > cap_units:
                spent_usd = round(spent / _USD_SCALE, 6)
                self.record_audit_event(
                    listed.name,
                    "spend_denied",
                    f"cost={cost} spent={spent_usd} ceiling={self.max_chat_spend_usd}",
                )
                return ({
                    "error": "spend_limit_exceeded",
                    "reason": "chat_ceiling_reached",
                    "tool": listed.name,
                    "server": self.name,
                    "cost_usd": cost,
                    "spent_usd": spent_usd,
                    "max_chat_spend_usd": self.max_chat_spend_usd,
                    **DO_NOT_RETRY,
                }, 0, "")
            self._chat_spend_units.pop(bucket, None)
            self._chat_spend_units[bucket] = spent + units
            while len(self._chat_spend_units) > 1024:
                self._chat_spend_units.pop(next(iter(self._chat_spend_units)))
        return None, units, bucket

    def _refund_chat_spend(self, bucket: str, units: int) -> None:
        if units <= 0 or not bucket:
            return
        with self._spend_lock:
            current = self._chat_spend_units.get(bucket, 0)
            updated = max(0, current - units)
            if updated:
                self._chat_spend_units[bucket] = updated
            else:
                self._chat_spend_units.pop(bucket, None)

    async def call_tool(
        self,
        name: str,
        arguments: dict = None,
        *,
        session_id: str | None = None,
        session_instance: str | None = None,
        expected_definition_digest: str | None = None,
    ) -> Any:
        from agents.core.llm.request_context import current_session

        arguments = arguments or {}
        if not isinstance(arguments, dict):
            return {"error": "bad_args", "tool": name, "server": self.name}
        if not self.tool_visible(name):
            return {"error": "tool_filtered", "tool": name, "server": self.name, **DO_NOT_RETRY}
        if self._waking:
            # H556 — the list below is still the one from before this start. The manager waits
            # for the live one (:meth:`MCPManager.call_tool`); nothing is judged by the old.
            return {"error": "server_not_connected", "tool": name, "server": self.name,
                    "reason": self.health.state}
        listed = next((t for t in self.tools if t.name == name), None) or self.utility(name)
        if listed is None:
            # Only a tool the server listed (and the definition scan saw) may be called:
            # an unlisted name cannot go around the quarantine (review nit).
            return {"error": "trust_denied", "tool": name, "server": self.name,
                    "trust": self.trust, "reason": "unlisted_tool", **DO_NOT_RETRY}
        if expected_definition_digest is not None and listed.definition_digest != expected_definition_digest:
            return {"error": "definition_changed", "tool": name, "server": self.name, **DO_NOT_RETRY}
        if self.quarantined(listed):
            return {"error": "tool_quarantined", "tool": name, "server": self.name,
                    "findings": self.quarantine_reasons(listed), **DO_NOT_RETRY}
        denied = self._trust_denial(name)
        if denied is not None:
            return denied
        blocked = self._tool_call_blocked(name, arguments)
        if blocked is not None:
            return blocked
        sid = str(session_id if session_id is not None else (current_session() or ""))
        inst = str(session_instance or "")
        consent_denied = self._consume_consent(listed, sid, inst)
        if consent_denied is not None:
            return consent_denied
        spend_denied, reserved_units, spend_bucket = self._reserve_chat_spend(listed, sid)
        if spend_denied is not None:
            return spend_denied
        delivery = _Delivery()
        token = _DELIVERY.set(delivery)
        try:
            if self.utility(name) is not None and not any(t.name == name for t in self.tools):
                return await self._call_utility(name, arguments, delivery)
            return await self._call_listed(listed, arguments, delivery, reserved_units)
        except asyncio.CancelledError:
            self._given_up(delivery)
            raise
        finally:
            # However the call ended, a cancellation included.
            _DELIVERY.reset(token)
            if delivery.undone or delivery.waived:
                self._refund_chat_spend(spend_bucket, reserved_units)

    async def _call_listed(self, listed: MCPTool, arguments: dict, delivery: _Delivery,
                           reserved_units: int) -> Any:
        """Send an admitted call of one of the server's own tools and read its answer."""
        name = listed.name
        try:
            mirrored = self._request_meta is not None and self.transport == TRANSPORT_STREAMABLE_HTTP
            with owner_answers() as answers:
                resp = await self._complete(
                    "tools/call", {"name": name, "arguments": arguments},
                    protocol.argument_headers(listed.raw_input_schema, arguments) if mirrored else None)
        except _RequestAbandoned as exc:
            if exc.reason == CONNECTION_LOST:
                return self._not_reached(name)
            self.record_audit_event(name, exc.reason.removeprefix("mcp_"))
            return {"error": exc.reason, "server": self.name, "tool": name, **DO_NOT_RETRY}
        except _ToolAuthorizationChanged:
            self.record_audit_event(name, "consent_denied", "reason=tool_authorization_changed")
            return {"error": "tool_authorization_changed", "server": self.name, "tool": name, **DO_NOT_RETRY}
        if not resp:
            if delivery.undone:
                return self._not_reached(name)
            if not listed.read_only:
                # The peer may have committed the write. Keep its spend reservation.
                self.record_audit_event(name, "write_outcome_unknown")
                return {
                    "error": "mcp_write_outcome_unknown", "retry": False,
                    "server": self.name, "tool": name,
                    "message": "No reply confirmed the action. Check the destination before trying again.",
                }
            delivery.waived = True
            return resp
        if reserved_units > 0 and not delivery.undone:
            self.record_audit_event(name, "spend_charged", f"cost={round(reserved_units / _USD_SCALE, 6)}")
        if "result" in resp:
            # A remote server's text is untrusted: invisible TAG characters can carry an
            # instruction the owner never sees (Hermes absorption 4a).
            # H552 — bounded (blocks, total text) and stripped off the event loop; image,
            # audio and embedded binary blocks go to disk and the model gets a path.
            return with_owner_answers(
                await cache_result_blocks(self.name, await bound_tool_result(resp["result"], server=self.name)),
                answers)
        return with_owner_answers(resp, answers)

    def _not_reached(self, name: str) -> dict:
        self.record_audit_event(name, "connection_lost")
        return {"error": CONNECTION_LOST, "server": self.name, "tool": name,
                "message": "The connection to the server was lost before it could act. "
                           "The action was not done."}

    async def _call_utility(self, op: str, arguments: dict, delivery: _Delivery) -> dict:
        """H552 — run one resource/prompt op; its text comes back scanned and tainted."""
        asked = False

        async def request(method: str, params: dict | None = None) -> dict:
            nonlocal asked
            asked = True
            return await self.request(method, params)

        try:
            return await run_utility(op, arguments, request, server=self.name)
        except ResourceError as exc:
            if delivery.undone and exc.reason in ("mcp_no_response", CONNECTION_LOST):
                return self._not_reached(op)
            delivery.waived = not asked or exc.reason == "mcp_no_response"
            return {"error": exc.reason, "tool": op, "server": self.name}
        except OSError:
            logger.warning("MCP %s: %s could not store a binary block", self.name, op, exc_info=True)
            return {"error": "cache_write_failed", "tool": op, "server": self.name}

    def _trust_denial(self, name: str) -> dict | None:
        """On a read-only server only a tool the server itself marked read-only may run.
        The resource/prompt tools read, so both tiers allow them."""
        if self.trust == TRUST_FULL:
            return None
        tool = next((t for t in self.tools if t.name == name), None) or self.utility(name)
        if tool is not None and tool.read_only:
            return None
        return {
            "error": "trust_denied",
            "tool": name,
            "server": self.name,
            "trust": self.trust,
            "reason": "unlisted_tool" if tool is None else "readOnlyHint_required",
            **DO_NOT_RETRY,
        }

    def _tool_call_blocked(self, name: str, arguments: dict) -> dict | None:
        arg_keys = list(arguments.keys())
        if all(isinstance(k, str) for k in arg_keys):
            arg_keys = sorted(arg_keys)
        payload = {
            "kind": "mcp.tool_call",
            "server": self.name,
            "tool": name,
            "transport": self.transport,
            "args_keys": arg_keys,
        }
        try:
            decision = active_tool_call_contract().evaluate(payload)
        except Exception:
            logger.warning("MCP tool-call contract evaluation failed", exc_info=True)
            return {"error": "contract_error", "tool": name, "server": self.name}
        reason = contract_denial(decision)
        if reason:
            return {"error": reason, "tool": name, "server": self.name, **DO_NOT_RETRY}
        return None

    def _admission(self) -> Callable[[], None]:
        """A check that what admitted a call now still holds when it is sent."""
        catalog, epoch, http = self.tools, self._revocation_epoch, self._http

        def check_admission() -> None:
            if self.tools is not catalog or self._revocation_epoch != epoch or self._http is not http:
                raise _ToolAuthorizationChanged

        return check_admission

    async def _send(self, msg: dict, *, headers: dict | None = None,
                    guard: Callable[[], None] | None = None) -> dict:
        _delivered(False)
        # The transport may queue behind another request. Check again under its
        # write lock, including the HTTP retry after credential renewal.
        http = self._http
        if guard is None and msg.get("method") == "tools/call":
            guard = self._admission()
        if self._request_meta is not None:
            msg = {**msg, "params": protocol.with_meta(msg.get("params"), self._request_meta)}
        if self.transport == TRANSPORT_STREAMABLE_HTTP:
            if http is None:
                logger.warning(f"MCP server {self.name} not connected")
                return {}
            try:
                method = msg.get("method", "")
                cap = MAX_CONTENT_REPLY_BYTES if method in _CONTENT_METHODS else None
                extra = {**({"before_send": guard} if guard else {}),
                         **({"on_send": lambda: _delivered(True)} if _DELIVERY.get() else {}),
                         **({"headers": headers} if headers else {})}
                try:
                    return await self._http_reply(http, await http.request(
                        method, msg.get("params") or {}, max_bytes=cap, **extra))
                except MCPUnauthorized as exc:
                    # G9: the token expired mid-session. A 401 means the server did not act,
                    # so the one retry with the refreshed token cannot run anything twice.
                    _delivered(False)
                    if guard:
                        guard()
                    renewed = self._http is http and await self._renew_bearer(exc.sent)
                    if guard:
                        guard()
                    if not renewed:
                        raise
                    return await self._http_reply(http, await http.request(
                        method, msg.get("params") or {}, max_bytes=cap, **extra))
            except MCPTransportError as exc:
                logger.warning("MCP HTTP call refused (%s): %s", self.name, exc.reason)
                _heard(False)
                self._note_http_failure(http, exc.reason)
                if isinstance(exc, MCPUnauthorized):
                    self._note_access_ended(http, exc.sent)
                return {"error": {"code": -32000, "message": exc.reason}}
        if not self._proc or self._proc.stdin.is_closing():
            logger.warning(f"MCP server {self.name} not connected")
            return {}
        limit = STDIO_LINE_LIMIT if msg.get("method") in _CONTENT_METHODS else STDIO_CALL_LINE_LIMIT
        reply = await self._send_stdio(msg, limit, guard)
        _heard(False)
        return reply

    async def _http_reply(self, http: Any, reply: dict) -> dict:
        _heard(False)
        failure = getattr(http, "last_failure", None)
        if not reply:
            self._note_http_failure(http, "no_answer")
        if self._http is not http:
            return reply
        if reply or failure not in _HTTP_SILENCE:
            # A status such as 429 or 500 is an answer. An open breaker is none, but then
            # nothing was sent.
            if failure != "circuit_open":
                self._unanswered = 0
            return reply
        return await self._no_answer()

    def _note_http_failure(self, http: Any, reason: str) -> None:
        """A live HTTP session that stopped answering: written to the owner's log. One whose
        endpoint cannot be dialled is no longer connected (nothing was sent), so the
        supervisor reconnects it; the call itself is never repeated."""
        detail = getattr(http, "last_failure", None) or None
        if self._http is not http or self.health.state != STATE_CONNECTED:
            return
        self.health.detail = detail
        if detail in ("unreachable", "dns_failed"):
            self.last_error, self.failure_detail = "transport_lost", detail
            http.initialized = False
            self.health.lost("transport_lost")
        elif detail != "session_expired":
            self.health.note("call_failed", reason)

    def _note_access_ended(self, http: Any, sent: str) -> None:
        """D41 — a live server refused the key or the sign-in it was sent, and it cannot be
        renewed: its connection ends here and is not made again until the owner acts. One that
        was sent nothing refused a single request (some list their tools to anybody), and one
        whose renewal may still work keeps its connection."""
        if (self._http is not http or self.health.state != STATE_CONNECTED
                or not (sent or self.secret_headers or self.headers)
                or not _permanent_refusal(self._renewal or "unauthorized")):
            return
        self.last_error, self.failure_detail = self._renewal or "unauthorized", None
        self.health.detail = None
        http.initialized = False
        self.health.refused(self.last_error)

    async def _renew_bearer(self, sent: str) -> bool:
        """G9 — refresh this server's OAuth token after a 401 (one refresh per server at a
        time, shared with every other caller) and put it on the live transport."""
        from agents.core.mcp import oauth_client

        http = self._http
        self._renewal = None
        if http is None or not oauth_client.uses_sign_in(self):
            return False
        refused = sent[7:] if sent.startswith("Bearer ") else ""
        # Carried to its end when the caller stops waiting: the old refresh token may be used up,
        # and only this answer holds the next one.
        renewing = asyncio.ensure_future(oauth_client.access_token(self.name, self.url, rejected=refused,
                                                                   pins=self.oauth))
        _LATE_ANSWERS.add(renewing)
        renewing.add_done_callback(_LATE_ANSWERS.discard)
        token, self._renewal = await asyncio.shield(renewing)
        if not token or self._http is not http or token == refused:
            return False
        for key in [k for k in http.headers if k.lower() == "authorization"]:
            http.headers.pop(key)
        self.output.gave(token)
        http.headers["Authorization"] = f"Bearer {token}"
        return True

    async def _send_stdio(self, msg: dict, line_limit: int,
                          before_send: Callable[[], None] | None = None) -> dict:
        # A second reader waiting on this pipe must leave shared slots for other peers.
        gate = _content_gate() if msg.get("method") in _CONTENT_METHODS else nullcontext()
        async with self._io_lock, gate:
            if before_send:
                before_send()
            if self._proc is None or self._proc.stdin.is_closing():
                return {}
            reader = self._proc.stdout
            buffered = len(getattr(reader, "_buffer", b"") or b"")
            if buffered >= STDIO_IDLE_LINE_LIMIT:
                # Unsolicited output while idle, up to the point asyncio paused the pipe:
                # a server flooding the hub. Drop it rather than read it.
                logger.warning("MCP %s wrote %d unsolicited bytes; disconnecting", self.name, buffered)
                self.last_error = "unsolicited_output"
                self.health.lost("unsolicited_output")
                await self._teardown()
                return {"error": {"code": -32000, "message": "unsolicited_output"}}
            _set_line_limit(reader, line_limit)
            self._last_io = time.time()
            try:
                self._next_id += 1
                req_id = self._next_id
                line = json.dumps({**msg, "id": req_id}) + "\n"
                loop = asyncio.get_running_loop()
                deadline = loop.time() + self.request_timeout
                _delivered(True)
                self._proc.stdin.write(line.encode())
                await asyncio.wait_for(self._proc.stdin.drain(), self.request_timeout)
                # Read until the reply whose id matches ours, skipping
                # notifications and any stale reply from a timed-out call.
                # Bounded so a peer echoing a fixed id can't spin forever.
                host_requests = 0
                stateless = protocol.request_version(msg.get("params")) is not None
                for _ in range(32):
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        return await self._no_answer()
                    try:
                        raw = await asyncio.wait_for(
                            self._proc.stdout.readline(), timeout=remaining
                        )
                    except (ValueError, asyncio.LimitOverrunError):
                        # A line past STDIO_LINE_LIMIT: the reader has dropped part of it,
                        # so the pipe cannot be resynchronised. Drop the connection; the
                        # supervisor reconnects a server the owner wants.
                        logger.warning("MCP %s sent a message over %d bytes; disconnecting",
                                       self.name, line_limit)
                        self.last_error = "message_too_large"
                        self.health.lost("message_too_large")
                        await self._teardown()
                        return {"error": {"code": -32000, "message": "message_too_large"}}
                    if not raw:
                        return await self._no_answer()
                    _heard()
                    try:
                        if len(raw) > _THREAD_PARSE_BYTES:
                            resp = await asyncio.to_thread(json.loads, raw)
                        else:
                            resp = json.loads(raw)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        continue
                    if not isinstance(resp, dict):
                        continue
                    if _is_server_request(resp):
                        if stateless:
                            continue            # H547: such a server may not send requests
                        # H553 — the server asks the client something mid-call (sampling,
                        # elicitation, ping). It is answered here, on the same pipe, and the
                        # time the owner or the model took does not count against our call.
                        host_requests += 1
                        started = loop.time()
                        _heard(False)
                        await self._answer_server_request(
                            resp, refuse=host_requests > MAX_HOST_REQUESTS_PER_CALL)
                        _heard()
                        # Bounded: at most MAX_HOST_REQUESTS_PER_CALL waits extend it.
                        deadline += loop.time() - started
                        continue
                    if resp.get("id") == req_id:
                        self._unanswered = 0
                        return resp
                return {}
            except Exception as e:
                logger.warning(f"MCP error ({self.name}): {e}")
                return await self._no_answer() if isinstance(e, (TimeoutError, OSError)) else {}
            finally:
                self._last_io = time.time()
                # Back to the idle limit: an idle server can park at most ~2 MiB here.
                if self._proc is not None:
                    _set_line_limit(self._proc.stdout, STDIO_IDLE_LINE_LIMIT)

    def _http_notification(self, method: str) -> None:
        """What a server says on its own stream (H553). It may have changed its tools: they are read
        again, at most once in :data:`TOOLS_CHANGED_SECONDS`, and consent stays only for a tool whose
        definition is the same (:meth:`refresh_tools`)."""
        async def read_again() -> None:
            await asyncio.sleep(max(0.0, self._tools_changed_at + TOOLS_CHANGED_SECONDS - time.monotonic()))
            self._tools_changed_at, self._reading_again = time.monotonic(), None
            await self.refresh_tools()

        if method == "notifications/tools/list_changed" and self._reading_again is None:
            self._reading_again = asyncio.get_running_loop().create_task(read_again())
            _LATE_ANSWERS.add(self._reading_again)
            self._reading_again.add_done_callback(_LATE_ANSWERS.discard)

    async def _http_refused_outside_a_call(self, sent: str, renew: bool) -> bool:
        """H553 — the server answered 401 to its own stream or to a late answer. A ping settles whether the
        sign-in is over: it renews it, or ends the connection, as a call does. If the ping is welcome and only
        this is not, the sign-in is renewed for it, when *renew* says that this was not tried yet. True: it was
        tried, and there is no reason to try again."""
        http = self._http
        if http is None or self._stopped() or not await self.ping() or self._http is not http:
            return False
        held = next((value for name, value in http.headers.items() if name.lower() == "authorization"), "")
        if not renew or held != sent:
            return False
        return await self._renew_bearer(sent) or self._renewal is None or _permanent_refusal(self._renewal)

    def _http_answer_again(self, req: dict, out: dict) -> dict:
        """The owner's answer did not arrive and is about to be sent once more. Not after a stop."""
        method = str(req.get("method") or "")
        return MCPHost.refusal(method, "stopped by the owner") if method != "ping" and self._stopped() else out

    def _stopped(self) -> bool:
        return self.host is not None and bool(self.host._halted(self.name))

    async def _http_server_request(self, req: dict) -> dict:
        """H553 — answer a request a Streamable HTTP server sent inside a response stream;
        the transport POSTs the answer and bounds how many it serves per call."""
        method = str(req.get("method") or "")
        if self.protocol_version is None and method != "ping":
            return {"error": {"code": -32000, "message": "MCP handshake incomplete"}}
        if self.host is None:
            return {"error": {"code": -32601, "message": "method not supported by this client"}}
        self._cancel_reply = None
        _heard(False)
        try:
            out = await self.host.handle(self, method, req.get("params"))
            _heard()
            return out
        except asyncio.CancelledError:
            # Review m6 — as on stdio: the call that was waiting ended; the server is told,
            # with the owner's answer if it had already been accepted, else a withdrawal.
            late, self._cancel_reply = self._cancel_reply, None
            http = self._http
            if http is not None and hasattr(http, "post_answer"):
                task = asyncio.get_running_loop().create_task(http.post_answer(
                    req, late or MCPHost.refusal(method, "the request was withdrawn")))
                _LATE_ANSWERS.add(task)
                task.add_done_callback(_LATE_ANSWERS.discard)
            raise
        except Exception:
            logger.warning("MCP %s: answering %s failed", self.name, method[:60], exc_info=True)
            return {"error": {"code": -32603, "message": "internal error"}}

    async def _answer_server_request(self, req: dict, *, refuse: bool = False) -> None:
        method = str(req.get("method") or "")
        if self.protocol_version is None and method != "ping":
            out = {"error": {"code": -32000, "message": "MCP handshake incomplete"}}
        elif self.host is None:
            out = {"error": {"code": -32601, "message": "method not supported by this client"}}
        elif refuse and method != "ping":
            out = MCPHost.refusal(method, "too many requests in one call")
        else:
            self._cancel_reply = None
            try:
                out = await self.host.handle(self, method, req.get("params"))
            except asyncio.CancelledError:
                # The call that was waiting ended (the tool loop's deadline, a stop): tell
                # the server so it does not wait forever, then let the cancel go on. If
                # the owner's answer had already been accepted, that answer is sent.
                late, self._cancel_reply = self._cancel_reply, None
                self._write_reply(req, late or MCPHost.refusal(method, "the request was withdrawn"))
                raise
            except Exception:
                logger.warning("MCP %s: answering %s failed", self.name, method[:60], exc_info=True)
                out = {"error": {"code": -32603, "message": "internal error"}}
        self._write_reply(req, out)
        try:
            await asyncio.wait_for(self._proc.stdin.drain(), self.request_timeout)
        except TimeoutError:
            raise
        except Exception:
            logger.warning("MCP %s: reply to %s not written", self.name, method[:60])

    def _write_reply(self, req: dict, out: dict) -> None:
        try:
            line = json.dumps({"jsonrpc": "2.0", "id": req.get("id"), **out}) + "\n"
            self._proc.stdin.write(line.encode())
        except Exception:
            logger.warning("MCP %s: reply not written", self.name)

    async def ping(self) -> bool:
        """Keepalive (H556): False when the server did not answer within PING_SECONDS.

        D41: a server that does not know ``ping`` answers with a refusal, and that is an answer:
        it reads, it replies, and its tools stay. Any other error is settled by reading its list
        of tools. A tool is never called to see whether a server is well."""
        last_io = self._last_io

        async def ask(method: str) -> dict:
            try:
                return await asyncio.wait_for(
                    self._send({"jsonrpc": "2.0", "method": method, "params": {}, "id": 0}), PING_SECONDS)
            except TimeoutError:
                return {}

        # The stateless protocol has no ping; discovery is its read without an effect (H547).
        method = "ping" if self._request_meta is None else "server/discover"
        resp = await ask(method)
        error = resp.get("error")
        alive = "result" in resp
        # Without its process the error is this client's own: the connection was dropped.
        if method == "ping" and isinstance(error, dict) and self._proc is not None:
            alive = error.get("code") in _PING_UNSUPPORTED or "result" in await ask("tools/list")
            if alive and self.ping_supported:
                self.ping_supported = False
                logger.info("MCP server %s does not support ping; its refusal counts as an answer", self.name)
        # A keepalive is not use: it must not hold off the idle recycling (H556).
        self._last_io = last_io
        return alive

    async def _teardown(self) -> None:
        """Stop the transport without changing whether the owner wants the server up."""
        self._clear_agreement()
        if self._lease is not None:
            lease, self._lease = self._lease, None
            await self.host.gateway.detach(lease)
        self.raw_credentials = []
        self._network = None
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            self._stderr_task = None
        if self._proc:
            proc, self._proc = self._proc, None
            self._spawned_at = None
            try:
                with suppress(TimeoutError, ProcessLookupError, AttributeError):
                    await process_guard.terminate_group(proc, grace=self.close_grace)
            finally:
                process_guard.disarm_watchdog(getattr(proc, "_mcp_watch", None))
                # Even a cancelled shutdown must release pipes paused on a full buffer.
                transport = getattr(proc, "_transport", None)
                if transport is not None:
                    with suppress(Exception):
                        transport.close()
            logger.info(f"MCP server closed: {self.name}")
        if self._http is not None:
            http, self._http = self._http, None
            # The goodbye to a remote that hangs is not waited for longer than a process.
            with suppress(TimeoutError):
                await asyncio.wait_for(http.close(), self.close_grace)
            logger.info(f"MCP server closed: {self.name}")

    async def close(self):
        """The owner's disconnect: stop the transport and stop reconnecting. A connect in
        flight sees the bumped epoch and undoes itself."""
        self.wanted = False
        self._epoch += 1
        self.revoke_consent()
        self.health.stopped()
        await self._teardown()
        if self._dropping is not None and not self._dropping.done():
            await asyncio.wait({self._dropping}, timeout=self.close_grace)
            self._dropping.cancel()             # still stopping: its processes are killed now
            await asyncio.wait({self._dropping}, timeout=self.close_grace)
        self._forget_catalog()

    def _forget_catalog(self) -> None:
        """Offer nothing of what this server listed: the owner does not want it up."""
        self._replace_tools([])
        self.utility_tools = []
        self.listing = None
        self.server_capabilities = {}


def _reload_tool_snapshot(server: MCPServer) -> dict[tuple[str, bool], tuple[bytes, ...]]:
    """Freeze listed definitions, including duplicate names, without publishing schemas."""
    groups: dict[tuple[str, bool], list[bytes]] = {}
    for tool in server.all_tools():
        definition = json.dumps((tool.description, tool.input_schema, tool.annotations),
                                sort_keys=True, ensure_ascii=True, default=str)
        digest = hashlib.sha256(definition.encode("utf-8")).digest()
        groups.setdefault((tool.name, tool.utility), []).append(digest)
    return {key: tuple(sorted(values)) for key, values in groups.items()}


def _saved_row(srv: MCPServer) -> dict:
    """The effective persisted fields, excluding connection and tool state."""
    return {
        "name": srv.name, "transport": srv.transport, "command": srv.command,
        "url": srv.url, "cwd": srv.cwd, "trust": srv.trust,
        **({"grant_id": srv.grant_id} if srv.grant_id else {}),
        **({"imported": srv.imported} if srv.imported else {}),
        "tools_allow": srv.tools_allow, "tools_deny": srv.tools_deny,
        **({"tools_selected": list(srv.tools_selected)} if srv.tools_selected is not None else {}),
        "sampling": srv.sampling.to_config(), "elicitation": srv.elicitation.to_config(),
        **({"auth": srv.auth} if srv.auth != "none" else {}),
        **({"env": dict(srv.env)} if srv.env and srv.origin else {}),
        **({"env": deepcopy(srv.declared_env)} if srv.declared_env is not None else {}),
        **({"secret_env": list(srv.secret_env)} if srv.secret_env else {}),
        **({"secret_headers": dict(srv.secret_headers)} if srv.secret_headers else {}),
        **({"oauth": dict(srv.oauth)} if srv.oauth else {}),
        **({"origin": dict(srv.origin)} if srv.origin else {}),
        **({"accepted_definitions": dict(srv.accepted_definitions)}
           if srv.accepted_definitions else {}),
        **{key: (list(value) if isinstance(value, list) else (dict(value) if isinstance(value, dict) else value))
           for key, value in sorted(srv.options.items())},
    }


def _effective_saved_row(srv: MCPServer) -> dict:
    """Include historical in-memory HTTP headers when comparing live authority."""
    row = _saved_row(srv)
    if srv.headers:
        row["_runtime_headers"] = dict(srv.headers)
    return row


def _reload_tool_label(key: tuple[str, bool]) -> str:
    return f"{key[0]} (utility)" if key[1] else key[0]


class MCPManager:
    def __init__(self, *, host: MCPHost | None = None, policy: ReconnectPolicy | None = None):
        self.servers: dict[str, MCPServer] = {}
        #: H549 — servers started only to be looked at before they are saved (:mod:`.review`):
        #: never in :attr:`servers`, so no turn is offered one and none is persisted.
        self.under_review: list[MCPServer] = []
        #: Built-in governed tool names an MCP tool may never answer to (H557).
        self.reserved_names: frozenset[str] = frozenset()
        #: H553 — approval queue, model router and kill switch for server-initiated requests.
        self.host: MCPHost = host or MCPHost()
        #: H556 — the reconnect numbers every server's health record uses.
        self.policy = policy or ReconnectPolicy()
        self.auditor: Any = None
        self.connect_concurrency = CONNECT_CONCURRENCY
        self.keepalive_interval = KEEPALIVE_INTERVAL
        self._supervisor: asyncio.Task | None = None
        #: H556 — tool lists kept between runs, for servers started at their first use.
        self.schema_cache = SchemaCache()
        #: The connect in flight per server: everyone who needs it waits for this one, and
        #: one caller giving up does not stop it.
        self._wakes: dict[MCPServer, asyncio.Task] = {}
        #: The supervisor's pass in flight per server: a hung one holds only itself.
        self._tending: dict[MCPServer, asyncio.Task] = {}
        self._boot: asyncio.Task | None = None
        #: The boot's sweep of server groups that a killed hub left, and the servers whose
        #: group it is stopping (None until it has looked).
        self._reaping: asyncio.Task | None = None
        self._orphans: frozenset[str] | None = None
        self._last_ping: dict[str, float] = {}
        self._reload_lock = threading.Lock()
        # A saved-config close that outlives its caller remains owned here. A
        # replacement cannot connect while the prior transport may still be live.
        self._saved_closing: dict[str, asyncio.Task] = {}

    def attach_host(self, host: MCPHost) -> None:
        self.host = host
        for srv in self.servers.values():
            srv.host = host

    def _adopt(self, srv: "MCPServer") -> "MCPServer":
        """Give a server the manager's host and reconnect policy (idempotent)."""
        srv.host = self.host
        if self.auditor is not None and getattr(srv, "auditor", None) is None:
            srv.auditor = self.auditor
        if srv.health.policy is not self.policy:
            srv.health.policy = self.policy
        return srv

    def _halted(self, server: str | None = None) -> str | None:
        return halted(self.host.kill_switch(), "mcp", server=server)

    def reserve_names(self, names) -> None:
        """Declare the built-in tool names a third-party MCP tool may never shadow."""
        self.reserved_names = frozenset(str(n) for n in (names or ()) if str(n))

    def _provider_index(self) -> dict[str, tuple["MCPServer", MCPTool]]:
        """Model-facing name → (server, tool), collision-free.

        Pairs that sanitize to the same name are re-named with a digest of their raw
        pair; any name still shared after that is withheld from every holder (fail
        closed) instead of silently routing to whichever server came first.
        """
        pairs: list[tuple[MCPServer, MCPTool]] = []
        listed: set[tuple[str, str]] = set()
        for srv in self.servers.values():
            for tool in srv.all_tools():
                # The same (server, tool) listed twice is one tool, not a collision: the
                # first entry answers to it, as it does for dispatch.
                key = (srv.name, tool.name)
                if key in listed:
                    continue
                listed.add(key)
                pairs.append((srv, tool))
        counts: dict[str, int] = {}
        for _srv, tool in pairs:
            counts[tool.provider_name] = counts.get(tool.provider_name, 0) + 1
        named: list[tuple[str, MCPServer, MCPTool]] = []
        for srv, tool in pairs:
            name = tool.provider_name
            if counts[name] > 1:
                name = mcp_provider_name(tool.server, tool.name, hashed=True)
            named.append((name, srv, tool))
        final: dict[str, int] = {}
        for name, _srv, _tool in named:
            final[name] = final.get(name, 0) + 1
        index: dict[str, tuple[MCPServer, MCPTool]] = {}
        for name, srv, tool in named:
            if final[name] > 1:
                logger.warning("MCP tool name %s is ambiguous after sanitizing; withheld", name)
                continue
            index[name] = (srv, tool)
        return index

    def model_tools(self, reserved_names=None) -> list[dict[str, Any]]:
        """The MCP tools as model-offer rows (H557): provider-legal ``name``, the
        registration-normalized ``input_schema``, ``gated`` unless the server declared
        the tool read-only, and ``untrusted_output`` always (third-party output).

        A row whose name equals a built-in governed tool name (``reserved_names`` plus
        :meth:`reserve_names`) is withheld — a third-party tool never shadows one — and
        so is a tool the server's trust tier refuses (a mutating tool on a read-only
        server), which every call would fail on.
        """
        reserved = self.reserved_names | frozenset(str(n) for n in (reserved_names or ()))
        rows: list[dict[str, Any]] = []
        for name, (srv, tool) in self._provider_index().items():
            if not srv.offered():
                # Keep the last catalog for reconnect routing, but do not offer it.
                continue
            if name in reserved:
                logger.warning("MCP tool %s shadows a built-in tool name; withheld", name)
                continue
            if srv._trust_denial(tool.name) is not None:
                # The owner's trust tier would refuse every call: never offer it.
                continue
            if srv.quarantined(tool):
                # H555: its description or schema matched the definition scan.
                continue
            rows.append({
                "name": name,
                "description": tool.description,
                "input_schema": tool.input_schema,
                "gated": not tool.read_only,
                "untrusted_output": True,
                # H547 — the owner said this server takes concurrent calls; only its
                # read-only tools may then run beside others in one model turn.
                "parallel_safe": bool(srv.supports_parallel_tool_calls and tool.read_only),
                "server": srv.name,
                "tool": tool.name,
                "qualified_name": tool.qualified_name,
                "definition_digest": tool.definition_digest,
                **({"utility": True} if tool.utility else {}),
                # G11 (H545): only for a server an editor handed over for one conversation.
                **({"session_scope": srv.session_scope} if srv.session_scope else {}),
                **({"grant_id": srv.grant_id} if srv.grant_id else {}),
            })
        return rows

    def register(self, server: MCPServer):
        self.servers[server.name] = self._adopt(server)

    # ── H556: parallel bounded connects, reconnect with backoff, keepalive ──

    @staticmethod
    @asynccontextmanager
    async def _slot(gate: asyncio.Semaphore):
        """A place in *gate*, given back after CONNECT_SLOT_SECONDS at the latest."""
        await gate.acquire()
        held = True

        def release() -> None:
            nonlocal held
            if held:
                held = False
                gate.release()

        timer = asyncio.get_running_loop().call_later(CONNECT_SLOT_SECONDS, release)
        try:
            yield
        finally:
            timer.cancel()
            release()

    async def _connect_one(self, srv: MCPServer, gate: asyncio.Semaphore, *,
                           supervised: bool = False,
                           pre_connect: Callable[[], Awaitable[bool]] | None = None) -> bool:
        # A copy of this server that a killed hub left is stopped first: two would race for
        # the same files or account.
        while (self._reaping is not None and not self._reaping.done()
               and (self._orphans is None or srv.name in self._orphans)):
            await asyncio.wait({self._reaping}, timeout=0.05)
        async with self._slot(gate):
            if srv.name in self._saved_closing:
                return False
            self._adopt(srv)
            await warm_cleaner()          # build the cleaner's character table off the loop
            if pre_connect is not None:
                try:
                    permitted = bool(await pre_connect())
                except asyncio.CancelledError:
                    raise
                except Exception:
                    return False
                if (not permitted or self.servers.get(srv.name) is not srv
                        or srv.name in self._saved_closing or (supervised and not srv.wanted)):
                    return False
            try:
                # Whoever asked marked it wanted; the owner may have disconnected it while it waited here.
                ok = await srv.connect(require_wanted=True)
            except Exception as e:                       # connect() records; this is a last net
                logger.warning(f"MCP connect failed ({srv.name}): {type(e).__name__}")
                return False
            if self.servers.get(srv.name) is not srv:
                # Removed while connecting: never leave a child running outside `servers`.
                await srv.close()
                return False
            if ok:
                await self._save_listing(srv)
            return ok

    async def _save_listing(self, srv: MCPServer) -> None:
        """Keep what *srv* just listed for the next start (never a reason to fail a connect)."""
        listing = srv.listing
        if listing is None or srv.session_scope is not None:
            return
        try:
            await asyncio.to_thread(lambda: self.schema_cache.save(
                srv.name, srv.connection_fingerprint(), listing))
        except Exception as exc:
            logger.warning("MCP server %s: its tool list was not saved (%s)", srv.name, type(exc).__name__)

    async def register_saved(self, *, now: float | None = None) -> list[str]:
        """Offer the servers whose saved tool list still stands, without starting them; each
        starts at its first use. Returns their names; the others must be connected."""
        chosen = [srv for srv in self.servers.values()
                  if srv.lazy_connect and srv.session_scope is None and srv.health.state == STATE_IDLE
                  and not srv.imported
                  and transport_allowed(srv.transport)]

        def read() -> dict[str, tuple[Listing, list[MCPTool], int, int]]:
            wanted = {srv.name: srv.connection_fingerprint() for srv in chosen if not srv.config_findings()}
            by_name = {srv.name: srv for srv in chosen}
            out = {}
            for name, listing in self.schema_cache.load(wanted, now=now).items():
                with suppress(ResourceError, TypeError, AttributeError):
                    out[name] = (listing, *by_name[name]._tools_from(listing.rows, mirrored=listing.mirrored))
            return out

        if not chosen:
            return []
        try:
            found = await asyncio.to_thread(read)
        except Exception:
            logger.warning("saved MCP tool lists not read; servers are connected instead", exc_info=True)
            return []
        done = []
        for srv in chosen:
            # The owner may have connected, disconnected or removed it meanwhile.
            if srv.name in found and self.servers.get(srv.name) is srv and srv._epoch == 0 \
                    and srv.health.state == STATE_IDLE and not srv.wanted:
                self._adopt(srv)
                srv.adopt_saved(*found[srv.name])
                done.append(srv.name)
        if done:
            logger.info("MCP: %d server(s) offered from their saved tool list; each starts at its "
                        "first use", len(done))
        return done

    def _start(self, srv: MCPServer, gate: asyncio.Semaphore | None = None, *, supervised: bool = True,
               pre_connect: Callable[[], Awaitable[bool]] | None = None) -> asyncio.Task:
        """Connect *srv* in a task of its own, kept in :attr:`_wakes` until it ends. Every connect
        the manager makes goes through here, so that whoever needs the server finds it."""
        task = asyncio.get_running_loop().create_task(self._connect_one(
            srv, gate or asyncio.Semaphore(1), supervised=supervised, pre_connect=pre_connect))
        self._wakes[srv] = task
        task.add_done_callback(
            lambda done: self._wakes.pop(srv, None) if self._wakes.get(srv) is done else None)
        return task

    def _starting(self, srv: MCPServer) -> bool:
        return srv in self._wakes or srv._connect_lock.locked()

    @staticmethod
    def _connected_by(task: asyncio.Task) -> bool:
        return not task.cancelled() and task.exception() is None and bool(task.result())

    async def _wake(self, srv: MCPServer, gate: asyncio.Semaphore | None = None, *,
                    supervised: bool = True) -> bool:
        """Connect *srv*, or wait for the connect already running. A caller that is cancelled
        leaves the connect to the others."""
        task = self._wakes.get(srv)
        if task is None or task.done():
            task = self._start(srv, gate, supervised=supervised)
        await asyncio.wait({task})
        return self._connected_by(task)

    async def _reconnect(self, srv: MCPServer, gate: asyncio.Semaphore,
                         pre_connect: Callable[[], Awaitable[bool]] | None = None) -> bool:
        """A reload's own connect of a server that is not starting already (:meth:`_starting`).
        Calls made meanwhile wait for it; cancelling the reload cancels it, and the reload ends
        after its teardown."""
        task = self._start(srv, gate, pre_connect=pre_connect)
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            task.cancel()
            while not task.done():
                with suppress(asyncio.CancelledError):
                    await asyncio.wait({task})
            raise
        return self._connected_by(task)

    async def remove_server(self, name: str) -> bool:
        """The owner removes a server: closed in every state (connected, connecting,
        backing off), so no child is left running outside :attr:`servers`."""
        srv = self.servers.pop(name, None)
        if srv is None:
            return False
        await srv.close()
        with suppress(Exception):       # an entry that stays is not used and runs out
            await asyncio.to_thread(self.schema_cache.forget, name)
        return True

    async def replace_server(self, old: MCPServer, new: MCPServer) -> bool:
        """The owner edited a server: *new* answers to its name from here on and *old* is
        closed in every state, a connect in flight included. False when *old* is no longer
        the server of that name (another edit or a remove came first)."""
        if self.servers.get(old.name) is not old or old.name in self._saved_closing:
            return False
        new.health.history.extend(old.health.history)
        new.health.note("edited")
        with old._spend_lock:
            # What a chat already spent still counts against the ceiling.
            new._chat_spend_units = dict(old._chat_spend_units)
        self.register(new)
        await old.close()
        return True

    async def refresh_tools(self, name: str) -> dict:
        """List one connected server's tools again, without reconnecting it."""
        srv = self.servers.get(name)
        if srv is None:
            return {"status": "not_found"}
        stop = self._halted(name)
        if stop:
            return {"status": "halted", "reason": stop}
        if not srv.is_connected():
            return {"status": "not_connected"}
        before = _reload_tool_snapshot(srv)
        ok = await srv.refresh_tools()
        if ok:
            await self._save_listing(srv)
        after = _reload_tool_snapshot(srv)
        old, now = set(before), set(after)
        return {"status": "refreshed" if ok else "failed",
                "added": sorted(_reload_tool_label(k) for k in now - old),
                "removed": sorted(_reload_tool_label(k) for k in old - now),
                "changed": sorted(_reload_tool_label(k) for k in old & now if before[k] != after[k]),
                "unchanged": sum(before[k] == after[k] for k in old & now)}

    async def connect_all(self, names=None) -> dict[str, bool]:
        """Connect every server (or *names*) at once, at most :attr:`connect_concurrency`
        in flight. Each connect has its own deadline (``connect_timeout``), so one hung
        server costs its own slot, never the others' answers. Under a stop none is started; the
        supervisor connects them once it is lifted."""
        chosen = [srv for name, srv in self.servers.items() if names is None or name in names]
        for srv in chosen:
            srv.wanted = True                            # the owner's (or autoconnect's) ask
        if self._halted():
            logger.warning("MCP connect_all refused: %s", self._halted())
            return {}
        gate = asyncio.Semaphore(max(1, int(self.connect_concurrency)))
        results = await asyncio.gather(*(self._wake(srv, gate, supervised=False) for srv in chosen))
        return {srv.name: bool(ok) for srv, ok in zip(chosen, results, strict=True)}

    async def connect_server(self, name: str) -> bool:
        srv = self.servers.get(name)
        if srv is None:
            return False
        srv.wanted = True                                # only the owner sets this
        srv.imported = ""        # asked for here, so one of theirs, also when it comes up only later
        if srv.transport == TRANSPORT_STREAMABLE_HTTP:
            # The owner asks now: a breaker left open by earlier failures must not answer
            # in the endpoint's place.
            get_circuit_breaker(f"http_client:mcp:{name}").record_success()
        joined = srv in self._wakes
        ok = await self._wake(srv, supervised=False)
        if not ok and joined and srv.wanted and srv.last_error == "closed_by_owner":
            # It joined a connect the owner's last disconnect had already undone.
            ok = await self._wake(srv, supervised=False)
        return ok

    async def reload_wanted(self) -> dict:
        """Refresh wanted configured servers, preserving owner disconnect intent.

        This is a live connection/tool refresh, not a saved-config read. A concurrent
        reload returns busy. Cancellation waits for each connect's teardown before
        releasing the single-flight lock.
        """
        if not self._reload_lock.acquire(blocking=False):
            return {"status": "busy", "servers": {}}
        try:
            stopped = self._halted()
            if stopped:
                return {"status": "halted", "reason": stopped, "servers": {}}
            selected = list(self.servers.items())
            gate = asyncio.Semaphore(max(1, int(self.connect_concurrency)))
            async def refresh(name: str, srv: MCPServer) -> dict:
                before = _reload_tool_snapshot(srv)
                connected_before = srv.is_connected()
                status = ""
                if srv.session_scope:
                    status = "skipped_session"
                elif self.servers.get(name) is not srv:
                    status = "removed"
                elif not srv.wanted:
                    status = "skipped_unwanted"
                elif self._halted(name) or srv._halted():
                    status = "skipped_halted"
                elif self._starting(srv):
                    status = "skipped_busy"
                else:
                    epoch = srv._epoch
                    ok = await self._reconnect(srv, gate)
                    if self.servers.get(name) is not srv:
                        status = "removed"
                    elif not srv.wanted or srv._epoch != epoch:
                        status = "disconnected_by_owner"
                    elif self._halted(name) or srv._halted():
                        status = "skipped_halted"
                    elif ok and srv.is_connected():
                        status = "refreshed"
                    elif srv.is_connected():
                        status = "failed_retained"
                    else:
                        status = "failed_disconnected"
                after = _reload_tool_snapshot(srv) if self.servers.get(name) is srv else {}
                old, new = set(before), set(after)
                return {
                    "status": status,
                    "connected_before": connected_before,
                    "connected_after": srv.is_connected() if self.servers.get(name) is srv else False,
                    "added": sorted(_reload_tool_label(k) for k in new - old),
                    "removed": sorted(_reload_tool_label(k) for k in old - new),
                    "changed": sorted(_reload_tool_label(k) for k in old & new
                                      if before[k] != after[k]),
                    "unchanged": sum(before[k] == after[k] for k in old & new),
                    "reason": str(srv.last_error or "") if status.startswith("failed") else "",
                }

            tasks: dict[str, asyncio.Task] = {}
            async with asyncio.TaskGroup() as group:
                for name, srv in selected:
                    tasks[name] = group.create_task(refresh(name, srv))
            return {"status": "ok", "servers": {name: task.result() for name, task in tasks.items()}}
        finally:
            self._reload_lock.release()

    def _saved_reload_state(self) -> tuple:
        """Bind a preview to exact live objects and owner connection intent."""
        rows = {name: _effective_saved_row(srv) for name, srv in self.servers.items()
                if not srv.session_scope}
        return tuple(sorted((name, id(srv), srv._epoch, bool(srv.wanted),
                             srv.session_scope, config_digest(rows.get(name, {})))
                            for name, srv in self.servers.items()))

    def prepare_saved_reload(self, configs: list[dict]) -> SavedReloadPlan:
        """Preview effective, already load-set-filtered rows without connecting."""
        if self._saved_closing:
            raise SavedReloadRefused("cleanup_pending")
        parsed, encoded = _saved_candidates(configs)
        if set(parsed) & {name for name, srv in self.servers.items() if srv.session_scope}:
            raise SavedReloadRefused("session_name_collision")
        live_rows = {name: _effective_saved_row(srv) for name, srv in self.servers.items()
                     if not srv.session_scope}
        candidate_rows = {name: _effective_saved_row(srv) for name, srv in parsed.items()}
        old, new = set(live_rows), set(candidate_rows)
        changed = {name for name in old & new
                   if config_digest(live_rows[name]) != config_digest(candidate_rows[name])}
        state = self._saved_reload_state()
        fingerprint = hashlib.sha256(json.dumps(
            [id(self), hashlib.sha256(encoded).hexdigest(), state],
            sort_keys=True, default=str).encode()).hexdigest()
        return SavedReloadPlan(
            fingerprint,
            {"added": len(new - old), "removed": len(old - new),
             "changed": len(changed), "unchanged": len(old & new) - len(changed)},
            self, parsed, state,
        )

    async def apply_saved_reload(self, plan: SavedReloadPlan, *, still_current) -> dict:
        """Reconcile one confirmed preview; later owner decisions always win."""
        from agents.core import safe_mode

        if not self._reload_lock.acquire(blocking=False):
            return {"status": "busy", "servers": {}}
        rows: dict[str, dict] = {}

        async def current() -> bool:
            try:
                return bool(await still_current())
            except Exception:
                return False

        def live() -> bool:
            return (isinstance(plan, SavedReloadPlan) and plan._manager is self
                    and self._saved_reload_state() == plan._state)

        def stopped(name: str | None = None) -> bool:
            return bool(safe_mode.enabled() or self._halted(name))

        def report(name: str, old: MCPServer | None, status: str,
                   before: dict | None = None) -> dict:
            prior = before if before is not None else (_reload_tool_snapshot(old) if old else {})
            now = self.servers.get(name)
            after = _reload_tool_snapshot(now) if now is not None and not now.session_scope else {}
            former, latter = set(prior), set(after)
            return {"status": status, "connected_before": bool(old and old.is_connected()),
                    "connected_after": bool(now and now.is_connected()),
                    "added": sorted(_reload_tool_label(k) for k in latter - former),
                    "removed": sorted(_reload_tool_label(k) for k in former - latter),
                    "changed": sorted(_reload_tool_label(k) for k in former & latter
                                      if prior[k] != after[k]),
                    "unchanged": sum(prior[k] == after[k] for k in former & latter)}

        async def revoke_cancelled_connection(name: str, srv: MCPServer, epoch: int) -> None:
            """Own cleanup through repeated cancellation; leave newer intent alone."""
            if (self.servers.get(name) is not srv or
                    not (srv._epoch == epoch or (srv._epoch == epoch + 1 and not srv.wanted))):
                return
            close = asyncio.create_task(srv.close())
            self._saved_closing[name] = close
            while not close.done():
                try:
                    await asyncio.shield(close)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            try:
                close.result()
            except BaseException:
                return  # quarantine the failed close; never reconnect this name
            if self._saved_closing.get(name) is close:
                self._saved_closing.pop(name, None)

        try:
            if self._saved_closing or not live() or not await current():
                return {"status": "stale", "servers": {}}
            if stopped():
                return {"status": "halted", "servers": {}}
            selected = dict(plan._candidates)
            existing = {name: srv for name, srv in self.servers.items()
                        if not srv.session_scope}
            gate = asyncio.Semaphore(max(1, int(self.connect_concurrency)))
            overall = "ok"
            for name in sorted(set(existing) | set(selected)):
                old = existing.get(name)
                candidate = selected.get(name)
                expected = next((entry for entry in plan._state if entry[0] == name), None)
                actual = next((entry for entry in self._saved_reload_state() if entry[0] == name), None)
                if (actual != expected or (old is None and name in self.servers)
                        or (old is not None and self.servers.get(name) is not old)):
                    overall = "partial"
                    rows[name] = report(name, old, "owner_changed")
                    continue
                before = _reload_tool_snapshot(old) if old is not None else {}
                was_connected = bool(old and old.is_connected())
                was_wanted = bool(old and old.wanted)
                prior_epoch = old._epoch if old is not None else None
                status = ""
                if not await current() or stopped(name):
                    overall = "partial"
                    status = "halted" if stopped(name) else "stale"
                elif (next((entry for entry in self._saved_reload_state()
                            if entry[0] == name), None) != expected):
                    overall = "partial"
                    status = "owner_changed"
                elif old is None or candidate is None or (old is not None and
                        config_digest(_effective_saved_row(old))
                        != config_digest(_effective_saved_row(candidate))):
                    if old is not None:
                        close = asyncio.create_task(old.close())
                        self._saved_closing[name] = close

                        def close_done(task, server_name=name):
                            try:
                                failure = task.exception()
                            except asyncio.CancelledError:
                                failure = True
                            if failure is None and self._saved_closing.get(server_name) is task:
                                self._saved_closing.pop(server_name, None)

                        close.add_done_callback(close_done)
                        cancelled = False
                        while not close.done():
                            try:
                                await asyncio.wait_for(asyncio.shield(close),
                                                       timeout=SAVED_RELOAD_CLOSE_SECONDS)
                            except TimeoutError:
                                overall = "partial"
                                status = "failed_close_timeout"
                                break
                            except asyncio.CancelledError:
                                # Repeated cancellation still cannot detach teardown.
                                cancelled = True
                            except Exception:
                                break
                        if cancelled:
                            while not close.done():
                                try:
                                    await asyncio.shield(close)
                                except asyncio.CancelledError:
                                    continue
                            with suppress(Exception):
                                close.result()
                            raise asyncio.CancelledError
                        if not status:
                            try:
                                close.result()
                            except Exception:
                                overall = "partial"
                                status = "failed_close"
                            else:
                                if self._saved_closing.get(name) is close:
                                    self._saved_closing.pop(name, None)
                    if not status:
                        if (not await current() or stopped(name)
                                or (old is None and name in self.servers)
                                or (old is not None and (self.servers.get(name) is not old
                                    or old._epoch != prior_epoch + 1 or old.wanted))):
                            overall = "partial"
                            status = "owner_changed_or_halted"
                        elif candidate is None:
                            self.servers.pop(name, None)
                            status = "removed"
                        else:
                            self.register(candidate)
                            status = "added" if old is None else "replaced"
                            if was_wanted and not stopped(name):
                                candidate.wanted = True
                                epoch = candidate._epoch

                                async def replacement_current(server_name=name, server=candidate,
                                                              expected_epoch=epoch) -> bool:
                                    authorized = await current()
                                    return bool(authorized and self.servers.get(server_name) is server
                                                and server._epoch == expected_epoch and server.wanted
                                                and not stopped(server_name))

                                try:
                                    ok = await self._reconnect(candidate, gate, replacement_current)
                                    authorized = await current()
                                    if (self.servers.get(name) is not candidate
                                            or candidate._epoch != epoch or not candidate.wanted):
                                        overall = "partial"
                                        status = "owner_changed"
                                    elif not authorized or stopped(name):
                                        await candidate.close()
                                        overall = "partial"
                                        status = "halted_after_connect"
                                    elif not ok:
                                        overall = "partial"
                                        status = "failed_connect"
                                except asyncio.CancelledError:
                                    await revoke_cancelled_connection(name, candidate, epoch)
                                    raise
                else:
                    status = "skipped_unwanted" if old is not None and not old.wanted else "unchanged"
                    if old is not None and old.wanted and not self._starting(old):
                        epoch = old._epoch

                        async def unchanged_current(server_name=name, server=old,
                                                    expected_epoch=epoch) -> bool:
                            authorized = await current()
                            return bool(authorized and self.servers.get(server_name) is server
                                        and server._epoch == expected_epoch and server.wanted
                                        and not stopped(server_name))

                        try:
                            ok = await self._reconnect(old, gate, unchanged_current)
                            authorized = await current()
                            if self.servers.get(name) is not old or old._epoch != epoch or not old.wanted:
                                overall = "partial"
                                status = "owner_changed"
                            elif not authorized or stopped(name):
                                if ok and self.servers.get(name) is old and old._epoch == epoch:
                                    await old.close()
                                overall = "partial"
                                status = "halted_after_connect"
                            elif not ok:
                                overall = "partial"
                                status = "failed_refresh"
                            else:
                                status = "refreshed"
                        except asyncio.CancelledError:
                            if not was_connected and old.is_connected():
                                await revoke_cancelled_connection(name, old, epoch)
                            raise
                rows[name] = report(name, old, status, before)
                rows[name]["connected_before"] = was_connected
            return {"status": overall, "servers": rows}
        finally:
            self._reload_lock.release()

    async def tick(self, now: float | None = None) -> dict[str, str]:
        """One supervisor pass over every server at once: reconnect what is due, ping what is
        idle. Returns what it did.

        Nothing is spawned or pinged while the e-stop or kill switch is engaged."""
        if self._halted():
            return {}
        gate = asyncio.Semaphore(max(1, int(self.connect_concurrency)))
        servers = list(self.servers.values())
        done = await asyncio.gather(*(self._tend(srv, gate, now) for srv in servers))
        return {srv.name: what for srv, what in zip(servers, done, strict=True) if what}

    async def _tend(self, srv: MCPServer, gate: asyncio.Semaphore, now: float | None = None) -> str | None:
        """The supervisor's pass over one server; what it did, or None. Each reconnect
        re-checks, under its server's lock and right before spawning, that the owner still
        wants it and nothing is halted."""
        now = time.time() if now is None else now
        if not srv.wanted or self._halted(srv.name):
            return None
        if srv.is_connected():
            if not srv.in_use() and await self._restart_held(srv):
                return "reconnected" if await self._wake(srv, gate) else "retry_failed"
            if (srv.transport != TRANSPORT_STDIO or srv.in_use() or srv._connect_lock.locked()
                    or not srv.is_connected()):
                return None
            # H547 / H556 — stdio recycling: a server past its lifetime is restarted now;
            # one unused for its idle timeout is stopped and comes back on its next call.
            # Never mid-request, the owner's answer included.
            if srv.max_lifetime and srv._spawned_at is not None and now - srv._spawned_at >= srv.max_lifetime:
                await self._recycle(srv, "lifetime")
                return "reconnected" if await self._wake(srv, gate) else "retry_failed"
            if srv.idle_timeout and srv._last_io and now - srv._last_io >= srv.idle_timeout:
                await self._recycle(srv, "idle")
                return "recycled_idle"
            if now - self._last_ping.get(srv.name, 0.0) < (srv.keepalive_interval or self.keepalive_interval):
                return None
            self._last_ping[srv.name] = now
            if await srv.ping():
                return "ping_ok"
            srv.health.lost("keepalive_failed", now=now)
            await srv._teardown()
            return "ping_failed"
        if srv in self._wakes:
            return None
        if srv.health.state in DORMANT:
            # Left down until its next use. When its tool list runs out it is started to read
            # a new one: at once the first time in this run, then at most every REFRESH_FLOOR.
            # With no list it could never be offered again.
            if srv.listing is not None:
                if srv.listing.fresh(now + REFRESH_AHEAD) or (
                        srv.refreshed_at is not None and now - srv.refreshed_at < REFRESH_FLOOR):
                    return None
                srv.refreshed_at = now
        else:
            srv.gone(now)
        if not srv.health.retry_due(now):
            return None
        return "reconnected" if await self._wake(srv, gate) else "retry_failed"

    @staticmethod
    async def _recycle(srv: MCPServer, reason: str) -> None:
        # Marked first, so a call that arrives meanwhile finds a dormant server rather than
        # a lost one; under the connect lock, so it starts the new process after the old one.
        srv.health.recycled(reason)
        async with srv._connect_lock:
            await srv._teardown()

    def _sweep(self, gate: asyncio.Semaphore) -> None:
        """Start a pass for every server that has none running. Not waited for: a server that
        hangs through its whole deadline holds its own pass and nobody else's."""
        if self._halted():
            return

        async def tend(srv: MCPServer) -> None:
            try:
                await self._tend(srv, gate)
            except Exception:
                logger.warning("MCP supervisor pass failed (%s)", srv.name, exc_info=True)

        for srv in list(self.servers.values()):
            if srv in self._tending or not srv.wanted:
                continue
            task = asyncio.get_running_loop().create_task(tend(srv))
            self._tending[srv] = task
            task.add_done_callback(lambda _done, server=srv: self._tending.pop(server, None))

    @staticmethod
    async def _restart_held(srv: MCPServer) -> bool:
        """H645 — stop a local server that still has the machine's own network after the owner
        began to restrict it. The caller starts it again, now held (or refused with the reason)."""
        if srv.transport != TRANSPORT_STDIO or not await asyncio.to_thread(srv.network_outdated):
            return False
        while True:
            async with srv._connect_lock:
                if srv._proc is None or srv._network is not None:
                    return False
                if not srv._io_lock.locked():
                    srv.health.recycled("network")      # first, as in :meth:`_recycle`
                    await srv._teardown()
                    return True
            # Never in the middle of a request, and never waited for under the connect lock: a
            # request that gets no answer takes that lock to drop the server.
            async with srv._io_lock:
                pass

    async def _supervise(self, interval: float) -> None:
        gate = asyncio.Semaphore(max(1, int(self.connect_concurrency)))
        while True:
            await asyncio.sleep(interval)
            try:
                self._sweep(gate)
            except Exception:
                logger.warning("MCP supervisor pass failed", exc_info=True)

    def start(self, *, autoconnect: bool = False, interval: float = SUPERVISOR_INTERVAL) -> None:
        """Start the reconnect/keepalive supervisor. With *autoconnect*, every saved server is
        made available in the background first (boot never waits on an MCP server): one whose
        saved tool list still stands is offered at once and starts at its first use
        (:meth:`register_saved`), the others are connected. An imported server the owner has
        not connected yet is passed over (:attr:`MCPServer.imported`)."""
        for srv in self.servers.values():
            self._adopt(srv)
        if self._supervisor is not None and not self._supervisor.done():
            return
        loop = asyncio.get_running_loop()
        epochs = {name: srv._epoch for name, srv in self.servers.items()}

        def still_asked(name: str) -> bool:
            """Not one that the owner has disconnected, or removed, since the hub began to start."""
            srv = self.servers.get(name)
            return srv is not None and (srv.wanted or srv._epoch == epochs.get(name, 0))

        async def connect_rest(names: set[str]) -> None:
            try:
                # One process connects the saved servers at a time (shared data dir).
                async with process_guard.discovery_lock():
                    await self.connect_all({name for name in names if still_asked(name)})
            except Exception:
                logger.warning("MCP background connect failed", exc_info=True)

        def note_orphans(names: set[str]) -> None:
            self._orphans = frozenset(names)

        async def run() -> None:
            rest: set[str] = set()
            # H556 — server groups a previous run left behind when it died hard.
            self._reaping = loop.create_task(
                asyncio.to_thread(process_guard.reap_orphans, stopping=note_orphans))
            if autoconnect:
                await warm_cleaner()
                offered = await self.register_saved()
                rest = {name for name, srv in self.servers.items() if not srv.imported} - set(offered)
            try:
                await self._reaping
            except Exception:
                logger.warning("MCP orphan sweep failed", exc_info=True)
            if rest:
                # Beside the supervisor, not before it: one that hangs while connecting
                # must not leave the others without anyone to bring them back.
                self._boot = loop.create_task(connect_rest(rest))
            await self._supervise(interval)

        self._supervisor = loop.create_task(run())

    def health(self) -> dict[str, dict]:
        """One status for every surface: per server, connection health and host counters."""
        return {name: {"connected": srv.is_connected(), **srv.health.status()}
                for name, srv in self.servers.items()}

    def get_tools(self) -> list[MCPTool]:
        tools = []
        for srv in self.servers.values():
            tools.extend(srv.tools)
        return tools

    def _resolve(self, name: str, server: str | None) -> tuple[MCPServer | None, str, dict | None]:
        """``(server, bare tool name, error)`` for *name*.

        A ``server/tool`` name, or an explicit ``server=``, pins the server. A bare name is
        accepted only when exactly one server offers it: dispatch used to pick whichever
        server came first in dict order, so adding a second server could silently redirect
        an existing call (Hermes absorption 4a).
        """
        bare = str(name or "")
        if server is None and bare in self.reserved_names:
            # H557: a bare or model-facing name equal to a built-in governed tool
            # never dispatches to a third-party server.
            return None, bare, {"error": "shadows_builtin", "tool": bare}
        if server is None and bare.startswith(PROVIDER_NAME_PREFIX):
            hit = self._provider_index().get(bare)
            if hit is not None:
                return hit[0], hit[1].name, None
        if server is None and "/" in bare:
            prefix, _, rest = bare.partition("/")
            if prefix in self.servers and rest:
                server, bare = prefix, rest
        if server is not None:
            srv = self.servers.get(server)
            if srv is None:
                return None, bare, {"error": "server_not_found", "tool": bare, "server": server}
            if not srv.has_tool(bare):
                return None, bare, {"error": f"Tool '{bare}' not found", "server": server}
            return srv, bare, None
        offering = [srv for srv in self.servers.values() if srv.has_tool(bare)]
        if not offering:
            return None, bare, {"error": f"Tool '{bare}' not found"}
        if len(offering) > 1:
            return None, bare, {
                "error": "ambiguous_tool",
                "tool": bare,
                "servers": [srv.name for srv in offering],
            }
        return offering[0], bare, None

    def find_tool(self, name: str, *, server: str | None = None) -> MCPTool:
        srv, bare, error = self._resolve(name, server)
        if error is not None or srv is None:
            return None
        for t in srv.all_tools():
            if t.name == bare:
                return t
        return None

    async def call_tool(
        self,
        name: str,
        arguments: dict = None,
        *,
        server: str | None = None,
        session_id: str | None = None,
        session_instance: str | None = None,
        expected_definition_digest: str | None = None,
    ) -> Any:
        srv, bare, error = self._resolve(name, server)
        if error is not None or srv is None:
            return error
        if srv._halted(include_estop=False):
            # Both kill-switch scopes (``mcp`` and ``mcp:<server>``) stop calls too. The
            # e-stop does not: it pauses new autonomous work, not the owner's chat.
            return {"error": "kill_switch_engaged", "tool": bare, "server": srv.name}
        if srv.is_connected():
            await self._restart_held(srv)
        stop = None
        if srv.wanted and not srv.is_connected():
            stop = self._halted(srv.name)
            if srv not in self._wakes and not stop:
                # H556 — a server that dropped, or was never started, is connected on its
                # next use, when its backoff allows; otherwise the call answers at once.
                srv.gone()
            if srv in self._wakes or (not stop and srv.health.retry_due()):
                await self._wake(srv)
        if srv.wanted and not srv.is_connected():
            return {"error": "server_not_connected", "tool": bare, "server": srv.name,
                    "reason": stop or srv.health.last_error or srv.last_error or srv.health.state}
        extra_kwargs: dict[str, Any] = {}
        if expected_definition_digest is not None:
            extra_kwargs["expected_definition_digest"] = expected_definition_digest
        if session_id is not None:
            extra_kwargs["session_id"] = session_id
        if session_instance is not None:
            extra_kwargs["session_instance"] = session_instance
        return await srv.call_tool(bare, arguments, **extra_kwargs)

    async def close_all(self):
        """Stop everything within a few seconds (H556): connects in flight are cancelled,
        and each server gets SHUTDOWN_GRACE to stop before its processes are killed."""
        servers = [*self.servers.values(), *self.under_review]
        for srv in servers:
            srv.wanted = False
            srv.close_grace = min(getattr(srv, "close_grace", SHUTDOWN_GRACE), SHUTDOWN_GRACE)
        running = [t for t in (self._supervisor, self._boot, self._reaping, *self._tending.values(),
                               *self._wakes.values()) if t is not None and not t.done()]
        self._supervisor = self._boot = None
        for task in running:
            task.cancel()
        # The hub has one shutdown deadline for all peers. Start every close now.
        results = await asyncio.gather(*(srv.close() for srv in servers), *running,
                                       return_exceptions=True)
        for srv, result in zip(servers, results[:len(servers)], strict=True):
            if isinstance(result, Exception):
                logger.warning("MCP close failed (%s): %s", srv.name, type(result).__name__)

    def to_config(self) -> list[dict]:
        """Export the configured servers to config format for persistence. A server an
        editor handed over for one conversation (G11, ``session_scope``) is never saved."""
        return [_saved_row(srv) for srv in self.servers.values() if not srv.session_scope]

    def load_from_config(self, configs: list[dict]):
        """Load servers from config list."""
        self.servers.clear()
        for cfg in configs if isinstance(configs, list) else []:
            # A saved entry the loader cannot read is skipped, never a stop at start
            # (review-H157 m2: an import or a hand edit could store one).
            if not isinstance(cfg, dict) or not isinstance(cfg.get("name"), str) \
                    or not cfg["name"].strip():
                logger.warning("MCP servers setting: skipped an entry with no name")
                continue
            headers = cfg.get("headers")
            raw_trust = cfg.get("trust")
            trust = normalize_trust(raw_trust)
            if trust is None:
                if raw_trust is None:
                    # A config saved before trust tiers existed: keep it working as it
                    # did (every tool reachable) and say so, rather than break the
                    # owner's setup on upgrade. New servers default to read-only.
                    trust = TRUST_FULL
                    logger.warning(
                        "MCP server %s has no trust tier in its saved config; treated as "
                        "full for compatibility — set it to read-only or full explicitly",
                        cfg.get("name"),
                    )
                else:
                    trust = TRUST_READ_ONLY
                    logger.warning(
                        "MCP server %s: unknown trust tier %r; treated as read-only",
                        cfg.get("name"), raw_trust,
                    )
            srv = MCPServer(
                name=cfg["name"],
                transport=cfg.get("transport", "stdio"),
                command=cfg.get("command"),
                url=cfg.get("url"),
                cwd=cfg.get("cwd"),
                headers=headers if isinstance(headers, dict) else None,
                trust=trust,
                tools_allow=cfg.get("tools_allow"),
                tools_deny=cfg.get("tools_deny"),
                tools_selected=cfg.get("tools_selected"),
                sampling=cfg.get("sampling"),
                elicitation=cfg.get("elicitation"),
                **_g9_fields(cfg),
            )
            self.servers[srv.name] = self._adopt(srv)


def _g9_fields(cfg: dict) -> dict:
    """G9 — the catalog/OAuth fields of a saved server, each kept only in its expected shape.
    ``env`` is read back only for a server installed through the catalog (``origin``): its
    values are the manifest's static, non-secret settings. Any other ``env`` is what an entry
    declares in the clear: it is kept, and the server waits (:mod:`.declared_env`)."""
    out: dict = {}
    declared = declared_env.declared(cfg)
    if declared is not None:
        out["declared"] = deepcopy(declared)
    auth = cfg.get("auth")
    if auth in ("none", "oauth", "api_key"):
        out["auth"] = auth
    origin = cfg.get("origin")
    if isinstance(origin, dict):
        out["origin"] = {str(k): v for k, v in origin.items() if isinstance(v, (str, int, type(None)))}
        env = cfg.get("env")
        if declared is None and env:
            out["env"] = dict(env)
    names = cfg.get("secret_env")
    if isinstance(names, list):
        out["secret_env"] = [n for n in names if isinstance(n, str)]
    headers = cfg.get("secret_headers")
    if isinstance(headers, dict):
        out["secret_headers"] = {k: v for k, v in headers.items() if isinstance(k, str) and isinstance(v, str)}
    oauth = cfg.get("oauth")
    if isinstance(oauth, dict):
        out["oauth"] = {k: v for k, v in oauth.items() if isinstance(k, str) and isinstance(v, (str, int))}
    if isinstance(cfg.get("grant_id"), str):
        out["grant_id"] = cfg["grant_id"]
    if cfg.get("imported"):
        out["imported"] = str(cfg["imported"])[:32]
    accepted = clean_accepted_definitions(cfg.get("accepted_definitions"))
    if accepted:
        out["accepted_definitions"] = accepted
    options, _refused = operational_options(cfg)
    if options:
        out["options"] = options
    return out


_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def clean_accepted_definitions(raw: object) -> dict[str, str]:
    """H555 — ``{tool name: sha256 hex}`` entries only (at most 256); anything else is dropped."""
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in list(raw.items())[:256]
            if isinstance(k, str) and 0 < len(k) <= 200 and isinstance(v, str) and _DIGEST_RE.match(v)}
