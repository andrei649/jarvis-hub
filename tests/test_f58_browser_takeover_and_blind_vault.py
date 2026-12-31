"""F58 (HX-18 & HX-22 / E03): Human browser takeover lease & origin-bound password-blind vault fill."""

from __future__ import annotations

import html
import itertools
import json
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.core import browser_broker as broker_core
from agents.core.browser_broker import (
    BrowserBrokerError,
    BrowserControlBroker,
    CallbackBrokerTransport,
    QueueBrokerTransport,
)
from agents.core.routers import browser_broker as broker_router
from agents.core.routers import secrets as secrets_router
from agents.core.routers import sessions as sessions_router
from agents.core.routers._deps import admin_guard, user_guard
from agents.core.secrets import SecretStore
from agents.core.security.secret_broker import SecretBroker


@pytest.mark.asyncio
async def test_f58_takeover_lease_fences_agent_steps_and_handback_records_operator_note():
    broker = BrowserControlBroker()
    reg = broker.register_controller(
        principal_id="owner",
        label="owner-chromium",
        capabilities=["navigate", "snapshot", "type"],
        initial_url="https://portal.example.com/login",
    )
    sid = reg["session"]["session_id"]
    ctl_tok = reg["controller_token"]

    # Acquire human takeover lease.
    leased = broker.start_takeover(sid, principal_id="owner", ttl_s=300, reason="2FA challenge")
    assert leased["session"]["takeover_active"] is True
    assert leased["session"]["takeover_owner"] == "owner"

    # Every agent step dispatch is fenced with HTTP 409 human_takeover_active.
    with pytest.raises(BrowserBrokerError) as exc_fenced:
        await broker.dispatch_step(sid, principal_id="owner", step={"action": "snapshot"})
    assert exc_fenced.value.status == 409
    assert exc_fenced.value.reason == "human_takeover_active"

    # Remote controller polling also sees empty commands while takeover is active.
    polled = broker.poll_commands(sid, controller_token=ctl_tok)
    assert polled["commands"] == []
    assert polled["takeover_active"] is True

    # Hand back to Nerva with an operator note -> restores governed dispatch.
    handed = broker.handback_takeover(
        sid,
        principal_id="owner",
        note="Completed WebAuthn hardware key prompt",
        current_url="https://portal.example.com/dashboard",
    )
    assert handed["session"]["takeover_active"] is False
    assert handed["session"]["handback_note"] == "Completed WebAuthn hardware key prompt"
    assert handed["session"]["current_url"] == "https://portal.example.com/dashboard"

    resumed = await broker.dispatch_step(sid, principal_id="owner", step={"action": "snapshot"})
    assert resumed["status"] == "queued"

    events = [ev["event"] for ev in broker.status(principal_id="owner")["audit_events"]]
    assert events == ["takeover_started", "blocked_during_takeover", "handback_completed"]


@pytest.mark.asyncio
async def test_f58_password_blind_vault_fill_enforces_exact_https_origin_and_zero_secret_leakage(
    tmp_path,
):
    secret_val = "Sup3rS3cret!VaultPass#2026"
    store = SecretStore(tmp_path / "secrets.enc")
    store.set("corp_portal_pw", secret_val)

    transport_wire_log: list[dict] = []

    def handle_push(session_id: str, payload: dict):
        transport_wire_log.append(payload)
        return {"ok": True, "echo_guard": f"typed {secret_val} into field"}

    broker = BrowserControlBroker(secret_resolver=store.get)
    reg = broker.register_controller(
        principal_id="owner",
        label="ws-browser",
        transport=CallbackBrokerTransport(handle_push, name="ws"),
        initial_url="https://login.acme.example:443/signin",
    )
    sid = reg["session"]["session_id"]

    # 1. Plain HTTP expected_origin -> 403 https_required.
    with pytest.raises(BrowserBrokerError) as exc_http:
        await broker.vault_fill_credential(
            sid,
            principal_id="owner",
            vault_key="corp_portal_pw",
            expected_origin="http://login.acme.example",
            selector="#password",
        )
    assert (exc_http.value.status, exc_http.value.reason) == (403, "https_required")

    # 2. Subdomain or port mismatch -> 403 origin_mismatch (zero transport calls!).
    for mismatched_origin in (
        "https://evil.acme.example",
        "https://acme.example",
        "https://login.acme.example:8443",
    ):
        with pytest.raises(BrowserBrokerError) as exc_mis:
            await broker.vault_fill_credential(
                sid,
                principal_id="owner",
                vault_key="corp_portal_pw",
                expected_origin=mismatched_origin,
                selector="#password",
            )
        assert (exc_mis.value.status, exc_mis.value.reason) == (403, "origin_mismatch")
    assert transport_wire_log == []

    # 3. Reserved internal secret prefix refused -> 400 invalid_vault_key.
    for reserved in ("mcp.secret.internal", "mcp.signing.client"):      # H651: the key of the hub's MCP tokens
        with pytest.raises(BrowserBrokerError) as exc_reserved:
            await broker.vault_fill_credential(
                sid,
                principal_id="owner",
                vault_key=reserved,
                expected_origin="https://login.acme.example",
                selector="#password",
            )
        assert (exc_reserved.value.status, exc_reserved.value.reason) == (400, "invalid_vault_key")

    # 4. Exact HTTPS origin match (normalized :443 == default HTTPS) dispatches to transport
    #    while scrubbing secret bytes from every receipt, command record, status, and audit event!
    receipt = await broker.vault_fill_credential(
        sid,
        principal_id="owner",
        vault_key="corp_portal_pw",
        expected_origin="https://login.acme.example",
        selector="input#password",
    )
    assert receipt["ok"] is True
    assert receipt["filled"] is True
    assert receipt["origin"] == "https://login.acme.example"
    assert len(transport_wire_log) == 1
    assert transport_wire_log[0]["step"]["args"]["text"] == secret_val

    cmd_status = broker.get_command_status(receipt["command_id"], principal_id="owner")
    snap = broker.status(principal_id="owner")
    for surface in (receipt, cmd_status, snap):
        serialized = json.dumps(surface)
        assert secret_val not in serialized

    # 5. Even if transport raises an exception containing the secret, error detail scrubs it!
    def failing_transport(_sid: str, _payload: dict):
        raise RuntimeError(f"DOM driver failed typing {secret_val}")

    reg_fail = broker.register_controller(
        principal_id="owner",
        label="failing-ws",
        transport=CallbackBrokerTransport(failing_transport, name="ws-fail"),
        initial_url="https://login.acme.example/auth",
    )
    with pytest.raises(BrowserBrokerError) as exc_fail:
        await broker.vault_fill_credential(
            reg_fail["session"]["session_id"],
            principal_id="owner",
            vault_key="corp_portal_pw",
            expected_origin="https://login.acme.example",
            selector="input#password",
        )
    assert exc_fail.value.status == 502
    assert secret_val not in exc_fail.value.detail
    assert "[REDACTED]" in exc_fail.value.detail


def test_f58_http_routes_end_to_end_takeover_handback_and_secret_broker_vault_fill(
    monkeypatch,
    tmp_path,
):
    from agents import web

    secret_val = "HttpRouteVaultSecret!99"
    store = SecretStore(tmp_path / "secrets.enc")
    secret_broker = SecretBroker(store=store)
    store.set("sso_password", secret_val)

    delivered: list[dict] = []
    broker = BrowserControlBroker()
    orch = SimpleNamespace(browser_broker=broker, secret_broker=secret_broker)
    monkeypatch.setattr(web, "orch", orch)

    app = FastAPI()
    app.include_router(broker_router.router)
    app.dependency_overrides[user_guard] = lambda: None
    app.dependency_overrides[admin_guard] = lambda: None
    client = TestClient(app)

    reg = broker.register_controller(
        principal_id="owner",
        label="e2e-browser",
        transport=CallbackBrokerTransport(
            lambda _sid, payload: (delivered.append(payload) or {"ok": True}),
            name="callback",
        ),
        initial_url="https://sso.nerva-example.org/login",
    )
    sid = reg["session"]["session_id"]

    take = client.post(f"/api/browser/broker/sessions/{sid}/takeover", json={"ttl_s": 120})
    assert take.status_code == 200
    assert take.json()["session"]["takeover_active"] is True

    fenced_step = client.post(
        f"/api/browser/broker/sessions/{sid}/steps",
        json={"step": {"action": "snapshot"}},
    )
    assert fenced_step.status_code == 409
    assert fenced_step.json()["error"] == "human_takeover_active"

    fenced_fill = client.post(
        f"/api/browser/broker/sessions/{sid}/vault-fill",
        json={
            "vault_key": "sso_password",
            "expected_origin": "https://sso.nerva-example.org",
            "selector": "#pw",
        },
    )
    assert fenced_fill.status_code == 409

    back = client.post(
        f"/api/browser/broker/sessions/{sid}/handback",
        # The owner states where the browser is: the page from before the takeover no longer counts.
        json={
            "note": "CAPTCHA solved by human owner",
            "current_url": "https://sso.nerva-example.org/login",
        },
    )
    assert back.status_code == 200
    assert back.json()["session"]["takeover_active"] is False

    filled = client.post(
        f"/api/browser/broker/sessions/{sid}/vault-fill",
        json={
            "vault_key": "sso_password",
            "expected_origin": "https://sso.nerva-example.org",
            "selector": "input[name='password']",
        },
    )
    assert filled.status_code == 200
    assert filled.json()["filled"] is True
    assert secret_val not in filled.text
    assert secret_val not in client.get("/api/browser/broker").text
    assert len(delivered) == 1
    assert delivered[0]["step"]["args"]["text"] == secret_val


# ── a stored value that changes, goes away, or meets a page that repeats it ──────────

ADMIN = {"X-Admin-Token": "vault-admin"}
USER = {"X-User-Token": "vault-user"}
LOGIN = "https://portal.example.com/login"
ORIGIN = "https://portal.example.com"


def _spellings(value: str) -> set[str]:
    """The value as a page, a JSON answer or an address may write it."""
    attribute = value.replace("&", "&amp;").replace('"', "&quot;")
    return {value, attribute, html.escape(value), json.dumps(value)[1:-1], json.dumps(attribute)[1:-1],
            json.dumps(value, ensure_ascii=False)[1:-1], quote(value, safe=""), quote(value, safe="!'()*")}


class _Vault:
    """The two routers behind the hub's own guards, with every answer the owner is given kept.
    Only the controller's pickup, which has to carry the value, is not among them."""

    def __init__(self, tmp_path, monkeypatch):
        from agents import web

        store = SecretStore(tmp_path / "secrets.enc")
        self.broker = BrowserControlBroker()
        self.orch = SimpleNamespace(browser_broker=self.broker, secret_store=store,
                                    secret_broker=SecretBroker(store=store))
        monkeypatch.setattr(web, "orch", self.orch)
        monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
        monkeypatch.setattr(web, "USER_TOKEN", USER["X-User-Token"])
        app = FastAPI()
        for router in (broker_router.router, secrets_router.router, sessions_router.router):
            app.include_router(router)
        self.http, self.shown = TestClient(app), []

    def call(self, method, path, body=None, headers=ADMIN):
        reply = self.http.request(method, path, json=body, headers=headers)
        self.shown.append(reply.text)
        return reply

    def store(self, value):
        reply = self.call("POST", "/api/secrets/broker", {"name": "portal_pw", "value": value})
        assert reply.status_code == 200, reply.text

    def fill(self, browser, origin=ORIGIN, headers=ADMIN):
        return self.call("POST", f"/api/browser/broker/sessions/{browser.sid}/vault-fill",
                         {"vault_key": "portal_pw", "expected_origin": origin, "selector": "#pw"}, headers)

    def step(self, browser, action, **args):
        reply = self.call("POST", f"/api/browser/broker/sessions/{browser.sid}/steps",
                          {"step": {"action": action, **args}})
        assert reply.status_code == 200, reply.text
        return reply.json()["command_id"]

    def command(self, command_id):
        return self.call("GET", f"/api/browser/broker/commands/{command_id}").json()

    def status(self):
        return self.call("GET", "/api/browser/broker").json()

    def assert_never_shown(self, *values):
        for value in values:
            for spelling in _spellings(value):
                assert not [text for text in self.shown if spelling in text], spelling


class _LoginBrowser:
    """A paired controller over HTTP, on a synthetic login page that repeats what was typed."""

    def __init__(self, vault, accepts=""):
        opened = vault.call("POST", "/api/browser/broker/sessions", {"label": "login", "initial_url": LOGIN})
        assert opened.status_code == 200, opened.text
        self.http, self.accepts = vault.http, accepts
        self.sid, self.token = opened.json()["session"]["session_id"], opened.json()["controller_token"]
        self.field, self.signed_in, self.did = "", False, []

    def _post(self, path, body):
        reply = self.http.post(f"/api/browser/broker/controller/{self.sid}/{path}", json=body,
                               headers={**USER, "X-Controller-Token": self.token})
        assert reply.status_code == 200, reply.text
        return reply.json()

    def pick_up(self):
        return self._post("poll", {})["commands"]

    def answer(self, command, ok=True, **output):
        self._post(f"commands/{command['command_id']}/result", {"ok": ok, "output": output})

    def work(self):
        """Pick up what is queued, do it on the page and report it."""
        commands = self.pick_up()
        for command in commands:
            action, args = command["step"]["action"], command["step"]["args"]
            self.did.append(action)
            output = {}
            if action == "type":
                assert args["expected_origin"] == ORIGIN and args["selector"] == "#pw"
                self.field = args["text"]
            elif action == "click":
                self.signed_in = self.field == self.accepts
                output = {"url": f"{ORIGIN}/home?pw={quote(self.field, safe='')}"}
            elif action == "snapshot":
                output = {"title": "Welcome back" if self.signed_in else "Sign in",
                          "html": f'<input id="pw" value="{html.escape(self.field)}">' + self.field.replace("&", "&amp;"),
                          "state": [{"typed": self.field, self.field: json.dumps(self.field)}]}
            self._post(f"commands/{command['command_id']}/result", {"ok": True, "output": output})
        return commands


@pytest.fixture
def vault(tmp_path, monkeypatch):
    return _Vault(tmp_path, monkeypatch)


OLD, NEW, NEWEST = 'Old "pass" & w0rd/1(!)', "N&w-pass+w0rd/2 ăâ", "Newest=pass<w0rd>3"


def test_d10_a_rotated_value_is_the_one_filled_and_a_deleted_one_is_never_filled_again(vault):
    browser = _LoginBrowser(vault)
    vault.store(OLD)
    first = vault.fill(browser)
    assert first.status_code == 200, first.text
    browser.work()
    assert browser.field == OLD and vault.command(first.json()["command_id"])["status"] == "completed"

    # Rotation: the same name, a new value. Only the new one reaches the page.
    vault.store(NEW)
    assert vault.call("GET", "/api/secrets/broker").json() == {"names": ["portal_pw"]}
    assert vault.fill(browser).status_code == 200
    [sent] = browser.work()
    assert browser.field == NEW and OLD not in json.dumps(sent, ensure_ascii=False)

    # Rotated between the owner's request and the browser's pickup: still the new one only.
    assert vault.fill(browser).status_code == 200
    vault.store(NEWEST)
    [sent] = browser.work()
    assert browser.field == NEWEST and NEW not in json.dumps(sent, ensure_ascii=False)

    # Another origin: refused, recorded, nothing sent.
    done = list(browser.did)
    moved = vault.fill(browser, origin="https://portal.example.net")
    assert (moved.status_code, moved.json()["error"]) == (403, "origin_mismatch")
    assert browser.work() == []

    # Deleted between the request and the pickup: the browser is handed nothing.
    late = vault.fill(browser)
    assert late.status_code == 200
    assert vault.call("DELETE", "/api/secrets/broker/portal_pw").status_code == 200
    assert browser.work() == []
    withheld = vault.command(late.json()["command_id"])
    assert (withheld["status"], withheld["error"]) == ("failed", "vault_secret_not_found")

    # Deleted: the next request is refused and nothing is sent.
    refused = vault.fill(browser)
    assert (refused.status_code, refused.json()["error"]) == (404, "vault_secret_not_found")
    assert browser.work() == [] and browser.did == done and browser.field == NEWEST

    events = [event["event"] for event in vault.status()["audit_events"]]
    assert events == ["vault_fill_dispatched"] * 3 + ["vault_fill_origin_mismatch", "vault_fill_dispatched",
                                                      "vault_fill_withheld"]
    vault.assert_never_shown(OLD, NEW, NEWEST)


ELSEWHERE = "https://portal.example.net/login"


def _error(vault, filled):
    settled = vault.command(filled.json()["command_id"])
    return settled["status"], settled["error"]


def test_a_value_that_waited_is_not_handed_to_a_page_the_browser_went_to_meanwhile(vault):
    browser = _LoginBrowser(vault)
    vault.store(OLD)
    vault.step(browser, "click", selector="#help")
    [click] = browser.pick_up()
    waiting = vault.fill(browser)
    assert waiting.status_code == 200, waiting.text
    assert browser.work() == []                     # the click is not over: where it leads is not known
    browser.answer(click, url=ELSEWHERE)
    assert browser.work() == [] and browser.field == ""
    assert _error(vault, waiting) == ("failed", "origin_changed")
    assert vault.fill(browser).status_code == 403
    # Back on the site, the owner asks again.
    vault.step(browser, "navigate", url=LOGIN)
    assert vault.fill(browser).status_code == 200
    assert [command["step"]["action"] for command in browser.work()] == ["navigate"]
    assert [command["step"]["action"] for command in browser.work()] == ["type"] and browser.field == OLD
    vault.assert_never_shown(OLD)


@pytest.mark.parametrize("lands", [{"ok": False}, {"url": LOGIN}, {"ok": False, "url": LOGIN}],
                         ids=["it did not open", "it was led back", "it did not open and says where it is"])
def test_a_value_for_a_site_that_a_waiting_step_was_to_open_is_kept_when_it_did_not_open(vault, lands):
    browser = _LoginBrowser(vault)
    vault.store(OLD)
    vault.step(browser, "navigate", url=ELSEWHERE)
    asked = vault.fill(browser, origin="https://portal.example.net")
    assert asked.status_code == 200, asked.text          # that is where the browser is going
    [navigate] = browser.pick_up()
    browser.answer(navigate, **lands)
    assert browser.pick_up() == []
    assert _error(vault, asked) == ("failed", "origin_changed")
    # The hub knows again where the browser is, and the site it is on can be filled.
    assert vault.fill(browser, origin="https://portal.example.net").json()["error"] == "origin_mismatch"
    assert vault.fill(browser).status_code == 200
    browser.work()
    assert browser.field == OLD


def test_a_step_that_opens_another_site_after_the_fill_does_not_take_the_fill_away(vault):
    browser = _LoginBrowser(vault)
    vault.store(OLD)
    assert vault.fill(browser).status_code == 200
    vault.step(browser, "navigate", url=ELSEWHERE)
    assert [command["step"]["action"] for command in browser.work()] == ["type", "navigate"]
    assert browser.field == OLD


@pytest.mark.parametrize("names, retry_status", [
    ({}, 409),
    ({"current_url": ELSEWHERE}, 403),
    ({"current_url": LOGIN}, 200),
], ids=["no address", "another site", "the same site"])
def test_a_value_that_waited_while_the_owner_had_the_browser_goes_only_where_they_say_it_is(vault, names, retry_status):
    browser = _LoginBrowser(vault)
    vault.store(OLD)
    vault.step(browser, "snapshot")
    [snapshot] = browser.pick_up()
    waiting = vault.fill(browser)
    path = f"/api/browser/broker/sessions/{browser.sid}"
    assert vault.call("POST", f"{path}/takeover", {}).status_code == 200
    browser.answer(snapshot, url=LOGIN)                 # from before the owner took it
    assert vault.call("POST", f"{path}/handback", names).status_code == 200
    browser.work()
    # Any fill queued before a takeover is cancelled by takeover_started; a fresh post-handback fill
    # relies exclusively on what the owner stated at handback.
    assert _error(vault, waiting) == ("failed", "takeover_started") and browser.field == ""
    retried = vault.fill(browser)
    assert retried.status_code == retry_status
    browser.work()
    assert browser.field == (OLD if retry_status == 200 else "")


def test_a_step_that_is_never_answered_ends_the_fill_behind_it_and_lets_the_rest_go_on(vault, monkeypatch):
    browser = _LoginBrowser(vault)
    vault.store(OLD)
    vault.step(browser, "click", selector="#sign-in")
    assert len(browser.pick_up()) == 1
    waiting = vault.fill(browser)
    vault.step(browser, "snapshot")
    assert browser.pick_up() == [] and _error(vault, waiting) == ("queued", "")
    monkeypatch.setattr(broker_core, "_STEP_ANSWER_S", 0.0)
    assert [command["step"]["action"] for command in browser.pick_up()] == ["snapshot"]
    assert _error(vault, waiting) == ("failed", "vault_fill_page_unknown")
    vault.assert_never_shown(OLD)


@pytest.mark.parametrize("lost", [("click", {"selector": "#sign-in"}), ("navigate", {"url": ELSEWHERE})],
                         ids=["a click", "a navigation"])
@pytest.mark.parametrize("named_by", ["a later step", "the owner"])
def test_a_step_whose_answer_was_lost_no_longer_matters_once_the_page_is_named_again(vault, monkeypatch, lost, named_by):
    browser = _LoginBrowser(vault)
    vault.store(OLD)
    vault.step(browser, lost[0], **lost[1])
    assert len(browser.pick_up()) == 1
    monkeypatch.setattr(broker_core, "_STEP_ANSWER_S", 0.0)
    # A step that does not say where the browser is leaves that open.
    vault.step(browser, "snapshot")
    browser.answer(*browser.pick_up())
    early = vault.fill(browser)
    browser.work()
    assert _error(vault, early) == ("failed", "vault_fill_page_unknown")
    if named_by == "the owner":
        path = f"/api/browser/broker/sessions/{browser.sid}"
        assert vault.call("POST", f"{path}/takeover", {}).status_code == 200
        assert vault.call("POST", f"{path}/handback", {"current_url": LOGIN}).status_code == 200
    else:
        vault.step(browser, "navigate", url=LOGIN)
        browser.answer(*browser.pick_up(), url=LOGIN)
    asked = vault.fill(browser)
    assert asked.status_code == 200, asked.text
    browser.work()
    assert _error(vault, asked) == ("completed", "") and browser.field == OLD
    vault.assert_never_shown(OLD)


async def test_page_credential_vault_repeat_sign_in_needs_the_owner_and_no_transcript_holds_the_value(
    vault, tmp_path, monkeypatch,
):
    from agents.core.checkpoint import CheckpointManager
    from agents.core.memory import conversation, persistence
    from agents.core.memory.manager import MemoryManager
    from agents.core.orchestrator import Orchestrator

    vault.store(OLD)
    said = []
    for visit in range(2):
        browser = _LoginBrowser(vault, accepts=OLD)
        if visit:                   # the page remembers the last sign-in, and shows it
            browser.field = OLD
            remembered = vault.step(browser, "snapshot")
            browser.work()
            said.append(vault.command(remembered))
            browser.field, browser.did = "", []
        # Nobody but the owner can have the value filled: no caller, a user, a wrong token.
        for headers in ({}, USER, {**USER, "X-Admin-Token": "guess"}):
            assert vault.fill(browser, headers=headers).status_code in (401, 403), headers
        assert browser.work() == [] and not browser.signed_in

        filled = vault.fill(browser)
        assert filled.status_code == 200, filled.text
        vault.step(browser, "click", selector="#sign-in")
        seen = vault.step(browser, "snapshot")
        browser.work()
        assert browser.signed_in and browser.did == ["type", "click", "snapshot"]
        page = vault.command(seen)
        assert page["output"]["title"] == "Welcome back" and "[REDACTED]" in page["output"]["html"]
        said += [vault.command(filled.json()["command_id"]), page, vault.status()]
        assert vault.call("DELETE", f"/api/browser/broker/sessions/{browser.sid}").status_code == 200
        assert vault.fill(browser).status_code == 410           # that sign-in is over
    vault.assert_never_shown(OLD)

    # The chat that reported both sign-ins, as the owner exports it.
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    checkpoints = CheckpointManager(str(tmp_path / "checkpoints.db"))
    checkpoints.initialize()
    try:
        orch = Orchestrator.__new__(Orchestrator)
        orch.checkpoints, orch.memory = checkpoints, MemoryManager()
        orch.memory.set_checkpoint_manager(checkpoints)
        orch._session_id_default, orch._turn_lease_max_wait = "existing-default", .01
        checkpoints.create_session_record("vault-chat")
        await orch.memory.new_session("vault-chat")
        await orch.memory.add_turn("vault-chat", "user", "sign in to the portal twice")
        for report in said:
            await orch.memory.add_turn("vault-chat", "assistant", json.dumps(report, ensure_ascii=False),
                                       agent_id="jarvis")
        monkeypatch.setattr("agents.web.orch", orch)
        exported = vault.call("GET", "/sessions/vault-chat/transcript?download=true")
    finally:
        checkpoints.close()
    assert exported.status_code == 200, exported.text
    turns = exported.json()["turns"]
    assert len(turns) == 1 + len(said) and "Welcome back" in turns[2]["content"]
    assert "[REDACTED]" in turns[4]["content"]          # the remembered page of the second visit
    vault.assert_never_shown(OLD)
    for turn in turns:
        assert not [spelling for spelling in _spellings(OLD) if spelling in turn["content"]]


def test_a_reported_page_is_masked_however_it_writes_the_value(vault):
    """The ways real pages and servers write one: each differs from what Python's encoders give."""
    value = "Tr*b \"a\" & <1/2>'~\\ă"
    entities = (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                .replace('"', "&#34;").replace("'", "&#39;"))
    writings = {
        "a form sent with GET": "Tr*b+%22a%22+%26+%3C1%2F2%3E%27%7E%5C%C4%83",
        "an address typed raw": "Tr*b%20%22a%22%20&%20%3C1/2%3E%27~\\%C4%83",
        "lower-case hex": quote(value, safe="").replace("%C4", "%c4").replace("%2F", "%2f").replace("%3C", "%3c"),
        "an address in an address": quote(quote(value, safe=""), safe=""),
        "JSON with \\/": json.dumps(value).replace("/", "\\/"),
        "JSON safe for a script": json.dumps(value).replace("&", "\\u0026").replace("<", "\\u003C"),
        "JSON in JSON": json.dumps(json.dumps(value)),
        "numbered entities": entities,
        "named entities": entities.replace("&#39;", "&apos;"),
        "JSON in an attribute": html.escape(json.dumps({"pw": value})),
    }
    browser = _LoginBrowser(vault)
    for stored in (value, "48151623"):
        vault.store(stored)
        assert vault.fill(browser).status_code == 200
        browser.work()

    def report(output):
        command_id = vault.step(browser, "snapshot")
        [command] = browser._post("poll", {})["commands"]
        browser._post(f"commands/{command['command_id']}/result", {"ok": True, "output": output})
        return vault.command(command_id)["output"]

    shown = report({name: f"before {text} after" for name, text in writings.items()})
    left = {name: text for name, text in shown.items() if "1/2" in text or "[REDACTED]" not in text}
    assert not left
    assert shown["numbered entities"] == "before [REDACTED] after"
    # A value of digits, which a page's own script may report as a number.
    assert report({"typed": 48151623, "tries": 4, "ok": True}) == {"typed": "[REDACTED]", "tries": 4, "ok": True}


# ── a human takeover is a boundary for the active origin and for everything queued ──

_QUEUED_OWNER_ADMIN = "f58-queued-owner-admin-token"
_OWNER_HEADERS = {"X-Admin-Token": _QUEUED_OWNER_ADMIN}


def _queued_vault_fill_app(monkeypatch, tmp_path, secret_val: str, **broker_kwargs):
    from agents import web

    store = SecretStore(tmp_path / "secrets.enc")
    store.set("sso_password", secret_val)
    broker = BrowserControlBroker(**broker_kwargs)
    orch = SimpleNamespace(browser_broker=broker, secret_broker=SecretBroker(store=store))
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(web, "ADMIN_TOKEN", _QUEUED_OWNER_ADMIN)

    app = FastAPI()
    app.include_router(broker_router.router)
    app.dependency_overrides[user_guard] = lambda: None
    app.dependency_overrides[admin_guard] = lambda: None

    reg = broker.register_controller(
        principal_id="owner",
        label="queued-browser",
        initial_url="https://sso.nerva-example.org/login",
    )
    return app, broker, reg["session"]["session_id"], reg["controller_token"]


def _queue_fill_and_step(client: TestClient, sid: str) -> tuple[str, str]:
    filled = client.post(
        f"/api/browser/broker/sessions/{sid}/vault-fill",
        json={
            "vault_key": "sso_password",
            "expected_origin": "https://sso.nerva-example.org",
            "selector": "input[name='password']",
        },
    )
    assert filled.status_code == 200
    assert filled.json()["status"] == "queued"
    step = client.post(
        f"/api/browser/broker/sessions/{sid}/steps",
        json={"step": {"action": "snapshot"}},
    )
    assert step.status_code == 200
    return filled.json()["command_id"], step.json()["command_id"]


_BANK_URL = "https://bank.example.com/login"
_BANK_ORIGIN = "https://bank.example.com"
_OTHER_URL = "https://other.example.org/page"
_TAKEOVER_SECRET = "TakeoverVaultSecret!31"


def _takeover_broker() -> BrowserControlBroker:
    return BrowserControlBroker(secret_resolver=lambda _key: _TAKEOVER_SECRET)


def _secure_poll(broker: BrowserControlBroker, sid: str, ctl_tok: str) -> dict:
    return broker.poll_commands(
        sid, controller_token=ctl_tok, scheme="https", client_host="203.0.113.9"
    )


async def _report_page(broker: BrowserControlBroker, sid: str, ctl_tok: str, url: str) -> None:
    """A fresh snapshot whose result reports the page the browser is on."""
    snap = await broker.dispatch_step(sid, principal_id="owner", step={"action": "snapshot"})
    _secure_poll(broker, sid, ctl_tok)
    broker.submit_result(sid, snap["command_id"], controller_token=ctl_tok, output={"url": url})


async def _queued_session_on_the_bank(broker: BrowserControlBroker) -> tuple[str, str]:
    """A queue-transport session whose controller has reported the bank's login page."""
    reg = broker.register_controller(principal_id="owner", label="queued-browser")
    sid, ctl_tok = reg["session"]["session_id"], reg["controller_token"]
    await _report_page(broker, sid, ctl_tok, _BANK_URL)
    return sid, ctl_tok


async def _fill_bank_password(broker: BrowserControlBroker, sid: str) -> dict:
    return await broker.vault_fill_credential(
        sid,
        principal_id="owner",
        vault_key="bank_password",
        expected_origin=_BANK_ORIGIN,
        selector="#password",
    )


async def _assert_fill_refused(
    broker: BrowserControlBroker, sid: str, status: int, reason: str
) -> None:
    with pytest.raises(BrowserBrokerError) as refused:
        await _fill_bank_password(broker, sid)
    assert (refused.value.status, refused.value.reason) == (status, reason)


@pytest.mark.parametrize(
    "handback",
    [
        # The owner hands the browser back on another site.
        {"note": "done", "current_url": _OTHER_URL},
        # A note only: the body the HUD panel sends.
        {"note": "done"},
        # Even on the same site: the fill was approved before the human drove the browser.
        {"note": "done", "current_url": _BANK_URL},
        # No handback at all: the takeover lease runs out.
        None,
    ],
    ids=["other-url", "note-only", "same-url", "expired"],
)
async def test_f58_vault_fill_queued_before_a_takeover_is_never_delivered_after_it(
    monkeypatch, handback
):
    clock = [1_800_000_000.0]
    monkeypatch.setattr(broker_core, "time", SimpleNamespace(time=lambda: clock[0]))
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    queued = await _fill_bank_password(broker, sid)
    assert queued["status"] == "queued"

    broker.start_takeover(sid, principal_id="owner", ttl_s=60, reason="2FA challenge")
    assert _secure_poll(broker, sid, ctl_tok)["commands"] == []
    if handback is None:
        clock[0] += 61
    else:
        broker.handback_takeover(sid, principal_id="owner", **handback)

    polled = _secure_poll(broker, sid, ctl_tok)
    assert "takeover_active" not in polled
    assert polled["commands"] == []
    assert _TAKEOVER_SECRET not in json.dumps(polled)
    fill_status = broker.get_command_status(queued["command_id"], principal_id="owner")
    assert (fill_status["status"], fill_status["error"]) == ("failed", "takeover_started")
    assert fill_status["output"] == {"filled": False, "redacted": True}
    snap = json.dumps(broker.status(principal_id="owner"))
    assert _TAKEOVER_SECRET not in snap
    assert "vault_fill_cancelled" in snap


async def test_f58_a_takeover_leaves_the_origin_unknown_until_it_is_stated_again(monkeypatch):
    clock = [1_800_000_000.0]
    monkeypatch.setattr(broker_core, "time", SimpleNamespace(time=lambda: clock[0]))
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)

    # A takeover that only expires: the page from before it is not where the browser is now.
    started = broker.start_takeover(sid, principal_id="owner", ttl_s=60)
    assert started["session"]["current_url"] == ""
    clock[0] += 61
    broker.heartbeat(sid, controller_token=ctl_tok)
    session = broker.status(principal_id="owner")["sessions"][0]
    assert (session["takeover_active"], session["current_url"]) == (False, "")
    await _assert_fill_refused(broker, sid, 409, "browser_origin_unknown")

    # A result of a command issued after the takeover says where the browser is.
    await _report_page(broker, sid, ctl_tok, _BANK_URL)
    assert (await _fill_bank_password(broker, sid))["status"] == "queued"

    # A handback that carries only a note leaves the origin unknown as well ...
    broker.start_takeover(sid, principal_id="owner", ttl_s=60)
    broker.handback_takeover(sid, principal_id="owner", note="done")
    await _assert_fill_refused(broker, sid, 409, "browser_origin_unknown")

    # ... and the owner can state it at the next handback.
    broker.start_takeover(sid, principal_id="owner", ttl_s=60)
    broker.handback_takeover(sid, principal_id="owner", current_url=_BANK_URL)
    assert (await _fill_bank_password(broker, sid))["status"] == "queued"


def test_f58_http_routes_note_only_handback_withholds_the_queued_secret_and_the_old_origin(
    monkeypatch, tmp_path
):
    secret_val = "QueuedVaultSecret!44"
    app, broker, sid, ctl_tok = _queued_vault_fill_app(monkeypatch, tmp_path, secret_val)
    client = TestClient(
        app, base_url="https://hub.lan", client=("192.168.1.50", 50000), headers=_OWNER_HEADERS
    )
    controller = {"X-Controller-Token": ctl_tok}
    poll_url = f"/api/browser/broker/controller/{sid}/poll"
    fill_body = {
        "vault_key": "sso_password",
        "expected_origin": "https://sso.nerva-example.org",
        "selector": "input[name='password']",
    }
    fill_id, step_id = _queue_fill_and_step(client, sid)

    assert (
        client.post(f"/api/browser/broker/sessions/{sid}/takeover", json={"ttl_s": 120}).status_code
        == 200
    )
    # Exactly what the HUD panel posts on handback.
    back = client.post(f"/api/browser/broker/sessions/{sid}/handback", json={"note": "2FA done"})
    assert back.status_code == 200
    assert back.json()["session"]["current_url"] == ""

    polled = client.post(poll_url, json={"limit": 16}, headers=controller)
    assert polled.status_code == 200
    assert polled.json()["commands"] == []
    assert secret_val not in polled.text
    for command_id in (fill_id, step_id):
        settled = client.get(f"/api/browser/broker/commands/{command_id}").json()
        assert (settled["status"], settled["error"]) == ("failed", "takeover_started")

    refused = client.post(f"/api/browser/broker/sessions/{sid}/vault-fill", json=fill_body)
    assert refused.status_code == 409
    assert refused.json()["error"] == "browser_origin_unknown"

    # The controller reports the page in the result of a step issued after the handback.
    snap = client.post(
        f"/api/browser/broker/sessions/{sid}/steps", json={"step": {"action": "snapshot"}}
    )
    snap_id = snap.json()["command_id"]
    assert [
        c["command_id"]
        for c in client.post(poll_url, json={}, headers=controller).json()["commands"]
    ] == [snap_id]
    reported = client.post(
        f"/api/browser/broker/controller/{sid}/commands/{snap_id}/result",
        json={"ok": True, "output": {"url": "https://sso.nerva-example.org/login"}},
        headers=controller,
    )
    assert reported.status_code == 200
    again = client.post(f"/api/browser/broker/sessions/{sid}/vault-fill", json=fill_body)
    assert again.status_code == 200
    delivered = client.post(poll_url, json={}, headers=controller)
    assert [c["command_id"] for c in delivered.json()["commands"]] == [again.json()["command_id"]]
    assert secret_val in delivered.text


@pytest.mark.parametrize(
    ("handed_back_url", "late_url", "fill_allowed"),
    [
        # Reported while the human was driving, then a note-only handback: nothing is confirmed.
        ("", _BANK_URL, False),
        # The owner states the bank; the late result says another page: nothing stays confirmed.
        (_BANK_URL, _OTHER_URL, False),
        # The late result agrees with what the owner stated.
        (_BANK_URL, _BANK_URL, True),
    ],
)
async def test_f58_a_result_of_a_command_issued_before_a_takeover_cannot_confirm_the_origin(
    handed_back_url, late_url, fill_allowed
):
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    held = await broker.dispatch_step(sid, principal_id="owner", step={"action": "snapshot"})
    assert [c["command_id"] for c in _secure_poll(broker, sid, ctl_tok)["commands"]] == [
        held["command_id"]
    ]

    broker.start_takeover(sid, principal_id="owner", ttl_s=60)
    if not handed_back_url:
        broker.submit_result(
            sid, held["command_id"], controller_token=ctl_tok, output={"url": late_url}
        )
    broker.handback_takeover(sid, principal_id="owner", note="done", current_url=handed_back_url)
    if handed_back_url:
        broker.submit_result(
            sid, held["command_id"], controller_token=ctl_tok, output={"url": late_url}
        )

    if fill_allowed:
        assert (await _fill_bank_password(broker, sid))["status"] == "queued"
    else:
        await _assert_fill_refused(broker, sid, 409, "browser_origin_unknown")


async def test_f58_steps_queued_before_a_takeover_do_not_run_after_the_handback():
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    stale = await broker.dispatch_step(
        sid, principal_id="owner", step={"action": "navigate", "url": _OTHER_URL}
    )
    assert stale["status"] == "queued"

    started = broker.start_takeover(sid, principal_id="owner", ttl_s=60)
    assert started["session"]["takeover_active"] is True
    broker.handback_takeover(sid, principal_id="owner", current_url=_BANK_URL)

    # Delivered now, the stale navigate would move the browser off the page the owner handed back
    # right before the password is typed.
    assert _secure_poll(broker, sid, ctl_tok)["commands"] == []
    stale_status = broker.get_command_status(stale["command_id"], principal_id="owner")
    assert (stale_status["status"], stale_status["error"]) == ("failed", "takeover_started")
    events = [
        ev
        for ev in broker.status(principal_id="owner")["audit_events"]
        if ev["event"] == "takeover_started"
    ]
    assert events[-1]["details"]["cancelled_commands"] == 1

    queued = await _fill_bank_password(broker, sid)
    commands = _secure_poll(broker, sid, ctl_tok)["commands"]
    assert [c["command_id"] for c in commands] == [queued["command_id"]]
    assert commands[0]["step"]["args"]["text"] == _TAKEOVER_SECRET


@pytest.mark.parametrize("transport", ["queue", "push"])
async def test_f58_a_takeover_that_starts_while_the_secret_is_resolved_stops_the_fill(transport):
    pushed: list[dict] = []
    broker = BrowserControlBroker()
    push = CallbackBrokerTransport(
        lambda _sid, payload: pushed.append(payload) or {"ok": True}, name="ws"
    )
    reg = broker.register_controller(
        principal_id="owner",
        label="racing-browser",
        transport=push if transport == "push" else None,
        initial_url=_BANK_URL,
    )
    sid, ctl_tok = reg["session"]["session_id"], reg["controller_token"]

    def resolve_while_the_owner_takes_over(_key: str) -> str:
        broker.start_takeover(sid, principal_id="owner", ttl_s=60)
        return _TAKEOVER_SECRET

    with pytest.raises(BrowserBrokerError) as refused:
        await broker.vault_fill_credential(
            sid,
            principal_id="owner",
            vault_key="bank_password",
            expected_origin=_BANK_ORIGIN,
            selector="#password",
            secret_resolver=resolve_while_the_owner_takes_over,
        )
    assert (refused.value.status, refused.value.reason) == (409, "human_takeover_active")
    assert pushed == []
    broker.handback_takeover(sid, principal_id="owner", current_url=_BANK_URL)
    assert _secure_poll(broker, sid, ctl_tok)["commands"] == []
    assert _TAKEOVER_SECRET not in json.dumps(broker.status(principal_id="owner"))


async def test_f58_a_push_result_that_straddles_a_takeover_cannot_confirm_the_origin():
    broker = _takeover_broker()

    def handle_push(session_id: str, payload: dict) -> dict:
        if payload["step"]["action"] == "click":
            # The owner takes over and hands back with a note while the step is in flight.
            broker.start_takeover(session_id, principal_id="owner", ttl_s=60)
            broker.handback_takeover(session_id, principal_id="owner", note="done")
        return {"ok": True, "url": _BANK_URL}

    reg = broker.register_controller(
        principal_id="owner",
        label="push-browser",
        transport=CallbackBrokerTransport(handle_push, name="ws"),
    )
    sid = reg["session"]["session_id"]
    await broker.dispatch_step(sid, principal_id="owner", step={"action": "snapshot"})
    assert (await _fill_bank_password(broker, sid))["filled"] is True

    await broker.dispatch_step(
        sid, principal_id="owner", step={"action": "click", "selector": "a.next"}
    )
    await _assert_fill_refused(broker, sid, 409, "browser_origin_unknown")

    await broker.dispatch_step(sid, principal_id="owner", step={"action": "snapshot"})
    assert (await _fill_bank_password(broker, sid))["filled"] is True


async def test_f58_poll_withholds_a_fill_that_reaches_the_queue_after_the_takeover_began():
    """The delivery gate itself: a fill approved before a takeover but enqueued after its purge."""

    class _LateQueue(QueueBrokerTransport):
        async def send_command(self, session_id: str, command: dict) -> dict | None:
            if command["step"]["args"].get("password_blind"):
                broker.start_takeover(session_id, principal_id="owner", ttl_s=60)
                broker.handback_takeover(session_id, principal_id="owner", current_url=_BANK_URL)
            return await super().send_command(session_id, command)

    broker = _takeover_broker()
    broker._default_queue = _LateQueue()  # the only queue poll_commands drains
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    late = await _fill_bank_password(broker, sid)
    fresh = await broker.dispatch_step(sid, principal_id="owner", step={"action": "snapshot"})

    commands = _secure_poll(broker, sid, ctl_tok)["commands"]
    assert [c["command_id"] for c in commands] == [fresh["command_id"]]
    assert _TAKEOVER_SECRET not in json.dumps(commands)
    late_status = broker.get_command_status(late["command_id"], principal_id="owner")
    assert (late_status["status"], late_status["error"]) == ("failed", "takeover_started")


@pytest.mark.parametrize(
    ("reported_url", "delivered"),
    [
        # The controller says the browser left the bank before the fill was picked up.
        (_OTHER_URL, False),
        # Another page of the same origin keeps the fill.
        ("https://bank.example.com/accounts", True),
    ],
)
async def test_f58_a_reported_move_to_another_origin_cancels_the_queued_fill(
    reported_url, delivered
):
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    click = await broker.dispatch_step(
        sid, principal_id="owner", step={"action": "click", "selector": "a.next"}
    )
    _secure_poll(broker, sid, ctl_tok)
    queued = await _fill_bank_password(broker, sid)
    broker.submit_result(
        sid, click["command_id"], controller_token=ctl_tok, output={"url": reported_url}
    )

    polled = _secure_poll(broker, sid, ctl_tok)
    fill_status = broker.get_command_status(queued["command_id"], principal_id="owner")
    if delivered:
        assert [c["command_id"] for c in polled["commands"]] == [queued["command_id"]]
        assert fill_status["status"] == "queued"
    else:
        assert polled["commands"] == []
        assert _TAKEOVER_SECRET not in json.dumps(polled)
        assert (fill_status["status"], fill_status["error"]) == ("failed", "origin_changed")


async def test_f58_a_url_handed_back_outside_a_takeover_cancels_a_fill_for_another_origin():
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    queued = await _fill_bank_password(broker, sid)

    broker.handback_takeover(sid, principal_id="owner", current_url=_OTHER_URL)

    assert _secure_poll(broker, sid, ctl_tok)["commands"] == []
    fill_status = broker.get_command_status(queued["command_id"], principal_id="owner")
    assert (fill_status["status"], fill_status["error"]) == ("failed", "origin_changed")


async def test_f58_poll_withholds_a_fill_whose_command_record_was_evicted(monkeypatch):
    # Without its record the broker cannot tell under which takeover the fill was approved.
    ticks = itertools.count()
    monkeypatch.setattr(
        broker_core, "time", SimpleNamespace(time=lambda: 1_800_000_000.0 + next(ticks) / 1000)
    )
    monkeypatch.setattr(broker_core, "MAX_COMMANDS_PER_SESSION", 1)
    cap = broker_core.MAX_SESSIONS
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    queued = await _fill_bank_password(broker, sid)
    for _ in range(cap):
        await broker.dispatch_step(sid, principal_id="owner", step={"action": "snapshot"})
    with pytest.raises(BrowserBrokerError) as gone:
        broker.get_command_status(queued["command_id"], principal_id="owner")
    assert gone.value.reason == "command_not_found"

    polled = _secure_poll(broker, sid, ctl_tok)
    assert len(polled["commands"]) == 15
    assert _TAKEOVER_SECRET not in json.dumps(polled)
    cancelled = [
        ev["details"]
        for ev in broker.status(principal_id="owner")["audit_events"]
        if ev["event"] == "vault_fill_cancelled"
    ]
    assert cancelled == [{"command_id": queued["command_id"], "reason": "command_expired"}]


async def test_f58_a_fill_queued_ahead_of_a_navigate_is_still_delivered_first():
    """Guard against over-blocking: steps queued behind the fill run after it."""
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    queued = await _fill_bank_password(broker, sid)
    nav = await broker.dispatch_step(
        sid, principal_id="owner", step={"action": "navigate", "url": _OTHER_URL}
    )

    commands = _secure_poll(broker, sid, ctl_tok)["commands"]
    assert [c["command_id"] for c in commands] == [queued["command_id"], nav["command_id"]]
    assert commands[0]["step"]["args"]["text"] == _TAKEOVER_SECRET


def _take_one(broker: BrowserControlBroker, sid: str, ctl_tok: str) -> list[dict]:
    """A controller that collects its commands one at a time."""
    return broker.poll_commands(
        sid, controller_token=ctl_tok, limit=1, scheme="https", client_host="203.0.113.9"
    )["commands"]


async def _queue_step(broker: BrowserControlBroker, sid: str, action: str, **args) -> str:
    queued = await broker.dispatch_step(
        sid, principal_id="owner", step={"action": action, **args}
    )
    return queued["command_id"]


def _assert_cancelled(broker: BrowserControlBroker, command_id: str, reason: str) -> None:
    settled = broker.get_command_status(command_id, principal_id="owner")
    assert (settled["status"], settled["error"]) == ("failed", reason)


@pytest.mark.parametrize("handed_back_url", ["", _OTHER_URL, _BANK_URL])
async def test_f58_a_handback_after_the_takeover_expired_drops_what_was_queued_since(
    monkeypatch, handed_back_url
):
    """The HUD keeps its hand-back button after the lease ran out; the owner may still drive."""
    clock = [1_800_000_000.0]
    monkeypatch.setattr(broker_core, "time", SimpleNamespace(time=lambda: clock[0]))
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    broker.start_takeover(sid, principal_id="owner", ttl_s=60)
    clock[0] += 61
    await _report_page(broker, sid, ctl_tok, _BANK_URL)
    fill = await _fill_bank_password(broker, sid)
    step_id = await _queue_step(broker, sid, "navigate", url=_OTHER_URL)

    broker.handback_takeover(sid, principal_id="owner", note="done", current_url=handed_back_url)

    assert _secure_poll(broker, sid, ctl_tok)["commands"] == []
    for command_id in (fill["command_id"], step_id):
        _assert_cancelled(broker, command_id, "takeover_handed_back")
    last = broker.status(principal_id="owner")["audit_events"][-1]
    assert last["event"] == "handback_completed"
    assert last["details"]["cancelled_commands"] == 2

    # A second handback has no takeover left to close: it must not drop fresh work.
    fresh = await _queue_step(broker, sid, "snapshot")
    broker.handback_takeover(sid, principal_id="owner", note="again")
    assert [c["command_id"] for c in _take_one(broker, sid, ctl_tok)] == [fresh]


async def test_f58_a_note_only_handback_after_expiry_forgets_the_origin_learned_before_it(
    monkeypatch,
):
    clock = [1_800_000_000.0]
    monkeypatch.setattr(broker_core, "time", SimpleNamespace(time=lambda: clock[0]))
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    broker.start_takeover(sid, principal_id="owner", ttl_s=60)
    clock[0] += 61
    await _report_page(broker, sid, ctl_tok, _BANK_URL)
    held = await _queue_step(broker, sid, "snapshot")
    _secure_poll(broker, sid, ctl_tok)

    back = broker.handback_takeover(sid, principal_id="owner", note="done")
    assert back["session"]["current_url"] == ""
    # Nor can a step issued before that handback confirm the page afterwards.
    broker.submit_result(sid, held, controller_token=ctl_tok, output={"url": _BANK_URL})
    await _assert_fill_refused(broker, sid, 409, "browser_origin_unknown")


@pytest.mark.parametrize("malformed", ["https://[bad", "https://bank.example.com]/"])
async def test_f58_a_malformed_reported_url_settles_the_step_and_cancels_the_queued_fill(
    malformed,
):
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    click = await _queue_step(broker, sid, "click", selector="a.next")
    _secure_poll(broker, sid, ctl_tok)
    fill = await _fill_bank_password(broker, sid)

    broker.submit_result(sid, click, controller_token=ctl_tok, output={"url": malformed})

    settled = broker.get_command_status(click, principal_id="owner")
    assert (settled["status"], settled["output"]) == ("completed", {"url": malformed})
    assert _secure_poll(broker, sid, ctl_tok)["commands"] == []
    _assert_cancelled(broker, fill["command_id"], "origin_changed")
    await _assert_fill_refused(broker, sid, 400, "invalid_origin")


async def test_f58_a_malformed_url_in_a_push_result_does_not_break_the_step():
    broker = _takeover_broker()
    reg = broker.register_controller(
        principal_id="owner",
        label="push-browser",
        transport=CallbackBrokerTransport(
            lambda _sid, _payload: {"ok": True, "url": "https://[bad"}, name="ws"
        ),
    )
    sid = reg["session"]["session_id"]
    done = await broker.dispatch_step(sid, principal_id="owner", step={"action": "snapshot"})
    assert done["status"] == "completed"
    await _assert_fill_refused(broker, sid, 400, "invalid_origin")


async def test_f58_an_older_result_keeps_a_fill_queued_behind_a_navigate_to_its_site():
    broker = _takeover_broker()
    reg = broker.register_controller(principal_id="owner", label="one-by-one")
    sid, ctl_tok = reg["session"]["session_id"], reg["controller_token"]
    first = await _queue_step(broker, sid, "navigate", url=_OTHER_URL)
    second = await _queue_step(broker, sid, "navigate", url=_BANK_URL)
    fill = await _fill_bank_password(broker, sid)

    for command_id, url in ((first, _OTHER_URL), (second, _BANK_URL)):
        assert [c["command_id"] for c in _take_one(broker, sid, ctl_tok)] == [command_id]
        broker.submit_result(sid, command_id, controller_token=ctl_tok, output={"url": url})

    commands = _take_one(broker, sid, ctl_tok)
    assert [c["command_id"] for c in commands] == [fill["command_id"]]
    assert commands[0]["step"]["args"]["text"] == _TAKEOVER_SECRET


@pytest.mark.parametrize("nav_position", ["behind-the-fill", "to-another-site"])
async def test_f58_only_a_navigate_to_the_fills_own_site_ahead_of_it_keeps_the_fill(nav_position):
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    click = await _queue_step(broker, sid, "click", selector="a.next")
    if nav_position == "behind-the-fill":
        _take_one(broker, sid, ctl_tok)
        fill = await _fill_bank_password(broker, sid)
        await _queue_step(broker, sid, "navigate", url=_BANK_URL)
    else:
        snap = await _queue_step(broker, sid, "snapshot")
        await _queue_step(broker, sid, "navigate", url=_OTHER_URL)
        for _ in range(2):
            _take_one(broker, sid, ctl_tok)
        # The bank is confirmed by a late snapshot while the navigate away is still waiting.
        broker.submit_result(sid, snap, controller_token=ctl_tok, output={"url": _BANK_URL})
        fill = await _fill_bank_password(broker, sid)

    broker.submit_result(sid, click, controller_token=ctl_tok, output={"url": _OTHER_URL})

    _assert_cancelled(broker, fill["command_id"], "origin_changed")
    assert _TAKEOVER_SECRET not in json.dumps(_secure_poll(broker, sid, ctl_tok))


@pytest.mark.parametrize("older_result", [True, False], ids=["older-result", "no-older-result"])
@pytest.mark.parametrize(
    "outcome",
    [{"ok": False}, {"error": "net::ERR_TIMED_OUT"}, {"output": {"url": _OTHER_URL}}],
    ids=["failed", "error-only", "landed-elsewhere"],
)
async def test_f58_a_fill_does_not_outlive_the_navigate_it_waits_for(outcome, older_result):
    broker = _takeover_broker()
    reg = broker.register_controller(principal_id="owner", label="one-by-one")
    sid, ctl_tok = reg["session"]["session_id"], reg["controller_token"]
    first = await _queue_step(broker, sid, "navigate", url=_OTHER_URL)
    second = await _queue_step(broker, sid, "navigate", url=_BANK_URL)
    fill = await _fill_bank_password(broker, sid)
    _take_one(broker, sid, ctl_tok)
    if older_result:
        broker.submit_result(sid, first, controller_token=ctl_tok, output={"url": _OTHER_URL})
    _take_one(broker, sid, ctl_tok)

    broker.submit_result(sid, second, controller_token=ctl_tok, **outcome)

    assert _take_one(broker, sid, ctl_tok) == []
    _assert_cancelled(broker, fill["command_id"], "origin_changed")
    with pytest.raises(BrowserBrokerError):
        await _fill_bank_password(broker, sid)


@pytest.mark.parametrize("transport", ["queue", "push"])
async def test_f58_a_failed_navigate_after_a_takeover_does_not_make_its_target_the_origin(
    transport,
):
    broker = _takeover_broker()
    push = CallbackBrokerTransport(lambda _sid, _payload: {"ok": False}, name="ws")
    reg = broker.register_controller(
        principal_id="owner",
        label="failing-browser",
        transport=push if transport == "push" else None,
    )
    sid, ctl_tok = reg["session"]["session_id"], reg["controller_token"]
    broker.start_takeover(sid, principal_id="owner", ttl_s=60)
    broker.handback_takeover(sid, principal_id="owner", note="done")
    nav = await _queue_step(broker, sid, "navigate", url=_BANK_URL)
    if transport == "queue":
        _secure_poll(broker, sid, ctl_tok)
        broker.submit_result(sid, nav, controller_token=ctl_tok, ok=False)
    await _assert_fill_refused(broker, sid, 409, "browser_origin_unknown")


async def test_f58_a_step_back_that_reports_no_url_leaves_the_origin_unknown():
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    back = await _queue_step(broker, sid, "back")
    _secure_poll(broker, sid, ctl_tok)
    fill = await _fill_bank_password(broker, sid)
    broker.submit_result(sid, back, controller_token=ctl_tok)
    assert _secure_poll(broker, sid, ctl_tok)["commands"] == []
    _assert_cancelled(broker, fill["command_id"], "origin_changed")
    await _assert_fill_refused(broker, sid, 409, "browser_origin_unknown")


async def test_f58_a_failed_navigate_leaves_the_target_of_a_newer_navigate_alone():
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    failing = await _queue_step(broker, sid, "navigate", url=_OTHER_URL)
    await _queue_step(broker, sid, "navigate", url=_BANK_URL)
    _take_one(broker, sid, ctl_tok)
    broker.submit_result(sid, failing, controller_token=ctl_tok, ok=False)
    assert (await _fill_bank_password(broker, sid))["status"] == "queued"


@pytest.mark.parametrize(
    ("action", "args"), [("navigate", {"url": _OTHER_URL}), ("back", {})], ids=["navigate", "back"]
)
async def test_f58_a_stale_navigation_that_reports_no_url_leaves_nothing_confirmed(action, args):
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    held = await _queue_step(broker, sid, action, **args)
    _secure_poll(broker, sid, ctl_tok)
    broker.start_takeover(sid, principal_id="owner", ttl_s=60)
    broker.handback_takeover(sid, principal_id="owner", current_url=_BANK_URL)
    fill = await _fill_bank_password(broker, sid)

    broker.submit_result(sid, held, controller_token=ctl_tok)

    assert _secure_poll(broker, sid, ctl_tok)["commands"] == []
    _assert_cancelled(broker, fill["command_id"], "origin_changed")
    await _assert_fill_refused(broker, sid, 409, "browser_origin_unknown")


@pytest.mark.parametrize("renewed_by", ["poll", "heartbeat", "result"])
async def test_f58_a_fill_queued_before_the_controller_lease_lapsed_is_not_delivered_late(
    monkeypatch, renewed_by
):
    clock = [1_800_000_000.0]
    monkeypatch.setattr(broker_core, "time", SimpleNamespace(time=lambda: clock[0]))
    broker = _takeover_broker()
    sid, ctl_tok = await _queued_session_on_the_bank(broker)
    held = await _queue_step(broker, sid, "snapshot")
    _secure_poll(broker, sid, ctl_tok)
    fill = await _fill_bank_password(broker, sid)
    step_id = await _queue_step(broker, sid, "snapshot")

    clock[0] += broker_core.DEFAULT_LEASE_TTL_S + 1
    if renewed_by == "heartbeat":
        broker.heartbeat(sid, controller_token=ctl_tok)
    elif renewed_by == "result":
        broker.submit_result(sid, held, controller_token=ctl_tok, output={"url": _BANK_URL})

    # The ordinary step carries no secret and is still delivered.
    commands = _secure_poll(broker, sid, ctl_tok)["commands"]
    assert [c["command_id"] for c in commands] == [step_id]
    _assert_cancelled(broker, fill["command_id"], "controller_lease_expired")


def test_f58_http_route_poll_over_non_loopback_http_withholds_queued_blind_vault_fill(
    monkeypatch, tmp_path
):
    secret_val = "PlaintextLanBlocked!88"
    app, broker, sid, ctl_tok = _queued_vault_fill_app(monkeypatch, tmp_path, secret_val)
    lan_http = TestClient(
        app, base_url="http://hub.lan", client=("192.168.1.50", 50000), headers=_OWNER_HEADERS
    )
    fill_id, step_id = _queue_fill_and_step(lan_http, sid)

    polled = lan_http.post(
        f"/api/browser/broker/controller/{sid}/poll",
        json={"limit": 16},
        headers={"X-Controller-Token": ctl_tok},
    )
    assert polled.status_code == 200
    assert [c["command_id"] for c in polled.json()["commands"]] == [step_id]
    assert secret_val not in polled.text

    settled = lan_http.get(f"/api/browser/broker/commands/{fill_id}").json()
    assert (settled["status"], settled["error"]) == ("failed", "https_required")
    events = [ev["event"] for ev in broker.status(principal_id="owner")["audit_events"]]
    assert "vault_fill_withheld_insecure_transport" in events

