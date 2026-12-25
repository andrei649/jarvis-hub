"""D24: why a connected service did not do what it was asked, in five fixed classes.

``sign_in_expired`` (the stored sign-in or key is no longer accepted), ``scope_missing`` (it is
accepted but lacks the permission), ``action_denied`` (the service refuses this action to this
account), ``temporary_fault`` (busy, down, unreachable, too slow) and ``other``. An account that
was never connected is not a failure of the service and keeps its own reason
(``credential_not_configured``, ``NotAuthenticated``).

The answer of the service is read here to choose the class and goes no further: a
:class:`ConnectorFailure` holds the class, the service, the account, the HTTP status and a fixed
sentence with the next step. Its text is safe to log and to show, because no word of the request,
of the answer or of the exception that caused it is in it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

from .http_client import EndedKeyRefused, PluginEgressError, name_lookup_failed

SIGN_IN_EXPIRED = "sign_in_expired"
SCOPE_MISSING = "scope_missing"
ACTION_DENIED = "action_denied"
TEMPORARY_FAULT = "temporary_fault"
OTHER = "other"
FAILURE_CLASSES = (SIGN_IN_EXPIRED, SCOPE_MISSING, ACTION_DENIED, TEMPORARY_FAULT, OTHER)

LABELS = {
    "gmail": "Gmail", "google_calendar": "Google Calendar", "notion": "Notion", "github": "GitHub",
    "github_pr": "GitHub", "linear": "Linear", "asana": "Asana", "trello": "Trello",
    "todoist": "Todoist", "clickup": "ClickUp", "gsheets": "Google Sheets", "m365": "Microsoft 365",
    "x": "X", "postiz": "Postiz", "twilio": "Twilio", "telnyx": "Telnyx",
    "spotify": "Spotify",
}

_BODY_CAP = 65_536
_MAY_BE_DONE = "It may have been carried out"

# What a service writes in a *code* field, lower case without separators.
_BUSY_CODES = frozenset({"ratelimited", "ratelimitexceeded", "userratelimitexceeded", "quotaexceeded",
                         "dailylimitexceeded", "resourceexhausted", "backenderror"})
_EXPIRED_CODES = frozenset({"authenticationerror"})
_SCOPE_CODES = frozenset({"insufficientpermissions", "accesstokenscopeinsufficient", "insufficientscope",
                          "restrictedresource"})
_DENIED_CODES = frozenset({"forbidden"})
_CODE_KEYS = frozenset({"code", "reason", "status", "error", "type", "errortag", "ecode"})
_TEXT_KEYS = frozenset({"message", "err", "error", "errordescription", "userpresentablemessage",
                        "detail"})
# What a service writes in the sentence of a 401 or 403 about a missing permission.
_SCOPE_WORDS = ("scope", "not accessible by", "permission requested", "insufficient privileges",
                "team not authorized", "app permissions")


def _plain(value: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def _said(body: object, depth: int = 0) -> tuple[set[str], str]:
    """The codes and the sentences of an error answer, from its own error fields only."""
    codes: set[str] = set()
    texts: list[str] = []
    if depth > 6:
        return codes, ""
    if isinstance(body, dict):
        for key, value in body.items():
            name = _plain(key)
            if isinstance(value, str):
                if name in _CODE_KEYS:
                    codes.add(_plain(value))
                if name in _TEXT_KEYS:
                    texts.append(value.lower())
            elif isinstance(value, (dict, list)):
                inner, text = _said(value, depth + 1)
                codes |= inner
                texts.append(text)
    elif isinstance(body, list):
        for item in body[:20]:
            inner, text = _said(item, depth + 1)
            codes |= inner
            texts.append(text)
    return codes, " ".join(t for t in texts if t)


def _lacks_github_scope(headers) -> bool:
    """GitHub names the scopes a classic token has and the ones the call accepts."""
    accepted, held = headers.get("x-accepted-oauth-scopes"), headers.get("x-oauth-scopes")
    if not accepted or held is None:
        return False
    names = [{part.strip() for part in value.split(",") if part.strip()} for value in (accepted, held)]
    return bool(names[0]) and names[0].isdisjoint(names[1])


def classify_answer(status: int, headers=None, body: object = None) -> str:
    """The class of a service's refusal, from its status, headers and parsed body."""
    headers = headers if headers is not None else {}
    codes, text = _said(body) if isinstance(body, (dict, list)) else (set(), str(body or "").lower())
    if status in (408, 425, 429) or 500 <= status <= 599 or codes & _BUSY_CODES:
        return TEMPORARY_FAULT
    if status == 403 and ("rate limit" in text or headers.get("retry-after")
                          or headers.get("x-ratelimit-remaining") == "0"):
        return TEMPORARY_FAULT
    if codes & _EXPIRED_CODES:
        return SIGN_IN_EXPIRED
    refused = status in (401, 403) or bool(codes & _DENIED_CODES)
    if refused and (codes & _SCOPE_CODES or any(word in text for word in _SCOPE_WORDS)
                    or "insufficient_scope" in (headers.get("www-authenticate") or "").lower()
                    or headers.get("x-github-sso")):
        return SCOPE_MISSING
    if status in (403, 404) and _lacks_github_scope(headers):
        return SCOPE_MISSING             # GitHub hides a private repository behind a 404
    if status == 401:
        return SIGN_IN_EXPIRED
    if refused or status in (402, 451):
        return ACTION_DENIED
    return OTHER


def _body_of(response) -> object:
    try:
        raw = response.content
        if not isinstance(raw, bytes) or len(raw) > _BODY_CAP:
            return None
        text = raw.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 — an answer that cannot be read is classed by its status
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return text


class GraphQLRefusal(RuntimeError):
    """A GraphQL service answered 200 and refused in the body, which is kept for the class only."""

    def __init__(self, body: dict) -> None:
        super().__init__("refused in the answer")
        self.body = body


def _classify(exc: BaseException) -> tuple[str, int | None, bool]:
    """``(class, HTTP status, whether the request may have been carried out)``."""
    if isinstance(exc, httpx.HTTPStatusError):
        status = int(exc.response.status_code)
        return (classify_answer(status, exc.response.headers, _body_of(exc.response)), status,
                status in (408, 500, 502, 504))
    if isinstance(exc, GraphQLRefusal):
        return classify_answer(200, None, exc.body), None, False
    if isinstance(exc, (httpx.UnsupportedProtocol, httpx.LocalProtocolError)):
        return OTHER, None, False
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        return TEMPORARY_FAULT, None, False
    if isinstance(exc, (httpx.TransportError, httpx.DecodingError, asyncio.TimeoutError, TimeoutError)):
        return TEMPORARY_FAULT, None, True
    if isinstance(exc, EndedKeyRefused):
        return SIGN_IN_EXPIRED, None, False
    if isinstance(exc, PluginEgressError):
        # A name that cannot be looked up is a network fault; any other stop is a rule of this hub.
        return (TEMPORARY_FAULT if name_lookup_failed(exc) else OTHER), None, False
    if isinstance(exc, RuntimeError) and str(exc).startswith("Circuit breaker open"):
        return TEMPORARY_FAULT, None, False
    return OTHER, None, False


class ConnectorFailure(RuntimeError):
    """One failed request to a connected service. ``str()`` and :meth:`public` carry no request,
    answer or key."""

    def __init__(self, failure_class: str, *, service: str, account: str = "default",
                 status: int | None = None, next_step: str = "", may_be_done: bool = False) -> None:
        self.failure_class = failure_class
        self.service = service
        self.account = account
        self.status = status
        self.next_step = next_step
        self.may_be_done = may_be_done
        code = f" (HTTP {status})" if status else ""
        super().__init__(f"{LABELS.get(service, service)}: "
                         f"{failure_class.replace('_', ' ')}{code}. {next_step}".strip())

    def public(self) -> dict:
        out = {"class": self.failure_class, "service": self.service, "account": self.account,
               "next_step": self.next_step}
        if self.status:
            out["status"] = self.status
        return out


class ConnectorRefused(ConnectorFailure):
    """A failure that the same request would meet again: it is not retried."""


def next_step(failure_class: str, service: str, renew: str, *, may_be_done: bool = False,
              stopped_here: bool = False) -> str:
    """What the owner does now. *renew* says how this account gets a new sign-in or key."""
    label = LABELS.get(service, service)
    if failure_class == SIGN_IN_EXPIRED:
        if stopped_here:
            return f"The key for {label} is no longer the one its secret source supplies, so it was not used. {renew}"
        return f"{label} no longer accepts the stored sign-in: it expired or was revoked. {renew}"
    if failure_class == SCOPE_MISSING:
        return f"{label} accepts the sign-in, but it lacks the permission this needs. {renew}"
    if failure_class == ACTION_DENIED:
        return (f"{label} does not allow this account to do this here. Ask whoever manages it for "
                "access, or choose another place.")
    if failure_class == TEMPORARY_FAULT:
        look = f" {_MAY_BE_DONE}: look in {label} before you ask again." if may_be_done else ""
        return f"{label} is busy or could not be reached.{look} Try again in a few minutes."
    if stopped_here:
        return (f"A network rule on this hub stopped the request, and {label} was not asked. "
                "Check Trust in the desktop app.")
    return f"{label} did not carry out the request. Check what was asked, such as the names and ids in it."


def describe(exc: BaseException, *, service: str, account: str = "default", renew: str = "",
             writes: bool = True) -> ConnectorFailure:
    """*exc*, met while asking *service* something for *account*, as a :class:`ConnectorFailure`."""
    if isinstance(exc, ConnectorFailure):
        return exc
    failure_class, status, may_be_done = _classify(exc)
    may_be_done = may_be_done and writes
    kind = ConnectorFailure if failure_class == TEMPORARY_FAULT else ConnectorRefused
    return kind(failure_class, service=service, account=account, status=status, may_be_done=may_be_done,
                next_step=next_step(failure_class, service, renew, may_be_done=may_be_done,
                                    stopped_here=isinstance(exc, PluginEgressError)))


def may_be_done(exc: BaseException) -> bool:
    """Whether the request that met *exc* may have reached the service and been carried out."""
    return exc.may_be_done if isinstance(exc, ConnectorFailure) else _classify(exc)[2]


# ── the log ─────────────────────────────────────────────────────────────────

# (service, class) pairs already said. A polled account that stays broken is one line, not one a minute.
_reported: set[tuple[str, str]] = set()


def log_failure(log: logging.Logger, failure: ConnectorFailure, *, once: bool = False) -> None:
    """Class, service and status, nothing else."""
    key = (failure.service, failure.failure_class)
    level = logging.DEBUG if once and key in _reported else logging.WARNING
    if once:
        _reported.add(key)
    log.log(level, "connector request failed: service=%s class=%s status=%s",
            failure.service, failure.failure_class, failure.status or "none")


def clear_failures(service: str) -> None:
    """The service answered: the next failure is news again."""
    for failure_class in FAILURE_CLASSES:
        _reported.discard((service, failure_class))


def failure_reason(failure_class: str) -> str:
    """The ``reason`` of a failed task: the class, or for "other" the reason it had before."""
    return "client_error" if failure_class == OTHER else failure_class


def failed_write(log: logging.Logger, exc: Exception, *, service: str, names: list[str],
                 account: str | None = None) -> dict:
    """The result of an approved write that *exc* stopped; *names* are the stored secrets it used.
    The exception is neither logged nor returned: it can hold the address (Trello's key is in it)
    and the owner's text."""
    renew = (f"Make a new key there with the permission it needs, store it as {' and '.join(names)} "
             "under Trust, Secrets in the desktop app, then ask for it again.")
    failure = describe(exc, service=service, account=account or "default", renew=renew)
    log_failure(log, failure)
    if failure.failure_class == OTHER:
        log.warning("approved write stopped (type=%s)", type(exc).__name__)
    out = {"status": "failed", "failure": failure.public(),
           "reason": failure_reason(failure.failure_class)}
    if failure.failure_class in (SIGN_IN_EXPIRED, SCOPE_MISSING):
        out["needs"] = [f"secret:{name}" for name in names]
    return out


_CONNECTOR_IO: ContextVar[bool] = ContextVar("connector_io", default=False)


class _ConnectorWireLines(logging.Filter):
    """The HTTP library logs the address of each request, and at DEBUG the headers of each answer.
    Trello takes its key in the address, and ids, searches and calendar names are there too, so
    the lines of a connector's request are left out; other clients keep theirs."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not _CONNECTOR_IO.get()


for _name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2"):
    logging.getLogger(_name).addFilter(_ConnectorWireLines())


@contextmanager
def connector_io():
    """The requests made inside leave no address or header in the log."""
    mark = _CONNECTOR_IO.set(True)
    try:
        yield
    finally:
        _CONNECTOR_IO.reset(mark)


# ── Romanian, for the skills that answer in it ──────────────────────────────

def in_romanian(failure: dict) -> str:
    """A :meth:`ConnectorFailure.public` in one Romanian sentence."""
    service = str(failure.get("service") or "")
    label = LABELS.get(service, service)
    look = (f"S-ar putea să fi fost totuși făcută: verifică în {label} înainte. "
            if _MAY_BE_DONE in str(failure.get("next_step")) else "")
    return {
        SIGN_IN_EXPIRED: f"Autentificarea la {label} a expirat sau a fost revocată. Conectează din nou contul.",
        SCOPE_MISSING: f"Contul conectat la {label} nu are permisiunea necesară. Conectează-l din nou și "
                       "lasă toate căsuțele bifate.",
        ACTION_DENIED: f"{label} nu permite acestui cont acțiunea cerută.",
        TEMPORARY_FAULT: f"{label} nu răspunde acum. {look}Încearcă din nou peste câteva minute.",
    }.get(str(failure.get("class")), f"{label} nu a îndeplinit cererea.")
