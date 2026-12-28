"""The user roster describes web chat routing without exposing router internals."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient


def _roster(monkeypatch, policies, *, router=True, runtime=None, run_history=None):
    from agents import web

    agents = {
        aid: SimpleNamespace(name=aid.title(), has_heartbeat=False, config={}, soul={})
        for aid in policies
    }

    def policy(aid):
        value = policies[aid]
        if isinstance(value, Exception):
            raise value
        return value

    hub = SimpleNamespace(agents=agents, run_history=run_history)
    if router:
        hub.llm_router = runtime or SimpleNamespace(get_agent_policy=policy)
    monkeypatch.setattr(web, "orch", hub)
    monkeypatch.setattr(web, "_AGENT_SETTINGS", {})
    monkeypatch.setattr(web, "_user_credential_required", lambda: False)
    response = TestClient(web.app, base_url="http://localhost").get("/api/agents")
    assert response.status_code == 200, response.text
    return response.json()["agents"]


def test_chat_routing_projects_live_policy_and_cloud_only_floor(monkeypatch):
    from agents.core.llm import hybrid_router

    # Exercise the canonical policy reader without constructing or probing a backend.
    monkeypatch.setattr(hybrid_router, "_registry_policies", lambda: {
        "athena": "local", "gecko": "cloud", "frigga": "cloud", "vision": "claude",
    })
    rows = _roster(monkeypatch, {
        "jarvis": "auto",
        "athena": "cloud",
        "gecko": "cloud",  # Custom policy: cloud preference, not cloud-only.
        "vision": "claude",
        "frigga": "local",
        "friday": "auto",
    }, runtime=hybrid_router.HybridRouter.__new__(hybrid_router.HybridRouter))
    assert {row["id"]: row["chat_routing"] for row in rows} == {
        "jarvis": "orchestrated",
        "athena": "cloud_only",
        "gecko": "cloud_preferred",
        "vision": "claude_preferred",
        "frigga": "local",
        "friday": "auto",
    }
    assert all(set(row) == {
        "id", "name", "tier", "role", "status", "enabled", "has_heartbeat", "model", "chat_routing",
        "readiness", "answers", "path", "description", "skill_count", "picture", "channel", "heartbeat", "heartbeat_file", "policy", "plugins",
    } for row in rows)


def test_chat_routing_unknown_policy_or_read_error_keeps_entire_roster(monkeypatch):
    rows = _roster(monkeypatch, {
        "jarvis": "auto",
        "mystery": "secret-provider-and-token",
        "broken": RuntimeError("private backend detail"),
    })
    assert {row["id"]: row["chat_routing"] for row in rows} == {
        "jarvis": "orchestrated", "mystery": None, "broken": None,
    }
    assert "secret-provider" not in str(rows)


def test_chat_routing_missing_legacy_router_is_null(monkeypatch):
    rows = _roster(monkeypatch, {"jarvis": "auto", "friday": "auto"}, router=False)
    assert {row["id"]: row["chat_routing"] for row in rows} == {
        "jarvis": None, "friday": None,
    }
    assert {row["readiness"]["state"] for row in rows} == {"unknown"}


# ── D12: one readiness per agent, with the page that fixes it ────

KEY = "sk-never-shown-0123456789"


def _router(**facts):
    """A real router holding *facts*, as its last check of the servers would have left them."""
    from agents.core.llm.howard_model import Installed
    from agents.core.llm.hybrid_router import HybridRouter

    router = HybridRouter()
    if facts.pop("checked", True):
        router._mark_probed()
    if models := facts.pop("local", None):
        router._backend, router._backend_name, router._local_available = object(), "lm-studio", True
        router._local_model, router._served_models = models[0], set(models[1:])
        router._served_models_known = True
    if (installed := facts.pop("ollama", None)) is not None:
        router._ollama_backend, router._ollama_available = object(), True
        router._ollama_installed = Installed.from_rows([{"name": name} for name in installed])
    for name, value in facts.items():
        setattr(router, name, value)
    return router


def _cloud(kind, *failures):
    """The attributes of a set-up *kind* provider whose one key was refused with *failures*."""
    from agents.core.llm.auth_rotation import AuthProfilePool

    pool = AuthProfilePool([KEY], provider=kind)
    for status in failures:
        pool.report_failure(KEY, status=status)
    backend = SimpleNamespace(auth_pool=pool)
    return ({"_claude_backend": backend, "_claude_available": True} if kind == "anthropic"
            else {"_gemini_backend": backend, "_cloud_available": True})


def _only(monkeypatch, agent, router, **kw):
    [row] = _roster(monkeypatch, {agent: "auto"}, runtime=router, **kw)
    return row["readiness"]


REMOTE = {"backend_type": "ollama", "ollama_url": f"http://owner:{KEY}@10.0.0.7:11434"}
STATES = {
    "a local model that is there": (
        "frigga", lambda: _router(local=("m", "m"), _deep_model="m"), "ready", "local_model", None, "LM Studio"),
    "a key nobody refused": (
        "athena", lambda: _router(**_cloud("gemini")), "ready", "cloud_key", None, "Google Gemini"),
    "a server on another machine": (
        "ultron", lambda: _router(**REMOTE), "machine_unreachable", "server_unreachable",
        "integrations", "Ollama at 10.0.0.7:11434"),
    "no server on this computer": (
        "ultron", lambda: _router(), "engine_missing", "engine_not_running",
        "model-setup", "LM Studio at localhost:1234 or Ollama at localhost:11434"),
    "an agent that prefers local, with nothing set up": (
        "friday", lambda: _router(), "engine_missing", "engine_not_running", "model-setup", "Ollama"),
    "a server without the model": (
        "ultron", lambda: _router(local=("gone", "other")), "engine_missing", "model_missing",
        "model-setup", "LM Studio does not have the model gone"),
    "a server with no model at all": (
        "ultron", lambda: _router(local=("gone",)), "engine_missing", "model_missing", "model-setup", "gone"),
    "Howard's Ollama without a model": (
        "howard", lambda: _router(ollama=()), "engine_missing", "model_missing", "model-setup", "Ollama"),
    "a cloud-only agent without a key": (
        "athena", lambda: _router(local=("m", "m")), "credential_missing", "no_key",
        "integrations", "GEMINI_API_KEY"),
    "a Claude agent with nothing at all": (
        "vision", lambda: _router(), "credential_missing", "no_key", "integrations", "ANTHROPIC_API_KEY"),
    "a key the provider refused": (
        "athena", lambda: _router(**_cloud("gemini", 401)), "credential_missing", "key_refused",
        "auth-profiles", "Google Gemini"),
    "a key the provider is limiting": (
        "athena", lambda: _router(**_cloud("gemini", 429)), "last_turn_failed", "provider_limited",
        "auth-profiles", "Google Gemini"),
    "a hub that has not looked yet": (
        "ultron", lambda: _router(checked=False), "unknown", "not_checked", "lm-studio", "not checked"),
    "a server whose list was not read": (
        "ultron", lambda: _router(local=("m", "m"), _served_models_known=False), "unknown",
        "models_not_listed", "lm-studio", "LM Studio"),
}


@pytest.mark.parametrize("case", STATES)
def test_each_agent_says_what_is_missing_and_links_to_the_page_that_fixes_it(monkeypatch, case):
    from agents.core.llm import hybrid_router

    monkeypatch.setattr(hybrid_router, "_registry_policies", dict)
    agent, router, state, reason, page, named = STATES[case]
    got = _only(monkeypatch, agent, router())
    assert (got["state"], got["reason"]) == (state, reason)
    assert named in got["detail"]
    assert (got["fix"] or {}).get("path") == (page and f"/v2/console/{page}")
    assert KEY not in str(got) and "owner:" not in str(got)


def test_a_model_put_in_use_since_the_last_check_is_not_reported_missing(monkeypatch):
    router = _router(local=("old", "old"))
    router.set_active_model("pulled-since")
    assert _only(monkeypatch, "ultron", router)["state"] == "ready"


def test_a_model_added_or_removed_outside_the_hub_counts_from_the_next_check(monkeypatch):
    import asyncio

    import httpx

    from agents.core.llm import hybrid_router

    monkeypatch.setattr(hybrid_router, "_registry_policies", dict)
    listed: list[str] = []

    async def answer(_client, url, **_kw):
        if not str(url).endswith("/v1/models"):
            raise httpx.ConnectError("nothing there")
        return httpx.Response(200, json={"data": [{"id": name} for name in listed]})

    monkeypatch.setattr(httpx.AsyncClient, "get", answer)
    router = hybrid_router.HybridRouter()
    asyncio.run(router.detect())
    seen = lambda: _only(monkeypatch, "ultron", router)  # noqa: E731
    assert seen()["reason"] == "model_missing"
    listed.append(router._local_model)           # downloaded in the server's own window
    assert asyncio.run(router.refresh_availability()) is False
    assert seen()["state"] == "ready"
    router.set_active_model(router._local_model)
    listed[:] = ["another"]
    asyncio.run(router.refresh_availability())
    assert seen()["reason"] == "model_missing"


def test_a_pinned_deep_model_the_server_does_not_list_is_missing(monkeypatch):
    monkeypatch.setenv("JARVIS_DEEP_MODEL", "big")
    got = _only(monkeypatch, "frigga", _router(local=("m", "m"), _deep_model="big"))
    assert (got["state"], got["reason"]) == ("engine_missing", "model_missing")
    assert "big" in got["detail"]
    assert _only(monkeypatch, "frigga", _router(local=("m", "m", "big-7b"), _deep_model="big"))["state"] == "ready"


def test_every_remedy_page_is_one_the_desktop_has():
    from agents.core.agent_readiness import PAGES

    routes = Path(__file__).parents[1] / "frontend" / "src" / "console-routes.ts"
    known = {f"/v2/console/{panel}" for panel in re.findall(r'"id": "([^"]+)"', routes.read_text(encoding="utf-8"))}
    assert {path for path, _label in PAGES.values()} <= known


def test_a_setting_of_the_owners_that_stops_an_agent_is_named(monkeypatch):
    from agents.core.llm import cloud_spend, hybrid_router

    monkeypatch.setattr(hybrid_router, "_registry_policies", dict)
    off = _router(local=("m", "m"))
    off.set_agent_overrides({"friday": {"enabled": False}})
    assert _only(monkeypatch, "friday", off)["reason"] == "turned_off"
    # The model set for one agent never falls back, so the server it names is the one reported.
    own = _router(local=("m", "m"))
    own.set_agent_overrides({"friday": {"provider": "ollama", "model": "x"}})
    got = _only(monkeypatch, "friday", own)
    assert (got["state"], got["reason"]) == ("engine_missing", "engine_not_running")
    assert "Ollama" in got["detail"] and "LM Studio" not in got["detail"]
    monkeypatch.setattr(cloud_spend, "_reason", lambda _router: "over")
    capped = _only(monkeypatch, "athena", _router(**_cloud("gemini")))
    assert (capped["state"], capped["reason"]) == ("blocked", "spend_limit")
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    assert _only(monkeypatch, "athena", _router(**_cloud("gemini")))["reason"] == "strict_local"


def test_a_guest_sees_the_state_but_not_the_owners_server_or_admin_page(monkeypatch):
    from agents.core.routers import agents_api

    monkeypatch.setattr(agents_api, "kept_apart", lambda: True)
    assert _only(monkeypatch, "ultron", _router(**REMOTE)) == {
        "state": "machine_unreachable", "reason": "server_unreachable", "detail": "", "fix": None}


def test_a_failed_last_turn_is_shown_until_the_next_good_one(monkeypatch, tmp_path):
    from agents.core.run_history import RunHistory

    router, history = _router(local=("m", "m")), RunHistory(tmp_path / "runs.json")
    seen = lambda: _only(monkeypatch, "ultron", router, run_history=history)  # noqa: E731
    assert seen()["state"] == "ready"
    history.record("ultron", "private question", "[ultron error: private answer]", ok=False)
    got = seen()
    assert (got["state"], got["reason"], got["fix"]["path"]) == ("last_turn_failed", "turn_failed", "/v2/console/logs")
    assert "private" not in str(got)
    history.record("ultron", "q", "[ultron timeout: reasoning budget 60s]", ok=False)
    assert seen()["reason"] == "timed_out"
    history.record("ultron", "q", "[Claude API error] overloaded", ok=False)
    assert (seen()["reason"], seen()["fix"]["path"]) == ("provider_error", "/v2/console/auth-profiles")
    history.record("ultron", "q", "[1] a cited answer, which the run history counts as failed", ok=False)
    assert seen()["state"] == "ready"
    history.record("ultron", "q", "fine", ok=True)
    assert seen()["state"] == "ready"
    # A server that was away, and was found again since, is not reported as away.
    history.record("ultron", "q", "⚠️ I can't reach the local model server", ok=False)
    assert seen()["reason"] == "server_unreachable"
    router._probed_at += 60
    assert seen()["state"] == "ready"
    # So does the reply an agent gives when no local server was there at all.
    from agents.core.llm.base import LOCAL_SELECTION_UNAVAILABLE_REPLY

    for reply in (LOCAL_SELECTION_UNAVAILABLE_REPLY, "[Ultron no LLM backend]"):
        history.record("ultron", "q", reply, ok=False, ts=router._probed_at + 1)
        assert (seen()["reason"], seen()["fix"]["path"]) == ("server_unreachable", "/v2/console/integrations")
        router._probed_at += 60
        assert seen()["state"] == "ready"


def test_reading_the_roster_asks_no_server_and_logs_no_routing_warning(monkeypatch, caplog):
    from agents.core.llm import hybrid_router

    monkeypatch.setattr(hybrid_router, "_registry_policies", dict)

    async def asked(*_a, **_k):
        raise AssertionError("the roster asked a server")

    monkeypatch.setattr(hybrid_router.HybridRouter, "_check", asked)
    with caplog.at_level("WARNING", logger="jarvis.llm.hybrid"):
        rows = _roster(monkeypatch, {"vision": "", "friday": "", "athena": ""}, runtime=_router(local=("m", "m")))
    assert [row["readiness"]["state"] for row in rows] == ["ready", "ready", "credential_missing"]
    assert not [record for record in caplog.records if record.name == "jarvis.llm.hybrid"]
