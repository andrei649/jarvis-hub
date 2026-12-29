"""H268 — one validated owner edit path for every supported configuration name.

``nerva config set|unset NAME`` and ``PUT /api/admin/config/value`` take the same names (a
setting, a provider or account key, a channel's setting, a plain variable of the ``.env``
file) through the same checks (``agents/core/owner_config.py``), put each where it belongs,
say whether the running hub needs a restart, and refuse a name nothing declares.
"""

from __future__ import annotations

import io
import json
import os
import sys
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents import web
from agents.cli.nerva import EXIT_FAILED, EXIT_OK, EXIT_USAGE, Context, main
from agents.core import (
    channel_config,
    env_provenance,
    integration_keys,
    integrations_catalog,
    managed_scope,
    settings_db,
)
from tests.platform_marks import posix_fifo

ADMIN = {"X-Admin-Token": "h268-owner-only"}
USER = "h268-user-only"
KEY = "h268-synthetic-key-0123456789-WXYZ"
NAMES = ("EXA_API_KEY", "GEMINI_API_KEYS", "GOOGLE_CLIENT_ID", "NERVA_CODEX_IMAGE_OAUTH_TOKEN", "DEEPSEEK_API_KEY", "DEEPSEEK_API_KEYS", "GEMINI_API_KEY", "DASHSCOPE_API_KEY", "GOOGLE_CLIENT_SECRET",
         "SPOTIFY_REFRESH_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USER_IDS", "SEARXNG_URL",
         *(prefix + tail for prefix in ("JARVIS_", "NERVA_") for tail in (
             "PORT", "LOG_LEVEL", "LSP_TIMEOUT_SECONDS", "SHUTDOWN_TIMEOUT", "WEB_BACKEND", "VIDEO_PROVIDER", "HARDENED",
             "DEVICE_LABEL", "CHANNEL_PAIRING", "CHANNEL_OPEN", "PROFILE", "MANAGED_DIR", "USER_HOME", "KEEP_AWAKE")))


class FakeAudit:
    def __init__(self):
        self.rows = []

    def log(self, event):
        self.rows.append((event.action_taken, event.content_preview))


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A hub's data root, data home and an empty repo ``.env`` place; nothing of this
    machine's configuration, and nothing left in the process environment afterwards."""
    for name in NAMES:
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
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)    # the test owns its folder, not root
    for table in ("_TABLE", "_FILES", "_LOADED", "_REPLACED"):
        monkeypatch.setattr(env_provenance, table, {})
    integration_keys.reset_for_tests()
    channel_config.reset_for_tests()
    managed_scope.invalidate()
    environ = {"JARVIS_HOME": str(data), "JARVIS_USER_HOME": str(home)}
    yield SimpleNamespace(tmp=tmp_path, data=data, home=home, env=home / ".env", environ=environ,
                          store=data / "security" / "secrets.enc")
    integration_keys.reset_for_tests()
    channel_config.reset_for_tests()
    managed_scope.invalidate()


def run(box, *argv, inp="", secret=None, environ=None):
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={**box.environ, **(environ or {})}, out=out, err=err, inp=io.StringIO(inp),
                  client_factory=lambda env: None, secret_reader=secret)
    return main(["config", *argv], context=ctx), out.getvalue(), err.getvalue()


def stored(name):
    return integration_keys._store().get(integration_keys.KEY_PREFIX + name)


# ── the terminal ─────────────────────────────────────────────────────────────────

def test_a_provider_key_goes_to_the_encrypted_store_and_to_no_file(box):
    code, out, err = run(box, "set", "EXA_API_KEY", KEY)
    assert code == EXIT_OK, err
    assert stored("EXA_API_KEY") == KEY
    assert KEY.encode() not in box.store.read_bytes()
    assert not box.env.exists() and KEY not in out + err
    assert "encrypted" in out and "config reload" in out


def test_a_secret_left_out_is_asked_for_without_echo(box):
    asked = []

    def reader(prompt):
        asked.append(prompt)
        return KEY

    code, out, err = run(box, "set", "GOOGLE_CLIENT_SECRET", secret=reader)
    assert code == EXIT_OK, err
    assert len(asked) == 1 and "GOOGLE_CLIENT_SECRET" in asked[0]
    assert stored("GOOGLE_CLIENT_SECRET") == KEY and KEY not in out + err
    assert "config reload" in out                         # a running hub signs in with it from then on


def test_a_secret_can_be_piped_in(box):
    code, _, err = run(box, "set", "EXA_API_KEY", "-", inp=KEY + "\n")
    assert code == EXIT_OK, err
    assert stored("EXA_API_KEY") == KEY


def test_a_plain_variable_left_without_a_value_is_a_usage_error(box):
    code, _, err = run(box, "set", "NERVA_PORT")
    assert code == EXIT_USAGE and "NERVA_PORT" in err
    code, _, err = run(box, "set", "llm.tool_loop_enabled")
    assert code == EXIT_USAGE and "llm.tool_loop_enabled" in err


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_a_plain_variable_replaces_its_own_line_and_keeps_every_other_byte(box, eol):
    before = eol.join([
        "# my notes", "", "export JARVIS_PORT=8080   # the hub's port", "EXA_API_KEY='kept as it is'",
        'LONG="two', 'lines"', "JARVIS_LOG_LEVEL=info", "JARVIS_PORT=8090", "# NERVA_PORT=1", "TAIL=no newline"])
    box.env.write_bytes(before.encode())
    code, out, err = run(box, "set", "NERVA_PORT", "9000")
    assert code == EXIT_OK, err
    after = box.env.read_bytes().decode()
    # the last line set the value before: it is the one rewritten, and the duplicate goes
    assert after == before.replace("export JARVIS_PORT=8080   # the hub's port" + eol, "").replace(
        "JARVIS_PORT=8090", "JARVIS_PORT=9000")
    assert "NERVA_PORT = 9000" in out and "restart the hub" in out and str(box.env) in out
    assert env_provenance.hub_value("JARVIS_PORT", box.environ) == "9000"


def test_a_new_variable_is_added_under_the_nerva_name_in_a_private_file(box):
    code, _, err = run(box, "set", "JARVIS_DEVICE_LABEL", "Kitchen # 'hub'")
    assert code == EXIT_OK, err
    assert box.env.read_text(encoding="utf-8").startswith("NERVA_DEVICE_LABEL=")
    assert env_provenance.hub_value("JARVIS_DEVICE_LABEL", box.environ) == "Kitchen # 'hub'"
    if os.name != "nt":
        assert box.env.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in box.home.iterdir()] == [".env"]


@pytest.mark.parametrize("name,value", [
    ("NERVA_PORT", "70000"), ("NERVA_PORT", "80a"), ("NERVA_PORT", ""), ("NERVA_PORT", "٣٣"),
    ("NERVA_LOG_LEVEL", "loud"), ("NERVA_DEVICE_LABEL", "a\nJARVIS_HARDENED=0"), ("NERVA_DEVICE_LABEL", "a\rb"),
    ("NERVA_DEVICE_LABEL", "x\x00"), ("NERVA_DEVICE_LABEL", "${JARVIS_ADMIN_TOKEN}"),
    ("NERVA_DEVICE_LABEL", "a" * 5000), ("NERVA_DEVICE_LABEL", "a\u2028b"),
    ("NERVA_KEEP_AWAKE", "maybe"), ("SEARXNG_URL", "file:///etc/passwd"),
    ("SEARXNG_URL", "http://me:pw@searx.example"), ("SEARXNG_URL", "http://"),
    ("TELEGRAM_ALLOWED_USER_IDS", "12,abc"), ("EXA_API_KEY", "two\nlines"), ("EXA_API_KEY", "“curly”"),
])
def test_an_invalid_value_is_refused_and_nothing_changes(box, name, value):
    box.env.write_text("KEEP=1\n", encoding="utf-8")
    code, out, err = run(box, "set", name, value)
    assert code == EXIT_FAILED and name in err
    assert box.env.read_text(encoding="utf-8") == "KEEP=1\n"
    assert not box.store.exists() and channel_config.stored_plain() == {}
    assert "JARVIS_HARDENED" not in out + err and "pw@" not in out + err


def test_an_undeclared_name_is_refused_with_the_closest_one(box):
    for name, close in (("NERVA_PROT", "NERVA_PORT"), ("EXA_API_KEYS", "EXA_API_KEY")):
        code, _, err = run(box, "set", name, "9000")
        assert code == EXIT_FAILED and "is not a variable this build declares" in err and close in err, err
    code, _, err = run(box, "set", "MY_OWN_THING", "1")
    assert code == EXIT_FAILED and "MY_OWN_THING" in err
    assert not box.env.exists() and not box.store.exists()


@pytest.mark.parametrize("name,way", [
    ("JARVIS_ADMIN_TOKEN", "token_recover.py"),            # the hub's own token
    ("NERVA_HARDENED", "nerva config env-path"),           # a security switch: by hand, in the file
    ("NERVA_HOME", "process environment"),                 # read before any file
    ("NERVA_OLLAMA_URL", "llm.ollama_url"),                # a setting holds the same value
    ("NEO4J_PASSWORD", "process environment"),
])
def test_a_declared_name_that_is_not_editable_here_says_why_and_where_instead(box, name, way):
    code, _, err = run(box, "set", name, "anything")
    assert code == EXIT_FAILED and name in err and way in err, err
    assert "is not a variable" not in err
    assert not box.env.exists() and not box.store.exists()


def test_a_value_the_process_environment_sets_cannot_be_overridden_here(box):
    code, _, err = run(box, "set", "NERVA_PORT", "9000", environ={"JARVIS_PORT": "8080"})
    assert code == EXIT_FAILED and "process environment" in err and not box.env.exists()
    code, _, err = run(box, "set", "EXA_API_KEY", KEY, environ={"EXA_API_KEY": "theirs"})
    assert code == EXIT_FAILED and "process environment" in err and not box.store.exists()


def test_a_key_a_file_already_sets_is_moved_out_in_two_owner_steps(box):
    box.env.write_text("# keys\nEXA_API_KEY=old-plain-text\nKEEP=1\n", encoding="utf-8")
    code, _, err = run(box, "set", "EXA_API_KEY", KEY)
    assert code == EXIT_FAILED and "nerva config unset EXA_API_KEY" in err and "data-home .env" in err
    assert not box.store.exists()
    code, out, err = run(box, "unset", "EXA_API_KEY")
    assert code == EXIT_OK, err
    assert box.env.read_text(encoding="utf-8") == "# keys\nKEEP=1\n" and "old-plain-text" not in out + err
    code, _, err = run(box, "set", "EXA_API_KEY", KEY)
    assert code == EXIT_OK, err
    assert stored("EXA_API_KEY") == KEY


def test_unset_takes_a_stored_key_and_a_file_line_back_out(box):
    run(box, "set", "EXA_API_KEY", KEY)
    run(box, "set", "NERVA_PORT", "9000")
    assert run(box, "unset", "EXA_API_KEY")[0] == EXIT_OK
    assert run(box, "unset", "NERVA_PORT")[0] == EXIT_OK
    assert not stored("EXA_API_KEY") and env_provenance.hub_value("JARVIS_PORT", box.environ) is None
    code, out, _ = run(box, "unset", "NERVA_PORT")
    assert code == EXIT_OK and "was not set" in out


def test_an_administrators_pin_refuses_the_write_and_names_its_file(box, monkeypatch):
    pins = box.tmp / "managed"
    pins.mkdir()
    (pins / ".env").write_text("NERVA_PORT=7000\n", encoding="utf-8")
    monkeypatch.setenv("JARVIS_MANAGED_DIR", str(pins))
    managed_scope.invalidate()
    code, _, err = run(box, "set", "NERVA_PORT", "9000", environ={"JARVIS_MANAGED_DIR": str(pins)})
    assert code == EXIT_FAILED and "administrator" in err and str(pins) in err and not box.env.exists(), err


def test_a_service_that_needs_consent_asks_here_too(box):
    code, _, err = run(box, "set", "GEMINI_API_KEY", KEY)
    assert code == EXIT_FAILED and "--acknowledge-training" in err and not box.store.exists()
    code, _, err = run(box, "set", "GEMINI_API_KEY", KEY, "--acknowledge-training")
    assert code == EXIT_OK, err
    run(box, "set", "EXA_API_KEY", KEY)
    code, _, err = run(box, "set", "NERVA_WEB_BACKEND", "exa")
    assert code == EXIT_FAILED and "--acknowledge-training" in err and "--confirm-expensive" in err
    code, _, err = run(box, "set", "NERVA_WEB_BACKEND", "exa", "--acknowledge-training", "--confirm-expensive")
    assert code == EXIT_OK, err
    assert integration_keys._store().get("integration.choice.JARVIS_WEB_BACKEND") == "exa"
    code, _, err = run(box, "set", "NERVA_WEB_BACKEND", "altavista")
    assert code == EXIT_FAILED and "exa" in err


def map_to_a_vault(box, name="EXA_API_KEY"):
    """What ``nerva secrets vault setup`` and ``set`` leave in the store, through that command."""
    from agents.cli import secrets as cli
    from agents.cli.nerva import build_parser

    for argv in (["vault", "setup", "--address", "http://127.0.0.1:8200"],
                 ["vault", "set", name, "secret/search/exa#key"]):
        out, err = io.StringIO(), io.StringIO()
        ctx = Context(environ=dict(box.environ), out=out, err=err, inp=io.StringIO(), client_factory=lambda env: None)
        assert cli.cmd_secrets(build_parser().parse_args(["secrets", *argv]), ctx) == 0, err.getvalue()


def test_a_key_kept_in_a_vault_is_not_shadowed_by_a_copy_here(box):
    run(box, "set", "EXA_API_KEY", KEY)
    map_to_a_vault(box)
    code, _, err = run(box, "set", "EXA_API_KEY", KEY + "2")
    assert code == EXIT_FAILED and "nerva secrets vault remove EXA_API_KEY" in err, err
    assert stored("EXA_API_KEY") == KEY
    code, out, err = run(box, "unset", "EXA_API_KEY")          # the unused copy is still the owner's to remove
    assert code == EXIT_OK and "still comes from your vault" in out, (out, err)
    assert not integration_keys.stored_copy("EXA_API_KEY")


def test_a_key_that_several_others_replace_is_not_called_in_effect(box):
    box.env.write_text("GEMINI_API_KEYS=one,two\n", encoding="utf-8")
    code, out, err = run(box, "set", "GEMINI_API_KEY", KEY, "--acknowledge-training")
    assert code == EXIT_OK and "not used" in out and "GEMINI_API_KEYS" in out, (out, err)


@pytest.mark.parametrize("name", ["GEMINI_API_KEYS", "NERVA_CODEX_IMAGE_OAUTH_ENABLED", "NERVA_CODEX_IMAGE_OAUTH_BASE_URL"])
def test_a_variable_the_code_reads_is_one_this_build_declares(box, name):
    _, out, err = run(box, "set", name, "5")
    assert "is not a variable this build declares" not in out + err


def test_every_provider_with_a_key_pool_says_which_variable_replaces_the_key(box):
    box.env.write_text("DEEPSEEK_API_KEYS=one-key-of-two,two-key-of-two\n", encoding="utf-8")
    code, out, err = run(box, "set", "DEEPSEEK_API_KEY", KEY, "--acknowledge-training")
    assert code == EXIT_OK and "not used" in out and "DEEPSEEK_API_KEYS" in out, (out, err)
    code, _, err = run(box, "set", "DEEPSEEK_API_KEYS", KEY)       # a list goes to the pool, one key at a time
    assert code != EXIT_OK and "nerva auth add deepseek" in err and KEY not in err, err


def test_a_key_removed_from_its_pool_is_used_again_once_it_is_set_here(box):
    from agents.core.llm import key_pools

    assert run(box, "set", "DEEPSEEK_API_KEY", KEY, "--acknowledge-training")[0] == EXIT_OK
    key_pools.remove("deepseek", None)
    assert key_pools.build("deepseek").size == 0
    code, _, err = run(box, "set", "DEEPSEEK_API_KEY", KEY, "--acknowledge-training")
    assert code == EXIT_OK, err
    assert [p.api_key for p in key_pools.build("deepseek")._profiles] == [KEY]


def test_a_sign_in_that_cannot_work_is_not_stored(box):
    code, _, err = run(box, "set", "NERVA_CODEX_IMAGE_OAUTH_TOKEN", KEY)
    assert code == EXIT_FAILED and "codex login" in err and KEY not in err and not box.store.exists()


def test_a_key_several_services_read_needs_the_owners_word_that_it_is_the_same(box):
    code, _, err = run(box, "set", "DASHSCOPE_API_KEY", KEY)
    assert code == EXIT_FAILED and "--same-key" in err and not box.store.exists()
    assert run(box, "set", "DASHSCOPE_API_KEY", KEY, "--same-key")[0] == EXIT_OK


def test_a_channel_setting_is_kept_where_the_channels_panel_reads_it(box):
    code, out, err = run(box, "set", "TELEGRAM_ALLOWED_USER_IDS", "12, 34")
    assert code == EXIT_OK, err
    assert channel_config.stored_plain() == {"TELEGRAM_ALLOWED_USER_IDS": "12,34"} and "restart the hub" in out
    code, _, err = run(box, "set", "TELEGRAM_BOT_TOKEN", KEY, environ={"JARVIS_CHANNEL_PAIRING": "0"})
    assert code == EXIT_OK, err                              # the allow-list stored above guards the door
    assert run(box, "unset", "TELEGRAM_ALLOWED_USER_IDS", environ={"JARVIS_CHANNEL_PAIRING": "0"})[0] == EXIT_FAILED
    assert channel_config.stored_plain() == {"TELEGRAM_ALLOWED_USER_IDS": "12,34"}


def test_a_profile_writes_its_own_files_only(box):
    root = box.data / "profiles" / "lab"
    environ = {"JARVIS_PROFILE": "lab"}
    code, out, err = run(box, "set", "NERVA_PORT", "9000", environ=environ)
    assert code == EXIT_OK, err
    target = env_provenance.profile_env_file({**box.environ, **environ})
    assert target != box.env and target.is_file() and not box.env.exists(), root
    assert env_provenance.hub_value("JARVIS_PORT", {**box.environ, **environ}) == "9000"


def test_two_writers_at_once_keep_both_lines(box):
    box.env.write_text("KEEP=1\n", encoding="utf-8")
    pairs = [("NERVA_PORT", "9000"), ("NERVA_LOG_LEVEL", "debug"), ("NERVA_LSP_TIMEOUT_SECONDS", "3"),
             ("NERVA_SHUTDOWN_TIMEOUT", "20")]
    codes = []
    threads = [threading.Thread(target=lambda p=p: codes.append(run(box, "set", *p)[0])) for p in pairs]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert codes == [EXIT_OK] * 4
    assert sorted(box.env.read_text(encoding="utf-8").split()) == sorted(["KEEP=1", *(f"{n}={v}" for n, v in pairs)])


def test_a_write_that_fails_leaves_the_file_as_it_was(box, monkeypatch):
    box.env.write_text("NERVA_PORT=8080\n", encoding="utf-8")

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", full)
    code, _, err = run(box, "set", "NERVA_PORT", "9000")
    assert code == EXIT_FAILED and "not changed" in err
    assert box.env.read_text(encoding="utf-8") == "NERVA_PORT=8080\n"
    assert [p.name for p in box.home.iterdir()] == [".env"]


@posix_fifo
def test_a_linked_or_piped_env_file_is_not_rewritten(box):
    real = box.tmp / "elsewhere.env"
    real.write_text("NERVA_PORT=8080\n", encoding="utf-8")
    box.env.symlink_to(real)
    code, _, err = run(box, "set", "NERVA_PORT", "9000")
    assert code == EXIT_FAILED and "link" in err and real.read_text(encoding="utf-8") == "NERVA_PORT=8080\n"
    box.env.unlink()
    os.mkfifo(box.env)
    code, _, err = run(box, "set", "NERVA_PORT", "9000")
    assert code == EXIT_FAILED and "pipe" in err


def test_a_setting_that_only_a_start_reads_says_so(box):
    for name, value in (("plugins.weather", "on"), ("system.log_to_file", "on"), ("security.sandbox_memory", "300"),
                        ("plugins.notion_database_id", "abc"), ("memory.max_turns", "50")):
        code, out, err = run(box, "set", name, value)
        assert code == EXIT_OK and "restart the hub" in out, (name, out, err)
    for name, value in (("llm.tool_loop_max_iterations", "9"), ("autonomy.interrupt_budget", "3"),
                        ("general.wake_words", "nerva"),          # H602
                        ("plugins.weather", "off")):          # H672: off does not wait for the restart
        code, out, _ = run(box, "set", name, value)
        assert code == EXIT_OK and "within 30 s" in out, (name, out)


# ── the running hub ──────────────────────────────────────────────────────────────

class FakeRouter:
    def __init__(self):
        self.detects = 0
        self.gemini_api_key = ""

    async def detect(self):
        self.detects += 1


@pytest.fixture
def hub(box, monkeypatch):
    from agents.core.routers import admin, integrations_setup, owner_config

    monkeypatch.setattr(web.app, "dependency_overrides", {})
    monkeypatch.setattr(web, "_admin_configured", lambda: True)
    monkeypatch.setattr(web, "_admin_credential_ok", lambda token: token == ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web, "USER_TOKEN", USER)
    monkeypatch.setenv("JARVIS_USER_TOKEN", USER)
    box.audit, box.router = FakeAudit(), FakeRouter()
    orch = SimpleNamespace(audit=box.audit, llm_router=box.router, plugins={})
    for module in (admin, integrations_setup, owner_config):
        monkeypatch.setattr(module, "get_orch", lambda: orch)
    owner_config.core.reset_for_tests()
    box.client = TestClient(web.app)
    yield box
    owner_config.core.reset_for_tests()


def put(hub, name, value, **flags):
    return hub.client.put("/api/admin/config/value", json={"name": name, "value": value, **flags}, headers=ADMIN)


def test_the_hud_writes_through_the_same_path_and_the_value_is_in_effect_at_once(hub):
    from agents.core.env_config import env_int

    reply = put(hub, "NERVA_LSP_TIMEOUT_SECONDS", "3")
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["restart_required"] is False and body["stored_in"] == "the data-home .env"
    assert env_int("JARVIS_LSP_TIMEOUT_SECONDS", 5) == 3
    assert hub.env.read_text(encoding="utf-8") == "NERVA_LSP_TIMEOUT_SECONDS=3\n"
    body = put(hub, "NERVA_PORT", 9000).json()
    assert body["restart_required"] is True and "restart" in body["applies"]
    names = hub.client.get("/api/admin/config/names", headers=ADMIN).json()
    assert names["pending_restart"] == ["NERVA_PORT"]
    # the next hub reads the file itself: nothing the write placed is handed on as its own
    assert "JARVIS_PORT" not in env_provenance.successor_environ(os.environ)
    # and a value the hub placed is still the owner's to change and to take out
    assert put(hub, "NERVA_PORT", 9001).status_code == 200
    gone = hub.client.post("/api/admin/config/unset", json={"name": "NERVA_LSP_TIMEOUT_SECONDS"}, headers=ADMIN)
    assert gone.status_code == 200 and env_int("JARVIS_LSP_TIMEOUT_SECONDS", 5) == 5


def waiting(hub):
    return hub.client.get("/api/admin/config/names", headers=ADMIN).json()["pending_restart"]


def unset(hub, name):
    reply = hub.client.post("/api/admin/config/unset", json={"name": name}, headers=ADMIN)
    assert reply.status_code == 200, reply.text


def test_a_value_put_back_as_it_was_at_start_no_longer_waits_for_a_restart(hub):
    assert put(hub, "NERVA_PORT", 9000).status_code == 200 and waiting(hub) == ["NERVA_PORT"]
    assert put(hub, "NERVA_PORT", 9001).status_code == 200 and waiting(hub) == ["NERVA_PORT"]
    unset(hub, "NERVA_PORT")
    assert waiting(hub) == []
    assert put(hub, "NERVA_PORT", 9001).status_code == 200 and waiting(hub) == ["NERVA_PORT"]     # and once more
    unset(hub, "NERVA_PORT")
    # a bot's allow-list lives in a store, not in a file
    assert put(hub, "TELEGRAM_ALLOWED_USER_IDS", "42").status_code == 200
    listed = waiting(hub)
    unset(hub, "TELEGRAM_ALLOWED_USER_IDS")
    assert waiting(hub) == [] and len(listed) <= 1


def test_a_value_the_hub_started_with_is_the_one_it_is_compared_with(hub):
    hub.env.write_text("NERVA_PORT=8080\n", encoding="utf-8")
    env_provenance.refresh_names(["JARVIS_PORT"])                       # what the start loads
    assert put(hub, "NERVA_PORT", 9000).status_code == 200 and waiting(hub) == ["NERVA_PORT"]
    unset(hub, "NERVA_PORT")
    assert waiting(hub) == ["NERVA_PORT"]                               # the hub still listens at 8080
    assert put(hub, "NERVA_PORT", 8080).status_code == 200 and waiting(hub) == []
    # the same for a file edited by hand, then read again
    for port, listed in ((9000, ["NERVA_PORT"]), (9001, ["NERVA_PORT"]), (8080, [])):
        hub.env.write_text(f"NERVA_PORT={port}\n", encoding="utf-8")
        reply = hub.client.post("/api/admin/config/reload", json={}, headers=ADMIN)
        assert reply.status_code == 200, reply.text
        assert waiting(hub) == listed, port


def test_a_value_a_hand_edit_wrote_and_the_page_then_saved_waits_until_it_is_back(hub):
    hub.env.write_text("NERVA_PORT=8080\n", encoding="utf-8")
    env_provenance.refresh_names(["JARVIS_PORT"])
    hub.env.write_text("NERVA_PORT=9000\n", encoding="utf-8")           # by hand, unseen by the running hub
    assert put(hub, "NERVA_PORT", 9000).status_code == 200 and waiting(hub) == ["NERVA_PORT"]
    assert put(hub, "NERVA_PORT", 8080).status_code == 200 and waiting(hub) == []


@pytest.mark.parametrize("argv,after", [
    (("set", "NERVA_PORT", "9000"), "NERVA_PORT=9000\n# Zażółć\n"), (("unset", "NERVA_PORT"), "# Zażółć\n"),
    (("set", "NERVA_LOG_LEVEL", "debug"), "NERVA_PORT=8080\n# Zażółć\nNERVA_LOG_LEVEL=debug\n")])
def test_a_file_that_starts_with_a_byte_order_mark_is_edited_and_keeps_it(box, argv, after):
    box.env.write_bytes("\ufeffNERVA_PORT=8080\n# Zażółć\n".encode())
    code, _out, err = run(box, *argv)
    assert code == EXIT_OK, err
    assert box.env.read_bytes() == ("\ufeff" + after).encode()


def test_a_key_set_in_the_hud_is_stored_encrypted_and_used_without_a_restart(hub):
    reply = put(hub, "GEMINI_API_KEY", KEY)
    assert reply.status_code == 409 and reply.json()["needs"] == ["acknowledge_training"]
    assert "GEMINI_API_KEY" not in os.environ
    reply = put(hub, "GEMINI_API_KEY", KEY, acknowledge_training=True)
    assert reply.status_code == 200 and reply.json()["restart_required"] is False, reply.text
    assert os.environ["GEMINI_API_KEY"] == KEY and hub.router.detects == 1 and hub.router.gemini_api_key == KEY
    assert KEY not in reply.text and KEY not in repr(hub.audit.rows) and not hub.env.exists()
    assert any(action == "model_training_consent" for action, _ in hub.audit.rows)
    assert put(hub, "SPOTIFY_REFRESH_TOKEN", KEY).json()["restart_required"] is True


def test_an_account_app_set_by_name_is_the_one_the_next_sign_in_uses(hub, monkeypatch):
    from agents.core.plugins import oauth

    monkeypatch.setattr(oauth, "GOOGLE_CLIENT_ID", "")
    body = put(hub, "GOOGLE_CLIENT_ID", "h268-app-id").json()
    assert body["restart_required"] is False and body["stored_in"] == "the encrypted key store"
    assert oauth.GOOGLE_CLIENT_ID == "h268-app-id"
    assert integration_keys.owners("GOOGLE_CLIENT_ID") == ["app.google"]          # the panel's own claim on it
    assert hub.client.post("/api/admin/config/unset", json={"name": "GOOGLE_CLIENT_ID"},
                           headers=ADMIN).json()["changed"] is True
    assert oauth.GOOGLE_CLIENT_ID == ""


def test_a_consent_that_cannot_be_recorded_sets_no_key(hub, monkeypatch):
    def full(_event):
        raise OSError("audit log full")

    monkeypatch.setattr(hub.audit, "log", full)
    reply = put(hub, "GEMINI_API_KEY", KEY, acknowledge_training=True)
    assert reply.status_code == 503 and reply.json()["error"] == "consent_not_recorded"
    assert "GEMINI_API_KEY" not in os.environ and not hub.store.exists()


def test_a_channel_value_set_here_is_not_handed_to_the_next_start_as_the_owners_own(hub):
    """A self-restart passes this process's environment on. A value the hub placed in it
    would come back as the process environment's, and could never be changed here again."""
    assert put(hub, "TELEGRAM_ALLOWED_USER_IDS", "12").status_code == 200
    assert os.environ["TELEGRAM_ALLOWED_USER_IDS"] == "12"
    assert "TELEGRAM_ALLOWED_USER_IDS" not in env_provenance.successor_environ(os.environ)
    assert put(hub, "TELEGRAM_ALLOWED_USER_IDS", "12,34").status_code == 200


def test_a_setting_goes_through_the_settings_checks_and_reports_the_restart(hub):
    body = put(hub, "plugins.weather", False).json()
    assert body["restart_required"] is True and settings_db.get_value("plugins", "weather") is False
    body = put(hub, "llm.tool_loop_max_iterations", 9).json()
    assert body["restart_required"] is False and "30 s" in body["applies"]
    assert put(hub, "llm.tool_loop_max_iterations", "many").status_code == 422
    assert put(hub, "llm.no_such_setting", 1).status_code == 404
    # the settings screen's own save says it as well
    reply = hub.client.put("/api/admin/settings/plugins", json={"values": {"news": False}}, headers=ADMIN).json()
    assert reply["restart_required"] == ["plugins.news"]
    reply = hub.client.put("/api/admin/settings/llm", json={"values": {"tool_loop_max_iterations": 8}}, headers=ADMIN)
    assert "restart_required" not in reply.json()
    names = hub.client.get("/api/admin/config/names", headers=ADMIN).json()
    assert names["pending_restart"] == ["plugins.news", "plugins.weather"]


def test_every_way_to_write_settings_names_what_waits_for_a_restart(hub):
    def post(path, body):
        reply = hub.client.post(f"/api/admin/settings/{path}", json=body, headers=ADMIN)
        assert reply.status_code == 200, reply.text
        return reply.json().get("restart_required")

    doc = {"settings": {"plugins": {"weather": False}, "llm": {"tool_loop_max_iterations": 7}}}
    assert post("import", doc) == ["plugins.weather"]
    assert post("plugins/reset", {}) == ["plugins.weather"]
    assert post("undo", {}) == ["plugins.weather"]
    assert post("reseed", {}) == ["plugins.weather"]


def test_the_hub_refuses_an_undeclared_name_and_a_guarded_one_with_the_reason(hub):
    reply = put(hub, "NERVA_PROT", "9000")
    assert reply.status_code == 404 and reply.json()["error"] == "undeclared"
    assert reply.json()["did_you_mean"] == "NERVA_PORT"
    reply = put(hub, "NERVA_HARDENED", "0")
    assert reply.status_code == 409 and reply.json()["error"] == "not_editable"
    assert "JARVIS_HARDENED" not in os.environ and not hub.env.exists()


def test_only_the_owner_on_this_origin_reaches_it_and_a_bad_body_is_never_echoed(hub):
    body = {"name": "EXA_API_KEY", "value": KEY}
    for method, path in (("PUT", "value"), ("POST", "unset"), ("POST", "reload")):
        reply = hub.client.request(method, f"/api/admin/config/{path}", json=body, headers={"X-User-Token": USER})
        assert reply.status_code in (401, 403), path
        reply = hub.client.request(method, f"/api/admin/config/{path}", json=body,
                                   headers={**ADMIN, "Sec-Fetch-Site": "cross-site"})
        assert reply.status_code == 403, path
    for path in ("names",):
        assert hub.client.get(f"/api/admin/config/{path}", headers={"X-User-Token": USER}).status_code in (401, 403)
    reply = hub.client.put("/api/admin/config/value", json={**body, "extra": 1}, headers=ADMIN)
    assert reply.status_code == 422 and KEY not in reply.text
    reply = put(hub, "EXA_API_KEY", KEY + "\nX=1")
    assert reply.status_code == 422 and KEY not in reply.text
    assert not hub.store.exists()


def test_values_written_outside_the_running_hub_are_reloaded_and_counted(hub):
    from agents.core.env_config import env_str

    put(hub, "NERVA_LSP_TIMEOUT_SECONDS", "3")
    hub.env.write_text("SEARXNG_URL=http://searx.lan:8888\nNERVA_HARDENED=0\nNERVA_CHANNEL_PAIRING=0\n", encoding="utf-8")
    assert run(hub, "set", "EXA_API_KEY", KEY)[0] == EXIT_OK      # the terminal, beside the running hub
    integration_keys.reset_for_tests()                            # that was another process
    assert "EXA_API_KEY" not in os.environ
    reply = hub.client.post("/api/admin/config/reload", json={}, headers=ADMIN)
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["changed"] == ["EXA_API_KEY", "SEARXNG_URL"] and body["removed"] == ["NERVA_LSP_TIMEOUT_SECONDS"]
    assert body["count"] == 3
    assert os.environ["EXA_API_KEY"] == KEY and env_str("SEARXNG_URL") == "http://searx.lan:8888"
    assert "JARVIS_LSP_TIMEOUT_SECONDS" not in os.environ
    # the hub's own security switches are never moved in a running hub: they are named
    assert "JARVIS_HARDENED" not in os.environ and "JARVIS_CHANNEL_PAIRING" not in os.environ
    assert set(body["needs_restart"]) >= {"NERVA_HARDENED", "NERVA_CHANNEL_PAIRING", "SEARXNG_URL"}
    assert KEY not in reply.text
    run(hub, "unset", "EXA_API_KEY")
    os.environ["EXA_API_KEY"] = KEY
    integration_keys._PLACED["EXA_API_KEY"] = integration_keys._digest(KEY)
    body = hub.client.post("/api/admin/config/reload", json={}, headers=ADMIN).json()
    assert body["removed"] == ["EXA_API_KEY"] and "EXA_API_KEY" not in os.environ
    body = hub.client.post("/api/admin/config/reload", json={}, headers=ADMIN).json()
    assert body["count"] == 0 and {"SEARXNG_URL", "NERVA_HARDENED"} <= set(body["needs_restart"])   # still waiting
    hub.env.write_text("SEARXNG_URL=http://searx.lan:8888\n", encoding="utf-8")                      # put back
    body = hub.client.post("/api/admin/config/reload", json={}, headers=ADMIN).json()
    assert body["needs_restart"] == ["SEARXNG_URL"]


def test_the_terminal_has_the_running_hub_reload_and_says_what_waits(hub):
    hub.env.write_text("NERVA_PORT=9000\nNERVA_LSP_TIMEOUT_SECONDS=4\n", encoding="utf-8")
    remote = SimpleNamespace(post=lambda path, body: hub.client.post(path, json=body, headers=ADMIN).json())
    out = io.StringIO()
    ctx = Context(environ=dict(hub.environ), out=out, err=io.StringIO(), client_factory=lambda env: remote)
    assert main(["config", "reload"], context=ctx) == EXIT_OK
    assert "2 value(s) reloaded" in out.getvalue() and "restart the hub to apply: NERVA_PORT" in out.getvalue()
    assert os.environ["JARVIS_LSP_TIMEOUT_SECONDS"] == "4"


def test_what_is_built_once_from_its_value_is_not_called_in_effect(hub, monkeypatch):
    """Each of these is read when its owner object is built, and that object lives as long as the hub."""
    from agents.core import owner_config
    from agents.core.routers import voice
    from agents.core.voice.stt import STTEngine

    monkeypatch.setitem(sys.modules, "core.voice.stt", sys.modules[STTEngine.__module__])
    monkeypatch.setattr(STTEngine, "_init_model", lambda self: None)
    monkeypatch.setattr(voice, "_STT_ENGINE", None)
    monkeypatch.setenv("JARVIS_STT_BEAM_SIZE", "x")
    monkeypatch.delenv("JARVIS_STT_BEAM_SIZE")
    assert voice._stt_engine().beam_size == 1
    body = put(hub, "NERVA_STT_BEAM_SIZE", "3").json()
    assert voice._stt_engine().beam_size == 1 and body["restart_required"] is True
    for name, value in (("voice.stt_model_size", "small"), ("autonomy.max_subagent_spawns_per_boot", 9),
                        ("ambient.quiet_hours_start", 21), ("ambient.quiet_hours_end", 6)):
        assert put(hub, name, value).json()["restart_required"] is True, name
    assert owner_config.setting_applies("mcp", "servers") == owner_config.RESTART
    assert owner_config.resolve("NERVA_MEDIA_PRESENCE_ROOM").applies == owner_config.RESTART


def test_a_number_the_reader_would_ignore_is_refused(box, monkeypatch):
    from agents.core.codeintel.lsp.manager import LspManager

    monkeypatch.setenv("JARVIS_LSP_IDLE_SECONDS", "29")
    assert LspManager().idle_seconds != 29                         # below its floor the default is used
    code, _, err = run(box, "set", "NERVA_LSP_IDLE_SECONDS", "29")
    assert code == EXIT_FAILED and "from 30" in err


@posix_fifo
def test_a_reload_keeps_what_the_start_took_from_a_file_it_cannot_look_into(hub, monkeypatch):
    """The hub's load follows a link; no view does. Its lines must not read as taken out."""
    from agents.core import env_alias

    monkeypatch.setenv(env_alias.MARKER, "")
    monkeypatch.delenv(env_alias.MARKER)
    real = hub.tmp / "elsewhere.env"
    lines = f"EXA_API_KEY={KEY}\nSEARXNG_URL=http://searx.lan\nNERVA_CHANNEL_PAIRING=1\n"
    real.write_text(lines, encoding="utf-8")
    hub.env.symlink_to(real)
    env_provenance.load_layered_env(env_provenance.REPO_ENV_FILE, hub.env)
    assert os.environ["EXA_API_KEY"] == KEY
    body = hub.client.post("/api/admin/config/reload", json={}, headers=ADMIN).json()
    assert os.environ["EXA_API_KEY"] == KEY and os.environ["SEARXNG_URL"] == "http://searx.lan"
    assert (body["changed"], body["removed"], body["needs_restart"]) == ([], [], [])
    assert body["unread"] == ["the data-home .env"]
    hub.env.unlink()
    hub.env.write_bytes(lines.encode() + b"NOTE=caf\xe9\n")        # saved in another encoding, half way
    body = hub.client.post("/api/admin/config/reload", json={}, headers=ADMIN).json()
    assert body["removed"] == [] and body["unread"] == ["the data-home .env"] and os.environ["EXA_API_KEY"] == KEY


@posix_fifo
def test_a_linked_env_file_does_not_hold_a_stored_key_and_nothing_is_half_taken_out(box):
    repo, real = env_provenance.REPO_ENV_FILE, box.tmp / "elsewhere.env"
    real.write_text("NERVA_PORT=8080\n", encoding="utf-8")
    box.env.symlink_to(real)
    code, out, err = run(box, "set", "EXA_API_KEY", KEY)
    assert code == EXIT_OK and "the data-home .env is not looked into" in out, (out, err)
    assert "not looked into" in run(box, "effective")[1]
    code, out, err = run(box, "unset", "EXA_API_KEY")
    assert code == EXIT_OK and not stored("EXA_API_KEY") and "not looked into" in out, (out, err)
    repo.parent.mkdir()
    repo.write_text("NERVA_PORT=1\n", encoding="utf-8")
    code, _, err = run(box, "unset", "NERVA_PORT")
    assert code == EXIT_FAILED and "not changed" in err and repo.read_text(encoding="utf-8") == "NERVA_PORT=1\n"


def test_a_password_inside_an_address_is_not_shown(hub):
    hub.env.write_text("SEARXNG_URL=http://me:hunter2pw@searx.lan\n", encoding="utf-8")
    for path in ("names", "map"):
        text = hub.client.get(f"/api/admin/config/{path}", headers=ADMIN).text
        assert "SEARXNG_URL" in text and "hunter2pw" not in text, path
    for verb in (("effective",), ("effective", "--json")):
        assert "hunter2pw" not in run(hub, *verb)[1]


def test_a_secret_setting_is_piped_in_like_any_other_secret(box):
    code, out, err = run(box, "set", "plugins.twilio_auth_token", "-", inp=KEY + "\n")
    assert code == EXIT_OK and KEY not in out + err, err
    assert settings_db.get_value("plugins", "twilio_auth_token") == KEY


def test_the_hud_reads_a_typed_setting_as_the_terminal_does(hub):
    for name, typed, value in (("autonomy.owner_chat_id", "123456789", "123456789"),
                               ("display.memory_notifications", "on", "on"), ("plugins.weather", "off", False),
                               ("general.wake_words", "nerva, hub", ["nerva", "hub"]), ("llm.temperature", "0.5", 0.5),
                               ("llm.channel_tools", '{"telegram": ["web_*"]}', {"telegram": ["web_*"]})):
        reply = put(hub, name, typed)
        assert reply.status_code == 200, reply.text
        assert settings_db.get_value(*name.split(".")) == value, name
    reply = put(hub, "llm.temperature", KEY)
    assert reply.status_code == 422 and "takes a number" in reply.json()["detail"] and KEY not in reply.text


def test_a_retention_that_waits_for_approval_is_not_called_set(hub, monkeypatch):
    from agents.core.routers import admin

    async def ask(*_a, **_k):
        return {"pending": 7}

    monkeypatch.setattr(admin, "_request_retention_approval", ask)
    reply = put(hub, "retention.enabled", "on")
    body = reply.json()
    assert reply.status_code == 202 and body["changed"] is False and "Approvals" in body["applies"]
    assert settings_db.get_value("retention", "enabled") is False


def test_every_write_is_audited_by_name_without_the_secret(hub):
    put(hub, "EXA_API_KEY", KEY)
    put(hub, "NERVA_PORT", 9000)
    rows = [text for _, text in hub.audit.rows]
    assert any("EXA_API_KEY" in text for text in rows) and any("NERVA_PORT" in text for text in rows)
    assert KEY not in repr(rows)


def test_the_list_says_what_can_be_set_and_never_shows_a_secret(hub):
    put(hub, "EXA_API_KEY", KEY)
    rows = {row["name"]: row for row in hub.client.get("/api/admin/config/names", headers=ADMIN).json()["names"]}
    assert rows["EXA_API_KEY"]["set"] is True and rows["EXA_API_KEY"]["secret"] is True
    assert KEY not in json.dumps(rows)
    assert rows["NERVA_LOG_LEVEL"]["choices"] and rows["NERVA_PORT"]["restart_required"] is True
    assert "NERVA_HARDENED" not in rows and "NERVA_ADMIN_TOKEN" not in rows


def test_no_name_offered_here_is_a_security_switch_a_location_or_a_hub_token():
    """The write list is closed: each plain variable is a declared one that no .env load
    leaves out, that is no credential and no path, and whose value is checked by its kind."""
    from agents.core import code_env, env_registry, owner_config

    for key in owner_config.ENV_KEYS:
        entry = env_registry.entries()[env_registry.canonical(key.name)]
        assert entry["type"] not in ("credential", "path"), key.name
        assert not env_provenance.masked(key.name), key.name
        assert key.name not in env_provenance.READ_BEFORE_LOAD | env_provenance.FROM_PROCESS_ONLY, key.name
        assert code_env.persistent_write_refusal(key.name) in (None, "hub_configuration"), key.name
    for name in integration_keys.OWNER_KEYS:
        assert code_env.persistent_write_refusal(name) is None and env_registry.is_known(name)
    assert not integration_keys.OWNER_KEYS.keys() & integrations_catalog.managed_keys()
