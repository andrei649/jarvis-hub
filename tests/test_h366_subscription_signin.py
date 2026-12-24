"""H366: the owner's ChatGPT plan answers the chat, and goes on doing so when its access runs out.

The owner signs in, chooses a model and writes over the routes the desktop calls. A stand-in
for the provider keeps the rules OpenAI documents for this sign-in: an access token lives an
hour, a refresh token works once and is replaced, and a model request is answered for the
account whose access token it carries. Everything said here about "the chat uses that
identity" is what that server saw.
"""
import asyncio
import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from agents import web
from agents.core import chatgpt_connection as connection
from agents.core import estop, http_client, secrets
from agents.core.agent import Agent
from agents.core.config import JarvisConfig
from agents.core.http_client import PluginHTTPClient
from agents.core.llm import selection_proof
from agents.core.llm.nous_credentials import NousAuthStore
from agents.core.memory import conversation, persistence
from agents.core.orchestrator import Orchestrator
from agents.core.routers import _deps
from agents.core.secrets import SecretStore
from tests.test_chatgpt_connection import SCOPES, b64, b64int
from tests.test_chatgpt_plan_chat import events, stream
from tests.test_settings_db import temp_db  # noqa: F401

ORIGIN = "http://127.0.0.1:46783"
PLAN = "/api/admin/chatgpt-plan"
CLIENT = "oaiapp_synthetic"
MODEL = "first"
OWNER = "owner@example.invalid"
ADMIN = {"X-Admin-Token": "h366-owner", "Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}
HOUR = 3600
PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class OpenAI:
    """The provider's side: accounts, one-time refresh tokens and what each request carried."""

    def __init__(self, clock):
        self.clock, self.account, self.issued = clock, OWNER, 0
        self.access, self.refresh = {}, {}      # token -> (account, expiry) / account
        self.form = self.query = None
        self.renewals, self.answered, self.wire = [], [], []
        self.renewal_reply = self.renewal_gate = None
        self.model_status = 200

    def tokens(self, account):
        self.issued += 1
        head = b64(json.dumps({"alg": "RS256"}).encode())
        body = b64(json.dumps({"client_id": CLIENT, "sub": "opaque", "n": self.issued}).encode())
        access, refresh = f"{head}.{body}.plan-access-{self.issued}", f"plan-refresh-{self.issued}"
        self.access[access] = (account, self.clock() + HOUR)
        self.refresh[refresh] = account
        now = int(self.clock())
        claims = {"iss": connection.ISSUER, "aud": CLIENT, "sub": f"subject-of-{account}", "email": account,
                  "iat": now, "exp": now + HOUR, "nonce": self.query["nonce"][0]}
        signed = ".".join(b64(json.dumps(part).encode()) for part in ({"alg": "RS256", "kid": "one"}, claims))
        proof = b64(PRIVATE.sign(signed.encode(), padding.PKCS1v15(), hashes.SHA256()))
        return {"access_token": access, "refresh_token": refresh, "token_type": "Bearer", "scope": SCOPES,
                "expires_in": HOUR, "id_token": f"{signed}.{proof}"}

    async def sign_in_side(self, request):
        url = f"https://{request.headers['host']}{request.url.path}"
        if url == connection.JWKS:
            public = PRIVATE.public_key().public_numbers()
            return httpx.Response(200, json={"keys": [{"kty": "RSA", "kid": "one", "alg": "RS256", "use": "sig",
                                                       "n": b64int(public.n), "e": b64int(public.e)}]})
        if url == connection.CATALOG:
            bearer = request.headers["authorization"].removeprefix("Bearer ")
            if self.access.get(bearer, ("", 0))[1] <= self.clock():
                return httpx.Response(401)
            return httpx.Response(200, json={"models": [
                {"slug": MODEL, "display_name": "First", "visibility": "list"}]})
        assert url == connection.TOKEN, url
        form = {key: value[0] for key, value in parse_qs(request.content.decode()).items()}
        if form["grant_type"] == "authorization_code":
            return httpx.Response(200, json=self.tokens(self.account))
        self.renewals.append(form)
        if self.renewal_gate:
            started, release = self.renewal_gate
            started.set()
        if isinstance(self.renewal_reply, Exception):
            raise self.renewal_reply
        if self.renewal_reply is not None:
            return self.renewal_reply
        account = self.refresh.pop(form["refresh_token"], None)
        if account is None:
            return httpx.Response(400, json={"error": {"code": "refresh_token_reused"}})
        reply = self.tokens(account)
        if self.renewal_gate:
            await release.wait()        # the old token is spent now; the answer is still on its way
        return httpx.Response(200, json=reply)

    async def model_side(self, _transport, request):
        if request.method == "GET" and request.url.host in {"127.0.0.1", "localhost"}:
            return httpx.Response(503)
        assert (request.method, str(request.url)) == ("POST", "https://api.openai.com/v1/responses")
        bearer = request.headers["authorization"].removeprefix("Bearer ")
        self.wire.append(json.loads(request.content))
        account, expiry = self.access.get(bearer, ("", 0))
        if self.model_status != 200 or expiry <= self.clock():
            return httpx.Response(self.model_status if self.model_status != 200 else 401)
        self.answered.append((account, bearer))
        reply = events()
        reply[-1]["response"]["model"] = MODEL
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=stream(reply))


@pytest.fixture
async def plan(tmp_path, monkeypatch, temp_db):  # noqa: F811
    profile = tmp_path / "profile"
    for name, value in {"JARVIS_HOME": str(profile), "JARVIS_USER_HOME": str(profile),
                        "JARVIS_KEY_DIR": str(tmp_path / "keys"), "JARVIS_ADMIN_TOKEN": ADMIN["X-Admin-Token"],
                        "JARVIS_USER_TOKEN": "h366-guest", "JARVIS_ACTION_KERNEL": "", "JARVIS_STRICT_LOCAL": "",
                        **dict.fromkeys(("GEMINI_API_KEY", "GEMINI_API_KEYS", "ANTHROPIC_API_KEY",
                                         "ANTHROPIC_API_KEYS", "OPENAI_API_KEY"), "")}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(secrets, "DEFAULT_STORE", profile / "security" / "secrets.enc")
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(conversation, "MEMORY_DIR", profile)
    monkeypatch.setattr(persistence, "MEMORY_DIR", profile)
    monkeypatch.setattr(http_client, "host_is_local", lambda host: host in {"127.0.0.1", "localhost"})
    for guard in (web._user_guard, _deps.user_guard):
        monkeypatch.delitem(web.app.dependency_overrides, guard, raising=False)
    store = NousAuthStore(tmp_path / "plan.sqlite3", cipher=SecretStore(tmp_path / "plan-key"))
    monkeypatch.setattr(connection, "_store", lambda **_kwargs: store)
    later = SimpleNamespace(seconds=0)
    monkeypatch.setattr(connection, "_now", lambda: time.time() + later.seconds)
    server = OpenAI(lambda: time.time() + later.seconds)
    monkeypatch.setattr(connection, "_http", lambda: PluginHTTPClient(
        "h366-plan", resolver=lambda *_a, **_k: (["93.184.216.34"], None),
        circuit_breaker=http_client.CircuitBreaker(failure_threshold=100),
        transport_factory=lambda _target: httpx.MockTransport(server.sign_in_side)))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request",
                        lambda transport, request: server.model_side(transport, request))
    selection_proof._LAST.clear()
    orch = Orchestrator(JarvisConfig())
    orch.checkpoints.initialize()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    monkeypatch.setattr(web, "orch", orch)
    orch.agents["athena"] = Agent("athena", {}, orch.llm_router)
    orch.checkpoints.create_session_record("selected")
    await orch.memory.new_session("selected")
    await orch.memory.add_turn("selected", "user", "Our label is Apricot North.", channel="web")
    await orch.memory.add_turn("selected", "assistant", "Noted.", agent_id="frigga", channel="web")
    orch.session_id = orch.memory.conversation.current_session_id = "selected"
    app = httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app, client=("127.0.0.1", 43122)),
                            base_url=ORIGIN, headers=ADMIN)
    async with app:
        yield SimpleNamespace(server=server, later=later, orch=orch, app=app, store=store, monkeypatch=monkeypatch)
    selection_proof._LAST.clear()
    await orch.llm_router.aclose()
    orch.checkpoints.close()
    orch.audit.close()


async def sign_in(plan, account=OWNER):
    """Consent in the browser: the page's link, the provider's page, and the way back."""
    plan.server.account = account
    started = await plan.app.post(f"{PLAN}/connect", json={})
    assert started.status_code == 200, started.text
    plan.server.query = parse_qs(urlsplit(started.json()["url"]).query)
    return await plan.app.get("/api/oauth/chatgpt/callback", params={
        "state": plan.server.query["state"][0], "code": "owner-code", "client_id": CLIENT})


async def ready(plan, account=OWNER):
    back = await sign_in(plan, account)
    assert back.status_code == 303, back.text
    chosen = await plan.app.post(f"{PLAN}/select", json={
        "model": MODEL, "confirm_expensive": True, "acknowledge_training": True})
    assert chosen.status_code == 200, chosen.text


async def say(plan, path="/chat", agent="athena"):
    response = await plan.app.post(path, json={
        "message": "Which label did we choose?", "agent": agent, "session_id": "selected"})
    assert response.status_code == 200, response.text
    if path == "/chat":
        return response.json()
    frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    return next(frame for frame in frames if frame["type"] == "end")


def written(plan):
    return [(row.action_taken, row.content_preview) for row in plan.orch.audit.query(limit=200)]


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_the_chat_goes_on_hour_after_hour_on_the_account_that_signed_in(plan, path):
    await ready(plan)
    for hour in range(3):
        reply = await say(plan, path)
        assert (reply["reply"] if path == "/chat" else reply["text"]).strip() == "answer", reply
        assert len(plan.server.renewals) == hour
        plan.later.seconds += HOUR
    accounts, bearers = zip(*plan.server.answered, strict=True)
    assert accounts == (OWNER,) * 3 and len(set(bearers)) == 3
    # Each renewal presented the replacement of the one before, for the same registration.
    assert [form["refresh_token"] for form in plan.server.renewals] == ["plan-refresh-1", "plan-refresh-2"]
    assert {form["client_id"] for form in plan.server.renewals} == {CLIENT}
    rows = written(plan)
    assert [action for action, _ in rows].count("chatgpt_plan_renewed") == 2
    assert plan.orch.audit.verify_chain()[0]
    saved = plan.store.path.read_bytes() + json.dumps(rows).encode()
    assert not any(secret in saved for secret in (b"plan-access", b"plan-refresh", OWNER.encode()))
    assert (await plan.app.get(PLAN)).json() == {"connected": True, "account": OWNER, "selected_model": MODEL}


async def test_the_page_proves_that_the_chosen_route_sends_the_sign_in_it_names(plan):
    await ready(plan)
    async def prove():
        response = await plan.app.post("/api/admin/integrations/proof", json={"route": "cloud"})
        assert response.status_code == 200, response.text
        return response.json()["proof"]

    async def row():
        rows = (await plan.app.get("/api/admin/integrations")).json()["in_use"]
        return next(entry for entry in rows if entry["id"] == "cloud")

    plan.later.seconds = HOUR           # the check renews what ran out, and proves what it then sends
    proof = await prove()
    assert (proof["ok"], proof["verdict"]) == (True, "proven"), proof
    assert f"with your ChatGPT sign-in ({OWNER})" in proof["message"]
    assert plan.server.answered[-1][0] == OWNER and len(plan.server.renewals) == 1
    assert (await row())["key"] == {"kind": "sign-in", "name": f"your ChatGPT sign-in ({OWNER})", "hint": None}
    assert (await row())["last_proof"]["ok"] is True

    # A route that sends another identity than the one saved is not called proven.
    foreign = plan.server.tokens("someone-else@example.invalid")["access_token"]
    with plan.monkeypatch.context() as patch:
        patch.setattr(connection, "access_for_chat", lambda *_args: foreign)
        proof = await prove()
    assert plan.server.answered[-1] == ("someone-else@example.invalid", foreign)
    assert (proof["ok"], proof["verdict"]) == (False, "other_key"), proof
    assert "not the one saved now" in proof["message"] and foreign not in json.dumps(proof)

    # The proof was of one sign-in; it does not stand for the next one.
    assert (await prove())["ok"] is True
    assert (await plan.app.post(f"{PLAN}/disconnect", json={})).status_code == 200
    await ready(plan, "second@example.invalid")
    assert (await row())["last_proof"] is None
    assert "second@example.invalid" in (await prove())["message"]


async def test_no_connection_while_renewing_costs_the_answer_and_not_the_sign_in(plan):
    await ready(plan)
    plan.later.seconds = HOUR
    for fault in (httpx.ConnectError("offline"), httpx.Response(503), httpx.Response(403, text="a proxy's page"),
                  httpx.Response(200, text="<html>hotel sign-in</html>")):
        plan.server.renewal_reply = fault
        reply = await say(plan)
        assert reply["reply"].strip() != "answer" and plan.server.wire == [], reply
        assert reply["outcome"]["failure"]["provider"] == "chatgpt-plan", reply
    assert "could not be reached" in (await failure(plan, httpx.ConnectError("offline")))["title"]
    # Refused without the word that ends it: kept, so the reply does not call it ended.
    for status in (401, 403):
        said = await failure(plan, httpx.Response(status, json={"error": "invalid_client"}))
        assert (said["code"], said["status"]) == ("auth", status) and "ended" not in said["title"], said
        assert "Ask again" in said["action"] and (await plan.app.get(PLAN)).json()["connected"] is True
    plan.server.renewal_reply = None
    assert (await say(plan))["reply"].strip() == "answer"
    assert plan.server.answered[0][0] == OWNER


async def failure(plan, reply):
    plan.server.renewal_reply = reply
    return (await say(plan))["outcome"]["failure"]


@pytest.mark.parametrize("body", [
    {"error": "invalid_grant"}, {"error": {"code": "refresh_token_invalidated"}}, {"error": {"code": "token_expired"}},
])
async def test_access_withdrawn_at_the_provider_ends_the_sign_in_and_says_so(plan, body):
    await ready(plan)
    plan.later.seconds = HOUR
    said = await failure(plan, httpx.Response(400 if body["error"] == "invalid_grant" else 401, json=body))
    assert said["code"] == "auth" and "Integrations" in said["action"] and "Sign in again" in said["action"], said
    assert "key" not in said["title"].lower()
    routes = (await plan.app.get("/api/admin/integrations")).json()["in_use"]
    assert "not signed in" in next(row for row in routes if row["id"] == "cloud")["problem"]
    status = (await plan.app.get(PLAN)).json()
    assert status == {"connected": False, "ended": True, "account": OWNER}
    assert "chatgpt_plan_ended" in [action for action, _ in written(plan)]
    # Nothing answers in its place, and nothing goes on asking.
    assert (await say(plan))["reply"].strip() != "answer"
    assert plan.server.wire == [] and len(plan.server.renewals) == 1
    plan.server.renewal_reply = None
    await ready(plan)
    assert (await say(plan))["reply"].strip() == "answer"
    assert "ended" not in (await plan.app.get(PLAN)).json()


async def test_an_access_token_the_provider_refuses_is_renewed_for_the_next_message(plan):
    await ready(plan)
    first = next(iter(plan.server.access))
    plan.server.access[first] = (OWNER, 0)              # refused before its hour is over
    refused = (await say(plan))["outcome"]["failure"]
    assert (refused["code"], refused["status"]) == ("auth", 401) and "renews the sign-in" in refused["action"]
    assert (await say(plan))["reply"].strip() == "answer"
    assert len(plan.server.renewals) == 1


async def test_messages_at_the_same_time_renew_once(plan):
    await ready(plan)
    plan.later.seconds = HOUR
    plan.server.renewal_gate = asyncio.Event(), asyncio.Event()

    async def release():
        await plan.server.renewal_gate[0].wait()
        await asyncio.sleep(0.3)                         # the others have met the renewal by now
        plan.server.renewal_gate[1].set()

    generation = connection.selected_chat_generation(MODEL)
    await asyncio.gather(release(), *(connection.renew_for_chat(MODEL, generation) for _ in range(4)))
    assert len(plan.server.renewals) == 1
    assert (await say(plan))["reply"].strip() == "answer" and len(plan.server.renewals) == 1


async def test_a_turn_stopped_in_the_middle_of_a_renewal_keeps_the_replacement(plan):
    await ready(plan)
    plan.later.seconds = HOUR
    plan.server.renewal_gate = asyncio.Event(), asyncio.Event()
    turn = asyncio.create_task(connection.renew_for_chat(MODEL, connection.selected_chat_generation(MODEL)))
    await asyncio.wait_for(plan.server.renewal_gate[0].wait(), 5)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    estop.engage("stopped in the middle")   # not even this may throw the replacement away
    try:
        plan.server.renewal_gate[1].set()
        await asyncio.wait_for(asyncio.gather(*connection._RENEWING), 5)
    finally:
        estop.disengage()
    assert plan.store.read()["tokens"]["refresh"] == "plan-refresh-2"
    assert (await say(plan))["reply"].strip() == "answer" and len(plan.server.renewals) == 1


async def test_a_renewal_that_a_crash_cut_off_is_done_again(plan):
    await ready(plan)
    with plan.store.transaction() as record:
        record["refreshing"] = {"id": "a-hub-that-died", "until": connection._now() + connection.RENEWAL_LEASE}
    plan.later.seconds = HOUR
    assert (await say(plan))["reply"].strip() == "answer" and len(plan.server.renewals) == 1


async def test_only_the_owners_own_message_to_a_cloud_agent_renews(plan):
    await ready(plan)
    plan.later.seconds = HOUR
    for agent in ("frigga", "howard", "ultron"):
        plan.orch.agents[agent] = Agent(agent, {}, plan.orch.llm_router)
        await say(plan, agent=agent)
    guest = await plan.app.post("/chat", json={"message": "Which label did we choose?"},
                                headers={"X-Admin-Token": "", "X-User-Token": "h366-guest"})
    assert guest.status_code == 200, guest.text
    assert plan.server.renewals == [] and plan.server.wire == []


async def test_a_kernel_that_refuses_the_grant_lets_no_sign_in_in_and_none_be_renewed(plan):
    from agents.core.kernel import binding

    asked = []

    def refusing(_orch):
        def decide(action):
            asked.append(action.kind)
            return SimpleNamespace(verdict=SimpleNamespace(value="deny"))
        return decide

    await ready(plan)
    plan.later.seconds = HOUR
    plan.monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    with plan.monkeypatch.context() as patch:
        patch.setattr(binding, "make_action_kernel", refusing)
        assert (await failure(plan, None))["code"] == "not_sent"
        assert plan.server.renewals == [] and plan.store.read()["tokens"]["refresh"] == "plan-refresh-1"
        refused = await plan.app.post(f"{PLAN}/connect", json={})
        assert (refused.status_code, refused.json()) == (403, {"error": "kernel_denied"})
        with pytest.raises(connection.ConnectionError, match="kernel_denied"):
            await connection.complete("state", "binding", code="late", client_id=CLIENT)
    assert set(asked) == {"permission.grant"}
    # The real kernel lets the owner's own decision through.
    assert (await say(plan))["reply"].strip() == "answer"
    assert (await sign_in(plan)).status_code == 303


async def test_an_access_token_of_another_registration_is_not_taken(plan):
    honest = plan.server.tokens

    def foreign(account):
        reply = honest(account)
        head, _body, tail = reply["access_token"].split(".")
        reply["access_token"] = f"{head}.{b64(json.dumps({'client_id': 'oaiapp_other'}).encode())}.{tail}"
        return reply

    plan.monkeypatch.setattr(plan.server, "tokens", foreign)
    assert (await sign_in(plan)).status_code == 403
    assert (await plan.app.get(PLAN)).json() == {"connected": False}


async def test_the_first_steps_name_the_plan_that_works_and_the_one_that_does_not(plan):
    answer = (await plan.app.get("/api/onboarding/command-center")).text
    assert "sign in with a ChatGPT Plus or Pro plan" in answer
    assert "Anthropic does not let other apps use a Claude plan" in answer
