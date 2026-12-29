"""Tests for real-embeddings recall wiring.

Covers:
  * Embedder LM Studio backend (OpenAI-compatible /v1/embeddings) with an
    injected client — no network.
  * Embedder degrading to the deterministic hash embedding when the backend
    raises (reliability guarantee).
  * MemoryManager.remember + recall round trip and embed() guards.
  * MemoryManager.add_turn auto-embedding when MEMORY_EMBED_TURNS is on.

All offline (hash backend / injected client, InMemoryVectorStore + InMemoryGraph).
"""
import json
import sys

import httpx
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.ingestion.embedder import Embedder, EMBEDDING_DIM
from agents.core.memory.manager import MemoryManager


# ── Injected LM Studio client doubles ─────────────────────────────────────────

class FakeLMStudioClient(httpx.Client):
    """Real sync request hooks and transport; synthetic OpenAI embedding response."""
    def __init__(self, vector):
        self.calls = []
        def handler(request):
            self.calls.append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={"data": [{"embedding": list(vector)}]})
        super().__init__(base_url="http://localhost:1234", transport=httpx.MockTransport(handler))


class BoomClient(httpx.Client):
    def __init__(self):
        def handler(request):
            raise RuntimeError("connection refused")
        super().__init__(base_url="http://localhost:1234", transport=httpx.MockTransport(handler))


# ── Embedder: LM Studio backend ───────────────────────────────────────────────

def test_lmstudio_backend_uses_injected_client():
    vec = [0.1] * EMBEDDING_DIM
    client = FakeLMStudioClient(vec)
    emb = Embedder(backend="lmstudio", model="m", http_client=client)
    out = emb.embed("hello world")
    assert out == vec
    assert client.calls[0][0] == "/v1/embeddings"
    assert client.calls[0][1]["input"] == "hello world"
    assert client.calls[0][1]["model"] == "m"


def test_lmstudio_backend_degrades_to_hash_on_failure():
    emb = Embedder(backend="lmstudio", model="m", http_client=BoomClient(),
                   max_retries=0)
    out = emb.embed("resilient please")
    # Falls back to the deterministic hash embedding rather than raising.
    assert len(out) == EMBEDDING_DIM
    assert out == emb._embed_hash("resilient please")


def test_lmstudio_empty_embedding_falls_back():
    class EmptyClient(httpx.Client):
        def __init__(self):
            super().__init__(base_url="http://localhost:1234", transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"data": [{"embedding": []}]})))

    emb = Embedder(backend="lmstudio", model="m", http_client=EmptyClient(),
                   max_retries=0)
    out = emb.embed("text")
    assert len(out) == EMBEDDING_DIM  # hash fallback


def test_from_env_defaults_to_lmstudio(monkeypatch):
    monkeypatch.delenv("EMBED_BACKEND", raising=False)
    monkeypatch.delenv("EMBED_MODEL", raising=False)
    emb = Embedder.from_env()
    assert emb.backend == "lmstudio"
    assert emb.base_url == "http://localhost:1234"
    assert emb.max_retries == 1  # short retries on the interactive path


def test_qdrant_vector_dimension_uses_shared_env_int(monkeypatch):
    """Malformed VECTOR_DIMENSION falls back instead of crashing MemoryManager."""
    for module in ("memory/manager.py", "ingestion/embedder.py"):
        src = (repo_root / "agents/core" / module).read_text(encoding="utf-8")
        assert 'int(os.getenv("VECTOR_DIMENSION"' not in src
    monkeypatch.delenv("EMBED_MODEL", raising=False)
    monkeypatch.setenv("VECTOR_DIMENSION", "bad")
    bad = MemoryManager(graph_backend="memory", vector_backend="qdrant")
    assert bad.vectors.dimension == 768

    monkeypatch.setenv("VECTOR_DIMENSION", "1536")
    custom = MemoryManager(graph_backend="memory", vector_backend="qdrant")
    assert custom.vectors.dimension == 1536


def _model(monkeypatch, name, size=None):
    monkeypatch.delenv("VECTOR_DIMENSION", raising=False)
    monkeypatch.setenv("EMBED_MODEL", name)
    if size:
        monkeypatch.setenv("VECTOR_DIMENSION", size)


@pytest.mark.parametrize("model, set_to, size", [
    ("mxbai-embed-large", None, 1024),                                   # the one .env.example recommends
    ("text-embedding-mxbai-embed-large-v1", None, 1024),                 # as LM Studio lists it
    ("text-embedding-nomic-embed-text-v1.5", None, 768), ("a-model-nobody-listed", None, 768),
    ("mxbai-embed-large", "512", 512)])                                  # the owner's own word wins
@pytest.mark.parametrize("backend", ["memory", "sqlite", "qdrant"])
def test_a_store_takes_the_size_the_embedding_model_gives(tmp_path, monkeypatch, model, set_to, size, backend):
    from agents.core import paths

    monkeypatch.setattr(paths, "data_path", lambda *parts: tmp_path.joinpath(*parts))
    _model(monkeypatch, model, set_to)
    manager = MemoryManager(graph_backend="memory", vector_backend=backend)
    assert manager.vector_backend == backend and manager.vectors.dimension == size
    assert len(Embedder.from_env()._embed_hash("without a model the text still fits the store")) == size


@pytest.mark.asyncio
async def test_a_model_of_another_size_is_said_once_with_what_to_set(monkeypatch, caplog):
    from types import SimpleNamespace

    from agents.core.routers.memory_kg import _memory_status_body

    _model(monkeypatch, "a-model-nobody-listed")
    manager = MemoryManager(graph_backend="memory", vector_backend="memory")
    manager._embedder = SimpleNamespace(embed=lambda text: [0.1] * 1024)
    assert await manager.remember("the car is in row 7") is None and await manager.remember("and the bike") is None
    assert await manager.recall("where is the car") == []                 # no error, only nothing found
    said = [r.getMessage() for r in caplog.records if "VECTOR_DIMENSION=1024" in r.getMessage()]
    assert len(said) == 1 and "1024 numbers" in said[0] and "set to 768" in said[0]
    assert (await _memory_status_body(SimpleNamespace(memory=manager)))["vector_problem"] == said[0]
    manager._embedder = SimpleNamespace(embed=lambda text: [0.1] * 768)
    assert await manager.remember("the car is in row 7") and manager.vector_problem() is None


# ── MemoryManager: remember / recall round trip ───────────────────────────────

def _hash_manager() -> MemoryManager:
    mm = MemoryManager()
    mm._embedder = Embedder(backend="hash")  # deterministic, offline
    return mm


@pytest.mark.asyncio
async def test_remember_then_recall_round_trip():
    mm = _hash_manager()
    rid = await mm.remember("deadline for project X is June 15",
                            metadata={"kind": "fact"})
    assert rid is not None
    assert len(mm.vectors) == 1

    # Recall the same text → the stored vector should come back top-ranked.
    hits = await mm.recall("deadline for project X is June 15", top_k=5)
    assert hits, "expected at least one fused hit"
    assert hits[0].id == rid
    assert "vector" in hits[0].sources


@pytest.mark.asyncio
async def test_embed_returns_none_for_empty():
    mm = _hash_manager()
    assert await mm.embed("") is None
    assert await mm.embed("   ") is None


@pytest.mark.asyncio
async def test_remember_skips_on_dim_mismatch():
    mm = _hash_manager()

    class WrongDimEmbedder:
        def embed(self, text):
            return [0.0] * 16  # != store dimension (768)

    mm._embedder = WrongDimEmbedder()
    rid = await mm.remember("oops")
    assert rid is None
    assert len(mm.vectors) == 0


@pytest.mark.asyncio
async def test_add_turn_embeds_when_enabled():
    mm = _hash_manager()
    mm.embed_turns = True
    sid = await mm.new_session()
    await mm.add_turn(sid, "user", "remember that I like espresso")
    await mm.flush_embeddings()  # H428: turn embeddings are written in the background
    assert len(mm.vectors) == 1


@pytest.mark.asyncio
async def test_add_turn_no_embed_by_default():
    mm = _hash_manager()
    assert mm.embed_turns is False
    sid = await mm.new_session()
    await mm.add_turn(sid, "user", "this should not be embedded")
    assert len(mm.vectors) == 0


# ── Orchestrator recall injection (RAG block) ─────────────────────────────────

def _orch_with(settings: dict, memory) -> "object":
    from agents.core.orchestrator import Orchestrator
    o = Orchestrator.__new__(Orchestrator)  # bypass heavy __init__
    o._runtime_settings = settings
    o.memory = memory
    return o


@pytest.mark.asyncio
async def test_recall_block_disabled_by_default():
    mm = _hash_manager()
    await mm.remember("the vault code is 1234")
    o = _orch_with({}, mm)  # memory.recall_enabled defaults to False
    assert await o._recall_block("what is the vault code?") == ""


@pytest.mark.asyncio
async def test_recall_block_injects_when_enabled():
    mm = _hash_manager()
    await mm.remember("deadline for project X is June 15")
    o = _orch_with({"memory.recall_enabled": True, "memory.recall_top_k": 5}, mm)
    block = await o._recall_block("deadline for project X is June 15")
    assert "long-term memory" in block.lower()
    assert "DATA, NOT INSTRUCTIONS" in block                       # CDX-7: fenced as untrusted data
    assert "project X is June 15" in block.replace("▁", " ")  # content present (datamarked)


@pytest.mark.asyncio
async def test_recall_block_degrades_on_failure():
    class BoomMemory:
        async def recall(self, *a, **k):
            raise RuntimeError("backend down")

    o = _orch_with({"memory.recall_enabled": True}, BoomMemory())
    assert await o._recall_block("anything") == ""
