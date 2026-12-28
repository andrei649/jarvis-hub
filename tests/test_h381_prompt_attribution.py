"""A synthetic prompt reaches the same loopback host the durable model ledger names."""

from __future__ import annotations

import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agents.core.llm.base import LMStudioBackend
from agents.core.observability.egress_monitor import (
    EGRESS_MONITOR,
    EgressLedgerStore,
    EgressMonitor,
    _persistable,
)


@pytest.mark.asyncio
async def test_physical_prompt_send_matches_persisted_destination(tmp_path, monkeypatch):
    root = tmp_path / "isolated-root"
    root.mkdir()
    monkeypatch.setenv("JARVIS_HOME", str(root))
    monkeypatch.delenv("JARVIS_MEMORY_DIR", raising=False)
    monkeypatch.delenv("JARVIS_PROFILE", raising=False)
    EGRESS_MONITOR.reset()
    received = []

    class Responder(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.path, json.loads(body)))
            response = json.dumps({"choices": [{"message": {"content": "synthetic answer"},
                                                "finish_reason": "stop"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Responder)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    backend = LMStudioBackend(f"http://127.0.0.1:{server.server_port}", trust_env=False)
    try:
        answer = await backend.generate(model="synthetic", prompt="H381-PROMPT-CANARY")
        assert answer == "synthetic answer"
        assert len(received) == 1 and received[0][0] == "/v1/chat/completions"
        assert any(message.get("content") == "H381-PROMPT-CANARY"
                   for message in received[0][1]["messages"])
        assert EGRESS_MONITOR.flush(10)
        row = next(item for item in EGRESS_MONITOR.snapshot()["recent"]
                   if item["plugin"] == "llm:lm-studio")
        assert (row["host"], row["method"], row["local"], row["allowed"]) == (
            "127.0.0.1", "POST", True, True)
        assert row["port"] == server.server_port
        assert row["origin"] in {"live", "restored"}
        restored = EgressLedgerStore(EGRESS_MONITOR._store.path).read("another-boot", None, 10)
        assert restored["recent"][0]["port"] == server.server_port
        assert restored["recent"][0]["origin"] == "restored"
    finally:
        await backend.aclose()
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
        EGRESS_MONITOR.reset()


def test_legacy_rows_have_unknown_port_and_bad_ports_are_discarded(tmp_path):
    db = tmp_path / "legacy.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, boot TEXT NOT NULL,"
                     " model INTEGER NOT NULL, ts TEXT NOT NULL, plugin TEXT NOT NULL,"
                     " host TEXT NOT NULL, method TEXT NOT NULL, allowed INTEGER NOT NULL,"
                     " local INTEGER NOT NULL, reason TEXT NOT NULL)")
        conn.execute("INSERT INTO events (boot, model, ts, plugin, host, method, allowed, local, reason)"
                     " VALUES ('old', 1, '2026-01-01', 'llm:local', '::1', 'POST', 1, 1, '')")
    conn.close()
    backup = tmp_path / "before-upgrade.db"
    backup.write_bytes(db.read_bytes())
    store = EgressLedgerStore(db)
    assert store.read("new", None, 10)["recent"][0]["port"] is None
    # Restoring an older ledger at the same path must run the upgrade again.
    backup.replace(db)
    assert store.read("new", None, 10)["recent"][0]["port"] is None
    event = {"ts": "2026-01-01", "plugin": "llm:local", "host": "::1",
             "method": "POST", "allowed": True, "local": True}
    for bad in (-1, 0, 65536, True, "443"):
        assert _persistable({**event, "port": bad})["port"] is None
    assert _persistable({**event, "port": 443})["port"] == 443
    store.append("before", {**event, "task": "review"})
    store.append("before", {**event, "task": "arbitrary private text"})
    store.close()
    restored = store.read("after", None, 10)["recent"]
    assert [r.get("task") for r in restored] == [None, "review", None]
    assert _persistable({**event, "task": "arbitrary private text"}).get("task") is None


def test_plugin_prompt_recorder_keeps_port_without_url_secrets(tmp_path, monkeypatch):
    from agents.core import http_client

    db = tmp_path / "plugin-egress.db"
    monitor = EgressMonitor(store=EgressLedgerStore(db))
    monkeypatch.setattr(http_client, "EGRESS_MONITOR", monitor)
    http_client._record_egress("cloud_llm", "127.0.0.1", "POST", allowed=True,
                               local=True, url="http://user:SECRET@127.0.0.1:39123/SECRET?q=SECRET")
    http_client._record_egress("cloud_llm", "::1", "POST", allowed=True,
                               local=True, url="https://[::1]/v1/chat")
    http_client._record_egress("cloud_llm", "127.0.0.1", "POST", allowed=False,
                               local=True, url="http://127.0.0.1:bad/v1/chat")
    http_client._record_egress("cloud_llm", "localhost", "POST", allowed=False,
                               local=True, url="http://localhost:0/v1/chat")
    assert monitor.flush(10)
    rows = EgressLedgerStore(db).read("another-boot", "cloud_llm", 10)["recent"]
    assert [(row["host"], row["port"]) for row in rows] == [
        ("localhost", None), ("127.0.0.1", None), ("::1", 443), ("127.0.0.1", 39123)]
    assert b"SECRET" not in db.read_bytes()
