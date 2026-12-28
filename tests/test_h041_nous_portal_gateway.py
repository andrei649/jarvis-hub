"""H041: the hosted tools of the owner's Nous Portal account and the proxy for his own programs do
nothing until he turns each of them on, and stop when he turns it off.

The stand-in portal of H385 (tests/support/fake_nous_portal.py) is also the tool gateway. In front of
it is a real hub: the ToolRPC calls that a model makes, the page's routes, the terminal's own commands,
and a program that asks ``/v1/nous`` over a socket.
"""
import asyncio
import json
import logging
import sqlite3
import time
import webbrowser

import httpx
import pytest
import pytest_asyncio

from agents.cli import nerva
from agents.core import integration_keys, portal_uses, settings_db
from agents.core.commands import Principal
from agents.core.kernel.capabilities import LOCAL_ONLY_AGENTS
from agents.core.llm import cloud_ledger, nous_gateway, nous_portal, nous_proxy
from agents.core.llm.nous_auth import NousAuthService
from agents.core.media_backend_catalog import reserved_names
from agents.core.observability.egress_monitor import EGRESS_MONITOR
from agents.core.openai_api.store import OpenAIApiStore, set_store
from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
from agents.core.plugins import websearch
from agents.core.resilience import get_circuit_breaker
from tests.support.fake_nous_portal import COST, DEAR, MODEL
from tests.test_h076_runtime_control import hub, on_the_hub, running  # noqa: F401
from tests.test_h364_message_model import OWNER, door  # noqa: F401
from tests.test_h385_portal_account import ANSWER, CHOICE, address, portal, terminal  # noqa: F401

TOOLS = "/tools"


def page_of(name):
    """An address without a name to look up, and one that no other test read: the tool keeps pages for a while."""
    return f"https://93.184.216.34/{name}"


@pytest_asyncio.fixture(loop_scope="module")
async def web(portal, hub, monkeypatch, tmp_path):  # noqa: F811
    """The account with its gateway, a search service of the owner's own, and a page this computer can open."""
    for name in ("websearch", nous_gateway.PLUGIN):
        get_circuit_breaker(f"http_client:{name}").reset()
    monkeypatch.setenv("JARVIS_NOUS_TOOL_GATEWAY_URL", portal.fake.url)
    monkeypatch.setenv("JARVIS_WEB_BACKEND", "x")
    monkeypatch.delenv("JARVIS_WEB_BACKEND")
    plugin = websearch.WebSearchPlugin(searxng_url=portal.fake.url)

    async def opened_here(url, **_kw):
        return websearch.PageRead("read on this computer", media="html")

    monkeypatch.setattr(plugin, "read_page", opened_here)
    monkeypatch.setitem(hub.orch.plugins, "websearch", plugin)
    set_store(OpenAIApiStore(tmp_path / "openai_api.db"))
    yield portal
    set_store(None)
    integration_keys.reset_for_tests()


async def call(hub, tool, args, *, actor="jarvis"):  # noqa: F811
    """What a model's tool call does."""
    out = await hub.orch.tool_rpc.handle({"tool": tool, "args": args}, actor=actor)
    return out["result"]


async def tool(portal, name, on=True, status=200):  # noqa: F811
    row = next(one for one in (await portal.get(TOOLS))["tools"] if one["id"] == name)
    return await portal.post(f"{TOOLS}/{name}", {"on": on, **({"revision": row["revision"]} if on else {})}, status=status)


def gateway(portal):  # noqa: F811
    return [row for row in portal.fake.seen if row.path.startswith("/v2/")]


def egress():
    return EGRESS_MONITOR.snapshot(nous_gateway.PLUGIN, 1000)["recent"]


# ── the tools ────────────────────────────────────────────────────────────────


@on_the_hub
async def test_a_signed_in_account_routes_no_tool_until_the_owner_opts_in(web, hub, terminal):  # noqa: F811
    paper = page_of("a-signed-in-account-routes-no")
    await web.ready()
    before = await call(hub, "web_search", {"query": "old boats"})
    assert before["provider"] == "searxng" and before["results"][0]["title"] == "own"
    assert (await call(hub, "web_extract", {"url": paper}))["text"] == "read on this computer"
    assert gateway(web) == []
    shown = await terminal("portal", "tools")
    assert "Web search (web_search)" in shown.out and "not through the portal; done by searxng" in shown.out
    assert "Pictures" in shown.out and "Nerva does not send it there" in shown.out

    refused = await terminal("portal", "tools", "on", "web_search", typed="n\n")
    assert refused.code == nerva.EXIT_FAILED and "the words of every web search" in refused.out
    assert (await call(hub, "web_search", {"query": "old boats 2"}))["provider"] == "searxng"
    assert gateway(web) == []

    seen_before = len(egress())
    done = await terminal("portal", "tools", "on", "web_search", typed="y\n")
    assert done.code == nerva.EXIT_OK, done.err + done.out
    found = await call(hub, "web_search", {"query": "old boats", "max_results": 3})
    assert found["provider"] == "nous-gateway" and found["results"] == [{
        "title": "found", "url": "https://found.example/a", "snippet": "about old boats", "tainted": True,
        "taint_source": "websearch"}]
    sent, = gateway(web)
    assert (sent.path, sent.body) == ("/v2/search", {"query": "old boats", "limit": 3})
    assert sent.headers["Authorization"].startswith("Bearer ey")
    row, = egress()[:len(egress()) - seen_before]
    assert row["allowed"] is True and row["method"] == "POST"
    assert "nous_portal_part_on" in [event.action_taken for event in hub.orch.audit.query(limit=20)]
    assert "through Nous Portal; 1 request(s)" in (await terminal("portal", "tools")).out
    # The other tool was not asked about, so it stays here.
    assert (await call(hub, "web_extract", {"url": paper + "2"}))["text"] == "read on this computer"

    assert (await terminal("portal", "tools", "off", "web_search")).code == nerva.EXIT_OK
    assert (await call(hub, "web_search", {"query": "old boats 3"}))["provider"] == "searxng"
    assert len(gateway(web)) == 1


@on_the_hub
async def test_a_page_is_read_by_the_gateway_only_while_that_tool_is_on_and_a_private_one_never(web, hub):  # noqa: F811
    paper = page_of("a-page-is-read-by-the")
    await web.ready()
    await tool(web, "web_extract")
    page = await call(hub, "web_extract", {"url": paper})
    assert (page["text"], page["via"], page["published"]) == ("# The page\n\nIts text.", "nous-gateway", "2026-03-14")
    sent, = gateway(web)
    assert (sent.path, sent.body) == ("/v2/scrape", {"url": paper, "formats": ["markdown"]})
    for own in ("http://192.168.1.20/router", "http://127.0.0.1:8080/", "http://169.254.169.254/latest"):
        assert (await call(hub, "web_extract", {"url": own}))["reason"] == "url_refused"
    web.fake.tool = {"data": {"markdown": "gone", "metadata": {"statusCode": 404}}}
    gone = await call(hub, "web_extract", {"url": paper + "/gone"})
    assert (gone["reason"], gone["status"]) == ("http_error", 404)
    asked = len(gateway(web))
    await tool(web, "web_extract", on=False)
    here = await call(hub, "web_extract", {"url": paper + "/other"})
    assert here["text"] == "read on this computer" and "via" not in here and len(gateway(web)) == asked == 2


@on_the_hub
async def test_a_page_that_leads_to_a_site_the_owner_blocked_is_not_given(web, hub, monkeypatch):  # noqa: F811
    paper = page_of("a-page-that-leads-to-a")
    await web.ready()
    await tool(web, "web_extract")
    monkeypatch.setenv("JARVIS_WEB_BLOCKED_DOMAINS", "blocked.example")
    web.fake.tool = {"data": {"markdown": "x", "metadata": {"sourceURL": paper, "url": "https://www.blocked.example/a"}}}
    assert (await call(hub, "web_extract", {"url": paper}))["reason"] == "site_blocked"


@on_the_hub
@pytest.mark.parametrize("status,why", [(402, "no paid plan"), (403, "not part of its plan")])
async def test_an_account_that_may_not_use_a_tool_is_said_so_and_nobody_is_asked_instead(
        web, hub, monkeypatch, caplog, status, why):  # noqa: F811
    paper = page_of(f"an-account-that-may-not-use-{status}")
    await web.ready()
    await tool(web, "web_search")
    await tool(web, "web_extract")
    monkeypatch.setenv("JARVIS_WEB_RESCUE", "1")               # also when the owner lets others step in for a failure
    web.fake.tool = status
    search = await call(hub, "web_search", {"query": "old boats"})
    assert (search["ok"], search["reason"], search["provider"]) == (False, "policy_blocked", "nous-gateway")
    page = await call(hub, "web_extract", {"url": paper})
    assert (page["ok"], page["reason"]) == (False, "portal_refused")
    for said in (search["detail"], page["detail"]):
        assert why in said and "eyJ" not in said
    assert "eyJ" not in caplog.text                            # the stand-in repeats the sign-in in its refusal
    assert not [row for row in web.fake.seen if row.path.startswith("/search?")]


@on_the_hub
async def test_a_gateway_that_fails_is_said_so_and_is_not_replaced(web, hub, monkeypatch):  # noqa: F811
    await web.ready()
    monkeypatch.setenv("JARVIS_WEB_RESCUE", "1")
    await tool(web, "web_search")
    for said in (503, 429, {"success": False}, {"data": {"web": 7}}):
        web.fake.tool = said
        found = await call(hub, "web_search", {"query": f"old boats {said}"})
        assert found["error"] == "provider_failed" and "Nous tool gateway" in found["detail"] and found["results"] == []
    assert not [row for row in web.fake.seen if row.path.startswith("/search?")]


@on_the_hub
async def test_a_sign_in_that_ran_out_is_renewed_for_a_tool_and_an_ended_one_is_said(web, hub, monkeypatch):  # noqa: F811
    web.fake.lifetime = 300
    await web.ready()
    await tool(web, "web_search")
    web.fake.lifetime = 3600
    monkeypatch.setattr(nous_portal, "service", lambda: NousAuthService(clock=lambda: time.time() + 250))
    assert (await call(hub, "web_search", {"query": "one"}))["count"] == 1 and len(web.fake.renewals) == 1
    web.fake.live.clear()                                         # the gateway does not know the sign-in any more
    assert (await call(hub, "web_search", {"query": "two"}))["count"] == 1 and len(web.fake.renewals) == 2
    web.fake.live.clear()
    web.fake.revoked = True
    ended = await call(hub, "web_search", {"query": "three"})
    assert ended["reason"] == "policy_blocked" and "sign-in has ended" in ended["detail"]


@on_the_hub
async def test_agents_that_work_locally_and_guests_do_not_reach_the_gateway(web, hub):  # noqa: F811
    paper = page_of("agents-that-work-locally-and-guests")
    await web.ready()
    await tool(web, "web_search")
    await tool(web, "web_extract")
    assert (await call(hub, "web_extract", {"url": paper}))["via"] == "nous-gateway"
    asked = len(gateway(web))
    for agent in sorted(LOCAL_ONLY_AGENTS):
        for name, args in (("web_search", {"query": f"for {agent}"}), ("web_extract", {"url": paper})):
            refused = await call(hub, name, args, actor=agent)
            assert refused["ok"] is False and "only on this computer" in refused["detail"], (agent, name, refused)
    held = bind_turn_principal(Principal(channel="telegram", sender="7", admin=False))
    try:
        for name, args in (("web_search", {"query": "for a guest"}), ("web_extract", {"url": paper})):
            refused = await call(hub, name, args)
            assert refused["ok"] is False and refused["reason"] in ("policy_blocked", "portal_refused"), refused
    finally:
        reset_turn_principal(held)
    assert len(gateway(web)) == asked


@on_the_hub
async def test_a_question_that_is_looked_up_before_the_answer_goes_there_too_but_not_a_local_agents(web, hub, door):  # noqa: F811
    await web.ready()
    await tool(web, "web_search")
    hub.set("llm", tool_loop_enabled=True)
    session = await door.conversation("looks-up")
    await door.say("/chat", "Search the web for old wooden boats", session)
    assert [row.body["query"] for row in gateway(web)] == ["old wooden boats"]
    for agent in sorted(LOCAL_ONLY_AGENTS):
        answer = await door.say("/chat", "Search the web for private things", session, agent=agent)
        assert "The web was not searched" in json.dumps(answer), agent
    assert len(gateway(web)) == 1
    web.fake.tool = 402
    assert "no paid plan" in json.dumps(await door.say("/chat", "Search the web for old iron boats", session))


@on_the_hub
@pytest.mark.parametrize("name,why", [("JARVIS_STRICT_LOCAL", "strictly local"), ("JARVIS_SAFE_MODE", "safe mode")])
async def test_a_strictly_local_hub_and_safe_mode_stop_the_tools_and_the_proxy(web, hub, monkeypatch, name, why):  # noqa: F811
    await web.ready()
    await tool(web, "web_search")
    await proxy_on(web, hub)
    monkeypatch.setenv(name, "1")
    refused = await call(hub, "web_search", {"query": "old boats"})
    assert refused["ok"] is False and why in refused["detail"]
    assert (await web.http.post("/v1/nous/chat/completions", headers=web.key, json=ASK)).status_code in (403, 404)
    assert web.fake.seen == []


@on_the_hub
async def test_turning_on_needs_the_text_that_was_shown_an_allowed_account_and_a_sign_in(web, hub, monkeypatch):  # noqa: F811
    row = (await web.get(TOOLS))["tools"][0]
    for step in (None, web.allow):
        if step is not None:
            await step()
        assert "Nous Portal" in (await web.post(f"{TOOLS}/web_search", {"on": True, "revision": row["revision"]}, status=409))["error"]
    await web.sign_in()
    for body in ({"on": True}, {"on": True, "revision": "0" * 64}):
        assert (await web.post(f"{TOOLS}/web_search", body, status=409))["reason"] == "terms_changed"
    assert (await web.post(f"{TOOLS}/browser", {"on": True, "revision": "0" * 64}, status=404))["reason"] == "not_offered"
    await tool(web, "web_search")                                   # no chat model is needed for it
    real = nous_gateway.terms
    monkeypatch.setattr(nous_gateway, "terms", lambda part, auth=None: [*real(part, auth), "and something more"])
    web.fake.seen.clear()
    refused = await call(hub, "web_search", {"query": "old boats"})
    assert "has changed since you turned it on" in refused["detail"] and web.fake.seen == []
    assert next(one for one in (await web.get(TOOLS))["tools"] if one["id"] == "web_search")["terms_changed"] is True


@on_the_hub
async def test_without_the_audit_row_nothing_is_turned_on(web, hub, monkeypatch):  # noqa: F811
    await web.ready()

    def broken(_event):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(hub.orch.audit, "log", broken)
    assert (await tool(web, "web_search", status=503))["reason"] == "audit_unavailable"
    assert (await call(hub, "web_search", {"query": "old boats"}))["provider"] == "searxng" and gateway(web) == []


@on_the_hub
async def test_the_search_service_he_had_before_comes_back_and_one_set_in_the_environment_is_not_touched(web, hub, monkeypatch):  # noqa: F811
    await web.ready()
    integration_keys.set_choice("JARVIS_WEB_BACKEND", "tavily")
    await tool(web, "web_search")
    integration_keys.reset_for_tests()                               # the hub starts again
    assert "JARVIS_WEB_BACKEND" in integration_keys.apply_stored()
    assert (await call(hub, "web_search", {"query": "old boats"}))["provider"] == "nous-gateway"
    await tool(web, "web_search", on=False)
    assert (await call(hub, "web_search", {"query": "old boats 2"}))["backend"] == "tavily"
    integration_keys.set_choice("JARVIS_WEB_BACKEND", "")
    monkeypatch.setenv("JARVIS_WEB_BACKEND", "searxng")
    refused = await tool(web, "web_search", status=409)
    assert refused["reason"] == "env_managed" and "nous-gateway" in refused["error"]
    assert (await web.get())["places"]["tools"] == []
    assert (await call(hub, "web_search", {"query": "old boats 3"}))["provider"] == "searxng"
    monkeypatch.setenv("JARVIS_WEB_BACKEND", "nous-gateway")         # named, but not turned on: refused, never guessed
    named = await call(hub, "web_search", {"query": "old boats 4"})
    assert (named["available"], named["backend"]) == (False, "nous-gateway")
    await tool(web, "web_search")
    assert (await call(hub, "web_search", {"query": "old boats 5"}))["provider"] == "nous-gateway"
    assert "JARVIS_WEB_BACKEND" in (await tool(web, "web_search", on=False))["note"]
    assert (await call(hub, "web_search", {"query": "old boats 6"}))["available"] is False
    assert "nous-gateway" in reserved_names("web")


@on_the_hub
async def test_a_sign_in_of_another_portal_never_goes_to_the_real_gateway(web, monkeypatch):
    await web.ready()
    monkeypatch.delenv("JARVIS_NOUS_TOOL_GATEWAY_URL")
    row = (await web.get(TOOLS))["tools"][0]
    assert row["terms"] == [] and "JARVIS_NOUS_TOOL_GATEWAY_URL" in row["why"]
    assert (await web.post(f"{TOOLS}/web_search", {"on": True, "revision": "0" * 64}, status=409))["reason"] == "no_gateway"
    monkeypatch.setenv("JARVIS_NOUS_PORTAL_URL", "")
    assert nous_gateway.address() == "https://firecrawl-gateway.nousresearch.com"


# ── the page, the terminal, and the end of it ────────────────────────────────


@on_the_hub
async def test_info_says_the_sign_in_the_routes_and_the_way_in_and_open_shows_the_plan(web, hub, terminal, monkeypatch):  # noqa: F811
    await web.ready()
    await tool(web, "web_search")
    out = (await terminal("portal", "info")).out
    for part in ("signed in", f"model:     {MODEL}", "Web search (web_search)", "through Nous Portal",
                 "Page reading (web_extract)", "done by this computer", "Programs on this computer: off", "used in:   web_search"):
        assert part in out, part
    everything = json.loads((await terminal("portal", "info", "--json")).out)
    assert everything["hosted"]["tools"][0]["state"] == "portal" and "eyJ" not in json.dumps(everything)
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda page: opened.append(page) or True)
    page = web.fake.url + "/manage-subscription"
    assert page in (await terminal("portal", "open", "--print")).out and opened == []
    assert (await terminal("portal", "open")).code == nerva.EXIT_OK and opened == [page]
    assert web.fake.seen == []


@on_the_hub
async def test_withdrawing_ends_the_tools_and_the_proxy_and_gives_the_search_back(web, hub, terminal):  # noqa: F811
    paper = page_of("withdrawing-ends-the-tools-and-the")
    await web.ready()
    await tool(web, "web_search")
    await tool(web, "web_extract")
    await proxy_on(web, hub)
    assert portal_uses.in_use() is True                              # so the sign-in is renewed for them
    ended = await terminal("portal", "withdraw", "--yes")
    assert "web_search: not through the portal any more" in ended.out and "programs on this computer cannot" in ended.out
    web.fake.seen.clear()
    assert (await call(hub, "web_search", {"query": "old boats"}))["provider"] == "searxng"
    assert (await call(hub, "web_extract", {"url": paper}))["text"] == "read on this computer"
    assert (await web.http.post("/v1/nous/chat/completions", headers=web.key, json=ASK)).status_code == 403
    assert gateway(web) == [] and web.fake.answers == []


@on_the_hub
async def test_another_account_does_not_inherit_the_tools_or_the_proxy(web, hub):  # noqa: F811
    await web.ready()
    await tool(web, "web_extract")
    await proxy_on(web, hub)
    await web.sign_in()                                              # the same account again
    assert (await web.get())["places"]["tools"] == ["web_extract"] and (await web.get())["places"]["proxy"] is True
    integration_keys.set_choice("JARVIS_WEB_BACKEND", "tavily")
    await tool(web, "web_search")
    web.fake.subject = "account-two"
    await web.sign_in()
    assert (await web.get())["places"]["tools"] == [] and (await web.get())["places"]["proxy"] is False
    search = (await web.get(TOOLS))["tools"][0]                      # searches go back to who had them
    assert (search["state"], search["why"]) == ("direct", "")
    assert (await call(hub, "web_search", {"query": "old boats"}))["backend"] == "tavily" and gateway(web) == []


# ── the proxy ────────────────────────────────────────────────────────────────

ASK = {"model": MODEL, "messages": [{"role": "user", "content": "hello from an editor"}]}


async def proxy_on(portal, hub, *, turn_on=True):  # noqa: F811
    from agents.core.openai_api.store import get_store

    hub.set("openai_api", enabled=True, rate_limit_per_min=600)
    portal.key = {"Authorization": f"Bearer {get_store().issue('my editor', owner=True)[0]}"}
    if turn_on:
        found = (await portal.get(TOOLS))["proxy"]
        await portal.post("/proxy", {"on": True, "revision": found["revision"]})


@on_the_hub
async def test_no_program_reaches_the_account_before_the_owner_opens_the_proxy(web, hub, terminal):  # noqa: F811
    from agents.core.openai_api.store import get_store

    await web.ready()
    await proxy_on(web, hub, turn_on=False)
    for send in (lambda h: web.http.get("/v1/nous/models", headers=h),
                 lambda h: web.http.post("/v1/nous/chat/completions", headers=h, json=ASK)):
        closed = await send(web.key)
        assert closed.status_code == 403 and "is off" in closed.json()["error"]["message"]
    opened = await terminal("portal", "proxy", "on", typed="y\n")
    assert opened.code == nerva.EXIT_OK and "/v1/nous" in opened.out and "It never gets the sign-in" in opened.out
    assert (await web.http.get("/v1/nous/models", headers=web.key)).json()["data"][0]["id"] == MODEL

    guest = {"Authorization": f"Bearer {get_store().issue('a friend')[0]}"}
    away = {**web.key, "X-Forwarded-For": "203.0.113.9"}
    for headers, status in (({}, 401), (OWNER, 401), ({"Authorization": "Bearer nrv-wrong"}, 401), (guest, 403), (away, 403)):
        assert (await web.http.post("/v1/nous/chat/completions", headers=headers, json=ASK)).status_code == status
        assert (await web.http.get("/v1/nous/models", headers=headers)).status_code == status
    assert web.fake.seen == []
    assert (await terminal("portal", "proxy", "off")).code == nerva.EXIT_OK
    assert (await web.http.post("/v1/nous/chat/completions", headers=web.key, json=ASK)).status_code == 403
    hub.set("openai_api", enabled=False)
    assert (await web.http.get("/v1/nous/models", headers=web.key)).status_code == 404
    assert web.fake.seen == []


@on_the_hub
@pytest.mark.parametrize("stream", [False, True])
async def test_a_program_gets_the_answer_and_never_the_sign_in(web, hub, address, caplog, stream):  # noqa: F811
    await web.ready()
    await proxy_on(web, hub)
    caplog.set_level(logging.DEBUG)
    body = {**ASK, "stream": stream, "temperature": 0.2, "user": "somebody", "metadata": {"where": "home"}, "plugins": ["web"]}
    async with httpx.AsyncClient(base_url=address, timeout=20) as program:
        answer = await program.post("/v1/nous/chat/completions", json=body,
                                    headers={**web.key, "X-Title": "my secret project", "Cookie": "a=b"})
    assert answer.status_code == 200, answer.text
    if stream:
        frames = [line[6:] for line in answer.text.splitlines() if line.startswith("data: ")]
        assert frames[-1] == "[DONE]"
        said = "".join(choice["delta"].get("content", "") for frame in frames[:-1] for choice in json.loads(frame)["choices"])
        assert "usage" not in answer.text                             # only Nerva asked for it
    else:
        said = answer.json()["choices"][0]["message"]["content"]
    assert said == ANSWER
    assert answer.headers["x-nerva-left-out"] == "metadata, plugins, user"

    sent, = web.fake.answers
    key, access = web.key["Authorization"], sent.headers["Authorization"]
    assert access.startswith("Bearer ey") and key != access
    assert (sent.body["tags"], sent.body["temperature"], sent.body["messages"]) == (["product=nerva"], 0.2, ASK["messages"])
    assert not {"user", "metadata", "plugins"} & set(sent.body) and not {"X-Title", "Cookie"} & set(sent.headers)
    token = access.removeprefix("Bearer ")
    assert token not in answer.text and token not in str(answer.headers) and token not in caplog.text
    row, = (await web.get("/usage"))["requests"]
    assert (row["purpose"], row["state"], row["cost_usd"]) == ("proxy", "settled", pytest.approx(COST))


@on_the_hub
async def test_the_portals_refusal_is_passed_on_without_the_sign_in_and_one_turned_down_is_renewed(web, hub):  # noqa: F811
    await web.ready()
    await proxy_on(web, hub)
    web.fake.refuses = (400, "bad temperature, you sent {access}")
    refused = await web.http.post("/v1/nous/chat/completions", headers=web.key, json=ASK)
    assert refused.status_code == 400 and "bad temperature" in refused.text and "eyJ" not in refused.text
    web.fake.refuses = (402, "no credit")
    assert (await web.http.post("/v1/nous/chat/completions", headers=web.key, json=ASK)).status_code == 402
    web.fake.refuse_answers = 1
    renewed = await web.http.post("/v1/nous/chat/completions", headers=web.key, json=ASK)
    assert renewed.status_code == 200 and len(web.fake.renewals) == 1
    hosted = {**ASK, "tools": [{"type": "function", "function": {"name": "a"}}, {"type": "openrouter:web_search"}]}
    half = {**ASK, "messages": [{"role": "user", "content": "half a pair \ud800"}]}
    for body, status in (({**ASK, "model": DEAR}, 404), ({"model": MODEL}, 400), ({**ASK, "stream": "yes"}, 400),
                         (hosted, 400), ({**ASK, "tools": "all"}, 400), (half, 400)):
        web.fake.seen.clear()
        assert (await web.http.post("/v1/nous/chat/completions", headers=web.key, content=json.dumps(body))).status_code == status, body
        assert web.fake.seen == []


@on_the_hub
async def test_the_rules_of_a_chat_with_a_cloud_model_hold_for_a_program(web, hub):  # noqa: F811
    await web.ready()
    await proxy_on(web, hub)
    hub.set("llm", daily_cost_cap_usd=0.0001)
    hub.orch.llm_router.set_daily_cost_cap(0.0001)
    over = await web.http.post("/v1/nous/chat/completions", headers=web.key, json=ASK)
    assert over.status_code == 429 and "daily" in over.text.lower()
    hub.set("llm", daily_cost_cap_usd=0, chat_cloud_models=False)
    hub.orch.llm_router.set_daily_cost_cap(0)
    assert (await web.http.post("/v1/nous/chat/completions", headers=web.key, json=ASK)).status_code == 403
    assert web.fake.answers == []


@on_the_hub
async def test_a_program_that_hangs_up_ends_the_request_and_gives_its_place_back(web, hub, address):  # noqa: F811
    import threading

    await web.ready()
    await proxy_on(web, hub)
    hub.set("openai_api", max_concurrent=1)
    gate = web.fake.hold = threading.Event()
    web.fake.says = "many words " * 40
    async with httpx.AsyncClient(base_url=address, timeout=20, headers=web.key) as program:
        async with program.stream("POST", "/v1/nous/chat/completions", json={**ASK, "stream": True}) as answer:
            pieces = answer.aiter_text()
            assert "many" in await anext(pieces)
            assert (await program.post("/v1/nous/chat/completions", json=ASK)).status_code == 429
        gate.set()
        for _ in range(100):
            again = await program.post("/v1/nous/chat/completions", json=ASK)
            if again.status_code != 429:
                break
            await asyncio.sleep(0.02)
    assert again.status_code == 200
    assert cloud_ledger.in_flight() is False


def test_a_stream_is_ended_as_the_format_asks_and_a_broken_one_is_said_so():
    def through(*pieces, wants_usage=False):
        relay = nous_proxy._Relay(wants_usage)
        return b"".join(relay.feed(piece) for piece in pieces) + relay.end()

    last = b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\n'
    assert through(last[:20], last[20:]) == last + b"data: [DONE]\n\n"           # the portal left the end mark out
    assert through(last, b"data: [DONE]\n\n") == last + b"data: [DONE]\n\n"
    half = b'data: {"choices": [{"delta": {"content": "a"}}]}\n\n'
    assert through(half) == half                                                  # broken off: no end mark is made up
    count = b'data: {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}\n\n'
    assert count in through(count, wants_usage=True) and b"usage" not in through(count)
    said = through(b'data: {"error": {"message": "over: aaaaaaaaaaa.bbbbbbbbbbb.ccccccccc"}}\n\n')
    assert b"Nous Portal: over: [removed]" in said
    with pytest.raises(nous_proxy.ProxyRefused):
        through(b"x" * (nous_proxy._MAX_LINE + 1))
