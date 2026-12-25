"""Offline vector selection and the human memory status from a running hub."""

import io

import pytest

from agents.cli.nerva import EXIT_FAILED, EXIT_OK, Context, main
from agents.core import settings_db


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))


def run(argv, hub=None):
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={}, out=out, err=err, inp=io.StringIO(),
                  client_factory=lambda _env: hub)
    return main(argv, context=ctx), out.getvalue(), err.getvalue()


@pytest.mark.parametrize("choice", ["memory", "sqlite", "qdrant", "off", "environment"])
def test_offline_vector_backend_config_selection(isolated_settings, choice):
    row = next(row for row in settings_db.get_category("memory") if row["key"] == "vector_backend")
    assert row["value"] == "environment"
    assert row["kind"] == "select"
    assert row["opts"] == ["environment", "memory", "sqlite", "qdrant", "off"]
    assert "restart" in row["label"].lower()
    assert "indexed text" in row["label"].lower()
    assert "migration" in row["label"].lower()

    code, out, err = run(["config", "set", "memory.vector_backend", choice])
    assert code == EXIT_OK, err
    assert f'memory.vector_backend = "{choice}"' in out
    assert "restart the hub" in out
    code, out, err = run(["config", "get", "memory.vector_backend"])
    assert code == EXIT_OK and out.strip() == f'"{choice}"', err


def test_invalid_backend_is_not_stored(isolated_settings):
    code, _, err = run(["config", "set", "memory.vector_backend", "redis"])
    assert code == EXIT_FAILED and "rejected" in err
    assert settings_db.get_value("memory", "vector_backend") == "environment"


@pytest.mark.parametrize("backend,destination,expected", [
    ("sqlite", {"store": "local SQLite", "embedding": "hash", "revision": "secret-revision"},
     "vector recall: sqlite · local SQLite · embedding: hash"),
    ("off", None, "vector recall: off"),
    ("sqlite", None, "vector recall: sqlite · configured store/embedding unavailable"),
    (None, None, "vector recall: unavailable"),
])
def test_memory_status_reports_vector_separately_from_curated_memory(backend, destination, expected):
    class Hub:
        def get(self, path):
            assert path == "/api/memory"
            return {"available": False, "stores": {}, "vector_backend": backend,
                    "vector_destination": destination}

    code, out, err = run(["memory", "status"], Hub())
    assert code == EXIT_OK, err
    assert "memory: not available" in out
    assert expected in out
    assert "secret-revision" not in out


def test_memory_status_old_hub_reply_still_works():
    class Hub:
        def get(self, _path):
            return {"available": True, "enabled": False, "switch": False, "stores": {}}

    code, out, err = run(["memory", "status"], Hub())
    assert code == EXIT_OK, err
    assert "memory: off" in out


def test_curated_switch_does_not_hide_running_vector_store():
    class Hub:
        def get(self, _path):
            return {"available": True, "enabled": False, "switch": False, "stores": {},
                    "vector_backend": "qdrant",
                    "vector_destination": {"store": "Qdrant at localhost:6333", "embedding": "ollama",
                                           "revision": "private-revision", "path": "private/path"}}

    code, out, err = run(["memory", "status"], Hub())
    assert code == EXIT_OK, err
    assert "memory: off (switched off by the owner" in out
    assert "vector recall: qdrant · Qdrant at localhost:6333 · embedding: ollama" in out
    assert "private-revision" not in out and "private/path" not in out
