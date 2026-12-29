"""H680: Ramp Router and Tencent TokenPlan, off until a key, driven through the owner's routes.

Two real loopback servers speak the vendors' dialects (Responses with a model list per account;
Anthropic Messages). The shipped declarations are used as they are, except for the address, which
one test pins to the vendors' own.
"""
import json
import threading
from contextlib import suppress
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from agents.core import settings_db
from agents.core.llm import live_models, provider_probe, request_context
from agents.core.llm.backend_factory import construct_backend
from agents.core.llm.catalog_identity import PICKS
from agents.core.llm.hybrid_router import LocalBackendUnavailableError
from agents.core.llm.model_catalog import about, current, offered, picks
from agents.core.llm.providers import (
    DEFAULT_REGISTRY,
    compatible_choices,
    get_profile,
    provider_catalog,
)
from agents.core.llm.ramp_router import _warming
from agents.core.llm.tool_protocol import ToolSpec
from agents.core.llm.vision_main import selected_main_config
from agents.core.observability.egress_monitor import EGRESS_MONITOR
from agents.core.runtime_commands import choose_model
from tests.test_h208_selected_model_proof import BASE, choose, clean, listed, prove, save  # noqa: F401
from tests.test_h276_endpoint_switch import AGENT, hub, turn  # noqa: F401
from tests.test_settings_db import temp_db  # noqa: F401

RAMP, TENCENT = "router", "tencent-tokenplan"
KEYS = {RAMP: "ramp-synthetic-key-00000001", TENCENT: "tokenplan-synthetic-key-01"}
NAMES = ("RAMP_ROUTER_API_KEY", "ROUTER_API_KEY", "TOKENPLAN_API_KEY")
MODELS = {"data": [
    {"id": "openai/deep-1", "router": {"capabilities": {"reasoning": {
        "supported": True, "efforts": [{"value": "high"}, {"value": "low"}, {"value": "galactic"}]}}}},
    {"id": "acme/plain-1", "router": {"capabilities": {"reasoning": {"supported": False}}}},
    {"id": "acme/silent-1"}, {"id": "openai/deep-1"}, {"id": 7}, {"id": "two words"}, "junk"]}


class Vendor(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, dialect):
        self.dialect, self.seen, self.lists, self.status, self.calls = dialect, [], [], 200, None
        super().__init__(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/v1"

    def answer(self, body):
        if self.dialect == RAMP:
            output = [{"type": "reasoning", "summary": []}]              # a vendor without encrypted reasoning
            output += [{"type": "function_call", **call} for call in self.calls or []] or [
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "answer from ramp"}]}]
            return {"status": "completed", "output": output, "usage": {"input_tokens": 10, "output_tokens": 5}}
        return {"content": [{"type": "text", "text": "answer from tencent"}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 10, "output_tokens": 5}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, payload, status):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        with suppress(OSError):
            self.wfile.write(data)

    def do_GET(self):
        self.server.lists.append(self.headers.get("Authorization"))
        known = self.headers.get("Authorization") == f"Bearer {KEYS[self.server.dialect]}"
        self._send(MODELS if known else {"error": {"message": "Invalid API key."}}, 200 if known else 401)

    def _stream(self, whole):
        if self.server.dialect == RAMP:
            text = whole["output"][-1]["content"][0]["text"]
            events = [{"type": "response.output_text.delta", "delta": part} for part in (text[:4], text[4:])]
            events.append({"type": "response.completed", "response": whole})
        else:
            events = [{"type": "message_start", "message": {"usage": {"input_tokens": 10}}},
                      *({"type": "content_block_delta", "delta": {"type": "text_delta", "text": part}}
                        for part in ("answer ", "from tencent")),
                      {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 5}},
                      {"type": "message_stop"}]
        data = "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(SimpleNamespace(
            path=self.path, headers={k.lower(): v for k, v in self.headers.items()}, body=body))
        if body.get("stream") and self.server.status == 200:
            return self._stream(self.server.answer(body))
        self._send(self.server.answer(body) if self.server.status == 200 else {"error": {"message": "no"}}, self.server.status)


@pytest.fixture
def vendors(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    for name in NAMES:
        monkeypatch.setenv(name, "")
        monkeypatch.setenv(name + "S", "")
    running = {name: Vendor(name) for name in (RAMP, TENCENT)}
    for name, server in running.items():
        monkeypatch.setitem(DEFAULT_REGISTRY._profiles, name, replace(get_profile(name), default_base_url=server.url))
    provider_probe.reset()
    yield running
    for server in running.values():
        server.shutdown()
        server.server_close()
        server.thread.join(5)
    provider_probe.reset()


async def test_each_profile_is_off_until_its_key_then_answers_chats_in_its_vendors_dialect(hub, vendors):  # noqa: F811
    async def cards():
        rows = (await hub.app.get(BASE)).json()["integrations"]
        return {row["name"]: row for row in rows if row["name"] in vendors}

    before = await cards()
    assert {(row["status"], row["key"]["set"]) for row in before.values()} == {("not_set_up", False)}
    assert before[RAMP]["models"] == [] and before[TENCENT]["facts"]["host_country"] == "China (mainland)"
    refused = await hub.app.post(f"{BASE}/model.{RAMP}/try", json={"model": "openai/deep-1", "send": True})
    assert refused.status_code == 409 and "No key is set for Ramp Router" in refused.json()["detail"]
    assert settings_db.get_value("llm", "compatible_provider", "") == ""
    assert all(not server.seen and not server.lists for server in vendors.values())     # no key: nobody is asked

    wire = {RAMP: ("/v1/responses", "openai/deep-1", "answer from ramp"),
            TENCENT: ("/v1/messages", "hy4", "answer from tencent")}
    for name, (path, model, said) in wire.items():
        await save(hub, f"model.{name}", KEYS[name])
        checked = (await hub.app.post(f"{BASE}/model.{name}/test", json={})).json()["test"]
        assert checked["verdict"] in ("ok", "not_proven"), checked
        # The vendor's data handling is unknown, so choosing it asks first.
        asked = await hub.app.post(f"{BASE}/model.{name}/use", json={"model": model})
        assert asked.status_code == 409 and "acknowledge_training" in asked.json()["needs"], asked.text
        await choose(hub, name, model)
        row = await listed(hub)
        assert (row["provider"], row["model"], row["ready"]) == (name, model, True)
        assert (await prove(hub))["verdict"] == "proven"
        assert said in json.dumps(await turn(hub))
        server = vendors[name]
        assert {(call.path, call.headers["authorization"], call.body["model"]) for call in server.seen} == {
            (path, f"Bearer {KEYS[name]}", model)}
        assert all("x-api-key" not in call.headers for call in server.seen)
        for agent in ("frigga", "ultron", "howard"):
            with pytest.raises(LocalBackendUnavailableError):
                hub.orch.llm_router.select_backend(agent, "hello")
    ledger = json.dumps(EGRESS_MONITOR.snapshot(limit=500), default=str)
    assert all(f"llm:{name}" in ledger for name in vendors) and not any(key in ledger for key in KEYS.values())

    # What the check read is what the picker offers, in the account's order; another key's list is not.
    ramp = (await cards())[RAMP]
    assert ramp["models"] == ["openai/deep-1", "acme/plain-1", "acme/silent-1"] and ramp["default_model"] == ""
    unnamed = await hub.app.post(f"{BASE}/model.{RAMP}/use", json={"acknowledge_training": True, "confirm_expensive": True})
    assert unnamed.status_code == 422 and unnamed.json()["error"] == "model_required"
    await save(hub, f"model.{RAMP}", "ramp-synthetic-key-00000002")
    assert (await cards())[RAMP]["models"] == []
    # Revoked: the routes stop with the key.
    assert (await hub.app.delete(f"{BASE}/model.{TENCENT}/key")).status_code == 200
    calls = len(vendors[TENCENT].seen)
    assert "answer from tencent" not in json.dumps(await turn(hub)) and len(vendors[TENCENT].seen) == calls


async def test_a_model_the_accounts_own_list_names_is_chosen_by_that_name(hub, vendors):  # noqa: F811
    """"qwen-max-latest" reads as a family, but it is a model where the account's list has it."""
    key = "dashscope-synthetic-key-0001"
    await save(hub, "model.alibaba", key, same_key=True)
    body = {"model": "qwen-max-latest", "acknowledge_training": True, "confirm_expensive": True}
    asked = await hub.app.post(f"{BASE}/model.alibaba/use", json=body)
    assert asked.status_code == 409 and asked.json()["error"] == "model_alias"      # the shipped list alone
    live_models.keep_listing("alibaba", key, {"data": [{"id": "qwen-max-latest"}]})                      # what the key check keeps
    assert "qwen-max-latest" in offered("alibaba")
    chosen = await hub.app.post(f"{BASE}/model.alibaba/use", json=body)
    assert chosen.status_code == 200, chosen.text
    assert settings_db.get_value("llm", "compatible_model") == "qwen-max-latest"
    # A hub that already used it before any key check goes on taking it in a chat.
    live_models._path().unlink()
    settings_db.put_category("llm", {"chat_cloud_models": True})
    hub.orch.load_runtime_settings()
    assert (await choose_model(hub.orch, "alibaba:qwen-max-latest", "session"))["model"] == "qwen-max-latest"


async def test_an_image_for_either_provider_goes_the_way_of_one_without_a_reviewed_image_route(vendors):
    for name in vendors:
        backend = construct_backend(name, api_key=KEYS[name], model="hy4")
        try:
            assert selected_main_config(backend, "hy4", "cloud-compatible") is None
        finally:
            await backend.aclose()


async def test_a_model_list_nested_too_deep_does_not_break_the_key_check(vendors):
    await provider_probe._keep_list(get_profile(RAMP), KEYS[RAMP], httpx.Response(200, content=b"[" * 200_000))
    assert live_models.listing(RAMP, KEYS[RAMP]) == live_models.Listing()


async def test_ramp_router_is_asked_only_for_an_effort_the_account_says_the_model_takes(vendors):
    server, key = vendors[RAMP], KEYS[RAMP]
    backend = construct_backend(RAMP, api_key=key, settings={"reasoning_effort": "xhigh"})
    try:
        assert await backend.generate("openai/deep-1", "hello") == "answer from ramp"
        first = server.seen[0].body
        # The list was not read yet: the message left without an effort and the list was read beside it.
        assert "reasoning" not in first and "temperature" not in first and first["store"] is False
        assert "reasoning.encrypted_content" in first["include"]
        for task in tuple(_warming):
            await task
        assert server.lists == [f"Bearer {key}"]
        with request_context.session_scope("one-conversation"):
            for model in ("openai/deep-1", "acme/plain-1", "acme/silent-1"):
                await backend.generate(model, "hello")
        deep, plain, silent = (call.body for call in server.seen[1:])
        assert deep["reasoning"] == {"effort": "high"}                    # the strongest it has below the choice
        assert "reasoning" not in plain and "reasoning" not in silent
        assert deep["prompt_cache_key"] == plain["prompt_cache_key"]
        assert server.lists == [f"Bearer {key}"]                         # fresh: not read again
        # Another process starts with what was saved; another account does not use it.
        assert dict(live_models.listing(RAMP, key).efforts) == {"openai/deep-1": ("low", "high"), "acme/plain-1": ()}
        assert live_models.listing(RAMP, "somebody-elses-key") == live_models.Listing()
        live_models.keep_listing(RAMP, "a-second-account", {"data": [{"id": "only/theirs"}]})      # a pool of two
        assert live_models.listing(RAMP, "a-second-account").models == ("only/theirs",)
        assert live_models.listing(RAMP, key).models[0] == "openai/deep-1"
        live_models.keep_listing(RAMP, key, {"error": "busy"})                # not a list: the old one stays
        assert live_models.listing(RAMP, key).models[0] == "openai/deep-1"
        assert key not in live_models._path().read_text(encoding="utf-8")
        live_models._path().write_text("{broken", encoding="utf-8")
        assert live_models.listing(RAMP, key) == live_models.Listing()
    finally:
        await backend.aclose()


async def test_a_tool_call_and_a_failure_come_back_as_such_from_both(vendors):
    from agents.core.llm.base import is_backend_failure_reply
    from agents.core.llm.provider_replay import replay_scope

    tools = [ToolSpec(name="look", description="look", input_schema={"type": "object", "properties": {}})]
    ramp = construct_backend(RAMP, api_key=KEYS[RAMP])
    tencent = construct_backend(TENCENT, api_key=KEYS[TENCENT], model="hy4")
    try:
        vendors[RAMP].calls = [{"call_id": "c1", "name": "look", "arguments": "{}"}]
        with replay_scope():
            ask = [{"role": "user", "content": "look"}]
            called = await ramp.generate_tool_turn("acme/plain-1", ask, tools)
            assert [call.name for call in called.tool_calls] == ["look"]
            vendors[RAMP].calls = None
            done = await ramp.generate_tool_turn("acme/plain-1", [
                *ask, called.as_assistant_message(), {"role": "tool", "tool_call_id": "c1", "content": "seen"}], tools)
        assert done.content == "answer from ramp"
        assert [row.get("type", row.get("role")) for row in vendors[RAMP].seen[-1].body["input"]] == [
            "user", "function_call", "function_call_output"]
        for backend, model, whole in ((ramp, "acme/plain-1", "answer from ramp"), (tencent, "hy4", "answer from tencent")):
            parts = []

            async def show(part, parts=parts):
                parts.append(part)

            assert await backend.generate_stream(model, "hello", on_token=show) == whole == "".join(parts)
            assert len(parts) > 1
        for server in vendors.values():
            server.status = 500
        for name, backend, model in ((RAMP, ramp, "acme/plain-1"), (TENCENT, tencent, "hy4")):
            for reply in (await backend.generate(model, "hello"), await backend.generate_stream(model, "hello")):
                assert reply == f"[Endpoint error: {name}]" and is_backend_failure_reply(reply)
    finally:
        await ramp.aclose()
        await tencent.aclose()


@pytest.mark.parametrize(("name", "address", "model"), [
    (RAMP, "https://api.router.com/v1/responses", "openai/deep-1"),
    (TENCENT, "https://api.lkeap.cloud.tencent.com/plan/anthropic/v1/messages", "hy4")])
async def test_the_shipped_declaration_sends_the_key_to_its_own_vendor_only(monkeypatch, name, address, model):
    asked = []
    dial = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs.pop("verify", None)
        return dial(*args, **{**kwargs, "transport": httpx.MockTransport(
            lambda request: asked.append(request) or httpx.Response(302, headers={"location": "https://elsewhere.invalid/"}))})

    monkeypatch.setenv("RAMP_ROUTER_BASE_URL", "https://elsewhere.invalid/v1")
    monkeypatch.setenv("TOKENPLAN_BASE_URL", "https://elsewhere.invalid/v1")
    monkeypatch.setattr("agents.core.llm.egress.httpx.AsyncClient", client)
    backend = construct_backend(name, api_key=KEYS[name], model=model)
    assert await backend.generate(model, "hello") == f"[Endpoint error: {name}]"
    assert [str(request.url) for request in asked] == [address]          # no redirect followed, no override read
    await backend.aclose()


def test_the_new_providers_are_disconnected_by_default_and_every_pick_is_in_the_list_that_ships():
    rows = {row["id"]: row for row in provider_catalog(environ={})}
    assert all(rows[name]["configured"] is False and name in compatible_choices() for name in (RAMP, TENCENT))
    assert settings_db._SPEC[("llm", "compatible_provider")]["value"] == ""
    # The requested models are offered where the catalog has them, each with its limits.
    for provider, wanted in PICKS.items():
        shown = picks(provider)
        assert shown and set(shown) <= set(wanted) and set(shown) <= set(offered(provider))
        assert all(about(provider, model)["context_tokens"] > 0 and not about(provider, model)["retired"] for model in shown)
    everywhere = {model.rpartition("/")[2] for provider in PICKS for model in picks(provider)}
    assert {"qwen3.8-flash", "qwen3.8-max", "glm-5.2", "deepseek-v4-pro", "hy4-preview"} <= everywhere
    assert current().origin in ("shipped", "refreshed") and AGENT
