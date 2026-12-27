"""credential_states.py — H290: what each tool's key or sign-in is worth, from what its service last said.

``credential_catalog`` declares which credentials a tool needs. This keeps one short record per
credential of the last answer a service gave about it, and turns it into a state:

* ``missing``: none is set; ``set``: one is, and no answer about it was seen yet;
* ``working``: the service took it;
* ``expired``: the service said so, the date it named is over, or a short-lived token's time is;
* ``revoked``: the service said so, or it refuses now what it took before;
* ``refused``: the service refuses it and never took it here, so nobody can say why;
* ``unreadable``: what is saved cannot be opened.

Nothing is sent to find out. :func:`watch` reads the answers to the requests that carry a credential
anyway: a plugin's (``http_client``), a model provider's (``llm.egress``), a cloud voice's, Telegram's. The
checks the owner starts (Test, ``nerva doctor --providers``) are among them, or call :func:`record`.

The record (``<data root>/security/credential-states.json``) holds no value: a keyed mark tells whether it
is about the value in use now, so a new value starts again at ``set``. A second mark, of the encrypted
text in the hub's store, lets the terminal say the same without opening that store."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from agents.core.credential_catalog import NAMED

if TYPE_CHECKING:
    from agents.core.credential_catalog import Credential

logger = logging.getLogger("jarvis.credential_states")

MISSING, SET, WORKING = "missing", "set", "working"
EXPIRED, REVOKED, REFUSED, UNREADABLE = "expired", "revoked", "refused", "unreadable"
#: The states in which the tool does not work although something is set.
TROUBLE = frozenset({EXPIRED, REVOKED, REFUSED, UNREADABLE})
#: From worst to best: a row that needs several values is as good as the worst of them.
_ORDER = (MISSING, UNREADABLE, EXPIRED, REVOKED, REFUSED, SET, WORKING)
#: How often a credential that keeps working is written down again.
_AGAIN_SECONDS = 3600.0
_SHORTEST = 8                       # a shorter value would be found in requests that do not carry it
_BODY = 256 * 1024                  # a larger body is not searched: the key of such a request is in its headers
_LAST_DATE = 1e11                   # beyond it (the year 5138) no page or terminal can show a date
_LOCK = threading.Lock()
_now = time.time

SETTINGS = "the settings store"
SIGN_IN = "the saved sign-in"
_SOURCES = {"env": "the hub's environment or .env file", "hub": "the encrypted key store",
            "managed": "your administrator's configuration", "external": "a secret source outside Nerva"}


# ── the record ───────────────────────────────────────────────────────────────

def _path(root: Path | None = None) -> Path:
    from agents.core.paths import data_root

    return Path(root or data_root()) / "security" / "credential-states.json"


def _read(root: Path | None = None) -> tuple[str, dict[str, dict]]:
    """``(salt, records)``; ``("", {})`` without a file, or with one that is damaged."""
    try:
        held = json.loads(_path(root).read_text(encoding="utf-8"))
        salt, seen = held["salt"], held["seen"]
        if not isinstance(salt, str) or len(bytes.fromhex(salt)) != 32 or not isinstance(seen, dict):
            return "", {}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return "", {}
    return salt, {key: row for key, row in seen.items() if _whole(row)}


def _whole(row: Any) -> bool:
    return (isinstance(row, dict) and row.get("state") in (WORKING, EXPIRED, REVOKED, REFUSED)
            and all(isinstance(row.get(field), str) and row[field].isascii() for field in ("mark", "held"))
            and all(isinstance(row.get(field), (int, float)) and not isinstance(row.get(field), bool)
                    and 0 <= row[field] < _LAST_DATE        # neither NaN nor a date that cannot be shown
                    for field in ("at", "first_at", "worked_at", "ends_at")))


def _write(salt: str, seen: dict[str, dict]) -> None:
    from agents.core.persistence.private_file import atomic_private_write

    target = _path()
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"salt": salt, "seen": seen}, indent=1, sort_keys=True)
    atomic_private_write(target, lambda stage: stage.write_text(text, encoding="utf-8"))


def _mark(salt: str, value: str) -> str:
    return hmac.new(bytes.fromhex(salt), value.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()


def _key(row: Credential, name: str) -> str:
    return f"{row.service or row.id}|{name}"


def _note(row: Credential, name: str, value: str, state: str, *, plain: bool = False, ends_at: float = 0.0) -> None:
    """Write down what a service said about *value*. *plain*: it named the reason itself. An
    answer that says nothing new writes nothing."""
    with _LOCK:
        salt, seen = _read()
        salt = salt or secrets.token_hex(32)
        now, mark, key = _now(), _mark(salt, value), _key(row, name)
        old = seen.get(key)
        old = old if old is not None and hmac.compare_digest(old["mark"], mark) else None
        new = {"mark": mark, "held": "", "state": state, "at": now, "first_at": (old or {}).get("first_at", 0.0),
               "worked_at": (old or {}).get("worked_at", 0.0), "ends_at": ends_at or (old or {}).get("ends_at", 0.0)}
        if state == WORKING:
            new.update(first_at=new["first_at"] or now, worked_at=now, ends_at=ends_at)
        elif not plain:
            # An hourly token that stops has most likely had its hour: when it was made is not known here.
            new["state"] = (EXPIRED if _is_over(row, new, now) or row.lives and new["worked_at"] else
                            REVOKED if new["worked_at"] else REFUSED)
            if old is not None and old["state"] in TROUBLE:
                new["state"] = old["state"]             # what was known about it is not taken back
        raw = _stored_text(name)                # another text when the same value was saved again
        new["held"] = _mark(salt, raw) if raw else ""
        if old is not None and all(old[field] == new[field] for field in ("state", "ends_at", "held")) and (
                state != WORKING or now - old["at"] < _AGAIN_SECONDS and not _is_over(row, old, now)):
            return
        _write(salt, {**seen, key: new})


def _is_over(row: Credential, record: dict, now: float) -> bool:
    """Its end is over, or the time a token like it has; one that was taken after that time has more of it."""
    since = record["first_at"]
    return bool(record["ends_at"] and record["ends_at"] <= now
                or row.lives and since and record["worked_at"] - since < row.lives <= now - since)


def _stored_text(name: str) -> str:
    """What the hub's own store holds for *name*, still encrypted; "" for a value from elsewhere."""
    from agents.core import integration_keys, settings_db

    try:
        if name.startswith(NAMED):
            return _sealed(name.removeprefix(NAMED))
        if "." in name:
            return settings_db.stored_text(*name.split(".", 1))
        return _sealed(integration_keys.KEY_PREFIX + name) if integration_keys.placed_here(name) else ""
    except Exception as exc:  # noqa: BLE001 — the terminal then says "set", which is still true
        logger.info("the stored copy of %s was not marked (type=%s)", name, type(exc).__name__)
        return ""


def _sealed(entry: str) -> str:
    """The encrypted text of one *entry* of the key store, "" without one."""
    from agents.core import integration_keys

    try:
        text = json.loads(integration_keys._store_path().read_text(encoding="utf-8")).get(entry, "")
    except FileNotFoundError:
        return ""
    return text if isinstance(text, str) else ""


# ── reading an answer ────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def _senders() -> dict[str, list[tuple[Credential, str]]]:
    from agents.core import credential_catalog

    out: dict[str, list[tuple[Credential, str]]] = {}
    seen = set()
    for row in credential_catalog.tools():
        for sender in row.sent_by:
            for name in row.names:
                if (sender, _key(row, name)) not in seen:
                    seen.add((sender, _key(row, name)))
                    out.setdefault(sender, []).append((row, name))
    return out


async def watch(sender: str, response: httpx.Response, *, model: bool = False) -> None:
    """A response hook: when the request carried a credential that *sender* sends, note what the
    answer says about it. *model*: a model provider's own client, where only a ``POST`` proves
    that a key was looked at (some model lists open to any). It never raises."""
    try:
        rows = _senders().get(sender)
        answers_200 = sender in _REFUSES_WITH_200
        said = (response.is_success and (not model or response.request.method == "POST")
                and "text/html" not in response.headers.get("content-type", ""))     # a page, not the service
        if not rows or not said and response.status_code not in (400, 401, 422):
            return
        text = ""
        if not said or answers_200:
            from agents.core.llm.key_pools import first_part

            text = await first_part(response)
        await asyncio.to_thread(_observe, rows, response, text)
    except Exception as exc:  # noqa: BLE001 — whoever asked still gets the answer
        logger.warning("an answer to %s could not be read for its key (type=%s)", sender, type(exc).__name__)


def _observe(rows: list[tuple[Credential, str]], response: httpx.Response, text: str) -> None:
    from agents.core.security.secret_sources import outgoing

    request = response.request
    accepted = response.is_success and not _refused_with_200(text)
    parts = [str(request.url).encode(), *(value for _name, value in request.headers.raw)]
    with contextlib.suppress(httpx.RequestNotRead):         # a streamed upload: its key is in the headers
        parts.append(request.content if len(request.content) <= _BODY else b"")
    for row, name in rows:
        value = _in_use(name)
        if len(value) < _SHORTEST or outgoing.carried(parts, {value: name}) is None:
            continue
        if accepted:
            _note(row, name, value, WORKING, ends_at=_named_end(row, response.headers))
        elif refused := _refusal(row, name, response.status_code, text):
            _note(row, name, value, refused, plain=refused != REFUSED)


def record(service: str, value: str, verdict: str, text: str = "") -> None:
    """What a check of its own found about the key *value* of *service*: ``ok`` and ``auth_failed``
    of ``key_checks``, with the answer's *text*. Any other verdict says nothing about the key."""
    if verdict not in ("ok", "auth_failed") or len(value) < _SHORTEST:
        return
    try:
        for row, name in {(row, name) for rows in _senders().values() for row, name in rows if row.service == service}:
            if _in_use(name) == value:
                state = WORKING if verdict == "ok" else _how_it_ended(text)
                _note(row, name, value, state, plain=state != REFUSED)
    except Exception as exc:  # noqa: BLE001 — the check's own answer stands
        logger.warning("a check of %s could not be noted (type=%s)", service, type(exc).__name__)


def _refusal(row: Credential, name: str, status: int, text: str) -> str:
    """The state a refusal means for *name*, or "" when it is about something else: the request,
    a limit, a permission, or another credential that went along."""
    from agents.core.llm.key_checks import SERVICE_CHECKS, may_not_list, names_a_bad_key

    said = _json(text)
    if status < 300:                                    # Linear: an error in a 200
        return _how_it_ended(text) if "AUTHENTICATION_ERROR" in text else ""
    if row.service == "trello" and name.endswith("api_key") != ("invalid key" in text.lower()):
        return ""                                       # it takes two, and says which one is wrong
    error = said.get("error") if isinstance(said, dict) else None
    of_the_app = name.lower().endswith(("client_id", "client_secret"))
    if error == "invalid_client":                       # RFC 6749, 5.2
        return REFUSED if of_the_app else ""
    if error == "invalid_grant":
        return REFUSED if name.lower().endswith("refresh_token") else ""
    check = SERVICE_CHECKS.get(row.service)
    if check is not None and check.refusal:             # it answers so for an empty quota too
        return _how_it_ended(text) if check.refusal in text else ""
    if status == 401 and not may_not_list(status, text.encode()):
        return _how_it_ended(text)
    if status == 400 and (names_a_bad_key(httpx.Response(400, text=text))
                          or row.id == "plugin.meta-ads" and isinstance(error, dict) and error.get("code") == 190):
        return _how_it_ended(text)
    return ""


#: GraphQL: a refusal arrives as a 200 with ``errors`` in it.
_REFUSES_WITH_200 = frozenset({"writeback_linear"})


def _refused_with_200(text: str) -> bool:
    said = _json(text)
    return isinstance(said, dict) and bool(said.get("errors"))


#: "invalid or expired", "expired, revoked", "check that it has not expired": the service does not say which.
_ONE_OF_SEVERAL = re.compile(r"(?<![a-z])or(?![a-z])|/|\bnot\s+(?:been\s+)?(?:expired|revoked)|\b(?:may|might)\s+(?:have|be)\b"
                             r"|,\s*(?:\w+\s+)?(?:expired|revoked|invalid|disabled|deleted)|(?:expired|revoked),", re.IGNORECASE)


def _how_it_ended(text: str) -> str:
    """``expired`` or ``revoked`` when a sentence of the answer says that and nothing else."""
    for sentence in _strings(_json(text)):
        ended = {word for word in (EXPIRED, REVOKED) if word in sentence.lower()}
        if len(ended) == 1 and not _ONE_OF_SEVERAL.search(sentence):
            return ended.pop()
    return REFUSED


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _strings(said: Any, depth: int = 0) -> list[str]:
    if isinstance(said, str):
        return [said[:500]]
    if depth > 6 or not isinstance(said, (dict, list)):
        return []
    return [text for item in (said.values() if isinstance(said, dict) else said) for text in _strings(item, depth + 1)]


def _named_end(row: Credential, headers: httpx.Headers) -> float:
    """When the key ends, as GitHub writes it on each answer ("2026-01-31 12:00:00 UTC")."""
    text = headers.get("github-authentication-token-expiration", "") if row.service == "github" else ""
    try:
        ends = datetime.strptime(text.replace("UTC", "+0000"), "%Y-%m-%d %H:%M:%S %z").timestamp()
    except ValueError:
        return 0.0
    return ends if 0 < ends < _LAST_DATE else 0.0


# ── the state ────────────────────────────────────────────────────────────────

def value_of(name: str) -> str:
    """The value the hub uses for *name* (as ``credential_catalog`` writes names) now. One that is
    stored and cannot be opened raises."""
    if name.startswith(NAMED):
        return _named_value(name.removeprefix(NAMED))
    if "." in name:
        from agents.core import settings_db

        value = settings_db.get_value(*name.split(".", 1), "")
        if not value and settings_db.stored_text(*name.split(".", 1)).startswith(settings_db._ENC_PREFIX):
            raise ValueError("the stored value does not open")
        return value.strip() if isinstance(value, str) else ""
    from agents.core.env_config import env_str

    return (env_str(name) or "").strip()


def _named_value(name: str) -> str:
    """A credential the owner stored by name. One mapped to a source outside Nerva is not asked for."""
    from agents.core import integration_keys

    if not _sealed(name) or _outside(name):
        return ""
    return (integration_keys._store().get(name) or "").strip()


def _in_use(name: str) -> str:
    """:func:`value_of`, or "" when what is stored does not open."""
    try:
        return value_of(name)
    except Exception as exc:  # noqa: BLE001 — a value nobody can read was not in the request either
        logger.info("what is saved for %s does not open (type=%s)", name, type(exc).__name__)
        return ""


def _outside(name: str) -> bool:
    from agents.core.app_state import get_orch

    sources = getattr(getattr(get_orch(), "secret_broker", None), "sources", None)
    return bool(sources is not None and sources.claims(name))


def _place(name: str) -> tuple[str, str | None, str]:
    """``(value, source, state)`` of *name* in this hub; the state is "" for a value to judge."""
    from agents.core import integration_keys
    from agents.core.security.secret_sources.leases import LEASES

    try:
        value = value_of(name)
        if name.startswith(NAMED):
            return (value, _SOURCES["hub"], "") if value else (
                "", *((_SOURCES["external"], SET) if _outside(name.removeprefix(NAMED)) else (None, MISSING)))
        if "." in name:
            return (value, SETTINGS, "") if value else ("", None, MISSING)
        if value:
            return value, _SOURCES.get(integration_keys.status(name)["source"] or "", ""), ""
        if not LEASES.bound(name) and integration_keys.stored_copy(name):
            integration_keys._store().get(integration_keys.KEY_PREFIX + name)       # raises when it does not open
        return "", None, MISSING
    except Exception as exc:  # noqa: BLE001 — a wrong or lost key of the store
        logger.info("what is saved for %s does not open (type=%s)", name, type(exc).__name__)
        return "", SETTINGS if "." in name else _SOURCES["hub"], UNREADABLE


def shown(name: str) -> str:
    """*name* as the owner knows it."""
    from agents.core.owner_config import shown_name

    return name.removeprefix(NAMED) if name.startswith(NAMED) else name if "." in name else shown_name(name)


def _own_end(value: str) -> float:
    """The ``exp`` of a value that is a signed token (n8n's keys, a Codex sign-in), else 0."""
    parts = value.split(".")
    if len(parts) != 3 or len(value) > 16384:
        return 0.0
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, RecursionError):
        return 0.0
    ends = claims.get("exp") if isinstance(claims, dict) else None
    return float(ends) if isinstance(ends, (int, float)) and not isinstance(ends, bool) and 0 < ends < _LAST_DATE else 0.0


def judge(row: Credential, name: str, *, value: str = "", held: str = "", root: Path | None = None) -> dict:
    """The state of the *value* in use for *name*, or of the encrypted text *held* that a store has
    for it: ``{"state", "checked_at", "worked_at", "ends_at"}``. It reads; it asks nobody."""
    now, ends = _now(), _own_end(value)
    out = {"state": SET, "checked_at": None, "worked_at": None, "ends_at": ends or None}
    salt, seen = _read(root)
    record_ = seen.get(_key(row, name))
    if record_ is not None and hmac.compare_digest(*(
            (record_["mark"], _mark(salt, value)) if value else (record_["held"], _mark(salt, held)))):
        out = {"state": record_["state"], "checked_at": record_["at"], "worked_at": record_["worked_at"] or None,
               "ends_at": record_["ends_at"] or ends or None}
        if out["state"] == WORKING and _is_over(row, record_, now):
            out["state"] = EXPIRED
    if ends and ends <= now:
        out["state"] = EXPIRED
    return out


def worst(found: list[dict]) -> dict:
    """The one of several needed values that decides what they are worth together."""
    return min(found, key=lambda one: _ORDER.index(one["state"]))


def of_sign_in(state: str) -> str:
    """A state of ``plugins.oauth.connection_state`` in the words of this module."""
    return {"not_connected": MISSING, "connected": SET}.get(state, state)


def covers(row: Credential, data: dict | None) -> bool:
    """False for a Google sign-in made with the box of *row*'s service left unticked."""
    from agents.core.plugins.oauth import google_grants

    service = {"account.gmail": "gmail", "account.google-calendar": "calendar"}.get(row.id)
    return not service or not data or google_grants(data, service)


def _signed_in(row: Credential) -> str:
    from agents.core.plugins import oauth

    state = of_sign_in(oauth.connection_state(row.sign_in))
    return state if covers(row, oauth.load_token(row.sign_in)) else MISSING


def _pooled(row: Credential) -> bool:
    from agents.core.llm import provider_probe

    return bool(row.pool and provider_probe.configured_keys(provider_probe.get_profile(row.pool))[1])


def of(row: Credential) -> dict:
    """The row of one credential for a page: names, sources, the state and what to do. No value."""
    keys = []
    for name in row.names:
        value, source, state = _place(name)
        keys.append({"name": shown(name), "as": name, "source": source,
                     **({"state": state, "checked_at": None, "worked_at": None, "ends_at": None} if state else
                        judge(row, name, value=value))})
    used = (worst(keys) if row.every else
            next((key for key in keys if key["source"]), keys[0]))
    found = {field: used[field] for field in ("state", "checked_at", "worked_at", "ends_at", "source")}
    signed = False
    if row.sign_in and (found["state"] == MISSING or found["state"] in TROUBLE):
        here = _signed_in(row)
        if found["state"] == MISSING or here == SET:
            signed = here != MISSING
            found = {**dict.fromkeys(found), "state": here, "source": SIGN_IN if signed else None}
    if found["state"] == MISSING and _pooled(row):
        found.update(state=SET, source="a key pool")
    # A tool that needs two values is told about each one that is not good.
    at_fault = [key for key in keys if row.every and not signed and key["state"] == used["state"]] or [used]
    return {"id": row.id, "tool": row.title, "kind": row.kind, "tools": list(row.tools), "plugin": row.plugin or None,
            "affects": list(row.affects), "optional": bool(row.unset), **found,
            "keys": [{"name": key["name"], "source": key["source"], "state": key["state"]} for key in keys],
            "means": means(row, found, signed=signed), "next": " ".join(
                _next(row, found, key["as"], signed=signed) for key in at_fault)}


def means(row: Credential, found: dict, *, signed: bool = False) -> str:
    """What the state says, in one sentence."""
    state = found["state"]
    if state == MISSING:
        return f"Not set: {row.unset}." if row.unset else f"Not set, so this does not work: {'; '.join(row.affects)}."
    if state == SET:
        if signed:
            return "Signed in, and the provider has not ended it as far as this computer knows."
        return (f"Set. Whether the service takes it is not known here: {row.not_read}." if row.not_read else
                "Set. The service has not answered with it yet.")
    if state == EXPIRED:
        return ("It no longer works: a token like this one lasts an hour or two." if row.lives and not signed else
                "It has expired, so the service no longer takes it.")
    if state == REVOKED:
        if signed:
            return "The provider no longer accepts this sign-in: it was revoked there."
        return ("It worked before and the service refuses it now: it was revoked, deleted or replaced there."
                if found.get("worked_at") else "The service says that it was revoked.")
    if state == REFUSED:
        return "The service refuses it, and it never worked here: it is wrong or incomplete, or it had ended before."
    return ("What is saved cannot be opened." if state == UNREADABLE else "The service accepted it.")


def _next(row: Credential, found: dict, name: str, *, signed: bool = False) -> str:
    """The step that mends it, "" when there is nothing to do."""
    state = found["state"]
    if state in (SET, WORKING):
        return ""
    if row.sign_in and (signed or state == MISSING):
        return f"Connect {row.sign_in.capitalize()} in Connect, Integrations, Accounts you sign in to."
    if state == MISSING:
        return to_set(name, new=False)
    source, label = found["source"], shown(name)
    if source == _SOURCES["env"]:
        return (f"Put a new value for {label} where it is set now (the .env file, or the environment "
                "the hub starts in), then restart the hub.")
    if source == _SOURCES["managed"]:
        return f"Ask your administrator to replace {label}."
    if source == _SOURCES["external"]:
        return f"Replace {label} in the secret source it comes from."
    return to_set(name, new=True)


def to_set(name: str, *, new: bool) -> str:
    """How the owner sets *name*, by the way this hub takes it."""
    from agents.core.paths import profile_name

    what = f"a new value for {shown(name)}" if new else shown(name)
    if name.startswith(NAMED):
        return f"Save {what} in the console, Trust, Secrets, under exactly that name."
    way = _way(name)
    if way == "by hand":
        return f"Put {what} in the hub's .env file, then restart the hub."
    profile = profile_name()
    command = f"`nerva {f'-p {profile} ' if profile else ''}config set {shown(name)}`"
    where = f"in Connect, Integrations, or with {command}" if way == "panel" else f"with {command}"
    return f"Save {what} {where}{', then restart the hub' if way == 'restart' else ''}."


@lru_cache(maxsize=256)
def _way(name: str) -> str:
    """Where *name* is set in this build: ``panel``, ``now`` or ``restart`` for `nerva config set`, else ``by hand``."""
    from agents.core import owner_config

    if name in _panel_names():
        return "panel"
    try:
        return "restart" if owner_config.resolve(name).applies == owner_config.RESTART else "now"
    except owner_config.Refused:
        return "by hand"


@lru_cache(maxsize=1)
def _panel_names() -> frozenset[str]:
    from agents.core.integrations_catalog import managed_keys

    return managed_keys()


def listing() -> dict:
    """Every credential a tool needs, with its state. Asks no service and shows no value."""
    from agents.core import credential_catalog

    return {"tools": [of(row) for row in credential_catalog.tools()]}


def trouble(plugin_id: str) -> tuple[str, str] | None:
    """``(what is wrong, what to do)`` when a credential *plugin_id* uses is set and no good."""
    from agents.core import credential_catalog

    for row in credential_catalog.of_plugin(plugin_id):
        found = of(row)
        if found["state"] in TROUBLE:
            return f"{row.title} is {found['state']}. {found['means']}", found["next"]
    return None


def trouble_of(service_row: Credential) -> str:
    """The same for one service of the Integrations panel, as one sentence, or ""."""
    found = of(service_row)
    return f"{found['state']}. {found['means']}" if found["state"] in TROUBLE else ""


__all__ = ["EXPIRED", "MISSING", "REFUSED", "REVOKED", "SET", "TROUBLE", "UNREADABLE", "WORKING", "judge", "listing",
           "means", "of", "of_sign_in", "record", "to_set", "trouble", "trouble_of", "value_of", "watch", "worst"]
