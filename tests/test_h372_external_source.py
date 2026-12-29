"""H372 with H254 — a provider whose key comes from an external secret source has that key alone.

The source is the only home of a name the owner bound to it: a key it ended is replaced by no
other account, neither one of ``<VAR>S`` nor one the owner added to the pool before. Those come
back when the name is taken off the source. Real: the CLI that binds the name, the leases, the
pools, the router and its adapters. Fake: the network,
with the vault and the providers behind it."""
from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import httpx
import pytest

from agents.core.llm import key_pools, selection_proof
from agents.core.plugins.cloud_llm import CloudLLMPlugin
from agents.core.security.secret_sources import hub, leases
from tests.key_pool_world import key, world  # noqa: F401
from tests.support.secret_sources import VAULT_TOKEN, FakeVault, nerva

PROVIDERS = {"openrouter": "OPENROUTER_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}


@pytest.fixture
def bound(world, monkeypatch):  # noqa: F811
    """``bound(provider)`` binds the provider's key name, ``bound.apply()`` is the hub's watch."""
    vault = FakeVault()
    vault.put("secret/ai", key=key("vault"))

    def apply():
        async def run():
            leases.LEASES.refresh()
            await hub._plugins(world.orch, set(PROVIDERS.values()))
            await hub._router(world.orch, set())
        asyncio.run(run())

    providers = world.wire.answer

    def answer(request):
        if request.url.port != 8200:
            return providers(request)
        status, body = vault.answer(request.url.path, request.headers)
        return httpx.Response(status, json=body, request=request)

    monkeypatch.setattr(world.wire, "answer", answer)
    world.start()
    leases.start()
    assert nerva("vault", "setup", "--address", "http://127.0.0.1:8200")[0] == 0
    assert nerva("vault", "token", "--token-stdin", typed=VAULT_TOKEN + "\n")[0] == 0
    yield SimpleNamespace(vault=vault, apply=apply)
    leases.stop()


def _send(world, provider):  # noqa: F811
    """The keys one message left with."""
    world.wire.sent.clear()
    with contextlib.suppress(Exception):          # no adapter, or none of its keys may leave
        world.ask(provider)
    return world.wire.keys


@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_bound_providers_key_is_stood_in_for_by_no_other_account_until_it_is_taken_off(
        world, bound, monkeypatch, provider):  # noqa: F811
    name = PROVIDERS[provider]
    several, added = [key("listed-1"), key("listed-2")], key("added")
    monkeypatch.setenv(f"{name}S", ",".join(several))
    if provider != "anthropic":
        world.choose(provider)
    world.add(provider, added)
    bound.apply()
    assert _send(world, provider) == [several[0]] and world.pool(provider)["size"] == 3
    old = world.backend(provider)

    assert nerva("vault", "set", name, "secret/ai#key")[0] == 0
    bound.apply()
    (row,) = world.pool(provider)["profiles"]
    assert (row["source"], row["key_hint"]) == ("external", "…")
    assert _send(world, provider) == [key("vault")]
    assert selection_proof.key_pool(provider) is None
    assert selection_proof._saved_key(provider) == (name, (key("vault"),))
    refused = world.call("POST", f"/{provider}/keys", {"value": key("another")})
    assert (refused.status_code, refused.json()["error"]) == (409, "external_source")

    assert nerva("vault", "revoke", name)[0] == 0
    bound.apply()
    assert world.pool(provider)["size"] == 0 and _send(world, provider) == []
    for value in (*several, key("vault")):                      # a client from before is stopped as well
        with pytest.raises(leases.WithdrawnCredential):
            leases.refuse_withdrawn("https://provider.example/v1", [("Authorization", f"Bearer {value}")])
    assert old is not world.backend(provider)

    assert nerva("vault", "remove", name)[0] == 0
    bound.apply()
    assert world.pool(provider)["size"] == 3 and _send(world, provider) == [several[0]]


def test_the_cloud_plugin_follows_the_source_at_its_next_request(world, bound, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ANTHROPIC_API_KEY", key("env"))
    plugin = CloudLLMPlugin(key_for=key_pools.ready_key)
    assert plugin._key("anthropic") == key("env")
    assert nerva("vault", "set", "ANTHROPIC_API_KEY", "secret/ai#key")[0] == 0
    leases.LEASES.refresh()
    assert plugin._key("anthropic") == key("vault")
    assert nerva("vault", "revoke", "ANTHROPIC_API_KEY")[0] == 0
    leases.LEASES.refresh()
    assert plugin._key("anthropic") == "" and plugin.available is False


def test_the_check_of_the_model_in_use_knows_every_key_of_its_pool(world):  # noqa: F811
    world.choose("openrouter")
    world.start()
    one, two = key("one"), key("two")
    world.add("openrouter", one)
    world.add("openrouter", two)
    assert selection_proof._saved_key("openrouter") == (selection_proof.ADDED_KEYS, (one, two))
    cloud = next(r for r in selection_proof.routes(world.orch.llm_router) if r.id == "cloud")
    assert not cloud.problem and set(cloud.keys) == {one, two}
