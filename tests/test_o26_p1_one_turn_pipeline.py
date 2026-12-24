"""O26-P1.1 — chat and stream share the same LLM-turn pipeline seams."""

import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))
sys.path.insert(0, str(repo_root / "tests"))

from golden_harness import make_golden_orchestrator  # noqa: E402

TURN = "Andrei Popescu lives in Bucharest and works at Innoveo."


def _enable_affect(orch) -> None:
    orch._runtime_settings.update({
        "cognition.enabled": True,
        "cognition.affect_enabled": True,
    })


@pytest.mark.parametrize("mode", ["plain", "stream"])
async def test_prompt_blocks_match_across_chat_modes(monkeypatch, tmp_path, mode):
    """Persona + runtime truth belong to the one turn prompt, not one surface."""
    orch, fake = await make_golden_orchestrator(monkeypatch, tmp_path)
    _enable_affect(orch)
    sid = await orch.memory.new_session(f"o26_p1_prompt_{mode}")

    if mode == "plain":
        await orch.handle_input(TURN, channel="web", session_id=sid)
    else:
        await orch.handle_input_stream(
            TURN, channel="web", on_token=lambda _t: None, session_id=sid)

    prompt = fake.calls[-1]["prompt"]
    assert "[persona]" in prompt
    assert "System runtime (ground truth" in prompt
    assert "LLM backend: fake-local" in prompt


async def test_completed_llm_turn_nudges_persona_affect(monkeypatch, tmp_path):
    orch, _fake = await make_golden_orchestrator(monkeypatch, tmp_path)
    _enable_affect(orch)
    sid = await orch.memory.new_session("o26_p1_persona_nudge")
    persona = orch.cognition.module("persona")

    before = persona.affect("jarvis")
    await orch.handle_input(TURN, channel="web", session_id=sid)
    after = persona.affect("jarvis")

    assert after != before
    assert after["arousal"] > before["arousal"]


async def _both_chats(orch, fake):
    """What the model was asked by one plain and one streamed turn."""
    asked = {}
    for mode in ("plain", "stream"):
        sid = await orch.memory.new_session(f"aud13_{mode}")
        if mode == "plain":
            await orch.handle_input(TURN, channel="web", session_id=sid)
        else:
            await orch.handle_input_stream(TURN, channel="web", on_token=lambda _t: None, session_id=sid)
        asked[mode] = fake.calls[-1]
    return asked


async def test_the_prompt_context_and_default_model_have_one_copy_that_both_chat_modes_use(
        monkeypatch, tmp_path):
    """AUD-13: what PromptBuilder answers is what the orchestrator, the agent, the plain chat
    and the streamed chat all use."""
    from agents.core.prompt_builder import PromptBuilder

    orch, fake = await make_golden_orchestrator(monkeypatch, tmp_path)
    context = {"skills": [{"skill": "marker", "command": "/marker", "description": "one copy only"}]}
    monkeypatch.setattr(PromptBuilder, "prompt_context", lambda *_a: context)
    monkeypatch.setattr(PromptBuilder, "agent_default_model", lambda *_a: "marker-model")
    # A router that names no model leaves the agent's default standing.
    monkeypatch.setattr(orch.llm_router, "select_backend", lambda *_a, **_k: (fake, "", "local"))

    jarvis = orch.agents["jarvis"]
    assert orch._prompt_context(jarvis, {}) is context
    assert orch._agent_default_model("jarvis", jarvis) == "marker-model"
    assert jarvis.default_model() == "marker-model"
    asked = await _both_chats(orch, fake)
    for mode, call in asked.items():
        assert "/marker: one copy only" in call["prompt"], mode
        assert call["model"] == "marker-model", mode


async def test_the_default_model_follows_the_row_the_shared_default_and_howards_own_rule():
    from types import SimpleNamespace

    from agents.core.llm.model_config import DEFAULT_AGENT_MODEL
    from agents.core.prompt_builder import PromptBuilder

    router = SimpleNamespace(get_howard_model=lambda: "howards-own")
    orch = SimpleNamespace(llm_router=router)
    model = PromptBuilder.agent_default_model
    assert model(orch, "friday", SimpleNamespace(config={"model": "named-in-the-row"})) == "named-in-the-row"
    assert model(orch, "friday", SimpleNamespace(config=None)) == DEFAULT_AGENT_MODEL
    assert model(orch, "friday", None) == DEFAULT_AGENT_MODEL
    assert model(orch, "howard", SimpleNamespace(config={"model": "named-in-the-row"})) == "howards-own"
    # The router the agent was built with goes before the caller's.
    own = SimpleNamespace(config={}, llm_router=SimpleNamespace(get_howard_model=lambda: "agents-router"))
    assert model(orch, "howard", own) == "agents-router"
