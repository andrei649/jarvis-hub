"""H678 — a reply that was cut off is kept once, and its question says that the turn is incomplete.

Real doors over a real orchestrator with real checkpoints and transcripts: ``POST /chat``,
``POST /chat/stream``, ``/sessions/resume``, ``/sessions/{id}/view``, ``/memory``, Telegram, the
terminal and an editor. Only the model and Telegram's HTTP API are stand-ins. No request asks for
the copy: it is what a hub does by default. A restart is a second orchestrator on the same files.
"""
import asyncio
import json
import time
import uuid
from types import SimpleNamespace

import pytest
from starlette.requests import Request

import agents.web as web
from agents.core import chat_wire
from agents.core.acp.server import AcpServer
from agents.core.llm import local_turn
from agents.core.llm.base import local_backend_degraded_reply
from agents.core.memory import interrupted, turn_tools
from agents.core.openai_api.store import ApiKey
from agents.core.openai_api.turn import run_turn
from agents.core.orchestrator import Orchestrator
from agents.core.session_document import project_transcript
from agents.core.session_import import import_turns
from tests.test_h060_hold_after_stop import GUEST, OWNER, SID, hub, press_stop, telegram, terminal  # noqa: F401
from tests.test_h064_lifecycle_commands import rig  # noqa: F401 - rig is a fixture

SLOW = "SLOW question"
PART = "The violet notebook is on the second shelf, "
REST = "beside the blue one."


@pytest.fixture
def chat(hub, monkeypatch):  # noqa: F811
    """The hub with a model that writes ``PART`` of its answer to ``SLOW`` and then waits."""
    hub.pieces, hub.prompts, hub.between = [PART], [], None

    def equip():
        backend = hub.orch.llm_router.select_backend("athena", "")[0]
        plain = backend.generate

        async def generate(model, prompt, system="", max_tokens=0, temperature=0):
            hub.prompts.append(prompt)
            asked = [turn.content for turn in hub.orch.memory.conversation.sessions[hub.orch.session_id]
                     if turn.role == "user"][-1]
            if asked != SLOW:
                return await plain(model=model, prompt=prompt)
            hub.asked.append(asked)
            hub.running.set()
            await hub.finish.wait()
            return PART + REST

        async def generate_stream(model, prompt, system="", max_tokens=0, temperature=0, on_token=None):
            asked = [turn.content for turn in hub.orch.memory.conversation.sessions[hub.orch.session_id]
                     if turn.role == "user"][-1]
            if asked != SLOW:
                return await generate(model, prompt)
            hub.prompts.append(prompt)
            hub.asked.append(asked)
            for piece in hub.pieces:
                await on_token(piece)
            if hub.between is not None:
                await hub.between(on_token)
            hub.running.set()
            await hub.finish.wait()
            await on_token(REST)
            return "".join(hub.pieces) + REST

        backend.generate, backend.generate_stream = generate, generate_stream

    equip()
    restart = hub.restart

    def again():
        getattr(interrupted, '_open', set()).clear()          # another process knows of no running turn
        restart()
        equip()

    hub.restart = again
    return hub


async def lose_the_page(hub, *, text=SLOW, session=SID, **headers):
    """Ask over a stream whose socket breaks once the first words are on screen: that ends the turn."""
    headers = {**OWNER, **headers}
    request = Request({"type": "http", "method": "POST", "scheme": "http", "path": "/chat/stream",
                       "client": ("192.0.2.10", 4000), "server": ("localhost", 80), "query_string": b"",
                       "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()]})
    response = await web.chat_stream(web.ChatRequest(message=text, session_id=session), request)

    async def send(part):
        if PART[:20] in part.get("body", b"").decode():
            raise OSError("socket closed")

    with pytest.raises(OSError):
        await asyncio.wait_for(response.stream_response(send), 6)
    await response.body_iterator.aclose()
    hub.running.clear()


async def resumed(hub, session=SID, who=OWNER):
    answer = await hub.post("/sessions/resume", {"session_id": session}, who=who)
    assert answer.status_code == 200, answer.text
    return answer.json()["turns"]


def cut(turns):
    """``(question, kept text)`` of every question shown as incomplete."""
    return [(turn["content"], turn["interrupted_reply"]["text"]) for turn in turns if "interrupted_reply" in turn]


async def stopped(hub, door="/chat/stream", *, text=SLOW, turn="1" * 32, who=OWNER, session=SID, **headers):
    """Ask, press Stop while the model writes, and let the chat go on."""
    task = asyncio.create_task(hub.post(door, {"message": text, "session_id": session}, turn, {**who, **headers}))
    await asyncio.wait_for(hub.running.wait(), 5)
    await asyncio.sleep(0.05)
    answer = await hub.post("/chat/interrupt", {"turn_id": turn}, who=who)
    assert answer.json()["interrupted"] == 1
    await asyncio.wait_for(task, 5)
    hub.running.clear()
    return task.result()


# ── the acceptance sentence ──────────────────────────────────────────────────


async def test_a_reply_lost_before_its_last_token_is_there_once_after_compacting_and_resuming(chat):
    for n in range(4):
        await chat.say(f"question {n} " + "about the harbour " * 40)
    await lose_the_page(chat)
    await chat.say("and then?")
    chat.restart()
    compacted = await chat.say("/compress --keep 2")
    session = compacted["session_id"]
    assert session != SID and "Summarised" in compacted["reply"], compacted["reply"]
    chat.restart()
    turns = await resumed(chat, session)
    assert cut(turns) == [(SLOW, PART.rstrip())]
    assert [turn["content"] for turn in turns if turn["role"] == "user"][:2] == [SLOW, "and then?"]
    assert "[summary of earlier conversation]" in turns[0]["content"]
    assert all(turn["content"].strip() for turn in turns), "no blank turn"
    assert len(cut(await resumed(chat))) == 1, "the full conversation still has it, once"
    # The fragment is for the person: it is in no message, no summary and no later prompt.
    await chat.say("one more", session=session)
    assert "violet notebook" not in json.dumps([{k: v for k, v in turn.items() if k != "interrupted_reply"}
                                                for turn in turns])
    assert not any("violet notebook" in prompt for prompt in chat.prompts)


# ── the words that are kept ──────────────────────────────────────────────────


async def test_a_fast_reply_stopped_midway_is_kept_word_for_word_and_once(chat):
    words = "".join(f"word{n} " for n in range(400))
    chat.pieces = [f"word{n} " for n in range(400)]
    writes, original = [], interrupted.Capture._write
    chat.patch.setattr(interrupted.Capture, "_write", lambda self, text: (writes.append(text), original(self, text))[1])
    await stopped(chat)
    (_, kept), = cut(await resumed(chat))
    assert words.startswith(kept) and kept.count("word398 ") == 1, "nothing missing in between, nothing twice"
    assert len(writes) < 40, "not one write for each token"


async def test_words_are_on_disk_while_the_model_thinks_and_a_page_is_told_that_it_still_writes(chat):
    """The hub is killed later: only what is on disk then is left."""
    chat.pieces = ["The first words. ", "Then a few more ", "and a pause "]
    task = asyncio.create_task(chat.post("/chat/stream", {"message": SLOW, "session_id": SID}, "1" * 32))
    await asyncio.wait_for(chat.running.wait(), 5)
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        view = await chat.client.get("/memory", headers=OWNER)
        turn, = [turn for turn in view.json()["turns"] if "interrupted_reply" in turn]
        if "few more" in turn["interrupted_reply"]["text"]:
            break
        await asyncio.sleep(0.05)
    assert turn["interrupted_reply"]["live"] is True and "few more" in turn["interrupted_reply"]["text"]
    chat.finish.set()
    assert (await task).status_code == 200
    assert cut(await resumed(chat)) == [], "the whole answer replaced it"


async def test_a_reply_that_reads_private_figures_keeps_only_the_words_before_them(chat):
    async def reads(on_token):
        local_turn.hold()
        await on_token("Your balance is 48213.77 lei today. ")
        await on_token("That is all of it. ")

    chat.between = reads
    await stopped(chat)
    turn, = [turn for turn in await resumed(chat) if "interrupted_reply" in turn]
    assert turn["interrupted_reply"]["text"].startswith("The violet notebook")
    assert turn["interrupted_reply"]["truncated"] is True
    chat.orch.checkpoints._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    assert b"48213" not in (chat.tmp / "cp.db").read_bytes()


@pytest.mark.parametrize("how", ["header", "setting", "guest"])
async def test_the_words_are_not_kept_when_declined_or_for_a_guest_and_the_question_is_still_marked(chat, how):
    chosen = chat.orch.get_setting
    chat.orch.get_setting = lambda key, default=None: (
        "shared" if key == "memory.guest_conversations" else
        False if how == "setting" and key == interrupted.SETTING else chosen(key, default))
    await stopped(chat, who=GUEST if how == "guest" else OWNER,
                  **({"X-Nerva-Save-Partial": "0"} if how == "header" else {}))
    assert cut(await resumed(chat)) == [(SLOW, "")]
    assert cut(await resumed(chat, who=GUEST)) == []
    assert "violet" not in str(chat.orch.checkpoints._conn.execute("SELECT * FROM session_reply_fragments").fetchall())


@pytest.mark.parametrize("asked,sent", [({}, None), ({"save_partial": "auto"}, "auto"), ({"save_partial": False}, "0"),
                                        ({"save_partial": True}, "1")])
def test_the_two_way_connection_asks_for_the_same(asked, sent):
    call = chat_wire._start({"turn": "a" * 32, "key": "b" * 64, "request": {"message": "x"}, **asked})
    assert call.headers.get("x-nerva-save-partial") == sent
    for wrong in ("on", 1, None, []):
        with pytest.raises(chat_wire.WireError):
            chat_wire._start({"turn": "a" * 32, "key": "b" * 64, "request": {}, "save_partial": wrong})


# ── every incomplete turn, and only those ────────────────────────────────────


async def test_a_plain_request_and_a_telegram_message_that_were_stopped_are_marked_after_a_restart(chat, telegram):  # noqa: F811
    await stopped(chat, "/chat")
    running = asyncio.create_task(telegram.say(SLOW))
    await asyncio.wait_for(chat.running.wait(), 5)
    await press_stop(telegram)
    await asyncio.wait_for(running, 5)
    session, = chat.orch._channel_sessions.values()
    chat.restart()
    assert cut(await resumed(chat)) == [(SLOW, "")]
    assert cut(await resumed(chat, session)) == [(SLOW, "")]


async def test_a_turn_that_failed_is_marked_and_a_hub_that_ended_in_the_middle_leaves_the_mark(chat):
    async def breaks(on_token):
        raise ConnectionError("the model server went away")

    chat.between = breaks
    answer = await chat.post("/chat/stream", {"message": SLOW, "session_id": SID}, "1" * 32)
    assert "Eroare intern" in answer.text
    first = cut(await resumed(chat))
    assert first == [(SLOW, PART.rstrip())]
    chat.between = None
    task = asyncio.create_task(chat.post("/chat", {"message": SLOW, "session_id": SID}, "2" * 32))
    await asyncio.wait_for(chat.running.wait(), 5)
    assert cut(await resumed(chat)) == first, "one that is being answered is not called cut off"
    chat.restart()                      # the first hub never gets to say anything about it
    assert cut(await resumed(chat)) == [*first, (SLOW, "")]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("shown", ["", "The first words. "])
async def test_the_line_a_failed_model_server_leaves_is_a_reply_and_not_the_words_of_one(chat, shown):
    """The server adapters stream that line and return it, so the conversation has it already."""
    async def fails(model, prompt, system="", max_tokens=0, temperature=0, on_token=None):
        line = local_backend_degraded_reply("LM Studio", "LM Studio", ConnectionError("refused"), model=model)
        if shown:
            await on_token(shown)
        await on_token(line)
        return line

    chat.orch.llm_router.select_backend("athena", "")[0].generate_stream = fails
    assert (await chat.post("/chat/stream", {"message": "hello", "session_id": SID})).status_code == 200
    turns = await resumed(chat)
    assert turns[-1]["role"] == "assistant" and turns[-1]["content"].startswith("\u26a0\ufe0f")
    assert cut(turns) == ([("hello", shown.strip())] if shown else [])


async def test_the_first_message_of_a_conversation_that_starts_with_it_is_marked_too(chat):
    """An API key's conversation has no record before its first message is stored."""
    key = ApiKey(key_id="k1", name="laptop", owner=True, created_at=0)
    task = asyncio.create_task(run_turn(chat.orch, key, SLOW, session_id="api_1", agent_override=None, known_session=False))
    await asyncio.wait_for(chat.running.wait(), 5)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert cut(await resumed(chat, "api_1")) == [(SLOW, "")]


async def test_a_question_in_a_conversation_imported_from_another_tool_is_marked_too(chat):
    session = import_turns(chat.orch.checkpoints, source="codex", external_id="x", request_id=str(uuid.uuid4()),
                           turns=[{"role": "user", "content": "an old question", "timestamp": "2026-10-25T10:00:00+00:00"},
                                  {"role": "assistant", "content": "an old answer", "timestamp": "2026-10-25T10:01:00+00:00"}])["session_id"]
    await stopped(chat, session=session)
    chat.restart()
    turns = await resumed(chat, session)
    assert cut(turns) == [(SLOW, PART.rstrip())] and len(turns) == 3
    chat.finish.set()
    assert (await chat.say("go on", session=session))["reply"].endswith("answer")
    assert len(cut(await resumed(chat, session))) == 1


async def test_a_turn_that_was_answered_refused_or_only_a_command_is_never_marked(chat):
    for text in ("hello", "/status", "/nosuchcommand", "/plan a trip"):
        assert (await chat.say(text))["reply"], text
        assert (await chat.post("/chat/stream", {"message": text, "session_id": SID})).status_code == 200

    async def private(model, prompt, system="", max_tokens=0, temperature=0, on_token=None):
        turn_tools.mark_private()               # an answer from the owner's notes: shown, kept nowhere
        await on_token("from your private notes ")
        return "from your private notes "

    chat.orch.llm_router.select_backend("athena", "")[0].generate_stream = private
    answer = await chat.post("/chat/stream", {"message": "what do my notes say", "session_id": SID})
    assert "from your private notes" in answer.text
    last = (await chat.orch.memory.get_history(SID))[-1]
    assert (last["role"], last["content"]) == ("user", "what do my notes say"), "the answer itself is kept nowhere"

    async def refused(self, channel, agent):
        return await Orchestrator._refuse_turn(self, "Not now.")

    chat.patch.setattr(Orchestrator, "_begin_runtime_choices", refused)
    assert "Not now." in (await chat.post("/chat/stream", {"message": "x", "session_id": SID})).text
    assert cut(await resumed(chat)) == []
    rows = chat.orch.checkpoints._conn.execute("SELECT * FROM session_reply_fragments").fetchall()
    assert rows == [], "nothing is left of finished turns"


async def test_a_blank_answer_is_never_added_to_the_conversation(chat):
    await chat.say("hello")
    before = await chat.orch.memory.get_history(SID)
    for blank in ("", "  \n", None):
        await chat.orch.memory.add_turn(SID, "assistant", blank, agent_id="jarvis")
    assert await chat.orch.memory.get_history(SID) == before


async def test_a_retry_that_is_stopped_too_is_marked_where_the_chat_went_on(chat):
    await stopped(chat)
    answer = await stopped(chat, text="/retry", turn="2" * 32)
    moved = json.loads(answer.text.strip().split("\n\n")[-1].removeprefix("data: "))["session_id"]
    assert moved != SID
    assert cut(await resumed(chat, moved)) == [(SLOW, PART.rstrip())]
    assert cut(await resumed(chat)) == [(SLOW, PART.rstrip())]


@pytest.mark.parametrize("command", ["/undo", "/branch"])
async def test_a_copy_of_the_conversation_has_the_fragment_too(chat, command):
    await stopped(chat)
    await chat.say("next")
    moved = (await chat.say(command))["session_id"]
    assert moved != SID
    assert cut(await resumed(chat, moved)) == [(SLOW, PART.rstrip())]


# ── the other places that show a conversation ────────────────────────────────


async def test_the_saved_transcript_and_the_terminal_and_an_editor_say_it_too(chat, terminal):  # noqa: F811
    await stopped(chat)
    raw = (await chat.client.get(f"/sessions/{SID}/transcript", headers=OWNER)).json()
    assert cut(raw["turns"]) == [(SLOW, PART.rstrip())]
    assert cut(project_transcript(raw, SID)["turns"]) == [(SLOW, PART.rstrip())]
    portable = await chat.client.get(f"/sessions/{SID}/transcript?transfer=true", headers=OWNER)
    assert "interrupted_reply" not in portable.text and "violet" not in portable.text

    await asyncio.to_thread(terminal.switch, SID)
    await terminal.shows("the reply to your last message here was cut off: SLOW question")
    await terminal.shows("The violet notebook")

    said = []

    async def notify(session, update):
        said.append((update["sessionUpdate"], update["content"]["text"]))

    async def transcript(session):
        return raw["turns"]

    server = AcpServer(SimpleNamespace(transcript=transcript))
    server._notify = notify
    await server._replay(SimpleNamespace(id="a", hub=SID))
    assert said[0] == ("user_message_chunk", SLOW)
    assert said[1][0] == "agent_message_chunk" and said[1][1].startswith(PART.rstrip())
    assert "This reply was cut off here" in said[1][1]
