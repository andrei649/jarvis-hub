"""H305, H540: the model's scripts run after the owner's yes, in one session on another machine or here.

The hub, the model's tool loop, the approval path, the SSH transport and the container's own program are real; the
machine is a stand-in (``tests/h305_remote.py``). A real server and a real Docker daemon are in
``test_h305_real_kernels.py``."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import code_tools, estop, job_toolsets, remote_kernel, settings_db
from agents.core.acp.render import card_tool_call
from agents.core.autonomy import approval_contract
from agents.core.principal import Principal
from agents.core.remote_kernel import Machine, RemoteDockerBackend
from agents.core.sandbox import Sandbox
from agents.core.session_kernels import WORKER_SOURCE, KernelRefused, PipeKernelBackend
from tests.h305_remote import IMAGE, MACHINE, booted_with_stand_ins, call, eventually
from tests.platform_marks import fake_docker_posix

pytestmark = fake_docker_posix


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    with booted_with_stand_ins(tmp_path_factory.mktemp("h305").resolve()) as hub:
        yield hub
        hub.chat = "h305-last"
        hub.on_loop(hub.orch.new_session, hub.chat)
        hub.begin("left = 1")
        assert len(hub.boxes()) == 1
    assert hub.boxes() == []                                                   # the hub ended it when it closed


@pytest.fixture(autouse=True)
def fresh(hub, request):
    """A conversation of its own for each test, and nothing left on the machine after it."""
    hub.chat = f"h305-{abs(hash(request.node.name))}"
    hub.on_loop(hub.orch.new_session, hub.chat)
    for log in ("ssh-log", "docker-log"):
        (hub.ctl / log).unlink(missing_ok=True)
    yield
    estop.disengage()
    for name in ("down", "other-key", "refuse", "keeps"):
        (hub.ctl / name).unlink(missing_ok=True)
    setting(hub, execute_code_target=MACHINE, execute_code_sessions=True)
    os.environ["JARVIS_TERMINAL_SSH_HOSTS"] = json.dumps({MACHINE: hub.row})
    os.environ["JARVIS_TERMINAL_SSH_HOST"] = os.environ["JARVIS_ACTION_KERNEL"] = "1"
    hub.on_loop(hub.orch.session_kernels.shutdown)
    assert hub.boxes() == []


def setting(hub, **values):
    settings_db.put_category("llm", values)
    hub.orch.load_runtime_settings()


def test_a_script_runs_on_the_approved_machine_and_keeps_its_state(hub):
    assert hub.answers(call("x = 41")) == [] and "requires approval" in hub.reply
    (card,) = hub.waiting()
    assert hub.log() == []                                                    # nobody spoke to that machine
    preview = hub.get(f"/api/autonomy/tasks/{card}/preview")
    shown = {row["field"]: row["value"] for row in preview["effects"]}
    assert shown["runs on"] == f"{MACHINE} (me@far.test:22)" and shown["image"] == IMAGE and shown["code"] == "x = 41"
    assert "without another question" in shown["your yes covers"] and "15 minutes" in shown["your yes covers"]
    assert shown["is given"] == "nothing of this computer" and "goes to that machine" in shown["may call"]
    code, out, _err = hub.nerva("approvals", "list")
    assert code == 0 and "│ x = 41" in out and f"{MACHINE} (me@far.test:22)" in out and "without another question" in out

    ran = hub.approve(card)
    assert ran["ok"] is True and ran["machine"] == MACHINE and ran["continuity"] == "new", ran
    cards = len(hub.cards())
    later = hub.run("print(x + 1)")
    assert later["ok"] is True and later["stdout"] == "42\n" and later["continuity"] == "continued", later
    assert len(hub.cards()) == cards and len(hub.boxes()) == 1                # no second question, no second container
    assert hub.orch.sandbox.is_isolated() is False                            # nothing on this computer could have run it

    (row,) = hub.status()
    assert (row["backend"], row["machine"], row["alive"], row["cells_run"]) == ("ssh-docker", MACHINE, True, 2)
    assert hub.get("/sandbox/kernels")["kernel"]["machine"] == MACHINE
    trail = Path(os.environ["JARVIS_HOME"], "environments", "target-audit.jsonl").read_text(encoding="utf-8").splitlines()
    audit = [json.loads(line) for line in trail]
    assert (audit[-1]["target"], audit[-1]["capability"], audit[-1]["correlation_id"]) == (MACHINE, "terminal.exec", "execute_code:jarvis")

    # A new start is a new question, and what was there is gone.
    assert hub.answers(call("print('x' in globals())", reset=True)) == [] and hub.boxes() == []
    fresh = hub.approve(*hub.waiting())
    assert fresh["stdout"] == "False\n" and fresh["state_lost"] is True and fresh["continuity"] == "reset"


def test_every_place_that_can_approve_shows_the_whole_request(hub):
    """The digest of a real image looks like a key to the scanner, and code may hold what ends a quoted block."""
    code = "print('''\n```\nx''')\n" + "y = 1  # a line of it\n" * 500 + "print('LAST')"
    short = hub.ask_code("x = 41\nprint(x)")
    row = {row["field"]: row["value"] for row in hub.get(f"/api/autonomy/tasks/{short}/preview")["effects"]}
    assert row["image"] == IMAGE and IMAGE in hub.nerva("approvals", "list")[1]
    lines, partial = approval_contract.scope_lines(approval_contract.view(hub.orch, str(short)))      # Telegram and /approve
    assert partial is None, lines
    assert "image: python" in lines and any("digest of the image" in line for line in lines)
    hub.client.post(f"/autonomy/tasks/{short}/decision", headers={"X-Admin-Token": "d05-owner"}, json={"action": "reject"})

    long = hub.ask_code(code)
    (card,) = [row for row in hub.get("/autonomy/approvals")["pending"] if row["id"] == long]
    shown = card_tool_call(card)["content"][-1]["content"]["text"]                                     # an editor
    assert code in shown and IMAGE in shown and "without another question" in shown
    assert shown.startswith("````\n") and shown.endswith("\n````")


def test_the_container_is_the_closed_one_and_nothing_of_the_owner_reaches_it(hub):
    hub.begin("import os\nprint(sorted(os.environ))")
    (run,) = [json.loads(line)["run"] for line in hub.log("docker-log") if "run" in json.loads(line)]
    for flags in (["--network", "none"], ["--cap-drop", "ALL"], ["--security-opt", "no-new-privileges"], ["--pids-limit", "64"],
                  ["--memory", "256m"], ["--memory-swap", "256m"], ["--pull", "never"], ["--env", "PYTHONUNBUFFERED=1"]):
        at = run.index(flags[0])
        assert run[at:at + 2] == flags
    assert "--read-only" in run and "-v" not in run and "--privileged" not in run and run.count("--env") == 1
    assert run[-4:-1] == [IMAGE, "python", "-c"]
    crossed = "\n".join(hub.log() + hub.log("docker-log"))
    assert os.environ["H305_CANARY_KEY"] not in crossed and "H305_CANARY_KEY" not in crossed
    assert "the-private-key-stays-here" not in crossed and hub.row["identity_file"] not in crossed
    assert "sorted(os.environ)" not in "\n".join(hub.log())                   # the code is on standard input, not in a command line


def test_a_script_reaches_the_tools_of_its_conversation_and_a_gated_one_still_asks(hub):
    (hub.root / "far.txt").write_text("from the hub\n", encoding="utf-8")
    script = ("from jarvis_tools import file_read, file_write\n"
              "seen = [file_read('far.txt')['result']['content'].strip() for _ in range(3)]\n"
              "print(seen, file_write('new.txt', 'x')['reason'])\n"
              "print(jarvis_tool_call('execute_code', {'code': '1'})['reason'], jarvis_tool_call('execute_code_run', {})['reason'])")
    ran = hub.begin(script)
    assert ran["stdout"] == "['from the hub', 'from the hub', 'from the hub'] approval_required\ntool_not_offered tool_not_offered\n"
    assert ran["tool_calls"] == 6 and not (hub.root / "new.txt").exists()
    (card,) = hub.cards("toolrpc.file_write")[-1:]
    assert card.payload["args"]["path"].endswith("/new.txt") and card.status in ("blocked", "proposed")
    # Saved in a variable, a call works in a later cell of a turn too, and counts anew.
    assert hub.run("print(file_read('far.txt')['ok'])")["tool_calls"] == 1


def test_a_key_is_used_by_token_and_never_goes_there(hub):
    got = []

    class Service(BaseHTTPRequestHandler):
        def do_GET(self):
            got.append(self.headers.get("X-API-Key"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"sunny")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_address[1]}"
    settings_db.put_category("security", {"credential_bindings": [f"H305_CANARY_KEY {address} header=X-API-Key"]})
    hub.orch.load_runtime_settings()
    try:
        fetch = ("import os\ndef fetch():\n    held = os.environ['H305_CANARY_KEY']\n"
                 f"    return held, jarvis_http_request('GET', '{address}/', {{'X-API-Key': held}}, None)\n")
        ran = hub.begin(fetch + "first, answer = fetch()\nprint(answer)")
        assert "sunny" in ran["stdout"], ran
        later = hub.run("again, answer = fetch()\nprint('sunny' in str(answer), again != first)")
        assert later["stdout"] == "True True\n", later                         # a new token for each cell
    finally:
        server.shutdown()
        server.server_close()
        settings_db.put_category("security", {"credential_bindings": []})
        hub.orch.load_runtime_settings()
    assert got == [os.environ["H305_CANARY_KEY"]] * 2
    assert os.environ["H305_CANARY_KEY"] not in "\n".join(hub.log() + hub.log("docker-log"))


def test_output_is_bounded_and_the_rest_is_kept(hub):
    hub.begin()
    ran = hub.run("print('a' * 60000 + 'MIDDLE' + 'z' * 60000)")
    assert ran["ok"] is True and len(ran["stdout"].encode()) < 60_000 and "MIDDLE" not in ran["stdout"]
    assert ran["stdout"].startswith("aaa") and ran["stdout_bytes"] == 120_007
    with open(ran["stdout_file"], encoding="utf-8") as whole:
        assert "MIDDLE" in whole.read()
    many = hub.run("for n in range(600):\n    print(n)")                       # many small writes come in few looks
    assert many["ok"] is True and "599" in many["stdout"]


def refused(hub, code="print(1)", **more) -> dict:
    before = len(hub.cards())
    (answer,) = hub.answers(call(code, **more))
    assert answer["ok"] is False and len(hub.cards()) == before, answer
    return answer


def test_what_cannot_run_there_is_refused_and_never_runs_here(hub):
    os.environ["JARVIS_TERMINAL_SSH_HOST"] = ""
    assert refused(hub)["reason"] in ("target_disabled", "target_missing")
    os.environ["JARVIS_TERMINAL_SSH_HOST"] = "1"
    setting(hub, execute_code_target="nowhere")
    assert refused(hub)["reason"] == "target_missing"
    setting(hub, execute_code_target="isolated-sandbox")
    assert refused(hub)["reason"] == "target_not_ssh"
    setting(hub, execute_code_target=MACHINE, execute_code_sessions=False)
    assert "llm.execute_code_sessions" in refused(hub)["detail"]
    setting(hub, execute_code_sessions=True)
    assert "\\u200b" in refused(hub, "print('a\u200bb')")["detail"]
    canary = os.environ["H305_CANARY_KEY"]
    assert refused(hub, f"print('{canary}')")["reason"] == "raw_credential_refused"
    assert hub.log() == []
    problems = settings_db.validate_category("llm", {"execute_code_target": "me@far.test"})
    assert len(problems) == 1 and "SSH machine" in problems[0]


@pytest.mark.parametrize(("file", "said", "reason", "word"), [
    ("other-key", "", "machine_unreachable", "another host key"),
    ("down", "", "machine_unreachable", "does not answer"),
    ("refuse", "docker: Error response from daemon: No such image: python@sha256:aa", "remote_image_missing", "docker pull " + IMAGE),
    ("refuse", "permission denied while trying to connect to the Docker daemon socket", "remote_docker_refused", "me@far.test:22"),
    ("refuse", "docker: \x1b[31mOCI runtime create failed", "teardown_unconfirmed", "does not confirm"),
])
def test_a_start_that_fails_says_why_and_leaves_nothing(hub, file, said, reason, word):
    card = hub.ask_code("print(1)")
    (hub.ctl / file).write_text(said)
    ran = hub.approve(card)
    assert ran["ok"] is False and ran["reason"] == reason and word in ran["detail"], ran
    (hub.ctl / file).unlink()
    assert hub.boxes() == []
    if reason == "teardown_unconfirmed":
        assert hub.begin("print(2)")["stdout"] == "2\n"                         # a new yes, and it works


def test_one_question_waits_for_a_conversation_and_a_no_runs_nothing(hub):
    card = hub.ask_code("print(1)")
    hub.answers(call("print(2)"))
    assert hub.waiting() == [card]
    assert hub.client.post(f"/autonomy/tasks/{card}/decision", headers={"X-Admin-Token": "d05-owner"},
                           json={"action": "reject"}).status_code == 200
    assert hub.log() == [] and hub.ask_code("print(3)") > card


def test_nobody_else_can_file_or_reuse_the_card(hub):
    forged = {"code": "print(1)", "place": MACHINE, "account": "me@far.test:22", "image": IMAGE, "conversation": hub.chat,
              "given": "nothing of this computer", "covers": "session", "seconds": 30, "idle_seconds": 900}
    offered = {tool["name"] for tool in hub.orch.tool_rpc.tools()}
    assert "execute_code" in offered and "execute_code_run" not in offered
    answer = hub.on_loop(hub.orch.tool_rpc.handle, {"tool": "execute_code_run", "args": forged})
    assert answer["reason"] == "tool_not_allowed"
    # A card that the hub does not remember asking, as after a restart, runs nothing.
    card = hub.ask_code("print(1)")
    task = hub.orch.autonomy_queue.get(card)
    other = SimpleNamespace(id=10 ** 6, agent="jarvis", kind=task.kind, payload=task.payload)
    ran = hub.on_loop(hub.orch.tool_rpc.execute, other)
    assert ran["result"]["reason"] == "conversation_unknown" and "Ask again" in ran["result"]["detail"]
    # Nor does one whose words were changed.
    changed = SimpleNamespace(id=card, agent="jarvis", kind=task.kind,
                              payload={**task.payload, "args": {**task.payload["args"], "place": "this computer"}})
    assert hub.on_loop(hub.orch.tool_rpc.execute, changed)["reason"] == "approval_class_mismatch"
    assert hub.log() == []


def test_a_yes_is_for_the_machine_on_the_card(hub):
    card = hub.ask_code("print(1)")
    os.environ["JARVIS_TERMINAL_SSH_HOSTS"] = json.dumps({MACHINE: {**hub.row, "hostname": "elsewhere.test"}})
    ran = hub.approve(card)
    assert ran["reason"] == "request_changed" and hub.log() == []
    hub.begin("kept = 1")
    os.environ["JARVIS_TERMINAL_SSH_HOSTS"] = json.dumps({MACHINE: hub.row})
    assert hub.answers(call("print(kept)")) == []                              # a session of the other address is not this one's
    assert hub.boxes() == []


def test_a_line_that_is_down_keeps_the_session_and_one_lost_in_a_cell_is_not_called_ended(hub, monkeypatch):
    hub.begin("kept = 7")
    (handle,) = [record.handle for record in hub.orch.session_kernels._records.values()]
    (hub.ctl / "down").touch()
    handle.heard -= 60
    away = refused(hub, "print(kept)")
    assert away["reason"] == "machine_unreachable" and "does not answer" in away["detail"]
    (hub.ctl / "down").unlink()
    assert hub.run("print(kept)")["stdout"] == "7\n"

    monkeypatch.setattr(remote_kernel, "LOOK_SECONDS", 0.2)
    cut = threading.Timer(0.8, (hub.ctl / "down").touch)
    cut.start()
    lost = refused(hub, "import time\ntime.sleep(8)")
    assert lost["reason"] == "teardown_unconfirmed" and "ends by itself 120 seconds" in lost["detail"], lost
    (row,) = hub.status()
    assert row["alive"] is None and row["quarantined"] is True and len(hub.boxes()) == 1
    assert hub.get("/sandbox/kernels")["mode"] == "session"
    assert refused(hub)["reason"] == "teardown_unconfirmed"                    # still not known, so nothing starts beside it
    (hub.ctl / "down").unlink()
    assert hub.answers(call("print(1)")) == [] and hub.boxes() == []           # now it is, and a new session is a new question


def test_a_container_ends_when_the_hub_is_silent_or_nobody_uses_it(hub, monkeypatch):
    monkeypatch.setattr(remote_kernel, "REMOTE_WORKER_SOURCE", remote_kernel.REMOTE_WORKER_SOURCE.replace("+ 120", "+ 2"))
    hub.begin("import threading, time\nthreading.Thread(target=time.sleep, args=(60,)).start()")
    (box,) = hub.boxes()
    pid = int((hub.ctl / "boxes" / box / "pid").read_text())
    eventually(lambda: not alive(pid))                                         # the hub speaks to it every 20 seconds only
    (handle,) = [record.handle for record in hub.orch.session_kernels._records.values()]
    handle.heard -= 60
    assert hub.answers(call("print(1)")) == []                                 # noticed, and a new session needs a new yes
    monkeypatch.undo()

    monkeypatch.setattr(remote_kernel, "BEAT_SECONDS", 0.2)
    assert hub.approve(*hub.waiting())["ok"] is True
    remote = hub.orch.session_kernels._backend.remote
    monkeypatch.setattr(remote, "_idle_ttl", 1.0)
    eventually(lambda: hub.boxes() == [])
    quiet = len(hub.log())
    time.sleep(0.6)
    assert len(hub.log()) == quiet                                             # and nobody goes on asking for it
    card = hub.ask_code("print('back')")
    assert hub.approve(card)["continuity"] == "expired"


def alive(pid: int) -> bool:
    from tests.test_h588_remote_terminal_job import alive as living

    return living(pid)


def test_the_stop_switch_a_time_limit_and_a_cancel_end_it_there(hub, monkeypatch):
    hub.begin()
    (handle,) = [record.handle for record in hub.orch.session_kernels._records.values()]
    handle.cell_seconds = 1.0
    late = refused(hub, "import time\ntime.sleep(30)")
    assert late["reason"] == "timed_out" and late["state_lost"] is True and hub.boxes() == []

    hub.begin()
    stop = threading.Timer(0.8, estop.engage, args=("test",))
    stop.start()
    refused(hub, "import time\ntime.sleep(20)")
    assert hub.boxes() == []
    estop.disengage()

    hub.begin()
    async def cancelled():
        kernels = hub.orch.session_kernels
        (record,) = kernels._records.values()
        cell = asyncio.create_task(kernels._cell(record.key, record, "import time\ntime.sleep(20)"))
        await asyncio.sleep(0.6)
        cell.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cell
    hub.on_loop(cancelled)
    assert hub.boxes() == []


def test_a_session_that_no_card_opened_does_not_take_code_that_needs_one(hub):
    """As when the kernel granted code in one mode and asks for it in the next."""
    hub.begin("kept = 1")
    (record,) = hub.orch.session_kernels._records.values()
    record.owner_yes = False
    assert hub.answers(call("print(kept)")) == [] and len(hub.waiting()) == 1
    assert hub.approve(*hub.waiting())["stdout"] == "1\n" and hub.run("print(kept)")["stdout"] == "1\n"

    # A job that may use code may ask with the card, and one that may not has neither.
    for tools, may in ((["execute_code"], True), (["echo"], False)):
        with job_toolsets.toolset_scope(frozenset(tools), still=frozenset(tools).__contains__):
            assert [job_toolsets.allows("execute_code_run"), job_toolsets.still_allows("execute_code_run")] == [may, may]


def test_a_guest_and_an_agent_without_the_machine_are_refused(hub):
    remote = hub.orch.tool_rpc._tools["execute_code_run"]["handler"].__self__
    with pytest.raises(ValueError, match="owner_only"):
        remote.admit(SimpleNamespace(principal="guest"), "1")
    with pytest.raises(ValueError, match="agent_not_allowed"):
        remote.machine("friday")


@pytest.mark.parametrize(("sessions", "switch"), [(True, "1"), (False, "1"), (True, "0"), (False, "0")])
def test_code_on_this_computer_asks_the_owner_too_and_then_runs(hub, monkeypatch, sessions, switch):
    """The interpreter is a plain one here, not a container; the question and what follows the yes are the hub's own."""
    class Plain(PipeKernelBackend):
        async def probe(self, handle):
            return self.alive(handle)

    box = Sandbox(allow_subprocess=True, work_dir=str(hub.ctl), timeout=20)
    box._has_docker = box._has_wasmtime = False
    box.is_isolated = lambda: True
    box.carries_context = lambda: True
    monkeypatch.setattr(hub.orch, "sandbox", box)
    os.environ["JARVIS_ACTION_KERNEL"] = switch                                # off is what Nerva comes with
    monkeypatch.setattr(hub.orch.session_kernels._backend, "local", Plain(
        lambda key, token, rpc_dir="": [sys.executable, "-c", WORKER_SOURCE], name="plain"))
    setting(hub, execute_code_target="", execute_code_sessions=sessions)
    card = hub.ask_code("x = 41\nprint(x)")
    shown = {row["field"]: row["value"] for row in hub.get(f"/api/autonomy/tasks/{card}/preview")["effects"]}
    assert shown["runs on"] == "this computer" and (shown["your yes covers"] == "this code, once") is not sessions
    ran = hub.approve(card)
    assert ran["ok"] is True and ran["stdout"] == "41\n", ran
    inside = "print(jarvis_tool_call('file_write', {'path': 'new.txt', 'content': 'x'})['reason'])"      # its card is its own
    asked = hub.run(inside) if sessions else hub.approve(hub.ask_code(inside))
    assert asked["stdout"] == "approval_required\n", asked
    if sessions:
        assert hub.run("print(x + 1)")["stdout"] == "42\n" and "machine" not in hub.status()[0]
    else:
        monkeypatch.setattr(box, "active_backend", lambda: "wasm")
        assert hub.answers(call("print(1)")) == [] and len(hub.waiting()) == 1     # each script is a question of its own
        waits = hub.orch.autonomy_queue.get(*hub.waiting())
        assert "WebAssembly" in waits.payload["args"]["image"]                     # no image is named that is not used
    assert hub.log() == []

    # A call that approved code sets off somewhere else has no yes of its own.
    async def inside():
        principal = Principal(channel="web", sender="owner", admin=True)
        monkeypatch.setattr(tool, "_principal", lambda: principal)
        monkeypatch.setattr(tool, "_session_id", lambda: "another chat")
        with code_tools._owner_asked():
            return await hub.orch.tool_rpc.handle({"tool": "execute_code", "args": {"code": "print(1)"}})
    tool = hub.orch.tool_rpc._tools["execute_code"]["handler"].__self__
    assert hub.on_loop(inside)["reason"] == "approval_required"


@pytest.mark.parametrize("answer", [
    b"", b"hello\n", b"\nnerva-step {}\n", b"\nnerva-step []\n", b'\nnerva-step {"size": 5, "calls": []}\nabc',
    b'\nnerva-step {"size": 0, "calls": [["../../x", "{}"]]}\n', b'\nnerva-step {"size": 0, "calls": [[-1, "{}"]]}\n',
    b'\nnerva-step {"size": 0, "calls": [[true, "{}"]]}\n', b'\nnerva-step {"size": 0, "calls": [[1, 5]]}\n',
    b'\nnerva-step {"size": 0, "calls": ' + json.dumps([[1, "{}"]] * 33).encode() + b"}\n"])
def test_an_answer_out_of_form_ends_the_session(answer):
    async def exchange(*_a, **_k):
        return {"exit_code": 0, "stdout": answer, "stderr": b""}

    machine = Machine("m", "a", "b", SimpleNamespace(exchange=exchange, connect_timeout=1))
    backend = RemoteDockerBackend(IMAGE, idle_ttl_seconds=60, cell_timeout_seconds=5)
    with pytest.raises(KernelRefused, match="crashed"):
        asyncio.run(backend.step(SimpleNamespace(machine=machine, name="n", heard=0.0)))
