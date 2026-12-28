"""H234 — a client that lost its connection asks for what came after the last event it has.

A real server on loopback, reached through a relay that can cut a connection or lose what it
carries (``tests/test_h177_reconnect_replay.py``); only the model is scripted. The page's half is in
``frontend/src/test/chat-stream-reconnect.test.ts``.
"""
import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest

from agents.cli import client as terminal
from agents.cli.client import HubClient
from agents.core import chat_reconnect as relay
from tests.test_h177_reconnect_replay import ANSWER, PRIVATE, TURN, _console, hub  # noqa: F401 — the fixture

PAGE = Path(__file__).resolve().parents[1] / "frontend" / "src" / "api" / "client.ts"


class Reader:
    """One connection of a page or a script: its numbered events, and the signs of life between them."""

    def __init__(self):
        self.rows, self.beats = [], 0

    def read(self, frame):
        if frame.startswith(":"):
            assert "id:" not in frame and "data:" not in frame, frame     # no number is used up by it
            self.beats += 1
        elif match := re.fullmatch(r"id: (\d+)\ndata: (.*)", frame):
            self.rows.append((int(match[1]), json.loads(match[2])))

    async def until(self, response, done):
        """Read on until *done*, then leave the connection as it is."""
        rest = ""
        async with asyncio.timeout(15):
            async for text in response.aiter_text():
                rest += text
                *frames, rest = rest.split("\n\n")
                for frame in frames:
                    self.read(frame)
                if done():
                    return


@pytest.mark.asyncio
async def test_a_client_reattaches_after_its_last_event_while_the_hub_keeps_saying_it_is_there(hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(relay, "HEARTBEAT_SECONDS", 0.05)
    hub.gate(7)
    hub.gate(20)
    first, second, third = Reader(), Reader(), Reader()
    resume = {**PRIVATE, "Last-Event-ID": ""}
    async with httpx.AsyncClient(base_url=hub.relay.http, trust_env=False) as http:
        async with http.stream("POST", "/chat/stream", json={"message": "once", "session_id": "test_session"},
                               headers=PRIVATE) as response:
            await first.until(response, lambda: first.beats >= 3)          # the model is silent, the line is not
            hub.relay.cut()
        hub.gates[7].set()
        await asyncio.wait_for(hub.reached[20].wait(), 5)                  # it wrote on with nobody there
        resume["Last-Event-ID"] = str(first.rows[-1][0])
        async with http.stream("POST", "/chat/stream/resume", headers=resume) as response:
            await second.until(response, lambda: second.beats >= 3)        # the new connection beats too
            hub.relay.cut()
        hub.gates[20].set()
        resume["Last-Event-ID"] = str(second.rows[-1][0])
        async with http.stream("POST", "/chat/stream/resume", headers=resume) as response:
            await third.until(response, lambda: False)
    rows = first.rows + second.rows + third.rows
    assert [number for number, _ in rows] == list(range(1, len(rows) + 1))  # none lost, none twice
    assert first.rows and second.rows and third.rows
    assert "".join(event["text"] for _, event in rows if event["type"] == "token") == ANSWER
    assert rows[-1][1]["type"] == "end" and rows[-1][1]["text"] == ANSWER
    assert hub.calls == 1


@pytest.mark.asyncio
async def test_the_terminal_waits_through_silence_and_notices_a_network_that_died(hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(relay, "HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(terminal, "STREAM_SILENCE_SECONDS", 0.6)
    monkeypatch.setattr(terminal, "STREAM_RETRY_SECONDS", 0.05)
    monkeypatch.setattr(terminal, "STREAM_RECONNECT_SECONDS", 1.0)
    hub.gate(7)
    said, drawn = [], []
    client = HubClient(hub.relay.http, timeout=5)
    turn = asyncio.create_task(asyncio.to_thread(
        _console(client, said, drawn)._stream_turn, client, {"message": "once", "session_id": "test_session"},
        "test_session", 0, TURN))
    await asyncio.wait_for(hub.reached[7].wait(), 5)
    await asyncio.sleep(1.5)                                               # well past the time of a dead line
    assert said == []
    hub.relay.losing = True                                                # still connected, and nothing arrives
    async with asyncio.timeout(5):
        while not said:
            await asyncio.sleep(0.01)
    hub.relay.losing = False
    hub.gates[7].set()
    assert await asyncio.wait_for(turn, 15) is True
    assert "picking up the same reply" in said[0]
    assert re.sub(r"\s", "", "".join(drawn)) == re.sub(r"\s", "", ANSWER)
    assert hub.calls == 1


def test_the_hub_says_it_is_there_several_times_before_a_client_gives_up():
    (page,) = re.findall(r"'chat stream idle'\), \{ transport: true \}\)\), (\d+)\)", PAGE.read_text(encoding="utf-8"))
    assert int(page) / 1000 >= 3 * relay.HEARTBEAT_SECONDS
    assert terminal.STREAM_SILENCE_SECONDS >= 3 * relay.HEARTBEAT_SECONDS
