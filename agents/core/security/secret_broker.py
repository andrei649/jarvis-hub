"""
secret_broker.py — H15.4 Secret broker (just-in-time credential injection).

The direct anti-thesis to leaking credentials into an agent's context (overlap
with H12.1). The agent only ever sees **handles** like ``{{secret:github_token}}``;
the real value is injected **at action time, behind approval**, and never enters
the prompt/LLM context. `redact()` is the defense-in-depth backstop that scrubs
any known secret value that slips into text (logs, traces, context).
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Iterable

from agents.core.secret_refs import HANDLE as _HANDLE  # H272: the one grammar of a handle
from agents.core.secret_refs import is_reference
from agents.core.secrets import SecretStore, SecretStoreError

logger = logging.getLogger("jarvis.security.secret_broker")

# ``h034.``: the external secret sources' own config and bootstrap tokens.
# ``integration.``: keys the owner set in the HUD's Integrations panel (integration_keys);
# they reach their provider through the process environment, never through a handle.
# ``integration.skill.``: a skill's declared variables (H342, skills/skill_secrets); they reach
# only that skill's code, never the process environment or a handle.
# ``integration.pool.``: the provider keys the owner added to a key pool (H372, llm/key_pools)
# and what that pool remembers; they reach their provider only.
# ``integration.guest.``: a guest's own keys (H496, security/guest_credentials); they are sent
# in that guest's turns only.
# ``integration.channel.``: the keys of a messenger a package adds (H091, channels/packages); the
# hub puts them in a request to that messenger's one address, and the package never sees them.
# ``mcp.secret.`` / ``mcp.oauth.``: an MCP server's own secrets and OAuth tokens (G9); they
# reach that server only (spawn env, connect header), never through a handle.
# ``mcp.signing.``: the key the hub signs the tokens of its own MCP clients with (H651).
_INTERNAL_PREFIX = ("h034.", "integration.", "mcp.secret.", "mcp.oauth.", "mcp.signing.")
_REDACT_INTERNAL = ("h034.token.", "integration.key.", "integration.pool.key.", "integration.guest.key.", "integration.skill.", "integration.channel.", "mcp.secret.", "mcp.oauth.", "mcp.signing.")


class _DictStore:
    """In-memory fallback store (used when no encrypted SecretStore is provided)."""

    def __init__(self) -> None:
        self._d: dict[str, str] = {}

    def set(self, name: str, value: str) -> None:
        self._d[name] = value

    def get(self, name: str, default=None):
        return self._d.get(name, default)

    def delete(self, name: str) -> bool:
        return self._d.pop(name, None) is not None

    def names(self) -> list[str]:
        return sorted(self._d.keys())


def _begun(text: str, value: str) -> int:
    """How many characters at the end of *text* are the beginning, not all, of *value*."""
    size = min(len(value) - 1, len(text))
    while size > 0:
        size = value.rfind(text[-1], 0, size) + 1
        if size and text.endswith(value[:size]):
            return size
        size -= 1
    return 0


def draft_end(text: str, values: Iterable[str]) -> int:
    """How much of *text*, which goes on, can be shown before the rest is there: up to where
    one of the secret *values* may have begun, and never through the middle of one."""
    values = [value for value in values if value]
    end = min((len(text) - _begun(text, value) for value in values), default=len(text))
    moved = True
    while moved:
        moved = False
        for value in values:
            at = text.find(value, max(0, end - len(value) + 1))
            if -1 < at < end < at + len(value):
                end, moved = at, True
    return end


def _shared_with_turn(name: str) -> bool:
    """H496: the broker's secrets are the owner's; a guest turn gets one only when the
    owner shared that secret with guests. Undecidable reads as not shared."""
    try:
        from agents.core.security.credential_scope import KIND_SECRET, allowed

        return allowed(KIND_SECRET, name)
    except Exception:
        return False


class SecretBroker:
    def __init__(self, store=None, *, sources=None) -> None:
        self._store = store if store is not None else _DictStore()
        self._sources = sources
        self._lock = threading.Lock()

    def _safe_get(self, name: str, *, external: bool = False, owner_id: str | None = None,
                  background: bool = False):
        """Fetch one secret, degrading to None if it can't be decrypted.

        The encrypted SecretStore raises SecretStoreError on a wrong key or
        corrupted entry. Without this guard, one bad secret makes redact()/
        inject()/has() raise for *every* call — the defense-in-depth scrubbing
        path would take down the very features it protects (e.g. all tool-RPC).
        """
        if name.startswith(_INTERNAL_PREFIX):
            return None
        try:
            if external and self._sources is not None and self._sources.claims(name):
                # A mapped name has one home: a copy stored here earlier is not used for it.
                return self._sources.resolve(name, owner_id=owner_id, background=background)
            value = self._store.get(name)
            if value is None and external and self._sources is not None:
                return self._sources.resolve(name, owner_id=owner_id, background=background)
            return value
        except SecretStoreError:
            logger.warning("secret %r could not be decrypted — skipping", name)
            return None

    # ── the hub's own configuration (H272: secret_refs) ──────────────────────

    @property
    def sources(self):
        """The external sources (H254), or None."""
        return self._sources

    @staticmethod
    def internal(name: str) -> bool:
        """Whether *name* is one of the hub's own entries, which no reference may name."""
        return name.startswith(_INTERNAL_PREFIX)

    def configured_value(self, name: str) -> str | None:
        """The stored value a reference in the hub's *configuration* stands for, or None. The
        owner wrote that reference, so there is no approval to ask for; a handle in an action an
        agent wrote goes through :meth:`inject`. An entry that cannot be decrypted raises
        (``secret_refs`` says so, once)."""
        return None if self.internal(name) else self._store.get(name)

    # ── management (values in, never out) ────────────────────────────────────

    def put(self, name: str, value: str) -> None:
        if name.startswith(_INTERNAL_PREFIX):
            raise ValueError("reserved secret name")
        with self._lock:
            self._store.set(name, value)

    def has(self, name: str) -> bool:
        return self._safe_get(name) is not None

    def names(self) -> list[str]:
        return [name for name in self._store.names() if not name.startswith(_INTERNAL_PREFIX)]

    def delete(self, name: str) -> bool:
        if name.startswith(_INTERNAL_PREFIX):
            return False
        return self._store.delete(name)

    def draft_end(self, text: str) -> int | None:
        """How much of *text*, a reply still being written, may be shown now, so that no part
        of a value :meth:`redact` masks shows (:func:`draft_end`).

        None when the stored values cannot all be read (the file is damaged, one does not
        decrypt, the store is not the encrypted one): nothing says then where a value may
        begin, so the reply is shown once it is whole. SecretStore's own loader answers a
        damaged file with an empty one, so the file itself is asked what it holds."""
        if not isinstance(self._store, SecretStore):
            return None
        try:
            held = json.loads(self._store.path.read_bytes())
        except FileNotFoundError:
            held = {}
        except (OSError, ValueError):
            return None
        try:
            values = [value for _name, value in self._known_values(strict=True)]
        except SecretStoreError:
            return None
        if not isinstance(held, dict) or set(held) != set(self._store.names()):
            return None
        return draft_end(text, values)

    @staticmethod
    def reference(name: str) -> str:
        """The handle the agent embeds — never the value."""
        return f"{{{{secret:{name}}}}}"

    # ── just-in-time injection (behind approval) ─────────────────────────────

    def inject(self, text: str, approved: bool = False, *, owner_id: str | None = None,
               background: bool = False) -> dict:
        """Resolve ``{{secret:NAME}}`` handles to real values — only if *approved*.

        Returns {text, injected:[names], blocked:[names]}. When not approved (or a
        secret is missing) the handle is replaced with a safe placeholder and the
        value is never revealed.
        """
        injected: list[str] = []
        blocked: list[str] = []

        def repl(m: re.Match) -> str:
            name = m.group(1)
            if not approved:
                blocked.append(name)
                return f"[secret:{name} blocked — approval required]"
            if not _shared_with_turn(name):
                blocked.append(name)
                return f"[secret:{name} blocked — not shared with this identity]"
            value = self._safe_get(name, external=True, owner_id=owner_id, background=background)
            if value is None:
                blocked.append(name)
                return f"[secret:{name} not found]"
            injected.append(name)
            return value

        out = _HANDLE.sub(repl, text or "")
        return {"text": out, "injected": injected, "blocked": blocked}

    def has_handles(self, text: str) -> bool:
        return bool(_HANDLE.search(text or ""))

    def _known_values(self, *, strict: bool = False):
        """``(name, value)`` for everything the hub holds, its internal entries included. One
        that does not decrypt is left out; with *strict* it is an error."""
        with self._lock:
            names = list(self._store.names())
        for name in names:
            if name.startswith(_INTERNAL_PREFIX) and not name.startswith(_REDACT_INTERNAL):
                continue
            try:
                value = self._store.get(name)
            except SecretStoreError:
                if strict:
                    raise
                # FP: logs the secret key name only, never its value.
                # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
                logger.warning("secret %r could not be decrypted — skipping", name)
                value = None
            if value and not is_reference(value):       # H272: an entry may name another one
                yield name, value
        if self._sources is not None:
            for name, value in self._sources.redaction_values():
                if value:
                    yield name, value

    def redact(self, text: str) -> str:
        """Mask any known secret value that appears in *text* (defense-in-depth). Values that
        overlap, or one inside another, are hidden as one stretch: masked one after the
        other, what is left of the second no longer reads as that value."""
        text = text or ""
        found = []
        for name, value in self._known_values():
            at = text.find(value)
            while at != -1:
                found.append((at, at + len(value), name))
                at = text.find(value, at + 1)
        out, shown = [], 0
        for start, end, name in sorted(found, key=lambda place: (place[0], -place[1])):
            if start >= shown:
                out += [text[shown:start], f"[REDACTED:{name}]"]
            shown = max(shown, end)
        return "".join(out) + text[shown:]

    def holds(self, text: str, *, min_length: int = 8) -> bool:
        """*text* contains a stored value. A shorter one (a PIN) is an ordinary word as
        often as not, so it does not refuse the text it is in (H493)."""
        return any(len(value) >= min_length and value in text for _name, value in self._known_values())
