"""H030 — choose which tools each surface may use: show a named channel's tools and why.

H301 gave each channel its own list (``llm.channel_tools``), but the only way to see what a
turn on a channel is actually offered was the Inspector, and it could look at one external
channel only: Telegram stood for all of them. A tool the turn was not offered was a bare
name, so nothing said whether a switch, a missing backend, the channel's list or the
posture kept it out, or what the owner could set up to get it.

Now the Inspector, ``GET /api/admin/inspector`` and ``nerva inspect --channel`` look at any
named channel, as its owner or as a guest. Every withheld tool carries the rule that kept
it out, in the order the resolver applies its rules, with plain feedback on what to set up,
and an offered web tool says when no search backend is set up. The reasons are recorded
by the same resolution that decides the offer, so they cannot tell a different story.

Hermetic: the coordinator's real ToolRPC registry over a partial Orchestrator, no network.
"""
from __future__ import annotations

import asyncio
import io
import json
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import pytest  # noqa: E402

from agents.core import inspector as ins  # noqa: E402
from agents.core import settings_db  # noqa: E402
from agents.core import tool_profiles as tp  # noqa: E402
from agents.core.commands import Principal  # noqa: E402
from agents.core.job_toolsets import allows  # noqa: E402
from agents.core.skills import visibility  # noqa: E402


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_FILE_TOOLS", "1")
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(tmp_path))
    visibility._logged.clear()
    yield
    visibility._logged.clear()


def _settings(values):
    return lambda key, default: values.get(key, default)


# ── the engine: every withheld tool says which rule kept it out ──────────────

TOOLS = [
    {"name": "echo", "gated": False},
    {"name": "time", "gated": False},
    {"name": "file_read", "gated": False},
    {"name": "session_search", "gated": False},
    {"name": "todo", "gated": False},
    {"name": "web_search", "gated": False},
    {"name": "execute_code", "gated": False},
    {"name": "desktop_run", "gated": True},
    {"name": "delegate_task", "gated": False},
    {"name": "memory", "gated": False},
    {"name": "kanban_list", "gated": False},
    {"name": "mcp__notes__search", "gated": False},
]


def _explain(surface, principal, channel="", *, settings=None, patterns=None, shared=False,
             check_fns=None):
    reasons: dict[str, str] = {}
    offered, withheld = tp.resolve_tools(
        TOOLS, posture=tp.ToolPosture(surface, principal, channel),
        settings=_settings(settings or {}), agent_patterns=patterns, shared_session=shared,
        check_fns=check_fns, check_cache=tp.CheckFnCache(), reasons=reasons,
    )
    names = [t["name"] for t in offered]
    # Exactly the withheld tools carry a reason: none for an offered one, none missing.
    assert set(reasons) == set(withheld) and not set(reasons) & set(names)
    return names, reasons


def test_each_withheld_tool_carries_the_rule_that_kept_it_out():
    settings = {"llm.channel_tools": {"whatsapp": ["@web", "echo", "file_read", "execute_code",
                                                  "mcp__*", "desktop_run"]}}
    names, why = _explain("inbound", "owner", "whatsapp", settings=settings,
                          patterns=["*"], check_fns={"execute_code": lambda: False})
    assert names == ["echo", "file_read", "web_search", "mcp__notes__search"]
    assert why == {
        "time": "channel_list",                       # the channel's list leaves it out
        "session_search": "channel_list",
        "todo": "channel_list",
        "execute_code": "backend_unavailable",        # named, but no sandbox answers
        "desktop_run": "needs_inbound_actuation",     # approval-bound: the switch is off
        "delegate_task": "switched_off:llm.delegate_task",
        "memory": "owner_at_the_hud_only",
        "kanban_list": "kanban",
    }
    # A guest on the same channel: the posture's own rules come first.
    names, why = _explain("inbound", "guest", "whatsapp", settings=settings)
    assert names == ["echo"]
    # `time` is on the guest list, so the channel's list is what keeps it out.
    assert why["time"] == "channel_list" and why["file_read"] == "guest_list"
    assert why["desktop_run"] == "gated" and why["session_search"] == "not_for_guests"
    assert why["mcp__notes__search"] == "guest_list"


def test_the_other_postures_name_their_own_rules():
    _names, why = _explain("operator", "guest", "web")
    assert why["desktop_run"] == "gated" and why["mcp__notes__search"] == "guest_list"
    _names, why = _explain("internal", "system")
    assert why["desktop_run"] == "needs_internal_actuation"
    assert why["mcp__notes__search"] == "needs_internal_actuation"
    _names, why = _explain("operator", "owner", "web", shared=False, patterns=["echo"])
    assert why["time"] == "agent_list"                # the agent's tools: list
    _names, why = _explain("inbound", "guest", "telegram", shared=True,
                           settings={"llm.guest_tools": ["todo"]})
    assert why["todo"] == "shared_session"
    names, why = _explain("mars", "owner")
    assert names == [] and set(why.values()) == {"unknown_surface"}
    # A switch that is on removes its reason; nothing else changes.
    names, _why = _explain("operator", "owner", "web", settings={"llm.delegate_task": True})
    assert "delegate_task" in names


def test_recording_reasons_never_changes_the_offer():
    """The reasons ride on the one resolution: with or without them, the same offer."""
    settings = {"llm.channel_tools": {"whatsapp": ["@web", "echo"]}, "llm.inbound_actuation": True}
    for surface, principal in tp.POSTURES:
        for channel in ("", "whatsapp", "telegram", "web"):
            posture = tp.ToolPosture(surface, principal, channel)
            kwargs = {"posture": posture, "settings": _settings(settings),
                      "check_fns": {"execute_code": lambda: False}, "check_cache": tp.CheckFnCache()}
            plain = tp.resolve_tools(TOOLS, **kwargs)
            explained = tp.resolve_tools(TOOLS, **{**kwargs, "check_cache": tp.CheckFnCache()},
                                         reasons={})
            assert plain == explained, (surface, principal, channel)


def test_every_reason_reads_as_plain_feedback():
    codes = {"job_toolset", "local_only", "capability_registry", "not_for_guests", "gated",
             "guest_list", "needs_inbound_actuation", "needs_internal_actuation",
             "unknown_surface", "switched_off:llm.delegate_task", "kanban", "shared_session",
             "owner_at_the_hud_only", "agent_list", "channel_list", "backend_unavailable"}
    for code in codes:
        text = tp.withheld_feedback(code)
        assert text and text == text.strip() and "\n" not in text, code
    assert "llm.inbound_actuation" in tp.withheld_feedback("needs_inbound_actuation")
    assert "llm.guest_tools" in tp.withheld_feedback("guest_list")
    assert "llm.channel_tools" in tp.withheld_feedback("channel_list")
    assert "nerva config set llm.delegate_task true" in tp.withheld_feedback(
        "switched_off:llm.delegate_task")
    # A code this build does not know is still said, never dropped.
    assert tp.withheld_feedback("something_new") == "withheld (something_new)"


def test_the_resolver_hands_the_reasons_to_its_decision():
    bound = Principal(channel="whatsapp", admin=True)
    resolver = tp.ToolProfileResolver(
        settings=_settings({"llm.channel_tools": {"whatsapp": ["echo"]}}),
        principal=lambda: bound, origin=lambda: "generated")
    offered, decision = resolver("jarvis", TOOLS)
    assert [t["name"] for t in offered] == ["echo"]
    reasons = dict(decision.reasons)
    assert set(reasons) == set(decision.withheld)
    assert reasons["time"] == "channel_list" and reasons["desktop_run"] == "needs_inbound_actuation"


# ── the Inspector: any named channel, live registry, reasons and setup ───────


def _agent():
    return SimpleNamespace(id="jarvis", name="Jarvis", system_prompt=lambda: "You are Jarvis.")


def _orch(tmp_path, *, settings=None, plugins=None):
    from agents.core.autonomy_coordinator import AutonomyCoordinator
    from agents.core.orchestrator import Orchestrator

    # execute_code and delegate_task are registered only with their switch on at boot;
    # delegate_task's switch is read again at every offer, and here it is off by then.
    values = {"llm.tool_loop_enabled": True, "llm.execute_code": True, "llm.delegate_task": True}
    o = Orchestrator.__new__(Orchestrator)
    o._runtime_settings = values
    o._session_id_default = "default"
    o.agents = {"jarvis": _agent()}
    o.config = SimpleNamespace(agents={"jarvis": SimpleNamespace(tools=None)})
    o.plugin_manager = SimpleNamespace(plugins=dict(plugins or {}))   # behind orch.plugins
    AutonomyCoordinator(o)._wire_agent_tool_runtime()
    values.update({"llm.delegate_task": False, **(settings or {})})
    return o


def _expected(o, principal, origin):
    resolver = tp.ToolProfileResolver(
        settings=o.get_setting, agent_patterns=lambda agent_id: None,
        principal=lambda: principal, origin=lambda: origin, shared_session=lambda: True,
        check_fns=o.tool_rpc.availability_checks)        # H294: what the hub itself asks
    registry = [t for t in o.tool_rpc.tools() if allows(str(t.get("name") or ""))]
    offered, _decision = resolver("jarvis", registry)
    return [t["name"] for t in offered]


def _names(payload):
    return [row["name"] for row in payload["tools"]["offered"]]


CHANNELS = {"llm.channel_tools": {"whatsapp": ["time", "@web", "file_*"]}}


@pytest.mark.parametrize(("view", "principal", "origin", "posture"), [
    ("inbound-owner@whatsapp", Principal(channel="whatsapp", admin=True), "inbound", "inbound/owner"),
    ("inbound@whatsapp", Principal(channel="whatsapp", admin=False), "inbound", "inbound/guest"),
    ("inbound-owner@email", Principal(channel="email", admin=True), "inbound", "inbound/owner"),
    ("owner@voice", Principal(channel="voice", admin=True), "generated", "operator/owner"),
    ("guest@web", Principal(channel="web", admin=False), "generated", "operator/guest"),
])
async def test_the_inspector_looks_at_any_named_channel(tmp_path, view, principal, origin, posture):
    o = _orch(tmp_path, settings=CHANNELS)
    payload = await ins.build_inspector(o, "jarvis", view=view, sections=["tools"])
    assert payload["view"] == view and payload["posture"] == posture
    assert _names(payload) == _expected(o, principal, origin)
    tools = payload["tools"]
    assert tools["channel"] == principal.channel
    assert tools["channel_list"] == (CHANNELS["llm.channel_tools"]["whatsapp"]
                                     if principal.channel == "whatsapp" else None)
    # Every withheld tool says why, with the same codes the resolver records.
    assert set(tools["reasons"]) == set(tools["withheld"])
    if tools["channel_list"] is not None:
        assert tools["channel_unmatched"] == []        # every entry reaches a registered tool


async def test_the_owner_on_whatsapp_sees_the_channel_list_at_work(tmp_path):
    o = _orch(tmp_path, settings=CHANNELS)
    payload = await ins.build_inspector(o, "jarvis", view="inbound-owner@whatsapp", sections=["tools"])
    assert _names(payload) == ["file_list", "file_read", "file_search", "time", "web_extract",
                               "web_search"]
    why = payload["tools"]["reasons"]
    assert why["echo"] == "channel_list"              # ungated, but the channel's list leaves it out
    assert why["file_write"] == "needs_inbound_actuation"   # named by file_*, but approval-bound
    assert why["delegate_task"] == "switched_off:llm.delegate_task"
    assert why["memory"] == "owner_at_the_hud_only"
    # The same owner on Telegram, which has no list of its own: the posture's offer.
    telegram = await ins.build_inspector(o, "jarvis", view="inbound-owner@telegram", sections=["tools"])
    plain = await ins.build_inspector(o, "jarvis", view="inbound-owner", sections=["tools"])
    assert _names(telegram) == _names(plain) and "echo" in _names(telegram)
    assert telegram["tools"]["channel_list"] is None
    assert telegram["tools"]["reasons"]["execute_code"] == "backend_unavailable"


async def test_an_offered_web_tool_says_when_no_search_backend_is_set_up(tmp_path):
    # No websearch plugin loaded: both web tools answer "unavailable" at call time.
    o = _orch(tmp_path)

    async def web_setup(orch):
        # The owner at the HUD is offered the media tools too: test_h030_channel_tool_setup.py.
        setup = (await ins.build_inspector(orch, "jarvis", sections=["tools"]))["tools"]["setup"]
        return {name: note for name, note in setup.items() if name.startswith("web_")}

    assert await web_setup(o) == {"web_search": ins.WEB_PLUGIN_NOTE,
                                  "web_extract": ins.WEB_PLUGIN_NOTE}

    class Search:
        def __init__(self, ready):
            self.ready = ready

        def available(self):
            return self.ready

        def read_page(self, *args, **kwargs):
            return None

    ready = _orch(tmp_path, plugins={"websearch": Search(True)})
    assert await web_setup(ready) == {}
    # The plugin is loaded but no backend of the owner's answers: web_extract reads pages
    # without one, web_search needs one.
    keyless = _orch(tmp_path, plugins={"websearch": Search(False)})
    setup = await web_setup(keyless)
    assert setup == {"web_search": ins.SEARCH_BACKEND_NOTE}
    assert "search" in setup["web_search"] and "nerva config env --credentials" in setup["web_search"]
    # A channel that does not offer the web tools gets no setup note for them.
    narrow = _orch(tmp_path, settings={"llm.channel_tools": {"whatsapp": ["time"]}})
    payload = await ins.build_inspector(narrow, "jarvis", view="inbound-owner@whatsapp", sections=["tools"])
    assert payload["tools"]["setup"] == {}


async def test_the_plain_views_keep_their_payload(tmp_path):
    o = _orch(tmp_path)
    payload = await ins.build_inspector(o, "jarvis", view="inbound", sections=["tools"])
    assert payload["view"] == "inbound" and payload["posture"] == "inbound/guest"
    assert payload["tools"]["channel"] == "telegram"


@pytest.mark.parametrize("view", [
    "internal@whatsapp",          # no human is in that turn: no channel to name
    "owner@", "@whatsapp", "owner@unknown", "inbound@Bad!", "inbound@" + "x" * 33,
    "inbound@whatsapp@email", "root@whatsapp", "inbound-owner@ whatsapp",
])
async def test_a_view_that_names_no_channel_turn_is_refused(tmp_path, view):
    assert ins.known_view(view) is False
    with pytest.raises(ValueError):
        await ins.build_inspector(_orch(tmp_path), "jarvis", view=view, sections=["tools"])


async def test_a_reason_failure_keeps_the_offer_and_says_so(tmp_path, monkeypatch):
    o = _orch(tmp_path, settings=CHANNELS)

    def boom(*args, **kwargs):
        raise RuntimeError("profile store down")

    # The recording step of the one resolution fails; the offer it resolved stands.
    monkeypatch.setattr(o.agent_tool_runtime, "_withheld_codes", boom)
    payload = await ins.build_inspector(o, "jarvis", view="inbound-owner@whatsapp", sections=["tools"])
    assert _names(payload) == _expected(o, Principal(channel="whatsapp", admin=True), "inbound")
    assert payload["tools"]["reasons"] == {} and payload["tools"]["reasons_error"] == "unavailable"


# ── one resolution: the offer shown and the reasons cannot disagree ──────────


async def test_the_offer_and_its_reasons_come_from_one_resolution(tmp_path, monkeypatch):
    """The owner widens WhatsApp's list right after the look resolved its offer. A second
    resolution for the reasons would see the new list, offer `echo` and leave its reason
    blank; one resolution keeps the offer and its reasons the same pass's."""
    o = _orch(tmp_path, settings={"llm.channel_tools": {"whatsapp": ["time"]}})
    runtime = o.agent_tool_runtime
    real = runtime._tool_profile
    calls = []

    def widened_after(agent_id, tools):
        calls.append(agent_id)
        result = real(agent_id, tools)
        o._runtime_settings["llm.channel_tools"] = {"whatsapp": ["time", "echo"]}
        return result

    monkeypatch.setattr(runtime, "_tool_profile", widened_after)
    payload = await ins.build_inspector(o, "jarvis", view="inbound-owner@whatsapp", sections=["tools"])
    tools = payload["tools"]
    assert _names(payload) == ["time"]
    assert tools["reasons"]["echo"] == "channel_list"     # the rule of the pass that withheld it
    assert set(tools["reasons"]) == set(tools["withheld"]) and "reasons_error" not in tools
    assert calls == ["jarvis"]                       # the whole section resolved the profile once


@pytest.mark.parametrize("view", ["owner", "guest", "inbound-owner@whatsapp", "inbound@whatsapp",
                                  "inbound-owner@email", "internal"])
async def test_recording_reasons_never_changes_the_runtimes_offer(tmp_path, view):
    from agents.core.action_origin import bind_action_origin
    from agents.core.orchestrator import bind_turn_principal

    o = _orch(tmp_path, settings=CHANNELS)
    runtime = o.agent_tool_runtime

    async def look():
        principal, origin = ins.view_binding(view)
        bind_turn_principal(principal)
        bind_action_origin(origin)
        recorded: dict[str, str] = {}
        # The registry as this turn sees it (a tool's availability check may hide it).
        registry = {tool["name"] for tool in o.tool_rpc.tools()}
        plain = runtime._resolve_offer("jarvis")
        return registry, plain, runtime._resolve_offer("jarvis", reasons=recorded), recorded

    registry, plain, explained, recorded = await asyncio.create_task(look())
    assert explained == plain
    # Exactly the registered tools the pass did not offer carry a reason.
    assert set(recorded) == registry - {tool["name"] for tool in plain}


def test_the_runtimes_own_steps_say_why_they_left_a_tool_out(monkeypatch):
    from agents.core.agent_runtime import AgentToolRuntime
    from agents.core.job_toolsets import toolset_scope

    names = ("echo", "time", "todo", "search_second_brain", "unlisted")
    rows = [{"name": name, "gated": False, "description": name, "capability_id": f"cap.{name}",
             "input_schema": {"type": "object", "properties": {}}} for name in names]
    snapshot = {"capabilities": [
        {"id": f"cap.{name}", "state": "wired", "description": name, "inputs": {"type": "object"},
         "risk": "low", "confidence": 1.0} for name in names if name != "unlisted"]}
    seen = []

    def profile(agent_id, tools):
        seen.append([tool["name"] for tool in tools])
        offered = [tool for tool in tools if tool["name"] != "todo"]
        return offered, tp.ProfileDecision(
            surface="operator", principal="owner", offered=tuple(t["name"] for t in offered),
            withheld=("todo",), reasons=(("todo", "agent_list"),))

    server = SimpleNamespace(tools=lambda: [dict(row) for row in rows])
    runtime = AgentToolRuntime(server, registry_enabled=lambda: True,
                               capability_snapshot=lambda: snapshot, tool_profile=profile)
    recorded: dict[str, str] = {}
    with toolset_scope(frozenset({"echo", "todo", "search_second_brain", "unlisted"})):
        offered = runtime._resolve_offer("jarvis", reasons=recorded)
        plain = runtime._resolve_offer("jarvis")
    assert [t["name"] for t in offered] == [t["name"] for t in plain] == ["echo"]
    assert seen[0] == ["echo", "todo"]               # the profile saw what the earlier steps kept
    assert recorded == {"time": "job_toolset",                  # this run's job toolset
                        "todo": "agent_list",                   # the profile's own rule
                        "search_second_brain": "local_only",    # jarvis is not a local agent
                        "unlisted": "capability_registry"}      # the registry does not list it

    # A recording that fails leaves the sink empty and the offer as it was.
    def boom(*args, **kwargs):
        raise RuntimeError("recording down")

    monkeypatch.setattr(runtime, "_withheld_codes", boom)
    recorded = {"stale": "profile"}
    assert runtime._resolve_offer("jarvis", reasons=recorded) == runtime._resolve_offer("jarvis")
    assert recorded == {}

    # A profile that fails closed offers nothing, and no reason is made up for it.
    def broken(agent_id, tools):
        raise RuntimeError("profile store down")

    failing = AgentToolRuntime(server, tool_profile=broken)
    recorded = {}
    assert failing._resolve_offer("jarvis", reasons=recorded) == [] and recorded == {}


async def test_a_profile_that_fails_closed_offers_nothing_and_makes_up_no_reason(tmp_path, monkeypatch):
    o = _orch(tmp_path, settings=CHANNELS)

    def broken(agent_id, tools):
        raise RuntimeError("profile store down")

    monkeypatch.setattr(o.agent_tool_runtime, "_tool_profile", broken)
    tools = (await ins.build_inspector(o, "jarvis", view="inbound-owner@whatsapp", sections=["tools"]))["tools"]
    assert tools["offered"] == [] and "error" not in tools
    assert tools["reasons"] == {} and tools["reasons_error"] == "unavailable"


async def test_a_registry_failure_offers_nothing_and_says_so_for_every_tool(tmp_path, monkeypatch):
    o = _orch(tmp_path, settings=CHANNELS)

    def down(agent_id, *, reasons=None):
        raise RuntimeError("registry down")

    monkeypatch.setattr(o.agent_tool_runtime, "_resolve_offer", down)
    tools = (await ins.build_inspector(o, "jarvis", view="inbound-owner@whatsapp", sections=["tools"]))["tools"]
    assert tools["offered"] == [] and tools["error"] == "unavailable" and tools["withheld"]
    assert tools["reasons"] == dict.fromkeys(tools["withheld"], "unavailable")
    assert "reasons_error" not in tools


# ── the route and `nerva inspect --channel` ──────────────────────────────────


@pytest.fixture
def hub(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from agents import web

    o = _orch(tmp_path, settings=CHANNELS)
    monkeypatch.setattr(web, "orch", o)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "adm-h030")
    return TestClient(web.app), o


def test_the_route_answers_for_a_named_channel(hub):
    http, o = hub
    hdr = {"X-Admin-Token": "adm-h030"}
    got = http.get("/api/admin/inspector", params={"view": "inbound@whatsapp", "section": "tools"},
                   headers=hdr)
    assert got.status_code == 200
    body = got.json()
    assert body["posture"] == "inbound/guest" and body["view"] == "inbound@whatsapp"
    assert _names(body) == _expected(o, Principal(channel="whatsapp", admin=False), "inbound")
    bad = http.get("/api/admin/inspector", params={"view": "internal@whatsapp"}, headers=hdr)
    assert bad.status_code == 400 and bad.json()["views"] == list(ins.VIEWS)
    assert http.get("/api/admin/inspector", params={"view": "inbound@whatsapp"}).status_code in (401, 403)


def _cli(argv, payload):
    from agents.cli.nerva import Context, main

    calls = []

    class Hub:
        base_url = "http://127.0.0.1:8080"

        def get(self, path):
            calls.append(path)
            return payload

    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={}, out=out, err=err, inp=io.StringIO(""), client_factory=lambda env: Hub())
    return main(argv, context=ctx), out.getvalue(), err.getvalue(), calls


async def test_nerva_inspect_shows_a_channels_tools_and_why_the_rest_are_withheld(tmp_path):
    o = _orch(tmp_path, settings=CHANNELS)
    payload = await ins.build_inspector(o, "jarvis", view="inbound-owner@whatsapp", sections=["tools"])
    code, out, err, calls = _cli(
        ["inspect", "--as", "inbound-owner", "--channel", "whatsapp", "--section", "tools"], payload)
    assert code == 0, err
    assert calls == ["/api/admin/inspector?agent=jarvis&view=inbound-owner%40whatsapp&section=tools"]
    assert "jarvis as inbound-owner@whatsapp — posture inbound/owner" in out
    assert "channel whatsapp: its own list in llm.channel_tools: time, @web, file_*" in out
    for name in _names(payload):
        assert f"  {name}" in out
    assert f"withheld ({len(payload['tools']['withheld'])})" in out
    # One line per reason, with the feedback and the tools it kept out.
    lines = [line.strip() for line in out.splitlines()]
    left_out = next(line for line in lines if line.startswith(tp.withheld_feedback("channel_list")))
    assert "echo" in left_out and "desktop_run" not in left_out
    actuation = next(line for line in lines
                     if line.startswith(tp.withheld_feedback("needs_inbound_actuation")))
    assert "desktop_run" in actuation and "file_write" in actuation
    assert any(line.startswith("setup") and "web_search" in line for line in lines)
    # --json is the payload as it came.
    code, out, _err, _calls = _cli(["inspect", "--as", "inbound-owner", "--channel", "whatsapp",
                                    "--section", "tools", "--json"], payload)
    assert code == 0 and json.loads(out) == payload


async def test_nerva_inspect_without_a_list_says_the_posture_stands(tmp_path):
    o = _orch(tmp_path, settings=CHANNELS)
    payload = await ins.build_inspector(o, "jarvis", view="inbound@email", sections=["tools"])
    code, out, _err, calls = _cli(["inspect", "--as", "inbound", "--channel", "email"], payload)
    assert code == 0
    assert calls == ["/api/admin/inspector?agent=jarvis&view=inbound%40email"]
    assert "channel email: no list of its own in llm.channel_tools, so the posture's offer stands" in out


@pytest.mark.parametrize("argv", [
    ["inspect", "--as", "internal", "--channel", "whatsapp"],
    ["inspect", "--channel", "Bad!"],
    ["inspect", "--channel", "unknown"],
])
def test_nerva_inspect_refuses_a_channel_it_cannot_look_at(argv):
    code, _out, err, calls = _cli(argv, {})
    assert code == 2 and calls == [] and "--channel" in err


# ── change, then show: the owner's whole loop ────────────────────────────────


def _config(*argv):
    from agents.cli.nerva import Context, main

    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={"PYTHON_DOTENV_DISABLED": "1"}, out=out, err=err,
                  inp=io.StringIO(""), client_factory=lambda env: None)
    return main(list(argv), context=ctx), out.getvalue(), err.getvalue()


async def test_a_channel_change_from_the_cli_shows_on_the_next_look(tmp_path, monkeypatch):
    from agents.cli import nerva

    monkeypatch.setattr(nerva, "_audit_log", lambda: SimpleNamespace(log=lambda event: None))
    o = _orch(tmp_path)
    before = await ins.build_inspector(o, "jarvis", view="inbound-owner@whatsapp", sections=["tools"])
    assert "echo" in _names(before) and before["tools"]["channel_list"] is None

    code, _out, err = _config("config", "set", "llm.channel_tools",
                              json.dumps({"whatsapp": ["time", "@web"]}))
    assert code == 0, err
    # A running hub re-reads its settings within 30 s; here the stored value is read back.
    o._runtime_settings["llm.channel_tools"] = settings_db.get_value("llm", "channel_tools")
    after = await ins.build_inspector(o, "jarvis", view="inbound-owner@whatsapp", sections=["tools"])
    assert _names(after) == ["time", "web_extract", "web_search"]
    assert after["tools"]["channel_list"] == ["time", "@web"]
    assert after["tools"]["reasons"]["echo"] == "channel_list"
    assert after["tools"]["setup"] == {"web_search": ins.WEB_PLUGIN_NOTE,
                                       "web_extract": ins.WEB_PLUGIN_NOTE}
    # Another channel keeps the posture's offer.
    email = await ins.build_inspector(o, "jarvis", view="inbound-owner@email", sections=["tools"])
    assert "echo" in _names(email)

    # A malformed list is refused by the same command, and the stored list stays.
    code, _out, err = _config("config", "set", "llm.channel_tools", json.dumps({"whatsapp": "echo"}))
    assert code != 0 and "whatsapp: expected a list" in err
    assert settings_db.get_value("llm", "channel_tools") == {"whatsapp": ["time", "@web"]}
    # An empty table gives WhatsApp its posture's offer back.
    code, _out, err = _config("config", "set", "llm.channel_tools", "{}")
    assert code == 0, err
    o._runtime_settings["llm.channel_tools"] = settings_db.get_value("llm", "channel_tools")
    again = await ins.build_inspector(o, "jarvis", view="inbound-owner@whatsapp", sections=["tools"])
    assert _names(again) == _names(before)


#: The command docs/FLAGS.md (H030) gives for changing one channel's tools.
DOCUMENTED_CHANGE = "nerva config set llm.channel_tools.whatsapp '[\"time\", \"@web\"]'"


async def test_the_documented_change_rewrites_one_channel_and_keeps_the_others(tmp_path, monkeypatch):
    from agents.cli import nerva

    monkeypatch.setattr(nerva, "_audit_log", lambda: SimpleNamespace(log=lambda event: None))
    flags = (repo_root / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    section = flags.split("### H030", 1)[1].split("\n## ", 1)[0]
    assert f"`{DOCUMENTED_CHANGE}`" in section          # the owner is told exactly this command
    # Telegram already has a list of its own.
    code, _out, err = _config("config", "set", "llm.channel_tools", json.dumps({"telegram": ["echo"]}))
    assert code == 0, err

    word, *argv = shlex.split(DOCUMENTED_CHANGE)
    assert word == "nerva"
    code, _out, err = _config(*argv)
    assert code == 0, err
    both = {"telegram": ["echo"], "whatsapp": ["time", "@web"]}
    assert settings_db.get_value("llm", "channel_tools") == both
    o = _orch(tmp_path)
    o._runtime_settings["llm.channel_tools"] = settings_db.get_value("llm", "channel_tools")
    whatsapp = await ins.build_inspector(o, "jarvis", view="inbound-owner@whatsapp", sections=["tools"])
    telegram = await ins.build_inspector(o, "jarvis", view="inbound-owner@telegram", sections=["tools"])
    assert _names(whatsapp) == ["time", "web_extract", "web_search"]
    assert _names(telegram) == ["echo"]                 # Telegram's narrowing is not lost

    # A malformed list for one channel is refused, and every stored list stays.
    code, _out, err = _config("config", "set", "llm.channel_tools.whatsapp", "echo")
    assert code != 0 and "whatsapp: expected a list" in err
    assert settings_db.get_value("llm", "channel_tools") == both
    # Unset gives that one channel its posture's offer back.
    code, _out, err = _config("config", "unset", "llm.channel_tools.whatsapp")
    assert code == 0, err
    assert settings_db.get_value("llm", "channel_tools") == {"telegram": ["echo"]}
    # Writing the whole value replaces every channel's list, as the docs warn.
    code, _out, err = _config("config", "set", "llm.channel_tools", json.dumps({"whatsapp": ["time"]}))
    assert code == 0, err
    assert settings_db.get_value("llm", "channel_tools") == {"whatsapp": ["time"]}


async def test_a_channel_entry_that_reaches_no_registered_tool_is_named(tmp_path):
    # `speak` is registered only with the Media Director on, `@voice` stands for it, and
    # `@nowhere` names no toolset: none of the three can offer anything here.
    listed = ["time", "speak", "@voice", "@nowhere", "web_*"]
    o = _orch(tmp_path, settings={"llm.channel_tools": {"whatsapp": listed}})
    payload = await ins.build_inspector(o, "jarvis", view="inbound-owner@whatsapp", sections=["tools"])
    assert _names(payload) == ["text_to_speech", "time", "web_extract", "web_search"]   # @voice has it (H524)
    assert payload["tools"]["channel_unmatched"] == ["speak", "@nowhere"]
    code, out, _err, _calls = _cli(["inspect", "--as", "inbound-owner", "--channel", "whatsapp",
                                    "--section", "tools"], payload)
    assert code == 0
    assert "channel whatsapp: no tool registered on this hub matches speak, @nowhere" in out
