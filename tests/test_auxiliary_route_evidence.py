"""H261: profile-selected auxiliary models leave evidence at the actual local route."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from agents.core import settings_db
from agents.core.llm import egress
from agents.core.llm.auxiliary_text import (
    btw_fork_budget_chars,
    prepare_local_auxiliary,
    resolve_btw_fork_budget,
)
from agents.core.llm.base import LMStudioBackend, OllamaBackend, is_backend_failure_reply
from agents.core.observability.egress_monitor import EgressMonitor
from agents.core.orchestrator import Orchestrator


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["lm-studio", "ollama"])
async def test_profile_auxiliary_routes_and_failed_attempt_are_local_and_ledgered(monkeypatch, tmp_path, provider):
    ollama = provider == "ollama"
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_initialized_for_path", None)
    settings_db.init_db(force=True)
    settings_db.put_category("llm", {"auxiliary_models": {
        "session_title": "synthetic-title-model", "review": "synthetic-review-model",
    }})
    monkeypatch.delenv("JARVIS_AUX_SESSION_TITLE_MODEL", raising=False)
    monkeypatch.delenv("JARVIS_AUX_REVIEW_MODEL", raising=False)
    ledger = EgressMonitor()
    monkeypatch.setattr(egress, "EGRESS_MONITOR", ledger)
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, body))
            prompt = body["prompt"] if ollama else body["messages"][-1]["content"]
            failed = prompt == "synthetic failed review"
            answer = ({"response": "local answer", "done": True} if ollama else
                      {"choices": [{"message": {"content": "local answer"}, "finish_reason": "stop"}]})
            encoded = json.dumps(answer if not failed else {"error": "synthetic failure"}).encode()
            self.send_response(503 if failed else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    backend_type = OllamaBackend if ollama else LMStudioBackend
    backend = backend_type(f"http://127.0.0.1:{server.server_port}", trust_env=False)
    if ollama:
        backend._context_windows["synthetic-review-model:latest:local"] = 8192

    class Router:
        active_model = "synthetic-primary-model"

        def __init__(self, local_backend):
            self.local_backend = local_backend
            self._backend = local_backend
            self._backend_name = provider

        @property
        def backend(self):
            pytest.fail("auxiliary call consulted the primary or remote route")

    orch = Orchestrator.__new__(Orchestrator)
    orch.llm_router = Router(backend)
    orch.get_setting = lambda _key, default=None: default
    try:
        assert await orch._session_titler()(system="title", prompt="synthetic title") == "local answer"
        assert await orch._review_llm("synthetic private review") == "local answer"
        assert is_backend_failure_reply(await orch._review_llm("synthetic failed review"))

        assert [path for path, _ in seen] == ["/api/generate" if ollama else "/v1/chat/completions"] * 3
        suffix = ":latest:local" if ollama else ""
        assert [body["model"] for _, body in seen] == [
            "synthetic-title-model" + suffix, "synthetic-review-model" + suffix, "synthetic-review-model" + suffix,
        ]
        assert all(body["stream"] is False for _, body in seen)
        assert orch.llm_router.active_model == "synthetic-primary-model"
        rows = ledger.snapshot()["recent"]
        assert len(rows) == 3
        assert [row["task"] for row in rows] == ["review", "review", "session_title"]
        assert all((row["plugin"], row["host"], row["port"], row["allowed"], row["local"])
                   == ("llm:" + provider, "127.0.0.1", server.server_port, True, True)
                   for row in rows)
        assert ledger.snapshot()["external_egress_total"] == 0
        if ollama:
            assert seen[1][1]["options"]["num_ctx"] == 8192
            monkeypatch.setenv("JARVIS_AUX_COMPRESSION_MODEL", "summary:q4")
            compress = prepare_local_auxiliary(orch.llm_router, "compression")
            await compress(system="summary", prompt="shorten", max_tokens=60, temperature=0)
            assert seen[-1][1]["stream"] and seen[-1][1]["model"] == "summary:q4:local"
            assert ledger.snapshot()["recent"][0]["task"] == "compression"
            await backend.generate(model="ordinary", prompt="unrelated")
            assert seen[-1][1]["model"] == "ordinary"
            assert ledger.snapshot()["recent"][0]["task"] is None
    finally:
        await backend.aclose()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.asyncio
async def test_side_question_probes_and_uses_the_same_ollama_context(monkeypatch):
    monkeypatch.setenv("JARVIS_AUX_ONESHOT_MODEL", "example:q4")
    backend = OllamaBackend(trust_env=False)
    await backend.aclose()
    router = SimpleNamespace(local_backend=backend, active_model="ordinary", _backend=backend, _backend_name="ollama")
    backend._context_windows["example:q4"] = 32768
    requests = []

    def respond(request):
        requests.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"parameters": "num_ctx 8192", "response": "ok"})

    async with httpx.AsyncClient(base_url=backend.base_url, transport=httpx.MockTransport(respond)) as client:
        backend.client = client
        budget = await resolve_btw_fork_budget(router)
        assert budget == btw_fork_budget_chars(router, window=8192)
        generate = prepare_local_auxiliary(router, "oneshot")
        await generate(system="", prompt="side question", max_tokens=20, temperature=0)
        assert [path for path, _ in requests] == ["/api/show", "/api/generate"]
        assert [body["model"] for _, body in requests] == ["example:q4:local"] * 2
        assert requests[1][1]["options"]["num_ctx"] == 8192
        assert backend.context_window("example:q4") == 32768
