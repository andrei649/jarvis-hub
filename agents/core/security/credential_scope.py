"""H496 — keep one identity's credentials out of another identity's turn.

Every credential the hub holds belongs to one identity. There are three kinds of
holder: **the owner** (provider keys, the Integrations panel's keys, MCP servers' OAuth
tokens and secrets, a skill's setup values, the secret broker's handles, the configured
web-search backends), **the Workspace organisation** (its SMTP password, in its own
store under ``<data>/business/secrets.enc``, never read by a hub turn) and **one guest**
(a key of its own for a model provider, a cloud voice or a web-search backend:
``guest_credentials``). A guest is a non-admin HUD token, a paired chat-channel sender who
is not the owner, a non-owner OpenAI-API key or the embedded widget.

A turn's credentials are resolved through the turn's principal, never through the
process: :func:`turn_identity` places the bound principal and action origin with the
same classifier the tool offer uses (``tool_profiles.classify_turn``), and every seam
that is about to put an owner credential on the wire asks :func:`check` first:

=========================  ===========================================================
``provider:<id>``          a cloud model route (``llm/data_handling.authorize``); a
                           loopback route uses no credential and is never refused
``mcp:<server>``           a bridged MCP tool call (``mcp/model_bridge``); a server an
                           editor handed over for one conversation is that
                           conversation's own and keeps its visibility rule (G11)
``web_search:<backend>``   a keyed web-search backend (``plugins/websearch``); the
                           keyless DuckDuckGo fallback holds no credential
``skill:<name>``           a skill command run with its stored setup values (H342)
``secret:<name>``          a ``{{secret:NAME}}`` handle the broker would inject
=========================  ===========================================================

:func:`resolve` answers whose credential a turn runs on: the guest's own first
(:func:`own_value`), then the owner's when it was shared, else it refuses. The seams that
can send a guest's own key are the key pool every provider adapter takes its key from
(``llm/key_pools.turn_key``), ``plugins/websearch`` and ``voice/tts``; the others know the
owner's credential alone and ask :func:`check`. Work the hub does for itself while a guest's
turn runs (a title, a summary) is the hub's: :func:`hub_work` keeps it off the guest's key.

The rule is the Hermes one made principal-shaped: the scope is **authoritative**. A
guest turn's miss never falls through to the owner's store — it is refused with
:class:`CredentialNotShared` — unless the owner has explicitly shared that one
integration with guests (:func:`share`), which is recorded with who and when in
``<data>/security/credential_shares.json`` and in the security audit log. The owner's
own turns (any surface) and turns with no human in them (heartbeats, jobs, workflows:
the ``system`` principal) use the owner's credentials as before. Anything the
classifier cannot place is a guest; an unreadable share ledger shares nothing.

A share is made either for every guest (``mcp:github``) or for **one guest**
(``mcp:github@telegram:7``): the guest is named ``<channel>:<sender>``, as ``/whoami``
shows it, and the grant is resolved per principal — another sender on the same channel,
the same sender id on another channel, and a guest its channel names no sender for (the
HUD's user tokens, the widget) are refused. Only a share for every guest reaches a guest
without a key of its own (:attr:`TurnIdentity.guest`).

What was already in place and is not repeated here: guest turns get no plugin data, no
core memory and no long-term recall (G12); gated tools are never offered to a guest
(``tool_profiles``); an ``execute_code`` interpreter receives declared environment
names only for an owner principal (H595 ``code_env``); a skill's stored values never
reach an interpreter (H342).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.security.credential_scope")

IDENTITY_OWNER = "owner"
IDENTITY_GUEST = "guest"
IDENTITY_SYSTEM = "system"

KIND_PROVIDER = "provider"
KIND_MCP = "mcp"
KIND_WEB_SEARCH = "web_search"
KIND_SKILL = "skill"
KIND_SECRET = "secret"  # nosec B105 - a credential kind label, not a credential
KINDS: tuple[str, ...] = (KIND_PROVIDER, KIND_MCP, KIND_WEB_SEARCH, KIND_SKILL, KIND_SECRET)
REASON = "credential_not_shared"
MAX_SHARES = 256
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}\Z")
#: ``<kind>:<name>@<channel>:<sender>`` — a share for one guest. A name never holds an
#: ``@``, so the first one separates the integration from the guest.
GUEST_SEPARATOR = "@"
#: One guest: the channel and the sender id the channel established. A sender this cannot
#: spell exactly is not grantable on its own (only a share for every guest reaches it).
_GUEST = re.compile(r"[a-z0-9_]{1,32}:[A-Za-z0-9._:@+=/-]{1,160}\Z")
#: A turn whose channel was never established names no one (``tool_profiles``).
_UNNAMED_CHANNEL = "unknown"
_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()
_override_path: Path | None = None
_cache: dict[str, Any] = {"key": None, "shares": {}}


class CredentialNotShared(PermissionError):
    """A guest turn asked for a credential the owner has not shared with guests."""

    def __init__(self, integration: str):
        self.integration = integration
        self.reason = REASON
        super().__init__(f"{REASON}: {integration}")


@dataclass(frozen=True)
class TurnIdentity:
    kind: str          # owner | guest | system
    channel: str
    sender: str | None

    @property
    def is_guest(self) -> bool:
        return self.kind == IDENTITY_GUEST

    @property
    def guest(self) -> str | None:
        """This guest's own key (``<channel>:<sender>``), how a share names one guest. None
        for the owner, the system principal and a guest its channel names no sender for."""
        if not self.is_guest or not self.sender:
            return None
        key = f"{self.channel.strip().lower()}:{self.sender}"
        try:
            return guest_key(key)
        except ValueError:
            return None


@dataclass(frozen=True)
class Resolved:
    """Whose credential a turn runs on. ``value`` is set for a guest's own key only: the
    owner's stays where its reader finds it (the pool, the environment, a store)."""

    source: str        # owner | shared | guest
    value: str | None = field(default=None, repr=False)


SOURCE_OWNER = "owner"
SOURCE_SHARED = "shared"
SOURCE_GUEST = "guest"

#: True while the hub does work of its own inside a turn (:func:`hub_work`).
_HUB_WORK: ContextVar[bool] = ContextVar("credential_scope_hub_work", default=False)


@contextmanager
def hub_work():
    """Within it the running turn's guest has no key of its own in use: a background call of the
    hub is authorized as the hub's (``data_handling.auxiliary_request_scope``) and must not
    spend, or be billed to, the account of the guest whose message it follows."""
    token = _HUB_WORK.set(True)
    try:
        yield
    finally:
        _HUB_WORK.reset(token)


def in_hub_work() -> bool:
    return _HUB_WORK.get()


def integration_key(kind: str, name: str) -> str:
    """``kind:name`` after validation (``ValueError`` on an unknown kind or bad name)."""
    if kind not in KINDS:
        raise ValueError(f"unknown credential kind {kind!r}")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError("credential name must be 1-128 characters [A-Za-z0-9._:/-]")
    return f"{kind}:{name}"


def parse_integration(text: str) -> tuple[str, str]:
    kind, sep, name = str(text or "").partition(":")
    if not sep:
        raise ValueError("integration must be '<kind>:<name>'")
    integration_key(kind, name)
    return kind, name


def guest_key(text: str) -> str:
    """One guest's key after validation (``ValueError`` when it does not name one guest)."""
    if (not isinstance(text, str) or not _GUEST.fullmatch(text)
            or text.partition(":")[0] == _UNNAMED_CHANNEL):
        raise ValueError("a guest is '<channel>:<sender>', the channel and sender id /whoami shows")
    return text


def grant_key(kind: str, name: str, guest: str | None = None) -> str:
    """``kind:name`` (every guest) or ``kind:name@channel:sender`` (one guest), validated."""
    integration = integration_key(kind, name)
    if guest is None:
        return integration
    return f"{integration}{GUEST_SEPARATOR}{guest_key(guest)}"


def parse_grant(text: str) -> tuple[str, str, str | None]:
    """``(kind, name, guest)`` from a grant's text; *guest* is None for every guest."""
    integration, sep, guest = str(text or "").partition(GUEST_SEPARATOR)
    kind, name = parse_integration(integration)
    return kind, name, (guest_key(guest) if sep else None)


#: The hub machine's own voice pipeline (wake word -> STT on the host microphone,
#: ``channels/voice.VoiceChannel``) binds ``Principal(channel="voice")`` with no sender.
LOCAL_VOICE_CHANNEL = "voice"


def _local_voice(principal: Any, origin: str | None) -> bool:
    """Review M2: the local voice pipeline speaks for the owner, for credentials only.

    ``Orchestrator._channel_principal`` marks no voice turn admin (the tool posture keeps
    operator/guest for the room microphone: anyone near it is heard), but the owner's
    provider keys, search backends and MCP servers were always used for it before H496, and
    it is the owner's own machine. So credentials treat it as the owner. Only the local
    pipeline: channel ``voice``, no sender (the pipeline names none), and not an inbound
    turn. A voice note arriving through a chat channel keeps that channel's principal
    (``telegram`` etc.) and is judged as that sender."""
    from agents.core.action_origin import INBOUND_ACTION_ORIGIN

    channel = str(getattr(principal, "channel", "") or "").strip().lower()
    return (channel == LOCAL_VOICE_CHANNEL and getattr(principal, "sender", None) is None
            and str(origin or "").strip().lower() != INBOUND_ACTION_ORIGIN)


def turn_identity(principal: Any = None, origin: str | None = None) -> TurnIdentity:
    """Who this turn speaks for, from the bound principal and the action origin.

    Reads the current turn when *principal*/*origin* are not given. A classifier error
    reads as a guest (fail closed)."""
    try:
        from agents.core.action_origin import current_action_origin
        from agents.core.tool_profiles import (
            PRINCIPAL_GUEST,
            PRINCIPAL_OWNER,
            classify_turn,
        )

        if principal is None:
            from agents.core.orchestrator import _turn_principal
            principal = _turn_principal.get()
        origin_text = current_action_origin() if origin is None else origin
        if _local_voice(principal, origin_text):
            kind = IDENTITY_OWNER
        else:
            posture = classify_turn(principal, origin_text)
            kind = (IDENTITY_OWNER if posture.principal == PRINCIPAL_OWNER
                    else IDENTITY_GUEST if posture.principal == PRINCIPAL_GUEST
                    else IDENTITY_SYSTEM)
    except Exception:
        logger.warning("turn identity unavailable; treated as a guest", exc_info=True)
        kind = IDENTITY_GUEST
    channel = str(getattr(principal, "channel", "") or "unknown")
    sender = getattr(principal, "sender", None)
    return TurnIdentity(kind, channel, str(sender) if sender is not None else None)


# ── the share ledger ─────────────────────────────────────────────────────────

def ledger_path() -> Path:
    if _override_path is not None:
        return _override_path
    from agents.core.paths import data_path
    return data_path("security", "credential_shares.json")


def set_ledger_path_for_tests(path: Path | None) -> None:
    global _override_path
    with _LOCK:
        _override_path = Path(path) if path is not None else None
        _cache.update(key=None, shares={})


def _read() -> dict[str, dict]:
    """The recorded shares; an unreadable or malformed ledger shares nothing."""
    path = ledger_path()
    try:
        stat = path.stat()
    except FileNotFoundError:
        return {}
    except OSError:
        logger.warning("credential share ledger unreadable; nothing is shared")
        return {}
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _LOCK:
        if _cache["key"] == key:
            return dict(_cache["shares"])
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        rows = raw.get("shares") if isinstance(raw, dict) else None
        if not isinstance(rows, dict):
            raise ValueError("shares must be an object")
        mac = raw.get("mac")
        if not isinstance(mac, str) or not hmac.compare_digest(mac, _mac(rows)):
            raise ValueError("share ledger integrity check failed")
        shares: dict[str, dict] = {}
        for grant, row in list(rows.items())[:MAX_SHARES]:
            parse_grant(grant)
            if isinstance(row, dict):
                shares[grant] = {k: row[k] for k in ("at", "by", "note") if k in row}
    except Exception:
        logger.warning("credential share ledger malformed or not written by this hub; nothing is shared")
        return {}
    with _LOCK:
        _cache.update(key=key, shares=shares)
    return dict(shares)


def list_shares() -> list[dict]:
    """Each grant under its text (``integration``); a share for one guest also names it."""
    rows = []
    for grant, row in sorted(_read().items()):
        guest = parse_grant(grant)[2]
        rows.append({"integration": grant, **({"guest": guest} if guest else {}), **row})
    return rows


def is_shared(kind: str, name: str, guest: str | None = None) -> bool:
    """Whether this integration is shared with every guest (*guest* None) or with that one."""
    try:
        return grant_key(kind, name, guest) in _read()
    except ValueError:
        return False


def _audit(audit: Any, action: str, integration: str, by: str) -> None:
    if audit is None:
        return
    from agents.core.security.types import SecurityEvent, SecurityEventType

    audit.log(SecurityEvent(event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                            action_taken=action,
                            content_preview=f"H496 {action}: {integration} (by {by})"))


def _default_mac_key() -> bytes:
    from agents.core.secrets import SecretStore

    return SecretStore()._key_b64


#: Where the ledger's MAC key comes from: the hub's protected secret-store key (tests
#: substitute one). A key that cannot be read makes the ledger unreadable: nothing shared.
_mac_key_source = _default_mac_key


def set_mac_key_for_tests(source) -> None:
    global _mac_key_source
    with _LOCK:
        _mac_key_source = source or _default_mac_key
        _cache.update(key=None, shares={})


def _mac(rows: dict) -> str:
    """Nit (review): a ledger edited outside the hub is not honoured. Domain-separated HMAC
    with the hub's secret-store key over the canonical shares."""
    key = hmac.digest(_mac_key_source(), b"nerva:H496:credential-shares:v1", "sha256")
    body = json.dumps(rows, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hmac.new(key, body, hashlib.sha256).hexdigest()


def _write(shares: dict[str, dict]) -> None:
    from agents.core.persistence.json_store import atomic_write_json

    atomic_write_json(ledger_path(), {"version": 2, "shares": shares, "mac": _mac(shares)})
    with _LOCK:
        _cache.update(key=None, shares={})


def share(kind: str, name: str, *, guest: str | None = None, by: str = "owner", note: str = "",
          audit: Any = None) -> dict:
    """Record that guests may use the owner's credential for this one integration: every
    guest, or only the one *guest* (``<channel>:<sender>``)."""
    grant = grant_key(kind, name, guest)
    note = str(note or "")[:200]
    with _WRITE_LOCK:
        shares = _read()
        if grant not in shares and len(shares) >= MAX_SHARES:
            raise ValueError("too many shared integrations")
        # Audit first: a share the audit could not record is not granted.
        _audit(audit, "credential_shared_with_guests", grant, by)
        shares[grant] = {"at": time.time(), "by": str(by)[:64], "note": note}
        _write(shares)
    # FP: logs the grant ("kind:name", or "kind:name@channel:sender" for one guest) and the
    # actor, never credential material.
    # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
    logger.info("credential %s shared with guests by %s", grant, by)
    return {"integration": grant, "shared": True, **({"guest": guest} if guest else {}),
            **shares[grant]}


def unshare(kind: str, name: str, *, guest: str | None = None, by: str = "owner",
            audit: Any = None) -> dict:
    """Withdraw one grant: the share for every guest, or the one for *guest*. The other
    grants of the same integration are separate and stay."""
    grant = grant_key(kind, name, guest)
    with _WRITE_LOCK:
        shares = _read()
        existed = shares.pop(grant, None) is not None
        # Audit first, as for a share: an unshare the audit could not record changes nothing.
        _audit(audit, "credential_unshared", grant, by)
        _write(shares)
    return {"integration": grant, "shared": False, "changed": existed}


# ── the check every credential seam asks ─────────────────────────────────────

def allowed(kind: str, name: str, *, principal: Any = None, origin: str | None = None) -> bool:
    """Resolved per principal: the owner's and the system's turns always; a guest's only
    when the integration is shared with every guest or with this guest by its own key."""
    identity = turn_identity(principal, origin)
    if not identity.is_guest:
        return True
    try:
        integration = integration_key(kind, name)
    except ValueError:
        return False
    shares = _read()
    if integration in shares:
        return True
    guest = identity.guest
    return guest is not None and f"{integration}{GUEST_SEPARATOR}{guest}" in shares


def may_answer_a_room(skill: str) -> bool:
    """H278 — whether a skill's code may run where others read its answer: it is shared with every
    guest, or with the guest who asks. The owner's own right to it says nothing about the others."""
    return is_shared(KIND_SKILL, skill) or (turn_identity().is_guest and allowed(KIND_SKILL, skill))


def own_value(kind: str, name: str, *, principal: Any = None, origin: str | None = None) -> str | None:
    """The key this turn's guest holds for the integration itself, or None: for the owner, the
    hub's own work, a guest its channel names no sender for and one that holds none. Raises
    (a :class:`CredentialNotShared`) when the hub's record of it cannot be read."""
    if in_hub_work():
        return None
    guest = turn_identity(principal, origin).guest
    if guest is None:
        return None
    from .guest_credentials import value

    return value(kind, name, guest)


def resolve(kind: str, name: str, *, principal: Any = None, origin: str | None = None) -> Resolved:
    """Whose credential this turn uses for the integration: a guest's own first, then the
    owner's when shared with it. Raises :class:`CredentialNotShared` when it has neither."""
    own = own_value(kind, name, principal=principal, origin=origin)
    if own is not None:
        return Resolved(SOURCE_GUEST, own)
    check(kind, name, principal=principal, origin=origin)
    return Resolved(SOURCE_SHARED if turn_identity(principal, origin).is_guest else SOURCE_OWNER)


def check(kind: str, name: str, *, principal: Any = None, origin: str | None = None) -> None:
    """Raise :class:`CredentialNotShared` when this turn may not use the owner's credential."""
    if allowed(kind, name, principal=principal, origin=origin):
        return
    try:
        integration = integration_key(kind, name)
    except ValueError:
        integration = f"{kind}:?"
    identity = turn_identity(principal, origin)
    # FP: logs the integration key ("kind:name") and the channel, never credential material.
    # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
    logger.warning("guest turn refused the owner's credential %s (channel=%s)",
                   integration, identity.channel)
    raise CredentialNotShared(integration)


def describe() -> dict:
    """The posture the security page and support bundles show."""
    from . import guest_credentials

    return {"kinds": list(KINDS), "shares": list_shares(), "guest_keys": guest_credentials.describe(),
            "rule": "a guest's turn uses the key that guest holds itself; it uses no owner credential "
                    "unless the owner shares that integration with every guest or with that one guest"}


__all__ = [
    "CredentialNotShared", "GUEST_SEPARATOR", "IDENTITY_GUEST", "IDENTITY_OWNER",
    "IDENTITY_SYSTEM", "KINDS", "KIND_MCP", "KIND_PROVIDER", "KIND_SECRET", "KIND_SKILL",
    "KIND_WEB_SEARCH", "REASON", "Resolved", "SOURCE_GUEST", "SOURCE_OWNER", "SOURCE_SHARED",
    "TurnIdentity", "allowed", "check", "describe", "grant_key", "guest_key", "hub_work",
    "in_hub_work", "integration_key", "is_shared", "list_shares", "own_value", "parse_grant",
    "parse_integration", "resolve", "share", "turn_identity", "unshare",
]
