"""
oauth.py — H16.1 MCP server mode upgraded to the 2025-11 spec.

Adds the OAuth 2.1 **Resource Server** layer the new MCP spec requires:

* **RFC 9728** — a ``.well-known/oauth-protected-resource`` metadata document so
  clients can discover the authorization server(s) for this MCP resource.
* **RFC 8707** — resource indicators: a presented token must be **audience-bound**
  to *this* resource (no token replay across resources).
* Bearer-token validation with scope enforcement, LAN-only by default.

For a strictly-local deployment with no external IdP, this also self-issues
HMAC-signed tokens (constant-time verified) so the RS is usable and testable
end-to-end; in a federated setup the same `validate()` accepts tokens minted by
an external authorization server (swap the verification backend).

Each self-issued token has an id (``jti``). With a :class:`TokenRegistry` the server records
the ids it issues and accepts only those, so the owner can take one token back (H618).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from typing import Optional

from agents.core.mcp.token_registry import TokenRegistry, issued_tokens  # noqa: F401 - web.py reads both here

logger = logging.getLogger("jarvis.mcp")

#: Where the hub keeps the key it signs client tokens with, in its encrypted store.
SIGNING_KEY = "mcp.signing.client"


def kept_signing_key() -> Optional[str]:
    """H651 — the hub's own signing key, made at its first use: with a new one at each start,
    every client the owner let in would be locked out by a restart. None when the store cannot
    be read or written; tokens then last until the hub stops."""
    from agents.core.mcp.catalog import _real_store

    try:
        store = _real_store()
        if not store.get(SIGNING_KEY):
            store.set(SIGNING_KEY, secrets.token_urlsafe(32))
        return store.get(SIGNING_KEY) or None
    except Exception as exc:  # noqa: BLE001 - whatever the store's trouble, clients keep working until a restart
        logger.warning("MCP clients will have to be let in again after a restart: the encrypted store "
                       "cannot be used (%s)", type(exc).__name__)
        return None


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _ub64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def protected_resource_metadata(resource: str, auth_servers: list[str],
                                scopes: Optional[list[str]] = None) -> dict:
    """RFC 9728 protected-resource metadata document."""
    return {
        "resource": resource,
        "authorization_servers": auth_servers or [resource],
        "scopes_supported": scopes or ["mcp"],
        "bearer_methods_supported": ["header"],
        "resource_documentation": f"{resource}/api/mcp/server",
    }


class MCPResourceServer:
    """OAuth 2.1 resource server for MCP — issues (local) and validates tokens."""

    def __init__(self, secret: Optional[str] = None, issuer: str = "jarvis-mcp", *,
                 record: Optional[TokenRegistry] = None) -> None:
        self._secret = (secret or secrets.token_urlsafe(32)).encode("utf-8")
        self.issuer = issuer
        #: Which issued tokens are still good; None = signature and expiry alone decide.
        self.record = record

    @property
    def key_id(self) -> str:
        """Names the signing secret without revealing it: a token recorded under another one
        is void already."""
        return hmac.new(self._secret, b"nerva-mcp-key-id", hashlib.sha256).hexdigest()[:16]

    # ── local (self-issued) tokens ───────────────────────────────────────────

    def issue_token(self, subject: str, resource: str, scopes: list[str],
                    ttl: int = 3600) -> str:
        """Sign a token, and record it when there is a record: a token that cannot be recorded
        is not handed out (:class:`TokenRecordError`)."""
        now = int(time.time())
        payload = {
            "jti": secrets.token_hex(8),
            "iss": self.issuer,
            "sub": subject,
            "aud": resource,         # RFC 8707 audience binding
            "resource": resource,
            "scope": " ".join(scopes or []),
            "iat": now,
            "exp": now + int(ttl),
        }
        if self.record is not None:
            self.record.add(payload["jti"], key=self.key_id, subject=subject, scopes=list(scopes or []),
                            issued_at=now, expires_at=payload["exp"])
        body = _b64u(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        return f"{body}.{self._sign(body)}"

    @staticmethod
    def token_id(token: str) -> str:
        """The id in a token this server just signed."""
        return str(json.loads(_ub64u(token.split(".")[0]))["jti"])

    def _sign(self, body: str) -> str:
        return _b64u(hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).digest())

    # ── validation ───────────────────────────────────────────────────────────

    def validate(self, token: str, resource: str,
                 required_scope: Optional[str] = None) -> dict:
        """Validate a bearer token for *resource*. Returns {ok, claims} or {ok:False, error}."""
        if not token:
            return {"ok": False, "error": "missing token"}
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        parts = token.split(".")
        if len(parts) != 2 or not token.isascii():   # nothing non-ASCII was ever issued
            return {"ok": False, "error": "malformed token"}
        body, sig = parts
        if not hmac.compare_digest(self._sign(body), sig):
            return {"ok": False, "error": "invalid signature"}
        try:
            claims = json.loads(_ub64u(body))
        except Exception:
            return {"ok": False, "error": "invalid payload"}
        if int(claims.get("exp", 0)) < int(time.time()):
            return {"ok": False, "error": "token expired"}
        if self.record is not None and not self.record.admits(claims.get("jti"), issued_at=claims.get("iat")):
            return {"ok": False, "error": "token revoked"}
        # RFC 8707: the token must be bound to THIS resource.
        if resource not in (claims.get("aud"), claims.get("resource")):
            return {"ok": False, "error": "resource/audience mismatch (RFC 8707)"}
        if required_scope and required_scope not in claims.get("scope", "").split():
            return {"ok": False, "error": f"missing required scope '{required_scope}'"}
        return {"ok": True, "claims": claims}

    @staticmethod
    def challenge(resource: str) -> str:
        """WWW-Authenticate header value pointing at the resource metadata (spec)."""
        return (f'Bearer resource_metadata="{resource}/.well-known/oauth-protected-resource"')
