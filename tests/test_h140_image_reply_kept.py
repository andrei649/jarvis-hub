"""H140 — a question with images survives a dropped page, on each of the three image routes.

The question goes through the real app and its route; the page then disconnects for real (the
server is told ``http.disconnect``). Only the model's own server is a stand-in.
"""
import asyncio
import gc
import json

import httpx
import pytest

import agents.web as web
from agents.core import chat_reconnect as relay
from agents.core.llm import vlm
from agents.core.llm.egress import llm_async_client
from tests.test_h277_selected_composer import _bind_native_store
from tests.test_h277_selected_ollama import _review, selected  # noqa: F401
from tests.test_h277_vision_auto_consumer import route  # noqa: F401
from tests.test_h277_xai_image import _answer, _body, _preview, _selected

TURN = "a" * 32
FIRST_KEY, NEXT_KEY = "b" * 64, "c" * 64
CHAT, DESCRIBE, OLLAMA = ("/api/vlm/composer/chat-prepared", "/api/vlm/composer/describe-prepared",
                          "/api/vlm/composer/selected-chat")


class Hub:
    """One reviewed image question, and a model that answers when the test says so."""

    def __init__(self, orch, path, body, sid, headers, answer):
        self.orch, self.path, self.body, self.sid = orch, path, body, sid
        self.headers, self.answer = headers, answer
        self.calls, self.status = 0, 200
        self.asked = self.finish = self.cancelled = None

    async def model(self, _request):
        self.calls += 1
        self.asked.set()
        try:
            await self.finish.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return httpx.Response(self.status, json=self.answer)

    def run(self, scenario):
        async def main():
            self.asked, self.finish, self.cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
            transport = httpx.ASGITransport(app=web.app, client=("127.0.0.1", 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost",
                                         headers=self.headers) as self.client:
                try:
                    await asyncio.wait_for(scenario(self), 20)
                finally:
                    self.finish.set()
                    await relay.cancel()
        asyncio.run(main())

    def keys(self, key=FIRST_KEY):
        return {**self.headers, "X-Nerva-Turn-Id": TURN, "X-Nerva-Reconnect": key}

    async def send_then_lose_the_page(self, ):
        """POST the question; the page goes away once the model is at work."""
        body, sent = json.dumps(self.body).encode(), []
        parts = iter([{"type": "http.request", "body": body, "more_body": False}])

        async def receive():
            for part in parts:
                return part
            await self.asked.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        headers = {**self.keys(), "Host": "localhost", "Content-Type": "application/json",
                   "Content-Length": str(len(body))}
        await web.app({
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
            "method": "POST", "scheme": "http", "path": self.path, "raw_path": self.path.encode(),
            "query_string": b"", "root_path": "", "client": ("127.0.0.1", 1), "server": ("localhost", 80),
            "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()],
        }, receive, send)
        assert sent[0]["status"] == 200, sent
        return dict(sent[0]["headers"])

    async def live(self):
        return (await self.client.get("/chat/stream/live", params={"session_id": self.sid})).json()["turns"]

    async def attach(self):
        reply = await self.client.post("/chat/stream/attach", headers=self.keys(NEXT_KEY), json={
            "session_id": self.sid, "expected_session_instance": relay_turn().still_bound.sessions[self.sid][1]})
        assert reply.status_code == 200, reply.text
        return end_of(reply.text)

    def saved(self):
        return [(turn.role, turn.content) for turn in self.orch.memory.conversation.sessions[self.sid]]


def relay_turn():
    return next(turn for key, turn in relay._live.items() if key[2] == TURN)


def end_of(text):
    events = [json.loads(line.removeprefix("data: ")) for line in text.splitlines() if line.startswith("data: ")]
    assert events[-1]["type"] == "end", events
    return events[-1]


async def settled():
    await asyncio.wait_for(asyncio.shield(relay_turn().task), 10)


@pytest.fixture
def prepared(route, monkeypatch, tmp_path):  # noqa: F811
    """A cloud model selected for the conversation; the caller picks the route."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    orch, backend, sid = _selected(monkeypatch)
    _bind_native_store(orch, monkeypatch, tmp_path, sid)

    def build(path=CHAT):
        hub = Hub(orch, path, _body(_preview(route, sid), sid), sid,
                  {"X-User-Token": "image-test", "X-Admin-Token": "image-admin"}, _answer("A blue square."))
        monkeypatch.setattr(vlm, "llm_async_client", lambda provider, **kwargs: llm_async_client(
            provider, transport=httpx.MockTransport(hub.model), **kwargs))
        return hub

    yield build
    asyncio.run(backend.aclose())


@pytest.fixture
def ollama(selected):  # noqa: F811
    """The local model the conversation itself uses."""
    hub = Hub(selected.orch, OLLAMA, _review(selected), "selected_s",
              {"X-User-Token": "selected-test", "X-Admin-Token": "selected-admin"}, selected.response)
    selected.turn.backend.client._transport = httpx.MockTransport(hub.model)
    return hub


@pytest.fixture(params=[CHAT, DESCRIBE, OLLAMA])
def hub(request):
    if request.param == OLLAMA:
        return request.getfixturevalue("ollama")
    return request.getfixturevalue("prepared")(request.param)


def test_an_image_answer_written_after_the_page_vanished_is_replayed_whole(hub):
    async def scenario(hub):
        headers = await hub.send_then_lose_the_page()
        assert headers[b"x-nerva-reconnect"] == b"1"
        listed = await hub.live()
        assert [(row["turn_id"], row["question"], row["done"]) for row in listed] == [
            (TURN, hub.body["prompt"], False)]
        # Only what is written into the conversation is looked for among its saved messages.
        assert listed[0]["saves"] is (hub.path != DESCRIBE)
        assert not hub.cancelled.is_set()
        hub.finish.set()
        await settled()
        end = await hub.attach()
        assert end["text"] == "A blue square." and end["session_id"] == hub.sid
        assert end["image"]["model"] and isinstance(end["image"]["local"], bool)
        assert hub.calls == 1
        saved = hub.saved()
        if hub.path == DESCRIBE:
            assert saved == []
        else:
            assert [role for role, _ in saved] == ["user", "assistant"]
            assert saved[0][1].startswith(hub.body["prompt"]) and saved[1][1] == "A blue square."
        # The images are not held for the half hour the answer is kept.
        gc.collect()
        assert not [body for body in gc.get_objects() if type(body).__name__ in (
            "PreparedComposerVisionBody", "SelectedImageSend")]
        assert not hasattr(relay_turn().still_bound.request, "_body")

    hub.run(scenario)


def test_stop_still_ends_an_image_question_whose_page_is_gone(hub):
    async def scenario(hub):
        await hub.send_then_lose_the_page()
        stopped = await hub.client.post("/chat/interrupt", json={"turn_id": TURN})
        assert stopped.json()["interrupted"] == 1
        await settled()
        assert hub.cancelled.is_set()
        end = await hub.attach()
        assert [notice["code"] for notice in end["notices"]] == ["turn_interrupted"]
        assert "image" not in end and hub.saved() == []

    hub.run(scenario)


def test_a_failure_while_away_is_told_to_the_page_that_returns(hub):
    async def scenario(hub):
        hub.status = 503
        await hub.send_then_lose_the_page()
        hub.finish.set()
        await settled()
        assert (await hub.live())[0]["saves"] is False   # nothing of it is among the saved messages
        end = await hub.attach()
        assert end["text"] == "" and end["image"]["error"] and hub.saved() == []

    hub.run(scenario)


def test_choosing_another_default_chat_meanwhile_does_not_lose_the_answer(prepared):
    async def scenario(hub):
        await hub.send_then_lose_the_page()
        hub.orch._session_id_default = "another_chat"
        hub.finish.set()
        await settled()
        assert (await hub.attach())["text"] == "A blue square."
        assert [role for role, _ in hub.saved()] == ["user", "assistant"]

    prepared().run(scenario)


def test_nothing_more_is_sent_once_another_default_chat_was_chosen(prepared, monkeypatch):
    """An empty answer is asked for again, but only while its conversation is the chosen one."""
    monkeypatch.setenv("JARVIS_ROLE_VISION_EMPTY_RETRIES", "1")

    async def scenario(hub):
        hub.answer = _answer("")
        await hub.send_then_lose_the_page()
        hub.orch._session_id_default = "another_chat"
        hub.finish.set()
        await settled()
        assert hub.calls == 1
        end = await hub.attach()
        assert end["image"]["error"] and hub.saved() == []

    prepared().run(scenario)


def test_with_keeping_switched_off_the_question_ends_with_its_page(prepared):
    async def scenario(hub):
        monkeypatched = hub.orch.get_setting
        hub.orch.get_setting = lambda key, default=None: 0 if key == relay.GRACE_SETTING else monkeypatched(key, default)
        await hub.send_then_lose_the_page()
        await asyncio.wait_for(hub.cancelled.wait(), 5)
        assert await hub.live() == [] and hub.saved() == []

    prepared().run(scenario)


def test_an_answer_being_saved_is_saved_whole_even_if_the_turn_is_dropped(prepared):
    async def scenario(hub):
        saving, go_on = asyncio.Event(), asyncio.Event()
        add_turn = hub.orch.memory.add_turn

        async def slow(sid, role, *args, **kwargs):
            if role == "assistant":
                saving.set()
                await go_on.wait()
            return await add_turn(sid, role, *args, **kwargs)

        hub.orch.memory.add_turn = slow
        hub.finish.set()
        await hub.send_then_lose_the_page()
        await asyncio.wait_for(saving.wait(), 5)
        # Too late to stop: the hub says so instead of confirming it.
        stopped = await hub.client.post("/chat/interrupt", json={"turn_id": TURN})
        assert stopped.json()["interrupted"] == 0
        turn = relay_turn()
        turn.close()
        go_on.set()
        await asyncio.gather(turn.task, return_exceptions=True)
        assert [role for role, _ in hub.saved()] == ["user", "assistant"]

    prepared().run(scenario)


def test_a_page_that_does_not_ask_for_it_gets_the_plain_answer(hub):
    async def scenario(hub):
        hub.finish.set()
        reply = await hub.client.post(hub.path, json=hub.body)
        assert reply.json()["response"] == "A blue square."
        assert relay._live == {}

    hub.run(scenario)


def test_without_room_the_answer_still_arrives_as_an_ordinary_stream(prepared, monkeypatch):
    monkeypatch.setattr(relay, "make_room", lambda: False)

    async def scenario(hub):
        hub.finish.set()
        reply = await hub.client.post(hub.path, json=hub.body, headers=hub.keys())
        assert "X-Nerva-Reconnect" not in reply.headers
        assert end_of(reply.text)["text"] == "A blue square."

    prepared().run(scenario)
