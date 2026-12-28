"""Anonymous FIFO receipts for live desktop steering."""

import asyncio
import json

import httpx
import pytest

from agents.core.llm.tool_protocol import ToolTurn
from agents.core.turn_steer import steer_http, steer_owner_session, track_turn_steer
from tests.test_h388_guidance_runtime import setup_runtime

FAILURE = "⚠️ The local LM Studio model hit an error and couldn't answer."


def test_receipts_count_the_whole_fifo_and_do_not_reveal_text():
    from agents.core.turn_steer import steer_http_receipt

    with track_turn_steer(session_id="receipt-one", actor="actor", owner=True) as entry:
        assert steer_owner_session("receipt-one", "owner instruction") == ("queued", 1)
        status, pending, first = steer_http_receipt("actor", "first private instruction",
                                                     session_id="receipt-one")
        assert (status, pending) == ("queued", 2)
        assert first == {"queue": entry.queue, "position": 2}
        entry.channel.poll(max_messages=2)
        status, pending, second = steer_http_receipt("actor", "second private instruction",
                                                      session_id="receipt-one")
        assert (status, pending) == ("queued", 1)
        assert second == {"queue": first["queue"], "position": 3}
        assert entry.receipt() == {"queue": first["queue"], "consumed": 2}
        assert "private" not in json.dumps((first, second, entry.receipt()))
    with track_turn_steer(session_id="receipt-two", actor="actor") as other:
        assert other.queue != first["queue"]


@pytest.mark.asyncio
async def test_concurrent_same_session_requires_an_exact_turn():
    from agents.core.turn_steer import steer_http_receipt

    ready = asyncio.Event()
    release = asyncio.Event()

    async def hold(turn_id):
        with track_turn_steer(session_id="same", actor="actor", turn_id=turn_id) as entry:
            ready.set()
            await release.wait()
            return entry

    one = asyncio.create_task(hold("a" * 32))
    await ready.wait()
    ready.clear()
    two = asyncio.create_task(hold("b" * 32))
    await ready.wait()
    try:
        assert steer_http("actor", "ambiguous", session_id="same") == ("no_active_turn", 0)
        assert steer_http_receipt("actor", "ambiguous", session_id="same") == (
            "no_active_turn", 0, None)
        assert steer_http_receipt("actor", "exact", turn_id="b" * 32)[0] == "queued"
    finally:
        release.set()
        first, second = await asyncio.gather(one, two)
    assert first.channel.pending == 0 and second.channel.pending == 1


@pytest.mark.asyncio
async def test_failed_model_response_does_not_consume_a_staged_receipt():
    runtime = setup_runtime()

    class FailedBackend:
        async def generate_tool_turn(self, **kwargs):
            return ToolTurn(content=FAILURE, finish_reason="stop")

    with track_turn_steer(session_id="failed-model", actor="actor") as entry:
        assert steer_http("actor", "private", session_id="failed-model") == ("queued", 1)
        await runtime.run(agent_id="jarvis", backend=FailedBackend(), model="gpt-5",
                          prompt="synthetic", system="AUTHORITY", max_tokens=64, temperature=0)
        assert entry.receipt()["consumed"] == 0
        assert entry.channel.pending == 1


@pytest.mark.asyncio
async def test_late_draft_stays_unacknowledged_if_followup_model_fails():
    runtime = setup_runtime()
    calls = 0

    class FailedFollowup:
        async def generate_tool_turn(self, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                assert steer_http("actor", "private late steer", session_id="late-model") == ("queued", 1)
                return ToolTurn(content="Earlier draft.", finish_reason="stop")
            return ToolTurn(content=FAILURE, finish_reason="stop")

    with track_turn_steer(session_id="late-model", actor="actor") as entry:
        await runtime.run(agent_id="jarvis", backend=FailedFollowup(), model="gpt-5",
                          prompt="synthetic", system="AUTHORITY", max_tokens=64, temperature=0)
        assert calls == 2
        assert entry.receipt()["consumed"] == 0
        assert entry.channel.pending == 1


@pytest.mark.asyncio
async def test_late_draft_stays_unacknowledged_when_followup_never_dispatches():
    runtime = setup_runtime()
    compactions = 0

    async def compact(*args, **kwargs):
        nonlocal compactions
        compactions += 1
        return False

    runtime._compact_context = compact

    class FirstDraft:
        def __init__(self):
            self.calls = 0

        async def generate_tool_turn(self, **kwargs):
            self.calls += 1
            assert steer_http("actor", "private late steer", session_id="blocked-followup") == ("queued", 1)
            return ToolTurn(content="Earlier draft.", finish_reason="stop")

    backend = FirstDraft()
    with track_turn_steer(session_id="blocked-followup", actor="actor") as entry:
        await runtime.run(agent_id="jarvis", backend=backend, model="gpt-5",
                          prompt="synthetic", system="AUTHORITY", max_tokens=64, temperature=0)
        assert backend.calls == 1 and compactions == 1
        assert entry.receipt()["consumed"] == 0
        assert entry.channel.pending == 1


@pytest.mark.asyncio
async def test_stream_end_reports_only_successfully_consumed_prefix(tmp_path, monkeypatch):
    from agents import web
    from agents.core.channels import outbound_safety
    from agents.core.steering import prepare_steering_rows
    from tests.test_h226_cli_governance_prompts import _host

    monkeypatch.setattr(outbound_safety, "_known_redactor", lambda text: text)
    orch, _cap, stream = await _host(tmp_path, monkeypatch)
    entered = asyncio.Event()
    resume = asyncio.Event()

    async def model(message, channel, on_token, **kwargs):
        entered.set()
        await resume.wait()
        batch = prepare_steering_rows("jarvis")
        assert len(batch.rows) == 1
        batch.acknowledge()
        await on_token("Done")
        return "Done"

    orch.handle_input_stream = model
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                                     base_url="http://localhost") as client:
            turn_id = "c" * 32
            task = asyncio.create_task(client.post("/chat/stream", json={"message": "go"},
                                                   headers={"X-Nerva-Turn-Id": turn_id}))
            await asyncio.wait_for(entered.wait(), 5)
            first = await client.post("/chat/steer", json={"message": "private detail", "turn_id": turn_id})
            assert first.status_code == 200
            receipt = first.json()["steering"]
            assert receipt["position"] == 1
            resume.set()
            response = await asyncio.wait_for(task, 5)
        end = [json.loads(line[6:]) for line in response.text.splitlines()
               if line.startswith("data: ") and json.loads(line[6:]).get("type") == "end"][0]
        assert end["steering"] == {"queue": receipt["queue"], "consumed": 1}
        assert "private detail" not in json.dumps(end)
    finally:
        resume.set()
        await stream.aclose()
        orch._pending_input_service().close()
