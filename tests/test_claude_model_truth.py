"""The operational Claude default is single-sourced, current, and priced; and the default
agent, Gemini Flash and OpenAI models are typed once, in ``agents/core/llm/model_config.py``,
beside the price and capability tables (AUD-14)."""

import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from agents.core import settings_db
from agents.core.llm.anthropic import ClaudeBackend
from agents.core.llm.cost_estimator import MODELS, estimate_cost
from agents.core.llm.model_config import (
    DEFAULT_CLAUDE_MODEL,
    RETIRED_CLAUDE_DEFAULT,
)
from agents.core.llm.providers import get_profile
from agents.core.plugins.cloud_llm import CloudLLMPlugin

PUBLIC_SOULS = (
    Path("agents/_templates/SOUL.template.md"),
    Path("agents/athena/SOUL.md"),
    Path("agents/veronica/SOUL.md"),
    Path("agents/vision/SOUL.md"),
)


def test_claude_backend_default_is_canonical():
    backend = ClaudeBackend(api_key="test")
    try:
        assert backend.model == DEFAULT_CLAUDE_MODEL
    finally:
        asyncio.run(backend.aclose())


def test_cloud_plugin_default_is_canonical(monkeypatch):
    plugin = CloudLLMPlugin(anthropic_key="test")
    captured = {}

    async def fake_call(prompt, system, model, max_tokens):
        captured["model"] = model
        return "ok"

    monkeypatch.setattr(plugin, "_call_anthropic", fake_call)
    try:
        assert asyncio.run(plugin.generate("hello")) == "ok"
        assert captured["model"] == DEFAULT_CLAUDE_MODEL
    finally:
        asyncio.run(plugin.close())


def test_anthropic_profile_default_is_canonical():
    assert get_profile("anthropic").fallback_models == (DEFAULT_CLAUDE_MODEL,)


def test_settings_default_is_canonical():
    row = next(
        item
        for item in settings_db.DEFAULTS
        if item["category"] == "llm" and item["key"] == "claude_model"
    )
    assert row["value"] == DEFAULT_CLAUDE_MODEL


def test_public_soul_hints_are_claude_4_6():
    for path in PUBLIC_SOULS:
        text = path.read_text(encoding="utf-8")
        assert f"fallback: {DEFAULT_CLAUDE_MODEL}" in text, path


def test_retired_default_is_not_an_operational_default():
    assert RETIRED_CLAUDE_DEFAULT != DEFAULT_CLAUDE_MODEL
    assert get_profile("anthropic").fallback_models != (RETIRED_CLAUDE_DEFAULT,)
    assert all(
        RETIRED_CLAUDE_DEFAULT not in path.read_text(encoding="utf-8")
        for path in PUBLIC_SOULS
    )


def test_configured_cloud_defaults_have_prices():
    assert DEFAULT_CLAUDE_MODEL in MODELS
    assert estimate_cost(
        DEFAULT_CLAUDE_MODEL,
        1_000_000,
        1_000_000,
    )["total"] == 18.0
    assert estimate_cost("unknown-model", 1_000_000, 1_000_000)["total"] == 0.0


ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "agents" / "core"

#: Tables keyed by model name: prices, context windows, thinking levels, download sizes. They
#: describe many models (the last one also recommends one per graphics card size) and hold no
#: default of an agent or a setting, so a new default does not rewrite them.
TABLES = {
    "cost_tracker.py", "context_compressor.py", "llm/cost_estimator.py",
    "llm/provider_request.py", "llm/model_setup.py",
}
HOME = "llm/model_config.py"
NAMES = re.compile(r"(?:gemma-4-31b-a4b|gemini-2\.5-flash|gpt-4o)(?![\w-])", re.IGNORECASE)


def test_no_default_model_name_is_typed_outside_model_config_and_the_tables():
    allowed = {CORE / name for name in (*TABLES, HOME)}
    # Third-party text and the built interface are not this repository's defaults; the
    # environment registry (.json) is generated from the sentences checked below.
    skipped = (ROOT / "agents" / "vendor", ROOT / "agents" / "web")
    found, read = [], 0
    for pattern in ("*.py", "*.yaml", "*.yml", "*.md"):
        for path in (ROOT / "agents").rglob(pattern):
            if path in allowed or any(folder in path.parents for folder in skipped):
                continue
            read += 1
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if NAMES.search(line):
                    found.append(f"{path.relative_to(ROOT).as_posix()}:{number}: {line.strip()[:120]}")
    assert read > 500                      # the scan looked at the product, not at an empty folder
    assert found == []
    assert not NAMES.search((ROOT / "scripts" / "gen_env_registry.py").read_text(encoding="utf-8"))
    assert NAMES.search((CORE / HOME).read_text(encoding="utf-8"))


# Runs in its own process with one line of model_config.py edited per constant, as a person
# would edit it, before anything has imported it: names copied at import are covered too.
_AFTER_THE_EDIT = r'''
import asyncio, json, re, sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT, HOME, EDITS = Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3])
sys.path[:0] = [str(ROOT), str(ROOT / "agents"), str(ROOT / "tests")]
plain = SourceFileLoader.get_code

def edited(self, name):
    if not Path(self.path).as_posix().endswith("core/llm/model_config.py"):
        return plain(self, name)
    source = Path(self.path).read_text(encoding="utf-8")
    for constant, value in EDITS.items():
        source, changed = re.subn(rf'(?m)^{constant} = ".*"$', f'{constant} = "{value}"', source)
        assert changed == 1, constant
    return compile(source, self.path, "exec")

SourceFileLoader.get_code = edited

import pytest
from golden_harness import make_golden_orchestrator
from agents import web
from agents.core import settings_db
from agents.core.config import AgentConfig
from agents.core.llm.auxiliary_text import resolve_auxiliary_model
from agents.core.llm.gemini import GeminiBackend
from agents.core.llm.providers import get_profile
from agents.core.plugins.cloud_llm import CloudLLMPlugin


async def cloud(provider):
    plugin, used = CloudLLMPlugin(**{f"{provider}_key": "test"}), []

    async def call(prompt, system, model, max_tokens):
        used.append(model)
        return "ok"

    setattr(plugin, f"_call_{provider}", call)
    await plugin.generate("hello")
    await plugin.close()
    return used[0]


async def main():
    with pytest.MonkeyPatch.context() as patch:
        orch, fake = await make_golden_orchestrator(patch, HOME)
        bench = next(name for name in orch.config.bench if name not in orch.agents)
        assert orch.promote_bench_agent(bench)
        patch.setattr(web, "orch", orch)
        roster = {row["id"]: row["model"] for row in web._enrich_agents()}
        asked = []
        patch.setattr(orch.llm_router, "select_backend", lambda *_a, **_k: (fake, "", "local"))
        for chat in (orch.handle_input, orch.handle_input_stream):
            await chat("hello there", channel="web", session_id=await orch.memory.new_session("m"))
            asked.append(fake.calls[-1]["model"])
        merged = await orch.agents["jarvis"].synthesize({"friday": "one", "stark": "two"}, None)
        gemini = GeminiBackend(api_key="test")
        settings = {row["key"]: row for row in settings_db.DEFAULTS if row["category"] == "llm"}
        print("RESULT" + json.dumps({
            "row": AgentConfig({"id": "new"}).model,
            "pinned": AgentConfig({"id": "new", "model": "its-own"}).model,
            "built": sorted({agent.config["model"] for agent in orch.agents.values()}),
            "promoted": orch.agents[bench].config["model"],
            "roster": sorted(set(roster.values())), "roster_size": len(roster),
            "asked": asked, "merged": [bool(merged), fake.calls[-1]["model"]],
            "review": resolve_auxiliary_model("review", "", env={}),
            "setting": settings["default_model"]["value"],
            "gemini": [gemini.model if hasattr(gemini, "model") else None,
                       get_profile("gemini").fallback_models[0],
                       settings["gemini_model"]["value"], settings["gemini_model"]["opts"][0],
                       await cloud("gemini")],
            "openai": await cloud("openai"),
        }))

asyncio.run(main())
'''


def test_one_edit_in_model_config_moves_every_agent_the_roster_and_the_helpers(tmp_path):
    edits = {"DEFAULT_AGENT_MODEL": "swapped/agent-model", "DEFAULT_LOCAL_MODEL_SETTING": "swapped/setting",
             "DEFAULT_GEMINI_FLASH_MODEL": "swapped-flash", "DEFAULT_OPENAI_MODEL": "swapped-openai"}
    script = tmp_path / "after_the_edit.py"
    script.write_text(_AFTER_THE_EDIT, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    env = {**os.environ, "JARVIS_HOME": str(home), "PYTHONIOENCODING": "utf-8"}
    # A bench promotion writes its persona under the working directory, so not in the checkout.
    done = subprocess.run([sys.executable, str(script), str(ROOT), str(home), json.dumps(edits)],
                          cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr[-3000:]
    said = json.loads(next(line for line in done.stdout.splitlines() if line.startswith("RESULT"))[6:])

    agent = edits["DEFAULT_AGENT_MODEL"]
    assert said["row"] == said["promoted"] == said["review"] == agent
    assert said["pinned"] == "its-own"     # an agent that names its model keeps it
    assert said["built"] == said["roster"] == [agent]
    assert said["roster_size"] > 10
    assert said["asked"] == [agent, agent]
    assert said["merged"] == [True, agent]
    assert said["setting"] == edits["DEFAULT_LOCAL_MODEL_SETTING"]
    assert set(said["gemini"]) == {edits["DEFAULT_GEMINI_FLASH_MODEL"]}
    assert said["openai"] == edits["DEFAULT_OPENAI_MODEL"]
