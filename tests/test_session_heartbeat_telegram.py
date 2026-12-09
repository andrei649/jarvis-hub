"""Synthetic Telegram route checks for recurring conversation turns."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from agents.core import session_heartbeat as hb
from agents.core.channels.session import SessionSource
from agents.core.channels.session_lifecycle import lifecycle
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import Principal, build_default_registry
from agents.core.orchestrator import Orchestrator
from agents.core.session_continuation import current_instance
from agents.core.session_loops import _route_base

ROUTE = {"channel": "telegram", "chat": "42", "sender": "42", "scope": "dm"}
OWNER = Principal(channel="telegram", chat="42", sender="42", scope="dm", admin=True)


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    clock = {"now": 1000.0}
    settings = {}
    delivered = []
    cp = CheckpointManager(str(tmp_path / "chat.db"))
    cp.initialize()
    orch = Orchestrator.__new__(Orchestrator)
    orch.checkpoints = cp
    orch.agents = {"frigga": object(), "jarvis": object()}
    orch.memory = SimpleNamespace(_lock=asyncio.Lock(), _ensure_rewind_ready=lambda sid, activate: None,
                                  conversation=SimpleNamespace(persist=True))
    orch._session_clock = lambda: clock["now"]
    orch._session_lifecycle_path = tmp_path / "routes.db"
    orch._channel_sessions = {}
    orch._session_id_default = "shared_session"
    orch.get_setting = lambda key, default=None: settings.get(key, default)
    orch._telegram_owner_settings = lambda: {"autonomy.owner_chat_id": "42", "autonomy.owner_user_ids": [42]}

    async def send(channel, text, **kwargs):
        delivered.append((channel, text, kwargs))
        return True

    orch.channel_manager = SimpleNamespace(channels={"telegram": SimpleNamespace(_running=True,
                                                                                    allowed_users=[42])}, send=send)
    orch.heartbeat_scheduler = SimpleNamespace(scheduler=SimpleNamespace(running=True, get_job=lambda key: True))
    turns = []

    async def turn(text, *, session_id, agent_override, channel):
        from agents.core.turn_notices import record_saved_reply

        turns.append((text, session_id, agent_override, channel))
        record_saved_reply(session_id, "Finished locally")
        return "Finished locally"

    orch.handle_input = turn
    base = _route_base(ROUTE)
    orch._channel_sessions[base] = base
    lifecycle(orch).store.touch(base, datetime.fromtimestamp(clock["now"], UTC), "telegram", "dm")
    cp.create_session_record(base)
    monkeypatch.setattr(hb, "now", lambda: clock["now"])
    monkeypatch.setattr(hb, "tick_decision", lambda *a, **k: (True, ""))
    monkeypatch.setattr(hb.estop, "get_state", lambda: None)

    async def prepare(_orch, sid):
        assert sid == base

    monkeypatch.setattr(hb, "prepare_session", prepare)
    yield SimpleNamespace(orch=orch, base=base, clock=clock, settings=settings,
                          turns=turns, delivered=delivered)
    cp.close()


async def start(hub):
    return await hb.control(hub.orch, hub.base, OWNER,
                            expected_session_instance=current_instance(hub.orch.checkpoints, hub.base),
                            action="start", prompt="Continue this chat", agent="frigga",
                            interval_seconds=60, limit=2)


@pytest.mark.asyncio
async def test_existing_telegram_chat_can_start_via_command_under_ingress_lease(hub):
    registry = build_default_registry()
    hub.clock["now"] = 1_800_000_000
    lifecycle(hub.orch).store.touch(hub.base, datetime.fromtimestamp(hub.clock["now"], UTC),
                                    "telegram", "dm")

    async def command(text, channel, *, observe_only, draft):
        outcome = await registry.dispatch(text, orch=hub.orch, principal=OWNER)
        return outcome.reply

    hub.orch._channel_turn = command
    reply = await lifecycle(hub.orch).run(SessionSource(channel="telegram", sender="42", thread_id="42"),
                                              "/hb every 1m Continue this chat --times 2")
    assert "Heartbeat active" in reply
    assert (await hb.control(hub.orch, hub.base, OWNER,
                             expected_session_instance=current_instance(hub.orch.checkpoints, hub.base)))[
                                 "heartbeat"]["status"] == "active"


@pytest.mark.asyncio
async def test_default_generation_obeys_route_lease_and_delivers(hub):
    await start(hub)
    # A fresh process has the persisted generation but no in-memory route cache.
    hub.orch._channel_sessions.clear()
    hub.clock["now"] = 1060
    hub.orch._turn_finished_at.clear()
    async with hub.orch.turn_lease(hub.base) as held:
        assert held
        await hb.scan(hub.orch)
        assert not hub.turns and not hub.delivered
    hub.orch._turn_finished_at.clear()
    await hb.scan(hub.orch)
    assert hub.turns == [("Continue this chat", hub.base, "frigga", "telegram")]
    assert hub.delivered == [("telegram", "Finished locally", {"chat_id": "42", "voice": False, "plain": True})]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["shared", "missing_adapter", "expired"])
async def test_start_rejects_non_live_telegram_chat(hub, change):
    if change == "shared":
        hub.settings["memory.cross_channel_sessions"] = True
    elif change == "missing_adapter":
        hub.orch.channels.clear()
    else:
        hub.clock["now"] = 1060
        hub.settings.update({"sessions.reset_mode": "idle", "sessions.idle_minutes": 1})
    with pytest.raises(hb.HeartbeatRefused):
        await start(hub)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["revoked", "expired", "retired", "missing_adapter", "changed_route", "shared"])
async def test_live_route_refused_before_turn(hub, change):
    await start(hub)
    hub.clock["now"] = 1060
    hub.orch._turn_finished_at.clear()
    if change == "revoked":
        hub.orch._telegram_owner_settings = lambda: {"autonomy.owner_chat_id": "42",
                                                      "autonomy.owner_user_ids": [99]}
    elif change == "expired":
        hub.settings.update({"sessions.reset_mode": "idle", "sessions.idle_minutes": 1})
    elif change == "retired":
        lifecycle(hub.orch).store.retire(hub.base)
    elif change == "missing_adapter":
        hub.orch.channels.clear()
    elif change == "changed_route":
        hub.orch._channel_sessions[hub.base] = "new_session"
    else:
        hub.settings["memory.cross_channel_sessions"] = True
    await hb.scan(hub.orch)
    state = await hb.control(hub.orch, hub.base, OWNER,
                             expected_session_instance=current_instance(hub.orch.checkpoints, hub.base))
    assert state["heartbeat"]["status"] == "paused"
    assert not hub.turns and not hub.delivered


@pytest.mark.asyncio
async def test_route_change_during_turn_blocks_delivery(hub):
    await start(hub)
    hub.clock["now"] = 1060
    hub.orch._turn_finished_at.clear()

    async def changed(*args, **kwargs):
        from agents.core.turn_notices import record_saved_reply

        hub.orch._channel_sessions[hub.base] = "new_session"
        record_saved_reply(hub.base, "Private response")
        return "Private response"

    hub.orch.handle_input = changed
    await hb.scan(hub.orch)
    state = await hb.control(hub.orch, hub.base, OWNER,
                             expected_session_instance=current_instance(hub.orch.checkpoints, hub.base))
    assert state["heartbeat"]["status"] == "paused"
    assert not hub.delivered
