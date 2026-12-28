"""web_dates.py: the dates that a page, its server or a search service states (H607).

Every date here is a claim of somebody outside, never a finding of the hub, and none is worked
out: a value that is no full date, a date that only stands in the text, and two dates that
disagree are all "not known" (``None``). What is given back is built from the parsed date, so no
words of a page can travel in it: ``2025-03-14``, or ``2025-03-14T08:00:00Z`` when the claim has
a time and says its zone.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from itertools import islice
from typing import Any

_MAX_CLAIM_CHARS = 64
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}(?:[Tt ]\d{2}:\d{2}.*)?")
#: The form of an HTTP header, which Tavily uses too: ``Tue, 11 Mar 2025 17:00:00 GMT``.
_HTTP = re.compile(r"[A-Z][a-z]{2}, \d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2} (?:GMT|UTC|[+-]\d{4})")
#: What an unset clock writes where a date belongs.
_UNSET = date(1970, 1, 1)
_OLDEST_YEAR = 1000

_PUBLISHED_META = frozenset({"article:published_time", "datepublished", "dcterms.issued", "dc.date.issued"})
_MODIFIED_META = frozenset({"article:modified_time", "datemodified", "og:updated_time", "dcterms.modified"})
_PUBLISHED_CLASS = frozenset({"dt-published", "published"})
_MODIFIED_CLASS = frozenset({"dt-updated", "updated"})
#: How many marks of one kind are looked at, and how far up a mark's surroundings are: a page made
#: to be slow has no end of both.
_MAX_NODES = 200
_MAX_DEPTH = 100


def claimed_date(value: object) -> str | None:
    """*value* as a date in the one form above, or None when it states no usable date."""
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > _MAX_CLAIM_CHARS:
        return None
    try:
        if _ISO.fullmatch(text):
            when = datetime.fromisoformat(text.upper())
        elif _HTTP.fullmatch(text):
            when = parsedate_to_datetime(text)
        else:
            return None
        if when.year < _OLDEST_YEAR:
            return None
        if when.tzinfo is not None:
            when = when.astimezone(UTC)
    except (ValueError, TypeError, OverflowError):
        return None
    if when.date() == _UNSET or when.date() > (datetime.now(UTC) + timedelta(days=1)).date():
        return None
    # Without a zone the hour names no moment; the day is what was said.
    return when.strftime("%Y-%m-%dT%H:%M:%SZ") if when.tzinfo is not None else when.date().isoformat()


def _one(claims: Iterable[object]) -> tuple[bool, str | None]:
    """(whether anything was stated, the one date all of *claims* agree on)."""
    dates = {found for found in map(claimed_date, claims) if found}
    days = {found[:10] for found in dates}
    if len(days) != 1:
        return bool(dates), None
    moments = {found for found in dates if len(found) > 10}
    # Two hours of one day: the day is what they agree on.
    return True, moments.pop() if len(moments) == 1 else days.pop()


def _first(levels: Iterable[Iterable[object]]) -> str | None:
    """The date of the first level that states one; a level that contradicts itself ends the search."""
    for claims in levels:
        stated, found = _one(claims)
        if stated:
            return found
    return None


def _describes_page(kind: object) -> int:
    """1 for an article, 2 for a page, 0 for a thing on it (a comment, an event, a review)."""
    names = [str(name).rstrip("/").rsplit("/", 1)[-1] for name in (kind if isinstance(kind, list) else [kind])]
    if any(name.endswith(("Article", "Posting")) or name == "Report" for name in names):
        return 1
    return 2 if any(name.endswith("Page") or name in ("CreativeWork", "Dataset") for name in names) else 0


def _json_ld(soup: Any) -> Iterator[tuple[int, dict]]:
    """The nodes at the top of the page's JSON-LD that describe the page itself."""
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}, limit=_MAX_NODES):
        try:
            data = json.loads(script.string or "")
        except (ValueError, RecursionError):
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes[:_MAX_NODES]:
            graph = node.get("@graph") if isinstance(node, dict) else None
            for one in [node, *(graph[:_MAX_NODES] if isinstance(graph, list) else [])]:
                rank = _describes_page(one.get("@type")) if isinstance(one, dict) else 0
                if rank:
                    yield rank, one


def _of_the_page(tag: Any) -> bool:
    """False for a mark inside something that is not the page (a comment's own date)."""
    for depth, parent in enumerate(tag.parents):
        if depth >= _MAX_DEPTH:
            return False
        if parent.has_attr("itemscope"):
            kind = parent.get("itemtype")
            return not kind or bool(_describes_page(str(kind).split()))
    return True


def page_dates(soup: Any) -> tuple[str | None, str | None]:
    """(published, modified) as the page marks them for machines; the text is not searched."""
    metas = [({str(tag.get(name) or "").strip().lower() for name in ("property", "name", "itemprop")}, tag)
             for tag in soup.find_all("meta", content=True)]
    nodes = list(_json_ld(soup))
    times = [(set(str(tag.get("itemprop") or "").lower().split()), set(tag.get("class") or ()), tag)
             for tag in soup.find_all("time", datetime=True)]

    def read(names: frozenset, key: str, classes: frozenset, extra: str = "") -> str | None:
        return _first((
            [tag["content"] for tag in islice((tag for named, tag in metas if named & names), _MAX_NODES)
             if _of_the_page(tag)],
            [node.get(key) for rank, node in nodes if rank == 1],
            [node.get(key) for rank, node in nodes if rank == 2],
            [tag["datetime"] for tag in islice((tag for props, marks, tag in times if key.lower() in props
                                                or marks & classes or (extra and tag.has_attr(extra))), _MAX_NODES)
             if _of_the_page(tag)],
        ))

    return (read(_PUBLISHED_META, "datePublished", _PUBLISHED_CLASS, "pubdate"),
            read(_MODIFIED_META, "dateModified", _MODIFIED_CLASS))


__all__ = ["claimed_date", "page_dates"]
