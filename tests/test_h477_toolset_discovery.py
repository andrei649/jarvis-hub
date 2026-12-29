"""H477 — a program asks this hub which tools and skills there are, and gets what is registered now.

The hub, its tool server, its key store and the connected MCP server are real; the model is a
stand-in that notes which tools each question came with. What discovery says a caller is offered is
held against what the model was given in a turn of that same caller.
"""
from __future__ import annotations

import shlex
import sys
from pathlib import Path

import httpx
import pytest

from agents.core import settings_db
from agents.core.mcp.client import MCPServer
from agents.core.openai_api.store import get_store
from tests.terminal_chat_rig import OWNER, served

SHELF = Path(__file__).resolve().parent / "fixtures" / "mcp_fake_server.py"
HOUSE = {"X-User-Token": "a-guest-of-the-house"}


def put(hub, category, values):
    """Store the owner's settings, and take them up as the hub does when a write is noticed."""
    settings_db.put_category(category, values)
    hub.client.portal.call(hub.orch.load_runtime_settings)


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    with served(tmp_path_factory.mktemp("h477")) as hub:
        store = get_store()
        hub.keys = {"key of the owner": store.issue("my scripts", owner=True), "guest key": store.issue("a chat app")}
        yield hub


@pytest.fixture
def hub(booted, monkeypatch):
    from agents import web

    monkeypatch.setattr(web.app, "dependency_overrides", {})        # the suite opens the user door; here it is the door
    monkeypatch.setenv("JARVIS_USER_TOKEN", HOUSE["X-User-Token"])
    put(booted, "openai_api", {"enabled": True, "rate_limit_per_min": 600})
    booted.model.play()
    with httpx.Client(base_url=booted.url, timeout=20) as booted.http:
        yield booted
    put(booted, "openai_api", {"enabled": False})


def headers(hub, who):
    if who in hub.keys:
        return {"Authorization": f"Bearer {hub.keys[who][0]}"}
    return {"owner": OWNER, "guest": HOUSE}[who]


def toolsets(hub, who="owner", **params):
    answer = hub.http.get("/v1/toolsets", headers=headers(hub, who), params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()


def group(listing, ident):
    return next((row for row in listing["data"] if row["id"] == ident), None)


def names(listing, *, offered=None):
    """The tools of all groups; with *offered*, those that a turn of the caller is (not) given."""
    return {tool["name"] for row in listing["data"] for tool in row["tools"]
            if offered is None or tool.get("offered", True) is offered}


def registered(hub):
    """What the tool server itself answers to an owner's turn. One that is not set up is not there."""
    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal

    async def ask():
        bind_turn_principal(Principal(channel="web", admin=True))
        return {row["name"] for row in hub.orch.tool_rpc.tools(live=False)}
    return hub.client.portal.start_task_soon(ask).result(10)


def turn(hub, who):
    """One message of this caller, through the door this caller has. The tools that the model was given."""
    hub.model.play()
    if who in hub.keys:
        answer = hub.http.post("/v1/chat/completions", headers=headers(hub, who),
                               json={"model": "nerva", "messages": [{"role": "user", "content": f"hello from {who}"}]})
    else:
        session = {} if who == "guest" else {
            "session_id": hub.http.post("/v1/runs", headers=OWNER, json={"input": "/status"}).json()["session_id"]}
        answer = hub.http.post("/chat", headers=headers(hub, who), json={"message": "hello", **session})
    assert answer.status_code == 200, answer.text
    assert hub.model.offered, answer.text
    return hub.model.offered[0]


CALLERS = ["owner", "guest", "key of the owner", "guest key"]


@pytest.mark.parametrize("who", CALLERS)
def test_what_a_caller_is_told_is_what_the_model_is_given_in_their_turn(hub, who):
    listing = toolsets(hub, who)
    assert names(listing, offered=True) == turn(hub, who)
    owner = who in {"owner", "key of the owner"}
    assert listing["scope"]["principal"] == ("owner" if owner else "guest")
    if owner:
        assert names(listing) == registered(hub)
        for row in listing["data"]:
            for tool in row["tools"]:
                assert tool["offered"] or (tool["withheld"] and tool["why"])
    else:
        # Nothing says that this hub has more than that.
        assert names(listing) < registered(hub) and "file_write" not in str(listing)
        assert not {"available", "missing"} & {key for row in listing["data"] for key in row}


def test_a_tool_shows_from_its_registration_to_its_end(hub):
    server = hub.orch.tool_rpc
    before = toolsets(hub)
    assert "tide_table" not in names(before)

    async def handler(**_args):
        return "high at noon"

    async def register():
        server.register_tool("tide_table", handler, description="When the tide\n is  high.")
    hub.client.portal.call(register)
    try:
        row = next(tool for tool in group(toolsets(hub), "other")["tools"] if tool["name"] == "tide_table")
        assert row == {"name": "tide_table", "description": "When the tide is high.", "gated": False, "offered": True}
        assert "tide_table" in turn(hub, "owner")
        assert "tide_table" not in names(toolsets(hub, "guest key"))
    finally:
        hub.client.portal.call(server.unregister_tool, "tide_table")
    assert toolsets(hub) == before


def test_a_group_whose_tool_is_gone_says_so(hub):
    whole = group(toolsets(hub), "basic")
    assert (whole["available"], whole["missing"], whole["enabled"]) == (True, [], True)
    spec = hub.orch.tool_rpc._tools["echo"]

    async def take(back):
        if back:
            hub.orch.tool_rpc.register_tool("echo", spec["handler"], description=spec["description"],
                                            input_schema=spec["input_schema"], capability_id=spec["capability_id"])
        else:
            await hub.orch.tool_rpc.unregister_tool("echo")
    hub.client.portal.call(take, False)
    try:
        part = group(toolsets(hub), "basic")
        assert (part["available"], part["missing"]) == (False, ["echo"])
        assert [tool["name"] for tool in part["tools"]] == ["time"] and "echo" not in turn(hub, "owner")
    finally:
        hub.client.portal.call(take, True)
    assert group(toolsets(hub), "basic") == whole


def test_a_connected_server_is_a_group_of_its_own_until_it_goes(hub):
    manager = hub.orch.mcp
    manager.register(MCPServer("shelf", command=shlex.join([sys.executable, str(SHELF), "tools"]), trust="read_only"))
    try:
        assert group(toolsets(hub), "mcp:shelf") is None                    # known, not connected
        assert hub.client.portal.call(manager.connect_server, "shelf")
        shelf = group(toolsets(hub), "mcp:shelf")                           # no turn ran in between
        mine = {tool["name"]: tool for tool in shelf["tools"]}
        assert shelf["source"] == "mcp" and set(mine) == {n for n in registered(hub) if n.startswith("mcp__shelf__")}
        assert mine["mcp__shelf__echo"]["untrusted_description"] is True
        assert "mcp__shelf__echo" in turn(hub, "owner")
        assert group(toolsets(hub, "guest key"), "mcp:shelf") is None
        put(hub, "llm", {"guest_tools": ["echo", "time", "mcp__shelf__echo"]})
        (named,) = group(toolsets(hub, "guest key"), "mcp:shelf")["tools"]
        assert named == {"name": "mcp__shelf__echo", "description": "", "gated": False}    # a server's words stay here
    finally:
        put(hub, "llm", {"guest_tools": ["echo", "time", "todo"]})
        hub.client.portal.call(manager.remove_server, "shelf")
    assert group(toolsets(hub), "mcp:shelf") is None and names(toolsets(hub)) == registered(hub)


def test_the_owners_settings_decide_what_is_offered_and_his_own_groups_are_his(hub):
    put(hub, "llm", {"custom_toolsets": {"harbour": {"tools": ["time", "no_such_tool"], "includes": [],
                                                     "description": "For the boat."}}})
    try:
        mine = group(toolsets(hub), "harbour")
        assert (mine["source"], mine["description"]) == ("custom", "For the boat.")
        assert (mine["available"], mine["missing"], mine["enabled"]) == (False, ["no_such_tool"], True)
        for who in ("guest", "guest key"):
            assert "harbour" not in str(toolsets(hub, who)) and "boat" not in str(toolsets(hub, who))
        put(hub, "skills", {"toolsets_disabled": {"*": ["basic"]}})
        basic = group(toolsets(hub), "basic")
        assert basic["available"] is True and basic["enabled"] is False
        assert {tool["withheld"] for tool in basic["tools"]} == {"toolset_off"} and "echo" not in turn(hub, "owner")
        assert names(toolsets(hub, "guest key")) == turn(hub, "guest key")
        put(hub, "llm", {"tool_loop_enabled": False})
        off = toolsets(hub)
        assert off["tools_enabled"] is False and names(off, offered=True) == set() and names(off) == registered(hub)
        assert toolsets(hub, "guest key")["data"] == []
    finally:
        put(hub, "llm", {"custom_toolsets": {}, "tool_loop_enabled": True})
        put(hub, "skills", {"toolsets_disabled": {}})


def test_each_door_judges_its_own_credential(hub):
    for path in ("/v1/toolsets", "/v1/skills"):
        for wrong in ({}, {"X-User-Token": "a-guess"}, {"Authorization": "Bearer nrv-a-guess"},
                      {"Authorization": "Bearer"}, {**OWNER, "Authorization": "Bearer nrv-a-guess"}):
            assert hub.http.get(path, headers=wrong).status_code == 401, (path, wrong)
        assert hub.http.get(path, headers=OWNER, params={"agent": "nobody"}).status_code == 404
        put(hub, "openai_api", {"enabled": False})
        shut = [hub.http.get(url, headers=headers(hub, "key of the owner")) for url in (path, "/v1/models")]
        assert [answer.status_code for answer in shut] == [404, 404] and shut[0].json() == shut[1].json()
        assert hub.http.get(path, headers=OWNER).status_code == 200                 # the hub's own door stays open
        put(hub, "openai_api", {"enabled": True, "rate_limit_per_min": 600})


def test_a_key_does_not_open_this_computers_own_door(hub, monkeypatch):
    """On a hub without any token this computer is trusted; a request that shows a key is still that key's."""
    from agents import web

    monkeypatch.setattr(web, "_user_credential_required", lambda: False)
    monkeypatch.setattr(web, "_admin_configured", lambda: False)
    assert toolsets(hub, "guest key")["scope"]["principal"] == "guest"
    assert hub.http.get("/v1/toolsets", headers={"Authorization": "Bearer nrv-a-guess"}).status_code == 401
    assert hub.http.get("/v1/toolsets").json()["scope"]["principal"] == "owner"


@pytest.mark.parametrize("who", CALLERS)
def test_the_skills_are_those_that_the_callers_turn_is_told_of(hub, who):
    listing = hub.http.get("/v1/skills", headers=headers(hub, who)).json()
    assert listing["object"] == "list" and listing["truncated"] is False
    loaded = hub.orch.skills.skills
    assert {row["id"] for row in listing["data"]} <= set(loaded)
    told = {command["command"].split()[0]: row["id"] for row in listing["data"] for command in row["commands"]}
    assert told
    turn(hub, who)
    assert next(iter(told)) in hub.model.asked[0]


def test_a_skill_that_is_only_instructions_is_listed_from_the_moment_it_is_loaded(hub, tmp_path):
    """Most skills written elsewhere have no command: the prompt names them, and so does the list."""
    from agents.core.skills import signing

    loader, folder = hub.orch.skills, tmp_path / "tide-notes"
    folder.mkdir()
    (folder / "SKILL.md").write_text("---\nname: tide-notes\ndescription: How to read a tide table.\n---\n\nLow first.\n",
                                     encoding="utf-8")

    def row(who="owner"):
        listed = hub.http.get("/v1/skills", headers=headers(hub, who)).json()["data"]
        return next((entry for entry in listed if entry["id"] == "tide-notes"), None)

    async def load():
        loader._approval_store.approve(folder, snapshot=signing.source_snapshot(folder))       # the owner's yes
        loader._load_skill(folder)
    assert row() is None
    hub.client.portal.call(load)
    try:
        assert row() == {"id": "tide-notes", "object": "skill", "description": "How to read a tide table.", "commands": []}
        for who in CALLERS:
            turn(hub, who)
            assert ("tide-notes" in hub.model.asked[0]) is (row(who) is not None), who
    finally:
        loader.skills.pop("tide-notes", None)
    assert row() is None


def test_a_skill_that_is_switched_off_is_not_listed(hub):
    listed = [row["id"] for row in hub.http.get("/v1/skills", headers=OWNER).json()["data"]]
    from agents.core.skills import switches

    victim = next(name for name in listed if not switches.is_essential(hub.orch.skills.skills[name]))
    put(hub, "skills", {"disabled": [victim]})
    try:
        now = [row["id"] for row in hub.http.get("/v1/skills", headers=OWNER).json()["data"]]
        assert now == [name for name in listed if name != victim]
    finally:
        put(hub, "skills", {"disabled": []})


def test_the_descriptor_names_every_route_of_the_program_doors(hub):
    """A route that is added under ``/v1`` for programs and not published here is found by this."""
    from agents import web

    body = hub.http.get("/v1/capabilities", headers=HOUSE).json()
    told = {(row["method"], row["path"]) for row in body["routes"]}
    paths = web.app.openapi()["paths"]
    mounted = {(method.upper(), path) for path, rows in paths.items() for method in rows
               if path.startswith("/v1/") and not path.startswith("/v1/nous") and path != "/v1/capabilities"}
    assert mounted and mounted == {row for row in told if row[1].startswith("/v1/")}
    assert {row["auth"] for row in body["routes"]} <= set(body["auth"])
