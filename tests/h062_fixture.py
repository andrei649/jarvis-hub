"""H062 — a hub small enough for a test, with the real parts a delivery and a reply share:
the real ``ChannelManager``, channel turn, session lifecycle, conversation memory (saved to
disk), slash command registry and settings store. Only the transport and the model are fake.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from agents.core.channels.base import ChannelAdapter
from agents.core.channels.descriptor import SEND_KINDS, ChannelDescriptor
from agents.core.channels.manager import ChannelManager
from agents.core.commands import build_default_registry
from agents.core.memory import conversation, persistence
from agents.core.memory.manager import MemoryManager
from tests.h058_access_fixture import private_store
from tests.test_channel_handler_session_wiring import _bare_orchestrator

OWNER_CHAT = 123
OWNER_USER = 42


class Telegram(ChannelAdapter):
    """A Telegram transport that records what it was asked to send."""

    descriptor = ChannelDescriptor(max_message_length=4096, send_kinds=SEND_KINDS)
    token = "fixture"
    api_base = "local"

    def __init__(self, *, ok=True):
        super().__init__("telegram")
        self.ok = ok
        self.sent: list[tuple[str, dict]] = []

    async def start(self):
        return None

    async def stop(self):
        return None

    async def send(self, message, **kwargs):
        self.sent.append((str(message), kwargs))
        return self.ok

    async def send_media(self, data, *, mime, filename, **kwargs):
        self.sent.append((data, kwargs))
        return self.ok

    async def send_scheduled_text(self, text, **kwargs):
        return await self.send(text, **kwargs)


class Audit:
    def __init__(self):
        self.events = []

    def log(self, event, fields=None):
        self.events.append((event, fields) if fields is not None else event)
        return {"seq": len(self.events)}


def hub(tmp_path, monkeypatch, settings=None, *, telegram=None):
    """``(orch, telegram, clock)``. Calling it twice on one *tmp_path* is a restart."""
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir(exist_ok=True)
    monkeypatch.setattr(conversation, "MEMORY_DIR", transcripts)
    monkeypatch.setattr(persistence, "MEMORY_DIR", transcripts)
    monkeypatch.delenv("AUTONOMY_OWNER_CHAT_ID", raising=False)
    private_store(monkeypatch, tmp_path)
    from agents.core import settings_db

    values = {"autonomy.owner_chat_id": str(OWNER_CHAT), "autonomy.owner_user_ids": [OWNER_USER],
              "channels.pending_inputs_enabled": False, **(settings or {})}
    for name, value in values.items():
        category, key = name.split(".", 1)
        settings_db.put_category(category, {key: value})

    orch, _captured = _bare_orchestrator()
    orch.channel_manager = ChannelManager()
    adapter = telegram or Telegram()
    orch.channel_manager.register(adapter)
    orch.memory = MemoryManager()
    orch.commands = build_default_registry()
    orch.audit, orch.action_audit = Audit(), Audit()
    orch._session_lifecycle_path = tmp_path / "routes.sqlite"
    clock = {"now": datetime(2026, 10, 5, 7, 0, tzinfo=UTC).timestamp()}
    orch._session_clock = lambda: clock["now"]
    orch.seen = []
    orch.gate = None

    async def handle_input(text, channel="voice", agent_override=None):
        outcome = await orch._dispatch_command(text)
        if outcome is not None:
            return outcome.reply
        session = orch.session_id
        orch.seen.append({"session": session, "text": text,
                          "history": await orch.memory.get_context(session, last_n=20)})
        await orch.memory.add_turn(session, "user", text, channel=channel)
        if orch.gate is not None:
            orch.gate.entered.set()
            await orch.gate.release.wait()
        await orch.memory.add_turn(session, "assistant", "noted", channel=channel)
        return "noted"

    orch.handle_input = handle_input
    orch.load_runtime_settings()
    return orch, adapter, clock


async def say(orch, text, *, chat=OWNER_CHAT, sender=OWNER_USER, topic=None, chat_type="private"):
    extra = {"message_thread_id": topic} if topic is not None else {}
    return await orch.channel_handler(text, channel="telegram", chat_id=chat, sender=sender,
                                      chat_type=chat_type, **extra)


async def settled(orch):
    """Wait until every queued session copy has been stored or given up."""
    from agents.core.channels.session_lifecycle import lifecycle

    await lifecycle(orch).copies.drain()


def web_app(orch, monkeypatch):
    """The real channel routes over *orch*, with the owner check satisfied."""
    import httpx
    from fastapi import FastAPI

    import agents.web as web
    from agents.core.routers import integrations
    from agents.core.routers._deps import admin_guard

    monkeypatch.setattr(web, "orch", orch)
    app = FastAPI()
    app.include_router(integrations.router)
    app.dependency_overrides[admin_guard] = lambda: None
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub")


def gate():
    import asyncio

    return SimpleNamespace(entered=asyncio.Event(), release=asyncio.Event())
