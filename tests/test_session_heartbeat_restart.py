"""A recurring owner turn restores its addressed native chat after a cold restart."""

from types import SimpleNamespace

import pytest

from agents.core import session_heartbeat as hb
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import Principal
from agents.core.memory.manager import MemoryManager
from agents.core.memory.persistence import load_memory_snapshot
from agents.core.orchestrator import Orchestrator, current_principal
from agents.core.session_continuation import ContinuationStore, current_instance

SID = "session_recurring_cold"
OTHER = "session_other_cold"
OWNER = Principal(channel="web", admin=True)


def open_hub(home):
    cp = CheckpointManager(str(home / "checkpoints.db"))
    cp.initialize()
    orch = Orchestrator.__new__(Orchestrator)
    orch.checkpoints = cp
    orch.memory = MemoryManager(graph_backend="memory", vector_backend="memory")
    orch.memory.set_checkpoint_manager(cp)
    orch.agents = {"jarvis": object()}
    orch.channel_manager = SimpleNamespace(channels={})
    orch.llm_router = SimpleNamespace(name="test-local")
    orch.heartbeat_scheduler = SimpleNamespace(scheduler=SimpleNamespace(
        running=True, get_job=lambda key: True))
    return orch


@pytest.mark.asyncio
async def test_due_turn_reopens_older_native_chat_and_saves_reply_there(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_TESTING", "1")
    monkeypatch.setattr(hb, "now", lambda: 1_000.0)
    monkeypatch.setattr(hb, "tick_decision", lambda *a, **k: (True, ""))
    monkeypatch.setattr(hb.estop, "get_state", lambda: None)

    first = open_hub(tmp_path)
    try:
        await first.memory.new_session(SID)
        await first.memory.add_turn(SID, "user", "Remember the blue notebook", channel="web")
        await first.memory.add_turn(SID, "assistant", "I will remember it", agent_id="jarvis")
        first.session_id = SID
        assert first.checkpoints.save(first)
        await first.memory.new_session(OTHER)
        await first.memory.add_turn(OTHER, "user", "A separate conversation", channel="web")
        first.session_id = OTHER
        assert first.checkpoints.save(first)
        start = await hb.control(first, SID, OWNER,
                                 expected_session_instance=current_instance(first.checkpoints, SID),
                                 action="start", prompt="Continue the notebook", interval_seconds=60, limit=1)
        assert start["heartbeat"]["next_at"] == 1_060.0
        other_before = load_memory_snapshot(OTHER)
    finally:
        first.checkpoints.close()

    reopened = open_hub(tmp_path)
    try:
        reopened.session_id = OTHER
        seen = []

        async def local_turn(text, *, session_id, agent_override, channel):
            assert current_principal().admin
            assert (text, session_id, agent_override, channel) == (
                "Continue the notebook", SID, "jarvis", "web")
            prior = await reopened.memory.get_history(session_id)
            seen.append([row["content"] for row in prior])
            await reopened.memory.add_turn(session_id, "user", text, channel=channel)
            await reopened.memory.add_turn(session_id, "assistant", "The notebook is blue",
                                           agent_id=agent_override)
            return "The notebook is blue"

        reopened.handle_input = local_turn
        monkeypatch.setattr(hb, "now", lambda: 1_060.0)
        assert SID not in reopened.memory.conversation.sessions
        await hb.scan(reopened)
        assert seen == [["Remember the blue notebook", "I will remember it"]]
        saved = load_memory_snapshot(SID)
        assert [(row["role"], row["content"]) for row in saved["turns"]] == [
            ("user", "Remember the blue notebook"), ("assistant", "I will remember it"),
            ("user", "Continue the notebook"), ("assistant", "The notebook is blue")]
        assert saved["instance_id"] == current_instance(reopened.checkpoints, SID)
        assert load_memory_snapshot(OTHER) == other_before
        assert reopened.session_id == OTHER
        assert reopened.checkpoints.load("orchestrator", OTHER)["session_id"] == OTHER
        assert (await hb.control(reopened, SID, OWNER,
                                 expected_session_instance=current_instance(reopened.checkpoints, SID))
                )["heartbeat"]["status"] == "done"
    finally:
        reopened.checkpoints.close()


@pytest.mark.asyncio
async def test_fork_does_not_inherit_recurring_instruction(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_TESTING", "1")
    hub = open_hub(tmp_path)
    try:
        await hub.memory.new_session(SID)
        await hub.memory.add_turn(SID, "user", "Original notes", channel="web")
        await hb.control(hub, SID, OWNER, expected_session_instance=current_instance(hub.checkpoints, SID),
                         action="start", prompt="Review notes", interval_seconds=60, limit=2)
        child = ContinuationStore(hub.checkpoints).create(
            SID, "00000000-0000-4000-8000-000000000095",
            await hub.memory.get_history(SID), hub.checkpoints.clock_snapshot(SID))["session_id"]
        assert (await hb.control(hub, child, OWNER,
                                 expected_session_instance=current_instance(hub.checkpoints, child))
                )["heartbeat"] is None
        assert (await hb.control(hub, SID, OWNER,
                                 expected_session_instance=current_instance(hub.checkpoints, SID))
                )["heartbeat"]["status"] == "active"
    finally:
        hub.checkpoints.close()
