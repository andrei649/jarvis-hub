"""The program beside a browser that the owner lends to approved plans (``nerva browser attach``, H246).

It starts the owner's Chrome or Chromium with a profile folder that stays, or connects to one the
owner started with a debugging port on this computer, and registers it with the hub's browser
broker. Then it fetches one step at a time, carries it out with the driver the hub's own browser
runs use (:class:`~agents.core.browser_playwright.PlaywrightBrowserDriver`) and answers its result.

It decides nothing. Right before a step takes effect, and twice a second while it still looks for
the element, it asks the hub: is the plan still wanted, is the page's address allowed, does the
owner have the browser. Without a yes nothing happens in the browser.

The key the hub gave for this attachment is kept in memory and travels in a header; no line this
program prints, no error and no command line holds it.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Awaitable, Callable
from pathlib import Path

from agents.core.browser_playwright import (
    PlaywrightBrowserDriver,
    PlaywrightDriverError,
    playwright_installed,
)

from .client import (
    HubError,
    HubUnavailable,
    ProfileHubNotFound,
    carries_secrets,
    hub_open,
    is_loopback_url,
)

logger = logging.getLogger("jarvis.cli.browser_attach")

BASE = "/api/browser/broker"
LEASE_SECONDS = 30.0
BEAT_SECONDS = 5.0
POLL_SECONDS = 5.0
RETRY_SECONDS = 2.0
LOOK_SECONDS = 0.5
FIND_SECONDS = 10.0
#: Once the hub said yes the browser gets this long, so that a stop that comes now is not late.
ACT_MS = 3_000

#: ``ask(address, ready)``: True to go on, False while the owner has the browser.
Ask = Callable[[str, bool], Awaitable[bool]]


class Withdrawn(Exception):
    """The hub no longer wants this step."""


class StepFailed(Exception):
    """A step that cannot be carried out; *code* is one of ``browser_attached.STEP_FAILURES``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class DetachedByHub(Exception):
    pass


class OwnersBrowser(PlaywrightBrowserDriver):
    """The owner's browser: it opens no profile of its own to throw away, pins no address, and
    does what the hub's step says, one step at a time."""

    def __init__(self, *, profile: Path | None = None, cdp: str = "", headless: bool = False,
                 launch: dict | None = None, factory=None) -> None:
        super().__init__(host_enabled=True, headless=headless, timeout_ms=ACT_MS, playwright_factory=factory)
        self.profile, self.cdp, self.launch = profile, cdp, launch or {}
        self.gone = asyncio.Event()             # the owner closed the window
        self._command: tuple[str, dict] | None = None
        self._stepping, self._box = False, None     # a step has the page; its open alert or confirm box
        self.set_execution_guard(lambda: self._command is not None)

    # ── the browser ──────────────────────────────────────────────────────────

    async def open(self) -> None:
        self._playwright = await self._runtime_factory()().start()
        chromium = self._playwright.chromium
        if self.cdp:
            browser = await chromium.connect_over_cdp(await asyncio.to_thread(debugging_socket, self.cdp))
            browser.on("disconnected", lambda *_: self.gone.set())
            self._context = browser.contexts[0]
            self._context.on("dialog", self._asks)
            self._use(await self._context.new_page())       # the owner's own tabs stay the owner's
            return
        self._context = await chromium.launch_persistent_context(
            str(self.profile), headless=self.headless, no_viewport=not self.headless,
            accept_downloads=False, chromium_sandbox=True, **self.launch)
        self._context.on("close", lambda *_: self.gone.set())
        self._context.on("dialog", self._asks)
        pages = list(self._context.pages)
        self._use(pages[0] if pages else await self._context.new_page())

    def _use(self, page) -> None:
        page.set_default_timeout(ACT_MS)
        page.on("close", lambda *_: self._page_closed())
        self._page = page

    def _page_closed(self) -> None:
        if not any(not page.is_closed() for page in self._context.pages):
            self.gone.set()

    async def _asks(self, box) -> None:
        """A page opened an alert or a confirm box. It is the owner's to answer, except on the
        page of a step that is under way, which could not go on behind it."""
        if box.page != self._page:
            return
        self._box = box
        if self._stepping:
            await self._close_box()

    async def _close_box(self) -> None:
        box, self._box = self._box, None
        if box is not None:
            with contextlib.suppress(Exception):            # the owner answered it already
                await (box.accept() if box.type == "beforeunload" else box.dismiss())

    async def _ensure_started(self):
        if self._page is None or self.gone.is_set():
            raise PlaywrightDriverError("the browser is closed")
        if self._page.is_closed():                          # the owner closed that tab, not the window
            self._use(await self._context.new_page())
        return self._page

    async def close(self) -> None:
        """End what this program started. A browser the owner started stays open."""
        context, playwright, self._page = self._context, self._playwright, None
        if context is not None and not self.cdp and not self.gone.is_set():
            with contextlib.suppress(Exception):
                await asyncio.wait_for(context.close(), 10)
        if playwright is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(playwright.stop(), 10)

    # ── one step ─────────────────────────────────────────────────────────────

    def _require_approved_mutation(self, action: str, args: dict) -> None:
        if self._command != (action, args):
            raise PlaywrightDriverError("no step of the hub's asks for this")

    async def run(self, step: dict, ask: Ask) -> dict:
        async def asked(address: str, ready: bool) -> bool:
            self._stepping = await ask(address, ready)
            if self._stepping:
                await self._close_box()
            return self._stepping

        try:
            return await self._run(step, asked)
        finally:
            self._stepping = False

    async def _run(self, step: dict, ask: Ask) -> dict:
        action, args = str(step.get("action")), dict(step.get("args") or {})
        if args.pop("password_blind", False):
            return await self._fill_from_vault(args, ask)
        if action == "navigate":
            return await self._navigate(str(args["url"]), ask)
        if action == "wait":
            return await self._wait(args, ask)
        method = {"extract": "extract", "snapshot": "observe_snapshot", "click": "click", "type": "type",
                  "submit": "submit"}.get(action)
        if method is None:
            raise StepFailed("action_failed")
        reads = action in ("extract", "snapshot")
        page = await self._find(args.get("selector") or "body", "attached" if reads else "visible", FIND_SECONDS, ask)
        self._command = (action, args)
        try:
            result = await getattr(self, method)(**args)
        finally:
            self._command = None
        if not reads:
            await self._settle(page)
        return {**result, "url": str(page.url)}             # read last: the page this came from

    async def _fill_from_vault(self, args: dict, ask: Ask) -> dict:
        page = await self._find(args["selector"], "visible", FIND_SECONDS, ask)
        at = urllib.parse.urlsplit(str(page.url))
        if f"{at.scheme}://{at.netloc}".lower() != str(args.get("expected_origin")).lower():
            raise StepFailed("action_failed")
        await page.locator(args["selector"]).first.fill(args["text"])
        return {"filled": True}

    async def _navigate(self, url: str, ask: Ask) -> dict:
        while not await ask(str((await self._ensure_started()).url), True):
            await asyncio.sleep(LOOK_SECONDS)
        page = await self._ensure_started()
        try:
            response = await page.goto(url, wait_until="domcontentloaded", timeout=15_000)
        except Exception as exc:
            logger.info("a page did not open (%s)", type(exc).__name__)
            raise StepFailed("page_did_not_open") from None
        title = str(await page.title())[:512]
        return {"title": title, "status": getattr(response, "status", None), "url": str(page.url)}

    async def _wait(self, args: dict, ask: Ask) -> dict:
        seconds = int(args["timeout_ms"]) / 1000
        if args.get("selector"):
            page = await self._find(args["selector"], "visible", seconds, ask)
            return {"url": str(page.url)}
        while seconds > 0:
            nap = min(seconds, LOOK_SECONDS)
            await asyncio.sleep(nap)
            if await ask("", False):
                seconds -= nap
        while not await ask(str((await self._ensure_started()).url), True):
            await asyncio.sleep(LOOK_SECONDS)
        return {"url": str((await self._ensure_started()).url)}

    async def _find(self, selector: str, state: str, seconds: float, ask: Ask):
        """The page, once *selector* is on it and the hub said yes to its address. The time the
        owner has the browser does not count."""
        while True:
            page, began = await self._ensure_started(), time.monotonic()
            there = await self._there(page, selector, state)
            if await ask(str(page.url) if there else "", there):
                if there:
                    return page
                seconds -= time.monotonic() - began
                if seconds <= 0:
                    raise StepFailed("element_not_found")
            else:
                await asyncio.sleep(LOOK_SECONDS)

    @staticmethod
    async def _there(page, selector: str, state: str) -> bool:
        locator = page.locator(selector).first
        try:
            await locator.wait_for(state=state, timeout=LOOK_SECONDS * 1000)
            handle = await locator.element_handle(timeout=LOOK_SECONDS * 1000)
            frame = await handle.owner_frame()
        except Exception as exc:
            logger.debug("element not there yet (%s)", type(exc).__name__)
            await asyncio.sleep(0.1)
            return False
        if frame != page.main_frame:            # its address is not the one the hub checks
            raise StepFailed("element_in_another_frame")
        return True

    @staticmethod
    async def _settle(page) -> None:
        """A click or Enter may open another page: give it time, so that its address is reported."""
        with contextlib.suppress(Exception):
            await page.wait_for_timeout(250)
            await page.wait_for_load_state("domcontentloaded", timeout=8_000)


def debugging_socket(url: str) -> str:
    """The browser's own socket behind a debugging port of this computer, and of no other."""
    parts = urllib.parse.urlsplit(url)
    with hub_open(urllib.request.Request(f"http://{parts.netloc}/json/version"), timeout=5) as answer:
        path = urllib.parse.urlsplit(str(json.loads(answer.read(65_536))["webSocketDebuggerUrl"])).path
    if not path.startswith("/devtools/browser/"):
        raise ValueError("no browser answers there")
    return f"ws://{parts.netloc}{path}"


class Program:
    def __init__(self, ctx, name: str, browser: OwnersBrowser) -> None:
        self.ctx, self.name, self.browser = ctx, name, browser
        self.session_id = self._key = ""
        self._quiet = False                     # said already that the hub does not answer
        self._held = False

    async def _post(self, path: str, body: dict, timeout: float = 15.0) -> dict:
        headers = {"X-Controller-Token": self._key} if self._key else {}
        return await asyncio.to_thread(self.ctx.client().post, f"{BASE}/{path}", body, timeout=timeout,
                                       headers=headers)

    async def _controller(self, path: str, body: dict | None = None, timeout: float = 15.0) -> dict:
        return await self._post(f"controller/{self.session_id}/{path}", body or {}, timeout)

    async def register(self) -> None:
        self._key = ""
        answer = await self._post("sessions", {"label": self.name, "lease_ttl_s": LEASE_SECONDS, "runs_plans": True})
        self.session_id, self._key = answer["session"]["session_id"], answer["controller_token"]

    async def main(self) -> int:
        tasks: list[asyncio.Task] = []
        ended = asyncio.Event()
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):    # Windows, a thread
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, ended.set)
        try:
            await self.browser.open()
            await self.register()
            await self._announce()
            tasks = [asyncio.create_task(what) for what in (
                self._work(), self._beat(), self.browser.gone.wait(), ended.wait())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if tasks[0] in done:
                tasks[0].result()               # raises why the work ended
            if tasks[2] in done:
                self.ctx.say("The browser was closed.")
            return 0
        except DetachedByHub:
            self.ctx.say("The hub detached this browser.")
            return 0
        finally:
            for task in tasks:
                task.cancel()
            if self._key:
                with contextlib.suppress(HubError):
                    await self._controller("detach", timeout=5)
            await self.browser.close()
            if self.session_id:
                self.ctx.say(f"{self.name} is detached.")

    async def _announce(self) -> None:
        self.ctx.say(f'Attached as "{self.name}". Each plan that wants this browser waits for your approval. '
                     "Ctrl-C, or closing its window, detaches it.")
        if self.browser.profile is not None:
            self.ctx.say(f"Its profile stays in {self.browser.profile}: sign in once in its window. "
                         "Whoever can read that folder has those sign-ins.")
        try:
            ready = (await asyncio.to_thread(self.ctx.client().get, "/api/browser/status"))["available"] is True
        except (HubError, KeyError, TypeError):
            return
        if not ready:
            self.ctx.say("Nerva's browser tool is off on this hub, so no plan can use this browser yet: "
                         "docs/PLAYWRIGHT_OPERATOR.md names what it needs.")

    async def _beat(self) -> None:
        while True:                             # the lease, also while a step takes long
            await asyncio.sleep(BEAT_SECONDS)
            with contextlib.suppress(HubError):
                await self._controller("heartbeat")

    async def _work(self) -> None:
        while True:
            try:
                answer = await self._controller("poll", {"limit": 1, "wait_s": POLL_SECONDS}, POLL_SECONDS + 15)
            except HubError as exc:
                await self._lost(exc)
                continue
            self._quiet = False
            for command in answer.get("commands") or []:
                await self._step(command)

    async def _lost(self, exc: HubError) -> None:
        """The hub did not take a poll: wait for it, attach again after its restart, or end."""
        if exc.code == "controller_detached":
            self._key = ""
            raise DetachedByHub from None
        if exc.code == "session_not_found":
            with contextlib.suppress(HubUnavailable):       # it is starting: the next poll says so again
                await self.register()
                self.ctx.say(f'The hub started again, and "{self.name}" is attached to it again. '
                             "A plan that ran here does not go on: ask for it again.")
                return
        if isinstance(exc, ProfileHubNotFound):
            self.ctx._client = None             # a restarted hub has another address or run
        elif not isinstance(exc, HubUnavailable) and exc.code != "session_not_found" \
                and exc.status not in (429, 500, 502, 503, 504):
            raise exc
        if not self._quiet:
            self._quiet = True
            self.ctx.say("The hub does not answer. Trying again until it does; Ctrl-C ends this.")
        await asyncio.sleep(RETRY_SECONDS)

    async def _step(self, command: dict) -> None:
        ident, step = command["command_id"], command["step"]
        self.ctx.say(f"step: {step.get('action')}")

        async def ask(address: str, ready: bool) -> bool:
            try:
                answer = await self._controller(f"commands/{ident}/start", {"url": address[:8000], "ready": ready})
            except HubError:
                raise Withdrawn from None       # refused, or the hub is gone and the plan with it
            held = answer.get("go") is not True
            if held != self._held:
                self._held = held
                self.ctx.say("You have the browser; the step waits." if held else "Handed back; the step goes on.")
            return not held

        try:
            body = {"ok": True, "output": await self.browser.run(step, ask)}
        except Withdrawn:
            self.ctx.say("The hub took this step back; nothing more was done.")
            return
        except StepFailed as exc:
            body = {"ok": False, "error": exc.code}
        except Exception as exc:
            logger.warning("a browser step failed (%s)", type(exc).__name__)    # its text can hold page words
            body = {"ok": False, "error": "action_failed"}
        finally:
            self._held = False
        try:
            await self._controller(f"commands/{ident}/result", body)
        except HubError:
            self.ctx.say("The hub no longer wanted the answer to this step.")


def _refusal(ns: argparse.Namespace, ctx) -> str:
    """Why this browser cannot be attached, before anything is started."""
    from agents.core.browser_broker import BROWSER_NAME

    if BROWSER_NAME.fullmatch(ns.name) is None:
        return "a browser's name is 1 to 32 lower-case letters, digits, - and _, and begins with a letter or digit"
    if ns.cdp:
        try:
            parts = urllib.parse.urlsplit(ns.cdp)
            here = (parts.scheme == "http" and parts.port and "@" not in parts.netloc
                    and parts.path in ("", "/") and is_loopback_url(ns.cdp))
        except ValueError:
            here = False
        if not here:
            return "--cdp takes a debugging port of this computer, such as http://127.0.0.1:9222"
        if ns.headless:
            return "--headless is for a browser this command starts"
    if not carries_secrets(ctx.client().base_url):
        return ("what a browser shows would travel unencrypted to this hub. Run this on the hub's own computer, "
                "or give NERVA_HUB_URL an https address")
    ctx.client().get(BASE)                      # no hub, no browser: said before one opens
    if not playwright_installed():
        return ("Playwright is not installed for this Python. Install the optional browser packages with:\n"
                f"  {sys.executable} -m pip install -r requirements-browser.txt")
    return ""


def _folder(ns: argparse.Namespace) -> Path:
    from agents.core.paths import data_path

    folder = Path(ns.folder).expanduser() if ns.folder else data_path("browser_profiles", f"profile-{ns.name}")
    folder = Path(os.path.abspath(folder))
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def attach(ns: argparse.Namespace, ctx) -> int:
    from agents.core.browser_runtime import _chrome_binary, _launch_target

    refusal = _refusal(ns, ctx)
    if not refusal and not ns.cdp and _chrome_binary() is None:
        refusal = "no Google Chrome or Chromium was found on this computer"
    if refusal:
        ctx.err.write(refusal + "\n")
        return 1
    try:
        folder = None if ns.cdp else _folder(ns)
    except OSError as exc:
        ctx.err.write(f"the profile folder cannot be made: {exc.strerror}\n")
        return 1

    async def attached() -> int:
        browser = OwnersBrowser(profile=folder, cdp=ns.cdp or "", headless=ns.headless,
                                launch=None if ns.cdp else _launch_target())
        return await Program(ctx, ns.name, browser).main()

    try:
        return asyncio.run(attached())
    except KeyboardInterrupt:
        return 0                                # said and detached on the way out
    except HubError:
        raise
    except Exception as exc:
        logger.debug("attach failed", exc_info=True)
        ctx.err.write((f"no browser answers at {ns.cdp}" if ns.cdp else
                       "the browser did not start. Close it if it is open with this profile already "
                       "(another nerva browser attach, or Chrome itself)")
                      + f" ({type(exc).__name__})\n")
        return 1


__all__ = ["attach"]
