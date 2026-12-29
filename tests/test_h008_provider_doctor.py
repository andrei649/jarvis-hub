"""H008 — ``nerva doctor --providers`` asks every configured provider whether its key works.

The real path is driven end to end: the CLI command, a loopback socket, the hub's admin
route, the shared provider table, the ledgered model client. Only the providers' own
answers are faked (a mock transport), so no request ever leaves the machine. What is
proved: each configured key is asked about by a request that costs nothing, carries
nothing of the owner's and that the provider refuses for a wrong key; a key not known to
be a provider's own is named with the reason; a failure says what to do; no key is ever
shown; and nothing is asked unless the owner asks.
"""
import http.server
import io
import json
import re
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

from agents import web  # noqa: E402
from agents.cli import nerva  # noqa: E402
from agents.core import (  # noqa: E402
    chatgpt_connection,
    http_client,
    integration_keys,
    integrations_catalog,
    settings_db,
)
from agents.core.llm import (  # noqa: E402
    egress,
    hermes_profiles,
    provider_probe,
    provider_report,
    quota,
)
from agents.core.llm.providers import list_profiles  # noqa: E402
from agents.core.resilience import CircuitBreaker  # noqa: E402
from scripts import doctor  # noqa: E402
from tests.test_h361_provider_install_service import owner  # noqa: E402
from tests.test_h367_custom_endpoint_service import service as service_fixture  # noqa: E402, F401

ADMIN = "h008-synthetic-owner"
PROBE = "/api/admin/llm/providers/probe"
GOOD = "synthetic-good-key-0001"
BAD = "synthetic-revoked-key-0002"
OTHER_NAMES = ("KREA_API_KEY", "ELEVENLABS_API_KEY", "FISH_AUDIO_API_KEY", "OPENAI_BASE_URL",
               "OPENROUTER_BASE_URL", "DEEPINFRA_BASE_URL", "ANTHROPIC_API_KEYS", "GEMINI_API_KEYS",
               "OPENAI_API_KEY", "JARVIS_ROLE_VISION_KEY", "JARVIS_ROLE_VIDEO_KEY",
               "JARVIS_ROLE_APPROVAL_JUDGE_KEY", "NERVA_ROLE_VISION_KEY", "NERVA_ROLE_VIDEO_KEY",
               "NERVA_ROLE_APPROVAL_JUDGE_KEY", "JARVIS_PROVIDER_PLUGINS", "NERVA_PROVIDER_PLUGINS",
               "JARVIS_VLM_KEY", "NERVA_VLM_KEY", "JARVIS_ROLE_VIDEO_FALLBACK_2_KEY",
               "NERVA_ROLE_VIDEO_FALLBACK_2_KEY", "NERVA_CODEX_IMAGE_OAUTH_TOKEN",
               "NERVA_CODEX_IMAGE_OAUTH_ENABLED", "NERVA_CODEX_IMAGE_OAUTH_BASE_URL", "JARVIS_STRICT_LOCAL",
               *(f"JARVIS_{name}" for name in (
                   "VLM_BACKEND", "VLM_URL", "VLM_MODEL", "ROLE_VISION_PROVIDER", "ROLE_VISION_MODEL",
                   "ROLE_VISION_BASE_URL", "ROLE_VIDEO_PROVIDER", "ROLE_VIDEO_MODEL", "ROLE_VIDEO_BASE_URL",
                   "ROLE_VIDEO_ALLOW_REMOTE", "ROLE_APPROVAL_JUDGE_PROVIDER", "ROLE_APPROVAL_JUDGE_MODEL",
                   "ROLE_APPROVAL_JUDGE_BASE_URL", "ROLE_APPROVAL_JUDGE_ALLOW_REMOTE")))
KEY_HEADERS = ("authorization", "x-api-key", "x-goog-api-key", "xi-api-key", "x-subscription-token")
#: What a wrong key gets from the services that do not simply answer 401 (each seen on 2026-12-23).
REFUSALS = {"api.elevenlabs.io": (401, "invalid_api_key"), "api.search.brave.com": (422, "SUBSCRIPTION_TOKEN_INVALID"),
            "api.fish.audio": (401, "Invalid token")}
#: What an empty request gets once the key was accepted: Alibaba's documented error, the answer in
#: Kilo's published gateway source, and the one a Brave key's owner posted.
NO_MODEL = {"error": {"message": "you must provide a model parameter", "type": "invalid_request_error",
                      "param": None, "code": None}, "request_id": "synthetic"}
NO_QUERY = {"type": "ErrorResponse", "error": {"status": 422, "code": "VALIDATION", "meta": {"errors": [
    {"type": "missing", "loc": ["query", "q"], "msg": "Field required"}]}}}
EMPTY = {"coding-intl.dashscope.aliyuncs.com": (400, NO_MODEL), "coding.dashscope.aliyuncs.com": (400, NO_MODEL),
         "api.kilo.ai": (400, {"error": "invalid_preview"}), "api.search.brave.com": (422, NO_QUERY)}


def host_of(request):
    """The service client dials a pinned address, so the name it asked for is in the Host header."""
    return request.headers["host"]


def carried(request):
    return " ".join(request.headers.get(h, "") for h in KEY_HEADERS) + request.content.decode()


class Providers:
    """Every provider, as one mock transport behind the hub's own model client."""

    def __init__(self):
        self.requests = []
        self.answers = {}                 # host -> callable(request) or status

    def __call__(self, request):
        self.requests.append(request)
        host = host_of(request)
        answer = self.answers.get(host)
        if callable(answer):
            return answer(request)
        if isinstance(answer, int):
            return httpx.Response(answer, json={"error": "PROVIDER-BODY-SENTINEL"})
        if answer is None and GOOD not in carried(request):
            answer = REFUSALS.get(host, (401, ""))
        elif answer is None and host in EMPTY:
            return httpx.Response(EMPTY[host][0], json=EMPTY[host][1])
        elif answer is None:
            answer = (200, "")
        status, says = answer
        return httpx.Response(status, json={"data": [{"id": "m1"}, {"id": "m2"}], "detail": {"status": says},
                                            "note": "PROVIDER-BODY-SENTINEL"})

    def hosts(self):
        return sorted(host_of(r) for r in self.requests)


@pytest.fixture
def providers(tmp_path, monkeypatch):
    world = Providers()
    real = egress.llm_async_client

    def client(backend, **kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(world))
        return real(backend, **kwargs)

    monkeypatch.setattr(egress, "llm_async_client", client)
    monkeypatch.setattr(hermes_profiles, "_resolve", lambda host, mode="public": (["93.184.216.34"], None))
    monkeypatch.setattr(provider_report, "_service_client", lambda: http_client.PluginHTTPClient(
        provider_report.CHECK_PLUGIN, resolver=lambda *a, **k: (["93.184.216.34"], None),
        circuit_breaker=CircuitBreaker(), transport_factory=lambda target: httpx.MockTransport(world)))
    for name in {n for e in integrations_catalog.entries() for n in e.keys} | set(OTHER_NAMES):
        monkeypatch.setenv(name, "")           # recorded, so it is put back whatever a test leaves
    monkeypatch.setattr(integration_keys, "_store_path", lambda: tmp_path / "security" / "secrets.enc")
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(chatgpt_connection, "_read", lambda: {})
    # Slow, or about the machine the suite runs on: CI installs into its own interpreter and has
    # no .venv, a required row, so the exit code would say nothing about the providers there.
    for check, row in (("check_config_sources", "config_sources"), ("check_ai_graph", "ai_graph"),
                       ("check_installed_advisories", "no_compromised_pkg"), ("check_venv", "venv")):
        monkeypatch.setattr(doctor, check, lambda *a, _row=row, **k: doctor.Check(_row, doctor.OK, "not_under_test"))
    provider_probe.reset()
    held = quota.get_store()
    quota.set_store(quota.QuotaStore(tmp_path / "quota.db"))       # a 429 here holds no key elsewhere
    yield world
    quota.set_store(held)
    provider_probe.reset()
    integration_keys.reset_for_tests()


@pytest.fixture
def hub(providers, monkeypatch):
    """The hub's own app behind a real loopback socket; ``hub.env`` points the CLI at it."""
    from agents.core.routers import autonomy, custom_endpoints

    monkeypatch.setattr(web, "_admin_configured", lambda: True)
    monkeypatch.setattr(web, "_admin_credential_ok", lambda token: token == ADMIN)
    orch = SimpleNamespace(audit=SimpleNamespace(log=lambda event: None), llm_router=None, plugins={},
                           custom_endpoint_service=SimpleNamespace(
                               list=lambda actor: {"endpoints": [], "unavailable": False}))
    monkeypatch.setattr(autonomy, "get_orch", lambda: orch)
    monkeypatch.setattr(custom_endpoints, "get_orch", lambda: orch)
    client = TestClient(web.app)
    seen = []

    class Bridge(http.server.BaseHTTPRequestHandler):
        def _go(self):
            size = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(size)
            seen.append((self.command, self.path, dict(self.headers.items()), body))
            if self.path == "/readyz":
                status, raw = 200, b'{"ready": true}'
            else:
                headers = {k: v for k, v in self.headers.items() if k.lower().startswith("x-")}
                headers["Content-Type"] = "application/json"
                reply = client.request(self.command, self.path, content=body, headers=headers)
                status, raw = reply.status_code, reply.content
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = _go

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Bridge)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {"NERVA_HUB_URL": f"http://127.0.0.1:{server.server_address[1]}", "JARVIS_ADMIN_TOKEN": ADMIN}
    yield SimpleNamespace(env=env, seen=seen, orch=orch, client=client, providers=providers)
    server.shutdown()
    server.server_close()


def run(capsys, env, *argv):
    """``nerva doctor …`` as the owner types it; no key may be in what it prints."""
    ctx = nerva.Context(environ=env, out=io.StringIO(), err=io.StringIO(), client_factory=lambda _env: None)
    code = nerva.main(["doctor", *argv], context=ctx)
    printed = capsys.readouterr().out
    for secret in (GOOD, BAD, ADMIN, "PROVIDER-BODY-SENTINEL"):
        assert secret not in printed
    return code, printed


def ask(capsys, hub):
    """The doctor's provider rows, by (table, provider); a pool's keys keep their order."""
    code, printed = run(capsys, hub.env, "--providers", "--json")
    check = next(c for c in json.loads(printed)["checks"] if c["name"] == "provider_keys")
    rows = {}
    for row in check["data"]["providers"]:
        rows.setdefault((row["table"], row["provider"]), []).append(row)
    return code, check, rows


def read(hub):
    """The same rows from the hub's own route, without the doctor's other checks."""
    reply = hub.client.post(PROBE, json={"report": True}, headers={"X-Admin-Token": ADMIN})
    assert reply.status_code == 200 and not any(s in reply.text for s in (GOOD, BAD, "PROVIDER-BODY-SENTINEL"))
    rows = {}
    for row in reply.json()["providers"]:
        rows.setdefault((row["table"], row["provider"]), []).append(row)
    return rows


def one(rows, provider, table="model"):
    (row,) = rows[(table, provider)]
    return row


# ── the acceptance, through the command ──────────────────────────────────────────

def test_the_doctor_asks_each_configured_provider_and_says_what_to_fix(hub, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEYS", f"{GOOD}, {BAD}")
    monkeypatch.setenv("OPENROUTER_API_KEY", GOOD)
    monkeypatch.setenv("DEEPSEEK_API_KEY", BAD)
    monkeypatch.setenv("TAVILY_API_KEY", BAD)
    code, printed = run(capsys, hub.env, "--providers")
    assert code == 1                                             # a refused key is a failure the owner asked about
    assert re.search(r"\[FAIL\] provider_keys +failing:3", printed)
    assert "[ok  ] Anthropic Claude (ANTHROPIC_API_KEYS, key 1 of 2)" in printed
    assert "[FAIL] Anthropic Claude (ANTHROPIC_API_KEYS, key 2 of 2)" in printed
    assert "[ok  ] OpenRouter (OPENROUTER_API_KEY)" in printed
    deepseek = printed[printed.index("[FAIL] DeepSeek (DEEPSEEK_API_KEY)"):]
    assert "rejected the key" in deepseek.splitlines()[0]
    fix = deepseek.splitlines()[1]
    assert "DEEPSEEK_API_KEY" in fix and "https://platform.deepseek.com/" in fix
    assert "nerva config env-path" in fix and "restart the hub" in fix
    assert "[FAIL] Tavily (TAVILY_API_KEY)" in printed


def test_a_probe_is_one_free_read_that_carries_nothing_of_the_owners(hub, monkeypatch, capsys):
    from agents.core.observability import egress_monitor

    ledger = []
    monkeypatch.setattr(egress_monitor.EGRESS_MONITOR, "record",
                        lambda plugin, host, method, **kw: ledger.append((plugin, host, method, kw.get("allowed"))))
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "XAI_API_KEY",
                 "DEEPSEEK_API_KEY", "TAVILY_API_KEY"):
        monkeypatch.setenv(name, GOOD)
    code, _check, _rows = ask(capsys, hub)
    assert code == 0
    assert sorted(f"https://{host_of(r)}{r.url.path}" for r in hub.providers.requests) == [
        "https://api.anthropic.com/v1/models", "https://api.deepseek.com/v1/models",
        "https://api.tavily.com/usage", "https://api.x.ai/v1/models",
        "https://generativelanguage.googleapis.com/v1beta/models", "https://openrouter.ai/api/v1/key"]
    assert all(r.method == "GET" and r.content == b"" and GOOD not in str(r.url) for r in hub.providers.requests)
    assert len(ledger) == 6 and all(row[2:] == ("GET", True) for row in ledger)      # each one is on record


def test_nothing_is_asked_unless_the_owner_asks(hub, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", GOOD)
    _code, printed = run(capsys, hub.env)
    assert re.search(r"\[skip\] provider_keys +not_requested", printed)
    assert "nerva doctor --providers" in printed
    assert hub.providers.requests == [] and not [s for s in hub.seen if s[1] == PROBE]


def test_every_provider_nerva_knows_is_in_the_report_even_with_no_key_set(hub, capsys):
    code, check, rows = ask(capsys, hub)
    known = {("model", p.id) for p in list_profiles()}
    known |= {(e.kind, e.name) for e in integrations_catalog.entries()}
    assert known <= set(rows)
    assert hub.providers.requests == []
    assert {r["state"] for r in rows[("model", "ollama")]} == {"no_key_needed"}
    assert one(rows, "anthropic")["state"] == "not_configured"
    assert code == 0 and check["status"] == "skip" and check["reason"] == "none_configured"


def test_every_configured_provider_is_checked_or_named_with_the_reason_it_was_not(hub, monkeypatch, capsys):
    names = {n for e in integrations_catalog.entries() for n in e.keys}
    names |= {"OPENAI_API_KEY", "KREA_API_KEY", "ELEVENLABS_API_KEY", "FISH_AUDIO_API_KEY", "JARVIS_ROLE_VISION_KEY",
              "JARVIS_ROLE_VIDEO_KEY", "JARVIS_ROLE_APPROVAL_JUDGE_KEY", "JARVIS_VLM_KEY",
              "JARVIS_ROLE_VIDEO_FALLBACK_2_KEY", "NERVA_CODEX_IMAGE_OAUTH_TOKEN"}
    for name in names:
        monkeypatch.setenv(name, GOOD)
    code, _check, rows = ask(capsys, hub)
    flat = [row for group in rows.values() for row in group]
    assert code == 0, [r for r in flat if r["state"] == "failed"]
    for row in flat:
        assert row["state"] in ("working", "not_checkable", "no_key_needed", "not_configured", "same_key"), row
        if row["state"] == "not_checkable":
            assert len(row["message"]) > 20, row
    unset = {k for k, group in rows.items() if group[0]["state"] == "not_configured"}
    assert unset == {("model", "nous"), ("model", "nous-portal"), ("model", "chatgpt-plan")}       # signed in, not keyed
    # What is still only named: a key of several hosts, a role that is off.
    named = {k for k, group in rows.items() if group[0]["state"] == "not_checkable"}
    assert named == {("model", "alibaba"), ("model", "alibaba-cn"), ("model", "alibaba-coding-plan"),
                     ("model", "alibaba-token-plan"), ("image", "codex"), ("role", "vision"), ("role", "video"), ("role", "approval_judge")}
    # One key that two rows read is asked about once, and said to be the other row's.
    same = {k for k, group in rows.items() if group[0]["state"] == "same_key"}
    assert same == {("video", "xai"), ("video", "deepinfra"), ("model", "openai-compatible")}
    assert one(rows, "xai", "video")["message"].startswith("The same key")
    asked = [(str(r.url), host_of(r), carried(r)) for r in hub.providers.requests]
    assert len(asked) == len(set(asked))
    assert [r["key_name"] for r in rows[("role", "video")]] == [
        "JARVIS_ROLE_VIDEO_KEY", "JARVIS_ROLE_VIDEO_FALLBACK_2_KEY"]
    shown = {row["key_name"] for row in flat}
    spare = {n for p in list_profiles() for n in p.env_vars if shown & set(p.env_vars)}      # another name of one key
    assert names <= shown | spare, names - shown - spare
    assert {("image", "krea"), ("voice", "elevenlabs"), ("voice", "fish-audio"), ("role", "vision")} <= set(rows)


CHECKED = [       # table, provider, variable, the address, what a wrong key gets there
    ("model", "huggingface", "HF_TOKEN", "GET https://huggingface.co/api/whoami-v2", 401),
    ("model", "novita", "NOVITA_API_KEY", "GET https://api.novita.ai/openapi/v1/billing/balance/detail", 401),
    ("model", "ollama-cloud", "OLLAMA_API_KEY", "GET https://ollama.com/api/balance", 401),
    ("model", "commandcode", "COMMANDCODE_API_KEY", "GET https://api.commandcode.ai/alpha/whoami", 401),
    ("model", "kilocode", "KILOCODE_API_KEY", "POST https://api.kilo.ai/api/gateway/auto-routing/preview", 401),
    ("model", "nvidia", "NVIDIA_API_KEY", "POST https://api.ngc.nvidia.com/v3/keys/get-caller-info", 401),
    ("model", "alibaba-coding-plan-cn", "ALIBABA_CODING_PLAN_CN_API_KEY",
     "POST https://coding.dashscope.aliyuncs.com/v1/chat/completions", 401),
    ("search", "tavily", "TAVILY_API_KEY", "GET https://api.tavily.com/usage", 401),
    ("search", "exa", "EXA_API_KEY", "GET https://api.exa.ai/monitors", 401),
    ("search", "parallel", "PARALLEL_API_KEY", "GET https://api.parallel.ai/v1/monitors", 401),
    ("search", "brave-free", "BRAVE_SEARCH_API_KEY", "GET https://api.search.brave.com/res/v1/web/search", 422),
    ("video", "fal", "FAL_KEY", "GET https://api.fal.ai/v1/models", 401),
    ("image", "krea", "KREA_API_KEY", "GET https://api.krea.ai/jobs", 401),
    ("voice", "elevenlabs", "ELEVENLABS_API_KEY", "GET https://api.elevenlabs.io/v1/user", 401),
    ("voice", "fish-audio", "FISH_AUDIO_API_KEY", "GET https://api.fish.audio/wallet/self/api-credit", 401),
]


@pytest.mark.parametrize("key", [GOOD, BAD])
def test_each_provider_with_no_judging_model_list_has_its_own_free_check(hub, monkeypatch, capsys, key):
    """Hugging Face, NVIDIA and others list their models to anyone, and a search, image or
    voice service has no such list: a wrong key must still read as refused, with the fix."""
    for _table, _provider, name, _where, _status in CHECKED:
        monkeypatch.setenv(name, key)
    code, check, rows = ask(capsys, hub)
    asked = [f"{r.method} https://{host_of(r)}{r.url.path}" for r in hub.providers.requests]
    assert sorted(asked) == sorted(where for *_rest, where, _status in CHECKED)       # once each, and no other
    for table, provider, name, _where, status in CHECKED:
        row = one(rows, provider, table)
        if key == GOOD:
            assert (row["state"], row["verdict"]) == ("working", "ok"), row
        else:
            assert (row["state"], row["verdict"], row["status_code"]) == ("failed", "auth_failed", status), row
            assert name in row["action"]
    assert (code, check["reason"]) == ((0, f"working:{len(CHECKED)}") if key == GOOD else (1, f"failing:{len(CHECKED)}"))
    for request in hub.providers.requests:
        # Nothing that could be generated, searched or billed: no body but {} (or NVIDIA's key field).
        assert request.content in (b"", b"{}") or request.content == b"credentials=" + key.encode()
        assert "q" not in request.url.params and key not in str(request.url)


@pytest.mark.parametrize(("name", "table", "provider", "host", "answer", "state"), [
    # A key limited to speech is known to the service, which says so.
    ("ELEVENLABS_API_KEY", "voice", "elevenlabs", "api.elevenlabs.io", (401, "missing_permissions"), "working"),
    # Denied without saying that the key is wrong: neither working nor failed.
    ("ELEVENLABS_API_KEY", "voice", "elevenlabs", "api.elevenlabs.io", (401, "quota"), "unverified"),
    ("FISH_AUDIO_API_KEY", "voice", "fish-audio", "api.fish.audio", (401, "Unauthorized"), "unverified"),
    ("EXA_API_KEY", "search", "exa", "api.exa.ai", 403, "unverified"),
    ("HF_TOKEN", "model", "huggingface", "huggingface.co", 403, "unverified"),
    # The address moved, or is busy.
    ("KREA_API_KEY", "image", "krea", "api.krea.ai", 404, "unverified"),
    ("FAL_KEY", "video", "fal", "api.fal.ai", 429, "unverified"),
    ("NOVITA_API_KEY", "model", "novita", "api.novita.ai", 500, "failed"),
    # An account read that this key may not make.
    ("TAVILY_API_KEY", "search", "tavily", "api.tavily.com",
     lambda r: httpx.Response(401, json={"error": "Missing scopes: usage.read"}), "unverified"),
])
def test_a_check_says_failed_only_when_the_service_refused_the_key(
        hub, monkeypatch, name, table, provider, host, answer, state):
    monkeypatch.setenv(name, BAD)
    hub.providers.answers[host] = answer
    row = one(read(hub), provider, table)
    assert row["state"] == state, row
    if state != "working":
        assert row["verdict"] != "auth_failed" and row["action"]


def _json(status, body):
    return lambda r: httpx.Response(status, json=body)


def _page(status):
    return lambda r: httpx.Response(status, html="<html><h1>HTTP Status - Bad Request: no model, no q</h1></html>")


INVALID_PATH = {"error": "Invalid path", "error_type": "invalid_path",      # Kilo, for a route it does not have
                "message": "This endpoint only accepts the paths `/messages`, `/models/<model>`; one is required."}
NO_TOKEN = {"error": {"code": "VALIDATION", "status": 422, "meta": {"errors": [
    {"loc": ["header", "x-subscription-token"], "msg": "Field required", "type": "missing"}]}}}


@pytest.mark.parametrize(("name", "table", "provider", "host", "answer"), [
    ("KILOCODE_API_KEY", "model", "kilocode", "api.kilo.ai", _json(400, INVALID_PATH)),
    ("KILOCODE_API_KEY", "model", "kilocode", "api.kilo.ai", _json(400, NO_MODEL)),
    ("KILOCODE_API_KEY", "model", "kilocode", "api.kilo.ai", _page(400)),
    ("KILOCODE_API_KEY", "model", "kilocode", "api.kilo.ai", _json(200, {"ok": True})),
    ("ALIBABA_CODING_PLAN_CN_API_KEY", "model", "alibaba-coding-plan-cn", "coding.dashscope.aliyuncs.com", _page(400)),
    ("ALIBABA_CODING_PLAN_CN_API_KEY", "model", "alibaba-coding-plan-cn", "coding.dashscope.aliyuncs.com",
     _json(400, INVALID_PATH)),
    ("ALIBABA_CODING_PLAN_CN_API_KEY", "model", "alibaba-coding-plan-cn", "coding.dashscope.aliyuncs.com",
     _json(422, {"error": "Bad Request"})),
    ("BRAVE_SEARCH_API_KEY", "search", "brave-free", "api.search.brave.com", _json(422, NO_TOKEN)),
    ("BRAVE_SEARCH_API_KEY", "search", "brave-free", "api.search.brave.com", _page(422)),
])
def test_an_empty_request_proves_a_key_only_when_it_is_turned_down_for_being_empty(
        hub, monkeypatch, name, table, provider, host, answer):
    """A 400 or 422 by itself says nothing about the key: a revoked one must not read as working."""
    monkeypatch.setenv(name, BAD)
    hub.providers.answers[host] = answer
    row = one(read(hub), provider, table)
    assert (row["state"], row["verdict"]) == ("unverified", "not_proven"), row


@pytest.mark.parametrize("says", [
    "you must provide a model parameter", 'Required parameter "model" missing from request.',
    "[] is too short - 'messages'", "messages is required"])
def test_each_way_alibaba_names_the_missing_field_shows_that_it_took_the_key(hub, monkeypatch, says):
    monkeypatch.setenv("ALIBABA_CODING_PLAN_CN_API_KEY", GOOD)
    hub.providers.answers["coding.dashscope.aliyuncs.com"] = _json(
        400, {"error": {"message": says, "type": "invalid_request_error", "param": None}})
    assert one(read(hub), "alibaba-coding-plan-cn")["state"] == "working"


def test_an_accepted_brave_key_says_that_its_plan_was_not_checked(hub, monkeypatch, capsys):
    """Brave gives the same answer to a key of its Answers or Autosuggest plan, which cannot search."""
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", GOOD)
    code, printed = run(capsys, hub.env, "--providers")
    line = printed[printed.index("[ok  ] Brave"):].splitlines()
    assert code == 0 and "accepted the key" in line[0] and "Search plan" in line[1]


@pytest.mark.parametrize(("name", "table", "provider", "host"), [
    ("DEEPSEEK_API_KEY", "model", "deepseek", "api.deepseek.com"),
    ("KREA_API_KEY", "image", "krea", "api.krea.ai")])
def test_a_web_page_is_not_a_providers_yes(hub, monkeypatch, name, table, provider, host):
    monkeypatch.setenv(name, BAD)
    hub.providers.answers[host] = lambda r: httpx.Response(200, html="<!doctype html><title>Sign in</title>")
    row = one(read(hub), provider, table)
    assert (row["state"], row["verdict"]) == ("unverified", "no_listing"), row


# ── a key that may answer messages but not list models ───────────────────────────

#: OpenAI's answer to a restricted key without "Models: Read" (as its users posted it).
NO_SCOPE = ("You have insufficient permissions for this operation. Missing scopes: api.model.read. Check that you "
            "have the correct role in your organization (Reader, Writer, Owner) and project (Viewer, Member, "
            "Owner), and if you're using a restricted API key, that it has the necessary scopes.")
XAI_DENIED = "The caller does not have permission to execute the specified operation"


@pytest.mark.parametrize(("name", "provider", "host", "status", "body"), [
    ("OPENAI_API_KEY", "openai-responses", "api.openai.com", 403, {"error": NO_SCOPE}),
    ("OPENAI_API_KEY", "openai-responses", "api.openai.com", 403, {"error": {"message": NO_SCOPE, "code": None}}),
    ("OPENAI_API_KEY", "openai-responses", "api.openai.com", 401, {"error": {"message": NO_SCOPE, "code": None}}),
    ("XAI_API_KEY", "xai", "api.x.ai", 403, {"code": XAI_DENIED, "error": "no access to this endpoint"}),
    ("ANTHROPIC_API_KEY", "anthropic", "api.anthropic.com", 403, {"type": "error", "error": {
        "type": "permission_error", "message": "Your API key does not have permission to use the specified resource"}}),
])
def test_a_key_that_may_not_list_models_is_not_a_failed_key(
        hub, monkeypatch, capsys, name, provider, host, status, body):
    monkeypatch.setenv(name, GOOD)
    hub.providers.answers[host] = _json(status, body)
    code, check, rows = ask(capsys, hub)
    row = one(rows, provider)
    assert (row["state"], row["verdict"], row["working"]) == ("unverified", "listing_denied", False), row
    assert (code, check["status"], check["reason"]) == (0, "warn", "unverified:1")
    assert "may not list models" in row["message"] and "first message" in row["action"]
    assert "plan" not in row["action"] and "new key" not in row["action"]


@pytest.mark.parametrize(("name", "provider", "host", "status", "body"), [
    ("XAI_API_KEY", "xai", "api.x.ai", 403, {"code": XAI_DENIED, "error": "Your team is out of credits."}),
    ("XAI_API_KEY", "xai", "api.x.ai", 403, {"code": XAI_DENIED, "error": "Your API key is blocked."}),
    ("GEMINI_API_KEY", "gemini", "generativelanguage.googleapis.com", 403, {"error": {
        "status": "PERMISSION_DENIED", "message": "Your API key was reported as leaked."}}),
    ("OPENAI_API_KEY", "openai-responses", "api.openai.com", 403, {"error": {
        "code": "unsupported_country_region_territory", "message": "Country, region, or territory not supported"}}),
    ("GEMINI_API_KEY", "gemini", "generativelanguage.googleapis.com", 403, {"error": {
        "code": 403, "status": "PERMISSION_DENIED", "message": "The caller does not have permission"}}),
    ("ANTHROPIC_API_KEY", "anthropic", "api.anthropic.com", 403, {"error": "PROVIDER-BODY-SENTINEL"}),
])
def test_a_403_about_the_whole_key_or_account_is_still_a_failure(
        hub, monkeypatch, name, provider, host, status, body):
    monkeypatch.setenv(name, BAD)
    hub.providers.answers[host] = _json(status, body)
    row = one(read(hub), provider)
    assert (row["state"], row["verdict"]) == ("failed", "forbidden"), row
    assert "plan or permission" in row["action"] and "on purpose" in row["action"]


def test_a_page_that_mentions_permissions_is_not_the_providers_word(hub, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", BAD)
    hub.providers.answers["api.openai.com"] = lambda r: httpx.Response(403, html=f"<p>{NO_SCOPE}</p>")
    assert one(read(hub), "openai-responses")["verdict"] == "forbidden"


def test_a_route_on_a_key_that_may_not_list_models_stays_usable(providers, monkeypatch):
    import asyncio

    from agents.core.routers import integrations_setup, onboarding

    monkeypatch.setenv("OPENAI_API_KEY", GOOD)
    providers.answers["api.openai.com"] = _json(403, {"error": NO_SCOPE})
    settings_db.put_category("llm", {"compatible_provider": "openai-responses"})
    backend = object()
    router = SimpleNamespace(
        _claude_backend=None, _gemini_backend=None, _anthropic_pool=None, _gemini_pool=None, active_model="gpt",
        _compatible_backend=SimpleNamespace(api_key=GOOD), select_backend=lambda *a: (backend, "gpt", "cloud-compatible"))

    async def inventory(**kwargs):
        return {"configured_model": None, "resident_models": [], "residency_state": "offline", "providers": []}

    monkeypatch.setattr(onboarding, "get_local_model_inventory", inventory)
    monkeypatch.setattr(onboarding, "_selected_provider", lambda *a: "openai-responses")
    monkeypatch.setattr(onboarding, "get_orch", lambda: SimpleNamespace(llm_router=router))
    block = asyncio.run(onboarding._model_snapshot())
    assert (block["ready"], block["reason"]) == (True, "cloud_listing_denied")
    assert block["reason"] in onboarding.MODEL_READINESS_REASONS
    assert "may not list" in integrations_setup._MODEL_SAYS["listing_denied"]


@pytest.mark.parametrize("role", ["vision", "video"])
def test_a_roles_key_that_may_not_list_models_is_not_a_failed_key(hub, monkeypatch, role):
    name, setup = ROLES[role]
    for key, value in {**setup, name: GOOD}.items():
        monkeypatch.setenv(key, value)
    hub.providers.answers["role.example"] = _json(403, {"error": NO_SCOPE})
    row = one(read(hub), role, "role")
    assert (row["state"], row["verdict"]) == ("unverified", "listing_denied") and "may not list" in row["message"]


# ── one key, one question ────────────────────────────────────────────────────────

@pytest.mark.parametrize(("chosen", "asks", "same"), [
    ("", "openai-responses", "openai-compatible"),
    ("openai-compatible", "openai-compatible", "openai-responses")])
def test_one_openai_key_is_asked_about_once_and_counted_once(hub, monkeypatch, capsys, chosen, asks, same):
    if chosen:
        settings_db.put_category("llm", {"compatible_provider": chosen})
    monkeypatch.setenv("OPENAI_API_KEY", BAD)
    code, check, rows = ask(capsys, hub)
    assert [f"{host_of(r)}{r.url.path}" for r in hub.providers.requests] == ["api.openai.com/v1/models"]
    assert (code, check["reason"]) == (1, "failing:1")
    assert one(rows, asks)["state"] == "failed"
    twin = one(rows, same)
    assert twin["state"] == "same_key" and one(rows, asks)["display_name"] in twin["message"]
    monkeypatch.setenv("OPENAI_API_KEY", GOOD)
    code, check, _rows = ask(capsys, hub)
    assert (code, check["status"], check["reason"]) == (0, "ok", "working:1")          # not "not judged"


def test_a_busy_key_check_never_holds_the_turns_of_that_key(providers, monkeypatch):
    """An account read allows a few requests a minute; its 429 must not block the chat."""
    import asyncio

    providers.answers["ollama.com"] = lambda r: httpx.Response(429, headers={"retry-after": "3600"})
    monkeypatch.setenv("OLLAMA_API_KEY", GOOD)
    assert asyncio.run(provider_probe.probe("ollama-cloud"))["verdict"] == "rate_limited"
    providers.answers.clear()

    async def turn():
        async with egress.llm_async_client("ollama-cloud") as client:
            return await client.post("https://ollama.com/v1/chat/completions", json={},
                                     headers={"Authorization": f"Bearer {GOOD}"})

    assert asyncio.run(turn()).status_code == 200


def test_a_key_check_can_reach_only_its_own_address(providers, monkeypatch):
    """The pin follows the check: Hugging Face says whose key it is on another host of its own."""
    import asyncio

    monkeypatch.setattr(hermes_profiles, "_resolve", lambda host, mode="public": ([], "private address"))
    monkeypatch.setenv("HF_TOKEN", GOOD)
    assert asyncio.run(provider_probe.probe("huggingface"))["working"] is False
    assert providers.requests == []


# ── a key that no request can carry ──────────────────────────────────────────────

BROKEN = "synthetic\u2026key"


@pytest.mark.parametrize("key", [BROKEN, "synthetic-\u201dkey", "synthetic\x7fkey", "synthetic\nkey"])
def test_a_key_with_a_pasted_character_is_named_as_that_and_not_sent(
        hub, monkeypatch, capsys, key):
    broken = [("model", "deepseek", "DEEPSEEK_API_KEY"), ("model", "anthropic", "ANTHROPIC_API_KEY"),
              ("model", "nvidia", "NVIDIA_API_KEY"), ("search", "tavily", "TAVILY_API_KEY"),
              ("video", "fal", "FAL_KEY"), ("voice", "elevenlabs", "ELEVENLABS_API_KEY")]
    for _table, _provider, name in broken:
        monkeypatch.setenv(name, key)
    code, _check, rows = ask(capsys, hub)
    assert code == 1
    for table, provider, name in broken:
        row = one(rows, provider, table)
        assert (row["state"], row["verdict"]) == ("failed", "malformed_key"), row
        assert "character" in row["message"] and "not sent" in row["message"] and name in row["action"]
        assert "synthetic" not in json.dumps(row)
    assert hub.providers.requests == []


def test_a_key_with_a_pasted_character_is_refused_when_it_is_saved(providers):
    with pytest.raises(ValueError, match="character"):
        integration_keys.set_key("DEEPSEEK_API_KEY", BROKEN, owner="model.deepseek")
    assert integration_keys.status("DEEPSEEK_API_KEY")["set"] is False


def test_the_hub_says_why_it_did_not_save_a_key(hub):
    path = "/api/admin/integrations/model.deepseek/key"
    reply = hub.client.put(path, json={"value": BROKEN}, headers={"X-Admin-Token": ADMIN})
    assert reply.status_code == 422 and reply.json()["error"] == "invalid_key"
    assert "character that no key has" in reply.json()["detail"] and "synthetic" not in reply.text
    reply = hub.client.put("/api/admin/channels/telegram/secret", headers={"X-Admin-Token": ADMIN},
                           json={"name": "TELEGRAM_BOT_TOKEN", "value": BROKEN})
    assert reply.status_code == 422 and reply.json()["error"] == "invalid_value"
    assert "character that no key has" in reply.json()["detail"] and "synthetic" not in reply.text


def test_the_readiness_check_does_not_run_on_a_key_that_cannot_be_sent(providers, monkeypatch):
    import asyncio

    from agents.core.routers import integrations_setup, onboarding

    monkeypatch.setenv("DEEPSEEK_API_KEY", BROKEN)
    assert asyncio.run(provider_probe.probe("deepseek"))["verdict"] == "malformed_key"
    assert provider_probe.last("deepseek") is None and providers.requests == []
    assert "cloud_malformed_key" in onboarding.MODEL_READINESS_REASONS
    assert onboarding._CLOUD_READY.get("malformed_key", False) is False
    assert set(provider_probe.VERDICTS) <= set(integrations_setup._MODEL_SAYS)


def test_a_fault_of_the_hub_is_not_reported_as_the_providers_answer(hub, monkeypatch, capsys):
    async def broken(*args, **kwargs):
        raise RuntimeError(GOOD)

    monkeypatch.setattr(provider_probe, "probe", broken)
    monkeypatch.setattr(provider_report, "_ask_service", broken)
    monkeypatch.setenv("XAI_API_KEY", GOOD)
    monkeypatch.setenv("EXA_API_KEY", GOOD)
    _code, _check, rows = ask(capsys, hub)
    for row in (one(rows, "xai"), one(rows, "exa", "search")):
        assert (row["state"], row["verdict"]) == ("failed", "error")
        assert "the hub could not run this check" in row["message"] and "answered" not in row["message"]


def test_a_key_that_several_hosts_read_goes_only_to_the_provider_the_owner_chose(hub, monkeypatch, capsys):
    monkeypatch.setenv("DASHSCOPE_API_KEY", GOOD)
    _code, _check, rows = ask(capsys, hub)
    assert hub.providers.requests == []
    row = one(rows, "alibaba-cn")
    assert row["state"] == "not_checkable" and "DASHSCOPE_API_KEY" in row["message"] and row["action"]
    settings_db.put_category("llm", {"compatible_provider": "alibaba"})
    _code, _check, rows = ask(capsys, hub)
    assert hub.providers.hosts() == ["dashscope-intl.aliyuncs.com"]
    assert one(rows, "alibaba")["state"] == "working" and one(rows, "alibaba-cn")["state"] == "not_checkable"


def test_a_gateway_key_never_reaches_openai_and_an_open_gateway_proves_nothing(hub, monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", GOOD)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://gateway.example/v1")
    hub.providers.answers["gateway.example"] = 200                          # answers whoever asks
    _code, _check, rows = ask(capsys, hub)
    assert set(hub.providers.hosts()) == {"gateway.example"}
    assert one(rows, "openai-responses")["state"] == "not_checkable"
    row = one(rows, "openai-compatible")
    assert row["state"] == "unverified" and row["verdict"] == "not_proven"
    bare = [r for r in hub.providers.requests if "authorization" not in r.headers]
    assert len(bare) == 1 and len(hub.providers.requests) == 2


def _down(request):
    raise httpx.ReadTimeout("slow", request=request)


@pytest.mark.parametrize(("keyless", "verdict"), [
    (401, "ok"), (403, "ok"),
    (lambda r: httpx.Response(400, json={"error": "No API key provided"}), "ok"),
    (400, "not_proven"), (200, "not_proven"), (429, "not_proven"), (500, "not_proven"), (404, "not_proven"),
    (lambda r: httpx.Response(302, headers={"location": "https://gateway.example/login"}), "not_proven"),
    (_down, "not_proven"),
])
def test_a_gateway_key_is_proven_only_by_a_plain_refusal_without_it(hub, monkeypatch, keyless, verdict):
    def gateway(request):
        if "authorization" in request.headers:
            return httpx.Response(200, json={"data": []})
        return keyless(request) if callable(keyless) else httpx.Response(keyless, json={"error": "busy"})

    monkeypatch.setenv("OPENAI_API_KEY", BAD)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://gateway.example/v1")
    hub.providers.answers["gateway.example"] = gateway
    row = one(read(hub), "openai-compatible")
    assert row["verdict"] == verdict
    if verdict == "not_proven":
        assert row["state"] == "unverified" and "without a key" in row["message"]


def test_a_key_for_another_endpoint_of_the_vendor_is_refused_before_it_is_sent(hub, monkeypatch, capsys):
    monkeypatch.setenv("KIMI_API_KEY", "sk-kimi-synthetic-0003")
    code, _check, rows = ask(capsys, hub)
    row = one(rows, "kimi-coding")
    assert code == 1 and row["verdict"] == "refused" and "KIMI_API_KEY" in row["action"]
    assert hub.providers.requests == []


@pytest.mark.parametrize(("answer", "verdict", "state", "says"), [
    (401, "auth_failed", "failed", "nerva config env-path"),
    (403, "forbidden", "failed", "plan or permission"),
    (402, "error", "failed", "credit"),
    (500, "error", "failed", "later"),
    (404, "no_listing", "unverified", "OPENROUTER_BASE_URL"),
    (429, "rate_limited", "unverified", "minute"),
    ("down", "unreachable", "failed", "network"),
])
def test_each_kind_of_failure_says_what_to_do(hub, monkeypatch, capsys, answer, verdict, state, says):
    def down(request):
        raise httpx.ConnectError("no route", request=request)

    monkeypatch.setenv("OPENROUTER_API_KEY", BAD)
    hub.providers.answers["openrouter.ai"] = down if answer == "down" else answer
    code, _check, rows = ask(capsys, hub)
    row = one(rows, "openrouter")
    assert (row["verdict"], row["state"]) == (verdict, state)
    assert says in row["action"]
    assert code == (1 if state == "failed" else 0)


def test_a_chosen_provider_with_no_key_is_a_failure_that_names_the_key(hub, capsys):
    settings_db.put_category("llm", {"compatible_provider": "deepseek"})
    code, _check, rows = ask(capsys, hub)
    row = one(rows, "deepseek")
    assert code == 1 and (row["state"], row["verdict"]) == ("failed", "not_configured")
    assert "DEEPSEEK_API_KEY" in row["action"]


def test_a_replaced_key_is_asked_about_again_at_once(hub, monkeypatch, capsys):
    monkeypatch.setenv("DEEPSEEK_API_KEY", BAD)
    assert one(ask(capsys, hub)[2], "deepseek")["state"] == "failed"
    monkeypatch.setenv("DEEPSEEK_API_KEY", GOOD)
    assert one(ask(capsys, hub)[2], "deepseek")["state"] == "working"


def test_a_key_saved_in_the_hud_is_replaced_in_the_hud(hub, monkeypatch, capsys):
    integration_keys.set_key("DEEPSEEK_API_KEY", BAD, owner="model.deepseek")
    row = one(ask(capsys, hub)[2], "deepseek")
    assert row["state"] == "failed" and "Integrations" in row["action"] and ".env" not in row["action"]


def test_an_administrators_key_sends_the_owner_to_the_administrator(hub, monkeypatch, capsys):
    monkeypatch.setenv("DEEPSEEK_API_KEY", BAD)
    monkeypatch.setattr(integration_keys, "admin_managed", lambda name: name == "DEEPSEEK_API_KEY")
    assert "administrator" in one(ask(capsys, hub)[2], "deepseek")["action"]


def test_one_provider_that_never_answers_does_not_hold_up_the_others(hub, monkeypatch, capsys):
    import asyncio

    monkeypatch.setattr(provider_report, "ROW_WAIT_SECONDS", 0.05)
    real = provider_probe.probe

    async def probe(provider, **kwargs):
        if provider == "gemini":
            await asyncio.sleep(1)
        if provider == "xai":
            raise RuntimeError(GOOD)
        return await real(provider, **kwargs)

    monkeypatch.setattr(provider_probe, "probe", probe)
    for name in ("GEMINI_API_KEY", "XAI_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.setenv(name, GOOD)
    _code, _check, rows = ask(capsys, hub)
    assert one(rows, "gemini")["verdict"] == "unreachable" and one(rows, "gemini")["state"] == "failed"
    assert one(rows, "xai")["verdict"] == "error"
    assert one(rows, "deepseek")["state"] == "working"


# ── signed-in providers and the owner's own endpoints ────────────────────────────

@pytest.mark.parametrize(("outcome", "state", "verdict"), [
    ({"models": [{"slug": "a"}]}, "working", "ok"),
    (chatgpt_connection.ConnectionError("provider_denied", 403), "failed", "auth_failed"),
    (chatgpt_connection.ConnectionError("reauthorization_required", 409), "failed", "auth_failed"),
    (chatgpt_connection.ConnectionError("provider_unavailable", 502), "failed", "unreachable"),
    (chatgpt_connection.ConnectionError("estop_engaged", 409), "not_checkable", "not_checkable"),
])
def test_a_connected_chatgpt_plan_is_checked_by_its_model_list(hub, monkeypatch, capsys, outcome, state, verdict):
    async def models():
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(chatgpt_connection, "_read", lambda: {"tokens": {"access": GOOD}})
    monkeypatch.setattr(chatgpt_connection, "models", models)
    row = one(ask(capsys, hub)[2], "chatgpt-plan")
    assert (row["state"], row["verdict"]) == (state, verdict)
    if state == "failed":
        assert row["action"]


@pytest.fixture
def nous(monkeypatch):
    """A stored Nous sign-in; ``nous.state`` is the store, ``nous.sent`` what the portal got."""
    from agents.core.llm import nous_auth, nous_models

    world = SimpleNamespace(answer=200, sent=[], own=True, usable=True, refresh=True, signed_in=True)

    def portal(request):
        world.sent.append(request)
        return httpx.Response(world.answer, json={"note": "PROVIDER-BODY-SENTINEL"})

    credentials = SimpleNamespace(profile="default", api_key=GOOD, portal_base_url="https://portal.nousresearch.com")
    monkeypatch.setattr(nous_auth, "NousAuthService", lambda: SimpleNamespace(
        status=lambda: {"authenticated": world.signed_in, "usable": world.usable, "has_refresh_token": world.refresh},
        peek_credentials=lambda: credentials,
        store=SimpleNamespace(read=lambda profile: {"access_token": GOOD if world.own else "other"})))
    monkeypatch.setattr(nous_models, "_checked", lambda credentials, validate: None)
    monkeypatch.setattr(nous_models, "_transport_factory", lambda: httpx.MockTransport(portal))
    return world


@pytest.mark.parametrize(("facts", "state", "asked"), [
    ({}, "working", 1),
    ({"answer": 401}, "failed", 1),
    ({"answer": 401, "own": False}, "unverified", 1),                       # an inference key, not the sign-in
    ({"answer": 429}, "unverified", 1),
    ({"usable": False}, "not_checkable", 0),                                # never renewed by a check
    ({"usable": False, "refresh": False}, "failed", 0),
    ({"signed_in": False, "usable": False, "refresh": False}, "not_configured", 0),
])
def test_a_nous_sign_in_is_asked_about_at_the_portal(hub, nous, facts, state, asked):
    vars(nous).update(facts)
    row = one(read(hub), "nous")
    assert row["state"] == state, row
    assert [f"{r.method} {r.url}" for r in nous.sent] == ["GET https://portal.nousresearch.com/api/oauth/account"] * asked
    if state == "failed":
        assert "again" in row["action"]


def test_the_codex_image_sign_in_is_read_as_its_own_backend_reads_it(hub, monkeypatch, capsys):
    import base64
    import time

    from agents.core.media_backends import codex_image

    def token(expiry):
        claims = {"https://api.openai.com/auth": {"chatgpt_account_id": "synthetic"}, "exp": int(expiry)}
        return f"h.{base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')}.{GOOD}"

    monkeypatch.setenv("NERVA_CODEX_IMAGE_OAUTH_TOKEN", token(time.time() + 3600))
    monkeypatch.setenv("NERVA_CODEX_IMAGE_OAUTH_BASE_URL", codex_image.BASE_URL)
    assert one(ask(capsys, hub)[2], "codex", "image")["state"] == "not_checkable"        # switched off
    monkeypatch.setenv("NERVA_CODEX_IMAGE_OAUTH_ENABLED", "true")
    assert one(ask(capsys, hub)[2], "codex", "image")["state"] == "working"
    (request,) = hub.providers.requests
    assert (request.method, host_of(request), request.url.path) == ("GET", "chatgpt.com", "/backend-api/codex/models")
    monkeypatch.setenv("NERVA_CODEX_IMAGE_OAUTH_TOKEN", token(time.time() - 10))
    row = one(ask(capsys, hub)[2], "codex", "image")
    assert row["state"] == "failed" and "expired" in row["message"] and len(hub.providers.requests) == 1


# ── a model role's own key, at its own address ───────────────────────────────────

ROLES = {
    "vision": ("JARVIS_ROLE_VISION_KEY", {
        "JARVIS_ROLE_VISION_PROVIDER": "openai-compatible", "JARVIS_ROLE_VISION_MODEL": "m",
        "JARVIS_ROLE_VISION_BASE_URL": "https://role.example/v1"}),
    "video": ("JARVIS_ROLE_VIDEO_KEY", {"JARVIS_ROLE_VIDEO_PROVIDER": "openai-compatible",
                                        "JARVIS_ROLE_VIDEO_MODEL": "m", "JARVIS_ROLE_VIDEO_ALLOW_REMOTE": "true",
                                        "JARVIS_ROLE_VIDEO_BASE_URL": "https://role.example/v1"}),
    "approval_judge": ("JARVIS_ROLE_APPROVAL_JUDGE_KEY", {
        "JARVIS_ROLE_APPROVAL_JUDGE_PROVIDER": "openai-compatible", "JARVIS_ROLE_APPROVAL_JUDGE_MODEL": "m",
        "JARVIS_ROLE_APPROVAL_JUDGE_ALLOW_REMOTE": "true",
        "JARVIS_ROLE_APPROVAL_JUDGE_BASE_URL": "https://role.example/v1"}),
}


def test_two_roles_with_one_key_at_one_address_ask_once_and_both_say_what_to_replace(hub, monkeypatch, capsys):
    for role in ("vision", "video"):
        name, setup = ROLES[role]
        for key, value in {name: BAD, **setup}.items():
            monkeypatch.setenv(key, value)
    code, check, rows = ask(capsys, hub)
    assert [f"{r.method} {r.url}" for r in hub.providers.requests if "authorization" in r.headers] == [
        "GET https://role.example/v1/models"]
    assert (code, check["reason"]) == (1, "failing:2")
    for role in ("vision", "video"):
        row = one(rows, role, "role")
        assert row["state"] == "failed" and ROLES[role][0] in row["action"]


@pytest.mark.parametrize("role", list(ROLES))
def test_a_roles_key_is_asked_about_at_the_roles_own_address_only(hub, monkeypatch, role):
    name, setup = ROLES[role]
    monkeypatch.setenv(name, GOOD)
    row = one(read(hub), role, "role")
    assert row["state"] == "not_checkable" and hub.providers.requests == []              # the role is not set up
    for key, value in setup.items():
        monkeypatch.setenv(key, value)
    row = one(read(hub), role, "role")
    assert (row["state"], row["key_name"]) == ("working", name), row
    assert {f"{r.method} {r.url}" for r in hub.providers.requests} == {"GET https://role.example/v1/models"}
    assert ["authorization" in r.headers for r in hub.providers.requests] == [True, False]
    monkeypatch.setenv(name, BAD)
    row = one(read(hub), role, "role")
    assert row["state"] == "failed" and name in row["action"]
    hub.providers.answers["role.example"] = 200                                          # an open list proves nothing
    assert one(read(hub), role, "role")["state"] == "unverified"
    # A role kept on this computer reaches nothing, for a check either.
    hub.providers.requests.clear()
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "true")
    assert one(read(hub), role, "role")["state"] == "not_checkable"
    assert hub.providers.requests == []


def test_a_role_at_the_providers_own_address_is_judged_by_that_providers_check(hub, monkeypatch):
    """OpenRouter lists its models to anyone; its key record is what judges the role's key."""
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://elsewhere.example/v1")            # not this role's
    monkeypatch.setenv("JARVIS_ROLE_VIDEO_KEY", BAD)
    for key, value in {"PROVIDER": "openrouter", "MODEL": "vendor/model", "ALLOW_REMOTE": "true",
                       "BASE_URL": "https://openrouter.ai/api/v1"}.items():
        monkeypatch.setenv(f"JARVIS_ROLE_VIDEO_{key}", value)
    row = one(read(hub), "video", "role")
    assert row["state"] == "failed", row
    assert [str(r.url) for r in hub.providers.requests] == ["https://openrouter.ai/api/v1/key"]


def test_the_owners_active_endpoint_is_checked_and_the_others_are_named(
        hub, service_fixture, monkeypatch, capsys):  # noqa: F811
    from agents.core.llm import custom_endpoints as metadata

    svc, _, _ = service_fixture
    hub.orch.custom_endpoint_service = svc
    for key in ("one", "two"):
        svc.create(key, key.title(), "http://127.0.0.1:1234/v1", "m", "bearer", "local", actor=owner())
        svc.credential_mutation(key, value=BAD, actor=owner())
    svc.activate("one", expected_revision=metadata.read_endpoint("one").revision,
                 expected_choice_epoch=metadata.read_choice().epoch,
                 acknowledge_unknown_price=True, actor=owner())
    real, sent, says = type(svc).validate, [], (401, {"error": "PROVIDER-BODY-SENTINEL"})

    def answer(request):
        sent.append(request)
        return httpx.Response(says[0], json=says[1])

    async def validate(self, key, *, actor, inner=None):
        return await real(self, key, actor=actor, inner=httpx.MockTransport(answer))

    monkeypatch.setattr(type(svc), "validate", validate)
    code, _check, rows = ask(capsys, hub)
    active, idle = one(rows, "custom:one", "endpoint"), one(rows, "custom:two", "endpoint")
    assert code == 1 and (active["state"], active["verdict"]) == ("failed", "auth_failed") and active["action"]
    assert idle["state"] == "not_checkable" and "not the endpoint in use" in idle["message"]
    assert [str(r.url) for r in sent] == ["http://127.0.0.1:1234/v1/models"]
    # Known to the endpoint, but not allowed this read: named, not failed.
    says = (403, {"error": NO_SCOPE})
    row = one(read(hub), "custom:one", "endpoint")
    assert (row["state"], row["verdict"]) == ("unverified", "listing_denied") and "may not list" in row["message"]


# ── when the hub cannot be asked ─────────────────────────────────────────────────

def test_a_signed_package_is_named_and_its_key_is_never_sent(hub, monkeypatch, capsys):
    from agents.core.llm.providers import install_service

    def choices(actor):
        return {"revision": 1, "choices": [
            {"provider": name, "model": model, "package_hash": digest * 64, "host": "cloud.invalid",
             "data_policy": "unknown", "active": False}
            for name, digest in (("signed-one", "a"), ("signed-two", "b")) for model in ("m1", "m2")]}

    packages = SimpleNamespace(
        selection_choices=choices,
        credential_status=lambda provider, digest, *, actor: {"configured": provider == "signed-one"})
    monkeypatch.setattr(install_service, "get_install_service", lambda orch: packages)
    assert not [k for k in ask(capsys, hub)[2] if k[0] == "package"]              # the feature is off
    monkeypatch.setenv("JARVIS_PROVIDER_PLUGINS", "true")
    code, check, rows = ask(capsys, hub)
    row = one(rows, "signed-one", "package")
    assert row["state"] == "not_checkable" and "only its own runtime may send its key" in row["message"]
    assert one(rows, "signed-two", "package")["state"] == "not_configured"
    assert (code, check["reason"], hub.providers.requests) == (0, "not_checkable:1", [])


def test_a_stopped_hub_is_a_named_failure_and_nothing_is_sent(providers, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", GOOD)
    env = {"NERVA_HUB_URL": "http://127.0.0.1:9", "JARVIS_ADMIN_TOKEN": ADMIN}
    code, printed = run(capsys, env, "--providers")
    assert code == 1 and re.search(r"\[FAIL\] provider_keys +hub_down", printed)
    assert "nerva config env --credentials" in printed                    # what can be read without the hub
    assert providers.requests == []


def test_another_machines_hub_is_never_sent_the_admin_token(hub, monkeypatch):
    sent = []
    env = {"NERVA_HUB_URL": "http://hub.example:8080", "JARVIS_ADMIN_TOKEN": ADMIN}
    ready = doctor.Check("readyz", doctor.OK, "ready")
    check = doctor.check_provider_keys(lambda *a, **k: sent.append(a), readyz=ready, env=env, enabled=True)
    assert (check.status, check.reason) == (doctor.FAIL, "local_hub_required") and sent == []


def test_a_refused_token_and_a_reply_that_is_not_ours_are_named(hub, capsys, monkeypatch):
    code, printed = run(capsys, {**hub.env, "JARVIS_ADMIN_TOKEN": "wrong"}, "--providers")
    assert code == 1 and re.search(r"\[FAIL\] provider_keys +needs_admin_token", printed)
    ready = doctor.Check("readyz", doctor.OK, "ready")
    for raw in (b"not json", b"[]", b'{"providers": 3}', b'{"providers": []}', b'{"providers": [{"verdict": "ok"}]}'):
        reply = SimpleNamespace(status=200, read=lambda *_: raw, close=lambda: None)  # noqa: B023
        check = doctor.check_provider_keys(lambda *a, **k: reply, readyz=ready, env=hub.env, enabled=True)  # noqa: B023
        assert (check.status, check.reason) == (doctor.FAIL, "malformed_reply"), raw


def test_the_doctor_knows_every_state_the_hub_reports():
    assert doctor.PROVIDER_STATES == provider_report.STATES


def test_only_the_owner_may_ask(hub, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", GOOD)
    assert hub.client.post(PROBE, json={"report": True}).status_code in (401, 403)
    assert hub.client.post(PROBE, json={"report": True}, headers={"X-User-Token": "guest"}).status_code in (401, 403)
    assert hub.providers.requests == []


def test_one_provider_can_be_asked_about_alone(hub, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEYS", f"{GOOD},{BAD}")
    monkeypatch.setenv("DEEPSEEK_API_KEY", GOOD)
    headers = {"X-Admin-Token": ADMIN}
    reply = hub.client.post(PROBE, json={"report": True, "provider": "anthropic"}, headers=headers).json()
    assert [(r["provider"], r["key_index"], r["state"]) for r in reply["providers"]] == [
        ("anthropic", 1, "working"), ("anthropic", 2, "failed")]
    assert set(hub.providers.hosts()) == {"api.anthropic.com"}
    assert hub.client.post(PROBE, json={"report": True, "provider": "nope"}, headers=headers).status_code == 404


# ── the shared probe no longer vouches for a key nobody looked at ────────────────

def test_a_public_model_list_is_not_proof_anywhere_the_probe_is_used(providers, monkeypatch):
    import asyncio

    from agents.core.routers import onboarding

    providers.answers["integrate.api.nvidia.com"] = lambda r: httpx.Response(200, json={"data": []})
    monkeypatch.setenv("NVIDIA_API_KEY", BAD)
    result = asyncio.run(provider_probe.probe("nvidia"))
    assert result["verdict"] == "auth_failed" and result["working"] is False
    # A route whose key was not proven stays runnable, and says so.
    assert onboarding._CLOUD_READY["not_proven"] is True
    assert "cloud_not_proven" in onboarding.MODEL_READINESS_REASONS


def test_the_offline_list_points_at_the_live_check(tmp_path):
    env = {"JARVIS_USER_HOME": str(tmp_path), "JARVIS_HOME": str(tmp_path / "data"), "JARVIS_TESTING": "1"}
    out = io.StringIO()
    ctx = nerva.Context(environ=env, out=out, err=io.StringIO(), client_factory=lambda _env: None)
    assert nerva.main(["config", "env", "--credentials"], context=ctx) == 0
    assert "nerva doctor --providers" in out.getvalue()
