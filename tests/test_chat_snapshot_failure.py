"""A chat append is acknowledged only after its full snapshot reaches disk."""

import builtins
import errno

import pytest

from agents.core import turn_notices
from agents.core.checkpoint import CheckpointManager
from agents.core.memory import conversation, interrupted, persistence
from agents.core.memory.conversation import DurableAppendReceipt
from agents.core.memory.manager import MemoryManager
from agents.core.session_continuation import current_instance


@pytest.fixture
def memory_dir(tmp_path, monkeypatch):
    root = tmp_path / "memory"
    for module in (conversation, persistence):
        monkeypatch.setattr(module, "MEMORY_DIR", root)
    return root


@pytest.mark.parametrize("error", [errno.ENOSPC, errno.EIO])
async def test_failed_real_snapshot_has_no_receipt_but_retains_live_reply(memory_dir, monkeypatch, error):
    memory = conversation.ConversationMemory(persist=True)
    await memory.add_turn("chat", "user", "question")
    before = persistence.load_memory_snapshot("chat")
    original = persistence.atomic_write_json

    def fail_snapshot(path, payload):
        if "chat" in path.name:     # H426: written beside chat.json, then put in its place
            raise OSError(error, "snapshot unavailable")
        return original(path, payload)

    monkeypatch.setattr(persistence, "atomic_write_json", fail_snapshot)
    notices, token = turn_notices.open_turn_notices()
    try:
        receipt = await memory.add_turn("chat", "assistant", "answer")
        assert memory._save_snapshot("chat") is False
    finally:
        turn_notices.reset_turn_notices(token)
    assert receipt is None
    assert [row["content"] for row in await memory.get_history("chat")] == ["question", "answer"]
    assert persistence.load_memory_snapshot("chat") == before
    assert notices and notices[0]["code"] == ("history_disk_full" if error == errno.ENOSPC else "history_save_unconfirmed")
    assert "answer" not in str(notices)
    assert [row["content"] for row in await conversation.ConversationMemory(persist=True).get_history("chat")] == ["question"]


async def test_successful_snapshot_receipt_survives_failed_journal(memory_dir, monkeypatch):
    memory = conversation.ConversationMemory(persist=True)
    original = builtins.open

    def fail_journal(path, *args, **kwargs):
        if str(path).endswith(".jsonl"):
            raise OSError(errno.EIO, "journal")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(conversation, "open", fail_journal, raising=False)
    notices, token = turn_notices.open_turn_notices()
    try:
        receipt = await memory.add_turn("chat", "assistant", "saved")
    finally:
        turn_notices.reset_turn_notices(token)
    assert isinstance(receipt, DurableAppendReceipt)
    assert persistence.load_memory_snapshot("chat")["turns"][-1]["content"] == "saved"
    assert not notices


async def test_failed_answer_snapshot_keeps_interrupted_draft(memory_dir, tmp_path, monkeypatch):
    cp = CheckpointManager(str(tmp_path / "local.db"))
    cp.initialize()
    memory = MemoryManager(graph_backend="memory")
    memory.set_checkpoint_manager(cp)
    await memory.new_session("chat", startup_placeholder=True)
    instance = current_instance(cp, "chat")
    try:
        with interrupted.Capture(cp, "chat", instance) as draft:
            await memory.add_turn("chat", "user", "question", channel="web")
            await draft.push("partial answer")
            original = persistence.atomic_write_json

            def fail_snapshot(path, payload):
                if "chat" in path.name:     # H426: written beside chat.json, then put in its place
                    raise OSError(errno.ENOSPC, "disk full")
                return original(path, payload)

            monkeypatch.setattr(persistence, "atomic_write_json", fail_snapshot)
            receipt = await memory.add_turn("chat", "assistant", "complete answer", agent_id="jarvis")
            assert receipt is None
            assert draft.closed is False
        assert cp._conn.execute("SELECT 1 FROM session_reply_fragments").fetchone()
        assert [row["content"] for row in persistence.load_memory("chat")] == ["question"]
        restored = MemoryManager(graph_backend="memory")
        restored.set_checkpoint_manager(cp)
        assert await restored.resume_session("chat")
        shown = await interrupted.for_display(cp, "chat", instance, await restored.get_history("chat"))
        assert shown[-1]["interrupted_reply"]["text"] == "partial answer"
    finally:
        cp.close()


async def test_rewound_snapshot_disk_full_still_refuses_append(memory_dir, tmp_path, monkeypatch):
    from agents.core.memory.manager import RewindRefused

    cp = CheckpointManager(str(tmp_path / "rewind.db"))
    cp.initialize()
    memory = MemoryManager(graph_backend="memory")
    memory.set_checkpoint_manager(cp)
    try:
        await memory.new_session("chat")
        await memory.add_turn("chat", "user", "keep")
        await memory.add_turn("chat", "assistant", "kept")
        await memory.add_turn("chat", "user", "remove")
        clock = cp.clock_snapshot("chat")
        ticket = await memory.prepare_rollback_rewind("chat", clock.instance_id, clock)
        await memory.commit_rollback_rewind(ticket)
        before = persistence.load_memory_snapshot("chat")
        head = cp._conn.execute("SELECT revision,snapshot_sha256 FROM session_history_rewinds WHERE session_id='chat'").fetchone()
        original = persistence.atomic_write_json

        def fail_snapshot(path, payload):
            if "chat" in path.name:     # H426: written beside chat.json, then put in its place
                raise OSError(errno.ENOSPC, "disk full")
            return original(path, payload)

        monkeypatch.setattr(persistence, "atomic_write_json", fail_snapshot)
        notices, token = turn_notices.open_turn_notices()
        try:
            with pytest.raises(RewindRefused):
                await memory.add_turn("chat", "user", "new")
        finally:
            turn_notices.reset_turn_notices(token)
        assert notices and notices[0]["code"] == "history_disk_full"
        assert persistence.load_memory_snapshot("chat") == before
        assert cp._conn.execute("SELECT revision,snapshot_sha256 FROM session_history_rewinds WHERE session_id='chat'").fetchone() == head
        assert [row["content"] for row in await memory.get_history("chat")] == ["keep", "kept"]
    finally:
        cp.close()
