"""H510 — a rebound DNS name reads only a bare verdict from the probes and opens no socket.

A page whose name was re-pointed at this box (DNS rebinding) talks to the hub from the
owner's own browser. Its requests arrive from loopback, so on a hub with no admin
credential they would be admitted as the owner; the ``Host`` header, which carries the
attacker's name, is the only tell. ``tests/test_host_header_guard.py`` proves the HTTP
guard on one route. This file proves, against the real app, the two places where that
guard does not decide alone:

* the probes a supervisor polls by any name: ``/healthz`` and ``/readyz`` answer an
  unlisted Host with the bare verdict and nothing else, ``/metrics`` refuses it, and no
  other route answers at all;
* the WebSocket upgrades, which ``@app.middleware("http")`` never sees: each refuses a
  rebound Host, and a page from another site, before the socket is accepted.

Every refusal is paired with the same request under an accepted Host, so it is shown to
come from the Host (or the Origin) and not from a surface that was switched off anyway.
"""
import asyncio
import json
import logging
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Request
from fastapi.responses import JSONResponse

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents import web  # noqa: E402
from agents.core import host_policy, profile_endpoint, safe_mode  # noqa: E402
from agents.core.kanban import dashboard_api  # noqa: E402
from agents.core.routers import hermes_runtime, kanban, ops, terminal  # noqa: E402
from agents.core.security import socket_tickets  # noqa: E402
from tests._route_introspect import (  # noqa: E402
    iter_effective_routes,
    iter_mounts,
    iter_websocket_routes,
)

REBOUND = "rebound.attacker.example"       # the attacker's name, re-pointed at this box
PORT = 8080
REBOUND_HOST = f"{REBOUND}:{PORT}"
OWN_HOST = f"localhost:{PORT}"
BROWSER_ON_THIS_BOX = ("127.0.0.1", 50000)  # the owner's own browser: a loopback peer
NETWORK_CLIENT = ("203.0.113.9", 50000)     # TEST-NET-3: never the owner by address
REFUSAL = {"error": "host not allowed", "code": 400}
OWNER_TOKEN = "synthetic-h510-owner-token"
PROFILE_HEADER = profile_endpoint.HEADER


class _NoTokens:
    """A token store that never held a credential: a direct loopback caller is the owner."""

    def verify(self, token):
        return None

    def env_revoked(self, scope):
        return False

    def list_tokens(self):
        return []


@pytest.fixture(autouse=True)
def auth_events(monkeypatch):
    """The posture rebinding is about, and a record of what each guard decided.

    No extra Host names, no admin credential (so loopback is admitted as the owner),
    no rate limit. Returns the ``(kind, tier, reason)`` of every authentication event.
    """
    for suffix in ("ALLOWED_HOSTS", "HOST", "METRICS_ALLOW_ANY_HOST", "ADMIN_TOKEN", "SAFE_MODE"):
        monkeypatch.delenv(f"JARVIS_{suffix}", raising=False)
        monkeypatch.delenv(f"NERVA_{suffix}", raising=False)
    store, events = _NoTokens(), []
    monkeypatch.setattr(host_policy, "_memo_key", None)
    monkeypatch.setattr(web, "_host_refusals", 0)
    monkeypatch.setattr(web, "RATE_LIMIT_PER_MIN", 0)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "")
    monkeypatch.setattr(web, "get_token_store", lambda: store)
    # Patched once here and assigned plainly afterwards: app.state keeps its values
    # outside __dict__, so monkeypatch can undo one write to it, not two.
    monkeypatch.setattr(web.app.state, "profile_run", None, raising=False)
    monkeypatch.setattr(web, "submit_auth_event", lambda kind, **fields: events.append(
        (str(kind), fields.get("tier"), fields.get("reason"))))
    return events


# ── driving the real app with exact headers and an exact socket peer ──────────────

def _wire(pairs):
    return [(name.lower().encode(), value.encode()) for name, value in pairs]


async def _exchange(method, path, headers, client):
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "headers": headers, "client": client, "server": ("127.0.0.1", PORT),
    }
    reply = {"status": None, "headers": {}, "body": b""}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            reply["status"] = message["status"]
            reply["headers"] = {k.decode().lower(): v.decode() for k, v in message.get("headers", [])}
        elif message["type"] == "http.response.body":
            reply["body"] += message.get("body", b"")

    await asyncio.wait_for(web.app(scope, receive, send), 10)
    text = reply["body"].decode()
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    return SimpleNamespace(status=reply["status"], headers=reply["headers"], text=text, json=parsed)


def _send(method, path, *, host, client=BROWSER_ON_THIS_BOX, extra=()):
    """One request; ``host=None`` sends no Host header at all."""
    headers = _wire(([] if host is None else [("host", host)]) + list(extra))
    return asyncio.run(_exchange(method, path, headers, client))


async def _offer(path, headers, subprotocols, client):
    scope = {
        "type": "websocket", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "scheme": "ws", "path": path, "raw_path": path.encode(),
        "query_string": b"", "root_path": "", "headers": headers, "client": client,
        "server": ("127.0.0.1", PORT), "subprotocols": list(subprotocols),
        "extensions": {"websocket.http.response": {}},
    }
    inbox, sent = [{"type": "websocket.connect"}], []

    async def receive():
        # The handshake, then the client goes away: an accepted socket ends at once.
        return inbox.pop(0) if inbox else {"type": "websocket.disconnect", "code": 1000}

    async def send(message):
        sent.append(message)

    await asyncio.wait_for(web.app(scope, receive, send), 10)
    return sent


def _upgrade(path, *, host, origin=None, extra=(), subprotocols=(), client=BROWSER_ON_THIS_BOX):
    """Offer one WebSocket upgrade; return every ASGI message the app sent back."""
    pairs = ([] if host is None else [("host", host)]) + ([] if origin is None else [("origin", origin)])
    return asyncio.run(_offer(path, _wire(pairs + list(extra)), subprotocols, client))


def _opened(sent):
    return bool(sent) and sent[0]["type"] == "websocket.accept"


def _assert_bare_refusal(sent):
    """Closed before it was ever accepted, with the generic policy code and no words."""
    assert [message["type"] for message in sent] == ["websocket.close"], sent
    assert sent[0]["code"] == 1008, sent
    assert not sent[0].get("reason"), sent
    assert set(sent[0]) <= {"type", "code", "reason"}, sent


# ── the probes ────────────────────────────────────────────────────────────────────

HUB_A = {"backend": "canary-backend-alpha", "agents": 3, "safe": False, "uptime": 5.0,
         "profile_run": "default"}
HUB_B = {"backend": "canary-backend-bravo", "agents": 11, "safe": True, "uptime": 86_400.0,
         "profile_run": "b" * 64}
# What a ready hub says to a name it does not answer to, per probe path.
REBOUND_ANSWER = {
    "/healthz": (200, {"status": "ok"}),
    "/readyz": (200, {"ready": True}),
    "/metrics": (400, REFUSAL),
}


def _hub(monkeypatch, *, backend, agents, safe, uptime, profile_run):
    """Put a distinctive hub behind the probes: every value here is something to hide."""
    llm = SimpleNamespace(name=backend, _local_available=True, probe_age_seconds=lambda: 2.0)
    monkeypatch.setattr(web, "orch", SimpleNamespace(
        agents={f"agent-{n}": object() for n in range(agents)}, channels={"web": object()},
        llm_router=llm))
    if safe:
        monkeypatch.setenv(safe_mode.ENV_NAME, "1")
    else:
        monkeypatch.delenv(safe_mode.ENV_NAME, raising=False)
    monkeypatch.setattr(ops, "_PROCESS_START", time.monotonic() - uptime)
    web.app.state.profile_run = profile_run   # undone by the autouse fixture


def test_a_rebound_name_gets_only_the_bare_verdict_from_each_probe(monkeypatch, caplog):
    assert set(REBOUND_ANSWER) == set(web._PROBE_PATHS), (
        "a probe path was added or removed: say here what a rebound name gets from it")
    _hub(monkeypatch, **HUB_B)
    with caplog.at_level(logging.DEBUG):
        for path, (status, body) in sorted(REBOUND_ANSWER.items()):
            got = _send("GET", path, host=REBOUND_HOST)
            assert (got.status, got.json) == (status, body), f"{path}: {got.status} {got.text}"
            assert PROFILE_HEADER.lower() not in got.headers, path
            assert REBOUND not in got.text and REBOUND not in repr(got.headers), path
    assert REBOUND not in caplog.text
    # The same three paths under this box's own name say what was held back above.
    health = _send("GET", "/healthz", host=OWN_HOST).json
    assert health["safe_mode"] is True and health["uptime_seconds"] >= HUB_B["uptime"]
    ready = _send("GET", "/readyz", host=OWN_HOST).json
    assert ready["llm"]["configured_backend"] == HUB_B["backend"]
    assert ready["checks"]["agents_loaded"] == HUB_B["agents"]
    assert ready["safe_mode"]["enabled"] is True
    metrics = _send("GET", "/metrics", host=OWN_HOST)
    assert metrics.status == 200 and "jarvis_http_requests_total" in metrics.text


@pytest.mark.parametrize("orch", [None, SimpleNamespace(agents={}, channels={})])
def test_a_rebound_name_is_not_told_why_the_hub_is_not_ready(orch, monkeypatch):
    monkeypatch.setattr(web, "orch", orch)
    rebound = _send("GET", "/readyz", host=REBOUND_HOST)
    assert (rebound.status, rebound.json) == (503, {"ready": False})
    own = _send("GET", "/readyz", host=OWN_HOST)
    assert own.status == 503 and own.json["reason"] in ("starting", "agents-not-loaded")
    # Liveness is not readiness: the process is up, and that is all /healthz says.
    health = _send("GET", "/healthz", host=REBOUND_HOST)
    assert (health.status, health.json) == (200, {"status": "ok"})


@pytest.mark.parametrize("path", sorted(web._HOST_EXEMPT_PROBES))
@pytest.mark.parametrize("profile_header", [None, "probe", "default", "b" * 64])
def test_a_rebound_probe_answer_does_not_change_with_the_hub_behind_it(
        path, profile_header, monkeypatch):
    """Two hubs that differ in everything a probe could give away (backend, agent count,
    safe mode, uptime, the profile that is running) answer a rebound name identically,
    with or without the profile header a page can add to a same-origin request."""
    extra = [] if profile_header is None else [(PROFILE_HEADER, profile_header)]
    rebound, own = [], []
    for hub in (HUB_A, HUB_B):
        _hub(monkeypatch, **hub)
        got = _send("GET", path, host=REBOUND_HOST, extra=extra)
        rebound.append((got.status, got.headers, got.text))
        own.append(_send("GET", path, host=OWN_HOST, extra=extra).text)
    assert rebound[0] == rebound[1]
    if profile_header is None:
        assert own[0] != own[1], "the two hubs must differ in what an accepted name is told"


def _probe_request(path, *, verdict, extra=()):
    """A probe request as a handler receives it. ``verdict`` is what the Host guard
    recorded on it (``True`` = unlisted name); ``None`` leaves it unrecorded."""
    request = Request({
        "type": "http", "method": "GET", "path": path, "raw_path": path.encode(),
        "query_string": b"", "root_path": "", "scheme": "http", "http_version": "1.1",
        "headers": _wire([("host", OWN_HOST), *extra]), "client": BROWSER_ON_THIS_BOX,
        "server": ("127.0.0.1", PORT), "app": web.app,
    })
    if verdict is not None:
        request.state.untrusted_host = verdict
    return request


def test_a_probe_request_that_no_guard_judged_is_answered_as_unverified(monkeypatch):
    """Fail closed: the bare answer does not rest on the Host guard having run first. A
    probe request with no verdict on it (the guard removed, or moved inside what reads
    it) is answered like one under an unlisted name, not like one under this box's own."""
    _hub(monkeypatch, **HUB_A)

    async def reached(request):
        return JSONResponse({"reached": True})

    def answers(verdict):
        matching = [(PROFILE_HEADER, HUB_A["profile_run"])]
        health = asyncio.run(ops.healthz(_probe_request("/healthz", verdict=verdict)))
        ready = asyncio.run(ops.readyz(_probe_request("/readyz", verdict=verdict)))
        match = asyncio.run(web._no_store_for_polling(
            _probe_request("/readyz", verdict=verdict, extra=matching), reached))
        return (json.loads(health.body), json.loads(ready.body),
                (match.status_code, json.loads(match.body)))

    bare = ({"status": "ok"}, {"ready": True}, (409, {"error": "profile_changed"}))
    assert answers(None) == bare
    assert answers(True) == bare
    health, ready, match = answers(False)
    assert health["safe_mode"] is False and health["uptime_seconds"] >= HUB_A["uptime"]
    assert ready["llm"]["configured_backend"] == HUB_A["backend"]
    assert match == (200, {"reached": True})


def _surface():
    """Every (method, path) the app routes, parameters filled in, and a file under each mount."""
    pairs = set()
    for route in iter_effective_routes(web.app):
        for method in sorted((getattr(route, "methods", None) or set()) - {"HEAD", "OPTIONS"}):
            pairs.add((method, re.sub(r"\{[^}]*\}", "x", route.path)))
    pairs.update(("GET", mount.path.rstrip("/") + "/x") for mount in iter_mounts(web.app))
    return sorted(pairs)


@pytest.mark.parametrize("metrics_opt_in, answering", [
    (False, {("GET", "/healthz"), ("GET", "/readyz")}),
    (True, {("GET", "/healthz"), ("GET", "/readyz"), ("GET", "/metrics")}),
])
def test_no_other_route_answers_a_rebound_name(metrics_opt_in, answering, monkeypatch):
    """The whole routed surface, each route under its own methods: a rebound name gets
    the one generic 400 everywhere but a GET of the health probes. The documented opt-in
    for a monitor that scrapes by an unlisted name widens that by /metrics and nothing else."""
    if metrics_opt_in:
        monkeypatch.setenv("JARVIS_METRICS_ALLOW_ANY_HOST", "1")
    surface = _surface()
    for known in (("GET", "/status"), ("POST", "/chat"), ("POST", "/api/kanban/command"),
                  ("POST", "/api/hermes/rpc"), ("GET", "/metrics"), ("GET", "/static/x")):
        assert known in surface, f"the route enumeration lost {known}"
    # The guard must be on before the sweep: a route that answers runs its handler.
    canary = _send("GET", "/status", host=REBOUND_HOST)
    assert (canary.status, canary.json) == (400, REFUSAL)

    async def sweep():
        headers = _wire([("host", REBOUND_HOST), ("origin", f"http://{REBOUND_HOST}")])
        return [(pair, await _exchange(*pair, headers, NETWORK_CLIENT)) for pair in surface]

    answered = {pair for pair, got in asyncio.run(sweep()) if (got.status, got.json) != (400, REFUSAL)}
    assert answered == answering


class _Runtime:
    """A ready Hermes runtime that counts every time something reaches it."""

    def __init__(self):
        self.reached = 0

    async def status(self):
        self.reached += 1
        return {"ready": True}

    async def start(self):
        self.reached += 1
        return {"ready": True}

    async def events(self):
        self.reached += 1
        await asyncio.Event().wait()
        yield {}   # pragma: no cover - never reached; makes this an async generator

    async def rpc(self, method, params):
        self.reached += 1
        return {}

    async def reply(self, frame):
        self.reached += 1


def test_an_owner_route_obeys_this_boxs_own_name_and_refuses_the_rebound_one(
        monkeypatch, auth_events):
    """The HTTP baseline the upgrades are held to: with no admin credential the browser
    on this box is the owner under the hub's own name, and nobody under the rebound one."""
    runtime = _Runtime()
    monkeypatch.setattr(hermes_runtime, "_service", lambda: runtime)
    own = _send("POST", "/api/hermes/start", host=OWN_HOST)
    assert own.status == 200 and runtime.reached == 1
    assert auth_events == [("auth_success", "admin", "local_bypass")]
    auth_events.clear()
    rebound = _send("POST", "/api/hermes/start", host=REBOUND_HOST,
                    extra=[("origin", f"http://{REBOUND_HOST}")])
    assert (rebound.status, rebound.json) == (400, REFUSAL)
    assert runtime.reached == 1 and auth_events == []


# ── the WebSocket upgrades ────────────────────────────────────────────────────────

def _live_runtime(monkeypatch):
    runtime = _Runtime()
    monkeypatch.setattr(hermes_runtime, "_service", lambda: runtime)
    return lambda: runtime.reached


def _live_kanban(monkeypatch):
    reached = []

    class Settings:
        widgets = None

        def get_setting(self, key, default=None):
            reached.append(key)
            return True if key == "llm.kanban" else default

    class Tail:
        def __init__(self, board):
            reached.append("tail")

        async def latest(self):
            return 0

        async def poll(self, cursor):
            return cursor, []

        async def shutdown(self):
            return None

    monkeypatch.setattr(kanban, "get_orch", Settings)
    monkeypatch.setattr(dashboard_api, "_EventTail", Tail)
    return lambda: len(reached)


def _live_terminal(monkeypatch):
    reached = []

    class Held:
        def get(self, session_id):
            raise terminal.TerminalRefused("not_found")

    def held():
        reached.append("terminals")
        return Held()

    monkeypatch.setattr(terminal, "_held", held)
    return lambda: len(reached)


# path -> (switch the surface behind it on and return a "times reached" counter,
#          the subprotocol a browser names next to its credential)
UPGRADES = {
    "/api/hermes/ws": (_live_runtime, hermes_runtime.PROTOCOL),
    "/api/kanban/events": (_live_kanban, "nerva-kanban"),
    "/api/terminal/sessions/{session_id}/ws": (_live_terminal, terminal.PROTOCOL),
}


def test_every_upgrade_route_is_proved_here():
    served = {route.path for route in iter_websocket_routes(web.app)}
    # H177: /chat/wire opens with a single-use ticket, not with a credential or the local bypass,
    # so the credential proofs below do not fit it. tests/test_h177_reconnect_replay.py holds it
    # to a rebound Host, a foreign Origin and every misuse of a ticket.
    assert served == {*UPGRADES, "/chat/wire"}, (
        "a WebSocket route was added or removed: the HTTP Host guard does not cover an "
        "upgrade, so add it to UPGRADES and it is held to every proof below")


@pytest.mark.parametrize("path", sorted(UPGRADES))
def test_upgrade_refuses_a_rebound_name_before_the_socket_opens(
        path, monkeypatch, auth_events, caplog):
    reached = UPGRADES[path][0](monkeypatch)
    # The browser on this box under the hub's own name: no credential, admitted as owner.
    assert _opened(_upgrade(path, host=OWN_HOST, origin=f"http://{OWN_HOST}"))
    assert ("auth_success", "admin", "local_bypass") in auth_events
    before = reached()
    auth_events.clear()
    # The same browser on the rebound page: its Origin matches its Host, as a browser sends it.
    with caplog.at_level(logging.DEBUG):
        _assert_bare_refusal(_upgrade(path, host=REBOUND_HOST, origin=f"http://{REBOUND_HOST}"))
    assert reached() == before, "a refused upgrade reached the surface behind the socket"
    assert auth_events == [], "a refused upgrade was recorded as an authentication"
    assert REBOUND not in caplog.text


@pytest.mark.parametrize("path", sorted(UPGRADES))
@pytest.mark.parametrize("host", [
    REBOUND, f"localhost.{REBOUND}", f"127.0.0.1.{REBOUND}:{PORT}", f"{REBOUND.upper()}.:{PORT}",
    f"{REBOUND}:{PORT}:{PORT}", "", None,
])
def test_upgrade_refuses_every_shape_of_a_name_this_box_does_not_answer_to(
        path, host, monkeypatch, auth_events):
    reached = UPGRADES[path][0](monkeypatch)
    origin = f"http://{host}" if host else None
    _assert_bare_refusal(_upgrade(path, host=host, origin=origin))
    assert reached() == 0 and auth_events == []


@pytest.mark.parametrize("path", sorted(UPGRADES))
def test_upgrade_refusal_is_the_same_whatever_credential_is_offered(
        path, monkeypatch, auth_events):
    """A rebound page cannot use the upgrade to tell a valid owner credential from a
    wrong one, and a refused upgrade is never recorded as the owner signing in."""
    setup, protocol = UPGRADES[path]
    reached = setup(monkeypatch)
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER_TOKEN)
    in_header = {"extra": [("x-admin-token", OWNER_TOKEN)]}
    ticket = socket_tickets.issue({"nerva-kanban": "kanban", terminal.PROTOCOL: terminal.SOCKET}.get(protocol, "hermes"), "owner",
                                  [(b"x-admin-token", OWNER_TOKEN.encode())])
    in_subprotocol = {"subprotocols": [protocol, f"nerva-ticket.{ticket}"]}
    offers = {
        "nothing": {},
        "a wrong credential": {"extra": [("x-admin-token", "synthetic-h510-wrong-token")]},
        "the owner credential in a header": in_header,
        "the owner's ticket in a subprotocol": in_subprotocol,
    }
    # Under the hub's own name the credential is what decides.
    own = {"host": OWN_HOST, "origin": f"http://{OWN_HOST}"}
    for offer in (in_header, in_subprotocol):
        sent = _upgrade(path, **own, **offer)
        assert _opened(sent) and OWNER_TOKEN not in repr(sent)
    _assert_bare_refusal(_upgrade(path, **own))
    before = reached()
    auth_events.clear()
    rebound = {"host": REBOUND_HOST, "origin": f"http://{REBOUND_HOST}"}
    answers = {name: _upgrade(path, **rebound, **offer) for name, offer in offers.items()}
    for name, sent in answers.items():
        _assert_bare_refusal(sent)
        assert sent == answers["nothing"], f"{name} changed the refusal"
    assert reached() == before
    assert not [event for event in auth_events if event[0] == "auth_success"], auth_events


@pytest.mark.parametrize("path", sorted(UPGRADES))
@pytest.mark.parametrize("origin", [
    f"https://{REBOUND}", f"http://{REBOUND_HOST}", "null", f"http://localhost:{PORT + 1}",
    f"https://{OWN_HOST}", f"http://owner@{OWN_HOST}", f"http://{OWN_HOST}/path",
])
def test_upgrade_refuses_a_page_from_another_site_under_the_hubs_own_name(
        path, origin, monkeypatch, auth_events):
    """Browsers do not apply the same-origin rule to WebSockets: any page may dial
    ``ws://localhost``. The Host is then genuine, so the Origin is what refuses it,
    with or without the owner's credential on the request."""
    reached = UPGRADES[path][0](monkeypatch)
    assert _opened(_upgrade(path, host=OWN_HOST, origin=f"http://{OWN_HOST}"))
    before = reached()
    auth_events.clear()
    refused = _upgrade(path, host=OWN_HOST, origin=origin)
    _assert_bare_refusal(refused)
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER_TOKEN)
    credential = [("x-admin-token", OWNER_TOKEN)]
    assert _upgrade(path, host=OWN_HOST, origin=origin, extra=credential) == refused
    assert reached() == before
    assert not [event for event in auth_events if event[0] == "auth_success"], auth_events
    # The credential is good: from the hub's own page it opens the socket.
    assert _opened(_upgrade(path, host=OWN_HOST, origin=f"http://{OWN_HOST}", extra=credential))


@pytest.mark.parametrize("path", sorted(web._PROBE_PATHS) + ["/", "/status", "/chat/stream", "/static/x"])
def test_an_upgrade_on_any_other_path_never_opens(path):
    """The probes are exempt from the HTTP Host check; that is not a socket to anything."""
    for host in (REBOUND_HOST, OWN_HOST):
        sent = _upgrade(path, host=host, origin=f"http://{host}")
        assert [message["type"] for message in sent] == ["websocket.close"], (path, host, sent)
        assert not sent[0].get("reason"), (path, host, sent)
