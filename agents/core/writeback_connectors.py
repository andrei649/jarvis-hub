"""writeback_connectors.py — 0.66 SaaS Connector Breadth (white-collar suite, pure builders).

Extends the H10.30 write-back family (`writeback.py`: Notion / GitHub / Google Calendar) with
the white-collar project/task suite: **Linear · Asana · Trello · Todoist · ClickUp · Google
Sheets · Microsoft 365 (Outlook draft)**. Same discipline:

* **pure request builders** — ``build_connector_request(target, action, fields, credentials)``
  maps a validated draft onto one concrete HTTP request (method/url/headers/json). No network
  here; the live call is the owner-gated executor step behind the approval queue.
* **host allowlist** — every URL is pinned to the provider's API host (SSRF guard).
* **secrets at execute-time** — builders take the resolved token; drafts carry only a
  ``{{secret:...}}`` handle (SecretBroker resolves it *behind* the approval, mirroring social/
  call brokers). Raw cookies/tokens never live in a draft.
* **validated catalog** — unknown target/action or missing required fields → refused at draft
  time with the reason, never guessed.

Offline-testable end to end; every builder is a deterministic function.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
from urllib.parse import quote, urlparse

from .security.secret_broker import SecretBroker

CONNECTOR_HOSTS = frozenset({
    "api.linear.app", "app.asana.com", "api.trello.com", "api.todoist.com",
    "api.clickup.com", "sheets.googleapis.com", "graph.microsoft.com", "api.github.com",
})

_STR_CAP = 2_000
_LONG_CAP = 20_000


def _assert_allowed_host(url: str) -> str:
    host = urlparse(url).hostname or ""
    if host not in CONNECTOR_HOSTS:
        raise ValueError(f"host not allowlisted: {host}")
    return url


def _s(v, cap: int = _STR_CAP) -> str:
    return str(v if v is not None else "").strip()[:cap]


def _required_present(spec: ConnectorAction, key: str, value) -> bool:
    if (spec.target, spec.action, key) == ("gsheets", "append_row", "values"):
        return isinstance(value, (list, tuple)) and bool(value)
    if (spec.target, spec.action, key) == ("m365", "create_draft", "to"):
        if isinstance(value, str):
            return bool(value.strip())
        return (
            isinstance(value, (list, tuple))
            and 0 < len(value) <= 100
            and all(
                isinstance(item, str) and item.strip()
                for item in islice(value, 100)
            )
        )
    return isinstance(value, str) and bool(value.strip())


def _sanitize_fields(spec: ConnectorAction, fields: dict) -> dict:
    clean: dict = {}
    long_fields = {"description", "notes", "desc", "body"}
    for key in (*spec.required, *spec.optional):
        if key not in fields:
            continue
        value = fields[key]
        if key == "values":
            clean[key] = [_s(item) for item in islice(value, 100)]
        elif key == "to" and isinstance(value, (list, tuple)):
            clean[key] = [_s(item) for item in islice(value, 100) if _s(item)]
        else:
            clean[key] = _s(value, _LONG_CAP if key in long_fields else _STR_CAP)
    return clean


@dataclass(frozen=True)
class ConnectorAction:
    target: str
    action: str
    required: tuple[str, ...]
    optional: tuple[str, ...] = ()
    label: str = ""


def sanitize_fields(spec: ConnectorAction, fields: dict) -> dict:
    """Public form of the draft sanitizer (used by the write-back broker)."""
    return _sanitize_fields(spec, fields if isinstance(fields, dict) else {})


CATALOG: dict[tuple[str, str], ConnectorAction] = {}


def _reg(target: str, action: str, required, optional=(), label: str = "") -> None:
    CATALOG[(target, action)] = ConnectorAction(target, action, tuple(required),
                                                tuple(optional), label or f"{target}.{action}")


_reg("linear", "create_issue", ("team_id", "title"), ("description",), "Linear: create issue")
_reg("asana", "create_task", ("project_id", "name"), ("notes",), "Asana: create task")
_reg("trello", "create_card", ("list_id", "name"), ("desc",), "Trello: create card")
_reg("todoist", "create_task", ("content",), ("project_id", "due_string"), "Todoist: create task")
_reg("clickup", "create_task", ("list_id", "name"), ("description",), "ClickUp: create task")
_reg("gsheets", "append_row", ("spreadsheet_id", "range", "values"), (), "Sheets: append row")
_reg("m365", "create_draft", ("subject", "body", "to"), (), "Outlook: create mail draft")
_reg("github_pr", "create_draft_pr", ("repo", "title", "head", "base"), ("body",), "GitHub: create draft pull request")


# ── credentials (SecretBroker handles; values only at execute time) ──────────

import re as _re

_ACCOUNT_ID_RE = _re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_ROUTE_TOKEN_RE = _re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def valid_account_id(account_id: object) -> bool:
    return isinstance(account_id, str) and _ACCOUNT_ID_RE.fullmatch(account_id) is not None


def sanitize_return_to(return_to: object) -> dict[str, str] | None:
    if not isinstance(return_to, dict) or set(return_to) != {"client_id", "session_id"}:
        return None
    cid = return_to.get("client_id")
    sid = return_to.get("session_id")
    if (not isinstance(cid, str) or not isinstance(sid, str)
            or _ROUTE_TOKEN_RE.fullmatch(cid) is None
            or _ROUTE_TOKEN_RE.fullmatch(sid) is None):
        return None
    return {"client_id": cid, "session_id": sid}


def credential_names(target: str, account_id: str | None = None) -> dict[str, str]:
    """Which SecretBroker names a connector needs, keyed by the credential slot.

    Every connector needs ``token`` → ``<target>_token`` (or ``<target>_<account>_token``);
    Trello additionally needs ``api_key`` → ``trello_api_key`` (or ``trello_<account>_api_key``).
    Unknown targets or invalid account ids → empty dict.
    """
    target = str(target or "").lower()
    if not any(t == target for (t, _a) in CATALOG):
        return {}
    if account_id is not None:
        if not valid_account_id(account_id):
            return {}
        prefix = f"{target}_{account_id}"
    else:
        prefix = target
    names = {"token": f"{prefix}_token"}
    if target == "trello":
        names["api_key"] = f"{prefix}_api_key"
    return names


def credential_refs(target: str, account_id: str | None = None) -> dict[str, str]:
    """The ``{{secret:...}}`` handles a draft carries — never a value."""
    return {slot: SecretBroker.reference(name)
            for slot, name in credential_names(target, account_id=account_id).items()}


def resolve_credentials(target: str, secret_broker, *, account_id: str | None = None) -> dict[str, str]:
    """Resolve a connector's credentials through the SecretBroker at execute time.

    Called only from an approved executor step (``approved=True`` is the
    broker's just-in-time injection contract). Missing/blocked secrets resolve
    to ``""`` — the caller decides whether to refuse or defer; nothing is
    fabricated and nothing is logged.
    """
    out: dict[str, str] = {}
    for slot, ref in credential_refs(target, account_id=account_id).items():
        value = ""
        if secret_broker is not None:
            try:
                res = secret_broker.inject(ref, approved=True)
            except Exception:
                res = {"blocked": [ref]}
            if not res.get("blocked"):
                value = str(res.get("text") or "")
        out[slot] = value
    return out


def missing_required(spec: ConnectorAction, fields: dict) -> list[str]:
    """Required keys of *spec* that are absent or empty in *fields* (public helper)."""
    f = fields if isinstance(fields, dict) else {}
    return [key for key in spec.required if not _required_present(spec, key, f.get(key))]


def validate_draft(target: str, action: str, fields: dict) -> dict:
    """Validate a connector draft against the catalog. Returns ``{ok, reason?, spec?}``.

    Unknown target/action and missing required fields are refused with the exact reason —
    a draft is never silently 'fixed'.
    """
    spec = CATALOG.get((str(target), str(action)))
    if spec is None:
        return {"ok": False, "reason": f"unknown connector action: {target}.{action}"}
    missing = missing_required(spec, fields)
    if missing:
        return {"ok": False, "reason": f"missing required field(s): {', '.join(missing)}"}
    return {"ok": True, "spec": spec}


def draft_task_payload(target: str, action: str, fields: dict,
                       *, secret_handle: str | None = None,
                       account_id: str | None = None,
                       return_to: dict | None = None) -> dict:
    """Build a bounded ask-tier descriptor for the approval queue.

    This pure function does not enqueue or execute. It marks that state explicitly and
    carries only the target-specific SecretBroker reference. A caller-provided raw token
    or a reference for another connector is refused.
    """
    if account_id is not None and not valid_account_id(account_id):
        return {"ok": False, "reason": "invalid_account_id"}
    clean_return: dict[str, str] | None = None
    if return_to is not None:
        clean_return = sanitize_return_to(return_to)
        if clean_return is None:
            return {"ok": False, "reason": "invalid_return_to"}
    v = validate_draft(target, action, fields)
    if not v["ok"]:
        return {"ok": False, "reason": v["reason"]}
    refs = credential_refs(target, account_id=account_id)
    expected_ref = refs["token"]
    if secret_handle is not None and secret_handle != expected_ref:
        return {"ok": False, "reason": "invalid credential reference"}
    out = {
        "ok": True,
        "kind": f"connector.{target}.{action}",
        "target": target,
        "action": action,
        "fields": _sanitize_fields(v["spec"], fields),
        "credential_ref": expected_ref,
        "credential_refs": refs,
        "label": v["spec"].label,
        "risk_tier": 2,
        "autonomy_level": "ask",
        "requires_approval": True,
        "queued": False,
        "truncated_fields": [
            key for key in ("values", "to")
            if isinstance(fields.get(key), (list, tuple))
            and len(fields[key]) > 100
        ],
    }
    if account_id is not None:
        out["account_id"] = account_id
    if clean_return is not None:
        out["return_to"] = clean_return
    return out


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def build_connector_request(target: str, action: str, fields: dict, credentials: dict) -> dict:
    """Map a validated (target, action, fields) draft onto one concrete HTTP request.

    ``credentials`` carries the execute-time resolved secrets (``token``; Trello additionally
    ``api_key``). Every URL is allowlist-pinned. Raises ``ValueError`` on unknown actions,
    missing fields, or a non-allowlisted host — the executor treats that as a refused draft.
    """
    v = validate_draft(target, action, fields)
    if not v["ok"]:
        raise ValueError(v["reason"])
    f = fields or {}
    creds = credentials or {}
    token = str(creds.get("token") or "")

    if target == "linear":
        # GraphQL — one mutation, variables carry the sanitized fields.
        query = ("mutation IssueCreate($input: IssueCreateInput!) "
                 "{ issueCreate(input: $input) { success issue { id url } } }")
        variables = {"input": {"teamId": _s(f.get("team_id")), "title": _s(f.get("title")),
                               "description": _s(f.get("description"), _LONG_CAP)}}
        return {"method": "POST", "url": _assert_allowed_host("https://api.linear.app/graphql"),
                "headers": {"Authorization": token, "Content-Type": "application/json"},
                "json": {"query": query, "variables": variables}}

    if target == "asana":
        return {"method": "POST",
                "url": _assert_allowed_host("https://app.asana.com/api/1.0/tasks"),
                "headers": _bearer(token),
                "json": {"data": {"projects": [_s(f.get("project_id"))],
                                  "name": _s(f.get("name")),
                                  "notes": _s(f.get("notes"), _LONG_CAP)}}}

    if target == "trello":
        # Keep credentials out of the URL string so ordinary URL logging cannot expose them.
        return {"method": "POST",
                "url": _assert_allowed_host("https://api.trello.com/1/cards"),
                "params": {"idList": _s(f.get("list_id")),
                           "key": str(creds.get("api_key") or ""),
                           "token": token},
                "headers": {"Content-Type": "application/json"},
                "json": {"name": _s(f.get("name")),
                         "desc": _s(f.get("desc"), _LONG_CAP)}}


    if target == "todoist":
        body = {"content": _s(f.get("content"))}
        if f.get("project_id"):
            body["project_id"] = _s(f.get("project_id"))
        if f.get("due_string"):
            body["due_string"] = _s(f.get("due_string"))
        return {"method": "POST",
                "url": _assert_allowed_host("https://api.todoist.com/rest/v2/tasks"),
                "headers": _bearer(token), "json": body}

    if target == "clickup":
        lid = quote(_s(f.get("list_id")), safe="")
        return {"method": "POST",
                "url": _assert_allowed_host(f"https://api.clickup.com/api/v2/list/{lid}/task"),
                "headers": {"Authorization": token, "Content-Type": "application/json"},
                "json": {"name": _s(f.get("name")),
                         "description": _s(f.get("description"), _LONG_CAP)}}

    if target == "gsheets":
        sid = quote(_s(f.get("spreadsheet_id")), safe="")
        rng = quote(_s(f.get("range")), safe="")
        values = f.get("values") if isinstance(f.get("values"), (list, tuple)) else []
        row = [_s(v) for v in islice(values, 100)]
        return {"method": "POST",
                "url": _assert_allowed_host(
                    f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values/{rng}"
                    ":append?valueInputOption=RAW"),
                "headers": _bearer(token), "json": {"values": [row]},
                "truncated_fields": ["values"] if len(values) > 100 else []}

    if target == "m365":
        to = f.get("to")
        raw_addrs = to if isinstance(to, (list, tuple)) else [to]
        addrs = [_s(a) for a in islice(raw_addrs, 100) if _s(a)]
        return {"method": "POST",
                "url": _assert_allowed_host("https://graph.microsoft.com/v1.0/me/messages"),
                "headers": _bearer(token),
                "json": {"subject": _s(f.get("subject")),
                         "body": {"contentType": "text", "content": _s(f.get("body"), _LONG_CAP)},
                         "toRecipients": [{"emailAddress": {"address": a}} for a in addrs]}}

    if target == "github_pr":
        repo_raw = _s(f.get("repo"), 200)
        parts = repo_raw.split("/")
        if len(parts) != 2 or not all(parts) or any(".." in p for p in parts):
            raise ValueError("repo must be owner/name")
        owner_enc = quote(parts[0], safe="-_.")
        name_enc = quote(parts[1], safe="-_.")
        payload: dict = {
            "title": _s(f.get("title")),
            "head": _s(f.get("head"), 256),
            "base": _s(f.get("base"), 256),
            "draft": True,
        }
        if f.get("body"):
            payload["body"] = _s(f.get("body"), _LONG_CAP)
        return {
            "method": "POST",
            "url": _assert_allowed_host(f"https://api.github.com/repos/{owner_enc}/{name_enc}/pulls"),
            "headers": {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
            },
            "json": payload,
        }

    raise ValueError(f"unreachable target: {target}")   # catalog and builders kept in lockstep


def check_graphql_answer(body: object) -> None:
    """Linear answers a refused mutation with HTTP 200 and says so in ``errors``: that is a
    failed write, not a made one. Raises the :class:`ConnectorFailure` it stands for."""
    from .connector_failures import GraphQLRefusal

    if not isinstance(body, dict):
        return
    data = body.get("data")
    made = data.get("issueCreate") if isinstance(data, dict) else None
    if body.get("errors") or (isinstance(made, dict) and made.get("success") is False):
        raise GraphQLRefusal({"errors": body.get("errors")})


def catalog() -> list[dict]:
    """The inspectable connector catalog (for `/api/integrations`-style surfaces)."""
    return [{"target": s.target, "action": s.action, "label": s.label,
             "required": list(s.required), "optional": list(s.optional)}
            for s in CATALOG.values()]
