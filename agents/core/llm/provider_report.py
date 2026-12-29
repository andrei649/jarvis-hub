"""H008 — every configured provider credential, checked or named with why it was not.

``nerva doctor --providers`` and the Cloud Provider Check panel ask for this through
``POST /api/admin/llm/providers/probe`` with ``report: true``. ``provider_probe`` (H380)
judges one key; this module decides, for every row Nerva has (the shared provider table,
the owner's own endpoints, signed packages, the Integrations catalog and the keys no
catalog lists), whether a check exists that is free and safe, runs it, and says what the
owner can do about the answer.

What may be sent is one free request per key: a model list, or the provider's entry in
``key_checks`` (a read of the account, or a request that is empty on purpose). Never a
prompt, a search, speech, an image or a video. An address the owner set gets a second read
with no key, since an open one proves nothing. A key goes only to the provider it is known
to be for: a name several hosts read is asked about at the provider the owner chose or
typed it for (the rule of ``integrations_setup._may_probe``), a role's key at that role's
own address (``role_keys``). A variable that two providers read is asked about in one row, and
the other (``same_key``) says which, so it is counted once. One key saved under two names has a
row for each, because each needs the new key; roles that share an address and a key ask once.

Row: ``table`` · ``provider`` · ``display_name`` · ``key_name`` (the variable, never its
value) · ``key_index`` / ``key_count`` (a rotation pool has several) · ``verdict``
(``provider_probe.VERDICTS``, ``not_checkable`` or ``same_key``) · ``state`` (:data:`STATES`) ·
``message`` · ``action`` · ``status_code`` · ``models`` · ``working`` · ``cached`` ·
``throttled``. Nothing here runs on its own: only the owner's request does.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import httpx

from agents.core import credential_states, integration_keys, integrations_catalog

from . import key_pools, provider_probe
from .hermes_profiles import is_adopted_profile
from .key_checks import SERVICE_CHECKS, KeyCheck, sendable, verdict_of
from .providers import ProviderProfile, get_profile, list_profiles

logger = logging.getLogger("jarvis.llm.provider_report")

#: ``failed`` is the only state the doctor turns red on.
STATES = ("working", "failed", "unverified", "not_checkable", "same_key", "not_configured", "no_key_needed")
_STATE = {"ok": "working", "no_listing": "unverified", "not_proven": "unverified",
          "listing_denied": "unverified", "same_key": "same_key", "rate_limited": "unverified", "not_checkable": "not_checkable",
          "not_configured": "not_configured", "not_cloud": "no_key_needed"}
#: One row may take this long; the probe's own request timeout is 10 s.
ROW_WAIT_SECONDS = 15.0

#: The egress identity of a service's check (its manifest lists every host it may reach).
CHECK_PLUGIN = "provider-key-check"
#: Service keys that are asked about by one request each: (table, id, name, key). The Codex
#: image sign-in is read by its own row (``_codex_row``).
UNLISTED_KEYS: tuple[tuple[str, str, str, str], ...] = tuple(
    (row.kind, row.name, row.display, row.key) for row in integrations_catalog.KEY_ONLY_ROWS if row.name != "codex")
#: Where a service's owner makes a new key.
_KEY_PAGES = integrations_catalog.KEY_PAGES
_MALFORMED = ("the saved key contains a character that no key has (a pasted ellipsis, a curly quote or a line break), "
              "so it was not sent")
#: What names a key that no variable names: the owner added it to the provider's key pool.
ADDED = "added in Nerva"
_FIRST_USE = "its first real use is the test"
#: ``listing_denied``: (what happened, what to do), at any address.
_MAY_NOT_LIST = ("the provider knows the key, but the key may not list models{code}, so it was not proven",
                 "the first message sent through it is the test; to have it checked here, allow the key to read "
                 "models (OpenAI calls it Models: Read)")

#: Every ``chatgpt_connection.ConnectionError`` that says something about the sign-in.
_PLAN_VERDICTS = {
    "provider_denied": "auth_failed", "reauthorization_required": "auth_failed",
    "plan_permission_required": "forbidden", "account_changed": "auth_failed",
    "invalid_identity": "auth_failed", "invalid_token_response": "error",  # nosec B105 - a verdict, not a password
    "invalid_provider_response": "error", "provider_unavailable": "unreachable",
    "egress_refused": "refused", "credential_store_unavailable": "error",
}


def _row(table: str, provider: str, name: str, verdict: str, message: str, *, action: str = "",
         key_name: str = "", index: int = 1, count: int = 1, state: str | None = None, **facts) -> dict:
    return {"table": table, "provider": provider, "display_name": name, "key_name": key_name,
            "key_index": index, "key_count": count, "verdict": verdict,
            "state": state or _STATE.get(verdict, "failed"), "message": message, "action": action,
            "status_code": None, "models": None, "cached": False, "throttled": False,
            "working": verdict in provider_probe.WORKING, **facts}


# ── what the owner can do ────────────────────────────────────────────────────────

def _change_key(key_name: str, where: str = "") -> str:
    """How to replace the key in effect under *key_name*, by where it is set (``""``: the owner
    added it to the provider's key pool)."""
    if not key_name:
        page = f" (get one at {where})" if where else ""
        return ("add a new key and remove this one in the HUD, Console > Admin > Auth Profiles, or with "
                f"`nerva auth add` and `nerva auth remove`{page}")
    source = integration_keys.status(key_name)["source"]
    page = f" (get one at {where})" if where else ""
    if source == "managed":
        return f"ask your administrator to replace {key_name}{page}"
    if source == "hub":
        return f"save a new key for it in the HUD, Console > Start > Integrations{page}"
    _file, command = integrations_catalog.env_file_hint()
    return (f"put a new key in {key_name} in the .env file (`{command}` names it) or the hub's environment, "
            f"then restart the hub{page}")


#: A fault of the hub's own: the provider said nothing, so the row must not say that it did.
_NOT_RUN = ("the hub could not run this check; the provider was not heard from",
            "ask again; if it stays, the hub's log names the fault")


def _explain(profile: ProviderProfile, verdict: str, status: int | None, key_name: str) -> tuple[str, str]:
    """``(what happened, what to do)`` for one verdict about one key."""
    code = f" (HTTP {status})" if status else ""
    address = (f"check the address in {profile.base_url_env}" if profile.base_url_env
               else "check that the hub is up to date: its address for this provider may have moved")
    if verdict == "ok":
        return "the provider accepted the key", ""
    if verdict == "auth_failed":
        return f"the provider rejected the key{code}", _change_key(key_name, profile.signup_url)
    if verdict == "forbidden":
        return (f"the provider refused this key access{code}",
                "check the account's plan or permission for API access, or "
                + _change_key(key_name, profile.signup_url)
                + "; if you limited the key on purpose, the first message sent through it is the test")
    if verdict == "listing_denied":
        return _MAY_NOT_LIST[0].format(code=code), _MAY_NOT_LIST[1]
    if verdict == "rate_limited":
        return ("the provider is limiting requests, so the key was not judged",
                "wait a minute and ask again")
    if verdict == "no_listing":
        return f"nothing answers at the provider's model list{code}, so the key was not judged", address
    if verdict == "malformed_key":
        return _MALFORMED, _change_key(key_name, profile.signup_url)
    if verdict == "not_proven":
        if profile.id in provider_probe.MODEL_CHECKS:
            return f"the provider neither accepted nor refused the key{code}", "the first message sent through it is the test"
        return ("the address did not turn down the same read without a key, so the key was not judged",
                "the first message sent through it is the test")
    if verdict == "unreachable":
        return ("the provider did not answer (network, DNS or TLS)",
                "check this machine's network, proxy and certificates"
                + (f", and {address}" if profile.base_url_env else ""))
    if verdict == "refused":
        if key_name and is_adopted_profile(profile):
            return ("the hub did not send the key: it is for another endpoint of this vendor, or the provider's "
                    "address is not a public one", _change_key(key_name, profile.signup_url))
        return "the hub did not send the key: that address speaks another provider's protocol", address
    if status == 402:
        return "the provider says the account is out of credit (HTTP 402)", "add credit to the account, or use another key"
    if not status:
        return _NOT_RUN
    return f"the provider answered with an error{code}", "try again later; if it stays, check the provider's status page"


# ── the shared provider table ────────────────────────────────────────────────────

def _entry_for(profile: ProviderProfile):
    return integrations_catalog.find(integrations_catalog.entry_id(integrations_catalog.KIND_MODEL, profile.id))


def _withheld(profile: ProviderProfile, key_name: str, selected: str) -> tuple[str, str] | None:
    """``(why, what to do)`` when the key must not, or need not, be sent to this provider."""
    if not provider_probe._key_for_elsewhere(profile, None, selected):
        return None
    if not is_adopted_profile(profile):
        return (f"{key_name} belongs to the address set in OPENAI_BASE_URL, so it was not sent to "
                f"{profile.get_hostname()}", "")
    entry = _entry_for(profile)
    state = integrations_catalog._key_state(entry) if entry else {"own": False, "shared_with": []}
    if state["own"]:
        return None
    others = ", ".join(eid.partition(".")[2] for eid in state["shared_with"]) or "another use"
    return (f"{key_name} is also read by {others} and was not given for this provider, so it was not sent to "
            f"{profile.get_hostname()}",
            "choose this provider, or save a key for it, in the HUD: Console > Start > Integrations")


def _asked_elsewhere(profiles: list[ProviderProfile], selected: str) -> dict[str, tuple[str, str]]:
    """``{id: (key name, the row that asks)}`` for a provider that would send the same keys to the
    same address as another: the one the owner chose asks, else the first."""
    groups: dict[tuple, list[ProviderProfile]] = {}
    names = {}
    for profile in profiles:
        name, keys = provider_probe.configured_keys(profile)
        if keys and provider_probe.is_cloud(profile) and not provider_probe._key_for_elsewhere(profile, None, selected):
            names[profile.id] = name or ADDED
            groups.setdefault((provider_probe.request_for(profile, keys[0])[0], *keys), []).append(profile)
    out = {}
    for same in groups.values():
        asks = next((p for p in same if p.id == selected), same[0])
        out.update({p.id: (names[p.id], asks.display_name) for p in same if p is not asks})
    return out


async def _model_rows(profile: ProviderProfile, selected: str, force: bool,
                      elsewhere: tuple[str, str] | None = None) -> list[dict]:
    if elsewhere:
        return [_row("model", profile.id, profile.display_name, "same_key",
                     f"The same key ({elsewhere[0]}) goes to the same address as {elsewhere[1]}, whose row says "
                     "whether it works", key_name="" if elsewhere[0] == ADDED else elsewhere[0])]
    if profile.id == "chatgpt-plan":
        return [await _plan_row(profile)]
    if profile.id == "nous":
        return [await _nous_row(profile)]
    if profile.id == "nous-portal":
        return [await asyncio.to_thread(_portal_row, profile)]
    if not provider_probe.is_cloud(profile):
        return [_row("model", profile.id, profile.display_name, "not_cloud",
                     "runs on this machine and needs no key; the runtimes row says whether it answers")]
    key_name, keys = provider_probe.configured_keys(profile)
    if not keys:
        names = " or ".join(profile.env_vars)
        if profile.id != selected:
            return [_row("model", profile.id, profile.display_name, "not_configured", f"no key is set ({names})")]
        _file, command = integrations_catalog.env_file_hint()
        return [_row("model", profile.id, profile.display_name, "not_configured",
                     "it is the provider you chose, and no key is set", state="failed",
                     action=f"save a key in the HUD, Console > Start > Integrations, or set {names} in the .env file "
                            f"(`{command}` names it) and restart the hub")]
    added = key_pools.added_keys(profile.id) if profile.id in provider_probe.POOLED else frozenset()
    reason = _withheld(profile, key_name, selected) if set(keys) - added else None
    skipped = []
    if reason:
        # Only the keys whose variable something else reads: one the owner added is this provider's.
        skipped = [_row("model", profile.id, profile.display_name, "not_checkable", reason[0], action=reason[1],
                        key_name=key_name)]
        keys = [key for key in keys if key in added]

    async def one(index: int, key: str) -> dict:
        named = "" if key in added else key_name
        async def ask() -> dict:
            return await provider_probe.probe(profile.id, key=key, force=force)

        result = await _bounded(ask(), profile.id)
        verdict, status = str(result.get("verdict") or "error"), result.get("status_code")
        message, action = _explain(profile, verdict, status, named)
        return _row("model", profile.id, profile.display_name, verdict, message, action=action, key_name=named,
                    index=index, count=len(keys), status_code=status, models=result.get("models"),
                    cached=bool(result.get("cached")), throttled=bool(result.get("throttled")))

    return [*skipped, *await asyncio.gather(*(one(i, key) for i, key in enumerate(keys, 1)))]


async def _bounded(work, name: str) -> dict:
    """*work*'s verdict; ``unreachable`` past :data:`ROW_WAIT_SECONDS`, ``error`` on a bug.
    Shielded: a sign-in being renewed must not be cut off half way."""
    task = asyncio.ensure_future(work)
    _RUNNING.add(task)
    task.add_done_callback(_finished)
    try:
        return await asyncio.wait_for(asyncio.shield(task), ROW_WAIT_SECONDS)
    except TimeoutError:
        return {"verdict": "unreachable"}
    except Exception as exc:  # noqa: BLE001 — one broken row never hides the others
        logger.warning("provider check for %s failed (type=%s)", name, type(exc).__name__)
        return {"verdict": "error"}


_RUNNING: set[asyncio.Future] = set()


def _finished(task: asyncio.Future) -> None:
    _RUNNING.discard(task)
    if not task.cancelled():
        task.exception()            # read, so a late failure is not reported as never retrieved


async def _plan_row(profile: ProviderProfile) -> dict:
    """The ChatGPT plan: the model list its own panel reads, with the stored sign-in."""
    from agents.core import chatgpt_connection

    def row(verdict, message, action="", **facts):
        return _row("model", profile.id, profile.display_name, verdict, message, action=action, **facts)

    async def ask() -> dict:
        try:
            state = await asyncio.to_thread(chatgpt_connection.status)
            if not state["connected"]:
                return {"verdict": "auth_failed" if state.get("ended") else "not_configured"}
            return {"verdict": "ok", "models": len((await chatgpt_connection.models())["models"])}
        except chatgpt_connection.ConnectionError as exc:
            return {"verdict": _PLAN_VERDICTS.get(exc.reason, "not_checkable"), "reason": exc.reason}

    result = await _bounded(ask(), profile.id)
    verdict = result["verdict"]
    again = "sign in again in the HUD: Console > Start > Integrations > ChatGPT plan"
    if verdict == "ok":
        return row(verdict, "the plan accepted the sign-in", models=result["models"])
    if verdict == "not_configured":
        return row(verdict, "not signed in")
    if verdict in ("auth_failed", "forbidden"):
        return row(verdict, "the plan refused the stored sign-in", again)
    if verdict == "unreachable":
        return row(verdict, "the plan's service did not answer", "check this machine's network, then ask again")
    if verdict == "refused":
        return row(verdict, "the hub's egress rules refused the request; nothing was sent",
                   "see GET /api/security/posture for the egress policy")
    if verdict == "not_checkable":
        return row(verdict, f"signed in, but the hub may not ask right now ({result['reason']})",
                   "once that clears, ask again")
    return row("error", "the plan's sign-in could not be checked", again)


async def _nous_row(profile: ProviderProfile) -> dict:
    """The Nous sign-in: the portal's account record, read with the stored sign-in as it is
    (never renewed here)."""
    from . import nous_models
    from .nous_auth import NousAuthError, NousAuthService

    again = "sign in to Nous again in the HUD"

    def row(verdict, message, action="", **facts):
        return _row("model", profile.id, profile.display_name, verdict, message, action=action, **facts)

    def stored():
        service = NousAuthService()
        state = service.status()
        if not state["usable"]:
            return state, None, False
        credentials = service.peek_credentials()
        return state, credentials, credentials.api_key == service.store.read("default").get("access_token")

    try:
        state, credentials, own_token = await asyncio.to_thread(stored)
    except (NousAuthError, OSError, ValueError, KeyError) as exc:   # unreadable is a finding, not a crash
        logger.warning("Nous sign-in state unreadable (type=%s)", type(exc).__name__)
        return row("error", "the stored Nous sign-in could not be read", again)
    if not state["authenticated"]:
        return row("not_configured", "not signed in")
    if credentials is None and not state["has_refresh_token"]:
        return row("auth_failed", "the stored Nous sign-in has expired and cannot be renewed", again)
    if credentials is None:
        return row("not_checkable", "signed in, but the sign-in must be renewed first, which its next use does",
                   "ask again after that")

    async def ask() -> dict:
        try:
            await nous_models.read_account(credentials)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            # An inference key, unlike the sign-in, may not read the account.
            refused = "auth_failed" if own_token else "not_proven"
            return {"verdict": {401: refused, 403: "not_proven", 429: "rate_limited"}.get(status, "error"),
                    "status_code": status}
        except (httpx.TransportError, TimeoutError):
            return {"verdict": "unreachable"}
        return {"verdict": "ok"}

    result = await _bounded(ask(), profile.id)
    verdict, status = result["verdict"], result.get("status_code")
    message, action = {
        "ok": ("the Nous portal accepted the sign-in", ""),
        "auth_failed": (f"the Nous portal rejected the stored sign-in (HTTP {status})", again),
        "not_proven": (f"the Nous portal neither accepted nor refused the sign-in (HTTP {status})", _FIRST_USE),
    }.get(verdict) or _explain(profile, verdict, status, "")
    return row(verdict, message, action, status_code=status)


def _portal_row(profile: ProviderProfile) -> dict:
    """H385: the same account as a chat model: allowed, signed in, set to a model, and whether the
    background renewal works. Read from this computer; the row above asks the portal."""
    from .nous_portal import WHERE, PortalError, status

    def row(verdict, message, action="", **facts):
        return _row("model", profile.id, profile.display_name, verdict, message, action=action, **facts)

    try:
        found = status()
    except PortalError as exc:
        return row("error", str(exc), f"open {WHERE}")
    if found["terms_changed"]:
        return row("not_checkable", "what the account gets has changed since you allowed it, so it is not used",
                   f"read it and allow it again ({WHERE})", state="failed")
    if not found["allowed"]:
        return row("not_configured", "not allowed for chat")
    if found["sign_in"] == "ended":
        return row("auth_failed", "the sign-in has ended: Nous Portal refused it or it could not be renewed in time",
                   f"sign in again, or withdraw ({WHERE})")
    if found["sign_in"] == "none" or not found["model"]:
        return row("not_configured", f"allowed for chat, and not finished: {WHERE}")
    renewal = found["renewal"]
    if renewal and renewal["failures"]:
        until = ("Nerva stopped trying in the background; the next message that uses it tries again" if renewal["stopped"]
                 else "Nerva tries again by itself")
        return row("unreachable", f"Nous Portal could not be reached to renew the sign-in ({renewal['failures']} "
                                  f"time(s)). {until}", "check this machine's network and proxy")
    if found["held"]:
        return row("not_checkable", f"set up for {found['model']['id']}, and not used now: {found['held']}")
    return row("ok", f"allowed for chat, with {found['model']['id']}")


# ── the owner's endpoints and signed packages ────────────────────────────────────

def _has_endpoints() -> bool:
    from .custom_endpoints import list_endpoints

    try:
        return bool(list_endpoints())
    except Exception:  # noqa: BLE001 — the caller says it could not be read
        return True                 # unreadable is not the same as none


async def _endpoint_rows(custom: Callable[[], tuple[Any, Any]] | None) -> list[dict]:
    """The owner's named endpoints: the active one through its own validation (the one
    request the owner's choice authorizes), the others named."""
    if custom is None:
        return []
    try:
        service, actor = await asyncio.to_thread(custom)
        listing = await asyncio.to_thread(lambda: service.list(actor=actor))
    except Exception as exc:  # noqa: BLE001 — kernel off, no owner, unreadable store
        logger.warning("custom endpoints could not be listed (type=%s)", type(exc).__name__)
        if not await asyncio.to_thread(_has_endpoints):
            return []
        return [_row("endpoint", "custom", "Custom endpoints", "not_checkable",
                     "the hub could not list the endpoints you added (the Action Kernel must be on)",
                     "see Admin > custom endpoints in the HUD")]

    async def one(item: dict) -> dict:
        def row(verdict, message, action="", **facts):
            return _row("endpoint", item["identity"], item["name"], verdict, message, action=action, **facts)

        if item["auth_type"] == "none":
            return row("not_cloud", "this endpoint takes no key")
        if not item["credential_configured"]:
            return (row("not_configured", "it is the endpoint in use, and no key is saved", state="failed",
                        action="save its key in the HUD: Admin > custom endpoints")
                    if item["active"] else row("not_configured", "no key is saved"))
        if not item["active"]:
            return row("not_checkable", "it is not the endpoint in use, and Nerva sends an endpoint's key only while "
                                        "it is", "activate it, then ask again")

        async def ask() -> dict:
            try:
                answer = await service.validate(item["key"], actor=actor)
            except httpx.TransportError:
                return {"verdict": "unreachable"}
            if answer["ok"]:
                # An endpoint may well list its models to anyone: 200 is not proof.
                return {"verdict": "not_proven", "models": answer["models"]}
            status = answer.get("status_code")
            if answer.get("listing_denied"):
                return {"verdict": "listing_denied", "status_code": status}
            return {"verdict": {401: "auth_failed", 403: "forbidden", 404: "no_listing", 405: "no_listing",
                                429: "rate_limited"}.get(status, "error"), "status_code": status}

        result = await _bounded(ask(), item["identity"])
        verdict, status = result["verdict"], result.get("status_code")
        code = f" (HTTP {status})" if status else ""
        message, action = {
            "not_proven": ("it answered its model list; Nerva cannot tell whether it looked at the key",
                           "the first message sent through it is the test"),
            "auth_failed": (f"the endpoint rejected its key{code}",
                            "save a new key for it in the HUD: Admin > custom endpoints"),
            "forbidden": (f"the endpoint refuses this key access{code}",
                          "check the key's permission, or save a new one in the HUD: Admin > custom endpoints"),
            "listing_denied": (_MAY_NOT_LIST[0].format(code=code), _MAY_NOT_LIST[1]),
            "no_listing": (f"the endpoint has no model list{code}, so the key was not judged",
                           "check its address in Admin > custom endpoints"),
            "rate_limited": ("the endpoint is limiting requests, so the key was not judged",
                             "wait a minute and ask again"),
            "unreachable": ("the endpoint did not answer", "check that it is running and that its address is right"),
        }.get(verdict, (f"the endpoint could not be checked{code}",
                        "check that it is running, then validate it in Admin > custom endpoints"))
        return row(verdict, message, action, status_code=status, models=result.get("models"))

    rows = list(await asyncio.gather(*(one(item) for item in listing["endpoints"])))
    if listing.get("unavailable"):
        rows.append(_row("endpoint", "custom", "Custom endpoints", "error",
                         "part of the saved endpoints or of the active choice could not be verified",
                         action="open Admin > custom endpoints in the HUD and choose the endpoint again"))
    return rows


async def _package_rows(packages: Callable[[], tuple[Any, Any]] | None) -> list[dict]:
    """Signed provider packages: their key is bound to the package, whose sandboxed runtime
    is the only thing that may send it, so each is named."""
    if packages is None:
        return []

    def read() -> list[dict]:
        service, actor = packages()
        seen = {}
        for choice in service.selection_choices(actor=actor)["choices"]:
            seen.setdefault((choice["provider"], choice["package_hash"]), None)
        out = []
        for provider, digest in seen:
            configured = service.credential_status(provider, digest, actor=actor)["configured"]
            out.append(_row("package", provider, provider, "not_checkable" if configured else "not_configured",
                            "a signed package: only its own runtime may send its key, so nothing was sent"
                            if configured else "a signed package with no key saved",
                            action="the first message sent through it is the test" if configured else ""))
        return out

    try:
        return await asyncio.to_thread(read)
    except Exception as exc:  # noqa: BLE001
        logger.warning("signed provider packages could not be listed (type=%s)", type(exc).__name__)
        return [_row("package", "packages", "Signed provider packages", "not_checkable",
                     "the installed packages could not be read", "open Admin > provider packages in the HUD")]


# ── search, image, video and voice services ─────────────────────────────────────

def _service_client():
    """The plugin client of a check: its manifest's hosts only, the SSRF pin, the kernel's
    e-stop, the ledger. A breaker of its own, so a dead service neither hides the next one
    nor stops the searches a turn makes."""
    from agents.core.http_client import PluginHTTPClient, PluginTimeouts
    from agents.core.resilience import CircuitBreaker

    seconds = provider_probe.TIMEOUT_SECONDS
    return PluginHTTPClient(CHECK_PLUGIN, timeouts=PluginTimeouts(connect=seconds, read=seconds, total=seconds),
                            circuit_breaker=CircuitBreaker(key=CHECK_PLUGIN))


async def _ask_service(service: str, key: str, extra: dict | None = None) -> dict:
    from agents.core.http_client import PluginEgressError
    from agents.core.plugins.web_providers import is_dns_failure

    check: KeyCheck = SERVICE_CHECKS[service]
    if not sendable(key):
        return {"verdict": "malformed_key"}
    method, sent = check.request(key, extra)
    client = _service_client()
    try:
        response = await client.request(method, check.url, **sent)
    except PluginEgressError as exc:
        return {"verdict": "unreachable" if is_dns_failure(exc) else "refused"}
    except httpx.TransportError:
        return {"verdict": "unreachable"}
    finally:
        await client.close()
    verdict = verdict_of(check, response)
    await asyncio.to_thread(credential_states.record, service, key, verdict, response.text)      # H290
    return {"verdict": verdict, "status_code": response.status_code}


async def _service_row(table: str, name: str, display: str, key_name: str, *, key: str | None = None,
                       extra: dict | None = None) -> dict:
    """The row of one service key, by its :data:`SERVICE_CHECKS` request."""
    from agents.core.env_config import env_str

    key = env_str(key_name).strip() if key is None else key
    result = await _bounded(_ask_service(name, key, extra), name)
    verdict, status = result["verdict"], result.get("status_code")
    code, change = f" (HTTP {status})" if status else "", _change_key(key_name, _KEY_PAGES.get(name, ""))
    message, action = {
        "ok": ("the service accepted the key", SERVICE_CHECKS[name].then),
        "auth_failed": (f"the service rejected the key{code}", change),
        "malformed_key": (_MALFORMED, change),
        "not_proven": (f"the service neither accepted the key nor said it is wrong{code}; a key limited to some "
                       "products may answer so", _FIRST_USE),
        "no_listing": (f"nothing answers at the address Nerva asks{code}, so the key was not judged",
                       f"{_FIRST_USE}; check that the hub is up to date"),
        "rate_limited": ("the service is limiting requests, so the key was not judged", "wait a minute and ask again"),
        "refused": ("the hub's egress rules refused the request; nothing was sent",
                    "see GET /api/security/posture for the egress policy"),
        "unreachable": ("the service did not answer (network, DNS or TLS)", "check this machine's network"),
    }.get(verdict) or ((f"the service answered with an error{code}", "try again later") if status else _NOT_RUN)
    return _row(table, name, display, verdict, message, action=action, key_name=key_name, status_code=status)


async def _catalog_row(entry, model_keys: set[str]) -> dict:
    key_name = next((n for n in entry.keys if integration_keys.status(n)["set"]), "")

    def row(verdict, message, action=""):
        return _row(entry.kind, entry.name, entry.display_name, verdict, message, action=action, key_name=key_name)

    if not key_name:
        return row("not_configured", f"no key is set ({' or '.join(entry.keys)})")
    if entry.name in SERVICE_CHECKS:
        return await _service_row(entry.kind, entry.name, entry.display_name, key_name)
    if key_name in model_keys:
        return row("same_key", f"The same key ({key_name}) is reported in this vendor's model row")
    return row("not_checkable", "Nerva knows no free request that tells whether this service knows the key, "
                                "so nothing was sent", _FIRST_USE)


async def _unlisted_row(table: str, name: str, display: str, key_name: str) -> dict:
    from agents.core.env_config import env_str

    if not env_str(key_name).strip():
        return _row(table, name, display, "not_configured", f"no key is set ({key_name})")
    return await _service_row(table, name, display, key_name)


async def _codex_row() -> dict:
    """The Codex image sign-in: read as its own backend reads it (switch, address, expiry)."""
    from agents.core.env_config import env_str
    from agents.core.media_backends import codex_image

    name, display, key_name = "codex", "Codex images", "NERVA_CODEX_IMAGE_OAUTH_TOKEN"

    def row(verdict, message, action=""):
        return _row("image", name, display, verdict, message, action=action, key_name=key_name)

    if not env_str(key_name).strip():
        return row("not_configured", f"no key is set ({key_name})")
    if codex_image.configured_source() is None:
        return row("not_checkable", "Codex images are switched off, so the sign-in goes nowhere",
                   "set NERVA_CODEX_IMAGE_OAUTH_ENABLED=true to use it")
    try:
        credential = codex_image.resolve_credential()
    except ValueError:
        return row("auth_failed", "the saved sign-in has expired, is not a sign-in, or is not for "
                                  f"{codex_image.BASE_URL}, so it was not sent",
                   f"{_change_key(key_name)}; NERVA_CODEX_IMAGE_OAUTH_BASE_URL must be {codex_image.BASE_URL}")
    extra = {k: v for k, v in credential.headers.items()
             if k not in ("Authorization", "x-codex-image-turn-id")}
    return await _service_row("image", name, display, key_name, key=credential.access_token, extra=extra)


# ── the model roles' own keys ────────────────────────────────────────────────────

async def _role_rows(force: bool) -> list[dict]:
    """Each role's key, asked about at the role's own address."""
    from .role_keys import role_keys

    keys = await asyncio.to_thread(role_keys)
    asked: dict[tuple, asyncio.Future] = {}

    def ask(item) -> asyncio.Future:
        """The same key at the same address is sent once, however many roles hold it."""
        where = (item.provider, item.request_url, item.key)
        if where not in asked:
            asked[where] = asyncio.ensure_future(_bounded(
                provider_probe.probe_at(item.provider, item.request_url, item.key, force=force), item.role))
        return asked[where]

    async def one(item) -> dict:
        def row(verdict, message, action="", **facts):
            peers = [k.key_name for k in keys if k.role == item.role]
            return _row("role", item.role, item.display_name, verdict, message, action=action, key_name=item.key_name,
                        index=peers.index(item.key_name) + 1, count=len(peers), **facts)

        if not item.key_name:
            return row("not_configured", "no key of its own is set")
        if item.why_not:
            return row("not_checkable", f"{item.why_not}; nothing was sent")
        result = await ask(item)
        verdict, status = str(result.get("verdict") or "error"), result.get("status_code")
        code = f" (HTTP {status})" if status else ""
        address = "check that it runs and that the address set for this role is right"
        message, action = {
            "ok": ("the role's address accepted the key", ""),
            "auth_failed": (f"the role's address rejected the key{code}", _change_key(item.key_name)),
            "forbidden": (f"the role's address refuses this key access{code}",
                          "check the key's permission, or " + _change_key(item.key_name)),
            "listing_denied": (_MAY_NOT_LIST[0].format(code=code), _MAY_NOT_LIST[1]),
            "malformed_key": (_MALFORMED, _change_key(item.key_name)),
            "not_proven": ("the role's address did not turn down the same read without a key, so the key was not judged",
                           _FIRST_USE),
            "no_listing": (f"the role's address has no model list{code}, so the key was not judged", address),
            "rate_limited": ("the role's address is limiting requests, so the key was not judged",
                             "wait a minute and ask again"),
            "refused": ("the hub did not send the key: that address speaks another provider's protocol",
                        "check the provider and the address set for this role"),
            "unreachable": ("the role's address did not answer (network, DNS or TLS)", address),
        }.get(verdict) or ((f"the role's address answered with an error{code}", "try again later")
                           if status else _NOT_RUN)
        return row(verdict, message, action, status_code=status, models=result.get("models"))

    return list(await asyncio.gather(*(one(item) for item in keys)))


# ── the report ───────────────────────────────────────────────────────────────────

async def report(provider: str | None = None, *, force: bool = False,
                 custom: Callable[[], tuple[Any, Any]] | None = None,
                 packages: Callable[[], tuple[Any, Any]] | None = None) -> list[dict]:
    """One row per key of every provider Nerva has (*provider*: that model provider only;
    ``KeyError`` for an unknown one). *custom* and *packages* give the live
    ``(service, owner)`` pair of the two owner-governed stores; None leaves that table out."""
    selected = await asyncio.to_thread(provider_probe._selected_compatible)
    if provider is not None:
        return await _model_rows(get_profile(provider), selected, force)
    profiles = list_profiles()
    elsewhere_kinds = (integrations_catalog.KIND_MODEL, integrations_catalog.KIND_IMAGE,
                       integrations_catalog.KIND_VOICE)      # each has its own rows below
    catalog = [e for e in integrations_catalog.entries() if e.kind not in elsewhere_kinds]
    model_keys = {name for p in profiles for name in p.env_vars}
    elsewhere = await asyncio.to_thread(_asked_elsewhere, profiles, selected)
    models, others, unlisted, codex, roles, endpoints, signed = await asyncio.gather(
        asyncio.gather(*(_model_rows(p, selected, force, elsewhere.get(p.id)) for p in profiles)),
        asyncio.gather(*(_catalog_row(e, model_keys) for e in catalog)),
        asyncio.gather(*(_unlisted_row(*item) for item in UNLISTED_KEYS)), _codex_row(), _role_rows(force),
        _endpoint_rows(custom), _package_rows(packages))
    return [*(row for group in models for row in group), *endpoints, *signed, *others,
            *unlisted, codex, *roles]


__all__ = ["CHECK_PLUGIN", "ROW_WAIT_SECONDS", "STATES", "UNLISTED_KEYS", "report"]
