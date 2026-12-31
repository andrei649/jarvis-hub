"""H055: a language server is installed from pinned archives and asked a question, inside the sandbox of
the computer it runs on.

What every system shares is here: the approval card and the install behind it over the real routes, with
archives a test made; the question over the route and the terminal; the profile for macOS; what the
Windows container is given and what is taken back. That each sandbox really holds a real server is proved
on each system by tests/test_h055_lsp_native.py (.github/workflows/h055-lsp-native.yml).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from agents.core.codeintel.lsp import confine, confine_macos, confine_windows, install, npm_fetch
from agents.core.codeintel.lsp import manager as lsp_manager
from agents.core.codeintel.lsp.manager import LspManager
from agents.core.codeintel.lsp.npm_locks import LOCKS
from agents.core.codeintel.lsp.registry import BY_ID, SERVERS
from tests.support import project_language_server
from tests.test_lsp_rows import ADMIN, _cli, _orch, no_bwrap  # noqa: F401 — a fixture

HAS_BWRAP = confine.isolation() == "bwrap"      # asked here once: what it tries to find out starts programs


def _archive(files: dict[str, str], *, link: str = "") -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(text.encode())
            tar.addfile(info, io.BytesIO(text.encode()))
        if link:
            info = tarfile.TarInfo("package/evil")
            info.type, info.linkname = tarfile.SYMTYPE, link
            tar.addfile(info)
    return out.getvalue()


def _pyright(text: str = "print('hi')\n") -> dict[str, str]:
    return {"package/package.json": json.dumps({"name": "pyright", "bin": {"pyright-langserver": "./dist/server.js"}}),
            "package/dist/server.js": text}


@pytest.fixture
def registry(monkeypatch):
    """The npm registry, as the hub reaches it: ``registry.serve(bytes)`` pins and serves pyright's archive."""
    asked: list[str] = []
    bodies: dict[str, bytes] = {}

    @contextmanager
    def download(url, label, **_more):
        asked.append(url)
        if url not in bodies:
            raise ConnectionError("no such file")
        yield iter([bodies[url][:100], bodies[url][100:]])

    def serve(data: bytes, *, pinned: bytes | None = None) -> None:
        digest = base64.b64encode(hashlib.sha512(data if pinned is None else pinned).digest()).decode()
        monkeypatch.setitem(LOCKS, "pyright@1.1.389", (("node_modules/pyright", "1.1.389", f"sha512-{digest}"),))
        bodies["https://registry.npmjs.org/pyright/-/pyright-1.1.389.tgz"] = data

    monkeypatch.setattr("agents.core.outbound.download", download)
    monkeypatch.setattr("agents.core.codeintel.lsp.install.toolchain", lambda _kind: "/usr/bin/node")
    return SimpleNamespace(asked=asked, serve=serve)


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """``(client, orch, tools)``: the real routes over a stand-in queue, with an empty tools directory."""
    from fastapi.testclient import TestClient

    import agents.web as web

    monkeypatch.setenv("JARVIS_LSP", "1")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(tmp_path / "files"))
    monkeypatch.delenv("JARVIS_LSP_REQUIRE_SANDBOX", raising=False)
    (tmp_path / "files").mkdir()
    tools = tmp_path / "tools"
    lsp_manager.set_manager(LspManager(tools=tools, timeout=5.0, search_path="", trust_file=tmp_path / "trust.json"))
    yield TestClient(web.app), _orch(monkeypatch), tools
    lsp_manager.set_manager(None)


def _install(hub) -> tuple[dict, SimpleNamespace]:
    """The owner asks for pyright and accepts the card: ``(what came of it, the card)``."""
    from agents.core.autonomy import irreversible

    client, orch, _tools = hub
    queued = client.post("/api/codeintel/lsp/install", json={"server": "pyright"}, headers=ADMIN)
    assert queued.status_code == 202, queued.text
    card = orch.autonomy.tasks[queued.json()["task_id"]]
    card.decided_by, card.decision = "owner", "accept"
    return asyncio.run(irreversible.execute(card, orch=orch)), card


# ── install ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("sandbox", [True, False], ids=["with a sandbox", "without one"])
def test_an_accepted_card_installs_the_pinned_archive_and_runs_no_program(hub, registry, monkeypatch, sandbox):
    if not sandbox:
        for place in ((confine, "_bwrap"), (confine_macos, "available"), (confine_windows, "available")):
            monkeypatch.setattr(*place, lambda: None)
    monkeypatch.setattr("subprocess.Popen", lambda *_a, **_k: pytest.fail("the install started a program"))
    registry.serve(_archive(_pyright()))
    done, card = _install(hub)
    assert done["status"] == "ok", done
    [pinned] = card.payload["downloads"]
    assert pinned.startswith("pyright@1.1.389 sha512-") and card.payload["commands"] == []
    assert registry.asked == ["https://registry.npmjs.org/pyright/-/pyright-1.1.389.tgz"]
    status = hub[0].get("/api/codeintel/lsp/status", headers=ADMIN).json()
    row = next(row for row in status["servers"] if row["id"] == "pyright")
    assert row["source"] == "nerva" and row["install"]["status"] == "installed"
    script = Path(row["binary"])
    if os.name == "posix":
        assert script.resolve().read_text() == "print('hi')\n" and os.access(script, os.X_OK)
    assert sorted(path.name for path in (hub[2] / "node").iterdir()) == ["pyright"]        # nothing left lying about


def test_an_archive_that_is_not_the_pinned_one_installs_nothing_and_keeps_what_was_there(hub, registry):
    registry.serve(_archive(_pyright("first\n")))
    assert _install(hub)[0]["status"] == "ok"
    script = hub[2] / "node" / "pyright" / "node_modules" / "pyright" / "dist" / "server.js"
    registry.serve(_archive(_pyright("swapped\n")), pinned=b"what Nerva was tested with")
    done, _card = _install(hub)
    assert (done["status"], done["reason"]) == ("failed", "archive_changed")
    assert script.read_text() == "first\n" and [path.name for path in (hub[2] / "node").iterdir()] == ["pyright"]
    registry.serve(_archive(_pyright("second\n")))
    assert _install(hub)[0]["status"] == "ok" and script.read_text() == "second\n"


@pytest.mark.parametrize("data, reason", [
    (_archive(_pyright(), link="/etc/passwd"), "archive_refused"),
    (_archive({**_pyright(), "package/../../outside.js": "x"}), "archive_refused"),
    (_archive({**_pyright(), "second/file.js": "x"}), "archive_refused"),
    (_archive({"package/package.json": json.dumps({"bin": {"pyright-langserver": "../../outside.js"}})}), "program_missing"),
    (_archive({"package/package.json": "{}"}), "program_missing"),
    (b"not an archive", "archive_refused"),
])
def test_an_archive_that_would_leave_its_folder_is_refused(hub, registry, data, reason):
    registry.serve(data)
    done, _card = _install(hub)
    assert (done["status"], done["reason"]) == ("failed", reason)
    assert list((hub[2] / "node").iterdir()) == [] and not list(hub[2].rglob("outside.js"))


def test_an_install_is_held_to_the_owners_network_lists(hub, registry, monkeypatch):
    from agents.core.security import child_network

    registry.serve(_archive(_pyright()))
    monkeypatch.setattr(child_network, "must_hold", lambda label: label == "lsp")
    monkeypatch.setattr(child_network, "destination_refusal", lambda host: "refused_website" if "npmjs" in host else None)
    done, _card = _install(hub)
    assert (done["status"], done["reason"]) == ("failed", "network_refused") and registry.asked == []


def test_every_archive_of_every_npm_server_is_pinned_with_its_hash():
    npm = [row for row in SERVERS if row.recipe.kind == "npm"]
    assert {row.recipe.packages[0] for row in npm} == set(LOCKS)      # scripts/lock_lsp_servers.py writes it
    for row in npm:
        pins = npm_fetch.rows(row)
        for package in row.recipe.packages:
            name, _, version = package.rpartition("@")
            assert (f"node_modules/{name}", version) in {(path, its) for path, its, _hash in pins}
        for path, version, integrity in pins:
            assert ".." not in path and path.startswith("node_modules/") and version[0].isdigit()
            assert len(base64.b64decode(integrity.removeprefix("sha512-"), validate=True)) == 64


# ── a question to the server ───────────────────────────────────────────────────

@pytest.mark.parametrize("held", [
    pytest.param(True, marks=pytest.mark.skipif(not HAS_BWRAP, reason="needs a working bubblewrap")), False],
    ids=["in the sandbox", "by the owner's word without"])
async def test_the_place_where_a_name_is_defined_is_found_over_the_route_and_the_terminal(hub, request, held):
    import httpx

    if not held:
        request.getfixturevalue("no_bwrap")
    root = Path(os.environ["JARVIS_FILE_ROOTS"]) / "shop"
    (root / ".git").mkdir(parents=True)
    (root / "lib.py").write_text("# \U0001f600\n\U0001f600 = DEF(total)\n", encoding="utf-8")
    (root / "app.py").write_text("one = 1\n\U0001f600 = USE(total) + USE(outside)\n", encoding="utf-8")
    project_language_server.install(hub[2])
    asked = {"path": str(root / "app.py"), "line": 2, "column": 9}

    # The application without its start: one loop for every request, as in a running hub.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub[0].app), base_url="http://testserver") as client:
        async def post(path, body, headers=ADMIN):
            return await client.post("/api/codeintel/lsp/" + path, json=body, headers=headers)

        async def ask(**more):
            return (await post("definition", {**asked, **more})).json()

        assert (await post("definition", asked, headers={})).status_code in (401, 403)
        assert (await ask())["error"] == "workspace_not_trusted"
        assert (await post("trust", {"root": str(root)})).status_code == 200
        found = await ask()
        assert [place["location"] for place in found["places"]] == ["lib.py:2:9-13"], found
        assert found["elsewhere"] == 0 and found["isolation"] in (confine.SANDBOXES if held else {"rlimits", "none"})
        # A place outside the workspace is counted, never named.
        found = await ask(column=22)
        assert (found["places"], found["elsewhere"]) == ([], 1) and "hosts" not in json.dumps(found)
        assert (await ask(column=1))["places"] == []
        for wrong, code in (({"line": 9}, "no_such_place"), ({"column": 99}, "no_such_place"),
                            ({"path": str(root / "none.py")}, "not_a_file"), ({"path": str(root / "a.txt")}, "no_server_for_file"),
                            ({"path": str(root.parent.parent / "x.py")}, "outside_scope")):
            assert (await ask(**wrong))["error"] == code
        assert (await post("definition", {**asked, "line": 0})).status_code == 422
        assert len(project_language_server.starts(hub[2])) == 1
        assert (await post("stop", {})).json()["stopped"] == 1


def test_nerva_lsp_definition_prints_the_places_and_says_when_there_is_none(tmp_path):
    class Terminal:
        answer = {"places": [{"location": "lib.py:2:9-13"}], "elsewhere": 1, "root": "/w"}

        def post(self, path, body):
            assert (path, body) == ("/api/codeintel/lsp/definition", {"path": str(tmp_path / "a.py"), "line": 2, "column": 9})
            return self.answer

    command = ["lsp", "definition", str(tmp_path / "a.py"), "2", "9"]
    assert _cli(command, Terminal()) == (0, "lib.py:2:9-13\n1 more outside /w (a library or the language itself)\n")
    Terminal.answer = {"places": [], "elsewhere": 0}
    code, said = _cli(command, Terminal())
    assert code == 1 and "no definition" in said


@pytest.mark.skipif(not HAS_BWRAP, reason="needs a working bubblewrap")
def test_a_server_does_not_see_what_the_servers_of_other_workspaces_keep(tmp_path, monkeypatch):
    manager = LspManager(tools=tmp_path / "tools", search_path="")
    project_language_server.install(tmp_path / "tools")
    root = tmp_path / "ws"
    root.mkdir()
    argv, _env, isolation, state = manager._argv(BY_ID["pyright"], str(manager.locate(BY_ID["pyright"])[0]), root)
    assert isolation == "bwrap"
    shown = [argv[n + 1] for n, word in enumerate(argv) if word in ("--ro-bind", "--bind")]
    assert str(tmp_path / "tools" / "npm") in shown and str(state) in shown
    assert not [path for path in shown if Path(path) in state.parents]


# ── the other two sandboxes, as far as any system can check them ───────────────

def test_the_macos_profile_names_what_may_be_read_written_and_started_and_no_network():
    text = confine_macos.profile(read=[PurePosixPath("/w/with \"quote\""), PurePosixPath("/tools")],
                                 write=[PurePosixPath("/tools/state/x")], run=[PurePosixPath("/tools")])
    assert text.startswith("(version 1)\n(deny default)\n") and text.rstrip().endswith("(deny network*)")
    rules = dict(line[1:-1].split(" ", 2)[1:] for line in text.splitlines() if line.startswith("(allow file-") or "process-exec" in line)
    assert '(subpath "/w/with \\"quote\\"")' in text
    assert "/w/with" not in rules["process-exec*"] and '(subpath "/tools")' in rules["process-exec*"]
    writable = [line for line in text.splitlines() if line.startswith("(allow") and "file-write* " in line]
    assert writable == ['(allow file-read* file-write* (subpath "/tools/state/x"))']
    assert '(literal "/w")' in rules["file-read-metadata"]
    assert not [line for line in text.splitlines() if line.startswith("(allow") and "Users" in line]
    # Apple's base rules can allow more than is named: the owner's folders are closed after them and before any opening.
    closed = next(line for line in text.splitlines() if line.startswith("(deny file-read* file-write*"))
    assert '(subpath "/Users")' in closed and '(subpath "/private/var/folders")' in closed
    assert text.index('(import "system.sb")') < text.index(closed) < text.index("(allow file-read* (subpath")
    install = confine_macos.profile(read=[], write=[], run=[], network=True)
    assert "(allow network-outbound)" in install and "(deny network*)" not in install


@pytest.mark.skipif(os.name == "nt", reason="the profile names POSIX paths, which this computer does not have")
def test_on_macos_a_server_is_started_through_the_profile_and_the_home_is_not_in_it(tmp_path, monkeypatch):
    home, root, state = tmp_path / "home", tmp_path / "home" / "shop", tmp_path / "home" / "state"
    for folder in (root, state):
        folder.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(confine, "_bwrap", lambda: None)
    monkeypatch.setattr(confine_macos, "available", lambda: True)
    argv, isolation = confine.wrap(["/bin/sh", "x"], root=root, state_dir=state)
    assert isolation == "seatbelt" and argv[:2] == ["/usr/bin/sandbox-exec", "-p"] and argv[3:] == ["/bin/sh", "x"]
    assert f'(subpath "{root}")' in argv[2] and f'(subpath "{home}")' not in argv[2] and f'(literal "{home}")' in argv[2]
    with pytest.raises(confine.ConfinementRefused, match="workspace_contains_private_dir"):
        confine.wrap(["/bin/sh"], root=home, state_dir=state)


class Windows:
    """The two things of Windows that confine_windows asks for: icacls, and a container's SID."""

    def __init__(self, monkeypatch, tmp_path):
        from agents.core.codeintel.lsp import windows_box

        self.rights: dict[str, list[str]] = {}
        self.fails = False
        self.forgotten: list[str] = []
        monkeypatch.setattr(windows_box, "sid_text", lambda name: "S-1-15-2-" + name[-6:], raising=False)
        monkeypatch.setattr(windows_box, "forget", self.forgotten.append)
        monkeypatch.setattr(confine_windows, "_icacls", self.icacls)
        monkeypatch.setattr(confine_windows, "available", lambda: True)
        monkeypatch.setattr(confine_macos, "available", lambda: False)
        monkeypatch.setattr(confine, "_bwrap", lambda: None)
        node = tmp_path / "profile" / "node.exe"
        node.parent.mkdir()
        node.write_bytes(b"node")
        monkeypatch.setattr(confine_windows.shutil, "which", lambda _name, path=None: str(node))

    def icacls(self, folder, verb, what):
        if self.fails:
            return False
        rows = self.rights.setdefault(str(folder), [])
        if verb == "/grant":
            rows.append(what)
        else:
            rows[:] = [row for row in rows if not row.startswith(what + ":")]
        return True


def test_on_windows_a_container_is_given_the_workspace_with_the_trust_and_loses_it_with_the_trust(tmp_path, monkeypatch):
    windows = Windows(monkeypatch, tmp_path)
    tools, root, other = tmp_path / "tools", tmp_path / "ws", tmp_path / "other"
    for folder in (root, other):
        (folder / ".git").mkdir(parents=True)
    modules = tools / "node" / "pyright" / "node_modules"
    (modules / ".bin").mkdir(parents=True)
    (modules / "pyright").mkdir()
    (modules / "pyright" / "package.json").write_text('{"bin": {"pyright-langserver": "server.js"}}')
    (modules / "pyright" / "server.js").write_text("")
    program = modules / ".bin" / "pyright-langserver.cmd"
    program.write_text("")
    manager = LspManager(tools=tools, search_path="", trust_file=tmp_path / "trust.json")

    asyncio.run(manager.trust_workspace(root))
    asyncio.run(manager.trust_workspace(other))
    [mine], [its] = windows.rights[str(root)], windows.rights[str(other)]
    assert mine.endswith(":(OI)(CI)(RX)") and mine != its                      # one container for each workspace
    for _ in range(2):
        argv, _env, isolation, state = manager._argv(BY_ID["pyright"], str(program), root)
        assert isolation == "appcontainer" and len(windows.rights[str(root)]) == 1      # written once
    asked = json.loads(argv[-1])
    assert asked["argv"][0] == str(tools / "runtime" / "node.exe")
    assert asked["argv"][-4:] == ["--require", str(tools / "runtime" / "appcontainer.cjs"),
                                  str(modules / "pyright" / "server.js"), "--stdio"]
    assert (tools / "runtime" / "appcontainer.cjs").is_file()
    assert asked["container"] == confine_windows.container_name(root) and asked["cwd"] == str(state)
    assert windows.rights[str(state)] == [mine.replace("(RX)", "(M)")]
    assert windows.rights[str(tools / "node")] == windows.rights[str(tools / "runtime")] == ["*S-1-15-2-1:(OI)(CI)(RX)"]

    asyncio.run(manager.revoke_workspace(root))
    assert windows.rights[str(root)] == windows.rights[str(state)] == [] and windows.rights[str(other)] == [its]
    assert windows.forgotten == [asked["container"]]
    # What cannot be held is refused with its reason: a server of the PATH, an installer, a folder that is not the owner's.
    for argv, more, reason in ((["C:/bin/pylsp.exe"], {}, "server_not_installed_by_nerva"),
                               ([str(program)], {"network": True}, "no_sandboxed_installer")):
        with pytest.raises(confine.ConfinementRefused, match=reason):
            confine.wrap(argv, root=root, state_dir=state, tools=tools, **more)
    with pytest.raises(install.InstallRefused, match="no_sandboxed_installer"):      # before anybody is asked
        install.request_install(SimpleNamespace(), "pylsp")
    windows.fails = True
    with pytest.raises(lsp_manager.LspError, match="workspace_permission_refused"):
        asyncio.run(manager.trust_workspace(root))
    assert not manager.trust.trusted(root)


_APPCONTAINER_SERVER = r"""
const cp = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');

let buf = Buffer.alloc(0);
const waiters = new Map();
let nextId = 0;
let rootPath = '';
let ready = false;
const pending = [];

function send(msg) {
  const body = Buffer.from(JSON.stringify({ jsonrpc: '2.0', ...msg }), 'utf8');
  process.stdout.write('Content-Length: ' + body.length + '\r\n\r\n');
  process.stdout.write(body);
}

function ask(method, params) {
  const id = ++nextId;
  return new Promise((resolve) => {
    waiters.set(id, resolve);
    send({ id, method, params });
  });
}

function flush() {
  if (!ready) return;
  while (pending.length) {
    const doc = pending.shift();
    const bad = doc.text.includes('BAD');
    const diagnostics = bad ? [{
      range: { start: { line: 0, character: 0 }, end: { line: 0, character: 3 } },
      severity: 1, source: 'probe', message: 'type mismatch',
    }] : [];
    send({ method: 'textDocument/publishDiagnostics', params: { uri: doc.uri, version: doc.version, diagnostics } });
  }
}

async function handle(msg) {
  if (!msg.method && waiters.has(msg.id)) {
    const fn = waiters.get(msg.id);
    waiters.delete(msg.id);
    fn(msg.result);
    return;
  }
  if (msg.method === 'initialize') {
    rootPath = msg.params.rootPath;
    send({ id: msg.id, result: { capabilities: { textDocumentSync: 1 } } });
  } else if (msg.method === 'initialized') {
    await Promise.all([
      ask('workspace/configuration', { items: [{ section: 'python' }] }),
      ask('workspace/configuration', { items: [{ section: 'python.analysis' }] }),
      ask('workspace/configuration', { items: [{ section: 'pyright' }] }),
    ]);
    const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'pyright-'));
    fs.rmdirSync(tempDir);
    const realRoot = fs.realpathSync(rootPath);
    const realRootAsync = await fs.promises.realpath(rootPath);
    let secretResolved = false;
    try {
      fs.realpathSync(path.join(path.dirname(rootPath), 'secret.txt'));
      secretResolved = true;
    } catch {}
    let execCode = '';
    try {
      cp.execFileSync('python', ['-c', 'import sys; print(sys.path)'], { encoding: 'utf8' });
    } catch (err) {
      execCode = err && err.code || '';
    }
    const syncRes = cp.spawnSync('python', ['-c', 'print(1)']);
    const asyncCode = await new Promise((resolve) => {
      const child = cp.spawn('python', ['-c', 'print(1)']);
      child.on('error', (err) => resolve(err && err.code || ''));
    });
    fs.writeFileSync('checks.json', JSON.stringify({
      realMatch: realRoot.toLowerCase() === rootPath.toLowerCase() && realRootAsync === realRoot,
      secretResolved,
      execCode,
      syncCode: syncRes.error && syncRes.error.code || '',
      asyncCode,
    }), 'utf8');
    ready = true;
    flush();
  } else if (msg.method === 'textDocument/didOpen' || msg.method === 'textDocument/didChange') {
    const doc = msg.params.textDocument;
    const text = msg.method === 'textDocument/didOpen' ? doc.text : msg.params.contentChanges.at(-1).text;
    pending.push({ uri: doc.uri, version: doc.version, text });
    flush();
  } else if (msg.method === 'shutdown') {
    send({ id: msg.id, result: null });
  } else if (msg.method === 'exit') {
    process.exit(0);
  }
}

process.stdin.on('data', (chunk) => {
  buf = Buffer.concat([buf, chunk]);
  while (true) {
    const end = buf.indexOf('\r\n\r\n');
    if (end === -1) break;
    const match = /content-length:\s*(\d+)/i.exec(buf.slice(0, end).toString('ascii'));
    const len = Number(match[1]);
    if (buf.length < end + 4 + len) break;
    const body = JSON.parse(buf.slice(end + 4, end + 4 + len).toString('utf8'));
    buf = buf.slice(end + 4 + len);
    handle(body).catch((err) => {
      try { fs.writeFileSync('crash.txt', String(err && err.stack || err), 'utf8'); } catch {}
      process.exit(1);
    });
  }
});
"""


@pytest.mark.skipif(not confine_windows.available(), reason="needs a working Windows AppContainer")
async def test_on_windows_a_node_server_in_an_appcontainer_survives_pyrights_startup_probes(monkeypatch):
    import shutil
    import tempfile

    # Place the workspace and tools under Path.home() (like test_h055_lsp_native.py) rather
    # than RUNNER_TEMP (D:\a\_temp on GitHub Actions Windows runners, where AppContainers
    # lack traverse access above the ephemeral scratch mount).
    base = Path(tempfile.mkdtemp(prefix="nerva-h055-probe-", dir=Path.home())).resolve()
    monkeypatch.setenv("JARVIS_LSP", "1")
    monkeypatch.delenv("JARVIS_LSP_REQUIRE_SANDBOX", raising=False)
    root = (base / "shop").resolve()
    (root / ".git").mkdir(parents=True)
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    (base / "secret.txt").write_text("the owner's", encoding="utf-8")
    tools = (base / "tools").resolve()
    modules = tools / "node" / "pyright" / "node_modules"
    (modules / "pyright").mkdir(parents=True)
    (modules / "pyright" / "package.json").write_text('{"bin": {"pyright-langserver": "server.js"}}', encoding="utf-8")
    (modules / "pyright" / "server.js").write_text(_APPCONTAINER_SERVER, encoding="utf-8", newline="\n")
    npm_fetch._link(modules, "pyright-langserver", npm_fetch.entry_point(modules, "pyright-langserver", "pyright"))
    manager = LspManager(tools=tools, timeout=10.0, search_path="", trust_file=base / "trust.json")
    state_dir = manager.state_dir("pyright", root)
    try:
        await manager.trust_workspace(root)
        client = await manager.client("pyright", root)
        assert client.isolation == "appcontainer"
        uri, version, seq = await client.sync(root / "app.py", "BAD = 1\n", "python")
        try:
            diagnostics = await client.wait_diagnostics(uri, version, seq)
        except Exception as exc:
            crash = (state_dir / "crash.txt").read_text(encoding="utf-8") if (state_dir / "crash.txt").is_file() else ""
            raise AssertionError(f"wait_diagnostics failed ({exc}); crash.txt={crash!r}") from exc
        assert len(diagnostics) == 1 and diagnostics[0]["message"] == "type mismatch"
        checks = json.loads((state_dir / "checks.json").read_text(encoding="utf-8"))
        assert checks == {
            "realMatch": True,
            "secretResolved": False,
            "execCode": "EACCES",
            "syncCode": "EACCES",
            "asyncCode": "EACCES",
        }
        assert await manager.stop() == 1
    finally:
        confine.forget_workspace(root, tools)
        shutil.rmtree(base, ignore_errors=True)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_windows_appcontainer_preload_falls_back_when_volume_root_denies_native_realpath(tmp_path):
    """Windows Server and secondary drives deny GetFinalPathNameByHandleW volume resolution inside an AppContainer."""
    allowed = tmp_path / "shop"
    allowed.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("owner", encoding="utf-8")
    preload = tmp_path / "preload.cjs"
    preload.write_text(confine_windows.PRELOAD_JS, encoding="utf-8", newline="\n")
    probe = tmp_path / "probe.cjs"
    probe.write_text(
        """
        const fs = require('fs');
        const origStatSync = fs.statSync.bind(fs);
        const origStat = fs.stat.bind(fs);
        const allowedPath = process.argv[2];
        const secretPath = process.argv[3];
        const eperm = (syscall, p) => Object.assign(new Error(`${syscall} ${p}`), { code: 'EPERM' });
        fs.realpathSync.native = (p) => { throw eperm('realpath', p); };
        fs.realpath.native = (p, opts, cb) => {
          const done = typeof opts === 'function' ? opts : cb;
          process.nextTick(() => done(eperm('realpath', p)));
        };
        fs.statSync = (p, ...rest) => {
          if (String(p).includes('secret.txt')) throw eperm('stat', p);
          return origStatSync(p, ...rest);
        };
        fs.stat = (p, opts, cb) => {
          const done = typeof opts === 'function' ? opts : cb;
          if (String(p).includes('secret.txt')) return process.nextTick(() => done(eperm('stat', p)));
          return origStat(p, opts, cb);
        };
        require(process.argv[4]);
        (async () => {
          const syncRoot = fs.realpathSync(allowedPath);
          const asyncRoot = await fs.promises.realpath(allowedPath);
          let secretBlocked = false;
          try { fs.realpathSync(secretPath); } catch (e) { secretBlocked = e.code === 'EPERM'; }
          let asyncSecretBlocked = false;
          try { await fs.promises.realpath(secretPath); } catch (e) { asyncSecretBlocked = e.code === 'EPERM'; }
          console.log(JSON.stringify({ syncRoot, asyncRoot, secretBlocked, asyncSecretBlocked }));
        })();
        """,
        encoding="utf-8",
        newline="\n",
    )
    out = subprocess.run(
        [shutil.which("node") or "node", str(probe), str(allowed), str(secret), str(preload)],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    parsed = json.loads(out.stdout.strip())
    assert parsed["syncRoot"].lower() == str(allowed.resolve()).lower()
    assert parsed["asyncRoot"] == parsed["syncRoot"]
    assert parsed["secretBlocked"] is True
    assert parsed["asyncSecretBlocked"] is True

