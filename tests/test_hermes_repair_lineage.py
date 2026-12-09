"""Missing-board recovery must keep an imported conversation together."""

import json
import sqlite3
import uuid

import pytest

from agents.core.checkpoint import CheckpointManager
from agents.core.foreign_history import status
from agents.core.session_continuation import ContinuationStore
from scripts import hermes_transfer as transfer
from tests.test_hermes_transfer import fixture
from tests.test_hermes_transfer_projects import _board, _metadata, _project_review


def _continued(tmp_path):
    source, dest = fixture(tmp_path)
    boards, old = _board(dest)
    replacement = boards.create_board(title="Replacement")["id"]
    _, token = _project_review(source, dest, old)
    root = transfer.apply(source, dest, ["chat_one"], token, project_id=old)["sessions"][0]["session_id"]
    cp = CheckpointManager(str(dest / "checkpoints" / "checkpoints.db"))
    cp.initialize()
    try:
        turns = [{"role": "user", "content": "continued", "timestamp": "2026-01-01T00:00:00Z"}]
        child = ContinuationStore(cp).create(root, str(uuid.uuid4()), turns, cp.clock_snapshot(root))["session_id"]
    finally:
        cp.close()
    boards.delete_board(old)
    return dest, root, child, old, replacement


def test_continuation_inherits_project_and_older_unfiled_child_can_be_repaired(tmp_path):
    dest, root, child, old, replacement = _continued(tmp_path)
    meta = _metadata(dest, child)
    assert meta.pop("project_id") == old
    path = dest / "checkpoints" / "checkpoints.db"
    with sqlite3.connect(path) as db:
        db.execute("UPDATE sessions SET metadata=? WHERE id=?", (json.dumps(meta), child))
    report = transfer.repair_project(dest, "chat_one")
    assert report["session_ids"] == [root] and report["continuation_ids"] == [child]
    transfer.repair_project(dest, "chat_one", report["projects"][0]["review_sha256"], project_id=replacement)
    assert _metadata(dest, child) == {**meta, "project_id": replacement}
    assert _metadata(dest, root)["project_id"] == replacement
    cp = CheckpointManager(str(path))
    cp.initialize()
    try:
        assert status(cp, root).kind == "imported"
        assert status(cp, child).kind == "derived"
    finally:
        cp.close()


def test_child_write_failure_rolls_back_root_and_undo_baseline(tmp_path):
    dest, root, child, old, _ = _continued(tmp_path)
    report = transfer.repair_project(dest, "chat_one")
    path = dest / "checkpoints" / "checkpoints.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TRIGGER fail_child BEFORE UPDATE OF metadata ON sessions "
                   "WHEN OLD.id IN (SELECT session_id FROM session_continuations) "
                   "BEGIN SELECT RAISE(ABORT, 'fixture failure'); END")
    with pytest.raises(ValueError):
        transfer.repair_project(dest, "chat_one", report["review_sha256"], detach=True)
    assert _metadata(dest, root)["project_id"] == _metadata(dest, child)["project_id"] == old
    assert transfer.repair_project(dest, "chat_one") == report


def test_changed_child_invalidates_review_and_conflicting_placement_refuses_repair(tmp_path):
    dest, root, child, old, _ = _continued(tmp_path)
    report = transfer.repair_project(dest, "chat_one")
    with sqlite3.connect(dest / "checkpoints" / "checkpoints.db") as db:
        db.execute("UPDATE sessions SET metadata=json_set(metadata,'$.title','edited') WHERE id=?", (child,))
    with pytest.raises(ValueError):
        transfer.repair_project(dest, "chat_one", report["review_sha256"], detach=True)
    assert _metadata(dest, root)["project_id"] == old
    with sqlite3.connect(dest / "checkpoints" / "checkpoints.db") as db:
        db.execute("UPDATE sessions SET metadata=json_set(metadata,'$.project_id','different') WHERE id=?", (child,))
    with pytest.raises(ValueError):
        transfer.repair_project(dest, "chat_one")


def test_board_change_before_commit_rolls_back_every_member(tmp_path, monkeypatch):
    dest, root, child, old, target = _continued(tmp_path)
    token = transfer.repair_project(dest, "chat_one")["projects"][0]["review_sha256"]
    path = dest / "workshop_studio" / "boards.json"
    read = transfer._projects
    calls = 0

    def rename_before_commit(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            data = json.loads(path.read_text(encoding="utf-8"))
            next(b for b in data["boards"] if b["id"] == target)["title"] = "Changed"
            path.write_text(json.dumps(data), encoding="utf-8")
        return read(*args, **kwargs)

    monkeypatch.setattr(transfer, "_projects", rename_before_commit)
    with pytest.raises(ValueError, match="project changed"):
        transfer.repair_project(dest, "chat_one", token, project_id=target)
    assert _metadata(dest, root)["project_id"] == _metadata(dest, child)["project_id"] == old
