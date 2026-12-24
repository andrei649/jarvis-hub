"""D44: a tool turn that is compacted while it runs, before and after the hub restarts.

The real chat routes over a real orchestrator; the providers are in-process transports under
the real adapters (the rig of ``test_h374_provider_chain``). The restart is a second
orchestrator booted on a copy of the first one's data folder, so both answer the same question
from the same saved state.
"""
import asyncio
import json
import shutil
from pathlib import Path

import httpx
import pytest

from agents.core import settings_db
from agents.core.agent_runtime import AgentToolRuntime
from agents.core.checkpoint import CheckpointManager
from agents.core.memory import conversation, persistence
from agents.core.tool_rpc import ToolRPCServer
from tests import test_h374_provider_chain as chain
from tests.golden_harness import make_golden_orchestrator

hub, booted = chain.hub, chain.booted

QUESTION = "Which part names the harbour, QUESTION-NOW?"
RECALLED = "PRIVATE-RECALLED-FACT"
FACTS = ["QUESTION-BEFORE", "ANSWER-BEFORE", *(f"EARLIER-{n}" for n in range(6))]


def _reader():
    async def read_part(args):
        part = args.get("n")
        return {"part": part, "text": f"PART-{part} opens. " + "a line of the report " * 150 + f"PART-{part} ends."}

    server = ToolRPCServer()
    server.register_tool("read_part", read_part, description="Read one part of the report.",
                         input_schema={"type": "object", "properties": {"n": {"type": "integer"}}})
    return server


def _use(orch, monkeypatch, room):
    """What the owner has switched on, and one long tool the model can call."""
    orch.load_runtime_settings()

    async def recalled(text):
        return [{"text": f"{RECALLED} about the owner", "source": "vector", "score": 0.9}]

    monkeypatch.setattr(orch, "_recall_hits", recalled)
    for agent in orch.agents.values():
        agent.set_checkpoint_manager(orch.checkpoints)
        agent.tool_runtime = AgentToolRuntime(_reader(), enabled=lambda: True,
                                              context_budget_tokens=lambda: room["tokens"])


def _model(answer):
    """A model that reads four parts, one a round, then answers."""
    def reply(row):
        rounds = json.dumps(row.body).count("call-part-") // 2
        if rounds == 4:
            return (chain.claude_reply(answer) if row.provider == "anthropic"
                    else chain.local_reply(answer, stream=row.stream))
        call_id, args = f"call-part-{rounds + 1}", {"n": rounds + 1}
        if row.provider == "anthropic":
            return httpx.Response(200, json={
                "content": [{"type": "tool_use", "id": call_id, "name": "read_part", "input": args}],
                "stop_reason": "tool_use", "usage": {"input_tokens": 11, "output_tokens": 3}})
        call = {"id": call_id, "type": "function", "function": {"name": "read_part", "arguments": json.dumps(args)}}
        return httpx.Response(200, json={"choices": [{"message": {"content": "", "tool_calls": [call]},
                                                      "finish_reason": "tool_calls"}]})
    return reply


def _results(body):
    """The tool results of one request, in order, whichever provider's shape it has."""
    rows = [m["content"] for m in body["messages"] if m["role"] == "tool"]
    for message in body["messages"]:
        if message["role"] == "user" and isinstance(message["content"], list):
            rows += [json.dumps(part["content"]) for part in message["content"] if part.get("type") == "tool_result"]
    return rows


async def _ask(hub, path, text=QUESTION, answer="The harbour is in part three.", **extra):  # noqa: F811
    hub.sent.clear()
    hub.answers = dict.fromkeys(("lm-studio", "anthropic"), _model(answer))
    assert (await hub.ask(path=path, message=text, **extra))["said"] == answer
    return [row.body for row in hub.sent]


async def _restart(hub, monkeypatch, root):  # noqa: F811
    """The hub that starts next on the data folder *root*, with the same model servers."""
    before = hub.web.orch
    monkeypatch.setattr(conversation, "MEMORY_DIR", root / "memory")
    monkeypatch.setattr(persistence, "MEMORY_DIR", root / "memory")
    orch, _ = await make_golden_orchestrator(monkeypatch, root)
    orch.checkpoints = CheckpointManager(str(root / "checkpoints.db"))
    orch.checkpoints.initialize()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    vars(orch.llm_router).update(vars(before.llm_router))
    monkeypatch.setattr(hub.web, "orch", orch)
    return orch


@pytest.mark.parametrize(("destination", "path"), [("local", "/chat"), ("local", "/chat/stream"),
                                                   ("cloud", "/chat")])
async def test_the_next_prompt_after_a_compacted_tool_turn_is_the_same_after_a_restart(
        hub, monkeypatch, tmp_path, destination, path):  # noqa: F811
    local = destination == "local"
    room = {"tokens": 5200 if local else 4200}
    hub.orch.llm_router._claude_available = not local
    hub.orch.llm_router._cloud_available = False
    settings_db.put_category("memory", {"context_compression": True, "compression_max_tokens": 1500,
                                        "context_window": 10, "recall_enabled": True, "session_titles": False})
    for backend in hub.clients:
        backend.supports_tools = True
    _use(hub.orch, monkeypatch, room)
    for n in range(6):
        await hub.orch.memory.add_turn(hub.sid, "assistant" if n % 2 else "user",
                                       f"EARLIER-{n}. " + "some words of that day " * 60)
    first = await _ask(hub, path, "Read the report, QUESTION-BEFORE.", "ANSWER-BEFORE: read.")
    assert any("TOOL RESULT COMPACTED" in row for row in _results(first[-1])), "compacted during the turn"

    root = Path(hub.orch._h441_native_fixture_root.name)
    copy = tmp_path / "restarted"
    shutil.copytree(root, copy)
    before = await _ask(hub, path)
    orch = await _restart(hub, monkeypatch, copy)
    _use(orch, monkeypatch, room)
    try:
        after = await _ask(hub, path)
        assert len(before) == len(after) == 5
        for old, new in zip(before, after, strict=True):
            old_text, new_text = json.dumps(old), json.dumps(new)
            assert old_text.count("QUESTION-NOW") == new_text.count("QUESTION-NOW") == 1
            shown = [fact for fact in FACTS if fact in old_text]
            assert shown == [fact for fact in FACTS if fact in new_text]
            # The fact is recalled for this turn: a local model reads it, and a cloud one that
            # was given no consent gets neither it nor anything said before.
            assert (RECALLED in old_text, RECALLED in new_text) == (local, local)
            assert bool(shown) is local
            assert not local or {"QUESTION-BEFORE", "ANSWER-BEFORE"} <= set(shown)
            assert _results(old) == _results(new)
        kept = _results(after[-1])
        assert len(kept) == 4 and "TOOL RESULT COMPACTED" in kept[0]
        assert "PART-4 opens" in kept[-1] and "PART-4 ends" in kept[-1], "the newest result is whole"
        if local:
            return
        # Consent to share this conversation adds its turns; it is not consent to share recall.
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app),
                                     base_url="http://testserver") as http:
            decision = await http.post("/api/chat/cloud-history/preview", headers={"X-Admin-Token": "owner-value"},
                                       json={"message": QUESTION + " Again.", "session_id": hub.sid, "agent": "steve"})
        assert decision.status_code == 200, decision.text
        room["tokens"] = 8000
        for body in await _ask(hub, path, QUESTION + " Again.", cloud_history=decision.json()):
            text = json.dumps(body)
            assert "ANSWER-BEFORE" in text and text.count(QUESTION + " Again.") == 1
            assert RECALLED not in text
    finally:
        orch.checkpoints.close()


@pytest.mark.parametrize(("asked_on", "asked_again_on", "stamps"), [
    ("/chat", "/chat", False), ("/chat", "/chat/stream", False), ("/chat", "/chat/stream", True)])
async def test_a_request_sent_again_after_the_hub_died_in_its_compacted_tool_turn_is_there_once(
        hub, monkeypatch, tmp_path, asked_on, asked_again_on, stamps):  # noqa: F811
    hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False
    settings_db.put_category("memory", {"context_compression": True, "compression_max_tokens": 1500,
                                        "context_window": 10, "recall_enabled": True, "session_titles": False,
                                        "message_timestamps": stamps})
    room = {"tokens": 5200}
    for backend in hub.clients:
        backend.supports_tools = True
    _use(hub.orch, monkeypatch, room)
    for n in range(6):
        await hub.orch.memory.add_turn(hub.sid, "assistant" if n % 2 else "user",
                                       f"EARLIER-{n}. " + "some words of that day " * 60)
    working, model = asyncio.Event(), _model("never said")

    def reply(row):
        if len(_results(row.body)) < 4:
            return model(row)
        working.set()
        return asyncio.sleep(60)

    hub.sent.clear()
    hub.answers = {"lm-studio": reply}
    dying = asyncio.ensure_future(hub.ask(path=asked_on, message=QUESTION))
    try:
        await asyncio.wait_for(working.wait(), 20)
        cut = hub.sent[-1].body
        assert any("TOOL RESULT COMPACTED" in row for row in _results(cut))
        shutil.copytree(Path(hub.orch._h441_native_fixture_root.name), tmp_path / "restarted")
    finally:
        dying.cancel()
        await asyncio.gather(dying, return_exceptions=True)
    orch = await _restart(hub, monkeypatch, tmp_path / "restarted")
    _use(orch, monkeypatch, room)
    try:
        assert orch.checkpoints.load("steve", hub.sid), "the interrupted prompt was saved"
        for body in await _ask(hub, asked_again_on):
            assert json.dumps(body).count("QUESTION-NOW") == json.dumps(cut).count("QUESTION-NOW") == 1
            assert json.dumps(body).count(RECALLED) == 1
        assert orch.checkpoints.load("steve", hub.sid) is None
        # The next message, also with compaction off: once, and without the interrupted prompt.
        settings_db.put_category("memory", {"context_compression": False})
        orch.load_runtime_settings()
        last = json.dumps((await _ask(hub, asked_again_on, "And the next one?"))[0])
        assert last.count("And the next one?") == 1 and "RESUMED FROM CHECKPOINT" not in last
    finally:
        orch.checkpoints.close()
