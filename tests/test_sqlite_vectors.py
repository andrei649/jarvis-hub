import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from agents.core.memory.sqlite_vectors import SQLiteVectorStore, _connection, remove_session


def test_namespace_upsert_reopen_and_ranking(tmp_path: Path):
    path = tmp_path / "vectors.db"
    first = SQLiteVectorStore(path, "model-a", dimension=2)
    other = SQLiteVectorStore(path, "model-b", dimension=2)
    first.add("same", [1.0, 0.0], {"sender": "alice", "session": "s1"})
    stamp = first.get("same").timestamp
    other.add("same", [0.0, 1.0], {"sender": "bob", "session": "s2"})
    first.add("near", [0.8, 0.2], {"sender": "alice"})
    first.add("same", [1.0, 0.0], {"sender": "alice", "session": "s1"})
    assert len(first) == 2
    assert len(other) == 1
    reopened = SQLiteVectorStore(path, "model-a", dimension=2)
    assert reopened.path == path and reopened.namespace == "model-a" and reopened.dimension == 2
    assert reopened.get("same").timestamp >= stamp
    assert reopened.get("same").vector == [1.0, 0.0]
    assert [r["id"] for r in reopened.search([1.0, 0.0], 2)] == ["same", "near"]
    assert reopened.search_by_text_subset([1.0, 0.0], "alice", 2)[0]["id"] == "same"
    assert reopened.search_by_sender("alice", 5)[0]["id"] == "same"
    reopened.remove("same")
    assert reopened.get("same") is None and other.get("same") is not None


def test_purges_cover_dormant_namespaces(tmp_path: Path):
    path = tmp_path / "vectors.db"
    a = SQLiteVectorStore(path, "a", dimension=2)
    b = SQLiteVectorStore(path, "b", dimension=2)
    a.add("one", [1.0, 0.0], {"session": "gone"})
    b.add("two", [0.0, 1.0], {"session": "gone"})
    b.add("three", [1.0, 0.0], {"session": "keep"})
    assert a.remove_where("session", "gone") == 2
    assert b.get("two") is None and b.get("three") is not None
    a.clear()
    assert len(a) == len(b) == 0


def test_remove_session_offline_no_creation(tmp_path: Path):
    path = tmp_path / "vectors.db"
    assert remove_session(path, "s") == 0 and not path.exists()
    a = SQLiteVectorStore(path, "a", dimension=2)
    b = SQLiteVectorStore(path, "b", dimension=2)
    a.add("one", [1.0, 0.0], {"session": "s"})
    b.add("two", [0.0, 1.0], {"session": "s"})
    b.add("three", [1.0, 0.0], {"session": "keep"})
    assert remove_session(path, "s") == 2
    assert remove_session(path, "s") == 0 and len(b) == 1


def test_refuses_linked_or_invalid_database_files(tmp_path: Path):
    path = tmp_path / "vectors.db"
    SQLiteVectorStore(path, "a", dimension=2)
    sidecar = Path(str(path) + "-journal")
    sidecar.mkdir()
    with pytest.raises(ValueError):
        remove_session(path, "s")
    sidecar.rmdir()
    linked = tmp_path / "linked.db"
    try:
        linked.symlink_to(path)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises((OSError, ValueError)):
        remove_session(linked, "s")


def test_invalid_inputs_and_secure_delete(tmp_path: Path):
    path = tmp_path / "vectors.db"
    with pytest.raises(ValueError):
        SQLiteVectorStore(path, "", dimension=2)
    with pytest.raises(ValueError):
        SQLiteVectorStore(path, "a", dimension=0)
    store = SQLiteVectorStore(path, "a", dimension=2)
    with pytest.raises(ValueError):
        store.add("bad", [1.0], {})
    with pytest.raises(ValueError):
        store.add("bad", [float("nan"), 1.0], {})
    with pytest.raises(ValueError):
        store.search([1.0])
    assert len(store) == 0
    with pytest.raises(ValueError):
        SQLiteVectorStore(path, "a", dimension=3)
    with _connection(path, create=False) as conn:
        assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1


def test_conditional_edit_delete_and_profile_binding(tmp_path: Path):
    path = tmp_path / "first.db"
    store = SQLiteVectorStore(path, "a", dimension=2)
    original = {"text": "old", "sender": "alice", "session": "s", "taint": ["private"]}
    store.add("r", [1.0, 0.0], original)
    revision = store.search([1.0, 0.0])[0]["vector_revision"]
    second_path = tmp_path / "second.db"
    shutil.copyfile(path, second_path)
    second = SQLiteVectorStore(second_path, "a", dimension=2)
    assert store.is_current("r", revision)
    assert not second.is_current("r", revision)
    assert not second.change_if_current("r", revision, text="changed", vector=[0.0, 1.0])
    assert second.get("r").metadata == original
    assert store.change_if_current("r", revision, text="new", vector=[0.0, 1.0])
    updated = store.get("r")
    assert updated.vector == [0.0, 1.0]
    assert updated.metadata.pop("corrected_at") > 0
    assert updated.metadata == {**original, "text": "new"}
    assert not store.change_if_current("r", revision)
    assert not store.is_current("r", revision)
    current = store.search([0.0, 1.0])[0]["vector_revision"]
    assert current != revision
    assert store.change_if_current("r", current)
    assert store.get("r") is None
    assert not store.change_if_current("r", current)


def test_hardlinked_file_refused(tmp_path: Path):
    path = tmp_path / "vectors.db"
    SQLiteVectorStore(path, "a", dimension=2)
    alias = tmp_path / "alias.db"
    os.link(path, alias)
    with pytest.raises(ValueError, match="hardlinked"):
        remove_session(path, "s")


def test_restored_database_and_concurrent_reads(tmp_path: Path):
    original = tmp_path / "original" / "vectors.db"
    store = SQLiteVectorStore(original, "a", dimension=2)
    store.add("r", [1.0, 0.0], {"text": "restored"})
    restored = tmp_path / "restored" / "vectors.db"
    restored.parent.mkdir()
    shutil.copyfile(original, restored)
    reopened = SQLiteVectorStore(restored, "a", dimension=2)
    barrier = Barrier(2)

    def read():
        barrier.wait()
        return reopened.get("r").metadata, reopened.search([1.0, 0.0])[0]["id"]

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert list(executor.map(lambda _: read(), range(2))) == [
            ({"text": "restored"}, "r"), ({"text": "restored"}, "r")
        ]
