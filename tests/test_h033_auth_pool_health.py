"""H033 — see which pooled provider keys are exhausted, and choose how the keys take turns.

A provider can be given several API keys, one per account (``ANTHROPIC_API_KEYS``,
``GEMINI_API_KEYS``). The audit's acceptance: show pool health and select the rotation
policy across the supported providers.

* **health** — every key in a pool says whether it rests, why (out of credit, refused,
  rate-limited), how long is left and what the owner can do. The admin route
  ``GET /api/llm/auth-profiles`` carries it and ``nerva auth pools`` prints it. Nothing
  shown names more than a key's first four characters.
* **rotation policy** — ``llm.auth_pool_strategy``: ``fill_first`` (the default and the old
  behavior) stays on one key until the provider refuses it; ``round_robin`` moves to the
  next ready key after each answer. Both pooled providers follow the one setting, read
  again on every answer. An unknown stored value falls back to ``fill_first``.

Everything is offline: ``httpx.MockTransport``, a clock the test moves by hand and a hub
reached through FastAPI's test client. The keys are synthetic canaries.
"""

import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.llm.anthropic import ClaudeBackend  # noqa: E402
from agents.core.llm.auth_rotation import STRATEGIES, AuthProfilePool  # noqa: E402
from agents.core.llm.gemini import GeminiBackend  # noqa: E402
from agents.core.llm.quota import ProviderRateLimited  # noqa: E402

KEY_ONE = "h033-canary-account-one-not-a-real-key"
KEY_TWO = "h033-canary-account-two-not-a-real-key"
KEY_THREE = "h033-canary-account-three-not-a-real-key"
KEY_FOUR = "h033-canary-account-four-not-a-real-key"
KEYS = (KEY_ONE, KEY_TWO, KEY_THREE, KEY_FOUR)
HEADER = {"claude": "x-api-key", "gemini": "x-goog-api-key"}
MODEL = {"claude": "", "gemini": "gemini-2.5-flash"}
START = 1000.0
HOUR = 3600


def _no_key_named(text: str) -> bool:
    return not any(key in text or key[:8] in text for key in KEYS)


def _rows(pool) -> dict:
    return {row["id"]: row for row in pool.status()["profiles"]}


# ── health: which key rests, why, for how long, and what to do ───────────────────

def test_status_names_each_resting_key_with_its_reason_time_left_and_remedy():
    clock = [START]
    pool = AuthProfilePool(list(KEYS), "anthropic", clock=lambda: clock[0])
    pool.report_failure(KEY_ONE, status=402)      # out of credit
    pool.report_failure(KEY_TWO, status=401)      # refused
    pool.report_failure(KEY_THREE, status=429)    # rate-limited

    status = pool.status()
    assert (status["size"], status["healthy"], status["active"]) == (4, 1, "anthropic-4")
    assert status["strategy"] == "fill_first"
    rows = _rows(pool)
    assert {name: (row["state"], row["reason"], row["last_status"], row["retry_in_s"])
            for name, row in rows.items()} == {
        "anthropic-1": ("resting", "billing", 402, HOUR),
        "anthropic-2": ("resting", "auth", 401, 30),
        "anthropic-3": ("resting", "rate_limit", 429, 30),
        "anthropic-4": ("ready", "", None, 0),
    }
    # The owner needs a different action for each: add credit, replace the key, wait.
    assert "credit" in rows["anthropic-1"]["remedy"].lower()
    assert "replace" in rows["anthropic-2"]["remedy"].lower()
    assert "wait" in rows["anthropic-3"]["remedy"].lower()
    assert rows["anthropic-4"]["remedy"] == ""
    assert len({row["remedy"] for row in rows.values()}) == 4
    # The old fields stay as they were (the console panel reads them).
    assert [(row["healthy"], row["failures"]) for row in rows.values()] == [
        (False, 1), (False, 1), (False, 1), (True, 0)]
    assert _no_key_named(json.dumps(status))


def test_the_rest_counts_down_and_a_good_answer_clears_the_reason():
    clock = [START]
    pool = AuthProfilePool([KEY_ONE, KEY_TWO], "gemini", clock=lambda: clock[0])
    pool.report_failure(KEY_ONE, status=402)
    clock[0] = START + HOUR - 61.5
    assert _rows(pool)["gemini-1"]["retry_in_s"] == 62          # rounded up, never 0 early
    clock[0] = START + HOUR
    row = _rows(pool)["gemini-1"]
    # The rest is over: the key is tried again, and the last refusal stays visible.
    assert (row["state"], row["reason"], row["last_status"], row["retry_in_s"]) == (
        "ready", "billing", 402, 0)
    pool.report_success(KEY_ONE)
    row = _rows(pool)["gemini-1"]
    assert (row["state"], row["reason"], row["last_status"], row["remedy"]) == ("ready", "", None, "")


def test_a_shorter_refusal_reported_later_does_not_hide_why_the_key_rests():
    clock = [START]
    pool = AuthProfilePool([KEY_ONE, KEY_TWO], "anthropic", clock=lambda: clock[0])
    pool.report_failure(KEY_ONE, status=402)       # out of credit: an hour
    clock[0] = START + 10
    pool.report_failure(KEY_ONE, status=429)       # a call still in flight comes back
    row = _rows(pool)["anthropic-1"]
    assert (row["reason"], row["last_status"], row["retry_in_s"]) == ("billing", 402, HOUR - 10)
    assert "credit" in row["remedy"].lower()
    clock[0] = START + HOUR
    pool.report_failure(KEY_ONE, status=401)       # after the hour, a new refusal is the reason
    row = _rows(pool)["anthropic-1"]
    assert (row["state"], row["reason"], row["last_status"]) == ("resting", "auth", 401)


def test_a_refusal_without_a_status_is_still_named_and_rests():
    pool = AuthProfilePool([KEY_ONE, KEY_TWO], "gemini", clock=lambda: START)
    pool.report_failure(KEY_ONE)                   # a caller that had no HTTP status
    row = _rows(pool)["gemini-1"]
    assert (row["state"], row["reason"], row["last_status"], row["retry_in_s"]) == (
        "resting", "refused", None, 30)
    assert row["remedy"]


async def test_a_key_the_shared_rate_limit_guard_holds_is_shown_as_rate_limited():
    pool = AuthProfilePool([KEY_ONE, KEY_TWO], "anthropic", clock=lambda: START)
    backend = ClaudeBackend(api_key="", auth_pool=pool)
    try:
        assert backend._fail_over_held(KEY_ONE, ProviderRateLimited("held", retry_in=120.0))
    finally:
        await backend.client.aclose()
    row = _rows(pool)["anthropic-1"]
    assert (row["state"], row["reason"], row["last_status"], row["retry_in_s"]) == (
        "resting", "rate_limit", 429, 120)


# ── rotation policy ───────────────────────────────────────────────────────────────

def test_fill_first_stays_on_one_key_until_the_provider_refuses_it():
    pool = AuthProfilePool([KEY_ONE, KEY_TWO, KEY_THREE], "anthropic", clock=lambda: START)
    for _ in range(3):
        assert pool.current_key() == KEY_ONE
        pool.report_success(KEY_ONE)
    pool.report_failure(KEY_ONE, status=429)
    assert pool.current_key() == KEY_TWO


def test_round_robin_moves_to_the_next_ready_key_after_each_answer():
    clock = [START]
    pool = AuthProfilePool([KEY_ONE, KEY_TWO, KEY_THREE], "anthropic",
                           clock=lambda: clock[0], strategy="round_robin")
    served = []
    for _ in range(4):
        key = pool.current_key()
        served.append(key)
        pool.report_success(key)
    assert served == [KEY_ONE, KEY_TWO, KEY_THREE, KEY_ONE]
    pool.report_failure(KEY_TWO, status=402)       # rests an hour: skipped by the turns
    served = []
    for _ in range(3):
        key = pool.current_key()
        served.append(key)
        pool.report_success(key)
    assert KEY_TWO not in served and len(set(served)) == 2
    assert pool.status()["strategy"] == "round_robin"


def test_a_single_key_pool_is_unchanged_by_round_robin():
    pool = AuthProfilePool([KEY_ONE], "gemini", clock=lambda: START, strategy="round_robin")
    for _ in range(3):
        assert pool.current_key() == KEY_ONE
        pool.report_success(KEY_ONE)


@pytest.mark.parametrize("stored", ["random", "", None, "ROUND_ROBIN", "least_used"])
def test_an_unknown_stored_policy_falls_back_to_fill_first(stored):
    pool = AuthProfilePool([KEY_ONE, KEY_TWO], "anthropic", clock=lambda: START,
                           strategy=lambda: stored)
    pool.report_success(KEY_ONE)
    assert pool.current_key() == KEY_ONE
    assert pool.status()["strategy"] == "fill_first"


def test_a_policy_reader_that_fails_falls_back_to_fill_first():
    def broken():
        raise RuntimeError("settings store unavailable")

    pool = AuthProfilePool([KEY_ONE, KEY_TWO], "anthropic", clock=lambda: START, strategy=broken)
    pool.report_success(KEY_ONE)
    assert pool.current_key() == KEY_ONE and pool.status()["strategy"] == "fill_first"


def test_a_misspelled_policy_in_code_is_refused():
    with pytest.raises(ValueError):
        AuthProfilePool([KEY_ONE], "anthropic", strategy="round-robin")


def test_the_policy_is_read_again_on_every_answer():
    chosen = ["fill_first"]
    pool = AuthProfilePool([KEY_ONE, KEY_TWO], "anthropic", clock=lambda: START,
                           strategy=lambda: chosen[0])
    pool.report_success(KEY_ONE)
    assert pool.current_key() == KEY_ONE
    chosen[0] = "round_robin"
    pool.report_success(KEY_ONE)
    assert pool.current_key() == KEY_TWO


# ── both backends take turns under round robin, on every kind of call ─────────────

def _sse(*events: dict) -> str:
    return "".join("data: " + json.dumps(event) + "\n\n" for event in events)


class _Wire:
    """A provider that answers every key and records which key each request carried."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.keys: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.keys.append(request.headers[HEADER[self.kind]])
        if self.kind == "claude":
            if json.loads(request.content).get("stream") is True:
                delta = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}}
                return httpx.Response(200, text=_sse(delta, {"type": "message_stop"}))
            return httpx.Response(200, json={"content": [{"type": "text", "text": "hi"}]})
        body = {"candidates": [{"content": {"role": "model", "parts": [{"text": "hi"}]},
                                "finishReason": "STOP"}]}
        if "streamGenerateContent" in request.url.path:
            return httpx.Response(200, text=_sse(body))
        return httpx.Response(200, json=body)


@pytest.mark.parametrize("call", ["generate", "stream"])
@pytest.mark.parametrize("kind", ["claude", "gemini"])
async def test_round_robin_spreads_requests_across_the_accounts(kind, call):
    pool = AuthProfilePool([KEY_ONE, KEY_TWO], "anthropic" if kind == "claude" else "gemini",
                           clock=lambda: START, strategy="round_robin")
    backend = (ClaudeBackend if kind == "claude" else GeminiBackend)(api_key="", auth_pool=pool)
    await backend.client.aclose()
    wire = _Wire(kind)
    backend.client = httpx.AsyncClient(transport=httpx.MockTransport(wire))
    try:
        for _ in range(3):
            if call == "generate":
                answer = await backend.generate(MODEL[kind], "hello")
            else:
                answer = await backend.generate_stream(MODEL[kind], "hello")
            assert answer == "hi"
    finally:
        await backend.client.aclose()
    assert wire.keys == [KEY_ONE, KEY_TWO, KEY_ONE]        # one request each, in turn


# ── the router: one setting governs both pooled providers ─────────────────────────

async def _detect(monkeypatch, settings: dict):
    from unittest.mock import AsyncMock

    from agents.core.llm.hybrid_router import HybridRouter
    from agents.core.llm.router import LLMRouter

    monkeypatch.setenv("ANTHROPIC_API_KEYS", f"{KEY_ONE},{KEY_TWO}")
    monkeypatch.setenv("GEMINI_API_KEYS", f"{KEY_THREE} {KEY_FOUR}")
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(LLMRouter, "detect", AsyncMock())
    monkeypatch.setattr(HybridRouter, "_check", AsyncMock(return_value=False))
    monkeypatch.setattr(HybridRouter, "_admin_setting",
                        staticmethod(lambda k, d: settings.get(k, d) or d))
    router = HybridRouter()
    await router.detect()
    return router


async def test_the_router_pools_follow_the_owner_setting_live(monkeypatch):
    settings: dict = {}
    router = await _detect(monkeypatch, settings)
    try:
        pools = (router._anthropic_pool, router._gemini_pool)
        assert [pool.status()["strategy"] for pool in pools] == ["fill_first", "fill_first"]
        settings["auth_pool_strategy"] = "round_robin"          # e.g. nerva config set
        for pool, first, second in ((pools[0], KEY_ONE, KEY_TWO), (pools[1], KEY_THREE, KEY_FOUR)):
            assert pool.status()["strategy"] == "round_robin"
            pool.report_success(pool.current_key())
            assert pool.current_key() == second and first != second
        settings["auth_pool_strategy"] = "tampered"
        assert [pool.status()["strategy"] for pool in pools] == ["fill_first", "fill_first"]
    finally:
        await router.aclose()


def test_the_setting_accepts_only_the_known_policies():
    from agents.core import settings_db

    row = settings_db._SPEC[("llm", "auth_pool_strategy")]
    assert row["value"] == "fill_first" and row["kind"] == "select"
    assert tuple(row["opts"]) == STRATEGIES == ("fill_first", "round_robin")
    assert settings_db.validate_category("llm", {"auth_pool_strategy": "round_robin"}) == []
    assert settings_db.validate_category("llm", {"auth_pool_strategy": "random"})


# ── the admin route and `nerva auth pools` ────────────────────────────────────────

@pytest.fixture
def hub(monkeypatch):
    """The real web app with an owner token, over a router that holds two real pools."""
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.routers import models_llm

    clock = [START]
    anthropic = AuthProfilePool([KEY_ONE, KEY_TWO], "anthropic", clock=lambda: clock[0])
    gemini = AuthProfilePool([KEY_THREE, KEY_FOUR], "gemini", clock=lambda: clock[0],
                             strategy="round_robin")
    anthropic.report_failure(KEY_ONE, status=402)
    gemini.report_failure(KEY_FOUR, status=401)
    router_ = SimpleNamespace(_anthropic_pool=anthropic, _gemini_pool=gemini)
    monkeypatch.setattr(models_llm, "get_orch", lambda: SimpleNamespace(llm_router=router_))
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    monkeypatch.setattr(web, "_admin_configured", lambda: True)
    monkeypatch.setattr(web, "_admin_credential_ok", lambda token: token == "owner-test")
    client = TestClient(web.app, headers={"X-Admin-Token": "owner-test"})
    return SimpleNamespace(client=client, clock=clock)


class _Routed:
    def __init__(self, client):
        self.client = client

    def get(self, path):
        response = self.client.get(path)
        response.raise_for_status()
        return response.json()


class _Canned:
    def __init__(self, payload):
        self.payload = payload

    def get(self, path):
        assert path == "/api/llm/auth-profiles"
        return self.payload


def _cli(argv, hub_client):
    from agents.cli import nerva

    out, err = io.StringIO(), io.StringIO()
    context = nerva.Context(environ={}, out=out, err=err, client_factory=lambda env: hub_client)
    return nerva.main(["auth", "pools", *argv], context=context), out.getvalue(), err.getvalue()


def test_the_admin_route_carries_each_keys_health(hub):
    response = hub.client.get("/api/llm/auth-profiles")
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    pools = response.json()["pools"]
    assert set(pools) == {"anthropic", "gemini"}
    assert pools["anthropic"]["strategy"] == "fill_first"
    assert pools["gemini"]["strategy"] == "round_robin"
    first = pools["anthropic"]["profiles"][0]
    assert (first["state"], first["reason"], first["retry_in_s"]) == ("resting", "billing", HOUR)
    assert _no_key_named(response.text)


def test_the_admin_route_refuses_a_caller_without_the_owner_token(hub):
    response = hub.client.get("/api/llm/auth-profiles", headers={"X-Admin-Token": ""})
    assert response.status_code == 401 and _no_key_named(response.text)


def test_nerva_auth_pools_shows_which_keys_rest_why_and_what_to_do(hub):
    code, output, error = _cli([], _Routed(hub.client))
    assert code == 0, error
    lines = output.splitlines()
    assert lines[0] == "anthropic: 2 keys, 1 ready, rotation fill_first"
    assert lines[1].startswith("  anthropic-1  h033…  resting 1h 0m left: out of credit (HTTP 402).")
    assert "Add credit" in lines[1]
    assert lines[2] == "  anthropic-2  h033…  ready, in use"
    assert "gemini: 2 keys, 1 ready, rotation round_robin" in lines
    assert any(line.startswith("  gemini-2  h033…  resting 30s left: key refused (HTTP 401).")
               and "Replace" in line for line in lines)
    assert _no_key_named(output + error)

    hub.clock[0] = START + HOUR                                  # the hour is over
    code, output, _ = _cli([], _Routed(hub.client))
    assert code == 0
    assert "  anthropic-1  h033…  ready to retry (last: out of credit, HTTP 402)" in output.splitlines()


def test_nerva_auth_pools_json_is_the_checked_route_payload(hub):
    code, output, error = _cli(["--json"], _Routed(hub.client))
    assert code == 0, error
    payload = json.loads(output)
    assert payload == hub.client.get("/api/llm/auth-profiles").json()
    assert _no_key_named(output)


def test_nerva_auth_pools_with_no_pooled_keys_says_so():
    code, output, _ = _cli([], _Canned({"pools": {}}))
    assert code == 0 and "No pooled provider keys" in output


def _good_payload():
    return {"pools": {"anthropic": {
        "provider": "anthropic", "size": 1, "healthy": 1, "active": "anthropic-1",
        "strategy": "fill_first",
        "profiles": [{"id": "anthropic-1", "key_hint": "h033…", "failures": 0, "healthy": True,
                      "state": "ready", "reason": "", "last_status": None, "retry_in_s": 0,
                      "remedy": ""}]}}}


@pytest.mark.parametrize("damage", [
    lambda p: p["pools"]["anthropic"]["profiles"][0].update(key_hint=KEY_ONE),   # a whole key
    lambda p: p["pools"]["anthropic"]["profiles"][0].update(key_hint="h033-c…"),
    lambda p: p["pools"]["anthropic"]["profiles"][0].update(remedy="x\x1b[2Jcleared"),
    lambda p: p["pools"]["anthropic"]["profiles"][0].update(state="sleeping"),
    lambda p: p["pools"]["anthropic"]["profiles"][0].update(retry_in_s=-1),
    lambda p: p["pools"]["anthropic"]["profiles"][0].update(healthy="yes"),
    lambda p: p["pools"]["anthropic"].update(strategy="random"),
    lambda p: p["pools"]["anthropic"].pop("profiles"),
    lambda p: p.update(pools=[]),
])
def test_nerva_auth_pools_refuses_a_response_it_cannot_show_safely(damage):
    payload = _good_payload()
    assert _cli([], _Canned(payload))[0] == 0
    damage(payload)
    code, output, error = _cli([], _Canned(payload))
    assert code == 5 and output == ""
    assert "invalid" in error and _no_key_named(error) and "\x1b" not in error
