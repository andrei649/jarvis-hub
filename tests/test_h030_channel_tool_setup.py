"""H030 — a named channel's tools come with what each provider still needs.

``nerva inspect --channel`` named a missing search backend and nothing else: an offered
image, video or speech tool whose provider was never set up looked ready, and an MCP server
the channel's list names but that is down showed only as an entry that matches no tool.

Now each offered provider tool carries one line on what to set up, each MCP server the
channel could use says whether it is missing, down, waiting for a sign-in or offering
nothing, and the line goes away once that provider is set up. The checks are the ones the
tools themselves apply before they raise an approval card.

Hermetic: the coordinator's real registry, the real route and the real CLI, the providers'
own runtimes with no network, and one stdio MCP server run by this Python.
"""
from __future__ import annotations

import io
import json
import logging
import re
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import pytest  # noqa: E402

from agents.core import inspector as ins  # noqa: E402
from agents.core import load_set, safe_mode, settings_db, tool_setup  # noqa: E402
from agents.core.mcp.client import MCPManager, MCPServer  # noqa: E402
from agents.core.media_director import DeviceRegistry, MediaDevice, MediaDirector  # noqa: E402
from agents.core.routers import media_director as media_routes  # noqa: E402
from agents.core.voice import speak_tool  # noqa: E402

HDR = {"X-Admin-Token": "adm-h030-setup"}
LOOK = ["inspect", "--as", "inbound-owner", "--channel", "whatsapp", "--section", "tools"]
LISTED = ["image_generate", "video_generate", "video_analyze", "speak", "mcp__github__*"]

#: What each provider reads; unset here, so a developer's own keys never reach a test.
PROVIDER_ENV = (
    "JARVIS_LOCAL_IMAGE_GENERATION", "JARVIS_COMFYUI_CHECKPOINT", "JARVIS_COMFYUI_CHECKPOINTS",
    "JARVIS_COMFYUI_URL", "JARVIS_LOCAL_IMAGE_BACKENDS", "JARVIS_LOCAL_IMAGE_PROVIDERS",
    "JARVIS_LOCAL_IMAGE_DEFAULT_BACKEND", "JARVIS_VIDEO_PROVIDER", "JARVIS_UNIFIED_ACTION_API",
    "JARVIS_ROLE_VIDEO_PROVIDER", "JARVIS_ROLE_VIDEO_MODEL", "JARVIS_ROLE_VIDEO_BASE_URL",
    "JARVIS_ROLE_VIDEO_KEY", "JARVIS_ROLE_VIDEO_FALLBACKS", "JARVIS_ROLE_VIDEO_ALLOW_REMOTE",
    "JARVIS_MCP_HTTP_CLIENT", "OPENAI_API_KEY", "FAL_KEY", "XAI_API_KEY", "DEEPINFRA_API_KEY",
    "OPENROUTER_API_KEY", "KREA_API_KEY",
)

SERVER = '''
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        r = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {}},
             "serverInfo": {"name": "s", "version": "1"}}
    elif m["method"] == "tools/list":
        r = {"tools": [{"name": "search", "description": "Search the issues.",
                        "inputSchema": {"type": "object", "properties": {}},
                        "annotations": {"readOnlyHint": %s}}]}
    else:
        r = {}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''


class _Signer:
    def sign(self, payload):
        raise AssertionError("a look signs nothing")


class _Driver:
    def play(self, device, content):
        raise AssertionError("a look plays nothing")


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    for name in PROVIDER_ENV:
        monkeypatch.setenv(name, "")            # recorded first, so a later write is undone too
        monkeypatch.delenv(name)
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setenv("JARVIS_MEDIA_DIRECTOR", "1")
    monkeypatch.setenv("JARVIS_VIDEO_ANALYSIS", "1")
    monkeypatch.setattr(speak_tool, "tts_installed", lambda: False)
    monkeypatch.setattr(media_routes, "_director",
                        MediaDirector(registry=DeviceRegistry(path=None), local_roots=()))
    # What a start records for the status rows, for the whole process.
    monkeypatch.setattr(safe_mode, "_skipped", set())
    for state in (load_set._skipped, load_set._unknown):
        for kind in ("mcp", "plugins"):
            monkeypatch.setitem(state, kind, set())


def _orch(tmp_path, *, listed=LISTED, settings=None):
    from agents.core.autonomy.queue import _canonical_mediation_classification
    from agents.core.autonomy_coordinator import AutonomyCoordinator
    from agents.core.cloud_image_runtime import CloudImageRuntime
    from agents.core.creative.video_generation import CloudVideoRuntime
    from agents.core.orchestrator import Orchestrator

    values = {"llm.tool_loop_enabled": True, "llm.inbound_actuation": True,
              "llm.channel_tools": {"whatsapp": list(listed)} if listed is not None else {},
              **(settings or {})}
    o = Orchestrator.__new__(Orchestrator)
    o._runtime_settings = values
    o._session_id_default = "default"
    o.agents = {"jarvis": SimpleNamespace(id="jarvis", name="Jarvis", system_prompt=lambda: "x")}
    o.config = SimpleNamespace(agents={"jarvis": SimpleNamespace(tools=None)})
    o.plugin_manager = SimpleNamespace(plugins={})
    o.mcp = MCPManager()
    o.autonomy_queue = SimpleNamespace(mediation_mode="enforce",
                                       classify_mediation=_canonical_mediation_classification)
    AutonomyCoordinator(o)._wire_agent_tool_runtime()
    worker = o.autonomy = SimpleNamespace(queue=o.autonomy_queue, _mediation_signer=_Signer())
    wired = {"kernel": lambda *a, **k: None, "redact": lambda text: text, "root": tmp_path / "data"}
    o.cloud_images = CloudImageRuntime(worker, **wired)
    o.cloud_videos = CloudVideoRuntime(worker, **wired)
    return o


def _server(o, name="github", **kwargs):
    srv = MCPServer(name, transport="stdio", command="never-run", **kwargs)
    o.mcp.register(srv)
    return srv


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """The real route behind the real ``nerva inspect``."""
    from fastapi.testclient import TestClient

    from agents import web
    from agents.cli.nerva import Context, main

    o = _orch(tmp_path)
    monkeypatch.setattr(web, "orch", o)
    monkeypatch.setattr(web, "ADMIN_TOKEN", HDR["X-Admin-Token"])
    http = TestClient(web.app)

    class Hub:
        base_url = "http://127.0.0.1:8080"

        def get(self, path):
            reply = http.get(path, headers=HDR)
            assert reply.status_code == 200, reply.text
            return reply.json()

    def look(argv=LOOK):
        out, err = io.StringIO(), io.StringIO()
        ctx = Context(environ={"PYTHON_DOTENV_DISABLED": "1"}, out=out, err=err, inp=io.StringIO(""),
                      client_factory=lambda env: Hub())
        code = main(list(argv), context=ctx)
        assert code == 0, err.getvalue()
        return out.getvalue()

    return look, o


def _setup(out):
    """``{tool or "MCP server x": note}`` from the setup lines ``nerva inspect`` printed."""
    lines = [line.strip().removeprefix("setup: ") for line in out.splitlines()
             if line.strip().startswith("setup: ")]
    found = {}
    for line in lines:
        names, _dash, note = line.partition(" — ")
        for name in names.split(", "):
            assert name not in found and note, line          # one line per tool or server
            found[name] = note
    return found


async def _look(o, view="inbound-owner@whatsapp"):
    return (await ins.build_inspector(o, "jarvis", view=view, sections=["tools"]))["tools"]


# ── the whole loop, through the route and the CLI ────────────────────────────


def test_every_offered_provider_tool_names_its_missing_setup(hub, monkeypatch, tmp_path):
    look, o = hub
    _server(o)
    notes = _setup(look())
    assert set(notes) == {"image_generate", "video_generate", "video_analyze", "speak",
                          "MCP server github"}
    assert "JARVIS_LOCAL_IMAGE_GENERATION" in notes["image_generate"]
    assert "cloud image provider" in notes["image_generate"]
    assert "Integrations" in notes["video_generate"] and "JARVIS_VIDEO_PROVIDER" in notes["video_generate"]
    assert "JARVIS_ROLE_VIDEO_MODEL" in notes["video_analyze"]
    # Speech names everything it lacks at once, so one round of changes is enough.
    for missing in ("JARVIS_UNIFIED_ACTION_API", "JARVIS_MEDIA_ROOTS", "speech engine", "speaker"):
        assert missing in notes["speak"], missing
    assert "not connected" in notes["MCP server github"]

    # Setting up one provider removes exactly its line; the tools stay offered throughout.
    def gone(name):
        left = _setup(look())
        assert name not in left and set(left) == set(notes) - {name}, left
        del notes[name]

    monkeypatch.setenv("JARVIS_LOCAL_IMAGE_GENERATION", "1")
    assert "JARVIS_COMFYUI_CHECKPOINT" in _setup(look())["image_generate"]
    monkeypatch.setenv("JARVIS_COMFYUI_CHECKPOINT", "model.safetensors")
    monkeypatch.setenv("JARVIS_COMFYUI_URL", "http://images.example.com:8188")
    refused = _setup(look())["image_generate"]
    assert "invalid_endpoint" in refused and "images.example.com" not in refused
    monkeypatch.setenv("JARVIS_COMFYUI_URL", "http://127.0.0.1:8188")
    gone("image_generate")
    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", "fal")
    half = _setup(look())["video_generate"]
    assert "FAL_KEY" in half                                  # chosen, but its key is not set
    monkeypatch.setenv("FAL_KEY", "k-h030-never-shown")
    gone("video_generate")
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_PROVIDER", "lm-studio")
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_MODEL", "local-video")
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_BASE_URL", "http://127.0.0.1:1234/v1")
    gone("video_analyze")
    registry = DeviceRegistry(path=None)
    registry.register(MediaDevice(id="kitchen-speaker", name="Kitchen", kind="speaker",
                                  room="kitchen", supports=("announce", "play")))
    monkeypatch.setattr(media_routes, "_director", MediaDirector(
        registry=registry, local_roots=(tmp_path,), drivers={"speaker": _Driver()}))
    monkeypatch.setenv("JARVIS_UNIFIED_ACTION_API", "1")
    monkeypatch.setattr(speak_tool, "tts_installed", lambda: True)
    # What is left is the hub's: it can sign an image or video request, not a speech one.
    left = _setup(look())
    assert set(left) == set(notes) and "JARVIS_TASK_MEDIATION=off" in left["speak"]
    assert "JARVIS_MEDIA_ROOTS" not in left["speak"]
    o.autonomy_queue.mediation_mode = "off"
    out = look()
    left = _setup(out)
    assert "speak" not in left and "image_generate" not in left
    assert "JARVIS_TASK_MEDIATION=enforce" in left["video_generate"]
    for name in ("image_generate", "video_generate", "video_analyze", "speak"):
        assert f"\n  {name} " in out
    assert "k-h030-never-shown" not in out


def test_changing_the_channels_list_changes_what_needs_setup(hub, monkeypatch):
    from agents.cli import nerva

    monkeypatch.setattr(nerva, "_audit_log", lambda: SimpleNamespace(log=lambda event: None))
    look, o = hub
    _server(o)
    _server(o, "notes")
    assert "MCP server notes" not in _setup(look())          # not a server this channel names

    said = look(["config", "set", "llm.channel_tools.whatsapp", '["speak", "mcp__notes__*"]'])
    # The change itself says where its effect and the missing setup show.
    assert "nerva inspect --as inbound-owner --channel whatsapp --section tools" in said
    o._runtime_settings["llm.channel_tools"] = settings_db.get_value("llm", "channel_tools")
    assert set(_setup(look())) == {"speak", "MCP server notes"}

    look(["config", "unset", "llm.channel_tools.whatsapp"])
    o._runtime_settings["llm.channel_tools"] = settings_db.get_value("llm", "channel_tools")
    out = look()
    # No list of its own: the posture's whole offer, so every provider and server counts.
    assert {"image_generate", "video_generate", "video_analyze", "speak", "MCP server github",
            "MCP server notes"} <= set(_setup(out))
    assert "no list of its own" in out


# ── MCP servers ──────────────────────────────────────────────────────────────


async def test_an_mcp_servers_note_follows_the_live_server(tmp_path):
    """Down, connected, and down again: the note and the offer follow, on the next look,
    without waiting for a turn to bring the registry up to date."""
    script = tmp_path / "server.py"
    script.write_text(SERVER % "True", encoding="utf-8")
    o = _orch(tmp_path, listed=["mcp__github__*"])
    srv = MCPServer("github", transport="stdio", command=shlex.join(
        [Path(sys.executable).as_posix(), script.as_posix()]))
    o.mcp.register(srv)
    before = await _look(o)
    assert before["offered"] == [] and "not connected" in before["setup_servers"]["github"]
    try:
        assert await o.mcp.connect_server("github"), srv.last_error
        up = await _look(o)
        assert [row["name"] for row in up["offered"]] == ["mcp__github__search"]
        assert up["setup_servers"] == {} and up["channel_unmatched"] == []
    finally:
        await srv.close()
    down = await _look(o)
    assert down["offered"] == [] and set(down["setup_servers"]) == {"github"}


async def test_a_connected_server_that_offers_nothing_says_so(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(SERVER % "False", encoding="utf-8")   # it may change things: tier refuses it
    o = _orch(tmp_path, listed=["mcp__github__*"])
    srv = MCPServer("github", transport="stdio", command=shlex.join(
        [Path(sys.executable).as_posix(), script.as_posix()]))
    o.mcp.register(srv)
    try:
        assert await o.mcp.connect_server("github"), srv.last_error
        note = (await _look(o))["setup_servers"]["github"]
    finally:
        await srv.close()
    assert note.startswith("connected") and "read-only" in note


@pytest.mark.parametrize(("error", "says"), [
    ("oauth_required", "nerva mcp login github"),
    ("reauth_required", "nerva mcp login github"),
    ("unauthorized", "nerva mcp login github"),
    ("secret_missing", "remove it and install it again"),       # no screen sets a key alone
    ("transport_disabled:JARVIS_MCP_HTTP_CLIENT", "JARVIS_MCP_HTTP_CLIENT=1, restart the hub"),
    ("estop_engaged", "emergency stop"),
    ("connect_timeout", "connect_timeout"),
    ("tls_config:/home/someone/private.pem", "tls_config"),
    ("Traceback: Bearer abc.def", "connect_failed"),         # free text is never passed on
])
async def test_a_down_server_says_what_would_bring_it_up(tmp_path, error, says):
    o = _orch(tmp_path, listed=["mcp__github__*"])
    srv = _server(o)
    srv.wanted, srv.last_error = True, error
    note = (await _look(o))["setup_servers"]["github"]
    assert says in note
    assert "Bearer" not in note and "private.pem" not in note


async def test_a_server_the_list_names_but_the_hub_lacks_is_said(tmp_path):
    listed = ["mcp__github__search", "mcp__saved__*", "mcp__*", "mcp__gi*", "@forge"]
    o = _orch(tmp_path, listed=listed, settings={
        "llm.custom_toolsets": {"forge": {"tools": ["mcp__gitea__*"]}},
        "mcp.servers": [{"name": "saved", "transport": "stdio", "command": "x"}]})
    notes = (await _look(o))["setup_servers"]
    # Named through a toolset counts; a bare glob names no server of its own.
    assert set(notes) == {"github", "gitea", "saved"}
    assert "no MCP server" in notes["github"] and "nerva mcp catalog" in notes["github"]
    assert "saved" in notes["saved"] and "not loaded" in notes["saved"]


@pytest.fixture
def booted(tmp_path, monkeypatch):
    """A hub whose saved MCP servers were read by the real start-up pass, restartable."""
    from agents import web
    from agents.core import mcp_reload_confirmation as confirmation

    monkeypatch.setattr(web, "_MCP_HELD", [])
    monkeypatch.setattr(confirmation, "_proposals", {})
    o = _orch(tmp_path, listed=["mcp__saved__*"])
    monkeypatch.setattr(web, "orch", o)

    def save(category, **values):
        """What `nerva config set` stores, and the running hub's next read of it."""
        assert settings_db.put_category(category, values)[0] == len(values)
        o._runtime_settings.update({f"{category}.{key}": settings_db.get_value(category, key)
                                    for key in values})

    def restart():
        o.mcp = MCPManager()
        web._load_mcp_config()

    restart()
    return o, save, restart


SAVED = [{"name": "saved", "transport": "stdio", "command": "never-run", "trust": "read-only"}]


async def _say(o, text):
    """One chat line of the owner's in the HUD, through the hub's own command registry."""
    from agents.core.commands import Principal, build_default_registry

    outcome = await build_default_registry().dispatch(
        text, orch=o, principal=Principal(channel="web", admin=True))
    return outcome.reply


async def test_the_step_named_for_a_saved_server_loads_it(booted):
    """Saved while the hub runs: the note names a chat command, and doing what it says
    brings the server to the next step."""
    o, save, _restart = booted
    save("mcp", servers=SAVED)
    note = (await _look(o))["setup_servers"]["saved"]
    assert "not loaded" in note
    command = re.search(r"send (/[a-z-]+) in", note)
    assert command, note
    preview = await _say(o, command[1])
    confirm = re.search(r"/reload_mcp confirm \S+", preview)
    assert confirm, preview
    await _say(o, confirm[0])
    assert "saved" in o.mcp.servers
    assert (await _look(o))["setup_servers"]["saved"].startswith("not connected: connect it in")


async def test_a_saved_server_is_named_to_a_channel_whose_list_does_not_spell_it(booted):
    o, save, _restart = booted
    save("mcp", servers=SAVED)
    for listed in (["mcp__*"], None):
        o._runtime_settings["llm.channel_tools"] = {"whatsapp": listed} if listed else {}
        assert "not loaded" in (await _look(o))["setup_servers"]["saved"]
    o._runtime_settings["llm.channel_tools"] = {"whatsapp": ["echo"]}
    assert (await _look(o))["setup_servers"] == {}


@pytest.mark.parametrize(("setting", "value", "undo"), [
    ("mcp_disabled", "saved", ""), ("mcp_only", "another", "another,saved")])
async def test_a_server_the_load_set_holds_names_the_list_not_the_reload(booted, setting, value, undo):
    """A reload keeps the load set's choice, and so does a restart: the list is the step."""
    o, save, restart = booted
    save("mcp", servers=SAVED)
    save("loadset", **{setting: value})
    restart()
    note = (await _look(o))["setup_servers"]["saved"]
    assert f"loadset.{setting}" in note and "/reload-mcp" not in note
    save("loadset", **{setting: undo})
    note = (await _look(o))["setup_servers"]["saved"]
    assert "restart the hub" in note and "/reload-mcp" not in note    # the list is read at start
    restart()
    assert (await _look(o))["setup_servers"]["saved"].startswith("not connected: connect it in")


async def test_in_safe_mode_the_step_is_a_normal_start(booted, monkeypatch):
    o, save, restart = booted
    save("mcp", servers=SAVED)
    monkeypatch.setenv("JARVIS_SAFE_MODE", "1")
    restart()
    o._runtime_settings["llm.channel_tools"] = {"whatsapp": ["mcp__saved__*", "mcp__gitea__*"]}
    notes = (await _look(o))["setup_servers"]
    assert set(notes) == {"saved", "gitea"}
    for note in notes.values():
        assert "safe mode" in note and "/reload-mcp" not in note and "nerva mcp install" not in note


async def test_a_look_names_only_servers_that_turn_could_use(tmp_path):
    o = _orch(tmp_path, listed=["mcp__github__*", "echo"])
    _server(o)
    _server(o, "notes")
    editor = _server(o, "editor")
    editor.session_scope = "conversation-1"                  # an editor's own, for one conversation
    assert set((await _look(o))["setup_servers"]) == {"github"}
    # A guest is offered no third-party tool the owner did not name for guests.
    assert (await _look(o, "inbound@whatsapp"))["setup_servers"] == {}
    o._runtime_settings["llm.guest_tools"] = ["mcp__github__search"]
    assert set((await _look(o, "inbound@whatsapp"))["setup_servers"]) == {"github"}
    # An agent whose own list names no MCP tool, and a turn without a human.
    o.config.agents["jarvis"].tools = ["echo"]
    assert (await _look(o))["setup_servers"] == {}
    o.config.agents["jarvis"].tools = None
    assert (await _look(o, "internal"))["setup_servers"] == {}


# ── what the notes never do ──────────────────────────────────────────────────


async def test_a_tool_the_channel_is_not_offered_gets_no_note(tmp_path):
    o = _orch(tmp_path, listed=["echo", "image_generate"])
    assert set((await _look(o))["setup"]) == {"image_generate"}
    guest = await _look(o, "inbound@whatsapp")
    assert guest["setup"] == {}
    o._runtime_settings["llm.inbound_actuation"] = False
    held = await _look(o)
    assert held["setup"] == {} and held["reasons"]["image_generate"] == "needs_inbound_actuation"


async def test_an_entry_whose_switch_is_off_names_the_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_MEDIA_DIRECTOR", "0")
    monkeypatch.setenv("JARVIS_VIDEO_ANALYSIS", "0")
    o = _orch(tmp_path, listed=["@voice", "video_analyze", "time"])
    tools = await _look(o)
    assert tools["channel_unmatched"] == ["@voice", "video_analyze"]
    assert "JARVIS_MEDIA_DIRECTOR=1" in tools["setup"]["speak"]
    assert "JARVIS_VIDEO_ANALYSIS=1" in tools["setup"]["video_analyze"]


async def test_a_check_that_fails_says_so_and_hides_no_tool(tmp_path, monkeypatch, caplog):
    def boom():
        raise RuntimeError("secret-in-the-error")

    o = _orch(tmp_path)
    monkeypatch.setattr(o.cloud_videos, "_available", lambda *a, **k: boom())
    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", "fal")
    monkeypatch.setattr(media_routes, "_get_director", boom)
    o.mcp = SimpleNamespace(servers=None)                    # not a manager at all
    with caplog.at_level(logging.WARNING):
        tools = await _look(o)
    assert tools["setup"]["video_generate"] == tool_setup.UNCHECKED
    assert "Media Director" in tools["setup"]["speak"]
    # Both lines send the owner to the log, so the log holds each failure's own words.
    for logger in ("jarvis.tool_setup", speak_tool.logger.name):
        assert "secret-in-the-error" in "".join(
            str(record.exc_info[1]) for record in caplog.records
            if record.name == logger and record.exc_info), logger
    assert {"image_generate", "video_generate", "speak"} <= {r["name"] for r in tools["offered"]}
    assert "secret-in-the-error" not in json.dumps(tools)


async def test_a_look_reaches_no_network_and_writes_no_record(tmp_path, monkeypatch):
    import socket

    def refuse(*args, **kwargs):
        raise AssertionError("a look opened a connection")

    o = _orch(tmp_path)
    _server(o)
    for name in ("OPENAI_API_KEY", "FAL_KEY"):
        monkeypatch.setenv(name, "k-h030-never-shown")
    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", "fal")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    tools = await _look(o)
    assert set(tools["setup"]) == {"video_analyze", "speak"}   # a cloud key is enough for images
    assert not (tmp_path / "data").exists()
    assert "k-h030-never-shown" not in json.dumps(tools)


@pytest.mark.parametrize(("change", "says"), [
    (("JARVIS_ACTION_KERNEL", "0"), "JARVIS_ACTION_KERNEL=1"),
    (("mediation", "off"), "JARVIS_TASK_MEDIATION=enforce"),
])
async def test_a_paid_provider_without_the_approval_path_names_the_switch(tmp_path, monkeypatch, change, says):
    o = _orch(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("FAL_KEY", "k")
    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", "fal")
    if change[0] == "mediation":
        o.autonomy_queue.mediation_mode = change[1]
    else:
        monkeypatch.setenv(*change)
    setup = (await _look(o))["setup"]
    assert says in setup["video_generate"] and says in setup["image_generate"]


async def test_a_remote_video_model_the_owner_has_not_opted_into_says_so(tmp_path, monkeypatch):
    o = _orch(tmp_path, listed=["video_analyze"])
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_PROVIDER", "openai-compatible")
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_MODEL", "clips")
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_BASE_URL", "https://video.example.com/v1")
    assert "JARVIS_ROLE_VIDEO_ALLOW_REMOTE=1" in (await _look(o))["setup"]["video_analyze"]


# ── the approval path, told apart from the key ───────────────────────────────


@pytest.mark.parametrize("name", ["OPENAI_API_KEY", "FAL_KEY", "XAI_API_KEY", "OPENROUTER_API_KEY",
                                  "KREA_API_KEY", "DEEPINFRA_API_KEY"])
async def test_an_owner_whose_image_key_is_set_is_told_only_the_missing_switches(tmp_path, monkeypatch, name):
    o = _orch(tmp_path, listed=["image_generate"])
    o.autonomy_queue.mediation_mode = "off"
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    monkeypatch.setenv(name, "k-h030-never-shown")
    note = (await _look(o))["setup"]["image_generate"]
    assert "JARVIS_ACTION_KERNEL=1" in note and "JARVIS_TASK_MEDIATION=enforce" in note
    assert "Integrations" not in note and "no image backend" not in note and "ComfyUI" not in note
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    note = (await _look(o))["setup"]["image_generate"]
    assert "JARVIS_ACTION_KERNEL" not in note and "JARVIS_TASK_MEDIATION=enforce" in note
    # A local backend the owner switched on and left half done is still said.
    monkeypatch.setenv("JARVIS_LOCAL_IMAGE_GENERATION", "1")
    assert "JARVIS_COMFYUI_CHECKPOINT" in (await _look(o))["setup"]["image_generate"]


async def test_a_key_whose_image_plugin_is_switched_off_names_the_plugin(tmp_path, monkeypatch):
    """Every cloud image plugin but OpenAI's ships switched off, so a key alone is not enough."""
    from agents.core.plugin_gate import PermissionGate

    o = _orch(tmp_path, listed=["image_generate"])
    gate = o.cloud_images.gate = PermissionGate()
    monkeypatch.setenv("FAL_KEY", "k")
    note = (await _look(o))["setup"]["image_generate"]
    assert "cloud-image-fal" in note and "Integrations" not in note and "MEDIATION" not in note
    gate.enable("cloud-image-fal")
    assert (await _look(o))["setup"] == {}
    # What the HUD's switch keeps does not turn it on at the next start, as the line says.
    assert "(cloud-image-fal; again after each restart)" in note
    load_set.persist_plugin("cloud-image-fal", True)
    assert PermissionGate().plugins["cloud-image-fal"].enabled is False
    # OpenAI's ships switched on: once the owner has it on again, it stays on, and the line says no more.
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    load_set.persist_plugin("cloud-image", False)
    gate = o.cloud_images.gate = PermissionGate()
    note = (await _look(o))["setup"]["image_generate"]
    assert "(cloud-image) or " in note and "(cloud-image-fal; again after each restart)" in note
    load_set.persist_plugin("cloud-image", True)
    assert PermissionGate().plugins["cloud-image"].enabled is True
    monkeypatch.setenv("JARVIS_SAFE_MODE", "1")
    gate.apply_load_set()                    # what a start in safe mode does to every plugin
    note = (await _look(o))["setup"]["image_generate"]
    assert "without safe mode" in note and "HUD → Admin" not in note


@pytest.mark.parametrize("missing", ["none", "adapter"])
async def test_a_hub_that_cannot_sign_says_so_for_every_tool_that_needs_it(tmp_path, monkeypatch, missing):
    from agents.core.autonomy.mediation import DetachedHMACSigner

    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("FAL_KEY", "k")
    monkeypatch.setenv("JARVIS_VIDEO_PROVIDER", "fal")
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_PROVIDER", "lm-studio")
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_MODEL", "local-video")
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_BASE_URL", "http://127.0.0.1:1234/v1")
    o = _orch(tmp_path, listed=["image_generate", "video_generate", "video_analyze"])
    assert (await _look(o))["setup"] == {}
    o.autonomy._mediation_signer = None if missing == "none" else DetachedHMACSigner(None)
    setup = (await _look(o))["setup"]
    assert set(setup) == {"image_generate", "video_generate", "video_analyze"}
    for note in setup.values():
        assert "sign" in note and "key (" not in note and note != tool_setup.UNCHECKED
    # The same for a local image: with signed approvals on, its card is signed too.
    monkeypatch.setenv("JARVIS_LOCAL_IMAGE_GENERATION", "1")
    monkeypatch.setenv("JARVIS_COMFYUI_CHECKPOINT", "m.safetensors")
    assert "sign" in (await _look(o))["setup"]["image_generate"]


@pytest.mark.parametrize("mode", ["off", "hold", "enforce"])
async def test_a_note_says_when_the_queue_would_refuse_the_request(tmp_path, monkeypatch, mode):
    """The line and the hub's real approval queue agree, in every mode, for a tool that is
    otherwise set up."""
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.autonomy.queue import TaskQueue, TaskQueueError
    from agents.core.autonomy.worker import AutonomyWorker

    o = _orch(tmp_path, listed=["image_generate", "speak"])
    o.autonomy_queue = TaskQueue(tmp_path / "tasks.db", mediation_mode=mode).initialize()
    o.autonomy = AutonomyWorker(o.autonomy_queue, AutonomyPolicy())
    monkeypatch.setenv("JARVIS_LOCAL_IMAGE_GENERATION", "1")
    monkeypatch.setenv("JARVIS_COMFYUI_CHECKPOINT", "m.safetensors")
    monkeypatch.setattr(speak_tool, "missing_setup", lambda director: [])
    setup = (await _look(o))["setup"]
    for tool, kind in (("image_generate", "tool.rpc"), ("speak", speak_tool.SPEAK_KIND)):
        try:
            o.autonomy.govern_enqueue(agent="jarvis", kind=kind, title="t", payload={"tool": tool},
                                      risk_tier=2, autonomy_level="ask", origin="generated")
            refused = False
        except TaskQueueError:
            refused = True
        assert (tool in setup) is refused, (tool, setup)
        assert refused is (mode != "off")
    if mode == "hold":
        assert all("JARVIS_TASK_MEDIATION=hold" in note for note in setup.values())
    # Before any image backend exists, the step for a local one already says the same.
    monkeypatch.delenv("JARVIS_LOCAL_IMAGE_GENERATION")
    note = (await _look(o))["setup"]["image_generate"]
    local = note.split(", or add a cloud image", 1)[0]
    assert "JARVIS_LOCAL_IMAGE_GENERATION=1" in local
    assert ("JARVIS_TASK_MEDIATION=hold" in local) is (mode == "hold")
    assert ("no key to sign them with" in local) is (mode == "enforce")
