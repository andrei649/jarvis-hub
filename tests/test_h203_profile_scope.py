"""H203: a settings edit shows its profile first, and a profile moves as a file from the HUD."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core import settings_db
from tests._route_introspect import iter_effective_routes
from tests.profile_bundle_helpers import cheap, cli, environment, here, studio_source, tree
from tests.profile_cli_sweep import Sweep, work_folder
from tests.test_h058_slash_access import store, web_chat  # noqa: F401 - the real chat plane, as fixtures
from tests.test_hermes_transfer import fixture as offline_copy


@pytest.fixture(autouse=True)
def made_once():
    with cheap():
        yield


OWNER = {"X-Admin-Token": "synthetic-owner"}
ZIP = {"Content-Type": "application/zip"}
BUNDLE = "/api/admin/profile-bundle"
#: The slow ones run the CLI and the import's own process several times.
pytestmark = pytest.mark.timeout(300)


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """The real app as the hub of profile *studio*, for its owner on this computer."""
    from agents import web
    from agents.core import settings_db
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.routers import admin, profile_bundles
    from agents.core.security.capability import KillSwitch

    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "running.db")
    monkeypatch.setattr(settings_db, "_initialized", False, raising=False)
    settings_db.init_db(force=True)
    rows = []
    switch = KillSwitch(tmp_path / "kill.json")
    orch = SimpleNamespace(audit=SimpleNamespace(log=rows.append), kill_switch=switch, autonomy=None,
                           autonomy_policy=AutonomyPolicy())
    for module in (admin, profile_bundles):
        monkeypatch.setattr(module, "get_orch", lambda: orch)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "synthetic-owner")
    monkeypatch.setattr(web.app.state, "runtime_profile", ("studio", "named"), raising=False)
    selection = {"JARVIS_HOME": str(tmp_path / "install"), "JARVIS_PROFILE": "studio"}
    monkeypatch.setattr(web.app.state, "profile_inventory", (selection, "a" * 32), raising=False)
    client = TestClient(web.app, base_url="http://localhost", client=("127.0.0.1", 50000), headers=OWNER)
    return SimpleNamespace(client=client, rows=rows, switch=switch, settings=settings_db, tmp=tmp_path)


def test_the_scope_names_this_hubs_profile_and_the_others(hub):
    (hub.tmp / "install-profiles" / "studio").mkdir(parents=True)
    (hub.tmp / "install-profiles" / "house").mkdir()
    got = hub.client.get("/api/profile-scope")
    assert got.status_code == 200 and "no-store" in got.headers["cache-control"]
    assert got.json() == {"profile": "studio", "scope": "named", "others": True,
                          "profiles": ["default", "house", "studio"]}


def test_whoever_may_write_here_learns_which_profile_that_is_and_a_stranger_does_not(hub, monkeypatch):
    from agents import web
    from agents.core.routers import _deps

    (hub.tmp / "install-profiles" / "studio").mkdir(parents=True)
    for guard in (_deps.user_guard, web._user_guard):                          # the real ones
        monkeypatch.delitem(web.app.dependency_overrides, guard, raising=False)
    user = {"X-Admin-Token": "", "X-User-Token": "synthetic-user"}
    monkeypatch.setattr(web, "USER_TOKEN", "synthetic-user")
    got = hub.client.get("/api/profile-scope", headers=user)
    assert got.status_code == 200, got.text
    assert got.json() == {"profile": "studio", "scope": "named", "others": True}       # no names of the others
    refused = hub.client.get("/api/profile-scope", headers={"X-Admin-Token": "wrong"})
    assert refused.status_code in (401, 403) and "studio" not in refused.text


def test_the_scope_does_not_claim_one_profile_when_the_others_cannot_be_listed(hub):
    (hub.tmp / "install-profiles").write_text("a file where the profiles belong", encoding="utf-8")
    got = hub.client.get("/api/profile-scope").json()
    assert got == {"profile": "studio", "scope": "named", "others": None, "profiles": None}


WRITES = [
    ("PUT", "/api/admin/settings/system", {"values": {"log_to_file": True}}),
    ("POST", "/api/admin/settings/import", {"settings": {"system": {"log_to_file": True}}}),
    ("POST", "/api/admin/settings/system/reset", {}),
    ("POST", "/api/admin/settings/reseed", {}),
    ("POST", "/api/admin/settings/undo", {}),
    ("PUT", "/api/admin/task-models", {}),
    ("PUT", "/api/admin/local-fallbacks", {}),
    ("POST", "/autonomy/mode", {"mode": "auto"}),
    ("PUT", "/api/admin/channels/telegram/config", {}),
    ("POST", "/api/models/local/switch", {"model": "x"}),
    ("POST", "/api/memory/switch", {"enabled": True}),
    ("POST", "/api/skills/switch", {"skill": "Weather", "enabled": False}),
    ("POST", "/api/security/kill-switch", {"engage": False}),
]


@pytest.mark.parametrize("method, path, body", WRITES)
def test_a_write_meant_for_another_profile_changes_nothing(hub, method, path, body):
    hub.settings.put_category("system", {"log_to_file": False})
    before = hub.settings.get_all()
    for shown in ("house", ""):
        got = hub.client.request(method, path, headers={"X-Nerva-Profile": shown}, json=body)
        assert got.status_code == 409 and "runs profile studio" in got.json()["detail"], got.text
        if path.startswith(("/api/admin/settings", "/api/admin/task-models", "/api/admin/local-fallbacks")):
            got = hub.client.request(method, path, params={"profile": shown}, json=body)
            assert got.status_code == 409 and "runs profile studio" in got.json()["detail"], got.text
    assert hub.settings.get_all() == before and hub.rows == []


def test_every_guarded_write_of_the_hub_checks_the_profile_it_is_meant_for(hub):
    """So a new route is covered without anyone naming it: only what this test lists is not."""
    from agents import web
    from agents.core.routers import _deps

    def calls(dependant):
        for inner in dependant.dependencies:
            yield inner.call
            yield from calls(inner)

    guarded, bare = 0, set()
    for route in iter_effective_routes(web.app):
        methods = set(getattr(route, "methods", None) or ()) - {"GET", "HEAD", "OPTIONS"}
        if not methods or not hasattr(route, "dependant"):
            continue
        found = set(calls(route.dependant))
        guarded += bool({_deps.admin_guard, _deps.user_guard} & found)
        if {web._user_guard, web._admin_guard} & found and _deps.same_profile not in found:
            bare.add(route.path)                               # a bare guard, without the check
    assert guarded > 100 and bare == set()


@pytest.fixture
def turns(web_chat, store, tmp_path, monkeypatch):                             # noqa: F811
    """``POST /chat`` and ``/chat/stream`` of the real app over the real chat plane, as the hub
    of profile *studio*, for its owner. ``others(name)`` makes one more profile."""
    from agents import web
    from agents.core import command_scope

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "install"))
    monkeypatch.setenv("JARVIS_PROFILE", "studio")
    monkeypatch.setattr(web.app.state, "runtime_profile", ("studio", "named"), raising=False)
    monkeypatch.setattr(command_scope, "_shown", set())
    client = TestClient(web.app, headers={"X-Admin-Token": "h058-owner-token"})

    def say(message, path="/chat", **headers):
        return client.post(path, json={"message": message}, headers=headers)

    def gate():
        return settings_db.get_value("memory", "write_approval")

    settings_db.put_category("memory", {"write_approval": True})
    (tmp_path / "install-profiles" / "studio").mkdir(parents=True)
    web_chat.orch.intent_log = SimpleNamespace(record=lambda **row: None)
    return SimpleNamespace(say=say, gate=gate)


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
def test_a_turn_that_shows_no_profile_is_told_it_before_its_first_change(turns, path):
    asked = turns.say("/memory approval off", path)
    assert asked.status_code == 200 and "Applies to profile: studio." in asked.text, asked.text
    assert "Nothing was changed yet" in asked.text and turns.gate() is True
    assert "Applies to" not in turns.say("/memory approval", path).text        # a question changes nothing
    done = turns.say("/memory approval off", path)
    assert "Applies to" not in done.text and turns.gate() is False


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
def test_a_turn_from_a_page_that_showed_the_profile_goes_through_and_one_meant_for_another_does_not(turns, path):
    refused = turns.say("/memory approval off", path, **{"X-Nerva-Profile": "house"})
    assert refused.status_code == 409 and "runs profile studio" in refused.json()["detail"]
    assert turns.gate() is True
    done = turns.say("/memory approval off", path, **{"X-Nerva-Profile": "studio"})
    assert "Applies to" not in done.text and turns.gate() is False


def test_the_only_profile_of_an_installation_is_not_asked_about(turns, monkeypatch):
    from agents.core import local_profiles

    monkeypatch.setattr(local_profiles, "list_profiles", lambda environ: {"active": "default", "profiles": ["default"]})
    assert "Applies to" not in turns.say("/memory approval off").text and turns.gate() is False


def test_each_conversation_is_told_and_when_the_profiles_cannot_be_listed_too(turns, monkeypatch, tmp_path):
    from agents.core import command_scope
    from agents.core.commands import Principal

    one, two = (Principal(channel="telegram", sender=7, admin=True, chat=chat) for chat in ("a", "b"))
    assert command_scope.told_first(one, "s") and not command_scope.told_first(one, "s")
    assert command_scope.told_first(two, "s")
    shutil.rmtree(tmp_path / "install-profiles")
    (tmp_path / "install-profiles").write_text("a file where the profiles belong", encoding="utf-8")
    assert "studio" in command_scope.told_first(Principal(channel="slack", sender=7, admin=True), "s")


#: What each owner command does to a setting of the profile. A command that is new here fails
#: the test below until someone has looked at what it writes.
CHANGES = {"approvals": "auto", "memory": "approval off", "personality": "global kind", "verify": "coding on",
           "platform": "pause telegram", "skin": "nerva-obsidian", "pet": "off", "hatch": "adopt 1", "model": "local:one --global",
           "reasoning": "--global high", "sethome": "", "channels": "name studio"}
READS = {"approvals": "", "memory": "approval", "personality": "kind", "verify": "run", "platform": "list",
         "skin": "list", "pet": "", "hatch": "list", "model": "local:one", "reasoning": "high --once", "sethome": "here please",
         "channels": "list"}
#: These read, work, act on one conversation, reload what is saved, or act on the whole installation.
NO_SETTING = """
agents approve bg blueprint branch btw bundle bundles cancel checkpoints commands compress context debug delegations delete deny diff
egress goal heartbeat help insights jobs kanban learn loop moa new open pause plan proactive processes profile project queue recap redirect refine
reload_mcp reload_skills remind reset restart resume retry review rollback save sessions status steer stop subgoal suggestions
title topic undo update usage verbose version voice whoami worktree
"""


def test_every_chat_command_was_looked_at_for_what_it_changes():
    from agents.core.command_scope import _EDITS, edits_a_setting
    from agents.core.commands import build_default_registry

    names = {command.name for command in build_default_registry().commands()}
    assert set(_EDITS) == set(CHANGES) == set(READS) and set(_EDITS) <= names
    assert names - set(_EDITS) == set(NO_SETTING.split())
    assert all(edits_a_setting(name, words) for name, words in CHANGES.items())
    assert not any(edits_a_setting(name, words) for name, words in READS.items())


def test_only_an_authorized_caller_learns_which_profile_runs_and_reads_are_not_tied_to_one(hub):
    other = {"X-Nerva-Profile": "house"}
    got = hub.client.post("/autonomy/mode", json={"mode": "ask"}, headers={**other, "X-Admin-Token": "wrong"})
    assert got.status_code in (401, 403) and "studio" not in got.text
    assert hub.client.get("/api/profile-scope", headers=other).status_code == 200


def test_a_settings_write_for_the_shown_profile_is_saved(hub):
    ways = (("?profile=studio", {}, True), ("", {}, False), ("", {"X-Nerva-Profile": "studio"}, True))
    for query, headers, value in ways:
        got = hub.client.put(f"/api/admin/settings/system{query}", json={"values": {"log_to_file": value}},
                             headers=headers)
        assert got.status_code == 200, got.text
        assert hub.settings.get_value("system", "log_to_file") is value


def test_the_kill_switch_belongs_to_one_profile_and_the_emergency_stop_to_all(tmp_path, monkeypatch):
    """What docs/profile-lifecycle.md says of the two, held against the hub's own readers."""
    from agents.core import estop, paths
    from agents.core.security.capability import KillSwitch

    def halted(profile):
        monkeypatch.setenv("JARVIS_PROFILE", profile)
        return KillSwitch(paths.data_path("kill_switch.json")).is_halted(), estop.is_engaged()

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "install"))
    monkeypatch.setenv("JARVIS_PROFILE", "studio")
    paths.data_root().mkdir(parents=True)
    KillSwitch(paths.data_path("kill_switch.json")).engage(reason="test")
    assert (halted("studio"), halted("house")) == ((True, False), (False, False))
    estop.engage(reason="test")
    assert (halted("studio"), halted("house")) == ((True, True), (False, True))


def test_the_cli_names_the_profile_before_it_writes_once_there_is_more_than_one(tmp_path, monkeypatch):
    alone = cli(tmp_path, "config", "set", "llm.tool_loop_max_iterations", "9")
    assert alone.returncode == 0 and "applies to" not in alone.stderr
    (tmp_path / "install-profiles" / "studio").mkdir(parents=True)
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "install" / "settings.db")
    refused = here(monkeypatch, tmp_path, "config", "set", "llm.tool_loop_max_iterations", "not a number",
                   profile="studio")
    assert refused.returncode != 0 and "applies to profile: studio\n" in refused.stderr
    read = here(monkeypatch, tmp_path, "config", "get", "llm.tool_loop_max_iterations")
    assert read.stdout.strip() == "9" and "applies to" not in read.stderr


@pytest.mark.parametrize("command, wrote", [
    (("skin", "set", "nerva-obsidian"), "skins/active.json"),
    (("secrets", "onepassword", "disable"), None),
    (("import", "apply", "--from", "hermes", "--home", "HOME"), None),
])
def test_a_local_edit_lands_in_the_profile_it_names(tmp_path, monkeypatch, command, wrote):
    root = tmp_path / "install-profiles" / "studio"
    root.mkdir(parents=True)
    done = here(monkeypatch, tmp_path, *[str(tmp_path) if word == "HOME" else word for word in command], profile="studio")
    assert done.stderr.startswith("applies to profile: studio\n")
    assert wrote is None or (done.returncode == 0 and (root / wrote).is_file())
    assert not (tmp_path / "install" / "skins").exists()


class Hub:
    """What a hub answers on the wire, and what was sent to it."""

    def __init__(self, scope):
        self.scope, self.sent = scope, []

    def __call__(self, request, timeout=None):
        path = request.full_url.split("/", 3)[3]
        self.sent.append((request.get_method(), "/" + path, request.get_header("X-nerva-profile")))
        body = self.scope if path == "api/profile-scope" else {"ok": True, "mode": "ask", "reply": "done"}
        if path == "chat/stream":
            answer = io.BytesIO(b'data: {"type": "end", "text": "done"}\n\n')
            answer.headers = {"Content-Type": "text/event-stream"}
            return answer
        if isinstance(body, int):
            raise urllib.error.HTTPError(request.full_url, body, "no", {}, io.BytesIO(b"{}"))
        answer = io.BytesIO(json.dumps(body).encode())
        answer.headers = {}
        return answer


def ask(tmp_path, hub, *args, **env):
    from agents.cli.client import HubClient
    from agents.cli.nerva import Context, main

    environ = {"JARVIS_HOME": str(tmp_path / "install"), "JARVIS_ADMIN_TOKEN": "synthetic-owner", **env}
    ctx = Context(environ=environ, out=io.StringIO(), err=io.StringIO(),
                  client_factory=lambda chosen: HubClient.from_env(chosen, opener=hub))
    main(list(args), context=ctx)
    return ctx.err.getvalue()


@pytest.mark.parametrize("command", [
    ("approvals", "mode", "ask"), ("memory", "off"), ("memory", "on"), ("skills", "off", "Weather"),
    ("skills", "on", "Weather"), ("jobs", "pause", "1"), ("chat", "/approvals auto"),
    ("chat", " /memory approval off"),
])
def test_a_command_that_edits_through_a_hub_names_that_hubs_profile_first_and_binds_the_write(tmp_path, command):
    (tmp_path / "install-profiles" / "studio").mkdir(parents=True)
    hub = Hub({"profile": "house", "scope": "named", "others": True})
    said = ask(tmp_path, hub, *command)
    assert said.startswith("applies to profile: house\n") and said.count("applies to") == 1
    writes = [row for row in hub.sent if row[0] != "GET"]
    assert writes and {row[2] for row in writes} == {"house"}
    assert hub.sent.index(("GET", "/api/profile-scope", None)) < hub.sent.index(writes[0])


def test_the_cli_says_nothing_about_profiles_when_there_is_one_or_no_setting_changes(tmp_path):
    one = Hub({"profile": "default", "scope": "default", "others": False})
    assert "applies to" not in ask(tmp_path, one, "memory", "off")
    assert [row[1] for row in one.sent if "profile-scope" in row[1]] == []            # nothing to ask
    assert "applies to" not in ask(tmp_path, one, "memory", "off", NERVA_HUB_URL="http://127.0.0.1:9")
    (tmp_path / "install-profiles" / "studio").mkdir(parents=True)
    many = Hub({"profile": "house", "scope": "named", "others": True})
    for command in (("memory", "status"), ("approvals", "mode"), ("kanban", "list"), ("estop", "resume"),
                    ("chat", "what is on today?"), ("chat", "/stop"), ("chat", "/nerva pause")):
        assert "applies to" not in ask(tmp_path, many, *command), command


def test_the_interactive_chat_names_the_profile_before_the_first_slash_command_and_binds_each(tmp_path):
    from agents.cli.client import HubClient
    from agents.cli.nerva import Context

    (tmp_path / "install-profiles" / "studio").mkdir(parents=True)
    hub = Hub({"profile": "house", "scope": "named", "others": True})
    ctx = Context(environ={"JARVIS_HOME": str(tmp_path / "install")}, out=io.StringIO(), err=io.StringIO(),
                  client_factory=lambda chosen: HubClient.from_env(chosen, opener=hub))
    for turn in ("hello", "/approvals auto", "/memory approval off"):
        list(ctx.client().stream("/chat/stream", {"message": turn}))
    turns = [row[2] for row in hub.sent if row[1] == "/chat/stream"]
    assert turns == [None, "house", "house"]
    assert ctx.err.getvalue() == "applies to profile: house\n"
    assert hub.sent[1] == ("GET", "/api/profile-scope", None)                 # asked before the first of them


def test_the_cli_does_not_guess_when_the_hub_does_not_say_which_profile_it_runs(tmp_path):
    for scope in (403, 404, {"unexpected": 1}, {"profile": None, "others": None}):
        hub = Hub(scope)
        said = ask(tmp_path, hub, "memory", "off", NERVA_HUB_URL="https://hub.example")
        assert said.startswith("applies to: the profile of the hub at https://hub.example"), said
        assert [row[2] for row in hub.sent if row[0] == "POST"] == [None]


def test_a_selected_profile_is_named_from_this_computer(tmp_path):
    (tmp_path / "install-profiles" / "studio").mkdir(parents=True)
    hub = Hub({})
    hub.scope = {"profile": "house", "others": True}
    said = ask(tmp_path, SelectedHub(hub), "memory", "off", JARVIS_PROFILE="default")
    assert said.startswith("applies to profile: default\n")
    assert [row[2] for row in hub.sent if row[0] == "POST"] == ["default"]


class SelectedHub:
    """A hub that answers the client's own probe for the selected profile."""

    def __init__(self, hub):
        self.hub = hub

    def __call__(self, request, timeout=None):
        from agents.core import profile_endpoint

        answer = self.hub(request, timeout)
        answer.headers = {profile_endpoint.HEADER: "default"}
        return answer


def test_every_command_that_writes_to_a_profile_here_names_it_first(tmp_path, tmp_path_factory, monkeypatch):
    """Nobody keeps a list of harmless commands: each one is run on an installation with three
    profiles and the folders are compared (tests/profile_cli_sweep.py)."""
    problems = swept(tmp_path, tmp_path_factory, monkeypatch).run()
    assert not problems, "\n".join(problems)


def test_a_command_nobody_looked_at_cannot_pass_as_harmless(tmp_path, tmp_path_factory, monkeypatch):
    from agents.cli import nerva
    from agents.core.paths import data_path

    parser = argparse.ArgumentParser()
    verbs = parser.add_subparsers(dest="verb")
    verbs.add_parser("tidy").add_argument("--offline", action="store_true")
    for name in ("look", "ask"):
        verbs.add_parser(name)
    studio_source(tmp_path_factory.getbasetemp())           # made once a run, with the real commands
    monkeypatch.setattr(nerva, "_VERBS", {
        "tidy": lambda ns, ctx: data_path("tidy.json").write_text("{}", encoding="utf-8") and 0 if ns.offline
        else ctx.client().get("/api/tidy"),
        "look": lambda ns, ctx: 0, "ask": lambda ns, ctx: ctx.client().get("/api/ask")})
    sweep = swept(tmp_path, tmp_path_factory, monkeypatch)
    sweep.parser, sweep.here = parser, ""
    said = "\n".join(sweep.run())
    assert "nerva tidy --offline: changed studio, said nothing" in said
    assert "nerva tidy --offline: works without the hub" in said and "nerva look: works without the hub" in said
    assert "nerva ask" not in said and "nerva tidy: " not in said


def swept(tmp_path, tmp_path_factory, monkeypatch):
    """The installation the commands run on, with *studio* selected and nothing to reach."""
    from agents.core import backup
    from agents.core.kernel.dogfood import KernelEvidence

    def nothing(*args, **kwargs):
        raise FileNotFoundError("no program runs in this test")

    def edit(argv, path):
        """The owner's editor: raises one number."""
        text = Path(path).read_text(encoding="utf-8")
        Path(path).write_text(re.sub(r"(llm\.tool_loop_max_iterations = )\d+", r"\g<1>21", text), encoding="utf-8")
        return 0

    offline_copy(tmp_path)
    root = tmp_path / "install-profiles" / "studio"
    shutil.copytree(studio_source(tmp_path_factory.getbasetemp()).root, root)
    for folder in ("install", "install-profiles/house"):
        (tmp_path / folder).mkdir()
    work = work_folder(tmp_path)
    (root / "logs").mkdir(exist_ok=True)
    (root / "logs" / "jarvis.log").write_text("started\n", encoding="utf-8")
    environ = environment(tmp_path, "studio")
    for key in [key for key in os.environ if key.startswith(("JARVIS_", "NERVA_"))]:
        monkeypatch.delenv(key)
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(work)
    import threading

    _real_connect = socket.socket.connect
    _real_socketpair = socket.socketpair
    _pair_guard = threading.local()

    def guarded_connect(sock, address):
        if getattr(_pair_guard, "inside", False):
            return _real_connect(sock, address)
        return nothing(sock, address)

    def guarded_socketpair(*args, **kwargs):
        _pair_guard.inside = True
        try:
            return _real_socketpair(*args, **kwargs)
        finally:
            _pair_guard.inside = False

    monkeypatch.setattr(subprocess, "Popen", nothing)
    monkeypatch.setattr("agents.cli.nerva._run_editor", edit)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "socketpair", guarded_socketpair)
    monkeypatch.setattr(settings_db, "DB_PATH", root / "settings.db")
    monkeypatch.setattr("scripts.doctor.hub_env_names", lambda root: set())      # reads the whole source tree
    with monkeypatch.context() as on:
        on.setenv("JARVIS_ACTION_KERNEL", "1")
        on.setenv("JARVIS_UNIFIED_ACTION_API", "1")
        KernelEvidence().note("email.send", "deny", "not allowed")
    made = backup.create_backup(source_root=str(root), out_dir=str(backup.default_backup_dir(root)), encrypt=False)
    backup.stage_restore(Path(made["archive"]).name, source_root=str(root))
    return Sweep(tmp_path, environ)


def test_the_hud_exports_the_running_profile_and_imports_it_as_a_new_one(hub, tmp_path_factory):
    root = hub.tmp / "install-profiles" / "studio"
    shutil.copytree(studio_source(tmp_path_factory.getbasetemp()).root, root)
    before = tree(root)
    got = hub.client.get(BUNDLE)
    assert got.status_code == 200, got.text
    data = base64.b64decode(got.json()["data"])
    assert got.json()["name"] == "studio" and "llm.lm_studio_url" in {row["item"] for row in got.json()["left_out"]}
    shown = hub.client.post(f"{BUNDLE}/preview?name=notes", content=data, headers=ZIP).json()
    assert shown["can_import"] is True and shown["personas"][0]["agent"] == "scribe"
    assert sorted(p.name for p in root.parent.iterdir()) == ["studio"]

    params = {"name": "notes", "digest": shown["digest"]}
    assert hub.client.post(f"{BUNDLE}/import", params={**params, "name": "studio"}, content=data,
                           headers=ZIP).status_code == 409
    assert hub.client.post(f"{BUNDLE}/import", params={**params, "digest": "sha256:" + "0" * 64}, content=data,
                           headers=ZIP).json()["error"] == "not_previewed"
    done = hub.client.post(f"{BUNDLE}/import", params=params, content=data, headers=ZIP)
    assert done.status_code == 200, done.text
    assert tree(root) == before
    assert json.loads((root.parent / "notes" / "profile_import.json").read_text(encoding="utf-8"))["digest"] == shown["digest"]
    assert [row.action_taken for row in hub.rows] == ["profile_export", "profile_import"]
    assert shown["digest"][:23] in hub.rows[-1].content_preview


@pytest.mark.parametrize("which", ["kill switch", "emergency stop"])
def test_an_import_from_the_hud_stops_at_either_stop(hub, tmp_path_factory, monkeypatch, which):
    from agents.core import estop

    data = studio_source(tmp_path_factory.getbasetemp()).bytes
    monkeypatch.setenv("JARVIS_HOME", str(hub.tmp / "install"))
    if which == "kill switch":
        hub.switch.engage(reason="test")
    else:
        estop.engage(reason="test")
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    got = hub.client.post(f"{BUNDLE}/import", params={"name": "notes", "digest": digest}, content=data, headers=ZIP)
    expected = (403, "install_refused") if which == "kill switch" else (409, "estop_engaged")
    assert (got.status_code, got.json()["error"]) == expected, got.text
    assert not (hub.tmp / "install-profiles" / "notes").exists()


def test_only_the_owner_on_this_computer_moves_profiles(hub, monkeypatch):
    from agents import web
    from agents.core import profile_bundle_export, profile_bundle_import

    reached = []
    monkeypatch.setattr(profile_bundle_export, "export_profile", lambda *a, **k: reached.append("export"))
    monkeypatch.setattr(profile_bundle_import, "_build", lambda *a, **k: reached.append("build"))
    remote = TestClient(web.app, base_url="http://localhost", client=("192.0.2.1", 50000), headers=OWNER)
    calls = [("GET", BUNDLE), ("POST", f"{BUNDLE}/preview"), ("POST", f"{BUNDLE}/import?name=x&digest=y")]
    for method, path in calls:
        for client, headers in ((remote, {}), (hub.client, {"X-Admin-Token": "guest"}),
                                (hub.client, {"Sec-Fetch-Site": "cross-site"}),
                                (hub.client, {"Origin": "http://evil.example"}),
                                (hub.client, {"X-Forwarded-For": "127.0.0.1"})):
            got = client.request(method, path, headers={**ZIP, **headers}, content=b"x" if method == "POST" else None)
            assert got.status_code in (400, 401, 403), (method, path, headers, got.status_code)
    assert reached == []


def test_a_bundle_must_arrive_as_a_zip_of_bounded_size(hub, monkeypatch):
    from agents.core.routers import profile_bundles

    for kind in ("application/json", "text/plain", "multipart/form-data"):
        assert hub.client.post(f"{BUNDLE}/preview", content=b"x", headers={"Content-Type": kind}).status_code == 415
    monkeypatch.setattr(profile_bundles, "MAX_BUNDLE_BYTES", 10)
    assert hub.client.post(f"{BUNDLE}/preview", content=b"x" * 11, headers=ZIP).status_code == 413
    bad = hub.client.post(f"{BUNDLE}/preview", content=b"x" * 10, headers=ZIP)
    assert bad.status_code == 422 and json.loads(bad.text)["error"]
