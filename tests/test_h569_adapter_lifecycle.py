"""H569 — one independent search backend through its whole life, by the published contract alone.

``docs/EXTENDING.md`` says what a search backend is handed, what it answers with, how it
fails, and what takes over. The backend here was written from that page: it subclasses
:class:`SearchProvider`, dials only through the client it is given, and nothing else in the
hub knows it. The question comes in as a model asks it, through the ``web_search`` tool.
The routing around it is never touched: which plugin may reach what, who is asked, what
marks text from outside and who may take over stay as they were (H636).
"""

import httpx
import pytest

from agents.core import web_tools
from agents.core.http_client import PluginHTTPClient
from agents.core.plugin_gate import register_dynamic_domain
from agents.core.plugins import web_providers as wp
from agents.core.plugins import websearch
from agents.core.tool_rpc import ToolRPCServer

ACME, OTHER = "http://acme-index.lan.test:8080", "http://searx.lan.test:8888"


class AcmeIndex(wp.SearchProvider):
    """The backend. It has an address of its own and speaks its own JSON."""

    name = "acme-index"
    plugin_id = "websearch"
    tier = "free"
    base = ACME

    def configured(self, plugin):
        return True

    async def search(self, client, plugin, query, max_results):
        answer = await wp.classified(client.get(f"{self.base}/find", params={"text": query}))
        return [{"title": row["name"], "url": row["link"], "snippet": row["about"]}
                for row in answer.json()["found"][:max_results]]


@pytest.fixture
def world(monkeypatch):
    """The two servers of the network, and a hub whose owner configured the second one only."""
    for name in (wp.BACKEND_ENV, wp.TIER_ENV, wp.RESCUE_ENV, wp.BLOCKED_DOMAINS_ENV, "TAVILY_API_KEY", "SEARXNG_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_STRICT_EGRESS", "1")          # as in production; the suite turns it down
    for address in (ACME, OTHER):
        register_dynamic_domain("websearch", address)
    asked, down = [], set()

    def answer(request):
        host = request.headers["host"].split(":")[0]
        asked.append(host)
        if host in down:
            return httpx.Response(503, json={})
        if host == "acme-index.lan.test":
            return httpx.Response(200, json={"found": [
                {"name": "Acme on lemons", "link": "https://lemons.example/1", "about": "from Acme"}]})
        return httpx.Response(200, json={"results": [
            {"title": "SearXNG on lemons", "url": "https://lemons.example/2", "content": "from SearXNG"}]})

    plugin = websearch.WebSearchPlugin(searxng_url=OTHER)
    plugin._client = PluginHTTPClient("websearch", resolver=lambda host, *a, **k: (["93.184.216.34"], None),
                                      transport_factory=lambda _target: httpx.MockTransport(answer))
    server = ToolRPCServer()
    web_tools.register_web_tools(server, lambda: plugin)

    class World:
        def __init__(self):
            self.asked, self.down, self.monkeypatch = asked, down, monkeypatch

        async def ask(self, query):
            asked.clear()
            return (await server.handle({"tool": web_tools.TOOL_SEARCH, "args": {"query": query}}))["result"]

        def name(self, backend):
            monkeypatch.setenv(wp.BACKEND_ENV, backend)

    known = wp.search_providers()
    yield World()
    wp.unregister_search_provider(AcmeIndex.name)
    assert wp.search_providers() == known


@pytest.mark.asyncio
async def test_an_independent_search_backend_is_added_chosen_takes_part_in_the_fallback_and_leaves(world):
    # Nobody knows it: naming it is an answer with a reason, and no other backend stands in for it.
    world.name("acme-index")
    unknown = await world.ask("lemons")
    assert (unknown["available"], unknown["detail"], world.asked) == (False, "unknown_backend", [])

    # Added and named: it answers, and its words are marked as text from outside like anybody's.
    acme = AcmeIndex()
    wp.register_search_provider(acme)
    chosen = await world.ask("lemons")
    assert (chosen["provider"], world.asked) == ("acme-index", ["acme-index.lan.test"])
    assert chosen["results"][0]["title"] == "Acme on lemons" and chosen["results"][0]["tainted"] is True

    # `auto` keeps to the owner's order; when the first one is down the added one takes over by name.
    world.name("auto")
    first = await world.ask("oranges")
    assert (first["provider"], world.asked) == ("searxng", ["searx.lan.test"])
    world.down.add("searx.lan.test")
    rescued = await world.ask("limes")
    assert rescued["provider"] == "acme-index" and rescued["rescued_from"] == "searxng"
    assert world.asked == ["searx.lan.test", "acme-index.lan.test"]
    world.down.clear()

    # A backend the owner named fails as itself: nobody takes over, unless the owner asked for it.
    world.name("acme-index")
    world.down.add("acme-index.lan.test")
    failed = await world.ask("grapes")
    assert failed["error"] == "provider_failed" and world.asked == ["acme-index.lan.test"]
    world.monkeypatch.setenv(wp.RESCUE_ENV, "1")
    helped = await world.ask("grapes")
    assert (helped["provider"], helped["rescued_from"]) == ("searxng", "acme-index")
    world.down.clear()

    # It may only reach what its egress identity may. A refusal there is not a failure to be rescued.
    acme.base = "http://elsewhere.test"
    refused = await world.ask("pears")
    assert (refused["ok"], refused["reason"], world.asked) == (False, "policy_blocked", [])
    acme.base = ACME

    # Removed: its name is unknown again, and what it answered a moment ago is not served in its place.
    assert (await world.ask("plums"))["provider"] == "acme-index"
    assert wp.unregister_search_provider("acme-index") is True
    gone = await world.ask("plums")
    assert (gone["available"], gone["detail"], world.asked) == (False, "unknown_backend", [])
    world.name("auto")
    after = await world.ask("plums")
    assert (after["provider"], after["results"][0]["title"]) == ("searxng", "SearXNG on lemons")


def test_a_backend_that_breaks_the_contract_is_not_added():
    class Undone(wp.SearchProvider):
        name = "undone"

        def configured(self, plugin):
            return True

    with pytest.raises(TypeError, match="search"):
        Undone()
    wide = AcmeIndex()
    wide.plugin_id = "webread"                               # an identity that may reach the whole web
    with pytest.raises(ValueError, match="network access"):
        wp.register_search_provider(wide)
    with pytest.raises(TypeError, match="SearchProvider"):
        wp.register_search_provider(object())
    assert "acme-index" not in wp.search_providers()
