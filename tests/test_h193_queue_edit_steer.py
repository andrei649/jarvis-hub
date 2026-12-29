"""H193 — while a reply runs, the next message is queued, edited and the reply is steered.

The doors are the ones of ``test_h060_hold_after_stop``: the chat routes, Telegram and the terminal
over a real orchestrator with real checkpoints; only the model and Telegram's HTTP API are stand-ins.
"""
import asyncio
import json

import pytest

from agents.core import held_input
from tests.test_h060_hold_after_stop import (  # noqa: F401 - fixtures
    GUEST,
    LONG,
    SID,
    hub,
    rig,
    telegram,
    terminal,
    texts,
)
from tests.test_h140_reattach_after_reload import instance_of


async def queued(hub, text, number="8", agent="athena"):  # noqa: F811
    """A message the page queues while a reply runs."""
    kept = await hub.post("/chat/held", {"session_id": SID, "expected_session_instance": instance_of(hub, SID),
                                         "text": text, "agent": agent, "request_id": number * 32})
    assert kept.status_code == 200, kept.text
    return kept.json()["held"]["id"]


async def edited(hub, ident, was, text, **more):  # noqa: F811
    return await hub.post(f"/chat/held/{ident}/edit", {"session_id": SID, "was": was, "text": text}, **more)


async def test_a_queued_message_is_edited_while_a_reply_runs_and_only_the_new_words_are_sent_once(hub):  # noqa: F811
    running = await hub.begin()
    ident = await queued(hub, "call the bank")
    answer = await edited(hub, ident, "call the bank", "call the bank at nine\nand the notary")
    assert answer.status_code == 200 and answer.json()["ok"] is True
    assert texts(answer.json()) == [(1, "call the bank at nine\nand the notary", "held")]
    # The reply that runs takes guidance meanwhile, and the queue stays as it is.
    steered = await hub.post("/chat/steer", {"message": "in euros", "turn_id": "1" * 32})
    assert steered.status_code == 200 and steered.json()["steering"]["position"] == 1
    assert not running.done() and hub.asked == [LONG]
    hub.finish.set()
    await running

    old = await hub.post("/chat", {"session_id": SID, "held_id": ident, "message": "call the bank", "agent": "athena"})
    assert old.status_code == 409 and old.json()["detail"] == "held_message_changed"
    hub.restart()
    words = "call the bank at nine\nand the notary"
    assert (await hub.say(words, held_id=ident, agent="athena"))["reply"].endswith("answer")
    late = await edited(hub, ident, words, "call nobody")
    assert late.status_code == 409 and late.json()["held"]["state"] == "already_sent"
    assert (await hub.say(words, held_id=ident, agent="athena"))["held"]["state"] == "already_sent"
    assert hub.asked == [LONG, words] and (await hub.held())["items"] == []


async def test_an_edit_and_a_send_at_the_same_moment_end_in_one_of_the_two(hub):  # noqa: F811
    await hub.say("hello")
    for number in "2345":
        ident = await queued(hub, "old words", number)
        edit, send = await asyncio.gather(
            edited(hub, ident, "old words", "new words"),
            hub.post("/chat", {"session_id": SID, "held_id": ident, "message": "old words", "agent": "athena"}))
        sent = send.status_code == 200 and "held" not in send.json()
        assert edit.status_code in (200, 409) and sent != (edit.status_code == 200), (edit.text, send.text)
        assert hub.asked.count("old words") == (1 if sent else 0) and "new words" not in hub.asked
        hub.asked.clear()
        if not sent:
            await hub.post(f"/chat/held/{ident}/drop", {"session_id": SID})


async def test_a_send_that_waits_behind_the_reply_does_not_run_once_the_message_was_edited(hub):  # noqa: F811
    running = await hub.begin()
    ident = await queued(hub, "old words")
    arrived, early = asyncio.Event(), held_input.Entry.early
    hub.patch.setattr(held_input.Entry, "early", lambda entry, session: (arrived.set(), early(entry, session))[1])
    send = asyncio.create_task(hub.say("old words", held_id=ident, agent="athena"))   # another window, before the edit
    await asyncio.wait_for(arrived.wait(), 4)
    assert (await edited(hub, ident, "old words", "new words")).status_code == 200
    hub.finish.set()
    await running
    refused = await send
    assert refused["held"]["state"] == "changed" and "not sent" in refused["reply"]
    assert texts(await hub.held()) == [(1, "new words", "held")] and hub.asked == [LONG]
    assert (await hub.say("new words", held_id=ident, agent="athena"))["reply"].endswith("answer")
    assert hub.asked == [LONG, "new words"]


async def test_an_edit_made_from_words_that_changed_meanwhile_is_refused_and_changes_nothing(hub):  # noqa: F811
    await hub.say("hello")
    ident = await queued(hub, "pay 10")
    assert (await edited(hub, ident, "pay 10", "pay 20")).status_code == 200
    stale = await edited(hub, ident, "pay 10", "pay 30")          # another window still shows the first words
    assert stale.status_code == 409 and stale.json()["held"]["state"] == "changed"
    assert texts(stale.json()) == [(1, "pay 20", "held")]


@pytest.mark.parametrize("text,status", [("   ", 409), ("/status", 409), ("", 422), ("x" * 4097, 422)])
async def test_an_edit_that_could_not_wait_or_be_sent_is_refused(hub, text, status):  # noqa: F811
    await hub.say("hello")
    ident = await queued(hub, "keep me")
    assert (await edited(hub, ident, "keep me", text)).status_code == status
    assert texts(await hub.held()) == [(1, "keep me", "held")]


async def test_another_sign_in_cannot_edit_it_and_the_record_holds_no_words(hub):  # noqa: F811
    await hub.say("hello")
    ident = await queued(hub, "very private words")
    setting = hub.orch.get_setting
    hub.orch.get_setting = lambda key, default=None: "shared" if key == "memory.guest_conversations" else setting(key, default)
    assert (await edited(hub, ident, "very private words", "changed by a guest", who=GUEST)).status_code == 404
    assert (await edited(hub, "f" * 32, "very private words", "no such message")).status_code == 404
    assert texts(await hub.held()) == [(1, "very private words", "held")]
    assert (await edited(hub, ident, "very private words", "other private words")).status_code == 200
    written = json.loads((hub.tmp / "intent.json").read_text(encoding="utf-8"))
    entry, = [entry for entry in written if entry["action"] == "chat.held.edit"]
    assert entry["metadata"]["number"] == 1 and "private words" not in json.dumps(written)


async def test_a_credential_typed_into_an_edit_is_encrypted_on_disk(hub):  # noqa: F811
    await hub.say("hello")
    secret = "Zq9Walker7" * 4
    ident = await queued(hub, "deploy")
    assert (await edited(hub, ident, "deploy", f"deploy with sk-ant-{secret}")).status_code == 200
    hub.orch.checkpoints._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    assert [path.name for path in hub.tmp.rglob("*") if path.is_file() and secret.encode() in path.read_bytes()] == []


async def beside(telegram, text):  # noqa: F811
    """What Telegram answers to *text* while a reply is still being written there (``say`` waits for it)."""
    before, telegram.received = set(telegram.shown), telegram.received + 1
    await asyncio.wait_for(telegram.channel._handle_update({"message": {
        "message_id": 900 + telegram.received, "from": {"id": 42}, "chat": {"id": 42, "type": "private"}, "text": text}}), 4)
    for _ in range(200):
        if new := [words for number, (_, words) in telegram.shown.items() if number not in before]:
            return "\n".join(new)
        await asyncio.sleep(0.01)
    raise AssertionError(f"no answer to {text!r} beside the running reply")


async def test_queue_edit_changes_it_from_telegram_while_the_reply_still_runs(hub, telegram):  # noqa: F811
    running = asyncio.create_task(telegram.say(LONG))
    await asyncio.wait_for(hub.running.wait(), 4)
    session, = hub.orch._channel_sessions.values()
    assert "Held, not sent (#1)" in await beside(telegram, "/queue hold call the bank")
    said = await beside(telegram, "/queue edit 1 call the bank at nine,\nthen the notary")
    assert said.startswith("Changed message #1.") and not running.done()
    assert texts(await hub.held(session)) == [(1, "call the bank at nine,\nthen the notary", "held")]
    assert "Use /queue" in await beside(telegram, "/queue edit 1")
    assert "No message #7" in await beside(telegram, "/queue edit 7 words")
    assert "command does not wait" in await beside(telegram, "/queue edit 1 /status")
    hub.finish.set()
    await asyncio.wait_for(running, 4)
    assert (await telegram.say("/queue send 1")).endswith("answer")
    assert hub.asked == [LONG, "call the bank at nine,\nthen the notary"]


async def test_telegram_does_not_change_a_message_for_a_strictly_local_agent(hub, telegram):  # noqa: F811
    await telegram.say("hello")
    session, = hub.orch._channel_sessions.values()
    held_input.hold(hub.orch, session, "owner", "my blood results", agent="frigga", surface="web")
    said = await telegram.say("/queue edit 1 other words")
    assert "Nerva's own window or terminal" in said and "blood" not in said
    assert texts(await hub.held(session)) == [(1, "my blood results", "held")]


async def test_the_terminal_edits_a_message_on_the_hub_at_once_while_a_reply_runs(hub, terminal):  # noqa: F811
    await hub.say("hello")
    ident = await queued(hub, "call the bank")
    terminal.submit(LONG)
    await asyncio.wait_for(hub.running.wait(), 5)
    await asyncio.to_thread(terminal.local, "/queue edit #1 call the bank at nine")
    await terminal.shows("changed message #1 on the hub")
    assert texts(await hub.held()) == [(1, "call the bank at nine", "held")]
    await asyncio.to_thread(terminal.local, "/queue edit #9 nothing")
    await terminal.shows("no message #9 waits on the hub")
    await asyncio.to_thread(terminal.local, "/queue edit #1")
    await terminal.shows("usage: /queue edit #N <new words>")
    hub.finish.set()
    assert ident == (await hub.held())["items"][0]["id"]
