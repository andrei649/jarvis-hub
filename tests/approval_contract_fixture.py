"""One hub for the approval tests: the real channel door, both stores and the real worker.

``channel_handler`` -> session lifecycle -> ``handle_input`` -> the command plane is the
shipped chain; the model, Telegram's API and the conversation store are doubles.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx

from agents.core import settings_db
from agents.core.autonomy.action_approvals import ActionApprovalQueue
from agents.core.autonomy.approval_contract import wire_time_limit
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.channels.manager import ChannelManager
from agents.core.channels.telegram import TelegramChannel
from agents.core.commands import build_default_registry
from tests.h058_access_fixture import private_store
from tests.test_session_lifecycle_integration import host

OWNER_ID, OWNER_CHAT = 42, 123


class Audit:
    def __init__(self):
        self.events = []

    def log(self, event):
        self.events.append(event)

    def preview(self, text, cap):
        return text[:cap]


async def _nothing(*args, **kwargs):
    return None


class Hub:
    """A hub over *root*; :meth:`restart` opens the same files in a new one."""

    def __init__(self, root, monkeypatch):
        self.root, self.monkeypatch = root, monkeypatch
        self.effects = []
        self.orch, self.cap, _clock = host(root)
        orch = self.orch
        self.queue = TaskQueue(str(root / "tasks.db")).initialize()
        self.worker = AutonomyWorker(self.queue, executor=self._execute)
        self.cards = ActionApprovalQueue(root / "cards.json")
        orch.autonomy_queue, orch.autonomy, orch.action_approvals = self.queue, self.worker, self.cards
        orch.audit, orch.intent_log = Audit(), None
        orch.commands = build_default_registry()
        orch.llm_router = None
        orch._guard_foreign_turn = orch._guard_media_history = orch._direct_session_command = _nothing
        orch.__dict__.pop("handle_input", None)              # the real one
        orch._resolve_session = lambda session_id: orch.session_id
        orch.load_runtime_settings = self.reload
        self.appended = []

        class Memory:
            conversation = SimpleNamespace(sessions={}, persist=False)

            async def add_turn(_self, *args, **kwargs):
                self.appended.append(args)

            async def new_session(_self, session_id=None):
                return f"mem:{session_id}"

            async def resume_session(_self, session_id):
                return False

            async def get_history(_self, session_id, last_n=None):
                return []

        orch.memory = Memory()
        self.reload()
        # What the orchestrator calls at boot (test_h065_hub_boot.py proves that it does).
        wire_time_limit(orch)

    def reload(self):
        self.orch._runtime_settings = {
            f"{category}.{item['key']}": item["value"]
            for category, items in settings_db.get_all().items() for item in items}

    async def _execute(self, task):
        self.effects.append((task.id, dict(task.payload)))
        return {"status": "done"}

    def ask(self, command="git push origin main", *, kind="toolrpc.terminal_run", tool="terminal_run", **payload):
        """One risky action through the governed intake every kernel tool call takes."""
        args = {"target": "local-host", "command": command}
        return self.worker.govern_enqueue(
            "jarvis", kind, f"Tool '{tool}' via RPC", payload={"tool": tool, "args": args, "target": tool, **payload},
            risk_tier=3, autonomy_level="ask", attention_mode="none")

    async def say(self, text, *, sender=str(OWNER_ID), chat_id=str(OWNER_CHAT), **meta):
        return await self.orch.channel_handler(text, channel="telegram", chat_id=chat_id, sender=sender, **meta)

    def restart(self):
        self.queue.close()
        return Hub(self.root, self.monkeypatch)

    async def telegram(self):
        """The real adapter and coordinator over a fake Bot API."""
        channel = TelegramChannel("synthetic-bot", handler=self.orch.channel_handler,
                                  allowed_user_ids=[OWNER_ID, 7])
        await channel.client.aclose()
        self.sent, self.notices = [], []

        def api(request):
            body = json.loads(request.content)
            if request.url.path.endswith("/answerCallbackQuery"):
                self.notices.append(body["text"])
            elif request.url.path.endswith("/sendMessage"):
                self.sent.append(body)
            return httpx.Response(200, json={"ok": True, "result": {"message_id": len(self.sent) + 10}})

        channel.client = httpx.AsyncClient(transport=httpx.MockTransport(api))
        channel._running = True
        self.orch.channels = {"telegram": channel}
        self.orch.channel_manager = ChannelManager()         # the real way out, too
        self.orch.channel_manager.register(channel)
        self.orch.owner_presence = None
        self.coordinator = AutonomyCoordinator(self.orch)
        self.coordinator.wire()
        return channel

    def close(self):
        self.queue.close()


def make_hub(tmp_path, monkeypatch) -> Hub:
    private_store(monkeypatch, tmp_path)
    settings_db.init_db(force=True)
    return Hub(tmp_path, monkeypatch)


async def until(predicate, timeout=3.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "condition never became true"
        await asyncio.sleep(0.01)


def message(text, *, user=OWNER_ID, chat=OWNER_CHAT, message_id=81, **extra):
    """One text message as Telegram's getUpdates hands it over."""
    return {"update_id": message_id, "message": {"message_id": message_id, "from": {"id": user}, "text": text,
                                                 "chat": {"id": chat, "type": "private"}, **extra}}


async def tapped(hub, channel, data, *, user=OWNER_ID, chat=OWNER_CHAT):
    """Tap a button through the real adapter; the notice the tap got."""
    before = len(hub.notices)
    await channel._handle_update({"callback_query": {
        "id": "tap", "from": {"id": user}, "data": data, "message": {"chat": {"id": chat, "type": "private"}}}})
    await until(lambda: len(hub.notices) > before)
    return hub.notices[-1]


def buttons(body):
    """``{label: callback_data}`` of the message *body* Telegram was sent."""
    return {button["text"]: button["callback_data"]
            for button in body.get("reply_markup", {}).get("inline_keyboard", [[]])[0]}
