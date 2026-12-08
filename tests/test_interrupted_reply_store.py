"""Only the owner's display may see a partial. Ordinary memory stays unchanged."""
import sqlite3

import pytest

from agents.core.checkpoint import CheckpointManager
from agents.core.memory import conversation, interrupted, persistence
from agents.core.memory.manager import MemoryManager
from agents.core.session_continuation import current_instance


@pytest.fixture
async def store(tmp_path, monkeypatch):
    for module in (conversation, persistence):
        monkeypatch.setattr(module, "MEMORY_DIR", tmp_path / "memory")
    cp = CheckpointManager(str(tmp_path / "local.db"))
    cp.initialize()
    memory = MemoryManager(graph_backend="memory")
    memory.set_checkpoint_manager(cp)
    await memory.new_session("chat", startup_placeholder=True)
    try:
        yield cp, memory, current_instance(cp, "chat")
    finally:
        cp.close()


async def display(store):
    cp, memory, instance = store
    return await interrupted.for_display(cp, "chat", instance, await memory.get_history("chat"))


async def test_exact_unicode_prefix_survives_reopen_but_never_enters_history(store):
    cp, memory, instance = store
    with interrupted.Capture(cp, "chat", instance) as draft:
        await memory.add_turn("chat", "user", "question", channel="web")
        await draft.push("a" * 2049)
        await draft.push("ă" * 33000)
        await draft.push("must not skip over the clipped character")
    rows = await display(store)
    assert rows[-1]["interrupted_reply"] == {"text": "a" * 2049 + "ă" * 31743, "truncated": True}
    assert "interrupted_reply" not in (await memory.get_history("chat"))[-1]
    assert "interrupted_reply" not in persistence.load_memory("chat")[-1]


async def test_repeated_questions_and_background_notices_keep_their_own_fragments(store):
    cp, memory, instance = store
    for i in range(10):
        with interrupted.Capture(cp, "chat", instance) as draft:
            await memory.add_turn("chat", "user", "same", channel="web")
            await draft.push(f"part {i}")
    history = await memory.get_history("chat")
    assert [r["interrupted_reply"]["text"] for r in await display(store)
            if "interrupted_reply" in r] == [f"part {i}" for i in range(2, 10)]
    tail = history[-2:]
    tail[-1] = {**tail[-1], "content": "changed"}
    shown = await interrupted.for_display(cp, "chat", instance, tail)
    assert shown[0]["interrupted_reply"]["text"] == "part 8"
    assert "interrupted_reply" not in shown[1]
    await memory.add_turn("chat", "assistant", "background notice", agent_id="system")
    assert (await display(store))[-2]["interrupted_reply"]["text"] == "part 9"
    assert await interrupted.for_display(cp, "chat", "different", history) == history


async def test_completed_answer_wins_if_cleanup_was_interrupted(store, monkeypatch):
    cp, memory, instance = store
    with interrupted.Capture(cp, "chat", instance) as draft:
        await memory.add_turn("chat", "user", "question", channel="web")
        await draft.push("part")
        monkeypatch.setattr(draft, "finish", lambda row: None)
        await memory.add_turn("chat", "assistant", "part and the rest", agent_id="jarvis")
    assert cp._conn.execute("SELECT 1 FROM session_reply_fragments").fetchone()
    assert await display(store) == await memory.get_history("chat")


async def test_clear_and_deletion_remove_fragments_even_with_a_late_writer(store):
    cp, memory, instance = store
    with interrupted.Capture(cp, "chat", instance) as draft:
        await memory.add_turn("chat", "user", "first", channel="web")
        await draft.push("visible")
        assert "interrupted_reply" in (await display(store))[0]
        await memory.clear("chat")
        await draft.push("late")
    with sqlite3.connect(cp.db_path) as db:
        assert not db.execute("SELECT 1 FROM session_reply_fragments").fetchone()
    await memory.resume_session("chat")
    with interrupted.Capture(cp, "chat", instance) as draft:
        await memory.add_turn("chat", "user", "next", channel="web")
        await draft.push("another")
        assert "interrupted_reply" in (await display(store))[-1]
        with cp._lock, cp._conn:
            cp._conn.execute("DELETE FROM sessions WHERE id='chat'")
        await draft.push("late")
    assert not cp._conn.execute("SELECT 1 FROM session_reply_fragments").fetchone()


async def test_no_new_durable_question_means_no_fragment_on_the_previous_one(store):
    cp, memory, instance = store
    await memory.add_turn("chat", "user", "previous", channel="web")
    with interrupted.Capture(cp, "chat", instance) as draft:
        await draft.push("not an answer to previous")
    assert "interrupted_reply" not in (await display(store))[-1]


async def test_error_after_visible_text_keeps_only_the_display_copy(store):
    cp, memory, instance = store
    with interrupted.Capture(cp, "chat", instance) as draft:
        await memory.add_turn("chat", "user", "question", channel="web")
        await draft.push("one ")
        await draft.push("two")
        await memory.add_turn("chat", "assistant", "[OpenRouter error] unavailable", agent_id="jarvis")
    shown = await display(store)
    assert shown[0]["interrupted_reply"] == {"text": "one two", "truncated": False}
    assert "one two" not in await memory.get_context("chat")


async def test_unwritten_question_does_not_save_or_interrupt_chat(store, monkeypatch):
    cp, memory, instance = store
    monkeypatch.setattr(conversation, "save_memory", lambda *args, **kwargs: None)
    with interrupted.Capture(cp, "chat", instance) as draft:
        await memory.add_turn("chat", "user", "question", channel="web")
        await draft.push("not durable")
    assert not cp._conn.execute("SELECT 1 FROM session_reply_fragments").fetchone()
    assert "interrupted_reply" not in (await display(store))[0]


async def test_normal_answer_removes_even_a_truncated_fragment(store):
    cp, memory, instance = store
    with interrupted.Capture(cp, "chat", instance) as draft:
        await memory.add_turn("chat", "user", "question", channel="web")
        await draft.push("a" * 70000)
        assert (await display(store))[0]["interrupted_reply"]["truncated"]
        await memory.add_turn("chat", "assistant", "complete", agent_id="jarvis")
    assert not cp._conn.execute("SELECT 1 FROM session_reply_fragments").fetchone()


async def test_compacted_history_reopens_once_without_feeding_fragment_to_summary(store):
    cp, memory, instance = store
    await memory.add_turn("chat", "user", "earlier", channel="web")
    await memory.add_turn("chat", "assistant", "earlier answer", agent_id="jarvis")
    with interrupted.Capture(cp, "chat", instance) as draft:
        await memory.add_turn("chat", "user", "interrupted question", channel="web")
        await draft.push("display only")
    await memory.add_turn("chat", "user", "continue", channel="web")
    await memory.add_turn("chat", "assistant", "next answer", agent_id="jarvis")
    document, digest = persistence.read_snapshot_for_rewind("chat")
    assert cp.commit_micro_view(cp.clock_snapshot("chat"), history_revision=document["revision"],
                                history_digest=digest, covered_count=2, summary="earlier exchange")
    reopened = CheckpointManager(cp.db_path)
    reopened.initialize()
    try:
        assert reopened.load_micro_view("chat")["summary"] == "earlier exchange"
        fresh = MemoryManager(graph_backend="memory")
        fresh.set_checkpoint_manager(reopened)
        assert await fresh.resume_session("chat")
        history = await fresh.get_history("chat")
        assert "display only" not in str(history)
        shown = await interrupted.for_display(reopened, "chat", instance, history)
        assert [r["interrupted_reply"] for r in shown if "interrupted_reply" in r] == [
            {"text": "display only", "truncated": False}]
    finally:
        reopened.close()
