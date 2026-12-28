"""Synthetic offline Hermes transfer into an existing local project."""

import json
import sqlite3

import pytest

from agents.core.workshop_studio import WorkshopStudioStore
from scripts import hermes_transfer
from tests.test_hermes_transfer import cli, fixture


def _board(destination, title="Project One"):
    store = WorkshopStudioStore(destination / "workshop_studio" / "boards.json")
    return store, store.create_board(title=title)["id"]


def _project_review(source, destination, project_id):
    report = hermes_transfer.review(source, destination, with_projects=True)
    return report, next(row["review_sha256"] for row in report["projects"]
                        if row["id"] == project_id)


def _metadata(destination, session_id):
    with sqlite3.connect(destination / "checkpoints" / "checkpoints.db") as db:
        row = db.execute("SELECT metadata FROM sessions WHERE id=?", (session_id,)).fetchone()
    assert row is not None
    return json.loads(row[0])


def test_project_review_is_opt_in_redacted_and_bound_to_each_target(tmp_path):
    source, destination = fixture(tmp_path)
    secret = "sk-" + "a" * 48
    store, first = _board(destination, "First " + secret)
    second = store.create_board(title="Second", goal="private board contents")["id"]

    default = hermes_transfer.review(source, destination)
    assert "projects" not in default
    report, first_hash = _project_review(source, destination, first)
    assert {row["id"] for row in report["projects"]} == {first, second}
    assert all(set(row) == {"id", "title", "review_sha256"} for row in report["projects"])
    assert secret not in json.dumps(report)
    assert "private board contents" not in json.dumps(report)
    assert first_hash != report["review_sha256"]
    assert first_hash != next(row["review_sha256"] for row in report["projects"]
                              if row["id"] == second)

    code, out, err = cli(destination, ["review", "--source-root", str(source),
                                        "--destination-root", str(destination),
                                        "--with-projects", "--json"])
    assert code == 0, err
    assert json.loads(out)["projects"] == report["projects"]


def test_project_apply_requires_target_specific_review_before_import(tmp_path):
    source, destination = fixture(tmp_path)
    store, first = _board(destination)
    second = store.create_board(title="Project Two")["id"]
    report, first_hash = _project_review(source, destination, first)
    second_hash = next(row["review_sha256"] for row in report["projects"]
                       if row["id"] == second)

    for token, target in ((report["review_sha256"], first), (first_hash, second),
                          (second_hash, first)):
        with pytest.raises(ValueError):
            hermes_transfer.apply(source, destination, ["chat_one"], token,
                                  project_id=target)
        assert hermes_transfer.receipts(destination)["sessions"] == []


@pytest.mark.parametrize("change", ["rename", "delete"])
def test_changed_project_refuses_stale_review_before_import(tmp_path, change):
    source, destination = fixture(tmp_path)
    store, project_id = _board(destination)
    _, token = _project_review(source, destination, project_id)
    if change == "rename":
        store.update_board(project_id, {"title": "Renamed project"})
    else:
        store.delete_board(project_id)
    with pytest.raises(ValueError):
        hermes_transfer.apply(source, destination, ["chat_one"], token,
                              project_id=project_id)
    assert hermes_transfer.receipts(destination)["sessions"] == []


def test_project_apply_retry_receipts_and_undo_via_cli(tmp_path):
    source, destination = fixture(tmp_path)
    _, project_id = _board(destination)
    _, token = _project_review(source, destination, project_id)
    args = ["apply", "--source-root", str(source), "--destination-root", str(destination),
            "--session", "chat_one", "--project", project_id, "--confirm", token, "--json"]
    code, out, err = cli(destination, args)
    assert code == 0, err
    first = json.loads(out)["sessions"][0]
    assert first["project_id"] == project_id
    assert _metadata(destination, first["session_id"])["project_id"] == project_id
    assert hermes_transfer.receipts(destination)["sessions"][0]["project_id"] == project_id

    code, out, err = cli(destination, args)
    assert code == 0, err
    assert json.loads(out)["sessions"][0]["session_id"] == first["session_id"]
    assert _metadata(destination, first["session_id"])["project_id"] == project_id
    assert hermes_transfer.undo(destination, first["session_id"], first["content_sha256"])["undone"]
    assert hermes_transfer.receipts(destination)["sessions"] == []


def test_partial_split_cannot_redirect_remaining_part_to_another_project(tmp_path, monkeypatch):
    source, destination = fixture(tmp_path)
    with sqlite3.connect(source / "state.db") as db:
        db.execute("DELETE FROM messages WHERE session_id='chat_one'")
        db.executemany(
            "INSERT INTO messages(session_id,role,content,timestamp,active) VALUES (?,?,?,?,1)",
            [("chat_one", "user", f"synthetic turn {i:03d}", 1764547200.0 + i)
             for i in range(101)],
        )
    store, first = _board(destination)
    second = store.create_board(title="Project Two")["id"]
    _, first_hash = _project_review(source, destination, first)
    original = hermes_transfer.import_turns
    calls = 0

    def interrupt(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        return original(*args, **kwargs)

    monkeypatch.setattr(hermes_transfer, "import_turns", interrupt)
    with pytest.raises(KeyboardInterrupt):
        hermes_transfer.apply(source, destination, ["chat_one"], first_hash,
                              project_id=first)
    monkeypatch.setattr(hermes_transfer, "import_turns", original)
    first_receipt, = hermes_transfer.receipts(destination)["sessions"]
    assert first_receipt["project_id"] == first
    _, second_hash = _project_review(source, destination, second)
    with pytest.raises(ValueError):
        hermes_transfer.apply(source, destination, ["chat_one"], second_hash,
                              project_id=second)
    assert hermes_transfer.receipts(destination)["sessions"] == [first_receipt]
    _, retry_hash = _project_review(source, destination, first)
    parts = hermes_transfer.apply(source, destination, ["chat_one"], retry_hash,
                                  project_id=first)["sessions"]
    assert len(parts) == 2
    assert {part["project_id"] for part in parts} == {first}
    assert {part["project_id"] for part in hermes_transfer.receipts(destination)["sessions"]} == {first}


def test_legacy_apply_without_project_still_works(tmp_path):
    source, destination = fixture(tmp_path)
    _, project_id = _board(destination)
    default = hermes_transfer.review(source, destination)
    imported, = hermes_transfer.apply(source, destination, ["chat_one"],
                                      default["review_sha256"])["sessions"]
    assert _metadata(destination, imported["session_id"]).get("project_id") is None
    assert imported["session_id"] in {row["session_id"]
                                      for row in hermes_transfer.receipts(destination)["sessions"]}
    assert project_id not in json.dumps(hermes_transfer.receipts(destination))


def test_project_removed_mid_batch_stops_before_next_chat_and_keeps_undo(tmp_path, monkeypatch):
    source, destination = fixture(tmp_path)
    with sqlite3.connect(source / "state.db") as db:
        db.execute("UPDATE sessions SET title=NULL WHERE id='chat_one'")
    store, project = _board(destination)
    _, token = _project_review(source, destination, project)
    commit = hermes_transfer.import_turns

    def remove_after_first(*args, **kwargs):
        receipt = commit(*args, **kwargs)
        store.delete_board(project)
        return receipt

    monkeypatch.setattr(hermes_transfer, "import_turns", remove_after_first)
    with pytest.raises(ValueError, match="project unavailable"):
        hermes_transfer.apply(source, destination, ["chat_one", "chat_two"], token, project_id=project)
    saved, = hermes_transfer.receipts(destination)["sessions"]
    assert saved["external_id"] == "chat_one" and saved["project_id"] == project
    assert hermes_transfer.undo(destination, saved["session_id"], saved["content_sha256"])["undone"]


def test_project_copy_replacement_needs_new_review_but_unrelated_edits_do_not(tmp_path):
    source, destination = fixture(tmp_path)
    store, project = _board(destination)
    _, token = _project_review(source, destination, project)
    store.create_board(title="Another project")
    store.update_board(project, {"goal": "Updated goal"})
    assert _project_review(source, destination, project)[1] == token
    state = json.loads(store.path.read_text(encoding="utf-8"))
    next(b for b in state["boards"] if b["id"] == project)["created_at"] += 1
    store.path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ValueError, match="review changed"):
        hermes_transfer.apply(source, destination, ["chat_one"], token, project_id=project)
    assert not (destination / "checkpoints").exists()
