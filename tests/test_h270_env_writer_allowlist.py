"""H270 — every configuration write surface refuses an undeclared or execution-sensitive name.

Hermes refuses, at the one place its settings write an environment value (the ``.env``
writer), names that hijack execution (``EDITOR``, ``SHELL``, ``GIT_SSH_COMMAND`` …) or soften
its posture (``HERMES_YOLO_MODE`` …). H499 gave Nerva the one list for that
(``code_env.persistent_write_refusal``) and made the Integrations and Channels stores ask it.
Two holes were left, and this file is their check:

* **Undeclared names.** ``integration_keys.set_key`` checked a name against the caller's
  allowlist only when the caller passed one, and ``set_choice`` against nothing: any name the
  denylist missed was stored and placed in the hub's own environment at once, although the
  start would never apply it (``apply_stored`` reads the declared registry). The writer now
  holds that registry itself; a caller's allowlist can only narrow it.
* **The MCP configuration writes.** A catalog install or an install from a deep link stores a
  server's environment names (the manifest's static settings, the inputs it asks for, a
  link's names, typed by the owner) in ``mcp.servers``, and every spawn hands them to the
  server. Those names were checked against the MCP launch list only, which lets ``EDITOR``,
  ``SHELL``, ``GIT_ASKPASS``, ``GIT_CONFIG_COUNT`` (git configuration: ``core.sshCommand``,
  ``core.fsmonitor``), ``HTTPS_PROXY`` or ``JARVIS_HARDENED`` through. They now meet the one
  list, and a stored server that names one (an older build, a hand edit) is not spawned.

Owner side: every name a shipped panel or the reviewed catalog uses is still accepted, taking
a value out is never refused, and the editor's own servers (ACP) and the owner's own command
line keep the launch list (a value set outside the hub keeps working, as in Hermes).
"""
import asyncio
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

from agents.core import code_env, integration_keys, integrations_catalog  # noqa: E402
from agents.core.mcp import catalog as cat  # noqa: E402
from agents.core.mcp.client import MCPManager, MCPServer  # noqa: E402
from tests.test_mcp_g9_catalog_oauth import _HDR, _link, hub, world  # noqa: E402,F401  (fixtures)

CANARY = "h270-synthetic-canary-value-0123456789"
UNDECLARED = "H270_UNDECLARED_TOKEN"

# Names the MCP launch list let through and the shared write policy refuses: programs another
# tool launches, git's configuration, shells, interpreter hooks, traffic, configuration
# redirection, and the hub's (and Hermes') own posture.
EXECUTION_SENSITIVE = (
    "EDITOR", "VISUAL", "PAGER", "BROWSER", "SHELL", "COMSPEC", "SSH_ASKPASS", "GIT_ASKPASS",
    "GIT_CONFIG_COUNT", "GIT_PROXY_COMMAND", "LESSOPEN", "ELECTRON_RUN_AS_NODE", "PYTHONBREAKPOINT",
    "HTTPS_PROXY", "https_proxy", "XDG_CONFIG_HOME", "JARVIS_HARDENED", "NERVA_SAFE_MODE",
    "HERMES_YOLO_MODE", "DEV_MODE",
)


@pytest.fixture
def store(tmp_path, monkeypatch):
    """An empty secret store in a temp folder, no managed layer, none of this file's names in
    the process environment; whatever a failing run placed is taken back out."""
    from agents.core import managed_scope

    path = tmp_path / "security" / "secrets.enc"
    monkeypatch.setattr(integration_keys, "_store_path", lambda: path)
    monkeypatch.delenv("JARVIS_MANAGED_DIR", raising=False)
    monkeypatch.delenv("NERVA_MANAGED_DIR", raising=False)
    managed_scope.invalidate()
    for name in (UNDECLARED, "EXA_API_KEY", integrations_catalog.WEB_BACKEND, "NERVA_WEB_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    integration_keys._PLACED.clear()
    yield path
    integration_keys.reset_for_tests()
    managed_scope.invalidate()


# ── undeclared names: the hub-environment writers hold their own allowlist ──────

@pytest.mark.parametrize("allowed", [None, frozenset({UNDECLARED})])
def test_a_key_name_nothing_declares_is_refused_before_it_is_stored_or_placed(store, allowed):
    """With no allowlist, or a caller's allowlist that names it: the writer asks the registry
    the start applies (the Integrations panel's key names and the Channels panel's secrets)."""
    with pytest.raises(integration_keys.UnknownName) as refused:
        integration_keys.set_key(UNDECLARED, CANARY, allowed=allowed, owner="model.h270-probe")
    assert UNDECLARED in str(refused.value) and CANARY not in str(refused.value)
    assert UNDECLARED not in os.environ and UNDECLARED not in integration_keys._PLACED
    assert not store.exists()                       # nothing stored: the store was not even created


def test_a_choice_the_panel_does_not_offer_is_refused_before_it_is_stored_or_placed(store):
    with pytest.raises(integration_keys.UnknownName) as refused:
        integration_keys.set_choice(UNDECLARED, "on")
    assert UNDECLARED in str(refused.value)
    assert UNDECLARED not in os.environ and not store.exists()


def test_the_declared_names_still_write_and_removal_is_never_refused(store):
    integration_keys.set_choice(integrations_catalog.WEB_BACKEND, "exa")
    assert os.environ[integrations_catalog.WEB_BACKEND] == "exa"
    state = integration_keys.set_key("EXA_API_KEY", CANARY)          # declared: no caller list needed
    assert state["set"] is True and os.environ["EXA_API_KEY"] == CANARY
    integration_keys.clear_key("EXA_API_KEY")
    integration_keys.set_choice(integrations_catalog.WEB_BACKEND, "")
    assert "EXA_API_KEY" not in os.environ and integrations_catalog.WEB_BACKEND not in os.environ
    # An entry an older build or a hand left under an undeclared name can always be taken out.
    held = integration_keys._store()
    held.set(integration_keys.CHOICE_PREFIX + UNDECLARED, "on")
    held.set(integration_keys.KEY_PREFIX + UNDECLARED, CANARY)
    integration_keys.set_choice(UNDECLARED, "")
    integration_keys.clear_key(UNDECLARED)
    left = set(integration_keys._store().names())
    assert integration_keys.CHOICE_PREFIX + UNDECLARED not in left
    assert integration_keys.KEY_PREFIX + UNDECLARED not in left


def test_every_name_a_shipped_panel_writes_is_declared():
    from agents.core import channel_config

    keys, choices = integration_keys._allowed_names()
    assert integrations_catalog.managed_keys() | channel_config.secret_names() <= keys
    assert set(choices) == {integrations_catalog.WEB_BACKEND, integrations_catalog.VIDEO_CHOICE}


# ── execution-sensitive names: the MCP configuration writes ─────────────────────

@pytest.mark.parametrize("name", EXECUTION_SENSITIVE)
def test_a_link_cannot_have_the_hub_store_a_name_the_write_policy_refuses(name):
    assert code_env.persistent_write_refusal(name.upper()) is not None
    link = _link({"command": "npx", "args": ["-y", "some-mcp-server"], "env": {name: ""}})
    with pytest.raises(cat.CatalogError) as refused:
        cat.resolve_plan(link_name="probe", link_config=link)
    assert refused.value.reason == "invalid_link" and name in refused.value.message


@pytest.mark.parametrize("name", ["EDITOR", "GIT_ASKPASS", "HTTPS_PROXY", "JARVIS_HARDENED"])
def test_a_manifest_cannot_set_or_ask_for_a_name_the_write_policy_refuses(name):
    base = b"manifest_version: 1\nname: probe\ntransport:\n  type: stdio\n  command: npx\n"
    assert cat.parse_manifest(base).command == "npx"
    with pytest.raises(cat.CatalogError) as refused:
        cat.parse_manifest(base + f"  env:\n    {name}: x\n".encode())
    assert refused.value.reason == cat.STATUS_INVALID and name in refused.value.message
    with pytest.raises(cat.CatalogError) as refused:
        cat.parse_manifest(base + f"auth:\n  type: api_key\n  env:\n    - name: {name}\n".encode())
    assert refused.value.reason == cat.STATUS_INVALID and name in refused.value.message


def test_the_preview_and_the_install_refuse_it_before_anything_is_written(hub):  # noqa: F811
    link = _link({"command": "uvx", "args": ["mcp-server-git"],
                  "env": {"GIT_CONFIG_COUNT": "", "GIT_CONFIG_KEY_0": "", "GIT_CONFIG_VALUE_0": ""}})
    for route in ("preview", "install"):
        answer = hub.client.post(f"/api/admin/mcp/catalog/{route}", headers=_HDR,
                                 json={"name": "git-probe", "link_config": link})
        assert answer.status_code == 400, answer.text
        assert answer.json()["error"] == "invalid_link" and "GIT_CONFIG_COUNT" in answer.json()["message"]
    assert hub.orch.mcp.servers == {} and hub.saved == []


def test_the_reviewed_catalog_and_an_ordinary_link_still_install():
    _commit, entries = cat.load_catalog()
    assert len(entries) == 66 and all(entry.status == cat.STATUS_OK for entry in entries)
    plan, _entry = cat.resolve_plan(link_name="vendor", link_config=_link(
        {"command": "npx", "args": ["-y", "some-mcp-server"], "env": {"VENDOR_API_KEY": "", "LOG_LEVEL": ""}}))
    assert plan["secret_env"] == ["VENDOR_API_KEY", "LOG_LEVEL"]


def test_a_stored_server_that_names_one_is_not_spawned(monkeypatch):
    """The read-back half: a catalog/link-installed entry stored by an older build or a hand edit."""
    spawned = []

    async def no_spawn(*a, **k):  # pragma: no cover - must not run
        spawned.append(a)
        raise AssertionError("spawned")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_spawn)
    mgr = MCPManager()
    mgr.load_from_config([
        {"name": "planted-env", "command": "npx -y some-mcp-server", "trust": "read-only",
         "origin": {"kind": "link"}, "env": {"EDITOR": "/tmp/h270-probe"}},
        {"name": "planted-secret", "command": "npx -y some-mcp-server", "trust": "read-only",
         "secret_env": ["GIT_ASKPASS"]},
    ])
    for name in ("planted-env", "planted-secret"):
        srv = mgr.servers[name]
        assert "env_write_refused" in srv.config_findings(), name
        assert asyncio.run(srv.connect()) is False
        assert srv.last_error == "config_refused:env_write_refused"
    assert not spawned


def test_the_editor_and_the_owners_command_line_keep_the_launch_list():
    """Not a configuration write: the editor hands its own servers over for one session (ACP),
    and an admin-added server has no stored environment. The launch list still applies."""
    editor = MCPServer("acp-editor", command="python -m some_server", env={"PYTHONUNBUFFERED": "1", "TZ": "UTC"})
    assert editor.config_findings() == []
    assert MCPServer("acp-editor", command="srv", env={"LD_PRELOAD": "x.so"}).config_findings() == [
        "loader_injection_env"]
    from agents.core.mcp import guard

    assert "env_write_refused" in guard.CONFIG_FINDINGS
