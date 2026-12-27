"""The documentation inside the app, served read-only from the list of public pages (H165, H575, H653).

``agents/core/help_index.py`` has the list and everything that is looked up for a page. What holds here:

- The slug of a request is only ever a key of that list, never joined into a path, so ``../``, encoded traversal
  and unknown slugs are all 404.
- A file is read from the install root, must be a regular file (a symlink is refused) and is capped at
  ``MAX_DOC_CHARS``.
- The body is Markdown text for the HUD's React-only renderer (frontend/src/markdown.tsx), which never turns it
  into HTML.
"""
from __future__ import annotations

import asyncio
import functools
import threading
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import PlainTextResponse

from agents import __version__
from agents.core import help_index
from agents.core.help_index import heading_anchor, sections  # noqa: F401 - the anchors a link is made of
from agents.core.routers._deps import user_guard
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["help"], dependencies=[Depends(user_guard)])

_ROOT = help_index.ROOT
MAX_DOC_CHARS = help_index.MAX_DOC_CHARS
#: Empty where the documentation was left out: the hub starts without it.
_CATALOG = help_index.catalog(_ROOT) if (_ROOT / help_index.LIST).is_file() else help_index.Catalog((), {})
#: slug → the page. Order is the order the HUD lists them.
DOCS: dict[str, help_index.Page] = dict(_CATALOG.pages)
_lock = threading.Lock()
_read_before: dict[str, tuple[tuple, help_index.Reading]] = {}


def page_href(slug: str, place: str = "") -> str:
    return f"/v2/console/docs?doc={quote(slug)}" + (f"#{quote(place)}" if place else "")


@functools.lru_cache(maxsize=1)
def _places() -> dict[str, dict[str, str]]:
    return help_index.all_places(_CATALOG, _ROOT)


def _read(slug: str) -> help_index.Reading | None:
    """The page as the app shows it. Made again when the file changed."""
    page = DOCS[slug]
    path = _ROOT / page.path
    try:
        stat = path.stat()
        key = (str(path), page, stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None
    with _lock:
        kept = _read_before.get(slug)
    if kept and kept[0] == key and not path.is_symlink():
        return kept[1]
    text = help_index.text_of(page, version=__version__, root=_ROOT)
    if text is None:
        return None
    made = help_index.reading(page, help_index.relink(text, page, _CATALOG, _places(), page_href))
    with _lock:
        _read_before[slug] = (key, made)
    return made


def _book() -> list[help_index.Reading]:
    return [read for slug in DOCS if (read := _read(slug)) is not None]


@router.get("/api/help/docs")
async def help_docs_list():
    def rows() -> list[dict]:
        read = {slug: _read(slug) for slug in DOCS}
        return [{"slug": slug, "title": page.title, "group": page.group, "available": read[slug] is not None,
                 "summary": read[slug].summary if read[slug] else "",
                 "sections": [{key: row[key] for key in ("anchor", "title", "names")}
                              for row in sections(read[slug].text[:MAX_DOC_CHARS])] if read[slug] else []}
                for slug, page in DOCS.items()]

    return nocache_json({"version": __version__, "groups": list(_CATALOG.groups), "docs": await asyncio.to_thread(rows)})


@router.get("/api/help/search")
async def help_docs_search(q: str = Query("", max_length=200), limit: int = Query(20, ge=1, le=50)):
    """The parts of the pages that hold the words of *q*, best first."""
    def find() -> list[dict]:
        return help_index.search([part for read in _book() for part in read.parts], q, limit)

    return nocache_json({"query": q, "results": await asyncio.to_thread(find)})


@router.get("/api/help/index.json")
async def help_docs_index():
    """Every page with its address, its parts and a digest of its text, for a program that reads them."""
    book = await asyncio.to_thread(_book)
    return nocache_json(help_index.index(book, version=__version__, href=page_href))


@router.get("/api/help/llms.txt", response_class=PlainTextResponse)
async def help_docs_llms(full: bool = False):
    """The pages as a list for a language model; with ``full`` their whole text."""
    book = await asyncio.to_thread(_book)
    text = help_index.llms(book, _CATALOG.groups, version=__version__, href=lambda slug, _place: f"/api/help/docs/{slug}")
    if full:
        text += "\n\n" + "\n\n".join(read.text for read in book)
    return PlainTextResponse(text, headers={"Cache-Control": "no-store"})


@router.get("/api/help/docs/{slug}")
async def help_docs_read(slug: str):
    if slug not in DOCS:
        return nocache_json({"error": "no such document"}, status_code=404)
    read = await asyncio.to_thread(_read, slug)
    if read is None:
        return nocache_json({"error": "that document is not available in this install"}, status_code=404)
    return nocache_json({"slug": slug, "title": DOCS[slug].title, "markdown": read.text[:MAX_DOC_CHARS],
                         "truncated": len(read.text) > MAX_DOC_CHARS})
