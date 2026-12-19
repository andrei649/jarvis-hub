"""H301 — each surface, channel and agent its own tool profile.

The posture (surface × principal) and an agent's ``tools:`` list decided what a turn is
offered, but every external channel got the same offer, and a toolset could not be built
from other toolsets. ``llm.custom_toolsets`` defines the owner's toolsets, whose
``includes`` are followed recursively: a cycle is refused on write (Settings and
``nerva config set``), and a stored one (a restored backup, a hand edit) offers nothing.
``llm.channel_tools`` narrows the offer per channel and never widens it, on the three paths
that resolve a model turn's tools: the model's offer and the re-check at execution (a call
outside the list is ``tool_not_allowed``) and the reach of an ``execute_code`` script (there
it is ``tool_not_offered``). A room member's remote call and an action that calls a tool
directly do not read it (docs/FLAGS.md, H301).
"""
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import pytest  # noqa: E402

from agents.core import job_toolsets, settings_db  # noqa: E402
from agents.core import tool_profiles as tp  # noqa: E402
from agents.core.agent_runtime import AgentToolRuntime  # noqa: E402
from agents.core.commands import Principal  # noqa: E402
from agents.core.llm.tool_protocol import ToolCall, ToolTurn  # noqa: E402
from agents.core.tool_rpc import ToolRPCServer  # noqa: E402


def _settings(values):
    return lambda key, default: values.get(key, default)


# ── toolsets: includes followed recursively, cycles refused ──────────────────

def test_includes_resolve_recursively_and_a_shared_include_is_not_a_cycle():
    custom = tp.validate_toolsets({
        "readers": {"tools": ["file_read", "file_list"], "includes": ["basic"]},
        "lookup": {"tools": ["session_search"], "includes": ["readers", "web", "basic"]},
        # Reaches `basic` and `readers` twice each (a diamond): not a cycle.
        "desk": {"description": "Reading at the desk", "includes": ["lookup", "readers"]},
    })
    assert tp.resolve_toolset("readers", custom) == ("file_read", "file_list", "echo", "time")
    lookup = ("session_search", "file_read", "file_list", "echo", "time", "web_search", "web_extract")
    assert tp.resolve_toolset("lookup", custom) == lookup
    assert tp.resolve_toolset("desk", custom) == lookup
    # A built-in job toolset resolves on its own, with or without the owner's toolsets.
    assert tp.resolve_toolset("files") == tuple(job_toolsets.CATALOG["files"])
    with pytest.raises(tp.ToolsetError, match="no toolset named 'readers'"):
        tp.resolve_toolset("readers")
    # The shipped defaults are valid, and the rows are editable JSON in Settings.
    assert settings_db.validate_category("llm", {"custom_toolsets": {}, "channel_tools": {}}) == []
    rows = {(r["category"], r["key"]): r for r in settings_db.DEFAULTS}
    for key in ("custom_toolsets", "channel_tools"):
        assert rows[("llm", key)]["value"] == {} and rows[("llm", key)]["kind"] == "json"


@pytest.mark.parametrize(("defs", "cycle"), [
    ({"loop": {"includes": ["loop"]}}, "loop -> loop"),
    ({"a": {"tools": ["echo"], "includes": ["b"]}, "b": {"includes": ["a"]}}, "a -> b -> a"),
    ({"a": {"includes": ["basic", "b"]}, "b": {"includes": ["c"]},
      "c": {"tools": ["time"], "includes": ["a"]}}, "a -> b -> c -> a"),
])
def test_an_include_cycle_is_detected_and_refused(defs, cycle):
    with pytest.raises(tp.ToolsetError, match="include cycle: " + re.escape(cycle)):
        tp.validate_toolsets(defs)
    # Resolved without the write check (a value stored before it), it is still refused.
    with pytest.raises(tp.ToolsetError, match="include cycle: " + re.escape(cycle)):
        tp.resolve_toolset(next(iter(defs)), defs)
    # The owner's write is refused with the cycle named (Settings and `nerva config set`).
    errors = settings_db.validate_category("llm", {"custom_toolsets": defs})
    assert len(errors) == 1 and "include cycle: " + cycle in errors[0]


def _wide(count, width, prefix):
    return {f"{prefix}{i}": {"tools": [f"{prefix}{i}_tool_{j}" for j in range(width)]}
            for i in range(count)}


@pytest.mark.parametrize(("value", "problem"), [
    ([], "expected an object"),
    ({"files": {"tools": ["echo"]}}, "built-in toolset"),
    ({"Bad Name": {"tools": ["echo"]}}, "not a toolset name"),
    ({"a": {"includes": ["nowhere"]}}, "no toolset named 'nowhere' \\(included by a\\)"),
    ({"a": {"tools": ["@basic"]}}, "includes"),
    ({"a": {"tools": "echo"}}, "a list"),
    ({"a": {"tools": ["echo", 3]}}, "a list"),
    ({"a": {"tools": [" echo"]}}, "a list"),
    ({"a": {"tools": ["echo"], "extra": True}}, "tools"),
    ({"a": ["echo"]}, "tools"),
    ({"a": {"description": 7}}, "description"),
    ({f"t{i}": {"tools": ["echo"]} for i in range(33)}, "at most 32 toolsets"),
    ({"a": {"tools": [f"tool_{i}" for i in range(65)]}}, "at most 64"),
    # Five toolsets of 64 distinct tools each, all included by one: 320 > 256.
    ({**_wide(5, 64, "w"), "all": {"includes": [f"w{i}" for i in range(5)]}}, "more than 256"),
])
def test_a_malformed_toolsets_value_is_refused(value, problem):
    with pytest.raises(tp.ToolsetError, match=problem):
        tp.validate_toolsets(value)
    assert settings_db.validate_category("llm", {"custom_toolsets": value})


@pytest.fixture
def temp_settings(tmp_path, monkeypatch):
    from agents.cli import nerva

    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(nerva, "_audit_log", lambda: SimpleNamespace(log=lambda event: None))
    return tmp_path


def _cli(*argv):
    import io

    from agents.cli.nerva import Context, main

    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={"PYTHON_DOTENV_DISABLED": "1"}, out=out, err=err,
                  inp=io.StringIO(""), client_factory=lambda env: None)
    return main(list(argv), context=ctx), out.getvalue(), err.getvalue()


def test_the_owner_cli_refuses_a_cycle_and_stores_a_valid_table(temp_settings):
    from agents.cli.nerva import EXIT_FAILED, EXIT_OK

    cyclic = json.dumps({"a": {"includes": ["b"]}, "b": {"includes": ["a"]}})
    code, _out, err = _cli("config", "set", "llm.custom_toolsets", cyclic)
    assert code == EXIT_FAILED and "include cycle: a -> b -> a" in err
    assert settings_db.get_value("llm", "custom_toolsets") == {}
    good = {"readers": {"tools": ["file_read"], "includes": ["basic"]}}
    code, _out, err = _cli("config", "set", "llm.custom_toolsets", json.dumps(good))
    assert code == EXIT_OK, err
    assert settings_db.get_value("llm", "custom_toolsets") == good
    code, _out, err = _cli("config", "set", "llm.channel_tools", json.dumps({"telegram": "echo"}))
    assert code == EXIT_FAILED and "telegram: expected a list" in err
    code, _out, err = _cli("config", "set", "llm.channel_tools",
                           json.dumps({"telegram": ["@readers", "web_*"]}))
    assert code == EXIT_OK, err
    assert settings_db.get_value("llm", "channel_tools") == {"telegram": ["@readers", "web_*"]}


@pytest.mark.parametrize(("value", "problem"), [
    ([], "expected an object"),
    ({"Telegram": ["echo"]}, "not a channel name"),
    # A turn with no channel bound is never narrowed by a channel list: refused, not ignored.
    ({"unknown": []}, "no channel a turn is bound with"),
    ({"telegram": "echo"}, "a list"),
    ({"telegram": None}, "a list"),
    ({"telegram": ["@"]}, "toolset"),
    ({"telegram": ["@Bad"]}, "toolset"),
    ({f"c{i}": [] for i in range(33)}, "at most 32 channels"),
])
def test_a_malformed_channel_table_is_refused(value, problem):
    with pytest.raises(tp.ToolsetError, match=problem):
        tp.validate_channel_tools(value)
    assert settings_db.validate_category("llm", {"channel_tools": value})


# ── channel-specific offers ──────────────────────────────────────────────────

TOOLS = [
    {"name": "echo", "gated": False},
    {"name": "time", "gated": False},
    {"name": "file_read", "gated": False},
    {"name": "web_search", "gated": False},
    {"name": "desktop_run", "gated": True},
]
ALL = ["echo", "time", "file_read", "web_search", "desktop_run"]
SETTINGS = {
    "llm.guest_tools": ["echo", "time", "web_search", "desktop_run"],
    "llm.inbound_actuation": True,
    "llm.custom_toolsets": {"lookup": {"tools": ["web_search"], "includes": ["basic"]}},
    "llm.channel_tools": {
        "telegram": ["@lookup", "desktop_*"],
        "whatsapp": ["echo"],
        "web": ["@basic", "file_*", "desktop_run"],
    },
}


def _offer(channel, admin=True, *, settings=SETTINGS, patterns=None, principal=...):
    bound = Principal(channel=channel, admin=admin) if principal is ... else principal
    resolver = tp.ToolProfileResolver(
        settings=_settings(settings), principal=lambda: bound, origin=lambda: "generated",
        agent_patterns=lambda agent_id: patterns,
    )
    offered, decision = resolver("jarvis", TOOLS)
    assert list(decision.offered) == [t["name"] for t in offered]
    assert set(decision.withheld) == {t["name"] for t in TOOLS} - set(decision.offered)
    return [t["name"] for t in offered]


def test_the_posture_carries_the_turns_channel():
    assert tp.classify_turn(Principal(channel=" Telegram ", admin=False), "generated").channel == "telegram"
    assert tp.classify_turn(Principal(channel="web", admin=True), "inbound").channel == "web"
    assert tp.classify_turn(Principal(), "generated").channel == ""
    assert tp.classify_turn(None, "inbound").channel == ""
    # The posture key the rest of the hub reads is unchanged.
    assert tp.classify_turn(Principal(channel="telegram", admin=True), "generated").key == "inbound/owner"


def test_each_channel_gets_its_own_offer():
    # The owner on three external channels: one posture (inbound/owner), three offers.
    assert _offer("telegram") == ["echo", "time", "web_search", "desktop_run"]
    assert _offer("whatsapp") == ["echo"]
    assert _offer("email") == ALL                       # no list for the channel: the posture
    assert _offer(" WhatsApp ") == ["echo"]             # the channel as classify_turn reads it
    # The owner's HUD is a channel too.
    assert _offer("web") == ["echo", "time", "file_read", "desktop_run"]
    # A guest: the posture first (llm.guest_tools, never a gated tool), then the channel.
    # The channel naming `desktop_*` does not hand a guest the gated tool.
    assert _offer("telegram", admin=False) == ["echo", "time", "web_search"]
    assert _offer("whatsapp", admin=False) == ["echo"]
    # Without the owner's actuation switch the channel list cannot add a gated tool either.
    quiet = {**SETTINGS, "llm.inbound_actuation": False}
    assert _offer("telegram", settings=quiet) == ["echo", "time", "web_search"]
    # No principal at all (a heartbeat, a job): no channel, the internal posture.
    assert _offer("", principal=None) == ["echo", "time", "file_read", "web_search"]


def test_an_agents_tools_list_may_name_toolsets_and_both_lists_narrow():
    assert _offer("email", patterns=["@lookup"]) == ["echo", "time", "web_search"]
    assert _offer("email", patterns=["@nowhere", "file_read"]) == ["file_read"]
    # The channel's list and the agent's list both apply: what is in both.
    assert _offer("telegram", patterns=["@basic", "desktop_run", "file_read"]) == [
        "echo", "time", "desktop_run"]
    assert _offer("whatsapp", patterns=["@lookup"]) == ["echo"]


def test_a_toolset_that_cannot_be_resolved_offers_nothing():
    # A stored value that would never pass the write check: an include cycle. The
    # owner's whole table is then unused; the built-in toolsets still resolve.
    stored = {
        **SETTINGS,
        "llm.custom_toolsets": {"loop": {"includes": ["loop"]}, "ok": {"tools": ["file_read"]}},
        "llm.channel_tools": {"telegram": ["@loop"], "whatsapp": ["@ok", "@basic"],
                              "signal": ["@nowhere"]},
    }
    assert _offer("telegram", settings=stored) == []
    assert _offer("whatsapp", settings=stored) == ["echo", "time"]
    assert _offer("signal", settings=stored) == []
    assert _offer("email", settings=stored) == ALL
    assert _offer("email", settings=stored, patterns=["@ok", "web_search"]) == ["web_search"]


@pytest.mark.parametrize("table", [
    ["telegram"],
    {"telegram": "echo"},
    {"Telegram": ["echo"]},
    {"web": None},
    {"telegram": ["echo", 3]},
])
def test_a_malformed_channel_table_offers_nothing_on_any_channel(table):
    stored = {**SETTINGS, "llm.channel_tools": table}
    for channel in ("web", "telegram", "email"):
        assert _offer(channel, settings=stored) == []
    # A turn with no channel bound is not narrowed by a channel table.
    assert _offer("", settings=stored, principal=None) == ["echo", "time", "file_read", "web_search"]


def test_an_unreadable_channel_table_offers_nothing_on_any_channel():
    def broken(key, default):
        if key == "llm.channel_tools":
            raise RuntimeError("settings store down")
        return SETTINGS.get(key, default)

    resolver = tp.ToolProfileResolver(
        settings=broken, principal=lambda: Principal(channel="web", admin=True),
        origin=lambda: "generated",
    )
    offered, decision = resolver("jarvis", TOOLS)
    assert offered == [] and set(decision.withheld) == set(ALL)


# ── the runtime: the offer, the refusal and the re-check at execution ────────

class _Backend:
    supports_tools = True

    def __init__(self, script):
        self.script = list(script)
        self.tools_seen: list[list[str]] = []

    async def generate_tool_turn(self, **kwargs):
        self.tools_seen.append([t.name for t in kwargs["tools"]])
        if self.script:
            name, args = self.script.pop(0)
            return ToolTurn(
                tool_calls=(ToolCall(id=f"c{len(self.tools_seen)}", name=name,
                                     raw_arguments=json.dumps(args), arguments=args),),
                finish_reason="tool_calls",
            )
        return ToolTurn(content="done", finish_reason="stop")


def _server(log):
    server = ToolRPCServer(enqueue=lambda *a, **k: 1)

    async def lookup(args):
        log.append(("lookup", dict(args)))
        return {"found": True}

    async def actuate(args):
        log.append(("actuate", dict(args)))
        return {"did": True}

    schema = {"type": "object", "properties": {"q": {"type": "string"}}}
    server.register_tool("lookup", lookup, description="Look.", input_schema=schema)
    server.register_tool("actuate", actuate, gated=True, description="Act.", input_schema=schema)
    return server


async def _run(runtime, backend, events):
    return await runtime.run(agent_id="nerva", backend=backend, model="m", prompt="p",
                             system="s", max_tokens=64, temperature=0.1, event_sink=events.append)


async def test_the_runtime_offers_each_channel_its_own_tools_and_refuses_the_rest():
    log, events = [], []
    turn = {"principal": Principal(channel="telegram", admin=True)}
    profile = tp.ToolProfileResolver(
        settings=_settings({"llm.inbound_actuation": True,
                            "llm.channel_tools": {"telegram": ["lookup"]}}),
        principal=lambda: turn["principal"], origin=lambda: "generated",
    )
    runtime = AgentToolRuntime(_server(log), enabled=lambda: True,
                               tool_profile=profile, execution_profile=profile)
    backend = _Backend([("actuate", {"q": "x"}), ("lookup", {"q": "x"})])
    assert await _run(runtime, backend, events) == "done"
    assert backend.tools_seen[0] == ["lookup"]      # actuate was never on the table
    assert log == [("lookup", {"q": "x"})]
    assert [e for e in events if e["event"] == "tool_profile"] == [{
        "event": "tool_profile", "agent_id": "nerva", "surface": "inbound",
        "principal": "owner", "offered": 1, "withheld": ["actuate"],
    }]
    refused = [e for e in events if e["event"] == "tool_failed"]
    assert refused and refused[0]["tool"] == "actuate" and refused[0]["status"] == "tool_not_allowed"

    # The same owner on WhatsApp, a channel with no list: the posture's whole offer.
    turn["principal"] = Principal(channel="whatsapp", admin=True)
    backend = _Backend([])
    assert await _run(runtime, backend, []) == "done"
    assert backend.tools_seen[0] == ["actuate", "lookup"]


def test_the_wired_offer_the_execution_check_and_a_scripts_reach_follow_the_channel(
        tmp_path, monkeypatch):
    from agents.core import sandbox_invocation
    from agents.core.autonomy_coordinator import AutonomyCoordinator
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal

    monkeypatch.setenv("JARVIS_FILE_TOOLS", "1")
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(tmp_path))
    values = {
        "llm.custom_toolsets": {"readers": {"tools": ["file_read", "file_list"], "includes": ["basic"]}},
        "llm.channel_tools": {"telegram": ["@readers", "web_*"], "whatsapp": ["@basic"]},
    }
    orch = SimpleNamespace(agents={}, config=SimpleNamespace(agents={}),
                           get_setting=lambda key, default=None: values.get(key, default))
    runtime = AutonomyCoordinator(orch)._wire_agent_tool_runtime()
    registry = orch.tool_rpc.tools()
    names = [t["name"] for t in registry]
    rows = {t["name"]: t for t in registry}

    def offered_on(channel):
        token = bind_turn_principal(Principal(channel=channel, admin=True))
        try:
            offered, decision = runtime._profiled("jarvis", registry)
            assert (decision.surface, decision.principal) == (
                ("operator", "owner") if channel == "web" else ("inbound", "owner"))
            allows = {name: runtime._profile_allows_execution("jarvis", name, rows[name])
                      for name in ("time", "file_read", "web_search")}
            return [t["name"] for t in offered], allows
        finally:
            reset_turn_principal(token)

    telegram, telegram_allows = offered_on("telegram")
    assert telegram == [n for n in names
                        if n in {"echo", "time", "file_read", "file_list", "web_search", "web_extract"}]
    assert telegram_allows == {"time": True, "file_read": True, "web_search": True}
    whatsapp, whatsapp_allows = offered_on("whatsapp")
    assert whatsapp == [n for n in names if n in {"echo", "time"}]
    assert whatsapp_allows == {"time": True, "file_read": False, "web_search": False}
    email, _ = offered_on("email")
    assert set(telegram) < set(email) and {"session_search", "skills_list", "file_search"} <= set(email)
    hud, _ = offered_on("web")
    assert {"desktop_run", "terminal_run", "file_write"} <= set(hud)

    # An execute_code script binds its reach through the same resolution.
    invocation, _decision = sandbox_invocation.bind(
        tools=registry, agent="jarvis", principal=Principal(channel="whatsapp", admin=True),
        origin="generated", settings=lambda key, default: values.get(key, default),
    )
    assert invocation.offered == frozenset({"echo", "time"})
    # The script's call outside the channel's list is refused there as tool_not_offered.
    invocation.authorize("time")
    with pytest.raises(sandbox_invocation.InvocationRefused) as refused:
        invocation.authorize("file_read")
    assert refused.value.reason == sandbox_invocation.TOOL_NOT_OFFERED == "tool_not_offered"
