"""BUG-5 — concurrent conversations must not cross-contaminate.

Orchestrator is a process-wide singleton (web.py builds one `orch`). Before the
fix it held a single shared `self.session_id` that `handle_input` /
`handle_input_stream` read across many `await` points, so two concurrent turns
(two browser tabs, or web + telegram) interleaved and a reply landed in the
WRONG conversation.

These tests fire two `handle_input` (and `handle_input_stream`) calls on the
SAME orchestrator instance with DIFFERENT sessions, forcing them to interleave
mid-call via an asyncio.Event, then assert each turn was recorded to its OWN
session's history. They FAIL against the shared-`self.session_id` code (the
second task's session write clobbers the first's, so the first task's assistant
turn lands in the wrong session) and PASS once the session is async-context
local.
"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.agent import Agent
from agents.core.config import JarvisConfig
from agents.core.orchestrator import Orchestrator
from tests.h441_native_fixture import bind_native


class _Intent:
    """Minimal IntentRouter.classify() result the orchestrator expects."""

    def __init__(self):
        self.target_agents = ["jarvis"]
        self.is_general = True
        self.confidence = 1.0
        self.context = {"keywords_found": [], "scores": {}, "source": "keyword_match"}


@pytest.fixture
def orch(monkeypatch):
    instance = Orchestrator(JarvisConfig())
    bind_native(instance, monkeypatch)
    return instance


def _wire_stubs(o, *, both_started: asyncio.Event, started_count: dict):
    """Replace the LLM-touching helpers with offline stubs that yield control
    mid-call so two concurrent handle_input calls provably interleave.

    The stub returns a reply that echoes the session that was active *when it
    started* — but the assertion checks the recorded session, which is what the
    bug corrupts.
    """

    async def _fake_classify(text, agents):
        return _Intent()

    async def _fake_plugin_data(text, intent):
        return {}

    async def _fake_parallel(agent_ids, text, context, plugin_data=None):
        # Mark that this task has reached the mid-call await with its own
        # session pinned, then block until BOTH tasks are here. This guarantees
        # the two turns interleave around the `await` exactly the way two real
        # concurrent requests would.
        started_count["n"] += 1
        if started_count["n"] >= 2:
            both_started.set()
        await both_started.wait()
        # A tiny extra hop so the event loop can ping-pong between the tasks.
        await asyncio.sleep(0)
        return {"jarvis": f"reply for {text}"}

    o.router.classify = _fake_classify
    o._gather_plugin_data = _fake_plugin_data
    o._call_agents_parallel = _fake_parallel
    # Keep the post-turn bookkeeping offline + cheap.
    o.llm_router.select_backend = lambda agent, text: (None, "", "local")
    o._synthesize = _passthrough_synthesize
    o.entities = None
    o.kg_updater = None
    o.run_history = None
    o.tracer = None


async def _passthrough_synthesize(responses, intent):
    return next(iter(responses.values()))


@pytest.mark.asyncio
async def test_two_concurrent_turns_keep_separate_histories(orch):
    o = orch
    # Two distinct in-memory sessions on the SAME orchestrator (explicit ids so
    # the timestamp-based default can't collide within the same second).
    sid_a = await o.memory.new_session("sess_A")
    sid_b = await o.memory.new_session("sess_B")
    assert sid_a != sid_b

    both_started = asyncio.Event()
    started = {"n": 0}
    _wire_stubs(o, both_started=both_started, started_count=started)

    async def turn(session_id, user_text):
        # Each request carries its own session — the realistic per-request entry
        # point (mirrors what /chat threads through). On the old shared-attribute
        # code this raced on `self.session_id`; with the fix the session is
        # async-context local.
        return await o.handle_input(user_text, channel="web", session_id=session_id)

    reply_a, reply_b = await asyncio.gather(
        turn(sid_a, "question A"),
        turn(sid_b, "question B"),
    )

    # Each reply must answer the question it was asked.
    assert reply_a == "reply for question A"
    assert reply_b == "reply for question B"

    hist_a = await o.memory.get_history(sid_a)
    hist_b = await o.memory.get_history(sid_b)

    texts_a = [t["content"] for t in hist_a]
    texts_b = [t["content"] for t in hist_b]

    # Session A holds ONLY A's user turn + A's assistant reply (no B leakage).
    assert "question A" in texts_a
    assert "reply for question A" in texts_a
    assert "question B" not in texts_a
    assert "reply for question B" not in texts_a

    # Session B holds ONLY B's turns.
    assert "question B" in texts_b
    assert "reply for question B" in texts_b
    assert "question A" not in texts_b
    assert "reply for question A" not in texts_b

    # Exactly one user + one assistant turn per session — nothing duplicated or
    # misfiled by the race.
    assert len(hist_a) == 2
    assert len(hist_b) == 2


@pytest.mark.asyncio
async def test_two_concurrent_stream_turns_keep_separate_histories(orch):
    """Same isolation guarantee for the streaming path used by /chat/stream."""
    o = orch
    sid_a = await o.memory.new_session("sess_SA")
    sid_b = await o.memory.new_session("sess_SB")

    both_started = asyncio.Event()
    started = {"n": 0}

    async def _fake_classify(text, agents):
        return _Intent()

    async def _fake_plugin_data(text, intent):
        return {}

    class _FakeBackend:
        from agents.core.llm.providers import get_profile

        profile = get_profile("lm-studio")
        base_url = "http://127.0.0.1:1234/v1"

        async def generate_stream(self, *, model, prompt, system, max_tokens,
                                  temperature, on_token):
            started["n"] += 1
            if started["n"] >= 2:
                both_started.set()
            await both_started.wait()
            await asyncio.sleep(0)
            # The user text is embedded in the prompt; echo a session-stable reply.
            marker = "question A" if "question A" in prompt else "question B"
            return f"stream reply for {marker}"

    class _FakeAgent:
        id = "jarvis"
        name = "Jarvis"
        soul = {"content": ""}
        config = {"model": "stub"}
        tool_runtime = None
        model_system_prompt = Agent.model_system_prompt
        generate_response = Agent.generate_response
        _generate_response = Agent._generate_response
        _checkpoint_manager = None

    o.router.classify = _fake_classify
    o._gather_plugin_data = _fake_plugin_data
    o.agents["jarvis"] = _FakeAgent()
    o.llm_router.select_backend = lambda agent, prompt: (_FakeBackend(), "stub", "local")
    o.llm_router.get_model = lambda agent_id: "stub"
    o.checkpoints.load = lambda agent_id, session_id: None
    o.security = None
    o.tracer = None

    async def turn(session_id, user_text):
        return await o.handle_input_stream(
            user_text, channel="web", on_token=lambda t: None, session_id=session_id
        )

    reply_a, reply_b = await asyncio.gather(
        turn(sid_a, "question A"),
        turn(sid_b, "question B"),
    )

    assert reply_a == "stream reply for question A"
    assert reply_b == "stream reply for question B"

    texts_a = [t["content"] for t in await o.memory.get_history(sid_a)]
    texts_b = [t["content"] for t in await o.memory.get_history(sid_b)]

    assert "question A" in texts_a and "stream reply for question A" in texts_a
    assert "question B" not in texts_a and "stream reply for question B" not in texts_a
    assert "question B" in texts_b and "stream reply for question B" in texts_b
    assert "question A" not in texts_b and "stream reply for question A" not in texts_b


# ── two people, two channels: the adapters, the gateway and the memory are real ──────

OWNER, GUEST, STRANGER = 4201, 4202, 4203
HOLD = "Thanks — your message is awaiting approval by the owner."


class _House:
    """The channel adapters, one gateway and one pairing store over the real orchestrator,
    joined the way ``web.py`` joins them. Stand-ins: the pages Telegram delivers and the
    Bot API that takes the answers, the owner's Telegram ids, intent routing, plugin data,
    and the model, which answers the newest of *questions* it finds in its prompt once
    *gate* is open. The web message enters at the adapter, not at ``/chat``."""

    def __init__(self, orch, tmp_path, monkeypatch, *questions, gate: asyncio.Event | None = None):
        import httpx

        from agents.core.channels.gateway import Gateway
        from agents.core.channels.pairing import SenderPairing
        from agents.core.channels.telegram import TelegramChannel
        from agents.core.channels.web import WebChannel

        for name in ("TELEGRAM_ALLOWED_USER_IDS", "JARVIS_CHANNEL_PAIRING", "NERVA_CHANNEL_PAIRING",
                     "JARVIS_CHANNEL_OPEN", "NERVA_CHANNEL_OPEN"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("JARVIS_INBOUND_BATCH_MS", "0")
        self.pairing = SenderPairing(tmp_path / "sender_pairing.json")
        for person in (OWNER, GUEST):
            self.pairing.approve("telegram", str(person))
        orch._telegram_owner_settings = lambda: {
            "autonomy.owner_chat_id": str(OWNER), "autonomy.owner_user_ids": [OWNER]}
        gateway = Gateway(handler=orch.channel_handler, pairing=self.pairing)
        self.telegram = TelegramChannel(token="fixture-token", handler=gateway.route, pairing=self.pairing)
        self.web = WebChannel(handler=gateway.route)
        for adapter in (self.telegram, self.web):
            orch.channel_manager.register(adapter)
        self.said: dict[int, tuple[int, str]] = {}   # message id -> (chat, its words now)
        self.turns: dict[str, str] = {}              # question -> the conversation it ran in
        self.prompts: dict[str, str] = {}            # question -> everything the model was shown
        self.inside = 0

        def bot_api(request):
            method = request.url.path.rsplit("/", 1)[-1]
            if method in ("sendMessage", "editMessageText"):
                body = json.loads(request.content)
                message = body.get("message_id") or len(self.said) + 1
                self.said[message] = (int(body["chat_id"]), body["text"])
                return httpx.Response(200, json={"ok": True, "result": {"message_id": message}})
            return httpx.Response(200, json={"ok": True, "result": True})

        self._client = httpx.AsyncClient(transport=httpx.MockTransport(bot_api))
        self._unused, self.telegram.client = self.telegram.client, self._client
        self._ids = iter(range(1, 1000))

        async def answer(prompt: str) -> str:
            from agents.core.llm.request_context import current_session

            newest = max(questions, key=prompt.rfind)
            question = newest if newest in prompt else prompt      # a turn nobody expected shows too
            self.turns[question], self.prompts[question] = current_session(), prompt
            self.inside += 1
            if gate is not None:
                if self.inside == len(questions):
                    gate.set()
                await gate.wait()
            return f"reply for {question}"

        class Model:
            from agents.core.llm.providers import get_profile

            profile = get_profile("lm-studio")
            base_url = "http://127.0.0.1:1234/v1"

            async def generate(self, *, prompt, **_kwargs):
                return await answer(prompt)

            async def generate_stream(self, *, prompt, on_token, **_kwargs):
                reply = await answer(prompt)
                await on_token(reply)
                return reply

        async def classify(_text, _agents):
            return _Intent()

        async def no_plugins(_text, _intent):
            return {}

        orch.agents["jarvis"] = Agent("jarvis", orch.agent_dict(orch.config.agents["jarvis"]),
                                      orch.llm_router, permission_gate=orch.permission_gate)
        orch.router.classify = classify
        orch._gather_plugin_data = no_plugins
        orch.llm_router.select_backend = lambda _agent, _prompt: (Model(), "stub", "local")

    async def telegram_says(self, *messages: tuple[int, str]) -> None:
        """One page of private messages through the adapter's own poll loop, to the end."""
        pages = [[{"update_id": next(self._ids), "message": {
            "message_id": next(self._ids), "from": {"id": who},
            "chat": {"id": who, "type": "private"}, "text": text}} for who, text in messages]]

        async def updates(**_kwargs):
            if pages:
                return pages.pop(0)
            self.telegram._running = False
            return []

        self.telegram._get_updates = updates
        self.telegram._running = True
        await self.telegram._poll_loop()

    @staticmethod
    def saved(session_id: str) -> list[tuple[str, str]]:
        """A conversation as it is on disk."""
        from agents.core.memory.persistence import load_memory_snapshot

        return [(turn["role"], turn["content"]) for turn in load_memory_snapshot(session_id)["turns"]]

    async def close(self) -> None:
        await self._client.aclose()
        await self._unused.aclose()


def _exchange(*texts: str) -> list[tuple[str, str]]:
    return [row for text in texts for row in (("user", text), ("assistant", f"reply for {text}"))]


def _shown(client) -> list[str]:
    """What the hub put on one browser window's event stream."""
    return [client.queue.get_nowait()["content"] for _ in range(client.queue.qsize())]


async def test_overlapping_telegram_and_web_messages_are_each_answered_only_where_they_were_written(
        orch, tmp_path, monkeypatch):
    """page-gateway-internals: admission, routing and reply ownership, both channels at once."""
    both_started = asyncio.Event()
    house = _House(orch, tmp_path, monkeypatch, "from the phone", "from the browser", gate=both_started)
    asking, watching = (house.web.clients[house.web.connect()] for _ in range(2))
    try:
        # The model answers nobody until both turns are inside it, so they really overlap.
        await asyncio.wait_for(asyncio.gather(
            house.telegram_says((STRANGER, "let me in"), (GUEST, "from the phone")),
            house.web.receive("from the browser", client_id=asking.id),
        ), 20)
    finally:
        await house.close()

    # Admitted by their own rules: the paired sender and the signed-in browser have a turn;
    # the stranger is held for the owner, told so in their own chat, and no turn ran for them.
    assert both_started.is_set()
    assert sorted(house.turns) == ["from the browser", "from the phone"]
    assert house.pairing.status("telegram", str(STRANGER)) == "pending"
    assert len(house.pairing.list_senders()) == 3              # a browser is never asked to pair

    # Different conversations, each saved with its own words only.
    session = house.turns
    assert session["from the phone"] != session["from the browser"]
    assert orch.session_id not in session.values()            # nor the shared one
    for text, sid in session.items():
        assert house.saved(sid) == _exchange(text)

    # Each reply reaches its origin and nobody else: not the other channel, chat or window.
    assert sorted(house.said.values()) == [(GUEST, "reply for from the phone"), (STRANGER, HOLD)]
    assert _shown(asking) == ["reply for from the browser"]
    assert _shown(watching) == []


async def test_the_owners_reset_leaves_two_peoples_saved_conversations_separate(orch, tmp_path, monkeypatch):
    """page-gateway-session-lifecycle: creation, reuse and reset over two private chats."""
    asked = {who: [f"{who} {n}" for n in ("one", "two", "three", "four")] for who in ("owner", "guest")}
    house = _House(orch, tmp_path, monkeypatch, *asked["owner"], *asked["guest"])
    try:
        await house.telegram_says((OWNER, "owner one"), (GUEST, "guest one"))     # created
        await house.telegram_says((GUEST, "guest two"), (OWNER, "owner two"))     # reused
        await house.telegram_says((GUEST, "/new"))                                # not theirs to do
        await house.telegram_says((OWNER, "/new"))                                # reset
        await house.telegram_says((OWNER, "owner three"), (GUEST, "guest three"))
        orch._channel_sessions.clear()                                            # a restart: only the files are left
        orch.memory.conversation.sessions.clear()
        await house.telegram_says((GUEST, "guest four"), (OWNER, "owner four"))
    finally:
        await house.close()

    session = house.turns
    assert sorted(session) == sorted(asked["owner"] + asked["guest"])     # a reset is not a question
    old, new, guest = session["owner one"], session["owner three"], session["guest one"]
    assert len({old, new, guest}) == 3
    assert house.saved(old) == _exchange("owner one", "owner two")
    assert house.saved(new) == _exchange("owner three", "owner four")
    assert house.saved(guest) == _exchange("guest one", "guest two", "guest three", "guest four")

    # Nor did the model ever see the other person, or the owner's conversation before the reset.
    for question, prompt in house.prompts.items():
        assert not [text for text in session if text in prompt and session[text] != session[question]]
    assert "reply for guest one" in house.prompts["guest four"]            # it did see its own

    told = {who: [text for chat, text in house.said.values() if chat == who] for who in (OWNER, GUEST)}
    assert sum(map(len, told.values())) == len(house.said) == 10
    assert "new conversation" in told[OWNER].pop(2).lower()
    assert "owner command" in told[GUEST].pop(2)
    assert told[OWNER] == [f"reply for {text}" for text in asked["owner"]]
    assert told[GUEST] == [f"reply for {text}" for text in asked["guest"]]
