"""One-off local work, durable notices and cancellation bound to the exact turn."""
import asyncio
from types import SimpleNamespace

import pytest

from agents.core import session_background as bg
from agents.core import session_background_store as store
from agents.core import session_heartbeat as hb
from agents.core.commands import Principal
from agents.core.session_continuation import current_instance
from tests.test_session_heartbeat import OWNER, SID, decide, hub, open_hub  # noqa: F401


def instance(orch):
    return current_instance(orch.checkpoints, SID)


def item(orch):
    return store.list_items(orch.checkpoints, SID, instance(orch))["current"]


async def start(orch, **kwargs):
    fields = {"prompt": "Summarize these notes", "agent": "frigga", "revision": None, "action": "start"}
    return await bg.change(orch, SID, instance(orch), **(fields | kwargs))


@pytest.mark.asyncio
async def test_one_off_survives_restart_and_coexists_with_recurring_work(hub, tmp_path, monkeypatch):
    await decide(hub, "start")
    assert (await start(hub))["task"]["status"] == "queued"
    reopened = open_hub(tmp_path / "chat.db")
    try:
        await bg.scan(reopened)
        await bg.scan(reopened)
        assert reopened.seen == [("Summarize these notes", SID, "frigga", "web")]
        first = item(hub)
        assert first["task"]["status"] == "done" and first["notice"]["count"] == 1
        assert (await decide(hub))["runs"] == 0
        reopened._turn_finished_at.clear()
        monkeypatch.setattr(hb, "now", lambda: 1060.0)
        await hb.scan(reopened)
        assert item(hub)["notice"]["count"] == 2
        with pytest.raises(hb.HeartbeatRefused):
            await bg.change(hub, SID, instance(hub), action="dismiss", revision=first["notice"]["revision"])
    finally:
        reopened.checkpoints.close()


@pytest.mark.asyncio
async def test_a_page_that_reads_the_conversation_does_not_keep_the_work_back(hub):
    """Only someone who spoke gets the two quiet seconds; an open page reads all the time."""
    from agents.core.session_transcript import _leased

    await start(hub)
    async with hub.turn_lease(SID):
        pass
    await bg.scan(hub)
    assert not hub.seen                                  # someone just spoke
    hub._turn_finished_at.clear()
    async with _leased(hub, SID):                        # what the page's routes read it under
        pass
    async with _leased(hub, SID, max_wait=1):
        pass
    await bg.scan(hub)
    assert [row[0] for row in hub.seen] == ["Summarize these notes"]


@pytest.mark.asyncio
async def test_clear_during_recurring_turn_keeps_its_notice(hub, monkeypatch):
    await decide(hub, "start")
    hub._turn_finished_at.clear()
    monkeypatch.setattr(hb, "now", lambda: 1060.0)

    async def finish(*args, **kwargs):
        from agents.core.turn_notices import record_saved_reply

        live = await decide(hub)
        await decide(hub, "clear", revision=live["revision"])
        record_saved_reply(SID, "Already completed")
        return "Already completed"

    hub.handle_input = finish
    await hb.scan(hub)
    assert await decide(hub) is None
    assert item(hub)["notice"]["kind"] == "reply"


@pytest.mark.asyncio
async def test_other_process_can_cancel_only_the_claimed_turn(hub, tmp_path, monkeypatch):
    entered, stopped = asyncio.Event(), asyncio.Event()

    async def slow(*args, **kwargs):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    hub.handle_input = slow
    monkeypatch.setattr(bg, "CANCEL_CHECK_SECONDS", 0.02)
    queued = await start(hub)
    runner = asyncio.create_task(bg.scan(hub))
    other = open_hub(tmp_path / "chat.db")
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await bg.scan(other)
        assert not other.seen
        with pytest.raises(hb.HeartbeatRefused):
            await bg.change(other, SID, instance(other), action="cancel", revision=queued["task"]["revision"])
        assert not stopped.is_set()
        await bg.change(other, SID, instance(other), action="cancel", revision=item(other)["task"]["revision"])
        await asyncio.wait_for(runner, 5)
        assert stopped.is_set()
        assert item(hub)["task"]["status"] == "cancelled"
        assert item(hub)["notice"]["kind"] == "review"
    finally:
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)
        other.checkpoints.close()


@pytest.mark.asyncio
async def test_cancel_before_dispatch_and_recheck_policy(hub, monkeypatch):
    queued = await start(hub)
    cancelled = await bg.change(hub, SID, instance(hub), action="cancel", revision=queued["task"]["revision"])
    await bg.scan(hub)
    assert not hub.seen
    await start(hub, revision=cancelled["task"]["revision"])
    monkeypatch.setattr(hb, "tick_decision", lambda *a, **k: (False, "approval disabled"))
    await bg.scan(hub)
    assert not hub.seen
    assert item(hub)["task"]["status"] == "failed"
    assert item(hub)["notice"]["kind"] == "review"


@pytest.mark.asyncio
async def test_local_cancel_interrupts_before_owner_gets_ack_even_between_polls(hub, monkeypatch):
    entered, stopped = asyncio.Event(), asyncio.Event()

    async def slow(*args, **kwargs):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(bg, "CANCEL_CHECK_SECONDS", 60)
    hub.handle_input = slow
    await start(hub)
    runner = asyncio.create_task(bg.scan(hub))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await bg.change(hub, SID, instance(hub), action="cancel", revision=item(hub)["task"]["revision"])
        assert stopped.is_set()
        await asyncio.wait_for(runner, 5)
        assert item(hub)["task"]["status"] == "cancelled"
    finally:
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.asyncio
async def test_validate_prompt_and_leave_safe_mode_dormant(hub, monkeypatch):
    for fields in ({"prompt": " /new"}, {"prompt": " "}, {"prompt": "a" * 2001}, {"agent": "athena"}):
        with pytest.raises(hb.HeartbeatRefused):
            await start(hub, **fields)
    await start(hub)
    monkeypatch.setenv("JARVIS_SAFE_MODE", "1")
    await bg.scan(hub)
    assert not hub.seen and item(hub)["task"]["status"] == "queued"


@pytest.mark.asyncio
async def test_command_is_private_and_acts_on_current_conversation(hub):
    hub.session_id = SID
    ctx = SimpleNamespace(orch=hub, principal=Principal(channel="web"), args="Summarize")
    assert "owner" in await bg.command(ctx)
    assert item(hub)["task"] is None
    ctx.principal = OWNER
    assert "queued" in await bg.command(ctx)
    ctx.args = "status"
    assert "queued" in await bg.command(ctx)
    ctx.args = "cancel"
    assert "cancelled" in await bg.command(ctx)


def test_http_owner_only_exact_instance_and_no_prompt_in_inbox(hub, monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from agents.core.routers import sessions
    from agents.core.routers._deps import owner_web_principal

    app = FastAPI()
    app.include_router(sessions.router)
    monkeypatch.setattr(sessions, "get_orch", lambda: hub)
    path = f"/sessions/{SID}/background"
    query = {"session_id": SID, "expected_session_instance": instance(hub)}
    body = {"action": "start", "revision": None, "expected_session_instance": instance(hub),
            "prompt": "Synthetic private instruction"}

    def deny():
        raise HTTPException(403)

    with TestClient(app) as client:
        app.dependency_overrides[owner_web_principal] = deny
        assert client.get("/sessions/background").status_code == 403
        assert client.post(path, json=body).status_code == 403
        app.dependency_overrides[owner_web_principal] = lambda: OWNER
        assert client.get("/sessions/background", params={"session_id": SID}).status_code == 422
        assert client.post(path, json=body | {"expected_session_instance": "changed"}).status_code == 409
        assert client.post(path, json=body | {"extra": True}).status_code == 422
        queued = client.post(path, json=body)
        assert queued.status_code == 200 and queued.headers["cache-control"] == "no-store"
        assert body["prompt"] not in queued.text
        assert client.post(path, json=body).status_code == 409
        listing = client.get("/sessions/background", params=query)
        assert listing.headers["cache-control"] == "no-store" and body["prompt"] not in listing.text
        assert listing.json()["current"] == queued.json() == listing.json()["items"][0]
        assert listing.json()["scheduler_running"]
        assert client.post(path, json={"action": "cancel", "revision": queued.json()["task"]["revision"],
                                     "expected_session_instance": instance(hub)}).status_code == 200


@pytest.mark.asyncio
async def test_failed_save_never_announces_a_reply(hub):
    from agents.core.turn_notices import record_history_save_failure

    async def lost(*args, **kwargs):
        record_history_save_failure(None)
        return "Unsaved text"

    hub.handle_input = lost
    await start(hub)
    await bg.scan(hub)
    assert item(hub)["task"]["status"] == "failed"
    assert item(hub)["notice"]["kind"] == "review"


@pytest.mark.asyncio
async def test_intentionally_unsaved_private_reply_is_never_announced_as_saved(hub):
    async def private(*args, **kwargs):
        return "Only visible during the original private turn"

    hub.handle_input = private
    await start(hub)
    await bg.scan(hub)
    result = item(hub)
    assert result["task"]["status"] == "failed"
    assert result["notice"]["kind"] == "review"
    assert "private turn" not in str(result)


@pytest.mark.asyncio
async def test_cancelling_a_pending_append_cannot_overwrite_the_next_turn(monkeypatch):
    import threading

    from agents.core.memory.conversation import ConversationMemory

    memory = ConversationMemory(persist=True)
    started, release = threading.Event(), threading.Event()
    writes = []

    def persist(sid, turn, history, instance, revision, *args, **kwargs):
        if revision == 1:
            started.set()
            assert release.wait(10)
        writes.append((revision, [row["content"] for row in history]))
        return True

    monkeypatch.setattr(memory, "_persist_turn", persist)
    first = asyncio.create_task(memory.add_turn(SID, "user", "first"))
    second = None
    try:
        assert await asyncio.to_thread(started.wait, 5)
        first.cancel()
        await asyncio.sleep(0)
        first.cancel()
        second = asyncio.create_task(memory.add_turn(SID, "user", "second"))
        await asyncio.sleep(0)
        # H426: the wait is not held under the conversation's lock any more; the save lane keeps
        # the order, and the second message does not reach the disk before the first.
        assert not memory._lock.locked() and not second.done() and writes == []
    finally:
        release.set()
        await asyncio.gather(first, *([second] if second else []), return_exceptions=True)
    assert first.cancelled()
    assert writes == [(1, ["first"]), (2, ["first", "second"])]


@pytest.mark.asyncio
async def test_paused_recurring_failure_creates_one_review_not_a_reply(hub, monkeypatch):
    await decide(hub, "start")
    hub._turn_finished_at.clear()
    monkeypatch.setattr(hb, "now", lambda: 1060.0)
    monkeypatch.setattr(hb, "tick_decision", lambda *a, **k: (False, "approval disabled"))
    await hb.scan(hub)
    await hb.scan(hub)
    result = item(hub)
    assert result["notice"]["kind"] == "review" and result["notice"]["count"] == 1
    assert (await decide(hub))["status"] == "paused"


@pytest.mark.asyncio
async def test_hub_shutdown_marks_claim_interrupted_and_does_not_repeat(hub):
    entered = asyncio.Event()

    async def slow(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    hub.handle_input = slow
    await start(hub)
    runner = asyncio.create_task(bg.scan(hub))
    try:
        await asyncio.wait_for(entered.wait(), 5)
    finally:
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)
    assert item(hub)["task"]["status"] == "interrupted"
    assert item(hub)["notice"]["kind"] == "review"
    assert store.due(hub.checkpoints) == []
