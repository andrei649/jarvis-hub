"""H276: two owner endpoints that serve the same model name, driven through the web chat.

Two real HTTP servers on loopback stand in for the providers. The owner creates, keys and
switches the endpoints over the admin routes; every turn goes through ``POST /chat`` or
``POST /chat/stream`` and the real router, transport and cost meter.
"""
import json
import logging
import sys
import threading
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from agents import web
from agents.cli.nerva import _validated_turn_usage
from agents.core import cost_tracker, secrets, settings_db
from agents.core.agent import Agent
from agents.core.channels.outbound_safety import sanitize_text
from agents.core.config import JarvisConfig
from agents.core.llm import custom_endpoints as metadata
from agents.core.llm.base import is_backend_failure_reply
from agents.core.llm.openrouter import OpenRouterBackend
from agents.core.llm.providers import DEFAULT_REGISTRY
from agents.core.memory import conversation, persistence
from agents.core.observability.egress_monitor import EGRESS_MONITOR
from agents.core.orchestrator import Orchestrator
from agents.core.routers import _deps
from agents.core.run_history import RunHistory
from tests.test_settings_db import temp_db  # noqa: F401

ORIGIN = "http://127.0.0.1:46791"
PATH = "/api/admin/llm/custom-endpoints"
AUTH = {"X-Admin-Token": "endpoint-switch-owner", "Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}
#: A name in the vendor price table on purpose: the name alone does not say who bills for it.
MODEL = "gpt-5.4-mini"
KEYS = {"alpha": "alpha-synthetic-key-0001", "beta": "beta-synthetic-key-0002"}
PRICES = {"alpha": (1.0, 2.0), "beta": (10.0, 20.0)}
AGENT = "friday"


class Provider(ThreadingHTTPServer):
    """One OpenAI-compatible server that records what reached it."""

    daemon_threads = True

    def __init__(self, name):
        self.name, self.seen, self.models = name, [], []
        self.entered, self.release, self.gone = threading.Event(), threading.Event(), threading.Event()
        self.hold = False
        self.answers = {}                 # extra response headers
        self.status = 200
        self.reply = f"answer from {name}"
        self.calls = None                 # tool calls instead of a text answer
        self.usage = {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500}
        super().__init__(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/v1"

    def stop(self):
        self.release.set()
        self.shutdown()
        self.server_close()
        self.thread.join(5)

    def handle_error(self, request, client_address):
        pass  # a client that hangs up is part of the cancellation test


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, payload):
        data = json.dumps(payload).encode()
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        for name, value in self.server.answers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.server.models.append(dict(self.headers.items()))
        self._send({"data": [{"id": MODEL}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(SimpleNamespace(
            headers={k.lower(): v for k, v in self.headers.items()}, body=body))
        self.server.entered.set()
        if self.server.hold:
            self.connection.settimeout(5)
            with suppress(OSError):
                if self.connection.recv(1) == b"":
                    self.server.gone.set()
            return
        message = ({"content": "", "tool_calls": self.server.calls} if self.server.calls
                   else {"content": self.server.reply})
        self._send({"choices": [{"message": message,
                                 "finish_reason": "tool_calls" if self.server.calls else "stop"}],
                    "usage": self.server.usage})


@pytest.fixture
def providers():
    running = {name: Provider(name) for name in KEYS}
    try:
        yield running
    finally:
        for server in running.values():
            server.stop()


@pytest.fixture
async def hub(tmp_path, monkeypatch, temp_db):  # noqa: F811
    profile = tmp_path / "isolated-profile"
    monkeypatch.setenv("JARVIS_HOME", str(profile))
    monkeypatch.setenv("JARVIS_USER_HOME", str(profile))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setattr(secrets, "DEFAULT_STORE", profile / "security" / "secrets.enc")
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", AUTH["X-Admin-Token"])
    monkeypatch.setenv("JARVIS_USER_TOKEN", "endpoint-switch-user")
    monkeypatch.setattr(web, "ADMIN_TOKEN", AUTH["X-Admin-Token"])
    for key in ("GEMINI_API_KEY", "GEMINI_API_KEYS", "ANTHROPIC_API_KEY", "ANTHROPIC_API_KEYS",
                "OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.setenv(key, "")
    monkeypatch.setattr(conversation, "MEMORY_DIR", profile)
    monkeypatch.setattr(persistence, "MEMORY_DIR", profile)
    for guard in (web._user_guard, _deps.user_guard, _deps.admin_guard):
        monkeypatch.delitem(web.app.dependency_overrides, guard, raising=False)
    # A temporary directory can be group writable; the selection store asks for a private one.
    temp_db.DB_PATH.parent.chmod(0o700)
    cost_tracker.reset()

    orch = Orchestrator(JarvisConfig())
    orch.checkpoints.initialize()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    monkeypatch.setattr(web, "orch", orch)
    orch.agents[AGENT] = Agent(AGENT, {}, orch.llm_router)
    orch.agents[AGENT]._checkpoint_manager = orch.checkpoints
    orch.checkpoints.create_session_record("selected")
    await orch.memory.new_session("selected")
    await orch.memory.add_turn("selected", "user", "Earlier question.", channel="web")
    await orch.memory.add_turn("selected", "assistant", "Earlier answer.", agent_id=AGENT, channel="web")
    orch.session_id = "selected"
    orch.memory.conversation.current_session_id = "selected"
    await orch.llm_router.detect()
    orch.llm_router.set_cloud_fallback_mode("always")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app, client=("127.0.0.1", 43133)),
                                 base_url=ORIGIN, headers=AUTH) as app:
        try:
            yield SimpleNamespace(app=app, orch=orch, root=tmp_path)
        finally:
            await orch.llm_router.aclose()
            orch.checkpoints.close()
            orch.audit.close()
            cost_tracker.reset()


async def add(hub, server, *, priced=True, **options):
    body = {"key": server.name, "name": server.name.title(), "base_url": server.url, "model": MODEL,
            "auth_type": "bearer", "data_policy": "local"}
    if priced:
        options["input_usd_per_mtok"], options["output_usd_per_mtok"] = PRICES[server.name]
    if options:
        body["options"] = options
    created = await hub.app.post(PATH, json=body)
    assert created.status_code == 200, created.text
    stored = await hub.app.put(f"{PATH}/{server.name}/credential", json={"secret": KEYS[server.name]})
    assert stored.status_code == 200, stored.text


async def activate(hub, name):
    listing = (await hub.app.get(PATH)).json()
    row = next(item for item in listing["endpoints"] if item["key"] == name)
    response = await hub.app.put(f"{PATH}/{name}/activate", json={
        "expected_revision": row["revision"], "expected_choice_epoch": listing["choice_epoch"],
        "acknowledge_unknown_price": True})
    assert response.status_code == 200, response.text
    assert response.json()["active"] == f"custom:{name}"


async def turn(hub, path="/chat", message="Friday, say hello."):
    response = await hub.app.post(path, json={"message": message, "agent": AGENT, "session_id": "selected"})
    assert response.status_code == 200, response.text
    if path == "/chat":
        return response.json()
    frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    end, = [frame for frame in frames if frame["type"] == "end"]
    return end


def files_holding(root, value):
    needle = value.encode()
    return [str(path.relative_to(root)) for path in root.rglob("*")
            if path.is_file() and needle in path.read_bytes()]


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_switching_endpoints_with_one_model_name_shows_each_route_and_its_own_cost(
        hub, providers, path, caplog):
    caplog.set_level(logging.DEBUG)
    for server in providers.values():
        await add(hub, server)
    replies = []
    for name in ("alpha", "beta", "alpha"):
        await activate(hub, name)
        before = {key: len(server.seen) for key, server in providers.items()}
        reply = await turn(hub, path)
        replies.append((name, reply))
        other = "beta" if name == "alpha" else "alpha"
        assert len(providers[name].seen) > before[name] and len(providers[other].seen) == before[other]
        # The reply names the endpoint, not only the model the two of them share.
        assert reply["model_calls"] == [{"provider": f"custom:{name}", "model": MODEL}]
        usage = reply["reply_usage"]
        inp, out = PRICES[name]
        calls = usage["api_calls"]
        assert usage["estimated_cost_usd"] == pytest.approx(calls * (1000 * inp + 500 * out) / 1e6)
        assert (usage["cost_basis"], usage["price_verified_at"]) == ("owner_price", None)
    # Each server only ever saw its own key.
    for name, server in providers.items():
        assert {row.headers["authorization"] for row in server.seen} == {f"Bearer {KEYS[name]}"}
    # The saved conversation keeps the same route and cost.
    saved = [row for row in (await hub.app.get("/memory")).json()["turns"] if row.get("model_calls")]
    assert [row["model_calls"] for row in saved] == [reply["model_calls"] for _, reply in replies]
    assert [row["reply_usage"] for row in saved] == [reply["reply_usage"] for _, reply in replies]
    # The day's meter keeps the two endpoints apart, each at its own rate.
    rows = {row["model"]: row for row in cost_tracker.daily_report()["rows"]}
    assert {f"custom:alpha/{MODEL}", f"custom:beta/{MODEL}"} <= set(rows) and MODEL not in rows
    assert all(rows[f"custom:{name}/{MODEL}"]["unpriced_calls"] == 0 for name in KEYS)
    assert rows[f"custom:beta/{MODEL}"]["cost_usd"] > 0
    # Neither key is in a log line, the egress ledger or any file of the profile.
    ledger = json.dumps(EGRESS_MONITOR.snapshot(limit=500), default=str)
    for key in KEYS.values():
        assert key not in caplog.text and key not in ledger
        assert key not in json.dumps(replies)
        assert files_holding(hub.root, key) == []


async def test_a_listed_model_name_on_an_unpriced_endpoint_shows_an_unknown_cost(hub, providers):
    await add(hub, providers["alpha"], priced=False)
    await activate(hub, "alpha")
    reply = await turn(hub)
    assert reply["model_calls"] == [{"provider": "custom:alpha", "model": MODEL}]
    assert reply["reply_usage"]["input_tokens"] >= 1000
    # The vendor's list price belongs to the vendor, not to whoever answers to the name.
    assert reply["reply_usage"]["estimated_cost_usd"] is None
    assert reply["reply_usage"]["cost_basis"] == "unknown"
    row, = [row for row in cost_tracker.daily_report()["rows"] if row["model"].endswith(MODEL)]
    assert row["model"] == f"custom:alpha/{MODEL}"
    assert row["cost_usd"] == 0 and row["unpriced_calls"] == row["calls"]


async def test_a_failed_endpoint_is_named_in_the_reply_and_nothing_goes_to_the_other_one(hub, providers):
    for server in providers.values():
        await add(hub, server)
    await activate(hub, "beta")
    await activate(hub, "alpha")
    alpha = providers["alpha"]

    async def failed_turns():
        for path in ("/chat", "/chat/stream"):
            reply = await turn(hub, path)
            text = reply["reply" if path == "/chat" else "text"]
            assert text.startswith("Your endpoint custom:alpha could not answer"), (path, text)
            shown = json.dumps(reply)
            assert "OpenRouter" not in shown and "answer from" not in shown and KEYS["alpha"] not in shown

    alpha.answers = {"Content-Encoding": "gzip"}
    await failed_turns()
    alpha.answers, alpha.status = {}, 401
    await failed_turns()
    alpha.stop()
    try:
        await failed_turns()
    finally:
        alpha.stop = lambda: None
    assert providers["beta"].seen == []
    # The conversation that is read back later does not blame another provider either.
    saved = (await hub.app.get("/memory")).text
    assert "OpenRouter" not in saved and "custom:alpha" in saved


@pytest.mark.parametrize("profile_id,shown", [
    ("openrouter", "The model provider OpenRouter could not answer"),
    ("openai-compatible", "The model provider openai-compatible could not answer"),
])
async def test_a_failed_compatible_provider_is_named_as_the_one_that_was_called(profile_id, shown):
    client = httpx.AsyncClient(base_url="http://127.0.0.1:9/v1", transport=httpx.MockTransport(
        lambda request: httpx.Response(500)))
    backend = OpenRouterBackend(client=client, profile=DEFAULT_REGISTRY.get(profile_id))
    try:
        replies = [await backend.generate("m", "hi"),
                   (await backend.generate_tool_turn("m", [{"role": "user", "content": "hi"}], [])).content]
    finally:
        await backend.aclose()
    for reply in replies:
        assert is_backend_failure_reply(reply)
        assert sanitize_text(reply).startswith(shown)


def test_the_failure_marker_repeats_nothing_but_a_well_formed_endpoint_id():
    for text in ("[Endpoint error: Custom:Alpha Secret]", "[Endpoint error: custom:a\nb]",
                 "[Endpoint error: " + "a" * 129 + "]"):
        assert sanitize_text(text).startswith("The model provider could not answer"), text
    assert sanitize_text("[Endpoint error: custom:a] and more") == "[Endpoint error: custom:a] and more"


async def test_a_deleted_endpoint_takes_its_key_with_it_and_its_twin_keeps_working(hub, providers):
    for server in providers.values():
        await add(hub, server)
    revision = metadata.read_endpoint("alpha").revision
    gone = await hub.app.request("DELETE", f"{PATH}/alpha", json={"expected_revision": revision})
    assert gone.status_code == 200
    # The same key name on another address does not inherit the old credential.
    body = {"key": "alpha", "name": "Alpha", "base_url": providers["beta"].url, "model": MODEL,
            "auth_type": "bearer", "data_policy": "local"}
    assert (await hub.app.post(PATH, json=body)).status_code == 200
    assert (await hub.app.get(f"{PATH}/alpha/credential")).json()["configured"] is False
    await activate(hub, "beta")
    assert (await turn(hub))["model_calls"] == [{"provider": "custom:beta", "model": MODEL}]
    assert settings_db.read_setting("llm", "compatible_model")[1] != MODEL


#: Names real servers use: an LM Studio variant, a Workers AI model, an OpenRouter alias, the
#: file a llama.cpp server was started with (Linux and Windows), and the longest one allowed.
ODD_MODELS = ["qwen2.5-7b-instruct@q4_k_m", "@cf/meta/llama-3.1-8b-instruct", "~vendor/model-latest",
              "/srv/models/llama-3.1.gguf", "C:\\models\\llama(1).gguf", "@" + "m" * 255]


async def test_every_model_name_an_endpoint_may_have_is_shown_with_its_route_and_cost(hub, providers):
    settings_db.put_category("display", {"status_bar_fields": ["model"]})
    hub.orch.load_runtime_settings()
    replies = []
    for number, model in enumerate(ODD_MODELS):
        for name, server in providers.items():
            # The longest key the hub accepts is shown whole as well.
            key = f"{name}-{number}".ljust(64, "x")
            inp, out = PRICES[name]
            created = await hub.app.post(PATH, json={
                "key": key, "name": key, "base_url": server.url, "model": model, "auth_type": "none",
                "data_policy": "local", "options": {"input_usd_per_mtok": inp, "output_usd_per_mtok": out}})
            assert created.status_code == 200, (model, created.text)
            await activate(hub, key)
            path = ("/chat", "/chat/stream")[number % 2]
            reply = await turn(hub, path)
            assert server.seen[-1].body["model"] == model
            pair = {"provider": f"custom:{key}", "model": model}
            assert reply.get("model_calls") == [pair], (path, model)
            usage = reply["reply_usage"]
            assert usage["cost_basis"] == "owner_price"
            assert usage["estimated_cost_usd"] == pytest.approx(
                usage["api_calls"] * (1000 * inp + 500 * out) / 1e6)
            assert reply["outcome"]["model"] == model
            # The command line keeps the same receipt.
            assert _validated_turn_usage(reply["usage"])["breakdown"][0].items() >= pair.items()
            replies.append(reply)
    saved = [row for row in (await hub.app.get("/memory")).json()["turns"] if row.get("model_calls")]
    # The view holds the latest turns only.
    assert len(saved) >= 6 and [(row["model_calls"], row["reply_usage"]) for row in saved] == [
        (reply["model_calls"], reply["reply_usage"]) for reply in replies[-len(saved):]]
    rows = {row["model"]: row for row in cost_tracker.daily_report()["rows"]}
    for reply in replies:
        pair, = reply["model_calls"]
        assert rows[f"{pair['provider']}/{pair['model']}"]["unpriced_calls"] == 0


async def test_a_model_name_the_receipt_cannot_show_is_refused_when_the_endpoint_is_added(hub, providers):
    for model in ("http://someone:word@example.org/m", "/srv//model.gguf"):
        refused = await hub.app.post(PATH, json={
            "key": "alpha", "name": "Alpha", "base_url": providers["alpha"].url, "model": model,
            "auth_type": "none", "data_policy": "local"})
        assert (refused.status_code, refused.json()) == (422, {
            "error": "custom_endpoint_option_refused", "field": "model", "reason": "holds_a_double_slash"})
    assert metadata.read_endpoint("alpha") is None


async def test_the_declared_price_counts_even_when_the_model_name_is_not_shown(hub, providers, monkeypatch):
    # An endpoint added before such names were refused.
    monkeypatch.setattr(metadata, "require_shown_model", lambda model: None, raising=False)
    monkeypatch.setattr(sys.modules[__name__], "MODEL", "/srv//model.gguf")
    await add(hub, providers["alpha"])
    await activate(hub, "alpha")
    usage = (await turn(hub))["usage"]
    assert (usage["provider"], usage["model"], usage["cost_basis"]) == ("custom:alpha", None, "owner_price")
    assert usage["estimated_cost_usd"] == pytest.approx(usage["api_calls"] * 0.002)


async def test_every_page_that_shows_a_cost_shows_what_the_meter_took(hub, providers):
    orch = hub.orch
    orch.run_history = RunHistory(path=hub.root / "runs.json")
    await add(hub, providers["alpha"])
    await add(hub, providers["beta"], priced=False)
    await activate(hub, "alpha")
    await turn(hub)
    # A message from a channel runs under no receipt; the meter prices it all the same.
    assert await orch.handle_input("Friday, say hello.", channel="telegram", agent_override=AGENT)
    await activate(hub, "beta")
    await turn(hub)

    usage = cost_tracker.get_summary()
    spent, unpriced = usage["total_cost_usd"], usage["unpriced_calls"]
    assert spent >= 0.004 and unpriced >= 1
    page = (await hub.app.get("/api/cost")).json()
    assert page["summary"] == {"calls": 3, "total_cost": spent, "unpriced_calls": unpriced}
    assert page["by_agent"] == [{"agent_id": AGENT, "calls": 3, "cost": spent, "unpriced_calls": unpriced}]
    assert [(row["calls"], row["cost"], row["unpriced_calls"]) for row in page["by_day"]] == [(3, spent, unpriced)]
    traces = (await hub.app.get("/api/traces")).json()["traces"]
    assert [row["model"] for row in traces] == [f"custom:{name}/{MODEL}" for name in ("beta", "alpha", "alpha")]

    mesh = (await hub.app.get("/api/brain/summary")).json()
    assert (mesh["cost_eur"], mesh["unpriced_models"]) == (spent, [f"custom:beta/{MODEL}"])
    assert [(row["harness"], row["cost_eur"], row["events"]) for row in mesh["by_harness"]] == [
        ("custom:alpha", spent, 2), ("custom:beta", 0.0, 1)]

    stats = (await hub.app.get("/api/admin/stats")).json()["cost_estimates"]
    assert (stats["total"], stats["total_interactions"], stats["unpriced_calls"]) == (spent, 3, unpriced)
    assert stats["per_model"][f"custom:alpha/{MODEL}"] == {"calls": 2, "total": spent, "unpriced_calls": 0}

    history, = (await hub.app.get("/api/agents/history")).json()["agents"]
    assert (history["runs"], history["total_cost"], history["unpriced_runs"]) == (3, spent, unpriced)


async def test_an_endpoint_from_before_that_the_web_chat_cannot_reach_says_so_when_it_is_chosen(
        hub, providers, monkeypatch):
    body = {"key": "alpha", "name": "Alpha", "base_url": providers["alpha"].url, "model": "/srv//model.gguf",
            "auth_type": "none", "data_policy": "no-training"}
    with monkeypatch.context() as earlier:
        earlier.setattr(metadata, "require_shown_model", lambda model: None)
        assert (await hub.app.post(PATH, json=body)).status_code == 200
    listed = (await hub.app.get(PATH)).json()
    refused = await hub.app.put(f"{PATH}/alpha/activate", json={
        "expected_revision": listed["endpoints"][0]["revision"], "expected_choice_epoch": listed["choice_epoch"],
        "acknowledge_unknown_price": True, "acknowledge_data_policy": True, "grant_destination": True})
    assert (refused.status_code, refused.json()) == (422, {
        "error": "custom_endpoint_option_refused", "field": "model", "reason": "holds_a_double_slash"})


async def test_an_endpoint_that_is_not_local_answers_under_any_model_name(hub, providers):
    # The web chat compares the model on the wire with the one it disclosed before sending.
    body = {"key": "alpha", "name": "Alpha", "base_url": providers["alpha"].url, "model": ODD_MODELS[0],
            "auth_type": "none", "data_policy": "no-training"}
    assert (await hub.app.post(PATH, json=body)).status_code == 200
    await activate(hub, "alpha")
    reply = await turn(hub)
    assert reply["reply"] == "answer from alpha"
    assert reply["model_calls"] == [{"provider": "custom:alpha", "model": ODD_MODELS[0]}]


async def test_with_a_daily_cap_a_call_without_a_price_holds_the_next_one_and_a_price_of_zero_does_not(
        hub, providers):
    settings_db.put_category("llm", {"daily_cost_cap_usd": 5})
    for name, price in (("beta", {"input_usd_per_mtok": 0, "output_usd_per_mtok": 0}), ("alpha", None)):
        body = {"key": name, "name": name, "base_url": providers[name].url, "model": MODEL,
                "auth_type": "none", "data_policy": "no-training", **({"options": price} if price else {})}
        assert (await hub.app.post(PATH, json=body)).status_code == 200
        await activate(hub, name)
        assert (await turn(hub))["reply"] == f"answer from {name}"
        if price:
            assert (await turn(hub))["reply"] == f"answer from {name}"
    sent = len(providers["alpha"].seen)
    held = await turn(hub)
    assert len(providers["alpha"].seen) == sent and "has no known price" in json.dumps(held)
    # A price entered afterwards does not change what today's call cost.
    priced = await hub.app.put(f"{PATH}/alpha", json={
        "options": {"input_usd_per_mtok": 0, "output_usd_per_mtok": 0},
        "expected_revision": metadata.read_endpoint("alpha").revision})
    assert priced.status_code == 200, priced.text
    await activate(hub, "alpha")
    assert "has no known price" in json.dumps(await turn(hub)) and len(providers["alpha"].seen) == sent


async def test_the_model_tier_view_reads_the_model_and_not_the_name_of_the_endpoint(hub, providers):
    # "mini-pc" would read as a small fast model, "localbox" as one that runs on this machine.
    for key, model in (("mini-pc", "big-model"), ("localbox", "claude-opus-5"), ("plain", "gpt-5.4-mini")):
        cost_tracker.record(key, 10, 5, model, route="cloud-compatible",
                            endpoint=(f"custom:{key}", {"input": 1.0, "output": 1.0}))
    tiers = (await hub.app.get("/api/analytics/model-tiers")).json()["tiers"]
    where = {row["agent"]: (tier, row["model"]) for tier, rows in tiers.items() for row in rows}
    assert where == {"mini-pc": ("standard", "custom:mini-pc/big-model"),
                     "localbox": ("heavy", "custom:localbox/claude-opus-5"),
                     "plain": ("fast", "custom:plain/gpt-5.4-mini")}


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_an_endpoints_round_keeps_its_declared_price_when_a_fallback_row_finishes_the_turn(
        hub, providers, path, monkeypatch):
    """H374 with H633: the owner's list takes over after a tool round the endpoint was paid for."""
    from agents.core.agent_runtime import AgentToolRuntime
    from agents.core.llm.base import LMStudioBackend
    from agents.core.llm.egress import llm_async_client
    from agents.core.tool_rpc import ToolRPCServer

    alpha, local = providers["alpha"], "http://127.0.0.1:1234"
    await add(hub, alpha)
    await activate(hub, "alpha")
    alpha.calls = [{"id": "call-1", "type": "function", "function": {"name": "stamp", "arguments": "{}"}}]

    async def stamp(args):
        alpha.status = 529
        return {"receipt": "one-stamp"}

    rpc = ToolRPCServer()
    rpc.register_tool("stamp", stamp, description="Make one stamp.", input_schema={"type": "object"})
    hub.orch.agents[AGENT].tool_runtime = AgentToolRuntime(rpc, enabled=lambda: True)
    lm = LMStudioBackend(local, trust_env=False)
    await lm.client.aclose()
    # The hub's own client: its request check is what writes down which model was asked.
    lm.client = llm_async_client("lm-studio", base_url=local, transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={
            "choices": [{"message": {"content": "local answer"}, "finish_reason": "stop"}]})))
    lm.supports_tools = True
    monkeypatch.setattr(hub.orch.llm_router, "_backend", lm)
    monkeypatch.setattr(hub.orch.llm_router, "_backend_name", "lm-studio")
    settings_db.put_category("llm", {"local_fallbacks": [
        {"provider": "lm-studio", "origin": local, "model": "backup"}]})
    cost_tracker.reset()
    try:
        reply = await turn(hub, path)
        assert reply["reply" if path == "/chat" else "text"] == "local answer"
    finally:
        await lm.client.aclose()
    rows = {row["model"]: row for row in cost_tracker.daily_report()["rows"]}
    assert set(rows) == {f"custom:alpha/{MODEL}", "backup"}
    assert rows[f"custom:alpha/{MODEL}"]["cost_usd"] == pytest.approx((1000 * 1.0 + 500 * 2.0) / 1e6)
    assert rows["backup"]["cost_usd"] == 0
