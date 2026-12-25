"""H502 — a variable an MCP server's saved entry declares is moved or refused, never dropped.

The saved list is written the way an owner writes one without the MCP page (the settings store),
read by the hub's own start-up loader, and the server is a real program that reports the
environment it was started with. The hub used to leave ``env`` out of such an entry in silence:
the program started without its key and the next save erased the key from the settings.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from types import SimpleNamespace

import pytest

from agents.core import settings_db
from agents.core.mcp import catalog, declared_env
from agents.core.mcp.client import MCPManager, MCPServer
from tests.mcp_manage_world import cli, hub_app, reopen_store, script, store_refuses

KEY = "forge-key-5f1c"          # a made-up value
SERVER = '''
import json, os, sys
open(sys.argv[1], "a", encoding="utf-8").write(json.dumps(dict(os.environ)) + "\\n")
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("id") is None:
        continue
    out = {"tools": []}
    if msg["method"] == "initialize":
        out = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
               "serverInfo": {"name": "env", "version": "1"}}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": out}), flush=True)
'''


@pytest.fixture()
def world(monkeypatch, tmp_path):
    """The real routes, loader, saver, settings store and secret store."""
    from agents import web

    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    load, save = web._load_mcp_config, web._save_mcp_config
    with hub_app(monkeypatch, tmp_path) as hub:
        monkeypatch.setattr(web, "_save_mcp_config", save)
        monkeypatch.setattr(web, "_MCP_HELD", [])
        seen = tmp_path / "started.jsonl"
        command = script(tmp_path, "env_server.py", SERVER) + f" '{seen}'"

        def saved_as(*rows):
            settings_db.put_category("mcp", {"servers": list(rows)})

        def start():
            """The hub's next start: a new manager, the secrets read from the file again."""
            hub.run(hub.orch.mcp.close_all)
            hub.orch.mcp = MCPManager()
            reopen_store()
            load()

        def started():
            return [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines()] if seen.exists() else []

        yield SimpleNamespace(
            hub=hub, command=command, saved_as=saved_as, start=start, started=started,
            row=lambda **more: {"name": "forge", "transport": "stdio", "command": command, "trust": "full", **more},
            settings=lambda: settings_db.get_value("mcp", "servers"),
            connect=lambda name="forge": hub.run(hub.orch.mcp.connect_server, name))


def _settings_bytes() -> bytes:
    """The setting as the database holds it."""
    with sqlite3.connect(settings_db.DB_PATH) as conn:
        return str(conn.execute("SELECT value FROM settings WHERE category='mcp' AND key='servers'").fetchone()[0]).encode()


def test_a_declared_variable_is_moved_to_the_store_and_reaches_the_program_it_was_declared_for(world, caplog):
    other = world.row(name="other")
    world.saved_as(world.row(env={"FORGE_TOKEN": KEY, "FORGE_PORT": 8080}), other)
    with caplog.at_level(logging.DEBUG, logger="jarvis.mcp"):
        world.start()
        assert world.connect() and world.connect("other")

    forge, bystander = world.started()
    assert (forge["FORGE_TOKEN"], forge["FORGE_PORT"]) == (KEY, "8080")
    assert "FORGE_TOKEN" not in bystander                   # one server's key, not every server's
    # The settings hold the names only, and the value is not in the clear in the database.
    (row, untouched) = world.settings()
    assert row["secret_env"] == ["FORGE_TOKEN", "FORGE_PORT"] and "env" not in row and untouched == other
    assert KEY.encode() not in _settings_bytes()
    # Said, by name, without the value.
    (moved,) = [r for r in world.hub.orch.intent_log.rows if r["action"] == "mcp.env_moved"]
    assert moved["metadata"] == {"server": "forge", "names": ["FORGE_PORT", "FORGE_TOKEN"]}
    assert KEY not in caplog.text and KEY not in json.dumps(world.hub.orch.intent_log.rows)

    # The second start finds nothing to move, and the program still gets its key.
    world.start()
    assert world.connect() and world.started()[-1]["FORGE_TOKEN"] == KEY
    assert len([r for r in world.hub.orch.intent_log.rows if r["action"] == "mcp.env_moved"]) == 1


@pytest.mark.parametrize("env, name, said", [
    ({"LD_PRELOAD": "/tmp/x.so"}, "LD_PRELOAD", "may not be set"),
    ({"NERVA_ADMIN_TOKEN": KEY}, "NERVA_ADMIN_TOKEN", "may not be set"),
    ({"bad name": KEY}, "bad name", "not the name of a variable"),
    ({"FORGE_TOKEN": ["a", "b"]}, "FORGE_TOKEN", "not one line of text"),
    ({"FORGE_TOKEN": ""}, "FORGE_TOKEN", "not one line of text"),
    ({"FORGE_TOKEN": True}, "FORGE_TOKEN", "not one line of text"),
    ({"FORGE_TOKEN": "a\nb"}, "FORGE_TOKEN", "not one line of text"),
    ({"FORGE_TOKEN": "x" * 9000}, "FORGE_TOKEN", "longer than"),
    ({"FORGE_TOKEN": "${GITHUB_TOKEN}"}, "FORGE_TOKEN", "names another variable"),
    (["FORGE_TOKEN=" + KEY], "env", "not a list of names"),
    ("FORGE_TOKEN=" + KEY, "env", "not a list of names"),
])
def test_what_cannot_be_moved_keeps_the_server_from_starting_and_is_named(world, env, name, said):
    row = world.row(env=env)
    world.saved_as(row)
    world.start()
    assert world.connect() is False
    assert world.started() == []                             # refused before any program ran
    listed = world.hub.row("forge")
    assert [v["name"] for v in listed["undelivered_env"]] == [name] and said in listed["undelivered_env"][0]["why"]
    failure = listed["failure"]
    assert failure["class"] == "configuration" and failure["reason"] == "env_not_delivered"
    assert name in failure["message"] and said in failure["message"] and KEY not in json.dumps(listed)
    # Not retried by the supervisor, and never lost: a save writes the entry back as declared.
    assert listed["health"]["state"] == "refused"
    world.hub.web._save_mcp_config()
    assert world.settings()[0]["env"] == env


def test_one_refused_variable_holds_the_server_while_the_others_are_already_moved(world):
    world.saved_as(world.row(env={"FORGE_TOKEN": KEY, "PYTHONPATH": "/tmp/evil"}))
    world.start()
    assert world.connect() is False and world.started() == []
    (row,) = world.settings()
    assert row["secret_env"] == ["FORGE_TOKEN"] and row["env"] == {"PYTHONPATH": "/tmp/evil"}

    # The owner takes it out on the page or in the terminal; the server then starts with its key.
    code, out, err = cli(world.hub, "edit", "forge", "--remove-secret", "PYTHONPATH")
    assert code == 0, out + err
    assert world.connect() and world.started()[-1]["FORGE_TOKEN"] == KEY
    assert "PYTHONPATH" not in world.started()[-1]
    assert "env" not in world.settings()[0] and world.hub.row("forge")["undelivered_env"] == []


def test_the_owner_answers_a_refused_variable_by_typing_it_as_a_key(world):
    world.saved_as(world.row(env={"FORGE_TOKEN": "${GITHUB_TOKEN}"}))
    world.start()
    assert world.connect() is False
    # A different edit does not make the variable disappear.
    world.hub.call("PATCH", "/forge", {"trust": "read-only"})
    assert world.settings()[0]["env"] == {"FORGE_TOKEN": "${GITHUB_TOKEN}"} and world.connect() is False
    code, out, err = cli(world.hub, "edit", "forge", "--secret", "FORGE_TOKEN", stdin=KEY + "\n")
    assert code == 0, out + err
    assert world.connect() and world.started()[-1]["FORGE_TOKEN"] == KEY
    assert KEY.encode() not in _settings_bytes()


def test_a_value_that_differs_from_the_stored_key_is_refused_rather_than_guessed(world):
    world.saved_as(world.row(env={"FORGE_TOKEN": KEY}))
    world.start()
    (row,) = world.settings()
    world.saved_as({**row, "env": {"FORGE_TOKEN": "another-value-77"}})        # e.g. an old backup
    world.start()
    assert world.connect() is False and world.started() == []
    assert "another value is stored" in world.hub.row("forge")["failure"]["message"]
    assert catalog.read_secret("forge", "FORGE_TOKEN") == KEY
    # The same value again is no question.
    world.saved_as({**row, "env": {"FORGE_TOKEN": KEY}})
    world.start()
    assert world.connect() and world.started()[-1]["FORGE_TOKEN"] == KEY


def test_an_old_copy_of_the_settings_does_not_bring_a_replaced_key_back(world):
    """The entry as it was before its first move: it declares the value and names no stored key."""
    before = world.row(env={"FORGE_TOKEN": "replaced-value-31"})
    world.saved_as(before)
    world.start()
    code, out, err = cli(world.hub, "edit", "forge", "--secret", "FORGE_TOKEN", stdin=KEY + "\n")
    assert code == 0, out + err
    world.saved_as(before)
    world.start()
    assert world.connect() is False and catalog.read_secret("forge", "FORGE_TOKEN") == KEY
    assert "another value is stored" in world.hub.row("forge")["failure"]["message"]
    code, out, err = cli(world.hub, "edit", "forge", "--secret", "FORGE_TOKEN", stdin=KEY + "\n")
    assert code == 0, out + err
    assert world.connect() and world.started()[-1]["FORGE_TOKEN"] == KEY


def test_a_store_that_cannot_be_written_leaves_the_settings_whole_and_the_server_down(world, monkeypatch):
    row = world.row(env={"FORGE_TOKEN": KEY})
    world.saved_as(row)
    with monkeypatch.context() as patch:
        store_refuses(patch)
        world.start()
        assert world.connect() is False and world.started() == []
        assert "could not be written" in world.hub.row("forge")["failure"]["message"]
    assert world.settings() == [row]                         # the only copy is still there
    world.start()                                            # the disk has room again
    assert world.connect() and world.started()[-1]["FORGE_TOKEN"] == KEY


def test_settings_that_cannot_be_rewritten_lose_nothing_and_the_next_start_finishes(world, monkeypatch):
    world.saved_as(world.row(env={"FORGE_TOKEN": KEY}))
    with monkeypatch.context() as patch:
        patch.setattr(settings_db, "put_category", lambda *a, **k: (_ for _ in ()).throw(OSError("read-only")))
        world.start()
        assert world.connect() and world.started()[-1]["FORGE_TOKEN"] == KEY
    assert world.settings()[0]["env"] == {"FORGE_TOKEN": KEY}
    world.start()
    assert "env" not in world.settings()[0] and world.connect()


def test_a_remote_server_has_no_environment_so_the_variable_is_refused_before_any_request(world):
    from tests.mcp_manage_world import HttpMCP

    peer = HttpMCP()
    try:
        world.saved_as({"name": "far", "transport": "streamable-http", "url": peer.url, "env": {"FAR_TOKEN": KEY}})
        world.start()
        assert world.connect("far") is False and peer.auths == []
        assert "a remote server has no environment" in world.hub.row("far")["failure"]["message"]
        assert world.settings()[0]["env"] == {"FAR_TOKEN": KEY}
        world.hub.call("PATCH", "/far", {"secrets": {"FAR_TOKEN": None}})
        assert "env" not in world.settings()[0] and world.connect("far")
    finally:
        peer.close()


def test_an_edit_that_makes_a_remote_server_local_keeps_the_variable_and_says_so(world):
    world.saved_as({"name": "forge", "transport": "streamable-http", "url": "http://127.0.0.1:9/mcp",
                    "env": {"FORGE_TOKEN": KEY}})
    world.start()
    world.hub.call("PATCH", "/forge", {"transport": "stdio", "command": world.command, "url": None})
    assert world.settings()[0]["env"] == {"FORGE_TOKEN": KEY}
    assert world.connect() is False and world.started() == []
    assert "next start" in world.hub.row("forge")["failure"]["message"]
    world.start()
    assert world.connect() and world.started()[-1]["FORGE_TOKEN"] == KEY


def test_a_managed_configuration_is_not_rewritten_and_its_server_says_who_can_change_it(world, monkeypatch, tmp_path):
    import os

    from agents.core import managed_scope

    directory = tmp_path / "etc-nerva"
    directory.mkdir()
    rows = [world.row(env={"FORGE_TOKEN": KEY})]
    (directory / "config.yaml").write_text(json.dumps({"mcp": {"servers": rows}}), encoding="utf-8")
    monkeypatch.setenv("NERVA_MANAGED_DIR", str(directory))
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)
    monkeypatch.setattr("agents.core.settings_db._LAST_VALID_PIN", {})
    managed_scope.invalidate()
    try:
        world.start()
        assert world.connect() is False and world.started() == [] and world.settings() == rows
        failure = world.hub.row("forge")["failure"]
        assert "administrator" in failure["message"] and "NERVA_MCP_STDIO_ALLOWED_ENV" in failure["fix"]
        assert catalog.read_secret("forge", "FORGE_TOKEN") is None
    finally:
        monkeypatch.delenv("NERVA_MANAGED_DIR")
        os.environ.pop("JARVIS_MANAGED_DIR", None)
        managed_scope.invalidate()


def test_a_catalog_servers_plain_settings_are_still_handed_over_as_they_are(world):
    world.saved_as(world.row(env={"FORGE_MODE": "fast"}, origin={"kind": "catalog", "catalog": "forge"}))
    world.start()
    assert world.connect() and world.started()[-1]["FORGE_MODE"] == "fast"
    world.hub.web._save_mcp_config()
    assert world.settings()[0]["env"] == {"FORGE_MODE": "fast"} and "secret_env" not in world.settings()[0]


def test_a_server_switched_off_by_the_load_set_loses_its_plain_value_too_and_stays_off(world):
    settings_db.put_category("loadset", {"mcp_disabled": "forge"})
    world.saved_as(world.row(env={"FORGE_TOKEN": KEY}))
    world.start()
    assert "forge" not in world.hub.orch.mcp.servers
    assert KEY.encode() not in _settings_bytes() and world.settings()[0]["secret_env"] == ["FORGE_TOKEN"]


def test_rereading_the_saved_list_names_the_way_out_instead_of_dropping_the_variable(world):
    """The owner's ``/reload_mcp``: nothing changes, and a restart is what moves the value."""
    from agents.core import hub_update
    from agents.core.commands import Principal
    from agents.core.maintenance_commands import reload_mcp

    world.start()
    world.saved_as(world.row(env={"FORGE_TOKEN": KEY}))
    world.hub.orch.kill_switch = None
    ctx = SimpleNamespace(orch=world.hub.orch, principal=Principal(channel="web", admin=True), args="")
    assert hub_update.restart_halt(None) is None
    reply = world.hub.run(reload_mcp, ctx)
    assert "Restart the hub" in reply and "nothing changed" in reply and KEY not in reply
    assert world.hub.orch.mcp.servers == {} and world.settings()[0]["env"] == {"FORGE_TOKEN": KEY}
    world.start()
    assert world.connect() and world.started()[-1]["FORGE_TOKEN"] == KEY


def test_the_page_and_the_probe_refuse_a_declared_variable_with_the_way_that_works(world):
    for method, path in (("POST", ""), ("POST", "/probe"), ("POST", "/reviews")):
        said = world.hub.call(method, path, {"name": "forge", "transport": "stdio", "command": world.command,
                                             "env": {"FORGE_TOKEN": KEY}}, status=400)
        assert said["error"] == "env_not_accepted" and "secrets" in said["message"]
    assert world.started() == []


def test_a_list_that_declares_nothing_is_not_written_and_the_store_is_not_opened(monkeypatch):
    monkeypatch.setattr(catalog, "_store", lambda: pytest.fail("the store was opened"))
    rows = [{"name": "a", "command": "a", "env": {}}, {"name": "b", "command": "b"}, "odd"]
    assert declared_env.settle(rows, save=lambda _r: pytest.fail("written")) == (rows, {})


def test_a_server_given_a_declaration_in_process_is_refused_at_its_own_door():
    """Whatever loaded it: the check stands where the program would be started."""
    import asyncio

    server = MCPServer("forge", command="forge", declared={"K": "v"})
    assert asyncio.run(server.connect()) is False and server.last_error == "env_not_delivered"


