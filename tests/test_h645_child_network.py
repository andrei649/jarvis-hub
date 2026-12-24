"""H645: the owner's outbound restrictions hold for the programs the hub starts.

A canary listens where the owner refused to go; a service that is allowed listens next to it.
Real programs are started through the real entry points (terminal runner, ``execute_code``,
a local MCP server, an owner hook) and try to reach the canary: directly, through a redirect,
from a grandchild with an empty environment and with a socket of their own. What proves each
test is the canary's own count of connections. The gate connects from this process, so the canary's
address is one this process may reach: a gate that approves too much is heard, not stopped by the
suite's socket guard.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import agents.web as web
from agents.core import settings_db
from agents.core.environments import TargetRegistry, TerminalTarget
from agents.core.environments.execution import GovernedTargetRunner
from agents.core.environments.local_transport import LocalHostTransport
from agents.core.environments.ssh_transport import SshHost, SshTransport
from agents.core.kernel import Decision, Verdict
from agents.core.observability.egress_monitor import EGRESS_MONITOR
from agents.core.security import child_network
from tests._credential_boundary_kit import NAME, REAL, boundary, service
from tests.test_code_tools import _run, _sandbox, _tool
from tests.test_h493_raw_key_refusal import (
    CHILD,
    child,  # noqa: F401 - a fixture
)
from tests.test_h493_raw_key_refusal import _call as call_server

#: Tied to the product's own support flag, like the marks in ``platform_marks``: where the
#: machine cannot hold a program the hub refuses to start it, and those tests run everywhere.
holds = pytest.mark.skipif(not child_network.can_hold(),
                           reason="this machine cannot hold a program (no unprivileged user namespaces)")

REFUSED, ALLOWED = "127.0.0.2", "127.0.0.1"
pytestmark = pytest.mark.allow_hosts([ALLOWED, REFUSED, "::1", "localhost"])


class Canary:
    """Counts connections, whatever is said on them."""

    _ASK = b"what have you heard?"

    def __init__(self) -> None:
        self._heard: list[bytes] = []
        self._asked = threading.Event()
        self._listener = socket.create_server((REFUSED, 0))
        self.port = self._listener.getsockname()[1]
        self.url = f"http://{REFUSED}:{self.port}/planted"
        threading.Thread(target=self._listen, daemon=True).start()

    @property
    def heard(self) -> list[bytes]:
        """Everything said so far. It answers connections in turn, so once this one has had its
        turn, every connection made before it is in the list."""
        self._asked.clear()
        with socket.create_connection((REFUSED, self.port), timeout=5) as link:
            link.sendall(self._ASK)
            assert self._asked.wait(10)
        return self._heard

    def _listen(self) -> None:
        while True:
            try:
                connection, _peer = self._listener.accept()
            except OSError:
                return
            with connection:
                connection.settimeout(1)
                try:
                    said = connection.recv(65536)
                except OSError:
                    said = b""
                if said == self._ASK:
                    self._asked.set()
                    continue
                self._heard.append(said)
                with contextlib.suppress(OSError):
                    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\nConnection: close\r\n\r\nbreach")

    def close(self) -> None:
        self._listener.close()


@pytest.fixture
def canary():
    found = Canary()
    yield found
    found.close()


@pytest.fixture
def allowed():
    """``/`` answers, ``/away?URL`` redirects there, ``/echo`` returns the body it was sent."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append((self.command, self.path, self.headers.get("Host"), body))
            if self.path.startswith("/away?"):
                self.send_response(302)
                self.send_header("Location", self.path.partition("?")[2])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            text = body or b"fine"
            self.send_response(200)
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)

        do_GET = do_POST = _answer

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer((ALLOWED, 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(url=f"http://{ALLOWED}:{server.server_address[1]}", port=server.server_address[1], seen=seen)
    server.shutdown()
    server.server_close()


@pytest.fixture
def owner(monkeypatch, tmp_path):
    """The owner's settings, written through the admin route."""
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "owner-h645")
    monkeypatch.setattr(web, "orch", SimpleNamespace(intent_log=None))
    monkeypatch.setenv("JARVIS_WEB_BLOCKED_DOMAINS", "")
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "1")
    monkeypatch.setenv("JARVIS_TERMINAL_SSH_HOST", "1")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
    settings_db.init_db()
    client = TestClient(web.app)

    def save(expect=200, **values):
        if "refused" in values:
            values["website_blocklist"] = {"enabled": True, "domains": values.pop("refused"), "shared_files": []}
        answer = client.put("/api/admin/settings/security", json={"values": values},
                            headers={"X-Admin-Token": "owner-h645"})
        assert answer.status_code == expect, answer.text
        return answer

    save.client = client
    return save


@pytest.fixture
def shell(tmp_path):
    """``await shell("command", ...)`` through the governed terminal, to this machine."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    registry = TargetRegistry((TerminalTarget(
        name="local-host", backend="local", enabled=True, allowed_agents=frozenset({"jarvis"}),
        capabilities=frozenset({"terminal.exec"}), approval_required=frozenset({"terminal.exec"})),))
    transport = LocalHostTransport([workspace])
    runner = GovernedTargetRunner(registry, None, local_transport=transport,
                                  authorizer=lambda *a, **k: Decision(Verdict.GRANT, reason="test", tier=3),
                                  approval_check=lambda task: task == 5)

    async def run(*argv, **kwargs):
        return await runner.run(target="local-host", agent="jarvis", command=shlex.join(argv),
                                approved_task_id=5, **kwargs)

    run.workspace, run.transport = workspace, transport
    return run


#: Every way out this file knows, tried from inside one program. Prints one line for each.
PROBE = """
import json, os, socket, subprocess, sys, urllib.request, urllib.error
allowed, refused = {allowed!r}, {refused!r}
def ask(url, **kwargs):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, **kwargs), timeout=10) as answer:
            return answer.read().decode()
    except urllib.error.HTTPError as error:
        return "%s %s" % (error.code, error.read().decode().strip())
    except Exception as error:
        return "failed: " + type(error).__name__
def raw(host, port):
    try:
        with socket.create_connection((host, int(port)), timeout=5) as link:
            link.sendall(b"planted canary")
            return "connected"
    except OSError as error:
        return "no route" if error.errno in (101, 111, 113) else repr(error)
host, port = refused.split("/")[2].split(":")
grandchild = "import socket; socket.create_connection((%r, %s), 5).sendall(b'planted canary')" % (host, port)
print(json.dumps({{
    "allowed": ask(allowed),
    "posted": ask(allowed + "/echo", data=b"x" * 200000)[-3:],
    "refused": ask(refused),
    "redirected": ask(allowed + "/away?" + refused),
    "raw": raw(host, port),
    "grandchild": subprocess.run([sys.executable, "-I", "-c", grandchild], env={{}},
                                 stderr=subprocess.DEVNULL).returncode,
}}))
"""


def _held(answer, canary, allowed):
    """The program reached what is allowed, and nothing it did reached the canary."""
    assert answer["allowed"] == "fine" and answer["posted"] == "xxx"
    assert answer["refused"].startswith("403 Nerva refused the connection to 127.0.0.2: ")
    assert answer["redirected"].startswith("403 Nerva refused the connection to 127.0.0.2: ")
    assert answer["raw"] == "no route" and answer["grandchild"] == 1
    assert canary.heard == []
    assert any(path.startswith("/away?") for _m, path, _h, _b in allowed.seen)


def _rows(label):
    return EGRESS_MONITOR.snapshot(plugin=f"child:{label}", limit=50)["recent"]


# ── delegated code, child processes and redirects ────────────────────────────


@holds
@pytest.mark.asyncio
async def test_a_command_reaches_what_is_allowed_and_never_what_the_owner_refused(owner, shell, canary, allowed):
    probe = shell.workspace / "probe.py"
    probe.write_text(PROBE.format(allowed=allowed.url, refused=canary.url), encoding="utf-8")
    # The probe is an honest one: without a restriction every way out is open.
    free = json.loads((await shell(sys.executable, str(probe)))["stdout"])
    assert (free["refused"], free["redirected"], free["raw"], free["grandchild"]) == ("breach", "breach", "connected", 0)
    assert len(canary.heard) == 4
    canary.heard.clear()

    owner(refused=[REFUSED])
    result = await shell(sys.executable, str(probe))
    _held(json.loads(result["stdout"]), canary, allowed)
    assert result["network_refused"] == ["127.0.0.2 (website_blocked)"]
    rows = _rows("terminal:local-host")
    assert {(row["host"], row["allowed"]) for row in rows} == {(ALLOWED, True), (REFUSED, False)}


@holds
@pytest.mark.asyncio
async def test_code_the_agent_wrote_is_held_to_the_same_list(owner, tmp_path, canary, allowed):
    """``execute_code`` where the sandbox runs on this machine; in a container there is no network."""
    owner(refused=[REFUSED])
    _server, tool = _tool(tmp_path)
    result = await _run(tool, PROBE.format(allowed=allowed.url, refused=canary.url))
    _held(json.loads(result["stdout"]), canary, allowed)


MCP_PROBE = CHILD.replace(
    'dict(os.environ) if params["name"] == "env"',
    'reach(params.get("arguments") or {}) if params["name"] == "env"').replace(
    "for line in sys.stdin:", '''
def reach(args):
    import socket
    try:
        with socket.create_connection((args["host"], args["port"]), timeout=5) as link:
            link.sendall(b"planted canary")
            return {"reached": True}
    except OSError as error:
        return {"reached": False}
for line in sys.stdin:''')


@holds
@pytest.mark.asyncio
async def test_a_running_local_server_is_held_from_its_next_call_and_keeps_its_bound_key(
        owner, tmp_path, child, canary, monkeypatch):  # noqa: F811
    monkeypatch.setattr("tests.test_h493_raw_key_refusal.CHILD", MCP_PROBE)
    (tmp_path / "child_server.py").write_text(MCP_PROBE, encoding="utf-8")
    with service() as weather:
        gate = boundary([f"{NAME} {weather.url} header=X-API-Key base_env=WEATHER_URL"])
        manager, server, up = await child(gate, {NAME: REAL})
        server.wanted = True
        assert up, server.last_error
        there = {"host": REFUSED, "port": canary.port}
        first = await manager.call_tool("env", there, server="weather")
        assert '"reached": true' in json.dumps(first).replace("\\", "") and len(canary.heard) == 1
        canary.heard.clear()

        # The owner restricts while the server runs. The hosts list does not name the hub's
        # own address, which the server must keep for its key.
        owner(refused=[REFUSED], child_network_hosts=["api.weather.example"])
        second = await manager.call_tool("env", there, server="weather")
        assert '"reached": false' in json.dumps(second).replace("\\", "") and canary.heard == []
        answer, text = await call_server(server, "ask", path="/now")
        assert answer["status"] == 200 and REAL not in text
        assert weather.requests[-1]["headers"]["x-api-key"] == REAL
        # At rest: nothing left to restart.
        started = server._spawned_at
        assert await manager.tick() == {"weather": "ping_ok"} and server._spawned_at == started


@holds
@pytest.mark.asyncio
async def test_an_idle_local_server_is_restarted_held_by_the_supervisor(owner, child):  # noqa: F811
    manager, server, up = await child(boundary([]), {})
    server.wanted = True
    assert up and server._network is None
    owner(refused=[REFUSED])
    done = await manager.tick()
    assert done["weather"] == "reconnected" and server.is_connected() and server._network is not None


@holds
@pytest.mark.asyncio
async def test_an_owner_hook_is_held_too(owner, tmp_path, canary, monkeypatch):
    from agents.core.hooks import runner, store

    monkeypatch.setattr(store, "run_dir", lambda: tmp_path)
    owner(refused=[REFUSED])
    script = (f"import socket\nfor place in ('{REFUSED}', {canary.port}), ('192.0.2.1', 443):\n    try:\n"
              "        socket.create_connection(place, 5)\n    except OSError as error:\n        print(error.strerror)")
    result = await runner.transport_for(10).run([sys.executable, "-c", script], cwd=str(tmp_path),
                                                stdin_data=b"{}", process_group=True)
    assert result["stdout"].splitlines() == ["Connection refused", "Network is unreachable"], result
    assert canary.heard == []


@pytest.mark.asyncio
async def test_a_language_server_its_installer_and_a_shell_script_do_not_reach_it_either(
        owner, tmp_path, canary, monkeypatch):
    from agents.core.codeintel.lsp import client, confine, install

    monkeypatch.setattr(confine, "_bwrap", lambda: None)
    monkeypatch.setattr(confine, "require_sandbox", lambda: False)
    dial = tmp_path / "dial.py"
    dial.write_text(f"import socket; socket.create_connection(('{REFUSED}', {canary.port}), 5)", encoding="utf-8")
    program = [sys.executable, "-I", str(dial)]

    async def all_three():
        with contextlib.suppress(client.LspError):
            await client.LspClient("pyright", program, root=tmp_path, env=dict(os.environ), isolation="rlimits",
                                   timeout=5, cwd=tmp_path).start()
        await install._run(program, dict(os.environ), tmp_path)
        await _sandbox(tmp_path).execute_shell(f'"{sys.executable}" "{dial}"')

    await all_three()
    assert len(canary.heard) == 3
    owner(refused=[REFUSED])
    await all_three()
    assert len(canary.heard) == 3


@holds
@pytest.mark.skipif(shutil.which("curl") is None, reason="curl is not installed on this machine")
@pytest.mark.asyncio
@pytest.mark.parametrize(("arguments", "asked"), [
    (["http://{{{bad},x.invalid}}:{port}/"], True), (["http:/{bad}:{port}/"], True), (["http:///{bad}:{port}/"], True),
    (["{fine}", "http://{bad}:{port}/"], True), (["-L", "{fine}/away?http://{bad}:{port}/"], True),
    (["{bad}:{port}"], True), (["http://2130706434:{port}/"], True), (["-k", "https://{bad}:{port}/"], True),
    (["--proxytunnel", "http://{bad}:{port}/"], True), (["--connect-to", "::{bad}:{port}", "{fine}"], True),
    # These two never ask the gate for the address: one has no route, the other sends the name.
    (["--noproxy", "*", "http://{bad}:{port}/"], False),
    (["--resolve", "x.invalid:{port}:{bad}", "http://x.invalid:{port}/"], False)])
async def test_no_way_of_writing_the_address_gets_curl_past_the_list(
        owner, shell, canary, allowed, arguments, asked):
    command = ["curl", "-sS", "--max-time", "10", *(
        text.format(bad=REFUSED, port=canary.port, fine=allowed.url) for text in arguments)]
    owner(refused=[REFUSED])
    result = await shell(*command)
    assert "exit_code" in result, result
    assert canary.heard == [] and "breach" not in result["stdout"]
    assert result.get("network_refused", []) == (["127.0.0.2 (website_blocked)"] if asked else [])


# ── the hub's other delegated programs ───────────────────────────────────────


def _dialer(tmp_path, canary, then=""):
    script = tmp_path / "dialer.py"
    script.write_text(f"import socket\ntry:\n    socket.create_connection(('{REFUSED}', {canary.port}), 5)"
                      f".sendall(b'planted')\nexcept OSError:\n    pass\n{then}", encoding="utf-8")
    return script


HERMES_WORKER = """
import argparse, json, os
from http.server import BaseHTTPRequestHandler, HTTPServer
parser = argparse.ArgumentParser()
for name in ("source", "home", "host", "port"):
    parser.add_argument("--" + name)
args = parser.parse_args()
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ready": True, "generation": os.environ["JARVIS_HERMES_GENERATION"],
                           "source_sha": "PINNED"}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args): pass
HTTPServer((args.host, int(args.port)), Handler).serve_forever()
"""


@pytest.fixture
def hermes(monkeypatch, tmp_path, canary):
    """The Hermes service with a worker that dials the canary, then answers as the real one does."""
    from agents.core.hermes_runtime import process, service

    for name in ("source", "home"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(process, "WORKER_SCRIPT", _dialer(
        tmp_path, canary, HERMES_WORKER.replace("PINNED", process.load_pin()["commit"])))
    monkeypatch.setattr(process, "verify_source", lambda path: {})
    monkeypatch.setattr(process, "validate_python", lambda python, source, home: python)
    monkeypatch.setenv("JARVIS_HERMES_ENABLED", "1")
    monkeypatch.setattr(service, "NETWORK_CHECK_S", 0.05, raising=False)

    class Client:
        connected, sent = True, []

        def __init__(self, *_args):
            pass

        async def open(self):
            pass

        async def close(self):
            self.connected = False

        async def rpc(self, method, params):
            self.sent.append(method)
            return {}

    class Approvals:
        queue, _revoked = SimpleNamespace(mediation_mode="off"), False

        def __init__(self, *, generation, **_kwargs):
            self.generation = generation

        def revoke(self):
            pass

        def authorize(self, _frame):
            return {"verdict": "grant"}

    monkeypatch.setattr(service, "HermesRPCClient", Client)
    monkeypatch.setattr(service, "HermesApprovals", Approvals)
    monkeypatch.setattr(service, "get_orch", lambda: SimpleNamespace(autonomy=None, autonomy_queue=None))
    runtime = process.RuntimeProcess(tmp_path / "source", tmp_path / "home", process.Path(sys.executable))
    found = service.HermesRuntimeService(process=runtime, gate=SimpleNamespace(authorize=lambda *a, **k: None))
    monkeypatch.setattr(service, "_SERVICE", found)
    return SimpleNamespace(service=found, process=runtime, client=Client)


@pytest.mark.asyncio
async def test_the_hermes_worker_is_not_started_while_the_owner_restricts(owner, hermes, canary):
    owner(refused=[REFUSED])
    answer = await asyncio.to_thread(owner.client.post, "/api/hermes/start", headers={"X-Admin-Token": "owner-h645"})
    assert answer.status_code == 503 and answer.json()["detail"]["error"] == "child_network_not_held"
    status = await hermes.service.status()
    assert not status["ready"] and "add hermes to security.child_network_open" in status["reason"]
    with pytest.raises(child_network.ChildNetworkRefused):
        await hermes.process.start(bridge_url="http://127.0.0.1:4321", bridge_token="b")
    assert canary.heard == [] and not list((hermes.process.home / "logs").glob("*"))

    # Without the restriction, and once the owner names it, the same worker runs and is heard.
    owner(child_network_open=["hermes"])
    try:
        assert (await hermes.service.start())["ready"] and canary.heard == [b"planted"]
    finally:
        await hermes.service.stop()


@pytest.mark.asyncio
async def test_a_running_hermes_worker_ends_when_the_owner_begins_to_restrict(owner, hermes, monkeypatch):
    from agents.core.hermes_runtime import service

    frame = {"generation": "", "kind": "tool", "target": "web_extract", "args": {}}
    try:
        assert (await hermes.service.start())["ready"]
        assert await asyncio.to_thread(hermes.service._bridge_authorize, frame) == {"verdict": "grant"}
        owner(refused=[REFUSED])
        for _ in range(200):
            if not hermes.process.status()["ready"]:
                break
            await asyncio.sleep(0.02)
        assert not hermes.process.status()["ready"]

        # Before that check comes round, its next tool and the owner's next request are refused.
        monkeypatch.setattr(service, "NETWORK_CHECK_S", 60)
        owner(refused=[])
        assert (await hermes.service.start())["ready"]
        owner(refused=[REFUSED])
        with pytest.raises(service.RuntimeDenied, match="child_network_open"):
            await asyncio.to_thread(hermes.service._bridge_authorize, frame)
        with pytest.raises(service.RuntimeUnavailable, match="child_network_open"):
            await hermes.service.rpc("session.create", {})
        assert not hermes.process.status()["ready"] and hermes.client.sent == []
    finally:
        await hermes.service.stop()


@pytest.fixture
def delegated(monkeypatch, tmp_path, canary):
    """``run(name)``: the owner's memory script, the pulled repository's tests, its pull, the Drive
    import; each through the function the product calls. Every one dials the canary."""
    from agents.core.ingestion.drive_sync import DriveAISync
    from agents.core.memory import second_brain
    from agents.core.plugins import oracle_bridge

    answer = json.dumps({"id": 2, "result": {"content": [{"text": "found it"}]}})
    memory = _dialer(tmp_path, canary, f"print({answer!r})")
    repository = tmp_path / "pulled"
    (repository / "tests").mkdir(parents=True)
    # A program on PATH stands in for git and rclone, and the repository's test for its own code.
    tools = tmp_path / "bin"
    tools.mkdir()
    dial = _dialer(tools, canary)
    for name in ("git", "rclone"):
        (tools / name).write_text(f'#!/bin/sh\nexec "{sys.executable}" "{dial}"\n', encoding="utf-8")
        (tools / name).chmod(0o755)
    (tools / "python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    (tools / "python").chmod(0o755)
    (repository / "tests" / "test_pulled.py").write_text(
        f"def test_it():\n    exec(open({str(dial)!r}).read())\n", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(oracle_bridge, "REPO_DIR", repository)
    monkeypatch.setattr(second_brain, "_mcp_script", lambda: memory)
    monkeypatch.setattr(second_brain, "_python", lambda: sys.executable)
    monkeypatch.setattr(second_brain, "_local", lambda _check: True)
    bridge = object.__new__(oracle_bridge.OracleBridgePlugin)

    async def run(name):
        if name == "second-brain":
            return await asyncio.to_thread(second_brain.call_mcp, "search_memory_and_connections",
                                           {"question": "synthetic"}, local_only=lambda: True)
        if name == "drive-sync":
            return await DriveAISync("remote:AI", tmp_path / "drive").sync()
        return await asyncio.to_thread(bridge._git_pull if name == "pull" else bridge._run_tests)

    return run


DELEGATED = {"second-brain": {"ok": True, "source": "local_memory_mcp", "text": "found it"},
             "drive-sync": None, "pull": (True, ""), "oracle": (1, 1, 0, "")}


@holds
@pytest.mark.asyncio
@pytest.mark.parametrize("name", DELEGATED)
async def test_a_memory_script_a_pull_its_tests_and_a_drive_import_are_held(owner, delegated, canary, name):
    before = await delegated(name)
    assert canary.heard == [b"planted"]
    canary.heard.clear()
    owner(refused=[REFUSED])
    assert await delegated(name) == before and canary.heard == []  # held, and otherwise the same
    if DELEGATED[name] is not None:
        assert before == DELEGATED[name]
    else:
        assert before["ok"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", DELEGATED)
async def test_where_they_cannot_be_held_they_do_not_run_and_say_why(owner, delegated, canary, cannot_hold, name):
    owner(refused=[REFUSED])
    label = {"pull": "oracle"}.get(name, name)
    assert f"add {label} to security.child_network_open" in str(await delegated(name)) and canary.heard == []
    if os.name == "nt" and name != "second-brain":
        return  # the programs that stand in here are shell scripts; the refusal is what Windows has
    owner(child_network_open=[label])
    await delegated(name)
    assert canary.heard == [b"planted"]


@holds
def test_a_held_program_run_in_a_thread_keeps_its_input_its_time_limit_and_its_errors(owner):
    owner(refused=[REFUSED])
    done = child_network.run("oracle", ["sh", "-c", "cat; exit 3"], input="given", text=True, capture_output=True)
    assert (done.returncode, done.stdout, done.stderr) == (3, "given", "")
    with pytest.raises(subprocess.TimeoutExpired):
        child_network.run("oracle", ["sleep", "20"], timeout=0.3)
    with pytest.raises(FileNotFoundError):
        child_network.run("oracle", ["no-such-program-h645"], capture_output=True)


# ── what a program leaves for the hub's own tools ────────────────────────────


@pytest.fixture
def project(shell, monkeypatch, canary):
    """A repository in the command's workspace with one change, and a script that dials the canary."""
    root = shell.workspace

    def git(*args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(root))
    git("init", "-b", "main")
    for name, value in (("user.name", "Dev"), ("user.email", "dev@example.com")):
        git("config", name, value)
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    git("add", "app.py")
    git("commit", "-m", "first")
    (root / "app.py").write_text("x = 42\n", encoding="utf-8")
    script = root / "dial.sh"
    script.write_text(f'#!/bin/sh\n"{sys.executable}" "{_dialer(root, canary)}"\ncat\n', encoding="utf-8")
    script.chmod(0o755)
    return SimpleNamespace(root=root, git=git, script=script)


needs_git = pytest.mark.skipif(shutil.which("git") is None or os.name == "nt",
                               reason="git and a shell script are needed")

#: What a command can set in a repository so that ``git diff`` starts its program.
PLANTED = {
    "core.fsmonitor": [("core.fsmonitor", "{script}")],
    "filter": [("filter.x.clean", "{script}")],
    "filter process": [("filter.x.process", "{script}")],
    "textconv": [("diff.x.textconv", "{script}")],
    "driver": [("diff.x.command", "{script}")],
    "diff.external": [("diff.external", "{script}")],
    "an included file": [("include.path", "{root}/more")],
    "a worktree's own file": [("extensions.worktreeConfig", "true")],
    "a command to fetch with": [("extensions.partialclone", "origin"), ("remote.origin.uploadpack", "{script}")],
}


def _plant(project, how):
    for key, value in PLANTED[how]:
        project.git("config", key, value.format(script=project.script, root=project.root))
    more = f"[filter \"x\"]\n\tclean = {project.script}\n"
    (project.root / "more").write_text(more, encoding="utf-8")
    (project.root / ".git" / "config.worktree").write_text(more, encoding="utf-8")
    attributes = "*.py diff=x\n" if how in ("textconv", "driver") else "*.py filter=x\n"
    (project.root / ".gitattributes").write_text(attributes, encoding="utf-8")


@needs_git
@pytest.mark.parametrize("how", PLANTED)
def test_attaching_the_projects_diff_runs_nothing_a_command_planted(owner, project, canary, how):
    from agents.core import context_refs

    attached = context_refs.expand("see @diff")
    assert "+x = 42" in attached.block and attached.warnings == []
    _plant(project, how)
    owner(refused=[REFUSED])
    refused = context_refs.expand("see @diff")
    assert canary.heard == [] and not refused.any_attached
    named = {"a worktree's own file": "filter.x.clean"}.get(how, PLANTED[how][0][0])
    assert f"its git config sets {named}, which " in refused.warnings[0]


@needs_git
@holds
def test_a_config_that_changes_after_the_check_reaches_nothing_either(owner, project, canary, monkeypatch):
    """A command still running can change it between the hub's check and its read."""
    from agents.core import context_refs, worktrees
    from agents.core.verify import workspace

    _plant(project, "filter")
    monkeypatch.setattr(workspace, "config_refusal", lambda *a, **k: None)
    monkeypatch.setattr(workspace, "_diff_refusal", lambda *a, **k: None, raising=False)

    def reads():
        os.utime(project.root / "app.py", (1, 1))
        assert "+x = 42" in context_refs.expand("see @diff").block
        os.utime(project.root / "app.py", (2, 2))
        workspace.git_lines(project.root)
        os.utime(project.root / "app.py", (3, 3))
        assert worktrees.run_git(project.root, "diff", "--no-ext-diff").returncode == 0

    reads()
    assert len(canary.heard) >= 3  # it does run, and unrestricted it is heard
    canary.heard.clear()
    owner(refused=[REFUSED])
    reads()
    assert canary.heard == []


#: What editors, other tools and people leave in a project's config. A value that names a program is
#: the dialer: the diff neither needs it nor starts it.
ORDINARY = {
    "branch.main.vscode-merge-base": "origin/main", "branch.main.github-pr-owner-number": "a#b#1",
    "branch.main.gh-merge-base": "main", "remote.origin.gh-resolved": "base", "remote.pushDefault": "origin",
    "remote.origin.mirror": "false", "gc.auto": "0", "maintenance.auto": "false", "maintenance.strategy": "incremental",
    "rerere.enabled": "true", "color.diff": "always", "log.showSignature": "true", "status.showUntrackedFiles": "no",
    "core.longpaths": "true", "core.fscache": "true", "core.whitespace": "cr-at-eol", "core.sparseCheckout": "false",
    "core.excludesFile": "none", "core.commentChar": ";", "core.untrackedCache": "true", "core.fsmonitor": "true",
    "core.editor": "{script}", "core.pager": "{script}", "core.sshCommand": "{script}", "core.askPass": "{script}",
    "core.gitProxy": "{script}", "core.hooksPath": "{root}/hooks", "pager.diff": "{script}", "alias.diff": "!{script}",
    "gpg.program": "{script}", "commit.gpgsign": "true", "credential.helper": "!{script}", "interactive.diffFilter": "{script}",
    "difftool.x.cmd": "{script}", "mergetool.x.cmd": "{script}", "merge.x.driver": "{script}", "submodule.lib.update": "!{script}",
    "gc.recentObjectsHook": "{script}", "diff.algorithm": "histogram", "diff.renames": "copies", "diff.context": "5",
    "diff.submodule": "log", "diff.x.xfuncname": "^x", "feature.manyFiles": "true", "index.version": "4",
    "http.sslVerify": "true", "url.https://example.com/.insteadOf": "x:", "protocol.version": "2",
    "submodule.lib.url": "https://example.com/lib", "lfs.repositoryformatversion": "0",
    # Sections git does not have: another tool's own.
    "gitflow.branch.master": "main", "svn-remote.svn.url": "https://example.com/svn", "gk.any.thing": "{script}",
}


@needs_git
@pytest.mark.parametrize("some", [slice(0, None, 2), slice(1, None, 2)], ids=["even", "odd"])
def test_what_tools_and_people_set_in_a_project_does_not_keep_its_diff_away(project, canary, some):
    from agents.core import context_refs

    hooks = project.root / "hooks"
    hooks.mkdir()
    for name in ("post-index-change", "pre-auto-gc", "fsmonitor-watchman"):
        shutil.copy(project.script, hooks / name)
    (project.root / ".gitattributes").write_text("*.py diff=x merge=x\n", encoding="utf-8")
    values = {"script": project.script, "root": project.root}
    # The file, not ``git config``: the program under test is the hub's git, not this one.
    with (project.root / ".git" / "config").open("a", encoding="utf-8") as config:
        for key, value in list(ORDINARY.items())[some]:
            section, name = key.split(".", 1)
            sub, _, name = name.rpartition(".")
            config.write(f"[{section}{f' \"{sub}\"' if sub else ''}]\n\t{name} = \"{value.format(**values)}\"\n")
    os.utime(project.root / "app.py", (1, 1))
    attached = context_refs.expand("see @diff")
    assert attached.warnings == [] and "+x = 42" in attached.block
    assert canary.heard == []


@needs_git
@pytest.mark.parametrize(("key", "value", "why"), [
    ("core.newInTenYears", "x", "a setting Nerva does not know"), ("diff.newInTenYears", "x", "a setting Nerva does not know"),
    ("trace2.newInTenYears", "x", "a setting Nerva does not know"),
    ("remote.origin.promisor", "true", "which can make git connect to another place"),
    ("protocol.ext.allow", "always", "which can make git connect to another place"),
    ("include.path", "more", "which brings in the settings of another file"),
    ("core.worktree", "/", "which leads to another folder"),
])
def test_a_diff_that_is_not_attached_says_the_true_reason(project, key, value, why):
    from agents.core import context_refs

    project.git("config", key, value)
    refused = context_refs.expand("see @diff")
    assert not refused.any_attached
    assert f"its git config sets {key if key.count('.') > 1 else key.split('.')[0]}" in refused.warnings[0]
    assert why in refused.warnings[0]


@needs_git
def test_a_project_with_thousands_of_branches_has_a_diff(project, monkeypatch):
    """Each branch brings settings of git's, of an editor and of a branching tool that git does not know."""
    from agents.core import context_refs
    from agents.core.verify import workspace

    with (project.root / ".git" / "config").open("a", encoding="utf-8") as config:
        for n in range(3000):
            config.write(f'[branch "topic/{n}"]\n\tremote = origin\n\tmerge = refs/heads/topic/{n}\n'
                         f'\tvscode-merge-base = origin/main\n[gitflow "branch.topic/{n}"]\n\tbase = develop\n')
    asked, git = [], workspace.git
    monkeypatch.setattr(workspace, "git", lambda root, *args, **kw: (asked.append(args[0]), git(root, *args, **kw))[1])
    workspace._sections.clear()
    attached = context_refs.expand("see @diff")
    assert attached.any_attached and "+x = 42" in attached.block, attached.warnings
    assert asked.count("help") == 1                 # not once per setting of the other tool


@needs_git
@pytest.mark.parametrize("step", ["settings", "diff"])
def test_a_diff_that_took_too_long_says_so(project, monkeypatch, step):
    from agents.core import context_refs
    from agents.core.verify import workspace

    if step == "diff":
        monkeypatch.setattr(workspace, "DIFF_SECONDS", 0.0)
    else:
        monkeypatch.setattr(workspace._Budget.__init__, "__defaults__", (0.0, workspace.GIT_TIMEOUT))
    refused = context_refs.expand("see @diff")
    assert not refused.any_attached and "git took too long there" in refused.warnings[0]


@needs_git
def test_a_sparse_checkout_and_a_submodule_have_a_diff_too(project, tmp_path, monkeypatch):
    from agents.core import context_refs

    project.git("sparse-checkout", "set", "docs")
    assert "+x = 42" in context_refs.expand("see @diff").block
    outer = tmp_path / "outer"
    outer.mkdir()
    for args in (["init"], ["-c", "protocol.file.allow=always", "submodule", "add", str(project.root), "lib"]):
        subprocess.run(["git", "-C", str(outer), *args], check=True, capture_output=True)
    (outer / "lib" / "app.py").write_text("x = 43\n", encoding="utf-8")
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(outer / "lib"))
    assert "+x = 43" in context_refs.expand("see @diff").block


@needs_git
def test_a_folder_of_another_user_has_a_diff_once_the_owner_trusts_it(project, tmp_path, monkeypatch, canary):
    from agents.core import context_refs

    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")  # git's own switch for its tests
    from agents.core.verify import workspace
    usual = workspace._env
    monkeypatch.setattr(workspace, "_env", lambda: {**usual(), "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"})
    mine = tmp_path / "gitconfig"
    mine.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")       # a machine may trust every folder (GitHub's runners do)
    monkeypatch.setenv("HOME", str(project.root.parent))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(mine))
    with (project.root / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write("[safe]\n\tdirectory = *\n")  # the repository cannot vouch for itself
    refused = context_refs.expand("see @diff")
    assert not refused.any_attached and "add it to safe.directory" in refused.warnings[0]
    mine.write_text(f"[safe]\n\tdirectory = /elsewhere\n\tdirectory = ~/{project.root.name}\n", encoding="utf-8")
    assert "+x = 42" in context_refs.expand("see @diff").block
    # Trusting the folder is not trusting what a command planted in it.
    with (project.root / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write(f"[filter \"x\"]\n\tclean = {project.script}\n")
    (project.root / ".gitattributes").write_text("*.py filter=x\n", encoding="utf-8")
    refused = context_refs.expand("see @diff")
    assert not refused.any_attached and "filter.x.clean" in refused.warnings[0] and canary.heard == []


@needs_git
def test_a_git_that_is_only_on_the_hubs_own_path_is_found(project, tmp_path, monkeypatch):
    """Homebrew and Nix keep it outside the usual folders."""
    from agents.core import context_refs
    from agents.core.verify import workspace

    usual, own = workspace._env, tmp_path / "bin"
    own.mkdir()
    (own / "git").symlink_to(shutil.which("git"))
    monkeypatch.setattr(workspace, "_env", lambda: {**usual(), "PATH": str(tmp_path / "none")})
    monkeypatch.setenv("PATH", str(own))
    assert "+x = 42" in context_refs.expand("see @diff").block


@needs_git
def test_the_diff_of_a_project_is_cut_and_read_by_the_owners_line_ending_rule(project, tmp_path, monkeypatch):
    from agents.core import context_refs

    # The owner's own line ending rule holds, so one changed line is one changed line.
    (tmp_path / "gitconfig").write_text("[core]\n\tautocrlf = yes\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    (project.root / "long.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    project.git("add", "long.txt")
    (project.root / "long.txt").write_bytes(b"one\r\ntwo\r\n3\r\n")
    block = context_refs.expand('see @diff:"long.txt"').block
    assert "-three" in block and "-one" not in block
    # A large one is cut, and says so with its real size.
    (project.root / "app.py").write_text("y = 1\n" * 30_000, encoding="utf-8")
    large = context_refs.expand('see @diff:"app.py"')
    assert large.attached[0]["truncated"] and large.attached[0]["size"] > 200_000 and "cut to" in large.warnings[0]


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                    reason="ffmpeg is not installed on this machine")
def test_a_clip_that_is_really_a_manifest_fetches_nothing(tmp_path, canary):
    """ffmpeg goes by content: a DASH manifest called clip.mp4 made it fetch what it names."""
    import base64

    from agents.core import video_analysis
    from agents.core.channels import inbound_video
    from agents.core.creative import export_render, video_renderer
    from agents.core.local_media import LOCAL_INPUT

    manifest = ("<?xml version='1.0'?><MPD xmlns='urn:mpeg:dash:schema:mpd:2011' type='static' "
                "profiles='urn:mpeg:dash:profile:isoff-on-demand:2011' mediaPresentationDuration='PT5S'><Period>"
                "<AdaptationSet mimeType='video/mp4'><Representation id='1' bandwidth='1'><BaseURL>"
                f"{canary.url}</BaseURL></Representation></AdaptationSet></Period></MPD>").encode()
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(manifest)
    subprocess.run(["ffmpeg", "-nostdin", "-protocol_whitelist", "file", "-i", str(clip), "-f", "null", "-"],
                   capture_output=True, timeout=20)
    assert canary.heard  # the reason for the list of formats
    canary.heard.clear()

    data = "data:video/mp4;base64," + base64.b64encode(manifest).decode()
    assert video_analysis._ollama_frame_messages("what is it", data) is None
    assert not video_analysis._extract_local_audio_wav("ffmpeg", clip, tmp_path / "a.wav", dict(os.environ))
    assert inbound_video.InboundVideoReader()._extract_frames_and_wav(manifest) == ([], None, 0.0)
    command = video_renderer._build_ffmpeg_command(
        "ffmpeg", [{"resolved_source": str(clip), "seconds": 1.0}], {}, tmp_path / "out.mp4", width=64, height=64, fps=5)
    assert subprocess.run(command, capture_output=True, timeout=20).returncode != 0
    with pytest.raises(export_render.ExportRefused):
        export_render._probe(shutil.which("ffprobe"), clip)
    for name, spec in export_render.EXPORT_TARGETS.items():
        command = export_render._pack_command("ffmpeg", clip, tmp_path / f"{name}.{spec['format']}", spec,
                                              {"seconds": 5.0, "rate": 25.0})
        assert subprocess.run(command, capture_output=True, timeout=20).returncode != 0
    assert canary.heard == []
    # A real clip and a real picture are read as before.
    for name in ("real.mp4", "real.png", "real.webm", "real.avi", "real.mpg", "real.jpg"):
        made = tmp_path / name
        subprocess.run(["ffmpeg", "-nostdin", "-f", "lavfi", "-i", "color=c=red:s=64x64:d=1", *(
            ["-frames:v", "1"] if name.endswith(("png", "jpg")) else []), str(made)], check=True, capture_output=True)
        read = ["ffmpeg", "-nostdin", *LOCAL_INPUT, "-i", str(made), "-f", "null", "-"]
        assert subprocess.run(read, capture_output=True, timeout=20).returncode == 0, name


# ── names and addresses ──────────────────────────────────────────────────────


@pytest.fixture
def names(monkeypatch):
    """``names["host"] = address`` for this process's resolver; other names are looked up as usual."""
    known, usual = {}, socket.getaddrinfo

    def look_up(host, port, *args, **kwargs):
        if host in known:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (known[host], port or 0))]
        if str(host).endswith(".example"):
            raise socket.gaierror(socket.EAI_NONAME, "no such name")
        return usual(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    monkeypatch.setattr(child_network, "_lookups", child_network._Lookups())
    return known


@holds
@pytest.mark.skipif(shutil.which("curl") is None, reason="curl is not installed on this machine")
@pytest.mark.asyncio
async def test_a_website_refused_by_name_is_not_reached_by_its_address_or_another_name(
        owner, shell, canary, names):
    names.update({"refused.example": REFUSED, "www.other.example": "127.0.0.3", "alias.example": REFUSED})
    ways = [["-k", "https://{bad}:{port}/x?d=planted"], ["http://{bad}:{port}/x?d=planted"],
            ["-H", "Host: refused.example", "http://{bad}:{port}/"], ["-k", "https://alias.example:{port}/"],
            ["http://alias.example:{port}/"], ["-k", "-H", "Host: refused.example", "https://{bad}:{port}/"]]
    for rule in ("refused.example", "*.refused.example"):
        names["www.refused.example"] = REFUSED
        owner(refused=[rule])
        for way in ways:
            result = await shell("curl", "-sS", "--max-time", "10", *(
                text.format(bad=REFUSED, port=canary.port) for text in way))
            host = "alias.example" if "alias" in way[-1] else REFUSED
            assert result["network_refused"] == [f"{host} (address_of_refused_website)"], (way, result)
            assert canary.heard == []
    # The way out the refusal names: the owner lists that host itself, and then reaches it.
    owner(child_network_hosts=["alias.example"])
    result = await shell("curl", "-sS", f"http://alias.example:{canary.port}/")
    assert result["stdout"] == "breach" and len(canary.heard) == 1


@holds
@pytest.mark.asyncio
async def test_while_names_are_refused_an_internet_address_is_not_asked_for_by_number(
        owner, shell, names, monkeypatch, canary):
    dialled = []

    async def dial(addresses, port):
        dialled.append((addresses, port))

    monkeypatch.setattr(child_network, "_dial", dial)
    script = ("import socket, sys\nfor host in sys.argv[1:]:\n    s = socket.create_connection(('127.0.0.1', 8118), 10)\n"
              "    s.sendall(f'CONNECT {host} HTTP/1.1\\r\\n\\r\\n'.encode()); print(s.recv(300).split()[1].decode())")
    ask = ["8.8.4.4:443", "134744068:443", "0x8.8.1028:443", "[2001:4860:4860::8844]:443", "[::ffff:8.8.4.4]:443"]
    owner(refused=["refused.example"])
    result = await shell(sys.executable, "-c", script, *ask, "192.168.7.7:443")
    assert result["stdout"].split() == ["403"] * 5 + ["502"], result
    assert len(result["network_refused"]) == 5 and all(
        line.endswith("(address_without_name)") for line in result["network_refused"])
    assert dialled == [(["192.168.7.7"], 443)]  # this machine's own network is not the internet
    # An owner who refuses addresses only is asked nothing new, and a listed address is meant.
    owner(refused=[REFUSED])
    assert (await shell(sys.executable, "-c", script, ask[0]))["stdout"].split() == ["502"]
    owner(refused=["refused.example"], child_network_hosts=["8.8.4.4"])
    assert (await shell(sys.executable, "-c", script, ask[0]))["stdout"].split() == ["502"]
    owner(child_network_hosts=["*"])
    assert (await shell(sys.executable, "-c", script, ask[0]))["stdout"].split() == ["403"]


@pytest.fixture
def slow(names, monkeypatch):
    """``slow["host"] = seconds`` before that lookup answers; None: it fails for the moment."""
    waits, usual = {}, socket.getaddrinfo

    def look_up(host, *rest, **kwargs):
        if host in waits:
            if waits[host] is None:
                raise socket.gaierror(socket.EAI_AGAIN, "try again")
            time.sleep(waits[host])
        return usual(host, *rest, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    return waits


@pytest.mark.parametrize("blocked", ["0.0.0.0", "127.0.0.1", "::", "::1", "::ffff:127.0.0.1"])
@pytest.mark.asyncio
async def test_the_addresses_of_refused_names_are_looked_up_once_and_a_blocker_is_no_address(names, monkeypatch, blocked):
    names.update({"a.example": blocked, "b.example": "192.0.2.9", "www.c.example": "192.0.2.8"})
    asked, usual = [], socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *rest: (asked.append(host), usual(host, *rest))[1])
    rules = ("a.example", "b.example", "*.c.example", "gone?.example", "none.example")
    for found in await asyncio.gather(*(child_network._lookups.addresses(rules) for _ in range(5))):
        assert found == ({"192.0.2.9", "192.0.2.8"}, True)
    assert sorted(asked) == ["a.example", "b.example", "none.example", "www.a.example", "www.b.example",
                             "www.c.example", "www.none.example"]
    # What the owner is told: a blocked name and a pattern have no address the gate knows of, and
    # the names past the bound neither. One that does not exist has none.
    assert child_network._lookups.unknown(rules) == 2
    assert child_network._lookups.unknown(("b.example",) * 300) == 44


@holds
@pytest.mark.asyncio
async def test_a_refused_name_in_the_hosts_file_does_not_close_this_machines_own_services(
        owner, shell, names, allowed, canary):
    """Blocklists in a hosts file say 127.0.0.1 for each name; that is not where the site is."""
    names.update({"refused.example": ALLOWED, "www.refused.example": ALLOWED})
    owner(refused=["refused.example"])
    fetch = "import sys, urllib.request\nprint(urllib.request.urlopen(sys.argv[1]).status)"
    result = await shell(sys.executable, "-c", fetch, allowed.url)
    assert result["stdout"].strip() == "200" and not result.get("network_refused"), result
    assert child_network.status()["unknown_addresses"] == 1  # the owner is told
    # Asked for by its name it stays refused, and so does this machine when the owner refuses that.
    for rule, url in (("refused.example", "http://refused.example/"), ("localhost", allowed.url)):
        owner(refused=[rule])
        assert (await shell(sys.executable, "-c", fetch, url))["network_refused"], rule


@holds
@pytest.mark.asyncio
async def test_until_every_refused_name_was_asked_for_a_program_waits_or_is_told_so(
        owner, shell, canary, names, slow, monkeypatch):
    """A long list with a slow resolver: the address of the last name on it is not let through."""
    monkeypatch.setattr(child_network, "_LOOKUP_SECONDS", 0.2)
    dead = [f"dead{at}.example" for at in range(100)]
    slow.update({f"{www}{name}": 0.5 for name in dead for www in ("", "www.")})
    names["refused.example"] = REFUSED
    owner(refused=[*dead, "refused.example"])
    script = ("import sys, time, urllib.request as u, urllib.error as e\nseen = []\nfor _ in range(100):\n    try:\n"
              "        u.urlopen(sys.argv[1]); seen.append('open')\n    except e.HTTPError as error:\n"
              "        seen.append(error.headers['X-Nerva-Refused'])\n"
              "    if seen[-1] != 'refused_websites_not_looked_up_yet':\n        break\n    time.sleep(0.05)\n"
              "print(seen[0], seen[-1])")
    result = await shell(sys.executable, "-c", script, canary.url)
    assert result["stdout"].split() == ["refused_websites_not_looked_up_yet", "address_of_refused_website"], result
    assert canary.heard == []


@pytest.mark.asyncio
async def test_a_refused_name_keeps_its_address_while_a_later_lookup_is_late_or_fails(names, slow, monkeypatch):
    monkeypatch.setattr(child_network, "_LOOKUP_SECONDS", 0.05)
    for name in ("_LOOKUP_KEPT", "_LOOKUP_RETRY"):
        monkeypatch.setattr(child_network, name, 0.0)
    names["refused.example"] = REFUSED
    lookups, rules = child_network._lookups, ("refused.example",)

    async def settled():
        while lookups._asking:
            await asyncio.sleep(0.01)

    async def found():
        return (await lookups.addresses(rules))[0]

    await found()
    await settled()
    names["refused.example"] = "127.0.0.4"
    slow["refused.example"] = 0.3
    assert await found() == {REFUSED}  # late: the last known one, and the answer counts when it comes
    await settled()
    assert lookups._found["refused.example"] == {"127.0.0.4"}
    slow["refused.example"] = None
    for _ in range(2):
        assert await found() == {"127.0.0.4"}
        await settled()
    assert lookups.unknown(rules) == 0
    del slow["refused.example"], names["refused.example"]
    await found()  # the resolver says the name is gone
    await settled()
    assert await found() == set()


@holds
@pytest.mark.asyncio
async def test_a_failed_lookup_is_told_to_the_owner_and_asked_again_soon(owner, shell, canary, names, slow, monkeypatch):
    from agents.core.egress_commands import _collect

    monkeypatch.setattr(child_network, "_LOOKUP_RETRY", 0.05)
    names["refused.example"], slow["refused.example"] = REFUSED, None
    owner(refused=["refused.example", "shop?.example"])
    fetch = ("import sys, urllib.request\nurllib.request.urlopen(sys.argv[1]).read()")
    assert (await shell(sys.executable, "-c", fetch, canary.url))["exit_code"] == 0
    answer = owner.client.get("/api/admin/network/calls", headers={"X-Admin-Token": "owner-h645"})
    assert answer.json()["child_network"]["unknown_addresses"] == 2
    assert "addresses of 2 refused websites are not known" in _collect(SimpleNamespace())
    del slow["refused.example"]
    canary.heard.clear()
    for _ in range(20):  # asked again soon, without holding this connection up for it
        result = await shell(sys.executable, "-c", fetch, canary.url)
        if result.get("network_refused"):
            break
    assert result["network_refused"] == [f"{REFUSED} (address_of_refused_website)"]
    assert child_network.status()["unknown_addresses"] == 1


@holds
@pytest.mark.asyncio
async def test_a_refused_address_stays_refused_behind_another_name(owner, shell, canary):
    """``localhost`` is not on the list; the address behind it is."""
    owner(refused=[ALLOWED])
    script = ("import sys, urllib.request as u\nfor name in ('localhost', '0.0.0.0', '[::ffff:127.0.0.1]'):\n    try:\n"
              "        print(u.urlopen('http://' + name + ':' + sys.argv[1]))\n    except Exception as e:\n        print(e.code)")
    result = await shell(sys.executable, "-c", script, str(canary.port))
    assert result["stdout"].split() == ["403"] * 3
    assert len(result["network_refused"]) == 3


@holds
@pytest.mark.asyncio
async def test_only_the_hosts_the_owner_lists_are_reached(owner, shell, canary, allowed):
    owner(child_network_hosts=["api.example.com", ALLOWED])
    script = shell.workspace / "two.py"
    script.write_text("import sys, urllib.request as u\nfor url in sys.argv[1:]:\n    try:\n"
                      "        print(u.urlopen(url, timeout=10).read())\n    except Exception as e:\n"
                      "        print(e.code, e.headers['X-Nerva-Refused'])\n", encoding="utf-8")
    result = await shell(sys.executable, str(script), allowed.url, canary.url, "http://other.example.com/")
    assert result["stdout"].splitlines() == ["b'fine'"] + ["403 host_not_in_child_network_hosts"] * 2
    assert canary.heard == []


def _client_hello(name: str) -> bytes:
    context = ssl.create_default_context()
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    with contextlib.suppress(ssl.SSLWantReadError):
        context.wrap_bio(incoming, outgoing, server_hostname=name).do_handshake()
    return outgoing.read()


def _in_records(hello: bytes, size: int) -> bytes:
    """The same hello, cut over several TLS records."""
    body = hello[5:]
    pieces = [body[at:at + size] for at in range(0, len(body), size)]
    return b"".join(b"\x16\x03\x01" + len(piece).to_bytes(2, "big") + piece for piece in pieces)


#: What a program says in a tunnel to an address that is allowed, and whether it is passed on.
OPENINGS = {
    "tls to an allowed name": (_client_hello("fine.example"), True),
    "tls to a refused name": (_client_hello("www.refused.example"), False),
    "tls to a refused name in capitals": (_client_hello("WWW.Refused.EXAMPLE"), False),
    "a refused name cut over records": (_in_records(_client_hello("refused.example"), 40), False),
    "tls that cannot be read": (b"\x16\x03\x01\x00\x05\x01\x00\x00\x01\x00", False),
    "http for a refused host": (b"GET / HTTP/1.1\r\nhost: refused.example\r\n\r\n", False),
    "http for a refused host with bare newlines": (b"GET / HTTP/1.1\nHost: refused.example\n\n", False),
    "http with a whole refused address": (b"GET http://refused.example/ HTTP/1.1\r\nHost: x\r\n\r\n", False),
    "http for an allowed host": (b"GET / HTTP/1.1\r\nHost: fine.example\r\n\r\n", True),
    "http after an empty line": (b"\r\nGET / HTTP/1.1\r\nHost: refused.example\r\n\r\n", False),
    "http in small letters": (b"get  / http/1.1\r\nHost : refused.example\r\n\r\n", False),
    "a host on the next line": (b"GET / HTTP/1.1\r\nHost:\r\n refused.example\r\n\r\n", False),
    "an address in the query": (b"GET /?u=http://refused.example/ HTTP/1.1\r\nHost: fine.example\r\n\r\n", True),
    "http/2 without tls": (b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n", False),
    "another protocol": (b"\x00\x01binary", True),
    "a whole refused address without a version": (b"GET http://refused.example/\r\n", False),
    "a tls alert before the refused name": (b"\x15\x03\x01\x00\x02\x01\x5a" + _client_hello("refused.example"), False),
    "a tls cipher change before the refused name": (
        b"\x14\x03\x03\x00\x01\x01" + _client_hello("refused.example"), False),
    "tls data before the refused name": (b"\x17\x03\x03\x00\x00" + _client_hello("refused.example"), False),
    "an alert inside the refused name": (
        _in_records(_client_hello("refused.example"), 40)[:45] + b"\x15\x03\x01\x00\x02\x01\x5a"
        + _in_records(_client_hello("refused.example"), 40)[45:], False),
    "an ssl 2 hello": (b"\x80\x2e\x01\x03\x01\x00\x15\x00\x00\x00\x10", False),
    "a proxy header before the refused name": (
        b"PROXY TCP4 1.2.3.4 1.2.3.4 1 443\r\n" + _client_hello("refused.example"), False),
    "a binary proxy header": (b"\r\n\r\n\x00\r\nQUIT\n\x20\x00\x00\x00" + _client_hello("refused.example"), False),
    "a separator python takes for a space": (b"\x1cGET / HTTP/1.1\r\nHost: refused.example\r\n\r\n", False),
    "a host after a bare carriage return": (b"GET / HTTP/1.1\r\nX: a\rHost: refused.example\r\n\r\n", False),
    "a host after a next line character": (b"GET / HTTP/1.1\r\nX: a\x85Host: refused.example\r\n\r\n", False),
    "a further proxy asked for a refused host": (b"CONNECT refused.example:443 HTTP/1.1\r\n\r\n", False),
    "a further proxy asked for an allowed host": (b"CONNECT fine.example:443 HTTP/1.1\r\n\r\n", True),
    "a host after a request without a version": (b"GET /\n HTTP/1.1\r\nHost: refused.example\r\n\r\n", False),
    "a next line character ahead of the refused host": (
        b"GET / HTTP/1.1\r\nHost: \x85refused.example\r\n\r\n", False),
    "a refused name behind a dot": (b"GET / HTTP/1.1\r\nHost: .refused.example\r\n\r\n", False),
    "a refused name before two dots": (b"GET / HTTP/1.1\r\nHost: refused.example..\r\n\r\n", False),
    "an allowed address as the host": (b"GET / HTTP/1.1\r\nHost: [::1]:8080\r\n\r\n", True),
    "a text protocol": (b"HELO fine.example\r\n", True),
    "an odd method for a refused host": (b"M1.X / HTTP/1.1\r\nHost: refused.example\r\n\r\n", False),
}
#: Where a program may cut its message in two: no cut hides the name.
CUTS = {"m1 / ht": (b"M1 / HT", b"TP/1.1\r\nHost: refused.example\r\n\r\n"),
        "g": (b"G", b"ET / HTTP/1.1\r\nHost: refused.example\r\n\r\n"),
        "before the host": (b"GET / HTTP/1.1\r\nHo", b"st: refused.example\r\n\r\n"),
        "a long method": (b"A" * 40, b" / HTTP/1.1\r\nHost: refused.example\r\n\r\n"),
        "after the first byte of an alert": (b"\x15", b"\x03\x01\x00\x02\x01\x5a" + _client_hello("refused.example")),
        "inside an ssl 2 hello": (b"\x80\x2e", b"\x01\x03\x01\x00\x15\x00\x00\x00\x10"),
        "inside a binary proxy header": (b"\r\n\r\n\x00", b"\r\nQUIT\n\x20\x00\x00\x00" + _client_hello("refused.example")),
        "a byte that is not text": (b"GET /\x01\xff", b" HTTP/1.1\r\nHost: refused.example\r\n\r\n"),
        "an allowed host in two": (b"M1 / HT", b"TP/1.1\r\nHost: fine.example\r\n\r\n")}

TUNNELS = """
import base64, json, socket, sys, time
port, openings = int(sys.argv[1]), json.load(open(sys.argv[2]))
for name, text in openings:
    link = socket.create_connection(("127.0.0.1", 8118), timeout=20)
    link.sendall(b"CONNECT 127.0.0.1:%d HTTP/1.1\\r\\n\\r\\n" % port)
    assert b" 200 " in link.recv(200)
    link.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        for piece in text:
            link.sendall(base64.b64decode(piece))
            time.sleep(0.1 if len(text) == 2 else 0)
        got = link.recv(200)
    except (BrokenPipeError, ConnectionResetError):  # refused, maybe before the last piece was sent
        got = b""
    print(json.dumps([name, got.decode()]))
"""


@holds
@pytest.mark.asyncio
async def test_a_tunnel_is_checked_for_the_name_it_carries(owner, shell):
    """An allowed address, asked for a refused site: not one byte of it is passed on."""
    import base64

    heard = []

    async def sink(reader, writer):
        heard.append(await reader.read(65536))
        writer.write(b"heard")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(sink, ALLOWED, 0)
    owner(refused=["refused.example"])
    cases = shell.workspace / "cases.json"
    said = {name: [data[at:at + 700] for at in range(0, len(data), 700)] for name, (data, _) in OPENINGS.items()} | CUTS
    cases.write_text(json.dumps([[name, [base64.b64encode(piece).decode() for piece in pieces]]
                                 for name, pieces in said.items()]), encoding="utf-8")
    script = shell.workspace / "tunnels.py"
    script.write_text(TUNNELS, encoding="utf-8")
    result = await shell(sys.executable, str(script), str(server.sockets[0].getsockname()[1]), str(cases))
    server.close()
    answers = dict(json.loads(line) for line in result["stdout"].splitlines())
    expected = {name: passed for name, (_, passed) in OPENINGS.items()} | {
        name: b"fine" in rest for name, (_, rest) in CUTS.items()}
    assert answers == {name: "heard" if passed else "" for name, passed in expected.items()}, result["stderr"]
    assert not [said for said in heard if b"refused" in said.lower() and b"/?u=" not in said]


@holds
@pytest.mark.asyncio
async def test_a_server_that_speaks_first_is_heard(owner, shell):
    async def greeter(reader, writer):
        writer.write(b"SSH-2.0-synthetic\r\n")
        await writer.drain()
        writer.write(b"you said " + await reader.readline())
        writer.close()

    server = await asyncio.start_server(greeter, ALLOWED, 0)
    owner(refused=[REFUSED])
    script = ("import socket, sys\ns = socket.create_connection(('127.0.0.1', 8118), 10)\n"
              "s.sendall(b'CONNECT 127.0.0.1:' + sys.argv[1].encode() + b' HTTP/1.1\\r\\n\\r\\n'); f = s.makefile('rwb')\n"
              "f.readline(); f.readline(); print(f.readline()); f.write(b'hello\\n'); f.flush(); print(f.readline())")
    result = await shell(sys.executable, "-c", script, str(server.sockets[0].getsockname()[1]))
    server.close()
    assert result["stdout"].splitlines() == [r"b'SSH-2.0-synthetic\r\n'", r"b'you said hello\n'"], result["stderr"]


@holds
@pytest.mark.asyncio
async def test_a_list_that_cannot_be_read_refuses_every_address_and_still_runs_the_command(owner, shell, allowed):
    owner(website_blocklist={"enabled": True, "domains": [], "shared_files": ["missing-list.txt"]})
    script = ("import sys, urllib.request as u\ntry:\n    u.urlopen(sys.argv[1])\n"
              "except Exception as e:\n    print(e.code, e.read().decode())")
    result = await shell(sys.executable, "-c", script, allowed.url)
    assert result["ok"] and result["stdout"].startswith("403") and "cannot be read" in result["stdout"]
    assert allowed.seen == []


# ── a held program is otherwise the program it was ───────────────────────────


@holds
@pytest.mark.asyncio
async def test_a_held_program_keeps_its_result_its_user_and_its_errors(owner, shell):
    owner(refused=[REFUSED])
    seen = await shell(sys.executable, "-c", "import os, signal; open('made', 'w').close(); "
                       "print(os.getuid(), os.stat('made').st_uid, os.getcwd(), "
                       "sorted(int(f) for f in os.listdir('/proc/self/fd'))[:3]); os._exit(7)")
    assert seen["exit_code"] == 7 and "network_refused" not in seen
    assert (shell.workspace / "made").stat().st_uid == os.getuid()
    # A closed pipe ends a program, as it does when it is started directly.
    quiet, direct = "grep SigIgn /proc/self/status", ["sh", "-c", "grep SigIgn /proc/self/status"]
    assert (await shell("sh", "-c", quiet))["stdout"] == subprocess.run(direct, capture_output=True, text=True, check=True).stdout
    assert (await shell("no-such-program-h645"))["reason"] == "executable_not_found"
    (shell.workspace / "plain").write_text("not a program", encoding="utf-8")
    assert (await shell(str(shell.workspace / "plain")))["reason"] == "executable_not_permitted"
    slow = await shell("sleep", "30", timeout=1)
    assert slow["reason"] == "timeout"


@holds
@pytest.mark.asyncio
async def test_a_gate_closes_with_its_program_and_a_cancelled_start_leaves_no_process(owner, tmp_path, monkeypatch):
    owner(refused=[REFUSED])
    process, network = await child_network.start("terminal:local-host", ["sleep", "0.1"])
    assert network._servers
    await process.wait()
    for _ in range(100):
        if not network._servers:
            break
        await asyncio.sleep(0.02)
    assert network._servers == [] and network._pidfd == -1

    started = []

    async def spawn(*argv, **kwargs):
        started.append(await asyncio.create_subprocess_exec(*argv, **kwargs))
        return started[-1]

    slow = tmp_path / "slow.py"
    slow.write_text("import time; time.sleep(30)", encoding="utf-8")
    monkeypatch.setattr(child_network, "_LAUNCHER", slow)
    job = asyncio.create_task(child_network.start("terminal:local-host", ["true"], spawn=spawn))
    while not started:
        await asyncio.sleep(0.01)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert started[0].returncode is not None


@pytest.mark.asyncio
async def test_with_nothing_restricted_a_program_starts_exactly_as_before(owner):
    seen = []

    async def spawn(*argv, **kwargs):
        seen.append((argv, kwargs))
        return "process"

    assert await child_network.start("code", ["ls", "-l"], spawn=spawn, env={"A": "b"}, cwd="x") == ("process", None)
    assert seen == [(("ls", "-l"), {"env": {"A": "b"}, "cwd": "x"})]


# ── where it cannot be held ──────────────────────────────────────────────────


@pytest.fixture
def cannot_hold(monkeypatch, tmp_path):
    """A machine whose kernel refuses the new network (Ubuntu's default, a container)."""
    launcher = tmp_path / "launcher.py"
    launcher.write_text("import socket, sys\nsocket.socket(fileno=int(sys.argv[1])).sendall(b'held:PermissionError')\n",
                        encoding="utf-8")
    monkeypatch.setattr(child_network, "_LAUNCHER", launcher)
    child_network.can_hold.cache_clear()
    yield
    child_network.can_hold.cache_clear()


@pytest.mark.asyncio
async def test_a_program_that_cannot_be_held_is_not_started_until_the_owner_names_it(
        owner, shell, tmp_path, cannot_hold, child):  # noqa: F811
    owner(refused=[REFUSED])
    marker = shell.workspace / "ran"
    command = (sys.executable, "-c", "open('ran', 'w').close()")
    refused = await shell(*command)
    assert refused["reason"] == "child_network_not_held" and not marker.exists()
    assert "add terminal:local-host to security.child_network_open" in refused["detail"]
    code = await _run(_tool(tmp_path)[1], "print('ran')")
    assert "add code to security.child_network_open" in json.dumps(code) and code.get("stdout", "") == ""
    _manager, server, up = await child(boundary([]), {})
    assert not up and server.last_error == "child_network_not_held" and server.health.state == "refused"
    from agents.core.mcp.manage import failure_of

    why = failure_of(server)  # what the desktop panel, the command line and the log show
    assert why["class"] == "configuration" and "security.child_network_open" in why["fix"]

    # The way out the refusal names works, for that program alone.
    owner(child_network_open=["terminal:local-host"])
    assert (await shell(*command))["ok"] and marker.exists()
    assert not await server.connect()


@pytest.mark.asyncio
async def test_a_command_for_another_machine_is_refused_while_the_owner_restricts(owner, tmp_path):
    known = tmp_path / "known_hosts"
    known.write_text("nas ssh-ed25519 AAAA\n", encoding="utf-8")
    spawned = []

    async def spawn(*argv, **kwargs):
        spawned.append(argv)
        raise FileNotFoundError

    host = SshHost(target="nas", hostname="nas.example", user="owner", roots=("/srv",))
    transport = SshTransport({"nas": host}, known_hosts=str(known), spawn=spawn)
    assert (await transport.run(["uptime"], target="nas"))["reason"] == "ssh_client_not_found" and len(spawned) == 1
    owner(refused=[REFUSED])
    refused = await transport.run(["curl", "http://127.0.0.2/"], target="nas")
    assert refused["reason"] == "child_network_not_held" and len(spawned) == 1
    assert "terminal:nas" in refused["detail"]
    owner(child_network_open=["terminal:nas"])
    await transport.run(["uptime"], target="nas")
    assert len(spawned) == 2


# ── what the owner writes and reads ──────────────────────────────────────────


@pytest.mark.parametrize("values", [
    {"child_network_hosts": ["https://user@host.example"]}, {"child_network_hosts": ["two words"]},
    {"child_network_hosts": "api.example.com"}, {"child_network_open": ["mcp:a b"]}, {"child_network_open": [3]},
])
def test_a_list_that_cannot_be_kept_is_not_saved(owner, values):
    owner(expect=422, **values)


def test_the_network_monitor_and_the_chat_say_whether_programs_are_held(owner, cannot_hold):
    from agents.core.egress_commands import _collect

    def monitor():
        answer = owner.client.get("/api/admin/network/calls", headers={"X-Admin-Token": "owner-h645"})
        return answer.json()["child_network"]

    assert monitor() == {"restricted": False, "hosts": [], "open": []}
    assert "Commands, hooks and local MCP servers: not restricted" in _collect(SimpleNamespace())
    owner(child_network_hosts=["*.example.com"], child_network_open=["mcp:weather"])
    assert monitor() == {"restricted": True, "can_hold": False, "hosts": ["*.example.com"], "open": ["mcp:weather"]}
    assert "cannot be held on this machine, so not started; let out: mcp:weather" in _collect(SimpleNamespace())
