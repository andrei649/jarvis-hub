"""H511 — prove every credential that is checked inside a handler body.

The route-auth matrix (test_route_auth_matrix.py) reads guards from the resolved
dependency graph, so a credential checked *inside* a handler classifies as
"open" (or, for a step-up, as the weaker dependency tier) and was carried by a
hand-written allowlist entry nobody exercised. Here every IN_HANDLER_GUARDED /
WS_GUARDED_IN_HANDLER / IN_HANDLER_STEP_UP entry gets a probe against the live app:

* without the credential the route refuses (401/403 — or the route's documented
  non-leaking refusal: 404 for a capability URL, 400 for an OAuth state);
* with the credential the same request gets past that check and reaches the
  handler's work, so the refusal is proved to come from the named guard and not
  from a disabled surface.

The probes use the hub's real verifiers (WebhookStore, A2ARegistry, the OAuth
state minted by the plugin, MCPResourceServer, WidgetStore) on a temporary data
dir, so deleting a verification line in any of them fails a probe here.

A new entry in any map without a probe fails test_every_entry_has_a_probe, and a
pinned in-body call site (IN_HANDLER_GUARD_SITES / IN_HANDLER_TIER_SITES) whose
named probe does not exist fails test_every_pinned_site_names_a_live_probe. The
tier-decision probes below cover the sites no older test proved (each was checked
by forcing the site's decision and watching the probe fail).
"""
import hashlib
import hmac
import json
from functools import partial
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.test_route_auth_matrix import (
    IN_HANDLER_GUARDED,
    IN_HANDLER_STEP_UP,
    WS_GUARDED_IN_HANDLER,
)

ADMIN = "synthetic-h511-owner"
PNG = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYPgPAAEDAQAIi"
       "cLsAAAAAElFTkSuQmCC")


class _Tokens:
    """No issued tokens; the env admin token is live until `revoked` flips (the
    effect of `token_recover.py rotate admin`)."""

    revoked = False

    def verify(self, token):
        return None

    def scope_of_hash(self, token_hash):
        return None

    def env_revoked(self, scope):
        return self.revoked and scope == "admin"

    def list_tokens(self):
        return []


class _Orch:
    def __init__(self, **settings):
        self._settings = settings
        self.widgets = None

    def get_setting(self, key, default=None):
        return self._settings.get(key, default)


@pytest.fixture
def tokens():
    return _Tokens()


@pytest.fixture
def client(monkeypatch, tokens):
    """The real app with an admin credential configured (so nothing rides the
    localhost dev bypass) and no lifespan — each probe stubs only what it needs."""
    from agents import web

    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN)
    monkeypatch.setattr(web, "get_token_store", lambda: tokens)
    return TestClient(web.app, base_url="http://127.0.0.1")


# ── HTTP probes: each returns (unauthenticated response, credentialed response) ──

def _real_webhook_store(monkeypatch, tmp_path):
    """The hub's own WebhookStore on a temp file: a plain hook and a signed hook,
    both switched off so a delivery that authenticates stops before anything runs."""
    from agents.core.routers import webhooks
    from agents.core.webhooks import WebhookStore

    async def no_refusal():
        return None

    store = WebhookStore(tmp_path / "webhooks.json")
    plain = store.create("jarvis", name="h511-plain")
    signed = store.create("jarvis", name="h511-signed", signed=True)
    store.set_enabled(plain["id"], False)
    store.set_enabled(signed["id"], False)
    monkeypatch.setattr(webhooks, "get_orch", lambda: _Orch())
    monkeypatch.setattr(webhooks, "_receiver_refusal", no_refusal)
    monkeypatch.setattr(webhooks, "_get_webhook_store", lambda: store)
    return plain, signed


def _probe_webhook(client, monkeypatch, tmp_path):
    plain, signed = _real_webhook_store(monkeypatch, tmp_path)
    body = b'{"event": "h511"}'
    hdr = {"content-type": "application/json"}
    good_sig = "sha256=" + hmac.new(signed["signing_secret"].encode(), body, hashlib.sha256).hexdigest()
    bad = client.post(f"/api/webhooks/{signed['id']}", content=body,
                      headers={**hdr, "x-signature-256": "sha256=" + "0" * 64})
    assert bad.status_code == 401 and "signature" in bad.json()["error"]
    ok = client.post(f"/api/webhooks/{signed['id']}", content=body, headers={**hdr, "x-signature-256": good_sig})
    assert ok.json()["error"] == "webhook disabled", ok.text
    assert client.post(f"/api/webhooks/{plain['id']}", content=body,
                       headers={**hdr, "x-webhook-token": "not-the-token"}).status_code == 401
    return (client.post(f"/api/webhooks/{plain['id']}", content=body, headers=hdr),
            client.post(f"/api/webhooks/{plain['id']}", content=body,
                        headers={**hdr, "x-webhook-token": plain["token"]}))


def _probe_a2a(client, monkeypatch, tmp_path):
    """The real A2ARegistry: an allowlisted peer, a body signed with its secret."""
    from agents.core import a2a
    from agents.core.routers import a2a as a2a_router

    monkeypatch.setenv("JARVIS_A2A_ENABLED", "1")
    monkeypatch.setenv("JARVIS_A2A_HOST", "0.0.0.0")   # H563: the peer comes from another computer
    registry = a2a.A2ARegistry(tmp_path / "a2a.json", identity_secret="h511-identity")  # nosec
    secret = "h511-peer-secret"  # nosec
    registry.add_peer("peer", secret=secret, name="h511")
    monkeypatch.setattr(a2a_router, "_get_a2a_registry", lambda: registry)
    body = json.dumps({"task": "h511 probe"}).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    hdr = {"content-type": "application/json", "x-a2a-peer": "peer"}
    assert client.post("/api/a2a/task", content=body,
                       headers={**hdr, "x-signature-256": "sha256=" + "0" * 64}).status_code == 401
    assert client.post("/api/a2a/task", content=body,
                       headers={**hdr, "x-a2a-peer": "stranger", "x-signature-256": sig}).status_code == 401
    return (client.post("/api/a2a/task", content=body, headers=hdr),
            client.post("/api/a2a/task", content=body, headers={**hdr, "x-signature-256": sig}))


def _probe_a2a_state(client, monkeypatch, tmp_path, step="state"):
    from types import SimpleNamespace

    from agents import web
    from agents.core import a2a
    from agents.core.a2a_outbound import A2AOutbound
    from agents.core.a2a_tasks import A2ATasks
    from agents.core.routers import a2a as a2a_router
    from agents.core.security.secret_broker import SecretBroker

    monkeypatch.setenv("JARVIS_A2A_ENABLED", "1")
    monkeypatch.setenv("JARVIS_A2A_HOST", "0.0.0.0")
    registry = a2a.A2ARegistry(tmp_path / "a2a.json", identity_secret="h246-identity")  # nosec
    secret, broker = registry.add_peer("peer")["secret"], SecretBroker()
    registry.set_outbound("peer", "https://peer.example", token=secret, known_as="peer", secret_broker=broker)
    monkeypatch.setattr(a2a_router, "_get_a2a_registry", lambda: registry)
    orch = SimpleNamespace(autonomy_queue=None)
    orch.a2a_tasks = A2ATasks(lambda: orch, lambda: registry)
    orch.a2a_outbound = A2AOutbound(lambda: registry, secret_broker=lambda: broker, home=tmp_path, sent_path=tmp_path / "sent.json")
    monkeypatch.setattr(web, "orch", orch)
    body, path = json.dumps({"tasks": ["h246"]}).encode(), f"/api/a2a/task/{step}"
    good = a2a.signed_headers("peer", secret, body)
    assert client.post(path, content=body, headers={**good, "X-A2A-Peer": "stranger"}).status_code == 401
    return (client.post(path, content=body, headers={**good, "X-Signature-256": "sha256=" + "0" * 64}),
            client.post(path, content=body, headers=good))


class _McpServer:
    async def handle(self, message, identity=None):
        who = getattr(identity, "subject", identity)
        return {"jsonrpc": "2.0", "id": message.get("id"), "result": {"identity": who}}


def _probe_mcp_rpc(client, monkeypatch, tmp_path):
    """OAuth off: the HF-1 user/admin token posture."""
    from agents import web
    from agents.core.routers import mcp

    monkeypatch.setattr(mcp, "get_orch", lambda: _Orch(**{"mcp.server_enabled": True}))
    monkeypatch.setattr(web, "_user_credential_required", lambda: True)
    monkeypatch.setattr(web, "_build_mcp_server", lambda: _McpServer())
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    return (client.post("/api/mcp/server/rpc", json=rpc),
            client.post("/api/mcp/server/rpc", json=rpc, headers={"x-admin-token": ADMIN}))


def _probe_mcp_rpc_oauth(client, monkeypatch, tmp_path):
    """OAuth on: a bearer from the real MCPResourceServer, bound to this resource."""
    from agents import web
    from agents.core.mcp.oauth import MCPResourceServer
    from agents.core.routers import mcp

    rs = MCPResourceServer(secret="h511-rs-secret")  # nosec
    resource = "http://127.0.0.1/api/mcp/server"
    monkeypatch.setattr(mcp, "get_orch", lambda: _Orch(**{"mcp.server_enabled": True,
                                                         "mcp.oauth_required": True}))
    monkeypatch.setattr(web, "_mcp_rs", rs)
    monkeypatch.setattr(web, "_build_mcp_server", lambda: _McpServer())
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    forged = MCPResourceServer(secret="someone-else").issue_token("owner", resource, ["mcp"])  # nosec
    assert client.post("/api/mcp/server/rpc", json=rpc,
                       headers={"authorization": f"Bearer {forged}"}).status_code == 401
    other_resource = rs.issue_token("owner", "http://elsewhere/api/mcp/server", ["mcp"])
    assert client.post("/api/mcp/server/rpc", json=rpc,
                       headers={"authorization": f"Bearer {other_resource}"}).status_code == 401
    # Even the owner's admin header does not stand in for the bearer in this posture.
    assert client.post("/api/mcp/server/rpc", json=rpc, headers={"x-admin-token": ADMIN}).status_code == 401
    good = rs.issue_token("owner", resource, ["mcp"])
    return (client.post("/api/mcp/server/rpc", json=rpc),
            client.post("/api/mcp/server/rpc", json=rpc, headers={"authorization": f"Bearer {good}"}))


def _probe_oauth_callback(client, monkeypatch, tmp_path):
    """A state of this hub with the binding of the client that began the sign-in, vs without it."""
    from agents.core.plugins import oauth as plugin
    from agents.core.routers import oauth

    async def exchange(code, flow):
        plugin.save_token("spotify", {"access_token": "a"})  # nosec
        return {"access_token": "a"}  # nosec

    monkeypatch.setattr(plugin, "TOKEN_DIR", tmp_path)
    monkeypatch.setattr(plugin, "_fernet", None)
    monkeypatch.setattr(oauth, "exchange_spotify_code", exchange)   # no network
    flow = plugin.begin("spotify")
    whole = {"code": "c", "state": flow.state, "binding": flow.binding}
    assert client.post("/api/oauth/callback", json={**whole, "state": "spotify:forged"}).status_code == 400
    denied = client.post("/api/oauth/callback", json={**whole, "binding": "another client"})
    allowed = client.post("/api/oauth/callback", json=whole)
    # A sign-in is finished once: the same return again is refused like a forged one.
    assert client.post("/api/oauth/callback", json=whole).status_code == 400
    return denied, allowed


def _probe_chatgpt_callback(client, monkeypatch, tmp_path):
    from agents.core import chatgpt_connection as account
    from agents.core.routers.chatgpt_plan import CALLBACK, _cookie

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "profile"))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    http = TestClient(client.app, base_url="http://127.0.0.1:46783", client=("127.0.0.1", 41024))
    binding = "local-browser-fixture"
    state = account.start("http://127.0.0.1:46783" + CALLBACK, binding)["state"]
    params = {"state": state, "code": "synthetic-authorization-code", "client_id": "oaiapp_fixture"}
    exchanges = []

    async def token(method, endpoint, generation, **kwargs):
        assert (method, endpoint, kwargs["data"]["code"]) == ("POST", account.TOKEN, params["code"])
        exchanges.append(endpoint)
        raise account.ConnectionError("reauthorization_required", 409)

    monkeypatch.setattr(account, "_json", token)
    denied = http.get(CALLBACK, params=params)
    assert not exchanges
    http.cookies.set(_cookie(state), binding, domain="127.0.0.1", path=CALLBACK)
    allowed = http.get(CALLBACK, params=params)
    assert exchanges == [account.TOKEN] and allowed.status_code == 409
    return denied, allowed


def _probe_mcp_oauth_callback(client, monkeypatch, tmp_path):
    """G9 / H692: a waiting MCP sign-in redeemed with its binding cookie vs without it."""
    from agents.core.mcp import oauth_client as oc
    from agents.core.routers.mcp import _cookie_name

    class _NoNet:
        async def close(self):
            return None

    async def token(client_, url, data, auth=None):
        return 200, {"access_token": "a", "token_type": "Bearer"}  # nosec

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(oc, "HTTP_FACTORY", lambda server: _NoNet())
    monkeypatch.setattr(oc, "_post_form", token)
    oc.reset_for_tests()
    flow = oc.Flow(state="s" * 40, binding="b" * 40, verifier="v" * 50, server="probe",
                   server_url="https://mcp.example.test/mcp", redirect_uri="http://127.0.0.1/api/oauth/mcp/callback",
                   relay=False, token_endpoint="https://auth.example.test/token", issuer="https://auth.example.test",
                   revocation_endpoint=None, client_id="cid", client_secret=None, auth_method="none",
                   resource="https://mcp.example.test/mcp", scope=None)
    oc._FLOWS[flow.state] = flow
    denied = client.get(f"/api/oauth/mcp/callback?code=c&state={flow.state}")
    client.cookies.set(_cookie_name(flow.state), flow.binding, path=oc.HUB_CALLBACK_PATH)
    allowed = client.get(f"/api/oauth/mcp/callback?code=c&state={flow.state}")
    client.cookies.clear()
    oc.reset_for_tests()
    return denied, allowed


def _real_widgets(monkeypatch, tmp_path):
    from agents.core.routers import secrets
    from agents.core.widget import WidgetStore

    store = WidgetStore(tmp_path / "widgets.json")
    cfg = store.issue({"title": "H511 probe widget"})
    revoked = store.issue({})
    store.revoke(revoked["token"])
    orch = _Orch()
    orch.widgets = store
    monkeypatch.setattr(secrets, "get_orch", lambda: orch)
    return cfg["token"], revoked["token"]


def _probe_widget_message(client, monkeypatch, tmp_path):
    from agents.core import app_state

    class Gateway:
        async def route(self, message, channel=None, client_id=None):
            return "hello"

    token, revoked = _real_widgets(monkeypatch, tmp_path)
    monkeypatch.setattr(app_state, "get_gateway", lambda: Gateway())
    assert client.post(f"/api/widget/{revoked}/message", json={"message": "hi"}).status_code == 404
    return (client.post("/api/widget/guess/message", json={"message": "hi"}),
            client.post(f"/api/widget/{token}/message", json={"message": "hi"}))


def _probe_backup_ticket(client, monkeypatch, tmp_path):
    from agents.core.routers import backup

    archive = tmp_path / "jarvis-backup-h511.tar.gz.enc"
    archive.write_bytes(b"synthetic archive")
    monkeypatch.setattr(backup._backup, "resolve_backup_arg",
                        lambda name: archive if name == archive.name else None)
    monkeypatch.setattr(backup, "DOWNLOAD_TICKETS", backup.DownloadTickets())
    issued = client.post("/api/admin/backup/download-ticket", json={"name": archive.name},
                         headers={"X-Admin-Token": ADMIN})
    return (client.post("/api/backup/download", data={"ticket": "a" * 43}),
            client.post("/api/backup/download", data={"ticket": issued.json()["ticket"]}))


def _screens(client, monkeypatch, tmp_path):
    """A hub with the screen driver, one paired screen and one clip on it: ``(its key, the clip's path)``."""
    from agents.core import media_screens
    from agents.core.routers import media_director

    film = tmp_path / "film.mp4"
    film.write_bytes(b"synthetic")
    for name, value in {"JARVIS_HOME": str(tmp_path / "home"), "JARVIS_MEDIA_DIRECTOR": "1",
                        "JARVIS_MEDIA_DRIVERS": "browser_tab", "JARVIS_MEDIA_ROOTS": str(tmp_path)}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(media_director, "_director", None)
    monkeypatch.setattr(media_screens, "_hub", None)
    monkeypatch.setattr(media_screens.ScreenHub.ask, "__kwdefaults__", {"wait": 0.0})
    screens = media_screens.hub()
    screens.answer_seconds = 0.0
    key = screens.pair(screens.new_code("tv")[0])[1]
    screens._screens["tv"].seen = screens._now()
    monkeypatch.setattr(screens, "_back", lambda screen: None)       # nobody answers here: the clip stays wanted
    screens.play("tv", {"type": "local", "value": str(film)})
    return key, "/" + media_screens._source(screens._screens["tv"].command)


def _probe_screen(method, path, **sent):
    def probe(client, monkeypatch, tmp_path):
        key, _clip = _screens(client, monkeypatch, tmp_path)
        call = lambda held: getattr(client, method)(path, headers={"X-Nerva-Screen": held}, **sent)  # noqa: E731
        return call("x" * 43), call(key)
    return probe


def _probe_screen_pair(client, monkeypatch, tmp_path):
    from agents.core import media_screens

    _screens(client, monkeypatch, tmp_path)
    code = media_screens.hub().new_code("tv")[0]
    return tuple(client.post("/api/media/screen/pair", json={"code": typed}) for typed in ("AAAA-AAAA", code))


def _probe_screen_clip(client, monkeypatch, tmp_path):
    _key, clip = _screens(client, monkeypatch, tmp_path)
    return client.get("/api/media/screen/clip/" + "x" * 32), client.get(clip)


def _probe_widget_snippet(client, monkeypatch, tmp_path):
    token, revoked = _real_widgets(monkeypatch, tmp_path)
    assert client.get(f"/api/widget/{revoked}").status_code == 404
    return client.get("/api/widget/guess"), client.get(f"/api/widget/{token}")


def _probe_widget_config(client, monkeypatch, tmp_path):
    token, revoked = _real_widgets(monkeypatch, tmp_path)
    assert client.get(f"/api/widget/{revoked}/config").status_code == 404
    return client.get("/api/widget/guess/config"), client.get(f"/api/widget/{token}/config")


def _probe_ui_plugin_frame(client, monkeypatch, tmp_path):
    """A plugin installed on disk, opened by the owner; the frame's file with and without the ticket."""
    from agents.core.ui_plugins import frame, package, store

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(frame, "_TICKETS", {})
    manifest = (b'{"manifest_version": 1, "id": "probe", "name": "Probe", "version": "1.0.0", "scripts": ["main.js"], '
                b'"areas": ["panel"]}')
    held = package.build(manifest, {"main.js": b"1;"})
    source = {"kind": "folder", "folder": "probe"}
    store.stage(held, source)
    with store._locked():
        state = store._read()
        state["installed"]["probe"] = {"digest": held.digest, "enabled": True, "off": [], "asks": [], "source": source}
        store._write(state)
    opened = client.post("/api/ui-plugins/probe/open", json={"base": "http://testserver"}, headers={"X-Admin-Token": ADMIN})
    path = opened.json()["path"].replace("/shell", "/files/main.js")
    return client.get(f"{frame.PREFIX}/{'A' * 43}/files/main.js"), client.get(path)


class _ApiOrch:
    """A stand-in hub for the OpenAI-compatible API probes: one agent, a fixed answer."""

    agents = {"jarvis": None}

    async def handle_input(self, text, **_kwargs):
        return "probe answer"


def _openai_api(monkeypatch, tmp_path):
    """The real key store on a temp file, the API switched on, one issued key and one
    response stored for it. The switch is not the credential under test, so it is forced on."""
    from agents import web
    from agents.core.openai_api import policy
    from agents.core.openai_api import store as api_store

    store = api_store.OpenAIApiStore(tmp_path / "openai_api.db")
    monkeypatch.setattr(api_store, "_store", store)
    monkeypatch.setattr(policy, "enabled", lambda: True)
    monkeypatch.setattr(web, "orch", _ApiOrch())
    policy.GATE.reset()
    key, record = store.issue("h511 probe")
    store.save_response("resp_probe", record.key_id, "oai-probe", {"id": "resp_probe", "object": "response"})
    revoked, revoked_record = store.issue("h511 revoked")
    store.revoke(revoked_record.key_id)
    return key, revoked


def _api_probe(method, path, body=None):
    def probe(client, monkeypatch, tmp_path):
        key, revoked = _openai_api(monkeypatch, tmp_path)
        kwargs = {"json": body} if body is not None else {}
        call = getattr(client, method)
        assert call(path, headers={"Authorization": f"Bearer {revoked}"}, **kwargs).status_code == 401
        assert call(path, headers={"x-admin-token": ADMIN}, **kwargs).status_code == 401   # hub tokens never open it
        return (call(path, headers={"Authorization": "Bearer nrv-guess"}, **kwargs),
                call(path, headers={"Authorization": f"Bearer {key}"}, **kwargs))
    return probe


def _discovery_probe(path, *, hub):
    """H477: the key a client shows, or the hub's own sign-in (*hub*), read by one handler."""
    def probe(client, monkeypatch, tmp_path):
        from agents import web

        key, revoked = _openai_api(monkeypatch, tmp_path)
        web.orch.get_setting = lambda name, default=None: default
        monkeypatch.setattr(web, "_user_credential_required", lambda: True)
        good = {"x-admin-token": ADMIN} if hub else {"Authorization": f"Bearer {key}"}
        bad = ({"x-admin-token": "guess"} if hub
               else {"Authorization": f"Bearer {revoked}", "x-admin-token": ADMIN})     # a key is judged alone
        assert client.get(path).status_code == 401
        return client.get(path, headers=bad), client.get(path, headers=good)
    return probe


_CHAT = {"model": "nerva", "messages": [{"role": "user", "content": "h511"}]}


def _room_peer_target(monkeypatch, tmp_path):
    """H658: the real RoomPeerService as the target hub, with an approved invitation,
    and a second service standing in for the member hub (its key signs the requests)."""
    from types import SimpleNamespace

    from agents.core import room_peers as rp
    from agents.core.routers import room_peers as room_peers_router
    from agents.core.tool_rpc import ToolRPCServer

    rooms = SimpleNamespace(get=lambda rid: {"id": rid, "name": "probe"} if rid == "room1" else None)
    tools = ToolRPCServer()

    async def room_read(args):
        return {"text": "probe"}

    tools.register_tool("room_read", room_read, gated=False)
    target = rp.RoomPeerService(state_path=None, key_path=None, hub_id="a" * 32,
                                rooms=lambda: rooms, tool_rpc=lambda: tools,
                                enqueue=lambda *a, **k: 1, enabled=lambda: True)
    member = rp.RoomPeerService(state_path=None, key_path=None, hub_id="b" * 32,
                                enabled=lambda: True)
    monkeypatch.setattr(room_peers_router, "get_orch", lambda: SimpleNamespace(room_peers=target))
    inv = target.invite("room1", "probe", ["room_read"], target_url="http://127.0.0.1:8000")
    invitation = target._state.data["invitations"][inv["invitation"]["id"]]
    assert target.approve_invitation(invitation["id"], target._terms_digest(invitation))["status"] == "ok"
    bundle = rp.decode_bundle(target.issue_bundle(invitation["id"])["bundle"])
    return rp, target, member, bundle


def _room_peer_accept(client, rp, member, bundle, *, proof=True):
    body = {"v": 1, "invite_id": bundle["invite_id"], "member_hub": "b" * 32,
            "member_key": member.public_key}
    raw, headers, _nonce = member.build_request(
        rp.PATH_ACCEPT, body, proof_key=rp.code_key(bundle["code"]) if proof else None)
    return client.post(rp.PATH_ACCEPT, content=raw, headers=headers)


def _probe_room_peer_accept(client, monkeypatch, tmp_path):
    """The invitation code's proof and the member key's signature, both required."""
    rp, _target, member, bundle = _room_peer_target(monkeypatch, tmp_path)
    return (_room_peer_accept(client, rp, member, bundle, proof=False),
            _room_peer_accept(client, rp, member, bundle))


def _room_peer_grant_probe(path, body):
    def probe(client, monkeypatch, tmp_path):
        """A NervaRoom grant this hub issued, signed by the member's pinned key."""
        rp, _target, member, bundle = _room_peer_target(monkeypatch, tmp_path)
        grant = _room_peer_accept(client, rp, member, bundle).json()["grant"]
        raw, headers, _nonce = member.build_request(path, body)          # no grant
        denied = client.post(path, content=raw, headers=headers)
        raw, headers, _nonce = member.build_request(path, body, grant)
        return denied, client.post(path, content=raw, headers=headers)
    return probe


# Route -> (probe, refusal statuses). A capability URL answers an unknown token
# with 404 so it never confirms a token exists; a forged OAuth state is a 400.
HTTP_PROBES = {
    "POST /api/webhooks/{hook_id}": (_probe_webhook, {401}),
    "POST /api/a2a/task": (_probe_a2a, {401}),
    "POST /api/a2a/task/state": (_probe_a2a_state, {401}),
    "POST /api/a2a/task/cancel": (partial(_probe_a2a_state, step="cancel"), {401}),
    "POST /api/a2a/task/answer": (partial(_probe_a2a_state, step="answer"), {401}),
    "POST /api/mcp/server/rpc": (_probe_mcp_rpc, {401}),
    "POST /api/oauth/callback": (_probe_oauth_callback, {400}),
    "GET /api/oauth/mcp/callback": (_probe_mcp_oauth_callback, {403}),
    "GET /api/oauth/chatgpt/callback": (_probe_chatgpt_callback, {403}),
    "POST /api/widget/{token}/message": (_probe_widget_message, {404}),
    "POST /api/backup/download": (_probe_backup_ticket, {404}),
    "POST /api/media/screen/pair": (_probe_screen_pair, {403}),
    "POST /api/media/screen/status": (_probe_screen("post", "/api/media/screen/status", json={
        "page": "probe-page", "seq": 0, "state": "idle"}), {401}),
    "GET /api/media/screen/next": (_probe_screen("get", "/api/media/screen/next?page=probe-page"), {401}),
    "GET /api/media/screen/clip/{ticket}": (_probe_screen_clip, {404}),
    "GET /api/widget/{token}": (_probe_widget_snippet, {404}),
    "GET /api/widget/{token}/config": (_probe_widget_config, {404}),
    "GET /ui-plugins/frame/{ticket}/{what:path}": (_probe_ui_plugin_frame, {404}),
    "POST /v1/chat/completions": (_api_probe("post", "/v1/chat/completions", _CHAT), {401}),
    "POST /v1/responses": (_api_probe("post", "/v1/responses", {"model": "nerva", "input": "h511"}), {401}),
    "GET /v1/responses/{response_id}": (_api_probe("get", "/v1/responses/resp_probe"), {401}),
    "DELETE /v1/responses/{response_id}": (_api_probe("delete", "/v1/responses/resp_probe"), {401}),
    "GET /v1/models": (_api_probe("get", "/v1/models"), {401}),
    "GET /v1/toolsets": (_discovery_probe("/v1/toolsets", hub=False), {401}),
    "GET /v1/skills": (_discovery_probe("/v1/skills", hub=False), {401}),
    "GET /v1/nous/models": (_api_probe("get", "/v1/nous/models"), {401}),
    "POST /v1/nous/chat/completions": (_api_probe("post", "/v1/nous/chat/completions", _CHAT), {401}),
    "POST /api/room-peers/peer/accept": (_probe_room_peer_accept, {401}),
    "POST /api/room-peers/peer/call": (_room_peer_grant_probe(
        "/api/room-peers/peer/call", {"v": 1, "op": "dispatch", "tool": "room_read", "args": {}}), {401}),
    "POST /api/room-peers/peer/renew": (_room_peer_grant_probe("/api/room-peers/peer/renew", {"v": 1}),
                                        {401}),
}

# Routes whose in-handler credential has more than one posture: each extra posture
# named in IN_HANDLER_GUARDED gets its own probe.
EXTRA_POSTURE_PROBES = {
    "POST /api/mcp/server/rpc [oauth]": (_probe_mcp_rpc_oauth, {401}),
    "GET /v1/toolsets [hub sign-in]": (_discovery_probe("/v1/toolsets", hub=True), {401}),
    "GET /v1/skills [hub sign-in]": (_discovery_probe("/v1/skills", hub=True), {401}),
}


def test_every_entry_has_a_probe():
    assert set(HTTP_PROBES) == set(IN_HANDLER_GUARDED), (
        "IN_HANDLER_GUARDED and HTTP_PROBES disagree — every in-handler guard needs a probe: "
        f"{sorted(set(HTTP_PROBES) ^ set(IN_HANDLER_GUARDED))}")
    assert set(WS_PROBES) == set(WS_GUARDED_IN_HANDLER), (
        "WS_GUARDED_IN_HANDLER and WS_PROBES disagree: "
        f"{sorted(set(WS_PROBES) ^ set(WS_GUARDED_IN_HANDLER))}")
    assert set(STEP_UP_PROBES) == set(IN_HANDLER_STEP_UP), (
        "IN_HANDLER_STEP_UP and STEP_UP_PROBES disagree: "
        f"{sorted(set(STEP_UP_PROBES) ^ set(IN_HANDLER_STEP_UP))}")


@pytest.mark.parametrize("route", sorted(HTTP_PROBES) + sorted(EXTRA_POSTURE_PROBES))
def test_in_handler_guard_refuses_without_credential(route, client, monkeypatch, tmp_path):
    probe, refusal = {**HTTP_PROBES, **EXTRA_POSTURE_PROBES}[route]
    denied, allowed = probe(client, monkeypatch, tmp_path)
    assert denied.status_code in refusal, f"{route} answered {denied.status_code} without its credential"
    assert allowed.status_code not in refusal, (
        f"{route} still refused ({allowed.status_code}) WITH its credential — the probe "
        "did not isolate the in-handler check")


def test_in_handler_guards_admit_the_credential(client, monkeypatch, tmp_path):
    """The credentialed half reaches the handler's work, not just a different error."""
    # A webhook's next gate after its credential is the enable switch (switched off).
    assert _probe_webhook(client, monkeypatch, tmp_path)[1].json()["error"] == "webhook disabled"
    receipt = _probe_a2a(client, monkeypatch, tmp_path)[1].json()
    assert receipt["accepted"] is True and receipt["status"] == "pending"
    assert _probe_mcp_rpc(client, monkeypatch, tmp_path)[1].json()["result"]["identity"] == ADMIN
    assert _probe_mcp_rpc_oauth(client, monkeypatch, tmp_path)[1].json()["result"]["identity"] == "owner"
    assert _probe_oauth_callback(client, monkeypatch, tmp_path)[1].json() == {
        "ok": True, "service": "spotify", "has_refresh": False, "connected": ["Spotify"], "missing": []}
    assert _probe_widget_message(client, monkeypatch, tmp_path)[1].json() == {"reply": "hello"}
    snippet = _probe_widget_snippet(client, monkeypatch, tmp_path)[1]
    assert snippet.headers["content-type"].startswith("application/javascript")
    assert "H511 probe widget" in snippet.text
    config = _probe_widget_config(client, monkeypatch, tmp_path)[1].json()
    assert config["title"] == "H511 probe widget" and config["token"]
    # The OpenAI-compatible API: a live key reaches the turn, the store and the model list.
    chat = HTTP_PROBES["POST /v1/chat/completions"][0](client, monkeypatch, tmp_path)[1].json()
    assert chat["choices"][0]["message"]["content"] == "probe answer"
    response = HTTP_PROBES["POST /v1/responses"][0](client, monkeypatch, tmp_path)[1].json()
    assert response["output_text"] == "probe answer"
    stored = HTTP_PROBES["GET /v1/responses/{response_id}"][0](client, monkeypatch, tmp_path)[1].json()
    assert stored == {"id": "resp_probe", "object": "response"}
    deleted = HTTP_PROBES["DELETE /v1/responses/{response_id}"][0](client, monkeypatch, tmp_path)[1].json()
    assert deleted["deleted"] is True
    models = HTTP_PROBES["GET /v1/models"][0](client, monkeypatch, tmp_path)[1].json()
    assert [m["id"] for m in models["data"]] == ["nerva", "nerva/jarvis"]


# ── Guard spies ───────────────────────────────────────────────────────────────

def _spy_guards(monkeypatch):
    """Record every admin/user guard verdict reached through the routers' lazy
    wrappers, per tier."""
    from agents import web

    verdicts = {"admin": [], "user": []}
    for tier, name in (("admin", "_admin_guard"), ("user", "_user_guard")):
        real = getattr(web, name)

        def make(real, log):
            async def spy(request):
                try:
                    await real(request)
                except Exception as exc:
                    log.append(getattr(exc, "status_code", None))
                    raise
                log.append("ok")
            return spy

        monkeypatch.setattr(web, name, make(real, verdicts[tier]))
    return verdicts


# ── Step-up probes: a user-tier route that demands the owner for part of its input ──

_PREPARED = {"prompt": "what is this", "images": [PNG], "expected_destination": "local",
             "expected_binding": "0" * 64, "review_token": "r" * 24}
_REVIEW = {"plan": [{"op": "DELETE", "target_id": "reviewed"}],
           "existing": [{"id": "reviewed", "text": "old", "persistable": True, "vector_revision": "revision"}]}
STEP_UP_PROBES = {
    "POST /api/memory/consolidate/apply": (
        "/api/memory/consolidate/apply", {**_REVIEW, "dry_run": False}, {**_REVIEW, "dry_run": True}),
    "POST /api/vlm/composer/prepare": (
        "/api/vlm/composer/prepare",
        {"prompt": "what is this", "selected_turn": True, "image_digests": ["0" * 64]},
        {"prompt": "what is this"}),
    "POST /api/vlm/composer/describe-prepared": (
        "/api/vlm/composer/describe-prepared", {**_PREPARED, "selected_turn": True}, _PREPARED),
    "POST /api/vlm/composer/chat-prepared": (
        "/api/vlm/composer/chat-prepared", {**_PREPARED, "selected_turn": True}, _PREPARED),
}


@pytest.mark.parametrize("route", sorted(STEP_UP_PROBES))
def test_step_up_refuses_a_user_tier_caller(route, client, monkeypatch):
    """Only the higher-authority operation requires the extra admin credential."""
    path, selected, plain = STEP_UP_PROBES[route]
    if path == "/api/memory/consolidate/apply":
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from agents.core import safe_mode
        from agents.core.memory.consolidation import ConsolidationEngine
        from agents.core.routers import memory_kg

        change = AsyncMock(return_value=None)
        memory = SimpleNamespace(vector_backend="sqlite", remember=AsyncMock(), change_vector=change)
        orch = SimpleNamespace(memory=memory)
        monkeypatch.setattr(memory_kg, "require_component", lambda *_: (orch, ConsolidationEngine(), None))
        monkeypatch.setattr(safe_mode, "enabled", lambda: False)
    verdicts = _spy_guards(monkeypatch)
    denied = client.post(path, json=selected)
    assert denied.status_code == 401, f"{route} answered {denied.status_code} to a user-tier selected turn"
    assert verdicts["admin"] == [401], verdicts
    verdicts["admin"].clear()
    allowed = client.post(path, json=selected, headers={"x-admin-token": ADMIN})
    assert allowed.status_code not in (401, 403), allowed.text
    assert verdicts["admin"][0] == "ok", verdicts
    verdicts["admin"].clear()
    preview = client.post(path, json=plain)
    assert verdicts["admin"] == [], f"{route} demanded the owner for a lower-tier operation"
    if path == "/api/memory/consolidate/apply":
        assert allowed.json()["persisted"]["DELETE"] == 1
        assert preview.json()["persistence"] == "dry_run"
        monkeypatch.setattr(safe_mode, "enabled", lambda: True)
        assert client.post(path, json=selected, headers={"x-admin-token": ADMIN}).status_code == 409
        change.assert_awaited_once_with("reviewed", "revision", None)


# ── WebSocket probes ──────────────────────────────────────────────────────────

class _FakeHermes:
    """`pushed` (a thread-safe queue.Queue) feeds the event stream from the test
    thread; without it the stream never yields."""

    def __init__(self, ready=False, pushed=None):
        self.ready = ready
        self.pushed = pushed

    async def status(self):
        return {"ready": self.ready}

    async def events(self):
        import asyncio
        import queue

        if self.pushed is None:
            await asyncio.Event().wait()
        while True:
            try:
                yield self.pushed.get_nowait()
            except queue.Empty:
                await asyncio.sleep(0.01)

    async def rpc(self, method, params):
        return {"ok": True}

    async def reply(self, frame):
        return None


def _ws_setup_hermes(monkeypatch, live=False):
    from agents.core.routers import hermes_runtime

    service = _FakeHermes(ready=live)
    monkeypatch.setattr(hermes_runtime, "_service", lambda: service)


def _ws_setup_kanban(monkeypatch, live=False):
    if not live:
        return
    from agents.core.kanban import dashboard_api
    from agents.core.routers import kanban

    class Tail:
        def __init__(self, board):
            pass

        async def latest(self):
            return 0

        async def poll(self, cursor):
            return cursor, []

        async def shutdown(self):
            return None

    monkeypatch.setattr(kanban, "get_orch", lambda: _Orch(**{"llm.kanban": True}))
    monkeypatch.setattr(dashboard_api, "_EventTail", Tail)


def _ws_setup_terminal(monkeypatch, live=False):
    """No terminals on this hub, or one that is open and idle."""
    from agents.core.environments.terminal_sessions import Session, TerminalRefused, Terminals
    from agents.core.routers import terminal

    held = Terminals(None)
    session = Session("/", 80, 24, held._clock())
    held._sessions["term_probe"] = session

    def none():
        raise TerminalRefused("terminal_unavailable")

    monkeypatch.setattr(terminal, "_held", (lambda: held) if live else none)


def _ws_setup_wire(monkeypatch, live=False):
    from agents import web
    from agents.core import chat_wire

    monkeypatch.setattr(web, "USER_TOKEN", "synthetic-h177-user")   # user routes ask for a sign-in
    monkeypatch.setattr(chat_wire, "HEARTBEAT_SECONDS", 0.2)   # the sign-in is judged again at each one
    if not live:
        monkeypatch.setattr(chat_wire, "MAX_WIRES", 0)


WS_PROBES = {
    "WS /api/kanban/events": ("/api/kanban/events", _ws_setup_kanban),
    "WS /api/hermes/ws": ("/api/hermes/ws", _ws_setup_hermes),
    "WS /chat/wire": ("/chat/wire", _ws_setup_wire),
    "WS /api/terminal/sessions/{session_id}/ws": ("/api/terminal/sessions/term_probe/ws", _ws_setup_terminal),
}


def _ws_credential(route, client):
    """What a caller brings to *route* to be the owner: the header or, for the chat wire (H177),
    a ticket the hub gave for that header."""
    owner = {"x-admin-token": ADMIN}
    if route != "WS /chat/wire":
        return {"headers": owner}
    answer = client.post("/chat/wire/ticket", headers=owner)
    assert answer.status_code == 200, answer.text
    return {"subprotocols": ["nerva.chat.v1", "nerva-ticket." + answer.json()["ticket"]]}


@pytest.mark.parametrize("route", sorted(WS_PROBES))
def test_websocket_in_handler_guard_refuses_unauthenticated(route, client, monkeypatch, tokens):
    path, setup = WS_PROBES[route]
    tier = WS_GUARDED_IN_HANDLER[route]
    other = "user" if tier == "admin" else "admin"
    setup(monkeypatch)
    # Only the wire's own door stops an upgrade without a ticket, so what its guard has to
    # refuse is a ticket whose sign-in was revoked before the socket opened.
    ticketed = route == "WS /chat/wire"
    anonymous = _ws_credential(route, client) if ticketed else {}
    admitted = _ws_credential(route, client)
    verdicts = _spy_guards(monkeypatch)
    tokens.revoked = ticketed
    with pytest.raises(WebSocketDisconnect) as caught, client.websocket_connect(path, **anonymous):
        pass
    tokens.revoked = False
    assert caught.value.code == 1008
    assert verdicts[tier] == [401], f"{route} closed, but not because its {tier} guard refused: {verdicts}"
    assert verdicts[other] == [], f"{route} consulted the {other} guard: {verdicts}"
    # The same upgrade with the owner credential passes that guard; the stubbed
    # surface (disabled Kanban, unready Hermes, a wire with no place left) then closes it
    # before accept().
    verdicts[tier].clear()
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(path, **admitted):
        pass
    assert verdicts[tier] == ["ok"], f"{route} did not admit the owner credential: {verdicts}"


@pytest.mark.timeout(20)   # a dropped re-check leaves the stream open: fail, never hang
@pytest.mark.parametrize("route", sorted(WS_PROBES))
def test_websocket_closes_when_credential_is_revoked_mid_stream(route, client, monkeypatch, tokens):
    """The per-frame re-check: an accepted stream whose credential is revoked
    (env admin token rotated) closes with 1008 on the next guard pass."""
    path, setup = WS_PROBES[route]
    setup(monkeypatch, live=True)
    admitted = _ws_credential(route, client)
    verdicts = _spy_guards(monkeypatch)
    tier = WS_GUARDED_IN_HANDLER[route]
    with client.websocket_connect(path, **admitted) as ws:
        assert verdicts[tier][0] == "ok"
        tokens.revoked = True
        # Wake the loop: an RPC frame for Hermes, any frame for the Kanban tail.
        ws.send_text(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}))
        with pytest.raises(WebSocketDisconnect) as caught:
            for _ in range(10):
                ws.receive_text()
    assert caught.value.code == 1008
    if route == "WS /chat/wire":   # judged again by the caller it names (http_actor), not by the guard
        assert verdicts == {"admin": [], "user": ["ok"]}
    else:
        assert verdicts[tier][-1] == 401, f"{route} closed, but not on a refused re-check: {verdicts}"


@pytest.mark.timeout(20)
def test_hermes_event_push_stops_when_credential_is_revoked(client, monkeypatch, tokens):
    """The push path's own re-check (hermes_runtime._send_events): once the owner
    credential is revoked, the next pushed event is never delivered — the stream
    closes 1008 instead. No client frame is sent, so the receive loop sits in its
    5 s wait and its own re-check cannot pre-empt the push: without the per-event
    check the queued event goes out before the loop wakes."""
    import queue

    from agents.core.routers import hermes_runtime

    pushed = queue.Queue()
    service = _FakeHermes(ready=True, pushed=pushed)
    monkeypatch.setattr(hermes_runtime, "_service", lambda: service)
    verdicts = _spy_guards(monkeypatch)
    with client.websocket_connect("/api/hermes/ws", headers={"x-admin-token": ADMIN}) as ws:
        pushed.put({"event": "before-revocation"})
        assert json.loads(ws.receive_text()) == {"event": "before-revocation"}
        tokens.revoked = True
        pushed.put({"event": "after-revocation"})
        with pytest.raises(WebSocketDisconnect) as caught:
            leaked = ws.receive_text()
            pytest.fail(f"an event was pushed after the credential was revoked: {leaked}")
    assert caught.value.code == 1008
    assert 401 in verdicts["admin"], verdicts


# ── Tier-decision probes: the admin/user branch a user-tier handler takes ─────

def _request(headers=None, host="127.0.0.1"):
    from starlette.requests import Request

    return Request({"type": "http", "method": "POST", "path": "/", "scheme": "http",
                    "headers": [(k.encode(), v.encode()) for k, v in (headers or {}).items()],
                    "client": (host, 50000), "server": ("127.0.0.1", 80), "query_string": b""})


def test_chat_stream_binds_the_credentialed_principal(client, monkeypatch, tmp_path):
    """/chat/stream hands the turn the principal its credential earns: the owner only
    with a valid admin token — a wrong one, or none, is a plain user."""
    from agents import web
    from agents.core.checkpoint import CheckpointManager

    # The H441 foreign-history fence reads the session's lineage first; a real
    # (empty) store answers "native", so the turn itself is what is probed here.
    checkpoints = CheckpointManager(str(tmp_path / "history.db"))
    checkpoints.initialize()

    seen = []

    async def fake_stream(orch, message, agent, agent_override, principal=None, **kw):
        seen.append(principal)
        yield "data: {}\n\n"

    class Orch:
        notes = None
        session_id = "h511"

    Orch.checkpoints = checkpoints
    monkeypatch.setattr(web, "orch", Orch())
    monkeypatch.setattr(web, "_chat_event_stream", fake_stream)
    for headers in ({}, {"x-admin-token": "not-the-owner"}, {"x-admin-token": ADMIN}):
        assert client.post("/chat/stream", json={"message": "hi"}, headers=headers).status_code == 200
    assert [(p.channel, p.admin) for p in seen] == [("web", False), ("web", False), ("web", True)]
    checkpoints.close()


def test_sandbox_principal_follows_the_credential(client):
    """skills._request_principal (the /sandbox/execute binding) resolves the owner only
    from a valid admin credential; an unreadable request is nobody."""
    from agents.core.routers.skills import _request_principal

    assert _request_principal(_request({"x-admin-token": ADMIN})).admin is True
    assert _request_principal(_request({"x-admin-token": "not-the-owner"})).admin is False
    assert _request_principal(_request()).admin is False
    assert _request_principal(None) is None


def test_pending_input_actor_follows_the_credential(client, monkeypatch, tokens):
    """chat_pending.http_actor: with a user credential required, only a *valid* admin
    or user token yields an actor; on the localhost posture the owner and a plain
    local caller are different actors (so one cannot answer the other's wait)."""
    from agents import web
    from agents.core.routers.chat_pending import http_actor

    monkeypatch.setattr(web, "_user_credential_required", lambda: True)
    owner = http_actor(_request({"x-admin-token": ADMIN}))
    assert owner is not None
    assert http_actor(_request({"x-admin-token": "not-the-owner"})) is None
    assert http_actor(_request()) is None
    tokens.revoked = True
    assert http_actor(_request({"x-admin-token": ADMIN})) is None
    tokens.revoked = False

    monkeypatch.setattr(web, "_user_credential_required", lambda: False)
    local_owner = http_actor(_request({"x-admin-token": ADMIN}))
    local_user = http_actor(_request())
    assert local_owner and local_user and local_owner != local_user
    assert http_actor(_request({"x-admin-token": ADMIN}, host="203.0.113.9")) is None


def test_consent_recheck_follows_the_credential(client, monkeypatch, tokens):
    """autonomy._consent_admin_current — the live owner re-check at the consent queue
    seam — holds only while a valid admin credential is presented to the same orch."""
    from agents.core.routers import autonomy

    orch = object()
    monkeypatch.setattr(autonomy, "get_orch", lambda: orch)
    assert autonomy._consent_admin_current(_request({"x-admin-token": ADMIN}), orch) is True
    assert autonomy._consent_admin_current(_request({"x-admin-token": "not-the-owner"}), orch) is False
    assert autonomy._consent_admin_current(_request(), orch) is False
    assert autonomy._consent_admin_current(_request({"x-admin-token": ADMIN}), object()) is False
    tokens.revoked = True
    assert autonomy._consent_admin_current(_request({"x-admin-token": ADMIN}), orch) is False


def test_mcp_mutating_tools_are_bound_to_the_identity_check(client, monkeypatch):
    """web._build_mcp_mutating_route_tools hands `_mcp_identity_check` to every write
    tool as a callback (a bare reference, found by the round-3 scan): with a user
    credential configured, a bound tool admits only that credential (or the admin's)."""
    from types import SimpleNamespace

    from agents import web

    monkeypatch.setenv("JARVIS_MCP_ROUTE_TOOLS", "1")
    monkeypatch.setenv("JARVIS_MCP_MUTATING_TOOLS", "1")
    monkeypatch.setattr(web, "orch", SimpleNamespace(audit=object(), memory=None))
    monkeypatch.setattr(web, "USER_TOKEN", "synthetic-h511-user")
    monkeypatch.setattr(web, "_user_credential_required", lambda: True)
    tools = web._build_mcp_mutating_route_tools()
    assert tools, "both switches on with an auditor must bind the write tools"
    for tool in tools:
        assert tool._identity_ok(None) is False
        assert tool._identity_ok("not-a-credential") is False
        assert tool._identity_ok("synthetic-h511-user") is True
        assert tool._identity_ok(ADMIN) is True


# ── Every pinned in-body site names a probe that exists ───────────────────────

_PARAMETRIZED = {
    "test_in_handler_guard_refuses_without_credential": {**HTTP_PROBES, **EXTRA_POSTURE_PROBES},
    "test_websocket_in_handler_guard_refuses_unauthenticated": WS_PROBES,
    "test_websocket_closes_when_credential_is_revoked_mid_stream": WS_PROBES,
    "test_step_up_refuses_a_user_tier_caller": STEP_UP_PROBES,
}


def test_every_pinned_site_names_a_live_probe():
    """A pin is only as good as its probe: each probe id in IN_HANDLER_GUARD_SITES /
    IN_HANDLER_TIER_SITES must name an existing test function (and, for a test in
    this file, an existing parameter), so a pinned call site cannot go unexercised."""
    import ast
    from pathlib import Path

    from tests.test_route_auth_matrix import IN_HANDLER_GUARD_SITES, IN_HANDLER_TIER_SITES

    root = Path(__file__).resolve().parent.parent
    here = Path(__file__).resolve().relative_to(root).as_posix()
    missing = []
    for site, probes in {**IN_HANDLER_GUARD_SITES, **IN_HANDLER_TIER_SITES}.items():
        if not probes:
            missing.append(f"{site}: no probe")
        for probe in probes:
            file, _, test = probe.partition("::")
            name, _, param = test.partition("[")
            param = param[:-1] if param.endswith("]") else param
            path = root / file
            names = set()
            if path.is_file():
                names = {n.name for n in ast.parse(path.read_text(encoding="utf-8")).body
                         if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if name not in names or not name.startswith("test_"):
                missing.append(f"{site}: {probe} (no such test)")
            elif param and (file != here or param not in _PARAMETRIZED.get(name, {})):
                missing.append(f"{site}: {probe} (no such parameter)")
    assert not missing, "pinned in-body guard sites without a live probe:\n" + "\n".join(missing)
