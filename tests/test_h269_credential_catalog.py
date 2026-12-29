"""H269 — for a missing credential: what stops working, which source counts and how to set it offline.

``nerva config env --credentials`` lists every credential this build declares, says from which
place each one comes (an administrator's pin, the process, a ``.env`` file, the hub's encrypted
store, the settings store) and gives a setup step that needs no running hub. It prints names
only, and one stored key does not hide the answer for the others.
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import re
from pathlib import Path

import pytest

from agents.cli import nerva
from agents.core import (
    credential_catalog,
    env_provenance,
    env_registry,
    integration_keys,
    settings_db,
)

CANARY = "exa-h269-canary-0123456789abcdef"
REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", tmp_path / "absent.env")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(integration_keys, "_PLACED", {})
    monkeypatch.setattr(settings_db, "_field_cipher", None)      # it is made for one data root
    for name in ("JARVIS_PROFILE", "JARVIS_SECRET_KEY", "EXA_API_KEY", "PARALLEL_API_KEY", "TELEGRAM_BOT_TOKEN"):
        monkeypatch.setenv(name, "")                 # recorded, so what a store places is taken back
        monkeypatch.delenv(name)
    (tmp_path / "home").mkdir()
    return tmp_path


def _report(home, *argv, **environ):
    out, err = io.StringIO(), io.StringIO()
    env = {"JARVIS_HOME": str(home / "data"), "JARVIS_USER_HOME": str(home / "home"), "JARVIS_TESTING": "1", **environ}
    ctx = nerva.Context(environ=env, out=out, err=err,
                        client_factory=lambda _env: pytest.fail("the report asked a running hub"))
    code = nerva.main([*argv, "config", "env", "--credentials", "--json"], context=ctx)
    assert code == 0, err.getvalue()
    text = io.StringIO()
    ctx = nerva.Context(environ=env, out=text, err=err, client_factory=lambda _env: pytest.fail("asked a hub"))
    assert nerva.main([*argv, "config", "env", "--credentials"], context=ctx) == 0
    rows = {row["id"]: row for row in json.loads(out.getvalue())["tools"]}
    return rows, out.getvalue() + text.getvalue()


def test_a_missing_key_names_its_tools_source_and_offline_setup_even_with_a_store(home):
    integration_keys.set_key("EXA_API_KEY", CANARY)
    rows, text = _report(home)

    exa = rows["search.exa"]
    assert exa["status"] == "present" and exa["source"] == "the encrypted key store"
    parallel = rows["search.parallel"]
    assert parallel["status"] == "missing" and parallel["source"] is None     # not "unavailable"
    assert parallel["tools"] == ["web_search"] and "Parallel" in parallel["affects"][0]
    assert "nerva config set PARALLEL_API_KEY" in parallel["setup"]
    telegram = rows["channel.telegram"]
    assert telegram["status"] == "missing" and "channel_send" in telegram["tools"]
    assert "nerva config set TELEGRAM_BOT_TOKEN" in telegram["setup"] and "restart" in telegram["setup"]
    assert "affects: web_search" in text and "nerva config set PARALLEL_API_KEY" in text

    for shape in (CANARY, CANARY[-4:], hashlib.sha256(CANARY.encode()).hexdigest()):
        assert shape not in text


def test_the_setup_step_works_offline_as_written(home, monkeypatch):
    """The command the report gives, run as it says, turns the row to present."""
    rows, _ = _report(home)
    command = re.search(r"`nerva ([^`]*config set TAVILY_API_KEY)`", rows["search.tavily"]["setup"]).group(1)
    monkeypatch.setattr(nerva, "_typed_secret", lambda name, ctx: CANARY)
    env = {"JARVIS_HOME": str(home / "data"), "JARVIS_USER_HOME": str(home / "home"), "JARVIS_TESTING": "1"}
    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(environ=env, out=out, err=err, client_factory=lambda _env: pytest.fail("asked a hub"))
    monkeypatch.setenv("TAVILY_API_KEY", "")
    monkeypatch.delenv("TAVILY_API_KEY")
    asked = nerva.main(command.split(), context=ctx)
    if asked:                                   # the owner's consent, named with the flags that give it
        flags = re.search(r"rerun with ((?:--[a-z-]+ ?)+)", err.getvalue()).group(1).split()
        assert nerva.main([*command.split(), *flags], context=ctx) == 0, err.getvalue()
    rows, text = _report(home)
    assert rows["search.tavily"]["status"] == "present" and CANARY not in text + out.getvalue() + err.getvalue()


@pytest.mark.parametrize("damage", ["not json", "no key material", "unreadable list"])
def test_a_store_that_cannot_answer_is_unavailable_not_missing(home, damage):
    integration_keys.set_key("EXA_API_KEY", CANARY)
    store = home / "data" / "security" / "secrets.enc"
    if damage == "no key material":
        store.with_name("secrets.enc.key").unlink()
    else:
        store.write_text("{" if damage == "not json" else "[]", encoding="utf-8")
    rows, text = _report(home)
    assert rows["search.exa"]["status"] == "unavailable" and rows["search.exa"]["source"] is None
    expected = "missing" if damage == "no key material" else "unavailable"      # the names still read
    assert rows["search.parallel"]["status"] == expected
    assert CANARY not in text


def test_the_environment_wins_over_the_store_and_a_blank_line_does_not_hide_the_stored_key(home):
    integration_keys.set_key("EXA_API_KEY", CANARY)
    dotenv = home / "home" / ".env"
    dotenv.write_text("EXA_API_KEY=another-value-from-the-file\n", encoding="utf-8")
    rows, _ = _report(home)
    exa = rows["search.exa"]
    assert exa["source"] == "data-home .env" and exa["keys"][0]["also_set_in"] == ["the encrypted key store"]
    dotenv.write_text("EXA_API_KEY=\n", encoding="utf-8")
    rows, _ = _report(home)
    assert rows["search.exa"]["source"] == "the encrypted key store"


def test_a_key_pool_counts_for_every_service_that_draws_from_it(home):
    """The xAI videos take their key from the pool of the xAI models (``video_providers.key_of``)."""
    rows, text = _report(home, XAI_API_KEYS=f"{CANARY},{CANARY}-2")
    for name in ("model.xai", "video.xai"):
        assert (rows[name]["status"], rows[name]["source"]) == ("present", "process environment (XAI_API_KEYS)")
    assert rows["video.fal"]["status"] == "missing" and CANARY not in text


def test_the_workspace_secrets_have_a_row(home):
    rows, text = _report(home, NERVA_WORKSPACE_SETUP_CODE=CANARY)
    assert rows["workspace.setup-code"]["status"] == "present" and CANARY not in text
    proxy = rows["workspace.sso"]
    assert proxy["status"] == "not_required" and "NERVA_WORKSPACE_SSO_SECRET" in proxy["setup"]


def test_a_name_kept_in_a_password_manager_is_not_called_missing(home):
    integration_keys._store().set("h034.config.onepassword", json.dumps({"mapping": {"EXA_API_KEY": "op://v/i/f"}}))
    rows, _ = _report(home)
    assert rows["search.exa"]["status"] == "unavailable" and "nerva secrets list" in rows["search.exa"]["setup"]
    assert rows["account.gmail"]["status"] == "missing"       # no outside source supplies this one


def test_a_row_that_needs_two_values_says_which_one_is_absent(home):
    rows, _ = _report(home, GOOGLE_CLIENT_ID="an-id")
    google = rows["app.google"]
    assert google["status"] == "missing"
    assert "nerva config set GOOGLE_CLIENT_SECRET" in google["setup"] and "GOOGLE_CLIENT_ID`" not in google["setup"]
    assert "gmail" in " ".join(google["affects"]).lower()
    rows, _ = _report(home, GOOGLE_CLIENT_ID="an-id", GOOGLE_CLIENT_SECRET=CANARY)
    assert rows["app.google"]["status"] == "present"


def test_a_credential_kept_in_the_settings_store_is_read_from_there(home, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", home / "data" / "settings.db")
    rows, _ = _report(home)
    assert rows["plugin.crm-sync"]["status"] == "missing"
    assert "nerva config set plugins.notion_integration_token" in rows["plugin.crm-sync"]["setup"]
    settings_db.put_category("plugins", {"notion_integration_token": CANARY})
    rows, text = _report(home)
    assert rows["plugin.crm-sync"]["status"] == "present"
    assert rows["plugin.crm-sync"]["source"] == "the settings store" and CANARY not in text
    settings_db.put_category("plugins", {"tuya_client_id": "${env:H269_TUYA}", "tuya_secret": CANARY})
    rows, _ = _report(home)
    assert rows["plugin.iot-control"]["status"] == "unavailable"
    assert "H269_TUYA" in rows["plugin.iot-control"]["setup"]


def test_a_saved_sign_in_counts_and_a_named_profile_has_its_own_answer(home):
    tokens = home / "data" / "tokens"
    tokens.mkdir(parents=True)
    (tokens / "google_token.json").write_text("{}", encoding="utf-8")
    integration_keys.set_key("EXA_API_KEY", CANARY)
    rows, _ = _report(home)
    assert rows["account.gmail"]["status"] == "present" and rows["account.gmail"]["source"] == "the saved sign-in"
    rows, _ = _report(home, "-p", "work")
    assert rows["account.gmail"]["status"] == "missing" and rows["search.exa"]["status"] == "missing"
    assert "`nerva -p work config set EXA_API_KEY`" in rows["search.exa"]["setup"]


def test_a_key_the_hub_makes_itself_is_not_reported_as_missing(home):
    rows, text = _report(home)
    assert {rows[f"hub.{name}"]["status"] for name in ("token-key", "secret-key", "backup-key")} == {"not_required"}
    for name in ("token-key", "secret-key"):         # following the step on a used hub would lose data
        assert "Nothing to do" in rows[f"hub.{name}"]["setup"]
        assert "only before the hub's first start" in rows[f"hub.{name}"]["setup"]
    hardened, _ = _report(home, NERVA_HARDENED="1")
    assert rows["hub.audit-key"]["status"] == "not_required" and hardened["hub.audit-key"]["status"] == "missing"
    # what the hub reads before any file cannot be set in one
    assert "process environment" in rows["memory.neo4j"]["setup"] and ".env" not in rows["memory.neo4j"]["setup"]


# ── the catalog covers what this build declares ─────────────────────────────────────────

#: Read by the scripts that maintain this repository, never by the hub (docs/credential-readiness.md).
_NOT_THE_HUBS = {"GH_TOKEN"}
_CREDENTIAL = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|CREDENTIALS)$")


def _covered() -> set[str]:
    rows = credential_catalog.entries()
    several = {f"{row.names[0]}S" for row in rows if row.pool}      # the pool's list of keys (H372)
    return several | {spelling for row in rows for name in row.names
                      for spelling in (name, env_registry.canonical(name) or name)}


def test_every_declared_credential_has_a_row():
    from agents.core import owner_config

    declared = {name for name, entry in env_registry.entries().items() if entry["type"] == "credential"}
    declared |= {target.name for target in owner_config.variables() if target.secret}
    declared |= {f"{category}.{key}" for (category, key), spec in settings_db._SPEC.items()
                 if settings_db.secret_for_view(category, key, spec["kind"])}
    assert not declared - _covered() - _NOT_THE_HUBS


def test_every_credential_a_plugin_reads_from_the_environment_has_a_row():
    read = set()
    for path in [REPO / "agents/core/plugin_manager.py", *sorted((REPO / "agents/core/plugins").glob("*.py"))]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                named = [*node.args, *(word.value for word in node.keywords if word.arg == "env")]
                read |= {a.value for a in named if isinstance(a, ast.Constant) and isinstance(a.value, str)
                         and re.fullmatch(r"[A-Z][A-Z0-9_]+", a.value) and _CREDENTIAL.search(a.value)}
    assert "N8N_API_KEY" in read
    assert not read - _covered()


def test_the_tools_and_plugins_a_row_names_are_real():
    from agents.core.plugin_gate import BUILTIN_PLUGINS

    tools = {row["name"] for row in json.loads(
        (REPO / "tests/_snapshots/tool_surface.json").read_text(encoding="utf-8"))["tools"]}
    rows = credential_catalog.entries()
    assert len({row.id for row in rows}) == len(rows)
    for row in rows:
        assert row.affects and set(row.tools) <= tools, row
        assert row.plugin == "" or row.plugin in BUILTIN_PLUGINS, row
