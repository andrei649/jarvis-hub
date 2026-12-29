"""H499 — one denylist for every settings surface that persists an environment value.

Hermes refuses a fixed set of variable names at the one place a value is written to its
``.env`` file (``_ENV_VAR_NAME_DENYLIST``): the writer raises ``ValueError`` naming the
variable, and a value set outside it (the shell, a hand-edited file) keeps working. Nerva
has no ``.env`` editor. What a settings screen can persist into the hub's own process
environment goes through ``integration_keys`` (the Integrations panel's keys and choices and
the Channels panel's secrets: stored encrypted, placed in ``os.environ`` at once and again
at every start) and ``channel_config`` (the Channels panel's plain settings: stored in the
settings database, placed at start). Every process the hub starts afterwards inherits it.

Before H499 neither asked a shared list: ``integration_keys.set_key`` trusted whatever
allowlist its caller passed (built from provider profiles and catalog data, or none at all)
and ``set_choice`` took any name. The one list is now ``code_env.persistent_write_refusal``.
Owner side: every name the shipped panels write is still accepted, taking a value out is
never refused, and a value set outside the hub is left alone. Attacker side: a blocked name
is refused before anything is stored or placed, the refusal names the variable and never the
value, the HUD answers 409 before any consent is recorded, and a blocked entry already in a
store is not applied at start.
"""
import ast
import io
import logging
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

from agents.core import channel_config, code_env, integration_keys, integrations_catalog  # noqa: E402
from tests.test_g21_ops_surfaces import ADMIN as CHANNEL_ADMIN  # noqa: E402
from tests.test_g21_ops_surfaces import CBASE, chub  # noqa: E402,F401  (a fixture)
from tests.test_integrations_panel_routes import ADMIN, BASE, hub  # noqa: E402,F401  (a fixture)

CANARY = "h499-synthetic-canary-value-0123456789"

# One name per family the shared list covers: the loader, an interpreter's start-up, the
# program a tool launches, trust and traffic redirection, a package source, and the hub's
# own policy, credentials and locations under each of its prefixes.
BLOCKED = (
    "LD_PRELOAD", "DYLD_INSERT_LIBRARIES", "PYTHONPATH", "PYTHONSTARTUP", "NODE_OPTIONS", "NODE_PATH",
    "PATH", "SHELL", "EDITOR", "PAGER", "BROWSER", "GIT_SSH_COMMAND", "GIT_ASKPASS", "BASH_FUNC_PROBE",
    "SSL_CERT_FILE", "HTTPS_PROXY", "PIP_INDEX_URL", "NPM_CONFIG_REGISTRY",
    "JARVIS_HARDENED", "NERVA_ADMIN_TOKEN", "JARVIS_HOME", "NERVA_REQUIRE_SIGNED_SKILLS",
    "JARVIS_ACTION_KERNEL", "DEV_MODE", "HERMES_HOME", "HERMES_YOLO_MODE", "AUXILIARY_VISION_BASE_URL",
)
# Hermes Agent v2026.8.31, ``_ENV_VAR_NAME_DENYLIST`` (hermes_cli/config.py:207, the names its
# ``.env`` writer refuses; docs/research/hermes-inventory-v2026.8.31/32-security.md).
HERMES_REFERENCE = (
    "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "LD_DEBUG", "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH",
    "DYLD_FRAMEWORK_PATH", "DYLD_FALLBACK_LIBRARY_PATH", "DYLD_FALLBACK_FRAMEWORK_PATH",
    "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE", "PYTHONEXECUTABLE", "PYTHONNOUSERSITE",
    "NODE_OPTIONS", "NODE_PATH", "PATH", "SHELL", "BROWSER", "EDITOR", "VISUAL", "PAGER",
    "GIT_SSH_COMMAND", "GIT_EXEC_PATH", "GIT_SHELL",
    "HERMES_HOME", "HERMES_PROFILE", "HERMES_CONFIG", "HERMES_ENV", "HERMES_CONFIG_PATH", "HERMES_ENV_PATH",
    "HERMES_OPTIONAL_MCPS", "HERMES_COPILOT_ACP_COMMAND", "HERMES_COPILOT_ACP_ARGS",
    "HERMES_YOLO_MODE", "HERMES_ACCEPT_HOOKS", "HERMES_REDACT_SECRETS", "HERMES_INTERACTIVE", "HERMES_EXEC_ASK",
    "HERMES_GATEWAY_SESSION", "HERMES_CRON_SESSION", "HERMES_SINGLE_QUERY_SESSION", "HERMES_SESSION_KEY",
    "HERMES_SESSION_PLATFORM",
)


class _Lines(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@pytest.fixture
def store(tmp_path, monkeypatch):
    """An empty secret store in a temp folder, no managed layer, and none of the names this
    file sets in the process environment; whatever a failing run placed is taken back out."""
    from agents.core import managed_scope

    path = tmp_path / "security" / "secrets.enc"
    monkeypatch.setattr(integration_keys, "_store_path", lambda: path)
    monkeypatch.delenv("JARVIS_MANAGED_DIR", raising=False)
    monkeypatch.delenv("NERVA_MANAGED_DIR", raising=False)
    managed_scope.invalidate()
    for name in ("EXA_API_KEY", "LD_PRELOAD", "NODE_OPTIONS", "JARVIS_HARDENED", "DEV_MODE",
                 integrations_catalog.WEB_BACKEND, "NERVA_WEB_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    integration_keys._PLACED.clear()
    yield path
    integration_keys.reset_for_tests()
    managed_scope.invalidate()


# ── the integration store's write boundary ──────────────────────────────────────

@pytest.mark.parametrize("name", BLOCKED)
def test_a_blocked_name_is_refused_before_it_is_stored_or_placed(store, name):
    """The caller's allowlist names it (a provider profile could): the store refuses anyway."""
    before = os.environ.get(name)
    with pytest.raises(ValueError) as refused:
        integration_keys.set_key(name, CANARY, allowed=frozenset({name}), owner="model.h499-probe")
    assert isinstance(refused.value, code_env.EnvWriteRefused)
    assert refused.value.name == name and name in str(refused.value)
    assert CANARY not in str(refused.value) and CANARY not in repr(refused.value)
    assert os.environ.get(name) == before           # nothing placed; a value set outside the hub is kept
    assert not store.exists()                       # nothing stored: the store was not even created
    assert name not in integration_keys._PLACED


def test_a_write_with_no_allowlist_at_all_is_refused_too(store):
    with pytest.raises(code_env.EnvWriteRefused) as refused:
        integration_keys.set_key("LD_PRELOAD", CANARY)
    assert "LD_PRELOAD" in str(refused.value) and CANARY not in str(refused.value)
    assert "LD_PRELOAD" not in os.environ and not store.exists()


@pytest.mark.parametrize("name, value", [("JARVIS_HARDENED", "0"), ("NERVA_SAFE_MODE", "0"), ("DEV_MODE", "1"),
                                         ("LD_PRELOAD", "h499-probe.so"), ("PATH", "h499-probe")])
def test_a_choice_cannot_name_anything_but_the_panels_own_choices(store, name, value):
    """``set_choice`` took any name: a non-secret "choice" was a way to switch a hub policy off."""
    before = os.environ.get(name)
    with pytest.raises(code_env.EnvWriteRefused) as refused:
        integration_keys.set_choice(name, value)
    assert refused.value.name == name and name in str(refused.value) and value not in str(refused.value)
    assert os.environ.get(name) == before and not store.exists()


def test_a_malformed_name_never_reaches_the_store(store):
    for name in ("lower_case", "WITH SPACE", "A=B", "LINE\nBREAK", ""):
        with pytest.raises(ValueError):
            integration_keys.set_key(name, CANARY)
        with pytest.raises(ValueError):
            integration_keys.set_choice(name, "on")
    assert not store.exists()


def test_the_panels_own_names_still_work_and_removal_is_never_refused(store):
    integration_keys.set_choice(integrations_catalog.WEB_BACKEND, "exa")
    assert os.environ[integrations_catalog.WEB_BACKEND] == "exa"
    integration_keys.set_choice(integrations_catalog.WEB_BACKEND, "")
    assert integrations_catalog.WEB_BACKEND not in os.environ
    state = integration_keys.set_key("EXA_API_KEY", CANARY, allowed=integrations_catalog.managed_keys(),
                                     owner="search.exa")
    assert state["set"] is True and state["source"] == "hub" and os.environ["EXA_API_KEY"] == CANARY
    # Taking a value out is not a write: an entry an older build (or a hand) left in the
    # store under a blocked name can always be removed.
    held = integration_keys._store()
    held.set(integration_keys.CHOICE_PREFIX + "JARVIS_HARDENED", "0")
    held.set(integration_keys.KEY_PREFIX + "LD_PRELOAD", CANARY)
    integration_keys.set_choice("JARVIS_HARDENED", "")
    integration_keys.clear_key("LD_PRELOAD")
    left = set(integration_keys._store().names())
    assert integration_keys.CHOICE_PREFIX + "JARVIS_HARDENED" not in left
    assert integration_keys.KEY_PREFIX + "LD_PRELOAD" not in left


# ── the read-back half: what a start applies ────────────────────────────────────

def test_a_blocked_entry_already_in_the_store_is_not_applied_at_start(store, monkeypatch):
    """Written by an older build, by hand or by another tool, and named by the allowlist the
    start builds from the catalog: it still never reaches the environment."""
    held = integration_keys._store()
    held.set(integration_keys.KEY_PREFIX + "NODE_OPTIONS", CANARY)
    held.set(integration_keys.KEY_PREFIX + "EXA_API_KEY", CANARY)
    real = integrations_catalog.managed_keys()
    monkeypatch.setattr(integrations_catalog, "managed_keys", lambda: real | {"NODE_OPTIONS"})
    seen = _Lines()
    integration_keys.logger.addHandler(seen)
    try:
        applied = integration_keys.apply_stored()
    finally:
        integration_keys.logger.removeHandler(seen)
    assert applied == ["EXA_API_KEY"]
    assert "NODE_OPTIONS" not in os.environ and os.environ["EXA_API_KEY"] == CANARY
    assert any("NODE_OPTIONS" in line for line in seen.lines)        # the skip is said, by name
    assert all(CANARY not in line for line in seen.lines)


def test_a_value_set_outside_the_hub_keeps_working(store, monkeypatch):
    """Write-only, as in Hermes: the operator's own environment is not policed."""
    monkeypatch.setenv("NODE_OPTIONS", "--max-old-space-size=64")
    with pytest.raises(code_env.EnvWriteRefused):
        integration_keys.set_key("NODE_OPTIONS", CANARY, allowed=frozenset({"NODE_OPTIONS"}))
    assert integration_keys.apply_stored() == []
    assert os.environ["NODE_OPTIONS"] == "--max-old-space-size=64"


# ── the HUD: the refusal the owner sees ─────────────────────────────────────────

def _probe(selectable: bool):
    return integrations_catalog.Entry(
        id="model.h499-probe", kind=integrations_catalog.KIND_MODEL, name="h499-probe",
        display_name="H499 probe", origin=integrations_catalog.ORIGIN_HERMES, keys=("LD_PRELOAD",),
        host="h499.invalid", host_country=None, data_policy="unknown", data_policy_note="",
        price_known="no", price_note="", selectable=selectable)


@pytest.mark.parametrize("selectable", [True, False])
def test_the_integrations_route_refuses_a_blocked_key_name_and_names_it(hub, monkeypatch, selectable):  # noqa: F811
    """A catalog row whose key name is a blocked variable (rows are built from provider
    profiles): the panel answers 409 naming it, before any consent is recorded."""
    monkeypatch.delenv("LD_PRELOAD", raising=False)
    real = integrations_catalog.entries()
    monkeypatch.setattr(integrations_catalog, "entries", lambda: [*real, _probe(selectable)])
    assert "LD_PRELOAD" in integrations_catalog.managed_keys()       # the route's allowlist lets it through
    answer = hub.client.put(f"{BASE}/model.h499-probe/key",
                            json={"value": CANARY, "acknowledge_training": True}, headers=ADMIN)
    assert answer.status_code == 409, answer.text
    body = answer.json()
    assert body["error"] == "env_write_refused" and body["name"] == "LD_PRELOAD"
    assert body["reason"] == "process_control"
    assert "LD_PRELOAD" in body["detail"] and CANARY not in answer.text
    assert "LD_PRELOAD" not in os.environ and not hub.store.exists()
    rows = hub.orch.audit.rows
    assert [action for action, _ in rows] == ["settings_env_write_refused"]     # no consent, no "key set"
    assert "LD_PRELOAD" in rows[0][1] and CANARY not in rows[0][1]


def _probe_channel(monkeypatch):
    """A channel whose plain field is a blocked variable (``CHANNELS`` is code: this stands in
    for a later edit that would add one)."""
    probe = channel_config.Channel("h499-probe", "H499 probe", (channel_config.Field("NODE_OPTIONS", "probe"),))
    monkeypatch.setattr(channel_config, "CHANNELS", (*channel_config.CHANNELS, probe))
    monkeypatch.setattr(channel_config, "_BY_ID", {**channel_config._BY_ID, probe.id: probe})
    monkeypatch.delenv("NODE_OPTIONS", raising=False)


def test_a_channel_setting_under_a_blocked_name_is_refused_and_never_applied(chub, monkeypatch):  # noqa: F811
    from agents.core import settings_db

    _probe_channel(monkeypatch)
    answer = chub.client.put(f"{CBASE}/h499-probe/config", headers=CHANNEL_ADMIN,
                             json={"values": {"NODE_OPTIONS": "--require=/tmp/h499-probe.js"}})
    assert answer.status_code == 409, answer.text
    body = answer.json()
    assert body["error"] == "env_write_refused" and body["name"] == "NODE_OPTIONS"
    assert "h499-probe.js" not in answer.text
    assert "NODE_OPTIONS" not in os.environ
    assert settings_db.get_value(channel_config.SETTING_CATEGORY, channel_config.SETTING_KEY, {}) == {}
    assert [action for action, _ in chub.orch.audit.rows] == ["settings_env_write_refused"]
    # Taking it out is not refused (nothing is stored, so nothing changes).
    assert channel_config.set_plain("h499-probe", {"NODE_OPTIONS": None}) == {"written": ["NODE_OPTIONS"]}
    # A value already stored (an older build, a hand-edited settings database) is not placed at start.
    monkeypatch.setattr(channel_config, "stored_plain", lambda: {"NODE_OPTIONS": "--require=/tmp/h499-probe.js"})
    seen = _Lines()
    channel_config.logger.addHandler(seen)
    try:
        assert "NODE_OPTIONS" not in channel_config.apply_stored()
    finally:
        channel_config.logger.removeHandler(seen)
    assert "NODE_OPTIONS" not in os.environ
    assert any("NODE_OPTIONS" in line for line in seen.lines)
    assert all("h499-probe.js" not in line for line in seen.lines)


def test_a_channel_secret_under_a_blocked_name_is_refused_audited_and_never_stored(chub, monkeypatch):  # noqa: F811
    """The Channels panel's secret route (``PUT …/{channel_id}/secret``): a secret field under a
    blocked name (``CHANNELS`` is code: this stands in for a later edit that would add one)
    answers 409 naming the variable, never the value, with one audit row, and nothing is
    stored or placed. The refusal is a ``ValueError``, so without its own handler the route
    would answer 422 ``invalid_value`` and audit nothing."""
    probe = channel_config.Channel("h499-secret", "H499 secret probe",
                                   (channel_config.Field("NODE_OPTIONS", "probe", secret=True),))
    monkeypatch.setattr(channel_config, "CHANNELS", (*channel_config.CHANNELS, probe))
    monkeypatch.setattr(channel_config, "_BY_ID", {**channel_config._BY_ID, probe.id: probe})
    monkeypatch.delenv("NODE_OPTIONS", raising=False)
    assert "NODE_OPTIONS" in channel_config.secret_names()          # the route's allowlist lets it through
    answer = chub.client.put(f"{CBASE}/h499-secret/secret", headers=CHANNEL_ADMIN,
                             json={"name": "NODE_OPTIONS", "value": CANARY})
    assert answer.status_code == 409, answer.text
    body = answer.json()
    assert {key: body.get(key) for key in ("error", "name", "reason")} == {
        "error": "env_write_refused", "name": "NODE_OPTIONS", "reason": "process_control"}
    assert "NODE_OPTIONS" in body["detail"] and CANARY not in answer.text
    assert "NODE_OPTIONS" not in os.environ and "NODE_OPTIONS" not in integration_keys._PLACED
    assert not chub.store.exists()                                  # no secret store was even created
    rows = chub.orch.audit.rows
    assert [action for action, _ in rows] == ["settings_env_write_refused"]
    assert "NODE_OPTIONS" in rows[0][1] and CANARY not in rows[0][1]


# ── the list itself ─────────────────────────────────────────────────────────────

def test_every_name_the_shipped_panels_write_is_still_accepted():
    shipped = (integrations_catalog.managed_keys() | channel_config.secret_names() | channel_config.plain_names()
               | {integrations_catalog.WEB_BACKEND, integrations_catalog.VIDEO_CHOICE})
    assert len(shipped) > 30 and {"TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USER_IDS", "EXA_API_KEY"} <= shipped
    refused = {name: code_env.persistent_write_refusal(name) for name in sorted(shipped)
               if code_env.persistent_write_refusal(name) is not None}
    assert not refused, (
        f"{refused}: a name a shipped panel writes is on the shared denylist (agents/core/code_env.py). "
        "Either the panel must not write it, or (for one of the hub's own variables) it has to be "
        "added to code_env.WRITABLE_HUB_NAMES on purpose.")
    # The only hub variables any surface may persist are the panel's two non-secret choices and
    # the two sign-in values that carry a hub prefix (H158): the Codex image sign-in, the Nous client id;
    # and the keys of the hub's own two local model servers (H382).
    panel = {integrations_catalog.WEB_BACKEND, integrations_catalog.VIDEO_CHOICE,
             "NERVA_CODEX_IMAGE_OAUTH_TOKEN", "JARVIS_NOUS_CLIENT_ID",
             "JARVIS_LM_STUDIO_API_KEY", "JARVIS_OLLAMA_API_KEY"}
    assert panel == code_env.WRITABLE_HUB_NAMES


def test_no_other_environment_boundary_refuses_a_name_this_list_lets_through():
    """The persistent write is the widest boundary: the names Hermes' writer refuses, the
    names a sandboxed child may never be handed (``code_env``) and the names a spawned MCP
    server may never be given (``mcp.catalog``, ``mcp.guard``) are all refused here."""
    from agents.core.mcp import catalog, guard

    names = {*HERMES_REFERENCE, *code_env._CONTROL_NAMES, *catalog._REFUSED_ENV, *guard._LOADER_ENV}
    names |= {prefix + "H499_PROBE" for prefix in (*code_env._CONTROL_PREFIXES, *catalog._REFUSED_ENV_PREFIXES,
                                                   "BASH_FUNC_", "AUXILIARY_", "JARVIS_", "HERMES_", "NERVA_")}
    let_through = sorted(name for name in names if code_env.persistent_write_refusal(name) is None)
    assert not let_through, let_through


@pytest.mark.parametrize("name", ["", "A=B", "lower_case", "1LEADING", "WITH SPACE", "NUL\x00BYTE", "X" * 129,
                                  "LINE\nBREAK", None, 7, b"PATH"])
def test_a_malformed_name_is_refused_without_being_echoed(name):
    assert code_env.persistent_write_refusal(name) == "invalid_name"
    with pytest.raises(code_env.EnvWriteRefused) as refused:
        code_env.check_persistent_write(name)
    assert refused.value.name == "" and refused.value.reason == "invalid_name"
    if isinstance(name, str) and name:
        assert name not in str(refused.value)


def test_the_refusal_says_which_variable_and_where_it_can_be_set():
    with pytest.raises(code_env.EnvWriteRefused) as refused:
        code_env.check_persistent_write("LD_PRELOAD")
    exc = refused.value
    assert isinstance(exc, ValueError)                               # Hermes' writer raises ValueError too
    assert exc.payload() == {"error": "env_write_refused", "name": "LD_PRELOAD", "reason": "process_control",
                             "detail": str(exc)}
    assert "LD_PRELOAD" in str(exc) and ".env" in str(exc)
    assert code_env.persistent_write_refusal("JARVIS_HARDENED") == "hub_configuration"
    assert code_env.persistent_write_refusal("DEV_MODE") == "hub_configuration"
    assert code_env.persistent_write_refusal("HTTPS_PROXY") == "process_control"
    assert code_env.persistent_write_refusal("EXA_API_KEY") is None
    assert code_env.persistent_write_refusal("JARVIS_WEB_BACKEND") is None
    code_env.check_persistent_write("EXA_API_KEY")                   # an ordinary key: no refusal


def test_the_child_boundary_is_unchanged():
    """H499 widens only the persistent write: what a sandboxed child may be handed from the
    host's own environment (H595) is decided as before."""
    for name in ("MY_CUSTOM_KEY", "HTTPS_PROXY", "EDITOR", "NERVA_HUB_URL"):
        assert code_env._passable_name(name) is True, name
    for name in ("LD_PRELOAD", "PATH", "OPENAI_API_KEY", "JARVIS_USER_TOKEN", "PYTHONPATH"):
        assert code_env._passable_name(name) is False, name


# ── the .env file: the owner's edit path asks the same list (H268) ───────────────

@pytest.fixture
def widened(request, chub, tmp_path, monkeypatch):  # noqa: F811
    """A build in which someone declared one more editable variable, without reviewing it: the
    closed list of ``owner_config`` alone would now write it to the ``.env`` file."""
    from agents.core import env_provenance, owner_config
    from agents.core.routers import owner_config as route

    home = tmp_path / "dotenv-home"
    home.mkdir()
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", tmp_path / "no-repo" / ".env")
    monkeypatch.setenv("JARVIS_USER_HOME", str(home))
    monkeypatch.setattr(route, "get_orch", lambda: None)
    key = owner_config.EnvKey(request.param, "text")
    monkeypatch.setattr(owner_config, "ENV_KEYS", (*owner_config.ENV_KEYS, key))
    monkeypatch.setattr(owner_config, "_ENV_BY_NAME", {**owner_config._ENV_BY_NAME, key.name: key})
    monkeypatch.setenv(key.name, "x")
    monkeypatch.delenv(key.name)
    owner_config.reset_for_tests()
    yield chub, request.param, home / ".env"
    owner_config.reset_for_tests()


@pytest.mark.parametrize("widened", ["LD_PRELOAD", "NODE_OPTIONS", "HTTPS_PROXY", "JARVIS_HARDENED", "DEV_MODE",
                                     "FORWARDED_ALLOW_IPS", "JARVIS_A_LATER_SWITCH"], indirect=True)
def test_a_declared_name_on_the_list_is_refused_before_the_env_file_is_written(widened):
    from agents.cli.nerva import EXIT_FAILED, Context, main

    running, name, env_file = widened
    reply = running.client.put("/api/admin/config/value", json={"name": name, "value": CANARY}, headers=CHANNEL_ADMIN)
    assert reply.status_code == 409, reply.text
    assert reply.json()["error"] == "not_editable" and code_env.persistent_write_refusal(name) is not None
    assert CANARY not in reply.text and not env_file.exists() and name not in os.environ
    env_file.write_text("SEARXNG_URL=http://searx.lan:8888\n", encoding="utf-8")
    out, err = io.StringIO(), io.StringIO()
    code = main(["config", "set", name, CANARY], context=Context(environ=dict(os.environ), out=out, err=err))
    assert code == EXIT_FAILED and CANARY not in out.getvalue() + err.getvalue()
    assert name.removeprefix("JARVIS_") in err.getvalue()
    assert env_file.read_text(encoding="utf-8") == "SEARXNG_URL=http://searx.lan:8888\n"
    # a line the owner wrote by hand can still be taken out: the list judges a write only
    env_file.write_text(f"{name}=1\nSEARXNG_URL=http://searx.lan:8888\n", encoding="utf-8")
    assert main(["config", "unset", name], context=Context(environ=dict(os.environ), out=out, err=err)) == 0
    assert env_file.read_text(encoding="utf-8") == "SEARXNG_URL=http://searx.lan:8888\n"


def test_the_env_file_takes_exactly_the_reviewed_hub_names():
    from agents.core import owner_config

    refused = {key.name for key in owner_config.ENV_KEYS if code_env.persistent_write_refusal(key.name) is not None}
    assert refused == code_env.ENV_FILE_HUB_NAMES
    assert not {name for name in refused if code_env.env_file_write_refusal(name) is not None}
    # none of them is a name that launches, loads or routes something
    assert {code_env.persistent_write_refusal(name) for name in refused} == {"hub_configuration"}


#: Every hub module that puts a value into its own process environment, and why it may.
#: One that places a stored value must ask the shared list; a new module fails the test below.
PLACES_IN_ENVIRON = {
    "agents/core/integration_keys.py": "asks the list at the write and again at the start",
    "agents/core/channel_config.py": "asks the list at the write and again at the start",
    "agents/core/env_provenance.py": "loads the .env files and the administrator's pins, which are set outside the hub",
    "agents/core/hub_update.py": "the names of the declared way out alone, for the time of a repair, and put back after it",
    "agents/cli/nerva.py": "the profile this command was given, in its own process",
    "agents/core/hermes_runtime/worker.py": "a constant, in the worker's own process",
    "agents/core/observability/reality_harness.py": "a constant for one probe, put back after it",
}


def test_every_module_that_puts_a_value_in_the_environment_is_accounted_for():
    def environ(node) -> bool:
        return isinstance(node, ast.Attribute) and node.attr == "environ"

    found = set()
    for path in sorted((ROOT / "agents").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "environ" not in text and "putenv" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
            placed = any(isinstance(target, ast.Subscript) and environ(target.value) for target in targets)
            call = node.func if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) else None
            if placed or (call is not None and (call.attr == "putenv" or (
                    call.attr in ("update", "setdefault") and environ(call.value)))):
                found.add(path.relative_to(ROOT).as_posix())
    assert found == set(PLACES_IN_ENVIRON), "classify it here; a stored value must ask code_env first"


@pytest.mark.parametrize("name", ["IMAGEIO_FFMPEG_EXE", "FFREPORT", "LADSPA_PATH", "OTEL_PYTHON_CONFIGURATOR",
                                  "HF_ENDPOINT", "FORWARDED_ALLOW_IPS"])
def test_the_list_holds_names_the_hubs_own_libraries_read(name):
    assert code_env.persistent_write_refusal(name) is not None
