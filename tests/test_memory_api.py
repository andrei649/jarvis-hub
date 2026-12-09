"""HTTP integration tests for memory endpoints.

Covers:
  GET  /memory              — session history read
  POST /memory/clear        — session clear with confirm guard
  GET  /api/memory/search   — hybrid recall (graceful no-orch path)
  POST /api/memory/remember — store a fact (validation + success)
"""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import agents.web as web
from tests.h441_native_fixture import bind_native

_NO_ORCH_CLIENT = TestClient(web.app)  # no lifespan → orch stays None


def _mock_orch(monkeypatch) -> MagicMock:
    m = MagicMock()
    m.session_id = "sess-test-001"
    m.memory.get_history = AsyncMock(return_value=[
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi there"},
    ])
    m.memory.clear = AsyncMock(return_value=None)
    m.memory.new_session = AsyncMock(return_value="sess-test-002")
    m.memory.vector_review_destination.return_value = (
        "vector-revision", {"store": "temporary memory (cleared when the hub stops)", "embedding": "hash"})
    m.memory.remembered_matches = AsyncMock(return_value=True)
    bind_native(m, monkeypatch, session_ids=(m.session_id,))
    return m


# ---------------------------------------------------------------------------
# GET /memory
# ---------------------------------------------------------------------------

def test_memory_no_orch_returns_503():
    resp = _NO_ORCH_CLIENT.get("/memory")
    assert resp.status_code == 503


def test_memory_returns_session_and_turns(monkeypatch):
    monkeypatch.setattr(web, "orch", _mock_orch(monkeypatch))
    client = TestClient(web.app)
    resp = client.get("/memory")
    assert resp.status_code == 200
    data = resp.json()
    assert "session" in data
    assert "turns" in data
    assert isinstance(data["turns"], list)


def test_memory_returns_correct_session_id(monkeypatch):
    monkeypatch.setattr(web, "orch", _mock_orch(monkeypatch))
    client = TestClient(web.app)
    data = client.get("/memory").json()
    assert data["session"] == "sess-test-001"


@pytest.mark.parametrize("switch_at", ["guard", "history"])
def test_memory_never_returns_history_across_a_session_switch(monkeypatch, switch_at):
    orch = _mock_orch(monkeypatch)
    monkeypatch.setattr(web, "orch", orch)
    original = orch.session_id

    async def guard(checkpoints, sid, request):
        assert sid == original
        if switch_at == "guard":
            orch.session_id = "another"

    async def history(sid, **kwargs):
        assert sid == original
        orch.session_id = "another"
        return [{"role": "user", "content": "private turn"}]

    monkeypatch.setattr("agents.core.foreign_history.http_owner_guard", guard)
    orch.memory.get_history.side_effect = history
    response = TestClient(web.app).get("/memory")
    assert response.status_code == 409
    assert response.json() == {"error": "session_changed"}
    if switch_at == "guard":
        orch.memory.get_history.assert_not_awaited()


def test_memory_turns_have_role_content(monkeypatch):
    monkeypatch.setattr(web, "orch", _mock_orch(monkeypatch))
    client = TestClient(web.app)
    turns = client.get("/memory").json()["turns"]
    assert len(turns) == 2
    for turn in turns:
        assert "role" in turn and "content" in turn


# ---------------------------------------------------------------------------
# POST /memory/clear
# ---------------------------------------------------------------------------

def test_memory_clear_no_orch_returns_503():
    resp = _NO_ORCH_CLIENT.post("/memory/clear")
    assert resp.status_code == 503


@pytest.mark.parametrize("sid", [None, ""])
def test_memory_clear_without_a_session_never_clears_all(monkeypatch, sid):
    orch = _mock_orch(monkeypatch)
    orch.session_id = sid
    monkeypatch.setattr(web, "orch", orch)
    response = TestClient(web.app).post("/memory/clear", headers={"X-Confirm": "true"})
    assert response.status_code == 409
    orch.memory.clear.assert_not_awaited()
    orch.memory.new_session.assert_not_awaited()


@pytest.mark.parametrize("switch_at", ["guard", "clear", "create"])
def test_memory_clear_stays_with_the_authorized_session(monkeypatch, switch_at):
    orch = _mock_orch(monkeypatch)
    monkeypatch.setattr(web, "orch", orch)
    original = orch.session_id
    forgotten = []
    monkeypatch.setattr("agents.core.session_archive.forget_skill_loads", forgotten.append)

    async def guard(checkpoints, sid, request):
        assert sid == original
        if switch_at == "guard":
            orch.session_id = "another"

    async def clear(session_id):
        assert session_id == original
        if switch_at == "clear":
            orch.session_id = "another"

    async def create(*, still_selected):
        orch.session_id = "another"
        return "fresh" if still_selected() else None

    monkeypatch.setattr("agents.core.foreign_history.http_owner_guard", guard)
    orch.memory.clear.side_effect = clear
    orch.memory.new_session.side_effect = create
    response = TestClient(web.app).post("/memory/clear", headers={"X-Confirm": "true"})
    assert orch.session_id == "another"
    if switch_at == "guard":
        assert response.status_code == 409
        orch.memory.clear.assert_not_awaited()
        assert not forgotten
    else:
        assert response.status_code == 200
        assert response.json() == {"ok": True, "new_session": None, "selection_changed": True}
        assert forgotten == [original]
        orch.memory.clear.assert_awaited_once_with(session_id=original)
    if switch_at != "create":
        orch.memory.new_session.assert_not_awaited()


def test_clear_waiting_behind_resume_keeps_both_selections(monkeypatch):
    import asyncio

    from agents.core.memory.conversation import ConversationMemory
    from agents.core.memory.manager import MemoryManager

    orch = _mock_orch(monkeypatch)
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr("agents.core.session_archive.forget_skill_loads", lambda sid: None)
    memory = orch.memory = MemoryManager.__new__(MemoryManager)
    memory._lock = asyncio.Lock()
    memory.conversation = ConversationMemory(persist=False)
    clear = memory.clear
    resumed = []

    async def resume():
        async with memory._lock:
            await memory.conversation.new_session("chosen")
            orch.session_id = "chosen"

    async def clear_then_queue_resume(session_id):
        await clear(session_id)
        async with memory._lock:
            resumed.append(asyncio.create_task(resume()))
            await asyncio.sleep(0)  # Queue the selection before the route requests a fresh session.

    memory.clear = clear_then_queue_resume
    response = TestClient(web.app).post("/memory/clear", headers={"X-Confirm": "true"})
    assert response.status_code == 200 and response.json()["selection_changed"]
    assert resumed[0].done() and resumed[0].exception() is None
    assert orch.session_id == memory.conversation.current_session_id == "chosen"
    assert set(memory.conversation.sessions) == {"chosen"}


def test_memory_clear_requires_confirm_header_in_prod_mode(monkeypatch):
    monkeypatch.setattr(web, "orch", _mock_orch(monkeypatch))
    monkeypatch.setattr(web, "DEV_MODE", False)
    client = TestClient(web.app)
    resp = client.post("/memory/clear")
    assert resp.status_code == 400
    assert "confirmation" in resp.json()["error"].lower() or "confirm" in resp.json()["error"].lower()


def test_memory_clear_succeeds_with_confirm_header(monkeypatch):
    monkeypatch.setattr(web, "orch", _mock_orch(monkeypatch))
    monkeypatch.setattr(web, "DEV_MODE", False)
    client = TestClient(web.app)
    resp = client.post("/memory/clear", headers={"X-Confirm": "true"})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_memory_clear_new_session_id_returned(monkeypatch):
    monkeypatch.setattr(web, "orch", _mock_orch(monkeypatch))
    monkeypatch.setattr(web, "DEV_MODE", False)
    client = TestClient(web.app)
    data = client.post("/memory/clear", headers={"X-Confirm": "true"}).json()
    assert data["new_session"] == "sess-test-002"


def test_memory_clear_succeeds_in_dev_mode(monkeypatch):
    monkeypatch.setattr(web, "orch", _mock_orch(monkeypatch))
    monkeypatch.setattr(web, "DEV_MODE", True)
    client = TestClient(web.app)
    resp = client.post("/memory/clear")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


# ---------------------------------------------------------------------------
# GET /api/memory/search
# ---------------------------------------------------------------------------

def test_memory_search_no_orch_returns_graceful_empty():
    resp = _NO_ORCH_CLIENT.get("/api/memory/search", params={"q": "test"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["results"] == []
    assert data["total"] == 0


def test_memory_search_returns_structure_with_mock(monkeypatch):
    hit = MagicMock()
    hit.id = "vec-001"
    hit.score = 0.95
    hit.sources = ["turn:3"]
    hit.payload = {"text": "jarvis can do calendar"}

    mock = _mock_orch(monkeypatch)
    mock.memory.embed = AsyncMock(return_value=[0.1, 0.2])
    mock.memory.hybrid_search = AsyncMock(return_value=[hit])
    monkeypatch.setattr(web, "orch", mock)

    client = TestClient(web.app)
    resp = client.get("/api/memory/search", params={"q": "calendar", "top_k": "5"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["results"][0]["id"] == "vec-001"
    assert data["results"][0]["score"] == 0.95


def test_memory_search_empty_query_returns_structure(monkeypatch):
    mock = _mock_orch(monkeypatch)
    mock.memory.hybrid_search = AsyncMock(return_value=[])
    monkeypatch.setattr(web, "orch", mock)
    client = TestClient(web.app)
    data = client.get("/api/memory/search").json()
    assert "results" in data and "query" in data and "total" in data


def test_memory_search_top_k_clamped_to_50(monkeypatch):
    mock = _mock_orch(monkeypatch)
    mock.memory.embed = AsyncMock(return_value=None)
    mock.memory.hybrid_search = AsyncMock(return_value=[])
    monkeypatch.setattr(web, "orch", mock)
    client = TestClient(web.app)
    client.get("/api/memory/search", params={"q": "x", "top_k": "999"})
    _, kwargs = mock.memory.hybrid_search.call_args
    assert kwargs.get("top_k", 50) <= 50


# ---------------------------------------------------------------------------
# POST /api/memory/remember
# ---------------------------------------------------------------------------

def test_memory_status_reports_vector_destination_even_without_curated_memory(monkeypatch):
    mock = _mock_orch(monkeypatch)
    mock.cognition = None
    monkeypatch.setattr(web, "orch", mock)
    data = TestClient(web.app).get("/api/memory").json()
    assert data["available"] is False
    assert data["vector_destination"] == {
        "store": "temporary memory (cleared when the hub stops)",
        "embedding": "hash", "revision": "vector-revision"}


def test_memory_status_reports_unavailable_vector_destination(monkeypatch):
    mock = _mock_orch(monkeypatch)
    mock.cognition = None
    mock.memory.vector_review_destination.side_effect = RuntimeError("private endpoint")
    monkeypatch.setattr(web, "orch", mock)
    assert TestClient(web.app).get("/api/memory").json()["vector_destination"] is None

def test_memory_remember_no_orch_returns_503():
    resp = _NO_ORCH_CLIENT.post("/api/memory/remember", json={"text": "hello"})
    assert resp.status_code == 503


def test_memory_remember_empty_text_returns_400(monkeypatch):
    monkeypatch.setattr(web, "orch", _mock_orch(monkeypatch))
    client = TestClient(web.app)
    resp = client.post("/api/memory/remember", json={"text": ""})
    assert resp.status_code == 400
    assert "text" in resp.json()["error"].lower()


def test_memory_remember_missing_text_returns_400(monkeypatch):
    monkeypatch.setattr(web, "orch", _mock_orch(monkeypatch))
    client = TestClient(web.app)
    resp = client.post("/api/memory/remember", json={})
    assert resp.status_code == 400


def test_memory_remember_stores_and_returns_ok(monkeypatch):
    mock = _mock_orch(monkeypatch)
    mock.memory.remember = AsyncMock(return_value="mem-uuid-42")
    monkeypatch.setattr(web, "orch", mock)
    client = TestClient(web.app)
    resp = client.post("/api/memory/remember", json={"text": "I prefer dark mode"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["id"] == "mem-uuid-42"
    assert data["verified"] is True
    assert data["store"] == "temporary memory (cleared when the hub stops)"
    assert data["embedding"] == "hash"
    mock.memory.remembered_matches.assert_awaited_once_with("mem-uuid-42", "I prefer dark mode", {})


def test_memory_remember_rejects_stale_destination_before_write(monkeypatch):
    mock = _mock_orch(monkeypatch)
    mock.memory.remember = AsyncMock(return_value="mem-should-not-exist")
    monkeypatch.setattr(web, "orch", mock)
    response = TestClient(web.app).post("/api/memory/remember", json={
        "text": "synthetic", "destination_revision": "old-revision"})
    assert response.status_code == 409
    assert response.json()["error"] == "memory destination changed"
    mock.memory.remember.assert_not_awaited()


def test_memory_remember_unverified_readback_retains_id(monkeypatch):
    mock = _mock_orch(monkeypatch)
    mock.memory.remember = AsyncMock(return_value="mem-uncertain")
    mock.memory.remembered_matches.return_value = False
    monkeypatch.setattr(web, "orch", mock)
    response = TestClient(web.app).post("/api/memory/remember", json={
        "text": "synthetic", "destination_revision": "vector-revision"})
    assert response.status_code == 200
    assert response.json() == {"ok": False, "id": "mem-uncertain", "verified": False,
                               "store": "temporary memory (cleared when the hub stops)", "embedding": "hash"}


def test_memory_remember_readback_error_is_uncertain(monkeypatch):
    mock = _mock_orch(monkeypatch)
    mock.memory.remember = AsyncMock(return_value="mem-uncertain")
    mock.memory.remembered_matches.side_effect = RuntimeError("private endpoint")
    monkeypatch.setattr(web, "orch", mock)
    response = TestClient(web.app).post("/api/memory/remember", json={"text": "synthetic"})
    assert response.status_code == 200
    assert response.json()["id"] == "mem-uncertain"
    assert response.json()["verified"] is False
    assert "private endpoint" not in response.text


def test_memory_remember_write_error_is_uncertain_without_leaking_detail(monkeypatch):
    mock = _mock_orch(monkeypatch)
    mock.memory.remember = AsyncMock(side_effect=RuntimeError("private endpoint"))
    monkeypatch.setattr(web, "orch", mock)
    response = TestClient(web.app).post("/api/memory/remember", json={"text": "synthetic"})
    assert response.status_code == 503
    assert response.json()["ok"] is False and response.json()["verified"] is False
    assert response.json()["id"] is None
    assert "private endpoint" not in response.text
    assert "uncertain" in response.json()["error"]


def test_memory_remember_destination_unavailable_does_not_write(monkeypatch):
    mock = _mock_orch(monkeypatch)
    mock.memory.remember = AsyncMock(return_value="mem-should-not-exist")
    mock.memory.vector_review_destination.side_effect = RuntimeError("private endpoint")
    monkeypatch.setattr(web, "orch", mock)
    response = TestClient(web.app).post("/api/memory/remember", json={"text": "synthetic"})
    assert response.status_code == 503
    mock.memory.remember.assert_not_awaited()
    assert "private endpoint" not in response.text


def test_memory_remember_rejects_metadata_text_override_without_approval(monkeypatch):
    mock = _mock_orch(monkeypatch)
    mock.memory.remember = AsyncMock(return_value="mem-should-not-exist")
    monkeypatch.setattr(web, "orch", mock)
    response = TestClient(web.app).post("/api/memory/remember", json={
        "text": "synthetic", "metadata": {"text": "other"}})
    assert response.status_code == 400
    mock.memory.remember.assert_not_awaited()


def test_memory_remember_real_in_memory_manager_verifies_record(monkeypatch):
    from agents.core.memory.manager import MemoryManager

    mock = _mock_orch(monkeypatch)
    manager = MemoryManager(graph_backend="memory", vector_backend="memory")
    manager._embedder = SimpleNamespace(backend="hash", model="fixture")
    manager.embed = AsyncMock(return_value=[1.0] * manager.vectors.dimension)
    mock.memory = manager
    monkeypatch.setattr(web, "orch", mock)
    response = TestClient(web.app).post("/api/memory/remember", json={
        "text": "synthetic fact", "metadata": {"source": "synthetic"}})
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True and data["verified"] is True and data["id"]
    assert data["store"] == "temporary memory (cleared when the hub stops)"
    assert data["embedding"] == "hash"
    assert manager.vectors.get(data["id"]).metadata["text"] == "synthetic fact"


def test_memory_remember_detects_store_that_silently_drops_write(monkeypatch):
    from agents.core.memory.manager import MemoryManager

    mock = _mock_orch(monkeypatch)
    manager = MemoryManager(graph_backend="memory", vector_backend="memory")
    manager._embedder = SimpleNamespace(backend="hash", model="fixture")
    manager.embed = AsyncMock(return_value=[1.0] * manager.vectors.dimension)
    manager.vectors.add = MagicMock(return_value=None)
    mock.memory = manager
    monkeypatch.setattr(web, "orch", mock)
    response = TestClient(web.app).post("/api/memory/remember", json={"text": "synthetic fact"})
    assert response.status_code == 200
    data = response.json()
    assert data["id"] and data["ok"] is False and data["verified"] is False
    assert manager.vectors.get(data["id"]) is None


def test_memory_remember_passes_metadata(monkeypatch):
    mock = _mock_orch(monkeypatch)
    mock.memory.remember = AsyncMock(return_value="mem-uuid-99")
    monkeypatch.setattr(web, "orch", mock)
    client = TestClient(web.app)
    client.post("/api/memory/remember", json={"text": "fact", "metadata": {"source": "user"}})
    _, kwargs = mock.memory.remember.call_args
    assert kwargs.get("metadata") == {"source": "user"}
