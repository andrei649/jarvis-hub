"""H041: the portal's hosted tools and the local proxy, each off until the owner turns it on.

Allowing the account (:mod:`nous_portal`) routes no tool and opens no proxy. Each of the *parts* here
has its own text, its own question and its own row in the audit log:

* ``web_search`` and ``web_extract`` go to the portal's tool gateway instead of the service or this
  computer that does them otherwise. Search is then the backend ``nous-gateway`` of
  ``JARVIS_WEB_BACKEND``, so there is one place that says who searches, and nothing takes over from it.
* ``proxy`` lets the owner's own programs on this computer ask the account's model at ``/v1/nous``
  (:mod:`nous_proxy`).

The consents live in the account's encrypted record under ``portal.parts`` and end with it. They are
read again for every request, together with the account's own permission.

The gateway's host, its paths and its catalogue are those of Hermes Agent at commit 59b2aeef6c7a:
``tools/managed_tool_gateway.py`` (``https://<vendor>-gateway.nousresearch.com``),
``plugins/web/firecrawl/provider.py`` (``/v2/search``, ``/v2/scrape``) and ``hermes_cli/portal_cli.py``
(the tools and the subscription page).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from . import nous_portal
from .nous_auth import PORTAL_URL, NousAuthService, _url
from .nous_credentials import usable_inference_token
from .nous_portal import WHERE, PortalError, SignInEnded

logger = logging.getLogger("jarvis.llm.nous_gateway")

#: The egress identity of the gateway, and the search backend that answers through it.
PLUGIN = NAME = "nous-gateway"
WEB_GATEWAY = "https://firecrawl-gateway.nousresearch.com"
ADDRESS_ENV = "JARVIS_NOUS_TOOL_GATEWAY_URL"
SUBSCRIPTION_PAGE = "/manage-subscription"
SEARCH, EXTRACT, PROXY = "web_search", "web_extract", "proxy"

_MAX_ANSWER = 8 * 1024 * 1024
#: Shorter than the 26 s that ``web_extract`` gives one page.
_SECONDS = 24.0


@dataclass(frozen=True)
class Tool:
    id: str
    title: str
    partner: str            # who does the work behind the gateway
    offered: bool           # whether Nerva can send it there
    otherwise: str          # what does it when it does not go there


CATALOGUE: tuple[Tool, ...] = (
    Tool(SEARCH, "Web search", "Firecrawl", True, "no search service"),
    Tool(EXTRACT, "Page reading", "Firecrawl", True, "this computer"),
    Tool("image_gen", "Pictures", "FAL", False, "your own keys or this computer"),
    Tool("tts", "Speech", "OpenAI", False, "your own keys or this computer"),
    Tool("browser", "Browser", "Browser Use", False, "this computer"),
    Tool("terminal", "Cloud terminal", "Modal", False, "this computer"),
)
OFFERED = tuple(tool.id for tool in CATALOGUE if tool.offered)


class GatewayRefused(Exception):
    """The gateway may not or will not do it. ``str()`` is the sentence; nobody is asked instead."""


class GatewayFailed(Exception):
    """The gateway did not answer usefully this time."""


# ── what the owner agrees to ──────────────────────────────────────────────────────

def address(auth: NousAuthService | None = None) -> str:
    """Where tool requests go. A sign-in of another portal is never sent to the default gateway."""
    auth = auth or nous_portal.service()
    if raw := auth.env.get(ADDRESS_ENV):
        if (own := _url(raw, operator=True)) is None:
            raise PortalError("invalid_configuration", f"{ADDRESS_ENV} is not a valid address; correct it first")
        return own
    if auth._portal() != PORTAL_URL:
        raise PortalError("no_gateway", f"JARVIS_NOUS_PORTAL_URL names another portal; set {ADDRESS_ENV} to the address "
                                        "of its tool gateway first")
    return WEB_GATEWAY


def terms(part: str, auth: NousAuthService | None = None) -> list[str]:
    """What turning *part* on means. A changed line asks again."""
    auth = auth or nous_portal.service()
    if part == PROXY:
        return [
            "Who can use it: programs on this computer that send one of your own keys for Nerva's OpenAI-compatible API. "
            "A guest key and a program on another computer are refused.",
            "What is sent: the messages, files and tool descriptions that the program puts in its request, and the settings "
            "of the answer. Nerva adds no memory, no files and no instructions of its own, and runs none of the tools.",
            "Who gets it: Nous Research and the company that runs the model you chose for the account. Only that model can "
            "be asked.",
            "What the program sees: the answer. It never gets the sign-in, and its own key is not sent to the portal.",
            "Cost: the account is billed. Each request counts for your daily cloud limit and is listed in what used the "
            "account, as \"proxy\".",
        ]
    host = urlsplit(address(auth)).netloc
    cost = ("Cost: the portal bills the account for it. Nerva knows no price, so your daily cloud limit does not count it. "
            "The Network page lists each request, and this page says how many there were.")
    never = ("When it refuses or fails, the tool says so and no other service is asked in its place. For frigga, ultron, "
             "howard and guests it is refused, unless you share it with a guest.")
    if part == SEARCH:
        return [
            f"What is sent: the words of every web search, with your sign-in, to Nous Research at {host} and to Firecrawl "
            "behind it. That includes the searches of a scheduled task and of Nerva's own look for new technology. Research "
            "for a new skill keeps to your own SearXNG, and a guest with a key of its own to that service.",
            "What it replaces: the search service you use now, until you turn this off or choose another one.", cost, never]
    return [
        f"What is sent: the address of each page that the tool web_extract reads, with your sign-in, to Nous Research at "
        f"{host} and to Firecrawl behind it, which opens the page. An address on this computer or in your network is "
        "never sent.",
        "What it replaces: this computer opening the page. Pages that Nerva reads without that tool, such as a link you "
        "attach, are still read from this computer.", cost, never]


def revision(part: str, lines: list[str]) -> str:
    return hashlib.sha256("\n".join((part, *lines)).encode()).hexdigest()


# ── may it be used ────────────────────────────────────────────────────────────────

def _parts(portal: dict[str, Any]) -> dict[str, dict]:
    found = portal.get("parts")
    return {name: row for name, row in found.items() if isinstance(row, dict)} if isinstance(found, dict) else {}


def _agreed(auth: NousAuthService, portal: dict[str, Any], part: str) -> bool:
    row = _parts(portal).get(part)
    return row is not None and row.get("revision") == revision(part, terms(part, auth))


def _title(part: str) -> str:
    return "The proxy" if part == PROXY else next(tool.title for tool in CATALOGUE if tool.id == part)


def _check(auth: NousAuthService, state: dict[str, Any], part: str) -> None:
    nous_portal._permission(auth, state)
    portal = nous_portal._portal(state)
    if part not in _parts(portal):
        raise PortalError("not_on", f"{_title(part)} through Nous Portal is off ({WHERE})")
    if not _agreed(auth, portal, part):
        raise PortalError("terms_changed", f"what {_title(part).lower()} sends to Nous Portal has changed since you turned "
                                           f"it on; read it and turn it on again ({WHERE})")


def problem(part: str) -> str:
    """Why *part* cannot be used now, or ""."""
    try:
        auth = nous_portal.service()
        _check(auth, nous_portal._read(auth), part)
    except PortalError as exc:
        return str(exc)
    return ""


def require(part: str) -> None:
    auth = nous_portal.service()
    _check(auth, nous_portal._read(auth), part)


def turned_on(part: str) -> bool:
    """Whether the owner turned *part* on and did not turn it off. It may still be refused, as
    :func:`problem` says; it is then not done another way."""
    try:
        return part in _parts(nous_portal._portal(nous_portal._read(nous_portal.service())))
    except PortalError:
        return False


def routed(part: str) -> bool:
    """Whether calls of the tool *part* go to the gateway now."""
    if part == SEARCH:
        from agents.core.plugins.web_providers import configured_backend

        return configured_backend() == NAME
    return turned_on(part)


def turned_on_parts() -> dict[str, dict]:
    try:
        return _parts(nous_portal._portal(nous_portal._read(nous_portal.service())))
    except PortalError:
        return {}


def not_for(agents: Any) -> bool:
    """Whether one of *agents* never reaches a cloud."""
    from agents.core.kernel.capabilities import LOCAL_ONLY_AGENTS

    return any(str(agent).strip().lower() in LOCAL_ONLY_AGENTS for agent in agents if agent)


def check_turn() -> None:
    """The running call belongs to neither a strictly local agent nor a guest without a share."""
    from agents.core.security.credential_scope import KIND_WEB_SEARCH, CredentialNotShared, check
    from agents.core.tool_rpc import current_tool_actor
    from agents.core.turn_usage import who_asks

    from . import local_turn

    if not_for((current_tool_actor(), who_asks()[0])):
        raise GatewayRefused("this agent works only on this computer, so its web tools do not go through Nous Portal")
    if local_turn.held():
        raise GatewayRefused("this turn holds your bank figures, so nothing of it goes to Nous Portal")
    try:
        check(KIND_WEB_SEARCH, NAME)
    except CredentialNotShared:
        raise GatewayRefused("the owner has not shared the Nous Portal account with guests") from None


# ── turning a part on and off ─────────────────────────────────────────────────────

def _search_choice(value: str) -> None:
    """Store who searches (``""``: Nerva's own order)."""
    from agents.core import integration_keys
    from agents.core.integrations_catalog import WEB_BACKEND
    from agents.core.managed_scope import ManagedRefused

    try:
        integration_keys.set_choice(WEB_BACKEND, value)
    except integration_keys.EnvManaged:
        raise PortalError("env_managed", f"{WEB_BACKEND} is set in .env (or the hub's environment); "
                          + (f"set it to {NAME} there first" if value == NAME else "change it there")) from None
    except ManagedRefused:
        raise PortalError("managed", f"an administrator set {WEB_BACKEND}", 403) from None
    except Exception:  # noqa: BLE001 - said to the owner; nothing is sent either way
        raise PortalError("not_saved", "the choice of the search service could not be saved", 503) from None


def _searches_now() -> str:
    """The search service the owner chose on this page's hub, or "" for Nerva's own order."""
    from agents.core import integration_keys
    from agents.core.integrations_catalog import WEB_BACKEND
    from agents.core.plugins.web_providers import AUTO, configured_backend

    now = configured_backend()
    return now if now not in (AUTO, NAME) and integration_keys.placed_here(WEB_BACKEND) else ""


def turn_on(part: str, accepted_revision: str) -> None:
    """The owner read the text of *part* with this revision and agrees."""
    nous_portal.check_writable()
    auth = nous_portal.service()
    nous_portal._permission(auth, nous_portal._read(auth))
    if not secrets.compare_digest(accepted_revision, revision(part, terms(part, auth))):
        raise PortalError("terms_changed", "the text changed; read it again before you agree")
    nous_portal._crosses_kernel(f"{_title(part)} through Nous Portal", f"{nous_portal.PROVIDER}:{part}")
    # The record of it comes first: a permission nobody can look up later is not given.
    nous_portal.audit(f"Nous Portal: {part} turned on (terms {accepted_revision[:12]})", "nous_portal_part_on",
                      required=True)
    before = _searches_now() if part == SEARCH else ""
    if part == SEARCH and not routed(SEARCH):
        _search_choice(NAME)          # it is refused until the line below, never sent without a consent

    def change(state, portal):
        nous_portal._permission(auth, {**state, "portal": portal})
        row = _parts(portal).get(part, {})
        portal["parts"] = {**_parts(portal), part: {
            **{key: row[key] for key in ("calls", "last", "before") if key in row},
            **({"before": before} if before else {}), "revision": accepted_revision, "at": nous_portal._now()}}
        portal["subject"] = nous_portal._subject(state.get("access_token"))

    try:
        nous_portal._change(auth, change)
    except PortalError:
        if part == SEARCH:
            give_back_search(before)
        raise


def give_back_search(before: str) -> str:
    """Searches go to who had them before. Returns why they could not, or ""."""
    if not routed(SEARCH):
        return ""
    try:
        _search_choice(before)
    except PortalError as exc:
        return str(exc)
    return ""


def turn_off(part: str) -> str:
    """No request of *part* leaves from here on. Returns what is left for the owner to do, or ""."""
    before = search_before()

    def change(_state, portal):
        left = {name: row for name, row in _parts(portal).items() if name != part}
        portal.pop("parts", None)
        if left:
            portal["parts"] = left

    if turned_on(part):
        nous_portal._change(nous_portal.service(), change)
        nous_portal.audit(f"Nous Portal: {part} turned off", "nous_portal_part_off")
    if part == SEARCH and (why := give_back_search(before)):
        return f"Web search is refused until another service is chosen: {why}"
    return ""


def search_before() -> str:
    """Who searched before the gateway did."""
    return _before(turned_on_parts().get(SEARCH, {}))


def _before(row: dict[str, Any]) -> str:
    found = row.get("before")
    return found if isinstance(found, str) else ""


def searched_through(state: dict[str, Any]) -> str | None:
    """Who searched before the gateway did, while the record *state* has web search turned on; else None."""
    row = _parts(nous_portal._portal(state)).get(SEARCH)
    return None if row is None else _before(row)


# ── what the page and the terminal show ───────────────────────────────────────────

def _search_now() -> str:
    """Who answers a search of the owner's, as the running hub has it."""
    from agents.core.app_state import get_orch
    from agents.core.plugins.web_providers import describe

    plugin = (getattr(get_orch(), "plugins", None) or {}).get("websearch")
    return describe(plugin)["primary"] or CATALOGUE[0].otherwise


def overview() -> dict[str, Any]:
    """Each hosted tool with who does it now, and the proxy. Read from this computer; nothing is contacted."""
    auth = nous_portal.service()
    portal = nous_portal._portal(nous_portal._read(auth))
    parts = _parts(portal)

    def row_of(part: str) -> dict[str, Any]:
        row, why = parts.get(part), ""
        try:
            lines = terms(part, auth)
        except PortalError as exc:
            lines, why = [], str(exc)
        return {"on": row is not None, "terms": lines, "revision": revision(part, lines) if lines else "",
                "terms_changed": row is not None and bool(lines) and not _agreed(auth, portal, part),
                "why": (problem(part) if row is not None else "") or why,
                "calls": int((row or {}).get("calls") or 0), "last": (row or {}).get("last")}

    tools = []
    for tool in CATALOGUE:
        row = {"id": tool.id, "title": tool.title, "partner": tool.partner, "offered": tool.offered}
        if not tool.offered:
            tools.append({**row, "state": "not_offered", "uses": tool.otherwise})
            continue
        through = routed(tool.id)
        part = row_of(tool.id)
        if through and not part["on"]:
            part["why"] = problem(tool.id)      # named as the search backend, and not turned on here
        tools.append({**row, **part, "state": "portal" if through else "direct",
                      "uses": "Nous Portal" if through else _search_now() if tool.id == SEARCH else tool.otherwise})
    return {"page": auth._portal() + SUBSCRIPTION_PAGE, "tools": tools, "proxy": row_of(PROXY)}


# ── one request ───────────────────────────────────────────────────────────────────

def _present(part: str) -> tuple[str, bool]:
    """``(access, must be renewed first)`` for one request that is about to leave."""
    auth = nous_portal.service()
    state = nous_portal._read(auth)
    _check(auth, state, part)
    access = usable_inference_token(state, now=auth._now())
    if access is None or nous_portal._portal(state).get("refused") == nous_portal._digest(access):
        return "", True
    return access, False


async def _access(part: str) -> str:
    access, stale = await asyncio.to_thread(_present, part)
    if stale:
        await nous_portal.renew()
        access, stale = await asyncio.to_thread(_present, part)
        if stale:
            raise SignInEnded()
    return access


def _count(part: str) -> None:
    def change(_state, portal):
        if row := _parts(portal).get(part):
            portal["parts"] = {**_parts(portal), part: {**row, "calls": int(row.get("calls") or 0) + 1,
                                                        "last": nous_portal._now()}}

    try:
        nous_portal._change(nous_portal.service(), change)
    except PortalError:
        logger.warning("a tool request through Nous Portal was not counted")


def client() -> Any:
    from agents.core.http_client import PluginHTTPClient

    return PluginHTTPClient.for_plugin(PLUGIN)


async def _send(part: str, path: str, body: dict[str, Any], access: str) -> tuple[int, bytes]:
    from agents.core.plugin_gate import set_dynamic_domains

    base = address()
    set_dynamic_domains(PLUGIN, [base] if base != WEB_GATEWAY else [])
    async with client().stream(
            "POST", base + path, json=body, follow_redirects=False, timeout=_SECONDS,
            headers={"Authorization": f"Bearer {access}", "Accept": "application/json",
                     "Accept-Encoding": "identity"}) as answer:
        data = bytearray()
        if answer.status_code == 200:
            async for piece in answer.aiter_bytes():
                data += piece
                if len(data) > _MAX_ANSWER:
                    raise GatewayFailed("the answer of the Nous tool gateway is too large")
        return answer.status_code, bytes(data)


async def ask(part: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
    """One request of the tool *part* and its JSON answer. Raises :class:`GatewayRefused` or
    :class:`GatewayFailed`; the words of the gateway's own refusal are not repeated."""
    from agents.core.http_client import PluginEgressError, name_lookup_failed

    check_turn()
    try:
        async with asyncio.timeout(_SECONDS):
            for _attempt in (1, 2):
                access = await _access(part)
                status, data = await _send(part, path, body, access)
                if status != 401:
                    break
                await asyncio.to_thread(nous_portal.refused, access)     # the second one asks with a renewed sign-in
    except PortalError as exc:
        raise GatewayRefused(str(exc)) from None
    except (GatewayRefused, GatewayFailed):
        raise
    except PluginEgressError as exc:
        if name_lookup_failed(exc):
            raise GatewayFailed("the Nous tool gateway could not be found on the network") from None
        raise GatewayRefused("Nerva's network rules stopped the request to the Nous tool gateway") from None
    except Exception as exc:  # noqa: BLE001 - a connection, a timeout, a full circuit
        logger.warning("the Nous tool gateway did not answer (type=%s)", type(exc).__name__)
        raise GatewayFailed("the Nous tool gateway did not answer; try again in a moment") from None
    if status == 401:
        raise GatewayRefused("the Nous tool gateway does not accept the sign-in; sign in again if it stays so")
    if status in (402, 403):
        raise GatewayRefused("your Nous account may not use this tool: " + (
            "it has no paid plan or credit for it" if status == 402 else "it is not part of its plan")
            + f" (HTTP {status}). `nerva portal open` shows the plan; `nerva portal tools off {part}` goes back")
    if status != 200:
        raise GatewayFailed("the Nous tool gateway is busy; try again later" if status == 429
                            else f"the Nous tool gateway answered HTTP {status}")
    await asyncio.to_thread(nous_portal.accepted, access)
    await asyncio.to_thread(_count, part)
    try:
        found = json.loads(data)
    except (ValueError, RecursionError):
        found = None
    if not isinstance(found, dict) or found.get("success") is False:
        raise GatewayFailed("the Nous tool gateway gave an answer that cannot be read")
    return found


# ── the two tools ─────────────────────────────────────────────────────────────────

def _text(value: Any) -> str:
    # Half of a surrogate pair cannot be written as UTF-8, and one such row would fail the whole search.
    return value.encode("utf-8", "replace").decode() if isinstance(value, str) else ""


async def search(query: str, limit: int) -> list[dict[str, Any]]:
    found = (await ask(SEARCH, "/v2/search", {"query": query, "limit": limit})).get("data")
    rows = found.get("web") if isinstance(found, dict) else found
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise GatewayFailed("the Nous tool gateway gave an answer that cannot be read")
    return [{"title": _text(row.get("title")), "url": _text(row["url"]), "snippet": _text(row.get("description"))}
            for row in rows if isinstance(row, dict) and isinstance(row.get("url"), str)
            and row["url"].lower().startswith(("http://", "https://"))][:limit]


def _private(url: str) -> bool:
    """Whether *url* names a place in the owner's network, or one that cannot be told apart from it."""
    from agents.core.security.ssrf import resolve_and_validate

    ips, error = resolve_and_validate((urlsplit(url).hostname or "").lower().rstrip("."), mode="public")
    return bool(error) or not ips


async def read_page(url: str, full_chars: int) -> Any:
    """One page as ``WebSearchPlugin.read_page`` gives it, read by the gateway."""
    from agents.core.plugins import web_dates, websearch
    from agents.core.plugins.web_providers import blocked_host

    if await asyncio.to_thread(_private, url):
        return websearch.PageRead(None, refusal=websearch.REFUSED)
    page = (await ask(EXTRACT, "/v2/scrape", {"url": url, "formats": ["markdown"]})).get("data")
    if not isinstance(page, dict):
        raise GatewayFailed("the Nous tool gateway gave an answer that cannot be read")
    about = page.get("metadata") if isinstance(page.get("metadata"), dict) else {}
    status = about.get("statusCode")
    if type(status) is int and status >= 400:
        transient = websearch._is_transient_status(status)
        return websearch.PageRead(None, refusal=websearch.FETCH_FAILED if transient else websearch.HTTP_ERROR, status=status)
    for place in (about.get("url"), about.get("sourceURL")):
        if isinstance(place, str) and place and await asyncio.to_thread(blocked_host, place):      # where it was sent on to
            return websearch.PageRead(None, refusal=websearch.SITE_BLOCKED)
    if not isinstance(page.get("markdown"), str):
        return websearch.PageRead(None, refusal=websearch.REFUSED)
    text = _text(page["markdown"])
    kind = "pdf" if "pdf" in str(about.get("contentType") or "").lower() else "html"
    return websearch.PageRead(text[:full_chars], media=kind, text_cut=len(text) > full_chars, via=NAME,
                              published=web_dates.claimed_date(about.get("publishedTime")),
                              modified=web_dates.claimed_date(about.get("modifiedTime")))


__all__ = ["CATALOGUE", "EXTRACT", "GatewayFailed", "GatewayRefused", "NAME", "OFFERED", "PLUGIN", "PROXY", "SEARCH", "Tool",
           "address", "ask", "check_turn", "give_back_search", "not_for", "overview", "problem", "read_page", "require",
           "routed", "search", "search_before", "searched_through", "terms", "turn_off", "turn_on", "turned_on", "turned_on_parts"]
