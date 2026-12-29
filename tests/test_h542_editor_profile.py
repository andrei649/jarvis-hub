"""H542: a conversation an editor opened is offered the coding tools and no others.

One booted hub with a scripted model, over its own routes: what is checked is the list of tools in the
request the model received, and what a tool that was not on it answers.
"""
from __future__ import annotations

import json
import shlex
import sys

import pytest

from agents.core import settings_db, tool_profiles
from agents.core.llm.request_context import session_scope
from agents.core.mcp.client import MCPServer
from tests.support import scripted_mcp_server
from tests.terminal_chat_rig import OWNER, REPO, served, tool

pytestmark = pytest.mark.timeout(180)

EVERY_HUB_HAS = {"echo", "time", "file_read", "file_list", "file_search", "file_write", "file_patch", "file_delete",
                 "terminal_run", "web_search", "web_extract", "session_search", "skills_list", "skill_view",
                 "memory", "todo", "clarify"}
MAY_ALSO_HAVE = {"process", "execute_code", "search_memory", "skill_propose", "vision_analyze"}


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    with served(tmp_path_factory.mktemp("h542")) as running:
        running.project = running.folder / "shop"
        running.project.mkdir()
        yield running


@pytest.fixture(autouse=True)
def shipped_list():
    yield
    settings_db.put_category("llm", {"editor_tools": list(tool_profiles.DEFAULT_EDITOR_TOOLS)})


def choose(hub, names):
    """The owner's setting, written as the settings page writes it."""
    return hub.client.put("/api/admin/settings/llm", headers=OWNER, json={"values": {"editor_tools": names}})


def open_chat(hub, **earlier) -> str:
    answer = hub.client.post("/api/acp/sessions", headers=OWNER, json={"cwd": str(hub.project), **earlier})
    assert answer.status_code == 200, answer.text
    hub.holders = {**getattr(hub, "holders", {}), answer.json()["session_id"]: answer.json()["holder"]}
    return answer.json()["session_id"]


def let_go(hub, sid: str) -> None:
    done = hub.client.delete(f"/api/acp/sessions/{sid}", headers={**OWNER, "X-ACP-Holder": hub.holders[sid]})
    assert done.status_code == 200, done.text


def turn(hub, sid: str | None, *steps, say: str = "what now?") -> list[dict]:
    """One message; the events of the hub's answer."""
    hub.model.play(*(steps or (["Done."],)))
    body = {"message": say, "tool_events": True, **({"session_id": sid} if sid else {})}
    with hub.client.stream("POST", "/chat/stream", headers=OWNER, json=body) as answer:
        assert answer.status_code == 200
        lines = list(answer.iter_lines())
    return [json.loads(line[6:]) for line in lines if line.startswith("data: {")]


def offered(hub, sid: str | None) -> set[str]:
    turn(hub, sid)
    return hub.model.offered[0]


def test_an_editors_chat_is_offered_the_coding_tools_and_the_owners_own_page_everything(hub):
    page = offered(hub, None)
    editor = offered(hub, open_chat(hub))
    assert EVERY_HUB_HAS <= editor <= EVERY_HUB_HAS | MAY_ALSO_HAVE
    assert editor < page                                  # it narrows what the owner has, and adds nothing
    assert {"canvas_point", "desktop_plan", "operator_plan", "propose_job"} <= page - editor
    assert offered(hub, None) == page                     # the page's next message is not narrowed


def test_what_the_prompt_is_built_from_is_the_editors_offer_too(hub, monkeypatch):
    """Skills, and the search the hub makes before the model is asked, go by what the agent is offered."""
    seen = []
    runtime = hub.orch.agent_tool_runtime
    read = runtime.offered_names
    monkeypatch.setattr(runtime, "offered_names", lambda agent: seen.append(read(agent)) or seen[-1])
    sid = open_chat(hub)
    given = offered(hub, sid)
    assert seen and all(names == given for names in seen)


def test_a_tool_outside_the_list_is_refused_when_the_model_asks_for_it_anyway(hub):
    turn(hub, open_chat(hub), tool("desktop_plan", goal="open the calculator"), ["It said no."])
    assert "tool_not_allowed" in hub.model.asked[-1]
    turn(hub, None, tool("desktop_plan", goal="open the calculator"), ["Fine."])
    assert "tool_not_allowed" not in hub.model.asked[-1]


def test_a_loaded_and_a_forked_chat_keep_the_list_and_so_does_the_page_that_opens_one(hub):
    sid = open_chat(hub)
    first = offered(hub, sid)
    assert offered(hub, open_chat(hub, fork=sid)) == first
    let_go(hub, sid)
    assert open_chat(hub, load=sid) == sid
    assert offered(hub, sid) == first


def test_the_owner_adds_and_takes_away_a_tool_and_the_next_message_has_it(hub):
    sid = open_chat(hub)
    changed = choose(hub, ["@files", "canvas_point"])
    assert changed.status_code == 200, changed.text
    assert offered(hub, sid) == {"file_read", "file_list", "file_search", "file_write", "file_patch", "file_delete",
                                 "canvas_point"}
    # A card that waits is judged by the list of the moment it runs.
    target = hub.project / "price.txt"
    turn(hub, sid, tool("file_write", path=str(target), content="9\n"), ["I asked."])
    card = hub.client.get("/autonomy/approvals", headers=OWNER).json()["pending"][0]
    choose(hub, ["file_read"])
    said = hub.client.post(f"/autonomy/tasks/{card['id']}/decision", headers=OWNER, json={"action": "accept"})
    assert said.status_code == 200, said.text
    hub.client.portal.call(lambda: hub.orch.autonomy.tick(limit=5, task_id=card["id"]))
    task = next(row for row in hub.client.get("/autonomy/tasks?limit=50", headers=OWNER).json()["tasks"]
                if row["id"] == card["id"])
    assert "permission_revoked" in json.dumps(task) and "llm.editor_tools" in json.dumps(task)
    assert not target.exists()


def test_a_list_that_cannot_be_read_offers_nothing_and_a_wrong_one_is_not_saved(hub):
    for wrong in ("file_read", {"web": ["file_read"]}, ["@no such"], [""], [3], ['["file_read"', '"todo"]']):
        refused = choose(hub, wrong)
        assert refused.status_code == 422, refused.text
    owner = tool_profiles.ToolPosture("operator", "owner", "web", editor="acp_" + "1" * 24)

    def unreadable(key, default):
        if key == "llm.editor_tools":
            raise OSError("the store is locked")
        return default

    assert tool_profiles.resolve_tools([{"name": "file_read"}], posture=owner, settings=unreadable)[0] == []
    assert tool_profiles.resolve_tools([{"name": "file_read"}], posture=owner,
                                       settings=lambda key, default: "everything" if key == "llm.editor_tools"
                                       else default)[0] == []


def test_the_list_never_gives_what_the_speaker_may_not_have():
    rows = [{"name": "file_read", "gated": False}, {"name": "file_write", "gated": True}, {"name": "memory"}]
    for surface, who in tool_profiles.POSTURES:
        plain = tool_profiles.resolve_tools(rows, posture=tool_profiles.ToolPosture(surface, who))[0]
        narrowed = tool_profiles.resolve_tools(
            rows, posture=tool_profiles.ToolPosture(surface, who, editor="acp_" + "1" * 24),
            settings=lambda key, default: ["*"] if key == "llm.editor_tools" else default)[0]
        assert narrowed == plain, (surface, who)


def test_of_the_mcp_servers_a_chat_gets_the_ones_its_own_editor_brought(hub):
    look = [{"name": "lookup", "description": "look", "inputSchema": {"type": "object", "properties": {}},
             "annotations": {"readOnlyHint": True}}]
    tools = hub.home / "tools.json"
    tools.write_text(json.dumps(look), encoding="utf-8")
    argv = [scripted_mcp_server.__file__, str(tools), str(hub.home / "receipts.jsonl")]
    mine = MCPServer(name="mailbox", transport="stdio", command=shlex.join([sys.executable, *argv]), cwd=str(REPO),
                     trust="read-only")
    hub.orch.mcp.register(mine)
    assert hub.client.portal.call(hub.orch.mcp.connect_server, "mailbox"), mine.last_error
    try:
        sid, other = open_chat(hub), open_chat(hub)
        brought = hub.client.post(f"/api/acp/sessions/{sid}/mcp", headers={**OWNER, "X-ACP-Holder": hub.holders[sid]},
                                  json={"name": "docs", "command": sys.executable, "args": argv})
        assert brought.status_code == 200 and brought.json()["connected"], brought.text
        assert "mcp__mailbox__lookup" in offered(hub, None)
        assert {name for name in offered(hub, sid) if name.startswith("mcp__")} == {f"mcp__acp_{sid[4:12]}_docs__lookup"}
        assert not {name for name in offered(hub, other) if name.startswith("mcp__")}
        choose(hub, ["mcp__mailbox__*"])
        assert offered(hub, other) == {"mcp__mailbox__lookup"}
    finally:
        hub.client.portal.call(hub.orch.mcp.remove_server, "mailbox")


def test_a_script_of_an_editors_chat_reaches_the_same_tools(hub):
    from agents.core.commands import Principal
    from agents.core.sandbox_invocation import bind

    rows = [{"name": name, "gated": False} for name in ("file_read", "canvas_point", "desktop_plan")]
    who = Principal(channel="web", admin=True)
    with session_scope("acp_" + "1" * 24):
        invocation, _ = bind(tools=rows, agent="jarvis", principal=who, shared_session=False)
    assert invocation.offered == {"file_read"}
    assert bind(tools=rows, agent="jarvis", principal=who, shared_session=False)[0].offered == {
        "file_read", "canvas_point", "desktop_plan"}


def test_what_a_script_of_an_editors_chat_asks_for_is_judged_by_the_editors_list_when_it_runs(hub):
    from agents.core.commands import Principal
    from agents.core.sandbox_invocation import bind
    from agents.core.tool_rpc_runtime import ToolCallBroker

    server, sid = hub.orch.tool_rpc, open_chat(hub)
    choose(hub, ["file_read", "file_write"])
    target = hub.project / "from-a-script.txt"
    with session_scope(sid):
        invocation, _ = bind(tools=server.tools(), agent="jarvis", principal=Principal(channel="web", admin=True),
                             shared_session=False, settings=hub.orch.get_setting)
    broker = ToolCallBroker(server, invocation)
    (hub.project / "seen.txt").write_text("7\n", encoding="utf-8")
    assert hub.client.portal.call(broker.call, "file_read", {"path": str(hub.project / "seen.txt")})["ok"] is True
    asked = hub.client.portal.call(broker.call, "file_write", {"path": str(target), "content": "9\n"})
    assert asked["reason"] == "approval_required", asked
    choose(hub, ["file_read"])
    said = hub.client.post(f"/autonomy/tasks/{asked['task_id']}/decision", headers=OWNER, json={"action": "accept"})
    assert said.status_code == 200, said.text
    hub.client.portal.call(lambda: hub.orch.autonomy.tick(limit=5, task_id=asked["task_id"]))
    result = json.dumps(hub.orch.autonomy_queue.get(asked["task_id"]).result)
    assert "permission_revoked" in result and "llm.editor_tools" in result
    assert not target.exists()


def test_an_editors_chat_reads_its_skills_as_a_coding_chat_does():
    from agents.core.skills.visibility import coding_posture

    named = [entry for entry in tool_profiles.DEFAULT_EDITOR_TOOLS if not entry.startswith("@")]
    groups = [name for entry in tool_profiles.DEFAULT_EDITOR_TOOLS if entry.startswith("@")
              for name in tool_profiles.resolve_toolset(entry[1:])]
    assert coding_posture([*groups, *named]) and not coding_posture([*groups, *named, "canvas_point"])
    shipped = next(row for row in settings_db.DEFAULTS if (row["category"], row["key"]) == ("llm", "editor_tools"))
    assert tuple(shipped["value"]) == tool_profiles.DEFAULT_EDITOR_TOOLS
