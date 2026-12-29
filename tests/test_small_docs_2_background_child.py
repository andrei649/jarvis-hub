"""A sub-agent in the background works on after the answer of its parent (small-docs-2).

The real chat route, tool loop, ``delegate_task``, sub-agent manager and production runner over one
booted hub (the rig of ``test_h374_provider_chain``); only the model server is scripted."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from agents.core import settings_db
from agents.core.llm.request_context import reasoning_scope
from tests import test_h374_provider_chain as chain

hub, booted = chain.hub, chain.booted
GOAL = "Read the notes of build seventeen and say what they are about"
ROUNDS = 4


ASKED = "Have somebody read the notes."


def _call(provider, name, args, n):
    if provider == "anthropic":
        body = chain.claude_reply(call=(f"call-{n}", name)).json()
        body["content"][0]["input"] = args
        return httpx.Response(200, json=body)
    body = chain.local_call(f"call-{n}", name).json()
    body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = json.dumps(args)
    return httpx.Response(200, json=body)


def _say(row, text):
    return chain.claude_reply(text) if row.provider == "anthropic" else chain.local_reply(text, stream=row.stream)


@pytest.fixture(scope="module", autouse=True)
def delegation_is_on():
    """``delegate_task`` is registered when the hub is composed, so it is on before the boot."""
    row = next(row for row in settings_db.DEFAULTS if (row["category"], row["key"]) == ("llm", "delegate_task"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(row, "value", True)
        yield


@pytest.fixture
async def chat(hub, monkeypatch, tmp_path):  # noqa: F811
    hub.orch.llm_router._cloud_available = False
    for backend in hub.clients:
        backend.supports_tools = True
    settings_db.put_category("memory", {"recall_enabled": False, "core_enabled": False})
    settings_db.put_category("llm", {"tool_loop_enabled": True})
    hub.orch.load_runtime_settings()
    manager = hub.orch.subagents
    # The hub is shared by the tests of this file, and each test has an event loop of its own.
    monkeypatch.setattr(hub.orch.agent_tool_runtime, "_event_lock", asyncio.Lock())
    monkeypatch.setattr(manager, "_gate_lock", asyncio.Lock())
    monkeypatch.setattr(manager, "_state_dir", tmp_path / "children")
    monkeypatch.setattr(manager, "_pause_path", tmp_path / "SPAWN_PAUSED")
    yield hub
    for runner in list(manager._background):
        runner.cancel()
    await asyncio.gather(*manager._background, return_exceptions=True)


async def _ended(manager):
    async def wait():
        while manager._background:
            await asyncio.sleep(0.005)
    await asyncio.wait_for(wait(), 20)
    return manager.get(manager.list()[-1]["id"])


async def _spoken(orch, sid):
    """What the owner says aloud: a cloud model may answer it and work for it. (In the app's
    chat a cloud model gets the owner's own words only, so a sub-agent there is a local one.)"""
    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal

    principal = bind_turn_principal(Principal(channel="voice", sender="owner", admin=True))
    try:
        return await orch.handle_input(ASKED, channel="voice", agent_override="steve", session_id=sid)
    finally:
        reset_turn_principal(principal)


def _models(chat, before=lambda round_: None):
    """A parent that starts one background sub-agent and answers, and a child that is asked only
    after that answer: it makes ``ROUNDS`` tool calls, then answers."""
    answered, child = asyncio.Event(), []

    async def model(row):
        said = json.dumps(row.body)
        if ASKED not in said:
            await answered.wait()
            child.append(row)
            before(len(child))
            if len(child) <= ROUNDS:
                return _call(row.provider, "time", {}, len(child))
            return _say(row, "They are about seventeen.")
        if "call-0" not in said:
            return _call(row.provider, "delegate_task", {"tasks": [{"goal": GOAL}], "background": True}, 0)
        assert '\\"status\\": \\"running\\"' in said, said[said.rindex('call-0'):][:900]
        return _say(row, "It is at work.")

    chat.answers = {"lm-studio": model, "anthropic": model}
    return answered, child


@pytest.mark.usefixtures("action_kernel_off")   # with it on delegate_task is refused: a child has no card
async def test_a_background_child_of_a_chat_does_all_its_rounds_after_its_parent_has_answered(chat):
    chat.orch.llm_router._claude_available = False
    answered, child = _models(chat)
    payload = await chat.ask(message=ASKED)
    assert payload["said"] == "It is at work."
    answered.set()
    row = await _ended(chat.orch.subagents)
    assert (row["status"], row["result"].get("output")) == ("done", "They are about seventeen."), row
    assert [r.provider for r in child] == ["lm-studio"] * (ROUNDS + 1)


@pytest.mark.usefixtures("action_kernel_off")   # with it on delegate_task is refused: a child has no card
@pytest.mark.parametrize("effort", [None, "low"])
async def test_so_does_one_with_a_cloud_model_and_with_the_effort_chosen_for_the_message(chat, effort):
    answered, child = _models(chat)
    with reasoning_scope(effort):
        assert await _spoken(chat.orch, chat.sid) == "It is at work."
    answered.set()
    row = await _ended(chat.orch.subagents)
    assert (row["status"], row["result"].get("output")) == ("done", "They are about seventeen."), row
    assert [r.provider for r in child] == ["anthropic"] * (ROUNDS + 1)


@pytest.mark.usefixtures("action_kernel_off")   # with it on delegate_task is refused: a child has no card
async def test_the_daily_limit_holds_between_the_rounds_of_a_child_that_outlives_its_parent(chat):
    def spent(round_):
        if round_ == 2:
            settings_db.put_category("llm", {"daily_cost_cap_usd": 0.0000001})

    answered, child = _models(chat, spent)
    assert await _spoken(chat.orch, chat.sid) == "It is at work."
    answered.set()
    row = await _ended(chat.orch.subagents)
    assert len(child) == 2, "a request was sent past the daily limit"
    assert row["status"] == "failed" and "daily cloud limit" in json.dumps(row["result"]), row


async def test_a_plugin_waits_for_a_restart_only_while_it_is_not_as_the_hub_runs_it(chat, monkeypatch):
    """One the hub started without: on and off again is as it was. One the hub closed at once: on
    again is only the next start's to open."""
    from agents.core import owner_config

    owner_config.reset_for_tests()
    gate = chat.orch.permission_gate

    async def put(value):
        answer = await admin("PUT", "/api/admin/settings/plugins", json={"values": {"weather": value}})
        assert answer.status_code == 200, answer.text
        return (await admin("GET", "/api/admin/config/names")).json()["pending_restart"]

    async def admin(method, path, **more):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=chat.web.app, client=("127.0.0.1", 43133)),
                                     base_url="http://127.0.0.1:8080") as http:
            return await http.request(method, path, headers={"X-Admin-Token": "owner-value"}, **more)

    try:
        assert gate.plugins["weather"].enabled
        assert await put(False) == [] and not gate.plugins["weather"].enabled
        assert await put(True) == ["plugins.weather"]
        assert await put(False) == []
    finally:
        gate.plugins["weather"].enabled = True
        owner_config.reset_for_tests()


async def test_a_tool_put_back_as_the_hub_started_with_it_does_not_wait_for_a_restart(chat):
    """``delegate_task`` was on at the start, so it is offered again at once; ``execute_code`` was not."""
    from agents.core import owner_config

    owner_config.reset_for_tests()
    offered = []

    def model(row):
        offered.append({tool["function"]["name"] for tool in row.body.get("tools") or []})
        return _say(row, "Noted.")

    async def put(category="llm", **values):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=chat.web.app, client=("127.0.0.1", 43133)),
                                     base_url="http://127.0.0.1:8080", headers={"X-Admin-Token": "owner-value"}) as http:
            answer = await http.put(f"/api/admin/settings/{category}", json={"values": values})
            assert answer.status_code == 200, answer.text
            waiting = (await http.get("/api/admin/config/names")).json()["pending_restart"]
        assert answer.json().get("restart_required", []) == waiting       # the settings page says the same
        await chat.ask(message="Hello.")
        return waiting

    chat.orch.llm_router._claude_available = False
    chat.answers = {"lm-studio": model}
    turns = settings_db.get_value("memory", "max_turns", 100)
    try:
        assert await put(delegate_task=False) == [] and "delegate_task" not in offered[-1]
        assert await put(delegate_task=True) == [] and "delegate_task" in offered[-1]
        assert await put(execute_code=True) == ["llm.execute_code"] and "execute_code" not in offered[-1]
        assert await put(execute_code=False) == []
        assert await put("memory", max_turns=turns + 1) == ["memory.max_turns"]
        assert await put("memory", max_turns=turns) == []
    finally:
        settings_db.put_category("llm", {"delegate_task": True, "execute_code": False})
        settings_db.put_category("memory", {"max_turns": turns})
        chat.orch.load_runtime_settings()
        owner_config.reset_for_tests()
