"""A real hub on one data folder, with stand-ins on loopback for everything it talks to.

``serve.py`` runs in its own process, so stopping it and starting it again on the same folder
is the restart a person does. The stand-ins are one HTTP server: a local Ollama whose models
can be downloaded (and whose download can break off), one OpenAI-compatible endpoint that no
real provider table knows, and the Telegram Bot API, which the hub's own channel polls. Three
things differ inside the hub (``_serve`` below): that channel's requests to Telegram's host
reach this machine instead, every other connection that would leave it is refused, and accepted
tasks are picked up every second, not every minute.
"""

from __future__ import annotations

import io
import json
import os
import runpy
import subprocess  # nosec B404 - fixed argv: this interpreter and this module
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from agents.cli import nerva
from agents.core.local_profiles import SYSTEM_ENV
from tests.support.rehearsal_hub import free_port

REPO = Path(__file__).resolve().parents[2]
OWNER = 8917001
SYNTHETIC = "synthetic-large"
_BOT_PORT = "SELECTION_WORLD_BOT_PORT"


class Wire(ThreadingHTTPServer):
    """The stand-ins. ``asked`` holds every generation as (host the hub dialled, path, model)."""

    daemon_threads = True

    def __init__(self):
        self.installed: list[str] = []
        self.loaded: list[str] = []        # what a prompt has brought into memory
        self.pulls: list[str] = []
        self.break_download = False
        self.asked: list[tuple[str, str, str]] = []
        self.updates: list[dict] = []
        self.said: list[str] = []          # what the hub sent to the Telegram chat
        super().__init__(("127.0.0.1", 0), _Handler)
        self.port = self.server_address[1]
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def install(self, model: str) -> None:
        self.installed.insert(0, model)          # Ollama lists the newest model first

    def message(self, text: str) -> None:
        """The owner writes *text* to the bot in a direct chat."""
        person = {"id": OWNER, "is_bot": False, "first_name": "Owner"}
        number = len(self.updates) + 1
        self.updates.append({"update_id": number, "message": {
            "message_id": number, "date": int(time.time()), "text": text, "from": person,
            "chat": {"id": OWNER, "type": "private"}}})

    def handle_error(self, request, client_address):
        pass  # a hub that stops while it polls hangs up; that is not a failure here


class _Handler(BaseHTTPRequestHandler):
    server: Wire

    def log_message(self, *args):
        pass

    def _json(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with suppress(ValueError):
            return json.loads(raw)
        return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace")).items()}

    def do_GET(self):
        path = urlsplit(self.path)
        if path.path == "/api/tags":
            self._json({"models": [{"name": name, "model": name} for name in self.server.installed]})
        elif path.path == "/api/ps":
            self._json({"models": [{"name": name, "model": name} for name in self.server.loaded]})
        elif path.path.startswith("/bot"):
            self._bot(path.path.rsplit("/", 1)[1], {k: v[0] for k, v in parse_qs(path.query).items()})
        else:
            self._json({"error": "not here"}, 404)

    def do_POST(self):
        body = self._body()
        if self.path == "/api/pull":
            self._pull(body["model"])
        elif self.path == "/api/show":
            self._json({"parameters": "", "capabilities": ["completion"]})
        elif self.path in ("/api/generate", "/api/chat"):
            self._ollama(body)
        elif self.path == "/v1/chat/completions":
            self._compatible(body)
        elif self.path.startswith("/bot"):
            self._bot(self.path.rsplit("/", 1)[1], body)
        else:
            self._json({"error": "not here"}, 404)

    def _ask(self, model: str) -> str:
        self.server.asked.append((self.headers["Host"], self.path, model))
        return f"{model} answers."

    def _ollama(self, body):
        if body["model"] not in self.server.installed:
            self._json({"error": f"model '{body['model']}' not found"}, 404)
            return
        self.server.loaded = [body["model"]]
        text = self._ask(body["model"])
        answer = {"response": text} if self.path == "/api/generate" else {
            "message": {"role": "assistant", "content": text}}
        self._json({"model": body["model"], **answer, "done": True, "done_reason": "stop",
                    "prompt_eval_count": 20, "eval_count": 5})

    def _compatible(self, body):
        text = self._ask(body["model"])
        usage = {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}
        if not body.get("stream"):
            self._json({"model": body["model"], "usage": usage, "choices": [
                {"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]})
            return
        frame = {"choices": [{"delta": {"content": text}, "finish_reason": "stop"}], "usage": usage}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n".encode())

    def _pull(self, model):
        """Ollama's own stream of status lines. A download that breaks off sends half of them."""
        self.server.pulls.append(model)
        whole = 1_000_000
        lines = [{"status": "pulling manifest"},
                 {"status": "pulling fa1e", "digest": "sha256:fa1e", "total": whole, "completed": whole // 2}]
        if not self.server.break_download:
            lines += [{**lines[1], "completed": whole}, {"status": "success"}]
            self.server.install(model)
        sent = "".join(json.dumps(line) + "\n" for line in lines).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        # A longer body was promised than is sent, so the hub sees a lost connection, not an end.
        self.send_header("Content-Length", str(len(sent) + (100 if self.server.break_download else 0)))
        self.end_headers()
        self.wfile.write(sent)

    def _bot(self, method, body):
        result: object = True
        if method == "getMe":
            result = {"id": 1, "is_bot": True, "first_name": "Fixture", "username": "fixture_bot"}
        elif method == "getUpdates":
            offset = int(body.get("offset") or 0)
            until = time.monotonic() + min(0.3, float(body.get("timeout") or 0))
            while not (result := [up for up in self.server.updates if up["update_id"] >= offset]):
                if time.monotonic() >= until:
                    break
                time.sleep(0.02)
        elif method == "sendMessage":
            self.server.said.append(str(body.get("text")))
            result = {"message_id": 1000 + len(self.server.said), "chat": {"id": OWNER, "type": "private"}}
        self._json({"ok": True, "result": result})


class Hub:
    """``serve.py`` on *home*. Starting another one on the same folder is a restart."""

    TOKEN = "selection-world-owner"

    def __init__(self, home: Path, wire: Wire, changes: dict[str, str | None] | None = None):
        """*changes* to the hub's environment; None takes a variable out of it."""
        self.home, self.wire, self.port = home, wire, free_port()
        env = {k: v for k, v in os.environ.items() if k.upper() in SYSTEM_ENV}
        env.update({
            "HOME": str(home), "USERPROFILE": str(home), "PYTHONUTF8": "1", "PYTHON_DOTENV_DISABLED": "1",
            "JARVIS_HOME": str(home), "JARVIS_KEY_DIR": str(home / "keys"), "JARVIS_PORT": str(self.port),
            "JARVIS_TESTING": "1", "JARVIS_ADMIN_TOKEN": self.TOKEN, "JARVIS_LM_STUDIO_URL": "http://127.0.0.1:9",
            "JARVIS_OLLAMA_URL": wire.url, "JARVIS_MODEL_PULL": "1", "JARVIS_ACTION_KERNEL": "1",
            "JARVIS_UNIFIED_ACTION_API": "1", "TELEGRAM_BOT_TOKEN": "1:fixture",
            "TELEGRAM_ALLOWED_USER_IDS": str(OWNER), "AUTONOMY_OWNER_CHAT_ID": str(OWNER),
            _BOT_PORT: str(wire.port)})
        env = {k: v for k, v in {**env, **(changes or {})}.items() if v is not None}
        self.log = home.parent / "hub.log"
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(  # nosec B603
                [sys.executable, "-m", "tests.support.selection_world"], cwd=REPO, env=env,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        try:
            self.until(self._answers, "the hub did not start", seconds=100)
        except BaseException:
            self.stop()
            raise

    def _answers(self) -> bool:
        assert self.process.poll() is None, self.log.read_text(encoding="utf-8", errors="replace")[-3000:]
        with suppress(OSError):
            return bool(self.get("/healthz"))
        return False

    def until(self, done, what: str, seconds: float = 30.0):
        limit = time.monotonic() + seconds
        while not (value := done()):
            assert time.monotonic() < limit, (
                what + "\n" + self.log.read_text(encoding="utf-8", errors="replace")[-3000:])
            time.sleep(0.05)
        return value

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        request = urllib.request.Request(  # nosec B310 - this machine's own port
            f"http://127.0.0.1:{self.port}{path}", method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"X-Admin-Token": self.TOKEN, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:  # nosec B310
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as refused:
            return refused.code, json.loads(refused.read())

    def get(self, path: str) -> dict:
        status, body = self.call("GET", path)
        assert status == 200, (path, status, body)
        return body

    def post(self, path: str, body: dict) -> dict:
        status, answer = self.call("POST", path, body)
        assert status == 200, (path, status, answer)
        return answer

    def cli(self, *args: str, answers: str = "") -> str:
        """The real ``nerva`` command against this hub: what it printed."""
        out, err = io.StringIO(), io.StringIO()
        code = nerva.main(
            list(args),
            context=nerva.Context(environ={"JARVIS_HOME": str(self.home), "JARVIS_ADMIN_TOKEN": self.TOKEN,
                                           "NERVA_HUB_URL": f"http://127.0.0.1:{self.port}"},
                                  inp=io.StringIO(answers), out=out, err=err))
        assert code == 0, (args, out.getvalue(), err.getvalue())
        return out.getvalue()

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(40)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(20)


def _serve() -> None:
    """``serve.py`` as it is, with the Telegram channel's requests carried to the stand-in."""
    import httpx

    from agents.core import autonomy_coordinator
    from agents.core.channels import setup_check, telegram

    # An accepted task otherwise waits up to a minute for the hub's next pass over the queue.
    autonomy_coordinator.autonomy_tick_seconds = lambda orch: 1

    def stay_here(event, args):
        """Nothing leaves this machine: a name is not looked up, an address elsewhere is refused."""
        host = args[0] if event == "socket.getaddrinfo" else (
            args[1][0] if event == "socket.connect" and isinstance(args[1], tuple) else None)
        host = host.decode() if isinstance(host, bytes) else host
        if host not in (None, "", "localhost", "127.0.0.1", "::1", "0.0.0.0"):  # nosec B104 - compared, not bound
            raise ConnectionRefusedError("this hub has no network")

    sys.addaudithook(stay_here)
    port = int(os.environ[_BOT_PORT])

    class Loopback(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request):
            request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=port)
            return await super().handle_async_request(request)

    build = telegram.TelegramChannel.__init__

    def init(self, *args, **kwargs):
        build(self, *args, **kwargs)
        self.client._transport = Loopback()
        self.client._mounts = {}

    telegram.TelegramChannel.__init__ = init
    # The one request that tests a new bot's token before it is stored.
    asks = setup_check._get_me
    setup_check._get_me = lambda token, options: asks(token, {**options, "transport": Loopback()})
    sys.argv = [str(REPO / "serve.py")]
    runpy.run_path(sys.argv[0], run_name="__main__")


if __name__ == "__main__":
    _serve()
