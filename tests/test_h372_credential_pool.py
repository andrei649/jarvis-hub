"""H372 — approved keys for any model provider, kept by the hub, failing over between accounts.

Before: several keys existed for Claude and Gemini only, from one environment line, and could
be neither added nor taken away while the hub ran. Now the owner adds and removes keys for any
provider that takes one, through the route, the command line or the HUD: encrypted at rest,
mediated by the kernel, in the audit chain and never shown again; a refused key hands the
request to the next account; and a removed key stays gone whichever place still names it.
"""
from __future__ import annotations

import asyncio
import json
import threading

import httpx
import pytest

from agents.core import integration_keys, managed_scope
from agents.core.llm import key_pools
from tests.key_pool_world import ADAPTERS, ADMIN, MODELS, key, world  # noqa: F401
from tests.test_composer_vision import PICTURE

VARS = {p.id: p.auth_env for p in key_pools.pooled_profiles()}
CONSENT = {"acknowledge_training": True}


def _pooled(world, provider, *names):  # noqa: F811
    """Keys the owner added while the hub runs, for the selected provider."""
    chosen = world.settings.get("compatible_provider")
    if provider not in ("anthropic", "gemini"):
        world.choose(provider)
    if world.orch is None or world.settings.get("compatible_provider") != chosen:
        world.start()
    keys = [key(name, provider) for name in names]
    ids = [world.add(provider, value, **(CONSENT if provider == "gemini" else {})) for value in keys]
    return keys, ids


# ── any provider, kept safely ────────────────────────────────────────────────────


def test_a_key_can_be_added_for_every_provider_and_is_only_ever_stored_encrypted(world):  # noqa: F811
    from agents.core.llm.providers import provider_catalog

    world.start()
    added = {}
    for profile in key_pools.pooled_profiles():
        value = key(profile.id.replace(".", "-"), profile.id)
        body = {"value": value, "label": "work", **(CONSENT if profile.id == "gemini" else {})}
        got = world.call("POST", f"/{profile.id}/keys", body)
        assert got.status_code == 200 and value not in got.text, (profile.id, got.text)
        added[profile.id] = value
        assert key_pools.build(profile.id).current_key() == value
    assert len(added) > 25
    pools = world.ok("GET", "")["pools"]
    for provider in added:
        (row,) = pools[provider]["profiles"]
        assert (row["source"], row["label"], row["state"]) == ("added", "work", "ready")
    marked = {row["id"]: row["auth"]["configured"] for row in provider_catalog()}
    assert all(marked[provider] for provider in added)
    disk, shown = world.on_disk(), world.call("GET").text
    for value in added.values():
        assert value not in disk and value not in shown


def test_a_refused_account_hands_the_same_request_to_the_next_one(world):  # noqa: F811
    for provider in ADAPTERS:
        world.wire.sent.clear()
        world.wire.fail.clear()
        (one, two), ids = _pooled(world, provider, "first", "second")
        for how, status in (("generate", 402), ("tool_turn", 401), ("stream", 429), ("stream", 402)):
            world.wire.sent.clear()
            world.wire.fail = {one: status}
            assert world.ask(provider, how=how) == "hi", (how, status)
            assert world.wire.keys == [one, two], (how, status)
            refused, answered = world.wire.sent
            assert refused.content == answered.content and refused.url == answered.url
            assert world.states(provider) == {ids[0]: "resting", ids[1]: "ready"}
            world.wire.sent.clear()
            assert world.ask(provider, how=how) == "hi" and world.wire.keys == [two]
            world.wire.fail = {}
            world.ok("POST", f"/{provider}/reset", {"key_id": ids[0]})


def test_every_change_reaches_the_running_provider_and_says_whether_it_did(world):  # noqa: F811
    """Through the router that answers messages, not only the stored list."""
    for provider in ADAPTERS:
        world.wire.sent.clear()
        world.wire.fail.clear()
        if provider not in ("anthropic", "gemini"):
            world.choose(provider)
        world.start()
        assert world.backend(provider) is None
        consent = CONSENT if provider == "gemini" else {}
        one, two = key("first", provider), key("second", provider)

        added = world.ok("POST", f"/{provider}/keys", {"value": one, **consent})
        assert added["applied"] == "now" and added["pool"]["in_use"]
        assert world.ask(provider) == "hi" and world.wire.keys == [one]
        second = world.add(provider, two, **consent)
        assert world.pool(provider)["size"] == 2
        world.wire.fail[one] = 402
        assert world.ask(provider) == "hi" and world.wire.keys == [one, one, two]

        removed = world.ok("DELETE", f"/{provider}/keys/{added['key_id']}")
        assert removed["applied"] == "now"
        assert [row["key_id"] for row in removed["pool"]["profiles"]] == [second]
        world.wire.sent.clear()
        assert world.ask(provider) == "hi" and world.wire.keys == [two]

        code, out, _err = world.cli("logout", provider)
        assert code == 0 and "1 key(s) removed" in out and "no key; 2 removed" in out
        assert world.backend(provider) is None


def test_a_change_the_router_does_not_take_is_not_reported_as_taken(world):  # noqa: F811
    world.choose("openrouter")
    world.start()
    idle = world.ok("POST", "/deepseek/keys", {"value": key("idle")})
    assert idle["applied"] == "when used" and not idle["pool"]["in_use"]
    code, out, _err = world.cli("add", "deepseek", typed=key("idle-two") + "\n")
    assert code == 0 and "no model of this provider answers now" in out

    async def broken():
        raise RuntimeError("the local probe crashed")

    world.patch.setattr(world.orch.llm_router, "detect", broken)
    assert world.ok("POST", "/openrouter/keys", {"value": key("late")})["applied"] == "restart"
    code, out, _err = world.cli("add", "openrouter", typed=key("later") + "\n")
    assert code == 0 and "restart the hub" in out


def test_a_key_saved_in_integrations_reaches_the_other_provider_that_reads_it(world):  # noqa: F811
    """OpenAI's two providers read one variable; the catalog lists only one of them."""
    world.choose("openai-compatible")
    world.start()
    url = "/api/admin/integrations/model.openai-responses/key"
    assert world.http.put(url, json={"value": key("shared")}, headers=ADMIN).status_code == 200
    assert world.ask("openai-compatible") == "hi" and world.wire.keys == [key("shared")]


@pytest.mark.parametrize("kind, status, reason", [("billing_error", 402, "billing"),
                                                  ("rate_limit_error", 429, "rate_limit")])
def test_a_refusal_inside_a_claude_stream_also_moves_on_before_any_text(world, kind, status, reason):  # noqa: F811
    (one, two), ids = _pooled(world, "anthropic", "first", "second")
    world.wire.fail[one] = {"type": "error", "error": {"type": kind, "message": "x"}}
    assert world.ask("anthropic", how="stream") == "hi" and world.wire.keys == [one, two]
    row = next(r for r in world.pool("anthropic")["profiles"] if r["key_id"] == ids[0])
    assert (row["state"], row["reason"], row["last_status"]) == ("resting", reason, status)


@pytest.mark.parametrize("use", ["fallback list", "background task"])
def test_a_provider_that_is_not_the_selected_one_uses_its_whole_pool(world, use):  # noqa: F811
    """The ordered fallback list (H374) and the background routes (H379) build their own adapters."""
    from agents.core.llm.auxiliary_routes import RouteHeld, provider_choices, route_backend
    from agents.core.llm.local_fallback import _cloud_adapter

    world.choose("openrouter")
    world.start()
    router = world.orch.llm_router

    def background(provider):
        try:
            return route_backend(router, provider, MODELS[provider])
        except RouteHeld:
            return None

    built = background if use == "background task" else (
        lambda provider: _cloud_adapter(router, provider, MODELS[provider])[0])
    world.patch.setattr(world, "backend", built)
    for provider in ("deepseek", "deepinfra", "xai", "openai-responses", "openai-compatible"):
        world.wire.sent.clear()
        assert world.backend(provider) is None, provider
        one, two = key("first"), key("second")
        ids = [world.add(provider, value) for value in (one, two)]
        world.wire.fail = {one: 402}
        assert world.ask(provider) == "hi" and world.wire.keys == [one, two], provider
        assert next(row for row in provider_choices() if row["id"] == provider)["configured"]
        assert world.states(provider) == {ids[0]: "resting", ids[1]: "ready"}, provider
        assert world.ok("DELETE", f"/{provider}/keys/{ids[1]}")["applied"] == "now"
        world.wire.sent.clear()
        world.ask(provider)
        assert world.wire.keys == [one], provider
        world.ok("DELETE", f"/{provider}")
        assert world.backend(provider) is None, provider


@pytest.mark.parametrize("provider", ["openrouter", "deepinfra", "openai-responses", "xai", "deepseek"])
def test_an_outage_or_a_bad_request_never_reaches_a_second_account(world, provider):  # noqa: F811
    (one, _two), _ids = _pooled(world, provider, "first", "second")
    for trouble in (500, 400, httpx.ReadTimeout, httpx.ConnectError):
        world.wire.sent.clear()
        world.wire.fail = {one: trouble}
        world.ask(provider)
        assert set(world.wire.keys) == {one}, trouble
        assert world.pool(provider)["healthy"] == 2, trouble


def test_when_every_account_refuses_each_is_asked_once(world):  # noqa: F811
    keys, _ids = _pooled(world, "openrouter", "first", "second", "third")
    world.wire.fail = dict.fromkeys(keys, 401)
    answer = world.ask("openrouter")
    assert world.wire.keys == keys and world.pool("openrouter")["exhausted"]
    assert not any(value in str(answer) for value in keys)


def test_a_tool_loop_with_encrypted_reasoning_stays_on_the_account_that_wrote_it(world):  # noqa: F811
    from agents.core.agent_runtime import AgentToolRuntime
    from agents.core.tool_rpc import ToolRPCServer
    from tests.test_xai_responses import call, completed

    (one, two), _ids = _pooled(world, "xai", "first", "second")
    server = ToolRPCServer()

    async def echo(args):
        return {"echo": args["value"]}

    server.register_tool("echo", echo, gated=False, input_schema={
        "type": "object", "properties": {"value": {"type": "string"}}})
    rounds = []

    def body(_request):
        rounds.append(1)
        if len(rounds) == 1:
            world.wire.fail[one] = 402                   # the account runs out between the rounds
            return {"json": completed("", calls=[call()], reasoning=True)}
        return {"json": completed()}

    world.wire._body = body
    asyncio.run(AgentToolRuntime(server, enabled=lambda: True).run(
        agent_id="trusted-athena", backend=world.backend("xai"), model=MODELS["xai"], prompt="echo hi"))
    assert world.wire.keys == [one, one]                 # its reasoning is not sent to another account
    assert world.ask("xai") == "done" and world.wire.keys[-1] == two


# ── a removed key stays gone ─────────────────────────────────────────────────────


@pytest.mark.parametrize("place", ["one variable", "several variable", "integrations", "added"])
@pytest.mark.parametrize("provider", ["gemini", "openrouter"])
def test_a_removed_key_stays_gone_from_every_place_that_supplies_it(world, provider, place):  # noqa: F811
    gone, kept = key("gone", provider), key("kept", provider)
    if provider == "openrouter":
        world.choose(provider)
    if place == "one variable":
        world.patch.setenv(VARS[provider], gone)
    elif place == "several variable":
        world.patch.setenv(f"{VARS[provider]}S", f"{gone},{kept}")
    elif place == "integrations":
        integration_keys.set_key(VARS[provider], gone, owner=f"model.{provider}")
    world.start()
    if place == "added":
        world.add(provider, gone, **(CONSENT if provider == "gemini" else {}))
    if place != "several variable":
        world.add(provider, kept, **(CONSENT if provider == "gemini" else {}))
    kid = key_pools.key_id(provider, gone)
    assert kid in world.states(provider)

    removed = world.ok("DELETE", f"/{provider}/keys/{kid}")
    still = {"one variable": "environment", "several variable": "environment", "integrations": "integrations"}
    assert removed["removed"] == [{"key_id": kid, "still_in": still.get(place, "")}]

    for _ in range(2):                                   # now, and after a restart
        assert kid not in world.states(provider) and world.pool(provider)["size"] == 1
        world.wire.sent.clear()
        assert world.ask(provider) == "hi"
        assert world.wire.keys == [kept]
        world.start()
    # The store names the key by a one-way digest only; a value the owner keeps elsewhere is never copied in.
    if place in ("one variable", "several variable"):
        from agents.core.secrets import SecretStore

        values = [SecretStore(path=world.store_file).get(n) for n in json.loads(world.store_file.read_text("utf-8"))]
        assert not any(gone in (v or "") for v in values)


def test_removing_the_last_key_leaves_the_provider_off_and_its_other_names_unread(world):  # noqa: F811
    world.patch.setenv("GEMINI_API_KEY", key("only", "gemini"))
    world.start()
    assert world.orch.llm_router._gemini_backend is not None
    world.ok("DELETE", "/gemini")
    router = world.orch.llm_router
    assert router._gemini_backend is None and router.gemini_api_key == ""
    world.start()
    assert world.orch.llm_router._gemini_backend is None


def test_a_role_that_still_holds_a_removed_key_cannot_send_it(world):  # noqa: F811
    from agents.core.llm.egress import llm_async_client

    (value,), (kid,) = _pooled(world, "openrouter", "gone")
    held = world.backend("openrouter")
    world.ok("DELETE", f"/openrouter/keys/{kid}")

    async def late(backend, host):
        async with llm_async_client(backend) as client:
            return await client.post(f"https://{host}/api/v1/chat/completions", json={"model": "m"},
                                     headers={"Authorization": f"Bearer {value}"})

    for backend in ("openrouter", "vision"):             # by its name, and by the host it goes to
        with pytest.raises(key_pools.RemovedKeyRefused) as refused:
            asyncio.run(late(backend, "openrouter.ai"))
        assert value not in str(refused.value)
    assert world.wire.sent == []

    # A plugin (cloud images, the cloud-LLM fallback) sends by itself, to a pinned address.
    from agents.core.http_client import PluginHTTPClient

    async def plugin(host):
        client = PluginHTTPClient(
            "a-plugin", resolver=lambda *_a, **_k: (["93.184.216.34"], None),
            transport_factory=lambda _target: httpx.MockTransport(world.wire.answer))
        try:
            return await client.post(f"https://{host}/v1/messages", json={}, headers={"x-api-key": value})
        finally:
            await client.close()

    for provider, host in (("openrouter", "openrouter.ai"), ("anthropic", "api.anthropic.com"),
                           ("gemini", "generativelanguage.googleapis.com")):
        world.patch.setenv(f"{provider.upper()}_API_KEY", value)
        world.ok("DELETE", f"/{provider}")
        with pytest.raises(key_pools.RemovedKeyRefused):
            asyncio.run(plugin(host))
    assert world.wire.sent == []
    assert asyncio.run(plugin("api.example.com")).status_code == 200
    world.wire.sent.clear()
    # Another service the owner uses the same value for is not this provider.
    assert asyncio.run(late("vision", "api.example.com")).status_code == 200
    assert held is not world.backend("openrouter")


def test_images_use_the_pool_and_move_past_a_key_that_rests(world):  # noqa: F811
    from agents.core.llm import quota
    from agents.core.llm.vlm import VLMNotConfigured, resolve_vlm_config

    world.patch.setenv("JARVIS_ROLE_VISION_MODEL", "acme/looks-at-images")
    world.patch.setenv("JARVIS_ROLE_VISION_KEY", "")
    world.patch.setenv("JARVIS_ROLE_VISION_BASE_URL", "")
    for provider in ("openrouter", "deepinfra"):
        world.patch.setenv("JARVIS_ROLE_VISION_PROVIDER", provider)
        with pytest.raises(VLMNotConfigured):
            resolve_vlm_config()
        (first, second), (kid, _other) = _pooled(world, provider, "eye-one", "eye-two")
        assert resolve_vlm_config().api_key == first
        quota.get_store().block(provider, key_pools._prints(first)[1], 600, 429, model="acme/looks-at-images")
        assert resolve_vlm_config().api_key == second
        world.ok("POST", f"/{provider}/reset", {})
        assert resolve_vlm_config().api_key == first
        world.ok("DELETE", f"/{provider}/keys/{kid}")
        assert resolve_vlm_config().api_key == second
        world.ok("DELETE", f"/{provider}")
        world.patch.setenv(f"{provider.upper()}_API_KEY", first)      # still named there, still removed
        with pytest.raises(VLMNotConfigured):
            resolve_vlm_config()


@pytest.mark.parametrize("provider, status", [("openrouter", 401), ("openrouter", 429), ("deepinfra", 402),
                                              ("deepinfra", 403)])
def test_an_image_question_moves_past_a_key_the_provider_refused_for_an_image(world, provider, status):  # noqa: F811
    from types import SimpleNamespace

    from agents.core.llm.vision_policy import composer_request_scope
    from agents.core.llm.vlm import VLMBackend, resolve_vlm_config

    world.patch.setenv("JARVIS_ROLE_VISION_MODEL", "acme/looks-at-images")
    world.patch.setenv("JARVIS_ROLE_VISION_KEY", "")
    world.patch.setenv("JARVIS_ROLE_VISION_BASE_URL", "")
    world.patch.setenv("JARVIS_ROLE_VISION_PROVIDER", provider)
    (one, two), ids = _pooled(world, provider, "eye-one", "eye-two")

    async def ask():
        config = resolve_vlm_config()
        backend = VLMBackend(base_url=config.base_url, api_key=config.api_key, provider_id=provider, composer_auth=True)
        try:
            with composer_request_scope(config, backend, resolve_config=resolve_vlm_config, remote_ack=True,
                                        principal=SimpleNamespace(channel="web")):
                return await backend.generate_vision_checked(config.model, "what is this?",
                                                             [PICTURE])
        finally:
            await backend.aclose()

    world.wire.fail[one] = status
    with pytest.raises(httpx.HTTPStatusError) as refused:       # its own answer, not "the route changed"
        asyncio.run(ask())
    assert refused.value.response.status_code == status
    row = next(r for r in world.pool(provider)["profiles"] if r["key_id"] == ids[0])
    assert (row["state"], row["last_status"]) == ("resting", status)
    assert asyncio.run(ask()) == "hi" and world.wire.keys == [one, two]
    assert world.ask(provider) == "hi" and world.wire.keys == [one, two, two]      # messages leave it alone too
    world.wire.fail.clear()
    world.ok("DELETE", f"/{provider}/keys/{ids[1]}")
    world.wire.sent.clear()
    if status != 429:                                          # (a 429 is held: nothing may be sent)
        assert asyncio.run(ask()) == "hi"                      # the only key left, and it works again
        assert world.pool(provider)["healthy"] == 1


def test_only_the_owner_brings_a_removed_key_back(world):  # noqa: F811
    value = key("again")
    world.patch.setenv("OPENROUTER_API_KEY", value)
    world.start()
    world.ok("DELETE", "/openrouter")
    assert world.ok("POST", "/openrouter/keys", {"value": value})["added"] is True
    (row,) = world.pool("openrouter")["profiles"]
    assert row["source"] == "environment"                # its own place still supplies it: no copy is made
    assert not any(n.startswith(key_pools.KEY_PREFIX) for n in json.loads(world.store_file.read_text("utf-8")))
    world.patch.delenv("OPENROUTER_API_KEY")

    # Saving it in Integrations is the same decision.
    url = "/api/admin/integrations/model.openrouter/key"
    assert world.http.put(url, json={"value": value}, headers=ADMIN).status_code == 200
    world.ok("DELETE", "/openrouter")
    assert world.pool("openrouter")["size"] == 0
    assert world.http.put(url, json={"value": value}, headers=ADMIN).status_code == 200
    assert world.pool("openrouter")["size"] == 1


def test_a_damaged_record_turns_the_provider_off_instead_of_bringing_keys_back(world):  # noqa: F811
    value = key("gone")
    world.patch.setenv("OPENROUTER_API_KEY", value)
    world.choose("openrouter")
    world.start()
    world.ok("DELETE", "/openrouter")
    intact = world.store_file.read_bytes()
    rows = json.loads(intact)
    rows[f"{key_pools.META_PREFIX}openrouter"] = "not-a-record"
    for damage in (json.dumps(rows).encode(), b"{ half a file", b"[]"):
        world.store_file.write_bytes(damage)
        world.start()
        assert world.orch.llm_router._compatible_backend is None
        pool = world.pool("openrouter")
        assert pool["size"] == 0 and "cannot be read" in pool["error"]
        for method, path, body in (("POST", "/openrouter/keys", {"value": key("new")}), ("DELETE", "/openrouter", None),
                                   ("PUT", "/openrouter/strategy", {"strategy": "random"})):
            got = world.call(method, path, body)
            assert (got.status_code, got.json()["error"]) == (503, "pool_unreadable"), got.text
        assert world.store_file.read_bytes() == damage   # nothing was written over it
        with pytest.raises(key_pools.RemovedKeyRefused):
            key_pools.refuse_removed_key("vision", httpx.Request(
                "POST", "https://openrouter.ai/api/v1/chat/completions", headers={"Authorization": f"Bearer {value}"}))
        code, out, _err = world.cli("list")
        assert code == 0 and "cannot be read" in out
    world.store_file.write_bytes(intact)
    world.start()
    assert world.pool("openrouter")["error"] == "" and world.pool("openrouter")["removed"] == 1


def test_a_record_the_hub_may_not_read_turns_every_provider_off(world):  # noqa: F811
    """Not "nothing was removed": the folder's permissions changed, a disk went away."""
    from pathlib import Path

    from agents.core.llm.key_pools import RemovedKeyRefused, pool_for, refuse_removed_key

    value = key("gone")
    world.patch.setenv("OPENROUTER_API_KEY", value)
    world.start()
    world.ok("DELETE", "/openrouter")

    def blocked(real):
        def call(self, *args, **kwargs):
            if world.store_file.parent in (self, *self.parents):
                raise PermissionError(13, "Permission denied")
            return real(self, *args, **kwargs)
        return call

    for name in ("stat", "open", "read_text", "read_bytes", "mkdir"):
        world.patch.setattr(Path, name, blocked(getattr(Path, name)))
    assert pool_for("openrouter").size == 0
    for provider, host in (("openrouter", "openrouter.ai"), ("anthropic", "api.anthropic.com")):
        with pytest.raises(RemovedKeyRefused):
            refuse_removed_key(provider, httpx.Request("POST", f"https://{host}/x", headers={"x-api-key": value}))
    pool = world.pool("openrouter")
    assert pool["size"] == 0 and "cannot be read" in pool["error"]


def test_a_passphrase_is_stretched_once_not_at_each_read(world):  # noqa: F811
    from agents.core import secrets

    real, calls = secrets._derive_key, []
    world.patch.setattr(secrets, "_derive_key", lambda *a: calls.append(1) or real(*a))
    world.patch.setenv("JARVIS_SECRET_KEY", "a passphrase of the owner")
    for provider in ("deepseek", "openrouter", "xai"):
        key_pools.add(provider, key("one"))
    assert all(key_pools.configured()[p] for p in ("deepseek", "openrouter", "xai"))
    assert len(calls) == 1
    # Another passphrase is not answered from the store opened with the first one.
    world.patch.setenv("JARVIS_SECRET_KEY", "another passphrase")
    assert not key_pools.configured()["deepseek"] and len(calls) == 2


# ── a privileged, recorded change ────────────────────────────────────────────────


def _changes(provider="openrouter", kid="0123456789"):
    return (("POST", f"/{provider}/keys", {"value": key("wanted")}), ("DELETE", f"/{provider}/keys/{kid}", None),
            ("DELETE", f"/{provider}", None), ("POST", f"/{provider}/reset", {}),
            ("PUT", f"/{provider}/strategy", {"strategy": "random"}))


def test_a_stopped_kernel_refuses_every_change_before_it_happens(world):  # noqa: F811
    _keys, (kid,) = _pooled(world, "openrouter", "first")
    before = world.store_file.read_bytes()
    world.orch.kill_switch.engage("global")
    for method, path, body in _changes(kid=kid):
        got = world.call(method, path, body)
        assert (got.status_code, got.json()["error"]) == (403, "kernel_denied"), got.text
    assert world.store_file.read_bytes() == before and world.pool("openrouter")["size"] == 1
    assert world.cli("logout", "openrouter")[0] != 0


def test_each_change_is_in_the_audit_chain_without_the_key(world):  # noqa: F811
    (value,), (kid,) = _pooled(world, "openrouter", "first")
    world.ok("POST", "/openrouter/reset", {})
    world.ok("PUT", "/openrouter/strategy", {"strategy": "random"})
    world.ok("DELETE", f"/openrouter/keys/{kid}")
    world.ok("DELETE", "/openrouter")
    events = world.orch.audit.query(limit=50)
    assert {"key_pool_add", "key_pool_reset", "key_pool_strategy", "key_pool_remove",
            "key_pool_logout"} <= {e.action_taken for e in events}
    assert any(kid in e.content_preview for e in events if e.action_taken == "key_pool_remove")
    assert not any(value in e.content_preview or value[:12] in e.content_preview for e in events)
    assert world.orch.audit.verify_chain()[0] is True


def test_without_an_audit_log_no_change_is_made(world):  # noqa: F811
    _pooled(world, "openrouter", "first")
    before = world.store_file.read_bytes()

    def broken(_event):
        raise OSError("disk full")

    world.patch.setattr(world.orch.audit, "log", broken)
    for method, path, body in _changes(kid=key_pools.key_id("openrouter", key("first"))):
        got = world.call(method, path, body)
        assert (got.status_code, got.json()["error"]) == (503, "audit_unavailable"), got.text
    assert world.store_file.read_bytes() == before


def test_a_malformed_key_is_refused_without_being_repeated(world):  # noqa: F811
    world.start()
    for value in ("", "short", "two words in one key", "tab\tin-the-key-value", "k" * 5000,
                  "clé-non-ascii-0123456789", "line-one-0123\nline-two-0123", 12345678901, None):
        got = world.call("POST", "/openrouter/keys", {"value": value})
        assert got.status_code == 422, value
        assert not value or str(value) not in got.text
    assert world.pool("openrouter")["size"] == 0


def test_hostile_requests_change_nothing_and_echo_nothing(world):  # noqa: F811
    world.start()
    value = key("wanted")
    assert world.call("POST", "/openrouter/keys", {"value": value, "label": f"my {value}"}).status_code == 422
    assert world.call("POST", "/openrouter/keys", {"value": value, "label": "x" * 65}).status_code == 422
    extra = world.call("POST", "/openrouter/keys", {"value": value, "surprise": True})
    assert extra.status_code == 422 and value not in extra.text
    unknown = world.call("POST", "/no-such-provider/keys", {"value": value})
    assert (unknown.status_code, unknown.json()["error"]) == (404, "unknown_provider")
    for local in ("ollama", "lm-studio", "chatgpt-plan", "nous"):       # nothing here takes an API key
        assert world.call("POST", f"/{local}/keys", {"value": value}).status_code == 404
    assert world.call("DELETE", "/openrouter/keys/0123456789").status_code == 404
    assert world.call("DELETE", "/openrouter/keys/..%2F..%2Fx").status_code in (404, 405, 422)
    for headers in ({**ADMIN, "Sec-Fetch-Site": "cross-site"}, {**ADMIN, "Content-Type": "text/plain"}):
        got = world.http.post("/api/llm/auth-profiles/openrouter/keys", content=json.dumps({"value": value}),
                              headers=headers)
        assert got.status_code in (403, 415)
    assert not world.store_file.exists() or value not in world.on_disk()
    assert world.pool("openrouter")["size"] == 0


def test_a_gemini_key_waits_for_the_data_policy_consent_and_records_it(world):  # noqa: F811
    world.start()
    value = key("first", "gemini")
    asked = world.call("POST", "/gemini/keys", {"value": value})
    assert (asked.status_code, asked.json()["error"]) == (409, "selection_guard") and value not in asked.text
    assert world.pool("gemini")["size"] == 0
    code, _out, err = world.cli("add", "gemini", typed=value + "\n")
    assert code != 0 and "--acknowledge-training" in err and value not in err
    code, out, _err = world.cli("add", "gemini", "--acknowledge-training", typed=value + "\n")
    assert code == 0 and "key added" in out
    assert "model_training_consent" in {e.action_taken for e in world.orch.audit.query(limit=20)}


def test_keys_added_at_the_same_moment_are_all_kept(world):  # noqa: F811
    world.start()
    names, problems = [f"n{i}" for i in range(12)], []

    def one(name):
        try:
            key_pools.add("deepseek", key(name))
        except Exception as exc:  # noqa: BLE001 — reported by the assertion below
            problems.append(exc)

    threads = [threading.Thread(target=one, args=(n,)) for n in names]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert problems == [] and world.pool("deepseek")["size"] == 12
    assert world.ok("POST", "/deepseek/keys", {"value": key("n3")})["added"] is False
    assert world.pool("deepseek")["size"] == 12


def test_a_pool_has_a_size_limit(world):  # noqa: F811
    world.start()
    world.patch.setattr(key_pools, "MAX_KEYS", 2)
    world.add("deepseek", key("a"))
    world.add("deepseek", key("b"))
    full = world.call("POST", "/deepseek/keys", {"value": key("c")})
    assert (full.status_code, full.json()["error"]) == (409, "pool_full")


def test_a_provider_the_administrator_pinned_keeps_its_account(world, tmp_path):  # noqa: F811
    directory = tmp_path / "etc-nerva"
    directory.mkdir()
    world.patch.delenv("JARVIS_MANAGED_DIR", raising=False)
    world.patch.setenv("NERVA_MANAGED_DIR", str(directory))
    world.patch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)
    (directory / ".env").write_text(f"OPENROUTER_API_KEY={key('admin')}\n", encoding="utf-8")
    managed_scope.invalidate()
    try:
        world.patch.setenv("OPENROUTER_API_KEY", key("admin"))
        world.start()
        (row,) = world.pool("openrouter")["profiles"]
        assert row["source"] == "administrator"
        for method, path, body in (("POST", "/openrouter/keys", {"value": key("mine")}),
                                   ("DELETE", f"/openrouter/keys/{row['key_id']}", None),
                                   ("DELETE", "/openrouter", None)):
            got = world.call(method, path, body)
            assert (got.status_code, got.json()["error"]) == (409, "managed"), got.text
        assert world.pool("openrouter")["size"] == 1
    finally:
        managed_scope.invalidate()


# ── the command line ─────────────────────────────────────────────────────────────


def test_the_command_line_adds_and_removes_a_key_it_never_prints(world):  # noqa: F811
    world.choose("openrouter")
    world.start()
    value = key("typed")
    code, out, err = world.cli("add", "openrouter", "--label", "home", typed=value + "\n")
    kid = key_pools.key_id("openrouter", value)
    assert code == 0 and "key added" in out and kid in out and "home" in out
    assert world.ask("openrouter") == "hi" and world.wire.keys == [value]       # in use without a restart
    code, removed, err2 = world.cli("remove", "openrouter", kid)
    assert code == 0 and "key removed" in removed and "no key; 1 removed" in removed
    assert not any(value in text or value[:8] in text for text in (out, err, removed, err2))
    assert world.cli("remove", "openrouter", kid)[0] != 0                       # there is none any more
    assert world.cli("add", "openrouter", typed="\n")[0] != 0
    # A key is never accepted as an argument, and never sent in clear text to another machine.
    assert world.cli("add", "openrouter", value)[0] != 0
    code, _out, err = world.cli("add", "openrouter", typed=value + "\n",
                                environ={"NERVA_HUB_URL": "http://hub.example.net:8080"})
    assert code != 0 and "https" in err
    assert world.pool("openrouter")["size"] == 0
