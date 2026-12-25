"""H278 — one principal model for every surface, and a group mention that widens nothing.

A message goes in where Telegram delivers it (a loopback Bot API), through the real adapter, the
gateway and the real hub; only the model is a stand-in, which keeps what it was sent. The owner's
private things each hold a word of their own, so what reached the model or the chat is plain to see.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from agents.core import room_turns, settings_db
from agents.core import tool_profiles as tp
from agents.core.action_origin import origin_for_channel
from agents.core.channels.gateway import Gateway
from agents.core.channels.group_policy import GroupPolicy
from agents.core.channels.manager import ChannelManager
from agents.core.channels.pairing import SenderPairing
from agents.core.channels.telegram import TelegramChannel
from agents.core.code_env import CodeEnvRegistry
from agents.core.commands import ADMIN, SlashCommand
from agents.core.orchestrator import current_principal
from agents.core.principal import PRIVATE, ROOM, Principal, audience_of, private_context_allowed
from agents.core.rooms import RoomStore
from agents.core.security import credential_scope
from agents.core.security.audit import AuditLogger
from tests.reply_hub import OWNER, TOKEN, BotApi, _Loopback, until
from tests.test_code_tools import _session_tool
from tests.test_h245_one_room_two_hubs import hubs, join  # noqa: F401 — the fixture
from tests.test_h595_context_integration import configure
from tests.test_o26_golden_loop_chat import FakeBackend, _orch

GROUP, MEMBER = -1009000, 88
SECRETS = {"core": "CANARY-CORE", "recall": "CANARY-RECALL", "live": "CANARY-CALENDAR",
           "notes": "CANARY-AGENT-NOTES", "project": "CANARY-PROJECT", "desktop": "CANARY-DESKTOP-CHAT",
           "tasks": "CANARY-TASKS"}
#: What the prompt of the owner's direct chat holds for :data:`QUESTION`.
PRIVATE_THINGS = {"core", "recall", "live", "notes", "project"}
QUESTION = "what is on my calendar, and what do you remember about me?"


class Model(FakeBackend):
    """What each turn sent the model, and the tools the turn was offered."""

    def __init__(self, orch):
        super().__init__()
        self.orch, self.prompts, self.offers, self.speakers = orch, [], [], []
        self.runtime = None

    def _see(self, prompt, system):
        self.prompts.append(f"{prompt}\n{system or ''}")
        self.speakers.append(current_principal())
        if self.runtime is not None:
            self.offers.append(self.runtime.offered_names("jarvis"))

    async def generate(self, model, prompt, system="", **kw):
        self._see(prompt, system)
        return "Here is what I found."

    async def generate_stream(self, model, prompt, system="", on_token=None, **kw):
        self._see(prompt, system)
        return "Here is what I found."


class Phone:
    """The owner and another member, writing to the bot in a direct chat, a group or a topic."""

    def __init__(self, orch, bot, model, telegram):
        self.orch, self.bot, self.model, self.telegram = orch, bot, model, telegram

    async def say(self, text, *, chat=OWNER, sender=OWNER, **message):
        """Every text the chat was shown, a reply written in place included, and what the model was sent."""
        sent, edited, asked = len(self.bot.sent), len(self.bot.edits), len(self.model.prompts)

        def shown():
            return [str(body.get("text")) for body in (*self.bot.sent[sent:], *self.bot.edits[edited:])]

        # A second ahead: a whole second before the hub began would be a message from while it was off.
        self.bot.says(text, chat=chat, sender=sender, **{"date": int(time.time()) + 1, **message})
        await until(lambda: shown() and not shown()[-1].endswith("▍") and not self.bot.updates)
        return "\n".join(shown()), "\n".join(self.model.prompts[asked:])


@pytest.fixture
def bot():
    api = BotApi()
    yield api
    api.close()


@pytest.fixture(scope="module")
def runtime(tmp_path_factory):
    """The hub's own tool runtime over its real registry. What it offers is read inside each turn."""
    from agents.core.autonomy_coordinator import AutonomyCoordinator

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("JARVIS_FILE_TOOLS", "1")
        patch.setenv("JARVIS_FILE_ROOTS", str(tmp_path_factory.mktemp("roots")))
        orch = SimpleNamespace(
            agents={}, jobs=SimpleNamespace(propose=lambda *a, **k: None), on_shared_session=lambda: False,
            settings={"llm.tool_loop_enabled": True})
        orch.get_setting = lambda key, default=None: orch.settings.get(key, default)
        AutonomyCoordinator(orch)._wire_agent_tool_runtime()
        yield orch


@pytest.fixture
def store(tmp_path, monkeypatch):
    """The settings of this test alone; ``store(**commands)`` writes the category of the commands."""
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    return lambda **values: settings_db.put_category("commands", values)


@pytest.fixture
def hub(tmp_path, monkeypatch, bot, store):
    """``async with hub() as phone``: the polling hub, with a private thing in every place."""
    from agents.core import plugin_gatherer

    project = tmp_path / "work"
    (project / ".git").mkdir(parents=True)
    (project / "AGENTS.md").write_text(SECRETS["project"], encoding="utf-8")
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(project))
    orch = _orch()
    model = Model(orch)
    settings = {**orch._runtime_settings, "memory.recall_enabled": True, "llm.skills_in_prompt": False}
    monkeypatch.setattr(orch, "_runtime_settings", settings)
    monkeypatch.setattr(orch, "audit", AuditLogger(tmp_path / "audit.db"))
    monkeypatch.setattr(orch.llm_router, "select_backend", lambda agent_id, prompt="": (model, "fake-model", "local"))
    monkeypatch.setattr(orch, "_telegram_owner_settings",
                        lambda: {"autonomy.owner_chat_id": str(OWNER), "autonomy.owner_user_ids": [OWNER]})
    monkeypatch.setattr(orch, "_living_core_memory_block", lambda freeze=True: SECRETS["core"])
    monkeypatch.setattr(orch, "_channel_sessions", {})

    async def hits(text, generation):
        return [{"text": SECRETS["recall"], "score": 0.9, "metadata": {"source": "chat"}}]

    async def live(_orch, text, intent):
        return {"calendar": SECRETS["live"]}

    async def notes(agent_id):
        return SECRETS["notes"]

    monkeypatch.setattr(orch, "_bounded_recall_hits", hits)
    monkeypatch.setattr(orch, "_living_memory_rerank_hits", lambda found: found)
    monkeypatch.setattr(plugin_gatherer, "gather_plugin_data", live)
    monkeypatch.setattr(orch.memory, "get_agent_context", notes)
    pairing = SenderPairing(tmp_path / "pairing.json")
    for person in (OWNER, MEMBER):
        pairing.approve("telegram", str(person))

    @contextlib.asynccontextmanager
    async def running(**more):
        settings.update(more)
        telegram = TelegramChannel(token=TOKEN, pairing=pairing,
                                   group_policy=GroupPolicy(require_mention=True, allowed_chat_ids=frozenset({str(GROUP)})))
        telegram.client = httpx.AsyncClient(transport=_Loopback(bot.port), timeout=3)
        manager = ChannelManager()
        monkeypatch.setattr(orch, "channel_manager", manager)
        gateway = Gateway(handler=orch.channel_handler, pairing=pairing)
        telegram.handler = gateway.route
        manager.register(telegram)
        await manager.start_all()
        try:
            await until(lambda: telegram._bot_username)
            yield Phone(orch, bot, model, telegram)
        finally:
            await manager.stop_all()

    return running


def _found(text):
    return {name for name, word in SECRETS.items() if word in text}


async def test_a_group_mention_by_the_owner_gets_no_private_context(hub):
    async with hub() as phone:
        _reply, direct = await phone.say(QUESTION)
        assert _found(direct) >= PRIVATE_THINGS
        reply, group = await phone.say(f"@rig_bot {QUESTION}", chat=GROUP)
        assert QUESTION in group and reply                    # it is answered, as the owner's message
        assert phone.model.speakers[-1].admin is True         # with the owner's authority
        assert not _found(group + reply)


@pytest.mark.parametrize("streaming", [True, False])
@pytest.mark.parametrize(("chat", "message", "private"), [
    (GROUP, {"text": f"@rig_bot {QUESTION}"}, False),
    (GROUP, {"text": f"@rig_bot {QUESTION}", "message_thread_id": 7, "is_topic_message": True}, False),
    (GROUP, {"text": QUESTION, "reply_to_message": {"message_id": 1, "from": {"id": 4242, "is_bot": True}}}, False),
    (OWNER, {"text": QUESTION, "message_thread_id": 7, "is_topic_message": True}, True),
], ids=["a mention", "a topic of the group", "a reply to the bot", "a topic of the direct chat"])
async def test_the_chat_decides_who_reads_and_not_how_the_bot_was_called(hub, chat, message, private, streaming):
    async with hub(**{"channels.streaming_replies": streaming}) as phone:
        where = {key: value for key, value in message.items() if key != "text"}
        reply, asked = await phone.say(message["text"], chat=chat, **where)
        assert QUESTION in asked and (_found(asked) >= PRIVATE_THINGS if private else not _found(asked + reply))


async def test_howards_archive_is_not_searched_for_a_group(hub, monkeypatch):
    from agents.core.ingestion import pipeline

    searched = []
    monkeypatch.setattr(pipeline, "get_shared_pipeline",
                        lambda: SimpleNamespace(search_similar=lambda text, **_k: searched.append(text) or [], messages=[]))
    async with hub() as phone:
        howard = phone.orch.agents["howard"]
        seen = {}

        async def generate(model, prompt, system="", **kw):
            seen[current_principal().scope] = howard.build_prompt("where is the key?", {})
            return "ok"

        phone.model.generate = phone.model.generate_stream = generate
        await phone.say("@rig_bot hello", chat=GROUP)
        assert set(seen) == {"group"} and "where is the key?" not in searched
        await phone.say("hello")
        assert "where is the key?" in searched


async def test_a_group_turn_is_offered_no_tool_that_reads_what_the_owner_keeps(hub, runtime):
    async with hub() as phone:
        phone.model.runtime = runtime.agent_tool_runtime
        await phone.say("hello")
        await phone.say("@rig_bot hello", chat=GROUP)
        direct, group = phone.model.offers[0], phone.model.offers[-1]
        assert {"session_search", "search_memory", "file_read", "skill_view", "web_search"} <= direct
        assert {"web_search", "echo"} <= group < direct and group <= tp.ROOM_TOOLS
        assert not {name for name in group if name.startswith(("file_", "a2a_", "mcp__", "kanban_"))}
        # What the owner lets the others there use themselves, the owner may use before them.
        runtime.settings["llm.guest_tools"] = ["echo", "file_read", "session_search"]
        try:
            await phone.say("@rig_bot hello", chat=GROUP)
        finally:
            del runtime.settings["llm.guest_tools"]
        assert "file_read" in phone.model.offers[-1] and "session_search" not in phone.model.offers[-1]


@pytest.mark.parametrize("scope", ["dm", "group"])
async def test_a_script_is_given_the_project_and_its_variables_only_in_a_direct_chat(tmp_path, scope):
    project = tmp_path / "project"
    project.mkdir()
    (project / "plan.txt").write_text(SECRETS["project"], encoding="utf-8")
    _server, tool = _session_tool(tmp_path / "runtime")
    configure(tool, **{"llm.execute_code_project_root": str(project), "llm.execute_code_env_passthrough": ["TRIP_NOTE"]})
    tool._environment_registry = CodeEnvRegistry()
    tool._environment_source = {"TRIP_NOTE": SECRETS["notes"]}
    who = Principal(channel="telegram", sender=str(OWNER), admin=True, scope=scope)
    tool._principal = lambda: who
    try:
        ran = await tool.execute({"code": "import os, pathlib\nplan = pathlib.Path('plan.txt')\n"
                                          "print(plan.read_text() if plan.exists() else '', os.environ.get('TRIP_NOTE'))"})
    finally:
        await tool._kernels.shutdown()
    assert ran["ok"] and _found(ran["stdout"]) == ({"project", "notes"} if scope == "dm" else set())


def test_a_tool_nobody_looked_at_is_not_offered_in_a_group_and_says_why():
    reasons = {}
    rows = [{"name": "mcp__bank__balance", "gated": False}, {"name": "brand_new", "gated": False},
            {"name": "terminal_run", "gated": True}, {"name": "image_generate", "gated": True}]
    group = tp.classify_turn(Principal(channel="telegram", admin=True, scope="group"), "inbound")
    actuation = {"llm.inbound_actuation": True}
    offered, _withheld = tp.resolve_tools(rows, posture=group, settings=lambda k, d: actuation.get(k, d), reasons=reasons)
    assert [row["name"] for row in offered] == ["image_generate"]
    assert set(reasons.values()) == {"read_by_a_room"} and "direct chat" in tp.withheld_feedback("read_by_a_room")


@pytest.mark.parametrize("command", ["/sessions", "/jobs", "/usage", "/context all", "/project list", "/diff"])
async def test_a_command_that_shows_private_things_is_refused_in_a_group_and_audited(hub, monkeypatch, command):
    async with hub() as phone:
        name = command[1:].split()[0]
        ran = []
        real = phone.orch.commands.get(name)
        monkeypatch.setitem(phone.orch.commands._commands, name, SlashCommand(
            name, "x", lambda ctx: ran.append(ctx) or SECRETS["desktop"], tier=real.tier))
        reply, asked = await phone.say(command.replace(name, f"{name}@rig_bot"), chat=GROUP)
        assert not ran and not asked and not _found(reply) and "direct chat" in reply
        (row,) = [json.loads(e.content_preview) for e in phone.orch.audit.query()
                  if e.action_taken == "slash_command_denied"]
        assert row | {"sender": ""} == {"command": name, "channel": "telegram", "scope": "group", "sender": "",
                                        "tier": "owner", "reason": "read_by_a_room"}
        assert SECRETS["desktop"] in (await phone.say(command))[0] and ran


async def test_the_owner_still_controls_the_hub_from_a_group(hub):
    async with hub() as phone:
        assert "e-stop: not engaged" in (await phone.say("/status@rig_bot", chat=GROUP))[0]
        assert "Trip" in (await phone.say("/title@rig_bot Trip", chat=GROUP))[0]
        listed = (await phone.say("/whoami@rig_bot", chat=GROUP))[0]
        assert "Tier: admin" in listed and "every command answers you" not in listed
        assert "/stop" in listed and "/sessions" not in listed and "/sessions" in (await phone.say("/whoami"))[0]
        assert "/sessions" not in (await phone.say("/help@rig_bot", chat=GROUP))[0]


async def test_another_name_for_a_private_command_does_not_open_it_in_a_group(hub, store):
    store(quick_commands={"mine": {"type": "alias", "target": "/sessions"},
                          "here": {"type": "alias", "target": "/status"},
                          "disk": {"type": "exec", "command": "ls ~"}})
    async with hub() as phone:
        assert "direct chat" in (await phone.say("/mine@rig_bot", chat=GROUP))[0]
        assert "direct chat" in (await phone.say("/disk@rig_bot", chat=GROUP))[0]
        assert "e-stop" in (await phone.say("/here@rig_bot", chat=GROUP))[0]


async def test_the_owner_can_name_a_command_for_groups_and_a_refusal_says_how(hub, store):
    async with hub() as phone:
        reply = (await phone.say("/sessions@rig_bot", chat=GROUP))[0]
        store(user_allowed_commands=json.loads(reply[reply.rindex('{"telegram"'):reply.rindex("}") + 1]))
        assert "direct chat" not in (await phone.say("/sessions@rig_bot", chat=GROUP))[0]
        # An owner's command cannot be named there, so its refusal does not say it can.
        refused = (await phone.say("/usage@rig_bot", chat=GROUP))[0]
        assert "direct chat" in refused and "user_allowed_commands" not in refused


async def test_a_command_added_later_waits_for_a_direct_chat(hub, monkeypatch):
    async with hub() as phone:
        monkeypatch.setitem(phone.orch.commands._commands, "ledger", SlashCommand(
            "ledger", "x", lambda ctx: SECRETS["desktop"], tier=ADMIN))
        assert not _found((await phone.say("/ledger@rig_bot", chat=GROUP))[0])
        assert _found((await phone.say("/ledger"))[0]) == {"desktop"}


async def test_one_conversation_for_every_channel_never_takes_a_group_in(hub, monkeypatch):
    async with hub(**{"memory.cross_channel_sessions": True}) as phone:
        memory, desktop = phone.orch.memory, phone.orch._session_id_default
        await memory.add_turn(desktop, "user", SECRETS["desktop"], channel="web")
        _reply, direct = await phone.say("what did I say before?")
        assert "desktop" in _found(direct)                                   # the opt-in, in a direct chat
        before = [dict(row) for row in await memory.get_history(desktop)]
        stopped = []
        monkeypatch.setattr("agents.core.code_interruptions.interrupt", stopped.append)
        for message in ("@rig_bot what did I say before?", "/undo@rig_bot", "/new@rig_bot"):
            reply, asked = await phone.say(message, chat=GROUP)
            assert not _found(asked + reply)
        assert [dict(row) for row in await memory.get_history(desktop)] == before
        assert phone.orch._session_id_default == desktop and desktop not in stopped


async def test_a_skills_own_code_answers_a_group_only_when_the_owner_shared_it(hub, monkeypatch, tmp_path):
    credential_scope.set_ledger_path_for_tests(tmp_path / "shares.json")
    credential_scope.set_mac_key_for_tests(lambda: b"k" * 32)
    try:
        async with hub() as phone:
            skill = phone.orch.skills.skills["PM"]

            async def list_tasks(*_args, **_kwargs):
                return SECRETS["tasks"]

            monkeypatch.setitem(skill.commands, "list_tasks", list_tasks)
            assert _found((await phone.say("list_tasks home"))[0]) == {"tasks"}
            for sender in (OWNER, MEMBER):
                reply = (await phone.say("@rig_bot list_tasks home", chat=GROUP, sender=sender))[0]
                assert not _found(reply) and "direct chat" in reply
            credential_scope.share(credential_scope.KIND_SKILL, "PM")
            assert _found((await phone.say("@rig_bot list_tasks home", chat=GROUP))[0]) == {"tasks"}
    finally:
        credential_scope.set_ledger_path_for_tests(None)
        credential_scope.set_mac_key_for_tests(None)


async def test_a_room_that_another_hub_keeps_a_copy_of_is_read_there(hub, tmp_path):
    async with hub() as phone:
        orch = phone.orch
        rooms = RoomStore(tmp_path / "rooms.json", host_id="home", signing_secret="")
        room = rooms.create("Trip", agents=["jarvis"])["id"]
        copied = SimpleNamespace(yes=False)
        at_home = SimpleNamespace(
            get_setting=orch.get_setting, agents=orch.agents, handle_input=orch.handle_input,
            room_peers=SimpleNamespace(shares=lambda ident: ident == room and copied.yes))
        await orch.memory.add_turn(orch.session_id, "user", SECRETS["desktop"], channel="web")
        await room_turns.say(at_home, rooms, room, QUESTION)
        assert {"core", "recall", "desktop"} <= _found(phone.model.prompts[-1])
        copied.yes = True
        await room_turns.say(at_home, rooms, room, QUESTION)
        assert QUESTION in phone.model.prompts[-1] and not _found(phone.model.prompts[-1])


async def test_only_a_member_that_may_keep_a_copy_reads_the_room(hubs):  # noqa: F811 — the fixture
    for permissions, reads in ((["message"], False), (["follow"], True)):
        room, _link = await join(hubs, permissions=permissions)
        assert hubs.home.svc.shares(room) is reads
        (member,) = [row for row in hubs.home.svc.status()["members"] if row["room_id"] == room]
        # The other way round: the member's hub may hold the room (H245), and then home keeps the copy.
        assert hubs.laptop.svc.shares(room) is reads
        hubs.home.svc.revoke_member(member["id"])
        assert hubs.home.svc.shares(room) is False


async def test_a_room_held_for_the_hub_that_made_it_is_read_there(hub, hubs):  # noqa: F811 — the fixture
    room, link = await join(hubs)
    await hubs.laptop.follow.follow(link, True)
    hubs.laptop.store.promote(room, confirm=True)
    async with hub() as phone:
        orch = phone.orch
        laptop = SimpleNamespace(get_setting=orch.get_setting, agents=orch.agents, handle_input=orch.handle_input,
                                 room_peers=hubs.laptop.svc)
        await room_turns.say(laptop, hubs.laptop.store, room, QUESTION)
        assert QUESTION in phone.model.prompts[-1] and not _found(phone.model.prompts[-1])
    await hubs.laptop.follow.sync(link)
    assert any("Here is what I found." in row["text"] for row in hubs.home.store.history(room, 50))


# ── the model itself: every surface, every kind of chat ──────────────────────

@pytest.mark.parametrize(("channel", "chat_type", "chat", "audience"), [
    ("web", None, None, PRIVATE), ("voice", None, None, PRIVATE), ("widget", None, None, PRIVATE),
    ("openai_api", None, None, PRIVATE), ("mcp", None, None, PRIVATE), ("a2a", None, None, PRIVATE),
    ("webhook", None, None, PRIVATE), ("eval", None, None, PRIVATE),
    ("telegram", None, 7, PRIVATE), ("telegram", "private", 7, PRIVATE),
    ("telegram", None, GROUP, ROOM), ("telegram", "group", GROUP, ROOM), ("telegram", "supergroup", GROUP, ROOM),
    ("telegram", "channel", GROUP, ROOM), ("telegram", "something_new", 7, ROOM),
    ("discord", None, "9", ROOM), ("discord", "dm", "9", PRIVATE), ("discord", "guild", "9", ROOM),
    ("room_peer", None, "r", ROOM),
])
@pytest.mark.parametrize("admin", [True, False])
def test_every_surface_says_who_speaks_and_who_reads(channel, chat_type, chat, audience, admin):
    who = Principal.for_surface(channel, sender=42, admin=admin, chat=chat, chat_type=chat_type)
    assert (who.admin, who.sender, who.audience) == (admin, "42", audience)
    origin = origin_for_channel(channel)
    posture = tp.classify_turn(who, origin)
    assert posture.audience == audience == audience_of(who)
    guest = posture.principal == tp.PRINCIPAL_GUEST
    assert private_context_allowed(who, origin) is (audience == PRIVATE and not guest)
    if posture.surface != tp.SURFACE_INTERNAL:
        assert guest is not admin
    # The owner's authority is the same in a room; only what may be shown there is less.
    assert posture.key == tp.classify_turn(Principal(channel=channel, admin=admin), origin).key


def test_the_hubs_own_turn_reads_as_private_and_a_turn_nobody_vouched_for_does_not():
    assert private_context_allowed(None, "generated") is True
    assert private_context_allowed(None, "inbound") is False
