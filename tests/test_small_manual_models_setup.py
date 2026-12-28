"""Faults that the writers of the manual met while they set the models up: the first ``.env``, the terminal,
the pages about models, and what the documents say of a saved key and of the one public file."""
import io
import re
import uuid
from pathlib import Path

import pytest
from dotenv import dotenv_values
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.cli import nerva
from agents.core import channel_config, env_registry, integration_keys, owner_config, paths
from tests import test_h268_owner_config_path as config_path
from tests import test_session_transcript as saved

ROOT = Path(__file__).resolve().parents[1]
box, run, stored, KEY = config_path.box, config_path.run, config_path.stored, config_path.KEY
host = saved.host
SESSION = "session_" + uuid.uuid4().hex


# ── the .env of a new computer ───────────────────────────────────────────────

#: Lines in force that are not the default of the code, each with why it is right for everybody.
SAFER = {
    "SUPERPOWERS_DISABLE_TELEMETRY", "DISABLE_TELEMETRY", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",     # opt-outs
    "NERVA_OS_MASK_VAULT_PATH",         # shows less
    "NEO4J_PASSWORD",                   # what a new Neo4j has; used only with KNOWLEDGE_GRAPH_BACKEND=neo4j
}


@pytest.fixture
def first_env(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_USER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_PROFILE", "")
    home = paths.ensure_user_home()
    return dotenv_values(home / ".env")


def test_the_env_file_of_a_first_start_changes_nothing_that_the_code_does_without_it(first_env):
    def same(value, default):
        if isinstance(default, bool):
            return value.lower() in (("1", "true") if default else ("0", "false"))
        return value == str(default)

    declared = env_registry.entries()
    other = {name: value for name, value in first_env.items()
             if value and name not in SAFER and not same(value, declared[name].get("default"))}
    assert not other


def test_the_env_file_of_a_first_start_names_no_model_and_no_other_computer(first_env):
    assert not {name for name, value in first_env.items() if value and re.search(r"(_|^)MODEL$", name)}
    assert not {name for name, value in first_env.items() if re.search(r"\b(192\.168|10\.|172\.)", value or "")}


# ── an empty line is no value ────────────────────────────────────────────────

def test_a_key_is_stored_and_used_beside_the_empty_line_of_the_first_env_file(box, monkeypatch):  # noqa: F811
    box.env.write_text("EXA_API_KEY=\nTELEGRAM_ALLOWED_USER_IDS=\nSEARXNG_URL=  \n", encoding="utf-8")
    listed = {row["name"]: row for row in owner_config.listing(box.environ)}
    assert listed["EXA_API_KEY"]["set"] is False and listed["EXA_API_KEY"]["source"] is None
    code, out, err = run(box, "set", "EXA_API_KEY", KEY)
    assert code == nerva.EXIT_OK, err
    assert stored("EXA_API_KEY") == KEY and KEY not in out + err
    assert run(box, "set", "TELEGRAM_ALLOWED_USER_IDS", "12")[0] == nerva.EXIT_OK
    assert channel_config.stored_plain() == {"TELEGRAM_ALLOWED_USER_IDS": "12"}
    # what the hub does at its start, after it read the same file
    integration_keys.reset_for_tests()
    monkeypatch.setenv("EXA_API_KEY", "")
    assert "EXA_API_KEY" in integration_keys.apply_stored()
    assert integration_keys.status("EXA_API_KEY")["source"] == "hub"


def test_a_line_with_a_value_still_wins_and_an_empty_plain_variable_keeps_its_line(box):  # noqa: F811
    box.env.write_text("EXA_API_KEY=in-the-file\nNERVA_LOG_LEVEL=\n", encoding="utf-8")
    code, _, err = run(box, "set", "EXA_API_KEY", KEY)
    assert code == nerva.EXIT_FAILED and "wins over the store" in err
    assert run(box, "set", "NERVA_LOG_LEVEL", "DEBUG")[0] == nerva.EXIT_OK
    assert box.env.read_text(encoding="utf-8") == "EXA_API_KEY=in-the-file\nNERVA_LOG_LEVEL=debug\n"


# ── the setting that stops the cloud, and what it leaves alone ───────────────

def test_the_label_and_the_explanation_of_the_cloud_fallback_say_what_never_leaves_alone(box):  # noqa: F811
    code, out, err = run(box, "get", "llm.cloud_fallback", "--explain")
    assert code == nerva.EXIT_OK, err
    for word in ("never", "Vision", "Steve", "Athena", "NERVA_STRICT_LOCAL=1"):
        assert word in out


# ── all that a download needs, once ──────────────────────────────────────────

@pytest.mark.parametrize("on", [(), ("MODEL_PULL",), ("MODEL_PULL", "UNIFIED_ACTION_API"), ("ACTION_KERNEL",)])
def test_the_model_setup_page_names_every_switch_that_is_missing(monkeypatch, on):
    from agents.core.llm.model_setup import ModelSetupService
    from agents.core.routers import model_setup
    from agents.core.routers._deps import user_guard

    every = ("MODEL_PULL", "UNIFIED_ACTION_API", "ACTION_KERNEL")
    for name in every:
        monkeypatch.setenv(f"JARVIS_{name}", "1" if name in on else "0")

    async def absent(_url):
        return {"present": False, "models": []}

    service = ModelSetupService(ollama_url=lambda: "http://127.0.0.1:9", max_gb=20, present_fn=absent,
                                hardware_fn=lambda: {"gpu": {"measured": False}, "ram_gb": 16})
    monkeypatch.setattr(model_setup, "_service", service)
    app = FastAPI()
    app.include_router(model_setup.router)
    app.dependency_overrides[user_guard] = lambda: None
    with TestClient(app) as client:
        shown = client.get("/api/onboarding/model-plan").json()["pull"]
        refused = client.post("/api/onboarding/model-pull", json={}).json()
    assert shown["enabled"] is False and refused["status"] == "disabled" and refused["hint"] == shown["hint"]
    for name in every:
        assert (f"NERVA_{name}=1" in shown["hint"]) is (name not in on)


# ── the model beside the server that has it ──────────────────────────────────

def _status(client_status):
    class Hub:
        base_url = "http://127.0.0.1:8080"

        def get(self, path, *_a, **_k):
            return client_status if path == "/status" else {}

    out = io.StringIO()
    ctx = nerva.Context(environ={}, out=out, err=io.StringIO(), inp=io.StringIO(), client_factory=lambda _env: Hub())
    assert nerva.main(["status"], context=ctx) == nerva.EXIT_OK
    return next(line for line in out.getvalue().splitlines() if line.startswith("  model:"))


def test_status_names_the_model_of_the_main_server_and_whose_the_loaded_one_is():
    from agents.core.llm.local_model_inventory import project_llm_status

    def row(provider, model, **more):
        return {"provider": provider, "id": model, "configured": False, **more}

    inventory = {"backend": "lm-studio", "configured_model": "qwen3-8b", "residency_state": "unknown",
                 "providers": [{"name": "lm-studio", "online": True}, {"name": "ollama", "online": True}],
                 "resident_models": [{"provider": "ollama", "id": "qwen3:8b"}],
                 "models": [row("lm-studio", "qwen3-8b", configured=True, resident=None), row("ollama", "qwen3:8b", resident=True)]}

    def said(inventory):
        return _status({"llm_backend": inventory["backend"], "configured_model": "qwen3-8b", **project_llm_status(inventory)})

    line = said(inventory)
    assert line.startswith("  model:       qwen3-8b (") and "ollama has qwen3:8b loaded" in line
    both = {**inventory, "resident_models": [{"provider": "ollama", "id": "a"}, {"provider": "lm-studio", "id": "other"}]}
    assert said(both) == "  model:       other (resident)"
    assert said({**inventory, "backend": "ollama"}) == "  model:       qwen3:8b (resident)"


# ── what a one-shot chat says beside the answer ──────────────────────────────

@pytest.mark.parametrize("args", [["chat", "What is tea?"], ["chat", "-z", "What is tea?"]])
def test_a_one_shot_chat_prints_every_notice_beside_the_answer_and_keeps_stdout_clean(args):
    held = "The daily limit moved this answer to a model on this computer."
    unknown = "openrouter: data handling is unknown."

    class Hub:
        base_url = "http://127.0.0.1:8080"

        def post(self, path, *_a, **_k):
            return {"reply": "Tea is a drink.", "session_id": SESSION, "notices": [
                {"code": "daily_cloud_spend", "text": held}, {"code": "data_handling:openrouter", "text": unknown},
                {"code": "context_digest", "text": "A digest stood in."}, {"code": "checkpoint.refused", "text": "Tea is a drink."}]}

    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(environ={}, out=out, err=err, inp=io.StringIO(), client_factory=lambda _env: Hub())
    assert nerva.main(args, context=ctx) == nerva.EXIT_OK
    assert out.getvalue() == "Tea is a drink.\n"
    assert err.getvalue().splitlines() == ["A digest stood in.", held, unknown]


# ── a price, before the choice and after it ──────────────────────────────────

@pytest.mark.parametrize("model", ["anthropic/claude-haiku-4.5", "openai/gpt-5-mini"])
def test_the_price_before_a_choice_is_the_one_that_usage_bills(monkeypatch, model):
    from agents.cli import model_picker
    from agents.core import cost_tracker
    from agents.core.llm.model_facts import facts

    monkeypatch.setenv("OPENROUTER_BASE_URL", "")
    about, billed = facts("openrouter", model), cost_tracker._price_for(model, "cloud-compatible", "openrouter", 100)
    assert (about["input_usd"], about["output_usd"]) == (billed["input"], billed["output"])
    assert "list price $" in model_picker._about_line(about)


def test_a_price_is_unknown_where_the_address_of_the_provider_is_another_server(monkeypatch):
    """What the writers of the manual saw: their stand-in for OpenRouter ran on their own computer."""
    from agents.cli import model_picker
    from agents.core.llm.model_facts import facts

    monkeypatch.setenv("OPENROUTER_BASE_URL", "http://127.0.0.1:9/v1")
    assert "price unknown" in model_picker._about_line(facts("openrouter", "anthropic/claude-haiku-4.5"))


# ── the IDs of the hub's own conversations ───────────────────────────────────

async def test_the_ids_of_own_conversations_are_readable_in_found_messages_and_other_random_texts_are_not(host, monkeypatch):  # noqa: F811
    other, foreign = "session_" + uuid.uuid4().hex, "session_" + uuid.uuid4().hex
    orch, _root = host
    orch.checkpoints.create_session_record(other)
    text = (f"Renamed kettle. This conversation: {other}. Not here: {foreign}. Also /sessions/{other}/transcript. "
            f"The password is {other} and my key {uuid.uuid4().hex}{uuid.uuid4().hex}")
    await saved.seed(orch, SESSION, text)
    http = saved.client(monkeypatch, orch)
    headers = {"X-Admin-Token": "owner-secret"}
    found, = http.post("/sessions/search", headers=headers, json={"query": "kettle"}).json()["hits"]
    branch = http.get(f"/sessions/{SESSION}/branch", headers=headers).json()["turns"][0]["content"]
    transcript = http.get(f"/sessions/{SESSION}/transcript", headers=headers).json()["turns"][0]["content"]
    assert f"This conversation: {other}." in found["snippet"]
    assert branch == transcript
    assert f"This conversation: {other}." in branch and f"/sessions/{other}/transcript" in branch
    assert foreign not in branch and f"password is {other}" not in branch
    assert branch.count("[REDACTED") == 3
    # A copy for another Nerva, which does not know this ID and checks the text it is given.
    moved = http.get(f"/sessions/{SESSION}/transcript?transfer=true", headers=headers).json()["turns"][0]["content"]
    assert other not in moved


# ── the documents say what the program does ──────────────────────────────────

def _words(path):
    return " ".join((ROOT / path).read_text(encoding="utf-8").replace("\n>", "\n").split())


def test_the_documents_say_that_a_saved_key_can_be_enough():
    privacy, chat = _words("docs/PRIVACY.md"), _words("docs/chat-reconnect.md")
    assert "Only if you route a turn to a **cloud LLM**" not in privacy
    assert "Having a cloud key on the hub is not enough" not in chat
    for text in (privacy, chat):
        assert "llm.cloud_fallback" in text and "NERVA_STRICT_LOCAL=1" in text and "saved key" in text
