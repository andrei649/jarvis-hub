"""``nerva chat -i`` as a person runs it: the real program in a real terminal, on a real hub.

:func:`served` boots the hub on a loopback port with a loopback model server that writes what a
test scripted, and can be held in the middle of an answer. :class:`Chat` starts the program with a
pseudo-terminal around it (a pseudo-console on Windows), types into it and reads its screen.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
import sys
import threading
import time
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi.testclient import TestClient

from agents.core import checkpoint, settings_db
from agents.core.environments import pseudo_terminal
from agents.core.memory import session_index

REPO = Path(__file__).resolve().parents[1]
TOKEN = "terminal-owner"
OWNER = {"X-Admin-Token": TOKEN}
_ESCAPES = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[=>]")


def until(check, seconds: float = 25.0, said=lambda: ""):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := check():
            return found
        time.sleep(0.02)
    raise AssertionError(f"it did not happen in time\n{said()}")


def tool(name: str, ident: str = "call-1", **args) -> dict:
    """A step of a script: the model calls *name*."""
    return {"tool_calls": [{"index": 0, "id": ident, "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}]}


class Model:
    """A loopback model server. A step of ``script`` is a tool call or the words of an answer; the
    word ``HOLD`` keeps the answer there until ``go`` is set, and as a step of its own it keeps the
    model there before the next one. Off script it answers ``done``."""

    HOLD = object()

    def __init__(self):
        self.script: list = []
        self.asked: list[str] = []
        self.offered: list[set[str]] = []          # the tools of each of those requests
        self.go, self.held = threading.Event(), threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _head(self, kind):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Connection", "close")
                self.end_headers()

            def do_GET(self):
                self._head("application/json")
                self.wfile.write(json.dumps({"data": [{"id": "local-model"}], "models": []}).encode())

            def do_POST(self):
                with contextlib.suppress(OSError):               # the hub hung up: the turn was stopped
                    self._answer()

            def _answer(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                turn = bool(body.get("tools") or body.get("stream"))
                step = outer.script.pop(0) if turn and outer.script else ["done"]
                if step is outer.HOLD:
                    outer.held.set()
                    outer.go.wait(30)
                    step = outer.script.pop(0)
                if turn:
                    outer.asked.append(json.dumps(body.get("messages", []), ensure_ascii=False))
                    outer.offered.append({row["function"]["name"] for row in body.get("tools") or []})
                call = step if isinstance(step, dict) else None
                finish, usage = "tool_calls" if call else "stop", {"prompt_tokens": 3, "completion_tokens": 2}
                if not body.get("stream"):
                    said = {"role": "assistant", "content": "" if call else "".join(outer.words(step)), **(call or {})}
                    self._head("application/json")
                    self.wfile.write(json.dumps({"choices": [{"index": 0, "message": said, "finish_reason": finish}],
                                                 "usage": usage}).encode())
                    return
                self._head("text/event-stream")
                for word in [call] if call else outer.words(step):
                    self._chunk({"role": "assistant", "content": "", **word} if call
                                else {"role": "assistant", "content": word}, None)
                self._chunk({}, finish, usage)
                self.wfile.write(b"data: [DONE]\n\n")

            def _chunk(self, delta, finish, usage=None):
                row = {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}], "usage": usage}
                self.wfile.write(f"data: {json.dumps(row)}\n\n".encode())
                self.wfile.flush()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()

    def words(self, step):
        for word in step:
            if word is self.HOLD:
                self.held.set()
                self.go.wait(30)
            else:
                yield word

    def play(self, *steps):
        self.script[:] = steps
        self.asked.clear()
        self.offered.clear()
        self.go.clear()
        self.held.clear()

    def stop(self):
        self.go.set()
        self.httpd.shutdown()
        self.httpd.server_close()


@contextlib.contextmanager
def served(home: Path):
    """A booted hub on a port of this computer: ``url``, ``orch``, ``client``, ``model``, ``folder``."""
    from agents import web

    before, folder, model = dict(os.environ), home / "files", Model()
    folder.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_KEY_DIR": str(home / "keys"),
            "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(folder), "JARVIS_FILE_WRITE_ROOTS": "",
            "JARVIS_ADMIN_TOKEN": TOKEN, "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0",
            "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "", "JARVIS_ACTION_KERNEL": "1",
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True})
        settings_db.put_category("memory", {"session_titles": False})      # a second model call of every chat
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        with TestClient(web.app) as client:
            client.portal.call(web.orch.heartbeat_scheduler.scheduler.pause)
            server = uvicorn.Server(uvicorn.Config(web.app, host="127.0.0.1", port=0, lifespan="off",
                                                   log_level="error", proxy_headers=False,
                                                   # Bounded as serve.py bounds it: uvicorn waits for every connection to
                                                   # close, forced or not, and a chat that was killed may leave one open.
                                                   timeout_graceful_shutdown=5))
            server.install_signal_handlers = lambda: None
            serving = client.portal.start_task_soon(server._serve)
            until(lambda: server.started)
            port = server.servers[0].sockets[0].getsockname()[1]
            hub = SimpleNamespace(url=f"http://127.0.0.1:{port}", orch=web.orch, client=client, model=model,
                                  folder=folder, home=home)
            try:
                yield hub
            finally:
                model.go.set()
                server.should_exit = server.force_exit = True
                with contextlib.suppress(Exception):
                    serving.result(10)
                if left := list(server.server_state.connections):     # said aloud: which request did not end
                    warnings.warn("the hub closed with connections still open: " + "; ".join(
                        f"{(getattr(one, 'scope', None) or {}).get('path')} closing={one.transport.is_closing()}"
                        for one in left), stacklevel=1)
    model.stop()
    os.environ.clear()
    os.environ.update(before)


class Chat:
    """The program in its terminal. ``with Chat(hub, config) as chat``: *config* is the person's own
    configuration folder, so two chats with the same one are the same person's. *from_a_shell*
    keeps the terminal, whose settings before the chat are ``modes``, after the program's end."""

    #: Another Python for the program alone, such as one built with libedit, to try macOS's line editor elsewhere.
    python = os.environ.get("TERMINAL_CHAT_PYTHON") or sys.executable

    def __init__(self, hub, config: Path, *args: str, from_a_shell: bool = False, **env: str):
        self.text, self.code, self.pid = "", None, None
        kept = {name: value for name, value in os.environ.items()
                if not name.upper().startswith(("JARVIS_", "NERVA_"))}
        self._env = {**kept, "XDG_CONFIG_HOME": str(config), "NERVA_HUB_URL": hub.url, "NERVA_ADMIN_TOKEN": TOKEN,
                     "JARVIS_HOME": str(config / "home"), "PYTHONUTF8": "1", "INPUTRC": os.devnull, **env}
        self._argv = [self.python, "-X", "faulthandler", "-m", "agents.cli", "chat", "-i", *args]
        self._shell = from_a_shell                    # POSIX: the terminal stays when the program ends
        if from_a_shell:
            self._argv = ["/bin/sh", "-c", 'echo READY; read _; "$@"; echo "ENDED $?"; read _', "sh", *self._argv]
        self._started, self._ended = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._live()), daemon=True)

    async def _live(self):
        self._loop = asyncio.get_running_loop()
        spawn = pseudo_terminal.spawner(160, 40, typed=True, opened=lambda terminal: setattr(self, "terminal", terminal))
        try:
            self.process = await spawn(*self._argv, env=self._env, cwd=str(REPO))
            self.pid = self.process.pid
            self._started.set()
            self._reading = asyncio.ensure_future(self._read())
            with contextlib.suppress(asyncio.CancelledError):
                await self._reading
            self.terminal.close()
            self.code = await self.process.wait()
        finally:
            self._started.set()
            self._ended.set()

    async def _read(self):
        while data := await self.terminal.read():
            self.text += data.decode("utf-8", "replace")

    def __enter__(self):
        # A test run under nohup hands on that a closed terminal is ignored; a person's shell does not.
        hangup = getattr(signal, "SIGHUP", None)
        before = signal.signal(hangup, signal.SIG_DFL) if hangup is not None else None
        try:
            self._thread.start()
            assert self._started.wait(20) and self.pid, "the program did not start"
        finally:
            if hangup is not None:
                signal.signal(hangup, before)
        assert self.terminal.real, "this computer gave no terminal"
        if self._shell:
            import termios

            self.shows("READY")
            self.modes = termios.tcgetattr(self.terminal._master)
            self.send("")
        self.shows("Nerva chat. Enter sends")
        self.shows("nerva>")    # before that, the terminal itself echoes; a console draws no blank at the end
        return self

    def __exit__(self, *_):
        if not self._ended.is_set():
            self.kill()
        self._thread.join(10)

    # ── the person ────────────────────────────────────────────────────────

    @property
    def screen(self) -> str:
        """What was drawn, in order. A console moves its cursor where a program wrote blanks."""
        text = re.sub(r"\x1b\[\d*C", " ", self.text)
        return re.sub(r"[ \t]+", " ", _ESCAPES.sub("", text).replace("\r", "\n"))

    def shows(self, text: str, times: int = 1) -> str:
        until(lambda: self.screen.count(text) >= times or self._ended.is_set(), said=lambda: self.screen)
        assert self.screen.count(text) >= times, self.screen
        return self.screen

    def type(self, keys: str) -> None:
        self._loop.call_soon_threadsafe(self.terminal.write, keys.encode())

    def send(self, line: str) -> None:
        self.type(line + "\r")

    def leaves(self) -> int:
        """Wait for the program to end by itself; its exit code."""
        assert self._ended.wait(20), self.screen
        return self.code

    # ── what goes wrong ───────────────────────────────────────────────────

    def kill(self) -> None:
        """As the system does when memory runs out: the program gets no last word."""
        with contextlib.suppress(ProcessLookupError):
            self.process.kill()
        self._ended.wait(20)

    def close_window(self) -> None:
        """The terminal goes away under the program."""
        if end := getattr(self.terminal, "end", None):                    # a console of Windows
            self._loop.call_soon_threadsafe(end)
        else:
            self._loop.call_soon_threadsafe(self._reading.cancel)
        self._ended.wait(20)
