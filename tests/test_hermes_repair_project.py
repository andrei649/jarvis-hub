"""Offline repair of Hermes imports whose Workshop project disappeared."""

import hashlib
import json
import sqlite3

import pytest

from agents.core.workshop_studio import WorkshopStudioStore
from scripts import hermes_transfer
from tests.test_hermes_transfer import cli, fixture, review


def _broken_import(tmp_path, monkeypatch, *, complete=False):
    source, destination = fixture(tmp_path)
    with sqlite3.connect(source / "state.db") as db:
        db.execute("DELETE FROM messages WHERE session_id='chat_one'")
        db.executemany(
            "INSERT INTO messages(session_id,role,content,timestamp,active) VALUES (?,?,?,?,1)",
            [("chat_one", "assistant" if i % 2 == 0 else "user", f"turn {i}", 1764547200 + i)
             for i in range(201)],
        )
    source_hash = hashlib.sha256((source / "state.db").read_bytes()).hexdigest()
    boards = WorkshopStudioStore(destination / "workshop_studio" / "boards.json")
    missing = boards.create_board(title="Missing project")["id"]
    target = boards.create_board(title="Available project")["id"]
    board_path = boards.path
    original_boards = json.loads(board_path.read_text(encoding="utf-8"))

    # An unrelated import must survive every repair and failed confirmation.
    base = review(source, destination)
    code, out, err = cli(destination, ["apply", "--source-root", str(source),
                                       "--destination-root", str(destination), "--session", "chat_two",
                                       "--confirm", base["review_sha256"], "--json"])
    assert code == 0, err
    other = json.loads(out)["sessions"][0]
    code, out, err = cli(destination, ["review", "--source-root", str(source),
                                       "--destination-root", str(destination), "--session", "chat_one",
                                       "--with-projects", "--json"])
    assert code == 0, err
    token = next(row["review_sha256"] for row in json.loads(out)["projects"] if row["id"] == missing)
    import_turns = hermes_transfer.import_turns

    def interrupt(*args, **kwargs):
        if kwargs["hermes_part"][1] == 2:
            raise KeyboardInterrupt
        return import_turns(*args, **kwargs)

    if complete:
        imported = hermes_transfer.apply(source, destination, ["chat_one"], token, project_id=missing)
        assert [row["part"] for row in imported["sessions"]] == [1, 2, 3]
    else:
        monkeypatch.setattr(hermes_transfer, "import_turns", interrupt)
        with pytest.raises(KeyboardInterrupt):
            hermes_transfer.apply(source, destination, ["chat_one"], token, project_id=missing)
        monkeypatch.setattr(hermes_transfer, "import_turns", import_turns)
    board_path.write_text(json.dumps({"boards": [b for b in original_boards["boards"]
                                                  if b["id"] != missing]}), encoding="utf-8")
    first, = [r for r in hermes_transfer.receipts(destination)["sessions"]
              if r["external_id"] == "chat_one" and r["part"] == 1]
    assert first["part"] == 1 and first["parts"] == 3
    args = ["--destination-root", str(destination), "--session", "chat_one", "--json"]
    return source, destination, board_path, original_boards, missing, target, first, other, args, source_hash


def _repair_review(destination, args):
    code, out, err = cli(destination, ["repair-project", *args])
    assert code == 0, err
    return json.loads(out)


def test_detach_missing_project_then_retry_remaining_parts(tmp_path, monkeypatch):
    source, destination, _, _, missing, target, first, other, args, source_hash = _broken_import(
        tmp_path, monkeypatch)
    code, out, err = cli(destination, ["receipts", "--destination-root", str(destination),
                                       "--with-projects", "--json"])
    assert code == 0, err
    receipts = {r["external_id"]: r for r in json.loads(out)["sessions"]}
    assert receipts["chat_one"]["project_missing"] is True
    assert "project_missing" not in receipts["chat_two"]
    before = (destination / "checkpoints" / "checkpoints.db").read_bytes()
    report = _repair_review(destination, args)
    assert report["mode"] == "repair_review"
    assert report["external_id"] == "chat_one"
    assert report["missing_project_id"] == missing
    assert report["session_ids"] == [first["session_id"]]
    assert len(report["review_sha256"]) == 64
    assert [(p["id"], p["title"]) for p in report["projects"]] == [(target, "Available project")]
    assert len(report["projects"][0]["review_sha256"]) == 64
    assert (destination / "checkpoints" / "checkpoints.db").read_bytes() == before

    code, out, err = cli(destination, ["repair-project", *args, "--confirm",
                                       report["review_sha256"], "--detach"])
    assert code == 0, err
    result = json.loads(out)
    assert result == {"mode": "repaired", "external_id": "chat_one",
                      "session_ids": [first["session_id"]], "continuation_ids": [],
                      "project_id": None}
    fresh = review(source, destination)
    code, out, err = cli(destination, ["apply", "--source-root", str(source),
                                       "--destination-root", str(destination), "--session", "chat_one",
                                       "--confirm", fresh["review_sha256"], "--json"])
    assert code == 0, err
    parts = json.loads(out)["sessions"]
    assert [r["part"] for r in parts] == [1, 2, 3]
    assert parts[0]["session_id"] == first["session_id"]
    assert all("project_id" not in r for r in parts)
    assert hashlib.sha256((source / "state.db").read_bytes()).hexdigest() == source_hash
    code, out, err = cli(destination, ["receipts", "--destination-root", str(destination), "--json"])
    assert code == 0, err
    assert next(r for r in json.loads(out)["sessions"] if r["external_id"] == "chat_two")["session_id"] == other["session_id"]


def test_refile_all_parts_in_order_and_preserve_undo_rules(tmp_path, monkeypatch):
    source, destination, _, _, missing, target, first, other, args, source_hash = _broken_import(
        tmp_path, monkeypatch, complete=True)
    parts = sorted((r for r in hermes_transfer.receipts(destination)["sessions"]
                    if r["external_id"] == "chat_one"), key=lambda r: r["part"])
    ids = [r["session_id"] for r in parts]
    # Moving an already edited part must never bless its edits for undo.
    with sqlite3.connect(destination / "checkpoints" / "checkpoints.db") as db:
        db.execute("UPDATE sessions SET metadata=json_set(metadata, '$.archived_at', '2026-01-01') WHERE id=?",
                   (ids[0],))
        db.execute("UPDATE sessions SET metadata=json_set(metadata, '$.edited', 1) WHERE id=?", (ids[1],))
    fresh = _repair_review(destination, args)
    chosen = next(p for p in fresh["projects"] if p["id"] == target)
    code, out, err = cli(destination, ["repair-project", *args, "--confirm",
                                       chosen["review_sha256"], "--project", target])
    assert code == 0, err
    assert json.loads(out)["project_id"] == target
    assert json.loads(out)["session_ids"] == ids
    assert json.loads(out)["continuation_ids"] == []
    assert hashlib.sha256((source / "state.db").read_bytes()).hexdigest() == source_hash
    code, out, err = cli(destination, ["receipts", "--destination-root", str(destination),
                                       "--with-projects", "--json"])
    assert code == 0, err
    rows = json.loads(out)["sessions"]
    assert {r["session_id"] for r in rows if r["external_id"] == "chat_one"} == set(ids)
    assert all(r["project_id"] == target and r["project_missing"] is False
               for r in rows if r["external_id"] == "chat_one")
    assert next(r for r in rows if r["external_id"] == "chat_two")["content_sha256"] == other["content_sha256"]

    for row in parts[:2]:
        code, _, _ = cli(destination, ["undo", "--destination-root", str(destination),
                                       "--session", row["session_id"],
                                       "--confirm", row["content_sha256"], "--json"])
        assert code == 2
    # An unchanged repaired seed remains undoable.
    code, out, err = cli(destination, ["undo", "--destination-root", str(destination),
                                       "--session", ids[2],
                                       "--confirm", parts[2]["content_sha256"], "--json"])
    assert code == 0, err
    assert json.loads(out)["undone"] is True


@pytest.mark.parametrize("extra", [
    ["--detach"], ["--confirm", "0" * 64, "--detach"],
    ["--confirm", "0" * 64, "--project", "board-invalid"],
])
def test_repair_rejects_missing_or_wrong_confirmation(tmp_path, monkeypatch, extra):
    _, destination, _, _, _, _, first, _, args, _ = _broken_import(tmp_path, monkeypatch)
    code, _, _ = cli(destination, ["repair-project", *args, *extra])
    assert code == 2
    assert hermes_transfer.receipts(destination)["sessions"][0]["session_id"] == first["session_id"]


def test_repair_refuses_invalid_choices_and_stale_target(tmp_path, monkeypatch):
    _, destination, board_path, original_boards, missing, target, first, _, args, _ = _broken_import(
        tmp_path, monkeypatch)
    report = _repair_review(destination, args)
    chosen = next(p for p in report["projects"] if p["id"] == target)
    invalid = [
        ["--source-root", str(tmp_path / "hermes")],
        ["--session", "chat_two"],
        ["--page", "2"],
        ["--confirm", report["review_sha256"]],
        ["--confirm", report["review_sha256"], "--detach", "--project", target],
        ["--confirm", report["review_sha256"], "--project", target],
        ["--confirm", chosen["review_sha256"], "--detach"],
    ]
    for extra in invalid:
        assert cli(destination, ["repair-project", *args, *extra])[0] == 2

    boards = json.loads(board_path.read_text(encoding="utf-8"))
    boards["boards"][0]["title"] = "Changed target"
    board_path.write_text(json.dumps(boards), encoding="utf-8")
    assert cli(destination, ["repair-project", *args, "--confirm", chosen["review_sha256"],
                             "--project", target])[0] == 2
    board_path.write_text(json.dumps(original_boards), encoding="utf-8")
    assert cli(destination, ["repair-project", *args, "--confirm", report["review_sha256"],
                             "--detach"])[0] == 2
    assert hermes_transfer.receipts(destination)["sessions"][0]["session_id"] == first["session_id"]
    assert missing in {b["id"] for b in original_boards["boards"]}
