"""H254 — a provider's key and a bot's token come through one broker, rotate, and a
missing secret fails closed.

The hub is started for real (its own lifespan), configured with the real CLI, and asked
over its own routes. The vault, the model provider and Telegram's API are loopback
stand-ins. Every key also has an older copy in ``.env`` and in the HUD's store, because
that is where a fallback would come from.
"""

from __future__ import annotations

import base64
import io
import json
import os
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import agents.core.env_provenance as ep
from agents.core import env_alias, integration_keys, secrets, settings_db
from agents.core.paths import data_root
from tests.support.secret_sources import (
    VAULT_TOKEN,
    FakeProvider,
    FakeVault,
    TelegramApi,
    nerva,
    served,
    until,
)

KEY, BOT = "OPENROUTER_API_KEY", "TELEGRAM_BOT_TOKEN"
KEY_1, KEY_2 = "or-vault-key-000000000001", "or-vault-key-000000000002"
OLD_KEY = "or-dotenv-key-00000000000"
BOT_1, BOT_2 = "1111111:synthetic-bot-one", "1111111:synthetic-bot-two"
OLD_BOT = "2222222:synthetic-dotenv-bot"
SEARCH, SEARCH_1, OLD_SEARCH = "TAVILY_API_KEY", "tvly-vault-key-0000000001", "tvly-dotenv/key+0000000001"
LOOPBACK = ("127.0.0.1", 50000)
pytestmark = pytest.mark.timeout(180)


class World:
    """One hub for the whole file, started for real, with its vault, provider and bot API.
    ``ready`` puts everything back to the first state; ``start``/``stop`` are the hub's."""

    def __init__(self, monkeypatch, tmp_path):
        self.monkeypatch, self.client = monkeypatch, None
        self.vault, self.provider = FakeVault(), FakeProvider(KEY_1)
        self.telegram = TelegramApi(monkeypatch, BOT_1, BOT_2, OLD_BOT)
        self.hold()

    def hold(self) -> None:
        self.vault.docs.clear()
        self.vault.token, self.vault.down = VAULT_TOKEN, False
        self.vault.open.set()
        self.vault.put("secret/search/tavily", key=SEARCH_1)
        self.vault.put("secret/models/openrouter", key=KEY_1)
        self.vault.put("secret/bots/telegram", token=BOT_1)
        self.provider.key, self.telegram.good, self.telegram.slow = KEY_1, {BOT_1, BOT_2, OLD_BOT}, 0.0

    def start(self) -> None:
        from agents import web

        self.monkeypatch.setattr(ep, "_HUB_LOADED", None)
        self.client = TestClient(web.app, client=LOOPBACK)
        self.client.__enter__()

    def stop(self) -> None:
        if self.client is not None:
            client, self.client = self.client, None
            client.__exit__(None, None, None)

    def ready(self) -> World:
        self.hold()
        for name, reference in ((KEY, "secret/models/openrouter#key"), (BOT, "secret/bots/telegram#token")):
            assert nerva("vault", "set", name, reference)[0] == 0
        if self.client is None:
            self.start()
        self.ask_again()
        assert until(lambda: self.channel()._running and self.channel().token == BOT_1)
        assert until(lambda: not any(row["waiting"] for row in self.rows().values()))
        self.provider.seen.clear()
        self.telegram.seen.clear()
        return self

    def on_env(self) -> World:
        """The same hub with neither name bound: it runs on the copies in ``.env``."""
        self.hold()
        for name in (KEY, BOT, SEARCH):
            nerva("vault", "remove", name)           # 1 when it was not bound
        if self.client is None:
            self.start()
        self.provider.key = OLD_KEY
        self.ask_again()
        assert until(lambda: self.channel()._running and self.channel().token == OLD_BOT)
        assert until(lambda: not any(row["waiting"] for row in self.rows().values()))
        assert {(self.rows()[name]["source"], self.rows()[name]["state"]) for name in (KEY, BOT)} == {("env", "ok")}
        assert self.test_key()["ok"] and self.call(self.router_client().generate, "synthetic/model", "hi") == "hello"
        assert until(lambda: OLD_BOT in self.telegram.seen)
        self.provider.seen.clear()
        self.telegram.seen.clear()
        return self

    def router_client(self):
        return self.orch.llm_router._compatible_backend

    def nothing_is_sent(self, old) -> None:
        """Neither the bot, the routes nor *old*, a client from before, sends any key."""
        self.provider.seen.clear()
        self.telegram.seen.clear()
        assert self.test_key()["ok"] is False
        assert self.call(old.generate, "synthetic/model", "hello") != "hello"
        time.sleep(0.3)                              # several of the bot's polls
        assert self.provider.seen == [] and self.telegram.seen == []

    @property
    def orch(self):
        from agents import web

        return web.orch

    def test_key(self) -> dict:
        return self.client.post("/api/admin/integrations/model.openrouter/test", json={}).json()["test"]

    def rows(self) -> dict:
        return {r["name"]: r for r in self.client.get("/api/admin/secret-sources").json()["keys"]}

    def ask_again(self) -> dict:
        answer = self.client.post("/api/admin/secret-sources/refresh", json={})
        assert answer.status_code == 200, answer.text
        return answer.json()

    def channel(self):
        return self.orch.channels["telegram"]

    def call(self, function, *args):
        return self.client.portal.call(function, *args)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """A data home, both keys bound to the vault, and an older copy of each in ``.env``."""
    from agents.core.security.secret_sources import hub as secret_hub
    from agents.core.security.secret_sources import leases

    saved, marker, tmp_path = dict(os.environ), env_alias.MARKER, tmp_path_factory.mktemp("h254")
    monkeypatch = pytest.MonkeyPatch()
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ep, "REPO_ENV_FILE", tmp_path / "none" / ".env")
    monkeypatch.setattr(secrets, "DEFAULT_STORE", integration_keys._store_path())   # fixed at import
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(secret_hub, "TICK_SECONDS", 0.1)
    monkeypatch.setattr(secret_hub, "RETRY_SECONDS", 0.3)
    monkeypatch.setenv(KEY, OLD_KEY)
    monkeypatch.setenv(BOT, OLD_BOT)
    monkeypatch.setenv(SEARCH, OLD_SEARCH)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "42")
    settings_db.put_category("llm", {"compatible_provider": "openrouter", "compatible_model": "synthetic/model"})
    world = World(monkeypatch, tmp_path)
    with served(world.vault) as address, served(world.provider) as base:
        monkeypatch.setenv("OPENROUTER_BASE_URL", base + "/v1")
        world.address = address
        assert nerva("vault", "setup", "--address", address)[0] == 0
        assert nerva("vault", "token", "--token-stdin", typed=VAULT_TOKEN + "\n")[0] == 0
        try:
            yield world
        finally:
            world.stop()
            leases.stop()
            integration_keys.reset_for_tests()
            monkeypatch.undo()
            os.environ.clear()
            os.environ.update(saved)
            env_alias.MARKER = marker


@pytest.fixture
def hub(world):
    return world.ready()


def test_a_provider_key_and_a_bot_token_come_through_one_broker_and_not_from_env(hub):
    from agents.core.security.secret_sources import leases

    assert hub.test_key()["ok"] is True
    assert set(hub.provider.seen) == {KEY_1}
    assert until(lambda: hub.telegram.seen) and set(hub.telegram.seen) == {BOT_1}
    # The secret handles of approved actions are answered by the same object.
    broker = hub.orch.secret_broker
    assert broker._sources is leases.LEASES.sources
    assert broker.inject(broker.reference(KEY), approved=True)["text"] == KEY_1
    assert KEY_1 not in broker.redact(f"echo {KEY_1}") and BOT_1 not in broker.redact(f"echo {BOT_1}")
    # Never in the environment, where a child process would inherit it.
    assert KEY_1 not in os.environ.values() and BOT_1 not in os.environ.values()


def test_a_rotated_key_and_bot_token_replace_the_old_ones_without_a_restart(hub):
    before = hub.orch.llm_router._compatible_backend
    hub.vault.put("secret/models/openrouter", key=KEY_2)
    hub.vault.put("secret/bots/telegram", token=BOT_2)
    hub.provider.key, hub.telegram.good = KEY_2, {BOT_2}
    assert hub.ask_again()["changed"] == [KEY, BOT]
    hub.provider.seen.clear()
    assert hub.test_key()["ok"] is True
    assert until(lambda: BOT_2 in hub.telegram.seen) and hub.channel()._running
    hub.telegram.seen.clear()
    assert until(lambda: hub.telegram.seen) and set(hub.telegram.seen) == {BOT_2}
    # A client someone still holds from before the rotation cannot send the old key.
    hub.call(before.generate, "synthetic/model", "hello")
    assert KEY_1 not in hub.provider.seen
    assert hub.call(hub.orch.llm_router._compatible_backend.generate, "synthetic/model", "hi") == "hello"


def test_the_check_of_the_model_in_use_proves_the_sources_key_and_shows_none_of_it(hub):
    row, = [r for r in hub.client.get("/api/admin/integrations").json()["in_use"] if r["provider"] == "openrouter"]
    assert row["ready"] and row["key"] == {"kind": "key", "name": KEY, "hint": None}
    proof = hub.client.post("/api/admin/integrations/proof", json={"route": row["id"]}).json()["proof"]
    assert (proof["ok"], proof["verdict"]) == (True, "proven"), proof
    assert set(hub.provider.seen) == {KEY_1} and proof["key"] == row["key"]


def test_a_pool_of_older_keys_is_not_said_to_answer_for_a_bound_provider(hub, monkeypatch):
    from agents.core.llm import selection_proof

    monkeypatch.setenv("ANTHROPIC_API_KEYS", "ant-dotenv-key-00000001,ant-dotenv-key-00000002")
    assert selection_proof.key_pool("anthropic") == {"name": "ANTHROPIC_API_KEYS", "count": 2}
    hub.vault.put("secret/models/anthropic", key="ant-vault-key-000000001")
    assert nerva("vault", "set", "ANTHROPIC_API_KEY", "secret/models/anthropic#key")[0] == 0
    try:
        hub.ask_again()
        assert selection_proof.key_pool("anthropic") is None
        assert selection_proof._saved_key("anthropic") == ("ANTHROPIC_API_KEY", ("ant-vault-key-000000001",))
        assert nerva("vault", "revoke", "ANTHROPIC_API_KEY")[0] == 0
        hub.ask_again()
        assert selection_proof._saved_key("anthropic") == ("ANTHROPIC_API_KEY", ())
    finally:
        nerva("vault", "remove", "ANTHROPIC_API_KEY")
        hub.ask_again()


def test_the_owners_app_for_a_sign_in_is_not_said_to_come_from_a_source(hub):
    """The sign-in reads the app's values from the environment, so mapping one must say so."""
    from agents.core import integrations_catalog
    from agents.core.security.secret_sources import leases

    apps = {name for app in integrations_catalog.ACCOUNT_APPS for name in integrations_catalog.app_names(app)}
    assert apps and not apps & leases.leasable_names()
    code, said = nerva("vault", "set", "SPOTIFY_CLIENT_SECRET", "secret/apps/spotify#secret")
    try:
        assert code == 0 and "any other part of Nerva that reads SPOTIFY_CLIENT_SECRET takes it from .env" in said
    finally:
        nerva("vault", "remove", "SPOTIFY_CLIENT_SECRET")


# ── a step of the rotation that does not succeed the first time ───────────────

def test_a_bot_whose_new_token_was_answered_too_late_opens_once_telegram_answers(hub, monkeypatch):
    channel = hub.channel()
    monkeypatch.setattr(channel, "_connect_timeout_seconds", 0.1)
    hub.telegram.slow = 1.0
    hub.vault.put("secret/bots/telegram", token=BOT_2)
    row = {r["name"]: r for r in hub.ask_again()["keys"]}[BOT]
    assert (row["state"], row["waiting"]) == ("ok", ["telegram"])       # the list does not call it done
    assert channel._running is False and channel.health_snapshot()["fatal"] == "connect_timeout"
    hub.telegram.slow = 0.0
    assert until(lambda: channel._running and channel.token == BOT_2)   # by itself
    assert until(lambda: hub.rows()[BOT]["waiting"] == [])
    hub.telegram.seen.clear()
    assert until(lambda: hub.telegram.seen) and set(hub.telegram.seen) == {BOT_2}


def fails_until_told(monkeypatch, owner, name: str) -> list:
    """*owner*'s method raises until the returned list, one item per call, holds a None."""
    real, calls = getattr(owner, name), []

    async def method():
        if None not in calls:
            calls.append("refused")
            raise OSError("not now")
        await real()

    monkeypatch.setattr(owner, name, method)
    return calls


def test_a_bot_that_did_not_close_the_first_time_is_not_started_with_the_old_token(hub, monkeypatch):
    channel, calls = hub.channel(), fails_until_told(monkeypatch, hub.channel(), "stop")
    hub.vault.put("secret/bots/telegram", token=BOT_2)
    hub.ask_again()
    assert until(lambda: len(calls) > 1) and channel.token == BOT_1 and hub.rows()[BOT]["waiting"] == ["telegram"]
    calls.append(None)
    assert until(lambda: channel._running and channel.token == BOT_2)
    assert until(lambda: hub.rows()[BOT]["waiting"] == [])
    assert "telegram" not in hub.orch.channel_manager._platform_paused


@pytest.mark.parametrize("ended", [False, True])
def test_the_owners_resume_after_a_failed_close_uses_the_new_token_too(hub, monkeypatch, ended):
    from agents.core.security.secret_sources import hub as secret_hub

    channel, unapplied = hub.channel(), secret_hub.UNAPPLIED
    monkeypatch.setattr(unapplied, "wait_longer", lambda: setattr(unapplied, "_at", float("inf")))   # no second try
    calls = fails_until_told(monkeypatch, channel, "stop")
    if ended:
        assert nerva("vault", "revoke", BOT)[0] == 0
    else:
        hub.vault.put("secret/bots/telegram", token=BOT_2)
    hub.ask_again()
    assert until(lambda: calls) and hub.rows()[BOT]["waiting"] == ["telegram"]
    calls.append(None)
    answer = hub.call(hub.orch.channel_manager.resume_paused, "telegram")
    assert answer == {"status": "no_credential" if ended else "resumed"}
    assert (channel._running, channel.token) == ((False, "") if ended else (True, BOT_2))


def test_a_bot_the_owner_paused_meanwhile_stays_paused_and_resumes_with_the_new_token(hub, monkeypatch):
    channel, manager = hub.channel(), hub.orch.channel_manager
    monkeypatch.setattr(channel, "_connect_timeout_seconds", 0.1)
    hub.telegram.slow = 1.0
    hub.vault.put("secret/bots/telegram", token=BOT_2)
    hub.ask_again()
    assert until(lambda: hub.call(manager.pause_failed, "telegram")["status"] in ("paused", "already_paused"), 5)
    hub.telegram.slow = 0.0
    assert until(lambda: hub.rows()[BOT]["waiting"] == [])
    assert channel._running is False and manager._platform_paused["telegram"][1] == "paused"
    assert hub.call(manager.resume_paused, "telegram") == {"status": "resumed"}
    assert channel._running and channel.token == BOT_2


def test_a_model_router_that_failed_to_take_a_rotated_key_is_asked_again(hub, monkeypatch):
    router = hub.orch.llm_router
    calls = fails_until_told(monkeypatch, router, "detect")
    hub.vault.put("secret/models/openrouter", key=KEY_2)
    hub.provider.key = KEY_2
    row = {r["name"]: r for r in hub.ask_again()["keys"]}[KEY]
    assert row["waiting"] == ["models"]
    assert until(lambda: len(calls) > 1)
    calls.append(None)
    assert until(lambda: hub.rows()[KEY]["waiting"] == [])
    assert hub.call(router._compatible_backend.generate, "synthetic/model", "hi") == "hello"


# ── gone ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("how", ["deleted at the vault", "revoked by the owner", "vault token withdrawn"])
def test_a_key_that_is_gone_is_refused_and_no_older_copy_is_sent(hub, how):
    assert hub.test_key()["ok"] is True
    old = hub.orch.llm_router._compatible_backend
    if how == "deleted at the vault":
        hub.vault.docs.clear()
        hub.ask_again()
    elif how == "vault token withdrawn":
        hub.vault.token = "another"
        hub.ask_again()
    else:                                 # from another process; the hub notices by itself
        assert nerva("vault", "revoke", KEY)[0] == 0 and nerva("vault", "revoke", BOT)[0] == 0
    want = {"deleted at the vault": "missing", "revoked by the owner": "revoked"}.get(how, "auth_failed")
    assert until(lambda: {hub.rows()[KEY]["state"], hub.rows()[BOT]["state"]} == {want})
    assert until(lambda: not hub.channel()._running and hub.channel().token == "")
    assert until(lambda: hub.orch.llm_router._compatible_backend is None)
    hub.provider.seen.clear()
    hub.telegram.seen.clear()
    assert hub.test_key()["ok"] is False
    hub.call(old.generate, "synthetic/model", "hello")
    assert hub.orch.secret_broker.inject(hub.orch.secret_broker.reference(KEY), approved=True)["blocked"] == [KEY]
    assert hub.provider.seen == [] and hub.telegram.seen == []
    assert hub.channel().health_snapshot()["fatal"] == "invalid_credential"


def test_a_store_that_becomes_unreadable_closes_the_running_bot_and_the_model_route(hub):
    path = integration_keys._store_path()
    kept = path.read_bytes()
    try:
        path.write_bytes(b"damaged")
        assert hub.ask_again()["readable"] is False
        assert until(lambda: not hub.channel()._running and hub.channel().token == "")
        assert hub.orch.llm_router._compatible_backend is None and hub.test_key()["ok"] is False
    finally:
        path.write_bytes(kept)


@pytest.mark.parametrize("when", ["before the vault is asked", "while it is being asked"])
def test_a_key_revoked_while_the_vault_hangs_is_not_sent_again(hub, when):
    """The vault still has another name to answer for, and does not."""
    from agents.core.env_config import env_str
    from agents.core.security.secret_sources import leases

    assert nerva("vault", "set", SEARCH, "secret/search/tavily#key")[0] == 0
    hub.ask_again()
    old, polls = hub.router_client(), hub.telegram.seen
    assert hub.call(old.generate, "synthetic/model", "hi") == "hello" and until(lambda: polls)
    asked = len(hub.vault.asked)
    hub.vault.open.clear()
    try:
        if when == "while it is being asked":
            leases.LEASES._due = 0.0
            assert until(lambda: len(hub.vault.asked) > asked)
        assert nerva("vault", "revoke", KEY)[0] == 0 and nerva("vault", "revoke", BOT)[0] == 0
        assert until(lambda: {hub.rows()[KEY]["state"], hub.rows()[BOT]["state"]} == {"revoked"}, 5)
        assert until(lambda: not leases.LEASES.read(KEY)[1] and not leases.LEASES.read(BOT)[1], 5)
        hub.nothing_is_sent(old)
        # The hub lets go of them too, and the other name keeps its lease.
        assert until(lambda: hub.router_client() is None and hub.channel().token == "", 5)
        assert until(lambda: len(hub.vault.asked) > asked) and leases.LEASES._refreshing.locked()
        assert env_str(SEARCH) == SEARCH_1
    finally:
        hub.vault.open.set()
    assert until(lambda: not leases.LEASES._refreshing.locked())
    hub.ask_again()                              # the late answer brought nothing back
    hub.nothing_is_sent(old)
    assert env_str(SEARCH) == SEARCH_1 and not hub.channel()._running


def test_a_key_revoked_while_many_ask_a_vault_that_hangs_is_not_sent_again(hub):
    """Each press of "ask the sources again" held a thread of the pool, until none was left to notice the revocation."""
    from concurrent.futures import ThreadPoolExecutor

    from agents.core.security.secret_sources import leases

    async def pool_of_four():
        import asyncio

        loop = asyncio.get_running_loop()
        before = getattr(loop, "_default_executor", None)
        loop.set_default_executor(ThreadPoolExecutor(4))
        return before

    assert nerva("vault", "set", SEARCH, "secret/search/tavily#key")[0] == 0
    hub.ask_again()
    hub.call(pool_of_four)
    asked = len(hub.vault.asked)
    hub.vault.open.clear()
    presses = [hub.client.portal.start_task_soon(_press, hub) for _ in range(12)]
    try:
        assert until(lambda: len(hub.vault.asked) > asked)
        assert nerva("vault", "revoke", BOT)[0] == 0
        assert until(lambda: not leases.LEASES.read(BOT)[1], 5)
        assert until(lambda: hub.channel().token == "", 5)
    finally:
        hub.vault.open.set()
    answers = [press.result(30) for press in presses]
    assert {status for status, _ in answers} == {200} and all(BOT in changed for _, changed in answers)
    # They shared the look that was under way and the one after it.
    assert len(hub.vault.asked) - asked <= 3 * (len(hub.rows()) + 1)


async def _press(hub) -> tuple[int, list]:
    import httpx

    from agents import web

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app, client=LOOPBACK), base_url="http://testserver") as client:
        answer = await client.post("/api/admin/secret-sources/refresh", json={}, timeout=60)
    return answer.status_code, answer.json().get("changed", [])


def test_a_bound_key_cannot_be_given_a_second_home_in_the_hud(hub):
    put = hub.client.put("/api/admin/integrations/model.openrouter/key", json={"value": "typed-key-000000000000"})
    assert put.status_code == 409 and put.json()["error"] == "external_source"
    put = hub.client.put("/api/admin/channels/telegram/secret", json={"name": BOT, "value": OLD_BOT})
    assert put.status_code == 409 and put.json()["error"] == "external_source"
    row = next(r for r in hub.client.get("/api/admin/integrations").json()["integrations"] if r["id"] == "model.openrouter")
    assert row["key"]["source"] == "external" and row["key"]["set"] and row["key"]["editable"] is False


def test_taking_a_key_off_its_source_gives_the_name_back_to_env(hub):
    assert nerva("vault", "remove", KEY)[0] == 0
    assert until(lambda: (hub.rows()[KEY]["source"], hub.rows()[KEY]["state"]) == ("env", "ok"))
    hub.provider.key = OLD_KEY
    assert until(lambda: hub.test_key()["ok"], 10) is True
    assert set(hub.provider.seen) == {OLD_KEY}


# ── a hub that runs on the copies in .env when the owner binds the names ──────

ABSENT = {KEY: "secret/models/absent#key", BOT: "secret/bots/absent#token"}


@pytest.mark.parametrize("how, state", [("no such entry", "missing"), ("the vault is down", "network"),
                                        ("the vault refuses its token", "auth_failed")])
def test_binding_a_name_to_a_source_without_a_value_ends_the_env_copy_a_running_hub_uses(world, how, state):
    hub = world.on_env()
    old = hub.router_client()
    hub.vault.down = how == "the vault is down"
    hub.vault.token = "another" if "refuses" in how else VAULT_TOKEN
    for name, reference in ABSENT.items():
        assert nerva("vault", "set", name, reference)[0] == 0
    assert until(lambda: {hub.rows()[KEY]["state"], hub.rows()[BOT]["state"]} == {state})     # by itself
    assert until(lambda: not hub.channel()._running and hub.channel().token == "")
    assert until(lambda: hub.router_client() is None)
    hub.nothing_is_sent(old)
    assert all(row["conflicts"] == ["env"] and row["still_read"] == []
               for name, row in hub.rows().items() if name in ABSENT)


def test_an_env_copy_is_stopped_on_the_wire_while_the_bot_and_the_router_have_not_let_go_of_it(world, monkeypatch):
    hub = world.on_env()
    old = hub.router_client()
    closes = fails_until_told(monkeypatch, hub.channel(), "stop")
    detects = fails_until_told(monkeypatch, hub.orch.llm_router, "detect")
    for name, reference in ABSENT.items():
        assert nerva("vault", "set", name, reference)[0] == 0
    assert until(lambda: (hub.rows()[KEY]["waiting"], hub.rows()[BOT]["waiting"]) == (["models"], ["telegram"]))
    assert hub.router_client() is old and hub.channel().token == OLD_BOT      # still built with the copies
    hub.nothing_is_sent(old)
    closes.append(None)
    detects.append(None)
    assert until(lambda: hub.router_client() is None and hub.channel().token == "")


@pytest.fixture
def web(world, monkeypatch):
    """The bodies of the search requests that left the hub's own plugin client."""
    import httpx

    search, sent = world.on_env().orch.plugins["websearch"], []

    async def answer(request):
        sent.append(await request.aread())
        return httpx.Response(200, json={"results": []})

    monkeypatch.setattr(search._client, "_resolver", lambda _host, *, mode: (["93.184.216.34"], None))
    monkeypatch.setattr(search._client, "_transport_factory", lambda _target: httpx.MockTransport(answer))
    monkeypatch.setattr(search._client, "_pinned_clients", {})
    monkeypatch.setattr(search, "tavily_api_key", OLD_SEARCH)
    return SimpleNamespace(hub=world, plugin=search, client=search._client, sent=sent)


def test_binding_the_search_key_ends_its_env_copy_while_the_vault_is_slow(web):
    """This plugin sends its key in the JSON body."""
    from agents.core.plugins.web_providers import PolicyBlock, TavilyProvider
    from agents.core.security.secret_sources import leases

    hub, search = web.hub, lambda: web.hub.call(TavilyProvider().search, web.client, web.plugin, "weather", 3)
    search()
    assert len(web.sent) == 1 and OLD_SEARCH.encode() in web.sent.pop()
    hub.vault.open.clear()
    try:
        assert nerva("vault", "set", SEARCH, "secret/search/tavily#key")[0] == 0
        assert until(lambda: leases.LEASES.bound(SEARCH), 5)
        for _ in range(6):                       # more than the circuit breaker allows failures
            web.plugin.tavily_api_key = OLD_SEARCH           # a plugin that has not let go of it
            with pytest.raises(PolicyBlock):
                search()
        assert web.sent == [] and hub.rows()[SEARCH]["state"] == "pending"
        from agents.core.observability.egress_monitor import EGRESS_MONITOR

        last = [row for row in EGRESS_MONITOR.snapshot()["recent"] if row["plugin"] == "websearch"][0]
        assert last["allowed"] is False and SEARCH in last["reason"]
    finally:
        hub.vault.open.set()
    assert until(lambda: web.plugin.tavily_api_key == SEARCH_1)
    search()                                     # the refusals did not close the way for the new key
    assert len(web.sent) == 1 and SEARCH_1.encode() in web.sent[0]


async def pieces(*parts: bytes):
    for part in parts:
        yield part


SHAPES = {
    "query": {"params": {"key": OLD_SEARCH}},
    "header": {"headers": {"X-Api-Key": OLD_SEARCH}},
    "basic sign-in": {"auth": ("user", OLD_SEARCH)},
    "cookie": {"cookies": {"session": OLD_SEARCH.replace("/", "%2F")}},
    "json": {"json": {"deep": [{"key": OLD_SEARCH}]}},
    "escaped json": {"content": json.dumps({"key": OLD_SEARCH}).replace("/", "\\/").replace("+", "\\u002B")},
    "form": {"data": {"key": OLD_SEARCH}},
    "raw bytes": {"content": b"\x00\xff" + OLD_SEARCH.encode()},
    "base64 in the body": {"json": {"blob": base64.b64encode(f"a {OLD_SEARCH} b".encode()).decode()}},
    "large body": {"content": b"x" * 400_000 + OLD_SEARCH.encode()},
    "form field beside a file": {"data": {"key": OLD_SEARCH}, "files": {"f": ("a.txt", b"text")}},
    "uploaded file": {"files": {"f": ("a.txt", io.BytesIO(b"text " + OLD_SEARCH.encode()))}},
    "stream": lambda: {"content": pieces(b"a ", OLD_SEARCH.encode(), b" b")},
    "stream of single bytes": lambda: {"content": pieces(*(bytes([byte]) for byte in b"x" * 900 + OLD_SEARCH.encode()))},
    "stream that says its length": lambda: {"content": pieces(OLD_SEARCH.encode()),
                                            "headers": {"Content-Length": str(len(OLD_SEARCH))}},
    "escaped and split": lambda: {"content": pieces(*("".join(f"\\u{ord(c):04x}" for c in OLD_SEARCH).encode().partition(b"0002")))},
    "file name": {"files": {"f": (f"{OLD_SEARCH}.txt", b"text")}},
}


def test_an_ended_key_does_not_leave_a_plugin_in_whatever_way_it_is_given(web):
    from agents.core.http_client import PluginEgressError

    url = "https://api.tavily.com/search"
    clean = {"json": {"q": "weather"}, "files": {"f": ("a.txt", io.BytesIO(b"hello"))}}

    def post(streamed: bool = False, **given):
        async def go():
            if not streamed:
                return await web.client.post(url, **given)
            async with web.client.stream("POST", url, **given) as answer:
                return await answer.aread()
        return web.hub.call(go)

    assert nerva("vault", "set", SEARCH, "secret/absent#key")[0] == 0
    assert until(lambda: web.hub.rows()[SEARCH]["state"] == "missing")
    for name, given in SHAPES.items():
        for streamed in (False, True):
            with pytest.raises(PluginEgressError, match=SEARCH) as refused:
                post(streamed, **(given() if callable(given) else given))
            assert OLD_SEARCH not in str(refused.value), name
    assert web.sent == []
    # What carries no ended key arrives whole, a body that can be read only once included.
    long = [bytes([65 + index % 26]) * 700 for index in range(40)]
    post(json=clean["json"])
    post(files=clean["files"])
    post(content=pieces(*long))
    post(content=pieces(b"short"))
    assert web.sent[0] == b'{"q":"weather"}' and b"hello" in web.sent[1]
    assert web.sent[2:] == [b"".join(long), b"short"]


def test_binding_a_name_replaces_the_env_copy_a_running_hub_uses(world):
    hub = world.on_env()
    old = hub.router_client()
    hub.provider.key = KEY_1
    assert nerva("vault", "set", KEY, "secret/models/openrouter#key")[0] == 0
    assert nerva("vault", "set", BOT, "secret/bots/telegram#token")[0] == 0
    assert until(lambda: hub.channel()._running and hub.channel().token == BOT_1)
    assert until(lambda: hub.rows()[KEY]["state"] == "ok" and hub.rows()[KEY]["waiting"] == [])
    hub.provider.seen.clear()
    assert hub.call(hub.router_client().generate, "synthetic/model", "hi") == "hello"
    hub.call(old.generate, "synthetic/model", "hello")
    assert set(hub.provider.seen) == {KEY_1}


def test_a_key_moved_unchanged_from_env_to_the_vault_keeps_working_until_it_is_revoked(world):
    hub = world.on_env()
    hub.vault.put("secret/models/openrouter", key=OLD_KEY)
    hub.vault.put("secret/bots/telegram", token=OLD_BOT)
    assert nerva("vault", "set", KEY, "secret/models/openrouter#key")[0] == 0
    assert nerva("vault", "set", BOT, "secret/bots/telegram#token")[0] == 0
    hub.ask_again()
    assert until(lambda: not any(row["waiting"] for row in hub.rows().values()))
    hub.telegram.seen.clear()
    assert hub.test_key()["ok"] is True and until(lambda: hub.telegram.seen) and hub.channel()._running
    old = hub.router_client()
    assert nerva("vault", "revoke", KEY)[0] == 0 and nerva("vault", "revoke", BOT)[0] == 0
    assert until(lambda: hub.router_client() is None and not hub.channel()._running)
    hub.nothing_is_sent(old)


@pytest.mark.parametrize("copy", ["in .env", "typed in the HUD"])
@pytest.mark.parametrize("way", ["remove", "disable"])
def test_a_refused_name_taken_off_its_source_opens_the_bot_and_the_model_route_again(world, monkeypatch, way, copy):
    """Refused first, then taken off: there was no value before and there is none at the
    source after, yet what the hub reads did change."""
    hub, home = world.on_env(), "env" if copy == "in .env" else "hub"
    if home == "hub":
        for name, value in ((KEY, OLD_KEY), (BOT, OLD_BOT)):
            monkeypatch.delenv(name)
            integration_keys.set_key(name, value, owner="test")
    try:
        for name, reference in ABSENT.items():
            assert nerva("vault", "set", name, reference)[0] == 0
            assert nerva("vault", "revoke", name)[0] == 0
        assert until(lambda: hub.router_client() is None and not hub.channel()._running and not hub.channel().token)
        assert until(lambda: not any(row["waiting"] for row in hub.rows().values()))
        for name in ABSENT if way == "remove" else ("",):
            assert nerva("vault", way, *([name] if name else []))[0] == 0
        assert until(lambda: hub.channel()._running and hub.channel().token == OLD_BOT)
        assert until(lambda: hub.router_client() is not None and not any(r["waiting"] for r in hub.rows().values()))
        assert {(hub.rows()[name]["source"], hub.rows()[name]["state"]) for name in ABSENT} == {(home, "ok")}
        hub.telegram.seen.clear()
        assert hub.call(hub.router_client().generate, "synthetic/model", "hi") == "hello"
        assert until(lambda: hub.telegram.seen) and set(hub.telegram.seen) == {OLD_BOT}
    finally:
        assert nerva("vault", "setup", "--address", hub.address)[0] == 0
        for name in ABSENT if home == "hub" else ():
            integration_keys.clear_key(name)


# ── the start ──────────────────────────────────────────────────────────────────

def test_a_hub_that_restarts_while_the_vault_is_down_has_no_key_until_the_vault_has_one(hub):
    assert hub.test_key()["ok"] is True
    hub.stop()
    hub.vault.down = True
    hub.provider.seen.clear()
    hub.telegram.seen.clear()
    hub.start()
    assert hub.client.get("/api/status").status_code == 200
    assert {hub.rows()[name]["state"] for name in (KEY, BOT)} == {"network"}
    assert hub.test_key()["ok"] is False
    for path in data_root().rglob("*"):
        if path.is_file():
            raw = path.read_bytes()
            assert KEY_1.encode() not in raw and BOT_1.encode() not in raw, path
    hub.vault.down = False
    hub.vault.docs.clear()
    hub.ask_again()
    assert {hub.rows()[name]["state"] for name in (KEY, BOT)} == {"missing"}
    assert hub.test_key()["ok"] is False
    assert hub.provider.seen == [] and hub.telegram.seen == []
    hub.hold()
    hub.ask_again()
    assert until(lambda: hub.channel()._running) and set(hub.telegram.seen) == {BOT_1}
    assert hub.test_key()["ok"] is True


def test_the_console_and_the_coordinator_read_a_bound_key_the_same_way(world, monkeypatch):
    """``agents/run.py`` and ``scripts/coordinator.py`` open the leases before they build
    their orchestrator, as the hub does."""
    import asyncio

    from agents import run
    from agents.core import orchestrator
    from agents.core.env_config import env_str
    from agents.core.security.secret_sources import leases
    from scripts import coordinator

    world.stop()
    world.hold()
    assert nerva("vault", "set", KEY, "secret/models/openrouter#key")[0] == 0
    seen = []

    class Built(Exception):
        pass

    def build(_config):
        seen.append(env_str(KEY))
        raise Built

    monkeypatch.setattr(run, "Orchestrator", build)
    monkeypatch.setattr(orchestrator, "Orchestrator", build)
    for entry in (run.main, coordinator._build_orchestrator):
        with pytest.raises(Built):
            asyncio.run(entry())
        leases.stop()
    assert seen == [KEY_1, KEY_1]
