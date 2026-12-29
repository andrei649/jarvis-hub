"""H260: persist model and enablement overrides, reject an unapproved model and show inherited
values in each supported surface.

A real hub talking to two loopback model servers (the harness of H076): what a test says about a
model is what a server received, and a change is made through ``PUT /api/admin/agents/{id}``.
"""

import io
import json

import httpx
import pytest

from agents.core import agent_overrides, settings_db
from agents.core import session_runtime as runtime
from agents.core.commands import Principal
from tests.test_h076_runtime_control import (  # noqa: F401 — fixtures
    OWNER,
    SHARED,
    Hub,
    _boot,
    both_doors,
    hub,
    on_the_hub,
    running,
)

ADMIN = "h260-admin"
HEADERS = {"X-Admin-Token": ADMIN}
CHAT = Principal(channel="telegram", sender="owner", admin=True, chat="42")


@pytest.fixture
def http(hub, monkeypatch):
    from agents import web

    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN)
    monkeypatch.setattr(web, "_AGENT_SETTINGS", {})
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app, client=("127.0.0.1", 50000)),
                             base_url="http://localhost", headers=HEADERS)


async def put(http, agent, updates, channel="", status=200):
    got = await http.put(f"/api/admin/agents/{agent}", json={"updates": updates, "channel": channel})
    assert got.status_code == status, got.text
    return got.json()


async def shown(http, agent):
    got = await http.get(f"/api/admin/agents/{agent}/config")
    assert got.status_code == 200, got.text
    body = got.json()
    return body, {row["surface"]: row for row in body["surfaces"]}


async def ask(hub, agent, text="hello there", *, channel="web", stream=False, session="chat-a"):
    call = hub.orch.handle_input_stream if stream else hub.orch.handle_input
    return await call(text, channel=channel, agent_override=agent, session_id=session)


def nothing_sent(hub):
    return not hub.lm.requests and not hub.ollama.requests


# ── saved ────────────────────────────────────────────────────────────────────


@on_the_hub
async def test_a_saved_model_and_switch_are_in_force_at_once_and_after_a_restart(hub, http):
    assert "answer from lm-studio" in await ask(hub, "friday")
    saved = await put(http, "friday", {"model": f"ollama:{SHARED}"})
    assert saved["saved"] is True and saved["applied"] == ["model"]
    await put(http, "pepper", {"enabled": False})
    assert "answer from ollama" in await ask(hub, "friday")
    assert "pepper is turned off" in await ask(hub, "pepper", session="chat-b")

    second = Hub(await _boot(), hub.lm, hub.ollama)                        # a new process, the same store
    try:
        hub.lm.requests.clear()
        hub.ollama.requests.clear()
        assert "answer from ollama" in await ask(second, "friday", session="chat-c")
        assert "pepper is turned off" in await ask(second, "pepper", session="chat-d")
        assert hub.ollama.models_asked == [SHARED] and not hub.lm.requests
    finally:
        await second.orch.llm_router.aclose()


@on_the_hub
async def test_a_change_with_one_bad_part_saves_nothing(hub, http):
    await put(http, "friday", {"model": f"ollama:{SHARED}"})
    before = settings_db.get_value("llm", "agent_overrides")
    for updates, code in (({"enabled": False, "model": "ollama:not-installed"}, "model_unavailable"),
                          ({"enabled": False, "colour": "red"}, "unknown_field"),
                          ({"enabled": False, "approved_models": "x"}, "unknown_field"),
                          ({"enabled": False, "name": "Fri"}, "unknown_field"),
                          ({"enabled": False, "tier": "TOP"}, "invalid_override"),
                          ({"enabled": "no"}, "invalid_override")):
        refused = await put(http, "friday", updates, status=422)
        assert refused["error"] == code and refused["detail"]
    assert (await put(http, "friday", {"enabled": False, "role": "x"}, "telegram", 422))["error"] == "invalid_override"
    assert settings_db.get_value("llm", "agent_overrides") == before
    assert "answer from ollama" in await ask(hub, "friday")
    assert (await put(http, "jarvis", {"enabled": False}, status=409))["error"] == "protected"
    assert (await http.put("/api/admin/agents/nobody", json={"updates": {"enabled": False}})).status_code == 404


@on_the_hub
async def test_taking_an_override_away_inherits_again_and_leaves_nothing_behind(hub, http):
    await put(http, "friday", {"model": f"ollama:{SHARED}", "enabled": False, "role": "Weather"})
    await put(http, "friday", {"enabled": True}, "telegram")
    await put(http, "friday", {"model": None, "enabled": None, "role": None})
    await put(http, "friday", {"enabled": None}, "telegram")
    assert settings_db.get_value("llm", "agent_overrides") == {}
    assert "answer from lm-studio" in await ask(hub, "friday")


@on_the_hub
async def test_an_administrators_pin_is_not_overwritten(hub, http, monkeypatch):
    from agents.core.managed_scope import ManagedRefused

    def pinned(category, data, **_kw):
        raise ManagedRefused("llm.agent_overrides is set by your administrator")

    monkeypatch.setattr(settings_db, "put_category", pinned)
    got = await http.put("/api/admin/agents/friday", json={"updates": {"enabled": False}})
    assert got.status_code == 409
    assert agent_overrides.is_on(hub.orch, "friday")


# ── an unapproved model ──────────────────────────────────────────────────────


@pytest.fixture
def approved(monkeypatch):
    """friday's ``approved_models``, as agents.yaml declares them."""
    from agents.core.llm import hybrid_router

    table = {"friday": [SHARED]}
    monkeypatch.setattr(hybrid_router, "_registry_approved_models", lambda: table)
    return table


@on_the_hub
async def test_a_model_the_agent_is_not_approved_for_is_refused_by_every_way_to_save_one(hub, http, approved):
    refused = await put(http, "friday", {"model": "ollama:only-ollama"}, status=422)
    assert refused["error"] == "model_not_approved" and refused["approved"] == [SHARED]
    assert "only-ollama is not on the approved models of friday" in refused["detail"]
    assert (await put(http, "friday", {"model": "ollama:only-ollama"}, "telegram", 422))["error"] == "model_not_approved"
    table = {"friday": {"provider": "ollama", "model": "only-ollama"}}
    setting = await http.put("/api/admin/settings/llm", json={"values": {"agent_overrides": table}})
    assert setting.status_code in (400, 422) and "approved models of friday" in setting.text
    assert settings_db.get_value("llm", "agent_overrides") == {}
    await put(http, "friday", {"model": f"ollama:{SHARED}"})                     # an approved one is taken
    assert "answer from ollama" in await ask(hub, "friday")


@on_the_hub
@both_doors
async def test_a_model_that_lost_its_approval_answers_nothing_and_no_other_model_does(hub, http, approved, stream):
    await put(http, "friday", {"model": f"ollama:{SHARED}"})
    approved["friday"] = ["another-model"]
    reply = await ask(hub, "friday", stream=stream)
    assert "Nothing was sent" in reply and "friday is not approved to use that model" in reply
    assert "nerva agents config friday --model inherit" in reply
    assert nothing_sent(hub)


@on_the_hub
async def test_an_agent_that_works_only_here_takes_no_cloud_model_and_howard_keeps_his_own(hub, http):
    hub.set("llm", chat_cloud_models=True)
    for agent in ("frigga", "ultron", "howard"):
        refused = await put(http, agent, {"model": "gemini:gemini-3-flash"}, status=422)
        assert refused["error"] == "model_not_approved", agent
    assert (await put(http, "howard", {"model": f"ollama:{SHARED}"}, status=422))["error"] == "model_not_approved"
    assert (await put(http, "athena", {"model": f"ollama:{SHARED}"}, status=422))["error"] == "model_not_approved"


@on_the_hub
async def test_a_cloud_model_needs_the_setting_that_lets_messages_leave_the_machine(hub, http):
    refused = await put(http, "friday", {"model": "gemini:gemini-3-flash"}, status=422)
    assert refused["error"] == "model_unavailable" and "llm.chat_cloud_models is off" in refused["detail"]
    hub.set("llm", agent_overrides={"friday": {"provider": "gemini", "model": "gemini-3-flash"}})   # by hand
    assert "llm.chat_cloud_models is off" in await ask(hub, "friday")
    text, error = await hub.orch.process_detailed("sum up", agent="friday", channel="job")
    assert error and "llm.chat_cloud_models is off" in error
    assert nothing_sent(hub)


@on_the_hub
@both_doors
async def test_the_fallback_list_does_not_answer_for_an_agents_own_model(hub, http, stream):
    hub.set("llm", local_fallbacks=[{"provider": "ollama", "origin": hub.ollama.url, "model": "only-ollama"}])
    hub.lm.script = [None] * 20
    assert "answer from ollama" in await ask(hub, "friday", stream=stream)             # Nerva's own routing
    hub.ollama.requests.clear()
    await put(http, "friday", {"model": f"lm-studio:{SHARED}"})
    assert "answer from" not in await ask(hub, "friday", stream=stream, session="chat-b")
    assert hub.lm.requests and not hub.ollama.requests


# ── which value wins, and the views that say so ──────────────────────────────


@on_the_hub
async def test_the_narrowest_choice_wins(hub, http):
    async def answered(channel="web", who=OWNER):
        hub.lm.requests.clear()
        hub.ollama.requests.clear()
        await hub.orch.handle_input("hello there", channel=channel, agent_override="friday", session_id="chat-n")
        return [("lm", m) for m in hub.lm.models_asked] + [("ollama", m) for m in hub.ollama.models_asked]

    runtime.default_store().update("global", None, model={"provider": "ollama", "model": "only-ollama"})
    assert await answered() == [("ollama", "only-ollama")]
    await put(http, "friday", {"model": "lm-studio:only-lm"})                    # over the hub-wide one
    assert await answered() == [("lm", "only-lm")]
    hub.set("llm", channel_overrides={"web": {"provider": "ollama", "model": SHARED}})
    assert await answered() == [("ollama", SHARED)]                              # the channel's over the agent's
    await put(http, "friday", {"model": f"lm-studio:{SHARED}"}, "web")           # the agent's here over both
    assert await answered() == [("lm", SHARED)]
    assert await answered("telegram") == [("lm", "only-lm")]                     # another channel is as before
    runtime.default_store().update("session", "chat-n", model={"provider": "ollama", "model": "only-ollama"})
    assert await answered() == [("ollama", "only-ollama")]                       # the conversation's over all


@on_the_hub
async def test_every_surface_shows_its_value_and_what_it_inherits(hub, http):
    body, rows = await shown(http, "friday")
    assert {"web", "telegram", "voice", "room", "webhook", "workflow", "mcp", "openai_api", "job", "subagent",
            "internal", "arena", "heartbeat"} <= set(rows)
    assert all(row["enabled"] and row["enabled_source"] == "default" and row["model_source"] in ("policy", None)
               for row in rows.values())
    await put(http, "friday", {"model": f"ollama:{SHARED}", "enabled": False})
    await put(http, "friday", {"enabled": True, "model": "lm-studio:only-lm"}, "telegram")
    hub.set("llm", channel_overrides={"voice": {"provider": "ollama", "model": "only-ollama"}})
    body, rows = await shown(http, "friday")
    assert body["own"]["model"] == f"ollama:{SHARED}" and body["own"]["enabled"] is False
    here = rows["telegram"]
    assert (here["enabled"], here["enabled_source"], here["enabled_inherited"]) == (True, "agent_channel", False)
    assert (here["model"], here["model_source"], here["model_inherited"]) == ("only-lm", "agent_channel", False)
    assert here["leaves_machine"] is False
    web = rows["web"]
    assert (web["enabled"], web["enabled_source"], web["enabled_inherited"]) == (False, "agent", True)
    assert (web["chosen"], web["model_source"], web["model_inherited"]) == (f"ollama:{SHARED}", "agent", True)
    assert rows["voice"]["chosen"] == "ollama:only-ollama" and rows["voice"]["model_source"] == "channel"
    assert rows["job"]["chosen"] == f"ollama:{SHARED}" and rows["heartbeat"]["takes_model"] is False
    listed = {row["id"]: row for row in (await http.get("/api/agents")).json()["agents"]}
    assert listed["friday"]["enabled"] is False and listed["friday"]["model"] == f"ollama:{SHARED}"
    assert listed["pepper"]["enabled"] is True


@on_the_hub
async def test_the_chat_report_and_the_config_command_name_the_agents_own_settings(hub, http):
    await put(http, "jarvis", {"model": f"ollama:{SHARED}"})
    await put(http, "friday", {"enabled": False}, "telegram")
    report = await hub.say("/model")
    assert f"Next message here: {SHARED}" in report and "set for this agent" in report
    assert "friday" not in report
    assert "friday: off on telegram" in await hub.say("/model", who=CHAT, session="chat-t")

    from agents.core import config_resolve

    told = config_resolve.explain("agents.jarvis.model")
    assert told["value"] == f"ollama:{SHARED}" and told["supplied_by"] == "settings"
    assert [layer["plane"] for layer in told["layers"]] == ["agents.yaml", "settings"]
    switch = config_resolve.explain("agents.friday.enabled")
    assert switch["value"] is True and "telegram: False" in switch["note"]


class _Client:
    """The CLI's hub client over the running app."""

    def __init__(self, calls):
        self.calls = calls

    def request(self, method, path, body=None):
        return self.calls(method, path, body)

    def get(self, path):
        return self.request("GET", path)


@on_the_hub
async def test_the_terminal_shows_and_changes_the_same_settings(hub, http):
    import asyncio

    from agents.cli import nerva
    from agents.cli.client import HubError

    loop = asyncio.get_running_loop()

    def call(method, path, body):
        got = asyncio.run_coroutine_threadsafe(http.request(method, path, json=body), loop).result(10)
        if got.status_code >= 400:
            raise HubError(got.status_code, got.json()["detail"])
        return got.json()

    def nerva_cli(*argv):
        out, err = io.StringIO(), io.StringIO()
        ctx = nerva.Context(environ={}, out=out, err=err, inp=io.StringIO(), client_factory=lambda env: _Client(call))
        return nerva.main(list(argv), context=ctx), out.getvalue(), err.getvalue()

    async def cli(*argv):
        return await asyncio.to_thread(nerva_cli, *argv)

    code, out, err = await cli("agents", "config", "friday", "--model", f"ollama:{SHARED}")
    assert code == 0, err
    code, out, err = await cli("agents", "config", "friday", "--surface", "telegram", "--disable")
    assert code == 0, err
    code, out, err = await cli("agents", "config", "friday")
    line = next(row for row in out.splitlines() if row.strip().startswith("telegram"))
    assert "off" in line and "set for this agent here" in line
    line = next(row for row in out.splitlines() if row.strip().startswith("web"))
    assert "on" in line and SHARED in line and "inherited" in line
    code, out, err = await cli("agents", "config", "friday", "--model", "ollama:not-installed")
    assert code == 1 and "not-installed" in err
    code, out, err = await cli("agents", "config", "friday", "--surface", "telegram", "--inherit-enabled")
    assert code == 0 and agent_overrides.is_on(hub.orch, "friday", "telegram")


# ── an agent that is off ─────────────────────────────────────────────────────


@on_the_hub
@both_doors
async def test_a_message_that_names_an_agent_that_is_off_is_refused_and_goes_to_nobody(hub, http, stream):
    await put(http, "friday", {"enabled": False})
    runtime.default_store().update("once", "chat-a", model={"provider": "ollama", "model": SHARED})
    for reply in (await ask(hub, "friday", stream=stream), await ask(hub, None, "Friday, what is new?", stream=stream)):
        assert "friday is turned off" in reply and "nerva agents config friday --enable" in reply
    assert nothing_sent(hub)
    assert runtime.default_store().get("once", "chat-a")["model"]["model"] == SHARED     # not used up


@on_the_hub
@both_doors
async def test_a_message_routed_by_topic_goes_to_the_agents_that_are_on(hub, http, stream):
    text = "what is on my calendar and my inbox today"
    intent = await hub.orch.router.classify_deterministic(text, hub.orch.agents)
    assert intent.target_agents and "jarvis" not in intent.target_agents, intent
    for agent in intent.target_agents:
        await put(http, agent, {"enabled": False}, "web")
    assert "answer from lm-studio" in await ask(hub, None, text, stream=stream)
    assert len(hub.lm.requests) == 1                                       # jarvis, once
    hub.lm.requests.clear()
    await ask(hub, None, text, channel="telegram", stream=stream, session="chat-b")
    assert hub.lm.requests                                                 # on elsewhere, as before


@on_the_hub
async def test_a_private_message_does_not_reach_the_cloud_because_its_agent_is_off(hub, http, monkeypatch):
    from agents.core.router import Intent

    async def by_topic(text, agents):
        return Intent(["frigga"], is_general=False, context={"source": "keyword_match"}, confidence=1.0)

    monkeypatch.setattr(hub.orch.router, "classify", by_topic)
    router = hub.orch.llm_router
    monkeypatch.setattr(router, "_select_backend_inner", lambda agent, prompt: (object(), "cloud-model", "cloud"))
    await put(http, "frigga", {"enabled": False})
    reply = await ask(hub, None, "a family question")
    assert "frigga" in reply and "no cloud model may answer it" in reply
    assert nothing_sent(hub)


@on_the_hub
async def test_background_work_set_to_an_agent_that_is_off_fails_and_says_why(hub, http):
    await put(http, "friday", {"enabled": False})
    for channel in ("job", "subagent", "internal"):
        text, error = await hub.orch.process_detailed("sum up", agent="friday", channel=channel)
        assert error and "friday is turned off" in error, channel

    from agents.core.autonomy_coordinator import make_subagent_runner
    from agents.core.subagents import SubAgentProviderError
    from agents.core.workflows.engine import WorkflowEngine, WorkflowStep, _step_failed

    with pytest.raises(SubAgentProviderError, match="friday is turned off"):
        await make_subagent_runner(hub.orch)("sum up", "child", "friday")
    step = WorkflowStep(id="one", agent_id="friday", prompt_template="sum up")
    out = await WorkflowEngine(hub.orch)._run_step(step, {})
    assert _step_failed(step, out, {}) and "friday is turned off" in out
    agent = hub.orch.agents["friday"]
    assert agent.has_heartbeat
    ran = []

    async def beat(orchestrator=None):
        ran.append(1)

    agent.run_heartbeat = beat
    try:
        await hub.orch.run_heartbeat("friday")
        assert not ran
        await put(http, "friday", {"enabled": True}, "heartbeat")
        await hub.orch.run_heartbeat("friday")
        assert ran == [1]
    finally:
        del agent.run_heartbeat
    assert nothing_sent(hub)


async def _pinned_job(orch, pins, folder):
    from agents.core.autonomy.jobs import JobRunner, JobStore

    store = JobStore(folder / "jobs.db")
    try:
        made = store.create(name="pinned", schedule_text="every 2h", options={**pins, "deliver": []},
                            action={"type": "ask", "prompt": "sum up", "agent": "friday"})
        run = await JobRunner(store, orch=orch, scheduler=lambda: None).fire(made.id, force=True)
        return str(run.as_dict())
    finally:
        store.close()


async def _pinned_child(orch, pins, _folder):
    from agents.core.autonomy_coordinator import make_subagent_runner
    from agents.core.llm.job_selection import selection_scope

    with selection_scope(pins):
        return str(await make_subagent_runner(orch)("sum up", "child", "friday"))


async def _pinned_board_task(orch, pins, folder):
    from agents.core.kanban.context import kanban_scope
    from agents.core.kanban.worker_runner import run_worker_turn
    from tests.test_hermes_kanban_worker_runner import claimed_scope

    context = claimed_scope(folder, profile="friday", model_override=pins["model"], provider_override=pins["provider"])
    with kanban_scope(context):
        return await run_worker_turn(orch, prompt="sum up", agent_id="friday", session_id="worker-session")


@on_the_hub
@pytest.mark.parametrize("work, surface", [(_pinned_job, "job"), (_pinned_child, "subagent"),
                                           (_pinned_board_task, "internal")], ids=["job", "child", "board"])
@pytest.mark.parametrize("here", [True, False], ids=["on-here", "off-here"])
async def test_background_work_with_a_model_of_its_own_follows_the_switch_of_its_surface(hub, http, here, work,
                                                                                         surface, tmp_path, monkeypatch):
    monkeypatch.setitem(hub.orch.llm_router._ollama_backend._context_windows, SHARED, 8192)     # as when it is loaded
    await put(http, "friday", {"enabled": not here})
    await put(http, "friday", {"enabled": here}, surface)
    try:
        said = await work(hub.orch, {"provider": "ollama", "model": SHARED}, tmp_path)
    except Exception as exc:                                           # how a child and a board task fail
        said = str(exc)
    assert ("answer from ollama" in said) is here, said
    assert ("friday is turned off" in said) is not here, said
    assert bool(hub.ollama.requests) is here and not hub.lm.requests


@on_the_hub
async def test_a_comparison_of_two_agents_takes_the_web_chats_switch_and_model(hub, http):
    async def ask_both():
        got = await http.post("/api/agents/opinions", json={"agents": ["friday", "stark"], "question": "which?"})
        return got.status_code, got.json()

    await put(http, "friday", {"enabled": False})
    assert await ask_both() == (422, {"detail": "agent_unavailable"})
    await put(http, "friday", {"enabled": True, "model": f"ollama:{SHARED}"}, "web")
    status, body = await ask_both()
    assert status == 200 and "answer from ollama" in json.dumps(body["opinions"][0]), body
    assert "answer from lm-studio" in json.dumps(body["opinions"][1])


@on_the_hub
async def test_a_blind_match_with_an_agent_that_is_off_is_not_made(hub, http, monkeypatch):
    made = []
    monkeypatch.setattr(hub.orch.arena, "create_match", lambda *a, **k: made.append(a) or {"id": "m"})
    match = {"query": "which?", "agents": ["stark", "friday"]}
    await put(http, "friday", {"enabled": False}, "arena")
    refused = await http.post("/api/arena/run", json=match)
    assert refused.status_code == 409 and "friday is turned off on arena" in refused.json()["error"]
    assert not made and nothing_sent(hub)                      # a refusal is not an answer to vote on
    await put(http, "friday", {"enabled": None}, "arena")
    assert (await http.post("/api/arena/run", json=match)).status_code == 200 and made


@on_the_hub
@pytest.mark.parametrize("door", ["arena", "step", "crew", "mcp", "room", "webhook", "notes", "eval", "job"])
async def test_the_refusal_of_an_agents_own_model_is_nowhere_taken_for_its_answer(
        hub, http, approved, monkeypatch, tmp_path, door):
    """The model was approved when it was saved and is not any more."""
    from agents import web
    from agents.core.observability.datasets import DatasetStore
    from agents.core.routers import eval as eval_router
    from agents.core.routers import webhooks
    from agents.core.webhooks import WebhookStore
    from agents.core.workflows.engine import WorkflowEngine, _step_failed
    from agents.core.workflows.hierarchical import HierarchicalManager
    from agents.core.workflows.pipeline import WorkflowStep

    for agent in ("friday", "jarvis"):
        await put(http, agent, {"model": f"ollama:{SHARED}"})
    approved.update(friday=["another-model"], jarvis=["another-model"])
    why = "is not approved to use that model"

    if door == "arena":
        made = []
        monkeypatch.setattr(hub.orch.arena, "create_match", lambda *a, **k: made.append(a) or {"id": "m"})
        got = await http.post("/api/arena/run", json={"query": "which?", "agents": ["friday", "stark"]})
        assert not made and got.status_code == 409 and why in got.json()["error"]
    elif door == "step":
        step = WorkflowStep(id="one", agent_id="friday", prompt_template="sum up")
        out = await WorkflowEngine(hub.orch)._run_step(step, {})
        assert why in out and _step_failed(step, out, {}), out
    elif door == "crew":
        out = await HierarchicalManager(hub.orch)._run("friday", "sum up")
        assert why in out and out.startswith("[error:"), out
    elif door == "mcp":
        got = await web._build_mcp_server().call_tool("ask_friday", {"text": "sum up"})
        assert got.get("isError") is True, got
    elif door == "room":
        room = (await http.post("/api/rooms", json={"name": "h260", "agents": ["jarvis", "friday"]})).json()
        room_id = (room.get("room") or room)["id"]
        said = (await http.post(f"/api/rooms/{room_id}/message", json={"message": "@friday hello"})).json()
        assert why in said["reply"] and said["agent"] == "jarvis"              # the hub's words
    elif door == "webhook":
        monkeypatch.setattr(webhooks, "_webhook_store", WebhookStore(path=tmp_path / "hooks.json"))
        hook = (await http.post("/api/webhooks", json={"target": "friday"})).json()
        got = (await http.post(f"/api/webhooks/{hook['id']}", json={"text": "hello"},
                               headers={"X-Webhook-Token": hook["token"]})).json()
        assert why in got["response"] and got["ok"] is False and got["delivery"]["ok"] is False
    elif door == "job":
        ran = await _pinned_job(hub.orch, {}, tmp_path)
        assert why in ran and "'status': 'ok'" not in ran and "'status': 'fail" in ran, ran
        assert "Paused before execution" in ran                                 # H452: no run was spent
    elif door == "notes":
        hub.orch.notes.set(hub.orch.session_id, "keep me")
        got = await http.post("/api/notes/rewrite", json={"instruction": "shorter", "save": True})
        assert hub.orch.notes.get(hub.orch.session_id) == "keep me"
        assert got.status_code == 503 and why in got.json()["error"]
    else:
        store = DatasetStore(root=tmp_path / "evals")
        monkeypatch.setattr(eval_router, "_dataset_store", store)
        store.save_version("d", [{"name": "c", "prompt": "say it", "expect_contains": "approved"}])
        got = (await http.post("/api/eval/datasets/run", json={"name": "d"})).json()
        assert got["passed"] == 0 and got["total"] == 1, got
    assert nothing_sent(hub)


@on_the_hub
@pytest.mark.parametrize("path, stream", [("chat/completions", False), ("chat/completions", True),
                                          ("responses", False), ("responses", True)])
async def test_a_program_on_the_v1_api_gets_an_error_and_not_the_refusal_as_an_answer(
        hub, http, approved, tmp_path, path, stream):
    from agents.core import idempotency
    from agents.core.openai_api import policy
    from agents.core.openai_api.store import OpenAIApiStore, set_store

    store = OpenAIApiStore(tmp_path / "openai_api.db")
    set_store(store)
    idempotency.set_store(idempotency.IdempotencyStore(tmp_path / "idempotency.db"))
    policy.GATE.reset()
    settings_db.put_category("openai_api", {"enabled": True})
    auth = {"Authorization": f"Bearer {store.issue('program')[0]}"}
    say = {"messages": [{"role": "user", "content": "hello"}]} if path == "chat/completions" else {"input": "hello"}

    async def asked():
        return await http.post(f"/v1/{path}", headers=auth, json={"model": "nerva/friday", "stream": stream, **say})

    try:
        await put(http, "friday", {"model": f"ollama:{SHARED}"})
        assert "answer from ollama" in (await asked()).text
        hub.ollama.requests.clear()
        approved["friday"] = ["another-model"]
        got = await asked()
    finally:
        set_store(None)
        idempotency.set_store(None)
        policy.GATE.reset()
    assert got.status_code == (200 if stream else 503)               # a stream has begun: its last event says so
    assert '"model_unavailable"' in got.text and "friday is not approved to use that model" in got.text
    assert '"finish_reason": "stop"' not in got.text and "response.completed" not in got.text
    assert nothing_sent(hub)


@on_the_hub
async def test_a_shortened_history_and_an_autonomous_task_do_not_keep_the_refusal_as_their_result(
        hub, http, approved, tmp_path):
    from agents.core.autonomy.queue import TaskQueue
    from agents.core.autonomy.worker import MAX_ATTEMPTS, AutonomyWorker
    from agents.core.autonomy_coordinator import AutonomyCoordinator

    turns = [{"role": "user", "content": f"the plan of day {day} " * 200} for day in range(12)]
    long = {"turns": turns, "max_tokens": 200}
    tasks = TaskQueue(db_path=str(tmp_path / "tasks.db")).initialize()
    worker = AutonomyWorker(tasks, executor=AutonomyCoordinator(hub.orch).build_executor().execute)

    async def task_done():
        made = await worker.submit("jarvis", "draft_email", "Draft a reply")
        for _ in range(MAX_ATTEMPTS):
            await worker.tick()
        return tasks.get(made.id)

    assert "answer from lm-studio" in (await http.post("/api/context/compress", json=long)).json()["summary"]
    assert AutonomyWorker.task_succeeded(await task_done())
    # A model that fails leaves its error text, which is not work either.
    hub.lm.script = [None] * 20
    down = await task_done()
    assert down.result["reason"] == "no_answer" and not AutonomyWorker.task_succeeded(down), down.result
    hub.lm.script = []
    hub.lm.requests.clear()
    await put(http, "jarvis", {"model": f"ollama:{SHARED}"})
    approved["jarvis"] = ["another-model"]
    short = (await http.post("/api/context/compress", json=long)).json()
    assert short["compressed"] and "Nothing was sent" not in short["summary"] and "the plan of day" in short["summary"]
    refused = await task_done()
    tasks.close()
    assert refused.status == "failed" and "jarvis is not approved to use that model" in refused.result["error"]
    assert nothing_sent(hub)


@on_the_hub
async def test_the_context_meter_measures_against_the_agents_own_model(hub, http):
    await put(http, "jarvis", {"model": "ollama:only-ollama"}, "web")
    assert "model only-ollama" in await hub.say("/context")
    assert f"model {SHARED}" in await hub.say("/context", who=CHAT, session="chat-t")
    seen = await http.get("/sessions/chat-a/context")
    assert seen.status_code == 200 and seen.json()["model"] == "only-ollama"
    await hub.say("/model lm-studio:only-lm")                                   # the conversation's own is narrower
    assert "model only-lm" in await hub.say("/context")


@on_the_hub
async def test_the_router_gives_an_agent_that_is_off_no_model_whoever_asks(hub, http):
    from agents.core.llm.hybrid_router import RuntimeChoiceRefused

    router = hub.orch.llm_router
    await put(http, "friday", {"enabled": False}, "job")
    assert router.select_backend("friday", "sum up")[2] == "local"
    with runtime.surface_scope("job"), pytest.raises(RuntimeChoiceRefused, match="friday is turned off on job"):
        router.select_backend("friday", "sum up")
    await put(http, "friday", {"enabled": False})
    with pytest.raises(RuntimeChoiceRefused, match="friday is turned off"):
        router.select_backend("friday", "sum up")


@on_the_hub
async def test_a_webhook_set_to_an_agent_that_is_off_fails_and_is_recorded(hub, http, monkeypatch, tmp_path):
    from agents.core.routers import webhooks
    from agents.core.webhooks import WebhookStore

    monkeypatch.setattr(webhooks, "_webhook_store", WebhookStore(path=tmp_path / "hooks.json"))
    hook = (await http.post("/api/webhooks", json={"target": "friday"})).json()
    await put(http, "friday", {"enabled": False}, "webhook")
    url, sent = f"/api/webhooks/{hook['id']}", {"json": {"text": "hello"}, "headers": {"X-Webhook-Token": hook["token"]}}
    refused = await http.post(url, **sent)
    assert refused.status_code == 503 and refused.json() == {"error": "agent unavailable"}
    assert nothing_sent(hub)
    assert "friday is turned off for webhooks" in (await http.get("/api/webhooks")).text
    await put(http, "friday", {"enabled": None}, "webhook")
    assert "answer from lm-studio" in (await http.post(url, **sent)).json()["response"]


@on_the_hub
async def test_a_managed_workflow_does_not_take_the_refusal_for_an_answer(hub, http):
    from agents.core.workflows.hierarchical import HierarchicalManager

    await put(http, "friday", {"enabled": False}, "workflow")
    said = await HierarchicalManager(hub.orch)._run("friday", "sum up")
    assert said.startswith("[error:") and "friday is turned off on workflow" in said
    assert nothing_sent(hub)


@on_the_hub
async def test_an_agent_that_is_off_takes_no_handoff(hub, http):
    await put(http, "friday", {"enabled": False}, "web")
    hub.lm.script = ["over to [handoff:friday]"]
    await ask(hub, None, "hello there")
    assert len(hub.lm.requests) == 1


@on_the_hub
async def test_a_room_the_web_chat_and_the_lists_for_other_programs_leave_it_out(hub, http, monkeypatch):
    from agents import web
    from agents.core.openai_api.store import ApiKey
    from agents.core.routers import openai_compat

    await put(http, "friday", {"enabled": False}, "mcp")
    await put(http, "pepper", {"enabled": False})
    server = web._build_mcp_server()
    names = json.dumps(server.list_tools(), default=str)
    assert "ask_friday" not in names and "ask_pepper" not in names and "ask_stark" in names
    fields = dict.fromkeys(ApiKey.__dataclass_fields__)
    guest = ApiKey(**{**fields, "key_id": "k", "owner": False})
    assert "pepper" not in openai_compat._agents(hub.orch, guest)
    assert "friday" in openai_compat._agents(hub.orch, guest)
    refused = await http.post("/chat", json={"message": "hi", "agent": "pepper"})
    assert refused.status_code == 409 and refused.json()["detail"] == "chat_agent_unavailable"
    room = (await http.post("/api/rooms", json={"name": "h260", "agents": ["jarvis", "pepper"]})).json()
    room_id = (room.get("room") or room)["id"]
    said = (await http.post(f"/api/rooms/{room_id}/message", json={"message": "@pepper hello"})).json()
    assert "pepper is turned off" in said["reply"] and said["agent"] == "jarvis"
    assert nothing_sent(hub)


# ── a table nobody can read, and what the setting refuses ────────────────────


@on_the_hub
async def test_a_damaged_setting_leaves_only_jarvis_on_local_models(hub, http, monkeypatch):
    settings_db.put_category("llm", {"agent_overrides": {"friday": {"model": 7}}})          # as if by hand
    hub.orch.load_runtime_settings()
    assert "answer from lm-studio" in await ask(hub, None, "hello there")
    hub.lm.requests.clear()
    assert "llm.agent_overrides is not valid" in await ask(hub, "friday", session="chat-b")
    router = hub.orch.llm_router
    with monkeypatch.context() as patch:
        patch.setattr(router, "_select_backend_inner", lambda agent, prompt: (object(), "cloud-model", "cloud"))
        assert "llm.agent_overrides is not valid" in await ask(hub, None, "hello again", session="chat-c")
    assert nothing_sent(hub)
    refused = await put(http, "friday", {"enabled": True}, status=409)
    assert refused["error"] == "settings_damaged" and "nerva config unset llm.agent_overrides" in refused["detail"]
    body, _rows = await shown(http, "friday")
    assert "is not valid" in body["problem"]


@pytest.mark.parametrize("table, says", [
    ([], "expected an object"), ({"Fri day": {}}, "not an agent id"), ({"friday": []}, "expected an object"),
    ({"friday": {"approved_models": ["x"]}}, "unknown field"), ({"friday": {"llm_policy": "cloud"}}, "unknown field"),
    ({"friday": {"model": "x"}}, "go together"), ({"friday": {"enabled": 1}}, "true or false"),
    ({"friday": {"channels": {"No Such": {}}}}, "not a channel name"), ({"jarvis": {"enabled": False}}, "turned off"),
    ({"jarvis": {"channels": {"job": {"enabled": False}}}}, "turned off"),
    ({"friday": {"channels": {"heartbeat": {"provider": "ollama", "model": "x"}}}}, "takes no model"),
    ({"frigga": {"provider": "claude", "model": "x"}}, "only on this machine"),
])
def test_the_setting_refuses_what_an_override_may_not_say(table, says):
    problems = settings_db.validate_category("llm", {"agent_overrides": table})
    assert says in json.dumps(problems)


@on_the_hub
async def test_a_forum_topic_inherits_from_its_chat_what_it_does_not_set(hub, monkeypatch):
    hub.set("llm", channel_overrides={
        "telegram": {"provider": "lm-studio", "model": "only-lm", "system_prompt": "CHANNEL-WORDS"},
        "telegram:42": {"provider": "ollama", "model": "only-ollama"},
        "telegram:42:7": {"system_prompt": "TOPIC-WORDS"}})

    async def said(**where):                                  # the entrance the Telegram adapter uses
        hub.lm.requests.clear()
        hub.ollama.requests.clear()
        await hub.orch.channel_handler("hello there", channel="telegram", sender="42", chat_type="supergroup",
                                       chat_id="42", **where)

    async def sent(*_a, **_k):
        return True

    monkeypatch.setattr(hub.orch.channel_manager, "send", sent)
    await said(message_thread_id=7)
    assert hub.ollama.models_asked == ["only-ollama"]
    assert "TOPIC-WORDS" in hub.last_prompt(hub.ollama) and "CHANNEL-WORDS" not in hub.last_prompt(hub.ollama)
    await said()
    assert hub.ollama.models_asked == ["only-ollama"]
    assert "CHANNEL-WORDS" in hub.last_prompt(hub.ollama)


async def test_one_channel_chat_or_topic_can_turn_the_reply_written_in_place_on_or_off():
    from tests.test_telegram_streaming import _Adapter, _orchestrator

    adapter = _Adapter()
    orch, _cap = _orchestrator(adapter)
    orch._runtime_settings["llm.channel_overrides"] = {
        "telegram": {"streaming": False}, "telegram:42": {"streaming": True}, "telegram:42:7": {"streaming": False}}

    async def said(**where):
        before = len(adapter.drafts)
        await orch.channel_handler("salut", channel="telegram", sender="42", **where)
        return "in place" if len(adapter.drafts) > before else "whole"

    assert await said(chat_id="9") == "whole"
    assert await said(chat_id="42") == "in place"
    assert await said(chat_id="42", message_thread_id=7) == "whole"
    orch._runtime_settings.update({"llm.channel_overrides": {"telegram:42": {"streaming": True}},
                                   "channels.streaming_replies": False})
    assert (await said(chat_id="42"), await said(chat_id="9")) == ("in place", "whole")
    problems = settings_db.validate_category("llm", {"channel_overrides": {"telegram": {"streaming": "yes"}}})
    assert "streaming is true or false" in json.dumps(problems)
