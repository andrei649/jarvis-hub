"""Queued HTTP turn cancellation stays exact to one actor and one turn id."""

import asyncio
import hashlib
import json

import httpx
import pytest

from agents import web
from agents.core import turn_interrupts as stops
from agents.core.security.token_store import TokenStore
from tests.test_h226_cli_governance_prompts import _host


async def _prepare_fixture_session(_orch, session_id):
    # The HTTP fixture uses an in-memory conversation without continuation storage.
    assert session_id == "web_shared"


@pytest.mark.asyncio
async def test_disconnect_still_cancels_when_stop_arrives_at_the_same_time():
    ready = asyncio.Event()

    async def run():
        with stops.track("actor", "session", "a" * 32) as live:
            ready.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if not stops.absorb(live):
                    raise

    task = asyncio.create_task(run())
    await ready.wait()
    assert stops.interrupt("actor", turn_id="a" * 32) == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stops.running("actor") == 0


@pytest.mark.asyncio
async def test_queued_post_can_stop_before_model_and_leave_running_sibling(tmp_path, monkeypatch):
    store = TokenStore(str(tmp_path / "tokens.db"))
    owner, stranger = store.issue("user"), store.issue("user")
    orch, _cap, stream = await _host(tmp_path, monkeypatch, store=store)
    orch.session_id = "other_default"
    monkeypatch.setattr("agents.core.session_continuation.prepare_session", _prepare_fixture_session)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def model(message, **_kwargs):
        calls.append(message)
        if message == "first":
            entered.set()
            await release.wait()
        return message

    orch.handle_input = model
    actor = hashlib.sha256(f"user\0{owner}".encode()).hexdigest()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                                     base_url="http://localhost") as client:
            first = asyncio.create_task(client.post("/chat", json={"message": "first", "session_id": "web_shared"},
                                headers={"x-user-token": owner, "X-Nerva-Turn-Id": "a" * 32}))
            await asyncio.wait_for(entered.wait(), 5)
            replay = await client.post("/chat", json={"message": "replay"},
                                       headers={"x-user-token": owner, "X-Nerva-Turn-Id": "a" * 32})
            assert replay.status_code == 409 and replay.json()["error"] == "turn_id_in_use"
            assert calls == ["first"] and stops.running(actor) == 1
            queued = asyncio.create_task(client.post("/chat", json={"message": "second", "session_id": "web_shared"},
                                headers={"x-user-token": owner, "X-Nerva-Turn-Id": "b" * 32}))
            async def both_registered():
                while stops.running(actor) != 2:
                    await asyncio.sleep(.01)
            await asyncio.wait_for(both_registered(), 3)
            other = await client.post("/chat/interrupt", json={"turn_id": "b" * 32},
                                      headers={"x-user-token": stranger})
            assert other.json()["interrupted"] == 0
            stop = await client.post("/chat/interrupt", json={"turn_id": "b" * 32},
                                     headers={"x-user-token": owner})
            assert stop.json()["interrupted"] == 1
            stopped = (await asyncio.wait_for(queued, 5)).json()
            assert stopped["reply"] == stops.INTERRUPTED_REPLY
            assert stopped["session_id"] == "web_shared"
            assert [notice["code"] for notice in stopped["notices"]] == [stops.NOTICE_CODE]
            assert not first.done() and calls == ["first"]
            release.set()
            assert (await asyncio.wait_for(first, 5)).json()["reply"] == "first"
            assert stops.running(actor) == 0
            assert (await client.post("/chat/interrupt", json={"turn_id": "b" * 32},
                                      headers={"x-user-token": owner})).json()["interrupted"] == 0
    finally:
        release.set()
        await stream.aclose()
        orch._pending_input_service().close()
        store._conn.close()


@pytest.mark.asyncio
async def test_queued_stream_stops_before_model_and_reports_notice(tmp_path, monkeypatch):
    store = TokenStore(str(tmp_path / "tokens.db"))
    owner = store.issue("user")
    orch, _cap, background = await _host(tmp_path, monkeypatch, store=store)
    orch.session_id = "other_default"
    monkeypatch.setattr("agents.core.session_continuation.prepare_session", _prepare_fixture_session)
    entered, release = asyncio.Event(), asyncio.Event()
    streamed = []

    async def blocking(*_args, **_kwargs):
        entered.set()
        await release.wait()
        return "first"

    async def stream_model(message, **_kwargs):
        streamed.append(message)
        return message

    orch.handle_input = blocking
    orch.handle_input_stream = stream_model
    actor = hashlib.sha256(f"user\0{owner}".encode()).hexdigest()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                                     base_url="http://localhost") as client:
            first = asyncio.create_task(client.post("/chat", json={"message": "first", "session_id": "web_shared"},
                                headers={"x-user-token": owner, "X-Nerva-Turn-Id": "c" * 32}))
            await asyncio.wait_for(entered.wait(), 5)
            queued = asyncio.create_task(client.post("/chat/stream", json={"message": "second", "session_id": "web_shared"},
                                headers={"x-user-token": owner, "X-Nerva-Turn-Id": "d" * 32}))
            async def both_registered():
                while stops.running(actor) != 2:
                    await asyncio.sleep(.01)
            await asyncio.wait_for(both_registered(), 3)
            assert (await client.post("/chat/interrupt", json={"turn_id": "d" * 32},
                                      headers={"x-user-token": owner})).json()["interrupted"] == 1
            response = await asyncio.wait_for(queued, 5)
            assert response.status_code == 200
            events = [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines()
                      if line.startswith("data: ")]
            assert events[0]["type"] == "start"
            assert events[-1]["type"] == "end"
            assert events[-1]["text"] == stops.INTERRUPTED_REPLY
            assert events[-1]["session_id"] == "web_shared"
            assert [notice["code"] for notice in events[-1]["notices"]] == [stops.NOTICE_CODE]
            assert all(event["type"] != "token" for event in events)
            assert streamed == [] and not first.done()
            release.set()
            await asyncio.wait_for(first, 5)
            assert stops.running(actor) == 0
    finally:
        release.set()
        await background.aclose()
        orch._pending_input_service().close()
        store._conn.close()


@pytest.mark.asyncio
async def test_duplicate_stream_id_leaves_the_original_interruptible(tmp_path, monkeypatch):
    store = TokenStore(str(tmp_path / "tokens.db"))
    owner = store.issue("user")
    orch, _cap, background = await _host(tmp_path, monkeypatch, store=store)
    entered = asyncio.Event()

    async def stream_model(*_args, **_kwargs):
        entered.set()
        await asyncio.sleep(60)
        return "unreachable"

    orch.handle_input_stream = stream_model
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                                     base_url="http://localhost") as client:
            turn = asyncio.create_task(client.post("/chat/stream", json={"message": "running"},
                                headers={"x-user-token": owner, "X-Nerva-Turn-Id": "e" * 32}))
            await asyncio.wait_for(entered.wait(), 5)
            replay = await asyncio.wait_for(client.post("/chat/stream", json={"message": "duplicate"},
                                headers={"x-user-token": owner, "X-Nerva-Turn-Id": "e" * 32}), 5)
            assert "Turn ID already in use." in replay.text
            assert not turn.done()
            stop = await client.post("/chat/interrupt", json={"turn_id": "e" * 32},
                                     headers={"x-user-token": owner})
            assert stop.json()["interrupted"] == 1
            response = await asyncio.wait_for(turn, 5)
            events = [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines()
                      if line.startswith("data: ")]
            assert [event["type"] for event in events].count("end") == 1
            assert [event["text"] for event in events if event["type"] == "token"] == [stops.INTERRUPTED_REPLY]
            assert events[-1]["text"] == stops.INTERRUPTED_REPLY
            assert [notice["code"] for notice in events[-1]["notices"]] == [stops.NOTICE_CODE]
    finally:
        await background.aclose()
        orch._pending_input_service().close()
        store._conn.close()
