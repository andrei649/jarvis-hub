"""H498 — what an administrator pins is on top where it used to be missed.

* The log file's settings and the work folder of code runs have readers that take an environment
  variable first; the owner's shell or ``.env`` won over a ``config.yaml`` pin there.
* Two switches were read while the hub's own start was still reading its files, so a pin of
  ``JARVIS_LOG_REDACTION`` or ``JARVIS_AUTO_DEEP`` came too late.
* An agent's fields in ``agents.yaml`` (which models it may use, its tools, whether it is there at
  all) could not be pinned.

Every writer of a pinned value is refused by name, with the file. The hub, its routes and the model
servers are the ones of ``test_h076_runtime_control.py`` and ``test_agent_roster_routes.py``.
"""
from __future__ import annotations

import ast
import io
import os
import re
import subprocess
import sys
import types
from pathlib import Path

import httpx
import pytest

from agents.cli.nerva import Context, main
from agents.core import (
    config_resolve,
    env_alias,
    exec_cache,
    log,
    log_tail,
    managed_agents,
    managed_scope,
    settings_db,
)
from agents.core import env_provenance as ep
from agents.core.config import JarvisConfig
from agents.core.kernel.capabilities import derive_agent_capabilities
from tests.test_agent_roster_routes import HDR, boot, env, http, hub  # noqa: F401 — fixtures
from tests.test_h076_runtime_control import SHARED, on_the_hub, running  # noqa: F401
from tests.test_h076_runtime_control import hub as model_hub  # noqa: F401
from tests.test_h498_managed_pin_beats_env_override import _load_owner_env, _pin, managed  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
OWNERS = ("JARVIS_LOG_FILE", "JARVIS_LOG_MAX_MB", "JARVIS_LOG_BACKUPS", "JARVIS_EXEC_TEMP_DIR", "JARVIS_CSP")


@pytest.fixture
def pins(managed, monkeypatch):  # noqa: F811
    for name in OWNERS:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv("NERVA" + name[len("JARVIS"):], raising=False)
    monkeypatch.setattr(managed_agents, "_LAST_VALID", {})
    return managed


def _refused(call, *words):
    with pytest.raises(managed_scope.ManagedRefused) as refused:
        call()
    assert all(word in str(refused.value) for word in words), str(refused.value)


# ── settings whose readers take a variable first ─────────────────────────────

def test_a_pinned_log_policy_beats_the_owners_env_file(pins, tmp_path):
    _load_owner_env(tmp_path, f"JARVIS_LOG_FILE={tmp_path / 'mine.log'}\nJARVIS_LOG_MAX_MB=900\nJARVIS_LOG_BACKUPS=90\n")
    settings_db.ensure_initialized()
    assert log._file_logging_config() == (str(tmp_path / "mine.log"), 900 * 1024 * 1024, 90)     # the owner's own

    config = _pin(pins, "system:\n  log_to_file: false\n  log_max_mb: 3\n  log_backups: 2\n")
    ep._apply_managed()
    assert log._file_logging_config() is None and log_tail.configured_log()[1] is False
    for name in ("JARVIS_LOG_FILE", "JARVIS_LOG_MAX_MB", "JARVIS_LOG_BACKUPS"):
        _refused(lambda name=name: managed_scope.check_env_write(name), name, str(config))

    _pin(pins, "system:\n  log_to_file: true\n  log_max_mb: 3\n  log_backups: 2\n")
    os.environ["JARVIS_LOG_FILE"] = str(tmp_path / "mine.log")
    ep._apply_managed()
    assert log._file_logging_config() == (str(tmp_path / "mine.log"), 3 * 1024 * 1024, 2)        # where stays the owner's


def test_a_pinned_work_folder_beats_the_owners_shell(pins, tmp_path):
    os.environ["JARVIS_EXEC_TEMP_DIR"] = str(tmp_path / "owners")
    _pin(pins, f"security:\n  sandbox_temp_dir: '{(tmp_path / 'administrators').as_posix()}'\n")
    ep._apply_managed()
    assert exec_cache.resolve_root() == (tmp_path / "administrators", False)


@pytest.mark.parametrize("key, value", [("log_max_mb", 0), ("log_max_mb", 1.5), ("log_max_mb", True),
                                        ("log_backups", -1), ("log_backups", "many")])
def test_a_log_size_that_is_no_whole_number_is_refused(key, value):
    assert settings_db.validate_category("system", {key: value})
    assert not settings_db.validate_category("system", {"log_max_mb": 10, "log_backups": 0})


#: Functions that read a setting and a variable and need no row in the managed tables, with why.
NOT_FIRST = {
    ("JARVIS_LMSTUDIO_CONTROL", "llm.control_enabled"): "off if either is off: a pinned off holds",
    ("JARVIS_LMSTUDIO_CHAT_CONTROL", "llm.chat_control"): "off if either is off: a pinned off holds",
    ("JARVIS_STRICT_LOCAL", "llm.cloud_fallback"): "either one keeps the cloud out: a pinned never holds",
    ("VECTOR_BACKEND", "memory.vector_backend"): "asked only while the setting says environment",
}


def _reads_both(tree: ast.Module):
    """``(function, variable, setting)`` for each function that reads both through a constant name."""
    names = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
             for t in n.targets if isinstance(t, ast.Name)}

    def text(node):
        return node.value if isinstance(node, ast.Constant) else names.get(node.id) if isinstance(node, ast.Name) else None

    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        variables, settings = set(), set()
        for call in (n for n in ast.walk(fn) if isinstance(n, ast.Call)):
            args = [text(a) for a in call.args[:2]]
            called = getattr(call.func, "id", getattr(call.func, "attr", ""))
            if args and isinstance(args[0], str):
                if called.startswith("env_") or called in ("getenv", "get") and args[0].startswith(("JARVIS_", "AUTONOMY_")):
                    variables.add(args[0])
                elif "." in args[0] and tuple(args[0].split(".", 1)) in settings_db._SPEC:
                    settings.add(args[0])
                elif len(args) == 2 and tuple(args) in settings_db._SPEC:
                    settings.add(".".join(args))
        yield from ((fn.name, v, s) for v in variables for s in settings)


def test_every_setting_with_a_variable_of_its_own_name_is_in_a_managed_table():
    """A variable that repeats a setting's name (``JARVIS_LOG_MAX_MB``, ``system.log_max_mb``) is the
    pattern that made a pin lose. A new one belongs in a managed table, or above with the reason."""
    tables = {(v, ".".join(k)) for table in (managed_scope.ENV_BACKED, managed_scope.ENV_TURNS_ON) for k, v in table.items()}
    new = set()
    for path in sorted((ROOT / "agents").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "vendor" in path.parts or not ("get_setting" in source or "get_value" in source or "_setting(" in source):
            continue
        for _fn, variable, setting in _reads_both(ast.parse(source)):
            words = set(re.sub(r"^(JARVIS|AUTONOMY)_", "", variable).lower().split("_"))
            same = set(setting.split(".", 1)[1].split("_"))
            if same <= words | {"to"} and (variable, setting) not in tables | set(NOT_FIRST):
                new.add((path.name, variable, setting))
    assert not new


# ── switches the hub's own start reads early ─────────────────────────────────

_START = """
import sys
from pathlib import Path
from agents.core import env_provenance as ep
ep.REPO_ENV_FILE = Path(sys.argv[1])
ep.load_hub_env()
from agents.core.llm import hybrid_router
from agents.core.security import log_redaction
print("STARTED", log_redaction._ENABLED, hybrid_router._auto_deep())
"""


@pytest.mark.parametrize("pinned, shell, file, redacts, deep", [
    ("JARVIS_LOG_REDACTION=1\nJARVIS_AUTO_DEEP=0\n", {"JARVIS_LOG_REDACTION": "0", "JARVIS_AUTO_DEEP": "1"}, "", True, False),
    ("", {}, "JARVIS_LOG_REDACTION=0\nJARVIS_AUTO_DEEP=0\n", True, False),     # the owner's file: only what it may decide
], ids=["the pin beats the shell", "the owner's file"])
def test_a_switch_read_at_the_start_follows_the_pin(tmp_path, pinned, shell, file, redacts, deep):
    folder = tmp_path / "etc"
    folder.mkdir(mode=0o755)
    if pinned:
        (folder / ".env").write_text(pinned, encoding="utf-8")
    owner = tmp_path / "owner.env"
    owner.write_text(file, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("JARVIS_", "NERVA_", "PYTEST_"))}
    env.update({"JARVIS_HOME": str(tmp_path / "data"), "NERVA_MANAGED_DIR": str(folder), "PYTHONDONTWRITEBYTECODE": "1", **shell})
    trust = "from agents.core import managed_scope\nmanaged_scope._TRUST_ANY_OWNER_FOR_TESTS = True\n"
    out = subprocess.run([sys.executable, "-c", trust + _START, str(owner)], cwd=ROOT, env=env, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.split()[-3:] == ["STARTED", str(redacts), str(deep)]


def test_a_start_that_already_read_a_pinned_name_is_refused(pins, monkeypatch):
    """``uvicorn agents.web:app`` reads its CSP while it is imported, before the pins: that hub would
    run on the owner's. serve.py reads the pins first."""
    monkeypatch.setitem(sys.modules, "agents.web", sys.modules.get("agents.web") or types.ModuleType("agents.web"))
    os.environ["JARVIS_CSP"] = "default-src *"
    _pin(pins, "JARVIS_CSP=default-src 'self'\n", ".env")
    with pytest.raises(env_alias.ConfigurationRefused) as refused:
        ep._apply_managed()
    assert "JARVIS_CSP" in str(refused.value) and "serve.py" in str(refused.value) and "default-src" not in str(refused.value)

    ep._PROBLEMS[:] = [row for row in ep._PROBLEMS if row["kind"] != ep.PINNED_TOO_LATE]
    os.environ["JARVIS_CSP"] = "default-src 'self'"                       # the same value was there to read
    assert ep._apply_managed() == {"JARVIS_CSP": "default-src 'self'"}
    monkeypatch.delitem(sys.modules, "agents.web")                         # serve.py: nothing has read it yet
    os.environ["JARVIS_CSP"] = "default-src *"
    assert ep._apply_managed() == {"JARVIS_CSP": "default-src 'self'"} and ep.note_for("JARVIS_CSP", ep.MANAGED) == ""


# ── an agent's fields ────────────────────────────────────────────────────────

AGENTS = """
agents:
  agent_timeout_seconds: 77
  vision:
    llm_policy: local
    approved_models: ["qwen3:30b"]
    tools: [file_read]
    plugins: []
  friday:
    status: retired
  pepper:
    name: Front desk
"""


def test_a_pinned_field_lies_over_agents_yaml_and_the_rest_stays(pins):
    before = JarvisConfig().agents
    config = _pin(pins, AGENTS)
    assert managed_scope.scope().problems == () and managed_scope.scope().warnings == ()
    agents = JarvisConfig().agents
    vision = agents["vision"]
    assert (vision.llm_policy, vision.approved_models, vision.tools, vision.plugins) == ("local", ["qwen3:30b"], ["file_read"], [])
    assert (vision.name, vision.tier, vision.channel) == (before["vision"].name, before["vision"].tier, before["vision"].channel)
    assert agents["friday"].status == "retired" and agents["pepper"].name == "Front desk"
    assert vars(agents["jarvis"]) == vars(before["jarvis"])
    assert "model:cloud" not in derive_agent_capabilities("vision", vision)
    assert settings_db.get_value("agents", "agent_timeout_seconds") == 77            # a setting of the category stays one

    shown = config_resolve.explain("agents.vision.llm_policy")
    assert shown["value"] == "local" and shown["supplied_by"] == "managed"
    assert [(row["plane"], row["value"]) for row in shown["layers"]] == [
        ("agents.yaml", before["vision"].llm_policy if before["vision"].llm_policy != "auto" else None), ("managed", "local")] or \
        shown["layers"][-1] == {"plane": "managed", "source": str(config), "value": "local"}
    out = io.StringIO()
    main(["config", "managed"], context=Context(environ=dict(os.environ), out=out, err=out, inp=io.StringIO(""),
                                                client_factory=lambda env: None))
    assert "agents.vision" in out.getvalue() and str(config) in out.getvalue()


@pytest.mark.parametrize("text, said", [
    ("frigga: {llm_policy: cloud}", "always stays on this machine"),
    ("athena: {llm_policy: local}", "llm.agent_overrides.athena.enabled: false"),
    ("jarvis: {status: retired}", "cannot be retired"),
    ("vision: {llm_policy: locl}", "expected auto, claude, cloud or local"),
    ("vision: {approved_models: qwen3}", "expected a list of model names"),
    ("vision: {status: asleep}", "expected active or retired"),
])
def test_a_pin_the_field_refuses_stops_the_start_and_every_write(pins, text, said):
    config = _pin(pins, f"agents:\n  {text}\n")
    current = managed_scope.scope()
    assert len(current.problems) == 1 and str(config) in current.problems[0] and said in current.details[0]
    with pytest.raises(env_alias.ConfigurationRefused):
        ep._apply_managed()
    _refused(lambda: settings_db.put_category("llm", {"temperature": 0.5}), "cannot be read")


def test_what_is_not_pinned_here_says_where_it_is(pins):
    _pin(pins, "agents:\n  jarvis: {model: big, heartbeat: 1h}\n")
    warned = managed_scope.scope().warnings
    assert any("pin llm.agent_overrides.jarvis.model" in line for line in warned)
    assert any("agents.jarvis.heartbeat" in line and "pins nothing" in line for line in warned)
    assert managed_agents.pins("jarvis")[0] == {} and managed_scope.scope().problems == ()


def test_a_typo_while_the_hub_runs_keeps_the_last_pin_in_force(pins):
    _pin(pins, "agents:\n  vision: {llm_policy: local}\n")
    assert managed_agents.pinned("vision", "llm_policy") == "local"
    _pin(pins, "agents:\n  vision: {llm_policy: loca}\n")
    assert managed_agents.pinned("vision", "llm_policy") == "local"


@on_the_hub
async def test_a_pinned_policy_decides_the_next_answer_and_every_way_to_change_it_is_refused(model_hub, pins, monkeypatch):  # noqa: F811
    from agents import web

    monkeypatch.setattr(web, "ADMIN_TOKEN", "h498-admin")
    monkeypatch.setattr(web, "_AGENT_SETTINGS", {})
    router = model_hub.orch.llm_router
    assert router.get_agent_policy("vision") == "claude" and router.approved_models("vision") == []
    config = _pin(pins, f"agents:\n  vision:\n    llm_policy: local\n    approved_models: ['{SHARED}']\n"
                        "llm:\n  agent_overrides:\n    steve:\n      enabled: false\n")
    assert router.get_agent_policy("vision") == "local" and router.approved_models("vision") == [SHARED]
    reply = await model_hub.orch.handle_input("hello there", channel="web", agent_override="vision", session_id="chat-h498")
    assert "answer from lm-studio" in reply

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app, client=("127.0.0.1", 50000)),
                                 base_url="http://localhost", headers={"X-Admin-Token": "h498-admin"}) as owner:
        async def put(agent, **updates):
            return await owner.put(f"/api/admin/agents/{agent}", json={"updates": updates, "channel": ""})

        cloud = await put("vision", model="gemini:gemini-3-flash")
        assert cloud.status_code == 422 and "works only on this machine" in cloud.json()["detail"]
        other = await put("vision", model="lm-studio:only-lm")
        assert other.status_code == 422 and str(config) in other.json()["detail"]
        switch = await put("steve", enabled=True)
        assert switch.status_code == 409 and switch.json()["source"] == str(config)
        view = (await owner.get("/api/admin/agents/vision/config")).json()
        assert view["managed"] == {"fields": {"llm_policy": "local", "approved_models": [SHARED]}, "source": str(config)}
        assert (await owner.get("/api/admin/agents/pepper/config")).json()["managed"] is None


# ── the owner's roster ───────────────────────────────────────────────────────

def test_the_roster_refuses_to_change_a_pinned_name_or_status(env, http, hub, pins, boot):  # noqa: F811
    config = _pin(pins, "agents:\n  friday: {status: active}\n  pepper: {name: Front desk}\n  vega: {status: retired}\n"
                        "  lyra: {llm_policy: local, tools: [file_read]}\n")

    def post(path, **body):
        return http.post("/api/admin/agents" + path, json=body, headers=HDR)

    for got, name in ((post("/friday/retire", confirm="friday"), "agents.friday.status"),
                      (post("/pepper/rename", name="Pep"), "agents.pepper.name"),
                      (post("", name="Vega"), "agents.vega.status")):
        assert got.status_code == 409, got.text
        assert got.json()["error"] == "managed" and got.json()["managed"] == [name] and got.json()["source"] == str(config)
    assert "friday" in hub.agents and "vega" not in hub.agents
    assert post("/friday/rename", name="Fri").status_code == 200                       # another field of the same agent

    assert post("", name="Lyra").status_code == 201                                    # a pin that waited for its agent
    made = hub.config.agents["lyra"]
    assert (made.llm_policy, made.tools) == ("local", ["file_read"])
    again = boot()
    assert again.config.agents["lyra"].llm_policy == "local" and again.agents["pepper"].name == "Front desk"

    _pin(pins, "sudo nixos-rebuild switch\n", ".managed")
    locked = post("/friday/rename", name="Friday")
    assert locked.status_code == 409 and "nixos-rebuild" in locked.json()["detail"]
