"""H227: the inspector answers for one saved conversation, with what its next message would find.

One booted hub serves the file. What the inspector says is held against what the model server then
received for a message of that conversation, and against another conversation that differs.
"""
from __future__ import annotations

import io
import json
import os
import urllib.error
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.cli.client import HubClient
from agents.cli.nerva import Context, main
from agents.core import checkpoint, inspector, settings_db
from agents.core.acp import sessions as acp_sessions
from agents.core.kernel import plan_mode
from agents.core.memory import session_index
from agents.core.security import anchor
from agents.core.skills.loader import Skill
from tests.test_h066_chat_edit_permission import Model

OWNER = {"X-Admin-Token": "h227-owner"}
HOUSE_RULE = "In this project every bolt is metric."


def _skill(folder, name, description, *, command: bool):
    path = folder / name
    path.mkdir(parents=True)
    skill = Skill(name, path, {"name": name, "description": description,
                               "commands": [{"command": name, "description": "run it"}] if command else []})
    skill.trusted = True
    skill.view_files = {"SKILL.md": f"# {name}\n".encode()}
    if command:
        async def run(args, context=None):
            return "ran"

        skill.register_command(name, run)
    return skill


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    from agents import web
    from agents.core.mcp.client import MCPServer, MCPTool
    from agents.core.routers._deps import admin_guard, user_guard

    before, home = dict(os.environ), tmp_path_factory.mktemp("h227")
    root, project = home / "work", home / "work" / "bench"
    project.mkdir(parents=True)
    (project / "AGENTS.md").write_text(HOUSE_RULE + "\n", encoding="utf-8")
    model = Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_ADMIN_TOKEN": "h227-owner", "JARVIS_USER_TOKEN": "h227-user",
            "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(root), "JARVIS_LM_STUDIO_URL": model.url,
            "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "", "JARVIS_KEY_DIR": str(home / "keys"),
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        patch.setattr(anchor.IntentLog.__init__, "__defaults__", (home / "intent_log.json", None))
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        with TestClient(web.app) as client:
            orch = web.orch
            for guard in (web._user_guard, web._admin_guard, user_guard, admin_guard):
                patch.delitem(web.app.dependency_overrides, guard, raising=False)
            orch.skills.skills["bolt-table"] = _skill(home / "skills", "bolt-table", "looks up a thread", command=True)
            orch.skills.skills["house-style"] = _skill(home / "skills", "house-style", "how we write", command=False)
            for sid in ("chat-plan", "chat-plain"):
                client.portal.call(orch.new_session, sid)
            opened = client.post("/api/acp/sessions", headers=OWNER, json={"cwd": str(project)})
            assert opened.status_code == 200, opened.text
            editor = opened.json()["session_id"]
            name = acp_sessions.server_name(editor, "notes")
            handed = MCPServer(name, transport="streamable-http", url="https://notes.example/mcp")
            handed.session_scope, handed._http = editor, SimpleNamespace(initialized=True)
            handed.tools = [MCPTool(name="search", description="find a note", input_schema={"type": "object"},
                                    server=name, annotations={"readOnlyHint": True})]
            orch.mcp.register(handed)
            for sid in ("chat-plan", "chat-plain"):
                said = client.post("/chat", headers=OWNER, json={"message": "hello there", "session_id": sid})
                assert said.status_code == 200, said.text
            orch.checkpoints.rename_session("chat-plan", "Shelf plans")
            planned = client.post("/chat", headers=OWNER, json={"message": "/plan a shelf for the bench", "session_id": "chat-plan"})
            assert planned.status_code == 200, planned.text
            yield SimpleNamespace(client=client, orch=orch, model=model, editor=editor, server=name,
                                  plans=plan_mode.default_store())
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture(autouse=True)
def the_hubs_own_plans(hub, monkeypatch):
    monkeypatch.setattr(plan_mode, "_DEFAULT", hub.plans)     # each test of the suite gets an empty store otherwise


def look(hub, session=None, **query):
    got = hub.client.get("/api/admin/inspector", headers=OWNER,
                         params={**({"session": session} if session else {}), **query})
    assert got.status_code == 200, got.text
    return got.json()


def names(payload):
    return {row["name"] for row in payload["tools"]["offered"]}


def test_the_tools_skills_and_prompt_it_shows_are_the_ones_the_next_message_sends(hub):
    seen = look(hub, "chat-plain")
    hub.model.requests.clear()
    said = hub.client.post("/chat", headers=OWNER, json={"message": "what is next?", "session_id": "chat-plain"})
    assert said.status_code == 200
    sent = next(request for request in hub.model.requests if request.get("tools"))
    offered = {tool["function"]["name"] for tool in sent["tools"]}
    assert offered <= names(seen) | {"tool_search", "tool_describe", "tool_call"}
    assert "file_read" in names(seen) and (offered >= names(seen) or offered & {"tool_search", "tool_describe"})
    words = "\n".join(str(message.get("content")) for message in sent["messages"])
    rows = [row for group in seen["skills"]["groups"] for row in group["skills"]]
    assert {"bolt-table", "house-style"} <= {row["skill"] for row in rows}
    assert all(f"    - {row['text']}" in words for row in rows) and seen["skills"]["count"] == len(rows)
    # the skill without a command was in the prompt and missing from the list before
    assert "house-style" not in {row["skill"] for row in seen["skills"]["rows"]}
    # word for word, the whole of it
    assert [message["content"] for message in sent["messages"] if message["role"] == "system"] == [
        seen["system_prompt"]["system"]]


def test_plan_mode_is_this_conversations_alone_and_marks_what_would_be_refused(hub):
    planned, plain = look(hub, "chat-plan", section="tools")["tools"], look(hub, "chat-plain", section="tools")["tools"]
    refused = {row["name"] for row in planned["offered"] if row.get("refused") == "plan_mode"}
    assert planned["plan_mode"] is True and "file_write" in refused and "file_read" not in refused
    assert plain["plan_mode"] is False and not any(row.get("refused") for row in plain["offered"])
    # the door says the same
    assert plan_mode.tool_denial("file_write", gated=True, risk=None, session_id="chat-plan")
    assert "plan_mode" not in look(hub, section="tools")["tools"]        # no conversation, no claim


def test_an_editors_server_and_folder_show_in_its_own_conversation_only(hub):
    mine, other, none = look(hub, hub.editor), look(hub, "chat-plain"), look(hub)
    row = next(server for server in mine["mcp"]["servers"] if server["name"] == hub.server)
    assert (row["one_conversation"], row["offered"], row["offered_names"]) == (True, 1, ["search"])
    assert any(name.startswith("mcp__") for name in names(mine)) and not any(name.startswith("mcp__") for name in names(other))
    assert hub.server not in {server["name"] for server in other["mcp"]["servers"]}
    assert next(s for s in none["mcp"]["servers"] if s["name"] == hub.server)["offered"] == 0
    assert HOUSE_RULE in mine["system_prompt"]["turn"]
    assert HOUSE_RULE not in other["system_prompt"]["turn"] + none["system_prompt"]["turn"]


def test_the_status_names_the_conversation_its_own_choices_and_how_full_it_is(hub):
    assert hub.client.post("/chat", headers=OWNER, json={
        "message": "/reasoning high", "session_id": "chat-plan"}).status_code == 200
    planned, plain = look(hub, "chat-plan"), look(hub, "chat-plain")
    assert planned["session"] == {"id": "chat-plan", "title": "Shelf plans"}
    assert planned["status"]["runtime"]["reasoning"] == "high" != plain["status"]["runtime"]["reasoning"]
    meter = hub.client.get("/sessions/chat-plan/context", headers=OWNER).json()
    context = planned["status"]["context"]
    assert (context["window"], context["turns"]) == (
        meter["window"], next(row["turns"] for row in meter["categories"] if row["name"] == "history"))
    assert context["turns"] > 0 and context["used"] > 0 and context["history_tokens"] > 0
    assert "context" not in look(hub)["status"] and "session" not in look(hub)
    # after a restart its messages are only in its file: never counted as none
    turns = hub.orch.memory.conversation.sessions.pop("chat-plan")
    try:
        assert "since the hub started" in look(hub, "chat-plan", section="status")["status"]["context"]["error"]
    finally:
        hub.orch.memory.conversation.sessions["chat-plan"] = turns


def test_a_look_changes_nothing(hub, monkeypatch):
    record = acp_sessions._SESSIONS[hub.editor]
    seen, frozen = record.seen, getattr(hub.orch, "_core_block_cache", None)
    default, asked = hub.orch._session_id_default, len(hub.model.requests)
    rows = hub.orch.checkpoints._conn.execute("SELECT * FROM sessions ORDER BY id").fetchall()
    first = look(hub, hub.editor)
    assert look(hub, hub.editor) == first
    assert acp_sessions._SESSIONS[hub.editor].seen == seen                  # its lease is not renewed
    assert getattr(hub.orch, "_core_block_cache", None) == frozen
    assert hub.orch._session_id_default == default
    assert hub.orch.checkpoints._conn.execute("SELECT * FROM sessions ORDER BY id").fetchall() == rows
    assert not [r for r in hub.model.requests[asked:] if r.get("messages")]  # and no model is asked


def test_it_is_the_owners_alone_and_says_what_it_cannot_find(hub):
    path = "/api/admin/inspector"
    assert hub.client.get(path, params={"session": "chat-plan"},
                          headers={"X-User-Token": "h227-user"}).status_code in (401, 403)
    assert look(hub, "Shelf plans")["session"]["id"] == "chat-plan"         # a title names it too
    for asked, status in (("no-such-chat", 404), ("chat-pl", 409), ("../../etc", 404), (" ", 400), ("x" * 200, 422)):
        assert hub.client.get(path, params={"session": asked}, headers=OWNER).status_code == status, asked
    hub.client.portal.call(hub.orch.new_session, acp_sessions.PREFIX + "0" * 32)
    gone = hub.client.get(path, params={"session": acp_sessions.PREFIX + "0" * 32}, headers=OWNER)
    assert gone.status_code == 409 and "editor" in gone.json()["detail"]


def test_a_channels_chat_is_looked_at_through_its_channel(hub):
    chat = "ch_telegram_sender_" + "ab12" * 5
    hub.client.portal.call(hub.orch.new_session, chat)
    seen = look(hub, chat, section="tools")
    assert (seen["view"], seen["tools"]["channel"]) == ("inbound-owner@telegram", "telegram")
    assert look(hub, chat, section="tools", view="owner")["view"] == "owner"
    moved = SimpleNamespace(_channel_sessions={chat: "session_new"})
    assert inspector.session_view(moved, "session_new") == "inbound-owner@telegram"     # after /new there
    assert inspector.session_view(moved, "session_other") == "owner"
    assert inspector.session_view(moved, "ch_unknown_sender_" + "ab12" * 5) == "owner"


# ── in the terminal ──────────────────────────────────────────────────────────


def nerva(hub, *words):
    def opener(request, timeout=None):
        reply = hub.client.request(request.get_method(), "/" + request.full_url.split("/", 3)[3],
                                   content=request.data, headers=dict(request.header_items()))
        body = io.BytesIO(reply.content)
        if reply.status_code >= 400:
            raise urllib.error.HTTPError(request.full_url, reply.status_code, "refused", {}, body)
        return body

    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={}, out=out, err=err, inp=io.StringIO(""),
                  client_factory=lambda _env: HubClient(opener=opener, admin_token="h227-owner"))
    return SimpleNamespace(code=main(list(words), context=ctx) if words else None, out=out, err=err, ctx=ctx)


def test_nerva_inspect_session_shows_every_part_of_that_conversation(hub):
    said = nerva(hub, "inspect", "--session", "Shelf plans")
    text = said.out.getvalue()
    assert said.code == 0 and "chat     Shelf plans · chat-plan" in text, said.err.getvalue()
    assert "messages kept" in text and "plan mode:" in text and "refused in plan mode" in text
    assert "    house-style: how we write" in text and "--- system ---" in text
    whole = json.loads(nerva(hub, "inspect", "--session", "chat-plan", "--json").out.getvalue())
    assert whole["session"]["id"] == "chat-plan"
    lost = nerva(hub, "inspect", "--session", "nothing here")
    assert lost.code != 0 and "no saved conversation has that id or title" in lost.err.getvalue()


def test_inspect_in_an_open_chat_is_about_that_chat(hub, tmp_path, monkeypatch):
    from agents.cli import repl as R

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    said = nerva(hub)
    chat = R.Repl(said.ctx, reader=lambda _prompt: "", session_id="chat-plan")
    chat.local("/inspect")
    panel = said.err.getvalue()
    for part in ("chat     Shelf plans", "status   nerva", "context  about", "tools    ", "plan mode:", "skills   ",
                 "mcp      ", "prompt   "):
        assert part in panel, (part, panel)
    assert "--- system ---" not in panel and "house-style" not in panel        # one line for each part
    chat.local("/inspect skills")
    assert "house-style: how we write" in said.err.getvalue()
    chat.local("/inspect everything")
    assert "/inspect takes one of: status, tools, skills, mcp, prompt" in said.err.getvalue()
