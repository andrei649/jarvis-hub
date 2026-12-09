"""Ordered, profile-local fallback choices stay bounded and local."""

import io
import json
import os
import sqlite3
import subprocess
import sys

import pytest

from agents.cli.nerva import Context, main
from agents.core import managed_scope, settings_db
from agents.core.llm.fallback_settings import local_fallbacks


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    return settings_db


def row(model="local-one", origin="http://localhost:1234", provider="lm-studio"):
    return {"provider": provider, "origin": origin, "model": model}


@pytest.mark.parametrize("bad", [None, {}, [1], [row("bad\nmodel")], [row("x" * 114)],
                                      [row(origin="")], [row(model=" ")],
                                      [row(origin="http://localhost:1234/v1")],
                                      [row(origin="http://user:pass@localhost:1234")],
                                      [row(origin="http://example.com")],
                                      [row(provider="openrouter")],
                                      [row(model="openrouter:cloud-model")], [row(model="bad label")],
                                      [row("x" * 108, provider="ollama")],
                                      [row("one", provider="ollama"), row("one:latest", provider="ollama")],
                                      [row(model="qwen:cloud")], [row(model="qwen-cloud")],
                                      [row(model="qwen-cloud:local")],
                                      [dict(row(), extra=True)], [row(), row()],
                                      [row(str(n)) for n in range(5)]])
def test_invalid_fallback_values_are_rejected(store, bad):
    assert store.validate_category("llm", {"local_fallbacks": bad})


def test_read_is_profile_local_and_does_not_create_store(store, tmp_path, monkeypatch):
    first = store.DB_PATH
    assert local_fallbacks() == []
    assert not first.exists()
    store.init_db(force=True)
    chosen = [row(), row("local-two")]
    store.put_category("llm", {"local_fallbacks": chosen})
    assert local_fallbacks() == chosen
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "other" / "settings.db")
    assert local_fallbacks() == []
    assert not store.DB_PATH.exists()


def test_malformed_stored_and_managed_values_fail_closed(store, monkeypatch):
    store.init_db(force=True)
    with sqlite3.connect(store.DB_PATH) as conn:
        conn.execute("UPDATE settings SET value=? WHERE category='llm' AND key='local_fallbacks'", ('[{"model":"bad"}]',))
    assert local_fallbacks() == []
    monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, current=None:
                        ([row("bad\nmodel")], "managed") if (cat, key) == ("llm", "local_fallbacks") else None)
    assert local_fallbacks() == []


def test_clear_repairs_invalid_stored_order(store):
    store.init_db(force=True)
    with sqlite3.connect(store.DB_PATH) as conn:
        conn.execute("UPDATE settings SET value='[42]' WHERE category='llm' AND key='local_fallbacks'")
    assert run("list")[0] != 0
    assert run("clear")[0] == 0
    assert run("list")[0] == 0 and local_fallbacks() == []


def test_managed_choice_beats_profile(store, monkeypatch):
    store.init_db(force=True)
    store.put_category("llm", {"local_fallbacks": [row("owner")]})
    pinned = [row("managed")]
    monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, current=None:
                        (pinned, "managed") if (cat, key) == ("llm", "local_fallbacks") else None)
    assert local_fallbacks() == pinned


def test_generic_import_validates_and_export_includes_fallbacks(store):
    store.init_db(force=True)
    assert store.plan_import({"settings": {"llm": {"local_fallbacks": [row(origin="")]}}})[1]
    store.put_category("llm", {"local_fallbacks": [row("local")]})
    assert store.export_settings()["settings"]["llm"]["local_fallbacks"] == [row("local")]


def run(*args):
    out, err = io.StringIO(), io.StringIO()
    code = main(["config", "fallbacks", *args], context=Context(environ={}, out=out, err=err, inp=io.StringIO()))
    return code, out.getvalue(), err.getvalue()


def test_cli_ordered_add_remove_clear_and_json(store):
    assert run("add", "lm-studio", "http://localhost:1234", "one")[0] == 0
    assert run("add", "ollama", "http://localhost:11434", "two")[0] == 0
    code, out, _ = run("list", "--json")
    assert code == 0 and json.loads(out)["fallbacks"] == [row("one"), row("two", "http://localhost:11434", "ollama")]
    assert run("add", "lm-studio", "http://localhost:1234", "one")[0] != 0
    assert run("remove", "1")[0] == 0
    assert local_fallbacks() == [row("two", "http://localhost:11434", "ollama")]
    assert run("clear")[0] == 0
    assert local_fallbacks() == []


def test_cli_move_uses_final_one_based_position(store):
    choices = [row("one"), row("two"), row("three"), row("four")]
    store.init_db(force=True)
    store.put_category("llm", {"local_fallbacks": choices})

    assert run("move", "1", "3")[0] == 0
    assert local_fallbacks() == [choices[1], choices[2], choices[0], choices[3]]
    assert run("move", "4", "1")[0] == 0
    assert local_fallbacks() == [choices[3], choices[1], choices[2], choices[0]]


def test_cli_move_invalid_noop_and_dry_run_never_write(store, monkeypatch):
    choices = [row("one"), row("two"), row("three")]
    store.init_db(force=True)
    store.put_category("llm", {"local_fallbacks": choices})
    writes = []
    original = store.put_category

    def counted(*args, **kwargs):
        writes.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "put_category", counted)
    for args in (("0", "1"), ("1", "4"), ("4", "1")):
        code, _, error = run("move", *args)
        assert code != 0 and "choose a position" in error
    assert run("move", "2", "2")[0] == 0
    code, output, _ = run("move", "1", "3", "--dry-run")
    assert code == 0 and "would move" in output
    assert output.splitlines()[1:] == [
        "1. lm-studio http://localhost:1234 two",
        "2. lm-studio http://localhost:1234 three",
        "3. lm-studio http://localhost:1234 one",
    ]
    assert writes == []
    assert local_fallbacks() == choices


def test_cli_move_refuses_managed_write(store, monkeypatch):
    choices = [row("one"), row("two")]
    store.init_db(force=True)
    store.put_category("llm", {"local_fallbacks": choices})
    monkeypatch.setattr(managed_scope, "check_setting_write", lambda *a, **k: (_ for _ in ()).throw(
        managed_scope.ManagedRefused("pinned", names=["llm.local_fallbacks"], source="managed")))
    code, _, error = run("move", "1", "2")
    assert code != 0 and "pinned" in error
    assert local_fallbacks() == choices


def test_cli_move_changes_only_selected_profile(tmp_path):
    env = {**os.environ, "JARVIS_HOME": str(tmp_path / "home"), "JARVIS_TESTING": "1", "PYTHONUTF8": "1"}
    env.pop("JARVIS_PROFILE", None)

    def cli(*args):
        result = subprocess.run([sys.executable, "-m", "agents.cli.nerva", *args],
                                env=env, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr
        return result.stdout

    for profile in ((), ("-p", "work")):
        cli(*profile, "config", "fallbacks", "add", "lm-studio", "http://localhost:1234", "one")
        cli(*profile, "config", "fallbacks", "add", "lm-studio", "http://localhost:1234", "two")
    cli("-p", "work", "config", "fallbacks", "move", "1", "2")

    assert json.loads(cli("config", "fallbacks", "list", "--json"))["fallbacks"] == [row("one"), row("two")]
    assert json.loads(cli("-p", "work", "config", "fallbacks", "list", "--json"))["fallbacks"] == [row("two"), row("one")]


def test_ollama_local_tags_are_accepted(store):
    choices = [row("small:latest", "http://localhost:11434", "ollama"),
               row("small:local", "http://localhost:11434", "ollama"),
               row("small", "https://[::1]", "ollama")]
    assert store.validate_category("llm", {"local_fallbacks": choices}) == []


def test_cli_refuses_managed_write(store, monkeypatch):
    store.init_db(force=True)
    monkeypatch.setattr(managed_scope, "check_setting_write", lambda *a, **k: (_ for _ in ()).throw(
        managed_scope.ManagedRefused("pinned", names=["llm.local_fallbacks"], source="managed")))
    code, _, error = run("add", "lm-studio", "http://localhost:1234", "one")
    assert code != 0 and "pinned" in error
    assert local_fallbacks() == []
