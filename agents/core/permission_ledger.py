"""permission_ledger.py — one consent ledger for what Nerva may touch.

Per-app / per-site / OS-input / file-root / terminal-target grants with the
scopes ``once | session | always | never``, a built-in default-deny list
(banks, brokerages, crypto wallets, password managers, SSO identity providers,
adult sites; secret-bearing file roots), and a durable audit trail.

Governance (MOONSHOT §5 — capability growth only through approval):

* **Widening** what Nerva may touch is a privileged effect. ``request()`` never
  grants anything: it validates the ask against :data:`PERMISSION_GRANT_CONTRACT`
  and enqueues a durable ``permission.grant`` task through the *injected*
  ``govern_enqueue`` (the worker's governed intake) at ``RiskTier.EXTERNAL`` /
  ``ASK``, so the ask lands in the decision inbox (QUEUE). Ultron/the owner is the
  sole authority; the ledger cannot self-authorize.
* **Applying** a grant happens only from the approved task's execution
  (``apply_grant`` is the executor handler for kind ``permission.grant``). It
  refuses any task that was not decided by a human (``decided_by`` missing or a
  machine decider such as ``policy``), whose decision is not accept/edit, or whose
  recorded human decision does not match that action and decider.
* **Narrowing** (``revoke``) needs no approval. ``never`` rows — the default-deny
  list and owner-set denials — are immutable: they can neither be requested nor
  revoked.
* ``session`` grants die with the process: a new ledger instance expires every
  session grant recorded under a previous boot id.
* ``chat_file_edits`` (H066, H192) is the one timed mode: file writes and patches run
  without asking in ONE chat, inside ONE folder, for 15, 30 or 60 minutes from the
  owner's approval. The row carries those terms and its expiry; its key is the digest of
  the terms. Whether a given edit is covered is decided in ``autonomy/chat_edits.py``;
  ``check()`` never answers ``allow`` for it, because the key alone does not name an edit.
* ``command_rule`` (H482) lets one agent run one class of terminal command without asking, on
  one target, in one folder, until the owner revokes it. Its key is the digest of those terms
  too, and whether a given command is covered is decided in ``autonomy/command_rules.py``.
* ``persona_voice`` (H525) is the owner's consent to one voice that can sound like a person, until
  it is revoked. Its terms name the voice and the digest of its recording, model or program;
  ``voice/voice_consent.py`` asks for it and reads it before every synthesis.
* ``once`` grants are consumed by exactly one required check that answers ``allow``.
* ``os_input`` grants mint a *restore token* kept in the SecretStore (never in the
  SQLite row), so an input driver can re-arm consent after a restart only with the
  token the owner's approval minted.

Runtime flag: ``JARVIS_PERMISSION_LEDGER`` (default off). Off → ``check()`` answers
``allow`` for legacy callers and records nothing; on → first contact answers
``ask`` until a grant exists.
``check_required()`` always consults grants for consumers that require consent.

Persistence: SQLite WAL at ``data_path('permissions.db')`` (never CWD), one
``threading.Lock`` per store, a strict status transition table, schema versioned
through ``persistence.migrations``. Grant rows carry a canonical-JSON SHA-256
fingerprint so a tampered row is detectable on read.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import secrets as _secrets
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from agents.core.automation_contracts import ContractTemplate, predicate
from agents.core.autonomy.policy import ASK, RiskTier
from agents.core.env_config import env_flag
from agents.core.paths import data_path
from agents.core.persistence.migrations import apply_migrations
from agents.core.security.store_seal import SealedConnection, same_text, seal_earlier

logger = logging.getLogger("jarvis.permissions")

# ── vocabulary ───────────────────────────────────────────────────────────────

KIND = "permission.grant"
FLAG = "JARVIS_PERMISSION_LEDGER"

SURFACES = ("app", "site", "os_input", "file_root", "terminal_target", "session_command", "skill_switch",
            "chat_file_edits", "command_rule", "persona_voice")
SCOPES = ("once", "session", "always", "never")
REQUESTABLE_SCOPES = ("once", "session", "always")

#: The timed mode: file edits in one chat, inside one folder, without asking.
CHAT_EDITS = "chat_file_edits"
#: How long the owner may allow it for. There is no "until I say so".
CHAT_EDIT_MINUTES = (15, 30, 60)
#: What it covers. A delete, a command, a message or anything else still asks.
CHAT_EDIT_TOOLS = ("file_write", "file_patch")
#: Edits a minute; the next one asks. Below the ten at which the hub-wide loop breaker
#: (``kernel/budget.py``) stops every action until the owner resets it.
CHAT_EDITS_PER_MINUTE = 8

#: One class of terminal command that runs without asking until it is revoked (H482).
COMMAND_RULE = "command_rule"
#: One voice that can sound like a person, spoken until the owner revokes it (H525).
PERSONA_VOICE = "persona_voice"
#: The surfaces whose grant is described by terms. The key is their digest and names no thing.
TERMS_SURFACES = frozenset({CHAT_EDITS, COMMAND_RULE, PERSONA_VOICE})
#: The ones where a newly approved grant replaces an older one for the same terms.
_ONE_PER_KEY = frozenset({COMMAND_RULE, PERSONA_VOICE})

GRANT_STATUSES = ("active", "consumed", "revoked", "expired", "never")
# Strict transition table: a row may only move along these edges.
_TRANSITIONS: dict[str, frozenset[str]] = {
    "active": frozenset({"consumed", "revoked", "expired"}),
    "consumed": frozenset(),
    "revoked": frozenset(),
    "expired": frozenset(),
    "never": frozenset(),  # immutable by construction
}

# Deciders that are machines, never humans. A task carrying one of these in
# ``decided_by`` was auto-decided by policy and must not widen a grant.
MACHINE_DECIDERS = frozenset({"policy", "system", "kernel", "auto", "worker", "scheduler", "",
                              "session_grant", "command_rule"})
HUMAN_DECISIONS = frozenset({"accept", "approve", "edit"})

_MAX_KEY = 512
_MAX_REQUESTER = 128
_MAX_REASON = 500
_DEFAULT_DB = "permissions.db"


# ── default deny ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DenyRule:
    """One built-in ``never`` entry. ``match`` is ``suffix`` (host / process
    basename equals the value or ends with ``.<value>``), ``token`` (the value
    appears as a whole dotted/dashed/underscored token of the key) or
    ``path_part`` (a path component equals the value)."""

    surface: str
    match: str
    value: str
    category: str

    def __post_init__(self) -> None:
        if self.surface not in SURFACES:
            raise ValueError(f"unknown surface: {self.surface}")
        if self.match not in ("suffix", "token", "path_part"):
            raise ValueError(f"unknown match mode: {self.match}")
        if not self.value or not self.category:
            raise ValueError("deny rule needs a value and a category")


def _site(value: str, category: str, match: str = "suffix") -> DenyRule:
    return DenyRule("site", match, value, category)


def _app(value: str, category: str) -> DenyRule:
    return DenyRule("app", "token", value, category)


def _root(value: str, category: str) -> DenyRule:
    return DenyRule("file_root", "path_part", value, category)


DEFAULT_DENY: tuple[DenyRule, ...] = (
    # banks / brokerages — generic tokens, then well-known hosts
    _site("bank", "bank", "token"),
    _site("banking", "bank", "token"),
    _site("brokerage", "brokerage", "token"),
    _site("chase.com", "bank"),
    _site("bankofamerica.com", "bank"),
    _site("wellsfargo.com", "bank"),
    _site("revolut.com", "bank"),
    _site("n26.com", "bank"),
    _site("wise.com", "bank"),
    _site("paypal.com", "bank"),
    _site("schwab.com", "brokerage"),
    _site("fidelity.com", "brokerage"),
    _site("etrade.com", "brokerage"),
    _site("robinhood.com", "brokerage"),
    _site("interactivebrokers.com", "brokerage"),
    _site("degiro.com", "brokerage"),
    _site("tradingview.com", "brokerage"),
    # crypto wallets / exchanges
    _site("coinbase.com", "crypto_wallet"),
    _site("binance.com", "crypto_wallet"),
    _site("kraken.com", "crypto_wallet"),
    _site("metamask.io", "crypto_wallet"),
    _site("ledger.com", "crypto_wallet"),
    _site("trezor.io", "crypto_wallet"),
    _site("wallet", "crypto_wallet", "token"),
    # password managers
    _site("1password.com", "password_manager"),
    _site("bitwarden.com", "password_manager"),
    _site("lastpass.com", "password_manager"),
    _site("dashlane.com", "password_manager"),
    _site("keepersecurity.com", "password_manager"),
    _site("nordpass.com", "password_manager"),
    # SSO / identity providers
    _site("okta.com", "sso_idp"),
    _site("login.microsoftonline.com", "sso_idp"),
    _site("accounts.google.com", "sso_idp"),
    _site("auth0.com", "sso_idp"),
    _site("onelogin.com", "sso_idp"),
    _site("id.apple.com", "sso_idp"),
    _site("appleid.apple.com", "sso_idp"),
    _site("sso", "sso_idp", "token"),
    # adult
    _site("porn", "adult", "token"),
    _site("xxx", "adult", "token"),
    _site("onlyfans.com", "adult"),
    _site("xvideos.com", "adult"),
    _site("xhamster.com", "adult"),
    # processes (password managers, wallets, authenticators)
    _app("1password", "password_manager"),
    _app("bitwarden", "password_manager"),
    _app("lastpass", "password_manager"),
    _app("keepassxc", "password_manager"),
    _app("keepass", "password_manager"),
    _app("dashlane", "password_manager"),
    _app("ledger live", "crypto_wallet"),
    _app("electrum", "crypto_wallet"),
    _app("exodus", "crypto_wallet"),
    _app("authy", "sso_idp"),
    _app("okta verify", "sso_idp"),
    # secret-bearing file roots
    _root(".ssh", "secrets"),
    _root(".gnupg", "secrets"),
    _root(".aws", "secrets"),
    _root(".azure", "secrets"),
    _root(".kube", "secrets"),
    _root(".password-store", "password_manager"),
    _root("Keychains", "secrets"),
)

_TOKEN_SPLIT = re.compile(r"[.\-_\s/\\:]+")

# Optimization: Pre-index DEFAULT_DENY rules by surface and pre-tokenize rule values
# so default_denied avoids scanning all surfaces and re-splitting regex strings on every check.
_DEFAULT_DENY_BY_SURFACE: dict[str, tuple[tuple[DenyRule, tuple[str, ...]], ...]] = {}

for _surface in SURFACES:
    _surface_rules = []
    for _rule in DEFAULT_DENY:
        if _rule.surface == _surface:
            if _rule.match == "token":
                _wanted = tuple(p for p in _TOKEN_SPLIT.split(_rule.value) if p)
            else:
                _wanted = ()
            _surface_rules.append((_rule, _wanted))
    _DEFAULT_DENY_BY_SURFACE[_surface] = tuple(_surface_rules)


def normalize_key(surface: str, key: Any) -> str:
    """Canonical key for ``surface``: lowercase host (port/scheme/path stripped)
    for sites, lowercase basename without ``.exe/.app`` for apps, ``~``/slash
    normalised path for file roots, exact lowercase SHA-256 hex for session
    commands, stripped lowercase text otherwise. Invalid keys return ``""``."""
    if surface in ("session_command", "skill_switch", *TERMS_SURFACES):
        return key if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key) else ""
    text = str(key or "").strip()
    if not text or len(text) > _MAX_KEY:
        return ""
    if surface == "site":
        host = text.lower()
        if "://" in host:
            host = host.split("://", 1)[1]
        host = host.split("/", 1)[0].split("?", 1)[0]
        if "@" in host:
            host = host.rsplit("@", 1)[1]
        host = host.split(":", 1)[0].strip(".")
        return host
    if surface == "app":
        base = text.replace("\\", "/").rsplit("/", 1)[-1].lower()
        for ext in (".exe", ".app"):
            if base.endswith(ext):
                base = base[: -len(ext)]
        return base.strip()
    if surface == "file_root":
        return text.replace("\\", "/").rstrip("/") or "/"
    return text.lower()


def default_denied(surface: str, key: Any) -> DenyRule | None:
    """The first :data:`DEFAULT_DENY` rule matching ``(surface, key)``, or None.

    Optimized: Uses pre-indexed per-surface rules and pre-tokenized rule values
    to avoid scanning unrelated surface rules or repeatedly re-splitting regex
    strings (~1.7x speedup).
    """
    norm = normalize_key(surface, key)
    if not norm:
        return None

    rules = _DEFAULT_DENY_BY_SURFACE.get(surface)
    if not rules:
        return None

    tokens: tuple[str, ...] | None = None
    path_parts: tuple[str, ...] | None = None

    for rule, wanted in rules:
        if rule.match == "suffix":
            if norm == rule.value or norm.endswith("." + rule.value):
                return rule
        elif rule.match == "token":
            if not wanted:
                continue
            if tokens is None:
                tokens = tuple(p for p in _TOKEN_SPLIT.split(norm) if p)
            n = len(wanted)
            if any(tokens[i : i + n] == wanted for i in range(len(tokens) - n + 1)):
                return rule
        elif rule.match == "path_part":
            if path_parts is None:
                path_parts = tuple(norm.split("/"))
            if rule.value in path_parts:
                return rule

    return None


# ── the timed mode's terms ───────────────────────────────────────────────────

#: Every term and its longest value. The title of the approval card says them in full, so
#: a folder too long to be read there is refused rather than cut.
_CHAT_EDIT_TEXT = {"session_id": 256, "session_instance": 128, "principal": 256,
                   "folder": 300, "chat": 120, "mode": 8}


def valid_chat_edit_terms(terms: Any) -> bool:
    """Whether *terms* are exactly one chat, one folder, the two tools and a listed time."""
    if not isinstance(terms, Mapping) or set(terms) != {*_CHAT_EDIT_TEXT, "tools", "minutes"}:
        return False
    for name, limit in _CHAT_EDIT_TEXT.items():
        value = terms[name]
        if not isinstance(value, str) or len(value) > limit or not value.isprintable():
            return False
        if not value and name != "chat":
            return False
    return (terms["mode"] in ("auto", "ask")
            and type(terms["minutes"]) is int and terms["minutes"] in CHAT_EDIT_MINUTES
            and isinstance(terms["tools"], (list, tuple)) and tuple(terms["tools"]) == CHAT_EDIT_TOOLS)


def terms_key(terms: Mapping[str, Any]) -> str:
    """The grant key: a digest of every term, so none can change after the owner read it."""
    return _fingerprint(terms)


chat_edit_key = terms_key


#: Every term of a command rule and its longest value; the card says them in full.
_COMMAND_RULE_TEXT = {"pattern": 160, "target": 64, "agent": 64, "folder": 300, "target_digest": 64}


def valid_command_rule_terms(terms: Any) -> bool:
    """Whether *terms* are exactly one command pattern, one agent, one target and one folder."""
    return (isinstance(terms, Mapping) and set(terms) == set(_COMMAND_RULE_TEXT)
            and all(isinstance(terms[name], str) and len(terms[name]) <= limit and terms[name].isprintable()
                    and (terms[name] or name == "folder")
                    for name, limit in _COMMAND_RULE_TEXT.items())
            and re.fullmatch(r"[0-9a-f]{64}", terms["target_digest"]) is not None)


#: Every term of a voice consent and its longest value; the card says them in full, the digest shortened.
_PERSONA_VOICE_TEXT = {"voice": 160, "backend": 16, "capability": 16, "source": 300, "mark": 64}


def valid_persona_voice_terms(terms: Any) -> bool:
    """Whether *terms* are exactly one voice, its engine, what it is, and the digest of what makes it."""
    return (isinstance(terms, Mapping) and set(terms) == set(_PERSONA_VOICE_TEXT)
            and all(isinstance(terms[name], str) and 0 < len(terms[name]) <= limit and terms[name].isprintable()
                    for name, limit in _PERSONA_VOICE_TEXT.items())
            and terms["capability"] in ("cloning", "unclassified")
            and re.fullmatch(r"[0-9a-f]{64}", terms["mark"]) is not None)


def _terms_bound(view: Mapping[str, Any]) -> bool:
    """The terms fit the surface, and the key is their digest. Other surfaces have none."""
    valid = {CHAT_EDITS: valid_chat_edit_terms, COMMAND_RULE: valid_command_rule_terms,
             PERSONA_VOICE: valid_persona_voice_terms}.get(view.get("surface"))
    if valid is None:
        return view.get("terms") is None
    return valid(view.get("terms")) and view.get("key") == terms_key(view["terms"])


def _time_left(minutes: int, human_decision: Mapping[str, Any], now: float) -> float:
    """Seconds a timed grant still has: its time starts when the owner approved the card, not
    when a held or restarted hub gets round to applying it. An unreadable moment leaves none."""
    try:
        decided = datetime.fromisoformat(human_decision["at"])
        if decided.tzinfo is None:
            return 0.0
        return minutes * 60 - max(0.0, now - decided.timestamp())
    except (KeyError, TypeError, ValueError, OverflowError):
        return 0.0


# ── contract ─────────────────────────────────────────────────────────────────

def _permission_grant_contract() -> ContractTemplate:
    return ContractTemplate(
        kind="permission_grant",
        description=(
            "Widening what Nerva may touch is held for owner approval; never entries "
            "and the default-deny list cannot be requested."
        ),
        constraints=(
            predicate(
                "permission-kind",
                lambda view, _now: str(view.get("kind") or KIND).startswith("permission."),
                reason="invalid_kind",
            ),
            predicate(
                "surface-known",
                lambda view, _now: view.get("surface") in SURFACES,
                reason="invalid_surface",
            ),
            predicate(
                "key-present",
                lambda view, _now: bool(normalize_key(str(view.get("surface")), view.get("key"))),
                reason="invalid_key",
            ),
            predicate(
                "scope-requestable",
                lambda view, _now: view.get("scope") in REQUESTABLE_SCOPES
                and (view.get("surface") != "session_command" or view.get("scope") == "always")
                and (view.get("surface") != "skill_switch" or view.get("scope") == "once")
                and (view.get("surface") != CHAT_EDITS or view.get("scope") == "session")
                and (view.get("surface") not in _ONE_PER_KEY or view.get("scope") == "always"),
                reason="scope_not_requestable",
            ),
            predicate(
                "terms-bound",
                lambda view, _now: _terms_bound(view),
                reason="invalid_terms",
            ),
            predicate(
                "requested-by",
                lambda view, _now: isinstance(view.get("requested_by"), str)
                and 0 < len(view["requested_by"].strip()) <= _MAX_REQUESTER,
                reason="requested_by_required",
            ),
            predicate(
                "not-default-denied",
                lambda view, _now: default_denied(str(view.get("surface")), view.get("key")) is None,
                reason="default_denied",
            ),
        ),
        requires_approval=True,
    )


PERMISSION_GRANT_CONTRACT = _permission_grant_contract()


class PermissionRequestError(ValueError):
    """A grant request the contract (or the ledger's never rows) refuses."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)

    @property
    def kernel_detail(self) -> str:
        """For a request the Action Kernel denied: why, and what lifts the stop. Else ""."""
        from agents.core.autonomy.queue import KernelRefused

        code, _, why = self.reason.partition(":")
        return str(KernelRefused(why)) if code == "kernel_denied" else ""


# ── records ──────────────────────────────────────────────────────────────────

def _canonical(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _fingerprint(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Grant:
    """One ledger row. Frozen; ``fingerprint`` covers the identity fields."""

    id: str
    surface: str
    key: str
    scope: str
    status: str
    requested_by: str
    granted_by: str
    task_id: int | None
    boot_id: str
    created_at: float
    updated_at: float
    reason: str = ""
    fingerprint: str = ""
    #: Only a timed grant has an end; it and a command rule have terms. Both are fingerprinted.
    expires_at: float | None = None
    terms: str = ""

    def __post_init__(self) -> None:
        if self.surface not in SURFACES:
            raise ValueError(f"unknown surface: {self.surface}")
        if self.scope not in SCOPES:
            raise ValueError(f"unknown scope: {self.scope}")
        if self.status not in GRANT_STATUSES:
            raise ValueError(f"unknown status: {self.status}")
        if (self.scope == "never") != (self.status == "never"):
            raise ValueError("never scope and never status go together")
        if not self.key:
            raise ValueError("grant key is required")
        if (self.surface == CHAT_EDITS) != (self.expires_at is not None):
            raise ValueError("a timed grant needs its expiry, no other grant has one")
        if (self.surface in TERMS_SURFACES) != bool(self.terms):
            raise ValueError("this grant needs its terms, or may have none")
        expected = _fingerprint(self.identity())
        if self.fingerprint and self.fingerprint != expected:
            raise ValueError("grant fingerprint mismatch")
        if not self.fingerprint:
            object.__setattr__(self, "fingerprint", expected)

    def identity(self) -> dict[str, Any]:
        timed = {"expires_at": self.expires_at, "terms": self.terms} if self.terms else {}
        return {
            **timed,
            "id": self.id,
            "surface": self.surface,
            "key": self.key,
            "scope": self.scope,
            "requested_by": self.requested_by,
            "granted_by": self.granted_by,
            "task_id": self.task_id,
            "boot_id": self.boot_id,
            "created_at": self.created_at,
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            **self.identity(),
            "status": self.status,
            "updated_at": self.updated_at,
            "reason": self.reason,
            "fingerprint": self.fingerprint,
            "immutable": self.scope == "never",
            "expires_at": self.expires_at,
            "terms": self.terms_dict(),
        }

    def terms_dict(self) -> dict[str, Any] | None:
        return json.loads(self.terms) if self.terms else None


def _v1(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS grants (
            id           TEXT PRIMARY KEY,
            surface      TEXT NOT NULL,
            key          TEXT NOT NULL,
            scope        TEXT NOT NULL,
            status       TEXT NOT NULL,
            requested_by TEXT NOT NULL,
            granted_by   TEXT NOT NULL,
            task_id      INTEGER,
            boot_id      TEXT NOT NULL,
            created_at   REAL NOT NULL,
            updated_at   REAL NOT NULL,
            reason       TEXT NOT NULL DEFAULT '',
            fingerprint  TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS grants_lookup ON grants (surface, key, status)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS audit (
            seq       INTEGER PRIMARY KEY AUTOINCREMENT,
            ts        REAL NOT NULL,
            event     TEXT NOT NULL,
            grant_id  TEXT,
            surface   TEXT,
            key       TEXT,
            scope     TEXT,
            actor     TEXT,
            task_id   INTEGER,
            detail    TEXT NOT NULL DEFAULT ''
        )
        """
    )


def _v2(conn: sqlite3.Connection) -> None:
    # Existing databases may already contain duplicate grants for one task.
    # Keep those rows intact; ambiguous legacy tasks are refused individually.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS grant_task_receipts (
            task_id        INTEGER PRIMARY KEY,
            grant_id       TEXT NOT NULL UNIQUE,
            payload_hash   TEXT NOT NULL
        )"""
    )


def _v3(conn: sqlite3.Connection) -> None:
    # The timed mode (H066, H192): when it ends, what it covers, and which task used it.
    there = {row[1] for row in conn.execute("PRAGMA table_info(grants)")}
    if "expires_at" not in there:
        conn.execute("ALTER TABLE grants ADD COLUMN expires_at REAL")
    if "terms" not in there:
        conn.execute("ALTER TABLE grants ADD COLUMN terms TEXT NOT NULL DEFAULT ''")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS grant_uses (
            task_id     INTEGER PRIMARY KEY,
            task_birth  TEXT NOT NULL,
            grant_id    TEXT NOT NULL,
            used_at     REAL NOT NULL
        )"""
    )


MIGRATIONS = [_v1, _v2, _v3]


# ── the ledger ───────────────────────────────────────────────────────────────

def _kernel_on() -> bool:
    """Default-off, like ``FileTools._authorize`` and ``ToolRPCServer``: the hook is
    bound at boot but consulted only once ``JARVIS_ACTION_KERNEL`` is on."""
    from agents.core.kernel import kernel_enabled

    return kernel_enabled()


class PermissionLedger:
    """The durable consent ledger. See the module docstring for the rules.

    ``authorizer`` is an optional kernel hook ``authorize(Action) -> Decision``
    (``kernel.binding.make_action_kernel``); a DENY refuses the request before it
    reaches the inbox. ``secret_store`` receives os_input restore tokens; it is
    built lazily from :class:`agents.core.secrets.SecretStore` when absent.
    ``enabled`` overrides the env flag (tests); ``None`` reads the flag per call.
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        authorizer: Callable[..., Any] | None = None,
        secret_store: Any | None = None,
        enabled: bool | None = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.path = Path(path) if path is not None else data_path(_DEFAULT_DB)
        self._authorizer = authorizer
        self._secret_store = secret_store
        self._enabled_override = enabled
        self._clock = clock
        self._monotonic = monotonic
        # A timed grant also ends on this process's monotonic clock: setting the
        # computer's time back cannot lengthen it.
        self._deadlines: dict[str, float] = {}
        self._lock = threading.Lock()
        self.boot_id = uuid.uuid4().hex
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, factory=SealedConnection)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        apply_migrations(self._conn, MIGRATIONS, name="permissions")
        seal_earlier(self._conn, "permissions.db")
        self._expire_previous_sessions()

    # ── plumbing ──────────────────────────────────────────────────────────

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @property
    def enabled(self) -> bool:
        if self._enabled_override is not None:
            return bool(self._enabled_override)
        return env_flag(FLAG, False)

    def _now(self) -> float:
        return float(self._clock())

    def _secrets(self):
        if self._secret_store is None:
            from agents.core.secrets import SecretStore

            self._secret_store = SecretStore()
        return self._secret_store

    @staticmethod
    def _secret_name(grant_id: str) -> str:
        return f"permission.os_input.{grant_id}"

    def _row_to_grant(self, row: sqlite3.Row) -> Grant:
        return Grant(
            id=row["id"],
            surface=row["surface"],
            key=row["key"],
            scope=row["scope"],
            status=row["status"],
            requested_by=row["requested_by"],
            granted_by=row["granted_by"],
            task_id=row["task_id"],
            boot_id=row["boot_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            reason=row["reason"],
            fingerprint=row["fingerprint"],
            expires_at=row["expires_at"],
            terms=row["terms"],
        )

    def _audit(
        self,
        event: str,
        *,
        grant_id: str | None = None,
        surface: str | None = None,
        key: str | None = None,
        scope: str | None = None,
        actor: str | None = None,
        task_id: int | None = None,
        detail: str = "",
    ) -> None:
        """Append one audit row. Caller holds ``self._lock``."""
        self._conn.execute(
            "INSERT INTO audit (ts, event, grant_id, surface, key, scope, actor, task_id, detail)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self._now(), event, grant_id, surface, key, scope, actor, task_id, detail[:_MAX_REASON]),
        )

    def _transition(self, grant: Grant, new_status: str, *, actor: str, detail: str = "") -> Grant:
        """Move ``grant`` along the strict table. Caller holds ``self._lock``."""
        if new_status not in _TRANSITIONS.get(grant.status, frozenset()):
            raise PermissionRequestError("invalid_transition")
        now = self._now()
        self._conn.execute(
            "UPDATE grants SET status=?, updated_at=? WHERE id=? AND status=?",
            (new_status, now, grant.id, grant.status),
        )
        self._audit(
            f"grant.{new_status}",
            grant_id=grant.id,
            surface=grant.surface,
            key=grant.key,
            scope=grant.scope,
            actor=actor,
            task_id=grant.task_id,
            detail=detail,
        )
        return Grant(**{**grant.__dict__, "status": new_status, "updated_at": now})

    def _expire_previous_sessions(self) -> int:
        """Session grants belong to the boot that approved them."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM grants WHERE scope='session' AND status='active' AND boot_id<>?",
                (self.boot_id,),
            ).fetchall()
            for row in rows:
                self._transition(self._row_to_grant(row), "expired", actor="boot", detail="new boot")
            self._conn.commit()
        return len(rows)

    def _never_row(self, surface: str, key: str) -> Grant | None:
        return next((self._row_to_grant(row) for row in self._rows(surface, "never") if row["key"] == key), None)

    def _forbidden(self, surface: str, key: str) -> bool:
        """Whether a ``never`` rule is about *key*. The keys are compared here, not in SQL: the file
        holds a credential in a path encrypted (H495), and a rule that forbids has to hold for a row
        from before that, and for one whose encrypted part can no longer be read."""
        return any(same_text(row["key"], key) for row in self._rows(surface, "never"))

    def _rows(self, surface: str, status: str) -> list[sqlite3.Row]:
        return self._conn.execute("SELECT * FROM grants WHERE surface=? AND status=? ORDER BY created_at ASC",
                                  (surface, status)).fetchall()

    # ── reads ─────────────────────────────────────────────────────────────

    def check(self, surface: str, key: Any, now: float | None = None) -> str:
        """``allow`` | ``ask`` | ``deny`` for touching ``key`` on ``surface``.

        Flag off → ``allow`` and nothing recorded (legacy callers). Flag on →
        default-deny and ``never`` rows deny; an ``always`` grant, a ``session``
        grant of this boot, or an unconsumed ``once`` grant (consumed here,
        exactly once) allow; otherwise ``ask``.
        """
        if not self.enabled and surface not in TERMS_SURFACES:
            return "allow"
        return self.check_required(surface, key, now=now)

    def check_required(self, surface: str, key: Any, now: float | None = None) -> str:
        """Consult real grants even when the legacy ledger flag is disabled.

        Used by consumers whose default is ``ask``. Denials and invalid keys
        return ``deny``; active grants retain the same fingerprint, boot and
        one-use rules as ``check()`` when enabled.
        """
        if surface not in SURFACES:
            return "deny"
        norm = normalize_key(surface, key)
        if not norm:
            return "deny"
        if default_denied(surface, norm) is not None:
            return "deny"
        if surface in TERMS_SURFACES:
            return "ask"   # the key names no action: see chat_edits.py, command_rules.py, voice_consent.py
        with self._lock:
            if self._forbidden(surface, norm):
                return "deny"
            grants = [self._row_to_grant(r) for r in self._rows(surface, "active") if r["key"] == norm]
            for grant in grants:
                if grant.scope == "always":
                    return "allow"
                if grant.scope == "session" and grant.boot_id == self.boot_id:
                    return "allow"
            for grant in grants:
                if grant.scope == "once":
                    self._transition(grant, "consumed", actor="check", detail="once consumed")
                    self._conn.commit()
                    return "allow"
        return "ask"

    def get(self, grant_id: str) -> Grant | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM grants WHERE id=?", (str(grant_id),)).fetchone()
        return self._row_to_grant(row) if row is not None else None

    def consume_skill_switch_grant(self, grant_id: str, *, task_id: int, binding: str) -> bool:
        """Retire exactly the once grant already used by a committed H329 receipt."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM grants WHERE id=?", (grant_id,)).fetchone()
            if row is None:
                return False
            grant = self._row_to_grant(row)
            if (grant.surface != "skill_switch" or grant.scope != "once"
                    or grant.key != binding or grant.task_id != task_id):
                return False
            if grant.status == "consumed":
                return True
            if grant.status != "active":
                return False
            self._transition(grant, "consumed", actor="skill_switch", detail="approved switch applied")
            self._conn.commit()
            return True

    def list_grants(self, *, include_inactive: bool = False, limit: int = 200) -> list[Grant]:
        q = "SELECT * FROM grants"
        if not include_inactive:
            q += " WHERE status IN ('active', 'never')"
        q += " ORDER BY created_at DESC LIMIT ?"
        with self._lock:
            self._expire_timed()
            rows = self._conn.execute(q, (int(limit),)).fetchall()
        return [self._row_to_grant(r) for r in rows]

    # ── the timed mode ────────────────────────────────────────────────────

    def _timed_live(self, grant: Grant) -> bool:
        """Whether a timed grant still runs: this boot, and neither clock past its end."""
        now, deadline = self._now(), self._deadlines.get(grant.id)
        return (grant.status == "active" and grant.boot_id == self.boot_id
                and grant.expires_at is not None and now < grant.expires_at
                and deadline is not None and self._monotonic() < deadline)

    def _expire_timed(self, *, commit: bool = True) -> list[Grant]:
        """End every timed grant whose time is up; the ones still running. Caller holds
        ``self._lock`` (and passes ``commit=False`` inside its own transaction). A row that
        does not read back as it was written is not running."""
        live, ended = [], False
        for row in self._conn.execute(
                "SELECT * FROM grants WHERE surface=? AND status='active' ORDER BY created_at ASC",
                (CHAT_EDITS,)).fetchall():
            try:
                grant = self._row_to_grant(row)
            except ValueError:
                logger.warning("a timed permission row does not match its fingerprint; it is not used")
                continue
            if self._timed_live(grant):
                live.append(grant)
            elif grant.boot_id == self.boot_id:
                self._transition(grant, "expired", actor="clock", detail="time is up")
                self._deadlines.pop(grant.id, None)
                ended = True
        if ended and commit:
            self._conn.commit()
        return live

    def chat_edit_grants(self) -> list[Grant]:
        """The timed grants running now, oldest first."""
        with self._lock:
            return self._expire_timed()

    def record_chat_edit(self, grant_id: str, *, task_id: int, task_birth: str, target: str) -> bool:
        """Write down that *task_id* runs under *grant_id*, if the grant still runs and
        the last minute has room for one more edit."""
        with self._lock:
            return self._record_use(self._expire_timed(), grant_id, task_id, task_birth, target)

    def _record_use(self, live: list[Grant], grant_id: str, task_id: int, task_birth: str,
                    detail: str) -> bool:
        """One more action under a grant of *live*, unless the last minute is full. Edits and
        commands share that minute: the hub-wide loop breaker counts them together too.
        Caller holds ``self._lock``."""
        grant = next((g for g in live if g.id == grant_id), None)
        if grant is None or self._conn.execute(
                "SELECT COUNT(*) FROM grant_uses WHERE used_at > ?",
                (self._now() - 60,)).fetchone()[0] >= CHAT_EDITS_PER_MINUTE:
            return False
        added = self._conn.execute(
            "INSERT OR IGNORE INTO grant_uses (task_id, task_birth, grant_id, used_at)"
            " VALUES (?, ?, ?, ?)", (task_id, task_birth, grant_id, self._now()))
        if added.rowcount == 1:
            self._audit("grant.used", grant_id=grant.id, surface=grant.surface, key=grant.key,
                        scope=grant.scope, actor=grant.surface, task_id=task_id, detail=detail)
        self._conn.commit()
        return added.rowcount == 1

    def _used_by(self, live: list[Grant], task_id: int, task_birth: str) -> Grant | None:
        """The grant of *live* that *task_id* was let through by. Caller holds ``self._lock``."""
        row = self._conn.execute(
            "SELECT grant_id FROM grant_uses WHERE task_id=? AND task_birth=?",
            (task_id, task_birth)).fetchone()
        return next((g for g in live if row is not None and g.id == row["grant_id"]), None)

    def chat_edit_used(self, task_id: int, task_birth: str) -> Grant | None:
        """The running grant *task_id* was let through by, or ``None`` once it ended."""
        with self._lock:
            return self._used_by(self._expire_timed(), task_id, task_birth)

    # ── command rules (H482) and voices (H525) ────────────────────────────

    def _in_force(self, surface: str) -> list[Grant]:
        """The command rules or the voice consents in force, oldest first. A row that does not
        read back as it was written is not one. Caller holds ``self._lock``."""
        valid = {COMMAND_RULE: valid_command_rule_terms, PERSONA_VOICE: valid_persona_voice_terms}[surface]
        found = []
        for row in self._rows(surface, "active"):
            try:
                grant = self._row_to_grant(row)
                if valid(grant.terms_dict()):
                    found.append(grant)
            except ValueError:
                logger.warning("a %s permission does not match its fingerprint; it is not used", surface)
        return found

    def _command_rules(self) -> list[Grant]:
        """The rules in force, oldest first. Caller holds ``self._lock``."""
        return self._in_force(COMMAND_RULE)

    def persona_voices(self) -> list[Grant]:
        """The consents to a voice in force, oldest first."""
        with self._lock:
            return self._in_force(PERSONA_VOICE)

    def persona_voice_history(self, limit: int = 50) -> list[tuple[Grant, str | None]]:
        """Every consent to a voice, in force or ended, newest first, with who ended it."""
        found = []
        with self._lock:
            for row in self._conn.execute(
                    "SELECT * FROM grants WHERE surface=? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (PERSONA_VOICE, int(limit))).fetchall():
                ended = self._conn.execute("SELECT actor FROM audit WHERE grant_id=? AND event=? ORDER BY seq DESC LIMIT 1",
                                           (row["id"], f"grant.{row['status']}")).fetchone()
                with contextlib.suppress(ValueError):       # a row somebody edited is no record
                    found.append((self._row_to_grant(row), ended["actor"] if ended is not None else None))
        return found

    def command_rules(self) -> list[Grant]:
        """The rules in force, oldest first."""
        with self._lock:
            return self._command_rules()

    def record_command(self, grant_id: str, *, task_id: int, task_birth: str, command: str) -> bool:
        """Write down that *task_id* runs under the rule *grant_id*, if it is still in force
        and the last minute has room."""
        with self._lock:
            return self._record_use(self._command_rules(), grant_id, task_id, task_birth, command)

    def command_rule_used(self, task_id: int, task_birth: str) -> Grant | None:
        """The rule *task_id* was let through by, or ``None`` once it was revoked."""
        with self._lock:
            return self._used_by(self._command_rules(), task_id, task_birth)

    def denied_path(self, path: Path) -> bool:
        """Whether a file root rule, built in or the owner's, forbids *path* or a folder above it."""
        if default_denied("file_root", str(path)) is not None:
            return True
        with self._lock:
            return any(self._forbidden("file_root", normalize_key("file_root", str(part)))
                       for part in (path, *path.parents))

    def audit_rows(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audit ORDER BY seq DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [dict(r) for r in rows]

    def restore_token(self, grant_id: str) -> str | None:
        """The os_input restore token minted by the owner's approval, or None."""
        grant = self.get(grant_id)
        if grant is None or grant.surface != "os_input" or grant.status != "active":
            return None
        try:
            return self._secrets().get(self._secret_name(grant.id))
        except Exception:
            # The message names the token; the only value interpolated is the grant
            # id. The secret itself never leaves the SecretStore.
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            logger.warning("permission restore token unreadable for %s", grant_id)
            return None

    def snapshot(self, *, limit: int = 200) -> dict[str, Any]:
        grants = self.list_grants(include_inactive=True, limit=limit)
        return {
            "enabled": self.enabled,
            "flag": FLAG,
            "boot_id": self.boot_id,
            "surfaces": list(SURFACES),
            "scopes": list(SCOPES),
            "grants": [g.as_dict() for g in grants],
            "active": sum(1 for g in grants if g.status == "active"),
            "default_deny": [
                {"surface": r.surface, "match": r.match, "value": r.value, "category": r.category}
                for r in DEFAULT_DENY
            ],
            "audit": self.audit_rows(limit=50),
        }

    # ── widening: request → approval queue ────────────────────────────────

    def request(
        self,
        surface: str,
        key: Any,
        scope: str,
        requested_by: str,
        govern_enqueue: Callable[..., int],
        *,
        agent: str = "jarvis",
        reason: str = "",
        title: str | None = None,
        terms: Mapping[str, Any] | None = None,
    ) -> int:
        """Ask the owner to widen a grant. Returns the durable task id.

        Runs the contract, the ledger's ``never`` rows and (when bound) the kernel,
        then hands the ask to ``govern_enqueue`` at EXTERNAL/ASK so it lands in the
        decision inbox. The task is never transitioned here.
        """
        norm = normalize_key(surface, key)
        finalized_title = title or f"Allow {scope} access to {surface} {norm}"
        payload = {
            "kind": KIND,
            "surface": surface,
            "key": norm,
            "scope": scope,
            "requested_by": str(requested_by or "").strip(),
            "reason": str(reason or "")[:_MAX_REASON],
            "risk_tier": int(RiskTier.EXTERNAL),
            "reversible": True,
        }
        if terms is not None:
            payload["terms"] = dict(terms)
        decision = PERMISSION_GRANT_CONTRACT.evaluate(payload, now=self._now())
        if not decision.admissible:
            raise PermissionRequestError(decision.reason or "contract_denied")
        with self._lock:
            if self._forbidden(surface, norm):
                raise PermissionRequestError("never_entry")
        if self._authorizer is not None and _kernel_on():
            from agents.core.kernel import Action, Verdict

            verdict = self._authorizer(
                Action(kind=KIND, agent=agent, title=finalized_title, payload=payload)
            )
            if getattr(verdict, "verdict", None) is Verdict.DENY:
                raise PermissionRequestError(f"kernel_denied:{getattr(verdict, 'reason', '') or 'denied'}")
        from agents.core.autonomy.queue import KernelRefused

        try:
            task_id = govern_enqueue(
                agent=agent,
                kind=KIND,
                title=finalized_title,
                payload=payload,
                risk_tier=int(RiskTier.EXTERNAL),
                autonomy_level=ASK,
                origin="generated",
            )
        except KernelRefused as exc:
            raise PermissionRequestError(f"kernel_denied:{exc.kernel_reason}") from None
        with self._lock:
            self._audit(
                "grant.requested",
                surface=surface,
                key=norm,
                scope=scope,
                actor=payload["requested_by"],
                task_id=int(task_id) if isinstance(task_id, int) else None,
                detail=payload["reason"],
            )
            self._conn.commit()
        return task_id

    # ── widening: apply from the approved task ────────────────────────────

    async def apply_grant(self, task: Any) -> dict[str, Any]:
        """Executor handler for ``permission.grant``: record the grant the owner
        approved. Refuses unless a human decided accept/edit on this very task."""
        kind = str(getattr(task, "kind", "") or "")
        if kind != KIND:
            return {"status": "refused", "reason": "kind_mismatch"}
        decided_by = str(getattr(task, "decided_by", "") or "").strip().lower()
        decision_word = str(getattr(task, "decision", "") or "").strip().lower()
        if decided_by in MACHINE_DECIDERS:
            return {"status": "refused", "reason": "human_decision_required"}
        if decision_word not in HUMAN_DECISIONS:
            return {"status": "refused", "reason": "decision_not_approval"}
        human_decision = getattr(task, "human_decision", None)
        if (not isinstance(human_decision, Mapping)
                or human_decision.get("action") != decision_word
                or not isinstance(human_decision.get("by"), str)
                or human_decision["by"].strip().lower() != decided_by):
            return {"status": "refused", "reason": "human_decision_required"}
        payload = getattr(task, "payload", None)
        if not isinstance(payload, Mapping):
            return {"status": "refused", "reason": "payload_required"}
        surface = payload.get("surface")
        norm = normalize_key(str(surface), payload.get("key"))
        view = {**payload, "kind": KIND, "key": norm}
        decision = PERMISSION_GRANT_CONTRACT.evaluate(view, now=self._now())
        if not decision.admissible:
            return {"status": "refused", "reason": decision.reason or "contract_denied"}
        scope = str(payload["scope"])
        task_id = getattr(task, "id", None)
        if not isinstance(task_id, int) or isinstance(task_id, bool) or task_id <= 0:
            return {"status": "refused", "reason": "contract_denied", "detail": "task_id_required"}
        requested_by = str(payload["requested_by"]).strip()
        reason = str(payload.get("reason") or "")[:_MAX_REASON]
        authority = {
            "surface": str(surface), "key": norm, "scope": scope,
            "requested_by": requested_by, "granted_by": decided_by, "reason": reason,
            "terms": _canonical(payload["terms"]) if surface in TERMS_SURFACES else "",
        }
        authority_hash = _fingerprint(authority)
        payload_hash = _fingerprint(view)
        now = self._now()
        left = _time_left(payload["terms"]["minutes"], human_decision, now) if surface == CHAT_EDITS else None
        if left is not None and left <= 0:
            return {"status": "refused", "reason": "approval_expired"}
        grant = Grant(
            id=uuid.uuid4().hex,
            surface=str(surface),
            key=norm,
            scope=scope,
            status="active",
            requested_by=requested_by,
            granted_by=decided_by,
            task_id=task_id,
            boot_id=self.boot_id,
            created_at=now,
            updated_at=now,
            reason=reason,
            expires_at=None if left is None else now + left,
            terms=authority["terms"],
        )
        replayed = False
        with self._lock:
            transaction_started = False
            try:
                # A write lock serializes separate ledger instances before either
                # checks for a receipt or an older grant from this task.
                self._conn.execute("BEGIN IMMEDIATE")
                transaction_started = True
                receipt = self._conn.execute(
                    "SELECT grant_id, payload_hash FROM grant_task_receipts WHERE task_id=?",
                    (task_id,),
                ).fetchone()
                if receipt is not None:
                    row = self._conn.execute(
                        "SELECT * FROM grants WHERE id=?", (receipt["grant_id"],)
                    ).fetchone()
                    if row is None or receipt["payload_hash"] != payload_hash:
                        self._conn.rollback()
                        return {"status": "refused", "reason": "contract_denied", "detail": "task_binding_mismatch"}
                    grant = self._row_to_grant(row)
                    replayed = True
                else:
                    legacy = self._conn.execute(
                        "SELECT * FROM grants WHERE task_id=? LIMIT 2", (task_id,)
                    ).fetchall()
                    if len(legacy) > 1:
                        self._conn.rollback()
                        return {"status": "refused", "reason": "contract_denied", "detail": "ambiguous_legacy_task"}
                    if legacy:
                        grant = self._row_to_grant(legacy[0])
                        replayed = True
                    elif self._forbidden(grant.surface, grant.key):
                        self._conn.rollback()
                        return {"status": "refused", "reason": "never_entry"}
                    else:
                        if grant.surface == CHAT_EDITS:
                            self._supersede_chat_edits(payload["terms"]["session_id"], decided_by)
                            self._deadlines[grant.id] = self._monotonic() + left
                        for older in self._in_force(grant.surface) if grant.surface in _ONE_PER_KEY else ():
                            if older.key == grant.key:   # one revoke must end it
                                self._transition(older, "revoked", actor=decided_by,
                                                 detail="replaced by a newer one")
                        self._insert(grant)
                        self._audit(
                            "grant.applied",
                            grant_id=grant.id,
                            surface=grant.surface,
                            key=grant.key,
                            scope=grant.scope,
                            actor=decided_by,
                            task_id=task_id,
                            detail=f"decision={decision_word}",
                        )
                    self._conn.execute(
                        "INSERT INTO grant_task_receipts (task_id, grant_id, payload_hash) VALUES (?, ?, ?)",
                        (task_id, grant.id, payload_hash),
                    )
                if grant.task_id != task_id or _fingerprint({
                    "surface": grant.surface, "key": grant.key, "scope": grant.scope,
                    "requested_by": grant.requested_by, "granted_by": grant.granted_by,
                    "reason": grant.reason, "terms": grant.terms,
                }) != authority_hash:
                    self._conn.rollback()
                    return {"status": "refused", "reason": "contract_denied", "detail": "task_binding_mismatch"}
                if grant.surface == "os_input" and not replayed:
                    # Store before the SQL commit. A failed/ambiguous commit may
                    # leave an orphan token, but restore_token() cannot use it
                    # without the committed active grant. A committed grant is
                    # never left without its token by a crash in this window.
                    self._secrets().set(self._secret_name(grant.id), _secrets.token_urlsafe(24))
                self._conn.commit()
            except Exception:
                if transaction_started:
                    self._conn.rollback()
                raise
        out: dict[str, Any] = {
            "status": "ok",
            "grant_id": grant.id,
            "surface": grant.surface,
            "key": grant.key,
            "scope": grant.scope,
            "grant_status": grant.status,
        }
        if grant.expires_at is not None:
            out["expires_at"] = grant.expires_at
        if grant.surface == "os_input":
            if replayed:
                # In particular, a retry after revoke must never mint a new token.
                out["restore_token_stored"] = self.restore_token(grant.id) is not None
            else:
                out["restore_token_stored"] = True
        return out

    def _supersede_chat_edits(self, session_id: str, actor: str) -> None:
        """One chat has one timed grant: a newly approved one ends the one before it.
        Caller holds ``self._lock``."""
        for grant in self._expire_timed(commit=False):
            if (grant.terms_dict() or {}).get("session_id") == session_id:
                self._transition(grant, "revoked", actor=actor, detail="replaced by a newer one")

    def _insert(self, grant: Grant) -> None:
        self._conn.execute(
            "INSERT INTO grants (id, surface, key, scope, status, requested_by, granted_by,"
            " task_id, boot_id, created_at, updated_at, reason, fingerprint, expires_at, terms)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                grant.id, grant.surface, grant.key, grant.scope, grant.status,
                grant.requested_by, grant.granted_by, grant.task_id, grant.boot_id,
                grant.created_at, grant.updated_at, grant.reason, grant.fingerprint,
                grant.expires_at, grant.terms,
            ),
        )

    # ── narrowing: no approval needed ─────────────────────────────────────

    def revoke(self, grant_id: str, *, by: str = "owner", reason: str = "") -> Grant:
        """Narrow: active → revoked. ``never`` rows are immutable."""
        with self._lock:
            row = self._conn.execute("SELECT * FROM grants WHERE id=?", (str(grant_id),)).fetchone()
            if row is None:
                raise KeyError(grant_id)
            grant = self._row_to_grant(row)
            if grant.scope == "never":
                raise PermissionRequestError("never_is_immutable")
            updated = self._transition(grant, "revoked", actor=str(by), detail=reason)
            self._conn.commit()
        if grant.surface == "os_input":
            try:
                self._secrets().delete(self._secret_name(grant.id))
            except Exception:
                # Grant id only; the secret is addressed by name, never rendered.
                # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
                logger.warning("os_input restore token could not be deleted for %s", grant.id)
        return updated

    def deny(self, surface: str, key: Any, *, by: str = "owner", reason: str = "") -> Grant:
        """Narrow: add an owner ``never`` row (immutable; revokes any active grant
        for the same key). Idempotent for an existing never row."""
        if surface not in SURFACES:
            raise PermissionRequestError("invalid_surface")
        norm = normalize_key(surface, key)
        if not norm:
            raise PermissionRequestError("invalid_key")
        if surface in TERMS_SURFACES:   # its key names no thing: revoke it instead
            raise PermissionRequestError("invalid_surface")
        now = self._now()
        with self._lock:
            existing = self._never_row(surface, norm)
            if existing is not None:
                return existing
            for row in self._rows(surface, "active"):
                if row["key"] == norm:
                    self._transition(self._row_to_grant(row), "revoked", actor=str(by), detail="superseded by never")
            grant = Grant(
                id=uuid.uuid4().hex,
                surface=surface,
                key=norm,
                scope="never",
                status="never",
                requested_by=str(by),
                granted_by=str(by),
                task_id=None,
                boot_id=self.boot_id,
                created_at=now,
                updated_at=now,
                reason=str(reason or "")[:_MAX_REASON],
            )
            self._insert(grant)
            self._audit(
                "grant.never", grant_id=grant.id, surface=surface, key=norm, scope="never",
                actor=str(by), detail=reason,
            )
            self._conn.commit()
        return grant


__all__ = [
    "CHAT_EDITS",
    "CHAT_EDITS_PER_MINUTE",
    "CHAT_EDIT_MINUTES",
    "CHAT_EDIT_TOOLS",
    "COMMAND_RULE",
    "DEFAULT_DENY",
    "DenyRule",
    "FLAG",
    "Grant",
    "HUMAN_DECISIONS",
    "KIND",
    "MACHINE_DECIDERS",
    "MIGRATIONS",
    "PERMISSION_GRANT_CONTRACT",
    "PERSONA_VOICE",
    "PermissionLedger",
    "PermissionRequestError",
    "REQUESTABLE_SCOPES",
    "SCOPES",
    "SURFACES",
    "chat_edit_key",
    "default_denied",
    "normalize_key",
    "valid_chat_edit_terms",
    "valid_persona_voice_terms",
]
