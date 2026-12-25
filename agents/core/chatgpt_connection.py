"""Owner-authorized ChatGPT plan registration and catalog. This service never generates.

One selected registration per Nerva profile. Short encrypted transactions fence sends
and token rotation across processes. The OAuth browser binding and PKCE material expire
after ten minutes. Local disconnect forgets the account while preserving this host ID.

H366 — an access token lives an hour, so whoever needs it renews it: the page's model list and
the owner's own chat turn (:func:`renew_for_chat`). A refresh token works once and its
replacement comes in the answer, so a renewal runs in a task of its own that a stopped turn
does not cancel, one at a time over all processes, and what came back is stored unless the
owner has disconnected or signed in again meanwhile. The sign-in ends when the provider says
that the refresh token is spent, or when its answer has no usable tokens for the same account
and permission. A network that does not answer, and a refusal that does not say so, keep it.

OpenAI offers this sign-in to open-source tools and to projects that run on the user's own
computer: https://developers.openai.com/siwc/token-sharing-open-source (read 2026-12-24). Claude has no
such sign-in: "Anthropic does not permit third-party developers to offer Claude.ai login into
their own applications, or to route requests through Free, Pro, Max, or Ultra plan credentials
on behalf of their users" (https://code.claude.com/docs/en/legal-and-compliance, read
2026-12-24). Do not add one here; Claude is reached with an API key.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import math
import re
import secrets
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from agents.core import estop, managed_scope
from agents.core.http_client import PluginEgressError, PluginHTTPClient
from agents.core.llm import data_handling, physical_local
from agents.core.llm.nous_credentials import NousAuthStore
from agents.core.mcp.oauth_client import _pkce
from agents.core.paths import data_path

ISSUER = "https://auth.openai.com"
AUTHORIZE = ISSUER + "/api/accounts/authorize"
TOKEN = ISSUER + "/api/accounts/oauth/token"
JWKS = ISSUER + "/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"
CATALOG = RESOURCE + "/models"
CALLBACK_PATH = "/api/oauth/chatgpt/callback"
DYNAMIC = "dynamic_agent_client"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPES = {"openid", "offline_access", "resource.invoke", "chatgpt.tokens.use.direct"}
FLOW_TTL = 600
MAX_PENDING = 8
#: A token with less than this left is renewed before a request is made with it.
MARGIN = 60
#: The same before a chat answer, which may take ``responses.TIMEOUT`` (120 s) to arrive and is
#: checked against the sign-in again when it is complete.
CHAT_MARGIN = 240
#: One renewal gives up after RENEWAL_SECONDS. Its claim holds RENEWAL_LEASE, so one that a
#: crash cut off does not stop the next.
RENEWAL_SECONDS = 45
RENEWAL_LEASE = 60
#: The provider's codes for a refresh token that will never work again.
_SPENT = frozenset({"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                    "refresh_token_invalidated", "refresh_token_reused"})
#: Reasons after which only a new sign-in helps.
_ENDED = frozenset({"invalid_identity", "account_changed", "reauthorization_required",
                    "plan_permission_required", "invalid_token_response"})
_RENEWING: set[asyncio.Task] = set()
_now = time.time
logger = logging.getLogger("jarvis.chatgpt_plan")


class ConnectionError(Exception):
    """Only the static reason and HTTP status are suitable for the owner-facing route."""

    #: The status of a provider that refused without ending the sign-in, for ``provider_http_status``.
    response: httpx.Response | None = None

    def __init__(self, reason: str, status: int = 400):
        self.reason = reason
        self.status = status
        super().__init__(reason)

    @property
    def failure_kind(self) -> str:
        """What a chat turn that met this says to the owner (``provider_errors.FAILURE_KINDS``)."""
        if self.reason in _ENDED or self.reason in ("not_connected", "provider_denied"):
            return "auth"
        return "unreachable" if self.reason == "provider_unavailable" else "not_sent"


def _store(*, create=False):
    from agents.core.integration_keys import _store as broker_cipher
    from agents.core.memory.private_db import ensure_private

    path = data_path("security", "chatgpt-plan.sqlite3")
    if create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        ensure_private(path)
    else:
        try:
            path.stat()
        except FileNotFoundError:
            return None
    return NousAuthStore(path, cipher=broker_cipher())


@contextmanager
def _transaction():
    try:
        with _store(create=True).transaction() as record:
            yield record
    except ConnectionError:
        raise
    except Exception:
        raise ConnectionError("credential_store_unavailable", 503) from None


def _read():
    try:
        store = _store()
        return store.read() if store is not None else {}
    except Exception:
        raise ConnectionError("credential_store_unavailable", 503) from None


def _writable():
    try:
        managed_scope.check_writable()
    except Exception:
        raise ConnectionError("managed_configuration", 403) from None


def _available():
    if estop.is_engaged():
        raise ConnectionError("estop_engaged", 409)


def _text(value, maximum=16_384):
    return isinstance(value, str) and 0 < len(value) <= maximum and all(32 < ord(c) < 127 for c in value)


def _account(claims):
    """The address the owner knows the account by, from a verified ID token; "" without one."""
    address = claims.get("email")
    return address if _text(address, 254) and "@" in address else ""


def _crosses_kernel(title):
    """A sign-in lets this hub spend from another account, so adding or renewing one crosses the
    action kernel as a ``permission.grant``. The decision is the owner's, who is asking."""
    from agents.core.acquisition.promotion import cross_skill_gate
    from agents.core.kernel import Action, kernel_enabled

    def gate(payload):
        if not kernel_enabled():
            return "queue"
        from agents.core.app_state import get_orch
        from agents.core.kernel import binding

        decide = binding.make_action_kernel(get_orch())
        return "queue" if decide is None else decide(
            Action(kind="permission.grant", agent="jarvis", title=title, payload=payload)).verdict.value

    refused = cross_skill_gate(gate, {"kind": "permission.grant", "surface": "provider-sign-in", "key": "chatgpt-plan",
                                      "scope": "always", "requested_by": "owner", "risk_tier": 3,
                                      "reversible": True, "approval_mode": "owner"})
    if refused:
        raise ConnectionError("kernel_denied", 403)


def _record_event(preview, action):
    """One row of the hash-chained audit log. The account's address is not in it."""
    from agents.core.app_state import get_orch
    from agents.core.security.types import SecurityEvent, SecurityEventType

    try:
        get_orch().audit.log(SecurityEvent(event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                                           content_preview=preview, action_taken=action))
    except Exception:  # noqa: BLE001 - what it says has already happened at the provider
        logger.warning("could not audit a change of the ChatGPT plan's sign-in (%s)", action)


def status():
    record = _read()
    result = {"connected": bool(record.get("tokens"))}
    if record.get("account"):
        result["account"] = record["account"]
    if record.get("ended") and not result["connected"]:
        result["ended"] = True          # it was connected, and the provider ended it
    model = record.get("chat", {}).get("model")
    if model and _selected_chat(record, model):
        result["selected_model"] = model
    return result


def disconnect():
    _writable()
    with _transaction() as record:
        host = record.get("host")
        record.clear()
        if host:
            record.update(host=host, generation=secrets.token_urlsafe(24))
    return {"connected": False}


def start(redirect_uri: str, binding: str):
    _available()
    _writable()
    try:
        uri = urlsplit(redirect_uri)
        valid = (_text(redirect_uri, 256) and uri.port and
                 redirect_uri == f"http://127.0.0.1:{uri.port}{CALLBACK_PATH}")
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise ConnectionError("invalid_redirect")
    if not _text(binding, 512):
        raise ConnectionError("invalid_binding")
    _crosses_kernel("Sign in with a ChatGPT plan")
    from agents.core.security.website_policy import website_refusal
    try:
        blocked = website_refusal(AUTHORIZE)
    except Exception:
        blocked = True
    if blocked:
        raise ConnectionError("egress_refused", 403)

    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    verifier, challenge = _pkce()
    now = _now()
    with _transaction() as record:
        offers = {k: v for k, v in record.get("offers", {}).items() if now < v["expires"]}
        if len(offers) >= MAX_PENDING:
            raise ConnectionError("too_many_attempts", 429)
        if "host" not in record:
            record["host"] = uuid.uuid4().urn
        if "generation" not in record:
            record["generation"] = secrets.token_urlsafe(24)
        selected = record.get("client")
        offers[state] = {"binding": hashlib.sha256(binding.encode()).hexdigest(), "nonce": nonce,
                         "verifier": verifier, "redirect": redirect_uri, "expires": now + FLOW_TTL}
        record["offers"] = offers
        host = record["host"]
    params = {"client_id": selected or DYNAMIC, "ext_agent_host_id": host, "scope": SCOPES,
              "response_type": "code", "redirect_uri": redirect_uri, "resource": RESOURCE,
              "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"}
    if not selected:
        params["agent_name_hint"] = "Nerva"
    return {"url": AUTHORIZE + "?" + urlencode(params), "state": state}


def _take(state, binding):
    if not _text(state, 128) or not _text(binding, 512):
        raise ConnectionError("invalid_attempt")
    with _transaction() as record:
        offers = record.get("offers", {})
        offer = offers.get(state)
        if not offer or not hmac.compare_digest(offer["binding"], hashlib.sha256(binding.encode()).hexdigest()):
            raise ConnectionError("invalid_attempt")
        del offers[state]
        generation, client, subject = record["generation"], record.get("client"), record.get("subject")
    if _now() >= offer["expires"]:
        raise ConnectionError("invalid_attempt")
    return offer, generation, client, subject


def _current(generation, record=None):
    record = _read() if record is None else record
    if record.get("generation") != generation:
        raise ConnectionError("connection_changed", 409)


def _http():
    return PluginHTTPClient("chatgpt-plan")


def _spent(body) -> bool:
    try:
        error = json.loads(body).get("error")
        code = (error.get("code") or error.get("type")) if isinstance(error, dict) else error
        return isinstance(code, str) and code in _SPENT
    except (AttributeError, ValueError):
        return False


async def _json(method, endpoint, generation, *, in_turn=False, **kwargs):
    """Only fixed destinations. Policy/estop and the selected registration apply to each leg.

    *in_turn*: a renewal inside a chat turn. The turn's own guards hold the conversation to one
    destination and one generation, and this request has nothing of it; the turn passed them
    before it asked for the renewal, and passes them again before anything is sent."""
    _available()
    _current(generation)
    request = httpx.Request(method, endpoint, **kwargs)
    try:
        physical_local.check_physical_local_request(request, None, "chatgpt-plan")
        if not in_turn:
            await data_handling.check_physical_request(request)
        async with (_http() as client,
                    client.stream(method, endpoint, follow_redirects=False, **kwargs) as response):
            # Account model catalogs include long model instructions and tool descriptions.
            limit = 4 * 1024 * 1024 if endpoint == CATALOG else 512 * 1024
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                if len(body) + len(chunk) > limit:
                    raise ConnectionError("invalid_provider_response", 502)
                body.extend(chunk)
            if response.status_code != 200:
                if endpoint == TOKEN and response.status_code in (400, 401, 403) and _spent(body):
                    raise ConnectionError("reauthorization_required", 409)
                if response.status_code in (401, 403):
                    denied = ConnectionError("provider_denied", 403)
                    denied.response = httpx.Response(response.status_code)
                    raise denied
                raise ConnectionError("provider_unavailable", 502)
            result = json.loads(body)
            if not isinstance(result, dict):
                raise ConnectionError("invalid_provider_response", 502)
    except ConnectionError:
        raise
    except (PluginEgressError, data_handling.DataHandlingRefused):
        raise ConnectionError("egress_refused", 403) from None
    except Exception:
        raise ConnectionError("provider_unavailable", 502) from None
    _current(generation)
    return result


def _decode(part):
    if not isinstance(part, str) or not re.fullmatch("[A-Za-z0-9_-]+", part):
        raise ValueError
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


async def _identity(token, client, nonce, generation, *, jwks=None):
    """The claims of a verified ID token. *jwks*: the keys read before a renewal."""
    if not _text(token):
        raise ConnectionError("invalid_identity", 403)
    refreshing = jwks is not None
    if jwks is None:
        jwks = await _json("GET", JWKS, generation)
    try:
        header, payload, signature = token.split(".")
        meta = json.loads(_decode(header))
        if meta["alg"] != "RS256" or not _text(meta["kid"], 256) or "crit" in meta:
            raise ValueError
        key, = [k for k in jwks["keys"] if k.get("kid") == meta["kid"] and k.get("kty") == "RSA"
                and k.get("alg", "RS256") == "RS256" and k.get("use", "sig") == "sig"
                and "verify" in k.get("key_ops", ["verify"])]
        modulus, exponent = _decode(key["n"]), _decode(key["e"])
        if not 256 <= len(modulus) <= 1024 or not 1 <= len(exponent) <= 8:
            raise ValueError
        public = rsa.RSAPublicNumbers(int.from_bytes(exponent, "big"), int.from_bytes(modulus, "big")).public_key()
        public.verify(_decode(signature), f"{header}.{payload}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
        claims = json.loads(_decode(payload))
        aud = claims["aud"]
        audience = [aud] if isinstance(aud, str) else aud
        if not isinstance(audience, list) or client not in audience:
            raise ValueError
        if (len(audience) != 1 or "azp" in claims) and claims.get("azp") != client:
            raise ValueError
        if claims["iss"] != ISSUER or not _text(claims["sub"], 255):
            raise ValueError
        now = _now()
        if not _number(claims["exp"]) or claims["exp"] <= now:
            raise ValueError
        if not _number(claims["iat"]) or claims["iat"] > now + 5 or claims["iat"] >= claims["exp"]:
            raise ValueError
        if "nbf" in claims and (not _number(claims["nbf"]) or claims["nbf"] > now + 5):
            raise ValueError
        if (not refreshing or "nonce" in claims) and (
            not _text(claims.get("nonce"), 256) or not hmac.compare_digest(claims["nonce"], nonce)
        ):
            raise ValueError
        return claims
    except Exception:
        raise ConnectionError("invalid_identity", 403) from None


def _other_client(token, client) -> bool:
    """Whether an access token says it was issued to another registration. It is read, not
    verified: the provider judges it on every request."""
    try:
        claims = json.loads(_decode(token.split(".")[1]))
    except (IndexError, ValueError):
        return False
    return isinstance(claims, dict) and claims.get("client_id", client) != client


def _tokens(data, client, *, previous=None):
    scope = data.get("scope", previous["scope"] if previous else None)
    if not isinstance(scope, str) or len(scope) > 2048 or not PLAN_SCOPES.issubset(scope.split()):
        raise ConnectionError("plan_permission_required", 403)
    kind = data.get("token_type")
    if not isinstance(kind, str) or kind.lower() != "bearer" or not all(
        _text(data.get(name)) for name in ("access_token", "refresh_token")
    ):
        raise ConnectionError("invalid_token_response", 502)
    if _other_client(data["access_token"], client):
        raise ConnectionError("invalid_identity", 403)
    expires = data.get("expires_in")
    if type(expires) is not int or not 0 < expires <= 2**31:
        raise ConnectionError("invalid_token_response", 502)
    return {"access": data["access_token"], "refresh": data["refresh_token"], "scope": scope,
            "expires": _now() + expires}


async def complete(state, binding, *, code=None, client_id=None, error=None):
    await asyncio.to_thread(_crosses_kernel, "Sign in with a ChatGPT plan")
    offer, generation, selected, subject = _take(state, binding)
    _available()
    _writable()
    if error is not None:
        raise ConnectionError("authorization_declined", 403)
    if not _text(code, 4096):
        raise ConnectionError("invalid_callback")
    client = selected if client_id is None else client_id
    if not _text(client, 256) or client == DYNAMIC or (selected and selected != client):
        raise ConnectionError("invalid_registration")
    data = await _json("POST", TOKEN, generation, data={"grant_type": "authorization_code",
                       "client_id": client, "redirect_uri": offer["redirect"], "resource": RESOURCE,
                       "code": code, "code_verifier": offer["verifier"]})
    claims = await _identity(data.get("id_token"), client, offer["nonce"], generation)
    identity = claims["sub"]
    if subject and identity != subject:
        raise ConnectionError("account_changed", 409)
    try:
        tokens = _tokens(data, client)
    except ConnectionError as exc:
        if exc.reason != "plan_permission_required":
            raise
        # Retain the verified registration for reauthorization. No usable grant.
        tokens = None
    if tokens:
        tokens.update(id_token=data["id_token"], nonce=offer["nonce"])
    with _transaction() as record:
        _current(generation, record)
        _writable()
        _available()
        record.update(client=client, subject=identity, account=_account(claims),
                      generation=secrets.token_urlsafe(24), offers={})
        record.pop("chat", None)
        record.pop("ended", None)
        if tokens:
            record["tokens"] = tokens
        else:
            record.pop("tokens", None)
        record.pop("refreshing", None)
    if not tokens:
        raise ConnectionError("plan_permission_required", 403)
    return {"connected": True}


async def _refresh(generation, margin, in_turn):
    """Claim the renewal, send it, store the replacement. A claim whose holder died is taken over."""
    claim = secrets.token_urlsafe(24)
    with _transaction() as current:
        _current(generation, current)
        if not current.get("tokens"):
            raise ConnectionError("reauthorization_required", 409)
        if current["tokens"]["expires"] > _now() + margin:
            return current["tokens"]["access"]
        if 0 < current.get("refreshing", {}).get("until", 0) - _now() <= RENEWAL_LEASE:
            raise ConnectionError("refresh_in_progress", 409)
        _writable()
        current["refreshing"] = {"id": claim, "until": _now() + RENEWAL_LEASE}
        previous, client, subject = current["tokens"], current["client"], current["subject"]
    reason = "provider_unavailable"
    try:
        async with asyncio.timeout(RENEWAL_SECONDS):
            await asyncio.to_thread(_crosses_kernel, "Renew the ChatGPT plan sign-in")
            # Before the refresh token is spent: after that, only the new tokens are worth anything.
            jwks = await _json("GET", JWKS, generation, in_turn=in_turn)
            data = await _json("POST", TOKEN, generation, in_turn=in_turn,
                               data={"grant_type": "refresh_token", "client_id": client,
                                     "refresh_token": previous["refresh"], "resource": RESOURCE})
        updated = _tokens(data, client, previous=previous)
        updated.update(id_token=previous["id_token"], nonce=previous["nonce"])
        account = None
        if "id_token" in data:
            claims = await _identity(data["id_token"], client, previous["nonce"], generation, jwks=jwks)
            if claims["sub"] != subject:
                raise ConnectionError("account_changed", 409)
            updated["id_token"], account = data["id_token"], _account(claims)
        with _transaction() as current:
            _current(generation, current)
            if current.get("refreshing", {}).get("id") != claim:
                raise ConnectionError("connection_changed", 409)
            current["tokens"] = updated
            current.pop("refreshing")
            if account:
                current["account"] = account
        await asyncio.to_thread(_record_event, "ChatGPT plan sign-in renewed", "chatgpt_plan_renewed")
        return updated["access"]
    except TimeoutError:
        raise ConnectionError(reason, 502) from None
    except ConnectionError as exc:
        reason = exc.reason
        raise
    finally:
        await _release(claim, reason)


async def _release(claim, reason):
    """Let go of a renewal that is still claimed: it did not end in new tokens."""
    with _transaction() as current:
        if current.get("refreshing", {}).get("id") != claim:
            return
        current.pop("refreshing")
        ended = reason in _ENDED
        if ended:
            current.pop("tokens", None)
            current["ended"] = True
    if ended:
        await asyncio.to_thread(_record_event, f"ChatGPT plan sign-in ended: {reason}", "chatgpt_plan_ended")


async def _renewed(generation, margin, *, in_turn=False):
    """A usable access token. The renewal is a task of its own: a turn that is stopped must not
    lose the one answer that has the next refresh token in it."""
    task = asyncio.create_task(_refresh(generation, margin, in_turn))
    _RENEWING.add(task)
    task.add_done_callback(_renewal_done)
    return await asyncio.shield(task)


def _renewal_done(task):
    _RENEWING.discard(task)
    if not task.cancelled():
        task.exception()        # read, so one that nobody waits for is not reported as lost


async def models():
    record = _read()
    if not record.get("tokens"):
        raise ConnectionError("not_connected", 409)
    generation = record["generation"]
    access = record["tokens"]["access"]
    if record["tokens"]["expires"] <= _now() + MARGIN:
        access = await _renewed(generation, MARGIN)
    catalog = await _json("GET", CATALOG, generation, headers={"Authorization": "Bearer " + access})
    entries = catalog.get("models")
    if not isinstance(entries, list):
        raise ConnectionError("invalid_provider_response", 502)
    return {"models": [{"slug": item["slug"], "display_name": item["display_name"]} for item in entries
                       if isinstance(item, dict) and item.get("visibility") == "list" and _text(item.get("slug"), 256)
                       and isinstance(item.get("display_name"), str) and 0 < len(item["display_name"]) <= 256]}


@dataclass(frozen=True)
class _ChatSelection:
    registration: str
    model: str


async def prepare_chat_selection(model):
    _writable()
    if not _text(model, 120):
        raise ConnectionError("invalid_model", 422)
    registration = _read().get("generation")
    visible = await models()
    _current(registration)
    if not any(row["slug"] == model for row in visible["models"]):
        raise ConnectionError("model_unavailable", 409)
    return _ChatSelection(registration, model)


def _pair_revision(model):
    from agents.core.settings_db import compatible_pair_state

    try:
        revision, provider, current = compatible_pair_state()
    except Exception:
        raise ConnectionError("selection_unavailable", 503) from None
    return revision if (provider, current) == ("chatgpt-plan", model) else None


def select_for_chat(model, selection):
    _available()
    _writable()
    revision = _pair_revision(model)
    if revision is None or not isinstance(selection, _ChatSelection) or selection.model != model:
        raise ConnectionError("selection_changed", 409)
    with _transaction() as record:
        _current(selection.registration, record)
        if not record.get("tokens"):
            raise ConnectionError("not_connected", 409)
        record["chat"] = {"model": model, "revision": revision, "generation": secrets.token_urlsafe(24)}
    return {"model": model}


def _selected_chat(record, model):
    chat = record.get("chat")
    if (record.get("tokens") and chat and model == chat["model"]
            and _pair_revision(model) == chat["revision"]):
        return chat["generation"]
    return None


def selected_chat_generation(model):
    return _selected_chat(_read(), model)


async def renew_for_chat(model, generation):
    """Before the owner's own chat message is sent: a sign-in that is about to run out is renewed,
    and a renewal that is already under way is waited for. The selection is not renewed."""
    give_up = time.monotonic() + RENEWAL_LEASE
    while True:
        record = _read()
        if not generation or _selected_chat(record, model) != generation:
            raise ConnectionError("selection_changed", 409)
        if record["tokens"]["expires"] > _now() + CHAT_MARGIN:
            return
        try:
            await _renewed(record["generation"], CHAT_MARGIN, in_turn=True)
            return
        except ConnectionError as exc:
            if exc.reason != "refresh_in_progress" or time.monotonic() > give_up:
                if exc.reason not in _ENDED and record["tokens"]["expires"] > _now() + MARGIN:
                    return              # what is left is enough to ask with now
                raise
        await asyncio.sleep(0.1)


def access_refused(token):
    """The provider refused *token* before its time. The next use renews it, which also finds out
    whether the owner has withdrawn the access."""
    try:
        with _transaction() as record:
            if record.get("tokens", {}).get("access") == token:
                record["tokens"]["expires"] = 0
    except ConnectionError:
        logger.warning("a refused ChatGPT plan sign-in could not be marked for renewal")


def signed_in():
    """``(account, which sign-in, its access token)`` as stored now, for the proof on the
    Integrations page (``selection_proof``); empty when there is none or it cannot be read."""
    try:
        record = _read()
    except ConnectionError:
        return "", "", ""
    if not record.get("tokens"):
        return "", "", ""
    return record.get("account", ""), record["generation"], record["tokens"]["access"]


def access_for_chat(model, generation):
    """A text turn may use its reviewed selection and a usable token (:func:`renew_for_chat`)."""
    from agents.core.security.website_policy import website_refusal

    _available()
    if website_refusal(RESOURCE + "/responses"):
        raise ConnectionError("egress_refused", 403)
    record = _read()
    if not generation or _selected_chat(record, model) != generation:
        raise ConnectionError("selection_changed", 409)
    tokens = record["tokens"]
    if tokens["expires"] <= _now() + MARGIN:
        raise ConnectionError("refresh_connection", 409)
    return tokens["access"]
