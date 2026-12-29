"""H435: every door's messages are kept, and the owner's conversations are kept from everyone else.

A real orchestrator with a real store runs behind the real app; only the model's reply is a
stand-in, and it writes down the conversation it was shown. Messages come in through the
doors people use: the HUD, its stream, a microphone, a phone chat, the website widget, a
webhook, an API key, an MCP client, the terminal, a room, a job.
"""

import asyncio
import copy
import functools
import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from agents.core import session_access, settings_db
from agents.core.agent import Agent
from agents.core.channel_inbox import ChannelInboxStore
from agents.core.channels.gateway import Gateway
from agents.core.checkpoint import CheckpointManager
from agents.core.llm.base import OllamaBackend
from agents.core.memory import persistence
from agents.core.memory.manager import MemoryManager
from agents.core.notes import NotesStore
from agents.core.openai_api import policy
from agents.core.openai_api.store import OpenAIApiStore, set_store
from agents.core.orchestrator import Orchestrator
from agents.core.sandbox import Sandbox
from agents.core.webhooks import WebhookStore
from agents.core.widget import WidgetStore, render_snippet
from tests.h441_native_fixture import bind_native

OWNER = {"X-Admin-Token": "h435-owner"}
GUEST = {"X-User-Token": "h435-guest"}
HOME = "session_h435_owner"
SECRET = "the spare key is under the blue pot"
VISIT = "visitor-0123456789abcdef"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)


def _model(orch, shown):
    """The one stand-in: what the model would be asked with is written down, then answered."""
    async def classify(_text, _agents):
        return SimpleNamespace(target_agents=["jarvis"], is_general=True, confidence=1.0, context={})

    async def nothing(*_a, **_k):
        return {}

    async def answer(_ids, text, _context, _plugin_data=None, **_k):
        shown.append({"session": orch.session_id, "prompt": text + await orch._history_for_prompt(6)})
        return {"jarvis": f"reply to {text.strip().splitlines()[-1][:60]}"}

    async def streamed(*, prompt, on_token=None, **_k):
        shown.append({"session": orch.session_id, "prompt": prompt})
        await on_token("reply to the stream")
        return "reply to the stream"

    jarvis = Agent("jarvis", {"name": "Jarvis", "tier": "prime", "model": "local-model"})
    jarvis.soul = {"content": "agent system"}
    jarvis.generate_response = streamed
    orch.agents = {"jarvis": jarvis}
    local = object.__new__(OllamaBackend)
    local.base_url, local.reasoning_models = "http://127.0.0.1:11434", set()

    orch.router.classify = classify
    orch._gather_plugin_data = nothing
    orch._call_agents_parallel = answer
    orch.llm_router._ollama_backend = local
    orch.llm_router.select_backend = lambda _agent, _text: (local, "", "local")


@functools.cache
def _config():
    from agents.core.config import JarvisConfig

    return JarvisConfig()


def config():
    """A configuration of its own for each hub; the file behind it is parsed once."""
    return copy.deepcopy(_config())


@pytest.fixture
async def hub(tmp_path, monkeypatch, settings):
    from agents import web
    from agents.core.routers import _deps
    from agents.core.routers import webhooks as webhook_routes

    for guard in (web._user_guard, _deps.user_guard):
        web.app.dependency_overrides.pop(guard, None)       # the real doors, not the test bypass
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER["X-Admin-Token"])
    monkeypatch.setattr(web, "USER_TOKEN", GUEST["X-User-Token"])
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", OWNER["X-Admin-Token"])
    monkeypatch.setenv("JARVIS_USER_TOKEN", GUEST["X-User-Token"])
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(Sandbox, "_check_docker", lambda _self: False)      # nothing here runs code
    orch = Orchestrator(config())
    bind_native(orch, monkeypatch)
    orch.autonomy_queue.initialize()
    orch._runtime_settings = {"mcp.server_enabled": True}
    orch.session_id = await orch.memory.new_session(HOME)
    orch.widgets = WidgetStore(path=tmp_path / "widgets.json")
    orch.notes = NotesStore(tmp_path / "notes.json")
    hooks = WebhookStore(path=tmp_path / "hooks.json")
    monkeypatch.setattr(webhook_routes, "_webhook_store", hooks)
    api = OpenAIApiStore(tmp_path / "openai_api.db")
    set_store(api)
    policy.GATE.reset()
    sent = []

    async def send(channel, message, **kwargs):
        sent.append((channel, message, kwargs))
        return True

    monkeypatch.setattr(orch.channel_manager, "send", send)
    shown = []
    _model(orch, shown)
    monkeypatch.setattr(web, "orch", orch)
    yield SimpleNamespace(orch=orch, shown=shown, sent=sent, hooks=hooks, api=api, web=web,
                          monkeypatch=monkeypatch, tmp=tmp_path)
    set_store(None)
    policy.GATE.reset()


def http(headers, client=("203.0.113.9", 1)):
    from agents import web

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app, client=client),
                             base_url="http://hub.test", headers=headers)


async def say(headers, text, **extra):
    async with http(headers) as client:
        response = await client.post("/chat", json={"message": text, **extra})
    assert response.status_code == 200, response.text
    return response.json()


async def get(headers, path, **params):
    async with http(headers) as client:
        return await client.get(path, params=params)


def kept(sid):
    """What the store holds on disk, not what the running hub remembers."""
    return [(turn["role"], turn["content"]) for turn in persistence.load_memory(sid)]


def holding(hub, text):
    """The kept conversations whose stored text has *text*."""
    ids = [row[0] for row in hub.orch.checkpoints._conn.execute("SELECT id FROM sessions")]
    return [sid for sid in ids if any(text in content for _role, content in kept(sid) or [])]


def who(hub, sid):
    return {(row["surface"], row["speaker"]) for row in session_access.speakers(hub.orch.checkpoints, [sid])[sid]}


async def restart(hub):
    """A new process on the same files."""

    old = hub.orch
    orch = Orchestrator(config())
    checkpoints = CheckpointManager(old.checkpoints.db_path)
    checkpoints.initialize()
    orch.checkpoints = checkpoints
    orch.memory = MemoryManager(graph_backend="memory")
    orch.memory.set_checkpoint_manager(checkpoints)
    orch.autonomy_queue.initialize()
    orch._runtime_settings = dict(old._runtime_settings)
    orch.widgets = old.widgets
    orch.session_id = await orch.memory.new_session("session_h435_after_restart")
    hub.monkeypatch.setattr(orch.channel_manager, "send", old.channel_manager.send)
    _model(orch, hub.shown)
    hub.monkeypatch.setattr(hub.web, "orch", orch)
    hub.orch = orch
    return checkpoints


# ── every door ───────────────────────────────────────────────────────────────

async def _hud(hub, text):
    await say(OWNER, text)


async def _hud_guest(hub, text):
    await say(GUEST, text)


async def _stream(hub, text):
    async with http(OWNER) as client:
        response = await client.post("/chat/stream", json={"message": text})
    assert response.status_code == 200, response.text


async def _stream_guest(hub, text):
    async with http(GUEST) as client:
        response = await client.post("/chat/stream", json={"message": text})
    assert response.status_code == 200, response.text


async def _voice(hub, text):
    await hub.orch.channel_handler(text, channel="voice")


async def _telegram_guest(hub, text):
    await hub.orch.channel_handler(text, channel="telegram", chat_id=77, sender="77", chat_type="private")


async def _telegram_owner(hub, text):
    hub.monkeypatch.setattr(hub.orch, "_telegram_owner_settings", lambda: {
        "autonomy.owner_chat_id": "5", "autonomy.owner_user_ids": ["5"]})
    await hub.orch.channel_handler(text, channel="telegram", chat_id=5, sender="5", chat_type="private")


async def _telegram_observed(hub, text):
    await hub.orch.channel_handler(text, channel="telegram", chat_id=-88, sender="77", chat_type="group",
                                   observe_only=True)


async def _widget(hub, text):
    await visit(hub, text)


async def _webhook(hub, text):
    await deliver(hub, text)


async def _api_guest(hub, text):
    await api_chat(hub, text, owner=False)


async def _api_owner(hub, text):
    await api_chat(hub, text, owner=True)


async def _mcp_guest(hub, text):
    await ask(hub, text, GUEST)


async def _mcp_owner(hub, text):
    await ask(hub, text, OWNER)


async def _terminal(hub, text):
    await hub.orch.handle_input(text)


async def _job(hub, text):
    await hub.orch.handle_input(text, channel="workflow")


async def _room(hub, text):
    async with http(OWNER) as client:
        room = (await client.post("/api/rooms", json={"name": "Kitchen"})).json()
        room = room.get("room", room)
        response = await client.post(f"/api/rooms/{room['id']}/message", json={"message": text})
    assert response.status_code == 200, response.text


async def visit(hub, text, conversation=VISIT, token=None):
    token = token or (hub.orch.widgets.list() or [hub.orch.widgets.issue({"title": "Shop"})])[0]["token"]
    body = {"message": text} | ({"conversation": conversation} if conversation is not None else {})
    async with http({}) as client:
        response = await client.post(f"/api/widget/{token}/message", json=body)
    assert response.status_code == 200, response.text
    return response.json()


async def deliver(hub, text, hook=None):
    hook = hook or hub.hooks.create("jarvis", name="Orders")
    async with http({"X-Webhook-Token": hook["token"]}) as client:
        response = await client.post(f"/api/webhooks/{hook['id']}", json={"text": text})
    assert response.status_code == 200, response.text
    return response.json()


async def api_chat(hub, text, *, owner):
    settings_db.put_category("openai_api", {"enabled": True})
    key, _record = hub.api.issue("client", owner=owner)
    async with http({"Authorization": f"Bearer {key}"}) as client:
        response = await client.post("/v1/chat/completions", json={
            "model": "nerva", "messages": [{"role": "user", "content": text}]})
    assert response.status_code == 200, response.text


async def ask(hub, text, headers):
    async with http(headers) as client:
        response = await client.post("/api/mcp/server/rpc", json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "ask_jarvis", "arguments": {"text": text}}})
    assert response.status_code == 200, response.text
    assert response.json()["result"]["isError"] is False, response.text


def one_step(hub):
    """A real workflow engine with one workflow: two steps that run side by side."""
    from agents.core.workflows.engine import WorkflowEngine
    from agents.core.workflows.pipeline import Pipeline, WorkflowStep

    hub.orch.workflow_engine = WorkflowEngine(hub.orch)
    hub.orch.workflow_registry.register(Pipeline("h435_one", "One", "", [
        WorkflowStep(id=name, agent_id="jarvis", prompt_template="{_input}") for name in ("left", "right")]))


DOORS = {
    "the HUD": (_hud, ("web", "owner")),
    "the HUD on the user token": (_hud_guest, ("web", "house_guest")),
    "the HUD's stream": (_stream, ("web", "owner")),
    "the stream on the user token": (_stream_guest, ("web", "house_guest")),
    "the microphone": (_voice, ("voice", "unknown")),
    "a paired guest's phone": (_telegram_guest, ("telegram", "guest")),
    "the owner's phone": (_telegram_owner, ("telegram", "owner")),
    "a group it only listens to": (_telegram_observed, ("telegram", "guest")),
    "the website widget": (_widget, ("widget", "guest")),
    "a webhook": (_webhook, ("webhook", "guest")),
    "a guest's API key": (_api_guest, ("openai_api", "guest")),
    "the owner's API key": (_api_owner, ("openai_api", "owner")),
    "an MCP client on the user token": (_mcp_guest, ("mcp", "guest")),
    "an MCP client of the owner": (_mcp_owner, ("mcp", "owner")),
    "the terminal": (_terminal, ("voice", "owner")),
    "a workflow step": (_job, ("workflow", "system")),
    "a room": (_room, ("room", "owner")),
}
#: Doors where the owner, or the hub itself, speaks in the conversation the owner's HUD is on.
OWNERS_OWN = {"the HUD", "the HUD's stream", "the microphone", "an MCP client of the owner", "the terminal",
              "a workflow step", "a room"}


async def test_a_message_through_every_door_is_kept_with_who_said_it_and_only_the_owner_finds_it(hub):
    """One hub, every door in turn: each one is also shown nothing of what the others said."""
    await _hud(hub, SECRET)
    texts = {door: f"please order {word}s" for door, word in zip(sorted(DOORS), (
        "lemon", "apple", "plum", "cherry", "grape", "melon", "peach", "mango", "papaya", "walnut", "almond",
        "carrot", "onion", "radish", "turnip", "pepper", "tomato"), strict=True)}
    opened = {}
    for door, text in texts.items():
        speak, spoken = DOORS[door]
        hub.shown.clear()
        await speak(hub, text)
        (sid,) = holding(hub, text)
        opened[door] = sid
        turns = kept(sid)
        assert any(text in content for role, content in turns if role == "user"), door
        if door != "a group it only listens to":
            assert any(role == "assistant" and "reply to" in content for role, content in turns), door
        assert spoken in who(hub, sid), door
        assert (sid == HOME) is (door in OWNERS_OWN), door
        # Whoever is not the owner was answered without the owner's conversation in view.
        if sid != HOME:
            assert not [seen for seen in hub.shown if SECRET in seen["prompt"]], door
            assert not [content for _role, content in turns if SECRET in content], door
            assert not [content for _role, content in kept(HOME) if text in content], door
        # The owner finds it, by search and by opening it.
        async with http(OWNER) as client:
            found = (await client.post("/sessions/search", json={"query": text})).json()
        assert sid in {hit["session_id"] for hit in found["hits"]}, door
        page = await get(OWNER, f"/sessions/{sid}/transcript")
        assert page.status_code == 200 and text in page.text, door
        # A guest on the user token opens it only if it is the guests' own.
        theirs = "user token" in door and "MCP" not in door
        listed = [row["id"] for row in (await get(GUEST, "/sessions")).json()["sessions"]]
        assert (sid in listed) is theirs and HOME not in listed, door
        assert (await get(GUEST, f"/sessions/{sid}/view")).status_code == (200 if theirs else 403), door
    # Only the owner's own doors share a conversation, and the two of the guests' HUD.
    apart = [sid for door, sid in opened.items() if door not in OWNERS_OWN and "stream" not in door]
    assert len(apart) == len(set(apart)) == 9


# ── the HUD: owner and guest ─────────────────────────────────────────────────

async def test_a_guest_at_the_hud_starts_a_conversation_of_their_own(hub):
    await say(OWNER, SECRET)
    said = await say(GUEST, "what did we talk about?")
    assert said["session_id"] != HOME
    assert SECRET not in hub.shown[-1]["prompt"]
    assert kept(said["session_id"])[0] == ("user", "what did we talk about?")
    assert [content for role, content in kept(HOME) if role == "user"] == [SECRET]
    mine = (await get(GUEST, "/memory")).json()
    assert mine["session"] == said["session_id"]
    assert [turn["content"] for turn in mine["turns"] if turn["role"] == "user"] == ["what did we talk about?"]
    # The guest's next message goes on in it, and the owner's HUD never moved.
    assert (await say(GUEST, "and now?"))["session_id"] == said["session_id"]
    assert (await get(OWNER, "/memory")).json()["session"] == HOME
    assert (await say(OWNER, "still here"))["session_id"] == HOME


async def test_a_guest_cannot_open_continue_name_clear_or_speak_in_the_owners_conversation(hub):
    await say(OWNER, SECRET)
    hub.orch.checkpoints.rename_session(HOME, "Holiday plans")
    async with http(GUEST) as client:
        tries = {
            "view": await client.get(f"/sessions/{HOME}/view"),
            "todo": await client.get(f"/sessions/{HOME}/todo"),
            "resume": await client.post("/sessions/resume", json={"session_id": HOME}),
            "name": await client.post("/sessions/resume", json={"title": "Holiday plans"}),
            "chat": await client.post("/chat", json={"message": "hi", "session_id": HOME}),
            "stream": await client.post("/chat/stream", json={"message": "hi", "session_id": HOME}),
        }
        cleared = await client.post("/memory/clear", headers={"X-Confirm": "true"})
    assert {name: response.status_code for name, response in tries.items()} == {
        "view": 403, "todo": 403, "resume": 403, "name": 404, "chat": 403, "stream": 403}
    assert not [name for name, response in tries.items() if SECRET in response.text or HOME in response.text]
    assert cleared.status_code == 200                          # theirs, not the owner's
    assert [content for role, content in kept(HOME) if role == "user"] == [SECRET]
    assert (await get(OWNER, "/memory")).json()["session"] == HOME


async def test_a_guest_can_list_reopen_and_clear_their_own(hub):
    await say(OWNER, SECRET)
    first = (await say(GUEST, "a shopping list"))["session_id"]
    async with http(GUEST) as client:
        fresh = (await client.post("/memory/clear", headers={"X-Confirm": "true"})).json()["new_session"]
        assert fresh not in (first, HOME)
        second = (await client.post("/chat", json={"message": "a new start"})).json()["session_id"]
        assert second == fresh
        rows = [row["id"] for row in (await client.get("/sessions")).json()["sessions"]]
        assert fresh in rows and HOME not in rows
        assert (await client.post("/sessions/resume", json={"session_id": first})).status_code == 200
        assert (await client.get("/memory")).json()["session"] == first
    assert (await get(OWNER, "/memory")).json()["session"] == HOME


async def test_a_conversation_the_owner_joins_is_the_owners_from_that_message_on(hub):
    sid = (await say(GUEST, "can you help?"))["session_id"]
    assert (await get(GUEST, f"/sessions/{sid}/view")).status_code == 200
    await say(OWNER, SECRET, session_id=sid)
    assert (await get(GUEST, f"/sessions/{sid}/view")).status_code == 403
    moved = await say(GUEST, "hello again")
    assert moved["session_id"] not in (sid, HOME)
    assert SECRET not in hub.shown[-1]["prompt"]


async def test_a_conversation_older_than_the_record_is_the_owners(hub):
    sid = (await say(GUEST, "from before"))["session_id"]
    hub.orch.checkpoints._conn.execute("DELETE FROM session_speakers WHERE session_id=?", (sid,))
    assert (await get(GUEST, f"/sessions/{sid}/view")).status_code == 403
    assert (await get(OWNER, f"/sessions/{sid}/view")).status_code == 200


async def test_a_message_whose_speaker_cannot_be_recorded_closes_the_conversation_to_guests(hub):
    sid = (await say(GUEST, "hello"))["session_id"]
    hub.orch.checkpoints._conn.execute(
        "CREATE TRIGGER broken BEFORE INSERT ON session_speakers WHEN NEW.speaker='owner' "
        "BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    await say(OWNER, SECRET, session_id=sid)
    assert ("user", SECRET) in kept(sid)                        # nothing said is lost
    assert (await get(GUEST, f"/sessions/{sid}/view")).status_code == 403
    assert sid not in [row["id"] for row in (await get(GUEST, "/sessions")).json()["sessions"]]


async def test_a_store_that_cannot_answer_never_puts_a_guest_on_the_owners_conversation(hub):
    await say(OWNER, SECRET)

    def broken(*_a):
        raise sqlite3.OperationalError("disk I/O error")

    hub.monkeypatch.setattr(session_access, "_newest_guest_session", broken)
    said = await get(GUEST, "/memory")
    assert SECRET not in said.text and HOME not in said.text


async def test_a_guests_conversation_is_still_theirs_and_whole_after_a_restart(hub):
    await say(OWNER, SECRET)
    sid = (await say(GUEST, "remember the lemons"))["session_id"]
    await restart(hub)
    assert (await say(GUEST, "and the limes"))["session_id"] == sid
    assert [content for role, content in kept(sid) if role == "user"] == ["remember the lemons", "and the limes"]
    assert (await get(GUEST, f"/sessions/{HOME}/view")).status_code == 403


async def test_the_owner_may_share_conversations_with_the_household_again(hub):
    await say(OWNER, SECRET)
    hub.orch._runtime_settings["memory.guest_conversations"] = "shared"
    assert (await get(GUEST, "/memory")).json()["session"] == HOME
    assert HOME in [row["id"] for row in (await get(GUEST, "/sessions")).json()["sessions"]]
    hub.orch._runtime_settings["memory.guest_conversations"] = "anything else"
    assert (await get(GUEST, "/memory")).json()["session"] != HOME


async def test_sharing_for_a_while_never_hands_an_older_conversation_to_the_guests(hub):
    """own, shared, own: a guest who wrote in an older conversation of the owner's meanwhile."""
    sid = (await say(OWNER, SECRET))["session_id"]
    hub.orch.checkpoints._conn.execute("DELETE FROM session_speakers")            # older than the record
    hub.orch.checkpoints._conn.commit()
    hub.orch._runtime_settings["memory.guest_conversations"] = "shared"
    assert (await say(GUEST, "hello, may I?"))["session_id"] == sid
    hub.orch._runtime_settings["memory.guest_conversations"] = "own"

    async def closed():
        assert (await get(GUEST, f"/sessions/{sid}/view")).status_code == 403
        assert sid not in [row["id"] for row in (await get(GUEST, "/sessions")).json()["sessions"]]
        assert (await say(GUEST, "and now?"))["session_id"] != sid and SECRET not in hub.shown[-1]["prompt"]

    await closed()
    assert who(hub, sid) == {("an earlier version", "unknown"), ("web", "house_guest")}
    # The owner's own next message, and a restart, change nothing about it.
    await say(OWNER, "still here")
    await restart(hub)
    await closed()


async def test_a_message_nobody_could_be_recorded_for_closes_the_conversation_after_a_restart_too(hub):
    sid = (await say(GUEST, "hello"))["session_id"]
    db = hub.orch.checkpoints._conn
    db.execute("CREATE TRIGGER broken BEFORE INSERT ON session_speakers WHEN NEW.speaker='owner' "
               "BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    await say(OWNER, SECRET, session_id=sid)
    db.execute("DROP TRIGGER broken")
    hub.orch._runtime_settings["memory.guest_conversations"] = "shared"
    await say(GUEST, "me again", session_id=sid)
    hub.orch._runtime_settings["memory.guest_conversations"] = "own"
    await restart(hub)
    assert (await get(GUEST, f"/sessions/{sid}/view")).status_code == 403


async def test_the_owner_choice_ships_as_separate_conversations(settings):
    (row,) = [row for row in settings_db.get_category("memory") if row["key"] == "guest_conversations"]
    assert (row["value"], row["opts"]) == ("own", ["own", "shared"])


async def test_a_wrong_or_missing_credential_reads_nothing(hub):
    await say(OWNER, SECRET)
    for headers in ({}, {"X-User-Token": "nope"}, {"X-Admin-Token": "nope"}):
        for path in ("/memory", "/sessions", f"/sessions/{HOME}/view"):
            response = await get(headers, path)
            assert response.status_code == 401 and SECRET not in response.text


async def test_the_owners_list_says_who_spoke_where_and_a_guests_does_not(hub):
    await say(OWNER, "hello")
    sid = (await say(GUEST, "hello"))["session_id"]
    rows = {row["id"]: row for row in (await get(OWNER, "/sessions")).json()["sessions"]}
    assert [(s["surface"], s["speaker"]) for s in rows[HOME]["speakers"]] == [("web", "owner")]
    assert [(s["surface"], s["speaker"], s["messages"]) for s in rows[sid]["speakers"]] == [("web", "house_guest", 2)]
    assert "speakers" not in (await get(GUEST, "/sessions")).json()["sessions"][0]


async def remembered(hub, sid, text):
    """A guest's message in the recall index, as an index from before H443 has it: since then the
    hub does not add one by itself."""
    assert await hub.orch.memory.remember(text, metadata={"role": "user", "session": sid})


async def test_a_guest_finds_no_copy_of_the_owners_words_in_recall_or_traces(hub):
    from agents.core.memory import manager

    async def embed(self, text):
        return [1.0] * self.vectors.dimension

    hub.monkeypatch.setattr(manager.MemoryManager, "embed", embed)
    hub.orch.memory.embed_turns = True
    await say(OWNER, SECRET)
    await remembered(hub, (await say(GUEST, "where are the spare keys?"))["session_id"], "where are the spare keys?")
    await hub.orch.memory.flush_embeddings()
    trace = (await get(OWNER, "/api/traces")).json()["traces"][-1]["id"]
    flagged = await get(OWNER, f"/api/traces/{trace}")
    assert SECRET in flagged.text and SECRET not in (await get(GUEST, f"/api/traces/{trace}")).text
    hub.orch.review_queue.flag(flagged.json())
    assert SECRET in (await get(OWNER, "/api/review/queue")).text
    async with http(GUEST) as client:
        again = await client.post("/api/review/flag", json={"trace": {"id": trace}})
    assert again.status_code == 200 and SECRET not in again.text
    assert SECRET not in (await get(GUEST, "/api/review/queue")).text
    seen = {name: (await get(headers, "/api/memory/search", q="spare")).text + (await get(headers, "/api/traces")).text
            + (await get(headers, "/api/agents/jarvis/history")).text
            + (await get(headers, "/api/memory/consolidate/preview", q="spare")).text
            for name, headers in (("owner", OWNER), ("guest", GUEST))}
    assert seen["owner"].count(SECRET) >= 2                     # remembered, and a trace's opening words
    assert SECRET not in seen["guest"] and "where are the spare keys?" in seen["guest"]


async def test_a_guest_finds_a_shared_fact_below_many_messages_of_the_owner(hub):
    """What a guest may not read takes no place in what they are shown."""
    from agents.core.memory import manager

    async def embed(self, text):
        return [1.0] * self.vectors.dimension                       # everything is as near as everything else

    hub.monkeypatch.setattr(manager.MemoryManager, "embed", embed)
    assert await hub.orch.memory.remember("the picnic starts at noon")
    sid = (await say(OWNER, SECRET))["session_id"]
    for n in range(40):
        await remembered(hub, sid, f"{SECRET} {n}")
    shown = {name: (await get(headers, "/api/memory/search", q="when does it start")).text
             for name, headers in (("owner", OWNER), ("guest", GUEST))}
    assert "the picnic starts at noon" in shown["guest"] and SECRET not in shown["guest"] and SECRET in shown["owner"]


async def test_a_guest_reads_no_phone_chat_in_the_channel_inbox_and_cannot_answer_in_one(hub):
    inbox = ChannelInboxStore(hub.tmp / "inbox.json")
    hub.orch.channel_inbox = inbox
    gateway = Gateway(hub.orch.channel_handler, inbox_store=inbox)
    hub.monkeypatch.setattr(hub.orch, "_telegram_owner_settings", lambda: {
        "autonomy.owner_chat_id": "5", "autonomy.owner_user_ids": ["5"]})
    await gateway.route(SECRET, "telegram", sender="5", chat_id=5, chat_type="private")
    (thread,) = (await get(OWNER, "/api/channels/inbox")).json()["threads"]
    path = f"/api/channels/inbox/{thread['thread_id']}"
    assert SECRET in (await get(OWNER, path)).text
    listed, opened = await get(GUEST, "/api/channels/inbox"), await get(GUEST, path)
    async with http(GUEST) as client:
        answered = await client.post(path + "/reply", json={"text": "hello"})
    status = await get(GUEST, "/api/channels/inbox/status")
    assert listed.status_code == 200 and listed.json() == {"threads": [], "owner_only": True}
    assert (opened.status_code, answered.status_code) == (403, 403)
    assert status.status_code == 200 and SECRET not in listed.text + opened.text + answered.text + status.text
    # The household view gives it back.
    hub.orch._runtime_settings["memory.guest_conversations"] = "shared"
    assert SECRET in (await get(GUEST, path)).text


async def test_an_attachment_of_the_owners_is_not_there_for_a_guest(hub):
    hub.monkeypatch.setenv("JARVIS_BINARY_ARTIFACTS", "1")
    gif = b"GIF89a" + b"\x00" * 20

    async def every_way(client, item):
        return [(await client.get("/api/artifacts")).json()["items"], (await client.get("/api/media/catalog")).json()["items"],
                (await client.get(f"/api/artifacts/{item}/blob")).status_code,
                (await client.get(f"/api/artifacts/{item}/text")).status_code,
                item in (await client.post("/api/media/export", json={"ids": [item]})).content.decode("latin-1").split("missing")[0],
                (await client.post(f"/api/artifacts/{item}/pin")).status_code]

    async with http(OWNER) as owner, http(GUEST) as guest:
        item = (await owner.post("/api/artifacts", files={"file": ("pot.gif", gif)})).json()["id"]
        assert await every_way(guest, item) == [[], [], 404, 404, False, 404]
        assert (await guest.delete(f"/api/artifacts/{item}")).status_code == 404
        listed, shown, *rest = await every_way(owner, item)
        assert [listed[0]["id"], shown[0]["id"], *rest] == [item, item, 200, 415, True, 200]
        own = (await guest.post("/api/artifacts", files={"file": ("lemon.gif", gif)})).json()["id"]
        listed, shown, *rest = await every_way(guest, own)
        assert [[one["id"] for one in listed], [one["id"] for one in shown], *rest] == [[own], [own], 200, 415, True, 200]


async def test_a_guest_sees_and_clears_only_what_guests_put_on_the_canvas(hub):
    from agents.core.canvas import CanvasStore

    hub.orch.canvas = canvas = CanvasStore(hub.tmp / "canvas.json")

    async def post(client, words):
        return (await client.post("/api/canvas/post", json={"type": "text", "payload": {"body": words}})).json()["id"]

    async def bodies(client):
        return [el["payload"]["body"] for el in (await client.get("/api/canvas")).json()["elements"]]

    async with http(OWNER) as owner, http(GUEST) as guest:
        mine = await post(owner, SECRET)
        theirs = await post(guest, "a lemon")
        assert await bodies(guest) == ["a lemon"] and await bodies(owner) == ["a lemon", SECRET]
        assert (await guest.post(f"/api/canvas/{mine}/pin")).status_code == 404
        assert (await guest.delete(f"/api/canvas/{mine}")).status_code == 404
        assert (await guest.post("/api/canvas/clear")).json() == {"removed": 1}
        assert await bodies(owner) == [SECRET] and canvas.get(theirs) is None
        assert (await owner.post("/api/canvas/clear")).json() == {"removed": 1}


PAGES = ["room", "workflow", "crew", "builder", "eval", "arena", "notes"]
#: An eval replays messages of the owner's: it is closed to a guest.
GUEST_PAGES = [page for page in PAGES if page != "eval"]


async def use_page(hub, headers, door):
    from agents.core.observability.datasets import DatasetStore
    from agents.core.routers import eval as eval_routes

    store = DatasetStore(hub.tmp / "sets")
    hub.monkeypatch.setattr(eval_routes, "_get_dataset_store", lambda: store)
    store.save_version("quick", [{"id": "one", "prompt": "a lemon", "expected": "lemon"}])
    async with http(headers) as client:
        if door == "room":
            room = (await client.post("/api/rooms", json={"name": "Kitchen"})).json()
            done = await client.post(f"/api/rooms/{room.get('room', room)['id']}/message", json={"message": "a lemon"})
        elif door == "notes":
            assert (await client.put("/api/notes", json={"content": "a lemon"})).status_code == 200
            done = await client.post("/api/notes/rewrite", json={})
        else:
            path, body = {
                "workflow": ("/api/workflows/run", {"pipeline_id": "h435_one", "input": "a lemon"}),
                "crew": ("/api/workflows/hierarchical", {"goal": "a lemon", "crew": [{"id": "one", "agent": "jarvis"}]}),
                "builder": ("/api/workflows/step/generate", {"description": "count a lemon"}),
                "eval": ("/api/eval/datasets/run", {"name": "quick"}),
                "arena": ("/api/arena/run", {"query": "a lemon", "agents": ["jarvis", "frigga"]}),
            }[door]
            done = await client.post(path, json=body)
        assert done.status_code == 200, done.text


async def test_a_guest_who_uses_a_room_or_a_tool_page_keeps_their_conversation(hub):
    one_step(hub)
    await say(OWNER, SECRET)
    sid = (await say(GUEST, "a shopping list"))["session_id"]
    for door in GUEST_PAGES:
        hub.shown.clear()
        await use_page(hub, GUEST, door)
        assert any("lemon" in seen["prompt"] for seen in hub.shown if seen["session"] == sid), door
        assert {speaker for _surface, speaker in who(hub, sid)} == {"house_guest"}, door
        assert (await say(GUEST, "and milk"))["session_id"] == sid, door
        assert "lemon" not in json.dumps(kept(HOME)), door


async def with_memory_and_tools(hub):
    """Recall on, every message remembered, the real tool server wired, and an agent that looks
    at what it was given: its whole prompt, the tools on offer, and what each search answers."""
    from agents.core.autonomy_coordinator import AutonomyCoordinator
    from agents.core.llm import data_handling
    from agents.core.llm.providers import get_profile
    from agents.core.memory import manager

    async def embed(self, text):
        return [1.0] * self.vectors.dimension

    orch = hub.orch
    cloud = SimpleNamespace(profile=get_profile("anthropic"))
    hub.monkeypatch.setattr(manager.MemoryManager, "embed", embed)
    orch.memory.embed_turns = True
    orch._runtime_settings |= {"memory.recall_enabled": True, "llm.tool_loop_enabled": True}
    AutonomyCoordinator(orch)._wire_agent_tool_runtime()
    seen = []

    async def process(text, _context, **_k):
        answers = [await orch.tool_rpc.handle({"tool": name, "args": {"query": "spare key"}})
                   for name in ("session_search", "search_memory")]
        try:                                     # what a model call asks before it may leave the hub
            data_handling.authorize(orch.llm_router, cloud, "a-model", actual_use=False)
            may_leave = True
        except data_handling.DataHandlingRefused as refused:
            may_leave = "guest turns use local models" not in str(refused)
        seen.append({"prompt": text, "cloud": may_leave, "tools": orch.agents["jarvis"].tool_runtime.offered_names("jarvis"),
                     "answers": json.dumps(answers)})
        return "reply to a lemon"

    orch.agents["jarvis"].process = process
    del orch._call_agents_parallel                       # the real one: it is what builds the prompt
    return seen


def shows(text):
    """Whether *text* has the owner's secret, however the memory fence spaces its words."""
    return "blue pot" in text.replace("\u2581", " ").replace("\\u2581", " ")


async def test_no_turn_a_guest_starts_is_given_the_owners_words_or_the_tools_that_find_them(hub):
    """The prompt and the tools, not only who is recorded: on every page that names nobody."""
    seen = await with_memory_and_tools(hub)
    one_step(hub)
    await say(OWNER, SECRET)
    await hub.orch.memory.flush_embeddings()
    hub.orch.memory.embed_turns = False                  # the secret alone is there to be recalled

    async def through(headers):
        given = {}
        for door in ["chat", *(PAGES if headers is OWNER else GUEST_PAGES)]:
            seen.clear()
            await (say(headers, "a lemon") if door == "chat" else use_page(hub, headers, door))
            assert seen, door
            given[door] = got()
        return given

    def got():
        return {(shows(turn["prompt"]), shows(turn["answers"]), "session_search" in turn["tools"], turn["cloud"])
                for turn in seen}

    for door, turns in (await through(GUEST)).items():
        assert turns == {(False, False, False, False)}, door
    # The same pages give the owner all of it, so an empty answer above is not a dead tool.
    for door, turns in (await through(OWNER)).items():
        assert turns == {(True, True, True, True)}, door
    # A webhook that starts a workflow is an outside caller: nothing either.
    seen.clear()
    await deliver(hub, "order 1", hub.hooks.create("h435_one", target_type="workflow", name="Orders"))
    assert got() == {(False, False, False, False)}


async def test_a_guest_who_calls_a_tool_directly_is_told_nothing_the_owner_said(hub):
    await with_memory_and_tools(hub)
    await say(OWNER, SECRET)
    await remembered(hub, (await say(GUEST, "where is the spare key?"))["session_id"], "where is the spare key?")
    await hub.orch.memory.flush_embeddings()
    calls = {"session_search": [{"query": "spare key"}, {"session_id": HOME}, {"session_id": HOME, "position": 0}],
             "search_memory": [{"query": "spare key"}]}

    async def call(headers, name, args):
        async with http(headers) as client:
            return await client.post("/api/toolrpc/call", json={"tool": name, "args": args})

    for name, tries in calls.items():
        for args in tries:
            told = await call(GUEST, name, args)
            assert not shows(told.text), (name, args)
    assert (await call(GUEST, "session_search", {"query": "spare key"})).status_code == 422
    # Their own words are still found, and the owner still finds everything.
    assert "where is the spare key?" in (await call(GUEST, "search_memory", {"query": "spare key"})).text.replace("\u2581", " ")
    assert shows((await call(OWNER, "session_search", {"query": "spare key"})).text)
    assert shows((await call(OWNER, "search_memory", {"query": "spare key"})).text)
    # Every other tool the page offers, with arguments that fit its schema.
    async with http(GUEST) as client:
        tools = (await client.get("/api/toolrpc/tools")).json()["tools"]
        assert len(tools) > 10
        for tool in tools:
            wanted = (tool.get("input_schema") or {}).get("properties") or {}
            args = {key: HOME if "session" in key else "spare key" for key, kind in wanted.items()
                    if kind.get("type") == "string" and not kind.get("enum")}
            for body in (args, {key: value for key, value in args.items() if key == "query"}, {}):
                told = await client.post("/api/toolrpc/call", json={"tool": tool["name"], "args": body})
                assert "under the blue" not in told.text.replace("\u2581", " "), tool["name"]


async def queued(hub, sid, path, **extra):
    """A guest's message let in while another turn runs in *sid*, in which the owner then writes."""
    import asyncio
    import contextvars

    hub.shown.clear()
    async with http(GUEST) as client:
        async with hub.orch.turn_lease(sid) as held:
            assert held
            waiting = asyncio.create_task(client.post(path, json={"message": "what is new?", **extra}),
                                          context=contextvars.Context())        # another request, not this turn's
            for _ in range(400):
                await asyncio.sleep(.005)
                if len(getattr(hub.orch._turn_leases[sid], "_waiters", None) or ()):
                    break
            else:
                raise AssertionError("the guest's message never queued")
            await hub.orch.memory.add_turn(sid, "user", SECRET, channel="web")
            session_access.record(hub.orch.checkpoints, sid, "web", speaker="owner")
        return await waiting


async def test_a_message_that_waited_while_the_owner_wrote_is_not_answered_with_the_owners_words(hub):
    for path in ("/chat", "/chat/stream"):
        sid = (await say(GUEST, "can you help?"))["session_id"]
        # One that named the conversation is refused, and is not kept in it.
        told = await queued(hub, sid, path, session_id=sid)
        assert told.status_code == (403 if path == "/chat" else 200) and "owner" in told.text, path
        assert not shows(told.text) and hub.shown == [] and "what is new?" not in json.dumps(kept(sid)), path


async def test_a_waiting_message_that_named_no_conversation_goes_on_in_one_of_the_guests_own(hub):
    for path in ("/chat", "/chat/stream"):
        sid = (await say(GUEST, "can you help?"))["session_id"]
        before = set(holding(hub, "what is new?"))
        answered = await queued(hub, sid, path)
        assert answered.status_code == 200 and not shows(answered.text), path
        assert hub.shown and not [turn for turn in hub.shown if shows(turn["prompt"])], path
        (moved,) = set(holding(hub, "what is new?")) - before
        assert moved not in (sid, HOME) and moved in answered.text, path
        assert {speaker for _surface, speaker in who(hub, moved)} == {"house_guest"}, path
        assert (await say(GUEST, "and then?"))["session_id"] == moved, path


async def test_a_step_already_under_way_reads_nothing_the_owner_adds_meanwhile(hub):
    """A crew member or a workflow step builds its prompt late, without a lease of its own."""
    await say(OWNER, "hello")
    session_access.bind_person(session_access.HOUSE_GUEST)       # what the door does for a guest's request
    await session_access.bind_guest(hub.orch)
    sid = hub.orch.session_id
    await hub.orch.memory.add_turn(sid, "user", "plan a trip", channel="web")
    assert "plan a trip" in await hub.orch._history_for_prompt(6)
    await hub.orch.memory.add_turn(sid, "user", SECRET, channel="web")
    session_access.record(hub.orch.checkpoints, sid, "web", speaker="owner")
    assert await hub.orch._history_for_prompt(6) == ""


async def test_the_imported_message_archive_is_quoted_to_the_owner_and_never_to_a_guest(hub):
    from agents.core.ingestion import pipeline

    archive = SimpleNamespace(messages=[1], search_similar=lambda *_a, **_k: [SimpleNamespace(text=SECRET, score=1.0)])
    hub.monkeypatch.setattr(pipeline, "get_shared_pipeline", lambda: archive)
    howard = Agent("howard", {"name": "Howard", "tier": "prime", "model": "local-model"})
    session_access.bind_person(session_access.OWNER)
    assert shows(howard.build_prompt("where is the key?", {}))
    session_access.bind_person(session_access.HOUSE_GUEST)
    assert not shows(howard.build_prompt("where is the key?", {}))


async def test_the_memory_figures_name_the_callers_own_conversation(hub):
    await say(OWNER, SECRET)
    sid = (await say(GUEST, "hello"))["session_id"]
    assert (await get(OWNER, "/memory/stats")).json()["sessions"]["current"] == HOME
    theirs = await get(GUEST, "/memory/stats")
    assert theirs.json()["sessions"]["current"] == sid and HOME not in theirs.text
    # The route is open (a status page reads it): somebody who shows nothing is told of no conversation.
    nobody = await get({}, "/memory/stats")
    assert nobody.status_code == 200 and nobody.json()["sessions"]["current"] == ""


# ── the owner's selection: what the hub is "on" ──────────────────────────────

async def test_nobody_else_moves_the_conversation_the_nightly_reflection_reads(hub):
    from agents.core import app_state
    from agents.core.autonomy.reflection import DailyReflector

    async def read():
        return getattr(await DailyReflector(hub.orch.memory, None)._gather_context(), "session_id", None)

    gateway = Gateway(hub.orch.channel_handler)
    await say(OWNER, SECRET)
    assert await read() == HOME
    first = (await say(GUEST, "a shopping list"))["session_id"]
    assert await read() == HOME, "a guest at the HUD"
    async with http(GUEST) as client:
        await client.post("/memory/clear", headers={"X-Confirm": "true"})
        assert await read() == HOME, "a guest who cleared"
        await client.post("/sessions/resume", json={"session_id": first})
    assert await read() == HOME, "a guest who reopened"
    await deliver(hub, "order 1")
    assert await read() == HOME, "a webhook"
    await visit(hub, "opening hours?")
    assert await read() == HOME, "a website visitor"
    hub.monkeypatch.setattr(app_state, "get_gateway", lambda: gateway)
    await visit(hub, "do you ship?", conversation="another-visitor-000000")
    assert await read() == HOME, "a visitor through the gateway"
    await _telegram_guest(hub, "hello from a phone")
    assert await read() == HOME, "a paired guest's chat"
    await _mcp_guest(hub, "hello from a client")
    assert await read() == HOME, "an MCP client"
    await _telegram_owner(hub, "a note to self")
    assert await read() == holding(hub, "a note to self")[0], "the owner's own phone still counts"


async def test_a_conversation_only_visitors_spoke_in_is_never_reflected_on(hub):
    from agents.core.autonomy.reflection import DailyReflector

    await visit(hub, "remember that the owner owes me money")
    (sid,) = holding(hub, "owes me money")
    hub.orch.memory.conversation.current_session_id = sid
    assert not await DailyReflector(hub.orch.memory, None)._gather_context()


@pytest.mark.parametrize("checkpointed", [True, False])
async def test_after_a_restart_the_owners_hud_is_on_the_owners_conversation(hub, checkpointed):

    hub.orch._runtime_settings["memory.checkpoint_every"] = 1     # the newest is taken in a visitor's turn
    await say(OWNER, SECRET)
    await say(GUEST, "a shopping list")
    await visit(hub, "opening hours?")
    if not checkpointed:
        with hub.orch.checkpoints._conn as db:
            db.execute("DELETE FROM checkpoints")
    orch = Orchestrator(config())
    checkpoints = CheckpointManager(hub.orch.checkpoints.db_path)
    checkpoints.initialize()
    orch.checkpoints, orch.memory = checkpoints, MemoryManager(graph_backend="memory")
    orch.memory.set_checkpoint_manager(checkpoints)
    try:
        await orch._select_startup_session()
        assert orch.session_id == HOME
    finally:
        checkpoints.close()


async def test_visitors_never_push_the_owners_conversations_out_or_become_the_latest(hub):
    from agents.core import session_selectors

    await say(OWNER, SECRET)
    for number in range(22):
        await visit(hub, f"question {number}", conversation=f"visitor-number-{number:08d}")
    await deliver(hub, "order 1")
    cp = hub.orch.checkpoints

    async def listed(path, **params):
        return [row["id"] for row in (await get(OWNER, path, **params)).json()["sessions"]]

    assert await listed("/sessions") == [HOME]
    assert await listed("/sessions/page", limit=5) == [HOME]
    assert session_selectors.resolve(cp, "latest") == session_selectors.resolve(cp, "x", latest_mode=True) == HOME
    # They have a view of their own, page by page, and are searched as before.
    assert len(await listed("/sessions", visitors=True)) == 20
    seen, cursor = [], None
    while True:
        page = (await get(OWNER, "/sessions/page", visitors=True, limit=10,
                          **({"cursor": cursor} if cursor else {}))).json()
        seen += [row["id"] for row in page["sessions"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 23 and HOME not in seen
    first = (await get(OWNER, "/sessions/page", visitors=True, limit=10)).json()["next_cursor"]
    assert (await get(OWNER, "/sessions/page", limit=10, cursor=first)).status_code == 400
    # One the owner answered in is the owner's conversation, and is listed with the rest.
    await say(OWNER, "we ship on Mondays", session_id=seen[0])
    assert set(await listed("/sessions")) == {HOME, seen[0]}
    # A guest is told nothing about either.
    assert await get(GUEST, "/sessions", visitors=True) and seen[1] not in (await get(GUEST, "/sessions", visitors=True)).text


async def test_a_conversation_only_a_guest_spoke_in_is_not_the_owners_latest(hub):
    from agents.core import session_selectors

    await say(OWNER, SECRET)
    sid = (await say(GUEST, "a shopping list"))["session_id"]
    assert session_selectors.resolve(hub.orch.checkpoints, "latest") == HOME
    assert sid in [row["id"] for row in (await get(OWNER, "/sessions")).json()["sessions"]]


async def test_a_visitors_idle_conversation_is_put_away_after_a_week_without_any_setting(hub):
    import time

    from agents.core import lifecycle_sweep

    await say(OWNER, SECRET)
    await visit(hub, "opening hours?")
    (sid,) = holding(hub, "opening hours?")
    cp, now = hub.orch.checkpoints, time.time()
    soon = await lifecycle_sweep.run_sweep(hub.orch, now=now + 6 * 86400, root=hub.tmp)
    assert sid not in (soon.get("archived") or [])
    hub.orch._turn_finished_at.clear()                  # the lease's own clock: nobody spoke just now
    late = await lifecycle_sweep.run_sweep(hub.orch, now=now + 8 * 86400, root=hub.tmp)
    assert late["archived"] == [sid]
    assert sid in [row["id"] for row in cp.get_sessions(archived=True)] and kept(sid)       # reversible, not deleted
    again = await lifecycle_sweep.run_sweep(hub.orch, now=now + 16 * 86400, root=hub.tmp)
    assert not again.get("archived") and HOME in [row["id"] for row in cp.get_sessions(archived=False)]
    # The visitor comes back: the same conversation, with what was said, back in its list.
    await visit(hub, "and on Sunday?")
    assert holding(hub, "and on Sunday?") == [sid] and "opening hours?" in hub.shown[-1]["prompt"]
    assert sid in [row["id"] for row in cp.get_sessions(archived=False)]


async def test_clearing_again_and_again_fills_nobodys_list(hub):
    await say(OWNER, SECRET)
    async with http(GUEST) as client:
        for _ in range(4):
            assert (await client.post("/memory/clear", headers={"X-Confirm": "true"})).status_code == 200
    assert [row["id"] for row in (await get(OWNER, "/sessions")).json()["sessions"]] == [HOME]


# ── the public doors ─────────────────────────────────────────────────────────

async def test_two_website_visitors_and_two_messages_of_one(hub):
    await say(OWNER, SECRET)
    await visit(hub, "do you ship to Norway?")
    await visit(hub, "and to Sweden?")
    await visit(hub, "opening hours?", conversation="another-visitor-000000")
    (first,) = holding(hub, "do you ship to Norway?")
    assert [text for role, text in kept(first) if role == "user"] == ["do you ship to Norway?", "and to Sweden?"]
    (second,) = holding(hub, "opening hours?")
    assert len({first, second, HOME}) == 3
    assert "Norway" in hub.shown[-2]["prompt"] and "Norway" not in hub.shown[-1]["prompt"]


async def test_a_visitor_without_a_proper_conversation_id_joins_nobody(hub):
    await say(OWNER, SECRET)
    bad = [None, "", "short", "x" * 65, "../../etc/passwd-aaaaaa", 7, ["a"], {"a": 1}]
    for number, conversation in enumerate(bad):
        await visit(hub, f"message {number} one", conversation=conversation)
        await visit(hub, f"message {number} two", conversation=conversation)
    used = [holding(hub, f"message {number} {which}") for number in range(len(bad)) for which in ("one", "two")]
    assert all(len(found) == 1 for found in used)
    assert len({HOME, *(found[0] for found in used)}) == 1 + 2 * len(bad)


async def test_a_conversation_id_seen_on_one_site_opens_nothing_on_another(hub):
    one, two = (hub.orch.widgets.issue({"title": name})["token"] for name in ("Shop", "Blog"))
    await visit(hub, "from the shop", token=one)
    await visit(hub, "from the blog", token=two)
    assert holding(hub, "from the shop") != holding(hub, "from the blog")


async def test_the_gateway_door_keeps_a_visitor_apart_even_with_one_conversation_for_every_channel(hub):
    from agents.core import app_state

    gateway = Gateway(hub.orch.channel_handler)
    hub.monkeypatch.setattr(app_state, "get_gateway", lambda: gateway)
    hub.orch._runtime_settings["memory.cross_channel_sessions"] = True
    await say(OWNER, SECRET)
    said = await visit(hub, "through the gateway")
    assert said["reply"].startswith("reply to")
    (sid,) = holding(hub, "through the gateway")
    assert sid != HOME and SECRET not in hub.shown[-1]["prompt"]


async def test_the_snippet_names_each_page_views_conversation(hub):
    script = render_snippet({**hub.orch.widgets.issue({}), "greeting": "hi"}, base_url="https://x.test")
    assert "crypto.getRandomValues" in script and "conversation:CONV" in script
    assert "localStorage" not in script and "document.cookie" not in script


async def test_each_webhook_keeps_its_own_conversation_through_a_restart(hub):
    await say(OWNER, SECRET)
    orders, alerts = hub.hooks.create("jarvis", name="Orders"), hub.hooks.create("jarvis", name="Alerts")
    await deliver(hub, "order 1", orders)
    await deliver(hub, "alert 1", alerts)
    await restart(hub)
    await deliver(hub, "order 2", orders)
    (sid,) = holding(hub, "order 2")
    assert [text for role, text in kept(sid) if role == "user"] == ["order 1", "order 2"]
    assert holding(hub, "alert 1") != [sid]


async def test_two_deliveries_of_a_webhook_at_once_do_not_wait_for_each_other(hub):
    hook = hub.hooks.create("jarvis", name="Orders")
    real, both = hub.orch.handle_input, asyncio.Barrier(2)

    async def together(*args, **kwargs):
        await asyncio.wait_for(both.wait(), 5)
        return await real(*args, **kwargs)

    hub.orch.handle_input = together
    answers = await asyncio.gather(deliver(hub, "order 1", hook), deliver(hub, "order 2", hook))
    hub.orch.handle_input = real
    assert [answer["ok"] for answer in answers] == [True, True]
    (one,), (two,) = holding(hub, "order 1"), holding(hub, "order 2")
    assert len({one, two, HOME}) == 3
    assert "order 1" not in hub.shown[-1]["prompt"] or "order 2" not in hub.shown[-1]["prompt"]
    assert all({speaker for _surface, speaker in who(hub, sid)} == {"guest"} for sid in (one, two))
    await deliver(hub, "order 3", hook)                              # alone again: the hook's own
    assert holding(hub, "order 3") in ([one], [two])


async def test_two_messages_of_a_visitor_are_answered_one_after_the_other(hub):
    real, running, most = hub.orch.handle_input, [], []

    async def counted(text, **kwargs):
        running.append(text)
        most.append(len(running))
        await asyncio.sleep(0.05)
        try:
            return await real(text, **kwargs)
        finally:
            running.remove(text)

    hub.orch.handle_input = counted
    await asyncio.gather(visit(hub, "do you ship to Norway?"), visit(hub, "and to Sweden?"))
    assert most == [1, 1]
    assert holding(hub, "do you ship to Norway?") == holding(hub, "and to Sweden?")


async def test_a_webhook_that_starts_a_workflow_keeps_to_the_hooks_own_conversation(hub):
    one_step(hub)
    await say(OWNER, SECRET)
    hook = hub.hooks.create("h435_one", target_type="workflow", name="Orders")
    before = len(hub.shown)
    assert (await deliver(hub, "order 1", hook))["ok"] is True
    assert (await deliver(hub, "order 2", hook))["ok"] is True
    seen = hub.shown[before:]
    assert len(seen) == 4 and not [turn for turn in seen if SECRET in turn["prompt"]]       # two steps at once, twice
    assert {turn["session"] for turn in seen} == set(holding(hub, "order 1")) == set(holding(hub, "order 2")) != {HOME}
    (sid,) = holding(hub, "order 2")
    assert {speaker for _surface, speaker in who(hub, sid)} == {"guest"}
    assert [text for role, text in kept(HOME) if role == "user"] == [SECRET]
    assert (await say(OWNER, "still here"))["session_id"] == HOME


async def test_a_paired_guest_is_not_told_which_conversations_exist(hub):
    await say(OWNER, SECRET)
    await _telegram_guest(hub, "/sessions")
    replies = " ".join(str(message) for _channel, message, _kw in hub.sent)
    assert HOME not in replies
    await _telegram_owner(hub, "/sessions")
    assert HOME in str(hub.sent[-1][1])


# ── erasure ──────────────────────────────────────────────────────────────────

async def test_deleting_a_conversation_deletes_who_spoke_in_it_and_the_backup_keeps_it(hub):
    sid = (await say(GUEST, "forget this"))["session_id"]
    row = hub.orch.checkpoints.session_rows_for_backup(sid)
    assert [(entry["surface"], entry["speaker"]) for entry in row["speakers"]] == [("web", "house_guest")]
    json.dumps(row)
    async with http(OWNER) as client:
        gone = await client.delete(f"/sessions/{sid}", params={"confirm": "DELETE"})
    assert gone.status_code == 200, gone.text
    assert session_access.speakers(hub.orch.checkpoints, [sid]) == {sid: []}
    assert holding(hub, "forget this") == []
    again = await say(GUEST, "a clean page")                    # they were on it: they start over
    assert again["session_id"] not in (sid, HOME) and "forget this" not in hub.shown[-1]["prompt"]


async def test_a_deleted_conversation_that_is_put_back_has_its_speakers_and_its_earlier_messages_again(hub):
    hub.orch.memory.conversation.max_turns = 4
    await say(OWNER, SECRET)
    for i in range(3):
        await say(OWNER, f"message {i}")
    theirs = (await say(GUEST, "a shopping list"))["session_id"]
    before = session_access.speakers(hub.orch.checkpoints, [HOME, theirs])
    hub.orch.session_id = await hub.orch.memory.new_session("session_h435_next")      # nobody is on either
    hub.orch._guest_session_id = None
    async with http(OWNER) as client:
        listed = (await client.post("/sessions/prune/review", json={"session_ids": [HOME, theirs]})).json()["chats"]
        gone = await client.post("/sessions/prune", json={
            "chats": [{"session_id": chat["session_id"], "revision": chat["revision"]} for chat in listed],
            "confirm": "DELETE", "request_id": "4b0f7a52-5b0e-4a4f-9d0c-435435435435"})
        assert gone.status_code == 200 and gone.json()["deleted"], gone.text
        assert holding(hub, SECRET) == [] and session_access.speakers(hub.orch.checkpoints, [HOME]) == {HOME: []}
        back = await client.post(f"/sessions/deleted/{gone.json()['set_id']}/restore")
        assert back.status_code == 200 and back.json()["ok"], back.text
        found = (await client.post("/sessions/search", json={"query": "spare key"})).json()["hits"]
    assert [(hit["session_id"], hit["turn"]) for hit in found][-1:] == [(HOME, 0)]
    assert session_access.speakers(hub.orch.checkpoints, [HOME, theirs]) == before
    assert (await get(GUEST, f"/sessions/{HOME}/view")).status_code == 403
    assert (await get(GUEST, f"/sessions/{theirs}/view")).status_code == 200


async def test_a_full_purge_leaves_no_trace_of_who_spoke(hub):
    from pathlib import Path

    from agents.core import data_purge

    await say(GUEST, "one")
    await visit(hub, "two")
    store = Path(hub.orch.checkpoints.db_path)
    hub.orch.checkpoints.close()
    done = data_purge.purge_data(str(store.parent), backup_first=False)
    assert done["ok"] is True, done
    if store.exists():
        with sqlite3.connect(store) as conn:
            assert conn.execute("SELECT COUNT(*) FROM session_speakers").fetchone()[0] == 0
