"""Addressed chat display without switching the shared session."""

import asyncio
import json
from contextvars import Context
from types import SimpleNamespace

import pytest

from tests.test_session_transcript import client, host, household, seed  # noqa: F401

OWNER = {"X-Admin-Token": "owner-secret"}
GUEST = {"X-User-Token": "guest-secret"}


@pytest.mark.asyncio
async def test_view_two_sessions_cold_and_archived_without_selection(host, monkeypatch):
    from agents.core.memory.manager import MemoryManager

    orch, root = host
    await seed(orch, "first", "first only")
    await seed(orch, "second", "second only")
    orch.checkpoints.set_archived("first", True)
    orch.memory = MemoryManager()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    active = orch.memory.conversation.current_session_id
    http = client(monkeypatch, orch)
    first = http.get("/sessions/first/view", headers=OWNER)
    second = http.get("/sessions/second/view", headers=OWNER)
    assert first.status_code == second.status_code == 200
    assert [turn["content"] for turn in first.json()["turns"]] == ["first only", "answer"]
    assert [turn["content"] for turn in second.json()["turns"]] == ["second only", "answer"]
    assert first.json()["session"] == "first"
    assert first.json()["session_instance"] != second.json()["session_instance"]
    assert first.headers["cache-control"] == "no-store"
    assert orch.session_id == "existing-default"
    assert orch.memory.conversation.current_session_id == active
    metadata = orch.checkpoints._conn.execute(
        "SELECT metadata FROM sessions WHERE id='first'").fetchone()[0]
    assert json.loads(metadata)["archived_at"] is not None
    assert (root / "first.json").exists()


@pytest.mark.asyncio
async def test_unavailable_store_never_means_the_window_lost_its_chat(host, monkeypatch):
    orch, _ = host
    http = client(monkeypatch, orch)
    for store in (None, SimpleNamespace(_conn=None)):
        monkeypatch.setattr(orch, "checkpoints", store)
        response = http.get("/sessions/chosen/view", headers=OWNER)
        assert response.status_code == 503
        assert response.json() == {"error": "continuation_unavailable"}
        assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_view_absent_stale_and_busy(host, monkeypatch):
    from agents.core.session_continuation import current_instance

    orch, _ = host
    await seed(orch)
    http = client(monkeypatch, orch)
    instance = current_instance(orch.checkpoints, "chosen")
    assert http.get("/sessions/missing/view", headers=OWNER).json() == {"error": "session_not_found"}
    stale = http.get("/sessions/chosen/view", params={"expected_session_instance": "old"}, headers=OWNER)
    assert stale.status_code == 409 and stale.json() == {"error": "session_replaced"}
    assert http.get("/sessions/chosen/view", params={"expected_session_instance": instance}, headers=OWNER).status_code == 200
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold():
        async with orch.turn_lease("chosen") as acquired:
            assert acquired
            entered.set()
            await release.wait()

    task = asyncio.create_task(hold(), context=Context())
    await entered.wait()
    try:
        busy = http.get("/sessions/chosen/view", headers=OWNER)
        assert busy.status_code == 409 and busy.json() == {"error": "source_busy"}
    finally:
        release.set()
        await task


@pytest.mark.asyncio
async def test_view_user_access_and_owner_only_board_sources(host, monkeypatch):
    from agents.core import context_refs
    from agents.core.session_import import import_turns

    orch, _ = host
    household(monkeypatch, orch)
    orch.checkpoints.create_session_record("native")
    await orch.memory.new_session("native")
    expansion = context_refs.attach_editor_content(None, "Question", [{"name": "Board", "text": "reviewed"}])
    expansion.history_destination = "native"
    board_sources = [{"board": "default", "task_id": "t_1", "source": "result", "sha256": "a" * 64}]
    expansion.board_sources = board_sources
    token = context_refs.bind_attached(expansion)
    try:
        await orch.memory.add_turn("native", "user", "Question", channel="web")
    finally:
        context_refs.reset_attached(token)
    imported = import_turns(orch.checkpoints, source="codex", external_id="foreign",
        turns=[{"role": "user", "content": "foreign text", "timestamp": "2026-11-13T10:00:00+00:00"}],
        request_id="00000000-0000-4000-8000-000000000075")
    http = client(monkeypatch, orch)
    guest = http.get("/sessions/native/view", headers=GUEST)
    owner = http.get("/sessions/native/view", headers=OWNER)
    assert guest.status_code == owner.status_code == 200
    assert "board_sources" not in guest.text
    assert owner.json()["turns"][0]["board_sources"] == board_sources
    assert http.get(f"/sessions/{imported['session_id']}/view", headers=GUEST).status_code == 403
    foreign = http.get(f"/sessions/{imported['session_id']}/view", headers=OWNER)
    assert foreign.status_code == 200
    assert foreign.json()["turns"][0]["content"] == "foreign text"


@pytest.mark.asyncio
async def test_view_rewind_reads_current_head_and_limits_display(host, monkeypatch):
    from agents.core.memory.manager import MemoryManager

    orch, root = host
    await seed(orch)
    for index in range(25):
        await orch.memory.add_turn("chosen", "user", f"extra {index}")
    http = client(monkeypatch, orch)
    recent = http.get("/sessions/chosen/view", headers=OWNER)
    assert recent.status_code == 200
    assert len(recent.json()["turns"]) == 20
    assert recent.json()["turns"][-1]["content"] == "extra 24"
    await orch.memory.add_turn("chosen", "user", "removed request")
    await orch.memory.add_turn("chosen", "assistant", "removed answer")
    clock = orch.checkpoints.clock_snapshot("chosen")
    ticket = await orch.memory.prepare_rollback_rewind("chosen", clock.instance_id, clock)
    await orch.memory.commit_rollback_rewind(ticket)
    orch.memory = MemoryManager()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    before = (root / "chosen.json").read_bytes()
    rewound = http.get("/sessions/chosen/view", headers=OWNER)
    assert rewound.status_code == 200
    assert len(rewound.json()["turns"]) == 20
    assert rewound.json()["turns"][-1]["content"] == "extra 24"
    assert "removed request" not in rewound.text and "removed answer" not in rewound.text
    assert (root / "chosen.json").read_bytes() == before


@pytest.mark.asyncio
async def test_view_rechecks_durable_identity_after_display(host, monkeypatch):
    from agents.core.memory import interrupted

    orch, _ = host
    await seed(orch)
    original = interrupted.for_display

    async def replaced(*args, **kwargs):
        rows = await original(*args, **kwargs)
        orch.checkpoints._conn.execute(
            "UPDATE sessions SET instance_id='replacement' WHERE id='chosen'")
        return rows

    monkeypatch.setattr(interrupted, "for_display", replaced)
    response = client(monkeypatch, orch).get("/sessions/chosen/view", headers=OWNER)
    assert response.status_code == 409
    assert response.json() == {"error": "session_replaced"}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_view_owner_only_interrupted_reply_and_tool_outcome(host, monkeypatch):
    from agents.core.memory import interrupted
    from agents.core.session_continuation import current_instance
    from agents.core.tool_rpc import ToolRPCServer

    orch, _ = host
    household(monkeypatch, orch)
    await seed(orch)
    instance = current_instance(orch.checkpoints, "chosen")
    server = ToolRPCServer()
    server.register_tool("sample", lambda _: {"ok": True})
    with interrupted.Capture(orch.checkpoints, "chosen", instance, tools=True) as draft:
        await orch.memory.add_turn("chosen", "user", "incomplete", channel="web")
        await draft.push("partial answer")
        await server.handle({"tool": "sample"})
    http = client(monkeypatch, orch)
    guest = http.get("/sessions/chosen/view", headers=GUEST)
    owner = http.get("/sessions/chosen/view", headers=OWNER)
    assert guest.status_code == owner.status_code == 200
    assert "interrupted_reply" not in guest.text and "tool_outcomes" not in guest.text
    row = owner.json()["turns"][-1]
    assert row["interrupted_reply"]["text"] == "partial answer"
    assert row["tool_outcomes"] == [{"tool": "tool", "outcome": "unknown"}]


@pytest.mark.asyncio
async def test_resolve_view_by_title_preserves_default_and_refuses_replacement(host, monkeypatch):
    from agents.core import session_selectors

    orch, _ = host
    await seed(orch, "first", "first only")
    orch.checkpoints.rename_session("first", "Trip notes")
    http = client(monkeypatch, orch)
    body = {"selector": "Trip notes", "view": True}
    assert http.post("/sessions/resolve", headers=GUEST, json=body).status_code in {401, 403}
    result = http.post("/sessions/resolve", headers=OWNER, json=body)
    assert result.status_code == 200
    assert result.json() == http.get("/sessions/first/view", headers=OWNER).json()
    assert result.headers["cache-control"] == "no-store"
    assert orch.session_id == "existing-default"
    original = session_selectors.resolve_with_instance

    # The name lookup saw an older instance. Keep the replacement's store internally consistent.
    def stale_lookup(*args, **kwargs):
        sid, instance = original(*args, **kwargs)
        return sid, instance + "-old"

    monkeypatch.setattr(session_selectors, "resolve_with_instance", stale_lookup)
    refused = http.post("/sessions/resolve", headers=OWNER, json=body)
    assert refused.status_code == 409
    assert refused.json() == {"error": "session_replaced"}
    assert orch.session_id == "existing-default"
