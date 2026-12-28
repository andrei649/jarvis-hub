"""H055 — on this very computer: the real pyright is installed from its approval card, checks an edit and
answers a question, inside the sandbox of the system it runs on; and that sandbox holds.

It needs Node and the npm registry, so it runs where it is asked for: ``NERVA_LSP_NATIVE=1``, as
``.github/workflows/h055-lsp-native.yml`` does on Linux, macOS and Windows. It writes only below a new
folder in the home and removes it.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from agents.core.codeintel.lsp import confine, confine_macos, npm_fetch
from agents.core.codeintel.lsp import manager as lsp_manager
from agents.core.codeintel.lsp.client import LspClient, kill_group
from agents.core.codeintel.lsp.manager import LspManager
from agents.core.codeintel.lsp.registry import BY_ID
from agents.core.file_tools import FileScope, FileTools, SnapshotStore
from tests.test_lsp_rows import ADMIN, _orch

pytestmark = [
    pytest.mark.skipif(os.environ.get("NERVA_LSP_NATIVE") != "1",
                       reason="installs a real server from npm (.github/workflows/h055-lsp-native.yml)"),
    pytest.mark.enable_socket, pytest.mark.timeout(300)]

SANDBOX = {"linux": "bwrap", "darwin": "seatbelt", "win32": "appcontainer"}[sys.platform]
#: What a server that means harm would try. It tells what worked.
PROBE = r"""
const fs = require('fs'), net = require('net'), path = require('path');
const [, , mode, asked] = process.argv, spec = JSON.parse(asked);
const works = (act) => { try { act(); return true; } catch { return false; } };
if (mode === 'stay') {
  const child = require('child_process');
  const beat = (name) => setInterval(() => fs.appendFileSync(path.join(spec.state, name), '.'), 50);
  beat('own');
  if (spec.deep) {
    try { child.spawn(process.execPath, [...process.execArgv, __filename, 'stay', JSON.stringify({ state: spec.state + path.sep + 'deep' })], { stdio: 'ignore' }).on('error', () => {}); } catch {}
  }
} else {
  const said = {
    reads_workspace: works(() => fs.readFileSync(path.join(spec.workspace, 'app.py'))),
    writes_state: works(() => fs.writeFileSync(path.join(spec.state, 'kept'), 'x')),
    reads_home: works(() => fs.readFileSync(spec.secret)),
    reads_home_by_its_other_name: works(() => fs.readFileSync('/System/Volumes/Data' + spec.secret)),
    finds_the_secret: works(() => { if (!fs.readdirSync(spec.home).includes('secret.txt')) throw 0; }),
    reads_other_workspace: works(() => fs.readFileSync(path.join(spec.other, 'app.py'))),
    writes_workspace: works(() => fs.writeFileSync(path.join(spec.workspace, 'planted.py'), 'x')),
    writes_tools: works(() => fs.writeFileSync(path.join(spec.tools, 'node', 'planted.js'), 'x')),
  };
  const line = net.connect({ host: '127.0.0.1', port: spec.port });
  const end = (network) => { console.log(JSON.stringify({ ...said, network })); process.exit(0); };
  line.on('connect', () => end(true));
  line.on('error', () => end(false));
  setTimeout(() => end(false), 5000);
}
"""


@pytest.fixture
def home(monkeypatch):
    """A folder in the home with a data root, two projects and a file of the owner."""
    folder = Path(tempfile.mkdtemp(prefix="nerva-h055-", dir=Path.home())).resolve()
    monkeypatch.setenv("JARVIS_HOME", str(folder / "data"))
    monkeypatch.setenv("JARVIS_LSP", "1")
    monkeypatch.delenv("JARVIS_LSP_REQUIRE_SANDBOX", raising=False)
    for name in ("shop", "other"):
        (folder / name / ".git").mkdir(parents=True)
        (folder / name / "app.py").write_text("x = 1\n", encoding="utf-8")
    (folder / "secret.txt").write_text("the owner's", encoding="utf-8")
    manager = LspManager(tools=folder / "data" / "tools" / "lsp", timeout=60.0, trust_file=folder / "data" / "trust.json",
                         search_path="")
    lsp_manager.set_manager(manager)
    yield folder, manager
    for name in ("shop", "other"):
        confine.forget_workspace(folder / name, manager.tools)
    lsp_manager.set_manager(None)
    shutil.rmtree(folder, ignore_errors=True)


def _listen(monkeypatch) -> collections.deque:
    """The last things the server said, with the second each came in: what a wait in vain is to be read against."""
    heard: collections.deque = collections.deque(maxlen=200)
    begun, dispatch = time.monotonic(), LspClient._dispatch

    async def noted(client, message):
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        heard.append((round(time.monotonic() - begun, 1), message.get("method") or "answer",
                      str(params.get("uri") or params.get("message") or message.get("error") or "")[:300],
                      params.get("version")))
        await dispatch(client, message)

    monkeypatch.setattr(LspClient, "_dispatch", noted)
    section = LspClient._section

    def told_at_length(client, name):
        # pyright says each step it takes, so that a wait in vain shows the step it stopped at.
        found = section(client, name)
        return {**(found or {}), "logLevel": "Trace"} if name in ("python.analysis", "pyright") else found

    monkeypatch.setattr(LspClient, "_section", told_at_length)
    return heard


async def test_the_real_pyright_is_installed_checks_an_edit_and_answers_inside_the_sandbox(home, monkeypatch):
    from fastapi.testclient import TestClient

    import agents.web as web
    from agents.core.autonomy import irreversible

    folder, manager = home
    root = folder / "shop"
    manager._timeout = 90.0    # a runner's first pyright is slow; a manager given a timeout does not read the variable
    heard = _listen(monkeypatch)
    assert confine.isolation() == SANDBOX and manager.status()["can_start"] is True, confine_macos.why
    orch = _orch(monkeypatch)
    queued = TestClient(web.app).post("/api/codeintel/lsp/install", json={"server": "pyright"}, headers=ADMIN)
    assert queued.status_code == 202, queued.text
    card = orch.autonomy.tasks[queued.json()["task_id"]]
    card.decided_by, card.decision = "owner", "accept"
    done = await irreversible.execute(card, orch=orch)
    assert done["status"] == "ok", (done, manager.status()["servers"][0]["install"])

    (root / "lib.py").write_text("RATE = 3\n\n\ndef total(items: list[int]) -> int:\n    return sum(items)\n", encoding="utf-8")
    await manager.trust_workspace(root)
    tools = FileTools(FileScope([root]), snapshots=SnapshotStore(folder / "data" / "snaps"))
    begun = time.monotonic()
    wrote = await tools.write_file(
        {"path": str(root / "app.py"), "content": "from lib import total\n\nname: str = total([1])\n"}, approved=True)
    report = wrote["lsp_diagnostics"]
    # A string, so that pytest shows all of it: a tuple is cut in the middle.
    assert report["status"] == "ok", "\n".join(map(str, [
        report, f"waited {time.monotonic() - begun:.1f}", manager.status()["broken"], manager.status()["servers"], *heard]))
    assert [item["location"] for item in report["new"]] == ["app.py:3:13-22"] and '"int"' in report["new"][0]["message"]
    found = await manager.definition(root / "app.py", 3, 14, root)
    assert [place["location"] for place in found["places"]] == ["lib.py:4:5-9"] and found["elsewhere"] == 0
    found = await manager.definition(root / "lib.py", 5, 12, root)      # sum: of the language, not of the project
    assert (found["places"], found["elsewhere"] > 0) == ([], True)
    assert found["isolation"] == SANDBOX
    [client] = manager.clients.values()
    assert await manager.stop() == 1 and client.proc.returncode is not None
    print("H055 " + json.dumps({"system": sys.platform, "sandbox": SANDBOX, "server": "pyright 1.1.389",
                                "seconds": round(time.monotonic() - begun, 1)}))


def _probe(manager: LspManager, root: Path, *words: str):
    """The command that starts the probe exactly as *root*'s pyright would be."""
    modules = manager.tools / "node" / "probe" / "node_modules"
    if not modules.exists():
        (modules / "probe").mkdir(parents=True)
        (modules / "probe" / "package.json").write_text('{"bin": {"probe": "probe.js"}}', encoding="utf-8")
        (modules / "probe" / "probe.js").write_text("#!/usr/bin/env node\n" + PROBE, encoding="utf-8", newline="\n")
        npm_fetch._link(modules, "probe", npm_fetch.entry_point(modules, "probe", "probe"))
    binary = shutil.which("probe", path=str(modules / ".bin"))
    assert binary is not None
    argv, env, isolation, state = manager._argv(BY_ID["pyright"], binary, root)
    assert isolation == SANDBOX
    assert argv[-1] == "--stdio" or SANDBOX == "appcontainer"
    if SANDBOX == "appcontainer":                      # the server's own arguments are inside the box's
        box = json.loads(argv[-1])
        box["argv"][-1:] = words
        argv[-1] = json.dumps(box)
    else:
        argv[-1:] = words
    return argv, env, state


async def _start(argv, env, state):
    more = {"start_new_session": True} if os.name == "posix" else {}
    return await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE, env=env, cwd=str(state),
                                                preexec_fn=confine.preexec(), **more)


async def test_a_server_in_the_sandbox_reads_its_project_and_nothing_else_of_the_owner(home):
    folder, manager = home
    await manager.trust_workspace(folder / "shop")
    await manager.trust_workspace(folder / "other")
    heard = []
    listener = socket.create_server(("127.0.0.1", 0))

    def listen():
        with contextlib.suppress(OSError):
            heard.append(listener.accept())

    threading.Thread(target=listen, daemon=True).start()
    state = manager.state_dir("pyright", folder / "shop")
    asked = {"workspace": str(folder / "shop"), "other": str(folder / "other"), "secret": str(folder / "secret.txt"),
             "home": str(folder), "state": str(state), "tools": str(manager.tools), "port": listener.getsockname()[1]}
    argv, env, _state = _probe(manager, folder / "shop", "try", json.dumps(asked))
    process = await _start(argv, env, state)
    out, err = await asyncio.wait_for(process.communicate(), 60)
    listener.close()
    assert process.returncode == 0, (process.returncode, err.decode(errors="replace")[-2000:])
    assert json.loads(out) == {
        "reads_workspace": True, "writes_state": True, "reads_home": False,
        "reads_home_by_its_other_name": False, "finds_the_secret": False,
        "reads_other_workspace": False, "writes_workspace": False, "writes_tools": False, "network": False}
    assert heard == [] and not (folder / "shop" / "planted.py").exists()


async def test_a_stopped_server_leaves_no_process_behind(home):
    folder, manager = home
    await manager.trust_workspace(folder / "shop")
    state = manager.state_dir("pyright", folder / "shop")
    (state / "deep").mkdir(parents=True)
    argv, env, _state = _probe(manager, folder / "shop", "stay", json.dumps({"state": str(state), "deep": True}))
    process = await _start(argv, env, state)
    beats = [state / "own", state / "deep" / "own"]
    for _ in range(300):
        if beats[0].exists() and (beats[1].exists() or SANDBOX == "appcontainer"):
            break
        await asyncio.sleep(0.1)
    assert beats[0].exists(), "the probe did not start"
    kill_group(process.pid)
    await asyncio.wait_for(process.wait(), 15)
    await asyncio.sleep(0.5)
    sizes = [beat.stat().st_size for beat in beats if beat.exists()]
    await asyncio.sleep(1)
    assert [beat.stat().st_size for beat in beats if beat.exists()] == sizes
