"""H385: the owner's Nous Portal account answers chats after he allowed it, only where he chose it, and
not any more once he withdrew. Every request is attributed on both sides.

A stand-in for the portal on loopback (tests/support/fake_nous_portal.py) keeps what it was sent. In
front of it is a real hub over its HTTP address: the page's routes, ``POST /chat`` and
``POST /chat/stream``, and the terminal's own commands with their own client.
"""
import asyncio
import contextlib
import io
import json
import re
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from agents.cli import nerva
from agents.core import cost_tracker, portal_uses, settings_db
from agents.core import session_runtime as runtime
from agents.core.commands import Principal
from agents.core.llm import cloud_ledger, nous_portal
from agents.core.llm.nous_auth import NousAuthService
from agents.core.llm.nous_portal_backend import backend_for
from agents.core.llm.request_context import RequestOverrides, request_overrides_scope
from tests.support.fake_nous_portal import (
    CLIENT_ID,
    COST,
    DEAR,
    FREE,
    MODEL,
    UNPRICED,
    FakeNousPortal,
)
from tests.test_h076_runtime_control import SHARED, hub, on_the_hub, running  # noqa: F401
from tests.test_h364_message_model import OWNER, door  # noqa: F401

BASE = "/api/admin/nous-portal"
ANSWER = "the answer of the portal"
CHOICE = f"nous-portal:{MODEL}"


class Portal:
    """The account seen from the page."""

    def __init__(self, fake, door):  # noqa: F811
        self.fake, self.door, self.http = fake, door, door.http

    async def get(self, path="", status=200):
        answer = await self.http.get(BASE + path, headers=OWNER)
        assert answer.status_code == status, answer.text
        return answer.json()

    async def post(self, path, body=None, status=200):
        answer = await self.http.post(BASE + path, headers=OWNER, json=body or {})
        assert answer.status_code == status, answer.text
        return answer.json()

    async def allow(self):
        return await self.post("/allow", {"revision": (await self.get())["revision"]})

    async def sign_in(self):
        started = await self.post("/login")
        later = NousAuthService(clock=lambda: time.time() + 2)            # the wait the portal asks for
        assert await asyncio.to_thread(later.poll_login, "default", started["login_id"]) == {"state": "complete"}

    async def ready(self, model=MODEL):
        await self.allow()
        await self.sign_in()
        await self.post("/model", {"model": model})
        self.fake.seen.clear()


@pytest_asyncio.fixture(loop_scope="module")
async def portal(door, hub, monkeypatch):  # noqa: F811
    with FakeNousPortal() as fake:
        for name, value in {"JARVIS_NOUS_PORTAL_URL": fake.url, "JARVIS_NOUS_INFERENCE_BASE_URL": fake.url + "/v1",
                            "JARVIS_NOUS_CLIENT_ID": CLIENT_ID, "JARVIS_ROLE_VISION_PROVIDER": ""}.items():
            monkeypatch.setenv(name, value)
        hub.orch.llm_router._auxiliary_backends = {}
        hub.set("llm", chat_cloud_models=True)
        yield Portal(fake, door)


# ── nothing before the owner's word ──────────────────────────────────────────


@on_the_hub
async def test_nothing_is_sent_to_the_portal_before_the_owner_allows_it(portal, door):  # noqa: F811
    found = await portal.get()
    assert found["step"] == "allow" and found["places"]["conversations"] == []
    said = " ".join(found["terms"])
    for part in (portal.fake.url.removeprefix("http://"), "product=nerva", "train", "billed", "Withdraw", "frigga"):
        assert part in said, part
    for path in ("/login", "/try"):
        assert "not allowed" in (await portal.post(path, status=409))["error"] or path == "/try"
    await portal.get("/models", status=409)
    await portal.post("/model", {"model": MODEL}, status=409)
    session = await door.conversation("too-early")
    refused = await door.post("/chat", "hello", session, provider="nous-portal", model=MODEL)
    assert refused.status_code == 409 and "have not allowed Nous Portal" in refused.text
    assert "have not allowed Nous Portal" in (await door.say("/chat", f"/model {CHOICE}", session))["reply"]
    assert portal.fake.seen == []


@on_the_hub
async def test_a_changed_text_asks_again_and_an_old_text_cannot_be_agreed_to(portal, door, monkeypatch):  # noqa: F811
    await portal.ready()
    session = await door.conversation("changed-text")
    await door.say("/chat", f"/model {CHOICE}", session)
    old = (await portal.get())["revision"]
    monkeypatch.setattr(nous_portal, "terms", lambda auth=None: ["Something else is sent from now on."])
    found = await portal.get()
    assert (found["step"], found["terms_changed"], found["allowed"]) == ("allow", True, False)
    assert "has changed since you allowed it" in (await door.say("/chat", "hello", session))["reply"]
    assert (await portal.post("/allow", {"revision": old}, status=409))["reason"] == "terms_changed"
    assert portal.fake.seen == []
    assert (await portal.allow())["step"] == "try"                      # sign-in and model were kept
    assert ANSWER in (await door.say("/chat", "hello", session))["reply"]


# ── the flow, on the page and in the terminal ────────────────────────────────


@on_the_hub
async def test_the_page_goes_from_step_to_step_and_each_can_be_taken_up_later(portal, door):  # noqa: F811
    assert (await portal.allow())["step"] == "sign_in"
    started = await portal.post("/login")
    assert started["user_code"] == "WXYZ-1234" and "private-device-code" not in json.dumps(started)
    assert (await portal.get())["sign_in_open"] is True
    assert (await portal.post("/poll", {"login_id": started["login_id"]}))["state"] == "pending"
    await portal.sign_in()                                               # begun again: the older code is void
    assert (await portal.get())["step"] == "model"
    rows = {row["id"]: row for row in (await portal.get("/models"))["models"]}
    assert set(rows) == {MODEL, FREE, DEAR, UNPRICED}           # no painter, no name that is not one
    assert (rows[MODEL]["input"], rows[MODEL]["output"], rows[MODEL]["cached"], rows[MODEL]["context"]) == (2, 8, 0.2, 128_000)
    assert (rows[FREE]["input"], rows[UNPRICED]["input"]) == (0, None)
    for name in (DEAR, UNPRICED):                                # a high price, and one nobody knows
        asked = await portal.post("/model", {"model": name}, status=409)
        assert asked["needs"] == ["confirm_expensive"] and name in asked["detail"]
    assert (await portal.post("/model", {"model": "vendor/none"}, status=404))["reason"] == "unknown_model"
    assert (await portal.post("/model", {"model": MODEL}))["step"] == "try"
    tried = await portal.post("/try")
    assert tried["answer"] == ANSWER and tried["cost_usd"] == pytest.approx(COST)
    assert (tried["input_tokens"], tried["cache_read_tokens"], tried["output_tokens"]) == (1000, 600, 10)
    found = await portal.get()
    assert (found["step"], found["blocked"], found["choose_with"]) == ("use", "", f"/model {CHOICE}")
    assert "renew-1" not in json.dumps(found) and "eyJ" not in json.dumps(found)
    offered = (await door.http.get("/api/chat/models", headers=OWNER)).json()
    assert [row["models"][0]["model"] for row in offered["cloud"] if row["provider"] == "nous-portal"] == [MODEL]


@pytest_asyncio.fixture(loop_scope="module")
async def address(hub):  # noqa: F811
    """This hub on a real loopback port."""
    import uvicorn

    from agents import web

    server = uvicorn.Server(uvicorn.Config(web.app, host="127.0.0.1", port=0, lifespan="off", log_level="error"))
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    await serving


@pytest.fixture
def terminal(address):
    """``nerva`` with its own client, over that connection."""
    env = {"NERVA_HUB_URL": address, "JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"]}

    async def run(*words, typed=""):
        out, err = io.StringIO(), io.StringIO()
        inp = io.StringIO(typed)
        inp.isatty = lambda: bool(typed)
        context = nerva.Context(environ=env, inp=inp, out=out, err=err)
        code = await asyncio.to_thread(nerva.main, list(words), context=context)
        return SimpleNamespace(code=code, out=out.getvalue(), err=err.getvalue())

    return run


@on_the_hub
async def test_the_terminal_does_the_whole_flow_and_withdraws(portal, door, hub, terminal):  # noqa: F811
    refused = await terminal("portal", "setup", typed="n\n")
    assert refused.code == nerva.EXIT_FAILED and "product=nerva" in refused.out and portal.fake.seen == []
    done = await terminal("portal", "setup", typed=f"y\n{MODEL}\ny\n")
    assert done.code == nerva.EXIT_OK, done.err + done.out
    for part in ("WXYZ-1234", "Signed in.", f"{MODEL}  reads 128,000 tokens · $2 in, $8 out", f"It answered: {ANSWER}",
                 f"/model {CHOICE}"):
        assert part in done.out, part
    assert "eyJ" not in done.out and "renew-" not in done.out
    session = await door.conversation("from-the-terminal")
    await door.say("/chat", f"/model {CHOICE}", session)
    await door.say("/chat", "hello", session)
    used = await terminal("portal", "usage")
    assert re.search(r"chat by jarvis: 1 request\(s\), 1,000 tokens in \(600 from the cache\), 10 out", used.out), used.out
    assert "try: 1 request(s)" in used.out
    assert "1 conversation" in (await terminal("portal")).out
    ended = await terminal("portal", "withdraw", "--yes")
    assert ended.code == nerva.EXIT_OK and "the portal ended the sign-in" in ended.out
    assert "answered by Nerva's own routing from now on" in ended.out
    assert "allowed:   no" in (await terminal("portal", "status")).out


# ── where it answers, and where it never does ────────────────────────────────


@on_the_hub
@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_a_chat_with_it_says_nothing_of_the_owner_and_is_listed_for_him(portal, door, hub, path):  # noqa: F811
    await portal.ready()
    session = await door.conversation("a-very-private-conversation")
    answer = await door.say(path, "what is a hull", session, provider="nous-portal", model=MODEL)
    assert ANSWER in answer["reply"] and answer["model_calls"] == [{"provider": "nous-portal", "model": MODEL}]
    assert hub.lm.requests == []

    sent, = portal.fake.answers
    assert sent.body["tags"] == ["product=nerva"] and sent.body["model"] == MODEL
    assert sent.headers["Authorization"].startswith("Bearer ey")
    assert set(sent.headers) <= {"Host", "Authorization", "Content-Type", "Accept", "Accept-Encoding", "Content-Length",
                                 "Connection"}
    assert not {"user", "metadata", "session_id", "prompt_cache_key", "provider"} & set(sent.body)
    everything = json.dumps([sent.body, sent.headers])
    assert session not in everything and "the first message" not in everything     # earlier turns need his word

    report = await portal.get("/usage")
    row, = report["requests"]
    assert (row["session"], row["agent"], row["purpose"], row["state"]) == (session, "jarvis", "chat", "settled")
    assert (row["input_tokens"], row["cache_read_tokens"], row["output_tokens"]) == (1000, 600, 10)
    assert row["cost_usd"] == pytest.approx(COST) == report["cost_usd"]


@on_the_hub
async def test_its_words_appear_while_the_portal_still_writes_and_finish_when_he_withdraws(portal, door, address):  # noqa: F811
    await portal.ready()
    session = await door.conversation("written-in-place")
    gate = portal.fake.hold = threading.Event()
    long = portal.fake.says = "the answer of the portal comes in many words that take a while"
    words = []
    async with httpx.AsyncClient(base_url=address, headers=OWNER, timeout=20) as page, page.stream(
            "POST", "/chat/stream", json={"message": "tell me", "agent": "jarvis", "session_id": session,
                                          "provider": "nous-portal", "model": MODEL}) as answer:
        async for line in answer.aiter_lines():
            event = json.loads(line[6:]) if line.startswith("data: ") else {}
            if event.get("type") == "token":
                words.append((event["text"], gate.is_set()))
                if not gate.is_set():                                    # what is being written is not cut off
                    await portal.post("/withdraw")
                    gate.set()
    assert portal.fake.answers[0].body["stream"] is True
    assert portal.fake.held == [True]                # the portal waited for the withdrawal, and did not give up
    assert words[0] == ("the", False) and "".join(word for word, _late in words) == long
    row, = (await portal.get("/usage"))["requests"]  # what it cost stays known without the account
    assert (row["state"], row["cost_usd"]) == ("settled", pytest.approx(COST))
    assert cloud_ledger.standing()["unpriced"] == 0  # or a daily limit would hold every other cloud model


@on_the_hub
async def test_it_answers_only_where_it_is_chosen(portal, door, hub):  # noqa: F811
    await portal.ready()
    chosen, other = await door.conversation("chosen"), await door.conversation("other")
    await door.say("/chat", f"/model {CHOICE}", chosen)
    assert ANSWER in (await door.say("/chat", "one", chosen))["reply"]
    assert ANSWER not in (await door.say("/chat", "two", other))["reply"]
    assert len(portal.fake.answers) == 1
    # The hub's own cloud provider it cannot become.
    assert settings_db.validate_category("llm", {"compatible_provider": "nous-portal"})
    trust = (await door.http.get("/api/security/posture", headers=OWNER)).json()["data_handling"]
    row, = [row for row in trust["providers"] if row["provider"] == "nous-portal"]
    assert (row["acknowledged"], row["can_acknowledge"], row["policy"]) == (True, False, "unknown")
    # A model the account is not set up for is refused with the reason, and nothing is sent.
    refused = await door.post("/chat", "three", chosen, provider="nous-portal", model=DEAR)
    assert refused.status_code == 409 and f"set up for {MODEL}" in refused.text
    assert len(portal.fake.answers) == 1


@on_the_hub
async def test_an_agent_that_works_locally_never_reaches_it(portal, door, hub):  # noqa: F811
    await portal.ready()
    session = await door.conversation("local-agents")
    await door.say("/chat", f"/model {CHOICE}", session)
    for agent in ("frigga", "ultron", "howard"):
        reply = (await door.say("/chat", "a private question", session, agent=agent))["reply"]
        assert ANSWER not in reply and ("answer from" in reply), (agent, reply)
    assert portal.fake.seen == []


@on_the_hub
@pytest.mark.parametrize("name,why", [("JARVIS_STRICT_LOCAL", "strictly local"), ("JARVIS_SAFE_MODE", "safe mode")])
async def test_a_strictly_local_hub_and_safe_mode_refuse_it(portal, door, monkeypatch, name, why):  # noqa: F811
    await portal.ready()
    session = await door.conversation("held")
    await door.say("/chat", f"/model {CHOICE}", session)
    monkeypatch.setenv(name, "1")
    assert why in (await door.say("/chat", "hello", session))["reply"]
    assert why in (await portal.get())["held"]
    await portal.get("/models", status=409)
    assert await portal_uses.keep_alive() == "held"
    assert portal.fake.seen == []


@on_the_hub
async def test_a_call_outside_a_governed_turn_is_refused_and_a_user_field_is_not_passed_on(portal, hub):  # noqa: F811
    await portal.ready()
    backend = backend_for(hub.orch.llm_router, MODEL)
    assert ANSWER not in await backend.generate(MODEL, "nobody checked this")
    assert portal.fake.seen == []
    with request_overrides_scope(RequestOverrides(extra_body={"user": "a name", "top_p": 0.5})):
        await portal_uses.try_model(hub.orch)
    sent, = portal.fake.answers
    assert sent.body["top_p"] == 0.5 and "user" not in sent.body


@on_the_hub
async def test_a_guest_does_not_use_the_owners_account(portal, door, hub):  # noqa: F811
    await portal.ready()
    await hub.say(f"/model {CHOICE}", session="shared-room")
    reply = await hub.say("hello from a guest", session="shared-room", who=Principal(channel="web", admin=False))
    assert ANSWER not in reply and portal.fake.answers == []


@on_the_hub
async def test_the_daily_limit_holds_for_it_at_the_portals_own_price(portal, door, hub):  # noqa: F811
    await portal.ready()
    session = await door.conversation("limited")
    await door.say("/chat", f"/model {CHOICE}", session)
    hub.set("llm", daily_cost_cap_usd=0.0001)
    hub.orch.llm_router.set_daily_cost_cap(0.0001)
    reply = (await door.say("/chat", "hello", session))["reply"]
    assert "daily" in reply.lower() and portal.fake.answers == []
    # Nobody knows this one's price: that of its family elsewhere is no price of the portal, so a limit refuses it.
    await portal.post("/model", {"model": UNPRICED, "confirm_expensive": True})
    assert cost_tracker._price_for(UNPRICED, "cloud", "openrouter") and not cost_tracker._price_for(
        UNPRICED, "cloud", "nous-portal")
    await portal.post("/model", {"model": MODEL})
    hub.set("llm", daily_cost_cap_usd=0)
    hub.orch.llm_router.set_daily_cost_cap(0)
    assert ANSWER in (await door.say("/chat", "hello", session))["reply"]


@on_the_hub
async def test_as_a_row_of_the_fallback_list_it_goes_on_where_the_local_model_failed(portal, door, hub, monkeypatch):  # noqa: F811
    from agents import web

    monkeypatch.setattr(web.app.state, "runtime_profile", ("studio", "named"), raising=False)
    await portal.ready()
    hub.set("llm", cloud_fallback="on-demand")
    assert (await portal.post("/fallback", {"on": True}))["places"]["fallback"] is True
    session = await door.conversation("falls-back")
    hub.lm.script = [None, None, None, None]
    assert ANSWER in (await door.say("/chat", "hello", session))["reply"]
    assert portal.fake.answers[0].body["tags"] == ["product=nerva"]
    for page in ("/api/admin/integrations", "/api/admin/local-fallbacks", "/api/admin/llm/builtin-models"):
        answer = await door.http.get(page, headers=OWNER)                  # it is named there, and offered nowhere
        assert answer.status_code == 200, answer.text
        assert (MODEL in answer.text) is (page != "/api/admin/llm/builtin-models")
    await portal.post("/model", {"model": FREE})                          # the row follows the account
    assert [row["model"] for row in settings_db.get_value("llm", "local_fallbacks")] == [FREE]
    assert (await portal.post("/fallback", {"on": False}))["places"]["fallback"] is False


# ── the sign-in is kept, and is not asked for for ever ───────────────────────


@on_the_hub
async def test_a_message_renews_a_sign_in_that_ran_out_and_one_that_was_turned_down(portal, door, monkeypatch):  # noqa: F811
    portal.fake.lifetime = 300
    await portal.ready()
    session = await door.conversation("renewed")
    await door.say("/chat", f"/model {CHOICE}", session)
    portal.fake.lifetime = 3600
    monkeypatch.setattr(nous_portal, "service", lambda: NousAuthService(clock=lambda: time.time() + 250))
    assert ANSWER in (await door.say("/chat", "hello", session))["reply"] and len(portal.fake.renewals) == 1
    portal.fake.refuse_answers = 1
    refused = await door.say("/chat", "hello", session)
    assert ANSWER not in refused["reply"] and "sign-in" in json.dumps(refused)
    assert ANSWER in (await door.say("/chat", "again", session))["reply"] and len(portal.fake.renewals) == 2
    portal.fake.refuse_answers = 9                                        # a renewed one is turned down as well
    await door.say("/chat", "three", session)
    await door.say("/chat", "four", session)
    asked = len(portal.fake.seen)
    assert "sign-in has ended" in (await door.say("/chat", "five", session))["reply"]
    assert len(portal.fake.seen) == asked and (await portal.get())["sign_in"] == "ended"


@on_the_hub
async def test_two_messages_turned_down_with_the_same_sign_in_do_not_end_it(portal, door):  # noqa: F811
    await portal.ready()
    sessions = [await door.conversation("side-by-side-1"), await door.conversation("side-by-side-2")]
    portal.fake.refuse_answers, portal.fake.together = 2, threading.Barrier(2)
    await asyncio.gather(*(door.say("/chat", "hello", one, provider="nous-portal", model=MODEL) for one in sessions))
    assert len(portal.fake.answers) == 2 and (await portal.get())["sign_in"] == "ok"
    again = await door.say("/chat", "again", sessions[0], provider="nous-portal", model=MODEL)
    assert ANSWER in again["reply"] and len(portal.fake.renewals) == 1


@on_the_hub
async def test_the_background_renews_only_an_allowed_account_that_is_in_use_and_gives_up(portal, door, monkeypatch):  # noqa: F811
    assert await portal_uses.keep_alive() == "not allowed"
    portal.fake.lifetime = 600
    await portal.ready()
    assert await portal_uses.keep_alive() == "not in use" and portal.fake.seen == []
    session = await door.conversation("keeps")
    await door.say("/chat", f"/model {CHOICE}", session)
    assert await portal_uses.keep_alive() == "renewed" and len(portal.fake.renewals) == 1

    portal.fake.busy, clock = True, [time.time()]
    monkeypatch.setattr(nous_portal, "_now", lambda: clock[0])
    said = []
    for _ in range(90):
        said.append(await portal_uses.keep_alive())
        clock[0] += nous_portal.KEEP_RETRY
    assert said.count("failed") == nous_portal.KEEP_TRIES and set(said) == {"failed", "waiting"}, said
    quiet = len(portal.fake.seen)
    clock[0] += 10 * nous_portal.KEEP_RETRY_MOST
    assert await portal_uses.keep_alive() == "waiting" and len(portal.fake.seen) == quiet
    assert (await portal.get())["renewal"]["stopped"] is True
    row = await doctor_row(portal)
    assert row["state"] == "failed" and "stopped trying" in row["message"]


async def doctor_row(portal):
    from agents.core.llm.provider_report import _model_rows
    from agents.core.llm.providers import get_profile

    row, = await _model_rows(get_profile("nous-portal"), "", False)
    return row


@on_the_hub
async def test_a_refused_renewal_ends_the_sign_in_and_is_said_on_the_page_and_by_the_doctor(portal, door):  # noqa: F811
    portal.fake.lifetime = 600
    await portal.ready()
    session = await door.conversation("refused-renewal")
    await door.say("/chat", f"/model {CHOICE}", session)
    portal.fake.revoked = True
    assert await portal_uses.keep_alive() == "ended"
    asked = len(portal.fake.seen)
    assert await portal_uses.keep_alive() == "signed out" and len(portal.fake.seen) == asked
    assert (await portal.get())["sign_in"] == "ended"
    row = await doctor_row(portal)
    assert (row["verdict"], row["state"]) == ("auth_failed", "failed") and "sign in again" in row["action"]
    assert "sign-in has ended" in (await door.say("/chat", "hello", session))["reply"]
    portal.fake.revoked = False
    await portal.sign_in()                                                 # the consent, the model and the place stand
    assert ANSWER in (await door.say("/chat", "hello", session))["reply"]


@on_the_hub
async def test_another_account_does_not_inherit_the_model(portal):
    await portal.ready()
    portal.fake.subject = "account-two"
    await portal.sign_in()
    found = await portal.get()
    assert (found["step"], found["model"], found["allowed"]) == ("model", None, True)


async def test_the_hub_looks_every_quarter_of_an_hour():
    from agents.core.scheduler_service import SchedulerService

    jobs = {}
    scheduler = SimpleNamespace(add_job=lambda job, *a, id, **k: jobs.__setitem__(id, (job, a, k)))
    SchedulerService(SimpleNamespace(heartbeat_scheduler=SimpleNamespace(scheduler=scheduler))).schedule_portal_keepalive()
    job, how, when = jobs["portal-keepalive"]
    assert (how, when["minutes"]) == (("interval",), 15)
    assert await job() == {"portal": "not allowed"}


# ── withdrawal ───────────────────────────────────────────────────────────────


@on_the_hub
async def test_one_step_takes_it_out_of_every_place_and_says_who_answers_now(portal, door, hub):  # noqa: F811
    await portal.ready()
    first, second = await door.conversation("first"), await door.conversation("second")
    await door.say("/chat", f"/model {CHOICE}", first)
    await door.say("/chat", f"/model {CHOICE} --once", second)
    await door.say("/chat", "/reasoning low", first)
    await door.say("/chat", f"/model ollama:{SHARED} --global", second)
    entry = {"provider": "nous-portal", "model": MODEL}
    hub.set("llm", channel_overrides={"telegram": {**entry, "reasoning": "low"}, "voice": entry},
            agent_overrides={"apollo": {**entry, "role": "music", "channels": {"web": entry}}})
    await portal.post("/fallback", {"on": True})
    found = (await portal.get())["places"]
    assert found == {"conversations": [first], "next_messages": [second], "channels": ["telegram", "voice"],
                     "agents": ["apollo", "apollo on web"], "fallback": True, "pictures": False, "tools": [], "proxy": False}

    ended = await portal.post("/withdraw")
    assert ended["ended_at_portal"] is True and portal.fake.ended == ["renew-1", portal.fake.ended[1]]
    assert {row["session"]: row["now"] for row in ended["conversations"]} == dict.fromkeys(
        (first, second), f"ollama:{SHARED} (the hub-wide choice)")
    assert ended["still_named"] == [] and not any((await portal.get())["places"].values())
    assert runtime.default_store().get("session", first) == {"reasoning": "low"}
    assert settings_db.get_value("llm", "channel_overrides") == {"telegram": {"reasoning": "low"}}
    assert settings_db.get_value("llm", "agent_overrides") == {"apollo": {"role": "music"}}
    portal.fake.seen.clear()
    assert "answer from ollama" in (await door.say("/chat", "hello", first))["reply"]
    assert (await door.post("/chat", "hello", first, provider="nous-portal", model=MODEL)).status_code == 409
    assert portal.fake.seen == [] and (await portal.get())["step"] == "allow"


@on_the_hub
async def test_the_record_names_a_conversation_until_it_is_deleted(portal, door, hub):  # noqa: F811
    await portal.ready()
    session = await door.conversation("deleted-later")
    await door.say("/chat", "hello", session, provider="nous-portal", model=MODEL)
    hub.orch.forget_channel_session(session)                   # a visitor's idle chat is put away, not deleted
    row, = (await portal.get("/usage"))["requests"]
    assert row["session"] == session
    await door.conversation("the-one-open-now")
    gone = await door.http.delete(f"/sessions/{session}?confirm=DELETE", headers=OWNER)
    assert gone.status_code == 200, gone.text
    row, = (await portal.get("/usage"))["requests"]
    assert (row["session"], row["cost_usd"]) == ("", pytest.approx(COST))


@on_the_hub
@pytest.mark.parametrize("again", [False, True])
async def test_withdrawing_stops_a_turn_that_had_already_begun(portal, door, hub, again):  # noqa: F811
    """The model asks for a tool; while it runs the owner withdraws. The turn's second request never leaves, also
    when he has allowed the account *again* by then: that is another permission."""
    await portal.ready()
    hub.set("llm", tool_loop_enabled=True)
    session = await door.conversation("in-the-middle")
    portal.fake.call = ("get_time", {})

    async def withdraws():
        await portal_uses.withdraw(hub.orch)
        if again:
            await portal.ready()                                         # it empties the list of requests

    portal.fake.after_call = lambda: asyncio.run_coroutine_threadsafe(withdraws(), loop).result(20)
    loop = asyncio.get_running_loop()
    reply = (await door.say("/chat", "what time is it", session, provider="nous-portal", model=MODEL))["reply"]
    assert len(portal.fake.answers) == (0 if again else 1) and ANSWER not in reply
    assert ("changed during this turn" if again else "have not allowed Nous Portal") in reply


@on_the_hub
async def test_a_portal_without_a_way_to_end_a_sign_in_or_out_of_reach_is_said_so(portal):
    await portal.ready()
    portal.fake.names_revocation = False
    ended = await portal.post("/withdraw")
    assert ended["ended_at_portal"] is False and "no way for an app" in ended["portal"] and portal.fake.url in ended["portal"]
    assert (await portal.get())["sign_in"] == "none"


@on_the_hub
async def test_a_portal_address_that_became_invalid_does_not_stop_a_withdrawal(portal, monkeypatch):
    await portal.ready()
    monkeypatch.setenv("JARVIS_NOUS_PORTAL_URL", "not an address")
    ended = await portal.post("/withdraw")
    assert ended["ended_at_portal"] is False and "address has changed" in ended["portal"] and portal.fake.seen == []


@on_the_hub
@pytest.mark.parametrize("since", ["", "the text changed", "the record is damaged"])
async def test_signing_out_by_the_older_command_withdraws_it_as_well(portal, door, monkeypatch, since):  # noqa: F811
    await portal.ready()
    session = await door.conversation("older-command")
    await door.say("/chat", f"/model {CHOICE}", session)
    if since == "the text changed":
        monkeypatch.setattr(nous_portal, "terms", lambda auth=None: ["Something else is sent from now on."])
    elif since:
        damage()
    answer = await door.http.post("/api/oauth/nous/logout", headers=OWNER, json={"profile": "default"})
    assert answer.status_code == 200, answer.text
    assert answer.json()["withdrawn"]["ended_at_portal"] is ("damaged" not in since)
    assert runtime.default_store().get("session", session) == {}
    assert (await portal.get())["step"] == "allow"


def damage():
    import sqlite3

    with contextlib.closing(sqlite3.connect(NousAuthService().store.path)) as db, db:
        db.execute("UPDATE nous_profiles SET payload = 'not a record'")


@on_the_hub
async def test_a_damaged_record_allows_nothing_and_can_be_withdrawn(portal, door):  # noqa: F811
    await portal.ready()
    session = await door.conversation("damaged")
    await door.say("/chat", f"/model {CHOICE}", session)
    damage()
    assert "could not be read" in (await door.say("/chat", "hello", session))["reply"]
    await portal.get(status=503)
    assert (await portal.post("/withdraw"))["withdrawn"] is True
    assert (await portal.get())["step"] == "allow" and portal.fake.answers == []


async def test_a_record_of_requests_from_before_gets_the_new_names(tmp_path):
    import sqlite3

    path = tmp_path / "cloud_requests.db"
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE requests (id TEXT PRIMARY KEY, day TEXT NOT NULL, at REAL NOT NULL, provider TEXT NOT NULL,"
                   " model TEXT NOT NULL, kind TEXT NOT NULL, task TEXT NOT NULL, state TEXT NOT NULL, input_tokens INTEGER"
                   " NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0, cache_read_tokens INTEGER NOT NULL DEFAULT 0,"
                   " cache_write_tokens INTEGER NOT NULL DEFAULT 0, cost_usd REAL, bound_usd REAL, basis TEXT NOT NULL DEFAULT '')")
        db.execute("CREATE TABLE days (day TEXT PRIMARY KEY, before TEXT NOT NULL DEFAULT '', short_usd REAL)")
        db.execute("INSERT INTO requests (id, day, at, provider, model, kind, task, state) VALUES"
                   " ('a', '2099-01-01', 1.0, 'nous', 'm', 'generation', '', 'settled')")
    cloud_ledger.set_path(path)
    report = cloud_ledger.account_report(("nous",), since_day="2000-01-01", limit=5)
    assert [(row["session"], row["purpose"]) for row in report["requests"]] == [("", "")]
