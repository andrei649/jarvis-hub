"""H385: the owner's Nous Portal account as a chat model, from consent to withdrawal.

Signing in to Nous (H277) served pictures only. This module is the one place that says whether the
same account may answer a conversation, and it says no until every step was taken by the owner:

1. **allow**: the owner read :func:`terms` and agreed. What is kept is the digest of that text, so
   a changed text (or another portal address) asks again. Before that nothing of this flow
   contacts the portal, not even for the list of models.
2. **sign in**: the device login of :mod:`nous_auth`.
3. **model**: one model of the account's own list, with the price and size that list gives.
4. **use**: only where the owner names it: a message, a conversation, an agent, a channel, or a row
   of the fallback list. It is never the hub's cloud provider and no routing picks it.

The state lives in the account's own encrypted record (``NousAuthStore``), under ``portal``: no
second store of consents or keys. Signing out empties the record and with it the permission.

*Generation* is a random mark that changes with the consent, the account and the model. An adapter
carries the one it was built with and is refused when it no longer matches, so a withdrawal also
stops a turn that had already begun.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import math
import re
import secrets
import sqlite3
import time
from collections.abc import Callable
from typing import Any

import httpx

from .nous_auth import NousAuthError, NousAuthService, _transport_factory, _url
from .nous_credentials import usable_inference_token

logger = logging.getLogger("jarvis.llm.nous_portal")

PROVIDER = "nous-portal"
#: The one account this flow uses; ``nerva auth nous`` can hold others for pictures.
ACCOUNT = "default"
#: What each request says about where it comes from, and nothing else.
TAGS = ("product=nerva",)
WHERE = "Console > Start > Integrations > Nous Portal, or `nerva portal`"
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+\-]{0,255}\Z", re.ASCII)

_MAX_LIST = 8 * 1024 * 1024
_LIST_SECONDS = 20.0
#: How long a caller waits for a renewal another process or turn is making.
RENEW_WAIT = 20.0
#: The background renewal: when less than this is left, and what it does when the portal is away.
KEEP_MARGIN = 30 * 60
KEEP_RETRY = 15 * 60
KEEP_RETRY_MOST = 6 * 3600
KEEP_TRIES = 8

TOOLS = ("Web search and page reading go through the portal only after you turn each on. Pictures, voice, browser and "
         "terminal tools do not go through it; they use your own keys or this computer.")

_now = time.time


class PortalError(Exception):
    """``reason`` is a code; ``str()`` is the sentence for the owner."""

    def __init__(self, reason: str, text: str, status: int = 409):
        super().__init__(text)
        self.reason, self.status = reason, status


class SignInEnded(PortalError):
    """The stored sign-in cannot be used or renewed any more."""

    def __init__(self) -> None:
        super().__init__("sign_in_ended", f"the Nous sign-in has ended; sign in again ({WHERE})")


def service() -> NousAuthService:
    return NousAuthService()


# ── what the owner agrees to ──────────────────────────────────────────────────────

def _host(url: str) -> str:
    return httpx.URL(url).netloc.decode("ascii")


def terms(auth: NousAuthService | None = None) -> list[str]:
    """What using the account means, for this hub's addresses. A changed line asks again."""
    auth = auth or service()
    try:
        portal, override = _host(auth._portal()), auth._inference_override()
    except NousAuthError:
        raise PortalError("invalid_configuration", "JARVIS_NOUS_PORTAL_URL or JARVIS_NOUS_INFERENCE_BASE_URL is not "
                                                   "a valid address; correct it first") from None
    answers = (_host(override) if override else
               "inference-api.nousresearch.com, or welcome-api.nousresearch.com for a new free account")
    return [
        f"Who gets it: Nous Research, at {portal} (sign-in) and {answers} (answers). The portal chooses the company "
        "that runs each model, and that company gets the same text.",
        "What is sent: for each answer, your message with the instructions, earlier messages, files, memory and tool "
        "results that the answer is written from. In the web chat, earlier messages go only when you choose so.",
        "How a request is marked: with the fixed words product=nerva. Beside the text above it names no person, "
        "conversation, file or computer. The portal knows the account you sign in with, and sees your internet address "
        "as any website does.",
        "Training and storage: Nerva has not verified what Nous Research and those companies do with the text. They may "
        "keep it or use it for training.",
        "Cost: the account is billed. Nerva counts each request at the price in the portal's own list, and your daily "
        "cloud limit holds for it.",
        "When it is used: only where you choose it: a message, a conversation, an agent, a channel, a row of the "
        "fallback list, or, each after a question of its own, a web tool and the programs on this computer. frigga, "
        "ultron and howard never use it.",
        "The sign-in: while one of those places uses the account, Nerva renews the sign-in in the background.",
        "Withdraw at any time: Nerva deletes the sign-in, asks the portal to end it, and takes the account out of every "
        "place that chose it.",
    ]


def revision(lines: list[str]) -> str:
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


# ── the record ────────────────────────────────────────────────────────────────────

def _read(auth: NousAuthService) -> dict[str, Any]:
    try:
        return auth.store.read(ACCOUNT)
    except Exception:  # noqa: BLE001 - an unreadable record allows nothing
        raise PortalError("unreadable", "the saved Nous sign-in could not be read", 503) from None


def _portal(state: dict[str, Any]) -> dict[str, Any]:
    found = state.get("portal")
    return found if isinstance(found, dict) else {}


def _change(auth: NousAuthService, change: Callable[[dict, dict], Any]) -> Any:
    """Run *change(state, portal)* in one transaction and keep what it leaves in *portal*."""
    try:
        with auth.store.transaction(ACCOUNT) as state:
            portal = dict(_portal(state))
            result = change(state, portal)
            if portal:
                state["portal"] = portal
            else:
                state.pop("portal", None)
            return result
    except PortalError:
        raise
    except sqlite3.OperationalError:
        raise PortalError("busy", "the Nous sign-in is in use by another part of Nerva; try again in a moment", 503) from None
    except Exception:  # noqa: BLE001
        raise PortalError("unreadable", "the saved Nous sign-in could not be read or written", 503) from None


def _subject(access: Any) -> str:
    """A mark of the account a sign-in belongs to (its digest, so no name is kept), or ""."""
    from .nous_credentials import _jwt_payload

    found = (_jwt_payload(access) or {}).get("sub")
    return _digest(found) if isinstance(found, str) and found else ""


def signed_in_again(state: dict[str, Any], access: str) -> None:
    """``nous_auth``: a new device login replaces the tokens. The owner made it, so the consent
    stands; the model, the test, the tools and the proxy of another account do not."""
    portal = _portal(state)
    if not portal:
        return
    same = bool(portal.get("subject")) and portal["subject"] == _subject(access)
    kept = {"consent"} | ({"model", "tried", "subject", "parts"} if same else set())
    state["portal"] = {**{key: portal[key] for key in kept if key in portal}, "generation": secrets.token_urlsafe(24)}


def _sign_in(auth: NousAuthService, state: dict[str, Any]) -> str:
    """``ok``, ``none`` (never signed in) or ``ended``."""
    if state.get("quarantine_reason") or _portal(state).get("refused_twice"):
        return "ended"
    if not (state.get("access_token") or state.get("agent_key") or state.get("refresh_token")):
        return "none"
    if state.get("portal_base_url") != auth._portal() or state.get("client_id") != auth.env.get("JARVIS_NOUS_CLIENT_ID"):
        return "ended"
    if not state.get("refresh_token") and usable_inference_token(state, now=auth._now()) is None:
        return "ended"
    return "ok"


def _consented(auth: NousAuthService, portal: dict[str, Any]) -> bool:
    consent = portal.get("consent")
    return isinstance(consent, dict) and consent.get("revision") == revision(terms(auth))


# ── may it be used ────────────────────────────────────────────────────────────────

def hub_hold() -> str:
    """Why this hub sends nothing to the portal whatever the owner chose, or ""."""
    from agents.core import estop, safe_mode
    from agents.core.env_config import env_flag

    if env_flag("JARVIS_STRICT_LOCAL", False):
        return "this hub is strictly local (JARVIS_STRICT_LOCAL)"
    if safe_mode.enabled():
        return "the hub runs in safe mode"
    if estop.is_engaged():
        return "the emergency stop is on"
    return ""


def _permission(auth: NousAuthService, state: dict[str, Any], *, signed_in: bool = True) -> None:
    """Raise unless the consent stands (and, with *signed_in*, the account is there)."""
    if held := hub_hold():
        raise PortalError("held", held)
    portal = _portal(state)
    if not portal.get("consent"):
        raise PortalError("not_allowed", f"you have not allowed Nous Portal for chat ({WHERE})")
    if not _consented(auth, portal):
        raise PortalError("terms_changed", "what Nous Portal gets has changed since you allowed it; read it and allow "
                                           f"it again ({WHERE})")
    if signed_in:
        found = _sign_in(auth, state)
        if found == "none":
            raise PortalError("not_signed_in", f"you are not signed in to Nous Portal ({WHERE})")
        if found == "ended":
            raise SignInEnded()


def _ready(auth: NousAuthService, state: dict[str, Any], model: str, generation: str | None) -> dict[str, Any]:
    _permission(auth, state)
    portal = _portal(state)
    chosen = portal.get("model")
    if not isinstance(chosen, dict):
        raise PortalError("no_model", f"no Nous Portal model is chosen ({WHERE})")
    if model != chosen["id"]:
        raise PortalError("other_model", f"Nous Portal is set up for {chosen['id']}")
    if generation is not None and generation != portal.get("generation"):
        raise PortalError("changed", "the Nous Portal account or its permission changed during this turn")
    return portal


def chosen() -> dict[str, Any] | None:
    """The chosen model ``{id, name, context, input, output, cached, checked}`` while the consent
    stands, or None. Read from this computer."""
    try:
        auth = service()
        portal = _portal(_read(auth))
        return dict(portal["model"]) if isinstance(portal.get("model"), dict) and _consented(auth, portal) else None
    except PortalError:
        return None


def problem(model: str) -> str:
    """Why the account cannot answer with *model* now, or ""."""
    try:
        auth = service()
        _ready(auth, _read(auth), model, None)
    except PortalError as exc:
        return str(exc)
    return ""


def binding(model: str, generation: str | None = None) -> tuple[str, str]:
    """``(generation, inference address)`` an adapter for *model* is built with, or raises."""
    auth = service()
    state = _read(auth)
    portal = _ready(auth, state, model, generation)
    return portal["generation"], auth._inference(state.get("inference_base_url"))


# ── the credential of one request ─────────────────────────────────────────────────

def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def present(model: str, generation: str) -> tuple[str, bool]:
    """``(access, must be renewed first)`` for one request that is about to leave."""
    auth = service()
    state = _read(auth)
    portal = _ready(auth, state, model, generation)
    access = usable_inference_token(state, now=auth._now())
    if access is None or portal.get("refused") == _digest(access):
        return "", True
    return access, False


def refused(access: str) -> None:
    """The portal turned *access* down before its time: the next request renews the sign-in. If a
    renewed one is turned down as well, only a new sign-in helps, and nothing more is asked for."""
    def change(state, portal):
        if portal and state.get("access_token") == access:
            # Two requests turned down with the same sign-in are one refusal: it was not renewed in between.
            if portal.get("refused") not in (None, _digest(access)):
                portal["refused_twice"] = True
            portal["refused"] = _digest(access)

    try:
        _change(service(), change)
    except PortalError:
        logger.warning("a refused Nous sign-in could not be marked for renewal")


def accepted(access: str) -> None:
    """The portal answered: an earlier refusal is over."""
    auth = service()
    try:
        if _portal(_read(auth)).get("refused") not in (None, _digest(access)):
            _change(auth, lambda _state, portal: portal.pop("refused", None))
    except PortalError:
        logger.warning("the Nous sign-in's state could not be updated")


def _renew_now(stale: str | None = None) -> None:
    """Renew the sign-in, waiting for a renewal that is already under way."""
    auth, give_up = service(), time.monotonic() + RENEW_WAIT
    while True:
        try:
            if stale is None:                     # also one that the portal turned down before its time
                state = _read(auth)
                access = usable_inference_token(state, now=auth._now())
                if access is not None and _portal(state).get("refused") == _digest(access):
                    stale = access
            auth.prepare_credentials(ACCOUNT, force_refresh=stale is not None, stale_access_token=stale)
            if _portal(_read(auth)).get("renewal"):
                _change(auth, lambda _state, portal: portal.pop("renewal", None))
            return
        except NousAuthError as exc:
            if exc.reason in ("reauth_required", "unusable_token"):
                raise SignInEnded() from None
            raise PortalError("unreachable", "Nous Portal could not be reached to renew the sign-in; try again in a "
                                             "moment", 503) from None
        except sqlite3.OperationalError:
            if time.monotonic() > give_up:
                raise PortalError("busy", "the Nous sign-in is being renewed elsewhere; try again in a moment", 503) from None
            time.sleep(0.1)


async def apart(work: Callable[..., Any], *args: Any) -> Any:
    """*work* in a thread and outside the running turn: the turn's own rules bind it to one
    destination, and a sign-in request has nothing of the turn. A turn that is stopped does not cut
    it off: the answer to a renewal holds the only next sign-in."""
    loop = asyncio.get_running_loop()
    return await asyncio.shield(loop.run_in_executor(None, contextvars.Context().run, work, *args))


async def renew() -> None:
    await apart(_renew_now)


# ── the account's own list of models ──────────────────────────────────────────────

def _usd_per_million(value: Any) -> float | None:
    try:
        amount = float(value) * 1_000_000 if not isinstance(value, bool) else math.nan
    except (TypeError, ValueError):
        return None
    return round(amount, 6) if math.isfinite(amount) and 0 <= amount < 1e6 else None


def _listed(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not MODEL.match(row["id"]):
        return None
    shape = row.get("architecture")
    outputs = shape.get("output_modalities") if isinstance(shape, dict) else None
    if isinstance(outputs, list) and "text" not in outputs:
        return None                               # it draws or speaks; it cannot answer a chat
    pricing = row.get("pricing") if isinstance(row.get("pricing"), dict) else {}
    paid_in, paid_out = _usd_per_million(pricing.get("prompt")), _usd_per_million(pricing.get("completion"))
    if paid_in is None or paid_out is None or not (paid_in or paid_out or row["id"].endswith(":free")):
        paid_in = paid_out = None                 # a zero without ":free" is a plan or a gap in the list
    cached = _usd_per_million(pricing.get("input_cache_read")) if paid_in is not None else None
    size = row.get("context_length")
    name = row.get("name")
    return {"id": row["id"], "name": name[:120] if isinstance(name, str) and name.isprintable() else row["id"],
            "context": size if type(size) is int and 1000 <= size <= 100_000_000 else None,
            "input": paid_in, "output": paid_out, "cached": cached or (0.0 if paid_in == 0 else None)}


async def _get(url: str, access: str, *, limit: int, auth: bool = True) -> Any:
    """One GET to an address of the portal, outside any turn."""
    from .egress import llm_async_client

    headers = {"Accept": "application/json", **({"Authorization": f"Bearer {access}"} if auth else {})}
    client = llm_async_client("nous-metadata", timeout=httpx.Timeout(_LIST_SECONDS), trust_env=False,
                              follow_redirects=False, headers=headers, transport=_transport_factory())
    async with asyncio.timeout(_LIST_SECONDS), client, client.stream("GET", url) as response:
        if response.status_code != 200:
            raise httpx.HTTPStatusError("portal refused", request=response.request, response=response)
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > limit:
                raise ValueError("too large")
    import json

    return json.loads(body)


async def models() -> list[dict[str, Any]]:
    """The account's chat models with their prices, in the portal's order."""
    auth = service()
    await asyncio.to_thread(lambda: _permission(auth, _read(auth)))
    await renew()                                 # does nothing while the sign-in is good
    found = await asyncio.to_thread(auth.peek_credentials, ACCOUNT)
    try:
        listing = await _get(found.base_url + "/models", found.api_key, limit=_MAX_LIST)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 401:
            await asyncio.to_thread(refused, found.api_key)
            raise PortalError("refused", "Nous Portal did not accept the sign-in; try again, and sign in again if it "
                                         "stays so") from None
        raise PortalError("unreachable", f"Nous Portal did not give its list of models (HTTP {exc.response.status_code})",
                          503) from None
    except (httpx.HTTPError, OSError, TimeoutError, ValueError):
        raise PortalError("unreachable", "Nous Portal could not be read; try again in a moment", 503) from None
    rows = listing.get("data") if isinstance(listing, dict) else None
    out = {row["id"]: row for item in (rows if isinstance(rows, list) else []) if (row := _listed(item))}
    if not out:
        raise PortalError("empty_list", "Nous Portal listed no chat model for this account", 502)
    await asyncio.to_thread(accepted, found.api_key)
    return list(out.values())


#: The price each model had when this process last asked for it, which is before every request. An
#: answer that ends after a withdrawal, or after another model was chosen, is counted at it.
_asked_at: dict[str, dict[str, Any]] = {}


def price_record(model: str) -> dict[str, Any] | None:
    """``cost_estimator.price_record`` for the chosen model: the portal's own list price."""
    row = chosen()
    if row is None or row["id"] != model:
        return _asked_at.get(model)
    if row["input"] is None:
        _asked_at.pop(model, None)
        return None
    # A portal that names no price for repeated text bills it in full, as far as anybody can say.
    cached = row["input"] if row["cached"] is None else row["cached"]
    found = _asked_at[model] = {
        "input": row["input"], "output": row["output"], "cached": cached, "checked": row["checked"],
        "long_prices": (), "long_checked": row["checked"], "known_up_to": None}
    return found


# ── the steps ─────────────────────────────────────────────────────────────────────

def _crosses_kernel(title: str = "Allow Nous Portal for chat", key: str = PROVIDER) -> None:
    """The account can be billed and gets the owner's text, so allowing it crosses the action kernel
    as a ``permission.grant``. The decision is the owner's, who is asking."""
    from agents.core.acquisition.promotion import cross_skill_gate
    from agents.core.kernel import Action, kernel_enabled

    def gate(payload):
        if not kernel_enabled():
            return "queue"
        from agents.core.app_state import get_orch
        from agents.core.kernel import binding as kernel_binding

        decide = kernel_binding.make_action_kernel(get_orch())
        return "queue" if decide is None else decide(Action(
            kind="permission.grant", agent="jarvis", title=title, payload=payload)).verdict.value

    if cross_skill_gate(gate, {"kind": "permission.grant", "surface": "provider-sign-in", "key": key,
                               "scope": "always", "requested_by": "owner", "risk_tier": 3, "reversible": True,
                               "approval_mode": "owner"}):
        raise PortalError("kernel_denied", "the action kernel refused it", 403)


def check_writable() -> None:
    from agents.core import managed_scope

    try:
        managed_scope.check_writable()
    except Exception:  # noqa: BLE001
        raise PortalError("managed", "an administrator manages this hub's configuration", 403) from None


def allow(accepted_revision: str) -> dict[str, Any]:
    """The owner read the terms with this revision and agrees."""
    check_writable()
    auth = service()
    if held := hub_hold():
        raise PortalError("held", held)
    lines = terms(auth)
    if not secrets.compare_digest(accepted_revision, revision(lines)):
        raise PortalError("terms_changed", "the text changed; read it again before you agree")
    _crosses_kernel()
    # The record of it comes first: a permission nobody can look up later is not given.
    audit(f"Nous Portal allowed for chat (terms {accepted_revision[:12]})", "nous_portal_allowed", required=True)

    def change(_state, portal):
        portal["consent"] = {"revision": accepted_revision, "at": _now()}
        portal["generation"] = secrets.token_urlsafe(24)

    _change(auth, change)
    return status()


def start_login() -> dict[str, Any]:
    auth = service()
    _permission(auth, _read(auth), signed_in=False)
    try:
        return auth.start_login(ACCOUNT)
    except NousAuthError as exc:
        raise _login_error(exc) from None


def poll_login(login_id: str) -> dict[str, Any]:
    auth = service()
    _permission(auth, _read(auth), signed_in=False)
    try:
        return auth.poll_login(ACCOUNT, login_id)
    except NousAuthError as exc:
        raise _login_error(exc) from None


def _login_error(exc: NousAuthError) -> PortalError:
    text = {
        "client_id_required": "enter the app's client id on the Nous line of Console > Start > Integrations first "
                              "(JARVIS_NOUS_CLIENT_ID)",
        "authorization_denied": "the sign-in was not approved at the portal",
        "login_not_found": "this sign-in is no longer open; start it again",
        "unusable_token": "the portal's sign-in may not ask models (it lacks the inference permission)",  # nosec B105 - a sentence
        "invalid_configuration": "the portal's address or client id changed; start the sign-in again",
    }.get(exc.reason, "Nous Portal could not be reached; try again in a moment")
    return PortalError(exc.reason, text, 503 if exc.reason == "temporarily_unavailable" else 409)


async def find(model: str) -> dict[str, Any]:
    """*model* as the account's own list has it now."""
    row = next((row for row in await models() if row["id"] == model), None)
    if row is None:
        raise PortalError("unknown_model", f"this account's list has no chat model named {model[:120]}", 404)
    return row


def choose(row: dict[str, Any]) -> dict[str, Any]:
    """Use *row* (from :func:`find`) from now on. A turn that runs with another model is stopped
    at its next request."""
    auth = service()

    def change(state, portal):
        _permission(auth, {**state, "portal": portal})
        if (portal.get("model") or {}).get("id") != row["id"]:
            portal.pop("tried", None)
            portal["generation"] = secrets.token_urlsafe(24)
        portal["subject"] = _subject(state.get("access_token"))
        portal["model"] = {**row, "checked": time.strftime("%Y-%m-%d", time.gmtime(_now()))}

    _change(auth, change)
    return status()


def note_try(model: str, generation: str, result: dict[str, Any]) -> None:
    def change(_state, portal):
        if portal.get("generation") == generation and (portal.get("model") or {}).get("id") == model:
            portal["tried"] = {**result, "model": model, "at": _now()}

    _change(service(), change)


def status() -> dict[str, Any]:
    """Where the flow stands. Read from this computer; nothing is contacted."""
    auth = service()
    lines = terms(auth)
    state = _read(auth)
    portal = _portal(state)
    allowed, sign_in = _consented(auth, portal), _sign_in(auth, state)
    model = portal.get("model") if allowed else None
    tried = portal.get("tried") if isinstance(portal.get("tried"), dict) else None
    step = ("allow" if not allowed else "sign_in" if sign_in != "ok" else "model" if not model
            else "try" if not tried else "use")
    pending = state.get("pending")
    renewal = portal.get("renewal") if isinstance(portal.get("renewal"), dict) else {}
    return {
        "step": step, "terms": lines, "revision": revision(lines), "allowed": allowed,
        "allowed_at": (portal.get("consent") or {}).get("at") if allowed else None,
        "terms_changed": bool(portal.get("consent")) and not allowed,
        "client_id": bool(auth.env.get("JARVIS_NOUS_CLIENT_ID")),
        "sign_in": sign_in,
        "sign_in_open": isinstance(pending, dict) and pending.get("expires_at", 0) > auth._now(),
        "model": dict(model) if model else None, "tried": tried,
        "held": hub_hold(),
        "renewal": {"failures": int(renewal.get("failures") or 0), "stopped": renewal.get("stopped") is True,
                    "next": renewal.get("next")} if renewal else None,
        "tools": TOOLS,
    }


# ── the background renewal ────────────────────────────────────────────────────────

async def keep_alive(in_use: Callable[[], bool]) -> str:
    """Renew a sign-in that is about to run out while the consent stands and the account is chosen
    somewhere. Returns what it did, for the log and the tests. A portal that does not answer is
    asked again later and later, and after ``KEEP_TRIES`` times not any more until the account's next use; one
    that refuses is never asked again: only a new sign-in helps."""
    def due() -> str:
        auth = service()
        state = _read(auth)
        portal = _portal(state)
        if not portal.get("consent"):
            return "not allowed"
        if _sign_in(auth, state) != "ok":
            return "signed out"                   # only the owner can change that
        _permission(auth, state)
        renewal = portal.get("renewal") or {}
        if renewal.get("stopped") or renewal.get("next", 0) > _now():
            return "waiting"
        if usable_inference_token(state, now=auth._now(), min_ttl=KEEP_MARGIN) is not None:
            return "not due"
        if not state.get("refresh_token"):
            return "cannot be renewed"
        return "" if in_use() else "not in use"

    try:
        if skipped := await asyncio.to_thread(due):
            return skipped
        auth = service()
        stale = await asyncio.to_thread(lambda: usable_inference_token(_read(auth), now=auth._now()))
        await apart(_renew_now, stale)
    except SignInEnded:
        await asyncio.to_thread(audit, "Nous Portal sign-in ended: the portal refused to renew it", "nous_portal_ended")
        return "ended"
    except PortalError as exc:
        if exc.reason not in ("unreachable", "busy"):
            return exc.reason

        def missed(_state, portal):
            if portal:
                count = int((portal.get("renewal") or {}).get("failures") or 0) + 1
                portal["renewal"] = {"failures": count, "stopped": count >= KEEP_TRIES,
                                     "next": _now() + min(KEEP_RETRY * 2 ** (count - 1), KEEP_RETRY_MOST)}

        await asyncio.to_thread(_change, service(), missed)
        return "failed"
    return "renewed"


# ── withdrawal ────────────────────────────────────────────────────────────────────

def was_allowed() -> bool:
    """Whether the owner ever agreed with the sign-in that is stored, also when the text changed since. A
    record that cannot be read may hold an agreement, so it counts as one: ending it is safe."""
    try:
        return bool(_portal(_read(service())).get("consent"))
    except PortalError:
        return True


def forget() -> dict[str, Any]:
    """End the permission and delete the sign-in here. Returns what the portal is still to be told."""
    auth, give_up = service(), time.monotonic() + RENEW_WAIT
    while True:
        try:
            with auth.store.transaction(ACCOUNT) as state:
                told = {"refresh": state.get("refresh_token") or "", "access": state.get("access_token") or "",
                        "client_id": state.get("client_id") or "", "portal": state.get("portal_base_url") or ""}
                state.clear()
            return told
        except sqlite3.OperationalError:          # a renewal is under way; what it brings is deleted too
            if time.monotonic() < give_up:
                time.sleep(0.1)
                continue
            raise PortalError("busy", "the Nous sign-in is being renewed; try again in a moment", 503) from None
        except Exception:  # noqa: BLE001 - a record that cannot be read allows nothing, and goes too
            try:
                auth.store.discard(ACCOUNT)
            except Exception:  # noqa: BLE001
                raise PortalError("unreadable", "the saved Nous sign-in could not be deleted", 503) from None
            return {"refresh": "", "access": "", "client_id": "", "portal": ""}


async def end_at_portal(told: dict[str, Any]) -> tuple[bool, str]:
    """``(ended, what the owner is told)``: ask the portal to end the sign-in, at the address its own
    published metadata names (RFC 8414, RFC 7009)."""
    if not (told["refresh"] or told["access"]):
        return False, "there was no sign-in to end at the portal"
    page = told["portal"] or "the portal"
    if held := hub_hold():
        return False, f"the portal was not contacted ({held}). End the sign-in on your account page at {page}."
    try:
        now = service()._portal()
    except NousAuthError:                         # the address in the environment is not one any more
        now = None
    if now is None or _url(told["portal"], portal=True, operator=True) != now:
        return False, f"the portal's address has changed, so it was not contacted. End the sign-in at {page}."
    try:
        published = await _get(told["portal"] + "/.well-known/oauth-authorization-server", "", limit=65_536, auth=False)
        target = published.get("revocation_endpoint") if isinstance(published, dict) else None
        if target is None:
            return False, ("the portal has no way for an app to end a sign-in. This hub has deleted its copy; to end it "
                           f"at the portal too, use your account page at {page}.")
        here, there = httpx.URL(told["portal"]), httpx.URL(str(target))
        if (here.scheme, here.host, here.port) != (there.scheme, there.host, there.port) or there.userinfo:
            return False, f"the portal named another site for ending a sign-in, so nothing was sent there. Use {page}."
        for kind in ("refresh", "access"):
            if told[kind]:
                await _revoke(str(target), told[kind], f"{kind}_token", told["client_id"])
        return True, "the portal ended the sign-in"
    except (httpx.HTTPError, OSError, TimeoutError, ValueError, httpx.InvalidURL):
        return False, f"the portal did not confirm that the sign-in ended. End it on your account page at {page}."


async def _revoke(url: str, value: str, hint: str, client_id: str) -> None:
    from .egress import llm_async_client

    client = llm_async_client("nous-auth", timeout=httpx.Timeout(_LIST_SECONDS), trust_env=False,
                              follow_redirects=False, transport=_transport_factory())
    async with asyncio.timeout(_LIST_SECONDS), client:
        answer = await client.post(url, data={"token": value, "token_type_hint": hint, "client_id": client_id})
        if answer.status_code != 200:
            raise httpx.HTTPStatusError("refused", request=answer.request, response=answer)


def audit(text: str, action: str, *, required: bool = False) -> None:
    """One row of the hash-chained audit log; nothing in it names the account."""
    from agents.core.app_state import get_orch
    from agents.core.security.types import SecurityEvent, SecurityEventType

    try:
        get_orch().audit.log(SecurityEvent(event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                                           content_preview=text, action_taken=action))
    except Exception:  # noqa: BLE001 - what it says has already happened, unless it is required
        if required:
            raise PortalError("audit_unavailable", "the audit log could not be written, so nothing was changed", 503) from None
        logger.warning("a change of the Nous Portal account was not audited (%s)", action)


__all__ = ["ACCOUNT", "PROVIDER", "TAGS", "PortalError", "SignInEnded", "allow", "binding", "choose", "chosen",
           "end_at_portal", "find", "forget", "keep_alive", "models", "poll_login", "present", "price_record", "problem",
           "renew", "start_login", "status", "terms", "was_allowed"]
