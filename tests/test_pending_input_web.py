"""Actual HUD SSE producer, clarify ToolRPC and guarded HTTP answer path."""

import asyncio
import json

import httpx
import pytest
from starlette.requests import Request

from agents import web
from agents.core.native_human_wait import runtime_human_wait_scope
from tests.h441_native_fixture import bind_native
from tests.test_pending_input_runtime import runtime_host


def request(headers=None):
    return Request({"type": "http", "method": "POST", "path": "/chat/stream",
                    "client": ("127.0.0.1", 123), "headers": [
                        (k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]})


async def stream_host(tmp_path, monkeypatch, *, choices=None, multi=False, headers=None, store=None, timeout=None):
    orch, cap, _gw, server, _ready, _pair, answers = runtime_host(tmp_path)
    cap["server"] = server
    bind_native(orch, monkeypatch, session_ids=("web_shared",))
    monkeypatch.setattr(web, "orch", orch)
    from agents.core.routers._deps import user_guard
    monkeypatch.delitem(web.app.dependency_overrides, web._user_guard, raising=False)
    monkeypatch.delitem(web.app.dependency_overrides, user_guard, raising=False)
    if store is None:
        monkeypatch.setattr(web, "_user_credential_required", lambda: False)
        monkeypatch.setattr(web, "_admin_configured", lambda: False)
        monkeypatch.setattr(web, "_admin_credential_ok", lambda _token: False)
    else:
        monkeypatch.setattr(web, "get_token_store", lambda: store)
        monkeypatch.setattr(web, "_env_user_active", lambda: False)
        monkeypatch.setattr(web, "_env_admin_active", lambda: False)
    if timeout is not None:
        orch._runtime_settings["agents.clarify_timeout_seconds"] = timeout

    async def model(message, channel, on_token, **kwargs):
        cap["calls"] = cap.get("calls", 0) + 1
        with runtime_human_wait_scope() as credit:
            cap["credit"] = credit
            response = await server.handle({"tool": "clarify", "args": {
                "question": "Choose the synthetic workspace", "choices": choices,
                "multi_select": multi}})
            answers.append(response["result"])
        await on_token("Finished")
        return "Finished"

    orch.handle_input_stream = model
    response = await web.chat_stream(web.ChatRequest(message="ask"), request(headers))
    return orch, cap, answers, response.body_iterator


async def event(stream, *, timeout=10):
    frame = await asyncio.wait_for(anext(stream), timeout)
    if isinstance(frame, bytes):
        frame = frame.decode()
    return json.loads(frame.removeprefix("data: ").strip())


async def visible_progress_then_end(stream):
    progress = await event(stream)
    assert set(progress) == {"type", "outcome"}
    assert progress["type"] == "outcome_progress"
    assert progress["outcome"]["output"] == {"tokens": 2, "basis": "visible_estimate"}
    finished = await event(stream)
    assert finished["type"] == "end"
    assert finished["text"] == "Finished"
    with pytest.raises(StopAsyncIteration):
        await event(stream)
    return finished


async def _wait_until_delivered(runtime) -> None:
    for _ in range(20):
        if runtime._delivered:
            return
        await asyncio.sleep(0)
    for _ in range(40):
        if runtime._delivered:
            return
        await asyncio.sleep(0.005)


@pytest.mark.asyncio
@pytest.mark.parametrize("value,other,multi,choices", [
    ("2", False, False, ["Local", "Remote"]),
    (["Local", "Remote"], False, True, ["Local", "Remote"]),
    ("Use the test dataset", True, False, ["Local", "Remote"]),
    ("Use the test dataset", False, False, []),
])
async def test_hud_question_answers_same_actual_model_turn(tmp_path, monkeypatch, value, other, multi, choices):
    orch, cap, answers, stream = await stream_host(tmp_path, monkeypatch, choices=choices, multi=multi)
    following = None
    try:
        assert (await event(stream))["type"] == "start"
        question = await event(stream)
        assert question["type"] == "clarify", "HUD model has no usable pending question"
        assert question["question"] == "Choose the synthetic workspace"
        assert not answers
        # The next generator step acknowledges the yielded question and resumes
        # the runner's delivery wait. Keep it parked without the 2s read timeout
        # while httpx.AsyncClient initializes under loaded Windows xdist workers.
        following = asyncio.create_task(event(stream, timeout=None))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://localhost") as client:
            await _wait_until_delivered(orch._pending_input_service())
            reply = await client.post(f"/chat/pending/{question['id']}/answer", json={"answer": value, "other": other})
            assert reply.status_code == 200, reply.text
            assert reply.headers["cache-control"] == "no-store"
        assert (await asyncio.wait_for(following, 5))["type"] == "token"
        await visible_progress_then_end(stream)
        assert cap["calls"] == 1
        assert answers[0]["user_response"] == ("Remote" if value == "2" else value)
        assert not orch._pending_input_service().inputs._active
    finally:
        if following is not None and not following.done():
            following.cancel()
            await asyncio.gather(following, return_exceptions=True)
        await stream.aclose()
        orch._pending_input_service().close()


@pytest.mark.asyncio
async def test_actual_managed_tokens_cannot_answer_another_actors_question(tmp_path, monkeypatch):
    from agents.core.security.token_store import TokenStore

    store = TokenStore(str(tmp_path / "tokens.db"))
    owner = store.issue("user")
    another = store.issue("user")
    orch, cap, answers, stream = await stream_host(tmp_path, monkeypatch, choices=["Local", "Remote"],
                                                 store=store, headers={"x-user-token": owner})
    following = None
    try:
        await event(stream)
        question = await event(stream)
        # Keep the question live through validation. A response is due only after cancellation.
        following = asyncio.create_task(event(stream, timeout=None))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://localhost") as client:
            await _wait_until_delivered(orch._pending_input_service())
            path = f"/chat/pending/{question['id']}/answer"
            assert (await client.post(path, json={"answer": "1"})).status_code == 401
            assert (await client.post(path, json={"answer": "1"}, headers={"x-user-token": another})).status_code == 404
            for body in [{"answer": "9"}, {"answer": ""}, {"answer": []},
                         {"cancel": True, "answer": "1"}, {"answer": "1", "actor": "owner"}]:
                assert (await client.post(path, json=body, headers={"x-user-token": owner})).status_code == 422
                assert not answers
            assert (await client.post(path, json={"cancel": True}, headers={"x-user-token": owner})).status_code == 200
            assert (await asyncio.wait_for(following, 5))["type"] == "token"
            await visible_progress_then_end(stream)
            assert (await client.post(path, json={"answer": "1"}, headers={"x-user-token": owner})).status_code == 404
        assert cap["calls"] == 1
        assert answers[0]["reason"] == "clarify_cancelled_or_timed_out"
    finally:
        if following is not None:
            following.cancel()
            await asyncio.gather(following, return_exceptions=True)
        await stream.aclose()
        orch._pending_input_service().close()
        store._conn.close()


@pytest.mark.asyncio
async def test_revocation_stops_wait_credit_and_retires_the_owned_wait(tmp_path, monkeypatch):
    from agents.core.security.token_store import TokenStore

    store = TokenStore(str(tmp_path / "tokens.db"))
    token = store.issue("user")
    orch, cap, answers, stream = await stream_host(tmp_path, monkeypatch, choices=["Local", "Remote"],
                                                 store=store, headers={"x-user-token": token})
    following = None
    try:
        await event(stream)
        question = await event(stream)
        following = asyncio.create_task(event(stream, timeout=None))
        await _wait_until_delivered(orch._pending_input_service())
        store.revoke_all("user")
        cap["credit"].seconds()  # Real runtime budget sampling observes auth revocation.
        assert (await asyncio.wait_for(following, 5))["type"] == "token"
        assert answers[0]["reason"] == "prompt_binding_lost"
        await visible_progress_then_end(stream)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://localhost") as client:
            assert (await client.post(f"/chat/pending/{question['id']}/answer", json={"answer": "1"},
                                      headers={"x-user-token": token})).status_code == 401
    finally:
        if following is not None and not following.done():
            following.cancel()
            await asyncio.gather(following, return_exceptions=True)
        await stream.aclose()
        orch._pending_input_service().close()
        store._conn.close()


@pytest.mark.asyncio
async def test_expired_hud_question_unblocks_without_answer_or_new_model_turn(tmp_path, monkeypatch):
    orch, cap, answers, stream = await stream_host(tmp_path, monkeypatch, choices=["Local", "Remote"], timeout=.02)
    try:
        await event(stream)
        question = await event(stream)
        assert (await event(stream))["type"] == "token"
        await visible_progress_then_end(stream)
        assert answers[0]["reason"] == "clarify_cancelled_or_timed_out" and cap["calls"] == 1
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://localhost") as client:
            assert (await client.post(f"/chat/pending/{question['id']}/answer", json={"answer": "1"})).status_code == 404
    finally:
        await stream.aclose()
        orch._pending_input_service().close()


async def _exercise_human_credit(tmp_path, monkeypatch, *, fail_after_reader=False, probe=None):
    from types import SimpleNamespace

    import agents.core.native_human_wait as human_wait
    from agents.core.routers import chat_pending

    clock = {"now": 1000.0}
    monkeypatch.setattr(human_wait, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    orch, cap, _answers, stream = await stream_host(tmp_path, monkeypatch, choices=["Local", "Remote"])
    runtime = orch._pending_input_service()
    following = None
    try:
        await event(stream)
        question = await event(stream)
        clock["now"] += 5
        assert cap["credit"].seconds() == 0
        assert not orch._pending_input_service()._delivered
        # The human answer may take longer than event()'s two-second SSE read
        # timeout under a loaded suite. Hold the next frame without timing out
        # while the human wait is intentional, then bound its consumption below.
        following = asyncio.create_task(anext(stream))
        if probe is not None:
            probe.update(reader=following, runtime=runtime)
        for _ in range(20):
            if runtime._delivered:
                break
            await asyncio.sleep(0)
        if fail_after_reader:
            raise AssertionError("forced early credit failure")
        clock["now"] += 5
        assert cap["credit"].seconds() == 5
        assert question["id"] in orch._pending_input_service()._delivered
        assert (orch._pending_input_service()._delivered[question["id"]].source.sender
                == chat_pending.http_actor(request()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(
                app=web.app, client=("127.0.0.1", 123)), base_url="http://localhost") as client:
            reply = await client.post(f"/chat/pending/{question['id']}/answer", json={"answer": "1"})
            assert reply.status_code == 200, reply.text
        frame = await asyncio.wait_for(following, 2)
        if isinstance(frame, bytes):
            frame = frame.decode()
        assert json.loads(frame.removeprefix("data: ").strip())["type"] == "token"
        await event(stream)
    finally:
        if following is not None:
            if not following.done():
                following.cancel()
            await asyncio.gather(following, return_exceptions=True)
        try:
            await stream.aclose()
        finally:
            runtime.close()


@pytest.mark.asyncio
async def test_human_credit_starts_only_after_stream_yield_is_acknowledged(tmp_path, monkeypatch):
    await _exercise_human_credit(tmp_path, monkeypatch)


@pytest.mark.asyncio
async def test_human_credit_early_failure_drains_reader_and_retires_prompt(tmp_path, monkeypatch):
    probe = {}
    with pytest.raises(AssertionError, match="forced early credit failure"):
        await _exercise_human_credit(tmp_path, monkeypatch, fail_after_reader=True, probe=probe)
    assert probe["reader"].done()
    assert not probe["runtime"].inputs._active


@pytest.mark.asyncio
async def test_next_sse_wait_timeout_retires_prompt_before_late_answer(tmp_path, monkeypatch):
    """A timed-out read cancels the stream, so a later answer is correctly 404."""
    orch, _cap, _answers, stream = await stream_host(
        tmp_path, monkeypatch, choices=["Local", "Remote"])
    try:
        await event(stream)
        question = await event(stream)
        following = asyncio.create_task(event(stream))
        with pytest.raises(asyncio.TimeoutError):
            await following
        assert question["id"] not in orch._pending_input_service().inputs._active
        async with httpx.AsyncClient(transport=httpx.ASGITransport(
                app=web.app, client=("127.0.0.1", 123)), base_url="http://localhost") as client:
            reply = await client.post(f"/chat/pending/{question['id']}/answer",
                                      json={"answer": "1"})
            assert reply.status_code == 404
            assert reply.json()["status"] == "unavailable"
    finally:
        await stream.aclose()
        orch._pending_input_service().close()


@pytest.mark.asyncio
async def test_ordinary_channel_binding_cannot_impersonate_a_live_http_producer(tmp_path, monkeypatch):
    orch, cap, _answers, stream = await stream_host(tmp_path, monkeypatch, choices=["Local", "Remote"])
    following = None
    try:
        await event(stream)
        question = await event(stream)
        following = asyncio.create_task(event(stream, timeout=None))
        runtime = orch._pending_input_service()
        await _wait_until_delivered(runtime)
        original = runtime._delivered[question["id"]]
        # Even knowledge of the server-side source identity does not confer
        # bind_http's private transport/auth capability on ordinary metadata.
        with runtime.bind(original.source, {"client_id": "claimed-owner"}):
            response = await cap["server"].handle({"tool": "clarify", "args": {"question": "Impersonated"}})
        assert response.get("result", {}).get("reason") == "clarify_context_unavailable"
        assert len(runtime.inputs._active) == 1
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://localhost") as client:
            assert (await client.post(f"/chat/pending/{question['id']}/answer", json={"answer": "1"})).status_code == 200
        await asyncio.wait_for(following, 5)
        await event(stream)
    finally:
        if following is not None and not following.done():
            following.cancel()
            await asyncio.gather(following, return_exceptions=True)
        await stream.aclose()
        orch._pending_input_service().close()


@pytest.mark.asyncio
async def test_disconnect_retires_prompt_and_cannot_be_answered_later(tmp_path, monkeypatch):
    orch, _cap, answers, stream = await stream_host(tmp_path, monkeypatch, choices=["Local", "Remote"])
    try:
        await event(stream)
        question = await event(stream)
        assert question["type"] == "clarify"
        await stream.aclose()
        assert not orch._pending_input_service().inputs._active
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://localhost") as client:
            response = await client.post(f"/chat/pending/{question['id']}/answer", json={"answer": "1"})
            assert response.status_code == 404
        assert not answers
    finally:
        await stream.aclose()
        orch._pending_input_service().close()


@pytest.mark.asyncio
async def test_hud_question_survives_slow_client_setup_before_answer(tmp_path, monkeypatch):
    """On loaded Windows xdist workers, client setup before POST /answer can exceed event()'s
    default 2s read timeout; parking the SSE reader during human wait must not self-cancel."""
    original_client = httpx.AsyncClient

    class SlowSetupClient(original_client):
        async def __aenter__(self):
            await asyncio.sleep(2.15)
            return await super().__aenter__()

    monkeypatch.setattr(httpx, "AsyncClient", SlowSetupClient)
    await test_hud_question_answers_same_actual_model_turn(
        tmp_path, monkeypatch, "Use the test dataset", False, False, []
    )

