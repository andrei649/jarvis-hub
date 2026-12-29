"""H512 — a wrong secret leaves a row, or is in the count of one, wherever the hub compares it.

The other H512 tests switch the per-address rate limit off. People run the hub with it on
(``JARVIS_RATE_LIMIT``, 120 a minute), and the limiter is itself a door: it compares the header
secrets and the owner cookie to decide who is exempt, and past the limit it answers 429 before
any guard runs. So everything here runs through the real app at the default limit:

* ``DOORS`` lists the places that compare a presented secret, each reached the way a caller
  reaches it. One wrong secret is a row; so is every further one, or it is in the ``repeated``
  count of a row, also after the limiter has started to answer for the door;
* a flood of wrong secrets, and a plain flood, are counted exactly;
* a guest who guesses the owner's secret behind a valid guest token is seen: each guess is one
  row, or one in a count, however many places compare it, and past the limit a wrong one is
  answered 429. The limit shuts nobody out: every secret is still compared, so the right one is
  let in after any number of wrong ones, and what keeps guessing hopeless is a long secret.
"""
import json
import secrets
import sys
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents import web  # noqa: E402
from agents.core import chat_wire  # noqa: E402
from agents.core.routers import browser_broker, hermes_runtime, mcp, security  # noqa: E402
from agents.core.security import auth_audit  # noqa: E402
from agents.core.security import browser_session as bs  # noqa: E402
from tests.support.workspace_fixtures import DEFAULT_PASSWORD, ws  # noqa: E402, F401
from tests.test_h509_network_signin_transport import (  # noqa: E402, F401
    LAN_HTTPS,
    LOOPBACK,
    OWNER,
    PHONE,
    _browser,
    _isolated,
    _login,
)
from tests.test_h512_every_signin_decision import (  # noqa: E402, F401
    CANARY,
    WS,
    _bytes,
    _ws_login,
    company,
    trail,
)
from tests.test_route_auth_matrix import (  # noqa: E402
    IN_HANDLER_GUARD_SITES,
    IN_HANDLER_GUARDED,
    IN_HANDLER_STEP_UP,
    WS_GUARDED_IN_HANDLER,
)
from tests.test_route_inhandler_guards import (  # noqa: E402
    STEP_UP_PROBES,
    _McpServer,
    _openai_api,
    _Orch,
    _real_webhook_store,
    _real_widgets,
    _room_peer_target,
)

DEFAULT_LIMIT = 120
PHONE_IP = PHONE[0]
GUEST = "synthetic-h512-guest-token-" + "g" * 24
GUESTS = {"X-User-Token": GUEST}
OWNER_ROUTE, GUEST_ROUTE, OPEN_ROUTE = "/api/admin/retention", "/api/toolrpc/tools", "/api/auth/session"
RPC = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


@pytest.fixture(autouse=True)
def default_limit(_isolated, monkeypatch):  # noqa: F811
    """The limit people run with, and a guest credential beside the owner's."""
    monkeypatch.setattr(web, "RATE_LIMIT_PER_MIN", DEFAULT_LIMIT)
    monkeypatch.setattr(web, "USER_TOKEN", GUEST)
    web._rate_hits.clear()
    yield
    web._rate_hits.clear()


def test_the_limit_under_test_is_the_one_the_hub_starts_with():
    source = (repo_root / "agents" / "web.py").read_text(encoding="utf-8")
    assert f'RATE_LIMIT_PER_MIN = env_int("JARVIS_RATE_LIMIT", {DEFAULT_LIMIT}, minimum=0)' in source


def _spend_the_limit(client=PHONE_IP, *, left=0):
    """The address has used its minute, but for *left* more requests: past them, one that is not
    exempt gets 429."""
    web._rate_hits[client] = [time.time()] * (DEFAULT_LIMIT - left)


def _total(rows):
    return sum(1 + row.get("repeated", 0) for kind, row in rows if kind == "auth_failure")


def _settled(trail, client=PHONE_IP):  # noqa: F811
    """The rows once the minute is over and the counts are written."""
    trail.later()
    auth_audit.submit_auth_event("auth_failure", tier="user", reason="invalid", client="10.9.9.9")
    auth_audit.flush_pending()
    found = [(e.event_type.value, json.loads(e.content_preview)) for e in trail.audit.query(limit=2000)]
    return [(kind, row) for kind, row in reversed(found) if row.get("client") == client]


# ── every door ───────────────────────────────────────────────────────────────────────

def _phone():
    return _browser(LAN_HTTPS, app=web.app)


def _header(path, name="X-Admin-Token", method="get", extra=None):
    def setup(_rig):
        c = _phone()
        return lambda: getattr(c, method)(path, headers={**(extra or {}), name: CANARY})
    return setup


def _cookie(rig):
    """A cookie this hub never gave out, on an owner route."""
    c = _phone()
    c.cookies.set(bs.HOST_SESSION_COOKIE, CANARY[:43].ljust(43, "z"))
    return lambda: c.get(OWNER_ROUTE)


def _sign_in(_rig):
    c = _phone()
    return lambda: c.post("/api/auth/login", json={"secret": CANARY}, headers={"Origin": LAN_HTTPS.origin})


def _webhook(signed, name):
    def setup(rig):
        hook = _real_webhook_store(rig.monkeypatch, rig.tmp_path)[signed]
        c = _phone()
        return lambda: c.post(f"/api/webhooks/{hook['id']}", content=b"{}",
                              headers={"content-type": "application/json", name: CANARY})
    return setup


def _a2a(rig, path="/api/a2a/task"):
    from agents.core import a2a
    from agents.core.routers import a2a as a2a_router

    rig.monkeypatch.setenv("JARVIS_A2A_ENABLED", "1")
    rig.monkeypatch.setenv("JARVIS_A2A_HOST", "0.0.0.0")   # H563: the peer comes from another computer
    registry = a2a.A2ARegistry(rig.tmp_path / "a2a.json", identity_secret="h512-identity")  # nosec
    registry.add_peer("peer", secret="h512-peer", name="h512")  # nosec
    rig.monkeypatch.setattr(a2a_router, "_get_a2a_registry", lambda: registry)
    c = _phone()
    return lambda: c.post(path, json={"task": "x"},
                          headers={"x-a2a-peer": "peer", "x-signature-256": CANARY})


def _mcp(oauth):
    def setup(rig):
        from agents.core.mcp.oauth import MCPResourceServer

        rig.monkeypatch.setattr(mcp, "get_orch", lambda: _Orch(**{
            "mcp.server_enabled": True, "mcp.oauth_required": oauth}))
        rig.monkeypatch.setattr(web, "_mcp_rs", MCPResourceServer(secret="h512-rs"))  # nosec
        rig.monkeypatch.setattr(web, "_build_mcp_server", lambda: _McpServer())
        c = _phone()
        headers = {"Authorization": f"Bearer {CANARY}"} if oauth else {"X-User-Token": CANARY}
        return lambda: c.post("/api/mcp/server/rpc", json=RPC, headers=headers)
    return setup


def _oauth_post(_rig):
    c = _phone()
    return lambda: c.post("/api/oauth/callback", json={"code": "c", "state": f"spotify:{CANARY}"})


def _oauth_get(_rig):
    c = _phone()
    return lambda: c.get("/api/oauth/callback", params={"code": "c", "state": f"spotify:{CANARY}"})


def _oauth_mcp(rig):
    rig.monkeypatch.setenv("JARVIS_HOME", str(rig.tmp_path / "home"))
    c = _phone()
    return lambda: c.get("/api/oauth/mcp/callback", params={"code": "c", "state": CANARY})


def _oauth_chatgpt(rig):
    rig.monkeypatch.setenv("JARVIS_HOME", str(rig.tmp_path / "profile"))
    rig.monkeypatch.setenv("JARVIS_KEY_DIR", str(rig.tmp_path / "keys"))
    c = TestClient(web.app, base_url="http://127.0.0.1:46783", client=LOOPBACK)
    return lambda: c.get("/api/oauth/chatgpt/callback", params={"state": CANARY, "code": "c"})


def _mcp_relay(rig):
    """The owner pastes back a sign-in return this hub never started."""
    rig.monkeypatch.setenv("JARVIS_HOME", str(rig.tmp_path / "home"))
    orch = _Orch()
    orch.mcp = SimpleNamespace(servers={"probe": SimpleNamespace(transport="streamable-http")})
    rig.monkeypatch.setattr(mcp, "get_orch", lambda: orch)
    c = _phone()
    return lambda: c.post("/api/admin/mcp/probe/oauth/callback",
                          json={"code": "c", "state": CANARY, "binding": CANARY},
                          headers={"X-Admin-Token": OWNER, "Origin": LAN_HTTPS.origin})


def _widget(method, tail):
    def setup(rig):
        _real_widgets(rig.monkeypatch, rig.tmp_path)
        c = _phone()
        body = {"json": {"message": "hi"}} if method == "post" else {}
        return lambda: getattr(c, method)(f"/api/widget/{CANARY}{tail}", **body)
    return setup


def _screen(method, path, body=None):
    def setup(rig):
        from tests.test_route_inhandler_guards import _screens

        c = _phone()
        _screens(c, rig.monkeypatch, rig.tmp_path)
        sent = {"json": body} if body else {}
        return lambda: getattr(c, method)(path, headers={"X-Nerva-Screen": CANARY}, **sent)
    return setup


def _v1(method, path, body=None):
    def setup(rig):
        _openai_api(rig.monkeypatch, rig.tmp_path)
        c = _phone()
        kwargs = {"json": body} if body else {}
        return lambda: getattr(c, method)(path, headers={"Authorization": f"Bearer {CANARY}"}, **kwargs)
    return setup


def _peer_accept(rig):
    rp, _target, member, bundle = _room_peer_target(rig.monkeypatch, rig.tmp_path)
    c = _phone()

    def send():
        raw, headers, _nonce = member.build_request(
            rp.PATH_ACCEPT, {"v": 1, "invite_id": bundle["invite_id"], "member_hub": "b" * 32,
                             "member_key": member.public_key}, proof_key=rp.code_key("wrong"))
        return c.post(rp.PATH_ACCEPT, content=raw, headers=headers)
    return send


def _peer_grant(path, body):
    def setup(rig):
        _rp, _target, member, _bundle = _room_peer_target(rig.monkeypatch, rig.tmp_path)
        c = _phone()

        def send():
            raw, headers, _nonce = member.build_request(path, body, CANARY)
            return c.post(path, content=raw, headers=headers)
        return send
    return setup


def _broker(kind):
    def setup(rig):
        from agents.core.browser_broker import BrowserControlBroker

        broker = BrowserControlBroker()
        session = broker.register_controller(principal_id="owner", label="h512", capabilities=["navigate"])
        sid = session["session"]["session_id"]
        rig.monkeypatch.setattr(browser_broker, "require_component", lambda *a: (None, broker, None))
        c = _phone()
        base = "/api/browser/broker"
        upload = broker.mint_upload_ticket(sid, principal_id="owner")
        artifact = f"/artifacts/{upload['artifact_id']}"
        call = {
            "upload": ("put", f"{artifact}/upload", {"content": b"x"}, "x-artifact-ticket"),
            "download": ("get", f"{artifact}/download", {}, "x-artifact-ticket"),
            "heartbeat": ("post", f"/controller/{sid}/heartbeat", {}, "x-controller-token"),
            "poll": ("post", f"/controller/{sid}/poll", {"json": {}}, "x-controller-token"),
            "start": ("post", f"/controller/{sid}/commands/c1/start", {"json": {}}, "x-controller-token"),
            "result": ("post", f"/controller/{sid}/commands/c1/result", {"json": {}}, "x-controller-token"),
            "detach": ("post", f"/controller/{sid}/detach", {}, "x-controller-token"),
        }[kind]
        method, path, kwargs, name = call
        return lambda: getattr(c, method)(base + path, headers={**GUESTS, name: CANARY}, **kwargs)
    return setup


def _backup_ticket(_rig):
    c = _phone()
    return lambda: c.post("/api/backup/download", data={"ticket": CANARY[:43].ljust(43, "z")},
                          headers={"Origin": "null"})


def _capability(rig):
    from agents.core.security.capability import CapabilityBroker

    orch = SimpleNamespace(capabilities=CapabilityBroker(), kill_switch=SimpleNamespace(is_halted=lambda scope: False))
    rig.monkeypatch.setattr(security, "get_orch", lambda: orch)
    c = _phone()
    return lambda: c.get("/api/security/capabilities/check",
                         params={"token": CANARY, "capability": "read"})


def _capability_header(kind):
    """The capability a caller names for one act, judged when the Action Kernel is on."""
    def setup(rig):
        from tests import test_admin_kernel_wave, test_kg_kernel_wave

        rig.monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
        rig.monkeypatch.setattr(web, "orch", test_admin_kernel_wave._orch(rig.tmp_path) if kind == "owner"
                                else test_kg_kernel_wave._orch(rig.tmp_path)[0])
        c, header = _phone(), {"x-capability-token": CANARY}

        def send():
            answer = c.post("/api/security/capabilities/issue", json={"capabilities": ["x"]},
                            headers={**header, "X-Admin-Token": OWNER}) if kind == "owner" else \
                c.delete("/api/kg/entities/Probe", headers={**header, **GUESTS})
            assert answer.status_code == 403
        return send
    return setup


def _pairing_store(rig):
    from agents.core.channels.pairing import SenderPairing

    store = SenderPairing(rig.tmp_path / "pairing.json")
    store.set_code("right-code-512")
    return store


def _pairing(rig):
    from agents.core.routers import pairing as pairing_router

    store = _pairing_store(rig)
    rig.monkeypatch.setattr(pairing_router, "_get_sender_pairing", lambda: store)
    c = _phone()
    return lambda: c.post("/api/channels/pairing/request",
                          json={"channel": "telegram", "sender_id": "7", "code": CANARY})


def _pairing_link(rig):
    store = _pairing_store(rig)
    return lambda: store.redeem_deeplink(CANARY, "telegram", "7")


def _socket(path, protocol, secret=f"nerva-ticket.{CANARY}"):
    def setup(_rig):
        c = TestClient(web.app, base_url="http://127.0.0.1:8080", client=PHONE)

        def send():
            with (pytest.raises(WebSocketDisconnect) as closed, c.websocket_connect(
                    path, headers={"Host": "127.0.0.1:8080", "Origin": "http://127.0.0.1:8080"},
                    subprotocols=[protocol, secret])):
                pass
            assert closed.value.code == 1008
        return send
    return setup


def _workspace(path, body):
    def setup(rig):
        rig.request.getfixturevalue("company")
        c = _phone()
        return lambda: c.post(f"{WS}{path}", json=body, headers={"Origin": LAN_HTTPS.origin})
    return setup


def _workspace_cookie(rig):
    rig.request.getfixturevalue("company")
    c = _phone()
    c.cookies.set("nerva_ws_session", CANARY, path=WS)
    return lambda: c.get(f"{WS}/me")


def _workspace_csrf(rig):
    people = rig.request.getfixturevalue("company")
    c = _phone()
    assert _ws_login(c, people.admin.email).status_code == 200
    return lambda: c.post(f"{WS}/logout", headers={"Origin": LAN_HTTPS.origin, "X-CSRF-Token": CANARY})


def _workspace_sso(rig):
    """The company proxy's own secret, from a peer that is listed as that proxy."""
    rig.request.getfixturevalue("company")
    rig.monkeypatch.setenv("NERVA_WORKSPACE_SSO_HEADER", "X-Example-Email")
    rig.monkeypatch.setenv("NERVA_WORKSPACE_SSO_SECRET", "synthetic-proxy-key-" + "p" * 24)
    rig.monkeypatch.setenv("JARVIS_TRUSTED_PROXIES", PHONE_IP)
    c = _phone()
    return lambda: c.post(f"{WS}/login/sso", json={}, headers={
        "Origin": LAN_HTTPS.origin, "X-Example-Email": "ana@example.com", "X-Nerva-Proxy-Secret": CANARY})


def _workspace_password(rig):
    """The current password, asked again before it is changed."""
    people = rig.request.getfixturevalue("company")
    c = _phone()
    signed_in = _ws_login(c, people.admin.email)
    csrf = {"Origin": LAN_HTTPS.origin, "X-CSRF-Token": signed_in.json()["csrf_token"]}
    return lambda: c.post(f"{WS}/me/password", headers=csrf, json={
        "current_password": CANARY, "new_password": DEFAULT_PASSWORD + "-2"})


def _workspace_setup(rig):
    rig.request.getfixturevalue("ws")
    c = _phone()
    return lambda: c.post(f"{WS}/setup", headers={"Origin": LAN_HTTPS.origin}, json={
        "setup_code": CANARY, "org_name": "Example SRL", "name": "Ana", "email": "ana@example.com",
        "password": DEFAULT_PASSWORD, "locale": "ro"})


def _satellite(_rig):
    from agents.core.satellite_hub import SatelliteHub, SatellitePairing

    hub = SatelliteHub()
    hub.pair(SatellitePairing("kitchen", "kitchen", "a" * 64, PHONE_IP, "wyoming", time.time() + 600))
    return lambda: hub.authenticate(satellite_id="kitchen", credential=CANARY, nonce=secrets.token_hex(12),
                                    timestamp=time.time(), peer=PHONE_IP, transport="wyoming")


def _editor(rig):
    """An editor's session, renewed by a caller who does not hold its binding."""
    from agents.core.acp import sessions as acp_sessions

    record = acp_sessions.register(acp_sessions.new_session_id(), rig.tmp_path)
    rig.request.addfinalizer(lambda: acp_sessions._SESSIONS.pop(record.session_id, None))
    c = _phone()
    return lambda: c.post(f"/api/acp/sessions/{record.session_id}/lease",
                          headers={"X-Admin-Token": OWNER, "X-ACP-Holder": CANARY})


def _running_answer(rig):
    """The private key a page reads its running answer again with, sent by another page."""
    from agents.core import chat_reconnect
    from agents.core.turn_interrupts import TURN_ID_HEADER

    c = _phone()
    headers = {**GUESTS, TURN_ID_HEADER: "5" * 32, "x-nerva-reconnect": CANARY.encode().hex()[:64]}
    rig.monkeypatch.setattr(chat_reconnect, "_live", SimpleNamespace(
        get=lambda key: SimpleNamespace(revoked=False, identity=(key, b"of another page", False, False),
                                        retired=())))
    return lambda: c.post("/chat/stream/resume", headers=headers)


def _consent(rig):
    """The owner's approval is checked again just before it counts; the secret was rotated since."""
    from agents.core.routers import autonomy

    orch = object()
    rig.monkeypatch.setattr(autonomy, "get_orch", lambda: orch)

    def send():
        request = Request({"type": "http", "method": "POST", "path": "/", "query_string": b"",
                           "headers": [(b"x-admin-token", CANARY.encode())], "client": PHONE})
        assert autonomy._consent_admin_current(request, orch) is False
    return send


def _bridge(rig):
    import urllib.error
    import urllib.request

    from agents.core.hermes_runtime.bridge import AuthorizationBridge

    bridge = AuthorizationBridge(lambda *a, **k: {})
    bridge.start()
    rig.request.addfinalizer(bridge.stop)

    def send():
        ask = urllib.request.Request(bridge.url, data=b"{}", method="POST",
                                     headers={"X-Jarvis-Bridge-Token": CANARY})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with pytest.raises(urllib.error.HTTPError):
            opener.open(ask, timeout=5)
    return send


def _boundary(rig):
    """The loopback address where a local MCP server trades its token for the key it stands for."""
    import asyncio
    import threading
    import urllib.error
    import urllib.request

    from agents.core.security.boundary_gateway import BoundaryGateway
    from tests._credential_boundary_kit import NAME, boundary

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    rig.request.addfinalizer(lambda: loop.call_soon_threadsafe(loop.stop))
    gateway = BoundaryGateway()
    lease = boundary([f"{NAME} http://127.0.0.1:9 header=X-API-Key"]).lease(agent="mcp", names=[NAME])
    url = asyncio.run_coroutine_threadsafe(gateway.attach(lease), loop).result(5)
    rig.request.addfinalizer(lambda: asyncio.run_coroutine_threadsafe(gateway.detach(lease), loop).result(5))

    def send(headers=None):
        ask = urllib.request.Request(url + "/", headers=headers or {"X-API-Key": "nvsbx_" + "a" * 32})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with pytest.raises(urllib.error.HTTPError) as refused:
            opener.open(ask, timeout=5)
        return refused.value.code
    send.lease = lease
    return send


def _plugin_frame(_rig):
    c = _phone()
    return lambda: c.get(f"/ui-plugins/frame/{CANARY}/page")


_CHAT = {"model": "nerva", "messages": [{"role": "user", "content": "x"}]}

#: Door -> (how a wrong secret reaches it, the row's tier, reason and surface). A key that names
#: a route of the auth matrix is what the completeness test below counts.
DOORS = {
    "owner header, owner route": (_header(OWNER_ROUTE), "admin", "invalid", ""),
    "owner header, guest route": (_header(GUEST_ROUTE), "user", "invalid", ""),
    "guest header, guest route": (_header(GUEST_ROUTE, "X-User-Token"), "user", "invalid", ""),
    "owner header, open route": (_header(OPEN_ROUTE), "admin", "invalid", ""),
    "guest header, open route": (_header(OPEN_ROUTE, "X-User-Token"), "user", "invalid", ""),
    "owner header beside a guest's": (_header(GUEST_ROUTE, extra=GUESTS), "admin", "invalid", ""),
    "owner header beside a guest's, owner route": (
        _header(OWNER_ROUTE, extra=GUESTS), "admin", "invalid", ""),
    "owner header beside a guest's, open route": (
        _header(OPEN_ROUTE, extra=GUESTS), "admin", "invalid", ""),
    "stale guest header beside the owner's": (
        _header(GUEST_ROUTE, "X-User-Token", extra={"X-Admin-Token": OWNER}), "user", "invalid", ""),
    "owner cookie, owner route": (_cookie, "admin", "session_invalid", ""),
    "owner sign-in": (_sign_in, "admin", "invalid", ""),
    "POST /api/webhooks/{hook_id}": (_webhook(0, "x-webhook-token"), "service", "invalid", "webhook"),
    "POST /api/webhooks/{hook_id} [signed]": (
        _webhook(1, "x-signature-256"), "service", "invalid", "webhook"),
    "POST /api/webhooks/{hook_id} [signed by GitHub]": (
        _webhook(1, "x-hub-signature-256"), "service", "invalid", "webhook"),
    "POST /api/a2a/task": (_a2a, "service", "invalid", "a2a"),
    **{f"POST /api/a2a/task/{step}": (partial(_a2a, path=f"/api/a2a/task/{step}"), "service", "invalid", "a2a")
       for step in ("state", "cancel", "answer")},
    "POST /api/mcp/server/rpc": (_mcp(False), "user", "invalid", "mcp"),
    "POST /api/mcp/server/rpc [oauth]": (_mcp(True), "user", "invalid", "mcp"),
    "POST /api/oauth/callback": (_oauth_post, "service", "invalid", "oauth"),
    "GET /api/oauth/callback": (_oauth_get, "service", "invalid", "oauth"),
    "GET /api/oauth/mcp/callback": (_oauth_mcp, "service", "invalid", "oauth"),
    "GET /api/oauth/chatgpt/callback": (_oauth_chatgpt, "service", "invalid", "oauth"),
    "MCP sign-in return, pasted": (_mcp_relay, "service", "invalid", "oauth"),
    "POST /api/widget/{token}/message": (_widget("post", "/message"), "service", "invalid", "widget"),
    "GET /api/widget/{token}": (_widget("get", ""), "service", "invalid", "widget"),
    "GET /api/widget/{token}/config": (_widget("get", "/config"), "service", "invalid", "widget"),
    "POST /api/media/screen/pair": (_screen("post", "/api/media/screen/pair", {"code": CANARY[:32]}),
                                    "service", "invalid", "media_screen"),
    "POST /api/media/screen/status": (_screen("post", "/api/media/screen/status", {
        "page": "probe-page", "seq": 0, "state": "idle"}), "service", "invalid", "media_screen"),
    "GET /api/media/screen/next": (_screen("get", "/api/media/screen/next?page=probe-page"),
                                   "service", "invalid", "media_screen"),
    "GET /api/media/screen/clip/{ticket}": (_screen("get", f"/api/media/screen/clip/{CANARY}"),
                                            "service", "invalid", "media_screen"),
    "POST /v1/chat/completions": (_v1("post", "/v1/chat/completions", _CHAT), "user", "invalid", ""),
    "POST /v1/responses": (
        _v1("post", "/v1/responses", {"model": "nerva", "input": "x"}), "user", "invalid", ""),
    "GET /v1/responses/{response_id}": (_v1("get", "/v1/responses/r1"), "user", "invalid", ""),
    "DELETE /v1/responses/{response_id}": (_v1("delete", "/v1/responses/r1"), "user", "invalid", ""),
    "GET /v1/models": (_v1("get", "/v1/models"), "user", "invalid", ""),
    "GET /v1/toolsets": (_v1("get", "/v1/toolsets"), "user", "invalid", ""),
    "GET /v1/skills": (_v1("get", "/v1/skills"), "user", "invalid", ""),
    "GET /v1/toolsets [hub sign-in]": (_header("/v1/toolsets", "X-User-Token"), "user", "invalid", ""),
    "GET /v1/skills [hub sign-in]": (_header("/v1/skills", "X-User-Token"), "user", "invalid", ""),
    "GET /v1/nous/models": (_v1("get", "/v1/nous/models"), "user", "invalid", ""),
    "POST /v1/nous/chat/completions": (_v1("post", "/v1/nous/chat/completions", _CHAT), "user", "invalid", ""),
    "POST /api/room-peers/peer/accept": (_peer_accept, "service", "invalid", "room_peer"),
    "POST /api/room-peers/peer/call": (_peer_grant("/api/room-peers/peer/call", {
        "v": 1, "op": "dispatch", "tool": "room_read", "args": {}}), "service", "invalid", "room_peer"),
    "POST /api/room-peers/peer/renew": (
        _peer_grant("/api/room-peers/peer/renew", {"v": 1}), "service", "invalid", "room_peer"),
    "browser controller, heartbeat": (_broker("heartbeat"), "service", "invalid", "browser_broker"),
    "browser controller, poll": (_broker("poll"), "service", "invalid", "browser_broker"),
    "browser controller, start": (_broker("start"), "service", "invalid", "browser_broker"),
    "browser controller, result": (_broker("result"), "service", "invalid", "browser_broker"),
    "browser controller, detach": (_broker("detach"), "service", "invalid", "browser_broker"),
    "browser artifact, upload": (_broker("upload"), "service", "invalid", "browser_broker"),
    "browser artifact, download": (_broker("download"), "service", "invalid", "browser_broker"),
    "POST /api/backup/download": (_backup_ticket, "service", "invalid", "backup"),
    "capability token": (_capability, "service", "invalid", "capability"),
    "capability header, owner act": (_capability_header("owner"), "service", "invalid", "capability"),
    "capability header, guest act": (_capability_header("guest"), "service", "invalid", "capability"),
    "pairing code": (_pairing, "user", "invalid", "pairing"),
    "pairing link": (_pairing_link, "user", "invalid", "pairing"),
    "WS /api/kanban/events": (_socket("/api/kanban/events", "nerva-kanban"), "admin", "invalid", "websocket"),
    "WS /api/hermes/ws": (
        _socket("/api/hermes/ws", hermes_runtime.PROTOCOL), "admin", "invalid", "websocket"),
    "WS /chat/wire": (_socket("/chat/wire", chat_wire.PROTOCOL, chat_wire.TICKET_PROTOCOL + CANARY),
                      "user", "invalid", "websocket"),
    "workspace sign-in": (
        _workspace("/login", {"email": "nobody@example.com", "password": CANARY}), "user", "invalid", "workspace"),
    "workspace link lookup": (_workspace("/invites/lookup", {"token": CANARY}), "user", "invalid", "workspace"),
    "workspace link accept": (_workspace(
        "/invites/accept", {"token": CANARY, "password": DEFAULT_PASSWORD}), "user", "invalid", "workspace"),
    "workspace proxy secret": (_workspace_sso, "user", "invalid", "workspace"),
    "workspace current password": (_workspace_password, "user", "invalid", "workspace"),
    "workspace setup code": (_workspace_setup, "user", "invalid", "workspace"),
    "workspace cookie": (_workspace_cookie, "user", "session_invalid", "workspace"),
    "workspace CSRF": (_workspace_csrf, "user", "csrf", "workspace"),
    "owner approval, checked again": (_consent, "admin", "invalid", ""),
    "voice satellite": (_satellite, "service", "invalid", "satellite"),
    "editor session": (_editor, "service", "invalid", "editor"),
    "running chat answer": (_running_answer, "user", "invalid", "chat"),
    "runtime bridge": (_bridge, "service", "invalid", "runtime"),
    "local MCP server's key exchange": (_boundary, "service", "invalid", "key_exchange"),
    "GET /ui-plugins/frame/{ticket}/{what:path}": (_plugin_frame, "service", "invalid", "plugin_frame"),
    "WS /api/terminal/sessions/{session_id}/ws": (
        _socket("/api/terminal/sessions/x/ws", "nerva-terminal"), "admin", "invalid", "websocket"),
}
#: Callers without a network address, or on this machine.
ELSEWHERE = {"GET /api/oauth/chatgpt/callback": "127.0.0.1", "runtime bridge": "127.0.0.1",
             "local MCP server's key exchange": "127.0.0.1", "pairing link": "unknown"}


@pytest.mark.parametrize("door", DOORS)
def test_a_wrong_secret_ends_in_a_row_or_in_its_count(trail, door, request, monkeypatch, tmp_path):  # noqa: F811
    setup, tier, reason, surface = DOORS[door]
    send = setup(SimpleNamespace(request=request, monkeypatch=monkeypatch, tmp_path=tmp_path))
    client = ELSEWHERE.get(door, PHONE_IP)
    send()
    failures = [row for kind, row in trail.rows(client) if kind == "auth_failure"]
    assert [(r["tier"], r["reason"], r.get("surface", "")) for r in failures] == [(tier, reason, surface)]
    _spend_the_limit(client)       # from here on the limiter may answer for the door
    send()
    send()
    rows = [(kind, row) for kind, row in _settled(trail, client) if kind == "auth_failure"]
    assert _total(rows) == 3, rows
    assert {row.get("surface", "") for _kind, row in rows} == {surface}
    assert {row["tier"] for _kind, row in rows} == {tier}
    assert {row["reason"] for _kind, row in rows} <= {reason, "throttled"}
    assert CANARY.encode() not in _bytes(trail.path)


def test_the_key_exchange_tells_a_wrong_secret_from_none_and_from_a_live_servers_mistake(trail, request):  # noqa: F811
    send = _boundary(SimpleNamespace(request=request))
    (token,) = send.lease.tokens()
    wrong = [{"Authorization": f"Bearer {CANARY}"}, {"X-API-Key": "nvsbx_" + "b" * 32, "X-Other": "nvsbx_" + "c" * 32}]
    assert [send(headers) for headers in (*wrong, {"X-Nothing": "1"}, {"X-Wrong-Header": token})] == [403] * 4
    rows = _settled(trail, "127.0.0.1")
    failures = [row for kind, row in rows if kind == "auth_failure"]
    assert {(row["reason"], row["surface"]) for row in failures} == {("invalid", "key_exchange"), ("missing", "key_exchange")}
    assert _total([row for row in rows if row[1].get("reason") == "invalid"]) == 2
    assert CANARY.encode() not in _bytes(trail.path) and token.encode() not in _bytes(trail.path)


def test_no_door_of_the_route_matrix_is_missing():
    """A new route or socket that judges a secret of its own needs a case above."""
    assert (set(IN_HANDLER_GUARDED) | set(WS_GUARDED_IN_HANDLER)) - set(DOORS) == set()


def test_a_capability_header_is_read_in_the_one_place_that_records_a_wrong_one():
    readers = [path.name for path in (repo_root / "agents" / "core").rglob("*.py")
               if 'headers.get("x-capability-token"' in path.read_text(encoding="utf-8")]
    assert readers == ["_deps.py"]


# ── floods, counted exactly ──────────────────────────────────────────────────────────

def test_four_hundred_wrong_owner_secrets_are_four_hundred_in_the_trail(trail):  # noqa: F811
    c = _phone()
    answers = [c.get(OWNER_ROUTE, headers={"X-Admin-Token": f"{CANARY}-{i}"}).status_code for i in range(400)]
    assert answers.count(429) == 400 - DEFAULT_LIMIT
    rows = _settled(trail)
    assert {(row["tier"], row["reason"]) for _kind, row in rows} == {("admin", "invalid")}
    assert _total(rows) == 400
    assert len(rows) <= DEFAULT_LIMIT + 2      # the 280 the limiter refused are one or two rows
    assert CANARY.encode() not in _bytes(trail.path)


def test_a_flood_without_a_secret_is_a_count_of_throttled_requests(trail):  # noqa: F811
    c = _phone()
    _spend_the_limit()
    for _ in range(50):
        assert c.get(OWNER_ROUTE).status_code == 429
    for _ in range(5):
        assert c.get(GUEST_ROUTE).status_code == 429
    rows = _settled(trail)
    assert {(row["tier"], row["reason"]) for _kind, row in rows} == {
        ("admin", "throttled"), ("user", "throttled")}
    assert _total(rows) == 55 and len(rows) == 4


def test_sign_ins_from_another_site_are_counted_past_the_limit(trail):  # noqa: F811
    c = _phone()
    _spend_the_limit(left=20)
    answers = [c.post("/api/auth/login", json={"secret": CANARY}, headers={"Origin": "https://evil.example"})
               .status_code for _ in range(60)]
    assert (answers.count(403), answers.count(429)) == (20, 40)
    counted = {}
    for _kind, row in _settled(trail):
        counted[row["reason"]] = counted.get(row["reason"], 0) + 1 + row.get("repeated", 0)
        assert row["tier"] == "admin"
    assert counted == {"origin": 20, "throttled": 40}


def test_a_dead_owner_cookie_is_a_row_on_a_page_without_a_guard(trail):  # noqa: F811
    c = _phone()
    assert _login(c, LAN_HTTPS).status_code == 200
    bs.get_session_store().revoke_all()
    c.get("/api/analytics/none-such-page")
    rows = [r for k, r in trail.rows() if k == "auth_failure"]
    assert [(r["tier"], r["reason"]) for r in rows] == [("admin", "session_invalid")]


# ── the guest who guesses the owner's secret ─────────────────────────────────────────

def test_a_guest_who_guesses_the_owner_secret_is_counted_and_the_right_one_still_passes(trail):  # noqa: F811
    """Past the limit a wrong secret is answered 429 and the right one is not, for the guest and
    for anyone else on that address: an address that floods the hub must not shut the owner out."""
    c = _phone()
    guess = {**GUESTS, "X-Admin-Token": CANARY}
    _spend_the_limit(left=20)
    answers = [c.get(GUEST_ROUTE, headers=guess).status_code for _ in range(50)]
    assert 401 not in answers and answers[-30:] == [429] * 30
    assert c.get(GUEST_ROUTE, headers=GUESTS).status_code == answers[0]   # the guest itself is not shut out
    assert c.get(GUEST_ROUTE, headers={**GUESTS, "X-Admin-Token": OWNER}).status_code == answers[0]
    failures = [(k, r) for k, r in _settled(trail) if k == "auth_failure"]
    assert {(r["tier"], r["reason"]) for _k, r in failures} == {("admin", "invalid")}
    assert _total(failures) == 50
    assert CANARY.encode() not in _bytes(trail.path) and GUEST.encode() not in _bytes(trail.path)


#: Guest routes that compare the owner secret a second time: the chat door's principal, and
#: those whose handler asks for the owner for a part of what they do.
COMPARED_TWICE = {
    "POST /chat": ("/chat", {"message": "hi"}),
    "GET /v1/toolsets": ("/v1/toolsets", None),
    "GET /v1/skills": ("/v1/skills", None),
    **{route: probe[:2] for route, probe in STEP_UP_PROBES.items()},
    "GET /api/dashboard/today/entries": ("/api/dashboard/today/entries?references=true", None),
    "GET /api/dashboard/today/entries/{entry_id}": (
        "/api/dashboard/today/entries/memory:1?references=true", None),
}


def _second_look(route, monkeypatch):
    from agents.core.memory.consolidation import ConsolidationEngine
    from agents.core.routers import memory_kg

    monkeypatch.setattr(web, "orch", None)
    vectors = SimpleNamespace(memory=SimpleNamespace(vector_backend="sqlite"))
    monkeypatch.setattr(memory_kg, "require_component", lambda *_: (vectors, ConsolidationEngine(), None))
    path, body = COMPARED_TWICE[route]
    return path, {"json": body} if body else {}


@pytest.mark.parametrize("peer", [PHONE, LOOPBACK], ids=["from a phone", "from this machine"])
@pytest.mark.parametrize("route", COMPARED_TWICE)
def test_one_guess_is_one_row_however_many_places_compare_it(trail, monkeypatch, route, peer):  # noqa: F811
    path, body = _second_look(route, monkeypatch)
    c = _phone() if peer is PHONE else TestClient(web.app, base_url="http://127.0.0.1:8080", client=LOOPBACK)
    answer = c.request(route.split()[0], path, headers={**GUESTS, "X-Admin-Token": CANARY}, **body)
    assert route in ("POST /chat", "GET /v1/toolsets", "GET /v1/skills") or answer.status_code == 401, answer.text
    failures = [r for k, r in trail.rows(peer[0]) if k == "auth_failure"]
    assert [(r["tier"], r["reason"]) for r in failures] == [("admin", "invalid")]


def test_every_guest_route_that_asks_for_the_owner_in_its_handler_is_tried():
    """A new guard call inside a handler: add its route to COMPARED_TWICE when guests may call it."""
    assert set(IN_HANDLER_STEP_UP) <= set(COMPARED_TWICE)
    assert {site.rsplit(":", 1)[1] for site in IN_HANDLER_GUARD_SITES} == {
        "memory_consolidate_apply", "_selected_owner_scope",     # IN_HANDLER_STEP_UP
        "dashboard_today_entries", "dashboard_today_entry",      # with references=true
        "_caller",                                               # GET /v1/toolsets, /v1/skills (hub sign-in)
        "get_session_presence", "events", "websocket_rpc", "_send_events", "terminal_socket", "_hear", "_show",      # the owner's own
        "_ticketed_request"}     # /chat/wire asks for a guest's sign-in, never for the owner's


def test_a_flood_at_a_route_that_compares_twice_counts_each_guess_once(trail, monkeypatch):  # noqa: F811
    path, body = _second_look("POST /api/vlm/composer/prepare", monkeypatch)
    c = _phone()
    _spend_the_limit(left=20)
    answers = [c.post(path, headers={**GUESTS, "X-Admin-Token": f"{CANARY}-{i}"}, **body).status_code
               for i in range(50)]
    assert (answers.count(401), answers.count(429)) == (20, 30)
    assert _total(_settled(trail)) == 50


def test_an_owner_secret_that_stops_working_during_a_request_is_a_row(trail, monkeypatch):  # noqa: F811
    """The guard let the request in and the handler asks again: a secret changed in between is
    the first wrong one of this request, also when a stale guest token beside it had its row."""
    from agents.core.routers import dashboard

    real = dashboard.admin_guard

    async def after_a_change(request):
        monkeypatch.setattr(web, "ADMIN_TOKEN", "synthetic-h512-new-owner-" + "z" * 32)
        await real(request)

    monkeypatch.setattr(dashboard, "admin_guard", after_a_change)
    c = _phone()
    answer = c.get("/api/dashboard/today/entries?references=true",
                   headers={"X-User-Token": CANARY, "X-Admin-Token": OWNER})
    assert answer.status_code == 401
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER)       # the owner reads the trail again
    failures = [r for k, r in trail.rows() if k == "auth_failure"]
    assert [(r["tier"], r["reason"]) for r in failures] == [("user", "invalid"), ("admin", "invalid")]


def test_a_guess_from_this_machine_is_a_row_with_the_limiter_out_of_the_way(trail):  # noqa: F811
    c = TestClient(web.app, base_url="http://127.0.0.1:8080", client=LOOPBACK)
    c.get(GUEST_ROUTE, headers={**GUESTS, "X-Admin-Token": CANARY})
    failures = [r for k, r in trail.rows("127.0.0.1") if k == "auth_failure"]
    assert [(r["tier"], r["reason"]) for r in failures] == [("admin", "invalid")]


# ── the queue ────────────────────────────────────────────────────────────────────────

def test_a_wrong_secret_that_finds_the_queue_full_is_counted(trail, monkeypatch):  # noqa: F811
    with monkeypatch.context() as full:
        full.setattr(auth_audit._slots, "acquire", lambda blocking=True: False)
        for i in range(auth_audit._DEDUP_MAX + 40):       # more addresses than the table holds
            auth_audit.submit_auth_event("auth_failure", tier="admin", reason="invalid",
                                         client=f"10.3.{i // 200}.{i % 200 + 1}")
    assert len(auth_audit._refusals) <= auth_audit._DEDUP_MAX + 1
    trail.later()
    auth_audit.submit_auth_event("auth_failure", tier="user", reason="invalid", client="10.9.9.9")
    auth_audit.flush_pending()
    rows = [json.loads(e.content_preview) for e in trail.audit.query(limit=1000)]
    assert sum(1 + r.get("repeated", 0) for r in rows if r["client"] != "10.9.9.9") == auth_audit._DEDUP_MAX + 40


LETTERS = "caf\u00e9".encode("latin-1")


def test_a_secret_in_other_letters_is_refused_with_a_row_not_an_error(trail, monkeypatch, tmp_path):  # noqa: F811
    """A header can carry any byte; a compare that raises on one would answer 500 with no row."""
    plain, signed = _real_webhook_store(monkeypatch, tmp_path)
    rp, _target, member, bundle = _room_peer_target(monkeypatch, tmp_path)
    c = _phone()
    for hook, name in ((plain, b"x-webhook-token"), (signed, b"x-signature-256")):
        assert c.post(f"/api/webhooks/{hook['id']}", content=b"{}", headers={name: LETTERS}).status_code == 401
    raw, headers, _nonce = member.build_request(rp.PATH_ACCEPT, {
        "v": 1, "invite_id": bundle["invite_id"], "member_hub": "b" * 32, "member_key": member.public_key})
    plain_headers = {k.lower().encode(): v.encode() for k, v in headers.items()}
    assert c.post(rp.PATH_ACCEPT, content=raw,
                  headers={**plain_headers, rp.H_PROOF.lower().encode(): LETTERS}).status_code == 401
    raw, headers, _nonce = member.build_request("/api/room-peers/peer/renew", {"v": 1}, "x")
    plain_headers = {k.lower().encode(): v.encode() for k, v in headers.items()}
    plain_headers[b"authorization"] = f"{rp.SCHEME} {rp.GRANT_PREFIX}.".encode() + LETTERS + b".eA"
    assert c.post("/api/room-peers/peer/renew", content=raw, headers=plain_headers).status_code == 401
    assert _total(_settled(trail)) == 4
