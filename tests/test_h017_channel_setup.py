"""H017: a person connects their Telegram bot from the terminal: the command asks for the token, tests it
with Telegram, stores it and starts the bot in the hub that is running, with no restart.

The hub is the real app with its lifespan, the command is the real ``nerva``, and Telegram answers on
loopback (``tests/support/telegram_setup.py``) under the certificate of ``api.telegram.org``.
"""
from __future__ import annotations

import json
import logging
import os
import time
from types import SimpleNamespace

import pytest

from tests.support.telegram_setup import BAD, GOOD, OTHER, BotApi, nerva

OWNER, STRANGER = 4101, 4102
NAMES = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USER_IDS", "TELEGRAM_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY",
         "NO_PROXY", "https_proxy", "http_proxy", "all_proxy", "no_proxy", "SSL_CERT_FILE", "AUTONOMY_OWNER_CHAT_ID")


class Logs(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """One hub without a bot, for the whole file."""
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import channel_config, integration_keys, settings_db

    folder = tmp_path_factory.mktemp("h017")
    patch = pytest.MonkeyPatch()
    for name in NAMES:
        patch.setenv(name, "")
        patch.delenv(name)
    patch.setattr(integration_keys, "_store_path", lambda: folder / "security" / "secrets.enc")
    patch.setattr(settings_db, "DB_PATH", folder / "settings.db")
    patch.setattr(settings_db, "_initialized", False)
    patch.setattr(settings_db, "_wal_set", False)
    patch.setattr(web, "ADMIN_TOKEN", "adm-setup")
    channel_config.reset_for_tests()
    integration_keys.reset_for_tests()
    logs = Logs()
    from agents.core.security.log_redaction import SecretRedactionFilter
    with BotApi(folder) as api, TestClient(web.app) as client:
        logging.getLogger().addHandler(logs)
        try:
            yield SimpleNamespace(client=client, api=api, web=web, logs=logs, redactor=SecretRedactionFilter,
                                  store=folder / "security" / "secrets.enc")
        finally:
            logging.getLogger().removeHandler(logs)
    channel_config.reset_for_tests()
    integration_keys.reset_for_tests()
    patch.undo()


@pytest.fixture
def hub(world, monkeypatch):
    """The hub as it is before anybody connected a bot; what a test connects is closed again."""
    from agents.core import channel_config, integration_keys, settings_db

    monkeypatch.setenv("HTTPS_PROXY", world.api.proxy)
    monkeypatch.setenv("SSL_CERT_FILE", world.api.certificate)
    world.api.good, world.api.conflict = {GOOD}, False
    world.api.calls.clear()
    world.logs.lines.clear()
    world.logs.filters[:] = [world.redactor()]     # as the hub's own handlers have it
    yield world
    manager = world.web.orch.channel_manager
    if (bot := manager.get("telegram")) is not None:
        world.client.portal.call(bot.stop)
        manager.channels.pop("telegram")
        manager._platform_paused.clear()
        manager._next_credential.clear()
    for name in channel_config.secret_names():
        if integration_keys.stored_copy(name):
            integration_keys.clear_key(name)
    settings_db.put_category("channels", {"config": {}})
    settings_db.put_category("autonomy", {"owner_chat_id": ""})
    channel_config.reset_for_tests()
    world.web.orch.load_runtime_settings()


def bot(hub):
    return hub.web.orch.channels.get("telegram")


def row(hub):
    reply = hub.client.get("/api/admin/channels/config", headers={"X-Admin-Token": "adm-setup"})
    return next(c for c in reply.json()["channels"] if c["id"] == "telegram")


def until(done, seconds=15.0):
    limit = time.monotonic() + seconds
    while not (value := done()):
        assert time.monotonic() < limit, "it did not happen in time"
        time.sleep(0.02)
    return value


def test_the_guided_setup_takes_a_token_to_a_bot_that_answers_without_a_restart(hub):
    mine, other = hub.api.chat(OWNER), hub.api.chat(STRANGER)
    assert bot(hub) is None

    code, out, err = nerva(hub.client, "channels", "setup", "telegram", hidden=[GOOD, ""], typed=[str(OWNER)])

    assert code == 0, err
    assert "@BotFather" in out and "@rehearsal_bot" in out and "No restart is needed" in out
    # A bot cannot write to someone who has not written to it.
    assert out.index("Now write to @rehearsal_bot") < out.index("only after that try: nerva send")
    methods = [name for name, _ in hub.api.calls]
    assert methods[0] == "getMe" and "getUpdates" in methods, methods
    shown = row(hub)
    assert shown["running"] is True and shown["health"]["state"] == "healthy" and shown["restart_required"] is False
    assert bot(hub).allowed_users == [OWNER]
    status = hub.client.get("/status", headers={"X-Admin-Token": "adm-setup"}).json()
    assert next(c for c in status["channels"] if c.get("id") == "telegram")["health"]["state"] == "healthy"

    hub.api.say(STRANGER, "/whoami")
    hub.api.say(OWNER, "/whoami")
    assert mine.wait(20) and not other.lines()
    # The decision inbox's buttons work on a bot that was not there when the hub started.
    assert bot(hub).on_callback is not None and bot(hub).command_menu is not None and bot(hub).media_kernel is not None
    # So does a file that needs an approval: it can be asked for, and sent to the owner's chat alone (H107).
    assert callable(bot(hub).media_request)
    assert bot(hub).is_owner_chat(OWNER) is True and bot(hub).is_owner_chat(STRANGER) is False

    audit = json.dumps(hub.client.get("/api/admin/audit?limit=200", headers={"X-Admin-Token": "adm-setup"}).json())
    for place in (out, err, audit, "\n".join(hub.logs.lines), hub.store.read_text(encoding="utf-8", errors="replace")):
        assert GOOD not in place and GOOD.split(":")[1] not in place
    # The next start of the hub finds the same bot.
    from agents.core import integration_keys

    assert integration_keys.stored_copy("TELEGRAM_BOT_TOKEN")


@pytest.mark.parametrize("token,said", [(BAD, "refused the token"), ("not a token", "That is not a bot token"),
                                        ("../../x", "That is not a bot token")])
def test_a_token_telegram_refuses_is_not_stored_and_starts_nothing(hub, token, said):
    code, out, err = nerva(hub.client, "channels", "setup", "telegram", hidden=[token, ""], typed=[str(OWNER)])
    assert code == 1 and said in err and "Nothing was stored" in err
    assert token not in out + err + "\n".join(hub.logs.lines)
    assert bot(hub) is None and not row(hub)["fields"][0]["set"] and "TELEGRAM_BOT_TOKEN" not in os.environ
    assert not row(hub)["fields"][1]["set"]
    assert [token for name, token in hub.api.calls] == ([BAD] if token == BAD else [])


def test_a_script_pipes_the_token_and_gets_json(hub):
    code, out, err = nerva(hub.client, "channels", "setup", "telegram", "--token-stdin", "--owner-id", str(OWNER), "--json",
                           typed=[GOOD])
    assert code == 0, err
    reply = json.loads(out)
    assert reply["ok"] and reply["test"]["bot"]["username"] == "rehearsal_bot" and GOOD not in out
    assert nerva(hub.client, "channels", "test", "telegram")[0] == 0
    code, out, _err = nerva(hub.client, "channels", "status")
    assert code == 0 and "Telegram: healthy" in out and GOOD not in out and str(OWNER) in out


def test_without_a_terminal_and_without_a_pipe_option_setup_asks_nothing_and_changes_nothing(hub):
    code, _out, err = nerva(hub.client, "channels", "setup", "telegram", typed=[GOOD])
    assert code == 2 and "--token-stdin" in err and not hub.api.calls and bot(hub) is None
    assert nerva(hub.client, "channels", "setup", "telegram", "--token-stdin", "--owner-id", "me", typed=[GOOD])[0] == 2
    code, _out, err = nerva(hub.client, "channels", "setup", "telegram", "--token-stdin", typed=[GOOD],
                            environ={"NERVA_HUB_URL": "http://hub.example:8080"})
    assert code != 0 and "over https" in err and not hub.api.calls


def test_with_no_owner_id_the_setup_ends_with_a_link_that_pairs_the_phone(hub):
    mine = hub.api.chat(STRANGER)
    code, out, err = nerva(hub.client, "channels", "setup", "telegram", hidden=[GOOD, ""], typed=[""])
    assert code == 0, err
    link = next(line.strip() for line in out.splitlines() if "t.me/" in line)
    assert link.startswith("https://t.me/rehearsal_bot?start=")
    hub.api.say(STRANGER, "/start " + link.partition("=")[2])
    assert mine.wait(20)
    assert hub.web.orch.sender_pairing.is_allowed("telegram", str(STRANGER)) is True
    hub.web.orch.sender_pairing.decide("telegram", str(STRANGER), "unpair")


def test_a_new_token_reopens_the_same_bot_and_a_bad_one_leaves_it_running(hub):
    assert nerva(hub.client, "channels", "setup", "telegram", hidden=[GOOD, ""], typed=[str(OWNER)])[0] == 0
    first = bot(hub)
    code, _out, err = nerva(hub.client, "channels", "setup", "telegram", hidden=[BAD, ""])
    assert code == 1 and "Nothing was stored" in err
    assert bot(hub) is first and first._running and first.token == GOOD and first.health.state == "healthy"

    hub.api.good = {GOOD, OTHER}
    hub.api.calls.clear()
    code, _out, err = nerva(hub.client, "channels", "setup", "telegram", hidden=[OTHER, ""])
    assert code == 0, err
    # The hooks others put on the adapter are still there: it is the same object, reopened.
    assert bot(hub) is first and first.token == OTHER and first.on_callback is not None
    until(lambda: OTHER in hub.api.asked("getUpdates"))
    assert hub.web.orch.plugins["telegram"].token == OTHER


def test_an_owner_list_changed_in_the_panel_is_in_force_after_activate(hub):
    assert nerva(hub.client, "channels", "setup", "telegram", hidden=[GOOD, ""], typed=[str(OWNER)])[0] == 0
    headers = {"X-Admin-Token": "adm-setup"}
    saved = hub.client.put("/api/admin/channels/telegram/config", headers=headers,
                           json={"values": {"TELEGRAM_ALLOWED_USER_IDS": str(STRANGER)}})
    assert saved.status_code == 200 and row(hub)["restart_required"] is True and bot(hub).allowed_users == [OWNER]
    code, _out, err = nerva(hub.client, "channels", "activate", "telegram")
    assert code == 0, err
    assert bot(hub).allowed_users == [STRANGER] and row(hub)["restart_required"] is False


def test_the_token_of_env_is_used_and_never_written_over(hub, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", GOOD)
    code, out, err = nerva(hub.client, "channels", "setup", "telegram", hidden=[""], typed=[str(OWNER)])
    assert code == 0, err
    assert "set in .env" in out and bot(hub).token == GOOD
    code, _out, err = nerva(hub.client, "channels", "setup", "telegram", "--token-stdin", typed=[OTHER])
    assert code == 2 and "set in .env" in err and bot(hub).token == GOOD


def test_what_the_terminal_stored_by_itself_is_what_activate_starts(hub):
    from agents.core import channel_config, integration_keys, settings_db

    assert nerva(hub.client, "channels", "setup", "telegram", hidden=[GOOD, ""], typed=[str(OWNER)])[0] == 0
    # `nerva config set` writes the stores from a process of its own: this one's environment stays as it was.
    hub.api.good = {GOOD, OTHER}
    integration_keys._store().set(integration_keys.KEY_PREFIX + "TELEGRAM_BOT_TOKEN", OTHER)
    settings_db.put_category("channels", {"config": {"TELEGRAM_ALLOWED_USER_IDS": str(STRANGER)}})
    assert bot(hub).token == GOOD and os.environ["TELEGRAM_BOT_TOKEN"] == GOOD
    code, _out, err = nerva(hub.client, "channels", "activate", "telegram")
    assert code == 0, err
    assert bot(hub).token == OTHER and bot(hub).allowed_users == [STRANGER]
    assert channel_config.channel("telegram") and row(hub)["restart_required"] is False


def test_a_removed_token_disconnects_the_bot_and_no_token_starts_none(hub):
    code, _out, err = nerva(hub.client, "channels", "activate", "telegram")
    assert code == 1 and "No bot token is set" in err and bot(hub) is None
    assert nerva(hub.client, "channels", "setup", "telegram", hidden=[GOOD, ""], typed=[str(OWNER)])[0] == 0
    gone = hub.client.delete("/api/admin/channels/telegram/secret/TELEGRAM_BOT_TOKEN", headers={"X-Admin-Token": "adm-setup"})
    assert gone.status_code == 200 and bot(hub)._running
    code, out, _err = nerva(hub.client, "channels", "activate", "telegram")
    assert code == 0 and "disconnected" in out and not bot(hub)._running


def test_a_bot_another_program_reads_is_reported_not_called_connected(hub):
    hub.api.conflict = True
    code, out, err = nerva(hub.client, "channels", "setup", "telegram", hidden=[GOOD, ""], typed=[str(OWNER)])
    assert code == 1 and "another program reads this bot" in err and "No restart is needed" not in out
    # The owner paused it, stopped the other program, and starts it: the pause does not hold it back.
    manager = hub.web.orch.channel_manager
    assert hub.client.portal.call(manager.pause_failed, "telegram")["status"] == "paused"
    hub.api.conflict = False
    code, _out, err = nerva(hub.client, "channels", "activate", "telegram")
    assert code == 0, err
    assert "telegram" not in manager._platform_paused and bot(hub).health.state == "healthy"


def test_safe_mode_starts_no_bot(hub, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", GOOD)
    monkeypatch.setattr("agents.core.safe_mode.enabled", lambda *a, **k: True)
    code, _out, err = nerva(hub.client, "channels", "activate", "telegram")
    assert code == 1 and "safe mode" in err and bot(hub) is None


def test_two_activations_at_once_leave_one_bot(hub, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", GOOD)
    with ThreadPoolExecutor(3) as pool:
        codes = [run[0] for run in pool.map(lambda _n: nerva(hub.client, "channels", "activate", "telegram"), range(3))]
    assert codes == [0, 0, 0]
    assert bot(hub)._running and not hub.web.orch.channel_manager._platform_retired.get("telegram")
    assert bot(hub).health.state == "healthy"


def test_only_the_admin_tests_or_starts_a_bot_and_only_from_this_origin(hub, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", GOOD)
    for path in ("/api/admin/channels/telegram/test", "/api/admin/channels/telegram/activate"):
        assert hub.client.post(path, json={}).status_code in (401, 403)
        cross = {"X-Admin-Token": "adm-setup", "Sec-Fetch-Site": "cross-site"}
        assert hub.client.post(path, json={}, headers=cross).status_code == 403
    headers = {"X-Admin-Token": "adm-setup"}
    assert hub.client.post("/api/admin/channels/discord/test", json={}, headers=headers).status_code == 404
    wrong = hub.client.post("/api/admin/channels/telegram/test", json={"token": 5, "x": OTHER}, headers=headers)
    assert wrong.status_code == 422 and OTHER not in wrong.text
    assert not hub.api.calls and bot(hub) is None
