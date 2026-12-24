"""
a2a.py — H16.2 Agent-to-Agent (A2A) endpoint with a signed Agent Card.

Lets a *known, allowlisted* peer agent hand work to this Jarvis — opt-in and
fail-closed by design:

* **Off by default.** Nothing is reachable unless ``JARVIS_A2A_ENABLED`` is set.
* **Allowlist + shared-secret HMAC.** Each peer is provisioned a secret; every
  inbound request is HMAC-SHA256-signed over the raw body and verified
  constant-time (mirrors the H16.4 signed-webhook scheme). Unknown peer or bad
  signature → rejected.
* **Never auto-executes.** A verified task lands in a pending inbox and as a card in
  Approvals; the owner decides. What an approval starts, and the answer the peer then asks
  for with a signed request (:meth:`A2ARegistry.admit_question`), is
  ``agents/core/a2a_tasks.py`` (H246). This module runs nothing.
* **Signed Agent Card.** Our advertised identity (name + capabilities) is
  HMAC-signed with an opt-in identity key (``JARVIS_A2A_KEY``) as a tamper-
  evidence marker; unsigned (advisory) when no key is set.
* **Outbound (G14).** A peer may also carry an ``outbound`` address (URL, LAN flag, auth
  kind, timeout, capability tags; its bearer token or shared secret lives in the secret
  store) so this hub can call it. Calling is ``agents/core/a2a_outbound.py`` (the adopted
  Hermes client tools, governed) and, for a peer that is another Nerva and gets signed tasks,
  ``agents/core/a2a_sent.py``; this module only keeps and validates the addresses.

**A hostile or runaway peer (H563).** An authenticated peer still meets, in order: the
owner's allow switch (a credential is not permission — :meth:`A2ARegistry.set_peer_policy`
suspends a peer without revoking it), a per-peer rate limit (:data:`RATE_LIMIT` a minute,
counted only after the signature verified, so a stranger cannot spend a peer's budget) and
a per-conversation turn cap (a peer's tasks naming one ``context_id``; default
:data:`DEFAULT_TURN_CAP`, the owner may raise it per peer up to :data:`MAX_TURN_CAP`), which
stops two agents ping-ponging forever. Refusals are :class:`A2ARefused` with a fixed reason.
The task text the inbox shows is defanged and framed with an untrusted-provenance banner by
the adopted Hermes filter (``plugins/platforms/a2a/security.wrap_inbound``): injection markers
become ``[filtered]`` and every message, a ``/command`` included, is labelled as a remote
peer's. The routes write one line per exchange into the signed, hash-chained audit log.
A request is bounded before any of that: the route reads at most :data:`MAX_BODY_BYTES`
(more is 413 before the signature is checked), and a verified body that would break the
store or the owner's inbox — nested deeper than :data:`MAX_TASK_DEPTH`, a lone surrogate
escape, a number that is not finite — is refused (400); a task the hub could not save is
not kept in memory either. A malformed credential gets the answer an unknown peer gets
(401), so a stranger cannot learn which peer ids exist.

Which computers may reach the two peer routes, and A2A's own port, is
``agents/core/a2a_listener.py``. An accepted request is remembered for as long as its
signature could verify again, so one peer's traffic never makes the hub forget another's:
a peer that signs the body alone may send :data:`MAX_SEEN` of those with one shared secret
and is then asked for the timestamp and nonce (``timestamp_required``).

File-backed (JSON under ``memory_logs/a2a.json``), pure-Python, offline-testable.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import json
import math
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Optional, Union
from urllib.parse import urlsplit

from agents.core.automation_contracts import ContractTemplate, contract_denial, predicate
from agents.core.env_config import env_plain, env_str, names_secret
from agents.core.paths import data_path

from .persistence import JsonStore

DEFAULT_PATH = data_path("a2a.json")

INBOUND_PENDING = "pending"
INBOUND_APPROVED = "approved"
INBOUND_REJECTED = "rejected"

_MAX_INBOX = 500  # bound the on-disk inbox
#: Inbound tasks one peer may send a minute (Hermes: 60 per identity).
RATE_LIMIT = 60
RATE_WINDOW_SECONDS = 60.0
#: Tasks one peer may send in one conversation (``context_id``) before it is refused,
#: and the most the owner may allow (Hermes: a cap of 5, a hard ceiling of 20).
DEFAULT_TURN_CAP = 5
MAX_TURN_CAP = 20
#: The most of a task's text the owner is shown, and so the most an agent is given.
MAX_VIEW_CHARS = 12_000
#: The most tasks a peer may ask about in one request.
MAX_ASKED = 10
#: Pending tasks one peer may hold in the inbox (one peer never crowds out the others).
MAX_PENDING_PER_PEER = 100
#: A timestamped request is accepted this many seconds either side of the hub's clock.
REPLAY_WINDOW_SECONDS = 300
#: Body-only requests remembered for one peer against a replay. None is ever forgotten while
#: the peer's shared secret still verifies it; past this the peer must send timestamp and nonce.
MAX_SEEN = 2000
#: The largest inbound request body, in bytes: the route stops reading past it (413).
MAX_BODY_BYTES = 64_000
#: How deeply an inbound body's JSON may nest, its envelope included (the store's encoder
#: fails near 1,000 levels, which would break every later save).
MAX_TASK_DEPTH = 32
_CONTEXT_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
_SURROGATE_RE = re.compile("[\ud800-\udfff]")


class A2ARefused(PermissionError):
    """An authenticated peer's task refused by policy; ``reason`` is a fixed word and
    ``status`` the HTTP status the route answers with."""

    def __init__(self, reason: str, status: int) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


def context_of(payload: Any) -> str | None:
    """The conversation a task belongs to (``context_id`` / ``contextId``, at the top or in
    ``task``), or None when the task names none. A named one that is not a short plain
    identifier is refused (ValueError, HTTP 400), so a malformed id never escapes the turn
    cap (H563 review m3)."""
    for holder in (payload, payload.get("task") if isinstance(payload, dict) else None):
        if isinstance(holder, dict):
            for key in ("context_id", "contextId"):
                if key not in holder or holder[key] is None:
                    continue
                value = holder[key]
                if not isinstance(value, str) or not _CONTEXT_RE.fullmatch(value):
                    raise ValueError("invalid context_id")
                return value
    return None


def _visible(text: str) -> str:
    """Control and format characters (bidi overrides, zero-width joiners) removed, newlines
    and tabs kept: what is filtered is what the reader sees (H563 review m6)."""
    import unicodedata

    return "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf"))


def inbound_view(peer_id: str, task: Any, *, fence: str | None = None) -> str:
    """What the owner (and anything that ever reads the inbox) sees of a peer's task: its
    text cleaned of invisible characters, defanged and framed as a remote peer's untrusted
    input (adopted Hermes filter), and closed by an end marker carrying a random *fence* the
    peer cannot know, so it cannot fake the end of its message (H563 review m6)."""
    from agents.vendor.hermes.plugins.platforms.a2a.security import wrap_inbound

    if isinstance(task, str):
        text = task
    elif isinstance(task, dict) and isinstance(task.get("text") or task.get("message"), str):
        text = task.get("text") or task.get("message")
    else:
        try:
            text = json.dumps(task, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            text = ""
    fence = fence or secrets.token_hex(6)
    cut = f"\n[{len(text) - MAX_VIEW_CHARS} more characters were left out]" if len(text) > MAX_VIEW_CHARS else ""
    return (wrap_inbound(_visible(peer_id), _visible(text[:MAX_VIEW_CHARS])) + cut
            + f"\n[end of the message from A2A peer {_visible(peer_id)!r} · {fence}]")


def _payload_problem(payload: Any) -> str | None:
    """Why a parsed task cannot be kept and shown, or None (H563): nested deeper than
    :data:`MAX_TASK_DEPTH` (the store could not save it), a string or key holding a lone
    surrogate escape (it cannot be written as UTF-8), or a number that is not finite (the
    owner's inbox cannot be served as JSON with it). Walked without recursion."""
    stack: list[tuple[Any, int]] = [(payload, 1)]
    while stack:
        value, depth = stack.pop()
        if isinstance(value, str):
            if _SURROGATE_RE.search(value):
                return "invalid_text"
        elif isinstance(value, float):
            if not math.isfinite(value):
                return "non_finite_number"
        elif isinstance(value, (dict, list)):
            if depth > MAX_TASK_DEPTH:
                return "too_deep"
            items = [*value.keys(), *value.values()] if isinstance(value, dict) else value
            stack.extend((item, depth + 1) for item in items)
    return None


_MAX_CONTRACT_BODY_BYTES = MAX_BODY_BYTES
A2A_INBOUND_CONTRACT_KIND = "a2a.inbound"


def _a2a_inbound_contract_template() -> ContractTemplate:
    def _kind_ok(view, now) -> bool:
        return view.get("kind") == A2A_INBOUND_CONTRACT_KIND

    def _peer_ok(view, now) -> bool:
        peer_id = view.get("peer_id")
        return isinstance(peer_id, str) and 0 < len(peer_id) <= 128

    def _task_shape_ok(view, now) -> bool:
        return view.get("task_type") in {"dict", "list", "scalar", "null"}

    def _body_size_ok(view, now) -> bool:
        body_len = view.get("body_len")
        return isinstance(body_len, int) and 0 <= body_len <= _MAX_CONTRACT_BODY_BYTES

    def _keys_ok(view, now) -> bool:
        keys = view.get("task_keys", ())
        return isinstance(keys, (list, tuple)) and all(isinstance(k, str) and len(k) <= 128 for k in keys)

    return ContractTemplate(
        kind=A2A_INBOUND_CONTRACT_KIND,
        constraints=(
            predicate("kind_matches", _kind_ok, reason="wrong_kind"),
            predicate("peer_id_valid", _peer_ok, reason="invalid_peer_id"),
            predicate("task_shape_valid", _task_shape_ok, reason="invalid_task_shape"),
            predicate("body_size_bounded", _body_size_ok, reason="body_too_large"),
            predicate("task_keys_safe", _keys_ok, reason="invalid_task_keys"),
        ),
        requires_approval=True,
        description="A2A inbound tasks must be authenticated, bounded, and land in owner approval.",
    )


A2A_INBOUND_CONTRACT = _a2a_inbound_contract_template()

# ── Outbound peer addresses (G14) ────────────────────────────────────────────

DEFAULT_OUTBOUND_TIMEOUT = 60
MAX_OUTBOUND_TIMEOUT = 90
#: Where a peer's bearer token lives in the secret store.
PEER_TOKEN_PREFIX = "a2a.peer."  # nosec B105 - a secret-store name prefix, not a secret


def peer_token_name(peer_id: str) -> str:
    return f"{PEER_TOKEN_PREFIX}{peer_id}"


def url_origin(url: str) -> tuple[str, str, int]:
    """``(scheme, host, port)`` of an http(s) URL, the unit a peer is pinned to."""
    parsed = urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    try:
        port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    except ValueError:
        port = -1
    return scheme, host, port


def is_lan_host(host: str) -> bool:
    """True for a host a LAN peer may have: ``localhost``, a loopback or an RFC 1918 IPv4
    literal — exactly what the egress client's ``lan`` mode dials (``security/ssrf.py``)."""
    from agents.core.security.ssrf import resolve_and_validate

    host = (host or "").lower().rstrip(".").strip("[]")
    if host == "localhost":
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    _ips, error = resolve_and_validate(host, mode="lan")
    return error is None


def validate_outbound_url(url: str, *, allow_lan: bool = False) -> tuple[str, tuple[str, str, int]]:
    """Check a peer URL the owner typed; return it normalised and its origin.

    * ``https`` for a peer on the internet; ``http`` only for a LAN peer (a token in clear
      text crosses only the owner's own network).
    * No user info, query or fragment; a host, and not a cloud metadata name.
    * A LAN peer (``allow_lan``) must be named by ``localhost``, a loopback or an RFC 1918
      IPv4 literal: a DNS name that happens to resolve to the LAN is the rebinding case the
      SSRF guard refuses, so it is refused here too. Without ``allow_lan`` any private,
      loopback, link-local or reserved literal is refused; a DNS name is resolved and checked
      in public mode at every request by the egress client.
    Raises ``ValueError`` with a reason code.
    """
    from agents.core.security.ssrf import BLOCKED_HOSTS, resolve_and_validate

    raw = str(url or "").strip()
    if not raw or len(raw) > 2048 or "\\" in raw or any(ord(c) < 33 for c in raw):
        raise ValueError("invalid_url")
    parsed = urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise ValueError("url_scheme_not_allowed")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("url_userinfo_not_allowed")
    if parsed.query or parsed.fragment:
        raise ValueError("url_query_not_allowed")
    scheme, host, port = url_origin(raw)
    if not host or port <= 0:
        raise ValueError("invalid_url")
    if host in BLOCKED_HOSTS:
        raise ValueError("url_host_blocked")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if allow_lan:
        if not is_lan_host(host):
            raise ValueError("lan_peer_needs_private_ip_literal")
    else:
        if host == "localhost" or host.endswith((".local", ".localhost")):
            raise ValueError("lan_address_needs_allow_lan")
        if literal is not None:
            _ips, error = resolve_and_validate(host.strip("[]"), mode="public")
            if error:
                raise ValueError("lan_address_needs_allow_lan")
        if scheme != "https":
            raise ValueError("https_required_for_internet_peer")
    path = parsed.path.rstrip("/")
    netloc = parsed.netloc.lower()
    return f"{scheme}://{netloc}{path}", (scheme, host, port)


def a2a_enabled() -> bool:
    """A2A is a network surface — off unless explicitly enabled."""
    from agents.core.env_config import env_flag
    return env_flag("JARVIS_A2A_ENABLED")


def _hmac(secret: str, body: Union[bytes, str]) -> str:
    if isinstance(body, str):
        body = body.encode("utf-8")
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def _canonical(card: dict) -> bytes:
    """Deterministic bytes for signing — sorted keys, no signature field."""
    body = {k: card[k] for k in sorted(card) if k != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sign_card(card: dict, secret: str) -> str:
    return _hmac(secret, _canonical(card))


def signature_holds(secret: str, raw_body: Union[bytes, str], signature: str, *, timestamp: Optional[str],
                    nonce: Optional[str]) -> bool:
    """Whether *signature* over the body (and the moment, when both are given) was made with *secret*."""
    if not secret or not isinstance(signature, str) or not signature.isascii():
        return False
    signed = _signed_bytes(raw_body, timestamp, nonce)
    if signed is None:
        return False
    provided = signature.strip()
    if "=" not in provided:                          # accept a bare hexdigest
        provided = f"sha256={provided}"
    return hmac.compare_digest(_hmac(secret, signed), provided)


def signed_headers(known_as: str, secret: str, body: bytes) -> dict[str, str]:
    """What a request to another hub carries: who this hub is there, the moment, and the signature over both and *body*."""
    stamp, nonce = str(int(time.time())), secrets.token_urlsafe(18)
    return {"X-A2A-Peer": known_as, "X-A2A-Timestamp": stamp, "X-A2A-Nonce": nonce, "Content-Type": "application/json",
            "X-Signature-256": _hmac(secret, f"{stamp}.{nonce}.".encode() + body)}


def _body_len(raw_body: Union[bytes, str]) -> int:
    if isinstance(raw_body, bytes):
        return len(raw_body)
    return len(raw_body.encode("utf-8", errors="replace"))


def _task_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, dict):
        return "dict"
    if isinstance(value, list):
        return "list"
    return "scalar"


def _task_keys(value: Any) -> list[str]:
    if not isinstance(value, dict):
        return []
    keys = [str(k) for k in value]
    return sorted(k[:128] for k in keys)[:40]


def _a2a_contract_denial(peer_id: str, payload: Any, *, raw_body_len: int = 0) -> str | None:
    has_task_field = isinstance(payload, dict) and "task" in payload
    task = payload.get("task") if has_task_field else payload
    contract_payload = {
        "kind": A2A_INBOUND_CONTRACT_KIND,
        "peer_id": peer_id,
        "has_task_field": has_task_field,
        "task_type": _task_type(task),
        "task_keys": _task_keys(task),
        "task_key_count": len(task.keys()) if isinstance(task, dict) else 0,
        "body_len": raw_body_len,
    }
    try:
        decision = A2A_INBOUND_CONTRACT.evaluate(contract_payload, now=time.time())
    except Exception:
        return "contract_error"
    return contract_denial(decision)


class A2ARegistry(JsonStore):
    """Peers (allowlist + secret), our Agent Card, and the pending inbound inbox."""

    def __init__(self, path: str | Path = DEFAULT_PATH, identity_secret: Optional[str] = None) -> None:
        super().__init__(path)
        #: peer_id -> monotonic times of its recent verified requests (H563 rate limit).
        self._recent: dict[str, list[float]] = {}
        #: The signed questions of the last minutes (peer and nonce), so that none is answered twice.
        self._questions: dict[tuple[str, str], float] = {}
        self._identity_secret = identity_secret or env_plain("JARVIS_A2A_KEY").strip() or None

    def _serialize(self):
        return {"peers": self._peers, "inbox": self._inbox, "card": self._card, "seen": self._seen_list()}

    def _deserialize(self, raw) -> None:
        raw = raw if isinstance(raw, dict) else {}
        self._peers = raw.get("peers", {})
        self._inbox = raw.get("inbox", [])
        self._card = raw.get("card", {})
        seen = raw.get("seen")
        # [key, when, timestamped, peer id]; a row from before H563's per-peer count has no peer.
        self._seen = [row for row in seen if isinstance(row, list) and len(row) in (3, 4)]\
            if isinstance(seen, list) else []

    # ── Our Agent Card ───────────────────────────────────────────────────────

    def set_card(self, name: str, capabilities: list, **extra) -> dict:
        self._card = {"name": name, "capabilities": list(capabilities), "version": "1.0"}
        self._card.update(extra)
        with self._lock:
            self._save()
        return self.agent_card()

    def agent_card(self) -> dict:
        """Return the (optionally HMAC-signed) Agent Card we advertise to peers."""
        base = dict(self._card) if self._card else {"name": "jarvis", "capabilities": [], "version": "1.0"}
        card = {k: base[k] for k in sorted(base) if k != "signature"}
        key = self._identity_secret or env_str("JARVIS_A2A_KEY").strip()    # a stored one, as it is now (H272)
        card["signature"] = sign_card(card, key) if key else None
        return card

    # ── Peers (allowlist) ────────────────────────────────────────────────────

    def add_peer(self, peer_id: str, secret: Optional[str] = None, name: str = "") -> dict:
        """Allowlist a peer; the shared secret is returned ONCE."""
        if not peer_id:
            raise ValueError("peer_id is required")
        if not secret:
            secret = secrets.token_urlsafe(32)
            # Nothing this peer signed before verifies under the new one: its replay rows go.
            with self._lock:
                seen = self._seen_list()
                seen[:] = [row for row in seen if row[3:] != [peer_id]]
        self._peers[peer_id] = {
            "peer_id": peer_id, "name": name or peer_id, "secret": secret, "added_at": time.time(),
        }
        with self._lock:
            self._save()
        return {"peer_id": peer_id, "name": name or peer_id, "secret": secret}

    def remove_peer(self, peer_id: str, secret_broker: Any = None) -> bool:
        if peer_id in self._peers:
            del self._peers[peer_id]
            with self._lock:
                self._save()
            if secret_broker is not None:
                with contextlib.suppress(Exception):
                    secret_broker.delete(peer_token_name(peer_id))
            return True
        return False

    def has_usable_peer(self) -> bool:
        """Whether any peer is allowed and could sign a request (H563: half of what A2A needs
        before it answers a network address, ``a2a_listener.scope``)."""
        return any(isinstance(rec, dict) and rec.get("allowed", True) is not False
                   and isinstance(rec.get("secret"), str) and rec["secret"]
                   for rec in list(self._peers.values()))

    def list_peers(self) -> list[dict]:
        """List peers with the secret masked (never re-exposed after creation).

        A peer the owner can also call (G14) carries ``outbound``: its URL, whether it is a
        LAN peer, the auth kind, timeout, tags and tenant — never its token."""
        rows = []
        for p in sorted(self._peers.values(), key=lambda r: r.get("added_at", 0), reverse=True):
            row = {"peer_id": p["peer_id"], "name": p.get("name", p["peer_id"]),
                   "secret_hint": (p["secret"][:4] + "…"), "added_at": p.get("added_at"),
                   "allowed": p.get("allowed", True) is not False,
                   "turn_cap": _turn_cap(p)}
            if isinstance(p.get("outbound"), dict):
                row["outbound"] = dict(p["outbound"])
            if isinstance(p.get("callback"), dict):
                row["callback"] = {key: p["callback"].get(key) for key in ("url", "allow_lan")}
            rows.append(row)
        return rows

    # ── Outbound (G14: this Nerva calls the peer) ────────────────────────────

    def set_outbound(self, peer_id: str, url: str, *, token: Optional[str] = None,
                     allow_lan: bool = False, timeout: int = DEFAULT_OUTBOUND_TIMEOUT,
                     capabilities: Optional[list] = None, tenant: str = "",
                     secret_broker: Any = None, keep_token: bool = False, known_as: str = "") -> dict:
        """Let this Nerva call an existing peer at *url*.

        The URL is checked by :func:`validate_outbound_url` (a LAN address only with
        ``allow_lan``). A bearer *token* goes to the secret store under
        :func:`peer_token_name`, never into ``a2a.json``; without a store a token is refused.
        ``keep_token`` keeps a token stored earlier when none is given. *known_as* makes the peer
        another Nerva (H246): it is the id this hub has there, and *token* is the shared secret
        its owner gave, which signs each task and is never sent."""
        rec = self._peers.get(peer_id)
        if rec is None:
            raise KeyError("unknown peer")
        url, _origin = validate_outbound_url(url, allow_lan=bool(allow_lan))
        caps = [str(c).strip()[:64] for c in (capabilities or []) if str(c).strip()][:20]
        try:
            timeout = max(5, min(int(timeout), MAX_OUTBOUND_TIMEOUT))
        except (TypeError, ValueError):
            raise ValueError("invalid_timeout") from None
        known_as = str(known_as or "").strip()
        if known_as and (not known_as.isascii() or len(known_as) > 128 or any(ord(c) < 33 for c in known_as)):
            raise ValueError("invalid_known_as")
        kind = "signed" if known_as else "bearer"
        had = rec.get("outbound") or {}
        name = peer_token_name(peer_id)
        auth = "none"
        if token:
            if names_secret(token):             # H272: the peer would be sent the name
                raise ValueError("token_names_a_stored_secret")
            if secret_broker is None:
                raise ValueError("secret_store_unavailable")
            secret_broker.put(name, str(token))
            auth = kind
        elif keep_token and had.get("auth") == kind:
            auth = kind
        elif known_as:
            raise ValueError("shared_secret_required")
        elif secret_broker is not None:
            with contextlib.suppress(Exception):
                secret_broker.delete(name)
        rec["outbound"] = {"url": url, "allow_lan": bool(allow_lan), "auth": auth,
                           "timeout": timeout, "capabilities": caps,
                           "tenant": str(tenant or "")[:128], "updated_at": time.time(),
                           **({"known_as": known_as} if known_as else {})}
        with self._lock:
            self._save()
        return {"peer_id": peer_id, "outbound": dict(rec["outbound"])}

    def clear_outbound(self, peer_id: str, secret_broker: Any = None) -> bool:
        rec = self._peers.get(peer_id)
        if rec is None or "outbound" not in rec:
            return False
        rec.pop("outbound", None)
        with self._lock:
            self._save()
        if secret_broker is not None:
            with contextlib.suppress(Exception):
                secret_broker.delete(peer_token_name(peer_id))
        return True

    def outbound_peers(self) -> list[dict]:
        """Peers this Nerva may call: ``peer_id``, ``name`` and the ``outbound`` fields."""
        out = []
        for p in sorted(self._peers.values(), key=lambda r: r.get("peer_id", "")):
            ob = p.get("outbound")
            if isinstance(ob, dict) and ob.get("url"):
                out.append({"peer_id": p["peer_id"], "name": p.get("name", p["peer_id"]), **ob})
        return out

    def set_peer_policy(self, peer_id: str, *, allowed: Optional[bool] = None,
                        turn_cap: Optional[int] = None) -> dict:
        """The owner's switches for an authenticated peer (H563): ``allowed`` (a suspended
        peer keeps its credential and is refused with 403) and ``turn_cap`` (1 to
        :data:`MAX_TURN_CAP` tasks per conversation)."""
        if turn_cap is not None and (type(turn_cap) is not int or not 1 <= turn_cap <= MAX_TURN_CAP):
            raise ValueError("invalid_turn_cap")
        with self._lock:
            rec = self._peers.get(peer_id)
            if rec is None:
                raise KeyError("unknown peer")
            if turn_cap is not None:
                rec["turn_cap"] = turn_cap
            if allowed is not None:
                rec["allowed"] = bool(allowed)
            self._save()
            return {"peer_id": peer_id, "allowed": rec.get("allowed", True) is not False,
                    "turn_cap": _turn_cap(rec)}

    def _admit(self, peer_id: str) -> None:
        """The allow switch and the rate limit, for a peer whose signature verified."""
        rec = self._peers.get(peer_id) or {}
        if rec.get("allowed", True) is False:
            raise A2ARefused("peer_not_allowed", 403)
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._recent.get(peer_id, []) if now - t < RATE_WINDOW_SECONDS]
            if len(recent) >= RATE_LIMIT:
                self._recent[peer_id] = recent
                raise A2ARefused("rate_limited", 429)
            recent.append(now)
            self._recent[peer_id] = recent

    def verify_peer(self, peer_id: str, raw_body: Union[bytes, str], signature: str, *,
                    timestamp: Optional[str] = None, nonce: Optional[str] = None) -> bool:
        """Constant-time HMAC check that *raw_body* came from the allowlisted peer. With a
        *timestamp* and *nonce* (``X-A2A-Timestamp`` / ``X-A2A-Nonce``) the signature covers
        ``"<timestamp>.<nonce>." + body`` and the timestamp must be within
        :data:`REPLAY_WINDOW_SECONDS` of now (H563 review m4).

        Fails closed the same way for every malformed credential (H563): a stored record
        without a usable secret verifies nobody (an empty key is public), and a signature
        that is not ASCII is a bad signature, never an error a stranger could tell apart
        from an unknown peer id."""
        rec = self._peers.get(peer_id)
        if not isinstance(rec, dict) or not isinstance(signature, str) or not signature:
            return False
        secret = rec.get("secret")
        return isinstance(secret, str) and signature_holds(secret, raw_body, signature, timestamp=timestamp, nonce=nonce)

    def set_callback(self, peer_id: str, url: str, *, allow_lan: bool = False) -> dict:
        """Where this peer is told by itself what became of its tasks (H121), as its owner asked for; "" ends it.
        The address is the owner's word, never one that came with a task."""
        with self._lock:
            rec = self._peers.get(peer_id)
            if rec is None:
                raise KeyError("unknown peer")
            if not str(url or "").strip():
                rec.pop("callback", None)
            else:
                url, _origin = validate_outbound_url(url, allow_lan=bool(allow_lan))
                rec["callback"] = {"url": url, "allow_lan": bool(allow_lan), "since": time.time()}
            self._save()
            return {"peer_id": peer_id, "callback": {key: rec["callback"][key] for key in ("url", "allow_lan")}
                    if "callback" in rec else None}

    def callbacks(self) -> dict[str, dict]:
        """``{peer id: {"url", "allow_lan", "since", "secret"}}`` of the allowed peers that are told by themselves."""
        return {peer_id: {**rec["callback"], "secret": rec.get("secret")} for peer_id, rec in list(self._peers.items())
                if isinstance(rec, dict) and isinstance(rec.get("callback"), dict) and self.peer_allowed(peer_id)}

    def peer_name(self, peer_id: str) -> str:
        rec = self._peers.get(peer_id)
        return str((rec or {}).get("name") or peer_id)

    def peer_allowed(self, peer_id: str) -> bool:
        rec = self._peers.get(peer_id)
        return isinstance(rec, dict) and rec.get("allowed", True) is not False

    def admit_question(self, peer_id: str, raw_body: bytes, signature: str, *, timestamp: Optional[str],
                       nonce: Optional[str]) -> list[str]:
        """The tasks a peer asks about, or takes back (``{"tasks": [id, …]}``), once its signature, the moment and the
        allow switch hold (H246). Always bound to a moment, and counted against the peer's rate limit like a task."""
        if not a2a_enabled() or not nonce or not self.verify_peer(
                peer_id, raw_body, signature, timestamp=timestamp, nonce=nonce):
            raise PermissionError("rejected")
        now = time.monotonic()
        with self._lock:
            for key in [key for key, at in self._questions.items() if now - at > 2 * REPLAY_WINDOW_SECONDS]:
                self._questions.pop(key)
            if (peer_id, nonce) in self._questions:
                raise A2ARefused("replayed", 409)
        self._admit(peer_id)                       # a peer over its limit adds nothing to what is remembered
        with self._lock:
            self._questions[peer_id, nonce] = now
        try:
            asked = json.loads(raw_body)["tasks"]
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ValueError("invalid JSON body") from None
        if (not isinstance(asked, list) or not 0 < len(asked) <= MAX_ASKED
                or not all(isinstance(ident, str) and _CONTEXT_RE.fullmatch(ident) for ident in asked)):
            raise ValueError("invalid tasks")
        return list(dict.fromkeys(asked))

    # ── Inbound tasks (verified → pending; NEVER executed here) ───────────────

    def receive_task(self, peer_id: str, raw_body: Union[bytes, str], signature: str, *,
                     timestamp: Optional[str] = None, nonce: Optional[str] = None,
                     closed: bool = False) -> dict:
        """Accept a signed task from an allowlisted peer into the pending inbox.

        Fails closed: disabled service, unknown peer, or bad signature all raise.
        The task is only *recorded* — approval/execution is a separate, human step.

        A signed request is accepted once (H563 review m4): its nonce (or, for a peer that
        signs the body alone, its signature) is remembered, and a replay is refused with
        ``replayed`` before it can spend the peer's rate limit, turn cap or inbox room. A
        peer's own retry of the same task goes through ``Idempotency-Key``, which answers
        with the first receipt before this point.

        *closed* (H676): the owner refuses what would wait for them from another agent
        (``security.unattended_policy``), so an authenticated task is refused, not kept.
        """
        if not a2a_enabled():
            raise PermissionError("A2A is disabled (set JARVIS_A2A_ENABLED to enable)")
        if peer_id not in self._peers:
            raise PermissionError("unknown peer")
        if not self.verify_peer(peer_id, raw_body, signature, timestamp=timestamp, nonce=nonce):
            raise PermissionError("invalid signature")
        if _body_len(raw_body) > MAX_BODY_BYTES:            # before the budget or a parse (H563)
            raise A2ARefused("too_large", 413)
        replay_key = hashlib.sha256(
            f"{peer_id}\x00{nonce if nonce else signature.strip().removeprefix('sha256=')}".encode()).hexdigest()
        with self._lock:
            seen = self._seen_list()
            if replay_key in {row[0] for row in seen}:
                raise A2ARefused("replayed", 409)
            if not nonce and sum(1 for row in seen if not row[2] and row[3:] == [peer_id]) >= MAX_SEEN:
                raise A2ARefused("timestamp_required", 403)
        self._admit(peer_id)
        if closed:
            raise A2ARefused("unattended_origin_denied", 403)
        try:
            payload = json.loads(raw_body if isinstance(raw_body, str) else raw_body.decode("utf-8"))
        except (ValueError, TypeError, AttributeError, RecursionError) as exc:
            raise ValueError("invalid JSON body") from exc
        problem = _payload_problem(payload)        # a body that would break the store or the inbox
        if problem:
            raise ValueError(f"invalid task: {problem}")
        denied = _a2a_contract_denial(peer_id, payload, raw_body_len=_body_len(raw_body))
        if denied:
            raise PermissionError(f"contract denied: {denied}")

        context = context_of(payload)              # a malformed one raises ValueError (400)
        task = payload.get("task") if isinstance(payload, dict) and "task" in payload else payload
        view = inbound_view(peer_id, task)
        task_id = secrets.token_urlsafe(8)
        record = {
            "id": task_id,
            "peer_id": peer_id,
            "status": INBOUND_PENDING,
            "task": task,
            "view": view,
            "context_id": context,
            "received_at": time.time(),
        }
        with self._lock:
            if replay_key in {row[0] for row in seen}:      # the same request, concurrently
                raise A2ARefused("replayed", 409)
            cap = _turn_cap(self._peers.get(peer_id) or {})
            mine = [r for r in self._inbox if r.get("peer_id") == peer_id]
            if context is not None:
                turns = sum(1 for r in mine if r.get("context_id") == context)
            else:
                # H563 review m3: tasks naming no conversation share one per-peer bucket of
                # undecided tasks, so leaving the id out never escapes the cap.
                turns = sum(1 for r in mine if r.get("context_id") is None and r.get("status") == INBOUND_PENDING)
            if turns >= cap:
                raise A2ARefused("turn_cap", 429)
            if sum(1 for r in mine if r.get("status") == INBOUND_PENDING) >= MAX_PENDING_PER_PEER:
                raise A2ARefused("inbox_full", 429)
            inbox_before, seen_before = list(self._inbox), list(seen)
            if len(self._inbox) >= _MAX_INBOX:
                # Room is made from decided rows only: a pending task is never evicted for
                # another peer's (H563 review m5).
                decided = [r for r in self._inbox if r.get("status") != INBOUND_PENDING and not _being_answered(r)]
                if not decided:
                    raise A2ARefused("inbox_full", 429)
                drop = {id(r) for r in decided[:len(self._inbox) - _MAX_INBOX + 1]}
                self._inbox[:] = [r for r in self._inbox if id(r) not in drop]
            self._inbox.append(record)
            seen.append([replay_key, time.time(), bool(nonce), peer_id])
            self._prune_seen(seen)
            try:
                self._save()
            except BaseException:
                # A task the hub could not save is not kept (H563): memory never holds a row
                # the disk does not, and the peer, told it failed, may send it again.
                self._inbox[:] = inbox_before
                seen[:] = seen_before
                raise
        return {"id": task_id, "status": INBOUND_PENDING, "accepted": True}

    def _seen_list(self) -> list:
        """The remembered signed requests (caller holds the lock)."""
        if not isinstance(getattr(self, "_seen", None), list):
            self._seen = []
        return self._seen

    @staticmethod
    def _prune_seen(seen: list) -> None:
        """Timestamped requests are forgotten once outside the window (a replay of one is
        then refused by its timestamp). A body-only one is never dropped to make room (H563):
        :meth:`receive_task` refuses the next one instead."""
        horizon = time.time() - 2 * REPLAY_WINDOW_SECONDS
        seen[:] = [row for row in seen if not (row[2] and row[1] < horizon)]

    def list_inbox(self, status: Optional[str] = None, *, raw: bool = False) -> list[dict]:
        """Inbox rows, newest first, with the cleaned and framed ``view`` (computed for a row
        stored before views existed). The peer's raw ``task`` only with *raw*."""
        items = []
        for r in self._inbox:
            if status is not None and r.get("status") != status:
                continue
            row = dict(r)
            if not isinstance(row.get("view"), str):
                row["view"] = inbound_view(str(row.get("peer_id") or "unknown"), row.get("task"))
            if not raw:
                row.pop("task", None)
            items.append(row)
        return items[::-1]

    def row(self, task_id: str) -> Optional[dict]:
        """One inbox row with the peer's own task in it, or None."""
        return next((dict(r) for r in list(self._inbox) if r.get("id") == task_id), None)

    def note(self, task_id: str, **fields: Any) -> Optional[dict]:
        """Write down what became of a task (H246); a field that is None is taken away."""
        with self._lock:
            rec = next((r for r in self._inbox if r.get("id") == task_id), None)
            if rec is None:
                return None
            for key, value in fields.items():
                if value is None:
                    rec.pop(key, None)
                else:
                    rec[key] = value
            self._save()
            return dict(rec)

    def forget(self, task_id: str) -> None:
        """Take a task out again that could not be put before the owner: its peer is told that it was not taken."""
        with self._lock:
            self._inbox[:] = [r for r in self._inbox if r.get("id") != task_id]
            self._save()

    def decide(self, task_id: str, approve: bool) -> dict:
        """Approve or reject a pending inbound task. Approval does NOT execute it."""
        for rec in self._inbox:
            if rec["id"] == task_id:
                if rec["status"] != INBOUND_PENDING:
                    raise ValueError(f"task {task_id} already {rec['status']}")
                rec["status"] = INBOUND_APPROVED if approve else INBOUND_REJECTED
                rec["decided_at"] = time.time()
                with self._lock:
                    self._save()
                return dict(rec)
        raise ValueError(f"task {task_id} not found")


def _signed_bytes(raw_body: Union[bytes, str], timestamp: Optional[str], nonce: Optional[str]) -> Optional[bytes]:
    """What the peer signed: the body alone, or ``"<ts>.<nonce>." + body`` with both headers
    (the timestamp in seconds, within the replay window; the nonce 8-128 plain characters).
    None when only one is given or either is malformed or stale."""
    body = raw_body.encode("utf-8") if isinstance(raw_body, str) else raw_body
    if timestamp is None and nonce is None:
        return body
    if not isinstance(timestamp, str) or not isinstance(nonce, str) or not timestamp.isascii() \
            or not timestamp.isdigit() or len(timestamp) > 12 \
            or not re.fullmatch(r"[A-Za-z0-9._-]{8,128}", nonce):
        return None
    if abs(time.time() - int(timestamp)) > REPLAY_WINDOW_SECONDS:
        return None
    return f"{timestamp}.{nonce}.".encode() + body


def _being_answered(row: dict) -> bool:
    """An agent works on it, or the owner took it and has not sent an answer yet (H246)."""
    state = (row.get("work") or {}).get("state")
    return state == "working" or (bool(row.get("taken")) and state != "done" and row.get("status") == INBOUND_APPROVED)


def _turn_cap(rec: dict) -> int:
    cap = rec.get("turn_cap")
    return cap if type(cap) is int and 1 <= cap <= MAX_TURN_CAP else DEFAULT_TURN_CAP


_REGISTRY: Optional[A2ARegistry] = None
_REGISTRY_LOCK = threading.Lock()


def get_registry() -> A2ARegistry:
    """The process's one registry, shared by the A2A routes and the outbound tools."""
    global _REGISTRY
    with _REGISTRY_LOCK:
        if _REGISTRY is None:
            _REGISTRY = A2ARegistry()
        return _REGISTRY
