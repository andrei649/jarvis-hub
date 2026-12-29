"""What the hub's own browser showed after its last approved steps, for the owner to see (H308, H541, H216).

After each step that can change a page the runtime takes a picture of the visible part and the words of the page,
while the approval of that step still holds. The preview pane shows them; asking for one reaches neither Chrome nor
the network, does not lengthen the life of a page and needs no approval of its own.

Everything is kept in memory only: one picture and one text for each page, replaced by the next, dropped at once when
the owner closes the page or forgets it, and :data:`KEEP_SECONDS` after a page has closed by itself. It is never
written down, never logged and never given to a model.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from .browser_scripts import plain

#: How long the last picture of a page that is closed can still be seen.
KEEP_SECONDS = 600.0
#: The pages of the open sessions (four at most) and of the runs that ended last.
MAX_PAGES = 8
MAX_PICTURE_BYTES = 3_000_000
MAX_TEXT = 100_000
MAX_TITLE = 200
#: A page that cannot be pictured in this time keeps its last picture; the plan goes on.
LOOK_SECONDS = 4.0
#: The steps after which a page may look different. The last step of a plan is always followed by a look.
CHANGES = frozenset({'navigate', 'click', 'type', 'submit', 'scroll', 'press', 'back', 'execute_js', 'dialog', 'wait'})
#: This start of the hub. A pane that remembers another one knows that the page it had was closed by a restart.
HUB_RUN = secrets.token_hex(8)

logger = logging.getLogger('jarvis.browser.preview')


def shown_address(url: object) -> tuple[str, bool]:
    """The address without its query and fragment, which can hold a sign-in, and whether something was left out."""
    try:
        parts = urlsplit(str(url))
        if parts.scheme not in {'http', 'https'} or not parts.hostname or '@' in parts.netloc:
            return '', False
    except ValueError:
        return '', False
    return f'{parts.scheme}://{parts.netloc}{parts.path or "/"}'[:2_000], bool(parts.query or parts.fragment)


@dataclass
class PagePreview:
    id: str
    kind: str                       # 'session', or 'run' for a plan that closes its browser when it is done
    agent: str
    title: str = ''
    address: str = ''
    address_cut: bool = False
    picture: bytes = b''
    text: str = ''
    text_cut: bool = False
    #: Counts the pictures of all pages, so that a newer one always has a higher number.
    number: int = 0
    taken_at: float = 0.0
    generation: int = 0
    #: Why the page is gone, or '' while its browser is open.
    ended: str = ''


class PagePreviews:
    def __init__(self) -> None:
        self.pages: dict[str, PagePreview] = {}
        self._number = 0
        self._timers: dict[str, asyncio.TimerHandle] = {}

    async def look(self, driver, page_id: str, *, kind: str, agent: str, generation: Callable[[], int]) -> None:
        """Keep what the page of *driver* shows now. A page that cannot be seen is no reason to stop a plan."""
        look = getattr(driver, 'look', None)
        if not callable(look):
            return
        try:
            async with asyncio.timeout(LOOK_SECONDS):
                seen = await look()
            picture, text = bytes(seen['picture']), plain(seen['text'])
            title, (address, cut) = plain(seen['title']), shown_address(seen['url'])
        except Exception as exc:
            logger.debug('a page could not be pictured (%s)', type(exc).__name__)
            return
        self._keep(PagePreview(
            page_id, kind, agent, title=' '.join(title.split())[:MAX_TITLE], address=address, address_cut=cut,
            picture=picture if len(picture) <= MAX_PICTURE_BYTES else b'', text=text[:MAX_TEXT],
            text_cut=len(text) > MAX_TEXT, generation=generation()))

    def stays_open(self, page_id: str, *, agent: str, url: str) -> None:
        """A page that no picture could be taken of, for one because it asks something while it loads, has its place
        too: the owner can answer it, hold it and close it."""
        if page_id not in self.pages:
            address, cut = shown_address(url)
            self._keep(PagePreview(page_id, 'session', agent, address=address, address_cut=cut))

    def _keep(self, page: PagePreview) -> None:
        self._number += 1
        page.number, page.taken_at = self._number, time.time()
        self.pages.pop(page.id, None)           # the newest page stands last
        self.pages[page.id] = page
        for ended in [page.id for page in self.pages.values() if page.ended][:max(0, len(self.pages) - MAX_PAGES)]:
            self.forget(ended)

    def end(self, page_id: str, why: str) -> None:
        """The browser of the page is gone; its last picture goes a little later."""
        page = self.pages.get(page_id)
        if page is None or page.ended:
            return
        page.ended = why
        self._timers[page_id] = asyncio.get_running_loop().call_later(KEEP_SECONDS, self.forget, page_id)

    def forget(self, page_id: str) -> bool:
        timer = self._timers.pop(page_id, None)
        if timer is not None:
            timer.cancel()
        return self.pages.pop(page_id, None) is not None
