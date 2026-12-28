"""H114 — the owner sets the personality, the skills and the verbosity of a channel, a chat or a topic,
sees what is in force in each and where it comes from, and the next message there runs with it.

One hub, booted once for the file, with its own wiring: a message reaches the bot over Telegram's API
or the page's ``/chat``, a change goes through ``PUT /api/admin/channels/profiles``. Only Telegram's side
of the wire and the model are stand-ins; what a test says about a prompt is what the model was given.
"""
from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from agents.core import session_runtime, settings_db
from agents.core.channels import telegram, turn_progress
from agents.core.channels.catalog import SHIPPED
from agents.core.channels.descriptor import ChannelDescriptor
from agents.core.channels.profile import derived
from agents.core.cognition import personality_presets
from agents.core.context_compressor import window_for
from agents.core.learning.review_policy import ReviewNotice
from agents.core.llm.tool_protocol import ToolCall, ToolTurn
from agents.core.memory.recall_admission import recall_status
from agents.core.operating_guidance import build_operating_guidance
from agents.core.skills import bundles, loader
from agents.core.turn_outcome import record_recall_status
from tests import telegram_hub
from tests.golden_harness import FakeBackend
from tests.telegram_hub import GUEST, OWNER

ADMIN = {"X-Admin-Token": "h114-owner"}
PATH = "/api/admin/channels/profiles"
SKILL = "release-notes"
STEPS = "Group the changes under Added, Fixed and Removed, newest first."
ANSWER = "It is done, and here is what I changed for you today."
CHAT, TOPIC = f"telegram:{OWNER}", f"telegram:{OWNER}:7"
CONCISE = personality_presets.BUILTIN_PRESETS["concise"]


class Model(FakeBackend):
    """Writes its answer in three pieces; with a *tool*, calls it first and waits for *seen*."""

    supports_tools = False
    tool = None

    async def generate_stream(self, model, prompt, system="", max_tokens=1024, temperature=0.7,
                              on_token=None, on_activity=None):
        self.calls.append({"prompt": prompt, "system": system})
        for piece in ("It is done, ", "and here is what I changed ", "for you today."):
            said = on_token(piece)
            if asyncio.iscoroutine(said):
                await said
            await asyncio.sleep(0.02)
        return ANSWER

    async def generate_tool_turn(self, model, messages, tools, **_kwargs):
        if messages[-1]["role"] == "tool":
            await asyncio.sleep(0.4)                       # a turn that goes on for a while
            return ToolTurn(content=ANSWER)
        return ToolTurn(tool_calls=(ToolCall(id="t1", name="todo", raw_arguments="{}", arguments={}),))


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    root = tmp_path_factory.mktemp("h114")
    folder = root / "skills" / SKILL
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {SKILL}\ndescription: Write release notes.\nversion: 1.0.0\n---\n# Release notes\n\n{STEPS}\n",
        encoding="utf-8")
    from agents import web  # before the variable: it keeps what it finds when it is loaded

    patch = pytest.MonkeyPatch()
    patch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    patch.setenv("JARVIS_ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    patch.setattr(loader, "_user_skills_dir", lambda: root / "skills")
    patch.setattr(telegram, "STREAM_EDIT_INTERVAL", 0.01)
    before = settings_db.get_value("llm", "tool_loop_enabled")
    settings_db.put_category("llm", {"tool_loop_enabled": True})
    try:
        with telegram_hub.booted(root) as api:
            api.model = Model()
            api.orch.llm_router._backend = api.model
            yield api
    finally:
        settings_db.put_category("llm", {"tool_loop_enabled": before, "channel_overrides": {}})
        patch.undo()


@pytest.fixture
def hub(booted):
    store(booted, "llm", channel_overrides={})
    booted.model.calls.clear()
    yield booted
    booted.model.supports_tools = False
    store(booted, "llm", channel_overrides={})
    store(booted, "skills", disabled=[], channel_disabled={})
    store(booted, "display", memory_notifications="on", platform_memory_notifications={})
    turn_progress.levels().set("telegram", OWNER, None)


def store(hub, category, **values):
    settings_db.put_category(category, values)
    hub.orch.load_runtime_settings()


def put(hub, place, status=200, **fields):
    got = hub.client.put(PATH, headers=ADMIN, json={"place": place, "fields": fields})
    assert got.status_code == status, got.text
    return got.json()


def shown(hub, **query):
    got = hub.client.get(PATH, headers=ADMIN, params=query)
    assert got.status_code == 200, got.text
    return {row["place"]: row for row in got.json()["places"]}


def write(hub, text="please do it", *, sender=OWNER, topic=None, **more):
    """One private message to the bot; every call the bot made until its answer stood whole."""
    where = {"message_thread_id": topic, "is_topic_message": True} if topic else {}

    def whole(calls):
        said = [f["text"] for m, f, _ in calls if m in ("sendMessage", "editMessageText")]
        return bool(said) and ANSWER in said[-1] and "▍" not in said[-1]
    return hub.send({"text": text, **where, **more}, whole, sender=sender)


def answered(calls):
    return [method for method, _f, _ in calls if method in ("sendMessage", "editMessageText")]


def prompt(hub):
    # The first answer of a conversation is followed by a request for its title.
    last = [call for call in hub.model.calls if "short titles" not in call["system"] + call["prompt"]][-1]
    return f"{last['system']}\n{last['prompt']}"


def test_what_is_set_for_a_channel_a_chat_and_a_topic_is_shown_with_its_source_and_each_message_runs_with_it(hub):
    before = shown(hub)
    assert list(before)[:3] == ["telegram", "web", "voice"]
    assert [before[c]["verbosity"]["value"] for c in SHIPPED] == ["normal", "normal", "quiet"]
    put(hub, "telegram", personality="concise")
    put(hub, CHAT, skills=[SKILL])
    put(hub, TOPIC, verbosity="quiet")

    rows = shown(hub)
    assert rows["telegram"]["personality"] == {"value": "concise", "from": "channel", "problem": ""}
    assert rows["telegram"]["skills"] == {"value": [], "from": "policy"}
    for place, level in ((CHAT, {"value": "normal", "from": "derived", "can_set": True}),
                         (TOPIC, {"value": "quiet", "from": "topic", "can_set": True})):
        assert (rows[place]["personality"]["value"], rows[place]["personality"]["from"]) == ("concise", "channel")
        assert rows[place]["skills"] == {"from": "chat",
                                         "value": [{"name": SKILL, "loaded": True, "why": "", "agents": []}]}
        assert rows[place]["verbosity"] == level
    assert rows[TOPIC]["own"] == {"verbosity": "quiet"} and rows[TOPIC]["shows"] == {
        "in_place": {"value": False, "from": "topic"}, "working": {"value": "off", "from": "topic"},
        "learning": {"value": "held", "from": "topic"}}
    assert rows["web"] == before["web"] and rows["voice"] == before["voice"]

    assert answered(write(hub)) == ["sendMessage", *["editMessageText"] * (len(answered(hub.calls[-9:])) - 1)]
    assert "SESSION PERSONALITY: concise" in prompt(hub) and CONCISE in prompt(hub) and STEPS in prompt(hub)
    assert answered(write(hub, topic=7)) == ["sendMessage"]                     # whole, and nothing before it
    assert CONCISE in prompt(hub) and STEPS in prompt(hub)
    write(hub, sender=GUEST)                                                    # another chat of the channel
    assert CONCISE in prompt(hub) and STEPS not in prompt(hub)
    assert hub.client.post("/chat", headers=ADMIN, json={"message": "please do it"}).status_code == 200
    assert CONCISE not in prompt(hub) and STEPS not in prompt(hub)


def test_the_page_and_the_voice_of_the_hub_run_with_what_is_set_for_them(hub, monkeypatch):
    from agents.core import chat_cloud_history

    put(hub, "web", personality="formal", skills=[SKILL])
    put(hub, "voice", personality="teacher", skills=[SKILL])
    for_a_cloud = []
    kept = chat_cloud_history.remember_current_inputs
    monkeypatch.setattr(chat_cloud_history, "remember_current_inputs",
                        lambda *args: (for_a_cloud.append(args[-1]), kept(*args)))
    for route in ("/chat", "/chat/stream"):
        hub.model.calls.clear()
        assert hub.client.post(route, headers=ADMIN, json={"message": "please do it"}).status_code == 200
        assert "SESSION PERSONALITY: formal" in prompt(hub) and STEPS in prompt(hub)
        assert STEPS in for_a_cloud[-1]                     # what a cloud model of the page is given of it
    hub.client.portal.call(hub.orch.handle_input, "please do it", "voice")
    assert "SESSION PERSONALITY: teacher" in prompt(hub) and prompt(hub).count(STEPS) == 1
    assert shown(hub)["voice"]["verbosity"] == {"value": "quiet", "from": "derived", "can_set": False}


def test_what_a_person_writes_or_a_guest_asks_changes_nothing_that_is_set(hub):
    put(hub, CHAT, personality="concise")
    before = settings_db.get_value("llm", "channel_overrides")
    write(hub, json.dumps({"place": CHAT, "fields": {"personality": "creative", "skills": [SKILL], "verbosity": "quiet"}}))
    write(hub, json.dumps({"telegram": {"personality": "creative", "skills": [SKILL]}}), sender=GUEST)
    assert "SESSION PERSONALITY: creative" not in prompt(hub) and STEPS not in prompt(hub)
    said = {"text": "/platform show telegram"}
    calls = hub.send(said, lambda c: "sendMessage" in telegram_hub.methods(c), sender=GUEST)
    assert "personality:" not in telegram_hub.words(calls)
    for headers, status in (({}, (401, 403)), ({**ADMIN, "Sec-Fetch-Site": "cross-site"}, (403,))):
        body = {"place": CHAT, "fields": {"personality": "creative"}}
        assert hub.client.put(PATH, headers=headers, json=body).status_code in status
    assert hub.client.get(PATH).status_code in (401, 403)
    assert settings_db.get_value("llm", "channel_overrides") == before == {CHAT: {"personality": "concise"}}


def test_a_conversations_own_personality_comes_first_and_is_what_the_chats_row_shows(hub):
    put(hub, "telegram", personality="concise")
    put(hub, CHAT, personality="none")                       # this chat has none, whatever its channel has
    assert shown(hub)[CHAT]["personality"] == {"value": None, "from": "chat", "problem": ""}
    write(hub)
    assert "SESSION PERSONALITY" not in prompt(hub)
    try:
        hub.send({"text": "/personality formal"}, lambda c: "formal" in telegram_hub.words(c))
        row = shown(hub)[CHAT]["personality"]
        assert (row["value"], row["from"]) == ("formal", "session")
        write(hub)
        assert "SESSION PERSONALITY: formal" in prompt(hub)
        calls = hub.send({"text": "/platform show telegram"}, lambda c: "verbosity" in telegram_hub.words(c))
        assert "personality: formal (chosen in the conversation)" in telegram_hub.words(calls)
        calls = hub.send({"text": "/personality default"}, lambda c: "sendMessage" in telegram_hub.methods(c))
        assert "set for this chat" in telegram_hub.words(calls)
    finally:
        hub.send({"text": "/personality default"}, lambda c: "sendMessage" in telegram_hub.methods(c))


def test_a_skill_that_may_not_be_read_there_is_named_with_the_reason_and_the_message_is_still_answered(hub):
    put(hub, "telegram", skills=[SKILL, "pm"])
    row = shown(hub)["telegram"]["skills"]["value"]
    assert row == [{"name": SKILL, "loaded": True, "why": "", "agents": []},
                   {"name": "PM", "loaded": True, "why": "", "agents": ["hephaestus"]}]
    store(hub, "skills", channel_disabled={"telegram": [SKILL]})
    rows = shown(hub)
    assert (rows["telegram"]["skills"]["value"][0]["loaded"], rows["telegram"]["skills"]["value"][0]["why"]) == (
        False, "switched off")
    notice = f"Not loaded, though set for this place: {SKILL} (switched off)."
    assert notice not in telegram_hub.words(write(hub, sender=GUEST))           # a guest is not told
    calls = write(hub)
    assert STEPS not in prompt(hub) and notice in telegram_hub.words(calls)
    assert notice not in telegram_hub.words(write(hub))                         # once in a conversation
    store(hub, "skills", channel_disabled={})
    write(hub, sender=GUEST)
    assert prompt(hub).count(STEPS) == 1                                         # set for all who write there


def test_a_skill_stands_in_the_prompt_once_also_when_a_message_loads_it_or_an_earlier_one_did(hub, monkeypatch):
    monkeypatch.setattr(hub.orch.skills.skills[SKILL], "owner_vouched", True)       # so that a load is carried on
    write(hub, f"/{SKILL} for this week")
    write(hub)
    assert prompt(hub).count(STEPS) == 1 and "SKILLS SET FOR THIS PLACE" not in prompt(hub)
    put(hub, "telegram", skills=[SKILL])
    write(hub)
    assert prompt(hub).count(STEPS) == 1 and "SKILLS SET FOR THIS PLACE" in prompt(hub)
    write(hub, f"/{SKILL} for this week")
    assert prompt(hub).count(STEPS) == 1


def test_a_skill_there_is_no_room_for_is_shown_as_not_read_and_the_turn_leaves_out_the_same_one(hub):
    def installed(name, words):
        folder = hub.root / "skills" / name
        folder.mkdir(exist_ok=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Long.\nversion: 1.0.0\n---\n"
                                         f"Start of {name}. {'word ' * words}\n", encoding="utf-8")
    room = bundles.load_budget(window_for(hub.orch._agent_default_model("jarvis", hub.orch.agents["jarvis"])))
    installed("longer", room // 8)
    installed("too-long", room // 8)
    hub.client.portal.call(hub.orch.skills.discover)
    write(hub)                                                  # a new file is checked before a message goes on
    put(hub, "telegram", skills=["longer", "too-long", SKILL])
    said = telegram_hub.words(write(hub))
    why = "past this turn's room for loaded skills"
    assert [(row["name"], row["why"]) for row in shown(hub)["telegram"]["skills"]["value"]] == [
        ("longer", ""), ("too-long", why), (SKILL, "")]
    assert "Start of longer." in prompt(hub) and "Start of too-long." not in prompt(hub) and STEPS in prompt(hub)
    assert f"too-long ({why})" in said


def long_turn(hub, monkeypatch, **where):
    """What the bot showed before its answer when the turn calls a tool and goes on for a while."""
    monkeypatch.setattr(turn_progress, "TICK_S", 0.02)
    monkeypatch.setattr(turn_progress, "SILENT_S", 0.05)
    monkeypatch.setattr(turn_progress, "EDIT_EVERY_S", 0.05)
    hub.model.supports_tools = True
    try:
        return telegram_hub.words(write(hub, "what is on my list?", **where))
    finally:
        hub.model.supports_tools = False


def test_quiet_gives_the_answer_alone_and_detailed_names_the_tools_the_skills_and_what_was_learned(hub, monkeypatch):
    def learned():
        hub.orch.__dict__.setdefault("_review_notices", {})["elsewhere"] = ReviewNotice(
            "Background review: a fact was kept", "Background review: ➕ a fact was kept")
    learned()
    assert "Working on it." in long_turn(hub, monkeypatch)                       # as it is with nothing set
    assert "Background review" in telegram_hub.words(hub.calls[-6:])
    put(hub, CHAT, verbosity="quiet", skills=[SKILL])
    learned()
    said = long_turn(hub, monkeypatch)
    assert "Working on it." not in said and "todo" not in said and "Background review" not in said
    assert answered(write(hub)) == ["sendMessage"]
    assert "elsewhere" in hub.orch._review_notices                               # kept for a place that tells it
    put(hub, CHAT, verbosity="detailed")
    said = long_turn(hub, monkeypatch)
    assert "todo: " in said and "Background review" in said and f"Skills set for this place: {SKILL}." in said
    put(hub, CHAT, verbosity=None, skills=None)
    assert settings_db.get_value("llm", "channel_overrides") == {}


def test_quiet_leaves_out_the_line_about_recalled_memories(hub, monkeypatch):
    status = {**recall_status(), "recalled": 2}
    block = hub.orch._personality_overlay_block

    def recalled():
        record_recall_status(status)
        return block()
    monkeypatch.setattr(hub.orch, "_personality_overlay_block", recalled)
    assert "recalled 2 memories" in telegram_hub.words(write(hub))
    put(hub, CHAT, verbosity="quiet")
    assert "recalled" not in telegram_hub.words(write(hub))


def test_quiet_still_shows_a_refusal(hub):
    put(hub, CHAT, verbosity="quiet", personality="concise")
    store(hub, "llm", channel_overrides={**settings_db.get_value("llm", "channel_overrides"),
                                         "telegram": {"provider": "ollama", "model": "not-there"}})
    calls = hub.send({"text": "hello"}, lambda c: "sendMessage" in telegram_hub.methods(c))
    assert "Nothing was sent: Ollama is not running" in telegram_hub.words(calls)


def test_the_narrowest_place_decides_and_a_finer_setting_comes_first_in_its_own_place(hub):
    def says(place):
        shows = shown(hub)[place]["shows"]
        return [(shows[k]["value"], shows[k]["from"]) for k in ("in_place", "working", "learning")]

    store(hub, "display", platform_memory_notifications={"telegram": "off"})
    store(hub, "llm", channel_overrides={"telegram": {"verbosity": "quiet", "streaming": True}, CHAT: {"verbosity": "detailed"},
                                         TOPIC: {"verbosity": "normal"}})
    assert says("telegram") == [(True, "channel"), ("off", "channel"), ("off", "platform")]
    assert says(CHAT) == [(True, "global"), ("tools", "chat"), ("verbose", "chat")]
    assert says(TOPIC) == [(True, "global"), ("quiet", "global"), ("off", "platform")]
    hub.send({"text": "/verbose log"}, lambda c: "Progress here: log (set for this chat)" in telegram_hub.words(c))
    assert says(CHAT)[1] == ("log", "verbose") and says(TOPIC)[1] == ("quiet", "global")
    hub.send({"text": "/verbose default"},
             lambda c: "tools (from the verbosity you gave this chat)" in telegram_hub.words(c))
    group = "telegram:-1007"                    # everyone there reads the names: only the group's own level shows them
    store(hub, "llm", channel_overrides={"telegram": {"verbosity": "detailed"}})
    assert shown(hub, also=group)[group]["shows"]["working"] == {"value": "quiet", "from": "channel"}
    assert "learning" not in shown(hub, also=group)[group]["shows"]        # nor does a group read what was learned
    put(hub, group, verbosity="detailed")
    assert shown(hub)[group]["shows"]["working"] == {"value": "tools", "from": "chat"}
    store(hub, "channels", directory={"news": {"channel": "telegram", "chat_id": -1009, "thread_id": 3}})
    assert shown(hub)["telegram:-1009:3"]["verbosity"]["from"] == "channel"          # a topic the owner named
    store(hub, "channels", directory={})


@pytest.mark.parametrize("place, fields, says", [
    ("telegram", {"personality": "no-such"}, "no personality named"),
    ("telegram", {"skills": ["no such skill"]}, "no installed skill named"),
    ("telegram", {"skills": [SKILL, "pm", "brief", "weather"]}, "at most 3 skill names"),
    ("telegram", {"verbosity": "loud"}, "quiet, normal, detailed"),
    ("voice", {"verbosity": "detailed"}, "only the answer is given on voice"),
    ("discord", {"verbosity": "quiet"}, "names no channel of this hub"),
    ("web:abc", {"personality": "concise"}, "no separate chats"),
    ("telegram:42:7:9", {"personality": "concise"}, "is not channel"),
    ("telegram:me", {"personality": "concise"}, "is not channel"),
])
def test_what_would_do_nothing_is_refused_with_the_reason_and_nothing_is_stored(hub, place, fields, says):
    assert says in put(hub, place, status=422, **fields)["detail"]
    assert settings_db.get_value("llm", "channel_overrides") == {}


def test_a_change_keeps_the_rest_of_the_place_also_when_two_come_at_once(hub):
    store(hub, "llm", channel_overrides={CHAT: {"system_prompt": "This chat is about invoices.", "reasoning": "none"}})
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda n: put(hub, f"telegram:{n + 1}", personality="formal"), range(8)))
    put(hub, CHAT, personality="concise")
    table = settings_db.get_value("llm", "channel_overrides")
    assert table[CHAT] == {"system_prompt": "This chat is about invoices.", "reasoning": "none", "personality": "concise"}
    assert len(table) == 9 and shown(hub)[CHAT]["instructions"] == {"value": True, "from": "chat"}
    put(hub, CHAT, personality=None)
    assert "personality" not in settings_db.get_value("llm", "channel_overrides")[CHAT]


def test_a_stored_value_that_is_damaged_is_said_and_not_written_over(hub):
    settings_db.put_category("llm", {"channel_overrides": {"telegram": {"skills": "all of them"}}})
    hub.orch.load_runtime_settings()
    body = hub.client.get(PATH, headers=ADMIN).json()
    assert "skills is a list" in body["problem"] and [row["place"] for row in body["places"]][:3] == list(SHIPPED)
    refused = put(hub, "telegram", status=409, personality="concise")
    assert "nerva config unset llm.channel_overrides" in refused["detail"]
    assert settings_db.get_value("llm", "channel_overrides") == {"telegram": {"skills": "all of them"}}


def test_safe_mode_applies_neither_and_says_so(hub, monkeypatch):
    put(hub, "telegram", personality="concise", skills=[SKILL])
    monkeypatch.setenv("JARVIS_SAFE_MODE", "1")
    row = shown(hub)["telegram"]
    assert row["personality"]["problem"] == "safe mode is on"
    assert (row["skills"]["value"][0]["loaded"], row["skills"]["value"][0]["why"]) == (False, "safe mode is on")
    with session_runtime.peek(hub.orch, channel="telegram", session="s") as frame:
        assert frame.skills == () and personality_presets.overlay_block("s") == ""


def test_the_level_and_the_presentation_of_a_channel_follow_from_what_it_declares(monkeypatch):
    assert derived(ChannelDescriptor()) == "quiet"                                     # what is sent there stays
    assert derived(ChannelDescriptor(supports_edit=True)) == "normal"
    assert derived(ChannelDescriptor(permanent_messages=False)) == "normal"
    assert {name: derived(shipped) for name, shipped in SHIPPED.items()} == {
        "telegram": "normal", "web": "normal", "voice": "quiet"}
    # Each of these has a text of its own (H388); it comes before what the declaration says.
    assert "Your reply is read aloud" in build_operating_guidance(model="x", surface="voice")
    assert "drawn as Markdown" in build_operating_guidance(model="x", surface="web")
    assert "read aloud" not in build_operating_guidance(model="x", surface="voice", platform_overrides={"voice": ""})
    for declared, says in ((ChannelDescriptor(speaks=True), "heard, not read"),
                           (ChannelDescriptor(dialect="markdown"), "tables and code blocks included"),
                           (ChannelDescriptor(max_message_length=1000), "write no Markdown. One message holds 1,000")):
        monkeypatch.setitem(SHIPPED, "board", declared)                                # one with no text of its own
        assert says in build_operating_guidance(model="x", surface="board")
