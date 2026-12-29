"""Offline search recovery uses only synthetic profiles."""
import hashlib
import json
import os
import sqlite3
from contextlib import closing

import pytest

from agents.core import backup, install_identity
from agents.core.memory import persistence, session_index, session_search
from scripts import chat_index


@pytest.fixture
def profile(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    monkeypatch.setattr(persistence, "MEMORY_DIR", root)
    persistence.save_memory("orchard", [{"role": "user", "content": "privatepear"}])
    return root


def digest(path):
    return hashlib.sha256(path.read_bytes()).digest()


def run(root, action, capsys, code=0):
    assert chat_index.main([action, str(root)]) == code
    text = capsys.readouterr().out
    assert "privatepear" not in text and "orchard" not in text and str(root) not in text
    return json.loads(text)


def test_lost_search_rows_do_not_block_writes_or_verified_restore(profile, tmp_path, capsys):
    db = session_index.index_path(profile)
    assert run(profile, "check", capsys)["state"] == "current"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("DELETE FROM turn_fts")
        conn.commit()
    persistence.save_memory("later", [{"role": "assistant", "content": "newplum"}])
    found = session_search.search_sessions("privatepear", directory=profile)
    assert len(found["hits"]) == 1 and found["index"] == "damaged", "read from the saved chat, and said"
    before = {p.name: digest(p) for p in profile.glob("*.json")}
    old = digest(db)
    assert run(profile, "check", capsys, 1)["state"] == "stale"
    assert digest(db) == old
    # Include an authoritative database independent of the damaged cache.
    with closing(sqlite3.connect(profile / "notes.db")) as conn:
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO notes VALUES (17)")
        conn.commit()
    archive = backup.create_backup(source_root=str(profile), out_dir=str(tmp_path / "out"),
                                   encrypt=False)["archive"]
    assert backup.verify_backup(archive)["ok"]
    restored = tmp_path / "restored"
    assert backup.restore_backup(archive, str(restored))["ok"]
    assert run(restored, "check", capsys, 1)["state"] == "missing"
    assert run(restored, "rebuild", capsys)["expected_turns"] == 2
    assert run(restored, "check", capsys)["state"] == "current"
    with closing(sqlite3.connect(restored / "notes.db")) as conn:
        assert conn.execute("SELECT id FROM notes").fetchone() == (17,)
    assert digest(db) == old
    assert run(profile, "rebuild", capsys)["state"] == "current"
    for root in (profile, restored):
        assert all(digest(root / name) == value for name, value in before.items())
        for word in ("privatepear", "newplum"):
            assert len(session_search.search_sessions(word, directory=root)["hits"]) == 1


def test_bad_header_and_same_stamp_replacement(profile, capsys):
    db = session_index.index_path(profile)
    db.write_bytes(b"damaged" * 100)
    assert run(profile, "check", capsys, 1)["state"] == "damaged"
    assert run(profile, "rebuild", capsys)["state"] == "current"
    snapshot = profile / "orchard.json"
    stamp = snapshot.stat()
    snapshot.write_bytes(snapshot.read_bytes().replace(b"privatepear", b"privateplum"))
    os.utime(snapshot, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert run(profile, "check", capsys, 1)["state"] == "stale"
    run(profile, "rebuild", capsys)
    assert not session_search.search_sessions("privatepear", directory=profile)["hits"]
    assert session_search.search_sessions("privateplum", directory=profile)["hits"]


def test_incomplete_or_busy_never_replaces_cache(profile, capsys, monkeypatch):
    db = session_index.index_path(profile)
    old = digest(db)
    (profile / "ui_state.json").write_text('{"color":"blue"}', encoding="utf-8")
    (profile / "broken.json").write_text("{", encoding="utf-8")
    assert run(profile, "rebuild", capsys, 1)["state"] == "incomplete"
    (profile / "broken.json").unlink()
    journal = profile / (db.name + "-journal")
    journal.touch()
    assert run(profile, "rebuild", capsys, 1)["state"] == "sidecars"
    assert journal.exists()
    journal.unlink()
    with monkeypatch.context() as m:
        m.setattr(backup, "runtime_running_elsewhere", lambda root: True)
        assert run(profile, "rebuild", capsys, 1)["state"] == "active"
    install_identity.acquire_hub_lock(profile)
    try:
        assert run(profile, "rebuild", capsys, 1)["state"] == "active"
        assert install_identity.holds_hub_lock()
    finally:
        install_identity.release_hub_lock()
    assert digest(db) == old
    run(profile, "rebuild", capsys)
    (profile / "ui_state.json").write_text('{"color":"green"}', encoding="utf-8")
    assert run(profile, "check", capsys)["state"] == "current"


def test_changes_or_publish_failure_preserve_previous_cache(profile, monkeypatch, capsys):
    db = session_index.index_path(profile)
    old = digest(db)
    original = session_index._index_file

    def change(*args):
        outcome = original(*args)
        (profile / "new.json").write_text("{}", encoding="utf-8")
        return outcome

    with monkeypatch.context() as m:
        m.setattr(session_index, "_index_file", change)
        assert run(profile, "rebuild", capsys, 1)["state"] == "changed"
    replace = os.replace

    def fail(source, target):
        if target == db:
            raise OSError("privatepear")
        return replace(source, target)

    monkeypatch.setattr(os, "replace", fail)
    run(profile, "rebuild", capsys, 1)
    assert digest(db) == old
    assert not list(profile.glob(".chat-index-*"))


def test_linked_inputs_are_refused(profile, tmp_path, capsys):
    db = session_index.index_path(profile)
    old = digest(db)
    other = tmp_path / "outside"
    other.write_text("{}", encoding="utf-8")
    os.link(other, profile / "linked.json")
    assert run(profile, "rebuild", capsys, 1)["state"] == "unavailable"
    assert digest(db) == old and other.read_text(encoding="utf-8") == "{}"


@pytest.mark.asyncio
async def test_encrypted_restore_reopens_native_and_unopened_import(tmp_path, monkeypatch, capsys):
    from uuid import uuid4

    from cryptography.fernet import Fernet

    from agents.core.checkpoint import CheckpointManager
    from agents.core.memory import conversation, history_search
    from agents.core.memory.manager import MemoryManager
    from agents.core.orchestrator import Orchestrator
    from agents.core.session_import import import_turns
    from tests.test_session_transcript import seed

    def reopen(root):
        monkeypatch.setattr(persistence, "MEMORY_DIR", root)
        monkeypatch.setattr(conversation, "MEMORY_DIR", root)
        orch = Orchestrator.__new__(Orchestrator)
        orch.checkpoints = CheckpointManager(str(root / "checkpoints.db"))
        orch.checkpoints.initialize()
        orch.memory = MemoryManager()
        orch.memory.set_checkpoint_manager(orch.checkpoints)
        orch._session_id_default = "current"
        orch._turn_lease_max_wait = .01
        return orch

    source = tmp_path / "original"
    source.mkdir()
    monkeypatch.setenv("JARVIS_HOME", str(source))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    key = Fernet.generate_key().decode()
    orch = reopen(source)
    try:
        await seed(orch, text="orchard native")
        imported = import_turns(
            orch.checkpoints, source="hermes", external_id=str(uuid4()), request_id=str(uuid4()),
            turns=[{"role": "user", "content": "orchard import", "timestamp": "2026-01-01T00:00:00Z"}],
        )["session_id"]
    finally:
        orch.checkpoints.close()
    cache = session_index.index_path(source)
    cache.write_bytes(b"broken" * 100)
    old = digest(cache)
    made = backup.create_backup(source_root=str(source), out_dir=str(tmp_path / "out"), encrypt=True, key=key)
    assert made["encrypted"] and backup.verify_backup(made["archive"], key=key)["ok"]
    restored = tmp_path / "copy"
    assert backup.restore_backup(made["archive"], str(restored), key=key)["ok"]
    assert digest(cache) == old
    run(restored, "rebuild", capsys)
    run(restored, "check", capsys)
    orch = reopen(restored)
    try:
        page = await history_search.search_page(orch, "orchard", limit=1)
        assert page["hits"][0]["session_id"] == "chosen"
        second = await history_search.search_page(orch, "orchard", limit=1, cursor=page["next_cursor"])
        assert second["hits"][0]["session_id"] == imported and not second["truncated"]
        assert not (restored / f"{imported}.json").exists()
    finally:
        orch.checkpoints.close()
