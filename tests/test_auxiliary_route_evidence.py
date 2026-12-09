"""H261: profile-selected auxiliary models leave evidence at the actual local route."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agents.core import settings_db
from agents.core.llm import egress
from agents.core.llm.base import LMStudioBackend, is_backend_failure_reply
from agents.core.observability.egress_monitor import EgressMonitor
from agents.core.orchestrator import Orchestrator


@pytest.mark.asyncio
async def test_profile_auxiliary_routes_and_failed_attempt_are_local_and_ledgered(monkeypatch, tmp_path):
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
            failed = body["messages"][-1]["content"] == "synthetic failed review"
            answer = {"choices": [{"message": {"content": "local answer"}, "finish_reason": "stop"}]}
            encoded = json.dumps(answer if not failed else {"error": "synthetic failure"}).encode()
            self.send_response(503 if failed else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    backend = LMStudioBackend(f"http://127.0.0.1:{server.server_port}", trust_env=False)

    class Router:
        active_model = "synthetic-primary-model"

        def __init__(self, local_backend):
            self.local_backend = local_backend
            self._backend = local_backend
            self._backend_name = "lm-studio"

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

        assert [path for path, _ in seen] == ["/v1/chat/completions"] * 3
        assert [body["model"] for _, body in seen] == [
            "synthetic-title-model", "synthetic-review-model", "synthetic-review-model",
        ]
        assert all(body["stream"] is False for _, body in seen)
        assert orch.llm_router.active_model == "synthetic-primary-model"
        rows = ledger.snapshot()["recent"]
        assert len(rows) == 3
        assert [row["task"] for row in rows] == ["review", "review", "session_title"]
        assert all((row["plugin"], row["host"], row["port"], row["allowed"], row["local"])
                   == ("llm:lm-studio", "127.0.0.1", server.server_port, True, True)
                   for row in rows)
        assert ledger.snapshot()["external_egress_total"] == 0
    finally:
        await backend.aclose()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
