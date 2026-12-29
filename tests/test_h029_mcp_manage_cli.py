"""H029 — manage a remote MCP server from ``nerva mcp`` and tell an auth failure from a
configuration one from an outage: the real verbs over the hub's real routes, against real
loopback endpoints."""
from __future__ import annotations

import json
import socket
import ssl

import pytest

from agents.core.mcp import catalog, manage
from tests.mcp_manage_world import HttpMCP, cli, hub_app, reopen_store, script, stdio, store_refuses

KEY = "alpha-000111-key"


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


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.parametrize("mode,kind,said", [
    ("http:401", "auth", "refused the sign-in or the key"),
    ("http:403", "auth", "HTTP 403"),
    ("http:404", "configuration", "no MCP endpoint at this address"),
    ("http:405", "configuration", "HTTP 405"),
    ("http:307", "configuration", "address moved"),
    ("html", "configuration", "not an MCP server"),
    ("refuse", "configuration", "refused the connection"),
    ("http:500", "outage", "HTTP 500"),
    ("http:503", "outage", "cannot serve now"),
    ("http:429", "outage", "HTTP 429"),
    ("old_version", "incompatible", "version"),
])
def test_a_remote_servers_failure_is_told_apart(hub, peer, mode, kind, said):
    assert cli(hub, "add", "--unchecked", "remote", "--url", peer(mode).url)[0] == 0
    for verb in ("test", "connect"):
        code, out, err = cli(hub, verb, "remote")
        assert code == 1 and out == "" and f"  {kind}: " in err and said in err and "  to do: " in err
    code, out, _ = cli(hub, "list")
    assert code == 0 and f"failed: {kind}" in out
    assert f"{kind}: " in cli(hub, "logs", "remote")[1]


def test_a_server_that_is_down_is_an_outage_and_comes_back(hub, peer):
    port = _free_port()
    cli(hub, "add", "--unchecked", "remote", "--url", f"http://127.0.0.1:{port}/mcp")
    code, _, err = cli(hub, "connect", "remote")
    assert code == 1 and "  outage: Nothing accepts connections" in err
    peer(port=port)
    code, out, _ = cli(hub, "reconnect", "remote")
    assert code == 0 and "connected, 2 tools" in out
    assert "failed" not in cli(hub, "list")[1]


def test_a_server_that_dies_during_use_is_an_outage(hub, peer):
    server = peer()
    cli(hub, "add", "--unchecked", "remote", "--url", server.url)
    assert cli(hub, "connect", "remote")[0] == 0
    server.close()
    server.close = lambda: None
    code, _, err = cli(hub, "refresh", "remote")
    assert code == 1 and "  outage: " in err
    assert "failed: outage" in cli(hub, "list")[1]


@pytest.mark.parametrize("command,kind,said", [
    ("no-such-program-h029 --stdio", "configuration", "not installed on the hub"),
    ("cat a | sh", "configuration", "shell character"),
])
def test_a_local_command_that_cannot_start_is_configuration(hub, command, kind, said):
    cli(hub, "add", "--unchecked", "local", "--command", command)
    code, _, err = cli(hub, "connect", "local")
    assert code == 1 and f"  {kind}: " in err and said in err


def test_a_local_program_without_its_key_is_auth_and_with_it_configuration(hub, tmp_path):
    cmd = script(tmp_path, "quits.py", "import sys\nsys.stderr.write('need ACME_KEY\\n')\nsys.exit(3)\n")
    assert cli(hub, "add", "--unchecked", "local", "--command", cmd, "--secret", "ACME_KEY", stdin=KEY + "\n")[0] == 0
    assert "  configuration: " in cli(hub, "connect", "local")[2]
    catalog.delete_secrets("local")
    code, _, err = cli(hub, "test", "local")
    assert code == 1 and "  auth: " in err and "ACME_KEY" in err and "| need ACME_KEY" in err


def test_a_silent_local_server_is_an_outage(hub):
    cli(hub, "add", "--unchecked", "local", "--command", stdio("hang"), "--connect-timeout", "1")
    code, _, err = cli(hub, "connect", "local")
    assert code == 1 and "  outage: " in err


def test_an_untrusted_certificate_is_configuration_not_an_outage():
    from agents.core.mcp.http_transport import _failure_of

    inner = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] self-signed")
    outer = RuntimeError("connect")
    outer.__cause__ = inner
    assert _failure_of(outer) == "tls_untrusted"
    assert manage.explain("handshake_failed", "tls_untrusted")["class"] == "configuration"
    assert manage.explain("handshake_failed", "dns_failed")["class"] == "outage"
    assert manage.explain("oauth_required")["class"] == manage.explain("reauth_required")["class"] == "auth"
    assert manage.explain("a word nobody listed")["class"] == "outage" and manage.explain(None) is None


def test_the_whole_life_of_a_remote_server_from_the_terminal(hub, peer):
    server = peer(need=f"Bearer {KEY}")
    code, out, err = cli(hub, "add", "--unchecked", "remote", "--url", server.url, "--secret", "API_KEY", "--trust", "full",
                         "--test", stdin="wrong-key-0001\n")
    assert code == 1 and "  auth: " in err and "nothing was saved" in err and hub.mcp.servers == {}
    code, out, err = cli(hub, "add", "--unchecked", "remote", "--url", server.url, "--secret", "API_KEY", "--trust", "full",
                         "--test", stdin=KEY + "\n")
    assert code == 0 and KEY not in out + err and catalog.read_secret("remote", "API_KEY") == KEY
    assert cli(hub, "connect", "remote")[0] == 0
    code, out, _ = cli(hub, "tools", "remote")
    assert code == 0 and "look" in out and "read-only" in out and "may make changes" in out
    server.tools = server.tools[:1]
    code, out, _ = cli(hub, "refresh", "remote")
    assert code == 0 and "removed send" in out
    assert cli(hub, "edit", "remote", "--url", server.url + "x", "--timeout", "20")[0] == 0   # same origin
    assert hub.mcp.servers["remote"].options["timeout"] == 20
    assert cli(hub, "configure", "remote", "--deny", "look")[0] == 0
    code, out, _ = cli(hub, "revoke", "remote", "--credentials")
    assert code == 0 and "revoked" in out and catalog.read_secret("remote", "API_KEY") is None
    code, _, err = cli(hub, "connect", "remote")
    assert code == 1 and "  auth: A key this server needs is not set." in err
    assert cli(hub, "disconnect", "remote")[0] == 0 and cli(hub, "remove", "remote")[0] == 0
    assert hub.mcp.servers == {} and "no MCP servers" in cli(hub, "list")[1]


def test_an_edit_that_fails_its_test_is_not_saved(hub, peer):
    good, bad = peer(), peer("http:404")
    cli(hub, "add", "--unchecked", "remote", "--url", good.url)
    code, _, err = cli(hub, "edit", "remote", "--url", bad.url, "--test")
    assert code == 1 and "  configuration: " in err and "nothing was saved" in err
    assert hub.mcp.servers["remote"].url == good.url


def test_json_output_carries_the_class_and_the_exit_code(hub, peer):
    cli(hub, "add", "--unchecked", "remote", "--url", peer("http:401").url)
    code, out, _ = cli(hub, "test", "remote", "--json")
    assert code == 1 and json.loads(out)["failure"]["class"] == "auth"
    code, out, _ = cli(hub, "logs", "remote", "--json")
    assert code == 0 and json.loads(out)["server"] == "remote"


@pytest.mark.parametrize("verb, says", [
    (("revoke", "remote", "--credentials"), "not all of its access is revoked"),
    (("logout", "remote"), "then sign out again"),
    (("remove", "remote"), "disconnected but not removed"),
])
def test_a_sign_in_that_could_not_be_deleted_is_a_failure_with_what_to_do(hub, peer, monkeypatch, verb, says):
    from tests.test_h150_h205_mcp_owner_surface import sign_in

    url = peer().url
    cli(hub, "add", "--unchecked", "remote", "--url", url, "--auth", "oauth")
    sign_in(url)
    with monkeypatch.context() as full:
        store_refuses(full)
        code, out, err = cli(hub, *verb)
    assert code == 1 and out == "" and says in err
    assert "its sign-in could not be deleted and can still be used" in err
    reopen_store()
    assert catalog._store().get("mcp.oauth.remote.access")
    code, out, err = cli(hub, *verb)                              # the way out it names
    assert code == 0 and err == "" and "could not" not in out
    assert catalog._store().get("mcp.oauth.remote.access") is None


def test_a_refused_edit_is_told_in_the_hubs_sentence(hub, peer, monkeypatch):
    cli(hub, "add", "--unchecked", "remote", "--url", peer().url, "--secret", "API_KEY", stdin=KEY + "\n")
    store_refuses(monkeypatch)
    code, _, err = cli(hub, "edit", "remote", "--secret", "API_KEY", stdin="other-key-0002\n")
    assert code == 1 and "The stored secrets and the sign-in are as they were" in err


def test_wrong_use_is_refused_in_words(hub, peer):
    url = peer().url
    code, _, err = cli(hub, "add", "--unchecked", "remote", "--url", url, "--secret", "API_KEY=" + KEY)
    assert code == 2 and "never typed here" in err and KEY not in err
    assert cli(hub, "add", "--unchecked", "remote", "--url", url, "--secret", "API_KEY", stdin="\n")[0] == 2
    assert cli(hub, "add", "--unchecked", "remote")[0] == 2
    assert hub.mcp.servers == {}
    cli(hub, "add", "--unchecked", "remote", "--url", url)
    assert cli(hub, "edit", "remote")[0] == 2
    for verb in ("test", "connect", "refresh", "tools", "logs", "revoke", "remove"):
        code, _, err = cli(hub, verb, "nobody")
        assert code == 1 and "not found" in err, verb


def test_a_hostile_server_writes_no_control_characters_to_the_terminal(hub, peer):
    server = peer()
    server.tools = [{"name": "a\x1b[2Jb", "description": "x\x1b]0;t\x07y", "inputSchema": {"type": "object"}}]
    cli(hub, "add", "--unchecked", "remote", "--url", server.url)
    out = "".join(cli(hub, "test", "remote")[1:]) + "".join(cli(hub, "logs", "remote")[1:])
    assert "\x1b" not in out and "\x07" not in out
