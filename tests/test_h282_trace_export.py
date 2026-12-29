"""H282: finished turns as OpenTelemetry traces, opt-in, scrubbed, sampled, with the ledger's cost.

A real app answers real ``/chat`` turns over in-process providers (the rig of
``test_h374_provider_chain``); the settings are written over HTTP and the collector is a server on
loopback. What the tests read is what that server received.
"""
from __future__ import annotations

import asyncio
import io
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from agents.cli import nerva
from agents.core import cost_tracker, settings_db
from agents.core.observability import trace_export
from agents.core.observability.trace_history import KEEP_DAYS, TRACE_HISTORY, TraceHistory
from tests import test_h374_shared_turns as rig
from tests.test_h374_provider_chain import CLAUDE, claude_row, local_reply, order

hub, booted, ledger = rig.hub, rig.booted, rig.ledger
OWNER = {"X-Admin-Token": "owner-value"}
CANARY = "the blue heron nests in Tulcea"
API_KEY = "sk-ant-api03-" + "Zq7Rk2Lm9Xw4Tn8Vb3Hs6Pd1Jf5Gc0Ya"
CARD = "4111 1111 1111 1111"
MAIL = "maria.example@example.com"
SECRET_TEXT = f"{CANARY}. My key is {API_KEY}, my card {CARD}, write to {MAIL}"


class Collector:
    """An OTLP/HTTP collector on loopback: keeps what it is sent and answers as told."""

    def __init__(self):
        self.got, self.answers = [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.got.append((self.path, dict(self.headers), body))
                status, said = outer.answers.pop(0) if outer.answers else (200, b"{}")
                self.send_response(status)
                self.send_header("Location", "http://127.0.0.1:1/elsewhere")
                self.send_header("Content-Length", str(len(said)))
                self.end_headers()
                self.wfile.write(said)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True).start()

    def text(self) -> str:
        return b"\n".join(body for _path, _headers, body in self.got).decode()

    def spans(self) -> list[dict]:
        return [span for _path, _headers, body in self.got for span in spans_in(json.loads(body))]

    def turns(self) -> list[dict]:
        return [span for span in self.spans() if "parentSpanId" not in span]


def spans_in(document: dict) -> list[dict]:
    return document["resourceSpans"][0]["scopeSpans"][0]["spans"]


def held_by(span: dict) -> dict:
    """The attributes of one span as plain values."""
    def plain(value):
        (kind, held), = value.items()
        if kind == "arrayValue":
            return [plain(item) for item in held["values"]]
        return int(held) if kind == "intValue" else held

    return {row["key"]: plain(row["value"]) for row in span["attributes"]}


@pytest.fixture
def collector():
    server = Collector()
    yield server
    server.http.shutdown()
    server.http.server_close()


@pytest.fixture
def traced(hub, ledger, collector, monkeypatch, tmp_path):
    """The hub with a data folder of its own, a paid model that answers, and quick timers."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(trace_export, "GATHER", 0.01)
    monkeypatch.setattr(trace_export, "AGAIN", 0.01)
    hub.orch.__dict__.pop("_trace_exporter", None)
    hub.answers = {"anthropic": lambda row: rig.paid_text(stream=row.stream), "lm-studio": lambda row: local_reply(stream=row.stream)}

    async def call(method, path, **more):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app), base_url="http://testserver") as http:
            return await http.request(method, path, headers=more.pop("headers", OWNER), **more)

    async def switch(**values):
        given = {"enabled": True, "endpoint": collector.url, "sample_rate": 1, **values}
        answer = await call("PUT", "/api/admin/settings/observability", json={
            "values": {f"trace_export_{key}": value for key, value in given.items()}})
        assert answer.status_code == 200, answer.text
        hub.orch.load_runtime_settings()

    async def sent():
        """Everything that waits has gone, or was given up."""
        exporter = hub.orch.__dict__.get("_trace_exporter")
        for _ in range(500):
            if exporter is None or exporter._task is None or exporter._task.done():
                return exporter
            await asyncio.sleep(0.01)
        raise AssertionError("the exporter did not come to rest")

    hub.call, hub.switch, hub.sent_all, hub.collector, hub.rows = call, switch, sent, collector, ledger
    return hub


# ── the acceptance ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_an_export_that_is_switched_on_sends_no_words_and_the_cost_the_ledger_took(traced, path):
    await traced.switch(environment="home")
    assert (await traced.ask(path=path, message=SECRET_TEXT))["said"] == "paid answer"
    await traced.sent_all()

    (where, headers, body), = traced.collector.got
    assert where == "/v1/traces" and headers["Content-Type"] == "application/json" and "Authorization" not in headers
    text = body.decode()
    for word in ("heron", API_KEY, API_KEY[10:30], CARD, MAIL, "paid answer", "PRIVATE_EARLIER_TURN", traced.sid):
        assert word not in text
    spent, rows = traced.rows()
    assert spent == pytest.approx(rig.CLAUDE_ROUND_USD)
    root, = traced.collector.turns()
    turn = held_by(root)
    assert turn["nerva.cost.usd"] == pytest.approx(spent) and turn["nerva.cost.unpriced_calls"] == 0
    assert turn["nerva.channel"] == "web" and turn["nerva.agents"] == ["steve"]
    call, = [held_by(span) for span in traced.collector.spans() if span["name"].startswith("chat ")]
    row = rows[CLAUDE]
    assert (call["gen_ai.request.model"], call["nerva.route"], call["nerva.place"]) == (CLAUDE, row["route"], "cloud")
    assert (call["gen_ai.usage.input_tokens"], call["gen_ai.usage.output_tokens"]) == (row["input_tokens"], row["output_tokens"])
    assert call["nerva.cost.usd"] == pytest.approx(row["cost_usd"]) and call["nerva.cost.priced"] is True
    assert call["nerva.cost.ledger_day"] == cost_tracker.daily_report()["day"] and call["nerva.tokens.counted_by"] == "provider"
    # The id is the one the Trace Explorer shows, and the request is a row of the network ledger.
    assert (await traced.call("GET", f"/api/traces/{turn['nerva.trace.id']}")).json()["cost"] == pytest.approx(spent)
    assert root["traceId"] == turn["nerva.trace.id"].replace("-", "")
    assert ("trace-export", "127.0.0.1", True) in traced.ledger
    resource = {row["key"]: row["value"]["stringValue"] for row in json.loads(body)["resourceSpans"][0]["resource"]["attributes"]}
    assert resource["service.name"] == "nerva" and resource["deployment.environment.name"] == "home" and resource["service.version"]


async def test_as_shipped_nothing_is_sent_and_no_sender_is_made(traced):
    shipped = {row["key"]: row["value"] for row in settings_db.get_category("observability")}
    assert shipped["trace_export_enabled"] is False and shipped["trace_export_content"] == "none"
    # An address alone switches nothing on.
    await traced.switch(enabled=False)
    await traced.ask(message=SECRET_TEXT)
    assert await traced.sent_all() is None and traced.collector.got == []
    assert not [row for row in traced.ledger if row[0] == "trace-export"]


async def test_a_turn_that_used_two_models_names_both_and_adds_up_to_the_ledger(traced):
    effect = []
    traced.tools(effect)
    order(claude_row(), rig.gemini_row())
    traced.answers = {"anthropic": lambda row: httpx.Response(529) if effect else rig.paid_call(),
                      "gemini": lambda row: rig.gemini_counted(stream=row.stream)}
    await traced.switch()
    assert (await traced.ask())["said"] == "gemini answer"
    await traced.sent_all()
    spent, rows = traced.rows()
    calls = [held_by(span) for span in traced.collector.spans() if span["name"].startswith("chat ")]
    assert {(call["gen_ai.request.model"], call["nerva.cost.usd"]) for call in calls} == {
        (name, row["cost_usd"]) for name, row in rows.items()}
    assert len(calls) == 2 and held_by(traced.collector.turns()[0])["nerva.cost.usd"] == pytest.approx(spent)


# ── scrubbing ────────────────────────────────────────────────────────────────────


async def test_words_go_only_when_chosen_and_are_masked_before_they_are_cut(traced):
    traced.orch.secret_broker.put("boat", "maroon-lantern-4471-quay")
    try:
        await traced.switch(content="text", max_chars=120)
        for message in (SECRET_TEXT, f"{'x ' * 45}{API_KEY} tail", "say maroon-lantern-4471-quay twice", "é" * 4000):
            await traced.ask(message=message)
        await traced.sent_all()
        said = [held_by(turn)["nerva.question"] for turn in traced.collector.turns()]
        assert len(said) == 4 and CANARY in said[0] and all(len(text) <= 120 for text in said)
        everything = json.dumps(said, ensure_ascii=False) + traced.collector.text()
        for word in (API_KEY, API_KEY[:22], CARD, CARD[:9], MAIL, "maroon-lantern", "PRIVATE_EARLIER_TURN"):
            assert word not in everything
        assert said[2].startswith("say [REDACTED") and said[3].endswith("…")
        assert held_by(traced.collector.turns()[0])["nerva.answer"] == "paid answer"
    finally:
        traced.orch.secret_broker.delete("boat")


async def test_words_that_cannot_be_checked_stay_here_and_the_numbers_go(traced, monkeypatch):
    from agents.core.security import scanner

    def broken(self, text):
        raise RuntimeError("no scanner")

    await traced.switch(content="text")
    with monkeypatch.context() as patch:
        real = scanner.PIIScanner.redact
        patch.setattr(scanner.PIIScanner, "redact", lambda self, text: broken(self, text) if CANARY in text else real(self, text))
        await traced.ask(message=SECRET_TEXT)
        await traced.sent_all()
    turn = held_by(traced.collector.turns()[0])
    assert "nerva.question" not in turn and "heron" not in traced.collector.text() and turn["nerva.cost.usd"] > 0


async def test_a_switch_back_to_no_words_counts_for_the_turns_that_wait(traced, monkeypatch):
    monkeypatch.setattr(trace_export, "GATHER", 0.5)
    await traced.switch(content="text")
    await traced.ask(message=SECRET_TEXT)
    await traced.switch(content="none")
    await traced.sent_all()
    assert len(traced.collector.turns()) == 1 and "heron" not in traced.collector.text()


async def test_a_strictly_local_agents_turn_leaves_only_for_a_collector_on_this_computer(traced, monkeypatch):
    posts = []

    async def post(self, found, spans):
        posts.append((found.host, spans))

    await traced.switch(content="text")
    await traced.ask(agent="ultron", message=SECRET_TEXT)
    await traced.sent_all()
    here = held_by(traced.collector.turns()[0])
    assert here["nerva.only_this_computer"] is True and here["nerva.agents"] == ["ultron"]
    assert "nerva.question" not in here and "nerva.answer" not in here

    monkeypatch.setattr(trace_export.TraceExporter, "_post", post)
    await traced.switch(content="text", endpoint="https://collector.example")
    await traced.ask(agent="ultron", message=SECRET_TEXT)
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    traced.answers["lm-studio"] = lambda row: local_reply(stream=row.stream)
    await traced.ask(message=SECRET_TEXT)
    monkeypatch.delenv("JARVIS_STRICT_LOCAL")
    exporter = await traced.sent_all()
    assert posts == [] and exporter.counts["kept_here"] == 2
    await traced.ask(message="an ordinary question")
    await traced.sent_all()
    assert [host for host, _spans in posts] == ["collector.example"]


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
@pytest.mark.parametrize("agents", [["steve"], ["steve", "pepper"]])
async def test_an_error_that_is_the_answer_stays_here_when_words_are_sent(traced, monkeypatch, path, agents):
    """An agent's failure is saved as its answer, and may name a file or an address."""
    async def broken(*args, **kwargs):
        raise RuntimeError("cannot open /home/maria/diary.txt")

    real = traced.orch.router.classify

    async def to_these(*args, **kwargs):
        intent = await real(*args, **kwargs)
        intent.target_agents = list(agents)
        return intent

    monkeypatch.setattr(traced.orch.router, "classify", to_these)
    for name in ("process", "respond_stream", "process_stream"):
        if hasattr(traced.orch.agents["steve"], name):
            monkeypatch.setattr(traced.orch.agents["steve"], name, broken)
    traced.answers = {"anthropic": 529, "lm-studio": lambda row: local_reply(stream=row.stream)}
    await traced.switch(content="text")
    answer = await traced.call("POST", path, json={"message": "an ordinary question"})
    assert answer.status_code == 200
    await traced.sent_all()
    turn = held_by(traced.collector.turns()[0])
    assert turn["nerva.agents"] and "steve" in turn["nerva.agents"]
    assert turn["nerva.question"] == "an ordinary question" and "nerva.answer" not in turn
    assert "diary" not in traced.collector.text() and "error" not in traced.collector.text()


async def test_an_answer_that_only_looks_like_an_error_goes_along(traced):
    traced.answers = {"anthropic": 529, "lm-studio": lambda row: local_reply("[1, 2] and [a link](https://example.com)", stream=row.stream)}
    await traced.switch(content="text")
    said = (await traced.ask(agent="pepper"))["said"]
    await traced.sent_all()
    assert said.startswith("[1, 2] and") and held_by(traced.collector.turns()[0])["nerva.answer"].startswith("[1, 2] and")


@pytest.mark.parametrize("number", [
    "0722 123 456", "0722.123.456", "0722-123-456", "+40 722 123 456", "0040 722 123 456", "(021) 312 34 56", "+44 20 7946 0958",
    "+49 (0)30 1234567", "0722123456", "415-555-0132"])
def test_a_phone_number_is_masked_however_it_is_written(number):
    said = trace_export.scrubbed(f"call {number}, please", 500, None)
    assert said.startswith("call") and said.endswith(", please") and "REDACTED" in said
    assert not any(part in said for part in ("456", "34 56", "0958", "4567", "0132"))


@pytest.mark.parametrize("text", ["on 01.02.2026 12:30", "2026-12-28 10:15:00", "version 0.12.3 of 1000000 rows", "10 000 000 lei"])
def test_a_date_or_a_sum_is_no_phone_number(text):
    assert trace_export.scrubbed(text, 500, None) == text


# ── bounds ───────────────────────────────────────────────────────────────────────


async def test_the_share_decides_whole_turns_and_the_limits_hold_under_a_burst(traced):
    await traced.switch(sample_rate=0)
    await traced.ask()
    exporter = await traced.sent_all()
    assert traced.collector.got == [] and exporter.counts["not_in_the_share"] == 1

    async def burst(count, **turn):
        for number in range(count):
            await trace_export.after_turn(
                traced.orch, {"id": f"{number:08x}-0000-4000-8000-000000000000", "timings": {"total_ms": 5}}, (),
                question="q", answer="a", contributors=["steve"], ended=time.time(), channel="web", agents=["steve"], lookups=(), failed=False)

    await traced.switch(sample_rate=0.25)
    before = exporter.counts["not_in_the_share"]
    await burst(200)
    share = 200 - (exporter.counts["not_in_the_share"] - before)
    assert 25 <= share <= 80                    # the hash of 200 fixed ids: the same share each run
    await traced.switch(sample_rate=1)
    await burst(200)
    await traced.sent_all()
    turns = traced.collector.turns()
    assert len(turns) == trace_export.PER_MINUTE and exporter.counts["over_the_limit"] >= 140
    # A turn is there with all of its spans or not at all.
    assert {span["traceId"] for span in traced.collector.spans()} == {turn["traceId"] for turn in turns}


async def test_what_waits_is_bounded_and_the_oldest_is_dropped(traced, monkeypatch):
    monkeypatch.setattr(trace_export, "PER_MINUTE", 1000)
    monkeypatch.setattr(trace_export, "QUEUED", 5)
    monkeypatch.setattr(trace_export, "GATHER", 0.3)
    await traced.switch()
    for _ in range(8):
        await traced.ask()
    exporter = traced.orch._trace_exporter
    assert exporter.waiting() <= 5
    await traced.sent_all()
    assert exporter.counts["sent"] + exporter.counts["dropped"] == 8


async def test_a_collector_that_fails_costs_one_more_try_and_no_answer(traced):
    await traced.switch()
    traced.collector.answers = [(503, b""), (200, b"{}")]
    assert (await traced.ask())["said"] == "paid answer"
    exporter = await traced.sent_all()
    assert len(traced.collector.got) == 2 and exporter.counts["sent"] == 1 and exporter.problem is None

    for answers, tries, words in (([(503, b"")] * 2, 2, "HTTP 503"), ([(401, b"who are you")], 1, "HTTP 401"),
                                  ([(307, b"")], 1, "HTTP 307"),
                                  ([(200, b'{"partialSuccess":{"rejectedSpans":"3"}}')], 1, "refused 3 spans")):
        traced.collector.got.clear()
        traced.collector.answers = list(answers)
        assert (await traced.ask())["said"] == "paid answer"
        await traced.sent_all()
        assert len(traced.collector.got) == tries and words in exporter.problem
    found = (await traced.call("GET", "/api/analytics/monitoring")).json()
    row = {row["name"]: row for row in found["records"]}["trace_export"]
    assert found["exported"] is True and found["exported_to"] == "127.0.0.1"
    assert row["status"] == "degraded" and "refused 3 spans" in row["detail"] and "1 sent" in row["detail"]
    traced.collector.http.shutdown()
    traced.collector.http.server_close()
    assert (await traced.ask())["said"] == "paid answer"
    assert "did not answer" in (await traced.sent_all()).problem


async def test_a_turn_that_was_cleared_between_two_tries_is_not_sent_again(traced, monkeypatch):
    monkeypatch.setattr(trace_export, "AGAIN", 0.3)
    await traced.switch(content="text")
    traced.collector.answers = [(503, b"")]
    await traced.ask(message=SECRET_TEXT)
    while not traced.collector.got:
        await asyncio.sleep(0.01)
    assert (await traced.call("POST", "/api/traces/clear")).json()["ok"] is True
    exporter = await traced.sent_all()
    assert len(traced.collector.got) == 1 and exporter.counts["sent"] == 0 and exporter.counts["dropped"] == 1


async def test_a_turn_from_before_a_forget_is_not_sent_after_it(traced, monkeypatch):
    await traced.switch()
    monkeypatch.setattr(TRACE_HISTORY, "_forgot", time.time() + 60)
    await traced.ask()
    await traced.sent_all()
    assert traced.collector.got == [] and list(TRACE_HISTORY.rows()) == []


async def test_a_collector_that_never_ends_its_answer_does_not_hold_the_next_turns(traced, monkeypatch):
    monkeypatch.setattr(trace_export, "WHOLE", 0.2)
    ended = asyncio.Event()

    async def drip(reader, writer):
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 9999\r\n\r\n")
        try:
            while not ended.is_set():
                writer.write(b" ")
                await writer.drain()
                await asyncio.sleep(0.02)
        except OSError:
            pass
        writer.close()

    server = await asyncio.start_server(drip, "127.0.0.1", 0)
    try:
        await traced.switch(endpoint=f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}")
        await traced.ask()
        exporter = await asyncio.wait_for(traced.sent_all(), 4)
        assert "did not answer" in exporter.problem and exporter.counts["dropped"] == 1
    finally:
        ended.set()
        server.close()


# ── who decides ──────────────────────────────────────────────────────────────────


async def test_the_stop_switch_keeps_traces_here_and_the_ledger_says_so(traced, monkeypatch):
    monkeypatch.setattr(trace_export, "GATHER", 0.3)
    await traced.switch()
    await traced.ask()
    traced.orch.kill_switch.engage(reason="the owner said stop")     # between the turn and its sending
    try:
        exporter = await traced.sent_all()
        assert traced.collector.got == [] and "not allowed" in exporter.problem and exporter.counts["dropped"] == 1
        assert ("trace-export", "127.0.0.1", False) in traced.ledger
    finally:
        traced.orch.kill_switch.disengage()


async def test_a_hub_that_stops_sends_what_waits(traced, monkeypatch):
    monkeypatch.setattr(trace_export, "GATHER", 60)
    await traced.switch()
    await traced.ask()
    assert traced.collector.got == []
    await trace_export.aclose(traced.orch)
    assert len(traced.collector.turns()) == 1 and traced.orch._trace_exporter.waiting() == 0


async def test_a_turn_that_failed_says_so_and_not_why(traced):
    traced.answers = {"anthropic": 529, "lm-studio": 500}
    await traced.switch()
    await traced.ask(message=SECRET_TEXT)
    await traced.sent_all()
    root, = traced.collector.turns()
    assert root["status"] == {"code": 2} and "heron" not in traced.collector.text() and "HTTP" not in traced.collector.text()


async def test_safe_mode_switches_it_off(traced, monkeypatch):
    await traced.switch()
    monkeypatch.setenv("JARVIS_SAFE_MODE", "1")
    traced.orch.load_runtime_settings()
    assert trace_export.config(traced.orch).enabled is False
    monkeypatch.delenv("JARVIS_SAFE_MODE")
    traced.orch.load_runtime_settings()
    assert trace_export.config(traced.orch).enabled is True


async def test_the_key_comes_from_the_stored_secrets_and_is_named_in_no_answer(traced):
    value = "Basic cGstbGYtMTpzay1sZi0y"
    await traced.switch(key_name="collector_key")
    await traced.ask()
    exporter = await traced.sent_all()
    assert traced.collector.got == [] and "trace_export_key_name" in exporter.problem      # nothing is stored: not sent without it
    traced.orch.secret_broker.put("collector_key", value)
    try:
        await traced.ask()
        await traced.sent_all()
    finally:
        traced.orch.secret_broker.delete("collector_key")
    (_path, headers, body), = traced.collector.got
    assert headers["Authorization"] == value and value.encode() not in body
    assert value not in json.dumps((await traced.call("GET", "/api/analytics/monitoring")).json())


@pytest.mark.parametrize(("key", "value", "words"), [
    ("endpoint", "http://collector.example:4318", "https"), ("endpoint", "http://192.168.1.9:4318", "https"),
    ("endpoint", "https://user:pw@collector.example", "Secrets"), ("endpoint", "https://collector.example/?token=x", "Secrets"),
    ("endpoint", "file:///etc/passwd", "address"), ("endpoint", "http://127.0.0.1.example.com", "https"),
    ("endpoint", "http://localhost:99999", "address"), ("sample_rate", 1.5, "0"), ("sample_rate", -0.1, "0"),
    ("max_chars", 4001, "4000"), ("max_chars", 10.5, "whole"), ("content", "all", "one of"),
    ("environment", "my house, 5 Main Street", "one word"), ("key_name", API_KEY, "Secrets"), ("key_name", "two words", "name"),
])
async def test_a_setting_that_is_not_safe_is_refused_and_says_why(traced, key, value, words):
    answer = await traced.call("PUT", "/api/admin/settings/observability", json={"values": {f"trace_export_{key}": value}})
    assert answer.status_code == 422 and words in answer.text and API_KEY not in answer.text


# ── the history, and the file ────────────────────────────────────────────────────


async def test_the_turns_are_still_there_after_a_restart_and_say_what_they_cost(traced):
    """No collector is needed: the last fourteen days are kept, without a word."""
    await traced.ask(message=SECRET_TEXT)
    await traced.ask(agent="ultron", message=SECRET_TEXT)
    spent, _rows = traced.rows()
    traced.orch.tracer.clear()                  # what a restart leaves of the Trace Explorer
    found = (await traced.call("GET", "/api/admin/traces/kept?by_cost=true")).json()
    assert found["turns"] == 2 and found["cost_usd"] == pytest.approx(spent)
    assert found["traces"][0]["models"][0]["model"] == CLAUDE and found["traces"][1]["agents"] == ["ultron"]
    file = await traced.call("GET", "/api/admin/traces/export")
    traces = [json.loads(line) for line in file.text.splitlines()]
    assert len(traces) == 2 and sum(held_by(spans_in(one)[0])["nerva.cost.usd"] for one in traces) == pytest.approx(spent)
    kept = b"".join(path.read_bytes() for path in TRACE_HISTORY.folder().iterdir()).decode()
    for text in (kept, file.text, json.dumps(found)):
        assert not any(word in text for word in ("heron", API_KEY, CARD, MAIL, "paid answer", traced.sid))
    assert (await traced.call("GET", "/api/admin/traces/export?day=2020-01-01")).text == ""
    for query in ("day=tuesday", "days=15", "days=0", "day=20201-1-1"):
        assert (await traced.call("GET", f"/api/admin/traces/export?{query}")).status_code == 422
    for path in ("/api/admin/traces/export", "/api/admin/traces/kept"):
        assert (await traced.call("GET", path, headers={"X-User-Token": "guest-value"})).status_code in (401, 403)

    # Clearing the traces clears these too, and what waits for a collector.
    assert (await traced.call("POST", "/api/traces/clear")).json()["ok"] is True
    assert (await traced.call("GET", "/api/admin/traces/kept")).json()["turns"] == 0


async def test_a_line_somebody_edited_spoils_itself_only(traced):
    await traced.ask()
    file = next(TRACE_HISTORY.folder().iterdir())
    row = json.loads(file.read_text(encoding="utf-8"))
    for wrong in ({"steps": []}, {"models": ["x"]}, {"ended": float("inf")}, {"cost_usd": float("nan")}, {"unpriced_calls": None}):
        file.write_text(json.dumps({**row, **wrong}) + "\n" + json.dumps(row) + "\n", encoding="utf-8")
        assert (await traced.call("GET", "/api/admin/traces/kept?by_cost=true")).status_code == 200
        found = await traced.call("GET", "/api/admin/traces/export")
        assert found.status_code == 200 and len(found.text.splitlines()) == 1


async def test_the_terminal_lists_the_dearest_turn_and_writes_the_file(traced, tmp_path):
    await traced.ask(message=SECRET_TEXT)
    await traced.ask(agent="ultron", message=SECRET_TEXT)
    answers = {path: await traced.call("GET", path) for path in (
        "/api/admin/traces/kept?days=14&limit=20&by_cost=true", "/api/admin/traces/export?days=14", "/api/analytics/monitoring")}

    class Client:
        def get(self, path):
            return answers[path].json()

        def fetch(self, path, *, limit, timeout):
            return answers[path].content

    def terminal(*argv):
        out, err = io.StringIO(), io.StringIO()
        code = nerva.main(list(argv), context=nerva.Context(environ={}, out=out, err=err, inp=io.StringIO(), client_factory=lambda env: Client()))
        return code, out.getvalue() + err.getvalue()

    code, shown = terminal("traces", "list", "--by-cost")
    assert code == 0 and "2 turns for the last 14 days (UTC), $4.5000" in shown
    assert shown.index(CLAUDE) < shown.index("ultron") and "heron" not in shown
    target = tmp_path / "turns.jsonl"
    code, shown = terminal("traces", "export", "--out", str(target))
    assert code == 0 and "2 turns written" in shown and len(target.read_text(encoding="utf-8").splitlines()) == 2
    code, shown = terminal("traces", "export", "--out", str(target))
    assert code == 1 and "exists already" in shown
    code, shown = terminal("monitoring")
    assert "to no collector" in shown and "Off. No trace is sent to a collector" in shown


def line(ended: datetime, **more) -> dict:
    return {"id": "x", "ended": ended.timestamp(), "cost_usd": 0.5, "unpriced_calls": 0, "models": [], **more}


def test_the_history_keeps_fourteen_days_and_survives_a_line_cut_short(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    store, now = TraceHistory(), datetime.now(UTC)
    store.add(line(now - timedelta(days=KEEP_DAYS)))
    store.add(line(now - timedelta(days=KEEP_DAYS - 1), id="oldest"))
    store.add(line(now, id="first"))
    today = store.folder() / f"{now.date().isoformat()}.jsonl"
    with open(today, "ab") as handle:
        handle.write(b'{"id": "torn", "ended"')
    store.add(line(now, id="after"))
    assert [row["id"] for row in store.rows()] == ["after", "first", "oldest"]
    assert [row["id"] for row in store.rows(day=now.date().isoformat())] == ["after", "first"]
    assert len(list(store.folder().iterdir())) == 2
    monkeypatch.setattr("agents.core.observability.trace_history.MAX_DAY_BYTES", today.stat().st_size)
    store.add(line(now, id="too many"))
    assert "1 turns were not kept" in store.health()["error"] and [row["id"] for row in store.rows()][0] == "after"


def test_a_forget_erases_the_history_and_no_earlier_turn_comes_back(monkeypatch, tmp_path):
    from agents.core.data_purge import purge_data

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    earlier = line(datetime.now(UTC), id="before")
    TRACE_HISTORY.add(earlier)
    assert len(list(TRACE_HISTORY.rows())) == 1
    try:
        assert purge_data(str(tmp_path), backup_first=False)["ok"] is True
        TRACE_HISTORY.add(earlier)              # the write that waited for the forget
        assert list(TRACE_HISTORY.rows()) == []
        TRACE_HISTORY.add(line(datetime.now(UTC) + timedelta(seconds=1), id="after"))
        assert [row["id"] for row in TRACE_HISTORY.rows()] == ["after"]
    finally:
        TRACE_HISTORY._forgot = 0.0


@pytest.mark.parametrize(("name", "kept"), [
    ("qwen3:32b", "qwen3:32b"), ("anthropic/claude-haiku-4.5", "anthropic/claude-haiku-4.5"),
    ("/home/maria/models/gemma.gguf", "gemma.gguf"), ("C:\\Users\\maria\\m.gguf", "m.gguf"),
    ("what is my balance", "(unnamed)"), (API_KEY, "(unnamed)"), (MAIL, "(unnamed)"),
])
def test_a_name_that_is_not_one_is_not_kept(name, kept):
    from agents.core.observability.trace_history import plain

    assert plain(name) == kept
