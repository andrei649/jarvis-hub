"""H550: who the hub is to a remote MCP server's sign-in.

A document the owner published names the hub where the server takes one, so nothing is registered there. Where the
document does not serve, the hub registers itself as before. With each identity the return address is the one the
identity names, and a callback with another state or from another session is refused.
"""
from __future__ import annotations

import json
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from agents.core.mcp import oauth_client as oc
from tests.test_mcp_g9_catalog_oauth import _HDR, _add_http, _cli, _Hub, hub, world  # noqa: F401

DOCUMENT = "https://id.example.test/nerva-client.json"
HUB_RETURN = "https://hub.local/api/oauth/mcp/callback"
PORT_RETURN = f"http://127.0.0.1:{oc.DOCUMENT_PORT}/callback"


@pytest.fixture
def published(world, monkeypatch):  # noqa: F811
    """The owner has published the document, and the server's authorization server takes one."""
    from agents.core import settings_db

    real, value = settings_db.get_value, {"url": DOCUMENT}
    monkeypatch.setattr(settings_db, "get_value", lambda category, key, *rest, **kw: (
        value["url"] if (category, key) == ("mcp", "client_metadata_url") else real(category, key, *rest, **kw)))
    world.meta_overrides = {"client_id_metadata_document_supported": True}
    world.pages[DOCUMENT] = oc.client_document(DOCUMENT, "https://hub.local")
    world.client_id = DOCUMENT
    return value


@pytest.fixture
def port(world, published, monkeypatch):  # noqa: F811
    """A free port in place of the document's own, which another program on this machine may use."""
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        monkeypatch.setattr(oc, "DOCUMENT_PORT", probe.getsockname()[1])
    world.pages[DOCUMENT] = oc.client_document(DOCUMENT, "https://hub.local")
    return oc.DOCUMENT_PORT


def start(hub, redirect: str = HUB_RETURN):  # noqa: F811
    body = {"redirect": "hub"} if redirect == HUB_RETURN else {"redirect": "loopback", "redirect_uri": redirect}
    answer = hub.client.post("/api/admin/mcp/remote/oauth/start", json=body, headers=_HDR)
    return answer.json() | {"status": answer.status_code}


def client_of(started: dict) -> str:
    return parse_qs(urlsplit(started["authorization_url"]).query)["client_id"][0]


def finish(hub, started: dict, *, state: str | None = None, binding: str | None = None):  # noqa: F811
    code, real_state = hub.world.authorize(started["authorization_url"])
    return hub.client.post("/api/admin/mcp/remote/oauth/callback", headers=_HDR, json={
        "state": state or real_state, "code": code, "binding": binding or started["binding"]})


def registered(world) -> int:  # noqa: F811
    return getattr(world, "registrations", 0)


def come_back(hub, started: dict, error: str, via: str):  # noqa: F811
    """The authorization page sends the browser back with *error*, through the hub's address or the relay."""
    if via == "hub":
        return hub.client.get(HUB_RETURN, params={"error": error, "state": started["state"]})
    return hub.client.post("/api/admin/mcp/remote/oauth/callback", headers=_HDR, json={
        "state": started["state"], "binding": started["binding"], "error": error})


def returns_in_a_moment(started: dict, **query) -> None:
    """The browser comes back to the terminal's listener with *query*."""
    import threading
    import time
    import urllib.request

    def go():
        time.sleep(0.2)
        address = f"{started['redirect_uri']}?{urlencode({'state': started['state'], **query})}"
        urllib.request.urlopen(address, timeout=5).read()  # nosec B310

    threading.Thread(target=go, daemon=True).start()


@pytest.mark.parametrize("returns", [HUB_RETURN, PORT_RETURN])
def test_the_document_is_the_identity_and_nothing_is_registered(hub, world, published, returns):  # noqa: F811
    _add_http(hub)
    started = start(hub, returns)
    assert client_of(started) == DOCUMENT and registered(world) == 0
    # The identity does not loosen the callback: another state, or another session, is refused and burns nothing.
    assert finish(hub, started, state="f" * 43).json()["error"] == "unknown_state"
    assert finish(hub, started, binding="b" * 43).json()["error"] == "binding_mismatch"
    assert finish(hub, started).status_code == 200 and oc.has_tokens("remote")
    sent = [parse_qs(r.content.decode()) for r in world.requests if r.url.path == "/token"]
    assert [form["client_id"] for form in sent] == [[DOCUMENT]] and "client_secret" not in sent[0]
    assert sent[0]["redirect_uri"] == [returns]
    assert finish(hub, started).json()["error"] == "unknown_state"                 # once


@pytest.mark.parametrize("why", ["not published", "names another", "misses the address", "is no document", "server takes none"])
def test_a_document_that_does_not_serve_is_not_used_and_the_hub_registers(hub, world, published, why):  # noqa: F811
    page = world.pages[DOCUMENT]
    world.pages[DOCUMENT] = {"names another": page | {"client_id": "https://id.example.test/other.json"},
                             "misses the address": page | {"redirect_uris": [PORT_RETURN]},
                             "is no document": ["not", "an", "object"], "server takes none": page}.get(why)
    if why == "not published":
        del world.pages[DOCUMENT]
    if why == "server takes none":
        world.meta_overrides = {}
    world.client_id = "cid-1"
    _add_http(hub)
    started = start(hub)
    assert client_of(started) == "cid-1" and registered(world) == 1
    assert finish(hub, started).status_code == 200


def test_without_registration_the_reason_names_the_document_and_the_way_out(hub, world, published):  # noqa: F811
    world.registration = False
    world.pages[DOCUMENT] = oc.client_document(DOCUMENT)                            # published before the hub had this address
    _add_http(hub)
    answer = start(hub)
    assert answer["error"] == "client_document_unusable" and "nerva mcp identity" in answer["message"]
    assert HUB_RETURN in answer["message"] and not oc.pending("remote")


def test_a_server_that_refuses_the_document_is_registered_with_at_the_next_try(hub, world, published):  # noqa: F811
    world.client_id = "cid-1"                                                      # says it takes one, and does not
    _add_http(hub)
    refused = finish(hub, start(hub))
    assert refused.json()["error"] == "client_document_refused" and not oc.has_tokens("remote")
    again = start(hub)
    assert client_of(again) == "cid-1" and registered(world) == 1 and finish(hub, again).status_code == 200
    # A document at another address is another identity, and is tried.
    other = "https://id.example.test/second.json"
    published["url"], world.client_id = other, other
    world.pages[other] = oc.client_document(other, "https://hub.local")
    assert client_of(start(hub)) == other
    # Removing the server forgets the refusal too.
    assert hub.client.delete("/api/admin/mcp/remote", headers=_HDR).status_code == 200
    assert oc._read("remote", "document_refused") is None


@pytest.mark.parametrize("via", ["hub", "relay"])
@pytest.mark.parametrize("error", ["unauthorized_client", "invalid_client", "invalid_request", "invalid_client_metadata"])
def test_a_document_refused_on_the_sign_in_page_is_registered_with_at_the_next_try(hub, world, published, error, via):  # noqa: F811
    world.client_id = "cid-1"
    _add_http(hub)
    started = start(hub)
    # The word of someone who did not start it, or of another issuer, changes nothing.
    assert hub.client.post("/api/admin/mcp/remote/oauth/callback", headers=_HDR, json={
        "state": started["state"], "binding": "b" * 43, "error": error}).json()["error"] == "binding_mismatch"
    refused = come_back(hub, started, error, via)
    assert refused.status_code == 400 and "not approved" not in refused.text
    assert error in refused.text and "Start again" in refused.text
    again = start(hub)
    assert client_of(again) == "cid-1" and registered(world) == 1 and finish(hub, again).status_code == 200


@pytest.mark.parametrize("error", ["access_denied", "server_error", "invalid_scope", "<b>no</b>"])
def test_another_answer_of_the_sign_in_page_keeps_the_document_and_is_said_as_it_is(hub, world, published, error):  # noqa: F811
    _add_http(hub)
    page = come_back(hub, start(hub), error, "hub")
    assert page.status_code == 400 and ("not approved" in page.text) == (error == "access_denied")
    assert (error in page.text) == (error in ("server_error", "invalid_scope")) and "&lt;b" not in page.text
    again = start(hub)
    assert client_of(again) == DOCUMENT and registered(world) == 0 and finish(hub, again).status_code == 200


def test_a_refusal_only_the_browser_saw_is_answered_by_clearing_the_address(hub, world, published):  # noqa: F811
    _add_http(hub)
    assert [client_of(start(hub)) for _ in range(2)] == [DOCUMENT, DOCUMENT] and registered(world) == 0
    published["url"], world.client_id = "", "cid-1"
    again = start(hub)
    assert client_of(again) == "cid-1" and registered(world) == 1 and finish(hub, again).status_code == 200


def test_a_refused_document_is_offered_again_where_nothing_else_can_serve(hub, world, published):  # noqa: F811
    world.registration = False
    _add_http(hub)
    refused = come_back(hub, start(hub), "invalid_client", "relay").json()
    assert refused["error"] == "client_document_refused" and "no registration" in refused["message"]
    again = start(hub)                                                              # the owner put the page right meanwhile
    assert client_of(again) == DOCUMENT and finish(hub, again).status_code == 200


def test_a_refusal_after_the_servers_review_ended_leaves_nothing_behind(hub, world, published, monkeypatch):  # noqa: F811
    _add_http(hub)
    started = start(hub)
    monkeypatch.setattr(oc, "_staged", lambda server: object())                     # H549: another review holds the name now
    assert come_back(hub, started, "invalid_client", "relay").json()["error"] == "review_closed"
    assert oc._read("remote", "document_refused") is None


def test_a_client_the_server_forgot_is_registered_anew_at_the_next_try(hub, world):  # noqa: F811
    _add_http(hub)
    first = start(hub)
    assert client_of(first) == "cid-1" and client_of(start(hub)) == "cid-1" and registered(world) == 1
    world.client_id = "cid-2"                                                       # it no longer takes cid-1
    refused = finish(hub, start(hub))
    assert refused.json()["error"] == "client_registration_refused" and "Start again" in refused.json()["message"]
    start(hub)
    assert registered(world) == 2


def test_the_secret_of_an_earlier_registration_is_not_sent_beside_the_document(hub, world, published, monkeypatch):  # noqa: F811
    import asyncio

    import httpx

    answer = world.handle
    monkeypatch.setattr(world, "handle", lambda request: httpx.Response(201, json={
        "client_id": "cid-1", "client_secret": "cs-1"}) if request.url.path == "/register" else answer(request))

    def renewal() -> dict:
        world.refresh = {"rt-1": ("at-2", "rt-2")}
        token, reason = asyncio.run(oc.access_token("remote", "https://mcp.example.test/mcp", rejected=oc._read("remote", "access")))
        assert token == "at-2", reason
        return parse_qs([r for r in world.requests if r.url.path == "/token"][-1].content.decode())

    published["url"], world.client_id = "", "cid-1"
    _add_http(hub)
    assert finish(hub, start(hub)).status_code == 200
    assert renewal()["client_secret"] == ["cs-1"]                                   # its own client's is sent
    published["url"] = world.client_id = DOCUMENT                                   # the owner publishes a document, and signs in again
    assert finish(hub, start(hub)).status_code == 200
    form = renewal()
    assert form["client_id"] == [DOCUMENT] and "client_secret" not in form


def test_the_terminal_names_the_port_that_the_document_needs_at_a_server_registered_with_before(hub, world, published, port):  # noqa: F811
    published["url"], world.client_id = "", "cid-1"
    _add_http(hub)
    assert finish(hub, start(hub, "http://127.0.0.1:45555/callback")).status_code == 200
    published["url"] = world.client_id = DOCUMENT
    world.registration = False                                                      # it takes documents only from now on
    login = ["mcp", "login", "remote", "--no-browser"]
    code, _out, err = _cli(_Hub(hub.client), login)
    assert code != 0 and f"nerva mcp login remote --port {port}" in err
    code, _out, err = _cli(_Hub(hub.client, on_start=lambda started: returns_in_a_moment(
        started, code=world.authorize(started["authorization_url"])[0])), [*login, "--port", str(port)])
    assert code == 0 and registered(world) == 1, err


def test_the_terminal_listens_at_the_address_the_document_names(hub, world, published, port):  # noqa: F811
    world.registration = False
    world.pages[DOCUMENT] = oc.client_document(DOCUMENT)
    _add_http(hub)

    def browser(started):
        code, _state = world.authorize(started["authorization_url"])
        assert started["redirect_uri"] == f"http://127.0.0.1:{port}/callback"
        returns_in_a_moment(started, code=code)

    code, _out, err = _cli(_Hub(hub.client, on_start=browser), ["mcp", "login", "remote", "--no-browser"])
    assert code == 0, err
    assert oc.has_tokens("remote") and registered(world) == 0


def test_the_terminal_says_that_the_document_was_refused_and_signs_in_at_the_next_try(hub, world, published, port):  # noqa: F811
    world.client_id = "cid-1"
    _add_http(hub)
    clients = []

    def browser(started):
        clients.append(client_of(started))
        if clients[-1] == DOCUMENT:
            returns_in_a_moment(started, error="unauthorized_client")
        else:
            returns_in_a_moment(started, code=world.authorize(started["authorization_url"])[0])

    login = ["mcp", "login", "remote", "--no-browser"]
    code, _out, err = _cli(_Hub(hub.client, on_start=browser), login)
    assert code != 0 and "unauthorized_client" in err and "Start again" in err and not oc.has_tokens("remote")
    code, _out, err = _cli(_Hub(hub.client, on_start=browser), login)
    assert code == 0, err
    assert clients == [DOCUMENT, "cid-1"] and registered(world) == 1 and oc.has_tokens("remote")


def test_the_terminal_names_the_port_in_use_when_the_server_knows_no_other(hub, world, published, port):  # noqa: F811
    import socket

    _add_http(hub)
    login = ["mcp", "login", "remote", "--no-browser"]
    with socket.socket() as other:
        other.bind(("127.0.0.1", port))
        other.listen()
        world.registration = False
        code, _out, err = _cli(_Hub(hub.client), login)
        assert code != 0 and f"127.0.0.1:{port}" in err and "in use" in err
        assert "nerva mcp identity" not in err                                       # the document is not what is wrong
        # A port the owner typed is not the server's: the hub's own reason is shown.
        code, _out, err = _cli(_Hub(hub.client), [*login, "--port", str(port)])
        assert code != 0 and "in use" not in err and DOCUMENT in err
        # A server that registers clients is told of another port, and the sign-in goes on.
        world.registration, world.client_id = True, "cid-1"
        code, _out, err = _cli(_Hub(hub.client, on_start=lambda started: returns_in_a_moment(
            started, code=world.authorize(started["authorization_url"])[0])), login)
        assert code == 0 and registered(world) == 1, err
    # With the port free, a document that does not serve is named as what is wrong.
    assert hub.client.delete("/api/admin/mcp/remote/oauth", headers=_HDR).status_code == 200
    world.registration = False
    del world.pages[DOCUMENT]
    code, _out, err = _cli(_Hub(hub.client), login)
    assert code != 0 and "nerva mcp identity" in err and "in use" not in err


def test_the_terminal_prints_what_belongs_at_the_address(published):
    code, out, err = _cli(None, ["mcp", "identity", "--url", DOCUMENT, "--hub-url", "https://hub.local"])
    assert code == 0 and json.loads(out) == oc.client_document(DOCUMENT, "https://hub.local")
    assert json.loads(out)["redirect_uris"] == [PORT_RETURN, PORT_RETURN.replace("127.0.0.1", "localhost"), HUB_RETURN]
    assert f"nerva config set mcp.client_metadata_url {DOCUMENT}" in err
    code, out, _err = _cli(None, ["mcp", "identity", "--url", DOCUMENT, "--hub-url", "http://hub.local:8080"])
    assert code == 0 and "hub.local" not in out                                     # a code never crosses a network in clear


@pytest.mark.parametrize("url", ["http://id.example.test/c.json", "https://id.example.test", "https://id.example.test/", "https://localhost/c",
                                 "https://user:pw@id.example.test/c", "https://id.example.test/c?x=1", "https://id.example.test/c#x",
                                 "https://id.example.test/a b", "https://id.example.test/../c", "not an address", 7])
def test_an_address_that_cannot_be_an_identity_is_refused_where_it_is_typed(url):
    from agents.core.settings_db import _validate_value

    assert oc.document_problem(url) and "https" in str(_validate_value("client_metadata_url", url, "text", []))
    assert _validate_value("client_metadata_url", "", "text", []) is None and _validate_value("client_metadata_url", DOCUMENT, "text", []) is None
