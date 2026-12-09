"""One owner instruction follows a saved conversation, including across restart."""
import asyncio
from types import SimpleNamespace

import pytest

from agents.core import session_heartbeat as hb
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import Principal
from agents.core.orchestrator import Orchestrator, current_principal
from agents.core.session_continuation import current_instance

SID = "session_recurring"
OWNER = Principal(channel="web", admin=True)


def open_hub(path):
    cp = CheckpointManager(str(path))
    cp.initialize()
    orch = Orchestrator.__new__(Orchestrator)
    orch.checkpoints = cp
    orch.agents = {"jarvis": object(), "frigga": object()}
    orch.heartbeat_scheduler = SimpleNamespace(scheduler=SimpleNamespace(running=True, get_job=lambda key: True))
    orch.memory = SimpleNamespace(_lock=asyncio.Lock(), _ensure_rewind_ready=lambda sid, activate: None,
                                  conversation=SimpleNamespace(persist=True))
    orch.seen = []

    async def turn(text, *, session_id, agent_override, channel):
        from agents.core.llm.physical_local import physical_local_required
        from agents.core.turn_notices import record_saved_reply
        assert physical_local_required() and current_principal().admin
        orch.seen.append((text, session_id, agent_override, channel))
        record_saved_reply(session_id, "Done for today")
        return "Done for today"

    orch.handle_input = turn
    return orch


@pytest.fixture
def hub(tmp_path, monkeypatch):
    orch = open_hub(tmp_path / "chat.db")
    orch.checkpoints.create_session_record(SID)
    monkeypatch.setattr(hb, "now", lambda: 1000.0)
    monkeypatch.setattr(hb, "tick_decision", lambda *a, **k: (True, ""))
    monkeypatch.setattr(hb.estop, "get_state", lambda: None)

    async def ready(orch, sid):
        assert sid == SID

    monkeypatch.setattr(hb, "prepare_session", ready)
    yield orch
    orch.checkpoints.close()


async def decide(orch, action="status", *, revision=None, **fields):
    if action == "start":
        fields = {"prompt": "Continue our notes", "agent": "frigga", "interval_seconds": 60, "limit": 2, **fields}
    result = await hb.control(orch, SID, OWNER, expected_session_instance=current_instance(orch.checkpoints, SID),
                              action=action, revision=revision, **fields)
    return result["heartbeat"]


@pytest.mark.asyncio
async def test_restart_coalesces_missed_slots_and_preserves_controls(hub, tmp_path, monkeypatch):
    first = await decide(hub, "start")
    assert first["next_at"] == 1060 and first["runs"] == 0
    await hb.scan(hub)
    assert not hub.seen
    reopened = open_hub(tmp_path / "chat.db")
    try:
        monkeypatch.setattr(hb, "now", lambda: 1400.0)
        await hb.scan(reopened)
        await hb.scan(reopened)
        assert reopened.seen == [("Continue our notes", SID, "frigga", "web")]
        live = await decide(reopened)
        assert live["runs"] == 1 and live["next_at"] == 1460
        with pytest.raises(hb.HeartbeatRefused):
            await decide(hub, "clear", revision=first["revision"])
        paused = await decide(hub, "pause", revision=live["revision"])
        monkeypatch.setattr(hb, "now", lambda: 2000.0)
        await hb.scan(reopened)
        resumed = await decide(reopened, "resume", revision=paused["revision"])
        assert resumed["next_at"] == 2060 and resumed["runs"] == 1
        monkeypatch.setattr(hb, "now", lambda: 2060.0)
        reopened._turn_finished_at.clear()
        await hb.scan(reopened)
        done = await decide(hub)
        assert done["status"] == "done" and done["next_at"] is None and len(reopened.seen) == 2
        assert await decide(hub, "clear", revision=done["revision"]) is None
        assert await decide(reopened) is None
    finally:
        reopened.checkpoints.close()


@pytest.mark.asyncio
async def test_validation_owner_and_exact_instance(hub):
    for fields in ({"interval_seconds": 59}, {"limit": 0}, {"limit": 101}, {"prompt": " /new"},
                   {"prompt": " "}, {"agent": "missing"}, {"prompt": "x" * 2001}):
        with pytest.raises(hb.HeartbeatRefused):
            await decide(hub, "start", **fields)
    for who in (Principal(channel="web"), Principal(channel="telegram", admin=True, scope="group")):
        with pytest.raises(hb.HeartbeatRefused):
            await hb.control(hub, SID, who, expected_session_instance=None, command=True)
    old = current_instance(hub.checkpoints, SID)
    await decide(hub, "start")
    with pytest.raises(hb.HeartbeatRefused):
        await decide(hub, "start")
    hub.checkpoints.delete_session_rows(SID)
    hub.checkpoints.create_session_record(SID)
    assert await decide(hub) is None
    with pytest.raises(hb.HeartbeatRefused):
        await hb.control(hub, SID, OWNER, expected_session_instance=old)


@pytest.mark.asyncio
async def test_policy_denial_pauses_before_any_turn(hub, monkeypatch):
    await decide(hub, "start")
    monkeypatch.setattr(hb, "now", lambda: 1060.0)
    monkeypatch.setattr(hb, "tick_decision", lambda *a, **k: (False, "plan mode"))
    hub._turn_finished_at.clear()
    await hb.scan(hub)
    state = await decide(hub)
    assert state["status"] == "paused" and state["reason"] == "plan mode"
    assert not hub.seen and state["runs"] == 0


@pytest.mark.asyncio
async def test_busy_chat_and_immediate_followup_have_priority(hub, monkeypatch):
    await decide(hub, "start")
    monkeypatch.setattr(hb, "now", lambda: 1060.0)
    hub._turn_finished_at.clear()
    entered, release = asyncio.Event(), asyncio.Event()

    async def human():
        async with hub.turn_lease(SID) as held:
            assert held
            entered.set()
            await release.wait()

    task = asyncio.create_task(human())
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await asyncio.wait_for(hb.scan(hub), 5)
    finally:
        release.set()
        await task
    await hb.scan(hub)
    assert not hub.seen and (await decide(hub))["runs"] == 0
    hub._turn_finished_at.clear()
    await hb.scan(hub)
    assert len(hub.seen) == 1


@pytest.mark.asyncio
async def test_interrupted_attempt_is_counted_before_work_and_never_replayed(hub, tmp_path, monkeypatch):
    await decide(hub, "start")
    monkeypatch.setattr(hb, "now", lambda: 1060.0)
    hub._turn_finished_at.clear()
    entered = asyncio.Event()

    async def interrupted(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    hub.handle_input = interrupted
    other = open_hub(tmp_path / "chat.db")
    task = asyncio.create_task(hb.scan(hub))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        state = await decide(other)
        assert state["status"] == "running" and state["runs"] == 1
        await hb.scan(other)
        assert not other.seen
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        monkeypatch.setattr(hb, "now", lambda: 3000.0)
        await hb.scan(other)
        assert not other.seen
        paused = await decide(other, "pause", revision=state["revision"])
        resumed = await decide(other, "resume", revision=paused["revision"])
        assert resumed["runs"] == 1 and resumed["next_at"] == 3060.0
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        other.checkpoints.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["[frigga timeout]", "  ", "save"])
async def test_failed_or_unconfirmed_turn_pauses(hub, monkeypatch, failure):
    from agents.core.turn_notices import record_history_save_failure

    async def failed(*args, **kwargs):
        if failure == "save":
            record_history_save_failure(None)
            return "A reply that did not persist"
        return failure

    hub.handle_input = failed
    await decide(hub, "start")
    hub._turn_finished_at.clear()
    monkeypatch.setattr(hb, "now", lambda: 1060.0)
    await hb.scan(hub)
    state = await decide(hub)
    assert state["status"] == "paused" and state["runs"] == 1
    assert state["next_at"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["pause", "clear"])
async def test_owner_can_stop_future_runs_while_a_turn_finishes(hub, monkeypatch, action):
    entered, finish = asyncio.Event(), asyncio.Event()

    async def working(*args, **kwargs):
        entered.set()
        await finish.wait()
        return "Finished the existing turn"

    hub.handle_input = working
    await decide(hub, "start")
    hub._turn_finished_at.clear()
    monkeypatch.setattr(hb, "now", lambda: 1060.0)
    task = asyncio.create_task(hb.scan(hub))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        state = await decide(hub)
        changed = await asyncio.wait_for(decide(hub, action, revision=state["revision"]), 5)
    finally:
        finish.set()
        await task
    assert await decide(hub) == changed
    assert changed is None if action == "clear" else changed["status"] == "paused"


@pytest.mark.asyncio
async def test_archive_pauses_even_if_reopened_before_next_run(hub, monkeypatch):
    await decide(hub, "start")
    assert hub.checkpoints.set_archived(SID, True)
    paused = await decide(hub)
    assert paused["status"] == "paused" and paused["next_at"] is None
    with pytest.raises(hb.HeartbeatRefused, match="archived"):
        await decide(hub, "resume", revision=paused["revision"])
    assert hub.checkpoints.unarchive(SID)
    monkeypatch.setattr(hb, "now", lambda: 1060.0)
    hub._turn_finished_at.clear()
    await hb.scan(hub)
    assert not hub.seen
    resumed = await decide(hub, "resume", revision=paused["revision"])
    assert resumed["next_at"] == 1120


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["emergency", "policy", "storage"])
async def test_live_dispatch_conditions_rechecked_before_counting(hub, monkeypatch, reason):
    from agents.core.session_loops import tick_decision

    await decide(hub, "start")
    hub._turn_finished_at.clear()
    monkeypatch.setattr(hb, "now", lambda: 1060.0)
    monkeypatch.setattr(hb, "tick_decision", tick_decision)
    monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
    if reason == "emergency":
        monkeypatch.setattr(hb.estop, "get_state", lambda: {"reason": "paused"})
    elif reason == "policy":
        hub.autonomy_policy = SimpleNamespace(effective_mode=lambda agent: "off" if agent == "frigga" else "ask")
    else:
        hub.memory.conversation.persist = False
    await hb.scan(hub)
    state = await decide(hub)
    assert state["status"] == "paused" and state["runs"] == 0
    assert {"emergency": "Emergency", "policy": "approval mode", "storage": "saving"}[reason] in state["reason"]
    assert not hub.seen


@pytest.mark.asyncio
async def test_safe_mode_leaves_work_dormant_and_allows_clear(hub, monkeypatch):
    started = await decide(hub, "start")
    hub._turn_finished_at.clear()
    monkeypatch.setattr(hb, "now", lambda: 1060.0)
    monkeypatch.setenv("JARVIS_SAFE_MODE", "1")
    await hb.scan(hub)
    assert not hub.seen and await decide(hub) == started
    assert not hb.scheduler_running(hub)
    await decide(hub, "clear", revision=started["revision"])
    with pytest.raises(hb.HeartbeatRefused, match="safe mode"):
        await decide(hub, "start")
