"""The hub's key pools over a fake internet, for the H033 and H372 tests.

Real: the web app and its guards, the CLI, ``HybridRouter.detect()`` with the adapters it
builds, their HTTP clients with every hook, the encrypted store, the quota file, the Action
Kernel and the hash-chained audit log. Fake: only the transport under httpx, which answers by
the key a request carries, and the admin credential check.

The certificate store and the CLI's argument parser take a tenth and a third of a second to
build and are the same in every world, so they are built once.
"""
from __future__ import annotations

import asyncio
import functools
import io
import json
import re
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from agents import web
from agents.cli import nerva
from agents.cli.client import HubError
from agents.core import integration_keys, settings_db, tls_trust
from agents.core.llm import key_pools, quota
from agents.core.llm.hybrid_router import HybridRouter

#: One provider for each adapter with its own way to the wire, and the one a catalog may not list.
ADAPTERS = ("anthropic", "gemini", "openrouter", "openai-compatible", "deepinfra", "openai-responses", "xai",
            "deepseek")
ADMIN = {"X-Admin-Token": "pool-owner-only"}
BASE = "/api/llm/auth-profiles"
#: provider id -> (adapter family, a model its adapter takes)
MODELS = {
    "openrouter": "openai/gpt-4o-mini", "deepinfra": "meta-llama/Llama-3.3-70B-Instruct",
    "openai-compatible": "gpt-4o-mini", "openai-responses": "gpt-4.1", "xai": "grok-4.6", "deepseek": "deepseek-chat",
    "gemini": "gemini-2.5-flash", "anthropic": "claude-sonnet-4-5",
}
_parser = functools.cache(nerva.build_parser)
_certificates = functools.cache(tls_trust.trust_context)
_KEY_HEADERS = ("x-api-key", "x-goog-api-key", "authorization")


def key(name: str, provider: str = "") -> str:
    """A synthetic key, unlike any real one, whose first characters repeat across keys."""
    return f"{'AIza' if provider == 'gemini' else 'pool'}-synthetic-{name}-0123456789"


def key_of(request: httpx.Request) -> str:
    for name in _KEY_HEADERS:
        if request.headers.get(name):
            return request.headers[name].removeprefix("Bearer ")
    return ""


def _sse(*events) -> str:
    return "".join(f"data: {json.dumps(e) if not isinstance(e, str) else e}\n\n" for e in events)


class Wire:
    """Every request the hub sent off this machine; ``fail`` maps a key to a status or error."""

    def __init__(self):
        self.sent: list[httpx.Request] = []
        self.fail: dict = {}

    @property
    def keys(self) -> list[str]:
        return [key_of(r) for r in self.sent]

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.host in ("localhost", "127.0.0.1", "::1"):
            raise httpx.ConnectError("no local model", request=request)
        # A copy: a request sent again under another key is the same object with a new header.
        self.sent.append(httpx.Request(request.method, request.url, headers=request.headers, content=request.content))
        how = self.fail.get(key_of(request))
        if isinstance(how, dict):
            return httpx.Response(200, text=_sse(how), request=request)          # an error inside the stream
        if isinstance(how, int):
            return httpx.Response(how, json={"error": {"message": f"refused {key_of(request)}"}}, request=request)
        if how is not None:
            raise how("synthetic transport failure", request=request)
        return httpx.Response(200, request=request, **self._body(request))

    @staticmethod
    def _body(request) -> dict:
        path, body = request.url.path, json.loads(request.content or b"{}")
        stream = body.get("stream") is True
        if "generativelanguage" in request.url.host:
            row = {"candidates": [{"content": {"role": "model", "parts": [{"text": "hi"}]}, "finishReason": "STOP"}]}
            if path.endswith("cachedContents"):
                return {"json": {"name": "cachedContents/one"}}
            return {"text": _sse(row)} if "streamGenerateContent" in path else {"json": row}
        if path.endswith("/messages"):
            if stream:
                return {"text": _sse({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}},
                                     {"type": "message_stop"})}
            return {"json": {"content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn"}}
        if path.endswith("/responses"):
            item = {"type": "message", "role": "assistant", "id": "msg_1", "status": "completed",
                    "content": [{"type": "output_text", "text": "hi", "annotations": []}]}
            done = {"id": "resp_1", "status": "completed", "output": [item]}
            if stream:
                return {"headers": {"content-type": "text/event-stream"},
                        "text": _sse({"type": "response.output_text.delta", "delta": "hi"},
                                     {"type": "response.completed", "response": done})}
            return {"json": done}
        if stream:
            return {"headers": {"content-type": "text/event-stream"},
                    "text": _sse({"choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}]},
                                 {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}, "[DONE]")}
        return {"json": {"choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"},
                                      "finish_reason": "stop"}]}}


class HubOverTestClient:
    """The CLI's client, over the test app instead of a socket."""

    def __init__(self, http, headers):
        self.http, self.headers = http, headers

    def request(self, method, path, body=None, **_kw):
        got = self.http.request(method, path, headers=self.headers, **({} if body is None else {"json": body}))
        data = got.json() if got.content else None
        if got.status_code >= 400:
            raise HubError(got.status_code, str((data or {}).get("detail") or (data or {}).get("error")))
        return data

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body=None, **_kw):
        return self.request("POST", path, {} if body is None else body)


class World:
    def __init__(self, tmp_path, monkeypatch, wire):
        self.tmp, self.patch, self.wire = tmp_path, monkeypatch, wire
        self.settings: dict = {}
        self.http = TestClient(web.app)
        self.store_file = tmp_path / "security" / "secrets.enc"
        self.orch = None

    def start(self) -> HybridRouter:
        """Start (or restart) the hub's model router from what is on disk and in the environment."""
        if self.orch is not None:
            asyncio.run(self.orch.llm_router.aclose())
        router = HybridRouter()
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.security.audit import AuditLogger
        from agents.core.security.capability import CapabilityBroker, KillSwitch

        self.close_audit()
        self.orch = SimpleNamespace(
            llm_router=router, plugins={}, audit=AuditLogger(str(self.tmp / "audit.db")),
            kill_switch=KillSwitch(self.tmp / "kill.json"), capabilities=CapabilityBroker(),
            autonomy_policy=AutonomyPolicy(), intent_log=None)
        self.patch.setattr(web, "orch", self.orch)
        asyncio.run(router.detect())
        return router

    def close_audit(self):
        if self.orch is not None:
            self.orch.audit.close()

    def choose(self, provider: str) -> None:
        self.settings.update(compatible_provider=provider, compatible_model=MODELS[provider])

    def call(self, method: str, path: str = "", body=None, *, headers=ADMIN):
        return self.http.request(method, BASE + path, headers=headers, **({} if body is None else {"json": body}))

    def ok(self, method: str, path: str, body=None) -> dict:
        got = self.call(method, path, body)
        assert got.status_code == 200, got.text
        return got.json()

    def add(self, provider: str, value: str, **extra) -> str:
        return self.ok("POST", f"/{provider}/keys", {"value": value, **extra})["key_id"]

    def pool(self, provider: str) -> dict:
        """What the owner sees of one provider: its row of the list, without the other thirty."""
        return key_pools.overview(key_pools.live_pools(), provider)[provider]

    def states(self, provider: str) -> dict:
        return {row["key_id"]: row["state"] for row in self.pool(provider)["profiles"]}

    def backend(self, provider: str):
        router = self.orch.llm_router
        return {"gemini": router._gemini_backend, "anthropic": router._claude_backend}.get(
            provider, router._compatible_backend)

    def ask(self, provider: str, *, session: str | None = None, how: str = "generate") -> str:
        """One model call of the adapter the router built, in a conversation."""
        from agents.core.llm.provider_replay import replay_scope
        from agents.core.llm.request_context import session_scope

        backend, model = self.backend(provider), MODELS[provider]

        async def run():
            with session_scope(session), replay_scope():
                if how == "tool_turn":
                    return (await backend.generate_tool_turn(model, [{"role": "user", "content": "hello"}], [])).content
                if how == "stream":
                    return await backend.generate_stream(model, "hello", on_token=lambda _t: None)
                return await backend.generate(model, "hello")

        return asyncio.run(run())

    def cli(self, *argv, typed: str = "", headers=ADMIN, environ=None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        ctx = nerva.Context(environ=environ or {}, out=out, err=err, inp=io.StringIO(typed),
                            client_factory=lambda _env: HubOverTestClient(self.http, headers))
        code = nerva.main(["auth", *argv], context=ctx)
        return code, out.getvalue(), err.getvalue()

    def on_disk(self) -> str:
        """Every byte the hub wrote under its data folder, for a search for a key."""
        return "\n".join(p.read_bytes().decode("latin-1") for p in sorted(self.tmp.rglob("*")) if p.is_file())


@functools.cache
def _fresh_settings() -> bytes:
    """The settings of a hub that was started once, as the running test module points at them."""
    settings_db.init_db(force=True)
    conn = settings_db.get_conn()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return settings_db.DB_PATH.read_bytes()


@pytest.fixture
def world(tmp_path, monkeypatch):
    import agents.core.http_client as http_client

    names = {n for p in key_pools.pooled_profiles() for n in (*p.env_vars, p.auth_env, f"{p.auth_env}S")}
    names |= {re.sub("^JARVIS_", "NERVA_", n) for n in names}
    for name in names:
        monkeypatch.setenv(name, "")            # recorded, so whatever a test sets is undone
        monkeypatch.delenv(name)
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(nerva, "build_parser", _parser)
    monkeypatch.setattr(tls_trust, "trust_context", _certificates)
    integration_keys.reset_for_tests()
    monkeypatch.setattr(integration_keys, "_store_path", lambda: tmp_path / "security" / "secrets.enc")
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    monkeypatch.setattr(web, "_admin_configured", lambda: True)
    monkeypatch.setattr(web, "_admin_credential_ok", lambda token: token == ADMIN["X-Admin-Token"])
    monkeypatch.setattr(http_client, "host_is_local", lambda host: host in ("localhost", "127.0.0.1", "::1"))
    (tmp_path / "settings.db").write_bytes(_fresh_settings())
    monkeypatch.setattr(settings_db, "_initialized", True)       # that file is what this code makes
    monkeypatch.setattr(settings_db, "_initialized_for_path", settings_db._db_path_key())
    wire = Wire()

    async def send(_self, request):
        await request.aread()
        return wire.answer(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    quota.set_store(quota.QuotaStore(tmp_path / "quota.db"))
    made = World(tmp_path, monkeypatch, wire)
    monkeypatch.setattr(HybridRouter, "_admin_setting",
                        staticmethod(lambda name, default: made.settings.get(name, default)))
    from agents.core import integrations_catalog

    monkeypatch.setattr(integrations_catalog, "_selected_compatible",
                        lambda: made.settings.get("compatible_provider", ""))
    yield made
    if made.orch is not None:
        asyncio.run(made.orch.llm_router.aclose())
        made.close_audit()
    quota.set_store(None)
    integration_keys.reset_for_tests()
