"""H412 — a compaction says what it is doing while it runs, and what came of it.

``/compress`` typed at the two doors people use (``POST /chat/stream`` for the console and
``nerva chat``, Telegram), and the compactions a turn makes by itself. Real orchestrator, real
history on disk; the model and Telegram's HTTP API are the only stand-ins.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from agents import web
from agents.core import settings_db
from tests.test_h064_lifecycle_commands import (  # noqa: F401 - fixtures
    Web,
    cockpit,
    door,
    household,
    rig,
    state,
    telegram,
)
from tests.test_h379_background_routes import hub, store  # noqa: F401 - fixtures
from tests.test_h390_compaction_lineage import _long, talk  # noqa: F401 - fixtures

SUMMARY = "They chose the green boat."


def _request(owner=True):
    from starlette.requests import Request

    key, value = (b"x-admin-token", b"owner-secret") if owner else (b"x-user-token", b"guest-secret")
    return Request({"type": "http", "method": "POST", "path": "/chat/stream", "query_string": b"",
                    "headers": [(key, value)], "client": ("192.0.2.10", 4000)})


async def _events(message, session, owner=True):
    """The frames of one streamed turn, each as it leaves the hub."""
    answer = await web.chat_stream(web.ChatRequest(message=message, session_id=session), _request(owner))
    async for chunk in answer.body_iterator:
        if chunk.startswith("data: "):
            yield json.loads(chunk[6:])


async def _streamed(message, session, owner=True):
    events = [event async for event in _events(message, session, owner)]
    return [event["status"] for event in events if event["type"] == "status"], events[-1]


async def _fill(orch, count=6, session="s"):
    for number in range(count):
        await orch.memory.add_turn(session, "user", f"question {number} " + "boat " * 200)
        await orch.memory.add_turn(session, "assistant", f"reply {number} " + "sea " * 200, agent_id="athena")


async def _summary(prompt):
    return SUMMARY


# ── /compress ────────────────────────────────────────────────────────────────


async def test_compress_says_each_step_while_it_runs_and_then_what_it_did(cockpit, rig):  # noqa: F811
    orch, writing, go_on = rig.orch, asyncio.Event(), asyncio.Event()

    async def slow(prompt):
        writing.set()
        await go_on.wait()
        return SUMMARY

    orch._compression_summarizer = lambda: slow
    await _fill(orch)
    before = await orch.memory.get_history("s")
    lines, frames = [], _events("/compress --keep 2", "s")
    async for event in frames:
        assert event["type"] in ("start", "status"), "nothing of the answer is there yet"
        if event["type"] == "status":
            lines.append(event["status"])
            if event["status"]["phase"] == "summarising":
                break
    # The summary is still being written: what was said so far reached the reader before it.
    await asyncio.wait_for(writing.wait(), 5)
    assert [line["phase"] for line in lines] == ["started", "summarising"]
    assert all(line["kind"] == "compaction" and "outcome" not in line for line in lines)
    assert "older 8 messages" in lines[0]["text"] and "last 2 exchanges" in lines[0]["text"]
    go_on.set()
    rest = [event async for event in frames]
    done = [event["status"] for event in rest if event["type"] == "status"]
    assert [line["phase"] for line in done] == ["saving", "done"] and done[-1]["outcome"] == "compacted"
    end = rest[-1]
    assert end["type"] == "end" and end["text"].startswith("Compressed, about "), end["text"]
    was, now = (int(part.replace(",", "")) for part in end["text"].split("about ")[1].split(" tokens")[0].split(" → "))
    assert now < was and "with the local model" in end["text"]
    assert await orch.memory.get_history("s") == before, "the full conversation is still as it was"
    kept = await orch.memory.get_history(end["session_id"])
    assert SUMMARY in kept[0]["content"] and len(kept) == 5


async def _down(prompt):
    raise RuntimeError("HTTP 500 from the local server")


async def _no_checkpoint(evicted, turns):
    from agents.core.memory.precompress import CheckpointAborted

    raise CheckpointAborted("archive failed the pre-compress checkpoint: OSError")


@pytest.mark.parametrize("case", ["no_op", "fallback", "aborted", "refused"])
async def test_the_answer_tells_a_no_op_an_abort_a_refusal_and_a_fallback_apart(cockpit, rig, case):  # noqa: F811
    orch = rig.orch
    orch._compression_summarizer = lambda: _down if case == "fallback" else _summary
    if case == "refused":
        for number in range(3):          # nothing a summary could make shorter
            await orch.memory.add_turn("s", "user", f"q{number}")
            await orch.memory.add_turn("s", "assistant", f"a{number}", agent_id="athena")
    else:
        await _fill(orch, 2 if case == "no_op" else 5)
    if case == "aborted":
        settings_db.put_category("memory", {"compression_checkpoint_required": True})
        rig.monkeypatch.setattr("agents.core.orchestrator._precompress_checkpoint", lambda orch, sid: _no_checkpoint)
        rig.monkeypatch.setattr("agents.core.orchestrator._checkpoint_comes_first", lambda orch: True)
    before = await orch.memory.get_history("s")
    lines, end = await _streamed("/compress --keep 2", "s")
    opening = {"no_op": "Nothing to compress: ", "fallback": "Compressed with a fallback, about ",
               "aborted": "Compression aborted: ", "refused": "Compression refused: "}
    assert end["text"].startswith(opening[case]), end["text"]
    assert lines[-1]["phase"] == "done" and lines[-1]["outcome"] == case
    assert [line["phase"] for line in lines].count("done") == 1
    if case == "fallback":
        assert "The summary model failed" in end["text"] and "a fixed digest" in end["text"]
        assert [line["phase"] for line in lines] == ["started", "summarising", "digest", "saving", "done"]
        assert end["session_id"] != "s"
    else:
        assert "Nothing changed." in end["text"] and end["session_id"] == "s"
        # The command and its answer are the only new rows; what was said is as it was.
        assert (await orch.memory.get_history("s"))[:len(before)] == before
    if case == "aborted":
        assert [line["phase"] for line in lines] == ["started", "checkpoint", "done"]
        assert "OSError" in end["text"]
    if case == "no_op":
        assert len(lines) == 1, "it never said that it started"


async def test_a_conversation_that_cannot_be_moved_is_a_refusal_in_the_same_words(cockpit, rig):  # noqa: F811
    from agents.core.acp.sessions import PREFIX
    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal

    orch, asked = rig.orch, []
    orch._compression_summarizer = lambda: asked.append(1)
    await _fill(orch)
    with rig.monkeypatch.context() as other:
        other.setattr("agents.core.session_commands.imported", lambda orch, sid: True)
        lines, end = await _streamed("/compress --keep 2", "s")
    assert end["text"].startswith("Compression refused: this conversation holds history imported"), end["text"]
    assert [(line["phase"], line["outcome"]) for line in lines] == [("done", "refused")]
    assert lines[0]["text"].startswith("Compression refused: ")
    owner = bind_turn_principal(Principal(channel="web", sender=None, admin=True))
    try:
        editors = await orch._change_direct_session("/compress", "web", f"{PREFIX}0123456789abcdef")
    finally:
        reset_turn_principal(owner)
    assert editors.startswith("Compression refused: an editor holds this conversation"), editors
    assert asked == [] and editors.endswith("Nothing changed.")


async def test_a_telegram_chat_with_no_conversation_has_nothing_to_compress(telegram):  # noqa: F811
    reply = await telegram.say("/compress")
    assert reply.startswith("Nothing to compress: ") and "Nothing changed." in reply, reply


async def test_a_copy_that_cannot_be_saved_ends_as_an_abort_and_leaves_nothing_behind(door, rig):  # noqa: F811
    orch = rig.orch
    orch._compression_summarizer = lambda: _summary
    for number in range(4):
        await door.say(f"question {number} " + "boat " * 200)
    sid, _count = state(await door.say("/status"))
    before = set(orch.memory.conversation.sessions)

    async def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    with rig.monkeypatch.context() as broken:
        broken.setattr("agents.core.session_copy.copy_turns", full)
        reply = await door.say("/compress --keep 2")
    assert reply.startswith("Compression aborted: ") and "Nothing changed." in reply, reply
    assert set(orch.memory.conversation.sessions) == before
    assert state(await door.say("/status"))[0] == sid


async def test_stop_while_the_summary_is_written_leaves_the_conversation_as_it_was(cockpit, rig):  # noqa: F811
    from agents.core import turn_interrupts

    orch, writing = rig.orch, asyncio.Event()

    async def never(prompt):
        writing.set()
        await asyncio.Event().wait()

    orch._compression_summarizer = lambda: never
    await _fill(orch)
    before, sessions = await orch.memory.get_history("s"), set(orch.memory.conversation.sessions)
    turn = asyncio.create_task(_streamed("/compress --keep 2", "s"))
    await asyncio.wait_for(writing.wait(), 5)
    stopped = await cockpit.http.post("/chat/interrupt", headers={"X-Admin-Token": "owner-secret"},
                                      json={"session_id": "s"})
    assert stopped.status_code == 200, stopped.text
    lines, end = await asyncio.wait_for(turn, 5)
    assert any(row["code"] == turn_interrupts.NOTICE_CODE for row in end["notices"])
    assert end["session_id"] == "s" and set(orch.memory.conversation.sessions) == sessions
    assert await orch.memory.get_history("s") == before
    assert "done" not in [line["phase"] for line in lines]
    orch._compression_summarizer = lambda: _summary
    assert (await cockpit.say("/compress --keep 2")).startswith("Compressed, about ")


async def test_a_guest_neither_compresses_nor_reads_how_long_the_conversation_is(cockpit, rig):  # noqa: F811
    household(rig.orch)                  # a guest who may write in the owner's conversation
    await _fill(rig.orch)
    lines, end = await _streamed("/compress --keep 2", "s", owner=False)
    assert lines == [] and end["session_id"] == "s"
    assert "admin-only" in end["text"] or "owner command" in end["text"]


async def test_on_telegram_the_steps_are_shown_in_the_message_that_becomes_the_answer(telegram, rig):  # noqa: F811
    orch = telegram.orch
    seen = []

    async def local(prompt):
        for _ in range(20):              # the frame goes out beside the work
            await asyncio.sleep(0)
        seen.extend(words for _chat, words in telegram.shown.values())
        return SUMMARY

    orch._compression_summarizer = lambda: local
    for number in range(5):
        await telegram.say(f"question {number} " + "boat " * 200)
    messages = len(telegram.shown)
    reply = await telegram.say("/compress --keep 2")
    assert any("Compressing this conversation" in words for words in seen), "shown while the model writes"
    assert reply.startswith("Compressed, about ") and "Compressing this" not in reply
    assert len(telegram.shown) == messages + 1, "one message: the steps are replaced by the answer"
    assert state(reply)[1] == 2


# ── a compaction a turn makes by itself ──────────────────────────────────────


async def _turn(talk, text, session="conv-1"):  # noqa: F811
    talk.monkeypatch.setattr(web, "orch", talk.orch)
    return await _streamed(text, session)


async def test_a_turn_that_compacts_says_so_before_its_answer(hub, talk):  # noqa: F811
    hub.on(compression_summarizer=True)
    lines, end = await _turn(talk, "What is on the first shelf?")
    assert end["text"].startswith("Reply ")
    phases = [line["phase"] for line in lines]
    assert phases[-2:] == ["summarising", "done"] and phases.count("done") == 1
    assert lines[-1]["outcome"] == "compacted" and "older messages" in lines[-1]["text"]

    talk.summary = RuntimeError("down")
    talk.n += 1
    lines, _end = await _turn(talk, _long(talk.n))
    assert lines[-1]["outcome"] == "fallback" and "The summary model failed" in lines[-1]["text"]

    hub.on(compression_max_tokens=100_000)
    talk.orch.__dict__.pop("_ctx_summary_cache", None)
    lines, _end = await _turn(talk, "And now?")
    assert lines == [], "a turn that compacts nothing says nothing"


async def test_folding_older_replies_after_the_answer_is_said_too(hub, talk):  # noqa: F811
    hub.on(compression_micro_compact=True, compression_summarizer=True, compression_max_tokens=8000)
    lines, end = await _turn(talk, "What is on the first shelf?")
    assert end["text"].startswith("Reply ")
    assert [line["phase"] for line in lines] == ["summarising", "done"]
    assert lines[-1]["outcome"] == "compacted"


# ── who reads the lines ──────────────────────────────────────────────────────


def test_a_page_that_comes_back_gets_only_the_last_line():
    from agents.core.chat_reconnect import _Head

    head = _Head()
    for event in ({"type": "start", "agent": "jarvis"}, {"type": "status", "status": {"text": "one"}},
                  {"type": "status", "status": {"text": "two"}}, {"type": "token", "text": "Hello"}):
        head.add(f"id: 1\ndata: {json.dumps(event)}\n\n".encode())
    shown = head.replay()["events"]
    assert [event["type"] for event in shown] == ["start", "status", "token"]
    assert shown[1]["status"] == {"text": "two"}


def test_nerva_chat_prints_each_line_as_it_comes(tmp_path, monkeypatch):
    from agents.cli import repl as terminal
    from tests.test_h223_terminal_client import StreamHub, _repl

    desk = StreamHub([
        {"type": "start", "agent": "jarvis"},
        {"type": "status", "status": {"kind": "compaction", "phase": "started", "text": "Compressing \x1b[2Jthis"}},
        {"type": "status", "status": "not a row"},
        {"type": "status", "status": {"kind": "compaction", "phase": "done", "outcome": "no_op", "text": "All done"}},
        {"type": "end", "text": "Compressed.", "session_id": "s", "notices": [], "pending_approvals": []}])
    chat, _hub, out, err = _repl(tmp_path, monkeypatch, desk)
    chat.run_turn(terminal.Outgoing("/compress"))
    assert out.getvalue() == "Compressed.\n", "the answer is the answer alone"
    assert [line for line in err.getvalue().splitlines() if line.startswith("  ⋯")] == ["  ⋯ Compressing [2Jthis"]
    assert "\x1b" not in err.getvalue() and "not a row" not in err.getvalue()


def test_a_line_said_outside_a_chat_or_after_its_turn_goes_nowhere():
    from agents.core import turn_status

    heard = []
    assert turn_status.say("compaction", "started", "x") is False
    with turn_status.listening(heard.append) as ear:
        assert turn_status.say("compaction", "started", "x") is True
        assert turn_status.unfinished("compaction")
    ear.hear("compaction", "done", "late", "")
    assert [row["text"] for row in heard] == ["x"]
