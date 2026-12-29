"""H033/H372 — what a change of key health may not do: spoil work that is under way, or
send a message to accounts it has no business at.

One provider request takes seconds to minutes, and a key's rest often ends within them.
Real: the routes, the vision scope, the judge, the adapters and their hooks. Fake: the
network, which can change something while it answers.
"""
from __future__ import annotations

import asyncio
import gzip
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from agents import web
from agents.core.llm import key_pools, quota
from tests.key_pool_world import MODELS, key, world  # noqa: F401

REAL_SEND = httpx.AsyncHTTPTransport.handle_async_request     # before the world puts its own in place
PICTURE = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5E"
           "rkJggg==")
VISION = ("JARVIS_ROLE_VISION_MODEL", "JARVIS_ROLE_VISION_KEY", "JARVIS_ROLE_VISION_BASE_URL",
          "JARVIS_ROLE_VISION_PROVIDER")
FLAGGED = {"error": {"code": 403, "message": "Your chosen model requires moderation and your input was flagged",
                     "metadata": {"reasons": ["violence"], "flagged_input": "hello"}}}
NO_MODEL = {"error": {"message": "Project `proj_1` does not have access to model `gpt-x`",
                      "type": "invalid_request_error", "code": "model_not_found"}}


def _two(world, provider):  # noqa: F811
    """(keys, ids) of two keys the owner added, the first of which rests (it was rate limited)."""
    extra = {"acknowledge_training": True} if provider == "gemini" else {}
    keys = [key(name, provider) for name in ("first", "second")]
    ids = [world.add(provider, value, **extra) for value in keys]
    _rest(provider, keys[0])
    return keys, ids


def _rest(provider, value):
    for pool in {id(p): p for p in (key_pools.live_pools().get(provider), key_pools.build(provider)) if p}.values():
        pool.report_failure(value, status=429)


def _rest_ends(provider, value):
    """Time passes: the rest of *value* is over, for the running pool and in the stored record."""
    managed = key_pools.key_id(provider, value)
    quota.get_store().save_rest(provider, managed, until=time.time() - 1, failures=1, reason="rate_limit", status=429)
    pool = key_pools.live_pools().get(provider)
    for row in pool._profiles if pool else ():
        if row.api_key == value:
            row.cooldown_until = 0.0


def _answering(world, change):  # noqa: F811
    """Make *change* happen once, while the provider works on the next request."""
    plain, left = world.wire._body, [change]

    def body(request):
        if left:
            left.pop()()
        return plain(request)

    world.wire._body = body
    return lambda: setattr(world.wire, "_body", plain)


# ── an image question ────────────────────────────────────────────────────────────


def _look(world, *, between=None):  # noqa: F811
    """One image question over the HUD's routes: review the destination, then send."""
    http = TestClient(web.app, client=("127.0.0.1", 50000))
    status = http.get("/api/vlm/composer/status").json()
    assert status["configured"], status
    if between is not None:
        between()
    got = http.post("/api/vlm/composer/describe", json={
        "prompt": "what is this?", "images": [PICTURE], "expected_destination": status["destination"],
        "expected_binding": status["binding"], "remote_ack": True})
    return got.status_code, got.json().get("response") or got.json().get("reason")


@pytest.mark.parametrize("provider", ["openrouter", "deepinfra"])
def test_an_answered_image_question_is_kept_whatever_happens_to_the_health_of_the_keys(world, provider):  # noqa: F811
    world.start()
    for name, value in zip(VISION, ("acme/looks-at-images", "", "", provider), strict=True):
        world.patch.setenv(name, value)
    (one, two), ids = _two(world, provider)

    def asked(change=None, between=None):
        world.wire.sent.clear()
        undo = _answering(world, change) if change else (lambda: None)
        try:
            return _look(world, between=between), world.wire.keys
        finally:
            undo()

    assert asked(lambda: _rest_ends(provider, one)) == ((200, "hi"), [two])
    _rest(provider, one)
    assert asked(lambda: _rest(provider, two)) == ((200, "hi"), [two])      # a chat's refusal of the key in use
    _rest(provider, one)
    quota.get_store().clear_rest(provider, ids[1])
    assert asked(lambda: world.add(provider, key("third"))) == ((200, "hi"), [two])
    # The review names a destination, not the account whose turn it was: any of the pool may send.
    assert asked(between=lambda: _rest_ends(provider, one)) == ((200, "hi"), [one])
    # A key the owner took away in the middle does void the answer it gave.
    _rest(provider, one)
    assert asked(lambda: world.ok("DELETE", f"/{provider}/keys/{ids[1]}")) == ((409, "vlm_destination_changed"), [two])


def test_a_picture_for_the_chat_model_keeps_its_key_while_a_rotating_pool_moves_on(world):  # noqa: F811
    from agents.core.llm.vision_main import selected_main_config
    from agents.core.llm.vision_policy import composer_request_scope
    from agents.core.llm.vlm import VLMBackend

    world.choose("openrouter")
    world.start()
    for strategy in ("round_robin", "least_used", "random", "fill_first"):
        world.ok("DELETE", "/openrouter")
        (one, two), _ids = _two(world, "openrouter")
        world.ok("PUT", "/openrouter/strategy", {"strategy": strategy})
        world.wire.sent.clear()

        def resolved():
            return selected_main_config(world.backend("openrouter"), MODELS["openrouter"], "cloud-compatible")

        async def ask():
            config = resolved()
            backend = VLMBackend(base_url=config.base_url, api_key=config.api_key, provider_id="openrouter",
                                 composer_auth=True)
            try:
                with composer_request_scope(config, backend, resolve_config=resolved, remote_ack=True,  # noqa: B023
                                            principal=SimpleNamespace(channel="web")):
                    return await backend.generate_vision_checked(config.model, "what is this?", [PICTURE])
            finally:
                await backend.aclose()

        undo = _answering(world, lambda: _rest_ends("openrouter", one))  # noqa: B023
        assert asyncio.run(ask()) == "hi" and world.wire.keys == [two], strategy
        undo()


def test_a_catalog_choice_made_with_one_key_of_the_pool_serves_the_others(world):  # noqa: F811
    """DeepInfra without a chosen model asks its catalog once, not once per account."""
    from agents.core.llm import vision_deepinfra

    vision_deepinfra.clear_cache()
    world.start()
    for name, value in zip(VISION, ("", "", "", "deepinfra"), strict=True):
        world.patch.setenv(name, value)
    (one, two), _ids = _two(world, "deepinfra")
    listed = {"json": {"data": [{"id": "acme/sees", "metadata": {"tags": ["chat", "vision"]}}]}}
    world.wire._body = lambda _request: listed

    async def prepared():
        return await vision_deepinfra.prepare_config()

    undo = _answering(world, lambda: _rest_ends("deepinfra", one))
    assert asyncio.run(prepared()).model == "acme/sees" and world.wire.keys == [two]
    undo()
    assert vision_deepinfra.resolve_config().api_key == one
    vision_deepinfra.clear_cache()


# ── the approval judge and a video, whose data consent is the owner's ────────────


def _judge(world):  # noqa: F811
    from agents.core.autonomy import approval_judge as aj

    for name, value in ((aj.ENV_KEY, ""), ("JARVIS_ROLE_APPROVAL_JUDGE_PROVIDER", "openai-compatible"),
                        ("JARVIS_ROLE_APPROVAL_JUDGE_MODEL", "judge-model"),
                        ("JARVIS_ROLE_APPROVAL_JUDGE_BASE_URL", "https://api.openai.com/v1"),
                        ("JARVIS_ROLE_APPROVAL_JUDGE_ALLOW_REMOTE", "1"), ("JARVIS_STRICT_LOCAL", "")):
        world.patch.setenv(name, value)
    return aj.ApprovalJudge(router=world.orch.llm_router)


def _allow_judge(world):  # noqa: F811
    from agents.core.autonomy import approval_judge as aj
    from agents.core.llm import data_handling as dh

    target = aj.describe_data_target(world.orch.llm_router)
    dh.acknowledge(world.orch.llm_router, target.provider, True, dh.role_target_scope(target),
                   SimpleNamespace(log=lambda _event: None), target="role:approval_judge")


def test_a_judgement_survives_the_end_of_a_rest_and_one_consent_covers_the_pool(world):  # noqa: F811
    world.start()
    judge = _judge(world)
    (one, two), ids = _two(world, "openai-compatible")
    _allow_judge(world)
    verdict = '{"risk": 4, "why": "Look at the target"}'
    world.wire._body = lambda _request: {"json": {"choices": [{"message": {"content": verdict}}]}}
    card = {"id": "t1", "agent": "pepper", "tool": "write_file", "args": {"path": "notes.txt"}}

    def score():
        world.wire.sent.clear()
        return asyncio.run(judge.score(card, judge.status())), world.wire.keys

    undo = _answering(world, lambda: _rest_ends("openai-compatible", one))
    answer, keys = score()
    undo()
    assert (answer["score"], keys) == (4, [two])
    answer, keys = score()                               # the first key again: the consent names the pool
    assert (answer["score"], keys) == (4, [one])
    world.add("openai-compatible", key("third"))         # another account is another decision
    with pytest.raises(Exception, match="acknowledgment"):
        score()
    assert world.wire.keys == []


def test_an_approval_of_a_video_analysis_and_a_smart_opinion_outlive_a_rest(world):  # noqa: F811
    from agents.core.autonomy import approval_judge as aj
    from agents.core.autonomy.smart_approvals import judge_revision
    from agents.core.llm.data_handling import role_target_scope
    from agents.core.llm.video_policy import chain_class_binding, describe_video_route_set

    world.start()
    judge = _judge(world)
    (one, two), ids = _two(world, "openrouter")
    _rest("openai-compatible", _two(world, "openai-compatible")[0][0])
    for name, value in zip(VISION, ("acme/sees", "", "", "openrouter"), strict=True):
        world.patch.setenv(name, value)
    for name, value in (("PROVIDER", "openrouter"), ("MODEL", "acme/watches"), ("KEY", ""),
                        ("BASE_URL", "https://openrouter.ai/api/v1")):
        world.patch.setenv(f"JARVIS_ROLE_VIDEO_{name}", value)

    def bound():
        routes = describe_video_route_set()
        return (routes[0].authorization, chain_class_binding(routes, {"question": "?"}, ()), role_target_scope(routes[0]),
                judge_revision(judge.status(), aj.describe_data_target(world.orch.llm_router)))

    before = bound()
    _rest_ends("openrouter", one)
    _rest_ends("openai-compatible", one)
    after = bound()
    assert (before[0], after[0]) == (f"Bearer {two}", f"Bearer {one}")
    assert before[1:] == after[1:]
    world.ok("DELETE", f"/openrouter/keys/{ids[1]}")
    changed = bound()
    assert changed[1] != after[1] and changed[2] != after[2]


# ── a background call that is under way ──────────────────────────────────────────


class _Provider:
    """A provider on the loopback, over a real connection: it holds its answer until told to go on."""

    async def __aenter__(self):
        self.asked, self.go, self.keys = asyncio.Event(), asyncio.Event(), []
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}/v1"
        return self

    async def __aexit__(self, *_exc):
        self.go.set()
        self.server.close()

    async def _serve(self, reader, writer):
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
            await reader.readexactly(int(head.split("content-length:")[1].split()[0]))
            self.keys.append(head.split("authorization: bearer ")[1].split()[0])
            self.asked.set()
            await self.go.wait()
            body = b'{"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}'
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: %d\r\n\r\n" % len(body)
                         + body)
            await writer.drain()
        finally:
            writer.close()


@pytest.mark.parametrize("use", ["background task", "chat"])
def test_a_call_under_way_outlives_every_change_of_the_stored_keys(world, use):  # noqa: F811
    from agents.core.llm import auxiliary_routes

    provider, first = "openai-compatible", key("first")
    model = MODELS[provider]
    world.patch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", REAL_SEND)
    world.patch.setattr(auxiliary_routes, "_RETIRE_CHECK", 0.01, raising=False)
    world.patch.setattr(auxiliary_routes, "_RETIRE_IDLE", 0.03, raising=False)
    if use == "chat":
        world.choose(provider)
    world.start()
    router = world.orch.llm_router

    def adapter():
        return world.backend(provider) if use == "chat" else auxiliary_routes.route_backend(router, provider, model)

    async def meanwhile(change):
        """(answer, whether the adapter stayed) of a call that *change* and a second use fall into."""
        async with _Provider() as there:
            world.patch.setenv("OPENAI_BASE_URL", there.url)
            await router.detect()
            backend = adapter()
            call = asyncio.create_task(backend.generate(model, "a title, please"))
            await asyncio.wait_for(there.asked.wait(), 5)
            await change()
            stayed = adapter() is backend
            await asyncio.sleep(0.1)              # longer than an idle adapter is kept here
            assert not backend.client.is_closed
            there.go.set()
            answer = await call
            await asyncio.sleep(0.1)
            assert backend.client.is_closed is not stayed and there.keys == [first]
            return answer, stayed

    async def unrelated():
        await asyncio.to_thread(key_pools._store().set, "mcp.oauth.some-server", "a refreshed grant")

    async def another_key():
        await asyncio.to_thread(key_pools.add, provider, key("second"))
        if use == "chat":                         # what the route does for a provider in use
            await router.detect()

    asyncio.run(asyncio.to_thread(key_pools.add, provider, first))
    assert asyncio.run(meanwhile(unrelated)) == ("hi", True)
    assert asyncio.run(meanwhile(another_key)) == ("hi", False)
    assert asyncio.run(meanwhile(router.detect)) == ("hi", False)


# ── a refusal that is not about the key ──────────────────────────────────────────


ALL = ("openrouter", "anthropic", "gemini", "deepinfra", "openai-responses", "xai")


def _refusing(world, body, *, only=None, status=403):  # noqa: F811
    """The provider answers *status* with *body*, to every key or to one."""
    plain = world.wire.answer

    def answer(request):
        got = plain(request)
        return httpx.Response(status, json=body, request=request) if only in (None, world.wire.keys[-1]) else got

    world.wire.answer = answer
    return lambda: setattr(world.wire, "answer", plain)


def test_a_flagged_message_goes_to_one_account_and_a_missing_model_to_the_next_and_neither_rests_a_key(world):  # noqa: F811
    violates = {"error": "Content violates usage guidelines. Team: t, API key ID: k, Failed check: X"}
    for provider in ALL:
        if provider not in ("anthropic", "gemini"):
            world.choose(provider)
        world.start()
        extra = {"acknowledge_training": True} if provider == "gemini" else {}
        one, two = keys = [key(name, provider) for name in ("first", "second")]
        for value in keys:
            world.add(provider, value, **extra)
        for how in ("generate", "stream"):
            for body in (FLAGGED, violates):
                world.wire.sent.clear()
                undo = _refusing(world, body)
                world.ask(provider, how=how)
                undo()
                assert world.wire.keys == [one], (provider, how, body)
        world.wire.sent.clear()
        undo = _refusing(world, NO_MODEL, only=one)
        assert world.ask(provider) == "hi", provider
        undo()
        assert world.wire.keys == [one, two] and world.pool(provider)["healthy"] == 2, provider


def test_an_image_the_provider_refuses_for_its_content_moves_no_chat(world):  # noqa: F811
    world.choose("openrouter")
    world.start()
    for name, value in zip(VISION, ("acme/looks-at-images", "", "", "openrouter"), strict=True):
        world.patch.setenv(name, value)
    keys = [key(name) for name in ("first", "second")]
    for value in keys:
        world.add("openrouter", value)
    assert world.ask("openrouter", session="conv") == "hi"
    for body in (FLAGGED, NO_MODEL):
        undo = _refusing(world, body)
        assert _look(world)[0] == 502
        undo()
        world.wire.sent.clear()
        assert world.ask("openrouter", session="conv") == "hi" and world.wire.keys == [keys[0]]
    for status, body in ((403, {"error": {"code": 403, "message": "Key limit exceeded (total limit)"}}),
                         (400, {"error": {"code": "invalid_api_key", "message": "Incorrect API key"}})):
        undo = _refusing(world, body, status=status)
        assert _look(world)[0] == 502
        undo()
        assert world.pool("openrouter")["healthy"] == 1, status      # these are about the key
        world.ok("POST", "/openrouter/reset", {})


WORDS = (
    ("Your chosen model requires moderation and your input was flagged for violence", "request"),
    ("Content violates usage guidelines. Failed check: SAFETY_CHECK_TYPE_VIOLENCE", "request"),
    ("The image you sent was flagged by our safety system", "request"),
    ('{"code": "content_policy_violation"}', "request"),
    ("Project proj_1 does not have access to model gpt-x", "model"),
    ("You are not allowed to use this model", "model"),
    ("The model acme/one is not available for your plan", "model"),
    ("Key limit exceeded (total limit). Manage it using your settings", "key"),
    ("Your API key was reported as leaked. Please use another API key.", "key"),
    ("Your account was flagged for unusual activity", "key"),
    ("Request not allowed", "key"), ("", "key"), ("<html>Forbidden</html>", "key"),
    ("x" * 200_000 + "your input was flagged", "key"))                    # further in than anyone reads


def test_the_words_of_a_403_decide_what_it_refused():
    for text, kind in WORDS:
        response = httpx.Response(403, text=text)
        asyncio.run(key_pools.read_refusal(response))
        assert key_pools.refused(response) == kind, text[:80]
        assert key_pools.refused(httpx.Response(401, text=text)) == "key"
    assert not key_pools.refused(httpx.Response(500))
    packed = httpx.Response(403, content=gzip.compress(WORDS[0][0].encode()), headers={"content-encoding": "gzip"})
    asyncio.run(key_pools.read_refusal(packed))
    assert key_pools.refused(packed) == "request"


def test_reading_a_403_is_bounded_and_leaves_the_body_whole(monkeypatch):
    """The words are looked for in the first part; whoever reads the answer next has all of it."""
    size, sent = 3 * key_pools._REFUSAL_BYTES, []

    async def body(end):
        for _ in range(size // 1024):
            sent.append(1)
            yield b"x" * 1024
        if not end:
            await asyncio.sleep(30)

    async def run():
        async def serve(request):
            return httpx.Response(403, content=body(request.url.path == "/ends"))

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve), base_url="https://api.example.com",
                                     event_hooks={"response": [key_pools.read_refusal]}) as client:
            async with client.stream("GET", "/ends") as response:
                assert len(sent) * 1024 <= key_pools._REFUSAL_BYTES + 1024
                assert len(await response.aread()) == size
            monkeypatch.setattr(key_pools, "_REFUSAL_BYTES", size * 2)
            monkeypatch.setattr(key_pools, "_REFUSAL_SECONDS", 0.05)
            started = time.monotonic()
            async with client.stream("GET", "/hangs") as response:
                assert key_pools.refused(response) == "key" and time.monotonic() - started < 5

    asyncio.run(run())


# ── a bad key that the provider answers with a 400 ────────────────────────────────


GEMINI_BAD_KEY = {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                            "status": "INVALID_ARGUMENT", "details": [{
                                "@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID",
                                "domain": "googleapis.com"}]}}
XAI_BAD_KEY = {"code": "Client specified an invalid argument",
               "error": "Incorrect API key provided: sk***7d. You can obtain an API key from https://console.x.ai."}
BAD_REQUEST = {"error": {"code": 400, "message": "Invalid value: the API key field is not known", "details": []}}


def test_a_revoked_key_that_gets_a_400_rests_and_the_next_one_answers(world):  # noqa: F811
    """Gemini and xAI refuse a wrong, expired or revoked key with 400, not 401."""
    from agents.core.llm.auth_rotation import AuthLease
    from agents.core.llm.gemini_context import GeminiRequestBinding

    for provider, body in (("gemini", GEMINI_BAD_KEY), ("xai", XAI_BAD_KEY)):
        if provider == "xai":
            world.choose(provider)
        world.start()
        extra = {"acknowledge_training": True} if provider == "gemini" else {}
        one, two = keys = [key(name, provider) for name in ("first", "second")]
        ids = [world.add(provider, value, **extra) for value in keys]
        for how in ("generate", "stream", "tool_turn"):
            world.wire.sent.clear()
            undo = _refusing(world, body, only=one, status=400)
            assert world.ask(provider, how=how) == "hi" and world.wire.keys == [one, two], (provider, how)
            row = next(r for r in world.pool(provider)["profiles"] if r["key_id"] == ids[0])
            assert (row["state"], row["reason"], row["last_status"]) == ("resting", "rejected", 400)
            assert world.ask(provider, how=how) == "hi" and world.wire.keys == [one, two, two]
            undo()
            world.ok("POST", f"/{provider}/reset", {})
            world.wire.sent.clear()
            undo = _refusing(world, BAD_REQUEST, status=400)            # the message is wrong, not the key
            world.ask(provider, how=how)
            undo()
            assert world.wire.keys == [one] and world.pool(provider)["healthy"] == 2, (provider, how)
        if provider == "gemini":                 # with a context cache: not asked again without it
            backend = world.backend(provider)
            binding = GeminiRequestBinding(lease=AuthLease(f"gemini-{ids[0]}", one), session_id="s",
                                           cache_name="cachedContents/one")
            world.wire.sent.clear()
            undo = _refusing(world, body, only=one, status=400)
            with backend.request_scope(binding):
                assert asyncio.run(backend.generate(MODELS[provider], "hello")) == "hi"
            undo()
            assert world.wire.keys == [one, two]


def test_a_refusal_that_arrives_after_the_pool_was_replaced_is_not_lost(world):  # noqa: F811
    """The owner adds a key while a message is under way, and then its key is refused."""
    world.choose("openrouter")
    world.start()
    one, two = keys = [key(name) for name in ("first", "second")]
    for value in keys:
        world.add("openrouter", value)
    plain, left = world.wire.answer, [1]
    router = world.orch.llm_router
    world.wire.fail = {one: 402}

    async def send(_self, request):
        await request.aread()
        if left:
            left.pop()
            await router.detect()
        return plain(request)

    world.patch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    assert world.ask("openrouter", session="conv") == "hi" and world.wire.keys == [one, two]
    assert world.pool("openrouter")["profiles"][0]["reason"] == "billing"
    world.wire.sent.clear()
    assert world.ask("openrouter", session="conv") == "hi" and world.wire.keys == [two]


# ── a key that rests is not asked again ──────────────────────────────────────────


def test_no_provider_asks_a_key_twice_for_one_message_or_one_that_rests(world):  # noqa: F811
    for provider in ("anthropic", "gemini", "openrouter", "openai-responses"):
        if provider not in ("anthropic", "gemini"):
            world.choose(provider)
        world.start()
        (one, two), _ids = _two(world, provider)
        world.wire.fail = {two: 402}
        for strategy, how in (("random", "generate"), ("random", "stream"), ("fill_first", "tool_turn"),
                              ("round_robin", "stream"), ("least_used", "generate")):
            world.ok("PUT", f"/{provider}/strategy", {"strategy": strategy})
            world.ok("POST", f"/{provider}/reset", {})
            _rest(provider, one)
            world.wire.sent.clear()
            world.ask(provider, how=how)
            assert world.wire.keys == [two], (provider, strategy, how)


def test_a_message_no_provider_has_seen_still_gets_its_one_try(world):  # noqa: F811
    """The guard holds one key back and the other rests: neither was asked for this message."""
    for provider in ("anthropic", "gemini", "openrouter"):
        if provider == "openrouter":
            world.choose(provider)
        world.start()
        (one, two), _ids = _two(world, provider)
        for how in ("generate", "stream"):
            for held in key_pools._prints(two):
                quota.get_store().block(provider, held, 600, 429, model="")
            world.wire.sent.clear()
            assert world.ask(provider, how=how) == "hi" and world.wire.keys == [one], (provider, how)
            _rest(provider, one)


def test_the_cloud_llm_plugin_stops_when_no_usable_key_is_left(world):  # noqa: F811
    from agents.core import resilience
    from agents.core.http_client import PluginHTTPClient
    from agents.core.plugins.cloud_llm import CloudLLMPlugin

    world.start()
    (one, two), _ids = _two(world, "anthropic")
    plugin = CloudLLMPlugin(key_for=key_pools.ready_key)
    plugin.client = PluginHTTPClient("cloud-llm", resolver=lambda *a, **k: (["93.184.216.34"], None),
                                     transport_factory=lambda _t: httpx.MockTransport(world.wire.answer))

    async def once():
        await plugin.generate("hello", agent_id="jarvis")

    noted = []
    world.patch.setattr(resilience, "get_metrics", lambda: SimpleNamespace(
        record_success=lambda *_a: noted.append("success"), record_failure=lambda *_a: noted.append("failure")))
    world.wire.fail = {two: 402}
    asyncio.run(once())
    assert world.wire.keys == [two] and noted == ["failure"]
    world.wire.sent.clear()
    asyncio.run(once())                                  # both rest: the first is the last resort, once
    assert len(world.wire.keys) == 1
    world.wire.fail, plain = {}, world.wire.answer
    world.ok("POST", "/anthropic/reset", {})
    world.wire.sent.clear()
    undo = _refusing(world, FLAGGED)                     # one message refused, then one key called bad
    plugin.client = PluginHTTPClient("cloud-llm", resolver=lambda *a, **k: (["93.184.216.34"], None),
                                     transport_factory=lambda _t: httpx.MockTransport(world.wire.answer))
    asyncio.run(once())
    undo()
    assert world.wire.answer == plain and world.wire.keys == [one]
    assert world.pool("anthropic")["healthy"] == 2
    undo = _refusing(world, GEMINI_BAD_KEY, only=one, status=400)
    plugin.client = PluginHTTPClient("cloud-llm", resolver=lambda *a, **k: (["93.184.216.34"], None),
                                     transport_factory=lambda _t: httpx.MockTransport(world.wire.answer))
    asyncio.run(once())
    undo()
    assert world.wire.keys == [one, one, two] and world.pool("anthropic")["healthy"] == 1
    asyncio.run(plugin.close())


# ── which conversation is forgotten first ────────────────────────────────────────


def test_the_conversation_forgotten_first_is_the_one_not_used_for_the_longest(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(quota, "MAX_AFFINITY_ROWS", 3)
    clock = [1_000_000.0]
    monkeypatch.setattr(quota.time, "time", lambda: clock[0])
    ledger, keys = key_pools._Ledger(), [key("first"), key("second")]

    def started(ledger=ledger):
        return key_pools.AuthProfilePool(keys, provider="openrouter", strategy="round_robin", ledger=ledger,
                                         clock=lambda: clock[0])

    pool = started()
    first = {name: pool.lease(name).profile_id for name in ("long", "short")}
    for hour in range(1, 4):                             # one goes on, across a restart, the other ended
        clock[0] += 3700
        if hour == 2:
            pool = started()
        assert pool.lease("long").profile_id == first["long"]
        pool.lease(f"new-{hour}")
    writes = []
    monkeypatch.setattr(quota.QuotaStore, "save_affinity", lambda *a, **k: writes.append(a))
    for _ in range(5):
        pool.lease("long")
    assert writes == []                                  # at most once an hour
    monkeypatch.undo()
    pool = started()
    assert pool._held("long") == first["long"] and pool._held("short") is None
