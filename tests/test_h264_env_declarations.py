"""H264 — every public environment variable has a purpose, a type, a default and says what
it applies to, and a variable without one cannot be added unnoticed.

Read through ``nerva config env`` (the list a person sees) over the registry this checkout's
generator writes; the declared defaults are held against the real readers.
"""

from __future__ import annotations

import io
import json
import os
from types import SimpleNamespace

import pytest

from agents.cli.nerva import EXIT_OK, Context, main
from agents.core import env_alias, env_config, env_provenance, env_registry, owner_config
from scripts import env_registry_reviewed as reviewed
from scripts import gen_env_registry as gen
from tests import env_registry_built


@pytest.fixture(autouse=True)
def built_registry(monkeypatch, tmp_path):
    env_registry_built.use(monkeypatch, tmp_path)
    yield
    env_registry_built.clear()


def _run(argv, tmp_path, dotenv="", **environ):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (home / ".env").write_text(dotenv, encoding="utf-8")
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={"JARVIS_USER_HOME": str(home), **environ}, out=out, err=err, inp=io.StringIO(""),
                  client_factory=lambda env: None)
    code = main(argv, context=ctx)
    return code, out.getvalue(), err.getvalue()


def _rows(tmp_path, **environ):
    code, out, err = _run(["config", "env", "--json"], tmp_path, **environ)
    assert code == EXIT_OK, err
    return json.loads(out)


# ── every key, every field ───────────────────────────────────────────────────


def test_every_public_key_declares_its_purpose_type_default_and_applicability(tmp_path):
    rows = _rows(tmp_path)["variables"]
    assert len(rows) == len(env_registry.entries()) > 400
    lacking = {}
    for row in rows:
        applies = row["applies"]
        missing = [what for what, held in (
            ("purpose", len(row["purpose"].split()) >= 4),
            ("type", row["type"] in reviewed.TYPES),
            ("default", (row.get("default") is not None) != bool(row["default_rule"])),
            ("feature", bool(applies.get("feature"))),
            ("condition", bool(applies.get("when"))),
            ("platform", set(applies.get("platform", "").split(", ")) <= reviewed.PLATFORMS),
            ("restart", applies.get("takes_effect") in reviewed.EFFECTS.values()),
            ("place", applies.get("set_in") in reviewed.SET_IN.values())) if not held]
        if missing:
            lacking[row["name"]] = missing
    assert not lacking


def test_a_literal_default_has_the_type_it_is_listed_with():
    python = {"flag": bool, "int": int, "float": (int, float)}
    for name, entry in env_registry.entries().items():
        value = entry["default"]
        if value is not None:
            assert isinstance(value, python.get(entry["type"], str)), (name, entry["type"], value)
            assert isinstance(value, bool) == (entry["type"] == "flag"), (name, value)
            assert value != "(computed)", name


def test_a_sentence_for_a_default_says_none_or_computed_and_a_key_shows_no_literal():
    for name, entry in env_registry.entries().items():
        if entry["default_rule"]:
            assert entry["default_rule"].startswith(("none", "computed: ")), (name, entry["default_rule"])
        if entry["type"] == "credential":
            assert entry["default"] is None and entry["default_rule"], name


def test_the_text_list_shows_the_type_what_holds_unset_and_what_it_applies_to(tmp_path):
    code, out, err = _run(["config", "env"], tmp_path)
    assert code == EXIT_OK, err
    lines = out.splitlines()

    def shown(name):
        at = next(i for i, line in enumerate(lines) if line.startswith(f"  ○ {name}  "))
        return lines[at] + "\n" + lines[at + 1]

    assert "(none: no cap)" in shown("NERVA_BUDGET_MAX_TOKENS") and "int · Spending limits" in shown("NERVA_BUDGET_MAX_TOKENS")
    assert "(default 60)" in shown("NERVA_TERMINAL_TIMEOUT_S")
    assert "a change takes effect at once when changed in Nerva" in shown("NERVA_TERMINAL_TIMEOUT_S")
    assert "macos only" in shown("NERVA_DESKTOP_BACKGROUND_THROTTLING")
    assert "set it in the process environment only" in shown("NERVA_HUB_URL")
    assert "a .env file" not in shown("NERVA_FILE_ROOTS")                # the usual place goes without saying


def test_config_get_explain_shows_the_same_for_one_variable(tmp_path):
    code, out, err = _run(["config", "get", "NERVA_VRAM_TOTAL_MB", "--explain"], tmp_path)
    assert code == EXIT_OK, err
    assert "unset: computed: what the graphics card reports, else 24576" in out
    assert "  int · Local models" in out and "after a restart of the hub" in out
    code, out, _ = _run(["config", "get", "NERVA_VRAM_TOTAL_MB", "--explain", "--json"], tmp_path)
    assert json.loads(out)["applies"]["feature"] == "Local models"


# ── the list is complete ─────────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["NERVA_HUB_URL", "NERVA_WORKSPACE", "NERVA_WORKSPACE_SSO_HEADER", "NERVA_PUBLIC_PROFILE",
                                  "NERVA_ROLE_VISION_MODEL", "NERVA_TERMINAL_SSH_HOSTS", "NERVA_DESKTOP_HUB", "NERVA_UID",
                                  "DEV_MODE", "AUTONOMY_OWNER_CHAT_ID", "FISH_AUDIO_URL", "NERVA_SKIN",
                                  "OPENAI_BASE_URL", "GEMINI_API_KEYS", "Z_AI_API_KEY", "BACKUP_DIR", "PARALLEL_SEARCH_MODE"])
def test_a_variable_the_code_reads_is_listed_and_never_called_unread(tmp_path, name):
    doc = _rows(tmp_path, **{name: "x"})
    assert next(row for row in doc["variables"] if row["name"] == name)["set"]
    assert name not in {item["name"] for item in doc["unread"]}


def test_every_variable_nerva_itself_can_set_is_listed():
    assert {target.shown for target in owner_config.variables()} <= set(env_registry.entries())


def test_a_name_left_out_has_a_reason_and_is_not_also_listed():
    assert all(len(why.split()) >= 4 for why in reviewed.NOT_PUBLIC.values())
    assert not set(reviewed.NOT_PUBLIC) & set(env_registry.entries())


# ── drift ────────────────────────────────────────────────────────────────────


@pytest.fixture
def also_reads(monkeypatch, tmp_path):
    """The checkout plus one file with the given text."""
    real = gen._source_files

    def add(text):
        path = tmp_path / "newcomer.py"
        path.write_text(text, encoding="utf-8")
        monkeypatch.setattr(gen, "_source_files", lambda root: [*real(root), path])

    return add


@pytest.mark.parametrize("read", ['os.environ["BRAND_NEW_KNOB"]', 'os.getenv("BRAND_NEW_KNOB", "x")',
                                  'env_int("BRAND_NEW_KNOB", 5)', '"BRAND_NEW_KNOB" in self.environ',
                                  'env_flag(KNOB)', 'env_plain("BRAND_NEW_KNOB")', 'reference_in_env("BRAND_NEW_KNOB")'])
def test_a_new_variable_without_a_declaration_fails_the_generator(also_reads, capsys, read):
    also_reads(f'KNOB = "BRAND_NEW_KNOB"\nvalue = {read}\n')
    with pytest.raises(gen.Undeclared) as refused:
        gen.build()
    text = str(refused.value)
    assert "BRAND_NEW_KNOB: put it in an area" in text and "BRAND_NEW_KNOB: say what it is for" in text
    assert {line.split(":")[0].strip() for line in text.splitlines()[1:-1]} == {"BRAND_NEW_KNOB"}
    before = gen.OUT.read_bytes()
    assert gen.main([]) == 1 and gen.OUT.read_bytes() == before          # nothing is written
    assert "BRAND_NEW_KNOB" in capsys.readouterr().err


def test_a_setting_an_adopted_provider_may_read_is_found(monkeypatch):
    """Its code is not scanned: the compat ``os`` shows it only the names of this table."""
    from agents.vendor.hermes_compat import os_env

    monkeypatch.setitem(os_env.ALLOWED, "exa", frozenset({"EXA_SEARCH_DEPTH"}))
    with pytest.raises(gen.Undeclared, match="EXA_SEARCH_DEPTH: put it in an area"):
        gen.build()


def test_a_nerva_name_that_only_a_table_holds_is_found_too(also_reads):
    also_reads('for name in ("NERVA_FROM_A_TABLE",):\n    print(name)\n')
    with pytest.raises(gen.Undeclared, match="NERVA_FROM_A_TABLE"):
        gen.build()


@pytest.mark.parametrize("line", ['value = read("JARVIS_VLM_FROM_A_HELPER")', 'NAME = "JARVIS_VLM_FROM_A_HELPER"'])
def test_a_new_member_of_a_run_time_family_is_found_however_it_is_read(also_reads, line):
    """Half of these are read through a helper of the model roles, not by a typed getter."""
    also_reads(line + "\n")
    with pytest.raises(gen.Undeclared, match="NERVA_VLM_FROM_A_HELPER: say what it is for"):
        gen.build()


def test_a_reviewed_line_about_a_name_that_is_gone_fails_the_generator(monkeypatch):
    monkeypatch.setitem(reviewed.FAMILY_PURPOSES, "NERVA_VLM_GONE", "A member of a family that nothing reads.")
    monkeypatch.setitem(reviewed.ALSO_READ, "GONE_FROM_THE_SCRIPT", "scripts/backup-data.sh DEST")
    with pytest.raises(gen.Undeclared) as refused:
        gen.build()
    text = str(refused.value)
    assert "NERVA_VLM_GONE: FAMILY_PURPOSES describes it, and nothing reads it any more" in text
    assert "GONE_FROM_THE_SCRIPT: ALSO_READ names scripts/backup-data.sh, which does not hold it" in text


@pytest.mark.parametrize(("name", "declared", "complaint"), [
    ("NERVA_RATE_LIMIT", reviewed.Default("int", 60), "one read falls back to 120, not 60"),
    ("NERVA_RATE_LIMIT", reviewed.Default("text", "120"), "the code reads it as int"),
    ("NERVA_RATE_LIMIT", reviewed.Default("int", None, "none: no limit"), "one read falls back to 120, which the sentence"),
    ("NERVA_COMFYUI_URL", reviewed.Default("url", "http://127.0.0.1:9999"), "one read falls back to 'http://127.0.0.1:8188'"),
    # read twice: with its default, and once with "" to see whether it is set
    ("VECTOR_BACKEND", reviewed.Default("choice", "memory"), "one read falls back to 'sqlite', not 'memory'"),
    ("NERVA_SESSION_BACKUP_KEEP", reviewed.Default("int", 7), "one read falls back to 10, not 7"),
    ("NERVA_REALITY_HARNESS", reviewed.Default("flag", True), "one read falls back to False, not True"),
    # the default stands behind an ``or``, or in a small helper of the file
    ("NERVA_NOUS_ANTHROPIC_WIRE", reviewed.Default("choice", "native"), "one read falls back to 'chat', not 'native'"),
    ("NERVA_ROLE_VISION_PROFILE", reviewed.Default("text", "auto"), "one read falls back to 'default', not 'auto'"),
    ("NERVA_RUNTIME_CYCLE_SECONDS", reviewed.Default("float", 30.0), "one read falls back to 20.0, not 30.0"),
    # a sentence may not stand in front of a default either
    ("VECTOR_BACKEND", reviewed.Default("choice", None, "none: nothing is kept"), "one read falls back to 'sqlite', which the sentence"),
    ("APPLE_HEALTH_BRIDGE_URL", reviewed.Default("url", None, "none: the plugin is off"), "which the sentence"),
    ("NERVA_CSP", reviewed.Default("text"), "declare a literal default or a sentence for it"),
    ("NERVA_ADMIN_TOKEN", reviewed.Default("credential", "letmein"), "a credential never shows a default"),
    ("NERVA_GONE_FOR_GOOD", reviewed.Default("int", 1), "nothing reads it any more"),
])
def test_a_declaration_that_does_not_fit_the_code_fails_the_generator(monkeypatch, name, declared, complaint):
    monkeypatch.setitem(reviewed.DECLARED, name, declared)
    with pytest.raises(gen.Undeclared) as refused:
        gen.build()
    assert any(name in line and complaint in line for line in str(refused.value).splitlines()), str(refused.value)


@pytest.mark.parametrize(("read", "declared", "complaint"), [
    ('env_str("KNOB_A", "") or env_str("KNOB_A", "right")', reviewed.Default("text", "wrong"), "falls back to 'right', not 'wrong'"),
    ('env_int("KNOB_A", 1), env_int("KNOB_A", 2)', reviewed.Default("int", 1), "falls back to 2, not 1"),
    ('env_flag(os.environ["KNOB_B"]), env_int("KNOB_A"), env_flag("KNOB_A")', reviewed.Default("flag", False), "the code reads it as int"),
    ('env_flag("KNOB_A"), env_int("KNOB_A")', reviewed.Default("flag", False), "the code reads it as int"),
    ('(os.environ.get("KNOB_A") or "").strip().lower() or "right"', reviewed.Default("text", "wrong"), "falls back to 'right'"),
    ('os.environ.get("KNOB_A") or os.environ.get("KNOB_B") or "right"', reviewed.Default("text", "wrong"), "falls back to 'right'"),
    ('os.environ.get("KNOB_A", "0")', reviewed.Default("flag", True), "falls back to '0', not True"),
    ('_env_int("KNOB_A", 10), os.environ.get("KNOB_A", 10)', reviewed.Default("int", None, "computed: 100"), "falls back to 10, which"),
])
def test_a_wrong_default_is_found_whichever_read_shows_it(also_reads, read, declared, complaint):
    also_reads(f"value = {read}\n")
    faults: list[str] = []
    gen._type_and_default("KNOB_A", gen._scan_sources(gen.REPO)["KNOB_A"], declared, False, faults)
    assert len(faults) == 1 and complaint in faults[0], faults


@pytest.mark.parametrize(("read", "declared"), [
    ('env_str("KNOB_A", "") and env_str("KNOB_A", "right")', reviewed.Default("text", "right")),
    ('env_str("KNOB_A") or env_int("KNOB_A", 5)', reviewed.Default("int", 5)),
    ('os.environ.get("KNOB_A", "0")', reviewed.Default("flag", False)),
    ('env_flag("KNOB_A")', reviewed.Default("flag", None, "computed: off, unless the preset turns it on")),
    ('os.environ.get("KNOB_A") or "yes"', reviewed.Default("flag", True)),
    ('os.environ.get("KNOB_A") or settings.name or "third"', reviewed.Default("text", None, "computed: the setting, then a third")),
    ('os.environ.get("KNOB_A") or "here"', reviewed.Default("path", None, "computed: here, or in the bundle")),
])
def test_a_declaration_that_fits_every_read_is_accepted(also_reads, read, declared):
    also_reads(f"value = {read}\n")
    faults: list[str] = []
    gen._type_and_default("KNOB_A", gen._scan_sources(gen.REPO)["KNOB_A"], declared, False, faults)
    assert not faults


def test_two_reads_that_differ_need_a_declaration_and_an_empty_check_does_not_differ(also_reads):
    also_reads('value = env_int("KNOB_A", 1), env_int("KNOB_A", 2), env_int("KNOB_B", 1), env_str("KNOB_B", "")\n')
    scanned, faults = gen._scan_sources(gen.REPO), []
    gen._type_and_default("KNOB_A", scanned["KNOB_A"], None, False, faults)
    assert len(faults) == 1 and "two show different ones" in faults[0]
    assert gen._differ(scanned["KNOB_A"]) and not gen._differ(scanned["KNOB_B"])
    assert not env_registry.entries()["VECTOR_BACKEND"]["default_varies"] and env_registry.entries()["NERVA_PORT"]["default_varies"]


def test_the_search_memory_variables_say_what_the_store_does_with_nothing_set(monkeypatch):
    from agents.core.memory import provider_check, providers

    for name in ("VECTOR_BACKEND", "QDRANT_URL", "QDRANT_COLLECTION"):
        monkeypatch.delenv(name, raising=False)
    entries = env_registry.entries()
    assert entries["VECTOR_BACKEND"]["default"] == provider_check.named_in_the_environment()
    assert entries["QDRANT_URL"]["default"] == providers.address("qdrant")
    rule = entries["QDRANT_COLLECTION"]["default_rule"]
    for profile, shown in (("default", "jarvis_memory for the default"), ("work", "jarvis_memory_<profile> for a named")):
        monkeypatch.setattr(providers, "profile_name", lambda value=profile: value)
        assert providers.collection() == shown.split()[0].replace("<profile>", profile) and shown in rule


def test_a_variable_the_code_no_longer_reads_loses_its_line(monkeypatch):
    """The lists that describe NERVA_SKIN are not a reader of it."""
    real = gen._source_files
    monkeypatch.setattr(gen, "_source_files", lambda root: [
        path for path in real(root) if '"NERVA_SKIN"' not in (path.read_text(encoding="utf-8") if path.is_file() else "")])
    with pytest.raises(gen.Undeclared, match="NERVA_SKIN: AREAS describes it, and nothing reads it any more"):
        gen.build()


def test_a_variable_taken_out_of_its_area_fails_the_generator(monkeypatch):
    areas = tuple(area._replace(names=area.names.replace("NERVA_CSP ", "")) for area in reviewed.AREAS)
    monkeypatch.setattr(reviewed, "AREAS", areas)
    with pytest.raises(gen.Undeclared, match="NERVA_CSP: put it in an area"):
        gen.build()


# ── the declarations are true ────────────────────────────────────────────────


def _defaults() -> dict:
    """``{name: what the real reader answers with nothing set}``."""
    from agents.cli import repl
    from agents.core import proxy_trust, session_archive, system_profiles
    from agents.core.acp import server as acp_server
    from agents.core.autonomy import approval_judge, mediation_head_store, queue
    from agents.core.autonomy.smart_approvals import smart_policy
    from agents.core.channels import batching
    from agents.core.channels.group_policy import GroupPolicy
    from agents.core.environments import ssh_transport, terminal_contract
    from agents.core.ingestion.provenance import default_ledger_if_enabled
    from agents.core.kernel.binding import make_budget_ledger
    from agents.core.llm import model_config, model_roles, nous_auth, video_retry, vision_retry
    from agents.core.llm.providers import get_profile
    from agents.core.mcp import client, host_requests
    from agents.core.media_backends.comfyui import ComfyUIConfig
    from agents.core.observability import model_info, runtime_log
    from agents.core.plugin_gate import least_privilege_from_env
    from agents.core.plugins import web_providers
    from agents.core.routers import jarvis_os, model_setup
    from agents.core.workspace import config as workspace

    window, cap = batching.configured()
    group = GroupPolicy.from_env({})
    comfy = ComfyUIConfig.from_env({"JARVIS_LOCAL_IMAGE_GENERATION": "1", "JARVIS_COMFYUI_CHECKPOINT": "a.safetensors"})
    vault = jarvis_os._config(jarvis_os._engine())
    return {
        "DEEPINFRA_BASE_URL": get_profile("deepinfra").default_base_url,
        "NERVA_ACP_MCP_TRUST": client.TRUST_READ_ONLY,
        "NERVA_ACP_PERMISSION_TIMEOUT": acp_server.DEFAULT_PERMISSION_TIMEOUT,
        "NERVA_BUDGET_MAX_TOKENS": make_budget_ledger(env={}),
        "NERVA_CHAT_HISTORY": repl.history_enabled({}),
        "NERVA_COMFYUI_URL": comfy.base_url,
        "NERVA_DEEP_MODEL": model_config.deep_model_name(),
        "NERVA_INBOUND_BATCH_MS": round(window * 1000),
        "NERVA_INBOUND_BATCH_MAX_MS": round(cap * 1000),
        "NERVA_LOCAL_IMAGE_GENERATION": ComfyUIConfig.from_env({}) is not None,
        "NERVA_MCP_SAMPLING_DAILY_TOKENS": host_requests.DEFAULT_DAILY_TOKENS,
        "NERVA_MODEL_INFO": model_info.default_registry_if_enabled({}) is not None,
        "NERVA_MODEL_PULL": {name: on for name, _why, on in model_setup._switches()}["JARVIS_MODEL_PULL"],
        "NERVA_NOUS_PORTAL_URL": nous_auth.PORTAL_URL,
        "NERVA_OS_PROJECT_INDEX_PATH": vault["projectIndexPath"],
        "NERVA_OS_PROJECT_INDEX_SCHEMA": vault["projectIndexSchema"],
        "NERVA_OS_PROJECT_REGISTER_DIR": vault["projectRegisterDir"],
        "NERVA_OS_VAULT_INBOX": vault["vaultInbox"],
        "NERVA_PLUGIN_LEAST_PRIVILEGE": least_privilege_from_env(),
        "NERVA_PROVENANCE": default_ledger_if_enabled({}) is not None,
        "NERVA_ROLE_APPROVAL_JUDGE_PROVIDER": model_roles.resolve(
            approval_judge.ROLE, {"JARVIS_ROLE_APPROVAL_JUDGE_MODEL": "some-model"}).provider_id,
        "NERVA_ROLE_VIDEO_EMPTY_RETRIES": video_retry.resolve_video_empty_retry_count({}),
        "NERVA_ROLE_VIDEO_TRANSIENT_RETRIES": video_retry.resolve_video_retry_count({}),
        "NERVA_ROLE_VISION_EMPTY_RETRIES": vision_retry.resolve_vision_empty_retries({}),
        "NERVA_ROLE_APPROVAL_JUDGE_TIMEOUT": approval_judge.DEFAULT_TIMEOUT,
        "NERVA_RUNTIME_LOG": runtime_log.default_log_path().as_posix(),
        "NERVA_SESSION_BACKUP_KEEP": session_archive.BACKUP_KEEP_DEFAULT,
        "NERVA_SMART_APPROVALS": smart_policy({}).enabled,
        "NERVA_SMART_APPROVAL_TOOLS": ",".join(smart_policy({}).tools),
        "NERVA_SMART_DENIAL_BREAKER_THRESHOLD": queue._guardian_denial_threshold(),
        "NERVA_SYSTEM_PROFILE": system_profiles.active_name(),
        "NERVA_TASK_MEDIATION": mediation_head_store.resolve_task_mediation_mode(),
        "NERVA_TERMINAL_SSH_CONNECT_TIMEOUT_S": ssh_transport.default_connect_timeout(),
        "NERVA_TERMINAL_TIMEOUT_S": terminal_contract.DEFAULT_TIMEOUT_S,
        "NERVA_TRUSTED_PROXY": bool(proxy_trust.resolve_trusted_proxies({})),
        "NERVA_WEB_BACKEND": web_providers.configured_backend(),
        "NERVA_WEB_PROVIDER_TIER": web_providers.configured_tier(),
        "NERVA_WORKSPACE_COOKIE_SECURE": workspace.cookie_secure_mode(),
        "OPENAI_BASE_URL": get_profile("openai-compatible").default_base_url,
        "OPENROUTER_BASE_URL": get_profile("openrouter").default_base_url,
        "PYTHON_DOTENV_DISABLED": env_config.dotenv_disabled({}),
        "TELEGRAM_GROUP_OBSERVE": group.observe_mode,
        "TELEGRAM_GROUP_REQUIRE_MENTION": group.require_mention,
    }


#: Defaults no Python function answers with: the file, and the line that holds the default.
_IN_THE_FILE = {
    "NERVA_DESKTOP_BACKGROUND_THROTTLING": ("disabled", "desktop/src-tauri/src/throttling.rs",
                                            '"" | "disabled" => Ok(Throttling::Disabled)'),
    "NERVA_DESKTOP_HUB": ("spawn", "desktop/src-tauri/src/hub_policy.rs", "None => Ok(Mode::Spawn)"),
    "NERVA_DESKTOP_NOTIFICATIONS": (True, "desktop/src-tauri/src/notify.rs", "assert!(enabled(None))"),
    "NERVA_DESKTOP_QUICK_ENTRY": ("CommandOrControl+Shift+Space", "desktop/src-tauri/src/hotkey.rs",
                                  'pub const DEFAULT: &str = "CommandOrControl+Shift+Space"'),
    "NERVA_HUD": ("v2", "agents/web.py", 'if os.environ.get("JARVIS_HUD", "").lower() != "v1"'),
    "PARALLEL_SEARCH_MODE": ("agentic", "agents/vendor/hermes/plugins/web/parallel/provider.py",
                             'os.getenv("PARALLEL_SEARCH_MODE", "agentic")'),
    "PGID": (1000, "deploy/docker/entrypoint.sh", "${PGID:-1000}"),
    "PUID": (1000, "deploy/docker/entrypoint.sh", "${PUID:-1000}"),
}


def test_the_declared_defaults_are_what_the_readers_answer_with_nothing_set(monkeypatch):
    """Every default the generator cannot hold against a value in the code is held here."""
    for name in list(os.environ):
        if name.startswith(("NERVA_", "JARVIS_", "TELEGRAM_")) and not name.endswith(("HOME", "_DIR")):
            monkeypatch.delenv(name)
    entries, answered = env_registry.entries(), _defaults()
    assert {name: entries[name]["default"] for name in answered} == answered
    for name, (default, file, line) in _IN_THE_FILE.items():
        assert entries[name]["default"] == default and line in (gen.REPO / file).read_text(encoding="utf-8"), name
    scanned = gen._scan_sources(gen.REPO)
    unseen = {name for name, declared in reviewed.DECLARED.items()
              if declared.value is not None and not scanned.get(name, {}).get("literals")}
    assert not unseen - set(answered) - set(_IN_THE_FILE), "hold these against their reader in _defaults()"


def test_the_sentences_name_the_values_the_readers_fall_back_to(monkeypatch):
    from agents.core.ingestion import embedder
    from agents.core.llm import model_manager, model_roles
    from agents.core.settings_db import DEFAULTS

    for name in ("EMBED_MODEL", "EMBED_BACKEND", "VECTOR_DIMENSION"):
        monkeypatch.delenv(name, raising=False)
    rule = {name: entry["default_rule"] for name, entry in env_registry.entries().items()}
    assert embedder.configured_model("lmstudio") in rule["EMBED_MODEL"]
    assert embedder.configured_model("ollama") in rule["EMBED_MODEL"]
    assert str(embedder.EMBEDDING_DIM) in rule["VECTOR_DIMENSION"]
    assert str(model_manager.DEFAULT_VRAM_TOTAL_MB) in rule["NERVA_VRAM_TOTAL_MB"]
    assert model_roles.LMSTUDIO_VLM_BASE in rule["NERVA_VLM_URL"]
    shipped = json.dumps(DEFAULTS, default=str)
    for name, setting in (("NERVA_LM_STUDIO_URL", "http://localhost:1234"), ("NERVA_OLLAMA_URL", "http://localhost:11434")):
        assert setting in rule[name] and setting in shipped


def test_what_a_change_needs_and_where_it_is_set_come_from_the_code_that_decides_it():
    """A variable a running hub takes at once, or only from the process environment, is
    listed as such: both facts are read from their one home, not repeated."""
    entries = env_registry.entries()
    for target in owner_config.variables():
        says_live = entries[target.shown]["applies"]["takes_effect"] == reviewed.EFFECTS["live"]
        assert says_live == (target.applies != owner_config.RESTART), target.shown
    for name in env_provenance.FROM_PROCESS_ONLY | env_provenance.READ_BEFORE_LOAD:
        shown = env_config.other_spelling(name) or name
        assert entries[shown]["applies"]["set_in"] == reviewed.SET_IN["process"], shown


def test_an_unset_audit_key_is_not_called_a_generated_one(monkeypatch, tmp_path):
    """Without the key the security log's rows are a plain hash; only the other two logs make a key."""
    from agents.core.security.audit import AuditLogger

    monkeypatch.delenv("JARVIS_AUDIT_KEY", raising=False)
    log = AuditLogger(str(tmp_path / "audit.db"))
    try:
        assert log._key is None
    finally:
        log.close()
    assert env_registry.entries()["NERVA_AUDIT_KEY"]["default_rule"].startswith("none: the security log's chain is a plain hash")


def test_a_variable_whose_env_value_moves_only_part_of_the_data_says_so():
    entries = env_registry.entries()
    place = {name: entries[shown]["applies"]["set_in"]
             for name in (*env_provenance.SPLIT_NOTES, *env_provenance.OPTIONAL_SPLIT_NOTES)
             if (shown := env_alias.preferred_name(name) or name) in entries}
    assert "only part" in place.pop("JARVIS_USER_HOME") and "can miss" in place.pop("SSL_CERT_FILE")
    # the rest is what the program that starts the hub says about itself
    assert place and all(text.startswith("the process environment only") for text in place.values()), place


def test_a_switch_that_any_text_turns_on_is_not_listed_as_yes_or_no():
    """``NERVA_NO_BROWSER=0`` still opens no browser: the start scripts ask only whether it is set."""
    root = gen.REPO
    assert '"${NERVA_NO_BROWSER:+0}"' in (root / "start.sh").read_text(encoding="utf-8")
    assert "if not defined NERVA_NO_BROWSER" in (root / "START.bat").read_text(encoding="utf-8")
    assert env_registry.entries()["NERVA_NO_BROWSER"]["type"] == "text"


def test_model_info_off_is_off():
    """``NERVA_MODEL_INFO=0`` switched the record on: any text did."""
    from agents.core.observability.model_info import default_registry_if_enabled

    assert default_registry_if_enabled({"JARVIS_MODEL_INFO": "0"}) is None
    assert default_registry_if_enabled({"JARVIS_MODEL_INFO": "1"}) is not None


# ── the views stay honest ────────────────────────────────────────────────────


def test_a_registry_an_older_build_wrote_is_still_readable(monkeypatch, tmp_path):
    old = {"schema": 1, "families": [], "entries": {"NERVA_PORT": {
        "aliases": ["JARVIS_PORT"], "namespace": "hub", "type": "int", "default": 8080, "purpose": "Port."}}}
    env_registry_built.use(monkeypatch, tmp_path, old)
    code, out, err = _run(["config", "env"], tmp_path)
    assert code == EXIT_OK, err
    assert "○ NERVA_PORT  (default 8080) → Port." in out and " · " not in out


def test_setting_a_variable_the_hub_does_not_read_names_who_reads_it():
    with pytest.raises(owner_config.Refused) as refused:
        owner_config.resolve("NERVA_DESKTOP_HUB")
    text = str(refused.value)
    assert "Desktop app" in text and "after a restart of the desktop app" in text and ".env file yourself" not in text


def test_the_view_of_one_profile_does_not_ask_for_a_hub_restart_the_variable_does_not_need(tmp_path):
    code, out, err = _run(["config", "effective", "--json"], tmp_path, NERVA_HUB_URL="http://127.0.0.1:9", NERVA_SOUL_MAX_CHARS="9000")
    assert code == EXIT_OK, err
    rows = {row["name"]: row["applies"] for row in json.loads(out)["variables"]}
    assert rows["NERVA_HUB_URL"] == "takes effect the next time the command runs"
    assert rows["NERVA_SOUL_MAX_CHARS"] == owner_config.APPLIES_TEXT[owner_config.RESTART]


def test_a_reload_asks_for_a_restart_only_for_what_a_start_of_the_hub_reads(monkeypatch):
    env = {"NERVA_HUB_URL": "http://127.0.0.1:9", "NERVA_SKIN": "mono", "JARVIS_SOUL_MAX_CHARS": "9000"}
    monkeypatch.setattr(env_provenance, "refresh_names", lambda names: None)
    monkeypatch.setattr(env_provenance, "values_after_files", lambda environ: {**environ, **env})
    monkeypatch.setattr(owner_config, "_PENDING", owner_config.Waits())
    for name in env:
        monkeypatch.delenv(name, raising=False)
    waiting = owner_config.reload()["needs_restart"]
    assert "NERVA_SOUL_MAX_CHARS" in waiting and not {"NERVA_HUB_URL", "NERVA_SKIN"} & set(waiting)


def test_an_upgrade_that_brings_many_variables_says_how_many_it_left_out(monkeypatch):
    from agents.cli import nerva

    names = [f"NERVA_NEW_{i}" for i in range(43)]
    monkeypatch.setattr(nerva, "_store_report", lambda settings: (1, {"new_env": names}))
    lines = nerva._migration_report_lines(SimpleNamespace())
    assert sum("new environment variable NERVA_NEW_" in line for line in lines) == 40
    assert any("and 3 more new environment variables" in line for line in lines)
