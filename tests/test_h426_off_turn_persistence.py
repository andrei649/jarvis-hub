"""H426 — a chat turn does not wait for a slow disk, and stopping the hub writes what is queued.

The transcript was written inside the turn, with the conversation's locks held: a disk that did
not answer held the reply, and every other conversation with it. What a turn leaves behind (its
checkpoint, its costs, the audit line, living memory) was a chain of awaits in the turn too, so
one store that raised lost the reply and every record after it. Now one worker writes the
messages in order, the records follow as isolated steps, and the hub's stop gives both a bounded
time and says what it did not get done.

Everything here goes through the hub's own entry points (a chat turn, plain and streamed, ``/new``,
the permanent delete, the forget, ``stop_channels``) with a real orchestrator and real files; only the
model's answer is fake and the disk is slowed down. "After a restart" is a fresh memory on the same files.

The disk stalls where a real one does: inside the write of the snapshot's own file, inside a commit
of the session database (with that store's lock held), inside the write of the cost record. A stall
in front of those would pass while the product holds a lock every chat needs.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))
sys.path.insert(0, str(repo_root / "tests"))

from golden_harness import make_golden_orchestrator  # noqa: E402

from agents.core import after_turn, lifecycle_budget, own_messages, session_access  # noqa: E402
from agents.core.commands import Principal  # noqa: E402
from agents.core.memory import interrupted, persist_lane, persistence  # noqa: E402
from agents.core.memory.conversation import ConversationMemory  # noqa: E402
from agents.core.orchestrator import bind_turn_principal, reset_turn_principal  # noqa: E402
from agents.core.persistence import private_file  # noqa: E402

pytestmark = pytest.mark.asyncio(loop_scope="module")
SOON = 30.0     # nothing here is waited for longer
STALL = 12.0    # a stalled write ends by itself after this, so a test that is held fails and does not hang
PROMPT = 6.0    # a reply or the event loop held by a stalled write takes at least twice this


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def booted(tmp_path_factory):
    before = dict(os.environ)
    with pytest.MonkeyPatch.context() as patch:
        orch, fake = await make_golden_orchestrator(patch, tmp_path_factory.mktemp("off_turn"))
        yield orch, fake
    os.environ.clear()
    os.environ.update(before)


class Disk:
    """The disk under the conversations' files: it can stop answering, or answer with an error. The
    first thing any private file write does is make its scratch file, whoever asked for it and
    whatever lock is held by then."""

    def __init__(self, patch):
        self.go = threading.Event()
        self.go.set()
        self.error = None
        self.waiting = threading.Event()
        self.only = ""
        self.saved = []
        allocate, reindex = private_file._allocate, persistence._reindex

        def slow(target):
            if Path(target).suffix == ".json" and Path(target).parent == persistence.memory_dir() \
                    and Path(target).stem.lstrip(".").startswith(self.only or "h426"):
                self.waiting.set()
                self.go.wait(STALL)
                if self.error is not None:
                    raise self.error
            return allocate(target)

        def landed(sid):
            self.saved.append((sid, _on_disk(sid)))
            return reindex(sid)

        patch.setattr(private_file, "_allocate", slow)
        patch.setattr(persistence, "_reindex", landed)

    def stall(self, only=""):
        self.only = only
        self.waiting.clear()
        self.go.clear()


@contextmanager
def held(lock, go):
    """Somebody else's commit under *lock* does not end until *go*, or for :data:`STALL` seconds."""
    inside = threading.Event()

    def commit():
        with lock:
            inside.set()
            go.wait(STALL)

    thread = threading.Thread(target=commit, daemon=True)
    thread.start()
    assert inside.wait(SOON)
    try:
        yield
    finally:
        go.set()
        thread.join(SOON)


@asynccontextmanager
async def hub_goes_on():
    """While the body runs the event loop is never held: everything else in the hub is on it."""
    worst = 0.0

    async def beat():
        nonlocal worst
        while True:
            before = time.monotonic()
            await asyncio.sleep(0.01)
            worst = max(worst, time.monotonic() - before)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()
    assert worst < PROMPT, f"the event loop stood still for {worst:.1f} s"


@pytest_asyncio.fixture(loop_scope="module")
async def hub(booted, monkeypatch):
    orch, fake = booted
    monkeypatch.setattr(persist_lane, "SAVE_GRACE", 0.25)       # the product's own; the suite waits longer
    monkeypatch.setattr(orch, "_session_id_default", orch._session_id_default)
    monkeypatch.setattr(orch, "_start_title_upgrades", lambda _titles: None)
    persist_lane.LANE.reopen()      # a hub that another test stopped leaves it drained
    disk = Disk(monkeypatch)
    yield SimpleNamespace(orch=orch, fake=fake, disk=disk, patch=monkeypatch)
    disk.error = None
    disk.go.set()
    assert await after_turn.settled(orch, timeout=20)
    persist_lane.LANE.reopen()
    orch.memory.reopen_embeddings()


async def _prompt(hub, text, sid, mode="plain"):
    """:func:`_say`, answered while the disk is still stalled."""
    began = time.monotonic()
    reply = await _say(hub, text, sid, mode)
    took = time.monotonic() - began
    assert took < PROMPT, f"the reply took {took:.1f} s"
    return reply


async def _say(hub, text, sid, mode="plain"):
    """One message of the owner, as a request of its own."""
    async def turn():
        token = bind_turn_principal(Principal(channel="web", sender="owner", admin=True))
        try:
            if mode == "plain":
                return await hub.orch.handle_input(text, channel="web", session_id=sid)
            return await hub.orch.handle_input_stream(text, channel="web", session_id=sid, on_token=lambda _t: None)
        finally:
            reset_turn_principal(token)

    return await asyncio.wait_for(asyncio.create_task(turn()), SOON)


def _on_disk(sid) -> list[str]:
    path = persistence.memory_dir() / f"{sid}.json"
    return [turn["content"] for turn in json.loads(path.read_text(encoding="utf-8"))["turns"]] if path.exists() else []


async def _after_restart(sid) -> list[str]:
    memory = ConversationMemory(persist=True)
    return [turn["content"] for turn in await memory.get_history(sid)] if await memory.resume_session(sid) else []


async def _stop(hub):
    """The hub's stop, with only the loops this harness never started left out."""
    await asyncio.wait_for(hub.orch.stop_channels(), 30)
    return hub.orch.shutdown_drain_report


async def test_the_wait_the_product_ships_is_a_quarter_of_a_second():
    assert "\nSAVE_GRACE = 0.25\n" in Path(persist_lane.__file__).read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", ["plain", "stream"])
async def test_a_slow_disk_does_not_hold_a_reply_and_the_stop_writes_every_message_in_order(hub, mode):
    from agents.core.turn_notices import open_turn_notices, reset_turn_notices

    slow, other = await hub.orch.memory.new_session(f"h426_slow_{mode}"), await hub.orch.memory.new_session(
        f"h426_other_{mode}")
    hub.disk.stall()
    notices, token = open_turn_notices()
    try:
        async with hub_goes_on():
            replies = [await _prompt(hub, "first question", slow, mode)]
    finally:
        reset_turn_notices(token)
    assert hub.disk.waiting.is_set() and _on_disk(slow) == []
    # The person is told that what is on the screen is not saved yet.
    assert [note["code"] for note in notices] == ["history_save_pending"]
    # Another conversation is answered, and this one goes on.
    async with hub_goes_on():
        replies += [await _prompt(hub, "somebody else", other, mode), await _prompt(hub, "second question", slow, mode)]
    assert replies == [hub.fake.reply] * 3
    assert _on_disk(slow) == _on_disk(other) == []

    threading.Timer(0.2, hub.disk.go.set).start()
    report = await _stop(hub)
    assert report["transcript"] == {"queued": 6, "abandoned": 0, "conversations": 0, "notes": 0,
                                    "unsaved_conversations": 0}
    assert report["after_turn"]["abandoned"] == 0
    said = ["first question", hub.fake.reply, "second question", hub.fake.reply]
    assert await _after_restart(slow) == said
    assert await _after_restart(other) == ["somebody else", hub.fake.reply]
    # Every message has its own line in the append log, once and in order.
    log = (persistence.memory_dir() / f"{slow}.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["content"] for line in log] == said
    # An older snapshot never lands after a newer one.
    sizes = [len(turns) for sid, turns in hub.disk.saved if sid == slow]
    assert sizes == sorted(sizes)


async def test_a_disk_that_never_answers_cannot_hold_the_stop_and_the_report_counts_by_kind(hub, monkeypatch, caplog):
    monkeypatch.setattr(lifecycle_budget, "MEMORY_DRAIN_BUDGET", 0.3)
    sid = await hub.orch.memory.new_session("h426_wedged")
    hub.disk.stall()
    await _say(hub, "one", sid)
    began = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="jarvis"):
        report = await _stop(hub)
    assert time.monotonic() - began < SOON
    assert report["transcript"] == {"queued": 2, "abandoned": 2, "conversations": 1, "notes": 2,
                                    "unsaved_conversations": 0}
    assert report["after_turn"] == {"queued": 1, "abandoned": 1}
    assert report["recall"]["abandoned_writes"] == report["bills"]["abandoned"] == 0
    text = caplog.text
    assert "2 chat message(s) in 1 conversation(s) were not confirmed on disk" in text
    assert "the records of 1 finished turn(s) were not completed" in text
    assert "2 small record(s) about a conversation (who wrote, its title) were not completed" in text


async def test_a_message_the_disk_refused_is_saved_by_the_stop_when_the_disk_takes_it_again(hub):
    sid = await hub.orch.memory.new_session("h426_refused")
    hub.disk.error = OSError(28, "No space left on device")
    await _say(hub, "keep this", sid)
    assert _on_disk(sid) == []
    hub.disk.error = None
    report = await _stop(hub)
    assert report["transcript"]["unsaved_conversations"] == report["transcript"]["abandoned"] == 0
    assert await _after_restart(sid) == ["keep this", hub.fake.reply]


async def test_a_message_the_disk_still_refuses_at_the_stop_is_counted(hub, caplog):
    sid = await hub.orch.memory.new_session("h426_refused_twice")
    hub.disk.error = OSError(28, "No space left on device")
    await _say(hub, "lost", sid)
    with caplog.at_level(logging.ERROR, logger="jarvis"):
        report = await _stop(hub)
    assert report["transcript"]["unsaved_conversations"] == 1
    assert "1 conversation(s) hold messages that the disk refused" in caplog.text
    hub.disk.error = None


async def test_one_record_that_fails_loses_neither_the_reply_nor_the_records_after_it(hub, caplog):
    orch, order = hub.orch, []

    def note(name, fail=False):
        def step(*_a, **_k):
            order.append(name)
            if fail:
                raise RuntimeError("store is broken")
        return step

    async def living(**_k):
        order.append("living memory")

    hub.patch.setattr(orch, "_log_session", note("log"))
    hub.patch.setattr(orch, "_record_interactions", note("interactions", fail=True))
    hub.patch.setattr(orch.audit, "log", note("audit", fail=True))
    hub.patch.setattr(orch, "_nudge_persona_after_turn", note("persona"))
    hub.patch.setattr(orch, "_record_living_memory_after_turn", living)
    hub.patch.setattr(orch, "_update_cognition", note("trace"))
    sid = await orch.memory.new_session("h426_isolated")
    with caplog.at_level(logging.WARNING, logger="jarvis"):
        assert await _say(hub, "hello", sid) == hub.fake.reply
    assert order == ["log", "interactions", "audit", "persona", "living memory", "trace"]
    assert "after-turn step 'interactions' failed" in caplog.text
    assert "after-turn step 'audit' failed" in caplog.text


@pytest.mark.parametrize("mode", ["plain", "stream"])
async def test_a_commit_of_the_session_database_that_does_not_end_holds_no_reply_and_no_other_chat(hub, mode):
    """The checkpoint of a finished turn, a title, the speaker's record: each is a commit under the
    store's one lock. Two conversations, each with its very first message, go on beside one."""
    orch, go = hub.orch, threading.Event()
    one, two = [await orch.memory.new_session(f"h426_store_{mode}_{n}") for n in (1, 2)]
    hub.patch.setattr(orch, "_turns_since_checkpoint", 99)
    with held(orch.checkpoints._lock, go):
        async with hub_goes_on():
            for sid, text in ((one, "from one"), (two, "from two"), (one, "one again")):
                assert await _prompt(hub, text, sid, mode) == hub.fake.reply
            # So does a page that lists the chats.
            assert {one, two} <= {row["id"] for row in orch.checkpoints.get_sessions(50)}
        # What a later question would ask the database is known although it is not there yet.
        assert own_messages.holds(orch.checkpoints, one, "from one")
        assert not own_messages.holds(orch.checkpoints, two, "from one")
        assert not await asyncio.to_thread(session_access.guest_may_read, orch.checkpoints, one)
        assert await asyncio.to_thread(session_access.shut_out, orch.checkpoints, one)
    assert await after_turn.settled(orch, timeout=20)
    assert _on_disk(one) == ["from one", hub.fake.reply, "one again", hub.fake.reply]
    with orch.checkpoints._lock:
        rows = orch.checkpoints._conn.execute(
            "SELECT speaker,messages FROM session_speakers WHERE session_id=? ORDER BY speaker", (one,)).fetchall()
        kept = orch.checkpoints._conn.execute(
            "SELECT count(*) FROM session_own_messages WHERE session_id=?", (one,)).fetchone()[0]
    assert rows == [("owner", 4)] and kept == 2
    assert orch.checkpoints.session_title(one)["title"].startswith("from one")
    assert orch.checkpoints.session_row(one)["turn_count"] == 4


async def test_a_message_of_somebody_else_is_known_as_theirs_before_the_database_has_it(hub):
    orch, go = hub.orch, threading.Event()
    sid = await orch.memory.new_session("h426_others")
    with held(orch.checkpoints._lock, go):
        token = bind_turn_principal(Principal(channel="web", sender="visitor", admin=False))
        try:
            await asyncio.wait_for(orch.handle_input("hello", channel="web", session_id=sid), SOON)
        finally:
            reset_turn_principal(token)
        assert own_messages.others(orch.checkpoints, sid)
    assert await after_turn.settled(orch, timeout=20)
    assert own_messages.others(orch.checkpoints, sid)


async def test_an_audit_log_that_does_not_answer_holds_no_reply_and_the_records_keep_their_order(hub):
    orch, go, seen = hub.orch, threading.Event(), []
    record = orch._record_interactions
    hub.patch.setattr(orch, "_record_interactions",
                      lambda text, *a, **k: (seen.append((text, orch.session_id)), record(text, *a, **k)))
    hub.patch.setattr(orch.audit, "log", lambda _event: go.wait(STALL))
    one, two = await orch.memory.new_session("h426_audit_1"), await orch.memory.new_session("h426_audit_2")
    try:
        async with hub_goes_on():
            await _prompt(hub, "from one", one)
            await _prompt(hub, "from two", two)
        # The messages themselves are already safe.
        assert _on_disk(one) == ["from one", hub.fake.reply] and _on_disk(two) == ["from two", hub.fake.reply]
        assert ("from two", two) not in seen
    finally:
        go.set()
    assert await after_turn.settled(orch, timeout=20)
    assert seen == [("from one", one), ("from two", two)]       # each under its own conversation


async def test_the_words_of_a_reply_are_shown_and_kept_while_the_database_does_not_answer(hub):
    """The copy of a reply in progress is written piece by piece; so is its end when a stop cuts it."""
    from agents.core.session_continuation import current_instance

    orch, go = hub.orch, threading.Event()
    sid = await orch.memory.new_session("h426_fragment")
    instance = current_instance(orch.checkpoints, sid)
    began = time.monotonic()
    async with hub_goes_on():
        with interrupted.Capture(orch.checkpoints, sid, instance) as draft:
            await orch.memory.add_turn(sid, "user", "tell me", channel="web")
            with held(orch.checkpoints._lock, go):
                for word in ("Once ", "upon ", "a ", "time "):
                    draft.next_write = 0.0
                    await draft.push(word)
                draft.__exit__()
                assert time.monotonic() - began < PROMPT
                draft.__enter__()
    rows = await orch.memory.get_history(sid)
    shown = await interrupted.for_display(orch.checkpoints, sid, instance, rows)
    assert shown[0]["interrupted_reply"]["text"] == "Once upon a time "


@pytest.fixture
def ledger(hub, tmp_path):
    """The real cost record, in a file of its own, and paid calls in every turn."""
    from agents.core import cost_tracker
    from agents.core.llm.local_fallback import ModelCalls
    from agents.core.llm.tool_protocol import TokenUsage

    hub.patch.setattr(cost_tracker, "_store_path", lambda: tmp_path / "cost_usage.json")
    cost_tracker.reset()
    ask = hub.orch._call_agents_parallel

    async def paid(*args, **kwargs):
        answers = await ask(*args, **kwargs)
        hub.orch._last_model_calls["jarvis"] = [ModelCalls(
            "gpt-4o", "cloud", TokenUsage(input_tokens=1000, output_tokens=1000, counts_complete=True),
            answered=True)]
        return answers

    hub.patch.setattr(hub.orch, "_call_agents_parallel", paid)
    yield cost_tracker
    cost_tracker.reset()


def _limit_reached(usd):
    from agents.core.llm import cloud_spend

    return "daily cloud limit was reached" in cloud_spend.blocked(SimpleNamespace(_daily_cost_cap=usd))


async def test_paid_calls_are_billed_and_stop_at_the_daily_limit_while_no_message_can_be_saved(hub, ledger):
    chats = [await hub.orch.memory.new_session(f"h426_paid_{n}") for n in range(3)]
    await _say(hub, "what does one cost", chats[0])
    one = ledger.daily_report()["today_usd"]
    assert one > 0
    hub.disk.stall()
    for sid in chats:
        await _prompt(hub, "again", sid)
    assert ledger.daily_report()["today_usd"] == pytest.approx(4 * one)
    assert _limit_reached(3.5 * one) and not _limit_reached(4.5 * one)
    hub.disk.go.set()
    assert await after_turn.settled(hub.orch, timeout=20)
    assert ledger.daily_report()["today_usd"] == pytest.approx(4 * one)         # and once each
    assert ledger.session_usage(chats[1])["calls"] == 1


async def test_what_a_turn_cost_counts_for_the_daily_limit_before_the_cost_record_is_written(hub, ledger):
    """The disk under the cost record itself stalls, with that record's lock held as a real write has it."""
    go, replace = threading.Event(), os.replace
    sid = await hub.orch.memory.new_session("h426_ledger")
    await _say(hub, "what does one cost", sid)
    one = ledger.daily_report()["today_usd"]

    def slow(source, target):
        if Path(target).name == "cost_usage.json":
            go.wait(STALL)
        return replace(source, target)

    hub.patch.setattr(ledger.os, "replace", slow)
    try:
        async with hub_goes_on():
            await _prompt(hub, "again", sid)
            await _prompt(hub, "and again", sid)
            assert _limit_reached(2.5 * one) and not _limit_reached(3.5 * one)
    finally:
        go.set()
    assert await after_turn.settled(hub.orch, timeout=20)
    assert ledger.daily_report()["today_usd"] == pytest.approx(3 * one)
    assert not _limit_reached(3.5 * one)


async def test_work_that_a_turn_started_does_not_count_the_turns_cost_a_second_time(hub, ledger):
    """It asks the turn's own collector, which still knows the cost after the bill is written."""
    from agents.core.llm import cloud_ledger
    from agents.core.turn_usage import _Pair, turn_usage_scope

    sid = await hub.orch.memory.new_session("h426_started_work")
    with turn_usage_scope() as usage:
        usage._pairs["asked"] = _Pair("openai", "gpt-4o", 1, 1000, 1000, 0.0125, local_only=False, priced=True)      # the turn's own call
        assert cloud_ledger.standing()["counted_usd"] == pytest.approx(0.0125)
        await _say(hub, "what does one cost", sid)
        assert ledger.limit_report()["today_usd"] == pytest.approx(0.0125)
        assert cloud_ledger.standing()["counted_usd"] == pytest.approx(0.0125)
        usage._pairs["later"] = _Pair("openai", "gpt-4o-mini", 1, 1, 1, 0.001, local_only=False, priced=True)        # a review after the reply
        assert cloud_ledger.standing()["counted_usd"] == pytest.approx(0.0135)


@pytest.mark.parametrize("opened_by", ["the web chat", "the turn"])
async def test_work_of_a_turn_that_was_cut_off_does_not_count_its_cost_a_second_time(hub, ledger, opened_by):
    """The turn wrote its bill on the way out; what it started keeps the collector it began with."""
    from contextlib import nullcontext

    from agents.core.llm import cloud_ledger
    from agents.core.turn_usage import _Pair, current_turn_usage, turn_usage_scope

    ask, go, counted = hub.orch._call_agents_parallel, asyncio.Event(), []

    async def goes_on():
        await go.wait()
        counted.append(cloud_ledger.standing()["counted_usd"])

    async def cut(*args, **kwargs):
        await ask(*args, **kwargs)
        current_turn_usage()._pairs["asked"] = _Pair(
            "openai", "gpt-4o", 1, 1000, 1000, 0.0125, local_only=False, priced=True)
        cut.started = asyncio.create_task(goes_on())
        raise asyncio.CancelledError

    hub.patch.setattr(hub.orch, "_call_agents_parallel", cut)
    sid = await hub.orch.memory.new_session(f"h426_cut_{len(opened_by)}")
    with turn_usage_scope() if opened_by == "the web chat" else nullcontext(), pytest.raises(asyncio.CancelledError):
        await _say(hub, "never answered", sid)
    assert await after_turn.settled(hub.orch, timeout=20)
    assert ledger.limit_report()["today_usd"] == pytest.approx(0.0125)
    go.set()
    await cut.started
    assert counted == [pytest.approx(0.0125)]


async def test_a_bill_on_its_way_is_not_counted_again_beside_the_request_it_is_for(hub, ledger):
    """H370 counts each request when it is sent; the turn's row about that request adds nothing to it."""
    from agents.core.llm import cloud_ledger

    row = {"agent_name": "jarvis", "input_tokens": 1000, "output_tokens": 1000, "model": "gpt-4o",
           "route": "cloud", "endpoint": "openai"}
    with cloud_ledger.closing(cloud_ledger._open_file()) as conn:
        cloud_ledger._insert(conn, cloud_ledger._Request(
            "openai", "gpt-4o", "generation", None, 0.5, cloud_ledger._path(), ledger._today()))
    counted = {"counted_usd": 0.5, "unpriced": 0}
    ticket = ledger.expect([row])
    assert counted.items() <= cloud_ledger.standing().items()
    second = ledger.expect([row])                           # a call nobody counted when it was sent
    assert cloud_ledger.standing()["counted_usd"] == pytest.approx(0.5 + 2 * 0.0125)
    ledger.arrived(second)
    with ledger.landing(ticket):
        assert ledger.record("jarvis", 1000, 1000, model="gpt-4o", route="cloud", endpoint="openai")
    assert counted.items() <= cloud_ledger.standing().items()
    ledger.arrived(ticket)
    assert counted.items() <= cloud_ledger.standing().items()


@pytest.mark.parametrize("held", [False, True], ids=["failed", "held-by-the-limit"])
async def test_a_cloud_call_without_an_answer_gets_no_invented_price_off_the_turn(hub, ledger, held):
    from agents.core.llm.data_handling import DailyLimitRefused
    from agents.core.llm.local_fallback import ModelCalls

    ask = hub.orch._call_agents_parallel

    async def unanswered(*args, **kwargs):
        await ask(*args, **kwargs)
        hub.orch._last_model_calls["jarvis"] = [ModelCalls("gpt-4o", "cloud", None, answered=False)]
        return {"jarvis": f"{DailyLimitRefused.PREFIX}The daily limit is taken." if held else "[jarvis error: no answer]"}

    hub.patch.setattr(hub.orch, "_call_agents_parallel", unanswered)
    metered, record = {}, hub.orch._record_interactions

    def recorded(*args, **kwargs):
        record(*args, **kwargs)
        metered.update(hub.orch._last_metered_calls["jarvis"])      # the turn's own, gone after it

    hub.patch.setattr(hub.orch, "_record_interactions", recorded)
    sid = await hub.orch.memory.new_session(f"h426_unanswered_{held}")
    await _say(hub, "is anybody there", sid)
    assert await after_turn.settled(hub.orch, timeout=20)
    report = ledger.daily_report()
    assert (report["rows"], report["today_usd"], report["unmeasured_calls"]) == ([], 0, 0 if held else 1)
    assert (metered["model"], metered["locality"], metered["priced"]) == ("gpt-4o", "cloud", held)


async def test_a_paid_call_of_a_turn_that_was_cut_off_is_billed_once(hub, ledger):
    ask = hub.orch._call_agents_parallel

    async def cut(*args, **kwargs):
        await ask(*args, **kwargs)
        raise asyncio.CancelledError

    hub.patch.setattr(hub.orch, "_call_agents_parallel", cut)
    sid = await hub.orch.memory.new_session("h426_cut")
    with pytest.raises(asyncio.CancelledError):
        await _say(hub, "never answered", sid)
    assert await after_turn.settled(hub.orch, timeout=20)
    assert ledger.session_usage(sid)["calls"] == 1


async def test_a_new_conversation_starts_behind_the_records_and_the_checkpoint_of_the_one_it_ends(hub):
    orch, go, order = hub.orch, threading.Event(), []
    log, save, begin = orch.audit.log, orch.checkpoints.save, orch.memory.new_session

    async def begun(*args, **kwargs):
        order.append("new conversation")
        return await begin(*args, **kwargs)

    old = await orch.memory.new_session("h426_boundary")
    hub.patch.setattr(orch, "_session_id_default", old)
    hub.patch.setattr(orch, "_turns_since_checkpoint", 0)
    hub.patch.setattr(orch.audit, "log", lambda event: (go.wait(60), order.append("audit"), log(event)))
    hub.patch.setattr(orch.checkpoints, "save", lambda hub_: (order.append(f"checkpoint {hub_.session_id}"), save(hub_)))
    await _say(hub, "last words", old)
    hub.patch.setattr(orch.memory, "new_session", begun)
    threading.Timer(0.2, go.set).start()
    said = await _say(hub, "/new", old)
    assert "Started a new conversation" in said
    assert order[:3] == ["audit", f"checkpoint {old}", "new conversation"]
    assert await _after_restart(old) == ["last words", hub.fake.reply]


async def test_the_checkpoint_of_a_conversation_that_ends_names_it_also_when_the_next_one_did_not_wait(hub):
    orch, seen = hub.orch, []
    old = await orch.memory.new_session("h426_left")
    hub.patch.setattr(orch, "_session_id_default", old)
    hub.patch.setattr(orch, "_turns_since_checkpoint", 0)
    hub.patch.setattr(persist_lane, "SETTLE_BUDGET", 0.3)
    hub.disk.stall(only="h426_left")
    await _say(hub, "last words", old)
    new = await asyncio.wait_for(orch.new_session(), SOON)
    save = orch.checkpoints.save
    hub.patch.setattr(orch.checkpoints, "save", lambda *a: (save(*a), seen.append(orch.checkpoints.load("orchestrator", old))))
    hub.disk.go.set()
    assert await after_turn.settled(orch, timeout=20)
    assert new != old and orch._session_id_default == new
    assert [row and row["session_id"] for row in seen] == [old]


async def test_a_direct_save_is_never_followed_by_an_older_one_that_had_already_begun():
    lane, order = persist_lane.SaveLane(), []
    with lane.writing("chat"):              # the file is busy, so the queued save has begun and waits for it
        older = lane.submit("chat", lambda newest: order.append(("older", newest)))
        while lane._running is not older:
            await asyncio.sleep(0.001)

        def direct():
            with lane.instead("chat"):
                order.append(("newer", True))

        thread = threading.Thread(target=direct)
        thread.start()
        until = time.monotonic() + 2.0
        while not older.replaced and time.monotonic() < until:
            await asyncio.sleep(0.001)
    await asyncio.to_thread(thread.join, SOON)
    assert await lane.settled(None, SOON)
    assert sorted(order) == [("newer", True), ("older", False)]     # its own line, not its snapshot


async def test_the_list_of_unsaved_conversations_can_be_read_while_the_save_thread_changes_it():
    memory = ConversationMemory(persist=False)

    class Sessions(dict):
        def __contains__(self, sid):
            memory._unsaved.add(f"{sid}_more")
            return True

    memory.sessions, memory._unsaved = Sessions(), {"one"}
    assert memory.unsaved == {"one"}


async def test_a_deleted_chat_is_not_brought_back_by_a_message_that_was_still_queued(hub):
    from agents.core import session_archive

    orch = hub.orch
    sid = await orch.memory.new_session("h426_deleted")
    await orch.memory.new_session("h426_stay")
    hub.disk.stall()
    await _say(hub, "delete me", sid)
    hub.patch.setattr(after_turn.settled, "__defaults__", (None, 0.3))
    with pytest.raises(session_archive.SessionDeleteError) as refused:
        await session_archive.delete_leased(orch, sid)
    assert refused.value.reason == "session_busy"       # nothing was half deleted
    threading.Timer(0.1, hub.disk.go.set).start()
    hub.patch.setattr(after_turn.settled, "__defaults__", (None, 10.0))
    await session_archive.delete_leased(orch, sid)
    assert await after_turn.settled(orch, timeout=10)
    assert not [name for name in (f"{sid}.json", f"{sid}.jsonl") if (persistence.memory_dir() / name).exists()]
    assert orch.checkpoints.session_row(sid) is None


async def test_a_forget_drops_the_messages_and_records_that_were_still_queued(hub):
    from agents.core import data_purge

    orch, seen = hub.orch, []
    hub.patch.setattr(orch, "_record_interactions", lambda text, *_a, **_k: seen.append(text))
    sid = await orch.memory.new_session("h426_forgotten")
    hub.disk.stall()
    await _say(hub, "first secret plan", sid)       # its question is inside the write that stalls
    threading.Timer(0.2, hub.disk.go.set).start()
    _cleared, failed = await data_purge.clear_live_memory(orch)
    assert not [what for what in failed if "conversation" in what]
    assert await after_turn.settled(orch, timeout=10)
    assert seen == []
    for path in persistence.memory_dir().glob(f"{sid}*"):       # what the purge's file pass removes
        path.unlink()
    await asyncio.sleep(0.05)
    assert not list(persistence.memory_dir().glob(f"{sid}*.json*"))


async def test_a_conversation_that_was_rewound_does_not_wait_for_the_disk_either_nor_hold_another(hub):
    orch = hub.orch
    other = await orch.memory.new_session("h426_beside")
    sid = await orch.memory.new_session("h426_rewound")
    await _say(hub, "kept", sid)
    await _say(hub, "taken back", sid)
    clock = orch.checkpoints.clock_snapshot(sid)
    await orch.memory.commit_rollback_rewind(await orch.memory.prepare_rollback_rewind(sid, clock.instance_id, clock))
    hub.disk.stall(only="h426_rewound")
    async with hub_goes_on():
        await _prompt(hub, "goes on", sid)
        await _prompt(hub, "somebody else", other)
        await _prompt(hub, "and on", sid)
    said = ["kept", hub.fake.reply, "goes on", hub.fake.reply, "and on", hub.fake.reply]
    assert _on_disk(sid) == said[:2]
    hub.disk.go.set()
    assert await after_turn.settled(orch, sid, 10)
    assert _on_disk(sid) == said and _on_disk(other) == ["somebody else", hub.fake.reply]
    # The head that vouches for a rewound history moved with every message.
    assert [turn["content"] for turn in orch.memory._verified_rewind_document(sid)["turns"]] == said
    assert await _say(hub, "still answered", sid) == hub.fake.reply


@pytest.mark.parametrize("recovers", ["with the next message", "at the stop"])
async def test_a_rewound_conversation_whose_save_was_refused_after_the_reply_goes_on_and_loses_nothing(hub, recovers):
    """The refusal comes when the reply is already shown, so the message cannot be taken back."""
    orch = hub.orch
    sid = await orch.memory.new_session(f"h426_rewound_late_{recovers[-4:]}")
    await _say(hub, "kept", sid)
    await _say(hub, "taken back", sid)
    clock = orch.checkpoints.clock_snapshot(sid)
    await orch.memory.commit_rollback_rewind(await orch.memory.prepare_rollback_rewind(sid, clock.instance_id, clock))
    hub.disk.stall(only=sid)
    assert await _prompt(hub, "shown", sid) == hub.fake.reply
    hub.disk.error = OSError(28, "No space left on device")
    hub.disk.go.set()
    assert await after_turn.settled(orch, sid, 10)
    said = ["kept", hub.fake.reply, "shown", hub.fake.reply]
    assert _on_disk(sid) == said[:2] and orch.memory.conversation.unsaved == {sid}
    hub.disk.error = None
    if recovers == "at the stop":
        assert (await _stop(hub))["transcript"]["unsaved_conversations"] == 0
    else:
        assert await _say(hub, "goes on", sid) == hub.fake.reply
        said += ["goes on", hub.fake.reply]
    assert _on_disk(sid) == said and not orch.memory.conversation.unsaved
    # Its head moved with it: the file is the one a restart accepts, and it can be undone again.
    assert [turn["content"] for turn in orch.memory._verified_rewind_document(sid)["turns"]] == said
    clock = orch.checkpoints.clock_snapshot(sid)
    await orch.memory.commit_rollback_rewind(await orch.memory.prepare_rollback_rewind(sid, clock.instance_id, clock))
    assert await _say(hub, "still answered", sid) == hub.fake.reply
    assert _on_disk(sid) == [*said[:-2], "still answered", hub.fake.reply]


async def test_a_rewound_conversation_that_is_behind_never_writes_over_what_another_process_saved(hub):
    orch = hub.orch
    sid = await orch.memory.new_session("h426_rewound_race")
    await _say(hub, "kept", sid)
    await _say(hub, "taken back", sid)
    clock = orch.checkpoints.clock_snapshot(sid)
    await orch.memory.commit_rollback_rewind(await orch.memory.prepare_rollback_rewind(sid, clock.instance_id, clock))
    hub.disk.stall(only=sid)
    await _prompt(hub, "shown here", sid)
    hub.disk.error = OSError(28, "No space left on device")
    hub.disk.go.set()
    assert await after_turn.settled(orch, sid, 10)
    hub.disk.error = None
    document, _digest = persistence.read_snapshot_for_rewind(sid)
    theirs = [*document["turns"], {**document["turns"][0], "content": "said in another process"}]
    assert persistence.save_memory(sid, theirs, instance_id=document["instance_id"], revision=document["revision"] + 1,
                                   checkpoint_mgr=orch.checkpoints, require_rewind=True)
    with pytest.raises(Exception, match="rewind"):
        await _say(hub, "one more", sid)
    assert _on_disk(sid) == ["kept", hub.fake.reply, "said in another process"]


async def test_a_reader_is_given_the_message_that_is_still_on_its_way_to_disk(hub):
    sid = await hub.orch.memory.new_session("h426_reader")
    await _say(hub, "saved", sid)
    hub.disk.stall()
    await _say(hub, "on its way", sid)
    assert len(_on_disk(sid)) == 2
    turns = persistence.load_memory_snapshot(sid)["turns"]
    assert [turn["content"] for turn in turns] == ["saved", hub.fake.reply, "on its way", hub.fake.reply]
    document, digest = persistence.read_snapshot_for_rewind(sid)
    hub.disk.go.set()
    assert await after_turn.settled(hub.orch, sid, 10)
    assert persistence.read_snapshot_for_rewind(sid) == (document, digest)      # the very bytes that landed


@pytest.mark.parametrize("guard", ["user_guard", "admin_guard"])
async def test_a_request_about_one_conversation_waits_for_what_was_just_said_in_it(hub, guard):
    import httpx
    from fastapi import Depends, FastAPI

    from agents.core.routers import _deps

    async def allow(_request):
        return None

    door = SimpleNamespace(_user_guard=allow, _admin_guard=allow, _web_principal=lambda _r: Principal("web", admin=True))
    hub.patch.setattr(_deps, "_web", lambda: door)
    app = FastAPI()

    @app.get("/saved/{session_id}", dependencies=[Depends(getattr(_deps, guard))])
    async def saved(session_id: str):
        return _on_disk(session_id)

    sid = await hub.orch.memory.new_session(f"h426_{guard}")
    hub.disk.stall()
    await _say(hub, "just said", sid)
    threading.Timer(0.2, hub.disk.go.set).start()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub") as client:
        assert (await client.get(f"/saved/{sid}")).json() == ["just said", hub.fake.reply]
        assert (await client.get("/saved/..%2Fnot-a-conversation")).status_code in (200, 404)


async def test_a_question_stopped_while_it_was_being_saved_is_still_marked_unanswered(hub):
    from agents.core.session_continuation import current_instance

    orch, asked = hub.orch, asyncio.Event()

    async def hang(*_a, **_k):
        asked.set()
        await asyncio.sleep(60)

    hub.patch.setattr(hub.fake, "generate", hang)
    sid = await orch.memory.new_session("h426_stopped")
    hub.disk.stall()
    turn = asyncio.create_task(orch.handle_input_stream("why", channel="web", session_id=sid, on_token=lambda _t: None))
    await asyncio.wait_for(asked.wait(), SOON)
    turn.cancel()
    await asyncio.wait({turn}, timeout=SOON)
    hub.disk.go.set()
    assert await after_turn.settled(orch, sid, 10)
    rows = await orch.memory.get_history(sid)
    shown = await interrupted.for_display(orch.checkpoints, sid, current_instance(orch.checkpoints, sid), rows)
    assert [row["content"] for row in shown] == ["why"] and "interrupted_reply" in shown[0]


async def test_a_process_that_ends_without_the_hubs_stop_still_writes_what_was_said(tmp_path):
    """A script or a terminal session: no stop runs, the message is only queued when it ends."""
    script = """
import asyncio, time
from agents.core.memory import conversation, persist_lane
from agents.core.persistence import private_file
allocate = private_file._allocate
def slow(target):
    time.sleep(0.6)
    return allocate(target)
private_file._allocate = slow
persist_lane.SAVE_GRACE = 0.01
asyncio.run(conversation.ConversationMemory().add_turn("h426_script", "user", "said just before the end"))
assert persist_lane.LANE.busy()
"""
    env = {**os.environ, "JARVIS_HOME": str(tmp_path), "PYTHONPATH": str(repo_root)}
    done = await asyncio.to_thread(subprocess.run, [sys.executable, "-c", script], env=env, cwd=repo_root,
                                   capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    saved = json.loads((tmp_path / "h426_script.json").read_text(encoding="utf-8"))
    assert [turn["content"] for turn in saved["turns"]] == ["said just before the end"]


def test_the_session_database_is_not_closed_under_a_save_that_is_still_running(tmp_path, monkeypatch, caplog):
    """Closing a connection another thread executes on ends the whole process, so the close waits; and not for ever."""
    from agents.core.checkpoint import CheckpointManager

    manager = CheckpointManager(str(tmp_path / "sessions.db"))
    manager.initialize()
    conn = manager._conn
    with manager._lock:                                  # a save, on its own thread
        monkeypatch.setattr(CheckpointManager, "CLOSE_WAIT_S", 0.05)
        manager.close()
        assert conn.execute("SELECT 1").fetchone()[0] == 1 and "still being written" in caplog.text
    manager.close()
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")
