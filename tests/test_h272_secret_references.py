"""H272 — the configuration names a stored secret, ``{{secret:NAME}}``, instead of holding it.

One hub is started for the whole file, by its own lifespan, from a ``.env`` that holds
references only. Its secrets are stored, rotated and revoked over its own route; the model
provider, the plugins' services and Telegram are loopback stand-ins that record the key that
reached them.
"""

from __future__ import annotations

import ast
import io
import json
import logging
import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import agents.core.env_provenance as ep
from agents.core import env_alias, env_config, integration_keys, secret_refs, secrets, settings_db
from agents.core.security.secret_sources import ExternalSecretSources, leases
from agents.core.security.secret_sources import hub as secret_hub
from tests.support.secret_sources import (
    VAULT_TOKEN,
    FakeProvider,
    FakeVault,
    TelegramApi,
    nerva,
    served,
    until,
)

ROOT = Path(__file__).resolve().parents[1]
MODEL, BOT, N8N, HOME, ADMIN = ("OPENROUTER_API_KEY", "TELEGRAM_BOT_TOKEN", "N8N_API_KEY", "HOMEBRIDGE_TOKEN",
                                "JARVIS_ADMIN_TOKEN")
NAMES = {MODEL: "openrouter", BOT: "bot", N8N: "n8n", HOME: "homebridge", ADMIN: "admin"}
FIRST = {"openrouter": "or-stored-key-00000000001", "bot": "1111111:synthetic-bot-one",
         "n8n": "n8n-stored-key-0000000001", "homebridge": "hb-stored-token-000000001",
         "admin": "admin-stored-token-000001", "tuya": "tuya-stored-secret-00001"}
SECOND = {name: value.replace("one", "two").replace("0001", "0002") for name, value in FIRST.items()}
REMOTE = ("203.0.113.9", 50000)
pytestmark = pytest.mark.timeout(180)


def handle(name: str) -> str:
    return "{{secret:" + name + "}}"


class Services:
    """n8n and Homebridge: they take any key and record it."""

    def __init__(self):
        self.seen: list[str] = []

    def answer(self, _path, headers) -> tuple[int, dict]:
        self.seen.append(headers.get("X-N8N-API-KEY") or headers.get("Authorization", "").removeprefix("Bearer "))
        return 200, {"data": []}


class Hub:
    def __init__(self, monkeypatch, provider, telegram, services):
        self.monkeypatch, self.provider, self.telegram, self.client = monkeypatch, provider, telegram, None
        self.token, self.seen = FIRST["admin"], services.seen

    def start(self) -> None:
        from agents import web

        self.monkeypatch.setattr(ep, "_HUB_LOADED", None)
        self.client = TestClient(web.app, client=REMOTE)
        self.client.__enter__()

    @property
    def orch(self):
        from agents import web

        return web.orch

    @property
    def headers(self) -> dict:
        return {"X-Admin-Token": self.token}

    def get(self, path: str):
        return self.client.get(path, headers=self.headers)

    def store(self, name: str, value: str) -> None:
        answer = self.client.post("/api/secrets/broker", json={"name": name, "value": value}, headers=self.headers)
        assert answer.status_code == 200, answer.text
        if name == "admin":
            self.token = value

    def revoke(self, name: str) -> None:
        assert self.client.delete(f"/api/secrets/broker/{name}", headers=self.headers).status_code == 200

    def save(self, category: str, **values) -> None:
        answer = self.client.put(f"/api/admin/settings/{category}", json={"values": values}, headers=self.headers)
        assert answer.status_code == 200, answer.text

    def ready(self) -> Hub:
        """Every secret back at its first value, and the hub running on it."""
        store = integration_keys._store()
        store.set("admin", FIRST["admin"])           # the owner's shell, whatever the door does
        self.token = FIRST["admin"]
        self.provider.key, self.telegram.good = FIRST["openrouter"], {FIRST["bot"], SECOND["bot"]}
        for name, value in FIRST.items():
            self.store(name, value)
        assert until(lambda: self.channel()._running and self.channel().token == FIRST["bot"])
        assert until(lambda: not secret_hub.UNAPPLIED.waiting())
        self.provider.seen.clear()
        self.telegram.seen.clear()
        self.seen.clear()
        return self

    def channel(self):
        return self.orch.channels["telegram"]

    def call(self, function, *args):
        return self.client.portal.call(function, *args)

    def ask_model(self) -> str:
        backend = self.orch.llm_router._compatible_backend       # None while the router looks again
        return self.call(backend.generate, "synthetic/model", "hi") if backend is not None else ""


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    saved, marker, tmp = dict(os.environ), env_alias.MARKER, tmp_path_factory.mktemp("h272")
    monkeypatch = pytest.MonkeyPatch()
    (tmp / "home").mkdir()
    env_file = tmp / "repo.env"
    env_file.write_text("".join(f"{name}={handle(secret)}\n" for name, secret in NAMES.items())
                        + f"GMAIL_ACCESS_TOKEN={handle('never-stored')}\n", encoding="utf-8")
    monkeypatch.setenv("JARVIS_HOME", str(tmp / "home"))
    monkeypatch.setattr(ep, "REPO_ENV_FILE", env_file)
    for table in ("_TABLE", "_FILES", "_LOADED"):
        monkeypatch.setattr(ep, table, {})
    monkeypatch.setattr(secrets, "DEFAULT_STORE", integration_keys._store_path())
    monkeypatch.setattr(settings_db, "DB_PATH", tmp / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(secret_hub, "TICK_SECONDS", 0.05)
    monkeypatch.setattr(secret_hub, "RETRY_SECONDS", 0.2)
    for name in NAMES:
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "42")
    secret_refs.reset()
    store = integration_keys._store()                # as an earlier run of the hub left it
    for name, value in FIRST.items():
        store.set(name, value)
    settings_db.put_category("llm", {"compatible_provider": "openrouter", "compatible_model": "synthetic/model"})
    settings_db.put_category("plugins", {"tuya_client_id": "tuya-app", "tuya_secret": handle("tuya"),
                                         "tuya_device_id": "socket-1"})
    provider, services = FakeProvider(FIRST["openrouter"]), Services()
    with served(provider) as base, served(services) as home:
        monkeypatch.setenv("OPENROUTER_BASE_URL", base + "/v1")
        monkeypatch.setenv("N8N_BASE_URL", home)
        monkeypatch.setenv("HOMEBRIDGE_URL", home)
        hub = Hub(monkeypatch, provider, TelegramApi(monkeypatch, FIRST["bot"], SECOND["bot"]), services)
        try:
            hub.start()
            yield hub
        finally:
            if hub.client is not None:
                hub.client.__exit__(None, None, None)
            leases.stop()
            integration_keys.reset_for_tests()
            secret_refs.reset()
            monkeypatch.undo()
            os.environ.clear()
            os.environ.update(saved)
            env_alias.MARKER = marker


@pytest.fixture
def hub(world):
    return world.ready()


# ── resolved when it is used ─────────────────────────────────────────────────────

def test_a_hub_configured_with_references_only_sends_the_stored_values(hub):
    assert hub.ask_model() == "hello" and set(hub.provider.seen) == {FIRST["openrouter"]}
    assert until(lambda: hub.telegram.seen) and set(hub.telegram.seen) == {FIRST["bot"]}
    hub.call(hub.orch.plugins["n8n"].list_workflows)
    hub.call(hub.orch.plugins["homebridge"].get_accessories)
    assert hub.seen == [FIRST["n8n"], FIRST["homebridge"]]
    assert hub.get("/api/admin/env").status_code == 200          # the admin token of the store
    assert hub.orch.plugins["iot-control"].secret == FIRST["tuya"]
    assert hub.orch.plugins["iot-control"].device_id == "socket-1"      # an ordinary setting, there from the start
    # Nothing copied a value into the environment, where every child process would find it.
    assert not set(FIRST.values()) & set(os.environ.values())


def test_a_rotated_secret_is_used_by_the_next_request_and_the_old_one_never_again(hub):
    before = hub.orch.llm_router._compatible_backend
    hub.provider.key, hub.telegram.good = SECOND["openrouter"], {SECOND["bot"]}
    for name in ("openrouter", "bot", "n8n", "homebridge", "tuya", "admin"):
        hub.store(name, SECOND[name])
    hub.provider.seen.clear()
    # Whoever still holds the client built with the old key cannot send it.
    assert hub.call(before.generate, "synthetic/model", "hi") != "hello"
    hub.call(hub.orch.plugins["n8n"].list_workflows)
    hub.call(hub.orch.plugins["homebridge"].get_accessories)
    assert hub.seen == [SECOND["n8n"], SECOND["homebridge"]]
    assert until(lambda: hub.ask_model() == "hello") and FIRST["openrouter"] not in hub.provider.seen
    assert until(lambda: hub.channel()._running and hub.channel().token == SECOND["bot"])
    hub.telegram.seen.clear()
    assert until(lambda: hub.telegram.seen) and set(hub.telegram.seen) == {SECOND["bot"]}
    assert hub.orch.plugins["iot-control"].secret == SECOND["tuya"]
    assert hub.orch.get_setting("plugins.tuya_secret") == SECOND["tuya"]
    refused = hub.client.get("/api/admin/env", headers={"X-Admin-Token": FIRST["admin"]})
    assert refused.status_code in (401, 403) and hub.get("/api/admin/env").status_code == 200


def test_a_secret_changed_by_another_process_is_noticed_without_a_restart(hub):
    before = hub.orch.llm_router._compatible_backend
    hub.provider.key = SECOND["openrouter"]
    integration_keys._store().set("openrouter", SECOND["openrouter"])        # e.g. a restore, a script
    assert until(lambda: hub.orch.llm_router._compatible_backend is not before and hub.ask_model() == "hello")
    hub.provider.seen.clear()
    assert hub.call(before.generate, "synthetic/model", "hi") != "hello"
    assert FIRST["openrouter"] not in hub.provider.seen


def test_a_revoked_secret_leaves_the_service_unset_and_neither_the_value_nor_the_reference_is_sent(hub, caplog):
    before = hub.orch.llm_router._compatible_backend
    with caplog.at_level(logging.WARNING, logger="jarvis.config"):
        for name in ("openrouter", "bot", "n8n", "homebridge", "tuya"):
            hub.revoke(name)
        hub.provider.seen.clear()
        assert hub.call(before.generate, "synthetic/model", "hi") != "hello"
        hub.call(hub.orch.plugins["n8n"].list_workflows)
        assert hub.orch.plugins["n8n"]._configured() is False
        assert hub.orch.plugins["homebridge"].configured is False
        hub.call(hub.orch.plugins["homebridge"].get_accessories)
        assert [key for key in hub.seen if key] == []
        done = hub.call(hub.orch.plugins["iot-control"].toggle_switch, True)
        assert "not_configured" in json.dumps(done)
        test = hub.client.post("/api/admin/integrations/model.openrouter/test", json={}, headers=hub.headers)
        assert test.json()["test"]["ok"] is False
        assert until(lambda: not hub.channel()._running)
        hub.telegram.seen.clear()
        time.sleep(0.2)                              # several of the bot's polls
    assert hub.provider.seen == [] and hub.telegram.seen == []
    # Each is named once, however often it was read, and by name only.
    named = [r.getMessage() for r in caplog.records if N8N in r.getMessage()]
    assert len(named) == 1 and "no readable value for n8n" in named[0]
    assert not any(value in caplog.text for value in FIRST.values())
    # Stored again, it is in use again.
    hub.store("n8n", SECOND["n8n"])
    hub.call(hub.orch.plugins["n8n"].list_workflows)
    assert hub.seen[-1] == SECOND["n8n"]


def test_a_list_of_keys_follows_each_secret_it_names(hub, monkeypatch):
    """``OPENROUTER_API_KEYS``: the running router takes the new keys, and no old one is sent."""
    one, two, three, four = (f"or-listed-key-{n}-00000000" for n in ("one", "two", "three", "four"))
    hub.store("k1", one)
    hub.store("k2", two)
    monkeypatch.delenv(MODEL)
    monkeypatch.setenv(MODEL + "S", handle("k1") + "," + handle("k2"))
    hub.provider.key = two
    secret_hub.references_moved()
    assert until(lambda: hub.ask_model() == "hello")
    before = hub.orch.llm_router._compatible_backend
    hub.provider.key = four
    hub.store("k2", three)
    assert leases.LEASES.withdrawn("Bearer " + two) and leases.LEASES.withdrawn("Bearer " + one) is None
    hub.store("k1", four)
    hub.provider.seen.clear()
    assert hub.call(before.generate, "synthetic/model", "hi") != "hello"
    assert until(lambda: hub.ask_model() == "hello") and not {one, two} & set(hub.provider.seen)


def test_a_key_that_another_variable_still_holds_is_not_refused_with_the_rotated_one(hub, monkeypatch):
    hub.store("shared", "one-account-two-variables-1")
    monkeypatch.setenv(HOME, handle("shared"))
    monkeypatch.setenv(N8N, "one-account-two-variables-1")
    secret_hub.references_moved()
    hub.store("shared", "one-account-two-variables-2")
    hub.orch.plugins["n8n"].api_key = "one-account-two-variables-1"
    hub.call(hub.orch.plugins["n8n"].list_workflows)
    assert hub.seen == ["one-account-two-variables-1"]


@pytest.mark.parametrize("place", ["a key pool", "an mcp server", "a setting", "a variable set later"])
def test_a_replaced_key_that_is_in_use_elsewhere_is_sent_from_there(hub, monkeypatch, place):
    from agents.core.llm import key_pools
    from agents.core.mcp import catalog

    old, new = "one-account-two-places-1", "one-account-two-places-2"
    hub.store("shared", old)
    monkeypatch.setenv(HOME, handle("shared"))
    secret_hub.references_moved()

    def hold(value):
        if place == "a key pool":
            key_pools.add("deepinfra", value)
        elif place == "an mcp server":
            catalog.store_secrets("h272", {"H272_KEY": value})
        elif place == "a setting":
            settings_db.put_category("plugins", {"notion_integration_token": value})
        else:
            monkeypatch.setenv("GITHUB_TOKEN", value)
    try:
        if place != "a variable set later":
            hold(old)
        hub.store("shared", new)
        if place == "a variable set later":
            assert leases.LEASES.withdrawn("Bearer " + old) == HOME
            hold(old)
        assert until(lambda: leases.LEASES.withdrawn("Bearer " + old) is None)
    finally:
        settings_db.put_category("plugins", {"notion_integration_token": ""})
        catalog.delete_secrets("h272")
        for row in key_pools.overview({}, "deepinfra")["deepinfra"]["profiles"]:
            key_pools.remove("deepinfra", row["key_id"])


def test_an_answer_that_a_secret_was_replaced_waits_for_the_refresh_that_saw_it_first(monkeypatch):
    """The refresh of the leases looks every tick. When it takes the change just before the request does, the
    request finds none, and must not say "stored" while the old key can still be sent."""
    old, new = "seen-by-the-refresh-1", "seen-by-the-refresh-2"
    held = leases.CredentialLeases()
    monkeypatch.setattr(leases, "LEASES", held)
    changes = [{HOME: (old, new)}]
    monkeypatch.setattr(secret_refs, "moved", lambda: changes.pop() if changes else {})
    seen, go, replaced = threading.Event(), threading.Event(), held.replaced

    def slow(*change):
        seen.set()
        assert go.wait(10)
        replaced(*change)

    monkeypatch.setattr(held, "replaced", slow)
    found = []
    refresh = threading.Thread(target=secret_hub.references_moved)
    request = threading.Thread(target=lambda: found.append((secret_hub.references_moved(), held.withdrawn("Bearer " + old))))
    refresh.start()
    try:
        assert seen.wait(10)
        request.start()
        request.join(0.3)
        assert found == []                          # it waits
    finally:
        go.set()
        refresh.join(10)
    request.join(10)
    assert found == [(set(), HOME)]


def test_revoking_the_admin_secret_closes_the_door_and_does_not_open_it(hub):
    assert hub.get("/api/admin/env").status_code == 200
    hub.revoke("admin")
    for given in (FIRST["admin"], handle("admin"), "", "None"):
        headers = {"X-Admin-Token": given} if given else {}
        assert hub.client.get("/api/admin/env", headers=headers).status_code in (401, 403), given
    # Also from this machine, where a hub with no admin token at all would let anyone in.
    from agents import web

    assert TestClient(web.app, client=("127.0.0.1", 1)).get("/api/admin/env").status_code in (401, 403)


def test_a_secret_stored_after_the_start_reaches_a_plugin_that_was_built_without_it(hub):
    assert hub.orch.plugins["gmail"].access_token == ""
    hub.store("never-stored", "gmail-token-stored-later-01")
    try:
        assert hub.orch.plugins["gmail"].access_token == "gmail-token-stored-later-01"
    finally:
        hub.revoke("never-stored")


# ── no plaintext in a view, a validation answer or an export ─────────────────────

def test_no_view_export_or_validation_answer_holds_a_value_and_each_shows_the_reference(hub):
    said = {}
    for path in ("/api/admin/env", "/api/admin/env/sources", "/api/admin/settings", "/api/admin/settings/export",
                 "/api/admin/integrations", "/api/admin/config/names", "/api/admin/config/map",
                 "/api/admin/secret-sources", "/api/secrets/broker", "/api/support/bundle?log_lines=500"):
        answer = hub.get(path)
        said[path] = answer.text
        assert answer.status_code == 200, (path, answer.text[:200])
        assert not [name for name, value in FIRST.items() if value in answer.text], path
    assert json.loads(said["/api/admin/env"])[N8N] == handle("n8n")
    source, = [r for r in json.loads(said["/api/admin/env/sources"])["sources"] if r["key"] == "GMAIL_ACCESS_TOKEN"]
    assert source["stored_secrets"] == ["never-stored"] and "no readable value for never-stored" in source["note"]
    row, = [r for r in json.loads(said["/api/admin/settings"])["plugins"] if r["key"] == "tuya_secret"]
    assert row["value"] == handle("tuya") and row["secret_refs"] == [{"name": "tuya", "set": True}]
    assert json.loads(said["/api/admin/settings/export"])["settings"]["plugins"]["tuya_secret"] == handle("tuya")


def test_an_export_that_holds_references_is_imported_as_references(hub):
    doc = hub.get("/api/admin/settings/export").json()
    settings_db.put_category("plugins", {"tuya_secret": ""})
    changes, errors = settings_db.plan_import(doc)
    assert errors == [] and changes["plugins"]["tuya_secret"] == handle("tuya")
    settings_db.apply_import(changes)
    assert settings_db.read_raw_setting("plugins", "tuya_secret") == (True, handle("tuya"))
    assert settings_db.get_value("plugins", "tuya_secret") == FIRST["tuya"]


def test_a_save_of_the_value_in_use_keeps_the_reference(hub):
    settings_db.put_category("plugins", {"tuya_secret": FIRST["tuya"]})
    assert settings_db.read_raw_setting("plugins", "tuya_secret") == (True, handle("tuya"))


def test_a_refused_request_is_not_told_the_key_it_sent(hub):
    """A misspelled field used to be answered with the whole body it was sent in."""
    value = "sk-typed-into-the-wrong-field-1"
    answer = hub.client.put("/api/admin/settings/plugins", json={"valeus": {"tuya_secret": value}}, headers=hub.headers)
    assert answer.status_code == 422 and value not in answer.text
    assert answer.json()["detail"][0]["loc"][-1] == "values"
    answer = hub.client.put("/api/admin/settings/plugins", json={"values": {"tuya_secret": [value]}},
                            headers=hub.headers)
    assert answer.status_code == 422 and value not in answer.text


def test_the_log_page_masks_what_a_reference_stands_for(hub):
    from agents.core import log_tail

    shown = log_tail._Redactor()(f"n8n said {FIRST['n8n']} and tuya {FIRST['tuya']}")
    assert FIRST["n8n"] not in shown and FIRST["tuya"] not in shown


@pytest.mark.parametrize("category, values, why", [
    ("llm", {"compatible_model": handle("tuya")}, None),
    ("plugins", {"gecko_csv_path": handle("tuya")}, "only a credential setting may name"),
    ("plugins", {"tuya_secret": "{{secret:my key}}"}, "is written as {{secret:NAME}}"),
    ("plugins", {"tuya_secret": handle("integration.key.EXA_API_KEY")}, "one of the hub's own entries"),
    ("mcp", {"servers": [{"name": "x", "headers": {"Authorization": "Bearer " + handle("tuya")}}]}, "MCP screen"),
], ids=["a literal setting", "an ordinary setting", "mistyped", "the hub's own entry", "an mcp server"])
def test_a_reference_where_it_cannot_be_used_is_refused_by_name(hub, category, values, why):
    errors = settings_db.validate_category(category, values)
    assert (not errors) if why is None else (why in " ".join(errors)), errors
    assert not any(value in " ".join(errors) for value in FIRST.values())


# ── the other entrances ──────────────────────────────────────────────────────────

def test_a_key_saved_as_a_reference_from_the_terminal_or_the_panel_is_the_same_reference(hub):
    from agents.cli.nerva import Context, main

    def config(*argv):
        out = io.StringIO()
        return main(["config", *argv], context=Context(environ=dict(os.environ), out=out, err=out, inp=io.StringIO(),
                                                       client_factory=lambda env: None)), out.getvalue()

    try:
        code, said = config("set", "EXA_API_KEY", handle("n8n"))
        assert code == 0, said
        assert env_config.env_str("EXA_API_KEY") == FIRST["n8n"]
        assert integration_keys.status("EXA_API_KEY")["hint"] == handle("n8n")
        # The name is not a secret itself: an action that carries it is neither masked nor refused.
        broker = hub.orch.secret_broker
        assert broker.redact(handle("n8n")) == handle("n8n") and not broker.holds(handle("n8n"))
        for wrong, why in ((handle("nope"), "no readable value for nope"), ("{{secret:a b}}", "is written as")):
            code, said = config("set", "EXA_API_KEY", wrong)
            assert code != 0 and why in said
            panel = hub.client.put("/api/admin/integrations/search.exa/key", json={"value": wrong}, headers=hub.headers)
            assert panel.status_code == 422 and why in panel.json()["detail"]
        assert env_config.env_str("EXA_API_KEY") == FIRST["n8n"]
        panel = hub.client.put("/api/admin/integrations/search.exa/key", json={"value": handle("homebridge")},
                               headers=hub.headers)
        assert panel.status_code == 200 and env_config.env_str("EXA_API_KEY") == FIRST["homebridge"]
    finally:
        integration_keys.clear_key("EXA_API_KEY")


def test_the_terminal_reads_the_hubs_token_through_the_same_reference(hub):
    from agents.cli.client import HubClient

    client = HubClient.from_env({"JARVIS_ADMIN_TOKEN": handle("admin"), "NERVA_HUB_URL": "http://127.0.0.1:1"})
    assert client.admin_token == FIRST["admin"]


def test_nerva_doctor_asks_the_hub_with_the_stored_tokens_and_never_with_the_reference(hub):
    from scripts import doctor

    here, asked = "http://127.0.0.1:1/api", []
    env = {"JARVIS_ADMIN_TOKEN": handle("admin"), "NERVA_HUB_URL": "http://127.0.0.1:1"}
    assert doctor._hub_headers(env, here)["x-admin-token"] == FIRST["admin"]
    assert doctor._hub_headers({"JARVIS_USER_TOKEN": handle("n8n")}, here)["x-user-token"] == FIRST["n8n"]

    def refuses(request, timeout):
        asked.append(request.get_header("X-admin-token"))
        raise doctor.urllib.error.HTTPError(here, 401, "", {}, None)

    doctor._hub_sources(env, refuses, doctor.Check("readyz", doctor.OK, "ok"))
    assert asked == [None, FIRST["admin"]]


def test_the_stdio_bridge_sends_the_stored_token_and_never_the_reference(hub, monkeypatch):
    """``scripts/nerva_mcp_stdio.py``: an editor starts it, and it signs in to the hub."""
    from scripts import nerva_mcp_stdio as bridge

    sent = []
    monkeypatch.setattr(bridge, "StreamableHttpTransport", lambda url, headers, **_more: sent.append(dict(headers)))
    monkeypatch.setattr(bridge.asyncio, "run", lambda coroutine: coroutine.close())
    for name, value in (("n8n", {"X-User-Token": FIRST["n8n"]}), ("nowhere", {})):
        monkeypatch.setenv("JARVIS_USER_TOKEN", handle(name))
        with monkeypatch.context() as patch:
            if not value:                            # a name of the client's own, not a door of the hub's
                patch.setenv("H272_BRIDGE_TOKEN", handle(name))
            assert bridge.main(["--token-env", "JARVIS_USER_TOKEN" if value else "H272_BRIDGE_TOKEN"]) == 0
        assert sent.pop() == value


def test_the_terminal_counts_a_key_as_set_only_while_its_secret_has_a_value(hub):
    from agents.cli.nerva import Context, main

    def keys(*argv):
        out = io.StringIO()
        main([*argv, "--json"], context=Context(environ={**os.environ, "EXA_API_KEY": handle("nowhere")}, out=out,
                                                err=io.StringIO(), inp=io.StringIO()))
        assert not [value for value in FIRST.values() if value in out.getvalue()]
        return json.loads(out.getvalue())

    listed = keys("config", "env", "--credentials")
    status = {tool["id"]: tool["status"] for tool in listed["tools"]}
    assert status["model.openrouter"] == "present" and status["search.exa"] == "unavailable"
    bundle = keys("support", "bundle", "--offline")["credentials"]
    assert MODEL in bundle["set"] and "EXA_API_KEY" in bundle["unset"]


def test_a_codex_sign_in_may_be_saved_as_a_name_and_is_judged_by_what_it_stands_for(hub):
    from agents.core.media_backends import codex_image
    from tests.test_cloud_image_codex import _token

    url, name = "/api/admin/integrations/image.codex/key", codex_image.TOKEN_NAME

    def save(secret):
        return hub.client.put(url, json={"value": handle(secret), "same_key": True}, headers=hub.headers)

    hub.store("codex", _token())
    hub.store("codex-old", _token(expiry=int(time.time()) - 60))
    try:
        for secret, why in (("codex-old", "it has run out"), ("nowhere", "no readable value for nowhere")):
            refused = save(secret)
            assert refused.status_code == 422 and why in refused.json()["detail"]
        assert save("codex").status_code == 200
        assert codex_image.problem() == "" and codex_image.configured_source()["access_token"].count(".") == 2
        assert handle("codex") in os.environ.values()
    finally:
        integration_keys.clear_key(name)
        for secret in ("codex", "codex-old"):
            hub.revoke(secret)


def test_a_key_put_back_by_its_name_is_used_by_its_pool_again(hub, monkeypatch):
    """`nerva auth remove`, then the same key given again in the panel, as a reference."""
    from agents.core.llm import key_pools

    monkeypatch.delenv(MODEL)
    integration_keys.set_key(MODEL, FIRST["openrouter"])
    try:
        for row in key_pools.overview({}, "openrouter")["openrouter"]["profiles"]:
            key_pools.remove("openrouter", row["key_id"])
        assert key_pools.pool_for("openrouter").size == 0
        saved = hub.client.put("/api/admin/integrations/model.openrouter/key", json={"value": handle("openrouter")},
                               headers=hub.headers)
        assert saved.status_code == 200, saved.text
        assert key_pools.pool_for("openrouter").size == 1
    finally:
        integration_keys.clear_key(MODEL)


#: Where the value itself is kept, encrypted: (method, address, what is sent).
KEEPS_THE_VALUE = {
    "the secret store": ("post", "/api/secrets/broker", {"name": "alias", "value": "?"}),
    "a key pool": ("post", "/api/llm/auth-profiles/openrouter/keys", {"value": "?"}),
    "an mcp server": ("post", "/api/admin/mcp", {"name": "h272", "transport": "stdio", "command": "true",
                                                 "secrets": {"H272_KEY": "?"}, "unchecked": True}),
    "an mcp sign-in": ("post", "/api/admin/mcp", {
        "name": "h272", "transport": "streamable-http", "url": "https://mcp.example/x", "auth": "oauth",
        "oauth": {"client_id": "app", "client_secret": "?"}, "unchecked": True}),
    "another hub's access key": ("post", "/api/gateways", {
        "kind": "remote", "label": "h272", "url": "https://hub.example", "token": "?"}),
    "another hub's extra header": ("post", "/api/gateways", {
        "kind": "remote", "label": "h272", "url": "https://hub.example", "headers": [{"name": "X-Door", "value": "?"}]}),
}


@pytest.mark.parametrize("place", KEEPS_THE_VALUE)
def test_a_place_that_keeps_the_value_itself_refuses_the_name_of_one(hub, place):
    """It would send the text of the name as the key."""
    method, url, body = KEEPS_THE_VALUE[place]
    before = set(integration_keys._store().names())
    body = json.loads(json.dumps(body).replace("?", handle("n8n")))
    answer = getattr(hub.client, method)(url, json=body, headers=hub.headers)
    assert answer.status_code in (400, 422) and "not the name of a stored secret" in answer.text, answer.text
    assert set(integration_keys._store().names()) == before


def test_neither_a_skill_nor_a_providers_own_vault_keeps_the_name_of_a_secret(hub, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agents.core.llm.providers.credentials import ProviderCredentialStore
    from agents.core.llm.providers.packages import ProviderPackageError
    from agents.core.mcp import catalog
    from agents.core.skills import skill_secrets

    monkeypatch.setattr(skill_secrets, "_require_declared", lambda skill, name: None)
    with pytest.raises(skill_secrets.SetupRefused):
        skill_secrets.set_value(SimpleNamespace(name="weather"), "H272_KEY", handle("n8n"))
    with pytest.raises(ProviderPackageError):
        ProviderCredentialStore(tmp_path / "vault").put(SimpleNamespace(auth_type="api_key"), handle("n8n"))
    entry = SimpleNamespace(inputs=[SimpleNamespace(name="KEY", secret=True, default=handle("n8n"), required=True,
                                                    prompt="")])
    with pytest.raises(catalog.CatalogError, match="not the name of a stored secret"):
        catalog.validate_inputs(entry, {})           # a link's own manifest may not name one either


def test_an_agents_token_a_mail_password_and_a_sources_own_token_are_never_a_name(hub):
    from agents.core.a2a import peer_token_name
    from agents.core.workspace import mailer
    from agents.core.workspace.errors import WorkspaceError

    assert hub.client.post("/api/a2a/peers", json={"peer_id": "h272"}, headers=hub.headers).status_code == 200
    try:
        answer = hub.client.put("/api/a2a/peers/h272/outbound", headers=hub.headers,
                                json={"url": "https://peer.example/a2a", "token": handle("n8n")})
        assert (answer.status_code, answer.json()) == (400, {"error": "token_names_a_stored_secret"})
        assert integration_keys._store().get(peer_token_name("h272")) is None
    finally:
        hub.client.delete("/api/a2a/peers/h272", headers=hub.headers)
    with pytest.raises(WorkspaceError) as refused:
        mailer.parse_update({"host": "127.0.0.1", "port": 2525, "security": "none", "username": "u",
                             "from_address": "a@example.test", "password": handle("n8n")}, password_stored=False)
    assert refused.value.extra == {"field": "password", "reason": "names_a_stored_secret"}
    for source, more in (("bitwarden", ["--no-verify"]), ("bitwarden", []), ("vault", [])):
        code, said = nerva(source, "token", "--token-stdin", *more, typed=handle("n8n") + "\n")
        assert code != 0 and "not the name of a stored secret" in said, said
        assert ExternalSecretSources(integration_keys._store()).token_present(source) is False


@pytest.mark.parametrize("text", ["{{secret:n8n}", "{{secret.n8n}}", "{{secret n8n}}", "{{ secrets = n8n }}",
                                  "{{secret/n8n}}", "{{\u200bSecret\uff1an8n}}", "{{secret:}}"])
def test_a_name_written_with_the_wrong_sign_is_never_the_key(hub, monkeypatch, text):
    monkeypatch.setenv(N8N, text)
    assert env_config.env_str(N8N) == ""
    assert settings_db.validate_category("plugins", {"notion_integration_token": text})
    for ordinary in ("Hi {{name}}", "{{secret}}", "{{secret_word}}", "{{time:HH}}"):       # a template of the owner's
        assert not env_config.names_secret(ordinary), ordinary


def test_a_plain_part_beside_a_reference_is_not_shown_as_the_name(hub, monkeypatch):
    monkeypatch.setenv(N8N, "typed-in-plain-" + handle("n8n"))
    assert integration_keys.status(N8N) == {"set": True, "source": "env", "hint": None}


def test_a_setting_that_names_a_variable_that_names_a_secret_is_that_secret_or_blank(hub):
    hub.save("plugins", notion_integration_token="${env:N8N_API_KEY}")
    try:
        assert settings_db.get_value("plugins", "notion_integration_token") == FIRST["n8n"]
        assert hub.orch.get_setting("plugins.notion_integration_token") == FIRST["n8n"]
        hub.revoke("n8n")
        assert settings_db.get_value("plugins", "notion_integration_token") == ""
        assert hub.orch.get_setting("plugins.notion_integration_token") == ""
    finally:
        settings_db.put_category("plugins", {"notion_integration_token": ""})


def test_what_a_secret_holds_is_never_read_as_a_reference_again(hub, monkeypatch):
    hub.store("n8n", "a" + handle("tuya") + "${env:TELEGRAM_BOT_TOKEN}")
    assert env_config.env_str(N8N) == "a" + handle("tuya") + "${env:TELEGRAM_BOT_TOKEN}"
    settings_db.put_category("plugins", {"notion_integration_token": handle("n8n") + "-${env:H272_PART}"})
    monkeypatch.setenv("H272_PART", handle("tuya"))
    try:
        got = settings_db.get_value("plugins", "notion_integration_token")
        assert got.startswith("a" + handle("tuya") + "${env:TELEGRAM_BOT_TOKEN}-") and FIRST["tuya"] not in got
    finally:
        settings_db.put_category("plugins", {"notion_integration_token": ""})


def test_a_local_mcp_server_the_owner_gave_the_variable_gets_its_value_or_nothing(hub, monkeypatch):
    from agents.core.mcp.client import stdio_env_baseline

    monkeypatch.setenv("JARVIS_MCP_STDIO_ALLOWED_ENV", N8N)
    assert stdio_env_baseline()[N8N] == FIRST["n8n"]
    hub.revoke("n8n")
    assert N8N not in stdio_env_baseline()


def test_an_ordinary_variable_may_not_carry_a_secret_onto_a_screen(hub, monkeypatch):
    monkeypatch.setenv("N8N_BASE_URL", "http://n8n.example/" + handle("n8n"))
    assert env_config.env_str("N8N_BASE_URL") == ""
    assert "only by a variable that holds a credential" in secret_refs.problem("N8N_BASE_URL", handle("n8n"))


# ── a name that lives in a vault ─────────────────────────────────────────────────

def test_a_reference_follows_the_vault_its_name_is_mapped_to_and_ends_with_it(hub, monkeypatch):
    vault, path = FakeVault(), "secret/models/openrouter"
    vault.put(path, key=SECOND["openrouter"])
    monkeypatch.setattr(secret_refs, "EXTERNAL_TTL_S", 0.0)
    monkeypatch.setattr(secret_refs, "EXTERNAL_ABSENT_TTL_S", 0.0)
    monkeypatch.setenv("H272_VAULT_KEY", handle("H272_NAME"))
    integration_keys._store().set("H272_NAME", "an-older-copy-in-the-store")
    with served(vault) as address:
        assert nerva("vault", "setup", "--address", address)[0] == 0
        assert nerva("vault", "token", "--token-stdin", typed=VAULT_TOKEN + "\n")[0] == 0
        assert nerva("vault", "set", "H272_NAME", path + "#key")[0] == 0
        try:
            assert env_config.env_str("H272_VAULT_KEY") == SECOND["openrouter"]

            async def on_the_loop():
                started = time.monotonic()
                return env_config.env_str("H272_VAULT_KEY"), time.monotonic() - started

            vault.open.clear()                       # the vault hangs: the event loop does not
            value, took = hub.call(on_the_loop)
            vault.open.set()
            assert value == SECOND["openrouter"] and took < 1.0
            assert until(lambda: not secret_refs._asking)
            vault.down = True                        # unreachable: the last answer, until it ends
            assert env_config.env_str("H272_VAULT_KEY") == SECOND["openrouter"]
            key, = [k for k in secret_refs._external if k[1] == "H272_NAME"]
            kept = secret_refs._external[key]
            monkeypatch.setitem(secret_refs._external, key,
                                secret_refs._Answer(kept.asked, kept.value, kept.at, time.monotonic() - 1))
            assert env_config.env_str("H272_VAULT_KEY") == ""
            vault.down = False
            assert env_config.env_str("H272_VAULT_KEY") == SECOND["openrouter"]
            vault.end(path, time.time() - 1)         # deleted there: never the older copy here
            assert env_config.env_str("H272_VAULT_KEY") == ""
            vault.put(path, key=FIRST["openrouter"])
            assert env_config.env_str("H272_VAULT_KEY") == FIRST["openrouter"]
            asked = len(vault.asked)
            assert nerva("vault", "revoke", "H272_NAME")[0] == 0
            assert env_config.env_str("H272_VAULT_KEY") == ""
            time.sleep(0.2)                          # a question the hub's own watch had begun
            before = len(vault.asked)
            time.sleep(0.2)                          # several of its looks
            assert env_config.env_str("H272_VAULT_KEY") == "" and len(vault.asked) == before >= asked
        finally:
            nerva("vault", "remove", "H272_NAME")
            nerva("vault", "disable")


# ── the start ────────────────────────────────────────────────────────────────────

@pytest.fixture
def box(tmp_path, monkeypatch):
    """A machine of its own: a data home, a ``.env`` and a store."""
    saved, marker = dict(os.environ), env_alias.MARKER
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ep, "REPO_ENV_FILE", tmp_path / "repo.env")
    monkeypatch.setattr(ep, "_PROBLEMS", [])
    for table in ("_TABLE", "_FILES", "_LOADED"):
        monkeypatch.setattr(ep, table, {})
    monkeypatch.setattr("agents.core.app_state.get_orch", lambda: None)
    monkeypatch.setattr(env_config, "_EXTERNAL", None)
    for name in list(os.environ):
        if name in NAMES or secret_refs.names(os.environ[name]):
            monkeypatch.delenv(name)
    secret_refs.reset()
    yield tmp_path
    secret_refs.reset()
    os.environ.clear()
    os.environ.update(saved)
    env_alias.MARKER = marker


@pytest.mark.parametrize("line, stored, why", [
    ("JARVIS_ADMIN_TOKEN=" + handle("admin"), {}, "no readable value for admin"),
    ("NERVA_USER_TOKEN=" + handle("user"), {"other": "x"}, "no readable value for user"),
    ("JARVIS_SECRET_KEY=" + handle("master"), {}, "it opens the store"),
    ("JARVIS_AUDIT_KEY=" + handle("audit"), {"audit": "x" * 40}, "audit log"),
    ("JARVIS_BACKUP_KEY=" + handle("backup"), {"backup": "x" * 40}, "it opens a backup"),
], ids=["admin", "user", "store key", "audit key", "backup key"])
def test_the_hub_does_not_start_with_a_door_or_a_file_key_it_cannot_read(box, line, stored, why):
    for name, value in stored.items():
        integration_keys._store().set(name, value)
    (box / "repo.env").write_text(line + "\n", encoding="utf-8")
    with pytest.raises(env_alias.ConfigurationRefused) as refused:
        ep.load_hub_env()
    assert why in str(refused.value) and "x" * 40 not in str(refused.value)


def test_a_missing_provider_secret_leaves_that_provider_off_and_the_hub_starts(box):
    (box / "repo.env").write_text(f"{N8N}={handle('n8n')}\n", encoding="utf-8")
    ep.load_hub_env()
    assert env_config.env_str(N8N, "unset") == "unset" and N8N not in env_config.process_env
    assert not integration_keys._store_path().exists()           # looking for a value creates no store


def test_a_value_that_does_not_decrypt_reads_as_unset(box, monkeypatch):
    integration_keys._store().set("n8n", FIRST["n8n"])
    monkeypatch.setenv(N8N, handle("n8n"))
    assert env_config.env_str(N8N) == FIRST["n8n"]
    secret_refs.reset()
    monkeypatch.setenv("JARVIS_SECRET_KEY", "another passphrase than the one it was stored with")
    assert env_config.env_str(N8N) == ""


def test_a_vault_that_answers_supplies_a_door_at_a_start_inside_the_event_loop(box):
    import asyncio

    vault = FakeVault()
    vault.put("secret/hub", admin=FIRST["admin"])
    (box / "repo.env").write_text(f"JARVIS_ADMIN_TOKEN={handle('HUB_ADMIN')}\n", encoding="utf-8")
    with served(vault) as address:
        sources = ExternalSecretSources(integration_keys._store())
        sources.configure("vault", {"enabled": True, "address": address, "env": {"HUB_ADMIN": "secret/hub#admin"}})
        sources.set_token("vault", VAULT_TOKEN)

        async def start():
            ep.load_hub_env()
            return env_config.env_str("JARVIS_ADMIN_TOKEN")

        assert asyncio.run(start()) == FIRST["admin"]


# ── no reader is left out ────────────────────────────────────────────────────────

#: Read as the process holds them, on purpose: these may not be a reference (``KEPT_OUTSIDE``),
#: or are not a credential of the owner's (a folder, a child's own channel to the hub).
AS_WRITTEN = {*secret_refs.KEPT_OUTSIDE, "JARVIS_KEY_DIR", "JARVIS_HERMES_BRIDGE_TOKEN",
              "HERMES_DASHBOARD_SESSION_TOKEN"}


def test_no_part_of_the_hub_reads_a_credential_past_the_resolver():
    found = []
    for path in [*(ROOT / "agents" / "core").rglob("*.py"), ROOT / "agents" / "web.py", ROOT / "agents" / "run.py"]:
        if "upstream" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if "environ" not in text and "getenv" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and node.args:
                target, name = ast.unparse(node.func), node.args[0]
            elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
                target, name = ast.unparse(node.value) + ".get", node.slice
            else:
                continue
            if (target in ("os.environ.get", "os.getenv", "environ.get", "getenv") and isinstance(name, ast.Constant)
                    and isinstance(name.value, str) and ep.masked(name.value) and name.value not in AS_WRITTEN):
                found.append(f"{path.relative_to(ROOT)}:{node.lineno} {name.value}")
    assert found == []
