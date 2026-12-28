"""Synthetic offline Hermes-to-Nerva text transfer; no active profile or network."""

import hashlib
import io
import json
import sqlite3

import pytest

from agents.cli.nerva import Context, main
from agents.core.checkpoint import CheckpointManager
from agents.core.foreign_history import seed, status


def test_three_source_receipt_schema_upgrades_without_losing_rows():
    from agents.core import foreign_history

    with sqlite3.connect(":memory:") as db:
        legacy = foreign_history._IMPORT_TABLE.replace(",'hermes'", "")
        assert "'hermes'" not in legacy
        db.execute(legacy)
        db.execute("INSERT INTO session_imports VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            "existing", "instance", "imported", "claude", "old", "a" * 64, "b" * 64,
            "request", "[]", "c" * 64, None, "2026-01-01", 0))
        foreign_history.initialize(db)
        assert db.execute("SELECT source FROM session_imports WHERE session_id='existing'").fetchone() == ("claude",)
        assert "'hermes'" in db.execute("SELECT sql FROM sqlite_master WHERE name='session_imports'").fetchone()[0]


def fixture(tmp_path):
    source, destination = tmp_path / "hermes", tmp_path / "nerva"
    source.mkdir()
    destination.mkdir()
    with sqlite3.connect(source / "state.db") as db:
        db.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at REAL, title TEXT, hidden INTEGER DEFAULT 0)")
        db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, "
                   "content TEXT, timestamp REAL, active INTEGER, tool_calls TEXT, tool_call_id TEXT, "
                   "display_kind TEXT, display_metadata TEXT, _compressed_summary INTEGER DEFAULT 0)")
        db.execute("CREATE INDEX idx_messages_session ON messages(session_id,id)")
        db.executemany("INSERT INTO sessions(id,started_at,title) VALUES (?,?,?)", [
            ("chat_one", 1764547200.0, "One"), ("chat_two", 1764547300.0, "Two")])
        db.executemany("INSERT INTO messages(id,session_id,role,content,timestamp,active,tool_calls,tool_call_id) "
                       "VALUES (?,?,?,?,?,?,?,?)", [
            (1, "chat_one", "user", "synthetic hello", 1764547200.0, 1, None, None),
            (2, "chat_one", "assistant", "synthetic answer", 1764547201.0, 1, None, None),
            (3, "chat_one", "tool", "tool result excluded", 1764547202.0, 1, None, None),
            (4, "chat_two", "user", "second", 1764547300.0, 1, None, None),
        ])
    return source, destination


def cli(destination, args):
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={"JARVIS_HOME": str(destination)}, out=out, err=err,
                  inp=io.StringIO(), client_factory=lambda _env: pytest.fail("network used"))
    code = main(["import", "transfer-hermes", *args], context=ctx)
    return code, out.getvalue(), err.getvalue()


def review(source, destination):
    code, out, err = cli(destination, ["review", "--source-root", str(source),
                                      "--destination-root", str(destination), "--json"])
    assert code == 0, err
    return json.loads(out)


def test_hidden_and_summary_rows_never_enter_visible_history(tmp_path):
    source, destination = fixture(tmp_path)
    with sqlite3.connect(source / "state.db") as db:
        db.execute("INSERT INTO sessions VALUES ('private_chat', 999, 'hidden title', 1)")
        db.execute("UPDATE messages SET tool_calls='[{},{}]' WHERE id=2")
        db.executemany("INSERT INTO messages(session_id,role,content,timestamp,active,display_kind,"
                       "display_metadata,_compressed_summary) VALUES ('chat_one','user',?,123,1,?,?,?)", [
            ("private hidden", "hidden", None, 0),
            ("private failure", "failed_turn", None, 0),
            ("private instruction", None, '{"model_only":true}', 0),
            ("invalid metadata", None, "{", 0),
            ("private summary", None, None, 1),
            ("[CONTEXT SUMMARY]: internal", None, None, 0),
            ("prefix [END OF PRIOR CONTEXT — COMPACTION SUMMARY BELOW] internal", None, None, 0),
        ])
    report = review(source, destination)
    assert report["total_sessions"] == 2 and "hidden title" not in json.dumps(report)
    assert report["sessions"][1]["rows_with_tool_metadata_removed"] == 1
    assert report["sessions"][1]["text_turns"] == 2
    assert report["sessions"][1]["omitted_rows"] == 8
    code, out, err = cli(destination, ["apply", "--source-root", str(source), "--destination-root",
                                      str(destination), "--session", "chat_one",
                                      "--confirm", report["review_sha256"], "--json"])
    assert code == 0, err
    assert json.loads(out)["sessions"][0]["turn_count"] == 2
    assert b"private instruction" not in (destination / "checkpoints" / "checkpoints.db").read_bytes()


def test_review_apply_repeat_retrieve_and_undo(tmp_path):
    source, destination = fixture(tmp_path)
    before = hashlib.sha256((source / "state.db").read_bytes()).hexdigest()
    report = review(source, destination)
    assert [r["id"] for r in report["sessions"]] == ["chat_two", "chat_one"]
    assert report["sessions"][1]["omitted_rows"] == 1
    assert not list(destination.iterdir())
    args = ["apply", "--source-root", str(source), "--destination-root", str(destination),
            "--session", "chat_one", "--confirm", report["review_sha256"], "--json"]
    code, out, err = cli(destination, args)
    assert code == 0, err
    first = json.loads(out)["sessions"][0]
    assert first["source"] == "hermes" and first["turn_count"] == 2
    code, out, err = cli(destination, args)
    assert code == 0, err
    assert json.loads(out)["sessions"][0]["session_id"] == first["session_id"]
    assert review(source, destination)["sessions"][1]["conflict"] == "already_imported"
    cp = CheckpointManager(str(destination / "checkpoints" / "checkpoints.db"))
    cp.initialize()
    try:
        assert status(cp, first["session_id"]).source == "hermes"
        assert cp.session_title(first["session_id"])["title"] == "Hermes · One"
        assert [r["content"] for r in seed(cp, first["session_id"])] == [
            "synthetic hello", "synthetic answer"]
        assert all(r["foreign_origin"] == "hermes" for r in seed(cp, first["session_id"]))
    finally:
        cp.close()
    code, out, err = cli(destination, ["undo", "--destination-root", str(destination),
                                      "--session", first["session_id"],
                                      "--confirm", first["content_sha256"], "--json"])
    assert code == 0, err
    assert json.loads(out)["undone"] is True
    for path in (destination / "checkpoints").glob("checkpoints.db*"):
        assert b"synthetic answer" not in path.read_bytes()
    assert hashlib.sha256((source / "state.db").read_bytes()).hexdigest() == before


def test_interrupted_batch_is_repeatable_and_changed_chat_survives_undo(tmp_path, monkeypatch):
    from scripts import hermes_transfer

    source, destination = fixture(tmp_path)
    token = review(source, destination)["review_sha256"]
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
        hermes_transfer.apply(source, destination, ["chat_one", "chat_two"], token)
    # Recover the committed prefix even if the source is no longer available.
    offline = source.rename(tmp_path / "offline")
    args = ["receipts", "--destination-root", str(destination), "--json"]
    code, out, err = cli(destination, args)
    assert code == 0, err
    assert "synthetic hello" not in out
    recovered, = json.loads(out)["sessions"]
    assert recovered["external_id"] == "chat_one"
    assert set(recovered) == {"external_id", "session_id", "content_sha256"}
    offline.rename(source)
    monkeypatch.setattr(hermes_transfer, "import_turns", original)
    result = hermes_transfer.apply(source, destination, ["chat_one", "chat_two"], token)
    one, two = result["sessions"]
    assert recovered == {key: one[key] for key in recovered}
    assert result["source_sha256"] == hashlib.sha256((source / "state.db").read_bytes()).hexdigest()
    assert one["external_id"] == "chat_one" and two["external_id"] == "chat_two"
    cp = CheckpointManager(str(destination / "checkpoints" / "checkpoints.db"))
    cp.initialize()
    try:
        with cp._lock, cp._conn:
            cp._conn.execute("UPDATE sessions SET metadata=? WHERE id=?",
                             (json.dumps({"edited": True}), one["session_id"]))
    finally:
        cp.close()
    code, _, err = cli(destination, ["undo", "--destination-root", str(destination),
                                     "--session", one["session_id"],
                                     "--confirm", one["content_sha256"]])
    assert code == 2 and "import_changed" in err
    assert hermes_transfer.undo(destination, two["session_id"], two["content_sha256"])["undone"]


def test_changed_source_wrong_profile_and_active_target_refused(tmp_path):
    from agents.core import install_identity

    source, destination = fixture(tmp_path)
    token = review(source, destination)["review_sha256"]
    other = tmp_path / "other"
    other.mkdir()
    code, _, err = cli(other, ["apply", "--source-root", str(source),
                               "--destination-root", str(destination), "--session", "chat_one",
                               "--confirm", token])
    assert code == 2 and "selected Nerva profile" in err
    install_identity.acquire_hub_lock(destination)
    code, _, err = cli(destination, ["apply", "--source-root", str(source),
                                     "--destination-root", str(destination), "--session", "chat_one",
                                     "--confirm", token])
    install_identity.release_hub_lock()
    assert code == 2 and "active" in err
    with sqlite3.connect(source / "state.db") as db:
        db.execute("INSERT INTO messages(id,session_id,role,content,timestamp,active) "
                   "VALUES (5,'chat_two','assistant','changed',1764547301,1)")
    code, _, err = cli(destination, ["apply", "--source-root", str(source),
                                     "--destination-root", str(destination), "--session", "chat_two",
                                     "--confirm", token])
    assert code == 2 and "review changed" in err


def test_changed_conversation_reports_conflict_without_duplicate(tmp_path):
    source, destination = fixture(tmp_path)
    first_review = review(source, destination)
    code, out, err = cli(destination, ["apply", "--source-root", str(source),
                                       "--destination-root", str(destination), "--session", "chat_one",
                                       "--confirm", first_review["review_sha256"], "--json"])
    assert code == 0, err
    original_id = json.loads(out)["sessions"][0]["session_id"]
    with sqlite3.connect(source / "state.db") as db:
        db.execute("UPDATE messages SET content='edited offline copy' WHERE id=1")
    second_review = review(source, destination)
    assert second_review["sessions"][1]["conflict"] == "changed_source_conflict"
    code, _, err = cli(destination, ["apply", "--source-root", str(source),
                                     "--destination-root", str(destination), "--session", "chat_one",
                                     "--confirm", second_review["review_sha256"]])
    assert code == 2 and "changed_source_conflict" in err
    with sqlite3.connect(destination / "checkpoints" / "checkpoints.db") as db:
        assert db.execute("SELECT session_id FROM session_imports WHERE source='hermes'").fetchall() == [(original_id,)]


def test_named_profile_must_use_its_resolved_data_root(tmp_path):
    from agents.core.paths import data_root

    source, _ = fixture(tmp_path)
    base = tmp_path / "base"
    base.mkdir()
    env = {"JARVIS_HOME": str(base), "JARVIS_PROFILE": "work"}
    selected = data_root(env)
    selected.mkdir(parents=True)
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ=env, out=out, err=err, inp=io.StringIO(),
                  client_factory=lambda _env: pytest.fail("network used"))
    assert main(["import", "transfer-hermes", "review", "--source-root", str(source),
                 "--destination-root", str(selected), "--json"], context=ctx) == 0
    assert json.loads(out.getvalue())["sessions"][0]["id"] == "chat_two"
    assert main(["import", "transfer-hermes", "review", "--source-root", str(source),
                 "--destination-root", str(base)], context=ctx) == 2
    assert "selected Nerva profile" in err.getvalue()
    assert not list(selected.iterdir())


def test_structured_content_and_incomplete_database_are_refused(tmp_path):
    source, destination = fixture(tmp_path)
    with sqlite3.connect(source / "state.db") as db:
        db.execute("UPDATE messages SET content=? WHERE id=4", ("\x00json:[{\"type\":\"image\"}]",))
    report = review(source, destination)
    assert report["sessions"][0]["status"] == "unsupported"
    assert report["sessions"][0]["reason"] == "no_text_turns"
    (source / "state.db-wal").write_bytes(b"incomplete copy")
    code, _, err = cli(destination, ["review", "--source-root", str(source),
                                     "--destination-root", str(destination)])
    assert code == 2 and "complete SQLite backup" in err
    assert not list(destination.iterdir())


def test_missing_visibility_information_refuses_the_whole_source(tmp_path):
    source, destination = fixture(tmp_path)
    with sqlite3.connect(source / "state.db") as db:
        db.execute("ALTER TABLE messages RENAME COLUMN display_metadata TO unknown_visibility")
    code, out, err = cli(destination, ["review", "--source-root", str(source),
                                      "--destination-root", str(destination)])
    assert code == 2 and not out and "unsupported Hermes conversation database" in err
    assert not list(destination.iterdir())


def test_recent_pages_and_exact_review_bind_selected_ids(tmp_path):
    source, destination = fixture(tmp_path)
    with sqlite3.connect(source / "state.db") as db:
        db.executemany("INSERT INTO sessions(id,started_at,title) VALUES (?,?,?)", [
            (f"new_{i:03d}", 1764547400.0 + i, "Recent") for i in range(600)])
        db.executemany("INSERT INTO messages(session_id,role,content,timestamp,active) VALUES (?,?,?,?,1)", [
            (f"new_{i:03d}", "user", "synthetic", 1764547400.0 + i) for i in range(600)])
    before = hashlib.sha256((source / "state.db").read_bytes()).hexdigest()
    first = review(source, destination)
    assert first["total_sessions"] == 602 and first["total_pages"] == 13
    assert first["shown"] == 50 and first["sessions"][0]["id"] == "new_599"
    assert first["counts"] == {"selectable": 50, "unsupported": 0, "conflict": 0, "already_imported": 0}
    code, out, err = cli(destination, ["review", "--source-root", str(source),
                                       "--destination-root", str(destination), "--page", "13", "--json"])
    assert code == 0, err
    last = json.loads(out)
    assert [row["id"] for row in last["sessions"]] == ["chat_two", "chat_one"]
    code, _, err = cli(destination, ["apply", "--source-root", str(source),
                                     "--destination-root", str(destination), "--session", "chat_one",
                                     "--confirm", first["review_sha256"]])
    assert code == 2 and "not reviewed" in err
    code, out, err = cli(destination, ["review", "--source-root", str(source),
                                       "--destination-root", str(destination), "--session", "chat_one",
                                       "--json"])
    assert code == 0, err
    exact = json.loads(out)
    assert exact["scope"] == "selected" and exact["shown"] == 1
    code, _, err = cli(destination, ["apply", "--source-root", str(source),
                                     "--destination-root", str(destination), "--session", "chat_two",
                                     "--confirm", exact["review_sha256"]])
    assert code == 2 and "not reviewed" in err
    code, out, err = cli(destination, ["apply", "--source-root", str(source),
                                       "--destination-root", str(destination), "--session", "chat_one",
                                       "--confirm", exact["review_sha256"], "--json"])
    assert code == 0, err
    assert json.loads(out)["sessions"][0]["external_id"] == "chat_one"
    assert hashlib.sha256((source / "state.db").read_bytes()).hexdigest() == before


def test_title_secret_crossing_display_limit_is_redacted_first(tmp_path):
    source, destination = fixture(tmp_path)
    token = "sk-" + "A" * 40
    with sqlite3.connect(source / "state.db") as db:
        db.execute("UPDATE sessions SET title=? WHERE id='chat_one'", ("x" * 95 + token,))
    report = review(source, destination)
    title = next(row["title"] for row in report["sessions"] if row["id"] == "chat_one")
    assert "sk-" not in title and token not in title


def test_malformed_source_sql_error_is_generic(tmp_path):
    source, destination = fixture(tmp_path)
    with sqlite3.connect(source / "state.db") as db:
        db.execute("DROP TABLE messages")
        db.execute("CREATE VIEW messages AS SELECT 1 AS secret_marker")
    code, out, err = cli(destination, ["review", "--source-root", str(source),
                                      "--destination-root", str(destination)])
    assert code == 2 and not out
    assert "unsupported Hermes conversation database" in err and "secret_marker" not in err

def test_receipts_do_not_create_an_empty_profile_or_cross_profiles(tmp_path):
    source, destination = fixture(tmp_path)
    args = ["receipts", "--destination-root", str(destination)]
    code, out, err = cli(destination, [*args, "--json"])
    assert code == 0, err
    assert json.loads(out)["sessions"] == []
    assert not (destination / "checkpoints").exists()
    assert cli(source, args)[0] == 2
    assert cli(destination, [*args, "--source-root", str(source)])[0] == 2


def test_split_review_rejects_old_page_consent_and_recovers_after_interruption(tmp_path, monkeypatch):
    from scripts import hermes_transfer as transfer

    source, destination = fixture(tmp_path)
    with sqlite3.connect(source / "state.db") as db:
        db.execute("DELETE FROM messages WHERE session_id='chat_one'")
        # A question at the 100th position must stay with its answer.
        db.executemany("INSERT INTO messages(session_id,role,content,timestamp,active) VALUES (?,?,?,?,1)",
                       [("chat_one", "assistant" if i % 2 == 0 else "user", f"turn {i}", 1764547200 + i)
                        for i in range(201)])
    original = hashlib.sha256((source / "state.db").read_bytes()).hexdigest()
    old = hashlib.sha256((str(destination) + "\0" + original + "\0page:1").encode()).hexdigest()
    with pytest.raises(ValueError, match="review changed"):
        transfer.apply(source, destination, ["chat_one"], old)
    assert not list(destination.iterdir())
    token = review(source, destination)["review_sha256"]
    commit = transfer.import_turns

    def interrupt(*args, **kwargs):
        if kwargs["hermes_part"][1] == 2:
            raise KeyboardInterrupt
        return commit(*args, **kwargs)

    monkeypatch.setattr(transfer, "import_turns", interrupt)
    with pytest.raises(KeyboardInterrupt):
        transfer.apply(source, destination, ["chat_one"], token)
    first, = transfer.receipts(destination)["sessions"]
    assert first["part"] == 1 and first["parts"] == 3
    monkeypatch.setattr(transfer, "import_turns", commit)
    # A new snapshot needs review, but renaming the source must not duplicate
    # previously committed messages or overwrite their local titles.
    with sqlite3.connect(source / "state.db") as db:
        db.execute("UPDATE sessions SET title='New name' WHERE id='chat_one'")
    assert hashlib.sha256((source / "state.db").read_bytes()).hexdigest() != original
    original = hashlib.sha256((source / "state.db").read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="review changed"):
        transfer.apply(source, destination, ["chat_one"], token)
    fresh = review(source, destination)
    assert fresh["sessions"][1]["imported_parts"] == 1
    result = transfer.apply(source, destination, ["chat_one"], fresh["review_sha256"])["sessions"]
    assert [r["turn_count"] for r in result] == [99, 100, 2]
    assert first["session_id"] == result[0]["session_id"]
    for row in result:
        assert transfer.undo(destination, row["session_id"], row["content_sha256"])["undone"]
    with sqlite3.connect(destination / "checkpoints" / "checkpoints.db") as db:
        assert not db.execute("SELECT 1 FROM hermes_import_parts").fetchone()
    assert hashlib.sha256((source / "state.db").read_bytes()).hexdigest() == original


def test_pre_split_receipts_can_be_reviewed_without_upgrading_destination(tmp_path):
    from scripts import hermes_transfer as transfer

    source, destination = fixture(tmp_path)
    with sqlite3.connect(source / "state.db") as db:
        db.execute("UPDATE sessions SET title=NULL WHERE id='chat_one'")
    token = review(source, destination)["review_sha256"]
    receipt, = transfer.apply(source, destination, ["chat_one"], token)["sessions"]
    path = destination / "checkpoints" / "checkpoints.db"
    with sqlite3.connect(path) as db:
        db.execute("DROP TRIGGER forget_hermes_import_part")
        db.execute("DROP TABLE hermes_import_parts")
    db.close()
    before = path.read_bytes()
    assert review(source, destination)["sessions"][1]["conflict"] == "already_imported"
    assert transfer.receipts(destination)["sessions"][0]["session_id"] == receipt["session_id"]
    assert path.read_bytes() == before
