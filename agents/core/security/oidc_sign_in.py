"""The owner signs in with their own account at an OpenID Connect provider (H159).

Off until the owner names the provider, the hub's client there and which account is theirs
(``JARVIS_OIDC_ISSUER``, ``JARVIS_OIDC_CLIENT_ID``, ``JARVIS_OIDC_OWNER``; a confidential client
also has ``JARVIS_OIDC_CLIENT_SECRET``). It is the authorization-code flow with PKCE:

* :func:`begin` reads the provider's discovery document and returns the address to open and a
  sealed value for a cookie. That value holds the state, the nonce and the PKCE verifier; the
  hub keeps nothing for a sign-in that was only started, so strangers cannot fill it up. The
  sealing key lives as long as the process: a restart ends every sign-in under way.
* :func:`finish` takes the cookie and the provider's answer, spends the state, exchanges the code
  and verifies the ID token: signature (RS256 or ES256) by a key the provider publishes, issuer,
  audience, times and nonce. An account is the owner's when its subject is in
  ``JARVIS_OIDC_OWNER``, or its e-mail address is and the provider says it verified it. Everybody
  else at that provider is refused.

Nothing the provider issues is kept. The session that opens stands on the setting that let it in
(:func:`credential_valid`): take the account out of ``JARVIS_OIDC_OWNER``, or change the provider
or the client, and the sessions opened that way end.

The provider may be on the owner's own network. Requests go through the pinned client: https only
(http for a provider on this machine), no redirects, and an endpoint on another host than the
issuer must have a public address.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import math
import secrets
import threading
import time
from dataclasses import dataclass, field
from ipaddress import ip_address
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from cryptography.exceptions import InvalidSignature
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from agents.core.env_config import env_list, env_str
from agents.core.http_client import PluginEgressError, PluginHTTPClient, PluginTimeouts

logger = logging.getLogger("jarvis.oidc")

FLOW_SECONDS = 600
CLOCK_SKEW_SECONDS = 60
DISCOVERY_SECONDS = 600
#: How long a discovery that failed is not tried again: anybody can press the button.
DISCOVERY_RETRY_SECONDS = 15
MAX_ANSWER_BYTES = 512 * 1024
#: States that were used, kept until they would have expired anyway.
_MAX_SPENT = 1024
_now = time.time


class SignInFailed(Exception):
    """*reason* is a word of the authentication audit; *message* is for the person signing in.
    *unreachable*: the provider did not answer, so this was no attempt at the owner's account."""

    def __init__(self, reason: str, message: str, *, unreachable: bool = False):
        super().__init__(message)
        self.reason, self.message, self.unreachable = reason, message, unreachable


@dataclass(frozen=True)
class Provider:
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    owners: tuple[str, ...] = field(repr=False)
    name: str

    def credential(self, owner: str) -> str:
        """The hash a session opened for *owner* stands on; it changes with any of the three."""
        stated = json.dumps(["oidc", self.issuer, self.client_id, owner])
        return hashlib.sha256(stated.encode()).hexdigest()


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _address_ok(url: object) -> bool:
    """https with a host, or http to this machine; no user part and no fragment."""
    if not isinstance(url, str) or len(url) > 2048 or not url.isascii() or any(c <= " " for c in url):
        return False
    try:
        parts = urlsplit(url)
        host, _port = parts.hostname or "", parts.port
    except ValueError:
        return False
    if not host or parts.username is not None or parts.password is not None or parts.fragment:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and _loopback(host))


_said: set[str] = set()


def _say_once(problem: str) -> None:
    if problem not in _said:
        _said.add(problem)
        logger.warning("sign-in with an identity provider is off: %s", problem)


def _mailbox(address: str) -> str:
    """How an e-mail address is compared: only A to Z have a small form. Unicode folding would
    make another person's ``boſs@`` or ``boß@`` the owner's ``boss@``."""
    return address.lower() if address.isascii() else address


def provider() -> Provider | None:
    """The provider the owner set up, or None; an incomplete setting is said once in the log."""
    issuer = env_str("JARVIS_OIDC_ISSUER").strip()
    if not issuer:
        return None
    client_id = env_str("JARVIS_OIDC_CLIENT_ID").strip()
    owners = tuple(_mailbox(entry) if "@" in entry else entry for entry in env_list("JARVIS_OIDC_OWNER"))
    if not client_id or not owners:
        _say_once("JARVIS_OIDC_CLIENT_ID and JARVIS_OIDC_OWNER must be set too")
        return None
    if not _address_ok(issuer) or urlsplit(issuer).query:
        _say_once("JARVIS_OIDC_ISSUER must be an https address (http only for this machine)")
        return None
    name = " ".join(env_str("JARVIS_OIDC_NAME").split())[:40] or urlsplit(issuer).hostname or ""
    return Provider(issuer, client_id, env_str("JARVIS_OIDC_CLIENT_SECRET").strip(), owners, name)


def credential_valid(cred_hash: str) -> bool:
    """Whether the setting a session was opened under still names the same account."""
    current = provider()
    return current is not None and any(
        hmac.compare_digest(current.credential(owner), cred_hash) for owner in current.owners)


# ── talking to the provider ──────────────────────────────────────────────────────────

class _Client(PluginHTTPClient):
    def __init__(self, issuer: str):
        super().__init__("oidc-sign-in", timeouts=PluginTimeouts(connect=5.0, read=10.0, total=15.0))
        self._own_host = urlsplit(issuer).hostname

    def _manifest_mode(self, url: str) -> str:
        """The host the owner typed may be on their network; one that a document names may not."""
        return "owner" if urlsplit(url).hostname == self._own_host else "public"


_unreachable = "The identity provider could not be reached. Try again, or sign in another way."


async def _ask(issuer: str, method: str, url: str, **kwargs) -> tuple[int, dict]:
    """The provider's JSON object and status; a redirect is an answer, never followed."""
    try:
        async with (_Client(issuer) as client,
                    client.stream(method, url, follow_redirects=False, **kwargs) as response):
            status, body = response.status_code, bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_ANSWER_BYTES:
                    break
    except PluginEgressError as exc:
        logger.warning("identity provider not asked: %s", exc)
        raise SignInFailed("refused", _unreachable, unreachable=True) from None
    except Exception as exc:  # noqa: BLE001 - DNS, TLS, timeouts, an open breaker: one answer
        logger.warning("identity provider did not answer (type=%s)", type(exc).__name__)
        raise SignInFailed("refused", _unreachable, unreachable=True) from None
    if len(body) > MAX_ANSWER_BYTES or status >= 500:
        raise SignInFailed("refused", _unreachable, unreachable=True)
    try:
        answer = json.loads(bytes(body))
    except (ValueError, RecursionError):
        answer = None
    return status, answer if isinstance(answer, dict) else {}


_documents: dict[str, tuple[float, dict | None]] = {}
_lock = threading.Lock()


async def _discover(issuer: str) -> dict:
    with _lock:
        until, document = _documents.get(issuer, (0.0, None))
    if _now() < until:
        if document is None:
            raise SignInFailed("refused", _unreachable, unreachable=True)
        return document
    document = None
    try:
        status, answer = await _ask(issuer, "GET", issuer.rstrip("/") + "/.well-known/openid-configuration")
        endpoints = ("authorization_endpoint", "token_endpoint", "jwks_uri")
        stated = answer.get("issuer")
        if status != 200 or not isinstance(stated, str) or stated.rstrip("/") != issuer.rstrip("/"):
            logger.warning("identity provider: no OpenID configuration for the issuer that is set (HTTP %s)", status)
        elif not all(_address_ok(answer.get(name)) for name in endpoints):
            logger.warning("identity provider: an endpoint of its OpenID configuration is not https")
        else:
            document = answer
    finally:
        with _lock:
            _documents.clear()          # one provider at a time
            _documents[issuer] = (_now() + (DISCOVERY_SECONDS if document else DISCOVERY_RETRY_SECONDS), document)
    if document is None:
        raise SignInFailed("refused", _unreachable, unreachable=True)
    return document


# ── the two halves of a sign-in ──────────────────────────────────────────────────────

_seal = Fernet(Fernet.generate_key())
_spent: dict[str, float] = {}
_START_AGAIN = "This sign-in took too long, was already used, or was started in another browser. Start it again."


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


async def begin(redirect_uri: str) -> tuple[str, str]:
    """``(address to open, sealed cookie value)`` of a new sign-in."""
    current = provider()
    if current is None:
        raise SignInFailed("refused", "This hub has no identity provider set up.")
    document = await _discover(current.issuer)
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    flow = {"state": state, "nonce": nonce, "verifier": verifier, "redirect": redirect_uri,
            "issuer": current.issuer, "client": current.client_id, "until": _now() + FLOW_SECONDS}
    asked = {"response_type": "code", "client_id": current.client_id, "redirect_uri": redirect_uri,
             "scope": "openid email", "state": state, "nonce": nonce,
             "code_challenge": challenge, "code_challenge_method": "S256"}
    parts = urlsplit(document["authorization_endpoint"])
    query = urlencode([*parse_qsl(parts.query, keep_blank_values=True), *asked.items()])
    return urlunsplit(parts._replace(query=query)), _seal.encrypt(json.dumps(flow).encode()).decode()


def _take(sealed: str, state: str, redirect_uri: str, current: Provider) -> dict:
    """The sign-in this browser began, spent: a second use of the same state is refused."""
    try:
        flow = json.loads(_seal.decrypt(sealed.encode("ascii", "replace")))
    except (InvalidToken, ValueError):
        raise SignInFailed("malformed", _START_AGAIN) from None
    if (not hmac.compare_digest(_digest(flow["state"]), _digest(state)) or _now() >= flow["until"]
            or (flow["redirect"], flow["issuer"], flow["client"])
            != (redirect_uri, current.issuer, current.client_id)):
        raise SignInFailed("malformed", _START_AGAIN)
    mark = _digest(state)
    with _lock:
        for old in [key for key, until in _spent.items() if until <= _now()]:
            del _spent[old]
        if mark in _spent:
            raise SignInFailed("malformed", _START_AGAIN)
        while len(_spent) >= _MAX_SPENT:
            del _spent[next(iter(_spent))]
        _spent[mark] = flow["until"]
    return flow


def opened_here(sealed: str, state: str, redirect_uri: str) -> dict:
    """Check and spend the browser's half of the answer, before anything is asked of the provider."""
    current = provider()
    if current is None:
        raise SignInFailed("refused", "This hub has no identity provider set up.")
    return _take(sealed, state, redirect_uri, current)


async def finish(flow: dict, *, code: str, issuer: str | None) -> str:
    """The credential hash of the owner's session, once the provider vouched for the owner."""
    current = provider()
    if current is None or (current.issuer, current.client_id) != (flow["issuer"], flow["client"]):
        raise SignInFailed("malformed", _START_AGAIN)
    document = await _discover(current.issuer)
    if issuer is not None and issuer != document["issuer"]:       # RFC 9207: another provider's answer
        raise SignInFailed("invalid", "The answer came from another identity provider.")
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": flow["redirect"],
            "code_verifier": flow["verifier"], "client_id": current.client_id}
    headers = {"Accept": "application/json"}
    if current.client_secret:
        ways = document.get("token_endpoint_auth_methods_supported")
        if isinstance(ways, list) and "client_secret_basic" not in ways and "client_secret_post" in ways:
            form["client_secret"] = current.client_secret
        else:
            pair = f"{quote(current.client_id, safe='')}:{quote(current.client_secret, safe='')}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    status, answer = await _ask(current.issuer, "POST", document["token_endpoint"], data=form, headers=headers)
    token = answer.get("id_token")
    if status != 200 or not isinstance(token, str):
        # The provider's own short code (invalid_client, invalid_grant) tells the owner what to fix.
        said = answer.get("error")
        logger.warning("identity provider refused the sign-in (HTTP %s, %s)", status,
                       said if isinstance(said, str) and said.isidentifier() and len(said) < 40 else "no code")
        raise SignInFailed("invalid", "The identity provider did not confirm this sign-in. Start it again.")
    keys_status, keys = await _ask(current.issuer, "GET", document["jwks_uri"])
    if keys_status != 200:
        raise SignInFailed("refused", _unreachable, unreachable=True)
    try:
        claims = _claims(token, keys, document["issuer"], current.client_id, flow["nonce"])
    except (ValueError, TypeError, KeyError, RecursionError, InvalidSignature):
        logger.warning("identity provider: the ID token did not verify")
        raise SignInFailed("invalid", "The identity provider's answer could not be verified.") from None
    return _owner(current, claims)


def _owner(current: Provider, claims: dict) -> str:
    subject, email = claims["sub"], claims.get("email")
    if subject in current.owners and "@" not in subject:
        return current.credential(subject)
    if isinstance(email, str) and claims.get("email_verified") is True:
        email = _mailbox(email.strip())
        if "@" in email and email in current.owners:
            return current.credential(email)
    way = ("A name with an @ counts only as an e-mail address that the provider verified: its ID token must "
           "say email_verified, or the provider must use another subject." if "@" in subject
           else "If it is yours, add that to NERVA_OIDC_OWNER on the hub.")
    raise SignInFailed("refused", "This account is not the owner of this hub. To the identity provider it is "
                                  f"“{subject}”. {way}")


# ── the ID token ─────────────────────────────────────────────────────────────────────

def _decode(part: str) -> bytes:
    try:
        return base64.b64decode(part + "=" * (-len(part) % 4), altchars=b"-_", validate=True)
    except binascii.Error:
        raise ValueError("not base64url") from None


def _int(part: str) -> int:
    return int.from_bytes(_decode(part), "big")


def _verify(header: dict, signed: bytes, signature: bytes, keys: dict) -> None:
    kind = {"RS256": "RSA", "ES256": "EC"}[header["alg"]]
    found = [key for key in keys["keys"] if isinstance(key, dict) and key.get("kty") == kind
             and key.get("alg", header["alg"]) == header["alg"] and key.get("use", "sig") == "sig"
             and ("kid" not in header or key.get("kid") == header["kid"])]
    if len(found) != 1 or "crit" in header:
        raise ValueError("no single key for this signature")
    key = found[0]
    if kind == "RSA":
        modulus = _int(key["n"])
        if not 2048 <= modulus.bit_length() <= 8192:
            raise ValueError("RSA key size")
        rsa.RSAPublicNumbers(_int(key["e"]), modulus).public_key().verify(
            signature, signed, padding.PKCS1v15(), hashes.SHA256())
        return
    if key.get("crv") != "P-256" or len(signature) != 64:
        raise ValueError("EC key or signature")
    ec.EllipticCurvePublicNumbers(_int(key["x"]), _int(key["y"]), ec.SECP256R1()).public_key().verify(
        encode_dss_signature(int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")),
        signed, ec.ECDSA(hashes.SHA256()))


def _time(value: object) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("not a time")
    return float(value)


def _claims(token: str, keys: dict, issuer: str, client: str, nonce: str) -> dict:
    """The claims of an ID token meant for this hub and this sign-in; ValueError for any other."""
    head, payload, signature = token.split(".")
    header = json.loads(_decode(head))
    if not isinstance(header, dict):
        raise ValueError("header")
    _verify(header, f"{head}.{payload}".encode("ascii"), _decode(signature), keys)
    claims = json.loads(_decode(payload))
    audience = [claims["aud"]] if isinstance(claims["aud"], str) else claims["aud"]
    now = _now()
    if (claims["iss"] != issuer or not isinstance(audience, list) or client not in audience
            or ((len(audience) > 1 or "azp" in claims) and claims.get("azp") != client)):
        raise ValueError("issued by or for somebody else")
    if (_time(claims["exp"]) <= now - CLOCK_SKEW_SECONDS or _time(claims["iat"]) > now + CLOCK_SKEW_SECONDS
            or ("nbf" in claims and _time(claims["nbf"]) > now + CLOCK_SKEW_SECONDS)):
        raise ValueError("not valid now")
    if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(_digest(claims["nonce"]), _digest(nonce)):
        raise ValueError("another sign-in's token")
    if not isinstance(claims["sub"], str) or not 0 < len(claims["sub"]) <= 255:
        raise ValueError("subject")
    return claims
