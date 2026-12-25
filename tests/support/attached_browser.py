"""A browser the owner attached, for tests (H246): the hub it attaches to, the program beside it,
a site with a sign-in, and the owner's own hands in that browser.

::

    async with sign_in_site() as site, browser_hub(tmp_path, monkeypatch, site.origin) as hub:
        asked = await hub.ask([{"action": "navigate", "url": site.origin + "/account"}, ...], browser="work")
        async with attached_program(hub, tmp_path, name="work") as program:     # a real Chromium
            running = await hub.accept(asked["task_id"])                        # the plan, in the background
            await hub.owner("POST", f"{program.path}/takeover")
            await program.owner_signs_in(site)
            await hub.owner("POST", f"{program.path}/handback", {"note": "signed in"})
            result = await running

``browser_hub`` is the product's own tool, queue, worker, kernel and routes, served on a loopback
port. ``Controller`` is a stand-in for the program and its browser: it speaks the same routes, with
an answer a test chooses for every step. :data:`NEEDS_CHROMIUM` says what the real one needs.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import os
import shlex
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx

REPO = Path(__file__).resolve().parents[2]
HOST = "fixture.browser.test"
ADMIN, USER = "attached-admin", "attached-user"
OWNER_HEADERS = {"X-Admin-Token": ADMIN}
BROKER = "/api/browser/broker"
NEEDS_CHROMIUM = "isolated Python Playwright and installed Chrome or Chromium required"


def chromium_ready() -> bool:
    from agents.core.browser_runtime import _chrome_binary

    return os.name == "posix" and importlib.util.find_spec("playwright") is not None and bool(_chrome_binary())


# ── a site with a sign-in ────────────────────────────────────────────────────────

ACCOUNT = "Balance of Ada: 1234"


@contextlib.asynccontextmanager
async def sign_in_site():
    """``/account`` shows :data:`ACCOUNT` to a signed-in visitor and sends anybody else to
    ``/sign-in``. ``/away`` redirects to another site (127.0.0.1), ``/leave`` has a link to it."""
    seen: list[str] = []

    async def respond(reader, writer):
        try:
            head = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)).decode("latin1")
            lines = {k.lower(): v for k, v in (line.split(": ", 1) for line in head.splitlines()[1:] if ": " in line)}
            method, path = head.split()[:2]
            form = parse_qs((await reader.readexactly(int(lines.get("content-length") or 0))).decode())
            seen.append(f"{lines.get('host', '').rsplit(':', 1)[0]} {method} {path}")
            status, extra, body = "200 OK", "", "not found"
            if path == "/sign-in" and method == "POST" and form.get("word") == ["open sesame"]:
                status, extra = "303 See Other", "Location: /account\r\nSet-Cookie: visitor=ada; Max-Age=86400; Path=/\r\n"
            elif path.startswith("/sign-in"):
                body = ("<title>Sign in</title><form method=post action=/sign-in><input name=word id=word>"
                        "<button id=go>Sign in</button></form>")
            elif path.startswith("/account"):
                if "visitor=ada" in lines.get("cookie", ""):
                    body = (f"<title>Account</title><h1 id=balance>{ACCOUNT}</h1><input id=note>"
                            "<button id=count onclick='this.textContent=\"counted\"'>count</button>")
                else:
                    status, extra = "302 Found", "Location: /sign-in\r\n"
            elif path == "/away":
                status, extra = "302 Found", f"Location: http://127.0.0.1:{port}/elsewhere\r\n"
            elif path == "/leave":
                body = f"<title>Leave</title><a id=out href='http://127.0.0.1:{port}/elsewhere'>out</a>"
            elif path == "/frame":
                body = f"<title>Frame</title><iframe id=inner src='http://127.0.0.1:{port}/elsewhere'></iframe>"
            elif path == "/elsewhere":
                body = "<title>Elsewhere</title><p id=foreign>words of another site</p>"
            raw = b"" if extra.startswith("Location") else ("<!doctype html>" + body).encode()
            writer.write(f"HTTP/1.1 {status}\r\n{extra}Content-Type: text/html\r\nContent-Length: {len(raw)}\r\n"
                         "Connection: close\r\n\r\n".encode() + raw)
            await writer.drain()
        except (OSError, TimeoutError, asyncio.IncompleteReadError, ValueError):
            pass            # the browser opened a connection it did not use
        finally:
            writer.close()

    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield SimpleNamespace(origin=f"http://{HOST}:{port}", port=port, seen=seen)
    finally:
        server.close()


# ── the hub ──────────────────────────────────────────────────────────────────────

class BrowserHub:
    def __init__(self, **parts) -> None:
        self.__dict__.update(parts)

    async def owner(self, method: str, path: str, body: dict | None = None, *, ok: bool = True) -> dict:
        answer = await self.http.request(method, path, json=body, headers=OWNER_HEADERS)
        if ok:
            assert answer.status_code == 200, (path, answer.status_code, answer.text)
        return answer.json()

    async def ask(self, steps: list[dict], **more) -> dict:
        """A proposal through the ToolRPC route: ``task_id`` of its card, or why it was refused."""
        return (await self.http.post("/api/toolrpc/call", headers={"X-User-Token": USER},
                                     json={"tool": "browser_run", "args": {"steps": steps, **more}})).json()

    async def accept(self, task_id: int) -> asyncio.Task:
        """The owner accepts the card, and the worker runs it: the task ends with its result."""
        await self.worker.apply_decision(task_id, "accept", decided_by="owner")

        async def run() -> dict:
            await self.worker.tick()
            return self.result(task_id)

        return asyncio.create_task(run())

    def result(self, task_id: int) -> dict:
        found = self.queue.get(task_id).result
        return found.get("result", found)

    async def browsers(self) -> list[dict]:
        rows = (await self.owner("GET", BROKER))["sessions"]
        return [row for row in rows if row["runs_plans"] and not row["detached"]]

    async def until(self, holds, seconds: float = 10.0):
        """Wait until *holds* (a plain or an async function) answers something true, and return it."""
        async with asyncio.timeout(seconds):
            while True:
                found = holds()
                if asyncio.iscoroutine(found):
                    found = await found
                if found:
                    return found
                await asyncio.sleep(0.02)


@contextlib.asynccontextmanager
async def browser_hub(tmp_path: Path, monkeypatch, origin: str, *, serve: bool = True, orch=None):
    """The product's browser tool, queue, worker, kernel and routes; with *serve* on a real port. *orch* is a real
    ``Orchestrator`` whose chats get that tool; without one there is no chat."""
    from agents import web
    from agents.core import browser_runtime, estop
    from agents.core.autonomy.executor import TaskExecutor
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.autonomy.queue import TaskQueue
    from agents.core.autonomy.worker import AutonomyWorker
    from agents.core.autonomy_coordinator import AutonomyCoordinator
    from agents.core.browser_broker import BrowserControlBroker
    from agents.core.kernel.binding import make_action_kernel
    from agents.core.security.capability import KillSwitch
    from tests.test_task_mediation_evidence import _head_anchor, _signer

    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    monkeypatch.setenv("JARVIS_HOME", str(data))
    for name in ("JARVIS_ACTION_KERNEL", "JARVIS_UNIFIED_ACTION_API", "JARVIS_PLAYWRIGHT_HOST"):
        monkeypatch.setenv(name, "1")
    monkeypatch.setattr(browser_runtime, "local_browser_ready", lambda **_kwargs: True)
    monkeypatch.setattr(estop, "sentinel_path", lambda: tmp_path / "ESTOP")
    path = tmp_path / "queue.db"
    queue = TaskQueue(str(path), mediation_mode="enforce", mediation_signer=_signer(),
                      mediation_head_anchor=_head_anchor(path), mediation_scope="global").initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy())
    orch = orch or SimpleNamespace(agents={})
    for part, value in {"autonomy": worker, "autonomy_queue": queue, "intent_log": None,
                        "kill_switch": KillSwitch(tmp_path / "kill.json"), "capabilities": None,
                        "budget_ledger": None, "loop_detector": None, "permission_gate": None,
                        "browser_broker": BrowserControlBroker()}.items():
        setattr(orch, part, value)
    worker.bind_mediation(make_action_kernel(orch), _signer())
    coordinator = AutonomyCoordinator(orch)
    coordinator._wire_agent_tool_runtime(action_kernel=worker.kernel_gate, _browser_fixture_origin=origin)
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(web, "USER_TOKEN", USER)
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN)
    executor = TaskExecutor(execution_guard=worker.execution_allowed)
    executor.register("toolrpc.browser_run", coordinator._approved_desktop_tool_rpc_execute)
    worker.executor = executor.execute
    server = serving = None
    if serve:
        import uvicorn

        sock = socket.create_server(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(web.app, lifespan="off", log_level="error"))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        http = httpx.AsyncClient(base_url=base, trust_env=False, timeout=30)
    else:
        base = "http://testserver"
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url=base, timeout=30)
    hub = BrowserHub(queue=queue, worker=worker, orch=orch, broker=orch.browser_broker, kill=orch.kill_switch,
                     runtime=orch.tool_rpc._tools["browser_run"]["handler"].__self__, origin=origin,
                     base=base, http=http, data=data, estop=tmp_path / "ESTOP")
    try:
        yield hub
    finally:
        await http.aclose()
        if server is not None:
            server.should_exit = True
            await serving
        queue.close()


# ── a stand-in for the program and its browser ───────────────────────────────────

class Controller:
    """An attached browser that a test plays. ``page`` is the address it says it shows; ``answers``
    maps an action to what a step of it answers (a dict, or a function of the step)."""

    def __init__(self, hub: BrowserHub, name: str = "work") -> None:
        self.hub, self.name = hub, name
        self.page = hub.origin + "/account"
        self.steps: list[dict] = []             # every step the hub handed over
        self.done: list[str] = []               # the ones it was told to go on with
        self.answers: dict = {"extract": {"text": "words of the page"}, "snapshot": {"elements": []}}
        self._worker: asyncio.Task | None = None

    async def __aenter__(self) -> Controller:
        await self.attach()
        return self

    async def attach(self, *, work: bool = True, lease: float = 30) -> None:
        made = await self.hub.owner("POST", f"{BROKER}/sessions", {
            "label": self.name, "runs_plans": True, "lease_ttl_s": lease})
        self.id, self.key = made["session"]["session_id"], made["controller_token"]
        self.path = f"{BROKER}/sessions/{self.id}"
        if work:
            self._worker = asyncio.create_task(self._work())

    async def __aexit__(self, *_exc) -> None:
        await self.halt()

    async def halt(self) -> None:
        """The program dies: it says nothing any more."""
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.wait({self._worker})

    async def say(self, what: str, body: dict | None = None, *, key: str = "", of: str = "") -> httpx.Response:
        return await self.hub.http.post(
            f"{BROKER}/controller/{of or self.id}/{what}", json=body or {},
            headers={"X-User-Token": USER, "X-Controller-Token": key or self.key})

    async def fetch(self) -> dict:
        """The next step the hub hands over."""
        while True:
            found = (await self.say("poll", {"limit": 1, "wait_s": 0.2})).json()
            if found.get("commands"):
                self.steps.append(found["commands"][0]["step"])
                return found["commands"][0]

    async def go(self, command: dict, ready: bool = True) -> dict:
        return (await self.say(f"commands/{command['command_id']}/start", {"url": self.page, "ready": ready})).json()

    async def answer(self, command: dict, output: dict | None = None, **more) -> httpx.Response:
        return await self.say(f"commands/{command['command_id']}/result",
                              {"ok": True, "output": {"url": self.page, **(output or {})}, **more})

    async def _work(self) -> None:
        while True:
            command = await self.fetch()
            action = command["step"]["action"]
            while (told := await self.go(command)).get("wait"):
                await asyncio.sleep(0.02)
            if not told.get("go"):
                continue
            self.done.append(action)
            if action == "navigate":
                self.page = command["step"]["args"]["url"]
            output = self.answers.get(action, {})
            output = output(command["step"]) if callable(output) else output
            if isinstance(output, str):
                await self.answer(command, ok=False, error=output)
            else:
                await self.answer(command, output)


# ── the real program with a real Chromium ────────────────────────────────────────

#: The fixture's name exists in this browser only; the port beside the program's own pipe is the
#: test's way to use the same window as the owner does.
_CHROME = """#!/bin/sh
exec {chrome} --host-resolver-rules="MAP {host} 127.0.0.1" --remote-debugging-port=0 "$@"
"""
_START = """
import sys
from agents.core import browser_runtime
browser_runtime._launch_target = lambda: {{"executable_path": {chrome!r}}}
from agents.cli import nerva
sys.exit(nerva.main(sys.argv[1:]))
"""


class AttachedProgram:
    def __init__(self, hub: BrowserHub, name: str, folder: Path) -> None:
        self.hub, self.name, self.folder = hub, name, folder
        self.said = ""

    async def start(self, chrome: Path, *flags: str) -> None:
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", _START.format(chrome=str(chrome)), "browser", "attach", "--name", self.name, *flags,
            cwd=REPO, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True,
            env={**os.environ, "JARVIS_HOME": str(self.hub.data), "NERVA_HUB_URL": self.hub.base,
                 "JARVIS_ADMIN_TOKEN": ADMIN, "JARVIS_USER_TOKEN": USER, "PYTHONUNBUFFERED": "1"})
        self._reader = asyncio.create_task(self._listen())
        row = await self.hub.until(self._row, 60)
        self.id, self.path = row["session_id"], f"{BROKER}/sessions/{row['session_id']}"

    async def _listen(self) -> None:
        async for line in self.process.stdout:
            self.said += line.decode("utf-8", "replace")

    async def _row(self) -> dict | None:
        assert self.process.returncode is None, self.said
        return next((row for row in await self.hub.browsers() if row["label"] == self.name), None)

    async def stop(self, number: int | None = None) -> int:
        """End it as Ctrl-C does (or with the signal *number*); its exit code."""
        import signal

        if self.process.returncode is None:
            self.process.send_signal(number or signal.SIGINT)
        try:
            await asyncio.wait_for(self.process.wait(), 30)
        except TimeoutError:
            self.process.kill()
            raise
        await self._reader
        return self.process.returncode

    @contextlib.asynccontextmanager
    async def owner_at(self):
        """The page of the attached browser, in the owner's hands (a second connection to it)."""
        from playwright.async_api import async_playwright

        port = await self.hub.until(self._port)
        async with async_playwright() as playwright:
            browser = await playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            yield browser.contexts[0].pages[0]

    def _port(self) -> str:
        with contextlib.suppress(OSError, IndexError):
            return (self.folder / "DevToolsActivePort").read_text(encoding="utf-8").splitlines()[0]
        return ""

    async def owner_signs_in(self, site) -> None:
        async with self.owner_at() as page:
            await page.goto(site.origin + "/sign-in")
            await page.fill("#word", "open sesame")
            await page.click("#go")
            await page.wait_for_selector("#balance", timeout=10_000)


def fixture_chrome(tmp_path: Path) -> Path:
    """The installed Chrome or Chromium, in which the fixture's site name exists."""
    from agents.core.browser_runtime import _chrome_binary

    chrome = tmp_path / "chrome-of-the-fixture"
    chrome.write_text(_CHROME.format(chrome=shlex.quote(_chrome_binary()), host=HOST), encoding="utf-8")
    chrome.chmod(0o755)
    return chrome


@contextlib.asynccontextmanager
async def attached_program(hub: BrowserHub, tmp_path: Path, *, name: str = "work", flags: tuple[str, ...] = ("--headless",)):
    """``nerva browser attach`` as its own process, with a real Chromium and the profile folder it
    makes in the hub's data folder. Ends it as Ctrl-C does."""
    program = AttachedProgram(hub, name, hub.data / "browser_profiles" / f"profile-{name}")
    await program.start(fixture_chrome(tmp_path), *flags)
    try:
        yield program
    finally:
        await program.stop()
