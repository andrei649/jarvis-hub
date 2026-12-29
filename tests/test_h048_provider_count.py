"""H048 — Nerva's token estimate beside the count of the provider, for the same request.

One hub talks to a loopback model server that counts what it received in its own way. Each chat
turn is a real one; the comparison is read where a person reads it: the context meter's route,
``/context`` in a chat and ``nerva prompt-size`` in a terminal.
"""

from __future__ import annotations

import io
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from agents.cli import nerva
from agents.core import checkpoint, settings_db, token_calibration
from agents.core.llm.tokenizer import estimate_tokens
from agents.core.llm.tool_protocol import TokenUsage
from agents.core.token_calibration import TokenCalibration

OWNER = {"X-Admin-Token": "h048-owner"}


class CountingServer:
    """An OpenAI-compatible server. ``count(body)`` is its own count of the prompt, None when it
    reports no usage at all."""

    def __init__(self):
        self.requests: list[tuple[dict, int | None]] = []
        self.factor: float | None = 1.0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, data, kind="application/json"):
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._send(json.dumps({"data": [{"id": "local-model"}], "models": []}).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                counted = None if outer.factor is None else round(outer.factor * size(body))
                outer.requests.append((body, counted))
                usage = {} if counted is None else {"usage": {"prompt_tokens": counted, "completion_tokens": 2}}
                message = {"role": "assistant", "content": "It is on the shelf."}
                if body.get("stream"):
                    chunk = {"choices": [{"index": 0, "delta": message, "finish_reason": "stop"}], **usage}
                    return self._send(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode(), "text/event-stream")
                return self._send(json.dumps({"choices": [{"index": 0, "message": message, "finish_reason": "stop"}], **usage}).encode())

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def size(body: dict) -> int:
    """The words of the request as the server got it, counted apart from the hub."""
    rows = [{"role": row["role"], "content": row.get("content") or ""} for row in body["messages"]]
    return estimate_tokens(json.dumps(rows, ensure_ascii=False)) + (estimate_tokens(json.dumps(body["tools"])) if body.get("tools") else 0)


class Hub:
    def __init__(self, client, orch, server, data):
        self.client, self.orch, self.server, self.data = client, orch, server, data
        self.number = 0

    def say(self, text="where is the lamp", *, session, route="/chat"):
        answer = self.client.post(route, headers=OWNER, json={"message": text, "session_id": session})
        assert answer.status_code == 200, answer.text
        return answer

    def meter(self, session) -> dict:
        answer = self.client.get(f"/sessions/{session}/context", headers=OWNER)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def session(self) -> str:
        self.number += 1
        name = f"h048_{self.number}"
        self.client.portal.call(self.orch.new_session, name)
        return name

    def prompt_size(self, *argv) -> str:
        def no_hub(_environ):
            raise AssertionError("prompt-size asks no hub")

        out = io.StringIO()
        code = nerva.main(["prompt-size", *argv], context=nerva.Context(
            environ={}, out=out, err=io.StringIO(), inp=io.StringIO(), client_factory=no_hub))
        assert code == 0
        return out.getvalue()


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    from agents import web

    before, home = dict(os.environ), tmp_path_factory.mktemp("h048")
    server = CountingServer()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_ADMIN_TOKEN": "h048-owner", "JARVIS_USER_TOKEN": "h048-user",
            "JARVIS_LM_STUDIO_URL": server.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True})
        settings_db.put_category("memory", {"session_titles": False})
        with TestClient(web.app) as client:
            client.portal.call(web.orch.heartbeat_scheduler.scheduler.pause)
            yield Hub(client, web.orch, server, home / "data")
    server.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def hub(booted, monkeypatch):
    """Nothing compared yet. ``restart()`` leaves what a new process has: the file."""
    kept = booted.data / "token_calibration.json"

    def fresh():
        calibration = TokenCalibration()
        monkeypatch.setattr(token_calibration, "CALIBRATION", calibration)
        return calibration

    def restart():
        assert token_calibration.CALIBRATION.flush()
        fresh()

    token_calibration.CALIBRATION.flush()
    kept.unlink(missing_ok=True)
    calibration = fresh()
    booted.kept, booted.restart, booted.server.factor = kept, restart, 1.0
    booted.server.requests.clear()
    booted.patch = monkeypatch
    yield booted
    calibration.flush()
    token_calibration.CALIBRATION.flush()
    kept.unlink(missing_ok=True)


def test_the_context_meter_compares_the_same_request_with_the_providers_count(hub):
    hub.server.factor = 1.15
    session = hub.session()
    hub.say(session=session)
    body, counted = hub.server.requests[-1]
    assert body.get("tools"), "the tool loop sent it"
    found = hub.meter(session)["comparison"]
    last = found["last"]
    assert (last["measured"], last["model"], last["provider"]) == (counted, "local-model", "lm-studio")
    # The estimate is of that request, not of what the conversation has grown to since.
    assert last["estimated"] == pytest.approx(size(body), rel=0.05)
    assert last["percent"] == pytest.approx(15, abs=6)
    assert found["model"]["requests"] == 1 and "how much it varies is not known yet" in found["lines"][1]
    assert f"estimated {last['estimated']:,} tokens and lm-studio counted {counted:,} for the same request" in found["lines"][0]


@pytest.mark.parametrize("route", ["/chat", "/chat/stream"])
def test_an_answer_without_tools_is_compared_too_streamed_or_not(hub, route):
    session = hub.session()
    for agent in hub.orch.agents.values():
        hub.patch.setattr(agent, "tool_runtime", None)
    hub.server.factor = 0.9
    hub.say(session=session, route=route)
    body, counted = hub.server.requests[-1]
    assert not body.get("tools")
    last = hub.meter(session)["comparison"]["last"]
    assert last["measured"] == counted and last["percent"] == pytest.approx(-10, abs=6)


def test_the_range_over_the_last_requests_is_told_with_how_many_they_were_also_after_a_restart(hub):
    from agents.core.commands import Principal

    session = hub.session()
    for hub.server.factor in (0.95, 1.3, 1.1):
        hub.say(session=session)
    hub.restart()
    meter = hub.meter(session)
    found = meter["comparison"]
    row = found["model"]
    assert row["requests"] == 3 and row["low"] < row["median"] < row["high"]
    assert row["high"] - row["low"] == pytest.approx(35, abs=6)
    low, high = found["likely"]
    assert low == round(meter["used"] * (1 + row["low"] / 100)) and high == round(meter["used"] * (1 + row["high"] / 100))
    assert f"the context above is {low:,} to {high:,} tokens" in found["lines"][0] and "Over the last 3 requests to lm-studio local-model" in found["lines"][0]
    assert found["last"] is None, "which request was the last of this conversation is not kept over a restart"

    async def ask():
        owner = Principal(channel="web", sender="owner", admin=True)
        hub.orch.session_id = session
        return await hub.orch.commands.dispatch("/context", orch=hub.orch, principal=owner)

    assert "Over the last 3 requests to lm-studio local-model" in hub.client.portal.call(ask).reply
    assert "lamp" not in hub.kept.read_text(encoding="utf-8")


def test_the_terminal_puts_the_fixed_floor_beside_what_providers_counted(hub):
    assert "no request was compared with a provider's count yet" in hub.prompt_size("--agent", "jarvis")
    session = hub.session()
    for hub.server.factor in (1.1, 1.2):
        hub.say(session=session)
    token_calibration.CALIBRATION.flush()
    found = json.loads(hub.prompt_size("--agent", "jarvis", "--json"))
    row, = found["provider_counts"]
    low, high = token_calibration.likely(found["per_call_tokens"], row)
    assert row["requests"] == 2 and found["per_call_tokens"] < low < high
    shown = hub.prompt_size("--agent", "jarvis")
    assert "Checked against the providers' own counts:" in shown and f"the floor above is {low:,} to {high:,} tokens" in shown


def test_a_provider_that_says_nothing_leaves_the_estimate_uncompared(hub):
    hub.server.factor = None
    session = hub.session()
    hub.say(session=session)
    found = hub.meter(session)["comparison"]
    assert (found["last"], found["model"], found["likely"]) == (None, None, None)
    assert "is not known" in found["lines"][0] and "%" not in found["lines"][0]


def test_a_count_of_a_part_of_the_request_is_set_aside_and_said(hub):
    session = hub.session()
    hub.server.factor = 0.2                                  # what a server that cut it short, or counted the uncached rest, reports
    hub.say(session=session)
    found = hub.meter(session)["comparison"]
    assert found["last"] is None and found["model"]["requests"] == 0 and found["likely"] is None
    assert "Left out: 1 answered with less than half of the estimate" in found["lines"][1]
    hub.server.factor = 1.0
    hub.say(session=session)
    assert hub.meter(session)["comparison"]["model"]["requests"] == 1


def test_a_damaged_record_is_named_and_kept_and_the_meter_still_answers(hub):
    hub.kept.write_text('{"models": {"[1]": {', encoding="utf-8")
    session = hub.session()
    hub.say(session=session)
    meter = hub.meter(session)
    assert meter["used"] > 0 and meter["comparison"]["model"] is None and meter["comparison"]["last"] is not None
    assert "token_calibration.json in the data folder cannot be read" in meter["comparison"]["lines"][1]
    assert "not possible: token_calibration.json" in hub.prompt_size()
    assert hub.kept.read_text(encoding="utf-8") == '{"models": {"[1]": {'
    hub.kept.unlink()
    assert hub.meter(session)["comparison"]["model"]["requests"] == 1, "what was counted meanwhile was not lost"


@pytest.mark.parametrize(("usage", "measured"), [
    (TokenUsage(input_tokens=100, output_tokens=5, cache_read=800, cache_write=50, prompt_counts_complete=True), 950),    # Anthropic
    (TokenUsage(input_tokens=1000, output_tokens=5, observed_cache_read=900, counts_complete=True), 1000),                # inclusive
    (TokenUsage(input_tokens=1000, output_tokens=5, counts_complete=False), None),
    (TokenUsage(input_tokens=1000, output_tokens=5), None),                                       # nobody vouches for it
    (TokenUsage(input_tokens=1000, prompt_counts_complete=False, counts_complete=True), None),    # a sum of several requests
    (TokenUsage(input_tokens=1000, counts_complete=True, requests=((500, 1, 0, 0), (500, 1, 0, 0))), None),
    (TokenUsage(counts_complete=True), None),
    (None, None),
])
def test_only_a_whole_count_of_one_request_is_used(hub, usage, measured):
    token_calibration.CALIBRATION.note(session="x", agent="jarvis", backend=object(), model="m", estimated=1000, usage=usage)
    last = token_calibration.CALIBRATION.last_of("x")
    assert (last and last["measured"]) == measured
    assert len(token_calibration.CALIBRATION.models()) == (measured is not None)


def test_the_record_stays_small_and_a_forgotten_conversation_leaves_it(hub):
    from agents.core import prompt_prefix

    usage = TokenUsage(input_tokens=1100, output_tokens=1, counts_complete=True)
    for number in range(token_calibration.MAX_MODELS + 5):
        token_calibration.CALIBRATION.note(session="one", agent="a", backend=object(), model=f"m{number}", estimated=1000, usage=usage)
    for _ in range(token_calibration.KEPT + 5):
        token_calibration.CALIBRATION.note(session="one", agent="a", backend=object(), model="m68", estimated=1000, usage=usage)
    rows = token_calibration.CALIBRATION.models()
    assert len(rows) == token_calibration.MAX_MODELS and rows[0]["model"] == "m68" and rows[0]["requests"] == token_calibration.KEPT
    assert "m0" not in {row["model"] for row in rows}
    prompt_prefix.forget("one")
    assert token_calibration.CALIBRATION.last_of("one") is None and len(token_calibration.CALIBRATION.models()) == len(rows)
