"""One fixed operation on another running profile of this installation, for the local owner.

The other profile's hub decides: it gets its own owner key when the owner typed one, and
applies its own approvals and audit. This hub's key, cookie and headers are never sent.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from http.client import HTTPException
from pathlib import Path
from urllib.parse import quote, urlencode

from agents.core import local_profiles
from agents.core import profile_endpoint as endpoint
from agents.core.paths import PROFILE_ENV

#: Seconds for one operation, from the identity check to the last byte of the answer.
DEADLINE = 15.0
MAX_ANSWER = 4 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_KEY = re.compile(r"[\x21-\x7e]{1,512}\Z")

#: What the Profiles screen can do: (method, path on the other hub, fields it takes).
READS = {"jobs": "/api/jobs", "skills": "/skills", "sessions": "/sessions/page"}
CHANGES: dict[tuple[str, str], tuple[str, str, frozenset[str]]] = {
    ("jobs", "pause"): ("POST", "/api/jobs/{id}/pause", frozenset({"id"})),
    ("jobs", "resume"): ("POST", "/api/jobs/{id}/resume", frozenset({"id"})),
    ("jobs", "run"): ("POST", "/api/jobs/{id}/run", frozenset({"id", "request"})),
    ("jobs", "delete"): ("DELETE", "/api/jobs/{id}", frozenset({"id"})),
    ("skills", "switch"): ("POST", "/api/skills/switch", frozenset({"skill", "enabled"})),
    ("sessions", "archive"): ("POST", "/sessions/{id}/archive", frozenset({"id"})),
    ("sessions", "unarchive"): ("POST", "/sessions/{id}/unarchive", frozenset({"id"})),
    ("sessions", "rename"): ("PATCH", "/sessions/{id}/title", frozenset({"id", "title"})),
}


class RelayRefused(Exception):
    """Nothing usable came back. ``status`` and ``code`` are this hub's own answer."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


def _unavailable(message: str) -> RelayRefused:
    return RelayRefused(503, "profile_unavailable", message)


def check_key(key: str | None) -> str | None:
    if key and not _KEY.match(key):
        raise RelayRefused(422, "invalid_key", "an owner key is 1 to 512 printable characters without spaces")
    return key or None


def key_headers(takes: str | None, key: str) -> dict[str, str]:
    """*key* as the kind the other hub said it takes. Both kinds at once, or the wrong one, would
    leave a failed sign-in in that hub's audit log although the key is right."""
    names = {"owner": ("X-Admin-Token",), "user": ("X-User-Token",), "none": ()}
    # A hub started before it could say gets both, so its user key still works.
    return dict.fromkeys(names.get(takes or "", ("X-Admin-Token", "X-User-Token")), key)


def read_path(area: str, *, archived: bool = False, cursor: str | None = None) -> str:
    query = {}
    if area == "sessions":
        query = {"archived": "true" if archived else "false", **({"cursor": cursor} if cursor else {})}
    return READS[area] + (f"?{urlencode(query)}" if query else "")


def change(area: str, action: str, fields: Mapping[str, object]) -> tuple[str, str, dict | None, dict[str, str]]:
    """``(method, path, body, headers)`` for one listed change, or a refusal."""
    found = CHANGES.get((area, action))
    if found is None:
        raise RelayRefused(404, "unknown_operation", f"{area} has no operation named {action}")
    method, path, takes = found
    if set(fields) != takes:
        raise RelayRefused(422, "invalid_fields", f"{area}/{action} takes exactly: {', '.join(sorted(takes))}")
    for name in ("id", "request"):
        if name in fields and not _ID.match(str(fields[name])):
            raise RelayRefused(422, "invalid_fields", f"{name} is 1 to 128 letters, digits, - or _")
    body = {k: v for k, v in fields.items() if k not in ("id", "request")} or None
    headers = {"Idempotency-Key": str(fields["request"])} if "request" in fields else {}
    return method, path.replace("{id}", quote(str(fields.get("id", "")), safe="")), body, headers


def _locate(environ: Mapping[str, str], installation: str, name: str) -> tuple[str, int, str]:
    """``(host name, port, run identity)`` recorded by the profile's hub. The browser supplies a name only."""
    row = next((r for r in local_profiles.list_profiles(environ)["profiles"] if r["name"] == name), None)
    if row is None:
        raise RelayRefused(404, "unknown_profile", "no such profile in this installation")
    env = {**environ, PROFILE_ENV: name}
    try:
        port, run = endpoint.read(env)
    except (OSError, RuntimeError, ValueError):
        raise RelayRefused(503, "profile_not_running", f"{name} has no running hub") from None
    return endpoint.browser_host(Path(row["data_root"]), installation), port, "default" if name == "default" else run


def call(environ: Mapping[str, str], installation: str, name: str, method: str, path: str, *,
         body: dict | None = None, headers: Mapping[str, str] | None = None,
         key: str | None = None) -> tuple[int, dict]:
    """Send one request to *name*'s hub and return its own status and JSON object."""
    host, port, run = _locate(environ, installation, name)
    deadline = time.monotonic() + DEADLINE
    base = {"Host": f"{host}:{port}", "Accept": "application/json"}
    silent, asked = f"{name} did not answer", False
    try:
        with endpoint.connected(port, DEADLINE, connect=5.0) as connection:
            connection.request("GET", "/healthz", headers={**base, endpoint.HEADER: "probe"})
            probe = connection.getresponse()
            if probe.status != 200 or probe.getheader(endpoint.HEADER) != run:
                raise _unavailable(f"another program or an older hub answers on the port of {name}")
            takes = probe.getheader(endpoint.KEY_HEADER)
            probe.read(MAX_ANSWER)           # another program's answer was not waited for
            # The key goes only to the process that just proved its identity: a connection that
            # ended is not opened again, so whoever took the port since cannot receive it.
            connection.auto_open = 0
            if connection.sock is None:
                raise _unavailable(f"{name} closed the connection")
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            connection.sock.settimeout(left)
            sent = {**base, **(headers or {}), endpoint.HEADER: run, **(key_headers(takes, key) if key else {})}
            raw = None
            if body is not None:
                raw = json.dumps(body).encode("utf-8")
                sent["Content-Type"] = "application/json"
            silent = f"{name} did not finish its answer"
            asked = True
            connection.request(method, path, body=raw, headers=sent)
            reply = connection.getresponse()
            data = _read(reply, deadline)
    except (OSError, HTTPException):
        if not asked or method == "GET":
            raise _unavailable(silent) from None
        raise RelayRefused(504, "outcome_unknown", f"{name} did not confirm the change. It may have happened: "
                                                   "refresh the list before you try again") from None
    try:
        value = json.loads(data) if len(data) <= MAX_ANSWER else None
    except ValueError:                       # not JSON, or not UTF-8
        value = None
    if not isinstance(value, dict):
        raise RelayRefused(502, "unreadable_answer", f"the answer of {name} was too large or not readable. "
                                                     "Refresh the list, or open the profile itself")
    return reply.status, value


def _read(reply, deadline: float) -> bytes:
    data = bytearray()
    while len(data) <= MAX_ANSWER:
        if time.monotonic() >= deadline:
            raise TimeoutError
        part = reply.read1(65536)
        if not part:
            # Ended before the length it announced, or cut off at the time limit.
            if reply.length or time.monotonic() >= deadline:
                raise HTTPException("incomplete answer")
            break
        data += part
    return bytes(data)
