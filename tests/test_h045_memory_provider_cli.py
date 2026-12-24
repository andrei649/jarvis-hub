"""H045 — ``nerva memory provider``: which store search memory uses, a checked change of it, and off.

The verb runs as a person types it, on settings and a data folder of its own. Qdrant is a stand-in on
this machine that answers the REST calls Nerva makes."""

import io
import json

import pytest

from agents.cli.client import HubUnavailable
from agents.cli.nerva import EXIT_FAILED, EXIT_OK, Context, main
from agents.core import env_provenance, settings_db
from agents.core.memory import provider_check
from tests.support.fake_qdrant import FakeQdrant


@pytest.fixture(autouse=True)
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(env_provenance, "load_hub_env", lambda: None)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    for name in ("VECTOR_BACKEND", "VECTOR_DIMENSION", "QDRANT_URL", "EMBED_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EMBED_BACKEND", "hash")


@pytest.fixture
def qdrant(monkeypatch):
    with FakeQdrant() as server:
        monkeypatch.setenv("QDRANT_URL", f"http://owner:hunter-2255@127.0.0.1:{server.port}")
        yield server


class Hub:
    """A running hub, or with None one that does not answer."""

    def __init__(self, used):
        self.used = used

    def get(self, path):
        assert path == "/api/memory"
        if self.used is None:
            raise HubUnavailable("http://127.0.0.1:8080", "connection refused")
        return {"available": True, "enabled": True, "stores": {}, "vector_backend": self.used,
                "vector_destination": {"store": "a store", "embedding": "hash"}}


def nerva(*argv, used="memory"):
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={}, out=out, err=err, inp=io.StringIO(), client_factory=lambda _env: Hub(used))
    return main(["memory", "provider", *argv], context=ctx), out.getvalue(), err.getvalue()


def saved():
    return settings_db.get_value("memory", "vector_backend")


def test_choosing_qdrant_asks_it_first_then_saves_and_says_restart(qdrant):
    code, out, err = nerva("qdrant")
    assert code == EXIT_OK, err
    assert saved() == "qdrant" and provider_check.next_start() == ("qdrant", "setting")
    assert "restart the hub to apply it" in out and "is not moved" in out
    assert qdrant.asked == ["GET /collection"] and qdrant.sizes == {}      # one look; nothing was made


def test_a_store_that_would_not_work_is_not_chosen_unless_forced(qdrant):
    from agents.core.memory.qdrant_store import QdrantVectorStore

    QdrantVectorStore(url=qdrant.url, dimension=8).add("old", [1.0] * 8, {"text": "kept"})
    code, out, err = nerva("qdrant")
    assert code == EXIT_FAILED and "holds vectors of 8 numbers" in err and "Nothing was changed" in err
    assert saved() == "environment" and qdrant.records()                    # and what it holds stays
    qdrant.stop()
    code, out, err = nerva("qdrant")
    assert code == EXIT_FAILED and "does not answer" in err and f"127.0.0.1:{qdrant.port}" in err
    assert "hunter-2255" not in out + err and saved() == "environment"
    code, out, err = nerva("qdrant", "--force")
    assert code == EXIT_OK and "Warning: Qdrant at" in out and saved() == "qdrant"


def test_the_local_store_is_refused_while_the_embedding_model_is_not_what_was_configured(monkeypatch):
    monkeypatch.setenv("EMBED_BACKEND", "ollama")
    monkeypatch.setenv("OLLAMA_HOST", "http://[broken")
    code, _out, err = nerva("sqlite")
    assert code == EXIT_FAILED and "EMBED_BACKEND" in err and saved() == "environment"
    monkeypatch.setenv("EMBED_BACKEND", "hash")
    assert nerva("sqlite")[0] == EXIT_OK and saved() == "sqlite"


def test_off_stores_and_finds_nothing_after_the_restart_and_works_while_the_hub_is_down(monkeypatch):
    from agents.core.memory.manager import MemoryManager

    code, out, err = nerva("off", used=None)
    assert code == EXIT_OK, err
    assert "Nothing was erased" in out and saved() == "off"
    memory = MemoryManager(graph_backend="memory")                          # the next start of the hub
    assert memory.vector_backend == "off" and memory.embed_turns is False
    monkeypatch.setattr(memory, "_get_embedder", lambda: pytest.fail("a text was embedded"))

    async def recall():
        return await memory.embed("where is the spare key"), await memory.recall("where is the spare key")

    import asyncio
    embedded, found = asyncio.run(recall())
    assert embedded is None and not found


def test_it_says_what_is_used_now_and_what_the_next_start_uses(monkeypatch):
    assert nerva()[1].splitlines() == ["in use now: memory · a store",
                                       "next start: sqlite (the default). Restart the hub to apply it"]
    monkeypatch.setenv("VECTOR_BACKEND", "sqlite")
    assert nerva()[1].splitlines()[1] == "next start: sqlite (from VECTOR_BACKEND). Restart the hub to apply it"
    assert nerva("off")[0] == EXIT_OK                                       # the setting wins over the variable
    assert nerva()[1].splitlines()[1] == "next start: off (chosen in the settings). Restart the hub to apply it"
    down = nerva(used=None)[1].splitlines()
    assert down[0].startswith("in use now: unknown (no hub at") and down[1] == "next start: off (chosen in the settings)"
    assert json.loads(nerva("--json")[1]) == {"running": "memory", "hub": True, "next_start": "off", "source": "setting",
                                              "restart_needed": True, "problem": None}


def test_a_variable_that_names_no_store_is_said_and_nothing_opens(monkeypatch):
    monkeypatch.setenv("VECTOR_BACKEND", "redis")
    code, out, _err = nerva()
    assert code == EXIT_OK and "next start: off (from VECTOR_BACKEND)" in out
    assert nerva("environment")[0] == EXIT_FAILED


@pytest.mark.asyncio
async def test_the_status_of_a_running_hub_names_the_next_starts_store(monkeypatch):
    from types import SimpleNamespace

    from agents.core.memory.manager import MemoryManager
    from agents.core.routers.memory_kg import _memory_status_body

    orch = SimpleNamespace(memory=MemoryManager(graph_backend="memory", vector_backend="memory"),
                           get_setting=lambda _k, d=None: d)
    settings_db.put_category("memory", {"vector_backend": "sqlite"})
    body = await _memory_status_body(orch)
    assert (body["vector_backend"], body["vector_backend_saved"], body["vector_backend_source"]) == (
        "memory", "sqlite", "setting")
