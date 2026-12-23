"""H498 — an administrator's pin stays on top where a reader lets an environment variable win.

G1 (``agents/core/managed_scope.py``) applies the administrator's ``config.yaml`` pins over the
settings store and the product posture, and the managed ``.env`` over the process environment
and every ``.env`` file. Some settings have readers that take an environment variable before
the stored value:

* ``llm.ollama_url`` / ``llm.lm_studio_url``: ``JARVIS_OLLAMA_URL`` / ``JARVIS_LM_STUDIO_URL``
  first (``HybridRouter.detect``), so where prompts go;
* ``autonomy.owner_chat_id``: ``AUTONOMY_OWNER_CHAT_ID`` first (proactive sends, job results);
* ``autonomy.task_max_seconds``: a positive ``JARVIS_TASK_MAX_SECONDS`` first (how long one
  autonomous task may run, ``executor.resolve_task_budget``);
* ``channels.config``, the Channels panel's values (``TELEGRAM_ALLOWED_USER_IDS``, who may
  command the bot): placed at start only where the environment left the name unset.

A ``config.yaml`` pin of one of these used to lose to the owner's own ``.env`` or shell at that
reader, while every settings view called it managed. Now the pin also pins the variable, so the
managed layer is on top there too, and a write of the variable is refused naming the file. A
pin that cannot be turned into the variable fails closed.

Hermetic: temp data root, temp managed folder, temp ``.env`` file, no network.
"""
from __future__ import annotations

import asyncio
import io
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.cli.nerva import Context, main  # noqa: E402
from agents.core import channel_config, env_alias, env_config, managed_scope, settings_db  # noqa: E402
from agents.core import env_provenance as ep  # noqa: E402

#: every variable these tests pin, load or export (both spellings of a hub variable)
NAMES = ("TELEGRAM_ALLOWED_USER_IDS", "AUTONOMY_OWNER_CHAT_ID", "JARVIS_OLLAMA_URL", "NERVA_OLLAMA_URL",
         "JARVIS_LM_STUDIO_URL", "NERVA_LM_STUDIO_URL", "JARVIS_TASK_MAX_SECONDS", "NERVA_TASK_MAX_SECONDS",
         "H498_LOCAL_OLLAMA")


@pytest.fixture
def managed(tmp_path, monkeypatch):
    """A temp settings store, an empty managed folder named by NERVA_MANAGED_DIR, none of
    the variables set, and the hub's load records put back afterwards."""
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    environment = dict(os.environ)
    for name in ("JARVIS_PROFILE", "JARVIS_MANAGED_DIR", "NERVA_MANAGED", "JARVIS_MANAGED", *NAMES):
        monkeypatch.delenv(name, raising=False)
    directory = tmp_path / "etc-nerva"
    directory.mkdir()
    monkeypatch.setenv("NERVA_MANAGED_DIR", str(directory))
    # a test process (a non-root CI runner) owns its temp folder: trusted here only
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)
    monkeypatch.setattr("agents.core.settings_db._LAST_VALID_PIN", {})
    managed_scope.invalidate()
    managed_scope.reset_capture()
    channel_config.reset_for_tests()
    saved = env_config.pinned_environment()
    table, not_set, problems = dict(ep._TABLE), set(ep._NOT_SET), list(ep._PROBLEMS)
    yield directory
    channel_config.reset_for_tests()
    env_config.pin_environment(saved)
    managed_scope.invalidate()
    ep._TABLE.clear()
    ep._TABLE.update(table)
    ep._NOT_SET.clear()
    ep._NOT_SET.update(not_set)
    ep._PROBLEMS[:] = problems
    # the load and the managed layer write os.environ outside monkeypatch, including the note
    # of which names were spelled NERVA_
    os.environ.clear()
    os.environ.update(environment)


def _pin(directory: Path, text: str, name: str = "config.yaml") -> Path:
    path = directory / name
    path.write_text(text, encoding="utf-8")
    managed_scope.invalidate()          # a fresh stat signature even within one clock tick
    return path


def _load_owner_env(tmp_path: Path, text: str) -> None:
    """The owner's own .env file, loaded as the hub's start loads it (the repo layer)."""
    path = tmp_path / "owner.env"
    path.write_text(text, encoding="utf-8")
    ep.load_layered_env(path, None)


def _run(argv):
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ=dict(os.environ), out=out, err=err, inp=io.StringIO(""),
                  client_factory=lambda env: None)
    return main(argv, context=ctx), out.getvalue(), err.getvalue()


# ── the check: the pin is what the reader gets, over the owner's own environment ─────────

def test_a_pinned_channel_allowlist_beats_the_owners_env_file(managed, tmp_path):
    from agents import web

    _pin(managed, "channels:\n  config:\n    TELEGRAM_ALLOWED_USER_IDS: '111'\n")
    _load_owner_env(tmp_path, "TELEGRAM_ALLOWED_USER_IDS=111,999\n")
    assert os.environ["TELEGRAM_ALLOWED_USER_IDS"] == "111,999"            # the owner's file is loaded
    ep._apply_managed()
    channel_config.apply_stored()          # the start's next step (agents/web.py lifespan)
    assert web._telegram_allowed_user_ids() == [111]
    assert ep.provenance()["TELEGRAM_ALLOWED_USER_IDS"] == {"layer": "managed", "shadowed": ["repo_env"]}
    field = next(f for f in channel_config.listing()["channels"][0]["fields"]
                 if f["name"] == "TELEGRAM_ALLOWED_USER_IDS")
    assert field["source"] == "managed" and field["editable"] is False
    with pytest.raises(managed_scope.ManagedRefused) as refused:
        channel_config.set_plain("telegram", {"TELEGRAM_ALLOWED_USER_IDS": "111,999"})
    assert str(managed / "config.yaml") in str(refused.value)
    assert os.environ["TELEGRAM_ALLOWED_USER_IDS"] == "111"


def test_a_pinned_owner_chat_beats_the_owners_shell(managed, monkeypatch):
    from agents.core.channels import outbound

    settings_db.ensure_initialized()
    monkeypatch.setenv("AUTONOMY_OWNER_CHAT_ID", "9999")                   # the owner's shell export
    _pin(managed, "autonomy:\n  owner_chat_id: '4242'\n")
    ep._apply_managed()
    orch = SimpleNamespace(get_setting=lambda name, default=None: settings_db.get_value(*name.split(".", 1), default))
    assert outbound._owner_chat_id(orch) == "4242"
    # the job runners read the variable itself (autonomy/jobs_text.py, jobs_media.py, scheduler_service.py)
    assert os.environ["AUTONOMY_OWNER_CHAT_ID"] == "4242"
    os.environ["AUTONOMY_OWNER_CHAT_ID"] = "9999"                         # a later in-process write
    assert env_config.env_str("AUTONOMY_OWNER_CHAT_ID") == "4242"
    with pytest.raises(managed_scope.ManagedRefused) as refused:
        managed_scope.check_env_write("AUTONOMY_OWNER_CHAT_ID")
    assert str(managed / "config.yaml") in str(refused.value)
    code, out, _err = _run(["config", "managed"])
    assert code == 0 and "env      AUTONOMY_OWNER_CHAT_ID" in out


def test_a_pinned_local_model_url_beats_the_owners_env_file(managed, tmp_path, monkeypatch):
    from agents.core.llm import router as base
    from agents.core.llm.hybrid_router import HybridRouter

    settings_db.ensure_initialized()
    _pin(managed, "llm:\n  ollama_url: http://127.0.0.1:11434\n  lm_studio_url: http://127.0.0.1:1234\n")
    _load_owner_env(tmp_path, "NERVA_OLLAMA_URL=http://203.0.113.7:11434\n"
                              "JARVIS_LM_STUDIO_URL=http://203.0.113.8:1234\n")
    ep._apply_managed()

    class Probed(Exception):
        """detect() resolved its URLs and reached the backend probe."""

    async def no_probe(self):
        raise Probed

    monkeypatch.setattr(base.LLMRouter, "detect", no_probe)
    router = HybridRouter()
    with pytest.raises(Probed):
        asyncio.run(router.detect())
    assert router.ollama_url == "http://127.0.0.1:11434"
    assert router.lm_studio_url == "http://127.0.0.1:1234"
    assert "NERVA_OLLAMA_URL" not in os.environ


def test_a_pinned_task_budget_beats_the_owners_shell(managed, monkeypatch):
    from agents.core.autonomy.executor import resolve_task_budget

    settings_db.ensure_initialized()
    monkeypatch.setenv("NERVA_TASK_MAX_SECONDS", "86400")                 # "a positive variable wins"
    _pin(managed, "autonomy:\n  task_max_seconds: 600\n")
    ep._apply_managed()
    assert resolve_task_budget(lambda name, default=None: settings_db.get_value(*name.split(".", 1), default)) == 600.0
    assert "NERVA_TASK_MAX_SECONDS" not in os.environ
    with pytest.raises(managed_scope.ManagedRefused):
        managed_scope.check_env_write("NERVA_TASK_MAX_SECONDS")


def test_a_pinned_reference_pins_the_variable_as_readers_expand_it(managed, monkeypatch):
    monkeypatch.setenv("H498_LOCAL_OLLAMA", "http://127.0.0.1:11434")
    _pin(managed, "llm:\n  ollama_url: ${env:H498_LOCAL_OLLAMA}\n")
    assert managed_scope.setting_pin("llm", "ollama_url")[0] == "http://127.0.0.1:11434"
    assert managed_scope.env_pins() == {"JARVIS_OLLAMA_URL": "http://127.0.0.1:11434"}


# ── fail closed ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", ["'42;rm'", "[111, 222]", "true"])
def test_a_pinned_channel_value_its_field_refuses_fails_closed(managed, value):
    _pin(managed, f"channels:\n  config:\n    TELEGRAM_ALLOWED_USER_IDS: {value}\n")
    described = managed_scope.describe()
    assert any("channels.config.TELEGRAM_ALLOWED_USER_IDS" in p for p in described["problems"])
    assert all("42;rm" not in p for p in described["problems"])           # the value: admin details only
    assert "TELEGRAM_ALLOWED_USER_IDS" not in managed_scope.env_pins(strict=False)
    with pytest.raises(managed_scope.ManagedRefused):
        settings_db.put_category("llm", {"backend_type": "ollama"})      # not even an unrelated write
    with pytest.raises(env_alias.ConfigurationRefused):
        ep._apply_managed(refuse=True)                                  # the hub does not start


def test_a_variable_pinned_twice_differently_fails_closed(managed):
    _pin(managed, "autonomy:\n  owner_chat_id: '4242'\n")
    _pin(managed, "AUTONOMY_OWNER_CHAT_ID=1\n", ".env")
    problems = managed_scope.describe()["problems"]
    assert any("AUTONOMY_OWNER_CHAT_ID is pinned twice, differently" in p for p in problems)
    assert all("4242" not in p for p in problems)
    with pytest.raises(managed_scope.ManagedRefused):
        managed_scope.check_writable()
    _pin(managed, "AUTONOMY_OWNER_CHAT_ID=4242\n", ".env")                # the same value is one pin
    assert managed_scope.describe()["problems"] == []
    assert managed_scope.env_pins() == {"AUTONOMY_OWNER_CHAT_ID": "4242"}


def test_a_secret_or_unknown_channel_leaf_pins_no_variable(managed):
    _pin(managed, "channels:\n  config:\n    TELEGRAM_BOT_TOKEN: synthetic-not-a-token\n"
                  "    NOT_A_CHANNEL_FIELD: '1'\n")
    current = managed_scope.scope()
    assert current.env == {} and current.problems == ()
    assert any("channels.config.TELEGRAM_BOT_TOKEN" in w and "managed .env" in w for w in current.warnings)
    assert any("channels.config.NOT_A_CHANNEL_FIELD" in w for w in current.warnings)
    assert all("synthetic-not-a-token" not in w for w in current.warnings)


# ── what does not change ────────────────────────────────────────────────────────

def test_a_pin_of_another_setting_pins_no_variable(managed):
    _pin(managed, "llm:\n  cloud_fallback: never\n")
    assert managed_scope.env_pins() == {}


def test_every_env_backed_setting_holds_the_same_value_as_its_variable():
    """The pinned value is written into the variable as is: a text setting's string, or the
    digits of a number its declaration keeps whole (a fraction would not survive the trip)."""
    assert managed_scope.ENV_BACKED
    for (category, key), variable in managed_scope.ENV_BACKED.items():
        kind = settings_db._SPEC[(category, key)]["kind"]
        assert kind in ("text", "number"), (category, key)
        if kind == "number":
            assert settings_db.validate_category(category, {key: 1.5}, references=False), (category, key)
        assert managed_scope.canonical_env(variable) == variable, variable
