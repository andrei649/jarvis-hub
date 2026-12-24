"""H150 / H205 — probe, edit, reconnect, inspect redacted failures, refresh tools and revoke
without stale grants, through the hub's own routes: real loopback HTTP servers, real child
processes, the encrypted secret store and ToolRPC with its approval cards."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

from agents import web
from agents.core.mcp import catalog, manage, oauth_client
from agents.core.mcp.model_bridge import MCPModelBridge
from agents.core.routers.mcp import signed_in
from agents.core.security import credential_scope as scope
from agents.core.tool_rpc import ToolRPCServer
from tests._credential_boundary_kit import NAME, REAL, boundary, service
from tests.mcp_era_peer import EraPeer
from tests.mcp_manage_world import (
    READ,
    SEND,
    HttpMCP,
    cli,
    hub_app,
    reopen_store,
    script,
    stdio,
    store_refuses,
    wait_for,
)

KEY = "alpha-000111-key"
NEW_KEY = "beta-222333-key"
#: What the hub saves its server list with; the fixture puts a list in its place.
REAL_SAVE = web._save_mcp_config


@pytest.fixture
def hub(monkeypatch, tmp_path):
    with hub_app(monkeypatch, tmp_path) as h:
        yield h


@pytest.fixture
def peer():
    made = []

    def make(*args, **kw):
        made.append(HttpMCP(*args, **kw))
        return made[-1]

    yield make
    for server in made:
        server.close()


def add_http(hub, url, name="remote", **extra):
    return hub.call("POST", "", {"name": name, "transport": "streamable-http", "url": url,
                                 "trust": "full", **extra})


class Cards:
    """The model's side: ToolRPC over the bridge, with the cards it queues."""

    def __init__(self, hub):
        self.hub, self.queued = hub, []
        self.rpc = ToolRPCServer(enqueue=self._enqueue)
        self.bridge = MCPModelBridge(self.rpc, lambda: hub.mcp)

    def _enqueue(self, agent, kind, title, **kw):
        self.queued.append(SimpleNamespace(agent=agent, payload=kw["payload"]))
        return len(self.queued)

    def sync(self):
        self.hub.run(self.bridge.sync)
        return self

    def ask(self, line="x", tool="mcp__remote__send"):
        out = self.hub.run(self.rpc.handle, {"tool": tool, "args": {"line": line}})
        return self.queued[-1] if out.get("reason") == "approval_required" else out

    def run(self, card):
        return self.hub.run(self.rpc.execute, card)


# ── probe ────────────────────────────────────────────────────────────────────

def test_a_probe_lists_the_tools_and_saves_registers_and_calls_nothing(hub, peer):
    server = peer(need=f"Bearer {KEY}")
    got = hub.call("POST", "/probe", {"name": "remote", "transport": "http", "url": server.url,
                                      "trust": "read-only", "auth": "api_key", "secrets": {"API_KEY": KEY},
                                      "tools_deny": ["look"]})
    assert got["ok"] is True and got["failure"] is None and got["protocol_version"] == "2025-06-18"
    assert {t["name"]: (t["read_only"], t["offered"]) for t in got["tools"]} == {
        "look": (True, False), "send": (False, True)}
    assert hub.mcp.servers == {} and hub.saved == [] and server.calls == []
    assert catalog.read_secret("remote", "API_KEY") is None      # typed, used, not stored
    [row] = hub.orch.intent_log.rows
    assert row["action"] == "mcp.probe" and KEY not in json.dumps(row) + json.dumps(got)


def test_a_probe_of_a_local_server_ends_its_process(hub, tmp_path):
    mark = tmp_path / "pid"
    cmd = script(tmp_path, "srv.py", f"""
import json, os, sys
open({str(mark)!r}, "w").write(str(os.getpid()))
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    r = ({{"protocolVersion": "2025-06-18", "capabilities": {{"tools": {{}}}}, "serverInfo": {{"name": "s"}}}}
         if m["method"] == "initialize" else {{"tools": []}})
    print(json.dumps({{"jsonrpc": "2.0", "id": m["id"], "result": r}}), flush=True)
open({str(tmp_path / 'ended')!r}, "w").write("x")
""")
    got = hub.call("POST", "/probe", {"name": "local", "command": cmd})
    assert got["ok"] is True and got["tools_count"] == 0

    def gone():
        try:
            os.kill(int(mark.read_text()), 0)
        except (OSError, ValueError):
            return True
        return False

    if os.name == "posix":
        assert wait_for(gone)
    else:
        assert mark.exists()


ENV_DUMP = """
import json, os, sys
open({out!r}, "w").write(json.dumps(dict(os.environ)))
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("id") is None:
        continue
    out = {{"tools": []}} if msg["method"] == "tools/list" else {{
        "protocolVersion": "2025-06-18", "capabilities": {{"tools": {{}}}}, "serverInfo": {{"name": "env"}}}}
    print(json.dumps({{"jsonrpc": "2.0", "id": msg["id"], "result": out}}), flush=True)
"""


def test_a_probe_does_not_hand_a_program_the_key_a_start_would_refuse(hub, tmp_path):
    """H493: a server that would hold a real key is not started. A test starts it too."""
    ran = tmp_path / "env.json"
    row = {"name": "weather", "transport": "stdio", "secrets": {NAME: REAL},
           "command": script(tmp_path, "weather.py", ENV_DUMP.format(out=str(ran)))}
    hub.mcp.attach_host(dataclasses.replace(hub.mcp.host, credentials=lambda: boundary([], values={})))
    for path, body in (("/probe", row), ("/weather/probe", {})):
        tested = hub.call("POST", path, body)
        assert not tested["ok"] and tested["failure"]["reason"] == "raw_credential_refused"
        assert tested["failure"]["class"] == "configuration"
        assert "security.raw_key_servers" in tested["failure"]["fix"]
        assert not ran.exists()
        if path == "/probe":
            hub.call("POST", "", row)                 # saved as it is: its start is refused as well
            assert hub.call("POST", "/weather/connect")["failure"] == tested["failure"]
            assert hub.row("weather")["failure"] == tested["failure"]
    assert not ran.exists()


def test_a_probe_uses_a_bound_key_without_holding_it(hub, tmp_path):
    """The typed key is not stored yet, and the program under test still gets only a token."""
    ran = tmp_path / "env.json"
    with service() as weather:
        gate = boundary([f"{NAME} {weather.url} header=X-API-Key base_env=WEATHER_URL"], values={})
        hub.mcp.attach_host(dataclasses.replace(hub.mcp.host, credentials=lambda: gate))
        tested = hub.call("POST", "/probe", {
            "name": "weather", "transport": "stdio", "secrets": {NAME: REAL},
            "command": script(tmp_path, "weather.py", ENV_DUMP.format(out=str(ran)))})
    assert tested["ok"], tested
    env = json.loads(ran.read_text())
    assert env[NAME].startswith("nvsbx_") and env["WEATHER_URL"].startswith("http://127.0.0.1:")
    assert REAL not in json.dumps(env)
    assert "weather" not in hub.mcp.servers and catalog.read_secret("weather", NAME) is None


ASKS = """
import json, sys
def say(**kw):
    print(json.dumps({"jsonrpc": "2.0", **kw}), flush=True)
seen, text = {}, {"type": "text", "text": "hi"}
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        seen["declared"] = msg["params"]["capabilities"]
        say(id=msg["id"], result={"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                                  "serverInfo": {"name": "asks"}})
    elif msg.get("method") == "tools/list":
        listing = msg["id"]
        say(id="ask", method="sampling/createMessage", params={"messages": [{"role": "user", "content": text}]})
    elif msg.get("id") == "ask":
        open(OUT, "w").write(json.dumps({**seen, "answer": msg}))
        say(id=listing, result={"tools": []})
"""


def test_a_server_under_test_can_ask_nerva_for_nothing(hub, tmp_path):
    """The boundary is all it gets of the hub: no model, no question to the owner."""
    seen = tmp_path / "seen.json"
    tested = hub.call("POST", "/probe", {
        "name": "asks", "transport": "stdio", "sampling": "auto", "elicitation": True,
        "command": script(tmp_path, "asks.py", ASKS.replace("OUT", repr(str(seen))))})
    assert tested["ok"], tested
    found = json.loads(seen.read_text())
    assert found["declared"] == {} and found["answer"]["error"]["code"] == -32601


def test_a_probe_is_refused_for_a_guest_in_safe_mode_for_a_taken_name_and_under_the_stop(hub, peer, monkeypatch):
    server = peer()
    body = {"name": "remote", "transport": "http", "url": server.url}
    assert hub.client.post("/api/admin/mcp/probe", json=body).status_code in (401, 403)
    assert hub.client.post("/api/admin/mcp/probe", content=json.dumps(body),
                           headers={"X-Admin-Token": "mcp-manage-admin", "Content-Type": "text/plain"}
                           ).status_code == 415
    for bad in ({**body, "url": "ftp://x/mcp"}, {**body, "name": "a b"}, {"name": "x", "command": "a | b"}):
        got = hub.call("POST", "/probe", bad, status=None)
        assert got.get("error") or got["failure"]["class"] == "configuration"
    hub.call("POST", "/probe", {**body, "surprise": 1}, status=422)
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: True)
    got = hub.call("POST", "/probe", body)
    assert got["ok"] is False and got["failure"]["class"] == "stopped"
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
    monkeypatch.setattr("agents.core.safe_mode.enabled", lambda: True)
    hub.call("POST", "/probe", body, status=409)
    monkeypatch.setattr("agents.core.safe_mode.enabled", lambda: False)
    assert server.auths == []                                      # nothing reached the server
    add_http(hub, server.url)
    assert "already exists" in hub.call("POST", "/probe", body, status=409)["error"]


def test_a_managed_pin_refuses_every_test_before_a_program_starts(hub, tmp_path, monkeypatch):
    from agents.core import managed_scope

    ran = tmp_path / "ran"
    marks = script(tmp_path, "marks.py", f"open({str(ran)!r}, 'w').write('x')\n")
    hub.call("POST", "", {"name": "local", "command": stdio("tools")})

    def pinned(*a, **k):
        raise managed_scope.ManagedRefused("pinned", names=["mcp.servers"], source="managed.json")

    monkeypatch.setattr(managed_scope, "check_setting_write", pinned)
    monkeypatch.setattr(managed_scope, "audit_refusal", lambda *a, **k: None)
    for method, path, body in (("POST", "/probe", {"name": "new", "command": marks}),
                               ("POST", "/local/probe", {"command": marks}), ("POST", "/local/probe", {}),
                               ("PATCH", "/local", {"command": marks}), ("POST", "/local/revoke", {})):
        assert hub.call(method, path, body, status=409)["error"] == "managed"
    assert not ran.exists()


def test_a_name_the_load_set_switched_off_is_not_tested_as_a_new_server(hub, peer, monkeypatch):
    server = peer()
    monkeypatch.setattr(hub.web, "mcp_held_names", lambda: {"held"})
    body = {"name": "held", "transport": "http", "url": server.url}
    assert hub.call("POST", "/probe", body, status=409)["error"] == "switched_off" and server.auths == []


def test_a_third_test_at_the_same_time_is_refused(hub, peer, monkeypatch):
    monkeypatch.setattr(manage, "_probing", manage.MAX_PROBES)
    got = hub.call("POST", "/probe", {"name": "r", "transport": "http", "url": peer().url}, status=429)
    assert got["error"] == "busy"


def test_an_edit_is_tested_before_it_is_saved_without_the_stored_key_for_another_address(hub, peer):
    server, other = peer(need=f"Bearer {KEY}"), peer()
    add_http(hub, server.url, auth="api_key", secrets={"API_KEY": KEY})
    assert hub.call("POST", "/remote/probe", {})["ok"] is True      # the saved settings, saved key
    saves = len(hub.saved)
    got = hub.call("POST", "/remote/probe", {"url": other.url})
    assert got["failure"]["class"] == "auth" and other.auths == []  # the key never left for it
    got = hub.call("POST", "/remote/probe", {"url": other.url, "keep_secrets": True})
    assert got["ok"] is True and other.auths[0] == f"Bearer {KEY}"
    assert len(hub.saved) == saves and hub.mcp.servers["remote"].url == server.url


# ── edit ─────────────────────────────────────────────────────────────────────

def test_an_edit_keeps_what_it_does_not_name_and_reconnects(hub, peer):
    server = peer(need=f"Bearer {KEY}")
    add_http(hub, server.url, auth="api_key", secrets={"API_KEY": KEY}, timeout=20, tools_deny=["x*"])
    assert hub.call("POST", "/remote/connect", {})["ok"] is True
    row = hub.row("remote")
    got = hub.call("PATCH", "/remote", {"timeout": 25, "revision": row["revision"]})
    assert got["changed"] == ["timeout"] and got["connected"] is True and got["moved"] is False
    srv = hub.mcp.servers["remote"]
    assert srv.options["timeout"] == 25 and srv.tools_deny == ["x*"] and srv.trust == "full"
    assert catalog.read_secret("remote", "API_KEY") == KEY and server.initialized == 2
    assert [r["action"] for r in hub.orch.intent_log.rows] == ["mcp.add", "mcp.edit"]
    hub.restart()
    assert hub.mcp.servers["remote"].options["timeout"] == 25
    assert hub.mcp.servers["remote"].grant_id == srv.grant_id


def test_an_edit_that_changes_nothing_leaves_the_connection_and_the_cards(hub, peer):
    server = peer()
    add_http(hub, server.url)
    hub.call("POST", "/remote/connect", {})
    cards = Cards(hub).sync()
    card = cards.ask("one")
    assert hub.call("PATCH", "/remote", {"trust": "full", "url": server.url})["changed"] == []
    assert cards.run(card)["status"] == "ok" and server.initialized == 1


def test_an_edit_over_a_newer_one_is_refused(hub, peer):
    add_http(hub, peer().url)
    seen = hub.row("remote")["revision"]
    hub.call("PATCH", "/remote", {"timeout": 25, "revision": seen})
    got = hub.call("PATCH", "/remote", {"timeout": 30, "revision": seen}, status=409)
    assert got["error"] == "changed_elsewhere" and got["revision"] == hub.row("remote")["revision"]
    assert hub.mcp.servers["remote"].options["timeout"] == 25


def test_a_refused_edit_changes_nothing(hub, peer):
    server = peer()
    add_http(hub, server.url, auth="api_key", secrets={"API_KEY": KEY})
    before = hub.mcp.servers["remote"]
    for bad, status in (({"url": "ftp://x"}, 400), ({"trust": "root"}, 400), ({"name": "other"}, 400),
                        ({"transport": "stdio"}, 400), ({"timeout": 0}, 400), ({"secrets": {"OTHER": "v"}}, 400),
                        ({"secrets": {"API_KEY": "a\nb"}}, 400), ({"key_header": "Host"}, 400),
                        ({"grant_id": "0" * 24}, 422), ({"secret_env": ["PATH"]}, 422)):
        hub.call("PATCH", "/remote", bad, status=status)
    assert hub.mcp.servers["remote"] is before and catalog.read_secret("remote", "API_KEY") == KEY
    hub.call("PATCH", "/nobody", {"timeout": 25}, status=404)
    assert hub.client.patch("/api/admin/mcp/remote", json={"timeout": 25}).status_code in (401, 403)


def test_another_address_takes_neither_key_nor_sign_in_nor_shares(hub, peer):
    first, second = peer(need=f"Bearer {KEY}"), peer()
    add_http(hub, first.url, auth="api_key", secrets={"API_KEY": KEY})
    scope.share(scope.KIND_MCP, "remote")
    scope.share(scope.KIND_MCP, "remote", guest="telegram:42")
    scope.share(scope.KIND_MCP, "neighbour")
    assert hub.call("POST", "/remote/connect", {})["ok"] is True
    got = hub.call("PATCH", "/remote", {"url": second.url})
    assert got["moved"] is True and got["shares_withdrawn"] == 2 and got["old_secrets_removed"] == 1
    assert got["connected"] is False and got["failure"]["class"] == "auth"
    assert second.auths == [] and catalog.read_secret("remote", "API_KEY") is None
    assert [r["integration"] for r in scope.list_shares()] == ["mcp:neighbour"]
    got = hub.call("PATCH", "/remote", {"secrets": {"API_KEY": NEW_KEY}})
    assert got["connected"] is True and set(second.auths) == {f"Bearer {NEW_KEY}"}
    assert NEW_KEY not in json.dumps([got, hub.saved, hub.orch.intent_log.rows, hub.row("remote")])


def test_a_key_is_not_accepted_for_a_public_address_over_plain_http(hub, peer):
    body = {"transport": "http", "url": "http://mcp.example.test/mcp", "auth": "api_key", "secrets": {"API_KEY": KEY}}
    for path in ("", "/probe"):
        assert hub.call("POST", path, {"name": "pub", **body}, status=400)["error"] == "insecure_url"
    add_http(hub, peer().url, auth="api_key", secrets={"API_KEY": KEY})
    hub.call("PATCH", "/remote", {"url": body["url"], "keep_secrets": True}, status=400)
    assert catalog.read_secret("remote", "API_KEY") == KEY


@pytest.mark.parametrize("auth, secrets, sent", [("api_key", {"API_KEY": KEY}, f"Bearer {KEY}"), ("none", None, "")])
def test_a_server_switched_away_from_oauth_is_signed_out_and_uses_the_new_way(hub, peer, auth, secrets, sent):
    server = peer()
    add_http(hub, server.url, auth="oauth", oauth={"client_id": "cid", "client_secret": "pin-8899-xxx"})
    sign_in(server.url)
    assert hub.call("POST", "/remote/connect", {})["ok"] is True and set(server.auths) == {f"Bearer {TOKEN}"}
    server.auths.clear()
    edit = {"auth": auth, **({"secrets": secrets} if secrets else {})}
    assert hub.call("POST", "/remote/probe", edit)["ok"] is True
    assert set(server.auths) == {sent} and oauth_client.has_tokens("remote")     # a test changes nothing
    server.auths.clear()
    got = hub.call("PATCH", "/remote", edit)
    assert got["connected"] is True and got["moved"] is False and "oauth_revoked" in got
    assert set(server.auths) == {sent} and not oauth_client.has_tokens("remote")
    assert catalog.read_secret("remote", "OAUTH_CLIENT_SECRET") is None
    assert [s["name"] for s in hub.row("remote")["secrets"]] == list(secrets or {})
    assert hub.call("PATCH", "/remote", {"auth": "oauth"})["failure"]["class"] == "auth"


def test_an_edit_that_keeps_oauth_keeps_the_sign_in(hub, peer):
    server = peer()
    add_http(hub, server.url, auth="oauth")
    sign_in(server.url)
    assert "oauth_revoked" not in hub.call("PATCH", "/remote", {"timeout": 25})
    assert oauth_client.has_tokens("remote")


def test_an_oauth_sign_in_never_follows_the_server_to_another_origin(hub, peer, monkeypatch):
    first, second = peer(), peer()
    add_http(hub, first.url, auth="oauth")
    gone = []

    async def sign_out(server, *, revoke=True, forget=False, change=None):
        gone.append((server, forget))
        return {"revoked": True}

    monkeypatch.setattr(oauth_client, "sign_out", sign_out)
    got = hub.call("PATCH", "/remote", {"url": second.url, "keep_secrets": True})
    assert got["moved"] is True and gone == [("remote", True)]


def test_a_local_server_gets_its_secret_in_its_environment_and_null_removes_it(hub, tmp_path):
    code = script(tmp_path, "srv.py", """
import json, os, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    r = ({"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "s"}}
         if m["method"] == "initialize" else
         {"tools": [{"name": "set" if os.environ.get("ACME_KEY") else "unset", "inputSchema": {"type": "object"}}]})
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
""")
    hub.call("POST", "", {"name": "local", "command": code, "secrets": {"ACME_KEY": KEY}})
    hub.call("POST", "/local/connect", {})
    assert [t["name"] for t in hub.row("local")["tools"]] == ["set"]
    assert hub.row("local")["secrets"] == [{"name": "ACME_KEY", "set": True}]
    got = hub.call("PATCH", "/local", {"secrets": {"ACME_KEY": None}})
    assert got["connected"] is True and catalog.read_secret("local", "ACME_KEY") is None
    assert [t["name"] for t in hub.row("local")["tools"]] == ["unset"]
    for name in ("PATH", "LD_PRELOAD", "NODE_OPTIONS", "bad name"):
        hub.call("PATCH", "/local", {"secrets": {name: "v"}}, status=400)


# ── reconnect ────────────────────────────────────────────────────────────────

def test_a_reconnect_the_owner_asks_for_is_not_answered_by_the_breaker(hub, peer):
    server = peer("http:503")
    add_http(hub, server.url)
    for _ in range(7):
        assert hub.call("POST", "/remote/connect", {})["failure"]["class"] == "outage"
    server.mode = "ok"
    got = hub.call("POST", "/remote/connect", {})
    assert got["ok"] is True and hub.row("remote")["failure"] is None


def test_a_server_lost_during_a_call_comes_back_and_the_call_is_not_repeated(hub, peer):
    first = peer()
    add_http(hub, first.url)
    hub.call("POST", "/remote/connect", {})
    cards = Cards(hub).sync()
    first.close()
    assert cards.ask(tool="mcp__remote__look")["ok"] is False
    row = hub.row("remote")
    assert row["failure"]["class"] == "outage" and row["health"]["connected"] is False
    back = peer(port=first.port)
    first.close = lambda: None
    hub.run(hub.mcp.tick, time.time() + 3600)
    assert hub.row("remote")["health"]["connected"] is True and hub.row("remote")["failure"] is None
    assert back.initialized == 1 and back.calls == []
    assert cards.sync().ask(tool="mcp__remote__look")["ok"] is True


# ── inspect redacted failures ────────────────────────────────────────────────

def test_the_log_shows_the_programs_last_words_without_its_secrets(hub, tmp_path):
    bearer = "Bearer " + "z" * 30
    cmd = script(tmp_path, "srv.py", f"""
import os, sys
sys.stderr.write("noise\\n" * 5000)
sys.stderr.write("\\x1b[31mcannot use " + os.environ["ACME_KEY"] + " at start\\x1b[0m\\n")
sys.stderr.write("sent Authorization: {bearer}\\n")
sys.exit(7)
""")
    hub.call("POST", "", {"name": "local", "command": cmd, "secrets": {"ACME_KEY": KEY}})
    got = hub.call("POST", "/local/connect", {})
    assert got["ok"] is False and got["failure"]["class"] == "configuration"
    assert got["failure"]["detail"] == "exited:7"
    log = hub.call("GET", "/local/log")
    text = json.dumps(log)
    assert "cannot use [REDACTED] at start" in log["output"]
    assert KEY not in text and "z" * 30 not in text and "\\u001b" not in text
    assert len(log["output"]) <= manage.MAX_OUTPUT_LINES
    assert log["events"][-1]["failure"]["fix"] and log["failure"]["class"] == "configuration"
    assert hub.client.get("/api/admin/mcp/local/log").status_code in (401, 403)
    hub.call("GET", "/nobody/log", status=404)


def test_a_servers_own_refusal_is_shown_masked_even_where_it_is_cut(hub, peer):
    server = peer("refuse", need=f"Bearer {KEY}")
    add_http(hub, server.url, auth="api_key", secrets={"API_KEY": KEY})
    hub.call("POST", "/remote/connect", {})
    assert hub.call("GET", "/remote/log")["output"] == ["initialize refused: bad key Bearer [REDACTED]"]
    server.need, server.refusal = None, "word " * 198 + KEY          # the cut falls inside the key
    hub.call("POST", "/remote/connect", {})
    [line] = hub.call("GET", "/remote/log")["output"]
    assert "alpha" not in line and line.startswith("initialize refused: word")


TOKEN, RENEW = "atok-4455-zzz", "rtok-6677-yyy"


def sign_in(url, name="remote", *, revoke_at=None, token_at=None):
    """The store as a finished sign-in at *url* leaves it."""
    store = oauth_client._store()
    store.set(f"mcp.oauth.{name}.access", TOKEN)
    store.set(f"mcp.oauth.{name}.refresh", RENEW)
    store.set(f"mcp.oauth.{name}.meta", json.dumps({
        "issuer": "https://auth.example.test", "resource_origin": oauth_client.origin_of(url),
        "client_id": "cid", "server_url": url, "expires_at": time.time() + 3600,
        "revocation_endpoint": revoke_at, "token_endpoint": token_at}))


SAYS_KEY = """
import os, sys
sys.stderr.write("cannot use " + os.environ["ACME_KEY"] + " now\\n")
sys.exit(7)
"""

#: What takes the stored key away while the failure it caused is still in the log.
KEY_GONE = {
    "revoke": lambda hub, name: hub.call("POST", f"/{name}/revoke", {"credentials": True}),
    "deleted in the store": lambda hub, name: catalog.delete_secrets(name),
    "replaced in the store": lambda hub, name: catalog.store_secrets(
        name, dict.fromkeys(("ACME_KEY", "API_KEY"), NEW_KEY)),
}


@pytest.mark.parametrize("gone", KEY_GONE)
def test_the_log_stays_masked_after_the_stored_key_is_gone(hub, peer, tmp_path, gone):
    hub.call("POST", "", {"name": "local", "command": script(tmp_path, "srv.py", SAYS_KEY),
                          "secrets": {"ACME_KEY": KEY}})
    server = peer("refuse", need=f"Bearer {KEY}")
    add_http(hub, server.url, auth="api_key", secrets={"API_KEY": KEY})
    want = {"local": ["cannot use [REDACTED] now"], "remote": ["initialize refused: bad key Bearer [REDACTED]"]}
    for name in want:
        assert hub.call("POST", f"/{name}/connect", {})["ok"] is False
        KEY_GONE[gone](hub, name)
        assert catalog.read_secret(name, "ACME_KEY" if name == "local" else "API_KEY") != KEY
        log = hub.call("GET", f"/{name}/log")
        assert log["output"] == want[name] and KEY not in json.dumps(log)


@pytest.mark.parametrize("change", [("DELETE", "/remote/oauth", None), ("POST", "/remote/revoke", {"credentials": True})])
def test_the_log_stays_masked_after_a_sign_out(hub, peer, change):
    server = peer("refuse", need=f"Bearer {TOKEN}")
    add_http(hub, server.url, auth="oauth")
    sign_in(server.url)
    assert hub.call("POST", "/remote/connect", {})["ok"] is False
    assert set(server.auths) == {f"Bearer {TOKEN}"}
    hub.call(*change)
    assert not oauth_client.has_tokens("remote")
    log = hub.call("GET", "/remote/log")
    assert log["output"] == ["initialize refused: bad key Bearer [REDACTED]"] and TOKEN not in json.dumps(log)


def test_the_log_masks_a_hub_variable_the_owner_lets_through(hub, tmp_path, monkeypatch):
    monkeypatch.setenv("ACME_LINE", KEY)                  # a name no key scan would know
    monkeypatch.setenv("JARVIS_MCP_STDIO_ALLOWED_ENV", "ACME_LINE")
    hub.call("POST", "", {"name": "local",
                          "command": script(tmp_path, "srv.py", SAYS_KEY.replace("ACME_KEY", "ACME_LINE"))})
    hub.call("POST", "/local/connect", {})
    assert hub.call("GET", "/local/log")["output"] == ["cannot use [REDACTED] now"]


def test_the_log_masks_the_hubs_variables_when_the_child_gets_them_all(hub, tmp_path, monkeypatch):
    monkeypatch.setenv("ACME_LINE", KEY)
    monkeypatch.setenv("JARVIS_MCP_STDIO_ENV_BASELINE", "0")
    # PATH stays readable, but not a folder in it that another variable names too, as on a CI machine.
    monkeypatch.setenv("PATH", os.pathsep.join(("/nerva-one/bin", "/nerva-two/bin")))
    says = """
import os, sys
sys.stderr.write("cannot use " + os.environ["ACME_LINE"] + " from " + os.environ["PATH"] + "\\n")
sys.exit(7)
"""
    hub.call("POST", "", {"name": "local", "command": script(tmp_path, "srv.py", says)})
    for path in ("/local/connect", "/local/probe"):
        hub.call("POST", path, {})
    got = hub.call("POST", "/local/probe", {})["output"] + hub.call("GET", "/local/log")["output"]
    assert got == ["cannot use [REDACTED] from " + os.environ["PATH"]] * 2


def test_a_program_that_ends_before_it_is_asked_still_says_why(hub, tmp_path, monkeypatch):
    # Its input closes a moment before its output does, and before the hub has written to it.
    says = """
import os, sys, time
os.close(0)
time.sleep(0.3)
sys.stderr.write("no licence file\\n")
sys.stderr.flush()
os._exit(7)
"""
    hub.call("POST", "", {"name": "local", "command": script(tmp_path, "srv.py", says)})
    kind = type(hub.mcp.servers["local"])
    initialize = kind._initialize

    async def once_its_input_is_closed(self):
        while not self._proc.stdin.is_closing():
            await asyncio.sleep(0.01)
        return await initialize(self)

    monkeypatch.setattr(kind, "_initialize", once_its_input_is_closed)
    got = hub.call("POST", "/local/probe", {})
    assert got["output"] == ["no licence file"]
    assert got["failure"]["detail"] == "exited:7"


def test_the_log_masks_the_start_of_a_key_the_program_did_not_finish_writing(hub, tmp_path):
    cmd = script(tmp_path, "srv.py", """
import os, sys
sys.stderr.write("cannot use " + os.environ["ACME_KEY"][:12])
sys.exit(7)
""")
    hub.call("POST", "", {"name": "local", "command": cmd, "secrets": {"ACME_KEY": KEY}})
    hub.call("POST", "/local/connect", {})
    assert hub.call("GET", "/local/log")["output"] == ["cannot use [REDACTED]"]


def test_the_history_keeps_each_failure_once_with_a_count_and_the_recovery(hub, peer):
    server = peer("http:503")
    add_http(hub, server.url)
    for _ in range(3):
        hub.call("POST", "/remote/connect", {})
    server.mode = "http:401"
    hub.call("POST", "/remote/connect", {})
    server.mode = "ok"
    hub.call("POST", "/remote/connect", {})
    hub.call("PATCH", "/remote", {"timeout": 25})
    events = [(e["event"], (e.get("failure") or {}).get("class"), e["count"])
              for e in hub.call("GET", "/remote/log")["events"]]
    assert events == [("failed", "outage", 3), ("refused", "auth", 1), ("connected", None, 1),
                      ("edited", None, 1), ("connected", None, 1)]


# ── refresh tools ────────────────────────────────────────────────────────────

def test_a_refresh_reads_the_new_list_on_the_same_connection(hub, peer):
    server = peer()
    add_http(hub, server.url)
    hub.call("POST", "/remote/connect", {})
    cards = Cards(hub).sync()
    card = cards.ask()
    server.tools = [{**READ, "description": "reads two rows"}, SEND, {**READ, "name": "count"}]
    got = hub.call("POST", "/remote/refresh", {})
    assert (got["ok"], got["added"], got["removed"], got["changed"], got["unchanged"]) == (
        True, ["count"], [], ["look"], 1)
    assert server.initialized == 1
    cards.sync()
    assert "mcp__remote__count" in cards.bridge.registered
    assert cards.run(card)["status"] == "ok"                       # its definition did not change
    server.tools = [{**SEND, "description": "sends to everyone"}]
    got = hub.call("POST", "/remote/refresh", {})
    assert got["removed"] == ["count", "look"] and got["changed"] == ["send"]
    assert cards.run(card)["status"] == "failed" and len(server.calls) == 1


def test_a_refresh_that_fails_offers_no_old_tools(hub, peer):
    server = peer()
    add_http(hub, server.url)
    assert hub.call("POST", "/remote/refresh", {})["failure"]["class"] == "stopped"  # never connected
    hub.call("POST", "/remote/connect", {})
    server.mode = "http:503"
    got = hub.call("POST", "/remote/refresh", {})
    assert got["ok"] is False and got["failure"]["class"] == "outage" and got["tools_count"] == 0
    assert Cards(hub).sync().bridge.registered == ()
    row = hub.row("remote")
    assert row["failure"]["class"] == "outage" and row["health"]["connected"] is False
    hub.call("POST", "/nobody/refresh", {}, status=404)


# ── revoke without stale grants ──────────────────────────────────────────────

CHANGES = {
    "revoke": [("POST", "/remote/revoke", {})],
    "edit": [("PATCH", "/remote", {"timeout": 25})],
    "sign out": [("DELETE", "/remote/oauth", None)],
    "remove and add again": [("DELETE", "/remote", None), ("ADD", "", None)],
}


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("synced", [False, True])
def test_an_approved_card_does_not_run_after(hub, peer, change, synced):
    server = peer()
    add_http(hub, server.url)
    hub.call("POST", "/remote/connect", {})
    cards = Cards(hub).sync()
    card = cards.ask("old")
    for method, path, body in CHANGES[change]:
        if method == "ADD":
            add_http(hub, server.url)
        else:
            hub.call(method, path, body)
    hub.call("POST", "/remote/connect", {})                         # up again, same definition
    if synced:
        cards.sync()
    assert cards.run(card)["status"] == "failed" and server.calls == []
    fresh = cards.sync().ask("new")
    assert cards.run(fresh)["status"] == "ok"
    assert [c["arguments"] for c in server.calls] == [{"line": "new"}]


def test_a_read_only_tool_offered_before_a_revoke_is_refused_after_it(hub, peer):
    server = peer()
    add_http(hub, server.url)
    hub.call("POST", "/remote/connect", {})
    cards = Cards(hub).sync()
    hub.call("POST", "/remote/revoke", {})
    hub.call("POST", "/remote/connect", {})
    out = cards.ask(tool="mcp__remote__look")
    assert out["ok"] is False and server.calls == []


def test_revoke_ends_consent_releases_and_shares_across_a_restart(hub, peer):
    server = peer()
    add_http(hub, server.url, require_tool_consent=True)
    hub.call("POST", "/remote/connect", {})
    tool = next(t for t in hub.row("remote")["tools"] if t["name"] == "send")
    hub.call("POST", "/remote/consent", {"tool": "send", "definition_digest": tool["definition_digest"],
                                         "duration": "once"})
    hub.mcp.servers["remote"].accepted_definitions = {"send": "a" * 64}
    scope.share(scope.KIND_MCP, "remote", guest="telegram:42")
    old = hub.mcp.servers["remote"].grant_id
    got = hub.call("POST", "/remote/revoke", {})
    assert got["ok"] is True and got["shares_withdrawn"] == 1 and "secrets_removed" not in got
    row = hub.row("remote")
    assert row["health"]["connected"] is False and row["consent_grants"].get("once_total", 0) == 0
    hub.restart()
    srv = hub.mcp.servers["remote"]
    assert srv.accepted_definitions == {} and srv.grant_id not in ("", old) and scope.list_shares() == []


def test_revoke_with_credentials_deletes_the_keys_and_says_what_it_could_not(hub, peer, monkeypatch):
    server = peer(need=f"Bearer {KEY}")
    add_http(hub, server.url, auth="api_key", secrets={"API_KEY": KEY})
    got = hub.call("POST", "/remote/revoke", {"credentials": True})
    assert got["ok"] is True and got["secrets_removed"] == 1
    assert hub.call("POST", "/remote/connect", {})["failure"]["class"] == "auth" and server.auths == []

    def broken(*a, **k):
        raise OSError("store")

    monkeypatch.setattr(manage, "withdraw_shares", broken)
    got = hub.call("POST", "/remote/revoke", {})
    assert got["ok"] is False and got["incomplete"] == ["shares_withdrawn"]
    assert "the guests' use of it could not be ended" in got["message"]
    assert hub.client.post("/api/admin/mcp/remote/revoke", json={}).status_code in (401, 403)


def _still_signed_in(hub, server) -> bool:
    """Whether the sign-in works after the next hub start."""
    reopen_store()
    server.auths.clear()
    return (oauth_client.has_tokens("remote") and hub.call("POST", "/remote/connect", {})["ok"] is True
            and set(server.auths) == {f"Bearer {TOKEN}"})


STILL_WORKS = "its sign-in could not be deleted and can still be used"


def test_a_revoke_that_could_not_delete_the_sign_in_says_so_and_works_when_repeated(hub, peer, monkeypatch):
    server = peer()
    add_http(hub, server.url, auth="oauth")
    sign_in(server.url)
    hub.call("POST", "/remote/connect", {})
    with monkeypatch.context() as full:
        store_refuses(full)
        got = hub.call("POST", "/remote/revoke", {"credentials": True})
    assert got["ok"] is False and got["incomplete"] == ["signed_out"] and STILL_WORKS in got["message"]
    assert got["signed_out"] is False and hub.row("remote")["oauth"]["signed_in"] is True
    assert hub.orch.intent_log.rows[-1]["metadata"]["incomplete"] == ["signed_out"]
    assert _still_signed_in(hub, server)                         # so the message is true
    got = hub.call("POST", "/remote/revoke", {"credentials": True})
    assert got["ok"] is True and got["signed_out"] is True and got["incomplete"] == []
    assert not _still_signed_in(hub, server)


def test_a_store_that_cannot_be_read_is_not_an_empty_one(hub, peer):
    server = peer()
    add_http(hub, server.url, auth="oauth")
    sign_in(server.url)
    path = catalog._store().path
    held = path.read_bytes()
    path.unlink()
    path.mkdir()                                                 # there, and not readable as a file
    got = hub.call("POST", "/remote/revoke", {"credentials": True})
    assert got["ok"] is False and got["incomplete"] == ["secrets_removed", "signed_out"]
    path.rmdir()
    path.write_bytes(held)
    assert _still_signed_in(hub, server)


def test_a_sign_out_that_could_not_delete_the_tokens_says_so_and_disconnects(hub, peer, monkeypatch):
    server = peer()
    add_http(hub, server.url, auth="oauth")
    sign_in(server.url)
    hub.call("POST", "/remote/connect", {})
    old = hub.mcp.servers["remote"].grant_id
    with monkeypatch.context() as full:
        store_refuses(full)
        got = hub.call("DELETE", "/remote/oauth", status=503)
    assert got["ok"] is False and got["error"] == "sign_out_failed" and STILL_WORKS in got["message"]
    assert hub.row("remote")["health"]["connected"] is False and hub.mcp.servers["remote"].grant_id != old
    assert "signed out; its tokens are deleted" not in got["message"] and _still_signed_in(hub, server)
    hub.call("DELETE", "/remote/oauth")
    assert not _still_signed_in(hub, server)


@pytest.mark.parametrize("auth, left", [("oauth", "signed_out"), ("api_key", "secrets_removed")])
def test_a_server_whose_access_could_not_be_deleted_is_kept_so_the_removal_can_be_repeated(
        hub, peer, monkeypatch, auth, left):
    server = peer()
    add_http(hub, server.url, auth=auth, **({"secrets": {"API_KEY": KEY}} if auth == "api_key" else {}))
    if auth == "oauth":
        sign_in(server.url)
    with monkeypatch.context() as full:
        store_refuses(full)
        got = hub.call("DELETE", "/remote")
    assert got["ok"] is False and got["removed"] is False and got["incomplete"] == [left]
    assert "not removed" in got["message"] and "remove it again" in got["message"]
    assert hub.row("remote")["name"] == "remote" and hub.saved[-1][0]["name"] == "remote"
    got = hub.call("DELETE", "/remote")
    assert got["ok"] is True and hub.mcp.servers == {} == {r["name"]: r for r in hub.saved[-1]}
    reopen_store()
    assert [n for n in catalog._store().names() if ".remote." in n] == []


@pytest.mark.parametrize("change", [("POST", "/remote/revoke", {}), ("DELETE", "/remote", None),
                                    ("DELETE", "/remote/oauth", None)])
def test_an_ended_grant_that_could_not_be_saved_is_not_called_ended(hub, peer, monkeypatch, change):
    add_http(hub, peer().url)

    def full():
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(hub.web, "_save_mcp_config", full)
    got = hub.call(*change)
    assert got["ok"] is False and got["incomplete"] == ["settings"]
    if change[1].endswith("/oauth"):
        # What the next start brings back is the old grant, not the deleted sign-in.
        assert got["signed_out"] is True and "undoes it" not in got["message"]
        assert "signed out" in got["message"] and "approval cards from before this" in got["message"]
    else:
        assert "the next start of the hub undoes it" in got["message"]


@pytest.mark.parametrize("managed", ["pinned list", "managed mode"])
def test_a_sign_out_works_where_the_server_list_is_managed(hub, peer, monkeypatch, tmp_path, managed):
    server = peer()
    add_http(hub, server.url, auth="oauth")
    sign_in(server.url)
    hub.call("POST", "/remote/connect", {})
    old = hub.mcp.servers["remote"].grant_id
    folder = tmp_path / "managed"
    folder.mkdir()
    if managed == "pinned list":
        (folder / "config.yaml").write_text(json.dumps({"mcp": {"servers": hub.saved[-1]}}), encoding="utf-8")
    else:
        (folder / ".managed").write_text("", encoding="utf-8")
    monkeypatch.setenv("NERVA_MANAGED_DIR", str(folder))
    monkeypatch.setattr(hub.web, "_save_mcp_config", REAL_SAVE)
    assert hub.call("POST", "/remote/revoke", {}, status=409)["error"] == "managed"   # the pin is real
    code, out, err = cli(hub, "logout", "remote")
    assert (code, err) == (0, "") and "'remote' signed out. Its sign-in is deleted here" in out
    assert "server list is managed" in out and "write its data folder" not in out
    assert not oauth_client.has_tokens("remote") and hub.mcp.servers["remote"].grant_id != old
    assert hub.row("remote")["health"]["connected"] is False


class Vendor:
    """The authorization server's revocation endpoint; it answers *status*, or what *status*
    says for that token."""

    def __init__(self, status):
        self.status, self.told = status, []

    async def close(self):
        return None


@pytest.mark.parametrize("status, confirmed", [(200, True), (503, False), (None, None)])
def test_the_owner_is_told_when_the_vendor_did_not_end_the_sign_in(hub, peer, monkeypatch, status, confirmed):
    server, vendor = peer(), Vendor(status)
    monkeypatch.setattr(oauth_client, "_post_form", _post_to(vendor))
    monkeypatch.setattr(oauth_client, "HTTP_FACTORY", lambda name: vendor)
    for path, method, body in (("/remote/revoke", "POST", {"credentials": True}), ("/remote/oauth", "DELETE", None),
                               ("/remote", "PATCH", {"auth": "none"}), ("/remote", "DELETE", None)):
        if "remote" not in hub.mcp.servers:
            add_http(hub, server.url, auth="oauth")
        sign_in(server.url, revoke_at=None if status is None else "https://auth.example.test/revoke")
        vendor.told.clear()
        got = hub.call(method, path, body)
        assert got["ok"] is True and got.get("oauth_revoked", got.get("revoked")) is confirmed
        assert ("did not confirm" in got["message"]) is (confirmed is not True), (path, got["message"])
        assert vendor.told == ([] if status is None else [RENEW, TOKEN])
        assert not oauth_client.has_tokens("remote")


def _post_to(vendor):
    async def post(client, url, data, *, auth=None):
        vendor.told.append(data["token"])
        return vendor.status[data["token"]] if isinstance(vendor.status, dict) else vendor.status, {}
    return post


@pytest.mark.parametrize("refused", ["refresh", "access"])
def test_one_token_the_vendor_would_not_end_is_not_a_confirmed_sign_out(hub, peer, monkeypatch, refused):
    server = peer()
    vendor = Vendor({TOKEN: 400 if refused == "access" else 200, RENEW: 400 if refused == "refresh" else 200})
    monkeypatch.setattr(oauth_client, "_post_form", _post_to(vendor))
    monkeypatch.setattr(oauth_client, "HTTP_FACTORY", lambda name: vendor)
    add_http(hub, server.url, auth="oauth")
    sign_in(server.url, revoke_at="https://auth.example.test/revoke")
    with monkeypatch.context() as full:
        store_refuses(full)
        got = hub.call("POST", "/remote/revoke", {"credentials": True})
    assert got["oauth_revoked"] is False and STILL_WORKS in got["message"]
    got = hub.call("DELETE", "/remote/oauth")
    assert vendor.told == [RENEW, TOKEN] * 2 and got["revoked"] is False and "did not confirm" in got["message"]


def test_a_failed_delete_still_asks_the_vendor_to_end_the_sign_in(hub, peer, monkeypatch):
    server, vendor = peer(), Vendor(200)
    monkeypatch.setattr(oauth_client, "_post_form", _post_to(vendor))
    monkeypatch.setattr(oauth_client, "HTTP_FACTORY", lambda name: vendor)
    add_http(hub, server.url, auth="oauth")
    sign_in(server.url, revoke_at="https://auth.example.test/revoke")
    store_refuses(monkeypatch)
    got = hub.call("POST", "/remote/revoke", {"credentials": True})
    assert vendor.told == [RENEW, TOKEN] and got["ok"] is False and got["oauth_revoked"] is True
    assert "could not be deleted here, though its server has ended it" in got["message"]


@pytest.mark.parametrize("late", ["refresh", "sign-in"])
def test_a_token_that_arrives_during_a_revoke_does_not_outlive_it(hub, peer, monkeypatch, late):
    server = peer()
    add_http(hub, server.url, auth="oauth")
    sign_in(server.url, token_at="https://auth.example.test/token")
    asked, answer = threading.Event(), threading.Event()

    async def slow(client, url, data, *, auth=None):
        asked.set()
        assert await asyncio.to_thread(answer.wait, 10)
        return 200, {"access_token": "late-7788-abc", "refresh_token": "late-9900-def"}

    monkeypatch.setattr(oauth_client, "_post_form", slow)
    if late == "refresh":
        oauth_client.mark_rejected("remote")

        def fetch():
            return hub.run(oauth_client.access_token, "remote", server.url)
    else:
        flow = oauth_client.Flow(**{**{f.name: "x" for f in dataclasses.fields(oauth_client.Flow)
                                       if f.default is dataclasses.MISSING
                                       and f.default_factory is dataclasses.MISSING},
                                    "server": "remote", "state": "st-12345678", "binding": "bind-12345678",
                                    "server_url": server.url, "issuer": "https://auth.example.test",
                                    "token_endpoint": "https://auth.example.test/token",
                                    "iss_required": False})
        oauth_client._FLOWS[flow.state] = flow

        def fetch():
            return hub.run(oauth_client.complete, flow.state, "code", flow.binding)
    got = []
    first = threading.Thread(target=fetch)
    second = threading.Thread(target=lambda: got.append(hub.call("POST", "/remote/revoke", {"credentials": True})))
    first.start()
    assert asked.wait(10)
    second.start()
    assert not wait_for(lambda: got, 0.3)                        # it waits for the answer in flight
    answer.set()
    first.join(10), second.join(10)
    assert got[0]["ok"] is True and not oauth_client.has_tokens("remote")


def test_an_edit_the_store_refuses_leaves_the_sign_in_and_the_keys(hub, peer, monkeypatch):
    first, second = peer(), peer()
    add_http(hub, first.url, auth="oauth", oauth={"client_id": "cid", "client_secret": "pin-8899-xxx"})
    sign_in(first.url)
    scope.share(scope.KIND_MCP, "remote")
    for edit in ({"auth": "api_key", "secrets": {"API_KEY": NEW_KEY}},
                 {"url": second.url, "auth": "api_key", "secrets": {"API_KEY": NEW_KEY}}):
        with monkeypatch.context() as full:
            store_refuses(full)
            got = hub.call("PATCH", "/remote", edit, status=503)
        assert got["error"] == "secret_store_unavailable" and "the sign-in are as they were" in got["message"]
        assert ("the guests' use of this server has ended" in got["message"]) is ("url" in edit)
        srv = hub.mcp.servers["remote"]
        assert srv.auth == "oauth" and srv.url == first.url and _still_signed_in(hub, first)
        assert catalog.read_secret("remote", "OAUTH_CLIENT_SECRET") == "pin-8899-xxx"
        assert catalog.read_secret("remote", "API_KEY") is None and second.auths == []


def test_an_edit_that_could_not_be_saved_stores_no_key_for_the_old_address(hub, peer, monkeypatch):
    first, second = peer(), peer()
    add_http(hub, first.url, auth="api_key", secrets={"API_KEY": KEY})

    def full():
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(hub.web, "_save_mcp_config", full)
    got = hub.call("PATCH", "/remote", {"url": second.url, "secrets": {"API_KEY": NEW_KEY}}, status=503)
    assert got["error"] == "not_saved" and hub.mcp.servers["remote"].url == first.url
    assert catalog.read_secret("remote", "API_KEY") == KEY


def test_removing_a_server_withdraws_the_guests_shares(hub, peer):
    add_http(hub, peer().url)
    scope.share(scope.KIND_MCP, "remote")
    assert hub.call("DELETE", "/remote")["shares_withdrawn"] == 1
    add_http(hub, peer().url)                                       # a new server of that name
    assert scope.list_shares() == []


def test_two_changes_at_once_do_not_cross(hub, peer):
    server = peer()
    add_http(hub, server.url)
    hub.call("POST", "/remote/connect", {})
    seen = hub.row("remote")["revision"]
    answers = []

    def edit(seconds):
        r = hub.client.patch("/api/admin/mcp/remote", json={"timeout": seconds, "revision": seen},
                             headers={"X-Admin-Token": "mcp-manage-admin"})
        answers.append((r.status_code, seconds))

    threads = [threading.Thread(target=edit, args=(n,)) for n in (21, 22, 23)]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    won = [n for status, n in answers if status == 200]
    assert len(won) == 1 and sorted(s for s, _ in answers) == [200, 409, 409]
    assert hub.mcp.servers["remote"].options["timeout"] == won[0]


def test_a_server_an_editor_handed_over_cannot_be_edited_or_revoked_here(hub, peer):
    add_http(hub, peer().url)
    hub.mcp.servers["remote"].session_scope = "acp:1"
    for method, path in (("PATCH", "/remote"), ("POST", "/remote/revoke"), ("POST", "/remote/probe")):
        assert hub.call(method, path, {}, status=409)["error"] == "session_server"


def test_the_sdk_fake_connects_as_a_local_server_and_its_refresh_is_clean(hub):
    hub.call("POST", "", {"name": "local", "command": stdio("tools")})
    assert hub.call("POST", "/local/connect", {})["ok"] is True
    got = hub.call("POST", "/local/refresh", {})
    assert got["ok"] is True and got["added"] == got["removed"] == got["changed"] == []


# ── a server without ping, and one that refuses us (D41): a separate server process ──────────

@pytest.fixture
def other(hub, tmp_path):
    """An MCP server in a process of its own that writes down every request it gets."""
    folder = tmp_path / "other"
    folder.mkdir()
    made = EraPeer(folder)
    yield made
    hub.run(made.stop)


def _passes(hub, count: int = 6) -> list[dict]:
    """What the supervisor does in *count* passes, an hour apart."""
    return [hub.run(hub.mcp.tick, time.time() + 3600 * (n + 1)) for n in range(count)]


@pytest.mark.parametrize("code", [-32601, -32602, -32000])
def test_a_server_without_ping_keeps_its_tools_and_no_check_ever_calls_one(hub, other, code):
    hub.call("POST", "", {"name": "local", "command": other.command(f"--no-ping={code}"), "trust": "full"})
    assert hub.call("POST", "/local/connect", {})["ok"] is True
    process = hub.mcp.servers["local"]._proc.pid
    before = [t["name"] for t in hub.row("local")["tools"]]
    assert "read" in before and _passes(hub, 3) == [{"local": "ping_ok"}] * 3
    row = hub.row("local")
    assert row["connected"] is True and row["failure"] is None and [t["name"] for t in row["tools"]] == before
    assert hub.mcp.servers["local"]._proc.pid == process and other.methods().count("initialize") == 1
    assert other.methods().count("ping") == 3 and "tools/call" not in other.methods()
    assert Cards(hub).sync().ask(tool="mcp__local__read")["ok"] is True
    # One whose program ended is still started again.
    ended = hub.mcp.servers["local"]._proc
    ended.kill()
    hub.run(ended.wait)
    assert _passes(hub, 2) == [{}, {"local": "reconnected"}]


@pytest.mark.parametrize("rule,asked", [
    ("401", ["initialize"]), ("403", ["initialize"]), ("403 * -32000", ["initialize"]),
    ("403 tools/list", ["initialize", "notifications/initialized", "tools/list"]),
    ("401 tools/list", ["initialize", "notifications/initialized", "tools/list"])])
def test_a_server_that_denies_access_is_asked_once_and_not_again_until_the_owner_acts(hub, other, rule, asked):
    add_http(hub, hub.run(other.start))
    other.deny(rule)
    got = hub.call("POST", "/remote/connect", {})
    status = rule.split()[0]
    assert got["ok"] is False and got["failure"]["class"] == "auth"
    assert got["reason"] == ("unauthorized" if status == "401" else "access_denied")
    asked_for = [m for m in other.methods() if m != "DELETE"]
    assert asked_for == asked
    # Neither the supervisor nor a call the model makes tries it again.
    assert _passes(hub) == [{}] * 6
    refused = hub.run(lambda: hub.mcp.call_tool("read", {}, server="remote"))
    assert "error" in refused
    assert [m for m in other.methods() if m != "DELETE"] == asked
    row = hub.row("remote")
    assert row["health"]["state"] == "refused" and row["health"]["next_retry_in_s"] is None
    assert row["failure"]["class"] == "auth" and row["failure"]["fix"].endswith("then connect again.")
    # The owner does.
    other.deny(None)
    assert hub.call("POST", "/remote/connect", {})["ok"] is True and hub.row("remote")["failure"] is None
    assert "tools/call" not in other.methods()


def test_a_server_that_is_only_busy_is_still_tried_again(hub, other):
    add_http(hub, hub.run(other.start))
    other.deny("503")
    assert hub.call("POST", "/remote/connect", {})["failure"]["class"] == "outage"
    other.deny(None)
    assert _passes(hub, 1) == [{"remote": "reconnected"}]


@pytest.mark.parametrize("answer,ends,initializes", [
    ((200, {"access_token": "new-1122-abc"}), None, 2),                       # renewed and accepted
    ((200, {"access_token": "new-but-refused"}), "unauthorized", 2),
    ((400, {"error": "invalid_grant"}), "reauth_required", 1),
    ((401, {"error": "invalid_client"}), "reauth_required", 1),
    ((401, {"error": "access_denied"}), "reauth_required", 1),
    ((403, {}), "reauth_required", 1),
    ((200, {"error": "bad_refresh_token"}), "reauth_required", 1),            # not every vendor keeps to the RFC
    ((200, {}), "refresh_failed", 1),
    ((400, {"error": "temporarily_unavailable"}), "refresh_failed", 1),
    ((429, {"error": "rate_limited"}), "refresh_failed", 1),
    ((503, {}), "refresh_failed", 1)])
def test_a_refused_sign_in_is_renewed_once_and_only_a_failed_renewal_is_tried_again(
        hub, other, monkeypatch, answer, ends, initializes):
    renewals = []

    async def token_endpoint(client, url, data, *, auth=None):
        renewals.append(data["grant_type"])
        return answer

    monkeypatch.setattr(oauth_client, "_post_form", token_endpoint)
    url = hub.run(other.start, "--bearer", "new-1122-abc")
    add_http(hub, url, auth="oauth")
    sign_in(url, token_at="https://auth.example.test/token")
    got = hub.call("POST", "/remote/connect", {})
    assert got["ok"] is (ends is None) and got.get("reason") == ends and renewals == ["refresh_token"]
    assert other.methods().count("initialize") == initializes
    if ends is None:
        return
    assert got["failure"]["class"] == "auth"
    _passes(hub, 3)
    if ends == "refresh_failed":                      # the vendor's token service may come back
        assert len(renewals) == 4 and hub.row("remote")["health"]["state"] != "refused"
        assert "could not be renewed" in got["failure"]["message"]
    else:
        assert renewals == ["refresh_token"] and hub.row("remote")["health"]["state"] == "refused"
    assert other.methods().count("initialize") == initializes


def _token_endpoint(monkeypatch, answer):
    async def renew(client, url, data, *, auth=None):
        return answer()

    monkeypatch.setattr(oauth_client, "_post_form", renew)


def test_a_sign_in_finished_while_the_old_one_was_being_refused_is_used(hub, other, monkeypatch):
    url = hub.run(other.start, "--bearer", "new-1122-abc")
    add_http(hub, url, auth="oauth")
    sign_in(url, token_at="https://auth.example.test/token")

    def answer():
        # The owner's new sign-in lands here, while the hub still renews the old one.
        oauth_client._store().set("mcp.oauth.remote.access", "new-1122-abc")
        signed_in(hub.orch, {"server": "remote"}, via="hub")
        return 400, {"error": "invalid_client"}

    _token_endpoint(monkeypatch, answer)
    assert hub.call("POST", "/remote/connect", {})["ok"] is False
    assert _passes(hub, 1) == [{"remote": "reconnected"}]


def test_a_refresh_refused_for_the_sign_in_is_not_reported_as_an_outage(hub, other, monkeypatch):
    url = hub.run(other.start)
    add_http(hub, url, auth="oauth")
    sign_in(url, token_at="https://auth.example.test/token")
    _token_endpoint(monkeypatch, lambda: (503, {}))
    assert hub.call("POST", "/remote/connect", {})["ok"] is True
    other.deny("401")
    assert hub.call("POST", "/remote/refresh", {})["failure"]["class"] == "auth"
    row = hub.row("remote")
    assert row["failure"]["reason"] == row["last_failure"]["reason"] == "refresh_failed"
    assert row["failure"]["class"] == "auth" and row["health"]["state"] == "backoff"


def test_a_key_sent_in_a_header_of_an_older_saved_server_that_is_refused_ends_the_connection(hub, peer):
    server = peer()
    add_http(hub, server.url)
    hub.saved.append([{**hub.saved[-1][0], "headers": {"X-Api-Key": KEY}}])
    hub.restart()
    assert hub.call("POST", "/remote/connect", {})["ok"] is True and server.headers[-1]["x-api-key"] == KEY
    cards = Cards(hub).sync()
    server.need = "another key"
    assert cards.ask(tool="mcp__remote__look")["ok"] is False
    asked = len(server.auths)
    assert hub.row("remote")["health"]["state"] == "refused" and _passes(hub, 2) == [{}] * 2
    assert cards.ask(tool="mcp__remote__look")["ok"] is False and len(server.auths) == asked


def test_a_key_taken_back_during_use_ends_the_connection_and_one_refused_call_does_not(hub, other):
    url = hub.run(other.start, "--bearer", KEY)
    add_http(hub, url, auth="api_key", secrets={"API_KEY": KEY})
    assert hub.call("POST", "/remote/connect", {})["ok"] is True
    cards = Cards(hub).sync()
    other.deny("403 tools/call")
    assert cards.ask(tool="mcp__remote__read")["ok"] is False
    row = hub.row("remote")
    assert row["connected"] is True and row["tools"] and _passes(hub, 2) == [{}] * 2
    other.deny(None)
    assert cards.ask(tool="mcp__remote__read")["ok"] is True

    other.revoke()
    assert cards.ask(tool="mcp__remote__read")["ok"] is False
    row = hub.row("remote")
    assert row["connected"] is False and row["health"]["state"] == "refused" and row["failure"]["class"] == "auth"
    before = len(other.rows())
    assert _passes(hub, 3) == [{}] * 3 and len(other.rows()) == before
    assert cards.ask(tool="mcp__remote__read")["ok"] is False and len(other.rows()) == before


# ── what stands beside each server in the panel (D08) ────────────────────────────────────────

def test_the_list_says_when_and_why_a_server_last_failed_even_once_it_works_again(hub, peer):
    server = peer("http:503", need=None)
    add_http(hub, server.url)
    assert hub.row("remote")["last_failure"] is None and not hub.row("remote")["origin"]
    hub.call("POST", "/remote/connect", {})
    row = hub.row("remote")
    assert row["last_failure"]["reason"] == row["failure"]["reason"] and row["last_failure"]["at"] > 0
    server.mode = "ok"
    hub.call("POST", "/remote/connect", {})
    row = hub.row("remote")
    assert row["failure"] is None and row["connected"] is True
    assert row["last_failure"]["class"] == "outage" and row["last_failure"]["detail"] == "http_status:503"
