"""Persisted, profile-local choices for strict-local auxiliary tasks."""

import sqlite3

import pytest

from agents.core import settings_db
from agents.core.llm.auxiliary_text import (
    AuxiliaryConfigError,
    auxiliary_choices,
    resolve_auxiliary_model,
)
from agents.core.llm.model_config import DEFAULT_LOCAL_MODEL


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(settings_db, "_LAST_VALID_PIN", {})      # the last valid pin outlives a test
    settings_db.init_db(force=True)
    return settings_db


@pytest.mark.parametrize("value", [None, [], {"unknown": "local"},
                                   {"review": 7}, {"review": ""},
                                   {"review": " bad "}, {"review": "bad\nmodel"},
                                   {"review": "x" * 257}])
def test_invalid_saved_choices_are_refused(store, value):
    assert store.validate_category("llm", {"auxiliary_models": value})


@pytest.mark.parametrize("value", ["null", "[]", "0", '{"review": "bad\\nmodel"}'])
def test_malformed_persisted_value_fails_closed(store, value):
    with sqlite3.connect(store.DB_PATH) as conn:
        conn.execute("UPDATE settings SET value=? WHERE category='llm' AND key='auxiliary_models'", (value,))
    with pytest.raises(AuxiliaryConfigError, match="invalid auxiliary model settings"):
        resolve_auxiliary_model("review", "active", env={})


def test_saved_choice_is_used_and_remaining_tasks_keep_prior_fallbacks(store):
    store.put_category("llm", {"auxiliary_models": {"review": "small-local"}})
    rows = {row["task"]: row for row in auxiliary_choices(lookup=lambda _: "")}
    assert rows["review"] == {
        "task": "review", "provider": None, "model": "small-local", "source": "profile",
        "fallback": "google/gemma-4-31b-a4b", "env_name": "JARVIS_AUX_REVIEW_MODEL",
    }
    assert rows["session_title"]["model"] == DEFAULT_LOCAL_MODEL
    assert rows["session_title"]["source"] == "default"
    assert rows["query_rewrite"]["model"] is None
    assert rows["query_rewrite"]["source"] == "active model"
    assert resolve_auxiliary_model("review", "active", env={}) == "small-local"
    assert resolve_auxiliary_model("query_rewrite", "active", env={}) == "active"


def test_environment_beats_profile_but_invalid_environment_fails_closed(store):
    store.put_category("llm", {"auxiliary_models": {"review": "saved"}})
    name = "JARVIS_AUX_REVIEW_MODEL"
    assert resolve_auxiliary_model("review", "active", env={name: "  env-local  "}) == "env-local"
    row = next(row for row in auxiliary_choices(lookup=lambda n: "env-local" if n == name else "")
               if row["task"] == "review")
    assert row["source"] == "environment" and row["model"] == "env-local"
    with pytest.raises(AuxiliaryConfigError, match="invalid auxiliary model override"):
        resolve_auxiliary_model("review", "active", env={name: "bad\nmodel"})


def test_managed_setting_pin_beats_environment_for_its_leaf(store, monkeypatch):
    from agents.core import managed_scope

    store.put_category("llm", {"auxiliary_models": {"review": "saved"}})
    original = managed_scope.setting_pin
    monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, current=None:
                        ({"review": "pinned"}, "managed config") if (cat, key) ==
                        ("llm", "auxiliary_models") else original(cat, key, current))
    row = next(row for row in auxiliary_choices(lookup=lambda _: "env-local")
               if row["task"] == "review")
    assert row["model"] == "pinned" and row["source"] == "managed setting"


def test_saving_another_task_does_not_copy_managed_models_into_profile(store, monkeypatch):
    from agents.core import managed_scope

    store.put_category("llm", {"auxiliary_models": {"review": "owner-choice"}})
    pin = {"review": "managed-review", "compression": "managed-compression"}
    original = managed_scope.setting_pin
    monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, current=None:
                        (pin, "managed config") if (cat, key) == ("llm", "auxiliary_models")
                        else original(cat, key, current))
    store.put_category("llm", {"auxiliary_models": {**pin, "session_title": "title"}})
    assert store.read_raw_setting("llm", "auxiliary_models") == (True, {
        "review": "owner-choice", "session_title": "title",
    })


def test_invalid_managed_pin_fails_closed(store, monkeypatch):
    from agents.core import managed_scope

    monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, current=None:
                        ({"review": "bad\nmodel"}, "managed config") if (cat, key) ==
                        ("llm", "auxiliary_models") else None)
    with pytest.raises(AuxiliaryConfigError, match="invalid managed auxiliary model settings"):
        resolve_auxiliary_model("review", "active", env={})


def test_choice_read_does_not_create_store(tmp_path, monkeypatch):
    path = tmp_path / "new-settings.db"
    monkeypatch.setattr(settings_db, "DB_PATH", path)
    monkeypatch.setattr(settings_db, "_initialized", False)
    rows = auxiliary_choices(lookup=lambda _: "")
    assert not path.exists()
    assert rows[0]["task"] == "session_title"


def test_profile_stores_do_not_share_choices(tmp_path, monkeypatch):
    seen = []
    for profile in ("one", "two"):
        monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / profile / "settings.db")
        monkeypatch.setattr(settings_db, "_initialized", False)
        monkeypatch.setattr(settings_db, "_wal_set", False)
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"auxiliary_models": {"review": profile}})
        seen.append(resolve_auxiliary_model("review", "active", env={}))
    assert seen == ["one", "two"]
