"""H253 — rotate a provider key, the Telegram bot token and a credential setting through
the controls the owner uses for them, then read every export and view back.

Each credential is set twice, an old value and then a new one, through its supported
control:

* a model provider key (OpenRouter) — the HUD Integrations panel,
  ``PUT /api/admin/integrations/model.openrouter/key``;
* the Telegram bot token — the HUD Channels panel, ``PUT /api/admin/channels/telegram/secret``;
* a credential setting kept in the settings database (``plugins.twilio_auth_token``) — the
  HUD Settings panel, ``PUT /api/admin/settings/plugins``.

After the rotation the new value is in effect, now and after a restart, the old one is
gone from its store, and neither is on disk in plain text. Then these exports and views are
read back: the settings export, the support bundle with its log tail, the data export, the
downloaded backup archive, the two settings views behind the HUD Settings panel, the
environment view and its sources, the Integrations and Channels listings, ``nerva config
list``, the audit rows the writes left and the hub log. No full value may be readable in any
of them. One shows a fragment, and the test pins it exactly, so a wider one fails: the
Integrations listing's hint (the last four characters of a long key).

The backup archive does hold the credentials, so a restore can bring them back. It is
encrypted, on a box where nobody set a key too, and it does not carry its own key
(``tests/test_h253_backup_exports.py`` has the rest of that contract).

The values are opaque on purpose (no vendor format), so a shape-based scanner could not
have masked them: each check proves the full value never reached that output. Nor does the
data export hold the encrypted setting: it leaves the settings store out entirely.

The settings views show a set credential setting as the mask, so a save that sends the mask
back, through ``PUT /api/admin/settings/{category}`` or ``POST /api/admin/settings/import``,
leaves the stored credential as it is. So does ``nerva config set`` given the mask.

Not walked here: the credentials inside a JSON setting (``mcp.servers`` headers
and env), nor the signed provider-package, custom-endpoint, Nous and external-source
credentials, or a running Telegram channel, which keeps the old token until a restart.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import sys
import tarfile
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import settings_db  # noqa: E402

ADMIN = {"X-Admin-Token": "h253-admin"}
# A raw 32-byte urlsafe-base64 key: both the integration store and the settings cipher use
# it directly, so the test needs no key file.
_KEY = base64.urlsafe_b64encode(b"h253-rotation-key-32-bytes-pad!!").decode()

# Synthetic and assembled at run time: no provider or bot ever issued them. Long enough
# for the Integrations hint (20 characters or more), and of no vendor format.
PROVIDER_OLD = "h253-router-old-" + "Kq4Zt" * 6
PROVIDER_NEW = "h253-router-new-" + "Pw8Lm" * 6
TELEGRAM_OLD = "7000253001:" + "h253-bot-old-" + "Rv5Jn" * 5
TELEGRAM_NEW = "7000253001:" + "h253-bot-new-" + "Xc2Hb" * 5
TWILIO_OLD = "h253-twilio-old-" + "Gd6Sy" * 5
TWILIO_NEW = "h253-twilio-new-" + "Bn9Fe" * 5
VALUES = (PROVIDER_OLD, PROVIDER_NEW, TELEGRAM_OLD, TELEGRAM_NEW, TWILIO_OLD, TWILIO_NEW)

PROVIDER_ENV = "OPENROUTER_API_KEY"
TELEGRAM_ENV = "TELEGRAM_BOT_TOKEN"
NAMES = (PROVIDER_ENV, TELEGRAM_ENV, "TELEGRAM_ALLOWED_USER_IDS")


class FakeAudit:
    def __init__(self):
        self.rows: list[tuple[str, str]] = []

    def log(self, event):
        self.rows.append((str(event.action_taken), str(event.content_preview)))


class FakeRouter:
    def __init__(self):
        self.gemini_api_key = ""
        self.anthropic_api_key = ""

    async def detect(self):
        return None


@pytest.fixture
def hub(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import channel_config, integration_keys, integrations_catalog, managed_scope
    from agents.core.routers import admin, integrations_setup, support
    from agents.core.routers import channel_config as channel_router

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_SECRET_KEY", _KEY)
    for name in (*NAMES, "JARVIS_MANAGED_DIR", "NERVA_MANAGED_DIR"):
        monkeypatch.delenv(name, raising=False)
    managed_scope.invalidate()
    integration_keys._PLACED.clear()
    integrations_catalog.LAST_TEST.clear()
    channel_config.reset_for_tests()
    store = tmp_path / "security" / "secrets.enc"
    monkeypatch.setattr(integration_keys, "_store_path", lambda: store)
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(settings_db, "_field_cipher", None)
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    orch = SimpleNamespace(audit=FakeAudit(), llm_router=FakeRouter(), plugins={},
                           channels={"web": object(), "telegram": object()})
    for module in (admin, integrations_setup, channel_router, support):
        monkeypatch.setattr(module, "get_orch", lambda: orch)
    yield SimpleNamespace(client=TestClient(web.app), orch=orch, store=store, root=tmp_path)
    integration_keys.reset_for_tests()
    channel_config.reset_for_tests()
    managed_scope.invalidate()
    for name in NAMES:
        os.environ.pop(name, None)


def _rotate(hub) -> None:
    """Each credential set twice through its own control: the old value, then the new."""
    for value in (PROVIDER_OLD, PROVIDER_NEW):
        got = hub.client.put("/api/admin/integrations/model.openrouter/key", headers=ADMIN, json={"value": value})
        assert got.status_code == 200, got.text
        assert value not in got.text
    for value in (TELEGRAM_OLD, TELEGRAM_NEW):
        got = hub.client.put("/api/admin/channels/telegram/secret", headers=ADMIN,
                             json={"name": TELEGRAM_ENV, "value": value})
        assert got.status_code == 200, got.text
        assert value not in got.text
    for value in (TWILIO_OLD, TWILIO_NEW):
        got = hub.client.put("/api/admin/settings/plugins", headers=ADMIN,
                             json={"values": {"twilio_auth_token": value}})
        assert got.status_code == 200, got.text
        assert value not in got.text


def _files(root: Path, *names: str) -> bytes:
    """Every byte of the named files and their SQLite sidecars."""
    out = b""
    for name in names:
        for path in sorted(root.glob(name + "*")):
            if path.is_file():
                out += path.read_bytes()
    return out


def _assert_unreadable(where: str, text: str) -> None:
    for value in VALUES:
        assert value not in text, f"{where} carries a rotated credential"


# ── the rotation itself ──────────────────────────────────────────────────────────

def test_the_new_values_are_in_effect_and_the_old_ones_are_gone(hub):
    from agents.core import integration_keys
    from agents.core.secrets import SecretStore

    _rotate(hub)
    assert os.environ[PROVIDER_ENV] == PROVIDER_NEW
    assert os.environ[TELEGRAM_ENV] == TELEGRAM_NEW
    assert settings_db.get_value("plugins", "twilio_auth_token") == TWILIO_NEW
    stored = SecretStore(path=hub.store)
    assert stored.get(integration_keys.KEY_PREFIX + PROVIDER_ENV) == PROVIDER_NEW
    assert stored.get(integration_keys.KEY_PREFIX + TELEGRAM_ENV) == TELEGRAM_NEW
    # a restart: a fresh process environment takes the stored values, the new ones only
    integration_keys._PLACED.clear()
    os.environ.pop(PROVIDER_ENV)
    os.environ.pop(TELEGRAM_ENV)
    assert {PROVIDER_ENV, TELEGRAM_ENV} <= set(integration_keys.apply_stored())
    assert os.environ[PROVIDER_ENV] == PROVIDER_NEW and os.environ[TELEGRAM_ENV] == TELEGRAM_NEW


def test_no_rotated_value_sits_on_disk_in_plain_text(hub):
    _rotate(hub)
    at_rest = _files(hub.root, "settings.db") + _files(hub.store.parent, "secrets.enc")
    assert at_rest, "nothing was written, so nothing was checked"
    for value in VALUES:
        assert value.encode() not in at_rest
    assert b"enc::v1::" in _files(hub.root, "settings.db")       # the setting is stored encrypted


# ── every export and view ────────────────────────────────────────────────────────

def _settings_export(hub) -> str:
    got = hub.client.get("/api/admin/settings/export", headers=ADMIN)
    assert got.status_code == 200
    assert {"setting": "plugins.twilio_auth_token", "reason": "a secret"} in got.json()["excluded"]
    return got.text


def _support_bundle(hub) -> str:
    from agents.core import support_bundle

    got = hub.client.get("/api/support/bundle", headers=ADMIN, params={"log_lines": 500})
    assert got.status_code == 200
    assert {PROVIDER_ENV, TELEGRAM_ENV} <= set(got.json()["credentials"]["set"])
    return got.text + support_bundle.render_text(got.json())


def _data_export(hub) -> str:
    got = hub.client.post("/api/admin/export", headers=ADMIN)
    assert got.status_code == 200, got.text
    written = _files(hub.root / "exports", "")
    assert written, "the export wrote nothing"
    # The settings store is left out whole: not even the encrypted setting is in the export.
    assert b"enc::v1::" not in written
    return got.text + written.decode("utf-8", "replace")


def _settings_views(hub) -> str:
    every = hub.client.get("/api/admin/settings", headers=ADMIN)
    one = hub.client.get("/api/admin/settings/plugins", headers=ADMIN)
    assert every.status_code == 200 and one.status_code == 200
    row = next(r for r in one.json()["plugins"] if r["key"] == "twilio_auth_token")
    assert row["source"] == "set"                    # the view still says the credential is set
    return every.text + one.text


def _environment_views(hub) -> str:
    env = hub.client.get("/api/admin/env", headers=ADMIN)
    sources = hub.client.get("/api/admin/env/sources", headers=ADMIN)
    assert env.status_code == 200 and sources.status_code == 200
    assert PROVIDER_ENV in env.json() and TELEGRAM_ENV in env.json()
    # that it is set, and nothing of the value: not its ends, not its length
    assert env.json()[PROVIDER_ENV] == env.json()[TELEGRAM_ENV] == settings_db.MASK
    return env.text + sources.text


def _integrations_listing(hub) -> str:
    got = hub.client.get("/api/admin/integrations", headers=ADMIN)
    assert got.status_code == 200
    row = next(r for r in got.json()["integrations"] if r["id"] == "model.openrouter")
    assert row["key"]["set"] is True and row["key"]["source"] == "hub"
    assert row["key"]["hint"] == "…" + PROVIDER_NEW[-4:]          # the documented hint, nothing more
    return got.text


def _channels_listing(hub) -> str:
    got = hub.client.get("/api/admin/channels/config", headers=ADMIN)
    assert got.status_code == 200
    telegram = next(c for c in got.json()["channels"] if c["id"] == "telegram")
    token = next(f for f in telegram["fields"] if f["name"] == TELEGRAM_ENV)
    assert token["set"] is True and "value" not in token
    assert TELEGRAM_NEW[-4:] not in got.text                     # not even the last characters
    return got.text


def _config_list(hub) -> str:
    from agents.cli.nerva import Context, main

    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ=dict(os.environ), out=out, err=err, inp=io.StringIO(""),
                  client_factory=lambda env: None)
    assert main(["config", "list", "plugins"], context=ctx) == 0, err.getvalue()
    assert "twilio_auth_token" in out.getvalue()
    return out.getvalue() + err.getvalue()


def _backup_download(hub) -> str:
    made = hub.client.post("/api/admin/backup", headers=ADMIN, json={"label": "h253"})
    assert made.status_code == 200, made.text
    listing = hub.client.get("/api/admin/backup", headers=ADMIN)
    got = hub.client.get("/api/admin/backup/download", headers=ADMIN,
                         params={"name": Path(made.json()["archive"]).name})
    assert got.status_code == 200, got.text
    return made.text + listing.text + _all_text_in(got.content)


def _all_text_in(archive: bytes) -> str:
    """Everything whoever holds the archive can read: its bytes and, when it opens as a tar,
    its files and what the secret store among them gives up with the key beside it."""
    from agents.core.secrets import SecretStore

    text = archive.decode("latin-1")
    with tempfile.TemporaryDirectory() as tmp:
        try:
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
                tar.extractall(tmp, filter="data")
        except tarfile.TarError:
            return text
        for path in Path(tmp).rglob("*"):
            if path.is_file():
                text += path.read_bytes().decode("latin-1")
        store = SecretStore(path=Path(tmp) / "security" / "secrets.enc")
        return text + "".join(str(store.get(name)) for name in store.names())


def _audit_rows(hub) -> str:
    assert hub.orch.audit.rows, "no write was audited, so no row was checked"
    return json.dumps(hub.orch.audit.rows)


EXPORTS = {
    "settings export": _settings_export,
    "support bundle": _support_bundle,
    "data export": _data_export,
    "backup download": _backup_download,
    "settings views": _settings_views,
    "environment views": _environment_views,
    "integrations listing": _integrations_listing,
    "channels listing": _channels_listing,
    "nerva config list": _config_list,
    "audit rows": _audit_rows,
}


@pytest.mark.parametrize("where", sorted(EXPORTS))
def test_no_export_or_view_carries_a_rotated_credential(hub, where):
    _rotate(hub)
    _assert_unreadable(where, EXPORTS[where](hub))


def test_a_default_backup_does_not_give_up_a_rotated_credential(hub, tmp_path, monkeypatch):
    """The box as installed: nobody set JARVIS_SECRET_KEY or JARVIS_BACKUP_KEY, so the key of
    the secret store is a file beside it, inside the data root the archive holds."""
    from agents.core import integration_keys
    from agents.core.backup import restore_backup
    from agents.core.secrets import SecretStore

    monkeypatch.setenv("JARVIS_SECRET_KEY", "")
    monkeypatch.setenv("JARVIS_BACKUP_KEY", "")
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path.parent / f"{tmp_path.name}-keys"))
    monkeypatch.setattr(settings_db, "_field_cipher", None)
    _rotate(hub)
    assert hub.store.with_name("secrets.enc.key").is_file()
    _assert_unreadable("the downloaded backup", _backup_download(hub))
    # with its key, which stayed on this box, it still brings the new credentials back
    name = hub.client.get("/api/admin/backup", headers=ADMIN).json()["backups"][0]["name"]
    restored = tmp_path.parent / f"{tmp_path.name}-restored"
    assert restore_backup(str(hub.root / "backups" / name), str(restored))["ok"]
    store = SecretStore(path=restored / "security" / "secrets.enc")
    assert store.get(integration_keys.KEY_PREFIX + PROVIDER_ENV) == PROVIDER_NEW
    assert store.get(integration_keys.KEY_PREFIX + TELEGRAM_ENV) == TELEGRAM_NEW


def test_the_hub_log_never_carries_a_rotated_credential(hub, caplog):
    caplog.set_level(logging.DEBUG)
    _rotate(hub)
    for read in EXPORTS.values():
        read(hub)
    assert caplog.records, "nothing was logged, so nothing was checked"
    _assert_unreadable("the hub log", caplog.text)


# ── the settings views mask a credential and a save keeps it ─────────────────────

def test_the_settings_views_mask_a_set_credential_and_leave_an_unset_one_empty(hub):
    hub.client.put("/api/admin/settings/plugins", headers=ADMIN, json={"values": {"twilio_auth_token": TWILIO_NEW}})
    for path in ("/api/admin/settings", "/api/admin/settings/plugins"):
        rows = {r["key"]: r for r in hub.client.get(path, headers=ADMIN).json()["plugins"]}
        assert rows["twilio_auth_token"]["value"] == settings_db.MASK
        assert rows["tuya_secret"]["value"] == ""                    # unset reads as unset
        assert rows["telegram"]["value"] is True                     # a plain setting reads as stored
    # the readers the plugins use still get the credential itself
    assert settings_db.get_value("plugins", "twilio_auth_token") == TWILIO_NEW
    assert {r["key"]: r for r in settings_db.get_all()["plugins"]}["twilio_auth_token"]["value"] == TWILIO_NEW


def test_the_mask_sent_back_by_a_save_keeps_the_stored_credential(hub):
    hub.client.put("/api/admin/settings/plugins", headers=ADMIN, json={"values": {"twilio_auth_token": TWILIO_NEW}})
    shown = hub.client.get("/api/admin/settings/plugins", headers=ADMIN).json()["plugins"]
    values = {r["key"]: r["value"] for r in shown if r["key"] in ("twilio_auth_token", "twilio_account_sid")}
    values["twilio_account_sid"] = "AC-h253-account"
    saved = hub.client.put("/api/admin/settings/plugins", headers=ADMIN, json={"values": values})
    assert saved.status_code == 200, saved.text
    assert saved.json()["unchanged"] == ["twilio_auth_token"] and saved.json()["updated"] == 1
    assert settings_db.get_value("plugins", "twilio_auth_token") == TWILIO_NEW
    assert settings_db.get_value("plugins", "twilio_account_sid") == "AC-h253-account"
    assert all(settings_db.MASK not in preview for _action, preview in hub.orch.audit.rows)
    # a new value is still a rotation, and clearing it still clears it
    hub.client.put("/api/admin/settings/plugins", headers=ADMIN, json={"values": {"twilio_auth_token": TWILIO_OLD}})
    assert settings_db.get_value("plugins", "twilio_auth_token") == TWILIO_OLD
    hub.client.put("/api/admin/settings/plugins", headers=ADMIN, json={"values": {"twilio_auth_token": ""}})
    assert settings_db.get_value("plugins", "twilio_auth_token") == ""


def test_a_save_of_only_the_mask_writes_nothing(hub):
    hub.client.put("/api/admin/settings/plugins", headers=ADMIN, json={"values": {"twilio_auth_token": TWILIO_NEW}})
    before = len(hub.orch.audit.rows)
    saved = hub.client.put("/api/admin/settings/plugins", headers=ADMIN,
                           json={"values": {"twilio_auth_token": settings_db.MASK}})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"updated": 0, "category": "plugins", "unchanged": ["twilio_auth_token"]}
    assert settings_db.get_value("plugins", "twilio_auth_token") == TWILIO_NEW
    assert len(hub.orch.audit.rows) == before                        # nothing changed, nothing audited


def _config_set(name: str, value: str) -> tuple[int, str]:
    from agents.cli.nerva import Context, main

    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ=dict(os.environ), out=out, err=err, inp=io.StringIO(""),
                  client_factory=lambda env: None)
    return main(["config", "set", name, value], context=ctx), out.getvalue() + err.getvalue()


def test_the_command_line_given_the_mask_keeps_the_stored_credential(hub):
    """``nerva config set NAME "••••••"``: what ``config get`` shows, sent back."""
    assert _config_set("plugins.twilio_auth_token", TWILIO_NEW)[0] == 0
    code, said = _config_set("plugins.twilio_auth_token", settings_db.MASK)
    assert code == 0 and "unchanged" in said
    assert settings_db.get_value("plugins", "twilio_auth_token") == TWILIO_NEW
    # and for a credential inside a JSON setting, which a view masks leaf by leaf
    servers = {"docs": {"url": "https://mcp.example/x", "headers": {"Authorization": "Bearer h253"}}}
    before = settings_db.get_value("mcp", "servers")
    settings_db.put_category("mcp", {"servers": servers})
    leaf = "mcp.servers.docs.headers.Authorization"
    code, said = _config_set(leaf, settings_db.MASK)
    assert code == 0 and "unchanged" in said, said
    assert settings_db.get_value("mcp", "servers") == servers
    settings_db.put_category("mcp", {"servers": before})
    # a new value is still a rotation, and the mask is an ordinary text elsewhere
    assert _config_set("plugins.twilio_auth_token", TWILIO_OLD)[0] == 0
    assert settings_db.get_value("plugins", "twilio_auth_token") == TWILIO_OLD
    assert "unchanged" not in _config_set("plugins.twilio_account_sid", settings_db.MASK)[1]


def _import(hub, settings: dict, **flags):
    return hub.client.post("/api/admin/settings/import", headers=ADMIN, json={"settings": settings, **flags})


def test_an_import_that_sends_the_mask_back_keeps_the_stored_credential(hub):
    """The import route takes a document built from what the views show, so the mask it
    carries for a set credential leaves the credential as stored, as a save does."""
    hub.client.put("/api/admin/settings/plugins", headers=ADMIN, json={"values": {"twilio_auth_token": TWILIO_NEW}})
    echoed = {"plugins": {"twilio_auth_token": settings_db.MASK, "twilio_account_sid": "AC-h253-import"}}
    preview = _import(hub, echoed, dry_run=True)
    assert preview.status_code == 200, preview.text
    assert preview.json()["unchanged"] == ["plugins.twilio_auth_token"]
    assert [c["setting"] for c in preview.json()["changes"]] == ["plugins.twilio_account_sid"]
    assert preview.json()["count"] == 1
    before = len(hub.orch.audit.rows)
    applied = _import(hub, echoed)
    assert applied.status_code == 200, applied.text
    assert applied.json()["updated"] == 1 and applied.json()["unchanged"] == ["plugins.twilio_auth_token"]
    assert settings_db.get_value("plugins", "twilio_auth_token") == TWILIO_NEW
    assert settings_db.get_value("plugins", "twilio_account_sid") == "AC-h253-import"
    assert len(hub.orch.audit.rows) == before + 1
    assert "twilio_auth_token" not in hub.orch.audit.rows[-1][0]          # only what was written is named
    # an import of a new value is still a rotation
    rotated = _import(hub, {"plugins": {"twilio_auth_token": TWILIO_OLD}})
    assert rotated.status_code == 200 and rotated.json()["updated"] == 1 and "unchanged" not in rotated.json()
    assert settings_db.get_value("plugins", "twilio_auth_token") == TWILIO_OLD


def test_an_import_of_only_the_mask_writes_nothing(hub):
    hub.client.put("/api/admin/settings/plugins", headers=ADMIN, json={"values": {"twilio_auth_token": TWILIO_NEW}})
    before = len(hub.orch.audit.rows)
    applied = _import(hub, {"plugins": {"twilio_auth_token": settings_db.MASK}})
    assert applied.status_code == 200, applied.text
    assert applied.json()["updated"] == 0 and applied.json()["changes"] == []
    assert applied.json()["unchanged"] == ["plugins.twilio_auth_token"]
    assert settings_db.get_value("plugins", "twilio_auth_token") == TWILIO_NEW
    assert len(hub.orch.audit.rows) == before                        # nothing changed, nothing audited
    # the plan itself leaves it out, whoever asks for one
    assert settings_db.plan_import({"settings": {"plugins": {"twilio_auth_token": settings_db.MASK}}}) == ({}, [])
    assert settings_db.import_masked_echo({"settings": {"plugins": {"twilio_auth_token": settings_db.MASK,
                                                                    "twilio_account_sid": settings_db.MASK}}}) == [
        "plugins.twilio_auth_token"]
