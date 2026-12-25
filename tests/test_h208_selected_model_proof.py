"""H208: save a key or an endpoint in the desktop, and prove the selected model uses it.

Real HTTP servers on loopback stand in for the providers. The owner saves keys, chooses
providers and changes addresses over the routes the Integrations page calls; every claim
about "the model uses it" is read off the request that server received, from the page's own
check and from a chat message alike.
"""
import json
import logging
import os
import re
from contextlib import suppress

import httpx
import pytest

from agents.core import cost_tracker, integration_keys, integrations_catalog, settings_db
from agents.core.agent import Agent
from agents.core.llm import selection_proof
from tests.test_h276_endpoint_switch import (  # noqa: F401
    KEYS,
    MODEL,
    Provider,
    _Handler,
    activate,
    add,
    hub,
    providers,
    turn,
)
from tests.test_settings_db import temp_db  # noqa: F401

BASE = "/api/admin/integrations"
FIRST = "or-synthetic-first-key-000000-1111"
SECOND = "or-synthetic-second-key-00000-2222"
USER = {"X-Admin-Token": "", "X-User-Token": "endpoint-switch-user"}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    """Nothing a test saves outlives it, in the environment or in this process's memory."""
    for name in ("DEEPINFRA_API_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "OPENROUTER_BASE_URL",
                 "OPENAI_BASE_URL", "JARVIS_LM_STUDIO_URL", "JARVIS_OLLAMA_URL", "JARVIS_STRICT_LOCAL"):
        monkeypatch.setenv(name, "")
    selection_proof._LAST.clear()
    integrations_catalog.LAST_TEST.clear()
    yield
    integration_keys.reset_for_tests()
    selection_proof._LAST.clear()


@pytest.fixture
def cloud(monkeypatch):
    server = Provider("openrouter")
    monkeypatch.setenv("OPENROUTER_BASE_URL", server.url)
    yield server
    server.stop()


async def save(hub, entry, value, **extra):
    response = await hub.app.put(f"{BASE}/{entry}/key", json={"value": value, **extra})
    assert response.status_code == 200, response.text
    return response.json()


async def choose(hub, name, model=MODEL):
    response = await hub.app.post(f"{BASE}/model.{name}/use", json={
        "model": model, "acknowledge_training": True, "confirm_expensive": True})
    assert response.status_code == 200, response.text


def cloud_mode(hub, mode):
    """The setting llm.cloud_fallback, and the watcher that hands it to the router."""
    settings_db.put_category("llm", {"cloud_fallback": mode})
    hub.orch.load_runtime_settings()


async def listed(hub, route="cloud"):
    rows = (await hub.app.get(BASE)).json()["in_use"]
    return next((row for row in rows if row["id"] == route), None)


async def prove(hub, route="cloud"):
    response = await hub.app.post(f"{BASE}/proof", json={"route": route})
    assert response.status_code == 200, response.text
    return response.json()["proof"]


async def test_a_key_saved_on_the_page_is_the_key_the_selected_model_sends(hub, cloud, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    await save(hub, "model.openrouter", FIRST)
    await choose(hub, "openrouter")
    before = await listed(hub)
    assert (before["provider"], before["model"], before["ready"], before["last_proof"]) == (
        "openrouter", MODEL, True, None)
    assert before["host"] == cloud.url.split("//")[1].split("/")[0]
    assert before["key"] == {"kind": "key", "name": "OPENROUTER_API_KEY", "hint": "…1111"}

    proof = await prove(hub)
    assert (proof["ok"], proof["verdict"], proof["sent"]) == (True, "proven", 1), proof
    assert "saved key (OPENROUTER_API_KEY)" in proof["message"]
    sent, = cloud.seen
    assert sent.headers["authorization"] == f"Bearer {FIRST}" and sent.body["model"] == MODEL
    # It is a real call, so the day's cost has it.
    assert sum(row["provider_usage_calls"] for row in cost_tracker.daily_report()["rows"]) == 1
    # Nothing of the owner's goes with it.
    assert [m["content"] for m in sent.body["messages"]] == [selection_proof.SYSTEM, selection_proof.MESSAGE]
    # A chat message takes the same way.
    await turn(hub)
    assert cloud.seen[-1].headers["authorization"] == f"Bearer {FIRST}" and len(cloud.seen) > 1
    # The page keeps the result.
    assert (await listed(hub))["last_proof"]["verdict"] == "proven"

    # A replaced key: the old proof says nothing about it, and the new key is the one sent.
    await save(hub, "model.openrouter", SECOND)
    assert (await listed(hub))["last_proof"] is None
    assert (await prove(hub))["verdict"] == "proven"
    assert cloud.seen[-1].headers["authorization"] == f"Bearer {SECOND}"

    # Removed: no route holds it any more, a check sends nothing, and neither does a chat.
    count = len(cloud.seen)
    assert (await hub.app.delete(f"{BASE}/model.openrouter/key")).json()["removed"] == ["OPENROUTER_API_KEY"]
    row = await listed(hub)
    assert row["ready"] is False and "no key is set (OPENROUTER_API_KEY)" in row["problem"]
    refused = await hub.app.post(f"{BASE}/proof", json={"route": "cloud"})
    assert (refused.status_code, refused.json()["error"]) == (409, "not_ready")
    await turn(hub)
    assert len(cloud.seen) == count
    # No answer of the hub, no log line and no row of the audit log repeats a key.
    page = (await hub.app.get(BASE)).text
    for key in (FIRST, SECOND):
        assert key not in page and key not in caplog.text and key not in json.dumps(proof)


async def test_a_refused_key_is_named_as_refused_and_the_way_out_is_said(hub, cloud):  # noqa: F811
    await save(hub, "model.openrouter", FIRST)
    await choose(hub, "openrouter")
    cloud.status = 401
    proof = await prove(hub)
    assert (proof["ok"], proof["verdict"], proof["status_code"]) == (False, "auth", 401), proof
    assert "refused the key (HTTP 401). Replace it, then check again." in proof["message"]
    assert (await listed(hub))["last_proof"]["ok"] is False


async def test_a_router_that_still_holds_an_old_key_is_caught_and_not_called_proven(hub, cloud):  # noqa: F811
    await save(hub, "model.openrouter", FIRST)
    await choose(hub, "openrouter")
    # The environment now holds another key than the running backend was built with.
    os.environ["OPENROUTER_API_KEY"] = SECOND
    proof = await prove(hub)
    assert (proof["ok"], proof["verdict"]) == (False, "other_key"), proof
    assert cloud.seen[-1].headers["authorization"] == f"Bearer {FIRST}"


async def test_a_key_saved_in_another_row_of_the_same_vendor_reaches_the_selected_model(hub, cloud, monkeypatch):  # noqa: F811
    """"Custom OpenAI-Compatible" reads the key that the OpenAI row saves."""
    from agents.core import settings_db

    monkeypatch.setenv("OPENAI_BASE_URL", cloud.url)
    settings_db.put_category("llm", {"compatible_provider": "openai-compatible", "compatible_model": MODEL})
    for key in (FIRST, SECOND):
        await save(hub, "model.openai-responses", key)
        await turn(hub)
        assert cloud.seen[-1].headers["authorization"] == f"Bearer {key}"
        assert (await prove(hub))["verdict"] == "proven"
    count = len(cloud.seen)
    await hub.app.delete(f"{BASE}/model.openai-responses/key")
    await turn(hub)
    assert len(cloud.seen) == count and (await listed(hub))["ready"] is False


async def test_your_own_endpoint_is_proven_with_the_key_saved_for_it(hub, providers):  # noqa: F811
    for server in providers.values():
        await add(hub, server)
    for name in ("alpha", "beta"):
        await activate(hub, name)
        row = await listed(hub)
        assert (row["name"], row["host"]) == (name.title(), providers[name].url.split("//")[1].split("/")[0])
        proof = await prove(hub)
        assert proof["verdict"] == "proven", proof
        assert providers[name].seen[-1].headers["authorization"] == f"Bearer {KEYS[name]}"
        other = providers["beta" if name == "alpha" else "alpha"]
        assert KEYS[name] not in json.dumps([row.headers for row in other.seen])


async def test_a_local_address_saved_on_the_page_is_where_the_local_model_is_asked(hub):  # noqa: F811
    server = Provider("lm-studio")
    try:
        response = await hub.app.put(f"{BASE}/local", json={"lm_studio_url": f"{server.url}/"})
        assert response.status_code == 200, response.text
        body = response.json()
        studio = next(row for row in body["local"] if row["key"] == "lm_studio_url")
        assert studio["url"] == server.url.removesuffix("/v1") and studio["answers"] is True
        assert (await listed(hub, "local"))["provider"] == "lm-studio"
        proof = await prove(hub, "local")
        assert proof["verdict"] == "proven" and "with no key" in proof["message"], proof
        assert len(server.seen) == 1 and "authorization" not in server.seen[0].headers
        cloud_mode(hub, "never")
        await turn(hub)
        assert len(server.seen) > 1
        # Empty goes back to the usual address, and the old server is not asked again.
        reset = (await hub.app.put(f"{BASE}/local", json={"lm_studio_url": ""})).json()["local"]
        assert next(row for row in reset if row["key"] == "lm_studio_url")["url"] == "http://localhost:1234"
    finally:
        server.stop()


async def test_a_local_address_must_be_on_this_machine_or_network_and_env_wins(hub, monkeypatch):  # noqa: F811
    for address, says in (("https://models.example.com", "own endpoint"), ("http://me:pw@localhost:1234", "no user name"),
                          ("file:///etc/passwd", "write the address"), ("http://localhost:1234?a=b", "write the address"),
                          ("http://169.254.169.254", "does not recognise 169.254.169.254"),
                          ("http://100.64.1.2:1234", "does not recognise 100.64.1.2 "),
                          ("http://host.docker.internal:1234", "set JARVIS_OLLAMA_URL on the hub"),
                          ("http://box.home:1234/v1", "does not recognise box.home "),
                          ("http://[fd00::1]:1234", "does not recognise fd00::1 ")):
        response = await hub.app.put(f"{BASE}/local", json={"ollama_url": address})
        assert response.status_code == 422 and says in response.json()["detail"], (address, response.text)
        assert "me:pw" not in response.text
    monkeypatch.setenv("JARVIS_OLLAMA_URL", "http://127.0.0.1:9")
    response = await hub.app.put(f"{BASE}/local", json={"ollama_url": "http://localhost:11434"})
    assert (response.status_code, response.json()["error"]) == (409, "env_managed")


async def test_an_address_saved_in_the_settings_panel_is_the_one_in_use_too(hub):  # noqa: F811
    async def studio():
        return next(row for row in (await hub.app.get(BASE)).json()["local"] if row["key"] == "lm_studio_url")

    server = Provider("lm-studio")
    address = server.url.removesuffix("/v1")
    try:
        saved = await hub.app.put("/api/admin/settings/llm", json={"values": {"lm_studio_url": address}})
        assert (saved.status_code, saved.json()["applied"]) == (200, "now"), saved.text
        row = await studio()
        assert (row["url"], row["answers"], row["pending"]) == (address, True, False)
        assert (await prove(hub, "local"))["verdict"] == "proven"
        # The same value again leaves the running router alone.
        backend = hub.orch.llm_router._backend
        again = await hub.app.put("/api/admin/settings/llm", json={"values": {"lm_studio_url": address}})
        assert "applied" not in again.json() and hub.orch.llm_router._backend is backend
        # Written by something else (a command, an import): the page says that it is not in use yet.
        settings_db.put_category("llm", {"lm_studio_url": "http://localhost:9"})
        row = await studio()
        assert (row["url"], row["answers"], row["pending"], row["asked"]) == ("http://localhost:9", False, True, address)
        assert (await hub.app.put(f"{BASE}/local", json={"lm_studio_url": "http://localhost:9"})).json()["applied"] == "now"
        assert (await studio())["pending"] is False
    finally:
        server.stop()


GEMINI, ANTHROPIC = "generativelanguage.googleapis.com", "api.anthropic.com"
AGENTS = ("friday", "athena", "steve", "vision", "frigga")


@pytest.fixture
def vendors(monkeypatch):
    """Gemini and Anthropic answer here; each request is noted as ``(host, headers)``."""
    seen, real = [], httpx.AsyncHTTPTransport.handle_async_request
    usage = {"input_tokens": 9, "output_tokens": 1}

    async def handle(self, request):
        if request.url.host == GEMINI:
            body = {"candidates": [{"content": {"parts": [{"text": "ready"}]}, "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 1, "totalTokenCount": 10}}
        elif request.url.host == ANTHROPIC:
            body = {"type": "message", "role": "assistant", "model": "m", "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": "ready"}], "usage": usage}
        else:
            return await real(self, request)
        asked = json.loads(request.content or b"{}").get("model", "")       # Gemini names it in the path
        seen.append((request.url.host, {**request.headers, "model": asked or request.url.path}))
        return httpx.Response(200, json=body, request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    return seen


@pytest.fixture
async def studio(hub):  # noqa: F811
    server = Provider("lm-studio")
    assert (await hub.app.put(f"{BASE}/local", json={"lm_studio_url": server.url})).status_code == 200
    yield server
    server.stop()


def claims(row, agent):
    """Whether the page says that *agent*'s chats use this row's model."""
    said = re.match(r"Chats with (.*?) use it\.", row["when"]) if row else None
    if said is None:
        return False
    names = said[1].removeprefix("every agent").removeprefix(" except ")
    listed = agent in re.split(r", | and ", names)
    return not listed if said[1].startswith("every agent") else listed


async def test_the_page_says_whose_chats_use_each_model_and_the_wire_agrees(  # noqa: F811
        hub, studio, vendors, monkeypatch):
    """The wire decides: for each cloud setting, a chat with each agent goes where the page
    said it would, and the check is possible exactly where some chat goes."""
    for agent in AGENTS:
        hub.orch.agents.setdefault(agent, Agent(agent, {}, hub.orch.llm_router))
    await save(hub, "model.gemini", "gemini-synthetic-key-00000-3333", acknowledge_training=True)
    await save(hub, "model.anthropic", "anthropic-synthetic-key-000-4444", acknowledge_training=True)
    for mode in ("never", "on-demand", "always"):
        cloud_mode(hub, mode)
        rows = {row["id"]: row for row in (await hub.app.get(BASE)).json()["in_use"]}
        for agent in AGENTS:
            before, local = len(vendors), len(studio.seen)
            answer = await hub.app.post("/chat", json={"message": "Say hello.", "agent": agent, "session_id": "selected"})
            assert answer.status_code == 200, answer.text
            went = {host for host, _ in vendors[before:]}
            assert went or len(studio.seen) > local, (mode, agent, answer.text)
            assert {"cloud": GEMINI in went, "anthropic": ANTHROPIC in went, "local": len(studio.seen) > local} == {
                name: claims(rows[name], agent) for name in ("cloud", "anthropic", "local")}, (mode, agent, rows)
        for route in ("local", "cloud", "anthropic"):
            assert (await prove(hub, route))["verdict"] == "proven", (mode, route)
    assert "Chats with friday" not in rows["local"]["when"] and "go to Gemini instead" in rows["local"]["when"]


OTHER = "other-local"


class _TwoModels(_Handler):
    offered = (MODEL, OTHER)

    def do_GET(self):
        self._send({"data": [{"id": name} for name in self.offered]})


async def settings(hub, path, body, method="POST"):
    response = await hub.app.request(method, f"/api/admin/settings/{path}", json=body)
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_model_chosen_in_the_settings_is_the_one_shown_proven_and_used_by_every_way_in(  # noqa: F811
        hub, studio, vendors):
    """A single save, an import, a reset of the group or of everything, and an undo."""
    hub.orch.agents.setdefault("steve", Agent("steve", {}, hub.orch.llm_router))
    await save(hub, "model.anthropic", "anthropic-synthetic-key-000-4444", acknowledge_training=True)
    shipped = settings_db.get_value("llm", "claude_model")
    first, second = "claude-haiku-4-5", "claude-opus-4-1"
    allowed = {"confirm_expensive": True, "acknowledge_training": True}

    async def uses(answer, model):
        assert answer["applied"] == "now", (model, answer)
        row = await listed(hub, "anthropic")
        assert (row["model"], row["behind"]) == (model, "")
        proof = await prove(hub, "anthropic")
        assert proof["verdict"] == "proven" and model in proof["message"], proof
        before = len(vendors)
        await hub.app.post("/chat", json={"message": "Say hello.", "agent": "steve", "session_id": "selected"})
        assert {headers["model"] for _, headers in vendors[before - 1:]} == {model}

    await uses(await settings(hub, "llm", {"values": {"claude_model": first}, **allowed}, "PUT"), first)
    await uses(await settings(hub, "import", {"settings": {"llm": {"claude_model": second}}, **allowed}), second)
    await uses(await settings(hub, "llm/reset", {}), shipped)
    await uses(await settings(hub, "undo", {}), second)
    await uses(await settings(hub, "reseed", {}), shipped)


async def test_a_provider_removed_with_reset_gets_no_chat_any_more(hub, cloud):  # noqa: F811
    await save(hub, "model.openrouter", FIRST)
    await choose(hub, "openrouter")
    await turn(hub)
    count = len(cloud.seen)
    assert count and (await settings(hub, "llm/reset", {}))["applied"] == "now"
    assert await listed(hub) is None
    await turn(hub)
    assert len(cloud.seen) == count
    # Put back with undo, it answers again.
    assert (await settings(hub, "undo", {}))["applied"] == "now"
    assert (await listed(hub))["provider"] == "openrouter" and (await prove(hub))["verdict"] == "proven"


async def test_the_local_model_chosen_in_the_settings_is_the_one_asked(hub, studio, monkeypatch):  # noqa: F811
    studio.RequestHandlerClass = _TwoModels

    async def pick(model):
        return await settings(hub, "llm", {"values": {"default_model": model}}, "PUT")

    # The shipped default is nobody's choice: the server's own model answers, and the page says so.
    row = await listed(hub, "local")
    assert row["model"] == MODEL and "which LM Studio did not list, so" in row["behind"]
    assert (await prove(hub, "local"))["verdict"] == "proven"
    assert (await pick(OTHER))["applied"] == "now"
    row = await listed(hub, "local")
    assert (row["model"], row["behind"], row["last_proof"]) == (OTHER, "", None)
    assert (await prove(hub, "local"))["verdict"] == "proven" and studio.seen[-1].body["model"] == OTHER
    # Another model was loaded since (LM Studio, a tool): a check of it proves nothing about the
    # chosen one, and saving the same choice again puts it back in use.
    hub.orch.llm_router.set_active_model(MODEL)
    row = await listed(hub, "local")
    assert (row["model"], row["other_model"], row["last_proof"]) == (MODEL, OTHER, None)
    assert f"The settings choose {OTHER}" in row["behind"]
    proof = await prove(hub, "local")
    assert (proof["ok"], proof["verdict"]) == (False, "other_selected") and "not what you chose" in proof["message"]
    assert (await pick(OTHER))["applied"] == "now" and (await listed(hub, "local"))["model"] == OTHER
    # A chosen model that the server does not have is not called proven either.
    assert (await pick("not-there"))["applied"] == "now"
    proof = await prove(hub, "local")
    assert (proof["ok"], proof["verdict"]) == (False, "other_selected") and "not-there" in proof["message"]
    # The way out it names works: once the server has the model, saving the choice again uses it.
    assert "Load it there, then save it again" in proof["message"]
    monkeypatch.setattr(_TwoModels, "offered", (MODEL, OTHER, "not-there"))
    assert (await pick("not-there"))["applied"] == "now"
    assert (await listed(hub, "local"))["model"] == "not-there" and (await prove(hub, "local"))["verdict"] == "proven"


async def test_a_model_loaded_after_a_switch_is_not_taken_back_by_the_settings_watcher(  # noqa: F811
        hub, studio, monkeypatch):
    """Loading another model by hand is the owner's act too: only a changed setting moves it."""
    from agents.core.routers import models_llm

    monkeypatch.setattr(models_llm, "put_category", settings_db.put_category)      # this test's store
    studio.RequestHandlerClass = _TwoModels
    router = hub.orch.llm_router
    await router.detect()
    switched = await hub.app.post("/api/models/local/switch", json={"model": OTHER})
    assert switched.status_code == 200 and settings_db.get_value("llm", "default_model") == OTHER, switched.text
    router.set_active_model(MODEL)
    assert router.settings_moved() is False


async def test_a_choice_stored_outside_the_page_is_said_at_once_and_used_at_the_next_round(  # noqa: F811
        hub, studio, vendors, cloud, monkeypatch):
    """The terminal and a restored backup write the settings themselves; the hub's settings
    watcher puts them in use, and does nothing on a round where nothing moved."""
    import asyncio

    from agents.core import orchestrator

    async def rounds(count):
        left = iter(range(count))

        async def sleep(_seconds):
            if next(left, None) is None:
                raise asyncio.CancelledError

        with monkeypatch.context() as patch:
            patch.setattr(orchestrator.asyncio, "sleep", sleep)
            with pytest.raises(asyncio.CancelledError):
                await hub.orch._settings_watcher_loop()

    await save(hub, "model.anthropic", "anthropic-synthetic-key-000-4444", acknowledge_training=True)
    await save(hub, "model.openrouter", FIRST)
    settings_db.put_category("llm", {"claude_model": "claude-haiku-4-5", "compatible_provider": "openrouter",
                                     "compatible_model": MODEL, "cloud_fallback": "always"})
    row = await listed(hub, "anthropic")
    assert row["behind"].startswith("The settings choose claude-haiku-4-5; the running hub still uses ")
    assert (await prove(hub, "anthropic"))["verdict"] == "other_selected"
    waiting = await listed(hub)
    assert (waiting["provider"], waiting["ready"]) == ("openrouter", False) and "does not use it yet" in waiting["problem"]
    await rounds(1)
    assert ((await listed(hub, "anthropic"))["model"], (await listed(hub, "anthropic"))["behind"]) == ("claude-haiku-4-5", "")
    assert (await prove(hub, "anthropic"))["verdict"] == (await prove(hub))["verdict"] == "proven"
    held = hub.orch.llm_router._compatible_backend
    # Loading a large local model holds the switch lock for minutes; a round where nothing moved
    # does not wait for it, so the hub's other settings go on being read.
    from agents.core.routers.models_llm import _model_switch_lock

    read, load = [], hub.orch.load_runtime_settings
    monkeypatch.setattr(hub.orch, "load_runtime_settings", lambda: (read.append(1), load()))
    async with _model_switch_lock:
        with suppress(TimeoutError):
            await asyncio.wait_for(rounds(3), 5)
    assert len(read) == 3
    assert hub.orch.llm_router._compatible_backend is held
    settings_db.put_category("llm", {"compatible_provider": ""})
    row = await listed(hub)
    assert row["provider"] == "openrouter" and row["behind"].startswith("The settings no longer choose it")
    assert (await prove(hub))["verdict"] == "other_selected"
    await rounds(1)
    assert await listed(hub) is None


async def test_your_own_endpoint_is_left_alone_when_nothing_moved(hub, providers):  # noqa: F811
    await add(hub, providers["alpha"])
    await activate(hub, "alpha")
    assert (await listed(hub))["behind"] == "" and hub.orch.llm_router.settings_moved() is False


async def test_a_profile_that_keeps_chats_local_holds_when_the_models_are_looked_for_again(hub, monkeypatch):  # noqa: F811
    cloud_mode(hub, "always")
    monkeypatch.setenv("JARVIS_SYSTEM_PROFILE", "gaming")
    await hub.orch.llm_router.detect()
    assert hub.orch.llm_router._cloud_fallback_mode == "never"


async def test_a_key_saved_beside_a_pool_of_keys_is_not_said_to_be_in_use(hub, vendors, monkeypatch):  # noqa: F811
    """Several keys in the hub's environment go before the one saved here."""
    for provider, header in (("gemini", "x-goog-api-key"), ("anthropic", "x-api-key")):
        variable, route = f"{provider.upper()}_API_KEYS", "cloud" if provider == "gemini" else provider
        monkeypatch.setenv(variable, "pool-aaaa-synthetic-000001,pool-bbbb-synthetic-000002")
        saved = await save(hub, f"model.{provider}", FIRST, acknowledge_training=True)
        assert saved["applied"] == "not used" and saved["pool"] == {"name": variable, "count": 2}
        assert (await prove(hub, route))["verdict"] == "proven"
        assert vendors[-1][1][header].startswith("pool-")
        gone = (await hub.app.delete(f"{BASE}/model.{provider}/key")).json()
        assert gone["removed"] and gone["env_still_set"] == [variable]
        assert (gone["integration"]["status"], gone["integration"]["pool"]["name"]) == ("active", variable)
        assert (await listed(hub, route))["key"]["name"] == variable


async def test_reading_the_page_logs_nothing_about_chats_that_nobody_sent(hub, studio, caplog):  # noqa: F811
    cloud_mode(hub, "never")
    caplog.set_level(logging.DEBUG, logger="jarvis.llm.hybrid")
    caplog.clear()
    assert (await listed(hub, "local"))["when"]
    assert [record.message for record in caplog.records if record.name == "jarvis.llm.hybrid"] == []


async def test_the_page_says_what_changes_whose_chats_use_a_model(hub, studio, vendors, monkeypatch):  # noqa: F811
    from agents.core import session_runtime
    from agents.core.llm import moa

    router = hub.orch.llm_router
    await save(hub, "model.gemini", "gemini-synthetic-key-00000-3333", acknowledge_training=True)
    await save(hub, "model.anthropic", "anthropic-synthetic-key-000-4444", acknowledge_training=True)

    async def says(route):
        return (await listed(hub, route))["when"]

    cloud_mode(hub, "on-demand")
    router.set_local_max(5000)
    assert "when a message is longer than 5000 tokens or no local model answers" in await says("cloud")
    router.set_local_max(0)
    assert "tokens" not in await says("cloud") and "when no local model answers" in await says("cloud")
    cloud_mode(hub, "never")
    assert await says("cloud") == (
        'Chats with athena use it. No other agent does: the setting llm.cloud_fallback is "never".')
    # A preset that asks several models, and a model set for every conversation, go first.
    monkeypatch.setattr(moa, "_store_path", lambda: hub.root / "moa.json")
    moa.save_preset(moa.validate_preset("pair", proposers=["local", "claude"], aggregator="gemini"))
    moa.set_active_preset("pair")
    assert claims(await listed(hub, "anthropic"), "friday") and claims(await listed(hub, "local"), "friday")
    assert 'preset "pair" is active' in await says("cloud")
    moa.set_active_preset(None)
    # The owner's fallback list: where a failed reply goes is said too, and only while it may.
    from agents.core.llm.fallback_settings import cloud_row

    settings_db.put_category("llm", {"local_fallbacks": [cloud_row("gemini", "gemini-other")]})
    assert (await hub.app.get(BASE)).json()["fallbacks"] == [] and "moves on" not in await says("cloud")
    cloud_mode(hub, "on-demand")
    assert (await hub.app.get(BASE)).json()["fallbacks"] == ["Google Gemini (gemini-other)"]
    assert "failed reply of another model moves on to gemini-other" in await says("cloud")
    settings_db.put_category("llm", {"local_fallbacks": []})
    cloud_mode(hub, "never")
    store = session_runtime.default_store()
    store.update("global", None, model={"provider": "lm-studio", "model": "chosen-one"})
    try:
        assert "Chats with" in await says("local") and "use its model chosen-one" in await says("local")
        assert "set to lm-studio:chosen-one with /model" in await says("local")
    finally:
        store.update("global", None, model=None)
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    assert await says("cloud") == "Chats do not use it: this hub is strictly local (JARVIS_STRICT_LOCAL)."
    assert claims(await listed(hub, "local"), "steve")


async def test_a_check_is_refused_where_no_chat_could_go_and_sends_nothing(hub, cloud, providers, monkeypatch):  # noqa: F811
    async def refused(word, route="cloud"):
        response = await hub.app.post(f"{BASE}/proof", json={"route": route})
        assert response.status_code == 409 and word in response.json()["detail"], response.text

    # A server of the owner's own: athena answers only through a public cloud, so with
    # "never" nobody's chat goes to it. The chat agrees.
    await add(hub, providers["alpha"])
    await activate(hub, "alpha")
    cloud_mode(hub, "never")
    assert (await listed(hub))["when"] == 'No chat uses it now: the setting llm.cloud_fallback is "never".'
    await refused("llm.cloud_fallback")
    for agent in ("friday", "athena"):
        hub.orch.agents.setdefault(agent, Agent(agent, {}, hub.orch.llm_router))
        await hub.app.post("/chat", json={"message": "Say hello.", "agent": agent, "session_id": "selected"})
    assert providers["alpha"].seen == []
    cloud_mode(hub, "always")
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    await refused("strictly local")
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "")
    with monkeypatch.context() as patch:
        patch.setattr("agents.core.llm.cloud_spend.refusal", lambda *_a, **_k: "The daily limit is reached.")
        await refused("daily limit")
        assert "Chats do not use it now. The daily limit is reached." in (await listed(hub))["when"]
    await refused("Choose it first", "gemini")
    assert providers["alpha"].seen == [] and cloud.seen == []


async def test_only_the_owner_on_this_page_may_send_a_check_or_change_an_address(hub, cloud):  # noqa: F811
    for method, path, body in (("POST", f"{BASE}/proof", {"route": "cloud"}),
                               ("PUT", f"{BASE}/local", {"ollama_url": ""})):
        user = await hub.app.request(method, path, json=body, headers=USER)
        assert user.status_code in (401, 403), (path, user.text)
        elsewhere = await hub.app.request(method, path, json=body, headers={
            "Origin": "https://other.example", "Sec-Fetch-Site": "cross-site"})
        assert elsewhere.status_code == 403, (path, elsewhere.text)
    assert cloud.seen == []


async def test_the_trust_badge_follows_a_key_saved_and_removed_on_the_page(hub):  # noqa: F811
    async def badge():
        return (await hub.app.get("/api/trust/status")).json()

    assert (await badge())["strict_local"] is True
    await save(hub, "model.gemini", "gemini-synthetic-key-00000-3333", acknowledge_training=True)
    assert (await badge())["strict_local"] is False and (await listed(hub))["provider"] == "gemini"
    await hub.app.delete(f"{BASE}/model.gemini/key")
    assert (await badge())["strict_local"] is True and await listed(hub) is None
