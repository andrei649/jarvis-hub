"""H12.23: composable multi-source digest + idea-reality scorer.

Sources are weighted RSS/Atom feeds; results are merged, deduped, and ranked by
source weight × an idea-reality score that demotes hype and promotes substance.
The HTTP fetch is injected, so the whole engine runs offline.
"""
import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from core.digest import (  # noqa: E402
    idea_reality_score, parse_feed, DigestSource, DigestAggregator,
    build_default_aggregator, SOURCE_TEMPLATES,
)
from core.security import taint  # noqa: E402
import agents.web as web  # noqa: E402


# ── idea-reality score ────────────────────────────────────────────

def test_score_neutral_when_no_signal():
    assert idea_reality_score("a quiet update") == 0.5
    assert idea_reality_score("") == 0.5


def test_substance_scores_high_hype_scores_low():
    assert idea_reality_score("Model v2.1 released with benchmark results and code") > 0.7
    assert idea_reality_score("This revolutionary breakthrough will change everything") < 0.3


# ── feed parsing (RSS + Atom) ─────────────────────────────────────

_RSS = """<rss><channel>
  <item><title>Alpha release v1.2</title><link>http://x/a</link><description>ships code</description></item>
  <item><title>Beta news</title><link>http://x/b</link></item>
</channel></rss>"""

_ATOM = """<feed xmlns="http://www.w3.org/2005/Atom">
  <entry><title>Paper on datasets</title><link href="http://y/p"/><summary>results</summary></entry>
</feed>"""


def test_parse_rss_and_atom():
    rss = parse_feed(_RSS)
    assert [i["title"] for i in rss] == ["Alpha release v1.2", "Beta news"]
    assert rss[0]["link"] == "http://x/a"
    atom = parse_feed(_ATOM)
    assert atom[0]["title"] == "Paper on datasets" and atom[0]["link"] == "http://y/p"


def test_parse_bad_xml_is_safe():
    assert parse_feed("<not xml") == []


# ── source: injectable fetch (offline) ────────────────────────────

def _fetcher(mapping):
    async def f(url):
        for frag, xml in mapping.items():
            if frag in url:
                return xml
        return "<rss><channel></channel></rss>"
    return f


async def test_source_fetch_tags_source_and_weight():
    src = DigestSource("hn", "http://h/?q={topic}", weight=2.0, fetcher=_fetcher({"h/": _RSS}))
    items = await src.fetch("ai")
    assert items and items[0]["source"] == "hn" and items[0]["weight"] == 2.0


async def test_source_url_encodes_topic():
    captured = {}

    async def f(url):
        captured["url"] = url
        return _RSS
    src = DigestSource("news", "http://n/?q={topic}", fetcher=f)
    await src.fetch("large models")
    assert "large+models" in captured["url"]


async def test_source_fetch_failure_is_graceful():
    async def boom(url):
        raise RuntimeError("network down")
    assert await DigestSource("x", "http://x/{topic}", fetcher=boom).fetch("t") == []


# ── aggregator: dedup + weighted ranking ──────────────────────────

async def test_aggregator_dedupes_and_ranks():
    # two sources; one returns a substantive item, the other a hype dup + a hype item
    s1 = DigestSource("a", "a/{topic}", weight=1.0, fetcher=_fetcher({"a/": _RSS}))
    hype = """<rss><channel>
      <item><title>Alpha release v1.2</title><link>http://x/a</link></item>
      <item><title>Shocking secret you won't believe</title><link>http://x/c</link></item>
    </channel></rss>"""
    s2 = DigestSource("b", "b/{topic}", weight=1.0, fetcher=_fetcher({"b/": hype}))
    out = await DigestAggregator([s1, s2]).run("ai", limit=10)
    titles = [i["title"] for i in out["items"]]
    assert titles.count("Alpha release v1.2") == 1            # deduped by link
    # substantive item outranks the hype one
    assert titles[0] == "Alpha release v1.2"
    assert out["items"][-1]["title"].startswith("Shocking")


async def test_aggregator_limit_and_shape():
    s = DigestSource("a", "a/{topic}", fetcher=_fetcher({"a/": _RSS}))
    out = await DigestAggregator([s]).run("ai", limit=1)
    assert out["count"] == 1 and out["sources"] == ["a"]
    assert set(out["items"][0]) == {"title", "link", "date", "source", "reality", "score",
                                    "tainted", "taint_source"}


# ── TASK-3/H23.6: every digest item is external feed content — must be tainted ──

async def test_source_fetch_taints_every_item():
    src = DigestSource("hn", "http://h/?q={topic}", fetcher=_fetcher({"h/": _RSS}))
    items = await src.fetch("ai")
    assert items and all(taint.is_tainted(it) and it["taint_source"] == "hn" for it in items)


async def test_aggregator_output_carries_taint_mark():
    s = DigestSource("a", "a/{topic}", fetcher=_fetcher({"a/": _RSS}))
    out = await DigestAggregator([s]).run("ai", limit=10)
    assert out["items"] and all(taint.is_tainted(it) for it in out["items"])


def test_build_default_aggregator_uses_templates():
    async def f(url):
        return _RSS
    agg = build_default_aggregator(f, weights={"hn": 3.0}, names=["hn", "arxiv", "bogus"])
    assert [s.name for s in agg.sources] == ["hn", "arxiv"]    # bogus dropped
    assert agg.sources[0].weight == 3.0
    assert "arxiv" in SOURCE_TEMPLATES


# ── endpoint ──────────────────────────────────────────────────────

async def test_endpoint_runs_offline(monkeypatch):
    # stub the shared HTTP client so the endpoint never hits the network
    class _Resp:
        text = _RSS
        def raise_for_status(self): pass

    class _Client:
        async def get(self, url, **kwargs): return _Resp()

    from agents.core import http_client
    monkeypatch.setattr(http_client.PluginHTTPClient, "for_plugin",
                        classmethod(lambda cls, name: _Client()))
    client = TestClient(web.app)
    r = client.post("/api/digest/run", json={"topic": "ai", "sources": ["hn"], "limit": 5})
    assert r.status_code == 200
    data = r.json()
    assert data["topic"] == "ai" and data["sources"] == ["hn"]
    assert any(i["title"] == "Alpha release v1.2" for i in data["items"])


# ── the panel's route with the real HTTP client; only the wire is replaced ────────

@pytest.fixture
def feed_route(monkeypatch):
    """POST /api/digest/run against canned answers by host; every request is recorded."""
    from agents.core import http_client
    monkeypatch.setenv("JARVIS_STRICT_EGRESS", "1")     # as shipped; the suite relaxes it
    answers, requests = {}, []

    def wire(request):
        requests.append(request)
        answer = answers[request.headers["host"]]
        return answer(request) if callable(answer) else httpx.Response(200, text=answer)

    client = http_client.PluginHTTPClient(
        "digest", resolver=lambda *a, **kw: (["93.184.216.34"], None),
        transport_factory=lambda target: httpx.MockTransport(wire))
    monkeypatch.setitem(http_client._clients, "digest", client)
    hub = TestClient(web.app)

    def run(topic, *sources):
        r = hub.post("/api/digest/run", json={"topic": topic, "sources": list(sources)})
        assert r.status_code == 200, r.text
        return r.json()["items"]

    return run, answers, requests


def _asked(request):
    return request.headers["host"], request.url.path, dict(request.url.params)


# Every title is neutral for the scorer, so the order stays the feed's.
_NEWS = """<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:atom="http://www.w3.org/2005/Atom">
<channel><lastBuildDate>Thu, 05 Mar 2026 00:00:00 GMT</lastBuildDate>
  <item><title>Acme opens an office</title><atom:link rel="self" href="https://acme.example/feed"/>
    <link>https://acme.example/office</link><pubDate>Mon, 02 Mar 2026 09:30:00 +0200</pubDate></item>
  <item><title>Acme hires a designer</title><link>https://acme.example/designer</link></item>
  <item><title>Acme moves its blog</title><link>https://acme.example/blog</link><pubDate>last week</pubDate></item>
  <item><title>Acme names a partner</title><link>https://acme.example/partner</link><dc:date>2026-03-01</dc:date></item>
  <item><title>Acme plans a meetup</title><link>https://acme.example/meetup</link>
    <pubDate>Tue, 03 Mar 2026 18:00:00</pubDate></item>
</channel></rss>"""
_NEWS_ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><updated>2026-03-05T00:00:00Z</updated>
  <entry><title>Globex renames a team</title><link rel="self" href="https://globex.example/team.atom"/>
    <link rel="alternate" href="https://globex.example/team"/>
    <published>2026-02-27T23:30:00-05:00</published><updated>2026-03-04T10:00:00Z</updated></entry>
  <entry><title>Globex paints a wall</title><link href="https://globex.example/wall"/>
    <updated>2026-03-04T10:00:00.250Z</updated></entry>
</feed>"""


def test_sample_articles_keep_their_link_and_their_own_date_and_an_undated_one_gets_none(feed_route):
    run, answers, _ = feed_route
    answers.update({"news.google.com": _NEWS, "hnrss.org": _NEWS_ATOM})
    got = {i["title"]: (i["link"], i["date"]) for i in run("acme", "news", "hn")}
    assert got == {
        "Acme opens an office": ("https://acme.example/office", "2026-03-02T07:30:00Z"),
        "Acme hires a designer": ("https://acme.example/designer", ""),
        "Acme moves its blog": ("https://acme.example/blog", ""),
        "Acme names a partner": ("https://acme.example/partner", "2026-03-01"),
        # No zone given: the day is known, the moment is not.
        "Acme plans a meetup": ("https://acme.example/meetup", "2026-03-03"),
        "Globex renames a team": ("https://globex.example/team", "2026-02-28T04:30:00Z"),
        "Globex paints a wall": ("https://globex.example/wall", "2026-03-04T10:00:00Z"),
    }


def test_a_news_source_that_redirects_is_read_and_a_redirect_off_its_hosts_is_not(feed_route):
    run, answers, requests = feed_route

    def localized(request):
        if "hl" in request.url.params:
            return httpx.Response(200, text=_NEWS)
        return httpx.Response(302, headers={"location": "https://news.google.com/rss/search?q=acme&hl=en-US"})

    answers["news.google.com"] = localized
    assert len(run("acme", "news")) == 5
    answers["news.google.com"] = lambda request: httpx.Response(302, headers={"location": "https://evil.example/rss"})
    assert run("acme", "news") == []
    assert {r.headers["host"] for r in requests} == {"news.google.com"}


_ENTRIES = [("One plain entry", "https://blog.example/1", "2026-03-01T08:00:00Z"),
            ("Two plain entries", "https://blog.example/2", "2026-03-02T08:00:00Z")]
_SAME_AS_RSS = "<rss><channel>" + "".join(
    f"<item><title>{t}</title><link>{u}</link><pubDate>0{n} Mar 2026 08:00:00 GMT</pubDate></item>"
    for n, (t, u, _) in enumerate(_ENTRIES, 1)) + "</channel></rss>"
_SAME_AS_ATOM = '<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom">' + "".join(
    f'<entry><title>{t}</title><link href="{u}"/><published>{d}</published></entry>' for t, u, d in _ENTRIES) + "</feed>"
_SAME_AS_JSON = "\ufeff" + json.dumps({"version": "https://jsonfeed.org/version/1.1", "title": "Blog", "items": [
    {"id": u, "title": t, "url": u, "content_text": "", "date_published": d} for t, u, d in _ENTRIES]})


def test_the_same_entries_as_rss_atom_and_json_feed_read_alike_and_appear_once_together(feed_route):
    run, answers, _ = feed_route
    answers.update({"hnrss.org": _SAME_AS_RSS, "www.reddit.com": _SAME_AS_ATOM, "news.google.com": _SAME_AS_JSON})
    for source in ("hn", "reddit", "news"):
        items = run("blog", source)
        assert [(i["title"], i["link"], i["date"]) for i in items] == _ENTRIES, source
        assert {(i["source"], i["tainted"], i["taint_source"]) for i in items} == {(source, True, source)}
    merged = run("blog", "news", "hn", "reddit")
    assert [(i["title"], i["link"], i["date"]) for i in merged] == _ENTRIES
    assert {i["source"] for i in merged} == {"news"}          # the first source that lists an entry keeps it


@pytest.mark.parametrize("text", [
    "{", "[]", "{}", "[" * 200_000, '{"version": "https://jsonfeed.org/version/1.1", "items": {}}',
    '{"items": [{"title": "a JSON API is not a feed", "url": "http://x"}]}',
    '{"version": "https://jsonfeed.org/version/1.1", "items": [null, 3, [], {"url": "http://x"}, {"title": 0.5}]}',
    '{"version": "https://jsonfeed.org/version/1.1", "items": ' + '{"a":' * 100_000,
    '<!DOCTYPE r [<!ENTITY e "x">]><rss><channel><item><title>&e;</title></item></channel></rss>',
    "<html><body><item><title>a page</title></item></body></html>",
])
def test_a_malformed_or_foreign_document_yields_no_entries(text):
    assert parse_feed(text) == []


def test_json_feed_fields_of_the_wrong_kind_are_left_empty_and_the_limit_holds():
    odd = {"id": 7, "title": "Half \ud83d character", "url": ["x"], "external_url": "https://x.example/a",
           "summary": 5, "content_text": "body", "date_published": 20260301}
    feed = json.dumps({"version": "https://jsonfeed.org/version/1", "items": [odd] * 30})
    items = parse_feed(feed, limit=3)
    assert len(items) == 3
    assert items[0] == {"title": "Half ? character", "link": "https://x.example/a", "summary": "body", "date": ""}


def test_arxiv_is_asked_for_the_topic_and_its_papers_carry_its_label(feed_route):
    run, answers, requests = feed_route
    answers["export.arxiv.org"] = """<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <title>arXiv Query: search_query=all:large OR all:models</title><updated>2026-12-24T11:50:08Z</updated>
  <link href="https://arxiv.org/api/query?search_query=all:large+OR+all:models" type="application/atom+xml"/>
  <entry><id>http://arxiv.org/abs/2501.00001v2</id><title>A Study of
  Large Models</title><updated>2026-02-01T13:32:03Z</updated>
    <link href="https://arxiv.org/pdf/2501.00001v2" rel="related" type="application/pdf" title="pdf"/>
    <link href="https://arxiv.org/abs/2501.00001v2" rel="alternate" type="text/html"/>
    <summary>Text.</summary><published>2025-01-09T07:44:06Z</published>
    <arxiv:comment>4 pages</arxiv:comment></entry>
  <entry><id>http://arxiv.org/abs/2501.00002v1</id><title>Smaller Models</title>
    <link href="https://arxiv.org/abs/2501.00002v1" rel="alternate" type="text/html"/>
    <published>2025-06-14T23:30:22Z</published></entry>
</feed>"""
    items = run("large models", "arxiv")
    assert [_asked(r) for r in requests] == [
        ("export.arxiv.org", "/api/query", {"search_query": "all:large models", "max_results": "20"})]
    assert requests[0].url.scheme == "https"                   # arXiv only redirects plain HTTP
    assert b"search_query=all:large+models&" in requests[0].url.query
    assert [(i["title"], i["link"], i["date"]) for i in items] == [
        ("A Study of Large Models", "https://arxiv.org/abs/2501.00001v2", "2025-01-09T07:44:06Z"),
        ("Smaller Models", "https://arxiv.org/abs/2501.00002v1", "2025-06-14T23:30:22Z")]
    assert {(i["source"], i["tainted"], i["taint_source"]) for i in items} == {("arxiv", True, "arxiv")}


def test_reddit_is_asked_for_the_topic_and_its_posts_carry_its_label(feed_route):
    run, answers, requests = feed_route
    answers["www.reddit.com"] = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">
  <title>reddit.com: search results - home lab</title><updated>2026-03-05T00:00:00+00:00</updated>
  <link rel="self" href="https://www.reddit.com/search.rss?q=home+lab" type="application/atom+xml"/>
  <entry><author><name>/u/someone</name></author><category term="homelab" label="r/homelab"/>
    <content type="html">&lt;p&gt;Photos&lt;/p&gt;</content><id>t3_aaa111</id>
    <link href="https://www.reddit.com/r/homelab/comments/aaa111/my_rack/"/>
    <updated>2026-03-02T10:00:00+00:00</updated><published>2026-03-02T10:00:00+00:00</published>
    <title>My rack</title></entry>
  <entry><id>t3_bbb222</id><link href="https://www.reddit.com/r/selfhosted/comments/bbb222/quiet_fans/"/>
    <published>2026-03-01T10:00:00+00:00</published><title>Quiet fans &amp;amp; shelves</title></entry>
</feed>"""
    items = run("home lab", "reddit")
    assert [_asked(r) for r in requests] == [("www.reddit.com", "/search.rss", {"q": "home lab", "sort": "top"})]
    assert [(i["title"], i["link"], i["date"]) for i in items] == [
        ("My rack", "https://www.reddit.com/r/homelab/comments/aaa111/my_rack/", "2026-03-02T10:00:00Z"),
        ("Quiet fans &amp; shelves", "https://www.reddit.com/r/selfhosted/comments/bbb222/quiet_fans/",
         "2026-03-01T10:00:00Z")]
    assert {(i["source"], i["tainted"], i["taint_source"]) for i in items} == {("reddit", True, "reddit")}
