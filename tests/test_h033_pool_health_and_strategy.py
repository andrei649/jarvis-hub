"""H033 — see the health of every provider's key pool, and choose how it rotates.

Before: only Claude and Gemini had a pool, its health was a bare "healthy" flag, a pool of one
key said "ready" after the provider had refused it, and the order was fixed. Now a refusal
shows which key rests, why, for how long and what to do about it, for each provider that takes
an API key; the owner picks the strategy; and any provider can be reset or logged out.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from agents.core.llm import auth_rotation, key_pools
from agents.core.llm.auth_rotation import STRATEGIES, AuthProfilePool, key_hint
from tests.key_pool_world import ADAPTERS, key, world  # noqa: F401

VARS = {p.id: p.auth_env for p in key_pools.pooled_profiles()}


def _with_keys(world, provider, *names):  # noqa: F811
    """The provider's keys in the environment, the hub started, the provider selected."""
    keys = [key(name, provider) for name in names]
    world.patch.setenv(f"{VARS[provider]}S" if len(keys) > 1 else VARS[provider], ",".join(keys))
    if provider not in ("anthropic", "gemini"):
        world.choose(provider)
    world.start()
    return keys


def test_the_only_key_of_a_provider_shows_the_refusal_it_got(world):  # noqa: F811
    for provider in ADAPTERS:
        world.wire.sent.clear()
        world.wire.fail.clear()
        (only,) = _with_keys(world, provider, "only")
        assert world.pool(provider)["profiles"][0]["state"] == "ready"
        for how, status, reason in (("generate", 402, "billing"), ("tool_turn", 401, "rejected"),
                                    ("stream", 403, "forbidden")):
            world.wire.fail[only] = status

            world.ask(provider, how=how)

            pool = world.pool(provider)
            row = pool["profiles"][0]
            assert (pool["size"], pool["healthy"], pool["exhausted"]) == (1, 0, True), how
            assert (row["state"], row["reason"], row["last_status"]) == ("resting", reason, status), how
            assert (3500 < row["retry_in_s"] <= 3600) if status == 402 else (0 < row["retry_in_s"] <= 30), how
            assert row["remedy"]
            world.wire.fail.clear()
            assert world.ask(provider, how=how) == "hi"      # asked again: the only account there is
            assert world.pool(provider)["profiles"][0]["state"] == "ready", how


def test_the_command_line_lists_every_pool_with_its_exhausted_keys_and_only_masked_forms(world):  # noqa: F811
    one, two = _with_keys(world, "openrouter", "first", "second")
    world.add("deepseek", key("third"), label="work account")
    world.wire.fail = {one: 402, two: 429}
    world.ask("openrouter")

    code, out, _err = world.cli("list")
    assert code == 0
    assert "OpenRouter (openrouter): every key rests · fill_first" in out
    assert "rests 60 min more: out of credit (HTTP 402)" in out.replace("1 h 00 min", "60 min")
    assert "rate-limited (HTTP 429)" in out and "add credit" in out
    assert "work account" in out and "added in Nerva" in out and "from .env or the environment" in out
    assert "xai" not in out                              # no key, so it is listed on request only
    code, everything, _err = world.cli("list", "--all")
    assert code == 0 and "(xai): no key" in everything
    code, raw, _err = world.cli("status", "openrouter", "--json")
    rows = json.loads(raw)["pools"]["openrouter"]["profiles"]
    assert [r["key_hint"] for r in rows] == ["pool…", "pool…"]
    for text in (out, everything, raw, world.call("GET").text):
        for value in (one, two, key("third")):
            assert value not in text and value[4:12] not in text
    assert world.cli("status", "nobody")[0] != 0


def test_a_short_key_shows_none_of_its_characters_and_a_long_one_its_first_four():
    assert key_hint("abcdefghijk") == "…"                # 11 characters: four would be a third of it
    assert key_hint("abcdefghijkl") == "abcd…"
    assert key_hint("") == ""
    rows = AuthProfilePool(["short-key", "a-much-longer-key"], "x").status()["profiles"]
    assert [r["key_hint"] for r in rows] == ["…", "a-mu…"]


@pytest.mark.parametrize("provider", ["anthropic", "gemini", "openrouter"])
def test_each_strategy_spreads_conversations_as_it_says_and_never_moves_one(world, provider):  # noqa: F811
    one, two, three = _with_keys(world, provider, "first", "second", "third")
    path = f"/{provider}/strategy"

    def asked(*sessions):
        world.wire.sent.clear()
        for session in sessions:
            world.ask(provider, session=session)
        return world.wire.keys

    assert world.pool(provider)["strategy"] == "fill_first"
    assert asked("a", "b", "c") == [one, one, one]

    assert world.ok("PUT", path, {"strategy": "round_robin"})["pool"]["strategy"] == "round_robin"
    first = asked("d", "e", "f")
    assert sorted(first) == sorted([one, two, three])
    assert asked("d", "e", "f", "d", "d") == [*first, first[0], first[0]]      # each stays on its key

    world.ok("PUT", path, {"strategy": "least_used"})
    idle = min(world.orch.llm_router._key_pools[provider]._profiles, key=lambda p: p.uses).api_key
    assert asked("g") == [idle]

    world.patch.setattr(auth_rotation.random, "choice", lambda rows: rows[-1])
    world.ok("PUT", path, {"strategy": "random"})
    assert asked("h", "i") == [three, three]


@pytest.mark.parametrize("provider", ["anthropic", "gemini", "openrouter"])
def test_no_change_of_the_router_moves_a_running_conversation_to_another_account(world, provider):  # noqa: F811
    """A prompt cache belongs to the account that made it, whatever happens between two turns."""
    one, two = _with_keys(world, provider, "first", "second")
    other = "openrouter" if provider == "anthropic" else "anthropic"

    def asked(*sessions):
        world.wire.sent.clear()
        for session in sessions:
            world.ask(provider, session=session)
        return world.wire.keys

    assert asked("a", "b") == [one, one]
    world.ok("PUT", f"/{provider}/strategy", {"strategy": "round_robin"})
    assert asked("a", "b") == [one, one]                 # they run on the first key: the choice is for new ones
    spread = asked("c", "d", "e")
    assert set(spread) == {one, two}
    changes = (
        lambda: asyncio.run(world.orch.llm_router.detect()),            # a local server appeared, a new setting
        lambda: world.add(other, key("elsewhere")),
        lambda: world.add(provider, key("third", provider), acknowledge_training=True),
        lambda: world.ok("PUT", f"/{provider}/strategy", {"strategy": "random"}),
        lambda: world.start(),                                          # the hub restarts
        lambda: world.ok("PUT", f"/{provider}/strategy", {"strategy": "fill_first"}),
    )
    for number, change in enumerate(changes):
        change()
        assert asked("e", "d", "c", "a", "b") == [*reversed(spread), one, one], number
    # Only the account itself going away moves one, and then it stays on the next.
    world.wire.fail[spread[0]] = 402
    moved = asked("c")
    assert moved[0] == spread[0] and len(moved) == 2
    world.wire.fail.clear()
    world.ok("POST", f"/{provider}/reset", {})
    assert asked("c") == moved[1:]
    on_disk = world.on_disk()
    assert key_pools._Ledger._named("c") in on_disk      # known by a one-way name, never by its own


def test_round_robin_goes_on_where_it_was_when_the_pool_is_rebuilt(world):  # noqa: F811
    keys = _with_keys(world, "openrouter", "first", "second", "third")
    world.ok("PUT", "/openrouter/strategy", {"strategy": "round_robin"})
    for number in range(6):
        world.ask("openrouter", session=f"s{number}")
        asyncio.run(world.orch.llm_router.detect())
    assert world.wire.keys == [*keys, *keys]


def test_the_chosen_strategy_survives_a_restart_and_an_unknown_one_is_refused(world):  # noqa: F811
    _with_keys(world, "openrouter", "first", "second")
    assert world.ok("GET", "")["strategies"] == list(STRATEGIES)
    code, out, _err = world.cli("strategy", "openrouter", "round_robin")
    assert code == 0 and "strategy: round_robin" in out
    world.start()
    assert world.pool("openrouter")["strategy"] == "round_robin"
    assert world.orch.llm_router._key_pools["openrouter"].strategy == "round_robin"
    assert world.call("PUT", "/openrouter/strategy", {"strategy": "fastest"}).status_code == 422
    assert world.cli("strategy", "openrouter", "fastest")[0] != 0
    assert world.pool("openrouter")["strategy"] == "round_robin"


@pytest.mark.parametrize("strategy", STRATEGIES)
def test_a_conversation_outside_the_hud_keeps_its_gemini_cache_whatever_the_strategy(
        world, monkeypatch, strategy):  # noqa: F811
    """Real turns of a messaging channel: a key per request would lose the cache each time."""
    from agents.core.llm.gemini_cache import ContextCache
    from tests.test_orchestrator_gemini_cache import _drain_cache_tasks, _orchestrator

    monkeypatch.setenv("GEMINI_API_KEYS", f"{key('one', 'gemini')},{key('two', 'gemini')}")
    world.start()
    world.ok("PUT", "/gemini/strategy", {"strategy": strategy})
    router = world.orch.llm_router
    history = ("[user]: prior question", "[jarvis]: prior answer")

    async def turns():
        cache = ContextCache(lambda: router._gemini_pool)
        orchestrator, _fake, memory, fake_router = _orchestrator(history, cache=cache, monkeypatch=monkeypatch)
        fake_router.backend = router._gemini_backend
        fake_router.select_backend = lambda *_a, **_k: (router._gemini_backend, "gemini-2.5-flash", "cloud")
        for n in range(4):
            memory.current_user = None
            memory.history = (*history, *(f"[user]: more {i}" for i in range(n)))
            await orchestrator._handle_input_stream(f"question {n}", channel="telegram", session_id="cache-hit")
            await _drain_cache_tasks(orchestrator)
        await cache.close()

    asyncio.run(turns())
    creations = [r for r in world.wire.sent if r.url.path.endswith("cachedContents")]
    answers = [json.loads(r.content) for r in world.wire.sent if "enerateContent" in r.url.path]
    assert len(answers) == 4 and len(creations) == 1
    assert [body.get("cachedContent") for body in answers] == [None] + ["cachedContents/one"] * 3
    assert len(set(world.wire.keys)) == 1


def test_a_rest_outlives_a_restart_and_a_reset_asks_the_key_again_now(world):  # noqa: F811
    one, two = _with_keys(world, "openrouter", "first", "second")
    world.wire.fail[one] = 402
    world.ask("openrouter")
    assert world.wire.keys == [one, two]

    world.start()                                        # a new process: the account still has no credit
    resting = next(r for r in world.pool("openrouter")["profiles"] if r["state"] == "resting")
    assert (resting["reason"], resting["last_status"]) == ("billing", 402)
    world.ask("openrouter")
    assert world.wire.keys == [one, two, two]

    world.wire.fail.clear()
    code, out, _err = world.cli("reset", "openrouter", resting["key_id"])
    assert code == 0 and "1 resting key(s) cleared" in out and "2 of 2 ready" in out
    world.start()
    world.ask("openrouter")
    assert world.wire.keys[-1] == one


def test_a_reset_also_ends_the_shared_rate_limit_hold(world):  # noqa: F811
    from agents.core.llm import quota

    (only,) = _with_keys(world, "openrouter", "only")
    world.wire.fail[only] = 429
    world.ask("openrouter")
    world.wire.fail.clear()
    world.ask("openrouter")
    assert len(world.wire.sent) == 1                     # held for every process: nothing was sent
    # Another process was told to wait far longer than this pool's own rest: the hold is what shows.
    quota.get_store().block("openrouter", key_pools._prints(only)[1], 600, 429, model="any")
    pool = world.pool("openrouter")
    assert (pool["healthy"], pool["exhausted"], pool["profiles"][0]["reason"]) == (0, True, "rate_limit")
    assert 590 < pool["profiles"][0]["retry_in_s"] <= 600
    assert world.ok("POST", "/openrouter/reset", {})["cleared"] == 1
    assert world.pool("openrouter")["healthy"] == 1
    assert world.ask("openrouter") == "hi" and len(world.wire.sent) == 2


def test_every_supported_provider_can_be_logged_out(world):  # noqa: F811
    world.start()
    providers = [p.id for p in key_pools.pooled_profiles()]
    assert len(providers) > 25 and set(ADAPTERS) <= set(providers)
    assert set(world.ok("GET", "")["pools"]) == set(providers)
    for provider in providers:
        value = key(provider.replace(".", "-"), provider)
        world.patch.setenv(VARS[provider], value)
        if provider in ("gemini", "anthropic"):          # the two the router always holds a pool for
            world.start()
        gone = world.ok("DELETE", f"/{provider}")
        assert [row["still_in"] for row in gone["removed"]] == ["environment"], provider
        assert (gone["pool"]["size"], gone["pool"]["removed"], len(gone["removed"])) == (0, 1, 1), provider
        world.patch.delenv(VARS[provider])
    code, out, _err = world.cli("logout", "openrouter")
    assert code == 0 and "0 key(s) removed" in out
    # The two that sign in with an account instead of a key.
    code, out, _err = world.cli("logout", "nous")
    assert code == 0 and "not signed in" in out
    code, out, err = world.cli("logout", "chatgpt-plan")
    assert code == 0 and "signed out" in out, err


def test_a_log_out_stops_the_running_provider_at_once(world):  # noqa: F811
    _with_keys(world, "openrouter", "first", "second")
    code, out, _err = world.cli("logout", "openrouter")
    assert code == 0 and "2 key(s) removed" in out and "still set there" in out
    assert world.orch.llm_router._compatible_backend is None
    world.start()
    assert world.orch.llm_router._compatible_backend is None and world.wire.sent == []


def test_a_guest_neither_sees_nor_changes_a_pool(world):  # noqa: F811
    _with_keys(world, "openrouter", "first")
    kid = world.pool("openrouter")["profiles"][0]["key_id"]
    for method, path, body in (("GET", "", None), ("POST", "/openrouter/keys", {"value": key("x")}),
                               ("DELETE", f"/openrouter/keys/{kid}", None), ("DELETE", "/openrouter", None),
                               ("POST", "/openrouter/reset", {}),
                               ("PUT", "/openrouter/strategy", {"strategy": "random"})):
        for headers in ({}, {"X-User-Token": "guest"}, {"X-Admin-Token": "wrong"}):
            got = world.call(method, path, body, headers=headers)
            assert got.status_code in (401, 403), (method, path, headers)
            assert "openrouter" not in got.text
    assert world.cli("list", headers={"X-User-Token": "guest"})[0] != 0
    assert world.pool("openrouter")["size"] == 1 and world.pool("openrouter")["strategy"] == "fill_first"
