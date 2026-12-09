"""Owner model paging through real retained imports, with a fresh authority check per call."""

from contextlib import contextmanager
from unittest.mock import Mock
from uuid import uuid4

import pytest

from agents.core.agent_runtime import AgentToolRuntime
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import Principal
from agents.core.llm.base import OllamaBackend
from agents.core.llm.physical_local import physical_local_scope
from agents.core.memory import conversation, persistence, second_brain, turn_tools
from agents.core.memory.manager import MemoryManager
from agents.core.memory.session_search import register_session_search
from agents.core.orchestrator import Orchestrator, bind_turn_principal, reset_turn_principal
from agents.core.session_import import import_turns
from agents.core.tool_rpc import ToolRPCServer


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    cp = CheckpointManager(str(tmp_path / "cp.db"))
    cp.initialize()
    orch = Orchestrator.__new__(Orchestrator)
    orch.checkpoints = cp
    orch.memory = MemoryManager()
    orch.memory.set_checkpoint_manager(cp)
    orch._session_id_default = "current"
    orch._turn_lease_max_wait = .01
    server = ToolRPCServer()
    # Even a permissive ledger cannot override the transcript's foreign provenance.
    register_session_search(server, orch=orch, trust=lambda _: "clean")
    try:
        yield server, cp
    finally:
        cp.close()


def add(cp, label):
    return import_turns(cp, source="hermes", external_id=str(uuid4()), request_id=str(uuid4()),
                        turns=[{"role": role, "content": f"orchard {label} {i}",
                                "timestamp": "2026-01-01T00:00:00Z"}
                               for i, role in enumerate(("user", "assistant", "user"))])["session_id"]


@contextmanager
def speaker(channel="web", admin=True, agent="frigga"):
    backend = object.__new__(OllamaBackend)
    backend.base_url = "http://127.0.0.1:11434"
    principal = bind_turn_principal(Principal(channel=channel, admin=admin))
    bound = second_brain.bind_tool_backend(agent, backend)
    turn_tools.begin()
    try:
        with physical_local_scope():
            yield
    finally:
        turn_tools.end()
        second_brain.reset_tool_backend(bound)
        reset_turn_principal(principal)


async def call(server, **args):
    return await server.handle({"tool": "session_search", "args": {"query": "orchard", **args}})


def test_only_the_known_guard_and_a_real_loopback_backend_qualify():
    from agents.core.security.guardrails import GuardrailsEngine

    native = object.__new__(OllamaBackend)
    native.base_url = "http://127.0.0.1:11434"
    guarded = GuardrailsEngine(native, scanners=[])

    def check(agent, backend, route=""):
        token = second_brain.bind_tool_backend(agent, backend, route)
        try:
            assert not second_brain.history_backend_local()
            with physical_local_scope():
                # Permission to search chats must not enable private vault tools.
                assert not second_brain.tool_backend_local()
                return second_brain.history_backend_local()
        finally:
            second_brain.reset_tool_backend(token)

    assert check("frigga", guarded)
    assert not check("frigga", guarded, "cloud")
    assert not check("jarvis", guarded)
    assert not check("frigga", Mock(_backend=native))
    assert not check("frigga", GuardrailsEngine(None, scanners=[]))
    native.base_url = "https://example.org:443"
    assert not check("frigga", guarded)


def test_oversized_private_page_never_spills_and_retains_taint():
    store = Mock()
    store.spill.return_value = None
    runtime = AgentToolRuntime(ToolRPCServer(), max_result_bytes=256, result_store=store)
    page = {"ok": True, "tool": "session_search",
            "result": {"ok": True, "private": True, "tainted": True, "hits": ["private marker" * 50]}}
    result, text = runtime._prepare_result(page, "session_search")
    store.spill.assert_not_called()
    assert result["result"]["tainted"] is True
    assert "reduce_limit" in text and "private marker" not in text
    assert len(text.encode()) <= 256


@pytest.mark.parametrize("surface", ["operator", "inbound"])
def test_guest_profile_withholds_even_explicitly_named_history(surface):
    from agents.core.tool_profiles import ToolPosture, resolve_tools

    offered, withheld = resolve_tools(
        [{"name": "session_search", "gated": False}], posture=ToolPosture(surface, "guest"),
        settings=lambda key, default: ["session_search"] if key == "llm.guest_tools" else default,
    )
    assert not offered and withheld == ["session_search"]


@pytest.mark.asyncio
async def test_owner_pages_unopened_import_with_filters_and_private_taint(library, tmp_path):
    server, cp = library
    sid = add(cp, "selected")
    add(cp, "other")
    assert not (tmp_path / f"{sid}.json").exists()
    with speaker():
        first = (await call(server, session_id=sid, role="user", limit=1))["result"]
        assert first["ok"] and first["tainted"] and turn_tools.private()
        assert [hit["snippet"] for hit in first["hits"]] == ["orchard selected 0"]
        cursor = first["next_cursor"]
        second = (await call(server, session_id=sid, role="user", cursor=cursor))["result"]
        assert second["tainted"] and not second.get("next_cursor")
        assert [hit["snippet"] for hit in second["hits"]] == ["orchard selected 2"]
        changed = (await call(server, session_id=sid, role="assistant", cursor=cursor))["result"]
        assert changed["reason"] == "search_changed" and "hits" not in changed


@pytest.mark.asyncio
async def test_cursor_confers_no_authority_and_guest_cannot_use_a_cached_offer(library):
    server, cp = library
    add(cp, "private")
    with speaker():
        assert "session_search" in {t["name"] for t in server.tools()}
        cursor = (await call(server, limit=1))["result"]["next_cursor"]
    for channel in ("web", "telegram"):
        with speaker(channel, admin=False):
            assert "session_search" not in {t["name"] for t in server.tools()}
            for args in ({}, {"cursor": cursor}):
                refused = await call(server, **args)
                assert not refused["ok"] and refused["reason"] == "tool_not_allowed"
    for channel, agent in (("web", "jarvis"), ("telegram", "frigga")):
        with speaker(channel, agent=agent):
            assert not (await call(server))["result"]["hits"]
            refused = (await call(server, cursor=cursor))["result"]
            assert refused["reason"] == "private_history_unavailable" and "hits" not in refused
            assert not turn_tools.private()


@pytest.mark.asyncio
async def test_no_private_context_or_invalid_cursor_never_reads_an_import(library):
    server, cp = library
    add(cp, "private")
    with speaker():
        bad = await call(server, cursor="invalid")
        assert not bad["ok"] and not turn_tools.private()
        turn_tools.end()
        refused = (await call(server))["result"]
        assert refused["reason"] == "private_history_unavailable" and "hits" not in refused
