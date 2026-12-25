"""H496 — the credentials a guest holds for itself.

``credential_scope`` decides whose credential a turn uses. Until now only the owner had any,
so a guest turn had the owner's (when shared) or none. Here one guest (``telegram:7``, as
``/whoami`` shows it) can have its own key for one integration, and its turns then run on
that account:

* **Which integrations.** :func:`ownable`: every model provider that takes an API key, the
  two cloud voices and the web-search backends that take a key. An MCP server is one
  connection of the hub, a skill's setup values belong to its install, and a
  ``{{secret:NAME}}`` handle is filled in an action the owner approved: those stay the
  owner's, to share or not (``credential_scope.share``).
* **Who enters it.** The owner, on the admin route. A key is never taken from a chat, where it
  would stay in the transcript.
* **Where.** In the hub's encrypted store under ``integration.guest.key.``, a prefix the secret
  broker keeps internal (no handle reaches it, no list names it) and whose values it redacts.
  Never in the process environment, where every plugin could read it.
* **Who gets it back.** Nobody but the seam that sends it: :func:`value`, asked by
  ``credential_scope.own_value`` for the running turn's own guest. :func:`listing` says which
  guest holds what, who set it and when; no part of a key.
* **One key, one guest.** A key that the hub itself uses, or that another guest holds, is
  refused: the first is a share under another name, the second makes two people one account.
* **Fails closed.** Each entry carries a keyed print of the guest, the integration and the value,
  so an entry moved to another guest in the file is not used. An entry (or the list of them)
  that cannot be read refuses the turn: it never falls back to the owner's credential.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
from typing import Any

from .credential_scope import (
    KIND_PROVIDER,
    KIND_WEB_SEARCH,
    CredentialNotShared,
    _audit,
    grant_key,
    guest_key,
    integration_key,
    parse_grant,
)

logger = logging.getLogger("jarvis.security.guest_credentials")

#: Under ``integration.``, the prefix the secret broker keeps internal.
KEY_PREFIX = "integration.guest.key."
META = "integration.guest.meta"
MAX_ENTRIES = 256
MIN_KEY, MAX_KEY = 8, 4096
UNREADABLE = "guest_credential_unreadable"
_LOCK = threading.RLock()


class GuestCredentialRefused(ValueError):
    """A refused change, with a stable ``code`` and words for the owner (never a key)."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


class GuestCredentialUnreadable(CredentialNotShared):
    """This guest may hold a key of its own that cannot be read: the turn uses none at all."""

    def __init__(self, integration: str):
        super().__init__(integration)
        self.reason = UNREADABLE


# ── what a guest may hold ────────────────────────────────────────────────────────

#: ``provider:<name>`` of the cloud voices (``voice/tts``) and the variable the owner's key is in.
VOICES = {"elevenlabs": ("ElevenLabs", "ELEVENLABS_API_KEY"),
          "fish_audio": ("Fish Audio", "FISH_AUDIO_API_KEY")}


def ownable() -> dict[str, dict]:
    """``{"provider:openrouter": {"display", "names"}}``: each integration a guest can hold a key
    for, with the variables that hold the owner's."""
    from agents.core.integrations_catalog import SEARCH_ROWS
    from agents.core.llm.key_pools import pooled_profiles

    out = {f"{KIND_PROVIDER}:{p.id}": {"display": p.display_name, "names": tuple(p.env_vars or (p.auth_env,))}
           for p in pooled_profiles()}
    out.update({f"{KIND_PROVIDER}:{name}": {"display": display, "names": (env,)}
                for name, (display, env) in VOICES.items()})
    out.update({f"{KIND_WEB_SEARCH}:{row.name}": {"display": row.display, "names": tuple(row.keys)}
                for row in SEARCH_ROWS})
    return out


# ── the encrypted record ─────────────────────────────────────────────────────────

def _store():
    """The hub's encrypted store, as the key pools keep it open (a passphrase is stretched once)."""
    from agents.core.llm.key_pools import _store as shared_store

    return shared_store()


def _entry_name(grant: str) -> str:
    return KEY_PREFIX + hashlib.sha256(grant.encode("utf-8")).hexdigest()[:32]


def _print(store: Any, grant: str, value: str) -> str:
    """Binds a value to its guest and integration, with the store's own key."""
    key = hmac.digest(store._key_b64, b"nerva:H496:guest-credential:v1", "sha256")
    return hmac.new(key, f"{grant}\0{value}".encode(), "sha256").hexdigest()


def _rows() -> dict[str, dict]:
    """``{grant: {"at", "by", "print"}}``. Raises whatever is wrong with a record that exists."""
    from agents.core.llm.key_pools import _entries, _path

    if META not in _entries(_path()):        # a damaged file raises here; a missing one is empty
        return {}
    rows = json.loads(_store().get(META) or "")
    if not isinstance(rows, dict) or not all(isinstance(row, dict) for row in rows.values()):
        raise ValueError("damaged record")
    return rows


def _write_rows(store: Any, rows: dict, values: dict[str, str], drop: tuple[str, ...] = ()) -> None:
    """The record and the value in one write: never one without the other."""
    store.update({META: json.dumps(rows, sort_keys=True), **values}, drop)


# ── what a turn asks ─────────────────────────────────────────────────────────────

def value(kind: str, name: str, guest: str) -> str | None:
    """The key *guest* holds for this integration, or None when it holds none.
    Raises :class:`GuestCredentialUnreadable` when that cannot be told or the key not read."""
    grant = grant_key(kind, name, guest)
    try:
        row = _rows().get(grant)
        if row is None:
            return None
        store = _store()
        held = store.get(_entry_name(grant))
        if not held or not hmac.compare_digest(str(row.get("print")), _print(store, grant, held)):
            raise ValueError("the entry is not the one this hub wrote")
        return held
    except Exception as exc:
        # FP: names the integration and the kind of failure, never the value.
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.warning("a guest's own entry for %s:%s cannot be read (%s); the turn is refused",
                       kind, name, type(exc).__name__)
        raise GuestCredentialUnreadable(integration_key(kind, name)) from None


def held_by(kind: str, guest: str) -> list[str]:
    """The names of this kind the guest holds a key for."""
    try:
        grants = [parse_grant(grant) for grant in _rows()]
    except Exception as exc:
        logger.warning("the record of guests' own entries cannot be read (%s)", type(exc).__name__)
        raise GuestCredentialUnreadable(f"{kind}:?") from None
    return sorted(name for one, name, who in grants if one == kind and who == guest)


def listing() -> list[dict]:
    """Which guest holds a key for what, set by whom and when; no part of a key."""
    out = []
    for grant, row in sorted(_rows().items()):
        kind, name, guest = parse_grant(grant)
        out.append({"integration": integration_key(kind, name), "guest": guest,
                    **{k: row[k] for k in ("at", "by") if k in row}})
    return out


# ── the owner's changes ──────────────────────────────────────────────────────────

def _hub_keys() -> set[str]:
    """Every key the hub itself uses for something a guest may hold: two providers can be one
    account (OpenAI's two are), so the name a key is entered under does not matter."""
    from agents.core.env_config import env_str
    from agents.core.llm.key_pools import names_and_keys, pooled_profiles

    held = {env_str(one).strip() for row in ownable().values() for one in row["names"]}
    for profile in pooled_profiles():
        held |= set(names_and_keys(profile.id)[1])
    return held - {""}


def _target(kind: str, name: str, guest: str) -> tuple[str, dict]:
    """The validated grant and its ``ownable`` row."""
    try:
        integration, grant = integration_key(kind, name), grant_key(kind, name, guest_key(guest))
    except ValueError as exc:
        raise GuestCredentialRefused("invalid_guest_or_integration", str(exc)) from exc
    row = ownable().get(integration)
    if row is None:
        raise GuestCredentialRefused(
            "not_ownable", f"a guest cannot hold a key for {integration}: only model providers and voices that take "
                           "an API key, and keyed web search. Anything else is yours, to share or not")
    return grant, row


def _check_key(kind: str, name: str, key: str) -> str:
    from agents.core.env_config import names_secret

    key = str(key or "").strip()
    if not MIN_KEY <= len(key) <= MAX_KEY or any(not 33 <= ord(ch) <= 126 for ch in key):
        raise GuestCredentialRefused("invalid_key", "a key is one word of 8 to 4096 printable characters")
    if names_secret(key):
        raise GuestCredentialRefused("invalid_key", "enter the guest's key itself, not a reference to one of the "
                                                    "hub's own entries")
    if kind == KIND_PROVIDER and name not in VOICES:
        from agents.core.llm.hermes_profiles import AdoptedKeyRefused, check_adopted_key
        from agents.core.llm.key_pools import allowed_key, pooled_profile

        if not allowed_key(name, key):   # every request with it is stopped (``refuse_removed_key``)
            raise GuestCredentialRefused("removed_key", "the hub's list of the keys you removed names this one (or cannot "
                                                        "be read), so nothing would be sent with it; enter another key")
        try:
            check_adopted_key(pooled_profile(name), key)
        except AdoptedKeyRefused as exc:
            raise GuestCredentialRefused("invalid_key", str(exc)) from exc
    return key


def _readable_rows() -> dict[str, dict]:
    try:
        return _rows()
    except Exception as exc:
        raise GuestCredentialRefused("store_unreadable", "the hub's record of the guests' keys cannot be read; "
                                                         "nothing was changed") from exc


def store_key(kind: str, name: str, guest: str, key: str, *, by: str = "owner", audit: Any = None) -> dict:
    """Keep *guest*'s own key for one integration; it answers that guest's next turn."""
    from agents.core.managed_scope import check_env_write

    grant, target = _target(kind, name, guest)
    for env in target["names"]:         # G1: an administrator who pins the key decides which account is used
        check_env_write(env)
    key = _check_key(kind, name, key)
    if key in _hub_keys():
        raise GuestCredentialRefused("hub_key", "this is a key the hub itself uses; share the integration with the "
                                                "guest instead")
    with _LOCK:
        rows, store = _readable_rows(), _store()
        if grant not in rows and len(rows) >= MAX_ENTRIES:
            raise GuestCredentialRefused("too_many", f"the hub keeps at most {MAX_ENTRIES} keys of guests")
        for other in rows:
            if parse_grant(other)[2] == guest:
                continue
            try:
                taken = store.get(_entry_name(other)) == key
            except Exception:  # noqa: BLE001 — an entry that cannot be read is used by nobody
                taken = False
            if taken:
                raise GuestCredentialRefused("another_guest", "another guest already holds this key; a key belongs "
                                                              "to one guest")
        # Audit first: a key whose arrival could not be recorded is not kept.
        _audit(audit, "guest_credential_stored", grant, by)
        rows[grant] = {"at": time.time(), "by": str(by)[:64], "print": _print(store, grant, key)}
        _write_rows(store, rows, {_entry_name(grant): key})
    return {"integration": integration_key(kind, name), "guest": guest, "held": True}


def remove_key(kind: str, name: str, guest: str, *, by: str = "owner", audit: Any = None) -> dict:
    """Forget *guest*'s own key for one integration. Also for one no longer ownable."""
    try:
        grant = grant_key(kind, name, guest_key(guest))
    except ValueError as exc:
        raise GuestCredentialRefused("invalid_guest_or_integration", str(exc)) from exc
    with _LOCK:
        rows = _readable_rows()
        existed = rows.pop(grant, None) is not None
        if existed:
            _audit(audit, "guest_credential_removed", grant, by)
            _write_rows(_store(), rows, {}, (_entry_name(grant),))
    return {"integration": integration_key(kind, name), "guest": guest, "held": False, "changed": existed}


def describe() -> dict:
    """What the security page shows: who holds what, and what a guest may hold."""
    offered = [{"integration": key, "display": row["display"]} for key, row in sorted(ownable().items())]
    try:
        return {"held": listing(), "ownable": offered}
    except Exception:
        logger.warning("the record of guests' own entries cannot be shown", exc_info=True)
        return {"held": [], "ownable": offered,
                "error": "the record of the guests' own keys cannot be read; those guests are refused"}


__all__ = ["GuestCredentialRefused", "GuestCredentialUnreadable", "KEY_PREFIX", "META", "describe", "held_by",
           "listing", "ownable", "remove_key", "store_key", "value"]
