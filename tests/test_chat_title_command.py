"""The chat title command acts on the conversation selected for this turn."""

from types import SimpleNamespace

import pytest

from agents.core import estop, orchestrator
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import Principal, build_default_registry

OWNER = Principal(channel="web", sender="owner", admin=True)
GUEST = Principal(channel="web", sender="guest")


@pytest.fixture
def chat(tmp_path):
    store = CheckpointManager(str(tmp_path / "checkpoints.db"))
    store.initialize()
    for sid in ("first", "second"):
        store.create_session_record(sid)
    hub = SimpleNamespace(session_id="first", checkpoints=store)
    registry = build_default_registry()
    yield registry, hub, store
    store.close()


@pytest.mark.asyncio
async def test_title_reads_without_mutation_and_renames_selected_chat(chat):
    registry, hub, store = chat
    store.rename_session("first", "Original")
    store.rename_session("second", "Other")
    before = store._conn.total_changes
    read = await registry.dispatch("/title", orch=hub, principal=OWNER)
    assert read.status == "answered" and "Original" in read.reply
    assert store._conn.total_changes == before

    hub.session_id = "second"
    renamed = await registry.dispatch("/title Project Atlas", orch=hub, principal=OWNER)
    assert renamed.status == "answered" and "Project Atlas" in renamed.reply
    assert store.session_title("second") == {"title": "Project Atlas", "source": "human"}
    assert store.session_title("first")["title"] == "Original"
    assert "Project Atlas" in (await registry.dispatch("/title", orch=hub, principal=OWNER)).reply


@pytest.mark.asyncio
async def test_title_uses_the_request_bound_session_not_the_shared_default(chat):
    registry, _hub, store = chat
    hub = orchestrator.Orchestrator.__new__(orchestrator.Orchestrator)
    hub.session_id = "first"
    hub.checkpoints = store
    token = orchestrator._active_session.set("second")
    try:
        answer = await registry.dispatch("/title Selected chat", orch=hub, principal=OWNER)
    finally:
        orchestrator._active_session.reset(token)
    assert answer.status == "answered"
    assert store.session_title("second")["title"] == "Selected chat"
    assert store.session_title("first")["title"] == ""


@pytest.mark.asyncio
async def test_title_refuses_bad_reserved_duplicate_and_missing_renames(chat):
    registry, hub, store = chat
    store.rename_session("second", "Taken")
    for name in ("latest", "@telegram", "session_" + "a" * 32, "Taken", "x" * 101):
        result = await registry.dispatch(f"/title {name}", orch=hub, principal=OWNER)
        assert "nothing changed" in result.reply.lower()
        assert store.session_title("first")["title"] == ""
    hub.session_id = "missing"
    assert "not found" in (await registry.dispatch("/title New name", orch=hub, principal=OWNER)).reply
    assert store.session_row("missing") is None
    hub.session_id = "../second"
    assert "no conversation" in (await registry.dispatch("/title New name", orch=hub, principal=OWNER)).reply


@pytest.mark.asyncio
async def test_title_is_owner_only(chat):
    registry, hub, store = chat
    store.rename_session("first", "Private name")
    for command in ("/title", "/title New name"):
        answer = await registry.dispatch(command, orch=hub, principal=GUEST)
        assert answer.status == "refused" and "Private name" not in answer.reply
    assert store.session_title("first")["title"] == "Private name"


@pytest.mark.asyncio
async def test_resume_with_arguments_cannot_lift_emergency_stop(monkeypatch, chat):
    registry, hub, _store = chat
    calls = []
    monkeypatch.setattr(estop, "disengage", lambda: calls.append("lift") or True)
    for command in ("/resume Project Atlas", "/unpause Project Atlas", "/nerva resume Project Atlas"):
        answer = await registry.dispatch(command, orch=hub, principal=OWNER)
        assert answer.status == "refused" and "/open <title or ID>" in answer.reply
    assert calls == []
    bare = await registry.dispatch("/unpause", orch=hub, principal=OWNER)
    assert bare.status == "answered" and "lifted" in bare.reply
    await registry.dispatch("/resume", orch=hub, principal=OWNER)
    await registry.dispatch("/pause off", orch=hub, principal=OWNER)
    assert calls == ["lift", "lift", "lift"]
