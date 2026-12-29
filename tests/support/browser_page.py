"""A page of the hub's own browser that a test plays (H306, H538): it opens dialogs and stands still behind them.

::

    async with own_browser(tmp_path, monkeypatch) as hub:
        hub.page.on_click['#delete'] = ('confirm', 'Delete 3 files?')
        result = await hub.run([{'action': 'navigate', 'url': hub.origin + '/'}, {'action': 'click', 'selector': '#delete'}])

The tool, the queue, the worker, the kernel and the routes are the product's; only Playwright is a stand-in.
"""
from __future__ import annotations

import asyncio
import contextlib

from tests.support.attached_browser import browser_hub
from tests.test_h28_playwright_driver import FakeLocator, FakeManager, FakePage

ORIGIN = 'http://fixture.browser.test:45679'


class PlayedDialog:
    def __init__(self, kind: str, message: str, offered: str = '') -> None:
        self.type, self.message, self.default_value = kind, message, offered
        self.answered: tuple | None = None
        self.closed = asyncio.Event()

    async def accept(self, text=None) -> None:
        self.answered = ('accept',) if text is None else ('accept', text)
        self.closed.set()

    async def dismiss(self) -> None:
        self.answered = ('dismiss',)
        self.closed.set()


class PlayedLocator(FakeLocator):
    async def click(self, **_kwargs) -> None:
        await self.page.moves()
        await super().click()
        asked = self.page.on_click.get(self.selector)
        if asked:
            await self.page.asks(*asked).closed.wait()

    async def inner_text(self) -> str:
        await self.page.moves()
        await super().inner_text()
        return self.page.text

    async def aria_snapshot(self, **_kwargs) -> str:
        await self.page.moves()
        return '- button "Delete"'


class PlayedElement:
    def __init__(self, page, role: str, name: str, does) -> None:
        self.page, self.role, self.name, self.does, self.value = page, role, name, does, ''

    async def element_handle(self):
        return self

    async def is_visible(self) -> bool:
        return True

    async def evaluate(self, _script) -> dict:
        return {'connected': True, 'hidden': False, 'disabled': False, 'role': self.role, 'name': self.name,
                'target': '', 'focus': True}

    async def click(self, **_kwargs) -> None:
        await self.page.moves()
        self.page.calls.append(('click', self.name))
        if self.does is not None:
            self.does()

    async def fill(self, text: str, **_kwargs) -> None:
        self.value = text


class PlayedFrame:
    def __init__(self, page) -> None:
        self.page, self.elements = page, []

    @property
    def url(self) -> str:
        return self.page.url

    def locator(self, _selector):
        return self

    async def count(self) -> int:
        return len(self.elements)

    def nth(self, index: int) -> PlayedElement:
        return self.elements[index]


class PlayedPage(FakePage):
    def __init__(self) -> None:
        super().__init__()
        self.handlers: dict = {}
        self.dialogs: list[PlayedDialog] = []
        self.on_click: dict = {}
        self.text = 'words of the page'
        self.frames: list = []
        self.main_frame = object()
        #: What Chrome answers a script with, and every script it was given.
        self.script = lambda _source: {'result': {'value': {'kind': 'string', 'text': 'read', 'length': 4}}}
        self.scripts: list[dict] = []

    def on(self, event: str, handler) -> None:
        self.handlers[event] = handler

    def remove_listener(self, event: str, _handler) -> None:
        self.handlers.pop(event, None)

    def locator(self, selector: str) -> PlayedLocator:
        return PlayedLocator(self, selector)

    def asks(self, *words: str) -> PlayedDialog:
        """The page opens a dialog; without a listener Playwright closes it."""
        self.dialogs.append(PlayedDialog(*words))
        self.handlers['dialog'](self.dialogs[-1])
        return self.dialogs[-1]

    async def moves(self) -> None:
        """No call into the page ends while a dialog is open."""
        for dialog in self.dialogs:
            await dialog.closed.wait()

    def has(self, role: str, name: str, does=None) -> None:
        """An element that a snapshot finds and an approved step uses; *does* is called when it is clicked."""
        if not self.frames:
            self.main_frame = PlayedFrame(self)
            self.frames = [self.main_frame]
        self.main_frame.elements.append(PlayedElement(self, role, name, does))

    async def evaluate(self, script, arg=None):
        await self.moves()
        return self.text if 'innerText' in script else await super().evaluate(script, arg)

    async def goto(self, url: str, **_kwargs):
        await self.moves()
        return await super().goto(url)

    async def wait_for_timeout(self, value) -> None:
        await self.moves()
        await super().wait_for_timeout(value)

    async def screenshot(self, **kwargs) -> bytes:
        await self.moves()
        return await super().screenshot(**kwargs)

    # The DevTools session of the page.
    async def send(self, method: str, params: dict) -> dict:
        await self.moves()
        self.scripts.append({'method': method, **params})
        return self.script(params['expression'])


@contextlib.asynccontextmanager
async def own_browser(tmp_path, monkeypatch):
    from agents.core.browser_playwright import PlaywrightBrowserDriver

    async with browser_hub(tmp_path, monkeypatch, ORIGIN, serve=False) as hub:
        hub.page = PlayedPage()

        def make_driver():
            manager = FakeManager()
            manager.playwright.context.page = hub.page

            async def new_cdp_session(_page):
                return hub.page

            manager.playwright.context.new_cdp_session = new_cdp_session
            return PlaywrightBrowserDriver(host_enabled=True, allow_private_urls=True,
                                           playwright_factory=lambda: manager)

        async def run(steps, **more) -> dict:
            asked = await hub.ask(steps, **more)
            assert asked.get('reason') == 'approval_required', asked
            return await (await hub.accept(asked['task_id']))

        hub.runtime.driver_factory = make_driver
        hub.run = run
        try:
            yield hub
        finally:
            for sid in list(hub.runtime.sessions):
                await hub.runtime.close_owner_session(sid)
