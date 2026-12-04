"""Synthetic persistence boundary for reviewed Workshop card citations in Chat."""

import json

import pytest

from agents.core import context_refs
from agents.core.memory import conversation, persistence
from agents.core.session_continuation import ContinuationRefused, seed_json

SOURCE = {"board_id": "board_1", "card_id": "card-2", "version": 3}


@pytest.mark.asyncio
async def test_workshop_source_binds_once_to_current_web_question_and_survives_native_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    memory = conversation.ConversationMemory(persist=True)
    memory.instances["destination"] = "native-instance"
    expansion = context_refs.attach_editor_content(None, "Current question", [
        {"name": "Reviewed Workshop card", "text": "synthetic private excerpt"},
    ])
    expansion.workshop_source = SOURCE.copy()
    expansion.history_destination = "destination"
    token = context_refs.bind_attached(expansion)
    try:
        await memory.add_turn("other", "user", "Current question", channel="web")
        await memory.add_turn("destination", "user", "Different question", channel="web")
        await memory.add_turn("destination", "user", "Current question", channel="cli")
        assert expansion.workshop_source == SOURCE
        await memory.add_turn("destination", "user", "Current question", channel="web")
        assert expansion.workshop_source is None
        assert expansion.workshop_source_recorded is True
        await memory.add_turn("destination", "assistant", "Answer", channel="web")
        await memory.add_turn("destination", "user", "Current question", channel="web")
    finally:
        context_refs.reset_attached(token)

    assert all("workshop_source" not in row for row in await memory.get_history("destination"))
    restored = conversation.ConversationMemory(persist=True)
    await restored.resume_session("destination")
    rows = await restored.get_history("destination", include_board_sources=True)
    assert rows[2]["workshop_source"] == SOURCE
    assert all("workshop_source" not in row for i, row in enumerate(rows) if i != 2)
    assert json.loads((tmp_path / "destination.json").read_text(encoding="utf-8"))["turns"][2]["workshop_source"] == SOURCE
    assert '"workshop_source"' in (tmp_path / "destination.jsonl").read_text(encoding="utf-8")
    assert "synthetic private excerpt" not in json.dumps(rows)
    assert json.loads(seed_json(rows))[2]["workshop_source"] == SOURCE


def test_invalid_or_untrusted_workshop_sources_are_omitted_or_refused():
    invalid = [
        {**SOURCE, "excerpt": "private"}, {**SOURCE, "board_id": "../other"},
        {**SOURCE, "card_id": "é"}, {**SOURCE, "version": True}, {**SOURCE, "version": 0},
    ]
    for source in invalid:
        assert "workshop_source" not in conversation.Turn("user", "Question", workshop_source=source).to_dict()
        row = conversation.Turn("user", "Question").to_dict()
        row["workshop_source"] = source
        with pytest.raises(ContinuationRefused, match="invalid_history"):
            seed_json([row])
    for turn in (conversation.Turn("assistant", "Reply", workshop_source=SOURCE),
                 conversation.Turn("user", "Imported", foreign_origin="codex", workshop_source=SOURCE)):
        assert "workshop_source" not in turn.to_dict()


@pytest.mark.asyncio
async def test_failed_or_untrusted_snapshot_does_not_certify_workshop_source(tmp_path, monkeypatch):
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    memory = conversation.ConversationMemory(persist=True)
    expansion = context_refs.attach_editor_content(None, "Question", [{"name": "Card", "text": "reviewed"}])
    expansion.workshop_source = SOURCE.copy()
    expansion.history_destination = "destination"
    token = context_refs.bind_attached(expansion)
    monkeypatch.setattr(conversation, "save_memory", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("full")))
    try:
        with pytest.raises(OSError, match="snapshot"):
            await memory.add_turn("destination", "user", "Question", channel="web")
        assert expansion.workshop_source == SOURCE
        assert expansion.workshop_source_recorded is False
        assert await memory.get_history("destination") == []
        assert not (tmp_path / "destination.jsonl").exists()
    finally:
        context_refs.reset_attached(token)


@pytest.mark.asyncio
async def test_snapshot_without_native_instance_cannot_restore_source(tmp_path, monkeypatch):
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    memory = conversation.ConversationMemory(persist=True)
    expansion = context_refs.attach_editor_content(None, "Question", [{"name": "Card", "text": "reviewed"}])
    expansion.workshop_source = SOURCE.copy()
    expansion.history_destination = "destination"
    token = context_refs.bind_attached(expansion)
    try:
        await memory.add_turn("destination", "user", "Question", channel="web")
    finally:
        context_refs.reset_attached(token)
    restored = conversation.ConversationMemory(persist=True)
    await restored.resume_session("destination")
    assert "workshop_source" not in (await restored.get_history("destination", include_board_sources=True))[0]
