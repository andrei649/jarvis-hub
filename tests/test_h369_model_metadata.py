"""H369: a model's context window and price come from a checked list, also offline and when it is old.

The hub, its routes, the web chat, the cost meter and the scheduler's job are real. models.dev is a
stand-in at the transport of its one request, and OpenRouter is a server on loopback. "Nova" is in
the stand-in only: neither the shipped list nor a table in the code has it.
"""
import json
import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from agents.cli import model_picker
from agents.core import cost_tracker, runtime_commands, safe_mode, session_runtime, settings_db
from agents.core.agent_runtime import AgentToolRuntime
from agents.core.llm import cost_estimator, model_catalog, model_facts, vision_catalog
from agents.core.llm.anthropic import ClaudeBackend
from agents.core.llm.effective_window import resolve_effective_window
from agents.core.llm.job_selection import (
    apply_selection,
    reply_share,
    selected_window,
    selection_scope,
)
from agents.core.llm.providers import DEFAULT_REGISTRY
from agents.core.llm.selection_guards import Choice, cost_guard
from agents.core.scheduler_service import SchedulerService
from agents.core.tool_rpc import ToolRPCServer
from tests.test_h208_selected_model_proof import choose, clean, save  # noqa: F401
from tests.test_h276_endpoint_switch import AGENT, Provider, hub, turn  # noqa: F401
from tests.test_h359_model_catalog import cli_for, entry, home, models_dev, public  # noqa: F401
from tests.test_settings_db import temp_db  # noqa: F401
from tests.test_tool_loop_result_spill import _Backend, _run, _server, _tool_messages

CATALOG, METER = "/api/llm/catalog", "/sessions/selected/context"
NOVA, LONG = "acme/nova-1", "acme/long-1"
READS, WRITES = 300_000, 20_000


def dearer(size, paid_in, paid_out, **more):
    return {"input": paid_in, "output": paid_out, "tier": {"type": "context", "size": size}, **more}


HAIKU = {"input": 0.1, "output": 0.5, "cache_read": 0.01, "tiers": [dearer(100_000, 0.5, 2.5, cache_read=0.05)]}


def listed(**providers):
    """The stand-in's document, with Nova at OpenRouter."""
    body = public()
    body["openrouter"]["models"][NOVA] = entry(
        "Nova 1", "nova", "2027-01-01", limit={"context": 428_000, "input": READS, "output": WRITES},
        cost={"input": 2, "output": 10, "cache_read": 0.5})
    for provider, models in providers.items():
        body.setdefault(provider, {"models": {}})["models"].update(models)
    return body


def usage(prompt, output):
    return {"prompt_tokens": prompt, "completion_tokens": output, "total_tokens": prompt + output}


async def nova_answers(hub, server, monkeypatch, model=NOVA):  # noqa: F811
    """The owner has a key for OpenRouter, which is *server*, and chose *model* there."""
    monkeypatch.setitem(DEFAULT_REGISTRY._profiles, "openrouter", replace(
        DEFAULT_REGISTRY.get("openrouter"), default_base_url=server.url, data_policy="no-training"))
    monkeypatch.setattr(model_catalog, "CATALOG_KEYS", {
        **model_catalog.CATALOG_KEYS, "openrouter": ("openrouter", "openrouter.ai")})
    monkeypatch.setattr(hub.app._transport.app.state, "runtime_profile", ("default", "default"), raising=False)
    await save(hub, "model.openrouter", "or-synthetic-key-0000000000-369")
    await choose(hub, "openrouter", model)


def refused(_request):
    raise httpx.ConnectError("offline")


@pytest.fixture
def nova(models_dev):  # noqa: F811
    models_dev.answer = lambda: httpx.Response(200, json=listed())
    return models_dev


@pytest.fixture(autouse=True)
def forgotten(monkeypatch):
    """What this module keeps between calls is each test's own."""
    monkeypatch.setattr(model_catalog, "_loaded", None)
    monkeypatch.setattr(model_catalog, "_wait_until", 0.0)
    monkeypatch.setattr(model_catalog, "KEEP_BELOW", 0.0)            # the stand-in's small list stands alone
    session_runtime.use_store(None)                                  # which model a conversation chose
    yield
    session_runtime.use_store(None)


def days_later(monkeypatch, days):
    monkeypatch.setattr(model_catalog, "_now", lambda: datetime.now(UTC) + timedelta(days=days))


def ledger():
    return cost_tracker.daily_report()


# ── a turn ───────────────────────────────────────────────────────────────────────

async def test_a_new_models_window_and_price_are_used_offline_after_a_restart_and_when_old(
        hub, nova, monkeypatch):  # noqa: F811
    server = Provider("openrouter")
    try:
        await nova_answers(hub, server, monkeypatch)
        settings_db.put_category("llm", {"daily_cost_cap_usd": 5})
        # Long messages stay whole while the model can read them: no fixed budget besides its window.
        settings_db.put_category("memory", {"context_compression": True, "compression_max_tokens": 0,
                                            "context_window": 40})
        hub.orch.load_runtime_settings()
        note = "a long note " * 8000 + "LAST-WORDS"
        await hub.orch.memory.add_turn("selected", "user", note, channel="web")
        await hub.orch.memory.add_turn("selected", "assistant", "A long answer. " * 6000, agent_id=AGENT, channel="web")

        assert (await hub.app.post(f"{CATALOG}/refresh")).status_code == 200
        nova.answer = lambda: refused(None)                       # from here on there is no network
        asked = len(nova.asked)

        async def answered(checked):
            model_catalog._loaded = None                          # what a restart forgets
            server.seen.clear()
            before = ledger()["today_usd"]
            reply = await turn(hub)
            assert reply["reply"] == server.reply, reply
            body = server.seen[-1].body
            assert body["model"] == NOVA
            usage = reply["reply_usage"]
            assert (usage["cost_basis"], usage["price_verified_at"]) == ("price_table", checked)
            assert usage["estimated_cost_usd"] == pytest.approx(0.007)
            # 1,000 tokens in at $2 and 500 out at $10 per million.
            assert ledger()["today_usd"] - before == pytest.approx(0.007)
            assert ledger()["today_unpriced_calls"] == 0          # so the daily limit lets the next one through
            return (await hub.app.get(CATALOG, params={"provider": "openrouter", "name": NOVA})).json()

        today = datetime.now(UTC).date().isoformat()
        view = await answered(today)
        assert (view["origin"], view["stale"], view["age_days"], view["automatic"]) == ("refreshed", False, 0, False)
        days_later(monkeypatch, 45)
        view = await answered(today)
        assert (view["origin"], view["stale"], view["age_days"]) == ("refreshed", True, 45)
        code, out, _err = await cli_for(hub)("--find", "nova 1")
        assert code == 0 and "It may be out of date" in out
        failed = await hub.app.post(f"{CATALOG}/refresh")
        assert failed.status_code == 502 and "stays in use" in failed.json()["detail"]
        await answered(today)
        assert len(nova.asked) == asked + 1                       # the owner's own; no turn asked

        # A channel's turn takes its conversation along: all of it fits.
        server.seen.clear()
        said = await hub.orch.handle_input("Friday, and now?", channel="voice", agent_override=AGENT, session_id="selected")
        assert said == server.reply
        assert note in str(server.seen[-1].body["messages"])

        # A conversation with a model of its own is measured, and cut, by that model's size.
        settings_db.put_category("llm", {"chat_cloud_models": True})
        hub.orch.load_runtime_settings()
        said = (await turn(hub, message=f"/model openrouter:{NOVA}"))["reply"]
        assert f"checked {today}" in said, said
        meter = await hub.app.get(METER)
        assert meter.json()["window"] == READS, meter.text
        with session_runtime.peek(hub.orch, channel="web", session="selected"):
            assert hub.orch._compaction_policy().window(NOVA) == READS

        # Damaged: the list that shipped and the small default answer, and the unknown price is said.
        saved = model_catalog._saved_path()
        saved.write_bytes(saved.read_bytes()[:-300])
        server.seen.clear()
        said = await hub.orch.handle_input("Friday, and now?", channel="voice", agent_override=AGENT, session_id="selected")
        assert said == server.reply and note not in str(server.seen[-1].body["messages"])         # cut: at most its ends
        assert ledger()["today_unpriced_calls"] == 1
        view = (await hub.app.get(CATALOG)).json()
        assert view["origin"] == "shipped" and "cannot be used" in view["problem"]
        server.seen.clear()
        await turn(hub)
        assert server.seen == []                                  # a limit cannot count what has no price
    finally:
        server.stop()


async def test_a_long_request_costs_its_higher_price_in_the_ledger_on_the_receipt_and_for_the_daily_limit(
        hub, models_dev, monkeypatch):  # noqa: F811
    # As Claude Haiku 5.5 is listed: five times the price above 100,000 tokens.
    models_dev.answer = lambda: httpx.Response(200, json=listed(openrouter={LONG: entry(
        "Long 1", "nova", "2027-01-01", limit={"context": 1_000_000}, cost=HAIKU)}))
    server = Provider("openrouter")
    try:
        assert (await hub.app.post(f"{CATALOG}/refresh")).status_code == 200
        await nova_answers(hub, server, monkeypatch, LONG)
        settings_db.put_category("llm", {"daily_cost_cap_usd": 0.10})
        hub.orch.load_runtime_settings()

        async def cost(path="/chat"):
            before, asked = ledger()["today_usd"], len(server.seen)
            reply = await turn(hub, path)
            assert len(server.seen) > asked, reply
            assert reply["reply_usage"]["cost_basis"] == "price_table"
            counted = ledger()
            assert counted["today_unpriced_calls"] == 0
            assert counted["today_usd"] - before == pytest.approx(reply["reply_usage"]["estimated_cost_usd"])
            return pytest.approx(counted["today_usd"] - before)

        server.usage = usage(100_000, 1_000)
        assert await cost() == 0.0105

        # Two requests of one reply, each a short one: their sum is not a long request.
        async def stamp(_args):
            server.calls, server.usage = None, usage(90_000, 1_000)
            return {"receipt": "one-stamp"}

        rpc = ToolRPCServer()
        rpc.register_tool("stamp", stamp, description="Make one stamp.", input_schema={"type": "object"})
        hub.orch.agents[AGENT].tool_runtime = AgentToolRuntime(rpc, enabled=lambda: True)
        server.calls = [{"id": "call-1", "type": "function", "function": {"name": "stamp", "arguments": "{}"}}]
        server.usage, asked = usage(60_000, 1_000), len(server.seen)
        assert await cost("/chat/stream") == 0.016 and len(server.seen) == asked + 2

        server.usage = usage(300_000, 2_000)
        assert await cost() == 0.155                              # 0.031 by the price of a short one
        asked = len(server.seen)
        assert "daily cloud limit was reached" in json.dumps(await turn(hub)).lower() and len(server.seen) == asked
    finally:
        server.stop()


@pytest.mark.parametrize("backend_id,whole", [("openrouter", True), ("lm-studio", False)])
async def test_the_tool_loop_keeps_the_results_a_listed_model_can_read(home, nova, backend_id, whole):  # noqa: F811
    assert (await model_catalog.refresh())["ok"]
    backend = _Backend(tool_calls=6)
    backend.profile = SimpleNamespace(id=backend_id)
    runtime = AgentToolRuntime(_server(40_000), enabled=lambda: True, max_result_bytes=50_000)
    assert await _run(runtime, backend, model=NOVA) == "done"
    # 60,000 tokens of results. The same name on the owner's own server is not the vendor's model.
    kept = [len(row["content"]) > 40_000 for row in _tool_messages(backend)]
    assert len(kept) == 6 and all(kept) is whole


async def test_a_job_pinned_to_a_listed_model_asks_for_no_longer_answer_than_the_model_writes(home, models_dev):  # noqa: F811
    models_dev.answer = lambda: httpx.Response(200, json=listed(anthropic={
        "nova-9": entry("Nova 9", "nova", "2027-01-01", limit={"context": 1_000_000, "output": WRITES})}))
    assert (await model_catalog.refresh())["ok"]
    backend = ClaudeBackend("synthetic")
    try:
        with selection_scope({"model": "nova-9"}):                # no table in the code knows this name
            apply_selection(SimpleNamespace(), "athena", backend, "claude-sonnet-4-6", "claude")
            assert selected_window("nova-9") == 1_000_000
            assert reply_share(1_000_000) == WRITES and reply_share(8_000) == 2_000
    finally:
        await backend.aclose()


@pytest.mark.parametrize("cost,prices", [
    (HAIKU, {100_000: 0.1, 100_001: 0.5, 900_000: 0.5}),
    ({"input": 1, "output": 2, "tiers": [dearer(256_000, 4, 8), dearer(32_001, 2, 4)]},      # in any order
     {32_000: 1, 32_001: 2, 256_000: 2, 256_001: 4}),
    ({"input": 1, "output": 2, "context_over_200k": {"input": 2, "output": 4}}, {200_000: 1, 200_001: 2}),
    # There is a higher price and it cannot be read: up to where one can start, the price is known.
    ({"input": 1, "output": 2, "tiers": [dearer("200k", 2, 4)]}, {32_000: 1, 32_001: None}),
    ({"input": 1, "output": 2, "tiers": [dearer(200_000, None, 4)]}, {32_000: 1, 32_001: None}),
    ({"input": 1, "output": 2, "tiers": [dearer(200_000, 0, 0)]}, {32_000: 1, 32_001: None}),
    ({"input": 1, "output": 2, "tiers": [dearer(9_000, 2, 4), dearer(9_000, 3, 4)]}, {32_000: 1, 32_001: None}),
    ({"input": 1, "output": 2, "tiers": [{"input": 2, "output": 4, "tier": {"type": "hour", "size": 9}}]}, {32_001: None}),
    ({"input": 1, "output": 2, "tiers": 7}, {32_000: 1, 32_001: None}),
    ({"input": 1, "output": 2, "context_over_200k": 7}, {32_000: 1, 32_001: None}),
    ({"input": 1, "output": 2, "tiers": []}, {900_000: 1}),
], ids=["one", "two", "older-form", "size", "half", "zero", "twice", "other-kind", "number", "older-number", "none"])
def test_the_size_of_a_request_chooses_its_price_and_a_price_nobody_can_read_is_never_the_lower_one(
        lists, cost, prices):
    lists({"nova-9": {"cost": cost}})
    held = model_catalog.current()
    saved = model_catalog.parse(model_catalog.dump(held.as_of, held.providers), "refreshed")
    assert saved.providers == held.providers                      # the file keeps all of it
    for size, price in prices.items():
        row = cost_estimator.price_row("anthropic", "nova-9", size)
        assert (row and row["input"]) == price, size
        assert cost_tracker._price_for("nova-9", "claude", "anthropic", size) == row


def test_tokens_that_belong_to_no_counted_request_have_the_price_of_the_longest_they_can_be_in(lists):
    lists({"nova-9": {"cost": HAIKU}})
    cost_tracker.reset()

    def cost(inputs, outputs, *requests):
        row = cost_tracker.record("athena", inputs, outputs, model="nova-9", route="claude", endpoint="anthropic",
                                  requests=requests)
        return pytest.approx(row["cost_usd"]), row["priced"]

    assert cost(300_000, 2_000) == (0.155, True)                  # nobody said how many requests
    assert cost(180_000, 0, (90_000, 0), (90_000, 0)) == (0.018, True)
    assert cost(300_000, 2_000, (200_000, 1_000)) == (0.155, True)               # 100,000 more, unnamed
    assert cost(100, 0, (90_000, 0), (90_000, 0)) == (0.00001, True)             # counts that do not fit are left
    # A request without a price makes the call one without a known cost; the rest of it still counts.
    lists({"nova-9": {"cost": {**HAIKU, "tiers": 7}}})
    assert cost(140_000, 0, (20_000, 0), (120_000, 0)) == (0.002, False)
    assert ledger()["today_unpriced_calls"] == 1
    cost_tracker.reset()


def test_a_model_of_nervas_table_that_the_list_does_not_have_has_no_price_for_a_very_long_request(lists):
    lists({"nova-9": {}})
    for model in ("claude-sonnet-4-5", "claude-opus-99"):         # in the table; and by its family only
        short = cost_tracker._price_for(model, "claude", "anthropic", 200_000)
        assert short["input"] > 0 and cost_tracker._price_for(model, "claude", "anthropic", 200_001) is None
    lists({"gemini-2.5-pro": {}}, provider="gemini")              # listed without its second price
    assert cost_estimator.price_row("gemini", "gemini-2.5-pro", 200_000)["input"] == 2
    assert cost_estimator.price_row("gemini", "gemini-2.5-pro", 200_001) is None


# ── which source speaks ──────────────────────────────────────────────────────────

@pytest.fixture
def lists(monkeypatch, home):  # noqa: F811
    """A list in use whose rows, date and origin a test sets."""
    def use(rows, *, as_of="2027-06-01T00:00:00+00:00", origin="refreshed", provider="anthropic"):
        key = model_catalog.CATALOG_KEYS[provider][0]
        models = tuple(model_catalog._entry(key, name, entry(name, "nova", "2027-01-01", **more))
                       for name, more in rows.items())
        monkeypatch.setattr(model_catalog, "current", lambda: model_catalog.Catalog(as_of, origin, {provider: models}))
    return use


def test_the_source_that_was_read_last_says_the_price_also_when_it_is_the_list_that_ships(lists):
    own = cost_estimator.MODELS["claude-sonnet-4-6"]
    rows = {"claude-sonnet-4-6": {"cost": {"input": 1, "output": 4}}, "nova-9": {"cost": {"input": 7, "output": 9}}}

    def said(model):
        row = cost_estimator.price_row("anthropic", model)
        shown = model_facts.facts("anthropic", model)
        metered = cost_tracker._price_for(model, "claude", "anthropic")
        # What is shown, what the ledger counts and what the receipt says are one price.
        assert (shown["input_usd"], shown["output_usd"], shown["price_checked"]) == (
            row["input"], row["output"], row["checked"]) and metered == row
        return row["input"], row["output"], row["checked"]

    for origin in ("refreshed", "shipped"):
        lists(rows, origin=origin)
        assert said("claude-sonnet-4-6") == (1, 4, "2027-06-01") and said("nova-9") == (7, 9, "2027-06-01")
    lists(rows, as_of="2026-01-01T00:00:00+00:00")                # older than the table
    assert said("claude-sonnet-4-6") == (own["input"], own["output"], cost_estimator.PRICES_VERIFIED)


@pytest.mark.parametrize("cost", [
    {}, {"input": 0, "output": 0}, {"input": -1, "output": 5}, {"input": 5}, {"input": "5", "output": 5},
    {"input": True, "output": 5}, {"input": math.inf, "output": 5}, {"input": math.nan, "output": 5},
], ids=["none", "plan", "negative", "half", "text", "bool", "infinite", "nan"])
def test_a_price_that_is_not_one_stays_unknown_and_never_free(lists, cost):
    lists({"nova-9": {"cost": cost}, "gpt-5.4": {"cost": cost}})
    assert cost_estimator.price_row("anthropic", "nova-9") is None
    assert cost_tracker._price_for("nova-9", "claude", "anthropic") is None
    assert model_facts.facts("anthropic", "nova-9")["input_usd"] is None
    # On the owner's machine the same name is free, whatever a list says.
    assert cost_tracker._price_for("nova-9", "local", "")["input"] == 0


@pytest.mark.parametrize("limit,reads", [
    ({"context": 1_000_000}, 1_000_000), ({"context": 400_000, "input": 272_000}, 272_000),
    ({"context": 0}, None), ({"context": -5}, None), ({"context": "9"}, None), ({"context": True}, None),
    ({"context": 12}, None), ({"context": 10**12}, None), ({}, None)])
def test_a_window_that_is_not_one_gives_way_to_the_small_default(lists, limit, reads):
    lists({"nova-9": {"limit": limit}})
    window = resolve_effective_window(SimpleNamespace(profile=SimpleNamespace(id="anthropic")), "nova-9")
    assert (window.tokens, window.listed) == (None, reads)        # planned with, never claimed as measured
    assert window.working("nova-9") == (reads or 32_000)


def test_what_the_server_reports_and_an_address_of_the_owners_own_go_before_the_list(lists, monkeypatch):
    lists({NOVA: {}}, provider="openrouter")
    backend = SimpleNamespace(profile=SimpleNamespace(id="openrouter"), context_window=lambda _model: 65_536)
    assert resolve_effective_window(backend, NOVA).working(NOVA) == 65_536
    assert model_catalog.window("openrouter", NOVA) == 200_000 and cost_estimator.price_row("openrouter", NOVA)
    monkeypatch.setenv("OPENROUTER_BASE_URL", "http://127.0.0.1:9/v1")
    assert model_catalog.window("openrouter", NOVA) is None and cost_estimator.price_row("openrouter", NOVA) is None


def test_an_expensive_new_model_is_asked_about_before_it_is_chosen(lists):
    lists({"nova-9": {"cost": {"input": 20, "output": 90}}, "nova-8": {"cost": {"input": 1, "output": 2}}})
    assert "$90/M output" in str(cost_guard(Choice("llm.claude_model", "anthropic", "nova-9")).message)
    assert cost_guard(Choice("llm.claude_model", "anthropic", "nova-8")) is None
    # Cheap at first, and not once the chat is long.
    lists({"nova-7": {"cost": {"input": 10, "output": 30, "tiers": [dearer(200_000, 20, 90)]}}})
    said = str(cost_guard(Choice("llm.claude_model", "anthropic", "nova-7")).message)
    assert "$30/M output" in said and "$90 for a request above 200,000 tokens" in said


async def test_the_terminal_the_chat_and_the_model_list_say_the_higher_price_of_a_long_request(lists):
    lists({"nova-9": {"cost": HAIKU}})
    words = "$0.1 in, $0.5 out per million tokens; above 100,000 tokens $0.5 in, $2.5 out"
    about = model_facts.facts("anthropic", "nova-9")
    assert about["long_prices"] == [{"above_tokens": 100_000, "input_usd": 0.5, "output_usd": 2.5}]
    offer = model_catalog.find("anthropic:nova")["models"][0]["offers"][0]
    assert words in model_picker._offer_line(offer) and words in model_picker._about_line(about)
    assert words in runtime_commands._price_words({"provider": "anthropic", "model": "nova-9"})


# ── keeping it up to date ────────────────────────────────────────────────────────

async def test_the_daily_read_is_off_until_the_owner_turns_it_on_and_then_comes_to_rest(
        home, temp_db, nova, monkeypatch):  # noqa: F811
    jobs = {}
    scheduler = SimpleNamespace(add_job=lambda job, *_a, id, **_k: jobs.__setitem__(id, job))
    SchedulerService(SimpleNamespace(heartbeat_scheduler=SimpleNamespace(
        scheduler=scheduler))).schedule_model_catalog_refresh()
    tick = jobs["model-catalog-refresh"]
    days_later(monkeypatch, 2)
    assert await tick() == {"skipped": True, "reason": "off"} and nova.asked == []

    settings_db.put_category("llm", {"model_catalog_refresh": True})
    monkeypatch.setenv("JARVIS_SAFE_MODE", "1")
    assert safe_mode.enabled() and (await tick())["reason"] == "off" and nova.asked == []
    monkeypatch.delenv("JARVIS_SAFE_MODE")

    good, nova.answer = nova.answer, lambda: refused(None)
    before = model_catalog.current()
    assert (await tick())["ok"] is False and model_catalog.current() is before
    assert (await tick())["reason"] == "waiting" and len(nova.asked) == 1

    def wait_is_over():
        monkeypatch.setattr(model_catalog, "_wait_until", 0.0)

    nova.answer = good
    wait_is_over()
    assert (await tick())["ok"] and model_catalog.window("openrouter", NOVA) == READS
    assert (await tick())["reason"] == "fresh" and len(nova.asked) == 2
    days_later(monkeypatch, 3.5)
    later = model_catalog.time.monotonic() + model_catalog.RETRY_SECONDS + 60
    with monkeypatch.context() as patch:                          # the clock jumped, and a day has not passed:
        patch.setattr(model_catalog, "time", SimpleNamespace(monotonic=lambda: later))
        assert (await tick())["reason"] == "waiting"              # longer than after a failed read
    wait_is_over()
    assert (await tick())["ok"] and len(nova.asked) == 3
    # A list dated in the future, from a clock that was wrong, is read again and not trusted for a year.
    days_later(monkeypatch, 300)
    wait_is_over()
    assert (await tick())["ok"] and len(nova.asked) == 4
    days_later(monkeypatch, 1)
    assert model_catalog.summary()["stale"] is True and model_catalog.summary()["age_days"] == 0
    wait_is_over()
    assert (await tick())["ok"] and model_catalog.summary()["stale"] is False


async def test_with_a_clock_behind_the_shipped_list_nothing_is_read_and_the_reason_is_said(home, models_dev, monkeypatch):  # noqa: F811
    shipped = model_catalog.current()
    monkeypatch.setattr(model_catalog, "_now", lambda: datetime.fromisoformat(shipped.as_of) - timedelta(days=4))
    for reason in ("ok", "reason", "reason"):
        said = await model_catalog.refresh_when_due()
        assert reason in said and not said.get("ok")
    assert models_dev.asked == [] and model_catalog.current() is shipped
    said = await model_catalog.refresh()
    assert said["ok"] is False and "clock" in said["detail"] and shipped.as_of[:10] in said["detail"]


async def test_rows_kept_from_an_earlier_read_keep_the_day_they_were_read(home, models_dev, monkeypatch):  # noqa: F811
    shipped = model_catalog.current()
    model = next(m.id for m in shipped.models("anthropic") if m.input_usd and not m.status)
    monkeypatch.setattr(model_catalog, "KEEP_BELOW", 1e-6)        # only a provider without any row keeps its old ones
    without = {name: rows for name, rows in listed().items() if name != "anthropic"}
    models_dev.answer = lambda: httpx.Response(200, json=without)
    for days in (100, 200):                                       # kept once, and then once more
        days_later(monkeypatch, days)
        assert "anthropic" in (await model_catalog.refresh())["kept"]
        monkeypatch.setattr(model_catalog, "_loaded", None)
        held = model_catalog.current()
        assert held.as_of[:10] == model_catalog._now().date().isoformat() != shipped.as_of[:10]
        assert cost_estimator.price_row("anthropic", model)["checked"] == shipped.as_of[:10]
        assert cost_estimator.price_row("openrouter", NOVA)["checked"] == held.as_of[:10]
        offers = model_catalog.find(f"anthropic:{model}")["models"][0]["offers"]
        assert offers[0]["read"] == shipped.as_of[:10]
        assert f"read {shipped.as_of[:10]}" in model_picker._offer_line(offers[0], held.as_of[:10])
        assert "read 20" not in model_picker._offer_line(offers[0], shipped.as_of[:10])
    # A release that ships a newer list than those rows brings its own.
    newer = datetime.now(UTC) + timedelta(days=150)
    replacement = home / "shipped.json"
    replacement.write_bytes(model_catalog.dump(newer.isoformat(), shipped.providers))
    monkeypatch.setattr(model_catalog, "BUNDLED", replacement)
    held = model_catalog.current()
    assert held.origin == "refreshed" and held.read_at("anthropic") == newer.isoformat() != held.read_at("openrouter")
    # The older date is part of what the checksum covers.
    saved = model_catalog._saved_path().read_bytes()
    kept = json.loads(saved)["kept"]["anthropic"]
    with pytest.raises(model_catalog.CatalogInvalid, match="checksum"):
        model_catalog.parse(saved.replace(kept.encode(), b"2027-01-01T00:00:00+00:00", 1), "refreshed")


async def test_a_list_saved_by_an_earlier_version_is_still_read(home, nova):  # noqa: F811
    assert (await model_catalog.refresh())["ok"]
    held = model_catalog.current()
    rows = {provider: [model_catalog._row(model)[:12] for model in models] for provider, models in held.providers.items()}
    saved = {"schema": 1, "as_of": held.as_of, "providers": rows, "sha256": model_catalog._digest(held.as_of, rows)}
    old = model_catalog.parse(json.dumps(saved).encode(), "refreshed").get("openrouter", NOVA)
    assert (old.context, old.input_usd, old.cached_usd, old.prompt_limit, old.long_prices) == (428_000, 2, None, 0, None)
    # Such a list never said where a higher price starts, so the price of a long request is not known.
    saved_path = model_catalog._saved_path()
    saved_path.write_bytes(json.dumps(saved).encode())
    assert model_catalog.current().origin == "refreshed"
    assert cost_estimator.price_row("openrouter", NOVA, 32_000)["input"] == 2
    assert cost_estimator.price_row("openrouter", NOVA, 32_001) is None


def test_the_shipped_list_knows_the_windows_and_prices_the_code_tables_do_not(home):  # noqa: F811
    """The list that ships is what an install that never goes online has."""
    held = model_catalog.current()
    for provider in ("anthropic", "openai-responses", "gemini", "openrouter", "deepseek", "xai"):
        newest = max((m for m in held.models(provider) if m.input_usd and not m.status), key=lambda m: m.released)
        assert model_catalog.window(provider, newest.id) >= 32_000, newest.id
        assert cost_estimator.price_row(provider, newest.id)["output"] > 0, newest.id
    # Some of them ask more for a long request, and the list says from which size.
    dearer_ones = [(p, m) for p in held.providers for m in held.models(p) if m.long_prices]
    assert len(dearer_ones) > 50 and all(m.long_prices is not None for p in held.providers for m in held.models(p))
    for provider, m in dearer_ones:
        assert m.long_prices[0][0] >= model_catalog.FLAT_UP_TO, m.id
        above, paid_in, paid_out, _cached = m.long_prices[-1]
        if m.input_usd:
            row = cost_estimator.price_row(provider, m.id, above + 1)
            assert (row["input"], row["output"]) == (paid_in, paid_out), m.id
