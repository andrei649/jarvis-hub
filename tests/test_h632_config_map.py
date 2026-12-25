"""H632 — where every setting and secret lives, and which file the agent reads when.

``nerva config map`` (and ``docs/CONFIGURATION.md``, the same page) names every source of a
value in the order they win, what it takes for a change to reach a running hub, where each
kind of value is kept and set, and every instruction, persona and memory file with who
writes it and when the agent reads it. ``nerva config effective`` is the view of one
profile: what differs from the shipped defaults, and which source supplies it. Locations
are named, never printed; a secret is set or not set.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents import web
from agents.cli.nerva import EXIT_OK, Context, main
from agents.core import (
    agent_roster,
    channel_config,
    config_map,
    env_provenance,
    integration_keys,
    managed_scope,
    secrets,
    settings_db,
)

# Some of these fix their path when they are first imported: here, before a test moves the data root.
from agents.core.cognition import personality_presets
from agents.core.memory import bitemporal, entity, session_index
from agents.core.paths import data_root
from agents.core.plugins import oauth
from agents.core.security import token_store

ROOT = Path(__file__).resolve().parents[1]
ADMIN = {"X-Admin-Token": "h632-owner-only"}
USER = "h632-user-only"
KEY = "h632-synthetic-key-0123456789-WXYZ"


@pytest.fixture
def box(tmp_path, monkeypatch):
    names = ["EXA_API_KEY", "SEARXNG_URL", "TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USER_IDS"]
    names += [p + t for p in ("JARVIS_", "NERVA_") for t in (
        "PORT", "LOG_LEVEL", "PROFILE", "MANAGED_DIR", "MANAGED", "USER_HOME", "SAFE_MODE", "OLLAMA_URL", "HARDENED",
        "WEB_BACKEND")]
    for name in names:
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)
    data, home = tmp_path / "data", tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("JARVIS_HOME", str(data))
    monkeypatch.setenv("JARVIS_USER_HOME", str(home))
    monkeypatch.setattr(settings_db, "DB_PATH", data / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", tmp_path / "repo" / ".env")
    (tmp_path / "repo").mkdir()
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)    # the test owns its folder, not root
    for table in ("_TABLE", "_FILES", "_LOADED", "_REPLACED"):
        monkeypatch.setattr(env_provenance, table, {})
    integration_keys.reset_for_tests()
    channel_config.reset_for_tests()
    managed_scope.invalidate()
    yield SimpleNamespace(tmp=tmp_path, data=data, home=home, env=home / ".env", repo_env=tmp_path / "repo" / ".env",
                          environ={"JARVIS_HOME": str(data), "JARVIS_USER_HOME": str(home)})
    integration_keys.reset_for_tests()
    channel_config.reset_for_tests()
    managed_scope.invalidate()


def run(box, *argv, **environ):
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={**box.environ, **environ}, out=out, err=err, inp=io.StringIO(""),
                  client_factory=lambda env: None)
    code = main(["config", *argv], context=ctx)
    assert code == EXIT_OK, err.getvalue()
    return out.getvalue()


def effective(box, **environ):
    return json.loads(run(box, "effective", "--json", **environ))


def secrets_cli(*argv):
    from agents.cli import secrets as cli
    from agents.cli.nerva import build_parser

    out = io.StringIO()
    ctx = Context(environ={}, out=out, err=out, inp=io.StringIO(), client_factory=lambda env: None)
    assert cli.cmd_secrets(build_parser().parse_args(["secrets", *argv]), ctx) == 0, out.getvalue()


def variable(view, name):
    return next((row for row in view["variables"] if row["name"] == name), None)


def test_the_map_in_the_docs_is_the_one_the_product_prints(box):
    text = run(box, "map")
    page = (ROOT / "docs" / "CONFIGURATION.md").read_text(encoding="utf-8")
    assert page == text, "regenerate: python scripts/nerva.py config map > docs/CONFIGURATION.md"


def test_every_line_of_the_map_answers_its_question(box):
    view = json.loads(run(box, "map", "--json"))
    for row in view["setting_sources"] + view["variable_sources"]:
        assert row["what"] and row["where"] and row["changed_by"] and row["reload"], row
    for row in view["kinds"]:
        assert row["what"] and row["where"] and row["set_with"] and row["reload"], row
    for row in view["files"]:
        assert row["where"] and row["holds"] and row["written_by"] and row["read_when"], row
    text = json.dumps(view)
    for name in ("SOUL.md", "SOUL.local.md", "IDENTITY.md", "IDENTITY.local.md", "HEARTBEAT.md", "AGENTS.md",
                 "CLAUDE.md", ".cursorrules", "core_memory.json", "user_core.json", "personalities", "SKILL.md",
                 "agents.yaml", "agent_roster.json", "secrets.enc", "settings.db", "tokens.db", ".env"):
        assert name in text, name


def test_every_location_the_map_names_is_the_one_the_code_uses():
    """The symbolic paths are resolved against this process's data root and compared with
    the constants their owners open, so a store that moves takes the map with it."""
    root = Path(entity.DEFAULT_PATH).parent
    named = {row["where"] for part, rows in config_map.the_map().items() if part != "rules" for row in rows}
    text = "\n".join(named)

    def symbolic(path, base):
        return "<data root>/" + Path(path).relative_to(base).as_posix()

    for path in (secrets.DEFAULT_STORE, oauth.TOKEN_DIR, entity.DEFAULT_PATH, bitemporal.DEFAULT_PATH):
        assert symbolic(path, root) in text, path
    now = data_root()
    for path in (agent_roster.roster_path(), personality_presets.presets_dir(), now / session_index.INDEX_NAME,
                 token_store.TokenStore().path if hasattr(token_store.TokenStore, "path")
                 else token_store.TokenStore()._path):
        assert symbolic(path, now) in text, path


def test_sources_win_in_the_order_the_map_lists_them(box, tmp_path):
    """Each source is added from the weakest up; after each the view names it as the one in
    effect, so the printed order is the measured one."""

    ids = [row["id"] for row in config_map.the_map()["variable_sources"]]
    assert ids == ["managed", "external", "process", "repo_env", "home_env", "stores", "project", "default"]
    assert variable(effective(box), "EXA_API_KEY") is None                       # nothing sets it
    code = main(["config", "set", "EXA_API_KEY", KEY], context=Context(
        environ=box.environ, out=io.StringIO(), err=io.StringIO(), inp=io.StringIO(), client_factory=lambda e: None))
    assert code == EXIT_OK
    labels = {row["id"]: row["label"] for row in config_map.the_map()["variable_sources"]}
    assert variable(effective(box), "EXA_API_KEY")["supplied_by"] == labels["stores"]
    box.env.write_text(f"EXA_API_KEY={KEY}2\n", encoding="utf-8")
    assert variable(effective(box), "EXA_API_KEY")["supplied_by"] == labels["home_env"]
    box.repo_env.write_text(f"EXA_API_KEY={KEY}3\n", encoding="utf-8")
    row = variable(effective(box), "EXA_API_KEY")
    assert row["supplied_by"] == labels["repo_env"] and labels["home_env"] in row["also_set_in"]
    row = variable(effective(box, EXA_API_KEY=KEY + "4"), "EXA_API_KEY")
    assert row["supplied_by"] == labels["process"] and labels["repo_env"] in row["also_set_in"]
    secrets_cli("vault", "setup", "--address", "http://127.0.0.1:8200")
    secrets_cli("vault", "set", "EXA_API_KEY", "secret/search/exa#key")
    row = variable(effective(box, EXA_API_KEY=KEY + "4"), "EXA_API_KEY")
    assert row["supplied_by"] == "your vault (outside Nerva)"
    assert row["also_set_in"][0] == labels["process"] and labels["stores"] in row["also_set_in"]
    managed = tmp_path / "managed"
    managed.mkdir()
    (managed / ".env").write_text(f"EXA_API_KEY={KEY}5\n", encoding="utf-8")
    managed_scope.invalidate()
    view = effective(box, EXA_API_KEY=KEY + "4", NERVA_MANAGED_DIR=str(managed))
    assert variable(view, "EXA_API_KEY")["supplied_by"] == labels["managed"]
    assert KEY not in json.dumps(view)


def test_a_setting_shows_which_source_supplies_it(box, tmp_path):
    assert effective(box)["settings"] == []                                      # a fresh root is all defaults
    run(box, "set", "llm.tool_loop_max_iterations", "9")
    run(box, "set", "plugins.notion_integration_token", KEY)
    rows = {row["name"]: row for row in effective(box)["settings"]}
    assert rows["llm.tool_loop_max_iterations"]["value"] == 9
    assert rows["llm.tool_loop_max_iterations"]["supplied_by"] == "the settings store"
    assert "30 s" in rows["llm.tool_loop_max_iterations"]["applies"]
    assert rows["plugins.notion_integration_token"]["value"] == "••••••"
    assert "restart" in rows["plugins.notion_integration_token"]["applies"]
    managed = tmp_path / "managed"
    managed.mkdir()
    (managed / "config.yaml").write_text("llm:\n  tool_loop_max_iterations: 4\n", encoding="utf-8")
    managed_scope.invalidate()
    os.environ["JARVIS_MANAGED_DIR"] = str(managed)
    try:
        rows = {row["name"]: row for row in effective(box, NERVA_MANAGED_DIR=str(managed))["settings"]}
    finally:
        del os.environ["JARVIS_MANAGED_DIR"]
        managed_scope.invalidate()
    assert rows["llm.tool_loop_max_iterations"]["value"] == 4
    assert rows["llm.tool_loop_max_iterations"]["supplied_by"] == "your administrator's config.yaml"


def test_a_variable_that_outranks_a_setting_is_said_beside_it(box):
    box.env.write_text("NERVA_OLLAMA_URL=http://gpu.lan:11434\n", encoding="utf-8")
    run(box, "set", "llm.ollama_url", "http://other.lan:11434")
    row = next(row for row in effective(box)["settings"] if row["name"] == "llm.ollama_url")
    assert row["outranked_by"] == "NERVA_OLLAMA_URL"
    out = run(box, "set", "llm.ollama_url", "http://third.lan:11434")
    assert "NERVA_OLLAMA_URL" in out and "wins" in out


def test_a_misspelled_line_in_the_env_file_is_named(box):
    box.env.write_text("NERVA_PROT=9000\nNERVA_PORT=9000\n", encoding="utf-8")
    view = effective(box)
    assert view["unread"] == ["NERVA_PROT"] and variable(view, "NERVA_PORT")["value"] == "9000"


def test_the_files_the_agent_reads_are_the_ones_in_force(box):
    files = {row["name"]: row for row in effective(box)["files"]}
    assert files["the behaviour contract"]["in_use"] == "agents/_identity/IDENTITY.md"
    assert files["persona of jarvis"]["in_use"] == "agents/jarvis/SOUL.md"
    overlay = box.home / "souls" / "jarvis" / "SOUL.local.md"
    overlay.parent.mkdir(parents=True)
    overlay.write_text("---\nname: Jarvis\n---\nBe brief.\n", encoding="utf-8")
    (box.home / "souls" / "IDENTITY.local.md").write_text("Be honest.\n", encoding="utf-8")
    files = {row["name"]: row for row in effective(box)["files"]}
    assert files["persona of jarvis"]["in_use"] == "<data home>/souls/jarvis/SOUL.local.md"
    assert files["the behaviour contract"]["in_use"] == "<data home>/souls/IDENTITY.local.md"


def test_no_location_name_or_secret_of_this_machine_is_printed(box):
    box.env.write_text(f"EXA_API_KEY={KEY}\nNERVA_ADMIN_TOKEN={KEY}\nNERVA_FILE_ROOTS={box.tmp}\n", encoding="utf-8")
    for text in (run(box, "map"), run(box, "map", "--json"), run(box, "effective"), run(box, "effective", "--json")):
        assert str(box.tmp) not in text and KEY not in text
        assert str(ROOT) not in text and str(Path.home()) + os.sep not in text
    row = variable(effective(box), "NERVA_FILE_ROOTS")
    assert row["supplied_by"] == "the data-home .env" and "value" not in row


def test_each_profile_has_its_own_view(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("JARVIS_", "NERVA_")) and k != "EXA_API_KEY"}
    env |= {"JARVIS_HOME": str(tmp_path / "data"), "JARVIS_USER_HOME": str(tmp_path / "home"), "JARVIS_TESTING": "1",
            "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    (tmp_path / "home").mkdir()

    def cli(*argv):
        done = subprocess.run([sys.executable, str(ROOT / "scripts" / "nerva.py"), *argv], env=env, cwd=tmp_path,
                              capture_output=True, text=True, encoding="utf-8", timeout=120)
        assert done.returncode == 0, done.stderr
        return done.stdout

    cli("profile", "create", "work")
    cli("-p", "work", "config", "set", "EXA_API_KEY", KEY)
    view = json.loads(cli("-p", "work", "config", "effective", "--json"))
    assert view["profile"] == "work" and variable(view, "EXA_API_KEY")["supplied_by"] == "the encrypted key store"
    view = json.loads(cli("config", "effective", "--json"))
    assert view["profile"] == "default" and variable(view, "EXA_API_KEY") is None


def test_each_kind_of_value_is_set_where_the_map_says(box):
    """The example name of each row resolves to that place, through the owner's one path."""
    from agents.core import owner_config

    for row in config_map.the_map()["kinds"]:
        if row.get("example"):
            target = owner_config.resolve(row["example"])
            assert config_map.LANE_KIND[target.lane] == row["id"], row


def test_the_hud_reads_the_same_map_and_only_the_owner(box, monkeypatch):
    from agents.core.routers import owner_config

    monkeypatch.setattr(web.app, "dependency_overrides", {})
    monkeypatch.setattr(web, "_admin_configured", lambda: True)
    monkeypatch.setattr(web, "_admin_credential_ok", lambda token: token == ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web, "USER_TOKEN", USER)
    monkeypatch.setenv("JARVIS_USER_TOKEN", USER)
    monkeypatch.setattr(owner_config, "get_orch", lambda: None)
    client = TestClient(web.app)
    assert client.get("/api/admin/config/map", headers={"X-User-Token": USER}).status_code in (401, 403)
    integration_keys.set_key("EXA_API_KEY", KEY, owner="exa")
    reply = client.get("/api/admin/config/map", headers=ADMIN)
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert [r["id"] for r in body["map"]["variable_sources"]][0] == "managed"
    assert variable(body["effective"], "EXA_API_KEY")["supplied_by"] == "the encrypted key store"
    assert KEY not in reply.text and str(box.tmp) not in reply.text
    page = client.get("/api/help/docs/configuration", headers={"X-User-Token": USER})
    assert page.status_code == 200 and "SOUL.local.md" in page.json()["markdown"]


def test_a_conflicting_spelling_does_not_stop_the_owner_from_looking():
    from agents.cli import env_spelling

    for verb in ("map", "effective"):
        assert env_spelling._read_only(["config", verb], 0)
