"""
digest.py — H12.23 Composable multi-source digest + idea-reality scorer.

A small, *composable* digest engine: several weighted sources (news / Reddit /
arXiv / HN / YouTube / HF — anything with an RSS, Atom or JSON feed) are fetched, merged,
deduped, and ranked by a composite of source weight × recency × an
**idea-reality score** that demotes hype and promotes substance (numbers,
releases, papers, code). Sources share one URL-template shape, so adding a feed
is one line.

The HTTP fetch is **injected** (``fetcher``), so the engine is fully
offline-testable; the live fetch uses the shared ``PluginHTTPClient``. Signed,
packaged skills that wrap this engine are a downstream/offline-gated follow-up.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from typing import Awaitable, Callable, Optional
from urllib.parse import quote_plus

from .security import taint

# defusedxml hardens parsing of the untrusted RSS/Atom feeds this module fetches
# (Python's stdlib xml.etree is unsafe on hostile input — entity-expansion DoS).
# Drop-in: exposes fromstring + ParseError; rejects DTD/entity attacks as ValueError.
# Optional at import time: if it's missing we disable feed parsing (parse to empty)
# rather than crash the whole server — and never fall back to the unsafe stdlib parser.
try:
    import defusedxml.ElementTree as ET

    _XML_OK = True
except ImportError:  # pragma: no cover - only when the optional dep is uninstalled
    ET = None
    _XML_OK = False

logger = logging.getLogger("jarvis.digest")

# Substance vs hype lexicons for the idea-reality score.
_SUBSTANCE = re.compile(
    r"\b(release[ds]?|shipp?(?:ed|ing)?|benchmark|dataset|open[\s-]?source|"
    r"paper|results?|code|sdk|api|version|v?\d+(?:\.\d+)+|\d+%|\$\d|launch(?:ed)?)\b",
    re.IGNORECASE,
)
_HYPE = re.compile(
    r"\b(revolutionary|breakthrough|game[\s-]?chang\w+|insane|mind[\s-]?blow\w+|"
    r"unbelievable|will change everything|shocking|secret|you won'?t believe)\b",
    re.IGNORECASE,
)


def idea_reality_score(text: str) -> float:
    """0..1 — higher = more concrete/substantive, lower = more hype. Neutral=0.5."""
    if not text:
        return 0.5
    substance = len(_SUBSTANCE.findall(text))
    hype = len(_HYPE.findall(text))
    if substance == 0 and hype == 0:
        return 0.5
    raw = (substance - hype) / (substance + hype)   # -1..1
    return round(0.5 + 0.5 * raw, 3)                 # 0..1


def feed_date(value: str) -> str:
    """A feed's own date in one spelling, or ``""`` when it states none that can be read.

    A date with a zone becomes UTC (``2026-03-02T07:30:00Z``). One without a time or without
    a zone stays a plain day: the missing part is never filled in.
    """
    value = " ".join(value.split())
    if not value or len(value) > 64:
        return ""
    try:
        if re.match(r"\d{4}-\d\d-\d\d", value):
            if len(value) == 10:
                return date.fromisoformat(value).isoformat()
            when = datetime.fromisoformat(value.upper())
        else:
            if re.fullmatch(r"(?:[A-Za-z]{3}, ?)?\d{1,2} [A-Za-z]{3} \d{4}", value):
                value += " 00:00:00"
            when = parsedate_to_datetime(value)
            if when.tzinfo is None and value.endswith("-0000"):  # RFC 5322: UTC, sender's zone unknown
                when = when.replace(tzinfo=UTC)
        if when.tzinfo is None:
            return when.date().isoformat()
        when = when.astimezone(UTC)
    except (ValueError, TypeError, IndexError, OverflowError):
        return ""
    return when.replace(microsecond=0, tzinfo=None).isoformat() + "Z"


def _one_line(value: object) -> str:
    if isinstance(value, int) and not isinstance(value, bool):  # a JSON Feed id may be a number
        value = str(value)
    return " ".join(_sound(value).split()) if isinstance(value, str) else ""


def _sound(text: str) -> str:
    """*text* without the half characters JSON can escape, which no answer could be sent with."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _json_feed_entries(text: str) -> Optional[list[dict]]:
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(doc, dict) or not isinstance(doc.get("items"), list)
            or not re.match(r"https?://jsonfeed\.org/version/", _one_line(doc.get("version")))):
        return None
    return [{
        "id": _one_line(item.get("id")),
        "title": _one_line(item.get("title")),
        "link": _one_line(item.get("url")) or _one_line(item.get("external_url")),
        "summary": next((_sound(item[key]).strip() for key in ("summary", "content_text", "content_html")
                         if isinstance(item.get(key), str) and item[key].strip()), ""),
        "date": next(filter(None, (feed_date(_one_line(item.get(key)))
                                   for key in ("date_published", "date_modified"))), ""),
    } for item in doc["items"] if isinstance(item, dict)]


def _xml_text(node, *names: str) -> str:
    """The text of the first child called one of *names* that has any."""
    for name in names:
        el = node.find(name)
        text = "".join(el.itertext()).strip() if el is not None else ""
        if text:
            return text
    return ""


def _xml_link(node) -> str:
    """The entry's own page: an Atom entry may also link its PDF, its comments or itself."""
    links = [(el.get("rel") or "alternate", (el.get("href") or el.text or "").strip())
             for el in node.findall("link")]
    return next((href for rel, href in links if rel == "alternate" and href), "")


def feed_entries(text: str) -> Optional[list[dict]]:
    """Every entry of an RSS, Atom or JSON Feed document, or ``None`` when *text* is not one.

    Each entry is ``{id, title, link, summary, date}``; what the feed leaves out is ``""``.
    """
    text = text.lstrip("\ufeff \t\r\n")
    if text.startswith("{"):
        return _json_feed_entries(text)
    if not text.startswith("<"):
        return None
    if not _XML_OK:
        logger.warning("RSS and Atom parsing disabled: defusedxml is not installed.")
        return None
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError):
        # ValueError covers defusedxml's DTD/entity-attack rejections (DefusedXmlException);
        # a malformed or hostile document is not a feed, and it does not crash the brief.
        return None
    # strip namespaces so Atom + RSS parse uniformly
    for el in root.iter():
        el.tag = el.tag.rsplit("}", 1)[-1]
    if root.tag not in ("rss", "RDF", "feed"):
        return None
    # One inside another is that one's text, as no feed means it: read as entries too, thousands of
    # them would each read all that is inside them.
    entries, waiting = [], [root]
    while waiting:
        node = waiting.pop()
        if node.tag in ("item", "entry"):
            entries.append(node)
        else:
            waiting.extend(reversed(node))
    entries.sort(key=lambda node: node.tag != "item")
    return [{
        "id": _one_line(_xml_text(node, "guid", "id")),
        "title": _one_line(_xml_text(node, "title")),
        "link": _xml_link(node),
        "summary": _xml_text(node, "summary", "description"),
        "date": next(filter(None, (feed_date(_xml_text(node, name))
                                   for name in ("pubDate", "published", "date", "updated"))), ""),
    } for node in entries]


def parse_feed(text: str, limit: int = 20) -> list[dict]:
    """The titled entries of an RSS, Atom or JSON Feed → [{title, link, summary, date}]."""
    titled = [entry for entry in feed_entries(text) or [] if entry["title"]]
    return [{key: entry[key] for key in ("title", "link", "summary", "date")} for entry in titled[:limit]]


class DigestSource:
    """One weighted feed. ``url_template`` may contain ``{topic}`` (URL-encoded)."""

    def __init__(self, name: str, url_template: str, weight: float = 1.0,
                 fetcher: Optional[Callable[[str], Awaitable[str]]] = None) -> None:
        self.name = name
        self.url_template = url_template
        self.weight = float(weight)
        self._fetcher = fetcher

    def url_for(self, topic: str) -> str:
        return self.url_template.replace("{topic}", quote_plus(topic or ""))

    async def fetch(self, topic: str = "", limit: int = 20) -> list[dict]:
        if self._fetcher is None:
            return []
        try:
            text = await self._fetcher(self.url_for(topic))
        except Exception:
            logger.warning("digest source %s fetch failed", self.name, exc_info=True)
            return []
        items = parse_feed(text, limit)
        for it in items:
            it["source"] = self.name
            it["weight"] = self.weight
        # TASK-3/H23.6: every digest source is an external feed — mark
        # each item so any action later built from it escalates through the
        # kernel instead of auto-executing.
        return [taint.mark(it, source=self.name) for it in items]


# Built-in source templates. The fetcher is supplied at build time.
SOURCE_TEMPLATES = {
    "hn": "https://hnrss.org/newest?q={topic}",
    "reddit": "https://www.reddit.com/search.rss?q={topic}&sort=top",
    "arxiv": "https://export.arxiv.org/api/query?search_query=all:{topic}&max_results=20",
    "youtube": "https://www.youtube.com/feeds/videos.xml?search_query={topic}",
    "news": "https://news.google.com/rss/search?q={topic}",
}


class DigestAggregator:
    """Fetch all sources, dedupe, and rank by weight × reality × recency."""

    def __init__(self, sources: Optional[list[DigestSource]] = None) -> None:
        self.sources = sources or []

    async def run(self, topic: str = "", limit: int = 10) -> dict:
        seen: set[str] = set()
        ranked: list[dict] = []
        # Fetch the independent feeds concurrently; gather preserves source order,
        # so first-seen-wins dedupe and the scoring stay byte-identical.
        batches = await asyncio.gather(*(src.fetch(topic) for src in self.sources))
        for items in batches:
            for item in items:
                key = (item.get("link") or item.get("title", "")).lower().strip()
                if not key or key in seen:
                    continue
                seen.add(key)
                reality = idea_reality_score(f"{item['title']} {item.get('summary', '')}")
                item["reality"] = reality
                # composite: source weight, biased by substance (0.5..1.5 multiplier)
                item["score"] = round(item["weight"] * (0.5 + reality), 4)
                ranked.append(item)
        ranked.sort(key=lambda it: it["score"], reverse=True)
        top = ranked[:limit]
        return {
            "topic": topic,
            "count": len(top),
            "sources": [s.name for s in self.sources],
            # TASK-3/H23.6: carry the taint mark through to the ranked output —
            # every item is external feed content, so downstream consumers that
            # build an action from a digest item need to see it.
            "items": [{k: it[k] for k in ("title", "link", "date", "source", "reality", "score",
                                           "tainted", "taint_source") if k in it}
                      for it in top],
        }


def build_default_aggregator(
        fetcher: Callable[[str], Awaitable[str]],
        weights: Optional[dict] = None,
        names: Optional[list[str]] = None) -> DigestAggregator:
    """Compose an aggregator over the built-in templates with a shared fetcher."""
    weights = weights or {}
    names = names or list(SOURCE_TEMPLATES)
    sources = [
        DigestSource(name, SOURCE_TEMPLATES[name], weight=weights.get(name, 1.0), fetcher=fetcher)
        for name in names if name in SOURCE_TEMPLATES
    ]
    return DigestAggregator(sources)
