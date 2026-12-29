"""H207 — a setting found on the page and changed is the only thing a save writes.

The page's half (search, the edit, what is sent and what is named afterwards) is in
``frontend/src/test/settings-tools.test.tsx``; here the same request goes through the real
route to the real store, and every other stored setting is compared byte for byte.
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

import agents.web as web
from agents.core import settings_db
from agents.core.routers import admin

OWNER = {"X-Admin-Token": "test-admin-secret"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER["X-Admin-Token"])
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    settings_db.init_db(force=True)
    return TestClient(web.app)


def _stored():
    with sqlite3.connect(settings_db.DB_PATH) as db:
        db.row_factory = sqlite3.Row
        return {(row["category"], row["key"]): tuple(row) for row in db.execute("SELECT * FROM settings")}


def _value(client, name):
    category, key = name.split(".")
    rows = client.get("/api/admin/settings", headers=OWNER).json()[category]
    return next(row["value"] for row in rows if row["key"] == key)


def test_a_save_of_one_field_writes_that_field_and_no_other(client, monkeypatch):
    audited = []

    async def note(category, keys, values):
        audited.append((category, sorted(keys)))

    monkeypatch.setattr(admin, "_audit_settings_change", note)
    assert _value(client, "system.log_to_file") is False
    before = _stored()
    answer = client.put("/api/admin/settings/system", json={"values": {"log_to_file": True}}, headers=OWNER)
    assert answer.status_code == 200 and answer.json()["updated"] == 1
    after = _stored()
    assert after.keys() == before.keys()
    assert [name for name in after if after[name] != before[name]] == [("system", "log_to_file")]
    assert _value(client, "system.log_to_file") is True
    assert audited == [("system", ["log_to_file"])], "the audit names it, and nothing else"


def test_a_refused_field_leaves_every_stored_setting_as_it_was(client):
    before = _stored()
    answer = client.put("/api/admin/settings/system", json={"values": {"log_to_file": "perhaps"}}, headers=OWNER)
    assert answer.status_code == 422 and _stored() == before
