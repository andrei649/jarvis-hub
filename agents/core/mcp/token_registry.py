"""token_registry.py — which MCP access tokens this hub issued are still good (H618).

``POST /api/mcp/token`` signs a token for an MCP client. Its signature and expiry say the hub
made it; this record says the owner has not taken it back since. It is an allowlist: a token
with an id that is not in it is refused, so a lost, unreadable or damaged record refuses such
tokens instead of bringing a revoked one back to life.

Kept in ``<data>/security/mcp_tokens.json`` (owner-only, as every credential record): the id,
the client's name, the scopes and the times of each token. Never the token. It is read again
for each check, so a revocation holds from the next request on.

Tokens issued before this record existed carry no id, and are the exception. They stay good
until they expire, or until :meth:`TokenRegistry.revoke_all`; what that remembered is gone when
the record is lost, and an unexpired one is then accepted again. Another signing key
(``oauth.kept_signing_key``) voids them whatever the record says.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from agents.core.paths import data_path
from agents.core.persistence.json_store import atomic_write_json

#: Live tokens at once, of those the current secret signed. Issuing another is refused; the owner revokes one first.
MAX_TOKENS = 256


class TokenRecordError(RuntimeError):
    """The record cannot be read, or no more tokens fit; ``reason`` is a stable code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class TokenRegistry:
    def __init__(self, path: str | Path | None = None) -> None:
        self._given = Path(path) if path else None
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._given or data_path("security", "mcp_tokens.json")

    def _read(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"no_id_before": 0, "tokens": {}}
        except (OSError, ValueError) as exc:
            raise TokenRecordError("record_unreadable") from exc
        if (not isinstance(raw, dict) or type(raw.get("no_id_before")) is not int
                or not isinstance(raw.get("tokens"), dict)
                or not all(isinstance(row, dict) and type(row.get("expires_at")) is int
                           for row in raw["tokens"].values())):
            raise TokenRecordError("record_unreadable")
        return raw

    def _write(self, state: dict) -> None:
        now = int(time.time())
        state["tokens"] = {k: row for k, row in state["tokens"].items() if row["expires_at"] >= now}
        try:
            atomic_write_json(self.path, state)
        except OSError as exc:
            raise TokenRecordError("record_unwritable") from exc

    def add(self, token_id: str, *, key: str, subject: str, scopes: list[str],
            issued_at: int, expires_at: int) -> None:
        with self._lock:
            state = self._read()
            if len(self._live(state, key)) >= MAX_TOKENS:
                raise TokenRecordError("too_many_tokens")
            state["tokens"][token_id] = {"key": key, "subject": subject, "scopes": list(scopes),
                                         "issued_at": issued_at, "expires_at": expires_at}
            self._write(state)

    def admits(self, token_id: object, *, issued_at: object) -> bool:
        """Is a token the hub signed still good? *token_id* None: one from before the record."""
        try:
            state = self._read()
        except TokenRecordError:
            return False
        if token_id is None:
            return type(issued_at) is int and issued_at >= state["no_id_before"]
        return isinstance(token_id, str) and token_id in state["tokens"]

    @staticmethod
    def _live(state: dict, key: str) -> dict[str, dict]:
        """The unexpired tokens signed with *key*; one signed with another secret is void."""
        now = int(time.time())
        return {token_id: row for token_id, row in state["tokens"].items()
                if row.get("key") == key and row["expires_at"] >= now}

    def rows(self, *, key: str) -> list[dict]:
        """The live tokens signed with the current *key*, newest first."""
        found = [{"id": token_id, **{k: row.get(k) for k in ("subject", "scopes", "issued_at", "expires_at")}}
                 for token_id, row in self._live(self._read(), key).items()]
        return sorted(found, key=lambda row: row["issued_at"] or 0, reverse=True)

    def revoke(self, token_id: str) -> bool:
        """True when *token_id* was live and is not any more."""
        with self._lock:
            state = self._read()
            row = state["tokens"].pop(token_id, None)
            if row is None:
                return False
            self._write(state)
            return row["expires_at"] >= int(time.time())

    def revoke_all(self, *, key: str) -> int:
        """Refuse every token issued so far, those without an id included; how many of the
        ones signed with *key* were live. Works on a damaged record too: this is how the owner
        gets a working one back."""
        with self._lock:
            try:
                live = len(self._live(self._read(), key))
            except TokenRecordError:
                live = 0
            self._write({"no_id_before": int(time.time()) + 1, "tokens": {}})
            return live


_ISSUED = TokenRegistry()


def issued_tokens() -> TokenRegistry:
    """The hub's own record."""
    return _ISSUED
