"""H116: a message Nerva took from Telegram and had not begun to answer when it stopped, or when the
line was lost again, is answered once afterwards, under the bounds and refusals of any backlog.

The adapter, its store and the gateway are the hub's; the Bot API stand-in is the one of
``test_g15_channel_reliability``, whose queue forgets what an offset confirms, like Telegram's.
"""
from __future__ import annotations

import asyncio
import email.utils
import sqlite3
import time

import httpx
import pytest

from agents.core import backup
from agents.core.channels import backfill, delivery_ledger, unbegun
from agents.core.channels import telegram as tg
from tests.test_g15_channel_reliability import (  # noqa: F401 - the fixture
    OWNER,
    FakeTelegram,
    _gated,
    _telegram,
    _until,
    quick_batches,
)


@pytest.fixture
def ledger(tmp_path, monkeypatch, quick_batches):  # noqa: F811
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(tg, "LANE_DRAIN_BUDGET", 0.01)
    before = delivery_ledger._STORE
    delivery_ledger.set_store(delivery_ledger.ReliabilityStore(tmp_path / "channel_reliability.db"))
    yield delivery_ledger.store()
    delivery_ledger._STORE.close()
    delivery_ledger.set_store(before)


def rows(store):
    return store._conn.execute("SELECT update_id, body, tries FROM unbegun").fetchall()


def bot(server, gateway):
    channel = _telegram(server, gateway.route)
    channel._pairing = gateway.pairing              # one store, as the hub hands it in
    return channel


def slow_gateway(tmp_path):
    gateway, seen = _gated(tmp_path)
    go_on, handler = asyncio.Event(), gateway.handler

    async def handled(text, **kwargs):
        await handler(text, **kwargs)
        if text == "slow":
            await go_on.wait()

    gateway.handler = handled
    return gateway, seen


@pytest.mark.parametrize("same_bot", [False, True], ids=["the hub restarts", "the bot is switched off and on"])
async def test_a_message_that_waited_behind_a_running_answer_is_answered_once_after_the_restart(
        tmp_path, ledger, monkeypatch, same_bot):
    server = FakeTelegram()
    monkeypatch.setattr(tg.TelegramChannel, "_open_client", lambda self: setattr(
        self, "client", httpx.AsyncClient(transport=httpx.MockTransport(server.handle))))
    gateway, seen = slow_gateway(tmp_path)
    first = bot(server, gateway)
    await first.start()
    server.message("slow")
    await _until(lambda: len(seen) == 1)
    server.message("and this one waits")
    server.message("/status waits too")
    await _until(lambda: len(rows(ledger)) == 2)
    assert not any(b"waits" in body for _id, body, _tries in rows(ledger)), "encrypted, and no argument of a command"
    await _until(lambda: server.queue == [])        # Telegram will not send them again
    await first.stop()

    for _start in range(2):
        again = first if same_bot else bot(server, gateway)
        await again.start()
        await _until(lambda started=again: not started._catching_up)
        await asyncio.sleep(0.06)
        await again.stop()
    assert [text for text, *_ in seen] == ["slow", "and this one waits"]
    assert [m["text"] for m in server.sent] == [backfill.COMMAND_REFUSED]
    assert rows(ledger) == []


@pytest.mark.parametrize("written", ["@nerva_bot /pair K4-CODE", "/pair K4-CODE @nerva_bot"])
async def test_of_a_command_behind_a_mention_only_the_name_is_kept_and_its_sender_is_told(
        tmp_path, ledger, monkeypatch, written):
    server = FakeTelegram()
    monkeypatch.setattr(tg.TelegramChannel, "_open_client", lambda self: setattr(
        self, "client", httpx.AsyncClient(transport=httpx.MockTransport(server.handle))))
    gateway, seen = slow_gateway(tmp_path)
    first = bot(server, gateway)
    await first.start()
    for text in ("@nerva_bot slow", written):
        server.message(text, chat_id=-5)["message"]["chat"]["type"] = "supergroup"
        await _until(lambda: len(seen) == 1)
    await _until(lambda: len(rows(ledger)) == 1)
    (number, body, _tries), = rows(ledger)
    assert "K4-CODE" not in str(unbegun.opened([(number, body)]))
    await first.stop()
    again = bot(server, gateway)
    await again.start()
    await _until(lambda: server.sent)
    await again.stop()
    assert [text for text, *_ in seen] == ["slow"] and rows(ledger) == []
    assert [(m["chat_id"], m["text"]) for m in server.sent] == [(-5, backfill.COMMAND_REFUSED)]


async def test_what_a_dead_line_interrupts_in_the_middle_of_catching_up_is_not_lost(tmp_path, ledger, monkeypatch):
    server = FakeTelegram()
    server.page_size = 1
    gateway, seen = _gated(tmp_path)
    for n in range(3):
        server.message(f"missed {n}", chat_id=100 + n, age=100 - n)
    channel = bot(server, gateway)
    pages, honest = [], channel._get_updates

    async def drops_once(timeout=25):
        pages.append(timeout)
        if len(pages) == 3:
            raise httpx.ReadError("synthetic")
        return await honest(timeout)

    async def no_wait(_delay):
        return None

    monkeypatch.setattr(channel, "_get_updates", drops_once)
    monkeypatch.setattr(tg, "_backoff_sleep", no_wait)
    await channel.start()
    await _until(lambda: len(seen) == 3)
    await channel.stop()
    assert [text for text, *_ in seen] == ["missed 0", "missed 1", "missed 2"] and rows(ledger) == []


async def test_one_message_that_cannot_be_handled_does_not_take_the_others_with_it(tmp_path, ledger, monkeypatch):
    server = FakeTelegram()
    gateway, seen = _gated(tmp_path)
    for text in ("one", "breaks", "three"):
        server.message(text, age=50)
    channel = bot(server, gateway)
    honest = channel._handle_message_content

    async def handle(msg, uid, chat_id, text, attachment, **more):
        if text == "breaks":
            raise RuntimeError("synthetic")
        await honest(msg, uid, chat_id, text, attachment, **more)

    monkeypatch.setattr(channel, "_handle_message_content", handle)
    await channel.start()
    await _until(lambda: seen)
    await channel.stop()
    assert "\n".join(text for text, *_ in seen).split() == ["one", "three"]
    assert channel.health_snapshot()["backfill"]["failed"] == 1 and rows(ledger) == []


async def test_the_bounds_hold_for_what_waited_and_only_a_known_sender_is_kept(tmp_path, ledger, monkeypatch):
    server = FakeTelegram()
    gateway, seen = slow_gateway(tmp_path)
    first = bot(server, gateway)
    await first.start()
    server.message("slow")
    await _until(lambda: len(seen) == 1)
    server.message("too old by then")
    server.message("let me in", uid=666, chat_id=OWNER)
    server.message("talk", chat_id=-5)["message"]["chat"]["type"] = "supergroup"      # not to the bot
    await _until(lambda: len(rows(ledger)) == 1)
    await first.stop()
    monkeypatch.setenv(backfill.WINDOW_ENV, "10")
    monkeypatch.setattr(tg.TelegramChannel, "_telegram_now", lambda _self: time.time() + 60)
    again = bot(server, gateway)
    await again.start()
    await _until(lambda: not again._catching_up)
    await again.stop()
    assert [text for text, *_ in seen] == ["slow"] and rows(ledger) == []
    assert again.health_snapshot()["backfill"]["skipped_stale"] == 1


async def test_an_old_command_is_refused_also_when_the_hosts_clock_is_behind(tmp_path, ledger, monkeypatch):
    server = FakeTelegram()
    gateway, seen = _gated(tmp_path)
    ahead = 600                                     # Telegram's clock, seen from this host
    server.message("/resume", age=30 - ahead)
    honest = server.handle

    async def dated(request):
        answer = await honest(request)
        answer.headers["date"] = email.utils.formatdate(time.time() + ahead, usegmt=True)
        return answer

    monkeypatch.setattr(server, "handle", dated)
    channel = bot(server, gateway)
    await channel.start()
    await _until(lambda: server.sent or seen)
    await channel.stop()
    assert seen == [] and [m["text"] for m in server.sent] == [backfill.COMMAND_REFUSED]


def test_a_message_that_ends_the_hub_before_its_turn_is_dropped_after_some_starts(ledger):
    body = unbegun.sealed({"update_id": 7, "message": {"text": "x"}})
    ledger.take_update("telegram:x", "8", 7, body)
    assert ledger.cursor("telegram:x") == "8"
    read = [unbegun.opened(ledger.left_unbegun("telegram:x")) for _ in range(unbegun.MAX_STARTS + 1)]
    assert [len(r) for r in read] == [1] * unbegun.MAX_STARTS + [0] and rows(ledger) == []
    assert unbegun.opened([(7, b"not sealed"), (8, body)]) == []


def test_a_message_that_waits_is_left_out_of_a_backup(ledger, tmp_path):
    ledger.take_update("telegram:x", "8", 7, unbegun.sealed({"update_id": 7}))
    backup._sqlite_consistent_copy(ledger.path, tmp_path / "copy" / "channel_reliability.db")
    copied = sqlite3.connect(tmp_path / "copy" / "channel_reliability.db")
    assert copied.execute("SELECT COUNT(*) FROM unbegun").fetchone() == (0,)
    assert copied.execute("SELECT value FROM cursors").fetchone() == ("8",)
    copied.close()


@pytest.mark.parametrize("text, direct, stale", [
    ("/new", False, True), ("  /approve 3", True, True), ("start over", True, True), (" start over ", True, False),
    ("restart nerva", True, True), ("restart nerva", False, False), ("please restart the gateway.", True, True),
    ("should I start over?", True, False), ("yes", True, False), ("", True, False), (None, True, False)])
def test_what_is_an_order(text, direct, stale):
    assert backfill.stale_order(text, direct=direct, resets=lambda said: said == "start over") is stale
