"""client.py — one language server process speaking LSP (JSON-RPC 2.0 over stdio).

Bounded on every axis the server controls: a frame's header block and body size, the
number of diagnostics kept per document, the number of documents tracked, the time
every request may take. The server is third-party code, so what it may ask of us is
narrow too: every server→client request is answered with an empty result or a
refusal (``workspace/applyEdit`` is always refused — a language server never edits
the owner's files), and diagnostics for a document outside the workspace root are
dropped on arrival.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import logging
import os
import re
import signal
import subprocess  # nosec B404 — fixed cmd/taskkill argv on Windows, never a shell
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from agents.core.env_config import env_str

from .confine import SANDBOXES

logger = logging.getLogger("jarvis.codeintel.lsp")

MAX_HEADER_BYTES = 8 * 1024
MAX_FRAME_BYTES = 8 * 1024 * 1024
MAX_DIAGNOSTICS_PER_DOC = 1000
MAX_TRACKED_DOCS = 2000
#: Documents kept open at once. An open document hides its file from the server, so each one
#: is compared with the disk before an edit; the least recently edited one is closed.
MAX_OPEN_DOCS = 20
#: Files whose last reported diagnostics are remembered.
MAX_TOLD = 200
MAX_DEFINITIONS = 50
#: Files changed behind the server's back that are named to it one by one.
MAX_DISK_CHANGES = 500
#: How long a push without a version must stay quiet before it counts as settled.
SETTLE_SECONDS = 0.35
#: The end-of-check mark (:meth:`LspClient._mark_end`): one unknown name, and no library to load.
_END_TEXT = '/// <reference no-default-lib="true"/>\nexport {{}};\nnerva_end_of_check_{n};\n'
_DRIVE = re.compile(r"/[A-Za-z]:/")
_END_NAME = re.compile(r"\bnerva_end_of_check_(\d+)\b")


class LspError(RuntimeError):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def path_to_uri(path: Path) -> str:
    return path.resolve().as_uri()


def uri_to_path(uri: object) -> Path | None:
    if not isinstance(uri, str):
        return None
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        return None
    try:
        raw = unquote(parsed.path)
        if os.name == "nt":
            # Servers built on VS Code's library write the drive as ``/c%3A/``.
            raw = raw[1:] if _DRIVE.match(raw) else url2pathname(parsed.path)
        return Path(raw).resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def encode(message: dict) -> bytes:
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body


async def read_frame(reader: asyncio.StreamReader) -> dict | None:
    """One message, or None at end of stream. A malformed or oversized frame raises."""
    length: int | None = None
    seen = 0
    while True:
        line = await reader.readline()
        if not line:
            return None
        seen += len(line)
        if seen > MAX_HEADER_BYTES:
            raise LspError("frame_header_too_large")
        text = line.decode("ascii", "replace").strip()
        if not text:
            if length is None:
                continue   # stray blank line before a header block
            break
        name, _, value = text.partition(":")
        if name.strip().lower() == "content-length":
            try:
                length = int(value.strip())
            except ValueError:
                raise LspError("bad_content_length") from None
    if length < 0 or length > MAX_FRAME_BYTES:
        raise LspError("frame_too_large")
    body = await reader.readexactly(length)
    message = json.loads(body.decode("utf-8"))
    if not isinstance(message, dict):
        raise LspError("bad_frame")
    return message


class _DocState:
    __slots__ = ("version", "text", "published_version", "diagnostics", "seq", "at", "end", "language")

    def __init__(self) -> None:
        self.language = ""
        self.version = 0
        self.text: str | None = None
        self.published_version: int | None = None
        self.diagnostics: list[dict] = []
        self.seq = 0
        self.at = 0.0
        self.end = 0


async def _spawn_held(*argv: str, **kwargs: Any) -> asyncio.subprocess.Process:
    from agents.core.security import child_network

    process, _network = await child_network.start("lsp", argv, **kwargs)
    return process


class LspClient:
    """A started server. Use :meth:`start`, then :meth:`diagnostics`, then :meth:`stop`."""

    def __init__(self, server_id: str, argv: list[str], *, root: Path, env: dict[str, str],
                 isolation: str, preexec: Callable[[], None] | None = None,
                 timeout: float = 10.0, cwd: Path | None = None,
                 init_options: dict | None = None, settings: dict | None = None,
                 end_mark: Path | None = None) -> None:
        self.server_id = server_id
        self.argv = list(argv)
        self.root = root.resolve()
        self.env = env
        self.isolation = isolation
        self._preexec = preexec
        self.timeout = timeout
        #: Where the process runs: its private state directory, not the workspace.
        self.cwd = cwd
        self.init_options = dict(init_options or {})
        self.settings = dict(settings or {})
        #: A document that exists only in the server, outside the workspace (see :meth:`_mark_end`).
        self.end_mark = end_mark.resolve() if end_mark is not None else None
        self._end_sent = 0
        self._end_seen = 0
        self._end_lock: asyncio.Lock | None = None
        self.proc: asyncio.subprocess.Process | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.started_at = 0.0
        self.last_used = 0.0
        self.state = "new"
        self.error = ""
        self.capabilities: dict = {}
        self.served = 0
        self.publishes = 0
        self.timeouts = 0
        self._next_id = 0
        self._versions = 0   # one count for all documents: a reopened one never repeats a version
        self._pending: dict[int, asyncio.Future] = {}
        self._docs: dict[str, _DocState] = {}
        self._publish: asyncio.Condition | None = None   # created on start (loop-bound)
        self._reader_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._write_lock: asyncio.Lock | None = None
        self.doc_locks: dict[str, asyncio.Lock] = {}
        self._published_at = 0.0
        #: uri → the text and diagnostics of the last report about that file.
        self.told: dict[str, tuple[str, list[dict]]] = {}
        #: Files a rollback or a delete changed; filled from any thread, read on the client's loop.
        self.disk_changes: collections.deque[Path] = collections.deque(maxlen=MAX_DISK_CHANGES)

    # ── lifecycle ────────────────────────────────────────────────────────────

    @property
    def pid(self) -> int | None:
        return self.proc.pid if self.proc is not None else None

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None and self.state == "ready"

    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._publish = asyncio.Condition()
        self._write_lock = asyncio.Lock()
        self._end_lock = asyncio.Lock()
        self.state = "starting"
        kwargs: dict[str, Any] = {"start_new_session": True} if os.name == "posix" else {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        if self._preexec is not None:
            kwargs["preexec_fn"] = self._preexec
        spawn_argv = list(self.argv)
        if os.name == "nt" and spawn_argv and Path(spawn_argv[0]).suffix.lower() in {".cmd", ".bat"}:
            sysroot = env_str("SYSTEMROOT", r"C:\Windows") or r"C:\Windows"
            cmd_exe = str(Path(sysroot) / "System32" / "cmd.exe")
            spawn_argv = [cmd_exe, "/d", "/c", *spawn_argv]
        try:
            # H645: a sandbox gives the server no network at all; without one the server is held to
            # the owner's network lists like any other program.
            spawn = asyncio.create_subprocess_exec if self.isolation in SANDBOXES else _spawn_held
            self.proc = await spawn(  # nosec B603 — argv list, no shell
                *spawn_argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=str(self.cwd or self.root), env=self.env, limit=MAX_HEADER_BYTES,
                **kwargs)
        except OSError as exc:
            detail = getattr(exc, "reason", None) or type(exc).__name__
            self.state, self.error = "broken", f"spawn_failed:{detail}"
            raise LspError("spawn_failed", detail) from None
        self.started_at = self.last_used = time.time()
        self._reader_task = asyncio.create_task(self._read_loop())
        self._stderr_task = asyncio.create_task(self._drain_stderr())
        root_uri = path_to_uri(self.root)
        try:
            result = await self.request("initialize", {
                # A server that is given a process id exits once it cannot find that process
                # (vscode-languageserver looks every 3 s). In a sandbox it cannot see the hub, so
                # there the answer is null: bwrap's --die-with-parent, the job on Windows or the end
                # of its input (macOS) ends the server.
                "processId": None if self.isolation in SANDBOXES else os.getpid(),
                "clientInfo": {"name": "nerva"},
                "rootUri": root_uri,
                "rootPath": str(self.root),
                "workspaceFolders": [{"uri": root_uri, "name": self.root.name or "workspace"}],
                "capabilities": {
                    "textDocument": {
                        "synchronization": {"didSave": False, "dynamicRegistration": False},
                        "publishDiagnostics": {"versionSupport": True, "relatedInformation": False},
                    },
                    "workspace": {"workspaceFolders": True, "configuration": True},
                    "window": {"workDoneProgress": False},
                },
                "initializationOptions": self.init_options,
            })
            self.capabilities = dict((result or {}).get("capabilities") or {}) if isinstance(result, dict) else {}
            await self.notify("initialized", {})
            if self.settings:
                await self.notify("workspace/didChangeConfiguration", {"settings": self.settings})
        except BaseException:
            await self.kill()
            self.state = "broken"
            self.error = self.error or "initialize_failed"
            raise
        self.last_used = time.time()
        self.state = "ready"

    async def stop(self) -> None:
        """Polite shutdown (bounded), then the whole process group is killed."""
        if self.proc is not None and self.proc.returncode is None and self.state == "ready":
            with contextlib.suppress(Exception):
                await self.request("shutdown", None, timeout=2.0)
                await self.notify("exit", None)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.proc.wait(), 2.0)
        await self.kill()
        self.state = "stopped"

    async def kill(self) -> None:
        proc = self.proc
        if proc is not None and proc.returncode is None:
            kill_group(proc.pid)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 3.0)
        for task in (self._reader_task, self._stderr_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task
        if proc is not None:
            transport = getattr(proc, "_transport", None)
            if transport is not None:
                with contextlib.suppress(BaseException):
                    transport.close()
        for future in self._pending.values():
            if not future.done():
                future.set_exception(LspError("server_exited"))
        self._pending.clear()

    # ── wire ─────────────────────────────────────────────────────────────────

    async def _send(self, message: dict) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise LspError("server_exited")
        if self._write_lock is None:
            raise LspError("not_started")
        try:
            async with asyncio.timeout(self.timeout):
                async with self._write_lock:
                    proc.stdin.write(encode(message))
                    await proc.stdin.drain()
        except (ConnectionError, BrokenPipeError):
            raise LspError("server_exited") from None
        except TimeoutError:
            # It no longer reads what it is sent: nothing it says later can be about this text.
            self.timeouts += 1
            self.state, self.error = "exited", "stopped_reading"
            kill_group(proc.pid)
            raise LspError("timeout", "send") from None

    async def request(self, method: str, params: Any, *, timeout: float | None = None) -> Any:
        self._next_id += 1
        ident = self._next_id
        future = asyncio.get_running_loop().create_future()
        self._pending[ident] = future
        try:
            await self._send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
            return await asyncio.wait_for(future, self.timeout if timeout is None else timeout)
        except TimeoutError:
            raise LspError("timeout", method) from None
        finally:
            self._pending.pop(ident, None)

    async def notify(self, method: str, params: Any) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def _drain_stderr(self) -> None:
        stream = self.proc.stderr if self.proc is not None else None
        if stream is None:
            return
        with contextlib.suppress(Exception):
            while await stream.read(65536):
                pass   # discarded: a server's log is neither shown nor stored

    async def _read_loop(self) -> None:
        if self.proc is None or self.proc.stdout is None:
            return
        try:
            while True:
                message = await read_frame(self.proc.stdout)
                if message is None:
                    break
                await self._dispatch(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — a misbehaving server is cut off, not trusted
            self.error = f"protocol:{getattr(exc, 'reason', type(exc).__name__)}"
            logger.info("language server %s sent a bad frame (%s); stopping it", self.server_id, self.error)
            if self.proc.returncode is None:
                kill_group(self.proc.pid)
        if self.state == "ready":
            self.state = "exited"
        for future in self._pending.values():
            if not future.done():
                future.set_exception(LspError("server_exited"))
        if self._publish is not None:
            async with self._publish:
                self._publish.notify_all()

    async def _dispatch(self, message: dict) -> None:
        method = message.get("method")
        if "id" in message and method is None:
            future = self._pending.get(message.get("id"))  # type: ignore[arg-type]
            if future is not None and not future.done():
                if "error" in message:
                    error = message.get("error") or {}
                    future.set_exception(LspError("server_error", str(error.get("message", ""))[:200]
                                                  if isinstance(error, dict) else ""))
                else:
                    future.set_result(message.get("result"))
            return
        if "id" in message and isinstance(method, str):
            await self._answer(message["id"], method, message.get("params"))
            return
        if method == "textDocument/publishDiagnostics":
            await self._on_diagnostics(message.get("params"))

    async def _answer(self, ident: Any, method: str, params: Any) -> None:
        if method == "workspace/configuration":
            items = params.get("items") if isinstance(params, dict) else None
            result: Any = [self._section(item.get("section") if isinstance(item, dict) else None)
                           for item in (items if isinstance(items, list) else [])]
            reply = {"jsonrpc": "2.0", "id": ident, "result": result}
        elif method in ("client/registerCapability", "client/unregisterCapability",
                        "window/workDoneProgress/create", "window/showMessageRequest",
                        "workspace/workspaceFolders"):
            result = [{"uri": path_to_uri(self.root), "name": self.root.name or "workspace"}] \
                if method == "workspace/workspaceFolders" else None
            reply = {"jsonrpc": "2.0", "id": ident, "result": result}
        else:   # workspace/applyEdit and everything else: refused
            reply = {"jsonrpc": "2.0", "id": ident,
                     "error": {"code": -32601, "message": "not supported by this client"}}
        with contextlib.suppress(LspError):
            await self._send(reply)

    def _section(self, section: object) -> Any:
        """Nerva's own settings for a ``workspace/configuration`` section (dotted), else None."""
        if not isinstance(section, str) or not section:
            return None
        node: Any = self.settings
        for part in section.split("."):
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return node

    def _inside_root(self, path: Path | None) -> bool:
        return path is not None and (path == self.root or self.root in path.parents)

    async def _on_diagnostics(self, params: Any) -> None:
        if not isinstance(params, dict):
            return
        uri = params.get("uri")
        path = uri_to_path(uri)
        diagnostics = params.get("diagnostics")
        if self.end_mark is not None and path == self.end_mark:
            await self._on_end_mark(diagnostics)
            return
        if path is None or not self._inside_root(path):
            return   # path confinement: nothing outside the workspace is kept
        uri = path_to_uri(path)              # one spelling: a server may escape other characters than we do
        if not isinstance(diagnostics, list):
            return
        state = self._docs.get(uri)
        if state is None:
            if len(self._docs) >= MAX_TRACKED_DOCS:
                return
            state = self._docs[uri] = _DocState()
        version = params.get("version")
        state.published_version = version if isinstance(version, int) and not isinstance(version, bool) else None
        state.diagnostics = [d for d in diagnostics[:MAX_DIAGNOSTICS_PER_DOC] if isinstance(d, dict)]
        state.seq += 1
        state.at = self._published_at = time.monotonic()
        self.publishes += 1
        if self._publish is None:
            return
        async with self._publish:
            self._publish.notify_all()

    async def _mark_end(self) -> int:
        """Ask for a mark that comes after every diagnostic of the documents sent so far.

        typescript-language-server names no version, publishes one file's answer in up to three
        parts that can lie seconds apart, and publishes nothing when a clean file stays clean, so
        neither a push nor a silence says that the check is over. It checks its open files one
        after another, first those that changed, in the order they changed, then all the others:
        a small document changed right after the file is reported once that file's check is over.
        """
        if self.end_mark is None or self._end_lock is None:
            return 0
        uri = path_to_uri(self.end_mark)
        async with self._end_lock:
            waiting = self._end_seen < self._end_sent
            self._end_sent += 1
            text = _END_TEXT.format(n=self._end_sent)
            if self._end_sent > 1 and not waiting:
                await self.notify("textDocument/didChange", {
                    "textDocument": {"uri": uri, "version": self._end_sent},
                    "contentChanges": [{"text": text}]})
                return self._end_sent
            if waiting:
                # A check that was not over starts again, and its file would now come after the
                # changed ones. Closing a document queues every open file; opened again, the mark
                # is the last. Not done each time: the answer then waits for all the open files.
                await self.notify("textDocument/didClose", {"textDocument": {"uri": uri}})
            await self.notify("textDocument/didOpen", {"textDocument": {
                "uri": uri, "languageId": "typescript", "version": self._end_sent, "text": text}})
            return self._end_sent

    async def _on_end_mark(self, diagnostics: object) -> None:
        for item in diagnostics if isinstance(diagnostics, list) else []:
            found = _END_NAME.search(str(item.get("message"))) if isinstance(item, dict) else None
            if found:
                self._end_seen = max(self._end_seen, min(int(found.group(1)), self._end_sent))
        if self._publish is not None:
            async with self._publish:
                self._publish.notify_all()

    # ── documents ────────────────────────────────────────────────────────────

    def doc_lock(self, uri: str) -> asyncio.Lock:
        lock = self.doc_locks.get(uri)
        if lock is None:
            lock = self.doc_locks[uri] = asyncio.Lock()
        return lock

    async def sync(self, path: Path, text: str, language_id: str) -> tuple[str, int, int]:
        """Open or change *path* to *text*; ``(uri, version, publish seq before)``."""
        if not self._inside_root(path.resolve()):
            raise LspError("outside_workspace")
        uri = path_to_uri(path)
        state = self._docs.get(uri)
        if state is None:
            if len(self._docs) >= MAX_TRACKED_DOCS:
                raise LspError("too_many_documents")
            state = self._docs[uri] = _DocState()
        seq = state.seq
        state.language = language_id
        self._docs[uri] = self._docs.pop(uri)          # last in the dict: the most recently edited
        await self._close_oldest(keep=uri)
        self._versions += 1
        state.version = self._versions
        self.last_used = time.time()
        if state.text is None:
            await self.notify("textDocument/didOpen", {"textDocument": {
                "uri": uri, "languageId": language_id, "version": state.version, "text": text}})
        else:
            await self.notify("textDocument/didChange", {
                "textDocument": {"uri": uri, "version": state.version},
                "contentChanges": [{"text": text}]})
        state.text = text
        state.end = await self._mark_end()
        return uri, state.version, seq

    async def definition(self, path: Path, line: int, character: int) -> list[tuple[str, dict]]:
        """``(uri, range)`` of where the name at a position of an open document is defined. *line* and
        *character* count from 0, the latter in UTF-16 units."""
        found = await self.request("textDocument/definition", {
            "textDocument": {"uri": path_to_uri(path)}, "position": {"line": line, "character": character}})
        self.last_used = time.time()
        rows = found if isinstance(found, list) else [found]
        places = []
        for row in rows[:MAX_DEFINITIONS]:
            if not isinstance(row, dict):
                continue
            uri = row.get("uri") or row.get("targetUri")              # a Location or a LocationLink
            span = row.get("range") or row.get("targetSelectionRange") or row.get("targetRange")
            if isinstance(uri, str) and isinstance(span, dict):
                places.append((uri, span))
        return places

    # ── the disk and the other open documents (H597) ──────────────────────────

    def _open(self, *, but: str = "") -> list[str]:
        return [uri for uri, state in self._docs.items() if state.text is not None and uri != but]

    def _busy(self, uri: str) -> bool:
        lock = self.doc_locks.get(uri)
        return lock is not None and lock.locked()

    async def close(self, uri: str) -> None:
        """Stop holding *uri* open: from here on the server reads that file from the disk."""
        state = self._docs.pop(uri, None)
        if not self._busy(uri):
            self.doc_locks.pop(uri, None)
        if state is not None and state.text is not None:
            await self.notify("textDocument/didClose", {"textDocument": {"uri": uri}})

    async def _close_oldest(self, *, keep: str) -> None:
        rows = self._open(but=keep)
        for uri in rows[: max(0, len(rows) + 1 - MAX_OPEN_DOCS)]:
            if not self._busy(uri):
                await self.close(uri)

    async def refresh_from_disk(self) -> bool:
        """Make the server see the files as they are now.

        A server believes the text of an open document over the disk. After a rollback, a
        delete, a branch change or the owner's own edit that text is old, and what the server
        says of every file that uses it is wrong. So each open document that differs from its
        file is closed, and it and the files in :attr:`disk_changes` are named as changed.
        True when there was one. A file that is neither open nor in there can change unseen:
        no server here is told of what other programs do to it, and pyright does not look itself.
        """
        held = {uri: self._docs[uri].text or "" for uri in self._open() if not self._busy(uri)}
        stale = await asyncio.to_thread(lambda: [uri for uri, text in held.items() if not _same_on_disk(uri, text)])
        changed: dict[str, None] = {}
        while self.disk_changes:
            path = self.disk_changes.popleft()
            if self._inside_root(path):
                changed[path_to_uri(path)] = None
        for uri in stale:
            state = self._docs.get(uri)
            if self._busy(uri) or state is None or (state.text or "") != held[uri]:
                continue            # an edit took it up while the files were read, and sends its new text
            await self.close(uri)
            changed[uri] = None
        await self.files_changed(list(changed))
        return bool(changed)

    async def files_changed(self, uris: list[str], *, created: bool = False) -> None:
        events: list[dict] = []
        for uri in uris:
            path = uri_to_path(uri)
            if path is None:
                continue
            if created or path.exists():
                # 1 created, 2 changed: a file that a rollback brought back is both, by server.
                events += [{"uri": uri, "type": 1}] + ([] if created else [{"uri": uri, "type": 2}])
            else:
                events.append({"uri": uri, "type": 3})
        if events:
            await self.notify("workspace/didChangeWatchedFiles", {"changes": events})

    def tell(self, uri: str, text: str, diagnostics: list[dict]) -> None:
        """Remember what a report said of *uri*: only what it did not say is new later on."""
        self.told.pop(uri, None)
        self.told[uri] = (text, list(diagnostics))
        while len(self.told) > MAX_TOLD:
            self.told.pop(next(iter(self.told)))

    async def settle(self, uri: str, *, timeout: float) -> None:
        """Wait until the server is done with the files that use the changed one, *uri*.

        No message says that it is. It is given until it was quiet for :data:`SETTLE_SECONDS`,
        at most *timeout*. What it finds later is in the next report."""
        if self._publish is None:
            return
        begun = time.monotonic()
        async with self._publish:
            while self.alive:
                now = time.monotonic()
                wait = min(max(begun, self._published_at) + SETTLE_SECONDS, begun + timeout) - now
                if wait <= 0:
                    break
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._publish.wait(), wait)

    def latest(self, uri: str) -> tuple[str, list[dict]] | None:
        """``(text, diagnostics)`` of an open document; None while the answer is about an older text."""
        state = self._docs.get(uri)
        if (state is None or state.text is None or not state.seq
                or state.published_version not in (None, state.version)):
            return None
        return state.text, list(state.diagnostics)

    def others(self, uri: str) -> list[str]:
        return [other for other in self._open(but=uri) if not self._busy(other)]

    async def wait_diagnostics(self, uri: str, version: int, seq: int, *,
                               timeout: float | None = None) -> list[dict]:
        """The diagnostics the server produced for *version* of *uri* (freshness gate).

        A push that names a version counts only when it is that version. A push without
        one counts when it arrived after the change was sent and then stayed the latest
        for :data:`SETTLE_SECONDS`. A server with an end mark is finished when the mark
        sent after the change comes back, whatever it published before that. Raises
        ``LspError("timeout")``.
        """
        if self._publish is None:
            raise LspError("not_started")
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        state = self._docs[uri]
        async with self._publish:
            while True:
                if self.end_mark is not None:
                    if self._end_seen >= state.end:
                        if not state.seq:
                            raise LspError("no_diagnostics")   # checked, yet never a word on this file
                        break
                    wait = deadline - time.monotonic()
                elif state.seq > seq:
                    if state.published_version == version:
                        break
                    if state.published_version is None:
                        quiet = time.monotonic() - state.at
                        if quiet >= SETTLE_SECONDS:
                            break
                        wait = min(SETTLE_SECONDS - quiet, deadline - time.monotonic())
                    else:
                        wait = deadline - time.monotonic()
                else:
                    wait = deadline - time.monotonic()
                if self.proc is None or self.proc.returncode is not None or self.state != "ready":
                    raise LspError("server_exited")
                if wait <= 0:
                    if self.end_mark is None and state.seq > seq and state.published_version is None:
                        break
                    self.timeouts += 1
                    raise LspError("timeout", "diagnostics")
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._publish.wait(), wait)
        self.last_used = time.time()
        self.served += 1
        return list(state.diagnostics)


def _same_on_disk(uri: str, text: str) -> bool:
    path = uri_to_path(uri)
    data = text.encode("utf-8")
    try:
        return path is not None and path.stat().st_size == len(data) and path.read_bytes() == data
    except OSError:
        return False


def kill_group(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError, subprocess.SubprocessError):
        if os.name == "posix":
            # Started with start_new_session=True: its group id is its pid, never ours.
            os.killpg(pid, signal.SIGKILL)
        else:
            sysroot = env_str("SYSTEMROOT", r"C:\Windows") or r"C:\Windows"
            taskkill = Path(sysroot) / "System32" / "taskkill.exe"
            if taskkill.is_file():
                subprocess.run(  # nosec B603 — fixed System32 binary and integer PID
                    [str(taskkill), "/F", "/T", "/PID", str(int(pid))],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW, timeout=5, check=False)
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.kill(pid, signal.SIGTERM)


__all__ = ["LspClient", "LspError", "encode", "kill_group", "path_to_uri", "read_frame", "uri_to_path"]
