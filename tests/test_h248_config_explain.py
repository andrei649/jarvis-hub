"""H248 — one effective-value view with the supplying plane per name.

``nerva config get NAME --explain`` (agents/core/config_resolve.py) answers what value is in
effect and which plane supplied it — default, store, environment reference, managed pin,
posture overlay; the environment's layers; the agent registry — and never prints a secret.
"""

from __future__ import annotations

import io
import itertools
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agents.cli.nerva import EXIT_FAILED, EXIT_OK, Context, main
from agents.core import config_resolve, env_config, managed_scope, settings_db

SECRET = "sk-h248-never-shown-0123456789"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(settings_db, "_field_cipher", None)      # it is made for one data root
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("JARVIS_PROFILE", raising=False)
    monkeypatch.delenv("JARVIS_MANAGED_DIR", raising=False)
    monkeypatch.delenv("NERVA_MANAGED_DIR", raising=False)
    return tmp_path


def _run(argv, environ=None):
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ=dict(environ or {}), out=out, err=err, inp=io.StringIO(""), client_factory=lambda env: None)
    return main(argv, context=ctx), out.getvalue(), err.getvalue()


def test_a_default_and_a_stored_value_name_their_plane(store):
    view = config_resolve.explain("llm.tool_loop_max_iterations")
    assert view["supplied_by"] == "default" and [layer["plane"] for layer in view["layers"]] == ["default", "store"]
    settings_db.put_category("llm", {"tool_loop_max_iterations": 12})
    view = config_resolve.explain("llm.tool_loop_max_iterations")
    assert view["value"] == 12 and view["supplied_by"] == "store"
    code, out, _ = _run(["config", "get", "llm.tool_loop_max_iterations", "--explain"])
    assert code == EXIT_OK
    assert "= 12  (supplied by: store)" in out and "← store" in out and "  default" in out


def test_an_environment_reference_is_the_supplying_plane_and_shows_no_value(store, monkeypatch):
    monkeypatch.setenv("H248_URL", "http://lms.local:1234")
    settings_db.put_category("llm", {"lm_studio_url": "${env:H248_URL}"})
    view = config_resolve.explain("llm.lm_studio_url")
    # review m3: the view shows the reference as written, never what the variable holds
    assert view["value"] == "${env:H248_URL}" and view["supplied_by"] == "environment reference"
    assert "lms.local" not in repr(view) and view["expands"] is True
    ref = next(layer for layer in view["layers"] if layer["plane"] == "environment reference")
    assert ref["names"] == [{"name": "H248_URL", "set": True}]
    store_layer = next(layer for layer in view["layers"] if layer["plane"] == "store")
    assert store_layer["value"] == "${env:H248_URL}"          # as written, never the expansion


def test_a_secret_setting_is_masked_in_every_plane(store):
    secret_key = sorted(settings_db.SECRET_KEYS)[0]
    category = next(c for (c, k) in settings_db._SPEC if k == secret_key)
    settings_db.put_category(category, {secret_key: SECRET})
    view = config_resolve.explain(f"{category}.{secret_key}")
    assert view["secret"] and SECRET not in json.dumps(view)
    code, out, err = _run(["config", "get", f"{category}.{secret_key}", "--explain", "--reveal"])
    assert code == EXIT_OK and SECRET not in out + err and config_resolve.MASK in out


def test_a_managed_pin_is_named_as_the_plane_in_effect(store, monkeypatch):
    directory = store / "etc-nerva"
    directory.mkdir()
    monkeypatch.setenv("NERVA_MANAGED_DIR", str(directory))
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)
    monkeypatch.setattr("agents.core.settings_db._LAST_VALID_PIN", {})
    saved = env_config.pinned_environment()
    try:
        (directory / "config.yaml").write_text("llm:\n  cloud_fallback: never\n", encoding="utf-8")
        managed_scope.invalidate()
        view = config_resolve.explain("llm.cloud_fallback")
        assert view["supplied_by"] == "managed" and view["value"] == "never"
        assert any(layer["plane"] == "managed" and layer["applies"] for layer in view["layers"])
    finally:
        env_config.pin_environment(saved)
        managed_scope.invalidate()
        os.environ.pop("JARVIS_MANAGED_DIR", None)


def test_a_selected_posture_is_named_as_the_plane_in_effect(store):
    settings_db.put_category("product", {"posture": "companion_wave1"})
    view = config_resolve.explain("memory.recall_enabled")
    posture = next(layer for layer in view["layers"] if layer["plane"] == "posture")
    assert posture["source"] == "product.posture:companion_wave1" and posture["value"] is True
    assert view["value"] is True and view["supplied_by"] == "posture" and view["saved"] is False
    code, out, _ = _run(["config", "get", "memory.recall_enabled", "--explain"])
    assert code == EXIT_OK and "saved: false" in out and "the selected posture" in out


def test_an_environment_variable_reports_layers_never_a_value(store):
    home = store / "home"
    home.mkdir()
    (home / ".env").write_text(f"NERVA_ADMIN_TOKEN={SECRET}\nNERVA_RATE_LIMIT=60\n", encoding="utf-8")
    environ = {"JARVIS_USER_HOME": str(home), "NERVA_RATE_LIMIT": "30"}
    view = config_resolve.explain("JARVIS_RATE_LIMIT", environ)
    assert view["name"] == "NERVA_RATE_LIMIT" and view["set"] and view["supplied_by"] == "process environment"
    planes = {layer["plane"]: layer.get("applies") for layer in view["layers"]}
    assert planes["process environment"] is True and planes["data-home .env"] is False
    assert any(layer["plane"] == "default" and layer["value"] == 120 for layer in view["layers"])
    code, out, err = _run(["config", "get", "NERVA_ADMIN_TOKEN", "--explain"], environ)
    assert code == EXIT_OK and "set  (supplied by: data-home .env)" in out
    assert SECRET not in out + err
    code, out, _ = _run(["config", "get", "NERVA_ADMIN_TOKEN", "--explain", "--json"], environ)
    assert SECRET not in out and json.loads(out)["kind"] == "environment"


def test_an_unknown_prefixed_name_is_said_to_be_unread(store):
    code, out, _ = _run(["config", "get", "NERVA_NOT_A_THING", "--explain"])
    assert code == EXIT_OK and "nothing in this build reads it" in out


def test_an_agent_field_comes_from_the_registry(store):
    view = config_resolve.explain("agents.jarvis.model")
    assert view["supplied_by"] == "agents.yaml" and isinstance(view["value"], str)
    assert config_resolve.explain("agents.jarvis.secret_field") is None
    assert config_resolve.explain("agents.nobody.model") is None


def test_an_unknown_setting_fails_with_a_suggestion(store):
    code, _, err = _run(["config", "get", "llm.tool_loop_max_iteration", "--explain"])
    assert code == EXIT_FAILED and "did you mean llm.tool_loop_max_iterations" in err
    assert config_resolve.explain("x" * 600) is None


# ── review of 93047542: M2, m2, m3, m4 and the nits ─────────────────────────────────────

TOKEN = "sk-live-abcdefghijklmnopqrstuvwxyz0123456789"


def test_config_get_explain_masks_a_credential_leaf(store):
    # review r3
    settings_db.put_category("mcp", {"servers": [{"name": "remote", "url": "https://mcp.example/sse",
                                                  "headers": {"Authorization": f"Bearer {TOKEN}"}}]})
    code, out, err = _run(["config", "get", "mcp.servers", "--explain"])
    assert code == EXIT_OK, err
    assert TOKEN not in out and "remote" in out
    assert TOKEN not in json.dumps(config_resolve.explain("mcp.servers"))


def test_a_declared_agents_category_setting_can_be_explained(store):
    # review r4a
    assert ("agents", "agent_timeout_seconds") in settings_db._SPEC
    code, out, err = _run(["config", "get", "agents.agent_timeout_seconds", "--explain"])
    assert code == EXIT_OK, err
    assert config_resolve.explain("agents.agent_timeout_seconds")["kind"] == "setting"


def test_explain_never_carries_an_environment_variables_value(store, monkeypatch):
    # review r4b / m3
    monkeypatch.setenv("H248R_PRIVATE_HOST", "lms.internal-only.example")
    settings_db.put_category("llm", {"lm_studio_url": "http://${env:H248R_PRIVATE_HOST}:1234"})
    view = config_resolve.explain("llm.lm_studio_url")
    assert "internal-only" not in repr(view)
    assert view["value"] == "http://${env:H248R_PRIVATE_HOST}:1234" and view["expands"] is True
    code, out, _ = _run(["config", "get", "llm.lm_studio_url", "--explain"])
    assert "internal-only" not in out and "expanded" in out


def test_managed_env_pins_are_read_through_the_trust_checks(store, monkeypatch):
    # review m4: an untrusted managed directory pins nothing in the view
    directory = store / "etc-nerva"
    directory.mkdir()
    (directory / ".env").write_text("NERVA_RATE_LIMIT=1\n", encoding="utf-8")
    environ = {"NERVA_MANAGED_DIR": str(directory)}
    seen = []
    real = managed_scope.scope

    def spy(env=None):
        seen.append(env)
        return real(env)

    monkeypatch.setattr(managed_scope, "scope", spy)
    config_resolve.explain("NERVA_RATE_LIMIT", environ)
    assert seen and seen[0] == environ


def test_a_typed_name_is_printed_plain(store):
    view = config_resolve.explain("NERVA_\x1b[31mX", {})
    assert "\x1b" not in view["name"]


def test_the_cli_and_explain_share_one_secret_rule():
    from agents.cli import nerva

    for (category, key), spec in list(settings_db._SPEC.items())[:200]:
        row = {"category": category, "key": key, "kind": spec.get("kind", "")}
        assert nerva._is_secret(row) == settings_db.secret_for_view(category, key, spec.get("kind", ""))


# ── H248 acceptance: a key changed and removed while the hub runs ───────────────────────
# Every reader of one setting (the store readers, the views, `nerva config get`, the
# runtime settings the hub reloads every 30 s and the effective-value view) gets the same
# value after the reload, and the view names the plane that supplied it: the declared
# default, the owner's store or the administrator's pin.

_EDITS = itertools.count(1)


@pytest.fixture
def managed(store, monkeypatch):
    directory = store / "etc-nerva"
    directory.mkdir()
    monkeypatch.setenv("NERVA_MANAGED_DIR", str(directory))
    # a test process (a non-root CI runner) owns its temp folder: trusted here only
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)
    monkeypatch.setattr(settings_db, "_LAST_VALID_PIN", {})
    managed_scope.invalidate()
    saved = env_config.pinned_environment()
    yield directory
    env_config.pin_environment(saved)
    managed_scope.invalidate()
    os.environ.pop("JARVIS_MANAGED_DIR", None)


def _edit_pins(directory, text: str | None) -> None:
    """The administrator edits (with None: deletes) the managed config.yaml while the hub
    runs. Nothing is invalidated: readers notice the edit by the file's stat signature,
    which a distinct modification time keeps fresh even within one clock tick."""
    path = directory / "config.yaml"
    if text is None:
        path.unlink()
        return
    path.write_text(text, encoding="utf-8")
    stamp = (1_700_000_000 + next(_EDITS)) * 1_000_000_000
    os.utime(path, ns=(stamp, stamp))


def _hub():
    from agents.core import orchestrator as orch_mod

    hub = orch_mod.Orchestrator.__new__(orch_mod.Orchestrator)
    hub._runtime_settings = {}
    hub._env_ref_snapshot = {}
    return hub


def _every_reader(hub, category: str, key: str) -> tuple[dict, dict]:
    """What each reader of one setting gets once the hub has reloaded its runtime settings
    (what its settings watcher does every 30 s), and the effective-value view."""
    hub.load_runtime_settings()
    seen = _every_reader_but_the_hub(category, key)
    seen["hub runtime settings"] = hub.get_setting(f"{category}.{key}")
    return seen, config_resolve.explain(f"{category}.{key}")


def _every_reader_but_the_hub(category: str, key: str) -> dict:
    name = f"{category}.{key}"
    view = config_resolve.explain(name)
    code, out, err = _run(["config", "get", name])
    assert code == EXIT_OK, err
    # a settings page's row holds what is saved, and what is in effect when a posture decides
    page = {"settings_db.get_category": settings_db.get_category(category),
            "settings_db.get_all": settings_db.get_all()[category]}
    rows = {reader: next(r for r in group if r["key"] == key) for reader, group in page.items()}
    return {
        **{reader: row.get("in_effect", row["value"]) for reader, row in rows.items()},
        "settings_db.get_value": settings_db.get_value(category, key),
        "settings_db.read_setting": settings_db.read_setting(category, key)[1],
        "nerva config get": json.loads(out),
        "config_resolve.explain": view["value"],
    }


def test_a_key_changed_and_removed_while_running_has_one_winner_for_every_reader(managed):
    hub = _hub()
    name = "llm.cloud_fallback"
    declared = settings_db._SPEC[("llm", "cloud_fallback")]["value"]

    def agree(value, plane: str) -> None:
        seen, view = _every_reader(hub, "llm", "cloud_fallback")
        assert seen == dict.fromkeys(seen, value), f"every reader should get {value!r} from {plane}"
        assert view["supplied_by"] == plane, view
        code, out, err = _run(["config", "get", name, "--explain"])
        assert code == EXIT_OK, err
        assert f"= {json.dumps(value)}  (supplied by: {plane})" in out and f"← {plane}" in out, out

    agree(declared, "default")
    assert _run(["config", "set", name, "always"])[0] == EXIT_OK             # the owner changes it
    agree("always", "store")
    _edit_pins(managed, "llm:\n  cloud_fallback: never\n")                 # the administrator pins it
    agree("never", "managed")
    _edit_pins(managed, "llm:\n  cloud_fallback: Never\n")                 # ... then mistypes the pin:
    agree("never", "managed")                                                # the last valid pin stays
    _edit_pins(managed, None)                                                # the administrator removes it
    agree("always", "store")
    assert _run(["config", "unset", name])[0] == EXIT_OK                     # the owner removes the change
    agree(declared, "default")


def _forget(monkeypatch) -> None:
    """What this process remembers of the administrator's files is gone, as in a process of
    its own; the settings store and the files stay."""
    monkeypatch.setattr(settings_db, "_LAST_VALID_PIN", {})
    managed_scope.invalidate()


_CLI = """
import json, sys
from agents.core import managed_scope
managed_scope._TRUST_ANY_OWNER_FOR_TESTS = True      # the test's folder is not root's
from agents.cli.nerva import main
for argv in json.loads(sys.argv[1]):
    if main(argv):
        sys.exit(1)
"""


def _separate_process(store, *commands: list[str]) -> list[str]:
    """What ``nerva`` prints for each of *commands* in one new process on the same profile."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("JARVIS_", "NERVA_", "PYTEST_"))}
    env |= {"JARVIS_HOME": str(store / "data"), "NERVA_MANAGED_DIR": str(store / "etc-nerva"),
            "JARVIS_USER_HOME": str(store / "home"), "PYTHONIOENCODING": "utf-8"}
    done = subprocess.run([sys.executable, "-c", _CLI, json.dumps(commands)], env=env, capture_output=True,
                          cwd=Path(settings_db.__file__).parents[2], encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout.splitlines()


def test_a_separate_process_agrees_with_the_hub_after_a_pin_becomes_invalid(managed, monkeypatch):
    """The hub keeps the last valid pin when the administrator mistypes it, and leaves a record
    of the pins it applies in the profile's settings store, so that a `nerva` process, which
    never read the valid pin, gives the same value and says where it comes from."""
    monkeypatch.setattr(settings_db, "DB_PATH", managed.parent / "data" / "settings.db")
    hub, name = _hub(), "llm.cloud_fallback"
    settings_db.put_category("llm", {"cloud_fallback": "always"})
    _edit_pins(managed, "llm:\n  cloud_fallback: never\n")
    assert set(_every_reader(hub, "llm", "cloud_fallback")[0].values()) == {"never"}
    _edit_pins(managed, "llm:\n  cloud_fallback: Never\n")
    assert set(_every_reader(hub, "llm", "cloud_fallback")[0].values()) == {"never"}
    plain, *explained = _separate_process(managed.parent, ["config", "get", name],
                                          ["config", "get", name, "--explain"])
    assert json.loads(plain) == "never"
    text = "\n".join(explained)
    assert '= "never"  (supplied by: managed)' in text and "the last valid pin applies" in text, text
    assert config_resolve.RECORDED_PIN in text and '"always"' in text       # the owner's own value stays shown

    _forget(monkeypatch)                                                     # the same, in this process
    assert set(_every_reader_but_the_hub("llm", "cloud_fallback").values()) == {"never"}
    _edit_pins(managed, None)                                                # the pin is removed
    assert set(_every_reader(hub, "llm", "cloud_fallback")[0].values()) == {"always"}
    _edit_pins(managed, "llm:\n  cloud_fallback: Never\n")                 # a new pin, never valid:
    assert set(_every_reader(hub, "llm", "cloud_fallback")[0].values()) == {"always"}     # the old one
    _forget(monkeypatch)                                                     # does not come back, in the
    assert set(_every_reader_but_the_hub("llm", "cloud_fallback").values()) == {"always"}     # hub or outside
    view = config_resolve.explain(name)
    pin = next(layer for layer in view["layers"] if layer["plane"] == "managed")
    assert not pin["applies"] and pin["note"] == config_resolve.UNAPPLIED_PIN and "Never" not in pin["note"]


def test_a_managed_file_that_no_longer_parses_reads_the_same_inside_and_outside_the_hub(managed, monkeypatch):
    settings_db.put_category("llm", {"cloud_fallback": "always"})
    _edit_pins(managed, "llm:\n  cloud_fallback: never\n")
    hub = _hub()
    assert set(_every_reader(hub, "llm", "cloud_fallback")[0].values()) == {"never"}
    _edit_pins(managed, "llm: [\n")
    assert set(_every_reader(hub, "llm", "cloud_fallback")[0].values()) == {"never"}
    _forget(monkeypatch)
    assert set(_every_reader_but_the_hub("llm", "cloud_fallback").values()) == {"never"}
    view = config_resolve.explain("llm.cloud_fallback")
    assert view["supplied_by"] == "managed"
    assert config_resolve.RECORDED_PIN in [layer.get("note") for layer in view["layers"]]


def test_an_agents_pinned_field_reads_the_same_outside_the_hub_after_the_pin_becomes_invalid(managed, monkeypatch):
    """An agent's policy is pinned in the same file (H498). The hub's router keeps the last valid one
    after a typo or a file that no longer parses, and `nerva` gives that one, not agents.yaml's."""
    from agents.core import managed_agents
    from agents.core.llm.hybrid_router import registry_policy

    monkeypatch.setattr(managed_agents, "_LAST_VALID", {})
    monkeypatch.setattr(settings_db, "DB_PATH", managed.parent / "data" / "settings.db")
    monkeypatch.setenv("H248_POLICY", "local")
    hub, name = _hub(), "agents.vision.llm_policy"
    declared = config_resolve.explain(name)["value"]
    assert declared != "local"
    good, half = "agents: {vision: {llm_policy: local}}\n", "agents: {vision: {llm_policy: Local, tools: [file_read]}}\n"

    def hub_then_outside(text: str | None) -> tuple[str, dict]:
        _edit_pins(managed, text)
        hub.load_runtime_settings()
        inside = registry_policy("vision")
        _forget(monkeypatch)
        monkeypatch.setattr(managed_agents, "_LAST_VALID", {})
        return inside, config_resolve.explain(name)

    for broken in (half, "agents: [\n"):
        _edit_pins(managed, good)
        hub.load_runtime_settings()
        inside, view = hub_then_outside(broken)
        assert inside == view["value"] == registry_policy("vision") == "local", broken
        assert view["supplied_by"] == "managed" and view["layers"][0]["value"] == declared
        assert view["layers"][-1]["note"] == config_resolve.RECORDED_PIN
    _edit_pins(managed, good)
    hub.load_runtime_settings()
    _edit_pins(managed, half)
    hub.load_runtime_settings()
    assert config_resolve.explain(name)["layers"][-1]["note"] == config_resolve.KEPT_PIN       # the hub's own view
    text = "\n".join(_separate_process(managed.parent, ["config", "get", name, "--explain"]))
    assert f'{name} = "local"  (supplied by: managed)' in text and config_resolve.RECORDED_PIN in text, text

    _edit_pins(managed, "agents: {vision: {tools: [file_read]}}\n")           # the field's pin is removed
    hub.load_runtime_settings()
    inside, view = hub_then_outside(half)                                      # a new one, never valid
    assert inside == view["value"] == declared and view["supplied_by"] == "agents.yaml"

    _edit_pins(managed, "agents: {vision: {llm_policy: '${H248_POLICY}'}}\n")   # the administrator's variable
    hub.load_runtime_settings()
    inside, view = hub_then_outside(half)
    assert inside == registry_policy("vision") == "local"
    assert view["value"] == view["layers"][-1]["value"] == config_resolve.MASK
    assert "sealed" in settings_db._pin_record()["agents.vision"]


def test_the_task_models_follow_the_pin_every_other_reader_gets(managed, monkeypatch):
    """The model of a background task is read by a reader of its own (``nerva config task-models``
    and the hub's side calls), as is a background route: both keep the last valid pin too."""
    from agents.core.llm.auxiliary_routes import saved_routes

    route = {"provider": "gemini", "model": "gemini-pinned"}
    settings_db.put_category("llm", {"auxiliary_models": {"session_title": "owner-model"}})
    pins = {"llm": {"auxiliary_models": {"session_title": "pinned-model"}, "auxiliary_routes": {"compression": route}}}
    hub = _hub()

    def agree() -> None:
        assert settings_db.get_value("llm", "auxiliary_models") == {"session_title": "pinned-model"}
        code, out, err = _run(["config", "task-models", "--json"])
        assert code == EXIT_OK, err
        row = next(row for row in json.loads(out) if row["task"] == "session_title")
        assert (row["model"], row["source"]) == ("pinned-model", "managed setting")
        assert saved_routes() == ({"compression": route}, {"compression"})
        assert settings_db.get_value("llm", "auxiliary_routes") == {"compression": route}

    _edit_pins(managed, json.dumps(pins))
    hub.load_runtime_settings()
    agree()
    for broken in ("llm:\n  auxiliary_models: 7\n  auxiliary_routes: 7\n", "llm: [\n"):
        _edit_pins(managed, json.dumps(pins))
        hub.load_runtime_settings()
        _edit_pins(managed, broken)
        hub.load_runtime_settings()
        agree()                                    # in the hub
        _forget(monkeypatch)
        agree()                                    # and in a process that never read the valid pin


def test_the_record_of_the_pins_is_written_only_when_it_changes_and_never_holds_a_secret_in_the_clear(
        managed, monkeypatch):
    category, key = next((c, k) for (c, k), spec in settings_db._SPEC.items()
                         if k in settings_db.SECRET_KEYS and spec["kind"] in ("text", "password", "secret"))
    monkeypatch.setenv("H248_PINNED", SECRET)
    _edit_pins(managed, f"llm:\n  cloud_fallback: never\n{category}:\n  {key}: '${{H248_PINNED}}'\n")
    hub = _hub()
    hub.load_runtime_settings()
    files = list(settings_db.DB_PATH.parent.glob("settings.db*"))
    assert files and not any(SECRET.encode() in p.read_bytes() for p in files)
    writes = []
    real = settings_db._write_pin_record
    monkeypatch.setattr(settings_db, "_write_pin_record", lambda *a: (writes.append(a), real(*a)))
    hub.load_runtime_settings()
    hub.load_runtime_settings()
    assert writes == []
    _edit_pins(managed, f"llm:\n  cloud_fallback: Never\n{category}:\n  {key}: [1]\n")
    _forget(monkeypatch)
    assert settings_db.get_value("llm", "cloud_fallback") == "never"
    assert settings_db.get_value(category, key) == SECRET                    # readable, not in the clear
    assert SECRET not in json.dumps(config_resolve.explain(f"{category}.{key}"))


def test_a_running_hub_records_its_pins_again_when_the_store_lost_the_record(managed, monkeypatch):
    """A settings store that was put back from a copy, or lost its record, under a running hub gets
    the pins in force again at the next load. A record the hub cannot fill is not rewritten on
    every load."""
    hub = _hub()
    _edit_pins(managed, "llm:\n  cloud_fallback: never\n")
    hub.load_runtime_settings()
    copy = settings_db.DB_PATH.with_name("copy.db")

    def meta(sql: str, *args) -> None:
        conn = settings_db.get_conn()
        with conn:
            conn.execute(sql, args)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()

    def put_back_an_older_copy() -> None:
        meta("UPDATE settings_meta SET value=? WHERE key='pins_in_force'",
             json.dumps({"llm.cloud_fallback": {"source": str(managed / "config.yaml"), "value": "on-demand"}}))
        copy.write_bytes(settings_db.DB_PATH.read_bytes())
        for path in settings_db.DB_PATH.parent.glob(settings_db.DB_PATH.name + "-*"):
            path.unlink()
        os.replace(copy, settings_db.DB_PATH)

    for lose in (lambda: meta("DELETE FROM settings_meta WHERE key='pins_in_force'"),
                 lambda: meta("UPDATE settings_meta SET value='{' WHERE key='pins_in_force'"),
                 put_back_an_older_copy):
        lose()
        hub.load_runtime_settings()
        assert settings_db._recorded_pins()["llm.cloud_fallback"].value == "never"

    writes = []
    real = settings_db._write_pin_record
    monkeypatch.setattr(settings_db, "_write_pin_record", lambda *a: (writes.append(a), real(*a)))
    monkeypatch.setattr(settings_db, "_pin_entry", lambda *a: 1 / 0)         # nothing can be encrypted
    meta("DELETE FROM settings_meta WHERE key='pins_in_force'")
    for _ in range(3):
        hub.load_runtime_settings()
    assert len(writes) == 1 and settings_db._recorded_pins() == {}


def test_a_posture_gives_every_reader_the_forced_value(managed):
    """The selected posture forces a value for every reader; the administrator's pin beats it,
    removing the pin while the hub runs hands the setting back to the posture, and deselecting
    the posture hands it back to the owner. What the owner saved is never written over."""
    from agents.core import product_posture

    hub = _hub()
    category, key = "memory", "recall_enabled"
    name = f"{category}.{key}"
    declared = settings_db._SPEC[(category, key)]["value"]
    forced = product_posture.WAVE1_FLAGS[name]
    assert forced != declared
    settings_db.put_category("product", {"posture": "companion_wave1"})

    def agree(value, plane: str) -> None:
        seen, view = _every_reader(hub, category, key)
        assert seen == dict.fromkeys(seen, value) and view["supplied_by"] == plane, (seen, view)
        assert settings_db.read_settings(category, [key]) == {key: value}
        assert settings_db.read_setting(category, key, readonly=True) == (True, value)
        code, out, err = _run(["config", "get", name, "--explain"])
        assert code == EXIT_OK, err
        assert f"= {json.dumps(value)}  (supplied by: {plane})" in out and f"← {plane}" in out, out
        assert ("saved: false" in out) is (plane == "posture"), out
        exported = settings_db.export_settings()["settings"].get(category, {})
        assert exported.get(key, declared) == declared
        assert settings_db.read_raw_setting(category, key) == (True, declared)

    agree(forced, "posture")
    code, out, err = _run(["config", "set", name, json.dumps(declared)])
    assert code == EXIT_OK and "not in effect now: the selected posture forces true" in out, out + err
    _edit_pins(managed, f"{category}:\n  {key}: {json.dumps(declared)}\n")
    agree(declared, "managed")                             # the pin beats the posture everywhere
    _edit_pins(managed, None)                              # the administrator removes the pin
    agree(forced, "posture")
    settings_db.put_category("product", {"posture": "off"})    # the owner deselects the posture
    agree(declared, "default")
    _edit_pins(managed, "product:\n  posture: companion_wave1\n")
    agree(forced, "posture")                               # an administrator's posture counts too


def test_safe_mode_turns_the_posture_off_for_every_reader(managed, monkeypatch):
    settings_db.put_category("product", {"posture": "companion_wave1"})
    monkeypatch.setenv("JARVIS_SAFE_MODE", "1")
    seen, view = _every_reader(_hub(), "memory", "recall_enabled")
    assert set(seen.values()) == {False} and view["supplied_by"] == "default"


def test_a_dotenv_key_changed_and_removed_while_running_agrees_after_the_restart(tmp_path, monkeypatch):
    """The .env files are read once per process: an edit reaches the hub's readers at its
    next start (its successor environment and a fresh load), and from then on the hub's
    environment, its provenance table, the load's prediction and the effective-value view
    agree on the value and on the layer that supplies it."""
    from agents.core import env_alias
    from agents.core import env_provenance as ep

    repo, home = tmp_path / "repo" / ".env", tmp_path / "home" / ".env"
    home.parent.mkdir()
    monkeypatch.setattr(ep, "REPO_ENV_FILE", repo)                 # no repo .env here
    monkeypatch.setenv("JARVIS_USER_HOME", str(home.parent))
    for key in ("JARVIS_OLLAMA_URL", "NERVA_OLLAMA_URL", env_alias.MARKER):
        monkeypatch.setenv(key, "")                                # recorded even when unset, so
        monkeypatch.delenv(key)                                    # what a load sets is taken back
    for state in ("_TABLE", "_FILES", "_LOADED", "_NOT_SET"):
        monkeypatch.setattr(ep, state, type(getattr(ep, state))())
    monkeypatch.setattr(ep, "_PROBLEMS", [])

    def start() -> None:
        """A hub (re)starts: the environment a self-restart hands it, then its load."""
        shell = ep.successor_environ(os.environ)
        for key in ("JARVIS_OLLAMA_URL", "NERVA_OLLAMA_URL"):
            if key not in shell:
                os.environ.pop(key, None)
        monkeypatch.setattr(ep, "_LOADED", {})                     # a new process remembers no load
        ep.load_layered_env(repo, home)

    def agree(value: str | None, layer: str | None) -> None:
        shell = ep.successor_environ(os.environ)                   # what `nerva` sees from its shell
        view = config_resolve.explain("NERVA_OLLAMA_URL", shell)
        row = ep.provenance().get("JARVIS_OLLAMA_URL")             # the name the hub reads (RB-2)
        assert os.environ.get("JARVIS_OLLAMA_URL") == value == ep.hub_value("NERVA_OLLAMA_URL", shell)
        assert (row or {}).get("layer") == layer
        nobody = "default" if any(row["plane"] == "default" for row in view["layers"]) else "unset"
        assert view["supplied_by"] == (ep.LABELS[layer] if layer else nobody) and view["set"] is bool(layer)

    first, second = "http://127.0.0.1:11434", "http://127.0.0.1:11435"
    home.write_text(f"NERVA_OLLAMA_URL={first}\n", encoding="utf-8")
    start()
    agree(first, ep.USER_ENV)
    home.write_text(f"NERVA_OLLAMA_URL={second}\n", encoding="utf-8")   # the owner edits it while
    assert os.environ["JARVIS_OLLAMA_URL"] == first                        # the hub runs: it keeps
    start()                                                                # what it loaded until
    agree(second, ep.USER_ENV)                                             # its next start
    home.write_text("# NERVA_OLLAMA_URL removed\n", encoding="utf-8")     # the owner removes it
    start()
    agree(None, None)


def _loose_values() -> dict[str, object]:
    """For each setting safe mode tightens, a value looser than the one that ships."""
    from agents.core import safe_mode

    out: dict[str, object] = {}
    for name, rule in safe_mode.FORCED_SETTINGS.items():
        shipped = safe_mode.shipped_default(name)
        if rule == "subset":
            out[name] = [*shipped, "h248_extra_tool"]
        elif isinstance(rule, tuple):
            out[name] = rule[-1]
        else:
            out[name] = not shipped if isinstance(shipped, bool) else shipped + 1
    return out


def test_explain_names_what_a_hub_in_safe_mode_uses_instead(managed, monkeypatch):
    """A hub started in safe mode takes the stricter value of some settings. --explain says which
    value that is, for every setting where it differs, and it is the one such a hub has."""
    from agents.core import safe_mode

    for name in (*safe_mode.FORCED_SETTINGS, *safe_mode.ABSENT_SETTINGS):       # as shipped: nothing to say
        assert "safe_mode" not in config_resolve.explain(name), name
    loose = _loose_values()
    monkeypatch.setattr(settings_db, "validate_category", lambda *a, **k: [])      # no limit of a kind here
    for name, value in loose.items():
        settings_db.put_category(name.split(".")[0], {name.split(".", 1)[1]: value})
    settings_db.put_category("autonomy", {"agent_modes": {"jarvis": "auto", "friday": "ask"}})
    names = [*loose, "autonomy.agent_modes", "memory.recall_enabled", "llm.tool_loop_max_iterations"]
    normal = {name: config_resolve.explain(name) for name in names}
    monkeypatch.setenv("JARVIS_SAFE_MODE", "1")
    hub = _hub()
    hub.load_runtime_settings()
    differs = set()
    for name, view in normal.items():
        inside = hub._runtime_settings.get(name)
        assert view.get("safe_mode", {"value": view["value"]}) == {"value": inside}, name
        if "safe_mode" in view:
            assert inside != view["value"], name
            differs.add(name)
    assert {"llm.cloud_fallback", "product.posture", "autonomy.agent_modes", "llm.guest_tools"} <= differs
    assert "memory.recall_enabled" in differs                    # the posture forced it, and safe mode turns that off
    assert "llm.tool_loop_max_iterations" not in differs
    monkeypatch.delenv("JARVIS_SAFE_MODE")
    code, out, err = _run(["config", "get", "llm.cloud_fallback", "--explain"])
    shipped = safe_mode.shipped_default("llm.cloud_fallback")
    assert code == EXIT_OK and f"a hub started in safe mode uses {json.dumps(shipped)}" in out, out + err


def test_the_safe_mode_line_never_shows_what_a_reference_stands_for(managed, monkeypatch):
    monkeypatch.setenv("H248_TOOLS", "h248_hidden_tool")
    settings_db.put_category("llm", {"guest_tools": ["${env:H248_TOOLS}"]})
    assert settings_db.get_value("llm", "guest_tools") == ["h248_hidden_tool"]
    view = config_resolve.explain("llm.guest_tools")
    assert view["safe_mode"] == {} and "h248_hidden_tool" not in json.dumps(view)
    code, out, _ = _run(["config", "get", "llm.guest_tools", "--explain"])
    assert code == EXIT_OK and "a hub started in safe mode uses a stricter value" in out, out


def test_a_setting_safe_mode_drops_is_said_to_be_left_out(managed):
    settings_db.get_category("learning")
    conn = settings_db.get_conn()                    # no declaration: only a store from elsewhere has the row
    with conn:
        conn.execute("INSERT INTO settings (category, key, value) VALUES ('learning', 'auto_promote', 'true')")
    conn.close()
    assert config_resolve.explain("learning.auto_promote")["safe_mode"] == {"left_out": True}
    code, out, _ = _run(["config", "get", "learning.auto_promote", "--explain"])
    assert code == EXIT_OK and "a hub started in safe mode leaves it out" in out, out
