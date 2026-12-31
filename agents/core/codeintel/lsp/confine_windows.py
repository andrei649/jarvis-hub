"""confine_windows.py — the sandbox of a language server on Windows: an AppContainer in a job.

:mod:`.windows_box` starts the program; this module says what its container may touch. A container sees
only files that name it, so the permission is written on the folders themselves:

* the **workspace**, read-only, when the owner trusts it (``nerva lsp trust``), and taken off again when
  the trust ends. Each workspace has a container of its own, so a server never reads another workspace;
* the server's **state directory**, to write;
* the **server and node**, read-only and for every container: they are public packages. A ``node.exe``
  that lies in the owner's profile is copied beside the servers instead of being opened to containers.

Only a server that Nerva installed itself can start this way (its script is known, and node runs it
directly instead of through a ``.cmd`` file). The programs that install the others, pip and go, are not
run in a container: node's packages need no installer (:mod:`.npm_fetch`).
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import shutil
import subprocess  # nosec B404 — Windows' own icacls and cmd by absolute path, never a shell
import sys
import tempfile
from pathlib import Path

from agents.core.env_config import env_str

logger = logging.getLogger("jarvis.codeintel.lsp")

ALL_CONTAINERS = "S-1-15-2-1"
READ, WRITE = "(OI)(CI)(RX)", "(OI)(CI)(M)"
MAX_PROCESSES = 32
#: node looks at every folder above a file to resolve links; a container may not see those of the owner.
NODE_OPTIONS = ("--preserve-symlinks", "--preserve-symlinks-main")
#: Loaded with ``--require`` before a Node server runs in an AppContainer:
#: 1. Windows rewrites ``TEMP``/``TMP`` in the container to ``%LOCALAPPDATA%\Packages\<name>\AC\Temp``;
#:    restoring them from ``TMPDIR`` points ``os.tmpdir()`` back at ``state_dir\tmp``, which exists and is writable.
#: 2. Node's JS ``fs.realpath``/``realpathSync`` walks ``lstat('C:\\')`` and fails with ``EPERM``;
#:    ``realpath*.native`` uses ``GetFinalPathNameByHandleW``, and when a Windows Server or secondary
#:    volume root denies ``VOLUME_NAME_DOS`` mount resolution inside the container, a verified ``fs.stat``
#:    on the target falls back to ``path.resolve`` only for paths the container is allowed to read.
#: 3. ``libuv``'s Windows pipe helper spins forever on ``CreateNamedPipeW("\\\\?\\pipe\\uv\\...")``
#:    returning ``ERROR_ACCESS_DENIED`` inside an AppContainer (which permits ``\\.\pipe\LOCAL\`` only),
#:    freezing servers like Pyright when they probe ``python`` with ``execFileSync``. Refusing spawns
#:    up front with ``EACCES`` lets the server fall back to its bundled stubs immediately.
PRELOAD_JS = """\
'use strict';
const cp = require('child_process');
const { EventEmitter } = require('events');
const fs = require('fs');
const mod = require('module');
const os = require('os');
const pathMod = require('path');
const { PassThrough } = require('stream');
const { fileURLToPath } = require('url');
const util = require('util');

if (process.env.TMPDIR) {
  process.env.TEMP = process.env.TMP = process.env.TMPDIR;
}
try { fs.mkdirSync(os.tmpdir(), { recursive: true }); } catch {}

function toPathString(p) {
  if (Buffer.isBuffer(p)) return p.toString('utf8');
  if (p && typeof p === 'object' && p.href) return fileURLToPath(p);
  return String(p);
}

function encodeRealpath(resolved, options) {
  const enc = typeof options === 'string' ? options : (options && options.encoding);
  return enc === 'buffer' ? Buffer.from(resolved, 'utf8') : resolved;
}

if (typeof fs.realpathSync === 'function' && typeof fs.realpathSync.native === 'function') {
  const nativeSync = fs.realpathSync.native;
  const safeRealpathSync = (p, options) => {
    try {
      return options === undefined ? nativeSync(p) : nativeSync(p, options);
    } catch (err) {
      if (err && (err.code === 'EPERM' || err.code === 'EACCES')) {
        try {
          fs.statSync(p);
          return encodeRealpath(pathMod.resolve(toPathString(p)), options);
        } catch {}
      }
      throw err;
    }
  };
  safeRealpathSync.native = safeRealpathSync;
  fs.realpathSync = safeRealpathSync;
}
if (typeof fs.realpath === 'function' && typeof fs.realpath.native === 'function') {
  const nativeAsync = fs.realpath.native;
  const safeRealpath = (p, options, callback) => {
    const cb = typeof options === 'function' ? options : callback;
    const opts = typeof options === 'function' ? undefined : options;
    const done = (err, resolved) => {
      if (err && (err.code === 'EPERM' || err.code === 'EACCES')) {
        fs.stat(p, (statErr) => {
          if (statErr) cb(err);
          else cb(null, encodeRealpath(pathMod.resolve(toPathString(p)), opts));
        });
        return;
      }
      cb(err, resolved);
    };
    if (opts === undefined) nativeAsync(p, done);
    else nativeAsync(p, opts, done);
  };
  safeRealpath.native = safeRealpath;
  fs.realpath = safeRealpath;
  if (fs.promises) {
    fs.promises.realpath = (p, options) => new Promise((resolve, reject) => {
      safeRealpath(p, options, (err, resolved) => (err ? reject(err) : resolve(resolved)));
    });
  }
}

function denied(syscall, file, args) {
  const err = new Error(`${syscall} ${file} EACCES`);
  err.errno = -4092;
  err.code = 'EACCES';
  err.syscall = `${syscall} ${file}`;
  err.path = String(file);
  err.spawnargs = Array.isArray(args) ? args.map(String) : [];
  return err;
}

function refusedChild(syscall, file, args, callback) {
  const child = Object.setPrototypeOf(new EventEmitter(), cp.ChildProcess.prototype);
  child.stdin = new PassThrough();
  child.stdout = new PassThrough();
  child.stderr = new PassThrough();
  child.stdio = [child.stdin, child.stdout, child.stderr, null, null];
  child.pid = undefined;
  child.connected = false;
  child.killed = false;
  child.exitCode = null;
  child.signalCode = null;
  child.spawnfile = String(file);
  child.spawnargs = [String(file), ...(Array.isArray(args) ? args.map(String) : [])];
  child.kill = () => false;
  child.send = () => false;
  child.disconnect = () => {};
  child.ref = () => child;
  child.unref = () => child;
  const err = denied(syscall, file, args);
  process.nextTick(() => {
    child.stdout.end();
    child.stderr.end();
    if (typeof callback === 'function') {
      callback(err, '', '');
      if (child.listenerCount('error') > 0) child.emit('error', err);
    } else {
      child.emit('error', err);
    }
  });
  return child;
}

cp.spawn = (file, args) => refusedChild('spawn', file, Array.isArray(args) ? args : []);
cp.fork = (modulePath, args) => refusedChild('spawn', process.execPath, [modulePath, ...(Array.isArray(args) ? args : [])]);
cp.execFile = (file, args, options, callback) => {
  const cb = typeof callback === 'function' ? callback
    : typeof options === 'function' ? options
    : typeof args === 'function' ? args : null;
  return refusedChild('spawn', file, Array.isArray(args) ? args : [], cb);
};
cp.execFile[util.promisify.custom] = (file, args) => Promise.reject(denied('spawn', file, Array.isArray(args) ? args : []));
cp.exec = (command, options, callback) => {
  const cb = typeof options === 'function' ? options : typeof callback === 'function' ? callback : null;
  return refusedChild('spawn', command, [], cb);
};
cp.exec[util.promisify.custom] = (command) => Promise.reject(denied('spawn', command, []));
cp.spawnSync = (file, args) => {
  const list = Array.isArray(args) ? args : [];
  return { pid: 0, output: [null, null, null], stdout: null, stderr: null, status: null, signal: null,
           error: denied('spawnSync', file, list) };
};
cp.execFileSync = (file, args) => {
  const res = cp.spawnSync(file, args);
  throw Object.assign(res.error, res);
};
cp.execSync = (command) => {
  const res = cp.spawnSync(command, []);
  throw Object.assign(res.error, res);
};

if (typeof mod.syncBuiltinExports === 'function') mod.syncBuiltinExports();
"""


class NotBoxable(RuntimeError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _system32(name: str) -> str:
    return str(Path(env_str("SYSTEMROOT", r"C:\Windows") or r"C:\Windows") / "System32" / name)


def container_name(root: Path) -> str:
    return "Nerva.LanguageServer." + hashlib.sha256(os.path.normcase(str(root)).encode("utf-8")).hexdigest()[:32]


def _icacls(folder: Path, *change: str) -> bool:
    done = subprocess.run([_system32("icacls.exe"), str(folder), *change, "/Q"],  # nosec B603
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          timeout=600, check=False)
    return done.returncode == 0


def _grants(tools: Path, container: str) -> Path:
    return tools / "containers" / container


def _give(tools: Path, container: str, sid: str, folder: Path, rights: str) -> None:
    """Once for each folder: written again it would go through every file below it each time."""
    record = _grants(tools, container)
    line = f"{sid} {rights} {folder}"
    known = record.read_text(encoding="utf-8").splitlines() if record.is_file() else []
    if line in known:
        return
    if not _icacls(folder, "/grant", f"*{sid}:{rights}"):
        raise NotBoxable("workspace_permission_refused")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("\n".join([*known, line]) + "\n", encoding="utf-8")


def allow_workspace(root: Path, tools: Path) -> None:
    from . import windows_box

    name = container_name(root)
    _give(tools, name, windows_box.sid_text(name), root, READ)


def forget_workspace(root: Path, tools: Path) -> None:
    """Take back every permission of the workspace's container, then the container itself."""
    from . import windows_box

    name = container_name(root)
    record = _grants(tools, name)
    if not record.is_file():
        return
    for line in record.read_text(encoding="utf-8").splitlines():
        sid, _, rest = line.partition(" ")
        folder = Path(rest.partition(" ")[2])
        if folder.is_dir() and not _icacls(folder, "/remove", f"*{sid}"):
            logger.warning("a language server's permission on %s could not be taken back", folder)
    windows_box.forget(name)
    record.unlink(missing_ok=True)


def _node(tools: Path) -> Path:
    found = shutil.which("node")
    if found is None:
        raise NotBoxable("node_missing")
    node = Path(found).resolve()
    programs = [Path(folder) for name in ("ProgramFiles", "ProgramW6432", "SYSTEMROOT") if (folder := env_str(name, ""))]
    if any(folder in node.parents for folder in programs):
        return node                                    # Windows lets every container read these
    copy = tools / "runtime" / "node.exe"
    if not copy.is_file() or (copy.stat().st_size, copy.stat().st_mtime_ns) != (node.stat().st_size, node.stat().st_mtime_ns):
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(node, copy)
    return copy


def _script(binary: Path) -> Path:
    """The script behind a ``.cmd`` that Nerva's own install wrote."""
    from .npm_fetch import FetchFailed, entry_point

    modules = binary.parent.parent
    if binary.parent.name != ".bin" or modules.name != "node_modules" or modules.parent.parent.name != "node":
        raise NotBoxable("server_not_installed_by_nerva")
    try:
        return entry_point(modules, binary.stem, modules.parent.name)
    except (FetchFailed, OSError, ValueError):
        raise NotBoxable("server_not_installed_by_nerva") from None


def _box(asked: dict) -> list[str]:
    text = json.dumps(asked)
    if getattr(sys, "frozen", False):
        return [sys.executable, "--nerva-windows-box", text]
    return [sys.executable, "-I", str(Path(__file__).with_name("windows_box.py")), text]


def _preload(tools: Path) -> Path:
    target = tools / "runtime" / "appcontainer.cjs"
    if not target.is_file() or target.read_text(encoding="utf-8") != PRELOAD_JS:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(PRELOAD_JS, encoding="utf-8", newline="\n")
    return target


def command(argv: list[str], *, root: Path, state_dir: Path, tools: Path, memory: int) -> list[str]:
    """The argv that starts a server Nerva installed inside *root*'s container."""
    from . import windows_box

    script = _script(Path(argv[0]))
    node = _node(tools)
    preload = _preload(tools)
    name = container_name(root)
    sid = windows_box.sid_text(name)
    _give(tools, "all", ALL_CONTAINERS, tools / "node", READ)
    _give(tools, "all", ALL_CONTAINERS, preload.parent, READ)
    if tools in node.parents and node.parent != preload.parent:
        _give(tools, "all", ALL_CONTAINERS, node.parent, READ)
    _give(tools, name, sid, state_dir, WRITE)
    _give(tools, name, sid, root, READ)
    return _box({"container": name, "argv": [str(node), *NODE_OPTIONS, "--require", str(preload), str(script), *argv[1:]],
                 "cwd": str(state_dir), "memory": memory, "processes": MAX_PROCESSES})


@functools.lru_cache(maxsize=1)
def available() -> bool:
    """A program starts in a container here, and one in it cannot read a file of the owner."""
    if sys.platform != "win32":
        return False
    from . import windows_box

    name = "Nerva.LanguageServer.try"
    with tempfile.TemporaryDirectory() as folder:
        secret = Path(folder) / "secret.txt"
        secret.write_text("x", encoding="utf-8")

        def code(*words: str) -> int:
            asked = {"container": name, "argv": [_system32("cmd.exe"), "/d", "/c", *words], "cwd": _system32(""),
                     "memory": 256 * 1024 * 1024, "processes": 4}
            return subprocess.run(_box(asked), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,  # nosec B603
                                  stderr=subprocess.DEVNULL, timeout=60, check=False,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode

        try:
            works = code("exit", "7") == 7 and code("type", str(secret)) == 1
        except (OSError, subprocess.SubprocessError):
            works = False
        finally:
            windows_box.forget(name)
    if not works:
        logger.warning("an AppContainer does not hold a program on this computer; no language server will start")
    return works


__all__ = ["NotBoxable", "allow_workspace", "available", "command", "container_name", "forget_workspace"]
