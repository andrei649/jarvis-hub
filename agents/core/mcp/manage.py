"""manage.py — what the owner's MCP screens and ``nerva mcp`` verbs stand on (H029, H150, H205).

* :func:`explain` — one connect failure in words, under a class that says who can fix it:
  ``auth`` (sign in or type the key again), ``configuration`` (the address, the command or a
  Nerva setting is wrong), ``outage`` (the settings may be right; the peer does not answer),
  ``incompatible`` (it answers, but not with an MCP revision or a listing Nerva can use) and
  ``stopped`` (the owner's own switch).
* :func:`output_tail` — the end of a local server's error output (or a remote one's refusal)
  with every value its connection was given, and every known key format, masked.
* :func:`probe` — connect a server that is not registered, list its tools, close it. Nothing
  is saved, offered to a model or called.
* :func:`secret_plan` — which secret names a server holds after an add or an edit.
* :func:`withdraw_shares` — end the guests' use of a server that is gone or points elsewhere.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from agents.core.env_config import names_secret
from agents.core.mcp.declared_env import MANAGED, why_held
from agents.core.mcp.declared_env import REASON as HELD
from agents.core.mcp.http_transport import (
    HTTP_CLIENT_FLAG,
    TRANSPORT_STDIO,
    TRANSPORT_STREAMABLE_HTTP,
)
from agents.core.secret_refs import HOLDS_THE_VALUE

AUTH, CONFIGURATION, OUTAGE = "auth", "configuration", "outage"
INCOMPATIBLE, STOPPED = "incompatible", "stopped"

_SIGN_IN = "Sign in to this server again."
_WAIT = "Your settings may be right. Try again later, or check the server itself."

#: reason (or the detail under it) → (class, what happened, what to do).
_WORDS: dict[str, tuple[str, str, str]] = {
    "unauthorized": (AUTH, "The server refused the sign-in or the key.", "Sign in again, or type the key again, then connect again."),
    "access_denied": (AUTH, "The server denied access.", "Check what this account or key may do, then connect again."),
    "oauth_required": (AUTH, "This server needs a sign-in.", "Sign in, then connect."),
    "reauth_required": (AUTH, "The sign-in expired and could not be renewed.", _SIGN_IN),
    "refresh_failed": (AUTH, "The sign-in could not be renewed.", "Try again; if it stays, sign in again."),
    "token_origin_mismatch": (AUTH, "The stored sign-in belongs to another address, so it was not sent.", _SIGN_IN),
    "secret_missing": (AUTH, "A key this server needs is not set.", "Edit the server and type the key."),
    "env_not_delivered": (CONFIGURATION, "It was not started: its saved entry declares variables that would not "
                          "reach it.", "Edit the server and type each one as a key, or remove it there."),
    "unsafe_command": (CONFIGURATION, "The command line holds a shell character or cannot be read.",
                       "Edit the command: a program and its arguments, no pipes or redirects. Put a path with a space or "
                       "an apostrophe in double quotes."),
    "missing_command": (CONFIGURATION, "No command is set.", "Edit the server and give its command."),
    "command_not_found": (CONFIGURATION, "The program is not installed on the hub, or its name is misspelled.",
                          "Check the command, or install the program on the hub's machine."),
    "command_not_executable": (CONFIGURATION, "The hub may not run this program.", "Check the file's permissions."),
    "cwd_missing": (CONFIGURATION, "The server's working folder does not exist.", "Create it or edit the server."),
    "spawn_failed": (CONFIGURATION, "The program could not be started.", "Check the command."),
    "refused_handshake": (CONFIGURATION, "The server started and refused the connection.",
                          "Read its message in the log and check its settings."),
    "bad_header": (CONFIGURATION, "A header holds a character that is not allowed.", "Edit the header or its key."),
    "bad_url": (CONFIGURATION, "The address is not usable.", "Edit the address."),
    "transport_disabled": (CONFIGURATION, "Remote MCP servers are switched off on this hub.",
                           f"Set {HTTP_CLIENT_FLAG}=1 on the hub and restart it."),
    "unsupported_transport": (CONFIGURATION, "Nerva does not speak this transport.",
                              "Use stdio or Streamable HTTP."),
    "config_refused": (CONFIGURATION, "The saved settings match a shape Nerva refuses to start.", "Edit the server."),
    "raw_credential_refused": (CONFIGURATION, "It was not started: it would hold a real key.",
                               "Bind the key to its service in security.credential_bindings (with base_env=; a key "
                               "written in the command must first move to a variable), or add the server to "
                               "security.raw_key_servers, then connect again."),
    "child_network_not_held": (CONFIGURATION, "It was not started: you restrict where Nerva may connect, and this "
                               "machine cannot hold a local server to that.",
                               "Add mcp: and the server's name to security.child_network_open, which lets it connect "
                               "anywhere, then connect again."),
    # H217: what a name means on Windows and under WSL (agents/core/host_programs.py).
    "windows_program_under_wsl": (CONFIGURATION, "The name of its program leads to a program of Windows, which cannot work here.",
                                  "Install the program in this Linux, then connect again."),
    "windows_program_not_held": (CONFIGURATION, "Its program is one of Windows, and you restrict where Nerva may connect: from this "
                                 "Linux it cannot be held to that.", "Use a program of this Linux."),
    "bash_not_installed": (CONFIGURATION, "It needs bash, and Git for Windows is not installed.",
                           "Install Git for Windows, then connect again."),
    "word_of_cmd_exe": (CONFIGURATION, "The command begins with a word of the Windows command line, not with a program.",
                        "Edit the command: a program and its arguments."),
    "unsafe_word_for_batch_file": (CONFIGURATION, "Its program is a Windows script (.cmd), and a word after it holds one of "
                                   "& | < > ^ % ! \", which that would read as a command.", "Leave the sign out of the command."),
    "tls_config": (CONFIGURATION, "The certificate files for this server cannot be used.",
                   "Check the CA bundle and client certificate paths."),
    "tls_untrusted": (CONFIGURATION, "The server's certificate is not trusted here.",
                      "Check the address, or give the server's CA bundle."),
    "egress_blocked": (CONFIGURATION, "Nerva's network rules do not allow this address.",
                       "Check the address and the website rules."),
    "not_json": (CONFIGURATION, "Something answers at this address, but it is not an MCP server.",
                 "Check the address; it usually ends in /mcp."),
    "not_mcp": (CONFIGURATION, "Something answers at this address, but not as an MCP server.",
                "Check the address; it usually ends in /mcp."),
    "unreachable": (OUTAGE, "Nothing accepts connections at this address.", _WAIT),
    "dns_failed": (OUTAGE, "The host name could not be found.",
                   "Check the network, and the spelling of the address."),
    "tls_failed": (OUTAGE, "The secure connection broke before it was ready.", _WAIT),
    "timeout": (OUTAGE, "The server did not answer in time.", _WAIT),
    "connect_timeout": (OUTAGE, "The server did not answer in time.", _WAIT),
    "no_answer": (OUTAGE, "The server started but did not answer in time.", _WAIT),
    "connection_lost": (OUTAGE, "The connection broke.", _WAIT),
    "transport_lost": (OUTAGE, "The connection to the server was lost.", _WAIT),
    "not_answering": (OUTAGE, "The server left several requests in a row without an answer, so Nerva disconnected it.",
                      _WAIT),
    "connect_cancelled": (OUTAGE, "The connect was stopped before it finished.", "Connect again."),
    "keepalive_failed": (OUTAGE, "The server stopped answering.", _WAIT),
    "session_expired": (OUTAGE, "The server ended the session, as after a restart.", "Connect again."),
    "circuit_open": (OUTAGE, "The last connections failed, so Nerva is waiting before the next.", _WAIT),
    "unsupported_protocol_version": (INCOMPATIBLE, "The server speaks an MCP version Nerva does not support.",
                                     "Update the server."),
    "reply_too_large": (INCOMPATIBLE, "The server's reply is larger than Nerva reads.", "Update the server."),
    "message_too_large": (INCOMPATIBLE, "The server's reply is larger than Nerva reads.", "Update the server."),
    "unsolicited_output": (INCOMPATIBLE, "The server wrote a flood of output nobody asked for.",
                           "Update the server, or check that its command starts an MCP server."),
    "listing": (INCOMPATIBLE, "The server's list of tools could not be read.", "Update the server."),
    "estop_engaged": (STOPPED, "The emergency stop is on.", "Release it, then connect."),
    "kill_switch_engaged": (STOPPED, "MCP is stopped by the kill switch.", "Release it, then connect."),
    "closed_by_owner": (STOPPED, "You disconnected the server while it was connecting.", "Connect again."),
    "not_connected": (STOPPED, "The server is not connected.", "Connect it first."),
}

#: Statuses a later attempt can answer differently: the endpoint is right, the peer is not up to it.
_BUSY = frozenset({408, 425, 429})


def _status_words(status: int) -> tuple[str, str, str]:
    if status in (401, 403, 407):
        return (AUTH, f"The server refused the sign-in or the key (HTTP {status}).",
                "Sign in again, or check what the key may do, then connect again.")
    if status in _BUSY or status >= 500:
        return OUTAGE, f"The server is there but cannot serve now (HTTP {status}).", _WAIT
    if 300 <= status < 400:
        return (CONFIGURATION, f"The address moved (HTTP {status}); Nerva does not follow it.",
                "Edit the address to the server's current one.")
    if status in (404, 405, 410):
        return (CONFIGURATION, f"There is no MCP endpoint at this address (HTTP {status}).",
                "Check the path; it usually ends in /mcp. The older HTTP+SSE transport is not supported.")
    return CONFIGURATION, f"The server refused the request (HTTP {status}).", "Check the address and the settings."


def _words(code: str) -> tuple[str, str, str] | None:
    head, _, tail = code.partition(":")
    if head == "http_status" and tail.isdigit():
        return _status_words(int(tail))
    if code == "listing:mcp_no_response":
        return _WORDS["timeout"]
    if head == "exited":
        return (CONFIGURATION, f"The program started and ended at once (exit code {tail}).",
                "Read its error output in the log and check the command and its settings.")
    return _WORDS.get(head)


def explain(reason: str | None, detail: str | None = None, *, unset: list[str] | None = None,
            held: list[dict[str, str]] | None = None) -> dict | None:
    """The failure *reason* (with the *detail* under it) as ``class``, ``message`` and ``fix``.
    The detail decides when the reason only says that a handshake or a listing failed.
    *unset* names this server's secrets that hold no value: a program that quits at once
    without them is missing its key, not its command. *held* names the variables its saved
    entry declares and why each did not reach it (H502)."""
    if not reason:
        return None
    if held and reason == HELD:
        shown = "; ".join(f"{row['name']}: {row['why']}" for row in held[:MAX_HELD_SHOWN])
        more = f"; and {len(held) - MAX_HELD_SHOWN} more" if len(held) > MAX_HELD_SHOWN else ""
        kind, message, fix = _WORDS[reason]
        if any(row["why"] == MANAGED for row in held):
            fix = _MANAGED_FIX
        return {"class": kind, "reason": reason, "message": f"{message} {shown}{more}.", "fix": fix}
    if detail and detail.startswith("exited") and unset:
        found = (AUTH, "The program ended at once, and a key it needs is not set.",
                 "Edit the server and type: " + ", ".join(unset))
    else:
        found = (_words(detail) if detail else None) or _words(reason) or (
            OUTAGE, "The server could not be connected.", _WAIT)
    return {"class": found[0], "reason": reason, **({"detail": detail} if detail else {}),
            "message": found[1], "fix": found[2]}


#: H502 — the variables of one failure named in its message; the rest are counted.
MAX_HELD_SHOWN = 5
_MANAGED_FIX = ("Have the administrator take it out of the managed configuration and put it in the hub's own "
                "environment, with its name in NERVA_MCP_STDIO_ALLOWED_ENV.")


def unset_secrets(srv: Any) -> list[str]:
    return [n for n in srv.secret_env if not srv.secret_value(n)]


#: Health states in which the last error is what stands between the owner and the server.
_FAILED = frozenset({"backoff", "circuit_open", "parked", "refused"})


def failure_of(srv: Any) -> dict | None:
    """What keeps *srv* down now, or None (connected, never tried, or put down by the owner)."""
    health = getattr(srv, "health", None)
    if getattr(health, "state", None) not in _FAILED:
        return None
    detail = getattr(health, "detail", None)
    unset = unset_secrets(srv) if (detail or "").startswith("exited") else None
    return explain(health.last_error, detail, unset=unset, held=why_held(srv))


def last_failure(srv: Any) -> dict | None:
    """The newest failure on record with its time (D08), also of a server that works again;
    None: nothing failed since the hub started. In memory only, like the log it is read from."""
    for row in reversed(list(srv.health.history)):
        if row["reason"]:
            return {**(explain(row["reason"], row["detail"] or None) or {}), "at": row["at"]}
    return None


# ── the server's own output, masked ──────────────────────────────────────────

MAX_OUTPUT_LINES = 40
MAX_OUTPUT_CHARS = 300
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


#: A shorter value is not masked: it would blank ordinary words.
MIN_MASKED = 4


def mask(text: str, given: Any) -> str:
    """*text* without the values in *given* (also one cut off where the text ends) and
    without any known key format."""
    from agents.core.security.log_redaction import scrub_credentials

    values = sorted((v for v in given if len(v) >= MIN_MASKED), key=len, reverse=True)
    for value in values:
        text = text.replace(value, "[REDACTED]")
    for value in values:
        cut = next((n for n in range(min(len(value) - 1, len(text)), MIN_MASKED - 1, -1)
                    if text.endswith(value[:n])), 0)
        if cut:
            text = text[:-cut] + "[REDACTED]"
            break
    return scrub_credentials(text)


def output_tail(srv: Any) -> list[str]:
    """The last lines the server wrote about itself, without the values this connection was
    given, whether or not the store still holds them."""
    from agents.core.mcp.client import STDERR_TAIL_BYTES

    output = srv.output                 # one connection's text and values, read together
    raw = output.tail
    if len(raw) >= STDERR_TAIL_BYTES:
        # The cut may fall inside a key, and half a key matches nothing: drop that line.
        raw = raw.partition(b"\n")[2]
    text = _CONTROL.sub("", _ANSI.sub("", raw.decode("utf-8", "replace")))
    lines = [line for line in mask(text, output.given).splitlines() if line.strip()]
    return [line[:MAX_OUTPUT_CHARS] for line in lines[-MAX_OUTPUT_LINES:]]


def server_log(srv: Any) -> dict:
    """One server's failures, newest last: connection events, refused calls, its own output."""
    events = [{**row, **({"failure": explain(row["reason"], row["detail"] or None)} if row["reason"] else {})}
              for row in list(srv.health.history)]
    return {"server": srv.name, "state": srv.health.state, "failure": failure_of(srv), "events": events,
            "calls": [dict(row) for row in srv.audit_events[-50:]], "output": output_tail(srv)}


# ── a test connection ────────────────────────────────────────────────────────

MAX_PROBES = 2
_probing = 0


async def probe(srv: Any, *, stop: str | None = None, host: Any = None) -> dict | None:
    """Connect *srv*, list its tools, close it; None while :data:`MAX_PROBES` others run.
    *srv* is not registered. Of the hub's *host* it gets the credential boundary (H493) and
    nothing it could ask Nerva for."""
    global _probing
    if _probing >= MAX_PROBES:
        return None
    _probing += 1
    started = time.monotonic()
    srv.host = host.for_test() if host is not None else None
    # The whole list is shown; the owner's filter only marks what would be offered.
    allow, deny, selected = srv.tools_allow, srv.tools_deny, srv.tools_selected
    try:
        ok = False
        reason = stop
        if not stop:
            srv.tools_allow, srv.tools_deny, srv.tools_selected = None, [], None
            ok = bool(await srv.connect())
            reason = srv.last_error
        srv.tools_allow, srv.tools_deny, srv.tools_selected = allow, deny, selected
        unset = unset_secrets(srv)
        return {
            "ok": ok, "server": srv.name, "transport": srv.transport,
            "protocol_version": srv.protocol_version,
            "connect_ms": round((time.monotonic() - started) * 1000.0, 1) if ok else None,
            "tools_count": len(srv.tools),
            "tools": [{"name": t.name, "description": t.description[:300], "read_only": t.read_only,
                       "offered": srv.tool_visible(t.name) and not t.findings,
                       "findings": list(t.findings)} for t in srv.tools],
            "failure": None if ok else explain(reason or "connect_failed", srv.failure_detail, unset=unset,
                                               held=why_held(srv)),
            "output": [] if ok else output_tail(srv),
        }
    finally:
        _probing -= 1
        await asyncio.shield(srv.close())


# ── secrets of a server the owner types ──────────────────────────────────────

#: The one secret a hand-added remote server with ``auth: api_key`` has.
API_KEY = "API_KEY"
MAX_SECRETS = 32
MAX_SECRET_CHARS = 8192
_HEADER_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$")


class SecretPlanError(ValueError):
    """A secret name, value or header the owner sent that cannot be stored."""


def key_header(srv: Any) -> str | None:
    """The header a remote server's key travels in, or None."""
    return next(iter(srv.secret_headers), None) if srv.transport == TRANSPORT_STREAMABLE_HTTP else None


def secret_plan(transport: str, auth: str | None, given: dict | None, header: str | None = None, *,
                env_names: list[str] | None = None, headers: dict[str, str] | None = None,
                oauth: dict | None = None) -> tuple[list[str], dict[str, str], dict[str, str], list[str]]:
    """``(secret_env, secret_headers, values to store, names to delete)``.

    A local server gets each named secret in its environment; a remote one with ``api_key``
    gets it in one header. A null value removes the secret. *env_names*, *headers* and
    *oauth* are what the server holds now."""
    from agents.core.mcp.catalog import ENV_NAME_RE, _write_refused, secret_refs
    from agents.core.mcp.http_transport import _RESERVED_HEADERS

    given = dict(given or {})
    for name, value in given.items():
        if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > MAX_SECRET_CHARS
                                  or any(c in value for c in "\r\n\x00")):
            raise SecretPlanError(f"{name[:64]} needs a value on one line, or null to remove it")
        if names_secret(value):                                  # H272
            raise SecretPlanError(f"{name[:64]}: {HOLDS_THE_VALUE}")
    store = {n: v.strip() for n, v in given.items() if v is not None}
    drop = [n for n, v in given.items() if v is None]
    if transport == TRANSPORT_STDIO:
        if header:
            raise SecretPlanError("a key header is for a remote server")
        for name in store:
            if not ENV_NAME_RE.match(name) or _write_refused(name):
                raise SecretPlanError(f"{name[:64]} may not be set for a server")
        names = [n for n in dict.fromkeys([*(env_names or []), *store]) if n not in drop]
        if len(names) > MAX_SECRETS:
            raise SecretPlanError(f"at most {MAX_SECRETS} secrets for one server")
        return names, {}, store, drop
    templates = dict(headers or {}) if auth == "api_key" else {}
    if header and auth != "api_key":
        raise SecretPlanError("a key header needs auth: api_key")
    if auth == "api_key" and (header or not templates):
        name = header or "Authorization"
        if not _HEADER_RE.match(name) or name.lower() in _RESERVED_HEADERS:
            raise SecretPlanError("that header name cannot carry a key")
        held = next(iter(secret_refs(templates)), API_KEY)
        ref = "${" + held + "}"
        templates = {name: f"Bearer {ref}" if name.lower() == "authorization" else ref}
    declared = {*secret_refs(templates), *secret_refs(oauth)}
    unknown = sorted(set(given) - declared)
    if unknown:
        raise SecretPlanError(f"this server has no secret named {', '.join(n[:64] for n in unknown)}"
                              + (f"; it has {', '.join(sorted(declared))}" if declared else ""))
    return [], templates, store, drop


def sends_in_clear(url: str | None) -> bool:
    """True for a plain-http address outside this machine and its private network: every
    hop on the way could read a key sent there."""
    from urllib.parse import urlsplit

    from agents.core.mcp.http_transport import _address_mode

    parts = urlsplit(str(url or "").strip())
    return parts.scheme.lower() == "http" and _address_mode(parts.hostname or "") == "public"


def target_of(srv: Any) -> tuple:
    """Who receives this server's secrets: the program that is started, or the web origin."""
    from agents.core.mcp.oauth_client import origin_of

    if srv.transport == TRANSPORT_STREAMABLE_HTTP:
        return TRANSPORT_STREAMABLE_HTTP, origin_of(srv.url or "")
    return srv.transport, srv.command, srv.cwd


def leaves_sign_in(old: Any, new: Any) -> bool:
    """True when an edit gives a remote server another way in than the OAuth sign-in it may
    hold. Left stored, the token would be sent in the new key's place."""
    return old.transport == TRANSPORT_STREAMABLE_HTTP and new.auth != old.auth and new.auth != "oauth"


def withdraw_shares(name: str, *, audit: Any = None) -> int:
    """H496 — end every guest's use of the MCP server *name*."""
    from agents.core.security import credential_scope as scope

    removed = 0
    for row in scope.list_shares():
        kind, shared, guest = scope.parse_grant(row["integration"])
        if (kind, shared) == (scope.KIND_MCP, name):
            removed += bool(scope.unshare(kind, shared, guest=guest, audit=audit)["changed"])
    return removed
