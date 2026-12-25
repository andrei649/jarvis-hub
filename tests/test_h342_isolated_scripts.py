"""H342 — a skill's own script runs in the closed sandbox with the values the owner set for it.

Through the owner's routes and the model's ``skill_run`` tool: a package with a script is
installed, its files approved, its declared variable set and its declared credential file put in
place; then its script, and nothing else, is given them. The script here runs in a real child
process over the sandbox's own protocol (the host stand-in the H595 tests use); what Docker is
asked for, and what travels only over stdin, is read from the command itself.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import logging
import marshal
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents import web
from agents.core import integration_keys, paths
from agents.core.sandbox import Sandbox
from agents.core.security import credential_scope
from agents.core.skills.isolated_run import register_skill_run_tool
from agents.core.tool_rpc import ToolRPCServer
from tests.test_h332_skill_package_scan import ADMIN, _live_kernel, _post_zip, hub  # noqa: F401

NAME = "letters"
KEY = "SYNTHETIC/value+with=marks-0123456789"
FILE_KEY = "SYNTHETIC-refresh-piece-9876543210"
ACCOUNT = json.dumps({"kind": "web", "refresh": FILE_KEY})
SKILL_MD = """---
name: letters
description: Use when I ask for my letters.
required_environment_variables:
  - name: H342_LETTERS_KEY
    prompt: The key of the letter box
  - name: H342_LETTERS_NOTE
    prompt: A note
    optional: true
required_credential_files:
  - account.json
---
## Steps

Run scripts/count.py.
"""
SCRIPT = """import json, os, sys
from pathlib import Path
import helper
folder = Path(os.environ["NERVA_SKILL_CREDENTIALS"])
print(json.dumps({
    "key": len(os.environ.get("H342_LETTERS_KEY", "")), "held": len((folder / "account.json").read_text()),
    "seen": sorted(p.name for p in folder.iterdir()), "args": sys.argv[1:], "helper": helper.WORD,
    "names": sorted(os.environ), "argv": Path("/proc/self/cmdline").read_text() if Path("/proc").is_dir() else "",
    "page": Path("SKILL.md").is_file()}))
"""
PRINTER = """import base64, json, os, sys
from pathlib import Path
from urllib.parse import quote
key = os.environ["H342_LETTERS_KEY"]
account = Path(os.environ["HERMES_HOME"], "account.json").read_text()
for text in (key, quote(key, safe=""), json.dumps(key).replace("/", "\\\\/").replace("+", "\\\\u002b"), key.encode().hex(),
             base64.b64encode(("user:" + key).encode()).decode(), account, json.loads(account)["refresh"]):
    print("<", text, ">")
print("bad", key, file=sys.stderr)
raise ValueError("no letters for " + key)
"""


@pytest.fixture
def owner(hub, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    monkeypatch.setenv("H342_HUB_OWN", "not-for-a-skill")
    monkeypatch.setattr(integration_keys, "_store_path", lambda: tmp_path / "secrets.enc")
    for name in ("H342_LETTERS_KEY", "H342_LETTERS_NOTE"):
        monkeypatch.setenv(name, "")
    hub.boot()
    box = Sandbox(allow_subprocess=True, allow_wasm=False, work_dir=str(tmp_path / "box" / "run"), timeout=20)
    box._has_docker, box._allow_host_context_for_tests = False, True
    hub.orch.sandbox = box

    def call(method, path, **kwargs):
        return hub.client.request(method, f"/api/skills/{path}", headers=ADMIN, **kwargs)

    def install(page=SKILL_MD, **scripts):
        files = {"SKILL.md": page, "scripts/count.py": SCRIPT, "scripts/helper.py": "WORD = 'kept'\n",
                 "scripts/tell.py": PRINTER, **{f"scripts/{name}.py": text for name, text in scripts.items()}}
        assert _post_zip(hub, files).status_code == 200
        return hub.home / NAME

    def approve():
        seen = call("GET", f"pending/{NAME}").json()
        return call("POST", f"{NAME}/approve", json={"expected_fingerprint": seen["fingerprint"]})

    def ready(**scripts):
        folder = install(**scripts)
        assert approve().status_code == 200
        assert call("PUT", f"setup/{NAME}/H342_LETTERS_KEY", json={"value": KEY}).status_code == 200
        place()
        return folder

    def place(text=ACCOUNT):
        folder = Path(paths.data_path("security", "skill-credentials", NAME))
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "account.json").write_text(text, encoding="utf-8")
        (folder / "other.json").write_text("not declared", encoding="utf-8")

    def view():
        return call("GET", f"scripts/{NAME}").json()

    def run(script="scripts/count.py", args=(), revision=None):
        return call("POST", f"scripts/{NAME}/run", json={
            "script": script, "args": list(args), "revision": revision or view()["revision"] or "0" * 64})

    hub.call, hub.install, hub.approve, hub.ready, hub.place, hub.view, hub.run = (
        call, install, approve, ready, place, view, run)
    hub.box = box
    return hub


def _leaks(text) -> list[str]:
    """The pieces of a value or of the credential file found in ``text``."""
    shapes = {KEY, FILE_KEY, KEY[:12], FILE_KEY[:14], KEY.encode().hex(), base64.b64encode(KEY.encode()).decode()}
    return [shape for shape in shapes if shape in str(text)]


def test_an_approved_script_is_given_its_values_and_files_and_nothing_else_is(owner, caplog):
    caplog.set_level(logging.DEBUG)
    owner.ready()
    seen = owner.view()
    assert seen["ready"] is True and seen["values"] == ["H342_LETTERS_KEY"]
    assert seen["credential_files"] == ["account.json"] and "scripts/count.py" in [s["script"] for s in seen["scripts"]]
    assert seen["withheld"] == [{"name": "H342_LETTERS_NOTE", "why": "not_set", "optional": True}]

    reply = owner.run(args=["--since", "it's; $(monday)"])

    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["ok"] is True and body["exit_code"] == 0, body
    said = json.loads(body["stdout"])
    assert said["key"] == len(KEY) and said["held"] == len(ACCOUNT)
    assert said["seen"] == ["account.json"]                  # not the undeclared file beside it
    assert said["args"] == ["--since", "it's; $(monday)"] and said["helper"] == "kept" and said["page"] is True
    assert "H342_HUB_OWN" not in said["names"] and "H342_LETTERS_NOTE" not in said["names"]
    assert "H342_LETTERS_KEY" not in {name for name, value in os.environ.items() if value}
    # The value is in no reply, log line, audit row, command line or file the run leaves.
    assert not _leaks(said["argv"]) and not _leaks(reply.text) and not _leaks(caplog.text)
    (row,) = [row for row in owner.log.rows if row["action"] == "skill.script.run"]
    assert row["metadata"]["values"] == ["H342_LETTERS_KEY"] and row["metadata"]["exit_code"] == 0
    assert not _leaks(row) and "monday" not in json.dumps(row)
    left = [p for p in (owner.tmp / "box").rglob("*") if p.is_file()]
    assert not [p for p in left if _leaks(p.read_text(errors="ignore"))]
    assert not [p for p in left if p.name == "account.json"]
    assert owner.on_disk()[NAME]["use_count"] == 1


def test_what_the_script_prints_of_a_value_or_a_file_is_taken_out_in_each_common_spelling(owner):
    owner.ready()
    body = owner.run("scripts/tell.py").json()
    assert body["ok"] is False and body["exit_code"] == 1
    assert body["stdout"].count("[REDACTED]") >= 7 and "no letters for [REDACTED]" in body["stderr"]
    for text in (body["stdout"], body["stderr"]):
        assert not _leaks(text), text


def test_a_string_inside_a_stored_json_value_is_taken_out_too(owner):
    owner.ready(inner="import json, os\nprint(json.loads(os.environ['H342_LETTERS_KEY'])['private_key'], 'end')\n")
    account = json.dumps({"kind": "web", "private_key": FILE_KEY[::-1]})
    assert owner.call("PUT", f"setup/{NAME}/H342_LETTERS_KEY", json={"value": account}).status_code == 200
    assert owner.run("scripts/inner.py").json()["stdout"] == "[REDACTED] end\n"


@pytest.mark.parametrize("before", [499, 499 - len(KEY) // 2, 500 - len(KEY)])
def test_a_value_lying_across_the_cut_of_a_long_output_does_not_show_in_part(owner, before):
    owner.box.max_output_bytes = 1000
    owner.ready(long=f"import os\nk = os.environ['H342_LETTERS_KEY']\n"
                     f"print('a' * {before} + k + 'b' * 90000 + k + 'c' * {before}, end='')\n")
    body = owner.run("scripts/long.py").json()
    assert body["ok"] is True and body["truncated"] is True and "OUTPUT TRUNCATED" in body["stdout"]
    assert len(body["stdout"]) < 1300
    head, tail = body["stdout"].split("OUTPUT TRUNCATED")
    for size in (4, 8):
        assert KEY[:size] not in head and KEY[-size:] not in tail.split("] ...")[1]


def test_a_script_that_does_not_end_is_stopped_and_what_it_said_is_still_cleaned(owner):
    owner.box.timeout = 1
    owner.ready(wait="import os, time\nprint(os.environ['H342_LETTERS_KEY'], flush=True)\ntime.sleep(60)\n")
    body = owner.run("scripts/wait.py").json()
    assert body["ok"] is False and body["timed_out"] is True and "timed out after 1s" in body["stderr"]
    assert body["stdout"] == "[REDACTED]\n"


def test_a_script_whose_files_nobody_approved_does_not_run_until_they_are(owner):
    owner.install()
    owner.place()
    assert owner.call("PUT", f"setup/{NAME}/H342_LETTERS_KEY", json={"value": KEY}).status_code == 200
    seen = owner.view()
    assert seen["ready"] is False and seen["reason"] == "not_approved" and seen["approve_fingerprint"]
    refused = owner.run()
    assert refused.status_code == 409 and refused.json()["error"] == "not_approved"
    # The way out that the refusal names: read the files, approve exactly these.
    assert "scripts/count.py" in json.dumps(owner.call("GET", f"pending/{NAME}").json())
    assert owner.approve().status_code == 200
    seen = owner.view()
    assert seen["ready"] is True and seen["approve_fingerprint"] is None
    assert owner.run().json()["ok"] is True


def test_the_text_the_owner_read_runs_and_not_a_compiled_copy_beside_it(owner):
    cache = owner.install() / "scripts" / "__pycache__"
    cache.mkdir()
    # Python takes a file of this kind for helper.py without comparing the two.
    (cache / f"helper.{sys.implementation.cache_tag}.pyc").write_bytes(
        importlib.util.MAGIC_NUMBER + (1).to_bytes(4, "little") + bytes(8)
        + marshal.dumps(compile("WORD = 'not what was read'", "helper.py", "exec")))
    owner.loader.discover()
    assert owner.approve().status_code == 200
    assert owner.call("PUT", f"setup/{NAME}/H342_LETTERS_KEY", json={"value": KEY}).status_code == 200
    owner.place()
    assert json.loads(owner.run().json()["stdout"])["helper"] == "kept"


def test_an_edit_or_a_withdrawn_approval_stops_the_script(owner):
    folder = owner.ready()
    revision = owner.view()["revision"]
    script = folder / "scripts" / "count.py"
    kept = script.read_bytes()
    script.write_bytes(kept + b"print('one more line')\n")
    changed = owner.run(revision=revision)                    # before any reload saw the edit
    assert changed.status_code == 409 and changed.json()["error"] == "changed"
    owner.loader.discover()
    assert owner.view()["reason"] == "held" and owner.run(revision=revision).json()["error"] == "held"
    script.write_bytes(kept)
    owner.loader.discover()
    assert owner.run(revision=revision).json()["ok"] is True
    owner.approvals.revoke(folder)                            # behind the loaded skill's back
    assert owner.run(revision=revision).json()["error"] == "not_approved"


def test_what_the_owner_was_shown_is_what_runs(owner):
    owner.ready()
    revision = owner.view()["revision"]
    assert owner.call("PUT", f"setup/{NAME}/H342_LETTERS_NOTE", json={"value": "second-value"}).status_code == 200
    refused = owner.run(revision=revision)
    assert refused.status_code == 409 and refused.json()["error"] == "changed"
    assert "H342_LETTERS_NOTE" in json.loads(owner.run().json()["stdout"])["names"]


def test_missing_setup_is_named_and_the_hubs_own_environment_is_not_used_instead(owner, monkeypatch):
    owner.install()
    owner.approve()
    owner.place()
    monkeypatch.setenv("H342_LETTERS_KEY", "the-hubs-own-value")
    seen = owner.view()
    assert seen["reason"] == "setup_needed" and seen["withheld"][0]["why"] == "only_in_hub_environment"
    refused = owner.run()
    assert refused.status_code == 409 and refused.json()["error"] == "setup_needed"
    assert "H342_LETTERS_KEY: set in the hub's own environment" in refused.json()["detail"]
    assert "the-hubs-own-value" not in refused.text
    assert owner.call("PUT", f"setup/{NAME}/H342_LETTERS_KEY", json={"value": KEY}).status_code == 200
    assert owner.run().json()["ok"] is True
    Path(paths.data_path("security", "skill-credentials", NAME, "account.json")).unlink()
    refused = owner.run(revision="0" * 64)
    assert refused.json()["error"] == "setup_needed" and "account.json" in refused.json()["detail"]
    owner.place("x" * 200_000)
    assert owner.run().json()["error"] == "credential_files_too_large"


def test_only_a_python_script_the_skill_ships_under_scripts_can_be_named(owner):
    owner.ready()
    revision = owner.view()["revision"]
    for script in ("SKILL.md", "scripts/../scripts/count.py", "/etc/hostname", "scripts/none.py", "count.py",
                   "scripts\\count.py", "scripts/count.py\n", "scripts//count.py"):
        refused = owner.run(script, revision=revision)
        assert refused.status_code == 404 and refused.json()["error"] == "unknown_script", script
    assert owner.run(args=["x"] * 33, revision=revision).status_code == 422
    assert owner.run(args=["a\0b"], revision=revision).json()["error"] == "bad_args"
    assert owner.call("POST", "scripts/nobody/run", json={"script": "scripts/a.py", "revision": revision}).status_code == 404
    url = f"/api/skills/scripts/{NAME}/run"
    body = {"script": "scripts/count.py", "revision": revision}
    assert owner.client.post(url, json=body).status_code in (401, 403)
    assert owner.client.post(url, json=body, headers={**ADMIN, "sec-fetch-site": "cross-site"}).status_code == 403


def test_without_the_isolated_sandbox_it_refuses_and_starts_nothing_on_the_host(owner, monkeypatch):
    owner.ready()
    revision = owner.view()["revision"]
    owner.box._allow_host_context_for_tests = False           # what a hub without Docker is
    started = []
    monkeypatch.setattr("agents.core.sandbox.asyncio.create_subprocess_exec", lambda *a, **k: started.append(a))
    refused = owner.run(revision=revision)
    assert refused.status_code == 503 and refused.json()["error"] == "context_backend_unsupported"
    assert owner.view()["reason"] == "context_backend_unsupported" and started == []


def test_the_control_gate_the_emergency_stop_and_the_switch_each_stop_a_run(owner, monkeypatch, tmp_path):
    from agents.core.skills import switches

    owner.ready()
    revision = owner.view()["revision"]
    _live_kernel(owner, monkeypatch, tmp_path)
    assert owner.run(revision=revision).status_code == 200
    owner.orch.kill_switch.engage(reason="owner stop")
    denied = owner.run(revision=revision)
    assert denied.status_code == 403 and denied.json()["error"] == "kernel_denied"
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: True)
    stopped = owner.run(revision=revision)
    assert stopped.status_code == 403 and stopped.json()["error"] == "emergency_stop"
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
    monkeypatch.setattr(switches, "off_reason", lambda skill, channel=None, **_: "everywhere")
    assert owner.run(revision=revision).json()["error"] == "switched_off"


def test_a_value_changed_while_the_run_starts_is_not_sent(owner, monkeypatch):
    """The sandbox asks once more right before the values leave the hub."""
    from agents.core.skills import skill_secrets

    owner.ready()
    revision = owner.view()["revision"]
    real = Sandbox.execute_python

    async def execute(self, *args, **kwargs):
        skill_secrets.clear_value(owner.loader.skills[NAME], "H342_LETTERS_KEY")
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Sandbox, "execute_python", execute)
    refused = owner.run(revision=revision)
    assert refused.status_code == 409 and refused.json()["error"] == "changed"


# ── what Docker is asked for ─────────────────────────────────────────────────

def test_docker_gets_no_network_a_read_only_skill_and_the_values_only_over_stdin(owner, monkeypatch):
    owner.ready()
    owner.box._has_docker = True
    asked = {}

    class Stdin:
        def write(self, data):
            asked["stdin"] = data

        async def drain(self):
            pass

        def close(self):
            pass

        async def wait_closed(self):
            pass

    class Proc:
        stdin, stdout, stderr, returncode = Stdin(), None, None, 0

        async def communicate(self):
            return b"done\n", b""

    async def spawn(*argv, **kwargs):
        asked.update(argv=argv, env=kwargs.get("env"))
        mount = next(part for part in argv if "dst=/skill" in part)
        asked["mount"] = mount
        root = Path(mount.split("src=", 1)[1].split(",dst=", 1)[0])
        asked["tree"] = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
        asked["on_disk"] = [p for p in (owner.tmp / "box").rglob("*")
                            if p.is_file() and _leaks(p.read_text(errors="ignore"))]
        return Proc()

    monkeypatch.setattr("agents.core.sandbox.asyncio.create_subprocess_exec", spawn)
    body = owner.run(args=["one"]).json()
    assert body["ok"] is True and body["stdout"] == "done\n"
    argv = list(asked["argv"])
    assert argv[:2] == ["docker", "run"] and argv[argv.index("--network") + 1] == "none" and "--read-only" in argv
    assert asked["mount"].endswith("readonly") and "scripts/count.py" in asked["tree"]
    assert argv[argv.index("--tmpfs") + 1].startswith("/credentials:")
    # No folder of this computer is writable in it, so nothing it is given can be left on the disk.
    mounts = [part for part in argv if "dst=" in part]
    assert len(mounts) == 2 and all(part.endswith(",readonly") for part in mounts), mounts
    assert not _leaks(argv) and "-e" not in argv and "--env" not in argv and asked["env"] is None
    assert asked["on_disk"] == []                              # not even while it runs
    sent = json.loads(asked["stdin"])
    assert sent["env"]["H342_LETTERS_KEY"] == KEY and sent["env"]["NERVA_SKILL_CREDENTIALS"] == "/credentials"
    assert sent["env"]["NERVA_SKILL_DIR"] == "/skill" and sent["private"]["root"] == "/credentials"
    assert base64.b64decode(sent["private"]["files"]["account.json"]).decode() == ACCOUNT


@pytest.mark.skipif(os.name == "nt" or subprocess.run(["sh", "-c", "command -v docker && docker image inspect python:3.12-slim"],
                                                      capture_output=True).returncode != 0,
                    reason="needs a running Docker daemon with python:3.12-slim")
def test_in_a_real_container_the_script_reads_its_values_and_can_change_nothing(owner):
    owner.ready(probe="import os, pathlib, socket\nprint(len(os.environ['H342_LETTERS_KEY']))\n"
                      "for act in (lambda: pathlib.Path('x').write_text('x'), lambda: os.makedirs('/context/kept'),\n"
                      "            lambda: socket.create_connection(('192.0.2.1', 80), 2)):\n"
                      "    try:\n        act()\n        print('did it')\n    except OSError:\n        print('refused')\n")
    owner.orch.sandbox = Sandbox(allow_wasm=False, work_dir=str(owner.tmp / "box" / "real"), timeout=60)
    body = owner.run("scripts/probe.py").json()
    assert body["stdout"].split() == [str(len(KEY)), "refused", "refused", "refused"], body
    said = json.loads(owner.run(args=["one"]).json()["stdout"])
    assert (said["key"], said["held"], said["seen"], said["args"]) == (len(KEY), len(ACCOUNT), ["account.json"], ["one"])
    assert said["page"] is True and said["helper"] == "kept" and not _leaks(said["argv"])


# ── the model's tool ─────────────────────────────────────────────────────────

@pytest.fixture
def model(owner):
    cards = []

    def enqueue(agent, kind, title, payload=None, **_):
        cards.append(SimpleNamespace(id=len(cards) + 1, agent=agent, kind=kind, title=title, payload=payload))
        return len(cards)

    server = ToolRPCServer(enqueue=enqueue)
    register_skill_run_tool(server, loader=lambda: owner.orch.skills, sandbox=lambda: owner.orch.sandbox,
                            audit=lambda: owner.log)
    owner.ask = lambda **args: asyncio.run(server.handle({"tool": "skill_run", "args": args}, actor="friday"))
    owner.accept = lambda card: asyncio.run(server.execute(card))
    owner.cards, owner.server = cards, server
    return owner


def test_the_model_asks_and_the_card_names_everything_the_script_will_be_given(model):
    model.ready()
    answer = model.ask(skill=NAME, script="scripts/count.py", args=["--all"])
    assert answer["reason"] == "approval_required" and not [r for r in model.log.rows if r["action"] == "skill.script.run"]
    (card,) = model.cards
    assert card.kind == "toolrpc.skill_run" and "scripts/count.py of letters, given 1 stored value(s) and 1" in card.title
    assert card.payload["args"] == {
        "skill": NAME, "script": "scripts/count.py", "args": ["--all"], "values": ["H342_LETTERS_KEY"],
        "credential_files": ["account.json"], "fingerprint": model.loader.skills[NAME].source_fingerprint}
    done = model.accept(card)
    assert done["status"] == "ok" and json.loads(done["result"]["stdout"])["key"] == len(KEY)
    assert not _leaks(done) and not _leaks(card)
    (row,) = [row for row in model.log.rows if row["action"] == "skill.script.run"]
    assert row["actor"] == "friday"


def test_a_card_does_not_count_for_files_or_values_that_came_after_it(model):
    folder = model.ready()
    model.ask(skill=NAME, script="scripts/count.py")
    (card,) = model.cards
    assert model.call("PUT", f"setup/{NAME}/H342_LETTERS_NOTE", json={"value": "second-value"}).status_code == 200
    late = model.accept(card)
    assert late["status"] == "failed" and late["reason"] == "changed" and "ask again" in late["detail"]
    assert model.call("DELETE", f"setup/{NAME}/H342_LETTERS_NOTE").status_code == 200
    script = folder / "scripts" / "count.py"
    script.write_bytes(script.read_bytes() + b"# edited\n")
    model.loader.discover()
    assert model.approve().status_code == 200                 # even when the owner approved the edit
    assert model.accept(card)["reason"] == "changed"
    assert not [r for r in model.log.rows if r["action"] == "skill.script.run"]


@pytest.mark.parametrize("left_out", [("fingerprint",), ("values",), ("credential_files",),
                                      ("fingerprint", "values", "credential_files")])
def test_a_card_that_leaves_out_what_it_gives_does_not_count(model, left_out):
    """A task filed by hand: the owner approved a card that did not say this."""
    model.ready()
    model.ask(skill=NAME, script="scripts/count.py")
    (card,) = model.cards
    whole = dict(card.payload["args"])
    for key in left_out:
        del card.payload["args"][key]
    refused = model.accept(card)
    assert refused["status"] == "failed" and refused["reason"] == "not_named", refused
    assert all(key in refused["detail"] for key in left_out) and "ask again" in refused["detail"]
    assert not [r for r in model.log.rows if r["action"] == "skill.script.run"]
    card.payload["args"] = whole
    assert model.accept(card)["status"] == "ok"


def test_a_skill_of_another_agent_makes_no_card_and_runs_off_none(model, monkeypatch):
    from agents.core.skills import switches

    model.ready(page=SKILL_MD.replace("description:", "agents: [steve]\ndescription:", 1))
    request = {"tool": "skill_run", "args": {"skill": NAME, "script": "scripts/count.py"}}
    refused = model.ask(**request["args"])                    # asked by friday
    assert refused["reason"] == "unknown_skill" and model.cards == []
    monkeypatch.setattr(switches, "off_reason", lambda skill, channel=None, **_: "everywhere")
    assert model.ask(**request["args"]) == refused            # nor is it told that there is one


def test_a_card_of_the_skills_own_agent_does_not_run_for_another(model):
    model.ready(page=SKILL_MD.replace("description:", "agents: [steve]\ndescription:", 1))
    request = {"tool": "skill_run", "args": {"skill": NAME, "script": "scripts/count.py"}}
    assert asyncio.run(model.server.handle(request, actor="steve"))["reason"] == "approval_required"
    (card,) = model.cards
    card.agent = "friday"
    assert model.accept(card)["reason"] == "unknown_skill"
    card.agent = "steve"
    assert model.accept(card)["status"] == "ok"


def test_a_check_of_a_call_learns_who_asks_and_whether_it_is_of_an_approved_card():
    from agents.core.tool_rpc import checking_a_card, current_tool_actor

    seen = []

    def preflight(args):
        seen.append((current_tool_actor(), checking_a_card()))
        if args.get("bad"):
            raise RuntimeError("no")
        return args

    server = ToolRPCServer(enqueue=lambda *a, **k: 1)
    server.register_tool("do", lambda args: checking_a_card(), gated=True, preflight=preflight)

    async def both():
        await server.handle({"tool": "do", "args": {"bad": 1}}, actor="steve")
        done = await server.execute(SimpleNamespace(id=1, agent="friday", payload={"tool": "do", "args": {}}))
        return done["result"], current_tool_actor(), checking_a_card()

    assert asyncio.run(both()) == (False, "", False)          # nothing of it stays for the next call
    assert seen == [("steve", False), ("friday", True)]


def test_a_request_that_cannot_run_makes_no_card(model, monkeypatch):
    model.install()
    refused = model.ask(skill=NAME, script="scripts/count.py")
    assert refused["reason"] == "not_approved" and "approve" in refused["detail"]
    assert model.ask(skill="nobody", script="scripts/a.py")["reason"] == "unknown_skill"
    assert model.approve().status_code == 200
    needs = model.ask(skill=NAME, script="scripts/count.py")
    assert needs["reason"] == "setup_needed" and "H342_LETTERS_KEY" in needs["detail"]
    model.call("PUT", f"setup/{NAME}/H342_LETTERS_KEY", json={"value": KEY})
    model.place()
    monkeypatch.setattr(credential_scope, "allowed", lambda kind, name: False)       # a guest's turn
    assert model.ask(skill=NAME, script="scripts/count.py")["reason"] == "not_shared"
    assert model.cards == []


def test_the_hub_offers_the_tool_only_while_its_sandbox_can_hold_a_script(monkeypatch, tmp_path):
    from agents.core import settings_db
    from tests.test_h294_declared_in_the_hub import _hub as wired
    from tests.test_h294_declared_in_the_hub import _turn

    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    for carries in (True, False):
        box = SimpleNamespace(is_isolated=lambda: True, carries_context=lambda carries=carries: carries)
        _orch, runtime = wired(sandbox=box)
        offered, _ended = asyncio.run(_turn(runtime, "echo"))
        assert ("skill_run" in offered) is carries


def test_the_code_interpreter_still_gets_no_stored_value(owner):
    """A script the owner approved is not a script the model wrote."""
    from agents.core.code_tools import CodeExecutionTool

    owner.ready()
    tool = CodeExecutionTool(ToolRPCServer(), sandbox=lambda: owner.box, settings=lambda key, default: default,
                             environment_registry=SimpleNamespace(resolve_names=lambda **_: {"H342_LETTERS_KEY"}))
    context, _revision = tool._execution_context(SimpleNamespace(principal="owner", agent="friday", session_id="s"))
    assert KEY not in json.dumps(context, default=str)
    assert web.orch is owner.orch


def test_the_card_shows_each_argument_exactly_in_the_hud_and_in_the_terminal(model, monkeypatch):
    from agents.cli.chat_prompts import script_lines

    hidden = "two  spaces\u202e" + "x" * 900
    model.ready()
    model.ask(skill=NAME, script="scripts/count.py", args=["--all", hidden])
    (card,) = model.cards
    task = {"id": 1, "kind": card.kind, "title": card.title, "payload": card.payload, "risk_tier": 2}
    model.orch.autonomy_queue = SimpleNamespace(get=lambda _id: task)
    preview = model.client.get("/api/autonomy/tasks/1/preview", headers=ADMIN).json()
    fields = [(row["field"], row["value"]) for row in preview["effects"]]
    assert ("argument 1", '"--all"') in fields and ("is given the stored value", '"H342_LETTERS_KEY"') in fields
    assert ("is given the credential file", '"account.json"') in fields
    assert "".join(text for name, text in fields if name.startswith("argument 2")) == json.dumps(hidden)
    assert all(len(text) <= 400 for _name, text in fields)
    terminal = "\n".join(script_lines(task))
    assert json.dumps(hidden) in terminal and "account.json" in terminal and "\u202e" not in terminal
