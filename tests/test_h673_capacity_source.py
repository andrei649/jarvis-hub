"""H673: a size nobody reported is called an estimate, and a model whose provider reports no limit
still gets a conversation it can read.

The hub, its routes, its router and both local backends are real. The model server is a stand-in on
loopback that reads only so much, as LM Studio and Ollama do; it reports its limit, or keeps it to
itself, or names it only when it refuses.
"""
import asyncio
import contextlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from agents.core import context_engines, session_runtime, settings_db
from agents.core.context_compressor import ContextCompressor
from agents.core.llm import effective_window as windows
from agents.core.llm.base import LMStudioBackend, OllamaBackend
from agents.core.llm.local_model_inventory import (
    _probe_providers,
    invalidate_local_model_inventory_cache,
)
from agents.core.llm.provider_errors import note_provider_failure
from agents.core.llm.tokenizer import estimate_tokens
from agents.core.llm.tool_protocol import PROVIDER_REJECTED_FINISH, ToolTurn
from agents.core.turn_compaction import TurnCompaction, compaction_scope
from tests.test_h276_endpoint_switch import AGENT, hub  # noqa: F401
from tests.test_settings_db import temp_db  # noqa: F401
from tests.test_tool_loop_result_spill import _Backend, _server, _tool_messages

MODEL = "mystery-7b"                   # in no table and in no list
METER = "/sessions/selected/context"
LM_STUDIO = "The number of tokens to keep from the initial prompt is greater than the context length (n_keep: 9999>= n_ctx: {limit})"
SILENT = "This request does not fit the context window: it is too long for the context window."


class ModelServer:
    """LM Studio's dialect, or Ollama's. *reads* is what it can take; *reports* what it says of it."""

    def __init__(self, *, reads=10**9, reports=None, refusal=SILENT, ollama=False):
        self.reads, self.reports, self.refusal, self.ollama = reads, reports, refusal, ollama
        self.asked, self.sent, self.refused = [], [], 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def answer(self, status, body, kind="application/json"):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                with contextlib.suppress(OSError):
                    self.wfile.write(data)

            def do_GET(self):
                outer.asked.append(self.path)
                status, body = outer.lists(self.path)
                self.answer(status, body)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/show":
                    return self.answer(200, {"parameters": ""})
                text = (body.get("system") or "") + (body.get("prompt") or "") + "".join(
                    str(row.get("content") or "") for row in body.get("messages") or ())
                if not text:
                    return self.answer(200, {"done": True})
                size = estimate_tokens(text)
                if size > outer.reads:
                    outer.refused += 1
                    return self.answer(400, {"error": outer.refusal.format(limit=outer.reads)})
                outer.sent.append((size, text))
                usage = {"prompt_tokens": size, "completion_tokens": 2, "total_tokens": size + 2}
                if outer.ollama:
                    done = {"response": "Hello.", "done": True, "prompt_eval_count": size, "eval_count": 2}
                    return self.answer(200, json.dumps(done).encode() + b"\n")
                if body.get("stream"):
                    parts = [{"choices": [{"index": 0, "delta": {"content": "Hello."}, "finish_reason": None}]},
                             {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": usage}]
                    lines = "".join(f"data: {json.dumps(part)}\n\n" for part in parts) + "data: [DONE]\n\n"
                    return self.answer(200, lines.encode(), "text/event-stream")
                return self.answer(200, {"model": MODEL, "usage": usage, "choices": [
                    {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "Hello."}}]})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def lists(self, path):
        if self.ollama:
            if path == "/api/tags":
                return 200, {"models": [{"name": MODEL}]}
            if path == "/api/ps":
                return 200, {"models": [{"name": MODEL, "context_length": self.reports}] if self.reports else []}
        elif path == "/v1/models":
            return 200, {"data": [{"id": MODEL}]}
        elif path == "/api/v0/models" and self.reports:
            return 200, {"data": [{"id": MODEL, "type": "llm", "state": "loaded",
                                   "max_context_length": 262_144, "loaded_context_length": self.reports}]}
        return 404, {}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(autouse=True)
def nothing_known(monkeypatch):
    for name in ("_loaded", "_asked", "_ceilings"):
        monkeypatch.setattr(windows, name, {})
    invalidate_local_model_inventory_cache()
    session_runtime.use_store(None)
    yield
    session_runtime.use_store(None)
    invalidate_local_model_inventory_cache()


@pytest.fixture
async def desk(hub, monkeypatch):  # noqa: F811
    """``await desk(server, ...)``: the hub on that model server, with a conversation of about
    28,000 tokens, more than the small default for an unknown model leaves room for."""
    servers = []

    async def open_(server, *, compress=True, turns=10):
        servers.append(server)
        monkeypatch.setenv("JARVIS_LM_STUDIO_URL", "http://127.0.0.1:9" if server.ollama else server.url)
        monkeypatch.setenv("JARVIS_OLLAMA_URL", server.url if server.ollama else "http://127.0.0.1:9")
        monkeypatch.setenv("JARVIS_ROLE_DEEP_MODEL", MODEL)
        settings_db.put_category("llm", {"default_model": MODEL})
        settings_db.put_category("memory", {"context_compression": compress, "compression_max_tokens": 0,
                                            "context_window": 60, "recall_enabled": False,
                                            "session_titles": False})
        hub.orch.load_runtime_settings()
        await hub.orch.llm_router.detect()
        for n in range(turns):
            await hub.orch.memory.add_turn("selected", "user", f"Note {n}. " + "a long note of words " * 370, channel="web")
            await hub.orch.memory.add_turn("selected", "assistant", f"Answer {n}. " + "an answer of words " * 190,
                                           agent_id=AGENT, channel="web")
        server.asked.clear()

        async def say(text="Friday, say hello.", path="/chat"):
            answer = await hub.app.post(path, json={"message": text, "agent": AGENT, "session_id": "selected"})
            assert answer.status_code == 200, answer.text
            if path == "/chat":
                return answer.json()
            frames = [json.loads(line[6:]) for line in answer.text.splitlines() if line.startswith("data: ")]
            return next(frame for frame in frames if frame["type"] == "end")

        async def meter():
            answer = await hub.app.get(METER)
            assert answer.status_code == 200, answer.text
            return answer.json()

        async def saved():
            return [row["content"] for row in await hub.orch.memory.get_history("selected", None)]

        return SimpleNamespace(say=say, meter=meter, saved=saved, server=server, orch=hub.orch)

    yield open_
    for server in servers:
        server.close()


def told(reply, code="context_capacity"):
    return [row["text"] for row in reply.get("notices") or () if row["code"] == code]


# ── nobody reports a limit ───────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_a_model_without_a_reported_limit_is_marked_estimated_and_the_conversation_is_compacted_for_it(desk, path):
    talk = await desk(ModelServer())
    before = await talk.saved()
    reply = await talk.say(path=path)
    assert "Hello." in str(reply), reply
    size, text = talk.server.sent[-1]
    assert 0 < size < 0.85 * 32_000
    assert "[summary of earlier conversation]" in text and "Answer 9." in text and "Note 4." not in text[:200]
    assert (await talk.saved())[:len(before)] == before, "the saved conversation keeps every word"

    meter = await talk.meter()
    assert meter["window"] == 32_000
    assert (meter["capacity"]["tokens"], meter["capacity"]["source"], meter["capacity"]["estimated"]) == (
        32_000, "default", True)
    shown = (await talk.say("/context"))["reply"]
    assert "The model reads 32,000 tokens at once (estimated: the provider did not report a limit" in shown
    preview = (await talk.say("/compress --preview"))["reply"]
    assert "32,000-token window (estimated: the provider did not report a limit" in preview


async def test_a_limit_the_server_reports_is_used_and_not_called_an_estimate(desk):
    talk = await desk(ModelServer(reports=131_072))
    reply = await talk.say()
    size, text = talk.server.sent[-1]
    assert reply["reply"] == "Hello." and size > 27_200, "a model that reads this much gets all of it"
    assert "Note 0." in text and "[summary of earlier conversation]" not in text
    capacity = (await talk.meter())["capacity"]
    assert (capacity["tokens"], capacity["source"], capacity["estimated"]) == (131_072, "provider", False)
    assert "estimated" not in capacity["words"]


@pytest.mark.parametrize("ollama", [False, True])
async def test_a_model_loaded_with_less_than_the_estimate_gets_a_conversation_it_can_read(desk, ollama):
    # As long as this it is not compacted for 32,000 tokens.
    talk = await desk(ModelServer(reads=8_192, reports=8_192, ollama=ollama), turns=5)
    reply = await talk.say()
    assert reply["reply"] == "Hello.", reply
    assert talk.server.refused == 0 and talk.server.sent[-1][0] <= 8_192
    assert (await talk.meter())["capacity"]["tokens"] == 8_192


@pytest.mark.parametrize("refusal,source", [(LM_STUDIO, "refusal"), (SILENT, "learned")])
async def test_after_a_refusal_as_too_long_the_next_messages_are_compacted_until_they_fit(desk, refusal, source):
    talk = await desk(ModelServer(reads=9_000, refusal=refusal), turns=5)     # too little to compact for 32,000
    first = await talk.say()
    assert talk.server.refused == 1 and "context window" in first["reply"], first
    capacity = (await talk.meter())["capacity"]
    assert (capacity["source"], capacity["estimated"]) == (source, source == "learned")
    assert capacity["tokens"] < 32_000
    replies = []
    while len(replies) < 4 and "Hello." not in replies:
        replies.append((await talk.say("Friday, and now?"))["reply"])
    assert replies[-1] == "Hello.", replies
    if source == "refusal":
        assert len(replies) == 1 and capacity["tokens"] == 9_000
    refused = talk.server.refused
    assert (await talk.say("Friday, thank you."))["reply"] == "Hello." and talk.server.refused == refused


@pytest.mark.parametrize("stopped", ["checkpoint", "time"])
async def test_a_smaller_size_refuses_no_request_when_the_conversation_cannot_be_compacted(desk, monkeypatch, stopped):
    talk = await desk(ModelServer(reports=9_000), turns=5)         # this much fits what it is planned with
    if stopped == "checkpoint":
        settings_db.put_category("memory", {"compression_checkpoint_required": True})
        monkeypatch.setattr(talk.orch, "precompress_providers", [], raising=False)
    else:
        async def never(*_args, **_kwargs):
            await asyncio.sleep(30)

        settings_db.put_category("memory", {"compression_preflight_timeout_seconds": 0.05})
        monkeypatch.setattr(ContextCompressor, "compact", never)
    talk.orch.load_runtime_settings()
    reply = await talk.say()
    assert reply["reply"] == "Hello.", reply
    assert "Note 0." in talk.server.sent[-1][1]
    assert told(reply, "context_overflow_blocked"), "the owner hears that nothing was compacted"


async def test_a_model_loaded_again_with_more_is_planned_with_that(desk):
    talk = await desk(ModelServer(reads=9_000), turns=5)
    await talk.say()
    assert (await talk.meter())["capacity"]["source"] == "learned"
    talk.server.reads = talk.server.reports = 131_072
    windows._asked.clear()                                    # five seconds later
    assert (await talk.meter())["capacity"] == {
        "tokens": 131_072, "source": "provider", "estimated": False, "words": "given by the provider"}
    await talk.say()
    assert talk.server.sent[-1][0] > 9_000


async def test_with_compression_off_the_request_goes_out_whole_and_the_owner_is_told_once(desk):
    talk = await desk(ModelServer(), compress=False)
    reply = await talk.say()
    size, text = talk.server.sent[-1]
    assert reply["reply"] == "Hello." and size > 27_200 and "Note 0." in text
    assert talk.server.asked == [], "no turn asks the server for a limit while compression is off"
    said, = told(reply)
    assert "mystery-7b is taken to read 32,000 at once (estimated: the provider did not report a limit" in said
    assert told(await talk.say("Friday, and now?")) == []


async def test_a_short_conversation_is_not_warned_about(desk):
    talk = await desk(ModelServer(), compress=False, turns=1)
    assert not (await talk.say()).get("notices")


async def test_a_server_that_does_not_answer_the_question_does_not_hold_up_the_turn(desk, monkeypatch):
    talk = await desk(ModelServer())

    def broken(_path):
        return 500, b"<html>not JSON"

    monkeypatch.setattr(talk.server, "lists", broken)
    assert (await talk.say())["reply"] == "Hello."
    assert (await talk.meter())["capacity"]["source"] == "default"


# ── where a figure comes from ────────────────────────────────────────────────────

async def test_what_a_model_could_take_is_never_read_as_what_it_was_loaded_with(monkeypatch):
    server = ModelServer()
    rows = {"/v1/models": (200, {"data": [{"id": MODEL}]}),
            "/api/v0/models": (200, {"data": [{"id": MODEL, "type": "llm", "state": "not-loaded",
                                               "max_context_length": 262_144, "loaded_context_length": 4_096}]}),
            "/api/v1/models": (200, {"models": [{"key": MODEL, "type": "llm", "max_context_length": 262_144,
                                                 "loaded_instances": []}]})}
    monkeypatch.setattr(server, "lists", lambda path: rows.get(path, (404, {})))
    backend = LMStudioBackend(server.url)
    try:
        capacity = (await windows.read_window(backend, MODEL)).capacity(MODEL)
        assert (capacity.tokens, capacity.source) == (32_000, "default")
        await _probe_providers(server.url, "http://127.0.0.1:9")
        assert windows.resolve_effective_window(backend, MODEL).loaded is None
        # The Models page's own reading is enough: no request asks again.
        rows["/api/v1/models"] = (200, {"models": [{"key": MODEL, "type": "llm", "loaded_instances": [
            {"id": MODEL, "config": {"context_length": 16_384}}]}]})
        rows["/api/v0/models"] = (404, {})
        await _probe_providers(server.url, "http://127.0.0.1:9")
        assert windows.resolve_effective_window(backend, MODEL).capacity(MODEL).tokens == 16_384
        invalidate_local_model_inventory_cache()              # the owner loads or unloads a model
        assert windows.resolve_effective_window(backend, MODEL).loaded is None
    finally:
        await backend.aclose()
        server.close()


async def test_the_owners_ollama_context_size_and_a_family_figure_are_told_apart():
    ollama = OllamaBackend(num_ctx=20_000)
    lm = LMStudioBackend()
    try:
        own = windows.resolve_effective_window(ollama, MODEL).capacity(MODEL)
        family = windows.resolve_effective_window(lm, "qwen3-8b").capacity("qwen3-8b")
        assert (own.tokens, own.source, own.estimated) == (20_000, "settings", False)
        assert (family.tokens, family.source, family.estimated) == (32_768, "family", True)
        assert set(windows.SOURCES) >= windows.ESTIMATES
    finally:
        await ollama.aclose()
        await lm.aclose()


def test_a_mixture_none_of_whose_models_gives_a_window_is_an_estimate():
    from agents.core.llm.moa import MoACommitteeBackend

    def mixture(*sizes):
        made = MoACommitteeBackend.__new__(MoACommitteeBackend)
        bound = [SimpleNamespace(context_window=lambda _model, size=size: size) for size in sizes]
        made._proposers = [(None, backend, "m", "local") for backend in bound[:-1]]
        made._agg_spec, made._agg_backend, made._agg_model, made._agg_route = None, bound[-1], "m", "local"
        made._backend = bound[-1]
        return windows.resolve_effective_window(made, "moa:any")

    unknown, known = mixture(None, None), mixture(16_384, 65_536)
    assert unknown.capacity("moa:any").estimated and unknown.authoritative_tokens() is None
    assert unknown.tokens == 32_768 - 32_768 // 4, "it still bounds the request, less the proposals' quarter (H599)"
    assert (known.capacity("moa:any").source, known.authoritative_tokens()) == ("provider", 16_384)


async def test_the_meter_names_the_list_only_for_a_model_that_is_in_it(desk, monkeypatch):
    talk = await desk(ModelServer(), turns=1)
    chosen = session_runtime.TurnRuntime(channel="web", session="selected", cloud_allowed=True, provider="anthropic",
                                         model="unheard-of-9", model_source="session")      # and it has no key now
    monkeypatch.setattr(session_runtime, "choice_for", lambda _router, _agent: chosen)
    meter = await talk.meter()
    assert (meter["model"], meter["capacity"]["tokens"], meter["capacity"]["source"]) == (
        "unheard-of-9", 32_000, "default")
    monkeypatch.setattr(session_runtime, "chosen_window", lambda _frame=None: {"unheard-of-9": 90_000})
    assert (await talk.meter())["capacity"]["source"] == "list"


def test_a_size_lowered_below_the_one_the_server_reports_does_not_say_that_it_reported_none():
    capacity = windows.EffectiveWindow(loaded=4_096, ceiling=(3_072, False)).capacity(MODEL)
    assert (capacity.tokens, capacity.estimated) == (3_072, True)
    assert "did not report" not in capacity.words and "refused" in capacity.words


async def test_the_warning_when_a_smaller_model_is_chosen_says_that_its_size_is_an_estimate(desk):
    talk = await desk(ModelServer())
    has = await context_engines.reads(talk.orch, AGENT)
    assert (has.tokens, has.estimated) == (32_000, True)
    said = await context_engines.switch_warning(talk.orch, "selected", windows.Capacity(1_000_000, "provider"), has)
    assert "It reads about 32,000 tokens at once (estimated: the provider did not report a limit" in said


# ── what a refusal may do ────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,limit", [
    (LM_STUDIO.format(limit=4096), 4096),
    ("the model is loaded with context length of only 4096 tokens, which is not enough", 4096),
    ("This model's maximum context length is 8,192 tokens. However, you requested 9000 tokens", 8192),
    ("the request exceeds the available context size (16384 tokens), try increasing it", 16384),
    ("prompt is too long: 213462 tokens > 200000 maximum", 200_000),
    ("The input token count (1200000) exceeds the maximum number of tokens allowed (1048576).", 1_048_576),
    ("Your input exceeds the context window of this model.", None),
    (SILENT, None),
])
def test_the_limit_is_read_from_the_refusals_providers_write(text, limit):
    assert windows.named_limit(text) == limit


def test_only_words_about_the_context_teach_a_size():
    turn = TurnCompaction("s", True, 3)
    request = httpx.Request("POST", "http://127.0.0.1/v1/chat/completions")
    for text, learned in (("Request entity too large", False), ("exceeds the context window", True)):
        turn.note_sent(MODEL, 20_000, windows.EffectiveWindow())
        answer = httpx.Response(413, text=text, request=request)
        with compaction_scope(turn):
            note_provider_failure("lm-studio", MODEL, httpx.HTTPStatusError("413", request=request, response=answer))
        assert bool(windows._ceilings) is learned, text


def refuse(text, *, sent=20_000, model=MODEL, provider="lm-studio", planned=32_000):
    turn = TurnCompaction("s", True, 3)
    turn.note_sent(MODEL, sent, windows.EffectiveWindow(listed=planned))
    with compaction_scope(turn):
        windows.note_refused_size(provider, model, text)
        windows.note_refused_size(provider, model, text)      # the same refusal seen twice counts once


async def test_a_refusal_only_lowers_the_size_of_its_own_model_at_its_own_provider_and_not_to_nothing(monkeypatch):
    lm, ollama = LMStudioBackend(), OllamaBackend()

    def reads(backend=lm, model=MODEL):
        return windows.resolve_effective_window(backend, model).capacity(model)

    try:
        refuse("maximum context length is 9000000 tokens")
        assert (reads().tokens, reads().source) == (15_000, "learned"), "a larger number raises nothing"
        assert reads(ollama).tokens == reads(model="other-7b").tokens == 32_000
        refuse("n_ctx: 100", sent=2_100)
        assert reads().tokens == 2_048
        refuse(SILENT, model="other-7b")
        assert reads(model="other-7b").tokens == 32_000, "a model this turn did not ask"
        windows.note_read_size(MODEL, 2_000)
        assert reads().tokens == 2_048
        windows.note_read_size(MODEL, 12_000)
        assert reads().tokens == 32_000, "it has just read more than that"
        refuse(SILENT)
        clock = windows.time.monotonic
        monkeypatch.setattr(windows.time, "monotonic", lambda: clock() + 3_601)
        assert reads().tokens == 32_000, "tried again after an hour"
    finally:
        await lm.aclose()
        await ollama.aclose()


# ── the tool loop ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("window,whole", [
    (windows.EffectiveWindow(), True), (windows.EffectiveWindow(loaded=6_000), False)])
async def test_the_tool_loop_folds_older_results_for_the_loaded_size_and_never_refuses_for_it(window, whole):
    from agents.core.agent_runtime import AgentToolRuntime

    backend = _Backend(4)
    runtime = AgentToolRuntime(_server(payload_chars=7_000), enabled=lambda: True, compaction_keep_recent=1)
    outcome = await runtime.run(agent_id="nerva", backend=backend, model=MODEL, prompt="Fetch a lot.",
                                system="You are Nerva.", max_tokens=256, temperature=0.2, effective_window=window)
    assert outcome == "done", outcome
    first = _tool_messages(backend)[0]["content"]
    assert (len(first) >= 7_000) is whole


async def test_a_refusal_in_the_middle_of_the_tool_loop_counts_what_the_tools_added():
    from agents.core.agent_runtime import AgentToolRuntime

    class Refusing(_Backend):
        async def generate_tool_turn(self, **kwargs):
            if len(self.calls) == 2:
                request = httpx.Request("POST", "http://127.0.0.1/v1/chat/completions")
                note_provider_failure("lm-studio", MODEL, httpx.HTTPStatusError(
                    "400", request=request, response=httpx.Response(400, text=SILENT, request=request)))
                return ToolTurn(content="refused", finish_reason=PROVIDER_REJECTED_FINISH)
            return await super().generate_tool_turn(**kwargs)

    backend, turn = Refusing(4), TurnCompaction("s", True, 3)
    with compaction_scope(turn):
        await AgentToolRuntime(_server(payload_chars=30_000), enabled=lambda: True).run(
            agent_id="nerva", backend=backend, model=MODEL, prompt="Fetch a lot.", system="You are Nerva.",
            max_tokens=256, temperature=0.2, effective_window=windows.EffectiveWindow())
    (tokens, named), = [(row.tokens, row.named) for row in windows._ceilings.values()]
    transcript = estimate_tokens("".join(str(row["content"]) for row in _tool_messages(backend)))
    assert not named and tokens > 0.75 * transcript > 2_048
