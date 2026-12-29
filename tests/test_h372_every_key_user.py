"""H372 — what sends a model provider's key outside the chat adapters uses the same pool.

Cloud images and video, the cloud-LLM plugin, the approval judge and the provider check used
to read one environment variable: a key added in the hub was invisible to them, and one the
provider refused was sent again and again. Real: the approval queue, the kernel, the runtimes
and the clients with their hooks. Fake: the network under them, which answers by key.
"""
from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest

from agents.core.llm import key_pools
from tests.key_pool_world import MODELS, key, world  # noqa: F401
from tests.test_cloud_image import cloud, png  # noqa: F401
from tests.test_hermes_video_generation import _respond_deepinfra, _respond_xai, video  # noqa: F401


def _network(requests, fail, answer):
    def transport(request):
        requests.append(request)
        status = fail.get(request.headers.get("authorization", "").removeprefix("Bearer "))
        return httpx.Response(status, json={"error": "refused"}) if status else answer(request)

    return lambda _target: httpx.MockTransport(transport)


def _keys(requests):
    return [r.headers["authorization"].removeprefix("Bearer ") for r in requests if "authorization" in r.headers]


async def _accept(made, task_id):
    await made.worker.apply_decision(task_id, "accept", decided_by="test owner")
    await made.worker.tick()
    return made.queue.get(task_id).result


# ── images ───────────────────────────────────────────────────────────────────────


@pytest.fixture
def images(world, cloud, monkeypatch):  # noqa: F811
    """The image runtime as the hub builds it: it brings no key of its own."""
    from agents.core.cloud_image_runtime import CloudImageRuntime
    from agents.core.plugin_gate import BUILTIN_PLUGINS

    for plugin in ("cloud-image-openrouter", "cloud-image-xai"):
        monkeypatch.setattr(BUILTIN_PLUGINS[plugin], "enabled", True)
    cloud.requests.clear()
    cloud.fail = {}

    def answer(request):
        picture = base64.b64encode(png()).decode()
        if request.headers["host"] == "openrouter.ai":
            return httpx.Response(200, json={"choices": [{"message": {"images": [
                {"image_url": {"url": f"data:image/png;base64,{picture}"}}]}}]})
        return httpx.Response(200, json={"data": [{"b64_json": picture, "mime_type": "image/png"}]})

    runtime = CloudImageRuntime(cloud.worker, kernel=cloud.kernel, redact=lambda s: s, root=cloud.root,
                                resolver=lambda *a, **kw: (["93.184.216.34"], None),
                                transport_factory=_network(cloud.requests, cloud.fail, answer))
    cloud.executor.execution_guard = runtime.guard
    cloud.executor.register("plugin.egress", runtime.execute)
    cloud.runtime = runtime
    return cloud


@pytest.mark.parametrize("provider, options", [("openai-responses", {}), ("xai", {"backend": "xai"}),
                                               ("openrouter", {"backend": "openrouter"})])
def test_a_generated_image_uses_an_added_key_and_the_next_one_after_a_refusal(world, images, provider, options):  # noqa: F811,E501
    world.start()
    with pytest.raises(ValueError) as unset:
        images.runtime.submit("blue square", options, "user")
    assert unset.value.reason == "credential_not_configured"
    one, two = key("first"), key("second")
    ids = [world.add(provider, value) for value in (one, two)]
    images.fail[one] = 402

    refused = asyncio.run(_accept(images, images.runtime.submit("blue square", options, "user")))
    assert refused["reason"] == "cloud_image_provider_error" and _keys(images.requests) == [one]
    assert world.states(provider) == {ids[0]: "resting", ids[1]: "ready"}

    done = asyncio.run(_accept(images, images.runtime.submit("blue square", options, "user")))
    assert done["status"] == "ok", done
    assert _keys(images.requests) == [one, two]          # one submit for each approval, never a replay


def test_an_approved_image_outlives_a_resting_key_but_not_a_changed_pool(world, images):  # noqa: F811
    world.start()
    one, two = key("first"), key("second")
    ids = [world.add("openai-responses", value) for value in (one, two)]
    waiting = images.runtime.submit("blue square", {}, "user")
    stale = images.runtime.submit("red square", {}, "user")
    key_pools.build("openai-responses").report_failure(one, status=429)        # while the owner decides
    assert asyncio.run(_accept(images, waiting))["status"] == "ok" and _keys(images.requests) == [two]
    world.ok("DELETE", f"/openai-responses/keys/{ids[1]}")
    asyncio.run(_accept(images, stale))
    assert _keys(images.requests) == [two]               # approved for other accounts: nothing is sent


# ── video ────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("provider", ["xai", "deepinfra"])
def test_a_generated_video_uses_an_added_key_and_keeps_one_account_for_the_whole_job(
        world, video, monkeypatch, provider):  # noqa: F811
    from agents.vendor.hermes_compat import video_clock

    monkeypatch.setattr(video_clock, "MAX_SLEEP_SECONDS", 0.01)
    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", provider)
    for name in ("XAI_API_KEY", "DEEPINFRA_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    world.start()
    ask = {"prompt": "waves", "duration": 4, **({"model": "Wan-AI/Wan2.6-T2V"} if provider == "deepinfra" else {})}
    with pytest.raises(ValueError) as unset:
        video.runtime.submit(ask, "user")
    assert unset.value.reason == "credential_not_configured"
    one, two = key("first"), key("second")
    ids = [world.add(provider, value) for value in (one, two)]
    assert video.runtime.status()["providers"][provider]["configured"] is True
    video.state.provider, video.state.bodies, fail = provider, [], {one: 402}
    answer = {"xai": _respond_xai, "deepinfra": _respond_deepinfra}[provider](video.state)
    video.runtime.transport_factory = _network(video.requests, fail, answer)

    refused = asyncio.run(_accept(video, video.runtime.submit(ask, "user")))
    assert refused["status"] == "failed" and _keys(video.requests) == [one]
    assert world.states(provider) == {ids[0]: "resting", ids[1]: "ready"}

    def then_refuse_new_work(request):
        got = answer(request)
        if request.method == "POST":                     # the account is refused elsewhere while the job runs
            key_pools.build(provider).report_failure(two, status=402)
            key_pools.reset(provider, ids[0])
        return got

    video.runtime.transport_factory = _network(video.requests, {}, then_refuse_new_work)
    video.requests.clear()
    done = asyncio.run(_accept(video, video.runtime.submit(ask, "user")))
    assert done["status"] == "ok", done
    assert len(video.requests) > 2 and set(_keys(video.requests)) == {two}


# ── the cloud-LLM plugin ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("provider, body", [
    ("anthropic", {"content": [{"text": "hi"}]}),
    ("gemini", {"candidates": [{"content": {"parts": [{"text": "hi"}]}}]}),
    ("openai-responses", {"choices": [{"message": {"content": "hi"}}]})])
def test_the_cloud_llm_plugin_hands_a_refused_request_to_the_next_key(world, provider, body):  # noqa: F811
    from agents.core.http_client import PluginHTTPClient
    from agents.core.plugins.cloud_llm import CloudLLMPlugin

    world.start()
    plugin = CloudLLMPlugin(key_for=key_pools.ready_key)
    world.wire._body = lambda _request: {"json": body}
    plugin.client = PluginHTTPClient("cloud-llm", resolver=lambda *a, **k: (["93.184.216.34"], None),
                                     transport_factory=lambda _t: httpx.MockTransport(world.wire.answer))
    assert not plugin.available
    one, two = key("first", provider), key("second", provider)
    ids = [world.add(provider, v, **({"acknowledge_training": True} if provider == "gemini" else {})) for v in (one, two)]
    assert plugin.available                              # without a restart
    world.wire.fail = {one: 401}

    async def twice():
        got = [await plugin.generate("hello", agent_id="jarvis") for _ in range(2)]
        await plugin.close()
        return got

    assert asyncio.run(twice()) == ["hi", "hi"] and world.wire.keys == [one, two, two]
    assert world.states(provider) == {ids[0]: "resting", ids[1]: "ready"}


def test_the_hub_builds_the_cloud_llm_plugin_on_the_pools():
    import inspect

    from agents.core.plugin_manager import PluginManager

    assert "key_for=ready_key" in inspect.getsource(PluginManager.build)


# ── the approval judge ───────────────────────────────────────────────────────────


def test_the_approval_judge_uses_an_added_key_and_the_next_one_after_a_refusal(world):  # noqa: F811
    from agents.core.autonomy import approval_judge as aj

    world.patch.setenv(aj.ENV_KEY, "")
    status = aj.JudgeStatus(True, provider="openai-compatible", model="judge-model",
                            base_url="https://api.openai.com/v1", timeout=5.0)
    world.start()
    one, two = key("first"), key("second")
    ids = [world.add("openai-compatible", value) for value in (one, two)]

    async def judge():
        backend = aj._backend_for(status)
        try:
            return await backend.generate("judge-model", "is this safe?")
        finally:
            await backend.aclose()

    world.wire.fail = {one: 403}
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(judge())
    assert world.states("openai-compatible") == {ids[0]: "resting", ids[1]: "ready"}
    assert asyncio.run(judge()) == "hi" and world.wire.keys == [one, two]
    # The key still goes only to the address it belongs to.
    elsewhere = aj.JudgeStatus(True, provider="openai-compatible", model="m", base_url="https://judge.example/v1")
    assert aj._judge_key(elsewhere) == ""


# ── images answered by the conversation's own model ──────────────────────────────


@pytest.mark.parametrize("provider, route", [("anthropic", "claude"), ("gemini", "cloud"),
                                             ("openrouter", "cloud-compatible")])
def test_an_image_question_to_the_chat_model_finds_one_key_however_the_pool_rotates(world, provider, route):  # noqa: F811
    """One request resolves its route several times; a key per read would void its own approval."""
    from agents.core.llm.vision_main import selected_main_config

    if provider == "openrouter":
        world.choose(provider)
    world.start()
    one, two = key("first", provider), key("second", provider)
    for value in (one, two):
        world.add(provider, value, **({"acknowledge_training": True} if provider == "gemini" else {}))
    world.ok("PUT", f"/{provider}/strategy", {"strategy": "round_robin"})

    def resolved():
        return selected_main_config(world.backend(provider), MODELS[provider], route).api_key

    assert [resolved() for _ in range(3)] == [one, one, one]
    world.wire.fail[one] = 402
    for session in ("a", "b"):
        world.ask(provider, session=session)
    assert [resolved() for _ in range(3)] == [two, two, two]


# ── one key, two providers at one host ───────────────────────────────────────────


def test_a_key_removed_from_one_of_openais_two_providers_still_serves_the_other(world):  # noqa: F811
    shared = key("shared")
    world.patch.setenv("OPENAI_API_KEY", shared)
    world.start()

    def plugin_post():
        request = httpx.Request("POST", "https://api.openai.com/v1/images", headers={"Authorization": f"Bearer {shared}"})
        key_pools.refuse_removed_key("cloud-image", request)

    world.ok("DELETE", "/openai-compatible")
    assert key_pools.ready_key("openai-responses") == shared
    plugin_post()
    world.ok("DELETE", "/openai-responses")
    with pytest.raises(key_pools.RemovedKeyRefused):
        plugin_post()


# ── the provider check ───────────────────────────────────────────────────────────


def test_the_provider_check_asks_the_added_keys_and_not_the_removed_ones(world):  # noqa: F811
    from agents.core.llm import provider_probe, provider_report

    gone, added = key("gone"), key("added")
    world.patch.setenv("DASHSCOPE_API_KEY", key("shared-with-a-sibling"))
    world.patch.setenv("DEEPSEEK_API_KEY", gone)
    world.start()
    world.ok("DELETE", "/deepseek")
    world.add("deepseek", added)
    world.add("alibaba", key("mine"))
    provider_probe.reset()
    world.patch.setattr(provider_report, "_asked_elsewhere", lambda *_a: {})

    async def rows(provider):
        from agents.core.llm.providers import get_profile

        return await provider_report._model_rows(get_profile(provider), "deepseek", True)

    world.wire.fail = {added: 401}
    (row,) = asyncio.run(rows("deepseek"))
    assert (row["verdict"], row["key_name"], row["key_count"]) == ("auth_failed", "", 1)
    assert "nerva auth" in row["action"]
    asked = asyncio.run(rows("alibaba"))
    assert [r["verdict"] for r in asked][0] == "not_checkable" and len(asked) == 2
    assert added in world.wire.keys and key("mine") in world.wire.keys
    assert gone not in world.wire.keys and key("shared-with-a-sibling") not in world.wire.keys
    # A refused model list says nothing about messages (a key can be limited on purpose).
    assert world.pool("deepseek")["healthy"] == 1
    provider_probe.reset()
    assert json.dumps(asked).count("synthetic") == 0
