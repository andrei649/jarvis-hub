"""F58 (HX-18 & HX-22 / E03): Human browser takeover lease & origin-bound password-blind vault fill."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.core.browser_broker import (
    BrowserBrokerError,
    BrowserControlBroker,
    CallbackBrokerTransport,
)
from agents.core.routers import browser_broker as broker_router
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
    with pytest.raises(BrowserBrokerError) as exc_reserved:
        await broker.vault_fill_credential(
            sid,
            principal_id="owner",
            vault_key="mcp.secret.internal",
            expected_origin="https://login.acme.example",
            selector="#password",
        )
    assert exc_reserved.value.status == 400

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
        json={"note": "CAPTCHA solved by human owner"},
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
