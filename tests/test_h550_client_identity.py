"""H550: who the hub is to a remote MCP server's sign-in.

A document the owner published names the hub where the server takes one, so nothing is registered there. Where the
document does not serve, the hub registers itself as before. With each identity the return address is the one the
identity names, and a callback with another state or from another session is refused.
"""
from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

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


def test_the_terminal_listens_at_the_address_the_document_names(hub, world, published):  # noqa: F811
    import threading
    import time
    import urllib.request

    world.registration = False
    world.pages[DOCUMENT] = oc.client_document(DOCUMENT)
    _add_http(hub)

    def browser(started):
        code, state = world.authorize(started["authorization_url"])
        assert started["redirect_uri"] == PORT_RETURN

        def go():
            time.sleep(0.2)
            urllib.request.urlopen(f"{PORT_RETURN}?code={code}&state={state}", timeout=5).read()  # nosec B310

        threading.Thread(target=go, daemon=True).start()

    code, _out, err = _cli(_Hub(hub.client, on_start=browser), ["mcp", "login", "remote", "--no-browser"])
    assert code == 0, err
    assert oc.has_tokens("remote") and registered(world) == 0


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
