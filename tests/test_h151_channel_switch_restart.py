"""H151: a channel that was turned off on its card is still off when the hub starts again."""
from __future__ import annotations

from tests.support.telegram_setup import GOOD, BotApi


def test_the_next_start_leaves_out_what_the_owner_turned_off_and_the_card_turns_it_on(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import channel_config, integration_keys, settings_db

    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USER_IDS", "HTTPS_PROXY", "SSL_CERT_FILE"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr(integration_keys, "_store_path", lambda: tmp_path / "security" / "secrets.enc")
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "adm-setup")
    channel_config.reset_for_tests()
    integration_keys.reset_for_tests()
    admin = {"X-Admin-Token": "adm-setup"}
    try:
        channel_config.set_secret("telegram", "TELEGRAM_BOT_TOKEN", GOOD)
        for channel in ("telegram", "web", "voice"):
            channel_config.set_switch(channel, False)
        with BotApi(tmp_path) as api:
            monkeypatch.setenv("HTTPS_PROXY", api.proxy)
            monkeypatch.setenv("SSL_CERT_FILE", api.certificate)
            with TestClient(web.app) as client:
                rows = client.get("/api/admin/channels/config", headers=admin).json()["channels"]
                assert [(row["enabled"], row["running"]) for row in rows] == [(False, False)] * 3
                assert api.calls == [] and web.orch.plugins["telegram"].token == ""
                for channel in ("telegram", "web", "voice"):
                    reply = client.post(f"/api/admin/channels/{channel}/activate", headers=admin, json={}).json()
                    assert reply["ok"] and reply["channel"]["enabled"] and reply["channel"]["running"], reply
                assert api.asked("getUpdates")
    finally:
        channel_config.reset_for_tests()
        integration_keys.reset_for_tests()
