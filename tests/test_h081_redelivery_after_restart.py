"""H081: a reply cut off by a crash or an outage reaches its chat, once, and says so when it may
be a duplicate. Every message has a key of its own that a second try keeps.

The dying hub is a real process killed with SIGKILL (``tests/reply_hub.py``); the hub that starts
after it is this one. Where the state alone matters, "the next hub" is a new boot id over the same
store.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import subprocess  # nosec B404 - this interpreter and a file of this checkout
import sys
import time
from pathlib import Path

import pytest

from agents.core.channels import delivery_ledger, outbound_safety, redelivery, telegram, turn_key
from agents.core.channels.delivery_ledger import ReliabilityStore
from agents.core.channels.ephemeral import EphemeralReply
from tests.reply_hub import OWNER, BotApi, Hub, until

NOTE = redelivery.MAY_BE_A_DUPLICATE
REPO = Path(__file__).resolve().parents[1]
FRIEND = 8


@pytest.fixture
def api():
    server = BotApi()
    yield server
    server.close()


@pytest.fixture
def root(tmp_path, monkeypatch):
    """One data folder, whose hubs look for waiting replies without a pause."""
    monkeypatch.setattr(redelivery, "INTERVAL_S", 0.02)
    monkeypatch.setattr(telegram, "LANE_DRAIN_BUDGET", 0.05)
    monkeypatch.setattr(outbound_safety, "_known_redactor", None)
    monkeypatch.setenv("JARVIS_INBOUND_BATCH_MS", "0")
    monkeypatch.setenv("JARVIS_CHANNEL_PAIRING", "1")
    before = delivery_ledger._STORE
    delivery_ledger.set_store(ReliabilityStore(tmp_path / "channel_reliability.db"))
    yield tmp_path
    delivery_ledger._STORE.close()
    delivery_ledger.set_store(before)


def rows():
    return delivery_ledger.store().recent(50)


def kept():
    return delivery_ledger.store()._conn.execute("SELECT * FROM outbox").fetchall()


def waits_with(words):
    """Whether *words* can be read from what waits, with this hub's key."""
    bodies = delivery_ledger.store()._conn.execute("SELECT body FROM outbox").fetchall()
    return any(words in redelivery._opened(body)["text"] for body, in bodies)


def next_hub(monkeypatch, name="the next hub"):
    """What starts now is another process than the one that wrote the rows."""
    monkeypatch.setattr(delivery_ledger, "_BOOT", name)
    monkeypatch.setattr(delivery_ledger, "_pid_alive", lambda _pid: False)


async def settled(hub):
    """The channel polls and nothing waits for it any more."""
    await until(lambda: hub.telegram.health.state == "healthy")
    await until(lambda: not delivery_ledger.store().waiting("telegram"))
    await asyncio.sleep(0.1)


async def killed(root, api, at, *, streaming=False):
    """A hub process that dies by SIGKILL while it answers "is it on?"."""
    api.answer = "silence" if at == "attempting" else None
    child = subprocess.Popen(  # nosec B603 - fixed argv
        [sys.executable, "-m", "tests.reply_hub", str(root), str(api.port), at,
         "streaming" if streaming else "whole"],
        cwd=REPO, env={**os.environ, "PYTHONPATH": str(REPO)}, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    api.says("is it on?")
    try:
        if at == "attempting":
            await until(lambda: api.sent or child.poll() is not None, 60)
            (root / "taken").touch()
        await until(lambda: child.poll() is not None, 60)
    finally:
        child.kill()
        said = child.communicate()[1].decode(errors="replace")
    assert child.returncode == -9, said[-3000:]
    api.answer = None


# ── the crash ────────────────────────────────────────────────────────────────────


@pytest.mark.skipif(os.name != "posix", reason="windows-lane os-posix-api: dying without cleanup needs SIGKILL")
@pytest.mark.timeout(150)
@pytest.mark.parametrize("at", ["pending", "attempting"])
async def test_a_reply_interrupted_by_a_crash_is_delivered_after_restart_and_labelled_only_when_ambiguous(
        root, api, at):
    await killed(root, api, at)
    before = api.texts()
    assert before == ([] if at == "pending" else ["answer to is it on?"])
    assert [row["state"] for row in rows()] == [at] and rows()[0]["kept"]
    on_disk = b"".join(path.read_bytes() for path in root.glob("channel_reliability.db*"))
    assert b"answer to" not in on_disk and b"is it on" not in on_disk

    async with Hub(root, api.port) as hub:
        await until(lambda: len(api.texts()) > len(before))
        await settled(hub)
        copy = "answer to is it on?" if at == "pending" else f"{NOTE}\n\nanswer to is it on?"
        assert api.texts() == [*before, copy]
        row, = rows()
        assert row["state"] == "sent" and row["attempt"] == 2 and not row["kept"]
        assert row["error"] == ("recovered" if at == "pending" else "recovered_maybe_duplicate")
        assert kept() == []
        assert hub.answered() == ["is it on?"]                      # the model ran once, before the crash
        thread, = hub.inbox.threads()
        shown = [m["text"] for m in hub.inbox.messages(thread["thread_id"]) if m["direction"] == "out"]
        assert shown == [copy]                                       # the owner reads what the chat got

    async with Hub(root, api.port) as hub:                           # and a third start sends nothing
        await settled(hub)
    assert len(api.texts()) == len(before) + 1


@pytest.mark.parametrize("streaming", [False, True])
async def test_a_reply_the_platform_took_and_never_confirmed_waits_for_a_restart_and_is_then_labelled(
        root, api, monkeypatch, streaming):
    async with Hub(root, api.port, streaming=streaming) as hub:
        api.answer = (502, {"ok": False})
        api.says("hello")
        await until(lambda: rows() and rows()[0]["state"] == "unknown")
        api.answer = None
        await asyncio.sleep(0.2)
        assert api.texts() == [] and rows()[0]["kept"]               # not sent again while this hub runs
        assert not delivery_ledger.store().waiting("telegram")
    next_hub(monkeypatch)
    async with Hub(root, api.port, streaming=streaming) as hub:
        await until(api.texts)
        await settled(hub)
        assert hub.answered() == ["hello"]
    assert api.texts() == [f"{NOTE}\n\nanswer to hello"] and kept() == []


async def test_a_streamed_reply_has_one_receipt_and_its_whole_text_survives_a_lost_final_edit(root, api, monkeypatch):
    async with Hub(root, api.port, streaming=True, reply=lambda _text: "one two three") as hub:
        api.says("count")
        await until(lambda: rows() and rows()[0]["state"] == "sent")
        row, = rows()
        assert row["chars"] == 13 and kept() == []

        real = hub.telegram._edit_message

        async def lost(*args, **kwargs):
            await real(*args, **kwargs)
            delivery_ledger.note_unconfirmed_ack()

        monkeypatch.setattr(hub.telegram, "_edit_message", lost)
        api.says("again")
        await until(lambda: rows()[0]["state"] == "unknown")
    next_hub(monkeypatch)
    async with Hub(root, api.port) as hub:
        await until(lambda: api.texts()[-1].startswith(NOTE))
        await settled(hub)
    assert api.texts()[-1] == f"{NOTE}\n\none two three"


async def test_a_long_reply_whose_second_part_failed_comes_back_whole_and_labelled(root, api, monkeypatch):
    long = "\n\n".join(f"part {n} " + "word " * 700 for n in range(2))
    async with Hub(root, api.port, reply=lambda _text: long) as hub:
        real, calls = hub.telegram._post, []

        async def post(url, **kwargs):
            calls.append(url)
            if len(calls) >= 2:                         # and every time it is tried again
                import httpx
                raise httpx.ConnectError("no route")
            return await real(url, **kwargs)

        monkeypatch.setattr(hub.telegram, "_post", post)
        api.says("tell me")
        await until(lambda: rows() and rows()[0]["state"] == "partial")
        await asyncio.sleep(0.1)
        assert len(api.texts()) == 1                                 # part of it is there: nothing by itself yet
    next_hub(monkeypatch)
    async with Hub(root, api.port) as hub:
        await until(lambda: len(api.texts()) >= 3)
        await settled(hub)
    copy = "\n\n".join(api.texts()[1:])
    assert copy.startswith(NOTE) and "part 0" in copy and "part 1" in copy


async def test_a_draft_cancelled_before_its_text_was_final_leaves_a_closed_receipt_and_nothing_to_send(root, api):
    async with Hub(root, api.port) as hub:
        with turn_key.turn("telegram", OWNER, sender=OWNER):
            draft = hub.telegram.begin_stream(chat_id=OWNER)
            await draft.push("half a ")
            draft.abandon()
        assert [(r["state"], r["error"]) for r in rows()] == [("unknown", "turn_ended")] and kept() == []


# ── the outage without a restart ─────────────────────────────────────────────────


async def test_a_reply_that_never_left_goes_out_unlabelled_when_the_channel_is_back(root, api, monkeypatch):
    monkeypatch.setitem(delivery_ledger.TRANSIENT, "not_connected", 0.05)
    async with Hub(root, api.port) as hub:
        real = hub.telegram._post
        gone = asyncio.Event()

        async def post(url, **kwargs):
            if not gone.is_set():
                import httpx
                raise httpx.ConnectError("no route")
            return await real(url, **kwargs)

        monkeypatch.setattr(hub.telegram, "_post", post)
        api.says("ping")
        await until(lambda: rows() and rows()[0]["error"] == "not_connected")
        hub.telegram.health.retrying("network", 5)                   # as the poll loop says it
        assert api.texts() == []
        gone.set()
        await until(api.texts)
        await settled(hub)
        assert hub.answered() == ["ping"]
    row, = rows()
    assert api.texts() == ["answer to ping"] and row["state"] == "sent" and row["error"] == "recovered"


@pytest.mark.parametrize("trouble", ["flood_wait", "no_connection"])
async def test_a_streamed_reply_that_is_partly_in_the_chat_is_not_sent_again_without_the_line(
        root, api, monkeypatch, trouble):
    for kind in ("not_connected", "rate_limited"):
        monkeypatch.setitem(delivery_ledger.TRANSIENT, kind, 0.01)
    async with Hub(root, api.port, streaming=True) as hub:
        async def stream(text, channel="voice", on_token=None, agent_override=None, session_id=None):
            await on_token("nearly all of the answer")
            if trouble == "flood_wait":
                api.answer = (429, {"ok": False})
            else:
                hub.wire.down = True
            return "nearly all of the answer."

        hub.orch.handle_input_stream = stream
        api.says("hello")
        await until(lambda: rows() and rows()[0]["state"] not in ("pending", "attempting"))
        api.answer, hub.wire.down = None, False
        await until(lambda: hub.telegram.health.state == "healthy")
        await asyncio.sleep(0.2)
        assert rows()[0]["state"] == "partial" and rows()[0]["kept"]
        assert len(api.texts()) == 1 and api.texts()[0].startswith("nearly all")
    next_hub(monkeypatch)
    async with Hub(root, api.port) as hub:
        await until(lambda: len(api.texts()) == 2)
        await settled(hub)
    assert api.texts()[1:] == [f"{NOTE}\n\nnearly all of the answer."]


async def test_a_flood_wait_is_kept_and_the_reply_goes_out_after_it(root, api):
    async with Hub(root, api.port) as hub:
        api.answer = (429, {"ok": False, "parameters": {"retry_after": 1}})
        api.says("ping")
        await until(lambda: rows() and rows()[0]["error"] == "rate_limited")
        api.answer, asked = None, time.time()
        await until(api.texts)
        assert time.time() - asked > 0.6
        await settled(hub)
    assert api.texts() == ["answer to ping"]


async def test_three_tries_in_all_then_the_text_is_gone_and_the_receipt_says_failed(root, api, monkeypatch):
    monkeypatch.setitem(delivery_ledger.TRANSIENT, "rate_limited", 0.01)
    async with Hub(root, api.port) as hub:
        api.answer = (429, {"ok": False})
        api.says("ping")
        await until(lambda: rows() and rows()[0]["attempt"] == 3 and rows()[0]["state"] == "failed")
        assert kept() == []
        api.answer = None
        await settled(hub)
    assert api.texts() == []


# ── what is never sent again ─────────────────────────────────────────────────────


async def _interrupted(root, api, monkeypatch, *, chat=OWNER, **hub):
    """An answer that was about to leave when its hub ended."""
    async with Hub(root, api.port, **hub) as first:
        with monkeypatch.context() as patch:
            async def dies(*_args, **_kwargs):
                await asyncio.Event().wait()

            patch.setattr(first.telegram, "_post", dies)
            api.says("ping", chat=chat, sender=OWNER if chat < 0 else None)
            await until(lambda: kept())
    assert rows()[0]["state"] in ("attempting", "unknown")
    next_hub(monkeypatch)


@pytest.mark.parametrize("why", ["unpaired", "dead_chat", "stopped", "safe_mode", "paused", "expired", "key_gone"])
async def test_a_reply_is_not_sent_again_when_something_says_no(root, api, monkeypatch, why):
    from agents.core import estop, safe_mode

    allowed = (OWNER, FRIEND) if why == "unpaired" else (OWNER,)
    await _interrupted(root, api, monkeypatch, chat=FRIEND if why == "unpaired" else OWNER, allowed=allowed)
    store = delivery_ledger.store()
    hub = Hub(root, api.port, allowed=(OWNER,))
    if why == "unpaired":
        hub.pairing.unpair("telegram", str(FRIEND))
    elif why == "dead_chat":
        store.mark_dead("telegram", OWNER, "forbidden")
    elif why == "stopped":
        monkeypatch.setattr(estop, "is_engaged", lambda: True)
    elif why == "safe_mode":
        monkeypatch.setattr(safe_mode, "enabled", lambda: True)
    elif why == "expired":
        with store._conn:
            store._conn.execute("UPDATE outbox SET created=created-90000")
    elif why == "key_gone":
        from agents.core.security import store_seal
        monkeypatch.setattr(store_seal, "open_file", lambda stored: stored)
    async with hub:
        if why == "paused":
            hub.manager._platform_paused["telegram"] = (hub.telegram, "paused")
        await until(lambda: hub.telegram.health.state == "healthy")
        await asyncio.sleep(0.3)
        assert api.sent == []
        waits = why in ("stopped", "safe_mode", "paused")
        assert bool(kept()) is waits                                 # it waits, or its text is deleted
        if not waits:
            assert rows()[0]["error"] == {"unpaired": "recipient_not_allowed", "dead_chat": "dead_target",
                                          "expired": rows()[0]["error"], "key_gone": "copy_unreadable"}[why]
        monkeypatch.setattr(estop, "is_engaged", lambda: False)
        monkeypatch.setattr(safe_mode, "enabled", lambda: False)
        hub.manager._platform_paused.clear()
        if waits:
            await until(lambda: api.texts() == [f"{NOTE}\n\nanswer to ping"])


async def test_a_permanent_refusal_deletes_the_text_at_once(root, api):
    async with Hub(root, api.port):
        api.answer = (403, {"ok": False, "description": "Forbidden: bot was blocked by the user"})
        api.says("ping")
        await until(lambda: rows() and rows()[0]["error"] == "forbidden")
        assert kept() == [] and delivery_ledger.store().is_dead("telegram", OWNER)


async def test_deleting_the_conversation_deletes_the_reply_that_waits(root, api, monkeypatch):
    monkeypatch.setattr(redelivery, "INTERVAL_S", 60)
    async with Hub(root, api.port) as hub:
        api.answer = (502, {"ok": False})
        api.says("ping")
        await until(lambda: rows() and rows()[0]["state"] == "unknown")
        conversation, = hub.orch._channel_sessions.values()
        assert waits_with("answer to ping")
    # The hub was restarted since, so it knows no chat's conversation yet.
    hub = Hub(root, api.port)
    hub.orch.forget_channel_session("another-conversation")
    assert kept()
    hub.orch.forget_channel_session(conversation)
    assert kept() == []
    assert not waits_with("answer to ping")


async def test_deleting_the_conversation_of_a_loop_deletes_its_answer_that_waits(root, api):
    from agents.core.session_loops import _notify

    async with Hub(root, api.port) as hub:
        api.answer, hub.orch.memory = (502, {"ok": False}), None
        chat = {"channel": "telegram", "chat": str(OWNER), "sender": str(OWNER)}
        await _notify(hub.orch, "the-conversation-of-the-loop", "wakeup", chat)
        assert waits_with("wakeup")
        hub.orch.forget_channel_session("the-conversation-of-the-loop")
        assert kept() == []


async def test_a_backup_holds_the_receipt_and_not_the_waiting_text(root, api, monkeypatch, tmp_path):
    from agents.core import backup

    await _interrupted(root, api, monkeypatch)
    copy = tmp_path / "copy" / "channel_reliability.db"
    backup._sqlite_consistent_copy(delivery_ledger.store().path, copy)
    restored = sqlite3.connect(copy)
    assert restored.execute("SELECT COUNT(*) FROM outbox").fetchone() == (0,)
    assert restored.execute("SELECT COUNT(*) FROM deliveries").fetchone() == (1,)
    restored.close()
    assert kept()


async def test_two_hubs_on_one_folder_send_a_waiting_reply_once(root, api, monkeypatch):
    await _interrupted(root, api, monkeypatch)
    mine, other = delivery_ledger.store(), ReliabilityStore(root / "channel_reliability.db")
    try:
        mine.recover()
        assert mine.waiting("telegram") and other.waiting("telegram")
        assert [mine.claim_waiting("telegram") is None, other.claim_waiting("telegram") is None] == [False, True]
    finally:
        other.close()


@pytest.mark.parametrize("knows_when_it_started", [True, False])
async def test_a_reply_is_recovered_when_another_program_now_has_the_dead_hubs_pid(
        root, api, monkeypatch, knows_when_it_started):
    """After a reboot the number of the hub that died often belongs to another service."""
    await _interrupted(root, api, monkeypatch)
    monkeypatch.setattr(delivery_ledger, "_pid_alive", lambda _pid: True)
    store = delivery_ledger.store()
    with store._conn:
        store._conn.execute("UPDATE deliveries SET pid=?", (os.getppid(),))
    if knows_when_it_started:
        monkeypatch.setattr(delivery_ledger, "_started_after", lambda pid, _moment: pid == os.getppid())
    async with Hub(root, api.port) as hub:
        await until(lambda: hub.telegram.health.state == "healthy")
        if not knows_when_it_started:
            await asyncio.sleep(0.2)
            assert api.texts() == [] and kept()                      # it may be a hub at work
            with store._conn:                                        # an hour later this hub still runs
                store._conn.execute("UPDATE deliveries SET updated=updated-3700")
        await until(api.texts)
        await settled(hub)
    assert api.texts() == [f"{NOTE}\n\nanswer to ping"] and kept() == []


def test_a_program_that_started_after_the_row_was_written_did_not_write_it():
    assert delivery_ledger._started_after(os.getpid(), 1000.0) is True
    assert delivery_ledger._started_after(os.getpid(), time.time()) is False
    assert delivery_ledger._started_after(0, 1000.0) is False         # nothing to ask: the pid stands


async def test_a_reply_that_named_a_file_comes_back_without_the_file_or_its_path(root, api, monkeypatch):
    await _interrupted(root, api, monkeypatch, reply=lambda _text: "Here it is.\nMEDIA: /srv/private/report.pdf")
    async with Hub(root, api.port) as hub:
        await until(api.texts)
        await settled(hub)
    assert api.texts() == [f"{NOTE}\n\nHere it is.\n[file of this reply, not attached to this copy: report.pdf]"]


async def test_a_reply_in_a_topic_goes_back_to_that_topic_and_only_while_the_room_is_allowed(root, api, monkeypatch):
    from agents.core.channels.group_policy import GroupPolicy

    room = -100200
    async with Hub(root, api.port) as first:
        first.telegram.group_policy = GroupPolicy(require_mention=False)
        real, first.telegram._post = first.telegram._post, lambda *_a, **_k: asyncio.Event().wait()
        api.says("ping", chat=room, sender=OWNER, message_thread_id=5, is_topic_message=True)
        await until(kept)
        first.telegram._post = real
    next_hub(monkeypatch)
    async with Hub(root, api.port) as hub:
        await until(lambda: api.texts(room))
        await settled(hub)
        body, = [b for b in api.sent if b["chat_id"] == room]
        assert body["message_thread_id"] == 5 and body["text"].startswith(NOTE)
        hub.telegram.group_policy = GroupPolicy(allowed_chat_ids=frozenset({"-1"}))
        assert hub.telegram.may_receive(room, str(OWNER), 5) is False


# ── one key per message, everywhere ──────────────────────────────────────────────


@pytest.mark.parametrize("streaming", [False, True])
async def test_the_same_update_delivered_twice_gets_one_reply(root, api, streaming):
    async with Hub(root, api.port, streaming=streaming) as hub:
        update = api.says("ping")
        await until(lambda: rows() and rows()[0]["state"] == "sent")
        await hub.telegram._handle_update(json.loads(json.dumps(update)))
        await until(lambda: len(hub.answered()) == 2)
        await until(lambda: rows()[0]["state"] == "skipped")
        api.says("ping")                                             # the same words, asked again
        await until(lambda: len(api.texts()) == 2)
    assert [row["error"] for row in rows()] == [None, "duplicate", None]


async def _reply(hub):
    hub.api.says("ping")


async def _several_messages_of_one_turn(hub):
    with turn_key.turn("telegram", OWNER, sender=OWNER):
        for text in ("one", "two"):
            assert await hub.manager.send("telegram", text, chat_id=OWNER)


async def _named_send(hub):
    from agents.core.channels.outbound import send_to_target

    hub.orch.channels["telegram"] = hub.telegram
    hub.orch._runtime_settings["autonomy.owner_chat_id"] = str(OWNER)
    hub.orch.get_setting = lambda key, default=None: hub.orch._runtime_settings.get(key, default)
    assert (await send_to_target(hub.orch, "telegram", "from the shell"))["ok"]


async def _loop_reply(hub):
    from agents.core.session_loops import _deliver

    assert await _deliver(hub.orch, {"channel": "telegram", "chat": str(OWNER), "sender": str(OWNER)}, "wakeup")


async def _escalation(hub):
    from agents.core.autonomy.escalation import EscalationRouter

    class Owned:                                                      # as the coordinator binds the owner chat
        async def send(self, message):
            return await hub.telegram.send(message, chat_id=OWNER)

    assert (await EscalationRouter({"telegram": Owned()}).escalate("look at this"))["delivered"] == ["telegram"]


async def _brief(hub):
    assert await hub.telegram.send("the morning brief", chat_id=OWNER)


async def _card(hub):
    assert await hub.telegram.send_card(OWNER, {"text": "Approve?", "reply_markup": {"inline_keyboard": []}})


async def _file(hub):
    from agents.core.channels.media_delivery import DeliverableFile

    file = DeliverableFile(**{**dict.fromkeys(DeliverableFile.__dataclass_fields__, ""), "name": "a.txt",
                              "data": b"words", "mime": "text/plain"})
    assert await hub.telegram.send_file(OWNER, file)


async def _governed(hub):
    assert await hub.manager.send_channel_reply("telegram", "approved words", chat_id=OWNER)


@pytest.mark.parametrize("send,count", [
    (_reply, 1), (_several_messages_of_one_turn, 2), (_named_send, 1), (_loop_reply, 1), (_escalation, 1),
    (_brief, 1), (_card, 1), (_file, 1), (_governed, 1)])
async def test_every_way_out_writes_one_receipt_with_a_key_of_its_own(root, api, send, count):
    async with Hub(root, api.port) as hub:
        hub.api = api
        await until(lambda: hub.telegram.health.state == "healthy")
        await send(hub)
        await until(lambda: len(api.sent) == count)
        await until(lambda: [row["state"] for row in rows()] == ["sent"] * count)
    keys = [key for key, in delivery_ledger.store()._conn.execute("SELECT key FROM deliveries")]
    assert all(re.fullmatch(r"(turn|send):[0-9a-f]{32}(:reply|:note-\d)?", key) for key in keys)
    assert len(set(keys)) == count and kept() == []


async def test_a_send_whose_caller_is_told_the_outcome_is_never_repeated_by_itself(root, api, monkeypatch):
    async with Hub(root, api.port) as hub:
        api.answer = (502, {"ok": False})
        with turn_key.turn("telegram", OWNER, sender=OWNER):
            from agents.core.channels.outbound import send_to_target

            hub.orch.get_setting = lambda key, default=None: {"autonomy.owner_chat_id": str(OWNER)}.get(key, default)
            assert not (await send_to_target(hub.orch, "telegram", "from a tool"))["ok"]
            assert not await hub.manager.send("telegram", EphemeralReply("a passing notice"), chat_id=OWNER)
        assert not await hub.manager.send_channel_reply("telegram", "approved words", chat_id=OWNER)
        assert not await hub.telegram.send_card(OWNER, {"text": "Approve?"})
        assert len(rows()) == 4 and kept() == []


async def test_more_replies_than_the_protected_budget_never_silence_the_chat(root, monkeypatch):
    monkeypatch.setattr(delivery_ledger, "MAX_PROTECTED_KEYED_ROWS", 2)
    monkeypatch.setattr(delivery_ledger, "MAX_ROWS", 4)
    store = delivery_ledger.store()
    for number in range(9):
        delivery = store.open_delivery("telegram", OWNER, "x", key=f"turn:{number}:reply", auto=True)
        assert delivery.send
        delivery.finished(True)
    assert len(rows()) == 4 and store.receipt_snapshot()["retention"]["protected_count"] == 0


async def test_a_reply_still_goes_out_when_its_text_cannot_be_encrypted_or_recorded(root, api, monkeypatch):
    from agents.core.security import store_seal

    async with Hub(root, api.port) as hub:
        with monkeypatch.context() as patch:
            patch.setattr(store_seal, "_own_mark", lambda **_kw: (_ for _ in ()).throw(OSError("no key")))
            api.says("one")
            await until(lambda: api.texts() == ["answer to one"])
        monkeypatch.setattr(delivery_ledger, "store", lambda: None)
        api.says("two")
        await until(lambda: len(api.texts()) == 2)
        assert hub.answered() == ["one", "two"]


async def test_the_owners_receipts_say_what_waits_and_never_the_words(root, api, monkeypatch):
    from types import SimpleNamespace

    from agents.core.routers import integrations

    await _interrupted(root, api, monkeypatch)
    monkeypatch.setattr(integrations, "get_orch", lambda: SimpleNamespace(channel_manager=None, channels={}))
    said = json.loads((await integrations.channels_deliveries()).body)
    assert said["deliveries"][0]["kept"] is True and "answer to" not in json.dumps(said)
    assert said["resend"] == {"kept_count": 1, "keep_seconds": 86400, "max_attempts": 3}


def test_a_ledger_of_an_earlier_version_is_read_and_its_rows_stay(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE deliveries (id TEXT PRIMARY KEY, channel TEXT NOT NULL, target TEXT NOT NULL, key TEXT, "
                "state TEXT NOT NULL, attempt INTEGER NOT NULL, error TEXT, chars INTEGER NOT NULL, pid INTEGER NOT "
                "NULL, boot TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL)")
    old.execute("INSERT INTO deliveries VALUES ('a','telegram','7',NULL,'attempting',1,NULL,3,1,'then',?,?)",
                (time.time(), time.time() - 9000))
    old.commit()
    old.close()
    store = ReliabilityStore(path)
    assert store.recover(alive=lambda _pid: False) == {"failed": 0, "unknown": 1}
    assert store.get("a")["state"] == "unknown" and not store.waiting("telegram")
    store.close()
