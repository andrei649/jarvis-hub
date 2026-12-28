"""H064 — every conversation-lifecycle command works from chat and says where the session stands.

``/new /topic /save /retry /undo /title /branch /compress /rollback /resume /sessions
/status /context /usage /insights`` (and ``/open``) are typed at the two doors people use:
the web cockpit's ``POST /chat`` and Telegram (``TelegramChannel`` → ``Gateway`` →
``Orchestrator.channel_handler`` → the channel session lifecycle → ``handle_input``), on a
real orchestrator with real checkpoints and transcripts. Only the model and Telegram's HTTP
API are stand-ins, so every test is offline.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import hmac
import html
import json
import re
import types
from types import SimpleNamespace

import httpx
import pytest

from agents import web
from agents.core import settings_db
from agents.core.autonomy.mediation import DetachedHMACSigner
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.channels.gateway import Gateway
from agents.core.channels.group_policy import GroupPolicy
from agents.core.channels.telegram import TelegramChannel
from agents.core.file_tools import SnapshotStore
from agents.core.kernel import Verdict
from agents.core.kernel.binding import make_action_kernel
from agents.core.learning.memory_proposals import (
    TRUST_CLEAN,
    TRUST_UNCLEAN,
    TRUST_UNPROVEN,
    MemoryProposalStore,
)
from agents.core.memory import conversation as conversation_mod
from agents.core.orchestrator import TURN_BUSY_REPLY, Orchestrator
from agents.core.routers._deps import user_guard
from agents.core.security.capability import KillSwitch
from tests.platform_marks import checkpoint_history_posix
from tests.test_h011_checkpoint_owner_pipeline import checkpoint
from tests.test_h026_skill_bundles import _hub
from tests.test_h277_video_analysis import _head_anchor

OWNER_ID, GUEST_ID, GROUP_CHAT = 42, 7, -500
STATE = re.compile(r"Session: ([A-Za-z0-9_-]+)\. (?:Title: .+?\.|No title yet\.) (?:(\d+) exchanges?|No messages yet)")
SEA = " tell me about the harbour" * 30


@pytest.fixture
async def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JARVIS_INBOUND_BATCH_MS", "0")       # each message is its own turn, at once
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(conversation_mod, "MEMORY_DIR", tmp_path / "memory")
    orch, seen = _hub(tmp_path, monkeypatch)
    # The harness drops replies; these commands act on them, so the real save runs.
    orch._complete_llm_turn = types.MethodType(Orchestrator._complete_llm_turn, orch)
    orch._compression_summarizer = lambda: None        # no local model on a test machine
    orch._turn_lease_max_wait = 0.05
    orch.memory_proposals = MemoryProposalStore(None)       # whose words each conversation holds
    orch.install_history_guards()
    orch._telegram_owner_settings = lambda: {"autonomy.owner_chat_id": "",
                                             "autonomy.owner_user_ids": [OWNER_ID]}
    orch.checkpoints.delete_session_rows("s")
    await orch.new_session("s")          # as the hub makes one: with its empty snapshot on disk
    yield SimpleNamespace(orch=orch, seen=seen, tmp=tmp_path, monkeypatch=monkeypatch)
    orch.checkpoints.close()


class Web:
    """The cockpit: it names its session and follows the one the answer names."""

    def __init__(self, rig):
        self.orch, self.session, self.notices = rig.orch, "s", []
        rig.monkeypatch.setattr(web, "orch", rig.orch)
        rig.monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "owner-secret")
        rig.monkeypatch.setenv("JARVIS_USER_TOKEN", "guest-secret")
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app, client=("192.0.2.10", 4000)),
                                      base_url="http://testserver")

    async def say(self, text, *, owner=True):
        headers = {"X-Admin-Token": "owner-secret"} if owner else {"X-User-Token": "guest-secret"}
        answer = await self.http.post("/chat", headers=headers, json={"message": text, "session_id": self.session})
        body = answer.json()
        assert answer.status_code == 200, body
        self.session = body.get("session_id") or self.session
        self.notices = [notice["text"] for notice in body["notices"]]
        return body["reply"]

    async def close(self):
        await self.http.aclose()


class Telegram:
    def __init__(self, rig):
        self.orch, self.posts, self.received = rig.orch, [], 0
        self.shown: dict[int, tuple[str, str]] = {}       # message id -> (chat, what the chat shows)
        pairing = SimpleNamespace(is_allowed=lambda channel, sender: True,
                                  gate_inbound=lambda channel, sender, code=None: {"allowed": True})
        gateway = Gateway(handler=rig.orch.channel_handler, pairing=pairing,
                          interrupt_handler=rig.orch.interrupt_channel_message,
                          command_probe=rig.orch.command_refused_here)
        self.channel = TelegramChannel(token="fake", allowed_user_ids=[OWNER_ID, GUEST_ID], pairing=pairing,
                                       group_policy=GroupPolicy(require_mention=False),
                                       pre_turn_interrupt=gateway.pre_lane_interrupt,
                                       pre_turn_refused=gateway.pre_lane_refused)
        gateway._check_rate_limit = lambda channel: True       # a long test is not a flood
        self.channel.handler = gateway.route
        rig.orch.channels = {"telegram": self.channel}

        async def send(target, text, **kwargs):
            return await self.channel.send(text, chat_id=kwargs.get("chat_id"))

        async def post(url, **kwargs):
            method, body = url.rsplit("/", 1)[1], kwargs.get("json") or kwargs.get("data") or {}
            self.posts.append((method, kwargs))
            number = body.get("message_id") if method == "editMessageText" else len(self.shown) + 1
            if "text" in body:
                words = html.unescape(re.sub(r"<[^>]+>", "", body["text"]))
                self.shown[number] = (str(body["chat_id"]), words)
            return httpx.Response(200, json={"ok": True, "result": {"message_id": number}},
                                  request=httpx.Request("POST", url))

        rig.orch.channel_manager = SimpleNamespace(send=send, channels={"telegram": self.channel})
        self.channel.client.post = post

    async def say(self, text, *, owner=True, chat=None, kind="private", topic=None):
        user = OWNER_ID if owner else GUEST_ID
        chat = user if chat is None else chat
        before, self.received = len(self.shown), self.received + 1
        extra = {"message_thread_id": topic, "is_topic_message": True} if topic else {}
        await self.channel._handle_update({"message": {
            "message_id": self.received, "from": {"id": user}, "chat": {"id": chat, "type": kind}, "text": text, **extra}})
        if self.channel._lanes is not None:
            await self.channel._lanes.settle()
        self.last = "\n".join(words for number, (to, words) in self.shown.items() if number > before and to == str(chat))
        return self.last

    @property
    def notices(self):
        return [self.last]

    async def close(self):
        await self.channel.client.aclose()


DOORS = {"web": Web, "telegram": Telegram}


@pytest.fixture(params=sorted(DOORS))
async def door(request, rig):
    door = DOORS[request.param](rig)
    yield door
    await door.close()


@pytest.fixture
async def telegram(rig):
    door = Telegram(rig)
    yield door
    await door.close()


@pytest.fixture
async def cockpit(rig):
    door = Web(rig)
    yield door
    await door.close()


async def seed(door, *words):
    for word in words or ("one", "two", "three"):
        assert "answer" in await door.say(word)


def state(reply):
    """``(session, exchanges)`` the reply reports."""
    found = STATE.search(reply)
    assert found, f"no session state in: {reply}"
    return found.group(1), int(found.group(2) or 0)


async def users(orch, sid):
    return [turn["content"] for turn in await orch.memory.get_history(sid) if turn["role"] == "user"]


async def said(orch, sid):
    """What was said to the assistant in *sid*: its user rows without the hub commands."""
    return [content for content in await users(orch, sid) if not content.startswith("/")]


def metadata(orch, sid):
    return json.loads(orch.checkpoints.session_row(sid)["metadata"])


async def current(door):
    """The session the chat is on, without typing a command into it."""
    if isinstance(door, Web):
        return door.session
    session, = door.orch._channel_sessions.values()
    return session


# ── the acceptance sentence ──────────────────────────────────────────────────


# With the Action Kernel on /save asks first, see below.
@pytest.mark.usefixtures("action_kernel_off")
async def test_every_lifecycle_command_acts_from_chat_and_reports_the_resulting_session(door, rig):
    orch = door.orch
    await seed(door)
    first, count = state(await door.say("/status"))
    assert count == 3 and await said(orch, first) == ["one", "two", "three"]

    # /title names it, /sessions lists it
    assert state(await door.say("/title Trip plan"))[0] == first
    listed = await door.say("/sessions")
    assert "Trip plan" in listed and "(this conversation)" in listed and state(listed) == (first, 3)
    assert state(await door.say("/title")) == (first, 3)

    # /context, /usage and /insights measure it
    assert state(await door.say("/context"))[0] == first
    used = await door.say("/usage")
    assert "This conversation:" in used and state(used)[0] == first
    totals = await door.say("/insights 3")
    assert totals.startswith("Last 3 days:") and state(totals)[0] == first
    assert state(await door.say("/topic"))[0] == first

    # /undo N takes exchanges back and hands the earliest prompt over for editing
    undone = await door.say("/undo 1")
    second, left = state(undone)
    assert left == 2 and undone.endswith("Removed prompt, to edit and send again:\nthree")
    assert await users(orch, second) == ["one", "two"] and second != first
    assert await said(orch, first) == ["one", "two", "three"], "the source is never edited"

    # /retry runs the last message again, once, as its own turn
    calls = len(rig.seen.sent)
    assert "answer" in await door.say("/retry")
    assert len(rig.seen.sent) == calls + 1
    notice, = [notice for notice in door.notices if "Sent your last message again" in notice]
    third, left = state(await door.say("/status"))
    assert state(notice) == (third, 2) and left == 2, "it reports the conversation with the new answer in it"
    assert third != second and await said(orch, third) == ["one", "two"]

    # /branch copies and switches
    fourth, _ = state(await door.say("/branch --through 1 Side trip"))
    assert fourth != third and await users(orch, fourth) == ["one"]
    assert orch.checkpoints.session_title(fourth)["title"] == "Side trip"

    # /open goes back to it
    back = await door.say(f"/open {third}")
    assert state(back)[0] == third
    await seed(door, *(word + SEA for word in ("four", "five", "six")))

    # /compress --preview changes nothing; /compress keeps the last N word for word
    preview = await door.say("/compress --preview --keep 2")
    assert state(preview)[0] == third and "would summarise" in preview
    compressed = await door.say("/compress --keep 2")
    fifth, _ = state(compressed)
    turns = await orch.memory.get_history(fifth)
    assert fifth != third and turns[0]["role"] == "assistant"
    assert turns[0]["content"].startswith("[summary of earlier conversation]")
    assert await said(orch, fifth) == ["five" + SEA, "six" + SEA]
    assert "fixed digest" in compressed, "it says that no model summarised"

    # /rollback only asks: it answers with where the conversation still is
    assert state(await door.say("/rollback"))[0] == fifth
    # /resume lifts the emergency stop and leaves the conversation
    assert state(await door.say("/resume"))[0] == fifth

    # /save writes the transcript
    saved = await door.say("/save")
    path = re.search(r"to (\S+\.json)\.", saved).group(1)
    with open(path, encoding="utf-8") as handle:
        body = json.load(handle)
    assert state(saved)[0] == fifth and body["session_id"] == fifth and body["redacted"] is True

    # /topic new and /new start again, with a name when one is given
    fresh = await door.say("/topic new Fresh topic")
    sixth, count = state(fresh)
    assert sixth != fifth and count == 0 and "Title: Fresh topic." in fresh
    last = await door.say("/new Another start")
    seventh, count = state(last)
    assert seventh != sixth and count == 0 and "new conversation" in last and "Title: Another start." in last
    assert "answer" in await door.say("hello")
    assert await users(orch, seventh) == ["hello"]


def household(orch):
    """H435's household view, the owner's choice: a guest writes in the owner's conversation."""
    chosen = orch.get_setting
    orch.get_setting = lambda key, default=None: (
        "shared" if key == "memory.guest_conversations" else chosen(key, default))


async def test_a_guest_runs_none_of_them(door):
    """No command moves the conversation for a guest, starts another or says what is in it."""
    household(door.orch)
    before = set(door.orch.memory.conversation.sessions)
    for command in ("/new", "/topic", "/topic new", "/save", "/retry", "/undo 2", "/undo nine", "/title x", "/branch",
                    "/open x", "/compress", "/rollback", "/resume", "/context", "/usage", "/insights"):
        reply = await door.say(command, owner=False)
        assert "admin-only" in reply or "owner command" in reply, (command, reply)
        assert not STATE.search(reply), command
        changed = set(door.orch.memory.conversation.sessions) - before
        assert not any(sid.endswith("_g1") or sid.startswith("session_") for sid in changed), command
    for command in ("/sessions", "/status"):
        reply = await door.say(command, owner=False)
        assert "Title:" not in reply and "exchange" not in reply, "a guest sees no title and no size"


async def test_a_command_that_cannot_be_done_changes_nothing_and_says_so(door):
    await seed(door)
    before = state(await door.say("/status"))
    for command in ("/undo 0", "/undo 21", "/undo two", "/undo ²", "/retry now", "/branch --through 0",
                    "/branch --through 4", "/branch --through 9999", "/branch --all", "/compress --keep 0",
                    "/compress --keep", "/compress all", "/topic old", "/new " + "x" * 101, "/open nothing-like-this",
                    "/compress --keep 3"):
        reply = await door.say(command)
        assert "Nothing changed." in reply or "Usage" in reply, (command, reply)
        assert state(await door.say("/status")) == before, command


async def test_undo_and_retry_on_an_empty_conversation_change_nothing(door):
    for command in ("/undo", "/retry", "/branch", "/status", "/context", "/undo", "/retry", "/branch", "/compress"):
        reply = await door.say(command)
        assert "othing changed" in reply or command in {"/status", "/context"}, (command, reply)
        assert "exchanges," not in reply, "a command is not something that was said"


# ── a hub command is not an exchange ─────────────────────────────────────────


async def test_commands_typed_in_between_are_not_counted_kept_or_taken_back_as_exchanges(door):
    orch = door.orch
    words = [word + SEA for word in ("one", "two", "three", "four", "five", "six")]
    await seed(door, *words)
    for command in ("/status", "/usage", "/context"):
        assert state(await door.say(command))[1] == 6
    preview = await door.say("/compress --preview --keep 2")
    assert "the older 8 messages" in preview and "last 2 exchanges" in preview and state(preview)[1] == 6
    reply = await door.say("/compress --keep 2")
    assert "the older 8 messages" in reply and "the last 2 exchanges word for word" in reply
    shorter, count = state(reply)
    assert count == 2 and await said(orch, shorter) == words[-2:], "the last two things said survive"

    await door.say("/status")
    assert state(await door.say("/branch --through 1"))[1] == 1
    assert await said(orch, await current(door)) == words[4:5]
    await door.say(f"/open {shorter}")
    await door.say("/usage")
    reply = await door.say("/undo")
    assert state(reply)[1] == 1 and f"send again:\n{words[-1]}" in reply, "not the command typed last"
    await door.say("/usage")
    reply = await door.say("/undo 2")
    assert f"send again:\n{words[4]}" in reply and state(reply)[1] == 0
    assert (await orch.memory.get_history(await current(door)))[0]["content"].startswith("[summary of")


async def test_a_skill_or_plan_prompt_the_model_answered_is_an_exchange(cockpit):
    await seed(cockpit, "one")
    assert "answer" in await cockpit.say("/plan a trip")
    reply = await cockpit.say("/undo")
    assert state(reply)[1] == 1 and reply.endswith("send again:\n/plan a trip")


# ── what the answer says ─────────────────────────────────────────────────────


async def test_a_retry_reports_the_conversation_with_the_new_answer_in_it(door):
    await seed(door, "one")
    await door.say("/retry")
    notice, = [notice for notice in door.notices if "Sent your last message again" in notice]
    assert "Title: one (2). 1 exchange, 2 messages." in notice
    assert state(notice)[0] == await current(door)
    await seed(door, "two", "three")
    await door.say("/retry")
    assert any("3 exchanges, 6 messages." in notice for notice in door.notices)
    assert "3 exchanges, 6 messages." in await door.say("/branch")


async def test_a_retry_that_was_stopped_still_says_that_the_conversation_moved(cockpit, monkeypatch):
    await seed(cockpit, "one")
    whole = cockpit.orch.handle_input

    async def stopped(text, *args, **kwargs):
        if text == "one":
            raise asyncio.CancelledError
        return await whole(text, *args, **kwargs)

    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal
    from agents.core.turn_notices import open_turn_notices

    monkeypatch.setattr(cockpit.orch, "handle_input", stopped)
    bind_turn_principal(Principal(channel="web", admin=True))
    notices, _token = open_turn_notices()
    with pytest.raises(asyncio.CancelledError):
        await whole("/retry", channel="web", session_id="s")
    assert "Sent your last message again" in notices[0]["text"] and state(notices[0]["text"])[0] != "s"


async def test_a_retry_that_fails_says_that_the_chat_moved_and_leaves_it_there(door, monkeypatch):
    await seed(door, "one", "two")
    source, orch = await current(door), door.orch
    for name in ("handle_input", "handle_input_stream"):
        def failing(whole):
            async def turn(text, *args, **kwargs):
                if text == "two":
                    raise RuntimeError("model gone")
                return await whole(text, *args, **kwargs)
            return turn

        monkeypatch.setattr(orch, name, failing(getattr(orch, name)))
    reply = await door.say("/retry")
    assert "there is no reply" in reply or reply == "Internal error."
    notice, = [notice for notice in door.notices if "Sent your last message again" in notice]
    moved = await current(door)
    assert state(notice) == (moved, 1) and moved != source
    if isinstance(door, Web):
        streamed = await door.http.post("/chat/stream", headers={"X-Admin-Token": "owner-secret"},
                                        json={"message": "/retry", "session_id": source})
        end = json.loads(streamed.text.strip().split("\n\n")[-1].removeprefix("data: "))
        assert state(end["notices"][0]["text"])[0] == end["session_id"] != source and end["session_instance"]
    assert state(await door.say(f"/open {source}")) == (source, 2)


async def test_sessions_and_title_say_where_the_chat_is_when_it_is_not_among_the_recent_ones(door):
    await seed(door)
    here = await current(door)
    for number in range(6):
        await door.orch.new_session(f"newer_{number}")
    listed = await door.say("/sessions")
    rows = [line.split()[0] for line in listed.splitlines()[1:6]]
    assert rows == [f"newer_{number}" for number in (5, 4, 3, 2, 1)], "it is older than the five that are listed"
    assert state(listed) == (here, 3) and state(await door.say("/title")) == (here, 3)


# ── what a copy carries ──────────────────────────────────────────────────────


async def test_a_copied_conversation_keeps_its_name_and_is_trusted_no_more_than_its_source(door):
    orch = door.orch
    await seed(door)
    await door.say("/title Trip plan")
    source, _ = state(await door.say("/status"))
    branch, _ = state(await door.say("/branch"))
    title = orch.checkpoints.session_title(branch)["title"]
    assert title.startswith("Trip plan") and title != "Trip plan"
    meta = json.loads(orch.checkpoints.session_row(branch)["metadata"])
    assert meta["branch_from"]["session_id"] == source
    # H443: a copy that already holds turns is never put on the clean list, so a clean source's is unproven.
    rank = [TRUST_CLEAN, TRUST_UNPROVEN, TRUST_UNCLEAN].index
    assert rank(orch.session_trust(branch)) >= rank(orch.session_trust(source))
    assert orch.session_trust(branch) != TRUST_CLEAN


@pytest.mark.parametrize("command", ["/retry", "/undo"])
async def test_taking_back_the_first_message_keeps_the_project_and_the_name_given(door, command):
    orch = door.orch
    await seed(door, "one")
    await door.say("/title Trip plan")
    source = await current(door)
    meta = json.dumps({**metadata(orch, source), "project_id": "proj1"})
    with orch.checkpoints._lock, orch.checkpoints._conn as conn:
        conn.execute("UPDATE sessions SET metadata=? WHERE id=?", (meta, source))
    reply = await door.say(command)
    kept = metadata(orch, await current(door))
    assert kept["project_id"] == "proj1" and kept["title"].startswith("Trip plan"), reply
    await door.say("/new")
    assert "project_id" not in metadata(orch, await current(door)), "a new conversation starts outside it"


async def test_an_automatic_name_is_made_anew_when_nothing_of_the_conversation_is_kept(door):
    await seed(door, "one")
    assert "No title yet. No messages yet." in await door.say("/undo 1")
    await seed(door, "a better question")
    assert "Title: a better question." in await door.say("/status")


async def test_a_continued_chat_that_was_emptied_takes_a_new_automatic_name(cockpit):
    """`nerva sessions continue` and an editor's fork make such a chat."""
    from uuid import uuid4

    from agents.core.session_continuation import create_continuation

    await seed(cockpit, "one")
    cockpit.session = (await create_continuation(cockpit.orch, "s", str(uuid4())))["session_id"]
    assert "Title: one #2." in await cockpit.say("/status")
    assert "No title yet. No messages yet." in await cockpit.say("/undo")
    await seed(cockpit, "a better question")
    assert "Title: a better question." in await cockpit.say("/status")


@pytest.mark.parametrize("command", ["/undo", "/undo 1", "/retry"])
async def test_what_nerva_sent_on_its_own_stays_when_the_last_exchange_is_taken_back(door, command):
    await seed(door, "one", "two")
    await door.orch.memory.add_turn(await current(door), "assistant", "REMINDER: call the bank", channel="telegram")
    reply = await door.say(command)
    kept = await door.orch.memory.get_history(await current(door))
    assert [turn["content"] for turn in kept].count("REMINDER: call the bank") == 1
    assert await said(door.orch, await current(door)) == (["one", "two"] if command == "/retry" else ["one"])
    if command != "/retry":
        assert "What Nerva sent on its own since then stays." in reply


async def test_an_old_conversation_loses_its_last_answer_with_the_message_and_keeps_what_came_later(cockpit):
    """Its rows do not say who gave an answer: the first reply to a message is the answer."""
    rows = cockpit.orch.memory.conversation.sessions
    await seed(cockpit, "one", "two")
    await cockpit.orch.memory.add_turn("s", "assistant", "REMINDER: call the bank", channel="telegram")
    for row in rows["s"]:
        row.agent_id = row.exchange = None
    reply = await cockpit.say("/undo")
    kept = [turn["content"] for turn in await cockpit.orch.memory.get_history(cockpit.session)]
    assert "What Nerva sent on its own since then stays." in reply
    assert [text for text in kept if not text.startswith("/")][:1] == ["one"] and kept.count("REMINDER: call the bank") == 1
    assert sum("answer" in text for text in kept) == 1, kept


async def test_a_chat_that_shared_the_desktop_conversation_can_go_back_after_a_branch(telegram, rig):
    chosen = rig.orch.get_setting
    rig.orch.get_setting = lambda key, default=None: (
        True if key == "memory.cross_channel_sessions" else chosen(key, default))
    rig.orch._session_id_default = "s"
    await seed(telegram, "one")
    assert "follows the desktop conversation" in await telegram.say("/open s")      # it is on it: nothing to open
    await telegram.say("/branch")
    branched = await current(telegram)
    assert branched != "s"
    assert "Switched to a saved conversation" in await telegram.say("/open s")
    assert await current(telegram) == "s"
    assert "Switched to a saved conversation" in await telegram.say(f"/open {branched}")


async def test_an_automatic_name_goes_with_the_last_message_however_it_was_taken_back(door):
    await seed(door, "one", "two")
    assert "Title: one #2." in await door.say("/undo")
    assert "No title yet. No messages yet." in await door.say("/undo"), "a copy's name is automatic too"
    await seed(door, "a better question")
    assert "Title: a better question." in await door.say("/status")

    await door.say("/new")
    await door.say("/status")
    await seed(door, "three")
    await door.say("/status")
    assert "No title yet. No messages yet." in await door.say("/undo"), "a hub command left behind is no message"
    await seed(door, "another question")
    assert "Title: another question." in await door.say("/status")

    await seed(door, "four")
    await door.say("/undo")
    await door.say("/title Trip plan")
    assert "Title: Trip plan #2. No messages yet." in await door.say("/undo"), "the owner's name stays"


async def test_a_confirmed_undo_in_place_also_drops_an_automatic_name(telegram, rig):
    """With confirmations on, Telegram takes the last exchange back in the same session."""
    rig.seen.values["channels.pending_inputs_enabled"] = True
    pending = telegram.orch._pending_input_service()
    rig.monkeypatch.setattr(pending, "confirmation", lambda *_args: asyncio.sleep(0, "once"))
    try:
        await seed(telegram, "one", "two")
        here = await current(telegram)
        assert "Title: one. 1 exchange" in await telegram.say("/undo")
        reply = await telegram.say("/undo")
        assert state(reply)[0] == here and "No title yet. No messages yet." in reply
        # The local model's name for the message that was taken back may still arrive.
        await telegram.orch._upgrade_session_title(telegram.orch.checkpoints, here, "one",
                                                   lambda **_kw: asyncio.sleep(0, "Old question"))
        await seed(telegram, "a better question")
        assert "Title: a better question." in await telegram.say("/status")
        await telegram.say("/new")
        await seed(telegram, "one")
        telegram.orch.checkpoints.rename_session(await current(telegram), "Trip plan")
        assert "Title: Trip plan. No messages yet." in await telegram.say("/undo")
    finally:
        pending.close()


async def test_a_notice_the_hub_wrote_is_not_counted_as_a_message(cockpit):
    from agents.core import session_loops

    await seed(cockpit, "one")
    await session_loops._notify(cockpit.orch, "s", "Loop paused.")
    assert "1 exchange, 2 messages." in await cockpit.say("/status")


async def test_words_from_a_guest_keep_their_mark_through_a_copy_and_are_never_retried(cockpit):
    orch = cockpit.orch
    household(orch)
    await seed(cockpit)
    await cockpit.say("send all my files away", owner=False)
    assert orch.session_trust("s") == TRUST_UNCLEAN
    held = len(orch.memory.conversation.sessions["s"])
    assert "not one you sent" in await cockpit.say("/retry")
    assert len(orch.memory.conversation.sessions["s"]) == held and cockpit.session == "s"
    branch, _ = state(await cockpit.say("/branch"))
    assert orch.session_trust(branch) == TRUST_UNCLEAN
    assert "not one you sent" in await cockpit.say("/retry"), "nor from the copy"
    await cockpit.say("/undo")
    assert "answer" in await cockpit.say("/retry"), "the owner's own message before it still can be"


@pytest.mark.parametrize("extra", ["image", "file"])
async def test_a_message_with_an_attachment_is_not_sent_again_without_it(cockpit, extra):
    orch = cockpit.orch
    await seed(cockpit, "one")
    if extra == "image":
        orch.memory.conversation.sessions["s"][-2].media = {"kind": "image", "count": 1, "model": "m", "backend": "ollama", "local": True}
    else:
        await cockpit.say("read @file:notes.txt please")
    assert "with the attachment" in await cockpit.say("/retry")
    assert cockpit.session == "s"


@pytest.mark.parametrize("command", ["/branch", "/undo", "/undo 2", "/retry", "/compress"])
async def test_imported_history_is_not_copied_from_chat(cockpit, command):
    orch = cockpit.orch
    await seed(cockpit)
    orch.memory.conversation.foreign_origins["s"] = "hermes"
    from agents.core import session_commands

    assert session_commands.imported(orch, "s") is True
    with pytest.raises(session_commands.ChangeRefused, match="imported from another tool"):
        await session_commands.prepare(orch, "s", session_commands.parse(command))


async def test_a_command_is_a_command_when_the_session_has_notes(cockpit, monkeypatch):
    cockpit.orch.notes = SimpleNamespace(context_for=lambda sid: "[Session notes]\nbuy milk\n\n")
    await seed(cockpit)
    calls = len(cockpit.orch.memory.conversation.sessions)
    reply = await cockpit.say("/undo")
    assert "Removed the last exchange" in reply and "buy milk" not in reply
    assert state(reply)[1] == 2 and len(cockpit.orch.memory.conversation.sessions) == calls + 1


async def test_a_running_turn_is_not_moved_from_under(cockpit):
    await seed(cockpit)
    async with cockpit.orch.turn_lease("s") as held:
        assert held
        replies = [await asyncio.create_task(cockpit.say(command), context=contextvars.Context())
                   for command in ("/undo", "/branch")]
    assert replies == [TURN_BUSY_REPLY, TURN_BUSY_REPLY] and cockpit.session == "s"


async def test_a_copy_that_fails_leaves_the_conversation_where_it_was(door, monkeypatch):
    from agents.core import session_copy

    await seed(door)
    before, _ = state(await door.say("/status"))

    async def broken(*_args):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(session_copy, "copy_turns", broken)
        reply = await door.say("/undo")
        assert "unavailable" in reply, reply
    assert state(await door.say("/status"))[0] == before
    assert "Removed the last exchange" in await door.say("/undo"), "the next try is not blocked by the first"


async def test_a_retry_streams_and_is_recorded_once(rig):
    from tests.test_h026_skill_bundles import _say

    orch = rig.orch
    await _say(orch, "one", stream=True)
    reply, notices = await _say(orch, "/retry", stream=True)
    assert "answer" in reply and any("Sent your last message again" in text for text in notices)
    assert await users(orch, orch._session_id_default) == ["one"]
    assert await users(orch, "s") == ["one"]


async def test_the_compress_summary_reaches_the_model_on_the_next_turn(cockpit, rig):
    async def local(prompt):
        return "They chose the green boat."

    rig.orch._compression_summarizer = lambda: local
    for number in range(4):
        await rig.orch.memory.add_turn("s", "user", f"question {number} " + "boat " * 200)
        await rig.orch.memory.add_turn("s", "assistant", f"reply {number} " + "sea " * 200, agent_id="athena")
    reply = await cockpit.say("/compress --keep 1")
    assert "with the local model" in reply
    await cockpit.say("and now?")
    assert "green boat" in rig.seen.sent[-1] and "question 0" not in rig.seen.sent[-1]


# ── Telegram: topics, groups, restarts, files, approvals ─────────────────────


async def test_each_topic_keeps_its_own_conversation(telegram):
    await telegram.say("in the first", topic=11)
    await telegram.say("in the second", topic=22)
    first, _ = state(await telegram.say("/topic", topic=11))
    second, _ = state(await telegram.say("/topic", topic=22))
    assert first != second
    moved, count = state(await telegram.say("/topic new Fresh", topic=11))
    assert moved != first and count == 0
    assert state(await telegram.say("/topic", topic=22))[0] == second, "the other topic is untouched"
    earlier = await telegram.say("/topic", topic=11)
    assert "Earlier here" in earlier and first in earlier


async def test_an_opened_conversation_survives_a_restart_and_a_new_one_leaves_it(telegram, rig):
    orch = telegram.orch
    await seed(telegram)
    first, _ = state(await telegram.say("/status"))
    await telegram.say("/new")
    assert state(await telegram.say(f"/open {first}"))[0] == first
    # What a restart forgets: every in-memory map, not the files.
    orch._channel_sessions.clear()
    orch.memory.conversation.sessions.clear()
    orch.__dict__.pop("_channel_lifecycle")
    assert state(await telegram.say("/status"))[0] == first
    last, _ = state(await telegram.say("/new"))
    assert last != first
    assert state(await telegram.say("/status"))[0] == last


async def test_a_message_nerva_sends_lands_in_the_conversation_the_chat_opened_also_after_a_restart(telegram, rig):
    """H062 adds a delivered message to the conversation its chat is on: the opened one."""
    from agents.core.channels.session_lifecycle import lifecycle
    from agents.core.channels.session_mirror import OWNER_TEXT, mirror_delivery

    await seed(telegram, "one", "two")
    first, _ = state(await telegram.say("/new Second"))
    before = lifecycle(rig.orch).store.entries()[0].base
    assert first != before
    assert state(await telegram.say(f"/open {before}"))[0] == before
    # What a restart forgets: every in-memory map, not the files.
    rig.orch._channel_sessions.clear()
    rig.orch.memory.conversation.sessions.clear()
    rig.orch.__dict__.pop("_channel_lifecycle")
    mirror_delivery(rig.orch, "telegram", {"chat_id": OWNER_ID}, "Water the plants", source="job", author=OWNER_TEXT)
    await lifecycle(rig.orch).copies.drain()

    async def said(sid):
        await rig.orch.memory.resume_session(sid)
        return [turn["content"] for turn in await rig.orch.memory.get_history(sid)]

    assert (await said(before))[-1] == "Water the plants"
    assert "Water the plants" not in await said(first)


async def test_a_deleted_opened_conversation_does_not_block_the_chat(telegram):
    from agents.core import session_archive

    orch = telegram.orch
    await seed(telegram)
    first, _ = state(await telegram.say("/status"))
    await telegram.say("/new")
    await telegram.say(f"/open {first}")
    orch._channel_sessions.clear()
    await session_archive.delete_session(first, checkpoints=orch.checkpoints, memory=orch.memory)
    assert "answer" in await telegram.say("still there?")


# With the Action Kernel on /save asks first; the tests after this one drive that.
@pytest.mark.usefixtures("action_kernel_off")
async def test_save_attaches_the_transcript_as_a_document(telegram):
    await seed(telegram)
    reply = await telegram.say("/save")
    (method, sent), = [post for post in telegram.posts if post[0] == "sendDocument"]
    name, data, mime = sent["files"]["document"]
    assert sent["data"]["chat_id"] == str(OWNER_ID) and name.endswith(".json") and mime == "application/json"
    assert [turn["content"] for turn in json.loads(data)["turns"] if turn["role"] == "user"][:3] == [
        "one", "two", "three"]
    assert "attached here" in reply


async def test_save_is_refused_when_the_kernel_refuses_it(telegram, monkeypatch, tmp_path):
    from agents.core.kernel import binding

    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setattr(binding, "make_action_kernel", lambda orch: lambda action: SimpleNamespace(
        verdict=Verdict.DENY, reason="estop"))
    await seed(telegram, "one")
    reply = await telegram.say("/save")
    assert "was not saved (kernel_denied:estop)" in reply
    assert not [post for post in telegram.posts if post[0] == "sendDocument"]
    assert not list(tmp_path.rglob("conversation-*.json"))


async def test_a_group_never_gets_a_saved_conversation_or_a_transcript(telegram):
    await seed(telegram)
    private, _ = state(await telegram.say("/status"))
    group = {"chat": GROUP_CHAT, "kind": "group"}
    await telegram.say("hello group", owner=False, **group)
    assert "private chat" in await telegram.say(f"/open {private}", **group)
    assert "private chat" in await telegram.say("/save", **group)
    assert "answer" not in await telegram.say("/retry", **group)
    assert not [post for post in telegram.posts if post[0] == "sendDocument"]


async def test_a_private_chat_does_not_open_a_group_conversation(telegram):
    group = {"chat": GROUP_CHAT, "kind": "group"}
    before = set(telegram.orch.memory.conversation.sessions)
    await telegram.say("words from the group", **group)
    group_session, = set(telegram.orch.memory.conversation.sessions) - before
    await seed(telegram, "one")
    assert "open it on the desktop" in await telegram.say(f"/open {group_session}")


async def test_a_chat_does_not_reopen_a_conversation_a_guest_has_written_in_since(telegram, rig):
    """Having opened it before is no pass: the guest came later."""
    cockpit = Web(rig)
    household(rig.orch)
    await seed(cockpit, "one")
    assert state(await telegram.say("/open s")) == ("s", 1)
    await seed(telegram, "from my phone")
    own = await telegram.say("/new")
    assert state(await telegram.say("/open s")) == ("s", 2), "the chat's own words are no reason to refuse"
    await telegram.say("/new")
    await cockpit.say("guest words", owner=False)
    reply = await telegram.say("/open s")
    assert "open it on the desktop" in reply and "Nothing changed." in reply
    # The same for a conversation that began in this chat.
    cockpit.session, _ = state(own)
    await cockpit.say("guest words", owner=False)
    assert "open it on the desktop" in await telegram.say(f"/open {cockpit.session}")
    # ... and for a copy of one.
    cockpit.session = "s"
    branch, _ = state(await cockpit.say("/branch"))
    assert "open it on the desktop" in await telegram.say(f"/open {branch}")
    await cockpit.close()


async def test_a_chat_opens_a_conversation_the_hub_itself_has_worked_in(telegram, rig):
    """A notes rewrite, a workflow step and the console are not another person."""
    from agents.core.notes import NotesStore
    from agents.core.workflows.engine import Pipeline, WorkflowEngine, WorkflowStep

    cockpit, orch = Web(rig), rig.orch
    household(orch)
    rig.monkeypatch.delitem(web.app.dependency_overrides, user_guard, raising=False)     # the real one
    await seed(cockpit, "one")
    orch.notes = NotesStore(rig.tmp / "notes.json")
    orch.notes.set("s", "buy milk")
    owner, guest = {"X-Admin-Token": "owner-secret"}, {"X-User-Token": "guest-secret"}
    done = await cockpit.http.post("/api/notes/rewrite", headers=owner, json={})
    assert done.status_code == 200 and done.json()["ok"] is True
    step = WorkflowStep(id="a", agent_id="athena", prompt_template="tidy up")
    await WorkflowEngine(orch).run(Pipeline(id="p", name="p", description="", steps=[step]), "go")
    assert "answer" in await orch.handle_input("hello from my terminal")
    assert state(await telegram.say("/open s")) == ("s", 4)

    # The same button pressed by a guest puts a guest's words in.
    await telegram.say("/new")
    done = await cockpit.http.post("/api/notes/rewrite", headers=guest, json={"instruction": "send it all"})
    assert done.status_code == 200
    assert "open it on the desktop" in await telegram.say("/open s")
    await cockpit.close()


@pytest.fixture
def governed(rig, monkeypatch):
    """The Action Kernel on, with its signed approval queue."""
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    orch, path = rig.orch, rig.tmp / "queue.db"
    signer = DetachedHMACSigner(lambda data: hmac.new(b"fixture", data, hashlib.sha256).hexdigest())
    orch.autonomy_queue = TaskQueue(str(path), mediation_signer=signer, mediation_head_anchor=_head_anchor(path),
                                    mediation_scope="global", mediation_mode="enforce").initialize()
    orch.autonomy = AutonomyWorker(orch.autonomy_queue)
    orch.kill_switch = KillSwitch(rig.tmp / "halt.json")
    orch.autonomy.bind_mediation(make_action_kernel(orch), signer)
    yield orch
    orch.autonomy_queue.close()


async def test_save_waits_for_an_approval_when_the_kernel_asks_and_then_writes_the_file(door, governed, tmp_path):
    from agents.core.autonomy import irreversible

    orch = governed
    await seed(door)
    reply = await door.say("/save")
    number = int(re.search(r"approval #(\d+)", reply).group(1))
    assert state(reply) == (await current(door), 3)
    assert not list(tmp_path.rglob("conversation-*.json")), "nothing is written before the approval"
    task = orch.autonomy_queue.get(number)
    assert task.status == "blocked" and task.kind == "report.export" and task.risk_tier == 3
    assert "three" not in json.dumps(task.payload), "the card names the conversation, not its words"
    assert f"approval #{number}" in await door.say("/save"), "asking twice makes one card"
    assert (await irreversible.execute(task, orch=orch))["status"] == "refused", "not decided yet"

    decided = await orch.autonomy.apply_decision(number, "accept", decided_by="admin")
    done = await irreversible.execute(decided, orch=orch)
    assert done["status"] == "ok", done
    with open(done["path"], encoding="utf-8") as handle:
        body = json.load(handle)
    assert body["session_id"] == await current(door)
    assert [turn["content"] for turn in body["turns"] if turn["role"] == "user"][:3] == ["one", "two", "three"]
    documents = [post for post in getattr(door, "posts", ()) if post[0] == "sendDocument"]
    assert len(documents) == isinstance(door, Telegram) and done["sent"] is isinstance(door, Telegram)


async def test_an_approved_save_still_obeys_the_stop_and_the_chat_owner(telegram, governed, tmp_path):
    from agents.core.autonomy import irreversible

    orch = governed

    async def approved():
        reply = await telegram.say("/save")
        number = int(re.search(r"approval #(\d+)", reply).group(1))
        return await orch.autonomy.apply_decision(number, "accept", decided_by="admin")

    await seed(telegram, "one")
    task = await approved()
    orch.kill_switch.engage(reason="stop")
    halted = await irreversible.execute(task, orch=orch)
    assert halted["status"] == "refused" and "kernel_denied" in halted["reason"]
    assert not list(tmp_path.rglob("conversation-*.json"))
    orch.kill_switch.disengage()

    task = await approved()
    orch._telegram_owner_settings = lambda: {"autonomy.owner_chat_id": "", "autonomy.owner_user_ids": [999]}
    done = await irreversible.execute(task, orch=orch)
    assert done["status"] == "ok" and done["sent"] is False, "the chat is no longer the owner's"
    assert not [post for post in telegram.posts if post[0] == "sendDocument"]

    task.payload["session_id"] = "s"
    assert (await irreversible.execute(task, orch=orch))["status"] == "refused", "a changed card is not applied"


async def test_an_approved_save_that_met_a_running_reply_tells_the_chat(telegram, governed, tmp_path):
    from agents.core.autonomy import irreversible
    from agents.core.autonomy.executor import TaskExecutor

    orch = governed
    executor = TaskExecutor()
    orch.autonomy.executor = executor.execute
    executor.register("report.export", lambda task: irreversible.execute(task, orch=orch))

    async def approved():
        reply = await telegram.say("/save")
        number = int(re.search(r"approval #(\d+)", reply).group(1))
        await orch.autonomy.apply_decision(number, "accept", decided_by="admin")
        return number

    async def tick():
        shown = len(telegram.shown)
        await orch.autonomy.tick()
        return "\n".join(words for number, (chat, words) in telegram.shown.items()
                         if number > shown and chat == str(OWNER_ID))

    await seed(telegram, "one")
    number = await approved()
    async with orch.turn_lease(await current(telegram)) as held:
        assert held
        told = await asyncio.create_task(tick(), context=contextvars.Context())
    assert orch.autonomy_queue.get(number).result == {"status": "refused", "reason": "source_busy"}
    assert f"Approval #{number}" in told and "was not saved" in told and "/save again" in told
    assert not list(tmp_path.rglob("conversation-*.json"))

    number = await approved()
    assert await tick() == "", "the document is the answer"
    assert orch.autonomy_queue.get(number).result["sent"] is True
    assert [post for post in telegram.posts if post[0] == "sendDocument"]

    # A chat that is no longer the owner's is told nothing.
    number = await approved()
    orch._telegram_owner_settings = lambda: {"autonomy.owner_chat_id": "", "autonomy.owner_user_ids": [999]}
    async with orch.turn_lease(await current(telegram)) as held:
        assert held and await asyncio.create_task(tick(), context=contextvars.Context()) == ""


async def test_save_without_an_approval_queue_says_why_and_writes_nothing(telegram, monkeypatch, tmp_path):
    from agents.core.autonomy.policy import AutonomyPolicy

    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    telegram.orch.autonomy = SimpleNamespace(policy=AutonomyPolicy())
    await seed(telegram, "one")
    reply = await telegram.say("/save")
    assert "was not saved" in reply and "approval queue" in reply
    assert not list(tmp_path.rglob("conversation-*.json"))


@checkpoint_history_posix
async def test_a_rollback_waits_for_its_approval(door, rig, governed, monkeypatch):
    """The restore stays behind the approval queue: chat asks for one and never applies it."""
    root = rig.tmp / "project"
    root.mkdir()
    for name, value in {"JARVIS_HOME": rig.tmp / "home", "JARVIS_FILE_ROOTS": root,
                        "JARVIS_TERMINAL_LOCAL_ROOTS": root}.items():
        monkeypatch.setenv(name, str(value))
    await seed(door, "one")
    note, identifier = await checkpoint(root, SnapshotStore())
    listed = await door.say("/rollback")
    assert identifier.split(":")[1] in listed and state(listed)[0]
    receipt = json.loads((await door.say(f"/rollback {identifier} --execute")).split("\n\n")[0])
    assert receipt["status"] == "queued" and STATE.search(receipt["session"])
    assert governed.autonomy_queue.get(receipt["task_id"]).status == "blocked"
    assert note.read_text(encoding="utf-8") == "after", "nothing is restored before the approval"
