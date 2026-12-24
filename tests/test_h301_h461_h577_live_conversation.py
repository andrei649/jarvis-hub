"""Two promises a person meets in a conversation, on the hub's own orchestrator.

* H461 and H577: the owner types one recurring instruction. After a restart it still shows
  its next run, comes back as a turn of that same conversation with its history, and is
  gone for good once it is cleared.
* H301: the same owner is offered each channel's own tools, toolsets followed through their
  includes, in a whole turn from Telegram and from the desktop.

Only the local model, Telegram's transport and the clock are stand-ins.
"""
from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime
from types import SimpleNamespace

from agents.core import session_heartbeat as hb
from agents.core import settings_db
from agents.core.checkpoint import CheckpointManager
from agents.core.llm.tool_protocol import ToolTurn
from agents.core.memory.persistence import load_memory_snapshot
from tests.golden_harness import make_golden_orchestrator
from tests.test_h072_background_chat import Chat, NoPause, Transport

SID = "session_desktop"


@contextlib.asynccontextmanager
async def _running(tmp_path, monkeypatch, reply="Noted."):
    """The hub from start to stop; a second one over the same folder is a restart."""
    orch, model = await make_golden_orchestrator(monkeypatch, tmp_path, reply=reply)
    orch.checkpoints.close()                    # its default path was bound at import
    orch.checkpoints = CheckpointManager(str(tmp_path / "chats.db"))
    orch.checkpoints.initialize()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    adapter = Transport()
    orch.channels["telegram"] = adapter
    monkeypatch.setattr(orch, "_telegram_owner_settings",
                        lambda: {"autonomy.owner_chat_id": "42", "autonomy.owner_user_ids": [42]})
    orch.heartbeat_scheduler = SimpleNamespace(
        scheduler=SimpleNamespace(running=True, get_job=lambda job: True))
    orch._turn_finished_at = NoPause()
    try:
        yield Chat(orch, model, adapter)
    finally:
        if titles := set(getattr(orch, "_title_tasks", None) or ()):
            await asyncio.wait(titles, timeout=1)
        orch.checkpoints.close()


def _clock(at):
    return datetime.fromtimestamp(at).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


async def test_a_typed_instruction_returns_to_its_conversation_after_a_restart_until_cleared(tmp_path, monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr(hb, "now", lambda: now[0])
    async with _running(tmp_path, monkeypatch) as chat:
        await chat.say_on_the_desktop("Good morning")
        await chat.say_on_the_desktop("A conversation of its own", sid="session_other")
        started = await chat.say_on_the_desktop("/heartbeat every 10m Say what we decided --times 5")
        assert "0/5 runs" in started and _clock(now[0] + 600) in started
        await chat.say_on_the_desktop("Remember the blue notebook")
        await hb.scan(chat.orch)                # not due yet: nothing happens
        other = load_memory_snapshot("session_other")["turns"]

    now[0] += 3 * 600 + 5                       # the hub was off for three intervals
    async with _running(tmp_path, monkeypatch, reply="It stays.") as chat:
        status = await chat.say_on_the_desktop("/hb status")
        assert "Heartbeat active: 0/5 runs" in status and _clock(1_800_000_600) in status
        before = len(await chat.orch.memory.get_history(SID))
        await hb.scan(chat.orch)
        await hb.scan(chat.orch)                # the three missed times are one turn
        history = await chat.orch.memory.get_history(SID)
        assert [(row["role"], row["content"]) for row in history[before:]] == [
            ("user", "Say what we decided"), ("assistant", "It stays.")]
        assert any("blue notebook" in call["prompt"] and "Say what we decided" in call["prompt"]
                   for call in chat.model.calls)
        assert load_memory_snapshot("session_other")["turns"] == other
        status = await chat.say_on_the_desktop("/hb status")
        assert "1/5 runs" in status and _clock(now[0] + 600) in status
        assert "No heartbeat" in await chat.say_on_the_desktop("/hb status", sid="session_other")
        assert "No heartbeat" in await chat.say_on_the_desktop("/hb clear")

    now[0] += 6000
    async with _running(tmp_path, monkeypatch) as chat:
        turns = len(await chat.orch.memory.get_history(SID))
        await hb.scan(chat.orch)
        assert len(await chat.orch.memory.get_history(SID)) == turns
        assert "No heartbeat" in await chat.say_on_the_desktop("/hb status")


async def test_a_whole_turn_is_offered_the_tools_of_its_own_channel(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    async with _running(tmp_path, monkeypatch) as chat:
        offers = []

        async def generate_tool_turn(**kwargs):
            offers.append({spec.name for spec in kwargs["tools"]})
            return ToolTurn(content="Done.", finish_reason="stop")

        chat.model.supports_tools = True
        chat.model.generate_tool_turn = generate_tool_turn

        def save(**values):
            settings_db.put_category("llm", values)
            chat.orch.load_runtime_settings()

        async def offered(say):
            offers.clear()
            assert "Done." in await say("What time is it?")
            return offers[0]

        save(tool_loop_enabled=True, custom_toolsets={
            "phone": {"tools": ["session_search"], "includes": ["lookup"]},
            "lookup": {"tools": ["web_*"], "includes": ["basic"]}}, channel_tools={"telegram": ["@phone"]})
        assert await offered(chat.say) == {"session_search", "web_search", "web_extract", "echo", "time"}
        desktop = await offered(chat.say_on_the_desktop)
        assert {"terminal_run", "propose_job", "time"} <= desktop

        # The owner narrows the channel while the conversation is open.
        save(channel_tools={"telegram": ["time"]})
        assert await offered(chat.say) == {"time"}
        assert await offered(chat.say_on_the_desktop) == desktop

        # The check every write of the setting passes names a cycle in full.
        cycle = {"phone": {"includes": ["lookup"]}, "lookup": {"includes": ["phone"]}}
        assert any("include cycle: phone -> lookup -> phone" in problem
                   for problem in settings_db.validate_category("llm", {"custom_toolsets": cycle}))
