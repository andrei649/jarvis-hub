"""Optional real Playwright actuator for :mod:`agents.core.browser_agent`.

This module owns no policy. Inject :class:`PlaywrightBrowserDriver` into
``GovernedBrowser`` so its existing allowlist, SSRF, and approval gates remain the only
path to browser actions. The host runtime is explicit and default-off.

Navigation additionally needs a bound transport (:meth:`set_transport`, see
:mod:`agents.core.browser_transport`): the resolver-validated IP is what Chromium
dials, every request — redirects and subresources included — is re-validated at the
route layer, the final URL is re-checked after ``goto``, and each run gets its own
throw-away profile directory, never the owner's browser profile. Observation is
accessibility-first: :meth:`observe_snapshot` returns a bounded, structured element
list before any pixel is looked at.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import importlib.util
import json
import logging
import re
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from agents.core import browser_scripts, outbound, wsl_paths
from agents.core.browser_dialogs import DialogOpened, DialogRefused, DialogWatch
from agents.core.browser_preview import MAX_TEXT
from agents.core.browser_profile import create_owned_profile, remove_owned_profile
from agents.core.browser_transport import (
    ALLOWED_SCHEMES,
    BrowserTransportRefused,
    PinnedResolver,
    is_private_host_literal,
)
from agents.core.env_config import env_str, process_env
from agents.core.environments import scrub_child_env
from agents.core.security import program_door

logger = logging.getLogger("jarvis.browser.playwright")

MAX_CONSOLE_RECORDS = 32
MAX_CONSOLE_BYTES = 8_000
MAX_CONSOLE_TEXT = 512

SUPPORTED_BROWSERS = frozenset({"chromium", "firefox", "webkit"})
PROFILE_PREFIX = "nerva-browser-"
MAX_SNAPSHOT_ELEMENTS = 500
# A form field's text is its value, which inner_text() never returns (a textarea's is the one
# it was loaded with). Null for everything else, and for a value the page itself does not show.
_SHOWN_VALUE = """(e) => {
  const field = e instanceof HTMLTextAreaElement || (e instanceof HTMLInputElement &&
    ['text', 'search', 'url', 'tel', 'email', 'number', 'date', 'time', 'datetime-local',
     'month', 'week'].includes(e.type));
  if (!field || !e.checkVisibility({visibilityProperty: true, opacityProperty: true})) return null;
  return (getComputedStyle(e).webkitTextSecurity || 'none') === 'none' ? e.value : null;
}"""
# The words a person sees on the page, with one character more than is kept, so that a cut is known.
_SHOWN_TEXT = f"() => (document.body ? document.body.innerText : '').slice(0, {MAX_TEXT + 1})"
_BLOCK_LOG_SIZE = 50
# A click or a page load that a dialog holds up must outlive the wait for the owner's answer.
# Without a dialog the driver's own timeout ends it.
_HELD_TIMEOUT_MS = 600_000

RECORDING_FPS = 10
RECORDING_SIZE = {'width': 800, 'height': 450}
RECORDING_POLL_SECONDS = 0.5
RECORDING_STOP_SECONDS = 15.0


def playwright_installed() -> bool:
    """Whether the optional Python package is there; it is not loaded."""
    return importlib.util.find_spec("playwright") is not None


#: Where a browser with a window finds the screen of this Linux.
_SCREEN = frozenset({'DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS'})


def _with_fonts(configuration: str) -> dict[str, str]:
    """The browser's environment under WSL, with the fonts of Windows (H217). It holds no key of the hub."""
    return {**scrub_child_env(process_env, passthrough=_SCREEN.__contains__), 'FONTCONFIG_FILE': configuration}


class PlaywrightDriverError(RuntimeError):
    """Base class for bounded host-driver failures."""


class PlaywrightHostDisabled(PlaywrightDriverError):
    """The caller did not explicitly enable host browser actuation."""


class PlaywrightUnavailable(PlaywrightDriverError):
    """The optional Python runtime or its browser binary is unavailable."""


class PlaywrightTransportUnavailable(PlaywrightDriverError):
    """No transport-bound proxy exists for safe browser navigation."""


class PlaywrightOutputTooLarge(PlaywrightDriverError):
    """A browser observation exceeded its configured output budget."""


class PlaywrightRecordingFailed(PlaywrightDriverError):
    """The page's video could not be started, or could not be saved."""


class PlaywrightEgressBlocked(PlaywrightDriverError):
    """The bound transport or the request layer refused a URL; ``reason`` is named."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = str(reason)
        self.detail = str(detail or "")
        super().__init__(self.reason if not self.detail else f"{self.reason}: {self.detail}")


class PlaywrightStepStopped(PlaywrightDriverError):
    """A step the page did not let through; ``reason`` is a name the owner is told."""

    def __init__(self, reason: str, error: str = "") -> None:
        self.reason, self.error = str(reason), str(error or "")
        super().__init__(self.reason)


class _Recording:
    """One running recorder. It is stopped once, by its size watcher or by the end of the run."""

    def __init__(self, screencast, scratch: Path, stop_bytes: int) -> None:
        self.screencast, self.scratch, self.stop_bytes = screencast, scratch, stop_bytes
        self.watcher: asyncio.Task | None = None
        self.stopping: asyncio.Task | None = None

    async def watch(self) -> None:
        while True:
            await asyncio.sleep(RECORDING_POLL_SECONDS)
            try:
                size = self.scratch.stat().st_size
            except OSError:
                continue                        # not written yet
            if size >= self.stop_bytes:
                await self.stop()
                return

    async def stop(self) -> bool:
        """Whether the recorder ended and its file was saved. Cancelling a caller does not
        cancel the save that is under way."""
        if self.stopping is None:
            self.stopping = asyncio.create_task(self._stop())
        return await asyncio.shield(self.stopping)

    async def _stop(self) -> bool:
        try:
            await asyncio.wait_for(self.screencast.stop(), RECORDING_STOP_SECONDS)
            return True
        except Exception as exc:
            logger.warning('browser recorder did not save its file (%s)', type(exc).__name__)
            return False


class PlaywrightBrowserDriver:
    """Lazy async Playwright driver for injection behind ``GovernedBrowser``.

    ``playwright_factory`` mirrors ``playwright.async_api.async_playwright`` and exists
    for deterministic tests. Production callers normally use :meth:`from_env` after an
    owner explicitly enables ``JARVIS_PLAYWRIGHT_HOST=1``.
    """

    requires_kernel = True

    def __init__(
        self,
        *,
        host_enabled: bool = False,
        browser: str = "chromium",
        headless: bool = True,
        timeout_ms: int = 15_000,
        max_wait_ms: int = 30_000,
        max_extract_chars: int = 20_000,
        max_result_chars: int = 20_000,
        max_screenshot_bytes: int = 5_000_000,
        download_dir: str | Path | None = None,
        playwright_factory: Callable[[], Any] | None = None,
        allow_private_urls: bool = False,
        channel: str | None = None,
        executable_path: str | None = None,
    ) -> None:
        if browser not in SUPPORTED_BROWSERS:
            raise ValueError(f"unsupported Playwright browser: {browser}")
        for label, value in (
            ("timeout_ms", timeout_ms),
            ("max_wait_ms", max_wait_ms),
            ("max_extract_chars", max_extract_chars),
            ("max_result_chars", max_result_chars),
            ("max_screenshot_bytes", max_screenshot_bytes),
        ):
            if int(value) <= 0:
                raise ValueError(f"{label} must be positive")

        self.host_enabled = bool(host_enabled)
        self.browser_name = browser
        self.headless = bool(headless)
        self.timeout_ms = int(timeout_ms)
        self.max_wait_ms = int(max_wait_ms)
        self.max_extract_chars = int(max_extract_chars)
        self.max_result_chars = int(max_result_chars)
        self.max_screenshot_bytes = int(max_screenshot_bytes)
        self.download_dir = Path(download_dir).expanduser() if download_dir else None
        self.allow_private_urls = bool(allow_private_urls)
        self.channel = channel
        self.executable_path = executable_path
        self._factory = playwright_factory
        self._url_guard: Callable[[str], tuple[bool, str] | bool] | None = None
        self._execution_guard: Callable[[], bool] | None = None
        self._ref_resolver = None
        self._ownership_observer = None
        self._transport: PinnedResolver | None = None
        self._launched_hosts: frozenset[str] = frozenset()
        self._door_ticket = ''
        self._profile_dir: Path | None = None
        self._profile_identity: dict | None = None
        self.blocked_requests: deque[dict] = deque(maxlen=_BLOCK_LOG_SIZE)
        self._start_lock = asyncio.Lock()
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self._owned_child = None
        self._owned_browser_identity: tuple[int, float] | None = None
        self._console_records: deque[dict] = deque()
        self._console_bytes = 0
        self._console_dropped = 0
        self._console_truncated = 0
        self._console_epoch = 0
        self._console_page = None
        self._recording = None
        #: The page's native dialogs, and the last step that one of them or a script stopped (H306).
        self.dialogs = DialogWatch()
        self.stopped: PlaywrightStepStopped | None = None
        self._devtools = None
        #: How many pages the main frame has gone to.
        self._pages_seen = 0
        #: The browser or its page ended without being asked to.
        self.lost = False

    def _clear_console(self) -> None:
        self._console_records.clear()
        self._console_bytes = 0
        self._console_dropped = 0
        self._console_truncated = 0
        self._console_epoch += 1

    def _record_console(self, level: str, raw_text: str, origin: str,
                        *, shortened: bool = False) -> None:
        text = raw_text[:MAX_CONSOLE_TEXT]
        if shortened or len(raw_text) > MAX_CONSOLE_TEXT:
            self._console_truncated += 1
        # Console location is a source URL, not a frame identity. Page errors
        # have no trustworthy source location at all.
        record = {'level': level, 'text': text, 'source_origin': origin,
                  'document_epoch': self._console_epoch, '_frame_id': None}
        size = len(json.dumps(record, ensure_ascii=False).encode('utf-8'))
        while self._console_records and (len(self._console_records) >= MAX_CONSOLE_RECORDS
                                         or self._console_bytes + size > MAX_CONSOLE_BYTES):
            old = self._console_records.popleft()
            self._console_bytes -= len(json.dumps(old, ensure_ascii=False).encode('utf-8'))
            self._console_dropped += 1
        if size <= MAX_CONSOLE_BYTES:
            self._console_records.append(record)
            self._console_bytes += size
        else:
            self._console_dropped += 1

    def _on_console(self, message) -> None:
        """Playwright's fixed event fields only; never hold JSHandles or arguments."""
        try:
            raw_level = message.type
            level = raw_level if raw_level in {'log', 'info', 'warning', 'error', 'debug'} else 'other'
            raw_text = str(message.text)
            raw_url = message.location.get('url', '')
            parsed = urlparse(raw_url)
            origin = (f'{parsed.scheme}://{parsed.netloc}'
                      if parsed.scheme in {'http', 'https'} and parsed.hostname
                      and parsed.username is None and parsed.password is None
                      and (parsed.port is None or 1 <= parsed.port <= 65_535)
                      and len(parsed.netloc) <= 253 else '')
            self._record_console(level, raw_text, origin)
        except Exception:
            self._console_dropped += 1

    def _on_page_error(self, error) -> None:
        """Keep only a bounded first message line, never the Error/stack object."""
        try:
            raw = error.message
            if type(raw) is not str or not raw:
                self._console_dropped += 1
                return
            first_line = raw[:MAX_CONSOLE_TEXT + 1].splitlines()[0]
            self._record_console('error', first_line, '', shortened=first_line != raw)
        except Exception:
            self._console_dropped += 1

    def _on_console_navigation(self, frame) -> None:
        # Console locations cannot identify an execution frame. Any frame
        # navigation discards unknown-origin records; main navigation clears all.
        if self._page is None or frame is self._page.main_frame:
            self._pages_seen += 1
            self._clear_console()
            return
        self._console_epoch += 1
        self._console_records = deque(record for record in self._console_records
                                      if record['_frame_id'] not in {None, id(frame)})
        self._console_bytes = sum(len(json.dumps(item, ensure_ascii=False).encode('utf-8'))
                                  for item in self._console_records)

    def _on_lost(self, _page) -> None:
        self.lost = True

    async def console(self) -> dict:
        await self._ensure_started()
        self._assert_execution_current()
        return {'observation': 'console',
                'records': [{key: value for key, value in record.items() if key != '_frame_id'}
                            for record in self._console_records],
                'dropped': self._console_dropped,
                'truncated': self._console_truncated,
                'document_epoch': self._console_epoch, 'untrusted': True}

    @classmethod
    def from_env(cls, **kwargs) -> PlaywrightBrowserDriver:
        """Build an explicitly host-enabled driver from bounded environment settings."""
        from agents.core.env_config import env_flag

        if not env_flag("JARVIS_PLAYWRIGHT_HOST"):
            raise PlaywrightHostDisabled(
                "Playwright host actuation is disabled; set JARVIS_PLAYWRIGHT_HOST=1"
            )
        transport = kwargs.pop("transport", None)
        kwargs.setdefault("host_enabled", True)
        kwargs.setdefault("browser", env_str("JARVIS_PLAYWRIGHT_BROWSER", "chromium"))
        kwargs.setdefault("headless", env_flag("JARVIS_PLAYWRIGHT_HEADLESS", True))
        kwargs.setdefault("allow_private_urls", env_flag("JARVIS_BROWSER_ALLOW_PRIVATE_URLS"))
        configured_downloads = env_str("JARVIS_PLAYWRIGHT_DOWNLOAD_DIR", "").strip()
        if configured_downloads:
            kwargs.setdefault("download_dir", configured_downloads)
        driver = cls(**kwargs)
        if transport is None and driver.browser_name == "chromium":
            transport = PinnedResolver(mode="lan" if driver.allow_private_urls else "public")
        if transport is not None:
            driver.set_transport(transport)
        return driver

    async def __aenter__(self) -> PlaywrightBrowserDriver:
        await self._ensure_started()
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.close()

    def set_url_guard(self, guard: Callable[[str], tuple[bool, str] | bool]) -> None:
        """Bind the governance policy before startup so every request is checked."""
        if not callable(guard):
            raise ValueError("url guard must be callable")
        if self._page is not None:
            raise PlaywrightDriverError("url guard must be configured before browser startup")
        self._url_guard = guard

    def set_execution_guard(self, guard: Callable[[], bool]) -> None:
        if not callable(guard) or self._page is not None:
            raise ValueError('execution guard must be callable before browser startup')
        self._execution_guard = guard

    def set_ref_resolver(self, resolver) -> None:
        if not callable(resolver) or self._page is not None:
            raise ValueError('ref resolver must be callable before browser startup')
        self._ref_resolver = resolver

    def set_ownership_observer(self, observer) -> None:
        if not callable(observer) or self._page is not None:
            raise ValueError('ownership observer must be callable before browser startup')
        self._ownership_observer = observer

    def _assert_execution_current(self) -> None:
        if self._execution_guard is None and self._factory is not None:
            return  # isolated component fake; production requires a bound durable guard
        try:
            if self._execution_guard is not None and self._execution_guard() is True:
                return
        except Exception:
            # Guard failures are refusals; never log the exception's page data.
            logger.warning('browser execution guard raised; refusing')
        raise PlaywrightHostDisabled('approved browser task unavailable')

    def set_transport(self, resolver: PinnedResolver) -> None:
        """Bind the IP-pinning transport; navigation is refused until one is bound."""
        if not callable(getattr(resolver, "pin", None)) or not callable(
            getattr(resolver, "launch_args", None)
        ):
            raise ValueError("transport must expose pin() and launch_args()")
        if self._page is not None:
            raise PlaywrightDriverError("transport must be configured before browser startup")
        try:
            resolver.launch_args(self.browser_name)
        except BrowserTransportRefused as exc:
            raise PlaywrightTransportUnavailable(
                f"browser transport unavailable: {exc.reason}"
            ) from None
        self._transport = resolver

    @property
    def transport_bound(self) -> bool:
        """True once a pinning transport is bound (what ``GovernedBrowser`` may key on)."""
        return self._transport is not None

    @property
    def profile_dir(self) -> Path | None:
        """The per-run throw-away profile directory while the browser is up."""
        return self._profile_dir

    @property
    def profile_identity(self) -> dict | None:
        """Stable identity of the owned disposable profile for journal recovery."""
        return self._profile_identity

    @property
    def owned_browser_identity(self) -> tuple[int, float] | None:
        """PID and creation time of the native Chrome root for this fresh profile."""
        return self._owned_browser_identity

    def _profile_processes(self):
        """Find processes with this exact random profile, even after reparenting."""
        import psutil

        if self._profile_dir is None:
            return []
        marker = f'--user-data-dir={self._profile_dir}'
        found = []
        for process in psutil.process_iter(['pid', 'create_time', 'cmdline']):
            try:
                if marker in (process.info.get('cmdline') or []):
                    found.append(process)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return found

    async def _capture_owned_browser(self):
        import psutil

        if self._owned_child is None or self._profile_dir is None:
            raise PlaywrightUnavailable('native browser ownership unavailable')
        marker = f'--user-data-dir={self._profile_dir}'
        deadline = asyncio.get_running_loop().time() + 2
        while True:
            try:
                descendants = psutil.Process(self._owned_child.pid).children(recursive=True)
            except psutil.Error:
                descendants = []
            for process in descendants:
                try:
                    command = process.cmdline()
                    binary = Path(process.exe()).name.lower()
                    if (marker in command and not any(arg.startswith('--type=') for arg in command)
                            and ('chrome' in binary or 'chromium' in binary)):
                        self._owned_browser_identity = (process.pid, process.create_time())
                        return
                except psutil.Error:
                    continue
            if asyncio.get_running_loop().time() >= deadline:
                raise PlaywrightUnavailable('native browser ownership unavailable')
            await asyncio.sleep(0.05)

    async def _wait_owned_browser_exit(self):
        import psutil

        if self._factory is not None or self._profile_dir is None:
            return
        deadline = asyncio.get_running_loop().time() + 5
        while True:
            try:
                alive = bool(await asyncio.to_thread(self._profile_processes))
                if self._owned_browser_identity is not None:
                    pid, started = self._owned_browser_identity
                    try:
                        root = psutil.Process(pid)
                        alive = alive or (root.create_time() == started and root.is_running()
                                          and root.status() not in {psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD})
                    except psutil.NoSuchProcess:
                        pass
            except psutil.Error:
                raise PlaywrightDriverError('browser_lifetime_unverified') from None
            if not alive:
                return
            if asyncio.get_running_loop().time() >= deadline:
                raise PlaywrightDriverError('browser_lifetime_unverified')
            await asyncio.sleep(0.05)

    @property
    def launched_hosts(self) -> frozenset[str]:
        """Hosts the running browser can resolve (empty without a transport)."""
        return self._launched_hosts

    def _runtime_factory(self):
        if self._factory is not None:
            return self._factory
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            raise PlaywrightUnavailable(
                "Playwright is unavailable; run 'pip install playwright' and "
                "'python -m playwright install chromium'"
            ) from None
        return async_playwright

    async def _ensure_started(self):
        if self._page is not None:
            return self._page
        self._assert_execution_current()
        if not self.host_enabled:
            raise PlaywrightHostDisabled(
                "Playwright host actuation requires explicit host_enabled=True"
            )
        if self._url_guard is None:
            raise PlaywrightHostDisabled(
                "Playwright host actuation requires a per-request URL guard"
            )

        async with self._start_lock:
            if self._page is not None:
                return self._page
            try:
                manager = self._runtime_factory()()
                self._playwright = await manager.start()
                if self._factory is None:
                    try:
                        transport = getattr(getattr(manager, '_client', None), '_transport', None)
                        if transport is None:
                            connection = getattr(getattr(self._playwright, '_impl_obj', None),
                                                 '_connection', None)
                            transport = getattr(connection, '_transport', None)
                        child = getattr(transport, '_proc', None)
                    except Exception:
                        child = None
                    if child is None or not callable(getattr(child, 'wait', None)):
                        raise PlaywrightUnavailable('browser child ownership unavailable')
                    self._owned_child = child
                browser_type = getattr(self._playwright, self.browser_name)
                launch_args: list[str] = []
                proxy: dict[str, Any] = {}
                if self._transport is not None:
                    if outbound.policy().declared:      # H281: through the hub's door, for the hosts of this run only
                        way = await asyncio.to_thread(program_door.browser_way, self._transport.snapshot()['pins'])
                        if way is not None:
                            proxy['proxy'], self._door_ticket = way
                    launch_args = list(self._transport.launch_args(self.browser_name, **({'door': True} if proxy else {})))
                    self._launched_hosts = frozenset(self._transport.pinned_hosts())
                # A fresh, dedicated profile per run: cookies, storage, and history
                # never touch (or leak from) the owner's own browser profile.
                self._profile_dir, self._profile_identity = create_owned_profile()
                if self._ownership_observer is not None:
                    await self._ownership_observer('profile', self._profile_dir, self._owned_child)
                fonts = await asyncio.to_thread(wsl_paths.windows_fonts, self._profile_dir)
                self._context = await browser_type.launch_persistent_context(
                    str(self._profile_dir),
                    **({'env': _with_fonts(fonts)} if fonts else {}),
                    headless=self.headless,
                    args=[*launch_args, *([] if proxy else ['--no-proxy-server']), '--disable-background-networking',
                          '--disable-features=WebRTC'],
                    **proxy,
                    **({'channel': self.channel} if self.channel else {}),
                    **({'executable_path': self.executable_path}
                       if self.executable_path else {}),
                    accept_downloads=True,
                    service_workers="block",
                )
                if self._factory is None:
                    await self._capture_owned_browser()
                    if self._ownership_observer is not None:
                        await self._ownership_observer('native', self._profile_dir,
                                                       self._owned_browser_identity)
                self._browser = getattr(self._context, "browser", None)
                if self._url_guard is not None:
                    await self._context.route("**/*", self._route_request)
                web_socket_route = getattr(self._context, 'route_web_socket', None)
                if callable(web_socket_route):
                    await web_socket_route('**/*', self._block_web_socket)
                elif self._factory is None:
                    raise PlaywrightUnavailable('browser websocket guard unavailable')
                init_script = getattr(self._context, 'add_init_script', None)
                if callable(init_script):
                    await init_script(
                        "Object.defineProperty(window, 'RTCPeerConnection', {value: undefined, configurable: false});"
                        "Object.defineProperty(window, 'webkitRTCPeerConnection', {value: undefined, configurable: false});"
                    )
                elif self._factory is None:
                    raise PlaywrightUnavailable('browser WebRTC guard unavailable')
                self._page = await self._context.new_page()
                self._page.set_default_timeout(self.timeout_ms)
                if callable(getattr(self._page, 'on', None)):
                    self._console_page = self._page
                    self._page.on('console', self._on_console)
                    self._page.on('pageerror', self._on_page_error)
                    self._page.on('framenavigated', self._on_console_navigation)
                    self._page.on('framedetached', self._on_console_navigation)
                    self._page.on('dialog', self.dialogs.on_dialog)
                    self._page.on('crash', self._on_lost)
                    self._page.on('close', self._on_lost)
                elif self._factory is None:
                    raise PlaywrightUnavailable('browser console event boundary unavailable')
                return self._page
            except (PlaywrightHostDisabled, PlaywrightUnavailable, BrowserTransportRefused):
                await self._close_resources()
                raise
            except Exception:
                await self._close_resources()
                raise PlaywrightUnavailable(
                    "Playwright could not start; verify the selected browser binary is installed"
                ) from None

    async def _route_request(self, route) -> None:
        """Re-validate every request (redirects and subresources too) before egress."""
        url = str(route.request.url)
        try:
            # The guard runs check_ssrf → getaddrinfo (blocking DNS) and fires per
            # subresource; offload it so a slow resolver can't stall the event loop.
            allowed, reason = await asyncio.to_thread(self._egress_verdict, url)
        except Exception:
            allowed, reason = False, "guard_error"
        if allowed:
            try:
                self._assert_execution_current()
            except PlaywrightHostDisabled:
                allowed, reason = False, 'approved_task_revoked'
        if allowed:
            await route.continue_()
            return
        self._record_block(url, reason)
        await route.abort("blockedbyclient")

    async def _block_web_socket(self, route) -> None:
        """The first governed slice admits HTTP(S) only; no WebSocket dial."""
        await route.close(code=1008, reason='browser_network_policy')

    def _egress_verdict(self, url: str, *, require_pinned: bool = True) -> tuple[bool, str]:
        """Scheme allowlist → private-range denial → policy guard → pinned-host check.

        Runs for the navigation target (``require_pinned=False``: the host is pinned
        right after), every routed request, and the final URL after ``goto``.
        Reasons are stable names so a block is inspectable.
        """
        try:
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower().rstrip(".")
        except ValueError:
            return False, "invalid_url"
        scheme = (parsed.scheme or "").lower()
        if scheme not in ALLOWED_SCHEMES:
            return False, f"unsupported_scheme:{scheme or 'none'}"
        if not host:
            return False, "no_hostname"
        if not self.allow_private_urls and is_private_host_literal(host):
            return False, "private_address_denied"
        if self._url_guard is None:
            return False, "no_url_guard"
        verdict = self._url_guard(url)
        if isinstance(verdict, tuple):
            allowed, why = bool(verdict[0]), str(verdict[1] if len(verdict) > 1 else "")
        else:
            allowed, why = bool(verdict), ""
        if not allowed:
            return False, f"policy_denied:{why or 'refused'}"
        if require_pinned and self._transport is not None and host not in self._launched_hosts:
            return False, "host_not_pinned"
        return True, ""

    def _record_block(self, url: str, reason: str) -> None:
        try:
            host = (urlparse(url).hostname or "").lower()
        except ValueError:
            host = ""
        # Host only — query strings can carry tokens, and a log is forever.
        logger.info("browser egress blocked host=%s reason=%s", host or "?", reason)
        self.blocked_requests.append({"host": host, "reason": reason, "ts": time.time()})

    async def close(self) -> None:
        """Idempotently release the fresh context, browser, and Playwright runtime."""
        async with self._start_lock:
            await self._close_resources()

    async def start_recording(self, target: Path, *, stop_bytes: int) -> None:
        """Film the run's one page with Playwright's own recorder; *target* is written on stop.

        Playwright gives the recorder no size limit, so the scratch file it grows is watched
        and the recorder is stopped, not the run, once that file reaches *stop_bytes*."""
        page = await self._ensure_started()
        self._assert_execution_current()
        screencast = getattr(page, 'screencast', None)
        try:
            await screencast.start(path=target, fps=RECORDING_FPS, size=RECORDING_SIZE)
            scratch = Path(screencast._impl_obj._artifact._initializer['absolutePath'])
        except Exception as exc:
            # Named by type only: the text can hold paths.
            logger.warning('browser recorder did not start (%s)', type(exc).__name__)
            raise PlaywrightRecordingFailed('browser recorder did not start') from None
        self._recording = _Recording(screencast, scratch, int(stop_bytes))
        self._recording.watcher = asyncio.create_task(self._recording.watch())

    async def finish_recording(self) -> bool:
        """Stop the recorder and save its file; True when the size limit had stopped it before."""
        recording, self._recording = self._recording, None
        if recording is None:
            raise PlaywrightRecordingFailed('no recording is running')
        early = recording.stopping is not None
        recording.watcher.cancel()
        if not await recording.stop():
            raise PlaywrightRecordingFailed('browser recording could not be saved')
        return early

    async def _close_resources(self) -> None:
        if self._recording is not None:         # nobody asked for the file: closing the page ends it
            self._recording.watcher.cancel()
            self._recording = None
        if self._console_page is not None:
            remove = getattr(self._console_page, 'remove_listener', None)
            if callable(remove):
                for event, handler in (('console', self._on_console),
                                       ('pageerror', self._on_page_error),
                                       ('framenavigated', self._on_console_navigation),
                                       ('framedetached', self._on_console_navigation),
                                       ('dialog', self.dialogs.on_dialog),
                                       ('crash', self._on_lost), ('close', self._on_lost)):
                    with contextlib.suppress(Exception):
                        remove(event, handler)
            self._console_page = None
        self._clear_console()
        self.dialogs.forget()
        self._devtools = None
        self._page = None
        if self._door_ticket:
            program_door.DOOR.forget(self._door_ticket)
            self._door_ticket = ''
        failures = []
        for attr, method_name in (('_context', 'close'), ('_browser', 'close'),
                                  ('_playwright', 'stop')):
            resource = getattr(self, attr)
            if resource is None:
                continue
            if attr == '_browser' and callable(getattr(resource, 'is_connected', None)):
                try:
                    if not resource.is_connected():
                        setattr(self, attr, None)
                        continue
                except Exception:
                    failures.append('browser_state_unverified')
                    continue
            try:
                await getattr(resource, method_name)()
            except Exception:
                failures.append(f'{attr[1:]}_close_unverified')
            else:
                setattr(self, attr, None)
        if self._owned_child is not None:
            try:
                await asyncio.wait_for(self._owned_child.wait(), timeout=5)
                if self._owned_child.returncode is None:
                    raise RuntimeError('child exit unverified')
            except Exception:
                failures.append('child_exit_unverified')
            else:
                self._owned_child = None
        if not failures and self._profile_dir is not None:
            try:
                await self._wait_owned_browser_exit()
            except Exception:
                failures.append('browser_lifetime_unverified')
        if not failures and self._profile_dir is not None:
            directory = self._profile_dir
            if await asyncio.to_thread(remove_owned_profile, directory, self._profile_identity):
                self._profile_dir = None
                self._profile_identity = None
            else:
                failures.append('profile_remove_unverified')
        if failures:
            raise PlaywrightDriverError('browser_cleanup_unverified:' + ','.join(failures))
        self._launched_hosts = frozenset()

    # ── calls a dialog of the page can stop ──────────────────────────────────

    def _stop(self, reason: str, error: str = "") -> PlaywrightStepStopped:
        self.stopped = PlaywrightStepStopped(reason, error)
        return self.stopped

    async def reading(self, call):
        """A call that only looks: a dialog that opens meanwhile ends the step."""
        try:
            return await self.dialogs.until_dialog(call)
        except DialogOpened:
            raise self._stop('browser_dialog_open') from None

    async def _act(self, call) -> dict:
        """A call that acts. A dialog it opens is part of what happened, so the step is not taken back."""
        try:
            await self.dialogs.until_dialog(call, keep=True, limit=self.timeout_ms / 1000)
        except DialogOpened as exc:
            if not exc.started:
                raise self._stop('browser_dialog_open') from None
            return {'waits_for_dialog': True}
        return {}

    def _patience(self) -> dict:
        return {'timeout': _HELD_TIMEOUT_MS} if self.dialogs.hold else {}

    async def dialog(self, *, kind: str, message: str, answer: str, text: str | None = None) -> dict:
        """Answer the open dialog when it says exactly what was approved."""
        step = {'kind': kind, 'message': message, 'answer': answer, **({} if text is None else {'text': text})}
        self._require_approved_mutation('dialog', step)
        page = await self._ensure_started()
        self._assert_execution_current()
        before = str(page.url)
        try:
            ended = await self.dialogs.answer(step)
        except DialogRefused as exc:
            raise self._stop(str(exc)) from None
        self._assert_execution_current()
        if str(page.url) != before:         # it let the page go somewhere else
            await self._require_landing(page)
        return {'answered': answer, 'kind': kind, 'url': self._bounded_text(str(page.url), 2_048),
                **({'stopped_step': ended} if ended else {})}

    async def _require_landing(self, page) -> str:
        """The address the page ended on, when it may be shown; otherwise the page is emptied."""
        final_url = str(page.url)
        allowed, reason = await asyncio.to_thread(self._egress_verdict, final_url)
        self._assert_execution_current()
        if not allowed:
            self._record_block(final_url, reason)
            with contextlib.suppress(Exception):
                await page.goto("about:blank")
            raise PlaywrightEgressBlocked("final_url_rejected", reason)
        return final_url

    async def navigate(self, *, url: str, wait_until: str = "domcontentloaded") -> dict:
        self._assert_execution_current()
        if not self.host_enabled:
            raise PlaywrightHostDisabled(
                "Playwright host actuation requires explicit host_enabled=True"
            )
        if self._url_guard is None:
            raise PlaywrightHostDisabled(
                "Playwright host actuation requires a per-request URL guard"
            )
        if self._transport is None:
            # Request interception alone runs after Playwright has already picked a
            # network transport, so it is not an egress boundary. Without a bound
            # IP-pinning transport, do not start the browser at all.
            raise PlaywrightTransportUnavailable("browser transport unavailable")
        # Policy first, so a denied host is never even resolved (no DNS leak).
        allowed, reason = await asyncio.to_thread(
            self._egress_verdict, url, require_pinned=False
        )
        self._assert_execution_current()
        if not allowed:
            self._record_block(url, reason)
            raise PlaywrightEgressBlocked(reason)
        try:
            target = await self._transport.pin_async(url)
        except BrowserTransportRefused as exc:
            self._record_block(url, exc.reason)
            raise PlaywrightEgressBlocked(exc.reason, exc.detail) from None
        self._assert_execution_current()
        if self._page is not None and target.host not in self._launched_hosts:
            # Chromium's resolver table is fixed at launch: a new host means a fresh
            # browser (and a fresh profile) launched with the enlarged pin table.
            await self.close()
        page = await self._ensure_started()
        self._assert_execution_current()
        response = None

        async def load():
            nonlocal response
            response = await page.goto(url, wait_until=wait_until, **self._patience())

        waits = await self._act(load())
        self._assert_execution_current()
        if waits and str(page.url) in ("", "about:blank"):      # nothing of the new page is there yet
            return {"url": "", "title": "", "status": None, "pinned_ip": target.ip, **waits}
        final_url = await self._require_landing(page)
        try:
            title = "" if waits else await self.reading(page.title())
        except PlaywrightStepStopped:       # opened right after the page did: the page is there
            title, self.stopped = "", None
        self._assert_execution_current()
        return {
            "url": self._bounded_text(final_url, 2_048),
            "title": self._bounded_text(str(title), 512),
            "status": getattr(response, "status", None),
            "pinned_ip": target.ip,
            **waits,
        }

    async def observe_snapshot(
        self, *, max_chars: int | None = None, selector: str = "body"
    ) -> dict:
        """Accessibility-tree observation: the STRUCTURED_UI route before any pixel.

        Uses Playwright's ``aria_snapshot`` (``boxes=True`` where the runtime
        supports it, so elements carry a rect) bounded by ``max_chars`` (defaults to
        ``max_extract_chars``) and :data:`MAX_SNAPSHOT_ELEMENTS`.
        """
        limit = self.max_extract_chars if max_chars is None else int(max_chars)
        if limit <= 0:
            raise ValueError("max_chars must be positive")
        page = await self._ensure_started()
        self._assert_execution_current()
        locator = page.locator(selector)
        try:
            raw = await self.reading(locator.aria_snapshot(boxes=True))
        except TypeError:
            raw = await self.reading(locator.aria_snapshot())
        self._assert_execution_current()
        text = str(raw or "")
        truncated = len(text) > limit
        elements, elements_truncated = parse_aria_snapshot(text[:limit])
        return {
            "observation": "structured_ui",
            "elements": elements,
            "count": len(elements),
            "truncated": truncated or elements_truncated,
            "chars": min(len(text), limit),
            "url": self._bounded_text(str(page.url), 2_048),
        }

    async def extract(self, *, selector: str = "body") -> dict:
        page = await self._ensure_started()
        self._assert_execution_current()
        locator = page.locator(selector).first
        text = await self.reading(locator.evaluate(_SHOWN_VALUE))
        self._assert_execution_current()
        if not isinstance(text, str):
            text = str(await self.reading(locator.inner_text()))
            self._assert_execution_current()
        return {
            "text": text[:self.max_extract_chars],
            "truncated": len(text) > self.max_extract_chars,
            "url": self._bounded_text(str(page.url), 2_048),
        }

    async def screenshot(self, *, full_page: bool = True) -> dict:
        page = await self._ensure_started()
        self._assert_execution_current()
        image = bytes(await self.reading(page.screenshot(full_page=bool(full_page), type="png")))
        self._assert_execution_current()
        if len(image) > self.max_screenshot_bytes:
            raise PlaywrightOutputTooLarge("screenshot exceeds configured byte budget")
        return {
            "image_base64": base64.b64encode(image).decode("ascii"),
            "mime": "image/png",
            "bytes": len(image),
            "url": self._bounded_text(str(page.url), 2_048),
        }

    async def look(self) -> dict:
        """What the page shows now, for the owner (browser_preview.py): a picture of its visible part, its words,
        title and address. It moves nothing, and like every step it holds only while the plan is approved."""
        page = self._page
        if page is None:
            raise PlaywrightUnavailable("no page is open")
        self._assert_execution_current()
        seen = self.dialogs.until_dialog        # not ``reading``: a dialog that opens meanwhile stops no step
        picture = bytes(await seen(page.screenshot(full_page=False, type="jpeg", quality=80)))
        title = text = ""
        # A page can put something of its own in the way of its words, but not of its picture.
        with contextlib.suppress(Exception):
            async with asyncio.timeout(1.5):
                title = await seen(page.title())
                text = await seen(page.evaluate(_SHOWN_TEXT))
        self._assert_execution_current()
        return {"picture": picture, "title": str(title), "text": text if isinstance(text, str) else "",
                "url": str(page.url)}

    async def wait(self, *, selector: str | None = None, timeout_ms: int = 1_000) -> dict:
        timeout_ms = int(timeout_ms)
        if timeout_ms < 0 or timeout_ms > self.max_wait_ms:
            raise ValueError(f"wait exceeds configured maximum of {self.max_wait_ms}ms")
        page = await self._ensure_started()
        self._assert_execution_current()
        if selector:
            # Playwright treats timeout=0 as "disable timeout" (wait forever),
            # which would bypass max_wait_ms and hang a governed run — fall back
            # to the driver default so a bounded timeout always applies.
            effective = timeout_ms or self.timeout_ms
            if not await self._waited(page.locator(selector).first.wait_for(timeout=effective)):
                return {"waited": "dialog"}
            self._assert_execution_current()
            return {"waited": "selector", "selector": selector, "timeout_ms": effective}
        if not await self._waited(page.wait_for_timeout(timeout_ms)):
            return {"waited": "dialog"}
        self._assert_execution_current()
        return {"waited": "timer", "timeout_ms": timeout_ms}

    async def _waited(self, call) -> bool:
        """False when a dialog opened first: the page stands still, so there is nothing left to wait for."""
        try:
            await self.dialogs.until_dialog(call)
        except DialogOpened:
            return False
        return True

    async def click(self, *, selector: str | None = None, ref: str | None = None) -> dict:
        args = {'ref': ref} if ref is not None and selector is None else {'selector': selector}
        self._require_approved_mutation('click', args)
        page = await self._ensure_started()
        self._assert_execution_current()
        if ref is not None and selector is None and self._ref_resolver is not None:
            handle = await self.reading(self._ref_resolver(ref, 'click'))
            self._assert_execution_current()
            return {'clicked': ref, **await self._act(handle.click(**self._patience()))}
        if selector is None or ref is not None:
            raise PlaywrightHostDisabled('approved browser step required')
        return {"clicked": selector, **await self._act(page.locator(selector).first.click(**self._patience()))}

    async def type(self, *, selector: str | None = None, ref: str | None = None,
                   text: str, clear: bool = True) -> dict:
        if clear is not True:
            raise PlaywrightHostDisabled('approved browser step required')
        args = {'ref': ref, 'text': text} if ref is not None and selector is None else {'selector': selector, 'text': text}
        self._require_approved_mutation('type', args)
        page = await self._ensure_started()
        self._assert_execution_current()
        if ref is not None and selector is None and self._ref_resolver is not None:
            locator = await self.reading(self._ref_resolver(ref, 'type'))
        elif selector is not None and ref is None:
            locator = page.locator(selector).first
        else:
            raise PlaywrightHostDisabled('approved browser step required')
        self._assert_execution_current()
        write = locator.fill if clear else locator.type
        return {"typed": ref or selector, **await self._act(write(text, **self._patience()))}

    async def submit(self, *, selector: str | None = None, ref: str | None = None) -> dict:
        args = {'ref': ref} if ref is not None and selector is None else {'selector': selector}
        self._require_approved_mutation('submit', args)
        page = await self._ensure_started()
        self._assert_execution_current()
        if ref is not None and selector is None and self._ref_resolver is not None:
            locator = await self.reading(self._ref_resolver(ref, 'submit'))
        elif selector is not None and ref is None:
            locator = page.locator(selector).first
        else:
            raise PlaywrightHostDisabled('approved browser step required')
        self._assert_execution_current()
        return {"submitted": ref or selector, **await self._act(locator.press("Enter", **self._patience()))}

    async def scroll(self, *, ref: str, direction: str, pixels: int) -> dict:
        args = {'ref': ref, 'direction': direction, 'pixels': pixels}
        self._require_approved_mutation('scroll', args)
        if self._ref_resolver is None:
            raise PlaywrightHostDisabled('approved browser step required')
        handle = await self.reading(self._ref_resolver(ref, 'scroll'))
        self._assert_execution_current()
        waits = await self._act(
            handle.evaluate('(e, d) => e.scrollBy(0, d)', pixels if direction == 'down' else -pixels))
        self._assert_execution_current()
        return {'scrolled': ref, 'pixels': pixels, 'direction': direction, **waits}

    async def press(self, *, ref: str, key: str) -> dict:
        self._require_approved_mutation('press', {'ref': ref, 'key': key})
        if self._ref_resolver is None:
            raise PlaywrightHostDisabled('approved browser step required')
        handle = await self.reading(self._ref_resolver(ref, 'press'))
        self._assert_execution_current()
        waits = await self._act(handle.press(key, **self._patience()))
        self._assert_execution_current()
        return {'pressed': ref, 'key': key, **waits}

    async def back(self) -> dict:
        self._require_approved_mutation('back', {})
        page = await self._ensure_started()
        self._assert_execution_current()
        response = None

        async def leave():
            nonlocal response
            response = await page.go_back(wait_until='domcontentloaded',
                                          **{'timeout': self.timeout_ms, **self._patience()})

        waits = await self._act(leave())
        self._assert_execution_current()
        allowed, reason = await asyncio.to_thread(self._egress_verdict, page.url)
        if not allowed:
            raise PlaywrightEgressBlocked(reason)
        return {'url': self._bounded_text(page.url, 2048), 'status': getattr(response, 'status', None), **waits}

    async def execute_js(self, *, script: str, arg: Any = None) -> dict:
        """The approved script, which may change the page. No plan has a step with ``arg``."""
        if arg is not None:
            raise PlaywrightHostDisabled('approved browser step required')
        self._require_approved_mutation('execute_js', {'script': script})
        return await self._run_script(script, may_change=True)

    async def read_js(self, *, script: str) -> dict:
        """An expression that the browser ends the moment it would change anything."""
        return await self._run_script(script, may_change=False)

    async def _run_script(self, script: str, *, may_change: bool) -> dict:
        page = await self._ensure_started()
        self._assert_execution_current()
        if self._devtools is None:
            self._devtools = await self._context.new_cdp_session(page)
        seen = self._pages_seen
        try:
            result = await browser_scripts.run_script(self._devtools, self.dialogs, script, may_change=may_change)
        except browser_scripts.ScriptRefused as exc:
            raise self._stop(exc.reason, exc.error) from None
        except DialogOpened as exc:
            if not (may_change and exc.started):
                raise self._stop('browser_dialog_open') from None
            result = {'waits_for_dialog': True}     # what it returns after the answer is not kept
        self._assert_execution_current()
        if result.get('left_page'):
            with contextlib.suppress(TimeoutError):         # the script ends a moment before the next page is named
                async with asyncio.timeout(3):
                    while self._pages_seen == seen:
                        await asyncio.sleep(0.02)
            await self._require_landing(page)
        return {**result, 'url': self._bounded_text(str(page.url), 2_048)}

    async def upload(self, *, selector: str, paths: list[str] | str) -> dict:
        self._require_approved_mutation('upload', {'selector': selector, 'paths': paths})
        values = [paths] if isinstance(paths, str) else list(paths or [])
        resolved = []
        for raw_path in values:
            path = Path(raw_path).expanduser().resolve()
            if not path.is_file():
                raise ValueError(f"upload path is not a file: {path}")
            resolved.append(str(path))
        if not resolved:
            raise ValueError("upload path list is empty")
        page = await self._ensure_started()
        await page.locator(selector).first.set_input_files(resolved)
        return {"uploaded": len(resolved), "selector": selector}

    async def download(self, *, selector: str) -> dict:
        self._require_approved_mutation('download', {'selector': selector})
        if self.download_dir is None:
            raise ValueError("download_dir must be configured before downloading")
        page = await self._ensure_started()
        root = self.download_dir.resolve()
        root.mkdir(parents=True, exist_ok=True)
        async with page.expect_download() as download_info:
            await page.locator(selector).first.click()
        download = await download_info.value
        filename = self._safe_filename(getattr(download, "suggested_filename", ""))
        destination = self._unique_destination(root, filename)
        await download.save_as(destination)
        return {"saved_to": str(destination), "filename": destination.name}

    @staticmethod
    def _require_approved_mutation(action: str, args: dict) -> None:
        from .browser_kernel import physical_browser_step_allowed

        if not physical_browser_step_allowed(action, args):
            raise PlaywrightHostDisabled('approved browser step required')

    @staticmethod
    def _bounded_text(value: str, limit: int) -> str:
        return value[:limit]

    def _assert_result_budget(self, value: Any) -> None:
        try:
            encoded = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            raise PlaywrightOutputTooLarge("browser result is not serializable") from None
        if len(encoded) > self.max_result_chars:
            raise PlaywrightOutputTooLarge("browser result exceeds configured character budget")

    @staticmethod
    def _safe_filename(value: str) -> str:
        normalized = str(value or "").replace("\\", "/")
        name = Path(normalized).name
        name = re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip(" .")
        return name or "download.bin"

    @staticmethod
    def _unique_destination(root: Path, filename: str) -> Path:
        candidate = (root / filename).resolve()
        if candidate.parent != root:
            raise ValueError("download destination escaped configured directory")
        if not candidate.exists():
            return candidate
        stem, suffix = candidate.stem, candidate.suffix
        for index in range(1, 10_000):
            alternate = (root / f"{stem}-{index}{suffix}").resolve()
            if not alternate.exists():
                return alternate
        raise PlaywrightDriverError("no free download destination available")


_ARIA_LINE = re.compile(
    r'^(?P<role>[A-Za-z][A-Za-z0-9_-]*)'
    r'(?:\s+"(?P<name>(?:[^"\\]|\\.)*)")?'
    r'(?P<attrs>(?:\s*\[[^\]]*\])*)'
    r'\s*(?::\s*(?P<inline>.*))?$'
)
_ARIA_ATTR = re.compile(r"\[([^\]]*)\]")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_RECT_KEYS = ("box", "rect", "bounds")


def _parse_attrs(raw: str) -> dict[str, str | bool]:
    attrs: dict[str, str | bool] = {}
    for chunk in _ARIA_ATTR.findall(raw or ""):
        chunk = chunk.strip()
        if not chunk:
            continue
        key, sep, value = chunk.partition("=")
        attrs[key.strip()] = value.strip() if sep else True
    return attrs


def _rect_from_attrs(attrs: dict[str, str | bool]) -> dict[str, float] | None:
    """Pop a bounding box out of ``attrs`` (``[box=x,y,w,h]`` or x/y/width/height)."""
    for key in _RECT_KEYS:
        value = attrs.get(key)
        if isinstance(value, str):
            numbers = [float(n) for n in _NUMBER.findall(value)]
            if len(numbers) == 4:
                attrs.pop(key)
                return {"x": numbers[0], "y": numbers[1], "w": numbers[2], "h": numbers[3]}
    try:
        rect = {
            "x": float(attrs["x"]), "y": float(attrs["y"]),
            "w": float(attrs["width"]), "h": float(attrs["height"]),
        }
    except (KeyError, TypeError, ValueError):
        return None
    for key in ("x", "y", "width", "height"):
        attrs.pop(key)
    return rect


def parse_aria_snapshot(
    text: str, *, max_elements: int = MAX_SNAPSHOT_ELEMENTS
) -> tuple[list[dict], bool]:
    """Parse Playwright's YAML-ish aria snapshot into bounded element dicts.

    Each line is ``- role "name" [attr=value] [ref=eN]:`` (children indented) or a
    ``- text: ...`` leaf. Returns ``(elements, truncated)``; every element carries
    ``ref`` (Playwright's when present, else a stable ``n<index>``), ``role``,
    ``name``, ``depth``, ``rect`` (``None`` when the runtime emitted no box), and the
    remaining bracket attributes. Unparseable lines are kept as ``role="unknown"``
    so an observation never silently drops content.
    """
    elements: list[dict] = []
    truncated = False
    for line in str(text or "").splitlines():
        if not line.strip():
            continue
        if len(elements) >= int(max_elements):
            truncated = True
            break
        indent = len(line) - len(line.lstrip(" "))
        body = line.strip()
        if body.startswith("- "):
            body = body[2:].strip()
        elif body == "-":
            continue
        depth = indent // 2
        index = len(elements)
        element = {
            "ref": f"n{index}", "role": "unknown", "name": body[:256],
            "depth": depth, "rect": None, "attrs": {},
        }
        if body.startswith("text:"):
            element.update(role="text", name=body[5:].strip()[:256])
        else:
            match = _ARIA_LINE.match(body)
            if match:
                attrs = _parse_attrs(match.group("attrs") or "")
                name = match.group("name")
                if name is None and match.group("inline"):
                    name = match.group("inline").strip()
                ref = attrs.pop("ref", None)
                element.update(
                    role=match.group("role").lower(),
                    name=str(name or "").replace('\\"', '"')[:256],
                    rect=_rect_from_attrs(attrs),
                    attrs=attrs,
                )
                if isinstance(ref, str) and ref:
                    element["ref"] = ref[:64]
        elements.append(element)
    return elements, truncated
