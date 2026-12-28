"""Faults that the writers of the manual met around the models, each through what a person uses.

The hub is the one of ``test_h374_provider_chain``: the real app and orchestrator over in-process
providers, so a request that would leave is seen where it leaves."""
import json

import pytest

from agents.core import cost_tracker, settings_db
from agents.core.llm.base import (
    CLOUD_SELECTION_UNAVAILABLE_REPLY,
    LOCAL_SELECTION_UNAVAILABLE_REPLY,
)
from tests import test_h374_provider_chain as chain
from tests.test_h363_cached_rate import RECORD, REPORT, Anthropic
from tests.test_h374_provider_chain import CLAUDE, local_reply, notices

hub, booted = chain.hub, chain.booted
OWNER = {"X-Admin-Token": "owner-value"}
PATHS = pytest.mark.parametrize("path", ["/chat", "/chat/stream"])


@pytest.fixture
def paid(hub, monkeypatch):  # noqa: F811
    """The hub with its real cost record, a provider that writes an invoice, and a daily limit of a dollar."""
    monkeypatch.setattr(cost_tracker, "record", RECORD)
    monkeypatch.setattr(cost_tracker, "daily_report", REPORT)
    cost_tracker.reset()
    hub.answers = {"anthropic": Anthropic(), "lm-studio": lambda row: local_reply(stream=row.stream),
                   "ollama": lambda row: _ollama(row)}
    settings_db.put_category("llm", {"daily_cost_cap_usd": 1})
    yield hub
    cost_tracker.reset()


def _ollama(row, text="from ollama"):
    import httpx

    message = {"model": row.model, "message": {"role": "assistant", "content": text}, "response": text, "done": True,
               "prompt_eval_count": 9, "eval_count": 3}
    return httpx.Response(200, text=json.dumps(message) + "\n") if row.stream else httpx.Response(200, json=message)


def _on_disk(monkeypatch, **servers):
    """What the two servers say they have, for the pages and for the check of a named model."""
    from agents.core.llm import local_model_inventory

    async def snapshot(**_k):
        rows = {}
        for name, key in (("lm-studio", "lm"), ("ollama", "ollama")):
            models = servers.get(key)
            rows[name] = {"catalog_ok": models is not None, "residency_ok": models is not None,
                          "catalog_ids": set(models or ()), "resident_ids": set()}
        return rows

    monkeypatch.setattr(local_model_inventory, "_raw_provider_snapshot", snapshot)


def _to_cloud(rig):
    return [name for name, _model in rig.wires()].count("anthropic")


# ── what counts toward the daily limit ───────────────────────────────────────

@PATHS
async def test_a_message_that_no_model_took_costs_nothing_and_holds_nothing(paid, monkeypatch, path):
    monkeypatch.setattr(paid.orch.llm_router, "_cloud_available", False)      # no provider for athena
    assert (await paid.ask(path=path))["said"] == "paid answer"
    sent = len(paid.sent)
    refused = await paid.ask(agent="athena", path=path)
    assert refused["said"] == CLOUD_SELECTION_UNAVAILABLE_REPLY and len(paid.sent) == sent
    assert REPORT()["today_unpriced_calls"] == 0
    assert (await paid.ask(path=path))["said"] == "paid answer"
    assert _to_cloud(paid) == 2


@PATHS
async def test_a_message_to_an_agent_without_a_local_model_holds_nothing_either(paid, monkeypatch, path):
    monkeypatch.setattr(paid.orch.llm_router, "_local_available", False)
    monkeypatch.setattr(paid.orch.llm_router, "_backend", None)
    refused = await paid.ask(agent="ultron", path=path)
    assert refused["said"] == LOCAL_SELECTION_UNAVAILABLE_REPLY and not paid.sent
    assert (await paid.ask(path=path))["said"] == "paid answer"


async def test_a_request_that_left_and_has_no_price_still_holds_the_limit(paid):
    cost_tracker.record("steve", 12, 4, "a-model-nobody-priced", route="cloud-compatible")
    held = await paid.ask()
    assert held["said"] == "local answer" and _to_cloud(paid) == 0
    assert "no known price" in notices(held)


@PATHS
async def test_an_answer_of_ollama_beside_lm_studio_is_a_local_one_and_stops_no_paid_request(paid, monkeypatch, path):
    _on_disk(monkeypatch, lm=["first"], ollama=["qwen3:8b"])
    said = await paid.ask(agent="friday", path=path, model="qwen3:8b", provider="ollama")
    assert said["said"] == "from ollama", said
    row, = [row for row in REPORT()["rows"] if row["route"] == "local-ollama"]
    assert (row["locality"], row["cost_usd"], row["unpriced_calls"]) == ("local", 0.0, 0)
    assert (await paid.ask(path=path))["said"] == "paid answer"
    assert _to_cloud(paid) == 1


@pytest.mark.parametrize(("route", "where"), [
    ("local", "local"), ("local-deep", "local"), ("local-fallback", "local"), ("local-ollama", "local"),
    ("local-moa", "local"), ("strict-local", "local"), ("ollama-howard", "local"),
    ("claude", "cloud"), ("gemini", "cloud"), ("hybrid-moa", "cloud"), ("cloud", "cloud"), ("cloud-flash", "cloud"),
    ("cloud-pro", "cloud"), ("cloud-fallback", "cloud"), ("cloud-compatible", "cloud"),
    ("", "unknown"), ("somewhere-else", "unknown")])
def test_every_route_the_hub_names_says_where_the_answer_was_made(route, where):
    assert cost_tracker._route_locality(route) == where
    assert (cost_tracker._price_for("anything-at-all", route) == cost_tracker.MODEL_PRICES["local"]) is (where == "local")


# ── the second, slower model ─────────────────────────────────────────────────

@pytest.fixture
def deep(hub, monkeypatch):  # noqa: F811
    """A local hub whose server lists one chat model, and a second model that the test names."""
    from agents.core.llm import hybrid_router

    monkeypatch.setattr(hybrid_router, "AUTO_DEEP_ENABLED", True)
    monkeypatch.setattr(hub.orch.llm_router, "_served_models", {"first", "slow-thinker"})
    monkeypatch.setattr(hub.orch.llm_router, "_deep_model", "slow-thinker")

    def answer(row):
        text = json.dumps(row.body)
        return local_reply("Here is the note." if "Synthesize the following" in text else "Dear shop,", stream=row.stream)

    hub.answers = {"lm-studio": answer}
    return hub


@PATHS
@pytest.mark.parametrize(("question", "model"), [
    ("Write a note to the shop.", "first"), ("Write an analysis of the shop.", "slow-thinker")])
async def test_only_the_persons_own_question_asks_for_the_deep_model(deep, monkeypatch, path, question, model):
    from agents.core.router import Intent

    async def to_veronica(*_a, **_k):
        return Intent(["veronica"], False, {}, 1.0)

    monkeypatch.setattr(deep.orch.router, "classify", to_veronica)
    said = await deep.ask(agent="jarvis", path=path, message=question)
    asked = [name for _provider, name in deep.wires()]
    if path == "/chat":                      # veronica, and then Jarvis, who puts her answer into words
        assert (asked, said["said"]) == ([model, model], "Here is the note.")
    else:                                    # a stream is hers alone
        assert (asked, said["said"]) == ([model], "Dear shop,")


@pytest.mark.parametrize("listed", [False, True])
def test_the_name_that_the_example_file_used_to_hold_is_no_choice_of_the_owner(hub, monkeypatch, listed):  # noqa: F811
    from agents.core.llm.model_config import DEFAULT_DEEP_MODEL

    router = hub.orch.llm_router
    monkeypatch.setenv("JARVIS_DEEP_MODEL", DEFAULT_DEEP_MODEL)
    monkeypatch.setattr(router, "_deep_model", DEFAULT_DEEP_MODEL)
    monkeypatch.setattr(router, "_served_models", {"first", DEFAULT_DEEP_MODEL} if listed else {"first"})
    wanted = DEFAULT_DEEP_MODEL if listed else "first"
    assert router.preview_backend("frigga", "hello")[1] == wanted
    assert router.preview_backend("friday", "Give me an analysis.")[1] == wanted
    monkeypatch.setenv("JARVIS_DEEP_MODEL", "my-own")
    monkeypatch.setattr(router, "_deep_model", "my-own")
    assert router.preview_backend("frigga", "hello")[1] == "my-own"


# ── when the model server starts, or stops ───────────────────────────────────

class _Servers:
    """What answers at the addresses of LM Studio and Ollama; the router asks it instead of the network."""

    def __init__(self, router, monkeypatch):
        self.up, self.asked, self.models = set(), [], {"lm-studio": ["first"], "ollama": ["qwen3:8b"]}
        self.router = router

        def server(url):
            return "lm-studio" if url.endswith("/v1/models") else "ollama"

        async def check(url):
            self.asked.append(server(url))
            return server(url) in self.up

        async def fetch(url, _kind):
            router._served_models, router._served_models_known = set(self.models[server(url)]), True
            return next(iter(self.models[server(url)]), None)

        monkeypatch.setattr(router, "_check", check)
        monkeypatch.setattr(router, "_fetch_loaded_model", fetch)


@pytest.fixture
async def servers(hub, monkeypatch):  # noqa: F811
    """The hub with no server running, and its adapters kept over each new look."""
    from agents.core.llm import backend_factory, howard_model

    router = hub.orch.llm_router
    held = {"lm-studio": router._backend, "ollama": router._ollama_backend}
    rig = _Servers(router, monkeypatch)

    async def installed(_url):
        return howard_model.Installed.from_rows([{"name": name} for name in rig.models["ollama"]])

    async def keep(_backend):
        return None

    monkeypatch.setattr(backend_factory, "construct_backend", lambda name, **_k: held[name])
    monkeypatch.setattr(router, "_construct", lambda provider, *_a, **_k: {
        "ollama": held["ollama"], "gemini": router_gemini}.get(provider))
    monkeypatch.setattr(router, "_close_backend", keep)
    monkeypatch.setattr(howard_model, "read_installed", installed)
    router_gemini = router._gemini_backend
    hub.answers = {"lm-studio": lambda row: local_reply(stream=row.stream), "ollama": _ollama,
                   "gemini": lambda row: chain.gemini_reply("gemini answer", stream=row.stream)}
    router.gemini_api_key = router.anthropic_api_key = ""
    await router.detect()
    rig.asked.clear()
    return rig


@PATHS
async def test_try_again_works_as_soon_as_a_model_runs(hub, servers, path):  # noqa: F811
    first = await hub.ask(agent="friday", path=path)
    assert not hub.sent and "again" in first["said"]
    assert sorted(servers.asked) == ["lm-studio", "ollama"]            # one short look for one message
    servers.up.add("ollama")
    assert (await hub.ask(agent="friday", path=path))["said"] == "from ollama"
    looked = len(servers.asked)
    assert (await hub.ask(agent="friday", path=path))["said"] == "from ollama"
    assert len(servers.asked) == looked                                # with a model there is nothing to look for


async def test_a_server_that_ran_without_a_model_is_read_again(hub, servers):  # noqa: F811
    servers.up.add("lm-studio")
    servers.models["lm-studio"] = []
    await servers.router.refresh_availability()
    assert servers.router._backend is not None and not servers.router._served_models
    servers.models["lm-studio"] = ["just-loaded"]
    assert (await hub.ask(agent="friday"))["said"] == "local answer"
    assert hub.wires() == [("lm-studio", "just-loaded")]


async def test_a_model_chosen_for_one_message_is_looked_for_too(hub, servers, monkeypatch):  # noqa: F811
    _on_disk(monkeypatch, lm=["first"], ollama=["qwen3:8b"])
    servers.up.add("lm-studio")
    await servers.router.refresh_availability()
    assert "Nothing was sent" in (await hub.ask(agent="friday", model="qwen3:8b", provider="ollama"))["said"]
    servers.up.add("ollama")
    assert (await hub.ask(agent="friday", model="qwen3:8b", provider="ollama"))["said"] == "from ollama"


async def test_messages_that_wait_together_share_one_look(hub, servers):  # noqa: F811
    import asyncio

    servers.up.add("lm-studio")
    before = len(servers.asked)
    assert await asyncio.gather(*(servers.router.look_again() for _ in range(5))) == [True] * 5
    assert len(servers.asked) - before == 6          # one look, and the one detection that it led to


@PATHS
async def test_the_change_to_a_provider_is_said_once_with_the_setting_that_stops_it(hub, servers, path):  # noqa: F811
    router = servers.router
    servers.up.add("lm-studio")
    router.gemini_api_key = "synthetic"
    await router.detect()
    assert (await hub.ask(agent="friday", path=path))["said"] == "local answer"
    servers.up.clear()
    assert await router.refresh_availability()
    first, second = await hub.ask(agent="friday", path=path), await hub.ask(agent="friday", path=path)
    assert first["said"] == second["said"] == "gemini answer"
    assert "The local model server that Nerva uses does not answer now" in notices(first) and "llm.cloud_fallback never" in notices(first)
    assert chain.GEMINI in notices(first)
    assert "The local model server that Nerva uses does not answer" not in notices(second)
    other = await hub.orch.memory.new_session("another")
    await hub.orch.memory.add_turn(other, "user", "earlier")
    assert "The local model server that Nerva uses does not answer" in notices(await hub.ask(agent="friday", path=path, session_id=other))
    servers.up.add("lm-studio")
    await router.refresh_availability()
    assert "The local model server" not in notices(await hub.ask(agent="friday", path=path))
    servers.up.clear()
    await router.refresh_availability()
    assert "The local model server that Nerva uses does not answer now" in notices(await hub.ask(agent="friday", path=path))
    settings_db.put_category("llm", {"cloud_fallback": "never"})
    router.set_cloud_fallback_mode("never")
    sent = len(hub.sent)
    await hub.ask(agent="friday", path=path)
    assert len(hub.sent) == sent                                       # what the notice advises does stop it


async def test_the_notice_of_a_provider_is_true_while_the_other_model_server_runs(hub, servers):  # noqa: F811
    """After "set default" the hub uses LM Studio alone, so a running Ollama does not answer for it."""
    settings_db.put_category("llm", {"backend_type": "lm-studio"})
    servers.up.update(("lm-studio", "ollama"))
    servers.router.gemini_api_key = "synthetic"
    await servers.router.detect()
    servers.up.discard("lm-studio")
    await servers.router.refresh_availability()
    said = notices(await hub.ask(agent="friday"))
    assert "The local model server that Nerva uses does not answer now" in said and "No model runs" not in said


async def test_the_agents_page_shows_what_answers_now_as_the_line_under_an_answer_does(hub, servers, monkeypatch):  # noqa: F811
    import httpx

    from agents.core.routers import agents_api

    async def shown(**headers):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app), base_url="http://testserver") as http:
            rows = (await http.get("/api/agents", headers=headers)).json()["agents"]
        return {row["id"]: row["answers"] for row in rows}

    assert (await shown(**OWNER))["friday"] is None                      # no server runs
    servers.up.add("lm-studio")
    servers.router.gemini_api_key = "synthetic"
    await servers.router.detect()
    now = await shown(**OWNER)
    assert now["friday"] == {"provider": "lm-studio", "model": "first", "local": True}
    assert now["athena"] == {"provider": "gemini", "model": chain.GEMINI, "local": False}
    said = await hub.ask(agent="friday")
    assert said["model_calls"] == [{"provider": now["friday"]["provider"], "model": now["friday"]["model"]}]
    monkeypatch.setattr(agents_api, "kept_apart", lambda: True)
    assert set((await shown(**OWNER)).values()) == {None}                # a guest does not learn the owner's models


async def test_a_hub_that_never_had_a_local_model_is_told_nothing(hub, servers, monkeypatch):  # noqa: F811
    router = servers.router
    router.gemini_api_key, router.had_local_model = "synthetic", False
    monkeypatch.setattr(hub.orch.run_history, "locality", lambda since=None: {"local": 0})
    await router.detect()
    assert "The local model server" not in notices(await hub.ask(agent="friday"))
    monkeypatch.setattr(hub.orch.run_history, "locality", lambda since=None: {"local": 1})     # one before the restart
    assert "The local model server that Nerva uses does not answer now" in notices(await hub.ask(agent="friday"))
