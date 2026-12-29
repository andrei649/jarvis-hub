"""H388: what the model is told in the console's chat, at the board and as a worker of the board.

One booted hub with its own routes, settings, signed queue, dispatcher and tool profile. The model is a
loopback server that keeps every request, so each test reads what a model really got.
"""
from __future__ import annotations

import inspect
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, operating_guidance, settings_db
from agents.core.autonomy_coordinator import make_subagent_runner
from agents.core.commands import Principal
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.memory import session_index
from agents.core.memory_tool import TARGETS
from agents.core.openai_api.store import get_store, set_store
from agents.core.operating_guidance import build_operating_guidance
from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
from agents.core.security import anchor
from tests.test_h066_chat_edit_permission import Model

OWNER = {"X-Admin-Token": "h388-owner"}
SURFACE = "# Surface presentation"
WEB, SPOKEN, CLI = "drawn as Markdown", "read aloud", "plain terminal"
WORKER, AT_THE_BOARD = "# Kanban task execution protocol", "# Kanban board"


def tool_call(name, **args):
    return {"tool_calls": [{"id": f"c-{name}", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}]}


class Hub:
    def __init__(self, client, orch, model):
        self.client, self.orch, self.model = client, orch, model
        self.tools = {tool["name"]: tool for tool in orch.tool_rpc.tools()}

    def asked(self, send):
        """The requests a model got while *send* ran: ``(system text, names of the tools in it)``. A long
        offer keeps some of them behind ``tool_search``, whose own text lists those."""
        self.model.requests.clear()
        send()
        return [(body["messages"][0]["content"], {t["function"]["name"] for t in body.get("tools") or ()}
                 | {name for t in body.get("tools") or () if t["function"]["name"] == "tool_search"
                    for name in re.findall(r"\w+", t["function"]["description"]) if name in self.tools})
                for body in self.model.requests]

    def chat(self, path="/chat/stream", *, headers=OWNER, **body):
        """One question over HTTP, and the one request the model got for it."""
        def send():
            answer = self.client.post(path, headers=headers, json={"message": "good morning", **body})
            assert answer.status_code == 200 and "done" in answer.text, answer.text
        (system, offered), = self.asked(send)
        return system, offered

    def set(self, **config):
        saved = self.client.put("/api/admin/settings/llm", headers=OWNER,
                                json={"values": {"operating_guidance": {"enabled": True, **config}}})
        assert saved.status_code == 200, saved.text
        self.client.portal.call(self.orch.settings_as_stored)

    def post(self, path, body):
        answer = self.client.post(path, headers=OWNER, json=body)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def card(self, tid):
        return self.client.get(f"/api/kanban/tasks/{tid}", headers=OWNER, params={"board": "default"}).json()["task"]

    def work(self, agent="jarvis"):
        """A card made, started, approved and done as the owner's pages and the hub's loop do it."""
        tid = self.post("/api/kanban/tasks", {"title": "Compare two routers", "assignee": agent})["task"]["id"]
        (row,) = self.post("/api/autonomy/kanban/dispatch", {})["queued"]
        self.post(f"/autonomy/tasks/{row['queue_id']}/decision", {"action": "accept"})
        self.model.script[:] = [tool_call("kanban_show"),
                                tool_call("kanban_complete", summary="Router A, for its range")]
        requests = self.asked(lambda: self.client.portal.call(self.orch._autonomy.kanban_dispatcher().approved_tick))
        return tid, requests


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    from agents import web

    before, home, model = dict(os.environ), tmp_path_factory.mktemp("h388"), Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_ADMIN_TOKEN": "h388-owner",
            "JARVIS_ACTION_KERNEL": "1", "JARVIS_TASK_MEDIATION": "enforce", "JARVIS_KEY_DIR": str(home / "keys"),
            "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(home), "JARVIS_TERMINAL_TARGETS": "1",
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        patch.setattr(anchor.IntentLog.__init__, "__defaults__", (home / "intent_log.json", None))
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True, "kanban": True, "kanban_dispatch": True,
                                         "execute_code": True})
        settings_db.put_category("memory", {"session_titles": False})
        set_store(None)                         # the keys of this hub, not of one a test before it opened
        with TestClient(web.app) as client:
            client.portal.call(web.orch.heartbeat_scheduler.scheduler.pause)
            client.portal.call(web.orch.new_session, "h388")
            yield Hub(client, web.orch, model)
    set_store(None)
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def hub(booted):
    booted.model.script.clear()
    booted.orch.loop_detector.reset()
    yield booted
    booted.set()


# ── the console's chat ───────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
def test_hud_chat_request_carries_the_web_presentation_block(hub, path):
    system, offered = hub.chat(path)
    assert system.count(SURFACE) == 1 and WEB in system
    assert "You are on Telegram" not in system and CLI not in system and SPOKEN not in system
    assert WORKER not in system and "# Finishing the job" in system and offered


@pytest.mark.parametrize(("headers", "told"), [
    ({"X-Nerva-Terminal": "1"}, CLI), ({"X-Nerva-Spoken": "1"}, SPOKEN), ({"X-Nerva-Spoken": "yes"}, WEB)])
@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
def test_a_reply_that_is_not_drawn_by_the_chat_page_is_asked_for_as_it_is_read(hub, path, headers, told):
    system, offered = hub.chat(path, headers={**OWNER, **headers})
    assert [text for text in (WEB, SPOKEN, CLI) if text in system] == [told]
    assert offered == hub.chat(path)[1], "how a reply is read changes no tool"


def test_a_program_with_an_owners_key_is_told_nothing_about_a_page(hub):
    settings_db.put_category("openai_api", {"enabled": True})
    key, _record = get_store().issue("h388", owner=True)

    def send():
        answer = hub.client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, json={
            "model": "nerva", "messages": [{"role": "user", "content": "good morning"}]})
        assert answer.status_code == 200, answer.text
    (system, _), = hub.asked(send)
    assert SURFACE not in system and "# Finishing the job" in system


def test_the_microphone_of_the_hub_is_asked_for_words_to_be_heard(hub):
    from agents import web

    channel = web.app.state.channel_wiring["voice"][0]()
    (system, _), = hub.asked(lambda: hub.client.portal.call(channel.handle_transcription, "good morning"))
    assert system.count(SURFACE) == 1 and SPOKEN in system and WEB not in system


def test_a_sub_agent_of_a_chat_is_not_told_how_the_page_draws_a_reply(hub):
    async def child():
        token = bind_turn_principal(Principal(channel="web", admin=True))
        try:
            return await make_subagent_runner(hub.orch)("read the note", "h388-child", "jarvis", tools=["memory"])
        finally:
            reset_turn_principal(token)
    (system, offered), = hub.asked(lambda: hub.client.portal.call(child))
    assert offered == {"memory"} and "# Finishing the job" in system
    assert SURFACE not in system and AT_THE_BOARD not in system


# ── the board, and a worker of it ────────────────────────────────────────────


def test_a_dispatched_worker_knows_its_card_and_the_next_chat_does_not(hub):
    tid, requests = hub.work()
    assert len(requests) == 3 and hub.card(tid)["status"] == "done"
    for system, offered in requests:
        assert system.count(WORKER) == 1 and f"You have been assigned task {tid} on the board" in system
        assert AT_THE_BOARD not in system and SURFACE not in system
        named = set(re.findall(r"kanban_[a-z]+(?:_[a-z]+)*", system))
        assert {"kanban_heartbeat", "kanban_request_review", "kanban_request_changes", "kanban_comment"} <= named
        assert named <= offered and "kanban_list" not in offered

    system, offered = hub.chat()
    assert WORKER not in system and tid not in system and WEB in system
    assert system.count(AT_THE_BOARD) == 1 and {"kanban_list", "kanban_show", "kanban_create"} <= offered


def test_every_agent_of_the_hub_is_given_the_card_it_works_on_and_no_other(hub, tmp_path):
    async def told():
        runtime, backend = hub.orch.agent_tool_runtime, hub.orch.llm_router._backend
        token = bind_turn_principal(Principal(channel="internal"))
        try:
            with kanban_scope(KanbanContext(tmp_path, "someone", task_id="t_1", run_id=1, can_mutate=True)):
                other = [runtime.prepare_system("", backend=backend, model="local-model", agent_id=name)
                         for name in hub.orch.agents]
            own = {}
            for name in hub.orch.agents:
                with kanban_scope(KanbanContext(tmp_path, name, task_id="t_1", run_id=1, can_mutate=True)):
                    own[name] = runtime.prepare_system("", backend=backend, model="local-model", agent_id=name)
            return own, other
        finally:
            reset_turn_principal(token)
    own, other = hub.client.portal.call(told)
    assert {"jarvis", "frigga", "howard", "ultron"} <= set(own)
    assert [name for name, system in own.items() if "assigned task t_1" not in system] == []
    assert all(WORKER not in system and AT_THE_BOARD not in system for system in other)


# ── the switches, in each of the three places ────────────────────────────────


def test_a_switch_takes_its_own_block_out_and_an_override_replaces_the_text(hub):
    hub.set(flags={"platform_hint": False})
    system, offered = hub.chat()
    assert SURFACE not in system and AT_THE_BOARD in system and "# Finishing the job" in system

    hub.set(flags={"kanban_guidance": False}, platform_overrides={"web": "Answer in one table."})
    system, still = hub.chat()
    assert AT_THE_BOARD not in system and "Answer in one table." in system and WEB not in system
    assert "kanban_create" in still and still == offered, "advice off is no tool off"
    tid, requests = hub.work()
    assert hub.card(tid)["status"] == "done"
    assert all(WORKER not in system and "# Finishing the job" in system for system, _ in requests)

    hub.set(agents={"jarvis": {"enabled": False}})
    system, _ = hub.chat()
    assert SURFACE not in system and AT_THE_BOARD not in system and "# Finishing the job" not in system


def test_a_text_of_ones_own_on_several_lines_takes_no_other_advice_away(hub):
    hub.set(platform_overrides={"web": "Answer in one table.\r\n\n\tNo lists.\n"})
    system, _ = hub.chat()
    assert system.count(SURFACE) == 1 and "Answer in one table. No lists." in system and WEB not in system
    assert AT_THE_BOARD in system and "# Finishing the job" in system


@pytest.mark.parametrize(("wrong", "reason"), [
    ({"platform_overrides": {"web": "Answer in \0 table."}}, "control characters"),
    ({"platform_overrides": {"web": "a" * 4097}}, "4096"),
    ({"platform_overrides": {"web": ["one", "two"]}}, "platform_overrides"),
    ({"platform_overrides": ["web"]}, "platform_overrides"),
    ({"flags": {"platform_hints": False}}, " platform_hint,"),
    ({"flags": {"platform_hint": "off"}}, "true or false"),
    ({"flags": None}, "flags"),
    ({"agents": {"jarvis": {"flags": {"kanban": False}}}}, "jarvis"),
    ({"agents": {"jarvis": False}}, "jarvis"),
    ({"agents": {"jarvis": {"enabled": "no"}}}, "jarvis"),
    ({"enabled": "yes"}, "enabled"), ({"enabled": ...}, "enabled")])
def test_a_setting_that_would_take_all_advice_away_is_refused_with_the_reason(hub, wrong, reason):
    value = {key: item for key, item in {"enabled": True, "flags": {}, "platform_overrides": {}, "agents": {}, **wrong}.items()
             if item is not ...}
    refused = hub.client.put("/api/admin/settings/llm", headers=OWNER, json={"values": {"operating_guidance": value}})
    assert refused.status_code == 422 and reason in str(refused.json()["details"]), refused.text
    system, _ = hub.chat()
    assert WEB in system and "# Finishing the job" in system


# ── the text against the tools of this hub ───────────────────────────────────


def test_the_advice_names_only_tools_and_arguments_that_this_hub_has(hub):
    """Whatever the advice can say when every tool it asks for is offered, a tool of this hub answers to."""
    asked_for = {"tool:" + name for name in re.findall(r"\btool:([a-z_]+)|\b(kanban_[a-z_]+)",
                                                       inspect.getsource(operating_guidance)) for name in name if name}
    everything = frozenset({"parallel_tool_calls", *asked_for})
    text = "\n".join(build_operating_guidance(
        model="gpt gemini qwen", surface=surface, capabilities=everything, kanban_task=card, steer_available=True,
        environment={"os": "windows", "shell": "bash"})
        for surface in ("web", "voice", "cli", "telegram") for card in (None, "t_1"))
    words = set(re.findall(r"(?<![\w./<])[a-z]+(?:_[a-z]+)+(?![\w/>])", text)) - set(re.findall(r"<(\w+)>", text))
    assert words - set(hub.tools) == {"has_more", "reply_count", "task_id"}, "a name that is no tool here"
    assert {"terminal_run", "file_read", "web_search", "execute_code", "skill_view", "kanban_show"} <= words

    def arguments(tool):
        return hub.tools[tool]["input_schema"]["properties"]
    acts_on_a_card = {name for name in words if name.startswith("kanban_")} - {"kanban_create", "kanban_list"}
    assert len(acts_on_a_card) == 7 and all("task_id" in arguments(name) for name in acts_on_a_card)
    assert "reason" in arguments("kanban_block") and "summary" in arguments("kanban_complete")
    assert "name" in arguments("skill_view") and {"regex", "glob"} <= set(arguments("file_search"))
    assert set(re.findall(r"target='(\w+)'", text)) == set(TARGETS)
    for page in re.findall(r"docs/\w+\.md", text):
        assert (Path(__file__).parents[1] / page).is_file(), page
