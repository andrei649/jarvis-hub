"""H101: the owner names a proxy for Telegram, tests it, and from then on Nerva reaches Telegram
through that proxy and in no other way.

The proxy is real and on loopback (``tests/support/telegram_setup.py``): it writes down each host it
is asked for and answers as Telegram inside the tunnel. A name lookup of Telegram's host on this
computer is a direct connection being made, and the tests count those.
"""
from __future__ import annotations

import asyncio
import os
import socket
from types import SimpleNamespace

import pytest

from tests.support.telegram_setup import GOOD, BotApi, nerva

ADMIN = {"X-Admin-Token": "adm-setup"}
BASE = "/api/admin/channels"
NAMES = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USER_IDS", "TELEGRAM_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY",
         "NO_PROXY", "https_proxy", "http_proxy", "all_proxy", "no_proxy", "SSL_CERT_FILE", "NERVA_CA_BUNDLE",
         "JARVIS_CA_BUNDLE")
SECRET = "p4ssw0rd-of-the-proxy"


@pytest.fixture
def world(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import channel_config, integration_keys, settings_db
    from agents.core.routers import channel_config as routes

    for name in NAMES:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr(integration_keys, "_store_path", lambda: tmp_path / "secrets.enc")
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "adm-setup")
    channel_config.reset_for_tests()
    integration_keys.reset_for_tests()
    rows = []
    audit = SimpleNamespace(log=lambda event: rows.append((event.action_taken, event.content_preview)))
    monkeypatch.setattr(routes, "get_orch", lambda: SimpleNamespace(audit=audit, channels={}))
    looked_up = []
    lookup = socket.getaddrinfo

    def watched(host, *args, **kwargs):
        if "telegram.org" in str(host):
            looked_up.append(host)
            raise socket.gaierror("a direct connection")
        return lookup(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", watched)
    with BotApi(tmp_path) as api:
        monkeypatch.setenv("SSL_CERT_FILE", api.certificate)
        yield SimpleNamespace(client=TestClient(web.app), api=api, direct=looked_up, audit=rows)
    channel_config.reset_for_tests()
    integration_keys.reset_for_tests()


def store(world, name, value):
    return world.client.put(f"{BASE}/telegram/secret", headers=ADMIN, json={"name": name, "value": value})


def test_it(world, body=None):
    reply = world.client.post(f"{BASE}/telegram/test", headers=ADMIN, json=body or {})
    assert reply.status_code == 200, reply.text
    return reply.json()["test"]


test_it.__test__ = False


def test_the_channel_dials_only_the_owners_proxy_and_never_direct(world, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")         # another proxy, and an exception for the host:
    monkeypatch.setenv("NO_PROXY", "api.telegram.org,127.0.0.1")    # neither decides for Telegram any more
    assert store(world, "TELEGRAM_PROXY", world.api.proxy).status_code == 200
    assert store(world, "TELEGRAM_BOT_TOKEN", GOOD).status_code == 200

    found = test_it(world)
    assert found["ok"] is True and found["via"] == "proxy" and found["bot"]["username"] == "rehearsal_bot"
    assert "through your Telegram proxy" in found["detail"]
    assert world.api.tunnels == [("api.telegram.org:443", None)] and world.direct == []

    world.api.refuse_tunnel = 502
    refused = test_it(world)
    assert refused["ok"] is False and refused["kind"] == "proxy_error" and world.direct == []
    world.api.__exit__()                                            # the proxy is gone
    down = test_it(world)
    assert down["ok"] is False and down["kind"] == "proxy_error" and down["via"] == "proxy"
    assert "The proxy could not be reached" in down["detail"] and world.direct == []


def test_the_running_bot_goes_through_the_proxy_and_waits_for_it_when_it_is_down(world):
    from agents.core.channels.telegram import TelegramChannel

    async def story():
        channel = TelegramChannel(GOOD)
        await channel.start()
        try:
            for _ in range(200):
                if world.api.asked("getUpdates"):
                    break
                await asyncio.sleep(0.02)
            assert bool(await channel.send("hello", chat_id=7)) is True
        finally:
            await channel.stop()

    async def without_proxy():
        channel = TelegramChannel(GOOD)
        await channel.start()
        try:
            for _ in range(200):
                if channel.health.state == "retrying":
                    break
                await asyncio.sleep(0.02)
            return channel.health_snapshot()
        finally:
            await channel.stop()

    world.api.chat(7)
    assert store(world, "TELEGRAM_PROXY", world.api.proxy).status_code == 200
    asyncio.run(story())
    assert world.api.chats[7].lines() == ["accept hello"]
    assert {host for host, _ in world.api.tunnels} == {"api.telegram.org:443"} and world.direct == []
    world.api.refuse_tunnel = 407
    health = asyncio.run(without_proxy())
    assert health["state"] == "retrying" and health["error"] == "proxy_error" and world.direct == []


@pytest.mark.parametrize("value,said", [
    ("socks5://127.0.0.1:1080", "SOCKS"), ("proxy.example:3128", "starts with http"), ("ftp://proxy.example:21", "starts with"),
    ("http://no-port.example", "host and a port"), ("http://:3128", "host and a port"), ("http://proxy.example:99999", "usable"),
    ("http://proxy.example:3128/path", "ends after the port"), (f"http://u:{SECRET}#x@proxy.example:3128", "%23"), (f"http://u:{SECRET}/x@proxy.example:3128", "%2F"),
    ("http://proxy.example:3128?x=1", "ends after the port"), ("http://a b:3128", "without spaces"),
])
def test_an_address_no_channel_could_use_is_refused_before_it_is_stored(world, value, said):
    refused = store(world, "TELEGRAM_PROXY", value)
    assert refused.status_code == 422 and said in refused.json()["detail"], refused.text
    assert value not in refused.text and SECRET not in refused.text
    assert "TELEGRAM_PROXY" not in os.environ
    tried = test_it(world, {"token": GOOD, "proxy": value})
    assert tried["kind"] == "invalid_proxy" and SECRET not in str(tried) and world.api.tunnels == [] and world.direct == []


def test_an_unusable_address_written_by_hand_stops_the_channel_instead_of_going_direct(world, monkeypatch):
    from agents.core.channels.telegram import TelegramChannel

    monkeypatch.setenv("TELEGRAM_PROXY", "socks5://127.0.0.1:1080")
    monkeypatch.setenv("HTTPS_PROXY", world.api.proxy)

    async def story():
        channel = TelegramChannel(GOOD)
        await channel.start()
        sent = bool(await channel.send("hello", chat_id=7))
        state = (channel._running, channel.health_snapshot()["fatal"], sent)
        await channel.stop()
        return state

    assert asyncio.run(story()) == (False, "invalid_proxy", False)
    assert test_it(world, {"token": GOOD})["kind"] == "invalid_proxy"
    assert world.api.calls == [] and world.api.tunnels == [] and world.direct == []


def test_a_proxys_password_goes_to_the_proxy_and_appears_nowhere_else(world, caplog):
    import base64

    address = world.api.proxy.replace("http://", f"http://ana:{SECRET}@")
    caplog.set_level("DEBUG")
    saved = store(world, "TELEGRAM_PROXY", address)
    assert saved.status_code == 200 and store(world, "TELEGRAM_BOT_TOKEN", GOOD).status_code == 200
    assert test_it(world)["ok"] is True
    assert world.api.tunnels[-1][1] == "Basic " + base64.b64encode(f"ana:{SECRET}".encode()).decode()
    world.api.refuse_tunnel = 407
    failed = test_it(world)
    listing = world.client.get(f"{BASE}/config", headers=ADMIN).text
    for place in (saved.text, str(failed), listing, str(world.audit), caplog.text):
        assert SECRET not in place and "ana:" not in place
    for path in ("/api/admin/env", "/api/admin/env/sources", "/api/admin/config/names"):
        shown = world.client.get(path, headers=ADMIN)
        assert shown.status_code == 200 and SECRET not in shown.text and "ana:" not in shown.text, path
    from agents.core import code_env

    assert code_env.grantable("TELEGRAM_PROXY") is False            # no skill or script is handed it


def test_without_a_telegram_proxy_the_test_says_which_way_it_went(world, monkeypatch):
    direct = test_it(world, {"token": GOOD})
    assert direct["kind"] == "network" and direct["via"] == "direct" and world.direct
    monkeypatch.setenv("HTTPS_PROXY", world.api.proxy)
    through = test_it(world, {"token": GOOD})
    assert through["ok"] is True and through["via"] == "environment" and "HTTPS_PROXY" in through["detail"]


def test_a_candidate_is_tried_and_not_stored(world):
    found = test_it(world, {"token": GOOD, "proxy": world.api.proxy})
    assert found["ok"] is True and found["via"] == "proxy"
    assert "TELEGRAM_PROXY" not in os.environ and "TELEGRAM_BOT_TOKEN" not in os.environ
    assert store(world, "TELEGRAM_PROXY", world.api.proxy).status_code == 200
    world.api.tunnels.clear()
    assert test_it(world, {"token": GOOD, "proxy": ""})["via"] == "direct" and world.api.tunnels == []


def test_a_certificate_nobody_trusts_is_named_and_not_blamed_on_the_proxy(world, monkeypatch):
    monkeypatch.delenv("SSL_CERT_FILE")
    found = test_it(world, {"token": GOOD, "proxy": world.api.proxy})
    assert found["ok"] is False and found["kind"] == "tls_error" and "NERVA_CA_BUNDLE" in found["detail"]
    assert world.api.calls == []


@pytest.mark.parametrize("own", [False, True])
def test_the_root_certificate_the_refusal_asks_for_is_used_with_and_without_a_telegram_proxy(world, monkeypatch, own):
    from agents.core.channels.telegram import TelegramChannel

    monkeypatch.delenv("SSL_CERT_FILE")
    monkeypatch.setenv("TELEGRAM_PROXY" if own else "HTTPS_PROXY", world.api.proxy)
    assert test_it(world, {"token": GOOD})["kind"] == "tls_error"
    monkeypatch.setenv("JARVIS_CA_BUNDLE", world.api.certificate)   # the name NERVA_CA_BUNDLE is read by
    found = test_it(world, {"token": GOOD})
    assert found["ok"] is True and found["via"] == ("proxy" if own else "environment"), found

    async def bot_id():
        channel = TelegramChannel(GOOD)
        await channel.start()
        try:
            return channel._bot_id
        finally:
            await channel.stop()

    assert asyncio.run(bot_id()) == found["bot"]["id"] and world.direct == []


def test_the_terminal_command_sets_the_proxy_too(world):
    code, _out, err = nerva(world.client, "channels", "setup", "telegram", "--token-stdin", "--proxy-stdin",
                            "--owner-id", "7", typed=[GOOD, world.api.proxy])
    # This app has no running hub behind it, so the last step, the start, is what is refused.
    assert code == 1 and "starting or stopping" in err
    assert os.environ["TELEGRAM_PROXY"] == world.api.proxy and os.environ["TELEGRAM_BOT_TOKEN"] == GOOD
    code, out, _err = nerva(world.client, "channels", "test", "telegram")
    assert code == 0 and "through your Telegram proxy" in out
    code, _out, err = nerva(world.client, "channels", "setup", "telegram", "--token-stdin", "--proxy-stdin",
                            typed=[GOOD, "socks5://127.0.0.1:1"])
    assert code == 1 and "SOCKS" in err and os.environ["TELEGRAM_PROXY"] == world.api.proxy


def test_the_telegram_plugin_takes_the_same_way(world, monkeypatch):
    from agents.core.plugins.telegram_bot import TelegramBotPlugin

    monkeypatch.setattr("agents.core.security.ssrf.resolve_and_validate", lambda host, mode="public": (["149.154.167.220"], None))
    assert store(world, "TELEGRAM_PROXY", world.api.proxy).status_code == 200
    world.api.chat(7)

    async def story():
        plugin = TelegramBotPlugin(GOOD)
        try:
            return await plugin.send_message(7, "from the plugin")
        finally:
            await plugin.close()

    assert asyncio.run(story()) is True
    assert world.api.tunnels == [("api.telegram.org:443", None)] and world.api.chats[7].lines() == ["accept from the plugin"]
