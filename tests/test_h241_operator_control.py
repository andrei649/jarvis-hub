"""H241: the owner manages an MCP server from the hub, and lists and stops what one conversation left running.

One booted hub serves the file. The MCP server is a real program on stdio; the background programs are real
ones, asked for by a scripted model in a chat turn and started once the owner accepted their cards over HTTP.
"""
from __future__ import annotations

import os
import re
import sys

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, estop, session_background, settings_db
from agents.core.memory import session_index
from tests.mcp_manage_world import stdio
from tests.test_h066_chat_edit_permission import Model
from tests.test_h302_background_processes import OWNER, USER, Hub
from tests.test_h302_process_tree import PROGRAM, alive, until


class Desk(Hub):
    def here(self, chat: str, **params) -> list[str]:
        """The programs of one conversation, by id."""
        return [row["id"] for row in self.get("/api/processes", params={"session_id": chat, **params})["processes"]]

    def stop(self, ident: str, chat: str):
        return self.client.post(f"/api/processes/{ident}/stop", params={"session_id": chat}, headers=OWNER)

    def mcp(self, method: str, path: str = "", body=None) -> dict:
        answer = self.client.request(method, "/api/admin/mcp" + path, json=body, headers=OWNER)
        assert answer.status_code == 200, (method, path, answer.text)
        return answer.json()

    def move(self, command: str, chat: str) -> str:
        """Send a command that takes *chat* to another conversation; the id it goes on under."""
        answer = self.client.post("/chat", headers=OWNER, json={"message": command, "session_id": chat})
        assert answer.status_code == 200, answer.text
        return answer.json()["session_id"]


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    from agents import web

    before, home = dict(os.environ), tmp_path_factory.mktemp("h241")
    root = (home / "files").resolve()
    root.mkdir()
    (root / "program.py").write_text(PROGRAM, encoding="utf-8")
    model = Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(root),
            "JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"], "JARVIS_USER_TOKEN": USER["X-User-Token"],
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "JARVIS_ACTION_KERNEL": "1", "JARVIS_TERMINAL_TARGETS": "1", "JARVIS_TERMINAL_LOCAL_HOST": "1",
            "JARVIS_TERMINAL_LOCAL_ROOTS": str(root), "JARVIS_KEY_DIR": str(home / "keys"),
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True, "project_dir": str(root)})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        with TestClient(web.app) as client:
            yield Desk(client, web.orch, root, model)
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture(autouse=True)
def nothing_left(hub):
    yield
    estop.disengage()
    hub.client.portal.call(hub.orch.processes.shutdown)


@pytest.fixture
def chats(hub, request):
    """Two conversations of this test, each with one program that runs in the background."""
    names = [f"{re.sub(r"[^A-Za-z0-9]", "_", request.node.name)[-60:]}_{side}" for side in ("a", "b")]
    return [(hub.new_chat(name), hub.start(side, chat=name)) for name, side in zip(names, ("left", "right"), strict=True)]


# ── an MCP server, from the first test to its removal ────────────────────────

def test_the_owner_manages_an_mcp_server_from_the_first_test_to_its_removal(hub):
    command = stdio("tools")
    tried = hub.mcp("POST", "/probe", {"name": "desk", "transport": "stdio", "command": command})
    assert tried["ok"] is True and tried["tools"], tried
    assert "desk" not in [row["name"] for row in hub.mcp("GET")["servers"]]           # a test saves nothing

    hub.mcp("POST", "", {"name": "desk", "transport": "stdio", "command": command, "unchecked": True})
    connected = hub.mcp("POST", "/desk/connect", {})
    assert connected["ok"] is True, connected

    def row():
        return next(row for row in hub.mcp("GET")["servers"] if row["name"] == "desk")

    assert row()["connected"] is True and row()["tools"]
    assert hub.mcp("POST", "/desk/refresh", {})["ok"] is True
    hub.mcp("POST", "/desk/disconnect", {})
    assert row()["connected"] is False
    hub.mcp("DELETE", "/desk")
    assert "desk" not in [row["name"] for row in hub.mcp("GET")["servers"]]
    for method, path in (("GET", ""), ("POST", "/probe"), ("DELETE", "/desk")):
        assert hub.client.request(method, "/api/admin/mcp" + path, json={}, headers=USER).status_code in (401, 403)


# ── the programs of one conversation ─────────────────────────────────────────

def test_a_conversation_lists_its_own_program_and_stops_only_that_one(hub, chats):
    (a, left), (b, right) = chats
    assert hub.here(a) == [left["id"]] and hub.here(b) == [right["id"]]
    assert {left["id"], right["id"]} <= {row["id"] for row in hub.get("/api/processes")["processes"]}
    pids = {row["id"]: hub.pids(row) for row in (left, right)}

    refused = hub.stop(right["id"], a)                       # one window cannot end the other's work
    assert refused.status_code == 404 and refused.json()["reason"] == "process_unknown", refused.text
    assert all(alive(pid) for pid in pids[right["id"]])

    ended = hub.stop(left["id"], a)
    assert ended.status_code == 200 and ended.json()["why"] == "owner", ended.text
    assert not any(alive(pid) for pid in pids[left["id"]]) and all(alive(pid) for pid in pids[right["id"]])
    assert hub.here(a) == [left["id"]] and hub.here(a, running=True) == []
    assert hub.client.get("/api/processes", params={"session_id": a}, headers=USER).status_code in (401, 403)


def test_it_can_be_stopped_while_the_emergency_stop_is_on_and_a_stop_twice_changes_nothing(hub, chats, monkeypatch):
    (a, left), _ = chats
    monkeypatch.setattr(hub.orch.processes, "_estop", lambda: False)      # the switch ends them itself; here only the route is asked
    estop.engage("test")
    first = hub.stop(left["id"], a).json()
    again = hub.stop(left["id"], a).json()
    assert (first["status"], first["why"], first["ended_at"]) == ("stopped", "owner", again["ended_at"])


@pytest.mark.parametrize("asked", ["nobody-has-this-name", "../etc", "x" * 400])
def test_a_conversation_that_is_not_there_has_no_programs_and_stops_none(hub, chats, asked):
    (_a, left), _ = chats
    listed = hub.client.get("/api/processes", params={"session_id": asked}, headers=OWNER)
    assert listed.status_code == 422 or listed.json()["processes"] == []
    assert hub.stop(left["id"], asked).status_code in (404, 422)
    assert hub.record(left["id"])["status"] == "running"


def test_the_programs_go_with_a_conversation_that_goes_on_under_another_id(hub, chats):
    (a, left), (_b, right) = chats
    copy = hub.move("/branch", a)                            # a copy is another window: the work stays with the original
    assert copy != a and hub.here(copy) == [] and hub.here(a) == [left["id"]]
    moved = hub.move("/undo", a)
    assert moved not in (a, copy) and hub.here(moved) == [left["id"]] and hub.here(a) == hub.here(copy) == []
    assert hub.stop(left["id"], copy).status_code == 404 and hub.stop(right["id"], moved).status_code == 404
    assert hub.stop(left["id"], moved).status_code == 200

    # It is told where the conversation goes on, once.
    def told(chat):
        turns = hub.client.get(f"/sessions/{chat}/transcript", headers=OWNER).json()["turns"]
        return sum(f"The background program {left['id']} is over." in turn["content"] for turn in turns)

    def scan():
        hub.client.portal.call(session_background.scan, hub.orch)
        return left["id"] not in [row["id"] for row in hub.orch.processes.untold(0)]

    until(scan)
    assert (told(moved), told(a), told(copy)) == (1, 0, 0)


def test_a_start_that_was_approved_after_the_conversation_moved_belongs_to_where_it_went(hub):
    chat = hub.new_chat("late-yes")
    (card,) = hub.ask(chat, ("terminal_run", {"target": "local-host", "command": f"{sys.executable} program.py late",
                                              "cwd": str(hub.root), "background_minutes": 5}))
    moved = hub.move("/new", chat)
    hub.accept(card)
    ident = hub.orch.autonomy_queue.get(card).result["result"]["process_id"]
    assert hub.here(moved) == [ident] and hub.here(chat) == []


def test_a_program_started_again_belongs_to_the_conversation_of_the_first(hub, chats):
    (a, left), _ = chats
    card = hub.post(f"/api/processes/{left['id']}/restart").json()["task_id"]
    hub.accept(card)
    second = hub.orch.autonomy_queue.get(card).result["result"]["process_id"]
    assert hub.here(a) == [second, left["id"]]


def test_closing_a_conversation_ends_its_programs_and_no_others(hub, chats):
    """H236: ``nerva sessions close`` is the same door as **close** in Sessions."""
    (a, left), (_b, right) = chats
    code, out, _err = hub.nerva("sessions", "close", a)
    assert code == 0 and "Confirmed close" in out and "Ended: 1 program." in out
    assert hub.record(left["id"])["why"] == "owner" and hub.record(right["id"])["status"] == "running"
    archived = hub.get("/sessions/page", params={"archived": True})["sessions"]
    assert a in [row.get("session_id") or row.get("id") for row in archived]


# ── in the chat, and for an agent ────────────────────────────────────────────

def test_the_chat_command_names_and_stops_what_this_conversation_runs(hub, chats):
    (a, left), (b, right) = chats
    said = hub.say("/processes here", a)
    assert left["id"] in said and right["id"] not in said
    every = hub.say("/processes", a)
    assert left["id"] in every and right["id"] in every
    ended = hub.say("/processes stop here", a)
    assert left["id"] in ended and "you stopped it" in ended and right["id"] not in ended
    assert hub.record(right["id"])["status"] == "running"
    assert "No program of this conversation runs" in hub.say("/processes stop here", a)
    # The owner may still name any program, from any conversation.
    assert "you stopped it" in hub.say(f"/processes stop {right['id']}", a)


def test_an_agent_cannot_end_the_work_of_another_conversation(hub, chats):
    (a, left), (b, right) = chats
    listed = {row["id"]: row["this_conversation"] for row in hub.tool(session=a, action="list")["processes"]}
    assert listed[left["id"]] is True and listed[right["id"]] is False
    refused = hub.tool(session=a, action="stop", id=right["id"])
    assert refused["ok"] is False and refused["reason"] == "process_elsewhere", refused
    assert f"/processes stop {right['id']}" in refused["detail"]             # the way out is the owner's
    assert hub.record(right["id"])["status"] == "running"
    ended = hub.tool(session=a, action="stop", id=left["id"])
    assert ended["ok"] is True and ended["why"] == "agent"


def test_a_program_of_no_conversation_is_not_called_this_conversations_and_any_agent_may_end_it(hub, chats, monkeypatch):
    """One that a scheduled job asked for, for example."""
    from agents.core import subagents

    (a, _left), _ = chats
    with monkeypatch.context() as patch:
        patch.setattr(subagents, "conversation_origin", lambda: None)
        loose = hub.start("loose", chat=a)["id"]
    listed = {row["id"]: row["this_conversation"] for row in hub.tool(session=a, action="list")["processes"]}
    assert listed[loose] is False and loose not in hub.here(a)
    assert hub.tool(session=a, action="stop", id=loose)["why"] == "agent"
