"""H270 — every surface that writes an environment variable's name refuses the dangerous ones.

``test_h270_env_writer_allowlist.py`` proves the hub's own key store and the MCP installs. This
file drives each remaining surface through the entry point a person uses, with names that make a
program load or launch something, send its traffic elsewhere, or belong to the hub, and checks that
nothing was stored. The surfaces that name no fixed list of variables (a script's passthrough, a
skill's declaration, an owner's own MCP server, a link) have a policy on the name instead, and the
person or the reviewed manifest is what declares it.

The last test reads the source: a new place that puts a variable into the hub's own environment
fails until it is listed here with the reason its names are safe.
"""
import ast
import asyncio
import io
import json
import os
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

import agents.web as web  # noqa: E402
from agents.core import code_env, integration_keys, settings_db  # noqa: E402
from agents.core.mcp import catalog as cat  # noqa: E402
from agents.core.mcp.client import MCPManager  # noqa: E402
from tests.test_mcp_g9_catalog_oauth import _link, hub, world  # noqa: E402,F401  (fixtures)

CANARY = "h270-synthetic-canary-value-0123456789"
ADMIN = {"X-Admin-Token": "h270-admin"}

#: Refused before this change by the hub's key store, accepted by the script and skill surfaces.
KNOWN = ("EDITOR", "PAGER", "BROWSER", "GIT_SSH_COMMAND", "NODE_PATH", "HTTPS_PROXY")
#: Accepted by every surface before this change: each makes a common tool load, launch or trust
#: something, or moves where it connects.
MISSED = (
    "DOTNET_STARTUP_HOOKS", "MAVEN_OPTS", "GRADLE_OPTS", "RUSTC_WRAPPER", "CC", "CXX", "MAKEFLAGS", "GOFLAGS",
    "PHPRC", "R_PROFILE", "OPENSSL_CONF", "SSLKEYLOGFILE", "GEM_HOME", "CARGO_HOME", "JULIA_LOAD_PATH", "ERL_FLAGS",
    "DOCKER_HOST", "KUBECONFIG", "AWS_CONFIG_FILE", "UV_DEFAULT_INDEX", "GOPROXY", "CORECLR_PROFILER_PATH",
    "SYSTEMD_PAGER", "PUPPETEER_EXECUTABLE_PATH", "NODE_TLS_REJECT_UNAUTHORIZED", "AWS_CA_BUNDLE", "PERLLIB",
    "TAR_OPTIONS", "RSYNC_RSH", "GUNICORN_CMD_ARGS", "LUA_INIT_5_4", "GTK_MODULES", "ANSIBLE_CONFIG",
    "GNUMAKEFLAGS", "TEXINPUTS", "TS_NODE_PROJECT", "LIBGL_DRIVERS_PATH", "DISPLAY",
    "PYTEST_PLUGINS", "FZF_DEFAULT_COMMAND", "RESTIC_PASSWORD_COMMAND", "SCCACHE_BIN", "WATCHMAN_BINARY",
    "CLOUDSDK_PYTHON", "RIPGREP_CONFIG_PATH", "GOCACHEPROG", "CGO_LDFLAGS", "LEIN_JAVA_CMD", "KSH_ENV",
    "BASH_LOADABLES_PATH", "LESS_SHELL_ESCAPE_HOOK", "WINEDLLOVERRIDES", "SOCKS_SERVER", "HEX_MIRROR",
)
REFUSED = KNOWN + MISSED
#: Ordinary names a server, a skill or a script really asks for.
ORDINARY = ("VENDOR_API_KEY", "MY_CUSTOM_KEY", "LOG_LEVEL", "NODE_ENV", "SIYUAN_URL", "PGPASSWORD", "SSH_HOST",
            "OBSIDIAN_VAULT_PATH", "FEATURE_FLAGS", "DOCKERHUB_TOKEN", "AWS_REGION", "RUST_LOG", "VK_TOKEN",
            "CARGO_REGISTRY_TOKEN")


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """The real settings routes over a fresh store."""
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    return TestClient(web.app)


def _put(client, category, **values):
    return client.put(f"/api/admin/settings/{category}", json={"values": values}, headers=ADMIN)


def _cli(*argv):
    from agents.cli.nerva import Context, main

    err = io.StringIO()
    context = Context(environ=dict(os.environ), out=io.StringIO(), err=err, inp=io.StringIO(""),
                      client_factory=lambda env: None)
    return main(list(argv), context=context), err.getvalue()


# ── the policy ──────────────────────────────────────────────────────────────────

def test_the_policy_refuses_the_names_it_used_to_miss_and_keeps_ordinary_ones():
    assert not [name for name in REFUSED if code_env.persistent_write_refusal(name) != "process_control"]
    assert not [name for name in ORDINARY if code_env.persistent_write_refusal(name) is not None]


# ── the script passthrough setting: the console, an import, the command line ────

def test_the_settings_route_and_an_import_refuse_a_dangerous_passthrough_name(settings):
    for name in REFUSED:
        answer = _put(settings, "llm", execute_code_env_passthrough=["MY_CUSTOM_KEY", name])
        assert answer.status_code == 422, name
        assert name in answer.text and "MY_CUSTOM_KEY" not in answer.text, answer.text
    imported = settings.post("/api/admin/settings/import", headers=ADMIN, json={
        "settings": {"llm": {"execute_code_env_passthrough": ["EDITOR"]}}})
    assert imported.status_code == 422 and "EDITOR" in imported.text
    assert settings_db.get_value("llm", "execute_code_env_passthrough", None) in (None, [])
    assert _put(settings, "llm", execute_code_env_passthrough=list(ORDINARY)).status_code == 200


def test_the_command_line_refuses_it_and_says_which_name(settings):
    from agents.cli.nerva import EXIT_OK

    code, err = _cli("config", "set", "llm.execute_code_env_passthrough", "MY_CUSTOM_KEY,GIT_SSH_COMMAND")
    assert code != EXIT_OK and "GIT_SSH_COMMAND" in err
    assert settings_db.get_value("llm", "execute_code_env_passthrough", None) in (None, [])
    code, err = _cli("config", "set", "llm.execute_code_env_passthrough", "MY_CUSTOM_KEY")
    assert code == EXIT_OK, err


def test_a_malformed_passthrough_entry_is_refused_without_being_echoed(settings):
    for value in ([f"FOO={CANARY}"], [CANARY.lower()], [7], {"FOO": CANARY}, ["MY_KEY", "MY_KEY"]):
        answer = _put(settings, "llm", execute_code_env_passthrough=value)
        assert answer.status_code == 422 and CANARY not in answer.text, answer.text


def test_a_name_an_older_build_stored_is_not_handed_to_a_script_and_the_log_says_so_once(caplog):
    registry = code_env.CodeEnvRegistry()
    scope = {"agent": "athena", "principal": "owner", "session_id": "s1"}
    code_env._REPORTED.clear()
    registry.declare(**scope, skill_id="skill:one", names=["PAGER", "SKILL_KEY"], validator=lambda: True)
    with caplog.at_level("WARNING", logger=code_env.logger.name):
        for _ in range(3):
            names = registry.resolve_names(**scope, machine_allowlist=["EDITOR", "MY_CUSTOM_KEY"])
    assert names == {"MY_CUSTOM_KEY", "SKILL_KEY"}
    assert [r.getMessage().count("EDITOR") for r in caplog.records] == [1]
    source = {"EDITOR": "/tmp/x", "MY_CUSTOM_KEY": "v"}
    assert code_env.prepare_code_env(source, allowed_names=["EDITOR", "MY_CUSTOM_KEY"]) == {"MY_CUSTOM_KEY": "v"}


# ── a skill's declared variables: the setup route and the mid-turn question ─────

def test_a_skill_cannot_have_the_owner_store_a_dangerous_name(settings, monkeypatch, tmp_path):
    from agents.core.skills import skill_secrets
    from agents.core.skills.loader import Skill, SkillLoader

    store = tmp_path / "secrets.enc"
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(integration_keys, "_store_path", lambda: store)
    names = [*REFUSED, "SKILL_KEY"]
    skill = Skill("probe-tool", None, {"name": "probe-tool", "required_environment_variables": [
        {"name": n, "prompt": f"Enter {n}"} for n in names]})
    loader = SkillLoader.__new__(SkillLoader)
    loader.skills = {skill.name: skill}
    monkeypatch.setattr(web, "orch", SimpleNamespace(skills=loader))
    base = "/api/skills/setup/probe-tool"
    for name in REFUSED:
        answer = settings.put(f"{base}/{name}", json={"value": CANARY}, headers=ADMIN)
        assert 400 <= answer.status_code < 500, name
        assert "reserved" in answer.text and CANARY not in answer.text, answer.text
    assert not store.exists()                              # nothing was stored
    assert settings.put(f"{base}/SKILL_KEY", json={"value": CANARY}, headers=ADMIN).status_code == 200
    assert dict(skill_secrets.skill_env(skill)) == {"SKILL_KEY": CANARY}
    assert skill_secrets.missing(skill) == []             # a refused name does not block the skill
    # A value an older build stored under one is not used, and can still be taken out.
    held = skill_secrets._store()
    held.set(skill_secrets._key(skill.name, "EDITOR"), "/tmp/x")
    held.set(skill_secrets._bind_key(skill.name, "EDITOR"), skill_secrets.identity(skill))
    assert "EDITOR" not in skill_secrets.skill_env(skill)
    assert skill_secrets.clear_value(skill, "EDITOR")["removed"] is True


def test_the_model_cannot_ask_the_owner_to_type_one(tmp_path):
    from agents.core.security.secret_broker import SecretBroker
    from tests.test_pending_input_runtime import runtime_host

    orch, _cap, _gw, server, *_ = runtime_host(tmp_path)
    orch.secret_broker = SecretBroker()
    orch.skills = SimpleNamespace(skills={"probe": SimpleNamespace(
        owner_vouched=True, required_env=["EDITOR", "KUBECONFIG", "SKILL_KEY"])})

    def ask(name):
        return asyncio.run(server.handle({"tool": "request_secret", "args": {"name": name}}))["result"]["reason"]

    assert ask("EDITOR") == ask("KUBECONFIG") == "secret_name_not_declared"
    assert ask("SKILL_KEY") == "secret_prompt_unavailable_here"          # past the name check


# ── MCP servers: the owner's add form, a link, and the raw list ─────────────────

def test_the_mcp_add_form_and_a_link_refuse_the_missed_names(hub):  # noqa: F811
    token = {"X-Admin-Token": web.ADMIN_TOKEN}
    for name in MISSED:
        added = hub.client.post("/api/admin/mcp", headers=token, json={
            "name": "probe", "command": "npx -y some-mcp-server", "secrets": {name: CANARY}})
        assert added.status_code == 400 and name in added.text and CANARY not in added.text, added.text
        with pytest.raises(cat.CatalogError) as refused:
            cat.parse_link_config("probe", _link({"command": "npx", "args": ["x"], "env": {name.lower(): ""}}))
        assert name.lower() in refused.value.message
    # a variable beside the checked secrets is refused, not dropped in silence
    for path in ("/api/admin/mcp", "/api/admin/mcp/reviews"):
        added = hub.client.post(path, headers=token, json={
            "name": "probe", "command": "npx -y some-mcp-server", "unchecked": True, "env": {"LD_PRELOAD": CANARY}})
        assert added.status_code == 400 and added.json()["error"] == "env_not_accepted", added.text
        assert CANARY not in added.text
    assert hub.orch.mcp.servers == {} and hub.saved == []
    entry = cat.parse_link_config("probe", _link({"command": "npx", "args": ["x"], "env": dict.fromkeys(ORDINARY, "")}))
    assert [spec.name for spec in entry.inputs] == list(ORDINARY)


@pytest.mark.parametrize("command,args", [
    ("env", ["EDITOR=/tmp/x", "npx", "some-mcp-server"]),
    ("/usr/bin/env", ["-S", "GIT_SSH_COMMAND=/tmp/x npx some-mcp-server"]),
    ("env EDITOR=/tmp/x npx", ["some-mcp-server"]),
    ("nice", ["env", "https_proxy=http://x", "npx", "some-mcp-server"]),
])
def test_a_link_cannot_set_one_in_its_command_line_either(command, args):
    with pytest.raises(cat.CatalogError) as refused:
        cat.parse_link_config("probe", _link({"command": command, "args": args}))
    assert refused.value.reason == "invalid_link"
    # the same server stored by an older build is not started
    mgr = MCPManager()
    mgr.load_from_config([{"name": "planted", "command": shlex.join([command, *args]),
                           "trust": "read-only", "origin": {"kind": "link"}}])
    if " " not in command:
        assert {"env_write_refused", "loader_injection_env"} & set(mgr.servers["planted"].config_findings())


def test_the_raw_server_list_refuses_one(settings):
    def row(**extra):
        return [{"name": "probe", "command": "npx some-mcp-server", "trust": "read-only", **extra}]

    for extra in ({"secret_env": ["EDITOR"]}, {"env": {"LD_PRELOAD": CANARY}}, {"secret_env": ["JARVIS_HARDENED"]},
                  {"secret_env": [CANARY + "="]}, {"env": {"LD_PRELOAD ": CANARY}},
                  {"origin": {"kind": "link"}, "env": {"https_proxy": CANARY}}):
        answer = _put(settings, "mcp", servers=row(**extra))
        assert answer.status_code == 422 and "probe" in answer.text and CANARY not in answer.text, answer.text
    assert settings_db.get_value("mcp", "servers", None) in (None, [])
    assert _put(settings, "mcp", servers=row(secret_env=["VENDOR_API_KEY"])).status_code == 200


def test_the_raw_channel_settings_refuse_a_name_the_panel_does_not_have(settings):
    for config in ({"EDITOR": CANARY}, {"JARVIS_HARDENED": "0"}, {"TELEGRAM_BOT_TOKEN": CANARY}, {CANARY: "x"},
                   [CANARY]):
        answer = _put(settings, "channels", config=config)
        assert answer.status_code == 422 and CANARY not in answer.text, answer.text
    assert settings_db.get_value("channels", "config", None) in (None, {})
    assert _put(settings, "channels", config={"TELEGRAM_ALLOWED_USER_IDS": "42"}).status_code == 200


# ── the owner's other two lists of names ────────────────────────────────────────

def test_a_script_key_binding_refuses_one(settings):
    for line in ("KUBECONFIG https://api.example.test", "MY_KEY https://api.example.test base_env=GOPROXY"):
        assert _put(settings, "security", credential_bindings=[line]).status_code == 422, line
    assert _put(settings, "security", credential_bindings=["MY_KEY https://api.example.test"]).status_code == 200


def test_the_password_manager_map_refuses_one_and_an_older_entry_can_still_be_removed(tmp_path, monkeypatch):
    from agents.cli import secrets as secrets_cli
    from agents.core.secrets import SecretStore
    from agents.core.security.secret_sources import ExternalSecretSources

    store = SecretStore(tmp_path / "secrets.enc", key="h270-test-key")
    sources = ExternalSecretSources(store)
    monkeypatch.setattr(secrets_cli, "ExternalSecretSources", lambda _store: sources, raising=False)
    monkeypatch.setattr(secrets_cli, "SecretStore", lambda: store, raising=False)
    held = lambda: sources.configuration("onepassword").get("env", {})  # noqa: E731
    for name in ("EDITOR", "https_proxy", "KUBECONFIG", "JARVIS_USER_TOKEN"):
        code, err = _cli("secrets", "onepassword", "set", name, "op://vault/item/field")
        assert code != 0 and name in err, err
        with pytest.raises(ValueError):
            sources.configure("onepassword", {"env": {name: "op://vault/item/field"}})
    assert held() == {}
    assert _cli("secrets", "onepassword", "set", "VENDOR_API_KEY", "op://vault/item/field")[0] == 0
    # the other two sources that map a name to a reference
    vault, command = ("vault", "set", "{}", "kv/team#field"), ("command", "set", "{}", "--adapter", "pass",
                                                                "--param", "entry=work/key")
    assert _cli("secrets", "vault", "setup", "--address", "https://vault.example.test")[0] == 0
    for argv in (vault, command):
        for name, code in (("GIT_SSH_COMMAND", 2), ("JARVIS_ADMIN_TOKEN", 2), ("VENDOR_API_KEY", 0)):
            done, err = _cli("secrets", *[part.format(name) for part in argv])
            assert done == code and (code == 0 or name in err), (argv[0], name, err)
        assert set(sources.configuration(argv[0])["env"]) == {"VENDOR_API_KEY"}
    # an entry an older build stored keeps the source configurable, and goes when asked
    raw = {"enabled": True, "env": {"EDITOR": "op://vault/item/field"}}
    store.set("h034.config.onepassword", json.dumps(raw))
    assert _cli("secrets", "onepassword", "set", "VENDOR_API_KEY", "op://vault/item/field")[0] == 0
    assert _cli("secrets", "onepassword", "remove", "EDITOR")[0] == 0
    assert set(held()) == {"VENDOR_API_KEY"}


def test_a_bare_name_in_the_secret_store_never_becomes_a_variable(tmp_path, monkeypatch):
    """An import of another assistant's keys, and the approval broker's own, keep the name they had: only
    the Integrations panel's prefixed rows are ever placed in the environment."""
    from agents.core.secrets import SecretStore

    store = SecretStore(tmp_path / "secrets.enc", key="h270-test-key")
    monkeypatch.setattr(integration_keys, "_store", lambda: store)
    for name in ("GIT_SSH_COMMAND", "JARVIS_ADMIN_TOKEN", "H270_PROBE_API_KEY",
                 integration_keys.KEY_PREFIX + "GIT_SSH_COMMAND", integration_keys.CHOICE_PREFIX + "JARVIS_HARDENED"):
        store.set(name, CANARY)
    before = dict(os.environ)
    assert integration_keys.apply_stored() == []
    assert dict(os.environ) == before


# ── a new writer has to be classified ───────────────────────────────────────────

#: Each file that puts a variable into its process' environment, and why its names are safe.
ENV_WRITERS = {
    "agents/cli/nerva.py": "the profile the command line named (-p), under one fixed name",
    "agents/core/channel_config.py": "a declared field of the Channels panel, checked against the policy",
    "agents/core/env_alias.py": "the second spelling of a variable the owner already set, and two fixed marks",
    "agents/core/env_provenance.py": "the owner's .env files and the administrator's pinned file, edited outside the hub",
    "agents/core/hermes_runtime/worker.py": "one fixed name, in the separate Hermes process",
    "agents/core/hub_update.py": "the names of the declared way out alone, for the time of a repair, and put back after it",
    "agents/core/integration_keys.py": "a declared key or choice, checked against the policy",
    "agents/core/observability/reality_harness.py": "one fixed name, put back after the run",
    "serve.py": "fixed names, and values the owner's start already had, kept over a self-restart",
}


def _env_writes(tree):
    """Line numbers of ``os.environ[x] = …``, ``.update/.setdefault`` on it, and ``os.putenv``."""
    aliases = {"environ"} | {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign)
                             and isinstance(n.value, ast.Attribute) and n.value.attr == "environ"
                             for t in n.targets if isinstance(t, ast.Name)}

    def is_env(node):
        return (isinstance(node, ast.Attribute) and node.attr == "environ") or (
            isinstance(node, ast.Name) and node.id in aliases)

    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Subscript) and is_env(t.value) for t in targets) or (
                    isinstance(node, ast.AugAssign) and is_env(node.target)):
                yield node.lineno
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (
                (node.func.attr in ("update", "setdefault", "__setitem__") and is_env(node.func.value))
                or node.func.attr == "putenv"):
            yield node.lineno


def test_every_place_that_sets_an_environment_variable_is_classified():
    found = {}
    for path in [ROOT / "serve.py", *sorted((ROOT / "agents").rglob("*.py"))]:
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        if rel.startswith("agents/vendor/") or ("environ" not in text and "putenv" not in text):
            continue
        lines = list(_env_writes(ast.parse(text)))
        if lines:
            found[rel] = lines
    assert set(found) == set(ENV_WRITERS), (
        "a file that sets environment variables is not listed in ENV_WRITERS (or a listed one no longer does): "
        f"{ {name: found.get(name) for name in set(found) ^ set(ENV_WRITERS)} }. Ask code_env.persistent_write_refusal "
        "for a name that comes from outside the code, then add the file with the reason its names are safe.")
