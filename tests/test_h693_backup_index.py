"""H693: the session search index is disposable backup state."""

import io
import json
import os
import sqlite3
import tarfile
from pathlib import Path

import pytest

from agents.core import backup
from agents.core.memory import session_index


def _db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE durable (value TEXT)")
        conn.execute("INSERT INTO durable VALUES ('saved')")
        conn.commit()
    finally:
        conn.close()


def _snapshot(root: Path, text: str) -> None:
    (root / "session_a.json").write_text(json.dumps({
        "session_id": "session_a", "turns": [{"role": "user", "content": text}],
    }), encoding="utf-8")


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "data"
    _db(root / "settings.db")
    _snapshot(root, "archived conversation")
    return root


def _legacy_archive(archive: str, index: bytes, path: Path,
                    name: str = session_index.INDEX_NAME) -> Path:
    with tarfile.open(archive, "r:gz") as source:
        entries = [(member.name, source.extractfile(member).read()) for member in source
                   if member.isfile() and member.name not in ("backup_manifest.json", name)]
        manifest = json.loads(source.extractfile("backup_manifest.json").read())
    entries.append((name, index))
    manifest["dbs"] = [db for db in manifest["dbs"] if db != name]
    manifest["dbs"].append(name)
    manifest["file_count"] = len(entries)
    entries.append(("backup_manifest.json", json.dumps(manifest).encode("utf-8")))
    with tarfile.open(path, "w:gz") as output:
        for name, data in entries:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            output.addfile(member, io.BytesIO(data))
    return path


@pytest.mark.parametrize("quick", [False, True])
def test_corrupt_derived_index_does_not_block_new_backup(root, quick):
    (root / session_index.INDEX_NAME).write_bytes(b"not a database" * 100)
    (root / session_index.PENDING_NAME).write_text("session_a\n", encoding="ascii")
    (root / "session_index.forget.123.456").write_text("session_a\n", encoding="ascii")
    (root / "session_index.forget.notes").write_text("owner data", encoding="utf-8")
    (root / "nested").mkdir()
    _db(root / "nested" / session_index.INDEX_NAME)
    archive = backup.create_backup(str(root), quick=quick, encrypt=False)
    with tarfile.open(archive["archive"], "r:gz") as tar:
        names = tar.getnames()
    assert session_index.INDEX_NAME not in names
    assert session_index.PENDING_NAME not in names
    assert "session_index.forget.123.456" not in names
    if not quick:
        assert "session_index.forget.notes" in names
    assert "nested/session_index.db" in names
    assert backup.verify_backup(archive["archive"])["ok"] is True


def test_restore_disposes_live_index_and_pending_state(root, tmp_path):
    archive = backup.create_backup(str(root), encrypt=False)
    index = root / session_index.INDEX_NAME
    index.write_bytes(b"not a database" * 100)
    (root / (session_index.INDEX_NAME + "-wal")).write_bytes(b"stale")
    (root / session_index.PENDING_NAME).write_text("session_a\n", encoding="ascii")
    result = backup.restore_backup(archive["archive"], str(root), force=True)
    assert result["ok"] is True
    assert not index.exists()
    assert not (root / (session_index.INDEX_NAME + "-wal")).exists()
    assert not (root / session_index.PENDING_NAME).exists()
    conn = session_index.open_index(root)
    try:
        session_index.sync(conn, root)
        assert conn.execute("SELECT content FROM turns").fetchone()[0] == "archived conversation"
    finally:
        conn.close()


def test_valid_older_archive_discards_its_index_on_fresh_and_in_place_restore(root, tmp_path):
    conn = session_index.open_index(root)
    try:
        session_index.sync(conn, root)
    finally:
        conn.close()
    index = root / session_index.INDEX_NAME
    archive = backup.create_backup(str(root), encrypt=False)
    older = _legacy_archive(archive["archive"], index.read_bytes(), tmp_path / "older.tar.gz")
    assert backup.verify_backup(str(older))["ok"] is True
    fresh = tmp_path / "fresh"
    assert backup.restore_backup(str(older), str(fresh))["ok"] is True
    assert not (fresh / session_index.INDEX_NAME).exists()
    assert backup.restore_backup(str(older), str(root), force=True)["ok"] is True
    assert not index.exists()


@pytest.mark.parametrize("name", [session_index.INDEX_NAME, "SESSION_INDEX.db"])
def test_corrupt_index_in_older_archive_still_fails_verification(root, tmp_path, name):
    archive = backup.create_backup(str(root), encrypt=False)
    older = _legacy_archive(archive["archive"], b"not a database" * 100,
                            tmp_path / "older-corrupt.tar.gz", name)
    report = backup.verify_backup(str(older))
    assert report["ok"] is False and report["dbs"][name] != "ok"
    restored = backup.restore_backup(str(older), str(tmp_path / "fresh"))
    assert restored["ok"] is False
    assert not (tmp_path / "fresh" / session_index.INDEX_NAME).exists()


def test_older_archive_supplied_scratch_database_is_still_checked(root, tmp_path):
    archive = backup.create_backup(str(root), encrypt=False)
    older = _legacy_archive(archive["archive"], b"not a database" * 100,
                            tmp_path / "older-scratch.tar.gz", ".chat-index-old/partial.db")
    assert backup.verify_backup(str(older))["ok"] is False
    restored = backup.restore_backup(str(older), str(tmp_path / "fresh"))
    assert restored["ok"] is False
    assert restored["dbs"][".chat-index-old/partial.db"] != "ok"


def test_authoritative_corrupt_db_still_fails(root):
    (root / "settings.db").write_bytes(b"not a database" * 100)
    with pytest.raises(sqlite3.DatabaseError):
        backup.create_backup(str(root))


def test_root_rebuild_workspace_is_omitted_but_nested_names_are_kept(root):
    workspace = root / ".chat-index-deadbeef"
    workspace.mkdir()
    (workspace / "partial.db").write_bytes(b"not a database" * 100)
    nested = root / "nested" / ".chat-index-keep"
    nested.mkdir(parents=True)
    (nested / "note.txt").write_text("owner data", encoding="utf-8")
    archive = backup.create_backup(str(root), encrypt=False)
    with tarfile.open(archive["archive"], "r:gz") as tar:
        names = tar.getnames()
    assert not any(name.startswith(".chat-index-deadbeef/") for name in names)
    assert "nested/.chat-index-keep/note.txt" in names
    assert backup.verify_backup(archive["archive"])["ok"] is True
    # A prior interrupted rebuild may remain at the target after an in-place restore.
    assert backup.restore_backup(archive["archive"], str(root), force=True)["ok"] is True
    assert (workspace / "partial.db").exists()


def test_refused_restore_keeps_the_live_index(root, tmp_path):
    index = root / session_index.INDEX_NAME
    index.write_bytes(b"live cache")
    invalid = tmp_path / "invalid.tar.gz"
    invalid.write_bytes(b"not a tar")
    with pytest.raises(ValueError):
        backup.restore_backup(str(invalid), str(root), force=True)
    assert index.read_bytes() == b"live cache"


def test_exact_root_cache_names_only(root, tmp_path):
    if os.name == "nt":
        archive = backup.create_backup(str(root), encrypt=False)
        older = _legacy_archive(archive["archive"], b"not a database" * 100,
                                tmp_path / "uppercase.tar.gz", "SESSION_INDEX.DB")
        assert backup.verify_backup(str(older))["ok"] is False
        assert backup.restore_backup(str(older), str(tmp_path / "upper-copy"))["ok"] is False
    assert backup._is_session_index_cache(root / "SESSION_INDEX.DB", root) is (os.name == "nt")
    assert backup._is_session_index_cache(root / "session_index.forget.123.456", root)
    assert not backup._is_session_index_cache(root / "session_index.forget.notes", root)
    assert not backup._is_session_index_cache(root / "nested" / "session_index.db", root)
