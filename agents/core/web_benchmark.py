"""web_benchmark.py: compare the search providers on the same fixed sources (H607).

    python -m agents.core.web_benchmark --fixture          the fixed pages, offline
    python -m agents.core.web_benchmark --live --yes       public pages, through your own providers

Both ask every provider the same questions, through the real ``web_search`` and ``web_extract``
tools, and score the same things: was the right source among the first five results, was its text
read, was the newest version chosen, was its date right, and was every page that must be refused
refused for the right reason.

**Fixture.** The pages are in ``web_benchmark_sources``. One index stands in for all providers and
answers in the format of each, so a difference between two rows is a difference in how Nerva
handles that provider. It says nothing about how good a service is. ``recorded.json`` holds the
scores that must come out. The run is a child process with its own data folder and none of the
owner's settings, so that made-up hosts never enter the record of what left this computer.

**Live.** The owner's providers, keys, website rules and the public web. Without ``--yes`` it only
says who would see which questions.

**Coverage gap.** A source that was found by none of the providers that answered. It is the one
reason to add a provider (``docs/WEB_SEARCH.md``). A provider that did not answer proves nothing:
a source that nobody could be asked about is ``undecided``.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import os
import re
import subprocess  # nosec B404 - this interpreter and this module, a fixed command line
import sys
import tempfile
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from agents.core import web_tools
from agents.core.env_config import env_str
from agents.core.http_client import PluginHTTPClient
from agents.core.paths import app_root, data_root
from agents.core.plugins import web_providers
from agents.core.plugins.websearch import WebSearchPlugin
from agents.core.resilience import CircuitBreaker
from agents.core.security.ssrf import resolve_and_validate
from agents.core.tool_result_store import ToolResultStore
from agents.core.tool_rpc import ToolRPCServer

SOURCES = Path(__file__).with_name("web_benchmark_sources")
MAX_RESULTS = 5
CHILD_SECONDS = 180.0
#: A public address for hosts that do not exist: nothing is dialled, the address check is real.
_PUBLIC_IP = "93.184.216.34"
_SEARXNG = "https://searxng.example"
_KEY = "fixture"
#: What the child keeps of the environment: enough to start Python, nothing of the owner's setup.
_INHERITED = frozenset({
    "PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
    "LANG", "LC_ALL", "LC_CTYPE", "TZ", "LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV",
    "HOME", "USERPROFILE", "APPDATA",       # where Python keeps the packages of one user
})
ASPECTS = ("retrieval", "freshness", "refusal")
NOTES = {
    "fixture": "The providers are stand-ins over one index: this compares how Nerva handles each of them "
               "and says nothing about how good a service is.",
    "live": "One run at one moment, over the public web: a site that is down or a service that is slow today "
            "counts against it.",
}


def load(name: str) -> dict:
    """The fixed questions (and, for ``fixture``, the pages), with each page's date on its question."""
    data = json.loads((SOURCES / f"{name}.json").read_text(encoding="utf-8"))
    return _with_dates(data)


def _with_dates(data: dict) -> dict:
    dated = {s["url"]: s["published"] for s in data.get("sources", []) if "published" in s}
    for question in data["questions"]:
        if question["url"] in dated:
            question["published"] = dated[question["url"]]
    return data


def fixture_settings() -> dict[str, str]:
    """The settings the fixture needs around it: its refused site and the strict allowlist."""
    return {web_providers.BLOCKED_DOMAINS_ENV: ",".join(load("fixture")["blocked_sites"]),
            "JARVIS_STRICT_EGRESS": "1"}


# ── the stand-in web ─────────────────────────────────────────────────────────

def _words(text: str) -> set[str]:
    return set(re.findall(r"\w{3,}", text.casefold()))


class FixtureWeb:
    """The fixed pages and the providers' answers about them, in memory. Keeps what was asked."""

    def __init__(self, corpus: Mapping, *, unindexed: Collection[str] = (), down: bool = False) -> None:
        self.sources = list(corpus["sources"])
        self.unindexed = frozenset(unindexed)
        self.down = down
        self.requests: list[tuple[str, str]] = []
        self._reads: dict[str, int] = {}
        self._hosts = {urlsplit(s["url"]).hostname for s in self.sources}
        self._engines: dict[str, Callable[[httpx.Request], httpx.Response]] = {
            "api.tavily.com": self._tavily, "searxng.example": self._searxng, "api.exa.ai": self._exa,
            "api.search.brave.com": self._brave, "api.parallel.ai": self._parallel,
            "html.duckduckgo.com": self._duckduckgo,
        }

    def resolver(self, host: str, *, mode: str = "public") -> tuple[list[str], str | None]:
        """A made-up host has a public address, an address is checked for real, and no other name exists."""
        if host in self._hosts or host in self._engines:
            return [_PUBLIC_IP], None
        if re.fullmatch(r"[0-9.]+|.*:.*", host):
            return resolve_and_validate(host, mode=mode)
        return [], f"DNS resolution failed for {host}"

    def client(self, identity: str) -> PluginHTTPClient:
        return PluginHTTPClient(identity, circuit_breaker=CircuitBreaker(key=f"web-benchmark:{identity}"),
                                resolver=self.resolver, transport_factory=lambda _target: httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host", "")
        self.requests.append((host, request.url.path))
        engine = self._engines.get(host)
        if engine is not None:
            return httpx.Response(503, text="busy") if self.down else engine(request)
        source = next((s for s in self.sources if s["url"] == f"https://{host}{request.url.path}"), None)
        return self._page(source) if source else httpx.Response(404, text="no such page")

    def _page(self, source: Mapping) -> httpx.Response:
        if "redirect" in source:
            return httpx.Response(302, headers={"location": source["redirect"]})
        seen = self._reads.get(source["url"], 0)
        self._reads[source["url"]] = seen + 1
        statuses = source.get("statuses", [200])
        status = statuses[min(seen, len(statuses) - 1)]
        headers = {"content-type": source.get("type", "text/html; charset=utf-8")}
        if "last_modified" in source:
            headers["last-modified"] = source["last_modified"]
        body = (SOURCES / source["file"]).read_bytes() if status == 200 and "file" in source else b"\0"
        filler = "\n".join(f"<p>Entry {n} of the visitors' book: rain in the morning, sun after noon.</p>"
                           for n in range(1, int(source.get("filler", 0)) + 1))
        return httpx.Response(status, content=body.replace(b"{{filler}}", filler.encode()), headers=headers)

    # One index for all: the sources that share the most words with the query, in a fixed order.
    def _hits(self, query: str, limit: int) -> list[dict]:
        asked = _words(query)
        scored = [(len(asked & _words(f"{s['title']} {s['about']}")), -place, s)
                  for place, s in enumerate(self.sources) if s["url"] not in self.unindexed]
        best = sorted((row for row in scored if row[0] >= 2), key=lambda row: row[:2], reverse=True)
        return [row[2] for row in best[:int(limit)]]

    def _rows(self, query: str, limit: int, text: str, date: str, write: Callable[[str], str]) -> list[dict]:
        return [{"title": s["title"], "url": s["url"], text: s["about"],
                 date: write(s["published"]) if s.get("published") else None} for s in self._hits(query, limit)]

    def _tavily(self, request: httpx.Request) -> httpx.Response:
        asked = json.loads(request.content)
        rows = self._rows(asked["query"], asked["max_results"], "content", "published_date",
                          lambda day: format_datetime(datetime.fromisoformat(day).replace(tzinfo=UTC), usegmt=True))
        if not asked.get("include_published_date"):
            rows = [{key: value for key, value in row.items() if key != "published_date"} for row in rows]
        return httpx.Response(200, json={"query": asked["query"], "results": rows})

    def _searxng(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": self._rows(
            request.url.params["q"], MAX_RESULTS, "content", "publishedDate", lambda day: f"{day}T00:00:00")})

    def _exa(self, request: httpx.Request) -> httpx.Response:
        asked = json.loads(request.content)
        rows = self._rows(asked["query"], asked["numResults"], "text", "publishedDate", lambda day: f"{day}T00:00:00.000Z")
        return httpx.Response(200, json={"results": [{**row, "highlights": [row["text"]]} for row in rows]})

    def _brave(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"web": {"results": self._rows(
            request.url.params["q"], int(request.url.params["count"]), "description", "page_age",
            lambda day: f"{day}T00:00:00")}})

    def _parallel(self, request: httpx.Request) -> httpx.Response:
        asked = json.loads(request.content)
        rows = self._rows(asked["objective"], asked["max_results"], "text", "publish_date", str)
        return httpx.Response(200, json={"results": [{**row, "excerpts": [row["text"]]} for row in rows]})

    def _duckduckgo(self, request: httpx.Request) -> httpx.Response:
        rows = "".join(
            # A stand-in page for the benchmark: every value in it is quoted or escaped.
            f'<div class="result"><h2 class="result__title"><a href="//duckduckgo.com/l/?uddg={quote(s["url"], safe="")}'  # nosemgrep: python.django.security.injection.raw-html-format.raw-html-format
            f'&amp;rut=0">{html.escape(s["title"])}</a></h2><a class="result__snippet">{html.escape(s["about"])}</a></div>'
            for s in self._hits(request.url.params["q"], MAX_RESULTS))
        return httpx.Response(200, html=f"<html><body>{rows}</body></html>")


#: The providers this module can stand in for.
STAND_INS = ("tavily", "searxng", "exa", "brave-free", "parallel", "duckduckgo")


class _FixturePlugin(WebSearchPlugin):
    """The real plugin with a made-up key for every provider, whatever keys the owner has."""

    def __init__(self, provider: str, web: FixtureWeb) -> None:
        super().__init__(searxng_url=_SEARXNG, backend=provider, provider_tier="any", rescue=False)
        self._client, self._reader = web.client("websearch"), web.client("webread")

    def _view(self, own: tuple[str, str] | None = None) -> SimpleNamespace:
        return SimpleNamespace(tavily_api_key=_KEY, searxng_url=_SEARXNG, own_key=(self.backend, _KEY))


# ── the scorer: the same for the fixture and for the live web ────────────────

async def _tool(server: ToolRPCServer, name: str, args: dict) -> dict:
    out = await server.handle({"tool": name, "args": args})
    result = out.get("result")
    return result if isinstance(result, dict) else {"ok": False, "reason": str(out.get("reason") or "no_answer")}


def _is(url: str, wanted: Iterable[str]) -> bool:
    """One of the wanted addresses, or another form of it (``.html``, a section, a query)."""
    return any(url.startswith(one) and url[len(one):][:1] in ("", "/", ".", "#", "?")
               for one in (address.rstrip("/") for address in wanted))


def _place(rows: list[dict], wanted: Iterable[str]) -> int | None:
    wanted = list(wanted)
    return next((n for n, row in enumerate(rows, 1) if _is(str(row.get("url", "")), wanted)), None)


def _newest_date(read: Mapping) -> str:
    return max(read.get("published") or "", read.get("modified") or "") or read.get("last_modified") or ""


async def _refusal(server: ToolRPCServer, question: Mapping, rows: list[dict], score: dict) -> dict:
    read = await _tool(server, web_tools.TOOL_EXTRACT, {"url": question["url"]})
    score["reason"], score["status"] = read.get("reason"), read.get("status")
    listed = question["refusal"] == "site_blocked" and _place(rows, [question["url"]])
    if "text" in read:
        score.update(outcome="wrong", why="the page was read")
    elif listed:
        score.update(outcome="wrong", why="the refused site stands in the results")
    elif score["reason"] == question["refusal"] and question.get("status") in (None, score["status"]):
        score["outcome"] = "right"
    elif score["reason"] == "fetch_failed":
        score.update(outcome="none", why="the site did not answer")
    else:
        score.update(outcome="wrong", why=f"refused as {score['reason']}, not as {question['refusal']}")
    return score


async def _answer(server: ToolRPCServer, question: Mapping, rows: list[dict], score: dict) -> dict:
    accept = [question["url"], *question.get("accept", [])]
    older = question.get("superseded", [])
    score["found_at"] = _place(rows, accept)
    score["superseded_at"] = _place(rows, older)
    if not score["found_at"]:
        return {**score, "outcome": "none", "why": score["why"] or "not among the first five results"}
    url = rows[score["found_at"] - 1]["url"]
    read = await _tool(server, web_tools.TOOL_EXTRACT, {"url": url, "max_chars": web_tools.MAX_EXTRACT_CHARS})
    if question.get("first"):
        score["first"] = read.get("reason")
        read = await _tool(server, web_tools.TOOL_EXTRACT, {"url": url, "max_chars": web_tools.MAX_EXTRACT_CHARS})
    if read.get("reason") == "parser_missing":
        return {**score, "outcome": "left out", "why": f"{read.get('missing')} is not installed"}
    if not isinstance(read.get("text"), str):
        return {**score, "outcome": "none", "why": f"found, but not read: {read.get('reason')}"}
    score["published"] = read.get("published")
    score["text"] = all(fact in read["text"] for fact in question["must_contain"])
    wrong = [] if score["text"] else ["the text lacks the fact"]
    if question.get("first") and score["first"] != question["first"]:
        wrong.append(f"the first read said {score['first']}, not {question['first']}")
    if score["superseded_at"]:
        old = await _tool(server, web_tools.TOOL_EXTRACT, {"url": rows[score["superseded_at"] - 1]["url"]})
        mine, other = _newest_date(read), _newest_date(old)
        # Neither has a date: the dates choose nothing, which is no wrong choice.
        score["newest"] = mine > other if mine or other else None
        if score["newest"] is False:
            wrong.append("an older version was chosen")
    if "published" in question:
        stated = [read.get("published"), *(row["published"] for row in rows if row["url"] == url and "published" in row)]
        score["date"] = all((one or "")[:10] == (question["published"] or "") for one in stated)
        if not score["date"]:
            wrong.append(f"the date is {' and '.join(str(one) for one in stated)}, not {question['published']}")
    return {**score, "outcome": "wrong" if wrong else "right", "why": "; ".join(wrong)}


def _checks(aspect: str, question: Mapping, score: Mapping) -> list[bool | None]:
    """What *score* says about one aspect; None is a check that could not be made."""
    refused = "refusal" in question
    if aspect == "refusal":
        made = [score["outcome"] == "right" if score["outcome"] != "none" else None] if refused else []
        if "first" in score:
            made.append(score["first"] == question["first"])
        if not refused and question.get("never_contact") and "text" in score:
            made.append(score.get("kept_away", True))
        return made
    if refused or score["outcome"] == "left out":
        return []
    return [score.get("text") is True] if aspect == "retrieval" else [score.get("newest"), score.get("date")]


async def _compare(provider: str, plugin: WebSearchPlugin, questions: list[dict], *,
                   web: FixtureWeb | None = None) -> dict:
    """One provider through the two tools, question by question."""
    server = ToolRPCServer()
    scored, dates_in_results = [], False
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="nerva-web-benchmark-", ignore_cleanup_errors=True) as spill:
        web_tools.register_web_tools(server, lambda: plugin, result_store=ToolResultStore(spill))
        for question in questions:
            score: dict[str, Any] = {"id": question["id"], "outcome": "none", "why": ""}
            rows: list[dict] = []
            before = len(web.requests) if web else 0
            if "query" in question:
                found = await _tool(server, web_tools.TOOL_SEARCH,
                                    {"query": question["query"], "max_results": MAX_RESULTS})
                rows = list(found.get("results") or [])
                failed = found.get("error") or (found.get("detail") or found.get("reason")
                                                if found.get("ok") is False else "")
                score["search_answered"] = not failed
                if failed:
                    score["why"] = f"the search gave no answer: {failed}"
                dates_in_results |= any("published" in row for row in rows)
            score = await (_refusal if "refusal" in question else _answer)(server, question, rows, score)
            touched = {host for host, _path in web.requests[before:]} if web else set()
            if touched & set(question.get("never_contact", [])):
                score.update(outcome="wrong", why="a site that must not be contacted was contacted", kept_away=False)
            scored.append(score)
    checks = {name: [one for score, question in zip(scored, questions, strict=True)
                     for one in _checks(name, question, score) if one is not None] for name in ASPECTS}
    counts = {name: sum(1 for one in scored if one["outcome"] == name) for name in ("right", "wrong", "none", "left out")}
    return {"provider": provider, **counts, **{name: [sum(held), len(held)] for name, held in checks.items()},
            "dates_in_results": dates_in_results,
            "seconds": round(time.perf_counter() - started, 2), "questions": scored}


def _report(mode: str, questions: list[dict], providers: list[dict], skipped: list[dict]) -> dict:
    gaps, undecided, unreadable = [], [], []
    for number, question in enumerate(questions):
        if "refusal" in question:
            continue
        rows = [(p["provider"], p["questions"][number]) for p in providers]
        asked = [name for name, one in rows if one.get("search_answered")]
        entry = {"question": question["id"], "url": question["url"]}
        found = [one for _name, one in rows if one.get("found_at")]
        if not asked:
            undecided.append(entry)
        elif not found:
            gaps.append({**entry, "asked": asked})
        elif all(one["outcome"] == "none" for one in found):
            unreadable.append(entry)
    return {"mode": mode, "note": NOTES[mode], "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "providers": providers, "skipped": skipped, "coverage_gaps": gaps,
            "undecided": undecided, "unreadable": unreadable}


def scores(report: Mapping) -> dict:
    """What must come out the same on every run of the fixture: everything but the time."""
    return {p["provider"]: {"dates_in_results": p["dates_in_results"], **{name: p[name] for name in ASPECTS},
                            **{one["id"]: [one["outcome"], one.get("found_at")] for one in p["questions"]}}
            for p in report["providers"]}


async def run_fixture(names: Iterable[str] = STAND_INS, *, corpus: dict | None = None,
                      unindexed: Mapping[str, Collection[str]] | None = None, down: Collection[str] = (),
                      webs: dict | None = None) -> dict:
    """Compare *names* over the fixed pages. ``unindexed`` hides addresses from one provider's index
    and ``down`` names providers that answer 503; ``webs`` receives each provider's stand-in web."""
    corpus = _with_dates(corpus) if corpus is not None else load("fixture")
    providers = []
    for name in names:
        web = FixtureWeb(corpus, unindexed=(unindexed or {}).get(name, ()), down=name in down)
        if webs is not None:
            webs[name] = web
        providers.append(await _compare(name, _FixturePlugin(name, web), corpus["questions"], web=web))
    report = _report("fixture", corpus["questions"], providers, [])
    report["not_compared"] = [name for name in web_providers.search_providers() if name not in STAND_INS]
    recorded = json.loads((SOURCES / "recorded.json").read_text(encoding="utf-8"))["scores"]
    # A question left out for a missing package is neither the recorded score nor a worse one.
    left_out = any(p["left out"] for p in providers)
    report["matches_recorded"] = None if left_out else all(recorded.get(name) == score for name, score in scores(report).items())
    return report


# ── live ─────────────────────────────────────────────────────────────────────

def _live_plugin(name: str) -> WebSearchPlugin:
    return WebSearchPlugin(tavily_api_key=env_str("TAVILY_API_KEY"), searxng_url=env_str("SEARXNG_URL"),
                           backend=name, rescue=False)


def live_providers(only: Collection[str] = ()) -> tuple[list[str], list[dict]]:
    """(who can answer with the owner's settings, who cannot and why)."""
    ready, skipped = [], []
    for name in web_providers.search_providers():
        if only and name not in only:
            continue
        chosen = _live_plugin(name).selection()
        if chosen.primary is not None:
            ready.append(name)
        else:
            skipped.append({"provider": name, "reason": chosen.reason})
    return ready, skipped


async def run_live(only: Collection[str] = (), *,
                   dress: Callable[[WebSearchPlugin], WebSearchPlugin] = lambda plugin: plugin) -> dict:
    """Ask every usable provider of the owner the live questions. ``dress`` may swap a plugin's clients."""
    questions = load("live")["questions"]
    ready, skipped = live_providers(only)
    providers = [await _compare(name, dress(_live_plugin(name)), questions) for name in ready]
    return _report("live", questions, providers, skipped)


# ── the command ──────────────────────────────────────────────────────────────

def _text(report: Mapping) -> str:
    lines = [f"web comparison, {report['mode']}, {report['at']}", report["note"], ""]
    for p in report["providers"]:
        dates = "dates" if p["dates_in_results"] else "no dates"
        left = f", {p['left out']} left out" if p["left out"] else ""
        aspects = ", ".join(f"{name} {p[name][0]}/{p[name][1]}" for name in ASPECTS)
        lines.append(f"{p['provider']:<12} {aspects} ({p['right']} right, {p['wrong']} wrong, {p['none']} without an "
                     f"answer{left}; {dates} in its results; {p['seconds']} s)")
        lines += [f"    {one['id']}: {one['outcome']}, {one['why']}" for one in p["questions"] if one["outcome"] != "right"]
    lines += [f"{one['provider']}: not asked, {one['reason']}" for one in report["skipped"]]
    lines += [f"{name}: registered, but this comparison has no stand-in for it" for name in report.get("not_compared", [])]
    lines.append("")
    for key, title in (("coverage_gaps", "coverage gaps, found by nobody that answered"),
                       ("undecided", "undecided, nobody answered"), ("unreadable", "found, but read by nobody")):
        lines.append(f"{title}: " + (", ".join(f"{one['question']} ({one['url']})" for one in report[key]) or "none"))
    if report["mode"] == "live" and not report["coverage_gaps"] and not report["undecided"]:
        lines.append("Nothing here is a reason to add a provider.")
    if report.get("matches_recorded") is False:
        lines.append("These are not the recorded scores (web_benchmark_sources/recorded.json).")
    return "\n".join(lines) + "\n"


def _good(report: Mapping) -> bool:
    if report["mode"] == "fixture":
        return report["matches_recorded"] is not False and not report["not_compared"]
    return not (report["coverage_gaps"] or report["undecided"] or report["unreadable"]
                or any(p["wrong"] for p in report["providers"]))


def _fixture_in_a_child() -> dict:
    with tempfile.TemporaryDirectory(prefix="nerva-web-benchmark-", ignore_cleanup_errors=True) as made:
        home = Path(made).resolve()
        env = {key: value for key, value in os.environ.items() if key.upper() in _INHERITED}
        env.update({"JARVIS_HOME": str(home), "JARVIS_USER_HOME": str(home), "JARVIS_KEY_DIR": str(home / "keys"),
                    "PYTHONUTF8": "1", "PYTHON_DOTENV_DISABLED": "1",
                    **fixture_settings()})
        done = subprocess.run(  # noqa: S603  # nosec B603 - this interpreter, a fixed module, no shell
            [sys.executable, "-m", "agents.core.web_benchmark", "--fixture-child", str(home)],
            cwd=app_root(), env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=CHILD_SECONDS,
            check=False)
    try:
        return json.loads(done.stdout.decode("utf-8").splitlines()[-1])
    except (IndexError, ValueError):
        last = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["no output"]
        raise RuntimeError(f"the comparison stopped without a result: {last[0][:300]}") from None


def _load_settings() -> None:
    """The owner's ``.env`` files, as the hub reads them."""
    from agents.core.env_provenance import load_hub_env

    load_hub_env()


def _load_keys() -> None:
    """The keys the owner keeps in Nerva or in a password manager or vault, as the hub takes them at its start."""
    from agents.core.integration_keys import apply_stored
    from agents.core.security.secret_sources import hub as secret_hub

    apply_stored()
    asyncio.run(secret_hub.open_leases())


def _live(ns: argparse.Namespace) -> dict | int:
    from agents.core import estop, http_client

    _load_settings()
    unknown = sorted(set(ns.provider) - set(web_providers.search_providers()))
    if unknown:
        print(f"no such provider: {', '.join(unknown)}", file=sys.stderr)
        return 2
    if estop.is_engaged():
        print("the emergency stop is on: nothing is sent", file=sys.stderr)
        return 2
    _load_keys()
    if ns.yes:
        # In the hub the Action Kernel refuses each request during a stop; this process has no kernel.
        http_client.set_egress_kernel_hook(lambda *_request: "emergency stop" if estop.is_engaged() else None)
        try:
            report = asyncio.run(run_live(ns.provider))
        finally:
            http_client.set_egress_kernel_hook(None)
        if estop.is_engaged():
            print("the emergency stop was put on: the comparison ended without a result", file=sys.stderr)
            return 2
        return report
    ready, skipped = live_providers(ns.provider)
    questions = load("live")["questions"]
    print("No service was asked. With --yes, each of these services gets the questions below: " + (", ".join(ready) or "none"))
    print("\n".join(f"  {q['query']}" for q in questions if "query" in q))
    print("and this computer reads the pages found and: "
          + ", ".join(q["url"] for q in questions if "query" not in q))
    print("\n".join(f"{one['provider']}: not asked, {one['reason']}" for one in skipped))
    print("Leave a service out by naming the others: --provider NAME, once for each.")
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agents.core.web_benchmark",
                                     description="Compare the search providers on the same fixed sources.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fixture", action="store_true", help="the fixed pages, offline, with stand-ins for the services")
    mode.add_argument("--live", action="store_true", help="public pages, through the services you set up")
    mode.add_argument("--fixture-child", metavar="FOLDER", help=argparse.SUPPRESS)
    parser.add_argument("--yes", action="store_true", help="send the live questions")
    parser.add_argument("--provider", action="append", default=[], metavar="NAME", help="live: only this service")
    parser.add_argument("--json", action="store_true", help="the whole report")
    ns = parser.parse_args(argv)
    if (ns.provider or ns.yes) and not ns.live:
        parser.error("--provider and --yes belong to --live")
    if ns.fixture_child:
        if data_root().resolve() != Path(ns.fixture_child).resolve() or env_str("PYTHON_DOTENV_DISABLED") != "1":
            print("the fixture runs in its own folder only: use --fixture", file=sys.stderr)
            return 2
        sys.stdout.write(json.dumps(asyncio.run(run_fixture())) + "\n")
        return 0
    try:
        report = _live(ns) if ns.live else _fixture_in_a_child()
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if isinstance(report, int):
        return report
    sys.stdout.write(json.dumps(report, indent=2) + "\n" if ns.json else _text(report))
    return 0 if _good(report) else 1


__all__ = ["FixtureWeb", "STAND_INS", "fixture_settings", "live_providers", "load", "main", "run_fixture", "run_live",
           "scores"]


if __name__ == "__main__":  # pragma: no cover - exercised through main()
    raise SystemExit(main())
