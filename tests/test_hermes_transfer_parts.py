"""Synthetic multipart Hermes transfer and recovery; no live profile or network."""

import sqlite3

import pytest

from agents.core.checkpoint import CheckpointManager
from agents.core.foreign_history import seed
from scripts import hermes_transfer
from tests.test_hermes_transfer import fixture


def _replace_chat(source, contents, *, same_timestamp=False):
    with sqlite3.connect(source / "state.db") as db:
        db.execute("DELETE FROM messages WHERE session_id='chat_one'")
        db.executemany(
            "INSERT INTO messages(session_id,role,content,timestamp,active) VALUES (?,?,?,?,1)",
            [("chat_one", "user" if i % 2 == 0 else "assistant", content,
              1764547200.0 if same_timestamp else 1764547200.0 + i)
             for i, content in enumerate(contents)],
        )


def _review(source, destination):
    report = hermes_transfer.review(source, destination, external_ids=["chat_one"])
    return report, report["sessions"][0]


def _apply(source, destination, report):
    return hermes_transfer.apply(source, destination, ["chat_one"], report["review_sha256"])["sessions"]


def _seeds(destination, sessions):
    cp = CheckpointManager(str(destination / "checkpoints" / "checkpoints.db"))
    cp.initialize()
    try:
        return [seed(cp, part["session_id"]) for part in sessions], [
            cp.session_title(part["session_id"])["title"] for part in sessions]
    finally:
        cp.close()


def test_long_chat_has_ordered_native_parts_and_offline_receipts(tmp_path):
    source, destination = fixture(tmp_path)
    contents = [f"synthetic turn {i:03d}" for i in range(101)]
    _replace_chat(source, contents)
    report = hermes_transfer.review(source, destination, external_ids=["chat_one", "chat_two"])
    row = report["sessions"][0]
    assert row["status"] == "selectable"
    assert row["text_turns"] == 101
    assert row["parts"] == 2 and row["imported_parts"] == 0

    result = hermes_transfer.apply(
        source, destination, ["chat_one", "chat_two"], report["review_sha256"])["sessions"]
    assert [part["external_id"] for part in result] == ["chat_one", "chat_one", "chat_two"]
    parts = result[:2]
    assert result[2]["turn_count"] == 1 and "part" not in result[2]
    assert len(parts) == 2
    assert [(part["external_id"], part["part"], part["parts"]) for part in parts] == [
        ("chat_one", 1, 2), ("chat_one", 2, 2)]
    assert len({part["session_id"] for part in parts}) == 2
    seeds, titles = _seeds(destination, parts)
    assert [turn["content"] for chunk in seeds for turn in chunk] == contents
    assert all(0 < len(chunk) <= 100 for chunk in seeds)
    assert all(all(turn["foreign_origin"] == "hermes" for turn in chunk) for chunk in seeds)
    assert all(str(i) in title for i, title in enumerate(titles, 1))

    _, row = _review(source, destination)
    assert row["parts"] == row["imported_parts"] == 2
    receipts = [part for part in hermes_transfer.receipts(destination)["sessions"]
                if part["external_id"] == "chat_one"]
    assert {(part["session_id"], part["part"], part["parts"]) for part in receipts} == {
        (part["session_id"], part["part"], part["parts"]) for part in parts}
    assert all(part["external_id"] == "chat_one" for part in receipts)


def test_identical_chunks_keep_distinct_identity_after_partial_undo_retry(tmp_path):
    source, destination = fixture(tmp_path)
    _replace_chat(source, ["identical synthetic text"] * 200, same_timestamp=True)
    report, row = _review(source, destination)
    assert row["parts"] == 2
    first, second = _apply(source, destination, report)
    assert first["content_sha256"] == second["content_sha256"]
    assert first["session_id"] != second["session_id"]
    assert hermes_transfer.undo(destination, first["session_id"], first["content_sha256"])["undone"]

    fresh, row = _review(source, destination)
    assert row["parts"] == 2 and row["imported_parts"] == 1
    retry = _apply(source, destination, fresh)
    assert [part["part"] for part in retry] == [1, 2]
    assert retry[0]["session_id"] != first["session_id"]
    assert retry[1]["session_id"] == second["session_id"]
    assert len(hermes_transfer.receipts(destination)["sessions"]) == 2


def test_edit_or_append_to_imported_source_conflicts_without_duplicate(tmp_path):
    source, destination = fixture(tmp_path)
    _replace_chat(source, [f"synthetic turn {i:03d}" for i in range(101)])
    report, _ = _review(source, destination)
    original = _apply(source, destination, report)
    with sqlite3.connect(source / "state.db") as db:
        db.execute("UPDATE messages SET content='edited synthetic text' WHERE session_id='chat_one' "
                   "AND id=(SELECT MIN(id) FROM messages WHERE session_id='chat_one')")
    edited_report, row = _review(source, destination)
    assert row["status"] == "conflict" and row["conflict"] == "changed_source_conflict"
    with pytest.raises(ValueError, match="changed_source_conflict"):
        _apply(source, destination, edited_report)
    with sqlite3.connect(source / "state.db") as db:
        db.execute("UPDATE messages SET content='synthetic turn 000' WHERE session_id='chat_one' "
                   "AND id=(SELECT MIN(id) FROM messages WHERE session_id='chat_one')")
        db.execute("INSERT INTO messages(session_id,role,content,timestamp,active) "
                   "VALUES ('chat_one','user','appended synthetic text',1764547400,1)")
    appended_report, row = _review(source, destination)
    assert row["status"] == "conflict" and row["conflict"] == "changed_source_conflict"
    with pytest.raises(ValueError, match="changed_source_conflict"):
        _apply(source, destination, appended_report)
    assert {part["session_id"] for part in hermes_transfer.receipts(destination)["sessions"]} == {
        part["session_id"] for part in original}


def test_multibyte_seed_stays_under_native_byte_limit_and_renamed_part_refuses_undo(tmp_path):
    from agents.core.session_continuation import MAX_SEED_BYTES

    source, destination = fixture(tmp_path)
    contents = [f"{i:02d}:" + "é" * 30000 for i in range(10)]
    _replace_chat(source, contents)
    report, row = _review(source, destination)
    assert row["parts"] > 1 and row["imported_parts"] == 0
    parts = _apply(source, destination, report)
    seeds, _ = _seeds(destination, parts)
    assert [turn["content"] for chunk in seeds for turn in chunk] == contents
    assert all(len(chunk) <= 100 for chunk in seeds)
    with sqlite3.connect(destination / "checkpoints" / "checkpoints.db") as db:
        sizes = db.execute("SELECT length(CAST(seed_json AS BLOB)) FROM session_imports "
                           "WHERE source='hermes' AND external_id='chat_one'").fetchall()
    assert len(sizes) == len(parts)
    assert all(size <= MAX_SEED_BYTES for size, in sizes)

    cp = CheckpointManager(str(destination / "checkpoints" / "checkpoints.db"))
    cp.initialize()
    try:
        assert cp.set_session_title(parts[0]["session_id"], "Owner renamed part", "manual",
                                    replace=("imported",))
    finally:
        cp.close()
    try:
        hermes_transfer.undo(destination, parts[0]["session_id"], parts[0]["content_sha256"])
    except ValueError as exc:
        assert "import_changed" in str(exc)
    else:
        raise AssertionError("renamed part must be preserved")
    assert hermes_transfer.undo(destination, parts[1]["session_id"], parts[1]["content_sha256"])["undone"]
