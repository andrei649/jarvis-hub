"""H496 — a guest runs on a key of its own, and on nobody else's.

The owner enters one guest's key for one integration on the admin route; from then on that guest's
turns use that account. Two guests with different keys, the owner and a guest with none share one
hub, one router, one adapter and one search plugin at the same time, and each request must carry the
key of the turn that sent it. Real: the web app and its guards, the router's adapters with every
client hook, the orchestrator, the encrypted store, the audit log and the cost ledger. Fake: the
network, which records what it is sent.
"""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import contextmanager

import httpx
import pytest

from agents.core import cost_tracker
from agents.core.commands import Principal
from agents.core.llm import key_pools
from agents.core.llm.auth_rotation import AuthProfilePool
from agents.core.llm.data_handling import DataHandlingRefused
from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
from agents.core.security import credential_scope as cs
from agents.core.security import guest_credentials as vault
from agents.core.security.audit import AuditLogger
from tests import test_h374_provider_chain as chain
from tests.key_pool_world import ADAPTERS, ADMIN, MODELS, key, world  # noqa: F401
from tests.test_hermes_adopt_lane import Egress

hub, booted = chain.hub, chain.booted
ROUTE = "/api/security/guest-credentials"
OWNER = Principal(channel="telegram", sender="1", admin=True)
SEVEN = Principal(channel="telegram", sender="7", admin=False)
EIGHT = Principal(channel="telegram", sender="8", admin=False)
NINE = Principal(channel="telegram", sender="9", admin=False)
DISCORD_SEVEN = Principal(channel="discord", sender="7", admin=False)
HUD_GUEST = Principal(channel="web", sender=None, admin=False)
NOBODY = Principal()
RECORD, REPORT = cost_tracker.record, cost_tracker.daily_report
SEARCH_KEYS = ("TAVILY_API_KEY", "EXA_API_KEY", "BRAVE_SEARCH_API_KEY", "PARALLEL_API_KEY")


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    cs.set_ledger_path_for_tests(tmp_path / "credential_shares.json")
    for name in (*SEARCH_KEYS, "JARVIS_WEB_BACKEND", "JARVIS_WEB_PROVIDER_TIER", "JARVIS_WEB_RESCUE",
                 "ELEVENLABS_API_KEY", "FISH_AUDIO_API_KEY"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    yield
    cs.set_ledger_path_for_tests(None)


@contextmanager
def turn_of(principal):
    token = bind_turn_principal(principal)
    try:
        yield
    finally:
        reset_turn_principal(token)


def consent(provider):
    return {"acknowledge_training": True} if provider == "gemini" else {}


def give(world, integration, guest, value):  # noqa: F811
    got = world.http.put(ROUTE, headers=ADMIN, json={
        "integration": integration, "guest": guest, "value": value, **consent(integration.split(":")[1])})
    assert got.status_code == 200, got.text
    assert value not in got.text
    return got.json()


def take(world, integration, guest):  # noqa: F811
    got = world.http.request("DELETE", ROUTE, params={"integration": integration, "guest": guest}, headers=ADMIN)
    assert got.status_code == 200, got.text
    return got.json()


async def call(world, provider, principal, how="generate"):  # noqa: F811
    """One model call of a turn, as the agent makes it: the routing check, then the adapter."""
    from agents.core.llm.provider_replay import replay_scope
    from agents.core.llm.request_context import session_scope

    backend, model = world.backend(provider), MODELS[provider]
    route = "claude" if provider == "anthropic" else "cloud"
    with turn_of(principal), session_scope(f"chat-{principal.sender}"), replay_scope():
        world.orch.llm_router.check_data_handling(backend, model, route)
        await asyncio.sleep(0)              # the turns of the test interleave here
        if how == "stream":
            return await backend.generate_stream(model, f"from {principal.sender}", on_token=lambda _t: None)
        return await backend.generate(model, f"from {principal.sender}")


def sent(world):  # noqa: F811
    """``{who wrote the prompt: the keys it was sent with}``."""
    from tests.key_pool_world import key_of

    out: dict[str, set] = {}
    for request in world.wire.sent:
        body = request.content.decode()
        for who in ("1", "7", "8", "9"):
            if f"from {who}" in body:
                out.setdefault(who, set()).add(key_of(request))
    return out


# ── model providers ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("provider", ADAPTERS)
def test_two_guests_with_their_own_provider_key_each_send_only_their_own(world, provider):  # noqa: F811
    world.choose(provider) if provider not in ("anthropic", "gemini") else None
    world.start()
    owners, a, b = key("owner", provider), key("guest-a", provider), key("guest-b", provider)
    world.add(provider, owners, **consent(provider))
    give(world, f"provider:{provider}", "telegram:7", a)
    give(world, f"provider:{provider}", "telegram:8", b)
    how = "stream" if hasattr(world.backend(provider), "generate_stream") else "generate"

    async def all_at_once():
        return await asyncio.gather(
            *[call(world, provider, who, mode) for mode in ("generate", how) for who in (OWNER, SEVEN, EIGHT)],
            call(world, provider, NINE), return_exceptions=True)

    *answers, refused = asyncio.run(all_at_once())
    assert answers == ["hi"] * 6
    assert isinstance(refused, DataHandlingRefused) and "credential_not_shared" in str(refused)
    assert sent(world) == {"1": {owners}, "7": {a}, "8": {b}}
    # The owner's pool holds, and counted, the owner's two calls only.
    assert [(p.api_key, p.uses) for p in key_pools.live_pools()[provider]._profiles] == [(owners, 2)]


@pytest.mark.parametrize("provider", ["anthropic", "gemini", "openrouter"])
def test_a_refused_guest_key_is_never_replaced_by_the_owners(world, provider):  # noqa: F811
    world.choose(provider) if provider == "openrouter" else None
    world.start()
    owners = [key("owner", provider), key("second", provider)]
    ids = [world.add(provider, one, **consent(provider)) for one in owners]
    a = key("guest-a", provider)
    give(world, f"provider:{provider}", "telegram:7", a)
    cs.share(cs.KIND_PROVIDER, provider, guest="telegram:7")       # even when the owner's is shared
    for status in (401, 402, 429):
        world.wire.sent.clear()
        world.wire.fail[a] = status
        asyncio.run(call(world, provider, SEVEN))
        assert set(world.wire.keys) <= {a}
    assert world.states(provider) == dict.fromkeys(ids, "ready")     # nor is one of them put to rest


def test_a_key_taken_away_stops_the_turn_that_was_admitted_with_it(world):  # noqa: F811
    world.start()
    world.add("anthropic", key("owner"))
    give(world, "provider:anthropic", "telegram:7", key("guest-a"))
    backend = world.backend("anthropic")

    async def turn():
        with turn_of(SEVEN):
            world.orch.llm_router.check_data_handling(backend, MODELS["anthropic"], "claude")
            await asyncio.to_thread(take, world, "provider:anthropic", "telegram:7")
            return await backend.generate(MODELS["anthropic"], "hello")

    with pytest.raises(DataHandlingRefused, match="credential_not_shared"):
        asyncio.run(turn())
    assert world.wire.sent == []
    # Shared with that guest, the owner's key is what the next turn runs on.
    cs.share(cs.KIND_PROVIDER, "anthropic", guest="telegram:7")
    assert asyncio.run(call(world, "anthropic", SEVEN)) == "hi" and world.wire.keys == [key("owner")]


def test_a_guest_key_belongs_to_one_guest_of_one_channel_and_survives_a_restart(world):  # noqa: F811
    world.start()
    world.add("anthropic", key("owner"))
    give(world, "provider:anthropic", "telegram:7", key("guest-a"))
    world.start()                                                    # the hub again, from its disk
    assert asyncio.run(call(world, "anthropic", SEVEN)) == "hi"
    for other in (EIGHT, DISCORD_SEVEN, HUD_GUEST):
        with pytest.raises(DataHandlingRefused, match="credential_not_shared"):
            asyncio.run(call(world, "anthropic", other))
    assert world.wire.keys == [key("guest-a")]
    assert asyncio.run(call(world, "anthropic", NOBODY)) == "hi"      # a job of the hub
    assert world.wire.keys[-1] == key("owner")


def test_claude_without_a_pool_key_still_never_sends_a_guest_the_hubs_other_copy(world):  # noqa: F811
    from agents.core.llm.anthropic import ClaudeBackend

    world.start()
    model = MODELS["anthropic"]
    backend = ClaudeBackend(key("owner"), auth_pool=AuthProfilePool([], provider="anthropic"))
    give(world, "provider:anthropic", "telegram:7", key("guest-a"))

    async def ask(principal):
        with turn_of(principal):
            return await backend.generate(model, "hello")

    async def all_three():
        try:
            assert await ask(SEVEN) == "hi" and await ask(OWNER) == "hi"
            with pytest.raises(DataHandlingRefused, match="credential_not_shared"):
                await ask(EIGHT)
        finally:
            await backend.aclose()

    asyncio.run(all_three())
    assert world.wire.keys == [key("guest-a"), key("owner")]


def test_the_hubs_own_work_inside_a_guests_turn_does_not_spend_that_guests_key(world):  # noqa: F811
    from agents.core.llm.data_handling import auxiliary_request_scope

    world.start()
    world.add("anthropic", key("owner"))
    give(world, "provider:anthropic", "telegram:7", key("guest-a"))
    backend, model = world.backend("anthropic"), MODELS["anthropic"]

    async def turn():
        with turn_of(SEVEN):
            with auxiliary_request_scope(world.orch.llm_router, backend, model, role="titles"):
                await backend.generate(model, "a title")
            await backend.generate(model, "the answer")

    asyncio.run(turn())
    assert world.wire.keys == [key("owner"), key("guest-a")]


def test_the_owners_consent_for_unattended_use_does_not_cover_a_guests_account(world):  # noqa: F811
    from agents.core.llm import data_handling as dh

    world.choose("deepseek")
    router = world.start()
    world.add("deepseek", key("owner"))
    give(world, "provider:deepseek", "telegram:7", key("guest-a"))
    give(world, "provider:deepseek", "telegram:8", key("guest-b"))
    backend, model = world.backend("deepseek"), MODELS["deepseek"]
    scope = dh.resolve(router, backend, model).scope
    dh.acknowledge(router, "deepseek", True, scope, world.orch.audit)
    scopes = {}
    for who in (OWNER, SEVEN, EIGHT):
        with turn_of(who):
            row = dh.authorize(router, backend, model, actual_use=False)
            scopes[who.sender] = row["scope"], row["acknowledged"]
    assert scopes["1"] == (scope, True)
    assert len({one for one, _ack in scopes.values()}) == 3
    assert scopes["7"][1] is False and scopes["8"][1] is False


# ── a whole Telegram turn ────────────────────────────────────────────────────────


async def test_telegram_guests_are_answered_on_their_own_accounts_and_not_on_the_owners_bill(
        hub, monkeypatch, tmp_path):  # noqa: F811
    from agents.core.llm.egress import llm_async_client

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(cost_tracker, "record", RECORD)
    monkeypatch.setattr(cost_tracker, "daily_report", REPORT)
    cost_tracker.reset()
    audit = AuditLogger(tmp_path / "vault-audit.db")
    seen = []

    def answer(request):
        seen.append((request.headers["x-api-key"], request.content.decode()))
        return httpx.Response(200, json={
            "content": [{"type": "text", "text": "answer for " + request.headers["x-api-key"][-1]}],
            "stop_reason": "end_turn", "usage": {"input_tokens": 1_000_000, "output_tokens": 100_000,
                                                 "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})

    claude = hub.orch.llm_router._claude_backend
    await claude.client.aclose()
    claude.client = llm_async_client("anthropic", transport=httpx.MockTransport(answer))
    claude.auth_pool = AuthProfilePool(["synthetic-owner-key-O"], provider="anthropic")
    hub.answers = {"lm-studio": lambda row: chain.local_reply(stream=row.stream)}
    vault.store_key("provider", "anthropic", "telegram:7", "synthetic-guest-key-A", audit=audit)
    vault.store_key("provider", "anthropic", "telegram:8", "synthetic-guest-key-B", audit=audit)
    sessions = {who: await hub.orch.memory.new_session(f"h496-{who}") for who in ("7", "8", "9")}
    monkeypatch.setattr(hub.orch, "_telegram_owner_settings", lambda: {"autonomy.owner_user_ids": "1"})

    async def message(who):
        principal = hub.orch._channel_principal("telegram", who, who)
        assert principal.admin is False
        with turn_of(principal):
            return await hub.orch.handle_input(f"What is two plus {who}?", channel="telegram",
                                               agent_override="steve", session_id=sessions[who])

    seven, eight = await asyncio.gather(message("7"), message("8"))
    assert "answer for A" in seven and "answer for B" in eight
    assert {(who, wire_key) for wire_key, body in seen for who in ("7", "8") if f"two plus {who}" in body} == {
        ("7", "synthetic-guest-key-A"), ("8", "synthetic-guest-key-B")}
    assert "synthetic-owner-key-O" not in {wire_key for wire_key, _body in seen}
    report = cost_tracker.daily_report()                       # before the refused turn below
    rows = {row["model"]: row for row in report["rows"]}
    # Millions of tokens of the guests: counted under a name of their own, none of it the owner's money.
    assert report["today_usd"] == 0, rows
    assert report["today_unpriced_calls"] == 0
    assert rows[f"guest-key/{chain.CLAUDE}"]["input_tokens"] >= 2_000_000
    assert "answer for" not in await message("9")
    assert len(seen) == 2
    cost_tracker.reset()


def test_a_committee_is_free_for_the_owner_only_when_the_guest_pays_every_cloud_member(world):  # noqa: F811
    from agents.core.llm.custom_endpoint_options import endpoint_meter
    from agents.core.llm.moa import MoACommitteeBackend, MoAPreset

    router = world.start()
    world.add("anthropic", key("owner"))
    world.add("gemini", key("owner", "gemini"), acknowledge_training=True)
    claude = ("claude", world.backend("anthropic"), MODELS["anthropic"], "claude")
    gemini = ("gemini", world.backend("gemini"), MODELS["gemini"], "cloud")
    preset = MoAPreset(name="two", proposers=("claude", "gemini"), aggregator="claude")
    committee = MoACommitteeBackend(router=router, agent_id="steve", preset=preset,
                                    proposer_bindings=[claude, gemini], aggregator_binding=claude)
    give(world, "provider:anthropic", "telegram:7", key("guest-a"))
    with turn_of(SEVEN):
        assert endpoint_meter(claude[1]) is not None and endpoint_meter(gemini[1]) is None
        assert endpoint_meter(committee) is None
    give(world, "provider:gemini", "telegram:7", key("guest-a", "gemini"))
    with turn_of(SEVEN):
        assert endpoint_meter(committee)[0] == "guest-key"
        assert "hi" in asyncio.run(committee.generate("moa:two", "hello"))
    assert set(world.wire.keys) == {key("guest-a"), key("guest-a", "gemini")}
    with turn_of(OWNER):
        assert endpoint_meter(committee) is None and endpoint_meter(claude[1]) is None


# ── web search ───────────────────────────────────────────────────────────────────


def plugin_over(egress):
    from agents.core.plugins.websearch import WebSearchPlugin

    plugin = WebSearchPlugin(tavily_api_key="owner-tavily-key")
    plugin._client = egress.client
    return plugin


async def search(plugin, principal, query="the same question", **kwargs):
    with turn_of(principal):
        await asyncio.sleep(0)
        return await plugin.search_detailed(query, 3, **kwargs)


@pytest.mark.parametrize("backend, header", [
    ("tavily", None), ("exa", "x-api-key"), ("brave-free", "x-subscription-token"), ("parallel", "x-api-key")])
def test_two_guests_with_their_own_search_key_each_send_only_their_own(  # noqa: F811
        world, monkeypatch, backend, header):  # noqa: F811
    world.start()
    egress = Egress()
    if backend == "tavily":
        monkeypatch.setattr("tests.test_hermes_adopt_lane._answer", lambda _request: httpx.Response(
            200, json={"results": [{"url": "https://t.example/1", "title": "T", "content": "c"}]}))
    else:
        from agents.core import integrations_catalog

        name = next(row.keys[0] for row in integrations_catalog.SEARCH_ROWS if row.name == backend)
        monkeypatch.setenv(name, "owner-adopted-key")
        monkeypatch.setenv("JARVIS_WEB_BACKEND", backend)
    plugin = plugin_over(egress)
    give(world, f"web_search:{backend}", "telegram:7", "guest-a-search-key")
    give(world, f"web_search:{backend}", "telegram:8", "guest-b-search-key")

    def used():
        keys = [r.headers[header] if header else json.loads(r.content)["api_key"] for r in egress.requests]
        egress.requests.clear()
        return keys

    async def everyone():
        return await asyncio.gather(*[search(plugin, who) for who in (OWNER, SEVEN, EIGHT, NINE)])

    owner, seven, eight, nine = asyncio.run(everyone())
    assert owner.rows and seven.rows and eight.rows
    # The one question went out three times: nobody read what another one's key had bought.
    assert not (owner.cached or seven.cached or eight.cached)
    owners = "owner-tavily-key" if backend == "tavily" else "owner-adopted-key"
    assert sorted(used()) == sorted([owners, "guest-a-search-key", "guest-b-search-key"])
    assert nine.rows == [] and nine.reason == "policy_blocked"
    again = asyncio.run(everyone())
    assert [one.cached for one in again] == [True, True, True, False] and used() == []
    # One after the other, the second guest still does not read what the first one's key bought.
    for who, theirs in ((SEVEN, "guest-a-search-key"), (EIGHT, "guest-b-search-key"), (OWNER, owners)):
        out = asyncio.run(search(plugin, who, "a later question"))
        assert out.rows and not out.cached and used() == [theirs]
    out = asyncio.run(search(plugin, NINE, "a later question"))
    assert out.rows == [] and out.reason == "policy_blocked" and used() == []


def test_a_guests_search_key_works_without_a_backend_of_the_owner_and_is_not_rescued_by_one(  # noqa: F811
        world, monkeypatch):  # noqa: F811
    world.start()
    egress = Egress()
    plugin = plugin_over(egress)
    give(world, "web_search:brave-free", "telegram:7", "guest-a-search-key")
    out = asyncio.run(search(plugin, SEVEN))
    assert out.provider == "brave-free" and out.rows
    assert [r.headers["x-subscription-token"] for r in egress.requests] == ["guest-a-search-key"]
    monkeypatch.setenv("JARVIS_WEB_RESCUE", "1")
    egress.requests.clear()
    egress.status = 401
    out = asyncio.run(search(plugin, SEVEN, "another question", allow_keyless_rescue=True))
    assert out.reason == "provider_failed" and out.rows == []
    assert {r.headers["host"] for r in egress.requests} == {"api.search.brave.com"}


@pytest.mark.parametrize("chosen", ["", "exa"])
def test_the_search_tool_answers_a_guest_on_its_own_key_whichever_backend_the_owner_chose(  # noqa: F811
        world, monkeypatch, chosen):  # noqa: F811
    from agents.core.tool_rpc import ToolRPCServer
    from agents.core.web_tools import register_web_tools

    world.start()
    if chosen:                                  # chosen, and without a key of the owner's
        monkeypatch.setenv("JARVIS_WEB_BACKEND", chosen)
    egress = Egress()
    plugin = plugin_over(egress)
    plugin.tavily_api_key = ""
    give(world, "web_search:brave-free", "telegram:7", "guest-a-search-key")
    server = ToolRPCServer()
    register_web_tools(server, lambda: plugin)

    async def ask(principal):
        with turn_of(principal):
            return await server._tools["web_search"]["handler"]({"query": "the same question"})

    out = asyncio.run(ask(SEVEN))
    assert out["available"] is True and out["provider"] == "brave-free" and out["count"]
    assert [r.headers["x-subscription-token"] for r in egress.requests] == ["guest-a-search-key"]
    if chosen:
        assert asyncio.run(ask(EIGHT))["available"] is False      # the hub's own choice, as before


# ── cloud voices ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("voice, env, header", [
    ("elevenlabs", "ELEVENLABS_API_KEY", "xi-api-key"), ("fish_audio", "FISH_AUDIO_API_KEY", "authorization")])
def test_a_cloud_voice_speaks_to_each_guest_on_that_guests_key(  # noqa: F811
        world, monkeypatch, tmp_path, voice, env, header):  # noqa: F811
    from agents.core.voice import tts

    world.start()
    monkeypatch.setenv(env, "owner-voice-key")
    monkeypatch.setattr(tts, "TEMP_DIR", tmp_path)
    seen = []

    async def send(_self, request):
        seen.append(request.headers[header].removeprefix("Bearer "))
        return httpx.Response(200, content=b"ID3audio", request=request)   # only a sound file is kept (H524)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    give(world, f"provider:{voice}", "telegram:7", "guest-a-voice-key")
    give(world, f"provider:{voice}", "telegram:8", "guest-b-voice-key")
    engine = tts.TTSEngine.__new__(tts.TTSEngine)
    speak = engine._speak_elevenlabs if voice == "elevenlabs" else engine._speak_fish
    for who, expected in ((SEVEN, ["guest-a-voice-key"]), (EIGHT, ["guest-b-voice-key"]),
                          (OWNER, ["owner-voice-key"]), (NINE, [])):
        seen.clear()
        with turn_of(who):
            assert bool(asyncio.run(speak("hello", voice))) is bool(expected)
        assert seen == expected


# ── entering, listing and removing a key ─────────────────────────────────────────


def test_only_the_owner_enters_a_guests_key_and_nothing_gives_it_back(world, caplog):  # noqa: F811
    from agents.core.security.secret_broker import SecretBroker

    caplog.set_level(logging.DEBUG)
    world.start()
    secret = key("guest-a")
    body = {"integration": "provider:anthropic", "guest": "telegram:7", "value": secret}
    for headers in ({}, {"X-User-Token": "guest"}, {**ADMIN, "Sec-Fetch-Site": "cross-site"}):
        got = world.http.put(ROUTE, json=body, headers=headers)
        assert got.status_code in (401, 403), got.text
    assert world.http.request("DELETE", ROUTE, params={k: body[k] for k in ("integration", "guest")}
                              ).status_code in (401, 403)
    assert vault.listing() == []
    assert give(world, body["integration"], body["guest"], secret) == {
        "integration": "provider:anthropic", "guest": "telegram:7", "held": True}
    world.orch.get_setting = lambda _name, default=None: default
    shown = world.http.get("/api/security/posture", headers=ADMIN)
    held = shown.json()["credential_shares"]["guest_keys"]
    assert [(r["integration"], r["guest"], r["by"]) for r in held["held"]] == [
        ("provider:anthropic", "telegram:7", "owner")]
    assert {"integration": "web_search:tavily", "display": "Tavily"} in held["ownable"]
    # Neither the page, the disk, the log, the environment nor the secret handles hold it.
    store = key_pools._store()
    assert secret not in shown.text and secret not in world.on_disk() and secret not in caplog.text
    import os

    assert secret not in os.environ.values()
    broker = SecretBroker(store)
    assert broker.names() == [] and secret not in broker.redact(f"it wrote {secret} down")
    for name in store.names():
        assert secret not in broker.inject(f"{{{{secret:{name}}}}}", approved=True)["text"]
    rows = [row for row in world.orch.audit.query(limit=20) if row.action_taken == "guest_credential_stored"]
    assert len(rows) == 1 and "provider:anthropic@telegram:7" in rows[0].content_preview
    assert take(world, body["integration"], body["guest"])["changed"] is True
    assert take(world, body["integration"], body["guest"])["changed"] is False
    assert vault.listing() == [] and not any(n.startswith(vault.KEY_PREFIX) for n in key_pools._store().names())


def test_a_key_that_is_the_hubs_or_another_guests_is_refused(world):  # noqa: F811
    world.start()
    world.add("anthropic", key("owner"))
    give(world, "provider:anthropic", "telegram:7", key("guest-a"))

    def refused(status, error, **body):
        got = world.http.put(ROUTE, headers=ADMIN, json={
            "integration": "provider:anthropic", "guest": "telegram:8", "value": key("guest-b"), **body})
        assert (got.status_code, got.json()["error"]) == (status, error), got.text
        assert str(body.get("value") or key("guest-b")) not in got.text

    refused(409, "hub_key", value=key("owner"))
    refused(409, "another_guest", value=key("guest-a"))
    # The same account under the name of another provider is still that account.
    refused(409, "hub_key", value=key("owner"), integration="provider:openai-responses")
    refused(409, "another_guest", value=key("guest-a"), integration="provider:openai-responses")
    # A key the owner removed is stopped before it is sent, so it is not accepted here either.
    gone = world.add("anthropic", key("gone"))
    world.ok("DELETE", f"/anthropic/keys/{gone}")
    refused(409, "removed_key", value=key("gone"))
    for one in ("mcp:github", "skill:weather", "secret:token", "web_search:searxng", "web_search:duckduckgo",
                "provider:ollama", "provider:nobody"):
        refused(422, "not_ownable", integration=one)
    for one in ("telegram", "telegram:", "telegram:a b", "unknown:7", "Telegram:7"):
        refused(422, "invalid_guest_or_integration", guest=one if len(one) > 2 else "x:")
    for one in ("short", "has a space in it", "curly“quote”12345", "{{secret:github_token}}", "two\nlines-1234567"):
        refused(422, "invalid_key", value=one)
    refused(422, "invalid_integration_request", value="x" * 5000)
    refused(422, "invalid_integration_request", extra=1)
    refused(409, "selection_guard", integration="provider:gemini")
    assert [(r["integration"], r["guest"]) for r in vault.listing()] == [("provider:anthropic", "telegram:7")]


def test_a_change_the_audit_cannot_record_is_not_made(world, monkeypatch):  # noqa: F811
    world.start()
    give(world, "provider:anthropic", "telegram:7", key("guest-a"))

    def down(_event):
        raise RuntimeError("audit down")

    with monkeypatch.context() as patch:
        patch.setattr(world.orch.audit, "log", down)
        put = world.http.put(ROUTE, headers=ADMIN, json={
            "integration": "provider:anthropic", "guest": "telegram:8", "value": key("guest-b")})
        gone = world.http.request("DELETE", ROUTE, headers=ADMIN,
                                  params={"integration": "provider:anthropic", "guest": "telegram:7"})
    assert (put.status_code, gone.status_code) == (503, 503)
    assert [r["guest"] for r in vault.listing()] == ["telegram:7"]


def test_an_entry_moved_to_another_guest_or_unreadable_refuses_the_turn_even_with_a_share(world):  # noqa: F811
    world.start()
    world.add("anthropic", key("owner"))
    give(world, "provider:anthropic", "telegram:7", key("guest-a"))
    give(world, "provider:anthropic", "telegram:8", key("guest-b"))
    cs.share(cs.KIND_PROVIDER, "anthropic")
    raw = json.loads(world.store_file.read_text(encoding="utf-8"))
    one, two = (vault._entry_name(f"provider:anthropic@telegram:{n}") for n in (7, 8))

    def with_store(change):
        rows = dict(raw)
        change(rows)
        world.store_file.write_text(json.dumps(rows), encoding="utf-8")

    def swap(rows):
        rows[one], rows[two] = rows[two], rows[one]

    for change in (swap, lambda rows: rows.update({one: "damaged", two: "damaged"}),
                   lambda rows: (rows.pop(one), rows.pop(two)),
                   lambda rows: rows.update({vault.META: "damaged"})):
        with_store(change)
        for who in (SEVEN, EIGHT):
            with pytest.raises(DataHandlingRefused, match="guest_credential_unreadable"):
                asyncio.run(call(world, "anthropic", who))
            assert asyncio.run(search(plugin_over(Egress()), who)).reason in ("policy_blocked",)
        assert world.wire.sent == []
    assert asyncio.run(call(world, "anthropic", OWNER)) == "hi"        # the owner's turns go on
    with_store(lambda rows: None)
    assert asyncio.run(call(world, "anthropic", SEVEN)) == "hi" and world.wire.keys[-1] == key("guest-a")


def test_a_provider_the_administrator_pinned_takes_no_key_of_a_guest(world, monkeypatch):  # noqa: F811
    from agents.core import managed_scope

    world.start()

    def pinned(name):
        if name == "ANTHROPIC_API_KEY":
            raise managed_scope.ManagedRefused("pinned", names=[name], source="managed.env")

    monkeypatch.setattr(managed_scope, "check_env_write", pinned)
    got = world.http.put(ROUTE, headers=ADMIN, json={
        "integration": "provider:anthropic", "guest": "telegram:7", "value": key("guest-a")})
    assert got.status_code == 409 and vault.listing() == []
