"""Tests for H7.5 — Input validation on key endpoints."""
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))


@pytest.fixture(scope="module")
def client():
    from agents import web
    from agents.core.routers import voice

    def forbid_startup(_app):
        raise AssertionError("input validation tests must not start the hub")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(web.app.router, "lifespan_context", forbid_startup)
        patch.setattr(web, "orch", None)
        patch.setattr(voice, "_voice_engines", AsyncMock(return_value={}))
        patch.setattr("core.voice.tts.tts_available", lambda: False)
        # Entering TestClient itself would start the hub and its real providers.
        with closing(TestClient(web.app)) as client:
            yield client


@pytest.fixture
def chat_orch(monkeypatch):
    from agents import web
    from tests.test_chat_http import _mock_orch

    orch = _mock_orch()
    orch.notes = None
    orch.handle_input = AsyncMock(return_value="accepted")
    monkeypatch.setattr(web, "orch", orch)
    with closing(orch.checkpoints):
        yield orch


# ── Chat message validation ───────────────────────────────────────

def test_chat_message_too_long_returns_422(client, chat_orch):
    """A chat message exceeding 4096 chars must be rejected with 422."""
    resp = client.post("/chat", json={"message": "x" * 4097, "agent": "jarvis"})
    assert resp.status_code == 422
    chat_orch.handle_input.assert_not_awaited()


def test_chat_message_at_limit_returns_ok(client, chat_orch):
    """A chat message of exactly 4096 chars reaches the handler unchanged."""
    message = "x" * 4096
    resp = client.post("/chat", json={"message": message, "agent": "jarvis"})
    assert resp.status_code == 200
    assert resp.json()["reply"] == "accepted"
    chat_orch.handle_input.assert_awaited_once_with(message, channel="web", agent_override=None)


def test_chat_message_valid_returns_non_422(client, chat_orch):
    """A short valid message must not trigger input validation error."""
    resp = client.post("/chat", json={"message": "Hello", "agent": "jarvis"})
    assert resp.status_code == 200
    assert resp.json()["reply"] == "accepted"
    chat_orch.handle_input.assert_awaited_once_with("Hello", channel="web", agent_override=None)


# ── Sandbox code-size validation ──────────────────────────────────

def test_sandbox_code_too_large_returns_422(client):
    """Sandbox code exceeding 32 KB must be rejected with 422."""
    resp = client.post(
        "/sandbox/execute",
        json={"code": "x" * 32769, "language": "python"},
    )
    assert resp.status_code == 422


def test_sandbox_code_at_limit_accepted(client):
    """Sandbox code of exactly 32768 bytes must not be rejected by input validation."""
    resp = client.post(
        "/sandbox/execute",
        json={"code": "x" * 32768, "language": "python"},
    )
    assert resp.status_code == 503


def test_sandbox_empty_code_accepted(client):
    """Empty code must not trigger a validation error."""
    resp = client.post(
        "/sandbox/execute",
        json={"code": "", "language": "python"},
    )
    assert resp.status_code == 503


# ── Limit query param validation ──────────────────────────────────

def test_traces_limit_zero_returns_422(client):
    """limit=0 on /api/traces must return 422."""
    resp = client.get("/api/traces?limit=0")
    assert resp.status_code == 422


def test_traces_limit_too_large_returns_422(client):
    """limit=201 on /api/traces must return 422."""
    resp = client.get("/api/traces?limit=201")
    assert resp.status_code == 422


def test_traces_limit_valid_accepted(client):
    """limit=50 on /api/traces must not return 422."""
    resp = client.get("/api/traces?limit=50")
    assert resp.status_code == 503


# ── TTS text length validation ────────────────────────────────────

def test_tts_text_too_long_returns_422(client):
    """TTS text exceeding 4096 chars must be rejected with 422."""
    resp = client.post("/tts", json={"text": "x" * 4097, "lang": "ro"})
    assert resp.status_code == 422


def test_tts_text_valid_accepted(client):
    """Valid TTS text must not return 422."""
    resp = client.post("/tts", json={"text": "Hello world", "lang": "ro"})
    assert resp.status_code == 503
